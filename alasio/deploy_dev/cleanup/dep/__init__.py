"""
The cleanup rules of the dependencies, imported when a rule is looked up.

The rule modules of this package register their functions with the decorator
of alasio.deploy_dev.cleanup.registry when they are imported. Importing
alasio.deploy_dev.cleanup does not import them, so the registry stays empty
until the first lookup imports them through load_rules().
"""

from alasio.backport.once import run_once


@run_once
def load_rules():
    """
    Import the rule modules of the package once, filling the registry.

    The modules imported here are the rule files: importing one runs its
    @cleanup_rule decorators.
    """
    from alasio.deploy_dev.cleanup.dep import (  # noqa: F401
        cleanup_adb, cleanup_alasio, cleanup_asgi, cleanup_async, cleanup_file, cleanup_http, cleanup_log, cleanup_misc,
        cleanup_nn, cleanup_numpy, cleanup_packaging, cleanup_pywin32, cleanup_stdlib, cleanup_text, cleanup_zope
    )
