"""
Tests for the wheel selection of a download (select_wheels).

The selection is a pure function of the links of an index page and the target
interpreter, so the cases are index pages of the tests and a fixed target.
"""
import pytest

from alasio.deploy.pip_download._link import parse_links
from alasio.deploy.pip_download._target_python import TargetPython
from alasio.deploy.pip_download.pypi_file import WheelNotFoundError, select_wheels
from alasio.logger import logger

PAGE_URL = 'https://mirror.example/simple/numpy/'
PY38_WIN = TargetPython(py_version_info=(3, 8, 10), platforms=['win_amd64'])


def make_links(*entries):
    """
    Build the links of an index page of the tests.

    Args:
        *entries (dict): One per link, the keys: filename, and the optional
            yanked, requires_python and sha256

    Returns:
        list[Link]: The links of the page
    """
    anchors = []
    for entry in entries:
        attrs = f' href="{entry["filename"]}#sha256={entry.get("sha256", "a" * 64)}"'
        if 'yanked' in entry:
            attrs += f' data-yanked="{entry["yanked"]}"'
        if 'requires_python' in entry:
            attrs += f' data-requires-python="{entry["requires_python"]}"'
        anchors.append(f'<a{attrs}>{entry["filename"]}</a>')
    page = f'<html><body>{"".join(anchors)}</body></html>'
    return parse_links(page.encode('utf-8'), PAGE_URL)


def filenames(candidates):
    """
    Returns:
        list[str]: The filenames of the selected candidates, in order
    """
    return [candidate.filename for candidate in candidates]


# the page of the selection tests: the wheels of two versions and two projects
PAGE = (
    {'filename': 'numpy-2.1.0-cp312-cp312-win_amd64.whl', 'requires_python': '>=3.12'},
    {'filename': 'numpy-2.1.0-cp38-cp38-win_amd64.whl'},
    {'filename': 'numpy-2.1.0-cp38-cp38-manylinux_2_17_x86_64.whl'},
    {'filename': 'numpy-2.1.0-py3-none-any.whl'},
    {'filename': 'numpy-2.1.0-py3-none-any.whl.metadata'},
    {'filename': 'numpy-2.0.0-cp38-cp38-win_amd64.whl'},
    {'filename': 'other-2.1.0-cp38-cp38-win_amd64.whl'},
)


class TestSelectModes:
    """The mode decides the candidate set."""

    @pytest.fixture
    def links(self):
        return make_links(*PAGE)

    def test_current(self, links):
        assert filenames(select_wheels(links, 'numpy', '2.1.0', 'current', PY38_WIN)) == [
            'numpy-2.1.0-cp38-cp38-win_amd64.whl',
            'numpy-2.1.0-py3-none-any.whl',
        ]

    def test_current_other_interpreter(self, links):
        target = TargetPython(py_version_info=(3, 12, 0), platforms=['win_amd64'])
        assert filenames(select_wheels(links, 'numpy', '2.1.0', 'current', target)) == [
            'numpy-2.1.0-cp312-cp312-win_amd64.whl',
            'numpy-2.1.0-py3-none-any.whl',
        ]

    def test_current_other_platform(self, links):
        target = TargetPython(py_version_info=(3, 8, 10), platforms=['manylinux_2_17_x86_64'])
        assert filenames(select_wheels(links, 'numpy', '2.1.0', 'current', target)) == [
            'numpy-2.1.0-cp38-cp38-manylinux_2_17_x86_64.whl',
            'numpy-2.1.0-py3-none-any.whl',
        ]

    def test_current_requires_python(self, links):
        # the cp312 wheel declares >=3.12, a 3.8 target does not get it
        assert 'numpy-2.1.0-cp312-cp312-win_amd64.whl' not in filenames(
            select_wheels(links, 'numpy', '2.1.0', 'current', PY38_WIN))

    def test_py3_any(self, links):
        assert filenames(select_wheels(links, 'numpy', '2.1.0', 'py3-any', PY38_WIN)) == [
            'numpy-2.1.0-py3-none-any.whl',
        ]

    def test_all(self, links):
        assert filenames(select_wheels(links, 'numpy', '2.1.0', 'all', PY38_WIN)) == [
            'numpy-2.1.0-cp312-cp312-win_amd64.whl',
            'numpy-2.1.0-cp38-cp38-manylinux_2_17_x86_64.whl',
            'numpy-2.1.0-cp38-cp38-win_amd64.whl',
            'numpy-2.1.0-py3-none-any.whl',
        ]


class TestSelectFilters:
    """The name, the version and the file type of a link."""

    @pytest.fixture
    def links(self):
        return make_links(*PAGE)

    def test_name_any_style(self, links):
        assert filenames(select_wheels(links, 'NumPy', '2.1.0', 'py3-any')) == [
            'numpy-2.1.0-py3-none-any.whl',
        ]

    def test_version_equal(self, links):
        # 2.1 and 2.1.0 are the same version
        assert filenames(select_wheels(links, 'numpy', '2.1', 'py3-any')) == [
            'numpy-2.1.0-py3-none-any.whl',
        ]

    def test_other_version(self, links):
        assert filenames(select_wheels(links, 'numpy', '2.0.0', 'current', PY38_WIN)) == [
            'numpy-2.0.0-cp38-cp38-win_amd64.whl',
        ]

    def test_pure_python3_of_any_minor(self):
        links = make_links(
            {'filename': 'foo-1.0-py38-none-any.whl'},
            {'filename': 'foo-1.0-py2-none-any.whl'},
            {'filename': 'foo-1.0-py2.py3-none-any.whl'},
            {'filename': 'foo-1.0-cp38-none-any.whl'},
        )
        assert filenames(select_wheels(links, 'foo', '1.0', 'py3-any')) == [
            'foo-1.0-py2.py3-none-any.whl',
            'foo-1.0-py38-none-any.whl',
        ]


class TestSelectOrder:
    """The preference of the wheels a mode selects, most preferred first."""

    def test_the_tag_preference_wins(self):
        """A compiled wheel of the platform is preferred over the pure python
        fallback of one version, the rule of PEP 425."""
        links = make_links(
            {'filename': 'foo-1.0-py3-none-any.whl'},
            {'filename': 'foo-1.0-cp38-cp38-win_amd64.whl'},
        )
        assert filenames(select_wheels(links, 'foo', '1.0', 'current', PY38_WIN)) == [
            'foo-1.0-cp38-cp38-win_amd64.whl',
            'foo-1.0-py3-none-any.whl',
        ]

    def test_the_greatest_build_tag_wins(self):
        """Of two files of one tag, the one with the greater build number is
        preferred, the rule of PEP 427 that pip follows."""
        links = make_links(
            {'filename': 'foo-1.0-1-cp38-cp38-win_amd64.whl'},
            {'filename': 'foo-1.0-2-cp38-cp38-win_amd64.whl'},
        )
        assert filenames(select_wheels(links, 'foo', '1.0', 'current', PY38_WIN)) == [
            'foo-1.0-2-cp38-cp38-win_amd64.whl',
            'foo-1.0-1-cp38-cp38-win_amd64.whl',
        ]

    def test_a_build_tag_wins_over_none(self):
        """A file that carries a build number is preferred over one that does
        not, whatever the digits of the filename."""
        links = make_links(
            {'filename': 'foo-1.0-1-cp38-cp38-win_amd64.whl'},
            {'filename': 'foo-1.0-cp38-cp38-win_amd64.whl'},
        )
        assert filenames(select_wheels(links, 'foo', '1.0', 'current', PY38_WIN)) == [
            'foo-1.0-1-cp38-cp38-win_amd64.whl',
            'foo-1.0-cp38-cp38-win_amd64.whl',
        ]

    def test_the_tag_preference_wins_over_the_build_tag(self):
        """A greater build tag does not lift a pure python wheel above the
        compiled wheel of the platform: the tag preference is the first rule,
        as it is in pip."""
        links = make_links(
            {'filename': 'foo-1.0-9-py3-none-any.whl'},
            {'filename': 'foo-1.0-cp38-cp38-win_amd64.whl'},
        )
        assert filenames(select_wheels(links, 'foo', '1.0', 'current', PY38_WIN)) == [
            'foo-1.0-cp38-cp38-win_amd64.whl',
            'foo-1.0-9-py3-none-any.whl',
        ]

    def test_the_other_modes_order_by_filename(self):
        """The build tag orders the answer of `current` only: the modes that
        serve a pack build and an archive answer in the filename order."""
        links = make_links(
            {'filename': 'foo-1.0-2-py3-none-any.whl'},
            {'filename': 'foo-1.0-1-py3-none-any.whl'},
            {'filename': 'foo-1.0-py3-none-any.whl'},
        )
        expected = [
            'foo-1.0-1-py3-none-any.whl',
            'foo-1.0-2-py3-none-any.whl',
            'foo-1.0-py3-none-any.whl',
        ]
        assert filenames(select_wheels(links, 'foo', '1.0', 'py3-any', PY38_WIN)) == expected
        assert filenames(select_wheels(links, 'foo', '1.0', 'all', PY38_WIN)) == expected


# One version published for many interpreters and platforms: a compiled wheel
# of another interpreter and of another platform, three abi3 wheels (the abi
# version of the target down to an older one with the same abi), the
# interpreter-only fallbacks of the platform and the pure python wheels, and a
# second build of the compiled wheel of the target. The answer of pip for the
# same page on the target of the tests (python 3.8, win_amd64) is the order of
# test_the_compiled_wheels_of_one_version.
COMPLEX_PAGE = (
    {'filename': 'foo-1.0-cp312-cp312-win_amd64.whl'},
    {'filename': 'foo-1.0-cp38-cp38-win_amd64.whl'},
    {'filename': 'foo-1.0-2-cp38-cp38-win_amd64.whl'},
    {'filename': 'foo-1.0-cp38-abi3-win_amd64.whl'},
    {'filename': 'foo-1.0-cp37-abi3-win_amd64.whl'},
    {'filename': 'foo-1.0-cp36-abi3-win_amd64.whl'},
    {'filename': 'foo-1.0-cp38-none-win_amd64.whl'},
    {'filename': 'foo-1.0-cp38-cp38-manylinux_2_17_x86_64.whl'},
    {'filename': 'foo-1.0-py3-none-any.whl'},
    {'filename': 'foo-1.0-py2.py3-none-any.whl'},
)


class TestSelectComplexPage:
    """A page that publishes one version for many interpreters and platforms."""

    @pytest.fixture
    def links(self):
        return make_links(*COMPLEX_PAGE)

    def test_the_compiled_wheels_of_one_version(self, links):
        """The answer of `current`, most preferred first: the compiled wheel of
        the target, the greatest build tag first; then the abi3 wheels, the abi
        version of the target first and the older ones after it; then the pure
        python wheels. The compiled wheels of another interpreter and of
        another platform are not candidates at all."""
        assert filenames(select_wheels(links, 'foo', '1.0', 'current', PY38_WIN)) == [
            'foo-1.0-2-cp38-cp38-win_amd64.whl',
            'foo-1.0-cp38-cp38-win_amd64.whl',
            'foo-1.0-cp38-abi3-win_amd64.whl',
            'foo-1.0-cp38-none-win_amd64.whl',
            'foo-1.0-cp37-abi3-win_amd64.whl',
            'foo-1.0-cp36-abi3-win_amd64.whl',
            'foo-1.0-py2.py3-none-any.whl',
            'foo-1.0-py3-none-any.whl',
        ]

    def test_the_pure_python_wheels(self, links):
        """`py3-any` of the page: the pure python wheels only, the compiled
        wheels of the same version are not candidates."""
        assert filenames(select_wheels(links, 'foo', '1.0', 'py3-any', PY38_WIN)) == [
            'foo-1.0-py2.py3-none-any.whl',
            'foo-1.0-py3-none-any.whl',
        ]

    def test_every_wheel(self, links):
        """`all` of the page: every wheel of the version, the ones of another
        interpreter and of another platform included, in the filename order."""
        assert filenames(select_wheels(links, 'foo', '1.0', 'all', PY38_WIN)) == [
            'foo-1.0-2-cp38-cp38-win_amd64.whl',
            'foo-1.0-cp312-cp312-win_amd64.whl',
            'foo-1.0-cp36-abi3-win_amd64.whl',
            'foo-1.0-cp37-abi3-win_amd64.whl',
            'foo-1.0-cp38-abi3-win_amd64.whl',
            'foo-1.0-cp38-cp38-manylinux_2_17_x86_64.whl',
            'foo-1.0-cp38-cp38-win_amd64.whl',
            'foo-1.0-cp38-none-win_amd64.whl',
            'foo-1.0-py2.py3-none-any.whl',
            'foo-1.0-py3-none-any.whl',
        ]


class TestSelectYanked:
    """The yanked files, PEP 592."""

    def test_yanked_skipped(self):
        links = make_links(
            {'filename': 'foo-1.0-py3-none-any.whl', 'yanked': 'broken'},
            {'filename': 'foo-1.0-py2.py3-none-any.whl'},
        )
        assert filenames(select_wheels(links, 'foo', '1.0', 'py3-any')) == [
            'foo-1.0-py2.py3-none-any.whl',
        ]

    def test_all_yanked_accepted(self):
        links = make_links({'filename': 'foo-1.0-py3-none-any.whl', 'yanked': 'broken'})
        with logger.mock_capture_writer() as capture:
            selected = select_wheels(links, 'foo', '1.0', 'py3-any')
        assert filenames(selected) == ['foo-1.0-py3-none-any.whl']
        assert capture.concat() == (
            'WARNING | Every wheel of "foo==1.0" that matches "py3-any" is yanked: '
            'foo-1.0-py3-none-any.whl\n')

    def test_all_keeps_yanked(self):
        links = make_links({'filename': 'foo-1.0-py3-none-any.whl', 'yanked': 'broken'})
        with logger.mock_capture_writer() as capture:
            selected = select_wheels(links, 'foo', '1.0', 'all')
        assert filenames(selected) == ['foo-1.0-py3-none-any.whl']
        assert capture.concat() == (
            'INFO | Yanked wheels of "foo==1.0" are kept: foo-1.0-py3-none-any.whl\n')


class TestSelectRequiresPython:
    """The `data-requires-python` of a link."""

    def test_unsatisfied_skipped(self):
        links = make_links(
            {'filename': 'foo-1.0-cp38-cp38-win_amd64.whl', 'requires_python': '>=3.9'},
            {'filename': 'foo-1.0-py3-none-any.whl', 'requires_python': '>=3.8'},
        )
        assert filenames(select_wheels(links, 'foo', '1.0', 'current', PY38_WIN)) == [
            'foo-1.0-py3-none-any.whl',
        ]

    def test_invalid_value_kept(self):
        # a broken specifier of an index does not hide the file, like pip
        links = make_links(
            {'filename': 'foo-1.0-py3-none-any.whl', 'requires_python': 'lolwat'})
        original = logger._level
        logger.set_level('DEBUG')
        try:
            with logger.mock_capture_writer() as capture:
                selected = select_wheels(links, 'foo', '1.0', 'current', PY38_WIN)
        finally:
            logger.set_level(original)
        assert filenames(selected) == ['foo-1.0-py3-none-any.whl']
        assert capture.concat() == (
            'DEBUG | Ignoring invalid Requires-Python of "foo-1.0-py3-none-any.whl": '
            "'lolwat', Invalid specifier: 'lolwat'\n")

    def test_not_evaluated_by_the_other_modes(self):
        links = make_links(
            {'filename': 'foo-1.0-py3-none-any.whl', 'requires_python': '>=99'})
        assert filenames(select_wheels(links, 'foo', '1.0', 'py3-any')) == [
            'foo-1.0-py3-none-any.whl',
        ]
        assert filenames(select_wheels(links, 'foo', '1.0', 'all')) == [
            'foo-1.0-py3-none-any.whl',
        ]


class TestSelectErrors:
    """The failure of a selection."""

    def test_no_version(self):
        links = make_links({'filename': 'foo-1.0-py3-none-any.whl'})
        with pytest.raises(WheelNotFoundError) as e:
            select_wheels(links, 'foo', '2.0', 'py3-any')
        assert str(e.value) == 'No wheel of "foo==2.0" in the index'

    def test_no_mode_match(self):
        links = make_links({'filename': 'foo-1.0-cp38-cp38-win_amd64.whl'})
        with pytest.raises(WheelNotFoundError) as e:
            select_wheels(links, 'foo', '1.0', 'py3-any')
        assert str(e.value) == (
            'No wheel of "foo==1.0" matches "py3-any", the version has: '
            'foo-1.0-cp38-cp38-win_amd64.whl')

    def test_empty_index(self):
        with pytest.raises(WheelNotFoundError) as e:
            select_wheels([], 'foo', '1.0', 'current', PY38_WIN)
        assert str(e.value) == 'No wheel of "foo==1.0" in the index'

    def test_invalid_mode(self):
        with pytest.raises(ValueError) as e:
            select_wheels([], 'foo', '1.0', 'everything')
        assert str(e.value) == (
            "Invalid download mode: 'everything', expected one of ('current', 'py3-any', 'all')")

    def test_invalid_version(self):
        with pytest.raises(WheelNotFoundError) as e:
            select_wheels([], 'foo', 'not-a-version', 'py3-any')
        assert str(e.value) == (
            'Invalid version of "foo": \'not-a-version\', Invalid version: \'not-a-version\'')
