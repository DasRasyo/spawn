// Run the SPAWN provider against virtax/testing via the SDK. Never opens a real VM.
import assert from "node:assert/strict";
import { createHash, randomBytes } from "node:crypto";
import { createInterface } from "node:readline";
import { machineSpec, readAll } from "../src/conformance.ts";
import { isFault } from "../src/provider.ts";
import { wireBench } from "../src/testing/virtax-wire.ts";

const op = () => "op_" + randomBytes(12).toString("hex");
const digest = data => createHash("sha256").update(data).digest("hex");
const args = process.argv.slice(2);
assert.ok(!args.length || (args.length === 1 && args[0] === "--step"), "Use --step or no arguments");
const terminal = args.length ? createInterface({ input: process.stdin }) : null;
const lines = terminal?.[Symbol.asyncIterator]();
async function record(event, evidence) {
  console.log(JSON.stringify({ source: "virtax/testing", event, ...evidence }));
  if (lines && event !== "cleanup") assert.equal((await lines.next()).done, false, "demo interrupted");
}

const bench = await wireBench();
try {
  const spec = machineSpec();
  const operation = op();
  const dropped = bench.loseAnswer(2, "after");
  await assert.rejects(bench.provider.ensure(spec, operation), e => isFault(e, "unclear", "unreachable"));
  assert.ok(dropped());
  await record("reply-lost", { afterMutation: 2, disposition: "unknown" });

  const host = await bench.again();
  const made = await host.ensure(spec, operation);
  const resources = await bench.left(spec.computer_id);
  assert.equal(made.state, "running");
  assert.equal(made.facts.workspace_attached, true);
  assert.deepEqual(resources, { machines: 1, disks: 2, networks: 1 });
  await record("reconciled", { ...resources, state: made.state });

  const note = Buffer.from("Assembly drawing " + randomBytes(16).toString("hex") + "\n");
  const file = "/workspace/drawing.txt";
  const read = async (provider, target) => Buffer.from(await provider.files.read(target, file, 0, 4096));
  await host.files.write(spec, file, note);
  assert.deepEqual(await read(host, spec), note);
  await record("saved", { bytes: note.length, sha256: digest(note) });

  const asleep = await host.sleep(spec, op());
  assert.equal(asleep.state, "asleep");
  await record("sleep", { state: asleep.state });
  const fresh = await bench.again();
  const awake = await fresh.wake(spec, op());
  assert.ok(made.boot);
  assert.equal(awake.boot, made.boot);
  assert.equal(awake.state, "running");
  const restored = await read(fresh, spec);
  assert.deepEqual(restored, note);
  await record("resumed", { state: awake.state, sameBoot: true, sha256: digest(restored) });

  const command = { command_id: "cmd_" + randomBytes(12).toString("hex"),
    words: ["sh", "-c", "echo ran >> count"], cwd: "/workspace", user: "room" };
  const result = await readAll(await fresh.startCommand(spec, command));
  assert.deepEqual(result.end, { code: 0 });
  await assert.rejects((await bench.again()).startCommand(spec, command), e => isFault(e, "taken"));
  const count = Buffer.from(await fresh.files.read(spec, "/workspace/count", 0, 4096)).toString();
  assert.equal(count, "ran\n");
  await record("duplicate-refused", { attempts: 2, appendedLines: count.trim().split("\n").length });

  const next = { ...spec, generation: 2, workspace: "keep" };
  const changed = await fresh.ensure(next, op());
  assert.equal(changed.generation, 2);
  await assert.rejects(fresh.files.write(spec, file, Buffer.from("late write")), e => isFault(e, "stale"));
  const kept = await read(fresh, next);
  assert.deepEqual(kept, note);
  await record("old-generation-refused", { generation: changed.generation, sha256: digest(kept) });

  await fresh.remove(next, op());
  const remaining = await bench.left(spec.computer_id);
  assert.deepEqual(remaining, { machines: 0, disks: 0, networks: 0 });
  await record("cleanup", remaining);
} finally {
  terminal?.close();
  await bench.close();
}
