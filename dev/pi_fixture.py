"""Run offline Pi in Devbox with scripted inference on the host."""

import argparse
import json
import subprocess
import sys
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from agentpass.cli import serve
from agentpass.devbox import Devbox
from agentpass.gateway import gateway
from dev.mock_server import ScriptedModel

HERE = Path(__file__).parent


@dataclass(frozen=True)
class PiFixture(Devbox):
    model: ScriptedModel = field(default_factory=ScriptedModel)

    @asynccontextmanager
    async def inference(self):
        python = ("devbox", "exec", self.instance, "python3")
        async with self.model.serve() as grant, gateway(python, grant):
            yield


@contextmanager
def scratch_pi(*, retain_files=False):
    """Own exactly one scratch instance. No host profile, published template or shared auth."""
    info = subprocess.check_output(
        [
            "devbox",
            "new",
            "pi",
            "--acp",
            "--json",
            "--no-project",
            "--network",
            "none",
            *(["--retain-files"] if retain_files else []),
            "--private-config",
            str(HERE / "pi-config"),
        ]
    )
    created = json.loads(info)
    instance = created["id"]
    try:
        if created.get("network") != "none":
            raise RuntimeError("Devbox did not confirm loopback-only networking")
        yield PiFixture(
            instance,
            {
                "System": "Ubuntu 24.04",
                "Harness": "Pi",
                "Model": "Dummy (mock-1)",
                "Root access": "Disabled",
                "Internet access": "Disabled",
            },
        )
    finally:
        subprocess.run(["devbox", "rm", instance], check=True, stdout=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retain-files", action="store_true", help="Keep Inbox and Outbox after removal")
    with scratch_pi(retain_files=parser.parse_args().retain_files) as box:
        serve(box, 8092, "http://127.0.0.1:8092/", "http://127.0.0.1:8092")
