// Optional compatibility check. A real vx talks only to the SDK's loopback test plane.
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { control } from "virtax/testing";

const script = fileURLToPath(new URL("./virtax_readback.py", import.meta.url));
const fixture = Buffer.concat([Buffer.from("demo\0\xff\n", "latin1"), Buffer.alloc(150_000, 37)]);
const digest = createHash("sha256").update(fixture).digest("hex");
const path = "/workspace/test artifact.bin";
const ids = ["mch_112233445566778899aa", "mch_882233445566778899aa"];
const address = "127.0.0.1";
// vx uses port 7400. If it is occupied, binding fails before we invoke the CLI.
const plane = await control({
  address, port: 7400,
  handlers: { "Cluster.Version": () => ({ build: "c4473dc9b62ba4b2", differing: [], rules: 15 }) },
});
let home;
try {
  home = await mkdtemp(join(tmpdir(), "virtax-readback-"));
  for (const id of ids) {
    plane.state.machines.set(id, {
      id, labels: { project: "fixture" }, phase: "PHASE_RUNNING", wanted: "PHASE_RUNNING",
      shape: { cpus: 2, memory: 1_048_576, devices: [{ block: { name: "boot", disk: "dsk_" + id.slice(4) } }] },
    });
    plane.files(id).set(path, {
      type: "ENTRY_TYPE_FILE", bytes: Buffer.from(fixture), modified: { seconds: 1_767_225_600, nanos: 0 },
    });
  }
  const run = (options = ["--peer", ids[1]]) => promisify(execFile)("python3", [
    "-B", script, "--cli", process.argv[2] ?? "vx", "--project", "fixture", "--machine", ids[0],
    ...options, "--file", path, "--sha256", digest,
  ], {
    env: { HOME: home, PATH: process.env.PATH, VIRTAX_API: address, VIRTAX_API_KEY: "loopback-only" },
    timeout: 30_000,
  });
  const report = JSON.parse((await run()).stdout);
  assert.equal(report.match, true);
  assert.equal(report.guests, 2);
  assert.equal(report.bytes, fixture.length);
  assert.equal(report.sha256, digest);
  plane.files(ids[1]).get(path).bytes[0] ^= 1;
  await assert.rejects(run(), error =>
    error.code === 1 && error.stdout === "" && error.stderr.includes("did not match"));
  // Only the fixture changes power. The CLI under test must observe both
  // stable phases and read the file again before reporting a match.
  const watch = run(["--watch-resume", "30"]);
  const guest = plane.state.machines.get(ids[0]);
  let progress = "";
  watch.child.stderr.setEncoding("utf8").on("data", text => {
    progress += text;
    if (progress.includes("state running.")) guest.phase = guest.wanted = "PHASE_RUNNING";
    else if (progress.includes("state hibernated.")) guest.phase = guest.wanted = "PHASE_HIBERNATED";
  });
  const resumed = JSON.parse((await watch).stdout);
  assert.deepEqual(resumed.phases, ["running", "hibernated", "running"]);
  assert.equal(resumed.sameBootDisk, true);
  assert.equal(resumed.sha256, digest);
  assert.equal(resumed.bytes, fixture.length);
  const allowed = new Set(["Cluster.Leadership", "Cluster.Version", "Machine.Get", "Fs.Realpath", "Fs.Stat", "Fs.Read"]);
  assert.ok(plane.server.calls.every(call => allowed.has(call.method)));
  const reads = plane.server.calls.filter(call => call.method === "Fs.Read");
  assert.deepEqual(reads.map(call => call.request.machine), [...ids, ...ids, ids[0], ids[0]]);
  assert.ok(reads.every(call => Number(call.request.length) === fixture.length + 1));
  console.log("SDK test plane: two matching guest files and resume passed, a changed copy failed. Only read RPCs observed.");
} finally {
  await plane.close();
  if (home) await rm(home, { recursive: true, force: true });
}
