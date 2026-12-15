"""The browser's file limits. Devbox owns all guest filesystem operations."""

import json

MAX_BYTES = 16 * 1024 * 1024
MAX_FILES = 500
MAX_LISTING = 1024 * 1024


def valid(name):
    return (
        name not in ("", ".", "..")
        and name.isprintable()
        and "/" not in name
        and "\\" not in name
        and len(name.encode()) <= 255
    )


def listing(data: bytes):
    boxes = json.loads(data)
    if not isinstance(boxes, dict) or boxes.keys() != {"inbox", "outbox"}:
        raise ValueError("Invalid Devbox listing")
    for items in boxes.values():
        if not isinstance(items, list) or len(items) > MAX_FILES:
            raise ValueError("Invalid Devbox listing")
        for item in items:
            if (
                not isinstance(item, dict)
                or item.keys() != {"name", "size"}
                or not isinstance(item["name"], str)
                or not valid(item["name"])
                or type(item["size"]) is not int
                or item["size"] < 0
            ):
                raise ValueError("Invalid Devbox file")
    return boxes
