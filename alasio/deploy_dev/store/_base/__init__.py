"""
The shared foundation of the object stores.

Every store implements the contract of store.py over its own service: the
ObjectStore interface, the ObjectInfo / Capabilities values the core flow
reads, and the local file helpers the async transfer code awaits. limiter.py
holds the concurrency limiters of a store: the per-operation limiter a
driver uses when its service throttles each operation separately, and the
channel-wide limiter every request of the store shares.
"""

from alasio.deploy_dev.store._base.limiter import Limiter
from alasio.deploy_dev.store._base.store import (
    BucketNotFound, Capabilities, ListProgress, ObjectInfo, ObjectListing, ObjectNotFound, ObjectStore, StoreError,
    VerifyProgress, VerifyRequest, VerifyResult, md5_local, stat_local
)

__all__ = [
    'BucketNotFound',
    'Capabilities',
    'Limiter',
    'ListProgress',
    'ObjectInfo',
    'ObjectListing',
    'ObjectNotFound',
    'ObjectStore',
    'StoreError',
    'VerifyProgress',
    'VerifyRequest',
    'VerifyResult',
    'md5_local',
    'stat_local',
]
