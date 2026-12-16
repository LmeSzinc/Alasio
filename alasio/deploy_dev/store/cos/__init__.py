"""
The COS store.

    from alasio.deploy_dev.store.cos import CosStore

    store = CosStore(
        bucket='alas2026-1254325529', region='ap-shanghai',
        secret_id=..., secret_key=...,
        prefix='pack/Author_Repo_master',
    )
    listing = await store.list()

The package has these modules:

- sign.py: the q-sign-algorithm=sha1 signature of a request;
- utils.py: pure helpers (dates, paths, key encoding and validation, endpoint
  parsing);
- api.py: CosApi, one method per COS bucket operation (list_page, list, head,
  get, put, delete), and CosError carrying the status and code of a refused
  answer;
- store.py: CosStore, which binds the API to a workspace prefix and maps its
  answers to the ObjectStore interface.
"""

from alasio.deploy_dev.store.cos.api import DEFAULT_CONCURRENCY, CosApi, CosEntry, CosError, CosListing, CosPage
from alasio.deploy_dev.store.cos.sign import CosSigner, canonical_string
from alasio.deploy_dev.store.cos.store import CosStore
from alasio.deploy_dev.store.cos.utils import (
    CRC64_HEADER, DEFAULT_CONTENT_TYPE, MAX_PUT_SIZE, PAGE_SIZE, encode_key, md5_from_etag, normalize_etag,
    normalize_prefix, parse_endpoint, parse_http_date, parse_iso8601, strip_namespaces, validate_relative
)

__all__ = [
    'CRC64_HEADER',
    'CosApi',
    'CosEntry',
    'CosError',
    'CosListing',
    'CosPage',
    'CosSigner',
    'CosStore',
    'DEFAULT_CONCURRENCY',
    'DEFAULT_CONTENT_TYPE',
    'MAX_PUT_SIZE',
    'PAGE_SIZE',
    'canonical_string',
    'encode_key',
    'md5_from_etag',
    'normalize_etag',
    'normalize_prefix',
    'parse_endpoint',
    'parse_http_date',
    'parse_iso8601',
    'strip_namespaces',
    'validate_relative',
]
