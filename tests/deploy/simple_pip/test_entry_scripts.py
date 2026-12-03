"""
Tests for the entry point scripts of an installation.

The script of an entry point is the template of distlib, the launcher of a
Windows script is the executable distlib ships with pip, and the files of
.data/scripts that wrap a declared entry point are dropped.
"""
import io
import os
import re
import zipfile

import pytest

from alasio.deploy.simple_pip.entry_scripts import (
    CONSOLE_SCRIPTS, GUI_SCRIPTS, EntryScript, EntryScripts, read_launcher
)
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy.simple_pip.conftest import site_packages

pytestmark = [
    pytest.mark.parallel,
]

TEMPLATE = """\
# -*- coding: utf-8 -*-
import re
import sys
from demo.cli import main
if __name__ == '__main__':
    sys.argv[0] = re.sub(r'(-script\\.pyw|\\.exe)?$', '', sys.argv[0])
    sys.exit(main())
"""


def make_scripts(scripts_dir='/env/Scripts', **kwargs):
    """
    An EntryScripts of a test environment.

    Args:
        scripts_dir (str): Directory the scripts are written to
        **kwargs: Arguments of EntryScripts, e.g. platform='win-amd64'

    Returns:
        EntryScripts:
    """
    kwargs.setdefault('extra_site_packages', ())
    kwargs.setdefault('site_packages', '/env/Lib/site-packages')
    return EntryScripts('D:/env/python.exe', scripts_dir, **kwargs)


class TestParseEntryPoints:
    def test_script_groups(self):
        """The console and gui scripts are read, the other groups are not."""
        groups = EntryScripts.parse(
            '[console_scripts]\n'
            'demo-tool = demo.cli:main\n'
            '\n'
            '[gui_scripts]\n'
            'demo-gui = demo.gui:run\n'
            '\n'
            '[pytest11]\n'
            'demo = demo.plugin\n'
        )
        assert groups == {
            'console_scripts': {'demo-tool': 'demo.cli:main'},
            'gui_scripts': {'demo-gui': 'demo.gui:run'},
        }

    def test_empty(self):
        """An entry_points.txt without a script group declares no script."""
        assert EntryScripts.parse('') == {}
        assert EntryScripts.parse('[pytest11]\ndemo = demo.plugin\n') == {}

    def test_extras(self):
        """The extras of an entry point name its dependencies, not its callable."""
        groups = EntryScripts.parse('[console_scripts]\ndemo-tool = demo.cli:main [extra]\n')
        assert groups == {'console_scripts': {'demo-tool': 'demo.cli:main'}}

    def test_name_case_preserved(self):
        """The name of a script is written as it is, the ini dialect lowercases keys by default."""
        groups = EntryScripts.parse('[console_scripts]\nDemoTool = demo:main\n')
        assert groups == {'console_scripts': {'DemoTool': 'demo:main'}}

    def test_groups_order(self):
        """The groups come back in the order of SCRIPT_GROUPS, whatever the order of the file."""
        groups = EntryScripts.parse(
            '[gui_scripts]\ndemo-gui = demo:main\n[console_scripts]\ndemo-tool = demo:main\n')
        assert list(groups) == ['console_scripts', 'gui_scripts']

    def test_duplicate_section(self):
        """A section declared twice is one group, the rows of both are kept."""
        groups = EntryScripts.parse(
            '[console_scripts]\nfirst = demo:first\n'
            '[gui_scripts]\ndemo-gui = demo:main\n'
            '[console_scripts]\nsecond = demo:second\n')
        assert groups['console_scripts'] == {'first': 'demo:first', 'second': 'demo:second'}

    def test_duplicate_name(self):
        """The last row of a name wins, like importlib.metadata reads the file."""
        groups = EntryScripts.parse(
            '[console_scripts]\ndemo-tool = demo:first\ndemo-tool = demo:second\n')
        assert groups == {'console_scripts': {'demo-tool': 'demo:second'}}

    def test_comment(self):
        """A blank line and a line that starts with "#" are skipped."""
        groups = EntryScripts.parse(
            '# the commands of demo\n'
            '\n'
            '[console_scripts]\n'
            '# the command line\n'
            'demo-tool = demo:main\n'
            '\n')
        assert groups == {'console_scripts': {'demo-tool': 'demo:main'}}

    def test_other_group_not_checked(self):
        """A row of a group that declares no script is not validated."""
        groups = EntryScripts.parse(
            '[pytest11]\nnot an entry point\n\n[console_scripts]\ndemo-tool = demo:main\n')
        assert groups == {'console_scripts': {'demo-tool': 'demo:main'}}

    def test_entry_outside_section(self):
        """A row before the first section is refused."""
        with pytest.raises(ValueError, match='is not in a section'):
            EntryScripts.parse('demo-tool = demo:main\n')

    def test_entry_without_equal(self):
        """A row of a script group without "=" is refused."""
        with pytest.raises(ValueError, match='expected "name = module:callable"'):
            EntryScripts.parse('[console_scripts]\ndemo-tool demo:main\n')

    @pytest.mark.parametrize('name, message', [
        ('../evil', 'Filename should not contain character: "/"'),
        ('a/b', 'Filename should not contain character: "/"'),
        ('CON', 'Filename cannot be reserved system name: CON'),
        ('demo.', 'Filename cannot end with a <dot>'),
    ])
    def test_invalid_name(self, name, message):
        """A name that can not be the name of a file of the platform is refused."""
        with pytest.raises(ValueError, match=re.escape(message)):
            EntryScripts.parse(f'[console_scripts]\n{name} = demo:main\n')

    @pytest.mark.parametrize('value', ['', 'demo.cli', 'demo.cli:', ':main', 'demo cli:main', 'demo:main()'])
    def test_invalid_callable(self, value):
        """A value that does not name a callable is refused, pip refuses it as well."""
        with pytest.raises(ValueError, match='expected "module:callable"'):
            EntryScripts.parse(f'[console_scripts]\ndemo-tool = {value}\n')


class TestNames:
    def test_names(self):
        """The names of both groups are the names of the generated scripts."""
        groups = EntryScripts.parse(
            '[console_scripts]\ndemo-tool = demo:main\n[gui_scripts]\ndemo-gui = demo:main\n')
        assert EntryScripts.names(groups) == {'demo-tool', 'demo-gui'}

    def test_empty(self):
        assert EntryScripts.names({}) == set()


class TestPlan:
    def test_plan(self):
        """The console scripts come first, then the gui scripts."""
        groups = EntryScripts.parse(
            '[gui_scripts]\ndemo-gui = demo.gui:run\n'
            '[console_scripts]\ndemo-tool = demo.cli:main\n')
        assert make_scripts().plan(groups) == [
            EntryScript('demo-tool', CONSOLE_SCRIPTS, 'demo.cli:main'),
            EntryScript('demo-gui', GUI_SCRIPTS, 'demo.gui:run'),
        ]

    def test_empty(self):
        assert make_scripts().plan({}) == []

    def test_pip(self):
        """The pip wheel gets the versioned wrappers of the target interpreter."""
        groups = EntryScripts.parse(
            '[console_scripts]\n'
            'pip = pip._internal.cli.main:main\n'
            'pip3 = pip._internal.cli.main:main\n'
            'pip3.8 = pip._internal.cli.main:main\n'
            'pip3.11 = pip._internal.cli.main:main\n')
        assert make_scripts(version_info=(3, 11)).plan(groups) == [
            EntryScript('pip', CONSOLE_SCRIPTS, 'pip._internal.cli.main:main'),
            EntryScript('pip3', CONSOLE_SCRIPTS, 'pip._internal.cli.main:main'),
            EntryScript('pip3.11', CONSOLE_SCRIPTS, 'pip._internal.cli.main:main'),
        ]

    def test_easy_install(self):
        """The setuptools wheel gets the versioned wrapper of easy_install."""
        groups = EntryScripts.parse(
            '[console_scripts]\n'
            'easy_install = setuptools.command.easy_install:main\n'
            'easy_install-3.8 = setuptools.command.easy_install:main\n')
        assert make_scripts(version_info=(3, 8)).plan(groups) == [
            EntryScript('easy_install', CONSOLE_SCRIPTS, 'setuptools.command.easy_install:main'),
            EntryScript('easy_install-3.8', CONSOLE_SCRIPTS, 'setuptools.command.easy_install:main'),
        ]


class TestScriptText:
    def test_text(self):
        """The script is the template of distlib."""
        assert EntryScripts.script_text('demo.cli:main') == TEMPLATE

    def test_dotted_callable(self):
        """The first component of the callable is imported, the whole path is called."""
        text = EntryScripts.script_text('demo:cli.main')
        assert 'from demo import cli\n' in text
        assert 'sys.exit(cli.main())\n' in text


class TestScriptShebang:
    def test_shebang(self):
        """The first line names the interpreter, the launcher appends the line separator."""
        assert EntryScripts.script_shebang('D:/env/python.exe') == b'#!D:/env/python.exe\n'


class TestScriptExecutable:
    @pytest.mark.parametrize('python_executable, group, platform, expected', [
        # A console script starts the interpreter of the environment
        ('D:/env/python.exe', 'console_scripts', 'win-amd64', 'D:/env/python.exe'),
        # A gui script of Windows starts pythonw, like the launcher of pip
        ('D:/env/python.exe', 'gui_scripts', 'win-amd64', os.path.join('D:/env', 'pythonw.exe')),
        ('python.exe', 'gui_scripts', 'win-amd64', 'pythonw.exe'),
        # The scripts of the other platforms start the interpreter as it is
        ('/env/bin/python', 'gui_scripts', 'linux-x86_64', '/env/bin/python'),
        ('/env/bin/python', 'console_scripts', 'linux-x86_64', '/env/bin/python'),
    ])
    def test_script_executable(self, python_executable, group, platform, expected):
        """Only a gui script of Windows starts pythonw instead of python."""
        assert EntryScripts.script_executable(python_executable, group, platform) == expected


class TestMakeLauncherExe:
    def test_layout(self):
        """The executable is the launcher, the shebang and a zip holding the script."""
        shebang = b'#!D:/env/python.exe\n'
        text = 'print(1)\n'
        data = EntryScripts.make_launcher_exe(b'MZ', shebang, text)
        # The shebang is terminated by the separator of the target platform,
        # which is the one of Windows whatever the host running the test is
        head = b'MZ' + shebang + b'\r\n'
        assert data.startswith(head)
        with zipfile.ZipFile(io.BytesIO(data[len(head):])) as zf:
            assert zf.namelist() == ['__main__.py']
            assert zf.read('__main__.py') == text.encode('utf-8')

    def test_shebang_with_line_separator(self):
        """A shebang that already ends with the line separator is not doubled."""
        shebang = b'#!D:/env/python.exe\n\r\n'
        data = EntryScripts.make_launcher_exe(b'MZ', shebang, 'print(1)\n')
        assert data.startswith(b'MZ' + shebang)
        assert not data.startswith(b'MZ' + shebang + b'\r\n')


class TestLauncherName:
    @pytest.mark.parametrize('group, platform, pointer_size, expected', [
        ('console_scripts', 'win-amd64', 8, 't64.exe'),
        ('console_scripts', 'win-amd64', 4, 't32.exe'),
        ('gui_scripts', 'win-amd64', 8, 'w64.exe'),
        ('gui_scripts', 'win-amd64', 4, 'w32.exe'),
        ('console_scripts', 'win-arm64', 8, 't64-arm.exe'),
        ('gui_scripts', 'win-arm64', 8, 'w64-arm.exe'),
    ])
    def test_launcher_name(self, group, platform, pointer_size, expected):
        """The launcher is picked by the group, the platform and the pointer size."""
        scripts = make_scripts(platform=platform, pointer_size=pointer_size)
        assert scripts.launcher_name(group) == expected


class TestIsWrapper:
    @pytest.mark.parametrize('filename, names, expected', [
        # The wrapper names setuptools writes for an entry point
        ('demo-tool', {'demo-tool'}, True),
        ('demo-tool.exe', {'demo-tool'}, True),
        ('demo-tool-script.py', {'demo-tool'}, True),
        ('demo-tool.pya', {'demo-tool'}, True),
        # The name of the file has to be the one of a declared entry point
        ('other-tool', {'demo-tool'}, False),
        ('demo-tool.py', {'demo-tool'}, False),
        # pip compares the names with case
        ('Demo-Tool', {'demo-tool'}, False),
        ('demo-tool.exe', set(), False),
    ])
    def test_is_wrapper(self, filename, names, expected):
        """Only the wrappers of a declared entry point are dropped."""
        assert EntryScripts.is_wrapper(filename, names) is expected


class TestReadLauncher:
    def test_pip_vendor(self, fs):
        """The launcher of the distlib pip vendors is read."""
        site = site_packages(fs)
        fs.create_file(f'{site}/pip/_vendor/distlib/t64.exe', contents=b'launcher')
        assert read_launcher([site], 't64.exe') == b'launcher'

    def test_distlib(self, fs):
        """A distlib installed as a distribution of its own is read as well."""
        site = site_packages(fs)
        fs.create_file(f'{site}/distlib/w64.exe', contents=b'launcher')
        assert read_launcher([site], 'w64.exe') == b'launcher'

    def test_pip_first(self, fs):
        """The copy of pip wins over the distribution of distlib."""
        site = site_packages(fs)
        fs.create_file(f'{site}/pip/_vendor/distlib/t64.exe', contents=b'pip')
        fs.create_file(f'{site}/distlib/t64.exe', contents=b'distlib')
        assert read_launcher([site], 't64.exe') == b'pip'

    def test_missing(self, fs):
        """An environment without the launcher answers None."""
        assert read_launcher([site_packages(fs)], 't64.exe') is None

    def test_folders_in_order(self, fs):
        """The directories are read in the order the caller names them."""
        site = site_packages(fs)
        extra = str(site).replace('site-packages', 'extra-packages')
        fs.create_file(f'{extra}/pip/_vendor/distlib/t64.exe', contents=b'launcher')
        assert read_launcher([site, extra], 't64.exe') == b'launcher'


class TestIterFiles:
    def test_posix(self):
        """A POSIX script is the shebang and the template, named after the command."""
        scripts = make_scripts('/env/bin', platform='linux-x86_64')
        planned = [EntryScript('demo-tool', CONSOLE_SCRIPTS, 'demo.cli:main')]
        assert list(scripts.iter_files(planned)) == [
            ('demo-tool', b'#!D:/env/python.exe\n' + TEMPLATE.encode('utf-8')),
        ]

    def test_windows(self, monkeypatch):
        """A Windows script is an executable named after the command."""
        monkeypatch.setattr(
            'alasio.deploy.simple_pip.entry_scripts.read_launcher', lambda folders, name: b'launcher')
        scripts = make_scripts(platform='win-amd64', pointer_size=8)
        planned = [EntryScript('demo-tool', CONSOLE_SCRIPTS, 'demo.cli:main')]
        files = list(scripts.iter_files(planned))
        assert [name for name, _ in files] == ['demo-tool.exe']
        data = files[0][1]
        head = b'launcher' + b'#!D:/env/python.exe\n' + b'\r\n'
        assert data.startswith(head)
        with zipfile.ZipFile(io.BytesIO(data[len(head):])) as zf:
            assert zf.read('__main__.py') == TEMPLATE.encode('utf-8')

    def test_windows_gui(self, monkeypatch):
        """A gui script of Windows starts pythonw, its launcher is the windowed one."""
        calls = []

        def fake_read_launcher(folders, name):
            calls.append(name)
            return name.encode('ascii')

        monkeypatch.setattr(
            'alasio.deploy.simple_pip.entry_scripts.read_launcher', fake_read_launcher)
        scripts = make_scripts(platform='win-amd64', pointer_size=8)
        planned = [EntryScript('demo-gui', GUI_SCRIPTS, 'demo:main')]
        data = list(scripts.iter_files(planned))[0][1]
        # Both groups are read once per environment, the gui script uses w64
        assert calls == ['t64.exe', 'w64.exe']
        head = b'w64.exe' + b'#!' + os.path.join('D:/env', 'pythonw.exe').encode() + b'\n'
        assert data.startswith(head + b'\r\n')

    def test_launcher_read_once(self, monkeypatch):
        """A wheel with ten commands reads the launcher of the environment once."""
        calls = []

        def fake_read_launcher(folders, name):
            calls.append(name)
            return b'launcher'

        monkeypatch.setattr(
            'alasio.deploy.simple_pip.entry_scripts.read_launcher', fake_read_launcher)
        scripts = make_scripts(platform='win-amd64', pointer_size=8)
        planned = [
            EntryScript(f'demo-tool-{index}', CONSOLE_SCRIPTS, 'demo:main')
            for index in range(10)
        ]
        assert len(list(scripts.iter_files(planned))) == 10
        assert calls == ['t64.exe', 'w64.exe']
        # The launcher is cached on the instance, a second install of the
        # environment reads nothing
        assert len(list(scripts.iter_files(planned))) == 10
        assert calls == ['t64.exe', 'w64.exe']

    def test_missing_launcher(self, monkeypatch):
        """An environment without the launcher generates no script, and says so."""
        monkeypatch.setattr(
            'alasio.deploy.simple_pip.entry_scripts.read_launcher',
            lambda folders, name: None)
        scripts = make_scripts(platform='win-amd64', pointer_size=8)
        planned = [EntryScript('demo-tool', CONSOLE_SCRIPTS, 'demo:main')]
        with logger.mock_capture_writer() as capture:
            assert list(scripts.iter_files(planned)) == []
        assert capture.fd.any_contains(
            'Failed to generate 1 entry point scripts: the launcher of distlib "t64.exe" is not in '
            '/env/Lib/site-packages')

    def test_empty(self):
        """A wheel without a script generates no file."""
        scripts = make_scripts(platform='win-amd64', pointer_size=8)
        assert list(scripts.iter_files([])) == []

    def test_scripts_dir(self):
        """The directory of the scripts is the one of the environment."""
        scripts = make_scripts('/env/bin', platform='linux-x86_64')
        assert scripts.scripts_dir == '/env/bin'
