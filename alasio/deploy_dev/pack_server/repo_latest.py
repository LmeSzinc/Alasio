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

from alasio.deploy.pack.server_file import LatestInfo
from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, atomic_write
from alasio.logger import logger

# the name of the barrier in the packrepo folder of the workspace
LATEST_FILE = 'latest.pack'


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
        except ValueError:
            # a truncated file, a JSON of another shape, another server's format
            return False


class RepoLatestBase(LatestRecord):
    """
    A barrier of the pack server, read from the file a workspace holds.

    The format is the version followed by the twenty byte checksum of its index
    pack, so the two facts a contract pairs with are fields of the parsed file.
    A publication reads the record of the generation instead of its generator:
    this class is that record, and RepoLatest overrides data with the bytes a
    run generates and then writes.

    Attributes:
        file (PathStr): The barrier the workspace holds
    """

    def __init__(self, file):
        """
        Args:
            file (str | PathStr): Path of latest.pack, below the workspace
        """
        self.file = PathStr.new(file)

    @cached_property
    def data(self):
        """
        The bytes of the barrier, as the workspace holds them.

        Returns:
            bytes: Content of latest.pack

        Raises:
            FileNotFoundError: If the workspace holds no barrier
        """
        return atomic_read_bytes(self.file)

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


class RepoLatest(RepoLatestBase):
    """
    Publish the version of the repo tree, see the module docstring.

    Usage:
        latest = RepoLatest(base, pack)
        latest.run()
        latest.info   # the version and checksum the file carries
        latest.file   # the file that was written
    """

    def __init__(self, base, pack):
        """
        Args:
            base (RepoBase): Workspace and declarations of the repo
            pack (RepoPack): The repo tree packs of the run after its run(),
                its pack is the version to publish
        """
        super().__init__(base.packrepo_folder.joinpath(LATEST_FILE))
        self.base = base
        self.pack = pack

    @cached_property
    def data(self):
        """
        The bytes of the barrier: the version and the checksum of its index pack.

        The pack of the run decides both values, so a run whose packs were not
        generated has no barrier to write.

        Returns:
            bytes: Content of latest.pack

        Raises:
            RuntimeError: If the packs of the run were not generated
        """
        pack = self.pack.pack
        if pack is None:
            raise RuntimeError('RepoPack.run() must be called before RepoLatest.data')
        return pack.latest_pack(self.pack.kept_checksum)

    def run(self):
        """
        Write latest.pack: the latest version and its index pack checksum.

        The file is written on every run: it is the small file the clients read
        the published version from. A run that kept the full pack of an earlier
        run passes the checksum of the kept file, see RepoPack.run().

        Returns:
            LatestInfo: The version and the index pack checksum the file carries

        Raises:
            RuntimeError: If the repo tree packs were not generated
            OSError: If latest.pack cannot be written
        """
        data = self.data
        file = self.file
        self.base.touch(file)
        logger.info(f'Writing latest info: version={self.version}, "{file}"')
        atomic_write(file, data)
        return self.info
