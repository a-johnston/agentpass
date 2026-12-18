# Install Agentpass on Proxmox VE

[`deploy/proxmox.sh`](../deploy/proxmox.sh) creates one Debian 13 amd64 VM for Agentpass and rootless Podman/Devbox. Run it as root **on a Proxmox VE node**. Use a VM rather than nesting Podman in an LXC: Devbox containers share the runner's kernel, not the Proxmox node's kernel. This is still a [development preview for trusted guests](../README.md#agentpass), not a public sandbox.

The VM runs the [Agentpass service](service.md) as `agentpass` on every **guest boot**, including before login. Proxmox autostart of the VM itself stays off. The browser listener is local to the VM (`127.0.0.1:8092`); administration uses a private Unix socket. A new installation has no presets, application credentials or invitations. Enter bridge keys only in the VM, never on the Proxmox command line or in a snippet.

## Create the runner VM

1. Choose active storage with **Disk image** content (default `local-lvm`) and storage with **Snippets** content (default `local`). If needed, enable **Snippets** for the selected storage in **Datacenter → Storage** without removing its existing content types. The cloud-init snippet must remain available to the VM, including on any migration destination.
2. Choose a Proxmox bridge with DHCP and outbound access for setup (default `vmbr0`). The node downloads the Debian cloud image and checks it against Debian's HTTPS checksum manifest. The VM needs outbound access for Debian packages and dependencies, GitHub, and container registries. Building the default Devbox image also needs Ubuntu's APT mirrors (HTTP as configured by the image). Put the runner on a network appropriate for a test workload; don't expose Proxmox management to it.
3. Make sure the Agentpass revision you want is **published on GitHub** and includes the service and dashboard. Copy the reviewed script to the node and run it in a Proxmox shell:

   ```sh
   bash ./proxmox.sh
   ```

   Choose how to log in as `agentpass`:

   - **Console password (default):** After starting the VM, the installer waits for the QEMU guest agent, then uses Proxmox's hidden password prompt. Log in through the VM console. The password isn't put in cloud-init or on a command line, and SSH password login stays disabled. Use `--password` to select this mode explicitly; it requires a terminal.
   - **Existing SSH key (recommended for a browser test):** Give the installer a public key file or paste one OpenSSH public key from your browser machine. `--ssh-key /root/operator.pub` selects the file without prompting. Never paste or upload your private key for this option.
   - **Generate an SSH keypair:** The installer saves an Ed25519 keypair at `/root/.ssh/agentpass-VMID/id_ed25519` and `.pub`. The private key has no passphrase, is readable only by root, and is never printed or copied to the VM. Use `--generate-ssh-key` to select this option without prompting.

   The installer prints the plan and asks for confirmation. Defaults: next free VM ID, 4 vCPUs, 8 GiB RAM, 32 GiB disk. `--yes` skips confirmation, not the password prompt. Unattended installs need `--yes` and an explicit SSH key option. Run `bash ./proxmox.sh --help` for storage, bridge, and sizing options.

   The VM fetches `main` by default, **not** your local checkout. For an unattended test with an existing public key, replace `COMMIT` with the full published commit ID matching the script:

   ```sh
   bash ./proxmox.sh --yes --ssh-key /root/operator.pub --agentpass-ref COMMIT
   ```

   First boot fetches a pinned Devbox revision, builds both locked Python environments and the bundled page, checks rootless Podman and Devbox, then enables the user service and checks both listeners. The node command can finish while installation is still running. Cloud-init never waits for interactive application setup.

## First login

Use the VM console (`qm terminal VMID` on the node) for password login. For SSH, find the IP in the Proxmox UI or with `qm guest cmd VMID network-get-interfaces` once the guest agent starts. From the machine holding the matching private key, forward the browser port to local loopback:

```sh
ssh -o ExitOnForwardFailure=yes -L 127.0.0.1:8092:127.0.0.1:8092 agentpass@VM_IP
```

Inside the VM as `agentpass`, **not** under `sudo`:

```sh
cloud-init status --wait
git -C ~/agentpass rev-parse HEAD
systemctl --user is-enabled agentpass.service
~/.local/bin/agentpassctl status
curl -fsS http://127.0.0.1:8092/ >/dev/null
```

Expect the requested revision, `enabled`, zero active sessions on a fresh VM and a successful page fetch. If cloud-init reports warnings, check `cloud-init status --long`: some Proxmox versions supply a deprecated `user` field. That warning alone is harmless if status is `done` and `errors` is empty.

## Test without a GPU

1. Optionally prebuild the scratch image with `~/.local/bin/devbox build pi --no-project`. Otherwise the first session may take several minutes to start.
2. Run `~/.local/bin/agentpass-tui`. In **Setup → New preset**, name it `playground`, keep **Scripted demo**, leave HTTPS hosts blank and root disabled, and save. The [dashboard](service.md#terminal-dashboard) is optional at login, so unattended installs and SSH commands don't launch it.
3. With the SSH forward open, choose **Issue key**. Open `http://127.0.0.1:8092/` on the browser machine, enter that same origin and the invitation key, and open the verified link. Choose **Start session** and send `hello`. Expect a reply from real Pi using scripted inference. In console-only mode you can test **Issue key → Invitations → Revoke** without browser access.
4. Close the dashboard with **Q**. The session should still answer. Reopen the dashboard, issue a second invitation and start a second session. Terminate one by ID; only its managed guest should disappear from `~/.local/bin/devbox ls`. End the other before testing reboot.
5. Reboot the VM when it's safe to invalidate all sessions. **Before logging in**, check from the Proxmox node (replace `VMID`):

   ```sh
   qm guest exec VMID -- /usr/bin/curl -fsS --max-time 5 -o /dev/null http://127.0.0.1:8092/
   ```

   Wait for the guest agent and service to come up; expect `exitcode` 0. Reconnect and check `~/.local/bin/agentpassctl presets`: the preset should persist, but old invitation and session links should no longer work.

## Connect inference and share

Leave Basalt and the [authenticated launcher](../README.md#use-a-desktop-bridge) on the GPU PC. Use a trusted HTTPS origin or a protected tunnel terminating on VM loopback. In [Setup](service.md#set-up-workspaces), add the bridge and create a preset with the exact launcher model ID. Leave HTTPS hosts blank: inference doesn't need guest internet access. **Check bridge** checks the catalog, not inference. Issue a fresh invitation and try a prompt.

For visiting browsers, configure [HTTPS and the allowed page origin](service.md#systemd-user-service). The installer doesn't configure a proxy, tunnel, firewall opening or CORS override. Never forward the management socket.

## Troubleshooting and removal

- If the installer is interrupted before setting the password, finish it from the Proxmox node with `qm guest passwd VMID agentpass` once the guest agent is available. Do not pass the password as an argument.
- Check `cloud-init status --long` and `sudo tail -n 100 /var/log/cloud-init-output.log` inside the VM. Once cloud-init has finished, retry transient bootstrap failures with `/usr/local/bin/agentpass-bootstrap` as `agentpass`. It reuses existing Git checkouts, so a retry won't fix a wrong ref. If the service is already active, it only checks readiness. A manual retry doesn't rewrite cloud-init's original status; repeat the [first login checks](#first-login) to confirm recovery.
- Check `systemctl --user status agentpass.service` and `journalctl --user -u agentpass.service`. After fixing invalid files or key permissions, start a failed unit with `systemctl --user start agentpass.service`. If it only starts at login, check `loginctl show-user agentpass -p Linger` for `Linger=yes`. See [shutdown and recovery](service.md#shutdown-and-recovery) before removing any stray guest.
- On a host-side failure, the installer leaves any newly created VM and its snippet for inspection instead of deleting disks. For removal, shut down and remove the **identified** VM through Proxmox. Then remove only its `agentpass-VMID.yaml` from the selected Snippets storage. Neither step affects the external GPU bridge.
