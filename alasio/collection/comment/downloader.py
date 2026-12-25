"""
Download the attachments linked in the texts of an Issue or a pull request.

`CommentDownloader` combines the link parser of declaration.py with the file
downloader of attachment.py: the body and the comments of a thread are parsed
into the attachment URLs, and every URL is downloaded into a file of the
working directory the caller names. With the default concurrency every
download runs as a task of a trio nursery; the concurrency limit belongs to
the HTTP requests, held by the `AttachmentDownloader` limiter (at most
MAX_CONCURRENT requests in flight, the retry wait of a request happens
outside the limiter), so any number of downloads may wait while the budget
never exceeds MAX_CONCURRENT requests. With `concurrency=1` the downloads run
one after another in link order. The downloaded files are returned in link
order whatever order the transfers complete in.

Every attachment is downloaded, whatever section it sits in and whatever
content it holds; the content match of the manifests decides which files are
the assets of the mod (whether a file is a zip archive of the assets or an
image dragged into the thread directly is left to the caller). A link that
failed to download (an expired attachment, 404) is logged as a warning and
skipped, so one dead link does not hide the other attachments.
"""
import trio

from alasio.collection.comment.attachment import MAX_CONCURRENT, AttachmentDownloader, AttachmentError
from alasio.collection.comment.declaration import AttachmentLinks
from alasio.logger import logger


class CommentDownloader:
    """
    Download the attachments of the body and comments of a thread to files.

    Attributes:
        attachments (AttachmentDownloader): Downloader of one URL into the
            working directory, owner of the request limiter
    """

    def __init__(self, work_dir, client=None, token=None, max_bytes=None, concurrency=MAX_CONCURRENT):
        """
        Args:
            work_dir (str): Absolute path of the working directory the files
                are written to; the folder is created by the atomic write of
                a file when it is missing
            client (AsyncHttpClient, optional): Client the downloads run on; a
                client created here is closed by aclose(), an injected one
                belongs to the caller. Defaults to None.
            token (str, optional): Token of the run, sent to `github.com` only.
                Defaults to None: anonymous download.
            max_bytes (int, optional): Limit of one file size in bytes.
                Defaults to None: no limit.
            concurrency (int): Maximum number of HTTP requests in flight; 1
                makes download() run the links one after another in link order.
                Defaults to MAX_CONCURRENT.

        Raises:
            ValueError: If concurrency is not a positive integer
        """
        self.attachments = AttachmentDownloader(
            work_dir, client=client, token=token, max_bytes=max_bytes, concurrency=concurrency
        )

    def __repr__(self):
        return f'{self.__class__.__name__}(work_dir="{self.attachments.work_dir}")'

    async def __aenter__(self):
        """
        Returns:
            CommentDownloader: This downloader
        """
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        """
        Close the client created by this instance, see aclose().

        Args:
            exc_type: Type of the exception that left the context, or None
            exc_value: Exception that left the context, or None
            traceback: Traceback of the exception, or None
        """
        await self.aclose()

    async def aclose(self):
        """
        Close the http client when this instance created it.
        """
        await self.attachments.aclose()

    async def download(self, texts):
        """
        Download every attachment linked in the texts of a thread.

        The texts are parsed by `AttachmentLinks`, so the body and the
        comments of an Issue or a pull request are passed in one call in
        chronological order. Every attachment link is downloaded to a file of
        the working directory. With concurrency above 1 every download runs as
        its own trio task; the HTTP requests of all downloads share the request
        limiter of the downloader, so at most MAX_CONCURRENT requests are in
        flight and a request waiting to retry does not hold a place. With
        concurrency 1 the links are downloaded one after another in link
        order, so the logs of the downloads keep the link order too. The files
        are returned in link order. A failing link is logged as a warning and
        skipped. Whether a file is a zip archive of the assets or another
        attachment (an image dragged into the thread directly) is left to the
        caller.

        Args:
            texts (Iterable[str | None]): Markdown texts of the thread, e.g.
                the body and the non-bot comments; None is treated as an
                empty text

        Returns:
            list[AttachmentFile]: Downloaded files in link order

        Raises:
            DeclarationError: If a text is neither a string nor None
        """
        links = AttachmentLinks(texts)
        if not links:
            logger.info('No attachment link found in the texts')
            return []
        fetched = []

        async def fetch(index, url):
            """
            Download one attachment URL.

            Args:
                index (int): Position of the URL in the links of the texts
                url (str): Attachment URL to download
            """
            try:
                file = await self.attachments.download(url)
            except AttachmentError as e:
                logger.warning(f'Ignored attachment "{url}": {e}')
                return
            fetched.append((index, file))

        if self.attachments.concurrency == 1:
            # Serial downloads: the logs keep the order of the links
            for index, url in enumerate(links):
                await fetch(index, url)
        else:
            async with trio.open_nursery() as nursery:
                for index, url in enumerate(links):
                    nursery.start_soon(fetch, index, url)
        return [file for _, file in sorted(fetched)]
