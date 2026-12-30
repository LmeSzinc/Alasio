"""
Generator for the git rules of the collection folder of a mod: the generated
blocks of `<root>/<path_collection>/.gitignore` and `.gitattributes`.

The rules live inside the collection folder, so they follow whatever the mod
declares as `path_collection` and wherever the mod sits in the repository. Both
files carry a block of generated lines delimited by comment markers: the
generator replaces the block and leaves the rules a mod adds outside of it
untouched, see merge().

The library is not a mod and has no collection folder, so it is skipped. A mod
that has no collection folder yet (no screenshot added) is left alone too: the
folder is not created for the rules.

The writes are skipped when the content is already the one to write, like the
other generators: running the generation twice touches no file.

Usage:
    from alasio.config_dev.gen.gen_collection_git import GenCollectionGit

    GenCollectionGit(entry).generate_collection_git()
"""

from alasio.config.entry.mod_entry import MOD_CONFIG
from alasio.config_dev.gen.gen_cross import CrossNavGenerator
from alasio.ext.cache import cached_property
from alasio.ext.path.atomic import atomic_read_text, atomic_write
from alasio.logger import logger

# Names of the two rule files of a collection folder
GITIGNORE_NAME = '.gitignore'
GITATTRIBUTES_NAME = '.gitattributes'

# Marker lines of the generated block. The block sits at the top of the file
# because the later rules of .gitignore and .gitattributes take precedence.
BEGIN_LINE = '# >>> alasio collection: generated block, do not edit >>>'
END_LINE = '# <<< alasio collection <<<'

# Extensions of the image files of a collection folder, the set
# `alasio.collection.sync.image` handles. Sources and generated WebP files are
# both kept out of git, the manifests are the only files committed.
IMAGE_EXTENSIONS = ('webp', 'png', 'jpg', 'jpeg', 'gif', 'bmp', 'tif', 'tiff')


def _ignore_pattern(extension):
    """
    Build the gitignore pattern of an image extension covering both cases.

    Git matches the ignore patterns case sensitively on Linux and Mac, where a
    `*.png` rule does not cover `A.PNG`: every letter is spelled as a character
    class of its lower and upper case instead.

    Args:
        extension (str): Extension without the leading dot

    Returns:
        str: Pattern matching the extension in any case, e.g. `*.[pP][nN][gG]`
    """
    return '*.' + ''.join(f'[{char.lower()}{char.upper()}]' for char in extension)


# Image files are never committed
GITIGNORE_BODY = ''.join(f'{_ignore_pattern(extension)}\n' for extension in IMAGE_EXTENSIONS)
# The manifests are merged by git without conflicts and always use LF endings
GITATTRIBUTES_BODY = 'manifest.tsv merge=union text eol=lf\n'


def render(body):
    """
    Wrap the generated lines with the marker lines.

    Args:
        body (str): Generated lines, each terminated by LF

    Returns:
        str: The generated block, LF terminated
    """
    return f'{BEGIN_LINE}\n{body}{END_LINE}\n'


def merge(text, body, file=None):
    """
    Merge the generated block into the text of a rule file.

    The rules outside of the block are kept: a file without a block gets the
    block on top followed by a blank line and its own content, a file with a
    block gets the block replaced in place. A file whose markers are broken
    (only one of the two lines, a line twice, the end before the begin) is
    reported and left as it is.

    Args:
        text (str | None): Content of the file, None when the file does not
            exist yet
        body (str): Generated lines, each terminated by LF
        file (PathStr | str | None): Path the text was read from, named in the
            error report. Defaults to None

    Returns:
        str | None: New content of the file, or None when the markers of the
            file are broken and the file must not be written
    """
    block = render(body)
    if not text:
        return block
    lines = text.splitlines(keepends=True)
    begins = [index for index, line in enumerate(lines) if line.rstrip('\r\n') == BEGIN_LINE]
    ends = [index for index, line in enumerate(lines) if line.rstrip('\r\n') == END_LINE]
    if not begins and not ends:
        return f'{block}\n{text}'
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        where = f' in "{file}"' if file else ''
        logger.error(
            f'Broken generated block of the collection git rules{where}, expected one '
            f'"{BEGIN_LINE}" followed by one "{END_LINE}", the file is left as it is'
        )
        return None
    return ''.join(lines[:begins[0]]) + block + ''.join(lines[ends[0] + 1:])


class GenCollectionGit(CrossNavGenerator):
    """Generator for {collection}/.gitignore and {collection}/.gitattributes."""

    @cached_property
    def collection_folder(self):
        """
        Returns:
            PathStr: {root}/{path_collection}, the collection folder of the mod
        """
        return self.root.joinpath(self.entry.path_collection)

    def generate_collection_git(self, gitadd=None):
        """
        Update the git rules of the collection folder of the mod.

        The rules are written for a mod only: the library is not a mod and has
        no collection folder. A mod without a collection folder is left alone,
        the folder is not created.

        Args:
            gitadd (GitAdd | None): Stage the files that changed. Defaults to
                None, the files are only written

        Returns:
            bool: if any file was written
        """
        if self.entry.path_config != MOD_CONFIG:
            return False
        folder = self.collection_folder
        if not folder.isdir():
            return False
        written = self.write_rule(folder.joinpath(GITIGNORE_NAME), GITIGNORE_BODY, gitadd=gitadd)
        attributes = self.write_rule(
            folder.joinpath(GITATTRIBUTES_NAME), GITATTRIBUTES_BODY, gitadd=gitadd)
        return attributes or written

    def write_rule(self, file, body, gitadd=None):
        """
        Merge the generated block of the rules into one file and write it.

        A file whose generated block markers are broken is reported by merge()
        and left as it is.

        Args:
            file (PathStr): Absolute path of the rule file
            body (str): Generated lines of the block, see GITIGNORE_BODY and
                GITATTRIBUTES_BODY
            gitadd (GitAdd | None): Stage the file when it changed. Defaults to
                None, the file is only written

        Returns:
            bool: if write
        """
        try:
            current = atomic_read_text(file)
        except FileNotFoundError:
            current = None
        except UnicodeDecodeError:
            # a file of another encoding is not a text this generator wrote
            logger.warning(f'Skip {file}, not a UTF-8 text')
            return False
        text = merge(current, body, file=file)
        if text is None or text == current:
            return False
        atomic_write(file, text)
        logger.info(f'Write file {file}')
        if gitadd:
            gitadd.stage_add(file)
        return True
