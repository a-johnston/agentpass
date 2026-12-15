"""The instance is selected by the operator, never by an HTTP request."""

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path

from . import guest_files

GUEST_HELPER = Path(guest_files.__file__).read_text()


async def capture(*command: str, data: bytes = b"", limit: int = 4096) -> bytes:
    pipe = asyncio.subprocess.PIPE
    proc = await asyncio.create_subprocess_exec(*command, stdin=pipe, stdout=pipe)
    try:
        async with asyncio.timeout(30):
            proc.stdin.write(data)
            await proc.stdin.drain()
            proc.stdin.close()
            result = bytearray()
            while chunk := await proc.stdout.read(65536):
                result.extend(chunk)
                if len(result) > limit:
                    raise ValueError("Excessive Devbox output")
            if await proc.wait() != 0:
                raise OSError("Devbox command failed")
            return bytes(result)
    finally:
        if proc.returncode is None:
            proc.kill()
            # Drain pending output so the subprocess transport can close.
            await proc.communicate()


@dataclass(frozen=True)
class Devbox:
    instance: str

    @property
    def command(self):
        return ("devbox", "attach", "--acp", self.instance)

    async def workdir(self):
        value = await capture("devbox", "exec", self.instance, "pwd")
        path = value.decode().removesuffix("\n")
        if not path.startswith("/") or not path.isprintable():
            raise ValueError("Invalid guest working directory")
        return path

    async def files(self, action: str, name: str = "", data: bytes = b""):
        # The general devbox get CLI deliberately permits absolute paths and globs.
        # Keep this narrower interface flat and avoid unpacking archives on the host.
        result = await capture(
            "devbox",
            "exec",
            self.instance,
            "python3",
            "-I",
            "-c",
            GUEST_HELPER,
            action,
            name,
            data=data,
            limit=guest_files.MAX_BYTES if action == "get" else 1024 * 1024,
        )
        if action != "list":
            return result
        listing = json.loads(result)
        for key in ("inbox", "outbox"):
            if not isinstance(listing.get(key), list) or not all(
                isinstance(item, dict)
                and isinstance(item.get("name"), str)
                and guest_files.valid(item["name"])
                and isinstance(item.get("size"), int)
                for item in listing[key]
            ):
                raise ValueError("Invalid guest listing")
        return listing
