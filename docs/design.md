# Agentpass — design

Agentpass is a conversation with a running agent, shared by link. A recipient needs a browser, not an account, an inference credential or a development environment. Guestpass remains the simpler choice for sharing **only inference**. Here a prompt can run programs on the operator's infrastructure.

## Boundaries

```text
static page ── HTTPS, bearer auth ── foreground Agentpass ── ACP stdio ── Devbox harness
        │                                     │                             │
        └── inbox uploads / outbox downloads ─┴── Devbox file exchange       │
                                                                            └─ model provider
```

* The static site can live on GitHub Pages. It renders a transcript, not a model client, IDE or container console. The operator can serve the same build locally. No browser API key for the model, tool loop, provider fallback or client-side compaction.
* One foreground Python process holds one invitation, one session and its ordered events. No daemon or remote key administration. The operator owns DNS, TLS and any tunnel. The program binds loopback, reads one backend origin from stdin (empty means local), and prints one complete encoded invitation on stdout. Port selection and diagnostics do not pollute stdout. It never invokes or detects a tunnel provider.
* The process is the ACP client. Web operations are deliberately narrower than JSON-RPC; the host selects the instance, working directory and capabilities. Forward ACP session updates, not a second invented tool protocol. Do not offer the host filesystem, terminal or arbitrary MCP servers. Deny unsupported permission requests.
* Initially attach to a **dedicated, already configured** Devbox. Only the operator selects it. This is not a sandbox for strangers. An agent can read anything in the guest, use its credentials, and send data over its network. Never share an ordinary development instance, shared login or sensitive network. Use isolated test environments without private data.

## A visit

1. Decode the `#i.` fragment locally. Use a 128-bit random invitation token in base64url and omit the backend for same-origin pages. When the page is hosted separately, append the encoded API authority (keep the scheme for HTTP loopback). Encoding is cosmetic, not encryption. Keep credentials out of query strings, HTTP access logs and referrers. Explicitly permit the chosen frontend origin; never rely on CORS for authentication.
2. Inspect without starting anything. A user gesture redeems the invitation once. Bind it atomically to an independent 256-bit browser session secret; a retry by that same client must not start a second agent. Replace the fragment with a `#s.` session link. No cookies or web storage: the URL alone allows reconnects, including from another browser. Treat history and bookmarks accordingly. A spent invitation isn't a reusable session URL.
3. Start ACP only on redemption: initialize, create a session, send prompts and cancellation, render thoughts, text and tool progress in order. One prompt at a time. A disconnect is not cancellation. The launcher keeps a bounded replay log; clients consume new events by sequence and detect truncated history. Replaying output never replays actions.
4. Expose **Inbox** (drop or choose files) and **Outbox** (refresh and download) in a collapsible pane. Transfer bounded regular files only, no globs, directory traversal, symlinks or inline execution. Uploading does not send a prompt. The agent can link to a PR like any other URL. Interactive widgets belong to the conversation, not the outbox; defer them.
5. Ctrl+C closes the ACP connection and invalidates both credentials. Never remove an operator-supplied instance. Future managed instances stop with the launcher; cleanup of retained work is explicit. No idle or duration timer. A browser reconnect is not ACP session restoration after a process restart.

## Later deployment

The home server can run the trusted launcher in an LXC, with Devbox and rootless Podman in a separate disposable VM. Don't treat a root-enabled shared-kernel container as a VM. Apply network restrictions outside the guest: allow public internet and controlled DNS, deny private/management networks, other guests and host services (including IPv6 and indirect routes), with one exception for a narrow inference gateway. Verify isolation and resource limits before admitting untrusted work; isolate mutually untrusted users from one another. Internet access also allows exfiltration.

The gateway supplies a single model definition and constrains the actual request, not just the config file. It injects the PC's credential only on the trusted hop to `llm-launcher --bridge`. Keep per-session inference grants separate from invitations. No general proxy, raw provider access, or PC management API. First inference starts the selected preset; queueing and multi-slot support stay with llm-launcher. A common key library can wait until there are persistent grants to manage.
