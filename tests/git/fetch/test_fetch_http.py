"""
Pytest suite for the fetch over smart http.

The server is a repository of the machine, served by `git http-backend` on a
loopback port (alasio.testing.git_server), so these tests need no external
server and run on every platform of the matrix, offline included.

Tests cover:
- fetch_refs: Getting remote references via HTTP
- fetch_pack_v1: Initial and incremental fetch using Protocol v1
- fetch_pack_v2: Fetch using Protocol v2
- negotiation: a `have` line makes the server send a smaller pack
"""
import os

import pytest
import trio

from alasio.git.fetch.argument import Arguments
from alasio.git.fetch.pkt import FetchPayload
from alasio.git.fetch.transport_http import HttpTransport
from alasio.logger import logger
from alasio.testing import git_server

# A fetch of a few hundreds of kilobytes over the loopback interface is a
# matter of seconds: anything slower is a hang, not a slow machine
TIMEOUT = 60

# The tests only read from their own server and write under a folder of their
# own, so this file is safe to run beside the other marked files
pytestmark = pytest.mark.parallel


@pytest.fixture
def transport(served_http_repo):
    """
    A transport that talks to the smart http server of the test.

    Args:
        served_http_repo (ServedRepository): The server of the test

    Returns:
        HttpTransport: The transport
    """
    return HttpTransport(Arguments(repo_path=served_http_repo.work, repo_url=served_http_repo.url))


def build_payload(transport, sha, have=None):
    """
    Build the request of one fetch.

    Args:
        transport (HttpTransport): The transport, for the capabilities it advertises
        sha (str): Sha1 of the wanted commit
        have (str): Sha1 of a commit the client already has

    Returns:
        FetchPayload: The request
    """
    payload = FetchPayload()
    payload.add_line(f'want {sha} {transport.capabilities.as_string()}')
    payload.add_delimiter()
    if have is not None:
        payload.add_have(have)
    payload.add_done()
    return payload


def http_url(served):
    """The url of the http server of a test."""
    return served.url


FETCH_PACK_V2_LOG = (
    'INFO | fetch_pack_v2: {url}\n'
    "WARNING | Unexpected pkt line, channel: b'p', content=b'ackfile\\n'\n")


def check_pack(pack_file, thin=False):
    """
    Check a downloaded pack, the way a reader of it sees the file.

    The trailing sha1 of the pack is verified by the transport while the bytes
    stream, so a pack that arrived damaged never reaches this function.

    Args:
        pack_file (str): Path of the pack file
        thin (bool): The pack of an incremental fetch is thin, it references
            the objects the client already has, so git cannot index it without
            them: its header and size are checked all the same. Defaults to
            False

    Returns:
        int: Size of the pack in bytes
    """
    assert os.path.exists(pack_file), 'Pack file should be created'
    pack_size = os.path.getsize(pack_file)
    assert pack_size > 0, 'Pack file should have content'

    with open(pack_file, 'rb') as f:
        assert f.read(4) == b'PACK', 'Pack file should start with PACK signature'

    if not thin:
        # git itself has to accept the pack: it checks the header, the object
        # count, every object and the checksum
        git_server.git('index-pack', '--strict', pack_file)
    return pack_size


@pytest.mark.trio
async def test_fetch_refs_http(transport, served_http_repo):
    """The server advertises the tags and the branch of the repository."""
    with trio.fail_after(TIMEOUT):
        with logger.mock_capture_writer() as capture:
            refs = await transport.fetch_refs()
        assert capture.concat() == f'INFO | fetch_refs: {http_url(served_http_repo)}/info/refs?service=git-upload-pack\n'

    assert b'refs/tags/v0.5.1' in refs.values(), 'Should contain v0.5.1 tag'
    assert b'refs/tags/v0.5.2' in refs.values(), 'Should contain v0.5.2 tag'
    assert b'refs/heads/master' in refs.values(), 'Should contain master branch'
    # The sha the server advertises is the one the repository was built with
    assert served_http_repo.sha_v051.encode() in refs.keys()
    assert served_http_repo.sha_v052.encode() in refs.keys()

    # Every sha of an advertisement is a full object id
    for sha in refs.keys():
        assert len(sha) == 40, f'SHA should be 40 chars: {sha}'
        assert all(c in b'0123456789abcdef' for c in sha), f'SHA should be hex: {sha}'


@pytest.mark.trio
async def test_fetch_pack_v1_initial_http(transport, served_http_repo):
    """A fetch of a commit without any `have` transfers the whole history."""
    pack_file = str(served_http_repo.work.joinpath('http_initial.pack'))
    with trio.fail_after(TIMEOUT):
        with logger.mock_capture_writer() as capture:
            await transport.fetch_pack_v1(
                build_payload(transport, served_http_repo.sha_v052), output_file=pack_file)
        assert capture.concat() == f'INFO | fetch_refs: {http_url(served_http_repo)}/git-upload-pack\n'

    pack_size = check_pack(pack_file)
    assert pack_size > 1000, f'Pack file should be substantial (got {pack_size} bytes)'


@pytest.mark.trio
async def test_fetch_pack_v1_incremental_http(transport, served_http_repo):
    """A fetch of a commit whose parent the client has transfers only the change."""
    pack_file = str(served_http_repo.work.joinpath('http_incremental.pack'))
    payload = build_payload(transport, served_http_repo.sha_v052, have=served_http_repo.sha_v051)
    with trio.fail_after(TIMEOUT):
        with logger.mock_capture_writer() as capture:
            await transport.fetch_pack_v1(payload, output_file=pack_file)
        assert capture.concat() == f'INFO | fetch_refs: {http_url(served_http_repo)}/git-upload-pack\n'

    assert check_pack(pack_file, thin=True) > 0, 'Incremental pack should have content'


@pytest.mark.trio
async def test_http_negotiation_bandwidth_savings(transport, served_http_repo):
    """The `have` line of the request makes the pack smaller than a full fetch."""
    full_pack = str(served_http_repo.work.joinpath('full_v052.pack'))
    incremental_pack = str(served_http_repo.work.joinpath('inc_v052.pack'))

    with trio.fail_after(TIMEOUT):
        with logger.mock_capture_writer() as capture:
            await transport.fetch_pack_v1(
                build_payload(transport, served_http_repo.sha_v052), output_file=full_pack)
            await transport.fetch_pack_v1(
                build_payload(transport, served_http_repo.sha_v052, have=served_http_repo.sha_v051),
                output_file=incremental_pack,
            )
        assert capture.concat() == f'INFO | fetch_refs: {http_url(served_http_repo)}/git-upload-pack\n' * 2

    size_full = check_pack(full_pack)
    size_incremental = check_pack(incremental_pack, thin=True)

    # The second commit adds a file of SECOND_FILE_SIZE to a history that holds
    # FIRST_FILE_SIZE, so the incremental pack is a small fraction of the full one
    assert size_incremental < size_full, (
        f'Incremental pack ({size_incremental} bytes) should be smaller than '
        f'full pack ({size_full} bytes) due to negotiation'
    )
    savings_ratio = (size_full - size_incremental) / size_full
    assert savings_ratio > 0.5, f'Should save >50% bandwidth (saved {savings_ratio * 100:.1f}%)'


@pytest.mark.trio
async def test_fetch_pack_v2_http(transport, served_http_repo):
    """A fetch of a commit over Protocol v2 transfers the whole history."""
    pack_file = str(served_http_repo.work.joinpath('http_v2.pack'))
    with trio.fail_after(TIMEOUT):
        with logger.mock_capture_writer() as capture:
            await transport.fetch_pack_v2(
                build_payload(transport, served_http_repo.sha_v051), output_file=pack_file)
        assert capture.concat() == FETCH_PACK_V2_LOG.format(url=f'{http_url(served_http_repo)}/git-upload-pack')

    pack_size = check_pack(pack_file)
    assert pack_size > 1000, f'Pack should have content (got {pack_size} bytes)'


@pytest.mark.trio
async def test_fetch_pack_v2_incremental_http(transport, served_http_repo):
    """The `have` line of Protocol v2 transfers only the change as well."""
    pack_file = str(served_http_repo.work.joinpath('http_v2_inc.pack'))
    payload = build_payload(transport, served_http_repo.sha_v052, have=served_http_repo.sha_v051)
    with trio.fail_after(TIMEOUT):
        with logger.mock_capture_writer() as capture:
            await transport.fetch_pack_v2(payload, output_file=pack_file)
        assert capture.concat() == FETCH_PACK_V2_LOG.format(url=f'{http_url(served_http_repo)}/git-upload-pack')

    assert check_pack(pack_file, thin=True) > 0, 'Incremental v2 pack should have content'


@pytest.mark.trio
async def test_http_v1_vs_v2_compatibility(transport, served_http_repo):
    """Both protocols transfer the same history, so the packs have one size."""
    pack_v1 = str(served_http_repo.work.joinpath('compat_v1.pack'))
    pack_v2 = str(served_http_repo.work.joinpath('compat_v2.pack'))

    with trio.fail_after(TIMEOUT):
        with logger.mock_capture_writer() as capture:
            await transport.fetch_pack_v1(
                build_payload(transport, served_http_repo.sha_v051), output_file=pack_v1)
            await transport.fetch_pack_v2(
                build_payload(transport, served_http_repo.sha_v051), output_file=pack_v2)
        assert capture.concat() == (
            f'INFO | fetch_refs: {http_url(served_http_repo)}/git-upload-pack\n'
            + FETCH_PACK_V2_LOG.format(url=f'{http_url(served_http_repo)}/git-upload-pack'))

    size_v1 = check_pack(pack_v1)
    size_v2 = check_pack(pack_v2)

    # The server compresses the same objects, so the sizes are the same unless
    # the two protocols changed what is transferred
    ratio = size_v2 / size_v1
    assert 0.9 <= ratio <= 1.1, (
        f'v1 ({size_v1} bytes) and v2 ({size_v2} bytes) should produce '
        f'similar pack sizes (ratio: {ratio:.2f})'
    )


@pytest.mark.trio
async def test_refs_structure_http(transport):
    """The advertisement holds the branches and the tags of the repository."""
    with trio.fail_after(TIMEOUT):
        with logger.mock_capture_writer() as capture:
            refs = await transport.fetch_refs()
        assert capture.concat() == (
            f'INFO | fetch_refs: {transport._http_url()}/info/refs?service=git-upload-pack\n')

    assert any(ref.startswith(b'refs/heads/') for ref in refs.values()), 'Should have branch references'
    assert any(ref.startswith(b'refs/tags/') for ref in refs.values()), 'Should have tag references'

    # All refs should be well-formed
    for sha, ref in refs.items():
        assert ref.startswith(b'refs/'), f'Ref should start with refs/: {ref}'
        assert len(sha) == 40, f'SHA should be 40 chars: {sha}'


class TestHttpUrl:
    """Tests for the url the requests of a transport are sent to."""

    @pytest.mark.parametrize('repo_url, expected', [
        # The scheme the repository was named with decides
        ('http://127.0.0.1:8080/server.git', 'http://127.0.0.1:8080/server.git'),
        ('https://github.com/LmeSzinc/AzurLaneAutoScript',
         'https://github.com/LmeSzinc/AzurLaneAutoScript.git'),
        # A git:// repository is fetched over https, the ports differ
        ('git://git.lyoko.io/AzurLaneAutoScript', 'https://git.lyoko.io/AzurLaneAutoScript.git'),
    ])
    def test_the_scheme_of_the_repository(self, repo_url, expected):
        """A plain http:// repository is fetched over http, every other one over https."""
        transport = HttpTransport(Arguments(repo_path='.', repo_url=repo_url))
        assert transport._http_url() == expected
