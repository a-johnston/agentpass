import argparse
import secrets
import sys
from urllib.parse import urlsplit

from aiohttp import web

from .devbox import Devbox
from .links import invitation, web_url
from .server import STATIC, application
from .session import Session


def serve(box, port, frontend, backend):
    token = secrets.token_urlsafe(32)
    url = urlsplit(frontend)
    app = application(Session(box), token, f"{url.scheme}://{url.netloc}")

    def listening(_):
        print(f"Listening on 127.0.0.1:{port}. Keep this link private. Ctrl+C to stop.", file=sys.stderr)
        print(invitation(frontend, backend, token), flush=True)

    web.run_app(
        app,
        host="127.0.0.1",
        port=port,
        print=listening,
        access_log=None,
        handler_cancellation=True,
        shutdown_timeout=2,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Share a dedicated Devbox agent. Read the backend origin from stdin and print one link.",
    )
    parser.add_argument(
        "--instance", required=True, help="Existing guest-safe Devbox instance (not removed on exit)"
    )
    parser.add_argument("--port", type=int, default=8092, help="Local port (default 8092)")
    parser.add_argument("--frontend", help="Separate static page URL, e.g. https://example.org/agentpass/")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    if not args.instance or args.instance.startswith("-"):
        parser.error("Invalid instance")
    if not args.frontend and not (STATIC / "index.html").is_file():
        parser.error("Build the local page with npm ci && npm run build, or supply --frontend")
    local = f"http://127.0.0.1:{args.port}"
    if sys.stdin.isatty():
        print(
            f"Backend origin for port {args.port} [Enter for {local}]: ", end="", file=sys.stderr, flush=True
        )
    try:
        backend = web_url(sys.stdin.readline().strip() or local, origin_only=True)
        frontend = web_url(args.frontend or backend + "/")
    except ValueError as exc:
        parser.error(str(exc))
    serve(Devbox(args.instance), args.port, frontend, backend)
