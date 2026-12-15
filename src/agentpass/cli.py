import argparse
import asyncio
import secrets
import sys
from urllib.parse import urlsplit

from aiohttp import web

from .devbox import Devbox, describe
from .links import invitation, web_url
from .presets import load
from .server import STATIC, application
from .session import Session


def serve(target, port, frontend, backend):
    token = secrets.token_urlsafe(16)  # 128 random bits, 22 URL-safe characters
    url = urlsplit(frontend)
    app = application(Session(target), token, f"{url.scheme}://{url.netloc}")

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
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--instance", help="Existing guest-safe Devbox instance (not removed on exit)")
    target.add_argument("--preset", metavar="NAME", help="Create a fresh offline Pi guest on redemption")
    parser.add_argument(
        "--config", metavar="FILE", help="Preset file (default: ~/.config/agentpass/presets.toml)"
    )
    parser.add_argument("--port", type=int, default=8092, help="Local port (default 8092)")
    parser.add_argument("--frontend", help="Separate static page URL, e.g. https://example.org/agentpass/")
    parser.add_argument(
        "--detail",
        action="append",
        default=[],
        metavar="LABEL=VALUE",
        help="Public invitation detail, e.g. 'Model=Local model' (repeatable; display only)",
    )
    args = parser.parse_args(argv)
    extra = {}
    for value in args.detail:
        label, _, content = value.partition("=")
        if not label.strip() or not content.strip():
            parser.error("--detail expects LABEL=VALUE")
        extra[label.strip()] = content.strip()
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    if args.instance is not None:
        if not args.instance or args.instance.startswith("-"):
            parser.error("Invalid instance")
        if args.config is not None:
            parser.error("--config requires --preset")
    else:
        try:
            selected = load(args.preset, args.config, extra=extra)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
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
    if args.instance is not None:
        details = asyncio.run(describe(args.instance))
        selected = Devbox(args.instance, details | extra)
    serve(selected, args.port, frontend, backend)
