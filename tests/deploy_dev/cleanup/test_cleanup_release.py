"""
Tests for the release cleanup (alasio/deploy_dev/cleanup/release.py) and its
command line entry (alasio/deploy_dev/cleanup/cli.py):

- ``cleanup_electron_locales``, the electron locale packs kept for the GUI
  languages;
- ``cleanup_electron``, the electron build cleaned with them.
"""
import os

import pytest

from alasio.config.entry.mod_entry import ModEntry
from alasio.deploy_dev.cleanup import FolderRoot
from alasio.deploy_dev.cleanup.cli import main
from alasio.deploy_dev.cleanup.release import (
    cleanup, cleanup_electron, cleanup_electron_locales, cleanup_python_packages, probe_python_version, report_missing
)
from alasio.ext.path import PathStr
from alasio.testing.filesystem import fs  # noqa: F401

# Root of the tests, an electron folder look-alike
ELECTRON = '/webapp'

# Locale packs of a real electron 22 distribution (a selection): a language
# translated as a whole has no region in its name, a language with several
# translations has one
PAKS = (
    'af.pak',
    'en-GB.pak',
    'en-US.pak',
    'es-419.pak',
    'es.pak',
    'ja.pak',
    'ko.pak',
    'zh-CN.pak',
    'zh-TW.pak',
)

# Doc files of the electron build, none of them is read at runtime
DOCS = ('LICENSE.electron.txt', 'LICENSES.chromium.html')

# Locale packs the languages of the library resolve to, the aliases included
LIBRARY_PAKS = ['en-US.pak', 'es.pak', 'ja.pak', 'zh-CN.pak', 'zh-TW.pak']


def create_electron(fake, paks=PAKS):
    """
    Create the folder layout of an electron build.

    Args:
        fake (FakeFilesystem): Active fake filesystem
        paks (tuple[str, ...]): Names of the locale packs to create
    """
    for pak in paks:
        fake.create_file(f'{ELECTRON}/locales/{pak}', contents=b'')
    for doc in DOCS:
        fake.create_file(f'{ELECTRON}/{doc}', contents=b'')


def kept_paks(fake):
    """
    Locale packs of the electron build that survived the cleanup.

    Args:
        fake (FakeFilesystem): Active fake filesystem

    Returns:
        list[str]: Sorted names of the pack files left in the locales folder
    """
    return sorted(os.listdir(f'{ELECTRON}/locales'))


class TestCleanupElectronLocales:
    @pytest.mark.parametrize('gui_language, kept', [
        # every language translated as a whole ships without a region
        ({'en-US': None}, ['en-US.pak']),
        ({'zh-CN': None}, ['zh-CN.pak']),
        ({'ja-JP': None}, ['ja.pak']),
        ({'es-ES': None}, ['es.pak']),
        # a language with several translations keeps its own region only
        ({'zh-TW': None}, ['zh-TW.pak']),
        # the tags of the frontend, both regional and whole
        (
            {'en-US': None, 'zh-CN': None, 'ja-JP': None, 'zh-TW': None, 'es-ES': None},
            LIBRARY_PAKS,
        ),
        # a pack that is not needed by a declared language is removed
        ({'en-US': None, 'zh-CN': None}, ['en-US.pak', 'zh-CN.pak']),
    ])
    def test_keeps_the_packs_of_the_gui_language(self, fs, gui_language, kept):
        """A declared language keeps its pack, its alias and nothing else."""
        create_electron(fs)
        cleanup_electron_locales(PathStr.new(ELECTRON), gui_language)
        assert kept_paks(fs) == kept

    def test_keeps_the_packs_of_the_library_by_default(self, fs):
        """Without a declared language, the languages of the library are kept."""
        create_electron(fs)
        cleanup_electron_locales(PathStr.new(ELECTRON))
        assert kept_paks(fs) == LIBRARY_PAKS

    def test_default_is_the_language_of_the_library(self):
        """The default set is the one the library declares, not a copy."""
        assert dict(ModEntry.alasio.gui_language) == {
            'zh-CN': None,
            'en-US': None,
            'ja-JP': None,
            'zh-TW': None,
            'es-ES': None,
        }

    def test_silent_when_every_language_is_served(self, fs, capsys):
        """A cleanup that keeps every declared language reports no missing pack."""
        create_electron(fs)
        cleanup_electron_locales(PathStr.new(ELECTRON), {'en-US': None, 'ja-JP': None})
        assert 'MISSING' not in capsys.readouterr().out

    def test_reports_a_language_without_pack(self, fs, capsys):
        """A GUI language the build cannot serve is reported, not silently dropped."""
        create_electron(fs, paks=('en-US.pak',))
        cleanup_electron_locales(PathStr.new(ELECTRON), {'en-US': None, 'ja-JP': None})
        out = capsys.readouterr().out
        assert 'MISSING locale pack of ja-JP' in out

    def test_empty_locales_reports_the_languages(self, fs, capsys):
        """An electron build without any locale pack cannot serve a language."""
        fs.create_dir(f'{ELECTRON}/locales')
        cleanup_electron_locales(PathStr.new(ELECTRON), {'en-US': None, 'ja-JP': None})
        out = capsys.readouterr().out
        assert 'MISSING locale pack of en-US, ja-JP' in out

    def test_missing_folder_is_ignored(self, fs, capsys):
        """A folder that is not an electron build has nothing to clean."""
        cleanup_electron_locales(PathStr.new('/missing'))
        assert not os.path.exists('/missing')
        assert capsys.readouterr().out == ''

    def test_folder_without_locales_is_ignored(self, fs, capsys):
        """A release that ships the shell only at its root has no toolkit/WebApp."""
        fs.create_dir(ELECTRON)
        cleanup_electron_locales(PathStr.new(ELECTRON))
        assert capsys.readouterr().out == ''


class TestCleanupElectron:
    def test_removes_the_doc_files(self, fs):
        """The licenses of the electron build are removed."""
        create_electron(fs)
        cleanup_electron(PathStr.new(ELECTRON))
        for doc in DOCS:
            assert not os.path.exists(f'{ELECTRON}/{doc}')

    def test_cleans_the_locales(self, fs):
        """The locale packs are pruned by the language the caller declares."""
        create_electron(fs)
        cleanup_electron(PathStr.new(ELECTRON), {'ja-JP': None})
        assert kept_paks(fs) == ['ja.pak']

    def test_cleans_the_locales_of_the_library_by_default(self, fs):
        """An electron build cleaned without a language keeps the library ones."""
        create_electron(fs)
        cleanup_electron(PathStr.new(ELECTRON))
        assert kept_paks(fs) == LIBRARY_PAKS

    def test_missing_folder_is_ignored(self, fs, capsys):
        """A folder that is not an electron build has nothing to clean."""
        cleanup_electron(PathStr.new('/missing'))
        assert not os.path.exists('/missing')
        assert capsys.readouterr().out == ''


SITE = '/site'

# Files of the site-packages tree of the tests: installed distributions with
# their test suites and documentation, and an unregistered package that only
# the generic rules touch
SITE_FILES = (
    'LICENSE.txt',
    'README.rst',
    'h11/__init__.py',
    'h11/tests/__init__.py',
    'h11/tests/test_a.py',
    'h11-0.14.0.dist-info/METADATA',
    'numpy/__init__.py',
    'numpy/testing/__init__.py',
    'numpy/testing/_private/utils.py',
    'numpy/testing/tests/test_utils.py',
    'numpy/tests/test_public_api.py',
    'numpy/core/__init__.py',
    'numpy/core/tests/test_multiarray.py',
    'numpy/conftest.py',
    'numpy/doc/__init__.py',
    'numpy-1.24.3.dist-info/METADATA',
    'unregistered/__init__.py',
    'unregistered/tests/test_kept.py',
    'unregistered/Cargo.pyx',
    'unregistered/README.rst',
)


def create_site_files(fake, files=SITE_FILES):
    """
    Create the site-packages tree of the tests.

    Args:
        fake (FakeFilesystem): Active fake filesystem
        files (Iterable[str]): Paths relative to the site-packages root
    """
    for path in files:
        fake.create_file(f'{SITE}/{path}', contents=b'')


class TestCleanupPythonPackages:
    """cleanup_python_packages applies the rules of the installed distributions."""

    def test_cleans_the_installed_distributions(self, fs):
        create_site_files(fs)
        cleaner = cleanup_python_packages(PathStr.new(SITE))
        assert isinstance(cleaner, FolderRoot)
        for path in ('LICENSE.txt', 'README.rst', 'h11/tests', 'numpy/tests',
                     'numpy/testing/tests', 'numpy/core/tests', 'numpy/doc',
                     'numpy/conftest.py', 'unregistered/Cargo.pyx',
                     'unregistered/README.rst'):
            assert not os.path.exists(f'{SITE}/{path}')
        for path in ('h11/__init__.py', 'h11-0.14.0.dist-info/METADATA',
                     'numpy/__init__.py', 'numpy/testing/__init__.py',
                     'numpy/testing/_private/utils.py', 'numpy/core/__init__.py',
                     'numpy-1.24.3.dist-info/METADATA',
                     'unregistered/__init__.py', 'unregistered/tests/test_kept.py'):
            assert os.path.exists(f'{SITE}/{path}')
        assert cleaner.missing == []

    def test_does_not_run_the_rule_of_an_uninstalled_distribution(self, fs):
        create_site_files(fs, (
            'h11/__init__.py', 'h11/tests/test_a.py',
            'numpy/__init__.py', 'numpy/conftest.py',
        ))
        cleaner = cleanup_python_packages(PathStr.new(SITE))
        assert os.path.exists(f'{SITE}/h11/tests/test_a.py')
        assert os.path.exists(f'{SITE}/numpy/conftest.py')
        assert cleaner.missing == []

    def test_reports_the_missing_anchor_of_an_installed_distribution(self, fs):
        create_site_files(fs, ('numpy/__init__.py', 'numpy-1.24.3.dist-info/METADATA'))
        cleaner = cleanup_python_packages(PathStr.new(SITE))
        assert cleaner.missing == [
            f'{SITE}/numpy/testing/__init__.py',
            f'{SITE}/numpy/testing/_private/utils.py',
        ]


class TestReportMissing:
    """The missing report keeps the exact format of the release build block."""

    def test_no_missing_prints_nothing(self, capsys):
        report_missing([])
        assert capsys.readouterr().out == ''

    def test_reports_the_missing_block(self, capsys):
        report_missing(['/site/a.py', '/site/b.py'])
        assert capsys.readouterr().out == (
            '=' * 72 + '\n'
            'MISSING files that are imported at runtime, the release may fail:\n'
            'MISSING /site/a.py\n'
            'MISSING /site/b.py\n'
            + '=' * 72 + '\n'
        )


class TestProbePythonVersion:
    """The version of the bundled python is read by the python probe."""

    def test_reads_the_version_of_the_windows_executable(self, fs, monkeypatch):
        fs.create_file('/toolkit/python.exe', contents=b'')
        calls = []

        def fake_probe(executable):
            calls.append(executable)
            return {'version_info': [3, 8]}

        monkeypatch.setattr('alasio.deploy_dev.cleanup.release.probe_python', fake_probe)
        assert probe_python_version(PathStr.new('/toolkit')) == '3.8'
        assert calls == [str(PathStr.new('/toolkit') / 'python.exe')]

    def test_reads_the_version_of_the_posix_executable(self, fs, monkeypatch):
        fs.create_file('/toolkit/python', contents=b'')
        calls = []

        def fake_probe(executable):
            calls.append(executable)
            return {'version_info': [3, 13]}

        monkeypatch.setattr('alasio.deploy_dev.cleanup.release.probe_python', fake_probe)
        assert probe_python_version(PathStr.new('/toolkit')) == '3.13'
        assert calls == [str(PathStr.new('/toolkit') / 'python')]

    def test_a_toolkit_without_the_executable_returns_empty(self, fs, monkeypatch):
        def fake_probe(executable):
            raise AssertionError('the probe must not run')

        monkeypatch.setattr('alasio.deploy_dev.cleanup.release.probe_python', fake_probe)
        assert probe_python_version(PathStr.new('/missing-toolkit')) == ''


RELEASE = '/release'


class TestCleanupRelease:
    """The release cleanup wires the stdlib and site-packages rules together."""

    def test_cleans_the_stdlib_and_the_site_packages(self, fs):
        files = (
            'toolkit/Lib/os.py',
            'toolkit/Lib/ensurepip/__init__.py',
            'toolkit/Lib/turtledemo/__main__.py',
            'toolkit/Lib/idlelib/idle.py',
            'toolkit/Lib/idlelib/idle_test/test_a.py',
            'toolkit/Lib/idlelib/README.txt',
            'toolkit/Lib/README.rst',
            'toolkit/Lib/site-packages/README.rst',
            'toolkit/Lib/site-packages/h11/__init__.py',
            'toolkit/Lib/site-packages/h11/tests/test_a.py',
            'toolkit/Lib/site-packages/h11-0.14.0.dist-info/METADATA',
            'toolkit/tcl/tk8.6/tk.tcl',
            'toolkit/tcl/tk8.6/demos/foo.tcl',
            'toolkit/tcl/tix8.4.3/demos/foo.tcl',
            'toolkit/python38.dll',
        )
        for path in files:
            fs.create_file(f'{RELEASE}/{path}', contents=b'')
        cleanup(RELEASE)
        for path in ('toolkit/Lib/ensurepip', 'toolkit/Lib/turtledemo',
                     'toolkit/Lib/idlelib/idle_test', 'toolkit/Lib/idlelib/README.txt',
                     'toolkit/Lib/README.rst', 'toolkit/Lib/site-packages/README.rst',
                     'toolkit/Lib/site-packages/h11/tests',
                     'toolkit/tcl/tk8.6/demos', 'toolkit/tcl/tix8.4.3/demos'):
            assert not os.path.exists(f'{RELEASE}/{path}')
        for path in ('toolkit/Lib/os.py', 'toolkit/Lib/idlelib/idle.py',
                     'toolkit/Lib/site-packages/h11/__init__.py',
                     'toolkit/tcl/tk8.6/tk.tcl'):
            assert os.path.exists(f'{RELEASE}/{path}')


class TestCli:
    """The command line entry runs the release cleanup on --root."""

    def test_main_runs_cleanup_on_the_root(self, monkeypatch):
        calls = []
        monkeypatch.setattr('alasio.deploy_dev.cleanup.cli.cleanup', calls.append)
        main(['--root', '/release'])
        assert calls == ['/release']
