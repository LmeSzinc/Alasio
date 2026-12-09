from typing import List

import trio

from alasio.backend.reactive.base_rpc import rpc
from alasio.backend.reactive.event import RpcValueError
from alasio.backend.reactive.source import DiskCache, GlobalSource
from alasio.backend.ws.ws_topic import BaseTopic
from alasio.config.entry.loader import MOD_LOADER
from alasio.config.table.scan import ConfigInfo, DndRequest, ScanTable
from alasio.logger import logger


class ConfigScanSource(GlobalSource, DiskCache):
    """
    Config scan disk-cache source, resident (GC=False).

    Its data is read lock-free by other modules and sources (a rebuilt
    instance would read empty), so it never enters the data-expiry gc:
    the GC switch is the only difference from a regular DiskCache -- the
    TTL stays as the fetch freshness window (how long reinit may skip a
    re-read of the disk).
    """
    TOPIC_NAME = 'ConfigScan'
    # GC=False keeps the instance resident: readers assume a stable
    # populated instance, never recycle it. TTL (model default 8s) stays
    # as the fetch freshness window.
    GC = False
    data: "dict[str, ConfigInfo]"

    def on_init(self):
        table = ScanTable()
        return table.scan()

    def _create_default_config(self):
        """
        Returns:
            bool: If created any file
        """
        # keep using dict to keep mod sorting
        all_mod = MOD_LOADER.dict_mod.copy()
        # access self.data with thread safe
        data = self.data.copy()
        for config in data.values():
            all_mod.pop(config.mod, None)
        if not all_mod:
            return False

        logger.info(f'Create default config: {list(all_mod)}')
        created = False
        # create self mod first
        self_mod = MOD_LOADER.self_mod
        if self_mod:
            mod = all_mod.pop(self_mod.name, None)
            if mod:
                if self._create_mod_config(mod):
                    created = True
        # create sub mods
        for mod in all_mod.values():
            if mod:
                if self._create_mod_config(mod):
                    created = True
        return created

    @staticmethod
    def _create_mod_config(mod):
        """
        Create mod config with retries

        Args:
            mod (ModBase): The mod whose default config is created

        Returns:
            bool: If success
        """
        table = ScanTable()
        for n in range(1, 11):
            config_name = f'{mod.name}{n}' if n > 1 else mod.name
            try:
                table.config_add(config_name, mod)
                return True
            except RpcValueError as e:
                # maybe {mod.name}.db already exists, but it's not an alasio db
                logger.warning(f'Failed to create default config: {e}')
                continue
        logger.error(f'Failed to create default config for mod="{mod.name}"')
        return False

    @classmethod
    async def create_default_config(cls):
        """
        Create default config for each mod, named with mod name.
        So user can easily find an entry when having a new mod.
        """
        self = cls()
        # ensure having data in self.data, no need to be the latest
        await self.reinit()
        created = await trio.to_thread.run_sync(self._create_default_config)
        if created:
            # rescan configs if created any
            await self.reinit(force=True)


class ConfigScan(BaseTopic):
    TOPIC_NAME = 'ConfigScan'

    async def get_source(self):
        """
        Data preparation: refresh the scan cache (no-op when fresh), the
        snapshot is returned by source.subscribe().
        """
        source = ConfigScanSource()
        await source.reinit()
        return source

    @rpc
    async def config_add(self, name: str, mod: str):
        """
        Create a new config file.

        Args:
            name (str): Config name
            mod (str): Module name

        Raises:
            RpcValueError: When the name is no mod of this install
        """
        try:
            mod_instance = MOD_LOADER.dict_mod[mod]
        except KeyError:
            raise RpcValueError(f'No such mod: "{mod}"') from None
        # Run the synchronous ScanTable.config_add in a thread
        scan_table = ScanTable()
        await trio.to_thread.run_sync(scan_table.config_add, name, mod_instance)

        # Force rescan to update the data and notify observers
        await ConfigScanSource().reinit(force=True)

    @rpc
    async def config_copy(self, old_name: str, new_name: str):
        """
        Copy an existing config as a new config.

        Args:
            old_name (str): Source config name
            new_name (str): Target config name
        """
        # Run the synchronous ScanTable.config_copy in a thread
        scan_table = ScanTable()
        await trio.to_thread.run_sync(scan_table.config_copy, old_name, new_name)

        # Force rescan to update the data and notify observers
        await ConfigScanSource().reinit(force=True)

    @rpc
    async def config_rename(self, old_name: str, new_name: str):
        """
        Rename an existing config.

        Args:
            old_name (str): Source config name
            new_name (str): Target config name
        """
        # Run the synchronous ScanTable.config_copy in a thread
        scan_table = ScanTable()
        await trio.to_thread.run_sync(scan_table.config_rename, old_name, new_name)

        # Force rescan to update the data and notify observers
        await ConfigScanSource().reinit(force=True)

    @rpc
    async def config_del(self, name: str):
        """
        Delete a config file.

        Args:
            name (str): Config name to delete
        """
        # Run the synchronous ScanTable.config_del in a thread
        scan_table = ScanTable()
        await trio.to_thread.run_sync(scan_table.config_del, name)

        # Force rescan to update the data and notify observers
        await ConfigScanSource().reinit(force=True)

    @rpc
    async def config_dnd(self, configs: List[DndRequest]):
        """
        Drag and drop configs.
        Requests will be treated as instructions that where would the user like to insert this config onto.
        ScanTable will re-sort all configs based on user's request.

        Args:
            configs (List[DndRequest]): List of drag and drop requests
        """
        # Run the synchronous ScanTable.config_dnd in a thread
        scan_table = ScanTable()
        await trio.to_thread.run_sync(scan_table.config_dnd, configs)

        # Force rescan to update the data and notify observers
        await ConfigScanSource().reinit(force=True)
