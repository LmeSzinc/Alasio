"""
The pure helpers of the COS store.

Nothing in this module speaks HTTP: the functions parse dates, encode the path
of a key, normalize identities, validate keys and parse an endpoint. The API
layer (api.py) and the store layer (store.py) both use them, and a test can pin
each one without a socket.
"""

import calendar
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from yarl import URL

# the Content-Type of an object whose caller gives none: a pack, an index or a
# manifest is served to a program, never rendered by a browser
DEFAULT_CONTENT_TYPE = 'application/octet-stream'

# the largest object a single PUT can write. A larger object would need a
# multipart upload, whose ETag is not the MD5 of the content: the mirror would
# stop recognizing its own objects and resend them on every run
MAX_PUT_SIZE = 5 << 30

# the keys of one listing page, the maximum COS returns per request
PAGE_SIZE = 1000

# the timeouts of the requests. The connect budget stays short (a peer that
# cannot be reached is dropped quickly), the read/write budget of a transfer
# defaults to DEFAULT_TIMEOUT, longer than the default of the shared client: a
# 100 MB file over a slow uplink takes minutes, and a transfer that is slow is
# not a stalled one. The timeout of a store replaces DEFAULT_TIMEOUT for every
# request of the store, PUT included
CONNECT_TIMEOUT = 5.0
DEFAULT_TIMEOUT = 120.0

# the header of the CRC64 of an object, answered by PUT, HEAD and GET: the
# digest of the content the server computed when it stored the object. A
# listing does not carry it (measured against the bucket), which is why a check
# of a written object costs one HEAD
CRC64_HEADER = 'x-cos-hash-crc64ecma'

# the shape of the LastModified of a listing: an ISO 8601 timestamp in UTC,
# with optional fractional seconds, e.g. 2026-11-06T19:39:59.000Z
ISO8601 = re.compile(
    r'^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?'
    r'(Z|[+-]\d{2}:?\d{2})?$'
)

# the shape of an MD5 in a hex string: the ETag of a single PUT of COS is one,
# and a store trusts the ETag as a content digest only while it has this shape
MD5_HEX = re.compile(r'^[0-9a-f]{32}$')


# characters yarl leaves unescaped in a path but a key segment must escape to
# stay a single unreserved token: '+' is escaped so a server that decodes a
# bare '+' to a space does not read a different key
KEY_ESCAPES = str.maketrans({
    '!': '%21', '$': '%24', '&': '%26', "'": '%27', '(': '%28', ')': '%29',
    '*': '%2A', '+': '%2B', ',': '%2C', ':': '%3A', ';': '%3B', '=': '%3D',
    '@': '%40',
})


def normalize_etag(etag):
    """
    Normalize an ETag to the form a listing of this store reports.

    COS quotes the ETag and writes the hex of an MD5 in lowercase; a store that
    answers uppercase or unquoted is normalized the same way, so the core flow
    compares the two without knowing which one it got.

    Args:
        etag (str): ETag of a header or of a listing, None when missing

    Returns:
        str: The ETag without quotes and lowercased, None when there was none
    """
    if not etag:
        return None
    etag = etag.strip()
    if len(etag) >= 2 and etag.startswith('"') and etag.endswith('"'):
        etag = etag[1:-1]
    return etag.lower()


def md5_from_etag(etag):
    """
    The content MD5 an ETag proves, '' when it proves none.

    The ETag of a single PUT of an unencrypted object is the MD5 of the
    content; a bucket with a KMS key or a multipart upload answers an ETag of
    another shape, which proves no content digest. The shape is checked here,
    so a caller compares ObjectInfo.md5 without guessing.

    Args:
        etag (str): ETag of a header or of a listing, None when missing

    Returns:
        str: The MD5 without quotes and lowercased, '' when the ETag is not one
    """
    value = normalize_etag(etag)
    if not value or not MD5_HEX.match(value):
        return ''
    return value


def parse_http_date(value):
    """
    Parse a Date or Last-Modified header to unix seconds.

    Args:
        value (str): Value of the header, None when missing

    Returns:
        float: Unix time of the header, None when the value is missing or not a
            date
    """
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        # an http date is gmt, parsedate_to_datetime leaves an offset-less
        # value naive on some versions
        return calendar.timegm(parsed.timetuple())
    return parsed.timestamp()


def parse_iso8601(value):
    """
    Parse the LastModified of a listing to unix seconds.

    The fractional seconds are dropped: the timestamp is compared with the
    clock of the server at whole seconds, so the precision of the fraction is
    noise. Only the shape COS writes is accepted, an unknown one is a broken
    answer, not a value to guess.

    Args:
        value (str): Timestamp, e.g. '2026-11-06T19:39:59.000Z'

    Returns:
        float: Unix time of the timestamp

    Raises:
        ValueError: If the value is not an ISO 8601 timestamp of this shape
    """
    match = ISO8601.match((value or '').strip())
    if not match:
        raise ValueError(f'Not an ISO 8601 timestamp: "{value}"')
    year, month, day, hour, minute, second = (int(group) for group in match.groups()[:6])
    zone = match.group(7)
    parsed = datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
    if zone and zone != 'Z':
        sign = -1 if zone[0] == '-' else 1
        digits = zone[1:].replace(':', '')
        offset = sign * (int(digits[:2]) * 3600 + int(digits[2:]) * 60)
        parsed = parsed.replace(tzinfo=timezone(timedelta(seconds=offset)))
    return parsed.timestamp()


def strip_namespaces(root):
    """
    Drop the xml namespace of every element of a parsed document.

    COS answers a listing without a namespace and an S3 compatible endpoint
    answers one with a namespace; the parser prefixes the tag of every element
    with '{namespace}' in the second case, and this makes the two shapes read
    the same way.

    Args:
        root (ElementTree.Element): Root of the parsed document, modified in
            place
    """
    for element in root.iter():
        tag = element.tag
        if isinstance(tag, str) and '}' in tag:
            _, _, element.tag = tag.rpartition('}')


def validate_relative(relative):
    """
    Check that a key is a plain workspace-relative path.

    Args:
        relative (str): Key to check

    Raises:
        ValueError: If the key is empty, absolute, or has an empty '.' or '..'
            segment
    """
    if not relative:
        raise ValueError('Object key is empty')
    if relative.startswith('/'):
        raise ValueError(f'Object key must be relative: "{relative}"')
    for part in relative.split('/'):
        if part in ('', '.', '..'):
            raise ValueError(f'Object key has an empty, "." or ".." segment: "{relative}"')


def normalize_prefix(prefix):
    """
    Normalize the prefix a store is bound to.

    The prefix always ends with '/': a listing of 'aLas_Repo' must not include
    the objects of 'aLas_Repo2'. An empty prefix means the root of the bucket.

    Args:
        prefix (str): Prefix of the store, with or without the trailing '/'

    Returns:
        str: The prefix, ending with '/' when it is not empty

    Raises:
        ValueError: If the prefix has an empty '.' or '..' segment
    """
    if not prefix:
        return ''
    prefix = prefix.strip('/')
    if not prefix:
        return ''
    for part in prefix.split('/'):
        if part in ('', '.', '..'):
            raise ValueError(f'Object prefix has an empty, "." or ".." segment: "{prefix}"')
    return prefix + '/'


def parse_endpoint(endpoint, bucket, region):
    """
    Resolve the scheme, the host and the port of the requests of a store.

    The three parts are what URL.build() of yarl takes: the host without the
    port and the port on its own, so the standard port of the scheme is dropped
    from the url and an explicit one survives.

    Args:
        endpoint (str): Endpoint of the bucket, e.g. 'https://host:port'. None
            to derive it from the bucket and the region
        bucket (str): Name of the bucket, e.g. 'alasio-1250000000'
        region (str): Region of the bucket, e.g. 'ap-shanghai'

    Returns:
        tuple[str, str, int]: (scheme, host, port), e.g. ('https',
            'alasio-1250000000.cos.ap-shanghai.myqcloud.com', None). The
            port is None when the endpoint names none

    Raises:
        ValueError: If the endpoint is not an http(s) url without a path, query,
            fragment or credentials, or its port is not a number
    """
    if not endpoint:
        return 'https', f'{bucket}.cos.{region}.myqcloud.com', None
    candidate = endpoint if '//' in endpoint else 'https://' + endpoint
    try:
        url = URL(candidate)
    except ValueError as e:
        raise ValueError(f'COS endpoint is not a valid url: "{endpoint}" ({e})') from None
    if url.scheme not in ('http', 'https'):
        raise ValueError(f'COS endpoint must be http or https: "{endpoint}"')
    if not url.host:
        raise ValueError(f'COS endpoint has no host: "{endpoint}"')
    if url.path not in ('', '/'):
        raise ValueError(f'COS endpoint must not carry a path: "{endpoint}"')
    if url.query_string or url.fragment:
        raise ValueError(f'COS endpoint must not carry a query or a fragment: "{endpoint}"')
    if url.user is not None or url.password is not None:
        raise ValueError(f'COS endpoint must not carry credentials: "{endpoint}"')
    try:
        port = url.explicit_port
    except ValueError:
        raise ValueError(f'COS endpoint has an invalid port: "{endpoint}"') from None
    return url.scheme, url.host, port


def encode_key(key):
    """
    Escape every segment of a key down to the unreserved set of RFC 3986.

    yarl leaves sub-delimiters such as '+' in a path, and COS decodes a literal
    '+' as a space, so the key would be stored under another name and the
    signature would not match. The escaped path is handed to yarl with
    encoded=True, so nothing is escaped twice.

    Args:
        key (str): Key without a leading slash, segments separated by '/'

    Returns:
        str: Escaped key, e.g. 'v1/a%2Bb/%E4%B8%AD%E6%96%87.txt'
    """
    if not key:
        return ''
    return URL.build(path=key).raw_path.translate(KEY_ESCAPES)
