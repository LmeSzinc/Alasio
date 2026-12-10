"""
Tests for the checkout form of a blob: alasio.git.eol.

Git blobs hold LF for text files, the working tree holds what the
.gitattributes of the version asks for. `eol_convert_checkout` builds that
form, and the reset writes it. The reset decides whether a local file already
holds it, case by case, in tests/git/stage/test_gitreset.py.
"""
import pytest

from alasio.git.eol import eol_convert_checkout

# attributes of a file the version checks out with CRLF, the `text` is
# implicit here: the line ending alone does not make a file binary
CRLF = {'text': 'set', 'eol': 'crlf'}
# attributes of a text file the version checks out with LF
LF = {'text': 'set', 'eol': 'lf'}
# attributes of a version that declares nothing: the content decides
AUTO = {}
# attributes of a binary file
BINARY = {'text': 'unset'}


class TestEolConvertCheckout:
    """The working tree content of a blob."""

    @pytest.mark.parametrize('attrs, blob, expected', [
        # a text file the version checks out with CRLF
        (CRLF, b'one\ntwo\n', b'one\r\ntwo\r\n'),
        # a blob that holds a stray CRLF is not checked out with CRCRLF
        (CRLF, b'one\r\ntwo\n', b'one\r\ntwo\r\n'),
        # no trailing newline
        (CRLF, b'one\ntwo', b'one\r\ntwo'),
        # empty file
        (CRLF, b'', b''),
        # a text file the version checks out with LF keeps the blob
        (LF, b'one\ntwo\n', b'one\ntwo\n'),
        # a version that declares no eol keeps the blob
        (AUTO, b'one\ntwo\n', b'one\ntwo\n'),
        # a binary file is written byte for byte, even with an eol it declares
        (BINARY, b'one\r\ntwo\r\n', b'one\r\ntwo\r\n'),
        ({'text': 'unset', 'eol': 'crlf'}, b'one\r\ntwo\n', b'one\r\ntwo\n'),
        # text="auto" sniffs the NUL byte of the content
        ({'text': 'auto', 'eol': 'crlf'}, b'one\ntwo\n', b'one\r\ntwo\r\n'),
        ({'text': 'auto', 'eol': 'crlf'}, b'one\x00\ntwo\n', b'one\x00\ntwo\n'),
    ])
    def test_convert(self, attrs, blob, expected):
        """The checkout form follows the attributes and the content."""
        assert eol_convert_checkout(attrs, blob) == expected
