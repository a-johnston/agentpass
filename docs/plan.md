# Delivery plan

## Self-hosted service

The goal is to configure a runner once, then issue invitations, inspect workspaces and stop individual sessions without logging into the VM. Keep the [foreground launcher](design.md#boundaries) for one-off sharing and development. The following is planned, not installed by the [Proxmox script](proxmox.md) today.

### Ownership and access

- **One daemon, many sessions.** A registry owns invitation claims, credential lookup and session lifetimes behind one recipient API. Each `Session` still owns one conversation, ACP connection, turn and replay history. Each managed workspace gets its own guest and inference gateway. This avoids supervising and forwarding streams to a separate launcher per session, but a daemon failure can interrupt all sessions.
- **One manager, several clients.** The manager owns validation, configuration changes, diagnostics and operations on the registry. The administrative CLI, Textual UI and later web admin use the same typed operations over a versioned local API on a private Unix socket. Clients don't edit TOML, run Devbox or infer session state themselves. Standalone mode uses the same core in-process without requiring a service.
- **Separate recipient and operator access.** Keep the [recipient protocol](design.md#a-visit), including bearer credentials and link formats. Never serve administration on that listener. The optional web admin is a separate authenticated application on a private network; restarting it must not interrupt conversations.

### Session settings and configuration drift

Resolve the preset, its dependencies and defaults **when issuing the invitation**. The invitation owns an immutable snapshot of those settings. The session uses that same snapshot on redemption, even if the operator has since edited or deleted the preset. Preset changes affect new invitations only. Reject an invalid reload as a unit and keep the last accepted configuration.

An operator must be able to inspect the full effective, non-secret configuration of any pending invitation or recorded session **without looking up the original preset**. Include the source, title, harness, root and retention permissions, network policy including allowed hosts and denied ranges, inference mode, resolved bridge origin, model preset and token budgets. Save values, not just names or a revision. For an existing Devbox, distinguish operator-supplied labels from policy Agentpass actually controls.

Keep three things distinct: the public invitation summary, the operator's settings snapshot and the live credential used by the gateway. In particular, `Bridge.grant` contains the upstream bearer key. Build the operator view from explicit safe fields, never by serializing a runtime target. A credential reference can identify the configured binding; don't put key material or invitation/session tokens in settings, diffs or logs.

The manager derives drift by comparing the snapshot with what it would issue from the same source **now**. Compare effective values, not TOML text or a service-wide revision. Show the result in invitation and session lists. Inspection always returns the snapshot, plus field differences when comparable:

| Status | Meaning |
|---|---|
| Current | Effective settings match, even after unrelated edits or a change that was reverted. |
| Changed | At least one setting differs, including values inherited from a shared bridge or default. |
| Source missing | The original managed configuration is gone. Don't substitute another preset. |
| Unmanaged | There was no managed source to compare, e.g. an independently supplied instance. |

For example, after disabling guest sudo, an operator should be able to find affected sessions and see `allow_root: true (issued) → false (current)`. They can revoke a pending invitation or terminate a specific session and issue a replacement. **Drift is advisory**: never silently reconfigure a running guest or make a previously advertised invitation grant different access. Comparing settings does not establish that a credential is valid or that a guest is healthy.

### Delivery and verification

1. **Route multiple sessions.** Replace the single invitation, session key and transfer lock captured by `server.application` with registry lookup and per-session transfer coordination. Adapt the launcher and fixtures together. Claim atomically: a retry with the winning key remains idempotent, competing claims fail, and the same browser key cannot bind two invitations. Inspection must not provision anything.

   Extend the HTTP tests with two concurrent demo sessions on one listener. Exercise overlapping redemptions, lost replies, independent prompts, cancellation, replay and file transfers. Fail startup or stop one session while the other stays usable. Verify shutdown cleans up only owned guests, including during creation. Verify the existing standalone CLI output and run the [browser smoke checks](../README.md#checks) with the updated fixtures.

2. **Add the manager and configuration inspection.** Use one resolver for issuance and comparison. Keep human-editable TOML separate from operational records. Use non-secret IDs for inspection, revocation and termination, not recipient credentials. Test a reload between issuance and redemption, a shared bridge edit, an unrelated edit, a revert, a rejected reload and source deletion. Verify the original policy still governs provisioning and the snapshot remains readable after deletion. Check that only operators see private settings and differences and that neither inspection response contains credentials.

3. **Run as a service.** Add the local management API, CLI and unprivileged systemd user service. Bound active sessions and simultaneous provisioning separately from inference capacity. Test admission, revocation, graceful shutdown and crash recovery. A configuration reload preserves active sessions; a daemon restart does not promise ACP restoration. Reconcile only guests provably owned by the service, never by subtracting container listings.

   Before persisting invitations across restarts, settle credential rotation and revocation, record retention and how to verify ownership after a crash. Retaining an inspectable snapshot does not require archiving old bearer keys or transcripts.

4. **Build Textual administration.** Use the same screens for guided setup and later edits. Exercise bridge diagnostics, preset editing, invitation creation, drift inspection and targeted cleanup through the manager. Closing the TUI must not end sessions.
5. **Integrate Proxmox.** Offer setup inside the VM as `agentpass`, not in host-side cloud-init data. Verify console and SSH paths, unattended provisioning, boot behaviour and recovery on a real node. Keep application secrets off the Proxmox command line and out of snippets.
6. **Add private web administration.** Use the same manager operations over the local socket. Configure a separate admin password during setup and require HTTPS for remote access. Verify authentication, request forgery protection, session expiry and that no recipient credential or public proxy route grants administrative access.

## Other work and deployment checks

- Verify the [desktop bridge](../README.md#use-a-desktop-bridge) offline, busy and available with the actual GPU model. The scripted [integration checks](../README.md#checks) don't exercise real GPU capacity.
- Before deployment, run Devbox's `uv run python -m tests.verify_network` on the rootless runner and Agentpass's `uv run python -m dev.verify_proxy`, repeating with `--allow-root` where appropriate. Verify [perimeter isolation](design.md#optional-public-web-access) separately. Keep recipient-selected public repositories disabled until restricted egress can be enforced before cloning.
- Consider browser-backed MCP widgets, explicit recovery/reissue and additional harnesses independently. Keep artifacts downloadable without a shell, editor, Git UI or general remote ACP service.
