"""
Trio variants of the file operations of alasio.ext.path.atomic.

The file IO runs in the worker threads of trio, so an async caller never
blocks the event loop on opening, writing, flushing, fsyncing or replacing a
file. The async iterator is still consumed in the calling task: the chunks
are collected there and written in batches, because a thread hop per chunk
costs more than the write of the chunk itself.

AtomicFile subclasses AsyncIOWrapper of trio, the async file object of
trio.open_file(), and opens the file with the retry and parent directory
creation of atomic_open(). The streaming reads of alasio.ext.path.atomic are
provided as async iterators, with every chunk read in a worker thread.

The sync functions stay in alasio.ext.path.atomic, which does not import
trio: the sync scripts must not pay for the async stack.
"""
import os
from contextlib import suppress
from functools import partial

import trio
# trio.open_file() returns an AsyncIOWrapper, the class is not exported at the
# top level of trio: subclass it to keep the full async file interface
from trio._file_io import AsyncIOWrapper

from alasio.ext.path.atomic import (
    CHUNK_SIZE, _remove_tmp_on_failure, atomic_open, atomic_read_bytes_into, atomic_read_bytes_stream,
    atomic_read_text_stream, atomic_replace_tmp, file_open, stream_open_args, to_tmp_file
)


def _write_batch(f, chunks):
    """
    Write a batch of chunks, runs in a worker thread

    Args:
        f (file object): Open file, text or binary mode
        chunks (list[str | bytes]): Chunks to write, in order
    """
    f.writelines(chunks)


def _flush_file(f):
    """
    Flush the written data to the disk, runs in a worker thread

    Args:
        f (file object): Open file
    """
    f.flush()
    os.fsync(f.fileno())


async def file_write_stream_async(file, data_iter):
    """
    Creates the file even if the iterator yields no data chunk,
    an empty iterator writes an empty file, replacing the content of the target.
    Auto determines write mode based on the type of first chunk.

    All the file IO runs in a worker thread, awaiting this function never
    blocks the event loop on the disk.

    Args:
        file (str): Target file path
        data_iter (AsyncIterator): An async iterator that yields data chunks
            (str or bytes)

    Raises:
        TypeError: If a chunk is neither str nor bytes, such a chunk has no
            length to batch and no write() accepting it
        trio.Cancelled: If the caller is cancelled, the file is closed before
    """
    # The first chunk decides the mode of the file, await it in the caller
    try:
        first_chunk = await data_iter.__anext__()
    except StopAsyncIteration:
        # An empty iterator still writes an empty file: no chunk to tell text
        # from bytes, the empty bytes chunk goes through the binary mode
        first_chunk = b''

    mode, encoding, newline = stream_open_args(first_chunk)
    # The parent directory is created when it is missing
    f = await trio.to_thread.run_sync(
        partial(file_open, file, mode=mode, encoding=encoding, newline=newline)
    )

    # Collect the chunks in the caller, a batch is written by one thread call.
    # The batch moves out before the write, so a failed write is never repeated
    batch = [first_chunk]
    size = len(first_chunk)
    try:
        async for chunk in data_iter:
            batch.append(chunk)
            size += len(chunk)
            if size >= CHUNK_SIZE:
                to_write, batch, size = batch, [], 0
                await trio.to_thread.run_sync(_write_batch, f, to_write)
        if batch:
            to_write, batch = batch, []
            await trio.to_thread.run_sync(_write_batch, f, to_write)
        await trio.to_thread.run_sync(_flush_file, f)
    except BaseException:
        # The iterator failed or the caller was cancelled: write the chunks
        # collected but not written yet, close the file, the original error wins
        with trio.CancelScope(shield=True):
            if batch:
                with suppress(Exception):
                    await trio.to_thread.run_sync(_write_batch, f, batch)
            with suppress(Exception):
                await trio.to_thread.run_sync(f.close)
        raise
    await trio.to_thread.run_sync(f.close)


async def atomic_write_stream_async(file, data_iter, mode=None):
    """
    Atomic file write with streaming data support.
    Handles cases where file might be read by another process.
    A failed write leaves the target untouched and no tmp file behind.

    os.replace() is an atomic operation among all OS,
    we write to temp file then do os.replace()

    All the file IO runs in a worker thread, awaiting this function never
    blocks the event loop on the disk.

    Args:
        file (str): Target file path
        data_iter (AsyncIterator): An async iterator that yields data chunks
            (str or bytes)
        mode (int): POSIX mode of the target file, set on the tmp file before it
            replaces the target, so the mode of the target is never observable
            in between. None to keep the default mode

    Raises:
        TypeError: If a chunk is neither str nor bytes, such a chunk has no
            length to batch and no write() accepting it
        trio.Cancelled: If the caller is cancelled, the target is left
            untouched and the tmp file is removed before
    """
    tmp = to_tmp_file(file)
    try:
        await file_write_stream_async(tmp, data_iter)
        if mode is not None:
            # The mode is set on the tmp file, not on the target, so a reader
            # never sees the target between two modes
            await trio.to_thread.run_sync(partial(os.chmod, tmp, mode))
        await trio.to_thread.run_sync(atomic_replace_tmp, tmp, file)
    except BaseException:
        # The stream failed or the caller was cancelled: the target is not
        # touched yet, drop the tmp file. Shielded, a cancelled caller still
        # has to clean up, and the error of the cleanup never masks the write
        with trio.CancelScope(shield=True):
            with suppress(Exception):
                await trio.to_thread.run_sync(_remove_tmp_on_failure, tmp)
        raise


def _next_chunk(stream):
    """
    Pull the next chunk from a sync stream generator, runs in a worker thread

    The default of next() ends the iteration without a StopIteration: that
    exception escaping into the async caller becomes RuntimeError (PEP 479)

    Args:
        stream (generator): Sync generator yielding file chunks

    Returns:
        str | bytes | int | None: Next chunk, None when the stream is exhausted
    """
    return next(stream, None)


def _close_stream(stream):
    """
    Close a sync stream generator and the file it holds, runs in a worker thread

    Args:
        stream (generator): Sync generator yielding file chunks
    """
    stream.close()


async def _iterate_stream(stream):
    """
    Iterate a sync stream generator with every read in a worker thread

    Args:
        stream (generator): Sync generator yielding file chunks

    Yields:
        str | bytes | int: Chunks yielded by the sync generator
    """
    try:
        while True:
            chunk = await trio.to_thread.run_sync(_next_chunk, stream)
            if chunk is None:
                return
            yield chunk
    finally:
        # The caller may cancel while a chunk is being read: close the sync
        # generator in a worker thread, shielded so the file is closed before
        # the cancellation leaves this function
        with trio.CancelScope(shield=True):
            await trio.to_thread.run_sync(_close_stream, stream)


def atomic_read_text_stream_async(file, encoding='utf-8', errors='strict', newline=None, chunk_size=CHUNK_SIZE):
    r"""
    Atomic file read as a text stream, every chunk read runs in a worker thread

    Args:
        file (str): Source file path
        encoding (str): Text encoding. Defaults to 'utf-8'.
        errors (str): Error handling strategy. Defaults to 'strict'.
            'strict', 'ignore', 'replace' and any other errors mode in open()
        newline (str): Newline translation. Defaults to None, translate every
            line ending to '\n'. '' to return the line endings untranslated
        chunk_size (int): Size of chunks to read. Defaults to 256KB.

    Returns:
        AsyncIterator[str]: Async iterator yielding file content chunks

    Raises:
        IsADirectoryError: If the path is a folder
    """
    stream = atomic_read_text_stream(
        file, encoding=encoding, errors=errors, newline=newline, chunk_size=chunk_size
    )
    return _iterate_stream(stream)


def atomic_read_bytes_stream_async(file, chunk_size=CHUNK_SIZE):
    """
    Atomic file read as a bytes stream, every chunk read runs in a worker thread

    Args:
        file (str): Source file path
        chunk_size (int): Size of chunks to read. Defaults to 256KB.

    Returns:
        AsyncIterator[bytes]: Async iterator yielding file content chunks

    Raises:
        IsADirectoryError: If the path is a folder
    """
    stream = atomic_read_bytes_stream(file, chunk_size=chunk_size)
    return _iterate_stream(stream)


def atomic_read_bytes_into_async(file, buffer):
    """
    Read the binary file content into a buffer, every chunk read runs in a worker thread

    Args:
        file (str): Source file path
        buffer (memoryview | bytearray): Buffer to read into

    Returns:
        AsyncIterator[int]: Async iterator yielding the length read

    Raises:
        IsADirectoryError: If the path is a folder
    """
    stream = atomic_read_bytes_into(file, buffer)
    return _iterate_stream(stream)


class AtomicFile(AsyncIOWrapper):
    """
    Async file object with the interface of trio.open_file()

    It subclasses AsyncIOWrapper of trio, the wrapper returned by trio.open_file(),
    and wraps the synchronous file object opened by atomic_open(). The blocking
    file methods run in the worker threads of trio, the sync properties and
    methods are delegated to the wrapped file. Mode dependent attributes, like
    read1() of a binary file or encoding of a text file, are resolved from the
    wrapped file as well.

    The instance is an open handle: for the atomic operations of
    alasio.ext.path.atomic, run the sync function in a worker thread with
    trio.to_thread.run_sync().

    Examples:
        async with await AtomicFile.open('/data/a.txt', 'w', encoding='utf-8') as f:
            await f.write('hello')
    """

    @classmethod
    async def open(cls, file, mode='r', buffering=-1, encoding=None, errors=None, newline=None,
                   closefd=True, opener=None, makedir_on_write=True):
        """
        Open a file without blocking the event loop

        The arguments are the ones of trio.open_file(), plus makedir_on_write
        of atomic_open(). Write modes create the missing parent directory, and
        a PermissionError of another process is retried on Windows, both in a
        worker thread.

        Args:
            file (str): Target file path
            mode (str): File open mode. Defaults to 'r'.
            buffering (int): File buffering. Defaults to -1.
            encoding (str): Text encoding. Defaults to None.
            errors (str): Error handling strategy. Defaults to None.
            newline (str): Newline translation. Defaults to None.
            closefd (bool): True to close the underlying file descriptor. Defaults to True.
            opener (callable): Custom opener. Defaults to None.
            makedir_on_write (bool): True to create the missing parent directory
                on write mode. False to behave exactly like open(). Defaults to True.

        Returns:
            AtomicFile: Opened async file object

        Raises:
            IsADirectoryError: If the path is a folder
            OSError: If the file cannot be opened
        """
        opened = await trio.to_thread.run_sync(
            partial(
                atomic_open, file, mode=mode, encoding=encoding, makedir_on_write=makedir_on_write,
                buffering=buffering, errors=errors, newline=newline, closefd=closefd, opener=opener,
            )
        )
        return cls(opened)

    async def detach(self):
        """
        Detach the underlying buffer, async version of io.BufferedIOBase.detach()

        Returns:
            AtomicFile: Async file object wrapping the detached raw stream
        """
        raw = await trio.to_thread.run_sync(self._wrapped.detach)
        return self.__class__(raw)

    async def stat(self):
        """
        The state of the open file, taken in a worker thread

        Reads the descriptor with os.fstat(): it reports the file the handle
        points at, not whatever the path holds now.

        Returns:
            os.stat_result: The stat of the open file
        """
        return await trio.to_thread.run_sync(os.fstat, self.fileno())

    async def read_chunks(self, chunk_size=1 << 20):
        """
        Yield the rest of the file in chunks, without blocking the loop

        Every read runs in a worker thread, from the current position of the
        file: a binary file yields bytes, a text file yields str.

        Args:
            chunk_size (int): Bytes per read, 1 MiB by default. Defaults to 1 << 20

        Yields:
            bytes | str: The next chunk of the file, empty at the end never yielded
        """
        while True:
            chunk = await self.read(chunk_size)
            if not chunk:
                return
            yield chunk
