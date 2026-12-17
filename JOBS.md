# Durable remote jobs

Use the `instabox_job` tool with the InstaBox terminal selected and Python 3.9+
installed in a Linux guest. Start accepts a Bash command in the sandbox working
directory. It uses the terminal approval guards and has no local fallback.

```json
{"action":"start","command":"python3 -u -m http.server 8000"}
{"action":"list"}
{"action":"poll","id":"<returned job id>"}
{"action":"logs","id":"<returned job id>"}
{"action":"input","id":"<returned job id>","text":"yes\n"}
{"action":"terminate","id":"<returned job id>"}
```

Keep the same persistent machine and Hermes session key (or task ID when
there is no session key) to reconnect after a Hermes restart. Job metadata
and output live under the guest's `~/.hermes-instabox-jobs`. This groups
jobs by session but does not isolate processes sharing a guest account.
Avoid secrets in commands or output. Logs retain two rotating segments
of roughly 1 MiB each per job and return the latest 16 KiB. Completed
records remain until removed in the guest.

The detached supervisor runs only while the guest is awake. Hermes cleanup
and the machine's idle policy can pause it. A reboot interrupts work and
deleting an ephemeral machine discards its jobs. Commands requiring a TTY
or stdin EOF need a different launch method. Termination signals the job's
process group, so separately daemonized children may outlive it.
