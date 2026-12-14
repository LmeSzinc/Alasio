"""
The pure helpers of the COS store: dates, paths, key encoding and endpoint
parsing, pinned without a socket.
"""

import calendar
import xml.etree.ElementTree as ElementTree
from datetime import datetime

import pytest

from alasio.deploy_dev.store.cos import utils

pytestmark = [
    pytest.mark.parallel,
]


class TestNormalizePrefix:
    """The prefix a store is bound to always ends with '/'."""

    @pytest.mark.parametrize('prefix, expected', [
        ('', ''),
        ('pack', 'pack/'),
        ('pack/', 'pack/'),
        ('/pack/ch/', 'pack/ch/'),
    ])
    def test_normalize_prefix(self, prefix, expected):
        """A non-empty prefix always ends with '/', the empty one stays empty."""
        assert utils.normalize_prefix(prefix) == expected

    @pytest.mark.parametrize('prefix', ['a//b', './a', 'a/../b'])
    def test_normalize_bad_prefix(self, prefix):
        """An empty, '.' or '..' segment is refused."""
        with pytest.raises(ValueError):
            utils.normalize_prefix(prefix)


class TestValidateRelative:
    """A key is a plain relative path."""

    @pytest.mark.parametrize('relative', ['', '/a', 'a//b', 'a/./b', 'a/../b'])
    def test_validate_relative_rejects(self, relative):
        """An empty, absolute or dot-segment key is refused."""
        with pytest.raises(ValueError):
            utils.validate_relative(relative)

    @pytest.mark.parametrize('relative', ['a', 'a/b', 'a/中文.pack', 'a.b/c-d_e'])
    def test_validate_relative_accepts(self, relative):
        """A plain relative key is accepted."""
        utils.validate_relative(relative)


class TestParseEndpoint:
    """The endpoint is parsed with yarl into scheme, host and port."""

    def test_parse_endpoint_default(self):
        """Without an endpoint the myqcloud host of the bucket is used."""
        assert utils.parse_endpoint(None, 'alasio-1250000000', 'ap-shanghai') == (
            'https', 'alasio-1250000000.cos.ap-shanghai.myqcloud.com', None)

    @pytest.mark.parametrize('endpoint, expected', [
        ('http://127.0.0.1:53124', ('http', '127.0.0.1', 53124)),
        ('https://bucket.cos.example.com', ('https', 'bucket.cos.example.com', None)),
        ('127.0.0.1:9', ('https', '127.0.0.1', 9)),
        ('http://[::1]:9000', ('http', '::1', 9000)),
    ])
    def test_parse_endpoint(self, endpoint, expected):
        """An endpoint may carry a scheme, an ipv6 host and a port."""
        assert utils.parse_endpoint(endpoint, 'bucket', 'region') == expected

    @pytest.mark.parametrize('endpoint', [
        'ftp://host', 'https://host/path', 'https://', 'https://host:notaport',
        'https://host?x=1', 'https://host#fragment', 'https://user:pass@host',
    ])
    def test_parse_endpoint_rejects(self, endpoint):
        """A scheme, a path, a missing host, credentials or a broken port is a configuration error."""
        with pytest.raises(ValueError):
            utils.parse_endpoint(endpoint, 'bucket', 'region')


class TestEncodeKey:
    """Every segment of a key is escaped down to the unreserved set of RFC 3986."""

    @pytest.mark.parametrize('key, expected', [
        ('v1/data.bin', 'v1/data.bin'),
        ('v1/a b.txt', 'v1/a%20b.txt'),
        ('v1/a+b.txt', 'v1/a%2Bb.txt'),
        ('v1/a%b.txt', 'v1/a%25b.txt'),
        ('v1/a#b.txt', 'v1/a%23b.txt'),
        ('v1/a?b.txt', 'v1/a%3Fb.txt'),
        ('v1/a&b.txt', 'v1/a%26b.txt'),
        ('v1/a=b.txt', 'v1/a%3Db.txt'),
        ('v1/中文 目录/data.bin', 'v1/%E4%B8%AD%E6%96%87%20%E7%9B%AE%E5%BD%95/data.bin'),
        ('', ''),
    ])
    def test_encode_key(self, key, expected):
        """Path separators stay, every other segment character needing an escape is escaped."""
        assert utils.encode_key(key) == expected


class TestNormalizeEtag:
    """The ETag is reported without quotes and in lowercase."""

    def test_normalize_etag(self):
        """The quotes are dropped and the hex is lowercased."""
        assert utils.normalize_etag('"ABCDEF0123"') == 'abcdef0123'
        assert utils.normalize_etag('abcdef0123') == 'abcdef0123'
        assert utils.normalize_etag(None) is None


class TestMd5FromEtag:
    """Only an ETag shaped like an MD5 proves the content of an object."""

    @pytest.mark.parametrize('etag, expected', [
        ('"ABCDEF0123456789ABCDEF0123456789"', 'abcdef0123456789abcdef0123456789'),
        ('abcdef0123456789abcdef0123456789', 'abcdef0123456789abcdef0123456789'),
        ('""', ''),
        (None, ''),
        ('"a1b2c3-1"', ''),
        ('"ABCDEF0123456789ABCDEF01234567890"', ''),
        ('"abcdef0123456789abcdef012345678g"', ''),
    ])
    def test_md5_from_etag(self, etag, expected):
        """A 32 hex ETag is the MD5; any other shape proves none."""
        assert utils.md5_from_etag(etag) == expected


class TestParseIso8601:
    """The LastModified of a listing is read as UTC."""

    def test_parse_iso8601(self):
        """The LastModified of a listing is read as utc."""
        assert utils.parse_iso8601('2026-11-06T19:39:59.000Z') == calendar.timegm(
            datetime(2026, 11, 6, 19, 39, 59).timetuple())
        assert utils.parse_iso8601('2026-11-07T03:39:59.123+08:00') == utils.parse_iso8601(
            '2026-11-06T19:39:59.000Z')
        assert utils.parse_iso8601('2026-11-07T03:39:59.123Z') == calendar.timegm(
            datetime(2026, 11, 7, 3, 39, 59).timetuple())

    def test_parse_iso8601_rejects(self):
        """A value of another shape is an error, not a guess."""
        with pytest.raises(ValueError):
            utils.parse_iso8601('yesterday')


class TestParseHttpDate:
    """The Date header of an answer is read as unix seconds."""

    def test_parse_http_date(self):
        """The Date header of an answer is read as unix seconds."""
        assert utils.parse_http_date('Thu, 06 Nov 2026 19:39:59 GMT') == calendar.timegm(
            datetime(2026, 11, 6, 19, 39, 59).timetuple())
        assert utils.parse_http_date(None) is None
        assert utils.parse_http_date('not a date') is None


class TestStripNamespaces:
    """The xml namespace of S3 compatible answers is dropped."""

    def test_strip_namespaces(self):
        """Every element tag loses its '{namespace}' prefix."""
        root = ElementTree.fromstring(b'<ns:Root xmlns:ns="urn:test"><ns:Code>x</ns:Code></ns:Root>')
        utils.strip_namespaces(root)
        assert root.tag == 'Root'
        assert root.findtext('Code') == 'x'
