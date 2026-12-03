import sys

import psutil

# Windows answers ERROR_PARTIAL_COPY (299) when ReadProcessMemory can only copy
# part of the target process: the process is being created or terminated at that
# moment, and the same read usually succeeds a moment later.
# https://github.com/giampaolo/psutil/issues/875
ERROR_PARTIAL_COPY = 299


class PartialCopy(Exception):
    """
    A process answered ERROR_PARTIAL_COPY and its cmdline is worth reading again

    ReadProcessMemory answers it while the target process is being created or
    terminated, so the same read usually succeeds a moment later and the caller
    may retry instead of dropping the process.
    """

    def __init__(self, pid):
        """
        Args:
            pid (int): Process that answered ERROR_PARTIAL_COPY
        """
        super().__init__('process %s answered ERROR_PARTIAL_COPY' % pid)
        self.pid = pid


# psutil.Process.cmdline()
if psutil.LINUX:
    import psutil._psutil_linux as cext
    from psutil._common import get_procfs_path, open_text

    def cmdline(pid):
        procfs_path = get_procfs_path()
        with open_text("%s/%s/cmdline" % (procfs_path, pid)) as f:
            data = f.read()
        if not data:
            # [MODIFIED] No raises for zombie process because error processes will be ignored
            # self._raise_if_zombie()
            return []
        # 'man proc' states that args are separated by null bytes '\0'
        # and last char is supposed to be a null byte. Nevertheless
        # some processes may change their cmdline after being started
        # (via setproctitle() or similar), they are usually not
        # compliant with this rule and use spaces instead. Google
        # Chrome process is an example. See:
        # https://github.com/giampaolo/psutil/issues/1179
        sep = '\x00' if data.endswith('\x00') else ' '
        if data.endswith(sep):
            data = data[:-1]
        cmdline = data.split(sep)
        # Sometimes last char is a null byte '\0' but the args are
        # separated by spaces, see: https://github.com/giampaolo/psutil/
        # issues/1179#issuecomment-552984549
        if sep == '\x00' and len(cmdline) == 1 and ' ' in data:
            cmdline = data.split(' ')
        return cmdline

elif psutil.WINDOWS:
    import psutil._psutil_windows as cext

    def cmdline(pid):
        # [MODIFIED] No permission fallback on windows 8.1+.
        # Reading the PEB needs the memory of the target process, so a process
        # of another user -- a SYSTEM service in particular -- answers
        # AccessDenied and stays invisible to process_iter(). psutil retries
        # such a process with use_peb=False, which asks
        # NtQueryInformationProcess(ProcessCommandLineInformation) instead and
        # needs fewer access rights. This fork does not: the only caller looks
        # for a process of its own user, and the retry costs a second call for
        # every protected process.
        # [MODIFIED] No WINVER check. The one in psutil guards that retry and
        # nothing else: both of its branches read the PEB first, and
        # use_peb=False raises "requires Windows 8.1+" below 8.1 on its own.
        # Without the retry the version has nothing left to decide.
        # [MODIFIED] No retry_error_partial_copy here. ERROR_PARTIAL_COPY is
        # retried by process_iter() after it has read the whole process table:
        # that scan gives the process the few milliseconds it needs to leave
        # the transition, without stalling the scan for up to one second.
        # [MODIFIED] No PY2 support
        return cext.proc_cmdline(pid, use_peb=True)

elif psutil.MACOS:
    import psutil._psutil_osx as cext

    def cmdline(pid):
        return cext.proc_cmdline(pid)

elif psutil.BSD:
    import psutil._psutil_bsd as cext

    def cmdline(pid):
        if psutil.OPENBSD and pid == 0:
            return []  # ...else it crashes
        elif psutil.NETBSD:
            # XXX - most of the times the underlying sysctl() call on
            # NetBSD and OpenBSD returns a truncated string. Also
            # /proc/pid/cmdline behaves the same so it looks like this
            # is a kernel bug.

            # [MODIFIED] No try except because error processes will be ignored
            return cext.proc_cmdline(pid)

        else:
            return cext.proc_cmdline(pid)


elif psutil.SUNOS:
    import psutil._psutil_sunos as cext
    from psutil._common import get_procfs_path

    def cmdline(pid):
        # [MODIFIED] Flatten _proc_name_and_args
        procfs_path = get_procfs_path()
        proc_name_and_args = cext.proc_name_and_args(pid, procfs_path)
        return proc_name_and_args[1].split(' ')


elif psutil.AIX:
    import psutil._psutil_aix as cext

    def cmdline(pid):
        return cext.proc_args(pid)

else:  # pragma: no cover
    raise NotImplementedError('platform %s is not supported' % sys.platform)


def get_cmdline(pid, raise_partial_copy=False):
    """
    Args:
        pid (int):
        raise_partial_copy (bool): Raise PartialCopy instead of answering []
            when the process is transiently unreadable. Defaults to False.

    Returns:
        list[str]: process cmdline or [] on error

    Raises:
        PartialCopy: If raise_partial_copy is True and the process answered
            ERROR_PARTIAL_COPY, which is worth reading again
    """
    try:
        # This would be fast on psutil<=5.9.8 taking overall time 0.027s
        # but taking 0.39s on psutil>=6.0.0
        return cmdline(pid)
    except Exception as e:
        # psutil.AccessDenied
        # NoSuchProcess: process no longer exists (pid=xxx)
        # ProcessLookupError: [Errno 3] assume no such process (originated from psutil_pid_is_running -> 0)
        # OSError: [WinError 87] 参数错误。: '(originated from ReadProcessMemory)'
        # OverflowError: pid does not fit the pid type of the C binding
        if raise_partial_copy and is_partial_copy_error(e):
            raise PartialCopy(pid) from e
        return []


def is_partial_copy_error(error):
    """
    Check if an error means a transient, partially readable process

    ERROR_PARTIAL_COPY is a Windows error and only Windows errors carry the
    winerror field. errno is not a substitute: the C extension maps the Windows
    error to an errno of its own, so a real partial copy reports errno 22 and a
    process that fails for another reason could report some other value.

    Args:
        error (Exception): Error raised by cmdline()

    Returns:
        bool: True if the cmdline is worth reading again
    """
    if not psutil.WINDOWS:
        return False
    return getattr(error, 'winerror', None) == ERROR_PARTIAL_COPY


def get_executable(pid):
    """
    Args:
        pid (int):

    Returns:
        str: process executable or "" on error
    """
    cmd = get_cmdline(pid)
    if cmd:
        return cmd[0]
    else:
        return ''
