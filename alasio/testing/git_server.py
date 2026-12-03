"""
A git server of the test suite, built on the git executable of the machine.

The transports of the project are clients of the git protocol, over a plain tcp
connection (transport_git) and over http (transport_http), so a test of them
needs something that answers with a repository the test controls. `git daemon`
answers the git:// protocol and `git http-backend` answers the smart http one:
the real implementations, shipped with git itself, so the advertisement, the
negotiation and the pack are the ones a real server sends, and no second server
has to be written and trusted here.

The servers are started on a free port of the loopback interface and stopped
with their context manager, so the servers of two workers of the parallel test
suite never meet, and a test never talks to anything but its own machine.

One behaviour of the daemon matters to the client and is covered by the tests
of the transport: it may end the answer with a reset instead of a clean close
(it does on windows), after every byte of the pack has been sent.

The repository itself is built by the plumbing commands of git (`hash-object`,
`mktree`, `commit-tree`), so the object ids, the pack and the negotiation of a
test are the ones of a repository built by `git commit`, without a worktree and
without a user identity of the machine.
"""
import contextlib
import dataclasses
import http.server
import os
import signal
import socket
import stat
import subprocess
import threading
import time

from alasio.ext import env
from alasio.ext.path import PathStr
from alasio.ext.path.atomic import folder_rmtree

# The server is never exposed to the network, a test talks to its own machine
LOOPBACK = '127.0.0.1'
# Seconds to wait until the listening socket of a daemon accepts a connection
START_TIMEOUT = 10
# A port picked by free_port() is free until something else takes it, the
# daemon is started again on another one when that happens
START_ATTEMPTS = 5
# Seconds between two probes of the listening socket
PROBE_INTERVAL = 0.02
# The header block of the output of a CGI program is terminated by this, and
# `git http-backend` writes the lines of the block with it
CGI_HEADER_SEPARATOR = b'\r\n\r\n'


def git(*args, input=b''):
    """
    Run a git command and return what it wrote on stdout.

    Args:
        *args (str): Arguments of the command
        input (bytes): Content of the standard input

    Returns:
        bytes: Content of the standard output

    Raises:
        RuntimeError: When git exits with a non zero code, with its stderr
    """
    arguments = ('git',) + tuple(str(arg) for arg in args)
    result = subprocess.run(arguments, input=input, capture_output=True)
    if result.returncode:
        stderr = result.stderr.decode(errors='replace').strip()
        raise RuntimeError(f'{" ".join(arguments)} exited with {result.returncode}: {stderr}')
    return result.stdout


class GitRepository:
    """
    A bare repository built by the plumbing commands of git.

    A commit is written the way git writes it: one blob per file, a tree, and a
    commit object.
    """

    def __init__(self, path):
        """
        Args:
            path (str): Folder of the repository, created by build()
        """
        self.path = PathStr.new(path)

    @classmethod
    def build(cls, folder, name='server.git'):
        """
        Create an empty bare repository in a folder.

        Args:
            folder (str): Folder that holds the repository
            name (str): Name of the repository folder. Defaults to 'server.git'.

        Returns:
            GitRepository: The repository
        """
        repo = cls(PathStr.new(folder).joinpath(name))
        git('init', '--quiet', '--bare', repo.path)
        # The machine of a developer or of a runner may have no identity
        # configured, and a commit cannot be written without one
        git('-C', repo.path, 'config', 'user.name', 'alasio')
        git('-C', repo.path, 'config', 'user.email', 'alasio@example.com')
        return repo

    def commit(self, files, message='commit', parent=None):
        """
        Write a commit holding a mapping of file name to content.

        Args:
            files (dict[str, bytes]): Content of the files in the root of the tree
            message (str): Commit message
            parent (str): Sha1 of the parent commit, none for the first commit

        Returns:
            str: Sha1 of the commit
        """
        entries = ''
        for name, content in files.items():
            sha = git('-C', self.path, 'hash-object', '-w', '--stdin', input=content).strip().decode()
            entries += f'100644 blob {sha}\t{name}\n'
        tree = git('-C', self.path, 'mktree', input=entries.encode()).strip().decode()
        arguments = ['-C', self.path, 'commit-tree', tree, '-m', message]
        if parent is not None:
            arguments += ['-p', parent]
        return git(*arguments).strip().decode()

    def update_ref(self, ref, sha):
        """
        Point a reference at a commit.

        Args:
            ref (str): Name of the reference, e.g. refs/tags/v0.5.1
            sha (str): Sha1 of a commit
        """
        git('-C', self.path, 'update-ref', ref, sha)

    def read_blob(self, sha):
        """
        Read a blob back, to check what a commit holds.

        Args:
            sha (str): Sha1 of the blob

        Returns:
            bytes: Content of the blob
        """
        return git('-C', self.path, 'cat-file', 'blob', sha)


@dataclasses.dataclass(frozen=True)
class GitServer:
    """
    The address of a repository being served.

    Attributes:
        url (str): Url of the repository, e.g. git://127.0.0.1:51235/server.git
            of a `git daemon`, or http://127.0.0.1:51235/server.git of a `git
            http-backend`
        port (int): Port the server listens on
        repo (PathStr): Folder of the served repository
    """

    url: str
    port: int
    repo: PathStr


@contextlib.contextmanager
def serve_repository(repo):
    """
    Serve one repository with `git daemon` until the context exits.

    Args:
        repo (str): Folder of the bare repository to serve

    Yields:
        GitServer: The address of the repository

    Raises:
        RuntimeError: When the daemon cannot be started, with the reason
    """
    repo = PathStr.new(repo)
    folder = repo.uppath(1)
    reason = 'the daemon did not start'
    for _ in range(START_ATTEMPTS):
        port = free_port()
        process = subprocess.Popen(
            (
                'git', 'daemon',
                '--reuseaddr',
                '--export-all',
                f'--base-path={folder}',
                f'--listen={LOOPBACK}',
                f'--port={port}',
                # The daemon has nothing to say that the test wants to read
                '--log-destination=none',
            ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            # The `git` process behind the handle only starts git-daemon and
            # waits for it, so the tree has to be killed as a whole (see
            # stop()): a session of its own makes the group of the handle the
            # tree, and keeps it out of the group of the test run (windows
            # ignores the flag and kills the tree with taskkill /T instead)
            start_new_session=not env.WINDOWS,
        )
        if wait_until_listening(process, port):
            try:
                yield GitServer(url=f'git://{LOOPBACK}:{port}/{repo.name}', port=port, repo=repo)
            finally:
                stop(process)
            return
        # The daemon is either gone or unable to listen, and a daemon that is
        # still running would keep its port for the rest of the run
        if process.poll() is not None:
            reason = f'the daemon exited with {process.returncode}'
        else:
            reason = 'the daemon did not listen'
        stop(process)
    raise RuntimeError(f'cannot serve {repo}: {reason}')


class _SmartHttpHandler(http.server.BaseHTTPRequestHandler):
    """
    Answer one smart http request of a served repository.

    The request is handed to `git http-backend`, the CGI program of git that
    serves a repository over http, so the advertisement, the negotiation and
    the pack of the answer are the ones of git itself.

    Attributes:
        server (http.server.ThreadingHTTPServer): The server, its folder is the
            root the requests are served from
    """
    # The answer is complete in memory before it is written, so its length
    # ends it and the connection is kept for the next request
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        """Serve the advertisement of a repository."""
        self._serve_cgi()

    def do_POST(self):
        """Serve the negotiation and the pack of a fetch."""
        self._serve_cgi()

    def log_message(self, format, *args):
        """Keep the access log of the server out of the output of the run."""

    def _serve_cgi(self):
        """Run `git http-backend` for the request and write its answer."""
        path, _, query = self.path.partition('?')
        body = b''
        if self.command == 'POST':
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))

        cgi = {
            'GIT_PROJECT_ROOT': str(self.server.folder),
            # Every repository of the folder of the test is served
            'GIT_HTTP_EXPORT_ALL': '1',
            'REQUEST_METHOD': self.command,
            'PATH_INFO': path,
            'QUERY_STRING': query,
            'CONTENT_TYPE': self.headers.get('Content-Type', ''),
            'CONTENT_LENGTH': str(len(body)),
            'REMOTE_ADDR': LOOPBACK,
        }
        # The version of the protocol the client asks for, on the variable git
        # reads it from: a web server passes the Git-Protocol header of the
        # request on as GIT_PROTOCOL
        protocol = self.headers.get('Git-Protocol')
        if protocol:
            cgi['GIT_PROTOCOL'] = protocol

        result = subprocess.run(
            ('git', 'http-backend'),
            input=body,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, **cgi},
        )
        if result.returncode:
            self._write_answer(
                500, [('Content-Type', 'text/plain; charset=utf-8')],
                result.stderr or b'git http-backend failed')
            return

        head, sep, answer = result.stdout.partition(CGI_HEADER_SEPARATOR)
        if not sep:
            # No header block, the whole output is the answer
            head, answer = b'', result.stdout
        status, headers = parse_cgi_headers(head)
        self._write_answer(status, headers, answer)

    def _write_answer(self, status, headers, body):
        """
        Answer the request with the output of the CGI program.

        Args:
            status (int): Status of the answer
            headers (list[tuple[str, str]]): Headers of the answer, the length
                of the body and the connection are decided here
            body (bytes): Content of the answer
        """
        self.send_response(status)
        for name, value in headers:
            if name.lower() in ('status', 'content-length', 'connection'):
                continue
            self.send_header(name, value)
        # The answer is complete in memory: its length ends it, whatever the
        # CGI program wrote (a smart http answer may carry no length at all, a
        # CGI ends where its process ends)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()


def parse_cgi_headers(head):
    """
    Read the header block of the output of a CGI program.

    Args:
        head (bytes): Lines of the block, without the blank line that ends it

    Returns:
        tuple[int, list[tuple[str, str]]]: Status of the answer, and the
            headers to answer with, without the Status line that is not a
            header of http
    """
    status = 200
    headers = []
    for line in head.splitlines():
        name, sep, value = line.partition(b':')
        if not sep:
            continue
        name = name.strip().decode('latin-1')
        value = value.strip().decode('latin-1')
        if name.lower() == 'status':
            status = int(value.partition(' ')[0])
        else:
            headers.append((name, value))
    return status, headers


@contextlib.contextmanager
def serve_http_repository(repo):
    """
    Serve one repository over smart http until the context exits.

    `git http-backend` answers every request, run by a thread of a local http
    server that listens on a free port of the loopback interface, so the
    advertisement, the negotiation and the pack are the ones git itself sends.

    Args:
        repo (str): Folder of the bare repository to serve

    Yields:
        GitServer: The address of the repository, an http url

    Raises:
        RuntimeError: When the server cannot be started, with the reason
    """
    repo = PathStr.new(repo)
    try:
        server = http.server.ThreadingHTTPServer((LOOPBACK, 0), _SmartHttpHandler)
    except OSError as e:
        raise RuntimeError(f'cannot serve {repo}: the server did not bind: {e}') from None
    # The folder the requests are served from, the root of every repository
    server.folder = repo.uppath(1)
    thread = threading.Thread(target=server.serve_forever, name='git-http-server', daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        yield GitServer(url=f'http://{LOOPBACK}:{port}/{repo.name}', port=port, repo=repo)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def free_port():
    """
    Ask the system for a port nothing listens on, then release it.

    Returns:
        int: The port
    """
    with socket.socket() as probe:
        probe.bind((LOOPBACK, 0))
        return probe.getsockname()[1]


def wait_until_listening(process, port):
    """
    Wait until the daemon of a port accepts a connection.

    Args:
        process (subprocess.Popen): The daemon
        port (int): Port it was asked to listen on

    Returns:
        bool: True when the port answers, False when the daemon exited instead
    """
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        try:
            with socket.create_connection((LOOPBACK, port), timeout=0.2):
                return True
        except OSError:
            time.sleep(PROBE_INTERVAL)
    return False


def stop(process):
    """
    Stop a daemon and the children it started.

    `git daemon` is a dashed command: the `git` process behind the handle
    starts `git-daemon`, waits for it, and it is the child that listens and
    serves the connections. Killing the process behind the handle therefore
    leaves the listener behind, and the port of that test stays bound for the
    rest of the run (the daemon also starts a child per connection, which the
    same kill takes down). On windows the tree is taken down by taskkill; on
    POSIX the daemon is started in a session of its own (see serve_repository),
    so the group of the handle is the tree.

    Args:
        process (subprocess.Popen): The daemon
    """
    if env.WINDOWS:
        # taskkill reports a pid that is already gone as an error instead of
        # failing the test
        subprocess.run(
            ('taskkill', '/F', '/T', '/PID', str(process.pid)),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        # The daemon leads a session of its own (see serve_repository), so its
        # pid is the id of the group that holds the whole tree, and the group
        # outlives the leader for as long as a child of it is alive
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            # no group of that id: the tree is already gone, or the daemon was
            # started without a session of its own
            if process.poll() is None:
                process.kill()
    process.wait()


def remove_folder(folder):
    """
    Remove the folder of a repository.

    Git marks the objects of a repository read-only on windows, so a plain
    rmtree leaves them behind and the folder of a test stays in temp forever.

    Args:
        folder (str): Folder to remove
    """
    for root, _, files in os.walk(folder):
        for name in files:
            try:
                os.chmod(os.path.join(root, name), stat.S_IWRITE)
            except OSError:
                pass
    folder_rmtree(folder)
