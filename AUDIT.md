# Where Hermes runs work

This source review covers Hermes Agent 1.0.6.
It traces built-in dispatch paths. External plugins, MCP servers and user scripts
can launch their own processes. A terminal provider cannot enforce an OS resource
limit on them.

## Remote execution profile

Merge these keys into the profile. Preserve existing plugin entries and enable
the provider before selecting the backend.

```yaml
terminal:
  backend: instabox
  container_persistent: true
plugins:
  isolation: in_process
  entries:
    instabox:
      settings:
        file_sync: false
        strict_remote: true
bot_desktop:
  placement: terminal
```

Keep `INSTABOX_API_KEY` in the profile secret store. Check the service environment
for a conflicting `TERMINAL_ENV`. A local effective backend selects the gateway
even with terminal placement. Restart long-running Hermes processes after changing
profiles so cached environments and browsers do not outlive the change.

## Execution paths

| Work | Location and control | Hermes source |
| --- | --- | --- |
| Shell, builds and test commands | Selected terminal. Use the remote workspace for large repositories and dependency caches. | `terminal_backends/backends.py` |
| File reads, writes and searches | The backend handles ordinary workspace access. Search can use the backend shell. The controller still formats results. | `tools/builtin/files/tool.py`, `tools/builtin/files/search.py` |
| Python via `execute_code` | The nonlocal branch runs a remote kernel or ships a per-call script to the same environment. Individual nested tool calls have their own routing. | `tools/code_execution_tool.py:675–717,794–805` |
| Long-lived byte streams | The controller holds a client process and pipes. Hermes records a guest PID and start time for teardown. Its in-memory process table alone cannot reconnect after a gateway restart. | `terminal_backends/environment_processes.py:50–125`, `terminal_backends/streams.py:112–120` |
| Hermes-managed Chromium and computer use | Terminal placement starts the sandbox screen or raises an error. A gateway placement explicitly selects the controller. | `bots/desktop/placement.py:64–87`, `bots/desktop/runtime.py:405–418`, `browser/session.py:201–217`, `tools/computer_use/cua_backend.py:168` |
| `browser_exec` | The Browser Use CLI itself launches on the controller. A local profile request, CDP override or cloud provider can choose a different browser. Avoid `local: true`, host CDP endpoints and unrelated browser providers. | `tools/browser_use_cli.py:412–472,655,1069` |
| PDF and office documents | Document bytes can reach the controller for extraction, including a local `pdftotext` subprocess. Run extraction in the terminal and retrieve small text excerpts. | `tools/builtin/files/tool.py:474–509`, `tools/builtin/files/extract.py:251` |
| Vision and video | Image preparation and video frame/audio extraction can consume controller CPU and memory. Use remote FFmpeg or image tools first. Disable video analysis if local preprocessing is unacceptable. | `tools/vision_tools_image_prep.py`, `tools/vision_tools_video_prep.py:70–181` |
| MCP, plugins and scheduled scripts | Stdio MCP servers and independent subprocesses can run directly on the controller. Review each command, use remote services or explicitly invoke the remote terminal. | `tools/mcp/transport.py:1123`, `hermes_cli/plugins_context.py` |

## Desktop prerequisites

The guest needs Bash, Python 3 and a non-root desktop account. Check
`Xvnc`, `xfwm4`, `xfce4-panel`, `xfdesktop`, `xfsettingsd`, `dbus-run-session`,
`xauth`, `xdpyinfo`, `xprop` and `cua-driver` in its PATH. Hermes looks for
`chromium-*/chrome-linux*/chrome` under `PLAYWRIGHT_BROWSERS_PATH`,
`/opt/playwright` and `~/.cache/ms-playwright`. A system Chromium package alone
can fail this probe. The plugin detects `/usr/bin/chromium` and supplies
that path through Hermes's per-environment Chromium cache.
See `bots/desktop/sandbox_host.py:36–37,142–159,356`.

## Enforcement boundaries

Hermes supports a `pre_tool_call` hook returning a block directive with a message.
Check the effective task backend and desktop placement before launching tools.
Such hooks only cover calls dispatched through Hermes while the plugin is loaded.
They cannot contain arbitrary Python plugins, gateway startup, manual commands or
external processes. For a hard controller ceiling, apply CPU and memory controls to
the gateway service, keeping enough headroom for SSH and the operating system.
Monitor gateway memory, disk space and temporary file usage independently of the
sandbox. Limit returned logs and screenshots to avoid transferring large results.
