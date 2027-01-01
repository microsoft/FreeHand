// The Windows window's top edge and the zoom shortcuts, from the real main.js, without launching Electron.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const main = fs.readFileSync(path.join(__dirname, "..", "desktop", "main.js"), "utf8");
const slice = (from, to) => main.slice(main.indexOf(from), main.indexOf(to));

function load(platform, shortcuts = {}) {
  const listeners = {}, overlays = [];
  let template;
  const context = vm.createContext({
    quitLabel: () => "Quit Freehand completely", quitFreehand() {},
    process: { platform }, readState: () => ({ shortcuts }), tell() {}, pickFolder() {}, checkUpdates() {}, dialog: {},
    Menu: { setApplicationMenu() {}, buildFromTemplate: (items) => { template = items; } },
    ipcMain: { on: (name, fn) => { listeners[name] = fn; } },
    trusted: (event) => Boolean(event && event.trusted),
    win: { setTitleBarOverlay: (options) => overlays.push(options) },
  });
  vm.runInContext(slice("const TITLE_BAR_HEIGHT", "// A hidden Electron window may have"), context);
  vm.runInContext(slice('ipcMain.on("title-bar"', 'ipcMain.handle("set-shortcuts"'), context);
  vm.runInContext("buildMenu()", context);
  const items = template.flatMap((menu) => menu.submenu || []);
  // copied out of the other realm, whose arrays are not this one's
  const keys = (role) => JSON.parse(JSON.stringify(items.filter((item) => item.role === role && item.accelerator)
    .map((item) => [item.accelerator, item.visible])));
  return { context, listeners, overlays, items, keys };
}

for (const platform of ["win32", "linux", "darwin"]) {
  const { items } = load(platform, { new: "Mod+F", sidebar: "Alt+9" });
  assert.equal(items.filter(item => item.accelerator === "CmdOrCtrl+F").length, 1);
  assert.ok(items.some(item => item.accelerator === "CmdOrCtrl+N"));
  assert.ok(items.some(item => item.accelerator === "Alt+9"));
}
const windows = load("win32");
assert.equal(windows.items.find((item) => item.accelerator === "Ctrl+Q").click, windows.context.quitFreehand);
assert.ok(load("linux").items.some((item) => item.role === "quit"));
// Electron's own zoomIn is Ctrl+Plus, which needs Shift: Ctrl+= had no menu item answering it.
assert.deepEqual(windows.keys("zoomIn"), [["CmdOrCtrl+=", false], ["CmdOrCtrl+numadd", false]]);
assert.deepEqual(windows.keys("zoomOut"), [["CmdOrCtrl+numsub", false]]);
assert.equal(windows.items.filter((item) => item.role === "zoomIn" && item.visible !== false).length, 1);
assert.deepEqual(load("linux").keys("zoomIn"), windows.keys("zoomIn"));
assert.deepEqual(load("darwin").keys("zoomIn"), [], "macOS already zooms in with Cmd+=");

const chrome = (platform, dark) => JSON.parse(JSON.stringify(
  vm.runInContext(`windowChrome(${JSON.stringify(platform)}, ${dark})`, windows.context)));
assert.deepEqual(chrome("win32", true), { titleBarStyle: "hidden",
  titleBarOverlay: { color: "#00000000", symbolColor: "#ededef", height: 32 } });
// no background of their own: a dialog's dimming of the page reaches the corner the buttons are in
assert.deepEqual(chrome("win32", false).titleBarOverlay, { color: "#00000000", symbolColor: "#18181b", height: 32 });
assert.deepEqual(chrome("darwin", true), { titleBarStyle: "hiddenInset" });
assert.deepEqual(chrome("linux", true), {}, "Linux keeps the title bar its desktop draws");
assert.ok(main.includes("...windowChrome(process.platform, nativeTheme?.shouldUseDarkColors)"));

// The page's theme recolours the window's buttons; nothing else may reach the native call.
const send = (target, event, symbolColor) => target.listeners["title-bar"](event, symbolColor);
send(windows, { trusted: true }, "#18181b");
assert.deepEqual(JSON.parse(JSON.stringify(windows.overlays)),
  [{ color: "#00000000", symbolColor: "#18181b", height: 32 }]);
send(windows, {}, "#ffffff");
send(windows, { trusted: true }, "red");
send(windows, { trusted: true }, { symbolColor: "#ffffff" });
send(windows, { trusted: true }, null);
assert.equal(windows.overlays.length, 1, "an untrusted sender or anything but a hex colour is ignored");
const mac = load("darwin");
send(mac, { trusted: true }, "#18181b");
assert.equal(mac.overlays.length, 0, "only Windows draws the window's buttons over the page");

let bridge, sent;
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "..", "desktop", "preload.js"), "utf8"), {
  process: { platform: "win32" },
  require: () => ({ contextBridge: { exposeInMainWorld: (_, value) => { bridge = value; } }, webUtils: {},
                    ipcRenderer: { on() {}, send: (...args) => { sent = args; } } }),
});
bridge.setTitleBar("#ededef");
assert.deepEqual(JSON.parse(JSON.stringify(sent)), ["title-bar", "#ededef"]);
console.log("ok");
