# Agentpass

Share one conversation with a Devbox agent. Attach to a dedicated existing instance or create a fresh offline Pi workspace when the recipient clicks **Start session**. A static page connects to a foreground ACP client. There is no account, daemon, tunnel integration or inference credential in the browser.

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

## Offer an on-demand workspace

With a running container engine and a Devbox CLI supporting `new --network none`, `--private-config`, `--retain-files` and `files` on `PATH`, try:

```sh
uv run agentpass --preset playground --config dev/presets.toml
```

Press Enter for a local link. Creating or inspecting the invitation does **not** run Devbox. **Start session** claims the invitation, prepares one offline scratch guest, opens the inference gateway and connects Pi. A reload during setup rejoins the same session. Both example presets use **real Pi with a scripted model**. To connect a real model, see [Use a desktop bridge](#use-a-desktop-bridge).

Give each environment a TOML table. `--preset NAME` selects one table in `--config FILE` or, by default, `$XDG_CONFIG_HOME/agentpass/presets.toml` (`~/.config/agentpass/presets.toml`). Example:

```toml
[playground]
title = "Pi playground"
harness = "pi"
inference = "scripted"
network = "none"
allow_root = false
retain_files = false
```

`harness = "pi"`, `network = "none"` and either `inference = "scripted"` or `inference = "bridge"` are required. The title defaults to the table name; both booleans default to false. `allow_root = true` explicitly requests guest sudo, reducing isolation; use only on a dedicated runner. `retain_files = true` keeps the Inbox and Outbox after removal (see the `reports` example). The browser cannot select a different policy. Unknown fields, project paths, repositories, inline credentials and network fallbacks are not accepted. Extra `--detail` labels cannot override preset facts.

Ctrl+C closes the gateway and removes the managed container, **not** its saved Devbox state. If creation is underway, the launcher waits for its ID to remove it. A failed start uses up the invitation; check stderr and issue a new link. After a forced kill or failed removal, use `devbox ls` and confirm the ID before `devbox rm ID`. Automatic crash reconciliation is not yet supported.

## Use a desktop bridge

On the inference machine, run `llm-launcher --bridge` with authentication enabled (an API key or managed keystore, **not** `--local`). Select an exact launcher preset ID. For example, with a key already configured on the desktop, `llm-launcher --bridge my-preset` listens on `127.0.0.1:8090` by default. Use a protected connection such as an operator-managed SSH forward to that listener, or a trusted HTTPS origin. Agentpass never configures a tunnel.

On the Agentpass host, put the corresponding bearer token **alone** in a private regular file that you own (`chmod 600 bridge.key`). Add this table to your own `presets.toml` beside the key:

```toml
[desktop]
title = "Pi workspace"
harness = "pi"
network = "none"
inference = "bridge"

[desktop.bridge]
origin = "http://127.0.0.1:8090"
preset = "my-preset"
key_file = "bridge.key"
label = "Local model"
context_window = 32768
```

Run `uv run agentpass --preset desktop --config /path/to/presets.toml`. The origin is the **bridge**, not the browser's API origin; omit `/v1`. HTTP is accepted only on loopback. The key path is relative to the TOML file unless absolute. `label` is public (default `Local model`). Set `context_window` to the model's actual text context (default 32,768); output is capped at 4,096 tokens per call.

The launcher validates the selected configuration and reads the key before printing an invitation. It does not query the catalog or start a model. The **first prompt** requests the selected preset. The guest sees only `session-model`, a dummy key and its own loopback adapter. Upstream credentials, origin and preset ID are not included in the guest seed or invitation. No fallback to another model on errors. Restart the launcher to pick up key or config changes.

## Share an existing instance

```sh
uv run agentpass --instance blue
```

`blue` is an example: supply the ID of an already running, configured instance with an ACP harness. Use a Devbox CLI with `devbox files` support. Live file transfers need `python3` in the guest (included in current Devbox runtime images). Enter a backend origin on stdin, or press Enter / supply EOF for `http://127.0.0.1:8092`. Use `--port` to change the loopback port. With the local build, the same server serves both the page and the API. A separate static host can serve the contents of `src/agentpass/static/` unchanged:

```sh
printf '%s\n' https://tunnel.example.org | uv run agentpass --instance blue --frontend https://pages.example.org/agentpass/
```

The two URLs have different jobs. The line on stdin tells the browser **where the API is**. Set up that mapping externally to the chosen local port. `--frontend` selects **where the static page is** and determines the one allowed browser origin. Only HTTPS or loopback HTTP is accepted. Use a trusted, preferably dedicated page origin; scripts on that origin can access the invitation and session. The launcher prints just the share link to stdout, and diagnostics to stderr. Keep stdout private. The fragment is encoded, not encrypted.

At startup the CLI looks up the existing guest's OS and harness. Add optional public labels such as `--detail 'Model=Local model' --detail 'Internet access=Allowed'` for facts Devbox doesn't advertise. These are display labels, not policy controls. The launcher doesn't read model credentials or probe network access.

Opening the short `#i.` link only inspects the invitation. **Start session** redeems it once, opens `devbox attach --acp` and replaces the address with a `#s.` session link. **Anyone with that new URL can use the live session.** Save it privately to reconnect from another browser, even after closing the tab. It may appear in browser history or synced bookmarks. The page doesn't store session credentials in cookies, local storage or session storage. The original invitation cannot recover a session.

One prompt at a time. Closing the page does not terminate the agent. The launcher keeps the last 8 MiB of activity in memory. Ctrl+C ends access and closes ACP **without removing the instance**. Devbox may retain work and transcripts separately.

The Files pane exchanges regular files up to 16 MiB each. Inbox uploads show transfer progress, then “Saving…” while the guest receives the file. A temporary checkmark confirms delivery. Uploads do not overwrite files or send prompts. Ask the agent to read `/devbox/inbox/NAME` and put downloads in `/devbox/outbox/`. Listings show at most 500 files per directory. Agentpass uses only the live `devbox files` interface. No preview, arbitrary guest paths, saved-state access or access to the operator's filesystem.

## Test real Pi against scripted inference

The local shortcut for the `playground` preset skips the stdin prompt:

```sh
uv run python -m dev.pi_fixture
```

On redemption, Agentpass runs `devbox new pi --no-project --network none --private-config DIR --acp --json` with the packaged `src/agentpass/pi-config` seed. It requires Devbox to confirm loopback-only networking before starting the mock model or attaching ACP. There is no fallback to the default network. The guest cannot access the internet, LAN or host over IP. Preparing the image on the host may still require internet access.

A scripted Chat Completions server runs on a random host loopback port and a small adapter listens at `127.0.0.1:8099` **inside** the guest. Pi uses a dummy key. The adapter sends request bodies over a dedicated `devbox exec` stdio pipe, separate from ACP and file transfers. No host port is reachable from the guest over IP.

The host gateway checks each request, maps `mock-1` to the one upstream preset and adds a fresh host-only bearer key. It allows streaming text and function calls, not media, arbitrary backend options or model switching. Any process inside the guest can use the allocation while the pipe is open. **Stop** cancels the turn; closing the browser does not. The gateway closes with the session. No provider account, desktop inference server, project mount or shared login is needed. Presets do not change how `agentpass --instance` works.

Keep the link local. Upload `note.txt` and send **multi**: the fixture requests a real `read`, then a real `write` to `/devbox/outbox/report.txt`. Other exact prompts: `read`, `write`, `bash` (runs `pwd`), `long`, `slow`, `think`, `error`; otherwise text is echoed. Reasoning visibility depends on the harness. Ctrl+C removes only this fixture's container. Devbox retains the workspace and transcript for separate `devbox cleanup`; Inbox and Outbox disappear on removal unless you opt in with `uv run python -m dev.pi_fixture --retain-files`. To recover retained files after removal, the operator can run `devbox files ID --saved` and `devbox files ID --saved --get=report.txt > recovered.txt`. Normal `agentpass --instance` never owns a container or changes its retention policy.

## Checks

```sh
uv run pytest
uv run ruff check
uv run ruff format --check
npm test
npm run build
# Optional: after installing Playwright's Chromium, or with CHROMIUM_BIN set
uv run --with playwright python -m dev.smoke
# Verify offline Pi, the host gateway, cancellation, file tools and retained report:
uv run --with playwright python -m dev.smoke --pi
# Exercise an actual llm-launcher with its bridge extra, starting only a scripted backend:
uv run --with playwright python -m dev.smoke --bridge /path/to/llm-launcher
```

Build the page before packaging if you want local serving. The static build includes third-party license notices. Do not publish the repository root as the site.
