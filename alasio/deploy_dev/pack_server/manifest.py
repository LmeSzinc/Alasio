"""
The manifest of a workspace: what a run publishes and what it keeps private.

The pack server generates one workspace per repo and mirrors it to one or more
static hosts (see publish). The mirror is the workspace as it is, so the
manifest is the one place that says which entries of that tree are served to
the clients. The record is two files, each one written for its reader:

    {workspace}/manifest.json    the published contract: Manifest
    {workspace}/.manifest.json   the local record: LocalManifest

- files: the entries of the run that are published, relative to the workspace.
  A mirror serves exactly these entries, and the uploader reads no other list;
- private: the entries that stay on the disk of the generator, e.g. the wheel
  cache in .wheel_cache/. They are never uploaded, so a reader of a mirror has
  no use of them.

Two files rather than two lists of one file: the uploader mirrors the published
file as it is, without reading a field, filtering an entry or encoding a second
copy of the bytes, so the object of a mirror is byte for byte the file of the
disk. A list only the local side needs stays on the local side.

The split is decided by the generator, once: a path below one of the folders
this server writes for itself is private (PRIVATE_FOLDERS: the wheel cache and
the two release trees), everything else is published. The rule is a list of
folders and not a property of a name, so a file or a folder whose name happens
to start with '.' or '_' inside a published tree is published as it is. The
uploader and the cleaner read the list of their own file, they do not classify
a path of their own, so the rule lives in one place only.

The local record is also the record of what the cleanup of the run keeps: the
workspace is cleaned by RepoBase.cleanup.run() against the same set of touched
files the two lists come from, so a cache entry survives the runs that still
fetch it and goes away with the run that stops. Both files are written with the
publication barrier, see repo.Repo.commit(): they name the version latest.pack
serves, so a manifest and a barrier of two different runs are never paired.

generated_at is the time the published contract was first written for its
version, not the time of the last write: a run that changes nothing writes
nothing, and the field keeps meaning "when this generation started". It is an
audit value, no decision is taken from it.

The record is written by ManifestWriter, the step shared by the two servers
(pack_server and git-over-cdn): it takes the split from the base, names the
published files and the barrier, and writes both files of the record, so a
workspace of either server carries a manifest.json and a .manifest.json. Each
server supplies the file of the contract and its barrier; the rule of the lists
lives here once.

Usage:
    from alasio.deploy_dev.pack_server.manifest import ManifestWriter

    ManifestWriter(
        base,
        latest=repo_latest,
    ).run()
"""

import time
from typing import List

import msgspec

from alasio.ext.file.jsonfile import json_dumps
from alasio.ext.path.atomic import atomic_read_bytes, atomic_write, is_tmp_file
from alasio.ext.path.calc import subpath_to, to_posix
from alasio.logger import logger

# the file of the published contract in the workspace, and the object key of it
# on a mirror: {Prefix}/{workspace}/manifest.json
MANIFEST_FILE = 'manifest.json'

# the file of the local record in the workspace. The dot marks a private path
# by the same rule as the cache folder: the workspace mirrors to the server as
# it is, and this file is not one a mirror serves
LOCAL_MANIFEST_FILE = '.manifest.json'

# the files the record of a generation is written in. Neither is an entry of
# its lists: the published one is the contract itself, which the uploader puts
# last on its own, and the local one never leaves the disk
MANIFEST_FILES = (MANIFEST_FILE, LOCAL_MANIFEST_FILE)

# the format version of the published contract, bumped when a reader of an
# older schema cannot take the file (a new field with a default does not need
# one)
MANIFEST_SCHEMA = 1

# the format version of the local record, independent from the one above: the
# file is read by the generator and the operator of the run only, so its format
# may change without touching the contract of a mirror
LOCAL_MANIFEST_SCHEMA = 1

# the folders of a workspace that stay on the disk of the generator: the cache
# of the downloaded wheels, and the wheel cache of the layout an older run wrote
# (the underscore), plus the two release trees an operator copies. Only these
# names are private, and only as the first segment of a path: a '.' or '_' name
# deeper in a published tree is the name of a file of the version, and dropping
# it from a mirror would lose a file a client may ask for. The folders are
# written by repo_base (WHEEL_CACHE_FOLDER) and repo_export (REPO_DIR, DEP_DIR),
# the test pins the three names against these values
PRIVATE_FOLDERS = ('.wheel_cache', '_wheel_cache', '.repo', '.dep')


def is_private_path(path):
    """
    Whether a workspace-relative path is kept off the mirror.

    The first segment of the path decides, against PRIVATE_FOLDERS: a path
    below one of the folders the server writes for itself is private, anything
    else is published, whatever the other segments are called. The rule is a
    list of the folders of this server rather than a property of a name, so a
    workspace or a tree whose name begins with '.' or '_' is not silently
    dropped from a mirror, and a file of a version that begins that way is
    still served.

    The files of the record (MANIFEST_FILES) are not classified here:
    split_paths() drops them before it asks, they are the record of the run and
    not a file of it.

    Args:
        path (str): '/'-separated path relative to the workspace

    Returns:
        bool: True when the path is private
    """
    return path.partition('/')[0] in PRIVATE_FOLDERS


def is_temp_path(path):
    """
    Whether a path is the tmp file of an interrupted write.

    Args:
        path (str): '/'-separated path relative to the workspace

    Returns:
        bool: True when the file name is a tmp name, e.g. x.yaml.sTD2kF.tmp
    """
    return is_tmp_file(path.rpartition('/')[2])


def split_paths(paths):
    """
    Split the paths of a run into the published ones and the private ones.

    The two files the record is written in and the tmp files of an interrupted
    write are entries of neither list: the first are the record itself, the
    second are not files of the run at all (the atomic writes never leave one
    at a final path).

    Args:
        paths (Iterable[str]): '/'-separated paths relative to the workspace

    Returns:
        tuple[list[str], list[str]]: (files, private), both sorted so the
            manifest of an unchanged run is the same bytes
    """
    files = []
    private = []
    for path in paths:
        if path in MANIFEST_FILES or is_temp_path(path):
            continue
        target = private if is_private_path(path) else files
        target.append(path)
    return sorted(files), sorted(private)


def _decode(data, cls, schema):
    """
    Decode a manifest file of one of the two formats.

    Args:
        data (bytes): Content of the file
        cls (type): Manifest or LocalManifest
        schema (int): Format version the class reads

    Returns:
        ManifestBase: The decoded manifest

    Raises:
        msgspec.DecodeError: If the content is not a manifest of this schema: a
            broken file, a JSON document of another shape, or a file of another
            format version
    """
    manifest = msgspec.json.decode(data, type=cls)
    if manifest.schema != schema:
        raise msgspec.ValidationError(
            f'{cls.__name__} schema {manifest.schema}, expected {schema}')
    return manifest


class ManifestBase(msgspec.Struct):
    """
    The identity a generation has in both files of its record.

    The published contract and the local record are paired by these fields: a
    reader that holds both checks they name the same generation, and a pair of
    two runs is never taken for one.

    The file is read and written here, once, for both formats: from_file(),
    dump() and write() are the same file I/O whatever the class holds. A
    subclass provides the fields of its format (build()) and decode(), which
    checks the format version of the file, and overrides keep_from() when its
    file carries a value that outlives a rewrite, see Manifest.

    Attributes:
        schema (int): Format version of the file, MANIFEST_SCHEMA or
            LOCAL_MANIFEST_SCHEMA
        channel (str): Name of the workspace, the first segment of the object
            key of every file of it
        version (str): Version latest.pack serves, the barrier of the run
        checksum (str): Index pack checksum latest.pack carries, hex string
    """

    schema: int
    channel: str
    version: str
    checksum: str

    def keep_from(self, current):
        """
        Keep the values of the file on the disk that this manifest does not set.

        write() calls this before it compares the content: a file that names the
        same generation is the base of this write, so a value the run does not
        decide itself stays as the file holds it. The local record has no such
        value, the published contract keeps its generated_at.

        Args:
            current (bytes): Content of the file, None when it is missing
        """

    def dump(self):
        """
        Encode the manifest as the content of its file.

        The fields are written in the order of the struct and the lists are
        sorted by build(), so the bytes of an unchanged generation are the same
        bytes: a run that changes nothing does not rewrite the file, and an
        uploader that compares content does not upload it again.

        Returns:
            bytes: Content of the manifest file
        """
        # msgspec has no indented encoder, the file is small and read by a
        # person as often as by a program: the json of the project writes it
        return json_dumps(msgspec.to_builtins(self))

    @classmethod
    def from_file(cls, file):
        """
        Read a manifest of this format from a file.

        Args:
            file (str): Path of the manifest

        Returns:
            ManifestBase: The manifest of the file, an instance of the class
                this is called on

        Raises:
            FileNotFoundError: If the file is not there yet
            msgspec.DecodeError: If the file is not a manifest of this format,
                see decode
        """
        return cls.decode(atomic_read_bytes(file))

    def outcome(self, file):
        """
        What write() would do to one path: the bytes it would leave, and whether
        the file changes.

        The file on the disk is the base of the write only when it names the
        same generation, see keep_from: the answer here is the one write() acts
        on, so a plan that reports it cannot disagree with the write it plans.

        Args:
            file (str): Path of the manifest

        Returns:
            tuple[bytes, bool]: Content the file would hold, and True when
                write() would replace the file
        """
        try:
            current = atomic_read_bytes(file)
        except FileNotFoundError:
            current = None
        self.keep_from(current)
        data = self.dump()
        return data, current != data

    def write(self, file):
        """
        Write the manifest to a file, unless the file already holds it.

        A file of another generation, or one that is broken, is replaced. A file
        that already holds this manifest is left as it is, so a run that changes
        nothing does not touch it and an uploader that compares content does not
        upload it again.

        Args:
            file (str): Path of the manifest, created with its folder

        Returns:
            bool: True when the file was written, False when it already held
                this manifest
        """
        data, written = self.outcome(file)
        if not written:
            return False
        atomic_write(file, data)
        return True


class Manifest(ManifestBase):
    """
    The published contract of one generation: the files a mirror serves.

    It is the file an uploader mirrors as it is and the file a cleaner reads to
    know what to keep, so it names the published half only. The files that stay
    on the disk of the generator are in LocalManifest, the record of the same
    generation next to this one.

    Attributes:
        generated_at (int): Unix time the manifest of this version was first
            written, kept across rewrites of the same generation
        files (List[str]): Published files, '/'-separated, relative to the
            workspace, sorted
    """

    generated_at: int
    files: List[str]

    @classmethod
    def build(cls, channel, version, checksum, files, generated_at=None):
        """
        Build the published contract of a run.

        Args:
            channel (str): Name of the workspace
            version (str): Version latest.pack serves
            checksum (str): Index pack checksum of that version
            files (Iterable[str]): Published files, see split_paths
            generated_at (int, optional): Time the generation started, the
                current time when None. Defaults to None

        Returns:
            Manifest: The manifest
        """
        return cls(
            schema=MANIFEST_SCHEMA,
            channel=channel,
            version=version,
            checksum=checksum,
            generated_at=int(time.time()) if generated_at is None else generated_at,
            files=sorted(files),
        )

    @classmethod
    def decode(cls, data):
        """
        Decode the content of a published manifest file.

        Args:
            data (bytes): Content of the file

        Returns:
            Manifest: The decoded manifest

        Raises:
            msgspec.DecodeError: If the content is not a published manifest of
                this schema, see _decode
        """
        return _decode(data, cls, MANIFEST_SCHEMA)

    def keep_from(self, current):
        """
        Keep the generated_at of the generation the file already holds.

        The file is the base of this write only when it names the same version
        and checksum: the start time of a generation does not move because the
        run of today read the same files. A file that is missing, broken or of
        another generation is replaced as it is.

        Args:
            current (bytes): Content of the file, None when it is missing
        """
        if current is None:
            return
        try:
            existing = self.decode(current)
        except msgspec.DecodeError:
            # a broken file is not a base, the run writes its own
            return
        if (existing.version, existing.checksum) == (self.version, self.checksum):
            self.generated_at = existing.generated_at


class LocalManifest(ManifestBase):
    """
    The local record of one generation: the files that stay on the disk.

    The file is written next to the published contract, in the workspace, and
    never leaves it: it is the record of the cache of the generator, the one a
    person reads to see which entries survive a generation and which retire.
    The published half is not repeated here, the contract next to this file
    holds it.

    Attributes:
        private (List[str]): Files that are not published, '/'-separated,
            relative to the workspace, sorted
    """

    private: List[str]

    @classmethod
    def build(cls, channel, version, checksum, private):
        """
        Build the local record of a run.

        Args:
            channel (str): Name of the workspace
            version (str): Version latest.pack serves
            checksum (str): Index pack checksum of that version
            private (Iterable[str]): Private files, see split_paths

        Returns:
            LocalManifest: The record
        """
        return cls(
            schema=LOCAL_MANIFEST_SCHEMA,
            channel=channel,
            version=version,
            checksum=checksum,
            private=sorted(private),
        )

    @classmethod
    def decode(cls, data):
        """
        Decode the content of a local record file.

        Args:
            data (bytes): Content of the file

        Returns:
            LocalManifest: The decoded record

        Raises:
            msgspec.DecodeError: If the content is not a local record of this
                schema, see _decode
        """
        return _decode(data, cls, LOCAL_MANIFEST_SCHEMA)


def _relative_to(workspace, file):
    """
    The path of a file relative to the workspace, '/'-separated.

    Args:
        workspace (str | PathStr): Folder of the channel
        file (str | PathStr): File below it

    Returns:
        str: Path relative to the workspace

    Raises:
        ValueError: If the file is not below the workspace
    """
    relative = subpath_to(to_posix(str(file)), to_posix(str(workspace)))
    if not relative:
        raise ValueError(f'"{file}" is not a file below the workspace "{workspace}"')
    return relative


class ManifestWriter:
    """
    Write the record of one generation: {workspace}/manifest.json and
    {workspace}/.manifest.json, both of them, for both servers.

    The shape of a record is fixed, so the writer takes no path for it:
    pack_server's barrier is packrepo/latest.pack and git-over-cdn's is
    latest.json, but the two files that name the generation are the same two in
    both workspaces.

    - manifest.json is the published contract: the files a mirror serves, the
      barrier included, the contract itself never;
    - .manifest.json is the local record: the files of the workspace that stay
      off the mirror, e.g. the wheel cache of pack_server. A server without such
      a file writes an empty list, which is the honest answer: this generation
      keeps nothing back.

    The dot name makes the local record private, and split_paths() drops both
    files from the published half, so a mirror never receives the local record.

    The barrier is the one argument besides the workspace: the flow that owns
    that step is the only one that knows it, and the record must name exactly
    the barrier it published. The published and private halves come from
    base.repo_manifest(), the same set the cleanup of the base keeps, so the
    record and the cleanup cannot drift apart.

    Attributes:
        file (PathStr): The published contract, {workspace}/manifest.json
        local_file (PathStr): The local record, {workspace}/.manifest.json
        manifest (Manifest): The contract written by run(), None until then
        local_manifest (LocalManifest): The local record written by run(), None
            until then
    """

    def __init__(self, base, latest):
        """
        Args:
            base (RepoBase | GitOverCdnBase): The workspace, its touch record,
                and the split of the run (repo_manifest())
            latest (LatestRecord): The barrier of the generation, a RepoLatest:
                its version and checksum are the identity of the contract, and
                its file is the barrier a mirror serves. Named by the contract
                whether or not the barrier step has touched it yet:
                git-over-cdn writes the contract before the barrier, pack_server
                after it
        """
        self.base = base
        self.latest = latest
        # both files of the record are fixed: the names are the ones
        # split_paths() drops from the published half, and the workspace is the
        # one place a reader of either server looks for them
        self.file = base.workspace.joinpath(MANIFEST_FILE)
        self.local_file = base.workspace.joinpath(LOCAL_MANIFEST_FILE)
        # the files written by run(), None until then
        self.manifest = None
        self.local_manifest = None

    def build(self):
        """
        Build the two records of the run, and write nothing.

        The published list is the one of base.repo_manifest(), the same set the
        cleanup of the run keeps: every published file, the barrier included,
        and the contract itself never. The barrier is named whether or not its
        step has touched it yet, so the contract of a generation is complete
        the moment it lands.

        Returns:
            tuple[LocalManifest, Manifest]: The local record and the published
                contract, in the order run() writes them

        Raises:
            ValueError: If the barrier is not below the workspace
        """
        workspace = self.base.workspace
        barrier = _relative_to(workspace, self.latest.file)

        published, private = self.base.repo_manifest()
        # the contract never names itself: it is the record of the generation,
        # not a file of it. split_paths() already keeps both record files out of
        # the published half, and this line is the same invariant where the
        # contract is built
        files = [path for path in published if path != MANIFEST_FILE]
        # the barrier is named whether or not its step touched it yet: a client
        # of the generation must find it, and its bytes are what the checksum
        # names
        if barrier not in files:
            files.append(barrier)

        local = LocalManifest.build(
            channel=workspace.name,
            version=self.latest.version,
            checksum=self.latest.checksum,
            private=private,
        )
        manifest = Manifest.build(
            channel=workspace.name,
            version=self.latest.version,
            checksum=self.latest.checksum,
            files=files,
        )
        return local, manifest

    def run(self):
        """
        Write the record of the run.

        The local record goes first, the published contract last: the file a
        mirror serves is the last file of the record to land on the disk. Every
        file written is touched, so the cleanup of the base keeps it whether
        the write changed the file or found it current.

        Returns:
            Manifest: The published contract written

        Raises:
            ValueError: If the barrier is not below the workspace
            OSError: If a file cannot be written
        """
        workspace = self.base.workspace
        local, manifest = self.build()
        local_written = local.write(self.local_file)
        self.base.touch(self.local_file)
        self.local_manifest = local

        written = manifest.write(self.file)
        self.base.touch(self.file)
        self.manifest = manifest

        logger.info(
            f'Manifest of "{workspace.name}": version={manifest.version}, '
            f'{len(manifest.files)} files, {len(local.private)} private')
        if local_written:
            logger.info(f'Write local manifest: "{self.local_file}"')
        else:
            logger.info(f'Local manifest exists, skipped: "{self.local_file}"')
        if written:
            logger.info(f'Write manifest: "{self.file}"')
        else:
            logger.info(f'Manifest exists, skipped: "{self.file}"')
        return manifest
