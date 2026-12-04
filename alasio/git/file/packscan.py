"""
Whether a pack and its idx hold exactly the objects of one version pair.

An update pack of the range `latest ^ old` holds `reachable(latest)` minus
`reachable(old)`, and nothing else. The pack itself is the only source of that
answer: the sha1 table of the idx locates every entry, so walking the objects of
the pack from `latest` reaches exactly the objects the range holds, and the
objects the idx names are the ones a client receives.

    every object of the idx is reachable from latest inside the pack
    latest is one of them, old is not

An edge that leaves the pack is an object the client already has, so it is the
boundary of the range and not followed. A pack of a newer version has objects
above latest, a pack of two branches has a second tip, and both leave objects
that the walk never reaches. A pack whose boundary slid older holds `old`
itself, which the second test refuses.

A pack of no object holds no commit, so no pair can be its pair. Its idx names
no entry, which is a table IdxFile refuses to read at all: that refusal is
raised, and the caller rebuilds the artifact, as it does for every pack whose
two files do not describe a readable object set.

The reading is the one the project already has: PackFile slices the entries out
of the pack by the sha1 of its idx, and the object manager resolves the delta
chains of the entries it reads. Only commits and trees are read: a blob is
named by the tree entry that points at it and is never decompressed here.

Usage:
    from alasio.git.file.packscan import pack_is_of_pair

    if pack_is_of_pair(pack, idx, latest, old):
        keep the artifact
"""

from alasio.git.file.exception import ObjectBroken, PackBroken
from alasio.git.file.pack import PackFile
from alasio.git.stage.genidx import GenIdx


def pack_reader(pack_data, idx_data):
    """
    The object reader of a pack and its idx, both already in memory.

    The two halves the project already has are put together: PackFile slices
    the entries out of the pack by the sha1 of the idx, and the object manager
    of GenIdx resolves the delta chains of the entries it is asked for. The
    manager is pointed at that one pack, so `ofs-delta` bases are looked up in
    it and every sha1 is answered from the bytes of the pack.

    Args:
        pack_data (bytes | memoryview): The pack, header to trailing checksum
        idx_data (bytes | memoryview): Its idx, including its own trailing sha1

    Returns:
        GenIdx: A manager whose cat() reads the objects of the pack

    Raises:
        PackBroken: If the idx or the pack is not readable, or an offset of the
            idx points outside the pack
    """
    pack = PackFile.from_bytes(pack_data, idx_data)
    reader = GenIdx('')
    reader.dict_object = {}
    reader.dict_object_data = pack.dict_object_data
    reader.dict_object_unread = {}
    reader.dict_object_from = dict.fromkeys(pack.dict_object_data, pack)
    return reader


def reached_objects(reader, objects, latest):
    """
    Every object of the pack that is reachable from `latest` inside it.

    The walk follows the two kinds of edge a pack of a range has: a commit to
    its parents and its tree, a tree to its folders and its blobs. An edge to a
    sha1 the idx does not name leaves the pack, which is the boundary of the
    range: the client already holds that object, so it is not followed.

    Args:
        reader (GenIdx): The reader of pack_reader()
        objects (set[str]): Hex sha1 every entry of the idx names
        latest (str): Commit the walk starts at

    Returns:
        set[str]: Hex sha1 of every object reached, including the blobs named
            by the trees of the range

    Raises:
        PackBroken: If an object of the pack cannot be read
    """
    seen = set()
    stack = [latest]
    while stack:
        sha1 = stack.pop()
        if sha1 in seen:
            continue
        # an edge out of the pack is the boundary of the range, not a defect:
        # the commit of the other side, and the tree or blob the client has
        if sha1 not in objects:
            continue
        seen.add(sha1)
        try:
            obj = reader.cat(sha1)
        except KeyError:
            raise PackBroken(f'The pack does not hold object {sha1} the idx names') from None
        except ObjectBroken as e:
            raise PackBroken(f'Cannot read object {sha1} of the pack: {e}') from None
        # type 1 is a commit, type 2 is a tree, see GitObject.type
        if obj.type == 2:
            for entry in obj.decoded:
                # a folder is the tree it points at, a gitlink is a commit of
                # another repository and not an object of this one
                if entry.mode == b'40000':
                    stack.append(entry.sha1)
                elif entry.mode != b'160000' and entry.sha1 in objects:
                    # a blob is named by the entry and never read here
                    seen.add(entry.sha1)
        elif obj.type == 1:
            commit = obj.decoded
            stack.append(commit.tree)
            parents = commit.parent
            if isinstance(parents, str):
                stack.append(parents)
            elif parents:
                stack.extend(parents)
    return seen


def pack_is_of_pair(pack_data, idx_data, latest, old):
    """
    Whether a pack and its idx are the artifact of one version pair.

    The pack is the artifact of `(latest, old)` when the objects its idx names
    are exactly the objects the pack holds inside the range, see the module
    docstring. Nothing outside the two byte strings is read: no clone, no git
    process, and no record of an earlier run.

    Args:
        pack_data (bytes | memoryview): The pack, header to trailing checksum
        idx_data (bytes | memoryview): Its idx, including its own trailing sha1
        latest (str): Commit the client updates to
        old (str): Commit the client already has

    Returns:
        bool: True when the pack is the artifact of the pair. False is not an
            error: the caller builds the artifact again

    Raises:
        PackBroken: If the idx or the pack cannot be read, the pack does not
            hold an object its idx names, or the idx describes no object at all
    """
    reader = pack_reader(pack_data, idx_data)
    objects = set(reader.dict_object_data)
    if old in objects or latest not in objects:
        return False
    return reached_objects(reader, objects, latest) == objects
