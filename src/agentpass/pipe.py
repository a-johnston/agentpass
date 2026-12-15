"""Lifetime of a dedicated loopback adapter on a Devbox exec stdio pipe."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

import acp


async def discard(reader):
    # asyncio can pause a subprocess pipe once its reader fills. Keep draining
    # without retaining bytes while the transport closes stdin and reaps exec.
    while await reader.read(65536):
        pass


@asynccontextmanager
async def adapter_pipe(python, module, port, relay, policy, *public_args):
    """Only public arguments enter the guest. A lost pipe ends its parent session."""
    source = Path(module.__file__).read_text(encoding="utf-8")
    command = (*python, "-I", "-c", source, str(port), *public_args)
    async with (
        asyncio.TaskGroup() as cleanup,
        acp.spawn_stdio_transport(*command, env=os.environ, stderr=asyncio.subprocess.DEVNULL) as (
            reader,
            writer,
            _,
        ),
    ):
        try:
            async with asyncio.timeout(20):
                bound = int.from_bytes(await reader.readexactly(2))
                if not bound or (port and port != bound):
                    raise RuntimeError("Guest adapter did not bind the expected port")
            async with asyncio.TaskGroup() as tasks:
                pipe = tasks.create_task(relay(reader, writer, policy))
                try:
                    yield bound
                finally:
                    pipe.cancel()
        finally:
            cleanup.create_task(discard(reader))
