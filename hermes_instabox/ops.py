"""Operator commands for a specific InstaBox machine. No implicit provisioning."""

import argparse
import json
import os
import threading
from decimal import Decimal, InvalidOperation

from instabox import DEFAULT_BASE_URL, InstaboxError

from .client import InstaboxClient


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("expected a positive number")
    return number


def dollars(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("expected a USD amount") from exc
    if not amount.is_finite() or amount <= 0:
        raise argparse.ArgumentTypeError("expected a positive USD amount")
    return amount


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    commands.add_parser("list", help="list visible machines without waking them")
    usage = commands.add_parser("usage", help="check workspace month-to-date usage")
    usage.add_argument("--alert-usd", type=dollars, help="exit 2 at or above this usage amount")
    commands.add_parser("snapshots", help="list available snapshots and readiness")
    metrics = commands.add_parser("metrics", help="sample a running Linux guest")
    metrics.add_argument("machine")
    forward = commands.add_parser("forward", help="preview a guest service on controller loopback")
    forward.add_argument("machine")
    forward.add_argument("port", type=positive)
    limits = commands.add_parser("limits", help="set server-enforced idle and run limits")
    limits.add_argument("machine")
    limits.add_argument("--idle-seconds", type=positive, required=True)
    limits.add_argument("--max-run-minutes", type=positive, required=True)
    save = commands.add_parser("save", help="create a named snapshot")
    save.add_argument("machine")
    save.add_argument("name")
    save.add_argument("--include-data", action="store_true", help="include /data and its secrets")
    return cli


def machine_info(box):
    return {
        "id": box.id, "name": box.name, "state": box.state,
        "vcpus": box.spec.vcpus, "memory_mib": box.spec.mem_mib,
        "idle_seconds": box.raw.get("autoSuspendAfterSeconds"),
        "max_run_minutes": box.raw.get("maxRunMinutes"),
    }


def snapshot_info(snapshot):
    return {"id": snapshot.id, "name": snapshot.name, "status": snapshot.status}


def run(client, args):
    if args.action == "usage":
        cost = client.usage_cost()
        try:
            amount = Decimal(str(cost["costUSD"]))
            if not amount.is_finite():
                raise ValueError
        except (TypeError, KeyError, InvalidOperation, ValueError) as exc:
            raise InstaboxError("Workspace usage unavailable") from exc
        return {"costUSD": str(amount), "ratedUntil": cost.get("ratedUntil"),
                "alert": args.alert_usd is not None and amount >= args.alert_usd}
    if args.action == "list":
        return [machine_info(box) for box in client.machines.list()]
    if args.action == "snapshots":
        return [snapshot_info(s) for s in client.snapshots.list()]

    # Resolve once. Never mutate a newly assigned name or guess a different box.
    box = client.machines.get(args.machine)
    if args.action == "limits":
        return machine_info(client.machines.update(
            box.id, auto_suspend_after_seconds=args.idle_seconds,
            max_run_minutes=args.max_run_minutes,
        ))
    if args.action == "save":
        return snapshot_info(client.snapshots.create(
            box.id, name=args.name, root_only=not args.include_data,
        ))
    if not box.running:
        raise InstaboxError("This operation requires a running, ready machine.")
    if args.action == "forward":
        from terminal_backends.streams import PortForward
        from .streams import Streams
        if args.port > 65535:
            raise InstaboxError("Port must be 1–65535.")
        stream = Streams(client, box.id)
        try:
            stream.exec_prefix()
            relay = PortForward(stream, "127.0.0.1", args.port, user=None)
            try:
                print(json.dumps({"host": "127.0.0.1", "port": relay.local_port}), flush=True)
                threading.Event().wait()
            except KeyboardInterrupt:
                return {"closed": True}
            finally:
                relay.close()
        finally:
            stream.close()
    result = client.machines.exec(
        box.id,
        "set -e; read -r load rest < /proc/loadavg; echo load_1min=$load; "
        "while read -r key value rest; do case $key in MemAvailable:) "
        "echo available_kib=$value;; esac; done < /proc/meminfo; "
        "df -Pk / /data",
        timeout=10,
    )
    if not result.ok or result.truncated:
        raise InstaboxError("Guest resource sample failed or was truncated.")
    return {**machine_info(box), "sample": result.stdout}


def main():
    cli = parser()
    args = cli.parse_args()
    try:
        with InstaboxClient(os.getenv("INSTABOX_API_KEY"), base_url=os.getenv("INSTABOX_API_URL") or DEFAULT_BASE_URL) as client:
            result = run(client, args)
            print(json.dumps(result, indent=2))
            if args.action == "usage" and result["alert"]:
                cli.exit(2, "InstaBox monthly usage threshold reached.\n")
    except InstaboxError as exc:
        cli.exit(1, f"InstaBox: {exc}\n")


if __name__ == "__main__":
    main()
