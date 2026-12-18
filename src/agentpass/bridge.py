"""Operator-only bridge settings and the separate, credential-free Pi configuration."""

import asyncio
import json
import os
import stat
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import aiohttp

from .completions import DEFAULT_MAX_TOKENS
from .gateway import Grant
from .links import web_url

ALIAS = "session-model"
DEFAULT_CONTEXT_WINDOW = 32768
MODEL_FIELDS = {"label", "context_window", "max_tokens"}


def _key(path):
    # Inspect the descriptor we read, not a separate stat of the path. Never
    # inherit the credential in the environment of devbox or an ACP process.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Bridge key must be a private regular file owned by you (chmod 600)")
        data = source.read(4099).removesuffix(b"\n").removesuffix(b"\r")
    return validate_key(data)


def validate_key(data: bytes) -> str:
    if not 1 <= len(data) <= 4096 or any(byte < 33 or byte > 126 for byte in data):
        raise ValueError("Expected a single nonempty ASCII bearer token in the bridge key file")
    return data.decode("ascii")


def _text(value, name):
    if not isinstance(value, str) or not value.isprintable() or not value or value != value.strip():
        raise ValueError(f"Invalid bridge {name}")
    return value


@dataclass(frozen=True)
class Endpoint:
    origin: str
    key_file: str = field(repr=False)
    key: str = field(repr=False)

    @classmethod
    def load(cls, entry, directory):
        if not isinstance(entry, dict) or entry.keys() != {"origin", "key_file"}:
            raise ValueError("Expected bridge origin and key_file")
        origin = web_url(_text(entry["origin"], "origin"), origin_only=True)
        path = directory / Path(_text(entry["key_file"], "key_file")).expanduser()
        return cls(origin, str(path), _key(path))


@dataclass(frozen=True)
class BridgeCheck:
    origin: str
    model: str
    status: Literal["listed", "missing", "denied", "unreachable", "unavailable", "invalid"]


@dataclass(frozen=True)
class Bridge:
    grant: Grant = field(repr=False)
    label: str
    context_window: int
    key_file: str = field(repr=False)
    name: str | None = None

    @classmethod
    def load(cls, entry, endpoint: Endpoint, *, name=None):
        if entry.keys() - MODEL_FIELDS - {"preset"}:
            raise ValueError("Unknown bridge settings")
        preset = _text(entry.get("preset"), "preset")
        label = _text(entry.get("label", "Local model"), "label")
        window = entry.get("context_window", DEFAULT_CONTEXT_WINDOW)
        if type(window) is not int or not 8192 <= window <= 1048576:
            raise ValueError("Expected bridge context_window between 8192 and 1048576 tokens")
        limit = entry.get("max_tokens", DEFAULT_MAX_TOKENS)
        if type(limit) is not int or not 1 <= limit <= 32768 or limit >= window:
            raise ValueError("Expected bridge max_tokens between 1 and 32768 and below context_window")
        grant = Grant(endpoint.origin, ALIAS, preset, endpoint.key, max_tokens=limit)
        return cls(grant, label, window, endpoint.key_file, name)

    async def check(self) -> BridgeCheck:
        """Explicit operator diagnostic only. Never start a model or relay upstream text."""
        origin, model = self.grant.origin, self.grant.preset
        headers = {"Authorization": f"Bearer {self.grant.key}", "Accept-Encoding": "identity"}
        try:
            async with (
                asyncio.timeout(8),
                aiohttp.ClientSession(auto_decompress=False) as http,
                http.get(origin + "/v1/models", headers=headers, allow_redirects=False) as response,
            ):
                if response.status in (401, 403):
                    return BridgeCheck(origin, model, "denied")
                if response.status != 200:
                    return BridgeCheck(origin, model, "unavailable")
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body) > 1024 * 1024:
                        return BridgeCheck(origin, model, "invalid")
            entries = json.loads(body)["data"]
            if not isinstance(entries, list) or not all(
                isinstance(row, dict) and isinstance(row.get("id"), str) for row in entries
            ):
                return BridgeCheck(origin, model, "invalid")
            return BridgeCheck(
                origin, model, "listed" if any(row["id"] == model for row in entries) else "missing"
            )
        except (aiohttp.ClientError, OSError):
            return BridgeCheck(origin, model, "unreachable")
        except (ValueError, TypeError, KeyError, RecursionError):
            return BridgeCheck(origin, model, "invalid")

    def serve(self):
        # No discovery, catalog access or upstream connection until a completion.
        return nullcontext(self.grant)

    @contextmanager
    def seed(self):
        # Construct from public values only. Never serialize the bridge object.
        model = {
            "id": ALIAS,
            "name": self.label,
            "contextWindow": self.context_window,
            "maxTokens": self.grant.max_tokens,
        }
        provider = {
            "baseUrl": "http://127.0.0.1:8099/v1",
            "api": "openai-completions",
            "apiKey": "dummy",
            "models": [model],
        }
        settings = {"defaultProvider": "agentpass", "defaultModel": ALIAS}
        with TemporaryDirectory(prefix="agentpass-pi-") as directory:
            root = Path(directory)
            (root / "models.json").write_text(json.dumps({"providers": {"agentpass": provider}}))
            (root / "settings.json").write_text(json.dumps(settings))
            yield root
