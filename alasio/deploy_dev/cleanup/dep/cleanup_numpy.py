"""
The cleanup rules of the numeric, scientific and imaging libraries.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('matplotlib')
def cleanup_matplotlib(root, version):
    """
    Remove the test suites and sample data of matplotlib, keep the runtime.

    Tested versions: 2.2.5 ~ 3.11.2

    - 2.2.5 ~ 3.11.2 `matplotlib/mpl-data/sample_data` ships (15 ~ 20 files),
      only read by `cbook.get_sample_data()` when a caller asks for it
    - 2.2.5 ~ 3.1.3 no `matplotlib/tests` in the wheel
    - 3.2.0 ~ 3.6.3 `matplotlib/tests` and `mpl_toolkits/tests` ship
    - 3.7.0 ~ 3.11.2 the tests of the toolkits move to
      `mpl_toolkits/axes_grid1/tests`, `mpl_toolkits/axisartist/tests` and
      `mpl_toolkits/mplot3d/tests`
    - 3.8.0rc1 ~ 3.11.2 `*.pyi` stubs ship, candidates not enabled
    - 2.2.5 ~ 3.11.2 `matplotlib/testing/conftest.py` ships, a pytest plugin
      loaded by pytest only, removed with the test suite

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of matplotlib, e.g. '3.4.3'
    """
    # The test suite of matplotlib, not imported by the package
    (root / 'matplotlib/tests').folder_rmtree()
    # The tests of the toolkits before they move below the toolkits (3.7.0)
    (root / 'mpl_toolkits/tests').folder_rmtree()
    # The tests of the toolkit packages since 3.7.0, never imported at runtime
    (root / 'mpl_toolkits/axes_grid1/tests').folder_rmtree()
    (root / 'mpl_toolkits/axisartist/tests').folder_rmtree()
    (root / 'mpl_toolkits/mplot3d/tests').folder_rmtree()
    # Sample data of the documentation and examples: only
    # `cbook.get_sample_data()` reads it, on an explicit call
    (root / 'matplotlib/mpl-data/sample_data').folder_rmtree()
    # The pytest plugin of matplotlib/testing, loaded by pytest only and
    # imported by no module of the package
    (root / 'matplotlib/testing/conftest.py').file_remove()
    # The anchors: the package itself and the testing helpers of the runtime
    (root / 'matplotlib/__init__.py').must_exist()
    (root / 'matplotlib/testing/__init__.py').must_exist()


@cleanup_rule('mpmath')
def cleanup_mpmath(root, version):
    """
    Remove the test suite of mpmath, keep the arbitrary precision library.

    Tested versions: 1.2.1 ~ 1.5.0a2

    - 1.2.1 ~ 1.5.0a2 `mpmath/tests` ships, not imported by the package

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of mpmath, e.g. '1.3.0'
    """
    # The test suite of mpmath, not imported by the package
    (root / 'mpmath/tests').folder_rmtree()
    # The anchor: the package of mpmath
    (root / 'mpmath/__init__.py').must_exist()


@cleanup_rule('numpy')
def cleanup_numpy(root, version):
    """
    Remove the tests and the documentation modules of numpy, keep the runtime.

    Tested versions: 1.16.6 ~ 2.6.0rc1

    - 1.16.6 ~ 2.6.0rc1 `numpy/tests` and `numpy/*/tests` ship, including
      `numpy/testing/tests` of the kept testing helpers
    - 1.16.6 ~ 2.6.0rc1 `numpy/conftest.py` and `numpy/doc` ship
    - 1.23.0 ~ 2.0.2 `numpy/_pyinstaller/test_pyinstaller.py` ships; since
      2.1.0 the tests move to `numpy/_pyinstaller/tests`
    - 2.0.0 the layout moves `numpy/core` to `numpy/_core`, the walk over the
      subpackages of numpy covers both
    - 1.20.0 ~ 2.6.0 `*.pyi` stubs ship, candidates not enabled
    - 1.16.6 ~ 2.6.0rc1 C sources and headers, `*.lib`, `*.pxd` and `*.pyx`
      ship, candidates not enabled

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of numpy, e.g. '1.24.3'
    """
    # The tests of the top level package
    (root / 'numpy/tests').folder_rmtree()
    # The tests of every subpackage, e.g. numpy/core/tests and
    # numpy/testing/tests: numpy/testing stays, numpy/__init__.py imports it
    for path in (root / 'numpy').iter_folders(recursive=False):
        (path / 'tests').folder_rmtree()
    # The pytest configuration of the source checkout
    (root / 'numpy/conftest.py').file_remove()
    # The documentation of numpy shipped as python modules
    (root / 'numpy/doc').folder_rmtree()
    # The test launcher of the older layout, before the tests move into
    # numpy/_pyinstaller/tests
    (root / 'numpy/_pyinstaller/test_pyinstaller.py').file_remove()
    # The anchors: the package, the testing helpers numpy/__init__.py imports
    # (`from .testing import Tester`) and their private utilities
    (root / 'numpy/__init__.py').must_exist()
    (root / 'numpy/testing/__init__.py').must_exist()
    (root / 'numpy/testing/_private/utils.py').must_exist()


@cleanup_rule('opencv-python', 'opencv-python-headless')
def cleanup_opencv(root, version):
    """
    Remove the cascade data of OpenCV, keep the package importable.

    `opencv-python` and `opencv-python-headless` both install the `cv2`
    package: the rule is registered under both names and cleans them alike.

    Tested versions: opencv-python 3.4.9.31 ~ 5.1.0.95 and
    opencv-python-headless 3.4.9.33 ~ 5.1.0.95

    - 3.4.9.31 ~ 4.14.0.94 `cv2/data` ships the haarcascade xml files for
      `cv2.CascadeClassifier`, not read at import time
    - 5.0.0.93 ~ 5.1.0.95 the wheel ships `cv2/data/__init__.py` only
    - 4.8.0.74 ~ 5.1.0.95 `*.pyi` stubs ship, candidates not enabled

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of opencv-python, e.g. '4.5.3.56'
    """
    # The cascade xml files of cv2/data: `cv2.CascadeClassifier` reads them
    # only when a classifier is created, importing cv2 never opens them.
    # `cv2/data/__init__.py` stays: `cv2/__init__.py` does
    # `from .data import *`
    for path in (root / 'cv2/data').iter_files(recursive=True):
        if path.name == '__init__.py':
            continue
        path.file_remove()
    # The anchors: the package and the data package it star-imports
    (root / 'cv2/__init__.py').must_exist()
    (root / 'cv2/data/__init__.py').must_exist()


@cleanup_rule('scipy')
def cleanup_scipy(root, version):
    """
    Remove the tests, build documents and demo data of scipy, keep the runtime.

    Tested versions: 1.2.3 ~ 2.0.0rc1

    - 1.2.3 ~ 2.0.0rc1 `scipy/**/tests` ship, the recursive walk covers every
      nested package; the development script
      `scipy/special/_precompute/hyp2f1_data.py` imports a test helper in
      2.0.0rc1, it is never imported by the package
    - 1.2.3 ~ 2.0.0rc1 `scipy/conftest.py` ships
    - 1.2.3 ~ 1.14.1 `scipy/misc/face.dat` ships, the demo image read by the
      deprecated `scipy.misc.face()`
    - 1.2.3 ~ 1.9.1 `scipy/linalg/src/id_dist/doc`, `scipy/HACKING.rst.txt`
      and `scipy/INSTALL.rst.txt` ship
    - 1.2.3 ~ 1.5.4 `scipy/THANKS.txt` ships
    - 1.5.0 ~ 2.0.0rc1 `*.pyi` stubs ship; C, C++ and Cython sources and
      headers, and `*.lib` in 2.0.0rc1, candidates not enabled

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of scipy, e.g. '1.10.1'
    """
    package = root / 'scipy'
    # The tests of the top level package, none of the scanned wheels has it
    (package / 'tests').folder_rmtree()
    # The tests of every nested package and subpackage, not imported by
    # runtime code
    for path in package.iter_folders(recursive=True):
        (path / 'tests').folder_rmtree()
    # The pytest configuration of the source checkout
    (package / 'conftest.py').file_remove()
    # The demo image read only by the deprecated `scipy.misc.face()`
    (package / 'misc/face.dat').file_remove()
    # The documentation of the ID distribution solver, only useful when
    # browsing the source
    (package / 'linalg/src/id_dist/doc').folder_rmtree()
    # The license and build notes of the source checkout
    (package / 'HACKING.rst.txt').file_remove()
    (package / 'INSTALL.rst.txt').file_remove()
    (package / 'THANKS.txt').file_remove()
    # The anchor: the package of scipy
    (package / '__init__.py').must_exist()


@cleanup_rule('shapely')
def cleanup_shapely(root, version):
    """
    Remove the tests and pytest configs of shapely, keep the library.

    Tested versions: 1.7b1 ~ 2.2.0rc1

    - 1.7b1 ~ 2.0rc1 `shapely/examples` ships, candidates not enabled
    - 1.8rc1 ~ 2.0.7 `shapely/geometry/conftest.py` ships, a pytest doctest
      config
    - 2.1.0rc1 ~ 2.2.0 `shapely/conftest.py` ships, a pytest and
      scipy-doctest config
    - 2.0a1 ~ 2.2.0rc1 `shapely/tests` and `shapely/testing.py` ship
    - 1.7b1 ~ 2.0b2 `*.c`, `*.pxi` (1.7b1 ~ 1.8.5) and `*.pyx` ship,
      2.0a1 ~ 2.2.0rc1 `*.pxd` ship, 2.2.0 ~ 2.2.0rc1 `*.lib` ship,
      candidates not enabled

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of shapely, e.g. '2.0.1'
    """
    tests = root / 'shapely/tests'
    # The testing helper ships with the tests since 2.0a1 and has to survive;
    # the 1.x wheels ship neither, so the assertion waits for the tests
    if tests.exists():
        (root / 'shapely/testing.py').must_exist()
    # The test suite of shapely, not imported by the package
    tests.folder_rmtree()
    # The pytest configuration of the source checkout, loaded by pytest only
    (root / 'shapely/conftest.py').file_remove()
    # The doctest configuration of the geometry package, loaded by pytest only
    (root / 'shapely/geometry/conftest.py').file_remove()
    # The anchor: the package of the geometry library
    (root / 'shapely/__init__.py').must_exist()


@cleanup_rule('sympy')
def cleanup_sympy(root, version):
    """
    Remove the tests, benchmarks and example inputs of sympy, keep the library.

    Tested versions: 1.5.1 ~ 1.15.0rc3

    - 1.5.1 ~ 1.15.0rc3 `sympy/**/tests` ship, the recursive walk covers the
      tests of every package and subpackage
    - 1.5.1 ~ 1.15.0rc3 `sympy/benchmarks` and `sympy/**/benchmarks` ship
    - 1.5.1 ~ 1.15.0rc3 `sympy/parsing/autolev/test-examples` and
      `sympy/conftest.py` ship
    - 1.6rc1 ~ 1.15.0rc3 `sympy/testing` ships, the runtime test runner of
      the package stays

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of sympy, e.g. '1.12'
    """
    package = root / 'sympy'
    # The tests of the top level package, none of the scanned wheels has it
    (package / 'tests').folder_rmtree()
    # The tests and benchmarks of every subpackage, not imported by runtime
    # code
    for path in package.iter_folders(recursive=True):
        (path / 'tests').folder_rmtree()
        (path / 'benchmarks').folder_rmtree()
    # The benchmarks of the package
    (package / 'benchmarks').folder_rmtree()
    # The example inputs of the autolev parser tests
    (package / 'parsing/autolev/test-examples').folder_rmtree()
    # The pytest configuration of the source checkout
    (package / 'conftest.py').file_remove()
    # The anchor: the package of sympy
    (package / '__init__.py').must_exist()


@cleanup_rule('av')
def cleanup_av(root, version):
    """
    Remove nothing of av: the wheel ships no file the runtime skips.

    Tested versions: 10.0.0 ~ 19.1.0

    - 10.0.0 the version installed in the reference releases ships as sdist
      only: no tests, docs or stubs, `*.pxd` Cython declarations ship
    - 12.0.0 ~ 19.1.0 the wheels ship `*.pyi` stubs in every release,
      `*.pxd` in 12.0.0 ~ 19.0.2, `*.c` / `*.h` in 14.2.0 ~ 19.0.2 and
      `*.pyx` in 14.2.0 ~ 16.1.0, candidates not enabled
    - 12.0.0 ~ 19.1.0 no tests or docs in the wheel
    """


@cleanup_rule('cycler')
def cleanup_cycler(root, version):
    """
    Remove nothing of cycler: the wheel ships no file the runtime skips.

    Tested versions: 0.10.0 ~ 0.12.1

    - 0.10.0 ~ 0.12.1 ships `cycler.py` or the `cycler` package only, no
      tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('kiwisolver')
def cleanup_kiwisolver(root, version):
    """
    Remove nothing of kiwisolver: the wheel ships no file the runtime skips.

    Tested versions: 1.2.0 ~ 1.5.1

    - 1.4.1 ~ 1.5.1 `*.pyi` stubs ship, candidates not enabled
    - 1.2.0 ~ 1.5.1 no tests or docs in the wheel; part of the range ships
      the single compiled extension module instead of a package folder
    """


@cleanup_rule('pillow')
def cleanup_pillow(root, version):
    """
    Remove nothing of pillow: the wheel ships no file the runtime skips.

    Tested versions: 6.2.2 ~ 13.0.0

    - 10.2.0 ~ 13.0.0 `*.pyi` stubs ship, candidates not enabled
    - 6.2.2 ~ 13.0.0 no tests, docs or C sources in the wheel
    """


@cleanup_rule('pyclipper')
def cleanup_pyclipper(root, version):
    """
    Remove nothing of pyclipper: the wheel ships no file the runtime skips.

    Tested versions: 1.2.0 ~ 1.4.0

    - 1.2.0 ~ 1.4.0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('imageio')
def cleanup_imageio(root, version):
    """
    Remove the demo resources of imageio, keep the library and its helper.

    Tested versions: 2.8.0 ~ 2.39.0

    - 2.8.0 ~ 2.29.0 `imageio/resources` ships the demo images of
      `imread('imageio:...')`, data files only, not read at import
    - 2.30.0 ~ 2.39.0 no `imageio/resources` in the wheel
    - 2.19.5 ~ 2.39.0 `*.pyi` stubs ship, candidates not enabled
    - 2.8.0 ~ 2.39.0 `imageio/testing.py` ships in every release and stays

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of imageio, e.g. '2.27.0'
    """
    # The shipped demo resources, only opened when code requests an
    # `imageio:` URI
    (root / 'imageio/resources').folder_rmtree()
    # The anchors: the package and the testing helper some code imports
    (root / 'imageio/__init__.py').must_exist()
    (root / 'imageio/testing.py').must_exist()
