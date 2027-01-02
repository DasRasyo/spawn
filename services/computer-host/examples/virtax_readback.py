"""Check one approved artifact on one or two running Virtax guests. Reads only."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import re
import subprocess
import sys
import time

# https://storage.googleapis.com/virtax-releases/releases/0.1.28/manifest.json
RELEASE = "0.1.28"
CLUSTER_BUILD = "c4473dc9b62ba4b2"
MAX_BYTES = 1024 * 1024


class Unverified(Exception):
    """Only constant, public-safe diagnostics may leave the verifier."""


def require(condition, reason):
    if not condition:
        raise Unverified(reason)


def vx(cli, *args, binary=False):
    command = [cli, *args] if binary else [cli, *args, "--json"]
    output = subprocess.run(command, check=True, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=15).stdout
    if binary:
        return output
    doc = json.loads(output)
    require(isinstance(doc, dict), "Unexpected CLI response.")
    return doc


def cluster(cli):
    status = vx(cli, "cluster", "version")
    require(status.get("build") == CLUSTER_BUILD and status.get("differing") == [],
            "This check needs a uniform cluster from the pinned release.")


def observation(cli, project, guest):
    """Read the selected machine and its boot disk, including during transitions."""
    require(project.strip() and re.fullmatch(r"mch_[A-Za-z0-9_-]+", guest),
            "Use a project label and exact machine ID.")
    info = vx(cli, "machine", "get", guest)
    require(info.get("id") == guest and isinstance(info.get("labels"), dict)
            and info["labels"].get("project") == project,
            "Guest identity or project did not match.")
    boots = [d for d in info["shape"]["devices"] if d.get("name") == "boot"]
    require(len(boots) == 1 and boots[0].get("kind") == "block"
            and isinstance(boots[0].get("disk"), str) and boots[0]["disk"],
            "A selected guest has no unambiguous boot disk.")
    return info, boots[0]["disk"]


def machine(cli, project, guest, phase="running"):
    """Return the boot disk ID, current worker and shape after a stable phase check."""
    require(phase in ("running", "hibernated"), "Unsupported observation phase.")
    info, boot = observation(cli, project, guest)
    require(info.get("phase") == info.get("wanted") == phase
            and not info.get("moving") and not info.get("arriving"),
            "A selected guest has not settled in the requested phase.")
    return boot, info.get("on"), info["shape"]


def metadata(cli, guest, path):
    encoded = base64.b64encode(path.encode()).decode("ascii")
    actual = vx(cli, "machine", "fs", "realpath", guest, path)
    require(actual.get("path") == encoded, "Use the canonical file path without links.")
    entry = vx(cli, "machine", "fs", "stat", guest, path)
    require(entry.get("path") == encoded and entry.get("type") == "file"
            and "symlink" not in entry and type(entry.get("size")) is int
            and 0 < entry["size"] <= MAX_BYTES,
            "Expected a regular file between 1 byte and 1 MiB.")
    return entry


def observe_resume(cli, project, guest, boot, shape, seconds):
    """Wait for two stable observations. Only the operator controls the guest."""
    deadline = time.monotonic() + seconds
    for target in ("hibernated", "running"):
        print("Waiting for observed state " + target + ".", file=sys.stderr, flush=True)
        while time.monotonic() < deadline:
            info, disk = observation(cli, project, guest)
            require(disk == boot and info["shape"] == shape,
                    "The guest configuration changed during observation.")
            states = ("running", "hibernated")
            require(info.get("phase") in states and info.get("wanted") in states,
                    "The guest left the hibernation and wake sequence.")
            if (info["phase"] == info["wanted"] == target
                    and not info.get("moving") and not info.get("arriving")):
                cluster(cli)
                require(time.monotonic() < deadline, "Timed out during the state check.")
                break
            time.sleep(min(1, max(0, deadline - time.monotonic())))
        else:
            raise Unverified("Timed out before both guest states were observed.")


def verify(cli, project, targets, expected, *, pinned_boot=None, watch_seconds=None):
    require(watch_seconds is None or (len(targets) == 1 and type(watch_seconds) is int
                                      and 1 <= watch_seconds <= 600),
            "Use one guest and a watch window of 1 to 600 seconds.")
    require(1 <= len(targets) <= 2 and project.strip() and
            re.fullmatch(r"[0-9a-fA-F]{64}", expected), "Check project, guest count and SHA-256.")
    for guest, path in targets:
        require(re.fullmatch(r"mch_[A-Za-z0-9_-]+", guest), "Use an exact machine ID.")
        require(path.startswith("/") and not any(part in ("", ".", "..") for part in path[1:].split("/"))
                and path.isprintable(), "Use a canonical absolute path.")
    require(len({guest for guest, _ in targets}) == len(targets), "Select distinct guests.")
    require(vx(cli, "version").get("release") == RELEASE, "Use the pinned vx release.")
    cluster(cli)
    before = [machine(cli, project, guest) for guest, _ in targets]
    require(pinned_boot is None or before[0][0] == pinned_boot, "The selected boot disk changed.")
    require(len({row[0] for row in before}) == len(targets), "Guests must have distinct boot disks.")
    sizes = []
    for guest, path in targets:
        entry = metadata(cli, guest, path)
        # The extra byte exposes growth. Piped vx output preserves binary bytes.
        data = vx(cli, "machine", "fs", "read", guest, path,
                  "--length", str(entry["size"] + 1), binary=True)
        require(len(data) == entry["size"] and metadata(cli, guest, path) == entry,
                "The file changed or the read was incomplete.")
        require(hashlib.sha256(data).hexdigest() == expected.lower(),
                "The artifact did not match the supplied SHA-256.")
        sizes.append(len(data))
    require(len(set(sizes)) == 1 and before == [machine(cli, project, g) for g, _ in targets],
            "The selected machines or artifact sizes changed.")
    cluster(cli)
    observed = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if watch_seconds is not None:
        boot, _, shape = before[0]
        observe_resume(cli, project, targets[0][0], boot, shape, watch_seconds)
        final = verify(cli, project, targets, expected, pinned_boot=boot)
        require(final["bytes"] == sizes[0], "Artifact length changed on wake.")
        return dict(final, beforeAt=observed, sameBootDisk=True,
                    phases=["running", "hibernated", "running"])
    return dict(observedAt=observed,
                cliRelease=RELEASE, clusterBuild=CLUSTER_BUILD, guests=len(targets),
                bytes=sizes[0], sha256=expected.lower(), match=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--cli", default="vx", help="Path to a trusted vx executable")
    parser.add_argument("--project", required=True, help="Exact project label on each guest")
    parser.add_argument("--machine", required=True, help="ID of an authorized running guest")
    parser.add_argument("--file", required=True, help="Absolute path of an approved sample file")
    parser.add_argument("--sha256", required=True, help="Expected hash from a separate receipt")
    parser.add_argument("--peer", help="ID of a second authorized guest")
    parser.add_argument("--peer-file", help="Alternate path on the second guest")
    parser.add_argument("--watch-resume", type=int, metavar="SECONDS",
                        help="Observe a separate operator's hibernate/wake, then recheck the same guest")
    args = parser.parse_args(argv)
    targets = [(args.machine, args.file)]
    if args.peer is not None:
        targets.append((args.peer, args.file if args.peer_file is None else args.peer_file))
    elif args.peer_file is not None:
        parser.error("--peer-file requires --peer")
    try:
        result = verify(args.cli, args.project, targets, args.sha256, watch_seconds=args.watch_resume)
    except Unverified as failure:
        print(str(failure), file=sys.stderr)
        return 1
    except (ValueError, AttributeError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        print("Readback unavailable. Check CLI access and guest state privately.", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
