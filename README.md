# InstaBox terminal backend for Hermes

Run Hermes terminal commands, file tools and code in a remote Linux sandbox.
The plugin uses the [official Python SDK](https://instabox.sh/docs/reference/python-sdk)
and the [Hermes terminal provider interface](https://hermes-agent.nousresearch.com/docs/developer-guide/terminal-environment-plugin).
Hermes loads the provider as `instabox`. Its source package is `hermes_instabox`
because the SDK owns the Python import `instabox`.

## Remote execution setup

Use Hermes 1.0.6 or newer with the plugin loaded in process. The controller needs
OpenSSH (`ssh` and `ssh-keygen`) for desktop and port forwarding. Use a Linux
guest with Python 3 and Bash. For Chromium and computer use, check the
[desktop prerequisites and local tool audit](AUDIT.md).

Merge these settings into a dedicated profile. By default each task can create
a sandbox and incur charges. To reuse an existing machine, set `machine` in
your private profile before starting Hermes. Restart Hermes after changing profiles.

```yaml
terminal:
  backend: instabox
  container_persistent: true
plugins:
  isolation: in_process
  entries:
    instabox:
      settings:
        strict_remote: true
        file_sync: false
        sync_skills: false
        isolate_tasks: true
        reconnect_attempts: 2
bot_desktop:
  placement: terminal
```

Set `workspace` to an absolute guest path to create a working directory on
first use. An explicit terminal working
directory takes precedence. Keep builds and caches on the guest's persistent
disk. Enable `sync_skills` for one-way, incremental skill uploads. Full
`file_sync` takes precedence and may also transfer credentials.

Strict mode blocks covered tool calls if the task can use another backend or
the desktop would run on the controller. It also blocks `browser_exec`,
`video_analyze` and common document reads that can start local processing.
Use the remote shell for conversion and extraction. Hook enforcement depends
on the plugin loading successfully and only covers dispatched tools. It cannot
limit unrelated plugins, gateway startup, MCP servers or other host processes.

Use [durable jobs](JOBS.md) for long builds and interactive background commands.
The [operator CLI](OPS.md) provides loopback previews, machine metrics, usage
alerts, runtime limits and snapshots.

## Install from a checkout

Use the Python environment that runs Hermes. For a managed installation, make the
dependency in `hermes_instabox/plugin.yaml` available through Hermes's dependency manager.
For a standard virtual environment, run the following from the repository root.

```bash
python -m pip install -r requirements.txt
mkdir -p ~/.hermes/plugins
ln -s "$PWD/hermes_instabox" ~/.hermes/plugins/instabox
hermes plugins enable instabox
```

If you previously linked the old `instabox/` folder, update that link to
`hermes_instabox/`. Store `INSTABOX_API_KEY` in your profile's `.env` or export it
in the launching shell. Get a key from the [dashboard](https://dashboard.instabox.sh/dashboard/api-keys).
Run `hermes doctor` to check access, then set `hermes config set terminal.backend instabox`.
For one run, use `TERMINAL_ENV=instabox hermes`.


## Configuration

| Key | Default | Meaning |
| --- | --- | --- |
| `INSTABOX_API_KEY` | — | API key, in the environment or the profile's `.env` (never `config.yaml`). |
| `terminal.backend` | `local` | Set to `instabox` to select this backend. |
| `terminal.instabox_template` | `agent-browser` | Template to create from: `agent-browser` (with desktop) or `universal` (without). |
| `terminal.instabox_snapshot` | — | Start new machines from this snapshot (name or `sn_...` ID) instead of a template. |
| `terminal.instabox_machine` | — | Use this existing machine (name or `m_...` ID) instead of creating one. |
| `terminal.instabox_auto_suspend` | `1800` | Idle seconds before InstaBox pauses the machine; `0` disables it on paid plans. |
| `terminal.instabox_file_sync` | `false` | Mirror the host's `~/.hermes` (skills, cache, credential files) into the machine. |
| `terminal.instabox_api_url` | `https://api.instabox.sh` | API endpoint (also `INSTABOX_API_URL` for tests). |
| `terminal.container_persistent` | `true` | Reuse one machine per task and pause it when idle; `false` creates and deletes one. |
| `terminal.instabox_guest_user` | machine default | Guest account for newly created machines. |

The backend uses the account's default machine size. Choose a template or snapshot
for the software environment. Generic container size and image overrides are ignored.

## Starting from a snapshot

A snapshot is a machine's installed software plus everything under `/data` — home, repos, saved
sign-ins (`gh`, git, SSH, agents). Save one, then point the backend at it:

```bash
instabox snapshot save "${MACHINE_ID:?}" --name "${SNAPSHOT_NAME:?}"
hermes config set terminal.instabox_snapshot "${SNAPSHOT_NAME:?}"
```

- Accepts the snapshot **name** or its `sn_...` ID; it is resolved before any machine is created.
- The snapshot must be **`ready`**. A running machine's save is `pending` until it uploads, and the
  backend says so instead of creating a machine from it.
- A snapshot **wins over** `terminal.instabox_template`: InstaBox takes `snapshotId` or
  `templateId`, never both.
- It applies to **newly created** machines. Use a new task ID to start from a snapshot.
- The snapshot decides the guest user; set `terminal.instabox_guest_user` only for a user that
  exists inside it.
- Save snapshots with the operator CLI or dashboard. Plan limits apply.

## Using an existing machine

`terminal.instabox_machine` points the backend at a machine you already have instead of creating
one — the practical mode on the free plan, where the single-machine cap is often already taken:

```bash
instabox ls
hermes config set terminal.instabox_machine "${MACHINE_ID:?}"
```

- No machine is created, and an existing `hermes-<task>` machine is not looked up.
- The machine is left as it was found: a suspended machine is resumed for the commands and
  suspended again on cleanup; a running one is left running.
- `terminal.instabox_snapshot` and `terminal.instabox_template` do not apply in this mode.
- A missing name fails with a message pointing at `instabox ls`.

> **Prefer the plugin settings for these keys.** `hermes config set` rewrites the `terminal:`
> section and drops `terminal.instabox_*` keys it does not recognize, so a later config change can
> silently remove `instabox_machine`. `plugins.entries.instabox.settings.*` survives that and is
> read by the same code (the `terminal.*` key just wins when both are present).

## Lifecycle and limitations

A persistent task reuses its named sandbox and pauses it during cleanup.
If creation hits the workspace quota, it may reuse another sandbox tagged
`hermes: terminal-backend`. Tasks can then share files and processes.
Set `isolate_tasks: true` to refuse quota adoption. A pinned machine is
always shared within its profile. Ephemeral tasks
use unique names, never adopt another machine and delete their own on cleanup.

The SDK handles creation, readiness, wake-up and lifecycle operations. Commands
use `machines.exec` with a 600-second limit. Interrupts send a separate termination
command. Larger stdin payloads are staged with `files.write`. The provider retries
once by default after a machine-state rejection (configurable from 0 through 4)
and never retries an ambiguous command timeout.

File sync is opt-in. It can transfer credentials, skills and cache files into
the sandbox. Only enable it on machines you trust. The provider uses Hermes's
`FileSyncManager` and the SDK's binary file operations to transfer archives.
Hermes uses a separate SSH stream for the browser, desktop, computer use and
long-lived byte pipes. The plugin requests a ten-minute [SSH certificate](https://instabox.sh/docs/api-reference/connections/issue-a-short-lived-ssh-user-certificate-for-the-sandbox)
and verifies the SSH host with the CA returned by InstaBox. The API key needs
permission to issue connections. Temporary keys stay on the controller and are
removed on cleanup. The plugin renews certificates for new streams. A broken
pipe must be reopened. Live pipes do not survive a gateway restart.


## Tests

```bash
python -m pytest tests -q          # from the repo root, with Hermes importable
```

`tests/mock_api.py` is a local fake of the InstaBox API that really runs `bash -lc` inside a
throwaway machine root, so the suite covers exec, cwd persistence, stdin, timeouts, persistence,
ephemeral delete, quota adoption and file sync without an InstaBox account. Set `HERMES_AGENT_ROOT`
if Hermes is not installed in the active environment. `tests/serve_mock.py --port 8787` runs the
fake on a fixed port for a manual end-to-end check.

## License

MIT — see [LICENSE](LICENSE).
