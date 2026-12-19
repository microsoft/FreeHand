#!/usr/bin/env node
// Build the self-contained CLI for the desktop package on this OS. Never copy a developer's home, settings or
// credentials into the bundle. It mirrors bundle-cli.sh so `npm run dist` also works on Windows, where npm runs
// scripts with cmd.exe and `sh` is not guaranteed.
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const root = path.resolve(__dirname, "..", "..");
const dist = path.join(root, "desktop", "runtime");
const work = path.join(root, "desktop", ".pyinstaller");
const entry = path.join(root, "desktop", "bundle_entry.py");
const executable = path.join(dist, "freehand", process.platform === "win32" ? "freehand.exe" : "freehand");

const args = ["run", "--with", "pyinstaller", "pyinstaller", "--noconfirm", "--clean", "--onedir", "--name", "freehand",
  "--distpath", dist, "--workpath", work, "--specpath", work,
  "--collect-all", "freehand", "--collect-all", "anthropic", "--collect-all", "prompt_toolkit", "--collect-all", "rich",
  "--hidden-import", "freehand.terminal_child", "--hidden-import", "freehand.__main__", entry];

const build = spawnSync("uv", args, { cwd: root, stdio: "inherit", env: process.env });
if (build.error) {
  console.error(`Could not run uv: ${build.error.message}`);
  process.exit(1);
}
if (build.status !== 0) process.exit(build.status ?? 1);

// Start the frozen CLI once with a throw-away home: it proves the bundle imports and knows its version.
const home = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-desktop-bundle-"));
const check = spawnSync(executable, ["--version"], {
  cwd: root, stdio: "inherit", env: { ...process.env, FREEHAND_HOME: home },
});
fs.rmSync(home, { recursive: true, force: true });
if (check.error) {
  console.error(`The bundled CLI did not run: ${check.error.message}`);
  process.exit(1);
}
process.exit(check.status ?? 1);
