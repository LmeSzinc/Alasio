"""
The publication contract of one generation: {version}/manifest.json.

The manifest answers one question: which files does this generation publish.
It is the file an uploader mirrors, a retirement keeps and --verify audits; a
client never reads it, its contract is latest.json and one zip.

The schema is the one of the pack server (pack_server.manifest.Manifest), not a
copy of it: the two servers publish the same kind of contract, and a reader of
one reads the other. What this module adds is the step that fills the two values
that differ per channel — files and checksum — and writes the file at the point
of the flow where it belongs: after the zips and info.json, before latest.json.

- files comes from GitOverCdnBase.repo_manifest(), the same touch record the
  cleanup reads, so the contract and the cleanup cannot drift apart. The
  manifest itself is never in its own list, and latest.json always is: its bytes
  are fixed by the checksum, so naming it before it is written is a promise the
  next step keeps;
- checksum is the SHA-1 of the barrier bytes, which RepoLatest.data holds. The
  manifest therefore attests the exact bytes that become latest.json, not a
  second encoding of the same values.

The step writes the contract and nothing else: it does not stat the files it
names, does not read the barrier back and does not prove the generation. What a
generation must contain is a property of this writer, and a property of a writer
is proven in a test rather than paid for on every run (see
tests/deploy_dev/git_over_cdn). The run has no use for the answer either: the
zips came from RepoPack, the info from RepoLatest, and the barrier from the step
after this one, all from the same window of one base.

The file is written atomically and untouched bytes are left alone (Manifest
keeps generated_at across rewrites of the same generation), so a run that
changes nothing writes nothing and an uploader does not upload it again.

Usage:
    from alasio.deploy_dev.git_over_cdn.repo_latest import RepoLatest
    from alasio.deploy_dev.git_over_cdn.repo_manifest import RepoManifest

    latest = RepoLatest(base)
    latest.write_info()
    manifest = RepoManifest(base, latest).run()
    latest.run()
"""

import hashlib

from alasio.deploy_dev.git_over_cdn.repo_latest import LATEST_FILE
from alasio.deploy_dev.pack_server.manifest import Manifest
from alasio.ext.cache import cached_property
from alasio.ext.path.calc import subpath_to, to_posix
from alasio.logger import logger


class RepoManifest:
    """
    Write {version}/manifest.json after the zips and before latest.json.

    The contract is pack_server.manifest.Manifest, unchanged: this step only
    supplies the two values that differ per channel. files comes from
    base.repo_manifest(), the same touch set the cleanup uses, so the contract
    and the cleanup cannot drift apart. checksum is the SHA-1 of the barrier
    bytes RepoLatest.data holds.

    Usage:
        manifest = RepoManifest(base, latest).run()
        latest.run()
    """

    def __init__(self, base, latest):
        """
        Args:
            base (GitOverCdnBase): Workspace and version
            latest (RepoLatest): The barrier of this generation, its data is the
                bytes the manifest attests
        """
        self.base = base
        self.latest = latest

    @cached_property
    def file(self):
        """
        The contract of the generation.

        Returns:
            PathStr: {workspace}/{latest}/manifest.json
        """
        return self.base.manifest_file(self.base.latest_commit)

    def run(self):
        """
        Build the manifest of the run and write it.

        The files are the published files of the touch record, without this
        file itself and with the barrier, whose bytes the checksum already
        names. The bytes are the contract of what the run generated: the step
        writes them, it does not prove them.

        The file is touched after it is written, so base.cleanup.run() keeps it
        even when the bytes were already current and nothing was written.

        Returns:
            Manifest: The manifest written

        Raises:
            OSError: If the file cannot be written
        """
        workspace = self.base.workspace
        file = self.file
        relative = subpath_to(to_posix(str(file)), to_posix(str(workspace)))
        published, _private = self.base.repo_manifest()
        # the contract never names itself: it is the record of the generation,
        # not a file of it
        files = [path for path in published if path != relative]
        # the barrier is written after this file, and its bytes are fixed by the
        # checksum below, so naming it here is a promise the next step keeps
        if LATEST_FILE not in files:
            files.append(LATEST_FILE)

        manifest = Manifest.build(
            channel=self.base.config.workspace_name,
            version=self.base.latest_commit,
            checksum=hashlib.sha1(self.latest.data).hexdigest(),
            files=files,
        )
        logger.info(
            f'Writing manifest of "{workspace.name}": '
            f'{len(manifest.files)} files, version={manifest.version}, "{file}"')
        manifest.write(file)
        self.base.touch(file)
        return manifest
