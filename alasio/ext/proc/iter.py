import time

import psutil
from psutil import _psplatform as psplatform

from alasio.ext.proc.cmd import PartialCopy, get_cmdline

# proc.py is an alternative of psutil.
# It's 10+ times faster by directly access psutil's C bindings

# A process that answered ERROR_PARTIAL_COPY needs a moment to leave the
# transition. time.sleep() rounds up to the windows timer, so asking for 1ms
# waits about 2ms, still far below the roughly one second psutil spends on its
# 33 retries.
PARTIAL_COPY_RETRY_WAIT = 0.001


# psutil.pids()
def pids() -> "list[int]":
    """
    List all running process ids, equivalent to `psutil.pids()`

    The pids are a snapshot: the system reuses them, and no creation time is
    read here, so a pid must not be held after the scan that produced it.

    Returns:
        "list[int]": Pids in ascending order
    """
    # [MODIFIED] No global variable _LOWEST_PID. psutil only reads it in
    # Process.parent(), which falls back to a fresh pids() call when it was
    # never set, so leaving it out costs at most one more pids() call there
    # and never changes the result.
    return sorted(psplatform.pids())


def _is_acceptable_cmdline(cmd):
    """
    Check if a cmdline belongs to a process that process_iter() reports on windows

    Args:
        cmd (list[str]): cmdline read from a process

    Returns:
        bool: True if the exe is not empty and is not the console host
    """
    if not cmd:
        return False
    exe = cmd[0]
    # A command line may hold a single empty argument, which is not a path
    if not exe:
        return False
    # A console host is started as \??\C:\Windows\system32\conhost.exe, one per
    # console window, and a machine with many consoles open has hundreds of
    # them. It is never an emulator, so it is skipped by its file name.
    # Every other exe is reported even when it comes with an NT path: the win32
    # file api reads \??\C:\... as C:\..., so dropping every \??\ prefixed exe
    # would hide a process that the caller is still able to use.
    if exe.rpartition('\\')[2].rpartition('/')[2].lower() == 'conhost.exe':
        return False
    return True


def process_iter():
    """
    Iter all running processes, equivalent to `psutil.process_iter()`

    Processes without a readable cmdline, the idle processes (0 and 4) and the
    console host (conhost.exe) are skipped.

    A process that is being created or terminated can answer
    ERROR_PARTIAL_COPY. Such a process is read again after the first pass, so
    it may be yielded after the processes that were read on the first try.
    The retry is never immediate: a failure near the end of the pass waits
    PARTIAL_COPY_RETRY_WAIT first, a failure earlier in the pass has already
    waited long enough.

    A process is identified by a pid alone: unlike `psutil.Process`, no
    creation time is read, so pid reuse is not detected. A yielded pid is only
    valid at the instant it is yielded. Do not keep it to terminate or kill
    the process later, the system may have assigned the pid to another process
    by then, and `psutil.Process(pid)` built at that point would target that
    other process.

    Yields:
        "tuple[int, list[str]]": (pid, cmdline)
            cmdline is guaranteed to have at least one element, and the first
            element is not empty. Don't forget to normpath if you need to
            check cmdline. The pid is only valid at the instant of the scan
    """
    if psutil.WINDOWS:
        # The pids come from the platform module and every cmdline from the C
        # extension: no Process object is built, so is_running(), create_time()
        # and the process cache of psutil.process_iter() are all skipped.
        # psutil retries ERROR_PARTIAL_COPY inside cmdline() for up to a second,
        # this retries once for at most PARTIAL_COPY_RETRY_WAIT instead.
        partial_copy = []
        for pid in pids():
            # 0 and 4 are always represented in taskmgr and process-hacker
            if pid == 0 or pid == 4:
                continue
            try:
                cmd = get_cmdline(pid, raise_partial_copy=True)
            except PartialCopy:
                # ERROR_PARTIAL_COPY is transient: the process is being
                # created or terminated. Retry it after the first pass
                # instead of stalling the scan.
                partial_copy.append((pid, time.perf_counter()))
                continue
            if _is_acceptable_cmdline(cmd):
                yield pid, cmd
        # psutil retries ERROR_PARTIAL_COPY 33 times over roughly one second,
        # this retries once. A failure at the end of the pass has had almost no
        # wait yet, so retrying it at once would only read the same 299 again.
        for pid, failed_at in partial_copy:
            wait = PARTIAL_COPY_RETRY_WAIT - (time.perf_counter() - failed_at)
            if wait > 0:
                time.sleep(wait)
            cmd = get_cmdline(pid)
            if _is_acceptable_cmdline(cmd):
                yield pid, cmd
    else:
        for pid in pids():
            cmd = get_cmdline(pid)
            # Validate cmdline
            if not cmd or not cmd[0]:
                continue
            yield pid, cmd
