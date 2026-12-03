"""
Probe a python interpreter for the environment of its packages.

An installer that places the files of a wheel needs the site-packages
directory of the target environment and the cache tag of its bytecode. Both
are read by probe_env.py, the one implementation of the read: from_python()
starts the file in another interpreter, from_current() calls it in this one.
The root of the environment and its install scheme are derived from the
layout of the site-packages directory (see prefix_of and
Scheme.from_layout): the layout differences of the target environments live
there.

Two entry points, by the interpreter the site-packages belong to:

    PythonProbe.from_current()        the interpreter running this process,
                                      the answer is read in process
    PythonProbe.from_python(exe)      another interpreter, started once with
                                      probe_env.py as the probe program

Usage:
    probe = PythonProbe.from_current()
    print(probe.python_executable)  # xxx/envs/alasio/python.exe
    print(probe.site_packages)      # xxx/envs/alasio/Lib/site-packages
    print(probe.prefix)             # xxx/envs/alasio
    print(probe.scheme.scripts)     # xxx/envs/alasio/Scripts
"""
import json
import os
import sys

from alasio.backport import removeprefix
from alasio.deploy.simple_pip import probe_env
from alasio.ext.concurrent.cmd import CmdlineError, run_cmd
from alasio.ext.path import PathStr

# Conventions of the install scheme of Windows (Lib/site-packages, Scripts,
# Include). A module constant on purpose: os.name drives the flavour pathlib
# instantiates on every Path() call, patching it breaks pathlib while the
# patch is active, tests patch this constant to cover both layouts
WINDOWS = os.name == 'nt'


def parse_probe_output(output, python_executable):
    """
    Read the answer of a probe from its output.

    Args:
        output (str): Stdout of the probe program
        python_executable (str): Python executable that ran it, for error
            messages

    Returns:
        dict: "site_packages" (str) and "cache_tag" (str | None), the
            directory the interpreter imports packages from and the tag of
            its .pyc files; "platform" (str), "pointer_size" (int) and
            "version_info" (list[int]) of the interpreter, the launcher of
            the entry point scripts of Windows and the versioned wrappers
            pip adds to its own wheel are derived from them

    Raises:
        ValueError: If the output holds no line of the probe, or the line is
            not the json object the probe prints
    """
    # xxxsitepackage {"site_packages": "xxx\\envs\\alas2026\\Lib\\site-packages", "cache_tag": "cpython-38"}
    # The command line environment of the target may print output of its own,
    # only the line tagged with the tag of the probe script is read
    tag = probe_env.TAG
    for row in (output or '').splitlines():
        if not row.startswith(tag):
            continue
        row = removeprefix(row, tag).strip()
        try:
            info = json.loads(row)
        except json.JSONDecodeError:
            raise ValueError(f'Invalid probe return: "{row}"')
        if not isinstance(info, dict):
            raise ValueError(f'Invalid probe return: "{row}"')
        return info

    raise ValueError(f'Failed to probe {python_executable}')


def probe_python(python_executable):
    """
    Ask a python interpreter for the environment of its packages, in one call.

    The interpreter is started with probe_env.py, the json line it prints is
    read by parse_probe_output. The script only imports the standard library,
    the target environment holds no alasio.

    Args:
        python_executable (str): Path of the python executable to probe

    Returns:
        dict: "site_packages" (str) and "cache_tag" (str | None), the
            directory the interpreter imports packages from and the tag of
            its .pyc files; "platform" (str), "pointer_size" (int) and
            "version_info" (list[int]) of the interpreter

    Raises:
        ValueError: If the interpreter can not be run, or its output can not
            be read
    """
    try:
        result = run_cmd([python_executable, '-I', probe_env.__file__]).stdout
    except CmdlineError as e:
        raise ValueError(f'Failed to probe {python_executable}: {e}')
    return parse_probe_output(result, python_executable)


def probe_current():
    """
    Read the environment of the interpreter running this process.

    The same implementation probe_python() starts in another interpreter is
    called in place (probe_env.read_env), no process is started:
    probe_current() answers what probe_python(sys.executable) answers.

    Returns:
        dict: "site_packages" (str) and "cache_tag" (str | None), the
            directory this interpreter imports packages from and the tag of
            its .pyc files; "platform" (str), "pointer_size" (int) and
            "version_info" (list[int]) of this interpreter
    """
    return probe_env.read_env()


def prefix_of(site_packages):
    """
    Root of the python environment, derived from the site-packages layout.

    Windows:     <prefix>/Lib/site-packages
    Linux/macOS: <prefix>/lib/python3.X/site-packages

    Only the default install scheme is supported, an environment of another
    layout has to be probed by its own interpreter.

    Args:
        site_packages (str): Path of the site-packages directory, posix style

    Returns:
        PathStr: Path of the environment root
    """
    site_packages = PathStr.new(site_packages)
    if WINDOWS:
        return site_packages.uppath(2)
    else:
        return site_packages.uppath(3)


class Scheme:
    """
    Install scheme of a python environment, the target of the categories of
    the .data directory of a wheel (PEP 427).

    The install scheme of the default environment layout, built from the
    site-packages directory by from_layout(): a virtual environment keeps
    its python executable in Scripts/ on Windows and in bin/ on Linux, the
    layout of the environment follows the platform convention.

    Attributes:
        purelib (PathStr): Directory of the pure python packages
        platlib (PathStr): Directory of the platform specific packages
        scripts (PathStr): Directory of the scripts
        data (PathStr): Root of the environment
        include (PathStr): Directory of the headers, the headers of a
            distribution go to a directory named after it below it, pip does
            the same
    """

    def __init__(self, purelib, platlib, scripts, data, include):
        """
        Args:
            purelib (str | PathStr): Directory of the pure python packages
            platlib (str | PathStr): Directory of the platform specific packages
            scripts (str | PathStr): Directory of the scripts
            data (str | PathStr): Root of the environment
            include (str | PathStr): Directory of the headers
        """
        self.purelib = PathStr.new(purelib)
        self.platlib = PathStr.new(platlib)
        self.scripts = PathStr.new(scripts)
        self.data = PathStr.new(data)
        self.include = PathStr.new(include)

    def __repr__(self):
        return (
            f'<Scheme purelib={self.purelib} platlib={self.platlib} scripts={self.scripts} '
            f'data={self.data} include={self.include}>'
        )

    def dir_of(self, category, package_name):
        """
        Directory of a category of the .data directory of a wheel.

        Args:
            category (str): Category of the .data directory, PEP 427
            package_name (str): Name of the distribution, the headers of a
                distribution go to their own directory

        Returns:
            PathStr: Directory to install the files of the category to
        """
        if category == 'purelib':
            return self.purelib
        elif category == 'platlib':
            return self.platlib
        elif category == 'scripts':
            return self.scripts
        elif category == 'headers':
            return self.include / package_name
        else:
            # data
            return self.data

    @classmethod
    def from_layout(cls, site_packages, prefix=None):
        """
        Build the install scheme from the layout of site-packages.

        The layouts pip installs for, the differences between the target
        environments live here:

        Windows:     <prefix>/Lib/site-packages, <prefix>/Scripts,
                     <prefix>/Include
        Linux/macOS: <prefix>/lib/python3.X/site-packages, <prefix>/bin,
                     <prefix>/include/python3.X
        lib64:       <prefix>/lib64/python3.X/site-packages holds the platform
                     specific packages, the pure ones live in the lib
                     companion directory
        Debian:      <prefix>/lib/python3.X/dist-packages, installed like
                     site-packages
        venv:        <prefix>/include/site/python3.X, the headers of a
                     virtual environment do not live in the base environment

        Args:
            site_packages (str | PathStr): Path of the site-packages directory
            prefix (str | PathStr): Root of the environment. Defaults to
                None, derived from the layout of site-packages (see prefix_of)

        Returns:
            Scheme:
        """
        site_packages = PathStr.new(site_packages)
        prefix = prefix_of(site_packages) if prefix is None else PathStr.new(prefix)
        if WINDOWS:
            return cls(
                purelib=site_packages,
                platlib=site_packages,
                scripts=prefix / 'Scripts',
                data=prefix,
                include=prefix / 'Include',
            )

        # <prefix>/lib/python3.X/site-packages -> python3.X
        version = site_packages.uppath(1).name
        if not version.startswith('python'):
            version = ''
        scripts = prefix / 'bin'
        include = prefix / 'include' / version if version else prefix / 'include'
        # A virtual environment keeps its headers below include/site
        if version and (prefix / 'include' / 'site').isdir():
            include = prefix / 'include' / 'site' / version

        purelib, platlib = cls._posix_libs(site_packages)
        return cls(
            purelib=purelib,
            platlib=platlib,
            scripts=scripts,
            data=prefix,
            include=include,
        )

    @staticmethod
    def _posix_libs(site_packages):
        """
        Pure and platform package directories of a POSIX layout.

        <prefix>/lib64/python3.X/site-packages is the platform directory of a
        lib64 split, the pure packages live in the lib companion directory. A
        lib layout that has a lib64 companion holds the platform packages
        there, pip does the same (its locations/_sysconfig.py).

        Args:
            site_packages (PathStr): Path of the site-packages directory

        Returns:
            tuple[PathStr, PathStr]: purelib, platlib
        """
        # <prefix>/lib/python3.X and <prefix>/lib64/python3.X
        branch = site_packages.uppath(1)
        parent = branch.uppath(1)
        if parent.name == 'lib64':
            purelib = parent.uppath(1) / 'lib' / branch.name / site_packages.name
            return purelib, site_packages
        if parent.name == 'lib':
            platlib = parent.uppath(1) / 'lib64' / branch.name / site_packages.name
            if platlib.isdir():
                return site_packages, platlib
        return site_packages, site_packages


class PythonProbe:
    """
    The environment of a python interpreter.

    The site-packages directory the interpreter imports packages from and the
    cache tag of its bytecode are read from the probe of the interpreter
    (probe_env.py); the prefix and the install scheme are derived from the
    layout of that directory:

        probe = PythonProbe.from_current()
        probe.site_packages   # where the packages of the environment live
        probe.prefix          # the root the environment is bound by
        probe.scheme          # where the categories of .data go
        probe.cache_tag       # the tag of the .pyc files of the environment

    The environment is read by from_python() or from_current(), the
    constructor takes the site-packages directory of such a probe.

    Attributes:
        python_executable (str): Python executable of the environment, the
            interpreter the site-packages directory was probed from
        site_packages (PathStr): Directory the packages of the environment
            are installed to, posix style
        prefix (PathStr): Root of the environment, posix style, derived from
            the layout of site_packages (see prefix_of)
        scheme (Scheme): Install scheme of the environment, derived from the
            layout of site_packages (see Scheme.from_layout)
        cache_tag (str | None): Cache tag of the .pyc files of the
            environment, e.g. "cpython-311", the interpreter compiles the
            bytecode of its own installation with it (compile/entry.py)
        platform (str | None): sysconfig.get_platform() of the interpreter,
            e.g. "win-amd64", the launcher of a Windows script is picked by
            it (entry_scripts.EntryScripts.launcher_name)
        pointer_size (int | None): struct.calcsize("P") of the interpreter,
            8 for a 64 bit one, the launcher of a Windows script is picked
            by it
        version_info (tuple[int, int] | None): Version of the interpreter,
            the versioned wrappers pip adds to its own wheel are named after
            it (entry_scripts.EntryScripts.plan)
    """

    def __init__(self, python_executable, site_packages, cache_tag=None,
                 platform=None, pointer_size=None, version_info=None):
        """
        Use from_python() or from_current() instead of calling the
        constructor: an environment is read from its interpreter.

        Args:
            python_executable (str): Python executable of the environment,
                the interpreter the site-packages directory belongs to
            site_packages (str | PathStr): Path of the site-packages directory,
                a native path is accepted, it is normalized to the posix style
            cache_tag (str): Cache tag of the .pyc files of the environment.
                Defaults to None, the interpreter did not report one
            platform (str): Platform of the interpreter. Defaults to None, the
                interpreter did not report one
            pointer_size (int): Pointer size of the interpreter. Defaults to
                None, the interpreter did not report one
            version_info (tuple[int, int]): Version of the interpreter.
                Defaults to None, the interpreter did not report one

        Raises:
            ValueError: If python_executable or site_packages is empty
        """
        if not python_executable:
            raise ValueError('python_executable is required')
        if not site_packages:
            raise ValueError(f'Failed to get sitepackage from {python_executable}')
        self.python_executable = python_executable
        self.site_packages = PathStr.new(site_packages)
        self.prefix = prefix_of(self.site_packages)
        self.scheme = Scheme.from_layout(self.site_packages, prefix=self.prefix)
        self.cache_tag = cache_tag
        self.platform = platform
        self.pointer_size = pointer_size
        self.version_info = (int(version_info[0]), int(version_info[1])) if version_info else None

    @classmethod
    def from_python(cls, python_executable):
        """
        Probe a python executable for the environment of its packages.

        The interpreter is run once (probe_python), the answer names the
        site-packages directory it imports from and the cache tag of its
        bytecode. An interpreter that reports no site-packages directory is
        refused.

        Args:
            python_executable (str): Path of the python executable of the
                environment to probe

        Returns:
            PythonProbe:

        Raises:
            ValueError: If the interpreter can not be probed, or its output
                holds no site-packages directory
        """
        info = probe_python(python_executable)
        return cls(
            python_executable, info.get('site_packages'),
            cache_tag=info.get('cache_tag'),
            platform=info.get('platform'),
            pointer_size=info.get('pointer_size'),
            version_info=info.get('version_info'),
        )

    @classmethod
    def from_current(cls):
        """
        Probe the interpreter running this process for the environment of its
        packages.

        The probe is read in process, the interpreter is not started as a
        subprocess (see probe_current).

        Returns:
            PythonProbe:

        Raises:
            ValueError: If the interpreter reports no site-packages directory
        """
        info = probe_current()
        return cls(
            sys.executable, info.get('site_packages'),
            cache_tag=info.get('cache_tag'),
            platform=info.get('platform'),
            pointer_size=info.get('pointer_size'),
            version_info=info.get('version_info'),
        )
