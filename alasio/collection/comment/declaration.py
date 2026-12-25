"""
Parse the attachment links of the markdown texts of an Issue or a pull request.

A thread carries its attachments in the body and the comments, in any syntax
GitHub renders from markdown or html: a markdown link or image, an autolink, a
bare URL or an anchor/img tag. `AttachmentLinks` reads the upload links of
GitHub out of the texts of the thread, keeping the order of appearance and
dropping duplicates. The links of a fenced code block and of an inline code
span never count, so the commands the bot prints in its replies are not
attachments.

Every attachment link is read whatever heading or section it sits in: the
content match against the manifests decides which attachments are the assets
of the mod, a link the manifests do not declare is ignored after download.
"""
import html
import re

# Upload hosts of GitHub: the only URLs a thread text contributes
ATTACHMENT_PREFIXES = (
    'https://github.com/user-attachments/assets/',
    'https://user-images.githubusercontent.com/',
)
# Opening or closing line of a fenced code block
_FENCE = re.compile(r'^[ \t]*(?P<fence>`{3,}|~{3,})')
# An inline code span: an opening backtick run closed by the same run
_INLINE_CODE = re.compile(r'(`+)(?:(?!\1)[^\n])*?\1')
# One attachment reference in any syntax GitHub renders it from
_LINK = re.compile(
    # Markdown link or image, the URL may be wrapped in angle brackets and
    # followed by a quoted title
    r'!?\[[^\]]*\]\(\s*(?:<(?P<angle>[^>]*)>|(?P<markdown>[^)\s]+))'
    r'(?:\s+["\'][^"\']*["\'])?\s*\)'
    # Html anchor with an href attribute
    r'|<a\b[^>]*?\s+href\s*=\s*(?:"(?P<a_double>[^"]*)"|\'(?P<a_single>[^\']*)\'|(?P<a_bare>[^\s>]+))'
    # Html image with a src attribute
    r'|<img\b[^>]*?\s+src\s*=\s*(?:"(?P<img_double>[^"]*)"|\'(?P<img_single>[^\']*)\'|(?P<img_bare>[^\s>]+))'
    # Autolink
    r'|<(?P<autolink>https?://[^>\s]+)>'
    # Bare URL
    r'|(?P<bare>https?://[^\s<>()\[\]"\']+)',
    re.IGNORECASE,
)
# Characters that end a bare URL in prose instead of belonging to it
_BARE_TAIL = '.,;:!?'


class DeclarationError(ValueError):
    """
    Raised when a text handed to the parser is not a string.
    """


def _strip_code(text):
    """
    Remove the fenced code blocks and inline code spans of a markdown text.

    An unclosed fence hides the rest of the text, as GitHub renders it. The
    links of a command the bot prints in a code block are not attachments.

    Args:
        text (str): Markdown text

    Returns:
        str: The text without its code blocks and code spans
    """
    lines = []
    fence = None
    for line in text.split('\n'):
        match = _FENCE.match(line)
        if fence is None:
            if match is None:
                lines.append(line)
            else:
                fence = match.group('fence')
        elif match is not None and match.group('fence')[0] == fence[0] \
                and len(match.group('fence')) >= len(fence) and not line[match.end():].strip():
            fence = None
    return _INLINE_CODE.sub(' ', '\n'.join(lines))


def _is_attachment_url(url):
    """
    Check whether a URL points at an upload host of GitHub.

    Args:
        url (str): URL extracted from the text

    Returns:
        bool: True for an attachment URL with a non-empty upload path
    """
    return any(url.startswith(prefix) and len(url) > len(prefix) for prefix in ATTACHMENT_PREFIXES)


def _parse_links(markdown_text):
    """
    Parse the attachment links of one markdown text.

    Fenced code blocks and inline code spans never contribute. Supported
    syntaxes are a markdown link or image, an autolink, a bare URL and html
    `<a href>` / `<img src>`; URLs are unescaped from html entities. Only the
    upload URLs of GitHub are returned, in order of appearance without
    duplicates.

    Args:
        markdown_text (str): Markdown text of a body or a comment

    Returns:
        list[str]: Attachment URLs in order of appearance, deduplicated

    Raises:
        DeclarationError: If the text is not a string
    """
    if not isinstance(markdown_text, str):
        raise DeclarationError(f'Markdown text must be a string, got {type(markdown_text).__name__}')
    urls = []
    seen = set()
    for match in _LINK.finditer(_strip_code(markdown_text)):
        url = next(group for group in match.groups() if group is not None)
        url = html.unescape(url).strip()
        if match.lastgroup == 'bare':
            url = url.rstrip(_BARE_TAIL)
        if not _is_attachment_url(url) or url in seen:
            continue
        seen.add(url)
        urls.append(url)
    return urls


class AttachmentLinks:
    """
    The attachment links of the markdown texts of an Issue or a pull request.

    Every text is parsed on its own: all upload links of GitHub it holds are
    taken in order of appearance, whatever heading or section they sit in,
    and the links of a fenced code block or an inline code span are ignored.
    The texts are merged in the given order and the first occurrence of a URL
    wins. Which attachment is an asset of the mod is decided by the content
    match of the downloaded files, not here.

    Attributes:
        urls (list[str]): Attachment URLs of the texts in order of appearance,
            deduplicated
    """

    def __init__(self, texts=()):
        """
        Args:
            texts (Iterable[str | None]): Markdown texts of a thread, e.g. the
                body of the Issue or pull request followed by its comments in
                chronological order; a `None` entry (the empty body of GitHub
                API) is treated as an empty text

        Raises:
            DeclarationError: If an entry is neither a string nor None
        """
        urls = []
        seen = set()
        for text in texts:
            if text is None:
                continue
            for url in _parse_links(text):
                if url in seen:
                    continue
                seen.add(url)
                urls.append(url)
        self.urls = urls

    def __repr__(self):
        return f'{self.__class__.__name__}(urls={self.urls!r})'

    def __iter__(self):
        """
        Yields:
            str: Attachment URL of the texts in order of appearance
        """
        return iter(self.urls)

    def __len__(self):
        """
        Returns:
            int: Number of attachment URLs
        """
        return len(self.urls)

    @classmethod
    def from_text(cls, markdown_text):
        """
        Parse the attachment links of one markdown text.

        Args:
            markdown_text (str): Markdown text of a body or a comment

        Returns:
            AttachmentLinks: Links of the text in order of appearance

        Raises:
            DeclarationError: If the text is not a string
        """
        if not isinstance(markdown_text, str):
            raise DeclarationError(f'Markdown text must be a string, got {type(markdown_text).__name__}')
        return cls([markdown_text])
