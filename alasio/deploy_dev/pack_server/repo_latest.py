"""
Publish the version of the repo tree (step 7).

The version a client runs is the one packrepo/latest.pack names:

    {workspace}/packrepo/latest.pack

The file carries the latest version and the checksum of its index pack (see
alasio.deploy.pack.packdep). It is the publication barrier of the run: every
pack of the version is on the disk before it is written, and a client that reads
a new latest.pack finds the complete packs of the version it switches to. A
failed run never writes it, so the previous version keeps serving the clients
until a run completes.

The files of the versions that are not the latest one are removed after the
barrier: the folder of the version that was the latest one in an earlier run is
the leftover of the run, no latest.pack links its packs anymore, and the folder
would pile up on the disk for every version of the repo. The removal is the one
of the workspace (base.cleanup.run()), it runs right after this file is
written, see repo.

Usage:
    from alasio.deploy_dev.pack_server.repo_base import RepoBase
    from alasio.deploy_dev.pack_server.repo_latest import RepoLatest
    from alasio.deploy_dev.pack_server.repo_pack import RepoPack

    base = RepoBase(repo, config.data)
    pack = RepoPack(base, dep)
    pack.run()
    latest = RepoLatest(base, pack)
    latest.run()
"""

import msgspec

from alasio.deploy.pack.server_file import LatestInfo
from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, atomic_write
from alasio.logger import logger

# the name of the barrier in the packrepo folder of the workspace
LATEST_FILE = 'latest.pack'

# What reading a barrier of a broken file raises: the pack formats raise a
# ValueError, a format that decodes with msgspec raises the error of msgspec,
# which is a ValueError only on the msgspec that derives it from one
READ_ERRORS = (msgspec.DecodeError, ValueError)


class LatestRecord:
    """
    The barrier of one generation, the record a client switches version at.

    The two servers write different formats: pack_server the version followed by
    the checksum of its index pack, git-over-cdn a commit with its time. The
    steps after the barrier read the record instead of the format: version and
    checksum name the generation, data is the file a mirror serves, and
    parse_data() reads a copy of a barrier back into the values it carries. The
    manifest and the upload therefore never know which server wrote the bytes,
    and a copy of a barrier is compared by its values, not by its encoding.

    Attributes:
        file (PathStr): The barrier of the workspace, a value of every subclass
        version (str): The version a client switches to
        checksum (str): The digest that binds the barrier to its contract
        data (bytes): Content of the barrier file
        info (LatestInfo): The values data carries
    """

    @classmethod
    def parse_data(cls, data):
        """
        Read the values of a barrier of this format.

        Args:
            data (bytes): Content of a barrier file

        Returns:
            LatestInfo: The values the bytes carry

        Raises:
            ValueError: If the bytes are not a barrier of this format
            msgspec.DecodeError: If the bytes are not a barrier of a format that
                decodes with msgspec, on the msgspec that raises it outside of
                ValueError
        """
        raise NotImplementedError

    @cached_property
    def info(self):
        """
        The values of the barrier of this generation.

        Returns:
            LatestInfo: What data carries
        """
        return self.parse_data(self.data)

    def barrier_matches(self, data):
        """
        Whether a copy of a barrier is the barrier of this generation.

        The values the format carries decide, never the bytes: the same version
        written again by a run of the same generation is the same barrier. A
        copy that cannot be read as a barrier of this format is not this one.

        Args:
            data (bytes): Content of the copy

        Returns:
            bool: True when the copy carries the values of this record
        """
        try:
            return self.parse_data(data) == self.info
        except READ_ERRORS:
            # a truncated file, a JSON of another shape, another server's format
            return False


class RepoLatest(LatestRecord):
    """
    latest.pack, the barrier a client switches version at.

    One format, one class, two sources of the same bytes: the generation this
    run makes (`pack` given, run() writes the file) and the generation a
    workspace holds (only the file given, the bytes are read back). A
    publication of a generation another machine made needs the second; the flow
    of this machine needs the first, and both answer the same version and
    checksum because those are fields of the parsed file.

    Attributes:
        file (PathStr): The barrier of the workspace
        pack (RepoPack): The repo tree packs of the generation, None for a
            record read back from the disk
    """

    def __init__(self, source, pack=None):
        """
        Args:
            source (RepoBase | str | PathStr): The base of the generation this
                run makes, whose packrepo folder holds the barrier; or the path
                of a barrier a workspace holds, which is read back
            pack (RepoPack, optional): The repo tree packs of the run after its
                run(), its pack is the version to publish. None for a record
                read back from the disk. Defaults to None
        """
        if isinstance(source, str):
            # a barrier read back from a workspace: a publication of a
            # generation another machine made, which needs no generator
            self.file = PathStr.new(source)
            self.base = None
            self.pack = None
        else:
            self.base = source
            self.file = source.packrepo_folder.joinpath(LATEST_FILE)
            self.pack = pack

    @classmethod
    def parse_data(cls, data):
        """
        Read a latest.pack file.

        Args:
            data (bytes): Content of the file

        Returns:
            LatestInfo: The version and the checksum the file carries

        Raises:
            PackDecodeError: If the content is not a latest.pack file
        """
        return LatestInfo.parse(data)

    @cached_property
    def data(self):
        """
        The bytes of the barrier.

        The pack of the run decides both values when there is one, so a run
        whose packs were not generated has no barrier to write; a record read
        back from the disk answers the bytes the workspace holds.

        Returns:
            bytes: Content of latest.pack

        Raises:
            RuntimeError: If the packs of the run were not generated
            FileNotFoundError: If the workspace holds no barrier, for a record
                read back from the disk
        """
        if self.pack is None:
            return atomic_read_bytes(self.file)
        pack = self.pack.pack
        if pack is None:
            raise RuntimeError('RepoPack.run() must be called before RepoLatest.data')
        return pack.latest_pack(self.pack.kept_checksum)

    @cached_property
    def version(self):
        """
        The version a client switches to.

        Returns:
            str: The version latest.pack names
        """
        return self.info.version

    @cached_property
    def checksum(self):
        """
        The checksum that binds the barrier to the index pack of its version.

        Returns:
            str: Hex sha1 of the index pack of the version
        """
        return self.info.checksum

    def run(self):
        """
        Write latest.pack: the latest version and its index pack checksum.

        The file is written on every run: it is the small file the clients read
        the published version from. A run that kept the full pack of an earlier
        run passes the checksum of the kept file, see RepoPack.run().

        Returns:
            LatestInfo: The version and the index pack checksum the file carries

        Raises:
            RuntimeError: If the record was read back from the disk, or the repo
                tree packs were not generated
            OSError: If latest.pack cannot be written
        """
        if self.pack is None:
            raise RuntimeError(
                f'"{self.file}" has no generation to write: the record was read '
                f'back from the disk, or built without the RepoPack of a run')
        data = self.data
        file = self.file
        self.base.touch(file)
        logger.info(f'Writing latest info: version={self.version}, "{file}"')
        atomic_write(file, data)
        return self.info
