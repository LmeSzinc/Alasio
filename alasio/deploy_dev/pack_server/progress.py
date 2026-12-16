"""
One line of a progress report: the action, the entry of the run, the size and
the key.

A run of a generation or of a publication does the same thing to many files: it
keeps one, builds one, writes one, sends one. Each of them is a line of the
report, so a long run reads as progress instead of a silence that ends in a
summary, and the plan of a step reads as the list of the files it would touch.

The line is one format for both servers and both halves of a run. The reference
is the publication, `PUT     3/12      1.18MB wheel/x.whl`; a generation that keeps
an artifact writes the same line with `SAME`, and the plan of a step writes the
same line with `BUILD`, `WRITE` or `DEL`.

Usage:
    from alasio.deploy_dev.pack_server.progress import key_of, step

    step('SAME', key_of(workspace, file), 1234, number=3, total=12)
"""

from alasio.base.pretty import pretty_size
from alasio.ext.path.calc import subpath_to, to_posix
from alasio.logger import logger

# the width of the action column: shorter verbs are padded to keep the
# columns aligned, a longer verb is left as it is
ACTION_COLUMN = 4

# the width of the index/total column: '1234/1234' is the widest
NUMBER_COLUMN = 4
INDEX_COLUMN = NUMBER_COLUMN * 2 + 1

# the width of the size column of a progress line: '1000.00KB' is the widest
# a pack reaches, and a shorter size is padded to keep the keys aligned
SIZE_COLUMN = 9


def key_of(workspace, file):
    """
    The key a report names a file by: its path below the workspace.

    A report is read next to the tree it is about, so the key is relative to
    the workspace and never an absolute path of the machine that wrote it.

    Args:
        workspace (str | PathStr): Folder of the channel
        file (str | PathStr): Absolute path below the workspace

    Returns:
        str: '/'-separated path relative to the workspace
    """
    return subpath_to(to_posix(str(file)), to_posix(str(workspace)))


def step(action, relative, size=None, note='', number=None, total=None):
    """
    Log one entry of a run as a line of a progress report.

    The line is written before the work it names starts, or after a decision
    that needs no work at all: a transfer of hundreds of megabytes shows up
    while it is in flight instead of after it, and a run that fails still shows
    what it was doing. The numbering is against the count the run announced, so
    the last entry of a run reads `n/n`.

    The size is a column of its own, wide enough for the largest unit a pack
    reaches, so the keys of a report read as a column instead of starting after
    a size of a different length.

    Args:
        action (str): 'SAME', 'PUT', 'WOULD PUT', 'VARI', 'LIST', 'GET', 'BUILD',
            'WRITE', 'DEL', 'WOULD DEL', 'RMDIR' or 'WOULD RMDIR'
        relative (str): Key of the entry, relative to the workspace
        size (int): Size of the file in bytes, None for an entry whose size is
            not known before it is written, e.g. a pack that is about to be
            built, or a folder. Defaults to None
        note (str): What the line says after the key, e.g. 'manifest'.
            Defaults to ''
        number (int): The entry this line belongs to, None for a line outside
            the count, e.g. a HEAD of the barrier before the total is known.
            Defaults to None
        total (int): Number of the entries the run announced, read when number
            is given. None when the caller knows the position of a request but
            not the total count of the sequence: the line then prints the
            number alone. Defaults to None
    """
    action_column = f'{action:<{ACTION_COLUMN}}'
    if number is None:
        index_column = ' ' * INDEX_COLUMN
    elif total is None:
        index_column = f'{number:>{NUMBER_COLUMN}}'.ljust(INDEX_COLUMN)
    else:
        index_column = f'{number:>{NUMBER_COLUMN}}/{total:<{NUMBER_COLUMN}}'
    # a line without a size keeps the column, or its key would start left of
    # the keys above and below it
    column = pretty_size(size).rjust(SIZE_COLUMN) if size is not None else ' ' * SIZE_COLUMN
    suffix = f'  {note}' if note else ''
    logger.info(f'  {action_column} {index_column} {column} {relative}{suffix}')
