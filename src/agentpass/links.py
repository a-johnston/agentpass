"""The fragment is an encoded bearer invitation, not encryption."""

import base64
from urllib.parse import urlsplit


def web_url(value: str, *, origin_only: bool = False) -> str:
    url = urlsplit(value)
    if (
        not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
        or (origin_only and url.path not in ("", "/"))
        or any(c.isspace() or c in "\\?#" for c in value)
        or not value.isascii()
        or not value.isprintable()
        or not (
            url.scheme == "https" or (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1"})
        )
    ):
        raise ValueError(
            "Expected an HTTPS URL (HTTP only on loopback), without credentials, query or fragment"
        )
    host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
    default = 443 if url.scheme == "https" else 80
    port = f":{url.port}" if url.port not in (None, default) else ""
    return f"{url.scheme}://{host}{port}" + ("" if origin_only else url.path)


def invitation(frontend: str, backend: str, token: str) -> str:
    # The random token is already URL-safe. Only encode a separate API host.
    link = f"{frontend}#i.{token}"
    page = urlsplit(frontend)
    if backend == f"{page.scheme}://{page.netloc}":
        return link
    host = backend.removeprefix("https://").encode("ascii")
    return link + "." + base64.urlsafe_b64encode(host).decode().rstrip("=")
