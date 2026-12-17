from unittest.mock import Mock

import pytest
from instabox import InstaboxError

from hermes_instabox.ops import parser, run


def invoke(client, *args):
    return run(client, parser().parse_args(args))


def test_monthly_usage_alarm():
    client = Mock()
    client.usage_cost.return_value = {"costUSD": "10.05", "ratedUntil": "2026-12-17"}
    assert invoke(client, "usage", "--alert-usd", "10.05")["alert"]
    assert not invoke(client, "usage", "--alert-usd", "10.06")["alert"]
    client.usage_cost.return_value = {}
    with pytest.raises(InstaboxError):
        invoke(client, "usage")
    client.machines.get.assert_not_called()


def test_limits_pin_machine_id():
    client = Mock()
    client.machines.get.return_value.id = "m_one"
    invoke(client, "limits", "dev", "--idle-seconds", "1800", "--max-run-minutes", "90")
    client.machines.update.assert_called_once_with(
        "m_one", auto_suspend_after_seconds=1800, max_run_minutes=90,
    )


@pytest.mark.parametrize("idle,minutes", [("0", "60"), ("900", "-1")])
def test_refuses_unbounded_limits(idle, minutes):
    with pytest.raises(SystemExit):
        invoke(Mock(), "limits", "dev", "--idle-seconds", idle, "--max-run-minutes", minutes)


def test_no_metrics_exec_for_paused_guest():
    client = Mock()
    client.machines.get.return_value.running = False
    with pytest.raises(InstaboxError, match="running"):
        invoke(client, "metrics", "dev")
    client.machines.exec.assert_not_called()
    client.machines.ensure_running.assert_not_called()


def test_save_defaults_to_root_only():
    client = Mock()
    client.machines.get.return_value.id = "m_one"
    invoke(client, "save", "dev", "base")
    client.snapshots.create.assert_called_once_with("m_one", name="base", root_only=True)
