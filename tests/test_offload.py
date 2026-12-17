import shlex
import subprocess
from unittest.mock import Mock

import pytest
from instabox import InstaboxError

from hermes_instabox import guard, provider
from hermes_instabox.streams import Streams


def test_ssh_argv_and_certificate_rotation(tmp_path):
    client = Mock()
    client.issue_certificate.return_value = {
        "machineId": "m_one", "username": "m_one", "host": "test.example", "port": 2222,
        "certificate": "test-cert", "hostTrust": {"type": "ca", "publicKey": "test-ca"},
    }
    stub = tmp_path / "ssh"
    stub.write_text('#!/bin/sh\nfor arg do :; done\nprintf %s "$arg"\n')
    stub.chmod(0o700)
    stream = Streams(client, "m_one")
    stream.ssh = str(stub)
    try:
        args = ["bash", "-c", "printf '%s' \"$1\"", "--", "a b; $(false)"]
        assert subprocess.check_output(stream.exec_prefix() + args).decode() == shlex.join(args)
        assert stream.hosts.read_text() == "@cert-authority [test.example]:2222 test-ca\n"
        stream.exec_prefix()
        assert client.issue_certificate.call_count == 1
        stream.refresh_at = 0
        client.issue_certificate.return_value["machineId"] = "other"
        with pytest.raises(InstaboxError):
            stream.exec_prefix()
    finally:
        stream.close()
    assert not stream.key.exists()


def test_guard(monkeypatch):
    from bots.desktop import placement
    from tools import terminal_tool

    monkeypatch.setattr(provider, "_plugin_settings", lambda: {"strict_remote": True})
    monkeypatch.setattr(terminal_tool, "_planned_backends", lambda task: {"instabox"} if task else {"local"})
    assert guard("terminal")["action"] == "block"
    assert guard("terminal", task_id="remote") is None
    assert guard("browser_exec", task_id="remote")["action"] == "block"
    assert guard("read_file", {"path": "large.PDF"}, "remote")["action"] == "block"
    for where in ("gateway", "refused", "terminal"):
        monkeypatch.setattr(placement, "resolve", lambda: placement.Placement(where, "instabox"))
        assert bool(guard("computer_use", task_id="remote")) == (where != "terminal")
    monkeypatch.setattr(provider, "_plugin_settings", lambda: {})
    assert guard("terminal") is None
