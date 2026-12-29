"use strict";
// Exercise the real Electron handlers and preload bridge without a GUI, service, or model API.
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const root = path.join(__dirname, "..", "desktop");
const platform = process.argv[2];
assert.ok(["darwin", "linux", "win32"].includes(platform));
const badges = [], listeners = new Map(), sent = [], notices = [];
const renderer = new EventEmitter();
let window, desktop, tray, quits = 0;
const handlers = new Map(), dialogs = [], calls = [];
class FakeTray extends EventEmitter {
  constructor(icon) { super(); tray = this; this.icon = icon; }
  setToolTip(text) { this.tip = text; }
  setContextMenu(menu) {
    if (FakeTray.unavailable) throw new Error("No tray");
    this.menu = menu;
  }
  displayBalloon(options) { assert.ok(!this.balloon); this.balloon = options; }
  destroy() { this.destroyed = true; }
}

const nativeNotices = [];
class FakeNotification extends EventEmitter {
  static isSupported() { return true; }
  constructor(options) { super(); this.options = options; this.shown = false; this.closed = false; nativeNotices.push(this); }
  show() { this.shown = true; }
  close() { this.closed = true; this.emit("close"); }
}

class FakeWindow extends EventEmitter {
  constructor(options = {}) {
    super();
    this.options = options;
    if (options.title === "Freehand notice") notices.push(this); else window = this;
    this.focused = false;
    this.minimized = false;
    this.flashes = [];
    this.webContents = new EventEmitter();
    this.webContents.send = (channel, ...args) => {
      sent.push([this, channel, ...args]);
      if (this === window) renderer.emit(channel, {}, ...args);
    };
    this.visible = false;
    this.bounds = null;
    this.webContents.setWindowOpenHandler = () => {};
  }
  isFocused() { return this.focused; }
  isMinimized() { return this.minimized; }
  restore() { this.minimized = false; }
  show() { this.visible = true; }
  isFullScreen() { return true; }
  setEnabled(value) { this.enabled = value; }
  focus() { this.focused = true; this.emit("focus"); }
  setIcon(image) {
    assert.equal(platform, "win32");
    badges.push(image);
  }
  flashFrame(value) { this.flashes.push(value); }
  loadURL() {}
  loadFile(file) { this.file = file; }
  isDestroyed() { return Boolean(this.destroyed); }
  destroy() { this.destroyed = true; this.visible = false; this.emit("closed"); }
  isVisible() { return this.visible; }
  showInactive() { this.visible = true; }
  hide() { this.visible = false; }
  setBounds(bounds) { this.bounds = bounds; }
  setIgnoreMouseEvents(ignore, options) { this.ignoring = [ignore, { ...options }]; }
  setAlwaysOnTop() {}
  setVisibleOnAllWorkspaces(visible, options) { this.allWorkspaces = [visible, { ...options }]; }
}
let cursor = { x: 10, y: 10 };
const screen = {
  getCursorScreenPoint: () => cursor,
  getDisplayNearestPoint: (point) => ({ workArea: point.x < 2000 ? { x: 0, y: 25, width: 1440, height: 875 }
    : { x: 2000, y: -400, width: 2560, height: 1415 } }),
};

const app = {
  isPackaged: true, getPath: () => "/unused",
  requestSingleInstanceLock: () => false, getLocale: () => "en-US", quit() { quits++; },
  ...(platform === "darwin" ? { dock: { setBadge: (value) => badges.push(value) } } : {}),
};
const context = vm.createContext({
  __dirname: root, URL, process: { env: {}, platform },
  require(name) {
    if (name === "electron") return {
      app, BrowserWindow: FakeWindow, Notification: FakeNotification, screen, Tray: FakeTray,
      Menu: { buildFromTemplate: (items) => items },
      dialog: { showMessageBox: async (...args) => { dialogs.push(args.at(-1)); return { response: 0 }; } },
      nativeImage: {
        createFromPath: (file) => ({ resize: () => ({ toDataURL: () => file }) }),
        createFromDataURL: (url) => url,
      },
      ipcMain: { on: (channel, handler) => listeners.set(channel, handler),
                 handle: (channel, handler) => handlers.set(channel, handler) },
    };
    if (name === "node:fs") return { readFileSync() { throw new Error("No saved state"); } };
    if (name === "node:path" || name === "node:os") return require(name);
    if (name === "./package.json") return {};
    if (name === "./recovery") return {};
    if (name === "node:child_process") return {
      spawn() { throw new Error("Must not start a service"); },
    };
    if (name === "./notice") return require(path.join(root, "notice.js"));
    throw new Error(`Unexpected dependency: ${name}`);
  },
});
vm.runInContext(fs.readFileSync(path.join(root, "main.js"), "utf8"), context, { timeout: 1000 });
vm.runInNewContext(fs.readFileSync(path.join(root, "preload.js"), "utf8"), {
  process: { platform },
  Image: class {
    set src(value) { this.file = value; this.onload(); }
  },
  document: { createElement(tag) {
    assert.equal(tag, "canvas");
    let label, corner, size;
    const canvas = {
      getContext: () => ({
        drawImage(image, x, y, width) {
          assert.equal(image.file, window.options.icon);
          size = width;
          corner = [x + width, y];
        },
        arc(x, y, radius) {
          assert.equal(radius / size, 15 / 64, "match the Dock badge diameter relative to the artwork");
          assert.deepEqual([corner[0] - x, y - corner[1]], [size * 9 / 64, size * 8 / 64],
            "the badge sits mostly inside the artwork with a small overhang on both edges");
          assert.ok(x + radius > corner[0] && y - radius < corner[1]);
          assert.ok(x + radius <= canvas.width && y >= radius, "the full badge must fit inside the bitmap");
        },
        save() {}, restore() {}, fill() {}, fillText(text) { label = text; },
      }),
      toDataURL: () => `data:image/png;base64,${label}`,
    };
    return canvas;
  } },
  require(name) {
    assert.equal(name, "electron");
    return {
      contextBridge: { exposeInMainWorld: (_, value) => { desktop = value; } }, webUtils: {},
      ipcRenderer: { on: renderer.on.bind(renderer), invoke: (channel) => handlers.get(channel)({
        sender: window.webContents, senderFrame: { url: "http://127.0.0.1:8123/" },
      }), send(channel, ...args) {
        listeners.get(channel)({ sender: window?.webContents,
          senderFrame: { url: "http://127.0.0.1:8123/" } }, ...args);
      } },
    };
  },
}, { timeout: 1000 });

desktop.attention();
desktop.focus();
assert.deepEqual(badges, [], "no window means no notification badge");
vm.runInContext("createWindow('http://127.0.0.1:8123/')", context, { timeout: 1000 });
function checkAttention(count) {
  if (platform === "win32") {
    assert.deepEqual(window.flashes, [], "Windows should only show a badge, never flash the taskbar");
    const label = count > 99 ? "99+" : String(count);
    assert.equal(badges.at(-1), count ? `data:image/png;base64,${label}` : window.options.icon);
  } else if (app.dock) {
    assert.equal(badges.at(-1), count ? String(count) : "", "the Dock shows the full count or no badge");
  } else {
    assert.equal(window.flashes.at(-1), Boolean(count), "keep Linux taskbar attention behavior");
  }
}
for (let count = 1; count <= 100; count++) {
  desktop.attention();
  checkAttention(count);
}
window.focus();
checkAttention(0);
const badgeCalls = badges.length, flashCalls = window.flashes.length;
desktop.attention();
assert.equal(badges.length, badgeCalls, "foreground completions must not add unseen notifications");
assert.equal(window.flashes.length, flashCalls);
window.focused = false;
desktop.attention();
checkAttention(1); // A later background completion starts a fresh count.
if (platform === "win32") {
  // A previous drawing arrived after the window regained and lost focus.
  renderer.emit("taskbar-badge", {}, 100, window.options.icon);
  checkAttention(1);
}
window.minimized = true;
desktop.focus();
assert.equal(window.minimized, false, "clicking a notification restores the minimized app");
assert.equal(window.isFocused(), true);
checkAttention(0);
// Freehand's own notice: a card in the corner, never taking focus, that opens its session when clicked.
(async () => {
  const tick = () => new Promise((resolve) => setImmediate(resolve));
  window.focused = false;
  if (platform === "linux") {
    desktop.notify("Fix the build", "The model is done.", "s1", { ok: true, dark: true, lang: "zh-CN" });
    assert.equal(notices.length, 0, "Linux uses the system notification daemon, not a custom window");
    assert.equal(nativeNotices.length, 1);
    const native = nativeNotices[0];
    assert.equal(native.options.title, "Fix the build");
    assert.equal(native.options.body, "The model is done.");
    assert.ok(native.options.icon.endsWith(path.join("build", "icon.png")), "the app icon is shown");
    assert.equal(native.shown, true);
    const foreign = { sender: window.webContents, senderFrame: { url: "https://elsewhere.example/" } };
    listeners.get("notify")(foreign, "Spoofed", "Ignored", "s9", {});
    assert.equal(nativeNotices.length, 1, "untrusted IPC cannot show a system notification");
    native.emit("click");
    assert.equal(window.isFocused(), true, "clicking the notification brings the app forward");
    assert.deepEqual(sent.filter(([to]) => to === window).at(-1).slice(1), ["command", "session", "s1"],
      "and opens the session it is about");
    window.focused = false;
    desktop.notify("Second", "The model is done.", "s2", {});
    assert.equal(nativeNotices.length, 2);
    const second = nativeNotices[1];
    window.focus();
    assert.equal(second.closed, true, "returning to the app closes the system notification");
    desktop.notify("In sight", "The model is done.", "s3", {});
    assert.equal(nativeNotices.length, 2, "no notice while the app is in front");
    window.focused = false;
    desktop.notify("Third", "The model is done.", "s4", {});
    assert.equal(nativeNotices.length, 3);
    window.emit("closed");
    assert.equal(nativeNotices[2].closed, true, "a notice must not outlive the app's window");
    console.log("ok");
    return;
  }
  desktop.notify("Fix the build", "The model is done.", "s1", { ok: true, dark: true, lang: "zh-CN" });
  assert.equal(notices.length, 1, "the first notice opens its window");
  const card = notices[0];
  assert.equal(card.options.focusable, false, "it never takes focus from what the person is doing");
  assert.equal(card.options.transparent, true);
  assert.equal(card.options.webPreferences.autoplayPolicy, "no-user-gesture-required", "its chime needs no click");
  assert.ok(card.file.endsWith("notice.html"));
  if (platform === "darwin") assert.equal(card.options.type, "panel");
  else assert.equal(card.options.type, undefined, "non-macOS notice windows must not set macOS panel type");
  assert.deepEqual(card.allWorkspaces, [true, { visibleOnFullScreen: true, skipTransformProcessType: true }],
    "keep the app in the Dock on macOS while showing notices across spaces");
  card.webContents.emit("did-finish-load");
  await tick();
  const [, channel, note] = sent.at(-1);
  assert.equal(channel, "notice");
  assert.deepEqual({ ...note }, { title: "Fix the build", body: "The model is done.", id: "s1", ok: true, dark: true,
                                  lang: "zh-CN" });
  assert.equal(card.visible, false, "shown once its page says how tall it is");
  listeners.get("notice-resize")({ sender: window.webContents }, 500);
  assert.equal(card.visible, false, "only the notice page sizes the notice");
  assert.deepEqual(card.ignoring, [true, { forward: true }], "where no card is, the pointer passes through");
  listeners.get("notice-resize")({ sender: card.webContents }, 1);
  assert.equal(card.visible, true);
  assert.deepEqual({ ...card.bounds }, { x: 1440 - 384 - 6, y: 31, width: 384, height: 320 }, "the top right corner");
  listeners.get("notice-pointer")({ sender: card.webContents }, true);
  assert.deepEqual(card.ignoring, [false, { forward: true }], "over a card, the pointer is the notice's");
  listeners.get("notice-pointer")({ sender: window.webContents }, false);
  assert.equal(card.ignoring[0], false, "only the notice page says where the pointer is");
  listeners.get("notice-pointer")({ sender: card.webContents }, false);
  assert.equal(card.ignoring[0], true);
  cursor = { x: 2100, y: 0 };                         // the person moved to another screen
  desktop.notify("Second", "The model is done.", "s2", {});
  await tick();
  listeners.get("notice-resize")({ sender: card.webContents }, 1);
  assert.equal(notices.length, 1, "later notices share the window");
  assert.equal(card.bounds.x, 1440 - 384 - 6,
    "a window that shows stays where it is: moving it can leave a stale frame");
  listeners.get("notice-open")({ sender: card.webContents }, "s1");
  assert.equal(window.isFocused(), true, "clicking the notice brings the app forward");
  assert.deepEqual(sent.filter(([to]) => to === window).at(-1).slice(1), ["command", "session", "s1"],
    "and opens the session it is about");
  assert.deepEqual(sent.at(-2).slice(1), ["clear"], "back in the app, the notices go");
  listeners.get("notice-resize")({ sender: card.webContents }, 0);
  assert.equal(card.visible, false, "with no card left the window hides");
  window.focused = false;
  desktop.notify("Third", "The model is done.", "s4", {});
  await tick();
  listeners.get("notice-resize")({ sender: card.webContents }, 1);
  assert.deepEqual({ ...card.bounds }, { x: 2000 + 2560 - 384 - 6, y: -394, width: 384, height: 320 },
    "shown again, it comes to the screen the person is on");
  window.focused = false;
  const foreign = { sender: window.webContents, senderFrame: { url: "https://elsewhere.example/" } };
  const beforeUntrusted = { badges: badges.length, flashes: window.flashes.length, sent: sent.length };
  listeners.get("attention")(foreign);
  listeners.get("focus")(foreign);
  listeners.get("notify")(foreign, "Spoofed", "Ignored", "s9", {});
  await tick();
  assert.equal(badges.length, beforeUntrusted.badges, "untrusted IPC cannot update badges");
  assert.equal(window.flashes.length, beforeUntrusted.flashes, "untrusted IPC cannot flash the window");
  assert.equal(window.isFocused(), false, "untrusted IPC cannot focus the window");
  assert.equal(sent.length, beforeUntrusted.sent, "untrusted IPC cannot show a notice");

  window.focus();
  const before = sent.length;
  desktop.notify("In sight", "The model is done.", "s3", {});
  await tick();
  assert.equal(sent.length, before, "no notice while the app is in front");

  window.focused = false;
  desktop.notify("Fourth", "The model is done.", "s5", {});
  await tick();
  listeners.get("notice-resize")({ sender: card.webContents }, 1);
  listeners.get("notice-resize")({ sender: card.webContents }, 0);
  assert.equal(card.visible, false);
  assert.equal(card.isDestroyed(), false, "between notices the window only hides");

if (platform === "win32") {
  assert.equal(tray?.tip, "Freehand");
  assert.equal(tray.icon, window.options.icon);
  assert.equal(tray.menu.at(-1).label, "Quit Freehand completely");
  let prevented = 0;
  window.emit("close", { preventDefault() { prevented++; } });
  assert.equal(prevented, 1);
  assert.equal(window.visible, false);
  assert.ok(tray.balloon);
  window.minimized = true;
  tray.emit("click");
  assert.ok(window.visible && !window.minimized && window.focused);
  window.emit("close", { preventDefault() {} });
  assert.ok(!window.visible);
  tray.menu[0].click();
  assert.ok(window.visible);
  await assert.rejects(async () => handlers.get("quit-freehand")(foreign), /Untrusted/);
  quits = 0;
  let busy = true, save = true, refused = false;
  context.service = async (route, data) => {
    calls.push(route);
    if (route === "/api/ping") return { busy };
    assert.equal(data.only_if_idle, true);
    if (refused) throw new Error("Busy");
    return { ok: true };
  };
  vm.runInContext("callService = service", context);
  window.webContents.executeJavaScript = async () => { calls.push("save"); return save; };
  await tray.menu.at(-1).click();
  assert.deepEqual(calls.splice(0), ["/api/ping"]);
  busy = false; save = false;
  await desktop.quitFreehand();
  assert.ok(!calls.splice(0).includes("/api/shutdown"));
  save = true; refused = true;
  await desktop.quitFreehand();
  assert.ok(calls.splice(0).includes("/api/shutdown"));
  assert.equal(dialogs.length, 3);
  assert.equal(quits, 0);
  assert.ok(window.enabled);
  refused = false;
  await Promise.all([desktop.quitFreehand(), tray.menu.at(-1).click()]);
  assert.deepEqual(calls, ["/api/ping", "save", "/api/shutdown"]);
  assert.equal(quits, 1);
  app.isQuitting = true;
  window.emit("close", { preventDefault() { prevented++; } });
  assert.equal(prevented, 1, "real quit must not hide again");
} else {
  assert.equal(tray, undefined);
  assert.equal(desktop.quitFreehand, undefined);
}
window.emit("closed");
if (platform === "win32") {
  assert.ok(tray.destroyed);
  FakeTray.unavailable = true;
  app.isQuitting = false;
  vm.runInContext("quittingFully = false", context);
}
assert.equal(card.isDestroyed(), true,
  "a hidden notice window must not outlive the app's window: it would keep the app running, unseen (#317)");
vm.runInContext("createWindow('http://127.0.0.1:8123/')", context, { timeout: 1000 });
window.focused = false;
desktop.notify("After reopening", "The model is done.", "s6", {});
assert.equal(notices.length, 2, "a window opened later gets a notice window of its own");
window.emit("close", { preventDefault() { assert.fail("Closing without a tray must not hide the window"); } });
window.emit("closed");
assert.equal(notices[1].isDestroyed(), true);
const finalBadges = badges.length, finalFlashes = window.flashes.length;
desktop.attention();
desktop.focus();
assert.equal(badges.length, finalBadges, "late IPC after closing the window must not create a badge");
assert.equal(window.flashes.length, finalFlashes);
console.log("ok");
})();
