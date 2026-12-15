# Delivery plan

Each checkpoint should work independently. No changes to Guestpass, Devbox or the inference stack are prerequisites for phase 1.

## 1. Share an existing Devbox

1. **Launcher and invitation.** Package a foreground CLI; separate stderr diagnostics from the local link and invitation key on stdout. Implement read-only inspection, atomic redemption, session-only authorization and explicit frontend origin checks. Test no agent process on link inspection, invalid credentials, contention and lost replies.
2. **Conversation.** Drive `devbox attach --acp` over stdio. Keep ACP updates in a bounded event log owned by the launcher. Implement prompt, cancel and replay with sequence numbers. Test a scripted agent subprocess including errors, slow turns, busy conflicts, cancellation and reconnect without a second prompt.
3. **Static browser.** Launch screen, sanitized Markdown, collapsible thoughts and tool details, composer, stop and reconnect. Support narrow screens and a separately deployable static frontend with read-only link verification. Verify against a local fixture, with no model or tunnel.
4. **Files.** Add a collapsible Inbox / Outbox. Limit size, filenames and scope at the server. Test binary round trips, collisions, missing files, symlinks and invalid paths.
5. **Laptop integration.** Run real Pi inside a disposable scratch Devbox. Use scripted Chat Completions instead of a GPU backend. Exercise the browser → launcher → ACP → harness → inference path and back, including real guest tools. Reserve live inference and public tunnel testing for a suitable environment.

Exit test: open one link, explicitly connect, upload a note, ask the agent to read it and produce a file, refresh during a turn, download the result, stop the launcher and verify the instance was not removed. No operator login, GitHub credentials or GPU should be required in the test guest.

## 2. Make Devbox provisionable

1. **Instance configuration.** `devbox new --private-config DIR` seeds allowlisted harness files without consulting the personal template, sharing credential directories or forwarding secrets. Use `src/agentpass/pi-config` and a guest-loopback adapter to prove the flow with real Pi. The launcher stays independent of the provider's config format.
2. **Repository inputs.** `devbox new --repo OWNER/REPO` clones public GitHub repositories in the guest, separately from host paths and build policy. The resolved revision is saved without interpreting the remote manifest.
3. **File exchange and recovery.** Agentpass uses live `devbox files` operations. `new --retain-files` keeps Inbox and Outbox alongside the saved workspace and conversations. The operator can recover files with `devbox files ID --saved` until explicit cleanup. The Pi ACP adapter still cannot load a prior ACP session.
4. **Isolation.** The Pi fixture now requires Devbox `--network none` and checks the actual guest interfaces in the browser test. Run Devbox's `uv run python -m tests.verify_network` on the rootless Podman runner before deployment. Private configuration alone is not isolation. An [explicit allowlisted CONNECT proxy](design.md#optional-public-web-access) is available independently of inference. Run Agentpass's `uv run python -m dev.verify_proxy` on the deployment runner and repeat with `--allow-root` where appropriate. Wider web access and perimeter checks remain separate.

## 3. Launch from a preset

The Pi fixture runs the [offline inference gateway](design.md#inference-while-offline) with a scripted, authenticated upstream outside the guest. Use `uv run --with playwright python -m dev.smoke --pi` to exercise streaming, tools, cancellation, grant revocation and rejection of unauthorized requests without a GPU. `--bridge /path/to/llm-launcher` instead exercises a real external `llm-launcher --bridge` and `chat-bridge`, with only the model backend scripted.

`agentpass --preset NAME [--config FILE]` provisions loopback-only Pi on redemption, optionally granting a separate proxy pipe. The launcher reports preparation and ACP startup separately, keeps the invitation spent on failure, and removes the owned guest on shutdown without deleting saved state. `--instance` continues to attach without assuming ownership.

Bridge presets now pin an exact model and read a host-only token file. Remaining: test the desktop inference host offline, busy and available with the actual GPU model, and reconcile abandoned instances after a crash without deleting reused or unrelated IDs. Offer recipient-selected public GitHub repositories only once restricted web egress can be enforced before cloning.

## 4. Optional browser integration

Consider conversational widgets via browser-backed MCP, explicit recovery/reissue and additional harnesses. Keep artifacts downloadable independently. PR creation is an agent task; a returned URL is enough. Shells, editors, Git UI, shared key infrastructure and a general remote ACP service are not phase 1 goals.
