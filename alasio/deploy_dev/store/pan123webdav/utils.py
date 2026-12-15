"""
The pure helpers of the 123pan WebDAV store.

Nothing in this module speaks HTTP: the functions parse dates and paths,
normalize identities, validate keys and read digests out of headers. The API
layer (api.py) and the store layer (store.py) both use them, and a test can pin
each one without a socket.
"""

import base64
import binascii
import calendar
import re
from email.utils import parsedate_to_datetime

from yarl import URL

# the shape of an MD5 in a hex string
MD5_VALUE = re.compile(r'^[0-9a-fA-F]{32}$')

# the content digest inside the signed CDN Location of a 302 answer: a path
# segment of exactly 32 hex characters, e.g.
#   .../123-63/51b31f43/1815343254-0/51b31f43b518e6d17404444d339d603f/c-m8006
LOCATION_MD5 = re.compile(r'/([0-9a-fA-F]{32})(?=/|$)')

# the headers a server may use to report the MD5 of a directly answered object,
# when it stops redirecting GET; only md5 forms are read, never a body
DIGEST_HEADERS = ('content-md5', 'digest', 'content-digest', 'x-amz-checksum-md5')

# characters yarl leaves unescaped in a path but a key segment must escape to
# stay a single unreserved token: '+' is escaped so a server that decodes a
# bare '+' to a space does not read a different key
KEY_ESCAPES = str.maketrans({
    '!': '%21', '$': '%24', '&': '%26', "'": '%27', '(': '%28', ')': '%29',
    '*': '%2A', '+': '%2B', ',': '%2C', ':': '%3A', ';': '%3B', '=': '%3D',
    '@': '%40',
})


def normalize_etag(etag):
    """
    Normalize an ETag to the form the store reports.

    The quotes of an HTTP ETag are dropped and the value is lowercased, so a
    caller compares the values of a listing, a PROPFIND and a header answer
    without knowing which one it got.

    Args:
        etag (str): ETag of a listing or a header, None when missing

    Returns:
        str: The ETag without quotes and lowercased, '' when there was none
    """
    if not etag:
        return ''
    etag = etag.strip()
    if len(etag) >= 2 and etag.startswith('"') and etag.endswith('"'):
        etag = etag[1:-1]
    return etag.lower()


def parse_http_date(value):
    """
    Parse a Date, Last-Modified or getlastmodified value to unix seconds.

    Args:
        value (str): Value of the header or property, None when missing

    Returns:
        float: Unix time of the value, None when it is missing or not a date
    """
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        # an http date is gmt, parsedate_to_datetime leaves an offset-less
        # value naive on some versions
        return calendar.timegm(parsed.timetuple())
    return parsed.timestamp()


def strip_namespaces(root):
    """
    Drop the xml namespace of every element of a parsed document.

    The server answers DAV: prefixed elements (D:response, D:href, ...); the
    parser prefixes the tag of every element with '{namespace}', and removing
    the namespace lets the same traversal read any prefix a server chooses.

    Args:
        root (ElementTree.Element): Root of the parsed document, modified in
            place
    """
    for element in root.iter():
        tag = element.tag
        if isinstance(tag, str) and '}' in tag:
            element.tag = tag.rpartition('}')[2]


def status_is_200(status):
    """
    Whether a DAV:status line reports 200.

    Args:
        status (str): Status line, e.g. 'HTTP/1.1 200 OK', None when absent

    Returns:
        bool: True when the code is 200
    """
    parts = (status or '').split()
    return len(parts) >= 2 and parts[1] == '200'


def validate_relative(relative):
    """
    Check that a key is a plain workspace-relative path.

    Besides the empty, absolute and dot segments, a key of this store may not
    contain '%' or '#': the stable external link of 123pan does not escape its
    path and reads both characters as URL syntax, so such an object could never
    be fetched through the client entry, even though WebDAV itself would store
    it.

    Args:
        relative (str): Key to check

    Raises:
        ValueError: If the key is empty, absolute, has an empty '.' or '..'
            segment, or contains '%' or '#'
    """
    if not relative:
        raise ValueError('Object key is empty')
    if relative.startswith('/'):
        raise ValueError(f'Object key must be relative: "{relative}"')
    if '%' in relative or '#' in relative:
        raise ValueError(
            f'Object key contains "%" or "#", which the 123pan direct link cannot '
            f'serve: "{relative}"')
    for part in relative.split('/'):
        if part in ('', '.', '..'):
            raise ValueError(f'Object key has an empty, "." or ".." segment: "{relative}"')


def normalize_prefix(prefix):
    """
    Normalize the prefix (workspace collection) a store is bound to.

    The prefix always ends with '/': the listing of 'Author_Repo' must not
    include the collection of 'Author_Repo2'. An empty prefix means the
    collection the base URL names.

    Args:
        prefix (str): Prefix of the store, with or without the trailing '/'

    Returns:
        str: The prefix, ending with '/' when it is not empty

    Raises:
        ValueError: If the prefix has an empty '.' or '..' segment or a '%' or
            '#' character
    """
    if not prefix:
        return ''
    prefix = prefix.strip('/')
    if not prefix:
        return ''
    for part in prefix.split('/'):
        if part in ('', '.', '..'):
            raise ValueError(f'Object prefix has an empty, "." or ".." segment: "{prefix}"')
    if '%' in prefix or '#' in prefix:
        raise ValueError(f'Object prefix contains "%" or "#": "{prefix}"')
    return prefix + '/'


def parse_base_url(base_url, label='WebDAV'):
    """
    Parse and validate a base URL of a 123pan collection.

    The URL is the collection that holds the workspaces (or the root of the
    direct links). It must not carry a query, a fragment or credentials of its
    own, and its path may name a sub-collection such as '/webdav'.

    Args:
        base_url (str): URL of the collection, e.g.
            'https://webdav.123pan.cn/webdav'
        label (str): Name of the endpoint used in error messages. Defaults to
            'WebDAV'

    Returns:
        tuple[str, str]: (origin, path), e.g.
            ('https://webdav.123pan.cn', '/webdav'). The path has no trailing
            slash, or is '' for the root of the host

    Raises:
        ValueError: If the URL is not an http(s) URL with a host, or carries a
            query, a fragment, credentials or an invalid port
    """
    if not base_url:
        raise ValueError(f'{label} base url is empty')
    try:
        url = URL(base_url)
    except ValueError:
        raise ValueError(f'{label} base url is not a valid URL: "{base_url}"') from None
    if url.scheme not in ('http', 'https'):
        raise ValueError(f'{label} base url must be http or https: "{base_url}"')
    if not url.host:
        raise ValueError(f'{label} base url has no host: "{base_url}"')
    if url.query_string or url.fragment:
        raise ValueError(f'{label} base url must not carry a query or a fragment: "{base_url}"')
    if url.user is not None or url.password is not None:
        raise ValueError(
            f'{label} base url must not carry credentials: "{base_url}"')
    origin = str(url.origin())
    path = url.raw_path.rstrip('/')
    return origin, path


def decode_href(href):
    """
    Decode the href of a DAV:response to a decoded absolute path.

    The href of 123pan is an absolute path with percent-encoded segments; a
    server may answer a full URL, which URL reduces to its path. '+' is kept as
    it is (URL.path does not decode '+' to a space): 123pan leaves '+' unescaped
    in a href, and treating it as a space would rename 'a+b.txt' to 'a b.txt'.

    Args:
        href (str): Text of the DAV:href element

    Returns:
        str: Decoded path, e.g. '/webdav/tests/a+b.txt'
    """
    return URL(href).path


def normalize_decoded_path(path):
    """
    Normalize a decoded path for comparison: no trailing slash except the root.

    Args:
        path (str): Decoded path, e.g. '/webdav/tests/foo/'

    Returns:
        str: The path without a trailing slash, '/' for the root or an empty
            value
    """
    if not path:
        return '/'
    path = path.rstrip('/')
    return path or '/'


def relative_from_href(href_path, root_path):
    """
    The relative key of an href under a collection, None for the collection
    itself or a path outside it.

    Args:
        href_path (str): Normalized decoded path of the entry
        root_path (str): Decoded path of the collection being listed

    Returns:
        str: Relative key or folder, None when it is not a child
    """
    root = normalize_decoded_path(root_path)
    path = normalize_decoded_path(href_path)
    if path == root:
        return None
    prefix = '/' if root == '/' else root + '/'
    if not path.startswith(prefix):
        return None
    relative = path[len(prefix):]
    if not relative:
        return None
    return relative


def encode_key(key):
    """
    Escape every segment of a key down to the unreserved set of RFC 3986.

    Escaping '+' as '%2B' keeps the name of 'a+b.txt' distinct from the space
    HTTP path encoders decode a bare '+' into on some servers.

    Args:
        key (str): Key without a leading slash, segments separated by '/'

    Returns:
        str: Escaped key, e.g. '%E4%B8%AD/a%2Bb.txt'
    """
    if not key:
        return ''
    return URL.build(path=key).raw_path.translate(KEY_ESCAPES)


def parse_location_md5(location):
    """
    Read the content MD5 from the signed CDN Location of a 302 answer.

    Args:
        location (str): Value of the Location header, None when missing

    Returns:
        str: Lowercase hex MD5, '' when the location carries none
    """
    if not location:
        return ''
    matches = LOCATION_MD5.findall(URL(location).path)
    if not matches:
        return ''
    return matches[-1].lower()


def decode_md5_token(value):
    """
    Decode an MD5 reported by a digest header to lowercase hex.

    Accepts a bare 32 character hex string, the base64 form of Content-MD5 and
    the RFC 9530 structured-field form with colons around a base64 value.

    Args:
        value (str): Value of a digest header, e.g. 'XrY7u+Ae7tCTyyK7j1rNww=='
            or 'md5=:XrY7u+Ae7tCTyyK7j1rNww==:'

    Returns:
        str: Lowercase hex MD5, '' when the value is not an MD5
    """
    if not value:
        return ''
    value = value.strip().strip('"')
    if value.startswith(':') and value.endswith(':'):
        value = value[1:-1]
    if MD5_VALUE.match(value):
        return value.lower()
    try:
        raw = base64.b64decode(value.encode('ascii'), validate=True)
    except (ValueError, TypeError, binascii.Error):
        return ''
    if len(raw) != 16:
        return ''
    return raw.hex()


def digest_from_headers(headers):
    """
    Read an MD5 content digest from the headers of a directly answered GET.

    Args:
        headers (dict): Lowercased header values of the answer

    Returns:
        str: Lowercase hex MD5, '' when the headers carry none
    """
    for name in ('content-md5', 'x-amz-checksum-md5'):
        digest = decode_md5_token(headers.get(name))
        if digest:
            return digest
    for name in ('digest', 'content-digest'):
        value = headers.get(name) or ''
        for part in value.split(','):
            algorithm, sep, token = part.partition('=')
            if not sep or algorithm.strip().lower() != 'md5':
                continue
            digest = decode_md5_token(token)
            if digest:
                return digest
    return ''
