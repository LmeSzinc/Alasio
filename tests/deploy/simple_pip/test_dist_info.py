import csv
import os

import pytest

from alasio.deploy.simple_pip.dist_info import DistInfo
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy.simple_pip.conftest import (
    SCRIPTS_DIR, SITE_PACKAGES_REL, abs_path, create_dist, list_files, list_folders, outside, sha256_record,
    site_branch, site_packages
)

pytestmark = [
    pytest.mark.parallel,
]

# RECORD path of the script installed outside of site-packages
TOOL = outside(f'{SCRIPTS_DIR}/demo-tool')


class TestTopLevelList:
    def test_top_level_list(self, fs):
        """The import names of the distribution are read from top_level.txt."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b''})
        fs.create_file(f'{site}/demo-1.0.dist-info/top_level.txt', contents=b'demo\n')
        assert dist.top_level_list == ['demo']

    def test_top_level_list_missing(self, fs):
        """A distribution built by a backend not writing top_level.txt."""
        dist = create_dist(fs, {'demo/__init__.py': b''})
        assert dist.top_level_list == []

    def test_top_level_list_normalized(self, fs):
        """Blank lines and the backslashes of the rows are normalized."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b''})
        content = 'adodbapi\n\nwin32\\lib\\afxres\n'
        fs.create_file(f'{site}/demo-1.0.dist-info/top_level.txt', contents=content)
        assert dist.top_level_list == ['adodbapi', 'win32/lib/afxres']


class TestRecordList:
    def test_record_list(self, fs):
        """The RECORD of the distribution is read, the checksum is kept."""
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n'})
        entries = dist.record_list
        assert list(entries) == ['demo/__init__.py', 'demo-1.0.dist-info/METADATA', 'demo-1.0.dist-info/RECORD']
        assert (entries['demo/__init__.py'].sha256, entries['demo/__init__.py'].size) == (
            sha256_record(b'a = 1\n'), '6')

    def test_record_list_missing(self, fs):
        """A distribution without RECORD, pip refuses to uninstall it as well."""
        dist = create_dist(fs, {'demo/__init__.py': b''}, record=False)
        assert dist.record_list == {}

    def test_record_list_empty(self, fs):
        dist = create_dist(fs, {'demo/__init__.py': b''}, record=[])
        assert dist.record_list == {}

    def test_record_list_not_utf8(self, fs):
        """PEP 376 requires the RECORD to be UTF-8, the reader does not guess a code page."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n'}, record=False)
        fs.create_file(f'{site}/demo-1.0.dist-info/RECORD', contents=b'demo/\xff.py,sha256=abc,1\n')
        with pytest.raises(UnicodeDecodeError):
            dist.record_list

    def test_record_list_nul_byte(self, fs):
        """A RECORD holding a NUL byte is not a csv file of paths."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n'}, record=False)
        fs.create_file(f'{site}/demo-1.0.dist-info/RECORD', contents=b'demo/a\x00b.py,sha256=abc,1\n')
        with pytest.raises(csv.Error):
            dist.record_list


class TestResolvePath:
    def test_resolve_path(self, fs):
        """The paths of a RECORD are relative to site-packages, PEP 376."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b''})
        assert dist.resolve_path('demo/__init__.py') == f'{site}/demo/__init__.py'

    def test_resolve_path_outside_site_packages(self, fs):
        """A file installed outside of site-packages is recorded with a relative path."""
        dist = create_dist(fs, {'demo/__init__.py': b'', TOOL: b''})
        assert dist.resolve_path(TOOL) == abs_path(fs, f'/env/{SCRIPTS_DIR}/demo-tool')

    def test_resolve_path_windows_record(self, fs):
        """A RECORD written on Windows holds backslashes."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b''})
        assert dist.resolve_path('demo\\sub\\core.py') == f'{site}/demo/sub/core.py'


class TestRecordPaths:
    def test_record_paths(self, fs):
        """The recorded paths are resolved, the entries are not checked on disk."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n'}, record=[
            ('demo/__init__.py', sha256_record(b'a = 1\n'), '6'),
            ('demo/gone.py', sha256_record(b''), '0'),
            ('demo-1.0.dist-info/METADATA', sha256_record(b''), '0'),
            ('demo-1.0.dist-info/RECORD', '', ''),
        ])
        assert {str(path): str(file) for path, file in dist.record_paths.items()} == {
            'demo/__init__.py': f'{site}/demo/__init__.py',
            'demo/gone.py': f'{site}/demo/gone.py',
            'demo-1.0.dist-info/METADATA': f'{site}/demo-1.0.dist-info/METADATA',
            'demo-1.0.dist-info/RECORD': f'{site}/demo-1.0.dist-info/RECORD',
        }

    def test_record_paths_directory(self, fs):
        """A recorded path that is a directory on disk is resolved like a file."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/sub/core.py': b''}, record=[
            ('demo/sub', sha256_record(b''), '0'),
            ('demo/sub/core.py', sha256_record(b''), '0'),
        ])
        assert {str(path): str(file) for path, file in dist.record_paths.items()} == {
            'demo/sub': f'{site}/demo/sub',
            'demo/sub/core.py': f'{site}/demo/sub/core.py',
        }


class TestUninstallPaths:
    def test_uninstall_paths(self, fs):
        """The recorded files, then the bytecode next to their sources."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n', 'demo/core.py': b'b = 2\n'})
        fs.create_file(f'{site}/demo/__init__.pyc', contents=b'')
        fs.create_file(f'{site}/demo/core.pyo', contents=b'')
        assert [str(path) for path in dist.uninstall_paths] == [
            f'{site}/demo/__init__.py',
            f'{site}/demo/core.py',
            f'{site}/demo-1.0.dist-info/METADATA',
            f'{site}/demo-1.0.dist-info/RECORD',
            f'{site}/demo/__init__.pyc',
            f'{site}/demo/core.pyo',
        ]

    def test_uninstall_paths_any_cache_tag(self, fs):
        """The bytecode of every interpreter and optimization level is listed."""
        site = site_packages(fs)
        cache = f'{site}/demo/__pycache__'
        fs.create_file(f'{cache}/__init__.cpython-38.pyc', contents=b'')
        fs.create_file(f'{cache}/__init__.cpython-311.pyc', contents=b'')
        fs.create_file(f'{cache}/__init__.cpython-311.opt-1.pyc', contents=b'')
        # The bytecode of another source of the same folder does not belong
        # to the distribution, its source is not recorded here
        fs.create_file(f'{cache}/other.cpython-311.pyc', contents=b'')
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n'})
        assert [str(path) for path in dist.uninstall_paths] == [
            f'{site}/demo/__init__.py',
            f'{site}/demo-1.0.dist-info/METADATA',
            f'{site}/demo-1.0.dist-info/RECORD',
            f'{cache}/__init__.cpython-311.opt-1.pyc',
            f'{cache}/__init__.cpython-311.pyc',
            f'{cache}/__init__.cpython-38.pyc',
        ]

    def test_uninstall_paths_only_existing_and_sources(self, fs):
        """A bytecode path that does not exist, or belongs to a non-source, is not listed."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n', 'demo/data.txt': b'data\n'})
        assert [str(path) for path in dist.uninstall_paths] == [
            f'{site}/demo/__init__.py',
            f'{site}/demo/data.txt',
            f'{site}/demo-1.0.dist-info/METADATA',
            f'{site}/demo-1.0.dist-info/RECORD',
        ]

    def test_uninstall_paths_recorded_bytecode(self, fs):
        """A .pyc the RECORD lists is listed once, with the recorded files."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n'}, record=[
            ('demo/__init__.py', sha256_record(b'a = 1\n'), '6'),
            ('demo/__init__.pyc', sha256_record(b''), '0'),
            ('demo-1.0.dist-info/METADATA', sha256_record(b''), '0'),
            ('demo-1.0.dist-info/RECORD', '', ''),
        ])
        fs.create_file(f'{site}/demo/__init__.pyc', contents=b'')
        assert [str(path) for path in dist.uninstall_paths] == [
            f'{site}/demo/__init__.py',
            f'{site}/demo/__init__.pyc',
            f'{site}/demo-1.0.dist-info/METADATA',
            f'{site}/demo-1.0.dist-info/RECORD',
        ]

    def test_uninstall_paths_folder_listed_once(self, fs, monkeypatch):
        """A folder of sources is listed once, the bytecode is found in the listing."""
        site = site_packages(fs)
        dist = create_dist(fs, {
            'demo/__init__.py': b'a = 1\n',
            'demo/core.py': b'b = 2\n',
            'demo/sub/deep.py': b'c = 3\n',
        })
        fs.create_file(f'{site}/demo/__init__.pyc', contents=b'')
        fs.create_file(f'{site}/demo/__pycache__/core.cpython-311.pyc', contents=b'')
        listed = []
        stat_calls = []
        original_iter = PathStr.iter_files
        original_exists = PathStr.exists

        def counting_iter(self, *args, **kwargs):
            listed.append(str(self))
            yield from original_iter(self, *args, **kwargs)

        def counting_exists(self):
            stat_calls.append(str(self))
            return original_exists(self)

        monkeypatch.setattr(PathStr, 'iter_files', counting_iter)
        monkeypatch.setattr(PathStr, 'exists', counting_exists)
        assert [str(path) for path in dist.uninstall_paths] == [
            f'{site}/demo/__init__.py',
            f'{site}/demo/core.py',
            f'{site}/demo/sub/deep.py',
            f'{site}/demo-1.0.dist-info/METADATA',
            f'{site}/demo-1.0.dist-info/RECORD',
            f'{site}/demo/__init__.pyc',
            f'{site}/demo/__pycache__/core.cpython-311.pyc',
        ]
        assert sorted(listed) == sorted([
            f'{site}/demo',
            f'{site}/demo/__pycache__',
            f'{site}/demo/sub',
            f'{site}/demo/sub/__pycache__',
        ])
        # The existence of the bytecode is answered by the listing, no stat
        assert stat_calls == []


class TestFolderToDelete:
    def test_folder_to_delete(self, fs):
        """The directories holding a recorded file are listed, site-packages is not."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'', 'demo/core.py': b''})
        assert sorted(str(folder) for folder in dist.folder_to_delete) == sorted([
            f'{site}/demo', f'{site}/demo-1.0.dist-info'])
        assert site not in [str(folder) for folder in dist.folder_to_delete]

    def test_folder_to_delete_deepest_first(self, fs):
        """A directory is removed after its subdirectories, os.rmdir() needs them empty."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/sub/deep/core.py': b''})
        folders = [str(folder) for folder in dist.folder_to_delete]
        assert sorted(folders) == sorted([
            f'{site}/demo/sub/deep', f'{site}/demo/sub', f'{site}/demo', f'{site}/demo-1.0.dist-info'])
        assert folders.index(f'{site}/demo/sub/deep') < folders.index(f'{site}/demo/sub')
        assert folders.index(f'{site}/demo/sub') < folders.index(f'{site}/demo')

    def test_folder_outside_site_packages(self, fs):
        """The directories holding the files installed outside of site-packages are listed."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'', outside('share/demo/data.txt'): b''})
        assert sorted(str(folder) for folder in dist.folder_to_delete) == sorted([
            f'{site}/demo', f'{site}/demo-1.0.dist-info',
            abs_path(fs, '/env/share/demo'), abs_path(fs, '/env/share'),
        ])

    def test_folder_never_site_packages_or_prefix(self, fs):
        """site-packages and the root of the environment are never listed."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'', TOOL: b''})
        folders = [str(folder) for folder in dist.folder_to_delete]
        assert abs_path(fs, f'/env/{SCRIPTS_DIR}') in folders
        assert site not in folders
        assert abs_path(fs, '/env') not in folders

    def test_folder_outside_site_packages_shared(self, fs):
        """A directory shared with an other distribution is listed as well.

        The listing does not scan the disk, the directory is simply not
        removed by uninstall() when it is not empty.
        """
        dist = create_dist(fs, {'demo/__init__.py': b'', TOOL: b''})
        fs.create_file(abs_path(fs, f'/env/{SCRIPTS_DIR}/other-tool'), contents=b'')
        assert abs_path(fs, f'/env/{SCRIPTS_DIR}') in [str(folder) for folder in dist.folder_to_delete]

    def test_folder_outside_prefix(self, fs):
        """A recorded path escaping the environment lists no directory to remove."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n'}, record=[
            ('demo/__init__.py', sha256_record(b'a = 1\n'), '6'),
            (outside('../evil.txt'), sha256_record(b''), '0'),
            ('demo-1.0.dist-info/METADATA', sha256_record(b''), '0'),
            ('demo-1.0.dist-info/RECORD', '', ''),
        ])
        assert sorted(str(folder) for folder in dist.folder_to_delete) == sorted([
            f'{site}/demo', f'{site}/demo-1.0.dist-info'])


class TestPrefix:
    def test_prefix_derived(self, fs):
        """Without a prefix of the caller, it is derived from the layout of site-packages."""
        site = abs_path(fs, SITE_PACKAGES_REL)
        dist = create_dist(fs, {'demo/__init__.py': b''}, site=site)
        assert dist.prefix == abs_path(fs, '/env')

    def test_prefix_given(self, fs):
        """The prefix of the caller bounds the directories to remove."""
        site = site_packages(fs)
        create_dist(fs, {'demo/__init__.py': b'', TOOL: b''})
        dist = DistInfo(f'{site}/demo-1.0.dist-info', prefix=site)
        assert dist.prefix == site
        # The directories outside of the prefix are not listed
        assert sorted(str(folder) for folder in dist.folder_to_delete) == sorted([
            f'{site}/demo', f'{site}/demo-1.0.dist-info'])


class TestRecordOrder:
    """
    The order of the rows of a RECORD carries no meaning, PEP 376.

    pip reads the RECORD into a set of paths (UninstallPathSet._paths) and
    sorts the paths it removes itself, the order of the file changes
    nothing. The paths of the test are the ones where the sort of the raw
    strings disagrees with the tree: "/" is 0x2f, before the digits and the
    letters but after "-" and ".", so "demo/aaa/b.py" sorts before
    "demo/aaaname.py" and after "demo/aaa-z.py".
    """

    FILES = {
        'demo/aaaname.py': b'aname = 1\n',
        'demo/aaa/b.py': b'b = 2\n',
        'demo/bbbname.py': b'bname = 3\n',
        'demo/aaa-z.py': b'z = 4\n',
        TOOL: b'#!python\n',
    }

    @pytest.mark.parametrize("order", [
        # The order the files are written to the wheel
        ['demo/aaaname.py', 'demo/aaa/b.py', 'demo/bbbname.py', 'demo/aaa-z.py'],
        # Reverse of the sorted paths, the order RecordManager.dump_bytes() writes
        ['demo/bbbname.py', 'demo/aaaname.py', 'demo/aaa-z.py', 'demo/aaa/b.py'],
        # A subdirectory first, then the files of the top level
        ['demo/aaa/b.py', 'demo/aaa-z.py', 'demo/aaaname.py', 'demo/bbbname.py'],
    ])
    def test_uninstall_any_order(self, fs, order):
        """The uninstallation removes the same files whatever the order of the rows is."""
        site = site_packages(fs)
        rows = [
            (path, sha256_record(self.FILES[path]), str(len(self.FILES[path])))
            for path in order
        ]
        rows += [
            (TOOL, sha256_record(self.FILES[TOOL]),
             str(len(self.FILES[TOOL]))),
            ('demo-1.0.dist-info/METADATA', sha256_record(b''), '0'),
            ('demo-1.0.dist-info/RECORD', '', ''),
        ]
        dist = create_dist(fs, self.FILES, record=rows)
        # The uninstallation removes the same files whatever the order is, the
        # shared directory of the tool is not empty after the removal
        assert dist.uninstall() == (7, 4)
        assert list_files(abs_path(fs, '/env')) == []
        assert list_folders(abs_path(fs, '/env')) == site_branch()


class TestUninstall:
    def test_uninstall(self, fs):
        """Every recorded file is removed, the number of files and folders removed is returned."""
        site = site_packages(fs)
        dist = create_dist(fs, {
            'demo/__init__.py': b'a = 1\n',
            'demo/sub/core.py': b'b = 2\n',
            TOOL: b'#!python\n',
            outside('share/demo/data.txt'): b'demo data\n',
        })
        assert dist.uninstall() == (6, 6)
        assert list_files(abs_path(fs, '/env')) == []
        assert list_folders(site) == []
        # site-packages and the directories above it are kept
        assert list_folders(abs_path(fs, '/env')) == site_branch()

    def test_uninstall_keeps_other_distribution(self, fs):
        """The files of an other distribution sharing a directory are kept."""
        site = site_packages(fs)
        dist = create_dist(fs, {'shared/demo.py': b'a = 1\n'}, name='nsa')
        create_dist(fs, {'shared/other.py': b'a = 2\n'}, name='nsb')
        # The shared directory is not empty, os.rmdir() leaves it
        assert dist.uninstall() == (3, 1)
        assert list_files(site) == [
            'nsb-1.0.dist-info/METADATA',
            'nsb-1.0.dist-info/RECORD',
            'shared/other.py',
        ]
        assert list_folders(site) == ['nsb-1.0.dist-info', 'shared']

    def test_uninstall_keeps_unrecorded_file(self, fs):
        """A file created after the installation is kept, with its directories."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n'})
        fs.create_file(f'{site}/demo/stale.cpython-39.pyc', contents=b'')
        assert dist.uninstall() == (3, 1)
        assert list_files(site) == ['demo/stale.cpython-39.pyc']
        assert list_folders(site) == ['demo']

    def test_uninstall_missing_file(self, fs):
        """A recorded file removed by hand is skipped, the rest is removed."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'', 'demo/core.py': b''})
        os.remove(f'{site}/demo/core.py')
        assert dist.uninstall() == (3, 2)
        assert list_files(site) == []

    def test_uninstall_removes_bytecode(self, fs):
        """The bytecode of every interpreter is removed with its source, the folders too."""
        site = site_packages(fs)
        cache = f'{site}/demo/__pycache__'
        create_dist(fs, {'demo/__init__.py': b'a = 1\n'})
        fs.create_file(f'{cache}/__init__.cpython-38.pyc', contents=b'')
        fs.create_file(f'{cache}/__init__.cpython-311.pyc', contents=b'')
        fs.create_file(f'{cache}/__init__.cpython-311.opt-1.pyc', contents=b'')
        fs.create_file(f'{site}/demo/__init__.pyc', contents=b'')
        assert DistInfo(f'{site}/demo-1.0.dist-info').uninstall() == (7, 3)
        assert list_files(site) == []
        assert list_folders(site) == []

    def test_uninstall_keeps_bytecode_of_other_source(self, fs):
        """A .pyc of an other source sharing __pycache__ is left."""
        site = site_packages(fs)
        cache = f'{site}/demo/__pycache__'
        create_dist(fs, {'demo/__init__.py': b'a = 1\n'}, record=[
            ('demo/__init__.py', sha256_record(b'a = 1\n'), '6'),
            ('demo-1.0.dist-info/METADATA', sha256_record(b''), '0'),
            ('demo-1.0.dist-info/RECORD', '', ''),
        ])
        fs.create_file(f'{cache}/__init__.cpython-311.pyc', contents=b'')
        fs.create_file(f'{cache}/other.cpython-311.pyc', contents=b'')
        assert DistInfo(f'{site}/demo-1.0.dist-info').uninstall() == (4, 1)
        assert list_files(site) == ['demo/__pycache__/other.cpython-311.pyc']
        assert list_folders(site) == ['demo', 'demo/__pycache__']

    def test_uninstall_directory_entry(self, fs):
        """A RECORD row that is a directory is left to the directory removal."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/sub/core.py': b''}, record=[
            ('demo/sub', sha256_record(b''), '0'),
            ('demo/sub/core.py', sha256_record(b''), '0'),
            ('demo-1.0.dist-info/METADATA', sha256_record(b''), '0'),
            ('demo-1.0.dist-info/RECORD', '', ''),
        ])
        assert dist.uninstall() == (3, 3)
        assert list_files(site) == []

    def test_uninstall_without_record(self, fs):
        """A distribution without RECORD is kept, pip refuses to uninstall it as well."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b''}, record=False)
        with logger.mock_capture_writer() as capture:
            assert dist.uninstall() is None
        assert [(log['l'], log['m']) for log in capture.backend.logs] == [
            ('WARNING', 'Cannot uninstall demo: no RECORD file, unknown files of the package')]
        assert capture.fd.any_contains('no RECORD file, unknown files of the package')
        assert list_files(site) == ['demo-1.0.dist-info/METADATA', 'demo/__init__.py']

    def test_uninstall_with_empty_record(self, fs):
        """A RECORD without any row removes nothing, like pip reports."""
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b''}, record=[])
        with logger.mock_capture_writer() as capture:
            assert dist.uninstall() is None
        assert [(log['l'], log['m']) for log in capture.backend.logs] == [
            ('WARNING', 'Cannot uninstall demo: the RECORD lists no file')]
        assert list_files(site) == [
            'demo-1.0.dist-info/METADATA', 'demo-1.0.dist-info/RECORD', 'demo/__init__.py']

    @pytest.mark.parametrize("content, reason", [
        # A RECORD saved in another encoding
        (b'demo/\xff.py,sha256=abc,1\n', "'utf-8' codec can't decode byte 0xff in position 5: invalid start byte"),
        # A RECORD holding a NUL byte, no path of an installation has one
        (b'demo/a\x00b.py,sha256=abc,1\n', 'line contains NUL'),
    ])
    def test_uninstall_unreadable_record(self, fs, content, reason):
        """A RECORD that can not be read leaves every file of the distribution in place.

        The records of other tools, and damaged ones, are not trusted: a
        RECORD that does not parse is no file list, the removal is refused
        like a distribution without a RECORD instead of removing a guess.
        """
        site = site_packages(fs)
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n'}, record=False)
        fs.create_file(f'{site}/demo-1.0.dist-info/RECORD', contents=content)
        installed = list_files(abs_path(fs, '/env'))
        with logger.mock_capture_writer() as capture:
            assert dist.uninstall() is None
        assert [(log['l'], log['m']) for log in capture.backend.logs] == [
            ('WARNING', f'Cannot uninstall demo: the RECORD can not be read, {reason}')]
        assert capture.fd.any_contains('the RECORD can not be read')
        assert list_files(abs_path(fs, '/env')) == installed
        assert list_files(site) == [
            'demo-1.0.dist-info/METADATA',
            'demo-1.0.dist-info/RECORD',
            'demo/__init__.py',
        ]

    def test_uninstall_refuses_path_outside_environment(self, fs):
        """A RECORD row escaping the environment is left, the rest is removed."""
        site = site_packages(fs)
        evil = abs_path(fs, '/evil.txt')
        fs.create_file(evil, contents=b'evil\n')
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n'}, record=[
            ('demo/__init__.py', sha256_record(b'a = 1\n'), '6'),
            (outside('../evil.txt'), sha256_record(b'evil\n'), '5'),
            ('demo-1.0.dist-info/METADATA', sha256_record(b''), '0'),
            ('demo-1.0.dist-info/RECORD', '', ''),
        ])
        with logger.mock_capture_writer() as capture:
            assert dist.uninstall() == (3, 2)
        assert [(log['l'], log['m']) for log in capture.backend.logs] == [
            ('WARNING', f'Not removing {evil} of demo: outside of the environment {abs_path(fs, "/env")}')]
        assert list_files(abs_path(fs, '/env')) == []
        with open(evil, 'rb') as f:
            assert f.read() == b'evil\n'

    def test_uninstall_refuses_absolute_record_path(self, fs):
        """A RECORD row with an absolute path is left."""
        site = site_packages(fs)
        keep = abs_path(fs, '/keep.txt')
        fs.create_file(keep, contents=b'keep\n')
        dist = create_dist(fs, {'demo/__init__.py': b'a = 1\n'}, record=[
            ('demo/__init__.py', sha256_record(b'a = 1\n'), '6'),
            (keep, sha256_record(b'keep\n'), '5'),
            ('demo-1.0.dist-info/METADATA', sha256_record(b''), '0'),
            ('demo-1.0.dist-info/RECORD', '', ''),
        ])
        with logger.mock_capture_writer() as capture:
            assert dist.uninstall() == (3, 2)
        assert [(log['l'], log['m']) for log in capture.backend.logs] == [
            ('WARNING', f'Not removing {keep} of demo: outside of the environment {abs_path(fs, "/env")}')]
        assert list_files(abs_path(fs, '/env')) == []
        with open(keep, 'rb') as f:
            assert f.read() == b'keep\n'
