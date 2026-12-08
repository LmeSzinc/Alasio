"""
The files a client reads: the info summary and the barrier it switches version at.

A generation of a repo ends with two files in the workspace:

    {workspace}/latest.json          the barrier: the commit a client updates to
    {workspace}/{latest}/info.json   the audit summary, the client does not read it

latest.json is the publication barrier: every zip of the version and the
manifest are on the disk before it is written, so a client that reads a new
commit always finds the artifacts it names. A failed run never writes it, and
the previous version keeps serving the clients.

The barrier is also the clock of the remote grace: its time is the commit time
of the version, never the clock of the machine, so the same commit always
produces the same bytes and a run that changes nothing does not rewrite the
file. A rewrite would refresh the mtime the remote retirement waits for, so run()
writes the file only when the bytes on the disk differ.

The barrier is the LatestRecord of the generation: version, checksum and data
are cached on the instance, so the manifest and the upload can name and spell
the barrier before they read the file, and barrier_matches() compares a copy of
a barrier with this one by the values its format carries.

info.json is derived from the window and the disk, never from the state of the
run: the same generation always writes the same bytes, and the kept/built
distinction is not in the file because it differs between a warm run and a cold
one and would make the file, and therefore its upload, differ every time.

The class does not clean the workspace: every file it writes is touched on the
base, and the flow calls base.cleanup.run() after the barrier.

Usage:
    from alasio.deploy_dev.git_over_cdn.repo_latest import RepoLatest

    latest = RepoLatest(base)
    latest.write_info()          # {latest}/info.json
    latest.data                  # the bytes the manifest names
    latest.run()                 # latest.json, the barrier
"""

import hashlib
import os

import msgspec

from alasio.deploy_dev.pack_server.repo_latest import LatestRecord
from alasio.ext.cache import cached_property
from alasio.ext.file.jsonfile import json_dumps
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, atomic_write
from alasio.ext.path.calc import subpath_to, to_posix
from alasio.logger import logger

# the barrier a client switches version at, in the workspace
LATEST_FILE = 'latest.json'

# the audit summary of a version, in the folder of that version
INFO_FILE = 'info.json'


class LatestInfo(msgspec.Struct):
    """
    The content of latest.json, the barrier a client switches version at.

    Attributes:
        commit (str): Commit sha1 a client updates to
        time (str): Commit time of that version, 'YYYY-MM-DD HH:MM:SS' in the
            timezone the commit records
    """

    commit: str
    time: str


class RepoLatest(LatestRecord):
    """
    latest.json, the barrier a client switches version at.

    One format, one class, two sources of the same bytes: the generation this
    run makes (`base` given, the values come from its latest commit, and run()
    writes the file) and the generation a workspace holds (only the file given,
    the bytes are read back). A publication of a generation another machine made
    needs the second, and it must not clone the repo to read a few bytes.

    The barrier is the last file of a generation: every zip and the manifest are
    on the disk before it is written, so a client that reads a new commit always
    finds what it names. run() writes the file only when the bytes on the disk
    differ, which keeps the mtime the remote grace is measured from.

    Attributes:
        file (PathStr): The barrier of the workspace
        base (GitOverCdnBase): The workspace and the version of the generation,
            None for a record read back from the disk
    """

    def __init__(self, source):
        """
        Args:
            source (GitOverCdnBase | str | PathStr): The base of the generation
                this run makes, whose latest commit is the version and whose
                workspace holds the barrier; or the path of a barrier a
                workspace holds, which is read back
        """
        if isinstance(source, str):
            # a barrier read back from a workspace: a publication of a
            # generation another machine made, which needs no clone
            self.file = PathStr.new(source)
            self.base = None
        else:
            # the generation this run makes: nothing of it is read until a step
            # asks, so building the record costs nothing
            self.base = source
            self.file = source.workspace.joinpath(LATEST_FILE)

    @classmethod
    def parse_data(cls, data):
        """
        Read a latest.json file.

        Args:
            data (bytes): Content of the file

        Returns:
            LatestInfo: The commit and the time the file carries

        Raises:
            msgspec.DecodeError: If the content is not a latest.json file
        """
        return msgspec.json.decode(data, type=LatestInfo)

    @cached_property
    def info(self):
        """
        The content of the barrier.

        The time is the commit time of the latest version, never the clock of
        the machine: the same commit always produces the same bytes, and a run
        that changes nothing keeps the file it found. The value is built from
        the commit rather than parsed from data, so the two views never round
        trip through the encoding; a record read back from the disk parses the
        bytes it holds.

        Returns:
            LatestInfo: Commit the barrier names and the time of that commit

        Raises:
            ValueError: If the latest commit has no usable commit time
            msgspec.DecodeError: If the file is not a latest.json file, for a
                record read back from the disk
        """
        if self.base is None:
            return self.parse_data(self.data)
        return LatestInfo(commit=self.base.latest_commit, time=self.base.latest_time)

    @cached_property
    def data(self):
        """
        The exact bytes of the barrier.

        The contract names the SHA-1 of these bytes and run() writes these
        bytes, so the barrier and the checksum of it are one value by
        construction: there is no second encoding to drift from this one. The
        encoding is deterministic — the fields in the order of LatestInfo, and
        the time from the commit — so the same version always gives the same
        bytes. A record read back from the disk answers the bytes it holds.

        Returns:
            bytes: Content of latest.json

        Raises:
            FileNotFoundError: If the workspace holds no barrier, for a record
                read back from the disk
        """
        if self.base is None:
            return atomic_read_bytes(self.file)
        return msgspec.json.encode(self.info)

    @cached_property
    def version(self):
        """
        The version a client switches to.

        Returns:
            str: Commit the barrier names
        """
        return self.info.commit

    @cached_property
    def checksum(self):
        """
        The checksum that binds the barrier to its contract.

        Returns:
            str: Lowercase hex sha1 of the barrier bytes
        """
        return hashlib.sha1(self.data).hexdigest()

    def info_data(self):
        """
        The bytes of {version}/info.json, the record write_info() writes.

        The schema is ours: {'latest': sha, 'packs': [{old, file, size}]}. It is
        derived from the window and the disk, never from an in-memory record of
        the run, so a warm run and a clean one write the same bytes. The size is
        os.stat of the zip, an audit value that takes part in no decision.

        Paths are relative to the workspace, not absolute: the bytes must not
        depend on the machine that generated them. Nothing per-run goes in here;
        in particular the kept/built distinction is not a field, because it
        differs between a warm run and a cold one and would make the file, and
        therefore its upload, differ every time.

        Returns:
            bytes: Content of the file

        Raises:
            FileNotFoundError: If a zip the window names is not on the disk
                (RepoPack.run() was not called, or a run would build it)
        """
        latest = self.base.latest_commit
        workspace = self.base.workspace
        packs = []
        for old in self.base.lookback_commit:
            zip_file = self.base.zip_file(old)
            try:
                size = os.stat(zip_file).st_size
            except FileNotFoundError as e:
                raise FileNotFoundError(
                    f'The update pack of "{old}" is not on the disk of "{workspace.name}": "{zip_file}"') from e
            relative = subpath_to(to_posix(str(zip_file)), to_posix(str(workspace)))
            packs.append({'old': old, 'file': relative, 'size': size})
        return json_dumps({'latest': latest, 'packs': packs})

    def write_info(self):
        """
        Write {version}/info.json, the record of the artifacts of this version.

        The bytes are the ones of info_data(). A file that already holds them is
        left as it is, so a run that changes nothing does not rewrite it. It is
        touched after the write, or after the existing bytes are found current:
        the touch declares a file that is on the disk, and a write that fails
        leaves nothing declared. Without the touch a second run that kept every
        zip would remove the info of its own generation.

        Returns:
            PathStr: The file written or kept

        Raises:
            OSError: If a file cannot be written, or a zip the window names is
                not on the disk (RepoPack.run() was not called)
        """
        latest = self.base.latest_commit
        workspace = self.base.workspace
        data = self.info_data()
        file = self.base.info_file(latest)
        try:
            current = atomic_read_bytes(file)
        except FileNotFoundError:
            current = None
        if current != data:
            logger.info(
                f'Writing version info of "{workspace.name}": '
                f'{len(self.base.lookback_commit)} update packs, "{file}"')
            atomic_write(file, data)
        # written, or found current: either way the file is on the disk now
        self.base.touch(file)
        return file

    def run(self):
        """
        Write latest.json, unless the file already holds these bytes.

        This file IS the publication barrier: it is written only after every zip
        and the manifest are on the disk, so a client that reads a new commit
        always finds its zip and its manifest. It is also the clock of the
        remote grace: a run that changes nothing must not rewrite it, or every
        run would reset the age the retirement waits for. The bytes on the disk
        are compared with data, so a file of this version is kept as it is and a
        file of another version, or one that cannot be read, is replaced.

        The file is touched after the write, or after the existing bytes are
        found current: the touch declares a file that is on the disk, and a
        write that fails leaves nothing declared.

        Returns:
            LatestInfo: The content written or kept

        Raises:
            OSError: If the file cannot be written
        """
        file = self.file
        data = self.data
        try:
            current = atomic_read_bytes(file)
        except FileNotFoundError:
            current = None
        if current != data:
            logger.info(f'Writing latest info: commit={self.info.commit}, "{file}"')
            atomic_write(file, data)
        # written, or found current: either way the file is on the disk now
        self.base.touch(file)
        return self.info
