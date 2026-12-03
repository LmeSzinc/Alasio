"""
Compile a batch of source files with the interpreter running this script.

The installer starts this script with the python of the environment it
installs into (SimplePip.from_python), so the magic number and the cache tag
of the .pyc files are the ones of the interpreter that reads them afterwards.
A .pyc file compiled by the interpreter of the installer is invisible to an
environment of another python version, python recompiles the source at the
first import then. The installer side of the call is runner.py.

The script is a file on purpose: the installer runs it as it is, no code is
passed on the command line. The whole batch of an installation is compiled by
one process, the job list is read as one JSON document from stdin, the result
is written as one tagged JSON line to stdout:

    python -I entry.py < jobs.json
    xxxcompile {"compiled": ["demo/__pycache__/core.cpython-311.pyc"],
                "failures": [["demo/bad.py", "PyCompileError: ..."]]}

Every job carries the paths of its file ([source, cfile, dfile, pyc]), the
cfile is resolved by the installer (see pyc_path): the script does not derive
the name of a .pyc file from the source, the importlib helper follows
sys.pycache_prefix, which can point outside of the installation. The result
names the files themselves, a caller never pairs the entries of the result
with the entries of the job list by position, so a result can not index a
shorter list. Only the standard library is imported: the script runs in a
target environment that holds no alasio.

A file that does not compile is a failure of that file only, the batch
continues. A failure of the process itself, e.g. a payload that can not be
read, ends it with a non-zero exit code.
"""
import json
import sys

# Tag of the result line, the command line environment of the target may
# print output of its own, only the tagged line is read by the installer.
# The only definition of the tag, the installer reads it from here.
TAG = 'xxxcompile'


def compile_files(payload):
    """
    Compile the files of a payload.

    Args:
        payload (dict): "files" (list[list[str]]) [source, cfile, dfile, pyc]
            of every file to compile, "optimize" (int) optimization level of
            the bytecode. The pyc is the path of the .pyc file relative to
            site-packages, the caller records it as it is returned.

    Returns:
        dict: "compiled" (list[str]) pyc paths of the files written,
            "failures" (list[list]) pairs of the dfile and the reason of the
            failure

    Raises:
        ValueError: If a job does not hold the four paths of a file
    """
    import py_compile

    optimize = payload.get('optimize', 0)
    compiled = []
    failures = []
    for job in payload['files']:
        if not isinstance(job, list) or len(job) != 4:
            raise ValueError(f'Invalid job, expected [source, cfile, dfile, pyc]: {job!r}')
        source, cfile, dfile, pyc = job
        try:
            py_compile.compile(
                source, cfile=cfile, dfile=dfile, doraise=True, quiet=2,
                optimize=optimize)
        except Exception as e:
            # One line per failure, the message of PyCompileError holds the
            # source line of the syntax error as well
            failures.append([dfile, ' '.join(f'{type(e).__name__}: {e}'.splitlines())])
        else:
            compiled.append(pyc)
    return {'compiled': compiled, 'failures': failures}


def main():
    """
    Compile the batch read from stdin, write the result to stdout.

    Returns:
        int: Exit code, 0 when the batch was read and compiled
    """
    payload = json.loads(sys.stdin.buffer.read().decode('utf-8'))
    result = compile_files(payload)
    # The json is ascii only, the print is safe whatever the encoding of the
    # console of the target environment
    sys.stdout.write(f'{TAG} {json.dumps(result)}\n')
    sys.stdout.flush()
    return 0


if __name__ == '__main__':
    sys.exit(main())
