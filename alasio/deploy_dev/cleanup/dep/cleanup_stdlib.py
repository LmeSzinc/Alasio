"""
The cleanup rules of the python standard library the toolkit bundles.

The bundled python is the runtime of the toolkit: its standard library is
never used as a development environment, and the release ships it to run the
webapp backend, not to build distributions or to edit code. The rules below
take out what no runtime of a release reads:

- ensurepip and venv: the bootstrap of a virtual environment. A release is the
  python it ships, no environment is created inside it
- turtledemo: the demo application of tkinter
- the test suites of the standard library modules
- the documentation of the IDLE editor
- the demos, the logo images and the license text of the tk and tix runtimes

The layout of the standard library changes with the python version (lib2to3 is
gone since 3.13, distutils since 3.12, the tcl runtime is not built at all for
3.14 of python-build-standalone), and that build ships without the test
suites of the modules already: the removal of a path the version does not ship
is a no-op, and no rule requires such a path.

The standard library has no distribution name and no version of its own (it is
the python the toolkit runs), so these rules are not registered by
alasio.deploy_dev.cleanup.registry: the release cleanup calls them directly.

Usage:
    from alasio.deploy_dev.cleanup import FolderRoot
    from alasio.deploy_dev.cleanup.dep.cleanup_stdlib import cleanup_python_lib

    root = FolderRoot(toolkit / 'Lib')
    cleanup_python_lib(root.path, '3.13')
    root.removed
"""


def cleanup_python_lib(root, version):
    """
    Remove the parts of the bundled standard library a runtime never reads.

    Args:
        root (CleanupPath): Root of the standard library, e.g. toolkit/Lib on
            Windows or toolkit/lib/pythonX.Y on POSIX
        version (str): Version of the bundled python, e.g. '3.13'. A file the
            version does not ship is a no-op, a rule that names one is only
            written for the path of a layout that still has it
    """
    # ensurepip ships the wheels of pip and setuptools: it builds the pip of an
    # installation that has none. The release ships what its dependencies are,
    # nothing installs into the toolkit
    (root / 'ensurepip').folder_rmtree()
    # venv builds a virtual environment: the toolkit is one python of its own
    (root / 'venv').folder_rmtree()
    # turtledemo is a demo application of tkinter, nothing imports it
    (root / 'turtledemo').folder_rmtree()

    # The test suites of the standard library modules. Only the folders named
    # test / tests are removed: folders and modules named `testing` are kept,
    # several libraries import them from their runtime code
    for path in (
        'ctypes/test',
        'distutils/test',
        'distutils/tests',
        'lib2to3/tests',
        'sqlite3/test',
        'tkinter/test',
        'unittest/test',
    ):
        (root / path).folder_rmtree()

    # IDLE is a GUI editor: it is only started by a user of the bundled python,
    # the release runs the python as the backend of the webapp
    (root / 'idlelib/idle_test').folder_rmtree()
    # The documentation of the editor: the About dialog and the help window of
    # IDLE are the only readers of them
    for name in (
        'ChangeLog',
        'CREDITS.txt',
        'HISTORY.txt',
        'NEWS.txt',
        'NEWS2x.txt',
        'README.txt',
        'TODO.txt',
        'extend.txt',
        'help.html',
        'Icons/README.txt',
    ):
        (root / f'idlelib/{name}').file_remove()

    # os.py names the root of the standard library: a rule pointed at another
    # folder removes nothing and has to say so
    (root / 'os.py').must_exist()


def cleanup_tcl(root, version):
    """
    Remove the parts of the bundled tcl runtime a toolkit never loads.

    Args:
        root (CleanupPath): Root of the tcl runtime, toolkit/tcl on Windows
            and toolkit/lib on POSIX, see the release cleanup
        version (str): Version of the bundled python, e.g. '3.13'. A python
            built without tk has no tcl folder: every removal is a no-op
    """
    # Demo applications of tk and tix: standalone scripts that nothing in the
    # runtime sources loads
    (root / 'tk8.6/demos').folder_rmtree()
    (root / 'tix8.4.3/demos').folder_rmtree()
    # License terms of the demo images: only referenced by the
    # "See the file license.terms" comments of the tcl scripts
    (root / 'tk8.6/license.terms').file_remove()
    # The tk logo images: the demos draw them, every image of the runtime
    # widgets is created from the inline -data of icons.tcl / msgbox.tcl /
    # tkfbox.tcl, the bitmaps of tix live in tix8.4.3/bitmaps instead of here
    (root / 'tk8.6/images').folder_rmtree()
