# =============================================================================
# PROCESS BOUNDARY -- ALL alasio imports in this file must stay LOCAL
# (inside functions).
#
# This module is the entry of the import tests of the pip channel, organized
# like alasio/backend/entry.py: HeavyImportTest pickles the callback into a
# spawned subprocess by module path, so the child imports THIS file plus stdlib
# only. A module level alasio import would start the child with the content of
# the pytest process, and the measurement could not tell the imports of the
# flow from the imports of the parent.
#
# Module level imports: contextlib.
# =============================================================================

from contextlib import contextmanager

# The modules the channel must not load when there is nothing to install: the
# downloader of the index, the installer, the pack channel of the same folder
# (which drags csv in through the deploy job), the http client and the two
# archive formats a wheel install handles
WATCHED = (
    'csv',
    'zipfile',
    'httpx2',
    'alasio.deploy.pip_download.pypi_file',
    'alasio.deploy.simple_pip.pip_install',
    'alasio.deploy.simple_pip.pip_pack',
)

# The mirrors of the fake mod: a satisfied pin never reaches the fetcher, the
# declaration only has to be one PipPypi accepts
MIRRORS = {'cn': {'tsinghua': 'https://pypi.example.invalid/simple'}}


@contextmanager
def environment():
    """
    Build a mod whose folder already satisfies its only pin.

    The folder of the in-memory filesystem records demo 1.0 and the
    requirements file pins exactly that version, so install_pip() answers True
    from the listing of the folder and downloads nothing.

    Yields:
        tuple: (site, mod, probe) of the fake environment
    """
    from types import SimpleNamespace

    from alasio.ext.path import PathStr
    from alasio.ext.path.calc import joinpath
    from alasio.testing.filesystem import FakeFilesystem

    fake = FakeFilesystem()
    with fake:
        root = joinpath(fake.root_dir.path, 'env')
        site = joinpath(root, 'site-packages')
        fake.create_file(
            joinpath(site, 'demo-1.0.dist-info/METADATA'),
            contents=b'Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n\n')
        fake.create_file(
            joinpath(root, 'requirements.txt'), contents=b'demo==1.0\n')

        mod = SimpleNamespace(
            name='alas',
            root=PathStr.new(root),
            entry=SimpleNamespace(
                requirements_file='requirements.txt',
                # no pin is declared for a pack update: the only pin of the
                # file belongs to the pip channel
                pack_deps=[],
                pypi_mirrors=MIRRORS,
                pypi_record_name='',
            ),
        )
        probe = SimpleNamespace(
            python_executable='python.exe',
            site_packages=PathStr.new(site),
            cache_tag='cpython-38',
            platform='win-amd64',
            pointer_size=8,
            version_info=(3, 8),
        )
        yield site, mod, probe


def install(mod, site, probe):
    """
    Reconcile the pin of the environment, the flow of the dependency step.

    The probe of the interpreter is substituted, the flow never reads the real
    site-packages.

    Args:
        mod (Mod): The fake mod, see environment()
        site (str): Path of its site-packages folder
        probe (PythonProbe): The substituted probe of the interpreter

    Returns:
        dict[str, bool]: The result of install_pip()

    Raises:
        AssertionError: When the flow does not report the pin as installed, a
            measurement then walked a flow that did nothing
    """
    import trio

    from alasio.deploy.simple_pip import pip_pypi
    from alasio.deploy.simple_pip.install_base import InstallBase
    from alasio.logger import logger

    original = pip_pypi.probe_current
    pip_pypi.probe_current = lambda: probe
    try:
        base = InstallBase(mod, site)
        # the log of the flow belongs to the capture, a measurement writes no
        # log file of the repository
        with logger.mock_capture_writer():
            result = trio.run(base.install_pip)
    finally:
        pip_pypi.probe_current = original
    if result != {'demo': True}:
        raise AssertionError(f'The satisfied pin was not reconciled: {result}')
    return result


def import_install_base():
    """
    Import the module the update flow imports before it reads the file.

    The import is the one of a process that starts the dependency step: the
    flow imports InstallBase before it knows whether the folder already
    satisfies the pins, so this module is what such a process pays.
    """
    from alasio.deploy.simple_pip.install_base import InstallBase  # noqa: F401


def assert_no_watched_module(step):
    """
    Fail when the child holds a watched module.

    A module already loaded is never reported as an addition of the flow, so
    the child checks the module table itself rather than comparing it with a
    baseline of its own: a contaminated child then fails instead of passing
    every check for free.

    Args:
        step (str): Step of the flow the check follows, named in the failure

    Raises:
        AssertionError: When a watched module is loaded
    """
    import sys

    loaded = sorted(name for name in WATCHED if name in sys.modules)
    if loaded:
        raise AssertionError(f'{step} loaded watched modules: {loaded}')


def run_satisfied_flow():
    """
    Walk both steps of the update flow in one child, and check each of them.

    The child is what a real dependency step costs: the flow imports InstallBase
    before it reads the requirements file, and a pin the folder already
    satisfies answers from the listing of the folder. Neither step may load the
    download layer.

    Both steps share one process because the spawn is the expensive part of the
    case, and they are the two halves of the same start up: the module the flow
    imports, then the flow itself.

    Raises:
        AssertionError: When the child starts with a watched module loaded, or
            a step loads one
    """
    assert_no_watched_module('the start of the child')

    import_install_base()
    assert_no_watched_module('the import of InstallBase')

    with environment() as (site, mod, probe):
        install(mod, site, probe)
    assert_no_watched_module('the install of a satisfied pin')
