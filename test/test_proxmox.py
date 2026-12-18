"""Exercise the host installer without root, network access, or a Proxmox node."""

import os
import re
import shutil
import subprocess
from pathlib import Path
from textwrap import dedent

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy/proxmox.sh"
# Public fixture only, including a comment that would have YAML meaning if passed through.
PUBLIC_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOsuIuuJNXEGHe4NdvJImlPaNtjkgLnuNTlJG2S+dRA9"
HOST = r"""
source "$1"
shift
require_proxmox() { :; }
has_terminal() { [[ $FAKE_TTY == yes ]]; }
key_directory() { printf '%s/keys/agentpass-%s\n' "$FAKE_NODE" "$1"; }
ip() { [[ $* == 'link show dev vmbr1' ]]; }
pvesh() {
    [[ $* == 'get /cluster/nextid' ]] && echo 420
}
pvesm() {
    case $* in
        'status --enabled 1 --content images') echo 'data lvmthin active' ;;
        'status --enabled 1 --content snippets')
            [[ $MODE != missing-snippets ]] && echo 'files dir active' || :
            ;;
        'path files:snippets/agentpass-420.yaml') printf '%s\n' "$FAKE_NODE/agentpass-420.yaml" ;;
        *) return 1 ;;
    esac
}
curl() {
    case ${*: -3:1} in
        */SHA512SUMS)
            if [[ $MODE == bad-image ]]; then
                printf '%0128d  %s\n' 0 debian-13-generic-amd64.qcow2 > "${*: -1}"
            else
                printf image | sha512sum | awk '{print $1 "  debian-13-generic-amd64.qcow2"}' > "${*: -1}"
            fi
            ;;
        */debian-13-generic-amd64.qcow2) printf image > "${*: -1}" ;;
        *) return 1 ;;
    esac
}
qm() {
    printf '%s\n' "$*" >> "$FAKE_NODE/qm.log"
    case $1 in
        config) echo 'unused0: data:vm-420-disk-0' ;;
        set)
            while (($#)); do
                if [[ $1 == --sshkeys ]]; then
                    cp -- "$2" "$FAKE_NODE/operator-used.pub"
                    break
                fi
                shift
            done
            ;;
        start) [[ $MODE != boot-fails ]] ;;
        guest)
            case $* in
                'guest cmd 420 ping')
                    if [[ $MODE == agent-timeout ]]; then
                        SECONDS=$((SECONDS + 601))
                        return 1
                    fi
                    ;;
                'guest passwd 420 agentpass') [[ $MODE != password-fails ]] ;;
                *) return 1 ;;
            esac
            ;;
    esac
}
main "$@"
"""


@pytest.fixture
def run_installer(tmp_path):
    if not all(shutil.which(tool) for tool in ("bash", "sha512sum", "ssh-keygen")):
        pytest.skip("Installer tests require Bash, coreutils and OpenSSH")
    key = tmp_path / "operator.pub"
    key.write_text(f"{PUBLIC_KEY} test: operator # comment\n")

    def run(*args, mode="normal", file_key=True, terminal=False, replies=None):
        return subprocess.run(
            [
                "bash",
                "-c",
                HOST,
                "proxmox-test",
                SCRIPT,
                *(["--ssh-key", key] if file_key else []),
                "--storage",
                "data",
                "--snippets",
                "files",
                "--bridge",
                "vmbr1",
                *args,
            ],
            env=dict(os.environ, MODE=mode, FAKE_NODE=str(tmp_path), FAKE_TTY="yes" if terminal else "no"),
            **({"input": replies} if replies is not None else {"stdin": subprocess.DEVNULL}),
            capture_output=True,
            text=True,
            check=False,
        )

    return run


def bootstrap_script(config):
    entry = config.split("  - path: /usr/local/bin/agentpass-bootstrap\n", 1)[1]
    return dedent(entry.split("    content: |\n", 1)[1].split("\nruncmd:\n", 1)[0])


def test_installer_creates_one_vm_with_ssh_and_vendor_data(tmp_path, run_installer):
    result = run_installer("--yes", "--agentpass-ref", "deploy/pilot")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "operator-used.pub").read_text() == PUBLIC_KEY + "\n"
    operations = (tmp_path / "qm.log").read_text().splitlines()
    assert [line.split()[0] for line in operations] == [
        "create",
        "importdisk",
        "config",
        "set",
        "resize",
        "start",
    ]
    assert "--cores 4 --memory 8192" in operations[0] and "--onboot 0" in operations[0]
    assert "bridge=vmbr1,firewall=1" in operations[0]
    assert "--ciuser agentpass" in operations[3] and "--ipconfig0 ip=dhcp" in operations[3]
    assert "--cicustom vendor=files:snippets/agentpass-420.yaml" in operations[3]
    assert "--cipassword" not in operations[3]
    assert operations[4:] == ["resize 420 scsi0 32G", "start 420"]

    config = (tmp_path / "agentpass-420.yaml").read_text()
    assert config.startswith("#cloud-config\nssh_pwauth: false\n") and PUBLIC_KEY not in config
    assert "loginctl enable-linger agentpass" in config
    assert 'systemctl restart "user@$uid.service"' in config
    assert "runuser --login --command /usr/local/bin/agentpass-bootstrap agentpass" in config
    assert "agentpass-tui" in result.stdout and "cloud-init status --wait" in result.stdout
    assert "agentpass-tui" in config.split("  - path: /usr/local/bin/agentpass-bootstrap")[0]
    bootstrap = bootstrap_script(config)
    assert "agentpass_ref=deploy/pilot" in bootstrap
    assert "uv sync --locked --no-dev" in bootstrap and "npm run build" in bootstrap
    subprocess.run(["bash", "-n"], input=bootstrap, text=True, check=True)


@pytest.mark.parametrize(
    "mode,args,error",
    [
        ("bad-image", ["--yes"], "FAILED"),
        ("missing-snippets", ["--yes"], "allow Snippets content"),
        ("normal", [], "Confirmation needs a terminal"),
        ("normal", ["--yes", "--agentpass-ref", "main\nmalicious"], "Invalid Agentpass git ref"),
    ],
)
def test_installer_preflight_failure_does_not_touch_vms(tmp_path, run_installer, mode, args, error):
    result = run_installer(*args, mode=mode)
    assert result.returncode and error in result.stdout + result.stderr
    assert not (tmp_path / "qm.log").exists()
    assert not (tmp_path / "agentpass-420.yaml").exists()


@pytest.fixture
def bootstrap(tmp_path, run_installer):
    """Run the generated guest script, with cached checkouts and no access to host services."""
    if os.geteuid() == 0:
        pytest.skip("Guest bootstrap requires an unprivileged account")
    result = run_installer("--yes")
    assert result.returncode == 0, result.stderr
    script = bootstrap_script((tmp_path / "agentpass-420.yaml").read_text())
    node = re.search(r"^node_release=(\S+)$", script, re.M)[1]
    repo = tmp_path / "agentpass"
    (repo / "deploy").mkdir(parents=True)
    shutil.copy(SCRIPT.with_name("agentpass.service"), repo / "deploy")
    # Only the utilities below are real. Never contact the user's systemd, Podman, or network.
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("mktemp", "rm", "mkdir", "ln", "timeout"):
        (tools / name).symlink_to(shutil.which(name))
    stub = tools / "stub"
    stub.write_text("""#!/bin/bash
set -eu
name=${0##*/}
echo "$name $*" >> "$HOME/log"
case "$name $*" in
    'git '*|'pipx '*|'uv '*|'npm '*|'devbox ls --json') ;;
    'podman info '*) echo 'true systemd' ;;
    "systemctl --user enable --now $HOME/agentpass/deploy/agentpass.service")
        [[ $MODE != enable-fails ]] && : > "$HOME/started" ;;
    'systemctl --user show --property=ActiveState --value agentpass.service')
        [[ $XDG_RUNTIME_DIR == /run/user/$EUID && $DBUS_SESSION_BUS_ADDRESS == unix:path=$XDG_RUNTIME_DIR/bus ]]
        [[ $MODE != no-bus ]] || exit 1
        if [[ -f $HOME/started ]]; then echo active; else echo inactive; fi ;;
    'systemctl --user is-active --quiet agentpass.service')
        [[ $MODE != no-bus && -f $HOME/started ]] ;;
    'systemctl --user is-failed --quiet agentpass.service') exit 1 ;;
    'agentpassctl status')
        [[ -f $HOME/started && $MODE != socket-fails ]] || exit 1
        if [[ ! -f $HOME/polled ]]; then : > "$HOME/polled"; exit 1; fi ;;
    'curl '*http://127.0.0.1:8092/) [[ $MODE != page-fails ]] ;;
    *) exit 1 ;;
esac
""")
    stub.chmod(0o755)
    for path in (
        *(tools / name for name in ("git", "pipx", "uv", "podman", "systemctl", "curl")),
        *(tmp_path / f".local/opt/node-{node}-linux-x64/bin/{name}" for name in ("node", "npm")),
        tmp_path / "devbox/.venv/bin/devbox",
        *(repo / ".venv/bin" / name for name in ("agentpassd", "agentpassctl", "agentpass-tui")),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(stub)

    def run(mode="normal"):
        return subprocess.run(
            [shutil.which("bash"), "-c", "sleep() { SECONDS=$((SECONDS + 15)); }\n" + script],
            cwd=tmp_path,
            env=dict(HOME=str(tmp_path), PATH=str(tools), MODE=mode),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )

    return run


def test_guest_starts_service_without_seeding_or_interactive_setup(tmp_path, bootstrap):
    for _ in range(2):  # A retry must not rebuild or restart a running service.
        result = bootstrap()
        assert result.returncode == 0, result.stderr
        assert "agentpass-tui" in result.stdout
    log = (tmp_path / "log").read_text()
    assert "npm ci --ignore-scripts" in log.splitlines()
    assert log.index("npm run build") < log.index("devbox ls") < log.index("systemctl --user enable")
    assert log.count("systemctl --user enable") == log.count("npm run build") == 1
    assert log.count("agentpassctl status") >= 3 and "http://127.0.0.1:8092/" in log
    assert not any(line.startswith(("agentpass-tui ", "agentpassctl issue")) for line in log.splitlines())
    assert not (tmp_path / ".config/agentpass/presets.toml").exists()
    for name in ("agentpassctl", "agentpass-tui"):
        assert (tmp_path / ".local/bin" / name).is_symlink()


def test_guest_does_not_rebuild_if_service_state_is_unknown(tmp_path, bootstrap):
    assert bootstrap().returncode == 0
    result = bootstrap("no-bus")
    assert result.returncode != 0
    assert (tmp_path / "log").read_text().count("npm run build") == 1


@pytest.mark.parametrize("missing", ["deploy/agentpass.service", ".venv/bin/agentpass-tui"])
def test_guest_requires_published_service_and_dashboard(tmp_path, bootstrap, missing):
    (tmp_path / "agentpass" / missing).unlink()
    result = bootstrap()
    assert result.returncode != 0 and "--agentpass-ref" in result.stderr
    assert not (tmp_path / "started").exists()


@pytest.mark.parametrize("mode", ["enable-fails", "socket-fails", "page-fails"])
def test_guest_reports_service_failure(bootstrap, mode):
    result = bootstrap(mode)
    assert result.returncode != 0 and "journalctl --user" in result.stderr
    assert "agentpass-tui" not in result.stdout
    assert bootstrap().returncode == 0


def test_installer_does_not_automatically_delete_failed_vm(tmp_path, run_installer):
    result = run_installer("--yes", mode="boot-fails")
    assert result.returncode and "VM 420 remains for inspection" in result.stderr
    assert (tmp_path / "agentpass-420.yaml").is_file()
    assert (tmp_path / "qm.log").read_text().splitlines()[-1] == "start 420"


def test_default_console_password_is_set_after_vm_starts(tmp_path, run_installer):
    result = run_installer(file_key=False, terminal=True, replies="\ny\n")
    assert result.returncode == 0, result.stderr
    operations = (tmp_path / "qm.log").read_text().splitlines()
    assert operations[-3:] == ["start 420", "guest cmd 420 ping", "guest passwd 420 agentpass"]
    assert "--cipassword" not in operations[3] and "--sshkeys" not in operations[3]
    assert "Open the Proxmox VM console" in result.stdout
    assert "agentpass-tui" in result.stdout and "127.0.0.1:8092" in result.stdout


@pytest.mark.parametrize("failure", ["agent-timeout", "password-fails"])
def test_console_password_failure_offers_recovery(tmp_path, run_installer, failure):
    result = run_installer("--password", "--yes", file_key=False, terminal=True, mode=failure)
    assert result.returncode and "qm guest passwd 420 agentpass" in result.stderr
    assert "remains for inspection" in result.stderr
    assert (tmp_path / "agentpass-420.yaml").is_file()


def test_pasted_public_key_is_installed(tmp_path, run_installer):
    result = run_installer("--yes", file_key=False, terminal=True, replies=f"3\n{PUBLIC_KEY} a: b\n")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "operator-used.pub").read_text() == PUBLIC_KEY + "\n"


def test_generated_private_key_stays_on_host(tmp_path, run_installer):
    result = run_installer("--generate-ssh-key", "--yes", file_key=False)
    assert result.returncode == 0, result.stderr
    keydir = tmp_path / "keys/agentpass-420"
    private = keydir / "id_ed25519"
    assert keydir.stat().st_mode & 0o777 == 0o700 and private.stat().st_mode & 0o777 == 0o600
    expected = subprocess.check_output(["ssh-keygen", "-y", "-f", private], text=True).split()[:2]
    assert (tmp_path / "operator-used.pub").read_text().split() == expected
    assert f"SSH private key saved to {private}" in result.stdout
    assert "BEGIN OPENSSH PRIVATE KEY" not in result.stdout + (tmp_path / "agentpass-420.yaml").read_text()


@pytest.mark.parametrize(
    "args, file_key, error",
    [
        (["--yes"], False, "For unattended setup"),
        (["--yes", "--password"], False, "needs an interactive terminal"),
        (["--yes", "--password"], True, "Select only one login method"),
    ],
)
def test_auth_preflight_rejects_missing_or_conflicting_choices(
    tmp_path, run_installer, args, file_key, error
):
    result = run_installer(*args, file_key=file_key)
    assert result.returncode and error in result.stderr
    assert not (tmp_path / "qm.log").exists()
