"""
Tests for the cleanup rules of the numeric, scientific and imaging libraries
(alasio/deploy_dev/cleanup/dep/cleanup_numpy.py):

- matplotlib, mpmath, numpy, opencv-python / opencv-python-headless, scipy,
  shapely, sympy, imageio: the tests, docs and demo data go, the packages and
  the runtime testing helpers stay;
- av, cycler, kiwisolver, pillow, pyclipper: the audit found nothing to
  remove.
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_numpy import (
    cleanup_av, cleanup_cycler, cleanup_imageio, cleanup_kiwisolver, cleanup_matplotlib, cleanup_mpmath, cleanup_numpy,
    cleanup_opencv, cleanup_pillow, cleanup_pyclipper, cleanup_scipy, cleanup_shapely, cleanup_sympy
)
from alasio.testing.filesystem import fs  # noqa: F401


def make_tree(files):
    """
    Build the install tree of a wheel.

    Args:
        files (Iterable[str]): Paths relative to the root

    Returns:
        dict[str, str]: The tree, {path: content}
    """
    return {path: 'content' for path in files}


MATPLOTLIB_FILES = (
    'matplotlib/__init__.py',
    'matplotlib/cbook.py',
    'matplotlib/testing/__init__.py',
    'matplotlib/testing/decorators.py',
    'matplotlib/testing/conftest.py',
    'matplotlib/mpl-data/fonts/ttf/DejaVuSans.ttf',
    'matplotlib/mpl-data/stylelib/classic.mplstyle',
    'matplotlib/mpl-data/sample_data/grace_hopper.jpg',
    'matplotlib/mpl-data/sample_data/logo2.png',
    'matplotlib/tests/__init__.py',
    'matplotlib/tests/test_cbook.py',
    'mpl_toolkits/__init__.py',
    'mpl_toolkits/tests/test_mplot3d.py',
    'mpl_toolkits/axes_grid1/__init__.py',
    'mpl_toolkits/axes_grid1/tests/test_axes_grid1.py',
    'mpl_toolkits/axisartist/__init__.py',
    'mpl_toolkits/axisartist/tests/test_axislines.py',
    'mpl_toolkits/mplot3d/__init__.py',
    'mpl_toolkits/mplot3d/tests/test_axes3d.py',
)

MPMATH_FILES = (
    'mpmath/__init__.py',
    'mpmath/ctx_mp.py',
    'mpmath/tests/__init__.py',
    'mpmath/tests/test_basic_ops.py',
)

NUMPY_FILES = (
    'numpy/__init__.py',
    'numpy/version.py',
    'numpy/conftest.py',
    'numpy/doc/__init__.py',
    'numpy/doc/constants.py',
    'numpy/testing/__init__.py',
    'numpy/testing/_private/utils.py',
    'numpy/testing/tests/test_utils.py',
    'numpy/tests/test_public_api.py',
    'numpy/core/__init__.py',
    'numpy/core/tests/test_multiarray.py',
    'numpy/_core/__init__.py',
    'numpy/_core/tests/test_multiarray.py',
    'numpy/_pyinstaller/test_pyinstaller.py',
    'numpy/_pyinstaller/tests/test_pyinstaller.py',
    'numpy/typing/__init__.py',
    'numpy/typing/tests/test_typing.py',
)

OPENCV_FILES = (
    'cv2/__init__.py',
    'cv2/cv2.cp38-win_amd64.pyd',
    'cv2/data/__init__.py',
    'cv2/data/haarcascade_frontalface_default.xml',
    'cv2/data/haarcascade_eye.xml',
)

SCIPY_FILES = (
    'scipy/__init__.py',
    'scipy/conftest.py',
    'scipy/HACKING.rst.txt',
    'scipy/INSTALL.rst.txt',
    'scipy/THANKS.txt',
    'scipy/linalg/__init__.py',
    'scipy/linalg/tests_helper.py',
    'scipy/linalg/tests/test_linalg.py',
    'scipy/linalg/src/id_dist/doc/html/index.html',
    'scipy/sparse/linalg/_dsolve/__init__.py',
    'scipy/sparse/linalg/_dsolve/tests/test_linsolve.py',
    'scipy/misc/common.py',
    'scipy/misc/face.dat',
    'scipy/cluster/hierarchy/__init__.py',
    'scipy/cluster/hierarchy/tests/test_hierarchy.py',
    'tests/other_dist/test_other.py',
)

SHAPELY_FILES = (
    'shapely/__init__.py',
    'shapely/geometry/__init__.py',
    'shapely/geometry/conftest.py',
    'shapely/conftest.py',
    'shapely/testing.py',
    'shapely/tests/__init__.py',
    'shapely/tests/test_geometry.py',
    'shapely/tests/legacy/test_box.py',
)

SYMPY_FILES = (
    'sympy/__init__.py',
    'sympy/conftest.py',
    'sympy/core/__init__.py',
    'sympy/core/tests/test_basic.py',
    'sympy/core/benchmarks/bench_arit.py',
    'sympy/functions/combinatorial/__init__.py',
    'sympy/functions/combinatorial/tests/test_comb_numbers.py',
    'sympy/benchmarks/bench_meijerint.py',
    'sympy/parsing/autolev/__init__.py',
    'sympy/parsing/autolev/test-examples/ruletest1.py',
    'sympy/testing/__init__.py',
    'sympy/testing/tests/test_runtests.py',
    'sympy/utilities/benchmarking.py',
)

IMAGEIO_FILES = (
    'imageio/__init__.py',
    'imageio/testing.py',
    'imageio/core/__init__.py',
    'imageio/resources/shipped_resources_go_here',
    'imageio/resources/images/chelsea.png',
    'imageio/resources/images/astronaut.png',
)


class TestCleanupMatplotlib:
    """matplotlib drops its tests and sample data, the fonts and helpers stay."""

    def test_removes_the_tests_and_sample_data(self):
        tree = make_tree(MATPLOTLIB_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'matplotlib', '3.4.3')
        assert sorted(tree) == [
            'matplotlib/__init__.py',
            'matplotlib/cbook.py',
            'matplotlib/mpl-data/fonts/ttf/DejaVuSans.ttf',
            'matplotlib/mpl-data/stylelib/classic.mplstyle',
            'matplotlib/testing/__init__.py',
            'matplotlib/testing/decorators.py',
            'mpl_toolkits/__init__.py',
            'mpl_toolkits/axes_grid1/__init__.py',
            'mpl_toolkits/axisartist/__init__.py',
            'mpl_toolkits/mplot3d/__init__.py',
        ]
        assert root.missing == []

    def test_reports_the_anchors_when_missing(self):
        tree = make_tree([
            'matplotlib/mpl-data/sample_data/grace_hopper.jpg',
            'matplotlib/tests/test_cbook.py',
            'mpl_toolkits/tests/test_mplot3d.py',
            'mpl_toolkits/axes_grid1/tests/test_axes_grid1.py',
            'mpl_toolkits/axisartist/tests/test_axislines.py',
            'mpl_toolkits/mplot3d/tests/test_axes3d.py',
            'matplotlib/testing/conftest.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'matplotlib', '3.4.3')
        assert sorted(tree) == []
        assert root.missing == ['matplotlib/__init__.py', 'matplotlib/testing/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in MATPLOTLIB_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'matplotlib', '3.4.3')
        for path in ('matplotlib/tests', 'matplotlib/mpl-data/sample_data',
                     'matplotlib/testing/conftest.py',
                     'mpl_toolkits/tests', 'mpl_toolkits/axes_grid1/tests',
                     'mpl_toolkits/axisartist/tests', 'mpl_toolkits/mplot3d/tests'):
            assert not os.path.exists(f'{site}/{path}')
        for path in ('matplotlib/__init__.py', 'matplotlib/cbook.py',
                     'matplotlib/mpl-data/fonts/ttf/DejaVuSans.ttf',
                     'matplotlib/testing/__init__.py', 'mpl_toolkits/mplot3d/__init__.py'):
            assert os.path.exists(f'{site}/{path}')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('matplotlib') is cleanup_matplotlib
        assert rule_of('Matplotlib') is cleanup_matplotlib


class TestCleanupMpmath:
    """mpmath drops its tests, the library stays."""

    def test_removes_the_tests(self):
        tree = make_tree(MPMATH_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'mpmath', '1.3.0')
        assert sorted(tree) == ['mpmath/__init__.py', 'mpmath/ctx_mp.py']
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree(['mpmath/tests/test_basic_ops.py'])
        root = cleanup_distribution(TreeRoot(tree), 'mpmath', '1.3.0')
        assert sorted(tree) == []
        assert root.missing == ['mpmath/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in MPMATH_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'mpmath', '1.3.0')
        assert not os.path.exists(f'{site}/mpmath/tests')
        assert os.path.exists(f'{site}/mpmath/ctx_mp.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('mpmath') is cleanup_mpmath
        assert rule_of('MPMath') is cleanup_mpmath


class TestCleanupNumpy:
    """numpy drops its tests and docs, the testing helpers stay."""

    def test_removes_the_tests_and_docs(self):
        tree = make_tree(NUMPY_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'numpy', '1.24.3')
        assert sorted(tree) == [
            'numpy/__init__.py',
            'numpy/_core/__init__.py',
            'numpy/core/__init__.py',
            'numpy/testing/__init__.py',
            'numpy/testing/_private/utils.py',
            'numpy/typing/__init__.py',
            'numpy/version.py',
        ]
        assert root.missing == []

    def test_reports_the_anchors_when_missing(self):
        tree = make_tree([
            'numpy/conftest.py',
            'numpy/doc/__init__.py',
            'numpy/tests/test_public_api.py',
            'numpy/testing/tests/test_utils.py',
            'numpy/core/tests/test_multiarray.py',
            'numpy/_pyinstaller/test_pyinstaller.py',
            'numpy/_pyinstaller/tests/test_pyinstaller.py',
            'numpy/typing/tests/test_typing.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'numpy', '1.24.3')
        assert sorted(tree) == []
        assert root.missing == [
            'numpy/__init__.py',
            'numpy/testing/__init__.py',
            'numpy/testing/_private/utils.py',
        ]

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in NUMPY_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'numpy', '2.0.0')
        for path in ('numpy/tests', 'numpy/doc', 'numpy/core/tests', 'numpy/_core/tests',
                     'numpy/testing/tests', 'numpy/typing/tests', 'numpy/_pyinstaller/tests',
                     'numpy/_pyinstaller/test_pyinstaller.py', 'numpy/conftest.py'):
            assert not os.path.exists(f'{site}/{path}')
        for path in ('numpy/__init__.py', 'numpy/testing/__init__.py',
                     'numpy/testing/_private/utils.py', 'numpy/_core/__init__.py'):
            assert os.path.exists(f'{site}/{path}')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('numpy') is cleanup_numpy
        assert rule_of('NumPy') is cleanup_numpy


class TestCleanupOpencv:
    """opencv-python and opencv-python-headless drop the cascade xml files."""

    @pytest.mark.parametrize('name', ['opencv-python', 'opencv-python-headless'])
    def test_removes_the_data_files_but_keeps_the_init(self, name):
        tree = make_tree(OPENCV_FILES)
        root = cleanup_distribution(TreeRoot(tree), name, '4.14.0.94')
        assert sorted(tree) == ['cv2/__init__.py', 'cv2/cv2.cp38-win_amd64.pyd', 'cv2/data/__init__.py']
        assert root.missing == []

    def test_reports_the_anchors_when_missing(self):
        tree = make_tree(['cv2/data/haarcascade_eye.xml'])
        root = cleanup_distribution(TreeRoot(tree), 'opencv-python', '4.14.0.94')
        assert sorted(tree) == []
        assert root.missing == ['cv2/__init__.py', 'cv2/data/__init__.py']

    def test_keeps_a_tree_without_data_files(self):
        tree = make_tree(['cv2/__init__.py', 'cv2/data/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), 'opencv-python', '5.1.0.95')
        assert sorted(tree) == ['cv2/__init__.py', 'cv2/data/__init__.py']
        assert root.missing == []

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in OPENCV_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'opencv-python-headless', '4.14.0.94')
        assert not os.path.exists(f'{site}/cv2/data/haarcascade_eye.xml')
        assert not os.path.exists(f'{site}/cv2/data/haarcascade_frontalface_default.xml')
        assert os.path.exists(f'{site}/cv2/__init__.py')
        assert os.path.exists(f'{site}/cv2/data/__init__.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('opencv-python') is cleanup_opencv
        assert rule_of('OpenCV_Python') is cleanup_opencv
        assert rule_of('opencv_python_headless') is cleanup_opencv


class TestCleanupScipy:
    """scipy drops the nested test suites and source checkout documents."""

    def test_removes_the_tests_and_documents(self):
        tree = make_tree(SCIPY_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'scipy', '1.10.1')
        assert sorted(tree) == [
            'scipy/__init__.py',
            'scipy/cluster/hierarchy/__init__.py',
            'scipy/linalg/__init__.py',
            'scipy/linalg/tests_helper.py',
            'scipy/misc/common.py',
            'scipy/sparse/linalg/_dsolve/__init__.py',
            'tests/other_dist/test_other.py',
        ]
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree([
            'scipy/conftest.py',
            'scipy/HACKING.rst.txt',
            'scipy/INSTALL.rst.txt',
            'scipy/THANKS.txt',
            'scipy/linalg/tests/test_linalg.py',
            'scipy/linalg/src/id_dist/doc/html/index.html',
            'scipy/sparse/linalg/_dsolve/tests/test_linsolve.py',
            'scipy/misc/face.dat',
            'scipy/cluster/hierarchy/tests/test_hierarchy.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'scipy', '1.10.1')
        assert sorted(tree) == []
        assert root.missing == ['scipy/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in SCIPY_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'scipy', '1.10.1')
        for path in ('scipy/conftest.py', 'scipy/HACKING.rst.txt', 'scipy/INSTALL.rst.txt',
                     'scipy/THANKS.txt', 'scipy/linalg/tests', 'scipy/linalg/src/id_dist/doc',
                     'scipy/sparse/linalg/_dsolve/tests', 'scipy/misc/face.dat',
                     'scipy/cluster/hierarchy/tests'):
            assert not os.path.exists(f'{site}/{path}')
        for path in ('scipy/__init__.py', 'scipy/linalg/__init__.py',
                     'scipy/linalg/tests_helper.py', 'scipy/misc/common.py',
                     'scipy/sparse/linalg/_dsolve/__init__.py',
                     'tests/other_dist/test_other.py'):
            assert os.path.exists(f'{site}/{path}')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('scipy') is cleanup_scipy
        assert rule_of('SciPy') is cleanup_scipy


class TestCleanupShapely:
    """shapely drops the tests of the 2.x layout, the testing helper stays."""

    def test_removes_the_tests(self):
        tree = make_tree(SHAPELY_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'shapely', '2.0.1')
        assert sorted(tree) == [
            'shapely/__init__.py',
            'shapely/geometry/__init__.py',
            'shapely/testing.py',
        ]
        assert root.missing == []

    def test_reports_the_testing_anchor_when_missing(self):
        tree = make_tree(['shapely/tests/test_geometry.py', 'shapely/tests/legacy/test_box.py'])
        root = cleanup_distribution(TreeRoot(tree), 'shapely', '2.0.1')
        assert sorted(tree) == []
        assert root.missing == ['shapely/testing.py', 'shapely/__init__.py']

    def test_the_1_x_layout_has_no_tests_and_no_anchor(self):
        """The 1.x wheels ship neither the tests nor the testing helper."""
        tree = make_tree([
            'shapely/__init__.py',
            'shapely/geometry/__init__.py',
            'shapely/geometry/conftest.py',
            'shapely/examples/plot.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'shapely', '1.8.5')
        assert sorted(tree) == [
            'shapely/__init__.py',
            'shapely/examples/plot.py',
            'shapely/geometry/__init__.py',
        ]
        assert root.missing == []

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in SHAPELY_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'shapely', '2.0.1')
        assert not os.path.exists(f'{site}/shapely/tests')
        assert not os.path.exists(f'{site}/shapely/conftest.py')
        assert not os.path.exists(f'{site}/shapely/geometry/conftest.py')
        assert os.path.exists(f'{site}/shapely/testing.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('shapely') is cleanup_shapely
        assert rule_of('Shapely') is cleanup_shapely


class TestCleanupSympy:
    """sympy drops its tests, benchmarks and example inputs."""

    def test_removes_the_tests_benchmarks_and_examples(self):
        tree = make_tree(SYMPY_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'sympy', '1.12')
        assert sorted(tree) == [
            'sympy/__init__.py',
            'sympy/core/__init__.py',
            'sympy/functions/combinatorial/__init__.py',
            'sympy/parsing/autolev/__init__.py',
            'sympy/testing/__init__.py',
            'sympy/utilities/benchmarking.py',
        ]
        assert root.missing == []

    def test_reports_the_package_anchor(self):
        tree = make_tree([
            'sympy/conftest.py',
            'sympy/core/tests/test_basic.py',
            'sympy/core/benchmarks/bench_arit.py',
            'sympy/benchmarks/bench_meijerint.py',
            'sympy/parsing/autolev/test-examples/ruletest1.py',
            'sympy/testing/tests/test_runtests.py',
        ])
        root = cleanup_distribution(TreeRoot(tree), 'sympy', '1.12')
        assert sorted(tree) == []
        assert root.missing == ['sympy/__init__.py']

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in SYMPY_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'sympy', '1.12')
        for path in ('sympy/conftest.py', 'sympy/core/tests', 'sympy/core/benchmarks',
                     'sympy/functions/combinatorial/tests', 'sympy/benchmarks',
                     'sympy/parsing/autolev/test-examples', 'sympy/testing/tests'):
            assert not os.path.exists(f'{site}/{path}')
        for path in ('sympy/__init__.py', 'sympy/core/__init__.py', 'sympy/testing/__init__.py',
                     'sympy/utilities/benchmarking.py'):
            assert os.path.exists(f'{site}/{path}')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('sympy') is cleanup_sympy
        assert rule_of('SymPy') is cleanup_sympy


class TestCleanupImageio:
    """imageio drops the demo resources, the testing helper stays."""

    def test_removes_the_resources(self):
        tree = make_tree(IMAGEIO_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'imageio', '2.27.0')
        assert sorted(tree) == ['imageio/__init__.py', 'imageio/core/__init__.py', 'imageio/testing.py']
        assert root.missing == []

    def test_reports_the_anchors_when_missing(self):
        tree = make_tree(['imageio/resources/images/chelsea.png'])
        root = cleanup_distribution(TreeRoot(tree), 'imageio', '2.27.0')
        assert sorted(tree) == []
        assert root.missing == ['imageio/__init__.py', 'imageio/testing.py']

    def test_keeps_a_tree_without_resources(self):
        tree = make_tree(['imageio/__init__.py', 'imageio/testing.py'])
        root = cleanup_distribution(TreeRoot(tree), 'imageio', '2.39.0')
        assert sorted(tree) == ['imageio/__init__.py', 'imageio/testing.py']
        assert root.missing == []

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in IMAGEIO_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'imageio', '2.27.0')
        assert not os.path.exists(f'{site}/imageio/resources')
        assert os.path.exists(f'{site}/imageio/testing.py')
        assert os.path.exists(f'{site}/imageio/core/__init__.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('imageio') is cleanup_imageio
        assert rule_of('ImageIO') is cleanup_imageio


class TestEmptyRules:
    """The numeric libraries without removable files keep an empty rule."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('av', cleanup_av),
            ('cycler', cleanup_cycler),
            ('kiwisolver', cleanup_kiwisolver),
            ('pillow', cleanup_pillow),
            ('pyclipper', cleanup_pyclipper),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, rule):
        assert rule_of(name) is rule
        tree = make_tree([
            'av/__init__.py', 'av/audio/__init__.py',
            'cycler/__init__.py',
            'kiwisolver/__init__.py',
            'PIL/__init__.py', 'PIL/Image.py',
            'pyclipper/__init__.py',
            'other/module.py',
        ])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []


class TestNumpyNames:
    """The numeric distributions are registered under their normalized names."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('KiwiSolver', cleanup_kiwisolver),
            ('Pillow', cleanup_pillow),
            ('PyClipper', cleanup_pyclipper),
            ('AV', cleanup_av),
            ('Cycler', cleanup_cycler),
        ],
    )
    def test_the_name_is_normalized(self, name, rule):
        assert rule_of(name) is rule
