"""
The service semantics shared by the two device layers.

`fake_adbd.model` decides which service a device creates, how the output of a
command is framed and what the device records. Both the memory device and the
socket device inherit it, so this file is where those rules are pinned.
"""

import os

import pytest

from tests.adb.protocol.fake_adbd.model import (
    DEFAULT_BANNER, LEGACY_BANNER, FakeAdbdModel, ServiceRefused, ShellReply, shell_v2_stream, split_service
)

pytestmark = [
    pytest.mark.parallel,
]

# Packet ids of the shell protocol v2, transcribed from the protocol description
STDOUT = 1
STDERR = 2
EXIT = 3


class TestSplitService:
    """A service name, split the way adbd parses it"""

    @pytest.mark.parametrize('service, expected', [
        ('shell:echo hi', ('shell', [], 'echo hi')),
        ('shell,v2:echo hi', ('shell', ['v2'], 'echo hi')),
        ('shell,v2,raw:cat', ('shell', ['v2', 'raw'], 'cat')),
        ('shell', ('shell', [], None)),
        ('shell,v2', ('shell', ['v2'], None)),
        ('sync:', ('sync', [], '')),
        ('sync:send', ('sync', [], 'send')),
    ])
    def test_the_parts_of_a_service(self, service, expected):
        """The name, the options and the command are split at the first colon"""
        assert split_service(service) == expected


class TestShellV2Stream:
    """The output of a shell v2 command, framed by the shell protocol"""

    def test_a_command_without_output(self):
        """A silent command is the frame of its exit code alone"""
        assert shell_v2_stream() == bytes([EXIT]) + (1).to_bytes(4, 'little') + bytes([0])

    def test_the_two_channels_and_the_exit_code(self):
        """stdout, stderr and the exit code are framed in the order they were sent"""
        assert shell_v2_stream(b'out', b'err', 0x2A) == (
            bytes([STDOUT]) + (3).to_bytes(4, 'little') + b'out'
            + bytes([STDERR]) + (3).to_bytes(4, 'little') + b'err'
            + bytes([EXIT]) + (1).to_bytes(4, 'little') + bytes([0x2A])
        )

    def test_a_payload_larger_than_a_frame(self):
        """A payload is split into frames of the frame size"""
        assert shell_v2_stream(b'abcde', frame_size=2) == (
            bytes([STDOUT]) + (2).to_bytes(4, 'little') + b'ab'
            + bytes([STDOUT]) + (2).to_bytes(4, 'little') + b'cd'
            + bytes([STDOUT]) + (1).to_bytes(4, 'little') + b'e'
            + bytes([EXIT]) + (1).to_bytes(4, 'little') + bytes([0])
        )

    def test_the_exit_code_is_one_byte(self):
        """A code outside of a byte is masked, the field is one byte wide"""
        assert shell_v2_stream(exitcode=0x142).endswith(bytes([EXIT]) + (1).to_bytes(4, 'little') + bytes([0x42]))


class TestOpenService:
    """Which service the device creates and what it answers"""

    def test_the_output_of_a_shell_v1_stream_merges_the_channels(self):
        """A device without shell_v2 has no separate stderr, adbd merges them"""
        model = FakeAdbdModel(responder=lambda command, shell_v2: ShellReply(stdout=b'out', stderr=b'err'))

        session = model.open_service('shell:cmd')

        assert session.payload == b'outerr'
        assert session.close is True

    def test_the_output_of_a_shell_v2_stream_is_framed(self):
        """A device with shell_v2 frames the two channels and the exit code"""
        model = FakeAdbdModel(responder=lambda command, shell_v2: ShellReply(stdout=b'out', stderr=b'err', exitcode=3))

        session = model.open_service('shell,v2:cmd')

        assert session.payload == (
            bytes([STDOUT]) + (3).to_bytes(4, 'little') + b'out'
            + bytes([STDERR]) + (3).to_bytes(4, 'little') + b'err'
            + bytes([EXIT]) + (1).to_bytes(4, 'little') + bytes([3])
        )

    def test_the_responder_sees_the_command_and_the_protocol(self):
        """The command and the flag of the stream are what the answer is built from"""
        calls = []

        def responder(command, shell_v2):
            calls.append((command, shell_v2))
            return ShellReply()

        model = FakeAdbdModel(responder=responder)
        model.open_service('shell,v2,raw:cat')

        assert calls == [('cat', True)]

    def test_a_service_the_device_does_not_know(self):
        """adbd creates shell only here, another service is refused"""
        model = FakeAdbdModel()

        with pytest.raises(ServiceRefused):
            model.open_service('sync:send')

    def test_a_service_the_device_refuses(self):
        """The refuse callback decides a service of the shell itself"""
        model = FakeAdbdModel(refuse=lambda service: service.startswith('shell:rm'))

        with pytest.raises(ServiceRefused):
            model.open_service('shell:rm -rf /')
        assert model.open_service('shell:echo hi')

    def test_a_stream_the_device_leaves_open(self):
        """A reply may keep the stream open, so a host can time out on it"""
        model = FakeAdbdModel(responder=lambda command, shell_v2: ShellReply(stdout=b'x', close=False))

        session = model.open_service('shell:cat')

        assert session.payload == b'x'
        assert session.close is False

    def test_the_delay_of_an_answer_is_kept(self):
        """A reply that takes time carries the delay of the responder"""
        model = FakeAdbdModel(responder=lambda command, shell_v2: ShellReply(delay=0.5))

        assert model.open_service('shell:slow').delay == 0.5


class TestRecordings:
    """What the device keeps for a test to read"""

    def test_the_service_recordings(self):
        """Every OPEN, WRTE and CLSE of the host is kept in order"""
        model = FakeAdbdModel()

        model.record_open('shell:a')
        model.record_open('shell:b')
        assert model.record_write(b'one') == 1
        assert model.record_write(b'two') == 2
        model.record_client_close(1, 1001)
        model.record_client_close(2, 1002)

        assert model.opens == ['shell:a', 'shell:b']
        assert model.writes == [b'one', b'two']
        assert model.client_closes == [(1, 1001), (2, 1002)]

    def test_the_default_responder_writes_nothing(self):
        """A device without a responder answers every command with silence"""
        model = FakeAdbdModel()

        assert model.open_service('shell:true').payload == b''
        assert model.open_service('shell,v2:true').payload == (
            bytes([EXIT]) + (1).to_bytes(4, 'little') + bytes([0])
        )


class TestMirrorBoundary:
    """The device side never imports the code under test"""

    @pytest.mark.parametrize('module', ['wire.py', 'model.py', 'socket.py', 'process.py'])
    def test_the_module_does_not_import_the_client(self, module):
        """A mirror built on the client would repeat its bugs, so it imports none of it"""
        path = os.path.join(os.path.dirname(__file__), module)
        with open(path, encoding='utf-8') as f:
            source = f.read()

        assert 'import alasio.adb.protocol' not in source
        assert 'from alasio.adb.protocol' not in source


class TestBanners:
    """The banners of a modern and an old device"""

    def test_the_default_banner_lists_shell_v2(self):
        """The default device is a modern one"""
        assert b'features=' in DEFAULT_BANNER
        assert b'shell_v2' in DEFAULT_BANNER

    def test_the_legacy_banner_has_no_shell_v2(self):
        """The old device of the suite is simple enough to run the v1 fallback"""
        assert b'features=' in LEGACY_BANNER
        assert b'shell_v2' not in LEGACY_BANNER
