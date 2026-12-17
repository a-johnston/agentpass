"""Optional cross-origin smoke test: uv run --with playwright python -m dev.smoke"""

import argparse
import asyncio
import json
import os
import re

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from agentpass.devbox import capture
from agentpass.links import invitation
from agentpass.presets import load
from agentpass.registry import Registry
from agentpass.server import STATIC, application
from dev.bridge_fixture import bridge_preset
from dev.demo import Demo
from dev.pi_fixture import PRESETS


async def instances():
    rows = json.loads(await capture("devbox", "ls", "--json", limit=1024 * 1024))
    return {row["id"] for row in rows}


async def check_adapter(instance, alias):
    probe = """
import http.client, json, socket, sys
assert [name for _, name in socket.if_nameindex()] == ['lo']
def request(method, path, body=None):
    conn = http.client.HTTPConnection('127.0.0.1', 8099, timeout=3)
    conn.request(method, path, body)
    return conn.getresponse()
models = json.load(request('GET', '/v1/models'))
assert [m['id'] for m in models['data']] == [sys.argv[1]]
assert request('GET', '/v1/status').status == 404
invalid = {'model':'other', 'stream':True, 'messages':[{'role':'user','content':'no'}]}
assert request('POST', '/v1/chat/completions', json.dumps(invalid)).status == 400
"""
    await capture("devbox", "exec", instance, "python3", "-I", "-c", probe, alias)


async def build_link(browser, origin, backend, token, target):
    page = await browser.new_page(viewport={"width": 390, "height": 800})
    page.set_default_timeout(5000)
    # Exercise Copy without writing to the operator's real clipboard.
    await page.add_init_script(
        "Object.defineProperty(navigator, 'clipboard', {value: {writeText: async value => window.copied = value}})"
    )
    requests = []
    page.on("request", lambda r: requests.append((r.method, r.url)) if r.url.startswith(backend) else None)
    base = f"{origin}/app/index.html"
    await page.goto(base, wait_until="domcontentloaded")
    await expect(page.locator("#setup")).to_be_visible()
    await expect(page.locator("#status")).to_be_hidden()
    await expect(page.locator("#start")).to_be_hidden()
    await page.fill("#server-url", backend + "/")
    await page.fill("#invite-key", "not-a-key")
    await expect(page.locator("#check-error")).to_contain_text("22-character")
    assert not requests
    await page.fill("#invite-key", token)
    await expect(page.locator("#preview-title")).to_have_text(target.title)
    await expect(page.locator("#preview-details")).to_contain_text(target.details["Model"])
    await expect(page.locator("#status")).to_be_hidden()
    await expect(page.locator("#start")).to_be_hidden()
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.url == base and await page.evaluate("sessionStorage.length + localStorage.length") == 0
    await page.click("#copy-link")
    await expect(page.locator("#copy-link")).to_have_text("Copied")
    url = await page.evaluate("window.copied")
    assert url == invitation(base, backend, token)
    assert requests == [("GET", backend + "/api/invite")]
    # With the key already present, never send it to intermediate hostnames.
    server = page.locator("#server-url")
    await server.focus()
    await server.evaluate("el => el.setSelectionRange(el.value.length - 1, el.value.length)")
    await server.press("Backspace")
    await expect(server).to_have_value(backend)
    await expect(page.locator("#copy-note")).to_contain_text("Finish the server URL")
    await expect(page.locator("#preview")).to_be_hidden()
    await expect(page.locator("#copy-link")).to_be_disabled()
    await server.press("Enter")
    await expect(page.locator("#share-link")).to_have_value(url)
    assert requests == [("GET", backend + "/api/invite")] * 2
    await page.fill("#invite-key", "")
    await expect(page.locator("#preview")).to_be_hidden()
    await expect(page.locator("#share-link")).to_have_value("")
    await expect(page.locator("#copy-link")).to_be_disabled()
    print("Verified setup, preview and copy without redemption.")
    return page, url


async def main(target, monitor=None):
    site = web.Application()
    site.router.add_static("/app/", STATIC)
    registry = Registry()
    token = registry.issue(target)
    invite = registry.invitation(token)
    real_pi = not isinstance(target, Demo)
    if real_pi:
        alias = "session-model" if monitor else "mock-1"
        monitor = monitor or target.model
        initial = await instances()
    async with TestServer(site) as pages, async_playwright() as engine:
        origin = str(pages.make_url("/").origin())
        api = application(registry, origin)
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
            builder, url = await build_link(browser, origin, str(host.make_url("/").origin()), token, target)
            assert invite.session is None
            print("Opening invitation", flush=True)
            await page.goto(url, wait_until="domcontentloaded")
            await expect(page.locator("#start")).to_be_visible()
            await expect(page.locator("#status")).to_be_hidden()
            assert invite.session is None
            await expect(page.locator("#details")).to_contain_text(target.details["Model"])
            if real_pi:
                await expect(page.locator("#details")).to_contain_text("Ubuntu")
                await expect(page.locator("#details dt:has-text('Internet access') + dd")).to_have_text(
                    "Restricted (TCP 443)" if target.web else "Disabled"
                )
                if target.web:
                    await expect(page.locator("#details")).to_contain_text("github.com")
                await expect(page.locator("#title")).to_have_text("Join Pi reports")
                assert await instances() == initial
                print("Verified no guest before Start.")
            await page.click("#start")
            if real_pi:
                await expect(page.locator("#status")).to_have_text("Preparing workspace…")
                await page.wait_for_url(re.compile(r"#s\."))  # The status can precede redemption.
                await page.reload(wait_until="domcontentloaded")
            await expect(page.locator("#send")).to_be_enabled(timeout=60000 if real_pi else 5000)
            await expect(page.locator("#status")).to_have_text("Connected")
            if real_pi:
                instance = invite.session.box.instance
                assert instance not in initial and await instances() == initial | {instance}
                await check_adapter(instance, alias)
                assert monitor.requests == 0
                print("Verified one loopback-only guest, local catalog and model restriction after reload.")
            await builder.fill("#invite-key", token)
            await expect(builder.locator("#check-error")).to_contain_text("already been used")
            await expect(builder.locator("#status")).to_be_hidden()
            await expect(builder.locator("#copy-link")).to_be_disabled()
            await builder.close()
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
            await expect(page.locator("#status")).to_have_text("Working…")
            if real_pi:
                await expect(page.locator(".reply").last).to_contain_text("Line 1", timeout=10000)
                assert monitor.requests >= 5 and not monitor.cancelled.is_set()
            await page.reload(wait_until="domcontentloaded")
            await page.click("#stop", timeout=4000)
            await expect(page.locator(".notice")).to_contain_text("Stopped")
            await expect(page.locator(".user")).to_have_count(3 if real_pi else 2)
            if real_pi:
                await asyncio.wait_for(monitor.cancelled.wait(), 3)
                print("Verified Stop disconnected the host-side inference request.")
            await page.close()
            # A fresh browser context has no tab state or cookies. Only the session link works.
            fresh = await browser.new_page()
            await fresh.goto(url)
            await expect(fresh.locator("#intro")).to_contain_text("already been used")
            await expect(fresh.locator("#status")).to_be_hidden()
            await fresh.goto(session_url)
            await expect(fresh.locator(".notice")).to_contain_text("Stopped")
            if real_pi:
                before = monitor.requests
                await fresh.fill("#prompt", "Back after stop")
                await fresh.click("#send")
                await expect(fresh.locator(".reply").last).to_contain_text("Back after stop", timeout=10000)
                assert monitor.requests == before + 1
                if target.web:
                    await fresh.fill("#prompt", "github")
                    await fresh.click("#send")
                    await expect(fresh.locator(".reply").last).to_contain_text(
                        re.compile(r"[a-f0-9]{40}\s+HEAD"), timeout=30000
                    )
                    print(
                        "Verified Pi received proxy instructions and read GitHub HEAD through its bash tool."
                    )
            assert not errors, errors
            await browser.close()
            print("Cross-origin start, Markdown, files, reload and cancellation passed.")
    if real_pi:
        assert invite.session.box is None and await instances() == initial
        print("Verified shutdown removed only the managed guest.")
        await verify_retention(instance, content)


async def verify_retention(instance, report):
    command = ("devbox", "files", instance, "--saved")
    listing = json.loads(await capture(*command))
    assert listing["inbox"] == [{"name": "note.txt", "size": 3}]
    assert listing["outbox"] == [{"name": "report.txt", "size": len(report)}]
    assert await capture(*command, "--get=report.txt") == report
    print("Retained Inbox, Outbox and exact report bytes verified after removal.")


async def run(args):
    if args.bridge:
        async with bridge_preset(args.bridge, proxy=args.proxy) as (target, monitor):
            await main(target, monitor)
    else:
        await main(load("reports", PRESETS) if args.pi else Demo())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pi", action="store_true", help="Real scratch Devbox with scripted inference")
    mode.add_argument(
        "--bridge", metavar="LLM_LAUNCHER", help="Real Pi and external bridge with scripted backend"
    )
    parser.add_argument(
        "--proxy", action="store_true", help="With --bridge, verify a public GitHub HEAD through Pi"
    )
    args = parser.parse_args()
    if args.proxy and not args.bridge:
        parser.error("--proxy requires --bridge")
    asyncio.run(run(args))
