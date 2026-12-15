import argparse
import asyncio
import secrets
import sys

from aiohttp import web

from .devbox import Devbox, describe
from .links import invitation, web_url
from .presets import load
from .server import STATIC, application
from .session import Session


def serve(target, port, cors_origins=()):
    token = secrets.token_urlsafe(16)  # 128 random bits, 22 URL-safe characters
    local = web_url(f"http://127.0.0.1:{port}", origin_only=True)
    origins = {local, web_url(f"http://localhost:{port}", origin_only=True), *cors_origins}
    app = application(Session(target), token, origins)

    def listening(_):
        print(f"Listening on {local}. Keep the invitation private. Ctrl+C to stop.", file=sys.stderr)
        if (STATIC / "index.html").is_file():
            print("Local invitation:", file=sys.stderr)
            print(invitation(local + "/", local, token), flush=True)
        else:
            print("No bundled page. Use a hosted frontend or build with npm run build.", file=sys.stderr)
        print("Invitation key:", file=sys.stderr)
        print(token, flush=True)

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
        description="Share a dedicated Devbox agent. Print a local invitation and its single-use key.",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--instance", help="Existing guest-safe Devbox instance (not removed on exit)")
    target.add_argument("--preset", metavar="NAME", help="Create an isolated Pi guest on redemption")
    parser.add_argument(
        "--config", metavar="FILE", help="Preset file (default: ~/.config/agentpass/presets.toml)"
    )
    parser.add_argument("--port", type=int, default=8092, help="Local port (default 8092)")
    parser.add_argument(
        "--cors-origin",
        action="append",
        default=[],
        metavar="ORIGIN",
        help="Allow a frontend origin (repeatable; quote '*' for all origins). Local pages are always allowed.",
    )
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
    origins = set()
    for origin in args.cors_origin:
        if origin == "*":
            origins.add(origin)
        elif "*" in origin:
            parser.error("--cors-origin expects an exact origin or '*'")
        else:
            try:
                origins.add(web_url(origin, origin_only=True))
            except ValueError as exc:
                parser.error(f"--cors-origin: {exc}")
    if "*" in origins and len(origins) > 1:
        parser.error("Use --cors-origin '*' alone or list specific origins")
    if args.instance is not None:
        details = asyncio.run(describe(args.instance))
        selected = Devbox(args.instance, details | extra)
    serve(selected, args.port, origins)
