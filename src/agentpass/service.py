"""One foreground service for the recipient listener and private management socket."""

import argparse
import asyncio
import signal
import sys

from aiohttp import web

from .cli import listener_arguments, listener_origins, recipient_app
from .control import ControlError
from .manager import Manager
from .operator import listen
from .registry import Registry


async def run(manager: Manager, recipient: web.Application, port: int):
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        async with listen(manager):
            runner = web.AppRunner(recipient, access_log=None, handler_cancellation=True, shutdown_timeout=2)
            await runner.setup()
            try:
                await web.TCPSite(runner, "127.0.0.1", port).start()
                print(f"Agentpass listening on 127.0.0.1:{port}", file=sys.stderr, flush=True)
                await stop.wait()
            finally:
                # Stop admission and wait for guest removal before releasing the service lock.
                await runner.cleanup()
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run Agentpass with local control via agentpassctl.")
    listener_arguments(parser)
    parser.add_argument("--max-sessions", type=int, default=4, help="Concurrent sessions (default: 4)")
    parser.add_argument(
        "--max-provisioning", type=int, default=1, help="Concurrent guest builds (default: 1)"
    )
    args = parser.parse_args(argv)
    origins = listener_origins(parser, args)
    try:
        registry = Registry(max_sessions=args.max_sessions, max_provisioning=args.max_provisioning)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        manager = Manager(registry, args.config)
    except (OSError, ValueError, RuntimeError):
        parser.error("Check the preset and bridge configuration and key file permissions")
    try:
        asyncio.run(run(manager, recipient_app(registry, args.port, origins), args.port))
    except (OSError, ControlError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
