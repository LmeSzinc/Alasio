import csv
import io
import json
import os
import py_compile
import re
import sys
import zipfile

import pytest

from alasio.deploy.simple_pip import pip_install as pip_install_module, probe_env
from alasio.deploy.simple_pip.compile import entry, runner
from alasio.deploy.simple_pip.compile.runner import parse_compile_output, run_compile_batch
from alasio.deploy.simple_pip.dist_info import DistInfo, is_inside
from alasio.deploy.simple_pip.entry_scripts import EntryScripts
from alasio.deploy.simple_pip.pip_install import SimplePip, fix_script, main
from alasio.deploy.simple_pip.pyc import pyc_path
from alasio.deploy.simple_pip.python_probe import PythonProbe, Scheme, probe_python
from alasio.ext.concurrent.cmd import CmdlineError, CmdlineResultStr
from alasio.ext.path import PathStr
from alasio.ext.path.calc import to_posix
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy.simple_pip.conftest import (  # noqa: F401
    SCRIPTS_DIR, SITE_BRANCH_REL, TARGET_CACHE_TAG, TARGET_PYTHON, abs_path, build_wheel, create_dist, list_files,
    list_folders, outside, pyc_compile, sha256_record, site_branch, site_packages
)

pytestmark = [
    pytest.mark.parallel,
]


def probe_line(**fields):
    """
    A probe answer, as the probe script prints it.

    The tag is the one probe_env.py defines, the reader of python_probe.py
    imports it: the test does not carry a copy of the tag.

    Returns:
        str: The tagged json line
    """
    return f'{probe_env.TAG} {json.dumps(fields)}\n'


def compile_line(**fields):
    """
    A compile result, as the compile program prints it.

    The tag is the one entry.py defines, the reader of runner.py imports it:
    the test does not carry a copy of the tag.

    Returns:
        str: The tagged json line
    """
    return f'{entry.TAG} {json.dumps(fields)}\n'


def read_record(site, name='demo-1.0.dist-info'):
    """
    Read the RECORD of an installation the way pip reads it.

    pip reads the RECORD with csv.reader() and joins the paths to
    site-packages, see _iter_declared_entries_from_record() of
    pip/_internal/metadata/base.py.

    Args:
        site (str): Path of site-packages
        name (str): Name of the .dist-info directory

    Returns:
        list[tuple[str, str, str]]: Rows of (path, sha256, size)
    """
    with open(f'{site}/{name}/RECORD', encoding='utf-8') as f:
        return [tuple(row) for row in csv.reader(f.read().splitlines())]


def script_shebang(python_executable):
    """
    First line of a script rewritten for a target interpreter.

    Args:
        python_executable (str): Python executable of the target environment

    Returns:
        bytes: "#!", the executable and the line ending of the platform
    """
    return b'#!' + python_executable.encode(sys.getfilesystemencoding()) + os.linesep.encode('ascii')


def record_rel(site, target):
    """
    Path of an installed file in the RECORD of the installation.

    Args:
        site (str): Path of site-packages
        target (str): Path of the installed file

    Returns:
        str: Posix path relative to site-packages
    """
    return to_posix(os.path.relpath(target, site))


class TestIsInside:
    @pytest.mark.parametrize("root, path, expected", [
        # A path below the root, and the root itself
        ('/env', '/env/x', True),
        ('/env', '/env', True),
        ('/env/', '/env/x', True),
        # The boundary is a separator, not a string prefix
        ('/env', '/envx', False),
        ('/env', '/envx/x', False),
        # A path that leaves the root through ".."
        ('/env', '/env/../other/x', False),
        ('/env', '/other/x', False),
        # The root of POSIX holds every absolute path
        ('/', '/', True),
        ('/', '/etc/passwd', True),
        # A Windows path of an environment, with either separator
        ('E:/env', 'E:/env/Lib/site-packages', True),
        ('E:/env', 'E:\\env\\Lib\\site-packages', True),
        ('E:/env', 'E:/envx/lib', False),
    ])
    def test_is_inside(self, root, path, expected):
        assert is_inside(root, path) is expected


class TestFixScript:
    EXE = 'D:/env/python.exe'

    @pytest.mark.parametrize('data, expected', [
        # The placeholder of PEP 427 is replaced by the interpreter, the rest of the file is kept
        (b'#!python\nprint(1)\n', script_shebang(EXE) + b'print(1)\n'),
        # The whole first line is replaced, whatever line ending it had
        (b'#!python\r\nprint(1)\r\n', script_shebang(EXE) + b'print(1)\r\n'),
        # A file of one line only, the line ending is written by the installer
        (b'#!python', script_shebang(EXE)),
        # pip replaces the whole line, the arguments of the placeholder are dropped
        (b'#!python -u\nprint(1)\n', script_shebang(EXE) + b'print(1)\n'),
        # pip matches the prefix, "#!python3" is a placeholder for it as well
        (b'#!python3\nprint(1)\n', script_shebang(EXE) + b'print(1)\n'),
        # The scripts of another shell are not the placeholder of PEP 427
        (b'#!/bin/sh\nexec python "$@"\n', b'#!/bin/sh\nexec python "$@"\n'),
        # A python of the system is not the placeholder either
        (b'#!/usr/bin/env python\n', b'#!/usr/bin/env python\n'),
        (b'print(1)\n', b'print(1)\n'),
        (b'', b''),
    ])
    def test_fix_script(self, data, expected):
        """Only the "#!python" first line of a script is rewritten, the way pip does."""
        assert fix_script(data, self.EXE) == expected


class TestInit:
    def test_init_posix_path(self):
        """A posix path is kept as is, a trailing separator is stripped."""
        pip = SimplePip('python.exe', '/env/Lib/site-packages/')
        assert pip.python_executable == 'python.exe'
        assert pip.site_packages == '/env/Lib/site-packages'

    def test_init_python_required(self):
        """The environment is always the one of an interpreter."""
        with pytest.raises(ValueError, match='python_executable is required'):
            SimplePip('', '/env/Lib/site-packages')

    @pytest.mark.skipif(os.name != 'nt', reason='native path of Windows')
    def test_init_native_windows_path(self):
        """A native Windows path is normalized to the posix style of the project.

        uppath() of PathStr splits on "/" only, a site-packages left with
        the backslashes of the caller gives an empty prefix and breaks the
        install of a .data directory.
        """
        pip = SimplePip('python.exe', 'E:\\env\\Lib\\site-packages')
        assert pip.site_packages == 'E:/env/Lib/site-packages'
        assert pip.prefix == 'E:/env'

    def test_init_relative_path(self):
        """The install directory has to be absolute, it is not resolved against the cwd."""
        with pytest.raises(ValueError, match='is not an absolute path'):
            SimplePip('python.exe', 'env/Lib/site-packages')

    def test_init_derived_prefix_and_scheme(self):
        """The prefix and the scheme are derived from the layout of site-packages."""
        site = '/env/Lib/site-packages' if os.name == 'nt' else '/env/lib/python3.8/site-packages'
        pip = SimplePip('python.exe', site)
        assert pip.prefix == '/env'
        assert pip.scheme.data == '/env'
        assert pip.scheme.scripts == f'/env/{SCRIPTS_DIR}'

    def test_entry_scripts_singleton(self):
        """The installer holds one EntryScripts of its environment, built once."""
        site = '/env/Lib/site-packages' if os.name == 'nt' else '/env/lib/python3.8/site-packages'
        pip = SimplePip('python.exe', site, platform='win-amd64', pointer_size=8,
                        version_info=(3, 8))
        scripts = pip.entry_scripts
        assert scripts is pip.entry_scripts
        assert scripts.python_executable == 'python.exe'
        assert scripts.scripts_dir == f'/env/{SCRIPTS_DIR}'
        assert scripts.site_packages == site
        assert scripts.platform == 'win-amd64'
        assert scripts.pointer_size == 8
        assert scripts.version_info == (3, 8)

    def test_init_prefix_default(self):
        """Without a prefix, it is derived from the layout of site-packages."""
        site = '/env/Lib/site-packages' if os.name == 'nt' else '/env/lib/python3.8/site-packages'
        assert SimplePip('python.exe', site).prefix == '/env'


class TestFromPython:
    @staticmethod
    def patch_probe(monkeypatch, stdout):
        """
        Patch the output of the probe running the target python.

        Returns:
            list[list[str]]: Commands the probe ran, in order
        """
        calls = []

        def run_cmd(cmd, **kwargs):
            calls.append(list(cmd))
            return CmdlineResultStr(cmd=list(cmd), returncode=0, stdout=stdout)

        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.run_cmd', run_cmd)
        return calls

    def test_from_python(self, monkeypatch):
        """The site-packages of the probe is the environment, the random output is ignored."""
        self.patch_probe(monkeypatch, (
            'random output of the user command line environment\r\n'
            + probe_line(site_packages=f'/env/{SITE_BRANCH_REL}', cache_tag='cpython-38').replace(
                '\n', '\r\n')
        ))
        pip = SimplePip.from_python('python.exe')
        assert pip.site_packages == f'/env/{SITE_BRANCH_REL}'
        assert pip.prefix == '/env'
        assert pip.python_executable == 'python.exe'
        assert pip.cache_tag == 'cpython-38'

    @staticmethod
    def forbid_probe(monkeypatch):
        """Fail the test if from_current() reads the environment by a probe process."""
        def run_cmd(cmd, **kwargs):
            raise AssertionError(f'from_current() must not probe a subprocess: {cmd}')

        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.run_cmd', run_cmd)

    def test_from_current(self, monkeypatch):
        """The environment of the running interpreter is read in process."""
        self.forbid_probe(monkeypatch)
        pip = SimplePip.from_current()
        assert pip.python_executable == sys.executable
        assert str(pip.site_packages).endswith(('site-packages', 'dist-packages'))
        assert pip.prefix == PathStr.new(sys.prefix)
        assert pip.cache_tag == sys.implementation.cache_tag

    def test_python_probe_from_current(self, monkeypatch):
        """PythonProbe.from_current() reads the environment of this interpreter in process."""
        self.forbid_probe(monkeypatch)
        probe = PythonProbe.from_current()
        assert probe.python_executable == sys.executable
        assert str(probe.site_packages).endswith(('site-packages', 'dist-packages'))
        assert probe.prefix == PathStr.new(sys.prefix)
        assert probe.cache_tag == sys.implementation.cache_tag

    def test_probe_script_is_run_by_the_target(self, monkeypatch):
        """from_python() starts probe_env.py with the interpreter of the target."""
        calls = self.patch_probe(
            monkeypatch, probe_line(site_packages='/x/site-packages', cache_tag='cpython-38'))
        assert probe_python('python.exe') == {
            'site_packages': '/x/site-packages', 'cache_tag': 'cpython-38'}
        assert calls[0] == ['python.exe', '-I', probe_env.__file__]

    def test_from_python_cache_tag_missing(self, monkeypatch):
        """An environment without a cache tag can not compile the installation."""
        self.patch_probe(monkeypatch, probe_line(site_packages=f'/env/{SITE_BRANCH_REL}'))
        with pytest.raises(ValueError, match='Failed to get cache tag'):
            SimplePip.from_python('python.exe')

    def test_from_python_dist_packages(self, monkeypatch):
        """Debian based distributions name the directory dist-packages."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', False)
        self.patch_probe(monkeypatch, probe_line(
            site_packages='/usr/lib/python3/dist-packages', cache_tag='cpython-38'))
        pip = SimplePip.from_python('python3')
        assert pip.site_packages == '/usr/lib/python3/dist-packages'
        assert pip.prefix == '/usr'

    @pytest.mark.skipif(os.name != 'nt', reason='native path of Windows')
    def test_from_python_windows_path(self, monkeypatch):
        """The separators of the probe output are normalized to the posix style."""
        self.patch_probe(monkeypatch, probe_line(
            site_packages='E:\\env\\Lib\\site-packages', cache_tag='cpython-38'))
        pip = SimplePip.from_python('python.exe')
        assert pip.site_packages == 'E:/env/Lib/site-packages'
        assert pip.prefix == 'E:/env'

    def test_from_python_no_site_packages(self, monkeypatch):
        """An interpreter that reports no site-packages directory is refused."""
        self.patch_probe(monkeypatch, probe_line(site_packages='', cache_tag='cpython-38'))
        with pytest.raises(ValueError, match='Failed to get sitepackage'):
            SimplePip.from_python('python.exe')

    def test_from_python_invalid_json(self, monkeypatch):
        """Truncated output of the probe."""
        self.patch_probe(monkeypatch, f'{probe_env.TAG} {{"site_packages": "\n')
        with pytest.raises(ValueError, match='Invalid probe return'):
            SimplePip.from_python('python.exe')

    def test_from_python_invalid_output(self, monkeypatch):
        """An output that is not the json object the probe prints."""
        self.patch_probe(monkeypatch, f'{probe_env.TAG} ["/env/lib/python3.8/site-packages"]\n')
        with pytest.raises(ValueError, match='Invalid probe return'):
            SimplePip.from_python('python.exe')

    def test_from_python_no_output(self, monkeypatch):
        """An output without a line of the probe is refused."""
        self.patch_probe(monkeypatch, 'sitecustomize loaded\n')
        with pytest.raises(ValueError, match='Failed to probe'):
            SimplePip.from_python('python.exe')

    def test_from_python_unrunnable(self, monkeypatch):
        """An interpreter that can not be run."""
        def run_cmd(cmd, **kwargs):
            raise CmdlineError(msg='Command not found: not_exists.exe', cmd=list(cmd))

        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.run_cmd', run_cmd)
        with pytest.raises(ValueError, match='Failed to probe not_exists.exe'):
            SimplePip.from_python('not_exists.exe')


class TestScheme:
    def test_scheme(self):
        """The paths of the scheme are the paths of the environment, posix style."""
        scheme = Scheme(
            purelib='/env/Lib/site-packages', platlib='/env/Lib/site-packages',
            scripts='/env/Scripts', data='/env', include='/env/Include',
        )
        assert scheme.purelib == '/env/Lib/site-packages'
        assert repr(scheme) == (
            '<Scheme purelib=/env/Lib/site-packages platlib=/env/Lib/site-packages '
            'scripts=/env/Scripts data=/env include=/env/Include>')

    def test_scheme_dir_of(self):
        """The categories of the .data directory of a wheel, PEP 427."""
        scheme = Scheme(
            purelib='/env/Lib/site-packages', platlib='/env/Lib64/site-packages',
            scripts='/env/Scripts', data='/env', include='/env/Include',
        )
        assert scheme.dir_of('purelib', 'demo') == '/env/Lib/site-packages'
        assert scheme.dir_of('platlib', 'demo') == '/env/Lib64/site-packages'
        assert scheme.dir_of('scripts', 'demo') == '/env/Scripts'
        assert scheme.dir_of('data', 'demo') == '/env'
        # The headers of a distribution go to their own directory, like pip
        assert scheme.dir_of('headers', 'demo') == '/env/Include/demo'

    @pytest.mark.parametrize("layout, site_rel, expected", [
        ('nt', '/env/Lib/site-packages', {
            'purelib': '/env/Lib/site-packages', 'platlib': '/env/Lib/site-packages',
            'scripts': '/env/Scripts', 'data': '/env', 'include': '/env/Include'}),
        ('posix', '/env/lib/python3.8/site-packages', {
            'purelib': '/env/lib/python3.8/site-packages', 'platlib': '/env/lib/python3.8/site-packages',
            'scripts': '/env/bin', 'data': '/env', 'include': '/env/include/python3.8'}),
    ])
    def test_scheme_from_layout(self, monkeypatch, layout, site_rel, expected):
        """The fallback derives the default scheme from the layout of site-packages."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', layout == 'nt')
        scheme = Scheme.from_layout(site_rel)
        assert {
            'purelib': scheme.purelib, 'platlib': scheme.platlib,
            'scripts': scheme.scripts, 'data': scheme.data, 'include': scheme.include,
        } == expected

    def test_scheme_from_layout_lib64(self, monkeypatch):
        """A lib64 site-packages is the platform directory, the pure one is lib."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', False)
        scheme = Scheme.from_layout('/env/lib64/python3.8/site-packages')
        assert scheme.purelib == '/env/lib/python3.8/site-packages'
        assert scheme.platlib == '/env/lib64/python3.8/site-packages'
        assert scheme.scripts == '/env/bin'

    def test_scheme_from_layout_lib64_companion(self, fs, monkeypatch):
        """A lib layout with a lib64 companion installs the platform packages there."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', False)
        fs.create_dir(abs_path(fs, '/env/lib64/python3.8/site-packages'))
        scheme = Scheme.from_layout(abs_path(fs, '/env/lib/python3.8/site-packages'))
        assert scheme.purelib == abs_path(fs, '/env/lib/python3.8/site-packages')
        assert scheme.platlib == abs_path(fs, '/env/lib64/python3.8/site-packages')

    def test_scheme_from_layout_venv_include(self, fs, monkeypatch):
        """A virtual environment keeps its headers below include/site."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', False)
        fs.create_dir(abs_path(fs, '/env/include/site'))
        scheme = Scheme.from_layout(abs_path(fs, '/env/lib/python3.8/site-packages'))
        assert scheme.include == abs_path(fs, '/env/include/site/python3.8')


class TestDistInfoLookup:
    def test_dist_info(self, fs):
        """The .dist-info directories of the environment are listed."""
        site = site_packages(fs)
        create_dist(fs, {'demo/__init__.py': b''})
        create_dist(fs, {'other/__init__.py': b''}, name='other', version='2.0')
        pip = SimplePip('python.exe', site)
        assert {str(name): str(folder) for name, folder in pip.dist_info.items()} == {
            'demo': f'{site}/demo-1.0.dist-info',
            'other': f'{site}/other-2.0.dist-info',
        }

    def test_dist_info_ignores_others(self, fs):
        """Directories that are not a .dist-info, and .dist-info without a name."""
        site = site_packages(fs)
        create_dist(fs, {'demo/__init__.py': b''})
        fs.create_file(f'{site}/not_a_dist/file.py', contents=b'')
        fs.create_file(f'{site}/broken.dist-info/file.py', contents=b'')
        assert list(SimplePip('python.exe', site).dist_info) == ['demo']

    @pytest.mark.parametrize("name", ['demo', 'Demo', 'DEMO'])
    def test_get_dist_info(self, fs, name):
        """The lookup is case insensitive."""
        site = site_packages(fs)
        create_dist(fs, {'demo/__init__.py': b''})
        assert SimplePip('python.exe', site).get_dist_info(name) == f'{site}/demo-1.0.dist-info'

    @pytest.mark.parametrize("name", ['my-pkg', 'my_pkg', 'my.pkg', 'My.Pkg'])
    def test_get_dist_info_normalized(self, fs, name):
        """PEP 427 replaces "-" and "." with "_" in the name of the .dist-info."""
        site = site_packages(fs)
        create_dist(fs, {'my_pkg/__init__.py': b''}, name='my_pkg')
        assert SimplePip('python.exe', site).get_dist_info(name) == f'{site}/my_pkg-1.0.dist-info'

    def test_get_dist_info_missing(self, fs):
        """An environment without the package."""
        assert SimplePip('python.exe', site_packages(fs)).get_dist_info('demo') is None


class TestInstall:
    def test_install(self, fs, pyc_compile):
        """Every file of the wheel is installed, with the INSTALLER and the RECORD of pip."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo/core.py': b'def run():\n    return 1\n',
        })
        SimplePip(site).install(wheel)
        assert list_files(site) == [
            'demo-1.0.dist-info/INSTALLER',
            'demo-1.0.dist-info/METADATA',
            'demo-1.0.dist-info/RECORD',
            'demo-1.0.dist-info/WHEEL',
            'demo-1.0.dist-info/top_level.txt',
            'demo/__init__.py',
            pyc_path('demo/__init__.py'),
            pyc_path('demo/core.py'),
            'demo/core.py',
        ]
        with open(f'{site}/demo-1.0.dist-info/INSTALLER', 'rb') as f:
            assert f.read() == b'pip\n'

    def test_install_with_a_pycache_prefix(self, fs, pyc_compile, monkeypatch):
        """The bytecode is compiled in the installation, sys.pycache_prefix moves the pycs of python only."""
        monkeypatch.setattr(sys, 'pycache_prefix', '/pycache')
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b'a = 1\n'})
        SimplePip(site).install(wheel)
        pyc = pyc_path('demo/__init__.py')
        assert pyc in list_files(site)
        # A row of a RECORD is relative to site-packages, no row may escape it
        assert [path for path, _, _ in read_record(site)] == [
            'demo/__init__.py',
            pyc,
            'demo-1.0.dist-info/INSTALLER',
            'demo-1.0.dist-info/METADATA',
            'demo-1.0.dist-info/RECORD',
            'demo-1.0.dist-info/WHEEL',
            'demo-1.0.dist-info/top_level.txt',
        ]

    def test_install_record(self, fs, pyc_compile):
        """The RECORD lists the files, the checksum of the content and the size of the file."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b'a = 1\n'})
        SimplePip(site).install(wheel)
        rows = read_record(site)
        assert [path for path, _, _ in rows] == [
            'demo/__init__.py',
            pyc_path('demo/__init__.py'),
            'demo-1.0.dist-info/INSTALLER',
            'demo-1.0.dist-info/METADATA',
            'demo-1.0.dist-info/RECORD',
            'demo-1.0.dist-info/WHEEL',
            'demo-1.0.dist-info/top_level.txt',
        ]
        assert ('demo/__init__.py', 'sha256=y3i9ihf3t1H-DUZjNm3LwlcgQDPvfd1ksfKWlXO1suI', '6') in rows
        assert (pyc_path('demo/__init__.py'), '', '') in rows
        assert ('demo-1.0.dist-info/INSTALLER', 'sha256=zuuue4knoyJ-UwPPXg8fezS7VCrXJQrAP7zeNuwvFQg', '4') in rows
        assert ('demo-1.0.dist-info/RECORD', '', '') in rows
        # The checksums of the RECORD are the checksums of the installed files
        for path, sha256, size in rows:
            with open(f'{site}/{path}', 'rb') as f:
                content = f.read()
            if sha256:
                assert sha256 == sha256_record(content)
            if size:
                assert size == str(len(content))

    def test_install_record_bytes(self, fs, pyc_compile):
        """The bytes of the RECORD of an installation, the .pyc rows are the only dynamic ones."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            # No .py file, so no .pyc is compiled at install time
            'demo/data.json': b'{"a": 1}\n',
            'demo-1.0.dist-info/METADATA': b'Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n',
            'demo-1.0.dist-info/WHEEL': b'Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\n',
            'demo-1.0.dist-info/top_level.txt': b'demo\n',
        })
        SimplePip(site).install(wheel)
        with open(f'{site}/demo-1.0.dist-info/RECORD', 'rb') as f:
            assert f.read() == b"""\
demo/data.json,sha256=6MYo7cmWjvDGaPVOC6JjazVQM1frGsoN3IKK6s5DL2c,9
demo-1.0.dist-info/INSTALLER,sha256=zuuue4knoyJ-UwPPXg8fezS7VCrXJQrAP7zeNuwvFQg,4
demo-1.0.dist-info/METADATA,sha256=NKonpgZPlYtBt4GiF_KQ_Qq1-WUeK25Kzas0G3uTwwU,46
demo-1.0.dist-info/RECORD,,
demo-1.0.dist-info/WHEEL,sha256=SheWtM-HUEnwmto_Cq52y9Tg9AiYd4hdXN1bxkX9qNg,57
demo-1.0.dist-info/top_level.txt,sha256=65wmuu5H8Z5Jk6d7ypNtD_CeNVqC09t5vxVOv_GoBgQ,5
"""

    def test_install_empty_file(self, fs, pyc_compile):
        """An empty file is recorded with the checksum of the empty content."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/empty.py': b''})
        SimplePip(site).install(wheel)
        assert os.path.getsize(f'{site}/demo/empty.py') == 0
        assert ('demo/empty.py', 'sha256=47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU', '0') in read_record(site)

    def test_install_reinstall(self, fs, pyc_compile):
        """The installation replaces the previous one, the files of it are removed."""
        site = site_packages(fs)
        old = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo/old.py': b'a = 2\n',
        })
        new = build_wheel('/w/demo-2.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo/new.py': b'a = 3\n',
        }, version='2.0')
        pip = SimplePip(site)
        pip.install(old)
        pip.install(new)
        assert list_files(site) == [
            'demo-2.0.dist-info/INSTALLER',
            'demo-2.0.dist-info/METADATA',
            'demo-2.0.dist-info/RECORD',
            'demo-2.0.dist-info/WHEEL',
            'demo-2.0.dist-info/top_level.txt',
            'demo/__init__.py',
            pyc_path('demo/__init__.py'),
            pyc_path('demo/new.py'),
            'demo/new.py',
        ]

    def test_install_keeps_other_distribution(self, fs, pyc_compile):
        """The files of an other distribution of the environment are not removed."""
        site = site_packages(fs)
        create_dist(fs, {'shared/other.py': b'a = 1\n'}, name='nsb')
        wheel = build_wheel('/w/nsa-1.0-py3-none-any.whl', {'shared/nsa.py': b'a = 2\n'}, name='nsa')
        SimplePip(site).install(wheel)
        assert 'shared/other.py' in list_files(site)
        assert 'shared/nsa.py' in list_files(site)
        assert 'nsb-1.0.dist-info/RECORD' in list_files(site)

    def test_install_entry_points(self, fs, pyc_compile, monkeypatch):
        """The console and gui scripts declared by entry_points.txt are generated."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', False)
        site = abs_path(fs, '/env/lib/python3.8/site-packages')
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'def main():\n    return 0\n',
            'demo-1.0.dist-info/entry_points.txt': (
                b'[console_scripts]\ndemo-tool = demo:main\n\n'
                b'[gui_scripts]\ndemo-gui = demo:main\n'
            ),
        })
        SimplePip(site, platform='linux-x86_64').install(wheel)

        shebang = b'#!python.exe\n'
        text = EntryScripts.script_text('demo:main').encode('utf-8')
        rows = dict(
            (path, (sha256, size)) for path, sha256, size in read_record(site))
        for name in ('demo-tool', 'demo-gui'):
            target = abs_path(fs, f'/env/bin/{name}')
            with open(target, 'rb') as f:
                assert f.read() == shebang + text
            assert os.stat(target).st_mode & 0o111 == 0o111
            assert rows[record_rel(site, target)] == (
                sha256_record(shebang + text), str(len(shebang + text)))

    def test_install_entry_points_windows(self, fs, pyc_compile, monkeypatch):
        """A script of Windows is the launcher of distlib, the shebang and a zip."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', True)
        calls = []

        def read_launcher(folders, name):
            calls.append(name)
            return b'MZ-launcher'

        monkeypatch.setattr('alasio.deploy.simple_pip.entry_scripts.read_launcher', read_launcher)
        site = abs_path(fs, '/env/Lib/site-packages')
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'def main():\n    return 0\n',
            'demo-1.0.dist-info/entry_points.txt': (
                b'[console_scripts]\ndemo-tool = demo:main\n\n'
                b'[gui_scripts]\ndemo-gui = demo:main\n'
            ),
        })
        SimplePip(site, platform='win-amd64', pointer_size=8).install(wheel)

        # The console launcher is read for the console script, the windowed one
        # for the gui script
        assert calls == ['t64.exe', 'w64.exe']
        text = EntryScripts.script_text('demo:main').encode('utf-8')
        for name, executable in (('demo-tool', 'python.exe'), ('demo-gui', 'pythonw.exe')):
            target = abs_path(fs, f'/env/Scripts/{name}.exe')
            with open(target, 'rb') as f:
                data = f.read()
            # The shebang is terminated by the separator of the environment,
            # the one of Windows, whatever the host running the test is
            head = b'MZ-launcher' + f'#!{executable}\n'.encode() + b'\r\n'
            assert data.startswith(head)
            with zipfile.ZipFile(io.BytesIO(data[len(head):])) as zf:
                assert zf.namelist() == ['__main__.py']
                assert zf.read('__main__.py') == text
            assert (record_rel(site, target), sha256_record(data), str(len(data))) in read_record(site)

    def test_install_entry_points_wrapper_dropped(self, fs, pyc_compile, monkeypatch):
        """The .data/scripts file of a declared entry point is replaced by the script."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', False)
        site = abs_path(fs, '/env/lib/python3.8/site-packages')
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'def main():\n    return 0\n',
            'demo-1.0.data/scripts/demo-tool': b'#!python\nprint("wrapper")\n',
            'demo-1.0.data/scripts/other-tool': b'#!python\nprint("other")\n',
            'demo-1.0.dist-info/entry_points.txt': (
                b'[console_scripts]\ndemo-tool = demo:main\n'
            ),
        })
        SimplePip(site, platform='linux-x86_64').install(wheel)

        with open(abs_path(fs, '/env/bin/demo-tool'), 'rb') as f:
            assert f.read() == b'#!python.exe\n' + EntryScripts.script_text('demo:main').encode('utf-8')
        # The script that wraps no entry point is installed as it is, only its
        # shebang is rewritten for the target interpreter
        with open(abs_path(fs, '/env/bin/other-tool'), 'rb') as f:
            assert f.read() == script_shebang(TARGET_PYTHON) + b'print("other")\n'

    def test_install_entry_points_no_launcher(self, fs, pyc_compile, monkeypatch):
        """An environment without the launcher of distlib installs the files, without a script."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', True)
        monkeypatch.setattr(
            'alasio.deploy.simple_pip.entry_scripts.read_launcher', lambda *args, **kwargs: None)
        site = abs_path(fs, '/env/Lib/site-packages')
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo-1.0.dist-info/entry_points.txt': b'[console_scripts]\ndemo-tool = demo:main\n',
        })
        with logger.mock_capture_writer() as capture:
            SimplePip(site, platform='win-amd64', pointer_size=8).install(wheel)
        assert capture.fd.any_contains(
            f'Failed to generate 1 entry point scripts: the launcher of distlib "t64.exe" '
            f'is not in {site}')
        assert not os.path.exists(abs_path(fs, '/env/Scripts/demo-tool.exe'))
        assert 'demo/__init__.py' in list_files(site)

    def test_install_entry_points_not_utf8(self, fs, pyc_compile):
        """An entry_points.txt that can not be decoded refuses the wheel, like pip.

        pip refuses the whole wheel (read_text of its WheelDistribution raises
        UnsupportedWheel): the commands of the distribution can not be read,
        and an installation that silently drops them is worse than a refusal.
        """
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo-1.0.dist-info/entry_points.txt': b'[console_scripts]\ndemo-tool = demo:main\n\xff\n',
        })
        with pytest.raises(ValueError, match='entry_points.txt is not UTF-8'):
            SimplePip(site).install(wheel)
        assert list_files(abs_path(fs, '/env')) == []

    def test_install_executable(self, fs, pyc_compile):
        """The executable permission of a member is kept, pip does the same."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo-1.0.data/scripts/demo-tool': b'#!python\n',
            'demo-1.0.data/scripts/demo.conf': b'answer = 42\n',
        }, executable=['demo-1.0.data/scripts/demo-tool'])
        SimplePip(site).install(wheel)
        assert os.stat(abs_path(fs, f'/env/{SCRIPTS_DIR}/demo-tool')).st_mode & 0o111 == 0o111
        assert os.stat(abs_path(fs, f'/env/{SCRIPTS_DIR}/demo.conf')).st_mode & 0o111 == 0

    def test_install_script_shebang(self, fs, pyc_compile):
        """The "#!python" of a script of .data/scripts names the target interpreter."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo-1.0.data/scripts/demo-tool': b'#!python\nprint(1)\n',
        })
        SimplePip(site).install(wheel)
        content = script_shebang(TARGET_PYTHON) + b'print(1)\n'
        with open(abs_path(fs, f'/env/{SCRIPTS_DIR}/demo-tool'), 'rb') as f:
            assert f.read() == content
        # The RECORD holds the checksum of the rewritten file, not of the member
        assert (
            outside(f'{SCRIPTS_DIR}/demo-tool'),
            sha256_record(content),
            str(len(content)),
        ) in read_record(site)

    def test_install_script_shebang_only_scripts(self, fs, pyc_compile):
        """Only the files of .data/scripts are rewritten, the other categories are kept."""
        site = site_packages(fs)
        content = b'#!python\nprint(1)\n'
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/tool': content,
            'demo-1.0.data/data/share/demo/tool': content,
        })
        SimplePip(site).install(wheel)
        for path in [f'{site}/demo/tool', abs_path(fs, '/env/share/demo/tool')]:
            with open(path, 'rb') as f:
                assert f.read() == content

    def test_install_script_shebang_other(self, fs, pyc_compile):
        """A script that does not carry the placeholder is installed as it is."""
        site = site_packages(fs)
        content = b'#!/bin/sh\nexec python "$@"\n'
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo-1.0.data/scripts/demo-tool': content,
        })
        SimplePip(site).install(wheel)
        with open(abs_path(fs, f'/env/{SCRIPTS_DIR}/demo-tool'), 'rb') as f:
            assert f.read() == content
        assert (
            outside(f'{SCRIPTS_DIR}/demo-tool'),
            sha256_record(content),
            str(len(content)),
        ) in read_record(site)

    @pytest.mark.parametrize("layout, site_rel, category, member, target_rel, record_rel", [
        # Windows layout: <prefix>/Lib/site-packages
        ('nt', '/env/Lib/site-packages', 'purelib', 'demo/x.py',
         '/env/Lib/site-packages/demo/x.py', 'demo/x.py'),
        ('nt', '/env/Lib/site-packages', 'platlib', 'demo/x.py',
         '/env/Lib/site-packages/demo/x.py', 'demo/x.py'),
        ('nt', '/env/Lib/site-packages', 'scripts', 'demo-tool',
         '/env/Scripts/demo-tool', '../../Scripts/demo-tool'),
        ('nt', '/env/Lib/site-packages', 'data', 'share/demo/data.txt',
         '/env/share/demo/data.txt', '../../share/demo/data.txt'),
        ('nt', '/env/Lib/site-packages', 'headers', 'demo.h',
         '/env/Include/demo/demo.h', '../../Include/demo/demo.h'),
        # POSIX layout: <prefix>/lib/python3.8/site-packages
        ('posix', '/env/lib/python3.8/site-packages', 'purelib', 'demo/x.py',
         '/env/lib/python3.8/site-packages/demo/x.py', 'demo/x.py'),
        ('posix', '/env/lib/python3.8/site-packages', 'platlib', 'demo/x.py',
         '/env/lib/python3.8/site-packages/demo/x.py', 'demo/x.py'),
        ('posix', '/env/lib/python3.8/site-packages', 'scripts', 'demo-tool',
         '/env/bin/demo-tool', '../../../bin/demo-tool'),
        ('posix', '/env/lib/python3.8/site-packages', 'data', 'share/demo/data.txt',
         '/env/share/demo/data.txt', '../../../share/demo/data.txt'),
        ('posix', '/env/lib/python3.8/site-packages', 'headers', 'demo.h',
         '/env/include/python3.8/demo/demo.h', '../../../include/python3.8/demo/demo.h'),
    ])
    def test_install_data_categories(self, fs, pyc_compile, monkeypatch, layout, site_rel, category,
                                     member, target_rel, record_rel, ):
        """The .data directories are installed to the locations of the scheme of pip."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', layout == 'nt')
        site = abs_path(fs, site_rel)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            f'demo-1.0.data/{category}/{member}': b'demo data\n',
        })
        SimplePip(site).install(wheel)
        target = abs_path(fs, target_rel)
        assert os.path.isfile(target)
        with open(target, 'rb') as f:
            assert f.read() == b'demo data\n'
        assert (record_rel, sha256_record(b'demo data\n'), '10') in read_record(site)

    def test_install_data_unknown_category(self, fs, pyc_compile):
        """A .data directory that is not an install scheme key is rejected, like pip."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo-1.0.data/site-packages/demo/x.py': b'a = 1\n',
        })
        with pytest.raises(ValueError, match='unsupported .data directory "site-packages"'):
            SimplePip(site).install(wheel)
        assert list_files(site) == []

    def test_install_data_folder_of_other_dist(self, fs, pyc_compile):
        """A .data directory is recognized by its suffix, not by the name of the wheel.

        pip maps every top-level directory whose name ends with ".data" to the
        install scheme (is_data_scheme_path), a wheel may carry a directory
        named after another distribution, e.g. built by an older setuptools.
        """
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'other-1.0.data/scripts/demo-tool': b'print(1)\n',
            'other-1.0.data/data/share/demo/data.txt': b'demo data\n',
        })
        SimplePip(site).install(wheel)
        for path in [f'/env/{SCRIPTS_DIR}/demo-tool', '/env/share/demo/data.txt']:
            assert os.path.isfile(abs_path(fs, path)), path
        assert (
            outside(f'{SCRIPTS_DIR}/demo-tool'),
            sha256_record(b'print(1)\n'),
            '9',
        ) in read_record(site)
        assert (
            outside('share/demo/data.txt'),
            sha256_record(b'demo data\n'),
            '10',
        ) in read_record(site)
        # No member is left under the .data directory of the wheel
        assert list_files(site) == [
            'demo-1.0.dist-info/INSTALLER',
            'demo-1.0.dist-info/METADATA',
            'demo-1.0.dist-info/RECORD',
            'demo-1.0.dist-info/WHEEL',
            'demo-1.0.dist-info/top_level.txt',
        ]
        assert list_folders(abs_path(fs, '/env')) == sorted(site_branch() + [
            f'{SITE_BRANCH_REL}/demo-1.0.dist-info', SCRIPTS_DIR, 'share', 'share/demo'])

    @pytest.mark.parametrize("member", ['demo-1.0.data', 'demo-1.0.data/scripts'])
    def test_install_data_member_without_subpath(self, fs, pyc_compile, member):
        """A .data member without the scheme key or the path below it is rejected, like pip."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {member: b'a = 1\n'})
        with pytest.raises(ValueError, match='unexpected .data member'):
            SimplePip(site).install(wheel)
        assert list_files(abs_path(fs, '/env')) == []

    @pytest.mark.parametrize("member", ['../evil.py', '/evil.py', 'demo/../../evil.py'])
    def test_install_rejects_traversal(self, fs, pyc_compile, member):
        """A wheel member outside of the install directory is rejected."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {member: b'evil\n'})
        with pytest.raises(ValueError, match='outside of the install directory'):
            SimplePip(site).install(wheel)
        assert list_files(abs_path(fs, '/env')) == []
        # The member is not written to any of the directories it could escape to
        for path in ['/evil.py', '/env/evil.py', '/env/Lib/evil.py', '/env/Lib/site-packages/evil.py']:
            assert not os.path.exists(abs_path(fs, path)), path

    def test_install_rejects_traversal_data(self, fs, pyc_compile):
        """A .data member escaping its scheme directory is rejected."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/1.0.data/scripts/../../evil.py'.replace('demo/1.0', 'demo-1.0'): b'evil\n',
        })
        with pytest.raises(ValueError, match='outside of the install directory'):
            SimplePip(site).install(wheel)
        assert list_files(abs_path(fs, '/env')) == []

    def test_install_wheel_without_dist_info(self, fs, pyc_compile):
        """PEP 427 requires the .dist-info directory."""
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b''}, dist_info=False)
        with pytest.raises(ValueError, match='expected 1 .dist-info directory, got 0'):
            SimplePip(site_packages(fs)).install(wheel)

    def test_install_wheel_with_two_dist_info(self, fs, pyc_compile):
        """PEP 427 requires a single .dist-info directory."""
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'',
            'other-1.0.dist-info/METADATA': b'Metadata-Version: 2.1\n',
        })
        with pytest.raises(ValueError, match='expected 1 .dist-info directory, got 2'):
            SimplePip(site_packages(fs)).install(wheel)

    def test_install_wheel_without_metadata(self, fs, pyc_compile):
        """PEP 427 requires the METADATA of the .dist-info."""
        fs.create_dir('/w')
        wheel = '/w/demo-1.0-py3-none-any.whl'
        with zipfile.ZipFile(wheel, 'w') as zf:
            zf.writestr('demo-1.0.dist-info/WHEEL', b'Wheel-Version: 1.0\n')
        with pytest.raises(ValueError, match='missing .dist-info/METADATA'):
            SimplePip(site_packages(fs)).install(wheel)

    def test_install_wheel_with_invalid_dist_info(self, fs, pyc_compile):
        """The .dist-info directory is named "<name>-<version>.dist-info"."""
        fs.create_dir('/w')
        wheel = '/w/demo-1.0-py3-none-any.whl'
        with zipfile.ZipFile(wheel, 'w') as zf:
            zf.writestr('demo.dist-info/METADATA', b'Metadata-Version: 2.1\n')
        with pytest.raises(ValueError, match='invalid .dist-info directory "demo.dist-info"'):
            SimplePip(site_packages(fs)).install(wheel)

    def test_install_not_a_zip(self, fs, pyc_compile):
        """A file that is not a zip file."""
        fs.create_file('/w/demo-1.0-py3-none-any.whl', contents=b'not a zip file')
        with pytest.raises(zipfile.BadZipFile):
            SimplePip(site_packages(fs)).install('/w/demo-1.0-py3-none-any.whl')

    def test_install_missing_wheel(self, fs, pyc_compile):
        """A wheel that does not exist."""
        with pytest.raises(FileNotFoundError):
            SimplePip(site_packages(fs)).install('/w/demo-1.0-py3-none-any.whl')

    def test_entry_scripts_cache_cleared_before_planning(self, fs, pyc_compile):
        """An installation never plans with entry scripts read before it started."""
        site = site_packages(fs)
        pip = SimplePip(site)
        cached = pip.entry_scripts
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b''}, dist_info=False)
        with pytest.raises(ValueError, match='expected 1 .dist-info directory'):
            pip.install(wheel)
        assert pip.entry_scripts is not cached

    def test_entry_scripts_cache_cleared_after_install(self, fs, pyc_compile):
        """The entry scripts of the environment are rebuilt after an installation."""
        site = site_packages(fs)
        pip = SimplePip(site)
        cached = pip.entry_scripts
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b'a = 1\n'})
        pip.install(wheel)
        assert pip.entry_scripts is not cached
        # The rebuilt instance is cached again for the next installation
        assert pip.entry_scripts is pip.entry_scripts

    def test_entry_scripts_launcher_found_after_install(self, fs, pyc_compile, monkeypatch):
        """A launcher the environment gains with an installation is read again."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', True)
        site = abs_path(fs, '/env/Lib/site-packages')
        pip = SimplePip(site, platform='win-amd64', pointer_size=8)
        # Nothing provides a launcher before the installation, the answer is cached
        assert pip.entry_scripts.launchers == {
            'console_scripts': None, 'gui_scripts': None,
        }
        # A wheel ships the copy of distlib pip vendors, pip's own wheel does
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'pip/_vendor/distlib/t64.exe': b'launcher-t',
            'pip/_vendor/distlib/w64.exe': b'launcher-w',
            'demo/__init__.py': b'a = 1\n',
        })
        pip.install(wheel)
        assert pip.entry_scripts.launchers == {
            'console_scripts': b'launcher-t', 'gui_scripts': b'launcher-w',
        }

    def test_entry_scripts_cache_cleared_after_uninstall(self, fs, pyc_compile):
        """The entry scripts of the environment are rebuilt after an uninstallation."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b'a = 1\n'})
        pip = SimplePip(site)
        pip.install(wheel)
        cached = pip.entry_scripts
        assert pip.uninstall('demo') is True
        assert pip.entry_scripts is not cached

    def test_entry_scripts_cache_kept_when_nothing_removed(self, fs):
        """An uninstallation of a package that is not installed changes nothing."""
        site = site_packages(fs)
        pip = SimplePip('python.exe', site)
        cached = pip.entry_scripts
        assert pip.uninstall('demo') is False
        assert pip.entry_scripts is cached

    def test_uninstall(self, fs, pyc_compile):
        """Uninstalling removes every installed file, the summary of it is logged."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo-1.0.data/data/share/demo/data.txt': b'demo data\n',
        })
        pip = SimplePip(site)
        pip.install(wheel)
        with logger.mock_capture_writer() as capture:
            assert pip.uninstall('demo') is True
        assert [(log['l'], log['m']) for log in capture.backend.logs] == [
            ('INFO', 'Uninstalled demo: 8 files, 5 folders removed'),
        ]
        assert list_files(abs_path(fs, '/env')) == []
        assert list_folders(site) == []

    def test_uninstall_missing_package(self, fs):
        """Uninstalling a package that is not installed logs nothing."""
        site = site_packages(fs)
        with logger.mock_capture_writer() as capture:
            assert SimplePip('python.exe', site).uninstall('demo') is False
        assert capture.backend.logs == []

    def test_uninstall_prefix(self, fs, pyc_compile):
        """The prefix derived from site-packages bounds the directories an uninstall removes."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo-1.0.data/data/share/demo/data.txt': b'demo data\n',
        })
        SimplePip(site).install(wheel)
        assert os.path.isfile(abs_path(fs, '/env/share/demo/data.txt'))
        pip = SimplePip(site)
        assert pip.prefix == abs_path(fs, '/env')
        assert pip.uninstall('demo') is True
        # The files are removed, the directories emptied under the prefix as well
        assert list_files(abs_path(fs, '/env')) == []
        assert list_folders(abs_path(fs, '/env')) == site_branch()

    def test_uninstall_removes_generated_scripts(self, fs, pyc_compile, monkeypatch):
        """The scripts generated for the entry points are recorded, an uninstall removes them."""
        monkeypatch.setattr('alasio.deploy.simple_pip.python_probe.WINDOWS', False)
        site = abs_path(fs, '/env/lib/python3.8/site-packages')
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'def main():\n    return 0\n',
            'demo-1.0.dist-info/entry_points.txt': b'[console_scripts]\ndemo-tool = demo:main\n',
        })
        SimplePip(site, platform='linux-x86_64').install(wheel)
        assert os.path.isfile(abs_path(fs, '/env/bin/demo-tool'))
        assert SimplePip(site, platform='linux-x86_64').uninstall('demo') is True
        assert list_files(abs_path(fs, '/env')) == []
        # The scripts directory is emptied and removed, only the branch of
        # site-packages stays
        assert list_folders(abs_path(fs, '/env')) == [
            'lib',
            'lib/python3.8',
            'lib/python3.8/site-packages',
        ]

    def test_uninstall_removes_bytecode_not_in_record(self, fs, pyc_compile):
        """A .pyc the RECORD does not list is removed with its source, like pip does."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b'a = 1\n'})
        SimplePip(site).install(wheel)
        pyc = f'{site}/demo/__pycache__/__init__.{TARGET_CACHE_TAG}.pyc'
        assert os.path.isfile(pyc)
        # The bytecode a target interpreter compiles at the first import of a
        # source the installation left uncompiled is not part of the RECORD
        rows = [row for row in read_record(site) if not row[0].endswith('.pyc')]
        PathStr.new(f'{site}/demo-1.0.dist-info/RECORD').file_write(
            ''.join(','.join(row) + '\n' for row in rows).encode('utf-8'))
        assert SimplePip(site).uninstall('demo') is True
        assert list_files(site) == []
        assert list_folders(site) == []

    def test_uninstall_removes_bytecode_of_other_interpreter(self, fs, pyc_compile):
        """The bytecode of another cache tag is stale once its source is gone, it is removed."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b'a = 1\n'})
        SimplePip(site).install(wheel)
        fs.create_file(f'{site}/demo/__pycache__/__init__.cpython-27.pyc', contents=b'')
        assert SimplePip(site).uninstall('demo') is True
        assert list_files(site) == []
        assert list_folders(site) == []


class TestInstallInvalidWheel:
    """
    A refused wheel leaves the installed version untouched.

    The wheel is validated as a whole before the previous installation is
    removed: an invalid member used to abort the installation after the
    uninstallation, which removed the distribution from the environment.
    """

    @staticmethod
    def install_current(fs):
        """
        Install demo 1.0, the version an invalid wheel must not remove.

        Args:
            fs (FakeFilesystem): Active fake filesystem

        Returns:
            tuple[str, list[str]]: Path of site-packages, and the files of
                the environment after the installation
        """
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo/old.py': b'a = 2\n',
        })
        SimplePip(site).install(wheel)
        return site, list_files(abs_path(fs, '/env'))

    def test_unknown_data_category(self, fs, pyc_compile):
        """A .data directory that is not an install scheme key."""
        site, installed = self.install_current(fs)
        wheel = build_wheel('/w/demo-2.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 3\n',
            'demo-2.0.data/nope/x.py': b'x\n',
        }, version='2.0')
        with pytest.raises(ValueError, match='unsupported .data directory "nope"'):
            SimplePip(site).install(wheel)
        assert list_files(abs_path(fs, '/env')) == installed
        assert SimplePip(site).get_dist_info('demo') == f'{site}/demo-1.0.dist-info'
        with open(f'{site}/demo/__init__.py', 'rb') as f:
            assert f.read() == b'a = 1\n'

    @pytest.mark.parametrize("member", ['demo-2.0.data', 'demo-2.0.data/scripts'])
    def test_data_member_without_subpath(self, fs, pyc_compile, member):
        """A malformed .data member is refused before the old version is removed."""
        site, installed = self.install_current(fs)
        wheel = build_wheel('/w/demo-2.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 3\n',
            member: b'x\n',
        }, version='2.0')
        with pytest.raises(ValueError, match='unexpected .data member'):
            SimplePip(site).install(wheel)
        assert list_files(abs_path(fs, '/env')) == installed
        assert SimplePip(site).get_dist_info('demo') == f'{site}/demo-1.0.dist-info'

    @pytest.mark.parametrize("member", ['../evil.py', '/evil.py', 'demo/../../evil.py'])
    def test_traversal_member(self, fs, pyc_compile, member):
        """A member outside of the install directory."""
        site, installed = self.install_current(fs)
        wheel = build_wheel('/w/demo-2.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 3\n',
            member: b'evil\n',
        }, version='2.0')
        with pytest.raises(ValueError, match='outside of the install directory'):
            SimplePip(site).install(wheel)
        assert list_files(abs_path(fs, '/env')) == installed
        # The member is not written to any of the directories it could escape to
        for path in ['/evil.py', '/env/evil.py', '/env/Lib/evil.py', '/env/Lib/site-packages/evil.py']:
            assert not os.path.exists(abs_path(fs, path)), path

    def test_entry_points_not_utf8(self, fs, pyc_compile):
        """A non UTF-8 entry_points.txt is refused before the old version is removed."""
        site, installed = self.install_current(fs)
        wheel = build_wheel('/w/demo-2.0-py3-none-any.whl', {
            'demo-2.0.dist-info/entry_points.txt': b'[console_scripts]\ndemo = demo:main\n\xff\n',
        }, version='2.0')
        with pytest.raises(ValueError, match='entry_points.txt is not UTF-8'):
            SimplePip(site).install(wheel)
        assert list_files(abs_path(fs, '/env')) == installed
        assert SimplePip(site).get_dist_info('demo') == f'{site}/demo-1.0.dist-info'

    def test_entry_point_invalid_name(self, fs, pyc_compile):
        """An entry point name that is not a file name changes nothing."""
        site, installed = self.install_current(fs)
        wheel = build_wheel('/w/demo-2.0-py3-none-any.whl', {
            'demo-2.0.dist-info/entry_points.txt': b'[console_scripts]\n../evil = demo:main\n',
        }, version='2.0')
        with pytest.raises(ValueError, match='Filename should not contain character: "/"'):
            SimplePip(site).install(wheel)
        assert list_files(abs_path(fs, '/env')) == installed
        assert SimplePip(site).get_dist_info('demo') == f'{site}/demo-1.0.dist-info'

    def test_entry_point_without_callable(self, fs, pyc_compile):
        """An entry point without a callable changes nothing."""
        site, installed = self.install_current(fs)
        wheel = build_wheel('/w/demo-2.0-py3-none-any.whl', {
            'demo-2.0.dist-info/entry_points.txt': b'[console_scripts]\ndemo-tool = demo.cli\n',
        }, version='2.0')
        with pytest.raises(ValueError, match='expected "module:callable"'):
            SimplePip(site).install(wheel)
        assert list_files(abs_path(fs, '/env')) == installed


class TestPipConformance:
    """
    The installation has to be usable by pip.

    pip removes the files of the RECORD of a distribution and refuses to
    uninstall a distribution without one, see uninstallation_paths() and
    UninstallMissingRecord in pip/_internal/req/req_uninstall.py.
    """

    def test_record_covers_every_file(self, fs, pyc_compile):
        """Every installed file is recorded, so pip removes all of them."""
        site = site_packages(fs)
        env = abs_path(fs, '/env')
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo/sub/core.py': b'b = 2\n',
            'demo-1.0.data/scripts/demo-tool': b'#!python\n',
            'demo-1.0.data/data/share/demo/data.txt': b'demo data\n',
        })
        SimplePip(site).install(wheel)

        rows = read_record(site)
        recorded = {path for path, _, _ in rows}
        installed = set(list_files(env))
        # The paths of the RECORD are relative to site-packages, the files
        # installed outside of it are joined to their real location
        resolved = {
            to_posix(os.path.relpath(os.path.join(site, path), env))
            for path in recorded
        }
        assert resolved == installed
        assert sorted(recorded - set(list_files(site))) == sorted([
            outside(f'{SCRIPTS_DIR}/demo-tool'),
            outside('share/demo/data.txt'),
        ])

    def test_record_paths_are_relative(self, fs, pyc_compile):
        """PEP 376 requires the paths of a RECORD to be relative to site-packages."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo-1.0.data/scripts/demo-tool': b'#!python\n',
        })
        SimplePip(site).install(wheel)
        for path, _, _ in read_record(site):
            assert not os.path.isabs(path)
            assert not path.startswith('/')
            assert ':' not in path

    def test_record_checksum_format(self, fs, pyc_compile):
        """The checksums are "sha256=<urlsafe base64 without padding>", PEP 427."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b'a = 1\n'})
        SimplePip(site).install(wheel)
        checksum = re.compile(r'^sha256=[A-Za-z0-9_-]+$')
        sizes = 0
        for path, sha256, size in read_record(site):
            if sha256:
                assert checksum.match(sha256), path
            else:
                # Only the files that can not be checked, e.g. a .pyc, have no checksum
                assert path.endswith('.pyc') or path.endswith('RECORD'), path
            if size:
                sizes += 1
                assert size.isdigit(), path
        assert sizes > 0

    def test_uninstall_removes_everything_installed(self, fs, pyc_compile):
        """Uninstalling removes every file of the RECORD, like pip."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo/sub/core.py': b'b = 2\n',
            'demo-1.0.data/scripts/demo-tool': b'#!python\n',
        })
        pip = SimplePip(site)
        pip.install(wheel)
        assert pip.uninstall('demo') is True
        assert list_files(abs_path(fs, '/env')) == []

    def test_dist_info_written_like_pip(self, fs, pyc_compile):
        """The files pip writes in the .dist-info of an installation."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b'a = 1\n'})
        SimplePip(site).install(wheel)
        assert list_files(f'{site}/demo-1.0.dist-info') == [
            'INSTALLER',
            'METADATA',
            'RECORD',
            'WHEEL',
            'top_level.txt',
        ]
        dist = DistInfo(f'{site}/demo-1.0.dist-info')
        # The RECORD lists the distribution itself as well
        assert 'demo-1.0.dist-info/RECORD' in dist.record_list


class TestInstallWithoutCacheTag:
    def test_refuses_install(self, fs):
        """Without the cache tag of the target the pyc files can not be named."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b'a = 1\n'})
        with pytest.raises(ValueError, match='No cache tag'):
            SimplePip('python.exe', site).install(wheel)
        assert list_files(site) == []


class TestInstallCompile:
    @staticmethod
    def patch_batch(monkeypatch, failures=None, writes=True):
        """
        Capture the batch of the installation and answer a compile result.

        Args:
            monkeypatch (MonkeyPatch): Active pytest fixture
            failures (list[list] | None): [dfile, reason] of the files that
                do not compile, their pyc is not written. Defaults to []
            writes (bool): True to write a dummy .pyc file per compiled job,
                False to leave the installation without bytecode

        Returns:
            list[tuple[str, list[list[str]]]]: (python, jobs) of every call
        """
        calls = []
        failed = {path for path, _ in (failures or [])}

        def run_compile_batch(python_executable, jobs, **kwargs):
            calls.append((python_executable, jobs))
            compiled = []
            for source, cfile, dfile, pyc in jobs:
                if dfile in failed:
                    continue
                if writes:
                    directory = os.path.dirname(cfile)
                    if directory:
                        os.makedirs(directory, exist_ok=True)
                    with open(cfile, 'wb') as f:
                        f.write(b'\x00' * 16)
                compiled.append(pyc)
            return {'compiled': compiled, 'failures': failures or []}

        monkeypatch.setattr(
            'alasio.deploy.simple_pip.pip_install.run_compile_batch', run_compile_batch)
        return calls

    def test_pyc_of_the_target_interpreter(self, fs, monkeypatch):
        """The pyc files are named after the cache tag of the target."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/__init__.py': b'a = 1\n',
            'demo/core.py': b'def run():\n    return 1\n',
        })
        calls = self.patch_batch(monkeypatch)
        SimplePip('D:/target/python.exe', site, cache_tag='cpython-311').install(wheel)
        # The whole list of the installation, compiled by one process
        assert len(calls) == 1
        python_executable, jobs = calls[0]
        assert python_executable == 'D:/target/python.exe'
        assert jobs == [
            [f'{site}/demo/__init__.py', f'{site}/demo/__pycache__/__init__.cpython-311.pyc',
             'demo/__init__.py', 'demo/__pycache__/__init__.cpython-311.pyc'],
            [f'{site}/demo/core.py', f'{site}/demo/__pycache__/core.cpython-311.pyc',
             'demo/core.py', 'demo/__pycache__/core.cpython-311.pyc'],
        ]
        rows = read_record(site)
        assert ('demo/__pycache__/__init__.cpython-311.pyc', '', '') in rows
        assert ('demo/__pycache__/core.cpython-311.pyc', '', '') in rows
        assert 'demo/__pycache__/__init__.cpython-311.pyc' in list_files(site)
        assert 'demo/__pycache__/core.cpython-311.pyc' in list_files(site)

    def test_compile_failure_is_not_recorded(self, fs, monkeypatch):
        """A file that does not compile stays without pyc, the install continues."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {
            'demo/good.py': b'a = 1\n',
            'demo/bad.py': b'def run(\n',
        })
        self.patch_batch(
            monkeypatch, failures=[['demo/bad.py', 'PyCompileError: invalid syntax']])
        with logger.mock_capture_writer() as capture:
            SimplePip('D:/target/python.exe', site, cache_tag='cpython-311').install(wheel)
        assert ('WARNING', 'Failed to compile demo/bad.py: PyCompileError: invalid syntax') in [
            (log['l'], log['m']) for log in capture.backend.logs
        ]
        rows = {path for path, _, _ in read_record(site)}
        assert 'demo/__pycache__/good.cpython-311.pyc' in rows
        assert 'demo/__pycache__/bad.cpython-311.pyc' not in rows
        assert 'demo/bad.py' in rows

    def test_target_interpreter_failure(self, fs, monkeypatch):
        """A target that can not compile leaves the installation without bytecode."""
        site = site_packages(fs)
        wheel = build_wheel('/w/demo-1.0-py3-none-any.whl', {'demo/__init__.py': b'a = 1\n'})

        def run_compile_batch(python_executable, jobs, **kwargs):
            raise ValueError(f'Failed to compile with {python_executable}: exit code 1')

        monkeypatch.setattr(
            'alasio.deploy.simple_pip.pip_install.run_compile_batch', run_compile_batch)
        with logger.mock_capture_writer() as capture:
            SimplePip('D:/target/python.exe', site, cache_tag='cpython-311').install(wheel)
        assert (
            'WARNING',
            'Failed to compile 1 py files: Failed to compile with D:/target/python.exe: exit code 1',
        ) in [(log['l'], log['m']) for log in capture.backend.logs]
        assert 'demo/__init__.py' in list_files(site)
        assert 'demo-1.0.dist-info/RECORD' in list_files(site)
        assert not [path for path, _, _ in read_record(site) if path.endswith('.pyc')]


class TestParseCompileOutput:
    def test_answer(self):
        """The tagged json line is the answer of the compile program."""
        assert parse_compile_output(
            compile_line(
                compiled=['__pycache__/a.cpython-311.pyc'],
                failures=[['b.py', 'PyCompileError: bad']]),
            'python.exe',
        ) == {
            'compiled': ['__pycache__/a.cpython-311.pyc'],
            'failures': [['b.py', 'PyCompileError: bad']],
        }

    def test_output_noise_is_ignored(self):
        """The command line environment of the target may print output of its own."""
        output = (
            'sitecustomize loaded\r\n'
            + compile_line(
                compiled=['__pycache__/a.cpython-311.pyc'],
                failures=[]).replace('\n', '\r\n')
        )
        assert parse_compile_output(output, 'python.exe') == {
            'compiled': ['__pycache__/a.cpython-311.pyc'],
            'failures': [],
        }

    @pytest.mark.parametrize('output, match', [
        # No line of the compile program at all
        ('', 'No compile output'),
        ('sitecustomize loaded\n', 'No compile output'),
        # The tag, but not the json object of the program
        (f'{entry.TAG}\n', 'Invalid compile output'),
        (f'{entry.TAG} {{"compiled": "\n', 'Invalid compile output'),
        (f'{entry.TAG} []\n', 'Invalid compile output'),
        # The object of another shape
        (compile_line(compiled=[2], failures=[]), 'Invalid compile output'),
        (compile_line(compiled=[''], failures=[]), 'Invalid compile output'),
        (compile_line(compiled=[], failures=[[0]]), 'Invalid compile output'),
        (compile_line(compiled=[], failures=[[0, 'x']]), 'Invalid compile output'),
        (f'{entry.TAG} {{"compiled": ["a.pyc"]}}\n', 'Invalid compile output'),
    ])
    def test_invalid_output(self, output, match):
        """An output that is not the tagged result of the compile is refused."""
        with pytest.raises(ValueError, match=match):
            parse_compile_output(output, 'python.exe')


class TestRunCompileBatch:
    @staticmethod
    def patch_run_cmd(monkeypatch, stdout='', error=None):
        """Patch the command runner of the runner module, capture the calls."""
        calls = []

        def run_cmd(cmd, **kwargs):
            calls.append((list(cmd), kwargs))
            if error is not None:
                raise error
            return CmdlineResultStr(cmd=list(cmd), returncode=0, stdout=stdout)

        monkeypatch.setattr('alasio.deploy.simple_pip.compile.runner.run_cmd', run_cmd)
        return calls

    JOBS = [
        ['/env/py/a.py', '/env/py/__pycache__/a.cpython-311.pyc', 'a.py',
         '__pycache__/a.cpython-311.pyc'],
        ['/env/py/b.py', '/env/py/__pycache__/b.cpython-311.pyc', 'b.py',
         '__pycache__/b.cpython-311.pyc'],
    ]

    def test_one_process_for_the_whole_batch(self, monkeypatch):
        """The job list is handed over as one document to one process."""
        calls = self.patch_run_cmd(
            monkeypatch,
            compile_line(
                compiled=['__pycache__/a.cpython-311.pyc', '__pycache__/b.cpython-311.pyc'],
                failures=[]))
        result = run_compile_batch('D:/target/python.exe', self.JOBS)
        assert result == {
            'compiled': ['__pycache__/a.cpython-311.pyc', '__pycache__/b.cpython-311.pyc'],
            'failures': [],
        }
        cmd, kwargs = calls[0]
        assert cmd == ['D:/target/python.exe', '-I', entry.__file__]
        assert kwargs['timeout'] == runner.COMPILE_TIMEOUT
        assert json.loads(kwargs['input']) == {
            'optimize': sys.flags.optimize, 'files': self.JOBS,
        }

    def test_unrunnable_target(self, monkeypatch):
        """A target interpreter that can not be run."""
        self.patch_run_cmd(monkeypatch, error=CmdlineError(
            msg='Command not found: not_exists.exe', cmd=['not_exists.exe']))
        with pytest.raises(ValueError, match='Failed to compile with not_exists.exe'):
            run_compile_batch('not_exists.exe', self.JOBS)


class TestCompileEntry:
    @staticmethod
    def patch_compile(monkeypatch, fail=()):
        """Patch py_compile, the module compile_files imports, capture the calls."""
        calls = []

        def compile_stub(source, cfile=None, dfile=None, doraise=False, quiet=0, optimize=0):
            calls.append((source, cfile, dfile, optimize))
            if source in fail:
                raise SyntaxError('invalid syntax')

        # The script imports py_compile inside compile_files, so the patch is
        # applied to the module itself, not to an attribute of the script.
        monkeypatch.setattr(py_compile, 'compile', compile_stub)
        return calls

    def test_entry_is_a_file(self):
        """The compile program is a file of the package, not a string on the command line."""
        assert PathStr.new(entry.__file__).isfile()

    def test_py_compile_is_imported_locally(self):
        """py_compile is imported by compile_files, not when the program is imported."""
        assert not hasattr(entry, 'py_compile')

    def test_the_reader_owns_the_call(self):
        """The timeout and the tag of the call live in the compile package, not in pip_install."""
        assert runner.COMPILE_TIMEOUT == 600
        assert not hasattr(runner, 'TAG')
        assert not hasattr(pip_install_module, 'TAG')
        assert not hasattr(pip_install_module, 'COMPILE_TIMEOUT')

    def test_compile_files(self, monkeypatch):
        """A file that does not compile is a failure of that file only."""
        calls = self.patch_compile(monkeypatch, fail=('/py/bad.py',))
        result = entry.compile_files({'optimize': 1, 'files': [
            ['/py/a.py', '/py/__pycache__/a.cpython-38.opt-1.pyc', 'a.py',
             '__pycache__/a.cpython-38.opt-1.pyc'],
            ['/py/bad.py', '/py/__pycache__/bad.cpython-38.opt-1.pyc', 'bad.py',
             '__pycache__/bad.cpython-38.opt-1.pyc'],
        ]})
        assert result == {
            'compiled': ['__pycache__/a.cpython-38.opt-1.pyc'],
            'failures': [['bad.py', 'SyntaxError: invalid syntax']],
        }
        assert calls == [
            ('/py/a.py', '/py/__pycache__/a.cpython-38.opt-1.pyc', 'a.py', 1),
            ('/py/bad.py', '/py/__pycache__/bad.cpython-38.opt-1.pyc', 'bad.py', 1),
        ]

    def test_invalid_job(self, monkeypatch):
        """A job that does not hold the four paths of a file is refused."""
        self.patch_compile(monkeypatch)
        with pytest.raises(ValueError, match='Invalid job'):
            entry.compile_files({'optimize': 0, 'files': [
                ['/py/a.py', '/py/__pycache__/a.pyc', 'a.py'],
            ]})

    def test_main(self, monkeypatch):
        """The result is one json line on stdout."""
        self.patch_compile(monkeypatch)
        payload = {'optimize': 0, 'files': [
            ['/py/a.py', '/py/__pycache__/a.pyc', 'a.py', '__pycache__/a.pyc'],
        ]}

        class Stdin:
            buffer = io.BytesIO(json.dumps(payload).encode('utf-8'))

        out = io.StringIO()
        monkeypatch.setattr(entry.sys, 'stdin', Stdin())
        monkeypatch.setattr(entry.sys, 'stdout', out)
        assert entry.main() == 0
        assert out.getvalue() == (
            f'{entry.TAG} {{"compiled": ["__pycache__/a.pyc"], "failures": []}}\n')


class TestCommandLine:
    def test_unreadable_environment(self, monkeypatch):
        """A target that can not be read ends the command, no install is started."""
        def from_current(cls):
            raise ValueError('Failed to get sitepackage from python.exe')

        monkeypatch.setattr(sys, 'argv', ['pip_install', '/w/demo-1.0-py3-none-any.whl'])
        monkeypatch.setattr(SimplePip, 'from_current', classmethod(from_current))
        with pytest.raises(SystemExit) as e:
            main()
        assert e.value.code == 2
