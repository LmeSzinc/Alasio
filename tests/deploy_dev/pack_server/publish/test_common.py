"""
The headers a mirror serves a key with.

The decision is a pure function of the key, so it is tested without a store: a
store that served a pack as text/html would be read by a browser instead of a
program. The cache policy is not decided here: an object is stored as it is, and
what a CDN caches is the concern of the mirror.
"""

import pytest

from alasio.deploy_dev.pack_server.publish.common import DEFAULT_CONTENT_TYPE, content_type

pytestmark = [
    pytest.mark.parallel,
]


class TestContentType:
    """The MIME type of a key, from its suffix."""

    @pytest.mark.parametrize('relative, expected', [
        ('manifest.json', 'application/json; charset=utf-8'),
        ('index.html', 'text/html; charset=utf-8'),
        ('style.css', 'text/css; charset=utf-8'),
        ('app.js', 'text/javascript; charset=utf-8'),
        ('notes.txt', 'text/plain; charset=utf-8'),
        ('packrepo/aaaaaaaa/full.pack', DEFAULT_CONTENT_TYPE),
        ('wheel/x/1.0/x.whl', DEFAULT_CONTENT_TYPE),
        # a dot in a folder is not a suffix, and a suffix is case-insensitive
        ('dir.with.dots/file', DEFAULT_CONTENT_TYPE),
        ('PAGE.HTML', 'text/html; charset=utf-8'),
        # only the last suffix counts
        ('archive.tar.gz', DEFAULT_CONTENT_TYPE),
    ])
    def test_the_suffix_decides(self, relative, expected):
        """Every branch of the table, and the fallback for a name without one."""
        assert content_type(relative) == expected
