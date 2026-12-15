"""Optional cross-origin smoke test: uv run --with playwright python -m dev.smoke"""

import asyncio
import os
import secrets

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from agentpass.links import invitation
from agentpass.server import STATIC, application
from agentpass.session import Session
from dev.demo import Demo


async def main():
    site = web.Application()
    site.router.add_static("/app/", STATIC)
    token = secrets.token_urlsafe(32)
    session = Session(Demo())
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
            await expect(page.locator("#send")).to_be_enabled()
            assert "#" not in page.url
            print("Testing Markdown", flush=True)
            await page.fill("#prompt", "hello <img src=x onerror=alert(1)>")
            await page.click("#send")
            await expect(page.locator(".reply")).to_contain_text("hello")
            assert await page.locator("img").count() == 0
            print("Transferring a file", flush=True)
            await page.click("#files")
            await page.set_input_files(
                "#picker", {"name": "note.txt", "mimeType": "text/plain", "buffer": b"abc"}
            )
            await expect(page.locator("#inbox")).to_contain_text("note.txt")
            async with page.expect_download() as event:
                await page.click("#outbox button")
            download = await event.value
            assert (await download.path()).read_bytes() == b"abc"
            await page.click("#close")
            print("Testing reload and cancellation", flush=True)
            await page.fill("#prompt", "slow")
            await page.click("#send")
            await expect(page.locator("#stop")).to_be_visible()
            await page.reload(wait_until="domcontentloaded")
            await page.click("#stop", timeout=4000)
            await expect(page.locator(".notice")).to_contain_text("Stopped")
            await expect(page.locator(".user")).to_have_count(2)
            assert not errors, errors
            await browser.close()
            print("Cross-origin start, Markdown, files, reload and cancellation passed.")


if __name__ == "__main__":
    asyncio.run(main())
