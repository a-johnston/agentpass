"""Operator-only bridge settings and the separate, credential-free Pi configuration."""

import json
import os
import stat
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from .completions import DEFAULT_MAX_TOKENS
from .gateway import Grant
from .links import web_url

ALIAS = "session-model"


def _key(path):
    # Inspect the descriptor we read, not a separate stat of the path. Never
    # inherit the credential in the environment of devbox or an ACP process.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Bridge key must be a private regular file owned by you (chmod 600)")
        data = source.read(4099).removesuffix(b"\n").removesuffix(b"\r")
    if not 1 <= len(data) <= 4096 or any(byte < 33 or byte > 126 for byte in data):
        raise ValueError("Expected a single nonempty ASCII bearer token in the bridge key file")
    return data.decode("ascii")


@dataclass(frozen=True)
class Bridge:
    grant: Grant = field(repr=False)
    label: str
    context_window: int

    @classmethod
    def load(cls, entry, directory):
        required = {"origin", "preset", "key_file"}
        if not isinstance(entry, dict) or not required <= entry.keys() <= required | {
            "label",
            "context_window",
            "max_tokens",
        }:
            raise ValueError(
                "Expected bridge origin, preset, key_file and optional label, context_window and max_tokens"
            )
        for name in required | {"label"}:
            value = entry.get(name, "Local model")
            if (
                not isinstance(value, str)
                or not value.isprintable()
                or not value.strip()
                or value != value.strip()
            ):
                raise ValueError(f"Invalid bridge {name}")
        origin = web_url(entry["origin"], origin_only=True)
        window = entry.get("context_window", 32768)
        if type(window) is not int or not 8192 <= window <= 1048576:
            raise ValueError("Expected bridge context_window between 8192 and 1048576 tokens")
        limit = entry.get("max_tokens", DEFAULT_MAX_TOKENS)
        if type(limit) is not int or not 1 <= limit <= 32768 or limit >= window:
            raise ValueError("Expected bridge max_tokens between 1 and 32768 and below context_window")
        key = _key(directory / Path(entry["key_file"]).expanduser())
        grant = Grant(origin, ALIAS, entry["preset"], key, max_tokens=limit)
        return cls(grant, entry.get("label", "Local model"), window)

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
