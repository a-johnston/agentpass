"""Optional cross-origin smoke test: uv run --with playwright python -m dev.smoke"""

import argparse
import asyncio
import json
import os
import secrets
from contextlib import nullcontext

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from agentpass.devbox import capture
from agentpass.links import invitation
from agentpass.server import STATIC, application
from agentpass.session import Session
from dev.demo import Demo
from dev.pi_fixture import scratch_pi


async def check_adapter(box, *, active):
    probe = """
import http.client, json, socket, sys
if sys.argv[1] == 'closed':
    with socket.socket() as sock:
        assert sock.connect_ex(('127.0.0.1', 8099)) != 0
else:
    def request(method, path, body=None):
        conn = http.client.HTTPConnection('127.0.0.1', 8099, timeout=3)
        conn.request(method, path, body)
        return conn.getresponse()
    models = json.load(request('GET', '/v1/models'))
    assert [m['id'] for m in models['data']] == ['mock-1']
    assert request('GET', '/v1/status').status == 404
    invalid = {'model':'other', 'stream':True, 'messages':[{'role':'user','content':'no'}]}
    assert request('POST', '/v1/chat/completions', json.dumps(invalid)).status == 400
"""
    await capture(
        "devbox", "exec", box.instance, "python3", "-I", "-c", probe, "open" if active else "closed"
    )


async def main(box):
    site = web.Application()
    site.router.add_static("/app/", STATIC)
    token = secrets.token_urlsafe(16)
    session = Session(box)
    real_pi = not isinstance(box, Demo)
    if real_pi:
        interfaces = await capture(
            "devbox",
            "exec",
            box.instance,
            "python3",
            "-I",
            "-c",
            "import socket; print(*(name for _, name in socket.if_nameindex()))",
        )
        assert interfaces.split() == [b"lo"], interfaces
        print("Verified guest loopback is the only interface.", flush=True)
    async with TestServer(site) as pages, async_playwright() as engine:
        origin = str(pages.make_url("/").origin())
        api = application(session, token, origin)
        confirm = asyncio.Event()

        @web.middleware
        async def delay_upload(request, handler):
            response = await handler(request)
            if request.method == "POST" and request.path == "/api/inbox":
                await asyncio.wait_for(confirm.wait(), 10)
            return response

        api.middlewares.append(delay_upload)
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
            await expect(page.locator("#details")).to_contain_text("Dummy")
            if real_pi:
                await expect(page.locator("#details")).to_contain_text("Ubuntu")
                await expect(page.locator("#details dt:has-text('Internet access') + dd")).to_have_text(
                    "Disabled"
                )
                await check_adapter(box, active=False)
            await page.click("#start")
            await expect(page.locator("#send")).to_be_enabled(timeout=60000 if real_pi else 5000)
            if real_pi:
                await check_adapter(box, active=True)
                assert box.model.requests == 0
                print("Verified local catalog and rejected an unauthorized model before upstream inference.")
            session_url = page.url
            assert "#s." in session_url and token not in session_url
            assert await page.evaluate("sessionStorage.length + localStorage.length") == 0
            assert not await page.context.cookies()
            prompt = page.locator("#prompt")
            print("Testing composer sizing", flush=True)
            rows = "el => Math.round(el.clientHeight / parseFloat(getComputedStyle(el).lineHeight))"
            assert await prompt.evaluate(rows) == 1
            await prompt.fill("one\ntwo\nthree")
            assert await prompt.evaluate(rows) == 3
            await prompt.fill("wrapped text " * 60)
            assert await prompt.evaluate(rows) == 5
            assert await prompt.evaluate("el => el.scrollHeight > el.clientHeight")
            await prompt.fill("hello")
            assert await prompt.evaluate(rows) == 1
            await prompt.press("Shift+Enter")
            assert await prompt.evaluate(rows) == 2
            print("Testing Markdown", flush=True)
            await prompt.fill("hello\n<img src=x onerror=alert(1)>")
            await page.click("#send")
            await expect(page.locator(".reply")).to_contain_text("hello", timeout=15000)
            assert await page.locator("img").count() == 0
            await expect(prompt).to_have_value("")
            assert await prompt.evaluate(rows) == 1
            print("Transferring a file", flush=True)
            await page.click("#files")
            await expect(page.locator("#files")).to_have_attribute("aria-expanded", "true")
            assert await page.locator("#close").count() == 0
            await page.set_input_files(
                "#picker", {"name": "note.txt", "mimeType": "text/plain", "buffer": b"abc"}
            )
            await expect(page.locator("#uploads")).to_contain_text("Saving…")
            assert await page.locator(".sent").count() == 0
            confirm.set()
            await expect(page.locator("#inbox .sent")).to_be_visible(timeout=15000)
            await expect(page.locator("#inbox")).to_contain_text("note.txt")
            if real_pi:
                print("Asking Pi to read the Inbox and write a report", flush=True)
                await page.click("#files")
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
            await expect(page.locator("#inbox .sent")).to_have_count(0, timeout=6000)
            await page.click("#files")
            await expect(page.locator("#files")).to_have_attribute("aria-expanded", "false")
            print("Testing reload and cancellation", flush=True)
            await page.fill("#prompt", "slow")
            await page.click("#send")
            await expect(page.locator("#stop")).to_be_visible()
            if real_pi:
                await expect(page.locator(".reply").last).to_contain_text("Line 1", timeout=10000)
                assert box.model.requests >= 5 and not box.model.cancelled.is_set()
            await page.reload(wait_until="domcontentloaded")
            await page.click("#stop", timeout=4000)
            await expect(page.locator(".notice")).to_contain_text("Stopped")
            await expect(page.locator(".user")).to_have_count(3 if real_pi else 2)
            if real_pi:
                await asyncio.wait_for(box.model.cancelled.wait(), 3)
                print("Verified Stop disconnected the host-side inference request.")
            await page.close()
            # A fresh browser context has no tab state or cookies. Only the session link works.
            fresh = await browser.new_page()
            await fresh.goto(url)
            await expect(fresh.locator("#intro")).to_contain_text("already been used")
            await fresh.goto(session_url)
            await expect(fresh.locator(".notice")).to_contain_text("Stopped")
            if real_pi:
                before = box.model.requests
                await fresh.fill("#prompt", "Back after stop")
                await fresh.click("#send")
                await expect(fresh.locator(".reply").last).to_contain_text("Back after stop", timeout=10000)
                assert box.model.requests == before + 1
            assert not errors, errors
            await browser.close()
            print("Cross-origin start, Markdown, files, reload and cancellation passed.")
            return content


async def verify_retention(instance, report):
    command = ("devbox", "files", instance, "--saved")
    listing = json.loads(await capture(*command))
    assert listing["inbox"] == [{"name": "note.txt", "size": 3}]
    assert listing["outbox"] == [{"name": "report.txt", "size": len(report)}]
    assert await capture(*command, "--get=report.txt") == report
    print("Retained Inbox, Outbox and exact report bytes verified after removal.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--pi", action="store_true", help="Create and remove a real scratch Devbox with mock inference"
    )
    args = parser.parse_args()
    with scratch_pi(retain_files=True) if args.pi else nullcontext(Demo()) as box:
        report = asyncio.run(main(box))
        # Shutting Agentpass down must leave externally managed instances running.
        assert asyncio.run(box.workdir()) == "/workspace"
        if args.pi:
            asyncio.run(check_adapter(box, active=False))
            print("Verified gateway closed before removing the guest.")
    if args.pi:
        asyncio.run(verify_retention(box.instance, report))
