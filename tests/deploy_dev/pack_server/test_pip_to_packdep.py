"""
The client of a dependency that moves from the pip channel to the pack channel.

A mod that does not declare a distribution in entry.pack_deps installs it with
pip: the deploy format keeps no ledger of it, and the version the client is on
is the one of the installation. A later version of the mod declares it
(entry.pack_deps), so the same distribution is served from its packdep channel
afterwards, and the update of that target is incremental -- the packs under
test are the ones the real generator wrote, not hand built ones:

    GET {channel}/2.0/update_1.0.pack      the delta of the version pair
    GET {channel}/2.0/full.pack            range: the index header
    GET {channel}/2.0/full.pack            range: the whole index section

No latest.pack (the version is the snapshot the packed tree records) and no
whole pack download: every record of the delta is applied from the update
pack, and the index pack, which no older ledger can patch, is read from the
front of the full pack.
"""
import os
import sys

import pytest
import trio

import alasio.deploy.pack.job as job_module
from alasio.config.entry.mod_entry import MOD_ENTRY_PATH
from alasio.deploy.pack.decode_base import PackDecodeBase
from alasio.deploy.pack.job import DeployJob
from alasio.deploy.pack.packdep import decode_packdep
from alasio.deploy.pack.server_file import LatestInfo
from alasio.deploy.simple_pip import pip_install
from alasio.deploy.simple_pip.pip_install import SimplePip
from alasio.deploy_dev.pack_server.model import LookbackConfig, PackRepoModel, RepoConfig
from alasio.deploy_dev.pack_server.repo import Repo
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import file_read_bytes
from alasio.git.mock.mock_repo import MockGitRepo
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy.simple_pip.conftest import build_wheel
from tests.deploy_dev.pack.conftest import MemoryLock, MockServerFile
from tests.deploy_dev.pack_server.conftest import join_path, run_dir  # noqa: F401
from tests.deploy_dev.pack_server.test_fetch_wheel import MockMirror
from tests.deploy_dev.pack_server.test_repo import (
    DEPLOY_TEMPLATE, DEPLOY_TEMPLATE_TEXT, LIBRARY_REQUIREMENT, register_library
)

pytestmark = [
    pytest.mark.parallel,
]

# The mod of the scenario
MOD = 'DepsMod'
# The index the pins are resolved from: the '# from' annotation of a compiled
# dependency file is the index the pack server fetches the wheel from
PIN_INDEX = 'http://mirror'
# Folder of the workspace in the run directory, and the dist-key of the
# dependency channel (the PEP 503 normalized name)
WORKSPACE = 'pack/Author_Repo_master'
DEP = 'demo'

# t1: the dependency is a wheel of the provided index, installed by pip. t2:
# the same dependency is a pack dep, served from its own channel. The library is
# a pack dep of both versions: the export of a release ships its client archive
ENTRY = {
    't1': (
        'Mod:\n  name: DepsMod\n'
        'Update:\n'
        '  provide_wheel:\n'
        f"  - '{PIN_INDEX}'\n"
    ),
    't2': 'Mod:\n  name: DepsMod\nUpdate:\n  pack_deps:\n  - demo\n  - alasio\n',
}

TREE = {
    't1': {
        'module/main.py': b'print("t1")\n',
        'requirements.txt': (
            f'demo==1.0\n    # from {PIN_INDEX}\n' + LIBRARY_REQUIREMENT).encode(),
        DEPLOY_TEMPLATE: DEPLOY_TEMPLATE_TEXT.encode(),
    },
    't2': {
        'module/main.py': b'print("t2")\n',
        'requirements.txt': (
            f'demo==2.0\n    # from {PIN_INDEX}\n' + LIBRARY_REQUIREMENT).encode(),
        DEPLOY_TEMPLATE: DEPLOY_TEMPLATE_TEXT.encode(),
    },
}

CONFIG = PackRepoModel(
    Repo=RepoConfig(
        Remote='https://github.com/Author/Repo',
        Author='Author',
        Repo='Repo',
        Branch='master',
    ),
    Lookback=LookbackConfig(MaxCommitDay=0),
)


def build_repo(*commits):
    """
    Build a mock repo of the scenario, its head is the last commit.

    Args:
        *commits (str): Commits to register, the parent of a commit is the one
            before it

    Returns:
        MockGitRepo: The repo, its branch master points at the last commit
    """
    repo = MockGitRepo()
    parent = None
    for index, commit in enumerate(commits):
        for path, content in TREE[commit].items():
            repo.register_file(commit, path, content)
        repo.register_file(commit, MOD_ENTRY_PATH, ENTRY[commit].encode())
        repo.register_commit(
            commit, parents=[parent] if parent else None,
            author_name='Author', author_time=index, message=f'commit {commit}')
        parent = commit
    repo.register_branch('master', parent)
    repo.register_head(parent)
    return repo


def register_wheels(mirror):
    """
    Register the wheels of the dependency in the mirror of the run.

    Args:
        mirror (MockMirror): The pypi mirror the pack server fetches from
    """
    for version in ('1.0', '2.0'):
        path = f'/w/{DEP}-{version}-py3-none-any.whl'
        build_wheel(
            path,
            {
                f'{DEP}/__init__.py': b'',
                f'{DEP}/core.py': f"VERSION = '{version}'\n".encode(),
            },
            name=DEP, version=version,
        )
        mirror.register(DEP, version, content=file_read_bytes(path))
    # the library is the pack dep the export of the release ships the client
    # archive of, so the repo pins it like a real mod does
    register_library(mirror)


def generate(repo, mirror):
    """
    Run the pack server over a repo: the wheels, the packs and the publication.

    Args:
        repo (MockGitRepo): The repo to pack
        mirror (MockMirror): The pypi mirror the wheels are fetched from

    Returns:
        Repo: The flow that ran
    """
    gen = Repo(repo, CONFIG, client=mirror.client)
    gen.run()
    gen.commit()
    return gen


def channel_files(folder):
    """
    The files of a generated channel, keyed by their path in the channel.

    Args:
        folder (PathStr): Folder of the channel in the run directory

    Returns:
        dict[str, bytes]: {path relative to the channel: content}
    """
    prefix = str(folder).rstrip('/\\')
    return {
        str(path)[len(prefix):].replace('\\', '/').lstrip('/'): path.atomic_read_bytes()
        for path in folder.iter_files(recursive=True)
    }


def snapshot_of(root, commit):
    """
    The dependency snapshot the packed tree of a commit records.

    Args:
        root (PathStr): Workspace of the run
        commit (str): Commit of the tree

    Returns:
        dict[str, LatestInfo]: {dist-key: version and index checksum}
    """
    pack = PathStr.new(join_path(root, 'packrepo', commit, 'full.pack')).atomic_read_bytes()
    tree = PackDecodeBase(pack)
    record = tree.fileinfo['.pack/packdep.pack']
    decoded = decode_packdep(bytes(tree.catfile(record)))
    items = decoded.values() if isinstance(decoded, dict) else decoded
    return {
        item.name: LatestInfo(item.version, bytes(item.index_checksum).hex())
        for item in items
    }


@pytest.mark.trio
async def test_the_update_takes_the_delta_and_the_index_section(fs, run_dir, monkeypatch):
    """
    The version of the installation is the version the update pack is asked
    for, and the flow reads the packs of the channel and nothing else.
    """
    # the pyc files of an install are compiled by the target interpreter, a
    # real process can not read the fake filesystem: the batch runner writes
    # nothing and reports no file compiled; SQLite opens its file in the C
    # library, which cannot see the fake filesystem either
    monkeypatch.setattr(
        pip_install, 'run_compile_batch',
        lambda python_executable, jobs, **kwargs: {'compiled': [], 'failures': []})
    monkeypatch.setattr(job_module, 'SQLiteFileLock', MemoryLock)

    mirror = MockMirror()
    register_wheels(mirror)
    project = PathStr.new(run_dir)

    # the state the previous process left: the dependency is a pip
    # installation of the wheel of the provided index, with no ledger
    with logger.mock_capture_writer() as capture:
        await trio.to_thread.run_sync(generate, build_repo('t1'), mirror)
    assert capture.concat() == f"""\
---------------------------------------------- WHEELS ----------------------------------------------
INFO | WHEELS
INFO | Using pack_deps of module/config/_index/mod_entry.yaml at t1: alasio, msgspecerror
WARNING | Dependency "msgspecerror" is not pinned to a version in the lookback window, nothing is built of it; a dependency of the mod entry pack_deps must be pinned with "==" in the dependency file of the repo
INFO | Provided 1 pin of "Author_Repo_master": demo==1.0
INFO | [1/1] Fetching wheels of "demo==1.0", index="http://mirror"
INFO | Download index page: "http://mirror/demo/"
INFO | Download wheel: "http://mirror/packages/demo-1.0-py3-none-any.whl" -> "{run_dir}/pack/Author_Repo_master/.wheel_cache/demo/1.0/demo-1.0-py3-none-any.whl"
INFO | [1/1] Publishing wheels of "demo==1.0"
INFO | Copy wheel: "{run_dir}/pack/Author_Repo_master/.wheel_cache/demo/1.0/demo-1.0-py3-none-any.whl" -> "{run_dir}/pack/Author_Repo_master/wheel/demo/1.0/demo-1.0-py3-none-any.whl"
----------------------------------------- DEPENDENCY PACKS -----------------------------------------
INFO | DEPENDENCY PACKS
INFO | [1/1] Fetching wheel of "alasio==2.0.3", index="http://mirror", role=target
INFO | Download index page: "http://mirror/alasio/"
INFO | Download wheel: "http://mirror/packages/alasio-2.0.3-py3-none-any.whl" -> "{run_dir}/pack/Author_Repo_master/.wheel_cache/alasio/2.0.3/alasio-2.0.3-py3-none-any.whl"
INFO | Generating the dependency packs of "Author_Repo_master": 1 dependencies, 1 versions
INFO | [1/1] Building dependency packs of "alasio": 1 versions, target=2.0.3
INFO | Writing full pack: "{run_dir}/pack/Author_Repo_master/packdep/alasio/2.0.3/full.pack"
INFO | Dependency packs of "Author_Repo_master" generated
---------------------------------------------- PACKS -----------------------------------------------
INFO | PACKS
INFO | Generating packs of "Author_Repo_master": 1 versions, latest=t1
INFO | Writing full pack: "{run_dir}/pack/Author_Repo_master/packrepo/t1/full.pack"
INFO | Packs of "Author_Repo_master" generated, latest=t1
------------------------------------------ RELEASE EXPORT ------------------------------------------
INFO | RELEASE EXPORT
INFO | Exporting the release trees of "Author_Repo_master": version=t1
INFO | Unpacking the tree of t1 to "{run_dir}/pack/Author_Repo_master/.repo"
INFO | Unpacking data to "{run_dir}/pack/Author_Repo_master/.repo"
INFO | Replacing files to "{run_dir}/pack/Author_Repo_master/.repo"
INFO | Unpack done
INFO | Touched 7 release files of "{run_dir}/pack/Author_Repo_master/.repo"
INFO | Unpacking 1 dependencies of "Author_Repo_master" to "{run_dir}/pack/Author_Repo_master/.dep"
INFO | [1/1] Unpacking "alasio==2.0.3" to "{run_dir}/pack/Author_Repo_master/.dep"
INFO | Unpacking data to "{run_dir}/pack/Author_Repo_master/.dep", name="alasio"
INFO | Replacing files to "{run_dir}/pack/Author_Repo_master/.dep", name="alasio"
INFO | Unpack done
INFO | Touched 8 release files of "{run_dir}/pack/Author_Repo_master/.dep"
INFO | Copy deploy config: "{run_dir}/pack/Author_Repo_master/.repo/config/deploy.template.yaml" -> "{run_dir}/pack/Author_Repo_master/.repo/config/deploy.yaml"
INFO | Copy app asar: "{run_dir}/pack/Author_Repo_master/.dep/alasio/deploy_data/webapp/app.asar" -> "{run_dir}/pack/Author_Repo_master/.repo/resources/app.asar"
-------------------------------------------- PIP INDEX ---------------------------------------------
INFO | PIP INDEX
INFO | Publishing the pip index pages of "Author_Repo_master": demo
INFO | Write page: "{run_dir}/pack/Author_Repo_master/wheel/demo/index.html"
INFO | Write page: "{run_dir}/pack/Author_Repo_master/wheel/index.html"
INFO | Write page: "{run_dir}/pack/Author_Repo_master/wheel/flat.html"
------------------------------------------- LATEST PACK --------------------------------------------
INFO | LATEST PACK
INFO | Writing latest info: version=t1, "{run_dir}/pack/Author_Repo_master/packrepo/latest.pack"
--------------------------------------------- MANIFEST ---------------------------------------------
INFO | MANIFEST
INFO | Manifest of "Author_Repo_master": version=t1, 7 files, 21 private
INFO | Write local manifest: "{run_dir}/pack/Author_Repo_master/.manifest.json"
INFO | Write manifest: "{run_dir}/pack/Author_Repo_master/manifest.json"
------------------------------------------- STALE FILES --------------------------------------------
INFO | STALE FILES
INFO | Cleaned up "Author_Repo_master": 30 files kept, 0 removed
INFO | Repo "Author_Repo_master" committed
"""
    root = project.joinpath(WORKSPACE)
    wheels = [
        str(path)
        for path in PathStr.new(join_path(root, 'wheel', DEP, '1.0')).iter_files(recursive=True)
        if str(path).endswith('.whl')
    ]
    assert wheels, 'the run did not publish the wheel of the dependency'
    site = PathStr.new('/site')
    fs.create_dir(site)
    with logger.mock_capture_writer() as capture:
        SimplePip(
            sys.executable, site,
            cache_tag=sys.implementation.cache_tag).install(wheels[0])
    assert capture.concat() == """\
INFO | Installing demo to /site
INFO | Compiling 2 py files
INFO | Successfully installed demo
"""
    assert not os.path.exists(PathStr.new(join_path(site, '.pack', DEP, 'index.pack')))

    # the next run of the pack server publishes the version that declares the
    # dependency a pack dep
    with logger.mock_capture_writer() as capture:
        await trio.to_thread.run_sync(generate, build_repo('t1', 't2'), mirror)
    assert capture.concat() == f"""\
---------------------------------------------- WHEELS ----------------------------------------------
INFO | WHEELS
INFO | Using pack_deps of module/config/_index/mod_entry.yaml at t2: demo, alasio
----------------------------------------- DEPENDENCY PACKS -----------------------------------------
INFO | DEPENDENCY PACKS
INFO | [1/3] Fetching wheel of "demo==2.0", index="http://mirror", role=target
INFO | Download index page: "http://mirror/demo/"
INFO | Download wheel: "http://mirror/packages/demo-2.0-py3-none-any.whl" -> "{run_dir}/pack/Author_Repo_master/.wheel_cache/demo/2.0/demo-2.0-py3-none-any.whl"
INFO | [2/3] Fetching wheel of "demo==1.0", index="http://mirror", role=historical
INFO | Wheel exists, skipped: "{run_dir}/pack/Author_Repo_master/.wheel_cache/demo/1.0/demo-1.0-py3-none-any.whl"
INFO | [3/3] Fetching wheel of "alasio==2.0.3", index="http://mirror", role=target
INFO | Wheel exists, skipped: "{run_dir}/pack/Author_Repo_master/.wheel_cache/alasio/2.0.3/alasio-2.0.3-py3-none-any.whl"
INFO | Generating the dependency packs of "Author_Repo_master": 2 dependencies, 3 versions
INFO | [1/2] Building dependency packs of "demo": 2 versions, target=2.0
INFO | Writing full pack: "{run_dir}/pack/Author_Repo_master/packdep/demo/2.0/full.pack"
INFO | Writing update pack: 1.0 -> 2.0, "{run_dir}/pack/Author_Repo_master/packdep/demo/2.0/update_1.0.pack"
INFO | [2/2] Building dependency packs of "alasio": 1 versions, target=2.0.3
INFO | Full pack exists, skipped: "{run_dir}/pack/Author_Repo_master/packdep/alasio/2.0.3/full.pack"
INFO | Dependency packs of "Author_Repo_master" generated
---------------------------------------------- PACKS -----------------------------------------------
INFO | PACKS
INFO | Generating packs of "Author_Repo_master": 2 versions, latest=t2
INFO | Writing full pack: "{run_dir}/pack/Author_Repo_master/packrepo/t2/full.pack"
INFO | [1/1] Packing update pack from t1
INFO | Writing update pack: t1 -> t2, "{run_dir}/pack/Author_Repo_master/packrepo/t2/update_t1.pack"
INFO | Packs of "Author_Repo_master" generated, latest=t2
------------------------------------------ RELEASE EXPORT ------------------------------------------
INFO | RELEASE EXPORT
INFO | Exporting the release trees of "Author_Repo_master": version=t2
INFO | Unpacking the tree of t2 to "{run_dir}/pack/Author_Repo_master/.repo"
INFO | Unpacking data to "{run_dir}/pack/Author_Repo_master/.repo"
INFO | Replacing files to "{run_dir}/pack/Author_Repo_master/.repo"
INFO | Unpack done
INFO | Touched 7 release files of "{run_dir}/pack/Author_Repo_master/.repo"
INFO | Unpacking 2 dependencies of "Author_Repo_master" to "{run_dir}/pack/Author_Repo_master/.dep"
INFO | [1/2] Unpacking "demo==2.0" to "{run_dir}/pack/Author_Repo_master/.dep"
INFO | Unpacking data to "{run_dir}/pack/Author_Repo_master/.dep", name="demo"
INFO | Replacing files to "{run_dir}/pack/Author_Repo_master/.dep", name="demo"
INFO | Unpack done
INFO | Touched 8 release files of "{run_dir}/pack/Author_Repo_master/.dep"
INFO | [2/2] Unpacking "alasio==2.0.3" to "{run_dir}/pack/Author_Repo_master/.dep"
INFO | Unpacking data to "{run_dir}/pack/Author_Repo_master/.dep", name="alasio"
INFO | Replacing files to "{run_dir}/pack/Author_Repo_master/.dep", name="alasio"
INFO | Unpack done
INFO | Touched 8 release files of "{run_dir}/pack/Author_Repo_master/.dep"
INFO | Deploy config exists, skipped: "{run_dir}/pack/Author_Repo_master/.repo/config/deploy.yaml"
INFO | App asar exists, skipped: "{run_dir}/pack/Author_Repo_master/.repo/resources/app.asar"
-------------------------------------------- PIP INDEX ---------------------------------------------
INFO | PIP INDEX
INFO | No provided dependency of "Author_Repo_master", no pip index page is written
------------------------------------------- LATEST PACK --------------------------------------------
INFO | LATEST PACK
INFO | Writing latest info: version=t2, "{run_dir}/pack/Author_Repo_master/packrepo/latest.pack"
--------------------------------------------- MANIFEST ---------------------------------------------
INFO | MANIFEST
INFO | Manifest of "Author_Repo_master": version=t2, 6 files, 31 private
INFO | Write local manifest: "{run_dir}/pack/Author_Repo_master/.manifest.json"
INFO | Write manifest: "{run_dir}/pack/Author_Repo_master/manifest.json"
------------------------------------------- STALE FILES --------------------------------------------
INFO | STALE FILES
INFO |   DEL     1/9              packrepo/t1/full.pack
INFO |   DEL     2/9              packrepo/t1  folder
INFO |   DEL     3/9              wheel/demo/1.0/demo-1.0-py3-none-any.whl
INFO |   DEL     4/9              wheel/demo/1.0  folder
INFO |   DEL     5/9              wheel/demo/index.html
INFO |   DEL     6/9              wheel/demo  folder
INFO |   DEL     7/9              wheel/flat.html
INFO |   DEL     8/9              wheel/index.html
INFO |   DEL     9/9              wheel  folder
INFO | Cleaned up "Author_Repo_master": 39 files kept, 9 removed
INFO | Repo "Author_Repo_master" committed
"""
    channel = channel_files(PathStr.new(join_path(root, 'packdep', DEP)))
    # the channel of a dependency carries the target version only, and the
    # client has the folder of t1 already
    assert sorted(channel) == ['2.0/full.pack', '2.0/update_1.0.pack']

    # serve the channel exactly as the generator wrote it
    server = MockServerFile(
        f'https://pack.example.com/alas/LmeSzinc_Alasio_master/packdep/{DEP}')
    full = channel['2.0/full.pack']
    server.register_version('2.0', full, bytes(PackDecodeBase(full).extract_index_pack()))
    server.register_update('1.0', '2.0', channel['2.0/update_1.0.pack'])

    # the version source of the dependency is the snapshot of the tree, so
    # latest.pack is never requested
    snapshot = snapshot_of(root, 't2')
    assert snapshot[DEP].version == '2.0'

    job = DeployJob(root=site, name=DEP, server=server, scene='pypi')
    with logger.mock_capture_writer() as capture:
        assert await job.update(version='2.0', latest_info=snapshot[DEP])
    assert capture.concat() == """\
INFO | [CurrentVersion] 1.0
INFO | [LatestVersion] 2.0
INFO | Update available: 1.0 -> 2.0
INFO | Updating files to "/site", name="demo"
INFO | Using the local files of the target as the old version: "/site", name="demo", 1.0
INFO | The local side does not supply the old file "demo-1.0.dist-info/INSTALLER", the records that use it are downloaded unless they match
INFO | The local side does not supply the old file "demo-1.0.dist-info/METADATA", the records that use it are downloaded unless they match
INFO | The local side does not supply the old file "demo-1.0.dist-info/RECORD", the records that use it are downloaded unless they match
INFO | The local side does not supply the old file "demo-1.0.dist-info/WHEEL", the records that use it are downloaded unless they match
INFO | The local side does not supply the old file "demo-1.0.dist-info/top_level.txt", the records that use it are downloaded unless they match
INFO | Replacing files to "/site", name="demo"
INFO | Update done
"""

    # two urls: the delta of the version pair, and two ranges of the index
    # section of the full pack (the header and the whole section). Nothing
    # else was requested, the whole pack was never downloaded and no record
    # of the delta had to be fetched from it
    assert server.requests == [
        f'https://pack.example.com/alas/LmeSzinc_Alasio_master/packdep/{DEP}/2.0/update_1.0.pack',
        f'https://pack.example.com/alas/LmeSzinc_Alasio_master/packdep/{DEP}/2.0/full.pack',
        f'https://pack.example.com/alas/LmeSzinc_Alasio_master/packdep/{DEP}/2.0/full.pack',
    ]
    assert server.full_bytes == 0

    # the tree of the new version, and the ledger the flow committed
    target = join_path(site, 'demo-2.0.dist-info', 'METADATA')
    assert b'Version: 2.0' in file_read_bytes(target)
    assert not os.path.exists(PathStr.new(join_path(site, 'demo-1.0.dist-info')))
    assert file_read_bytes(
        join_path(site, '.pack', DEP, 'index.pack')
    ) == bytes(PackDecodeBase(full).extract_index_pack())
