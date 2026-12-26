"""Shared helpers of the upload tests."""
import hashlib

from alasio.deploy_dev.pack_server.publish.channel import ChannelUpload
from alasio.deploy_dev.pack_server.publish.local import LocalGeneration, UploadItem
from alasio.deploy_dev.store import ObjectInfo
from tests.deploy_dev.pack_server.publish.conftest import CHANNEL, REMOTE_PREFIX

PREFIX = f'{REMOTE_PREFIX}/{CHANNEL}/'


def item(relative, data, md5=None):
    """
    An upload item of a content that is not on the disk.

    Returns:
        UploadItem: The item, its md5 computed from the data
    """
    return UploadItem(
        relative=relative,
        file=f'/never/{relative}',
        size=len(data),
        md5=md5 if md5 is not None else hashlib.md5(data).hexdigest(),
    )


def info(data, md5=None):
    """
    What a mirror reports about an object.

    Returns:
        ObjectInfo: The info, its md5 the md5 of the data by default
    """
    return ObjectInfo(
        size=len(data),
        last_modified=0.0,
        md5=md5 if md5 is not None else hashlib.md5(data).hexdigest(),
    )


def make_upload(generation, store, remote_name='cos-main', concurrency=1, local=None,
                grace=3600):
    """
    A ChannelUpload of the workspace of the test.

    The concurrency is 1 by default so the order of a run is the order of the
    manifest: a test can then assert the requests in the order they are logged.

    Args:
        generation (Generation): The workspace to publish
        store (ObjectStore): The store bound to it
        remote_name (str): Name of the remote. Defaults to 'cos-main'
        concurrency (int): Transfers in flight. Defaults to 1
        local (LocalGeneration): The generation to share with another mirror of
            the same channel. Defaults to None: one of its own
        grace (int): Seconds a replaced generation keeps its grace. Defaults to
            3600, the default of the config

    Returns:
        ChannelUpload: The upload, ready to run
    """
    local = local or LocalGeneration(generation.workspace, generation.latest, concurrency)
    return ChannelUpload(
        local, store, remote_name=remote_name, concurrency=concurrency, grace=grace)


def keys_of(service):
    """
    Returns:
        list[str]: The keys the service holds, sorted
    """
    return sorted(service.objects)


def data_of(service, relative):
    """
    Returns:
        bytes: The bytes the service holds for a key relative to the workspace
    """
    return service.objects[PREFIX + relative].data


def requests_of(service):
    """
    Returns:
        list[tuple]: (method, key) of every request the service served
    """
    listed = []
    for method, path, _headers, _body in service.requests:
        key = path.split('?')[0].lstrip('/')
        if key.startswith(PREFIX):
            key = key[len(PREFIX):]
        else:
            key = ''
        listed.append((method, key))
    return listed
