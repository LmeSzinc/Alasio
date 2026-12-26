"""
Tests of `ReleaseExport`, the working tree of a version: `.repo`.

The export is a step of the generation, and its source is the clone the flow was
given: the tree is the reset of the version into the folder of the release, so
these tests build a mock repo of two commits and check the tree a release gets,
the deploy config read from the template of the version, the files an earlier
export left removed by the cleanup of the flow, and a second export that writes
nothing. The tree the real `GitReset.git_reset_hard` writes is pinned by the
whole-flow tests of the server, whose clone is a real repository.
"""
import os

import pytest

from alasio.deploy_dev.git_over_cdn.base import GitOverCdnBase
from alasio.deploy_dev.git_over_cdn.model import GitOverCdnModel
from alasio.deploy_dev.git_over_cdn.repo_export import ReleaseExport
from alasio.deploy_dev.pack_server.model import LookbackConfig, RepoConfig
from alasio.deploy_dev.pack_server.repo_export import DEPLOY_CONFIG, DEPLOY_TEMPLATE, REPO_DIR
from alasio.ext import env
from alasio.ext.path.atomic import file_read_bytes
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

REMOTE = 'https://github.com/LmeSzinc/AzurLaneAutoScript'
CHANNEL = 'LmeSzinc_AzurLaneAutoScript_master'

# committer time of the mock commits, 2020-09-13 12:26:40 UTC
COMMIT_TIME = 1600000000

# the version the tests export, and the one before it
LATEST = 'c1'
OLDER = 'c0'

DEPLOY_TEMPLATE_TEXT = b'PythonExecutable: toolkit/python.exe\n'

# the files of the latest version
FILES = {
    'README.md': b'hello\n',
    'assets/icon.png': b'\x89PNG\r\n\x1a\n\x00\x00',
    'config/deploy.template.yaml': DEPLOY_TEMPLATE_TEXT,
    'script/tool.sh': b'#!/bin/sh\necho hi\n',
}

# a file the older version holds and the latest one does not
OLDER_FILES = {'old.txt': b'gone\n'}


def repo_root(base):
    """
    Folder of the working tree of the release in the workspace.

    Returns:
        PathStr: {workspace}/.repo
    """
    return base.workspace.joinpath(REPO_DIR)


def logged(expected, action):
    """Run an action capturing its complete log and assert it."""
    with logger.mock_capture_writer() as capture:
        error = None
        try:
            result = action()
        except BaseException as e:  # noqa: BLE001 - asserted after the log
            error = e
    assert capture.concat() == expected
    if error is not None:
        raise error
    return result


def export_log(base, files=4):
    """The complete log of a cold export."""
    root = repo_root(base)
    return f"""\
INFO | Exporting the release tree of "{CHANNEL}": version={LATEST}
INFO | Exported the working tree of {LATEST} to "{root}": {files} files
INFO | Write deploy config of {LATEST}: "{root}/{DEPLOY_CONFIG}"
INFO | Touched {files + 1} release files of "{root}"
"""


def warm_export_log(base, files=4):
    """The complete log of an export whose files are already current."""
    root = repo_root(base)
    return f"""\
INFO | Exporting the release tree of "{CHANNEL}": version={LATEST}
INFO | Exported the working tree of {LATEST} to "{root}": {files} files
INFO | Deploy config exists, skipped: "{root}/{DEPLOY_CONFIG}"
INFO | Touched {files + 1} release files of "{root}"
"""


def make_config():
    """
    Build the config of the repo, a window of the latest commit only.

    Returns:
        GitOverCdnModel: The config
    """
    return GitOverCdnModel(
        Repo=RepoConfig(Remote=REMOTE, Author='LmeSzinc', Repo='AzurLaneAutoScript', Branch='master'),
        Lookback=LookbackConfig(MaxCommitCount=1, MaxCommitDay=0, MaxTagCount=0, MaxTagDay=0),
    )


def make_repo(files=None, older_files=None):
    """
    Build a mock repo of two commits on master, the latest is LATEST.

    Args:
        files (dict[str, bytes]): Files of the latest commit. Defaults to FILES
        older_files (dict[str, bytes]): Files of the older commit. Defaults to
            OLDER_FILES

    Returns:
        MockGitRepo: The repo
    """
    repo = MockGitRepo()
    repo.register_commit(OLDER, author_time=COMMIT_TIME - 10, author_tz=0)
    repo.register_commit(LATEST, parents=[OLDER], author_time=COMMIT_TIME, author_tz=0)
    for path, content in (OLDER_FILES if older_files is None else older_files).items():
        repo.register_file(OLDER, path, content)
    for path, content in (FILES if files is None else files).items():
        repo.register_file(LATEST, path, content)
    repo.register_branch('master', LATEST)
    repo.register_head(LATEST)
    return repo


@pytest.fixture
def base(fs, run_dir):
    """
    A base of a two commit mock repo, the newest commit is LATEST.

    Returns:
        GitOverCdnBase: Workspace and touch record of the run
    """
    return GitOverCdnBase(make_repo(), make_config())


class TestTree:
    """The files of the release tree."""

    def test_the_files_of_the_version(self, base):
        """Every file of the version lands in the tree, in its folder."""
        logged(export_log(base), lambda: ReleaseExport(base).run())

        root = repo_root(base)
        assert file_read_bytes(root.joinpath('README.md')) == b'hello\n'
        assert file_read_bytes(root.joinpath('assets/icon.png')) == FILES['assets/icon.png']
        assert file_read_bytes(root.joinpath('script/tool.sh')) == FILES['script/tool.sh']
        # a file of the older version is not a file of the version exported
        assert not root.joinpath('old.txt').exists()

    def test_the_checkout_line_ending(self, run_dir):
        """
        A text file the rules check out with CRLF is exported with CRLF: the
        release tree is the working tree a checkout of the version produces.
        """
        files = dict(FILES)
        files['script/tool.bat'] = b'@echo off\necho hi\n'
        base = GitOverCdnBase(make_repo(files=files), make_config())

        logged(export_log(base, files=5), lambda: ReleaseExport(base).run())

        file = repo_root(base).joinpath('script/tool.bat')
        assert file_read_bytes(file) == b'@echo off\r\necho hi\r\n'

    def test_the_checkout_file_mode(self, run_dir, monkeypatch):
        """
        A 100755 file of the version is exported with the execute bit: the
        release tree carries the modes a checkout of the version produces.
        """
        monkeypatch.setattr(env, 'POSIX', True)
        repo = make_repo()
        repo.register_file(LATEST, 'script/tool.sh', FILES['script/tool.sh'], mode=755)
        base = GitOverCdnBase(repo, make_config())

        logged(export_log(base), lambda: ReleaseExport(base).run())

        file = repo_root(base).joinpath('script/tool.sh')
        assert os.stat(file).st_mode & 0o111 == 0o111

    def test_the_deploy_config(self, base):
        """The deploy config is the template of the version, read from the repo."""
        logged(export_log(base), lambda: ReleaseExport(base).run())

        file = repo_root(base).joinpath(DEPLOY_CONFIG)
        assert file_read_bytes(file) == DEPLOY_TEMPLATE_TEXT

    def test_the_deploy_config_is_read_from_the_repo(self, base):
        """A template left on the disk is not the source of the deploy config."""
        root = repo_root(base)
        root.makedirs(exist_ok=True)
        # the tree of an earlier run, with a template the version does not have
        root.joinpath(DEPLOY_TEMPLATE).atomic_write(b'local edit: not the version\n')

        logged(export_log(base), lambda: ReleaseExport(base).run())

        assert file_read_bytes(root.joinpath(DEPLOY_CONFIG)) == DEPLOY_TEMPLATE_TEXT
        # the template of the version replaced the local edit as well
        assert file_read_bytes(root.joinpath(DEPLOY_TEMPLATE)) == DEPLOY_TEMPLATE_TEXT

    def test_a_version_without_the_template(self, run_dir):
        """A version that never shipped the template exports no deploy config."""
        files = dict(FILES)
        del files[DEPLOY_TEMPLATE]
        base = GitOverCdnBase(make_repo(files=files), make_config())

        with logger.mock_capture_writer() as capture:
            ReleaseExport(base).run()

        assert not repo_root(base).joinpath(DEPLOY_CONFIG).exists()
        assert capture.concat() == f"""\
INFO | Exporting the release tree of "{CHANNEL}": version={LATEST}
INFO | Exported the working tree of {LATEST} to "{repo_root(base)}": 3 files
INFO | The version has no {DEPLOY_TEMPLATE}, no deploy config is exported
INFO | Touched 3 release files of "{repo_root(base)}"
"""

    def test_the_log_of_a_cold_export(self, base):
        """The log names the version, the tree, the deploy config and the touched files."""
        with logger.mock_capture_writer() as capture:
            ReleaseExport(base).run()

        root = repo_root(base)
        assert capture.concat() == f"""\
INFO | Exporting the release tree of "{CHANNEL}": version={LATEST}
INFO | Exported the working tree of {LATEST} to "{root}": 4 files
INFO | Write deploy config of {LATEST}: "{root}/{DEPLOY_CONFIG}"
INFO | Touched 5 release files of "{root}"
"""


class TestIdempotent:
    """A second export of the same version."""

    def test_a_second_export_writes_nothing(self, base):
        """Every file is current, so the second export does not touch the disk."""
        export = ReleaseExport(base)
        logged(export_log(base), lambda: export.run())
        root = repo_root(base)
        before = {
            path: os.stat(root.joinpath(path)).st_mtime_ns
            for path in ('README.md', DEPLOY_CONFIG, 'assets/icon.png')
        }

        with logger.mock_capture_writer() as capture:
            export.run()

        after = {
            path: os.stat(root.joinpath(path)).st_mtime_ns
            for path in ('README.md', DEPLOY_CONFIG, 'assets/icon.png')
        }
        assert after == before
        assert capture.concat() == f"""\
INFO | Exporting the release tree of "{CHANNEL}": version={LATEST}
INFO | Exported the working tree of {LATEST} to "{root}": 4 files
INFO | Deploy config exists, skipped: "{root}/{DEPLOY_CONFIG}"
INFO | Touched 5 release files of "{root}"
"""

    def test_a_changed_file_is_written_again(self, base):
        """A file the tree holds with another content is replaced."""
        export = ReleaseExport(base)
        logged(export_log(base), lambda: export.run())
        file = repo_root(base).joinpath('README.md')
        file.atomic_write(b'local edit\n')

        logged(warm_export_log(base), lambda: export.run())

        assert file_read_bytes(file) == b'hello\n'


class TestTouch:
    """The record of the files the run uses, and the cleanup of the rest."""

    def test_the_tree_is_private(self, base):
        """The tree is private: a mirror never receives it, the record names it."""
        logged(export_log(base), lambda: ReleaseExport(base).run())

        files, private = base.repo_manifest()
        assert [path for path in files if path.startswith(REPO_DIR)] == []
        assert f'{REPO_DIR}/README.md' in private
        assert f'{REPO_DIR}/{DEPLOY_CONFIG}' in private

    def test_an_old_file_is_removed_by_the_cleanup(self, base):
        """A file the version does not have is not touched, so the cleanup removes it."""
        root = repo_root(base)
        stale = root.joinpath('old.txt')
        stale.atomic_write(b'gone\n')

        logged(export_log(base), lambda: ReleaseExport(base).run())
        logged(f"""\
INFO |   DEL     1/1              .repo/old.txt
INFO | Cleaned up "{CHANNEL}": 5 files kept, 1 removed
""", lambda: base.cleanup.run())

        assert not stale.exists()
        assert root.joinpath('README.md').exists()


class TestPlan:
    """The report of the export, which writes nothing."""

    def test_the_plan_of_a_cold_tree(self, base):
        """The plan names the tree, declares its files and writes nothing."""
        with logger.mock_capture_writer() as capture:
            ReleaseExport(base).plan()

        root = repo_root(base)
        assert capture.concat() == f"""\
INFO | Would export the working tree of {LATEST} to "{root}": 4 files
INFO | Would write deploy config of {LATEST}: "{root}/{DEPLOY_CONFIG}"
"""
        assert not root.exists()
        # the files are declared for the cleanup of the flow, in memory only
        assert f'{REPO_DIR}/README.md' in base.touched()
        assert f'{REPO_DIR}/{DEPLOY_CONFIG}' in base.touched()

    def test_the_plan_of_a_warm_tree(self, base):
        """A tree that is already current is reported as kept."""
        logged(export_log(base), lambda: ReleaseExport(base).run())

        with logger.mock_capture_writer() as capture:
            ReleaseExport(base).plan()

        root = repo_root(base)
        assert capture.concat() == f"""\
INFO | Would export the working tree of {LATEST} to "{root}": 4 files
INFO | Deploy config exists, skipped: "{root}/{DEPLOY_CONFIG}"
"""

    def test_the_plan_of_a_version_without_the_template(self, run_dir):
        """The plan of a version without the template names no deploy config."""
        files = dict(FILES)
        del files[DEPLOY_TEMPLATE]
        base = GitOverCdnBase(make_repo(files=files), make_config())

        with logger.mock_capture_writer() as capture:
            ReleaseExport(base).plan()

        assert capture.concat() == f"""\
INFO | Would export the working tree of {LATEST} to "{repo_root(base)}": 3 files
INFO | The version has no {DEPLOY_TEMPLATE}, no deploy config is exported
"""


class TestFailure:
    """A tree that cannot be exported fails the step."""

    def test_a_path_the_workspace_refuses(self, run_dir):
        """A refused path fails before the file lands where the cleanup cannot keep it."""
        files = dict(FILES)
        files['CON.txt'] = b'reserved on windows\n'
        base = GitOverCdnBase(make_repo(files=files), make_config())

        with pytest.raises(ValueError, match='is not a file of the workspace'):
            logged(f'INFO | Exporting the release tree of "{CHANNEL}": version={LATEST}\n',
                   lambda: ReleaseExport(base).run())

        assert not repo_root(base).joinpath('CON.txt').exists()

    def test_a_failed_export_is_not_a_generation(self, run_dir, monkeypatch):
        """The flow refuses to commit a generation whose export failed."""
        from alasio.deploy_dev.git_over_cdn import repo as repo_module

        base = GitOverCdnBase(make_repo(), make_config())
        gen = repo_module.Repo(base.repo, base.config)

        class NoPack:
            """A pack step that writes nothing, the export is the step under test."""

            def __init__(self, base, tool):
                pass

            def run(self):
                pass

        def fail(base):
            raise ValueError('the export failed')

        monkeypatch.setattr(repo_module, 'RepoPack', NoPack)
        monkeypatch.setattr(repo_module, 'ReleaseExport', fail)

        with pytest.raises(ValueError, match='the export failed'):
            logged("""\
------------------------------------------- UPDATE PACKS -------------------------------------------
INFO | UPDATE PACKS
------------------------------------------ RELEASE EXPORT ------------------------------------------
INFO | RELEASE EXPORT
""", lambda: gen.run())
        with pytest.raises(RuntimeError, match='Repo.run'):
            gen.commit()
