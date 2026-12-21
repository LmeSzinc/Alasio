"""
Generator for the GUI entry of a mod: ``{root}/gui.py``.

The entry is the same for every mod: it starts the supervisor of the library,
which runs the backend and the workers. The content lives in the template
``gui.py`` next to this module, shipped with the package, and is written
into the entry of the mod verbatim.

A mod that does not ship the entry is left alone. Nothing is written when the
file already holds the template.
"""

from alasio.config_dev.gen.gen_cross import CrossNavGenerator
from alasio.ext.cache import cached_property
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_text, atomic_write
from alasio.logger import logger

# Template of the GUI entry, shipped inside the package so an installed library
# carries it next to this generator
GUI_TEMPLATE_FILE = PathStr.new(__file__).with_name('gui.py')


class GenGui(CrossNavGenerator):
    """Generator for {root}/gui.py."""

    @cached_property
    def gui_file(self):
        """
        Returns:
            PathStr: {root}/gui.py
        """
        return self.root.joinpath('gui.py')

    def generate_gui_file(self, gitadd=None):
        """
        Update {root}/gui.py with the content of the template, when it exists.

        The entry is not created for a mod that has none. Nothing is written
        when the file already holds the template.

        Args:
            gitadd (GitAdd | None): Stage the file when it changed. Defaults to
                None, the file is only written

        Returns:
            bool: if write
        """
        file = self.gui_file
        try:
            current = atomic_read_text(file)
        except FileNotFoundError:
            # a mod without the entry stays without one
            return False
        except UnicodeDecodeError:
            # a file of another encoding is not a text this generator wrote
            current = None
        text = atomic_read_text(GUI_TEMPLATE_FILE)
        if current == text:
            return False
        atomic_write(file, text)
        logger.info(f'Write file {file}')
        if gitadd:
            gitadd.stage_add(file)
        return True
