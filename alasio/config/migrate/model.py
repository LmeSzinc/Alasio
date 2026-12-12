import time
from typing import Literal, Tuple

import msgspec


class MigrateVersion(msgspec.Struct, frozen=True, omit_defaults=True):
    """
    Where one migration chain of a config started, where it ended, what ran.

    A config carries two chains, the chain of alasio and the chain of the mod,
    and each answers one of these. The versions of a chain are a sequence: the
    record is stamped at the target even when a version failed, so `to_version`
    names the code of the release, not the last script that ran; the versions
    that really ran are `runs`.

    Attributes:
        from_version (int): Version the chain was at before the call
        to_version (int): Version the chain is at after the call: the target of
            the chain, or the version it was left at when the chain did not run
        runs (Tuple[int, ...]): Versions of the chain that ran, in order; a
            version whose function failed is not in it, even though the record
            was stamped past it
    """
    from_version: int
    to_version: int
    runs: Tuple[int, ...] = ()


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
        version (MigrateVersion): The chain of the mod: where it was, where it
            ended and the versions that ran
        alasio_version (MigrateVersion): The chain of alasio, which runs before
            the chain of the mod in the same pass
        status (str): ``up_to_date`` (nothing to run), ``migrated`` (the record
            advanced) or ``skipped`` (the config was left as it is)
        rows_written (int): Config rows created or rewritten
        rows_unchanged (int): Rows whose stored form did not change
        reason (str): Why the config was skipped, empty otherwise
        seconds (float): Wall clock time the call took
    """
    config: str
    mod: str
    version: MigrateVersion
    alasio_version: MigrateVersion
    status: Literal['up_to_date', 'migrated', 'skipped']
    rows_written: int = 0
    rows_unchanged: int = 0
    reason: str = ''
    seconds: float = 0.0

    @classmethod
    def create(cls, config, mod, status, started, from_version, to_version=None, versions=(),
               alasio_from_version=0, alasio_to_version=None, alasio_versions=(),
               rows_written=0, rows_unchanged=0, reason=''):
        """
        Build the result of one migration run.

        Args:
            config (str): Name of the config database
            mod (str): Name of the mod that owns the config
            status (str): ``up_to_date``, ``migrated`` or ``skipped``
            started (float): ``time.perf_counter()`` taken when the run started
            from_version (int): Version of the mod chain before the run
            to_version (int): Version of the mod chain after the run. Defaults to
                None, the version of from_version
            versions (tuple[int]): Versions of the mod chain that ran, in order
            alasio_from_version (int): Version of the alasio chain before the
                run. Defaults to 0, a config that never ran the alasio chain
            alasio_to_version (int): Version of the alasio chain after the run.
                Defaults to None, the version of alasio_from_version
            alasio_versions (tuple[int]): Versions of the alasio chain that ran,
                in order
            rows_written (int): Config rows created or rewritten
            rows_unchanged (int): Rows whose stored form did not change
            reason (str): Why the config was skipped

        Returns:
            ConfigMigrationResult:
        """
        if to_version is None:
            to_version = from_version
        if alasio_to_version is None:
            alasio_to_version = alasio_from_version
        return cls(
            config=config,
            mod=mod,
            version=MigrateVersion(
                from_version=from_version,
                to_version=to_version,
                runs=tuple(versions),
            ),
            alasio_version=MigrateVersion(
                from_version=alasio_from_version,
                to_version=alasio_to_version,
                runs=tuple(alasio_versions),
            ),
            status=status,
            rows_written=rows_written,
            rows_unchanged=rows_unchanged,
            reason=reason,
            seconds=time.perf_counter() - started,
        )
