"""
Tests for the pack front of the pack server: the identity of a pack file, and
the decision to write a pack.

A run encodes a pack and compares it with the file on the disk, see
write_pack: the trailing 20 bytes of a pack file are the sha1 of everything
before them, so the size and the trailing bytes of the file decide whether it
already holds the pack. The identity of a file is read on its own, see
PackChecksum: the format version, the versions and the index pack checksum are
read from the index section, the data section is never read.
"""
import pytest

from alasio.deploy.pack.decode_base import PackDecodeBase, PackDecodeError
from alasio.deploy_dev.pack.pack_full import PackFull
from alasio.deploy_dev.pack.pack_update import PackUpdate
from alasio.deploy_dev.pack_server.pack_check import PACK_TAIL_SIZE, PackChecksum, pack_changed, same_pack, write_pack
from alasio.ext import env
from alasio.ext.algorithm.vint import encode_vint
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_write, file_read_bytes
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

# the builtin .gitattributes of the library, the pack encoders read it from
# env.ALASIO_ROOT to resolve the eol of the files
BUILTIN_GITATTRIBUTES = env.ALASIO_ROOT.joinpath('.gitattributes').atomic_read_bytes()


@pytest.fixture
def repo(fs, monkeypatch):
    """
    A mock repo of two commits, with the builtin .gitattributes in the fake filesystem.

    The mock repo and the pack encoders read the builtin .gitattributes of the
    library, which the fake filesystem hides, so it is copied into a folder of
    its own and env.ALASIO_ROOT is pointed at it, like the run_dir fixture of
    test_pack_gen.

    Returns:
        MockGitRepo: Repo, the head of the master branch is c2
    """
    root = PathStr.new(fs.root_dir.path)
    library = root.joinpath('alasio')
    fs.create_dir(library)
    fs.create_file(library.joinpath('.gitattributes'), contents=BUILTIN_GITATTRIBUTES)
    monkeypatch.setattr(env, 'ALASIO_ROOT', library)
    monkeypatch.setattr(env, 'PROJECT_ROOT', root)

    repo = MockGitRepo()
    repo.register_file('c1', 'backend/main.py', b'print("hello")\n')
    repo.register_file('c1', 'docs/notes.txt', b'line 1\r\n')
    repo.register_commit('c1', author_name='Author', author_time=0, message='commit c1')
    repo.register_file('c2', 'backend/main.py', b'print("hello")\nprint("world")\n')
    repo.register_file('c2', 'docs/notes.txt', b'line 1\r\n')
    repo.register_file('c2', 'assets/logo.png', bytes(range(256)) * 4)
    repo.register_commit('c2', parents=['c1'], author_name='Author', author_time=1, message='commit c2')
    repo.register_branch('master', 'c2')
    repo.register_head('c2')
    return repo


@pytest.fixture
def full_pack_file(fs, repo):
    """The full pack of the latest version, written to a file."""
    file = PathStr.new(fs.root_dir.path).joinpath('full_c2.pack')
    atomic_write(file, b''.join(PackFull(repo, 'c2').iter_pack_data()))
    return file


# a generated dependency snapshot of the tests
PACKDEP_ENTRIES = {'demo': ('1.0', bytes(range(20)))}
# another snapshot of the same version: the file list of the pack changes
PACKDEP_ENTRIES_OTHER = {'demo': ('1.0', bytes(range(20))), 'other': ('2.0', bytes(range(20)))}


class FakeDepGen:
    """The interface PackFull reads from a DepGen: the published snapshots."""

    def __init__(self, published):
        self.published = published


@pytest.fixture
def packdep_full_pack_file(fs, repo):
    """A full pack of c2 with a generated .pack/packdep.pack."""
    file = PathStr.new(fs.root_dir.path).joinpath('full_c2_packdep.pack')
    pack = PackFull(repo, 'c2', dep_gen=FakeDepGen(PACKDEP_ENTRIES))
    atomic_write(file, b''.join(pack.iter_pack_data()))
    return file


@pytest.fixture
def update_pack_file(fs, repo):
    """The update pack from c1 to c2, written to a file."""
    file = PathStr.new(fs.root_dir.path).joinpath('update_c1.pack')
    update = PackUpdate(PackFull(repo, 'c2'), 'c1')
    atomic_write(file, b''.join(update.iter_pack_data()))
    return file


class TestPackChecksum:
    """Read the format version, the versions and the checksum of a pack file."""

    def test_full_pack(self, full_pack_file):
        """A full pack carries the packed version and no old version."""
        checksum = PackChecksum.from_file(full_pack_file)
        assert checksum.pack_version == 0
        assert checksum.current_version == 'c2'
        assert checksum.old_version == ''
        # the checksum is the trailing digest of the index section, the bytes
        # latest.pack appends to the version
        decoder = PackDecodeBase(file_read_bytes(full_pack_file))
        assert checksum.index_checksum == bytes(decoder.extract_index_pack())[-20:]
        assert checksum.index_checksum.hex() == decoder.index_checksum

    def test_update_pack(self, update_pack_file):
        """An update pack carries the version it updates from."""
        checksum = PackChecksum.from_file(update_pack_file)
        assert checksum.pack_version == 0
        assert checksum.current_version == 'c2'
        assert checksum.old_version == 'c1'
        decoder = PackDecodeBase(file_read_bytes(update_pack_file))
        assert checksum.index_checksum == bytes(decoder.extract_index_pack())[-20:]

    def test_not_a_pack(self, fs):
        """A file that is not a pack is refused."""
        file = PathStr.new(fs.root_dir.path).joinpath('nothing.pack')
        atomic_write(file, b'NOPE' + b'\x00' * 60)
        with pytest.raises(PackDecodeError, match='not a pack file'):
            PackChecksum.from_file(file)

    def test_shorter_than_a_header(self, fs):
        """A file shorter than a pack header is refused."""
        file = PathStr.new(fs.root_dir.path).joinpath('nothing.pack')
        atomic_write(file, b'PA')
        with pytest.raises(PackDecodeError, match='not a pack file'):
            PackChecksum.from_file(file)

    def test_short_index_section(self, fs):
        """An index section shorter than the checksum it carries is refused."""
        file = PathStr.new(fs.root_dir.path).joinpath('nothing.pack')
        # the pack header and a 5 bytes index section, the checksum can not fit
        atomic_write(file, b'PACK\x00' + encode_vint(5) + b'\x00' * 5)
        with pytest.raises(PackDecodeError, match='index section of'):
            PackChecksum.from_file(file)

    def test_truncated_pack(self, full_pack_file):
        """A pack that ends inside its index section is refused."""
        data = file_read_bytes(full_pack_file)
        decoder = PackDecodeBase(data)
        # the file ends one byte before the checksum of the index section
        atomic_write(full_pack_file, data[:5 + len(decoder.index_section) - 1])
        with pytest.raises(PackDecodeError, match='ends before its index section'):
            PackChecksum.from_file(full_pack_file)

    def test_version_part_out_of_range(self, fs):
        """An index section that ends inside a version part is refused."""
        file = PathStr.new(fs.root_dir.path).joinpath('nothing.pack')
        # the index section is 26 bytes, its current version claims 50 bytes
        section = encode_vint(26) + encode_vint(50) + b'\x00' * 24
        atomic_write(file, b'PACK\x00' + encode_vint(26) + section)
        with pytest.raises(PackDecodeError, match='version part out of range'):
            PackChecksum.from_file(file)


class TestSamePack:
    """The comparison of a pack file with the bytes of a pack."""

    def test_same_bytes(self, full_pack_file):
        """The file of a pack holds the pack of its size and trailing checksum."""
        data = file_read_bytes(full_pack_file)
        size, tail = len(data), data[-PACK_TAIL_SIZE:]
        assert same_pack(full_pack_file, tail, size) is True

    def test_missing_file(self, fs):
        """A pack that does not exist is the pack to write."""
        file = PathStr.new(fs.root_dir.path).joinpath('nothing.pack')
        assert same_pack(file, b'\x00' * PACK_TAIL_SIZE, 128) is False

    def test_another_size(self, full_pack_file):
        """A file of another size is another pack."""
        data = file_read_bytes(full_pack_file)
        assert same_pack(full_pack_file, data[-PACK_TAIL_SIZE:], len(data) + 1) is False
        assert same_pack(full_pack_file, data[-PACK_TAIL_SIZE:], len(data) - 1) is False

    def test_another_checksum(self, full_pack_file):
        """A file of another trailing checksum is another pack."""
        data = file_read_bytes(full_pack_file)
        assert same_pack(full_pack_file, b'\x00' * PACK_TAIL_SIZE, len(data)) is False

    def test_another_pack_of_the_same_version(self, full_pack_file, packdep_full_pack_file):
        """Two packs of one version differ: the file list is part of the bytes."""
        data = file_read_bytes(packdep_full_pack_file)
        assert same_pack(full_pack_file, data[-PACK_TAIL_SIZE:], len(data)) is False

    def test_damaged_body(self, fs, full_pack_file):
        """A body damaged under its trailing checksum is not the pack."""
        data = bytearray(file_read_bytes(full_pack_file))
        # the last byte of the body, the trailing checksum is left alone
        data[-PACK_TAIL_SIZE - 1] ^= 0xFF
        atomic_write(full_pack_file, bytes(data))
        assert same_pack(
            full_pack_file, bytes(data[-PACK_TAIL_SIZE:]), len(data)) is False

    def test_file_shorter_than_the_checksum(self, fs):
        """A file shorter than the trailing checksum is no pack."""
        file = PathStr.new(fs.root_dir.path).joinpath('nothing.pack')
        atomic_write(file, b'PACK\x00')
        assert same_pack(file, b'', 5) is False


class TestPackChanged:
    """Whether a pack file has to be written for the pack of an encoder."""

    def test_missing_file(self, fs, repo):
        """A pack that is not on the disk has to be written."""
        file = PathStr.new(fs.root_dir.path).joinpath('full.pack')
        assert pack_changed(file, PackFull(repo, 'c2')) is True

    def test_nothing_is_written(self, fs, repo):
        """The check consumes the encoding of the pack and writes nothing."""
        file = PathStr.new(fs.root_dir.path).joinpath('full.pack')
        assert pack_changed(file, PackFull(repo, 'c2')) is True
        assert not file.exists()

    def test_pack_of_the_file(self, fs, repo, full_pack_file):
        """The file of the pack of the version holds that pack."""
        assert pack_changed(full_pack_file, PackFull(repo, 'c2')) is False

    def test_file_of_another_version(self, fs, repo, full_pack_file):
        """The file of another version is written again."""
        assert pack_changed(full_pack_file, PackFull(repo, 'c1')) is True

    def test_file_of_another_snapshot(self, fs, repo, packdep_full_pack_file):
        """The file of another dependency snapshot is written again."""
        pack = PackFull(repo, 'c2', dep_gen=FakeDepGen(PACKDEP_ENTRIES))
        assert pack_changed(packdep_full_pack_file, pack) is False
        other = PackFull(repo, 'c2', dep_gen=FakeDepGen(PACKDEP_ENTRIES_OTHER))
        assert pack_changed(packdep_full_pack_file, other) is True

    def test_file_of_another_pack_format(self, fs, repo, full_pack_file):
        """The file of another pack format is written again."""
        assert pack_changed(full_pack_file, PackFull(repo, 'c2', pack_version=1)) is True

    def test_file_of_another_version_pair(self, fs, repo, update_pack_file):
        """The file of another version pair is written again."""
        update = PackUpdate(PackFull(repo, 'c2'), 'c1')
        assert pack_changed(update_pack_file, update) is False
        assert pack_changed(update_pack_file, PackUpdate(PackFull(repo, 'c2'), 'c2')) is True
        assert pack_changed(update_pack_file, PackFull(repo, 'c2')) is True

    def test_file_that_is_not_a_pack(self, fs, repo):
        """A file that is not a pack is written again."""
        file = PathStr.new(fs.root_dir.path).joinpath('full.pack')
        atomic_write(file, b'NOPE' + b'\x00' * 60)
        assert pack_changed(file, PackFull(repo, 'c2')) is True

    def test_truncated_pack(self, fs, repo, full_pack_file):
        """A pack that lost bytes is written again."""
        data = file_read_bytes(full_pack_file)
        atomic_write(full_pack_file, data[:-1])
        assert pack_changed(full_pack_file, PackFull(repo, 'c2')) is True

    def test_damaged_body(self, fs, repo, full_pack_file):
        """A pack damaged under its trailing checksum is written again."""
        data = bytearray(file_read_bytes(full_pack_file))
        data[-PACK_TAIL_SIZE - 1] ^= 0xFF
        atomic_write(full_pack_file, bytes(data))
        assert pack_changed(full_pack_file, PackFull(repo, 'c2')) is True

    def test_not_a_file(self, fs, repo):
        """A folder at the path of a pack is refused, not overwritten."""
        folder = PathStr.new(fs.root_dir.path).joinpath('full.pack')
        fs.create_dir(folder)
        with pytest.raises(ValueError, match='not a file'):
            pack_changed(folder, PackFull(repo, 'c2'))


class TestWritePack:
    """Write a pack to a file, unless the file already holds it."""

    @staticmethod
    def _pack(repo, version='c2', **kwargs):
        """The pack of a version, the encoder a run of the version builds."""
        return PackFull(repo, version, **kwargs)

    def test_writes_a_missing_pack(self, fs, repo):
        """A pack that is not on the disk is written."""
        file = PathStr.new(fs.root_dir.path).joinpath('full.pack')
        assert write_pack(file, self._pack(repo)) is True
        assert PackChecksum.from_file(file).current_version == 'c2'

    def test_keeps_the_file_of_the_same_pack(self, fs, repo):
        """The second run of a version leaves the pack of the first one."""
        file = PathStr.new(fs.root_dir.path).joinpath('full.pack')
        assert write_pack(file, self._pack(repo)) is True
        data = file_read_bytes(file)
        assert write_pack(file, self._pack(repo)) is False
        assert file_read_bytes(file) == data

    def test_writes_the_pack_of_another_snapshot(self, fs, repo):
        """The pack of another dependency snapshot replaces the file."""
        file = PathStr.new(fs.root_dir.path).joinpath('full.pack')
        assert write_pack(
            file, self._pack(repo, dep_gen=FakeDepGen(PACKDEP_ENTRIES))) is True
        first = file_read_bytes(file)
        assert write_pack(
            file, self._pack(repo, dep_gen=FakeDepGen(PACKDEP_ENTRIES_OTHER))) is True
        assert file_read_bytes(file) != first
        assert PackDecodeBase(file_read_bytes(file)).current_version == 'c2'

    def test_writes_the_pack_of_another_version(self, fs, repo):
        """The pack of another version replaces the file of the earlier one."""
        file = PathStr.new(fs.root_dir.path).joinpath('full.pack')
        assert write_pack(file, self._pack(repo, 'c1')) is True
        first = file_read_bytes(file)
        assert write_pack(file, self._pack(repo)) is True
        assert file_read_bytes(file) != first
        assert PackChecksum.from_file(file).current_version == 'c2'

    def test_replaces_a_file_that_is_not_a_pack(self, fs, repo):
        """A file that holds no pack is replaced by the pack."""
        file = PathStr.new(fs.root_dir.path).joinpath('full.pack')
        atomic_write(file, b'NOPE' * 16)
        assert write_pack(file, self._pack(repo)) is True
        assert PackChecksum.from_file(file).current_version == 'c2'

    def test_replaces_a_truncated_pack(self, fs, repo):
        """A pack that lost bytes is written again."""
        file = PathStr.new(fs.root_dir.path).joinpath('full.pack')
        data = b''.join(self._pack(repo).iter_pack_data())
        atomic_write(file, data[:-1])
        assert write_pack(file, self._pack(repo)) is True
        assert file_read_bytes(file) == data

    def test_not_a_file(self, fs, repo):
        """A folder at the path of a pack is refused, not overwritten."""
        folder = PathStr.new(fs.root_dir.path).joinpath('full.pack')
        fs.create_dir(folder)
        with pytest.raises(ValueError, match='not a file'):
            write_pack(folder, self._pack(repo))
