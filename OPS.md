# Operating multiple InstaBox machines

From the checkout, use a Python environment with Hermes and the SDK installed.
Export `INSTABOX_API_KEY` in the operator shell. The SDK reads this and
`INSTABOX_API_URL` directly from the environment. Check the endpoint before
running commands. These commands do not read your profile's machine selection.

```sh
python -m hermes_instabox.ops list
python -m hermes_instabox.ops usage --alert-usd 20
python -m hermes_instabox.ops forward "${MACHINE_ID:?}" 8000
python -m hermes_instabox.ops metrics "${MACHINE_ID:?}"
python -m hermes_instabox.ops limits "${MACHINE_ID:?}" --idle-seconds 1800 --max-run-minutes 90
python -m hermes_instabox.ops save "${MACHINE_ID:?}" "${SNAPSHOT_NAME:?}"
python -m hermes_instabox.ops snapshots
```

Set `MACHINE_ID` from the list and choose a `SNAPSHOT_NAME` before saving.
Each operation prints JSON. Listing machines or snapshots does not wake them.
Metrics runs one guest command to sample one-minute load, available memory and
disk usage on a ready Linux machine. Repeated polling can keep it active.

`usage` checks [month-to-date workspace usage](https://instabox.sh/docs/account/billing).
It reports the rating timestamp and exits with code 2 when the threshold is
reached. It runs once per invocation. A scheduler can check the exit code.
This measures usage before credits and does not predict the final invoice.

`forward` binds only to a random loopback port on the computer running the
command. It prints that port and waits until Ctrl+C. For a remote controller,
replace `PRINTED_PORT` and `CONTROLLER` with the reported port and your SSH
destination. Run `ssh -N -L 8000:127.0.0.1:PRINTED_PORT CONTROLLER`, then
open `http://127.0.0.1:8000`. The guest service must already be running.
Other users of the controller may be able to access its loopback ports.

The example limits request a pause after 30 idle minutes and cap continuous
runtime at 90 minutes, including active jobs. The service enforces plan limits.
These settings persist and can interrupt work. They do not cap monthly spending,
storage or snapshot charges. A null limit means the API omitted the field.

Snapshots default to the root disk. Add `--include-data` only
if you intend to copy the data disk, including stored credentials. The root
disk can also contain secrets. Wait for `ready` in the snapshot list before
using the snapshot ID as `terminal.instabox_snapshot` for a new task.

For parallel workloads, pin a different existing ID in each Hermes profile's
`plugins.entries.instabox.settings.machine`. A profile pinned to a machine
shares it across tasks. An explicit missing machine fails without provisioning.
