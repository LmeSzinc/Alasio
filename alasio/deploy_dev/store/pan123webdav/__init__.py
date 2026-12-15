"""
The 123pan WebDAV store.

    from alasio.deploy_dev.store.pan123webdav import Pan123WebDavStore

    store = Pan123WebDavStore(
        base_url='https://webdav.123pan.cn/webdav',
        username=..., password=...,
        prefix='Author_Repo_master',
    )
    listing = await store.list()

The package has these modules:

- utils.py: pure helpers (dates, paths, key validation, digest headers);
- client.py: WebDavHttpClient, the AsyncHttpClient of the API with the
  retryable statuses and responses of 123pan;
- api.py: Pan123WebDavApi, one method per 123pan WebDAV operation (propfind,
  mkcol, upload, digest, get, delete);
- api_cdn.py: Pan123CdnApi, the public direct-link download of one object;
- store.py: Pan123WebDavStore, which binds the API to a workspace prefix and
  composes those operations into the ObjectStore interface, including the
  upload -> verify -> re-upload cycle of put().
"""

from alasio.deploy_dev.store.pan123webdav.api import DigestUnavailable, Pan123WebDavApi, Pan123WebDavError
from alasio.deploy_dev.store.pan123webdav.api_cdn import Pan123CdnApi, Pan123CdnError, Pan123CdnUnavailable
from alasio.deploy_dev.store.pan123webdav.store import Pan123WebDavStore
from alasio.deploy_dev.store.pan123webdav.utils import (
    decode_href, decode_md5_token, digest_from_headers, encode_key, normalize_decoded_path, normalize_etag,
    normalize_prefix, parse_base_url, parse_http_date, parse_location_md5, relative_from_href, status_is_200,
    validate_relative
)

__all__ = [
    'DigestUnavailable',
    'Pan123CdnApi',
    'Pan123CdnError',
    'Pan123CdnUnavailable',
    'Pan123WebDavApi',
    'Pan123WebDavError',
    'Pan123WebDavStore',
    'decode_href',
    'decode_md5_token',
    'digest_from_headers',
    'encode_key',
    'normalize_decoded_path',
    'normalize_etag',
    'normalize_prefix',
    'parse_base_url',
    'parse_http_date',
    'parse_location_md5',
    'relative_from_href',
    'status_is_200',
    'validate_relative',
]
