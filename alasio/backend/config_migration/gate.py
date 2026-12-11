"""
The config migration of the backend: the update chains of every stored config

A config database carries the data of a mod and two versions of it -- the chain
of alasio and the chain of the mod -- and the data has to be brought to the
versions the files of this process declare before anything reads or writes it.
A mod update replaces the files in one process and the new process serves them,
so the startup of that process is where the stored rows follow.

The list of configs is the scan of the config folder (``ConfigScanSource``), the
owner of each config is the mod named by the same scan row. The configs run one
at a time, in a worker thread: ``ConfigMigrator.ensure()`` takes
``BEGIN EXCLUSIVE`` on its database, so parallel runs would only wait for each
other, and sqlite blocks the thread it runs in.

The pass is maintenance and never a condition: a config it cannot bring further
is reported and left as it is (its readers fall back to the defaults), and the
next start retries. A failure of one config never stops the migration of the
others.

The backend entry is ``migrate_scanned_configs()``: the startup flow calls it,
not a step of the flow machine, because the pass needs nothing of the manager --
no worker, no check, no resume state -- and keeping it here keeps the whole
migration in one module.
"""
import trio

from alasio.backend.topic.scan import ConfigScanSource
from alasio.config.entry.loader import MOD_LOADER
from alasio.config.update.runner import ConfigMigrator
from alasio.logger import logger
from alasio.logger.utils import stringify_event


async def migrate_scanned_configs():
    """
    [trio] Migrate every config of the scanned config folder.

    The process may be the first one to run the new files of a mod, so this is
    the pass that rewrites the user's rows to them: the chain of alasio first,
    then the chain of the mod, one transaction per config.

    The scan is refreshed with ``force=True``: the configs to migrate are the
    config folder as it is now, and a config created earlier in this startup is
    in it. A failed refresh falls back to the data the source holds, the way the
    resume queue does: one unreadable folder listing must not abandon the whole
    pass.

    The pass runs in a worker thread: it is blocking sqlite work, and the
    exclusive lock of a migration must not be held while the trio thread waits.
    The thread is not abandoned on a cancel: a cancel cannot interrupt sqlite,
    it would only leave one migration half run.

    Every failure is logged here and the startup goes on: the chains correct the
    data, they are never a condition for a config to be served.
    """
    source = ConfigScanSource()
    try:
        await source.reinit(force=True)
    except Exception as e:
        logger.warning(f'[ConfigMigration] Config scan refresh failed, using the last scan: {stringify_event(e)}')
    configs = source.data
    if not configs:
        logger.info('[ConfigMigration] No config to migrate')
        return
    try:
        # blocking (one exclusive transaction per config) -> thread pool
        await trio.to_thread.run_sync(migrate_configs, configs)
    except Exception as e:
        # The pass itself must not stop the startup: whatever it could not
        # migrate is left to the next start (a reader falls back to the
        # defaults meanwhile)
        logger.warning(f'[ConfigMigration] The pass failed: {stringify_event(e)}')
        logger.exception(e)


def migrate_configs(configs):
    """
    Run the config update chains of every scanned config (blocking).

    Args:
        configs (dict[str, ConfigInfo]): The scan of the config folder, key:
            config name, value: the scan row, whose ``mod`` names the owner

    Returns:
        list[ConfigMigrationResult]: The result of every config whose migration
            ran, in scan order. A config of a mod that is no longer installed is
            not in it: there is no chain to run it against, and its data is
            still read by the models the remaining mods share.
    """
    results = []
    try:
        mods = MOD_LOADER.dict_mod
    except Exception as e:
        # The loader of the process could not even build its mod list: there is
        # no mod to run a chain against, and this pass must not be the failure
        # the startup ends on
        logger.warning(f'[ConfigMigration] The mods cannot be loaded: {stringify_event(e)}')
        return results
    for name, info in configs.items():
        mod = mods.get(info.mod, None)
        if mod is None:
            logger.warning(f'[ConfigMigration] "{name}" belongs to mod "{info.mod}", which is not '
                           f'installed: the config is left as it is')
            continue
        try:
            result = ConfigMigrator(mod, name).ensure()
        except Exception as e:
            # ensure() reports the failures it expects (a version file that does
            # not load, a database error); anything else is a bug of a version
            # file or of this build. The config keeps working (its readers fall
            # back to the defaults), so the startup goes on to the next one.
            logger.warning(f'[ConfigMigration] "{name}": {stringify_event(e)}')
            logger.exception(e)
            continue
        results.append(result)

    # A pass that found everything at its target versions writes no line: the
    # startup of a converged install stays as quiet as it was
    migrated = [result for result in results if result.status == 'migrated']
    skipped = [result for result in results if result.status == 'skipped']
    if migrated or skipped:
        logger.info(f'[ConfigMigration] Checked {len(results)} configs: '
                    f'{len(migrated)} migrated, {len(skipped)} skipped')
    return results
