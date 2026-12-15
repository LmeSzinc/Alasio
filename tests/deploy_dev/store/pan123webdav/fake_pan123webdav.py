"""
An equivalent 123pan WebDAV service of the tests: a starlette app in memory.

The fake emulates the HTTP APIs of the service only (the WebDAV origin, the
signed CDN address and the public direct link). It knows nothing about a
workspace prefix or the ObjectStore contract, which stay in store.py.

The store under test speaks to this app through httpx2.ASGITransport, the
standard in-process ASGI flow of the project: no socket is bound, so the workers
that run these files in parallel never compete for a port, and the client parses
a real answer instead of a canned one.

What is faithful to the real 123pan WebDAV (measured against the service):

- HTTP Basic authentication; a missing or wrong credential answers 401 with a
  Basic challenge and an empty body;
- PROPFIND Depth 0 / 1 / infinity returns a 207 multistatus with DAV: prefixed
  elements, absolute percent-encoded href paths, and the properties of 123pan:
  a file carries resourcetype, getcontentlength, getlastmodified, getetag and
  getcontenttype; a collection carries resourcetype and getlastmodified and a
  second 404 propstat for the properties it does not have;
- the ETag of a file is mtime in seconds plus size in hex, never the MD5 of its
  content, so a same-second overwrite of the same size keeps the ETag;
- '+' stays unescaped in an href, while space, '#' and non-ascii characters are
  percent-encoded (the client must decode with unquote, never unquote_plus);
- MKCOL of an existing collection answers 201; MKCOL without a parent answers
  409; a PUT whose parent collection is missing one level auto-creates it and a
  PUT two or more levels below an existing collection answers 404;
- PUT answers 201 with no ETag header and does not validate Content-MD5;
  Content-Range is silently truncated;
- GET of a file answers 302 with a signed CDN Location whose path carries the
  MD5 of the stored bytes, even when the request carries Range; GET of a
  collection answers 405; a missing key answers 404;
- the CDN URL serves the bytes without authentication and supports Range;
- the public direct link of the account, `/{uid}/pack/{key}` on the direct
  host, serves the stored bytes through a 302 to the stable CDN host without
  authentication and without any digest header; a missing object answers 403
  with code 1023; a zero-byte object answers 416 on the stable CDN host;
- DELETE of a file answers 204 (404 for a missing key); DELETE of a collection
  is recursive; MOVE to an existing name and COPY answer 500; a delete is
  immediately visible here (the real service may still report a deleted key
  for about a second);
- HEAD does not report Last-Modified and reports text/plain as Content-Type,
  and a collection answers HEAD with 200 as well.

Fault injection flags let a test exercise the failures a real service cannot be
asked for on demand: a dropped PUT that also removes the target key, a 500 of a
key, a server that stops redirecting GET, a wrong digest in the Location, and
deleted collections still visible in a listing for a moment.

The store trusts the 302 digest to prove what it stored: the tests of the fake
service pin that the real service behaves the same way, and the offline tests
pin that the store handles every one of these quirks.
"""

import base64
import hashlib
import json
import re
import time
import xml.sax.saxutils as saxutils
from email.utils import formatdate
from urllib.parse import parse_qs, quote

import httpx2
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route

# the methods the service accepts: every verb of WebDAV, so an unexpected one
# reaches handle() and is answered explicitly instead of by the router
ALL_METHODS = [
    'GET', 'HEAD', 'PUT', 'DELETE', 'PROPFIND', 'MKCOL', 'OPTIONS',
    'MOVE', 'COPY', 'POST', 'PROPPATCH', 'LOCK', 'UNLOCK',
]


class FakeDavFile:
    """
    One file of the fake WebDAV server.

    Attributes:
        data (bytes): Content of the file
        last_modified (int): Unix seconds of the last write
        content_type (str): Content-Type of the write
        mtime_ns (int): The write time the ETag is built from: whole seconds in
            nanoseconds, so an overwrite in the same second keeps the ETag
    """

    __slots__ = ('data', 'last_modified', 'content_type', 'mtime_ns')

    def __init__(self, data, content_type, last_modified):
        """
        Args:
            data (bytes): Content of the file
            content_type (str): Content-Type of the write
            last_modified (int): Unix seconds of the write
        """
        self.data = data
        self.content_type = content_type
        self.last_modified = int(last_modified)
        # 123pan resolves the modification time of an ETag to the second:
        # two different contents of the same size written in the same second
        # get the same ETag, which is why the ETag is never a content digest
        self.mtime_ns = self.last_modified * 10 ** 9

    @property
    def etag(self):
        """
        Returns:
            str: The unquoted ETag of 123pan: mtime_ns in hex plus size in hex
        """
        return '%x%x' % (self.mtime_ns, len(self.data))

    @property
    def md5(self):
        """
        Returns:
            str: Lowercase hex MD5 of the stored bytes
        """
        return hashlib.md5(self.data).hexdigest()


class FakePan123WebDav:
    """
    The state and the ASGI app of the fake 123pan WebDAV service.

    The app is a Starlette application with one catch-all route: every request
    of the store is one call of handle(), in the event loop of the test.

    Attributes:
        username (str): Basic auth username the service accepts
        password (str): Basic auth password the service accepts
        base_path (str): Path of the base collection, e.g. '/webdav'
        base_url (str): Base url to hand to a store, e.g.
            'http://fake-pan123.local/webdav'
        files (dict): Key relative to the base collection -> FakeDavFile
        dirs (set): Collections relative to the base collection, '' is the base
        ghost_dirs (set): Deleted collections still visible in a listing
        requests (list): (method, raw path with query, headers, body) of every
            request served, in order
        fail_next_puts (int): Number of PUTs to answer by removing the target
            key and dropping the connection, as 123pan does on an interrupted
            upload
        fail_next_requests (int): Number of requests to answer with the status
            of fail_next_status
        fail_next_status (int): Status of fail_next_requests. Defaults to 500
        fail_put_keys (set): Keys whose PUT answers 500
        fail_delete_keys (set): Keys whose DELETE answers 500
        direct_get (str): None for the normal 302; 'no_digest' answers 200 with
            the body and no digest header; 'digest_header' answers 200 with a
            Content-MD5 header; 'redirect_no_md5' answers 302 with a Location
            without an MD5 segment
        digest_override (dict): Key -> MD5 forced into the 302 Location, for a
            server that stored other bytes than the ones that were sent
        wrong_digest_checks (int): Number of digest answers (GET 302) to give a
            wrong MD5 before answering with the stored one, for the store's
            verify -> re-upload cycle
        ghost_deleted_dirs (bool): True to leave a deleted collection visible in
            the listing of its parent, as 123pan does for a second or two
        now (Callable[[], float]): Clock of the service, frozen in tests
        direct_unavailable (bool): True to answer every direct-link request
            with 403 and code 1023
        direct_unavailable_keys (set): Keys whose direct link answers 403 and
            code 1023
        direct_fail_keys (set): Keys whose direct-link request answers 500
        direct_fail_next (int): Number of direct-link requests to answer with
            direct_fail_next_status before serving normally
        direct_fail_next_status (int): Status of those injected failures
        direct_body_override (dict): Key -> bytes served by the public CDN
            instead of the stored bytes, for a length or content mismatch
        direct_gate (trio.Event): When set, every direct-link request waits for
            the event before answering, for ordering the two proof channels
        direct_gates (dict): Key -> trio.Event; the direct-link request of that
            key waits for the event before answering
        get_gate (trio.Event): When set, every WebDAV GET waits for the event
            before answering, for ordering the two proof channels
        get_gate_keys (set): When set, only these WebDAV GET keys wait for
            get_gate; None waits for every key
    """

    def __init__(
        self, username='pan-user', password='pan-pass', base_path='/webdav',
        uid='1815343254', cdn_origin='https://cdn.fake-pan123.local',
    ):
        """
        Args:
            username (str): Basic auth username the service accepts
            password (str): Basic auth password the service accepts
            base_path (str): Path of the base collection. Defaults to '/webdav'
            uid (str): Account id in the CDN path. Defaults to '1815343254'
            cdn_origin (str): Origin of the signed CDN address. Defaults to
                'https://cdn.fake-pan123.local'
        """
        self.username = username
        self.password = password
        stripped = base_path.strip('/')
        self.base_path = '/' + stripped if stripped else ''
        self.base_url = 'http://fake-pan123.local' + self.base_path
        self.uid = uid
        self.cdn_origin = cdn_origin.rstrip('/')
        self.direct_origin = 'http://vip.fake-pan123.local'
        self.direct_base_path = f'/{self.uid}/pack'
        self.direct_base_url = self.direct_origin + self.direct_base_path
        self.public_cdn_host = f'{self.uid}.cdn.123clouddisk.com'
        self.public_cdn_origin = f'https://{self.public_cdn_host}'
        self.files = {}
        self.dirs = {''}
        self.dir_mtimes = {'': 0}
        self.ghost_dirs = set()
        self.requests = []
        self.fail_next_puts = 0
        self.fail_next_requests = 0
        self.fail_next_status = 500
        self.fail_put_keys = set()
        self.fail_delete_keys = set()
        self.direct_get = None
        self.direct_unavailable = False
        self.direct_unavailable_keys = set()
        self.direct_fail_keys = set()
        self.direct_fail_next = 0
        self.direct_fail_next_status = 500
        self.direct_body_override = {}
        self.direct_gate = None
        self.direct_gates = {}
        self.get_gate = None
        self.get_gate_keys = None
        self.digest_override = {}
        self.wrong_digest_checks = 0
        self.ghost_deleted_dirs = False
        self.now = time.time
        self._clients = []
        self.app = Starlette(routes=[
            Route('/', self.handle, methods=ALL_METHODS),
            Route('/{path:path}', self.handle, methods=ALL_METHODS),
        ])

    # ------------------------------------------------------------------
    # client and lifecycle
    # ------------------------------------------------------------------

    def client(self):
        """
        A client of this app, over the in-process ASGI transport.

        The client belongs to the service and is closed by aclose(): a store
        takes it as an injected client and never closes it.

        Returns:
            httpx2.AsyncClient: The client to hand to a store
        """
        client = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.app))
        self._clients.append(client)
        return client

    def api(self, **kwargs):
        """
        An API client of the fake service over the in-process ASGI transport.

        Args:
            **kwargs (dict): Overrides of the API arguments (base_url, timeout,
                client, ...)

        Returns:
            Pan123WebDavApi: The API over this fake service
        """
        from alasio.deploy.httpclient.client_async import AsyncHttpClient
        from alasio.deploy_dev.store.pan123webdav import Pan123WebDavApi

        arguments = dict(
            base_url=self.base_url,
            username=self.username,
            password=self.password,
            client=AsyncHttpClient(self.client()),
        )
        arguments.update(kwargs)
        return Pan123WebDavApi(**arguments)

    def cdn_api(self, **kwargs):
        """
        A direct-link API client of the fake service.

        Args:
            **kwargs (dict): Overrides of the API arguments (base_url, timeout,
                client, ...)

        Returns:
            Pan123CdnApi: The API over this fake service
        """
        from alasio.deploy.httpclient.client_async import AsyncHttpClient
        from alasio.deploy_dev.store.pan123webdav import Pan123CdnApi

        arguments = dict(
            base_url=self.direct_base_url,
            client=AsyncHttpClient(self.client()),
        )
        arguments.update(kwargs)
        return Pan123CdnApi(**arguments)

    def store(self, prefix='', **kwargs):
        """
        A store of the fake service bound to one workspace prefix.

        The WebDAV and direct-link APIs share the in-process client of the
        fake; the direct-link channel is configured with the fake direct root
        unless the caller overrides direct_base_url or readback_max_bytes.

        Args:
            prefix (str): Workspace prefix of the store. Defaults to ''
            **kwargs (dict): Overrides of the store constructor arguments

        Returns:
            Pan123WebDavStore: The store over this fake service
        """
        from alasio.deploy.httpclient.client_async import AsyncHttpClient
        from alasio.deploy_dev.store.pan123webdav import Pan123WebDavStore

        arguments = dict(
            base_url=self.base_url,
            username=self.username,
            password=self.password,
            prefix=prefix,
            client=AsyncHttpClient(self.client()),
            direct_base_url=self.direct_base_url,
        )
        arguments.update(kwargs)
        return Pan123WebDavStore(**arguments)

    async def aclose(self):
        """
        Close every client handed out by client().
        """
        for client in self._clients:
            await client.aclose()
        self._clients.clear()

    # ------------------------------------------------------------------
    # helpers used by a test
    # ------------------------------------------------------------------

    def store_file(self, key, data, content_type='application/octet-stream', last_modified=None):
        """
        Seed a file directly into the service state, without an HTTP request.

        This is a fixture helper that arranges the initial state of the fake
        service; it is not an API operation and does not run the checks of PUT.
        Missing parent collections are created as a setup shortcut: a real PUT
        creates only the last missing parent and answers 404 deeper than that.

        Args:
            key (str): Full key relative to the base collection
            data (bytes): Content
            content_type (str): Content-Type of the write
            last_modified (int): Unix seconds, now when None

        Returns:
            FakeDavFile: The stored file
        """
        key = self._clean_key(key)
        self.ensure_dirs(self._parent(key))
        when = int(self.now()) if last_modified is None else int(last_modified)
        obj = FakeDavFile(data, content_type, when)
        self.files[key] = obj
        return obj

    def ensure_dirs(self, key):
        """
        Seed a collection and its parents directly into the service state.

        This is a fixture helper, not an MKCOL call: no request is sent and
        no status is produced.

        Args:
            key (str): Collection key relative to the base collection
        """
        key = self._clean_key(key)
        if not key:
            return
        current = ''
        for part in key.split('/'):
            current = f'{current}/{part}' if current else part
            if current not in self.dirs:
                self.dirs.add(current)
                self.dir_mtimes[current] = int(self.now())

    def file(self, key):
        """
        Read one stored file.

        Args:
            key (str): Full key relative to the base collection

        Returns:
            FakeDavFile: The file, None when it does not exist
        """
        return self.files.get(self._clean_key(key))

    def keys(self, prefix=''):
        """
        The keys of the service, sorted.

        Args:
            prefix (str): Only the keys that start with it

        Returns:
            list[str]: Sorted keys
        """
        return sorted(key for key in self.files if key.startswith(prefix))

    def _clean_key(self, key):
        """
        Normalize a key of the fake service: no leading or trailing slash.

        Args:
            key (str): Key, with or without slashes around it

        Returns:
            str: The key relative to the base collection
        """
        return (key or '').strip('/')

    def _parent(self, key):
        """
        The parent collection of a key.

        Args:
            key (str): Full key relative to the base collection

        Returns:
            str: Parent key, '' for a key at the root
        """
        return key.rpartition('/')[0]

    def _now(self):
        """
        Returns:
            int: Whole unix seconds of the clock of the service
        """
        return int(self.now())

    # ------------------------------------------------------------------
    # the app
    # ------------------------------------------------------------------

    async def handle(self, request):
        """
        Serve one request, whatever its method.

        Args:
            request (starlette.requests.Request): The request

        Returns:
            starlette.responses.Response: The answer
        """
        method = request.method
        body = await request.body()
        scope = request.scope
        raw_path = scope.get('raw_path', b'').decode('latin-1') or '/'
        raw_query = scope.get('query_string', b'').decode('latin-1')
        self.requests.append((
            method,
            raw_path + ('?' + raw_query if raw_query else ''),
            dict(request.headers),
            body,
        ))

        path = scope['path']
        # the signed CDN address is another host and never asks for the
        # WebDAV credential; it is served before any authentication
        if path.startswith('/123-443/'):
            return self._cdn(request, path)
        # the public direct link and its stable CDN address share the path and
        # are told apart by the host; neither asks for the WebDAV credential
        if path == self.direct_base_path or path.startswith(self.direct_base_path + '/'):
            rel = path[len(self.direct_base_path):].strip('/')
            gate = self.direct_gates.get(rel)
            if gate is not None:
                await gate.wait()
            if self.direct_gate is not None:
                await self.direct_gate.wait()
            host = request.headers.get('host', '').partition(':')[0]
            if host == self.public_cdn_host:
                return self._public_cdn(rel)
            return self._direct_link(rel)
        if self.base_path and path != self.base_path and not path.startswith(self.base_path + '/'):
            return self._answer(404, b'')

        if self.fail_next_requests:
            self.fail_next_requests -= 1
            return self._answer(self.fail_next_status, b'')

        if method == 'OPTIONS':
            return self._answer(200, b'', {
                'DAV': '1, 2',
                'Allow': 'OPTIONS, LOCK, DELETE, PROPPATCH, COPY, MOVE, UNLOCK, PROPFIND',
                'MS-Author-Via': 'DAV',
            })

        if not self._authorized(request):
            return self._answer(
                401, b'', {'WWW-Authenticate': 'Basic realm="123pan"'})

        rel = self._relative_of_path(path)
        if method == 'PROPFIND':
            return self._propfind(request, rel)
        if method == 'MKCOL':
            return self._mkcol(rel)
        if method == 'PUT':
            return self._put(request, rel, body)
        if method == 'GET':
            if self.get_gate is not None and (
                    self.get_gate_keys is None or rel in self.get_gate_keys):
                await self.get_gate.wait()
            return self._get(rel)
        if method == 'HEAD':
            return self._head(rel)
        if method == 'DELETE':
            return self._delete(rel)
        if method == 'MOVE':
            return self._move(request, rel)
        if method == 'COPY':
            return self._answer(500, b'')
        return self._answer(405, b'')

    def _relative_of_path(self, path):
        """
        The decoded key of a request path relative to the base collection.

        Args:
            path (str): Decoded ASGI path, e.g. '/webdav/tests/a b.txt'

        Returns:
            str: Key relative to the base collection, e.g. 'tests/a b.txt'
        """
        if self.base_path:
            path = path[len(self.base_path):]
        return self._clean_key(path)

    def _authorized(self, request):
        """
        Whether a request carries the Basic credential of the service.

        Args:
            request (starlette.requests.Request): The request

        Returns:
            bool: True when the Authorization header matches
        """
        expected = base64.b64encode(
            f'{self.username}:{self.password}'.encode('utf-8')).decode('ascii')
        return request.headers.get('authorization') == f'Basic {expected}'

    # ------------------------------------------------------------------
    # verbs of the origin
    # ------------------------------------------------------------------

    def _propfind(self, request, rel):
        """
        Answer PROPFIND Depth 0 / 1 / infinity.

        Args:
            request (starlette.requests.Request): The PROPFIND request
            rel (str): Key relative to the base collection

        Returns:
            starlette.responses.Response: 207 multistatus or 404
        """
        if rel not in self.files and rel not in self.dirs and rel not in self.ghost_dirs:
            return self._answer(404, b'')
        depth = (request.headers.get('depth') or 'infinity').strip().lower()
        if depth not in ('0', '1', 'infinity'):
            return self._answer(400, b'')
        entries = []
        if rel in self.files:
            entries.append(self._file_entry(rel, self.files[rel]))
        else:
            entries.append(self._dir_entry(rel))
            if depth in ('1', 'infinity'):
                for child in self._children(rel):
                    if child in self.files:
                        entries.append(self._file_entry(child, self.files[child]))
                    else:
                        entries.append(self._dir_entry(child))
                        if depth == 'infinity' and child in self.dirs:
                            entries.extend(self._descendants(child))
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<D:multistatus xmlns:D="DAV:">' + ''.join(entries) + '</D:multistatus>'
        ).encode('utf-8')
        return self._answer(207, body, {'Content-Type': 'application/xml; charset=utf-8'})

    def _children(self, rel):
        """
        The direct children of a collection, files and collections sorted.

        Args:
            rel (str): Collection key, '' for the root of the service

        Returns:
            list[str]: Keys of the direct children
        """
        children = []
        for path in self.dirs | self.ghost_dirs:
            if not path:
                continue
            if self._parent(path) == rel:
                children.append(path)
        for path in self.files:
            if self._parent(path) == rel:
                children.append(path)
        return sorted(set(children))

    def _descendants(self, rel):
        """
        Every entry below a collection, for Depth: infinity.

        Args:
            rel (str): Collection key

        Returns:
            list[str]: XML responses of the descendants, depth first
        """
        entries = []
        for child in self._children(rel):
            if child in self.files:
                entries.append(self._file_entry(child, self.files[child]))
                continue
            entries.append(self._dir_entry(child))
            if child in self.dirs:
                entries.extend(self._descendants(child))
        return entries

    def _file_entry(self, rel, obj):
        """
        The DAV:response of a file.

        Args:
            rel (str): Key of the file
            obj (FakeDavFile): The stored file

        Returns:
            str: The DAV:response element
        """
        href = self._href(rel, collection=False)
        return (
            '<D:response>'
            f'<D:href>{saxutils.escape(href)}</D:href>'
            '<D:propstat><D:prop>'
            '<D:resourcetype></D:resourcetype>'
            f'<D:getcontentlength>{len(obj.data)}</D:getcontentlength>'
            f'<D:getlastmodified>{formatdate(obj.last_modified, usegmt=True)}</D:getlastmodified>'
            f'<D:getetag>"{obj.etag}"</D:getetag>'
            f'<D:getcontenttype>{saxutils.escape(obj.content_type or "")}</D:getcontenttype>'
            '</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat>'
            '</D:response>'
        )

    def _dir_entry(self, rel):
        """
        The DAV:response of a collection.

        A collection has no size and no ETag on 123pan: the properties fall in
        a second 404 propstat, exactly as the real service writes them.

        Args:
            rel (str): Key of the collection

        Returns:
            str: The DAV:response element
        """
        href = self._href(rel, collection=True)
        modified = self.dir_mtimes.get(rel)
        if modified is None:
            modified = self._now()
        return (
            '<D:response>'
            f'<D:href>{saxutils.escape(href)}</D:href>'
            '<D:propstat><D:prop>'
            '<D:resourcetype><D:collection xmlns:D="DAV:"/></D:resourcetype>'
            f'<D:getlastmodified>{formatdate(max(int(modified), 0), usegmt=True)}</D:getlastmodified>'
            '</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat>'
            '<D:propstat><D:prop>'
            '<D:getcontentlength></D:getcontentlength>'
            '<D:getetag></D:getetag>'
            '<D:getcontenttype></D:getcontenttype>'
            '</D:prop><D:status>HTTP/1.1 404 Not Found</D:status></D:propstat>'
            '</D:response>'
        )

    def _mkcol(self, rel):
        """
        Create a collection, parent by parent as 123pan requires.

        Args:
            rel (str): Collection key

        Returns:
            starlette.responses.Response: 201, 405 or 409
        """
        if not rel:
            return self._answer(201, b'')
        if rel in self.files:
            return self._answer(405, b'')
        if rel in self.dirs:
            # 123pan answers 201 for a collection that already exists
            return self._answer(201, b'')
        parent = self._parent(rel)
        if parent and parent not in self.dirs:
            return self._answer(409, b'')
        self.dirs.add(rel)
        self.dir_mtimes[rel] = self._now()
        return self._answer(201, b'')

    def _put(self, request, rel, body):
        """
        Write a file, 201 with no ETag; Content-MD5 is not checked.

        Args:
            request (starlette.requests.Request): The PUT request
            rel (str): Key relative to the base collection
            body (bytes): Received body

        Returns:
            starlette.responses.Response: 201, 404, 405 or 500
        """
        if not rel or rel in self.dirs or rel in self.ghost_dirs:
            return self._answer(405, b'')
        if rel in self.fail_put_keys:
            return self._answer(500, b'')
        parent = self._parent(rel)
        if parent and parent not in self.dirs:
            grand = self._parent(parent)
            if grand == '' or grand in self.dirs:
                # a PUT one level below an existing collection creates the
                # last missing parent; deeper and the service answers 404
                self.dirs.add(parent)
                self.dir_mtimes[parent] = self._now()
            else:
                return self._answer(404, b'')
        if self.fail_next_puts:
            self.fail_next_puts -= 1
            # 123pan removes the target key when the body of a PUT is cut off:
            # an old object is gone, not preserved, and the caller sees a
            # transport error instead of a status
            self.files.pop(rel, None)
            raise httpx2.ReadTimeout('the fake service dropped the connection')
        content_range = request.headers.get('content-range')
        if content_range:
            # 123pan silently truncates to the last byte of the declared range
            match = re.match(r'^bytes\s+(\d+)-(\d+)/', content_range)
            if match:
                end = int(match.group(2))
                body = body[:end + 1]
        self.files[rel] = FakeDavFile(
            body,
            request.headers.get('content-type') or 'application/octet-stream',
            self._now(),
        )
        return self._answer(201, b'')

    def _get(self, rel):
        """
        Answer GET of a file with the 302 to the signed CDN address.

        Args:
            rel (str): Key relative to the base collection

        Returns:
            starlette.responses.Response: 302, 200 in a direct mode, 404 or 405
        """
        obj = self.files.get(rel)
        if obj is None:
            if rel in self.dirs or rel in self.ghost_dirs:
                return self._answer(405, b'')
            return self._answer(404, b'')
        if self.direct_get is not None:
            return self._direct_get(rel, obj)
        md5 = self.digest_override.get(rel, obj.md5)
        if self.wrong_digest_checks:
            self.wrong_digest_checks -= 1
            md5 = '0' * 32
        location = (
            f'{self.cdn_origin}/123-443/{md5[:8]}/{self.uid}-0/{md5}/c-m8006'
            f'?k={quote(rel, safe="")}&t=1815343254'
        )
        return self._answer(
            302, b'<a href="found">Found</a>', {
                'Location': location,
                'Content-Type': 'text/html',
            })

    def _direct_get(self, rel, obj):
        """
        Answer a GET as a server that stops redirecting to a CDN.

        Args:
            rel (str): Key of the file
            obj (FakeDavFile): The stored file

        Returns:
            starlette.responses.Response: The configured direct answer
        """
        if self.direct_get == 'redirect_no_md5':
            location = f'{self.cdn_origin}/redirect/c-m8006?k={quote(rel, safe="")}'
            return self._answer(302, b'<a href="found">Found</a>', {'Location': location})
        headers = {
            'Content-Type': 'application/octet-stream',
            'Accept-Ranges': 'bytes',
        }
        if self.direct_get == 'digest_header':
            headers['Content-MD5'] = base64.b64encode(bytes.fromhex(obj.md5)).decode('ascii')
        return self._answer(200, obj.data, headers)

    def _head(self, rel):
        """
        Answer HEAD: no Last-Modified, text/plain type, 200 for collections.

        Args:
            rel (str): Key relative to the base collection

        Returns:
            starlette.responses.Response: The answer
        """
        obj = self.files.get(rel)
        if obj is not None:
            return self._answer(200, b'', {
                'Content-Length': str(len(obj.data)),
                'ETag': f'"{obj.etag}"',
                'Content-Type': 'text/plain; charset=utf-8',
            })
        if rel in self.dirs or rel in self.ghost_dirs:
            return self._answer(200, b'', {
                'Content-Length': '0',
                'ETag': '"0"',
                'Content-Type': 'text/plain; charset=utf-8',
            })
        return self._answer(404, b'')

    def _delete(self, rel):
        """
        Delete a file (204) or a collection recursively (204).

        Args:
            rel (str): Key relative to the base collection

        Returns:
            starlette.responses.Response: 204, 404, 403 or 500
        """
        if rel in self.fail_delete_keys:
            return self._answer(500, b'')
        if not rel:
            return self._answer(403, b'')
        if rel in self.files:
            del self.files[rel]
            return self._answer(204, b'')
        if rel in self.dirs or rel in self.ghost_dirs:
            existing_dirs = {key for key in self.dirs
                             if key == rel or key.startswith(rel + '/')}
            removed_dirs = existing_dirs | {
                key for key in self.ghost_dirs if key == rel or key.startswith(rel + '/')
            }
            for key in [key for key in self.files
                        if key == rel or key.startswith(rel + '/')]:
                del self.files[key]
            for key in removed_dirs:
                self.dirs.discard(key)
                self.ghost_dirs.discard(key)
                self.dir_mtimes.pop(key, None)
            if self.ghost_deleted_dirs:
                self.ghost_dirs.update(existing_dirs)
            return self._answer(204, b'')
        return self._answer(404, b'')

    def _move(self, request, rel):
        """
        Answer MOVE: 201 for a new destination, 500 when it exists.

        Args:
            request (starlette.requests.Request): The MOVE request
            rel (str): Source key

        Returns:
            starlette.responses.Response: 201, 404 or 500
        """
        if rel not in self.files:
            return self._answer(404, b'')
        destination = request.headers.get('destination') or ''
        path = destination
        if '://' in path:
            path = '/' + path.split('://', 1)[1].partition('/')[2]
        elif path.startswith('/'):
            path = path
        dest_rel = self._relative_of_path(path.rstrip('/'))
        if not dest_rel or dest_rel in self.files or dest_rel in self.dirs:
            return self._answer(500, b'')
        parent = self._parent(dest_rel)
        if parent and parent not in self.dirs:
            return self._answer(500, b'')
        self.files[dest_rel] = self.files.pop(rel)
        return self._answer(201, b'')

    # ------------------------------------------------------------------
    # the public direct link
    # ------------------------------------------------------------------

    def _direct_link(self, rel):
        """
        Answer a public direct-link request with 302 to the stable CDN host.

        Args:
            rel (str): Key relative to the base collection

        Returns:
            starlette.responses.Response: 302, or 403 with code 1023 for a
                missing or unavailable object, or the injected failure
        """
        if not rel or rel not in self.files:
            return self._direct_missing()
        if self.direct_unavailable or rel in self.direct_unavailable_keys:
            return self._direct_missing()
        if self.direct_fail_next:
            self.direct_fail_next -= 1
            return self._answer(self.direct_fail_next_status, b'')
        if rel in self.direct_fail_keys:
            return self._answer(500, b'')
        location = f'{self.public_cdn_origin}{self.direct_base_path}/{quote(rel, safe="/")}'
        return self._answer(
            302, b'<a href="found">Found</a>', {
                'Location': location,
                'Content-Type': 'text/html',
            })

    def _public_cdn(self, rel):
        """
        Serve the bytes from the stable CDN address of the direct link.

        The response carries only the object body and cache headers, no ETag
        and no digest header, as the real stable CDN does. A zero-byte object
        answers 416 Requested Range Not Satisfiable, pinned against the real
        service.

        Args:
            rel (str): Key relative to the base collection

        Returns:
            starlette.responses.Response: 200 with the bytes, 416 for an empty
                object, or 403 code 1023 for a missing key
        """
        obj = self.files.get(rel)
        if obj is None:
            return self._direct_missing()
        data = self.direct_body_override.get(rel, obj.data)
        if not data:
            return self._answer(416, b'', {'Content-Type': 'application/octet-stream'})
        return self._answer(200, data, {
            'Content-Type': 'application/octet-stream',
            'Content-Disposition': 'attachment',
            'Accept-Ranges': 'bytes',
            'Last-Modified': formatdate(obj.last_modified, usegmt=True),
            'x-mf-cdn-cache-status': 'miss',
        })

    def _direct_missing(self):
        """
        The 403 JSON answer of a missing or unavailable direct-link object.

        Returns:
            starlette.responses.Response: 403 with the 123pan error JSON
        """
        body = json.dumps(
            {'message': '文件不存在', 'code': 1023}, ensure_ascii=False).encode('utf-8')
        return self._answer(403, body, {'Content-Type': 'application/json'})

    # ------------------------------------------------------------------
    # the signed CDN
    # ------------------------------------------------------------------

    def _cdn(self, request, path):
        """
        Serve an object from the signed CDN address, without authentication.

        Args:
            request (starlette.requests.Request): The GET request
            path (str): Decoded path of the CDN URL

        Returns:
            starlette.responses.Response: 200/206 with the bytes, or 403 with
                the 123pan JSON of a missing object
        """
        query = parse_qs(request.scope.get('query_string', b'').decode('latin-1'))
        key = self._clean_key(query.get('k', [''])[0])
        obj = self.files.get(key)
        if obj is None:
            body = json.dumps({'message': '文件不存在', 'code': 1023}, ensure_ascii=False).encode('utf-8')
            return self._answer(403, body, {'Content-Type': 'application/json'})
        data = obj.data
        status = 200
        headers = {
            'Content-Type': 'application/octet-stream',
            'Content-Disposition': 'attachment',
            'Accept-Ranges': 'bytes',
            'x-mf-cdn-cache-status': 'miss',
        }
        range_header = request.headers.get('range')
        if range_header:
            match = re.match(r'^bytes=(\d*)-(\d*)$', range_header.strip())
            if match:
                start_text, end_text = match.groups()
                total = len(data)
                if start_text:
                    start = int(start_text)
                    end = int(end_text) if end_text else total - 1
                else:
                    length = int(end_text or 0)
                    start = max(total - length, 0)
                    end = total - 1
                if start < total:
                    end = min(end, total - 1)
                    chunk = data[start:end + 1]
                    status = 206
                    headers['Content-Range'] = f'bytes {start}-{end}/{total}'
                    data = chunk
        return self._answer(status, data, headers)

    # ------------------------------------------------------------------
    # answers
    # ------------------------------------------------------------------

    def _href(self, rel, collection):
        """
        The absolute path of a key as it appears in a DAV:href.

        Args:
            rel (str): Key relative to the base collection
            collection (bool): Add the trailing slash of a collection

        Returns:
            str: Percent-encoded path, e.g. '/webdav/tests/a%20b+c/'
        """
        if rel:
            encoded = '/'.join(quote(part, safe='+') for part in rel.split('/'))
            path = f'{self.base_path}/{encoded}' if self.base_path else '/' + encoded
        else:
            path = self.base_path or ''
        if collection and not path.endswith('/'):
            path += '/'
        if not path:
            path = '/'
        return path

    def _answer(self, status, body=b'', headers=None):
        """
        Build a response with the Date header of the service.

        Args:
            status (int): Http status
            body (bytes): Body of the answer
            headers (dict): Headers of the answer. Defaults to None

        Returns:
            starlette.responses.Response: The answer
        """
        headers = dict(headers or {})
        headers.setdefault('Date', formatdate(self._now(), usegmt=True))
        return Response(body, status_code=status, headers=headers)
