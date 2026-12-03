"""
Generate the entry point scripts of a wheel, the way pip generates them.

entry_points.txt declares the commands of a distribution: a console script
and a gui script are a name and a callable, "module:attribute". pip writes
one script per entry of these two groups, and records it in the RECORD of the
installation:

    POSIX   <scripts>/<name>       "#!<python>" and the python script below
    Windows <scripts>/<name>.exe   the launcher of distlib, the shebang line,
                                   and a zip holding the script as its
                                   __main__.py

EntryScripts is the single object an installation uses: it holds the
interpreter, the scripts directory and the platform of the target
environment, caches what it reads (the launcher of Windows, the shebang of
each group), and answers the files to write (iter_files), so the installer
handles no platform of its own.

The launcher of Windows is an executable that ships with pip: a resource of
its vendored distlib (pip/_vendor/distlib/t64.exe, w64.exe and the other
kinds, see launcher_name). An installation reads the launcher of the target
environment, so the bytes are the ones pip writes in that environment, and
the launcher is started as a program: the installer compiles no code of its
own (see read_launcher).

The text of a script is the template of distlib (SCRIPT_TEMPLATE): import the
module of the callable, strip the name of the script from sys.argv[0], call
the callable and exit with its return code. These scripts are generated at
install time; the other files of .data/scripts are installed as they are,
after the ones that wrap a declared entry point are dropped (see is_wrapper,
pip drops them the same way).

Usage:
    scripts = EntryScripts(python_executable, scripts_dir)
    planned = scripts.plan(scripts.parse(text))
    for filename, data in scripts.iter_files(planned):
        write(filename, data)
"""
import io
import os
import re
import struct
import sys
import sysconfig
import zipfile
from typing import NamedTuple

from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.ext.path.validate import validate_filename
from alasio.logger import logger

# Groups of entry_points.txt that name a command line, an installation
# generates a script for every entry of them
CONSOLE_SCRIPTS = 'console_scripts'
GUI_SCRIPTS = 'gui_scripts'
SCRIPT_GROUPS = (CONSOLE_SCRIPTS, GUI_SCRIPTS)

# Template of a generated script, the one of distlib (scripts.SCRIPT_TEMPLATE)
SCRIPT_TEMPLATE = """\
# -*- coding: utf-8 -*-
import re
import sys
from %(module)s import %(import_name)s
if __name__ == '__main__':
    sys.argv[0] = re.sub(r'(-script\\.pyw|\\.exe)?$', '', sys.argv[0])
    sys.exit(%(func)s())
"""


class EntryScript(NamedTuple):
    """
    One script to generate.

    Attributes:
        name (str): Name of the command, the file name of the script
        group (str): Group of the entry point, console_scripts or gui_scripts
        value (str): Callable of the entry point, "module:callable"
    """

    name: str
    group: str
    value: str


def read_launcher(folders, name):
    """
    Read a launcher of distlib from site-packages directories.

    The launcher is a data file of the distlib package. pip vendors distlib
    and ships its launchers for every platform, so the environment of an
    installation that has pip holds them; a distlib installed as a
    distribution of its own is read as well.

    Args:
        folders (Iterable[str | PathStr]): site-packages directories to read
            from, in order
        name (str): File name of the launcher, see
            EntryScripts.launcher_name

    Returns:
        bytes | None: Content of the launcher, None when no directory holds
            a readable file
    """
    for folder in folders:
        folder = PathStr.new(folder)
        # The copy pip vendors first, then a distlib installed as a
        # distribution of its own
        for subpath in ('pip/_vendor/distlib', 'distlib'):
            try:
                return (folder / subpath / name).atomic_read_bytes()
            except OSError:
                # No launcher there, the next directory is tried
                continue
    return None


def _iter_section_pairs(text):
    """
    Iter the entries of an entry_points.txt with the section they belong to.

    The reader of importlib.metadata (Sectioned.read, python 3.11 and newer),
    the reader pip reads the entry points of a wheel with: a blank line and a
    line that starts with "#" are skipped, a line that starts with "[" and
    ends with "]" opens a section, every other line is an entry of the section
    above it. The reader is a few lines of text handling on purpose: a whole
    configparser is imported for a handful of "name = module:callable" rows
    otherwise.

    Args:
        text (str): Content of entry_points.txt

    Yields:
        tuple[str | None, str]: Name of the section, None before the first
            section, and the stripped line
    """
    section = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('[') and line.endswith(']'):
            section = line.strip('[]')
            continue
        yield section, line


def _parse_callable(name, value):
    """
    Read the callable of an entry point.

    The extras of an entry point ("demo = demo.cli:main [extra]") name the
    dependencies of the callable, the generated script does not read them.

    Args:
        name (str): Name of the entry point, for error messages
        value (str): Value of the entry point, e.g. "demo.cli:main [extra]"

    Returns:
        str: "module:callable", e.g. "demo.cli:main"

    Raises:
        ValueError: If the value does not name a callable
    """
    value = value.partition('[')[0].strip()
    module, sep, func = value.partition(':')
    module = module.strip()
    func = func.strip()
    if not sep or not module or not func:
        raise ValueError(
            f'Invalid entry point "{name}", expected "module:callable": "{value}"')
    # A module path and a callable path, "demo.cli" and "main" of "demo.cli:main"
    for part in (module, func):
        if not re.fullmatch(r'\w+(?:\.\w+)*', part):
            raise ValueError(
                f'Invalid entry point "{name}", expected "module:callable": "{value}"')
    return f'{module}:{func}'


class EntryScripts:
    """
    The entry point scripts of one python environment.

    One instance is the single owner of what an installation needs to turn an
    entry_points.txt into files: the interpreter of the shebang, the
    directory of the scripts, the platform of the environment and the
    launcher of Windows. The values the caller does not name are the ones of
    the running interpreter, an installer of another environment passes the
    values it probed (SimplePip.from_python).

    The launcher of Windows and the shebang of each group are read on the
    first use and cached: an installation of a wheel with ten commands reads
    the launcher once, whatever the number of scripts.

    Attributes:
        python_executable (str): Interpreter written in the shebang
        scripts_dir (PathStr): Directory the scripts are written to, posix style
        site_packages (PathStr | None): First directory searched for the
            launcher of distlib, None when the caller names none
        extra_site_packages (tuple[PathStr]): Other directories searched for
            the launcher, e.g. the site-packages of the installer when the
            target environment was built without pip
        platform (str): sysconfig.get_platform() of the target interpreter,
            e.g. "win-amd64"
        pointer_size (int): struct.calcsize("P") of the target interpreter,
            8 for a 64 bit one
        version_info (tuple[int, int]): Version of the target interpreter,
            the versioned wrappers of pip and setuptools are named after it
    """

    def __init__(self, python_executable, scripts_dir, site_packages=None,
                 extra_site_packages=None, platform=None, pointer_size=None,
                 version_info=None):
        """
        Args:
            python_executable (str): Interpreter written in the shebang
            scripts_dir (str | PathStr): Directory the scripts are written to,
                a native path is accepted, it is normalized to the posix style
            site_packages (str | PathStr): First directory searched for the
                launcher of distlib. Defaults to None, not searched
            extra_site_packages (Iterable[str | PathStr]): Other directories
                searched for the launcher. Defaults to None, the site-packages
                of the running interpreter
            platform (str): Platform of the target interpreter. Defaults to
                None, the platform of the running interpreter
            pointer_size (int): Pointer size of the target interpreter.
                Defaults to None, the pointer size of the running interpreter
            version_info (tuple[int, int]): Version of the target interpreter.
                Defaults to None, the version of the running interpreter

        Raises:
            ValueError: If python_executable is empty
        """
        if not python_executable:
            raise ValueError('python_executable is required')
        self.python_executable = python_executable
        self.scripts_dir = PathStr.new(scripts_dir)
        self.site_packages = PathStr.new(site_packages) if site_packages else None
        if extra_site_packages is None:
            extra_site_packages = self._running_site_packages()
        self.extra_site_packages = tuple(PathStr.new(path) for path in extra_site_packages)
        self.platform = platform or sysconfig.get_platform()
        self.pointer_size = pointer_size or struct.calcsize('P')
        version_info = version_info or sys.version_info
        self.version_info = (int(version_info[0]), int(version_info[1]))

    @staticmethod
    def _running_site_packages():
        """
        The site-packages directory of the running interpreter.

        Returns:
            tuple[str]: The directory, empty when the interpreter reports none
        """
        try:
            path = sysconfig.get_path('purelib')
        except (KeyError, OSError):
            return ()
        return (path,) if path else ()

    @cached_property
    def windows(self):
        """
        Check if the scripts of the environment are executables.

        Returns:
            bool: True when the platform of the environment is a Windows one
        """
        return self.platform.startswith('win')

    @cached_property
    def launchers(self) -> "dict[str, bytes | None]":
        """
        The launcher of every script group, read once per environment.

        The launcher only exists for Windows: the other platforms write a
        script that carries its own shebang.

        Returns:
            dict[str, bytes | None]: Group -> launcher, None for a group whose
                launcher is in none of the directories, empty on POSIX
        """
        if not self.windows:
            return {}
        folders = self._launcher_folders()
        return {
            group: read_launcher(folders, self.launcher_name(group))
            for group in SCRIPT_GROUPS
        }

    @cached_property
    def shebangs(self) -> "dict[str, bytes]":
        """
        The first line of the script of each group, built once per environment.

        A gui script of Windows starts pythonw.exe, the interpreter without a
        console window (see script_executable); the other scripts start the
        interpreter of the environment.

        Returns:
            dict[str, bytes]: Group -> first line, e.g. b'#!D:/env/python.exe\\n'
        """
        return {
            group: self.script_shebang(
                self.script_executable(self.python_executable, group, self.platform))
            for group in SCRIPT_GROUPS
        }

    @staticmethod
    def parse(text):
        """
        Read the script groups of an entry_points.txt.

        The file is a list of sections, one per group, one row per entry point:

            [console_scripts]
            demo-tool = demo.cli:main

        The rows are read the way importlib.metadata reads them (see
        _iter_section_pairs), only the two groups that name a command line
        are kept: the other groups (pytest11, the plugins of a
        distribution...) declare no script and are not checked. A row before
        the first section, or a row of a script group without "=", is
        refused: importlib.metadata drops such a row silently, an
        installation that would lose a declared command without a word
        refuses the wheel instead.

        Args:
            text (str): Content of entry_points.txt

        Returns:
            dict[str, dict[str, str]]: Group -> name -> "module:callable", the
                groups in the order of SCRIPT_GROUPS, empty when the file
                declares no script

        Raises:
            ValueError: If a row lies before the first section, a row of a
                script group holds no "=", a name can not be a file name of
                the platform, or a value does not name a callable
        """
        groups = {}
        for section, line in _iter_section_pairs(text):
            if section is None:
                raise ValueError(
                    f'Invalid entry_points.txt, the entry "{line}" is not in a section')
            if section not in SCRIPT_GROUPS:
                continue
            name, sep, value = line.partition('=')
            if not sep:
                raise ValueError(
                    f'Invalid entry_points.txt, expected "name = module:callable": "{line}"')
            name = name.strip()
            # The name is the file name of the generated script
            validate_filename(name)
            groups.setdefault(section, {})[name] = _parse_callable(name, value.strip())
        return {group: groups[group] for group in SCRIPT_GROUPS if group in groups}

    @staticmethod
    def names(groups):
        """
        Names a wheel declares in its script groups.

        The names are the ones the generated scripts are named after, the
        files of .data/scripts that wrap them are dropped (see is_wrapper).

        Args:
            groups (dict[str, dict[str, str]]): Script groups, see parse

        Returns:
            set[str]: Names of every entry point of the script groups
        """
        return {name for entries in groups.values() for name in entries}

    def plan(self, groups):
        """
        The scripts to generate for the entry points of a wheel.

        The console scripts come first, then the gui scripts, the order pip
        generates them in. The console scripts of the pip and setuptools
        wheels carry the versioned wrappers of the target interpreter (see
        _console_script_specs).

        Args:
            groups (dict[str, dict[str, str]]): Script groups, see parse

        Returns:
            list[EntryScript]: Scripts to generate, empty when the wheel
                declares none
        """
        out = [
            EntryScript(name, CONSOLE_SCRIPTS, value)
            for name, value in self._console_script_specs(groups.get(CONSOLE_SCRIPTS, {}))
        ]
        out.extend(
            EntryScript(name, GUI_SCRIPTS, value)
            for name, value in groups.get(GUI_SCRIPTS, {}).items()
        )
        return out

    def _console_script_specs(self, console):
        """
        The console scripts to generate, with the versioned wrappers of pip.

        pip rewrites the console scripts of its own wheel and of the
        setuptools wheel (get_console_script_specs): the wheel declares "pip"
        once, and an installation adds the "pip3" and "pip3.8" scripts of its
        interpreter, because the versioned wrappers of the wheel were built
        for the interpreter that built it. The other versioned names of the
        wheel are dropped. The variants of ensurepip (ENSUREPIP_OPTIONS) are
        not read, an installation of these wheels is not an ensurepip
        bootstrap.

        Args:
            console (dict[str, str]): Name -> callable of the console_scripts
                group of the wheel

        Returns:
            list[tuple[str, str]]: (name, "module:callable") of the scripts
        """
        console = dict(console)
        major, minor = self.version_info[0], self.version_info[1]
        out = []

        pip_script = console.pop('pip', None)
        if pip_script is not None:
            out.append(('pip', pip_script))
            out.append((f'pip{major}', pip_script))
            out.append((f'pip{major}.{minor}', pip_script))
            for name in [name for name in console if re.fullmatch(r'pip(?:\d+(?:\.\d+)?)?', name)]:
                del console[name]

        easy_install_script = console.pop('easy_install', None)
        if easy_install_script is not None:
            out.append(('easy_install', easy_install_script))
            out.append((f'easy_install-{major}.{minor}', easy_install_script))
            for name in [
                name for name in console
                if re.fullmatch(r'easy_install(?:-\d+\.\d+)?', name)
            ]:
                del console[name]

        out.extend(console.items())
        return out

    def iter_files(self, planned):
        """
        The files of the planned scripts, for the platform of the environment.

        POSIX: "<name>", the shebang line and the script. Windows: "<name>.exe",
        the launcher of distlib, the shebang line and a zip holding the script
        as its __main__.py, the layout pip writes (ScriptMaker._write_script).
        The caller writes the files as they are: the platform of the
        environment is decided here, not by the caller.

        An environment whose launcher can not be read (e.g. a python built
        without pip) generates no script at all: a warning names the missing
        launcher, and the files of the wheel are installed all the same, the
        scripts of the wheel are never half generated.

        Args:
            planned (Iterable[EntryScript]): Scripts to generate, see plan

        Yields:
            tuple[str, bytes]: File name of the script and its content
        """
        planned = list(planned)
        if not planned:
            return

        if self.windows:
            missing = [
                group for group in SCRIPT_GROUPS
                if any(script.group == group for script in planned)
                and self.launchers.get(group) is None
            ]
            if missing:
                names = ', '.join(f'"{self.launcher_name(group)}"' for group in missing)
                folders = ', '.join(str(folder) for folder in self._launcher_folders())
                logger.warning(
                    f'Failed to generate {len(planned)} entry point scripts: '
                    f'the launcher of distlib {names} is not in {folders}')
                return

        for script in planned:
            text = self.script_text(script.value)
            if self.windows:
                data = self.make_launcher_exe(
                    self.launchers[script.group], self.shebangs[script.group], text)
                yield f'{script.name}.exe', data
            else:
                yield script.name, self.shebangs[script.group] + text.encode('utf-8')

    def _launcher_folders(self):
        """
        The site-packages directories the launcher of distlib is read from.

        Returns:
            list[PathStr]: The site-packages of the environment first, then
                the extra ones
        """
        folders = []
        if self.site_packages is not None:
            folders.append(self.site_packages)
        folders.extend(self.extra_site_packages)
        return folders

    def launcher_name(self, group):
        """
        File name of the launcher of distlib for a script group.

        The launcher is a small executable that starts the interpreter of the
        shebang on its own file. distlib picks it by the group of the script,
        the platform and the pointer size of the interpreter
        (ScriptMaker._get_launcher): "t" starts the script in a console, "w"
        starts it without a console window (the launcher of a gui script), and
        the name carries the 64/32 bits and the arm64 build of Windows.

        Args:
            group (str): Group of the entry point, console_scripts or gui_scripts

        Returns:
            str: Name of the launcher, e.g. "t64.exe" or "w64-arm.exe"
        """
        kind = 'w' if group == GUI_SCRIPTS else 't'
        bits = '64' if self.pointer_size == 8 else '32'
        arch = '-arm' if self.platform == 'win-arm64' else ''
        return f'{kind}{bits}{arch}.exe'

    @staticmethod
    def script_text(value):
        """
        The python script of an entry point.

        Args:
            value (str): Callable of the entry point, "module:callable"

        Returns:
            str: Content of the script, the template of distlib
        """
        module, _, func = value.partition(':')
        # The import name is the first component of the callable, "main" of
        # "main" and "cli" of "cli.main": distlib imports the module that
        # holds the first one and calls the whole path
        import_name, _, _ = func.partition('.')
        return SCRIPT_TEMPLATE % dict(module=module, import_name=import_name, func=func)

    @staticmethod
    def script_shebang(python_executable):
        """
        The first line of a generated script.

        The interpreter is encoded as utf-8, distlib does the same. The line
        ends with "\\n": the launcher of Windows appends the line separator of
        its platform after it (see make_launcher_exe), a POSIX script is run
        with this line as it is.

        Args:
            python_executable (str): Python executable of the target environment

        Returns:
            bytes: "#!" and the executable, e.g. b'#!E:/env/python.exe\\n'
        """
        return b'#!' + python_executable.encode('utf-8') + b'\n'

    @staticmethod
    def script_executable(python_executable, group, platform):
        """
        Interpreter a generated script starts.

        A gui script of Windows starts pythonw.exe, the interpreter that runs
        a script without a console window: distlib replaces "python" with
        "pythonw" in the name of the executable
        (ScriptMaker._get_alternate_executable). The other scripts and the
        scripts of the other platforms start the interpreter of the
        environment as it is.

        Args:
            python_executable (str): Python executable of the target environment
            group (str): Group of the entry point, console_scripts or gui_scripts
            platform (str): sysconfig.get_platform() of the target interpreter

        Returns:
            str: Path of the interpreter
        """
        if group != GUI_SCRIPTS or not platform.startswith('win'):
            return python_executable
        folder, name = os.path.split(python_executable)
        name = name.replace('python', 'pythonw')
        return os.path.join(folder, name)

    @staticmethod
    def make_launcher_exe(launcher, shebang, text):
        """
        Build the executable of a script of Windows.

        The file is the launcher of distlib, the shebang line terminated by the
        line separator of Windows, and a zip holding the script as its
        __main__.py, the layout distlib writes (ScriptMaker._write_script): the
        launcher reads the shebang after its own image, starts that interpreter
        on the file, and python runs the zip appended to it.

        The separator is the one of the target environment, "\r\n", never the
        one of the machine that runs the installation: the bytes pip writes in
        a Windows environment are the same whatever the host is.

        Args:
            launcher (bytes): Content of the launcher of distlib
            shebang (bytes): First line, see script_shebang
            text (str): Script, see script_text

        Returns:
            bytes: Content of the executable
        """
        if not shebang.endswith(b'\r\n'):
            shebang += b'\r\n'
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as zf:
            zf.writestr('__main__.py', text.encode('utf-8'))
        return launcher + shebang + stream.getvalue()

    @staticmethod
    def is_wrapper(filename, names):
        """
        Check if a file of .data/scripts wraps a declared entry point.

        setuptools writes the wrappers of an entry point into the wheel
        (.data/scripts/<name>, <name>.exe, <name>-script.py, <name>.pya); an
        installation drops them and generates the script of the entry point
        instead, the wrapper was built for the interpreter of the build
        environment. pip filters them the same way (is_entrypoint_wrapper in
        pip's install/wheel.py).

        Args:
            filename (str): Name of the file, the last component of its path
            names (Collection[str]): Names the wheel declares as entry points

        Returns:
            bool: True if the file is a wrapper of one of the names
        """
        lower = filename.lower()
        if lower.endswith('.exe'):
            matchname = filename[:-4]
        elif lower.endswith('-script.py'):
            matchname = filename[:-10]
        elif lower.endswith('.pya'):
            matchname = filename[:-4]
        else:
            matchname = filename
        return matchname in names
