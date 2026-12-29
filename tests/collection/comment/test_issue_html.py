"""
Tests for alasio.collection.comment.issue_html.

The pages are the sanitized html fixtures of tests/collection/comment/fixtures.
Fixture contents are read when this module is imported, before the in-memory
filesystem fixture patches `open`. The tests never touch the network.
"""
import os

import pytest

from alasio.collection.comment.issue import IssueRef
from alasio.collection.comment.issue_html import (
    IssueParseError, extract_embedded_data, html_to_text, is_bot_login, parse_issue_payload, parse_pull_page
)

pytestmark = [
    pytest.mark.parallel,
]

ATT = 'https://github.com/user-attachments/assets/'
URL_ASSETS = ATT + '00000000-0000-0000-0000-000000000001'
URL_BOT = ATT + '00000000-0000-0000-0000-000000000002'
URL_ASSETS2 = ATT + '00000000-0000-0000-0000-000000000003'
URL_MORE = ATT + '00000000-0000-0000-0000-000000000005'
URL_CODE_BLOCK = ATT + '00000000-0000-0000-0000-000000000009'
IMG_SHOT = 'https://user-images.githubusercontent.com/00000000/00000000-shot.png'
IMG_SHOT02 = 'https://user-images.githubusercontent.com/00000000/00000002-shot.png'
IMG_SHOT13 = 'https://user-images.githubusercontent.com/00000000/00000013-shot.png'

URL_ISSUE = 'https://github.com/owner1/repo1/issues/1'
URL_PULL = 'https://github.com/owner1/repo1/pull/1'
URL_MORE_1 = (
    'https://github.com/owner1/repo1/pull/1/timeline_more_items'
    '?after_cursor=cursor1&before_cursor=cursor2'
)
URL_MORE_2 = (
    'https://github.com/owner1/repo1/pull/1/timeline_more_items'
    '?after_cursor=cursor2&before_cursor=cursor3'
)


def _read_fixture(name):
    """
    Read one fixed html fixture of the tests, on the real filesystem.

    Args:
        name (str): Name of the fixture file

    Returns:
        str: Content of the fixture
    """
    path = os.path.join(os.path.dirname(__file__), 'fixtures', name)
    with open(path, encoding='utf-8') as f:
        return f.read()


ISSUE_TIMELINE = _read_fixture('issue_timeline.html')
ISSUE_TIMELINE_GAP = _read_fixture('issue_timeline_gap.html')
ISSUE_CONVERSATION = _read_fixture('issue_conversation.html')
ISSUE_CONVERSATION_INCOMPLETE = _read_fixture('issue_conversation_incomplete.html')
PULL_PAGE = _read_fixture('pull.html')
PULL_MORE = _read_fixture('pull_more.html')
PULL_MORE_END = _read_fixture('pull_more_end.html')


class TestIsBotLogin:
    """Tests for is_bot_login"""

    @pytest.mark.parametrize('login, expected', [
        ('github-actions[bot]', True),
        ('botapp[bot]', True),
        ('author1', False),
        ('', False),
        (None, False),
    ])
    def test_is_bot_login(self, login, expected):
        """Only a login ending with [bot] names a bot"""
        assert is_bot_login(login) is expected


class TestHtmlToText:
    """Tests for html_to_text"""

    def test_links_images_and_text(self):
        """Links become autolinks, images become markdown images and text is kept"""
        text = html_to_text(
            '<p>Comment 1</p>'
            '<p><a href="https://github.com/user-attachments/assets/1">a.zip</a></p>'
            '<p><img src="https://user-images.githubusercontent.com/1/a.png" alt="shot"></p>'
        )
        assert 'Comment 1' in text
        assert '<https://github.com/user-attachments/assets/1>' in text
        assert '![shot](https://user-images.githubusercontent.com/1/a.png)' in text

    def test_code_blocks_are_skipped(self):
        """The urls inside pre, code, script and style are not part of the text"""
        text = html_to_text(
            '<p>Comment 2</p>'
            '<div class="highlight"><pre>echo https://github.com/user-attachments/assets/2</pre></div>'
            '<p><code>https://github.com/user-attachments/assets/3</code></p>'
            '<script>https://github.com/user-attachments/assets/4</script>'
            '<style>https://github.com/user-attachments/assets/5</style>'
        )
        assert 'Comment 2' in text
        for index in range(2, 6):
            assert f'assets/{index}' not in text

    def test_entities_are_unescaped(self):
        """Entities of the text are unescaped"""
        assert '& <b>' in html_to_text('<p>&amp; &lt;b&gt;</p>')


class TestExtractEmbeddedData:
    """Tests for extract_embedded_data"""

    def test_extract_from_fixture(self):
        """The payload of the real page is extracted into the structs"""
        data = extract_embedded_data(ISSUE_TIMELINE)
        issue = data.payload.issue_viewer_route.data.repository.issue
        assert issue.title == 'Title 1'
        assert issue.body.startswith('Comment 1')
        assert len(issue.timeline_items.edges) > 0
        # The raw JSON text of the script block is kept on the payload
        assert data.raw_json.startswith('{"payload":')
        assert data.raw_json.endswith('}')
        assert data.raw_json in ISSUE_TIMELINE

    @pytest.mark.parametrize('tag', [
        '<script type="application/json" data-target="react-app.embeddedData">',
        '<script data-target="react-app.embeddedData" type="application/json">',
        "<script type='application/json' data-target='react-app.embeddedData'>",
    ])
    def test_attribute_order(self, tag):
        """The script is found whatever the order or the quoting of the attributes"""
        html = '<html>' + tag + '{"payload": {}}</script></html>'
        data = extract_embedded_data(html)
        assert data.payload is not None
        assert data.payload.issue_viewer_route is None

    def test_react_partial_is_not_taken(self):
        """Only the react-app payload is read, a react-partial one is skipped"""
        html = (
            '<script type="application/json" data-target="react-partial.embeddedData">'
            '{"props": {"payload": {"issueViewerRoute": {"data": {}}}}}</script>'
            '<script type="application/json" data-target="react-app.embeddedData">'
            '{"payload": {}}</script>'
        )
        data = extract_embedded_data(html)
        assert data.payload is not None
        assert data.payload.issue_viewer_route is None

    def test_missing_script(self):
        """A page without the embedded payload is refused"""
        with pytest.raises(IssueParseError):
            extract_embedded_data('<html><body>plain page</body></html>')

    def test_invalid_json(self):
        """A payload that is not valid JSON is refused"""
        html = '<script type="application/json" data-target="react-app.embeddedData">not json</script>'
        with pytest.raises(IssueParseError):
            extract_embedded_data(html)

    def test_non_object_payload(self):
        """A payload that is not a JSON object is refused"""
        html = '<script type="application/json" data-target="react-app.embeddedData">[1, 2]</script>'
        with pytest.raises(IssueParseError):
            extract_embedded_data(html)

    def test_non_string_page(self):
        """A non string page is refused"""
        with pytest.raises(IssueParseError):
            extract_embedded_data(b'<html></html>')


class TestParseIssuePayload:
    """Tests for parse_issue_payload on the fixed Issue fixtures"""

    @pytest.fixture
    def ref(self):
        """
        Returns:
            IssueRef: Reference of the fixture Issue
        """
        return IssueRef.parse(URL_ISSUE)

    def _parse(self, html, ref):
        """
        Args:
            html (str): Html of the fixture
            ref (IssueRef): Reference of the Issue

        Returns:
            IssueThread: The parsed thread
        """
        return parse_issue_payload(extract_embedded_data(html), ref)

    def test_timeline_windows(self, ref):
        """The timeline windows give the full thread of the Issue"""
        thread = self._parse(ISSUE_TIMELINE, ref)
        assert thread.title == 'Title 1'
        assert thread.body.startswith('Comment 1')
        assert URL_ASSETS in thread.body
        assert len(thread.comments) == 13
        assert thread.incomplete is False
        assert thread.reason == ''
        # The windows overlap: every node is only read once
        bodies = [comment.body for comment in thread.comments]
        assert bodies[0].startswith('Comment 2')
        assert IMG_SHOT in bodies[0]
        assert [body.split('\n')[0] for body in bodies] == [
            'Comment %d' % index for index in range(2, 15)
        ]
        # Bot comment is kept and marked, ghost author is kept without a login
        bot = thread.comments[1]
        assert bot.is_bot is True
        assert bot.author == 'botapp[bot]'
        assert URL_BOT in bot.body
        assert thread.comments[2].author is None
        assert thread.comments[2].is_bot is False
        assert thread.comments[2].body == 'Comment 4'
        assert sum(1 for comment in thread.comments if comment.author is None) == 2
        assert all(
            comment.is_bot is False for comment in thread.comments if comment.author is None
        )
        # Comments are ordered by time, the ids and the urls are kept
        created = [comment.created_at for comment in thread.comments]
        assert created == sorted(created)
        assert all(isinstance(comment.database_id, int) for comment in thread.comments)
        assert all(
            comment.url.startswith(URL_ISSUE + '#issuecomment-') for comment in thread.comments
        )

    def test_timeline_texts_and_attachment_texts(self, ref):
        """The bot comment is part of texts but not of attachment_texts"""
        thread = self._parse(ISSUE_TIMELINE, ref)
        assert len(thread.texts) == 14
        assert len(thread.attachment_texts) == 13
        assert any('Comment 3' in text for text in thread.texts)
        assert not any('Comment 3' in text for text in thread.attachment_texts)

    def test_timeline_gap(self, ref):
        """Fewer nodes than totalCount marks the thread as incomplete"""
        thread = self._parse(ISSUE_TIMELINE_GAP, ref)
        assert len(thread.comments) == 13
        assert thread.incomplete is True
        assert thread.reason == 'timeline gap'

    def test_conversation(self, ref):
        """The bounded conversation is sorted by time and keeps bot and ghost comments"""
        thread = self._parse(ISSUE_CONVERSATION, ref)
        assert thread.title == 'Title 1'
        assert thread.body.startswith('Comment 1')
        assert len(thread.comments) == 4
        assert thread.incomplete is False
        assert thread.reason == ''
        assert [comment.body.split('\n')[0] for comment in thread.comments] == [
            'Comment 2', 'Comment 3', 'Comment 4', 'Comment 5',
        ]
        assert IMG_SHOT02 in thread.comments[0].body
        assert thread.comments[1].is_bot is True
        assert thread.comments[1].author == 'botapp[bot]'
        assert URL_BOT in thread.comments[1].body
        assert thread.comments[2].author is None
        assert thread.comments[2].is_bot is False
        assert len(thread.texts) == 5
        assert len(thread.attachment_texts) == 4
        assert not any('Comment 3' in text for text in thread.attachment_texts)

    def test_conversation_incomplete(self, ref):
        """A truncated conversation marks the thread as incomplete with its reason"""
        thread = self._parse(ISSUE_CONVERSATION_INCOMPLETE, ref)
        assert [comment.body for comment in thread.comments] == ['Comment 4', 'Comment 5']
        assert thread.incomplete is True
        assert thread.reason == 'budget'

    @pytest.mark.parametrize('payload_json', [
        'null',
        '[]',
        '{}',
        '{"payload": {}}',
        '{"payload": {"issueViewerRoute": {"data": {}}}}',
        '{"payload": {"issueViewerRoute": {"data": {"repository": {"issue": null}}}}}',
        '{"payload": {"issueViewerRoute": {"data": {"repository": {"issue": {"title": "x"}}}}}}',
    ])
    def test_malformed_payload(self, payload_json, ref):
        """A payload without issue data or comment data is refused"""
        html = (
            '<script type="application/json" data-target="react-app.embeddedData">'
            + payload_json + '</script>'
        )
        with pytest.raises(IssueParseError):
            parse_issue_payload(extract_embedded_data(html), ref)


class TestParsePullPage:
    """Tests for parse_pull_page on the fixed pull request fixtures"""

    @pytest.fixture
    def ref(self):
        """
        Returns:
            IssueRef: Reference of the fixture pull request
        """
        return IssueRef.parse(URL_PULL)

    def test_page(self, ref):
        """The page gives the body, the comments and the next timeline url"""
        thread, next_url = parse_pull_page(PULL_PAGE, ref, first_page=True)
        assert thread.title == 'Title 1'
        assert thread.body.startswith('Comment 1')
        assert f'<{URL_ASSETS}>' in thread.body
        assert f'![shot]({IMG_SHOT})' in thread.body
        assert len(thread.comments) == 10
        bodies = [comment.body for comment in thread.comments]
        assert [body.split('\n')[0] for body in bodies] == [
            'Comment %d' % index for index in range(2, 12)
        ]
        assert thread.comments[0].created_at == '2017-02-10T22:44:39Z'
        # The urls of the code block and of the inline code are skipped
        assert URL_ASSETS2 in bodies[0]
        assert '000000000008' not in bodies[0]
        assert URL_CODE_BLOCK not in bodies[0]
        # Bot comment is kept and marked
        assert thread.comments[1].author == 'botapp[bot]'
        assert thread.comments[1].is_bot is True
        assert URL_BOT in bodies[1]
        assert all(not comment.is_bot for comment in thread.comments[:1] + thread.comments[2:])
        # The action of the form is unescaped and resolved to github.com
        assert next_url == URL_MORE_1

    def test_fragment(self, ref):
        """A timeline fragment gives its comments and the next timeline url"""
        thread, next_url = parse_pull_page(PULL_MORE, ref, first_page=False)
        assert thread.body == ''
        assert thread.title == ''
        assert [comment.body.split('\n')[0] for comment in thread.comments] == [
            'Comment 12', 'Comment 13', 'Comment 14',
        ]
        assert URL_MORE in thread.comments[0].body
        assert f'![shot 13]({IMG_SHOT13})' in thread.comments[1].body
        assert next_url == URL_MORE_2

    def test_empty_fragment(self, ref):
        """The last timeline fragment holds no comment and no next page"""
        thread, next_url = parse_pull_page(PULL_MORE_END, ref, first_page=False)
        assert thread.comments == []
        assert thread.body == ''
        assert next_url is None

    def test_page_without_comment_body(self, ref):
        """A pull request page without any comment body is refused"""
        with pytest.raises(IssueParseError):
            parse_pull_page('<html><body>plain page</body></html>', ref, first_page=True)

    def test_form_pointing_outside_github(self, ref):
        """A timeline form pointing outside github.com is refused"""
        html = (
            '<form class="ajax-pagination-form" '
            'action="https://example.com/pull/1/timeline_more_items"></form>'
        )
        with pytest.raises(IssueParseError):
            parse_pull_page(html, ref, first_page=False)

    def test_quote_markdown_decoy_is_ignored(self, ref):
        """The js-comment-body of a data-quote-markdown attribute is not a body"""
        html = (
            '<div data-quote-markdown=".js-comment-body"></div>'
            '<div data-url="/owner1/repo1/pull/1/partials/body">'
            '<div class="comment-body markdown-body js-comment-body"><p>Comment 1</p></div>'
            '</div>'
        )
        thread, next_url = parse_pull_page(html, ref, first_page=True)
        assert thread.body == 'Comment 1'
        assert thread.comments == []
        assert next_url is None
