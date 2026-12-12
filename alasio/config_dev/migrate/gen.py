import ast
import re

import msgspec

from alasio.config.entry.model import MigrateFuncRef
from alasio.config_dev.gen.gen_cross import CrossNavGenerator
from alasio.config_dev.migrate.discover import MIGRATE_FOLDER, discover_versions
from alasio.config_dev.parse.base import DefinitionError
from alasio.ext.cache import cached_property
from alasio.ext.file.jsonfile import NoIndent
from alasio.ext.path.atomic import atomic_read_text
from alasio.ext.path.calc import subpath_to, to_posix

# Only a module-level function of a version file whose name starts with this
# prefix is a migration function, every other function of the file is ignored.
# The bare name is a function too: `migrate` and `migrate_emotion` are both
# migration functions, so a file may use the plain name when one function is
# enough and a suffixed name when the version holds several of them.
# A name that starts with "_" is never a migration function: a private helper is
# not part of the chain, whatever it does.
MIGRATE_FUNC_PREFIX = 'migrate'
# An argument is named after the storage key of the row it receives: the task
# owning the group, then the group name, joined by "_":
#
#     def migrate_emotion(Main_Emotion: dict, Main_Fleet: dict) -> None:
#         Main_Emotion['EnabledInFleet'] = Main_Emotion.get('Enable') and ...
#
# The name is the whole declaration: no default value, no import, no second
# place to keep in sync. The annotation stays `dict`, so the body and the type
# inference see a row.
RE_ARG_KEY = re.compile(r'^([A-Z][A-Za-z0-9]*)_([A-Z][A-Za-z0-9]*)$')


def _error(msg, file, func='', arg=''):
    """
    Build a DefinitionError pointing at the function or argument of a file.
    """
    keys = [name for name in (func, arg) if name]
    return DefinitionError(msg, file=file, keys=keys)


def _parse_args(node, file):
    """
    Parse the arguments of a migration function.

    Every argument is `Task_Group: dict`, the name is the storage key of the row
    the runner passes it. A function that takes no row has nothing to migrate,
    so an empty signature is refused too.

    Args:
        node (ast.FunctionDef): Migration function
        file (str): Version file, for the error message

    Returns:
        dict[str, tuple[str, str]]: key: argument name, value: (task, group)

    Raises:
        DefinitionError: The signature does not follow the contract
    """
    func = node.name
    args = node.args
    if args.posonlyargs:
        raise _error(f'Migration function "{func}" must not have positional-only arguments', file, func)
    if args.vararg:
        raise _error(f'Migration function "{func}" must not have *args', file, func)
    if args.kwarg:
        raise _error(f'Migration function "{func}" must not have **kwargs', file, func)
    if args.kwonlyargs:
        raise _error(f'Migration function "{func}" must not have keyword-only arguments', file, func)
    if not args.args:
        # a function without a row cannot do anything: the argument list is the
        # declaration of what the version migrates, an empty one declares nothing
        raise _error(f'Migration function "{func}" must declare at least one row argument', file, func)

    parsed = {}
    for arg in args.args:
        annotation = arg.annotation
        if not (isinstance(annotation, ast.Name) and annotation.id == 'dict'):
            raise _error(
                f'Argument "{arg.arg}" of "{func}" must be annotated as dict', file, func, arg.arg)
        match = RE_ARG_KEY.match(arg.arg)
        if match is None:
            raise _error(
                f'Argument "{arg.arg}" of "{func}" must be named after its row as "Task_Group"',
                file, func, arg.arg)
        parsed[arg.arg] = match.groups()
    return parsed


def parse_migrate_funcs(source, file=''):
    """
    Parse the migration functions of a version file.

    Only a module-level function whose name starts with `migrate` is a migration
    function, every other function of the file is ignored. The bare `migrate` is
    one of them: a version that needs a single function may name it plainly.
    A name that starts with `_` is never a migration function, so a private
    helper of any name is left alone.

    A version file that declares no migration function is an error: a file in
    the migration folder is shipped as a migration, and one that does nothing
    would advance the version without changing a single row.

    Args:
        source (str): Python source of the version file
        file (str): Version file, for the error message

    Returns:
        list[MigrateFuncRef]: Migration functions, in source order, never empty

    Raises:
        DefinitionError: The source does not parse, a function breaks the
            contract, or the file declares no migration function
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        raise DefinitionError(f'SyntaxError in migration file: {e}', file=file) from None

    out = []
    seen = set()
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef):
            if node.name.startswith('_'):
                # a private helper is not a migration function, whatever its body
                continue
            if not node.name.startswith(MIGRATE_FUNC_PREFIX):
                continue
            # an async function is not a migration function down the line, it
            # would be missing from the index and the version would advance with
            # no change
            raise _error(f'Migration function "{node.name}" must not be async', file, node.name)
        if not isinstance(node, ast.FunctionDef):
            continue
        if node.name.startswith('_'):
            # a private helper is not a migration function, whatever its body
            continue
        if not node.name.startswith(MIGRATE_FUNC_PREFIX):
            continue
        if node.name in seen:
            raise _error(f'Duplicate migration function "{node.name}"', file, node.name)
        seen.add(node.name)
        out.append(MigrateFuncRef(name=node.name, args=_parse_args(node, file)))

    if not out:
        raise DefinitionError(
            f'No migration function: a version file must declare a module-level function whose '
            f'name starts with "{MIGRATE_FUNC_PREFIX}" and takes at least one row argument',
            file=file)
    return out


class GenMigrateIndex(CrossNavGenerator):
    """Generator for migrate.index.json."""

    @cached_property
    def migrate_folder(self):
        return self.path_config.joinpath(MIGRATE_FOLDER)

    @cached_property
    def migrate_index_file(self):
        return self.path_config.joinpath('_index/migrate.index.json')

    @cached_property
    def dict_group_owners(self):
        """
        The tasks declaring each group, the reverse of `dict_intask_group`.

        `dict_intask_group` only holds the groups a task declares itself, a
        cross-task reference is left out, so a group that moved owners is listed
        under the task that declares it today.

        Returns:
            dict[str, set[str]]: key: group name, value: the tasks declaring it
        """
        out = {}
        for task, groups in self.dict_intask_group.items():
            for group in groups:
                owners = out.get(group)
                if owners is None:
                    out[group] = {task}
                else:
                    owners.add(task)
        return out

    def _validate_migrate_args(self, func, file):
        """
        Check that every argument names a row of the task the chain belongs to.

        The argument name is the storage key of the row, and a row is stored under
        the task declaring the group: a group borrowed from another task lives
        under the task owning it, so naming it with the borrowing task would
        write a row no one reads. A group that exists today under another task is
        that mistake, and it is reported.

        A group no task declares at all is accepted: a version file keeps the
        group names of the release that shipped it, and a later release may
        remove the group. The row such an argument names has no model and no
        reader, so the chain still runs and the sweep deletes the row as a
        leftover. A typo is not distinguishable from a removal here, so it is
        accepted too and caught by the test of the chain, where the row has no
        model either.

        The task of the argument is checked against the tasks the chain belongs
        to. The tasks of the library are its own and a mod cannot declare one of
        them, so a task outside them belongs to a mod: a version file of the
        library that names it would rewrite the rows of every mod, which the
        runtime does not stop because it resolves the argument against the task
        index of the mod. The groups of a library task are not checked against
        the current release, because a released script keeps the group names of
        the release that shipped it.

        Args:
            func (MigrateFuncRef): Migration function
            file (str): Version file, for the error message

        Raises:
            DefinitionError: The task is not one of the chain, or the group
                belongs to another task
        """
        intask_group = self.dict_intask_group
        owners = self.dict_group_owners
        library = not self.alasio
        for arg_name, (task, group) in func.args.items():
            groups = intask_group.get(task)
            if groups is not None and group in groups:
                continue
            if library and groups is None:
                names = ' and '.join(f'"{name}"' for name in sorted(intask_group))
                raise _error(
                    f'Argument "{arg_name}" of "{func.name}" refers to "{task}.{group}", and '
                    f'"{task}" is not a task of the library: the chain of the library migrates the '
                    f'rows of {names} only', file, func.name, arg_name)
            declaring = owners.get(group)
            if not declaring:
                # No task declares the group any more: a release removed it, and
                # the row the argument names is a leftover the sweep deletes
                continue
            names = ' and '.join(f'"{name}"' for name in sorted(declaring))
            raise _error(
                f'Argument "{arg_name}" of "{func.name}" refers to "{task}.{group}", '
                f'which is a group of {names}, not of "{task}"', file, func.name, arg_name)

    @cached_property
    def migrate_index_data(self):
        """
        data of migrate.index.json, empty when the mod has no migration chain.

        The chain is discovered and validated first, then every version file is
        parsed for its migration functions. The file of an entry is relative to
        the config folder, the way the runtime resolves it.

        Returns:
            dict[str, dict]: key: version as a decimal string, value:
                {'file': str, 'func': NoIndent | list[NoIndent]}

        Raises:
            DefinitionError: The chain is broken, or a version file breaks the contract
        """
        _target, steps = discover_versions(self.migrate_folder)
        out = {}
        for step in steps:
            file = subpath_to(step.file, to_posix(self.path_config))
            if file is None:
                raise DefinitionError(
                    f'Migration file is not inside the config folder: "{step.file}"', file=step.file)
            try:
                source = atomic_read_text(step.file)
            except (OSError, UnicodeDecodeError) as e:
                raise DefinitionError(f'Cannot read migration file: {e}', file=step.file) from None
            funcs = parse_migrate_funcs(source, file=step.file)
            for func in funcs:
                self._validate_migrate_args(func, step.file)
            # one line per function, the way task.index.json keeps a group row;
            # a single function needs no list of its own, it reads better inline
            func_data = [NoIndent(msgspec.to_builtins(func)) for func in funcs]
            if len(func_data) == 1:
                func_data = NoIndent(func_data)
            out[str(step.version)] = {
                'file': file,
                'func': func_data,
            }
        return out
