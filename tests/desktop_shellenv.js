"use strict";
// The desktop launcher's login-shell environment: parsed without reading the developer's own shell files.
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { loginShellEnvironment, mergeShellEnvironment } = require("../desktop/shellenv");

const POSIX = { env: {}, platform: "linux", shell: "/bin/sh" };   // the same on a Windows host

function markers(command) {
  return [command.match(/__FREEHAND_ENV_BEGIN_[^']+__/)[0], command.match(/__FREEHAND_ENV_END_[^']+__/)[0]];
}

function shell(output, { code = 0, timeout = false, failure = null } = {}) {
  const seen = { calls: [], killed: [] };
  seen.spawn = (file, args, options) => {
    seen.calls.push({ file, args, options });
    const child = new EventEmitter();
    child.stdout = new EventEmitter();
    child.stderr = new EventEmitter();
    child.kill = (signal) => seen.killed.push(signal);
    queueMicrotask(() => {
      if (failure) { child.emit("error", failure); return; }
      if (timeout) return;
      const text = typeof output === "function" ? output(...markers(args[1])) : output;
      child.stdout.emit("data", Buffer.from(text));
      child.emit("close", code);
    });
    return child;
  };
  return seen;
}

async function check() {
  {
    process.env.TEST_ONLY_SECRET = "do not put this in a command";
    const fake = shell((start, end) =>
      `startup banner\n${start}\nGOOD=one\0MULTI=two\nlines\0EMPTY=\0BAD-NAME=x\0__proto__=polluted\n${end}\n`);
    const env = await loginShellEnvironment({
      env: { HOME: "/home/person", PATH: "/bin", TEST_ONLY_SECRET: "do not put this in a command" },
      platform: "darwin", shell: "/fake/zsh", spawn: fake.spawn,
    });
    assert.deepEqual(env, { GOOD: "one", MULTI: "two\nlines", EMPTY: "" });
    assert.equal(fake.calls.length, 1);
    const [{ file, args, options }] = fake.calls;
    assert.equal(file, "/fake/zsh");
    assert.deepEqual(args.slice(0, 1), ["-ilc"]);
    assert.ok(!args[1].includes("do not put this in a command"), "no environment value may be put in the command");
    assert.equal(options.cwd, "/home/person");
    assert.equal(options.stdio[0], "ignore");
    assert.equal(options.env.TERM, "dumb");
    assert.equal(options.env.TEST_ONLY_SECRET, "do not put this in a command");
  }
  {
    const fake = shell((start, end) => `${start}\nONE=1\nTWO=a=b\n\n${end}\n`);
    const env = await loginShellEnvironment({ ...POSIX, spawn: fake.spawn });
    assert.deepEqual(env, { ONE: "1", TWO: "a=b" }, "a shell whose env lacks -0 still contributes ordinary keys");
  }
  {
    const fake = shell("no markers here");
    assert.deepEqual(await loginShellEnvironment({ ...POSIX, spawn: fake.spawn }), {});
  }
  {
    const fake = shell((start, end) => `${start}\nGOOD=one\n${end}\n`, { code: 1 });
    assert.deepEqual(await loginShellEnvironment({ ...POSIX, spawn: fake.spawn }), {});
  }
  {
    const fake = shell("", { timeout: true });
    let slow = 0;
    assert.deepEqual(await loginShellEnvironment({ ...POSIX, spawn: fake.spawn, timeoutMs: 10,
      onTimeout: () => { slow++; } }), {});
    assert.deepEqual(fake.killed, ["SIGKILL"]);
    assert.equal(slow, 1);
  }
  if (process.platform !== "win32") {                  // a real interactive shell, stuck in its startup file
    const home = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-shell-")), pids = path.join(home, "pids");
    const alive = (pid) => { try { process.kill(pid, 0); return true; } catch { return false; } };
    try {
      const fake = path.join(home, "shell");
      fs.writeFileSync(fake, `#!/bin/sh\ntrap '' TERM\nsleep 60 &\necho $$ $! > '${pids}'\nwait\n`, { mode: 0o755 });
      const env = await loginShellEnvironment({ env: { HOME: home, PATH: process.env.PATH }, shell: fake,
        timeoutMs: 1500 });
      assert.deepEqual(env, {});
      const started = fs.readFileSync(pids, "utf8").trim().split(" ").map(Number);
      assert.equal(started.length, 2);
      for (let i = 0; i < 100 && started.some(alive); i++) await new Promise((done) => setTimeout(done, 20));
      assert.deepEqual(started.filter(alive), [], "neither the shell nor its command may be left running");
    } finally { fs.rmSync(home, { recursive: true, force: true }); }
  }
  {
    const fake = shell("", { failure: new Error("missing shell") });
    assert.deepEqual(await loginShellEnvironment({ ...POSIX, spawn: fake.spawn }), {});
  }
  {
    const fake = shell("");
    assert.deepEqual(await loginShellEnvironment({ env: {}, platform: "win32", shell: "/bin/sh", spawn: fake.spawn }), {});
    assert.equal(fake.calls.length, 0);
  }
  {
    const current = { PATH: "/from-launch", EMPTY: "", SECRET: "explicit" };
    const merged = mergeShellEnvironment(current, { PATH: "/from-shell", EMPTY: "filled", SECRET: "stale", NEW: "added" });
    assert.deepEqual(merged, { PATH: "/from-launch", EMPTY: "filled", SECRET: "explicit", NEW: "added" });
    assert.deepEqual(current, { PATH: "/from-launch", EMPTY: "", SECRET: "explicit" }, "must not change the app environment");
  }
}
process.exitCode = 1;                                  // until every check has run: Node exits quietly on a lost promise
check().then(() => { process.exitCode = 0; console.log("ok"); }).catch((error) => { console.error(error); });
