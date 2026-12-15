import json
import sys
from unittest.mock import Mock

import pytest

from dev import pi_fixture


@pytest.mark.parametrize("retain_files", [False, True])
@pytest.mark.parametrize("policy", [{}, {"network": "default"}])
def test_unconfirmed_network_aborts_before_model_or_invitation(monkeypatch, policy, retain_files):
    commands = Mock()
    commands.check_output.return_value = json.dumps({"id": "devbox-blue", **policy}).encode()
    monkeypatch.setattr(pi_fixture, "subprocess", commands)

    with pytest.raises(RuntimeError, match="loopback-only"), pi_fixture.scratch_pi(retain_files=retain_files):
        pytest.fail("A networked instance must never be shared")

    commands.check_output.assert_called_once()
    (argv,) = commands.check_output.call_args.args
    assert argv[:3] == ["devbox", "new", "pi"]
    assert argv[argv.index("--network") + 1] == "none"
    assert ("--retain-files" in argv) is retain_files
    commands.Popen.assert_not_called()
    commands.run.assert_called_once_with(["devbox", "rm", "devbox-blue"], check=True, stdout=sys.stderr)
