"""
Generator for the declaration of a mod: ``{path_config}/_index/mod_entry.yaml``
and the python module that hands the entry to the code of the mod,
``{path_config}/_index/mod_entry.py``.

The declaration is maintained like ``config/deploy.yaml``: the file is written
from :class:`ModEntryModel`, so its keys follow the order of the model, its
comments are the ``help`` annotations of the model, and its format is the one
of :class:`YamlConfig`. A key added to the model, or a help text edited in it,
reaches every mod the next time ``module.config.gen`` runs.

The values come from the entry the generation runs with, not from the file as
it is on the disk: the generation writes the declaration of the mod it
generates, whatever a half-edited file holds. A value the file declares is
kept, because it was read into the model first; a key the file omits is
written with the default of the model, so the declaration always shows every
key the framework knows.

The python module next to the declaration is the one place the code of a mod
creates its entry::

    from alasio.config.entry.mod_entry import ModEntry

    MOD_ENTRY = ModEntry.create(__file__, uppath=4)

Every module of the mod imports ``MOD_ENTRY`` instead of computing the root
from its own depth, so the layout of the mod is stated once. It is written for
a mod only: the entry of the library is a value of its code instead
(``ModEntry.alasio``), so the generation of the library writes the yaml alone.
The generator itself (``module/config/gen.py``) cannot use the module: it is
the call that creates the file on a mod that has none yet.

The writes are skipped when the content is already the one to write, like the
other generators: running the generation twice touches no file.

Usage:
    from alasio.config_dev.gen.gen_mod_entry import GenModEntry

    GenModEntry(entry).generate_mod_entry()
"""

from alasio.codegen.python import CodeGen
from alasio.config.entry.mod_entry import ALASIO_CONFIG, MOD_CONFIG, MOD_ENTRY_NAME
from alasio.config_dev.gen.gen_cross import CrossNavGenerator
from alasio.config_dev.migrate.discover import MIGRATE_FOLDER, discover_versions
from alasio.deploy.httpclient.probe_mirrors import Mirrors
from alasio.ext import env
from alasio.ext.cache import cached_property
from alasio.logger import logger


def get_provide_pypi_mirrors(mirrors):
    """
    Derive the wheel index mirrors of an update source.

    Every mirror url of the update source whose last path segment is `packrepo`
    has a sibling `wheel` index (the pack server publishes the wheels there,
    see alasio.deploy_dev.pack_server.repo_wheel): the url is kept with the
    last segment replaced by `wheel`, named `mirror_{mirror name}`. Mirrors
    without a `packrepo` segment have no wheel index and are left out; a
    declaration whose urls all lack one derives '' (no provide mirrors).

    The input takes the forms of Mirrors.from_input(): a single url, name to
    url, group to mirrors or the flat/nested mix; the group and member order
    of the source is kept in the result. A declaration that cannot be parsed
    derives '': the field is generated, a malformed source of a mod must not
    stop the generation, the entry reports the malformed mirrors itself.

    Args:
        mirrors (ModMirrorInput): The declared update source mirrors

    Returns:
        dict[str, str] | str: {mirror name: wheel url}, or '' when the source
            derives no wheel index
    """
    if not mirrors:
        return ''
    try:
        source = Mirrors.from_input(mirrors)
    except (ValueError, TypeError):
        return ''
    provided = {}
    for members in source.groups.values():
        for name, url in members.items():
            base, sep, segment = url.rpartition('/')
            if not sep or segment != 'packrepo':
                continue
            provided[f'mirror_{name}'] = f'{base}/wheel'
    return provided or ''


class GenModEntry(CrossNavGenerator):
    """Generator for {path_config}/_index/mod_entry.yaml and mod_entry.py."""

    @cached_property
    def mod_entry_file(self):
        """
        Returns:
            PathStr: {path_config}/_index/mod_entry.yaml
        """
        return self.entry.file

    @cached_property
    def mod_entry_py_file(self):
        """
        Returns:
            PathStr: {path_config}/_index/mod_entry.py
        """
        return self.path_config.joinpath('_index/mod_entry.py')

    def generate_mod_entry(self, gitadd=None):
        """
        Write the declaration of the mod and the module that exposes it.

        The module is written for a mod only: the entry of the library itself
        is a value of its code (`ModEntry.alasio`), it ships no module of its
        own.

        The versions of the config data are written into the declaration before
        it is written: they are facts of the version files, and the runtime
        reads them from the declaration instead of scanning the folders. The
        provide pypi mirrors are written before it too: they are derived from
        the update source mirrors at every run, a hand edit does not survive.

        Args:
            gitadd (GitAdd | None): Stage the files that changed. Defaults to
                None, the files are only written

        Returns:
            bool: if any file was written
        """
        self.write_config_versions()
        self.write_provide_mirrors()
        written = self.entry.write(gitadd=gitadd)
        if self.entry.path_config != MOD_CONFIG:
            return written
        return self.generate_mod_entry_py(gitadd=gitadd) or written

    def write_config_versions(self):
        """
        Write the target versions of the update chains into the declaration.

        A mod declares the target of its own chain and the target of the chain
        of the library, which the config data of the mod goes through first. The
        library itself has no config data of its own, so its declaration keeps
        the defaults and the value of its code stays what the file holds.

        The versions are discovered from the folders of the version files: the
        chain of the mod is in its private migration folder, the chain of the
        library is the folder of the code that runs it.
        """
        if not self.alasio:
            return
        config = self.entry.data.Config
        config.version = discover_versions(self.path_config.joinpath(MIGRATE_FOLDER))[0]
        config.alasio_version = discover_versions(
            env.ALASIO_ROOT.joinpath(f'{ALASIO_CONFIG}/{MIGRATE_FOLDER}'))[0]

    def write_provide_mirrors(self):
        """
        Write the wheel index mirrors derived from the update source mirrors.

        The provide mirrors are a fact of the update source: every mirror url
        of `Update.mirrors` whose last path segment is `packrepo` points at its
        sibling `wheel` index, see get_provide_pypi_mirrors(). The value is
        overwritten at every run, a hand edit does not survive.
        """
        update = self.entry.data.Update
        update.provide_pypi_mirrors = get_provide_pypi_mirrors(update.mirrors)

    def generate_mod_entry_py(self, gitadd=None):
        """
        Write {path_config}/_index/mod_entry.py, the entry of the mod.

        The file lives in the _index folder next to the declaration, so the
        root of the mod is 4 levels above it.

        Args:
            gitadd (GitAdd | None): Stage the file when it changed. Defaults to
                None, the file is only written

        Returns:
            bool: if write
        """
        gen = CodeGen()
        gen.FromImport('alasio.config.entry.mod_entry').Import('ModEntry')
        # The banner of a file of top-level assignments is a plain comment, see
        # CodeGen.CommentCodeGenInline: the class files use CommentCodeGen
        gen.CommentCodeGenInline('module.config.gen')
        gen.Empty()
        gen.Raw(f'{MOD_ENTRY_NAME} = ModEntry.create(__file__, uppath=4)')

        file = self.mod_entry_py_file
        op = gen.write(file, skip_same=True)
        if op:
            logger.info(f'Write file {file}')
            if gitadd:
                gitadd.stage_add(file)
        return op
