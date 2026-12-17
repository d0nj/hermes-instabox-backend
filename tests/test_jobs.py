import json
import time

import pytest

from hermes_instabox.jobs import _handle, _run
from hermes_instabox.provider import InstaboxProvider
from mock_api import MockInstabox


def test_job_reconnect_input_logs_and_termination(tmp_path, monkeypatch):
    server = MockInstabox(tmp_path / "machine").start()
    monkeypatch.setenv("INSTABOX_API_KEY", "ibk_" + "a" * 52)
    monkeypatch.setenv("INSTABOX_API_URL", server.url)

    def connect():
        return InstaboxProvider().create_environment(cwd="~", timeout=30, task_id="jobs")

    def call(action, key="", data="", scope="task"):
        return json.loads(_run(env, scope, action, key, data))

    env = connect()
    try:
        job = call("start", data='read -r line; echo "$line"; exit 7')
        key = job["id"]
        assert job["state"] == "running"
        env.cleanup()
        env = connect()
        assert call("list") == [job]
        assert call("list", scope="another") == []
        with pytest.raises(ValueError):
            call("terminate", "../x")
        assert call("input", key, "hello\n")["written"] == 6
        for _ in range(30):
            if call("poll", key)["state"] == "finished":
                break
            time.sleep(.05)
        result = call("logs", key)
        assert result["exit_code"] == 7
        assert result["output"] == "hello\n"
        sleeper = call("start", data="sleep 60")
        assert call("terminate", sleeper["id"])["state"] == "finished"
    finally:
        env.cleanup()
        server.stop()


def test_local_backend_refused(monkeypatch):
    from tools import terminal_tool

    monkeypatch.setattr(terminal_tool, "_get_env_config", lambda: {"env_type": "local"})
    monkeypatch.setattr(terminal_tool, "resolve_task_overrides", lambda _: {})
    assert "error" in json.loads(_handle({"action": "start", "command": "true"}))
