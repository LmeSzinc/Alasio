"""
The cleanup rules of the neural network inference libraries.

The release runs a few models for image recognition (OCR, captchas): it loads
the models through onnxruntime (or mxnet on the older mods) and nothing else
of the distribution. What is taken out here are the model authoring tools a
distribution ships next to the runtime:

- onnxruntime: the tools, the transformers and the quantization packages
  convert, fuse and quantize a model before it is deployed, the runtime loads
  the C API of capi only
- mxnet: mxnet/tools holds the profiling and conversion scripts run by hand.
  mxnet/onnx stays: mxnet/__init__.py imports contrib, contrib/__init__.py
  imports mxnet.contrib.onnx, and that package imports `mxnet.onnx` since
  mxnet 1.9.0 and mxnet-alas 0.0.3, removing the folder breaks `import mxnet`.
  mxnet/notebook and mxnet/test_utils are imported by mxnet/__init__.py too.
  The rule is registered for the `mxnet` distribution of PyPI and for
  `mxnet-alas`, the fork that ships the macOS and Linux wheels: both install
  the `mxnet` package

gluoncv, pponnxcr and cnocr have no rule: the model dictionaries of pponnxcr
and cnocr are read by the runtime, and the only candidate of gluoncv is the
top-level `tests/` folder it ships since 0.8.0, not enabled yet

Usage:
    from alasio.deploy_dev.cleanup import TreeRoot, cleanup_all

    cleanup_all(TreeRoot(tree, name='onnxruntime', version='1.14.1'))
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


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
      on CUDA builds: the debug printer of a CUDA build loses the device
      report, the import of the package and every inference session never
      reach it

    A version without one of the folders is a no-op.

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of onnxruntime, e.g. '1.14.1'
    """
    # The model conversion, optimization and quantization tools: the runtime
    # imports none of them, `onnxruntime/__init__.py` loads capi only. Since
    # 1.21 the only reference left is the lazy `from .transformers.machine_info
    # import get_device_info` of `print_debug_info()`, run on CUDA builds only
    (root / 'onnxruntime/tools').folder_rmtree()
    (root / 'onnxruntime/transformers').folder_rmtree()
    (root / 'onnxruntime/quantization').folder_rmtree()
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
    # The profiling and model conversion scripts. `mxnet/__init__.py` does not
    # import the folder, the modules are run by hand
    (root / 'mxnet/tools').folder_rmtree()
    # `mxnet/onnx` stays: `mxnet/contrib/onnx/__init__.py` does
    # `from ...onnx import export_model` since mxnet 1.9.0 and mxnet-alas
    # 0.0.3, and `mxnet/__init__.py` imports contrib: removing the folder
    # breaks `import mxnet`
    # `mxnet/__init__.py` does `from . import notebook` and
    # `from . import test_utils` when the package is imported: both stay
    (root / 'mxnet/notebook/__init__.py').must_exist()
    (root / 'mxnet/test_utils.py').must_exist()
    (root / 'mxnet/__init__.py').must_exist()
