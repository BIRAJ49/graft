"""Local content-addressed evidence objects."""

import hashlib
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

DIGEST = re.compile(r"sha256:([0-9a-f]{64})")
MAX_JSON_BYTES = 8 * 1024 * 1024


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def object_name(digest):
    match = DIGEST.fullmatch(digest) if isinstance(digest, str) else None
    if not match:
        raise ValueError("Invalid SHA-256 object identity")
    return match[1]


@contextmanager
def open_object(root, key, *, max_bytes):
    name = object_name(key)
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root_fd)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
                raise ValueError("Object must be a bounded regular file")
            yield source
    finally:
        os.close(root_fd)


def read_blob(root, key, *, max_bytes=MAX_JSON_BYTES):
    with open_object(root, key, max_bytes=max_bytes) as source:
        data = source.read(max_bytes + 1)
    if len(data) > max_bytes or sha(data) != key:
        raise ValueError("Evidence digest mismatch or size limit exceeded")
    return data


def store_blob(root, data):
    key = sha(data)
    target = Path(root) / object_name(key)
    handle = NamedTemporaryFile(dir=root, delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(data)
        try:
            os.link(temporary, target)
        except FileExistsError:
            read_blob(root, key, max_bytes=len(data))
    finally:
        temporary.unlink()
    return key
