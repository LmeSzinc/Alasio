"""
The cleanup rules of the Windows COM and Win32 API binding library.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('pywin32')
def cleanup_pywin32(root, version):
    """
    Remove the tests, demos and documentation of pywin32, keep the packages.

    Tested versions: 228 ~ 312

    - 228 ~ 312 `adodbapi/examples`, `adodbapi/test`, `isapi/doc`,
      `isapi/samples`, `isapi/test`, `pythonwin/pywin/Demos`, `win32/Demos`,
      `win32/test`, `win32com/HTML`, `win32com/demos`, `win32com/test` and the
      demo and test folders of `win32comext` ship, no module imports them
    - 228 ~ 311 `win32comext/axscript/Demos` and `win32comext/ifilter/demo`
      ship, 312 renames both to the lowercase `demos`
    - 228 ~ 312 `PyWin32.chm` ships in 12 of the 14 releases, absent in 307
      and 308
    - the paths `win32comext/axcontrol/demos`, `win32comext/axdebug/Test` and
      `win32comext/ifilter/test` of older releases are removed too, none of
      the scanned wheels ships them
    - 228 ~ 312 `*.h` headers and `*.lib` import libraries ship, candidates
      not enabled
    - 228 ~ 312 the license and readme files are removed by the generic
      document rule

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of pywin32, e.g. '301'
    """
    # The compiled help file at the root of site-packages, documentation only
    (root / 'PyWin32.chm').file_remove()
    # The ADO database examples and tests, run by hand only
    (root / 'adodbapi/examples').folder_rmtree()
    (root / 'adodbapi/test').folder_rmtree()
    # The ISAPI documentation, samples and tests, run by hand only
    (root / 'isapi/doc').folder_rmtree()
    (root / 'isapi/samples').folder_rmtree()
    (root / 'isapi/test').folder_rmtree()
    # The Pythonwin demos, run by hand only
    (root / 'pythonwin/pywin/Demos').folder_rmtree()
    # The win32 demos and tests, run by hand only
    (root / 'win32/Demos').folder_rmtree()
    (root / 'win32/test').folder_rmtree()
    # The COM documentation, demos and tests, never imported by win32com
    (root / 'win32com/HTML').folder_rmtree()
    (root / 'win32com/demos').folder_rmtree()
    (root / 'win32com/test').folder_rmtree()
    # The demos and tests of the COM extensions, run by hand only
    (root / 'win32comext/adsi/demos').folder_rmtree()
    (root / 'win32comext/authorization/demos').folder_rmtree()
    (root / 'win32comext/axcontrol/demos').folder_rmtree()
    (root / 'win32comext/axdebug/Test').folder_rmtree()
    # Both spellings of the axscript and ifilter folders: the wheel renames
    # them to the lowercase demos in 312
    (root / 'win32comext/axscript/Demos').folder_rmtree()
    (root / 'win32comext/axscript/demos').folder_rmtree()
    (root / 'win32comext/axscript/test').folder_rmtree()
    (root / 'win32comext/bits/test').folder_rmtree()
    (root / 'win32comext/directsound/test').folder_rmtree()
    (root / 'win32comext/ifilter/demo').folder_rmtree()
    (root / 'win32comext/ifilter/demos').folder_rmtree()
    (root / 'win32comext/ifilter/test').folder_rmtree()
    (root / 'win32comext/mapi/demos').folder_rmtree()
    (root / 'win32comext/propsys/test').folder_rmtree()
    (root / 'win32comext/shell/demos').folder_rmtree()
    (root / 'win32comext/shell/test').folder_rmtree()
    (root / 'win32comext/taskscheduler/test').folder_rmtree()
    # The anchors: the packages and the COM module of the runtime
    (root / 'adodbapi/__init__.py').must_exist()
    (root / 'isapi/__init__.py').must_exist()
    (root / 'pythoncom.py').must_exist()
    (root / 'pythonwin/pywin/__init__.py').must_exist()
    (root / 'win32com/__init__.py').must_exist()
