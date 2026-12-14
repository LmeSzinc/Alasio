"""
The object stores a workspace is mirrored to.

The contract every store implements and the values the core flow reads live in
the _base package (store.py); the concrete stores are cos/ and pan123webdav/.
The names of the base contract are re-exported here so a caller imports them
from this package without depending on where the base is laid out.
"""

from alasio.deploy_dev.store._base import (
    BucketNotFound, Capabilities, ObjectInfo, ObjectListing, ObjectNotFound, ObjectStore, StoreError, close_local,
    md5_local, open_local, read_chunks, stat_local
)

__all__ = [
    'BucketNotFound',
    'Capabilities',
    'ObjectInfo',
    'ObjectListing',
    'ObjectNotFound',
    'ObjectStore',
    'StoreError',
    'close_local',
    'md5_local',
    'open_local',
    'read_chunks',
    'stat_local',
]
