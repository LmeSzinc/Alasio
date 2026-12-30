"""
Tests for the cleanup rules of the neural network inference libraries
(alasio/deploy_dev/cleanup/cleanup_nn.py):

- onnxruntime: the model authoring packages go, the inference runtime stays;
- mxnet: the development scripts go, what mxnet/__init__.py and its contrib
  package import stays, mxnet/onnx among them.
- gluoncv: the top-level tests folder goes from 0.8.0; pponnxcr and cnocr:
  audited, nothing to remove, empty rules.
"""
import os

import pytest

from alasio.deploy_dev.cleanup import FolderRoot, TreeRoot, cleanup_distribution, rule_of
from alasio.deploy_dev.cleanup.dep.cleanup_nn import (
    cleanup_cnocr, cleanup_gluoncv, cleanup_mxnet, cleanup_onnxruntime, cleanup_pponnxcr
)
from alasio.testing.filesystem import fs  # noqa: F401

# A release layout of onnxruntime 1.14.1: the runtime and the tools
ONNXRUNTIME_FILES = (
    'onnxruntime/__init__.py',
    'onnxruntime/capi/__init__.py',
    'onnxruntime/capi/onnxruntime_pybind11_state.pyd',
    'onnxruntime/capi/onnxruntime_providers_shared.dll',
    'onnxruntime/backend/__init__.py',
    'onnxruntime/backend/backend.py',
    'onnxruntime/tools/__init__.py',
    'onnxruntime/tools/symbolic_shape_infer.py',
    'onnxruntime/transformers/__init__.py',
    'onnxruntime/transformers/convert_generation.py',
    'onnxruntime/quantization/__init__.py',
    'onnxruntime/quantization/quantize.py',
    'onnxruntime/datasets/__init__.py',
    'onnxruntime/datasets/logreg_iris.onnx',
)

# A release layout of mxnet 1.9.1 (mxnet-alas 0.0.5 ships the same tree)
MXNET_FILES = (
    'mxnet/__init__.py',
    'mxnet/gluon/__init__.py',
    'mxnet/notebook/__init__.py',
    'mxnet/notebook/callback.py',
    'mxnet/onnx/__init__.py',
    'mxnet/onnx/mx2onnx/__init__.py',
    'mxnet/tools/__init__.py',
    'mxnet/tools/im2rec.py',
    'mxnet/tools/bandwidth/measure.py',
    'mxnet/tools/caffe_converter/convert_model.py',
    'mxnet/test_utils.py',
)


def make_tree(files):
    """
    Build the install tree of a wheel.

    Args:
        files (Iterable[str]): Paths relative to the root

    Returns:
        dict[str, str]: The tree, {path: content}
    """
    return {path: 'content' for path in files}


class TestCleanupOnnxRuntime:
    """onnxruntime keeps the inference runtime only."""

    def test_removes_the_authoring_packages(self):
        tree = make_tree(ONNXRUNTIME_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'onnxruntime', '1.14.1')
        assert sorted(tree) == [
            'onnxruntime/__init__.py',
            'onnxruntime/backend/__init__.py',
            'onnxruntime/backend/backend.py',
            'onnxruntime/capi/__init__.py',
            'onnxruntime/capi/onnxruntime_providers_shared.dll',
            'onnxruntime/capi/onnxruntime_pybind11_state.pyd',
        ]
        assert root.missing == []

    def test_reports_a_tree_without_the_capi(self):
        """The C API is the anchor of the rule: its absence is a missing file."""
        tree = make_tree(['onnxruntime/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), 'onnxruntime', '1.14.1')
        assert root.missing == ['onnxruntime/capi/__init__.py']

    def test_the_rule_is_registered(self):
        assert rule_of('onnxruntime') is cleanup_onnxruntime
        assert rule_of('ONNXRuntime') is cleanup_onnxruntime

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in ONNXRUNTIME_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'onnxruntime', '1.14.1')
        for path in ('tools', 'transformers', 'quantization', 'datasets'):
            assert not os.path.exists(f'{site}/onnxruntime/{path}')
        assert os.path.exists(f'{site}/onnxruntime/capi/onnxruntime_pybind11_state.pyd')
        assert os.path.exists(f'{site}/onnxruntime/backend/backend.py')
        assert root.missing == []


class TestCleanupMxnet:
    """mxnet keeps the modules its package imports."""

    def test_removes_the_tools(self):
        tree = make_tree(MXNET_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'mxnet', '1.9.1')
        assert sorted(tree) == [
            'mxnet/__init__.py',
            'mxnet/gluon/__init__.py',
            'mxnet/notebook/__init__.py',
            'mxnet/notebook/callback.py',
            'mxnet/onnx/__init__.py',
            'mxnet/onnx/mx2onnx/__init__.py',
            'mxnet/test_utils.py',
        ]
        assert root.missing == []

    def test_reports_the_modules_the_package_imports(self):
        """`from . import notebook` and `from . import test_utils` of mxnet."""
        tree = make_tree(['mxnet/__init__.py'])
        root = cleanup_distribution(TreeRoot(tree), 'mxnet', '1.9.1')
        assert root.missing == ['mxnet/notebook/__init__.py', 'mxnet/test_utils.py']

    def test_the_rule_is_registered(self):
        assert rule_of('mxnet') is cleanup_mxnet
        # mxnet-alas installs the same `mxnet` package: one rule, two names
        assert rule_of('mxnet-alas') is cleanup_mxnet
        assert rule_of('MXNet_Alas') is cleanup_mxnet

    def test_mxnet_alas_is_cleaned_alike(self):
        tree = make_tree(MXNET_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'mxnet-alas', '0.0.5')
        assert 'mxnet/tools/__init__.py' not in tree
        assert 'mxnet/onnx/__init__.py' in tree
        assert 'mxnet/notebook/__init__.py' in tree
        assert root.missing == []

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in MXNET_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'mxnet', '1.9.1')
        assert not os.path.exists(f'{site}/mxnet/tools')
        # mxnet/contrib/onnx imports mxnet.onnx and mxnet/__init__ imports
        # contrib: the folder of the exporter must survive the cleanup
        assert os.path.exists(f'{site}/mxnet/onnx/__init__.py')
        assert os.path.exists(f'{site}/mxnet/onnx/mx2onnx/__init__.py')
        assert os.path.exists(f'{site}/mxnet/notebook/__init__.py')
        assert os.path.exists(f'{site}/mxnet/test_utils.py')
        assert root.missing == []


GLUONCV_FILES = (
    'gluoncv/__init__.py',
    'gluoncv/model_zoo/__init__.py',
    'gluoncv/model_zoo/quantized/resnet50_v1_int8-symbol.json',
    'tests/auto/__init__.py',
    'tests/auto/test_auto_tasks.py',
    'tests/model_zoo/__init__.py',
    'tests/model_zoo/test_model_zoo.py',
    'tests/model_zoo_torch/__init__.py',
    'tests/model_zoo_torch/test_model_zoo_torch.py',
    'tests/unittests/__init__.py',
    'tests/unittests/common.py',
)


class TestCleanupGluoncv:
    """gluoncv keeps its package and data, the top-level tests folder goes."""

    def test_removes_the_tests_folder(self):
        tree = make_tree(GLUONCV_FILES)
        root = cleanup_distribution(TreeRoot(tree), 'gluoncv', '0.10.5.post0')
        assert sorted(tree) == [
            'gluoncv/__init__.py',
            'gluoncv/model_zoo/__init__.py',
            'gluoncv/model_zoo/quantized/resnet50_v1_int8-symbol.json',
        ]
        assert root.missing == []

    @pytest.mark.parametrize('version', ['0.3.0', '0.6.0', '0.7.0', '0.7.9.post1'])
    def test_older_versions_do_not_touch_the_tests_folder(self, version):
        """A tests/ folder of another distribution survives an older gluoncv."""
        tree = make_tree(GLUONCV_FILES)
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), 'gluoncv', version)
        assert sorted(tree) == original
        assert root.missing == []

    @pytest.mark.parametrize('version', ['0.8.0', '0.8.0.post1', '1.0.0'])
    def test_the_tests_folder_goes_from_0_8_0(self, version):
        """The tests/ folder ships since 0.8.0 and is removed from that release."""
        tree = make_tree(GLUONCV_FILES)
        cleanup_distribution(TreeRoot(tree), 'gluoncv', version)
        assert not [path for path in tree if path.startswith('tests/')]

    @pytest.mark.parametrize('version', ['0.8.0b1', '0.8.0.dev1', 'not-a-version'])
    def test_a_prerelease_or_unreadable_version_leaves_the_tests_folder(self, version):
        """A version before 0.8.0, or one the parser cannot read, touches nothing."""
        tree = make_tree(GLUONCV_FILES)
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), 'gluoncv', version)
        assert sorted(tree) == original
        assert root.missing == []

    def test_keeps_the_files_of_another_tests_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in GLUONCV_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        fs.create_file(f'{site}/tests/other/test_other.py', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'gluoncv', '0.9.4')
        for name in ('auto', 'model_zoo', 'model_zoo_torch', 'unittests'):
            assert not os.path.exists(f'{site}/tests/{name}')
        assert os.path.exists(f'{site}/tests/other/test_other.py')
        assert os.path.exists(f'{site}/gluoncv/__init__.py')
        assert root.missing == []

    def test_cleans_a_folder(self, fs):
        site = f'{fs.root_dir.path}/site'
        for path in GLUONCV_FILES:
            fs.create_file(f'{site}/{path}', contents=b'')
        root = FolderRoot(site)
        cleanup_distribution(root, 'gluoncv', '0.9.4')
        assert not os.path.exists(f'{site}/tests')
        assert os.path.exists(f'{site}/gluoncv/__init__.py')
        assert root.missing == []

    def test_the_rule_is_registered(self):
        assert rule_of('gluoncv') is cleanup_gluoncv
        assert rule_of('GluonCV') is cleanup_gluoncv


class TestEmptyRules:
    """The audited distributions without removable files keep an empty rule."""

    @pytest.mark.parametrize(
        'name, rule',
        [
            ('pponnxcr', cleanup_pponnxcr),
            ('cnocr', cleanup_cnocr),
        ],
    )
    def test_rule_is_registered_and_keeps_the_tree(self, name, rule):
        assert rule_of(name) is rule
        tree = make_tree([f'{name}/__init__.py', f'{name}/model.bin', 'other/module.py'])
        original = sorted(tree)
        root = cleanup_distribution(TreeRoot(tree), name, '1.0')
        assert sorted(tree) == original
        assert root.missing == []
