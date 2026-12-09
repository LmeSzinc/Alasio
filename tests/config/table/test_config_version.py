import msgspec
import pytest

from alasio.config.table.key import ConfigVersion, KeyValue
from alasio.logger import logger


def raw_record(table, value):
    """
    Store a value under the record key, the way a broken, a hand edited or an
    old runtime left it.
    """
    table.set_value(table.CONFIG_VERSION_KEY, value)


class TestDefaults:
    def test_every_field_has_a_default(self):
        """A record read with load_msgpack_with_default() can default every field"""
        assert ConfigVersion() == ConfigVersion(mod='', version=0, alasio_version=0)


class TestNoRecord:
    def test_a_config_without_a_record(self, table):
        """A config written before the versions were recorded has no record"""
        assert table.config_version_get() is None

    def test_a_config_with_other_keys_only(self, table):
        """The record is its own key, the other keys of the table are not one"""
        table.mod_set('example_mod')
        assert table.config_version_get() is None


class TestRoundTrip:
    def test_write_then_read(self, table):
        value = ConfigVersion(mod='example_mod', version=3, alasio_version=2)
        table.config_version_set(value)
        assert table.config_version_get() == value

    def test_the_mod_record_is_untouched(self, table):
        table.mod_set('example_mod')
        table.config_version_set(ConfigVersion(mod='example_mod', version=1))
        assert table.mod_get() == 'example_mod'

    def test_the_record_is_replaced_not_duplicated(self, table):
        table.config_version_set(ConfigVersion(mod='example_mod', version=1))
        table.config_version_set(ConfigVersion(mod='example_mod', version=2, alasio_version=1))
        assert table.config_version_get() == ConfigVersion(
            mod='example_mod', version=2, alasio_version=1)
        rows = table.select(key=table.CONFIG_VERSION_KEY)
        assert len(rows) == 1

    def test_a_version_ahead_of_the_chain_is_returned_not_clamped(self, table):
        """A record newer than the code is a fact: the caller refuses it"""
        table.config_version_set(ConfigVersion(mod='example_mod', version=5, alasio_version=4))
        assert table.config_version_get() == ConfigVersion(
            mod='example_mod', version=5, alasio_version=4)


class TestOldRecord:
    def test_a_record_without_alasio_version(self, table):
        """A record written before the library had a chain reads as version 0"""
        raw_record(table, msgspec.msgpack.encode({'mod': 'example_mod', 'version': 2}))
        assert table.config_version_get() == ConfigVersion(
            mod='example_mod', version=2, alasio_version=0)


class TestInconsistentRecord:
    """
    A field the model refuses keeps its default, the record itself is kept: the
    repair is reported, it does not fail the read.
    """

    def test_a_negative_version(self, table):
        raw_record(table, msgspec.msgpack.encode({'mod': 'example_mod', 'version': -1}))
        with logger.mock_capture_writer() as capture:
            value = table.config_version_get()
        assert value == ConfigVersion(mod='example_mod', version=0, alasio_version=0)
        assert capture.fd.any_contains(
            'Config version record is inconsistent: Expected `int` >= 0 - at `$.version`')

    def test_a_negative_alasio_version(self, table):
        raw_record(table, msgspec.msgpack.encode(
            {'mod': 'example_mod', 'version': 2, 'alasio_version': -1}))
        with logger.mock_capture_writer() as capture:
            value = table.config_version_get()
        assert value == ConfigVersion(mod='example_mod', version=2, alasio_version=0)
        assert capture.fd.any_contains('at `$.alasio_version`')

    def test_a_missing_mod(self, table):
        raw_record(table, msgspec.msgpack.encode({'version': 2}))
        with logger.mock_capture_writer() as capture:
            value = table.config_version_get()
        assert value == ConfigVersion(mod='', version=2, alasio_version=0)
        assert capture.concat() == ''

    def test_an_empty_mod_is_accepted(self, table):
        """An empty mod is the default of its field, it is not an error"""
        raw_record(table, msgspec.msgpack.encode({'mod': '', 'version': 2}))
        with logger.mock_capture_writer() as capture:
            value = table.config_version_get()
        assert value == ConfigVersion(mod='', version=2, alasio_version=0)
        assert capture.concat() == ''

    @pytest.mark.parametrize('value', [b'not_msgpack_data', 'text'])
    def test_an_unreadable_payload(self, table, value):
        raw_record(table, value)
        with logger.mock_capture_writer() as capture:
            result = table.config_version_get()
        # every field falls back to its default, the read still answers
        assert result == ConfigVersion()
        assert capture.fd.any_contains('Config version record is inconsistent')

    def test_an_empty_record(self, table):
        """An empty msgpack map is a valid record, every field keeps its default"""
        raw_record(table, b'\x80')
        with logger.mock_capture_writer() as capture:
            result = table.config_version_get()
        assert result == ConfigVersion()
        assert capture.concat() == ''


class TestWriterRepair:
    """
    The writer converts through the model, the way the reader repairs: a field
    the model refuses falls back to its default and is reported.
    """

    @pytest.mark.parametrize('value, expected, message', [
        (
            ConfigVersion(mod='example_mod', version=-1),
            ConfigVersion(mod='example_mod', version=0, alasio_version=0),
            'Expected `int` >= 0 - at `$.version`',
        ),
        (
            ConfigVersion(mod='example_mod', version=1, alasio_version=-1),
            ConfigVersion(mod='example_mod', version=1, alasio_version=0),
            'Expected `int` >= 0 - at `$.alasio_version`',
        ),
    ])
    def test_a_value_the_model_refuses_is_repaired(self, table, value, expected, message):
        with logger.mock_capture_writer() as capture:
            table.config_version_set(value)
        assert table.config_version_get() == expected
        assert capture.concat() == f"""\
WARNING | Config version record is inconsistent: {message}
"""

    def test_a_valid_instance_is_stored_as_it_was_built(self, table):
        value = ConfigVersion(mod='example_mod', version=1, alasio_version=2)
        with logger.mock_capture_writer() as capture:
            table.config_version_set(value)
        row = table.select_one(key=table.CONFIG_VERSION_KEY)
        assert row.value == msgspec.msgpack.encode(value)
        assert capture.concat() == ''

    def test_an_empty_mod_can_be_recorded(self, table):
        """The default of the field is a value the model accepts"""
        table.config_version_set(ConfigVersion(mod='', version=1))
        assert table.config_version_get() == ConfigVersion(mod='', version=1)


class TestTransaction:
    def test_read_and_write_inside_the_caller_transaction(self, table):
        """The cursor of the caller is reused, the write joins its transaction"""
        with logger.mock_capture_writer() as capture:
            with table.immediate_transaction() as c:
                assert table.config_version_get(_cursor_=c) is None
                table.config_version_set(
                    ConfigVersion(mod='example_mod', version=1), _cursor_=c)
                assert table.config_version_get(_cursor_=c) == ConfigVersion(
                    mod='example_mod', version=1)
        assert table.config_version_get() == ConfigVersion(mod='example_mod', version=1)
        # the read of an absent record is a plain SELECT, it logs nothing
        assert capture.concat() == ''

    def test_a_rolled_back_transaction_leaves_no_record(self, table):
        with pytest.raises(RuntimeError):
            with table.immediate_transaction() as c:
                table.config_version_set(
                    ConfigVersion(mod='example_mod', version=1), _cursor_=c)
                raise RuntimeError('rollback')
        assert table.config_version_get() is None


class TestKeyMethodsInTransaction:
    """
    Every get and set of the key table joins the transaction of the caller.
    """

    def test_a_value_written_in_a_rolled_back_transaction_is_gone(self, table):
        with pytest.raises(RuntimeError):
            with table.immediate_transaction() as c:
                table.set_value('Key', b'value', _cursor_=c)
                assert table.get_value('Key', _cursor_=c) == b'value'
                raise RuntimeError('rollback')
        assert table.get_value('Key') is None

    def test_a_model_value_round_trips_in_the_transaction(self, table):
        with table.immediate_transaction() as c:
            table.set('Key', ConfigVersion(mod='example_mod', version=2), _cursor_=c)
            assert table.get('Key', ConfigVersion, _cursor_=c) == ConfigVersion(
                mod='example_mod', version=2)
        assert table.get('Key', ConfigVersion) == ConfigVersion(mod='example_mod', version=2)

    def test_the_mod_record_joins_the_transaction(self, table):
        with pytest.raises(RuntimeError):
            with table.immediate_transaction() as c:
                table.mod_set('example_mod', _cursor_=c)
                assert table.mod_get(_cursor_=c) == 'example_mod'
                raise RuntimeError('rollback')
        assert table.mod_get() == ''

    def test_an_absent_key_answers_the_default_of_the_caller(self, table):
        with table.immediate_transaction() as c:
            assert table.get_value('Key', b'default', _cursor_=c) == b'default'
            assert table.get('Key', ConfigVersion, _cursor_=c) == ConfigVersion()
            assert table.mod_get(_cursor_=c) == ''


class TestBrokenModRecord:
    """The mod record answers the name it can read, and "unknown" otherwise."""

    def test_a_value_that_is_not_utf8(self, table):
        table.set_value('Mod', b'\xff\xfe')
        assert table.mod_get() == ''

    def test_an_empty_value(self, table):
        table.set_value('Mod', b'')
        assert table.mod_get() == ''

    def test_a_value_stored_as_text(self, table):
        """sqlite hands a text value back as str, it is the name of a mod too"""
        table.set_value('Mod', 'example_mod')
        assert table.mod_get() == 'example_mod'


class TestKeyValueShape:
    def test_the_record_is_a_key_value_row(self, table):
        """The record lives in the key table like the other keys of a config"""
        table.config_version_set(ConfigVersion(mod='example_mod', version=1))
        row = table.select_one(key=table.CONFIG_VERSION_KEY)
        assert isinstance(row, KeyValue)
        assert row.key == 'ConfigVersion'
