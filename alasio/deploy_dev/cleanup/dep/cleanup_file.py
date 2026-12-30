"""
The cleanup rules of the file format, serialization and compression libraries.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('pyyaml')
def cleanup_pyyaml(root, version):
    """
    Remove nothing of pyyaml: the wheel ships no file the runtime skips.

    Tested versions: 5.3 ~ 6.0.5

    - 5.3 ~ 6.0.5 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('tomli')
def cleanup_tomli(root, version):
    """
    Remove nothing of tomli: the wheel ships no file the runtime skips.

    Tested versions: 0.2.0 ~ 2.5.0

    - 0.2.0 ~ 2.5.0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('msgpack')
def cleanup_msgpack(root, version):
    """
    Remove nothing of msgpack: the C and Cython candidates stay for now.

    Tested versions: 1.0.0 ~ 1.2.4

    - 1.0.6rc1 ~ 1.0.7 `*.cpp` / `*.h` / `*.pyx` build sources ship,
      candidates not enabled
    - 1.0.0 ~ 1.2.4 no tests, docs or stubs in the wheel
    """


@cleanup_rule('msgspec')
def cleanup_msgspec(root, version):
    """
    Remove nothing of msgspec: the C and stub candidates stay for now.

    Tested versions: 0.1.0 ~ 0.23.0

    - 0.1.0 ~ 0.7.0 `*.c` sources ship (with `*.h` in 0.4.0 ~ 0.7.0),
      candidates not enabled
    - 0.1.0 ~ 0.23.0 `*.pyi` stubs ship in every release, candidates not
      enabled
    """


@cleanup_rule('msgspecerror')
def cleanup_msgspecerror(root, version):
    """
    Remove nothing of msgspecerror: the wheel ships no file the runtime skips.

    Tested versions: 0.21.1.0 ~ 0.23.0.1

    - 0.21.1.0 ~ 0.23.0.1 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('protobuf')
def cleanup_protobuf(root, version):
    """
    Remove the parameterized test helper of protobuf, keep the runtime.

    Tested versions: 3.11.3 ~ 8.38.0rc1

    - 3.11.3 ~ 5.29.6 `google/protobuf/internal/_parameterized.py` ships
      (77 releases), a test helper not imported at runtime
    - 3.11.3 ~ 4.0.0rc2 ship many test modules and `*_test_pb2.py` files
      under `google/protobuf`, candidates not enabled
    - `google/protobuf/internal/testing_refleaks.py` ships in 118 releases,
      kept (it is a reflection helper of the runtime packages)

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of protobuf, e.g. '5.29.6'
    """
    # The parameterized test helper, not imported at runtime
    (root / 'google/protobuf/internal/_parameterized.py').file_remove()
    # The anchor: the google.protobuf namespace package
    (root / 'google/protobuf/__init__.py').must_exist()


@cleanup_rule('flatbuffers')
def cleanup_flatbuffers(root, version):
    """
    Remove nothing of flatbuffers: the wheel ships no file the runtime skips.

    Tested versions: 1.12 ~ 26.12.11

    - 1.12 ~ 26.12.11 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('lz4')
def cleanup_lz4(root, version):
    """
    Remove nothing of lz4: the wheel ships no file the runtime skips.

    Tested versions: 3.1.0 ~ 4.4.5

    - 3.1.0 ~ 4.4.5 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('zstandard')
def cleanup_zstandard(root, version):
    """
    Remove nothing of zstandard: the stub candidates stay for now.

    Tested versions: 0.14.0 ~ 0.26.0

    - 0.15.0 ~ 0.26.0 `*.pyi` stubs ship, candidates not enabled
    - 0.14.0 ~ 0.26.0 no tests or docs in the wheel
    """


@cleanup_rule('xmltodict')
def cleanup_xmltodict(root, version):
    """
    Remove nothing of xmltodict: the wheel ships no file the runtime skips.

    Tested versions: 0.12.0 ~ 1.1.1

    - 0.12.0 ~ 1.1.1 the wheel ships the single `xmltodict.py` module only
    """


@cleanup_rule('pyelftools')
def cleanup_pyelftools(root, version):
    """
    Remove nothing of pyelftools: the wheel ships no file the runtime skips.

    Tested versions: 0.27 ~ 0.33

    - 0.27 ~ 0.33 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('python-dotenv')
def cleanup_python_dotenv(root, version):
    """
    Remove nothing of python-dotenv: the wheel ships no skipped file.

    Tested versions: 0.10.4 ~ 1.2.5

    - 0.10.4 ~ 1.2.5 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('aiofiles')
def cleanup_aiofiles(root, version):
    """
    Remove nothing of aiofiles: the wheel ships no file the runtime skips.

    Tested versions: 0.5.0 ~ 25.1.0

    - 0.5.0 ~ 25.1.0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('pydantic')
def cleanup_pydantic(root, version):
    """
    Remove nothing of pydantic: the wheel ships no file the runtime skips.

    Tested versions: 1.4 ~ 2.14.4

    - 1.4 ~ 2.14.4 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('pydantic-core')
def cleanup_pydantic_core(root, version):
    """
    Remove nothing of pydantic-core: the stub candidates stay for now.

    Tested versions: 0.1.0 ~ 2.50.5

    - 0.1.0 ~ 2.50.5 `*.pyi` stubs ship in every release, candidates not
      enabled
    - 0.1.0 ~ 2.50.5 no tests or docs in the wheel
    """
