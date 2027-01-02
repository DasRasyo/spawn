"""Offline contract and failure checks. No vx executable or network required."""
import base64
import contextlib
import hashlib
import io
import json
import subprocess
import unittest
from unittest.mock import patch

import virtax_readback as rb


class ReadbackTest(unittest.TestCase):
    def setUp(self):
        self.cli = "/path with spaces/vx"
        self.data = b"fixture\x00\xff\n"
        self.expected = hashlib.sha256(self.data).hexdigest()
        self.project = "private label"
        self.a, self.b = "mch_source", "mch_destination"
        self.path, self.other = "/workspace/sample one", "/workspace/sample two"
        self.targets = [(self.a, self.path), (self.b, self.other)]
        self.calls = []
        self.edit = lambda _args, response: response
        runner = patch.object(subprocess, "run", side_effect=self.run_vx)
        runner.start()
        self.addCleanup(runner.stop)

    def run_vx(self, cmd, **opts):
        self.assertEqual(cmd[0], self.cli)
        self.assertEqual(opts, dict(check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=15))
        args = cmd[1:]
        self.calls.append(args)
        if args == ["version", "--json"]:
            result = {"release": "0.1.28"}
        elif args == ["cluster", "version", "--json"]:
            result = {"build": "c4473dc9b62ba4b2", "differing": []}
        elif args[:2] == ["machine", "get"]:
            self.assertEqual(args[3:], ["--json"])
            result = dict(id=args[2], labels=dict(project=self.project), phase="running",
                          wanted="running", on="node-a",
                          shape=dict(devices=[dict(name="boot", kind="block", disk="disk-" + args[2])]))
        else:
            self.assertEqual(args[:2], ["machine", "fs"])
            self.assertIn((args[3], args[4]), self.targets)
            if args[2] == "read":
                self.assertEqual(args[5:], ["--length", str(len(self.data) + 1)])
                result = self.data
            else:
                self.assertIn(args[2], ("realpath", "stat"))
                self.assertEqual(args[5:], ["--json"])
                result = dict(path=base64.b64encode(args[4].encode()).decode())
                if args[2] == "stat":
                    result.update(type="file", size=len(self.data), modified="stable")
        result = self.edit(args, result)
        raw = result if isinstance(result, bytes) else json.dumps(result).encode()
        return subprocess.CompletedProcess(cmd, 0, stdout=raw)

    def verify(self):
        return rb.verify(self.cli, self.project, self.targets, self.expected)

    def test_two_stable_guests_and_distinct_paths(self):
        report = self.verify()
        self.assertEqual(report["guests"], 2)
        self.assertEqual(report["sha256"], self.expected)
        self.assertEqual(report["bytes"], len(self.data))
        self.assertTrue(report["match"])
        self.assertEqual(sum(c[:3] == ["machine", "fs", "read"] for c in self.calls), 2)
        for item in [self.a, self.b, self.path, self.project, "node-a", "disk-", "fixture"]:
            self.assertNotIn(item, json.dumps(report))

    def test_single_guest(self):
        self.targets.pop()
        self.expected = self.expected.upper()
        self.assertEqual(self.verify()["guests"], 1)

    def test_hibernated_observation_does_not_read_files(self):
        self.edit = lambda args, r: dict(r, phase="hibernated", wanted="hibernated", on=None)
        boot, worker, _ = rb.machine(self.cli, self.project, self.a, phase="hibernated")
        self.assertEqual(boot, "disk-" + self.a)
        self.assertIsNone(worker)
        self.assertEqual(self.calls, [["machine", "get", self.a, "--json"]])
        with self.assertRaises(rb.Unverified):
            rb.machine(self.cli, self.project, self.a)

    def test_observe_transition_without_reading_guest(self):
        self.edit = lambda args, r: dict(r, wanted="hibernated")
        info, boot = rb.observation(self.cli, self.project, self.a)
        self.assertEqual(boot, "disk-" + self.a)
        self.assertEqual(info["phase"], "running")
        self.assertEqual(info["wanted"], "hibernated")
        with self.assertRaises(rb.Unverified):
            rb.machine(self.cli, self.project, self.a)

    def test_pinned_boot_is_required_before_reading_a_file(self):
        with self.assertRaises(rb.Unverified):
            rb.verify(self.cli, self.project, self.targets, self.expected, pinned_boot="replaced")
        self.assertFalse(any(c[:2] == ["machine", "fs"] for c in self.calls))
        report = rb.verify(self.cli, self.project, self.targets, self.expected, pinned_boot="disk-" + self.a)
        self.assertTrue(report["match"])

    def test_no_reads_on_bad_input(self):
        for pair in [(self.a, self.other), ("--version", self.path), (self.b, "/../file"),
                     (self.b, "./file"), (self.b, "/file\n"), (self.b, "/a//b")]:
            self.targets[1] = pair
            with self.assertRaises(rb.Unverified):
                self.verify()
        self.targets.pop()
        self.expected = "z" * 64
        with self.assertRaises(rb.Unverified):
            self.verify()
        self.assertEqual(self.calls, [])

    def test_reject_incompatible_versions_before_guest_access(self):
        for field, bad in [("release", "0.1.23"), ("build", "0.1.28"), ("differing", ["another"])]:
            self.edit = lambda _, r: dict(r, **{field: bad}) if field in r else r
            with self.assertRaises(rb.Unverified):
                self.verify()
        self.assertFalse(any(c[0] == "machine" for c in self.calls))

    def test_wrong_guest_or_disk_prevents_file_access(self):
        for change in [dict(id=self.a), dict(labels={}), dict(phase="hibernated"),
                       dict(wanted="stopped"), dict(moving="node-b"), dict(arriving="node-a"),
                       dict(shape=dict(devices=[])),
                       dict(shape=dict(devices=[dict(name="boot", kind="block", disk="disk-" + self.a)]))]:
            self.edit = lambda args, r: dict(r, **change) if args[:3] == ["machine", "get", self.b] else r
            with self.assertRaises(rb.Unverified):
                self.verify()
        self.assertFalse(any(c[:2] == ["machine", "fs"] for c in self.calls))

    def test_refuse_indirection_irregular_and_oversized_files(self):
        for key, change in [("realpath", dict(path="changed")), ("stat", dict(path="elsewhere")),
                            ("stat", dict(type="directory")), ("stat", dict(symlink="other")),
                            ("stat", dict(size=0)), ("stat", dict(size=True)),
                            ("stat", dict(size=rb.MAX_BYTES + 1))]:
            self.edit = lambda args, r: dict(r, **change) if args[:3] == ["machine", "fs", key] else r
            with self.assertRaises(rb.Unverified):
                self.verify()
        self.assertFalse(any(c[:3] == ["machine", "fs", "read"] for c in self.calls))

    def test_corrupted_truncated_or_growing_destination(self):
        for bad in (self.data[:-1], self.data + b"+", b"!" + self.data[1:]):
            self.edit = lambda args, r: bad if args[:4] == ["machine", "fs", "read", self.b] else r
            with self.assertRaises(rb.Unverified):
                self.verify()

    def test_refuse_changed_metadata_host_or_cluster(self):
        for prefix, change in [(["machine", "fs", "stat", self.a], dict(modified="changed")),
                               (["machine", "get", self.a], dict(on="node-b")),
                               (["cluster", "version"], dict(differing=["another"]))]:
            self.calls.clear()
            def change_second(args, response):
                if args[:len(prefix)] == prefix and self.calls.count(args) == 2:
                    return dict(response, **change)
                return response
            self.edit = change_second
            with self.assertRaises(rb.Unverified):
                self.verify()

    def watch(self, phases, seconds=12):
        observations = iter(phases)
        now = [0.0]
        prior = self.edit

        def change(args, response):
            if args[:2] == ["machine", "get"]:
                phase = next(observations)
                if isinstance(phase, str):
                    phase = dict(phase=phase, wanted=phase)
                response.update(phase)
            return prior(args, response)

        self.edit = change
        with patch.object(rb.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(rb.time, "sleep", side_effect=lambda n: now.__setitem__(0, now[0] + n)), \
             contextlib.redirect_stderr(io.StringIO()):
            return rb.verify(self.cli, self.project, self.targets[:1], self.expected,
                             watch_seconds=seconds)

    def test_observe_resume_across_workers_and_recheck_content(self):
        report = self.watch(["running", "running", dict(wanted="hibernated"), "hibernated",
                             dict(phase="hibernated"), *[dict(on="node-b")] * 3])
        self.assertEqual(report["phases"], ["running", "hibernated", "running"])
        self.assertTrue(report["sameBootDisk"])
        self.assertEqual(report["sha256"], self.expected)
        self.assertEqual(sum(a[:3] == ["machine", "fs", "read"] for a in self.calls), 2)
        self.assertNotIn(self.a, json.dumps(report))

    def test_wanted_hibernation_alone_is_not_a_resume(self):
        with self.assertRaisesRegex(rb.Unverified, "Timed out"):
            self.watch(["running", "running", dict(wanted="hibernated"), "running"], seconds=2)
        self.assertEqual(sum(a[:3] == ["machine", "fs", "read"] for a in self.calls), 1)

    def test_resume_rejects_another_disk_or_a_stop(self):
        for bad in ("stopped", dict(shape=dict(devices=[dict(name="boot", kind="block", disk="other")]))):
            self.edit = lambda _args, response: response
            with self.assertRaises(rb.Unverified):
                self.watch(["running", "running", "hibernated", bad])

    def test_reject_changed_contents_after_resume(self):
        def corrupt(args, response):
            if args[:3] == ["machine", "fs", "read"] and self.calls.count(args) == 2:
                return b"!" + response[1:]
            return response
        self.edit = corrupt
        with self.assertRaisesRegex(rb.Unverified, "did not match"):
            self.watch(["running", "running", "hibernated", "running", "running", "running"])

    def test_watch_arguments_checked_before_any_calls(self):
        for targets, seconds in [(self.targets, 60), (self.targets[:1], 0), (self.targets[:1], 601)]:
            with self.assertRaises(rb.Unverified):
                rb.verify(self.cli, self.project, targets, self.expected, watch_seconds=seconds)
        self.assertEqual(self.calls, [])

    def test_cli_failure_and_invalid_output_are_redacted(self):
        args = ["--cli", self.cli, "--project", self.project, "--machine", self.a,
                "--file", self.path, "--sha256", self.expected]
        for error in (subprocess.TimeoutExpired(self.a, 15), subprocess.CalledProcessError(1, self.a),
                      OSError(self.a), None):
            def fail(_args, _response):
                if error:
                    raise error
                return self.a.encode()
            self.edit = fail
            output, diagnostic = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(diagnostic):
                self.assertEqual(rb.main(args), 2)
            self.assertEqual(output.getvalue(), "")
            self.assertNotIn(self.a, diagnostic.getvalue())


if __name__ == "__main__":
    unittest.main()
