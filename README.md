# Agentpass

Share one conversation with an existing Devbox agent. A static page connects to a foreground ACP client. There is no account, daemon, tunnel integration or inference credential in the browser.

**Development preview, not a sandbox.** Use only a dedicated, guest-safe instance and trusted testers. Giving someone this link can give them code execution with the files, credentials and network access of that instance. `--no-project` alone does not disable Devbox's shared login. Do not point this at your personal development environment.

See the [design](docs/design.md) and [delivery plan](docs/plan.md).

## Try the browser without Devbox or a GPU

From this checkout with Python 3.12+, uv and Node 22+:

```sh
uv sync --locked
npm ci
npm run build
uv run python dev/demo.py
```

Open the link printed on stdout. Click **Start session**. Try `hello`, `slow` (stop or reload during the reply), and `error`. This local fixture speaks ACP over stdio but never executes tools. It mirrors uploaded bytes into the Outbox in memory for testing downloads. Stop with Ctrl+C.

## Share an existing instance

```sh
uv run agentpass --instance blue
```

`blue` is an example: supply the ID of an already running, configured instance with an ACP harness. It needs `python3` in the guest for file transfers. Enter a backend origin on stdin, or press Enter / supply EOF for `http://127.0.0.1:8092`. Use `--port` to change the loopback port. With the local build, the same server serves both the page and the API. A separate static host can serve the contents of `src/agentpass/static/` unchanged:

```sh
printf '%s\n' https://tunnel.example.org | uv run agentpass --instance blue --frontend https://pages.example.org/agentpass/
```

The two URLs have different jobs. The line on stdin tells the browser **where the API is**. Set up that mapping externally to the chosen local port. `--frontend` selects **where the static page is** and determines the one allowed browser origin. Only HTTPS or loopback HTTP is accepted. Use a trusted, preferably dedicated page origin; scripts on that origin can access the invitation and session. The launcher prints just the share link to stdout, and diagnostics to stderr. Keep stdout private. The fragment is encoded, not encrypted.

Opening the link inspects it; only **Start session** consumes the invitation and opens `devbox attach --acp`. One prompt at a time. Closing the page does not terminate the agent. Reload in the same tab to reconnect (requires session storage). Losing the tab's key means losing access; the launch link is not a recovery token. The launcher keeps the last 8 MiB of activity in memory. Ctrl+C ends access and closes ACP **without removing the instance**. Devbox may retain work and transcripts separately.

The Files pane exchanges regular files up to 16 MiB each. Inbox uploads do not overwrite files or send prompts. Ask the agent to read `/devbox/inbox/NAME` and put downloads in `/devbox/outbox/`. Listings show at most 500 files per directory. No preview, arbitrary guest paths or access to the operator's filesystem.

## Test real Pi against scripted inference

Use a fresh, local-only scratch instance. Build the image beforehand if needed. No modifications to Pi or Devbox are required.

```sh
devbox new pi --no-project --no-config --acp --json
# Replace blue below with the returned ID.
devbox put blue dev/mock_server.py
devbox exec blue mkdir -p /home/agent/.pi/agent
devbox exec blue sh -c 'printf "%s\n" "$1" > /home/agent/.pi/agent/models.json' sh '{"providers":{"fixture":{"baseUrl":"http://127.0.0.1:8099/v1","api":"openai-completions","apiKey":"dummy","models":[{"id":"mock-1","name":"Mock","contextWindow":32768,"maxTokens":4096}]}}}'
devbox exec blue sh -c 'printf "%s\n" "$1" > /home/agent/.pi/agent/settings.json' sh '{"defaultProvider":"fixture","defaultModel":"mock-1"}'
devbox exec blue python3 /devbox/inbox/mock_server.py
```

Leave that running and start `uv run agentpass --instance blue` from another terminal. Keep the link local. Upload `note.txt` and send **multi**: the fixture requests a real `read`, then a real `write` to `/devbox/outbox/report.txt`. Other exact prompts: `read`, `write`, `bash` (runs `pwd`), `long`, `slow`, `think`, `error`; otherwise text is echoed. Reasoning visibility depends on the harness. Stop both foreground processes and remove the scratch instance yourself when done.

## Checks

```sh
uv run pytest
uv run ruff check
uv run ruff format --check
npm test
npm run build
# Optional: after installing Playwright's Chromium, or with CHROMIUM_BIN set
uv run --with playwright python -m dev.smoke
```

Build the page before packaging if you want local serving. The static build includes third-party license notices. Do not publish the repository root as the site.
