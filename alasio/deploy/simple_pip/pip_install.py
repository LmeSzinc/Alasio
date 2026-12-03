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

The console scripts and the gui scripts declared by entry_points.txt are
generated the way pip generates them: a script that names the interpreter of
the environment on POSIX, an executable built on the launcher of distlib on
Windows, read from the environment itself (see entry_scripts.py). The files
of .data/scripts that wrap a declared entry point are not installed, pip
drops them as well.

The distribution is a PEP 376 installation, pip can uninstall it
("pip uninstall", "pip show -f"), importlib.metadata and "pip list" read
it, and an uninstallation removes exactly the files of the RECORD (see
dist_info.DistInfo).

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
import os
import stat
import struct
import sys
import sysconfig
import zipfile

from alasio.backport import removesuffix
from alasio.deploy.simple_pip.compile.runner import run_compile_batch
from alasio.deploy.simple_pip.dist_info import DistInfo, assert_inside
from alasio.deploy.simple_pip.entry_scripts import EntryScripts
from alasio.deploy.simple_pip.pyc import pyc_path
from alasio.deploy.simple_pip.python_probe import PythonProbe, Scheme, prefix_of
from alasio.deploy.simple_pip.whl_record import RecordManager
from alasio.ext.cache import cached_property
from alasio.ext.concurrent.threadpool import THREAD_POOL
from alasio.ext.path import PathStr
from alasio.ext.path.calc import is_abspath, to_posix
from alasio.logger import logger

# Categories of the .data directory of a wheel, PEP 427 maps the files of a
# wheel to the keys of the install scheme of the environment. Same keys as pip.
DATA_CATEGORIES = ('purelib', 'platlib', 'scripts', 'data', 'headers')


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
        platform (str): Platform of the environment, e.g. "win-amd64", the
            kind of the entry point scripts and the launcher of Windows are
            picked by it
        pointer_size (int): Pointer size of the interpreter, 8 for a 64 bit
            one, the launcher of a Windows script is picked by it
        version_info (tuple[int, int]): Version of the interpreter, the
            versioned wrappers pip adds to its own wheel are named after it
    """

    def __init__(self, python_executable, site_packages, cache_tag=None,
                 platform=None, pointer_size=None, version_info=None):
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
            platform (str): Platform of the environment, sysconfig.get_platform()
                of its interpreter, e.g. "win-amd64". Defaults to None, the
                platform of the running interpreter
            pointer_size (int): Pointer size of the interpreter,
                struct.calcsize("P"). Defaults to None, the pointer size of
                the running interpreter
            version_info (tuple[int, int]): Version of the interpreter.
                Defaults to None, the version of the running interpreter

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
        # The environment is the one of a python executable, the values of
        # the running interpreter are the default of a hand built installer,
        # from_python() and from_current() pass the values they probed
        self.platform = platform or sysconfig.get_platform()
        self.pointer_size = pointer_size or struct.calcsize('P')
        version_info = version_info or sys.version_info
        self.version_info = (int(version_info[0]), int(version_info[1]))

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
            cache_tag=probe.cache_tag,
            platform=probe.platform,
            pointer_size=probe.pointer_size,
            version_info=probe.version_info,
        )

    @cached_property
    def entry_scripts(self):
        """
        The entry point scripts of the environment.

        The single instance an installation of this environment uses: it
        holds the interpreter, the scripts directory and the platform of the
        environment, and caches the launcher of Windows and the shebang of
        each group it reads (see EntryScripts). The site-packages of the
        running interpreter is the fallback source of the launcher, for a
        target environment built without pip.

        The launcher is read from the environment, so the cache lives as long
        as the environment does not change: install() and uninstall() drop it
        when they change the files of the environment (see
        _environment_changed), the next installation reads the launcher of
        the environment as it is then.

        Returns:
            EntryScripts: The generator of the scripts of every installation
                of this environment
        """
        return EntryScripts(
            python_executable=self.python_executable,
            scripts_dir=self.scheme.scripts,
            site_packages=self.site_packages,
            platform=self.platform,
            pointer_size=self.pointer_size,
            version_info=self.version_info,
        )

    def _environment_changed(self):
        """
        Drop what this installer read from the environment and is now stale.

        The entry scripts hold the launcher of distlib read from the
        site-packages of the environment: an installation replaces the files
        of a distribution, and a distribution may be pip itself, whose copy of
        distlib provides the launcher. The next access builds the entry
        scripts again, so the launcher of a later installation is the one the
        environment holds after this change, and a launcher an earlier read
        found missing is looked for again.
        """
        cached_property.pop(self, 'entry_scripts')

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
        # The files of the environment changed, a launcher read before is stale
        self._environment_changed()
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
        The files of .data/scripts that wrap a declared entry point are not
        installed, pip drops them and generates the script instead.

        The console scripts and the gui scripts declared by entry_points.txt
        are generated the way pip generates them: a script that names the
        interpreter of the environment on POSIX, an executable built on the
        launcher of distlib on Windows, read from the environment (see
        entry_scripts.py). An environment without a launcher is reported and
        the scripts of the wheel are not generated, the files of the wheel are
        installed all the same.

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
                .dist-info directories, a malformed member of a .data
                directory, an unknown .data category, a file outside of the
                install directory, a non UTF-8 entry_points.txt, an entry
                point name that can not be a file name, or an entry point
                without a callable; or the environment holds no cache tag (see
                SimplePip.from_python)
            FileNotFoundError: If the wheel does not exist
            zipfile.BadZipFile: If the wheel is not a zip file
        """
        if not self.cache_tag:
            raise ValueError(
                'No cache tag of the target interpreter, the pyc files of an '
                'installation are named after it: create the installer with '
                'SimplePip.from_python() or SimplePip.from_current()')
        # The entry scripts are read from the environment as it is now: what
        # an earlier access read (a launcher, or a launcher that was missing)
        # is not used to install this wheel
        self._environment_changed()
        wheel = PathStr.new(wheel)
        with THREAD_POOL.wait_jobs() as pool:
            with zipfile.ZipFile(wheel, 'r') as zf:
                # 1. Find the .dist-info folder, PEP 427 requires exactly one
                dist_info_folder = self._find_dist_info(wheel, zf)

                # 2. Get package name and version
                # dist_info_folder is like "alasio-0.1.0.dist-info"
                package_version = removesuffix(dist_info_folder, '.dist-info')
                package_name, _, _ = package_version.partition('-')

                # 3. Plan the installation before the environment is touched,
                #    a wheel that is refused leaves the installed version in place
                planned_scripts, wrapper_names = self._plan_scripts(zf, dist_info_folder, wheel)
                members = self._plan_members(
                    zf, dist_info_folder, package_name, wheel, wrapper_names)

                # 4. Uninstall the previous installation of the package
                self.uninstall(package_name)

                # 5. Extract files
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

                # 6. Generate the scripts of the entry points
                self._install_scripts(planned_scripts, pool, record)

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
        # The files of the environment changed, a launcher read before (or
        # found missing then) is stale for the next installation
        self._environment_changed()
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

    def _plan_members(self, zf, dist_info_folder, package_name, wheel, wrapper_names):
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
            package_name (str): Name of the distribution
            wheel (str): Path of the wheel, for error messages
            wrapper_names (Collection[str]): Names the wheel declares as entry
                points, the .data/scripts files that wrap them are not
                installed (see _plan_scripts)

        Returns:
            list[tuple[zipfile.ZipInfo, PathStr, str | None]]: The members to
                install, their target and the category of the .data directory
                they come from, in the order of the wheel. The category is
                None for the members installed to site-packages.

        Raises:
            ValueError: If a member of a .data directory is malformed or holds
                an unknown .data category, or the member would be installed
                outside of the install directory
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

            target, category = self._member_target(rel_path, package_name, wheel)
            # A wrapper of an entry point is dropped, the script of the entry
            # point is generated by the installation instead, pip does the same
            if category == 'scripts' and EntryScripts.is_wrapper(target.name, wrapper_names):
                continue
            out.append((member, target, category))
        return out

    def _plan_scripts(self, zf, dist_info_folder, wheel):
        """
        Read the entry point scripts a wheel declares, and check them.

        The scripts are planned before the environment is touched: a name
        that can not be a file name of the platform, a value that does not
        name a callable, or a file that can not be decoded aborts the
        installation while the previous version of the distribution is still
        installed. pip refuses such a wheel as well.

        Args:
            zf (zipfile.ZipFile): Opened wheel
            dist_info_folder (str): Name of the .dist-info directory
            wheel (str): Path of the wheel, for error messages

        Returns:
            tuple[list[EntryScript], set[str]]: The scripts to generate (see
                EntryScripts.plan) and the names the wheel declares, the
                files of .data/scripts that wrap them are not installed

        Raises:
            ValueError: If entry_points.txt is not UTF-8, a script name can
                not be a file name of the platform, or a value does not name
                a callable
        """
        try:
            content = zf.read(f'{dist_info_folder}/entry_points.txt')
        except KeyError:
            return [], set()
        try:
            text = content.decode('utf-8')
        except UnicodeDecodeError as e:
            # An entry_points.txt that can not be decoded makes the wheel
            # invalid: pip refuses it as well (read_text of its
            # WheelDistribution raises UnsupportedWheel), and an installation
            # that silently drops the declared commands is worse than a
            # refusal
            raise ValueError(
                f'Invalid wheel, entry_points.txt is not UTF-8, {e}: {wheel}') from e
        groups = self.entry_scripts.parse(text)
        return self.entry_scripts.plan(groups), self.entry_scripts.names(groups)

    def _install_scripts(self, planned, pool, record):
        """
        Generate the scripts of the entry points of an installation.

        The files to write come from the entry scripts of the environment
        (EntryScripts.iter_files): the script of POSIX and the executable of
        Windows are decided there, the installer writes them like any other
        file of the wheel and records them in the RECORD. An environment
        without the launcher of distlib generates no script, the warning is
        logged there and the files of the wheel are installed all the same.

        Args:
            planned (list[EntryScript]): Scripts to generate, see
                _plan_scripts
            pool (WaitJobsWrapper): Thread pool of the installation
            record (RecordManager): RECORD of the installation
        """
        for filename, data in self.entry_scripts.iter_files(planned):
            target = self.entry_scripts.scripts_dir / filename
            pool.start_thread_soon(self._write_file, target, data, True)
            record.add_content(to_posix(os.path.relpath(target, self.site_packages)), data)

    def _member_target(self, rel_path, package_name, wheel):
        """
        Resolve the install path of a member of a wheel, PEP 427.

        A member is a member of a .data directory when the first component of
        its path ends with ".data", whatever the name of the distribution: the
        wheel of demo may carry a directory named other-1.0.data, pip only
        looks at the suffix (is_data_scheme_path in pip's install/wheel.py).

        Args:
            rel_path (str): Name of the member in the wheel
            package_name (str): Name of the distribution
            wheel (str): Path of the wheel, for error messages

        Returns:
            tuple[PathStr, str | None]: Path of the target and the category of
                the .data directory, None as the category for a member
                installed to site-packages

        Raises:
            ValueError: If a member of a .data directory is not named
                "<name>.data/<category>/<path>", holds an unknown category,
                or would be installed outside of the install directory
        """
        folder, _, content_path = rel_path.partition('/')
        if not folder.endswith('.data'):
            # Normal files and .dist-info files, installed to site-packages
            return join_target(self.site_packages, rel_path), None

        category, sep, subpath = content_path.partition('/')
        if not category or not sep or not subpath:
            # pip refuses a .data member without the scheme key or without the
            # path below it (make_data_scheme_file), a directory entry of .data
            # itself is filtered out by the caller
            raise ValueError(
                f'Invalid wheel, unexpected .data member "{rel_path}", expected '
                f'"<name>.data/<category>/<path>": {wheel}')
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
