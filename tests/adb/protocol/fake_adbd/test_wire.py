"""
The bytes of one message of the transport, independently of the client.

The encoder is the device side of the protocol: the header of six little endian
integers, the magic of the command and the checksum of the payload. A test of
the client can only trust it if it is pinned here on its own.
"""

import pytest

from tests.adb.protocol.fake_adbd.wire import AUTH, CLSE, CNXN, HEADER, HEADER_SIZE, OKAY, OPEN, WRTE, encode_message

pytestmark = [
    pytest.mark.parallel,
]


class TestEncodeMessage:
    """One message, header and payload"""

    def test_the_header_of_a_message(self):
        """The six fields follow the transport, the payload follows the header"""
        message = encode_message(OPEN, 7, 8, b'abc')

        value, arg0, arg1, length, checksum, magic = HEADER.unpack(message[:HEADER_SIZE])
        assert value.to_bytes(4, 'little') == OPEN
        assert (arg0, arg1, length) == (7, 8, 3)
        assert checksum == sum(b'abc') & 0xFFFFFFFF
        assert magic == int.from_bytes(OPEN, 'little') ^ 0xFFFFFFFF
        assert message[HEADER_SIZE:] == b'abc'

    def test_an_empty_payload(self):
        """A message without a payload is a header alone"""
        message = encode_message(CLSE, 1, 2)

        assert len(message) == HEADER_SIZE
        _, _, _, length, checksum, _ = HEADER.unpack(message)
        assert length == 0
        assert checksum == 0

    def test_the_checksum_of_binary_bytes(self):
        """The sum is masked to 32 bits, a high byte does not sign it"""
        message = encode_message(WRTE, 1, 2, b'\xff' * 1000)

        assert HEADER.unpack(message[:HEADER_SIZE])[4] == (1000 * 0xFF) & 0xFFFFFFFF

    def test_a_magic_of_the_caller(self):
        """A test may write a magic that is not the one of the command"""
        message = encode_message(CNXN, 0, 0, b'x', magic=0xDEADBEEF)

        assert HEADER.unpack(message[:HEADER_SIZE])[5] == 0xDEADBEEF

    def test_a_checksum_of_the_caller(self):
        """A test may write a checksum that is not the one of the payload"""
        message = encode_message(CNXN, 0, 0, b'x', checksum=0)

        assert HEADER.unpack(message[:HEADER_SIZE])[4] == 0

    def test_a_length_of_the_caller(self):
        """A test may claim a length the payload does not have"""
        message = encode_message(CNXN, 0, 0, b'x', length=0xFFFFFFFF)

        assert HEADER.unpack(message[:HEADER_SIZE])[3] == 0xFFFFFFFF

    @pytest.mark.parametrize('command', [CNXN, AUTH, OPEN, OKAY, CLSE, WRTE])
    def test_every_command_keeps_its_name(self, command):
        """The command is a four byte word, readable as it was written"""
        message = encode_message(command, 0, 0)

        assert HEADER.unpack(message)[0].to_bytes(4, 'little') == command
