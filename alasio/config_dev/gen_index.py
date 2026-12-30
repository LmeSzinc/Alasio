from alasio.config_dev.gen.gen_collection_git import GenCollectionGit
from alasio.config_dev.gen.gen_config import remove_stale_file
from alasio.config_dev.gen.gen_config_generated import GenConfigGenerated
from alasio.config_dev.gen.gen_config_index import GenConfigIndex
from alasio.config_dev.gen.gen_gui import GenGui
from alasio.config_dev.gen.gen_mod_entry import GenModEntry
from alasio.config_dev.gen.gen_queue_index import GenQueueIndex
from alasio.config_dev.gen.gen_task_entry import GenTaskEntry
from alasio.config_dev.migrate.gen import GenMigrateIndex
from alasio.deploy.config.model import DeployModel
from alasio.ext import env
from alasio.ext.file.jsonfile import write_json_custom_indent
from alasio.ext.file.yamlconfig import YamlConfig
from alasio.ext.path import PathStr
from alasio.git.stage.gitadd import GitAdd
from alasio.logger import logger


class IndexGenerator(
    GenConfigIndex,
    GenQueueIndex,
    GenConfigGenerated,
    GenTaskEntry,
    GenModEntry,
    GenGui,
    GenCollectionGit,
    GenMigrateIndex,
):
    """
    维护一个MOD下所有设置文件的数据一致性，生成json索引文件。

    1. "tasks.index.json" 指导当前MOD下有哪些task。
        这个文件会在脚本运行时被使用。
        当Alasio脚本实例启动时，它需要读取与某个task相关的设置：
        - 在"model.index.json"中查询当前task
        - 遍历task下有哪些group，得到group所在的{nav}_model.py文件路径
        - 载入python文件，查询{nav}_model.py中的group对应的msgspec模型
        - 读取用户数据，使用msgspec模型校验数据

    2. "config.index.json" 指导当前MOD有哪些设置，具有 nav 一级结构。
        这个文件会在前端显示时被使用。
        当前端需要显示某个nav下的用户设置时：
        - 按file指示，加载{nav}_config.json作为结构
        - 按i18n指示，加载{nav}_i18n.json
        - 按config指示，加载用户设置中的task和group
        - 聚合所有内容

    3. "nav.index.json" 是任务和任务导航的i18n，具有 nav_name.card_name 两级结构，
        value 为 {"i18n": {lang: name}}，当 card 有 scheduler 时额外包含 "scheduler": true。
        这个文件会在前端显示时被使用。
        注意这是一个半自动生成文件，Alasio会维护它的数据结构，但是需要人工编辑nav对应的i18n，
        当前端需要显示导航组件时：
        - 读取"nav.index.json"返回给前端
    """

    """
    Generate all
    """

    def _generate(self, gitadd=None):
        # check path
        if not self.root.exists():
            logger.warning(f'ConfigGen root not exist: {self.root}')
        if not self.path_config.exists():
            logger.warning(f'ConfigGen path_config not exist: {self.path_config}')

        # start task entry scan in background,
        # result will be collected when generating task_entry.py at the end
        self.start_task_entry_scan()

        self.build_group_mro()

        # the model class of a group is generated in its own nav, so the model
        # files of the navs must not import each other in a cycle
        self.validate_nav_model_parents()

        # migrate.index.json: the chain and the migration signatures are
        # validated before any file is written, so a broken migration folder is
        # reported on its own instead of after a partial generation
        _ = self.migrate_index_data

        # update nav configs
        for nav in self.dict_nav_config.values():
            nav.generate(gitadd=gitadd)

        # model.index.json, written after the model files of the navs exist,
        # and before the task check below: a mod without task still has models
        self.generate_model_index(gitadd=gitadd)

        # model.index.json
        _ = self.model_data
        if not self.model_data:
            return

        # {nav}_config.json
        self.generate_config_json(gitadd=gitadd)

        def write(f: PathStr, d):
            if d:
                op = write_json_custom_indent(f, d, skip_same=True)
                if op:
                    logger.info(f'Write file {f}')
                    if gitadd:
                        gitadd.stage_add(f)
            else:
                # nothing to write, the index of the previous generation is stale
                remove_stale_file(f, gitadd)

        # task.index.json
        # One row, one model: an index that breaks it is never written
        self.validate_task_index()
        write(self.task_index_file, self.task_index_data)

        # migrate.index.json
        write(self.migrate_index_file, self.migrate_index_data)

        # config.index.json
        write(self.config_index_file, self.config_index_data)

        # nav.order.yaml
        self.generate_nav_order(gitadd=gitadd)
        # nav.index.json
        write(self.nav_index_file, self.nav_index_data)

        # queue.index.json
        write(self.queue_index_file, self.queue_index_data)

        # config_generated.py
        self.generate_config_generated_file(gitadd=gitadd)

        # mod_entry.yaml, the declaration of the mod itself: written last, so
        # the file only follows the model once the config of the mod is valid
        self.generate_mod_entry(gitadd=gitadd)

        # collection/.gitignore and collection/.gitattributes, written for a mod
        # that has a collection folder: the git rules of the images it holds
        self.generate_collection_git(gitadd=gitadd)

        # gui.py, the entry of the mod: only updated when the mod ships one
        self.generate_gui_file(gitadd=gitadd)

        # task_entry.py
        self.generate_task_entry_file(gitadd=gitadd)

        # generate alasio/config/alasio/group_export.py
        if not self.alasio:
            self.generate_group_export(gitadd=gitadd)

    def _generate_deploy_template(self, gitadd=None):
        """
        Generate DeployModel to config/deploy.template.yaml
        """
        file = env.PROJECT_ROOT.joinpath('config/deploy.template.yaml')
        config = YamlConfig(file, model=DeployModel)
        op = config.write(template=True)
        if op:
            if gitadd:
                gitadd.stage_add(file)

    def generate(self):
        with GitAdd(env.PROJECT_ROOT) as gitadd:
            self._generate(gitadd=gitadd)
            self._generate_deploy_template(gitadd=gitadd)
