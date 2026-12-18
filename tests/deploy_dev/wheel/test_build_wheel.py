import io
import tarfile
import zipfile

import pytest

from alasio.deploy.simple_pip.whl_record import RecordManager, sha256_checksum
from alasio.deploy_dev.metadata.sdist import read_sdist_metadata
from alasio.deploy_dev.wheel.build_wheel import BuildWheel
from alasio.deploy_dev.wheel.parse_metadata import RepoStandardMetadata
from alasio.ext.path.atomic import atomic_read_bytes
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pypi_mock import make_sdist

# 2021-01-01 00:00:00 UTC
COMMIT_TIME = 1609459200

FILES = {
    'pyproject.toml': b'[project]\nname = "demo-pkg"\nversion = "1.0.0"\nreadme = "README.md"\n',
    'README.md': b'# demo\n',
    'demo_pkg/__init__.py': b'',
    'demo_pkg/core.py': b'a = 1\n',
    'demo_pkg/empty.py': b'',
}

PYPROJECT_ENTRY_POINTS = b'''\
[project]
name = "demo-pkg"
version = "1.0.0"
readme = "README.md"

[project.scripts]
demo = "demo_pkg.cli:main"

[project.gui-scripts]
demo-gui = "demo_pkg.gui:main"

[project.entry-points."demo.plugins"]
plugin = "demo_pkg.plugin:Plugin"
'''

ENTRY_POINTS_TXT = b'''\
[console_scripts]
demo = demo_pkg.cli:main

[demo.plugins]
plugin = demo_pkg.plugin:Plugin

[gui_scripts]
demo-gui = demo_pkg.gui:main
'''

PYPROJECT_REQUIRES = b'''\
[project]
name = "demo-pkg"
version = "1.0.0"
readme = "README.md"
dependencies = [
    "requests >= 2.0",
    "colorama; sys_platform == 'win32'",
    "requests>=2.0",
]

[project.optional-dependencies]
test = [
    "pytest>=7",
    "pytest>=7",
    "pytest-cov; python_version >= '3.8'",
]
image = ["numpy>=1.21.6"]
empty = []
'''

REQUIRES_TXT = b'''\
requests>=2.0
requests>=2.0

[:sys_platform == "win32"]
colorama

[empty]

[image]
numpy>=1.21.6

[test]
pytest>=7

[test:python_version >= "3.8"]
pytest-cov
'''


def make_build_wheel(repo):
    """
    A BuildWheel whose repo and head are in memory.

    Args:
        repo (MockGitRepo): Repository of the build

    Returns:
        BuildWheel:
    """
    build = BuildWheel('/repo', 'demo_pkg')
    # Replace the git repo and the head of the working tree, the properties
    # of the build read them back through the instance cache
    build.head = 'c1'
    build.repo = repo
    build.repo_metadata = RepoStandardMetadata(repo, 'demo_pkg', commit='c1')
    # Files of the library folder in the commit, without a repo on disk
    build.package_files = {
        path: entry
        for path, entry in repo.list_files('c1').items()
        if path.startswith('demo_pkg/')
    }
    return build


@pytest.fixture
def repo(make_repo):
    """
    The commit being built.

    Built before the fake filesystem is activated: MockGitRepo reads the
    .gitattributes of the project when files are registered, which happens
    while the real filesystem is still active.

    Returns:
        MockGitRepo:
    """
    return make_repo(FILES, time=COMMIT_TIME)


@pytest.fixture
def wheel(repo, fs):
    """
    A BuildWheel whose repo and head are in memory.

    The fs fixture is requested here so every test that builds an artifact
    writes to the in-memory filesystem, never to the real disk.

    Returns:
        BuildWheel:
    """
    return make_build_wheel(repo)


@pytest.fixture
def repo_entry_points(make_repo):
    """
    The commit of a project that declares entry points.

    Returns:
        MockGitRepo:
    """
    return make_repo({**FILES, 'pyproject.toml': PYPROJECT_ENTRY_POINTS}, time=COMMIT_TIME)


@pytest.fixture
def wheel_entry_points(repo_entry_points, fs):
    """
    A BuildWheel of a project that declares entry points.

    The fs fixture is requested here so every artifact is written to the
    in-memory filesystem, never to the real disk.

    Returns:
        BuildWheel:
    """
    return make_build_wheel(repo_entry_points)


@pytest.fixture
def repo_requires(make_repo):
    """
    The commit of a project that declares dependencies and extras.

    Returns:
        MockGitRepo:
    """
    return make_repo({**FILES, 'pyproject.toml': PYPROJECT_REQUIRES}, time=COMMIT_TIME)


@pytest.fixture
def wheel_requires(repo_requires, fs):
    """
    A BuildWheel of a project that declares dependencies and extras.

    The fs fixture is requested here so every artifact is written to the
    in-memory filesystem, never to the real disk.

    Returns:
        BuildWheel:
    """
    return make_build_wheel(repo_requires)


PYPROJECT_BASE_MARKER = b'''\
[project]
name = "demo-pkg"
version = "1.0.0"
readme = "README.md"
dependencies = ["colorama; sys_platform == 'win32'"]
'''


@pytest.fixture
def repo_base_marker(make_repo):
    """
    The commit of a project whose only base dependency carries a marker.

    Returns:
        MockGitRepo:
    """
    return make_repo({**FILES, 'pyproject.toml': PYPROJECT_BASE_MARKER}, time=COMMIT_TIME)


@pytest.fixture
def wheel_base_marker(repo_base_marker, fs):
    """
    A BuildWheel of a project whose only base dependency carries a marker.

    Returns:
        BuildWheel:
    """
    return make_build_wheel(repo_base_marker)


PYPROJECT_EXTRA_ONLY = b'''\
[project]
name = "demo-pkg"
version = "1.0.0"
readme = "README.md"

[project.optional-dependencies]
test = ["pytest>=7"]
marker_only = ["uvloop; sys_platform == 'linux'"]
'''


@pytest.fixture
def repo_extra_only(make_repo):
    """
    The commit of a project that declares an extra and no base dependency.

    Returns:
        MockGitRepo:
    """
    return make_repo({**FILES, 'pyproject.toml': PYPROJECT_EXTRA_ONLY}, time=COMMIT_TIME)


@pytest.fixture
def wheel_extra_only(repo_extra_only, fs):
    """
    A BuildWheel of a project that declares an extra and no base dependency.

    Returns:
        BuildWheel:
    """
    return make_build_wheel(repo_extra_only)


PYPROJECT_DYNAMIC_VERSION = b'''\
[project]
name = "demo-pkg"
dynamic = ["version"]
readme = "README.md"

[tool.setuptools.dynamic]
version = {file = ["VERSION"]}
'''


@pytest.fixture
def repo_dynamic_version(make_repo):
    """
    The commit of a project that reads its version from a file.

    Returns:
        MockGitRepo:
    """
    return make_repo(
        {**FILES, 'pyproject.toml': PYPROJECT_DYNAMIC_VERSION, 'VERSION': b'1.2.3\n'},
        time=COMMIT_TIME,
    )


@pytest.fixture
def wheel_dynamic_version(repo_dynamic_version, fs):
    """
    A BuildWheel of a project that reads its version from a file.

    The fs fixture is requested here so every artifact is written to the
    in-memory filesystem, never to the real disk.

    Returns:
        BuildWheel:
    """
    return make_build_wheel(repo_dynamic_version)


class TestCommitTime:
    def test_commit_time(self, make_repo):
        """The committer time of the head is the timestamp of the build."""
        repo = make_repo({'demo_pkg/__init__.py': b''}, time=COMMIT_TIME)
        build = BuildWheel('/repo', 'demo_pkg')
        build.head = 'c1'
        build.repo = repo
        assert build.commit_time == COMMIT_TIME

    def test_annotated_tag(self, make_repo):
        """A head that points to a tag object is resolved to its commit."""
        repo = make_repo({'demo_pkg/__init__.py': b''}, time=COMMIT_TIME)
        repo.register_tag_object('tag1', object='c1', tag='v1.0.0')
        build = BuildWheel('/repo', 'demo_pkg')
        build.head = 'tag1'
        build.repo = repo
        assert build.commit_time == COMMIT_TIME

    def test_head_is_not_a_commit(self, make_repo):
        """A head that points to a file raises ValueError."""
        repo = make_repo({'demo_pkg/__init__.py': b''}, time=COMMIT_TIME)
        build = BuildWheel('/repo', 'demo_pkg')
        build.head = repo.list_files('c1')['demo_pkg/__init__.py'].sha1
        build.repo = repo
        with pytest.raises(ValueError):
            build.commit_time


class TestWheel:
    def test_members(self, wheel):
        """Every wheel member is written with the fixed metadata."""
        with zipfile.ZipFile(wheel._build_wheel()) as zf:
            assert zf.testzip() is None
            assert zf.namelist() == [
                'demo_pkg/__init__.py',
                'demo_pkg/core.py',
                'demo_pkg/empty.py',
                'demo_pkg-1.0.0.dist-info/METADATA',
                'demo_pkg-1.0.0.dist-info/WHEEL',
                'demo_pkg-1.0.0.dist-info/top_level.txt',
                'demo_pkg-1.0.0.dist-info/RECORD',
            ]
            for info in zf.infolist():
                assert info.date_time == (2021, 1, 1, 0, 0, 0)
                assert info.external_attr == 0o644 << 16
                assert info.create_system == 3
                assert info.compress_type == zipfile.ZIP_DEFLATED

    def test_rebuild_is_identical(self, wheel):
        """Building the same commit twice produces the same bytes."""
        first = atomic_read_bytes(wheel._build_wheel())
        second = atomic_read_bytes(wheel._build_wheel())
        assert second == first


class TestSdist:
    def test_members(self, wheel):
        """Every sdist member is written with the fixed metadata."""
        data = atomic_read_bytes(wheel._build_targz())
        # tarfile opens files with the builtin open captured on import, it
        # does not read the fake filesystem, so read the archive from memory
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
            names = tar.getnames()
            assert 'demo-pkg-1.0.0/pyproject.toml' in names
            assert 'demo-pkg-1.0.0/README.md' in names
            assert 'demo-pkg-1.0.0/demo_pkg/core.py' in names
            for info in tar.getmembers():
                assert info.mtime == COMMIT_TIME
                assert info.mode == 0o644
                assert info.uid == 0
                assert info.gid == 0

    def test_gzip_header(self, wheel):
        """The gzip header carries the commit time and no file name."""
        data = atomic_read_bytes(wheel._build_targz())
        # magic, deflate, FNAME flag unset
        assert data[:4] == b'\x1f\x8b\x08\x00'
        assert int.from_bytes(data[4:8], 'little') == COMMIT_TIME

    def test_rebuild_is_identical(self, wheel):
        """Building the same commit twice produces the same bytes."""
        first = atomic_read_bytes(wheel._build_targz())
        second = atomic_read_bytes(wheel._build_targz())
        assert second == first


class TestEntryPoints:
    def test_wheel_member(self, wheel_entry_points):
        """The dist-info declares the entry points, the RECORD lists them."""
        with zipfile.ZipFile(wheel_entry_points._build_wheel()) as zf:
            assert zf.namelist() == [
                'demo_pkg/__init__.py',
                'demo_pkg/core.py',
                'demo_pkg/empty.py',
                'demo_pkg-1.0.0.dist-info/METADATA',
                'demo_pkg-1.0.0.dist-info/WHEEL',
                'demo_pkg-1.0.0.dist-info/top_level.txt',
                'demo_pkg-1.0.0.dist-info/entry_points.txt',
                'demo_pkg-1.0.0.dist-info/RECORD',
            ]
            assert zf.read('demo_pkg-1.0.0.dist-info/entry_points.txt') == ENTRY_POINTS_TXT

            record = RecordManager()
            record.load_bytes(zf.read('demo_pkg-1.0.0.dist-info/RECORD'))
            entry = record.entries['demo_pkg-1.0.0.dist-info/entry_points.txt']
            assert entry.sha256 == f'sha256={sha256_checksum(ENTRY_POINTS_TXT)}'
            assert entry.size == str(len(ENTRY_POINTS_TXT))

    def test_sdist_egg_info(self, wheel_entry_points):
        """The egg-info of the sdist declares the entry points."""
        data = atomic_read_bytes(wheel_entry_points._build_targz())
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
            assert tar.extractfile(
                'demo-pkg-1.0.0/demo_pkg.egg-info/entry_points.txt'
            ).read() == ENTRY_POINTS_TXT
            # The file is a member of the sdist, so it is listed in SOURCES.txt
            sources = tar.extractfile('demo-pkg-1.0.0/demo_pkg.egg-info/SOURCES.txt').read()
        assert sources == b'''\
PKG-INFO
README.md
demo_pkg.egg-info/PKG-INFO
demo_pkg.egg-info/SOURCES.txt
demo_pkg.egg-info/entry_points.txt
demo_pkg.egg-info/requires.txt
demo_pkg.egg-info/top_level.txt
demo_pkg/__init__.py
demo_pkg/core.py
demo_pkg/empty.py
pyproject.toml'''

    def test_absent_without_entry_points(self, wheel):
        """A project without an entry point has no entry_points.txt at all."""
        with zipfile.ZipFile(wheel._build_wheel()) as zf:
            assert not [name for name in zf.namelist() if name.endswith('entry_points.txt')]

        data = atomic_read_bytes(wheel._build_targz())
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
            assert not [name for name in tar.getnames() if name.endswith('entry_points.txt')]


class TestRequiresTxt:
    """The egg-info requires.txt of the sdist, in the setuptools format."""

    def test_sdist_requires_txt(self, wheel_requires):
        """Markers are carried by the section headers, the lines have none."""
        data = atomic_read_bytes(wheel_requires._build_targz())
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
            content = tar.extractfile('demo-pkg-1.0.0/demo_pkg.egg-info/requires.txt').read()
        assert content == REQUIRES_TXT

    def test_no_dependencies(self, wheel):
        """A project without dependencies writes an empty requires.txt."""
        assert wheel.data_requires_txt == b''

    def test_marker_of_a_base_requirement(self, wheel_base_marker):
        """A base dependency with a marker goes to a [:<marker>] section."""
        assert wheel_base_marker.data_requires_txt == b'''\

[:sys_platform == "win32"]
colorama
'''

    def test_no_dependencies_with_an_extra(self, wheel_extra_only):
        """
        Only extras: the base section is empty, every extra keeps a section and
        an extra whose requirements all carry a marker keeps an empty one too.
        """
        assert wheel_extra_only.data_requires_txt == b'''\

[marker_only]

[marker_only:sys_platform == "linux"]
uvloop

[test]
pytest>=7
'''

    def test_the_reader_reads_the_file_back(self, wheel_requires):
        """The generated requires.txt gives the same dependencies when read."""
        content = make_sdist(
            'demo-pkg', '1.0.0', metadata_version='1.1',
            requires_txt=wheel_requires.data_requires_txt.decode('utf-8'))

        assert read_sdist_metadata(content, 'demo-pkg-1.0.0.tar.gz') == [
            'requests>=2.0',
            'requests>=2.0',
            'colorama; sys_platform == "win32"',
            'numpy>=1.21.6; extra == "image"',
            'pytest>=7; extra == "test"',
            'pytest-cov; python_version >= "3.8" and extra == "test"',
        ]


class TestStaticFiles:
    """The working tree static files are merged into the build explicitly."""

    def test_static_files_are_members(self, wheel):
        """The static files are written to the wheel and listed in RECORD."""
        wheel.static_files = {'demo_pkg/deploy_data/webapp/app.asar': b'ASAR'}

        with zipfile.ZipFile(wheel._build_wheel()) as zf:
            assert zf.namelist() == [
                'demo_pkg/__init__.py',
                'demo_pkg/core.py',
                'demo_pkg/deploy_data/webapp/app.asar',
                'demo_pkg/empty.py',
                'demo_pkg-1.0.0.dist-info/METADATA',
                'demo_pkg-1.0.0.dist-info/WHEEL',
                'demo_pkg-1.0.0.dist-info/top_level.txt',
                'demo_pkg-1.0.0.dist-info/RECORD',
            ]
            assert zf.read('demo_pkg/deploy_data/webapp/app.asar') == b'ASAR'
            record = RecordManager()
            record.load_bytes(zf.read('demo_pkg-1.0.0.dist-info/RECORD'))
        entry = record.entries['demo_pkg/deploy_data/webapp/app.asar']
        assert entry.sha256 == f'sha256={sha256_checksum(b"ASAR")}'
        assert entry.size == str(len(b'ASAR'))

    def test_package_files_only_the_library_folder(self, repo):
        """The git file list is filtered to the library folder."""
        build = BuildWheel('/repo', 'demo_pkg')
        build.head = 'c1'
        build.repo = repo

        assert sorted(build.package_files) == [
            'demo_pkg/__init__.py',
            'demo_pkg/core.py',
            'demo_pkg/empty.py',
        ]


class TestBuild:
    def test_build(self, wheel):
        """build() succeeds and stamps the commit time."""
        with logger.mock_capture_writer() as capture:
            assert wheel.build() is True
        assert capture.concat() == """\
INFO | Building demo_pkg==1.0.0 commit=c1 time=1609459200
INFO | Wheel built at: /repo/dist/demo_pkg-1.0.0-py3-none-any.whl
INFO | Source distribution built at: /repo/dist/demo-pkg-1.0.0.tar.gz
"""


class TestDynamicVersion:
    def test_build(self, wheel_dynamic_version):
        """The artifact names carry the version read from the file."""
        with logger.mock_capture_writer() as capture:
            assert wheel_dynamic_version.build() is True
        assert capture.concat() == """\
INFO | Building demo_pkg==1.2.3 commit=c1 time=1609459200
INFO | Wheel built at: /repo/dist/demo_pkg-1.2.3-py3-none-any.whl
INFO | Source distribution built at: /repo/dist/demo-pkg-1.2.3.tar.gz
"""

    def test_wheel_metadata(self, wheel_dynamic_version):
        """The wheel METADATA carries the version read from the file."""
        with zipfile.ZipFile(wheel_dynamic_version._build_wheel()) as zf:
            metadata = zf.read('demo_pkg-1.2.3.dist-info/METADATA').decode('utf-8')
        assert 'Version: 1.2.3' in metadata

    def test_sdist_carries_version_file(self, wheel_dynamic_version):
        """The sdist carries the version file, so the version can be rebuilt."""
        data = atomic_read_bytes(wheel_dynamic_version._build_targz())
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
            assert tar.extractfile('demo-pkg-1.2.3/VERSION').read() == b'1.2.3\n'
            sources = tar.extractfile('demo-pkg-1.2.3/demo_pkg.egg-info/SOURCES.txt').read()
        assert sources == b'''\
PKG-INFO
README.md
VERSION
demo_pkg.egg-info/PKG-INFO
demo_pkg.egg-info/SOURCES.txt
demo_pkg.egg-info/requires.txt
demo_pkg.egg-info/top_level.txt
demo_pkg/__init__.py
demo_pkg/core.py
demo_pkg/empty.py
pyproject.toml'''
