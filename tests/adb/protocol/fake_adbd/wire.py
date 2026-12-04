"""
The bytes of the adb transport, transcribed from the protocol description.

The module does not import `alasio.adb.protocol`: a mirror built on the code
under test would repeat the bugs of the client and could never catch one.
"""

from struct import Struct

# Commands of the transport, transcribed from the protocol description rather
# than imported from the client under test
CNXN = b'CNXN'
AUTH = b'AUTH'
OPEN = b'OPEN'
OKAY = b'OKAY'
CLSE = b'CLSE'
WRTE = b'WRTE'

# Header of every message: command, arg0, arg1, data length, data checksum, magic
HEADER = Struct('<6I')
HEADER_SIZE = 24

# Protocol versions, the skipping of the checksum was added in 0x01000001
ADB_VERSION = 0x01000000
ADB_VERSION_SKIP_CHECKSUM = 0x01000001
# Payload of the first version of the transport, accepted by an adbd that does
# not fill the max payload field of its CNXN at all
ADB_MAX_PAYLOAD_V1 = 4096
# Payload a device of this fake accepts, the same constant as the client
ADB_MAX_PAYLOAD = 256 * 1024


def encode_message(command, arg0, arg1, data=b'', magic=None, checksum=None, length=None):
    """
    Encode one message of the adb transport.

    Args:
        command (bytes): Four byte command name, like b'CNXN'
        arg0 (int): First argument of the command
        arg1 (int): Second argument of the command
        data (bytes): Payload of the message
        magic (int): Magic to write instead of the correct one. Defaults to
            None, which writes `command ^ 0xFFFFFFFF`.
        checksum (int): Checksum to write instead of the correct one. Defaults
            to None, which writes the sum of the payload.
        length (int): Length to write instead of the real one. Defaults to None,
            which writes the length of the payload.

    Returns:
        bytes: Header and payload, ready to send
    """
    value = int.from_bytes(command, 'little')
    if magic is None:
        magic = value ^ 0xFFFFFFFF
    if checksum is None:
        checksum = sum(data) & 0xFFFFFFFF
    if length is None:
        length = len(data)
    return HEADER.pack(value, arg0, arg1, length, checksum, magic) + data
