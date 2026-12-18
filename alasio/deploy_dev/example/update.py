"""
Update one deploy config file to the formatted output of the current model.

A deploy config is kept in the repository as the formatted output of its model
(`PackRepoModel` or `GitOverCdnModel`): every field with its value, and the
help comments of every field. When a newer alasio adds a field or changes a
help text, the file written by an earlier version no longer matches the model,
and the CI entry refuses it (see `main_ci`). This module rewrites one config
file to the current format when its content differs:

    python -m alasio.deploy_dev.example.update .github/packconfig.yml

A mod that generates its config files can call `update_config()` from its
config generator (`module/config/gen.py`), so every generation checks the
deploy config and updates it at once when the model changed:

    from alasio.deploy_dev.example.update import update_config
    update_config('.github/packconfig.yml')

The file is written only when its content differs from the formatted output of
the current model; a difference of line endings is a difference of content too,
so a CRLF file is rewritten to the LF text the model writes. A file that cannot
be read, declares an unknown Type, or holds a value the model refuses raises
`ConfigError` and is left unchanged.
"""

import argparse
import sys

from alasio.deploy_dev.git_over_cdn.model import GitOverCdnConfig
from alasio.deploy_dev.pack_server.model import ConfigError, PackRepoConfig, read_config_type_source, require_valid
from alasio.ext.path.atomic import atomic_read_bytes, atomic_write
from alasio.logger import logger


def load_config(source, name):
    """
    Read a deploy config from raw bytes with the reader of its Type.

    Args:
        source (bytes): Raw yaml content of the config file
        name (str): Path of the config file, used in messages

    Returns:
        PackRepoConfig | GitOverCdnConfig: Config read from source

    Raises:
        ConfigError: If the content is not readable yaml, declares an unknown
            Type, or a required field or Env.Proxy is not usable
    """
    type_value = read_config_type_source(source, name)
    if type_value == GitOverCdnConfig.TYPE:
        return GitOverCdnConfig.from_source(source, name)
    return PackRepoConfig.from_source(source, name)


def update_config(file):
    """
    Rewrite one deploy config file to the formatted output of the current model.

    The file is read once and parsed with the reader of its Type. The model
    refuses an invalid value before anything is written, so a broken value of
    the operator is never replaced by its default. A valid file whose content
    differs from the formatted output of the current model is written back
    atomically in the current format. A difference of line endings is a
    difference of content too, so a CRLF file is rewritten to the LF text the
    model writes.

    Args:
        file (str): Path of the deploy config file

    Returns:
        bool: True when the file was written, False when it already held the
            formatted output of the current model

    Raises:
        ConfigError: If the file cannot be read, is not a config of a known
            Type, or holds a value the model refuses
        OSError: If the file cannot be written
    """
    name = str(file)
    try:
        source = atomic_read_bytes(file)
    except OSError as e:
        raise ConfigError(f'Cannot read deploy config "{name}": {e}') from None
    config = load_config(source, name)
    require_valid(config)
    text = config.formatted_text()
    if source == text.encode('utf-8'):
        return False
    atomic_write(file, text)
    logger.info(f'Write config {name}')
    return True


def build_parser():
    """
    Build the argument parser of the update command.

    Returns:
        argparse.ArgumentParser: Parser of the command line
    """
    parser = argparse.ArgumentParser(
        prog='python -m alasio.deploy_dev.example.update',
        description='Update one deploy config file to the formatted output of the '
                    'current model',
    )
    parser.add_argument(
        'file',
        help='path of the deploy config file, e.g. .github/packconfig.yml',
    )
    return parser


def main(argv=None):
    """
    Command line entry.

    Args:
        argv (list[str]): Arguments of the call, sys.argv[1:] by default

    Returns:
        int: 0 when the file is up to date or was updated, 2 when the file
            cannot be read or is refused by its model
    """
    args = build_parser().parse_args(argv)
    try:
        update_config(args.file)
    except (ConfigError, OSError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
