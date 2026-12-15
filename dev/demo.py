"""Local browser fixture: no container, shell, host files, tunnel or model required."""

import sys
from pathlib import Path

from agentpass.cli import serve
from agentpass.devbox import Devbox


class Demo(Devbox):
    @property
    def command(self):
        return sys.executable, str(Path(__file__).with_name("fake_agent.py"))

    async def workdir(self):
        return "/workspace"

    async def files(self, action, name="", data=b""):
        if action == "put":
            if name in self.inbox:
                raise FileExistsError(name)
            self.inbox[name] = data
        elif action == "get":
            if name not in self.inbox:
                raise FileNotFoundError(name)
            return self.inbox[name]
        else:
            items = [{"name": k, "size": len(v)} for k, v in self.inbox.items()]
            return {"inbox": items, "outbox": items}

    def __init__(self):
        super().__init__(
            "demo",
            {
                "Environment": "In-memory demo",
                "Harness": "Scripted ACP",
                "Model": "Dummy",
                "Root access": "None",
                "Internet access": "None",
            },
        )
        self.inbox = {}


if __name__ == "__main__":
    serve(Demo(), 8092, "http://127.0.0.1:8092/", "http://127.0.0.1:8092")
