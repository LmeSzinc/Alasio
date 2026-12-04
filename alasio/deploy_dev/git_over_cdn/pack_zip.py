"""
The two members of an update pack, written and read as one zip.

An update pack is a zip of exactly two members: the pack of the range
`latest ^ old`, and its idx. A client downloads the zip and unpacks the two
members into `.git/objects/pack/`, so the names inside the archive are part of
the client contract and come from the version a client updates to, never from
the checksum of the pack.

PackIdxZipWriter writes the archive atomically: the members are already bytes
in memory, and the target file appears whole or not at all. Every field that
reaches the bytes is fixed, so the same pack and idx always produce the same
zip, and the time of the members names the version the zip belongs to.

PackIdxZipReader is the check of an archive already on the disk: reading it IS
the proof, because the only reason to open one is to decide whether it is the
artifact of a version pair. The reader proves two things and answers a
ZipCheck, or raises:

1. the members: exactly the two a client looks up by name, and each long
   enough to carry its own twenty byte trailer;
2. the SHA-1 chain: the pack ends with the sha1 of its own content, the idx
   carries that checksum before its own trailing sha1. A damaged or truncated
   byte of either member breaks one of the equalities, and a pack paired with
   the idx of another pack breaks the middle one.

Nothing outside the zip is read: no record of an earlier run is consulted, so a
clean CI directory behaves like a warm one. The archive is opened once, and the
bytes of both members are handed out with the verdict, so a caller that needs
the pack itself pays no second read, and no file handle is held once the reader
is built.

The reader proves what the bytes of the zip can prove on their own. Whether the
pack is the artifact of a version pair is a question about the objects of a
repository, and is asked of the object set, not of the archive.

Usage:
    from alasio.deploy_dev.git_over_cdn.pack_zip import PackIdxZipReader, PackIdxZipWriter

    PackIdxZipWriter(file, latest, zip_time).write(pack, idx)
    reader = PackIdxZipReader(file, latest)
    if reader.check.pack_sha1 == expected:
        keep the archive
"""

import hashlib
import io
import zipfile

import msgspec

from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_write_stream

# names of the two members, the ones a client looks up by the version it
# updates to
PACK_MEMBER = 'pack-{latest}.pack'
IDX_MEMBER = 'pack-{latest}.idx'

# bytes of the archive yielded at a time to the atomic write
ZIP_CHUNK = 1 << 18

# a pack and an idx end with the sha1 of their own content, twenty bytes each
TRAILER_SIZE = 20

# the idx carries the checksum of its pack in front of its own trailer, so the
# last forty bytes of an idx hold both
TAIL_SIZE = TRAILER_SIZE * 2

# mode of a member: a pack and an idx are read, never executed, and a fixed
# mode keeps the bytes of the archive the same on every system
FILE_MODE = 0o644

# create_system of a member: UNIX, so the same archive is produced on Windows,
# Mac and Linux and the external attributes are read as a posix mode
CREATE_SYSTEM_UNIX = 3


class PackCheckError(Exception):
    """
    Raised when an archive is not the update pack of a version pair.

    An archive that fails the check is not an error of the run: the caller
    builds the pair again, because a zip on the disk is the output of a build
    and not an input of it.
    """


class ZipCheck(msgspec.Struct):
    """
    What PackIdxZipReader proved about one archive.

    The values are the result of the check: they are not stored in the
    artifact, the manifest or any record of the run. A caller that needs a
    digest of the file for the transport computes it at publish time and does
    not store it either.

    Attributes:
        pack_size (int): Size of the pack member, in bytes
        idx_size (int): Size of the idx member, in bytes
        pack_sha1 (str): Trailing checksum of the pack, hex
        idx_sha1 (str): Trailing sha1 of the idx, hex
    """
    pack_size: int
    idx_size: int
    pack_sha1: str
    idx_sha1: str


def _member_info(name, zip_time):
    """
    The ZipInfo of one member, with metadata fixed rather than dated now.

    zipfile.writestr() with a file name writes the current time and mode 0o600:
    two builds of the same pair would differ in bytes, and an extractor that
    honours the permission bits would create a file only its owner can write.
    Every field that reaches the bytes of the archive is set here.

    Args:
        name (str): Member name in the archive
        zip_time (tuple[int, int, int, int, int, int]): DOS date and time of
            the member, the commit time of the latest version

    Returns:
        zipfile.ZipInfo: The member to write
    """
    info = zipfile.ZipInfo(filename=name, date_time=zip_time)
    # the pack is already compressed, deflating it again spends CPU for under
    # 1% of size
    info.compress_type = zipfile.ZIP_STORED
    info.create_system = CREATE_SYSTEM_UNIX
    info.external_attr = FILE_MODE << 16
    return info


class PackIdxZipWriter:
    """
    Write the update pack of one version as one zip, atomically.

    The archive holds exactly the two members a client looks up, in the order
    pack then idx, and is written to a tmp file of the target: an interrupted
    write leaves at most that tmp file, and never a partial zip under the name
    a client downloads.

    A written zip is not read back by the writer. The pack came from git for
    this very pair, so an artifact a build produced is correct by construction,
    and the proof that the writer produces a readable archive is a test, not a
    step of every run.
    """

    def __init__(self, file, latest, zip_time):
        """
        Args:
            file (str | PathStr): Path of the zip to write, created with its
                folder
            latest (str): Version sha1 the member names carry
            zip_time (tuple[int, int, int, int, int, int]): DOS date and time
                of every member, the commit time of the latest version
        """
        self.file = PathStr.new(file)
        self.latest = latest
        self.zip_time = zip_time

    @property
    def pack_name(self):
        """
        Returns:
            str: Name of the pack member, 'pack-{latest}.pack'
        """
        return PACK_MEMBER.format(latest=self.latest)

    @property
    def idx_name(self):
        """
        Returns:
            str: Name of the idx member, 'pack-{latest}.idx'
        """
        return IDX_MEMBER.format(latest=self.latest)

    def write(self, pack, idx):
        """
        Write the archive of one pair to the target file.

        Args:
            pack (bytes): The pack, header to trailing checksum
            idx (bytes): Its idx, including its own trailing sha1

        Returns:
            None

        Raises:
            OSError: If the file cannot be written or replaced
        """
        atomic_write_stream(self.file, self._iter_zip(pack, idx))

    def _iter_zip(self, pack, idx):
        """
        The bytes of the archive, as the chunks the atomic write consumes.

        The archive is collected in memory because zipfile writes to a file
        object and the atomic write takes an iterable: the zip of the largest
        pack is tens of megabytes, next to the pack and the idx already in
        memory, so the second buffer costs no more than a second disk pass.

        Args:
            pack (bytes): The pack
            idx (bytes): Its idx

        Yields:
            bytes: Chunks of the zip, in order
        """
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, mode='w') as archive:
            archive.writestr(_member_info(self.pack_name, self.zip_time), pack)
            archive.writestr(_member_info(self.idx_name, self.zip_time), idx)
        data = buffer.getvalue()
        for start in range(0, len(data), ZIP_CHUNK):
            yield data[start:start + ZIP_CHUNK]


class PackIdxZipReader:
    """
    Read and prove the update pack of one version from a zip on the disk.

    The reader answers what the archive is, and the answer is the check: the
    construction either returns an object that carries a ZipCheck and the bytes
    it read, or raises. A caller cannot obtain the pack of a zip without
    proving it first, so a caller that keeps an archive and a caller that audits
    one ask the same question of the same object.

    Attributes:
        file (PathStr): Path of the zip that was read
        latest (str): Version sha1 the member names must carry
        check (ZipCheck): What the archive proved, set by the constructor
        pack_data (bytes): The pack member, as read for the check
        idx_data (bytes): The idx member, as read for the check
    """

    def __init__(self, file, latest):
        """
        Args:
            file (str | PathStr): Path of the zip to read
            latest (str): Version sha1 the member names must carry

        Raises:
            FileNotFoundError: If there is no file at the path
            PackCheckError: If the file is not a readable zip, does not hold
                exactly 'pack-{latest}.pack' and 'pack-{latest}.idx', a member
                is too short to carry its trailer, or a checksum of the chain
                does not match
        """
        self.file = PathStr.new(file)
        self.latest = latest
        self.check, self.pack_data, self.idx_data = self._read()

    def __repr__(self):
        return f'<PackIdxZipReader of "{self.file}", latest={self.latest}>'

    @property
    def pack_name(self):
        """
        Returns:
            str: Name of the pack member, 'pack-{latest}.pack'
        """
        return PACK_MEMBER.format(latest=self.latest)

    @property
    def idx_name(self):
        """
        Returns:
            str: Name of the idx member, 'pack-{latest}.idx'
        """
        return IDX_MEMBER.format(latest=self.latest)

    def _read(self):
        """
        Open the archive once, read both members, and prove the pair.

        The archive is closed before this method returns: a reader that kept the
        handle would block the removal of an artifact on Windows, and the bytes
        of the two members are what the next step of a keep decision needs
        anyway, so reading them here is the only read of the file.

        Returns:
            tuple[ZipCheck, bytes, bytes]: What the pair proved, and the bytes
                of the pack and of the idx

        Raises:
            FileNotFoundError: If there is no file at the path
            PackCheckError: If the archive is not the update pack of the
                version, see the class docstring
        """
        try:
            with zipfile.ZipFile(self.file) as archive:
                names = archive.namelist()
                if len(names) != 2 or set(names) != {self.pack_name, self.idx_name}:
                    raise PackCheckError(
                        f'The update zip "{self.file}" must hold exactly {self.pack_name} '
                        f'and {self.idx_name}, it holds {names}')
                pack_data = archive.read(self.pack_name)
                idx_data = archive.read(self.idx_name)
        except FileNotFoundError:
            # a zip that is not there yet is the caller's answer to give, the
            # run that keeps an artifact and the run that builds one both have
            # a branch for a pair that does not exist
            raise
        except (OSError, zipfile.BadZipFile) as e:
            raise PackCheckError(f'Not a readable zip: "{self.file}": {e}') from None
        return self._prove(pack_data, idx_data), pack_data, idx_data

    def _prove(self, pack_data, idx_data):
        """
        Prove the SHA-1 chain of the pair, the bytes already in hand.

        Args:
            pack_data (bytes): The pack member
            idx_data (bytes): The idx member

        Returns:
            ZipCheck: Sizes and checksums of the two members

        Raises:
            PackCheckError: If a member is too short to carry its trailer, or a
                checksum of the chain does not match
        """
        for name, data, minimum in (
                (self.pack_name, pack_data, TRAILER_SIZE),
                (self.idx_name, idx_data, TAIL_SIZE)):
            if len(data) < minimum:
                raise PackCheckError(
                    f'Member {name} is too short to carry its trailer: '
                    f'{len(data)} bytes, "{self.file}"')

        # the pack: sha1(everything but the trailer) is the trailer itself
        pack_sha1 = pack_data[-TRAILER_SIZE:]
        pack_digest = hashlib.sha1(memoryview(pack_data)[:-TRAILER_SIZE]).digest()
        if pack_digest != pack_sha1:
            raise PackCheckError(
                f'The pack of "{self.file}" does not match its trailing checksum: '
                f'content={pack_digest.hex()}, trailer={pack_sha1.hex()}')
        # the idx: its own trailer, and the checksum of the pack it describes
        idx_sha1 = idx_data[-TRAILER_SIZE:]
        idx_digest = hashlib.sha1(memoryview(idx_data)[:-TRAILER_SIZE]).digest()
        if idx_digest != idx_sha1:
            raise PackCheckError(
                f'The idx of "{self.file}" does not match its trailing sha1: '
                f'content={idx_digest.hex()}, trailer={idx_sha1.hex()}')
        if idx_data[-TAIL_SIZE:-TRAILER_SIZE] != pack_sha1:
            raise PackCheckError(
                f'The idx of "{self.file}" names another pack: '
                f'idx={idx_data[-TAIL_SIZE:-TRAILER_SIZE].hex()}, pack={pack_sha1.hex()}')

        return ZipCheck(
            pack_size=len(pack_data),
            idx_size=len(idx_data),
            pack_sha1=pack_sha1.hex(),
            idx_sha1=idx_sha1.hex(),
        )
