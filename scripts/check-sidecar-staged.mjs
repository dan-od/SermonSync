#!/usr/bin/env node
// SS-089: refuse to bundle an installer that has no sidecar in it.
//
// src-tauri/resources/{sidecar,whisper} are committed as empty directories so a
// fresh clone can run `tauri dev`, which needs no frozen sidecar. That removes
// the build error, but it also removes the thing that used to make a release
// build fail when the staging step had been skipped: the bundle would succeed
// and ship an app whose sidecar simply is not there.
//
// This runs as beforeBundleCommand, so it guards every release target on every
// platform and never runs for dev.
import { existsSync, readdirSync, statSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

// CI's build-windows job bundles deliberate placeholders: its purpose is to
// prove the Rust compile and the bundle step still work, not to produce a
// shippable installer. That job opts out explicitly, and the workflow sets this
// only for non-tag builds, so a release tag still fails loudly.
if (process.env.SERMONSYNC_ALLOW_UNSTAGED_BUNDLE === "1") {
  console.warn(
    "check-sidecar-staged: SERMONSYNC_ALLOW_UNSTAGED_BUNDLE=1 — not checking for a\n" +
      "                      staged sidecar. The bundle this produces is for build\n" +
      "                      verification only and MUST NOT be distributed.",
  );
  process.exit(0);
}

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const resources = join(root, "src-tauri", "resources");
const exe = process.platform === "win32" ? "python-sidecar.exe" : "python-sidecar";
const sidecarExe = join(resources, "sidecar", exe);

const staged = (dir) => {
  if (!existsSync(dir)) return [];
  return readdirSync(dir).filter((name) => name !== ".gitkeep");
};

const problems = [];

if (!existsSync(sidecarExe) || !statSync(sidecarExe).isFile()) {
  problems.push(`missing the frozen sidecar: ${sidecarExe}`);
}
if (staged(join(resources, "whisper")).length === 0) {
  problems.push(`no Whisper model staged in ${join(resources, "whisper")}`);
}

if (problems.length > 0) {
  const stage =
    process.platform === "win32"
      ? "npm run build:sidecar:windows"
      : "npm run build:sidecar";
  console.error("error: refusing to bundle an installer without a sidecar.");
  for (const problem of problems) console.error(`       - ${problem}`);
  console.error(`       Stage it first with \`${stage}\`, then build again.`);
  process.exit(1);
}

console.log("check-sidecar-staged: sidecar and Whisper model are staged.");
