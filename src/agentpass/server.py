"""The browser controls a session, never an arbitrary ACP method or host command."""

import re
from pathlib import Path

from aiohttp import web

from .guest_files import MAX_BYTES, valid
from .registry import AtCapacity, Registry

STATIC = Path(__file__).with_name("static")


def authorized(lookup, handler):
    async def handle(request):
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or not auth.isascii():
            raise web.HTTPUnauthorized()
        subject = lookup(auth.removeprefix("Bearer "))
        if subject is None:
            raise web.HTTPUnauthorized()
        return await handler(request, subject)

    return handle


def application(registry: Registry, origins):
    allowed = {origins} if isinstance(origins, str) else frozenset(origins)

    @web.middleware
    async def cors(request, handler):
        if not request.path.startswith("/api/"):
            return await handler(request)
        origin = request.headers.get("Origin")
        if origin is not None and "*" not in allowed and origin not in allowed:
            raise web.HTTPForbidden()
        if request.method == "OPTIONS":
            return web.Response(status=204)
        return await handler(request)

    async def headers(request, response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.path.startswith("/api/"):
            origin = request.headers.get("Origin")
            if "*" in allowed:
                response.headers["Access-Control-Allow-Origin"] = "*"
            elif origin in allowed:
                response.headers["Access-Control-Allow-Origin"] = origin
            response.headers.update(
                {
                    "Cache-Control": "no-store",
                    "Vary": "Origin",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type",
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                    "X-Accel-Buffering": "no",
                }
            )

    async def inspect(request, invitation):
        return web.json_response(
            {
                "instance": invitation.target.title,
                "details": invitation.target.details,
                "claimed": invitation.claimed,
            }
        )

    async def start(request, invitation):
        candidate = await request.read()
        if not re.fullmatch(rb"[0-9a-f]{64}", candidate):
            raise web.HTTPBadRequest()
        try:
            if not registry.claim(invitation, candidate.decode()):
                raise web.HTTPConflict()
        except AtCapacity:
            raise web.HTTPServiceUnavailable(headers={"Retry-After": "5"}) from None
        return web.Response(status=204)

    async def events(request, session):
        cursor = request.query.get("after", "0")
        if not re.fullmatch(r"[0-9]{1,16}", cursor) or int(cursor) > session.history.seq:
            raise web.HTTPBadRequest()
        response = web.StreamResponse(headers={"Content-Type": "application/x-ndjson"})
        await response.prepare(request)
        try:
            async for batch in session.history.stream(int(cursor)):
                await response.write(batch)
                if session.state == "closed":
                    break
        except ConnectionError:
            pass  # Losing a reader must not cancel a turn.
        return response

    async def prompt(request, session):
        try:
            text = (await request.read()).decode().strip()
        except UnicodeDecodeError as exc:
            raise web.HTTPBadRequest() from exc
        if not text or len(text) > 65536:
            raise web.HTTPBadRequest()
        if not session.prompt(text):
            raise web.HTTPConflict()
        return web.Response(status=202)

    async def cancel(request, session):
        await session.cancel()
        return web.Response(status=204)

    async def files(request, session):
        action = {"/api/files": "list", "/api/inbox": "put", "/api/outbox": "get"}[request.path]
        name = request.query.get("name", "")
        if action != "list" and not valid(name):
            raise web.HTTPBadRequest()
        async with session.transfer_lock:
            if session.state not in ("ready", "busy") or session.box is None:
                raise web.HTTPConflict()
            data = await request.read() if action == "put" else b""
            if session.box is None:
                raise web.HTTPConflict()
            try:
                result = await session.box.files(action, name, data)
            except (OSError, ValueError, AttributeError) as exc:
                raise web.HTTPBadGateway(text="File operation failed") from exc
        if action == "list":
            return web.json_response(result)
        if action == "put":
            return web.Response(status=201)
        return web.Response(
            body=result,
            content_type="application/octet-stream",
            headers={"Content-Disposition": "attachment"},
        )

    async def index(request):
        return web.FileResponse(STATIC / "index.html")

    async def shutdown(app):
        await registry.close()

    app = web.Application(middlewares=[cors], client_max_size=MAX_BYTES)
    app.on_response_prepare.append(headers)
    app.on_shutdown.append(shutdown)
    app.add_routes(
        [
            web.get("/api/invite", authorized(registry.invitation, inspect)),
            web.post("/api/start", authorized(registry.invitation, start)),
            web.get("/api/events", authorized(registry.session, events)),
            web.post("/api/prompt", authorized(registry.session, prompt)),
            web.post("/api/cancel", authorized(registry.session, cancel)),
            web.get("/api/files", authorized(registry.session, files)),
            web.post("/api/inbox", authorized(registry.session, files)),
            web.get("/api/outbox", authorized(registry.session, files)),
        ]
    )
    if (STATIC / "index.html").is_file():
        app.router.add_get("/", index)
        app.router.add_static("/", STATIC)
    return app
