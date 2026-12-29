from copy import deepcopy

from alasio.config.entry.mod_entry import ModEntry
from alasio.config_dev.gen_index import IndexGenerator
from alasio.config_dev.parse.base import args_yaml_postprocess
from alasio.ext import env
from alasio.ext.deep import deep_set
from alasio.logger import logger

CHAPTER_MAP = {
    'chapter1': ['1-1', '1-2', '1-3', '1-4'],
    'chapter2': ['2-1', '2-2', '2-3', '2-4'],
    'chapter3': ['3-1', '3-2', '3-3', '3-4'],
    'chapter4': ['4-1', '4-2', '4-3', '4-4'],
    'chapter5': ['5-1', '5-2', '5-3', '5-4'],
    'chapter6': ['6-1', '6-2', '6-3', '6-4'],
    'chapter7': ['7-1', '7-2', '7-3', '7-4'],
    'chapter8': ['8-1', '8-2', '8-3', '8-4'],
    'chapter9': ['9-1', '9-2', '9-3', '9-4'],
    'chapter10': ['10-1', '10-2', '10-3', '10-4'],
    'chapter11': ['11-1', '11-2', '11-3', '11-4'],
    'chapter12': ['12-1', '12-2', '12-3', '12-4'],
    'chapter13': ['13-1', '13-2', '13-3', '13-4'],
    'chapter14': ['14-1', '14-2', '14-3', '14-4'],
    'chapter15': ['15-1', '15-2', '15-3', '15-4'],
}


class Generator(IndexGenerator):
    @args_yaml_postprocess('main')
    def main_args_json(cls, data):
        option = deepcopy(CHAPTER_MAP)
        data = deep_set(data, keys='Campaign.args.Name.option_group', value=option)
        return data

    @args_yaml_postprocess('gems')
    def gems_args_json(cls, data):
        option = deepcopy(CHAPTER_MAP)
        option.pop('chapter1', None)
        data = deep_set(data, keys='GemsCampaign.args.Name.option_group', value=option)
        return data


if __name__ == '__main__':
    env.set_project_root(__file__, up=4)
    logger.mute(fd=True)
    # The entry of the mod, for the generation itself: module/config/_index/
    # mod_entry.py, which every other module of the mod imports, is written by
    # the generation, so the generator creates its entry of its own
    entry = ModEntry.create(__file__, uppath=3)
    # generate
    logger.info(f'ModEntry: {entry.data}')
    self = Generator(entry)
    self.generate()

    # Update the deploy config of this mod to the current model format when the
    # configs are generated, so a change of the pack config format (a new field
    # or a changed help comment) is noticed and written at once instead of
    # failing the next CI run. A mod that keeps its deploy config elsewhere
    # passes its path to update_config() here; this example updates the example
    # packconfig of the library.
    from alasio.deploy_dev.example.update import update_config

    update_config(env.PROJECT_ROOT.joinpath('alasio/deploy_dev/example/packconfig.yml'))
