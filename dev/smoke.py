"""Optional cross-origin smoke test: uv run --with playwright python -m dev.smoke"""

import argparse
import asyncio
import os
import secrets
from contextlib import nullcontext

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from agentpass.links import invitation
from agentpass.server import STATIC, application
from agentpass.session import Session
from dev.demo import Demo
from dev.pi_fixture import scratch_pi


async def main(box):
    site = web.Application()
    site.router.add_static("/app/", STATIC)
    token = secrets.token_urlsafe(32)
    session = Session(box)
    real_pi = not isinstance(box, Demo)
    async with TestServer(site) as pages, async_playwright() as engine:
        origin = str(pages.make_url("/").origin())
        api = application(session, token, origin)
        host = TestServer(api)
        await host.start_server(shutdown_timeout=1)
        async with host:
            print("Launching headless Chromium", flush=True)
            browser = await engine.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"), timeout=10000)
            page = await browser.new_page(viewport={"width": 390, "height": 800})
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda error: errors.append(error))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            url = invitation(f"{origin}/app/index.html", str(host.make_url("/").origin()), token)
            print("Opening invitation", flush=True)
            await page.goto(url, wait_until="domcontentloaded")
            await expect(page.locator("#start")).to_be_visible()
            assert session.agent is None
            await page.click("#start")
            await expect(page.locator("#send")).to_be_enabled(timeout=60000 if real_pi else 5000)
            assert "#" not in page.url
            print("Testing Markdown", flush=True)
            await page.fill("#prompt", "hello <img src=x onerror=alert(1)>")
            await page.click("#send")
            await expect(page.locator(".reply")).to_contain_text("hello", timeout=15000)
            assert await page.locator("img").count() == 0
            print("Transferring a file", flush=True)
            await page.click("#files")
            await page.set_input_files(
                "#picker", {"name": "note.txt", "mimeType": "text/plain", "buffer": b"abc"}
            )
            await expect(page.locator("#inbox")).to_contain_text("note.txt", timeout=15000)
            if real_pi:
                print("Asking Pi to read the Inbox and write a report", flush=True)
                await page.click("#close")
                await page.fill("#prompt", "multi")
                await page.click("#send")
                await expect(page.locator("summary", has_text="write · completed")).to_be_visible(
                    timeout=20000
                )
                await expect(page.locator("summary", has_text="read · completed")).to_be_visible()
                await expect(page.locator("#send")).to_be_enabled()
                await page.click("#files")
                await expect(page.locator("#outbox")).to_contain_text("report.txt", timeout=10000)
            async with page.expect_download() as event:
                await page.click("#outbox button")
            download = await event.value
            content = (await download.path()).read_bytes()
            if real_pi:
                assert content.startswith(b"Inbox read result:\n") and b"abc" in content
            else:
                assert content == b"abc"
            await page.click("#close")
            print("Testing reload and cancellation", flush=True)
            await page.fill("#prompt", "slow")
            await page.click("#send")
            await expect(page.locator("#stop")).to_be_visible()
            await page.reload(wait_until="domcontentloaded")
            await page.click("#stop", timeout=4000)
            await expect(page.locator(".notice")).to_contain_text("Stopped")
            await expect(page.locator(".user")).to_have_count(3 if real_pi else 2)
            assert not errors, errors
            await browser.close()
            print("Cross-origin start, Markdown, files, reload and cancellation passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--pi", action="store_true", help="Create and remove a real scratch Devbox with mock inference"
    )
    args = parser.parse_args()
    with scratch_pi() if args.pi else nullcontext(Demo()) as box:
        asyncio.run(main(box))
        # Shutting Agentpass down must leave externally managed instances running.
        assert asyncio.run(box.workdir()) == "/workspace"
