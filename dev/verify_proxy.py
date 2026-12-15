"""Live proxy isolation check. Contacts only github.com for a public Git HEAD."""

import argparse
import asyncio
import re
from dataclasses import replace

from agentpass.devbox import capture
from agentpass.presets import load
from dev.pi_fixture import PRESETS

CHECK = """
import errno, os, socket, sys
assert os.geteuid() == int(sys.argv[1])
assert [name for _, name in socket.if_nameindex()] == ['lo']
assert 'https_proxy=http://127.0.0.1:8100' in open('/home/agent/.pi/agent/AGENTS.md').read()
for family, address in [(socket.AF_INET, '192.0.2.1'), (socket.AF_INET6, '2001:db8::1')]:
    with socket.socket(family) as sock:
        sock.settimeout(2)
        assert sock.connect_ex((address, 443)) in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL)
for destination in ('localhost:443', '127.0.0.1:443', '169.254.169.254:443', '10.0.0.1:443',
                    '[::1]:443', 'github.com:80', 'github.com:22', 'example.org:443', 'github.com.invalid:443'):
    with socket.create_connection(('127.0.0.1', 8100), timeout=3) as s:
        s.sendall(f'CONNECT {destination} HTTP/1.1\\r\\nHost: github.com:443\\r\\n\\r\\n'.encode())
        assert s.makefile('rb').readline().split()[1] == b'403', destination
"""


async def verify(allow_root):
    preset = replace(load("github", PRESETS), allow_root=allow_root)
    async with preset.open() as box:
        for root in [False, True] if allow_root else [False]:
            command = ["devbox", "exec", box.instance]
            if root:
                command.extend(["sudo", "-n"])
            await capture(*command, "python3", "-I", "-c", CHECK, "0" if root else "10001")
            who = "guest root" if root else "agent"
            print(
                f"{who}: loopback only; direct routes, private addresses, unlisted names and other ports denied"
            )
            listing = await capture(
                *command,
                "env",
                "https_proxy=http://127.0.0.1:8100",
                "GIT_TERMINAL_PROMPT=0",
                "git",
                "ls-remote",
                "https://github.com/octocat/Hello-World.git",
                "HEAD",
            )
            assert re.fullmatch(rb"[a-f0-9]{40}\s+HEAD\s*", listing), listing
            print(f"{who}: verified public GitHub HEAD through the proxy")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--allow-root", action="store_true", help="Also verify with guest sudo on a dedicated runner"
    )
    asyncio.run(verify(parser.parse_args().allow_root))
