import os
from typing import Literal

from msgspec import Struct

from alasio.ext.cache import cached_property
from alasio.ext.path.atomic import atomic_read_bytes, atomic_remove, atomic_write
from alasio.ext.path.calc import joinnormpath, subpath, to_posix
from alasio.ext.path.iter import iter_files
from alasio.git.stage.base import GitRepoBase
from alasio.git.stage.gitconfig import GitConfig
from alasio.logger import logger


class LooseRef(Struct):
    sha1: str = ''
    ref: str = ''


def parse_loose_ref(content):
    """
    Args:
        content (bytes): commit sha1 or ref like "ref: refs/heads/dev"

    Returns:
        LooseRef:

    Raises:
        ValueError:
    """
    content = content.strip()
    if content.startswith(b'ref: '):
        try:
            ref = content[5:].decode('utf-8')
        except UnicodeDecodeError as e:
            raise ValueError(e)
        return LooseRef(ref=ref)
    if len(content) == 40:
        try:
            sha = content.decode('ascii')
        except UnicodeDecodeError as e:
            raise ValueError(e)
        return LooseRef(sha1=sha)
    raise ValueError(f'Invalid loose ref: {content}')


def parse_packed_refs(content):
    """
    Args:
        content (bytes):

    Returns:
        dict[str, str]: ref, sha1
            for tags, sha1 can be commit sha1 or tag sha1
    """
    out = {}
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        # ignore comment and header labels
        if line.startswith(b'#'):
            continue
        # ignore peeled tags
        if line.startswith(b'^'):
            continue

        sha, sep, ref = line.partition(b' ')
        if not sep:
            continue
        # validate sha1 and ref
        try:
            sha = sha.decode('ascii')
        except UnicodeDecodeError:
            continue
        if not len(sha) == 40:
            continue
        try:
            ref = ref.decode('utf-8')
        except UnicodeDecodeError:
            continue
        out[ref] = sha

    return out


def parse_shallow(content):
    """
    Parse the commit sha1s of a .git/shallow file.

    Args:
        content (bytes): Content of the shallow file, one commit sha1 per line

    Returns:
        list[str]: Commit sha1s, malformed lines are skipped
    """
    out = []
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            sha = line.decode('ascii')
        except UnicodeDecodeError:
            continue
        if len(sha) != 40:
            continue
        out.append(sha)
    return out


class GitRef(GitRepoBase):
    @cached_property
    def _packed_refs(self):
        """
        Returns:
            dict[str, str]: ref, sha1
                for tags, sha1 can be commit sha1 or tag sha1
        """
        file = joinnormpath(self.path, '.git/packed-refs')
        try:
            content = atomic_read_bytes(file)
        except FileNotFoundError:
            return {}
        return parse_packed_refs(content)

    @cached_property
    def ref_all(self):
        """
        Get all refs of the repository, the packed refs merged with the loose
        refs

        A loose ref overrides the packed ref of the same name, a symbolic ref is
        solved to the sha1 it points to, an unsolved one is dropped with an
        error log.

        Returns:
            dict[str, str]: ref, sha1
                for tags, sha1 can be commit sha1 or tag sha1
        """
        # a copy: the loose refs are merged into the result, the cache of
        # _packed_refs must keep packed refs only (ref_get falls back to it),
        # and a caller gets a dict it can modify without changing that cache
        out = dict(self._packed_refs)
        root = joinnormpath(self.path, '.git')

        # iter loose refs
        unsolved = {}
        for file in iter_files(joinnormpath(self.path, '.git/refs'), recursive=True):
            try:
                content = atomic_read_bytes(file)
                loose = parse_loose_ref(content)
            except FileNotFoundError:
                continue
            except ValueError as e:
                logger.error(f'GitRef error, {e}, at file "{file}"')
                continue
            path = to_posix(subpath(file, root))
            if loose.sha1:
                # loose refs can override packed refs
                out[path] = loose.sha1
            elif loose.ref:
                unsolved[path] = loose.ref
            else:
                # this shouldn't happen
                logger.error(f'GitRef error, no sha1 nor ref, at file {file}')

        # solve refs
        if unsolved:
            while 1:
                new = {}
                for path, ref in unsolved.items():
                    if ref in out:
                        # reference an existing ref
                        out[path] = out[ref]
                    else:
                        # unsolved, try next round
                        new[path] = ref
                if not new:
                    break
                if len(new) == len(unsolved):
                    logger.error(f'GitRef error, failed to solve ref, remains: {new}')
                    break
                unsolved = new

        return out

    def ref_get(self, ref):
        """
        Solve symbolic refs in a loop instead of recursion, so cyclic refs
        can be caught with a visited set.

        Args:
            ref (str): E.g. refs/heads/master, HEAD

        Returns:
            str: sha1, or empty string ""
        """
        # solve symbolic refs in a loop, the visited set catches cyclic refs
        visited = set()
        while 1:
            if ref in visited:
                # cyclic ref, cannot be solved
                logger.error(f'GitRef error, cyclic ref, at ref "{ref}"')
                return ''
            visited.add(ref)
            file = joinnormpath(self.path, f'.git/{ref}')
            try:
                content = atomic_read_bytes(file)
                loose = parse_loose_ref(content)
            except FileNotFoundError:
                # no loose ref. lookup packed refs
                return self._packed_refs.get(ref, '')
            except ValueError as e:
                logger.error(f'GitRef error, {e}, at file "{file}"')
                return ''
            if loose.sha1:
                return loose.sha1
            if loose.ref:
                # solve the target ref in the next loop
                ref = loose.ref
                continue
            # this shouldn't happen
            logger.error(f'GitRef error, no sha1 nor ref, at file {file}')
            return ''

    def head_get(self, head: Literal['HEAD', 'ORIG_HEAD'] = None):
        """
        Get current git HEAD or ORIG_HEAD

        Args:
            head: None to get head with fallback, or input specific head

        Returns:
            str: sha1, or empty string ""
        """
        if head is None:
            heads = ['HEAD', 'ORIG_HEAD']
        else:
            heads = [head]

        for head in heads:
            file = joinnormpath(self.path, f'.git/{head}')
            try:
                content = atomic_read_bytes(file)
                loose = parse_loose_ref(content)
            except FileNotFoundError:
                # no head file, try another
                continue
            except ValueError as e:
                logger.error(f'GitRef.head_get error, {e}, at file "{file}"')
                return ''
            if loose.sha1:
                return loose.sha1
            if loose.ref:
                return self.ref_get(loose.ref)

        return ''

    def get_shallow(self):
        """
        Get the shallow boundary commits of the repository.

        A shallow clone (git clone --depth, fetch --depth, or a checkout with
        fetch-depth: 1) records the commits whose parents were not fetched in
        .git/shallow. A complete repository has no such file or an empty one.

        Returns:
            list[str]: Commit sha1s of the shallow boundary, empty when the
                repository holds its full history
        """
        file = joinnormpath(self.path, '.git/shallow')
        try:
            content = atomic_read_bytes(file)
        except FileNotFoundError:
            return []
        return parse_shallow(content)

    def has_promisor_pack(self):
        """
        Check if the repository holds a promisor pack.

        A partial clone marks every pack fetched from its promisor remote with
        a `.promisor` sidecar file in `.git/objects/pack`.

        Returns:
            bool: True when at least one `.promisor` file exists
        """
        folder = joinnormpath(self.path, '.git/objects/pack')
        return next(iter_files(folder, ext='.promisor'), None) is not None

    def has_promisor_config(self):
        """
        Check if the repository config declares a partial clone or promisor remote.

        Recognizes `extensions.partialClone`, `remote.<name>.promisor = true`
        and `remote.<name>.partialCloneFilter` in `.git/config`.

        Returns:
            bool: True when a partial clone or promisor remote is configured
        """
        file = joinnormpath(self.path, '.git/config')
        config = GitConfig(file)
        config.read()
        for section, items in config.config.items():
            section = section.strip()
            parts = section.split(maxsplit=1)
            name = parts[0].lower()
            keys = {key.strip().lower(): value for key, value in items.items()}
            if name == 'extensions':
                if (keys.get('partialclone') or '').strip():
                    return True
                continue
            if name == 'remote':
                # [remote "name"], a remote without a subsection is not one
                if len(parts) < 2 or not parts[1].startswith('"'):
                    continue
            elif not (name.startswith('remote.') and len(name) > len('remote.')):
                # neither [remote "name"] nor the deprecated [remote.name]
                continue
            if 'promisor' in keys:
                value = keys['promisor']
                if value is None or value.strip().lower() not in ('', 'false', 'no', 'off', '0'):
                    return True
            if (keys.get('partialclonefilter') or '').strip():
                return True
        return False

    def ref_set(self, ref, target_sha1='', target_ref=''):
        """
        Args:
            ref (str): E.g. refs/heads/master, HEAD
            target_sha1 (str):
            target_ref (str): E.g. refs/remotes/origin/master
        """
        if target_sha1:
            content = f'{target_sha1}\n'
        elif target_ref:
            content = f'ref: {target_ref}\n'
        else:
            return

        file = joinnormpath(self.path, f'.git/{ref}')
        atomic_write(file, content)

    def ref_del(self, ref):
        """
        Args:
            ref (str):

        Returns:
            bool: If removed
        """
        file = joinnormpath(self.path, f'.git/{ref}')
        return atomic_remove(file)

    def ref_exist(self, ref):
        """
        Args:
            ref (str):

        Returns:
            bool:
        """
        file = joinnormpath(self.path, f'.git/{ref}')
        return os.path.exists(file)
