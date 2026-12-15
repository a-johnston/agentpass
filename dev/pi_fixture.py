"""Convenience launcher for the local, on-demand offline Pi presets."""

import argparse
from pathlib import Path

from agentpass.cli import serve
from agentpass.presets import load

PRESETS = Path(__file__).with_name("presets.toml")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retain-files", action="store_true", help="Keep Inbox and Outbox after removal")
    preset = load("reports" if parser.parse_args().retain_files else "playground", PRESETS)
    serve(preset, 8092, "http://127.0.0.1:8092/", "http://127.0.0.1:8092")
