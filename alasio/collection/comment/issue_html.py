"""
Parse the texts of a GitHub Issue or pull request out of its html page.

The collection CI reads the texts of a thread over the GitHub API, but the
anonymous API is limited by a small hourly quota. This module holds the data
of a thread and the parsers of the two page layouts of GitHub, so a user or a
script without a token can still collect the attachments of a thread:

- A pull request page is server rendered html: the body and every comment are
  `comment-body ... js-comment-body` blocks, the author of a block is the
  `a.author` anchor before it, and the hidden timeline items are loaded by
  requesting the `timeline_more_items` form action until no form is left.
- An Issue page embeds its data as JSON in the
  `<script type="application/json" data-target="react-app.embeddedData">`
  script block: the issue carries `body` plus its comments, either as the
  `timelineItems` / `backTimelineItems` windows or as the bounded
  `conversation` entries. An incomplete payload (a gap between the windows or
  `conversation.complete == false`) marks the thread as incomplete; the Issue
  page has no usable http pagination.

Every comment is kept, the bot authors included (`IssueComment.is_bot` marks
them): the text of a bot comment is part of the thread, but
`IssueThread.attachment_texts` leaves the bot comments out so that the
attachments of a bot comment are never downloaded (a bot quoting an attachment
must not cause a download loop).
"""
import re
from html.parser import HTMLParser
from typing import Any, List, Optional

import msgspec
from yarl import URL

# Host of a page url
GITHUB_HOST = 'github.com'

# Suffix of the login of a GitHub App bot
BOT_SUFFIX = '[bot]'

# The json payload embedded in an Issue page
EMBEDDED_DATA = re.compile(
    r'<script\b[^>]*\bdata-target=["\']react-app\.embeddedData["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)

# Tags whose content is not part of the text of a comment
SKIP_TAGS = frozenset({'pre', 'code', 'script', 'style', 'template', 'textarea'})
# Tags that separate lines of a comment text
BLOCK_TAGS = frozenset({
    'address', 'article', 'blockquote', 'br', 'dd', 'div', 'dl', 'dt', 'fieldset',
    'figcaption', 'figure', 'footer', 'form', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'header', 'hr', 'li', 'main', 'nav', 'ol', 'p', 'section', 'table', 'td', 'th',
    'tr', 'ul',
})


class IssueError(Exception):
    """
    Raised when the page of an Issue or pull request cannot be read.
    """


class IssueParseError(IssueError):
    """
    Raised when the html of a page does not hold the expected data: no embedded
    json, no issue data, no comment body, or an unexpected page layout.
    """


def is_bot_login(login):
    """
    Check whether a login names a GitHub App bot.

    Args:
        login (str | None): Login of an author, None for a deleted user

    Returns:
        bool: True for a login ending with `[bot]`
    """
    return isinstance(login, str) and login.endswith(BOT_SUFFIX)


class _Author(msgspec.Struct, rename={'author_type': '__typename'}):
    """
    The author of an Issue body or comment in the embedded json.

    Attributes:
        login (str | None): Login of the author, None for a deleted user
        author_type (str | None): GraphQL type of the actor, 'Bot' for a bot
    """
    login: Optional[str] = None
    author_type: Optional[str] = None


class _TimelineNode(msgspec.Struct, rename={
    'node_type': '__typename',
    'created_at': 'createdAt',
    'database_id': 'databaseId',
}):
    """
    One node of a timeline window or the comment of a conversation entry.

    The timeline holds events of many GraphQL types; only the fields of an
    `IssueComment` are read and the fields of any other node are ignored.

    Attributes:
        node_type (str | None): GraphQL type of the node, 'IssueComment' for a
            comment
        id (str | None): Node id, used to deduplicate the overlapping windows
        body (str | None): Markdown text of the comment
        url (str | None): Permalink of the comment
        created_at (str | None): ISO8601 time of the comment
        database_id (int | None): Numeric id of the comment
        author (_Author | None): Author of the comment, None for a deleted user
    """
    node_type: Optional[str] = None
    id: Optional[str] = None
    body: Optional[str] = None
    url: Optional[str] = None
    created_at: Optional[str] = None
    database_id: Optional[int] = None
    author: Optional[_Author] = None


class _TimelineEdge(msgspec.Struct):
    """
    One edge of a timeline window.

    Attributes:
        node (_TimelineNode | None): Node of the edge
    """
    node: Optional[_TimelineNode] = None


class _Timeline(msgspec.Struct, rename={'total_count': 'totalCount'}):
    """
    A window of the timeline of an Issue.

    `timelineItems` is the head window and `backTimelineItems` the tail one;
    `total_count` is the number of nodes of the whole timeline, used to detect
    the gap between the windows.

    Attributes:
        total_count (int | None): Number of nodes of the whole timeline
        edges (list[_TimelineEdge]): Nodes of the window
    """
    total_count: Optional[int] = None
    edges: List[_TimelineEdge] = msgspec.field(default_factory=list)


class _ConversationEntry(msgspec.Struct):
    """
    One entry of the bounded conversation of an Issue.

    Attributes:
        kind (str | None): 'comment' for a comment, 'group' for the entries of
            mentions
        timestamp (str | None): ISO8601 time of the entry
        comment (_TimelineNode | None): Comment of a 'comment' entry
    """
    kind: Optional[str] = None
    timestamp: Optional[str] = None
    comment: Optional[_TimelineNode] = None


class _Conversation(msgspec.Struct):
    """
    The bounded conversation of an Issue.

    Attributes:
        entries (list[_ConversationEntry]): Entries of the conversation, the
            newest first
        complete (bool | None): Whether every comment is in the entries
        reason (str | None): Why the conversation was truncated
    """
    entries: List[_ConversationEntry] = msgspec.field(default_factory=list)
    complete: Optional[bool] = None
    reason: Optional[str] = None


class _Issue(msgspec.Struct, rename={
    'timeline_items': 'timelineItems',
    'back_timeline_items': 'backTimelineItems',
}):
    """
    The Issue object of the embedded json, the fields read by the parser.

    Attributes:
        title (str | None): Title of the Issue
        body (str | None): Markdown text of the body
        timeline_items (_Timeline | None): Head window of the timeline
        back_timeline_items (_Timeline | None): Tail window of the timeline
        conversation (_Conversation | None): Bounded conversation of the Issue
    """
    title: Optional[str] = None
    body: Optional[str] = None
    timeline_items: Optional[_Timeline] = None
    back_timeline_items: Optional[_Timeline] = None
    conversation: Optional[_Conversation] = None


class _Repository(msgspec.Struct):
    """
    The repository object of the Issue page json.

    Attributes:
        issue (_Issue | None): Issue of the page
    """
    issue: Optional[_Issue] = None


class _IssueViewerData(msgspec.Struct):
    """
    The data of the Issue viewer route.

    Attributes:
        repository (_Repository | None): Repository of the Issue
    """
    repository: Optional[_Repository] = None


class _IssueViewerRoute(msgspec.Struct):
    """
    The Issue viewer route of the embedded json.

    Attributes:
        data (_IssueViewerData | None): Data of the route
    """
    data: Optional[_IssueViewerData] = None


class _PullRequest(msgspec.Struct):
    """
    The pull request object of the pull request page json.

    Attributes:
        title (str | None): Title of the pull request
    """
    title: Optional[str] = None


class _PullRequestsLayoutRoute(msgspec.Struct, rename={'pull_request': 'pullRequest'}):
    """
    The pull request layout route of the embedded json.

    Attributes:
        pull_request (_PullRequest | None): Metadata of the pull request
    """
    pull_request: Optional[_PullRequest] = None


class _Payload(msgspec.Struct, rename={
    'issue_viewer_route': 'issueViewerRoute',
    'pull_requests_layout_route': 'pullRequestsLayoutRoute',
}):
    """
    The payload of the page json, the routes of the two page kinds.

    Attributes:
        issue_viewer_route (_IssueViewerRoute | None): Data of an Issue page
        pull_requests_layout_route (_PullRequestsLayoutRoute | None): Metadata
            of a pull request page
    """
    issue_viewer_route: Optional[_IssueViewerRoute] = None
    pull_requests_layout_route: Optional[_PullRequestsLayoutRoute] = None


class EmbeddedData(msgspec.Struct):
    """
    The `react-app.embeddedData` json of a page, the fields read by the parser.

    The unknown fields of the page (the layout routes, the feature flags and
    the other fields of the issue object) are ignored by the decoder.

    Attributes:
        payload (_Payload | None): Payload of the page
        raw_json (str): Raw JSON text the payload was decoded from, filled by
            `extract_embedded_data()`
    """
    payload: Optional[_Payload] = None
    raw_json: str = ''


class IssueComment(msgspec.Struct):
    """
    The text of one comment of an Issue or pull request.

    Bot comments are kept, `is_bot` marks them so the download of their
    attachments can be skipped.

    Attributes:
        author (str | None): Login of the author, None for a deleted user
        is_bot (bool): Whether the author is a bot
        body (str): Markdown text of an Issue comment, or the text converted
            from the html of a pull request comment
        created_at (str | None): ISO8601 time of the comment when known
        database_id (int | None): Numeric id of the comment when known
        url (str | None): Permalink of the comment when known
    """
    author: Optional[str] = None
    is_bot: bool = False
    body: str = ''
    created_at: Optional[str] = None
    database_id: Optional[int] = None
    url: Optional[str] = None


class IssueThread(msgspec.Struct):
    """
    The texts of one Issue or pull request.

    Attributes:
        ref (IssueRef): Reference of the thread after its redirects
        title (str): Title of the thread, empty when unknown
        body (str): Text of the body, empty when the thread has none
        comments (list[IssueComment]): Every comment of the thread, bots
            included
        incomplete (bool): Whether some comments could not be read from the
            page
        reason (str): Why the thread is incomplete, empty when it is complete
    """
    ref: Any
    title: str = ''
    body: str = ''
    comments: List[IssueComment] = msgspec.field(default_factory=list)
    incomplete: bool = False
    reason: str = ''

    @property
    def texts(self):
        """
        The texts of the thread for a caller that reads them all: the body and
        every comment, bots included.

        Returns:
            list[str]: Non-empty texts of the body and the comments in order
        """
        texts = [self.body] if self.body else []
        texts.extend(comment.body for comment in self.comments if comment.body)
        return texts

    @property
    def attachment_texts(self):
        """
        The texts of the thread whose attachment links are downloaded: the
        body and the comments of the human authors, the comments of a bot are
        skipped.

        Returns:
            list[str]: Non-empty texts of the body and the non-bot comments in
                order
        """
        texts = [self.body] if self.body else []
        texts.extend(
            comment.body for comment in self.comments
            if comment.body and not comment.is_bot
        )
        return texts


class IssuePage(msgspec.Struct):
    """
    The raw data of one fetched page of a thread.

    Attributes:
        url (str): Url of the page after its redirects
        kind (str): 'json' for the embedded `react-app.embeddedData` payload of
            a page, 'html' for a page without it (a timeline fragment of a pull
            request, which holds only data html: no scripts, styles or links)
        content (str): Raw text of the payload as it was served
    """
    url: str
    kind: str
    content: str


def extract_embedded_data(html_text):
    """
    Read the JSON payload embedded in a page.

    The page holds the payload in the script block of
    `data-target="react-app.embeddedData"`, the same data the bare json
    response of the page carries. The raw JSON text is kept on the returned
    payload (`EmbeddedData.raw_json`), so a caller can write the page data out
    without decoding it again.

    Args:
        html_text (str): Html of the page

    Returns:
        EmbeddedData: The decoded payload, with its raw JSON text

    Raises:
        IssueParseError: If the page has no payload or it is not valid JSON
    """
    if not isinstance(html_text, str):
        raise IssueParseError(f'Page text must be a string, got {type(html_text).__name__}')
    match = EMBEDDED_DATA.search(html_text)
    if match is None:
        raise IssueParseError('No react-app.embeddedData script found in the page')
    raw_json = match.group(1)
    try:
        data = msgspec.json.decode(raw_json, type=EmbeddedData)
    except msgspec.DecodeError as e:
        raise IssueParseError(f'react-app.embeddedData is not valid JSON: {e}') from None
    data.raw_json = raw_json
    return data


class _TextBuilder:
    """
    Collect the text of one rendered markdown html fragment.

    Links become markdown autolinks, images become markdown images, block
    tags separate lines and the content of the code and script tags is
    skipped, so the links of a code block are not attachments.
    """

    def __init__(self):
        """
        Create an empty text builder.
        """
        self.parts = []
        self.skip = 0

    def start(self, tag, attrs):
        """
        Handle the opening tag of the fragment.

        Args:
            tag (str): Lowercase tag name
            attrs (dict[str, str]): Attributes of the tag, lowercased names
        """
        if tag in SKIP_TAGS:
            self.skip += 1
            return
        if self.skip:
            return
        if tag == 'a':
            href = attrs.get('href')
            if href:
                self.parts.append(f' <{href}> ')
        elif tag == 'img':
            src = attrs.get('src')
            if src:
                alt = (attrs.get('alt') or '').replace(']', ' ')
                self.parts.append(f' ![{alt}]({src}) ')
        elif tag in BLOCK_TAGS:
            self.parts.append('\n')

    def end(self, tag):
        """
        Handle the closing tag of the fragment.

        Args:
            tag (str): Lowercase tag name
        """
        if tag in SKIP_TAGS:
            if self.skip:
                self.skip -= 1
            return
        if self.skip:
            return
        if tag in BLOCK_TAGS:
            self.parts.append('\n')

    def data(self, text):
        """
        Handle a text node of the fragment.

        Args:
            text (str): Text of the node
        """
        if not self.skip:
            self.parts.append(text)

    def text(self):
        """
        Returns:
            str: The collected text of the fragment
        """
        return re.sub(r'[ \t]+', ' ', ''.join(self.parts)).strip()


class _HtmlToTextParser(HTMLParser):
    """
    Feed a rendered html fragment into a `_TextBuilder`.
    """

    def __init__(self):
        """
        Create a parser without content.
        """
        super().__init__(convert_charrefs=True)
        self.builder = _TextBuilder()

    @staticmethod
    def _attrs(attrs):
        """
        Args:
            attrs (list[tuple[str, str | None]]): Attributes of a tag

        Returns:
            dict[str, str]: Attributes with lowercased names and no None value
        """
        return {name.lower(): (value or '') for name, value in attrs}

    def handle_starttag(self, tag, attrs):
        """
        Handle an opening tag.

        Args:
            tag (str): Tag name
            attrs (list[tuple[str, str | None]]): Attributes of the tag
        """
        self.builder.start(tag, self._attrs(attrs))

    def handle_startendtag(self, tag, attrs):
        """
        Handle a self closing tag.

        Args:
            tag (str): Tag name
            attrs (list[tuple[str, str | None]]): Attributes of the tag
        """
        self.builder.start(tag, self._attrs(attrs))
        if tag in SKIP_TAGS:
            self.builder.end(tag)

    def handle_endtag(self, tag):
        """
        Handle a closing tag.

        Args:
            tag (str): Tag name
        """
        self.builder.end(tag)

    def handle_data(self, data):
        """
        Handle a text node.

        Args:
            data (str): Text of the node
        """
        self.builder.data(data)


def html_to_text(fragment):
    """
    Convert a rendered html fragment into markdown-like text.

    `a[href]` becomes an autolink, `img[src]` becomes a markdown image, the
    other text is kept, and the content of the `pre` / `code` / `script` /
    `style` tags is skipped.

    Args:
        fragment (str): Html of a comment body

    Returns:
        str: Text of the fragment
    """
    parser = _HtmlToTextParser()
    parser.feed(fragment)
    parser.close()
    return parser.builder.text()


class _PullPageParser(HTMLParser):
    """
    Collect the body and the comments of a pull request page or of one
    `timeline_more_items` fragment.

    An element whose class list holds `js-comment-body` is a comment body (a
    pull request page renders it on a `div`, a fragment of the hidden items
    may render it on a `td`). The author is the last `a.author` anchor before
    the body, the time is the last `relative-time[datetime]` before it. A body
    inside an element with `data-url` ending with `/partials/body` is the body
    of the pull request, the other bodies are comments.
    """

    def __init__(self):
        """
        Create a parser without content.
        """
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.block_count = 0
        self.body = ''
        self.body_target = None
        self.builder = None
        self.comments = []
        self.author = None
        self.author_parts = None
        self.last_time = None
        self.next_action = None

    @staticmethod
    def _attrs(attrs):
        """
        Args:
            attrs (list[tuple[str, str | None]]): Attributes of a tag

        Returns:
            dict[str, str]: Attributes with lowercased names and no None value
        """
        return {name.lower(): (value or '') for name, value in attrs}

    def handle_starttag(self, tag, attrs):
        """
        Handle an opening tag.

        Args:
            tag (str): Tag name
            attrs (list[tuple[str, str | None]]): Attributes of the tag
        """
        self._start(tag, self._attrs(attrs))

    def handle_startendtag(self, tag, attrs):
        """
        Handle a self closing tag.

        Args:
            tag (str): Tag name
            attrs (list[tuple[str, str | None]]): Attributes of the tag
        """
        attrs = self._attrs(attrs)
        self._start(tag, attrs)
        if self.builder is not None:
            self.builder.end(tag)

    def _start(self, tag, attrs):
        """
        Track the opening tag of the page.

        Args:
            tag (str): Tag name
            attrs (dict[str, str]): Attributes of the tag
        """
        entry = {'tag': tag}
        classes = attrs.get('class', '').split()
        if (attrs.get('data-url') or '').endswith('/partials/body'):
            entry['partials_body'] = True
        if tag in ('time', 'relative-time') and attrs.get('datetime'):
            self.last_time = attrs['datetime']
        if tag == 'form' and 'ajax-pagination-form' in classes:
            action = attrs.get('action') or ''
            if 'timeline_more_items' in action and self.next_action is None:
                self.next_action = action
        if self.builder is not None:
            # Inside a comment body: feed the tag to the text builder
            self.builder.start(tag, attrs)
        elif tag == 'a' and 'author' in classes:
            entry['author'] = True
            self.author_parts = []
        elif 'js-comment-body' in classes:
            self.builder = _TextBuilder()
            in_body = any(item.get('partials_body') for item in self.stack)
            self.body_target = 'body' if in_body and not self.body else 'comment'
            entry['body_start'] = True
            self.block_count += 1
        self.stack.append(entry)

    def handle_endtag(self, tag):
        """
        Handle a closing tag.

        Args:
            tag (str): Tag name
        """
        while self.stack:
            entry = self.stack.pop()
            if entry.get('author'):
                self._finish_author()
            if entry.get('body_start'):
                self._finish_body()
            elif self.builder is not None:
                self.builder.end(entry['tag'])
            if entry['tag'] == tag:
                break

    def handle_data(self, data):
        """
        Handle a text node.

        Args:
            data (str): Text of the node
        """
        if self.author_parts is not None:
            self.author_parts.append(data)
        if self.builder is not None:
            self.builder.data(data)

    def _finish_author(self):
        """
        Store the login of the author anchor that just closed.
        """
        if self.author_parts is not None:
            self.author = ''.join(self.author_parts).strip() or None
            self.author_parts = None

    def _finish_body(self):
        """
        Store the text of the comment body that just closed.
        """
        text = self.builder.text() if self.builder is not None else ''
        if self.body_target == 'body':
            self.body = text
        else:
            self.comments.append({
                'author': self.author,
                'created_at': self.last_time,
                'body': text,
            })
        self.builder = None
        self.body_target = None


def _issue_comment_author(author):
    """
    Read the login and the bot flag of a comment author.

    Args:
        author (_Author | None): Author of the embedded json

    Returns:
        tuple[str | None, bool]: Login of the author and whether it is a bot
    """
    if author is None:
        return None, False
    login = author.login or None
    is_bot = author.author_type == 'Bot' or is_bot_login(login)
    return login, is_bot


def _parse_timeline_comments(issue):
    """
    Read the comments of an Issue from its timeline windows.

    `timelineItems` is the head window and `backTimelineItems` the tail one;
    they may overlap, so the nodes are deduplicated by node id. The thread is
    incomplete when fewer nodes than the `totalCount` of the timeline were
    read.

    Args:
        issue (_Issue): Issue object of the embedded json

    Returns:
        tuple[list[IssueComment], bool, str]: Comments, whether the timeline
            has a gap, and the reason of the gap

    Raises:
        IssueParseError: If the issue object has no timeline at all
    """
    timelines = [
        timeline for timeline in (issue.timeline_items, issue.back_timeline_items)
        if timeline is not None
    ]
    if not timelines:
        raise IssueParseError('No timeline data in the issue payload')
    nodes = {}
    total = None
    for timeline in timelines:
        if total is None and timeline.total_count is not None:
            total = timeline.total_count
        for edge in timeline.edges:
            node = edge.node
            if node is not None and node.id is not None:
                nodes.setdefault(node.id, node)
    comments = []
    for node in nodes.values():
        if node.node_type != 'IssueComment':
            continue
        login, is_bot = _issue_comment_author(node.author)
        comments.append(IssueComment(
            author=login,
            is_bot=is_bot,
            body=node.body or '',
            created_at=node.created_at,
            database_id=node.database_id,
            url=node.url,
        ))
    incomplete = total is not None and len(nodes) < total
    return comments, incomplete, 'timeline gap' if incomplete else ''


def _parse_conversation_comments(conversation):
    """
    Read the comments of an Issue from its bounded conversation.

    Only the entries of `kind == 'comment'` carry a comment; the group entries
    are mention aggregates. The conversation is incomplete when its `complete`
    flag is false.

    Args:
        conversation (_Conversation): Conversation object of the embedded json

    Returns:
        tuple[list[IssueComment], bool, str]: Comments, whether the
            conversation was truncated, and the reason of the truncation
    """
    comments = []
    for entry in conversation.entries:
        if entry.kind != 'comment' or entry.comment is None:
            continue
        node = entry.comment
        login, is_bot = _issue_comment_author(node.author)
        comments.append(IssueComment(
            author=login,
            is_bot=is_bot,
            body=node.body or '',
            created_at=entry.timestamp or node.created_at,
            database_id=node.database_id,
            url=node.url,
        ))
    incomplete = conversation.complete is False
    return comments, incomplete, (conversation.reason or '') if incomplete else ''


def parse_issue_payload(data, ref):
    """
    Parse the embedded payload of an Issue page into a thread.

    Both layouts of the comments are supported: the timeline windows
    (`timelineItems` / `backTimelineItems`) and the bounded conversation
    (`conversation`). Comments are ordered by their time; bot comments are
    kept and marked.

    Args:
        data (EmbeddedData): Decoded `react-app.embeddedData` payload
        ref (IssueRef): Reference of the Issue

    Returns:
        IssueThread: The texts and the completeness of the thread

    Raises:
        IssueParseError: If the payload holds no issue data or no comments
    """
    payload = data.payload if isinstance(data, EmbeddedData) else None
    route = payload.issue_viewer_route if payload is not None else None
    inner = route.data if route is not None else None
    repository = inner.repository if inner is not None else None
    issue = repository.issue if repository is not None else None
    if issue is None:
        raise IssueParseError('No issue data in the page payload')
    if issue.conversation is not None:
        comments, incomplete, reason = _parse_conversation_comments(issue.conversation)
    else:
        comments, incomplete, reason = _parse_timeline_comments(issue)
    comments.sort(key=lambda comment: (comment.created_at or '', comment.database_id or 0))
    return IssueThread(
        ref=ref,
        title=issue.title or '',
        body=issue.body or '',
        comments=comments,
        incomplete=incomplete,
        reason=reason,
    )


def _pull_title(data):
    """
    Read the title of a pull request from its embedded payload.

    Args:
        data (EmbeddedData): Decoded `react-app.embeddedData` payload

    Returns:
        str: Title of the pull request, empty when the payload has none
    """
    payload = data.payload if isinstance(data, EmbeddedData) else None
    route = payload.pull_requests_layout_route if payload is not None else None
    pull_request = route.pull_request if route is not None else None
    if pull_request is None:
        return ''
    return pull_request.title or ''


def parse_pull_page(html_text, ref, first_page=True):
    """
    Parse the html of a pull request page or of a timeline fragment.

    Both the page and every `timeline_more_items` fragment render their
    comments as `js-comment-body` elements with the `a.author` anchor before
    them; the body of the pull request is the block inside the
    `/partials/body` container of the page.

    Args:
        html_text (str): Html of the page or of one fragment
        ref (IssueRef): Reference of the pull request
        first_page (bool): Whether this is the page of the pull request
            (a page must hold at least one comment body, a fragment may be
            empty)

    Returns:
        tuple[IssueThread, str | None]: The thread of the page and the url of
            the next timeline fragment, None when every item was read

    Raises:
        IssueParseError: If the page holds no comment body or the timeline
            form points outside github.com
    """
    parser = _PullPageParser()
    parser.feed(html_text)
    parser.close()
    if first_page and parser.block_count == 0:
        raise IssueParseError('No comment body found in the pull request page')
    comments = [
        IssueComment(
            author=item['author'],
            is_bot=is_bot_login(item['author']),
            body=item['body'],
            created_at=item['created_at'],
        )
        for item in parser.comments
    ]
    title = ''
    if first_page:
        try:
            title = _pull_title(extract_embedded_data(html_text))
        except IssueParseError:
            title = ''
    next_url = None
    if parser.next_action:
        try:
            url = URL(f'https://{GITHUB_HOST}').join(URL(parser.next_action))
        except ValueError as e:
            raise IssueParseError(
                f'Pull request timeline form has an invalid action: "{parser.next_action}": {e}'
            ) from None
        if url.scheme != 'https' or url.host != GITHUB_HOST:
            raise IssueParseError(
                f'Pull request timeline form points outside {GITHUB_HOST}: "{parser.next_action}"'
            )
        next_url = str(url)
    thread = IssueThread(ref=ref, title=title, body=parser.body, comments=comments)
    return thread, next_url
