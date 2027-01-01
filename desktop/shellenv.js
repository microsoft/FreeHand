// The environment a graphical launch does not get from a terminal's startup files.
//
// On macOS and many Linux desktops an app opened from the Dock, Finder or a launcher inherits the session's
// minimal environment, not the variables exported by ~/.zshrc, ~/.zprofile or ~/.bashrc. The service Freehand
// starts needs those variables (an API key in a gateway's variable, for one). Read them once from the person's
// own login shell; never print or persist them.
"use strict";

const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const TIMEOUT_MS = 5000;
const MAX_OUTPUT = 2 * 1024 * 1024;
const NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

function executable(file) {
  try {
    if (!path.isAbsolute(file)) return false;
    fs.accessSync(file, fs.constants.X_OK);
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
}

function shellPath(env) {
  let accountShell = "";
  try { accountShell = os.userInfo().shell || ""; } catch { /* no passwd entry */ }
  const candidates = [
    env.SHELL,
    accountShell,
    process.platform === "darwin" ? "/bin/zsh" : "/bin/bash",
    "/bin/sh",
  ];
  return candidates.find((candidate) => typeof candidate === "string" && executable(candidate)) || null;
}

function parseEnvironment(text, start, end) {
  const from = text.indexOf(start);
  if (from < 0) return {};
  const to = text.indexOf(end, from + start.length);
  if (to < 0) return {};
  let block = text.slice(from + start.length, to);
  block = block.replace(/^\r?\n/, "").replace(/\r?\n$/, "");
  const entries = block.includes("\0") ? block.split("\0") : block.split(/\r?\n/);
  const found = {};
  for (const entry of entries) {
    if (!entry || entry === "\n" || entry === "\r\n") continue;
    const at = entry.indexOf("=");
    if (at <= 0) continue;
    const name = entry.slice(0, at);
    if (!NAME.test(name) || name === "__proto__") continue;
    found[name] = entry.slice(at + 1);
  }
  return found;
}

// Resolve to the exported environment, or {} when the shell cannot be read. A shell startup file can be slow,
// noisy or broken; none of that may keep Freehand from starting. onTimeout says that it was given up as too slow.
function loginShellEnvironment({ env = process.env, platform = process.platform, shell = null,
                                 timeoutMs = TIMEOUT_MS, onTimeout = () => {}, spawn: run = spawn } = {}) {
  if (platform === "win32") return Promise.resolve({});
  const chosen = shell || shellPath(env);
  if (!chosen) return Promise.resolve({});
  const nonce = `${process.pid}_${Date.now()}_${Math.random().toString(16).slice(2)}`;
  const start = `__FREEHAND_ENV_BEGIN_${nonce}__`;
  const end = `__FREEHAND_ENV_END_${nonce}__`;
  // env -0 preserves newlines in values. Some systems' env has no -0; the newline form still carries ordinary keys.
  const command = `printf '%s\\n' '${start}'; env -0 2>/dev/null || env; printf '\\n%s\\n' '${end}'`;
  const childEnv = { ...env, TERM: env.TERM || "dumb" };
  let child;
  try {
    child = run(chosen, ["-ilc", command], {
      cwd: env.HOME || os.homedir(), env: childEnv, stdio: ["ignore", "pipe", "pipe"], windowsHide: true,
      detached: true,                                  // a process group of its own, for stop() to end
    });
  } catch {
    return Promise.resolve({});
  }
  // An interactive shell ignores SIGTERM, and what a startup file is waiting for would outlive the shell.
  const stop = () => {
    try { process.kill(-child.pid, "SIGKILL"); } catch {
      try { child.kill("SIGKILL"); } catch { /* already gone */ }
    }
  };
  return new Promise((resolve) => {
    const chunks = [];
    let size = 0;
    let settled = false;
    let timer = null;
    const done = (value) => {
      if (settled) return;
      settled = true;
      if (timer) clearTimeout(timer);
      resolve(value);
    };
    child.on("error", () => done({}));
    child.stdout.on("data", (chunk) => {
      size += chunk.length;
      if (size > MAX_OUTPUT) {
        stop();
        done({});
        return;
      }
      chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
    });
    child.stderr.on("data", () => { /* a startup file's warnings are not ours to show */ });
    child.on("close", (code) => {
      done(code === 0 ? parseEnvironment(Buffer.concat(chunks).toString("utf8"), start, end) : {});
    });
    timer = setTimeout(() => {
      stop();
      onTimeout();
      done({});
    }, timeoutMs);
  });
}

// The app's own launch environment wins; the shell only fills what the graphical launch did not provide.
function mergeShellEnvironment(current, shell) {
  const merged = { ...current };
  for (const [name, value] of Object.entries(shell || {})) {
    if (typeof value !== "string" || !NAME.test(name) || name === "__proto__") continue;
    if (!Object.prototype.hasOwnProperty.call(merged, name) || merged[name] === "") merged[name] = value;
  }
  return merged;
}

module.exports = { loginShellEnvironment, mergeShellEnvironment };
