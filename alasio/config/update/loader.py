from alasio.ext.file.loadpy import loadpy
from alasio.ext.path.calc import joinnormpath
from alasio.logger import logger


def iter_updates(path_config, index, applied):
    """
    Load the update file of every version after the applied one.

    The chain is `update.index.json`, nothing is discovered from the disk: a
    version the index does not list does not run, and the folder around the
    listed files is never scanned.

    A version whose file cannot be loaded is reported and skipped, so the next
    version still repairs the config instead of the chain stopping.

    Args:
        path_config (str): Config folder of the mod, the root of
            `UpdateFileRef.file`
        index (dict[str, UpdateFileRef]): Decoded update.index.json, the keys
            are the versions as decimal strings
        applied (int): Version the config is already at, 0 when it has no record

    Yields:
        tuple[int, UpdateFileRef, module]: Version, its index entry and the
            loaded file
    """
    for key in sorted(index, key=int):
        version = int(key)
        if version <= applied:
            continue
        ref = index[key]
        file = joinnormpath(path_config, ref.file)
        try:
            module = loadpy(file)
        except ImportError as e:
            logger.warning(f'Config update v{version} is skipped, cannot load "{ref.file}": {e}')
            continue
        yield version, ref, module


def iter_update_funcs(module, ref):
    """
    Resolve the update functions of a loaded file, in index order.

    Args:
        module: Loaded update file
        ref (UpdateFileRef): Entry of the file in update.index.json

    Yields:
        tuple[UpdateFuncRef, callable]: Function entry and the function

    Raises:
        ImportError: The file does not define a function the index lists
    """
    for func_ref in ref.func:
        try:
            func = getattr(module, func_ref.name)
        except AttributeError:
            raise ImportError(
                f'Update file "{ref.file}" does not define "{func_ref.name}"') from None
        yield func_ref, func
