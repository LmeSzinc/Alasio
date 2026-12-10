"""
Export the working tree of a version of the git-over-cdn server: .repo.

A generation of this server is a set of update packs, and a client downloads a
zip and resets its git tree to the version it carries. A release, however, is a
folder an operator copies out of the workspace, and it needs the source tree of
the version itself:

    {workspace}/.repo    the working tree of the latest version, with
                         config/deploy.yaml (the copy of the template of the
                         version) when the version carries the template

The layout is the one the pack server exports (pack_server.repo_export): the
same folder name, the same two files of the deploy config, so an operator copies
`.repo/*` into a release whichever server generated it. The difference is the
source: this server has no pack to unpack, so the working tree is the reset of
the version in the clone the flow was given (GitReset.git_reset_hard), written
into the folder of the release. The deploy config is the blob of the template
of the version, never a file the tree of an earlier run left on the disk: the
release is the version, and a version without the template has no deploy config.
There is no `.dep` tree: a config of this server declares no dependency pack
channel, so there is no site-packages tree to export.

The export is a step of the generation (repo.Repo.run), not of the publication:
a tree that cannot be exported fails the run, latest.json keeps naming the
previous version, and nothing of the run is uploaded. Every file the export uses
is touched (GitOverCdnBase.touch), so the cleanup of the workspace keeps it; a
file an earlier export left that the version does not have is removed by the
cleanup of the run.

A run over a tree that is already current writes nothing: the reset leaves the
files that hold the content of the version untouched.

Usage:
    from alasio.deploy_dev.git_over_cdn.repo_export import ReleaseExport

    export = ReleaseExport(base)
    export.run()
"""

from alasio.deploy_dev.pack_server.repo_export import DEPLOY_CONFIG, DEPLOY_TEMPLATE, REPO_DIR
from alasio.ext.cache import cached_property
from alasio.ext.path.atomic import atomic_read_bytes, atomic_write
from alasio.logger import logger


class ReleaseExport:
    """
    Export the working tree of one version to {workspace}/.repo.

    The version is the one latest.json of the run will carry, read from the base
    and never from the barrier on the disk: the barrier is written after this
    step, and a release of the previous version must not be exported for it.

    Usage:
        export = ReleaseExport(base)
        export.run()
    """

    def __init__(self, base):
        """
        Args:
            base (GitOverCdnBase): Workspace and window of the repo, its repo is
                the clone the flow was given and nothing here writes to it
        """
        self.base = base

    @cached_property
    def version(self):
        """
        The version the tree is exported of.

        Returns:
            str: Commit sha1 of the latest version

        Raises:
            ValueError: If the repo has no branch to pack
        """
        return self.base.latest_commit

    @cached_property
    def repo_root(self):
        """
        Folder of the working tree of the release: {workspace}/.repo

        Returns:
            PathStr: Absolute path of the folder
        """
        return self.base.workspace.joinpath(REPO_DIR)

    @cached_property
    def filelist(self):
        """
        The files of the version, in the order git lists the tree.

        Returns:
            dict[str, FileEntry]: {path: entry}, '/'-separated paths relative
                to the root of the tree; a submodule is not a file of this repo
                and is not listed

        Raises:
            KeyError: If the commit or one of its trees is not in the repo
        """
        return self.base.repo.list_files(self.version)

    def run(self):
        """
        Write the working tree of the version, and the deploy config of it.

        The files are declared on the base before the tree is written: a path
        the rules of the workspace refuse fails the run before a file of it
        lands on the disk, where the cleanup of the workspace could not even
        keep it. The tree itself is not removed here: every file this run
        declares is kept by the cleanup of the flow (Repo.commit), which
        removes the files the version does not have.

        Raises:
            KeyError: If an object of the version is not in the repo
            ValueError: If a path of the version is not a file of the workspace
            OSError: If a file cannot be read or written
        """
        logger.info(
            f'Exporting the release tree of "{self.base.workspace.name}": '
            f'version={self.version}')
        for path in self.filelist:
            self.base.touch(self.repo_root.joinpath(path))
        # the reset of the version: the working tree a checkout of the clone
        # produces, written into the folder of the release
        self.base.repo.git_reset_hard(self.version, target=self.repo_root)
        logger.info(
            f'Exported the working tree of {self.version} to "{self.repo_root}": '
            f'{len(self.filelist)} files')
        touched = len(self.filelist) + self._write_deploy_config()
        logger.info(f'Touched {touched} release files of "{self.repo_root}"')

    def plan(self):
        """
        Report the tree run() would export, and write nothing.

        The files of the version are declared through base.touch(), in memory
        only: the record of the base is what the cleanup reads, so a plan that
        did not declare them would report the tree of a warm workspace as stale.
        The content of the files is not compared here, the run does that: one
        line names the version and the count of its files.

        Raises:
            KeyError: If an object of the version is not in the repo
            ValueError: If a path of the version is not a file of the workspace
        """
        for path in self.filelist:
            self.base.touch(self.repo_root.joinpath(path))
        logger.info(
            f'Would export the working tree of {self.version} to "{self.repo_root}": '
            f'{len(self.filelist)} files')
        self._plan_deploy_config()

    def _deploy_config_content(self):
        """
        The deploy config of the release, read from the template of the version.

        The template is a file of the version, so its content comes from the
        blob of the commit and never from the copy the tree just got: the
        release is the version, and a file an earlier run left on the disk is
        not its source.

        Returns:
            bytes: Content of the deploy config, None when the version carries
                no template

        Raises:
            KeyError: If the template blob is not in the repo
        """
        entry = self.filelist.get(DEPLOY_TEMPLATE)
        if entry is None:
            logger.info(
                f'The version has no {DEPLOY_TEMPLATE}, no deploy config is exported')
            return None
        return bytes(self.base.repo.cat(entry.sha1).decoded)

    def _write_deploy_config(self):
        """
        Write the deploy config of the release, unless the target holds it.

        A version without the template is not an error here, unlike the pack
        server's export: this channel serves mods of the old chain, and a mod
        that never shipped the template has no release config to write.

        Returns:
            int: 1 when the deploy config is a file of the run, 0 when the
                version has no template

        Raises:
            KeyError: If the template blob is not in the repo
            OSError: If a file cannot be read or written
        """
        content = self._deploy_config_content()
        if content is None:
            return 0
        target = self.repo_root.joinpath(DEPLOY_CONFIG)
        self.base.touch(target)
        try:
            current = atomic_read_bytes(target)
        except FileNotFoundError:
            current = None
        if current == content:
            logger.info(f'Deploy config exists, skipped: "{target}"')
        else:
            logger.info(f'Write deploy config of {self.version}: "{target}"')
            atomic_write(target, content)
        return 1

    def _plan_deploy_config(self):
        """
        Report the deploy config run() would write, and write nothing.

        Raises:
            KeyError: If the template blob is not in the repo
        """
        content = self._deploy_config_content()
        if content is None:
            return
        target = self.repo_root.joinpath(DEPLOY_CONFIG)
        self.base.touch(target)
        try:
            current = atomic_read_bytes(target)
        except FileNotFoundError:
            current = None
        if current == content:
            logger.info(f'Deploy config exists, skipped: "{target}"')
        else:
            logger.info(f'Would write deploy config of {self.version}: "{target}"')
