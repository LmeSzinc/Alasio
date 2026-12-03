"""
Process termination through `os.kill` and the psutil C extensions.

`terminate(pid)` / `kill(pid)` are the calls behind `psutil.Process.terminate()`
and `.kill()`, and they answer the same exceptions: a process that is gone is a
`psutil.NoSuchProcess`, a signal that is refused is a `psutil.AccessDenied`, and
any other error is passed through as it was raised.

The two wrappers below report the answer as `(ok, error)`: a caller that only
needs to know whether the signal was sent uses the bool, and a caller that has
to tell a missing process from a denied one inspects the error, without caring
about the platform.
"""
import errno
import os
import signal
import sys

import psutil

if psutil.POSIX:

    def _send_signal(pid, sig):
        if pid < 0:
            raise ValueError("pid must be a positive integer")
        if pid == 0:
            # see "man 2 kill"
            raise ValueError(
                "preventing sending signal to process with PID 0 as it "
                "would affect every process in the process group of the "
                "calling process (os.getpid()) instead of PID 0")
        try:
            os.kill(pid, sig)
        except ProcessLookupError as err:
            # A zombie of OpenBSD answers ProcessLookupError although it is
            # still in the process table, see psutil.
            if psutil.OPENBSD and psutil.pid_exists(pid):
                raise psutil.ZombieProcess(pid) from err
            raise psutil.NoSuchProcess(pid) from err
        except PermissionError as err:
            raise psutil.AccessDenied(pid) from err

    def terminate(pid):
        _send_signal(pid, signal.SIGTERM)

    def kill(pid):
        _send_signal(pid, signal.SIGKILL)

elif psutil.WINDOWS:
    import psutil._psutil_windows as cext

    def _convert_oserror(err, pid):
        """
        Answer the exception that psutil.Process.terminate() would answer

        Args:
            err (OSError): Error raised by the C extension
            pid (int): Process the call was made on

        Returns:
            Exception: psutil.NoSuchProcess for a process that is gone,
                psutil.AccessDenied for a refused signal, err itself when it is
                another error
        """
        # ERROR_ACCESS_DENIED and ERROR_PRIVILEGE_NOT_HELD of winerror.h
        if isinstance(err, PermissionError) or getattr(err, 'winerror', None) in (5, 1314):
            return psutil.AccessDenied(pid)
        if isinstance(err, ProcessLookupError) or err.errno == errno.ESRCH:
            return psutil.NoSuchProcess(pid)
        return err

    def _kill(pid):
        try:
            cext.proc_kill(pid)
        except OSError as err:
            raise _convert_oserror(err, pid) from err

    # On windows psutil.Process.terminate() is an alias for kill()
    terminate = kill = _kill

else:  # pragma: no cover
    raise NotImplementedError('platform %s is not supported' % sys.platform)


def process_terminate(pid):
    """
    Terminate the process with SIGTERM
    On Windows this is an alias for kill()

    Args:
        pid (int): Process to terminate

    Returns:
        Tuple[bool, Exception]: Whether the signal was sent and the exception
            that stopped it, None on success. A process that no longer exists
            answers psutil.NoSuchProcess, a refused signal answers
            psutil.AccessDenied, like psutil.Process.terminate() does. See the
            module docstring.
    """
    try:
        terminate(pid)
        return True, None
    except Exception as e:
        return False, e


def process_kill(pid):
    """
    Terminate the process with SIGKILL

    Args:
        pid (int): Process to kill

    Returns:
        Tuple[bool, Exception]: Whether the signal was sent and the exception
            that stopped it, None on success. A process that no longer exists
            answers psutil.NoSuchProcess, a refused signal answers
            psutil.AccessDenied, like psutil.Process.kill() does. See the
            module docstring.
    """
    try:
        kill(pid)
        return True, None
    except Exception as e:
        return False, e
