"""
The cleanup rules of the HTTP and network libraries.
"""

from alasio.deploy_dev.cleanup.registry import cleanup_rule


@cleanup_rule('certifi')
def cleanup_certifi(root, version):
    """
    Remove the tests of certifi, keep the certificate bundle.

    Tested versions: 2020.4.5 ~ 2026.11.20

    - 2020.4.5 no `certifi/tests` in the wheel
    - 2026.7.22 `certifi/tests` ships (2 files), not imported by certifi

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of certifi, e.g. '2026.11.20'
    """
    # The test suite of certifi, no module of the package imports it
    (root / 'certifi/tests').folder_rmtree()
    # The anchors: the package and the certificate bundle it reads at runtime
    (root / 'certifi/__init__.py').must_exist()
    (root / 'certifi/cacert.pem').must_exist()


@cleanup_rule('urllib3')
def cleanup_urllib3(root, version):
    """
    Remove nothing of urllib3: the wheel ships no file the runtime does not read.

    Tested versions: 1.22 ~ 2.8.1

    - 1.22 the version of the older mods, below the 2020 cutoff
    - 1.22 ~ 2.8.1 every release ships the `urllib3` package and its metadata
      only, no tests, docs, stubs or C sources
    """


@cleanup_rule('requests')
def cleanup_requests(root, version):
    """
    Remove nothing of requests: the wheel ships no file the runtime skips.

    Tested versions: 2.18.4 ~ 2.34.2

    - 2.18.4 the version of the older mods, below the 2020 cutoff
    - 2.18.4 ~ 2.34.2 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('httpx2')
def cleanup_httpx2(root, version):
    """
    Remove nothing of httpx2: the wheel ships no file the runtime skips.

    `httpx2` is a distribution of its own, not an alias of `httpx`.

    Tested versions: 2.0.0 ~ 2.18.4

    - 2.0.0 ~ 2.18.4 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('httpcore2')
def cleanup_httpcore2(root, version):
    """
    Remove nothing of httpcore2: the wheel ships no file the runtime skips.

    `httpcore2` is a distribution of its own, not an alias of `httpcore`.

    Tested versions: 2.0.0 ~ 2.18.4

    - 2.0.0 ~ 2.18.4 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('h11')
def cleanup_h11(root, version):
    """
    Remove the tests of h11, keep the HTTP/1.1 protocol implementation.

    Tested versions: 0.10.0 ~ 0.16.0

    - 0.10.0 ~ 0.14.0 `h11/tests` ships (12 files), only the tests import it
    - 0.16.0 no `h11/tests` in the wheel

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of h11, e.g. '0.14.0'
    """
    # The test suite of h11, not imported outside the tests
    (root / 'h11/tests').folder_rmtree()
    # The anchor: the package of the protocol
    (root / 'h11/__init__.py').must_exist()


@cleanup_rule('h2')
def cleanup_h2(root, version):
    """
    Remove nothing of h2: the wheel ships no file the runtime skips.

    Tested versions: 3.2.0 ~ 4.4.1

    - 3.2.0 ~ 4.4.1 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('hpack')
def cleanup_hpack(root, version):
    """
    Remove nothing of hpack: the wheel ships no file the runtime skips.

    Tested versions: 4.0.0 ~ 4.2.0

    - 4.0.0 ~ 4.2.0 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('hyperframe')
def cleanup_hyperframe(root, version):
    """
    Remove nothing of hyperframe: the wheel ships no file the runtime skips.

    Tested versions: 6.0.0 ~ 6.2.1

    - 6.0.0 ~ 6.2.1 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('idna')
def cleanup_idna(root, version):
    """
    Remove nothing of idna: the wheel ships no file the runtime skips.

    Tested versions: 2.6 ~ 3.22

    - 2.6 the version of the older mods, below the 2020 cutoff
    - 2.6 ~ 3.22 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('chardet')
def cleanup_chardet(root, version):
    """
    Remove the notes of chardet, keep the character set detection.

    Tested versions: 3.0.4 ~ 7.8.0

    - 3.0.4 the version of the older mods, below the 2020 cutoff
    - 6.0.0 ~ 6.0.0.post1 `chardet/language_model_notes.md` ships, a note not
      read at runtime
    - 3.0.4 ~ 7.8.0 no tests or stubs in the wheel

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of chardet, e.g. '6.0.0.post1'
    """
    # The note of the language model, never read at runtime
    (root / 'chardet/language_model_notes.md').file_remove()
    # The anchor: the package of the detector
    (root / 'chardet/__init__.py').must_exist()


@cleanup_rule('charset-normalizer')
def cleanup_charset_normalizer(root, version):
    """
    Remove nothing of charset-normalizer: the wheel ships no skipped file.

    Tested versions: 1.3.5 ~ 3.5.3

    - 1.3.5 ~ 3.5.3 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('multidict')
def cleanup_multidict(root, version):
    """
    Remove nothing of multidict: its generated build files stay for now.

    Tested versions: 4.7.4 ~ 7.3.0

    - 4.7.4 ~ 5.2.0a6 `_multidict.c` and `_multilib/*.h` ship as Cython build
      artifacts, candidates not enabled
    - 4.7.4 ~ 6.1.0 `multidict/__init__.pyi` ships, a stub candidate not enabled
    - 7.0.0 ~ 7.3.0 `multidict_capi.h` and `multidict_capi_struct.h` ship for C
      extensions, candidates not enabled
    """


@cleanup_rule('propcache')
def cleanup_propcache(root, version):
    """
    Remove nothing of propcache: the wheel ships no file the runtime skips.

    Tested versions: 0.1.0 ~ 0.5.4

    - 0.1.0 ~ 0.5.4 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('yarl')
def cleanup_yarl(root, version):
    """
    Remove nothing of yarl: its generated build files stay for now.

    Tested versions: 1.5.0 ~ 1.25.1

    - 1.5.0 ~ 1.7.2 `yarl/_quoting_c.c` ships as a Cython build artifact, a
      candidate not enabled
    - 1.5.0 ~ 1.18.3 `*.pyi` stubs ship, candidates not enabled
    """


@cleanup_rule('pysocks')
def cleanup_pysocks(root, version):
    """
    Remove nothing of pysocks: the wheel holds two modules only.

    Tested versions: 1.7.1

    - 1.7.1 the only wheel release, top-level `socks.py` and `sockshandler.py`
    """


@cleanup_rule('truststore')
def cleanup_truststore(root, version):
    """
    Remove nothing of truststore: the wheel ships no file the runtime skips.

    Tested versions: 0.1.0 ~ 0.10.5

    - 0.1.0 ~ 0.10.5 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('pyjwt')
def cleanup_pyjwt(root, version):
    """
    Remove nothing of pyjwt: the wheel ships no file the runtime skips.

    Tested versions: 2.0.0 ~ 2.15.1

    - 2.0.0 ~ 2.15.1 no tests, docs, stubs or C sources in the wheel
    """


@cleanup_rule('pyzmq')
def cleanup_pyzmq(root, version):
    """
    Remove the tests of pyzmq, keep the ZeroMQ bindings.

    Tested versions: 19.0.0 ~ 27.3.0

    - 19.0.0 ~ 27.3.0 `zmq/tests` ships in every release (35 ~ 38 test files,
      only `__init__.py` since 26.1.0), not imported outside the tests
    - 19.0.0 ~ 27.3.0 the C headers and sources stay: the cffi backend reads
      `_verify.c` and `_cdefs.h` at runtime in 19.0.0 ~ 20.0.0

    Args:
        root (CleanupPath): Root and tree to clean
        version (str): Version of pyzmq, e.g. '22.3.0'
    """
    # The test suite of pyzmq, not imported outside the tests
    (root / 'zmq/tests').folder_rmtree()
    # The anchor: the package of the bindings
    (root / 'zmq/__init__.py').must_exist()


@cleanup_rule('zerorpc')
def cleanup_zerorpc(root, version):
    """
    Remove nothing of zerorpc: the wheel ships no file the runtime skips.

    Tested versions: 0.6.3

    - 0.6.3 the only wheel release, no tests, docs, stubs or C sources
    """
