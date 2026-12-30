import argparse
import os

from alasio.config.entry.mod_entry import ModEntry
from alasio.deploy.simple_pip.python_probe import probe_python
from alasio.deploy_dev.cleanup import FolderRoot, cleanup_all
from alasio.deploy_dev.cleanup.dep.cleanup_stdlib import cleanup_python_lib, cleanup_tcl
from alasio.deploy_dev.cleanup.generic import cleanup_generic
from alasio.deploy_dev.release.cleanup_launcher import cleanup_python_launchers
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import atomic_read_bytes, file_remove, folder_rmtree, folder_rmtree_empty
from alasio.ext.path.iter import iter_files, iter_folders


def rmtree(path):
    """
    Remove a directory
    """
    if folder_rmtree(path):
        print(f'rmtree {path}')


def rm(path):
    """
    Remove a file
    """
    if file_remove(path):
        print(f'remove {path}')


def cleanup_pycache(root):
    """
    Remove all __pycache__ directory
    """
    print(f'Cleanup pycache: {root}')
    for path in iter_folders(root, recursive=True):
        if path.endswith('__pycache__'):
            rmtree(path)


def cleanup_pdb(root: PathStr):
    """
    Remove program database files of the bundled python and its DLLs

    Debug symbols are only read by a debugger, the interpreter never loads them.

    Args:
        root: path to the release folder
    """
    print(f'Cleanup pdb: {root}')
    for file in iter_files(root, ext='.pdb', recursive=True):
        rm(file)


def probe_python_version(toolkit: PathStr):
    """
    Read the version of the bundled python with the python probe

    The interpreter of the toolkit is started once with the probe program of
    SimplePip, the same probe that answers the site-packages and the platform
    of an interpreter. An incomplete toolkit without the interpreter yields an
    empty version: the standard library rules have no version branches yet.

    Args:
        toolkit: path to the toolkit folder of the release

    Returns:
        str: Version of the bundled python, e.g. '3.13', empty when the
            toolkit holds no python executable
    """
    for name in ('python.exe', 'python'):
        executable = toolkit / name
        if executable.exists():
            info = probe_python(str(executable))
            return '.'.join(str(part) for part in info['version_info'])
    return ''


def cleanup_python_packages(root: PathStr):
    """
    Cleanup python site-packages

    Args:
        root: Path to python/Lib/site-packages

    Returns:
        FolderRoot: The cleanup root, its missing lists the required files the
            rules did not find
    """
    print(f'Cleanup python/Lib/site-packages: {root}')
    cleaner = FolderRoot(root)
    cleanup_all(cleaner)
    return cleaner


def report_missing(missing):
    """
    Report the files a cleanup rule requires but the release does not hold

    Args:
        missing (Iterable[str]): Paths declared with must_exist() that are not
            in the tree, e.g. the missing list of the cleaner of site-packages
    """
    if missing:
        print('=' * 72)
        print('MISSING files that are imported at runtime, the release may fail:')
        for path in missing:
            print(f'MISSING {path}')
        print('=' * 72)


def cleanup_empty_folders(root: PathStr):
    """
    Remove folders that were emptied after their files were removed

    Args:
        root: path to the folder tree to clean
    """
    print(f'Cleanup empty folders: {root}')
    # iter_folders() yields a folder before its subfolders, iterate in reverse
    # so a subfolder is removed before its parent is checked
    for path in reversed(list(iter_folders(root, recursive=True))):
        if folder_rmtree_empty(path):
            print(f'rmdir {path}')


def find_test_file(root: PathStr):
    for file in root.iter_files(ext='.py', recursive=True):
        path = file.subpath(root).replace('\\', '/')
        content = atomic_read_bytes(file)
        # must startswith \n to ignore `try: import`
        if b'\nimport unittest' in content:
            print(f'import unittest: {path}')
            print(f"rm(root / '{path}')")
            continue
        if b'\nfrom unittest' in content:
            print(f'from unittest: {path}')
            print(f"rm(root / '{path}')")
            continue
        if b'\nimport pytest' in content:
            print(f'import pytest: {path}')
            print(f"rm(root / '{path}')")
            continue
        if b'\nfrom pytest' in content:
            print(f'from pytest: {path}')
            print(f"rm(root / '{path}')")
            continue


def cleanup_electron_locales(root: PathStr, gui_language=None):
    """
    Keep the locale packs of the GUI languages, remove the others

    Chromium resolves the application locale against the packs that ship, and
    the display language of the webapp follows that value, so removing the
    pack of a supported language silently degrades it to en-US.

    Args:
        root: path to the electron folder
        gui_language (dict[str, None]): Languages of the GUI to keep, the tags
            of the frontend, e.g. 'zh-CN' and 'ja-JP'. Defaults to None, the
            languages of the library
    """
    if gui_language is None:
        gui_language = ModEntry.alasio.gui_language
    locales = root.joinpath('locales')
    try:
        names = os.listdir(locales)
    except (FileNotFoundError, NotADirectoryError):
        # No electron build at this path: a release that ships the shell only
        # at its root has no toolkit/WebApp, nothing is kept and nothing is
        # missing
        return
    # Chromium names a pack after the locale it holds, and a language that is
    # translated as a whole carries no region: 'ja-JP' ships as 'ja.pak' and
    # 'es-ES' as 'es.pak', while 'zh-CN' and 'en-US' keep the region because
    # they have siblings. A tag keeps the exact pack when the build has one
    # and the pack of its language otherwise.
    paks = {name.lower(): locales / name for name in names if name.endswith('.pak')}
    keep = set()
    missing = []
    for lang in gui_language:
        for name in (f'{lang}.pak', f'{lang.partition("-")[0]}.pak'):
            file = paks.get(name.lower())
            if file:
                keep.add(file.name)
                break
        else:
            missing.append(lang)
    if missing:
        # A language the build cannot serve degrades to en-US at runtime, the
        # release folder is broken and the reason is reported
        print(f'MISSING locale pack of {", ".join(missing)} in {locales}')
    for file in paks.values():
        if file.name not in keep:
            rm(file)


def cleanup_electron(root: PathStr, gui_language=None):
    """
    Cleanup electron build, keeping the locale packs of the GUI languages

    Args:
        root: path to the electron folder
        gui_language (dict[str, None]): Languages of the GUI to keep. Defaults
            to None, the languages of the library
    """
    rm(root / 'LICENSE.electron.txt')
    rm(root / 'LICENSES.chromium.html')
    cleanup_electron_locales(root, gui_language)


def find_toolkit_paths(root: PathStr):
    """
    Find the standard library and site-packages of the bundled toolkit

    The toolkit layout differs between the platforms:
    - Windows: toolkit/Lib, site-packages at toolkit/Lib/site-packages
    - POSIX: toolkit/lib/pythonX.Y, site-packages at
      toolkit/lib/pythonX.Y/site-packages

    Args:
        root: path to the release folder

    Returns:
        tuple[PathStr, PathStr]: The standard library folder and the
            site-packages folder, both inside the toolkit. Falls back to the
            Windows layout when no toolkit is found, so the cleanup functions
            that depend on them have nothing to remove.
    """
    toolkit = root / 'toolkit'
    lib = toolkit / 'Lib'
    if (lib / 'os.py').exists():
        return lib, lib / 'site-packages'
    for path in iter_folders(toolkit / 'lib', recursive=False):
        path = PathStr.new(path)
        if path.name.startswith('python') and (path / 'os.py').exists():
            return path, path / 'site-packages'
    return lib, lib / 'site-packages'


def cleanup(root: str):
    root = PathStr.new(root)
    toolkit = root / 'toolkit'

    # python
    cleanup_pycache(root)
    cleanup_pdb(root)
    lib, site_packages = find_toolkit_paths(root)
    python_version = probe_python_version(toolkit)
    print(f'Cleanup python/Lib: {lib}')
    cleanup_python_lib(FolderRoot(lib).path, python_version)
    # The tcl runtime lives in toolkit/tcl on Windows and in toolkit/lib on
    # POSIX; the other layout does not exist and is skipped
    tcl_root = toolkit / 'tcl'
    if not tcl_root.exists():
        tcl_root = toolkit / 'lib'
    if tcl_root.exists():
        print(f'Cleanup python/tcl: {tcl_root}')
        cleanup_tcl(FolderRoot(tcl_root).path, python_version)
    cleaner = cleanup_python_packages(site_packages)
    cleanup_python_launchers(root, site_packages)
    # The standard library ships documentation too, e.g. the CREDITS.txt and
    # the NEWS.txt of idlelib, the README of distutils
    cleanup_generic(FolderRoot(lib).path)
    cleanup_empty_folders(site_packages)
    # find_test_file(site_packages)

    # electron
    # macOS keeps the shell in Alasio.app and its Electron files (the license
    # texts) in Contents/Resources; Windows and Linux have them at the root
    bundle_resources = root / 'Alasio.app/Contents/Resources'
    if bundle_resources.exists():
        cleanup_electron(bundle_resources)
    cleanup_electron(root)
    cleanup_electron(toolkit / 'WebApp')

    # verify
    report_missing(cleaner.missing)


def main(argv=None):
    """
    Command line entry of the release cleanup

    Args:
        argv (list[str]): Command line arguments. Defaults to None,
            sys.argv[1:]
    """
    parser = argparse.ArgumentParser(
        description='Cleanup a release folder before packing it into an archive',
    )
    parser.add_argument(
        '--root',
        required=True,
        help='path to the release folder',
    )
    args = parser.parse_args(argv)
    cleanup(args.root)


if __name__ == '__main__':
    main()
