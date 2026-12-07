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
    Write the files a client reads: info.json first, latest.json last.

    The barrier is the last file of a generation: every zip and the manifest are
    on the disk before it is written, so a client that reads a new commit always
    finds what it names. run() writes the file only when the bytes on the disk
    differ, which keeps the mtime the remote grace is measured from.

    Attributes:
        info (LatestInfo): The content of the barrier, computed once
        data (bytes): The exact bytes run() writes, computed once
    """

    def __init__(self, base):
        """
        Args:
            base (GitOverCdnBase): Workspace and version to publish
        """
        self.base = base

    @cached_property
    def file(self):
        """
        The barrier of the workspace.

        Returns:
            PathStr: {workspace}/latest.json
        """
        return self.base.workspace.joinpath(LATEST_FILE)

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
    def version(self):
        """
        The version a client switches to.

        Returns:
            str: Commit the barrier names
        """
        return self.info.commit

    @cached_property
    def info(self):
        """
        The content of the barrier, computed once for the run.

        The time is the commit time of the latest version, never the clock of
        the machine: the same commit always produces the same bytes, and a run
        that changes nothing keeps the file it found. The value is built from
        the commit rather than parsed from data, so the two views never round
        trip through the encoding.

        Returns:
            LatestInfo: Commit the barrier names and the time of that commit

        Raises:
            ValueError: If the latest commit has no usable commit time
        """
        return LatestInfo(commit=self.base.latest_commit, time=self.base.latest_time)

    @cached_property
    def data(self):
        """
        The exact bytes of the barrier, computed once for the run.

        The manifest names the SHA-1 of these bytes and run() writes these
        bytes, so the barrier and the checksum of it are one value by
        construction: there is no second encoding to drift from this one. The
        encoding is deterministic — the fields in the order of LatestInfo, and
        the time from the commit — so the same version always gives the same
        bytes.

        Returns:
            bytes: Content of latest.json
        """
        return msgspec.json.encode(self.info)

    @cached_property
    def checksum(self):
        """
        The SHA-1 of the barrier bytes, the checksum the manifest carries.

        The digest is taken from data, the exact bytes run() writes, so the
        contract attests the barrier that will land on the disk and not a
        second encoding of the same values.

        Returns:
            str: Lowercase hex digest of data
        """
        return hashlib.sha1(self.data).hexdigest()

    def write_info(self):
        """
        Write {version}/info.json, the record of the artifacts of this version.

        The client never reads it (it asks latest.json, then one zip), so the
        schema is ours: {'latest': sha, 'packs': [{old, file, size}]}. It is
        derived from the window and the disk, never from an in-memory record of
        the run, so a warm run and a clean one write the same bytes. The size is
        os.stat of the zip, an audit value that takes part in no decision.

        Paths are relative to the workspace, not absolute: the bytes must not
        depend on the machine that generated them. Nothing per-run goes in here;
        in particular the kept/built distinction is not a field, because it
        differs between a warm run and a cold one and would make the file, and
        therefore its upload, differ every time.

        A file that already holds these bytes is left as it is, so a run that
        changes nothing does not rewrite it. It is touched after the write, or
        after the existing bytes are found current: the touch declares a file
        that is on the disk, and a write that fails leaves nothing declared.
        Without the touch a second run that kept every zip would remove the info
        of its own generation.

        Returns:
            PathStr: The file written or kept

        Raises:
            OSError: If a file cannot be written, or a zip the window names is
                not on the disk (RepoPack.run() was not called)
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

        file = self.base.info_file(latest)
        data = json_dumps({'latest': latest, 'packs': packs})
        try:
            current = atomic_read_bytes(file)
        except FileNotFoundError:
            current = None
        if current != data:
            logger.info(
                f'Writing version info of "{workspace.name}": {len(packs)} update packs, "{file}"')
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
