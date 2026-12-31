"""
Read and write the pack files of the pack server.

A pack is only written when the file on the disk does not hold its bytes: the
run encodes the pack and compares it with the file, see pack_changed() and
write_pack(). The bytes of a pack are a function of its inputs, and the inputs
of a version are more than its name: the file list of a dependency pack is the
install tree of its wheel after the cleanup rules of alasio.deploy_dev.cleanup
ran on it, the file list of a repo pack carries the dependency snapshot of the
run. A file that cannot be read, was encoded with another format, packs another
version pair, or was built from another file list is therefore simply a file
whose bytes differ: writing the pack again is the one answer that covers every
one of them.

The comparison needs no field of the pack format: the trailing 20 bytes of a
pack file are the sha1 of everything before them (see
PackEncodeBase.iter_pack_data), so a file of the size of the pack whose body
hashes to the trailing bytes carries the same bytes. Comparing reads the file
once, hashes its body and compares the checksum the last chunk ends with.

This is the server side of the pack front: the client decodes a pack with
alasio/deploy/pack, the server generates and checks the packs, it never unpacks
one. The identity of a pack file is still readable on its own, see
PackChecksum: the release export names the checksum of an index pack the packs
of the workspace hold.

Usage:
    from alasio.deploy_dev.pack_server.pack_check import PackChecksum, write_pack

    checksum = PackChecksum.from_file(file)
    written = write_pack(file, pack)
"""

from hashlib import sha1

from msgspec import Struct

from alasio.deploy.pack.decode_base import PackDecodeError
from alasio.ext.algorithm.vint import decode_vint
from alasio.ext.path.atomic import atomic_open, atomic_write_stream

# bytes read first from a pack file: the header, the length vint of the index
# section and the two version parts behind it. A version is a commit sha1, the
# parts are short: a longer one is not the pack of a version and is refused
HEAD_SIZE = 256

# the bytes a pack file ends with: the sha1 of everything before them, the
# trailing checksum PackEncodeBase.iter_pack_data yields last
PACK_TAIL_SIZE = 20


class PackChecksum(Struct):
    """
    Identity of a pack file: its format version, its versions, its checksum.

    Attributes:
        pack_version (int): PACK format version, 0~255, the single header byte
            behind b'PACK'
        current_version (str): Version the pack packs, e.g. the commit sha1
        old_version (str): Version the pack updates from, empty in a full pack
        index_checksum (bytes): The 20 bytes checksum digest of the index
            section, the bytes PackEncodeBase.latest_pack() appends to the
            version; the hex form of the same digest is the index_checksum of
            the client decoder
    """

    pack_version: int
    current_version: str
    old_version: str
    index_checksum: bytes

    @classmethod
    def from_file(cls, file):
        """
        Read the identity of a pack file.

        Only the index section is read: the header, the length vint it starts
        with, the version parts and the trailing 20 bytes checksum; the data
        section of a full pack, tens of MB of the real repo, is never read.

        Args:
            file (str): Path of a pack file

        Returns:
            PackChecksum: Identity of the pack

        Raises:
            OSError: If the file cannot be read
            PackDecodeError: If the file is not a pack, or is shorter than
                its index section
        """
        return read_pack_index(file)[0]


def read_pack_index(file):
    """
    Read the identity of a pack and its index pack prefix.

    The index pack prefix is the header plus the index section, exactly the
    bytes a PackDecodeBase needs to decode the records without a data section.

    Args:
        file (str): Path of a pack file

    Returns:
        tuple[PackChecksum, bytes]: Identity of the pack, and its index pack
            prefix (header + index section)

    Raises:
        OSError: If the file cannot be read
        PackDecodeError: If the file is not a pack, or is shorter than its
            index section
    """
    with atomic_open(file, 'rb') as f:
        head = f.read(HEAD_SIZE)
        pack_version, index_end = _read_header(file, head)
        # the index section of a full pack of the real repo is a few
        # hundred KB: read the rest of it, the version parts and the
        # checksum are in it
        data = head + f.read(max(0, index_end - len(head)))
    if len(data) < index_end:
        raise PackDecodeError(
            f'Failed to read the pack: the file ends before its index section: "{file}"')
    # head is a fixed 256 bytes and can carry the start of the data section
    # when the index section is shorter: the decoder needs exactly the index
    # pack prefix, not the read buffer
    index_data = bytes(data[:index_end])
    section = index_data[5:index_end]
    current_version, old_version = _read_versions(file, section)
    return PackChecksum(
        pack_version=pack_version,
        current_version=current_version,
        old_version=old_version,
        # the checksum is the trailing 20 bytes of the index section
        index_checksum=bytes(section[-20:]),
    ), index_data


def _read_header(file, head):
    """
    Read the pack format version and the end of the index section.

    Args:
        file (str): Path of the pack file, for the error message
        head (bytes): Front of the pack file

    Returns:
        tuple[int, int]: (pack format version, byte offset behind the index
            section)

    Raises:
        PackDecodeError: If the file is not a pack, or the length vint of the
            index section is malformed
    """
    if len(head) < 5 or head[:4] != b'PACK':
        raise PackDecodeError(
            f'Failed to read the pack: not a pack file: {head[:4]!r}, "{file}"')
    # the version is one byte in the pack file, an int on the Python side
    pack_version = head[4]
    try:
        length, read = decode_vint(head[5:])
    except ValueError as e:
        raise PackDecodeError(
            f'Failed to read the pack: index section length: {e}, "{file}"') from e
    index_end = 5 + read + length
    if index_end < 25:
        # the index section carries at least its trailing 20 bytes checksum
        raise PackDecodeError(
            f'Failed to read the pack: index section of {index_end - 5} bytes, "{file}"')
    return pack_version, index_end


def _read_versions(file, section):
    """
    Read the two version parts of the index section of a pack.

    The section starts with its own length vint, then the current version and
    the version to update from, each one a length prefixed utf-8 string, see
    PackEncodeBase.iter_packidx_data.

    Args:
        file (str): Path of the pack file, for the error message
        section (bytes | bytearray): Index section of the pack, from its length
            vint to its trailing checksum

    Returns:
        tuple[str, str]: (current version, old version, empty in a full pack)

    Raises:
        PackDecodeError: If a version part is truncated or malformed
    """
    offset = 0
    try:
        _, read = decode_vint(section[offset:])
    except ValueError as e:
        raise PackDecodeError(
            f'Failed to read the pack: index data length: {e}, "{file}"') from e
    offset += read
    versions = []
    for _ in range(2):
        try:
            length, read = decode_vint(section[offset:])
        except ValueError as e:
            raise PackDecodeError(
                f'Failed to read the pack: version length: {e}, "{file}"') from e
        offset += read
        end = offset + length
        if end > len(section):
            raise PackDecodeError(
                f'Failed to read the pack: version part out of range: '
                f'{end} > {len(section)}, "{file}"')
        versions.append(bytes(section[offset:end]).decode('utf-8', errors='replace'))
        offset = end
    return versions[0], versions[1]


def same_pack(file, checksum, size):
    """
    Whether a pack file holds the bytes of the pack with this checksum and size.

    The trailing 20 bytes of a pack file are the sha1 of everything before them
    (PackEncodeBase.iter_pack_data). The file is read in one pass of chunks:
    every chunk a next one follows is a part of the body and is hashed, and the
    last chunk ends with the checksum of the pack. A file that is missing, of
    another size, truncated, longer than the pack, encoded with another pack
    format, packing another version pair, built from another file list, or
    damaged in any byte of its body answers False.

    The checksum the file stores proves nothing of the bytes in front of it: the
    body of the file of an unchanged run is read and hashed, which is the price
    of the answer.

    Args:
        file (str | PathStr): Path of the pack file
        checksum (bytes): The trailing 20 bytes checksum of the pack
        size (int): Size of the pack in bytes

    Returns:
        bool: True when the file on the disk holds exactly these bytes

    Raises:
        ValueError: If the path exists but is not a file
        OSError: If the file cannot be read
    """
    # the smallest pack is a header and an index section, no file of the size
    # of a checksum alone holds one
    if size < PACK_TAIL_SIZE:
        return False
    try:
        with atomic_open(file, 'rb') as f:
            digest = sha1()
            total = 0
            prev = b''
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                if prev:
                    # a chunk with another behind it is a part of the body
                    digest.update(prev)
                    total += len(prev)
                prev = chunk
            # the last chunk ends with the checksum of the pack, the bytes in
            # front of it are the end of the body
            total += len(prev)
            digest.update(prev[:-PACK_TAIL_SIZE])
            return (
                total == size
                and prev[-PACK_TAIL_SIZE:] == checksum
                and digest.digest() == checksum
            )
    except FileNotFoundError:
        # a pack that is not there yet is the pack of the first run
        return False
    except IsADirectoryError:
        raise ValueError(f'Pack path exists but is not a file: "{file}"') from None


def pack_changed(file, pack):
    """
    Whether the pack file has to be written for the pack an encoder makes.

    The pack is encoded to answer: the rows of its bytes are consumed and
    dropped, so nothing is written on the disk. The cost is the encoding of the
    pack, which is what a run has to pay anyway to learn whether the file on
    the disk is still the pack of its inputs, see write_pack().

    Args:
        file (str | PathStr): Path of the pack file
        pack (PackEncodeBase): The pack to encode, e.g. a PackFull, a PackWheel
            or an update pack; its rows are emitted, nothing of it is written

    Returns:
        bool: True when the file on the disk is not this pack

    Raises:
        ValueError: If the path exists but is not a file
        OSError: If the file cannot be read
    """
    size = 0
    for row in pack.iter_pack_data():
        size += len(row)
    return not same_pack(file, pack.full_pack_checksum, size)


def write_pack(file, pack):
    """
    Write the pack of an encoder to a file, unless the file already holds it.

    A file of the same bytes is left as it is: an unchanged run does not write
    its packs again, and a file the client of a mirror serves byte for byte
    stays where it is. Every other file is replaced atomically, see
    atomic_write_stream: a failed write never leaves a truncated pack at the
    final path.

    Args:
        file (str | PathStr): Path of the pack file, its folder is created
        pack (PackEncodeBase): The pack to encode and write

    Returns:
        bool: True when the file was written, False when it already held the
            bytes of the pack

    Raises:
        ValueError: If the path exists but is not a file
        OSError: If the file cannot be written
    """
    if not pack_changed(file, pack):
        return False
    atomic_write_stream(file, pack.iter_pack_data())
    return True
