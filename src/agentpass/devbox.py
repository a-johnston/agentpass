"""The instance is selected by the operator, never by an HTTP request."""

import asyncio
import json
import logging
import re
import sys
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field

from . import guest_files

log = logging.getLogger(__name__)


async def capture(
    *command: str,
    data: bytes = b"",
    limit: int = 4096,
    timeout: float | None = 30,
    start_new_session: bool = False,
) -> bytes:
    pipe = asyncio.subprocess.PIPE
    proc = await asyncio.create_subprocess_exec(
        *command, stdin=pipe, stdout=pipe, start_new_session=start_new_session
    )
    try:
        async with asyncio.timeout(timeout):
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


async def describe(instance: str) -> dict[str, str]:
    """Read public labels once at launcher startup, never in response to a link preview."""
    details = {"System": "Linux"}
    try:
        release = await capture("devbox", "exec", instance, "cat", "/etc/os-release", limit=8192)
        for line in release.decode().splitlines():
            if line.startswith("PRETTY_NAME="):
                details["System"] = line.split("=", 1)[1].strip("\"'")
                break
        rows = json.loads(await capture("devbox", "ls", "--json", limit=1024 * 1024))
        matches = [
            r for r in rows if r["id"] == instance or r["id"].removeprefix("devbox-").startswith(instance)
        ]
        if len(matches) == 1 and (name := matches[0].get("harness")) not in (None, "?", "shell"):
            details["Harness"] = {"pi": "Pi", "claude": "Claude"}.get(name, name)
    except (OSError, ValueError, KeyError, TypeError):
        pass  # Optional labels; don't make sharing dependent on discovery.
    return details


@dataclass(frozen=True)
class Devbox:
    instance: str
    details: dict[str, str] = field(default_factory=dict)

    @property
    def command(self):
        return ("devbox", "attach", "--acp", self.instance)

    @property
    def title(self):
        return self.instance

    def open(self):
        """Operator-owned instances need neither provisioning nor removal."""
        return nullcontext(self)

    async def workdir(self):
        value = await capture("devbox", "exec", self.instance, "pwd")
        path = value.decode().removesuffix("\n")
        if not path.startswith("/") or not path.isprintable():
            raise ValueError("Invalid guest working directory")
        return path

    async def files(self, action: str, name: str = "", data: bytes = b""):
        # Always address the live instance. Saved-state recovery is operator-only.
        command = ("devbox", "files", self.instance)
        if action == "list":
            return guest_files.listing(await capture(*command, limit=guest_files.MAX_LISTING))
        if not guest_files.valid(name):
            raise ValueError("Invalid filename")
        # Bind even option-looking filenames to a single literal argument.
        if action == "get":
            return await capture(*command, f"--get={name}", limit=guest_files.MAX_BYTES)
        if action == "put" and len(data) <= guest_files.MAX_BYTES:
            return await capture(*command, f"--put={name}", data=data, limit=0)
        raise ValueError("Invalid file operation or size")


async def _create_pi(config, retain_files, allow_root):
    # Initial image preparation can exceed the usual exec timeout. Keep the
    # command out of the terminal's Ctrl+C group so we can collect its ID.
    raw = await capture(
        "devbox",
        "new",
        "pi",
        "--acp",
        "--json",
        "--no-project",
        "--network",
        "none",
        "--private-config",
        str(config),
        *(["--retain-files"] if retain_files else []),
        *(["--allow-root"] if allow_root else []),
        timeout=None,
        start_new_session=True,
    )
    created = json.loads(raw)
    instance = created.get("id") if isinstance(created, dict) else None
    if not isinstance(instance, str) or not re.fullmatch(r"devbox-[a-z0-9]+", instance):
        raise RuntimeError("No full instance ID from devbox new; check devbox ls before removing anything")
    return created


async def _remove(instance):
    try:
        await capture("devbox", "rm", instance, start_new_session=True, timeout=90)
    except Exception:
        log.exception("Could not remove managed %s; check devbox ls and run devbox rm %s", instance, instance)
        raise
    print(f"Removed {instance}. Saved instance state retained.", file=sys.stderr)


@asynccontextmanager
async def scratch_pi(config, *, retain_files=False, allow_root=False):
    """Own only the full ID returned by this launch, including on late cancellation."""
    creating = asyncio.create_task(_create_pi(config, retain_files, allow_root))
    created = None
    try:
        try:
            created = await asyncio.shield(creating)
        except asyncio.CancelledError:
            log.warning("Waiting for Devbox creation to finish so the new guest can be removed")
            created = await creating
            raise
        if created.get("network") != "none":
            raise RuntimeError("Devbox did not confirm loopback-only networking")
        if created.get("harness") != "pi" or "repo" in created or created.get("workdir") != "/workspace":
            raise RuntimeError("Devbox did not confirm a Pi scratch workspace")
        yield Devbox(created["id"])
    finally:
        if created is not None:
            removing = asyncio.create_task(_remove(created["id"]))
            try:
                await asyncio.shield(removing)
            except asyncio.CancelledError:
                await removing
                raise
