"use strict";
// Run the real desktop launcher and heartbeat without Electron, a daemon, or any model API.
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const root = path.join(__dirname, "..", "desktop");
const source = fs.readFileSync(path.join(root, "main.js"), "utf8");
const OLD = "http://127.0.0.1:8123/?token=test-only-old";
const NEW = "http://127.0.0.1:8124/?token=test-only-new";
const settle = () => new Promise((resolve) => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

function harness(first, installed = false, profile = ["state.json"]) {
  const h = { outputs: [first], starts: [], loads: [], notices: [], events: [], pings: 0,
    environments: [], shellLookups: 0,
    health: { busy: true }, recovery: {}, saved: {}, flush: async () => true };
  h.persisted = {};
  h.reads = [];
  const handlers = {};
  const renderer = vm.createContext({
    canSaveForUpdate: () => !h.dialog && !h.reads.length,
    confirmDesktopUpdate: () => {
      h.warned = (h.warned || 0) + 1;
      h.answer = deferred();
      return h.answer.promise;
    },
    async prepareDesktopUpdate() {
      if (h.dialog || h.reads.length) return false;
      h.events.push("keep", "save", "flush");
      const result = await h.flush();
      h.events.push("flushed");
      return result;
    },
    document: { querySelector: () => h.dialog, body: { inert: false }, documentElement: { lang: "en" } },
    notice: (text) => h.notices.push(text),
    keepDraft() { h.events.push("keep"); },
    saveDrafts() { h.events.push("save"); h.recovery = { "freehand.drafts": { s1: "unsent draft" } }; return true; },
    window: { freehandStorage: { async flush() {
      h.events.push("flush");
      const result = await h.flush();
      h.events.push("flushed");
      return result;
    } } },
  });
  class FakeWindow extends EventEmitter {
    constructor() {
      super();
      h.window = this;
      this.webContents = new EventEmitter();
      this.webContents.send = (_, command) => {
        if (command === 'cancel-update') h.answer?.resolve('cancel');
      };
      this.webContents.setWindowOpenHandler = () => {};
      this.webContents.getURL = () => this.url;
      this.webContents.executeJavaScript = async (script) => vm.runInContext(script, renderer);
    }
    async loadURL(url) {
      h.events.push("load");
      h.loads.push(url);
      const page = new URL(url);
      page.search = "";
      this.url = page.href;
      this.webContents.emit("did-finish-load");
    }
    show() { h.shown = 'normal'; }
    flashFrame() {}
    focus() {}
    showInactive() { h.shown = 'inactive'; }
    minimize() { h.shown = 'minimized'; }
    isMaximized() { return false; }
    isMinimized() { return Boolean(h.minimized); }
    isFocused() { return Boolean(h.focused); }
    isVisible() { return !h.hidden; }
    getNormalBounds() { return { width: 900, height: 650 }; }
    setEnabled(value) { h.enabled = value; }
    isDestroyed() { return false; }
  }
  h.now = 1000;
  h.checks = [];
  const context = vm.createContext({
    Date: class extends Date { static now() { return h.now; } },
    __dirname: root, URL, AbortSignal, process: { env: { FREEHAND_BIN: "/fake/freehand" }, platform: "darwin" },
    setTimeout(fn, ms) {
      if (ms === 15000) h.startup = fn;
      if (ms === 750) setImmediate(() => { h.events.push("wait"); fn(); });
      return 1;
    }, clearTimeout() {},
    setInterval(fn, ms) { assert.equal(ms, 60_000); h.tick = fn; },
    async fetch(url, options) {
      const route = new URL(url).pathname;
      if (route === "/api/ping") {
        h.pings++;
        if (h.pingGate) await h.pingGate.promise;
        if (h.health instanceof Error) throw h.health;
        return { ok: !h.unavailable, json: async () => h.health };
      }
      if (route === "/api/shutdown" && h.shutdown) {
        h.events.push("shutdown");
        if (h.shutdown instanceof Error) throw h.shutdown;
        return h.shutdown;
      }
      if (route === '/api/shutdown' && h.ready) {
        const expected = { only_if_idle: true };
        if (!h.systemPackage) expected.update_ticket = h.health.update_ticket;
        assert.deepEqual(JSON.parse(options.body), expected);
        if (!h.refuse) h.events.push('stop');
        return { ok: !h.refuse, json: async () => ({ ok: !h.refuse }) };
      }
      assert.equal(route, "/api/workbench/state", "automatic replacement must use ensure, not force a shutdown");
      h.events.push("replay");
      h.saved = JSON.parse(options.body).changes;
      if (h.refuses?.(h.saved)) return { ok: false, status: 400, json: async () => ({ error: 'Draft rejected' }) };
      if (h.saves) h.saves.push(h.saved);
      if (h.rejected) return { ok: false, status: h.rejected, json: async () => ({ error: 'Draft rejected' }) };
      return { ok: true, json: async () => ({}) };
    },
    require(name) {
      if (name === "electron") return {
        app: { isPackaged: true, getVersion: () => "0.2.0", getPath: () => "/unused",
          getLocale: () => 'en', requestSingleInstanceLock: () => false, quit() { if (h.window) h.quit = true; },
          relaunch(opts) { h.relaunch = opts; } },
        Menu: { buildFromTemplate: items => ({ popup({ window }) {
          assert.equal(window, h.window);
          h.menu = Array.from(items, item => item.role ? [item.role, item.enabled !== false] : item.type);
        } }) },
        dialog: { showMessageBox: async (owner, options = owner) => {
          h.notices.push(options.message);
          return { response: 0 };
        } },
        BrowserWindow: FakeWindow,
        ipcMain: { on(key, cb) { handlers[key] = cb; }, handle(key, cb) { handlers[key] = cb; } },
      };
      if (name === "node:fs") return { readdirSync(dir) {
        assert.equal(dir, '/unused');
        if (typeof profile === 'string') throw Object.assign(new Error('profile'), { code: profile });
        return profile;
      }, readFileSync(file) {
        assert.equal(file, "/unused/state.json");
        return JSON.stringify({ session: "#session/s1", automaticUpdates: h.auto, ...h.persisted });
      }, mkdirSync() {}, writeFileSync(file, text, options) {
        if (options?.flag === 'wx' && (h.failState || h.collision)) throw new Error('cannot create');
        if (!h.failState) h.persisted = JSON.parse(text);
      } };
      if (name === "node:os") return { homedir: () => "/home" };
      if (name === "node:path") return path.posix;      // the paths below are POSIX ones wherever the test runs
      if (name === "./package.json") return { freehandDevelopment: !installed };
      if (name === "./updates") return { createUpdates: () => {
        const manual = async () => { h.checks.push("ask"); };
        manual.ready = () => false;
        return manual;
      } };
      if (name === "./background-updates") return { createBackground: options => ({
        async check() {
          assert.ok(options.enabled());
          h.checks.push("download");
          if (h.checkGate) await h.checkGate.promise;
        },
        clear: () => { h.ready = false; },
        showDownloaded: async () => false, ready: () => Boolean(h.ready), version: () => '0.2.0',
        async apply({ serviceStopped }) {
          assert.ok(h.systemPackage && serviceStopped);
          h.events.push('install');
        },
        async installAndRestart(stop, relaunch) {
          await stop('0.2.0');
          if (h.failInstall) throw new Error('installer failed');
          if (context.process.platform === 'linux') relaunch();
          h.events.push('install');
        },
      }) };
      if (name === "./notice") return { createNotices: () => ({ close() {}, clear() {} }) };
      if (name === "./shellenv") return {
        async loginShellEnvironment({ onTimeout }) {
          h.shellLookups++;
          if (h.slowShell) onTimeout();
          return { MIFY_API_KEY: "from-login-shell", FREEHAND_BIN: "/wrong/freehand" };
        },
        mergeShellEnvironment(current, shell) {
          const merged = { ...shell };
          for (const [key, value] of Object.entries(current)) if (value !== "") merged[key] = value;
          return merged;
        },
      };
      if (name === "./recovery") return {
        ...require("../desktop/recovery"),
        fits: body => !h.serviceMax || JSON.stringify(body).length <= h.serviceMax,
        read: () => h.recovery, ack: () => { h.recovery = {}; },
        // As read back from the file: deepEqual() tells objects of the app's own context apart from these.
        preserve: (_, changes) => { h.backup = JSON.parse(JSON.stringify(changes)); return 'backup.json'; },
      };
      if (name === "node:child_process") return { spawn(bin, args, options) {
        assert.equal(bin, "/fake/freehand");
        assert.deepEqual(Array.from(args), ["web", "--background"]);
        assert.equal(options.cwd, "/home");
        if (context.process.platform !== "win32") {
          assert.equal(options.env.MIFY_API_KEY, "from-login-shell");
          assert.equal(options.env.FREEHAND_BIN, "/fake/freehand", "the app's launch environment wins");
        }
        h.environments.push(options.env);
        assert.ok(h.outputs.length, "unexpected attempt to start a service");
        const answer = h.outputs.shift();
        h.starts.push(answer);
        h.events.push("start");
        const child = new EventEmitter();
        child.stdout = new EventEmitter();
        child.stderr = new EventEmitter();
        queueMicrotask(() => {
          if (answer instanceof Error) {
            child.stderr.emit("data", answer.message);
            child.emit("exit", 1);
          } else {
            child.stdout.emit("data", JSON.stringify(answer) + "\n");
            child.emit("exit", 0);
          }
        });
        return child;
      } };
      throw new Error(`Unexpected dependency: ${name}`);
    },
  });
  vm.runInContext(source, context, { timeout: 1000 });
  h.frame = (capturePage, executeJavaScript = () => false) => {
    context.setTimeout = setImmediate;
    return context.smokeFrame({ capturePage, executeJavaScript });
  };
  const trusted = () => ({ sender: h.window.webContents, senderFrame: { url: h.window.url } });
  h.mode = mode => handlers['update-settings'](trusted(), mode);
  h.finished = () => handlers["work-finished"](trusted());
  h.installNow = () => handlers['install-update'](trusted());
  h.setPlatform = value => {
    context.process.platform = value;
    context.process.env.APPIMAGE = h.systemPackage ? '' : '/home/current.AppImage';
  };
  h.restore = () => { context.process.argv = ['--updated']; context.revealAfterUpdate(); };
  h.tray = () => vm.runInContext('tray = {};', context);
  h.saveForUpdate = () => context.updateOptions().saveDrafts();
  h.manual = () => context.checkUpdates();
  h.launch = () => context.launchWithRecovery();
  h.restart = () => context.restartService(false);
  h.manualRestart = () => handlers["restart-service"](trusted());
  h.state = () => vm.runInContext("({address, allowedOrigin, serviceStale, restarting})", context);
  h.inert = () => renderer.document.body.inert;
  h.close = () => h.window.emit("closed");
  return h;
}

async function stagedDesktop(options = {}) {
  const h = harness({ url: NEW }, true, options.profile);
  h.systemPackage = options.systemPackage;
  h.setPlatform(options.platform || 'linux');
  h.ready = true;
  h.health = { busy: false, update_ticket: 'first' };
  Object.assign(h, options);
  await h.launch();
  await h.startup();
  h.minutes = async n => {
    for (let i = 0; i < n; ++i) { h.now += 60000; await h.tick(); await settle(); }
  };
  return h;
}

async function manualRestartChecks() {
  const refused = new TypeError("connect ECONNREFUSED");
  for (const shutdown of [refused, new DOMException("Timed out", "TimeoutError"),
    Response.json({ error: "Unavailable" }, { status: 503 }), Response.json({ ok: true })]) {
    const h = harness({ url: OLD });
    await h.launch();
    h.shutdown = shutdown;
    h.flush = async () => shutdown.ok === true;
    h.outputs.push({ url: NEW });
    assert.equal((await h.manualRestart()).ok, true);
    assert.deepEqual(h.events, ["start", "load", "keep", "save", "flush", "flushed", "shutdown",
      ...(shutdown.ok ? ["wait"] : []), "start", "replay", "load"]);
    assert.equal(h.pings, 0);
    assert.equal(h.state().address, NEW);
    assert.equal(h.state().allowedOrigin, new URL(NEW).origin);
    assert.equal(h.loads.at(-1), NEW + "#session/s1");
    assert.equal(h.inert(), false);
  }
  const busy = "Something is running here.";
  for (const [shutdown, message] of [
    [Response.json({ error: busy }, { status: 409 }), busy],
    [new Response(null, { status: 409 }), "The local service refused this operation."],
  ]) {
    const h = harness({ url: OLD });
    await h.launch();
    h.shutdown = shutdown;
    await assert.rejects(h.manualRestart(), { status: 409, message });
    assert.equal(h.starts.length, 1);
    assert.equal(h.loads.length, 1);
    assert.equal(h.inert(), false);
  }
  {
    const h = harness({ url: OLD });
    await h.launch();
    h.shutdown = refused;
    h.outputs.push(new Error("Startup failed"));
    await assert.rejects(h.manualRestart(), /Startup failed/);
    assert.equal(h.loads.length, 1);
    assert.equal(h.state().restarting, null);
    assert.equal(h.inert(), false);
  }
}

async function restartChecks() {
  {
    const h = harness({ url: NEW });
    h.recovery = { 'freehand.draftImages': { s1: [{ data: 'YWJj', url: 'data:image/png;base64,YWJj' }] } };
    await h.launch();
    assert.deepEqual(h.saved, { 'freehand.draftImages': { s1: [{ data: 'YWJj' }] } });
    assert.deepEqual(h.loads, [NEW + '#session/s1']);
    assert.deepEqual(h.recovery, {});
  }
  // Refused or too large to send at all: only the oversized draft leaves the app.
  for (const oversized of ['refused', 'unsent']) {
    const h = harness({ url: NEW });
    const big = { s1: [{ data: 'x'.repeat(500) }] };
    h.recovery = { 'freehand.draftImages': { ...big, s2: [{ data: 'YWJj' }] }, 'freehand.drafts': { s1: 'keep' } };
    h.saves = [];
    if (oversized === 'unsent') h.serviceMax = 400;
    else h.refuses = changes => Boolean(changes['freehand.draftImages']?.s1);
    await h.launch();
    assert.deepEqual(h.saves, [{ 'freehand.drafts': { s1: 'keep' } },
      { 'freehand.draftImages': { s2: [{ data: 'YWJj' }] } }]);
    assert.deepEqual(h.backup, { 'freehand.draftImages': big });
    assert.equal(h.notices.length, 1);
    assert.deepEqual(h.loads, [NEW + '#session/s1']);
  }
  for (const status of [400, 413]) {
    const h = harness({ url: NEW });
    const pending = { 'freehand.drafts': { s1: 'keep this' } };
    h.recovery = pending;
    h.rejected = status;
    await h.launch();
    assert.deepEqual(h.loads, [NEW + '#session/s1']);
    assert.deepEqual(h.backup, pending);
    assert.deepEqual(h.recovery, {});
    assert.equal(h.notices.length, 1);
  }
  {
    const h = harness({ url: NEW });
    await h.launch();
    h.rejected = 503;
    h.outputs.push({ url: OLD });
    await assert.rejects(h.restart(), /Draft rejected/);
    assert.ok(h.recovery['freehand.drafts']);
    assert.equal(h.backup, undefined);
  }
  for (const platform of ['win32', 'linux']) {
    const profile = platform === 'linux' ? [] : 'ENOENT';
    const h = await stagedDesktop({ profile, platform, focused: true });
    await settle();
    const first = h.mode();
    assert.equal(first.mode, 'auto', 'fresh profile defaults to automatic restarts');
    assert.equal(h.persisted.updateMode, 'auto');
    assert.equal(first.intro, true);
    assert.equal(h.mode().intro, false, 'do not repeat on a page reload');
    assert.equal(h.warned, 1);
    h.mode('off');
    assert.ok(!h.mode().intro && !h.quit);
    const background = await stagedDesktop({ platform, profile, hidden: true });
    await settle();
    assert.ok(background.quit && background.events.includes('install'));
    const again = await stagedDesktop({ platform, persisted: h.persisted });
    assert.equal(again.mode().mode, 'off');
    assert.deepEqual(again.checks, []);
    assert.ok(!again.mode().intro);
  }
  for (const options of [{ profile: ['Preferences'] }, { profile: 'EACCES' }, { profile: [], collision: true },
                         { profile: [], failState: true }, { persisted: { automaticUpdates: true } }]) {
    const h = await stagedDesktop(options);
    assert.equal(h.mode().mode, 'quit');
    assert.ok(!h.mode().intro && !h.quit);
  }
  for (const options of [{ platform: 'darwin' }, { systemPackage: true }]) {
    const h = await stagedDesktop({ profile: [], ...options });
    assert.ok(!h.mode().restart && !h.mode().intro && !h.quit);
    assert.equal(h.persisted.updateMode, undefined);
  }
  {
    const h = await stagedDesktop({ systemPackage: true });
    assert.equal(h.mode().restart, false);
    h.health.busy = true;
    await h.installNow();
    assert.ok(!h.quit && !h.events.includes('stop'));
    h.health.busy = false;
    h.flush = async () => false;
    await h.installNow();
    assert.ok(!h.quit && !h.events.includes('stop'));
    h.flush = async () => true;
    await h.installNow();
    assert.ok(h.quit && !h.relaunch);
    assert.deepEqual(h.events.slice(-6), ['keep', 'save', 'flush', 'flushed', 'stop', 'install']);
  }
  {
    const h = await stagedDesktop();
    assert.equal(h.mode().mode, 'quit', 'the legacy default grants no restart permission');
    await h.minutes(17);
    assert.ok(!h.quit);
    h.mode('auto');
    await settle();
    assert.ok(h.quit && !h.warned, 'no 15-minute idle requirement in the background');
    assert.deepEqual(h.events.slice(-6), ['keep', 'save', 'flush', 'flushed', 'stop', 'install']);
    assert.equal(h.relaunch.execPath, '/home/current.AppImage');
    assert.equal(h.relaunch.args[0], '--updated');
    assert.equal(h.persisted.session, '#session/s1');
    assert.ok(h.persisted.resume.inactive);
    h.restore();
    assert.equal(h.shown, 'inactive');
    assert.equal(h.persisted.resume, null);
  }
  {
    const h = await stagedDesktop({ focused: true });
    h.mode('auto');
    await settle();
    assert.equal(h.warned, 1);
    await h.minutes(1);
    assert.equal(h.warned, 1, 'there is only one countdown');
    h.answer.resolve('later');
    await settle();
    assert.equal(h.mode().held, 'later');
    await h.minutes(359);
    assert.equal(h.warned, 1);
    await h.minutes(1);
    assert.equal(h.warned, 2);
    h.answer.resolve('timeout');
    await settle();
    assert.ok(h.quit && !h.persisted.resume.inactive);
  }
  {
    const h = await stagedDesktop({ focused: true, persisted: { updateMode: 'auto' } });
    await settle();
    assert.equal(h.warned, 1, 'a ready update is considered immediately at startup');
    h.mode('off');
    await h.minutes(721);
    assert.deepEqual(h.checks, ['download']);
    assert.equal(h.mode().mode, 'off');
    assert.ok(!h.quit);
    await h.manual();
    assert.deepEqual(h.checks, ['download', 'ask']);
    h.mode('notify');
    await settle();
    assert.equal(h.checks.at(-1), 'ask');
  }
  {
    const h = await stagedDesktop({ focused: true });
    h.mode('auto');
    await settle();
    h.answer.resolve('later');
    await settle();
    assert.equal(await h.installNow(), true, 'explicit install overrides Later');
  }
  {
    const h = await stagedDesktop({ health: { busy: true, update_blocked: 'terminal' } });
    h.mode('auto');
    await settle();
    assert.equal(h.mode().held, 'terminal');
    h.health = { busy: false }; // older service
    await h.minutes(2);
    assert.ok(!h.quit);
    h.health.update_ticket = 'safe-again';
    h.finished();
    await settle();
    assert.ok(h.quit, 'work completion need not wait for a polling interval');
  }
  {
    const h = await stagedDesktop({ focused: true, refuse: true });
    h.mode('auto');
    await settle();
    h.answer.resolve('now');
    await settle();
    assert.ok(!h.quit && !h.events.includes('install'), 'late work vetoes even explicit confirmation');
    h.focused = h.refuse = false;
    await h.minutes(1);
    assert.ok(h.quit, 'heartbeat catches missed task events');
  }
  for (const reason of ['write', 'refuse', 'activity', 'draft', 'dialog', 'attachments', 'launch']) {
    const h = await stagedDesktop();
    if (reason === 'write') h.failState = true;
    if (reason === 'refuse') h.refuse = true;
    if (reason === 'draft') h.flush = async () => false;
    if (reason === 'dialog') h.dialog = true;
    if (reason === 'attachments') h.reads.push({});
    if (reason === 'activity') h.flush = async () => { h.focused = true; return true; };
    if (reason === 'launch') { h.failInstall = true; h.outputs.push({ url: OLD }); }
    if (reason === 'write') h.persisted.updateMode = 'auto';
    h.mode('auto');
    await settle();
    assert.ok(!h.quit && h.enabled !== false && !h.relaunch, reason);
    assert.ok(!h.events.includes('install'), reason);
    if (reason === 'launch') {
      assert.ok(h.events.includes('stop'));
      assert.equal(h.loads.at(-1), OLD + '#session/s1');
    } else assert.ok(!h.events.includes('stop'), reason);
  }
  {
    const h = await stagedDesktop({ minimized: true });
    assert.equal(await h.installNow(), true);
    h.restore();
    assert.equal(h.shown, 'minimized');
  }
  {
    const h = await stagedDesktop({ platform: 'win32', hidden: true });
    h.tray();
    h.mode('auto');
    await settle();
    assert.ok(h.quit && !h.relaunch, 'only NSIS should relaunch on Windows');
    assert.ok(h.persisted.resume.hidden);
    h.shown = null;
    h.restore();
    assert.equal(h.shown, null, 'tray-only update must not reveal the main window');
  }
  {
    const h = await stagedDesktop({ platform: 'darwin' });
    assert.throws(() => h.mode('idle'), /Invalid/);
    assert.equal(await h.installNow(), false);
    assert.ok(!h.quit);
  }
}

async function check() {
  await manualRestartChecks();
  await restartChecks();
  {
    const h = harness({ url: NEW });
    await h.launch();
    h.flush = async () => false;
    await assert.rejects(h.saveForUpdate(), /draft/i);
    h.flush = async () => true;
    await h.saveForUpdate();
    assert.equal(h.startup, undefined);
    await h.tick();
    assert.deepEqual(h.checks, [], "development builds never poll");
  }
  for (const value of [undefined, null, false, "true", 1, true]) {
    const h = harness({ url: NEW }, true);
    h.auto = value;
    await h.launch();
    assert.deepEqual(h.checks, []);
    await h.startup();
    const mode = value === undefined || value === true ? "download" : "ask";
    assert.deepEqual(h.checks, [mode], "default on; respect explicit opt-out and reject malformed preferences");
    h.now += 6 * 3600_000 - 1;
    await h.tick();
    assert.deepEqual(h.checks, [mode]);
    h.now += 1;
    await h.tick();
    await settle();
    assert.deepEqual(h.checks, [mode, mode]);
    h.now += 3 * 24 * 3600_000;
    await h.tick();
    await settle();
    await h.tick();
    assert.deepEqual(h.checks, [mode, mode, mode], "one check after sleep, not a burst");
  }
  {
    const h = harness({ url: NEW }, true);
    await h.launch();
    await h.manual();
    await h.startup();
    assert.deepEqual(h.checks, ["ask"], "manual check covers startup");
    h.now += 6 * 3600_000;
    h.checkGate = deferred();
    await h.tick();
    h.now += 6 * 3600_000;
    await h.tick();
    assert.deepEqual(h.checks, ["ask", "download"], "no overlap or permanent manual-only mode");
    h.checkGate.resolve();
    await settle();
    h.auto = false;
    h.now += 6 * 3600_000;
    await h.tick();
    await settle();
    assert.equal(h.checks.at(-1), "ask");
    h.close();
    h.now += 6 * 3600_000;
    await h.tick();
    assert.equal(h.checks.length, 3);
  }
  {
    const h = harness({ url: NEW });
    await h.launch();
    const rightClick = (isEditable, selectionText, flags) => {
      h.menu = null;
      const editFlags = { canUndo: false, canRedo: false, canCut: false, canCopy: false,
        canPaste: false, canSelectAll: false, ...flags };
      h.window.webContents.emit("context-menu", {}, { isEditable, selectionText, editFlags });
      return h.menu;
    };
    assert.deepEqual(rightClick(true, "", { canPaste: true }), [
      ["undo", false], ["redo", false], "separator", ["cut", false], ["copy", false],
      ["paste", true], "separator", ["selectAll", false],
    ]);
    const selected = { canUndo: true, canCut: true, canCopy: true, canSelectAll: true };
    assert.deepEqual(rightClick(true, "draft", selected), [
      ["undo", true], ["redo", false], "separator", ["cut", true], ["copy", true],
      ["paste", false], "separator", ["selectAll", true],
    ]);
    assert.deepEqual(rightClick(false, "reply", { canCopy: true }), [["copy", true]]);
    assert.equal(rightClick(false, "reply", {}), null);
    assert.equal(rightClick(false, "", { canCopy: true }), null);
  }

  {
    const h = harness();
    const blank = { resize: () => ({ toBitmap: () => Buffer.from([15, 15, 17, 255, 15, 15, 17, 255]) }) };
    const page = { resize: () => ({ toBitmap: () => Buffer.from([15, 15, 17, 255, 230, 230, 232, 255]) }) };
    let captures = 0, checks = 0, paints = 0;
    const loading = script => {
      if (script.includes("requestAnimationFrame")) { paints++; return; }
      assert.match(script, /splash/);
      assert.match(script, /iconsAsking/);
      return ++checks === 1;
    };
    assert.equal(await h.frame(() => ++captures === 1 ? blank : page, loading), page);
    assert.equal(checks, 3);
    assert.equal(captures, 2);
    assert.equal(paints, 2);
    await assert.rejects(h.frame(() => blank), /blank/);

    // Nonblank text alone used to let an installation with only initials pass.
    const screen = { getElementById: () => null,
      querySelector: selector => selector.includes(".initial") ? {} : null };
    const render = script => vm.runInNewContext(script, { document: screen, iconsAsking: false });
    await assert.rejects(h.frame(() => page, render), /service icons/);
  }
  for (const stale of [false, undefined]) {
    const h = harness({ url: NEW, stale });
    await h.launch();
    h.health = { busy: false };
    await h.tick();
    assert.equal(h.starts.length, 1, "a current service is not restarted; older CLIs may omit stale");
    assert.equal(h.notices.length, 0);
  }

  {
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    assert.match(h.notices.at(-1), /when running tasks finish/);
    await h.tick();
    await h.tick();
    h.health = {};
    await h.tick();
    assert.equal(h.starts.length, 1, "busy or unknown status must not trigger a restart");
    assert.equal(h.inert(), false);
    h.health = { busy: false };
    h.outputs.push({ url: NEW, stale: false });
    const flushing = deferred();
    h.flush = () => flushing.promise;
    const switching = h.tick();
    await settle();
    assert.equal(h.inert(), true);
    assert.equal(h.starts.length, 1, "draft flush must finish before the service is replaced");
    const concurrent = h.restart();
    await h.tick();
    assert.equal(h.events.filter((event) => event === "save").length, 1, "restart attempts are serialized");
    flushing.resolve(true);
    await Promise.all([switching, concurrent]);
    assert.equal(h.state().address, NEW);
    assert.equal(h.state().allowedOrigin, "http://127.0.0.1:8124");
    assert.equal(h.state().serviceStale, false);
    assert.equal(h.inert(), false);
    assert.deepEqual(h.loads, [OLD + "#session/s1", NEW + "#session/s1"]);
    assert.deepEqual(h.events, ["start", "load", "keep", "save", "flush", "flushed", "start", "replay", "load"]);
    assert.deepEqual(h.saved, { "freehand.drafts": { s1: "unsent draft" } });
    assert.equal(h.shellLookups, 1, "the login shell is read once, not on every service replacement");
    await h.tick();
    assert.equal(h.starts.length, 2, "successful replacement clears the pending update");
  }

  {
    const h = harness({ url: OLD, stale: false });
    h.slowShell = true;
    await h.launch();
    const told = () => h.notices.filter(message => /shell took too long/.test(message)).length;
    assert.equal(told(), 1, "keys missing because of a slow shell must be explained");
    await h.window.loadURL(OLD);
    assert.equal(told(), 1, "and only once per launch");
  }

  {
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    h.health = { busy: false };
    h.outputs.push({ url: OLD, stale: true });
    await h.tick();
    assert.equal(h.state().serviceStale, true);
    assert.equal(h.inert(), false);
    assert.equal(h.loads.length, 1, "a task starting after the heartbeat keeps its page and stream");
    assert.match(h.notices.at(-1), /when running tasks finish/);
    h.health = { busy: true };
    await h.tick();
    assert.equal(h.starts.length, 2);
    h.health = { busy: false };
    h.outputs.push({ url: NEW, stale: false });
    await h.tick();
    assert.equal(h.state().address, NEW, "deferred replacement is retried when it becomes idle again");
  }

  {
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    h.health = { busy: false };
    h.outputs.push(new Error("Startup failed"));
    await h.tick();
    assert.equal(h.state().serviceStale, true);
    assert.equal(h.state().restarting, null);
    assert.equal(h.inert(), false);
    assert.equal(h.loads.length, 1);
    h.outputs.push({ url: NEW, stale: false });
    await h.tick();
    assert.equal(h.state().address, NEW, "startup failure does not lose the pending replacement");
  }

  for (const unavailable of [false, true]) {
    const h = harness({ url: OLD, stale: false });
    await h.launch();
    h.health = unavailable ? {} : new Error("Service unavailable");
    h.unavailable = unavailable;
    await h.tick();
    assert.equal(h.starts.length, 1, "one missed heartbeat is tolerated");
    h.outputs.push({ url: NEW, stale: false });
    await h.tick();
    assert.equal(h.state().address, NEW, "two missed heartbeats still recover a lost service");
  }

  {
    const h = harness({ url: OLD, stale: true });
    await h.launch();
    h.pingGate = deferred();
    const checking = h.tick();
    await h.tick();
    assert.equal(h.pings, 1, "slow heartbeats must not overlap");
    h.pingGate.resolve();
    await checking;
    h.close();
    await h.tick();
    assert.equal(h.pings, 1, "closing the window leaves running tasks alone");
  }
}
check().then(() => console.log("ok")).catch((error) => { console.error(error); process.exitCode = 1; });
