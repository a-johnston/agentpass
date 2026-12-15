"""Standalone guest-side helper. Sent to python3 -I in the container, never a host file API."""

import json
import os
import stat
import sys
import tempfile

MAX_BYTES = 16 * 1024 * 1024
MAX_FILES = 500


def valid(name):
    return (
        name not in ("", ".", "..")
        and name.isprintable()
        and "/" not in name
        and "\\" not in name
        and len(name.encode()) <= 255
    )


def entries(folder):
    result = []
    with os.scandir(folder) as files:
        for file in files:
            if valid(file.name) and file.is_file(follow_symlinks=False):
                result.append({"name": file.name, "size": file.stat(follow_symlinks=False).st_size})
                if len(result) >= MAX_FILES:
                    break
    return sorted(result, key=lambda entry: entry["name"])


def transfer(action, name, inbox, outbox):
    if action == "list":
        print(json.dumps({"inbox": entries(inbox), "outbox": entries(outbox)}))
        return
    if not valid(name):
        raise ValueError("Invalid name")
    if action == "put":
        data = sys.stdin.buffer.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("Too large")
        # Publish only complete files; link refuses to overwrite an existing name.
        with tempfile.NamedTemporaryFile(dir=inbox) as temp:
            temp.write(data)
            temp.flush()
            os.link(temp.name, os.path.join(inbox, name), follow_symlinks=False)
    elif action == "get":
        # A prior listing isn't proof that the current object is still a regular file.
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(os.path.join(outbox, name), flags), "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise ValueError("Not a file")
            data = file.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Too large")
            sys.stdout.buffer.write(data)
    else:
        raise ValueError("Invalid operation")


if __name__ == "__main__":
    transfer(sys.argv[1], sys.argv[2], "/devbox/inbox", "/devbox/outbox")
