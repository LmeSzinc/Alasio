"""
Install a wheel file into a python environment, the way pip installs one.

The files of a wheel are placed by PEP 427: the members below the root of
the wheel (the modules and the .dist-info directory) go to the site-packages
directory of the environment, the members of the .data directory go to the
locations of its install scheme (Scripts, Include, the root of the
environment). A script of .data/scripts names the interpreter that runs it:
its "#!python" first line is replaced by the interpreter of the environment,
the placeholder PEP 427 gives it (see fix_script). The installation is then
written the way pip writes it: the .py files are compiled to .pyc, an
INSTALLER file and a RECORD listing every installed file are written.
The distribution is a PEP 376 installation, pip
can uninstall it ("pip uninstall", "pip show -f"), importlib.metadata and
"pip list" read it, and an uninstallation removes exactly the files of the
RECORD.

The scope is one local wheel file at a time, on purpose: no requirement is
resolved, no index is queried, no dependency of the distribution is checked,
and the wheel is not checked against the environment it is installed to (the
platform tags of its filename, its WHEEL metadata). The caller decides what
is installed where, the installer reproduces the result of the installation
only, see the known limitations of SimplePip.

The .py files are compiled by the interpreter of the target environment, not
by the interpreter running the installer: the .pyc files of one python
version are invisible to another one. An installation needs the target
interpreter, SimplePip.from_python() probes it, see install().

Usage:
    python -m alasio.deploy.simple_pip.pip_install demo-1.0-py3-none-any.whl
    python -m alasio.deploy.simple_pip.pip_install --python D:/toolkit/python.exe demo-1.0-py3-none-any.whl

    from alasio.deploy.simple_pip.pip_install import SimplePip
    pip = SimplePip.from_python(python_executable)
    pip.install(wheel)
"""
import argparse
import json
import os
import stat
import sys
import zipfile

from alasio.backport import removeprefix, removesuffix
from alasio.deploy.simple_pip import compile_batch
from alasio.deploy.simple_pip.pyc import PYC_SUFFIX, PYCACHE, pyc_path
from alasio.deploy.simple_pip.python_probe import PythonProbe, Scheme, prefix_of
from alasio.deploy.simple_pip.whl_record import RecordEntry, RecordManager
from alasio.ext.cache import cached_property
from alasio.ext.concurrent.cmd import CmdlineError, run_cmd
from alasio.ext.concurrent.threadpool import THREAD_POOL
from alasio.ext.path import PathStr
from alasio.ext.path.calc import is_abspath, subpath_to, to_posix
from alasio.logger import logger

# Categories of the .data directory of a wheel, PEP 427 maps the files of a
# wheel to the keys of the install scheme of the environment. Same keys as pip.
DATA_CATEGORIES = ('purelib', 'platlib', 'scripts', 'data', 'headers')

# Bytecode of a source file: next to it (the layout of python 2) or below
# __pycache__ (PEP 3147)
PYC_SUFFIXES = (PYC_SUFFIX, '.pyo')


def run_compile_batch(python_executable, jobs):
    """
    Compile the sources of an installation with the target interpreter.

    The whole list of files is compiled by one process of the target
    interpreter (compile_batch.py): the .pyc files of a python version are
    invisible to another one, and a process per file would pay the start of
    an interpreter per file. The job list is handed over as one json
    document on stdin, the result is read from the json line of stdout.
    The result names the files themselves, it is never paired with the job
    list by position: a result that misses an entry can not make the caller
    index a shorter list.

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
    # The whole batch of a large distribution is compiled by one process
    timeout = 600
    try:
        output = run_cmd(
            [python_executable, '-I', compile_batch.__file__],
            input=payload, timeout=timeout).stdout
    except CmdlineError as e:
        raise ValueError(f'Failed to compile with {python_executable}: {e}')

    # The command line environment of the target may print output of its own,
    # only the line tagged with the tag of the compile script is read
    tag = compile_batch.TAG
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


def is_inside(root, path):
    """
    Check that a path is inside a directory.

    The paths are normalized and compared at a separator boundary, so
    "/env/x2" is not inside "/env/x". The root "/" of POSIX holds every
    absolute path.

    Args:
        root (str): Directory the path has to be in
        path (str): Path to check

    Returns:
        bool: True if path is root or a path below it
    """
    root = to_posix(os.path.normpath(root))
    path = to_posix(os.path.normpath(path))
    return subpath_to(path, root) is not None


def assert_inside(root, path):
    """
    Check that a path is inside a directory.

    The members of a wheel are not trusted, a member named "../../evil.py"
    would be installed outside of the install scheme. pip rejects such wheels
    the same way (assert_no_path_traversal in pip's wheel.py).

    Args:
        root (str): Directory the files of the wheel may be installed to
        path (str): Target path of a wheel member

    Raises:
        ValueError: If path is not inside root
    """
    if not is_inside(root, path):
        path = to_posix(os.path.normpath(path))
        raise ValueError(f'File of the wheel is outside of the install directory: {path}')


def join_target(root, subpath):
    """
    Build the target path of a wheel member.

    Args:
        root (str): Directory to install the member to
        subpath (str): Path of the member, relative to the directory

    Returns:
        PathStr: Absolute posix path of the target

    Raises:
        ValueError: If the member is absolute, or escapes the directory
    """
    # os.path.join() replaces the root on an absolute member, the check
    # below rejects it, os.path.normpath() collapses ".." of the member
    target = PathStr.new(os.path.normpath(os.path.join(root, subpath)))
    assert_inside(root, target)
    return target


def zip_item_is_executable(member):
    """
    Check if a member of a wheel is an executable file.

    Args:
        member (zipfile.ZipInfo): Member of the wheel

    Returns:
        bool: True if the file has to keep the executable permission,
            pip does the same (zip_item_is_executable in pip's wheel.py)
    """
    mode = member.external_attr >> 16
    return bool(mode and stat.S_ISREG(mode) and mode & 0o111)


def fix_script(data, python_executable):
    """
    Replace the "#!python" first line of a script with the target interpreter.

    A script of .data/scripts carries the placeholder "#!python", PEP 427: the
    installer replaces it with the path of the interpreter that runs the
    script. The whole first line is replaced and the rest of the file is kept
    as it is, the same way pip does (fix_script in pip's install/wheel.py):
    "#!python -u" loses its arguments, and the line is terminated the way the
    platform terminates a line, whatever the wheel was built with.

    Args:
        data (bytes): Content of the script
        python_executable (str): Python executable of the target environment,
            the interpreter written after "#!"

    Returns:
        bytes: Content of the script, unchanged when its first line does not
            start with "#!python"
    """
    firstline, _, rest = data.partition(b'\n')
    if not firstline.startswith(b'#!python'):
        return data
    exename = python_executable.encode(sys.getfilesystemencoding())
    return b'#!' + exename + os.linesep.encode('ascii') + rest


class DistInfo:
    """
    The .dist-info directory of an installed distribution, PEP 376.

    Files are deleted the way pip deletes them: the files recorded in the
    RECORD are removed, together with the bytecode python may have written
    for them (see uninstall_paths), and a directory is removed only when it
    becomes empty, so the files of an other distribution sharing a directory
    are never removed. The removal is best effort, a file that can not be
    removed is left.

    Attributes:
        dist_info (PathStr): Path of the .dist-info directory
        site_packages (PathStr): Path of the site-packages directory
        prefix (PathStr): Path of the environment root
    """

    def __init__(self, dist_info, prefix=None):
        """
        Args:
            dist_info (str | PathStr): Path of the .dist-info directory
            prefix (str | PathStr): Root of the python environment, the base
                of the install scheme. Defaults to None, derived from the
                layout of site-packages (see prefix_of)
        """
        self.dist_info = PathStr.new(dist_info)
        self.site_packages = self.dist_info.uppath()
        if prefix is None:
            self.prefix = prefix_of(self.site_packages)
        else:
            self.prefix = PathStr.new(prefix)

    @cached_property
    def top_level_list(self):
        """
        Top level names of the distribution, read from top_level.txt.

        Informational, the file is not written by all build backends, use
        the RECORD to know the files of the distribution.

        Returns:
            list[str]: Import names, top level only, posix style
        """
        file = self.dist_info / 'top_level.txt'
        try:
            content = file.atomic_read_text()
        except FileNotFoundError:
            return []

        out = []
        for row in content.splitlines():
            # adodbapi
            # win32\lib\afxres
            if not row:
                continue
            row = to_posix(row)
            out.append(row)
        return out

    @cached_property
    def record_list(self) -> "dict[str, RecordEntry]":
        """
        Returns:
            dict[str, RecordEntry]: key is the path of the RECORD entry,
                relative to site-packages
        """
        file = self.dist_info / 'RECORD'
        try:
            content = file.atomic_read_bytes()
        except FileNotFoundError:
            return {}

        record = RecordManager()
        record.load_bytes(content)
        return record.entries

    def resolve_path(self, path):
        """
        Resolve a path of a RECORD entry against site-packages.

        The paths of a RECORD are relative to site-packages, PEP 376, files
        installed outside of it, e.g. scripts, are recorded with "../..".

        Args:
            path (str): Path of a RECORD entry

        Returns:
            PathStr: Absolute posix path
        """
        return PathStr.new(os.path.abspath(os.path.join(self.site_packages, to_posix(path))))

    @cached_property
    def record_paths(self) -> "dict[str, PathStr]":
        """
        The recorded paths resolved against site-packages.

        The paths are not checked against the disk: a RECORD lists files,
        PEP 376, and removing a file that is already gone is cheaper than
        the stat() of every entry.

        Returns:
            dict[str, PathStr]: key is the path of the RECORD entry,
                value is the absolute path of the file
        """
        return {path: self.resolve_path(path) for path in self.record_list}

    @cached_property
    def uninstall_paths(self) -> "list[PathStr]":
        """
        The files an uninstallation removes: the recorded files and the
        bytecode python wrote for their sources.

        The RECORD lists the files of the installation (PEP 376), the .pyc
        of a source is not always among them: a source left uncompiled by
        the installation is compiled by the interpreter reading it, and a
        RECORD written by an other tool may not list bytecode at all.
        Removing the sources leaves the bytecode stale, it is removed too:

            demo/core.py -> demo/core.pyc, demo/core.pyo (next to the source)
            demo/core.py -> demo/__pycache__/core.<anything>.pyc (PEP 3147)

        The __pycache__ files are matched by the name of the source, not by
        the cache tag of an interpreter: the whole distribution goes away,
        the bytecode of every interpreter it was imported by is stale. A
        file of an other source sharing the folder is not matched and is
        kept, e.g. "other.cpython-311.pyc" stays for a "demo/other.py".

        A file next to the source is listed only when it exists: the
        directories to remove are derived from this list too (see
        folder_to_delete), a directory holding no file to remove would be
        probed for nothing. Each folder is listed once, through the folder
        itself (see PathStr.iter_files): the sources of a distribution share
        their folders, and a folder of a large package holds many of them,
        so the listing answers the bytecode next to every source and the
        bytecode cached below its __pycache__ without a stat() per
        candidate.

        Returns:
            list[PathStr]: Absolute paths of the files to remove, the
                recorded files first
        """
        out = list(self.record_paths.values())
        known = set(out)
        sources = [path for path in out if path.suffix == '.py']

        # One listing per folder: the files of a folder of sources answer
        # the bytecode next to each of them, the files of its __pycache__
        # answer the bytecode cached below. A symlink is followed like
        # os.path.exists() does, the removal unlinks the link itself and
        # keeps its target. The listings are sorted, the removal order and
        # the RECORD derived from it do not depend on the order of the disk.
        folders = {path.uppath() for path in sources}
        siblings = {
            folder: sorted(folder.iter_files(follow_symlinks=True))
            for folder in folders
        }
        caches = {
            folder: sorted((folder / PYCACHE).iter_files(follow_symlinks=True))
            for folder in folders
        }

        for path in sources:
            stem = path.stem
            # A file named ".py" of the wheel has no module name, it has no bytecode
            if not stem:
                continue
            folder = path.uppath()
            # Bytecode next to the source, the layout before PEP 3147
            candidates = [
                sibling
                for sibling in siblings[folder]
                if sibling.stem == stem and sibling.suffix in PYC_SUFFIXES
            ]
            # Bytecode cached below __pycache__, of any interpreter and of
            # any optimization level, the source it was compiled from goes
            # away
            candidates += [
                cached
                for cached in caches[folder]
                if cached.name.startswith(f'{stem}.') and cached.suffix in PYC_SUFFIXES
            ]
            for candidate in candidates:
                if candidate in known:
                    continue
                known.add(candidate)
                out.append(candidate)
        return out

    @cached_property
    def folder_to_delete(self) -> "list[PathStr]":
        """
        The directories of the distribution, the deepest first.

        Every directory holding a file to remove is listed (see
        uninstall_paths), the removal of the files empties the deepest
        directories first, os.rmdir() then removes them from the deepest to
        the shallowest. A directory that is not empty, e.g. one holding a
        file of an other distribution or a file created after the
        installation, is left as is, the removal is best effort.

        The directories outside of site-packages holding the files
        installed outside of it, e.g. Scripts, are listed too. site-packages
        itself and the root of the environment are never removed.

        Returns:
            list[PathStr]: Paths of the directories
        """
        site_packages = self.site_packages
        prefix = self.prefix
        out = set()
        for path in self.uninstall_paths:
            folder = path.uppath()
            # The prefix is a directory of the environment, the root "/" of a
            # POSIX environment included: subpath_to() checks the boundary at
            # a separator, a plain f'{prefix}/' would build "//" for the root
            # and then no directory would be inside of it
            while (
                folder != site_packages
                and folder != prefix
                and subpath_to(folder, prefix) is not None
            ):
                out.add(folder)
                folder = folder.uppath()
        # The longest path is the deepest directory, it has to be removed first
        return sorted(out, key=len, reverse=True)

    @property
    def name(self):
        """
        Name of the distribution of the .dist-info directory.

        "demo-1.0.dist-info" gives "demo", PEP 427 replaces the hyphens of
        a name with underscores in the directory name.

        Returns:
            str: Name of the distribution
        """
        return removesuffix(self.dist_info.name, '.dist-info').rpartition('-')[0]

    def uninstall(self):
        """
        Remove the files of the distribution.

        The files to remove are the recorded ones and the bytecode python
        wrote for their sources, see uninstall_paths. The removal is best
        effort: a file that can not be removed, e.g. a file held by a
        running process, is left, and a directory is only removed when it
        is empty, so the files of an other distribution sharing a directory
        are never removed.

        A recorded path outside of the environment is refused: the RECORD is
        not trusted, a damaged or modified one may hold "../../../x" and
        removing it would delete a file that does not belong to the
        distribution. pip bounds the removal the same way (the _permitted()
        check of UninstallPathSet).

        Returns:
            tuple[int, int] | None: Number of files and directories removed,
                None if the distribution has no RECORD of its files, pip
                refuses to uninstall such a distribution as well ("no RECORD
                file was found")
        """
        if not self.record_list:
            if (self.dist_info / 'RECORD').exists():
                logger.warning(f'Cannot uninstall {self.name}: the RECORD lists no file')
            else:
                logger.warning(f'Cannot uninstall {self.name}: no RECORD file, unknown files of the package')
            return None

        files = 0
        for path in self.uninstall_paths:
            if not is_inside(self.prefix, path):
                logger.warning(
                    f'Not removing {path} of {self.name}: '
                    f'outside of the environment {self.prefix}')
                continue
            try:
                if path.file_remove():
                    files += 1
            except OSError:
                # A file that can not be removed is left, the removal is best effort
                continue
        folders = 0
        for folder in self.folder_to_delete:
            if folder.folder_rmtree_empty():
                folders += 1
        return files, folders


class SimplePip:
    """
    A minimal pip, install and uninstall wheels in a python environment.

    The installation follows PEP 427 and PEP 376, and behaves like pip:
    the files are installed to the locations of the install scheme of pip
    (site-packages, Scripts, include...) and the RECORD written lists every
    installed file with the checksum of its content, so pip can uninstall
    the installation ("pip uninstall", "pip show -f").

    The environment is the environment of a python interpreter, the one
    running this process or another one: from_python() and from_current()
    probe an interpreter and are the entry points of this class. The prefix
    of the environment and its install scheme are derived from the layout of
    site-packages, see prefix_of and Scheme.from_layout. An installation
    needs the interpreter of that environment: it compiles the .pyc files of
    the distribution, see install() and run_compile_batch().

    Known limitations:
        - the console scripts declared in entry_points.txt are not generated,
          a warning is printed, only the .data/scripts files are installed
        - only the .dist-info installations are supported, PEP 376, the legacy
          .egg-info installations of setuptools are not

    Attributes:
        python_executable (str): Python executable of the environment, it
            compiles the .pyc files of an installation
        site_packages (PathStr): Path of the site-packages directory, posix style
        prefix (PathStr): Path of the environment root, the bound of the
            directories an uninstallation may remove, posix style, derived
            from the layout of site-packages (see prefix_of)
        scheme (Scheme): Install scheme of the environment, where the
            categories of the .data directory of a wheel are installed to,
            derived from the layout of site-packages (see Scheme.from_layout)
        cache_tag (str | None): Cache tag of the .pyc files of the
            environment, e.g. "cpython-311", None when the interpreter did
            not report one
    """

    def __init__(self, python_executable, site_packages, cache_tag=None):
        """
        Use from_python() or from_current() instead of calling the
        constructor: an environment is read from its interpreter.

        Args:
            python_executable (str): Python executable of the environment, it
                compiles the .pyc files of an installation
            site_packages (str | PathStr): Path of the site-packages directory,
                a native path is accepted, it is normalized to the posix style,
                a posix path without a drive is a path of the current drive on
                Windows
            cache_tag (str): Cache tag of the .pyc files of the environment.
                Defaults to None, from_python() passes the tag of the
                interpreter it probed

        Raises:
            ValueError: If python_executable is empty, or site_packages is
                not an absolute path
        """
        if not python_executable:
            raise ValueError('python_executable is required')
        self.python_executable = python_executable
        site_packages = PathStr.new(site_packages)
        # The paths of this module are posix style: an environment of Windows
        # keeps its drive (E:/envs/alasio/Lib/site-packages), an environment of
        # another platform starts at the root (/envs/alasio/lib/python3.8).
        # is_abspath() reads both as absolute, whatever the interpreter: it
        # does not ask os.path.isabs(), whose answer for a posix path on
        # Windows changed in python 3.13.
        if not is_abspath(site_packages):
            raise ValueError(f'site-packages is not an absolute path: "{site_packages}"')
        self.site_packages = site_packages
        self.prefix = prefix_of(site_packages)
        self.scheme = Scheme.from_layout(site_packages, prefix=self.prefix)
        self.cache_tag = cache_tag

    @classmethod
    def from_python(cls, python_executable):
        """
        Create a SimplePip of the environment of a python executable.

        The interpreter is probed once for the environment of its packages
        (PythonProbe): the site-packages directory to install to and the
        cache tag of its bytecode, the prefix and the install scheme are
        derived from the layout of that directory.

        Args:
            python_executable (str): Path of the python executable of the
                environment to install to

        Returns:
            SimplePip:

        Raises:
            ValueError: If the interpreter can not be probed, its output
                holds no site-packages directory, or no cache tag
        """
        return cls._from_probe(PythonProbe.from_python(python_executable))

    @classmethod
    def from_current(cls):
        """
        Create a SimplePip of the environment of the interpreter running this
        process.

        The environment is read in process, the interpreter is not started as
        a subprocess (see PythonProbe.from_current).

        Returns:
            SimplePip:

        Raises:
            ValueError: If the interpreter reports no site-packages directory
                or no cache tag
        """
        return cls._from_probe(PythonProbe.from_current())

    @classmethod
    def _from_probe(cls, probe):
        """
        Create a SimplePip from the probe of the target interpreter.

        Args:
            probe (PythonProbe): Probe of the environment to install to

        Returns:
            SimplePip:

        Raises:
            ValueError: If the probe holds no cache tag
        """
        if not probe.cache_tag:
            raise ValueError(
                f'Failed to get cache tag from {probe.python_executable}, '
                f'the pyc files of the environment can not be compiled')
        return cls(
            probe.python_executable, probe.site_packages,
            cache_tag=probe.cache_tag)

    @property
    def dist_info(self) -> "dict[str, PathStr]":
        """
        The distributions installed in the environment.

        Not cached on purpose: the listing changes when a package is
        installed or uninstalled by this instance.

        Returns:
            dict[str, PathStr]: key is the package name of the .dist-info
                directory, value is the path of the .dist-info directory
        """
        out = {}
        for folder in self.site_packages.iter_folders():
            name = folder.name
            if not name.endswith('.dist-info'):
                continue
            name = removesuffix(name, '.dist-info')
            if '-' not in name:
                continue
            package, _, _ = name.partition('-')
            out[package] = folder
        return out

    def get_dist_info(self, name):
        """
        Find the .dist-info directory of a package.

        Args:
            name (str): Name of the package, the normalization of PEP 427
                is applied ("-" and "." are "_") and the match is case
                insensitive

        Returns:
            PathStr | None: Path of the .dist-info directory, None if the
                package is not installed
        """
        # Distribution Name
        # PEP 427 replaces the hyphen "-", the underscore "_" and the dot "."
        # of a distribution name with an underscore in the filename of a
        # wheel and in the directory name of its .dist-info
        name = name.replace('-', '_').replace('.', '_')
        # The names of the environment are not case sensitive
        name = name.lower()

        for package, folder in self.dist_info.items():
            if name == package.lower():
                return folder
        return None

    def uninstall(self, name):
        """
        Uninstall a package.

        Args:
            name (str): Name of the package

        Returns:
            bool: True if the package was uninstalled
        """
        folder = self.get_dist_info(name)
        if folder is None:
            logger.debug(f'Package not exist: {name}')
            return False

        result = DistInfo(folder, prefix=self.prefix).uninstall()
        if result is None:
            return False
        files, folders = result
        logger.info(f'Uninstalled {name}: {files} files, {folders} folders removed')
        return True

    def install(self, wheel):
        """
        Install a wheel file.

        The RECORD of the wheel is not used as is: like pip, the installation
        writes its own RECORD, listing the .pyc files compiled at install time,
        the INSTALLER file, and the files installed outside of site-packages
        under their real location ("../../Scripts/xxx"), so pip can uninstall
        the installation.

        The wheel is validated as a whole before the environment is touched:
        every member is resolved to its target first, so an invalid wheel is
        refused while the previous installation of the distribution is still
        in place.

        The scripts of .data/scripts are installed the way pip installs them:
        a "#!python" first line names the interpreter of the environment (see
        fix_script), and the RECORD holds the checksum of the rewritten file.

        The .py files are compiled by the interpreter of the environment, the
        installer runs it on the whole batch of the wheel (see
        run_compile_batch). An environment whose interpreter reported no
        cache tag can not compile the installation, it is refused before the
        environment is touched: a distribution without its bytecode would be
        a different installation.

        Args:
            wheel (str | PathStr): Path of the .whl file

        Raises:
            ValueError: If the wheel is invalid, e.g. it holds no or several
                .dist-info directories, an unknown .data category, or a file
                outside of the install directory; or the environment holds
                no cache tag (see SimplePip.from_python)
            FileNotFoundError: If the wheel does not exist
            zipfile.BadZipFile: If the wheel is not a zip file
        """
        if not self.cache_tag:
            raise ValueError(
                'No cache tag of the target interpreter, the pyc files of an '
                'installation are named after it: create the installer with '
                'SimplePip.from_python() or SimplePip.from_current()')
        wheel = PathStr.new(wheel)
        with THREAD_POOL.wait_jobs() as pool:
            with zipfile.ZipFile(wheel, 'r') as zf:
                # 1. Find the .dist-info folder, PEP 427 requires exactly one
                dist_info_folder = self._find_dist_info(wheel, zf)

                # 2. Get package name and version
                # dist_info_folder is like "alasio-0.1.0.dist-info"
                package_version = removesuffix(dist_info_folder, '.dist-info')
                package_name, _, _ = package_version.partition('-')
                data_folder = f'{package_version}.data'

                # 3. Plan the installation before the environment is touched,
                #    a wheel that is refused leaves the installed version in place
                members = self._plan_members(zf, dist_info_folder, data_folder, package_name, wheel)

                # 4. Warn about the files that are not installed, before the
                #    installation can no longer be undone
                self._warn_entry_points(zf, dist_info_folder)

                # 5. Uninstall the previous installation of the package
                self.uninstall(package_name)

                # 6. Extract files
                logger.info(f'Installing {package_name} to {self.site_packages}')
                record = RecordManager()
                for member, target, category in members:
                    data = zf.read(member)
                    # A script names the interpreter that runs it, PEP 427
                    if category == 'scripts':
                        data = fix_script(data, self.python_executable)
                    pool.start_thread_soon(self._write_file, target, data, zip_item_is_executable(member))

                    # Add to record
                    # Path in RECORD should be relative to site-packages
                    record_rel_path = to_posix(os.path.relpath(target, self.site_packages))
                    record.add_content(record_rel_path, data)

        # 7. Compile .py files with the interpreter of the target environment
        files = list(record.iter_py_files())
        logger.info(f'Compiling {len(files)} py files')
        if files:
            self._compile_pyc(record, files)

        # 8. Write INSTALLER
        installer_rel_path = f'{dist_info_folder}/INSTALLER'
        record.add_content(installer_rel_path, b'pip\n')
        (self.site_packages / installer_rel_path).file_write(b'pip\n')

        # 9. Write updated RECORD
        record.add_content(f'{dist_info_folder}/RECORD', None)
        record_file = self.site_packages / dist_info_folder / 'RECORD'
        record_file.file_write(record.dump_bytes())
        logger.info(f'Successfully installed {package_name}')

    @staticmethod
    def _find_dist_info(wheel, zf):
        """
        Find the .dist-info directory of a wheel, PEP 427 requires exactly one.

        Args:
            wheel (str): Path of the wheel, for error messages
            zf (zipfile.ZipFile): Opened wheel

        Returns:
            str: Name of the .dist-info directory

        Raises:
            ValueError: If the wheel holds no or several .dist-info
                directories, or no METADATA
        """
        names = zf.namelist()
        folders = {name.partition('/')[0] for name in names}
        dist_info_list = [folder for folder in folders if folder.endswith('.dist-info')]
        if len(dist_info_list) != 1:
            raise ValueError(
                f'Invalid wheel, expected 1 .dist-info directory, got {len(dist_info_list)}: {wheel}')
        dist_info_folder = dist_info_list[0]
        if '-' not in removesuffix(dist_info_folder, '.dist-info'):
            raise ValueError(f'Invalid wheel, invalid .dist-info directory "{dist_info_folder}": {wheel}')
        if f'{dist_info_folder}/METADATA' not in names:
            raise ValueError(f'Invalid wheel, missing .dist-info/METADATA: {wheel}')
        return dist_info_folder

    def _plan_members(self, zf, dist_info_folder, data_folder, package_name, wheel):
        """
        Resolve the install path of every file of a wheel before installing it.

        The wheel is read as a whole before the environment is touched, so a
        member that would be installed outside of the install directory, or an
        unknown .data category, aborts the installation while the previous
        installation of the distribution is still in place. Resolving the
        targets in the middle of the installation used to remove the previous
        version first, leaving a half installed tree with no .dist-info to
        uninstall it by.

        Args:
            zf (zipfile.ZipFile): Opened wheel
            dist_info_folder (str): Name of the .dist-info directory
            data_folder (str): Name of the .data directory, "<name>-<version>.data"
            package_name (str): Name of the distribution
            wheel (str): Path of the wheel, for error messages

        Returns:
            list[tuple[zipfile.ZipInfo, PathStr, str | None]]: The members to
                install, their target and the category of the .data directory
                they come from, in the order of the wheel. The category is
                None for the members installed to site-packages.

        Raises:
            ValueError: If a member holds an unknown .data category, or
                would be installed outside of the install directory
        """
        out = []
        for member in zf.infolist():
            if member.is_dir():
                continue

            rel_path = member.filename
            # Skip RECORD, the RECORD of the installation is written at the
            # end, it lists the files created at install time
            if rel_path == f'{dist_info_folder}/RECORD':
                continue

            target, category = self._member_target(rel_path, data_folder, package_name, wheel)
            if target is None:
                continue
            out.append((member, target, category))
        return out

    @staticmethod
    def _warn_entry_points(zf, dist_info_folder):
        """
        Warn about the console scripts declared by a wheel.

        The entry_points.txt of a wheel declares the scripts to generate,
        pip generates them with the launcher of the platform. SimplePip
        installs the files of the wheel only, the declared but not generated
        scripts are reported, so a missing script is not a surprise.

        Args:
            zf (zipfile.ZipFile): Opened wheel
            dist_info_folder (str): Name of the .dist-info directory
        """
        try:
            content = zf.read(f'{dist_info_folder}/entry_points.txt')
        except KeyError:
            return
        text = content.decode('utf-8')
        groups = [group for group in ('console_scripts', 'gui_scripts') if f'[{group}]' in text]
        if groups:
            logger.warning(f'{"/".join(groups)} of the wheel are not generated by SimplePip')

    def _member_target(self, rel_path, data_folder, package_name, wheel):
        """
        Resolve the install path of a member of a wheel, PEP 427.

        Args:
            rel_path (str): Name of the member in the wheel
            data_folder (str): Name of the .data directory, "<name>-<version>.data"
            package_name (str): Name of the distribution
            wheel (str): Path of the wheel, for error messages

        Returns:
            tuple[PathStr | None, str | None]: Path of the target and the
                category of the .data directory, None as the target for a
                directory entry of .data (its files are handled one by one),
                None as the category for a member installed to site-packages

        Raises:
            ValueError: If the member holds an unknown .data category, or
                would be installed outside of the install directory
        """
        if not rel_path.startswith(f'{data_folder}/'):
            # Normal files and .dist-info files, installed to site-packages
            return join_target(self.site_packages, rel_path), None

        content_path = removeprefix(rel_path, f'{data_folder}/')
        category, sep, subpath = content_path.partition('/')
        if not sep:
            # A directory entry of .data, the files of it are handled one by one
            return None, None
        if category not in DATA_CATEGORIES:
            raise ValueError(
                f'Invalid wheel, unsupported .data directory "{category}", '
                f'expected one of {", ".join(DATA_CATEGORIES)}: {wheel}')
        return join_target(self.scheme.dir_of(category, package_name), subpath), category

    @staticmethod
    def _write_file(target, data, executable=False):
        """
        Write a file of a wheel, keep the executable permission of the member.

        Args:
            target (PathStr): Path of the file to write
            data (bytes): Content of the file
            executable (bool): True to set the executable permission,
                os.chmod() is a no op for it on Windows
        """
        target.file_write(data)
        if executable:
            os.chmod(target, os.stat(target).st_mode | 0o111)

    def _compile_pyc(self, record, files):
        """
        Compile the .py files of an installation and record the .pyc files.

        The whole list of files is prepared first and compiled by one process
        of the target interpreter, not a process per file. The .pyc file of a
        source is named after the cache tag of the target, the interpreter
        reading the installation finds it without recompiling the source.
        The .pyc files are recorded without checksum and size, pip does the
        same, python regenerates a .pyc file whose source changed.

        A failure is not an error of the installation, pip compiles best
        effort as well: a file that does not compile (e.g. the source of
        another python version) stays without bytecode and python compiles it
        at the first import, which reports the real error then.

        Args:
            record (RecordManager): RECORD of the installation
            files (list[RecordEntry]): .py files to compile
        """
        jobs = []
        for entry in files:
            path = entry.path
            py_file = str(self.site_packages / path)
            pyc_file = pyc_path(py_file, cache_tag=self.cache_tag)
            pyc_rel = to_posix(os.path.relpath(pyc_file, self.site_packages))
            jobs.append([py_file, pyc_file, path, pyc_rel])

        try:
            result = run_compile_batch(self.python_executable, jobs)
        except ValueError as e:
            logger.warning(f'Failed to compile {len(jobs)} py files: {e}')
            return

        for path, reason in result['failures']:
            logger.warning(f'Failed to compile {path}: {reason}')
        for pyc_rel in result['compiled']:
            record.add_content(pyc_rel, None)


def main():
    """
    Command line entry, install the wheels into the environment of a python
    interpreter.

    The environment is the one of the running interpreter unless another one
    is named: from_current() reads the environment of this process, no probe
    process is started; --python probes the environment of that interpreter
    instead (see PythonProbe.from_python), and the probed interpreter compiles
    the .pyc files of the installation. There is no installation without an
    interpreter: an environment whose python can not be run can not compile
    the bytecode its packages need.

    Raises:
        SystemExit: If the arguments are invalid, the target environment can
            not be read, or a wheel can not be installed
    """
    parser = argparse.ArgumentParser(
        description='Install a local wheel into the environment of a python interpreter',
    )
    parser.add_argument(
        'wheel', nargs='+',
        help='path of the .whl file to install, one or more',
    )
    parser.add_argument(
        '--python',
        help='python executable of the environment to install to, default to the running interpreter',
    )
    args = parser.parse_args()

    try:
        pip = SimplePip.from_python(args.python) if args.python else SimplePip.from_current()
    except ValueError as e:
        # parser.error() exits the process, the return is for the reader: no
        # installer exists when the environment can not be read
        parser.error(str(e))
        return

    for wheel in args.wheel:
        try:
            pip.install(wheel)
        except (ValueError, FileNotFoundError, zipfile.BadZipFile) as e:
            parser.error(f'{wheel}: {e}')


if __name__ == '__main__':
    main()
