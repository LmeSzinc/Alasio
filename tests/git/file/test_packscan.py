"""
Tests of `pack_is_of_pair`, the commit graph proof of an update pack.

The packs are the ones git writes for this checkout, which is the only source of
a real delta chain: `pack-objects` deltifies the trees and the blobs of a range,
and reading such a pack is what the proof is about. A repository of four commits
holds no delta at all, so it would prove nothing about the reader.

The cases come from the history of this checkout and from its own pack files:

- a range pack, for the pair it belongs to and for the pairs it is a superset
  of (a newer version, a boundary that slid older);
- a pack of no boundary, and a pack of no object;
- a pack read straight off the disk, which is the one git itself packed.
"""
import os
import secrets

import pytest

from alasio.deploy_dev.git_over_cdn.pack_git import GitPackTool
from alasio.ext import env
from alasio.ext.concurrent.cmd import CmdlineError, run_cmd
from alasio.ext.path import PathStr
from alasio.git.file.exception import PackBroken
from alasio.git.file.packscan import pack_is_of_pair
from alasio.testing import git_server
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

# the checkout this test reads, the one the library is installed from
ROOT = env.ALASIO_ROOT

# seconds a query of the history may run, a deep range packs in seconds
GIT_TIMEOUT = 300

# commits back from HEAD of the range the packs are built from. Deep enough
# that git deltifies the trees and the blobs of the range
DEPTH = 200


def git(*args, input=b''):
    """
    Run a query of the history, and answer its standard output.

    Args:
        *args (str): Subcommand and its arguments
        input (bytes): Content of the standard input

    Returns:
        bytes: Content of the standard output

    Raises:
        pytest.skip: When git is not installed, or the checkout has no history
            to read. A skip is right locally, and on CI the calls that need
            this history fail instead, see require()
    """
    cmd = ['git', '-C', str(ROOT), *args]
    try:
        return run_cmd(cmd, timeout=GIT_TIMEOUT, text=False, strip=False, input=input).stdout
    except CmdlineError as e:
        raise AssertionError(f'{" ".join(cmd)}: {e.stderr or e.msg}') from None


def require(available, reason):
    """
    Skip a test when this checkout cannot serve it, but never on CI.

    Args:
        available (bool): Whether the checkout can serve the test
        reason (str): Why it cannot, in the words of the operator

    Raises:
        pytest.fail: On CI, when the test cannot run
        pytest.skip: Locally, when the test cannot run
    """
    if available:
        return
    if env.CI:
        pytest.fail(
            f'this test has to run on CI, but it cannot: {reason}. '
            f'The job that runs it must check out the whole history, '
            f'see the fetch-depth of actions/checkout in .github/workflows/ci.yml')
    pytest.skip(reason)


def commit_exists(sha):
    """
    Args:
        sha (str): Commit to look up

    Returns:
        bool: True when this checkout can read it
    """
    try:
        git('cat-file', '-e', f'{sha}^{{commit}}')
    except AssertionError:
        return False
    return True


class History:
    """
    The history of the checkout, and the packs the tests prove.

    Attributes:
        root (PathStr): Folder of the checkout
        total (int): Commits reachable from HEAD
    """

    def __init__(self, root, total):
        self.root = root
        self.total = total

    def at(self, depth):
        """
        Args:
            depth (int): Commits back from HEAD

        Returns:
            str: Sha1 of the commit
        """
        return git('rev-parse', f'HEAD~{depth}').decode().strip()

    def pack(self, *revs):
        """
        A pack of a rev-list expression, as git writes it, and its idx.

        Args:
            *revs (str): Revision expressions, e.g. the sha1 of HEAD and ^old

        Returns:
            tuple[bytes, bytes]: The pack, and the idx of it
        """
        tool = GitPackTool(self.root)
        pack = tool.pack(want=revs[0], have=revs[1]) if len(revs) == 2 else git(
            'pack-objects', '--stdout', '--revs', '--delta-base-offset', '--no-sparse',
            input='\n'.join(revs).encode())
        return pack, tool.idx(pack)

    def delta_stats(self, pack, idx):
        """
        The delta chains of a pack, as git itself reports them.

        The pack is written to a temp folder of the test so `git verify-pack`
        can read it: a row of its output carries the resolved type, the size,
        the offset, and, only for a deltified entry, the depth of the chain and
        the sha1 of its base. Counting the rows with those two extra columns is
        the proof that the reader is exercised on delta chains of the pack and
        not only on full objects, from the view of the tool that wrote them.

        Args:
            pack (bytes): The pack
            idx (bytes): Its idx

        Returns:
            dict[str, int]: 'objects', 'commits', 'deltas', 'commit_deltas' and
                'max_depth' of the pack
        """
        folder = PathStr.new(env.ALASIO_TEMP).joinpath(f'packscan_{secrets.token_hex(8)}')
        folder.makedirs(exist_ok=True)
        try:
            pack_file = folder.joinpath('probe.pack')
            idx_file = folder.joinpath('probe.idx')
            pack_file.atomic_write(pack)
            idx_file.atomic_write(idx)
            out = git_server.git('verify-pack', '-v', idx_file).decode()
        finally:
            git_server.remove_folder(folder)
        stats = {'objects': 0, 'commits': 0, 'deltas': 0, 'commit_deltas': 0, 'max_depth': 0}
        for line in out.splitlines():
            parts = line.split()
            # <sha1> <type> <size> <size-in-pack> <offset-in-pack> [<depth> <base-sha1>]
            if len(parts) < 5:
                continue
            stats['objects'] += 1
            kind = parts[1]
            if kind == 'commit':
                stats['commits'] += 1
            if len(parts) < 7:
                continue
            stats['deltas'] += 1
            if kind == 'commit':
                stats['commit_deltas'] += 1
            stats['max_depth'] = max(stats['max_depth'], int(parts[5]))
        return stats


@pytest.fixture(scope='module')
def history():
    """
    The history of this checkout, or a skip when there is none to read.

    Returns:
        History: The commits and the packs of the test
    """
    require(ROOT.joinpath('.git').isdir(), 'this checkout has no git folder, an sdist install has no history')
    require(git('rev-parse', '--is-shallow-repository').strip() == b'false',
            'a shallow clone does not hold the history the tests pack')
    total = int(git('rev-list', '--count', 'HEAD'))
    require(total > DEPTH, f'only {total} commits are reachable, the tests pack {DEPTH} back')
    return History(ROOT, total)


@pytest.fixture(scope='module')
def packs(history):
    """
    The packs of the test, built once for the whole module.

    The parse of a pack is the expensive half of these tests, and a pack of the
    same range is what every case is about: it is built here, once.

    Args:
        history (History): The checkout

    Returns:
        dict[str, tuple[bytes, bytes]]: The packs, by name
    """
    latest = history.at(0)
    old = history.at(DEPTH)
    older = history.at(DEPTH * 2)
    root = git('rev-list', '--max-parents=0', 'HEAD').decode().split()
    require(len(root) == 1,
            f'this checkout has {len(root)} root commits, the test needs a single one')
    root = root[0]
    missing = [sha for sha in (old, older) if not commit_exists(sha)]
    require(not missing,
            f'commits {", ".join(missing)} are not in this checkout, so the ranges '
            f'of the test cannot be built')
    out = {'root': root}
    out['pair'] = history.pack(latest, old)
    out['superset'] = history.pack(latest, older)
    # every commit of the checkout but the very first one: the deepest pack a
    # pair of this history can be, and the one with the most delta chains
    out['from_root'] = history.pack(latest, root)
    return out


class TestPackIsOfPair:
    def test_the_pack_of_the_pair(self, history, packs):
        """The pack of `latest ^ old` is the artifact of that pair."""
        pack, idx = packs['pair']

        assert pack_is_of_pair(pack, idx, history.at(0), history.at(DEPTH))

    def test_the_packs_of_the_test_hold_delta_chains(self, history, packs):
        """
        The reader is exercised on a pack git deltified, deeply.

        The proof reads every object of the pack, and a pack of full objects
        says nothing about the delta chains a real range produces. This test
        pins that the range of the other tests holds a deep chain, so a change
        of the history that removes the deltas does not turn the rest of the
        file into a weaker test.
        """
        pack, idx = packs['pair']

        stats = history.delta_stats(pack, idx)

        assert stats['deltas'] > 0, f'the range of the test holds no delta: {stats}'
        assert stats['max_depth'] >= 10, f'the delta chains of the test are too shallow: {stats}'
        assert stats['commits'] == DEPTH, f'the pack does not hold the commits of the range: {stats}'

    def test_a_pack_of_a_newer_version(self, history, packs):
        """
        A pack that holds a commit above latest is not its artifact.

        The drain from latest covers the commits below it and leaves the newer
        one pending, which is the second tip.
        """
        pack, idx = packs['pair']

        assert not pack_is_of_pair(pack, idx, history.at(DEPTH), history.at(DEPTH * 2))

    def test_a_pack_whose_boundary_slid_older(self, history, packs):
        """
        A pack built from a boundary older than old holds old itself.

        It is a superset of the right pack: the graph is still a single tip, and
        the only field that separates the two is whether old is a commit of it.
        """
        pack, idx = packs['superset']

        assert not pack_is_of_pair(pack, idx, history.at(0), history.at(DEPTH))

    def test_a_pack_that_does_not_hold_latest(self, history, packs):
        """A pack of an older range is not the artifact of a newer pair."""
        pack, idx = packs['pair']

        assert not pack_is_of_pair(pack, idx, history.at(DEPTH + 10), history.at(DEPTH + 20))

    def test_the_whole_history_but_its_root(self, history, packs):
        """
        The deepest pack of the test is the artifact of its pair.

        The range is every commit of the checkout but the first one, so the
        reader walks a pack of the whole repository, with the delta chains git
        built for it, and answers True: the graph is drained commit by commit
        and the boundary is the one commit the pack does not hold.
        """
        pack, idx = packs['from_root']

        assert pack_is_of_pair(pack, idx, history.at(0), packs['root'])

    def test_a_pack_of_no_boundary(self, history, packs):
        """
        A pack that holds old itself is refused, even with a single tip.

        The deepest pack of the test claimed as the artifact of a shallower
        pair: the drain from latest covers the whole graph, so nothing is left
        pending, and the only field that separates the two is that old is one
        of the commits of the pack.
        """
        pack, idx = packs['from_root']

        assert not pack_is_of_pair(pack, idx, history.at(0), history.at(DEPTH))

    def test_a_pack_of_no_object(self, history):
        """
        A range of no object is refused, by the idx that describes no entry.

        A pack of no object is the artifact of no pair a client could install,
        and its idx has an empty sha1 table, which IdxFile refuses to read. The
        refusal is the answer: the caller of pack_is_of_pair() rebuilds the
        artifact, the same as for a pair whose two files disagree.
        """
        latest = history.at(0)
        tool = GitPackTool(history.root)
        # want an ancestor of have: nothing of the range is reachable
        pack = tool.pack(want=history.at(DEPTH), have=latest)
        idx = tool.idx(pack)

        with pytest.raises(PackBroken):
            pack_is_of_pair(pack, idx, history.at(DEPTH), latest)

    def test_a_pack_git_wrote_to_the_disk(self, history):
        """
        The pack files of this checkout are read by the same proof.

        They are the packs git itself wrote, with the delta chains of the whole
        repository, and they hold every commit: no pair can be the pair of one.
        What the test pins is that the reader takes a pack whose delta chains
        cross the whole history, and answers instead of failing.
        """
        pack_files = []
        folder = PathStr.new(history.root).joinpath('.git/objects/pack')
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.is_file() and entry.name.endswith('.pack'):
                        pack_files.append((entry.stat().st_size, PathStr.new(entry.path)))
        except (FileNotFoundError, NotADirectoryError):
            pass
        require(bool(pack_files), 'this checkout has no pack file, it is a clone of loose objects')
        pack_file = max(pack_files)[1]
        pack = pack_file.atomic_read_bytes()
        idx = pack_file.with_suffix('.idx').atomic_read_bytes()

        assert not pack_is_of_pair(pack, idx, history.at(0), history.at(DEPTH))

    def test_a_pack_that_is_not_a_pack(self, history, packs):
        """A blob named as a pack is refused with the reason, not answered False."""
        _, idx = packs['pair']

        with pytest.raises(PackBroken):
            pack_is_of_pair(b'not a pack at all, not even close', idx, history.at(0), history.at(DEPTH))

    def test_an_idx_of_another_pack(self, history, packs):
        """An idx that does not describe the objects of the pack is refused."""
        pack, _ = packs['pair']
        _, other_idx = packs['superset']

        with pytest.raises(PackBroken):
            pack_is_of_pair(pack, other_idx, history.at(0), history.at(DEPTH))
