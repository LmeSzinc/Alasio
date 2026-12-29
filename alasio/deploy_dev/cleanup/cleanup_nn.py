"""
The cleanup rules of the neural network inference libraries.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


def _version_tuple(version):
    """
    Convert the leading parts of a display version to a tuple of integers.

    Args:
        version (str): Display version, e.g. '0.10.5.post0'

    Returns:
        tuple[int, ...]: Leading numeric parts, e.g. (0, 10, 5); an empty
            tuple when the text starts without a number
    """
    parts = []
    for text in version.split('.'):
        digits = ''
        for char in text:
            if not char.isdigit():
                break
            digits += char
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


@cleanup_rule('onnxruntime')
def cleanup_onnxruntime(root, version):
    """
    Remove the model authoring tools of onnxruntime, keep the inference runtime.

    Tested versions: 1.0.0 ~ 1.32.0 (the wheel of every PyPI release in the
    range):

    - 1.0.0 `tools` and `datasets` ship in every release
    - 1.4.0 `quantization` ships
    - 1.5.1 `transformers` ships
    - 1.21.0 `print_debug_info()` imports `transformers.machine_info` lazily

    A version without one of the folders is a no-op.

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of onnxruntime, e.g. '1.14.1'
    """
    # Model conversion helper scripts (shape inference, mobile helpers): run
    # by hand, the runtime imports none of them
    (root / 'onnxruntime/tools').folder_rmtree()
    # HuggingFace transformers optimizer: model authoring, not inference.
    # Since 1.21 the only reference left is the lazy
    # `from .transformers.machine_info import get_device_info` inside
    # `print_debug_info()` on CUDA builds: the debug printer of a CUDA build
    # loses the device report, importing the package and every inference
    # session never reach it
    (root / 'onnxruntime/transformers').folder_rmtree()
    # Quantization tools: convert a model before deployment, a session never
    # loads them
    (root / 'onnxruntime/quantization').folder_rmtree()
    # Sample models of the tests and tutorials: the runtime loads the model of
    # the caller, never these files
    (root / 'onnxruntime/datasets').folder_rmtree()
    # The anchors of the runtime: the package itself and the C API every
    # inference session is built from
    (root / 'onnxruntime/__init__.py').must_exist()
    (root / 'onnxruntime/capi/__init__.py').must_exist()


@cleanup_rule('mxnet', 'mxnet-alas')
def cleanup_mxnet(root, version):
    """
    Remove the development scripts of mxnet, keep what the package imports.

    `mxnet` is the distribution of PyPI and `mxnet-alas` the fork of the mod
    that ships the macOS and Linux wheels: both install the `mxnet` package,
    the rule is registered under both names and cleans them alike.

    Tested versions: mxnet 1.0.0 ~ 2.0.0b1 and mxnet-alas 0.0.1 ~ 0.0.5 (the
    wheel of every PyPI release in the ranges):

    - 0.0.1 mxnet-alas ships `mxnet/tools`, no `mxnet/onnx`
    - 0.0.3 mxnet-alas ships `mxnet/onnx`, no `mxnet/tools`
    - 1.0.0 mxnet ships `mxnet/tools` in every release of the range
    - 1.9.0 mxnet ships `mxnet/onnx`, kept because `mxnet.contrib.onnx`
      imports it and `mxnet/__init__.py` imports `contrib`

    A version without `mxnet/tools` is a no-op.

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of mxnet, e.g. '1.9.1'
    """
    # The profiling and conversion scripts (`mxnet/tools`): run by hand,
    # `mxnet/__init__.py` does not import the folder
    (root / 'mxnet/tools').folder_rmtree()
    # `mxnet/onnx` stays: `mxnet/__init__.py` imports contrib,
    # `mxnet/contrib/__init__.py` imports `mxnet.contrib.onnx`, and
    # `mxnet/contrib/onnx/__init__.py` does `from ...onnx import export_model`
    # since mxnet 1.9.0 and mxnet-alas 0.0.3: removing the folder breaks
    # `import mxnet`
    (root / 'mxnet/__init__.py').must_exist()
    # `mxnet/__init__.py` does `from . import notebook` and
    # `from . import test_utils` when the package is imported: both stay
    (root / 'mxnet/notebook/__init__.py').must_exist()
    (root / 'mxnet/test_utils.py').must_exist()


@cleanup_rule('gluoncv')
def cleanup_gluoncv(root, version):
    """
    Remove the tests of gluoncv, keep its package and runtime data.

    Tested versions: 0.3.0 ~ 0.10.5.post0

    - 0.8.0 `tests/` ships with `model_zoo` and `unittests`, no module of the
      package imports them
    - 0.9.1 `tests/auto` and `tests/model_zoo_torch` join them
    - 0.3.0 ~ 0.7.0 ship no `tests/`, the rule returns before the version 0.8.0
    """
    # The tests/ folder ships since 0.8.0: an older version returns before
    # touching the folder, a top-level tests/ of another distribution stays
    if _version_tuple(version) < (0, 8, 0):
        return
    # The test suites of gluoncv under the top-level tests/ folder: no module
    # of the package imports them
    tests = root / 'tests'
    (tests / 'auto').folder_rmtree()
    (tests / 'model_zoo').folder_rmtree()
    (tests / 'model_zoo_torch').folder_rmtree()
    (tests / 'unittests').folder_rmtree()
    # Drop the tests/ folder itself only when those suites were its only
    # files: another distribution sharing the folder keeps its own files
    if tests.exists() and not tests.iter_files(recursive=True):
        tests.folder_rmtree()


@cleanup_rule('pponnxcr')
def cleanup_pponnxcr(root, version):
    """
    Remove nothing of pponnxcr: the models and dictionaries are runtime data.

    Tested versions: 1.0 ~ 2.1

    - 1.0 `model/*.onnx` and `model/*_dict.txt` ship
    - 2.0 `chinese_cht_dict.txt` and its model join them
    """


@cleanup_rule('cnocr')
def cleanup_cnocr(root, version):
    """
    Remove nothing of cnocr: the label files are the runtime dictionaries.

    Tested versions: 0.1.1 ~ 2.3.3

    - 1.2.2 only `.py` modules, the version the older mods use
    - 2.1.2.1 `ppocr/utils/*.txt` dictionaries ship next to `label_cn.txt`
    """
