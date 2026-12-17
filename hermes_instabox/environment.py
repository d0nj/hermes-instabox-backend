"""InstaBox execution environment: one Firecracker microVM per task, driven over HTTPS.

Hermes runs every command through ``POST /v1/machines/{id}/exec``; the VM's filesystem is what
``read_file`` / ``write_file`` / ``patch`` / ``search_files`` see, because those tools go through
:meth:`execute` too. A persistent environment is paused (``suspend``, memory kept) on cleanup and
resumed by name next session; an ephemeral one is deleted.

Timeouts and cancellation: InstaBox caps one exec at 600 s and kills it with exit code 124, so a
longer Hermes timeout is capped to match. ``kill()`` on an in-flight command sends a second exec
that TERMs/KILLs the recorded shell and its children; the original request is abandoned either way.
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import shlex
import tarfile
import threading
import time
import uuid
from pathlib import Path

from tools.environments.base import BaseEnvironment
from tools.environments.base_output import _ThreadedProcessHandle
from tools.environments.file_sync import FileSyncManager, iter_sync_files, quoted_rm_command

from instabox import APIError, ExecResult, InstaboxError, Machine
from .client import InstaboxClient
from .streams import Streams

logger = logging.getLogger(__name__)

#: Re-check (and wake) the machine only after this much idle time: InstaBox wakes idle-paused
#: machines on exec by itself, so a GET per command would only add latency.
_IDLE_REENSURE_SECONDS = 240.0
#: ``stdin`` on the exec API is capped at 1 MiB; more is staged as a file instead.
_MAX_INLINE_STDIN = 1 << 20
#: The API refuses ``timeoutSeconds`` above 600.
_MAX_EXEC_TIMEOUT = 600


def machine_name_for(task_id: str, *, persistent: bool) -> str:
    """A DNS-ish machine name for *task_id*: ``hermes-<task>``, or a unique one when ephemeral.

    InstaBox names are 1-63 chars of ``a-z0-9-``; the same name is how a persistent environment
    finds its VM again, so the prefix is part of the backend's on-disk identity.
    """
    cleaned = "".join(ch if (ch.isalnum() and ch.isascii()) else "-" for ch in str(task_id).lower())
    cleaned = "-".join(part for part in cleaned.split("-") if part) or "default"
    if persistent:
        name = f"hermes-{cleaned}"[:48]
    else:
        name = f"hermes-{cleaned}"[:40] + "-" + uuid.uuid4().hex[:8]
    return name.rstrip("-") or "hermes-box"


class _NullSync:
    """Stand-in for FileSyncManager when host-side file mirroring is switched off."""

    def sync(self, **_kwargs) -> None:
        return None

    def sync_back(self, **_kwargs) -> None:
        return None


class InstaboxEnvironment(BaseEnvironment):
    """Commands, files and cwd resolution live in an InstaBox machine."""

    # Base hands stdin to _run_bash as ``stdin_data``; the exec API takes it inline.
    _stdin_mode = "payload"
    _snapshot_timeout = 45

    def __init__(self, *, client: InstaboxClient, machine_name: str, cwd: str, timeout: int,
                 persistent: bool = True, template: str | None = None, snapshot: str | None = None,
                 task_id: str = "default", auto_suspend: int | None = 1800,
                 file_sync: bool = False, machine: str | None = None, workspace: str = "",
                 sync_skills: bool = False, reconnect_attempts: int = 1, allow_adoption: bool = True):
        self._client = client
        self._machine_name = machine_name
        self._persistent = bool(persistent)
        self._allow_adoption = allow_adoption
        self._template = template
        self._snapshot = snapshot
        self._task_id = task_id
        self._auto_suspend = auto_suspend
        self._attach_ref = machine
        self._reconnect_attempts = reconnect_attempts
        self._skills_only = sync_skills and not file_sync
        self._restore_state: str | None = None
        self._machine_id = ""
        self._lock = threading.RLock()
        self._closed = False
        self._streams = None
        self._last_activity = time.monotonic()

        try:
            box = self._attach_or_create()
            self._machine_id = box.id
            self._machine_name = box.name
            if not box.running:
                self._ensure_running()
            self._home = self._resolve_home()
            start = self._home if cwd in ("", "/", "~") else cwd
            if workspace:
                if not workspace.startswith("/") or ".." in workspace.split("/"):
                    raise InstaboxError("Choose an absolute guest workspace directory.")
                if not self._exec_raw(f"mkdir -p -- {shlex.quote(workspace)}").ok:
                    raise InstaboxError("Cannot create the configured InstaBox workspace.")
                if start == self._home:
                    start = workspace
            super().__init__(cwd=start, timeout=timeout)
            self._sync_manager = FileSyncManager(
                get_files_fn=self._sync_files,
                upload_fn=self._upload_file,
                delete_fn=self._delete_files,
                bulk_upload_fn=self._bulk_upload,
                bulk_download_fn=self._download_hermes_tree,
            ) if file_sync or sync_skills else _NullSync()
            self._sync_manager.sync(force=True)
            self.init_session()
        except BaseException:
            # The factory cannot clean up a partially constructed environment.
            self.cleanup()
            raise

    # -- lifecycle -------------------------------------------------------------------------
    @property
    def machine_id(self) -> str:
        return self._machine_id

    @property
    def machine_name(self) -> str:
        return self._machine_name

    def _attach_or_create(self) -> Machine:
        if self._attach_ref:
            box = self._client.get_machine(self._attach_ref)
            if box is None:
                raise InstaboxError(
                    f"InstaBox machine {self._attach_ref!r} not found. Check instabox ls "
                    "or unset terminal.instabox_machine.")
            self._restore_state = box.state
            return box

        if self._persistent:
            existing = self._client.get_machine(self._machine_name)
            if existing:
                return existing

        source = self._client.resolve_snapshot(self._snapshot).id if self._snapshot else None
        try:
            return self._client.machines.create(
                name=self._machine_name,
                template=None if source else self._template,
                snapshot_id=source,
                auto_suspend_after_seconds=self._auto_suspend,
                metadata={"hermes": "terminal-backend", "task": str(self._task_id)[:64]},
            )
        except APIError as exc:
            if exc.code == "quota_exceeded":
                return self._handle_quota(exc)
            if self._persistent and exc.status == 409:
                # Another session may have created this task's machine first.
                existing = self._client.get_machine(self._machine_name)
                if existing:
                    return existing
            raise InstaboxError(self._create_hint(exc)) from exc

    def _create_hint(self, exc: APIError) -> str:
        """Turn a create-time API error into something the user can act on."""
        if exc.code == "template_not_allowed":
            return (f"InstaBox refused template {self._template!r}: the free plan creates only from "
                    f"`agent-browser` or a snapshot. Set `terminal.instabox_template agent-browser` "
                    f"(`hermes config set terminal.instabox_template agent-browser`). [{exc}]")
        if exc.code == "spec_not_allowed":
            return (f"InstaBox refused this machine size: the plan does not offer it "
                    f"(`instabox workspace ls --json` lists each workspace's allowedSpecs). [{exc}]")
        return str(exc)

    def _handle_quota(self, exc: APIError) -> Machine:
        # Ephemeral sessions delete their machine, so they must never borrow one.
        if self._persistent and not self._allow_adoption:
            raise InstaboxError("InstaBox machine limit reached. Cross-task reuse is disabled.") from exc
        if self._persistent:
            boxes = self._client.machines.list(metadata={"hermes": "terminal-backend"})
            candidates = (box for box in boxes if box.state in {"running", "suspended", "stopped"}
                          and box.metadata.get("hermes") == "terminal-backend")
            box = min(candidates, key=lambda item: (not item.running, item.created_at), default=None)
            if box:
                logger.warning("InstaBox machine limit reached. Reusing %s for %s", box.name, self._task_id)
                return box
        raise InstaboxError(
            "InstaBox machine limit reached on this workspace (free: 1 machine, pro: 500 with 100 "
            "running, team: unlimited). Either delete an idle machine (`instabox ls`, "
            "`instabox rm <name>`), or set `terminal.container_persistent: true` so Hermes reuses one "
            "persistent machine instead of creating one per task. "
            f"[{exc}]") from exc

    def exec_prefix(self, *, user=None, interactive=True):
        """Hermes streams use the machine's SSH login, as with its SSH backend."""
        with self._lock:
            if self._closed:
                raise InstaboxError("InstaBox environment is closed")
            if self._streams is None:
                self._streams = Streams(self._client, self._machine_id)
            return self._streams.exec_prefix()

    def _ensure_running(self):
        self._client.machines.ensure_running(self._machine_id, timeout=300)

    def _resolve_home(self) -> str:
        """The machine's ``$HOME`` (``/data/home``), or ``/data/home`` when the probe fails."""
        try:
            result = self._exec_raw('printf "%s\\n" "$HOME"; test ! -x /usr/bin/chromium || echo /usr/bin/chromium', timeout=30)
        except Exception as exc:  # a probe failure must not fail environment creation
            logger.debug("InstaBox: could not resolve $HOME: %s", exc)
            return "/data/home"
        home, _, chromium = result.stdout.strip().partition("\n")
        # Hermes 1.0.6 probes only Playwright paths, even on Debian desktop images.
        if chromium == "/usr/bin/chromium":
            self._bd_chromium = chromium
        return home if home.startswith("/") else "/data/home"

    # -- command execution -----------------------------------------------------------------
    def _exec_raw(self, cmd: str, *, timeout: int = 60, stdin: str | None = None) -> ExecResult:
        def run():
            return self._client.machines.exec(self._machine_id, cmd, stdin=stdin,
                                              timeout=max(1, min(_MAX_EXEC_TIMEOUT, int(timeout))))
        for attempt in range(self._reconnect_attempts):
            try:
                return run()
            except APIError as exc:
                # Only retry explicit pre-execution rejections. A transport timeout
                # could mean the command already ran.
                if exc.code not in {"machine_not_running", "machine_paused", "operation_conflict"}:
                    raise
                if attempt:
                    time.sleep(2 ** (attempt - 1))
                self._ensure_running()
        return run()

    def _run_bash(self, cmd_string: str, *, login: bool = False, timeout: int = 120,
                  stdin_data: str | None = None):
        """Spawn the wrapped script in the machine; the API always uses ``bash -lc`` so *login* is moot."""
        exec_id = uuid.uuid4().hex[:12]
        pid_file = f"/tmp/.hermes-exec-{exec_id}.pid"  # no-tmp: ok — inside the sandbox
        # ``exec 2>&1`` merges stderr at the source so line order survives; the API returns both
        # streams separately and only stdout reaches the process handle.
        script = (f"exec 2>&1\necho $$ > {pid_file} 2>/dev/null\n"
                  f"trap 'rm -f {pid_file}' EXIT\n{cmd_string}")

        stdin_payload: str | None = stdin_data or None
        if stdin_payload:
            if len(stdin_payload.encode("utf-8", "surrogateescape")) > _MAX_INLINE_STDIN:
                staged = self._staged_stdin_path()
                self._client.files.write(self._machine_id, staged,
                                      stdin_payload.encode("utf-8", "surrogateescape"), mode="0600")
                script = self._redirect_stdin_from_file(script, staged)
                stdin_payload = None

        def exec_fn() -> tuple[str, int]:
            try:
                result = self._exec_raw(script, timeout=timeout, stdin=stdin_payload)
            except Exception as exc:
                return (f"instabox: {exc}", 1)
            out = result.stdout
            err = result.stderr.strip()
            if err:
                out = f"{out}\n{err}" if out else err
            if result.truncated:
                out += "\n[instabox: output truncated by the API]"
            return out, 124 if result.timed_out else result.exit_code

        def cancel() -> None:
            # Best effort: the request above is abandoned regardless; this stops the work.
            kill = (f"pid=$(cat {pid_file} 2>/dev/null); [ -n \"$pid\" ] || exit 0; "
                    f"pkill -TERM -P \"$pid\" 2>/dev/null; kill -TERM \"$pid\" 2>/dev/null; "
                    f"sleep 0.5; pkill -KILL -P \"$pid\" 2>/dev/null; kill -KILL \"$pid\" 2>/dev/null; "
                    f"rm -f {pid_file}; exit 0")
            try:
                with self._lock:
                    self._client.machines.exec(self._machine_id, kill, timeout=15)
            except Exception:
                logger.debug("InstaBox: cancel of %s failed", self._machine_id, exc_info=True)

        return _ThreadedProcessHandle(exec_fn, cancel_fn=cancel)

    def _before_execute(self) -> None:
        if time.monotonic() - self._last_activity > _IDLE_REENSURE_SECONDS:
            self._ensure_running()
        self._sync_manager.sync()
        self._last_activity = time.monotonic()

    # -- file sync transport ---------------------------------------------------------------
    def _sync_files(self):
        files = iter_sync_files(f"{self._home}/.hermes")
        if self._skills_only:
            return [entry for entry in files if entry.skill_path is not None]
        return files

    def _upload_file(self, host_path: str, remote_path: str) -> None:
        # ``parents=true`` creates missing directories server-side: one request per file, not two.
        with open(host_path, "rb") as handle:
            self._client.files.write(self._machine_id, remote_path, handle.read(), parents=True)

    def _bulk_upload(self, files: list[tuple[str, str]]) -> None:
        """Ship a whole sync cycle as one ``.tar.gz``: 1 upload + 1 extract, not 2 round trips per file.

        Entries are stored under their absolute remote path (minus the leading slash) and unpacked
        with ``tar -C /``, so they land exactly where the file tools expect them.
        """
        if not files:
            return
        started = time.monotonic()
        buffer = io.BytesIO()
        skipped = 0
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for host_path, remote_path in files:
                if not os.path.isfile(host_path):
                    # Sockets, FIFOs and devices cannot be archived (SSH/Daytona/Vercel skip them too).
                    skipped += 1
                    continue
                try:
                    archive.add(str(host_path), arcname=str(remote_path).lstrip("/"), recursive=False)
                except OSError as exc:
                    raise InstaboxError(f"InstaBox file sync could not read {host_path}: {exc}") from exc
        if not buffer.tell():
            logger.info("InstaBox: nothing to sync (%d non-regular file(s) skipped)", skipped)
            return
        blob = buffer.getvalue()
        remote_archive = f"/tmp/.hermes-sync-{uuid.uuid4().hex[:12]}.tar.gz"  # no-tmp: ok — sandbox path
        self._client.files.write(self._machine_id, remote_archive, blob, mode="0600", parents=True)
        quoted = shlex.quote(remote_archive)
        result = self._exec_raw(f"tar -xzf {quoted} -C / && rm -f {quoted}", timeout=180)
        if not result.ok:
            raise InstaboxError(f"InstaBox archive extraction failed (exit {result.exit_code})")
        logger.info("InstaBox: synced %d file(s) as %.1f MiB in %.1fs (one upload, one extract%s)",
                    len(files) - skipped, len(blob) / (1024 * 1024), time.monotonic() - started,
                    f", {skipped} skipped" if skipped else "")

    def _delete_files(self, remote_paths: list[str]) -> None:
        if remote_paths:
            self._exec_raw(quoted_rm_command(remote_paths), timeout=60)

    def _download_hermes_tree(self, dest: Path) -> None:
        """Tar the machine's ``~/.hermes`` and pull it over ``files/content``."""
        home = self._home
        base = f"{home}/.hermes"
        rel = base.lstrip("/")
        remote_tar = f"/tmp/.hermes-sync.{uuid.uuid4().hex}.tar"
        self._exec_raw(f"tar cf {shlex.quote(remote_tar)} --exclude='*.sock' -C / {shlex.quote(rel)} "
                       f"2>/dev/null || true", timeout=120)
        try:
            data = self._client.files.read_bytes(self._machine_id, remote_tar, timeout=180)
            Path(dest).write_bytes(data)
        finally:
            with contextlib.suppress(Exception):
                self._exec_raw(f"rm -f {shlex.quote(remote_tar)}", timeout=30)

    # -- teardown --------------------------------------------------------------------------
    def cleanup(self):
        """Pause (persistent, memory kept) or delete (ephemeral) the machine."""
        lock = getattr(self, "_lock", None)
        if lock is None or getattr(self, "_closed", True):
            return  # construction failed before the environment existed
        with lock:
            if self._closed:
                return
            if self._streams:
                try:
                    self.stop_all_processes()
                except Exception:
                    logger.warning("Unable to stop all InstaBox streams", exc_info=True)
                finally:
                    self._streams.close()
            self._closed = True
            sync = getattr(self, "_sync_manager", None)
            if sync is not None and not self._skills_only:
                try:
                    sync.sync_back()
                except Exception as exc:
                    logger.warning("InstaBox: sync_back failed: %s", exc)
            if not self._machine_id:
                self._client.close()
                return
            try:
                machines = self._client.machines
                if self._attach_ref:
                    if self._restore_state in {"stopped", "suspended"} and machines.get(self._machine_id).state == "running":
                        restore = machines.stop if self._restore_state == "stopped" else machines.pause
                        restore(self._machine_id, timeout=180)
                elif self._persistent:
                    machines.pause(self._machine_id, timeout=180)
                else:
                    machines.delete(self._machine_id, timeout=180)
            except InstaboxError as exc:
                logger.warning("InstaBox cleanup of %s failed: %s", self._machine_id, exc)
            finally:
                self._client.close()
