# Agentpass — design

Agentpass is a conversation with a running agent, shared by link. A recipient needs a browser, not an account, an inference credential or a development environment. Guestpass remains the simpler choice for sharing **only inference**. Here a prompt can run programs on the operator's infrastructure.

This describes the foreground launcher, [multi-session service](service.md) and their shared recipient API. See the [delivery plan](plan.md#self-hosted-service) for the next steps.

## Boundaries

```text
static page ── HTTPS, bearer auth ── Agentpass recipient API ── ACP stdio ── Devbox harness
        │                                     │                             │
        └── inbox uploads / outbox downloads ─┴── Devbox file exchange       │
                                                                            └─ model provider
```

* The static site can live on GitHub Pages. It renders a transcript, not a model client, IDE or container console. The operator can serve the same build locally. No browser API key for the model, tool loop, provider fallback or client-side compaction.
* The foreground CLI issues one invitation in an in-memory registry. It doesn't require a daemon. The operator owns DNS, TLS and any tunnel. The program binds loopback and prints a local invitation (when the frontend is bundled) and its standalone invitation key on stdout. It has no stdin prompt or dependency on a public address. Port selection and diagnostics go to stderr. It never invokes or detects a tunnel provider.
* The process is the ACP client. Web operations are deliberately narrower than JSON-RPC; the host selects the instance, working directory and capabilities. Forward ACP session updates, not a second invented tool protocol. Do not offer the host filesystem, terminal or arbitrary MCP servers. Deny unsupported permission requests.
* The operator selects a dedicated existing Devbox or a local named preset. The launcher resolves the preset, including defaults and any bridge credential, before issuing the invitation. The session uses that same target; redemption doesn't reread the file. Only a display title and public environment details go into the invitation. This is not a sandbox for strangers. An agent can read anything in the guest, use its credentials, and send data over its network. Never share an ordinary development instance, shared login or sensitive network. Use isolated test environments without private data.

## Building a link

With no fragment the static page is a link builder, not a session manager. Give it the public API origin and a single-use invitation key. It inspects the invitation with an authenticated `GET /api/invite` and displays the same environment details a recipient will see. Only a valid, unclaimed result enables Copy. Changing either input invalidates the preview and cancels outstanding checks. The builder never calls `/api/start` or creates a session credential. It preserves the static site's current path, including a GitHub Pages project prefix. The local link and the copied link are two presentations of the same invitation.

The operator can repeat `--cors-origin` for allowed static origins or explicitly allow `'*'`. By default only loopback page origins on the listening port are allowed. No hosted domain is built in. Never rely on CORS for authentication; every client still needs a bearer token.

## Invitations and sessions

One recipient listener can serve multiple invitations. Its registry indexes invitation and session credentials separately by digest. Only inspection and start accept an invitation; every conversation and file request resolves its session from the browser key, never a guest ID or a shared current session.

A claim binds one invitation to one browser key before starting any asynchronous work. Both checks and the binding run without yielding on the listener's event loop. Only a retry of the same pair succeeds. A conflicting key doesn't spend a fresh invitation. A failed or naturally closed session stays bound for terminal event replay unless the operator terminates access; it cannot start again.

The registry can limit active sessions and simultaneous guest provisioning independently. Check both limits at claim, after handling retries and conflicts. A full host returns `503` with `Retry-After` without spending the invitation or reserving the browser key. Existing Devboxes skip provisioning. The active slot covers startup through cleanup, not terminal replay. Neither limit reserves upstream inference capacity.

Each session owns its ACP process, active turn, ordered history and file-transfer lock. A blocked upload or cancellation in one conversation doesn't block another. Each managed session provisions a distinct guest; attaching to an existing Devbox doesn't isolate its files from other users of that instance. Listener shutdown invalidates both credential indexes and rejects late claims before closing all sessions concurrently.

## Operator management

The [daemon](../src/agentpass/service.py) creates one `Registry`, passes it to the recipient application and uses the [manager](../src/agentpass/manager.py) for operator actions on the same event loop. The foreground CLI uses the same resolver and registry without loading unrelated presets.

`agentpassctl` and the [Textual dashboard](service.md#terminal-dashboard) use a [typed client](../src/agentpass/control.py) to send JSON POSTs to `/v1/` operations on a [separate Unix socket](../src/agentpass/operator.py), never the recipient port. The socket is mode 0600 under a private directory owned by the service user. That account is the administrative trust boundary. The service locks the directory, rejects a live listener and can replace a stale socket. It holds the lock until recipient shutdown and managed guest cleanup finish. [Restart recovery](service.md#shutdown-and-recovery) does not recreate records or assume that a Devbox name still identifies the same guest.

The manager loads `presets.toml`, optional [shared bridges](../README.md#share-a-bridge-between-presets) and private keys as a unit. `validate()` previews the on-disk candidate without applying it. `reload()` reads and validates again, replacing the active catalog only on success. `presets()` reports the accepted settings. None of these operations contacts a guest, model or DNS server. A separate `check_bridge(name)` operation sends a bounded, authenticated `GET /v1/models` to the accepted endpoint for a preset. It never follows redirects, starts inference or returns upstream text.

`configuration()` returns accepted preset settings, named bridge origins and an opaque edit revision. `save()` creates or updates one preset or named bridge. The [catalog](../src/agentpass/configuration.py) serializes cooperating writers with a directory lock, checks the revision and rejects changes to either TOML source since acceptance. It validates the complete serialized candidate, including all keys, before atomically replacing one file and adopting the new catalog. These synchronous operations don't interleave with issuance. A failed save cleans up staged files. External editors don't participate in the lock; don't race a dashboard save with a manual write.

Bridge credentials are write-only over the operator API. The manager chooses a new private file for each supplied key, never accepts key paths as edit parameters, and requires a new key for a new or changed origin. A preset may select a named bridge or keep its own inline connection. Existing key files may be shared or managed externally; replacing a binding never deletes them.

`issue(name)` captures the resolved launch target and an immutable, non-secret settings snapshot. `issue_instance(instance, labels=...)` records display labels, not assertions about an existing guest's policy. Both return a private invitation token once and an independent operator ID that follows the invitation through redemption. The ID grants no recipient access. Use `list_invitations()` for pending invitations, `list_sessions()` for claimed records and `inspect(id)` for either, including retired records. The registry retains records in memory only until shutdown.

### Session settings and configuration drift

The snapshot contains the source, resolved permissions, retention, proxy policy, inference settings and credential file reference. It survives preset deletion without reading the original files. Build it from explicit fields: `Bridge.grant` contains a bearer key and must never be serialized. Neither operator inspection nor the narrower public invitation summary includes credentials. Only operators see the bridge origin, upstream model ID, key file reference and differences.

The manager compares issued settings to the same preset name in the last accepted catalog, not to the current file contents or a global revision. It compares effective values, ignoring host order, explicit defaults and bridge renames with identical bindings.

| Drift | Meaning |
|---|---|
| `current` | Effective settings match, including after a revert. |
| `changed` | Field differences give issued and current values, including inherited bridge settings. |
| `source_missing` | The source preset is gone. No substitute is selected. |
| `unmanaged` | No managed preset was associated with this invitation. |

Drift is advisory. For example, disabling guest sudo exposes `allow_root: true → false` but does not remove access already granted. Changing key contents at the same path is not a settings difference. Reload supplies the new key to future invitations; existing ones keep their original credential. To withdraw access explicitly, `revoke(id)` invalidates a pending invitation, including a start request still reading its body. `await terminate(id)` invalidates both credentials of a claimed session before waiting for cleanup. Cancellation of the operator's wait must not interrupt collection and removal of a late guest. Operator termination releases the runtime target and history but preserves the settings snapshot.

## A visit

1. Decode the `#i.` fragment locally. Use a 128-bit random invitation token in base64url and omit the backend for same-origin pages. When the page is hosted separately, append the encoded API authority (keep the scheme for HTTP loopback). Encoding is cosmetic, not encryption. Keep credentials out of query strings, HTTP access logs and referrers.
2. Inspect without starting anything. On a user gesture, redeem the invitation with an independent 256-bit browser session secret. After confirmation, replace the fragment with a `#s.` session link. No cookies or web storage: the URL alone allows reconnects, including from another browser. Treat history and bookmarks accordingly. A spent invitation isn't a reusable session URL.
3. On redemption, a managed preset enters `provisioning` and creates a private scratch guest and gateway. Existing instances skip this step. In `starting`, attach ACP, initialize and create the session. Then handle prompts and cancellation, rendering thoughts, text and tool progress in order. One prompt at a time. A disconnect is not cancellation. The launcher keeps a bounded replay log; clients consume new events by sequence and detect truncated history. Replaying output never replays actions.
4. Expose **Inbox** (drop or choose files) and **Outbox** (refresh and download) in a collapsible pane. Transfer bounded regular files only, no globs, directory traversal, symlinks or inline execution. Uploading does not send a prompt. The agent can link to a PR like any other URL. Interactive widgets belong to the conversation, not the outbox; defer them.
5. Ctrl+C closes the ACP connection and invalidates both credentials. Never remove an operator-supplied instance. Managed containers are removed after ACP and gateway shutdown, including on setup failure. Protect `new --json` from Ctrl+C until its full ID is known. Never infer ownership by comparing lists of containers. Cleanup of retained work is explicit. No idle or duration timer. A browser reconnect is not ACP session restoration after a process restart.

## Networking and inference

**Today:** managed Pi uses `devbox new --network none` with either a scripted model on the launcher host or an authenticated `llm-launcher --bridge` origin. Guest loopback serves the model adapter and, only with `network = "proxy"`, a separate CONNECT adapter. The CLI and development shortcut use the same on-demand provisioning path. Neither the container nor its inference pipe exists before redemption. The operator-supplied `--instance` path neither provisions an instance nor changes its network. Devbox's `default` network is not a restricted internet profile.

**Single-VM deployment:** the [Proxmox installer](proxmox.md) puts the Agentpass user service and rootless Devbox in one dedicated VM. The lingering `agentpass` account starts the daemon at guest boot without an interactive login. Cloud-init provisions the runner, not application credentials or invitations. The operator runs setup in the VM; desktop inference stays external.

**Proposed split deployment:** keep model access independent of internet access. Run foreground Agentpass in a trusted LXC, and Devbox with rootless Podman in a disposable runner VM. Start with one active invitation per runner. Guest root is not a separate kernel boundary. Agentpass initiates the authenticated runner connection; do not expose the runner's management interface to the guest.

```text
Guest Pi → 127.0.0.1:8099 → guest adapter ═ separate Devbox exec stdio ═ Agentpass gateway → PC bridge
Guest tools → 127.0.0.1:8100 → CONNECT adapter ═ independent exec stdio ═ pinned public IPv4:443
```

### Inference while offline

The private seed contains one local model alias, not an upstream key. Before attaching ACP, the launcher starts a loopback HTTP adapter through a **separate**, long-lived `devbox exec`. The adapter only serves a local catalog and Chat Completions. It exchanges length-prefixed frames over stdin/stdout: one request body, a status and streaming response chunks, then an end marker. An empty request frame cancels a pending or streaming request. No guest-selected destination or HTTP headers cross the pipe. Never multiplex these bytes into ACP or offer arbitrary forwarding.

The adapter and every byte from it are untrusted. The trusted gateway runs in the Agentpass process. Bind the grant to that one live stream and operator-selected preset; no reusable inference token goes into the guest, browser or saved home. Any process in the guest can use its allocation. Enforce these rules on the trusted side:

- Accept only Chat Completions for the configured alias. Validate text messages, tool definitions/calls/results and supported generation options. Reject remote media, arbitrary backend options, unknown operations and model changes. Serve any required model metadata locally, not from the upstream catalog.
- Construct a fresh `POST /v1/chat/completions` to the fixed upstream. Substitute the actual preset and inject the bridge credential here only. Do not forward client headers, URLs, credentials, redirects or upstream diagnostic bodies. The fixture uses a random key and authenticated host-loopback mock. Bridge mode reads a private, operator-owned key file once. It requires HTTPS or a loopback origin (e.g. the local end of an operator-managed SSH forward). The gateway sends only the pinned preset and remaps streamed model names back to the guest alias.
- Allow a single in-flight request per pipe, up to 4 MiB of request JSON, a per-call completion budget (4,096 by default, configurable up to 32,768 for bridge presets), and 16 MiB of upstream SSE. Stream with backpressure; abort if Pi disconnects or the grant closes. Browser reconnects do not cancel inference. Allow for cold model startup, surface busy (409) and unavailable (503) separately, and never silently switch presets. Normalize recognized context-overflow errors to a fixed code and message so Pi can recover; do not forward the upstream error body. Request limits are not session timeouts or cumulative quotas.
- Revoke the grant and cancel outstanding inference before stopping the owned guest. A broken stream cannot acquire a fresh grant. A browser reconnect alone does not provision anything.

### Optional public web access

**Implemented: opt-in CONNECT to a short list of destinations.** Both managed profiles use the engine's `--network none`. The `proxy` preset additionally opens its own `devbox exec` stream before ACP, separate from inference. Proxy environment variables are client instructions, not enforcement. Even guest root has no ordinary egress route. The launcher never binds a host proxy listener or mounts a host socket.

At redemption, before creating a guest, resolve up to 32 exact operator-provided names as absolute IPv4 queries. Reject empty or mixed unsafe answers, non-public and special addresses, addresses bound on the launcher, bridge addresses and any extra `deny_ipv4` networks. Pin a single result per name for the session. The guest may lie about everything, including the adapter protocol. The trusted relay only accepts exact `name:443` entries from the pinned table, rechecks local ownership and dials the numeric address directly without resolver fallback. A redirect needs another authorized tunnel. No arbitrary DNS requests, UDP, IPv6 or user-chosen ports. Initialization or pipe failure closes the session; never fall back to normal networking.

The relay carries opaque TCP, not verified HTTPS. It does not constrain SNI, virtual hosts sharing an approved IP, uploads or what a permitted server does next. Public access permits data exfiltration. Its one-tunnel and byte limits bound individual transfers, not aggregate use. Do not allow untrusted DNS zones or addresses that can route back into operator services. On the deployment network, use a dedicated egress boundary with post-translation filtering for operator-owned public addresses, management and overlay networks, host, peer and hairpin routes. `deny_ipv4` supplements rather than replaces that boundary. Test the actual runner as both agent and guest root before deployment.

There is no general internet profile or port 80 exception. Devbox cannot use this post-creation proxy to perform its own `--repo` clone. Keep recipient-selected repositories disabled until policy and clone sequencing can be enforced together.
