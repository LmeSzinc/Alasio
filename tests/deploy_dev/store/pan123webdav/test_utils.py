"""
The pure helpers of the 123pan WebDAV package.

Every function here is parsed and validated without a socket: the tests pin the
rules the API and the store layers rely on (href decoding with '+' kept,
key validation refusing '%' and '#', the digest inside a Location path, digest
headers of a directly answered GET, and the URL escaping of a key).
"""

import base64

import pytest

from alasio.deploy_dev.store.pan123webdav import (
    decode_href, decode_md5_token, digest_from_headers, encode_key, normalize_decoded_path, normalize_etag,
    normalize_prefix, parse_base_url, parse_http_date, parse_location_md5, relative_from_href, status_is_200,
    validate_relative
)


class TestNormalizePrefix:
    """The workspace prefix a store binds to."""

    @pytest.mark.parametrize('prefix, expected', [
        ('', ''),
        ('pack', 'pack/'),
        ('pack/', 'pack/'),
        ('/pack/ch/', 'pack/ch/'),
    ])
    def test_normalize_prefix(self, prefix, expected):
        """A non-empty prefix always ends with '/', the empty one stays empty."""
        assert normalize_prefix(prefix) == expected

    @pytest.mark.parametrize('prefix', ['a//b', './a', 'a/../b', 'a%20b', 'a#b'])
    def test_normalize_bad_prefix(self, prefix):
        """An empty, '.' or '..' segment or a '%' / '#' is refused."""
        with pytest.raises(ValueError):
            normalize_prefix(prefix)


class TestValidateRelative:
    """The keys of an object or a collection."""

    @pytest.mark.parametrize('relative', [
        'a', 'a/b', 'a/中文.pack', 'a.b/c-d_e', 'v1/a b+c.txt',
    ])
    def test_validate_relative_accepts(self, relative):
        """A plain relative key is accepted."""
        validate_relative(relative)

    @pytest.mark.parametrize('relative', [
        '', '/a', 'a//b', 'a/./b', 'a/../b', 'a%b', 'a#b',
    ])
    def test_validate_relative_rejects(self, relative):
        """An empty, absolute, dot-segment or direct-link-unsafe key is refused."""
        with pytest.raises(ValueError):
            validate_relative(relative)


class TestParseBaseUrl:
    """The base URL of the WebDAV account."""

    @pytest.mark.parametrize('base_url, expected', [
        ('https://webdav.123pan.cn/webdav', ('https://webdav.123pan.cn', '/webdav')),
        ('https://webdav.123pan.cn/webdav/', ('https://webdav.123pan.cn', '/webdav')),
        ('http://127.0.0.1:53124', ('http://127.0.0.1:53124', '')),
        ('http://127.0.0.1:53124/', ('http://127.0.0.1:53124', '')),
        ('http://[::1]:9000/dav', ('http://[::1]:9000', '/dav')),
    ])
    def test_parse_base_url(self, base_url, expected):
        """The origin and the path of a base url are split, trailing '/' dropped."""
        assert parse_base_url(base_url) == expected

    @pytest.mark.parametrize('base_url', [
        '', 'ftp://host/dav', 'https://', 'https://host/dav?x=1',
        'https://host/dav#frag', 'https://user:pass@host/dav', 'https://host:notaport/dav',
    ])
    def test_parse_base_url_rejects(self, base_url):
        """A non-http(s) url, a query, a fragment, credentials or a broken port is refused."""
        with pytest.raises(ValueError):
            parse_base_url(base_url)


class TestHrefAndPaths:
    """Decoding hrefs, normalizing paths and deriving a key under a collection."""

    def test_decode_href_keeps_plus(self):
        """A '+' stays a plus; space, '#', '%' and non-ascii are decoded once."""
        href = '/webdav/a%20b+c/%E4%B8%AD%E6%96%87/hash%23tag%25.txt'
        assert decode_href(href) == '/webdav/a b+c/中文/hash#tag%.txt'
        assert decode_href('https://host/webdav/a%20b') == '/webdav/a b'
        assert decode_href('/webdav/a+b/') == '/webdav/a+b/'

    @pytest.mark.parametrize('path, expected', [
        ('/webdav/a/', '/webdav/a'),
        ('/webdav/a', '/webdav/a'),
        ('/', '/'),
        ('', '/'),
    ])
    def test_normalize_decoded_path(self, path, expected):
        """A path loses its trailing slash except at the root."""
        assert normalize_decoded_path(path) == expected

    @pytest.mark.parametrize('href, root, expected', [
        ('/webdav/v1/a.bin', '/webdav/v1/', 'a.bin'),
        ('/webdav/v1/deep/', '/webdav/v1', 'deep'),
        ('/webdav/v1', '/webdav/v1/', None),
        ('/webdav/v10/a.bin', '/webdav/v1/', None),
        ('/other/a.bin', '/webdav/v1/', None),
        ('/root.bin', '/', 'root.bin'),
    ])
    def test_relative_from_href(self, href, root, expected):
        """Only a child below the collection has a relative key."""
        assert relative_from_href(href, root) == expected

    @pytest.mark.parametrize('status, expected', [
        ('HTTP/1.1 200 OK', True),
        ('HTTP/1.1 404 Not Found', False),
        (None, False),
        ('', False),
        ('200', False),
    ])
    def test_status_is_200(self, status, expected):
        """A DAV:status line reports 200 when its second token is 200."""
        assert status_is_200(status) is expected


class TestKeysAndEncodings:
    """Key escaping and ETag normalization."""

    def test_encode_key_escapes_every_segment(self):
        """'+' becomes %2B, space %20 and non-ascii UTF-8 percent-encoding."""
        assert encode_key('Author_Repo_master/v1/中文 目录/a+b.txt') == (
            'Author_Repo_master/v1/%E4%B8%AD%E6%96%87%20%E7%9B%AE%E5%BD%95/a%2Bb.txt'
        )
        assert encode_key('') == ''

    def test_encode_key_escapes_the_path_safe_characters(self):
        """Every character outside the unreserved set is escaped per segment."""
        assert encode_key("a!b$c&d'e(f)g*h+i,j:k;l=m@n") == (
            'a%21b%24c%26d%27e%28f%29g%2Ah%2Bi%2Cj%3Ak%3Bl%3Dm%40n'
        )

    def test_normalize_etag(self):
        """The quotes are dropped and the hex is lowercased."""
        assert normalize_etag('"ABCDEF0123"') == 'abcdef0123'
        assert normalize_etag('abcdef0123') == 'abcdef0123'
        assert normalize_etag(None) == ''
        assert normalize_etag('') == ''


class TestDatesAndDigests:
    """HTTP dates, the Location MD5 and digest headers."""

    def test_parse_http_date(self):
        """A Date header and getlastmodified are read as unix seconds."""
        value = parse_http_date('Thu, 06 Nov 2026 19:39:59 GMT')
        assert value == 1793993999
        assert parse_http_date(None) is None
        assert parse_http_date('not a date') is None

    @pytest.mark.parametrize('location, expected', [
        (
            'https://123-443.pd1.cjjd19.com/123-63/51b31f43/1815343254-0/'
            '51b31f43b518e6d17404444d339d603f/c-m8006?t=123&sign=abc',
            '51b31f43b518e6d17404444d339d603f',
        ),
        ('https://cdn.example/123-443/abcd/1-0/' + 'A' * 32 + '/c-m8', 'a' * 32),
        ('https://cdn.example/no-digest-here', ''),
        (None, ''),
    ])
    def test_parse_location_md5(self, location, expected):
        """The 32 hex segment of the Location path is the MD5; the query is ignored."""
        assert parse_location_md5(location) == expected

    @pytest.mark.parametrize('headers, expected', [
        ({'content-md5': base64.b64encode(bytes.fromhex('ab' * 16)).decode()}, 'ab' * 16),
        ({'content-md5': 'ab' * 16}, 'ab' * 16),
        ({'digest': 'md5=:' + base64.b64encode(bytes.fromhex('cd' * 16)).decode() + ':'}, 'cd' * 16),
        ({'content-digest': 'sha-256=:AAAA:, md5=:'
                            + base64.b64encode(bytes.fromhex('ef' * 16)).decode() + ':'}, 'ef' * 16),
        ({'digest': 'sha-256=:AAAA:'}, ''),
        ({}, ''),
        ({'content-md5': 'not-base64!'}, ''),
    ])
    def test_digest_from_headers(self, headers, expected):
        """An MD5 digest header is read in hex, base64 or RFC 9530 form."""
        assert digest_from_headers(headers) == expected

    @pytest.mark.parametrize('value, expected', [
        ('ab' * 16, 'ab' * 16),
        ('AB' * 16, 'ab' * 16),
        ('"' + 'cd' * 16 + '"', 'cd' * 16),
        (':' + base64.b64encode(bytes.fromhex('ef' * 16)).decode() + ':', 'ef' * 16),
        ('', ''),
        ('not-base64!', ''),
    ])
    def test_decode_md5_token(self, value, expected):
        """A single digest token is read in hex, quoted hex or a base64 form."""
        assert decode_md5_token(value) == expected
