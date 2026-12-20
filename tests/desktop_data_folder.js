"use strict";
// Run the real desktop data-folder handlers without Electron, a daemon, or any model API: a chosen folder reaches
// every service start, a copy happens after the old service stops, and a running task is never interrupted.
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs"), os = require("node:os"), path = require("node:path"), vm = require("node:vm");
const root = path.join(__dirname, "..", "desktop");
const source = fs.readFileSync(path.join(root, "main.js"), "utf8");
const plain = (value) => JSON.parse(JSON.stringify(value));

function harness(userData, env) {
  const h = { events: [], starts: [], opened: [], questions: [], answers: [], nextPick: null, busy: false,
              windows: [] };
  const nativeTheme = { themeSource: "system", shouldUseDarkColors: false };
  const renderer = vm.createContext({
    document: { body: { inert: false }, documentElement: { lang: "en" } }, notice() {},
    keepDraft() { h.events.push("keep"); }, saveDrafts() {},
    window: { freehandStorage: { flush: async () => true } },
  });
  class FakeWindow extends EventEmitter {
    constructor() {
      super();
      h.windows.push(this);
      if (!h.window) h.window = this;
      this.webContents = new EventEmitter();
      this.webContents.setWindowOpenHandler = () => {};
      this.webContents.getURL = () => this.url;
      this.webContents.executeJavaScript = async (script) => vm.runInContext(script, renderer);
    }
    async loadURL(url) {
      const page = new URL(url);
      page.search = "";
      this.url = page.href;
      this.webContents.emit("did-finish-load");
    }
    show() {}
    isDestroyed() { return false; }
  }
  const handlers = {};
  const context = vm.createContext({
    __dirname: root, URL, AbortSignal, process: { env: { ...env }, platform: process.platform },
    setTimeout(fn, ms) { if (ms === 750) { return setTimeout(fn, 0); } return 0; }, clearTimeout() {},
    setInterval() { return 0; },
    async fetch(url) {
      const route = new URL(url).pathname;
      if (route === "/api/ping") {
        h.events.push("ping");
        return { ok: true, json: async () => ({ busy: h.busy }) };
      }
      if (route === "/api/shutdown") {
        h.events.push("shutdown");
        return { ok: true, json: async () => ({}) };
      }
      if (route === "/api/workbench/state") return { ok: true, json: async () => ({}) };
      throw new Error("Unexpected service route: " + route);
    },
    require(name) {
      if (name === "electron") return {
        app: { isPackaged: true, getPath: () => userData, requestSingleInstanceLock: () => false,
               quit() {}, setAppUserModelId() {} },
        BrowserWindow: FakeWindow,
        nativeTheme,
        ipcMain: { handle(name, fn) { handlers[name] = fn; }, on() {} },
        dialog: {
          async showOpenDialog() { return h.nextPick || { canceled: true, filePaths: [] }; },
          async showMessageBox(_win, options) {
            h.questions.push(options);
            return { response: h.answers.shift() ?? 2 };
          },
        },
        shell: { async openPath(folder) { h.opened.push(folder); return ""; }, openExternal() {} },
      };
      if (name === "node:fs") return fs;
      if (name === "node:os") return os;
      if (name === "node:path") return path;
      if (name === "node:child_process") return { spawn(bin, args, options) {
        h.starts.push(options);
        h.events.push("start");
        const child = new EventEmitter();
        child.stdout = new EventEmitter();
        child.stderr = new EventEmitter();
        child.kill = () => {};
        const n = h.starts.length;
        queueMicrotask(() => {
          child.stdout.emit("data", JSON.stringify({ url: `http://127.0.0.1:${9000 + n}/?token=t${n}`,
            stale: false }) + "\n");
          child.emit("exit", 0);
        });
        return child;
      } };
      if (name === "./package.json") return { freehandDevelopment: true };
      if (name === "./notice") return { createNotices: () => ({ close() {}, clear() {} }) };
      if (name === "./recovery") return { read: () => ({}), ack() {} };
      throw new Error(`Unexpected dependency: ${name}`);
    },
  });
  vm.runInContext(source, context, { timeout: 1000 });
  h.handlers = handlers;
  h.nativeTheme = nativeTheme;
  h.launch = () => context.launchWithRecovery();
  h.event = () => ({ sender: h.window.webContents,
    senderFrame: { url: vm.runInContext("allowedOrigin", context) + "/" } });
  h.state = () => JSON.parse(fs.readFileSync(path.join(userData, "state.json"), "utf8"));
  return h;
}

async function main() {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-data-folder-"));
  try {
    const userData = path.join(base, "userdata");
    const oldHome = path.join(base, "old-home");
    fs.mkdirSync(userData, { recursive: true });
    fs.mkdirSync(path.join(oldHome, "sessions", "s1"), { recursive: true });
    fs.mkdirSync(path.join(oldHome, "worktrees", "w"), { recursive: true });
    fs.mkdirSync(path.join(oldHome, "trash"), { recursive: true });
    fs.writeFileSync(path.join(oldHome, "config.json"), '{"model":"x"}\n');
    fs.writeFileSync(path.join(oldHome, "auth.json"), '{"token":"test-only"}\n');
    fs.writeFileSync(path.join(oldHome, "sessions", "s1", "messages.json"), "[]\n");
    fs.writeFileSync(path.join(oldHome, "worktrees", "w", ".git"), "gitdir: /old\n");
    fs.writeFileSync(path.join(oldHome, "web.json"), "{}\n");
    fs.writeFileSync(path.join(oldHome, "web.log"), "log\n");
    fs.writeFileSync(path.join(oldHome, "trash", "a.txt"), "x\n");

    const h = harness(userData, { FREEHAND_BIN: "/fake/freehand", FREEHAND_HOME: oldHome });
    await h.launch();
    assert.equal(h.nativeTheme.themeSource, "system");
    await h.handlers["set-theme"](h.event(), "dark");
    assert.equal(h.nativeTheme.themeSource, "dark");
    assert.throws(() => h.handlers["set-theme"]({}, "light"), /Untrusted window/);
    await h.handlers["set-theme"](h.event(), "purple");
    assert.equal(h.nativeTheme.themeSource, "dark", "an unknown theme is ignored");
    const beforeWindows = h.windows.length;
    assert.equal(await h.handlers["open-session-window"](h.event(), "s1"), true);
    assert.equal(h.windows.length, beforeWindows + 1, "a side chat gets its own window");
    assert.equal(new URL(h.windows.at(-1).url).hash, "#s1");
    assert.throws(() => h.handlers["open-session-window"]({}, "s1"), /Untrusted window/);
    assert.equal(h.starts[0].env.FREEHAND_HOME, oldHome, "a service inherits FREEHAND_HOME when no folder is saved");
    assert.deepEqual(plain(await h.handlers["data-folder"](h.event())),
      { path: oldHome, default: oldHome, custom: false });
    assert.throws(() => h.handlers["data-folder"]({}), /Untrusted window/);

    // switch to an empty folder without copying: the folder is remembered and passed to the new service
    const plainHome = path.join(base, "plain-home");
    h.nextPick = { canceled: false, filePaths: [plainHome] };
    h.answers = [1];
    let result = await h.handlers["choose-data-folder"](h.event());
    assert.equal(result.changed, true);
    assert.equal(result.path, plainHome);
    assert.equal(h.state().home, plainHome);
    assert.equal(fs.existsSync(plainHome), false, "switching without copying creates nothing");
    assert.equal(h.starts.at(-1).env.FREEHAND_HOME, plainHome);
    assert.ok(h.events.includes("shutdown"));
    assert.equal((await h.handlers["data-folder"](h.event())).custom, true);

    await h.handlers["open-data-folder"](h.event());
    assert.deepEqual(Array.from(h.opened), [plainHome]);
    assert.equal(fs.statSync(plainHome).isDirectory(), true, "opening the folder creates it when missing");

    // reset goes back to the default (here $FREEHAND_HOME) without touching the custom folder
    h.answers = [0];
    result = await h.handlers["reset-data-folder"](h.event());
    assert.equal(result.changed, true);
    assert.equal(result.path, oldHome);
    assert.equal(h.state().home, null);
    assert.equal(h.starts.at(-1).env.FREEHAND_HOME, oldHome);
    assert.deepEqual(plain(await h.handlers["data-folder"](h.event())),
      { path: oldHome, default: oldHome, custom: false });

    // copy and switch: the copy waits for shutdown, carries conversations and credentials, leaves transient files
    const copyHome = path.join(base, "copied");
    h.nextPick = { canceled: false, filePaths: [copyHome] };
    h.answers = [0];
    result = await h.handlers["choose-data-folder"](h.event());
    assert.equal(result.changed, true);
    assert.equal(result.path, copyHome);
    assert.equal(h.state().home, copyHome);
    assert.equal(h.starts.at(-1).env.FREEHAND_HOME, copyHome);
    assert.equal(fs.readFileSync(path.join(copyHome, "config.json"), "utf8"), '{"model":"x"}\n');
    assert.equal(fs.readFileSync(path.join(copyHome, "auth.json"), "utf8"), '{"token":"test-only"}\n');
    assert.equal(fs.readFileSync(path.join(copyHome, "sessions", "s1", "messages.json"), "utf8"), "[]\n");
    assert.equal(fs.readFileSync(path.join(copyHome, "trash", "a.txt"), "utf8"), "x\n");
    for (const skipped of ["web.json", "web.log", "worktrees"]) {
      assert.equal(fs.existsSync(path.join(copyHome, skipped)), false, `${skipped} is not copied`);
    }
    assert.equal(fs.readFileSync(path.join(oldHome, "config.json"), "utf8"), '{"model":"x"}\n',
      "the old folder is kept");
    const shutdown = h.events.lastIndexOf("shutdown"), start = h.events.lastIndexOf("start");
    assert.ok(shutdown >= 0 && shutdown < start, "the copy runs after the old service stopped");

    // a running task or terminal refuses the switch before stopping anything
    const busyHome = path.join(base, "busy-home");
    h.busy = true;
    const starts = h.starts.length;
    const shutdowns = h.events.filter((event) => event === "shutdown").length;
    h.nextPick = { canceled: false, filePaths: [busyHome] };
    h.answers = [1];
    result = await h.handlers["choose-data-folder"](h.event());
    assert.equal(result.changed, false);
    assert.match(result.error, /task or terminal is running/);
    assert.equal(h.state().home, copyHome);
    assert.equal(h.starts.length, starts);
    assert.equal(h.events.filter((event) => event === "shutdown").length, shutdowns);
    h.busy = false;

    // copying into a folder that already has files is refused; switching without copying is still allowed
    const full = path.join(base, "not-empty");
    fs.mkdirSync(full);
    fs.writeFileSync(path.join(full, "keep.txt"), "x");
    h.nextPick = { canceled: false, filePaths: [full] };
    h.answers = [0];
    result = await h.handlers["choose-data-folder"](h.event());
    assert.equal(result.changed, false);
    assert.match(result.error, /not empty/);
    assert.equal(h.state().home, copyHome);
    assert.equal(fs.readFileSync(path.join(full, "keep.txt"), "utf8"), "x");

    // a folder inside the current data folder is refused: copying would copy into itself
    const inside = path.join(copyHome, "inside");
    h.nextPick = { canceled: false, filePaths: [inside] };
    h.answers = [0];
    result = await h.handlers["choose-data-folder"](h.event());
    assert.equal(result.changed, false);
    assert.match(result.error, /outside the current data folder/);

    // picking the current folder or cancelling changes nothing and starts nothing
    const before = h.starts.length;
    h.nextPick = { canceled: false, filePaths: [copyHome] };
    assert.deepEqual(plain(await h.handlers["choose-data-folder"](h.event())), { changed: false, path: copyHome });
    h.nextPick = { canceled: true, filePaths: [] };
    assert.deepEqual(plain(await h.handlers["choose-data-folder"](h.event())), { changed: false, path: copyHome });
    h.nextPick = { canceled: false, filePaths: [path.join(base, "cancelled")] };
    h.answers = [2];
    assert.equal((await h.handlers["choose-data-folder"](h.event())).changed, false);
    assert.equal(h.starts.length, before);

    // without FREEHAND_HOME the default is ~/.freehand, and a relative saved folder is ignored
    fs.writeFileSync(path.join(userData, "state.json"), JSON.stringify({ home: "relative/folder" }) + "\n");
    const plainHarness = harness(userData, { FREEHAND_BIN: "/fake/freehand" });
    await plainHarness.launch();
    const fallback = path.join(os.homedir(), ".freehand");
    assert.deepEqual(plain(await plainHarness.handlers["data-folder"](plainHarness.event())),
      { path: fallback, default: fallback, custom: false });

    console.log("ok");
  } finally {
    fs.rmSync(base, { recursive: true, force: true });
  }
}
main().catch((error) => { console.error(error); process.exitCode = 1; });
