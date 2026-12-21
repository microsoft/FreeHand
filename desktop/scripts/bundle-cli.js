#!/usr/bin/env node
// Build on each target OS/architecture. Never copy a developer's home, settings or credentials into the bundle.
const { spawnSync } = require("node:child_process");
const { resolve, join } = require("node:path");
const { tmpdir } = require("node:os");
const { mkdtempSync, rmSync } = require("node:fs");

const repoRoot = resolve(__dirname, "../..");

const args = [
  "run", "--with", "pyinstaller", "pyinstaller",
  "--noconfirm", "--clean", "--onedir", "--name", "freehand",
  "--distpath", "desktop/runtime",
  "--workpath", "desktop/.pyinstaller",
  "--specpath", "desktop/.pyinstaller",
  "--collect-all", "freehand",
  "--collect-all", "anthropic",
  "--collect-all", "prompt_toolkit",
  "--collect-all", "rich",
  "--hidden-import", "freehand.terminal_child",
  "--hidden-import", "freehand.__main__",
  "desktop/bundle_entry.py"
];

const result = spawnSync("uv", args, { cwd: repoRoot, stdio: "inherit" });
if (result.status !== 0) {
  process.exit(result.status ?? 1);
}

const tempDir = mkdtempSync(join(tmpdir(), "freehand-cli-test-"));
try {
  // The check runs against a throwaway home so a developer's real settings are never read or written.
  const exe = join(repoRoot, "desktop", "runtime", "freehand",
    process.platform === "win32" ? "freehand.exe" : "freehand");
  const versionResult = spawnSync(exe, ["--version"], {
    cwd: repoRoot,
    stdio: "inherit",
    env: { ...process.env, FREEHAND_HOME: tempDir },
  });
  if (versionResult.status !== 0) {
    process.exit(versionResult.status ?? 1);
  }
} finally {
  rmSync(tempDir, { recursive: true, force: true });
}
