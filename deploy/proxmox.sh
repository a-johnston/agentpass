#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Run on a Proxmox VE node, not in the VM. See docs/proxmox.md.
set -euo pipefail

usage() {
    echo 'Agentpass — Proxmox VE VM installer'
    echo 'Usage: bash deploy/proxmox.sh [OPTIONS]'
    echo 'Starts a loopback-only service inside the VM. Run agentpass-tui there to set up workspaces.'
    echo
    echo 'Choose console password or SSH access interactively, or select one with:'
    echo '  --password             Prompt for a console-only password during setup'
    echo '  --ssh-key FILE         Use an existing OpenSSH public key'
    echo '  --generate-ssh-key     Save a new keypair under /root/.ssh/agentpass-VMID/'
    echo '  --vmid ID              VM ID (default: next free ID)'
    echo '  --storage NAME         VM disk storage (default: local-lvm)'
    echo '  --snippets NAME        Snippets-enabled storage (default: local)'
    echo '  --bridge NAME          Network bridge with DHCP (default: vmbr0)'
    echo '  --cores N              CPU cores (default: 4)'
    echo '  --memory N             RAM in MiB (default: 8192, minimum: 4096)'
    echo '  --disk N               Disk size in GiB (default: 32, minimum: 16)'
    echo '  --agentpass-ref REF    Published Agentpass branch/tag/commit (default: main)'
    echo '  --yes                  Skip confirmation (for non-interactive installs)'
    echo '  -h, --help             Show this help'
}

die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
step() { printf '\n==> %s\n' "$*"; }
has_terminal() { [[ -t 0 ]]; }
key_directory() { printf '/root/.ssh/agentpass-%s\n' "$1"; }

public_key() {
    # Proxmox interpolates the line into YAML. Strip comments and reject private keys.
    awk '
        NF {
            if (++n != 1 || $1 !~ /^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)$/ ||
                $2 !~ /^[a-zA-Z0-9+\/=]+$/) exit 1
            print $1, $2
        }
        END { if (n != 1) exit 1 }
    ' > "$1" || die 'Expected one OpenSSH public key.'
    ssh-keygen -l -f "$1" >/dev/null || die 'Invalid SSH public key.'
}

set_console_password() {
    local deadline=$((SECONDS + 600))
    step 'Waiting for the guest agent (first-boot package installation can take several minutes)'
    until qm guest cmd "$1" ping >/dev/null 2>&1; do
        ((SECONDS < deadline)) || die "Guest agent did not respond. When ready, run: qm guest passwd $1 agentpass"
        sleep 2
    done
    step 'Set the agentpass console password (input is hidden; SSH password login remains off)'
    qm guest passwd "$1" agentpass || die "Password not set. Retry with: qm guest passwd $1 agentpass"
}

cleanup() {
    local status=$1
    rm -rf -- "$2"
    if ((status)) && [[ -n ${3:-} ]]; then
        printf 'VM %s remains for inspection; see docs/proxmox.md.\n' "$3" >&2
    fi
    exit "$status"
}

require_proxmox() {
    [[ $EUID == 0 ]] || die 'Run as root on the Proxmox VE node.'
    [[ $(uname -m) == x86_64 ]] || die 'This installer uses an amd64 VM image.'
    for cmd in pveversion qm pvesh pvesm ip curl ssh-keygen sha512sum; do
        command -v "$cmd" >/dev/null || die "Required command not found: $cmd"
    done
}

active_storage() {
    pvesm status --enabled 1 --content "$2" |
        awk -v storage="$1" '$1 == storage && $3 == "active" { found=1 } END { exit !found }'
}

cloud_config() {
    cat <<'CLOUD'
#cloud-config
ssh_pwauth: false
package_update: true
packages:
  - ca-certificates
  - curl
  - dbus-user-session
  - fuse-overlayfs
  - git
  - pipx
  - podman
  - qemu-guest-agent
  - slirp4netns
  - tmux
  - uidmap
  - xz-utils
write_files:
  - path: /etc/motd.d/50-agentpass
    permissions: '0644'
    content: |
      Agentpass runner — log in as agentpass, not root.
      First boot: cloud-init status --wait
      Setup and administration: ~/.local/bin/agentpass-tui
      Service status: ~/.local/bin/agentpassctl status
  - path: /usr/local/bin/agentpass-bootstrap
    permissions: '0755'
    content: |
      #!/usr/bin/env bash
      set -euo pipefail
      umask 077
CLOUD
    printf '      agentpass_ref=%q\n' "$1"
    cat <<'CLOUD'
      # Pinned for Devbox's loopback-only --network none.
      devbox_ref=1a947a4bd47c765ea801104eacaee5c6af3f430e
      node_release=v24.24.0
      node_sha=e18f625c59096773a08eabc889e41a9b44a265478ca3ad36441b66f8216dde17
      export PATH="$HOME/.local/bin:$PATH"
      export XDG_RUNTIME_DIR="/run/user/$EUID"
      export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
      [[ $EUID != 0 ]] || { echo 'Run this as agentpass, not root.' >&2; exit 1; }

      service_error() {
          echo 'Agentpass not ready. Check: journalctl --user -u agentpass.service' >&2
          exit 1
      }

      wait_for_service() {
          # Type=exec only waits for execve, not the private socket or the bundled page.
          local deadline=$((SECONDS + 30))
          until timeout 5 "$HOME/.local/bin/agentpassctl" status >/dev/null 2>&1 &&
              curl --noproxy '*' -fs --max-time 3 http://127.0.0.1:8092/ >/dev/null &&
              systemctl --user is-active --quiet agentpass.service; do
              if ((SECONDS >= deadline)) || systemctl --user is-failed --quiet agentpass.service; then
                  service_error
              fi
              sleep 1
          done
          echo 'Agentpass ready. Run ~/.local/bin/agentpass-tui as agentpass to set up workspaces.'
      }

      # A failed bus connection isn't evidence that the checkout is idle and safe to rebuild.
      state=$(systemctl --user show --property=ActiveState --value agentpass.service) || service_error
      if [[ $state != inactive && $state != failed ]]; then
          wait_for_service
          exit 0
      fi

      work=$(mktemp -d "$HOME/.agentpass-bootstrap.XXXXXX")
      trap 'rm -rf -- "$work"' EXIT
      mkdir -p "$HOME/.local/bin" "$HOME/.local/opt"
      node_dir="node-$node_release-linux-x64"
      node_home="$HOME/.local/opt/$node_dir"
      if [[ ! -x $node_home/bin/node ]]; then
          curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 \
              "https://nodejs.org/dist/$node_release/$node_dir.tar.xz" -o "$work/node.tar.xz"
          printf '%s  %s\n' "$node_sha" "$work/node.tar.xz" | sha256sum --check --status
          tar -xJf "$work/node.tar.xz" -C "$work"
          mv -T -- "$work/$node_dir" "$node_home"
      fi
      ln -sfn "$node_home/bin/node" "$node_home/bin/npm" "$HOME/.local/bin/"
      pipx install 'uv==0.13.15'

      checkout() {
          local name=$1 ref=$2 dest="$HOME/$1"
          if [[ ! -e $dest ]]; then
              git init --quiet "$work/$name"
              git -C "$work/$name" remote add origin "https://github.com/a-johnston/$name.git"
              git -C "$work/$name" fetch --depth 1 origin "$ref"
              git -C "$work/$name" checkout --detach FETCH_HEAD
              mv -T -- "$work/$name" "$dest"
          fi
          git -C "$dest" rev-parse HEAD
      }

      checkout devbox "$devbox_ref"
      uv sync --project "$HOME/devbox" --locked --no-dev --python /usr/bin/python3
      ln -sfn "$HOME/devbox/.venv/bin/devbox" "$HOME/.local/bin/devbox"
      checkout agentpass "$agentpass_ref"
      cd "$HOME/agentpass"
      uv sync --locked --no-dev --python /usr/bin/python3
      if [[ ! -f deploy/agentpass.service || ! -x .venv/bin/agentpass-tui ||
            ! -x .venv/bin/agentpassctl || ! -x .venv/bin/agentpassd ]]; then
          echo 'Missing Agentpass service or dashboard. Check the published --agentpass-ref.' >&2
          exit 1
      fi
      npm ci --ignore-scripts
      npm run build
      engine=$(podman info --format '{{.Host.Security.Rootless}} {{.Host.CgroupManager}}')
      if [[ $engine != 'true systemd' ]]; then
          echo "Expected rootless Podman with the systemd cgroup manager; got: $engine" >&2
          exit 1
      fi
      devbox ls --json
      ln -sfn "$PWD/.venv/bin/agentpassctl" "$PWD/.venv/bin/agentpass-tui" "$HOME/.local/bin/"
      systemctl --user enable --now "$PWD/deploy/agentpass.service" || service_error
      wait_for_service
runcmd:
  - |
    set -eu
    systemctl start qemu-guest-agent.service
    loginctl enable-linger agentpass
    uid=$(id -u agentpass)
    # An SSH login during package installation can start the user manager before dbus.socket exists.
    systemctl restart "user@$uid.service"
    test -S "/run/user/$uid/bus"
    runuser --login --command /usr/local/bin/agentpass-bootstrap agentpass
CLOUD
}

main() (
    local vmid='' storage=local-lvm snippets=local bridge=vmbr0 cores=4 memory=8192 disk=32
    local auth='' ssh_key='' pasted='' key_dir='' ref=main yes=0 arg answer vendor snippet tmp volume
    local -a ssh_options=()
    local image=debian-13-generic-amd64.qcow2 url=https://cloud.debian.org/images/cloud/trixie/latest
    while (($#)); do
        arg=$1
        shift
        case $arg in
            -h|--help) usage; return ;;
            --yes) yes=1; continue ;;
            --password|--generate-ssh-key)
                [[ -z $auth ]] || die 'Select only one login method.'
                auth=${arg#--}
                continue
                ;;
        esac
        (($#)) && [[ -n $1 && $1 != --* ]] || die "Missing value for $arg (see --help)."
        case $arg in
            --vmid) vmid=$1 ;;
            --storage) storage=$1 ;;
            --snippets) snippets=$1 ;;
            --bridge) bridge=$1 ;;
            --cores) cores=$1 ;;
            --memory) memory=$1 ;;
            --disk) disk=$1 ;;
            --ssh-key)
                [[ -z $auth ]] || die 'Select only one login method.'
                auth=ssh-key ssh_key=$1
                ;;
            --agentpass-ref) ref=$1 ;;
            *) die "Unknown option: $arg (see --help)." ;;
        esac
        shift
    done

    [[ $ref =~ ^[a-zA-Z0-9][a-zA-Z0-9._/-]*$ ]] || die 'Invalid Agentpass git ref.'
    for arg in "$storage" "$snippets" "$bridge"; do
        [[ $arg =~ ^[a-zA-Z][a-zA-Z0-9_.-]*$ ]] || die "Invalid storage or bridge name: $arg"
    done
    for arg in "$cores" "$memory" "$disk"; do
        [[ $arg =~ ^[1-9][0-9]{0,8}$ ]] || die 'CPU, memory and disk must be positive integers.'
    done
    ((memory >= 4096 && disk >= 16)) || die 'Use at least 4096 MiB RAM and a 16 GiB disk.'
    require_proxmox
    if [[ -n $vmid ]]; then
        [[ $vmid =~ ^[1-9][0-9]{2,8}$ ]] || die 'Invalid Proxmox VM ID.'
        pvesh get /cluster/nextid --vmid "$vmid" >/dev/null || die "VM ID $vmid is not available."
    else
        vmid=$(pvesh get /cluster/nextid)
        [[ $vmid =~ ^[1-9][0-9]{2,8}$ ]] || die 'Could not allocate a VM ID.'
    fi
    ip link show dev "$bridge" >/dev/null || die "No network interface $bridge on this node."
    active_storage "$storage" images || die "Storage '$storage' must be active and allow Disk image content."
    active_storage "$snippets" snippets || die "Storage '$snippets' must be active and allow Snippets content."
    vendor="$snippets:snippets/agentpass-$vmid.yaml"
    snippet=$(pvesm path "$vendor")
    [[ $snippet == /* && ! -e $snippet && ! -L $snippet ]] || die "Snippet path unavailable: $snippet"

    tmp=$(mktemp -d)
    trap 'cleanup "$?" "$tmp"' EXIT
    if [[ -z $auth ]]; then
        has_terminal || die 'For unattended setup, select --ssh-key FILE or --generate-ssh-key and pass --yes.'
        printf '%s\n' '1) Console password (no SSH login)' '2) Load an SSH public key file' \
            '3) Paste an SSH public key' '4) Generate an SSH keypair on this node'
        read -r -p 'How will you log in as agentpass? [1] ' answer || return 0
        case $answer in
            ''|1) auth=password ;;
            2) auth=ssh-key; read -r -p 'Public key file: ' ssh_key || return 0 ;;
            3) auth='paste'; read -r -p 'OpenSSH public key: ' pasted || return 0 ;;
            4) auth=generate-ssh-key ;;
            *) die 'Choose a login method from 1 to 4.' ;;
        esac
    fi
    case $auth in
        password)
            has_terminal || die 'Console password setup needs an interactive terminal.'
            ;;
        ssh-key)
            [[ -f $ssh_key && -r $ssh_key ]] || die 'Supply a readable SSH public key file.'
            public_key "$tmp/operator.pub" < "$ssh_key"
            ssh_options=(--sshkeys "$tmp/operator.pub")
            ;;
        paste)
            public_key "$tmp/operator.pub" <<< "$pasted"
            ssh_options=(--sshkeys "$tmp/operator.pub")
            ;;
        generate-ssh-key)
            key_dir=$(key_directory "$vmid")
            [[ ! -e $key_dir && ! -L $key_dir ]] || die "Key directory already exists: $key_dir"
            ;;
    esac

    step "Agentpass VM $vmid (Debian 13): $cores cores, $memory MiB RAM, $disk GiB disk on $storage"
    printf 'Network: %s (DHCP) | Cloud-init: %s | Agentpass: %s\n' "$bridge" "$vendor" "$ref"
    printf 'Guest service: starts at VM boot on 127.0.0.1:8092. Proxmox VM autostart stays off.\n'
    if [[ $auth == password ]]; then
        printf 'Login: console password (set once the VM boots)\n'
    elif [[ -n $key_dir ]]; then
        printf 'Login: generate an SSH private key without a passphrase at %s/id_ed25519\n' "$key_dir"
    else
        printf 'Login: supplied SSH public key\n'
    fi
    if ((!yes)); then
        has_terminal || die 'Confirmation needs a terminal; pass --yes to proceed unattended.'
        read -r -p 'Create and start this VM? [y/N] ' answer || return 0
        case $answer in y|Y|yes|YES) ;; *) return 0 ;; esac
    fi

    step 'Downloading and checking the Debian cloud image'
    curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 "$url/SHA512SUMS" -o "$tmp/SHA512SUMS"
    curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 "$url/$image" -o "$tmp/$image"
    (cd "$tmp"; awk -v image="$image" '$2 == image { print }' SHA512SUMS | sha512sum --check --strict)

    step 'Creating the VM and attaching cloud-init'
    qm create "$vmid" --name "agentpass-$vmid" --ostype l26 --cores "$cores" --memory "$memory" \
        --scsihw virtio-scsi-single --net0 "virtio,bridge=$bridge,firewall=1" --agent 1 \
        --serial0 socket --vga serial0 --onboot 0
    trap 'cleanup "$?" "$tmp" "$vmid"' EXIT
    mkdir -p -- "$(dirname -- "$snippet")"
    (set -o noclobber; cloud_config "$ref" > "$snippet")
    qm importdisk "$vmid" "$tmp/$image" "$storage"
    volume=$(qm config "$vmid" | awk '$1 == "unused0:" { sub(/,.*/, "", $2); print $2 }')
    [[ $volume == "$storage:"* ]] || die 'Could not identify the imported boot disk.'
    if [[ -n $key_dir ]]; then
        (
            umask 077
            mkdir -p -- "$(dirname -- "$key_dir")"
            mkdir -- "$key_dir"
            ssh-keygen -q -t ed25519 -N '' -C "agentpass-$vmid" -f "$key_dir/id_ed25519"
        )
        printf 'SSH private key saved to %s/id_ed25519 (not printed or copied into the VM).\n' "$key_dir"
        public_key "$tmp/operator.pub" < "$key_dir/id_ed25519.pub"
        ssh_options=(--sshkeys "$tmp/operator.pub")
    fi
    qm set "$vmid" --scsi0 "$volume" --ide2 "$storage:cloudinit" --boot order=scsi0 \
        --ciuser agentpass "${ssh_options[@]}" --ipconfig0 ip=dhcp --cicustom "vendor=$vendor"
    qm resize "$vmid" scsi0 "${disk}G"
    qm start "$vmid"
    if [[ $auth == password ]]; then
        set_console_password "$vmid"
    fi

    step "VM $vmid started. Guest installation continues on first boot."
    if [[ $auth == password ]]; then
        printf 'Open the Proxmox VM console (or run qm terminal %s) and log in as agentpass.\n' "$vmid"
    else
        printf 'Find the VM IP with: qm guest cmd %s network-get-interfaces\n' "$vmid"
        printf 'Log in with SSH as agentpass.\n'
    fi
    printf '%s\n' 'Inside the VM, wait for installation: cloud-init status --wait' \
        'Check the service: ~/.local/bin/agentpassctl status' \
        'Set up workspaces: ~/.local/bin/agentpass-tui' \
        'See docs/proxmox.md for browser access and recovery.'
)

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    main "$@"
fi
