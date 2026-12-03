"""
Process priority, read and written through the psutil C extensions.

`nice_get(pid)` and `nice_set(pid, value)` are the functions behind
`psutil.Process.nice()`. A posix platform carries a nice value, Windows carries
a priority class. On Windows `nice_get()` answers the class as a bare int,
where `psutil.Process.nice()` wraps it in the `Priority` enum of
`psutil._pswindows`: the two compare equal, an `is` comparison and the repr do
not.
"""
import os
import sys

import psutil


def load_priority_functions(cext):
    """
    Pick the getpriority() / setpriority() out of the psutil extensions.

    psutil <= 7.1.1 keeps both functions in the shared `psutil._psutil_posix`
    extension, which is the api those releases were tested with, so it is used
    whenever it is there. psutil >= 7.1.2 removed that extension and moved both
    functions into the C extension of each platform, where they are named
    proc_priority_get() / proc_priority_set(). Only the posix platforms need
    this lookup: `psutil._psutil_windows` has carried both functions under the
    new names since psutil 5.9.3.

    Args:
        cext (module): C extension of the current platform, such as
            `psutil._psutil_linux`

    Returns:
        "tuple[callable, callable]": getpriority(pid) and setpriority(pid, value)
    """
    try:
        import psutil._psutil_posix as cext_posix
    except ImportError:
        return cext.proc_priority_get, cext.proc_priority_set
    return cext_posix.getpriority, cext_posix.setpriority


if psutil.WINDOWS:
    import psutil._psutil_windows as cext

    # [MODIFIED] nice_get() answers a bare int instead of the Priority enum
    # that psutil.Process.nice() answers, see the module docstring.
    nice_get, nice_set = cext.proc_priority_get, cext.proc_priority_set

elif psutil.LINUX:
    import psutil._psutil_linux as cext

    nice_get, nice_set = load_priority_functions(cext)

elif psutil.MACOS:
    import psutil._psutil_osx as cext

    nice_get, nice_set = load_priority_functions(cext)

elif psutil.BSD:
    import psutil._psutil_bsd as cext

    nice_get, nice_set = load_priority_functions(cext)

elif psutil.SUNOS:
    import psutil._psutil_sunos as cext
    from psutil._common import get_procfs_path
    from psutil._pssunos import proc_info_map

    _, _priority_set = load_priority_functions(cext)

    def nice_get(pid):
        # getpriority(3) does not work for realtime processes, psinfo is what
        # ps uses, so psinfo is read for every pid instead of only the
        # realtime ones, like psutil does
        return cext.proc_basic_info(pid, get_procfs_path())[proc_info_map['nice']]

    def nice_set(pid, value):
        # setpriority(3) answers ESRCH for these pids, no matter what
        if pid in (2, 3):
            raise psutil.AccessDenied(pid)
        return _priority_set(pid, value)

elif psutil.AIX:
    import psutil._psutil_aix as cext

    nice_get, nice_set = load_priority_functions(cext)

else:  # pragma: no cover
    raise NotImplementedError('platform %s is not supported' % sys.platform)


def set_lower_process_priority(pid=None):
    """
    Args:
        pid (int): Pid to set lower process priority,
            None to set current process

    Returns:
        Tuple[bool, Exception]: Whether success and any exception that occur
            On windows, if you try to lower an admin process, you may get PermissionError
            On Unix, if current process is already lower than nice=10, you may get error
                because lower nice requires root
    """
    if pid is None:
        pid = os.getpid()
    if psutil.WINDOWS:
        nice = psutil.BELOW_NORMAL_PRIORITY_CLASS
    else:
        nice = 10
    try:
        nice_set(pid, nice)
        return True, None
    except Exception as e:
        return False, e


def set_lowest_process_priority(pid=None):
    """
    Args:
        pid (int): Pid to set the lowest process priority possible,
            None to set current process

    Returns:
        Tuple[bool, Exception]: Whether success and any exception that occur
            On windows, if you try to lower an admin process, you may get PermissionError
            On Unix, if current process is already lower than nice=10, you may get error
                because lower nice requires root
    """
    if pid is None:
        pid = os.getpid()
    if psutil.WINDOWS:
        nice = psutil.IDLE_PRIORITY_CLASS
    else:
        nice = 19
    try:
        nice_set(pid, nice)
        return True, None
    except Exception as e:
        return False, e
