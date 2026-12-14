"""
Tests for AtomicFile of alasio.ext.path.atomic_trio.

Covered: the interface of the async file object returned by trio.open_file()
(async and sync attributes, context manager, async iteration, detach), the
atomic_open() semantics of AtomicFile.open(), and the worker thread boundary.

The atomic path operations are tested in test_atomic_trio_ops.py.

The tests run on the in-memory fake filesystem (the fs fixture), the real
disk is never touched.
"""
import io
import os
import stat
import threading

import pytest
import trio

from alasio.ext.path import atomic, atomic_trio
from alasio.ext.path.atomic import file_read_bytes, file_read_text, windows_attempt_delay
from alasio.ext.path.atomic_trio import AtomicFile
from alasio.testing.filesystem import fs  # noqa: F401
from tests.ext.path.atomic.helpers import break_function, record_sleeps

pytestmark = [
    pytest.mark.parallel,
]


class RecordingFile:
    """
    Proxy of a file object, records the thread of every read, write and close.

    Args:
        file (file object): Wrapped file
        threads (list): Records the thread id of every call
    """
    def __init__(self, file, threads):
        self._file = file
        self._threads = threads

    def read(self, *args, **kwargs):
        self._threads.append(threading.get_ident())
        return self._file.read(*args, **kwargs)

    def write(self, *args, **kwargs):
        self._threads.append(threading.get_ident())
        return self._file.write(*args, **kwargs)

    def close(self):
        self._threads.append(threading.get_ident())
        return self._file.close()

    def __getattr__(self, name):
        return getattr(self._file, name)


class TestAtomicFileOpen:
    """Test cases for AtomicFile.open()."""

    @pytest.mark.trio
    async def test_open_read_text(self, fs):
        """A text file should be opened for reading like trio.open_file()."""
        fs.create_file('/data/a.txt', contents='hello')
        async with await AtomicFile.open('/data/a.txt', 'r', encoding='utf-8') as f:
            assert isinstance(f, AtomicFile)
            assert f.name.replace('\\', '/').endswith('/data/a.txt')
            assert f.mode == 'r'
            assert f.encoding == 'utf-8'
            assert f.closed is False
            assert await f.read() == 'hello'
        assert f.closed is True

    @pytest.mark.trio
    async def test_open_read_binary(self, fs):
        """A binary file should be readable in binary mode."""
        fs.create_file('/data/a.bin', contents=b'data')
        async with await AtomicFile.open('/data/a.bin', 'rb') as f:
            assert f.mode == 'rb'
            assert await f.read() == b'data'
        assert f.closed is True

    @pytest.mark.trio
    async def test_open_read_missing_file(self, fs):
        """A missing file in read mode should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            await AtomicFile.open('/data/a.txt', 'r', encoding='utf-8')
        assert not os.path.exists('/data')

    @pytest.mark.trio
    async def test_open_read_missing_parent(self, fs):
        """Read modes should not create the missing parent directory."""
        with pytest.raises(FileNotFoundError):
            await AtomicFile.open('/data/a/b.txt', 'r', encoding='utf-8')
        assert not os.path.exists('/data/a')

    @pytest.mark.trio
    async def test_open_write_creates_parents(self, fs):
        """Write modes should create the missing parent directory."""
        async with await AtomicFile.open('/data/a/b.txt', 'w', encoding='utf-8') as f:
            await f.write('data')
        assert file_read_text('/data/a/b.txt') == 'data'

    @pytest.mark.trio
    async def test_open_append_creates_parents(self, fs):
        """Append mode should create the missing parent directory too."""
        async with await AtomicFile.open('/data/a/b.txt', 'a', encoding='utf-8') as f:
            await f.write('data')
        assert file_read_text('/data/a/b.txt') == 'data'

    @pytest.mark.trio
    async def test_open_makedir_disabled(self, fs):
        """makedir_on_write=False should behave exactly like open()."""
        with pytest.raises(FileNotFoundError):
            await AtomicFile.open('/data/a/b.txt', 'w', encoding='utf-8', makedir_on_write=False)
        assert not os.path.exists('/data/a')

    @pytest.mark.trio
    async def test_open_forwards_kwargs(self, fs):
        """The kwargs of trio.open_file() should be forwarded to the file."""
        async with await AtomicFile.open('/data/a.txt', 'w', encoding='utf-8', newline='') as f:
            await f.write('a\nb\n')
        assert file_read_bytes('/data/a.txt') == b'a\nb\n'

        async with await AtomicFile.open('/data/a.txt', 'r', encoding='utf-8', errors='strict', newline='') as f:
            assert await f.read() == 'a\nb\n'

    @pytest.mark.trio
    async def test_open_runs_in_worker_thread(self, fs, monkeypatch):
        """Opening the file should run outside of the event loop thread."""
        loop_thread = threading.get_ident()
        threads = []
        original = atomic_trio.atomic_open

        def spying_open(*args, **kwargs):
            threads.append(threading.get_ident())
            return original(*args, **kwargs)

        monkeypatch.setattr(atomic_trio, 'atomic_open', spying_open)
        async with await AtomicFile.open('/data/a.txt', 'w', encoding='utf-8') as f:
            await f.write('data')
        assert file_read_text('/data/a.txt') == 'data'
        assert len(threads) == 1
        assert threads[0] != loop_thread

    @pytest.mark.trio
    async def test_open_retries_on_windows(self, fs, monkeypatch):
        """The Windows retry of atomic_open() should run in the worker thread."""
        monkeypatch.setattr(atomic, 'IS_WINDOWS', True)
        sleeps = record_sleeps(monkeypatch)
        error = PermissionError(13, 'Permission denied')
        break_function(monkeypatch, atomic, 'open', [error])
        fs.create_file('/data/a.txt', contents='data')

        async with await AtomicFile.open('/data/a.txt', 'r', encoding='utf-8') as f:
            assert await f.read() == 'data'
        assert sleeps.sleeps == [windows_attempt_delay(0)]


class TestAtomicFileInterface:
    """AtomicFile should provide the methods of the trio async file object."""

    def test_subclasses_async_io_wrapper(self):
        """AtomicFile should subclass the async file wrapper of trio."""
        from trio._file_io import AsyncIOWrapper
        assert issubclass(AtomicFile, AsyncIOWrapper)

    @pytest.mark.trio
    async def test_provides_trio_file_methods_text(self, fs):
        """All public attributes of a text trio file object should be present."""
        fs.create_file('/data/a.txt', contents='a\n')
        trio_file = await trio.open_file('/data/a.txt', 'r', encoding='utf-8')
        atomic_file = await AtomicFile.open('/data/a.txt', 'r', encoding='utf-8')
        try:
            expected = {name for name in dir(trio_file) if not name.startswith('_')}
            actual = {name for name in dir(atomic_file) if not name.startswith('_')}
            assert expected <= actual
        finally:
            await trio_file.aclose()
            await atomic_file.aclose()

    @pytest.mark.trio
    async def test_provides_trio_file_methods_binary(self, fs):
        """All public attributes of a binary trio file object should be present."""
        fs.create_file('/data/a.bin', contents=b'ab')
        trio_file = await trio.open_file('/data/a.bin', 'rb')
        atomic_file = await AtomicFile.open('/data/a.bin', 'rb')
        try:
            expected = {name for name in dir(trio_file) if not name.startswith('_')}
            actual = {name for name in dir(atomic_file) if not name.startswith('_')}
            assert expected <= actual
        finally:
            await trio_file.aclose()
            await atomic_file.aclose()

    @pytest.mark.trio
    async def test_context_manager_closes_on_error(self, fs):
        """The async context manager should close the file when the block fails."""
        async with await AtomicFile.open('/data/a.txt', 'w', encoding='utf-8') as f:
            await f.write('a')
        with pytest.raises(RuntimeError, match='block failed'):
            async with await AtomicFile.open('/data/a.txt', 'r', encoding='utf-8') as f:
                assert await f.read() == 'a'
                raise RuntimeError('block failed')
        assert f.closed is True

    @pytest.mark.trio
    @pytest.mark.parametrize('mode, contents, expected', [
        ('r', 'a\nb\n', ['a\n', 'b\n']),
        ('rb', b'a\nb\n', [b'a\n', b'b\n']),
    ])
    async def test_async_iteration(self, fs, mode, contents, expected):
        """Async iteration should yield the lines of the file."""
        fs.create_file('/data/a.txt', contents=contents)
        encoding = 'utf-8' if mode == 'r' else None
        async with await AtomicFile.open('/data/a.txt', mode, encoding=encoding) as f:
            assert [line async for line in f] == expected

    @pytest.mark.trio
    async def test_text_read_methods(self, fs):
        """The text read, seek and tell methods should work asynchronously."""
        fs.create_file('/data/a.txt', contents='a\nb\ncd')
        async with await AtomicFile.open('/data/a.txt', 'r', encoding='utf-8', newline='') as f:
            assert await f.readline() == 'a\n'
            assert await f.readlines() == ['b\n', 'cd']
            assert await f.seek(0) == 0
            assert await f.read(2) == 'a\n'
            assert await f.tell() == 2
            assert await f.seek(0) == 0
            assert await f.read() == 'a\nb\ncd'

    @pytest.mark.trio
    async def test_text_write_methods(self, fs):
        """The text write, flush and truncate methods should work asynchronously."""
        async with await AtomicFile.open('/data/a.txt', 'w', encoding='utf-8', newline='') as f:
            assert await f.write('a\n') == 2
            await f.writelines(['b\n', 'c\n'])
            await f.flush()
            assert await f.tell() == 6
            assert await f.truncate(2) == 2
            assert f.readable() is False
            assert f.writable() is True
            assert f.seekable() is True
            assert f.isatty() is False
            assert isinstance(f.fileno(), int)
            assert f.errors == 'strict'
        assert file_read_bytes('/data/a.txt') == b'a\n'

    @pytest.mark.trio
    async def test_binary_methods(self, fs):
        """The binary read, write, seek and truncate methods should work."""
        async with await AtomicFile.open('/data/a.bin', 'w+b') as f:
            assert await f.write(b'abcd') == 4
            await f.flush()
            assert await f.seek(0) == 0
            assert await f.read(2) == b'ab'
            assert await f.tell() == 2
            assert await f.readinto(bytearray(2)) == 2
            assert await f.seek(0) == 0
            assert await f.readline() == b'abcd'
            assert await f.seek(0) == 0
            assert await f.truncate(2) == 2
            assert f.closed is False
        assert file_read_bytes('/data/a.bin') == b'ab'

    @pytest.mark.trio
    async def test_wrapped(self, fs):
        """wrapped should expose the sync file."""
        fs.create_file('/data/a.bin', contents=b'abcd')
        f = await AtomicFile.open('/data/a.bin', 'rb')
        try:
            assert f.wrapped is not None
            assert f.wrapped.name == f.name
            assert f.name.replace('\\', '/').endswith('/data/a.bin')
        finally:
            await f.aclose()

    @pytest.mark.trio
    async def test_detach_returns_atomic_file(self):
        """detach() should return an AtomicFile wrapping the detached stream."""
        sync_file = io.TextIOWrapper(io.BytesIO(b'abcd'), encoding='utf-8')
        f = AtomicFile(sync_file)
        detached = await f.detach()
        assert isinstance(detached, AtomicFile)
        assert await detached.read() == b'abcd'
        await detached.aclose()

    @pytest.mark.trio
    async def test_sync_delegation_of_stringio(self):
        """Attributes that only some wrapped files have should be delegated."""
        f = AtomicFile(io.StringIO('abc'))
        try:
            assert f.getvalue() == 'abc'
            assert await f.read() == 'abc'
        finally:
            await f.aclose()

    @pytest.mark.trio
    async def test_text_wrapper_properties(self):
        """The text wrapper properties of the wrapped file should be delegated."""
        wrapped = io.TextIOWrapper(io.BytesIO(b'abc'), encoding='utf-8')
        f = AtomicFile(wrapped)
        try:
            assert f.buffer is wrapped.buffer
            assert f.encoding == 'utf-8'
            assert f.errors == 'strict'
            assert f.line_buffering is False
            assert f.readable() is True
            assert f.writable() is True
            assert await f.read() == 'abc'
        finally:
            await f.aclose()

    @pytest.mark.trio
    async def test_missing_attribute_raises(self):
        """An attribute the wrapped file does not have should raise AttributeError."""
        f = AtomicFile(object())
        with pytest.raises(AttributeError):
            _ = f.read
        assert 'atomic_write' not in dir(f)

    @pytest.mark.trio
    async def test_file_methods_run_in_worker_thread(self):
        """The delegated file IO should run outside of the event loop thread."""
        loop_thread = threading.get_ident()
        threads = []
        sync_file = RecordingFile(io.StringIO('abc'), threads)
        f = AtomicFile(sync_file)
        try:
            assert await f.read() == 'abc'
            await f.seek(0)
            assert await f.write('d') == 1
        finally:
            await f.aclose()
        assert len(threads) == 3
        assert loop_thread not in threads


class TestAtomicFileReadChunks:
    """Test cases for AtomicFile.read_chunks()."""

    @pytest.mark.trio
    async def test_read_chunks(self, fs):
        """The chunks should cover the rest of the file in order."""
        fs.create_file('/data/a.bin', contents=b'abcdef')
        async with await AtomicFile.open('/data/a.bin', 'rb') as f:
            chunks = [chunk async for chunk in f.read_chunks(chunk_size=4)]
        assert chunks == [b'abcd', b'ef']

    @pytest.mark.trio
    async def test_read_chunks_empty(self, fs):
        """An empty file should yield no chunk."""
        fs.create_file('/data/a.bin', contents=b'')
        async with await AtomicFile.open('/data/a.bin', 'rb') as f:
            chunks = [chunk async for chunk in f.read_chunks()]
        assert chunks == []

    @pytest.mark.trio
    async def test_read_chunks_from_current_position(self, fs):
        """The stream should read from the current position of the file."""
        fs.create_file('/data/a.bin', contents=b'abcdef')
        async with await AtomicFile.open('/data/a.bin', 'rb') as f:
            assert await f.read(2) == b'ab'
            chunks = [chunk async for chunk in f.read_chunks(chunk_size=3)]
        assert chunks == [b'cde', b'f']

    @pytest.mark.trio
    async def test_read_chunks_runs_in_worker_thread(self):
        """Every chunk read should run outside of the event loop thread."""
        loop_thread = threading.get_ident()
        threads = []
        sync_file = RecordingFile(io.BytesIO(b'abcdef'), threads)
        f = AtomicFile(sync_file)
        try:
            chunks = [chunk async for chunk in f.read_chunks(chunk_size=4)]
        finally:
            await f.aclose()
        assert chunks == [b'abcd', b'ef']
        # three reads (4, 2, 0 bytes) and the close
        assert len(threads) == 4
        assert loop_thread not in threads


class TestAtomicFileStat:
    """Test cases for AtomicFile.stat()."""

    @pytest.mark.trio
    async def test_stat(self, fs):
        """stat() should report the size and mode of the open file."""
        fs.create_file('/data/a.bin', contents=b'abcdef', st_mode=0o640)
        async with await AtomicFile.open('/data/a.bin', 'rb') as f:
            st = await f.stat()
        assert st.st_size == 6
        assert stat.S_ISREG(st.st_mode)
        assert stat.S_IMODE(st.st_mode) == 0o640

    @pytest.mark.trio
    async def test_stat_follows_the_handle(self, fs):
        """stat() should report the handle, not the file now at the path."""
        fs.create_file('/data/a.bin', contents=b'abcdef')
        async with await AtomicFile.open('/data/a.bin', 'rb') as f:
            # replace the path with another file of a different size
            fs.create_file('/data/b.bin', contents=b'x')
            os.replace('/data/b.bin', '/data/a.bin')
            assert (await f.stat()).st_size == 6

    @pytest.mark.trio
    async def test_stat_runs_in_worker_thread(self, fs, monkeypatch):
        """stat() should run outside of the event loop thread."""
        fs.create_file('/data/a.bin', contents=b'abc')
        loop_thread = threading.get_ident()
        threads = []
        original = atomic_trio.os.fstat

        def spying_fstat(fd):
            threads.append(threading.get_ident())
            return original(fd)

        monkeypatch.setattr(atomic_trio.os, 'fstat', spying_fstat)
        async with await AtomicFile.open('/data/a.bin', 'rb') as f:
            st = await f.stat()
        assert st.st_size == 3
        assert len(threads) == 1
        assert threads[0] != loop_thread
