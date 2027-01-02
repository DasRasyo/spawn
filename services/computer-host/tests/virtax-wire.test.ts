import assert from "node:assert/strict";
import test from "node:test";
import { CONFORMANCE, type Bench } from "../src/conformance.ts";
import { TESTED_VIRTAX, VirtaxProvider } from "../src/providers/virtax.ts";
import { wireBench } from "../src/testing/virtax-wire.ts";

/* On virtax's own SDK and its own stand-in for a cluster. Without the package
 * there is nothing to run, which is fine on a computer that hasn't installed
 * it, and never fine in the repository's checks. */
const installed = await import("virtax/testing").then(() => true, () => false);
const skip = !installed && !process.env["CI"] ? "virtax isn't installed (npm ci)" : false;

test("the SDK is the version that this code says it was tested with", { skip }, async () => {
  const { readFile } = await import("node:fs/promises");
  for (const name of ["computer-host", "computer-gateway"]) {
    const lock = JSON.parse(await readFile(new URL(`../../${name}/package-lock.json`, import.meta.url), "utf8"));
    assert.equal(lock.packages["node_modules/virtax"].version, TESTED_VIRTAX.at(-1), name);
  }
});

test("cluster support follows the manifest build, independent of the SDK release string", { skip }, async () => {
  const { control } = await import("virtax/testing");
  const { connect } = await import("virtax");
  const current = "c4473dc9b62ba4b2";
  const previous = "517bf4dd52412aa4";
  const version = { build: current, differing: [] as string[], rules: 15 };
  const plane = await control({ handlers: { "Cluster.Version": () => version } });
  try {
    const client = await connect({ endpoint: "control.test", apiKey: "test-only" });
    try {
      const provider = new VirtaxProvider(client);
      assert.deepEqual(await provider.version(), { version: current, supported: true });
      version.differing = ["worker-1"];
      assert.deepEqual(await provider.version(), { version: current, supported: false });
      version.differing = [];
      for (const build of ["", "0.1.28", "fake", "c4473dc9b62ba4b3"]) {
        version.build = build;
        assert.deepEqual(await provider.version(), { version: build, supported: false });
      }
      version.build = previous;
      version.rules = 12;
      assert.deepEqual(await provider.version(), { version: previous, supported: true });
      assert.equal((await new VirtaxProvider(client, { tested: [current] }).version()).supported, false);
    } finally { await client.close(); }
  } finally { await plane.close(); }
});

for (const one of CONFORMANCE) test(`virtax, its own stand-in: ${one.name}`, { skip }, async () => {
  // All clients of one process reach the newest stand-in, so there is one at a time.
  let open: Bench | null = null;
  try { await one.run(async () => { await open?.close(); return (open = await wireBench()); }); } finally { await (open as Bench | null)?.close(); }
});
