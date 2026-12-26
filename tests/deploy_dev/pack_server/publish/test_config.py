"""
The publish settings of the config of a repo, and the credentials of a remote:
the parts of the flow that do not talk to a mirror.

The settings are the Publish group of the config file the pack server reads, so
the model of the flow and the model of the run are one file, read by the same
YamlConfig of the project.
"""

import base64

import msgspec
import pytest
from msgspecerror import ErrorType

from alasio.deploy_dev.pack_server.model import (
    ConfigError, CosRemote, PackRepoConfig, PackRepoModel, RepoConfig, WebDavRemote, require_valid
)
from alasio.deploy_dev.pack_server.publish.drivers import create_store, driver_name
from alasio.deploy_dev.pack_server.publish.env import env_value
from alasio.deploy_dev.store.pan123webdav.api import DEFAULT_CONCURRENCY
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401
from tests.deploy_dev.pack_server.publish.conftest import (
    BUCKET, CHANNEL, CONFIG_FILE, ENV_PREFIX, REGION, REMOTE, REMOTE_PREFIX, make_model, make_remote, write_config
)

pytestmark = [
    pytest.mark.parallel,
]

# a config of the tests written by hand, with one remote, so a test can break a
# single line of it; the Config of the fake service fills the rest
REPO_TEXT = """\
Repo:
  Remote: https://github.com/LmeSzinc/Repo
  Author: LmeSzinc
  Repo: Repo
  Branch: master
Publish:
  cos-main:
    Driver: cos
    Bucket: alasio-test-1250000000
    Region: ap-shanghai
"""


def write_text(run_dir, text):
    """
    Write a config file of the run directory verbatim.

    Args:
        run_dir (PathStr): Run directory
        text (str): Content of config/{CONFIG_FILE}
    """
    folder = PathStr.new(run_dir).joinpath(PackRepoConfig.CONFIG_FOLDER)
    folder.makedirs(exist_ok=True)
    with open(str(folder.joinpath(CONFIG_FILE)), 'w', encoding='utf-8') as f:
        f.write(text)


class TestPublishModel:
    """The Publish map of the config of a repo."""

    def test_the_default_is_no_remote(self):
        """A config that publishes nowhere is valid, the flow has nothing to do."""
        assert PackRepoModel().Publish == {}

    def test_the_settings_are_per_remote(self):
        """Grace, concurrency and timeout belong to the remote."""
        remote = make_remote()
        assert remote.Concurrency == 8
        assert remote.GraceSeconds == 3600
        assert remote.TimeoutSeconds == 120
        assert remote.EnvPrefix == ENV_PREFIX

    def test_the_default_prefix_is_pack(self):
        """A remote of the model that names no prefix publishes under pack/.

        The generator writes its workspaces under ``{run}/pack``, so the mirror
        that keeps the same layout can be served as it is, by the server of the
        run directory, and a client that knows one path knows the other.
        """
        assert CosRemote(Bucket=BUCKET, Region=REGION).Prefix == 'pack'

    def test_a_config_without_a_prefix_reads_the_default(self, fs, run_dir):
        """A file that does not name Prefix gets pack/, not the bucket root.

        The default of the field is what an existing config without the key
        reads, so the mirror of every config written before the field existed
        stays where a client already looks for it.
        """
        write_text(run_dir, REPO_TEXT)
        config = PackRepoConfig(CONFIG_FILE)
        assert config.data.Publish[REMOTE].Prefix == 'pack'

    def test_the_driver_key_picks_the_variant(self):
        """The tagged union reads the Driver key, the same shape the file uses."""
        model = msgspec.json.decode(msgspec.json.encode({
            'Repo': {'Author': 'A', 'Repo': 'B', 'Branch': 'master'},
            'Publish': {
                'cos-main': {'Driver': 'cos', 'Bucket': 'b', 'Region': 'r'},
                'nas': {'Driver': 'webdav', 'BaseUrl': 'https://nas.example/dav'},
            },
        }), type=PackRepoModel)
        assert isinstance(model.Publish['cos-main'], CosRemote)
        assert isinstance(model.Publish['nas'], WebDavRemote)

    def test_the_workspace_name(self):
        """The folder of the workspace is {Author}_{Repo}_{Branch}."""
        model = PackRepoModel(Repo=RepoConfig(Author='LmeSzinc', Repo='AzurLaneAutoScript', Branch='master'))
        assert model.workspace_name == 'LmeSzinc_AzurLaneAutoScript_master'

    def test_a_branch_with_a_slash_is_refused(self):
        """A name that is not a single path component cannot be a folder of pack/."""
        model = PackRepoModel(Repo=RepoConfig(Author='A', Repo='B', Branch='feature/x'))
        with pytest.raises(ConfigError):
            _ = model.workspace_name

    def test_an_unknown_field_is_an_error(self):
        """A typo in a remote is refused instead of being dropped."""
        with pytest.raises(msgspec.ValidationError):
            msgspec.json.decode(
                b'{"Publish": {"cos-main": {"Driver": "cos", "Typo": 1}}}',
                type=PackRepoModel)

    def test_the_removed_settings_are_gone(self):
        """ContentCheck and EnvVars are not settings of a remote any more."""
        remote = make_remote()
        assert not hasattr(remote, 'ContentCheck')
        assert not hasattr(remote, 'EnvVars')

    def test_the_webdav_readback_defaults(self):
        """A webdav remote has no direct channel, 8 CDN slots, a 30 s timeout and 1 MiB bound."""
        remote = WebDavRemote(BaseUrl='https://nas.example/dav/pack')
        assert remote.DirectBaseUrl == ''
        assert remote.ReadbackConcurrency == 8
        assert remote.ReadbackTimeoutSeconds == 30
        assert remote.ReadbackMaxBytes == 1 << 20

    def test_the_webdav_concurrency_defaults_to_the_channel_limit(self):
        """A 123pan remote defaults to the channel limit of the WebDAV API, COS keeps 8."""
        assert WebDavRemote(BaseUrl='https://nas.example/dav/pack').Concurrency == DEFAULT_CONCURRENCY['default']
        assert make_remote().Concurrency == 8

    def test_the_webdav_readback_fields_are_read(self, fs, run_dir):
        """The direct-link settings round-trip through the config."""
        write_config(run_dir, make_model({
            'nas': WebDavRemote(
                BaseUrl='https://nas.example/dav/pack',
                DirectBaseUrl='https://vip.123pan.cn/test-uid/pack',
                ReadbackConcurrency=4,
                ReadbackTimeoutSeconds=45,
                ReadbackMaxBytes=4096,
            ),
        }))
        config = PackRepoConfig(CONFIG_FILE)
        remote = config.data.Publish['nas']
        assert isinstance(remote, WebDavRemote)
        assert remote.DirectBaseUrl == 'https://vip.123pan.cn/test-uid/pack'
        assert remote.ReadbackConcurrency == 4
        assert remote.ReadbackTimeoutSeconds == 45
        assert remote.ReadbackMaxBytes == 4096
        assert require_valid(config) is None

    def test_a_negative_webdav_readback_bound_is_refused(self, fs, run_dir):
        """A negative ReadbackMaxBytes falls back and require_valid() refuses it."""
        config = write_config(run_dir, make_model({
            'nas': WebDavRemote(
                BaseUrl='https://nas.example/dav/pack', ReadbackMaxBytes=-1),
        }))
        assert config.data.Publish['nas'].ReadbackMaxBytes == 1 << 20
        with pytest.raises(ConfigError, match='ReadbackMaxBytes'):
            require_valid(config)

    @pytest.mark.parametrize('value', [0, -1])
    def test_a_non_positive_webdav_readback_timeout_is_refused(self, fs, run_dir, value):
        """A non-positive ReadbackTimeoutSeconds falls back and require_valid() refuses it."""
        config = write_config(run_dir, make_model({
            'nas': WebDavRemote(
                BaseUrl='https://nas.example/dav/pack',
                ReadbackTimeoutSeconds=value),
        }))
        assert config.data.Publish['nas'].ReadbackTimeoutSeconds == 30
        with pytest.raises(ConfigError, match='ReadbackTimeoutSeconds'):
            require_valid(config)

    def test_a_zero_webdav_readback_bound_disables_the_cdn_channel(self, fs, run_dir):
        """Zero is a usable value: it turns the direct-link channel off."""
        config = write_config(run_dir, make_model({
            'nas': WebDavRemote(
                BaseUrl='https://nas.example/dav/pack', ReadbackMaxBytes=0),
        }))
        assert config.data.Publish['nas'].ReadbackMaxBytes == 0
        assert require_valid(config) is None


class TestPublishConfig:
    """The Publish group read from the config folder of the run directory."""

    def test_the_template_holds_the_group(self, fs, run_dir):
        """--init writes the defaults of the group with their comments, once.

        The help of a field of a remote is not rendered: the template holds an
        empty Publish map, so it has no remote to put a comment above. The
        example of the group comment is the documentation of the fields
        instead, a remote written back is commented field by field.
        """
        path = f'{run_dir}/config/template.yaml'
        with logger.mock_capture_writer() as capture:
            assert PackRepoConfig.write_template() is True
        assert capture.concat() == f"""\
INFO | Write config {path}
"""
        with open(f'{run_dir}/config/template.yaml', encoding='utf-8') as f:
            text = f.read()
        assert 'Publish: {}' in text
        assert '# Each key creates one independent mirror with its own settings' in text
        assert '#     tencent-cos:' in text
        assert "#       Driver: 'cos'" in text
        assert '#     123pan-webdav:' in text
        assert "#       Driver: 'webdav'" in text
        assert "#       BaseUrl: 'https://webdav.123pan.cn/webdav'" in text
        assert "#       DirectBaseUrl: 'https://vip.123pan.cn/{uid}/pack'" in text
        assert '#       ReadbackConcurrency: 8' in text
        assert '#       ReadbackTimeoutSeconds: 30' in text
        assert '#       ReadbackMaxBytes: 1048576' in text
        assert "#       EnvPrefix: 'ALASIO_123PAN_WEBDAV'" in text

    def test_roundtrip(self, fs, run_dir):
        """A config written from the model reads back with the same values."""
        config = write_config(run_dir)
        assert config.file.endswith(CONFIG_FILE)
        model = config.data
        remote = model.Publish[REMOTE]
        assert isinstance(remote, CosRemote)
        assert remote.Bucket == BUCKET
        assert remote.Prefix == REMOTE_PREFIX
        assert remote.EnvPrefix == ENV_PREFIX
        assert remote.GraceSeconds == 3600
        assert remote.Concurrency == 8
        assert model.workspace_name == CHANNEL

    def test_a_broken_config_is_refused(self, fs, run_dir):
        """A value the reader refused is not a run with a default instead."""
        write_text(run_dir, REPO_TEXT + '    Concurrency: abc\n')
        path = f'{run_dir}/config/{CONFIG_FILE}'
        with logger.mock_capture_writer() as capture:
            config = PackRepoConfig(CONFIG_FILE)
        assert capture.concat() == f"""\
WARNING | Invalid pack config value: ErrorInfoDetail(msg='Expected `int`, got `str` - at `$.Publish[...].Concurrency`', type=<ErrorType.TYPE_MISMATCH>, loc=('Publish', 'cos-main', 'Concurrency'), ctx=ErrorCtx(expected='int', got='str'), error_value=UNSET, loc_resolved=True, error_value_resolved=False), file={path}
INFO | Write config {path}
"""
        # the reader falls back to the default of the value, and records why
        assert config.data.Publish[REMOTE].Concurrency == 8
        with pytest.raises(ConfigError, match='Concurrency'):
            require_valid(config)

    def test_an_unknown_field_is_refused_and_names_itself(self, fs, run_dir):
        """A typo that breaks the repair is reported by its own name.

        msgspecerror repairs the file by deleting the key the model does not
        declare: a newer version keeps the remote without that key, an earlier
        one drops the whole remote with it. Neither result is a value a run can
        trust -- the operator may have meant a setting that is now gone -- so
        require_valid() refuses the file, and the error names the typo.
        """
        write_text(run_dir, REPO_TEXT + '    Typo: 1\n')
        path = f'{run_dir}/config/{CONFIG_FILE}'
        with logger.mock_capture_writer() as capture:
            config = PackRepoConfig(CONFIG_FILE)
        assert capture.concat() == f"""\
WARNING | Invalid pack config value: ErrorInfoDetail(msg='Object contains unknown field `Typo` - at `$.Publish[...]`', type=<ErrorType.UNKNOWN_FIELD>, loc=('Publish', 'cos-main', 'Typo'), ctx=ErrorCtx(), error_value=UNSET, loc_resolved=True, error_value_resolved=False), file={path}
INFO | Write config {path}
"""
        with pytest.raises(ConfigError, match='Typo'):
            require_valid(config)
        # the repair deleted the key, or the remote the key belongs to
        assert set(config.data.Publish) in ({REMOTE}, set())
        publish = msgspec.to_builtins(config.data.Publish)
        assert all('Typo' not in remote for remote in publish.values())
        # the error names the remote and the key, whatever repair was done
        assert len(config.errors) == 1
        error = config.errors[0]
        assert error.type is ErrorType.UNKNOWN_FIELD
        assert error.loc == ('Publish', REMOTE, 'Typo')

    def test_an_unknown_driver_is_refused(self, fs, run_dir):
        """A remote of a driver that does not exist is not dropped silently."""
        write_text(run_dir, REPO_TEXT.replace("Driver: cos", "Driver: s3"))
        path = f'{run_dir}/config/{CONFIG_FILE}'
        with logger.mock_capture_writer() as capture:
            config = PackRepoConfig(CONFIG_FILE)
        assert capture.concat() == f"""\
WARNING | Invalid pack config value: ErrorInfoDetail(msg="Invalid value 's3' - at `$.Publish[...].Driver`", type=<ErrorType.INVALID_TAG_VALUE>, loc=('Publish', 'cos-main', 'Driver'), ctx=ErrorCtx(), error_value=UNSET, loc_resolved=True, error_value_resolved=False), file={path}
INFO | Write config {path}
"""
        assert config.data.Publish == {}
        with pytest.raises(ConfigError, match='Driver'):
            require_valid(config)

    def test_a_valid_config_passes_the_check(self, fs, run_dir):
        """The config of a repo that publishes to the fake service is usable."""
        config = write_config(run_dir)
        assert require_valid(config) is None
        assert config.errors == []

    def test_the_driver_key_is_kept(self, fs, run_dir):
        """The file keeps saying which driver a remote is, through a rewrite."""
        write_config(run_dir, make_model({
            REMOTE: make_remote(),
            'nas': WebDavRemote(BaseUrl='https://nas.example/dav/pack'),
        }))
        with open(f'{run_dir}/config/{CONFIG_FILE}', encoding='utf-8') as f:
            text = f.read()
        assert 'Driver: cos' in text
        assert 'Driver: webdav' in text
        model = PackRepoConfig(CONFIG_FILE).data
        assert isinstance(model.Publish['nas'], WebDavRemote)

    def test_a_negative_grace_is_refused(self, fs, run_dir):
        """A negative grace would delete a generation before it was published.

        The bound is declared on the field, so the reader falls back to the
        default and records why, and the run that must not go on refuses the
        file instead of publishing with a value nobody wrote.
        """
        config = write_config(run_dir, make_model({REMOTE: make_remote(GraceSeconds=-1)}))
        assert config.data.Publish[REMOTE].GraceSeconds == 3600
        with pytest.raises(ConfigError, match='GraceSeconds'):
            require_valid(config)

    def test_a_grace_of_zero_is_refused(self, fs, run_dir):
        """A grace of zero turns the safety window off, so it is not a value.

        With zero, the barrier age is never below the grace and no key is ever
        younger than it either: the previous generation of a mirror that was
        switched a second ago would be deleted while a client that read the old
        barrier is still downloading it.
        """
        config = write_config(run_dir, make_model({REMOTE: make_remote(GraceSeconds=0)}))
        assert config.data.Publish[REMOTE].GraceSeconds == 3600
        with pytest.raises(ConfigError, match='GraceSeconds'):
            require_valid(config)

    def test_the_shortest_usable_grace(self, fs, run_dir):
        """One second is a policy of the operator, not a value the model refuses."""
        config = write_config(run_dir, make_model({REMOTE: make_remote(GraceSeconds=1)}))
        assert config.data.Publish[REMOTE].GraceSeconds == 1
        assert require_valid(config) is None

    def test_a_timeout_of_zero_is_refused(self, fs, run_dir):
        """A timeout of zero fails every request of the remote."""
        config = write_config(run_dir, make_model({REMOTE: make_remote(TimeoutSeconds=0)}))
        assert config.data.Publish[REMOTE].TimeoutSeconds == 120
        with pytest.raises(ConfigError, match='TimeoutSeconds'):
            require_valid(config)

    @pytest.mark.parametrize('value', [0, 17, -1])
    def test_a_concurrency_out_of_range_is_refused(self, fs, run_dir, value):
        """A Concurrency outside 1..16 falls back to the default and require_valid() refuses it."""
        config = write_config(run_dir, make_model({REMOTE: make_remote(Concurrency=value)}))
        assert config.data.Publish[REMOTE].Concurrency == 8
        with pytest.raises(ConfigError, match='Concurrency'):
            require_valid(config)

    @pytest.mark.parametrize('value', [1, 16])
    def test_a_concurrency_on_the_bound_is_accepted(self, fs, run_dir, value):
        """Both ends of 1..16 are usable values of Concurrency and ReadbackConcurrency."""
        config = write_config(run_dir, make_model({
            REMOTE: make_remote(Concurrency=value),
            'nas': WebDavRemote(
                BaseUrl='https://nas.example/dav/pack',
                Concurrency=value,
                ReadbackConcurrency=value),
        }))
        assert config.data.Publish[REMOTE].Concurrency == value
        assert config.data.Publish['nas'].Concurrency == value
        assert config.data.Publish['nas'].ReadbackConcurrency == value
        assert require_valid(config) is None

    @pytest.mark.parametrize('value', [0, 17, -1])
    def test_a_webdav_concurrency_out_of_range_is_refused(self, fs, run_dir, value):
        """A WebDav Concurrency outside 1..16 falls back to 10 and require_valid() refuses it."""
        config = write_config(run_dir, make_model({
            'nas': WebDavRemote(BaseUrl='https://nas.example/dav/pack', Concurrency=value),
        }))
        assert config.data.Publish['nas'].Concurrency == 10
        with pytest.raises(ConfigError, match='Concurrency'):
            require_valid(config)

    @pytest.mark.parametrize('value', [0, 17, -1])
    def test_a_readback_concurrency_out_of_range_is_refused(self, fs, run_dir, value):
        """A ReadbackConcurrency outside 1..16 falls back to 8 and require_valid() refuses it."""
        config = write_config(run_dir, make_model({
            'nas': WebDavRemote(
                BaseUrl='https://nas.example/dav/pack', ReadbackConcurrency=value),
        }))
        assert config.data.Publish['nas'].ReadbackConcurrency == 8
        with pytest.raises(ConfigError, match='ReadbackConcurrency'):
            require_valid(config)


class TestCredentials:
    """The environment variables of a remote."""

    def test_driver_name(self):
        """The driver of a remote is the tag of its variant."""
        assert driver_name(make_remote()) == 'cos'
        assert driver_name(WebDavRemote(BaseUrl='https://nas.example/dav')) == 'webdav'

    def test_env_value(self):
        """A value is read from the environment, an unset one is ''."""
        environ = {f'{ENV_PREFIX}_SECRET_ID': 'id'}
        assert env_value(ENV_PREFIX, 'SECRET_ID', environ=environ) == 'id'
        assert env_value(ENV_PREFIX, 'SESSION_TOKEN', environ=environ) == ''

    def test_a_missing_required_value_names_the_variable(self):
        """The error names the variable, never a value."""
        environ = {f'{ENV_PREFIX}_SECRET_ID': 'the-id-must-not-be-printed'}
        with pytest.raises(ConfigError) as caught:
            env_value(ENV_PREFIX, 'SECRET_KEY', required=True, environ=environ)
        message = str(caught.value)
        assert f'{ENV_PREFIX}_SECRET_KEY' in message
        assert 'the-id-must-not-be-printed' not in message

    @pytest.mark.trio
    async def test_the_default_prefix_of_the_driver(self, monkeypatch):
        """A remote without EnvPrefix reads the variables of the driver prefix."""
        remote = make_remote(EnvPrefix='')
        monkeypatch.setenv('ALASIO_COS_SECRET_ID', 'a')
        monkeypatch.setenv('ALASIO_COS_SECRET_KEY', 'b')
        # a store that read the two values instead of refusing the remote
        store = create_store(REMOTE, remote, CHANNEL)
        await store.aclose()
        # and one variable missing is refused
        monkeypatch.delenv('ALASIO_COS_SECRET_KEY')
        with pytest.raises(ConfigError, match='ALASIO_COS_SECRET_KEY'):
            create_store(REMOTE, remote, CHANNEL)


class TestCreateStore:
    """Building the store is the check: there is no separate validate pass."""

    @pytest.fixture(autouse=True)
    def env(self, monkeypatch):
        """The credentials of the fake service, so only the field checks fail."""
        monkeypatch.setenv(f'{ENV_PREFIX}_SECRET_ID', 'id')
        monkeypatch.setenv(f'{ENV_PREFIX}_SECRET_KEY', 'key')

    def test_an_empty_bucket(self):
        """A remote of the cos driver needs a bucket."""
        with pytest.raises(ConfigError, match='Bucket'):
            create_store(REMOTE, make_remote(Bucket=''), CHANNEL)

    def test_an_empty_region(self):
        """A remote of the cos driver needs a region."""
        with pytest.raises(ConfigError, match='Region'):
            create_store(REMOTE, make_remote(Region=''), CHANNEL)

    def test_an_unusable_bucket_name(self):
        """A bucket name with a path separator cannot be a host."""
        with pytest.raises(ConfigError, match='Bucket'):
            create_store(REMOTE, make_remote(Bucket='a/b'), CHANNEL)

    @pytest.mark.parametrize('prefix', ['pack//x', 'pack/../x', 'pack/./x'])
    def test_an_unusable_prefix(self, prefix):
        """A prefix the store would refuse is refused by the driver, by name.

        The store raises ValueError for such a prefix when it is built; the
        driver checks the same value first, so the failure is a ConfigError of
        the field the operator has to edit instead of a ValueError traced out
        of the store's constructor.
        """
        with pytest.raises(ConfigError, match='Prefix'):
            create_store(REMOTE, make_remote(Prefix=prefix), CHANNEL)

    @pytest.mark.parametrize('endpoint', [
        'ftp://example.com',
        'https://example.com/pack',
    ])
    def test_an_unusable_endpoint(self, endpoint):
        """An endpoint that is not the host of an http(s) origin is refused."""
        with pytest.raises(ConfigError, match='Endpoint'):
            create_store(REMOTE, make_remote(Endpoint=endpoint), CHANNEL)

    @pytest.mark.trio
    async def test_a_usable_prefix_and_endpoint(self):
        """The fields the driver now checks are still accepted when they are fine."""
        store = create_store(
            REMOTE,
            make_remote(Prefix='/pack/', Endpoint='http://fake-cos.local:9000'),
            CHANNEL)
        try:
            assert store.prefix.rstrip('/') == f'{REMOTE_PREFIX}/{CHANNEL}'
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_an_empty_prefix_publishes_at_the_bucket_root(self):
        """Prefix '' keeps the workspace as the first segment of the key.

        The empty string is the way to opt out of the default pack/: the
        object keys become ``{workspace}/{relative path}`` and the listing of
        the workspace does not include the objects of a sibling one.
        """
        store = create_store(REMOTE, make_remote(Prefix=''), CHANNEL)
        try:
            assert store.prefix == f'{CHANNEL}/'
        finally:
            await store.aclose()

    def test_a_missing_credential_is_refused_by_the_same_call(self, monkeypatch):
        """The store is built and its credentials read in one call, so a missing
        variable cannot slip through between a check and a build."""
        monkeypatch.delenv(f'{ENV_PREFIX}_SECRET_KEY')
        with pytest.raises(ConfigError, match='SECRET_KEY'):
            create_store(REMOTE, make_remote(), CHANNEL)

    @pytest.mark.trio
    async def test_a_usable_remote_builds_a_store(self):
        """The store of the fake service is bound to the workspace of the config."""
        store = create_store(REMOTE, make_remote(), CHANNEL)
        try:
            assert store.prefix.rstrip('/') == f'{REMOTE_PREFIX}/{CHANNEL}'
            assert store.concurrency == 8
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_the_store_carries_the_remote_settings(self):
        """The driver passes the timeout and concurrency of the remote to the store."""
        remote = make_remote(TimeoutSeconds=321, Concurrency=6)
        store = create_store(REMOTE, remote, CHANNEL)
        try:
            assert store.prefix.rstrip('/') == f'{REMOTE_PREFIX}/{CHANNEL}'
            assert store.timeout == 321.0
            assert store.api.timeout == 321.0
            timeout = store.api._request_timeout()
            assert timeout.read == 321.0
            assert timeout.write == 321.0
            assert store.concurrency == 6
            assert store.api._limiter.get_default().total_tokens == 6
        finally:
            await store.aclose()

    @pytest.mark.trio
    @pytest.mark.parametrize('value, expected', [(1, 1), (4, 4), (64, 16), (0, 1)])
    async def test_the_remote_concurrency_configures_the_store_limiter(self, value, expected):
        """The Concurrency of a remote bounds the requests of its store API."""
        store = create_store(REMOTE, make_remote(Concurrency=value), CHANNEL)
        try:
            assert store.concurrency == expected
            assert store.api._limiter.get_default().total_tokens == expected
        finally:
            await store.aclose()

    def test_the_default_config_of_a_repo_has_nothing_to_publish(self):
        """An empty Publish map is valid: the repo publishes nowhere."""
        assert PackRepoModel().Publish == {}


# the environment prefix of the webdav remote of the driver tests
WEBDAV_ENV = 'ALASIO_TEST_WEBDAV'


def make_webdav_remote(**kwargs):
    """
    A webdav remote of the tests, pointed at example hosts.

    The store is never called in these tests: the store constructor validates
    the fields and opens no connection, so the hosts only have to be valid.

    Args:
        **kwargs: Overrides of the config fields

    Returns:
        WebDavRemote: The remote
    """
    fields = dict(
        BaseUrl='https://nas.example:5006/dav/pack',
        DirectBaseUrl='https://vip.123pan.cn/test-uid/pack',
        EnvPrefix=WEBDAV_ENV,
    )
    fields.update(kwargs)
    return WebDavRemote(**fields)


class TestWebDavDriver:
    """The webdav driver, from a configured remote to a Pan123WebDavStore."""

    @pytest.fixture(autouse=True)
    def credentials(self, monkeypatch):
        """The USERNAME / PASSWORD of the remote of the tests."""
        monkeypatch.setenv(f'{WEBDAV_ENV}_USERNAME', 'webdav-user')
        monkeypatch.setenv(f'{WEBDAV_ENV}_PASSWORD', 'webdav-pass')

    def test_an_empty_base_url_is_refused(self):
        """A remote without a BaseUrl has no collection to publish to."""
        with pytest.raises(ConfigError, match='BaseUrl'):
            create_store('nas', make_webdav_remote(BaseUrl=''), CHANNEL)

    @pytest.mark.parametrize('base_url', [
        'ftp://nas.example/dav',
        'https://nas.example/dav?x=1',
        'https://nas.example/dav#frag',
        'https://user:pass@nas.example/dav',
    ])
    def test_an_unusable_base_url_is_refused(self, base_url):
        """A BaseUrl that is not a plain http(s) collection is refused by name."""
        with pytest.raises(ConfigError, match='BaseUrl'):
            create_store('nas', make_webdav_remote(BaseUrl=base_url), CHANNEL)

    @pytest.mark.parametrize('direct_base_url', [
        'ftp://vip.example/pack',
        'https://vip.example/pack?x=1',
        'https://vip.example/pack#frag',
        'https://user:pass@vip.example/pack',
    ])
    def test_an_unusable_direct_base_url_is_refused(self, direct_base_url):
        """A DirectBaseUrl is checked with the same rules as BaseUrl."""
        with pytest.raises(ConfigError, match='DirectBaseUrl'):
            create_store(
                'nas', make_webdav_remote(DirectBaseUrl=direct_base_url), CHANNEL)

    def test_the_direct_base_url_is_checked_even_when_readback_is_off(self):
        """A broken DirectBaseUrl is refused even with ReadbackMaxBytes 0."""
        with pytest.raises(ConfigError, match='DirectBaseUrl'):
            create_store(
                'nas',
                make_webdav_remote(
                    DirectBaseUrl='ftp://vip.example/pack', ReadbackMaxBytes=0),
                CHANNEL)

    @pytest.mark.parametrize('value', [-1, True, 'many'])
    def test_an_unusable_readback_bound_is_refused(self, value):
        """An unusable ReadbackMaxBytes is refused by the store as a ConfigError."""
        with pytest.raises(ConfigError, match='readback_max_bytes'):
            create_store(
                'nas', make_webdav_remote(ReadbackMaxBytes=value), CHANNEL)

    @pytest.mark.parametrize('value', [0, -1, 'soon'])
    def test_an_unusable_readback_timeout_is_refused(self, value):
        """An unusable ReadbackTimeoutSeconds is refused by the store as a ConfigError."""
        with pytest.raises(ConfigError, match='timeout'):
            create_store(
                'nas', make_webdav_remote(ReadbackTimeoutSeconds=value), CHANNEL)

    def test_missing_credentials_name_the_variable(self, monkeypatch):
        """A missing credential names the variable of the remote prefix."""
        remote = make_webdav_remote()
        monkeypatch.delenv(f'{WEBDAV_ENV}_USERNAME')
        with pytest.raises(ConfigError, match=f'{WEBDAV_ENV}_USERNAME'):
            create_store('nas', remote, CHANNEL)
        monkeypatch.setenv(f'{WEBDAV_ENV}_USERNAME', 'webdav-user')
        monkeypatch.delenv(f'{WEBDAV_ENV}_PASSWORD')
        with pytest.raises(ConfigError, match=f'{WEBDAV_ENV}_PASSWORD'):
            create_store('nas', remote, CHANNEL)

    def test_a_username_with_a_colon_is_refused(self, monkeypatch):
        """A Basic username cannot carry ':': the service cannot split it."""
        monkeypatch.setenv(f'{WEBDAV_ENV}_USERNAME', 'bad:name')
        with pytest.raises(ConfigError, match='USERNAME') as caught:
            create_store('nas', make_webdav_remote(), CHANNEL)
        assert 'bad:name' not in str(caught.value)

    @pytest.mark.trio
    async def test_the_default_env_prefix_is_alasio_123pan_webdav(self, monkeypatch):
        """A remote without EnvPrefix reads ALASIO_123PAN_WEBDAV_USERNAME / _PASSWORD."""
        monkeypatch.setenv('ALASIO_123PAN_WEBDAV_USERNAME', 'default-user')
        monkeypatch.setenv('ALASIO_123PAN_WEBDAV_PASSWORD', 'default-pass')
        remote = make_webdav_remote(EnvPrefix='')
        store = create_store('nas', remote, CHANNEL)
        expected = base64.b64encode(b'default-user:default-pass').decode('ascii')
        try:
            assert store.api._authorization == f'Basic {expected}'
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_the_store_carries_the_remote_settings(self):
        """The driver passes every remote field to the store of the workspace."""
        remote = make_webdav_remote(
            ReadbackMaxBytes=4096, TimeoutSeconds=321, Concurrency=6,
            ReadbackConcurrency=4, ReadbackTimeoutSeconds=77)
        store = create_store('nas', remote, CHANNEL)
        expected = base64.b64encode(b'webdav-user:webdav-pass').decode('ascii')
        try:
            assert store.base_url == 'https://nas.example:5006/dav/pack'
            assert store.prefix == f'{CHANNEL}/'
            assert store.timeout == 321.0
            assert store.concurrency['default'] == 6
            assert store.api._limiter.get_default().total_tokens == 6
            assert store.readback_max_bytes == 4096
            assert store.cdn_api is not None
            assert store.cdn_api.base_url == 'https://vip.123pan.cn/test-uid/pack'
            assert store.cdn_api.default_concurrency == 4
            assert store.cdn_api._limiter.get_default().total_tokens == 4
            assert store.cdn_api.timeout == 77.0
            assert store.api._authorization == f'Basic {expected}'
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_the_default_concurrency_covers_a_write_phase(self):
        """The default channel limit is above the sum of the operation limits it carries.

        The WebDAV proofs (get), uploads and MKCOLs of a publication run at the
        same time: the channel limit must exceed their sum so none of them
        queues on the global limiter instead of its own operation limit.
        """
        store = create_store('nas', make_webdav_remote(), CHANNEL)
        try:
            assert store.default_concurrency == DEFAULT_CONCURRENCY['default']
            assert store.api._limiter.get_default().total_tokens == DEFAULT_CONCURRENCY['default']
            limits = DEFAULT_CONCURRENCY
            assert store.default_concurrency > (
                limits['get'] + limits['upload'] + limits['mkcol'])
        finally:
            await store.aclose()

    @pytest.mark.trio
    @pytest.mark.parametrize('kwargs', [
        {'DirectBaseUrl': ''},
        {'DirectBaseUrl': None},
        {'ReadbackMaxBytes': 0},
    ])
    async def test_the_direct_channel_can_be_disabled(self, kwargs):
        """An empty DirectBaseUrl or a zero bound leaves the CDN API unbuilt."""
        store = create_store('nas', make_webdav_remote(**kwargs), CHANNEL)
        try:
            assert store.cdn_api is None
        finally:
            await store.aclose()

    @pytest.mark.trio
    @pytest.mark.parametrize('value, expected', [(1, 1), (4, 4), (64, 16), (0, 1)])
    async def test_the_remote_concurrency_configures_the_store_limiter(self, value, expected):
        """The Concurrency of a remote bounds the requests of the webdav store."""
        store = create_store('nas', make_webdav_remote(Concurrency=value), CHANNEL)
        try:
            assert store.concurrency['default'] == expected
            assert store.api._limiter.get_default().total_tokens == expected
        finally:
            await store.aclose()

    @pytest.mark.trio
    @pytest.mark.parametrize('value, expected', [(1, 1), (4, 4), (64, 16), (0, 1), (-3, 1)])
    async def test_the_readback_concurrency_configures_only_the_cdn_limiter(self, value, expected):
        """ReadbackConcurrency is independent of the origin Concurrency of the remote."""
        store = create_store(
            'nas', make_webdav_remote(Concurrency=2, ReadbackConcurrency=value), CHANNEL)
        try:
            assert store.concurrency['default'] == 2
            assert store.api._limiter.get_default().total_tokens == 2
            assert store.cdn_api.default_concurrency == expected
            assert store.cdn_api._limiter.get_default().total_tokens == expected
        finally:
            await store.aclose()

    @pytest.mark.trio
    async def test_the_concurrency_argument_overrides_the_remote(self):
        """The concurrency of the run overrides Concurrency but keeps ReadbackConcurrency."""
        store = create_store(
            'nas', make_webdav_remote(Concurrency=6, ReadbackConcurrency=5), CHANNEL, concurrency=2)
        try:
            assert store.concurrency['default'] == 2
            assert store.cdn_api.default_concurrency == 5
        finally:
            await store.aclose()

    def test_an_unusable_workspace_name_is_refused(self):
        """The workspace is the prefix of the store and must be one component."""
        with pytest.raises(ConfigError, match='workspace'):
            create_store('nas', make_webdav_remote(), 'Author_Repo/master')
