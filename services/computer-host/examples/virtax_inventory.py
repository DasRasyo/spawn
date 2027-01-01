"""Read an existing Virtax project. Only print aggregate counts to stdout."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import subprocess
import sys


def read(kind, cli):
    result = subprocess.run([cli, kind, "list", "--json"], stdin=subprocess.DEVNULL,
                            capture_output=True, check=True, timeout=15)
    doc = json.loads(result.stdout)
    if not isinstance(doc[kind + "s"], list):
        raise ValueError
    return doc[kind + "s"]


def key(row):
    value = row["id"]
    if not isinstance(value, str) or not value:
        raise ValueError
    return value


def summarize(machines, disks, project):
    if not isinstance(project, str) or not project.strip():
        raise ValueError
    if len(set(map(key, machines))) != len(machines) or len(set(map(key, disks))) != len(disks):
        raise ValueError

    def selected(row):
        return (row.get("labels") or {}).get("project") == project

    # Count references across the full visible inventory, including other projects.
    references = Counter()
    for machine in machines:
        for dev in machine["shape"]["devices"]:
            if dev.get("disk"):
                references[dev["disk"]] += 1
    ready = {d["id"] for d in disks if selected(d) and d.get("ready") is True
             and references[d["id"]] == 1}
    phases = Counter()
    unique = 0
    for machine in machines:
        if selected(machine):
            phases[machine["phase"]] += 1
            boot = [dev for dev in machine["shape"]["devices"] if dev.get("name") == "boot"]
            if len(boot) == 1 and boot[0].get("kind") == "block" and boot[0].get("disk") in ready:
                unique += 1
    counts = {name: phases[name] for name in ("running", "hibernated", "stopped")}
    total = sum(phases.values())
    return dict(counts, total=total, other=total - sum(counts.values()), uniqueReadyBootDisks=unique)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="Exact value of the project label")
    parser.add_argument("--cli", default="vx", help="Your configured Virtax CLI executable")
    args = parser.parse_args()
    try:
        machines = read("machine", args.cli)
        disks = read("disk", args.cli)
        if machines != read("machine", args.cli):
            raise ValueError
        summary = summarize(machines, disks, args.project)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
        print("Inventory changed or could not be checked. Retry from a stable host.", file=sys.stderr)
        return 2
    summary["observedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(json.dumps(summary))
    return 0 if 0 < summary["total"] == summary["uniqueReadyBootDisks"] else 1


if __name__ == "__main__":
    sys.exit(main())
