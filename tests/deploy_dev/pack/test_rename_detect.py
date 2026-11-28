"""
Tests for RenameDetect: match the files a version lost with the ones it gained.

The matcher is a policy of the pack format shared by the git and the dist
pipeline, so the tests work on plain records and contents, without a repo and
without a wheel. The exact moves are paired before anything is scored: the
tests pin that they cost no compression and no content read, and that the
result of the two passes is the result the single scored pass gives.
"""

import random
from hashlib import sha1

import pytest

from alasio.deploy.pack.pack_model import RefInfo
from alasio.deploy_dev.pack._pack_cache import PackCache
from alasio.deploy_dev.pack.rename_detect import RenameDetect


def record(path, content):
    """
    A record of a file of a version.

    Args:
        path (str): Path of the file
        content (bytes): Content of the file

    Returns:
        RefInfo: The record
    """
    return RefInfo(path=path, size=len(content), sha1=sha1(content).digest())


def make_detect(old, new, **kwargs):
    """
    A matcher over two {path: content} dicts.

    Args:
        old (dict[str, bytes]): Files of the old version, the candidates of the
            deleted side
        new (dict[str, bytes]): Files of the new version
        **kwargs: Arguments passed to RenameDetect

    Returns:
        RenameDetect: The matcher, its readers look the content up by path
    """
    cache = PackCache()
    detect = RenameDetect(
        cache=cache,
        read_old=lambda candidate: old[candidate.path],
        read_new=lambda candidate: new[candidate.path],
        **kwargs,
    )
    detect.old = old
    detect.new = new
    return detect


def find(detect):
    """
    Run the matching of a matcher over its two dicts.

    Args:
        detect (RenameDetect): The matcher of make_detect

    Returns:
        dict[str, str]: {new path: old path}
    """
    deleted = [record(path, content) for path, content in detect.old.items()]
    added = [record(path, content) for path, content in detect.new.items()]
    return detect.find(deleted, added)


def body(name, lines=60):
    """
    A deterministic content, unique per name.

    Args:
        name (str): Name of the content
        lines (int): Number of lines

    Returns:
        bytes: The content
    """
    return b''.join(f'{name}_{index} = {index}\n'.encode() for index in range(lines))


def noise(name, count=2000):
    """
    A deterministic pseudo random content, unrelated to another one.

    Args:
        name (str): Seed of the content
        count (int): Number of bytes

    Returns:
        bytes: The content
    """
    generator = random.Random(name)
    return bytes(generator.getrandbits(8) for _ in range(count))


def reference_match(detect):
    """
    The matching of one scored pass over every candidate pair.

    This is the algorithm the matcher had before the exact moves were paired
    by content, kept here as the definition the two passes must agree with.

    Args:
        detect (RenameDetect): The matcher of make_detect

    Returns:
        dict[str, str]: {new path: old path}
    """
    deleted = [record(path, content) for path, content in detect.old.items()]
    added = [record(path, content) for path, content in detect.new.items()]
    candidates = []
    for new in added:
        for old in deleted:
            if not old.size or not new.size:
                continue
            if old.sha1 == new.sha1:
                sim = 1.0
            else:
                ratio = new.size / old.size
                if not (1 / detect.max_size_ratio <= ratio <= detect.max_size_ratio):
                    continue
                sim = detect.score(old, new)
            if sim >= detect.min_similarity:
                candidates.append((sim, new.path, old.path))
    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
    renames = {}
    matched_old = set()
    for _, new_path, old_path in candidates:
        if new_path in renames or old_path in matched_old:
            continue
        renames[new_path] = old_path
        matched_old.add(old_path)
    return renames


class TestExactMove:
    """A file that reappears under another name with the same content."""

    def test_a_moved_folder_is_matched(self):
        """Every file of a folder that moved is matched with its old path."""
        moved = {f'pkg/{index}.py': body(f'old{index}') for index in range(30)}
        detect = make_detect(moved, {path.replace('pkg/', 'lib/'): c for path, c in moved.items()})
        renames = find(detect)
        assert len(renames) == 30
        assert renames['lib/7.py'] == 'pkg/7.py'

    def test_a_moved_folder_costs_no_compression(self, monkeypatch):
        """The exact pass of a whole folder compresses nothing."""
        import alasio.deploy_dev.pack.rename_detect as rename_detect

        calls = []
        monkeypatch.setattr(
            rename_detect, 'zstd_compress',
            lambda *args, **kwargs: calls.append(1) or b'')

        moved = {f'pkg/{index}.py': body(f'old{index}') for index in range(60)}
        detect = make_detect(moved, {path.replace('pkg/', 'lib/'): c for path, c in moved.items()})
        assert len(find(detect)) == 60
        assert calls == []

    def test_a_moved_folder_reads_no_content(self):
        """The exact pass needs no content at all, only the sha1 of the record."""
        moved = {f'pkg/{index}.py': body(f'old{index}') for index in range(20)}
        detect = make_detect(
            moved,
            {path.replace('pkg/', 'lib/'): c for path, c in moved.items()},
        )

        def unreadable(candidate):
            raise AssertionError(f'the content of {candidate.path} was read')
        detect.read_old = unreadable
        detect.read_new = unreadable
        assert len(find(detect)) == 20

    def test_the_renamed_file_wins_over_the_scored_pair(self):
        """An exact move is matched even when a similar file competes for it."""
        shared = body('shared')
        detect = make_detect(
            {'pkg/a.py': shared, 'pkg/b.py': body('b')},
            # b.py takes a similar content, a.py is the exact move of the old
            # a.py, so the exact one is matched first whatever the paths are
            {'lib/a.py': shared, 'lib/b.py': body('b') + b'extra\n'},
        )
        renames = find(detect)
        assert renames['lib/a.py'] == 'pkg/a.py'
        assert renames['lib/b.py'] == 'pkg/b.py'

    def test_a_content_in_several_files_pairs_by_path(self):
        """Duplicate contents are paired by the new path, then the old path."""
        shared = body('shared')
        detect = make_detect(
            {'pkg/b.py': shared, 'pkg/a.py': shared},
            {'lib/a.py': shared, 'lib/b.py': shared},
        )
        assert find(detect) == {'lib/a.py': 'pkg/a.py', 'lib/b.py': 'pkg/b.py'}

    def test_the_matching_does_not_depend_on_the_record_order(self):
        """The same files in another order give the same matching."""
        shared = body('shared')
        old = {'pkg/a.py': shared, 'pkg/b.py': shared, 'pkg/c.py': body('c')}
        new = {'lib/b.py': shared, 'lib/a.py': shared, 'lib/c.py': body('c')}
        forward = find(make_detect(old, new))
        backward = find(make_detect(dict(reversed(old.items())), dict(reversed(new.items()))))
        assert forward == backward == {
            'lib/a.py': 'pkg/a.py', 'lib/b.py': 'pkg/b.py', 'lib/c.py': 'pkg/c.py',
        }

    def test_more_new_files_than_old_ones(self):
        """A content added twice matches once, the other file is left over."""
        shared = body('shared')
        detect = make_detect({'pkg/a.py': shared}, {'lib/a.py': shared, 'lib/b.py': shared})
        renames = find(detect)
        assert renames == {'lib/a.py': 'pkg/a.py'}

    def test_an_empty_file_is_never_a_move(self):
        """An empty file is cheaper as an add + delete pair than as a move."""
        detect = make_detect({'pkg/a.py': b''}, {'lib/a.py': b''})
        assert find(detect) == {}

    def test_a_bar_above_one_matches_nothing(self):
        """A similarity bar above an identical content refuses every pair."""
        shared = body('shared')
        detect = make_detect({'pkg/a.py': shared}, {'lib/a.py': shared}, min_similarity=1.1)
        assert find(detect) == {}


class TestTwoPassesAgreeWithOne:
    """The exact pass and the scored pass are one greedy pass."""

    @pytest.mark.parametrize('seed', [1, 2, 3, 4, 5])
    def test_mixed_changes(self, seed):
        """Exact moves, similar files, new files and deletions in one version."""
        generator = random.Random(seed)
        names = [f'file{index}' for index in range(8)]
        old = {f'pkg/{name}.py': body(name) for name in names}
        new = {}
        for name in names:
            action = generator.choice(['keep', 'move', 'move', 'damage', 'drop'])
            if action == 'keep':
                new[f'pkg/{name}.py'] = old[f'pkg/{name}.py']
            elif action == 'move':
                new[f'lib/{name}.py'] = old[f'pkg/{name}.py']
            elif action == 'damage':
                # a small edit of the same content, the pair is scored
                new[f'lib/{name}.py'] = old[f'pkg/{name}.py'] + b'extra = 1\n'
            # 'drop' leaves the file out, it is a deletion
        for index in range(3):
            new[f'new/{index}.py'] = body(f'new{index}')
        assert find(make_detect(old, new)) == reference_match(make_detect(old, new))

    def test_nothing_in_common(self):
        """Versions that share no content match nothing at both paths."""
        old = {f'pkg/{index}.py': noise(f'old{index}') for index in range(5)}
        new = {f'lib/{index}.py': noise(f'new{index}') for index in range(5)}
        assert find(make_detect(old, new)) == reference_match(make_detect(old, new)) == {}

    def test_a_move_and_a_modification_of_one_content(self):
        """One file moves verbatim, another carries an edit of the same content."""
        shared = body('shared')
        edited = shared + b'added = 1\n'
        old = {'pkg/a.py': shared, 'pkg/b.py': shared}
        new = {'lib/a.py': shared, 'lib/b.py': edited}
        assert find(make_detect(old, new)) == reference_match(make_detect(old, new))
