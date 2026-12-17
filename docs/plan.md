# Delivery plan

## Self-hosted service

The goal is to configure a runner once, then issue invitations, inspect workspaces and stop individual sessions without logging into the VM. Keep the [foreground launcher](design.md#boundaries) for one-off sharing and development. The following is planned, not installed by the [Proxmox script](proxmox.md) today.

### Ownership and access

- **One daemon, many sessions.** Use the [recipient registry](design.md#invitations-and-sessions) rather than supervising and forwarding streams to a separate launcher per session. A daemon failure can interrupt all sessions.
- **One manager, several clients.** The manager owns validation, configuration changes, diagnostics and operations on the registry. The administrative CLI, Textual UI and later web admin use the same typed operations over a versioned local API on a private Unix socket. Clients don't edit TOML, run Devbox or infer session state themselves. Standalone mode uses the same core in-process without requiring a service.
- **Separate recipient and operator access.** Keep the [recipient protocol](design.md#a-visit), including bearer credentials and link formats. Never serve administration on that listener. The optional web admin is a separate authenticated application on a private network; restarting it must not interrupt conversations.

### Delivery and verification

1. **Route multiple sessions (implemented).** The HTTP tests exercise concurrent claims and isolated conversations on one listener. The standalone CLI still issues one invitation. Use the [browser smoke checks](../README.md#checks) to verify the recipient flow.

2. **Add the manager and configuration inspection (implemented).** The [in-process manager](design.md#operator-management) validates and reloads local configuration, reports [snapshot drift](design.md#session-settings-and-configuration-drift) and supports targeted revocation and termination. Operational records are held in memory.

3. **Run as a service.** Add the local management API, CLI and unprivileged systemd user service. Bound active sessions and simultaneous provisioning separately from inference capacity. Test admission, revocation, graceful shutdown and crash recovery. A configuration reload preserves active sessions; a daemon restart does not promise ACP restoration. Reconcile only guests provably owned by the service, never by subtracting container listings.

   Before persisting invitations across restarts, settle credential rotation and revocation, record retention and how to verify ownership after a crash. Retaining an inspectable snapshot does not require archiving old bearer keys or transcripts.

4. **Build Textual administration.** Use the same screens for guided setup and later edits. Exercise bridge diagnostics, preset editing, invitation creation, drift inspection and targeted cleanup through the manager. Closing the TUI must not end sessions.
5. **Integrate Proxmox.** Offer setup inside the VM as `agentpass`, not in host-side cloud-init data. Verify console and SSH paths, unattended provisioning, boot behaviour and recovery on a real node. Keep application secrets off the Proxmox command line and out of snippets.
6. **Add private web administration.** Use the same manager operations over the local socket. Configure a separate admin password during setup and require HTTPS for remote access. Verify authentication, request forgery protection, session expiry and that no recipient credential or public proxy route grants administrative access.

## Other work and deployment checks

- Verify the [desktop bridge](../README.md#use-a-desktop-bridge) offline, busy and available with the actual GPU model. The scripted [integration checks](../README.md#checks) don't exercise real GPU capacity.
- Before deployment, run Devbox's `uv run python -m tests.verify_network` on the rootless runner and Agentpass's `uv run python -m dev.verify_proxy`, repeating with `--allow-root` where appropriate. Verify [perimeter isolation](design.md#optional-public-web-access) separately. Keep recipient-selected public repositories disabled until restricted egress can be enforced before cloning.
- Consider browser-backed MCP widgets, explicit recovery/reissue and additional harnesses independently. Keep artifacts downloadable without a shell, editor, Git UI or general remote ACP service.
