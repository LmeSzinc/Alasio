"""
The cleanup rules of every distribution.

Two kinds of files are removed from the footprint of any distribution,
whatever the package they lie in: the documentation (licenses, readmes,
changelogs) and the Cython sources of the compiled extensions. None of them is
imported at runtime, and both rules read the name and the extension of the
files only: one walk over the tree decides both, a rule that walked the tree
again would read every file of a distribution twice.

Usage:
    from alasio.deploy_dev.cleanup.generic import cleanup_generic

    cleanup_generic(root)
"""

# Files with these extensions may be imported, a documentation file never
# carries one of them
KEEP_EXT = {'.py', '.pyi', '.pyd', '.dll', '.so'}

# Files with these name prefixes are licenses, readmes or changelogs, none of
# them is imported at runtime
DOC_NAME_PREFIX = (
    'license',
    'licence',
    'license-',
    'license_',
    'authors',
    'changelog',
    'copying',
    'credits',
    'description',
    'notice',
    'readme',
    'thirdparty',
)

# Sources of a compiled extension, read when the distribution is built, never
# when it runs
CYTHON_EXT = ('.pyx', '.pxd', '.pxi')


def is_doc_file(name, suffix):
    """
    Whether a file is documentation of the distribution.

    Args:
        name (str): Lowercase name of the file
        suffix (str): Lowercase extension of the file

    Returns:
        bool: True when the file is a license, a readme or a changelog: the
            name says so and the extension is none a module is imported from
    """
    if suffix in KEEP_EXT:
        return False
    return name.startswith(DOC_NAME_PREFIX)


def is_cython_source(suffix):
    """
    Whether a file is the source of a compiled extension.

    Args:
        suffix (str): Lowercase extension of the file

    Returns:
        bool: True when the file is a Cython source
    """
    return suffix in CYTHON_EXT


def cleanup_generic(root):
    """
    Run the rules that apply to every distribution on a tree.

    One walk for both rules: the documentation of a tree and its Cython
    sources are files of the same walk, a walk per rule would read the tree
    of a distribution twice.

    Args:
        root (CleanupPath): Root and tree to clean
    """
    for file in root.iter_files(recursive=True):
        suffix = file.suffix.lower()
        if is_cython_source(suffix) or is_doc_file(file.name.lower(), suffix):
            file.file_remove()
