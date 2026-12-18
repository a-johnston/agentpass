"""Private Unix listener. Never mount the operator handlers on the recipient app."""

import errno
import fcntl
import inspect
import logging
import os
import socket
import stat
from contextlib import asynccontextmanager
from pathlib import Path

from aiohttp import web
from pydantic import ValidationError

from . import control
from .configuration import EditError
from .manager import Manager


def _application(manager: Manager) -> web.Application:
    app = web.Application(client_max_size=64 * 1024)

    def bind(operation: control.Operation, handler):
        async def post(request):
            if "Origin" in request.headers or request.content_type != "application/json":
                raise web.HTTPForbidden()
            try:
                params = operation.params.model_validate_json(await request.read())
            except ValidationError:
                return web.json_response({"error": "Invalid parameters"}, status=400)
            try:
                result = handler(**dict(params))
                if inspect.isawaitable(result):
                    result = await result
            except EditError as exc:
                return web.json_response({"error": str(exc)}, status=409)
            except LookupError:
                return web.json_response({"error": "Unknown preset or record ID"}, status=404)
            except (ValueError, OSError, RuntimeError):
                # Never echo raw TOML, key contents or arguments in errors.
                if operation in (control.VALIDATE, control.RELOAD, control.SAVE_PRESET, control.SAVE_BRIDGE):
                    message = "Check the preset and bridge configuration and key file permissions"
                else:
                    message = "Operation not allowed for this input or record state"
                return web.json_response({"error": message}, status=409)
            return web.Response(
                body=operation.reply.dump_json(result, warnings="error"),
                content_type="application/json",
                headers={"Cache-Control": "no-store"},
            )

        app.router.add_post(operation.path, post)

    bind(control.STATUS, manager.capacity)
    bind(control.PRESETS, manager.presets)
    bind(control.VALIDATE, manager.validate)
    bind(control.RELOAD, manager.reload)
    bind(control.CONFIGURATION, manager.configuration)
    bind(control.SAVE_BRIDGE, manager.save)
    bind(control.SAVE_PRESET, manager.save)
    bind(control.CHECK, manager.check_bridge)
    bind(control.ISSUE, manager.issue)
    bind(control.ISSUE_INSTANCE, manager.issue_instance)
    bind(control.INVITATIONS, manager.list_invitations)
    bind(control.SESSIONS, manager.list_sessions)
    bind(control.INSPECT, manager.inspect)
    bind(control.REVOKE, manager.revoke)
    bind(control.TERMINATE, manager.terminate)
    return app


def _check_stale(path: Path) -> None:
    # asyncio's Unix server can unlink an existing socket even if a process is listening.
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid():
        with socket.socket(socket.AF_UNIX) as probe:
            probe.setblocking(False)
            if probe.connect_ex(str(path)) == errno.ECONNREFUSED:
                logging.warning(
                    "Found a stale management socket. Check devbox ls for guests left by an interrupted service."
                )
                return
    raise control.ControlError("Management socket path already in use")


@asynccontextmanager
async def listen(manager: Manager):
    path = control.socket_path(create=True)
    # Hold the lock until cleanup finishes, including across a slow termination request.
    lock = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise control.ControlError("Agentpass is already running") from None
        _check_stale(path)
        runner = web.AppRunner(_application(manager), access_log=None, handler_cancellation=False)
        await runner.setup()
        try:
            await web.UnixSite(runner, str(path)).start()
            path.chmod(0o600)
            info = path.lstat()
            try:
                yield
            finally:
                # Python 3.12 does not remove the socket when the listener closes.
                if path.exists() and os.path.samestat(info, path.lstat()):
                    path.unlink()
        finally:
            await runner.cleanup()
    finally:
        os.close(lock)
