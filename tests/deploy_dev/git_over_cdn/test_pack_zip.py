"""
Tests of `PackIdxZipWriter` and `PackIdxZipReader`, the two members as one zip.

The writer is the only place a zip of an update pack is produced, so its
metadata is pinned field by field here: the shape of the archive is a client
contract, and a field that starts following the clock of the machine would
make two builds of one pair differ in bytes.

The reader is also the check of an archive on the disk, so the pairs here are
hand built: a valid one, and one broken in exactly one place per test, which a
pack built by git cannot be. The bytes of the payload never have to be a real
git object store, the reader answers the structure and the SHA-1 chain of the
pair, and the commit graph of a pack is the judgement of the pack scanner.
"""
import hashlib
import zipfile

import pytest

from alasio.deploy_dev.git_over_cdn.pack_zip import (
    IDX_MEMBER, PACK_MEMBER, TRAILER_SIZE, PackCheckError, PackIdxZipReader, PackIdxZipWriter, ZipCheck
)
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

LATEST = 'a' * 40
OTHER = 'b' * 40
ZIP_TIME = (2020, 9, 13, 12, 26, 40)

# content of a member, the reader never parses it
PAYLOAD = b'objects of the range\n'


def make_pair(payload=PAYLOAD):
    """
    A pack and its idx, with the trailers a real pair carries.

    Args:
        payload (bytes): Content of the pack between its header and trailer

    Returns:
        tuple[bytes, bytes]: The pack and its idx
    """
    pack = b'PACK' + payload
    pack += hashlib.sha1(pack).digest()
    idx = b'\xfftOc\x00\x00\x00\x02' + b'\x00' * 20 + pack[-TRAILER_SIZE:]
    idx += hashlib.sha1(idx).digest()
    return pack, idx


def write_zip(file, members, zip_time=ZIP_TIME):
    """
    Write a zip of the given members, the way a broken artifact can be built.

    Args:
        file (str | PathStr): Path of the zip
        members (list[tuple[str, bytes]]): Name and content of every member
        zip_time (tuple[int, int, int, int, int, int]): DOS date and time of
            every member. Defaults to ZIP_TIME
    """
    with zipfile.ZipFile(file, mode='w') as archive:
        for name, data in members:
            info = zipfile.ZipInfo(filename=name, date_time=zip_time)
            info.compress_type = zipfile.ZIP_STORED
            archive.writestr(info, data)


def members_of(pack, idx, latest=LATEST):
    """
    Args:
        pack (bytes): The pack member
        idx (bytes): The idx member
        latest (str): Version the member names carry. Defaults to LATEST

    Returns:
        list[tuple[str, bytes]]: The two members of an update pack
    """
    return [(PACK_MEMBER.format(latest=latest), pack), (IDX_MEMBER.format(latest=latest), idx)]


@pytest.fixture
def pair():
    """
    Returns:
        tuple[bytes, bytes]: A valid pack and its idx
    """
    return make_pair()


@pytest.fixture
def file(fs, run_dir):
    """
    Returns:
        PathStr: Path of a zip that does not exist yet
    """
    return run_dir.joinpath(f'{LATEST}.zip')


class TestWriter:
    def test_the_archive_holds_the_two_members(self, file, pair):
        """The names are the client contract, the content is the bytes written."""
        pack, idx = pair

        PackIdxZipWriter(file, LATEST, ZIP_TIME).write(pack, idx)

        with zipfile.ZipFile(file) as archive:
            assert archive.namelist() == [
                PACK_MEMBER.format(latest=LATEST),
                IDX_MEMBER.format(latest=LATEST),
            ]
            assert archive.read(PACK_MEMBER.format(latest=LATEST)) == pack
            assert archive.read(IDX_MEMBER.format(latest=LATEST)) == idx

    def test_the_member_names_come_from_the_version(self, file):
        """The writer names the members after the version it is given."""
        writer = PackIdxZipWriter(file, LATEST, ZIP_TIME)

        assert writer.pack_name == f'pack-{LATEST}.pack'
        assert writer.idx_name == f'pack-{LATEST}.idx'

    def test_every_member_carries_the_given_time(self, file, pair):
        """The time is the commit time of the version, never the clock of the build."""
        PackIdxZipWriter(file, LATEST, ZIP_TIME).write(*pair)

        with zipfile.ZipFile(file) as archive:
            for info in archive.infolist():
                assert info.date_time == ZIP_TIME

    def test_the_members_are_stored_and_readable(self, file, pair):
        """A pack is compressed already, and a fixed posix mode survives an extractor."""
        PackIdxZipWriter(file, LATEST, ZIP_TIME).write(*pair)

        with zipfile.ZipFile(file) as archive:
            for info in archive.infolist():
                assert info.compress_type == zipfile.ZIP_STORED
                assert info.create_system == 3
                assert info.external_attr >> 16 == 0o644

    def test_the_same_bytes_produce_the_same_zip(self, file, pair):
        """Two builds of one pair write one archive, so an upload can be skipped."""
        writer = PackIdxZipWriter(file, LATEST, ZIP_TIME)
        writer.write(*pair)
        first = file.atomic_read_bytes()

        writer.write(*pair)

        assert file.atomic_read_bytes() == first

    def test_a_failed_write_creates_no_target(self, file, pair, monkeypatch):
        """The target appears whole or not at all, never as a partial zip."""
        from alasio.deploy_dev.git_over_cdn import pack_zip as module

        def fail(*args, **kwargs):
            raise OSError('disk full')

        monkeypatch.setattr(module, 'atomic_write_stream', fail)

        with pytest.raises(OSError, match='disk full'):
            PackIdxZipWriter(file, LATEST, ZIP_TIME).write(*pair)

        assert not file.exists()


class TestReaderWhenValid:
    def test_a_pair_answers_its_sizes_and_checksums(self, file, pair):
        """Reading is the check: a proven pair answers what it proved."""
        pack, idx = pair
        write_zip(file, members_of(pack, idx))

        reader = PackIdxZipReader(file, LATEST)

        assert isinstance(reader.check, ZipCheck)
        assert reader.check.pack_size == len(pack)
        assert reader.check.idx_size == len(idx)
        assert reader.check.pack_sha1 == pack[-TRAILER_SIZE:].hex()
        assert reader.check.idx_sha1 == idx[-TRAILER_SIZE:].hex()

    def test_an_empty_pack_is_still_a_pair(self, file):
        """A range of no object is a pack of no object, and a client can read it."""
        pack, idx = make_pair(payload=b'')
        write_zip(file, members_of(pack, idx))

        reader = PackIdxZipReader(file, LATEST)

        assert reader.check.pack_size == len(pack)

    def test_the_bytes_come_back_whole(self, file, pair):
        """The reader hands out the two members it read for the check."""
        pack, idx = pair
        PackIdxZipWriter(file, LATEST, ZIP_TIME).write(pack, idx)

        reader = PackIdxZipReader(file, LATEST)

        assert reader.pack_name == f'pack-{LATEST}.pack'
        assert reader.idx_name == f'pack-{LATEST}.idx'
        assert reader.pack_data == pack
        assert reader.idx_data == idx
        assert reader.check.pack_size == len(reader.pack_data)
        assert reader.check.idx_size == len(reader.idx_data)

    def test_the_reader_holds_no_handle_on_the_file(self, file, pair):
        """
        The archive is closed once the pair is read.

        An artifact is removed by the cleanup of the run, and on Windows an open
        handle would refuse the removal until the process ends.
        """
        PackIdxZipWriter(file, LATEST, ZIP_TIME).write(*pair)
        reader = PackIdxZipReader(file, LATEST)

        file.atomic_remove()

        assert not file.exists()
        assert reader.pack_data == pair[0]


class TestReaderWhenBroken:
    def test_a_missing_member(self, file, pair):
        """A zip without the idx is not an artifact a client can install."""
        pack, idx = pair
        write_zip(file, members_of(pack, idx)[:1])

        with pytest.raises(PackCheckError, match='must hold exactly'):
            PackIdxZipReader(file, LATEST)

    def test_an_extra_member(self, file, pair):
        """A third member is not part of the contract, whatever it holds."""
        pack, idx = pair
        write_zip(file, members_of(pack, idx) + [('info.json', b'{}')])

        with pytest.raises(PackCheckError, match='must hold exactly'):
            PackIdxZipReader(file, LATEST)

    def test_members_named_for_another_version(self, file, pair):
        """The client looks the two members up by the version it updates to."""
        pack, idx = pair
        write_zip(file, members_of(pack, idx, latest=OTHER))

        with pytest.raises(PackCheckError, match='must hold exactly'):
            PackIdxZipReader(file, LATEST)

    def test_an_empty_member(self, file):
        """A member of no byte cannot be a pack or an idx."""
        write_zip(file, members_of(b'', b''))

        with pytest.raises(PackCheckError, match='too short'):
            PackIdxZipReader(file, LATEST)

    def test_a_changed_pack_byte(self, file, pair):
        """One byte of the pack breaks the sha1 of its own content."""
        pack, idx = pair
        damaged = bytearray(pack)
        damaged[len(pack) // 2] ^= 0xFF
        write_zip(file, members_of(bytes(damaged), idx))

        with pytest.raises(PackCheckError, match='trailing checksum'):
            PackIdxZipReader(file, LATEST)

    def test_a_truncated_pack(self, file, pair):
        """A pack cut short is caught by the same chain, not read as a smaller one."""
        pack, idx = pair
        write_zip(file, members_of(pack[:-5], idx))

        with pytest.raises(PackCheckError, match='trailing checksum'):
            PackIdxZipReader(file, LATEST)

    def test_a_changed_idx_byte(self, file, pair):
        """The idx is signed by its own trailer, so damage to it is caught too."""
        pack, idx = pair
        damaged = bytearray(idx)
        damaged[30] ^= 0xFF
        write_zip(file, members_of(pack, bytes(damaged)))

        with pytest.raises(PackCheckError, match='does not match its trailing sha1'):
            PackIdxZipReader(file, LATEST)

    def test_an_idx_of_another_pack(self, file):
        """Two whole files of two builds are not a pair, the middle link catches it."""
        pack, _ = make_pair()
        _, other_idx = make_pair(payload=b'another range\n')
        write_zip(file, members_of(pack, other_idx))

        with pytest.raises(PackCheckError, match='names another pack'):
            PackIdxZipReader(file, LATEST)

    def test_not_a_zip(self, file):
        """A file that is not an archive is refused before anything is read."""
        file.atomic_write(b'not a zip')

        with pytest.raises(PackCheckError, match='Not a readable zip'):
            PackIdxZipReader(file, LATEST)

    def test_a_missing_file(self, file):
        """A zip that is not there is not a pair either, and says why."""
        with pytest.raises(FileNotFoundError):
            PackIdxZipReader(file, LATEST)
