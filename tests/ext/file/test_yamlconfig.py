from os.path import abspath
from typing import Dict, List

import msgspec
import pytest
import yaml
from msgspec import Meta, Struct
from typing_extensions import Annotated

from alasio.ext.file.yamlconfig import ANY_KEY, YamlConfig, build_help_map
from alasio.ext.path import PathStr
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

# Complete logs of the operations that write to the log file.
WRITE = "INFO | Write config /config.yaml\n"
MISSING_WARNING = (
    "WARNING | Invalid deploy config value: [Errno 2] No such file or directory: "
    f"'{PathStr.new(abspath('/config.yaml'))}'\n"
)
MISSING_WRITE = MISSING_WARNING + WRITE
MISSING_WRITE2 = MISSING_WARNING + WRITE * 2
INVALID_YAML_WARNING = """\
WARNING | Invalid deploy config value: while parsing a flow sequence
  in "<byte string>", line 1, column 7
did not find expected ',' or ']'
  in "<byte string>", line 2, column 1
"""
INVALID_YAML_WRITE = INVALID_YAML_WARNING + WRITE
NON_UTF8_WARNING = """\
WARNING | Invalid deploy config value: unacceptable character #x00ff: invalid leading UTF-8 octet
  in "<byte string>", position 6
"""
NON_UTF8_WRITE = NON_UTF8_WARNING + WRITE
PORT_WARNING = (
    "WARNING | Invalid deploy config value: ErrorInfoDetail(msg='Expected `int`, got `str` "
    "- at `$.port`', type=<ErrorType.TYPE_MISMATCH>, loc=('port',), "
    "ctx=ErrorCtx(expected='int', got='str'), error_value=UNSET, loc_resolved=True, "
    "error_value_resolved=False)\n"
)
PORT_WRITE = PORT_WARNING + WRITE
NESTED_PORT_WARNING = (
    "WARNING | Invalid deploy config value: ErrorInfoDetail(msg='Expected `int`, got `str` "
    "- at `$.inner.port`', type=<ErrorType.TYPE_MISMATCH>, loc=('inner', 'port'), "
    "ctx=ErrorCtx(expected='int', got='str'), error_value=UNSET, loc_resolved=True, "
    "error_value_resolved=False)\n"
)
NESTED_PORT_WRITE = NESTED_PORT_WARNING + WRITE
ITEMS_1_WARNING = (
    "WARNING | Invalid deploy config value: ErrorInfoDetail(msg='Expected `str`, got `int` "
    "- at `$.items[1]`', type=<ErrorType.TYPE_MISMATCH>, loc=('items', 1), "
    "ctx=ErrorCtx(expected='str', got='int'), error_value=UNSET, loc_resolved=True, "
    "error_value_resolved=False)\n"
)
ITEMS_2_WARNING = (
    "WARNING | Invalid deploy config value: ErrorInfoDetail(msg='Expected `str`, got `int` "
    "- at `$.items[2]`', type=<ErrorType.TYPE_MISMATCH>, loc=('items', 3), "
    "ctx=ErrorCtx(expected='str', got='int'), error_value=UNSET, loc_resolved=True, "
    "error_value_resolved=False)\n"
)
DICT_VALUE_WARNING = (
    "WARNING | Invalid deploy config value: ErrorInfoDetail(msg='Expected `int`, got `str` "
    "- at `$.mapping[...]`', type=<ErrorType.TYPE_MISMATCH>, loc=('mapping', 'bad'), "
    "ctx=ErrorCtx(expected='int', got='str'), error_value=UNSET, loc_resolved=True, "
    "error_value_resolved=False)\n"
)
DICT_KEY_WARNING = (
    "WARNING | Invalid deploy config value: ErrorInfoDetail(msg='Expected `str`, got `bool` "
    "- at `key` in `$.mapping`', type=<ErrorType.TYPE_MISMATCH>, loc=('mapping', True), "
    "ctx=ErrorCtx(expected='str', got='bool'), error_value=UNSET, loc_resolved=True, "
    "error_value_resolved=False)\n"
)
SET_PORT_WARNING = (
    "WARNING | Invalid deploy config value: Expected `int`, got `str` - at `$.port`\n"
)
KEY_NOPE_WARNING = (
    "WARNING | Invalid deploy config value: \"Key path ('nope',) does not exist in data\"\n"
)
KEY_INNER_NOPE_WARNING = (
    "WARNING | Invalid deploy config value: "
    "\"Key path ('inner', 'nope') does not exist in data\"\n"
)
KEY_NAME_X_WARNING = (
    "WARNING | Invalid deploy config value: "
    "\"Key path ('name', 'x') does not exist in data\"\n"
)
EMPTY_KEY_WARNING = (
    "WARNING | Invalid deploy config value: Key path must not be empty, got ()\n"
)
WRITTEN = "INFO | Write config /written.yaml\n"


def read_config(config, expected):
    """Read the data of a config and assert the complete log of the read."""
    with logger.mock_capture_writer() as capture:
        data = config.data
    assert capture.concat() == expected
    return data


def write_config(config, expected, **kwargs):
    """Write a config and assert the complete log of the write."""
    with logger.mock_capture_writer() as capture:
        result = config.write(**kwargs)
    assert capture.concat() == expected
    return result


def validate_config(config, expected):
    """Validate a config and assert the complete log of the validation."""
    with logger.mock_capture_writer() as capture:
        result = config.validate()
    assert capture.concat() == expected
    return result


def set_config(config, key, value, expected):
    """Set a key of a config and assert the complete log of the set."""
    with logger.mock_capture_writer() as capture:
        result = config.set(key, value)
    assert capture.concat() == expected
    return result


class Config(Struct):
    """Flat model used in tests."""

    port: int = 8080
    name: str = "server"
    debug: bool = False


class CommentedConfig(Struct):
    """Model with help comments used in tests."""
    port: Annotated[int, Meta(extra={"help": "line 1\nline 2"})] = 8080
    name: Annotated[str, Meta(extra={"help": "server name"})] = "server"


class InnerConfig(Struct):
    """Inner model used in tests."""

    port: Annotated[int, Meta(extra={"help": "inner port"})] = 8080


class OuterConfig(Struct):
    """Outer model used in tests."""

    inner: InnerConfig = msgspec.field(default_factory=InnerConfig)
    name: str = "server"


class MultiLineConfig(Struct):
    """Model with multiline string used in tests."""

    desc: str = "line1\nline2"


class ListConfig(Struct):
    """Model with a list of strings used in tests."""

    items: Annotated[List[str], Meta(extra={"help": "list items"})] = msgspec.field(default_factory=list)


class DictConfig(Struct):
    """Model with a dict of ints used in tests."""

    mapping: Annotated[Dict[str, int], Meta(extra={"help": "mapping"})] = msgspec.field(default_factory=dict)


class ItemConfig(Struct):
    """Element of the sequence of SequenceConfig, used in tests."""

    Name: Annotated[str, Meta(extra={"help": "item name"})] = ""
    Desc: Annotated[str, Meta(extra={"help": "item description"})] = ""


class SequenceConfig(Struct):
    """Model with a list of structs used in tests."""

    Items: Annotated[List[ItemConfig], Meta(extra={"help": "the items"})] = msgspec.field(default_factory=list)
    Names: Annotated[List[str], Meta(extra={"help": "the names"})] = msgspec.field(default_factory=list)


class SecretPasswordConfig(Struct):
    """Model with a password field used in secret tests."""

    password: str = "password"
    name: str = "server"


class SecretPasswordYamlConfig(YamlConfig):
    """YamlConfig subclass that hides password values in show(), like YamlConfigWithPassword."""

    def _secrete_value(self, path):
        if 'password' in path:
            return '********'
        return super()._secrete_value(path)


class TestYamlConfigInit:
    def test_model_not_struct(self):
        with pytest.raises(TypeError, match="msgspec.Struct"):
            YamlConfig("config.yaml", dict)

    def test_model_not_default_constructible(self, fs):
        class NoDefault(Struct):
            port: int

        with pytest.raises(ValueError, match="default constructible"):
            YamlConfig('/config.yaml', NoDefault)


class TestBuildHelpMap:
    def test_help_of_the_model(self):
        """The comment of a node is the help of the field it came from."""
        assert build_help_map(CommentedConfig) == {
            ('port',): ['line 1', 'line 2'],
            ('name',): 'server name',
        }

    def test_a_key_without_help_is_in_the_map(self):
        """The node is defined by the model, it is in the map with no help."""
        assert build_help_map(Config) == {
            ('port',): None,
            ('name',): None,
            ('debug',): None,
        }

    def test_same_key_different_levels(self):
        class Inner(Struct):
            port: Annotated[int, Meta(extra={'help': 'inner port help'})] = 1

        class Outer(Struct):
            port: Annotated[int, Meta(extra={'help': 'outer port help'})] = 2
            inner: Inner = msgspec.field(default_factory=Inner)

        assert build_help_map(Outer) == {
            ('port',): 'outer port help',
            ('inner',): None,
            ('inner', 'port'): 'inner port help',
        }

    def test_sequence_element(self):
        """The element of a sequence has no key, its level is ANY_KEY."""
        assert build_help_map(SequenceConfig) == {
            ('Items',): 'the items',
            ('Items', ANY_KEY): None,
            ('Items', ANY_KEY, 'Name'): 'item name',
            ('Items', ANY_KEY, 'Desc'): 'item description',
            ('Names',): 'the names',
            ('Names', ANY_KEY): None,
        }

    def test_the_map_follows_the_model(self):
        """The map is the same whatever the data holds, even an empty container."""
        assert build_help_map(SequenceConfig()) == build_help_map(SequenceConfig)
        assert build_help_map(SequenceConfig(Items=[ItemConfig(Name='a')])) == build_help_map(SequenceConfig)

    def test_omit_defaults(self):
        """The map describes the model, a field the dump may skip still has one."""
        class Model(Struct, omit_defaults=True):
            kept: Annotated[str, Meta(extra={'help': 'kept help'})] = 'k'
            default: Annotated[str, Meta(extra={'help': 'default help'})] = 'd'

        assert build_help_map(Model) == {
            ('kept',): 'kept help',
            ('default',): 'default help',
        }


class TestYamlConfigRead:
    def test_missing_file_returns_defaults(self, fs):
        config = YamlConfig('/config.yaml', Config)
        assert read_config(config, MISSING_WRITE) == Config()
        # FileNotFoundError is recorded as an error
        assert len(config.errors) == 1
        assert isinstance(config.errors[0], FileNotFoundError)

    def test_read_values(self, fs):
        fs.create_file('/config.yaml', contents="""\
# comment
port: 9090
name: custom
""")
        config = YamlConfig('/config.yaml', Config)
        assert config.data.port == 9090
        assert config.data.name == "custom"
        assert config.errors == []

    def test_read_attribute_access(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
""")
        config = YamlConfig('/config.yaml', Config)
        assert config.data.port == 9090

    def test_read_invalid_value_falls_back_to_default(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: not-a-number
name: custom
""")
        config = YamlConfig('/config.yaml', Config)
        data = read_config(config, PORT_WRITE)
        assert data.port == 8080
        assert data.name == "custom"
        assert config.errors

    def test_read_unknown_key_ignored(self, fs):
        fs.create_file('/config.yaml', contents="""\
unknown: 1
port: 9090
""")
        config = YamlConfig('/config.yaml', Config)
        assert config.data.port == 9090

    def test_read_invalid_yaml(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: [unclosed
""")
        config = YamlConfig('/config.yaml', Config)
        assert read_config(config, INVALID_YAML_WRITE) == Config()
        # yaml.YAMLError is recorded as an error
        assert len(config.errors) == 1
        assert isinstance(config.errors[0], yaml.YAMLError)

    def test_read_non_utf8(self, fs):
        # Invalid utf-8 bytes can't be expressed with multiline string
        fs.create_file('/config.yaml', contents=b"port: \xff\xfe\n")
        config = YamlConfig('/config.yaml', Config)
        assert read_config(config, NON_UTF8_WRITE) == Config()
        # yaml.YAMLError (ReaderError) is recorded as an error
        assert len(config.errors) == 1
        assert isinstance(config.errors[0], yaml.YAMLError)

    def test_read_bom(self, fs):
        # BOM bytes can't be expressed with multiline string
        fs.create_file('/config.yaml', contents=b"\xef\xbb\xbfport: 9090\n")
        config = YamlConfig('/config.yaml', Config)
        assert config.data.port == 9090

    def test_read_numeric_string_keeps_type(self, fs):
        fs.create_file('/config.yaml', contents="""\
name: '8080'
""")
        config = YamlConfig('/config.yaml', Config)
        assert config.data.name == "8080"

    def test_read_list_value(self, fs):
        class ListConfig(Struct):
            ports: list = msgspec.field(default_factory=list)

        fs.create_file('/config.yaml', contents="""\
ports: [4, 5, 6]
""")
        config = YamlConfig('/config.yaml', ListConfig)
        assert config.data.ports == [4, 5, 6]

    def test_read_nested_struct(self, fs):
        fs.create_file('/config.yaml', contents="""\
inner:
  port: 9090
name: custom
""")
        config = YamlConfig('/config.yaml', OuterConfig)
        assert config.data == OuterConfig(inner=InnerConfig(port=9090), name="custom")

    def test_read_multiline_string(self, fs):
        fs.create_file('/config.yaml', contents="""\
desc: |-
  hello
  world
""")
        config = YamlConfig('/config.yaml', MultiLineConfig)
        assert config.data.desc == "hello\nworld"


class TestYamlConfigLazy:
    """data is read on the first access, __init__ does not touch the disk."""

    def test_init_does_not_read(self, fs):
        """Construction does not read or create the file."""
        config = YamlConfig('/config.yaml', Config)
        assert not fs.exists('/config.yaml')
        assert config.errors == []
        # The first access reads the file, the missing file is created
        assert read_config(config, MISSING_WRITE) == Config()
        assert fs.exists('/config.yaml')

    def test_init_does_not_fix(self, fs):
        """An invalid file is not fixed before the first data access."""
        fs.create_file('/config.yaml', contents="port: [unclosed\n")
        YamlConfig('/config.yaml', Config)
        assert open('/config.yaml', encoding="utf-8").read() == "port: [unclosed\n"

    def test_data_cached(self, fs):
        """The file is read once, a later change of the file is not seen."""
        fs.create_file('/config.yaml', contents='port: 9090\n')
        config = YamlConfig('/config.yaml', Config)
        assert config.data.port == 9090
        with open('/config.yaml', 'w', encoding="utf-8") as f:
            f.write('port: 7070\n')
        assert config.data.port == 9090


class TestYamlConfigAutoFix:
    """The first data access writes back fixed values when the read found errors."""

    def test_auto_fix_invalid_value(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: not-a-number
name: custom
""")
        config = YamlConfig('/config.yaml', Config)
        # Invalid field falls back to default, valid fields are preserved
        assert read_config(config, PORT_WRITE) == Config(port=8080, name="custom")
        assert config.errors
        # File is rewritten with the fixed values
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
port: 8080
name: custom
debug: false
"""

    def test_auto_fix_nested(self, fs):
        fs.create_file('/config.yaml', contents="""\
inner:
  port: not-a-number
name: custom
""")
        first = YamlConfig('/config.yaml', OuterConfig)
        # The first access reads and fixes the file
        assert read_config(first, NESTED_PORT_WRITE) == OuterConfig(
            inner=InnerConfig(port=8080), name="custom")
        assert first.errors
        # Second read has no errors, the file is now valid
        config2 = YamlConfig('/config.yaml', OuterConfig)
        assert config2.data == OuterConfig(inner=InnerConfig(port=8080), name="custom")
        assert config2.errors == []

    def test_auto_fix_round_trip(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: not-a-number
""")
        first = YamlConfig('/config.yaml', Config)
        _ = read_config(first, PORT_WRITE)
        config2 = YamlConfig('/config.yaml', Config)
        assert config2.data == Config()
        assert config2.errors == []

    def test_auto_fix_keeps_errors(self, fs):
        # Errors of the read are still exposed after the auto fix
        fs.create_file('/config.yaml', contents="""\
port: not-a-number
""")
        config = YamlConfig('/config.yaml', Config)
        _ = read_config(config, PORT_WRITE)
        assert config.errors

    def test_no_write_on_valid(self, fs):
        text = """\
port: 9090
name: custom
"""
        fs.create_file('/config.yaml', contents=text)
        config = YamlConfig('/config.yaml', Config)
        _ = config.data
        # Valid file is not rewritten
        assert open('/config.yaml', encoding="utf-8").read() == text

    def test_auto_fix_invalid_yaml(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: [unclosed
""")
        config = YamlConfig('/config.yaml', Config)
        _ = read_config(config, INVALID_YAML_WRITE)
        # Invalid yaml is replaced with default values
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
port: 8080
name: server
debug: false
"""

    def test_auto_fix_missing_file(self, fs):
        config = YamlConfig('/config.yaml', Config)
        _ = read_config(config, MISSING_WRITE)
        # Missing file is created with default values
        assert fs.exists('/config.yaml')
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
port: 8080
name: server
debug: false
"""

    def test_auto_fix_non_utf8(self, fs):
        fs.create_file('/config.yaml', contents=b"port: \xff\xfe\n")
        config = YamlConfig('/config.yaml', Config)
        _ = read_config(config, NON_UTF8_WRITE)
        # Non-utf8 file is replaced with default values
        text = open('/config.yaml', 'rb').read()
        assert text == "port: 8080\nname: server\ndebug: false\n".encode('utf-8')


class TestYamlConfigLogger:
    """Logger outputs are captured with logger.mock_capture_writer."""

    def test_read_invalid_value_logs_warning(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: not-a-number
""")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            _ = config.data
        assert capture.concat() == PORT_WRITE
        assert capture.fd.any_contains("Invalid deploy config value")
        assert capture.backend.any_contains("Invalid deploy config value")
        assert capture.count_warning() >= 1

    def test_read_valid_no_warning(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
""")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            _ = config.data
        assert capture.concat() == ''

    def test_validate_invalid_logs_warning(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
""")
        config = YamlConfig('/config.yaml', Config)
        config.data.port = "not-a-number"
        with logger.mock_capture_writer() as capture:
            assert config.validate() is False
        assert capture.concat() == PORT_WARNING
        assert capture.fd.any_contains("Invalid deploy config value")
        assert capture.count_warning() >= 1

    def test_validate_valid_no_warning(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
""")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            assert config.validate() is True
        assert capture.concat() == ''

    def test_write_logs_info(self, fs):
        config = YamlConfig('/config.yaml', Config)
        data = read_config(config, MISSING_WRITE)
        data.port = 9090
        with logger.mock_capture_writer() as capture:
            assert config.write() is True
        assert capture.concat() == WRITE
        assert capture.fd.any_contains("Write config")
        assert capture.backend.any_contains("Write config")
        assert capture.count_info() >= 1

    def test_write_skip_same_no_info(self, fs):
        config = YamlConfig('/config.yaml', Config)
        assert write_config(config, MISSING_WRITE2, skip_same=False) is True
        with logger.mock_capture_writer() as capture:
            assert config.write(skip_same=True) is False
        assert capture.concat() == ''

    def test_auto_fix_logs_warning_then_info(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: not-a-number
""")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            _ = config.data
        # warning from read(), info from the auto-fix write()
        assert capture.concat() == """\
WARNING | Invalid deploy config value: ErrorInfoDetail(msg='Expected `int`, got `str` - at `$.port`', type=<ErrorType.TYPE_MISMATCH>, loc=('port',), ctx=ErrorCtx(expected='int', got='str'), error_value=UNSET, loc_resolved=True, error_value_resolved=False)
INFO | Write config /config.yaml
"""

    def test_read_invalid_yaml_logs_warning_then_info(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: [unclosed
""")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            _ = config.data
        assert capture.concat() == """\
WARNING | Invalid deploy config value: while parsing a flow sequence
  in "<byte string>", line 1, column 7
did not find expected ',' or ']'
  in "<byte string>", line 2, column 1
INFO | Write config /config.yaml
"""

    def test_read_missing_file_logs_warning_then_info(self, fs):
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            _ = config.data
        assert capture.concat() == f"""\
WARNING | Invalid deploy config value: [Errno 2] No such file or directory: '{PathStr.new(abspath('/config.yaml'))}'
INFO | Write config /config.yaml
"""

    def test_read_non_utf8_logs_warning_then_info(self, fs):
        fs.create_file('/config.yaml', contents=b"port: \xff\xfe\n")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            _ = config.data
        assert capture.concat() == """\
WARNING | Invalid deploy config value: unacceptable character #x00ff: invalid leading UTF-8 octet
  in "<byte string>", position 6
INFO | Write config /config.yaml
"""


class TestYamlConfigWrite:
    def test_write_comments_of_a_sequence_element(self, fs):
        """A struct in a list is written with the help of its fields.

        The element of a sequence has no name, so the help of its fields is
        matched through a wildcard at the depth of the element: every element
        of the list is commented, and the file reads back into the same data.
        """
        config = YamlConfig('/config.yaml', SequenceConfig)
        data = read_config(config, MISSING_WRITE)
        data.Items = [
            ItemConfig(Name='a', Desc='line1\nline2'),
            ItemConfig(Name='b'),
        ]
        data.Names = ['master', 'dev']
        assert write_config(config, WRITE) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# the items
Items:
# item name
- Name: a
  # item description
  Desc: |-
    line1
    line2
# item name
- Name: b
  # item description
  Desc: ''
# the names
Names:
- master
- dev
"""
        # the comments are text of the file, not data: it reads back unchanged
        read = YamlConfig('/config.yaml', SequenceConfig)
        assert read.errors == []
        assert read.data == config.data

    def test_write_comments(self, fs):
        config = YamlConfig('/config.yaml', CommentedConfig)
        write_config(config, MISSING_WRITE)
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# line 1
# line 2
port: 8080
# server name
name: server
"""

    def test_write_creates_file(self, fs):
        config = YamlConfig('/config.yaml', Config)
        assert write_config(config, MISSING_WRITE2, skip_same=False) is True
        assert fs.exists('/config.yaml')

    def test_write_template(self, fs):
        """template=True writes the model, the edited file on the disk is replaced."""
        fs.create_file('/config.yaml', contents="""\
port: 9090
name: custom
""")
        config = YamlConfig('/config.yaml', CommentedConfig)
        assert write_config(config, WRITE, template=True) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# line 1
# line 2
port: 8080
# server name
name: server
"""

    def test_write_template_does_not_read(self, fs):
        """template=True does not read the file: an invalid file is replaced without a read warning."""
        fs.create_file('/config.yaml', contents="""\
port: [unclosed
""")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            assert config.write(template=True) is True
        assert capture.concat() == WRITE
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
port: 8080
name: server
debug: false
"""

    def test_write_template_skip_same(self, fs):
        """A template that is already on the disk is not written again."""
        config = YamlConfig('/config.yaml', Config)
        assert write_config(config, WRITE, template=True) is True
        assert write_config(config, '', template=True) is False

    def test_write_template_uses_model(self, fs):
        """template=True writes the model defaults, not the current data."""
        config = YamlConfig('/config.yaml', Config)
        data = read_config(config, MISSING_WRITE)
        data.port = 9090
        assert write_config(config, WRITE) is True
        assert write_config(config, WRITE, template=True) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
port: 8080
name: server
debug: false
"""

    def test_write_round_trip(self, fs):
        config = YamlConfig('/config.yaml', Config)
        data = read_config(config, MISSING_WRITE)
        data.port = 9090
        data.name = "custom"
        data.debug = True
        assert write_config(config, WRITE) is True

        config2 = YamlConfig('/config.yaml', Config)
        assert config2.data == Config(port=9090, name="custom", debug=True)

    def test_write_round_trip_numeric_string(self, fs):
        class StringConfig(Struct):
            port: str = "8080"

        config = YamlConfig('/config.yaml', StringConfig)
        write_config(config, MISSING_WRITE)

        config2 = YamlConfig('/config.yaml', StringConfig)
        assert config2.data == StringConfig(port="8080")

    def test_write_nested_round_trip(self, fs):
        config = YamlConfig('/config.yaml', OuterConfig)
        data = read_config(config, MISSING_WRITE)
        data.inner.port = 9090
        assert write_config(config, WRITE) is True

        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
inner:
  # inner port
  port: 9090
name: server
"""

        config2 = YamlConfig('/config.yaml', OuterConfig)
        assert config2.data == OuterConfig(inner=InnerConfig(port=9090))

    def test_write_multiline_round_trip(self, fs):
        config = YamlConfig('/config.yaml', MultiLineConfig)
        data = read_config(config, MISSING_WRITE)
        data.desc = "hello\nworld"
        assert write_config(config, WRITE) is True

        config2 = YamlConfig('/config.yaml', MultiLineConfig)
        assert config2.data == MultiLineConfig(desc="hello\nworld")

    def test_write_same_key_different_levels(self, fs):
        class Inner(Struct):
            port: Annotated[int, Meta(extra={"help": "inner port help"})] = 1

        class Outer(Struct):
            port: Annotated[int, Meta(extra={"help": "outer port help"})] = 2
            inner: Inner = msgspec.field(default_factory=Inner)

        config = YamlConfig('/config.yaml', Outer)
        write_config(config, MISSING_WRITE)

        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# outer port help
port: 2
inner:
  # inner port help
  port: 1
"""

        config2 = YamlConfig('/config.yaml', Outer)
        assert config2.data == Outer(port=2, inner=Inner(port=1))

    def test_write_skip_same(self, fs):
        config = YamlConfig('/config.yaml', Config)
        assert write_config(config, MISSING_WRITE2, skip_same=False) is True
        assert write_config(config, '', skip_same=True) is False

    def test_write_skip_same_after_change(self, fs):
        config = YamlConfig('/config.yaml', Config)
        write_config(config, MISSING_WRITE)
        config.data.port = 9090
        assert write_config(config, WRITE, skip_same=True) is True

    def test_write_comments_preserved_after_rewrite(self, fs):
        config = YamlConfig('/config.yaml', CommentedConfig)
        write_config(config, MISSING_WRITE)
        config.data.port = 9090
        write_config(config, WRITE)
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# line 1
# line 2
port: 9090
# server name
name: server
"""


class TestYamlConfigNeedWrite:
    """need_write() predicts whether write() would change the file."""

    def test_missing_file_needs_write(self, fs):
        """A file that does not exist needs a write."""
        config = YamlConfig('/config.yaml', Config)
        assert config.need_write() is True
        assert not fs.exists('/config.yaml')

    def test_formatted_file_needs_no_write(self, fs):
        """A file already holding the formatted text needs no write."""
        config = YamlConfig('/config.yaml', Config)
        write_config(config, MISSING_WRITE)
        assert config.need_write() is False
        assert config.write() is False

    def test_changed_data_needs_write(self, fs):
        """A value changed after the write needs a write."""
        config = YamlConfig('/config.yaml', Config)
        write_config(config, MISSING_WRITE)
        config.data.port = 9090
        assert config.need_write() is True
        assert write_config(config, WRITE) is True
        assert config.need_write() is False

    def test_unformatted_file_needs_write(self, fs):
        """A file holding the data without the formatted comments needs a write."""
        contents = 'port: 8080\nname: server\ndebug: false'
        fs.create_file('/config.yaml', contents=contents)
        config = YamlConfig('/config.yaml', Config)
        assert config.need_write() is True
        assert open('/config.yaml', encoding='utf-8').read() == contents

    def test_comments_file_needs_no_write(self, fs):
        """The help comments of the model match and need no write."""
        config = YamlConfig('/config.yaml', CommentedConfig)
        write_config(config, MISSING_WRITE)
        assert config.need_write() is False

    def test_non_utf8_file_needs_write(self, fs):
        """A file that cannot be read as utf-8 needs a write."""
        fs.create_file('/config.yaml', contents=b'port: \xff\xfe\n')
        config = YamlConfig('/config.yaml', Config)
        assert config.need_write() is True

    def test_template(self, fs):
        """template=True checks the model defaults, not the current data."""
        fs.create_file('/config.yaml', contents='port: 9090\nname: custom\n')
        config = YamlConfig('/config.yaml', Config)
        # load the data so the current data stays in memory after the template write
        assert config.data == Config(port=9090, name='custom')
        assert config.need_write(template=True) is True
        write_config(config, WRITE, template=True)
        assert config.need_write(template=True) is False
        assert config.need_write() is True

    def test_invalid_file_is_not_fixed(self, fs):
        """need_write reports an invalid file without writing it back."""
        contents = 'port: not-a-number\n'
        fs.create_file('/config.yaml', contents=contents)
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            assert config.need_write() is True
        assert capture.concat() == ''
        assert open('/config.yaml', encoding='utf-8').read() == contents
        assert config.errors == []

    def test_template_does_not_read(self, fs):
        """template=True does not parse the file, an invalid file is no read warning."""
        fs.create_file('/config.yaml', contents='port: [unclosed\n')
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            assert config.need_write(template=True) is True
        assert capture.concat() == ''

    def test_read_only_is_refused(self, fs):
        """A config built from raw bytes has no file to check."""
        config = YamlConfig.from_source(b'port: 9090\n', Config, '/config.yaml')
        with pytest.raises(RuntimeError, match='read-only'):
            config.need_write()


class TestYamlConfigValidate:
    def test_validate_valid(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
name: custom
""")
        config = YamlConfig('/config.yaml', Config)
        assert config.validate() is True
        assert config.errors == []
        assert config.data == Config(port=9090, name="custom")

    def test_validate_invalid_falls_back_to_default(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
""")
        config = YamlConfig('/config.yaml', Config)
        # set an invalid value on data
        config.data.port = "not-a-number"
        assert validate_config(config, PORT_WARNING) is False
        assert config.errors
        assert config.data.port == 8080

    def test_validate_errors_cleared_on_valid(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: not-a-number
""")
        config = YamlConfig('/config.yaml', Config)
        _ = read_config(config, PORT_WRITE)
        assert config.errors
        config.data.port = 9090
        assert config.validate() is True
        assert config.errors == []

    def test_validate_nested(self, fs):
        fs.create_file('/config.yaml', contents="""\
inner:
  port: 9090
name: custom
""")
        config = YamlConfig('/config.yaml', OuterConfig)
        config.data.inner.port = "bad"
        assert validate_config(config, NESTED_PORT_WARNING) is False
        assert config.data.inner.port == 8080


class TestYamlConfigSet:
    def test_set_flat_value(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
name: custom
""")
        config = YamlConfig('/config.yaml', Config)
        assert config.set(('port',), 7070) is True
        assert config.data.port == 7070
        assert config.data.name == "custom"
        assert config.errors == []

    def test_set_nested_value(self, fs):
        fs.create_file('/config.yaml', contents="""\
inner:
  port: 9090
name: custom
""")
        config = YamlConfig('/config.yaml', OuterConfig)
        assert config.set(('inner', 'port'), 7070) is True
        assert config.data.inner.port == 7070
        assert config.data.name == "custom"
        assert config.errors == []

    def test_set_invalid_value_keeps_data(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
""")
        config = YamlConfig('/config.yaml', Config)
        assert set_config(config, ('port',), 'not-a-number', SET_PORT_WARNING) is False
        # Data is unchanged on validation failure
        assert config.data.port == 9090
        assert len(config.errors) == 1
        assert isinstance(config.errors[0], msgspec.ValidationError)

    def test_set_strict_type_no_coercion(self, fs):
        # convert validates with strict types, str is not coerced into int
        fs.create_file('/config.yaml', contents="""\
port: 9090
""")
        config = YamlConfig('/config.yaml', Config)
        assert set_config(config, ('port',), '7070', SET_PORT_WARNING) is False
        assert config.data.port == 9090

    def test_set_unknown_key(self, fs):
        config = YamlConfig('/config.yaml', Config)
        assert set_config(config, ('nope',), 1, MISSING_WRITE + KEY_NOPE_WARNING) is False
        assert config.data == Config()
        assert len(config.errors) == 1
        assert isinstance(config.errors[0], KeyError)

    def test_set_nested_unknown_key(self, fs):
        config = YamlConfig('/config.yaml', OuterConfig)
        assert set_config(
            config, ('inner', 'nope'), 1, MISSING_WRITE + KEY_INNER_NOPE_WARNING) is False
        assert config.data == OuterConfig()
        assert len(config.errors) == 1
        assert isinstance(config.errors[0], KeyError)

    def test_set_leaf_not_mapping(self, fs):
        # Middle path goes through a non-mapping field
        config = YamlConfig('/config.yaml', Config)
        assert set_config(
            config, ('name', 'x'), 1, MISSING_WRITE + KEY_NAME_X_WARNING) is False
        assert config.data == Config()

    def test_set_empty_key(self, fs):
        config = YamlConfig('/config.yaml', Config)
        _ = read_config(config, MISSING_WRITE)
        assert set_config(config, (), 1, EMPTY_KEY_WARNING) is False
        assert config.data == Config()
        assert len(config.errors) == 1
        assert isinstance(config.errors[0], ValueError)

    def test_set_clears_previous_errors(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: not-a-number
""")
        config = YamlConfig('/config.yaml', Config)
        _ = read_config(config, PORT_WRITE)
        assert config.errors
        assert config.set(('port',), 9090) is True
        assert config.errors == []
        assert config.data.port == 9090

    def test_set_valid_no_warning(self, fs):
        config = YamlConfig('/config.yaml', Config)
        _ = read_config(config, MISSING_WRITE)
        with logger.mock_capture_writer() as capture:
            assert config.set(('port',), 9090) is True
        assert capture.concat() == ''

    def test_set_invalid_logs_warning(self, fs):
        config = YamlConfig('/config.yaml', Config)
        _ = read_config(config, MISSING_WRITE)
        with logger.mock_capture_writer() as capture:
            assert config.set(('port',), 'bad') is False
        assert capture.concat() == SET_PORT_WARNING
        assert capture.fd.any_contains("Invalid deploy config value")
        assert capture.backend.any_contains("Invalid deploy config value")
        assert capture.count_warning() >= 1

    def test_set_then_write_round_trip(self, fs):
        config = YamlConfig('/config.yaml', OuterConfig)
        assert set_config(config, ('inner', 'port'), 9090, MISSING_WRITE) is True
        assert write_config(config, WRITE, skip_same=False) is True

        config2 = YamlConfig('/config.yaml', OuterConfig)
        assert config2.data == OuterConfig(inner=InnerConfig(port=9090))
        assert config2.errors == []


class TestYamlConfigShow:
    """show() logs settings that are different from the defaults."""

    def test_show_all_default(self, fs):
        fs.create_file('/config.yaml', contents='')
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            config.show()
        assert capture.concat() == """\
INFO | Showing deploy config of /config.yaml
INFO | (config is the same as default)
"""

    def test_show_flat_difference(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
""")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            config.show()
        assert capture.concat() == """\
INFO | Showing deploy config of /config.yaml
INFO |   port = 9090
INFO | (rest of the config is the same as default)
"""

    def test_show_str_value_quoted(self, fs):
        fs.create_file('/config.yaml', contents="""\
name: custom
""")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            config.show()
        assert capture.concat() == """\
INFO | Showing deploy config of /config.yaml
INFO |   name = 'custom'
INFO | (rest of the config is the same as default)
"""

    def test_show_nested_difference(self, fs):
        fs.create_file('/config.yaml', contents="""\
inner:
  port: 9090
""")
        config = YamlConfig('/config.yaml', OuterConfig)
        with logger.mock_capture_writer() as capture:
            config.show()
        assert capture.concat() == """\
INFO | Showing deploy config of /config.yaml
INFO |   inner.port = 9090
INFO | (rest of the config is the same as default)
"""

    def test_show_multiple_differences(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
name: custom
""")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            config.show()
        assert capture.concat() == """\
INFO | Showing deploy config of /config.yaml
INFO |   port = 9090
INFO |   name = 'custom'
INFO | (rest of the config is the same as default)
"""

    def test_show_default_value_not_logged(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
""")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            config.show()
        # name keeps its default 'server', debug keeps its default False
        assert capture.concat() == """\
INFO | Showing deploy config of /config.yaml
INFO |   port = 9090
INFO | (rest of the config is the same as default)
"""

    def test_show_logs_info_to_backend(self, fs):
        fs.create_file('/config.yaml', contents="""\
port: 9090
""")
        config = YamlConfig('/config.yaml', Config)
        with logger.mock_capture_writer() as capture:
            config.show()
        assert capture.concat() == """\
INFO | Showing deploy config of /config.yaml
INFO |   port = 9090
INFO | (rest of the config is the same as default)
"""


class TestYamlConfigSecreteValue:
    """_secrete_value() overrides the value shown by show() for secret fields."""

    def test_secrete_value_default_returns_nodesecret(self, fs):
        # Default returns NODEFAULT, so show() displays the current value
        config = YamlConfig('/config.yaml', SecretPasswordConfig)
        assert config._secrete_value(('password',)) is msgspec.NODEFAULT
        assert config._secrete_value(('name',)) is msgspec.NODEFAULT

    def test_show_hides_password_value(self, fs):
        fs.create_file('/config.yaml', contents="""\
password: hunter2
""")
        config = SecretPasswordYamlConfig('/config.yaml', SecretPasswordConfig)
        with logger.mock_capture_writer() as capture:
            config.show()
        # The override value is shown, the real password never appears in the log
        assert capture.concat() == """\
INFO | Showing deploy config of /config.yaml
INFO |   password = '********'
INFO | (rest of the config is the same as default)
"""

    def test_show_hides_password_keeps_other_differences(self, fs):
        fs.create_file('/config.yaml', contents="""\
password: hunter2
name: custom
""")
        config = SecretPasswordYamlConfig('/config.yaml', SecretPasswordConfig)
        with logger.mock_capture_writer() as capture:
            config.show()
        assert capture.concat() == """\
INFO | Showing deploy config of /config.yaml
INFO |   password = '********'
INFO |   name = 'custom'
INFO | (rest of the config is the same as default)
"""

    def test_show_hides_nested_password(self, fs):
        class SecretInner(Struct):
            password: str = "password"
            port: int = 8080

        class SecretOuter(Struct):
            inner: SecretInner = msgspec.field(default_factory=SecretInner)
            name: str = "server"

        fs.create_file('/config.yaml', contents="""\
inner:
  password: hunter2
  port: 9090
""")
        config = SecretPasswordYamlConfig('/config.yaml', SecretOuter)
        with logger.mock_capture_writer() as capture:
            config.show()
        # Path passed to _secrete_value is the full key path ('inner', 'password')
        assert capture.concat() == """\
INFO | Showing deploy config of /config.yaml
INFO |   inner.password = '********'
INFO |   inner.port = 9090
INFO | (rest of the config is the same as default)
"""

    def test_show_default_password_not_logged(self, fs):
        # Unchanged password is not a difference, show() logs nothing about it
        fs.create_file('/config.yaml', contents="""\
name: custom
""")
        config = SecretPasswordYamlConfig('/config.yaml', SecretPasswordConfig)
        with logger.mock_capture_writer() as capture:
            config.show()
        assert capture.concat() == """\
INFO | Showing deploy config of /config.yaml
INFO |   name = 'custom'
INFO | (rest of the config is the same as default)
"""


class TestYamlConfigList:
    """Lists are read and written in the "- item" block style, not in the "[item]" flow style."""

    def test_read_block_list(self, fs):
        """A list written as "- item" is read."""
        fs.create_file('/config.yaml', contents="""\
items:
  - a
  - b
""")
        config = YamlConfig('/config.yaml', ListConfig)
        assert config.data == ListConfig(items=['a', 'b'])
        assert config.errors == []

    def test_read_flow_list(self, fs):
        """A list written as "[item]" is read too."""
        fs.create_file('/config.yaml', contents='items: [a, b]\n')
        config = YamlConfig('/config.yaml', ListConfig)
        assert config.data == ListConfig(items=['a', 'b'])
        assert config.errors == []

    def test_write_block_list(self, fs):
        """A list is written as "- item", with the help comment of the key."""
        config = YamlConfig('/config.yaml', ListConfig)
        data = read_config(config, MISSING_WRITE)
        data.items = ['a', 'b']
        assert write_config(config, WRITE) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# list items
items:
- a
- b
"""

    def test_write_list_round_trip(self, fs):
        """A written list is read back into the same list."""
        config = YamlConfig('/config.yaml', ListConfig)
        data = read_config(config, MISSING_WRITE)
        data.items = ['a', 'b']
        assert write_config(config, WRITE) is True
        config2 = YamlConfig('/config.yaml', ListConfig)
        assert config2.data.items == ['a', 'b']
        assert config2.errors == []

    def test_set_list(self, fs):
        """set() accepts a list value, the written list keeps the "- item" style."""
        config = YamlConfig('/config.yaml', ListConfig)
        assert set_config(config, ('items',), ['a', 'b'], MISSING_WRITE) is True
        assert config.errors == []
        assert config.data.items == ['a', 'b']
        assert write_config(config, WRITE) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# list items
items:
- a
- b
"""

    def test_write_empty_list(self, fs):
        """An empty list is written as "[]"."""
        config = YamlConfig('/config.yaml', ListConfig)
        write_config(config, MISSING_WRITE)
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# list items
items: []
"""

    def test_write_list_of_structs(self, fs):
        """A list of structs is written one item per line, the fields of an item are aligned."""

        class Item(Struct):
            Port: int = 8080
            Name: str = 'x'

        class StructListConfig(Struct):
            structs: List[Item] = msgspec.field(default_factory=list)

        config = YamlConfig('/config.yaml', StructListConfig)
        data = read_config(config, MISSING_WRITE)
        data.structs = [Item(Port=1, Name='a'), Item(Port=2)]
        assert write_config(config, WRITE) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
structs:
- Port: 1
  Name: a
- Port: 2
  Name: x
"""

    def test_write_nested_list(self, fs):
        """A list of lists keeps the block style of the inner lists too."""

        class MatrixConfig(Struct):
            matrix: List[List[str]] = msgspec.field(default_factory=list)

        config = YamlConfig('/config.yaml', MatrixConfig)
        data = read_config(config, MISSING_WRITE)
        data.matrix = [['a', 'b'], ['c']]
        assert write_config(config, WRITE) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
matrix:
- - a
  - b
- - c
"""

    def test_write_items_needing_quotes(self, fs):
        """Items that would change meaning as plain scalars are quoted, still one per line."""
        config = YamlConfig('/config.yaml', ListConfig)
        data = read_config(config, MISSING_WRITE)
        data.items = ['a: b', '123', 'yes', '- x']
        assert write_config(config, WRITE) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# list items
items:
- 'a: b'
- '123'
- 'yes'
- '- x'
"""
        config2 = YamlConfig('/config.yaml', ListConfig)
        assert config2.data.items == ['a: b', '123', 'yes', '- x']
        assert config2.errors == []

    def test_write_unicode_item(self, fs):
        """A non-ascii item is written literally, not escaped."""
        config = YamlConfig('/config.yaml', ListConfig)
        data = read_config(config, MISSING_WRITE)
        data.items = ['碧蓝航线']
        assert write_config(config, WRITE) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# list items
items:
- 碧蓝航线
"""

    def test_read_invalid_item_dropped(self, fs):
        """An item that fails the validation is dropped, the other items and the other fields are kept."""

        class MixedListConfig(Struct):
            port: int = 8080
            items: List[str] = msgspec.field(default_factory=list)

        fs.create_file('/config.yaml', contents="""\
port: 9090
items:
- a
- 5
- b
""")
        config = YamlConfig('/config.yaml', MixedListConfig)
        data = read_config(config, ITEMS_1_WARNING + WRITE)
        assert data.port == 9090
        assert data.items == ['a', 'b']
        assert config.errors
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
port: 9090
items:
- a
- b
"""

    def test_read_invalid_items_dropped(self, fs):
        """Every invalid item is dropped, the valid items keep their order."""
        fs.create_file('/config.yaml', contents="""\
items:
- a
- 5
- b
- 6
""")
        config = YamlConfig('/config.yaml', ListConfig)
        data = read_config(config, ITEMS_1_WARNING + ITEMS_2_WARNING + WRITE)
        assert data.items == ['a', 'b']
        assert config.errors
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# list items
items:
- a
- b
"""


class TestYamlConfigDict:
    """Dicts are read and written in the "key: value" block style, one pair per line."""

    def test_read_block_dict(self, fs):
        """A dict written as "key: value" lines is read, the order of the keys is kept."""
        fs.create_file('/config.yaml', contents="""\
mapping:
  b: 2
  a: 1
""")
        config = YamlConfig('/config.yaml', DictConfig)
        assert config.data.mapping == {'b': 2, 'a': 1}
        # the keys are not sorted, the order of the file is kept
        assert list(config.data.mapping) == ['b', 'a']
        assert config.errors == []

    def test_read_flow_dict(self, fs):
        """A dict written as "{key: value}" is read too, and written back in the block style."""
        fs.create_file('/config.yaml', contents='mapping: {b: 2, a: 1}\n')
        config = YamlConfig('/config.yaml', DictConfig)
        assert config.data.mapping == {'b': 2, 'a': 1}
        assert config.errors == []
        assert write_config(config, WRITE) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# mapping
mapping:
  b: 2
  a: 1
"""

    def test_write_block_dict(self, fs):
        """A dict is written as "key: value" lines, one pair per line, with the help comment of the key."""
        config = YamlConfig('/config.yaml', DictConfig)
        data = read_config(config, MISSING_WRITE)
        data.mapping = {'b': 2, 'a': 1}
        assert write_config(config, WRITE) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# mapping
mapping:
  b: 2
  a: 1
"""

    def test_write_empty_dict(self, fs):
        """An empty dict is written as "{}"."""
        config = YamlConfig('/config.yaml', DictConfig)
        write_config(config, MISSING_WRITE)
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# mapping
mapping: {}
"""

    def test_write_quoted_keys(self, fs):
        """Keys that would change meaning as plain scalars are quoted, still one pair per line."""
        config = YamlConfig('/config.yaml', DictConfig)
        data = read_config(config, MISSING_WRITE)
        data.mapping = {'on': 1, 'key: x': 2}
        assert write_config(config, WRITE) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# mapping
mapping:
  'on': 1
  'key: x': 2
"""
        config2 = YamlConfig('/config.yaml', DictConfig)
        assert config2.errors == []
        assert config2.data.mapping == {'on': 1, 'key: x': 2}

    def test_write_dict_round_trip(self, fs):
        """A written dict is read back into the same dict, the second write is skipped."""
        config = YamlConfig('/config.yaml', DictConfig)
        data = read_config(config, MISSING_WRITE)
        data.mapping = {'b': 2, 'a': 1}
        assert write_config(config, WRITE) is True
        config2 = YamlConfig('/config.yaml', DictConfig)
        assert config2.data.mapping == {'b': 2, 'a': 1}
        assert config2.errors == []
        assert config2.write() is False

    def test_write_dict_of_lists(self, fs):
        """A dict of lists keeps the block style of the inner lists too."""

        class DictListConfig(Struct):
            mapping: Dict[str, List[str]] = msgspec.field(default_factory=dict)

        config = YamlConfig('/config.yaml', DictListConfig)
        data = read_config(config, MISSING_WRITE)
        data.mapping = {'b': ['x', 'y'], 'a': ['z']}
        assert write_config(config, WRITE) is True
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
mapping:
  b:
  - x
  - y
  a:
  - z
"""
        config2 = YamlConfig('/config.yaml', DictListConfig)
        assert config2.data.mapping == {'b': ['x', 'y'], 'a': ['z']}
        assert config2.errors == []

    def test_read_invalid_value_drops_entry(self, fs):
        """An entry whose value fails the validation is dropped, the other entries and fields are kept."""

        class MixedDictConfig(Struct):
            port: int = 8080
            mapping: Dict[str, int] = msgspec.field(default_factory=dict)

        fs.create_file('/config.yaml', contents="""\
port: 9090
mapping:
  keep: 1
  bad: abc
  keep2: 2
""")
        config = YamlConfig('/config.yaml', MixedDictConfig)
        data = read_config(config, DICT_VALUE_WARNING + WRITE)
        assert data.port == 9090
        assert data.mapping == {'keep': 1, 'keep2': 2}
        assert config.errors
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
port: 9090
mapping:
  keep: 1
  keep2: 2
"""

    def test_read_invalid_key_drops_entry(self, fs):
        """An entry whose key fails the validation is dropped too."""
        fs.create_file('/config.yaml', contents="""\
mapping:
  keep: 1
  yes: 2
""")
        config = YamlConfig('/config.yaml', DictConfig)
        data = read_config(config, DICT_KEY_WARNING + WRITE)
        assert data.mapping == {'keep': 1}
        assert config.errors
        text = open('/config.yaml', encoding="utf-8").read()
        assert text == """\
# mapping
mapping:
  keep: 1
"""


class TestYamlConfigFromSource:
    """A config built from bytes never reads or writes a file."""

    def test_read_values(self, fs):
        config = YamlConfig.from_source(b'port: 9090\nname: custom\n', Config, '/config.yaml')
        assert config.data == Config(port=9090, name='custom')
        assert config.errors == []
        assert config.file == '/config.yaml'
        assert config.read_only is True
        assert not fs.exists('/config.yaml')

    def test_source_and_formatted_text(self, fs):
        """The source is kept, and formatted_text matches what write() writes."""
        source = b'port: 9090\nname: custom\n'
        config = YamlConfig.from_source(source, CommentedConfig, '/config.yaml')
        assert config.source == source
        assert config.formatted_text() == """\
# line 1
# line 2
port: 9090
# server name
name: custom
"""
        writer = YamlConfig('/written.yaml', CommentedConfig)
        with logger.mock_capture_writer() as capture:
            writer.write_data(config.data)
        assert capture.concat() == WRITTEN
        assert open('/written.yaml', encoding='utf-8').read() == config.formatted_text()

    def test_file_config_has_no_source(self, fs):
        """A config read from a file has no source bytes to compare."""
        fs.create_file('/config.yaml', contents='port: 9090\n')
        assert YamlConfig('/config.yaml', Config).source is None

    def test_invalid_value_falls_back_to_default(self, fs):
        with logger.mock_capture_writer() as capture:
            config = YamlConfig.from_source(
                b'port: not-a-number\nname: custom\n', Config, '/config.yaml')
        assert capture.concat() == PORT_WARNING
        assert config.data == Config(port=8080, name='custom')
        assert config.errors
        assert not fs.exists('/config.yaml')

    def test_invalid_yaml_falls_back_to_default(self, fs):
        with logger.mock_capture_writer() as capture:
            config = YamlConfig.from_source(b'port: [unclosed\n', Config, '/config.yaml')
        assert capture.concat() == INVALID_YAML_WARNING
        assert config.data == Config()
        assert config.errors
        assert not fs.exists('/config.yaml')

    def test_write_is_refused(self, fs):
        config = YamlConfig.from_source(b'port: 9090\n', Config, '/config.yaml')
        with pytest.raises(RuntimeError, match='read-only'):
            config.write()
        with pytest.raises(RuntimeError, match='read-only'):
            config.write_data(Config())
        assert not fs.exists('/config.yaml')
