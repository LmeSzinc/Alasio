"""
Tests for alasio.collection.comment.declaration.
"""
import pytest

from alasio.collection.comment.declaration import AttachmentLinks, DeclarationError

pytestmark = [
    pytest.mark.parallel,
]

URL_A = 'https://github.com/user-attachments/assets/aaaaaaaa-0000-0000-0000-000000000000'
URL_B = 'https://github.com/user-attachments/assets/bbbbbbbb-0000-0000-0000-000000000000'
URL_C = 'https://github.com/user-attachments/assets/cccccccc-0000-0000-0000-000000000000'
URL_IMAGE = 'https://user-images.githubusercontent.com/12345/screenshot.png'


class TestAttachmentLinks:
    """Tests for AttachmentLinks"""

    def test_reads_all_links_whatever_section(self):
        """Links before, inside and after any heading are all read in order"""
        text = (
            f'intro ![shot]({URL_A})\n'
            '\n'
            '## Test Assets\n'
            '\n'
            f'- [collection.zip]({URL_B})\n'
            '\n'
            '### Battle\n'
            f'![b]({URL_IMAGE})\n'
            '\n'
            '## What changed\n'
            f'[misc]({URL_C})\n'
        )
        result = AttachmentLinks.from_text(text)
        assert result.urls == [URL_A, URL_B, URL_IMAGE, URL_C]
        assert list(result) == [URL_A, URL_B, URL_IMAGE, URL_C]
        assert len(result) == 4

    def test_ignores_fenced_code_blocks(self):
        """Links inside backtick and tilde fences are ignored"""
        lines = [
            '## Test Assets',
            '',
            '```',
            f'[backtick]({URL_A})',
            '```',
            '',
            '~~~text',
            f'[tilde]({URL_B})',
            '~~~',
            '',
            f'[outside]({URL_C})',
        ]
        result = AttachmentLinks.from_text('\n'.join(lines))
        assert result.urls == [URL_C]

    def test_unclosed_fence_hides_the_rest(self):
        """An unclosed fence hides every link after it, as GitHub renders it"""
        lines = [
            '## Test Assets',
            '',
            '```',
            f'[hidden]({URL_A})',
            f'[still hidden]({URL_B})',
        ]
        result = AttachmentLinks.from_text('\n'.join(lines))
        assert result.urls == []

    def test_ignores_inline_code(self):
        """Links inside inline code spans are ignored"""
        text = (
            f'`[one]({URL_A})` '
            f'``[two]({URL_B})`` '
            f'[three]({URL_C})'
        )
        result = AttachmentLinks.from_text(text)
        assert result.urls == [URL_C]

    @pytest.mark.parametrize('line', [
        f'[a]({URL_A})',
        f'![a]({URL_A})',
        f'[a](<{URL_A}>)',
        f'[a]({URL_A} "title")',
        f'<{URL_A}>',
        f'{URL_A}',
        f'<a href="{URL_A}">a</a>',
        f"<a href='{URL_A}'>a</a>",
        f'<a href={URL_A}>a</a>',
        f'<img src="{URL_A}">',
        f"<img alt='x' src='{URL_A}'>",
        f'<img width="10" src={URL_A}>',
        f'<a title="x" href="{URL_A}">a</a>',
    ])
    def test_supports_link_syntaxes(self, line):
        """Every markdown and html link syntax GitHub renders is parsed"""
        result = AttachmentLinks.from_text(line)
        assert result.urls == [URL_A]

    @pytest.mark.parametrize('syntax', [
        '{url}',
        '[a]({url})',
        f'<a href="{{url}}">a</a>',
    ])
    def test_html_entities_are_unescaped(self, syntax):
        """URLs are unescaped from html entities before the whitelist check"""
        raw = URL_IMAGE + '?x=1&amp;y=2'
        result = AttachmentLinks.from_text(syntax.format(url=raw))
        assert result.urls == [URL_IMAGE + '?x=1&y=2']

    def test_bare_url_trailing_punctuation_is_removed(self):
        """Punctuation that ends a bare URL in prose is not part of the URL"""
        text = f'see {URL_A}. Also ({URL_B}), and {URL_C}!'
        result = AttachmentLinks.from_text(text)
        assert result.urls == [URL_A, URL_B, URL_C]

    @pytest.mark.parametrize('line', [
        '[a](https://example.com/archive.zip)',
        '[a](http://github.com/user-attachments/assets/x)',
        '[a](https://github.com/other/repo/archive.zip)',
        '[a](https://github.com/user-attachments/assets/)',
        f'https://evil.example.com/?next={URL_A}',
        f'<img src="https://example.com/{URL_A}">',
    ])
    def test_rejects_urls_outside_the_whitelist(self, line):
        """Only the upload hosts of GitHub contribute"""
        result = AttachmentLinks.from_text(line)
        assert result.urls == []

    def test_keeps_order_and_deduplicates(self):
        """Links keep their order of appearance and the first occurrence wins"""
        text = f'[a]({URL_A}) [b]({URL_B}) [a again]({URL_A}) [i]({URL_IMAGE})'
        result = AttachmentLinks.from_text(text)
        assert result.urls == [URL_A, URL_B, URL_IMAGE]

    @pytest.mark.parametrize('text', ['', 'no link here', '## Test Assets\n'])
    def test_no_link_gives_empty_list(self, text):
        """Texts without an attachment link give an empty result"""
        result = AttachmentLinks.from_text(text)
        assert result.urls == []
        assert len(result) == 0
        assert list(result) == []

    def test_merges_texts_in_order_and_deduplicates(self):
        """The links of every text are merged in the given order, duplicates dropped"""
        texts = [
            f'intro\n\n## Test Assets\n[a]({URL_A})\n\n## Next\n[c]({URL_C})',
            f'comment [b]({URL_B})',
            f'## Test Assets\n[again]({URL_A})',
        ]
        result = AttachmentLinks(texts)
        assert result.urls == [URL_A, URL_C, URL_B]

    def test_accepts_an_iterator(self):
        """A generator of texts is merged like a list"""
        texts = (text for text in [f'[a]({URL_A})', f'[b]({URL_B})'])
        result = AttachmentLinks(texts)
        assert result.urls == [URL_A, URL_B]

    def test_none_and_empty_entries_are_skipped(self):
        """None (the empty body of GitHub API) and empty texts contribute nothing"""
        result = AttachmentLinks([None, '', '   ', None])
        assert result.urls == []

    def test_no_text_gives_empty_result(self):
        """A thread without a text holds no link"""
        assert AttachmentLinks().urls == []

    def test_repr(self):
        """The repr shows the URLs of the result"""
        result = AttachmentLinks([f'[a]({URL_A})'])
        assert repr(result) == f'AttachmentLinks(urls=[{URL_A!r}])'

    @pytest.mark.parametrize('text', [None, 123, b'https://github.com/'])
    def test_from_text_non_string_raises(self, text):
        """A text that is not a string is refused"""
        with pytest.raises(DeclarationError):
            AttachmentLinks.from_text(text)

    def test_non_string_entry_raises(self):
        """An entry that is neither a string nor None is refused"""
        with pytest.raises(DeclarationError):
            AttachmentLinks(['ok', 42])
