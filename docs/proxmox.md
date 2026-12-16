# Install Agentpass on Proxmox VE

[`deploy/proxmox.sh`](../deploy/proxmox.sh) creates one Debian 13 amd64 VM for Agentpass and rootless Podman/Devbox. Run it as root **on a Proxmox VE node**. Use a VM rather than nesting Podman in an LXC: Devbox containers share the runner's kernel, not the Proxmox node's kernel. This is still a [development preview for trusted guests](../README.md#agentpass), not a public sandbox.

## Create the runner VM

1. Choose active storage with **Disk image** content (default `local-lvm`) and storage with **Snippets** content (default `local`). If needed, enable **Snippets** for the selected storage in **Datacenter → Storage** without removing its existing content types. The cloud-init snippet must remain available to the VM, including on any migration destination.
2. Choose a Proxmox bridge with DHCP and outbound access for setup (default `vmbr0`). The node downloads the Debian cloud image and checks it against Debian's HTTPS checksum manifest. The VM needs outbound access for Debian packages and dependencies, GitHub, and container registries. Building the default Devbox image also needs Ubuntu's APT mirrors (HTTP as configured by the image). Put the runner on a network appropriate for a test workload; don't expose Proxmox management to it.
3. Copy the reviewed script to the node and run it in a Proxmox shell:

   ```sh
   bash ./proxmox.sh
   ```

   Choose how to log in as `agentpass`:

   - **Console password (default):** After starting the VM, the installer waits for the QEMU guest agent, then uses Proxmox's hidden password prompt. Log in through the VM console. The password isn't put in cloud-init or on a command line, and SSH password login stays disabled. Use `--password` to select this mode explicitly; it requires a terminal.
   - **Existing SSH key:** Give the installer a public key file or paste one OpenSSH public key. `--ssh-key /root/operator.pub` selects the file without prompting. Never paste or upload your private key for this option.
   - **Generate an SSH keypair:** The installer saves an Ed25519 keypair at `/root/.ssh/agentpass-VMID/id_ed25519` and `.pub`. The private key has no passphrase, is readable only by root, and is never printed or copied to the VM. Use `--generate-ssh-key` to select this option without prompting.

   The installer prints the plan and asks for confirmation. Defaults: next free VM ID, 4 vCPUs, 8 GiB RAM, 32 GiB disk. `--yes` skips confirmation, not the password prompt. Unattended installs need `--yes` and an explicit SSH key option. Run `bash ./proxmox.sh --help` for storage, bridge, and sizing options.

   `--agentpass-ref` selects a published branch, tag, or commit (default `main`); pin a commit for a repeatable app checkout. The script does not copy uncommitted changes. Devbox is pinned to the revision supporting loopback-only guests. The bundled frontend and both locked Python environments are built under the non-root `agentpass` account. The VM does not autostart with Proxmox, and the installer does not start Agentpass or issue invitations.

## Verify locally before connecting the GPU PC

Log in as `agentpass` through the Proxmox VM console (`qm terminal VMID` from the node also works). If you set up SSH access instead, find the IP in the Proxmox UI or with `qm guest cmd VMID network-get-interfaces`. You can forward Agentpass's loopback port over SSH to your browser machine:

```sh
ssh -L 127.0.0.1:8092:127.0.0.1:8092 agentpass@VM_IP
```

Inside the VM:

```sh
cloud-init status --wait
cd ~/agentpass
# Optional: prepare the Pi image now so the first guest need not wait for a build.
devbox build pi --no-project
uv run --locked --no-dev agentpass --preset playground --config dev/presets.toml
```

If `cloud-init status --wait` exits with warnings, check `cloud-init status --long`: some Proxmox versions supply a deprecated `user` field. That warning alone is harmless if status is `done` and `errors` is empty.

With the SSH forward open, use the printed loopback link in your local browser. In console-only mode, use `curl -fsS http://127.0.0.1:8092/ >/dev/null` inside the VM to check the page, or configure the HTTPS access described below for a browser test. Redeem the invitation and send `hello`: this uses real Pi in an offline scratch container with scripted inference. Ctrl+C ends the invitation and removes the managed container. Use `tmux` if you want the foreground launch to outlive your login. Do not run Agentpass or Devbox under `sudo`.

## Connect inference and share

Leave Basalt and `llm-launcher --bridge` on the GPU PC. Follow [Use a desktop bridge](../README.md#use-a-desktop-bridge): forward the authenticated bridge over a protected connection to the runner, keep its key in a private file owned by `agentpass`, and select `network = "none"` for the scratch guest. The initial smoke needs none of these credentials. For visiting browsers, follow [Share through a static site](../README.md#share-through-a-static-site) with a trusted HTTPS reverse proxy; no proxy, tunnel, firewall rule opening a port, or CORS override is installed here.

## Troubleshooting and removal

- If the installer is interrupted before setting the password, finish it from the Proxmox node with `qm guest passwd VMID agentpass` once the guest agent is available. Do not pass the password as an argument.
- A started VM is not necessarily a completed install. Check `cloud-init status --long` and `sudo tail -n 100 /var/log/cloud-init-output.log` inside the VM. After correcting a transient download/install error, rerun `/usr/local/bin/agentpass-bootstrap` as `agentpass`. It doesn't replace existing Git checkouts. If first boot never started successfully, inspect the Proxmox task log and VM console.
- On a host-side failure, the installer leaves any newly created VM and its snippet for inspection instead of deleting disks. For removal, shut down and remove the **identified** VM through Proxmox. Then remove only its `agentpass-VMID.yaml` from the selected Snippets storage. Neither step affects the external GPU bridge.
