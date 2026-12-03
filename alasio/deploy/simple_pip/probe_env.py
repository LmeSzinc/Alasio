"""
Report the environment of the interpreter running this call.

One implementation for both entry points of the installer: probe_python()
starts this file in the target interpreter, probe_current() calls read_env()
in the interpreter of the installer itself, so the two answers can not drift
apart. Only the standard library is imported: the file runs in a target
environment that holds no alasio.

    python -I probe_env.py
    xxxsitepackage {"site_packages": "...", "cache_tag": "cpython-38",
                    "platform": "win-amd64", "pointer_size": 8,
                    "version_info": [3, 8]}

The site-packages directory reported is the one the interpreter imports
packages from: of the directories site.getsitepackages() returns, the one
named site-packages or dist-packages (Debian based distributions name it
dist-packages). The prefix of the environment and the install scheme are not
reported: the installer derives them from the layout of that directory
(Scheme.from_layout). The platform and the pointer size pick the launcher of
the entry point scripts of Windows (see scripts.launcher_name), the version
names the versioned wrappers pip adds to its own wheel.
"""
import json
import struct
import sys
import sysconfig

# Tag of the result line, the caller of the probe reads only the tagged line:
# the command line environment of the target may print output of its own.
# The only definition of the tag, the installer reads it from here.
TAG = 'xxxsitepackage'


def read_env():
    """
    Read the environment of the interpreter running this call.

    Returns:
        dict: "site_packages" (str) and "cache_tag" (str | None), the
            directory the interpreter imports packages from and the tag of
            its .pyc files; "platform" (str) and "pointer_size" (int) of
            the interpreter, the launcher of the entry point scripts of
            Windows is picked by them; "version_info" (list[int]) of the
            interpreter, the versioned wrappers pip adds to its own wheel
            are named after it
    """
    import site

    # Debian based distributions name the directory dist-packages
    names = ('site-packages', 'dist-packages')
    site_packages = next(
        (path for path in site.getsitepackages() if path.endswith(names)),
        '',
    )
    return dict(
        site_packages=site_packages,
        cache_tag=getattr(sys.implementation, 'cache_tag', None),
        platform=sysconfig.get_platform(),
        pointer_size=struct.calcsize('P'),
        version_info=list(sys.version_info[:2]),
    )


def main():
    """
    Print the environment of the interpreter, as one tagged json line.

    Returns:
        int: Exit code, 0 when the environment was read
    """
    # The json is ascii only, the print is safe whatever the encoding of the
    # console of the target environment
    sys.stdout.write(f'{TAG} {json.dumps(read_env())}\n')
    sys.stdout.flush()
    return 0


if __name__ == '__main__':
    sys.exit(main())
