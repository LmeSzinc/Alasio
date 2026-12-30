"""
Download the page data and the attachments of a GitHub Issue or pull request.

    python -m alasio.collection.issue.cli URL --out DIR [--proxy URL]

The command reads the page of the thread without the GitHub API, writes the
raw data of every fetched page and the attachments into the output directory,
and logs every request and every written file.

The requests of the deploy domain ignore the proxy of the environment, so a
proxy is configured with `--proxy`, e.g. `http://127.0.0.1:7890`.
"""
import argparse
import sys

import httpx2
import trio

from alasio.collection.issue.issue import IssueDownloader, IssueError
from alasio.deploy.httpclient.client_async import AsyncHttpClient


def create_client(proxy=None):
    """
    Create the http client of one download.

    The environment of the user is ignored (trust_env=False), the proxy is the
    one the caller passed, never the one a proxy tool left in the environment
    of the process.

    Args:
        proxy (str | None): Proxy url the requests are routed through, e.g.
            'http://127.0.0.1:7890'. Defaults to None: a direct connection

    Returns:
        httpx2.AsyncClient: The client, nothing is connected until the first
            request
    """
    if proxy:
        return httpx2.AsyncClient(trust_env=False, proxy=proxy)
    return httpx2.AsyncClient(trust_env=False)


async def download(url, out, proxy=None):
    """
    Download the page data and the attachments of one thread.

    Args:
        url (str): Url of an Issue or pull request
        out (str): Directory the files are written to; the folder is created
            when it is missing
        proxy (str | None): Proxy url the requests are routed through.
            Defaults to None: a direct connection

    Returns:
        list[AttachmentFile]: Downloaded attachment files in link order
    """
    async with create_client(proxy) as client:
        downloader = IssueDownloader(out, client=AsyncHttpClient(client))
        return await downloader.download_issue(url)


def parse_args(argv=None):
    """
    Parse the command line of the downloader.

    Args:
        argv (list[str] | None): Arguments of the call, sys.argv[1:] by default

    Returns:
        argparse.Namespace: url, out and proxy
    """
    parser = argparse.ArgumentParser(
        prog='python -m alasio.collection.issue.cli',
        description='Download the page data and the attachments of a GitHub Issue or pull request.',
    )
    parser.add_argument('url', help='url of an Issue or pull request')
    parser.add_argument(
        '--out', required=True, metavar='DIR',
        help='directory the page data and the attachments are written to',
    )
    parser.add_argument(
        '--proxy', default=None, metavar='URL',
        help='proxy url of the requests, e.g. http://127.0.0.1:7890',
    )
    return parser.parse_args(argv)


def main(argv=None):
    """
    Command line entry: download one thread into the output directory.

    Args:
        argv (list[str] | None): Arguments of the call, sys.argv[1:] by default

    Returns:
        int: 0 when the downloads succeeded, 1 when the url is refused or the
            thread cannot be read
    """
    args = parse_args(argv)
    try:
        files = trio.run(download, args.url, args.out, args.proxy)
    except (IssueError, ValueError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 1
    print(f'Downloaded {len(files)} attachment(s) into {args.out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
