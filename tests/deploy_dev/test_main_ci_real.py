"""
The CI repo reads the committed config from the git objects of a real checkout.

The tests of test_main_ci.py read the config through MockGitRepo and the
in-memory filesystem, so no test there runs git or touches the disk. Here a
repository is built by the git executable of the machine, the working tree copy
of the config is modified, and the reader still answers the committed blob.

The file is skipped outside CI, like the other tests of the real disk: a
developer machine may have no git at all, and the fake repo covers the reader
there. On CI a machine without git fails the test instead of turning the run
green.
"""
import secrets
import tempfile

import pytest

import alasio.deploy_dev.main_ci as ci_module
from alasio.deploy_dev.pack_server.model import PackRepoConfig
from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.testing import git_server

pytestmark = [
    pytest.mark.skipif(
        not env.CI,
        reason='the real disk and the git executable are covered by the CI matrix, '
               'a local run stays on the in-memory suite'),
    pytest.mark.parallel,
]

PACK_CONFIG = b"""\
Type: pack
Repo:
  Remote: https://github.com/Author/Repo
  Author: Author
  Repo: Repo
  Branch: master
Lookback:
  LookbackBranch:
    - dev
"""


class TestRealCheckout:
    """The CI repo reads the committed config, not the local working tree."""

    def test_config_comes_from_git_objects(self):
        """A modified local config file is ignored; the committed blob is read."""
        try:
            git_server.git('--version')
        except Exception:  # noqa: BLE001 - skip when git is unavailable
            if env.CI:
                pytest.fail('this test needs the git executable')
            pytest.skip('git is not installed')
        folder = PathStr.new(tempfile.gettempdir()).joinpath(
            f'git_repo_ci_{secrets.token_hex(8)}')
        try:
            folder.makedirs(exist_ok=True)
            git_server.git('init', '--quiet', folder)
            git_server.git('-C', folder, 'config', 'user.name', 'alasio')
            git_server.git('-C', folder, 'config', 'user.email', 'alasio@example.com')
            git_server.git('-C', folder, 'symbolic-ref', 'HEAD', 'refs/heads/master')
            git = git_server.GitRepository(folder)
            sha = git.commit({'pack.yaml': PACK_CONFIG}, message='add config')
            git.update_ref('refs/heads/master', sha)
            git.update_ref('refs/heads/dev', sha)
            repo = ci_module.GitRepoCI(folder).read_lazy()
            config = repo.get_pack_config('pack.yaml')
            assert isinstance(config, PackRepoConfig)
            assert config.data.Repo.Author == 'Author'
            # modify the working tree file; the committed blob must not change
            folder.joinpath('pack.yaml').atomic_write(
                PACK_CONFIG.replace(b'Author: Author', b'Author: LocalOnly'))
            config2 = repo.get_pack_config('pack.yaml')
            assert config2.data.Repo.Author == 'Author'
        finally:
            git_server.remove_folder(folder)
