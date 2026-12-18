"""Scriptable local operator client. Only issuance prints an invitation credential."""

import argparse
import asyncio
import json
from dataclasses import asdict

from .control import Client, ControlError


def main(argv=None):
    parser = argparse.ArgumentParser(description="Manage Agentpass as the service user. Output is JSON.")
    actions = parser.add_subparsers(dest="command", required=True)
    client = Client()
    for command, operation, help_text, argument in (
        ("status", client.capacity, "Show active sessions and provisioning limits", None),
        ("presets", client.presets, "List accepted presets", None),
        ("configuration", client.configuration, "Show accepted presets and named bridges", None),
        ("validate", client.validate, "Preview the on-disk configuration without applying it", None),
        ("reload", client.reload, "Validate and apply settings for future invitations", None),
        ("check-bridge", client.check_bridge, "Check a preset against its bridge catalog", "name"),
        ("issue", client.issue, "Issue a private invitation from a preset", "name"),
        ("issue-instance", client.issue_instance, "Share an existing Devbox", "instance"),
        ("invitations", client.list_invitations, "List pending invitations", None),
        ("sessions", client.list_sessions, "List claimed sessions", None),
        ("inspect", client.inspect, "Inspect issued settings and drift", "record_id"),
        ("revoke", client.revoke, "Withdraw a pending invitation", "record_id"),
        ("terminate", client.terminate, "End access and close a session", "record_id"),
    ):
        action = actions.add_parser(command, help=help_text)
        if argument:
            action.add_argument(argument)
        action.set_defaults(operation=operation, argument=argument)
    args = parser.parse_args(argv)
    params = {args.argument: getattr(args, args.argument)} if args.argument else {}
    try:
        result = asyncio.run(args.operation(**params))
    except ControlError as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    if result is not None:
        print(json.dumps(result, default=asdict, indent=2))
