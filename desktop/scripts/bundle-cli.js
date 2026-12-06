// Build the self-contained CLI on each target OS/architecture without copying user settings or credentials.
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const root = path.resolve(__dirname, "..", "..");
const uv = process.platform === "win32" ? "uv.exe" : "uv";
const args = [
  "run", "--with", "pyinstaller", "pyinstaller", "--noconfirm", "--clean", "--onedir", "--name", "freehand",
  "--distpath", "desktop/runtime", "--workpath", "desktop/.pyinstaller", "--specpath", "desktop/.pyinstaller",
  "--collect-all", "freehand", "--collect-all", "anthropic", "--collect-all", "prompt_toolkit", "--collect-all", "rich",
  "--hidden-import", "freehand.terminal_child", "--hidden-import", "freehand.winpty",
  "--hidden-import", "freehand.__main__", "desktop/bundle_entry.py",
];
execFileSync(uv, args, { cwd: root, stdio: "inherit" });

const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-bundle-"));
try {
  const binary = path.join(root, "desktop", "runtime", "freehand",
    process.platform === "win32" ? "freehand.exe" : "freehand");
  execFileSync(binary, ["--version"], { cwd: root, env: { ...process.env, FREEHAND_HOME: tmpHome }, stdio: "inherit" });
} finally {
  fs.rmSync(tmpHome, { recursive: true, force: true });
}
