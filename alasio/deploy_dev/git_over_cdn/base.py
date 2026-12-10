"""
The state every step of a repo of the git-over-cdn server shares.

One config generates one workspace, the folder of the repo in the pack folder of
the run directory:

    {run directory}/pack/{Author}_{Repo}_{Branch}/

The workspace is a generation of update packs:

    latest.json                     the barrier a client switches version at
    manifest.json                   the contract of the generation
    {latest}/info.json              the audit summary, the client does not read it
    {latest}/{old}.zip              pack-{latest}.pack + pack-{latest}.idx
    .repo/                          the working tree of the latest version, an
                                    operator copies a release from it (private)

This module only names the tree and the window of versions: it writes nothing.
The steps of the flow read the folders from here, and they declare every file
they use through touch(), the record the cleanup of the base reads:

- RepoPack builds or keeps {latest}/{old}.zip for every old version of the
  window, and touches it either way;
- repo_export.ReleaseExport writes the working tree of the latest version to
  .repo, and touches every file of it;
- RepoLatest writes info.json and latest.json, and the manifest step writes
  manifest.json;
- Repo.commit() ends with base.cleanup.run(), which removes every file and
  folder of the workspace the run did not touch: the previous generation, a zip
  that left the window, an orphan manifest of an earlier failure.

The steps do not clone the repo and do not open it: the clone is an input,
opened by the caller (PackRepo clones and fetches it, then reads it with
read_lazy), and nothing here writes to it.

The clock of a build is the commit itself: latest_time reads the committer time
of the latest commit, in the timezone the commit records, and never the clock of
the machine that runs the build. The zip date_time of every member and the
`time` of latest.json both come from it, so the same commit always produces the
same bytes and a run that changes nothing does not refresh the barrier.

Usage:
    from alasio.deploy_dev.pack_server.pack_repo import PackRepo
    from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig
    from alasio.deploy_dev.git_over_cdn.base import GitOverCdnBase

    config = GitOverCdnConfig('LmeSzinc_AzurLaneAutoScript_master.yaml')
    repo = PackRepo(config.data).run()
    base = GitOverCdnBase(repo, config.data)
    base.zip_file(base.lookback_commit[0])
"""

from datetime import datetime, timedelta

from alasio.deploy_dev.pack_server.cleanup import WorkspaceCleanup
from alasio.deploy_dev.pack_server.lookback import PackRepoLookback
from alasio.deploy_dev.pack_server.manifest import MANIFEST_FILE, split_paths
from alasio.ext import env
from alasio.ext.cache import cached_property
from alasio.git.file.exception import ObjectBroken

# folder of the repos in the run directory, the parent of every workspace
PACK_FOLDER = 'pack'

# the MS-DOS date of the ZIP format starts at 1980-01-01, an earlier timestamp
# cannot be stored in a member
ZIP_MIN_YEAR = 1980
ZIP_MIN_DATE_TIME = (ZIP_MIN_YEAR, 1, 1, 0, 0, 0)

# the epoch the commit time is measured from, a naive datetime that is used as
# it is: the commit time is already shifted by the timezone of the commit
EPOCH = datetime(1970, 1, 1)


def _format_time(moment):
    """
    Format a datetime as the value latest.json carries and a ZipInfo accepts.

    The fields are written one by one rather than with strftime('%Y-%m-%d ...'):
    the year of strftime is not zero padded before 1000 on every platform, and
    the string must be the same on Windows, Mac and Linux for the bytes of a
    generation to be stable.

    Args:
        moment (datetime): Naive datetime, the local time of a commit

    Returns:
        str: 'YYYY-MM-DD HH:MM:SS'
    """
    return (
        f'{moment.year:04d}-{moment.month:02d}-{moment.day:02d} '
        f'{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}'
    )


class GitOverCdnBase:
    """
    The workspace of one repo, the window of versions, and the record of what
    the run used, shared by the steps.

    Attributes:
        cleanup (WorkspaceCleanup): The files this run touched, and the removal
            of everything else; touch() delegates to it, and Repo.commit() calls
            cleanup.run(), the one entry of the removal
    """

    def __init__(self, repo, config):
        """
        Args:
            repo (GitRepo): Clone of the repo, opened by the caller
                (PackRepo.run(), which reads it lazily)
            config (GitOverCdnModel): Config of the repo

        Raises:
            ConfigError: If the workspace name is not a single safe path component
        """
        self.repo = repo
        self.config = config
        # created here, so the folder name is checked before anything is written
        # and every step of the run touches the same record
        self.cleanup = WorkspaceCleanup(self.workspace)

    def touch(self, file):
        """
        Record one file this run uses, so cleanup.run() keeps it.

        Every step declares what it reads or writes: a zip it kept, a zip it
        built, info.json, the manifest, latest.json. cleanup.run() removes every
        file of the workspace that was not touched, so a step that forgets one
        loses it on the next commit.

        Args:
            file (str | PathStr): Absolute path of a file below the workspace

        Raises:
            ValueError: If the path is not a file of the workspace: the workspace
                itself, a path of another tree, a relative path, a '..' segment,
                or a name the path rules of the project refuse
        """
        self.cleanup.touch(file)

    def touched(self):
        """
        The paths this run declared, relative to the workspace.

        Returns:
            set[str]: '/'-separated paths relative to the workspace, a copy, as
                cleanup.run() reads them
        """
        return self.cleanup.touched()

    def repo_manifest(self):
        """
        The entries of the run, split into the published and the private ones.

        The set touch() fills is the whole truth of a run: every file a step
        read or wrote. This accessor hands it out in the form the manifest of
        the generation is written of (see manifest.split_paths): the tmp files
        of an interrupted run and the files of the record are not entries of it,
        and a path with a '.' or '_' segment is private. The split is computed
        here and nowhere else, so the contract of the generation and the cleanup
        read one rule.

        Returns:
            tuple[list[str], list[str]]: (files, private), '/'-separated paths
                relative to the workspace, both sorted. The files are the ones a
                mirror publishes; the private ones stay on the disk of the
                generator
        """
        return split_paths(self.cleanup.touched())

    @cached_property
    def workspace(self):
        """
        Folder of the repo in the pack folder: pack/{Author}_{Repo}_{Branch}

        Every step writes under this folder, and the publication mirrors it to
        the server, so the name is a single path component, see
        GitOverCdnModel.workspace_name.

        Returns:
            PathStr: Absolute path of the folder

        Raises:
            ConfigError: If the name is not a single safe path component
        """
        return env.PROJECT_ROOT.joinpath(PACK_FOLDER).joinpath(self.config.workspace_name)

    @cached_property
    def lookback(self):
        """
        The window of versions, computed by the lookback of the pack server.

        Returns:
            PackRepoLookback: The lookback of the repo, read from the config
        """
        return PackRepoLookback(self.repo, self.config)

    @cached_property
    def latest_commit(self):
        """
        The latest version, the commit a client updates to.

        Returns:
            str: Head of the branch of RepoConfig.Branch

        Raises:
            ValueError: If the repo has no such branch
        """
        return self.lookback.latest_commit

    @cached_property
    def _latest_datetime(self):
        """
        The commit time of the latest version, as one value of the build.

        The two views of the clock, latest_time and zip_time, are derived from
        this datetime: neither re-reads the commit, and neither can drift from
        the other, which is what makes the zip date_time and the `time` of
        latest.json the same value by construction.

        The datetime is naive because the commit already records its own
        timezone: the offset of the commit is in the value, and applying the
        timezone of the machine that builds would move the clock of a version
        with the machine that builds it.

        Returns:
            datetime: Naive local time of the commit

        Raises:
            ValueError: If the latest commit has no usable commit time
        """
        sha1 = self.latest_commit
        try:
            obj = self.repo.cat(sha1)
        except KeyError as e:
            raise ValueError(
                f'Latest commit {sha1} is not in the repo of "{self.config.workspace_name}"') from e
        if obj.type != 1:
            raise ValueError(
                f'Latest commit {sha1} is not a commit of the repo of '
                f'"{self.config.workspace_name}", object type is {obj.type}')
        try:
            commit = obj.decoded
        except ObjectBroken as e:
            raise ValueError(f'Cannot read the commit time of {sha1}: {e}') from e
        try:
            return EPOCH + timedelta(seconds=commit.committer_time)
        except (OverflowError, OSError) as e:
            raise ValueError(
                f'Commit time of {sha1} is not a usable time: {commit.committer_time}') from e

    @cached_property
    def latest_time(self):
        """
        The commit time of the latest version, the one stable clock of a build.

        Read from the commit object itself (its own timezone offset), never from
        the clock of the machine that runs the build: the zip date_time of every
        member and the `time` of latest.json are both taken from this value, so
        the same commit always produces the same bytes and the remote never sees
        a barrier rewritten for a version that did not change.

        Returns:
            str: 'YYYY-MM-DD HH:MM:SS' in the commit's own timezone

        Raises:
            ValueError: If the latest commit has no usable commit time
        """
        return _format_time(self._latest_datetime)

    @cached_property
    def zip_time(self):
        """
        The ZIP DOS time of a member, from the same value latest_time names.

        Returns:
            tuple[int, int, int, int, int, int]: (year, month, day, hour,
                minute, second), the date_time of ZipInfo. A commit before 1980
                is clamped to 1980-01-01 00:00:00: the DOS field cannot hold it
        """
        moment = self._latest_datetime
        if moment.year < ZIP_MIN_YEAR:
            return ZIP_MIN_DATE_TIME
        return (moment.year, moment.month, moment.day, moment.hour, moment.minute, moment.second)

    @cached_property
    def lookback_commit(self):
        """
        The old versions of the window, the side a client updates from.

        Returns:
            list[str]: Commit sha1s, newest first, the latest is not in it
        """
        return self.lookback.lookback_commit

    @cached_property
    def window(self):
        """
        The versions of this run.

        Returns:
            list[str]: [latest] + lookback_commit
        """
        return [self.latest_commit, *self.lookback_commit]

    def version_folder(self, commit):
        """
        Folder of one version of the workspace.

        Args:
            commit (str): Version sha1

        Returns:
            PathStr: {workspace}/{commit}
        """
        return self.workspace.joinpath(commit)

    def zip_file(self, old):
        """
        The update pack a client downloads to reach the latest version.

        The file is named after the old version a client runs, and it lives in
        the folder of the latest one, see the client contract.

        Args:
            old (str): Old version sha1, the side a client updates from

        Returns:
            PathStr: {workspace}/{latest}/{old}.zip
        """
        return self.version_folder(self.latest_commit).joinpath(f'{old}.zip')

    @cached_property
    def manifest_file(self):
        """
        The contract of the generation of the workspace.

        One file for the workspace, not one per version: the contract names the
        files of the generation that is current, and a mirror replaces it when a
        new generation lands. The key is the one the pack server publishes, so a
        reader of a workspace finds the contract in one place whichever server
        generated it.

        Returns:
            PathStr: {workspace}/manifest.json
        """
        return self.workspace.joinpath(MANIFEST_FILE)

    def info_file(self, version):
        """
        The audit summary of one version of the workspace.

        Args:
            version (str): Version sha1

        Returns:
            PathStr: {workspace}/{version}/info.json
        """
        return self.version_folder(version).joinpath('info.json')
