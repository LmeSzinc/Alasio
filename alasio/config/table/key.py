import sqlite3
from typing import Type, TypeVar

import msgspec
import typing_extensions as e
from msgspecerror import convert_with_default, load_msgpack_with_default

from alasio.config.table.base import AlasioConfigDB
from alasio.ext.cache import cached_property
from alasio.logger import logger

T_model = TypeVar('T_model', bound=msgspec.Struct)


class KeyValue(msgspec.Struct):
    key: str
    value: bytes
    # PRIMARY_KEY, AUTO_INCREMENT
    id: int = 0


class ConfigVersion(msgspec.Struct):
    """
    The config versions a config file records.

    One record per config file: the two versions are written together, so there
    is no state where one of them is recorded and the other is not.

    Every field has a default, so a record read with
    `load_msgpack_with_default()` repairs a field the model refuses instead of
    losing the whole record. A constraint has to accept the default of its
    field, otherwise the default value itself is invalid.

    Attributes:
        mod (str): Name of the mod owning the config, empty when the record
            carries no mod
        version (int): Mod config version the user data is at
        alasio_version (int): Library config version the user data is at, 0 for
            a record written before the library had a chain of its own
    """
    mod: str = ''
    version: e.Annotated[int, msgspec.Meta(ge=0)] = 0
    alasio_version: e.Annotated[int, msgspec.Meta(ge=0)] = 0


class JwtSecret(msgspec.Struct):
    secret: bytes = b''
    macsha1: bytes = b''

    @staticmethod
    def host_macsha1():
        """
        Get the sha1(MAC_address) for current host.

        Returns:
            bytes: 20bit sha1, or empty bytes if failed to get  MAC on current host
        """
        import uuid
        from hashlib import sha1
        mac = uuid.getnode()
        if mac & (1 << 40):
            # uuid is just random bit, see uuid._random_getnode()
            return b''

        mac = mac.to_bytes(6, 'big')
        return sha1(mac).digest()


class AlasioKeyTable(AlasioConfigDB):
    TABLE_NAME = 'alasio'
    CREATE_TABLE = """
        CREATE TABLE "{TABLE_NAME}" (
        "id" INTEGER NOT NULL,
        "key" TEXT NOT NULL,
        "value" BLOB NOT NULL,
        PRIMARY KEY ("id"),
        UNIQUE ("key")
    );
    """
    MODEL = KeyValue
    # The record of the config versions, one per config file
    CONFIG_VERSION_KEY = 'ConfigVersion'

    def get(self, key, model_cls: Type[T_model], _cursor_=None) -> "T_model | None":
        """
        Get value from key

        Args:
            key (str): Key to read
            model_cls (Type[T_model]): Model the value is decoded into
            _cursor_ (SqlitePoolCursor | None): to reuse cursor, so the read
                joins the transaction of a caller
        """
        row = self.select_one(key=key, _cursor_=_cursor_)
        if row is None:
            return model_cls()
        else:
            # found key
            value = row.value
            value = msgspec.msgpack.decode(value, type=model_cls)
            return value

    def get_value(self, key, default=None, _cursor_=None) -> "bytes | None":
        """
        Get value from key

        Args:
            key (str): Key to read
            default (Any): Value returned without the key. Defaults to None
            _cursor_ (SqlitePoolCursor | None): to reuse cursor, so the read
                joins the transaction of a caller
        """
        row = self.select_one(key=key, _cursor_=_cursor_)
        if row is None:
            return default
        else:
            # found key
            value = row.value
            return value

    def set(self, key, model: T_model, _cursor_=None):
        """
        Set key value

        Args:
            key (str): Key to write
            model (T_model): Value to store
            _cursor_ (SqlitePoolCursor | None): to reuse cursor, so the write
                joins the transaction of a caller
        """
        value = msgspec.msgpack.encode(model)
        row = KeyValue(key=key, value=value)
        self.upsert_row(row, conflicts='key', _cursor_=_cursor_)

    def set_value(self, key, value: "bytes", _cursor_=None):
        """
        Set key value

        Args:
            key (str): Key to write
            value (bytes): Value to store
            _cursor_ (SqlitePoolCursor | None): to reuse cursor, so the write
                joins the transaction of a caller
        """
        row = KeyValue(key=key, value=value)
        self.upsert_row(row, conflicts='key', _cursor_=_cursor_)

    @cached_property
    def jwt_secret(self):
        """
        Get global JWT secret, secret is different in different Alasio deploy.

        We use MAC address to track if config files are simply copied to another computer.
        Yes, MAC can be easily modified, but we don't need that level of security.

        Returns:
            bytes:
        """
        key = 'JwtSecret'
        length = 32
        value = self.get(key, JwtSecret)

        # check invalid secret
        if not value.secret:
            logger.info('New JWT secret (new secret)')
            import secrets
            value.secret = secrets.token_bytes(length)
            value.macsha1 = JwtSecret.host_macsha1()
            self.set(key, value)
            return value.secret
        if len(value.secret) != length:
            logger.info('New JWT secret (length not match)')
            import secrets
            value.secret = secrets.token_bytes(length)
            value.macsha1 = JwtSecret.host_macsha1()
            self.set(key, value)
            return value.secret

        # check if host changed
        macsha1 = JwtSecret.host_macsha1()
        if value.macsha1 != macsha1:
            logger.info('New JWT secret (MAC changed)')
            import secrets
            value.secret = secrets.token_bytes(length)
            value.macsha1 = macsha1
            self.set(key, value)
            return value.secret

        # keep using current
        return value.secret

    def mod_get(self, _cursor_=None):
        """
        Args:
            _cursor_ (SqlitePoolCursor | None): to reuse cursor, so the read
                joins the transaction of a caller

        Returns:
            str: Mod name or "" if unknown
        """
        try:
            value = self.get_value('Mod', '', _cursor_=_cursor_)
        except (sqlite3.DatabaseError, msgspec.ValidationError):
            # Broken file, or not a sqlite database
            return ''
        if not value:
            return ''
        if isinstance(value, str):
            # sqlite is dynamically typed, a value stored as text comes back as
            # str instead of bytes
            return value
        try:
            return value.decode()
        except UnicodeDecodeError:
            return ''

    def mod_set(self, value, _cursor_=None):
        """
        Args:
            value (str): Mod name to record
            _cursor_ (SqlitePoolCursor | None): to reuse cursor, so the write
                joins the transaction of a caller
        """
        value = value.encode()
        self.set_value('Mod', value, _cursor_=_cursor_)
        cached_property.pop(self, 'mod')

    def config_version_get(self, _cursor_=None):
        """
        Read the config version record.

        The record is never cached: a config is upgraded once per process, and
        the answer decides whether it is upgraded at all.

        Args:
            _cursor_ (SqlitePoolCursor | None): to reuse cursor, so the read
                joins the transaction of a caller

        Returns:
            ConfigVersion | None: None when the config has no record, a config
                written before the versions were recorded
        """
        row = self.select_one(key=self.CONFIG_VERSION_KEY, _cursor_=_cursor_)
        if row is None:
            return None
        value, errors = load_msgpack_with_default(row.value, ConfigVersion)
        # a field the model refuses keeps its default, the record is reported
        for error in errors:
            logger.warning(f'Config version record is inconsistent: {error.msg}')
        return value

    def config_version_set(self, value: ConfigVersion, _cursor_=None):
        """
        Write the config version record, replacing the one of the config.

        The record is a fact, it is not clamped: a version ahead of the chain of
        a mod means the mod was rolled back, which the migration refuses.

        The value is converted through the model, the way a read repairs it: a
        field the model refuses falls back to its default and is reported, so a
        caller never has to build a perfect instance to record a version.

        The instance is turned into a plain dict first: msgspec hands a value of
        the model type back without validating it, and a dict is what makes the
        conversion check every field.

        Args:
            value (ConfigVersion): The versions to record
            _cursor_ (SqlitePoolCursor | None): to reuse cursor, so the write
                joins the transaction of a caller
        """
        value, errors = convert_with_default(msgspec.structs.asdict(value), ConfigVersion)
        for error in errors:
            logger.warning(f'Config version record is inconsistent: {error.msg}')
        row = KeyValue(key=self.CONFIG_VERSION_KEY, value=msgspec.msgpack.encode(value))
        self.upsert_row(row, conflicts='key', _cursor_=_cursor_)
