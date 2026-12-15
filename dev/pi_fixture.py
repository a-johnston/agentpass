"""Run the local web client with real Devbox/Pi, replacing only inference."""

import json
import select
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from agentpass.cli import serve
from agentpass.devbox import Devbox

HERE = Path(__file__).parent


@contextmanager
def scratch_pi():
    """Own exactly one scratch instance. No host profile, published template or shared auth."""
    info = subprocess.check_output(
        [
            "devbox",
            "new",
            "pi",
            "--acp",
            "--json",
            "--no-project",
            "--private-config",
            str(HERE / "pi-config"),
        ]
    )
    instance = json.loads(info)["id"]
    try:
        # Run the model inside the guest, with no host listener and no inbox clutter.
        with (
            (HERE / "mock_server.py").open("rb") as script,
            subprocess.Popen(
                ["devbox", "exec", instance, "python3", "-I", "-u", "-"], stdin=script, stdout=subprocess.PIPE
            ) as model,
        ):
            try:
                if not select.select([model.stdout], [], [], 20)[0] or model.stdout.readline() != b"Ready\n":
                    raise RuntimeError("The guest mock server did not start")
                yield Devbox(
                    instance,
                    {
                        "System": "Ubuntu 24.04",
                        "Harness": "Pi",
                        "Model": "Dummy (mock-1)",
                        "Root access": "Disabled",
                        "Internet access": "Allowed",
                    },
                )
            finally:
                if model.poll() is None:
                    model.terminate()
                    try:
                        model.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        model.kill()
    finally:
        subprocess.run(["devbox", "rm", instance], check=True, stdout=sys.stderr)


if __name__ == "__main__":
    with scratch_pi() as box:
        serve(box, 8092, "http://127.0.0.1:8092/", "http://127.0.0.1:8092")
