import re
import time

from alasio.assets_dev.parse import AssetAll, AssetImage, AssetModule, AssetMultilang
from alasio.backport import removeprefix
from alasio.base.image.imfile import image_fixup
from alasio.base.op import Area
from alasio.codegen.python import CodeGen
from alasio.config.const import Const
from alasio.ext import env
from alasio.ext.cache import cached_property
from alasio.ext.file.watcher import PathWatcher, WatchEvent
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_remove
from alasio.ext.path.calc import get_multisuffix, get_rootstem, get_suffix, subpath, uppath
from alasio.git.stage.gitadd import GitAdd
from alasio.logger import logger

REGEX_ASSETS_NAME = re.compile(r'^[a-zA-Z0-9_]+$')

env.set_project_root(__file__, up=3)


def codegen_area(area):
    """Represent an Area as the tuple literal used in generated asset code."""
    if not area:
        return area
    area = Area.new(area)
    return area.x1, area.y1, area.x2, area.y2


class AssetsExtractor:
    def __init__(self, root):
        """
        Args:
            root (PathStr | str): Absolute path to project root
        """
        self.root: "PathStr" = PathStr.new(root)

    @staticmethod
    def is_assets_file(file):
        """
        Check if a file is a valid asset file
        """
        # check file extension
        suffix = get_suffix(file)
        if suffix not in Const.ASSETS_EXT:
            return False

        name = get_rootstem(file)
        # emulator screenshots is not allowed
        # assets should have a name with meaning, not just random timestamp
        if name.startswith('Screenshot'):
            # LDPlayer: Screenshot_20250520-212905.png
            return False
        if name.startswith('MuMu'):
            # MuMu12: MuMu12-20250521-072111.png
            # MuMu6: MuMu20190305233638.png
            return False
        if name.startswith('NemuPlayer'):
            # NemuPlayer: NemuPlayer 2019-03-04 18-48-16-52.png
            return False

        # check if assets name can convert to python variable name
        if '-' in name:
            return False
        if ' ' in name:
            return False
        try:
            if name[0].isdigit():
                return False
        except IndexError:
            # empty name
            return False

        # check name format
        if not REGEX_ASSETS_NAME.match(name):
            return False

        # check the suffixes after the asset name, a file is named like
        # <asset>.<frame>.<lang>.<attr>.<ext>
        # AssetImage ignores an unknown suffix, the file would be loaded as
        # another frame image of the same asset, and could silently replace the
        # image of the asset instead of being reported
        for suffix in get_multisuffix(file).lower().split('.')[1:-1]:
            if suffix in Const.ASSETS_ATTR:
                continue
            if suffix in Const.ASSETS_LANG:
                continue
            if suffix.isdigit():
                continue
            return False

        return True

    def patch_const(self):
        pass

    @cached_property
    def watcher(self) -> PathWatcher:
        self.patch_const()
        path = self.root.joinpath(Const.ASSETS_PATH)
        watcher = PathWatcher()
        for lang in Const.ASSETS_LANG:
            watcher.subscribe(path.joinpath(lang), recursive=True)
        # Only changes are reported. The baseline is taken once and dropped,
        # so assets that already exist are not handled as new files
        watcher.update()
        return watcher

    @cached_property
    def assets(self) -> AssetAll:
        """
        Build assets structure from local files
        """
        self.patch_const()
        path = self.root.joinpath(Const.ASSETS_PATH)

        def it():
            for lang in Const.ASSETS_LANG:
                server = path.joinpath(lang)
                AssetImage.REPO_ROOT = self.root
                AssetImage.LANG_ROOT = server
                for file in server.iter_files(recursive=True):
                    if self.is_assets_file(file):
                        file = AssetImage(file)
                        file.lang = lang
                        yield file

        return AssetAll(it)

    def populate(self):
        """
        Populate default attributes
        """
        for module in self.assets:
            for asset in module:
                for image in asset:
                    image.populate_search()
                    image.path = image.path
                asset.populate_attr_from_first_frame()

    def gen_asset(self, gen: "CodeGen", asset: "AssetMultilang"):
        """
        Generate code for an asset
        """
        with gen.Object(name=asset.asset, cls='ButtonWrapper'):
            gen.Var(name='name', value=asset.asset)
            # iter language
            for lang, dict_frame in asset.dict_lang_frame.items():
                # if assets has shared images, language specific images are optional
                # if assets don't have, all language specific images should present,
                #   otherwise we leave a None there to notify maintainers
                if asset.has_share:
                    if not dict_frame:
                        continue
                else:
                    if lang == 'share':
                        continue
                # gen language assets
                count = len(dict_frame)
                if count == 1:
                    # only one frame
                    for frame in dict_frame.values():
                        with gen.Object(name=lang, cls='Button'):
                            gen.Var(name='file', value=frame.path)
                            gen.Var(name='area', value=codegen_area(frame.area))
                            gen.Var(name='search', value=codegen_area(frame.search))
                            gen.Var(name='color', value=frame.color)
                            gen.Var(name='button', value=codegen_area(frame.button))
                elif count > 1:
                    # list of frames
                    with gen.List(name=lang):
                        for frame in dict_frame.values():
                            with gen.Object(cls='Button'):
                                gen.Var(name='file', value=frame.path)
                                gen.Var(name='area', value=codegen_area(frame.area))
                                gen.Var(name='search', value=codegen_area(frame.search))
                                gen.Var(name='color', value=frame.color)
                                gen.Var(name='button', value=codegen_area(frame.button))
                else:
                    # leaving None
                    gen.Var(name=lang, value=None)

    def gen_module(self, gen: "CodeGen", module: "AssetModule"):
        """
        Generate code for a module
        """
        # header
        gen.FromImport('module.base.button').Import('Button, ButtonWrapper')
        gen.CommentCodeGen('dev_tools.button_extract')

        # assets
        for asset in module:
            self.gen_asset(gen, asset)

    def get_output_file(self, module_path):
        """
        Args:
            module_path (str): example: "combat", "combat/support"

        Returns:
            PathStr: output file of module
        """
        # tasks/combat/assets/assets_support.py
        file = f'assets_{module_path.replace("/", "_")}.py'
        module, _, _ = module_path.partition('/')
        file = self.root.joinpath(f'{Const.ASSETS_MODULE}/{module}/assets/{file}')
        return file

    @staticmethod
    def is_keep_file(file):
        """
        Args:
            file: Absolute filepath

        Returns:
            bool: True to keep this file in output directory
                False to remove it
        """
        if file.endswith('__init__.py'):
            return True
        return False

    def generate(self, modules=None, gitadd=None):
        """
        Generate all assets

        Args:
            modules (list[str] | set[str] | str): To generate given modules only
            gitadd (GitAdd): Input a GitAdd object to track the generated files
        """
        if modules is None:
            logger.info('Assets generate')
        else:
            if isinstance(modules, str):
                modules = {modules, }
            if not isinstance(modules, set):
                modules = set(modules)
            logger.info(f'Assets generate, modules={modules}')

        # build assets structure
        cached_property.pop(self, 'assets')
        _ = self.assets
        # read all images
        self.assets.load(modules)
        # populate
        self.populate()

        # all output folders
        folders = set()
        # all output files
        keep = set()

        # iter modules
        for module in self.assets:
            # record output
            file = self.get_output_file(module.module)
            keep.add(file)
            folders.add(file.uppath())

            if modules is not None:
                if module.module not in modules:
                    continue
            # generate code
            gen = CodeGen()
            self.gen_module(gen, module)
            # write
            write = gen.write(file, gitadd=gitadd, skip_same=True)
            if write:
                logger.info(f'Write file {file}')
        # iter input modules, to record empty asset folders
        if modules is None:
            modules = list(self.assets.dict_module)
        for module in modules:
            file = self.get_output_file(module)
            if file not in keep:
                folders.add(file.uppath())

        # remove old files in output directory
        for folder in folders:
            for file in folder.iter_files(ext='.py', recursive=False):
                if file in keep:
                    continue
                if self.is_keep_file(file):
                    continue
                # remove file
                logger.info(f'Remove file: {file}')
                atomic_remove(file)
                if gitadd:
                    gitadd.stage_add(file)
            # remove empty folder
            if folder.is_empty_folder(ignore_pycache=True):
                logger.info(f'Remove empty folder: {folder}')
                folder.folder_rmtree()

        # cleanup
        cached_property.pop(self, 'assets')

    def file_to_module(self, file):
        # /assets/share/combat/interact/xxx.png -> combat/interact
        path = uppath(file)
        path = subpath(path, self.root.joinpath(Const.ASSETS_PATH))
        path = path.replace('\\', '/')
        # AssetImage.module is relative to the language folder, so is a module
        # name, the language folder must be stripped to match
        for lang in Const.ASSETS_LANG:
            lang = f'{lang}/'
            if path.startswith(lang):
                path = removeprefix(path, lang)
                break
        return path

    def generate_on_change(self, events: "list[WatchEvent]", gitadd=None):
        """
        Args:
            gitadd (GitAdd): Input a GitAdd object to track the generated files
        """
        self.patch_const()

        modules = set()
        for event in events:
            # must be an asset
            file = event.path
            if not self.is_assets_file(file):
                continue
            # try to find which module it belongs to
            # /assets/share/combat/interact -> combat/interact
            module = self.file_to_module(file)
            modules.add(module)

        if not modules:
            return

        self.generate(modules, gitadd=gitadd)

    def image_fixup(self, event: "WatchEvent"):
        """
        Returns:
            bool: If file changed
        """
        file = event.path
        # fixup png only
        if not file.endswith('.png'):
            return False
        # must be an asset
        if not self.is_assets_file(file):
            return False
        # fixup
        if image_fixup(file, need_crop=True):
            logger.info(f'Fixup image: {file}')
            return True
        else:
            return False

    def watch_files(self, interval=2):
        """
        Watch files and generate on change

        Args:
            interval (float): Seconds to sleep after each poll
        """
        events = [event for event in self.watcher.update() if event.type == 'F']
        if events:
            with GitAdd(self.root) as gitadd:
                for event in events:
                    logger.info(event)
                    if self.is_assets_file(event.path):
                        gitadd.stage_add(event.path)
                    if self.image_fixup(event):
                        self.watcher.mark_modified(event.path)
                self.generate_on_change(events, gitadd=gitadd)
        time.sleep(interval)
