"""
Compile the sources of an installation with the target interpreter.

An installation compiles the .py files of a wheel with the interpreter of the
environment it installs into, not with the interpreter running the installer:
the .pyc files of a python version are invisible to another one. The whole
batch of an installation is compiled by one process of that interpreter
(entry.py): the job list is handed over as one json document on stdin, the
result is read from the json line of stdout, a process per file would pay the
start of an interpreter per file.

The result names the files themselves, it is never paired with the job list by
position, see parse_compile_output: a result that misses an entry can not make
the caller index a shorter list.
"""
import json
import sys

from alasio.backport import removeprefix
from alasio.deploy.simple_pip.compile import entry
from alasio.ext.concurrent.cmd import CmdlineError, run_cmd

# Timeout of the compile of a whole batch, one process compiles the sources of
# a large distribution
COMPILE_TIMEOUT = 600


def parse_compile_output(output, python_executable):
    """
    Read the result of the compile program from its output.

    The command line environment of the target may print output of its own,
    only the line tagged with the tag of the compile program is read
    (entry.TAG).

    Args:
        output (str): Stdout of the compile program
        python_executable (str): Python executable that ran it, for error
            messages

    Returns:
        dict: "compiled" (list[str]) pyc paths of the files written,
            "failures" (list[list]) pairs of the dfile and the reason of the
            failure

    Raises:
        ValueError: If the output holds no line of the compile program, or the
            line is not the json object the program prints
    """
    # xxxcompile {"compiled": ["demo/__pycache__/core.cpython-311.pyc"], "failures": []}
    tag = entry.TAG
    for row in (output or '').splitlines():
        if not row.startswith(tag):
            continue
        row = removeprefix(row, tag).strip()
        try:
            result = json.loads(row)
        except json.JSONDecodeError:
            raise ValueError(f'Invalid compile output: "{row}"')
        if not isinstance(result, dict):
            raise ValueError(f'Invalid compile output: "{row}"')
        compiled = result.get('compiled')
        failures = result.get('failures')
        if not isinstance(compiled, list) or not isinstance(failures, list):
            raise ValueError(f'Invalid compile output: "{row}"')
        if not all(isinstance(path, str) and path for path in compiled):
            raise ValueError(f'Invalid compile output: "{row}"')
        if not all(
            isinstance(item, list) and len(item) == 2
            and isinstance(item[0], str) and isinstance(item[1], str)
            for item in failures
        ):
            raise ValueError(f'Invalid compile output: "{row}"')
        return result

    raise ValueError(f'No compile output of {python_executable}')


def run_compile_batch(python_executable, jobs):
    """
    Compile the sources of an installation with the target interpreter.

    The target interpreter is started once for the whole batch (entry.py), see
    the module docstring, and the result is read by parse_compile_output.

    Args:
        python_executable (str): Python executable of the environment the
            installation is made for, see SimplePip.from_python()
        jobs (list[list[str]]): [source, cfile, dfile, pyc] of every file to
            compile, the paths are resolved by the caller, pyc is the path
            of the .pyc file relative to site-packages

    Returns:
        dict: "compiled" (list[str]) pyc paths of the files written,
            "failures" (list[list]) pairs of the dfile and the reason of
            the failure

    Raises:
        ValueError: If the interpreter can not be run, or its output can not
            be read
    """
    payload = json.dumps({'optimize': sys.flags.optimize, 'files': jobs})
    try:
        output = run_cmd(
            [python_executable, '-I', entry.__file__],
            input=payload, timeout=COMPILE_TIMEOUT).stdout
    except CmdlineError as e:
        raise ValueError(f'Failed to compile with {python_executable}: {e}')
    return parse_compile_output(output, python_executable)
