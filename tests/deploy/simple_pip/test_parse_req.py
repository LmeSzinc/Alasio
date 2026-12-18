"""
Tests for the requirements parser of the client: Requirements.

The parser takes the content of a requirements file and provides the
requirements pinned to an exact version as dict_deps: a dict of the PEP 503
normalized name to the version, see parse_req. A declaration that does not
pin a version (a range, a wildcard, a bare name, a URL, a local path, a pip
option) is skipped, and two different versions of one name raise a ValueError.
"""
import re
from pathlib import Path

import pytest

from alasio.deploy.simple_pip import parse_req
from alasio.deploy.simple_pip.parse_req import DepInfo, Requirements
from alasio.deploy.simple_pip.pip_list import PipList
from alasio.ext.cache import InstanceCacheOperation
from alasio.logger import logger
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

# Root of the tests, a site-packages look-alike
SITE = '/env/Lib/site-packages'


def parse_requirements(content):
    """
    dict_deps of a requirements content.

    Returns:
        dict[str, str]: PEP 503 normalized name -> exact version
    """
    return Requirements(content).dict_deps


def parse_dep_infos(content):
    """
    dict_pins of a requirements content.

    Returns:
        dict[str, DepInfo]: PEP 503 normalized name -> pin and source
    """
    return Requirements(content).dict_pins


class TestParsePin:
    @pytest.mark.parametrize('line, expected', [
        # a plain pin
        ('httpx==0.28.1', {'httpx': '0.28.1'}),
        ('httpx == 0.28.1', {'httpx': '0.28.1'}),
        # the extras are not part of the name
        ('httpx[cli,http2]==0.28.1', {'httpx': '0.28.1'}),
        # the name is normalized, PEP 503
        ('PyYAML==6.0.1', {'pyyaml': '6.0.1'}),
        ('ruamel.yaml==0.18.6', {'ruamel-yaml': '0.18.6'}),
        ('opencv-python-headless==4.10.0.84', {'opencv-python-headless': '4.10.0.84'}),
        # an environment marker is not evaluated, the pin is read as it is
        ('httpx==0.28.1; python_version < "3.9"', {'httpx': '0.28.1'}),
        ('httpx==0.28.1 ;python_version<"3.9"', {'httpx': '0.28.1'}),
        ('pywin32==306 ; sys_platform == "win32"', {'pywin32': '306'}),
        # the version forms of PEP 440 and the legacy ones
        ('foo==1.0rc1', {'foo': '1.0rc1'}),
        ('foo==1.0.post1', {'foo': '1.0.post1'}),
        ('foo==1.0.dev0', {'foo': '1.0.dev0'}),
        ('foo==1!2.0', {'foo': '1!2.0'}),
        ('foo==1.0+local.1', {'foo': '1.0+local.1'}),
        ('foo==1.0-1', {'foo': '1.0-1'}),
    ])
    def test_pin(self, line, expected):
        """A requirement pinned to an exact version is parsed."""
        assert parse_requirements(line) == expected


class TestNotPinned:
    @pytest.mark.parametrize('line', [
        # a range, no version is pinned
        'httpx',
        'httpx>=0.28.1',
        'httpx<=0.28.1',
        'httpx>0.28.1',
        'httpx<0.29',
        'httpx~=0.28.1',
        'httpx!=0.28.1',
        'httpx>=0.27,<0.29',
        # a wildcard is not one version
        'httpx==0.28.*',
        # arbitrary equality is not a version pin
        'httpx===0.28.1',
        # a URL and a local path, no version is pinned
        'httpx @ https://example.com/httpx-0.28.1-py3-none-any.whl',
        'https://example.com/httpx-0.28.1-py3-none-any.whl',
        './wheels/httpx-0.28.1-py3-none-any.whl',
        # pip options
        '--index-url https://mirrors.aliyun.com/pypi/simple',
        '--extra-index-url=https://example.com/simple',
        '--find-links ./wheels',
        '--trusted-host example.com',
        '-r base.txt',
        '-rbase.txt',
        '-c constraints.txt',
        '-e .',
        # a text without a digit is not a version
        'httpx==dev',
    ])
    def test_not_pinned(self, line):
        """A declaration that does not pin an exact version is skipped."""
        assert parse_requirements(line) == {}

    def test_comment_after_whitespace(self):
        """A '#' that does not follow a whitespace is not a comment."""
        assert parse_requirements('httpx==0.28.1#comment') == {}


class TestFileForm:
    def test_file(self):
        """The lines of a file are parsed one by one, into one result."""
        content = """\
# requirements.txt
httpx==0.28.1
pyyaml==6.0.1  # a comment, the pin is kept
# httpx==0.27.0

--index-url https://mirrors.aliyun.com/pypi/simple
msgspec>=0.18.6,<=0.22.0
"""
        assert parse_requirements(content) == {'httpx': '0.28.1', 'pyyaml': '6.0.1'}

    def test_line_continuation(self):
        """A line that ends with a '\\' continues on the next line, e.g. the --hash lines."""
        content = """\
certifi==2024.2.2 \\
    --hash=sha256:aaaa \\
    --hash=sha256:bbbb
charset-normalizer==3.3.2 \\
    --hash=sha256:cccc

    # via requests
"""
        assert parse_requirements(content) == {
            'certifi': '2024.2.2',
            'charset-normalizer': '3.3.2',
        }

    def test_options(self):
        """The options after a requirement are not part of it."""
        assert parse_requirements('httpx==0.28.1 --hash=sha256:dddd') == {'httpx': '0.28.1'}
        assert parse_requirements(
            'httpx==0.28.1 ; python_version < "3.9" --hash=sha256:dddd') == {'httpx': '0.28.1'}

    def test_include(self):
        """A '-r' include is not followed, the caller reads the included file."""
        assert parse_requirements('-r deploy/requirements.txt\nhttpx==0.28.1') == {'httpx': '0.28.1'}

    def test_crlf(self):
        """A file with CRLF line endings is parsed like a LF one."""
        assert parse_requirements('httpx==0.28.1\r\npyyaml==6.0.1\r\n') == {
            'httpx': '0.28.1',
            'pyyaml': '6.0.1',
        }

    def test_cr(self):
        """A file with the CR line endings of an old Mac is parsed."""
        assert parse_requirements('httpx==0.28.1\rpyyaml==6.0.1\r') == {
            'httpx': '0.28.1',
            'pyyaml': '6.0.1',
        }

    def test_bom(self):
        """A UTF-8 BOM is not part of the first requirement."""
        assert parse_requirements('\ufeffhttpx==0.28.1') == {'httpx': '0.28.1'}

    def test_empty(self):
        """A file without a requirement has no pin."""
        assert parse_requirements('') == {}
        assert parse_requirements('\n  \n# comment\n') == {}


class TestDictDeps:
    def test_normalized_keys(self):
        """The keys of the pins are the dist-key of a pack, PEP 503."""
        content = """\
PyYAML==6.0.1
ruamel.yaml==0.18.6
typing-extensions==4.12.2
"""
        assert parse_requirements(content) == {
            'pyyaml': '6.0.1',
            'ruamel-yaml': '0.18.6',
            'typing-extensions': '4.12.2',
        }

    def test_cached(self):
        """dict_deps is parsed on the first read and cached on the parser."""
        parser = Requirements('httpx==0.28.1')
        assert parser.dict_deps == {'httpx': '0.28.1'}
        assert parser.dict_deps is parser.dict_deps

    def test_duplicated(self):
        """The same pin twice is one entry."""
        assert parse_requirements('httpx==0.28.1\nhttpx==0.28.1') == {'httpx': '0.28.1'}

    def test_duplicated_spelling(self):
        """Two spellings of one name with the same version are one entry."""
        assert parse_requirements('ruamel.yaml==0.18.6\nruamel-yaml==0.18.6') == {
            'ruamel-yaml': '0.18.6',
        }

    def test_conflicting(self):
        """Two different versions keep the first, the later one is a warning."""
        parser = Requirements('httpx==0.28.1\nhttpx==0.28.2')
        with logger.mock_capture_writer() as capture:
            assert parser.dict_deps == {'httpx': '0.28.1'}
        assert capture.concat() == """\
WARNING | Conflicting versions of "httpx" in the requirements: "0.28.1" and "0.28.2", keeping "0.28.1"
"""

    def test_conflicting_normalized(self):
        """The conflict is checked on the normalized name."""
        content = 'PyYAML==6.0.1\npyyaml==6.0.2'
        with logger.mock_capture_writer() as capture:
            assert parse_requirements(content) == {'pyyaml': '6.0.1'}
        assert capture.concat() == """\
WARNING | Conflicting versions of "pyyaml" in the requirements: "6.0.1" and "6.0.2", keeping "6.0.1"
"""


class TestSharedRules:
    """The requirement text rules the release side reuses (alasio.deploy_dev.pack_server.parse_dep)."""

    def test_parse_requirement_keeps_the_name_as_written(self):
        """The pin holds the name as written, the caller normalizes it."""
        assert parse_req.parse_requirement('PyYAML[cli]==6.0.1; python_version < "3.9"') == (
            'PyYAML',
            '6.0.1',
        )

    def test_parse_requirement_of_a_declaration_without_pin(self):
        """A declaration that pins no exact version has no pin."""
        assert parse_req.parse_requirement('PyYAML>=6.0.1') is None


class TestFromLine:
    """The whole requirement text: ranges, extras and markers included."""

    def test_a_plain_name(self):
        assert parse_req.RequirementSpec.from_line('numpy') == parse_req.RequirementSpec(name='numpy')

    def test_a_range(self):
        spec = parse_req.RequirementSpec.from_line('numpy>=1.24,<2')

        assert spec.name == 'numpy'
        # the text is kept as it is written, the parsed form is `specifiers`
        assert spec.specifier == '>=1.24,<2'
        assert str(spec.specifiers) == '<2,>=1.24'

    def test_an_exact_pin_with_extras(self):
        spec = parse_req.RequirementSpec.from_line('alasio[backend,image]==2.0.3')

        assert spec == parse_req.RequirementSpec(
            name='alasio', extras=('backend', 'image'), specifier='==2.0.3')

    def test_the_name_is_kept_as_written(self):
        assert parse_req.RequirementSpec.from_line('PyYAML==6.0').name == 'PyYAML'

    def test_a_marker_is_kept_as_written(self):
        spec = parse_req.RequirementSpec.from_line('colorama; sys_platform == "win32"')

        assert spec.marker == 'sys_platform == "win32"'
        assert spec.specifier == ''

    def test_every_operator_of_pep440(self):
        for operator in ('==', '!=', '<=', '>=', '<', '>', '~=', '==='):
            specifier = f'{operator}1.2.3'
            assert parse_req.RequirementSpec.from_line(f'demo{specifier}').specifier == specifier

    def test_a_wildcard(self):
        assert parse_req.RequirementSpec.from_line('demo==1.2.*').specifier == '==1.2.*'

    def test_the_parenthesized_form(self):
        """The legacy metadata of a distribution writes the specifier in parentheses."""
        spec = parse_req.RequirementSpec.from_line('deprecation (<3.0,>=2.0.6)')

        assert spec == parse_req.RequirementSpec(
            name='deprecation', specifier='<3.0,>=2.0.6')

    def test_the_parenthesized_form_of_a_bare_name(self):
        assert parse_req.RequirementSpec.from_line('demo ()') == parse_req.RequirementSpec(name='demo')

    def test_a_direct_reference(self):
        spec = parse_req.RequirementSpec.from_line(
            'demo @ https://example.com/demo-1.0-py3-none-any.whl')

        assert spec.url == 'https://example.com/demo-1.0-py3-none-any.whl'
        assert spec.specifier == ''

    def test_a_direct_reference_with_extras_and_a_marker(self):
        spec = parse_req.RequirementSpec.from_line(
            'demo[cli] @ git+https://example.com/demo.git ; python_version < "3.9"')

        assert spec.extras == ('cli',)
        assert spec.url == 'git+https://example.com/demo.git'
        assert spec.marker == 'python_version < "3.9"'

    @pytest.mark.parametrize('text', [
        '',
        '--hash=sha256:abcdef',
        '-r base.txt',
        'not a requirement !',
        'demo>>>1.2',
        'demo[bad extra]==1.0',
        'demo-==1.0',
        # an empty specifier in the set, which packaging rejects too
        'demo>=1.0,,<2.0',
        'demo>=1.0,',
        # a union of ranges, which a PEP 440 specifier cannot express
        'demo>=1.0,<2.0||>=3.0',
    ])
    def test_not_a_requirement(self, text):
        assert parse_req.RequirementSpec.from_line(text) is None

    def test_the_conjunction_of_the_question(self):
        """A range with an exclusion is one specifier set, in every order."""
        spec = parse_req.RequirementSpec.from_line('demo>=1.0,<2.0,!=1.4.1')

        assert spec.specifier == '>=1.0,<2.0,!=1.4.1'
        assert spec.pin_version is None
        assert str(spec.specifiers) == '!=1.4.1,<2.0,>=1.0'


class TestPinVersion:
    """The version a requirement pins exactly, the cached property of it."""

    @pytest.mark.parametrize('specifier, expected', [
        ('==0.28.1', '0.28.1'),
        ('==1!2.0+local.1', '1!2.0+local.1'),
        ('== 0.28.1', '0.28.1'),
        # the text of the same specifier repeated is one pin, a set of two is
        # one constraint
        ('==1.0,==1.0', '1.0'),
        ('', None),
        ('>=0.28.1', None),
        ('<=0.28.1', None),
        ('~=0.28.0', None),
        ('!=0.28.1', None),
        ('===0.28.1', None),
        ('==1.2.*', None),
        ('==1.0,==2.0', None),
        ('>=1.0,<2.0', None),
        ('!=1.4.1,<2.0,>=1.0', None),
    ])
    def test_pin_version(self, specifier, expected):
        spec = parse_req.RequirementSpec.from_line(f'demo{specifier}')

        assert spec is not None, specifier
        assert spec.pin_version == expected

    @pytest.mark.parametrize('specifier, expected', [
        # the shapes of a version, PEP 440
        ('==1.0.post1.dev2', '1.0.post1.dev2'),
        ('==1.0-1', '1.0-1'),
        ('==1.0rc2', '1.0rc2'),
        ('==v1.0', 'v1.0'),
        ('==1.0.0', '1.0.0'),
        # the text is no version
        ('==1.2*', None),
        ('==1.2.*', None),
        ('==', None),
        ('==1.0.', None),
        ('==.1.0', None),
        ('==1.0-', None),
        ('==1.0_', None),
        ('==1.0..1', None),
        ('==1.0+', None),
        ('==dev', None),
        ('==1.0,', None),
    ])
    def test_pin_version_of_the_text(self, specifier, expected):
        """The version is read from the text, not from a parsed constraint: a
        text no specifier parser accepts pins nothing either."""
        spec = parse_req.RequirementSpec(name='demo', specifier=specifier)

        assert spec.pin_version == expected

    def test_it_is_cached(self):
        """The version is read once and kept on the requirement."""
        spec = parse_req.RequirementSpec.from_line('demo==1.0')

        assert spec.pin_version == '1.0'
        assert 'pin_version' in spec.__dict__

    def test_an_exact_pin_is_read_from_the_text(self):
        """An exact pin of a plain release version needs no constraint parse:
        the version is fixed by the text, so the specifier set stays unread."""
        spec = parse_req.RequirementSpec.from_line('demo==1.0')

        assert spec.pin_version == '1.0'
        assert 'specifiers' not in spec.__dict__

    def test_a_range_is_read_by_the_parser(self):
        """A range pins nothing, and its text is read by the specifier set."""
        spec = parse_req.RequirementSpec.from_line('demo>=1.0,<2.0')

        assert spec.pin_version is None
        assert 'specifiers' in spec.__dict__


class TestSpecs:
    """The requirements of a file, the ranges included."""

    def test_a_range_is_kept(self):
        parser = parse_req.Requirements('numpy>=1.24\nhttpx==0.28.1\n')

        assert parser.specs == [
            parse_req.RequirementSpec(name='numpy', specifier='>=1.24'),
            parse_req.RequirementSpec(name='httpx', specifier='==0.28.1'),
        ]

    def test_the_annotations_and_options_are_not_requirements(self):
        content = """\
--extra-index-url https://example.com/simple
httpx==0.28.1
    # via demo (pyproject.toml)
    # from https://pypi.org/simple
"""
        parser = parse_req.Requirements(content)

        assert [spec.name for spec in parser.specs] == ['httpx']

    def test_the_pins_are_the_exact_ones(self):
        parser = parse_req.Requirements('numpy>=1.24\nruff==0.16.0\n')

        assert parser.dict_deps == {'ruff': '0.16.0'}
        assert [spec.name for spec in parser.specs] == ['numpy', 'ruff']

    def test_a_line_that_is_not_a_requirement_is_skipped(self):
        parser = parse_req.Requirements('not a requirement !\nhttpx==0.28.1\n')

        assert [spec.name for spec in parser.specs] == ['httpx']


class TestWithPipList:
    def test_the_keys_find_the_installed_distributions(self, fs):
        """The keys of the pins are the dist-key of the installed distributions."""
        fs.create_file(
            f'{SITE}/ruamel_yaml-0.18.6.dist-info/METADATA',
            contents='Metadata-Version: 2.1\nName: ruamel.yaml\nVersion: 0.18.6\n\n',
        )
        pins = parse_requirements('ruamel.yaml==0.18.6')
        installed = PipList(SITE).list()
        assert pins == {'ruamel-yaml': '0.18.6'}
        assert list(installed) == list(pins)
        assert installed['ruamel-yaml'].version == pins['ruamel-yaml']


class TestDependencies:
    def test_no_pip(self):
        """The file is parsed with string work, no pip of any kind is imported nor run."""
        assert 'pip' not in vars(parse_req)
        assert 'importlib' not in vars(parse_req)


class TestDepInfo:
    def test_default_source(self):
        """A DepInfo without a source is a pin of the official PyPI."""
        assert DepInfo('httpx', '0.28.1') == DepInfo('httpx', '0.28.1', '')

    def test_plain_requirements(self):
        """A requirements file without annotations has no source."""
        assert parse_dep_infos('httpx==0.28.1\npyyaml==6.0.1') == {
            'httpx': DepInfo('httpx', '0.28.1', ''),
            'pyyaml': DepInfo('pyyaml', '6.0.1', ''),
        }

    def test_name_normalized(self):
        """The name of a DepInfo is the normalized name, the key of the dict."""
        assert parse_dep_infos('PyYAML==6.0.1') == {
            'pyyaml': DepInfo('pyyaml', '6.0.1', ''),
        }

    def test_views(self):
        """dict_deps and dict_sources are the views of the same pins."""
        content = """\
httpx==0.28.1
    # from https://py38deps.github.io/py38deps/simple/
pyyaml==6.0.1
    # from https://example.com/simple
"""
        parser = Requirements(content)
        assert parser.dict_pins == {
            'httpx': DepInfo(
                'httpx', '0.28.1', 'https://py38deps.github.io/py38deps/simple'),
            'pyyaml': DepInfo('pyyaml', '6.0.1', 'https://example.com/simple'),
        }
        assert parser.dict_deps == {'httpx': '0.28.1', 'pyyaml': '6.0.1'}
        assert parser.dict_sources == {
            'httpx': 'https://py38deps.github.io/py38deps/simple',
            'pyyaml': 'https://example.com/simple',
        }

    def test_cached(self):
        """The pins and their views are parsed on the first read and cached."""
        parser = Requirements('httpx==0.28.1')
        assert parser.dict_deps is parser.dict_deps
        assert parser.dict_pins is parser.dict_pins
        assert parser.dict_sources is parser.dict_sources

    def test_generator_yields_dep_info(self):
        """The pin iterator yields DepInfo objects in the file order."""
        parser = Requirements('httpx==0.28.1\npyyaml==6.0.1\n')
        assert list(parser._iter_dep_info()) == [
            DepInfo('httpx', '0.28.1', ''),
            DepInfo('pyyaml', '6.0.1', ''),
        ]


class TestExtraIndex:
    @pytest.mark.parametrize('content, expected', [
        ('--extra-index-url https://example.com/simple\nhttpx==0.28.1\n',
         'https://example.com/simple'),
        ('--extra-index-url=https://example.com/simple\nhttpx==0.28.1\n',
         'https://example.com/simple'),
        ('--extra-index-url https://example.com/simple\n# a comment\nhttpx==0.28.1\n',
         'https://example.com/simple'),
        ('--extra-index-url https://example.com/simple  # a comment\nhttpx==0.28.1\n',
         'https://example.com/simple'),
        ('\n  \n--extra-index-url https://example.com/simple\n',
         'https://example.com/simple'),
        ('\ufeff--extra-index-url https://example.com/simple\n',
         'https://example.com/simple'),
        ('--extra-index-url https://example.com/simple/\n',
         'https://example.com/simple/'),
    ])
    def test_url(self, content, expected):
        """The URL of the first --extra-index-url is returned."""
        assert Requirements(content).extra_index == expected

    @pytest.mark.parametrize('content', [
        '',
        '\n  \n',
        'httpx==0.28.1\n',
        '--index-url https://example.com/simple\nhttpx==0.28.1\n',
        'httpx==0.28.1\n# --extra-index-url https://example.com/simple\n',
        '--extra-index-url\n',
    ])
    def test_none(self, content):
        """An index-url, a comment or a plain file declares no extra index."""
        assert Requirements(content).extra_index == ''

    def test_cached(self):
        """The property is read on the first access and cached."""
        parser = Requirements('--extra-index-url https://example.com/simple\n')
        assert parser.extra_index is parser.extra_index


class TestAnnotationStyles:
    @pytest.mark.parametrize('content, expected', [
        # uv --annotation-style=split, the real Alas2026 output
        ("""\
anyio==4.15.1
    # via
    #   httpx2
    #   starlette
    # from https://py38deps.github.io/py38deps/simple/
""", 'https://py38deps.github.io/py38deps/simple'),
        # uv --annotation-style=line
        ("""\
anyio==4.15.1
    # via httpx2, starlette
    # from https://py38deps.github.io/py38deps/simple
""", 'https://py38deps.github.io/py38deps/simple'),
        # pip-compile split style, a source annotation
        ("""\
anyio==4.15.1
    # via
    #   httpx2
    #   starlette
    # from https://example.com/simple
""", 'https://example.com/simple'),
        # pip-compile line style, a source annotation
        ("""\
anyio==4.15.1
    # via httpx2, starlette
    # from https://example.com/simple
""", 'https://example.com/simple'),
        # the source annotation before the via annotations
        ("""\
anyio==4.15.1
    # from https://example.com/simple
    # via httpx2, starlette
""", 'https://example.com/simple'),
        # a comment that is not an annotation does not break the association
        ("""\
anyio==4.15.1
    # via
    #   httpx2
    # a comment
    # from https://example.com/simple
    #   starlette
""", 'https://example.com/simple'),
        # an annotation without indentation
        ('anyio==4.15.1\n# from https://example.com/simple\n', 'https://example.com/simple'),
        # an inline from annotation
        ('anyio==4.15.1  # from https://example.com/simple', 'https://example.com/simple'),
    ])
    def test_source(self, content, expected):
        """Every annotation style of uv and pip-compile is read."""
        assert parse_dep_infos(content) == {
            'anyio': DepInfo('anyio', '4.15.1', expected),
        }

    @pytest.mark.parametrize('content', [
        # pip-compile split style without a source
        """\
click==8.1.7
    # via
    #   -r requirements.in
    #   flask
""",
        # pip-compile line style without a source
        """\
click==8.1.7
    # via -r requirements.in, flask
""",
        # the setup.py and pyproject.toml origins of pip-compile
        """\
click==8.1.7
    # via flask (setup.py)
    # via waitress (pyproject.toml)
""",
        # an inline via comment
        'click==8.1.7  # via flask',
        # the header of pip-compile
        """\
#
# This file is autogenerated by pip-compile with Python 3.8
# by the following command:
#
#    pip-compile requirements.in
#
click==8.1.7
""",
    ])
    def test_without_source(self, content):
        """The via annotations and the comments are not a source."""
        assert parse_dep_infos(content) == {
            'click': DepInfo('click', '8.1.7', ''),
        }

    def test_comment_line_is_not_split_again(self):
        """A comment line is one comment, a later '#' is not a new annotation."""
        content = """\
httpx==0.28.1
    # via flask # from https://example.com/simple
"""
        assert parse_dep_infos(content) == {
            'httpx': DepInfo('httpx', '0.28.1', ''),
        }

    def test_inline_comment_is_not_split_again(self):
        """Only the first inline comment is taken, a later '#' is not a new one."""
        content = 'httpx==0.28.1  # via flask  # from https://example.com/simple\n'
        assert parse_dep_infos(content) == {
            'httpx': DepInfo('httpx', '0.28.1', ''),
        }

    def test_blank_line_does_not_end_the_pin(self):
        """A blank line keeps the pin, the annotation can follow it."""
        content = 'httpx==0.28.1\n\n    # from https://example.com/simple\n'
        assert parse_dep_infos(content) == {
            'httpx': DepInfo('httpx', '0.28.1', 'https://example.com/simple'),
        }

    def test_options_do_not_end_the_pin(self):
        """An option line belongs to the file, not to the pin before it."""
        content = """\
httpx==0.28.1
--extra-index-url https://example.com/simple
    # from https://example.com/simple
"""
        assert parse_dep_infos(content) == {
            'httpx': DepInfo('httpx', '0.28.1', 'https://example.com/simple'),
        }

    def test_hash_continuation(self):
        """The --hash lines of a pip-compile output are not part of the pin."""
        content = """\
--extra-index-url https://example.com/simple

certifi==2024.2.2 \\
    --hash=sha256:aaaa \\
    --hash=sha256:bbbb
    # via requests
    # from https://example.com/simple
"""
        assert parse_dep_infos(content) == {
            'certifi': DepInfo('certifi', '2024.2.2', 'https://example.com/simple'),
        }

    def test_real_alas2026_fragment(self):
        """The annotations of the real requirements file are read."""
        content = """\
# This file is generated by `python -m dev_tools.requirements_compile`, do not edit it by hand.
#
# `--index-url https://pypi.org/simple` is not in the file on purpose.

--extra-index-url https://py38deps.github.io/py38deps/simple/

adbutils==0.11.0
    # via
    #   azurlaneautoscript (pyproject.toml)
    #   uiautomator2
    # from https://pypi.org/simple
anyio==4.15.1
    # via
    #   httpx2
    #   starlette
    # from https://py38deps.github.io/py38deps/simple/
av==18.1.0
    # via azurlaneautoscript (pyproject.toml)
    # from https://py38deps.github.io/py38deps/simple/
"""
        assert parse_dep_infos(content) == {
            'adbutils': DepInfo('adbutils', '0.11.0', ''),
            'anyio': DepInfo(
                'anyio', '4.15.1', 'https://py38deps.github.io/py38deps/simple'),
            'av': DepInfo('av', '18.1.0', 'https://py38deps.github.io/py38deps/simple'),
        }


class TestSourceNormalization:
    @pytest.mark.parametrize('annotation, expected', [
        ('https://example.com/simple', 'https://example.com/simple'),
        ('https://example.com/simple/', 'https://example.com/simple'),
        ('https://example.com/simple//', 'https://example.com/simple'),
        ('HTTPS://Example.COM/simple/', 'https://example.com/simple'),
        ('https://example.com:443/simple', 'https://example.com/simple'),
        ('http://example.com:80/simple', 'http://example.com/simple'),
        ('https://example.com:8443/simple/', 'https://example.com:8443/simple'),
        ('https://user:pass@Example.COM/simple/', 'https://user:pass@example.com/simple'),
        ('https://example.com', 'https://example.com'),
        ('https://example.com/', 'https://example.com'),
        ('https://example.com/simple?token=abc', 'https://example.com/simple?token=abc'),
        # the encoding of the path and the query is kept
        ('https://example.com/simple%2Frepo/?token=a%20b',
         'https://example.com/simple%2Frepo?token=a%20b'),
        # a fragment is not part of an index base url
        ('https://example.com/simple/#frag', 'https://example.com/simple'),
        ('http://[::1]:8080/simple/', 'http://[::1]:8080/simple'),
        # a default port is not a part of the identity of an index, an IPv6
        # literal keeps its brackets
        ('https://[::1]:443/simple/', 'https://[::1]/simple'),
    ])
    def test_normalized(self, annotation, expected):
        """The scheme, host, default port and trailing slashes are normalized."""
        content = f'httpx==0.28.1\n    # from {annotation}\n'
        assert parse_dep_infos(content) == {
            'httpx': DepInfo('httpx', '0.28.1', expected),
        }


class TestNormalizeIndexUrl:
    """The url rule the parser and the release side share, see normalize_index_url."""

    @pytest.mark.parametrize('url, expected', [
        ('https://example.com/simple', 'https://example.com/simple'),
        ('https://Example.com/simple/', 'https://example.com/simple'),
        ('HTTPS://Example.COM/simple//', 'https://example.com/simple'),
        ('https://example.com:443/simple', 'https://example.com/simple'),
        ('http://example.com:80/simple/', 'http://example.com/simple'),
        ('https://example.com:8443/simple/', 'https://example.com:8443/simple'),
        ('https://example.com', 'https://example.com'),
        ('https://user:pass@Example.COM/simple/', 'https://user:pass@example.com/simple'),
        ('https://example.com/simple?token=abc', 'https://example.com/simple?token=abc'),
        # the two spellings of one index normalize to one url
        ('https://py38deps.github.io/py38deps/simple/', 'https://py38deps.github.io/py38deps/simple'),
        ('HTTPS://Py38Deps.GitHub.io/py38deps/simple', 'https://py38deps.github.io/py38deps/simple'),
    ])
    def test_normalized(self, url, expected):
        """The scheme and the host are lowercased, the default port and the trailing slash dropped."""
        assert parse_req.normalize_index_url(url) == expected

    @pytest.mark.parametrize('url', [
        '',
        'not a url',
        # not an http(s) url
        'ftp://example.com/simple',
        'file:///wheels/simple',
        'git+https://example.com/repo',
        # no scheme or no host
        'example.com/simple',
        '//example.com/simple',
    ])
    def test_not_an_index(self, url):
        """A text that is not an http(s) url has no normalized form."""
        assert parse_req.normalize_index_url(url) == ''


class TestOfficialSource:
    @pytest.mark.parametrize('annotation', [
        'https://pypi.org/simple',
        'https://pypi.org/simple/',
        'HTTPS://PyPI.ORG/simple',
        'https://pypi.org:443/simple/',
    ])
    def test_undefined(self, annotation):
        """The official PyPI is no source, the download side probes the mirrors."""
        content = f'httpx==0.28.1\n    # from {annotation}\n'
        assert parse_dep_infos(content) == {
            'httpx': DepInfo('httpx', '0.28.1', ''),
        }

    def test_dict_sources(self):
        """The official annotation is not in dict_sources."""
        content = 'httpx==0.28.1\n    # from https://pypi.org/simple\n'
        assert Requirements(content).dict_sources == {'httpx': ''}

    def test_official_does_not_conflict(self):
        """An official annotation is no source, it conflicts with nothing."""
        content = """\
httpx==0.28.1
    # from https://pypi.org/simple
    # from https://example.com/simple
"""
        assert parse_dep_infos(content) == {
            'httpx': DepInfo('httpx', '0.28.1', 'https://example.com/simple'),
        }


class TestUndefinedSource:
    @pytest.mark.parametrize('source', [
        # a distribution file, not an index
        'https://example.com/httpx-0.28.1-py3-none-any.whl',
        'https://example.com/httpx-0.28.1.tar.gz',
        'https://example.com/httpx-0.28.1.zip',
        # a source that is not http(s)
        'file:///wheels/simple',
        'git+https://example.com/repo',
        'ftp://example.com/simple',
        # a malformed source
        'pypi.org/simple',
        'https://',
        'https:///simple',
        'https://example.com:bad/simple',
    ])
    def test_undefined(self, source):
        """A source that is not an index is a warning, the source is undefined."""
        content = f'httpx==0.28.1\n    # from {source}\n'
        with logger.mock_capture_writer() as capture:
            pins = parse_dep_infos(content)
        assert pins == {'httpx': DepInfo('httpx', '0.28.1', '')}
        assert capture.concat() == f"""\
WARNING | The "# from" annotation of "httpx" is not an index url: {source!r}, the source is undefined
"""


class TestUnparseableSource:
    def test_not_a_url(self):
        """A '# from' text that is not a URL is a warning, the pin is official."""
        content = 'httpx==0.28.1\n    # from <unknown>\n'
        with logger.mock_capture_writer() as capture:
            pins = parse_dep_infos(content)
        assert pins == {'httpx': DepInfo('httpx', '0.28.1', '')}
        assert capture.concat() == """\
WARNING | The "# from" annotation of "httpx" is not an index url: '<unknown>', the source is undefined
"""

    def test_from_before_the_first_pin(self):
        """A '# from' without a pin before it is ignored."""
        content = '# from https://pypi.org/simple\nhttpx==0.28.1\n'
        with logger.mock_capture_writer() as capture:
            pins = parse_dep_infos(content)
        assert pins == {'httpx': DepInfo('httpx', '0.28.1', '')}
        assert capture.concat() == ''

    def test_from_after_a_declaration_without_pin(self):
        """A '# from' after a declaration that is not a pin is ignored."""
        content = 'httpx>=0.28.1\n    # from https://pypi.org/simple\npyyaml==6.0.1\n'
        with logger.mock_capture_writer() as capture:
            pins = parse_dep_infos(content)
        assert pins == {'pyyaml': DepInfo('pyyaml', '6.0.1', '')}
        assert capture.concat() == ''

    def test_extra_index_without_provided_source(self):
        """An extra index without a provided source is one summary warning."""
        content = """\
--extra-index-url https://py38deps.github.io/py38deps/simple/
httpx==0.28.1
pyyaml==6.0.1
"""
        with logger.mock_capture_writer() as capture:
            pins = parse_dep_infos(content)
        assert pins == {
            'httpx': DepInfo('httpx', '0.28.1', ''),
            'pyyaml': DepInfo('pyyaml', '6.0.1', ''),
        }
        assert capture.concat() == """\
WARNING | 2 pins have no provided source, treated as official: the requirements file declares the extra index "https://py38deps.github.io/py38deps/simple/"
"""

    def test_extra_index_with_a_provided_source(self):
        """A pin from a provided source suppresses the summary warning."""
        content = """\
--extra-index-url https://py38deps.github.io/py38deps/simple/
httpx==0.28.1
    # from https://example.com/simple
"""
        with logger.mock_capture_writer() as capture:
            pins = parse_dep_infos(content)
        assert pins == {
            'httpx': DepInfo('httpx', '0.28.1', 'https://example.com/simple'),
        }
        assert capture.concat() == ''

    def test_extra_index_with_an_official_source(self):
        """The official PyPI is no provided source, the summary warning stays."""
        content = """\
--extra-index-url https://py38deps.github.io/py38deps/simple/
httpx==0.28.1
    # from https://pypi.org/simple
"""
        with logger.mock_capture_writer() as capture:
            pins = parse_dep_infos(content)
        assert pins == {
            'httpx': DepInfo('httpx', '0.28.1', ''),
        }
        assert capture.concat() == """\
WARNING | 1 pins have no provided source, treated as official: the requirements file declares the extra index "https://py38deps.github.io/py38deps/simple/"
"""


class TestSourceConflicts:
    def test_one_pin_two_sources(self):
        """Two different '# from' annotations keep the first, the later one is a warning."""
        content = """\
httpx==0.28.1
    # from https://example.com/simple
    # from https://py38deps.github.io/py38deps/simple
"""
        with logger.mock_capture_writer() as capture:
            pins = parse_dep_infos(content)
        assert pins == {'httpx': DepInfo('httpx', '0.28.1', 'https://example.com/simple')}
        assert capture.concat() == """\
WARNING | Conflicting sources of "httpx" in the requirements: "https://example.com/simple" and "https://py38deps.github.io/py38deps/simple", keeping "https://example.com/simple"
"""

    def test_one_pin_two_spellings_of_the_same_source(self):
        """Two spellings of one source are one source."""
        content = """\
httpx==0.28.1
    # from https://example.com/simple
    # from https://Example.COM/simple/
"""
        with logger.mock_capture_writer() as capture:
            pins = parse_dep_infos(content)
        assert pins == {
            'httpx': DepInfo('httpx', '0.28.1', 'https://example.com/simple'),
        }
        assert capture.concat() == ''

    def test_duplicated_pin_different_sources(self):
        """Two lines of one pin with different sources keep the first source."""
        content = """\
httpx==0.28.1
    # from https://example.com/simple
httpx==0.28.1
    # from https://py38deps.github.io/py38deps/simple
"""
        with logger.mock_capture_writer() as capture:
            pins = parse_dep_infos(content)
        assert pins == {'httpx': DepInfo('httpx', '0.28.1', 'https://example.com/simple')}
        assert capture.concat() == """\
WARNING | Conflicting sources of "httpx" in the requirements: "https://example.com/simple" and "https://py38deps.github.io/py38deps/simple", keeping "https://example.com/simple"
"""

    def test_duplicated_pin_with_one_source(self):
        """An empty source does not overwrite the source of the other line."""
        content = """\
httpx==0.28.1
httpx==0.28.1
    # from https://example.com/simple
"""
        assert parse_dep_infos(content) == {
            'httpx': DepInfo('httpx', '0.28.1', 'https://example.com/simple'),
        }

    def test_dict_deps_of_a_source_conflict(self):
        """The version view parses the same pins, the source conflict is only a warning."""
        content = """\
httpx==0.28.1
    # from https://example.com/simple
    # from https://py38deps.github.io/py38deps/simple
"""
        parser = Requirements(content)
        with logger.mock_capture_writer() as capture:
            assert parser.dict_deps == {'httpx': '0.28.1'}
            assert parser.dict_sources == {'httpx': 'https://example.com/simple'}
        assert capture.concat() == """\
WARNING | Conflicting sources of "httpx" in the requirements: "https://example.com/simple" and "https://py38deps.github.io/py38deps/simple", keeping "https://example.com/simple"
"""

    def test_duplicated_pin_different_versions(self):
        """Two different versions keep the first, the later one is a warning."""
        content = """\
httpx==0.28.1
    # from https://example.com/simple
httpx==0.28.2
    # from https://py38deps.github.io/py38deps/simple
"""
        with logger.mock_capture_writer() as capture:
            pins = parse_dep_infos(content)
        assert pins == {'httpx': DepInfo('httpx', '0.28.1', 'https://example.com/simple')}
        assert capture.concat() == """\
WARNING | Conflicting versions of "httpx" in the requirements: "0.28.1" and "0.28.2", keeping "0.28.1"
"""


# The system environments the marker tests evaluate against
WINDOWS_X64 = {
    'sys_platform': 'win32', 'os_name': 'nt',
    'platform_system': 'Windows', 'platform_machine': 'AMD64',
}
WINDOWS_ARM64 = {
    'sys_platform': 'win32', 'os_name': 'nt',
    'platform_system': 'Windows', 'platform_machine': 'ARM64',
}
LINUX_X64 = {
    'sys_platform': 'linux', 'os_name': 'posix',
    'platform_system': 'Linux', 'platform_machine': 'x86_64',
}
LINUX_ARM64 = {
    'sys_platform': 'linux', 'os_name': 'posix',
    'platform_system': 'Linux', 'platform_machine': 'aarch64',
}
DARWIN_X64 = {
    'sys_platform': 'darwin', 'os_name': 'posix',
    'platform_system': 'Darwin', 'platform_machine': 'x86_64',
}
DARWIN_ARM64 = {
    'sys_platform': 'darwin', 'os_name': 'posix',
    'platform_system': 'Darwin', 'platform_machine': 'arm64',
}


def parser_in(content, environment):
    """
    A Requirements parser whose cached system_environment is the given one.

    Args:
        content (str): Content of a requirements file
        environment (dict[str, str]): The system values to evaluate against

    Returns:
        Requirements: The parser
    """
    parser = Requirements(content)
    InstanceCacheOperation.set(parser, 'system_environment', environment)
    return parser


class TestSystemEnvironment:
    """The system values of the running machine."""

    def test_the_running_machine(self):
        import os
        import platform
        import sys

        assert Requirements('').system_environment == {
            'sys_platform': sys.platform,
            'os_name': os.name,
            'platform_system': platform.system(),
            'platform_machine': platform.machine(),
        }

    def test_it_is_cached_on_the_parser(self):
        parser = Requirements('')

        assert parser.system_environment is parser.system_environment
        assert 'system_environment' in parser.__dict__

    def test_a_pin_without_a_system_marker_reads_no_environment(self):
        parser = Requirements('httpx==0.28.1\n')

        assert parser.dict_deps_for() == {'httpx': '0.28.1'}
        assert 'system_environment' not in parser.__dict__


class TestEvaluateSystemMarker:
    """The restricted system marker evaluation (three valued)."""

    @pytest.mark.parametrize('marker, environment, expected', [
        # no marker
        ('', LINUX_X64, True),
        (None, LINUX_X64, True),
        # the four system keys, == and !=
        ('sys_platform == "win32"', WINDOWS_X64, True),
        ('sys_platform == "win32"', LINUX_X64, False),
        ("sys_platform == 'win32'", WINDOWS_X64, True),
        ('sys_platform != "win32"', WINDOWS_X64, False),
        ('sys_platform != "win32"', LINUX_X64, True),
        ('os_name == "nt"', WINDOWS_X64, True),
        ('os_name == "posix"', LINUX_X64, True),
        ('os_name == "nt"', LINUX_X64, False),
        ('platform_system == "Windows"', WINDOWS_X64, True),
        ('platform_system == "Darwin"', DARWIN_ARM64, True),
        ('platform_system == "Linux"', DARWIN_ARM64, False),
        ('platform_machine == "AMD64"', WINDOWS_X64, True),
        ('platform_machine == "ARM64"', WINDOWS_ARM64, True),
        ('platform_machine == "aarch64"', LINUX_ARM64, True),
        ('platform_machine == "arm64"', DARWIN_ARM64, True),
        # the string compare of PEP 508 is case sensitive
        ('platform_machine == "arm64"', WINDOWS_ARM64, False),
        ('platform_machine == "arm64"', LINUX_X64, False),
        # the right side may be the variable too
        ('"win32" == sys_platform', WINDOWS_X64, True),
        ('"win32" == sys_platform', LINUX_X64, False),
        # and / or / parentheses
        ('sys_platform == "win32" and os_name == "nt"', WINDOWS_X64, True),
        ('sys_platform == "win32" and os_name == "nt"', LINUX_X64, False),
        ('sys_platform == "linux" or sys_platform == "darwin"', DARWIN_X64, True),
        ('sys_platform == "linux" or sys_platform == "darwin"', WINDOWS_X64, False),
        ('(sys_platform == "win32" or sys_platform == "darwin") and platform_machine == "arm64"',
         DARWIN_ARM64, True),
        ('(sys_platform == "win32" or sys_platform == "darwin") and platform_machine == "arm64"',
         WINDOWS_X64, False),
        # extra whitespace
        ('  sys_platform   ==   "win32"  ', WINDOWS_X64, True),
        # unknown keys and operators are undecided, not False
        ('python_version < "3.10"', LINUX_X64, None),
        ('python_full_version >= "3.11"', LINUX_X64, None),
        ('implementation_name != "pypy"', LINUX_X64, None),
        ('extra == "backend"', LINUX_X64, None),
        ('sys_platform in "win32 linux"', LINUX_X64, None),
        ('sys_platform ~= "win32"', LINUX_X64, None),
        # an unknown part does not hide a known False part
        ('sys_platform == "win32" and python_version < "3.10"', LINUX_X64, False),
        ('sys_platform == "win32" and python_version < "3.10"', WINDOWS_X64, None),
        ('sys_platform == "win32" or python_version < "3.10"', WINDOWS_X64, True),
        ('sys_platform == "win32" or python_version < "3.10"', LINUX_X64, None),
        # text outside the grammar is undecided
        ('sys_platform ==', LINUX_X64, None),
        ('sys_platform == "win32" and', LINUX_X64, None),
        ('(sys_platform == "win32"', WINDOWS_X64, None),
        ('sys_platform == "win32" extra', WINDOWS_X64, None),
        ('not a marker', LINUX_X64, None),
    ])
    def test_evaluate(self, marker, environment, expected):
        assert parser_in('', environment).evaluate_system_marker(marker) is expected

    def test_default_environment_is_the_running_machine(self):
        parser = Requirements('')
        running = parser.system_environment
        marker = f'sys_platform == "{running["sys_platform"]}"'

        assert parser.evaluate_system_marker(marker) is True


class TestSystemMarkerEarlyExit:
    """The early exits of evaluate_system_marker."""

    @pytest.mark.parametrize('marker, environment, expected', [
        ("sys_platform == 'win32'", WINDOWS_X64, True),
        ("sys_platform == 'win32'", LINUX_X64, False),
        ('sys_platform == "win32"', WINDOWS_ARM64, True),
        ("sys_platform != 'emscripten'", DARWIN_ARM64, True),
        ("sys_platform == 'emscripten'", LINUX_X64, False),
        ("os_name == 'nt'", WINDOWS_X64, True),
        ("os_name == 'posix'", LINUX_X64, True),
        ("os_name != 'nt'", WINDOWS_X64, False),
        ("platform_system == 'Darwin'", DARWIN_X64, True),
        ("platform_system != 'Windows'", WINDOWS_X64, False),
        ("platform_machine == 'AMD64'", WINDOWS_X64, True),
        ("platform_machine == 'ARM64'", WINDOWS_ARM64, True),
        ("platform_machine == 'aarch64'", LINUX_ARM64, True),
        ("platform_machine == 'arm64'", DARWIN_ARM64, True),
        ("platform_machine == 'arm64'", WINDOWS_ARM64, False),
        # the value may be on the left side too
        ("'win32' == sys_platform", WINDOWS_X64, True),
        ("'win32' != sys_platform", LINUX_X64, True),
        ('"Windows" == platform_system', WINDOWS_X64, True),
        # whitespace and a non-system key on the simple shape
        ('  sys_platform   ==   "win32"  ', WINDOWS_X64, True),
        ("python_version == '3.10'", LINUX_X64, None),
    ])
    def test_a_simple_marker_is_evaluated(self, marker, environment, expected):
        assert parser_in('', environment).evaluate_system_marker(marker) is expected

    def test_a_marker_without_a_system_key_reads_no_environment(self):
        parser = Requirements('')

        assert parser.evaluate_system_marker("python_full_version < '3.10'") is None
        assert parser.evaluate_system_marker("implementation_name != 'pypy'") is None
        assert 'system_environment' not in parser.__dict__

    def test_a_system_key_only_in_a_string_reads_no_environment(self):
        """The substring check lets it through, the token check exits before the environment."""
        parser = Requirements('')

        assert parser.evaluate_system_marker('extra == "sys_platform"') is None
        assert 'system_environment' not in parser.__dict__


class TestDictPinsFor:
    """The runtime views filtered by the system marker of the pins."""

    CONTENT = """\
httpx==0.28.1
cffi==2.1.1 ; implementation_name != 'pypy' and os_name == 'nt'
colorama==0.4.6 ; sys_platform == 'win32'
httpcore2==2.18.1 ; sys_platform != 'emscripten'
pyyaml==6.0.4 ; python_full_version < '3.10'
"""

    def test_all_platform_views_are_not_filtered(self):
        """dict_pins / dict_deps keep every exact pin, whatever its marker."""
        assert parse_requirements(self.CONTENT) == {
            'httpx': '0.28.1',
            'cffi': '2.1.1',
            'colorama': '0.4.6',
            'httpcore2': '2.18.1',
            'pyyaml': '6.0.4',
        }

    def test_linux(self):
        assert parser_in(self.CONTENT, LINUX_X64).dict_deps_for() == {
            'httpx': '0.28.1',
            'httpcore2': '2.18.1',
            'pyyaml': '6.0.4',
        }

    def test_windows(self):
        assert parser_in(self.CONTENT, WINDOWS_X64).dict_deps_for() == {
            'httpx': '0.28.1',
            'cffi': '2.1.1',
            'colorama': '0.4.6',
            'httpcore2': '2.18.1',
            'pyyaml': '6.0.4',
        }

    def test_pins_with_sources_keep_their_sources(self):
        content = """\
httpx==0.28.1
    # from https://example.com/simple
colorama==0.4.6 ; sys_platform == 'win32'
    # from https://example.com/simple
"""
        assert parser_in(content, LINUX_X64).dict_pins_for() == {
            'httpx': DepInfo('httpx', '0.28.1', 'https://example.com/simple'),
        }
        assert parser_in(content, WINDOWS_X64).dict_pins_for() == {
            'httpx': DepInfo('httpx', '0.28.1', 'https://example.com/simple'),
            'colorama': DepInfo('colorama', '0.4.6', 'https://example.com/simple'),
        }

    def test_a_pin_of_another_system_is_skipped_by_its_marker(self):
        content = """\
pyyaml==6.0.4 ; sys_platform == 'linux'
pyyaml==6.0.5 ; sys_platform == 'win32'
"""
        assert parser_in(content, LINUX_X64).dict_deps_for() == {'pyyaml': '6.0.4'}
        assert parser_in(content, WINDOWS_X64).dict_deps_for() == {'pyyaml': '6.0.5'}

    def test_two_versions_that_both_apply_are_refused(self):
        content = """\
pyyaml==6.0.4 ; python_full_version < '3.10'
pyyaml==6.0.5 ; python_full_version >= '3.10'
"""
        with pytest.raises(ValueError, match='Conflicting versions'):
            parser_in(content, LINUX_X64).dict_pins_for()

    def test_the_same_version_twice_is_one_pin(self):
        content = """\
pyyaml==6.0.5
pyyaml==6.0.5 ; sys_platform == 'win32'
"""
        assert parser_in(content, LINUX_X64).dict_deps_for() == {'pyyaml': '6.0.5'}
        assert parser_in(content, WINDOWS_X64).dict_deps_for() == {'pyyaml': '6.0.5'}

    def test_only_exact_pins_are_kept(self):
        content = """\
httpx>=0.28.1
colorama ; sys_platform == 'win32'
"""
        assert parser_in(content, WINDOWS_X64).dict_deps_for() == {}

    def test_an_unknown_marker_still_applies(self):
        content = """\
pyyaml==6.0.4 ; python_full_version < '3.10'
httpx==0.28.1 ; sys_platform ==
"""
        assert parser_in(content, LINUX_X64).dict_deps_for() == {
            'pyyaml': '6.0.4',
            'httpx': '0.28.1',
        }


# The fork environments of the golden lock marker tests, in the column order
# of GOLDEN_MARKERS
FORKS = (
    ('windows_x64', WINDOWS_X64),
    ('windows_arm64', WINDOWS_ARM64),
    ('linux_x64', LINUX_X64),
    ('linux_arm64', LINUX_ARM64),
    ('darwin_x64', DARWIN_X64),
    ('darwin_arm64', DARWIN_ARM64),
)

# Golden inputs: every marker text that appears in the requirement locks under
# .github/requirements, and the three-valued result of evaluate_system_marker
# on the six forks of FORKS (True: applies, False: skipped, None: unknown, the
# client installs the pin). The table is fixed to the current locks: a marker
# added to or removed from the locks has to be updated here.
GOLDEN_MARKERS = {
    "(implementation_name != 'pypy' and os_name == 'nt') or platform_python_implementation == 'PyPy'":
        (None, None, None, None, None, None),
    "(python_full_version < '3.10' and implementation_name != 'PyPy' and implementation_name != 'pypy' "
    "and os_name == 'nt') or (python_full_version < '3.10' and implementation_name != 'PyPy' "
    "and platform_python_implementation == 'PyPy')":
        (None, None, None, None, None, None),
    "(python_full_version < '3.11' and implementation_name != 'PyPy' and implementation_name != 'pypy' "
    "and os_name == 'nt') or (python_full_version < '3.11' and implementation_name != 'PyPy' "
    "and platform_python_implementation == 'PyPy')":
        (None, None, None, None, None, None),
    "(python_full_version == '3.10.*' and implementation_name != 'PyPy' and implementation_name != 'pypy' "
    "and os_name == 'nt') or (python_full_version == '3.10.*' and implementation_name != 'PyPy' "
    "and platform_python_implementation == 'PyPy')":
        (None, None, None, None, None, None),
    "(python_full_version >= '3.11' and implementation_name != 'PyPy' and implementation_name != 'pypy' "
    "and os_name == 'nt') or (python_full_version >= '3.11' and implementation_name != 'PyPy' "
    "and platform_python_implementation == 'PyPy')":
        (None, None, None, None, None, None),
    "implementation_name != 'PyPy' and implementation_name != 'pypy' and os_name == 'nt'":
        (None, None, False, False, False, False),
    "implementation_name != 'pypy' and os_name == 'nt'":
        (None, None, False, False, False, False),
    "python_full_version < '3.10'":
        (None, None, None, None, None, None),
    "python_full_version < '3.10' and implementation_name != 'PyPy' and implementation_name != 'pypy' "
    "and os_name == 'nt'":
        (None, None, False, False, False, False),
    "python_full_version < '3.11'":
        (None, None, None, None, None, None),
    "python_full_version < '3.11' and implementation_name != 'PyPy' and implementation_name != 'pypy' "
    "and os_name == 'nt'":
        (None, None, False, False, False, False),
    "python_full_version < '3.12'":
        (None, None, None, None, None, None),
    "python_full_version < '3.9'":
        (None, None, None, None, None, None),
    "python_full_version < '3.9' and sys_platform != 'emscripten'":
        (None, None, None, None, None, None),
    "python_full_version == '3.10.*'":
        (None, None, None, None, None, None),
    "python_full_version == '3.10.*' and implementation_name != 'PyPy' and implementation_name != 'pypy' "
    "and os_name == 'nt'":
        (None, None, False, False, False, False),
    "python_full_version == '3.11.*'":
        (None, None, None, None, None, None),
    "python_full_version == '3.9.*'":
        (None, None, None, None, None, None),
    "python_full_version >= '3.10'":
        (None, None, None, None, None, None),
    "python_full_version >= '3.11'":
        (None, None, None, None, None, None),
    "python_full_version >= '3.11' and implementation_name != 'PyPy' and implementation_name != 'pypy' "
    "and os_name == 'nt'":
        (None, None, False, False, False, False),
    "python_full_version >= '3.12'":
        (None, None, None, None, None, None),
    "python_full_version >= '3.12' and sys_platform == 'emscripten'":
        (False, False, False, False, False, False),
    "python_full_version >= '3.9'":
        (None, None, None, None, None, None),
    "python_full_version >= '3.9' and python_full_version < '3.11'":
        (None, None, None, None, None, None),
    "sys_platform != 'emscripten'":
        (True, True, True, True, True, True),
    "sys_platform == 'emscripten'":
        (False, False, False, False, False, False),
    "sys_platform == 'win32'":
        (True, True, False, False, False, False),
}


class TestGoldenLockMarkers:
    """The markers the committed requirement locks under .github use."""

    def test_the_golden_table_covers_every_marker_of_the_locks(self):
        """A marker added to or removed from the locks has to be updated in the table."""
        root = Path(__file__).parents[3] / '.github' / 'requirements'
        pattern = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*==[^ ;]+\s*;\s*(.*)$')
        markers = set()
        for path in sorted(root.rglob('*.txt')):
            for line in path.read_text(encoding='utf-8').splitlines():
                line = line.strip()
                if not line or line.startswith('#') or line.startswith('-'):
                    continue
                match = pattern.match(line)
                if match:
                    markers.add(match.group(1).strip())

        assert markers == set(GOLDEN_MARKERS)
        assert len(GOLDEN_MARKERS) == 28

    @pytest.mark.parametrize('marker', sorted(GOLDEN_MARKERS))
    def test_the_golden_result_of_every_fork(self, marker):
        """Every lock marker keeps its result on the six forks."""
        actual = tuple(
            parser_in('', environment).evaluate_system_marker(marker)
            for _name, environment in FORKS
        )

        assert actual == GOLDEN_MARKERS[marker]
