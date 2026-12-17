"""Task-scoped process control. Only the guest starts processes or holds their pipes."""

import hashlib
import json
import re
import shlex
import uuid


# A detached supervisor records the exit code even when Hermes disconnects.
# Keep two 1 MiB log segments. Write to the FIFO non-blockingly from the controller.
_WORKER = r"""
import os, subprocess, sys
from pathlib import Path

job = Path(sys.argv[1])
with open(job / "input", "r+b", buffering=0) as pipe:
    child = subprocess.Popen(["bash", "-c", sys.argv[2]], stdin=pipe,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    pid = child.pid
    ticks = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    (job / "identity.tmp").write_text(f"{pid} {ticks} {boot}")
    (job / "identity.tmp").replace(job / "identity")
    log = job / "log"
    while chunk := child.stdout.read1(65536):
        with log.open("ab") as output:
            output.write(chunk)
        if log.stat().st_size >= 1048576:
            log.replace(job / "previous")
    (job / "exit.tmp").write_text(str(child.wait()))
    (job / "exit.tmp").replace(job / "exit")
"""

_CONTROL = r"""
import json, os, signal, subprocess, sys, time
from pathlib import Path

action, scope, key, cwd, worker = sys.argv[1:]
os.umask(0o077)
root = Path.home() / ".hermes-instabox-jobs" / scope
job = root / key

def status(path):
    if (path / "exit").exists():
        return dict(id=path.name, state="finished", exit_code=int((path / "exit").read_text()))
    try:
        pid, ticks, boot = (path / "identity").read_text().split()
        current = Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()
        if (ticks == current[19] and current[0] != "Z" and current[2] == pid
                and Path("/proc/sys/kernel/random/boot_id").read_text().strip() == boot):
            return dict(id=path.name, state="running", pid=int(pid))
    except (FileNotFoundError, ValueError, IndexError):
        pass
    return dict(id=path.name, state="interrupted")

if action == "list":
    print(json.dumps([status(p) for p in root.glob("*") if p.is_dir()]))
    sys.exit()
if action == "start":
    job.mkdir(parents=True)
    os.mkfifo(job / "input")
    proc = subprocess.Popen([sys.executable, "-c", worker, str(job), sys.stdin.read()],
        cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(100):
        if (job / "identity").exists() or proc.poll() is not None:
            break
        time.sleep(.02)
elif not job.is_dir():
    sys.exit("Unknown job in this task")
result = status(job)
if action in ("input", "terminate"):
    if result["state"] != "running":
        sys.exit("Job is not running")
    if action == "input":
        fd = os.open(job / "input", os.O_WRONLY | os.O_NONBLOCK)
        result["written"] = os.write(fd, sys.stdin.buffer.read())
        os.close(fd)
    else:
        os.killpg(result["pid"], signal.SIGTERM)
        for _ in range(40):
            if (job / "exit").exists():
                break
            time.sleep(.05)
        result = status(job)
        if result["state"] == "running":
            os.killpg(result["pid"], signal.SIGKILL)
            result["state"] = "terminating"
if action == "logs":
    data = b""
    for segment in ("previous", "log"):
        try:
            with (job / segment).open("rb") as stream:
                stream.seek(max(0, os.fstat(stream.fileno()).st_size - 16384))
                data += stream.read(16384)
        except FileNotFoundError:
            pass
    result["output"] = data[-16384:].decode(errors="replace")
print(json.dumps(result))
"""

_ACTIONS = ["start", "list", "poll", "logs", "input", "terminate"]


def _run(env, scope, action, job_id="", data=""):
    if action not in _ACTIONS:
        raise ValueError("Unknown job action")
    if action == "start":
        job_id = uuid.uuid4().hex
    elif action == "list":
        job_id = ""
    elif not re.fullmatch("[a-f0-9]{32}", job_id):
        raise ValueError("Expected a job ID from instabox_job list")
    namespace = hashlib.sha256(scope.encode()).hexdigest()
    argv = ["python3", "-c", _CONTROL, action, namespace, job_id, env.cwd, _WORKER]
    result = env._exec_raw(shlex.join(argv), timeout=15, stdin=data or None)
    if not result.ok:
        return json.dumps({"error": result.stderr.strip() or "Remote job operation failed"})
    return result.stdout.strip()


def _handle(args, **kwargs):
    from terminal_backends.lifecycle import ensure_task_env
    from tools import terminal_tool as terminal
    from .environment import InstaboxEnvironment

    task = kwargs.get("task_id")
    action = args.get("action")
    try:
        config = terminal._get_env_config()
        overrides = terminal.resolve_task_overrides(task)
        if config["env_type"] != "instabox" or terminal.task_env_type(config, overrides) != "instabox":
            raise ValueError("Select the InstaBox terminal backend first")
        data = ""
        if action in ("start", "input"):
            data = args.get("command" if action == "start" else "text")
            if not isinstance(data, str) or not data or "\x00" in data:
                raise ValueError("Provide a command or input text")
            if len(data.encode()) > (65536 if action == "start" else 4096):
                raise ValueError("Command or input too large")
            terminal._run_approval_guards(data, "instabox", config, force=False)
        env = ensure_task_env(task)
        if not isinstance(env, InstaboxEnvironment):
            raise ValueError("InstaBox environment unavailable")
        scope = terminal.get_current_session_key(default="") or task or "default"
        return _run(env, scope, action, args.get("id", ""), data)
    except terminal._Rejected as exc:
        return exc.result_json
    except (ValueError, TypeError) as exc:
        return json.dumps({"error": str(exc)})


def register_jobs(ctx):
    description = ("Run durable background commands on the active InstaBox machine. "
                   "List to reconnect, poll status, read recent logs, send input or terminate.")
    ctx.register_tool(
        name="instabox_job", toolset="instabox", handler=_handle,
        schema={"name": "instabox_job", "description": description, "parameters": {
            "type": "object", "required": ["action"], "additionalProperties": False,
            "properties": {
                "action": {"type": "string", "enum": _ACTIONS},
                "id": {"type": "string", "description": "Required except for start and list"},
                "command": {"type": "string", "description": "Bash command for start"},
                "text": {"type": "string", "description": "Exact input, include newline for a line"},
            },
        }},
    )
