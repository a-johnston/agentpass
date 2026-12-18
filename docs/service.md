# Run Agentpass as a service

For one-off use, keep using the [foreground launcher](../README.md#offer-an-on-demand-workspace). For several invitations on one Linux account, run `agentpassd` and manage it as that user with `agentpassctl`. Don't run either as root. Use a dedicated runner and trusted recipients, not an ordinary development environment.

## Try it

Follow the [build instructions](../README.md#try-the-browser-without-devbox-or-a-gpu) and make sure `devbox` is on `PATH`. In a login session with a private `$XDG_RUNTIME_DIR`, run:

```sh
uv run --locked agentpassd --config dev/presets.toml
```

The demo presets use scripted inference with real Pi guests. **Setup writes to the selected files**, so omit `--config dev/presets.toml` to [set up your own catalog](#set-up-workspaces) instead of editing the checkout. In a second terminal, from the same checkout:

```sh
uv run --locked agentpassctl status
uv run --locked agentpassctl presets
uv run --locked agentpassctl issue playground
```

Keep the last command's output private. It returns a non-secret `id` and a one-time `token`. Open `http://127.0.0.1:8092/` and enter that origin and the token in the link builder. For remote use, follow [sharing through a static site](../README.md#share-through-a-static-site), passing `--cors-origin` to `agentpassd` rather than the standalone launcher. Never expose the management socket through a proxy.

- The recipient listener binds `127.0.0.1` (`--port`, default 8092). The daemon doesn't print invitations. The CLI talks only to `$XDG_RUNTIME_DIR/agentpass/control.sock`. Any program running as the service account can administer it.
- `--max-sessions` (default 4) includes guests starting or shutting down. `--max-provisioning` (default 1) limits simultaneous managed workspace creation. At capacity, recipients can retry the same invitation. Choose limits for your runner; these aren't CPU, memory or model quotas.
- `issue-instance ID` shares an existing Devbox instead of creating a guest. It still uses a session slot and does **not** isolate its files or remove it on shutdown.

## Terminal dashboard

Run `uv run --locked agentpass-tui` as the service user. It can run in another terminal or over SSH. Use **1** for sessions, **2** for pending invitations and **3** for presets. Select rows with the arrow keys. **Enter** shows settings, including any differences between issued and current values. Use **Tab** and **Enter** or the mouse for buttons. **Esc** closes a dialog without confirming a change.

To share a workspace, select a preset and choose **Issue key**. Copy it before closing the dialog. **Copy key** requests clipboard access from your terminal, which isn't supported everywhere. Use the operator ID to identify the invitation later. Confirm **Revoke** or **Terminate** only after checking the ID: even workspaces from the same preset are independent.

The dashboard refreshes automatically. **R** refreshes the display; **Reload config** re-reads the server's files. **Q** closes the dashboard without stopping the service or any sessions.

### Set up workspaces

Start `agentpassd` without `--config` to use `$XDG_CONFIG_HOME/agentpass` (normally `~/.config/agentpass`). A missing default `presets.toml` starts an empty catalog. A missing explicit file or invalid configuration is a startup error. **Setup** opens automatically if there are no presets. Reopen it any time to create or edit a preset or named bridge.

1. For [desktop inference](../README.md#use-a-desktop-bridge), choose **New bridge**. Enter a local name, the launcher origin without `/v1` and its API key. **Save** the bridge. Skip this step for scripted inference.
2. Choose **New preset**, enter a name and choose a bridge or the scripted demo. For a bridge, enter the exact launcher model ID. The title and model label are public. Leave HTTPS hosts blank to stay offline. For [restricted access](../README.md#allow-selected-https-destinations), separate exact lowercase hosts and any denied IPv4 ranges with commas. Review root access and file retention before saving.
3. **Save** selects the preset. Inspect it and optionally **Check bridge** before issuing a key. Use `agentpassctl configuration` to see accepted settings, including unused bridges.

Each save validates the entire catalog and replaces one TOML file. Like reload, it only affects future invitations. If another operator saved or reloaded, reopen the form. Don't race a save with a manual edit. For renames, deletion or unusual TOML layouts, edit locally and reload. You can keep an existing inline bridge when editing a preset or switch to a named one.

**Bridge keys are write-only.** Leave the masked field blank to keep a key at the same origin. Changing the origin requires entering a key. New keys go into separate mode 0600 files under `$XDG_DATA_HOME/agentpass/keys` (normally `~/.local/share/agentpass/keys`); TOML stores the path, not the value. Protect the directory and its backups. Old or interrupted writes can leave unused keys. Check all references before removing files, and revoke obsolete keys upstream. Saving never edits or deletes an existing key file.

## Manage sessions

Use `agentpassctl` from the checkout's virtual environment (or prefix the commands with `uv run --locked`). Commands with results print JSON. Use the operator ID, not the invitation token, session key or Devbox name:

```sh
agentpassctl invitations
agentpassctl sessions
agentpassctl inspect ID
agentpassctl revoke ID     # pending invitations only
agentpassctl terminate ID  # claimed sessions only
```

For a bridge-backed preset, select **Check bridge** in Presets or run `agentpassctl check-bridge NAME`. Only this explicit check asks the accepted bridge for its model catalog. `listed` means the selected model ID appeared in the response, not that the GPU is available or inference will succeed. No prompt is sent.

Edit [presets and bridges](../README.md#share-a-bridge-between-presets) locally. Run `agentpassctl validate` to preview the files, then `agentpassctl reload` to validate again and apply them to **future invitations only**. A rejected reload keeps the previous catalog. Use `inspect` for [issued settings and differences](design.md#session-settings-and-configuration-drift). Changing or deleting a key file does not revoke existing access.

## systemd user service

The [Proxmox installer](proxmox.md#first-login) enables lingering and links the checked-out unit automatically. Skip the manual install below on that VM.

The [example unit](../deploy/agentpass.service) expects the built checkout at `~/agentpass`, `devbox` in `~/.local/bin` or on the system path, and the default config at `~/.config/agentpass/presets.toml`. Adjust the paths in your copy if needed. Stop the foreground daemon first. As the service user:

```sh
cd ~/agentpass
install -d -m 700 ~/.config/agentpass ~/.config/systemd/user
install -m 644 deploy/agentpass.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now agentpass.service
.venv/bin/agentpassctl status
.venv/bin/agentpass-tui
```

If the service is unavailable, check `journalctl --user -u agentpass.service`. For startup without login, an administrator must enable lingering for this dedicated account. To stop it and disable startup, run `systemctl --user disable --now agentpass.service`.

For [sharing through a static site](../README.md#share-through-a-static-site), configure the HTTPS proxy separately and use `systemctl --user edit agentpass.service` to set the trusted frontend origin. Replace the example origin and keep any custom port or capacity arguments on the new command line:

```ini
[Service]
ExecStart=
ExecStart=%h/agentpass/.venv/bin/agentpassd --cors-origin https://you.github.io
```

Run `systemctl --user restart agentpass.service` **before issuing invitations**. A restart ends existing access.

## Shutdown and recovery

Closing an admin client does not stop sessions. A normal service stop closes ACP and waits for managed guest removal. The unit allows ten minutes for this, including an in-progress guest build. Use **reload**, not restart, to change presets: all invitation and session credentials, records and in-memory transcripts expire on restart. Devbox saved state has its own lifetime.

A crash or forced stop can leave a live guest. A stale socket triggers a warning on startup, but the runtime directory itself may not survive reboot. Check `devbox ls` and the service journal before new work. Only run `devbox rm ID` after independently confirming ownership. Names can be reused; the daemon never guesses which guests to delete after a restart.
