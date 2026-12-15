"""Host-enforced, session-scoped TCP 443 destinations for otherwise offline guests."""

import asyncio
import errno
import re
import socket
from contextlib import suppress
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, ip_address
from urllib.parse import urlsplit

from . import web_adapter
from .pipe import adapter_pipe

PORT = 8100
MAX_TRANSFER = 128 * 1024 * 1024  # per direction per tunnel
SPECIAL = tuple(map(IPv4Network, ("192.0.0.0/24", "192.88.99.0/24", "168.63.129.16/32")))
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


def hostname(name):
    return (
        isinstance(name, str)
        and len(name) <= 253
        and re.fullmatch(rf"(?:{LABEL}\.)+[a-z]{{2,63}}", name)
        and not name.endswith((".local", ".localhost", ".internal", ".lan", ".home.arpa"))
    )


def local(ip):
    # Reject even globally numbered addresses assigned to this machine. An
    # unexpected bind error is not evidence that the address is remote.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((str(ip), 0))
        except OSError as exc:
            return exc.errno != errno.EADDRNOTAVAIL
        return True


async def addresses(name):
    # Absolute names only; don't try resolver search domains. Never resolve a
    # guest-supplied string. IPv6 isn't a transport for this profile.
    try:
        literal = ip_address(name)
    except ValueError:
        pass
    else:
        return (literal,) if isinstance(literal, IPv4Address) else ()
    rows = await asyncio.get_running_loop().getaddrinfo(
        name.rstrip(".") + ".", 443, family=socket.AF_INET, type=socket.SOCK_STREAM
    )
    return tuple(dict.fromkeys(IPv4Address(row[4][0]) for row in rows))


@dataclass(frozen=True)
class Policy:
    hosts: tuple[str, ...]
    deny: tuple[IPv4Network, ...]

    @classmethod
    def load(cls, cfg):
        if not isinstance(cfg, dict) or cfg.keys() - {"hosts", "deny_ipv4"}:
            raise ValueError("Expected proxy hosts and optional deny_ipv4")
        hosts = cfg.get("hosts")
        if not isinstance(hosts, list) or not 1 <= len(hosts) <= 32 or not all(map(hostname, hosts)):
            raise ValueError("Expected 1–32 exact lowercase DNS names in proxy.hosts")
        deny = cfg.get("deny_ipv4", [])
        if not isinstance(deny, list) or not all(isinstance(v, str) for v in deny):
            raise ValueError("Expected a list of IPv4 networks in proxy.deny_ipv4")
        return cls(tuple(dict.fromkeys(hosts)), tuple(map(IPv4Network, deny)))

    async def pin(self, bridge_origin=None):
        # Resolve once at redemption. The only later dialing operation takes
        # numeric addresses from this table and a constant port, never DNS.
        bridge = urlsplit(bridge_origin).hostname if bridge_origin else None
        forbidden = set()
        async with asyncio.timeout(20):
            if bridge and bridge not in ("127.0.0.1", "localhost"):
                forbidden.update(await addresses(bridge))
            pinned = {}
            for name in self.hosts:
                ips = await addresses(name)
                if (
                    not ips
                    or name == bridge
                    or any(
                        not ip.is_global
                        or ip.is_multicast
                        or ip.is_reserved
                        or ip in forbidden
                        or any(ip in net for net in SPECIAL + self.deny)
                        or local(ip)
                        for ip in ips
                    )
                ):
                    raise ValueError(f"Refusing non-public or excluded proxy destination for {name}")
                pinned[f"{name}:443".encode()] = ips[0]
            return pinned

    def instructions(self):
        return (
            "The guest has no external network interface. An explicit HTTPS proxy is available for "
            + ", ".join(self.hosts)
            + " only (TCP 443). Use it per command, for example "
            f"`https_proxy=http://127.0.0.1:{PORT} git ls-remote https://...`. "
            "Do not disable TLS verification or send secrets. Other domains, ports and direct DNS are unavailable.\n"
        )


async def packet(reader, limit):
    size = int.from_bytes(await reader.readexactly(4))
    if size > limit:
        raise ValueError("Oversized proxy frame")
    return await reader.readexactly(size)


async def download(remote, writer):
    total = 0
    with suppress(OSError):
        while chunk := await asyncio.wait_for(remote.read(65536), 45):
            total += len(chunk)
            if total > MAX_TRANSFER:
                break
            writer.write(len(chunk).to_bytes(4) + chunk)
            await writer.drain()
    writer.write(bytes(4))
    await writer.drain()


async def dial(ip):
    if ip is None or local(ip):
        return None
    try:
        async with asyncio.timeout(10):
            return await asyncio.open_connection(
                str(ip), 443, family=socket.AF_INET, flags=socket.AI_NUMERICHOST
            )
    except OSError:
        return None


async def relay(reader, writer, pinned):
    # One bounded, full-duplex tunnel at a time, on a pipe unrelated to inference.
    while True:
        authority = await packet(reader, 257)
        connection = await dial(pinned.get(authority.lower()))
        if not connection:
            writer.write(b"N")
            await writer.drain()
            continue
        remote, upstream = connection
        try:
            writer.write(b"Y")
            await writer.drain()
            total = 0
            async with asyncio.TaskGroup() as tasks:
                receiving = tasks.create_task(download(remote, writer))
                while data := await packet(reader, 65536):
                    total += len(data)
                    if total > MAX_TRANSFER:
                        raise ValueError("Excessive proxy upload")
                    if not receiving.done() and not upstream.is_closing():
                        try:
                            upstream.write(data)
                            await asyncio.wait_for(upstream.drain(), 30)
                        except OSError:
                            upstream.transport.abort()
                upstream.close()  # Unblock download if the guest disconnected first.
        finally:
            upstream.close()


def proxy(python, pinned, *, port=PORT):
    return adapter_pipe(python, web_adapter, port, relay, pinned)
