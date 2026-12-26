"""Tests for the static files of the working tree (alasio_wheel.StaticFiles)."""
import json

import pytest

from alasio.codegen.asar import AsarArchive, AsarEntryNotFoundError
from alasio.deploy.pack.decode_manifest import PackDecodeManifest
from alasio.deploy_dev.wheel.alasio_wheel import StaticFiles
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401


def repo_root(fs):
    """
    Absolute path of a repository in the fake filesystem.

    Args:
        fs (FakeFilesystem): The in-memory filesystem

    Returns:
        str: Path of the repository root
    """
    root = fs.root_dir.path.rstrip('/\\')
    return f'{root}/repo'


class TestWebappAsar:
    def test_webapp_dist_keeps_the_dist_prefix(self, fs):
        """The wheel's app.asar keeps the layout package.json.main expects."""
        fs.create_file('/repo/webapp/dist/main/index.js', contents=b'MAIN')
        fs.create_file('/repo/webapp/dist/preload/index.js', contents=b'PRELOAD')
        fs.create_file('/repo/webapp/dist/renderer/index.html', contents=b'<html>')
        fs.create_file(
            '/repo/webapp/package.json',
            contents=b'{"main": "dist/main/index.js"}',
        )

        with logger.mock_capture_writer() as capture:
            files = StaticFiles('/repo').files
        assert capture.concat() == 'INFO | Loaded 7 webapp files -> 1 webapp files\n'
        assert list(files) == ['alasio/deploy_data/webapp/app.asar']

        with AsarArchive('/repo/webapp/release/app.asar') as asar:
            assert bytes(asar.read_file('dist/main/index.js')) == b'MAIN'
            assert bytes(asar.read_file('dist/preload/index.js')) == b'PRELOAD'
            assert bytes(asar.read_file('dist/renderer/index.html')) == b'<html>'

            package = json.loads(bytes(asar.read_file('package.json')))
            assert asar.entry(package['main'])
            with pytest.raises(AsarEntryNotFoundError):
                asar.entry('main/index.js')


class TestFrontendFiles:
    def test_frontend_build_is_published_with_its_manifest(self, fs):
        """The frontend build is published under deploy_data with a manifest."""
        root = repo_root(fs)
        fs.create_file(f'{root}/frontend/build/index.html', contents=b'<html>')
        fs.create_file(f'{root}/frontend/build/_app/version.json', contents=b'{"version": "1"}')
        fs.create_file(f'{root}/frontend/build/_app/immutable/app.js', contents=b'JS')

        with logger.mock_capture_writer() as capture:
            files = StaticFiles(root).files

        assert capture.concat() == 'INFO | Loaded 3 frontend files\n'
        assert sorted(files) == [
            'alasio/deploy_data/frontend-manifest.pack',
            'alasio/deploy_data/frontend/_app/immutable/app.js',
            'alasio/deploy_data/frontend/_app/version.json',
            'alasio/deploy_data/frontend/index.html',
        ]
        assert files['alasio/deploy_data/frontend/index.html'] == b'<html>'
        assert files['alasio/deploy_data/frontend/_app/version.json'] == b'{"version": "1"}'
        assert files['alasio/deploy_data/frontend/_app/immutable/app.js'] == b'JS'

        manifest = PackDecodeManifest(files['alasio/deploy_data/frontend-manifest.pack'])
        manifest.validate()
        assert sorted(manifest.files) == [
            'alasio/deploy_data/frontend/_app/immutable/app.js',
            'alasio/deploy_data/frontend/_app/version.json',
            'alasio/deploy_data/frontend/index.html',
        ]

    def test_custom_folder(self, fs):
        """The deploy data is published under the library folder of the project."""
        root = repo_root(fs)
        fs.create_file(f'{root}/frontend/build/index.html', contents=b'<html>')

        with logger.mock_capture_writer() as capture:
            files = StaticFiles(root, folder='pkg').files
        assert capture.concat() == 'INFO | Loaded 1 frontend files\n'

        assert sorted(files) == [
            'pkg/deploy_data/frontend-manifest.pack',
            'pkg/deploy_data/frontend/index.html',
        ]


class TestMissingBuilds:
    def test_missing_frontend_build_warns(self, fs):
        """A frontend source tree without its build is reported."""
        root = repo_root(fs)
        fs.create_dir(f'{root}/frontend')
        frontend_root = PathStr.new(root) / 'frontend/build'

        with logger.mock_capture_writer() as capture:
            files = StaticFiles(root).files

        assert files == {}
        assert capture.concat() == (
            f'WARNING | Frontend build not found, the wheel has no frontend: {frontend_root}\n')

    def test_missing_webapp_build_warns(self, fs):
        """A webapp source tree without its build is reported."""
        root = repo_root(fs)
        fs.create_dir(f'{root}/webapp')
        webapp_root = PathStr.new(root) / 'webapp'

        with logger.mock_capture_writer() as capture:
            files = StaticFiles(root).files

        assert files == {}
        assert capture.concat() == (
            f'WARNING | Webapp build not found, the wheel has no webapp: {webapp_root}\n')

    def test_no_build_outputs_is_empty(self, fs):
        """A project without frontend or webapp has no static files."""
        root = repo_root(fs)

        with logger.mock_capture_writer() as capture:
            files = StaticFiles(root).files

        assert files == {}
        assert capture.concat() == ''
