from typing import TYPE_CHECKING, Optional

from alasio.codegen.python import CodeGen
from alasio.config.entry.mod_entry import ModEntry  # noqa: F401
from alasio.config_dev.format.extract_method import extract_method
from alasio.config_dev.format.format_i18n import format_i18n
from alasio.config_dev.format.format_yaml import yaml_formatter
from alasio.config_dev.parse.base import DefinitionError
from alasio.config_dev.parse.cache_alasio import CacheAlasio
from alasio.config_dev.parse.load_alas_i18n import LoadAlasI18n
from alasio.config_dev.parse.parse_args import TYPE_ARG_LITERAL, TYPE_ARG_TUPLE, ArgData
from alasio.config_dev.parse.parse_filter_utils import TYPE_ARG_FILTER_REGEX
from alasio.config_dev.parse.parse_groups import ParseGroups
from alasio.config_dev.parse.parse_tasks import ParseTasks
from alasio.ext.cache import cached_property
from alasio.ext.deep import deep_get, deep_set
from alasio.ext.file.jsonfile import NoIndent, write_json_custom_indent
from alasio.ext.file.yamlfile import format_yaml
from alasio.ext.path.calc import to_posix
from alasio.logger import logger

if TYPE_CHECKING:
    from alasio.config_dev.gen.gen_cross import CrossNavGenerator

# Width of a generated line, the same as the codegen wraps at
LINE_WIDTH = 120


def render_pattern_variable(name, pattern):
    """
    Render the module level variable that holds an item pattern

    The variable is a plain str: the generated model passes it to
    m.Meta(pattern=...) and the pattern is long (a research filter lists every
    ship of the game), so it is wrapped as implicit string concatenation.

    Args:
        name (str): Variable name
        pattern (str): The pattern

    Returns:
        str: Python source of the assignment

    Examples:
        PATTERN_Group_Arg = (
            '^(?:(?P<series>S[1-9])?'
            '|reset)$'
        )
    """
    indent = '    '
    inline = f'{name} = {repr(pattern)}'
    if len(inline) <= LINE_WIDTH:
        return inline

    # A chunk is as long as its repr fits the line, repr escapes keep the
    # chunks correct on their own (implicit concatenation joins them back)
    chunks = []
    chunk = ''
    for char in pattern:
        if chunk and len(indent) + len(repr(chunk + char)) > LINE_WIDTH:
            chunks.append(repr(chunk))
            chunk = char
        else:
            chunk += char
    chunks.append(repr(chunk))

    body = '\n'.join(f'{indent}{chunk}' for chunk in chunks)
    return f'{name} = (\n{body}\n)'


def remove_stale_file(file, gitadd=None):
    """
    Remove a generated file that has nothing to generate anymore.

    A nav whose cards, groups or tasks are all removed does not keep the file
    of the previous generation: a stale translation, a model class or a card
    entry of something that no longer exists would mislead the next reader, and
    a model class may still be imported by file name.

    The file is removed with a plain unlink: the generator owns its output,
    nothing reads or replaces it while the generation runs, so the retries
    atomic_remove() does for a concurrent writer are not needed. The return
    value of the removal tells whether there was a file, so no existence check
    is done beforehand.

    Args:
        file (PathStr): Generated file to remove
        gitadd (GitAdd, optional): Tracks the removed file
    """
    if not file.file_remove():
        # no such file, nothing to delete
        return
    logger.info(f'Delete file {file}')
    if gitadd:
        gitadd.stage_add(file)


class ConfigGenerator(ParseGroups, ParseTasks):
    def __init__(self, entry, file):
        """
        维护一个nav下所有文件的数据一致性，一个nav对应前端导航组件中的一个组。
        数据文件夹的目录结构应该像这样：
        <folder>
            - <nav>.args.yaml
            - <nav>.tasks.yaml
            - <nav>_config.json
            - <nav>_model.py

        概念解释：
        1. "arg" 是一个字段，它具有双重含义，一个arg对应前端上的一个用户输入，也对应一个可以在代码中作为变量访问的用户设置
            self.config.{group}_{arg}。你只需要定义一次，就可以在前端/后端/数据库/脚本运行时 访问它，Alasio框架会维护一致性。
            它可以有msgspec字段约束，并且可以有额外自定义内容传递给前端。
        2. "group" 是一个设置组，一个 "group" 包含一个或多个 "args"。
            注意：在同一个MOD中group name必须是唯一的。
        3. "task" 是一个在调度器中运行的任务。一个 "task" 包含一个或多个 "group"。
            注意：在同一个MOD中task name必须是唯一的。
            在数据库中，用户设置具有 task.group.arg 三个层级，而在任务运行时只有 group.arg 两个层级。
            这个降维操作称为绑定（bind），一个 task 可以绑定它旗下的 group，也可以绑定其他任务中的 group。
            Alasio会将变量self.config.{group}_{arg}与数据库中的对应值双向绑定，这个变量的值就是数据库中的真实值，可以直接使用，
            当你改变这个变量的时候，会触发数据库写入。
        4. "model" 是msgspec校验模型。当你编写 "group" 之后，Alasio会生成对应的msgspec模型，校验模型只有 group.arg 两个层级。
            当用户在前端修改设置的时候，Alasio会找到 group 对应的校验模型校验用户输入。
        5. "card" 是前端设置界面的设置组。
            这是容易与 "task" "group" 混淆的概念，如果我们完全展示底层的 "task" "group" 给用户很可能造成垃圾信息多 重点不突出。
            所以在Alasio中，你可以自由地将任何group聚合为card。前端会展示list[card]，而每个card内可以定义display group。
            card中可以包含一个或多个group，group.arg会被flatten并在卡片中显示为一维的输入组件。
            当card中包含多个group时，_info是第一个非Scheduler的group，你也可以使用inforef:{group}手动指定。
        6. "nav" 是前端导航组件中的组。用户选择这组，然后前端展示相关设置。

        文件解释：
        1. <nav>.args.yaml 是一个手动定义的文件。它有group.arg两个层级。
            你需要在里面定义"group"，定义每个"group"包含的"arg"，定义每个"arg"的属性。
        2. <nav>.tasks.yaml 是一个手动定义的文件，它具有task一个层级。
            你需要定义每个task包含的group，定义前端如何展示这些group。
        3. <nav>_i18n.json 是一个半自动生成的文件，它有group.arg.lang三个层级。
            Alasio会维护其中的数据结构，
            你只需要编辑其中的i18n文本。
        4. <nav>_config.json 是一个全自动生成的文件，它有group.arg两个层级。
            Alasio会将<nav>.args.yaml中的简易定义扩充为具有固定结构的数据。
            当前端请求nav content的时候，Alasio会返回<nav>_config.json，
            并且根据 "_readi18n" 指示加载i18n, 根据 "_readconfig" 加载用户设置。
        5. <nav>_model.py 是一个全自动生成的文件，里面定义了msgspec校验模型。
            你不应该修改这个文件。

        Args:
            entry (ModEntry):
            file (PathStr): Absolute filepath to {nav}.args.yaml
        """
        super().__init__(file)
        self.entry = entry
        self.folder = ''
        # real data will be set in _generate_nav_config_json()
        # key: {card_name}.{group_name}.{arg_name}
        # value:
        #     {"group": group, "arg": "_info"} for _info
        #     {"task": task, "group": group, "arg": arg, **ArgData.to_dict()} for normal args
        #         which is arg path appended with ArgData
        self.config_data: "dict[str, dict[str, dict]]" = {}
        self.alasio = CacheAlasio().get(entry)
        # Cross nav registry, set by CrossNavGenerator.dict_nav_config()
        # A nav generated on its own has no registry, so it can not inherit a
        # group declared in another nav.
        self.cross: "Optional[CrossNavGenerator]" = None

    @cached_property
    def is_alasio_mixin(self):
        """
        This nav is the mixin nav of the alasio entry.

        The mixin nav only declares classes that other groups inherit. Its base
        classes and methods are written by hand, they can not be derived from
        {nav}.args.yaml, so {nav}_model.py is maintained by hand. The classes
        are not shown on the frontend, so the nav has no i18n either.

        Only the alasio entry has a nav named mixin: a mod can not reuse a nav
        name of alasio, see CrossNavGenerator.dict_nav_config().

        Returns:
            bool: True for the mixin nav of the alasio entry
        """
        return not self.alasio and self.nav_name == 'mixin'

    """
    Generate model
    """

    def get_inherit_name(self, parent):
        """
        Get the class reference of a parent in the generated code.

        Args:
            parent (str): Group name of the parent

        Returns:
            str: Class reference, like "a.DashboardTotal" or "Campaign"
        """
        # a dashboard group
        if parent.startswith('Dashboard'):
            return f'a.{parent}'
        # an alasio group
        if self.alasio and parent in self.alasio.groups_data:
            return f'a.{parent}'
        return parent

    @cached_property
    def parent_imports(self):
        """
        Base classes this model file imports from another nav.

        The class of a group is generated in the model file of the nav that
        declares the group, so a group inheriting a base of another nav imports
        the class from there. Grouped by the declaring nav and sorted by the nav
        name, so the generated imports are stable whatever order the yaml has.

        Returns:
            dict[str, list[str]]:
                key: nav name declaring the base classes
                value: list of parent group name, in declaration order
        """
        out = {}
        if not self.cross:
            return out
        for group in self.groups_data.values():
            for parent in group.parent:
                # a dashboard or alasio group is exported by the group module
                if self.get_inherit_name(parent) != parent:
                    continue
                parent_group = self.cross.groups_data.get(parent, None)
                parser = parent_group.parser if parent_group is not None else None
                if parser is None or parser.nav_name == self.nav_name:
                    continue
                names = out.setdefault(parser.nav_name, [])
                if parent not in names:
                    names.append(parent)
        return dict(sorted(out.items()))

    def model_module(self, nav):
        """
        Relative import module from this model file to the model file of a nav.

        Args:
            nav (str): Nav declaring the base classes

        Returns:
            str: Module of that model file, like "..main.main_model"

        Raises:
            DefinitionError: This nav has no cross nav registry
        """
        cross = self.cross
        if cross is None:
            raise DefinitionError(
                f'Cannot import the model of nav "{nav}", this nav is generated without a cross nav registry',
                file=self.file)
        current_parts = to_posix(self.model_file).rpartition('/')[0].split('/')
        file = cross.dict_nav_config[nav].model_file
        folder, _, name = to_posix(file).rpartition('/')
        parts = folder.split('/')
        common = 0
        for current_part, part in zip(current_parts, parts):
            if current_part != part:
                break
            common += 1
        # one more level to leave the package of this module
        prefix = '.' * (len(current_parts) - common + 1)
        return prefix + '.'.join(parts[common:] + [name[:-3]])

    @cached_property
    def model_methods(self):
        """
        Returns:
            dict[str, dict[str, list[str]]]:
                key: {class_name}.{method_name}
                value: list of code
        """
        try:
            source = self.model_file.atomic_read_text()
        except FileNotFoundError:
            return {}
        try:
            methods = extract_method(source)
        except SyntaxError as e:
            raise DefinitionError(f'SyntaxError in model file {self.model_file}: {e}')
        return methods

    @cached_property
    def model_gen(self):
        """
        Generate msgspec models

        Returns:
            CodeGen | None:
        """
        methods = self.model_methods
        gen = CodeGen()
        # no datetime because we have alias: a.T_DATETIME, a.DEFAULT_TIME
        # gen.Import('datetime').as_('d')
        gen.Import('typing').as_('t')
        gen.Import('msgspec').as_('m')
        gen.Import('typing_extensions').as_('e')
        if self.alasio:
            gen.Import('alasio.config.alasio.group_export').as_('a')
            gen.CommentCodeGen('module.config.gen')
        else:
            gen.Import('alasio.config.alasio.group_base').as_('a')
            gen.CommentCodeGen('alasio.config_dev.gen_alasio')

        # Empty group has no class, so it does not reserve a name either,
        # unless another group inherits it or it has manual methods: the class
        # of the child refers to it by name, whether the child is in this file
        # or in another nav, and the manual methods need a class to live in
        parents = {parent for group in self.groups_data.values() for parent in group.parent}
        for names in self.parent_imports.values():
            parents.update(names)
        groups = [
            (name, g) for name, g in self.groups_data.items()
            if g.args or name in parents or name in methods
        ]
        used_names = {name for name, _ in groups}

        # A base class declared in another nav is imported from the model file
        # of the nav declaring it. The import is guarded, so a loader that
        # injects the class skips it and keeps that module out of sys.modules.
        # The first class of a block is the name such a loader injects.
        for nav, names in self.parent_imports.items():
            with gen.If(f't.TYPE_CHECKING or {names[0]!r} not in globals()'):
                imp = gen.FromImport(self.model_module(nav))
                for name in names:
                    imp.Import(name)
            gen.Empty(2)

        # Literal variable name of each literal content of this file
        literal_names: "dict[tuple, str]" = {}
        # Pattern variable name of each item pattern of this file
        pattern_names: "dict[str, str]" = {}

        for group_name, group in groups:
            # Args emitted in the class body. A SoftTotal group gets its Total
            # from populate_dashboard(), bounded by the hard total of its own
            # Value, so the bound differs per group and can not be inherited
            # from the base class annotation.
            emit_args = group.override_args
            if group.dashboard == 'SoftTotal' and 'Total' not in emit_args:
                total = group.args.get('Total', None)
                if total is not None:
                    emit_args = dict(emit_args)
                    emit_args['Total'] = total
            # Get the literal variable of each arg of this group,
            # the new ones are emitted before the class
            refs = {}
            for arg_name, arg in emit_args.items():
                if arg.dt not in TYPE_ARG_LITERAL:
                    continue
                name = f'LITERAL_{group_name}_{arg_name}'
                option_groups = arg.get_literal_groups()
                # Key is the rendered text (group names, gaps and items), so a
                # shared variable means the same source text, and the comments
                # label the same groups. 1 / True / 1.0 do not conflate.
                key = tuple(
                    (group, tuple(repr(item) for item in options))
                    for group, options in option_groups.items()
                )
                # Reuse the variable of an identical literal, or emit a new one
                ref = literal_names.get(key)
                if ref is None:
                    if name in used_names:
                        raise DefinitionError(
                            f'Literal variable name conflict: "{name}"',
                            file=self.file, keys=[group_name, arg_name], value=name)
                    ref = name
                    literal_names[key] = ref
                    used_names.add(ref)
                    with gen.Literal(ref).set_assign().set_literal('t.Literal').wrap('auto'):
                        for i, (literal_group_name, options) in enumerate(option_groups.items()):
                            if literal_group_name:
                                gen.Comment(literal_group_name)
                            for option in options:
                                gen.Item(option)
                            if i < len(option_groups) - 1:
                                gen.Linebreak()
                refs[arg_name] = ref

            # Get the item pattern of each dt="filter-regex" arg of this group,
            # the new ones are emitted before the class. The pattern is the
            # decoder of the arg, so it also documents what an item may say
            pattern_refs = {}
            emitted_pattern = False
            for arg_name, arg in emit_args.items():
                if arg.dt not in TYPE_ARG_FILTER_REGEX:
                    continue
                pattern = arg.get_item_pattern()
                ref = pattern_names.get(pattern)
                if ref is None:
                    name = f'PATTERN_{group_name}_{arg_name}'
                    if name in used_names:
                        raise DefinitionError(
                            f'Pattern variable name conflict: "{name}"',
                            file=self.file, keys=[group_name, arg_name], value=name)
                    ref = name
                    pattern_names[pattern] = ref
                    used_names.add(ref)
                    # One blank line away from the variables before it
                    gen.Empty(1)
                    gen.Comment(
                        f'Pattern of {group_name}.{arg_name}: every item is a value decoded by one of '
                        'its levels, or one of its commands')
                    gen.Raw(render_pattern_variable(ref, pattern))
                    emitted_pattern = True
                pattern_refs[arg_name] = ref
            if emitted_pattern:
                # A Raw item right before a Class reads as the header of that
                # class, so the 2 blank lines of a top level definition are set
                gen.Empty(2)

            # Define model class
            cls = gen.Class(group_name)
            if group.parent:
                parent = [self.get_inherit_name(p) for p in group.parent]
                cls.set_inherit(*parent)
            else:
                cls.set_inherit('a.GroupBase')
            with cls:
                for arg_name, arg in emit_args.items():
                    arg: ArgData
                    literal_ref = refs.get(arg_name, '')
                    # Expand tuple
                    if arg.dt in TYPE_ARG_TUPLE:
                        with gen.Tuple(arg_name).Anno(
                                arg.get_anno(literal_ref=literal_ref, pattern_ref=pattern_refs.get(arg_name, ''))
                        ).wrap():
                            for item in arg.value:
                                gen.Item(item)
                        continue
                    # Expand literal, reference the module level literal variable
                    if arg.dt in TYPE_ARG_LITERAL:
                        gen.Anno(arg_name, literal_ref).Var(arg.value)
                        continue
                    # inline
                    gen.Anno(arg_name, arg.get_anno()).Var(arg.get_value())

                # keep manual methods
                group_methods = methods.get(group_name)
                if group_methods:
                    for method_name, lines in group_methods.items():
                        with gen.RawDef():
                            for line in lines:
                                gen.Raw(line, indent=False)

        # gen.print()
        if gen.has_content:
            return gen
        else:
            return None

    """
    Generate i18n
    """

    @cached_property
    def _i18n_old(self):
        """
        Old {nav}_i18n.json, with manual written i18n
        """
        return self.read_i18n_json()

    @staticmethod
    def _load_arg_option_i18n(old, new, option, lang):
        inline = True
        default = str(option)
        if not default.isdigit():
            inline = False
        # option name must not be empty, default to {option}
        key = [lang, 'option_i18n', default]
        value = deep_get(old, key, default='')
        if not value:
            value = default
        if default != value:
            inline = False
        deep_set(new, key, value)
        return inline

    @staticmethod
    def _arg_i18n_options(arg: ArgData):
        """
        The labels of an arg, in a fixed order

        The labels are grouped by role: the display groups come first, then the
        items, then the options and the commands last. The groups, the items and
        the commands keep the declaration order of the yaml, they are written by
        hand. The options are derived from the items and are sorted by their
        text, so the generated file keeps one order whatever the declaration
        order of the yaml is. A secondary select declares its groups and its
        items in "option_group", the flat "option" keeps that order, so neither
        level is sorted. A label is listed once, several items or levels may
        offer it.

        Args:
            arg (ArgData): The arg

        Returns:
            list: The labels to translate, in role order
        """
        # The display groups: the two levels of a secondary select and the
        # display grouping of the grouped filter-order datatypes, a group name
        # only labels a column of the editor
        groups = list(arg.option_group or ())
        # The items, the "option" of a grouped filter-order datatype is its
        # flattened "option_group", the "option" of a secondary select is too
        items = list(arg.option or ())
        # The secondary options. A two level filter-order holds its primary
        # items in "option", the keys of "option_dict" are those items and the
        # values are the secondary options
        options = []
        if arg.option_dict:
            options.extend(o for values in arg.option_dict.values() for o in values)
        # A filter-regex has no "option": its candidates live in the level
        # tables, they are translated like the plain options
        options.extend(
            o
            for level in arg.levels or ()
            for table in level['option']
            for values in table['option'].values()
            for o in values
        )
        # Commands are shown by the editor as well (the pair dialog and the regex
        # command list), so they are translated like every other option
        commands = list(arg.option_command or ())
        # An option may be a number while the key of the file is always a str
        return list(dict.fromkeys(
            groups + items + sorted(options, key=str) + commands))

    def _update_arg_i18n(self, group_name, arg_name, arg: ArgData):
        """
        Update i18n of {group_name}.{arg_name}

        Returns:
            dict[str, dict[str, Any]]:
                key: {lang}.{field}
                    where field is "name", "help", "option_i18n", etc.
                value: translation
        """
        old = deep_get(self._i18n_old, [group_name, arg_name], default={})
        # The labels of the arg, in the order the editor shows them
        i18n_options = self._arg_i18n_options(arg)
        old = LoadAlasI18n().load_arg(
            old, group_name, arg_name, languages=self.entry.gui_language, options=i18n_options)
        new = {}
        for lang in self.entry.gui_language:
            # name, name must not be empty, default to {group_name}.{arg_name}
            key = [lang, 'name']
            value = deep_get(old, key, default='')
            if not value:
                value = f'{group_name}.{arg_name}'
            value = format_i18n(value)
            deep_set(new, key, value)
            # help, help can be empty
            key = [lang, 'help']
            value = deep_get(old, key, default='')
            value = format_i18n(value)
            deep_set(new, key, value)
        # option, the primary items and the secondary options may both be present
        if i18n_options:
            for lang in self.entry.gui_language:
                inline = True
                for option in i18n_options:
                    inline &= self._load_arg_option_i18n(old, new, option, lang)
                # if options are all digit and option name is same as option, make it inline
                if inline:
                    key = [lang, 'option_i18n']
                    i18n_option = deep_get(new, key, default=None)
                    deep_set(new, key, NoIndent(i18n_option))

        # if help is empty, make name-help inline
        for lang, data in new.items():
            if len(data) != 2:
                continue
            try:
                value = data['help']
            except KeyError:
                # this shouldn't happen
                continue
            if not value:
                new[lang] = NoIndent(data)
        return new

    def _update_info_i18n(self, group_name, arg_name='_info'):
        """
        Update i18n of {group_name}._info

        Returns:
            dict[str, dict[str, Any]]:
                key: {lang}.{field}
                    where field is "name", "help"
                value: translation
        """
        old = deep_get(self._i18n_old, [group_name, arg_name], default={})
        old = LoadAlasI18n().load_arg(
            old, group_name, arg_name, languages=self.entry.gui_language)
        new = {}
        for lang in self.entry.gui_language:
            # name, name must not be empty, default to {group_name}
            # a name may have multiple lines, like help, so it is formatted
            # rather than converted to a str
            key = [lang, 'name']
            value = deep_get(old, key, default='')
            if not value:
                value = group_name
            deep_set(new, key, format_i18n(value))
            # help, help can be empty
            key = [lang, 'help']
            value = deep_get(old, key, default='')
            value = format_i18n(value)
            deep_set(new, key, value)
            # if help is empty, make name-help inline
            if not value:
                new[lang] = NoIndent(new[lang])
        return new

    @cached_property
    def i18n_data(self):
        """
        data of {nav}_i18n.json

        Returns:
            dict[str, dict[str, dict[str, dict[str, Any]]]]:
                key: {group_name}.{arg_name}.{lang}.{field}
                    where field is "name", "help", "option_i18n", etc.
                value: translation
        """
        # No i18n for mixin class, because they won't be shown
        if self.is_alasio_mixin:
            return {}

        _ = self._i18n_old
        new = {}
        for group_name, group in self.groups_data.items():
            # {group}._info
            if group.parent and not group.override_i18n and not group.dashboard:
                # Variant group without override_i18n: skip _info generation,
                # will inherit from ancestor's _info instead
                # Dashboard groups always generate _info regardless.
                pass
            else:
                row = self._update_info_i18n(group_name, '_info')
                deep_set(new, [group_name, '_info'], row)
            # {group}.{arg}
            for arg_name, arg in group.args.items():
                if arg.hide:
                    continue
                # skip the base args
                if group.parent and arg_name not in group.override_args:
                    continue
                row = self._update_arg_i18n(group_name, arg_name, arg)
                deep_set(new, [group_name, arg_name], row)

        cached_property.pop(self, '_i18n_old')
        return new

    """
    Generate all
    """

    def generate(self, gitadd=None):
        """
        Generate configs and msgspec models
        """
        # Auto create {nav}.tasks.yaml
        if self.file.exists():
            file = self.tasks_file
            if self.alasio:
                op = file.ensure_exist()
            else:
                # alasio navs don't auto create {nav}.tasks.yaml, because many of them are empty
                op = False
            if op:
                logger.info(f'Write file {file}')
                if gitadd:
                    gitadd.stage_add(file)

        # {nav}_model.py
        # The model of the mixin nav is maintained by hand: generating it would
        # drop the classes without args and the hand-written base classes, and
        # it is never removed either, whatever its groups are
        if not self.is_alasio_mixin:
            if self.model_gen:
                file = self.model_file
                op = self.model_gen.write(file, skip_same=True)
                if op:
                    logger.info(f'Write file {file}')
                    if gitadd:
                        gitadd.stage_add(file)
            else:
                # no class to generate, the model of the previous generation is stale
                remove_stale_file(self.model_file, gitadd)

        # {nav}_i18n.json
        if self.i18n_data:
            file = self.i18n_file
            op = write_json_custom_indent(file, self.i18n_data, skip_same=True)
            if op:
                logger.info(f'Write file {file}')
                if gitadd:
                    gitadd.stage_add(file)
        else:
            # nothing to translate, the i18n of the previous generation is stale
            remove_stale_file(self.i18n_file, gitadd)

        # format yaml
        op = format_yaml(self.file, yaml_formatter)
        if op:
            logger.info(f'Write file {self.file}')
            if gitadd:
                gitadd.stage_add(self.file)
        op = format_yaml(self.tasks_file, yaml_formatter)
        if op:
            logger.info(f'Write file {self.tasks_file}')
            if gitadd:
                gitadd.stage_add(self.tasks_file)
