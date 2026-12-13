"""
Install python distributions into the site-packages folder of this process
from the PyPI simple index of a mod.

The pip channel is the sibling of the pack channel (alasio.deploy.simple_pip.
pip_pack): a mod pins its whole environment in a requirements file, the pins it
declares for pack updates install from its own channel (PipPack), and every
other pin installs from the index the mod declares for pip (ModEntry.
pypi_mirrors). The two classes share one shape, install(name, version), so a
caller reconciles the two halves of the file the same way.

The environment is the one of the interpreter running this process, read by
PythonProbe.from_current(): the backend and its workers are processes of one
interpreter, so the folder the distributions land in is the folder those
processes import from, and the caller has nothing to name. The wheel of a pin
is selected for that interpreter and downloaded with the fetcher of the deploy
layer (alasio.deploy.pip_download.PypiFile), then installed with the one
installer of the client (SimplePip). Nothing is resolved: no dependency of the
distribution is read, no index of another name is requested, so the pin is what
lands, exactly as the requirements file declares it.

The version of a pin is compared with the one the folder records for the
distribution as text first: the metadata of a healthy installation records the
pin as the requirements file writes it, so the ordinary run parses nothing.
Only two different texts reach the PEP 440 rule ('1.0' and '1.0.0' name one
version), and the parser of alasio.deploy.pip_download is imported on that path
rather than with this module, see PipPypi._is_installed.

The wheels are kept below {site_packages}/.pip/wheels, next to the pack area
of the deployment. The fetcher reuses a file that matches the hash of its index
link, so a retry of a failed install does not transfer the bytes again, and
PipList never reads the area: a scan of the installations looks at the
.dist-info and .egg-info entries only.

Usage:
    pypi = PipPypi(mod)
    await pypi.install('httpx', '0.28.1')

The mirrors are probe driven like the channels of the pack flow: the index
page is served through the probe layer, the mirror selected by the record of
the machine (probe_db) is reused, and a mirror whose page has no wheel of the
version is left to the next candidate. The record is scoped by
ModEntry.pypi_record_name, so the mods that keep the default mirrors share one
selection.
"""


import trio

from alasio.deploy.simple_pip.pip_list import PipList, normalize_name
from alasio.ext.cache import InstanceCacheOperation, cached_property, cached_property_async
from alasio.ext.path.validate import validate_filename
from alasio.logger import logger

# Folder of the wheels the pip channel downloads, below a site-packages
# folder: the area of the deployment, not of a distribution, so a scan of the
# installations never reads it
PIP_AREA = '.pip'
PIP_WHEEL_FOLDER = 'wheels'


def probe_current():
    """
    The environment of the interpreter running this process.

    The backend and its workers are processes of one interpreter, so the
    folder a distribution lands in is the folder those processes import from:
    the environment is never named by the caller, it is read from the
    interpreter. The local import keeps the probe and its command layer out of
    the import graph of a caller that only reads the pins, and gives the tests
    one seam for the environment of the whole class (see PipPypi.probe).

    Returns:
        PythonProbe: The probed environment

    Raises:
        ValueError: If the interpreter reports no site-packages directory
    """
    from alasio.deploy.simple_pip.python_probe import PythonProbe

    return PythonProbe.from_current()


def parse_version(text):
    """
    Convert a version text to a PEP 440 version for a comparison.

    The versions of a requirements file, of a wheel filename and of the
    METADATA of an installation name the same version in the PEP 440 rule,
    which a string compare does not answer: '1.0' and '1.0.0' are one version.
    The comparison of an installation converts its two sides with this
    function, but only when their texts differ: the folder usually records
    the pin as it is written, so the parse belongs to the rare case (see
    PipPypi._is_installed).

    The parser is imported here rather than with the module: the import of
    this module does not load it, and neither does a comparison of equal
    texts.

    Args:
        text (str): Version text, e.g. '1.0.0'

    Returns:
        Version | None: The version, None when the text is not a PEP 440
            version (e.g. a broken METADATA of an installation)
    """
    from alasio.deploy.pip_download._version import InvalidVersion, Version

    try:
        return Version(text)
    except InvalidVersion:
        return None


class PipPypi:
    """
    The pip install of one mod: install the distributions of this process from
    the PyPI simple index the mod declares.

    One instance serves every install of the run, and every read the installs
    share is made once and kept: the mirrors are read in __init__, the
    environment is probed on the first install that needs it (probe), the
    folder is listed once (installed), the installer is built from that one
    probe (installer), and the fetcher of the index is built once (fetcher).
    A mod with many pins therefore reads the interpreter and the folder once,
    not once per distribution. The caller closes the instance with aclose()
    when the pins are done, see install_base.install_pip().

    Attributes:
        mod (Mod): The mounted mod, its entry carries the index
            (entry.pypi_mirrors and entry.pypi_record_name are read)
        client (httpx2.AsyncClient | AsyncHttpClient | None): Client the
            requests are sent with, None to create one for the fetcher
        mirrors (Mirrors): The PyPI simple indexes of the mod
    """

    def __init__(self, mod, client=None):
        """
        Args:
            mod (Mod): The mounted mod whose entry declares the indexes
            client (httpx2.AsyncClient | AsyncHttpClient, optional): Client to
                send the requests with, e.g. the process client of the caller.
                Its lifetime belongs to the caller, aclose() never closes it.
                Defaults to None, the fetcher creates a client of its own on
                the first request and aclose() closes it

        Raises:
            ValueError: The mod declares no usable index
        """
        self.mod = mod
        self.client = client
        mirrors = mod.entry.pypi_mirrors
        if not mirrors:
            raise ValueError(f'The mod declares no usable pypi mirrors: "{mod.name}"')
        self.mirrors = mirrors

    @cached_property
    def probe(self):
        """
        The environment of the interpreter running this process, probed on
        the first read.

        A failure of the probe is raised to the caller and nothing is cached,
        so the next install probes again: an environment read too early (e.g.
        before a toolkit is deployed) is not remembered as unreadable.

        Returns:
            PythonProbe: The probed environment

        Raises:
            ValueError: If the interpreter reports no site-packages directory
        """
        return probe_current()

    @property
    def site_packages(self):
        """
        The folder the distributions are installed into and checked in.

        Returns:
            PathStr: The site-packages folder of this process
        """
        return self.probe.site_packages

    @property
    def path_wheels(self):
        """
        Folder the wheels of the installs are downloaded into.

        Returns:
            PathStr: {site_packages}/.pip/wheels
        """
        return self.site_packages.joinpath(PIP_AREA).joinpath(PIP_WHEEL_FOLDER)

    @cached_property_async
    async def installed(self):
        """
        The versions the folder records for its installations, listed once.

        The folder is scanned once per instance and every install decision
        reads this mapping, instead of scanning the folder once per
        distribution. A caller that listed the folder already sets the mapping
        on this cached property, and the instance scans nothing (see
        InstallBase.install_pip()). The mapping is keyed by the PEP 503
        normalized name and holds the version the METADATA of the installation
        records, the value the installs compare their pin with. An installation
        whose metadata records no version maps to the empty string, so a
        damaged installation is never taken as a satisfied pin. A successful
        install records its pin here, so a second install of the same pin
        reads no folder.

        The pack ledgers of the folder are not read: a distribution the mod
        updates by pack is installed by the pack channel, never here.

        Returns:
            dict[str, str]: PEP 503 normalized name -> metadata version, e.g.
                {'httpx': '0.28.1'}
        """
        listing = PipList(self.site_packages)
        dists = await trio.to_thread.run_sync(listing.list)
        return {dist_key: dist.metadata_version for dist_key, dist in dists.items()}

    @cached_property
    def installer(self):
        """
        The installer of the environment, built from the probe on the first
        read.

        Every value the installer needs comes from the probed interpreter: the
        folder to write, the bytecode tag of its .pyc files, and the launcher
        of the entry point scripts of Windows, so one probe serves the whole
        run.

        Returns:
            SimplePip: The installer of site_packages

        Raises:
            ValueError: If the environment is not a usable one (the probe, or
                SimplePip refusing the probed values)
        """
        from alasio.deploy.simple_pip.pip_install import SimplePip

        probe = self.probe
        return SimplePip(
            probe.python_executable, probe.site_packages,
            cache_tag=probe.cache_tag,
            platform=probe.platform,
            pointer_size=probe.pointer_size,
            version_info=probe.version_info,
        )

    @cached_property
    def fetcher(self):
        """
        The fetcher of the index of the mod, built on the first read.

        One fetcher serves every distribution of the run: the mirror record of
        the machine is resolved once rather than once per distribution, and the
        keep-alive connections of the installs are reused. The wheels land in
        path_wheels, the one wheel area of the environment.

        Returns:
            PypiFile: The fetcher of the pypi area of the environment
        """
        from alasio.deploy.pip_download.pypi_file import PypiFile

        return PypiFile(
            self.mirrors, self.path_wheels,
            # the record is shared by the mods with the default mirrors, see
            # ModEntry.pypi_record_name
            name=self.mod.entry.pypi_record_name,
            client=self.client,
        )

    async def aclose(self):
        """
        Close the http client the fetcher created for itself.

        An injected client belongs to the caller and is never closed, see
        PypiFile.aclose(). An instance that fetched nothing holds no client, so
        the close is safe on any instance.
        """
        fetcher = InstanceCacheOperation.get(self, 'fetcher')
        if fetcher is not None:
            await fetcher.aclose()

    async def install(self, name, version):
        """
        Install a distribution at a version into the site-packages folder.

        The listing of the instance is read first (installed, one scan of the
        folder per instance): a distribution already at that version is
        reported and nothing else happens. The version the folder records is
        compared with the pin as text first, and that is the text a healthy
        installation records, so the common answer parses nothing. Only two
        different texts need the PEP 440 parser (see parse_version), which is
        imported on that path: a pin of '1.0' is still satisfied by an
        installation whose METADATA records '1.0.0'. Otherwise the index page
        of the distribution is fetched on a mirror with the fetcher of the
        instance, the most preferred wheel of the version for the running
        interpreter is downloaded, and the wheel is installed with SimplePip,
        which replaces the files of a previous version of the same
        distribution. A successful install records its pin in the listing, so a
        second install of the same pin is answered from it.

        The pin itself is what installs: no dependency of the distribution is
        resolved, so a requirements file that does not pin its whole closure
        leaves the missing names to the environment.

        Args:
            name (str): Name of the distribution, e.g. 'httpx' or
                'ruamel.yaml', any case and separator style (the PEP 503
                normalized name is the folder of the index page)
            version (str): Version to install, e.g. '0.28.1'

        Returns:
            bool: True when the distribution is at the version after the call

        Raises:
            ValueError: If the name or the version is not a usable single path
                component, the version is not a PEP 440 version and the
                folder does not record it as text, or no mirror publishes a
                wheel of the version (nothing is installed then)
            OSError: When the wheel can not be written or read
            csv.Error: When a RECORD of the previous installation is corrupt
            zipfile.BadZipFile: When the downloaded wheel is not a zip file
            httpx2.HTTPError: If a request fails
            AllMirrorsFailedError: If no mirror of the index is usable
        """
        # the dist-key names the folder of the index page, the version names
        # the file of the wheel: only a single safe path component can be one
        dist_key = normalize_name(name)
        validate_filename(dist_key)
        validate_filename(version)

        if await self._is_installed(dist_key, name, version):
            logger.info(f'The dependency "{name}=={version}" is already installed')
            return True

        wheel = await self._download(dist_key, version)
        logger.info(f'Installing "{name}=={version}" to "{self.site_packages}"')
        # the install compiles and writes the files of the wheel: blocking IO
        # and a subprocess of the target interpreter, never the event loop
        await trio.to_thread.run_sync(self.installer.install, wheel)
        # the folder holds the pin now: the later installs of this instance
        # read it here instead of scanning the folder again
        installed = await self.installed
        installed[dist_key] = version
        logger.info(f'Installed "{name}=={version}"')
        return True

    async def _is_installed(self, dist_key, name, version):
        """
        Whether the folder holds the distribution at the version.

        The listing of the instance is read, the folder is not scanned: the
        scan is done once per instance, see installed. The version is compared
        with the pin as text first, because the metadata of an installation
        usually records the pin as the requirements file writes it: that
        answer needs neither a parse nor the parser import. Only two different
        texts are compared by the PEP 440 rule, and only that path imports the
        parser (see parse_version).

        Args:
            dist_key (str): PEP 503 normalized distribution name
            name (str): Name of the distribution, named in the error
            version (str): Version to compare the installation with, e.g.
                '0.28.1'

        Returns:
            bool: True when the METADATA of an installation records the
                version, as text or in the PEP 440 rule; an installation
                without a readable version is not it

        Raises:
            ValueError: When the pin is not a PEP 440 version and the folder
                does not record it as text
        """
        installed = await self.installed
        current = installed.get(dist_key, '')
        if current == version:
            return True
        # the texts differ, so the PEP 440 rule decides, and the parser is
        # imported here rather than with the module; an installation without a
        # readable version parses to None and matches nothing
        pinned = parse_version(version)
        if pinned is None:
            raise ValueError(
                f'The version of "{name}" is not a PEP 440 version: {version!r}')
        return parse_version(current) == pinned

    async def _download(self, dist_key, version):
        """
        Download the wheel of one version into the wheel folder.

        The download is the one of the fetcher (PypiFile.download): the index
        page is the probed path, a mirror whose page has no wheel of the
        version is a failure of that mirror and the layer moves to the next
        candidate, and the fetcher answers the one wheel the running
        interpreter installs, the most preferred of the compatible wheels of
        the version (the others name the same installation and are not
        transferred). The fetcher is the one of the instance (fetcher), so the
        mirror record is resolved once for the whole run; its client outlives
        this call and is closed by aclose().

        Args:
            dist_key (str): PEP 503 normalized distribution name
            version (str): Version to download, e.g. '0.28.1'

        Returns:
            PathStr: Path of the wheel

        Raises:
            ValueError: When no mirror publishes a matching wheel
                (WheelNotFoundError), or the wheel does not match the hash of
                its link (WheelHashError)
            httpx2.HTTPError: If a request fails
            AllMirrorsFailedError: If no mirror of the index is usable
        """
        from alasio.deploy.pip_download.pypi_file import DOWNLOAD_MODE_CURRENT

        wheels = await self.fetcher.download(dist_key, version, DOWNLOAD_MODE_CURRENT)
        # the mode answers the one wheel the interpreter installs
        return wheels[0]
