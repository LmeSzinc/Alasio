"""
Tests for the atomic read stream functions of alasio.ext.path.atomic_trio.

Covered: the text and bytes streams (chunks, empty file, missing file, early
aclose) and the worker thread boundary: every chunk read runs in a worker
thread of trio so the event loop never waits for the disk.

The tests run on the in-memory fake filesystem (the fs fixture), the real
disk is never touched.
"""
import builtins
import threading

import pytest

from alasio.ext.path import atomic, atomic_trio
from alasio.ext.path.atomic_trio import (
    atomic_read_bytes_into_async, atomic_read_bytes_stream_async, atomic_read_text_stream_async
)
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]


def record_open(monkeypatch, opened):
    """
    Patch open() of the atomic module to record the opened read stream file.

    Args:
        monkeypatch (pytest.MonkeyPatch): Monkeypatch fixture of the test
        opened (list): Records the returned file objects
    """
    original = getattr(atomic, 'open', builtins.open)

    def spying_open(*args, **kwargs):
        file = original(*args, **kwargs)
        opened.append(file)
        return file

    monkeypatch.setattr(atomic, 'open', spying_open, raising=False)


class TestAtomicReadStreamAsync:
    """Test cases for the atomic read stream functions."""

    @pytest.mark.trio
    async def test_read_text_stream(self, fs):
        """The text stream should yield chunks of the requested size."""
        fs.create_file('/data/a.txt', contents='abcdef')
        chunks = [chunk async for chunk in atomic_read_text_stream_async('/data/a.txt', chunk_size=2)]
        assert chunks == ['ab', 'cd', 'ef']

    @pytest.mark.trio
    async def test_read_text_stream_options(self, fs):
        """encoding, errors and newline should be forwarded."""
        fs.create_file('/data/a.txt', contents='a\r\nb\r\n')
        chunks = [chunk async for chunk in atomic_read_text_stream_async('/data/a.txt', newline='')]
        assert chunks == ['a\r\nb\r\n']
        fs.create_file('/data/a.bin', contents=b'\xff')
        chunks = [chunk async for chunk in atomic_read_text_stream_async('/data/a.bin', errors='ignore')]
        assert chunks == []

    @pytest.mark.trio
    async def test_read_bytes_stream(self, fs):
        """The bytes stream should yield chunks of the requested size."""
        fs.create_file('/data/a.bin', contents=b'abcdef')
        chunks = [chunk async for chunk in atomic_read_bytes_stream_async('/data/a.bin', chunk_size=4)]
        assert chunks == [b'abcd', b'ef']

    @pytest.mark.trio
    async def test_read_bytes_stream_empty(self, fs):
        """An empty file should yield no chunk."""
        fs.create_file('/data/a.bin', contents=b'')
        chunks = [chunk async for chunk in atomic_read_bytes_stream_async('/data/a.bin')]
        assert chunks == []

    @pytest.mark.trio
    async def test_read_bytes_into(self, fs):
        """The binary stream should read into the given buffer."""
        fs.create_file('/data/a.bin', contents=b'abcdef')
        buffer = bytearray(4)
        sizes = [n async for n in atomic_read_bytes_into_async('/data/a.bin', buffer)]
        assert sizes == [4, 2]
        # the second chunk reuses the buffer and overwrites its start
        assert bytes(buffer) == b'efcd'

    @pytest.mark.trio
    async def test_read_stream_missing_file(self, fs):
        """A missing file should raise FileNotFoundError from the stream."""
        with pytest.raises(FileNotFoundError):
            async for _chunk in atomic_read_bytes_stream_async('/data/missing.bin'):
                pass

    @pytest.mark.trio
    async def test_read_stream_closes_file_on_early_aclose(self, fs, monkeypatch):
        """Closing the async stream early should close the open file."""
        fs.create_file('/data/a.txt', contents='abcdef')
        opened = []
        record_open(monkeypatch, opened)
        stream = atomic_read_text_stream_async('/data/a.txt', chunk_size=2)
        assert await stream.__anext__() == 'ab'
        assert len(opened) == 1
        assert not opened[0].closed
        await stream.aclose()
        assert opened[0].closed

    @pytest.mark.trio
    async def test_read_stream_runs_in_worker_thread(self, fs, monkeypatch):
        """Every read of the stream should run outside of the event loop thread."""
        fs.create_file('/data/a.bin', contents=b'abcdef')
        loop_thread = threading.get_ident()
        threads = []
        original = atomic_trio._next_chunk

        def spying_next(stream):
            threads.append(threading.get_ident())
            return original(stream)

        monkeypatch.setattr(atomic_trio, '_next_chunk', spying_next)
        chunks = [chunk async for chunk in atomic_read_bytes_stream_async('/data/a.bin', chunk_size=4)]
        assert chunks == [b'abcd', b'ef']
        assert len(threads) == 3
        assert loop_thread not in threads
