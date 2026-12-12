import time
from typing import Literal, Tuple

import msgspec


class ConfigMigrationResult(msgspec.Struct, omit_defaults=True):
    """
    The outcome of one ``ConfigMigrator.ensure()`` call.

    The executor never refuses a config: a version file that cannot run is
    reported and skipped, the versions after it still run, and both chains are
    stamped at their target, so a failed version is never run again. A caller
    reads the status and the versions that ran instead of handling an exception.

    Attributes:
        config (str): Name of the config database
        mod (str): Name of the mod that owns the config
        from_version (int): Version the config was at before the call
        to_version (int): Version the config is at after the call, the target of
            the chain of the mod
        status (str): ``up_to_date`` (nothing to run), ``migrated`` (the record
            advanced) or ``skipped`` (the config was left as it is)
        versions (Tuple[int, ...]): Versions of the mod chain that ran, in order;
            a version whose function failed is not in it, even though the record
            was stamped past it
        rows_written (int): Config rows created or rewritten
        rows_unchanged (int): Rows whose stored form did not change
        reason (str): Why the config was skipped, empty otherwise
        seconds (float): Wall clock time the call took
    """
    config: str
    mod: str
    from_version: int
    to_version: int
    status: Literal['up_to_date', 'migrated', 'skipped']
    versions: Tuple[int, ...] = ()
    rows_written: int = 0
    rows_unchanged: int = 0
    reason: str = ''
    seconds: float = 0.0

    @classmethod
    def create(cls, config, mod, status, started, from_version, to_version=None, versions=(),
               rows_written=0, rows_unchanged=0, reason=''):
        """
        Build the result of one migration run.

        Args:
            config (str): Name of the config database
            mod (str): Name of the mod that owns the config
            status (str): ``up_to_date``, ``migrated`` or ``skipped``
            started (float): ``time.perf_counter()`` taken when the run started
            from_version (int): Version the config was at before the run
            to_version (int): Version the config is at after the run. Defaults to
                None, the version of from_version
            versions (tuple[int]): Versions that ran, in order
            rows_written (int): Config rows created or rewritten
            rows_unchanged (int): Rows whose stored form did not change
            reason (str): Why the config was skipped

        Returns:
            ConfigMigrationResult:
        """
        if to_version is None:
            to_version = from_version
        return cls(
            config=config,
            mod=mod,
            from_version=from_version,
            to_version=to_version,
            status=status,
            versions=tuple(versions),
            rows_written=rows_written,
            rows_unchanged=rows_unchanged,
            reason=reason,
            seconds=time.perf_counter() - started,
        )
