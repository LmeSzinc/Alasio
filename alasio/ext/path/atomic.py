import errno
import os
import random
import stat
import string
import time

IS_WINDOWS = os.name == 'nt'
# Max attempt if another process is reading/writing, effective only on Windows
WINDOWS_MAX_ATTEMPT = 8
# Base time to wait between retries (seconds)
WINDOWS_RETRY_DELAY = 0.05
# Default chunk size to 256KB
CHUNK_SIZE = 262144
# os.open() opens in text mode on Windows unless O_BINARY is set, which would
# translate "\r\n" of the content into "\n"; POSIX has no O_BINARY
O_BINARY = getattr(os, 'O_BINARY', 0)


def random_id():
    """
    Returns:
        str: Random ID, like "sTD2kF"
    """
    # 6 random letter (62^6 combinations) would be enough
    return ''.join(random.sample(string.ascii_letters + string.digits, 6))


def is_tmp_file(file):
    """
    Check if a filename is tmp file

    Args:
        file (str): File name to check

    Returns:
        bool: True if file is a temporary file
    """
    # Check suffix first to reduce regex calls
    if not file.endswith('.tmp'):
        return False
    # Check temp file format: filename.RID.tmp
    if file[-11:-10] != '.':
        return False
    rid = file[-10:-4]
    return rid.isalnum()


def to_tmp_file(file):
    """
    Convert a filename or directory name to tmp
    filename -> filename.sTD2kF.tmp

    Args:
        file (str): Original filename

    Returns:
        str: Temporary filename
    """
    suffix = random_id()
    return f'{file}.{suffix}.tmp'


def to_nontmp_file(file):
    """
    Convert a tmp filename or directory name to original file
    filename.sTD2kF.tmp -> filename

    Args:
        file (str): Temporary filename

    Returns:
        str: Original filename
    """
    if is_tmp_file(file):
        return file[:-11]
    else:
        return file


def windows_attempt_delay(attempt):
    """
    Exponential Backoff if file is in use on Windows

    Args:
        attempt (int): Current attempt, starting from 0

    Returns:
        float: Seconds to wait
    """
    # large attempt causes heavy power calculation
    if attempt > 10:
        attempt = 10
    if attempt < 0:
        attempt = 0
    delay = 2 ** attempt * WINDOWS_RETRY_DELAY
    # wait 1s at max
    if delay > 1:
        delay = 1
    return delay


def atomic_replace_tmp(tmp, file):
    """
    Replace temp file to file, with retry on Windows

    A failed replace removes the tmp file: it was written for this target only,
    so a failed write leaves no tmp file behind.

    Args:
        tmp (str): Temporary file path
        file (str): Target file path

    Returns:
        bool: True when an entry in the way had to be removed

    Raises:
        PermissionError: (Windows only) If another process is still reading the file and all retries failed
        FileNotFoundError: If tmp file gets deleted unexpectedly
    """
    try:
        return atomic_replace(tmp, file)
    except FileNotFoundError:
        # tmp file gets deleted unexpectedly
        raise
    except BaseException:
        _remove_tmp_on_failure(tmp)
        raise


def is_folder(file):
    """
    Check whether a path is a folder, following a symbolic link.

    Args:
        file (str): Path to check

    Returns:
        bool: True for a folder, and for a link to a folder. False for a file,
            a link to a file and a missing path
    """
    try:
        return stat.S_ISDIR(os.stat(file).st_mode)
    except OSError:
        # missing, a parent that is not a folder, a path that cannot be read
        return False


def _raise_is_a_directory(file):
    """
    Raise IsADirectoryError when a refused open() was caused by a folder

    Windows reports the open() of a folder with the same PermissionError as the
    open() of a file another process holds, so neither a read nor a retry loop
    can tell a permanent failure from a transient lock on that error alone.
    POSIX names the folder in the failure itself. The readers of the whole
    content call this on the refused open() of their own, the ones that return
    a handle or a stream are called through by the Windows branch of their
    retry.

    Args:
        file (str): Path the refused open() was made on

    Raises:
        IsADirectoryError: If the path is a folder
    """
    if is_folder(file):
        raise IsADirectoryError(errno.EISDIR, 'Is a directory', file) from None


def file_replace(path_from, path_to):
    """
    Replace file or directory

    os.replace() refuses some kind changes, and what it does is not the same on
    every platform: a folder is never replaced by a file (EISDIR on POSIX,
    PermissionError on Windows), and a file is replaced by a folder on Windows
    while POSIX refuses it (ENOTDIR). The entry in the way is removed here
    first, so every platform ends with the same result:

    - a folder at the target while the source is not a folder: the folder is
      removed with its content;
    - a file at the target while the source is a folder: the file is removed;
    - the same kind on both sides: os.replace() keeps its own rule (a folder
      replaces an empty folder).

    The removal is what makes a kind change possible, so it is not atomic: an
    interrupted run leaves the target missing instead of half replaced. The
    removal is the bare folder_rmtree(), not atomic_rmtree(): the folder is
    renamed to a tmp name by that one to survive an interruption, and it does
    so with atomic_replace(), which comes back here. A file_* function never
    calls an atomic_* one, so the two can not call each other.

    Args:
        path_from (str): Source file/directory path
        path_to (str): Target file/directory path

    Returns:
        bool: True when an entry in the way had to be removed

    Raises:
        FileNotFoundError: If the source does not exist
        PermissionError: If the target is a file another process is still
            using (the caller retries, see atomic_replace)
        OSError: If the source cannot be moved, the folder in the way included
    """
    try:
        os.replace(path_from, path_to)
        return False
    except FileNotFoundError:
        raise
    except OSError as e:
        failure = e
    # the kinds of the two paths decide whether the entry in the way is the
    # reason of the failure, or whether it is a lock on a file of the same
    # kind that a retry may outlast
    target_folder = is_folder(path_to)
    if target_folder == is_folder(path_from):
        raise failure
    if target_folder:
        # a folder that still holds an entry cannot be removed, the move below
        # then reports the failure with the paths of this call
        folder_rmtree(path_to)
    else:
        file_remove(path_to)
    os.replace(path_from, path_to)
    return True


def atomic_replace(path_from, path_to):
    """
    Replace file or directory, with retry on Windows

    The retry handles a target file another process is still reading: Windows
    refuses the move with PermissionError until the reader lets go. A kind
    change does not wait, it is decided on the first attempt (see
    file_replace): a folder at the target is removed at once instead of being
    retried as if it were a lock.

    Args:
        path_from (str): Source file/directory path
        path_to (str): Target file/directory path

    Returns:
        bool: True when an entry in the way had to be removed

    Raises:
        PermissionError: (Windows only) If another process is still reading the file and all retries failed
        FileNotFoundError:
    """
    if IS_WINDOWS:
        # PermissionError on Windows if another process is reading
        last_error = None
        for attempt in range(WINDOWS_MAX_ATTEMPT):
            try:
                return file_replace(path_from, path_to)
            except PermissionError as e:
                last_error = e
                delay = windows_attempt_delay(attempt)
                time.sleep(delay)
                continue
            except FileNotFoundError:
                raise
        if last_error is not None:
            raise last_error from None
    else:
        # Linux and Mac
        return file_replace(path_from, path_to)


def atomic_rename(path_from, path_to):
    """
    Replace file or directory

    Args:
        path_from (str): Source file/directory path
        path_to (str): Target file/directory path

    Raises:
        PermissionError: (Windows only) If another process is still reading the file and all retries failed
        FileNotFoundError:
        FileExistError:
    """
    if IS_WINDOWS:
        # PermissionError on Windows if another process is reading
        last_error = None
        for attempt in range(WINDOWS_MAX_ATTEMPT):
            try:
                # Atomic operation
                os.rename(path_from, path_to)
                # success
                return
            except PermissionError as e:
                last_error = e
                delay = windows_attempt_delay(attempt)
                time.sleep(delay)
                continue
            except (FileNotFoundError, FileExistsError):
                raise
            except Exception as e:
                last_error = e
                break
        if last_error is not None:
            raise last_error from None
    else:
        # Linux and Mac
        os.rename(path_from, path_to)


def _is_write_mode(mode):
    """
    Check if an open() mode writes to the file, so the file can be created

    Args:
        mode (str): Open mode, e.g. 'w', 'a+', 'rb'

    Returns:
        bool: True if the mode is a write mode
    """
    return any(char in mode for char in 'wax')


def file_open(file, mode='r', encoding=None, makedir_on_write=True, **kwargs):
    """
    Open a file, create the parent directory on write mode if it is missing

    Read modes never create anything, a missing file raises FileNotFoundError
    like open(). Write modes create the parent directory when the first open()
    fails, so the caller does not have to prepare the directory.

    Args:
        file (str): Target file path
        mode (str): File open mode. Defaults to 'r'.
        encoding (str): Text encoding. Defaults to None.
        makedir_on_write (bool): True to create the missing parent directory
            on write mode. False to behave exactly like open(). Defaults to True.
        **kwargs: Additional arguments passed to open()

    Returns:
        file object: Opened file handle
    """
    try:
        return open(file, mode=mode, encoding=encoding, **kwargs)
    except FileNotFoundError:
        # Read modes behave like open(), the missing path is the caller's problem
        if not makedir_on_write or not _is_write_mode(mode):
            raise
    # Only a missing parent directory makes a write mode fail on the first open
    directory = os.path.dirname(file)
    if directory:
        os.makedirs(directory, exist_ok=True)
    return open(file, mode=mode, encoding=encoding, **kwargs)


def stream_open_args(first_chunk):
    """
    Detect the open() arguments of a stream from its first chunk

    Args:
        first_chunk (str | bytes | bytearray | memoryview | Any):
            First chunk of the stream, b'' for an empty stream

    Returns:
        tuple[str, str | None, str | None]: mode, encoding and newline, to be
            passed to open(), encoding and newline are None in binary mode
    """
    if isinstance(first_chunk, str):
        return 'w', 'utf-8', ''
    elif isinstance(first_chunk, (bytes, bytearray, memoryview)):
        return 'wb', None, None
    else:
        # Default to text mode for other types
        return 'w', 'utf-8', ''


def file_write(file, data):
    """
    Write data into file, auto create directory
    Auto determines write mode based on the type of data.

    Args:
        file (str): Target file path
        data (Union[str, bytes]): Data to write
    """
    if isinstance(data, str):
        mode = 'w'
        encoding = 'utf-8'
        newline = ''
    elif isinstance(data, bytes):
        mode = 'wb'
        encoding = None
        newline = None
        # Create memoryview as Pathlib do
        data = memoryview(data)
    elif isinstance(data, (bytearray, memoryview)):
        mode = 'wb'
        encoding = None
        newline = None
    else:
        typename = str(type(data))
        if typename == "<class 'numpy.ndarray'>":
            mode = 'wb'
            encoding = None
            newline = None
        else:
            mode = 'w'
            encoding = 'utf-8'
            newline = ''

    # Parent directory is created when it is missing
    with file_open(file, mode=mode, encoding=encoding, newline=newline) as f:
        f.write(data)
        # Ensure data flush to disk
        f.flush()
        os.fsync(f.fileno())


def file_write_stream(file, data_generator):
    """
    Creates the file even if the generator yields no data chunk,
    an empty generator writes an empty file, replacing the content of the target.
    Auto determines write mode based on the type of first chunk.

    Args:
        file (str): Target file path
        data_generator (Iterable): An iterable that yields data chunks (str or bytes)
    """
    # Convert generator to iterator to ensure we can peek at first chunk
    data_iter = iter(data_generator)

    # Try to get the first chunk
    try:
        first_chunk = next(data_iter)
    except StopIteration:
        # Generator is empty, an empty file is still written:
        # no chunk to tell text from bytes, and an empty file has no content
        # to encode, so an empty bytes chunk goes through the binary mode
        first_chunk = b''

    # Determine mode, encoding and newline from first chunk
    mode, encoding, newline = stream_open_args(first_chunk)

    # Parent directory is created when it is missing
    with file_open(file, mode=mode, encoding=encoding, newline=newline) as f:
        f.write(first_chunk)
        for chunk in data_iter:
            f.write(chunk)
        # Ensure data flush to disk
        f.flush()
        os.fsync(f.fileno())


def _remove_tmp_on_failure(tmp):
    """
    Remove the tmp file of an atomic write that failed.

    The error of the removal is dropped: the error of the write is the one
    the caller has to handle, the tmp file is the lesser problem.

    Args:
        tmp (str): Temporary file path
    """
    try:
        os.unlink(tmp)
    except OSError:
        pass


def atomic_write(file, data):
    """
    Atomic file write with minimal IO operation
    and handles cases where file might be read by another process.
    A failed write leaves the target untouched and no tmp file behind.

    os.replace() is an atomic operation among all OS,
    we write to temp file then do os.replace()

    Args:
        file (str): Target file path
        data (Union[str, bytes]): Data to write
    """
    tmp = to_tmp_file(file)
    try:
        file_write(tmp, data)
    except BaseException:
        _remove_tmp_on_failure(tmp)
        raise
    atomic_replace_tmp(tmp, file)


def atomic_write_stream(file, data_generator, mode=None):
    """
    Atomic file write with streaming data support.
    Handles cases where file might be read by another process.
    A failed write leaves the target untouched and no tmp file behind.

    os.replace() is an atomic operation among all OS,
    we write to temp file then do os.replace()

    Args:
        file (str): Target file path
        data_generator (Iterable): An iterable that yields data chunks (str or bytes)
        mode (int): POSIX mode of the target file, set on the tmp file before it
            replaces the target, so the mode of the target is never observable
            in between. None to keep the default mode
    """
    tmp = to_tmp_file(file)
    try:
        file_write_stream(tmp, data_generator)
        if mode is not None:
            os.chmod(tmp, mode)
    except BaseException:
        _remove_tmp_on_failure(tmp)
        raise
    atomic_replace_tmp(tmp, file)


def file_read_text(file, encoding='utf-8', errors='strict', newline=None):
    r"""
    Read text file content

    The bytes are read once by file_read_bytes() and decoded here: the io
    layer of a text mode open() costs more than the read of a small file, and
    the decode of the whole content answers the same text.

    The newline argument is the one of open():

    - None: universal newlines, every "\r\n" and every lone "\r" of the
      file is translated to "\n", which is what a text mode open() answers;
    - '', '\n', '\r' or '\r\n': universal newlines are recognized, but the
      line endings are returned untranslated.

    Args:
        file (str): Source file path
        encoding (str): Text encoding. Defaults to 'utf-8'.
        errors (str): Error handling strategy. Defaults to 'strict'.
            'strict', 'ignore', 'replace' and any other errors mode in open()
        newline (str): Newline translation. Defaults to None, translate every
            line ending to '\n'. '' to return the line endings untranslated

    Returns:
        str: File content

    Raises:
        IsADirectoryError: If the path is a folder
        ValueError: If newline is not None, '', '\n', '\r' or '\r\n'
        TypeError: If newline is neither str nor None
    """
    content = file_read_bytes(file)
    # the order of open(): the path is opened first, and the newline is
    # checked before a byte is decoded
    if newline is not None:
        if not isinstance(newline, str):
            raise TypeError(f"argument 'newline' must be str or None, not {type(newline).__name__}")
        if newline not in ('', '\n', '\r', '\r\n'):
            raise ValueError(f'illegal newline value: {newline}')
    content = content.decode(encoding, errors)
    # universal newlines of open(): None translates every line ending to "\n",
    # "\r\n" first and the lone "\r" left, so "\r\r\n" becomes two line
    # breaks; the other values return the endings untranslated
    if newline is None and '\r' in content:
        content = content.replace('\r\n', '\n').replace('\r', '\n')
    return content


def file_read_text_stream(file, encoding='utf-8', errors='strict', newline=None, chunk_size=CHUNK_SIZE):
    r"""
    Read text file content as stream

    The newline argument is the one of open(): None translates every line
    ending to "\n" as the chunks are read, '' and the three explicit endings
    return the line endings untranslated. A "\r\n" of the file is never split
    across two chunks by the translation of None, and it may be split when the
    endings are kept: a caller that keeps the endings joins the chunks before
    it looks for a line break.

    Args:
        file (str): Source file path
        encoding (str): Text encoding. Defaults to 'utf-8'.
        errors (str): Error handling strategy. Defaults to 'strict'.
            'strict', 'ignore', 'replace' and any other errors mode in open()
        newline (str): Newline translation. Defaults to None, translate every
            line ending to '\n'. '' to return the line endings untranslated
        chunk_size (int): Size of chunks to read. Defaults to 256KB.

    Yields:
        str: Generator yielding file content chunks

    Raises:
        ValueError: If newline is not None, '', '\n', '\r' or '\r\n'
        TypeError: If newline is neither str nor None
    """
    with open(file, mode='r', encoding=encoding, errors=errors, newline=newline) as f:
        while 1:
            chunk = f.read(chunk_size)
            if not chunk:
                return
            yield chunk


def file_read_bytes_stat(file):
    """
    Read binary file content and the mode of the file, in one open

    The file is opened with os.open() instead of open(): the io layer builds
    an object per file, which costs more than the read of a small file. The
    size comes from os.fstat() on the same descriptor, so one os.read() of the
    exact size returns the whole content. The read is not split into chunks: a
    chunked read costs one more copy per file plus a system call per chunk,
    and it is slower in both small and large files. A short read is repeated,
    POSIX allows read() to return less than requested; an empty file skips the
    read altogether.

    A path that holds a folder answers IsADirectoryError here, on every
    platform: POSIX opens a folder for reading and refuses the read, Windows
    refuses the open() with the PermissionError it also uses for a file
    another process holds. Naming the folder in this primitive keeps the
    knowledge in one place, and the retry of the atomic layer never sees a
    folder at all.

    Args:
        file (str): Source file path

    Returns:
        tuple[bytes, int]: File content and st_mode of the file

    Raises:
        IsADirectoryError: If the path is a folder
    """
    # O_BINARY is required on Windows: os.open() defaults to text mode there
    try:
        fd = os.open(file, os.O_RDONLY | O_BINARY)
    except PermissionError:
        # a folder never becomes openable, the attempts of the caller would
        # only repeat the same lookup for the same answer
        _raise_is_a_directory(file)
        raise
    try:
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            # POSIX opens a folder for reading and fails on the read: name it
            # before the read, the same answer Windows gives above
            raise IsADirectoryError(errno.EISDIR, 'Is a directory', file)
        size = st.st_size
        if not size:
            # an empty file has nothing to read
            return b'', st.st_mode
        chunks = []
        while size:
            chunk = os.read(fd, size)
            if not chunk:
                # the file shrank after fstat()
                break
            chunks.append(chunk)
            size -= len(chunk)
        if len(chunks) == 1:
            return chunks[0], st.st_mode
        return b''.join(chunks), st.st_mode
    finally:
        os.close(fd)


def file_read_bytes(file):
    """
    Read binary file content

    Args:
        file (str): Source file path

    Returns:
        bytes: File content

    Raises:
        IsADirectoryError: If the path is a folder
    """
    return file_read_bytes_stat(file)[0]


def file_read_bytes_stream(file, chunk_size=CHUNK_SIZE):
    """
    Read binary file content as stream

    Args:
        file (str): Source file path
        chunk_size (int): Size of chunks to read. Defaults to 256KB.

    Yields:
        bytes: Generator yielding file content chunks
    """
    with open(file, mode='rb') as f:
        while 1:
            chunk = f.read(chunk_size)
            if not chunk:
                return
            yield chunk


def file_read_bytes_into(file, buffer):
    """
    Read binary file content into memoryview(bytearray())

    Args:
        file (str): Source file path
        buffer (memoryview | bytearray):

    Yields:
        int: Length read
    """
    with open(file, mode='rb') as f:
        while 1:
            n = f.readinto(buffer)
            if not n:
                return
            yield n


def atomic_read_text(file, encoding='utf-8', errors='strict', newline=None):
    r"""
    Atomic file read with minimal IO operation

    A path that holds a folder answers IsADirectoryError, named by the
    primitive before the failure reaches this retry, so no attempt is spent on
    it.

    Args:
        file (str): Source file path
        encoding (str): Text encoding. Defaults to 'utf-8'.
        errors (str): Error handling strategy. Defaults to 'strict'.
            'strict', 'ignore', 'replace' and any other errors mode in open()
        newline (str): Newline translation. Defaults to None, translate every
            line ending to '\n'. '' to return the line endings untranslated

    Returns:
        str: File content

    Raises:
        IsADirectoryError: If the path is a folder
        ValueError: If newline is not None, '', '\n', '\r' or '\r\n'
        TypeError: If newline is neither str nor None
    """
    if IS_WINDOWS:
        # PermissionError on Windows if another process is replacing
        last_error = None
        for attempt in range(WINDOWS_MAX_ATTEMPT):
            try:
                return file_read_text(file, encoding=encoding, errors=errors, newline=newline)
            except PermissionError as e:
                # a folder never reaches this branch, file_read_text() names it
                # before the retry sees the error
                last_error = e
                delay = windows_attempt_delay(attempt)
                time.sleep(delay)
                continue
        if last_error is not None:
            raise last_error from None
    else:
        # Linux and Mac allow reading while replacing
        return file_read_text(file, encoding=encoding, errors=errors, newline=newline)


def atomic_read_text_stream(file, encoding='utf-8', errors='strict', newline=None, chunk_size=CHUNK_SIZE):
    r"""
    Atomic file read with streaming support

    Args:
        file (str): Source file path
        encoding (str): Text encoding. Defaults to 'utf-8'.
        errors (str): Error handling strategy. Defaults to 'strict'.
            'strict', 'ignore', 'replace' and any other errors mode in open()
        newline (str): Newline translation. Defaults to None, translate every
            line ending to '\n'. '' to return the line endings untranslated
        chunk_size (int): Size of chunks to read. Defaults to 256KB.

    Yields:
        str: Generator yielding file content chunks

    Raises:
        IsADirectoryError: If the path is a folder
        ValueError: If newline is not None, '', '\n', '\r' or '\r\n'
        TypeError: If newline is neither str nor None
    """
    if IS_WINDOWS:
        # PermissionError on Windows if another process is replacing
        last_error = None
        for attempt in range(WINDOWS_MAX_ATTEMPT):
            try:
                yield from file_read_text_stream(
                    file, encoding=encoding, errors=errors, newline=newline, chunk_size=chunk_size)
                return
            except PermissionError as e:
                last_error = e
                # a folder never becomes openable, the attempts after this one
                # would only repeat the same lookup for the same answer
                if attempt == 0:
                    _raise_is_a_directory(file)
                delay = windows_attempt_delay(attempt)
                time.sleep(delay)
                continue
        if last_error is not None:
            raise last_error from None
    else:
        # Linux and Mac allow reading while replacing
        yield from file_read_text_stream(
            file, encoding=encoding, errors=errors, newline=newline, chunk_size=chunk_size)
        return


def atomic_read_bytes(file):
    """
    Atomic file read with minimal IO operation

    A path that holds a folder answers IsADirectoryError, named by the
    primitive before the failure reaches this retry, so no attempt is spent on
    it.

    Args:
        file (str): Source file path

    Returns:
        bytes: File content

    Raises:
        IsADirectoryError: If the path is a folder
    """
    if IS_WINDOWS:
        # PermissionError on Windows if another process is replacing
        last_error = None
        for attempt in range(WINDOWS_MAX_ATTEMPT):
            try:
                return file_read_bytes(file)
            except PermissionError as e:
                # a folder never reaches this branch, file_read_bytes() names
                # it before the retry sees the error
                last_error = e
                delay = windows_attempt_delay(attempt)
                time.sleep(delay)
                continue
        if last_error is not None:
            raise last_error from None
    else:
        # Linux and Mac allow reading while replacing
        return file_read_bytes(file)


def atomic_read_stat(file):
    """
    Atomic file read of the content and the mode, in one open

    The content and st_mode come from the same descriptor, so a replace of the
    file in between can not mix the content of one version with the mode of
    another.

    A path that holds a folder answers IsADirectoryError, named by the
    primitive before the failure reaches this retry, so no attempt is spent on
    it.

    Args:
        file (str): Source file path

    Returns:
        tuple[bytes, int]: File content and st_mode of the file

    Raises:
        IsADirectoryError: If the path is a folder
    """
    if IS_WINDOWS:
        # PermissionError on Windows if another process is replacing
        last_error = None
        for attempt in range(WINDOWS_MAX_ATTEMPT):
            try:
                return file_read_bytes_stat(file)
            except PermissionError as e:
                # a folder never reaches this branch, file_read_bytes_stat()
                # names it before the retry sees the error
                last_error = e
                delay = windows_attempt_delay(attempt)
                time.sleep(delay)
                continue
        if last_error is not None:
            raise last_error from None
    else:
        # Linux and Mac allow reading while replacing
        return file_read_bytes_stat(file)


def atomic_read_bytes_stream(file, chunk_size=CHUNK_SIZE):
    """
    Atomic file read with streaming support

    Args:
        file (str): Source file path
        chunk_size (int): Size of chunks to read. Defaults to 256KB.

    Yields:
        bytes: Generator yielding file content chunks

    Raises:
        IsADirectoryError: If the path is a folder
    """
    if IS_WINDOWS:
        # PermissionError on Windows if another process is replacing
        last_error = None
        for attempt in range(WINDOWS_MAX_ATTEMPT):
            try:
                yield from file_read_bytes_stream(file, chunk_size=chunk_size)
                return
            except PermissionError as e:
                last_error = e
                # a folder never becomes openable, the attempts after this one
                # would only repeat the same lookup for the same answer
                if attempt == 0:
                    _raise_is_a_directory(file)
                delay = windows_attempt_delay(attempt)
                time.sleep(delay)
                continue
        if last_error is not None:
            raise last_error from None
    else:
        # Linux and Mac allow reading while replacing
        yield from file_read_bytes_stream(file, chunk_size=chunk_size)
        return


def atomic_read_bytes_into(file, buffer):
    """
    Read binary file content into memoryview(bytearray())

    Args:
        file (str): Source file path
        buffer (memoryview | bytearray):

    Yields:
        int: Length read

    Raises:
        IsADirectoryError: If the path is a folder
    """
    if IS_WINDOWS:
        # PermissionError on Windows if another process is replacing
        last_error = None
        for attempt in range(WINDOWS_MAX_ATTEMPT):
            try:
                yield from file_read_bytes_into(file, buffer)
                return
            except PermissionError as e:
                last_error = e
                # a folder never becomes openable, the attempts after this one
                # would only repeat the same lookup for the same answer
                if attempt == 0:
                    _raise_is_a_directory(file)
                delay = windows_attempt_delay(attempt)
                time.sleep(delay)
                continue
        if last_error is not None:
            raise last_error from None
    else:
        # Linux and Mac allow reading while replacing
        yield from file_read_bytes_into(file, buffer)
        return


def atomic_open(file, mode='r', encoding=None, makedir_on_write=True, **kwargs):
    """
    Open a file atomically with retry on PermissionError (Windows only).

    Unlike atomic_write, this returns an open file handle rather than
    writing data atomically. The PermissionError retry handles cases
    where the file is temporarily locked by another process.
    file_open() creates the missing parent directory on write mode.

    Args:
        file (str): Target file path
        mode (str): File open mode. Defaults to 'r'.
        encoding (str): Text encoding. Defaults to None.
        makedir_on_write (bool): True to create the missing parent directory
            on write mode. False to behave exactly like open(). Defaults to True.
        **kwargs: Additional arguments passed to open()

    Returns:
        file object: Opened file handle

    Raises:
        IsADirectoryError: If the path is a folder

    Examples:
        # Append-mode log file
        with atomic_open('log.txt', mode='a', encoding='utf-8') as f:
            f.write('hello\\n')

        # Read-mode with error handling
        f = atomic_open('config.json', mode='r', encoding='utf-8')
        data = f.read()
        f.close()
    """
    if IS_WINDOWS:
        last_error = None
        for attempt in range(WINDOWS_MAX_ATTEMPT):
            try:
                return file_open(
                    file, mode=mode, encoding=encoding, makedir_on_write=makedir_on_write, **kwargs
                )
            except PermissionError as e:
                last_error = e
                # a folder never becomes openable, the attempts after this one
                # would only repeat the same lookup for the same answer
                if attempt == 0:
                    _raise_is_a_directory(file)
                delay = windows_attempt_delay(attempt)
                time.sleep(delay)
                continue
        if last_error is not None:
            raise last_error from None
    else:
        return file_open(file, mode=mode, encoding=encoding, makedir_on_write=makedir_on_write, **kwargs)


def _copy_iter(source, buffer, chunk_size):
    """
    Args:
        source (str): Source file path
        buffer (memoryview | bytearray):

    Yields:
        buffer
    """
    for n in atomic_read_bytes_into(source, buffer):
        if not n:
            return
        elif n < chunk_size:
            yield buffer[:n]
        else:
            yield buffer


def file_copy(source, target, chunk_size=CHUNK_SIZE):
    """
    Copy file with memory reuse

    Args:
        source (str):
        target (str):
        chunk_size (int):
    """
    buffer = memoryview(bytearray(chunk_size))
    stream = _copy_iter(source, buffer, chunk_size)
    file_write_stream(target, stream)


def atomic_copy(source, target, chunk_size=CHUNK_SIZE):
    """
    Atomic file write with minimal IO operation and memory usage
    A failed copy leaves the target untouched and no tmp file behind.

    The tmp file lives next to the target, not next to the source: the write
    creates the missing folder of the target, and os.replace() stays inside
    the folder of the target, which is the same filesystem by definition.
    A tmp file next to the source may be on another device, where os.replace()
    is not atomic and fails with OSError(EXDEV).

    Args:
        source (str):
        target (str):
        chunk_size (int):
    """
    tmp = to_tmp_file(target)
    try:
        file_copy(source, tmp, chunk_size=chunk_size)
    except BaseException:
        _remove_tmp_on_failure(tmp)
        raise
    atomic_replace_tmp(tmp, target)


def _makedir_of(file):
    """
    Create the parent folders of a file, the root of the path excluded.

    Args:
        file (str): Path of the file

    Returns:
        bool: True when the folders were created, False when the path has no
            parent to create
    """
    directory = os.path.dirname(file)
    if not directory:
        return False
    os.makedirs(directory, exist_ok=True)
    return True


def file_ensure_exist(file, mode=0o666, default=b''):
    """
    Ensure a file exists with minimal I/O operations using os.open.
    Uses O_EXCL flag to atomically check and create in one operation.

    A missing parent folder is created on the failure of the first attempt, so
    the common case (the file exists, or its folder does) costs one os.open
    and nothing else.

    Args:
        file (str):
        mode (int):
        default (bytes): Default content to write if file doesn't exist

    Returns:
        bool: True if file just created
    """
    # O_CREAT | O_EXCL | O_WRONLY ensures atomic "create if not exists" operation
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(file, flags, mode)
    except FileExistsError:
        # File already exists
        return False
    except FileNotFoundError:
        # The parent folder is missing, the only reason a create reports this
        try:
            if not _makedir_of(file):
                return False
            fd = os.open(file, flags, mode)
        except FileExistsError:
            # Another process created the file in between
            return False
        except OSError:
            return False
    except OSError:
        # Other errors
        return False
    # If we get here, the file was created successfully
    try:
        if default:
            os.write(fd, default)
    finally:
        os.close(fd)
    return True


def file_touch(file, mode=0o666, exist_ok=True):
    """
    Touch a file, copied from pathlib
    - If file not exist, create file
    - If file exist, set modify time to now

    A missing parent folder is created, so the caller does not have to prepare
    the tree of a file it only touches.

    Args:
        file (str):
        mode (int):
        exist_ok (bool):
    """
    if exist_ok:
        # First try to bump modification time
        # Implementation note: GNU touch uses the UTIME_NOW option of
        # the utimensat() / futimens() functions.
        try:
            os.utime(file, None)
        except OSError:
            # Avoid exception chaining
            pass
        else:
            return
    flags = os.O_CREAT | os.O_WRONLY
    if not exist_ok:
        flags |= os.O_EXCL
    try:
        fd = os.open(file, flags, mode)
    except FileNotFoundError:
        # The parent folder is missing, the only reason a create reports this
        if not _makedir_of(file):
            raise
        fd = os.open(file, flags, mode)
    os.close(fd)


def file_remove(file):
    """
    Remove a file non-atomic

    Args:
        file (str): File path to remove

    Returns:
        bool: If removed
    """
    try:
        os.unlink(file)
        return True
    except FileNotFoundError:
        # If file not exist, just no need to remove
        return False


def atomic_remove(file):
    """
    Atomic file remove

    A folder is never removed: the unlink of one is refused on every platform
    and no wait makes it removable, so the error is raised on the first
    attempt instead of being retried as if a lock held it.

    Args:
        file (str): File path to remove

    Returns:
        bool: If success
    """
    if IS_WINDOWS:
        # PermissionError on Windows if another process is replacing
        last_error = None
        for attempt in range(WINDOWS_MAX_ATTEMPT):
            try:
                return file_remove(file)
            except PermissionError as e:
                last_error = e
                # Windows reports the same error for the unlink of a folder, of
                # a file another process holds open, and of a file without the
                # write attribute, so the error alone does not separate a wait
                # from a hopeless call. One os.lstat() on the failure path
                # answers it, the success path pays nothing.
                try:
                    st = os.lstat(file)
                except (FileNotFoundError, NotADirectoryError):
                    # another process removed the entry, or a parent of it
                    # became a file: no file is left to remove
                    return False
                except OSError:
                    # the kind of the path cannot be read (a parent without the
                    # search permission, a link loop, a path too long): no wait
                    # changes that
                    st = None
                if st is None or stat.S_ISDIR(st.st_mode):
                    # unlink() never removes a folder, whatever the wait
                    raise
                delay = windows_attempt_delay(attempt)
                time.sleep(delay)
                continue
        if last_error is not None:
            raise last_error from None
    else:
        # Linux and Mac allow deleting while another process is reading
        # The directory entry is removed but the storage allocated to the file is not made available
        # until the original file is no longer in use.
        return file_remove(file)


def folder_rmtree(folder, may_symlinks=True):
    """
    Recursively remove a folder and its content

    Args:
        folder (str): Folder path to remove
        may_symlinks (bool): Whether to handle symlinks. Defaults to True.
            False if you already know it's not a symlink

    Returns:
        bool: If removed
    """
    try:
        # If it's a symlinks, unlink it
        if may_symlinks and os.path.islink(folder):
            return file_remove(folder)
        # Iter folder
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    folder_rmtree(entry.path, may_symlinks=False)
                else:
                    # File or symlink
                    # Just remove the symlink, not what it points to
                    try:
                        file_remove(entry.path)
                    except PermissionError:
                        # Another process is reading/writing
                        pass

    except FileNotFoundError:
        # directory to clean up does not exist, no need to clean up
        return False
    except NotADirectoryError:
        return file_remove(folder)

    # Remove empty folder
    # May raise OSError if it's still not empty
    try:
        os.rmdir(folder)
        return True
    except FileNotFoundError:
        return False
    except NotADirectoryError:
        return file_remove(folder)
    except OSError:
        return False


def atomic_rmtree(folder):
    """
    Atomic folder rmtree
    Rename folder as temp folder and remove it,
    folder can be removed by atomic_failure_cleanup at next startup if remove gets interrupted

    Args:
        folder (str): Folder path to remove

    Returns:
        bool: If success
    """
    tmp = to_tmp_file(folder)
    try:
        atomic_replace(folder, tmp)
    except FileNotFoundError:
        # Folder not exist, no need to rmtree
        return False
    return folder_rmtree(tmp)


def is_empty_folder(folder, ignore_pycache=False):
    """
    Args:
        folder (str):
        ignore_pycache (bool): True to treat as empty folder if there's only one __pycache__

    Returns:
        bool: True if `root` is an empty folder
            False if `root` not exist, or is file, or having any error
    """
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if ignore_pycache:
                    if entry.name == '__pycache__':
                        continue
                    else:
                        # having any non-pycache
                        return False
                else:
                    # having any entry
                    return False
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False


def folder_rmtree_empty(folder):
    """
    Remove an empty folder.
    If folder is not empty, do nothing

    Args:
        folder (str): Folder path to remove

    Returns:
        bool: True if success
    """
    try:
        os.rmdir(folder)
        return True
    except FileNotFoundError:
        return False
    except NotADirectoryError:
        return False
    except OSError:
        return False


def atomic_rmtree_empty(folder):
    """
    Atomic remove an empty folder.
    If folder is not empty, do nothing.

    Args:
        folder (str): Folder path to remove

    Returns:
        bool: If success
    """
    if not is_empty_folder(folder):
        # Folder not exist, or not empty, no need to rmtree
        return False
    tmp = to_tmp_file(folder)
    try:
        atomic_replace(folder, tmp)
    except FileNotFoundError:
        # Folder removed by another process after the empty check
        return False
    return folder_rmtree_empty(tmp)


def atomic_failure_cleanup(folder, recursive=False):
    """
    Cleanup remaining temp file under given path.
    In most cases there should be no remaining temp files unless write process get interrupted.

    This method should only be called at startup
    to avoid deleting temp files that another process is writing.

    Args:
        folder (str): Folder path to clean
        recursive (bool): Whether to clean subdirectories. Defaults to False.
    """
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if is_tmp_file(entry.name):
                    try:
                        # Delete temp file or directory
                        if entry.is_dir(follow_symlinks=False):
                            folder_rmtree(entry.path, may_symlinks=False)
                        else:
                            file_remove(entry.path)
                    except PermissionError:
                        # Another process is reading/writing
                        pass
                    except Exception:
                        pass
                else:
                    if recursive:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                # Normal directory
                                atomic_failure_cleanup(entry.path, recursive=True)
                        except PermissionError:
                            # Another process is reading/writing
                            pass
                        except Exception:
                            pass

    except FileNotFoundError:
        # directory to clean up does not exist, no need to clean up
        pass
    except NotADirectoryError:
        file_remove(folder)
    except Exception:
        # Ignore all failures, it doesn't matter if tmp files still exist
        pass
