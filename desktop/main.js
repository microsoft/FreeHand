// Freehand's desktop app: a window around `freehand web`.
//
// The shell has no agent logic. It asks the bundled (or development) CLI for the browser interface's server running
// in the background (`freehand web --background`, which starts one when there is none), and shows its page. The
// server outlives the app: quitting it, or closing its window, leaves running turns running, and opening it again
// shows them. The server ends by itself once idle. Sessions, settings and credentials live in Freehand's data
// folder: ~/.freehand (or $FREEHAND_HOME), or the folder chosen under Settings > About > Data folder.
const { app, BrowserWindow, Menu, dialog, ipcMain, shell, nativeImage, nativeTheme, screen } = require("electron");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ICON = path.join(__dirname, "build", "icon.png");
// macOS draws an icon as it is given, so the Dock's has the margin every Mac icon has; the full one would look large
const DOCK_ICON = path.join(__dirname, "build", "icon-mac.png");
const DEVELOPMENT = !app.isPackaged || Boolean(require("./package.json").freehandDevelopment);
const SMOKE = process.env.FREEHAND_DESKTOP_SMOKE === "1";   // load the page, report, quit: for checking a build
const recovery = require("./recovery");
const { createNotices } = require("./notice");
if (process.platform === "win32") app.setAppUserModelId("com.microsoft.freehand");  // taskbar identity and toasts
const INSTALL = process.platform === "win32"
  ? "powershell -NoProfile -Command \"irm https://raw.githubusercontent.com/microsoft/FreeHand/main/install.ps1 | iex\""
  : "curl -LsSf https://raw.githubusercontent.com/microsoft/FreeHand/main/install.sh | sh";
let win = null;
const sideWindows = new Set();                       // side chats: separate windows, separate page sessions
let unseenTurns = 0;
let serviceBin = null, restarting = null, serviceStale = false;
let address = null;                                   // the page's address, token included
let allowedOrigin = null;                             // updated whenever keepServer starts a server on a new port

// An app started from the Finder or a launcher does not get the shell's PATH, so the usual install locations are
// looked at too. FREEHAND_BIN names the command outright.
function findFreehand() {
  if (process.env.FREEHAND_BIN) return process.env.FREEHAND_BIN;
  const name = process.platform === "win32" ? "freehand.exe" : "freehand";
  if (!app.isPackaged) {
    const local = path.join(__dirname, "..", ".venv", process.platform === "win32" ? "Scripts" : "bin", name);
    try { fs.accessSync(local, fs.constants.X_OK); return local; } catch { /* use the installed CLI */ }
  }
  const bundled = path.join(process.resourcesPath || __dirname, "freehand", name);
  try { fs.accessSync(bundled, fs.constants.X_OK); return bundled; } catch { /* development checkout */ }
  const chosen = readState().cli;
  if (chosen) { try { fs.accessSync(chosen, fs.constants.X_OK); return chosen; } catch { /* moved */ } }
  const dirs = [...(process.env.PATH || "").split(path.delimiter), path.join(os.homedir(), ".local", "bin"),
                "/opt/homebrew/bin", "/usr/local/bin"];
  for (const dir of dirs) {
    const candidate = path.join(dir, name);
    try {
      fs.accessSync(candidate, fs.constants.X_OK);
      return candidate;
    } catch {
      // not here
    }
  }
  return null;
}

const statePath = () => path.join(app.getPath("userData"), "state.json");

// What the app keeps between starts: the folder last worked in, and where the window was.
function readState() {
  try {
    const state = JSON.parse(fs.readFileSync(statePath(), "utf8"));
    return state && typeof state === "object" ? state : {};
  } catch {
    return {};                                        // first start
  }
}

function remember(changes) {
  try {
    fs.mkdirSync(path.dirname(statePath()), { recursive: true });
    fs.writeFileSync(statePath(), JSON.stringify({ ...readState(), ...changes }) + "\n");
  } catch {
    // not worth stopping for
  }
}

const isFolder = (folder) => {
  try {
    return typeof folder === "string" && fs.statSync(folder).isDirectory();
  } catch {
    return false;
  }
};
const selectedFolder = () => {
  const { folder } = readState();
  return isFolder(folder) ? folder : null;
};
const lastFolder = () => selectedFolder() || os.homedir();
const rememberFolder = (folder) => { if (folder === null || isFolder(folder)) remember({ folder }); };

// Freehand's data folder (sessions, settings, credentials). The terminal's FREEHAND_HOME names it; the app can
// remember a folder of its own, passed to every service it starts. null in the state means the default.
const envDataHome = () => {
  const value = process.env.FREEHAND_HOME;
  return typeof value === "string" && value && path.isAbsolute(value) ? path.normalize(value) : null;
};
const defaultDataHome = () => envDataHome() || path.join(os.homedir(), ".freehand");
const samePath = (a, b) => {
  const norm = (p) => process.platform === "win32" ? path.resolve(p).toLowerCase() : path.resolve(p);
  return norm(a) === norm(b);
};
function dataHome() {
  const { home } = readState();
  if (typeof home === "string" && home && path.isAbsolute(home)) return path.normalize(home);
  return defaultDataHome();
}
const dataHomeIsCustom = () => {
  const { home } = readState();
  return typeof home === "string" && home && path.isAbsolute(home) && !samePath(home, defaultDataHome());
};
// What a copy leaves behind: the old server's registration, locks and logs, and git worktrees, whose files point
// at absolute paths under the old folder. Copying never deletes the old folder.
const NOT_COPIED = new Set(["web.json", "web.json.tmp", "web.log", "config.lock", "worktrees"]);
const withinFolder = (child, parent) => {
  const rel = path.relative(parent, child);
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
};
async function folderIsEmpty(folder) {
  try { return (await fs.promises.readdir(folder)).length === 0; }
  catch (error) { if (error.code === "ENOENT") return true; throw error; }
}
async function copyDataHome(from, to) {
  let entries;
  try { entries = await fs.promises.readdir(from, { withFileTypes: true }); }
  catch (error) { if (error.code === "ENOENT") return; throw error; }
  await fs.promises.mkdir(to, { recursive: true });
  for (const entry of entries) {
    if (NOT_COPIED.has(entry.name) || /^web\.log\.\d+$/.test(entry.name)) continue;
    await fs.promises.cp(path.join(from, entry.name), path.join(to, entry.name),
      { recursive: true, force: false, errorOnExist: false, verbatimSymlinks: true });
  }
}

// Resolves to the page's address and whether a busy older build is still serving it.
function startServer(bin) {
  return new Promise((resolve, reject) => {
    let out = "", err = "";
    // A .cmd shim (FREEHAND_BIN pointing at one) cannot be started by CreateProcess itself; cmd.exe runs it.
    const shim = process.platform === "win32" && /\.(cmd|bat)$/i.test(bin);
    const run = spawn(shim ? process.env.ComSpec || "cmd.exe" : bin,
      shim ? ["/d", "/c", bin, "web", "--background"] : ["web", "--background"],
      { cwd: lastFolder(), stdio: ["ignore", "pipe", "pipe"], windowsHide: true,
        env: { ...process.env, FREEHAND_HOME: dataHome() } });
    const timer = setTimeout(() => { run.kill();
      reject(new Error("Local service startup timed out (45 seconds).")); }, 45000);
    run.on("error", (error) => { clearTimeout(timer); reject(error); });
    run.stdout.on("data", (chunk) => { out += chunk; });
    run.stderr.on("data", (chunk) => { err = (err + chunk).slice(-4000); });
    run.on("exit", (code) => {
      clearTimeout(timer);
      try {
        const server = JSON.parse(out.split("\n")[0]);
        const url = new URL(server.url);
        if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" || !url.searchParams.get("token"))
          throw new Error("The CLI returned an invalid local service address.");
        resolve({ url: url.href, stale: server.stale === true });
      } catch {
        reject(new Error(err.trim() || `freehand web --background exited with status ${code}`));
      }
    });
  });
}

// While the app is open it keeps the server alive and recovers it if it stops answering. A busy older build is
// replaced once idle; ensure() checks again before stopping it, since another window may have started a task.
function keepServer(bin) {
  let misses = 0, checking = false;
  setInterval(async () => {
    if (!address || !win || restarting || checking) return;
    checking = true;
    try {
      let replace = false;
      const url = new URL(address);
      try {
        const reply = await fetch(`${url.origin}/api/ping`,
          { headers: { Authorization: `Bearer ${url.searchParams.get("token")}` }, signal: AbortSignal.timeout(5000) });
        misses = reply.ok ? 0 : misses + 1;
        if (reply.ok && serviceStale) replace = (await reply.json()).busy === false;
      } catch {
        misses += 1;
      }
      if (replace || misses >= 2) {
        misses = 0;
        try {
          await restartService(false, bin);
        } catch {
          // tried again in a minute
        }
      }
    } finally { checking = false; }
  }, 60_000);
}

function showServiceUpdate() {
  if (!win || !serviceStale) return;
  win.webContents.executeJavaScript("notice(document.documentElement.lang === 'zh-CN' ? " +
    "'应用已更新，本地服务将在当前任务结束后自动切换到新版。' : " +
    "'The app was updated. The local service will switch to the new version when running tasks finish.');")
    .catch(() => {});
}

// Asks the page to do something its own keys also do: "new", "settings", "find" (sessions), "findtext", "findnext",
// "findprev" (the conversation), "sidebar", or "folder" with a path.
const tell = (name, value) => { if (win) win.webContents.send("command", name, value); };

async function pickFolder() {
  const picked = await dialog.showOpenDialog(win, { properties: ["openDirectory", "createDirectory"] });
  if (picked.canceled || !picked.filePaths.length) return null;
  rememberFolder(picked.filePaths[0]);
  return picked.filePaths[0];
}

function buildMenu() {
  const mac = process.platform === "darwin";
  const shortcuts = readState().shortcuts || {};
  const accelerator = (name, fallback) => (shortcuts[name] || fallback).replace("Mod", "CmdOrCtrl");
  const settings = { label: "Settings…", accelerator: accelerator("settings", "Mod+,"), click: () => tell("settings") };
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    ...(mac ? [{ role: "appMenu", submenu: [{ role: "about" }, { type: "separator" }, settings,
                                             { type: "separator" }, { role: "hide" }, { role: "hideOthers" },
                                             { role: "unhide" }, { type: "separator" }, { role: "quit" }] }] : []),
    { label: "File", submenu: [
      { label: "New Session", accelerator: accelerator("new", "Mod+N"), click: () => tell("new") },
      { label: "Open Folder…", accelerator: "CmdOrCtrl+O",
        click: async () => { const folder = await pickFolder(); if (folder) tell("folder", folder); } },
      { label: "Go Anywhere…", accelerator: accelerator("switcher", "Mod+K"), click: () => tell("find") },
      ...(mac ? [] : [{ type: "separator" }, settings, { type: "separator" }, { role: "quit" }]),
    ] },
    { label: "Edit", submenu: [
      { role: "undo" }, { role: "redo" }, { type: "separator" }, { role: "cut" }, { role: "copy" },
      { role: "paste" }, { role: "selectAll" }, { type: "separator" },
      // Electron has no find of its own: the page's looks through the conversation, folded work included
      { label: "Find…", accelerator: "CmdOrCtrl+F", click: () => tell("findtext") },
      { label: "Find Next", accelerator: "CmdOrCtrl+G", click: () => tell("findnext") },
      { label: "Find Previous", accelerator: "CmdOrCtrl+Shift+G", click: () => tell("findprev") },
    ] },
    { label: "View", submenu: [
      ...[["files", "Files", "Alt+1"], ["git", "Git", "Alt+2"], ["terminal", "Terminal", "Alt+3"],
        ["tasks", "Inbox", "Alt+4"], ["health", "Service Health", "Alt+5"]].map(([key, label, fallback]) => ({
          label, accelerator: accelerator(key, fallback), click: () => tell("workbench", key),
        })),
      { type: "separator" }, { label: "Toggle Sidebar", accelerator: accelerator("sidebar", "Mod+B"),
        click: () => tell("sidebar") },
                               { type: "separator" }, { role: "reload" }, { role: "toggleDevTools" },
                               { type: "separator" },
                               { role: "resetZoom" }, { role: "zoomIn" }, { role: "zoomOut" },
                               { type: "separator" }, { role: "togglefullscreen" }] },
    { role: "windowMenu" },
    { label: "Help", submenu: [
      { label: "Service Health & Recovery", click: () => tell("workbench", "health") },
      { label: "Check for Updates…", click: async () => {
        const result = await checkUpdates();
        dialog.showMessageBox(win, { type: "info", message: result.message });
      } },
    ] },
  ]));
}

function createWindow(url) {
  allowedOrigin = new URL(url).origin;
  const bounds = readState().bounds || {};
  win = new BrowserWindow({
    width: bounds.width || 1280, height: bounds.height || 860, x: bounds.x, y: bounds.y, minWidth: 420,
    // shown once the page has drawn its first frame, never as an empty window first; until then, and while it is
    // resized, the window is the colour of the system's appearance
    minHeight: 480, show: false, title: "Freehand", icon: ICON,
    backgroundColor: nativeTheme?.shouldUseDarkColors ? "#0f0f11" : "#ffffff",
    // on macOS the page draws its own top edge and the window's buttons sit in the sidebar
    ...(process.platform === "darwin" ? { titleBarStyle: "hiddenInset" } : {}),
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, nodeIntegration: false,
                      sandbox: true },
  });
  if (!app.isPackaged) {
    require("./development").install(win.webContents.session,
      path.join(__dirname, "..", "src", "freehand", "web"), () => allowedOrigin);
  }
  win.on("close", () => { if (!SMOKE && !win.isFullScreen()) remember({ bounds: win.getNormalBounds() }); });
  win.on("focus", () => {
    notices.clear();
    unseenTurns = 0;
    if (app.dock) app.dock.setBadge("");
    win.flashFrame(false);
  });
  // The window shows Freehand's own page and nothing else: links the model writes open in the browser.
  win.webContents.setWindowOpenHandler(({ url: target }) => {
    if (/^https?:\/\//.test(target)) shell.openExternal(target);
    return { action: "deny" };
  });
  win.webContents.on("will-navigate", (event, target) => {
    let targetOrigin = "";
    try { targetOrigin = new URL(target).origin; } catch { targetOrigin = ""; }
    if (targetOrigin !== allowedOrigin) {
      event.preventDefault();
      if (/^https?:\/\//.test(target)) shell.openExternal(target);
    }
  });
  if (SMOKE) {
    win.webContents.once("did-finish-load", async () => {
      await win.webContents.executeJavaScript("new Promise(resolve => {const started = Date.now(); " +
        "const check = () => typeof view !== 'undefined' && view.overview || Date.now() - started > 10000 " +
        "? resolve() : setTimeout(check, 100); check();})");
      const report = await win.webContents.executeJavaScript(
        "({title: document.title, page: Boolean(document.getElementById('app')), " +
        "bridge: typeof window.freehandDesktop?.pickFolder, about: document.getElementById('about')?.textContent, " +
        "headerButtons: document.querySelectorAll('.head-tools > button').length, " +
        "workspaceOverview: Boolean(document.querySelector('.workspace-menu.icon')), " +
        "ready: typeof view !== 'undefined' && Boolean(view.overview), " +
        "signedIn: !location.search.includes('token=')})");
      if (process.env.FREEHAND_DESKTOP_SHOT) {        // a picture of the window, for looking at a build
        fs.writeFileSync(process.env.FREEHAND_DESKTOP_SHOT, (await win.webContents.capturePage()).toPNG());
      }
      console.log(JSON.stringify(report));
      app.exit(report.page && report.ready && report.bridge === "function" ? 0 : 1);
    });
  }
  if (!SMOKE) {
    let shown = false;
    const reveal = () => {
      if (shown || !win || win.isDestroyed()) return;
      shown = true;
      win.show();
    };
    win.once("ready-to-show", reveal);
    // a page that failed to load, or never drew, still gets its window
    win.webContents.once("did-finish-load", reveal);
    win.webContents.once("did-fail-load", reveal);
  }
  win.webContents.on("did-finish-load", showServiceUpdate);
  win.loadURL(url);
  win.webContents.on("did-navigate-in-page", (_event, target, isMainFrame) => {
    if (isMainFrame) {
      const url = new URL(target);
      if (url.origin === allowedOrigin) remember({ session: url.hash });
    }
  });
  win.on("closed", () => {
    win = null;
    notices.close();
    for (const side of [...sideWindows]) {
      if (!side.isDestroyed()) side.close();
    }
  });
}

// A side chat is an ordinary conversation in another window. It gets the preload so theme and folder dialogs work,
// but its page has its own view, EventSource and session state.
function createSideWindow(id) {
  if (!address) return false;
  const target = new URL(address);
  target.hash = `#${encodeURIComponent(String(id))}`;
  const side = new BrowserWindow({
    width: 900, height: 860, minWidth: 420, minHeight: 480, show: false, title: "Freehand side chat", icon: ICON,
    backgroundColor: nativeTheme?.shouldUseDarkColors ? "#0f0f11" : "#ffffff",
    ...(process.platform === "darwin" ? { titleBarStyle: "hiddenInset" } : {}),
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, nodeIntegration: false,
                      sandbox: true },
  });
  if (!app.isPackaged) {
    require("./development").install(side.webContents.session,
      path.join(__dirname, "..", "src", "freehand", "web"), () => allowedOrigin);
  }
  side.webContents.setWindowOpenHandler(({ url: link }) => {
    if (/^https?:\/\//.test(link)) shell.openExternal(link);
    return { action: "deny" };
  });
  side.webContents.on("will-navigate", (event, link) => {
    let targetOrigin = "";
    try { targetOrigin = new URL(link).origin; } catch { targetOrigin = ""; }
    if (targetOrigin !== allowedOrigin) {
      event.preventDefault();
      if (/^https?:\/\//.test(link)) shell.openExternal(link);
    }
  });
  side.once("ready-to-show", () => side.show());
  side.once("did-finish-load", () => side.show());
  side.on("closed", () => sideWindows.delete(side));
  sideWindows.add(side);
  side.loadURL(target.toString());
  return true;
}

ipcMain.handle("pick-folder", (event) => { assertTrusted(event); return pickFolder(); });
ipcMain.handle("last-folder", (event) => { assertTrusted(event); return selectedFolder(); });
ipcMain.handle("set-theme", (event, theme) => {       // native menus and select lists follow the page's theme
  assertTrusted(event);
  if (theme === "light" || theme === "dark" || theme === "system") nativeTheme.themeSource = theme;
  return nativeTheme.shouldUseDarkColors;
});
ipcMain.handle("open-session-window", (event, id) => {   // a side chat is a separate page and EventSource
  assertTrusted(event);
  return createSideWindow(String(id));
});
ipcMain.on("folder", (event, folder) => { if (trusted(event)) rememberFolder(folder); });
ipcMain.on("focus", (event) => {                     // a notification of the page was clicked
  if (!trusted(event) || !win) return;
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
});
// A turn ended out of sight, with notifications on: Freehand's own card (notice.js), which needs no signature.
const notices = createNotices({ BrowserWindow, screen, platform: process.platform, onOpen(id) {
  if (!win) return;
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
  if (id) tell("session", id);
} });
ipcMain.on("notify", (event, title, body, id, look) => {
  if (!trusted(event) || !win || win.isFocused()) return;
  look = look && typeof look === "object" ? look : {};
  void notices.show({ title: String(title || "Freehand").slice(0, 200), body: String(body || "").slice(0, 500),
                      id: String(id || ""), ok: Boolean(look.ok), dark: Boolean(look.dark),
                      lang: String(look.lang || "en").slice(0, 16) });
});
ipcMain.on("notice-resize", (event, height) => notices.resized(event.sender, height));
ipcMain.on("notice-open", (event, id) => notices.clicked(event.sender, id));
ipcMain.on("notice-pointer", (event, over) => notices.pointer(event.sender, over));
ipcMain.on("attention", (event) => {                 // a turn ended while the person was looking elsewhere
  if (!trusted(event) || !win || win.isFocused()) return;
  unseenTurns += 1;
  if (app.dock) app.dock.setBadge(String(unseenTurns)); else win.flashFrame(true);
});

// A check of a build is an app of its own: with the app's folder it would find the open app's lock and quit at once,
// reporting nothing, as if it had passed (and bring the open app's window forward).
if (SMOKE) app.setPath("userData", fs.mkdtempSync(path.join(os.tmpdir(), "freehand-smoke-")));
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => { if (win) { if (win.isMinimized()) win.restore(); win.focus(); } });
  app.on("before-quit", () => { app.isQuitting = true; });   // the server and its running turns carry on
  app.on("window-all-closed", () => app.quit());
  app.whenReady().then(async () => {
    if (app.dock && !app.isPackaged) app.dock.setIcon(DOCK_ICON);   // run from source, the Dock would show Electron's
    buildMenu();
    await launchWithRecovery();
  });
}

const recoveryPath = () => path.join(app.getPath("userData"), "draft-recovery.json");
function trusted(event) {
  const source = event?.senderFrame?.url || "";
  try {
    const sender = event.sender;
    return (sender === win?.webContents
      || [...sideWindows].some((side) => !side.isDestroyed() && side.webContents === sender))
      && new URL(source).origin === allowedOrigin;
  } catch { return false; }
}
function assertTrusted(event) {
  if (!trusted(event)) throw new Error("Untrusted window");
}
async function callService(route, body, url = address) {
  const base = new URL(url);
  const result = await fetch(base.origin + route, { method: body === undefined ? "GET" : "POST",
    headers: { Authorization: `Bearer ${base.searchParams.get("token")}`, "Content-Type": "application/json" },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }), signal: AbortSignal.timeout(10000) });
  const data = await result.json();
  if (!result.ok) throw new Error(data.error || "The local service refused this operation.");
  return data;
}
async function replayRecovery() {
  const changes = recovery.read(recoveryPath());
  if (Object.keys(changes).length) {
    await callService("/api/workbench/state", { changes });
    recovery.ack(recoveryPath(), changes);
  }
}
async function restartService(stop = true, bin = serviceBin, beforeStart = null) {
  if (restarting) return restarting;
  restarting = (async () => {
    const hash = win ? new URL(win.webContents.getURL()).hash : readState().session || "";
    if (win) await win.webContents.executeJavaScript(
      "keepDraft(); saveDrafts(); document.body.inert = true; notice('Reconnecting to the local service…'); " +
      "window.freehandStorage?.flush()");
    if (stop && address) {
      await callService("/api/shutdown", {});
      await new Promise((resolve) => setTimeout(resolve, 750));
    }
    if (beforeStart) await beforeStart();               // the old service is stopped: safe to copy its data
    const server = await startServer(bin);
    serviceStale = server.stale;
    if (server.stale && server.url === address) {
      showServiceUpdate();
      return;                                         // it became busy again: leave its page and stream in place
    }
    address = server.url;
    allowedOrigin = new URL(address).origin;
    await replayRecovery();
    if (win) await win.loadURL(address + hash);
  })();
  try { await restarting; } finally {
    restarting = null;
    if (win) win.webContents.executeJavaScript("document.body.inert = false").catch(() => {});
  }
}
async function launchWithRecovery() {
  let error = "";
  while (true) {
    serviceBin = findFreehand();
    if (serviceBin) {
      try {
        const server = await startServer(serviceBin);
        address = server.url;
        serviceStale = server.stale;
        await replayRecovery();
        createWindow(address + (readState().session || ""));
        keepServer(serviceBin);
        if (!DEVELOPMENT && !SMOKE) setTimeout(() => checkUpdates(), 15000);
        return;
      } catch (failure) { error = failure.message; }
    } else error = "The bundled CLI is missing. Reinstall Freehand, or choose an existing CLI for development.";
    const custom = dataHomeIsCustom();
    const buttons = ["Retry", "Choose CLI…", "Open data folder", "Installation help",
      ...(custom ? ["Use default data folder"] : []), "Quit"];
    const quit = buttons.length - 1;
    const answer = await dialog.showMessageBox({ type: "error", title: "Freehand recovery",
      message: "The local service could not start",
      detail: error + "\n\nConversations and credentials were not removed.\nData folder: " + dataHome(),
      buttons, defaultId: 0, cancelId: quit });
    if (answer.response === quit) { app.quit(); return; }
    if (answer.response === 1) {
      const chosen = await dialog.showOpenDialog({ title: "Choose the freehand executable", properties: ["openFile"] });
      if (!chosen.canceled && chosen.filePaths[0]) remember({ cli: chosen.filePaths[0] });
    }
    if (answer.response === 2) {
      await fs.promises.mkdir(dataHome(), { recursive: true }).catch(() => {});
      await shell.openPath(dataHome());
    }
    if (answer.response === 3) await dialog.showMessageBox({ type: "info", message: "Development installation",
      detail: "Released builds include the CLI. For a source checkout, install it with:\n\n" + INSTALL });
    if (custom && answer.response === 4) remember({ home: null });
  }
}
ipcMain.handle("file-thumbnail", async (event, file) => {
  if (!trusted(event)) throw new Error("Untrusted window");
  // Ask the OS for a thumbnail, never launch the file or a document application. Unsupported types stay as icons.
  if (!["darwin", "win32"].includes(process.platform) || typeof file !== "string" || file.includes("\0")
    || !path.isAbsolute(file) || /^(?:\\\\|\/\/)/.test(file)
    || !/\.(pdf|xlsx?|ods|docx?|odt|pptx?|odp|pages|numbers|key)$/i.test(file)) return "";
  try {
    const stat = await fs.promises.stat(file);
    if (!stat.isFile() || stat.size > 64_000_000) return "";
    const image = await nativeImage.createThumbnailFromPath(file, { width: 320, height: 180 });
    return image.isEmpty() ? "" : image.toDataURL();
  } catch { return ""; }
});
ipcMain.handle("save-as", async (event, name) => {
  if (!trusted(event)) throw new Error("Untrusted window");
  const result = await dialog.showSaveDialog(win, { defaultPath: path.basename(String(name || "artifact")) });
  return result.canceled ? null : result.filePath;
});
ipcMain.handle("restart-service", async (event) => {
  if (!trusted(event)) throw new Error("Untrusted window");
  await restartService(true);
  return { ok: true };
});
function rememberDataHome(folder) {
  remember({ home: folder === null || samePath(folder, defaultDataHome()) ? null : path.normalize(folder) });
}
async function switchDataHome(folder, copy) {
  const current = dataHome();
  const target = path.normalize(folder);
  if (samePath(current, target)) return { changed: false, path: current };
  if (restarting) throw new Error("The local service is already restarting. Try again in a moment.");
  if (address) {
    let busy = false;
    try { busy = (await callService("/api/ping")).busy === true; } catch { /* an unreachable service can go */ }
    if (busy) throw new Error("A task or terminal is running. Finish it before changing the data folder.");
  }
  if (copy) {
    if (withinFolder(target, current) || withinFolder(current, target))
      throw new Error("Choose a folder that is outside the current data folder.");
    if (!(await folderIsEmpty(target)))
      throw new Error("That folder is not empty. Choose an empty folder to copy into, or switch without copying.");
  }
  const previous = readState().home;
  let touched = false;
  try {
    const before = async () => {
      touched = true;
      if (copy) await copyDataHome(current, target);
      rememberDataHome(target);
    };
    await restartService(true, undefined, before);
  } catch (error) {
    if (!touched) throw error;                        // shutdown was refused: the running service is untouched
    if (readState().home !== previous) remember({ home: previous });
    try { await restartService(false); } catch { /* the recovery loop speaks on the next start */ }
    throw error;
  }
  return { changed: true, path: dataHome() };
}
async function changeDataFolder(action) {
  try { return await action(); }
  catch (error) {
    const message = error?.message || String(error);
    await dialog.showMessageBox(win, { type: "error", title: "Freehand data folder",
      message: "The data folder was not changed.", detail: message });
    return { changed: false, path: dataHome(), error: message };
  }
}
ipcMain.handle("data-folder", (event) => {
  assertTrusted(event);
  return { path: dataHome(), default: defaultDataHome(), custom: dataHomeIsCustom() };
});
ipcMain.handle("open-data-folder", async (event) => {
  assertTrusted(event);
  const folder = dataHome();
  await fs.promises.mkdir(folder, { recursive: true });
  const error = await shell.openPath(folder);
  if (error) throw new Error(error);
});
ipcMain.handle("choose-data-folder", async (event) => {
  assertTrusted(event);
  const current = dataHome();
  const picked = await dialog.showOpenDialog(win, { title: "Choose Freehand's data folder", defaultPath: current,
    properties: ["openDirectory", "createDirectory"] });
  if (picked.canceled || !picked.filePaths?.length) return { changed: false, path: current };
  const target = path.normalize(picked.filePaths[0]);
  if (samePath(target, current)) return { changed: false, path: current };
  const answer = await dialog.showMessageBox(win, { type: "question", title: "Freehand data folder",
    message: "Use this folder for Freehand's data?",
    detail: `Current: ${current}\nNew: ${target}\n\nCopying brings your conversations, settings and credentials. `
      + "Running terminals and git worktrees stay behind, and the current folder is kept.",
    buttons: ["Copy data and switch", "Switch without copying", "Cancel"], defaultId: 0, cancelId: 2 });
  if (answer.response !== 0 && answer.response !== 1) return { changed: false, path: current };
  return changeDataFolder(() => switchDataHome(target, answer.response === 0));
});
ipcMain.handle("reset-data-folder", async (event) => {
  assertTrusted(event);
  const current = dataHome(), fallback = defaultDataHome();
  if (samePath(current, fallback)) return { changed: false, path: current };
  const answer = await dialog.showMessageBox(win, { type: "question", title: "Freehand data folder",
    message: "Switch back to the default data folder?",
    detail: `${fallback}\n\nConversations in the current folder (${current}) are not copied; the folder is kept.`,
    buttons: ["Switch to default", "Cancel"], defaultId: 0, cancelId: 1 });
  if (answer.response !== 0) return { changed: false, path: current };
  return changeDataFolder(() => switchDataHome(fallback, false));
});
ipcMain.handle("save-ui-state", (event, changes) => {
  if (!trusted(event)) throw new Error("Untrusted window");
  recovery.save(recoveryPath(), changes);
});
ipcMain.handle("ack-ui-state", (event, changes) => {
  if (!trusted(event)) throw new Error("Untrusted window");
  recovery.ack(recoveryPath(), changes);
});
let installedUpdates = null;
async function checkUpdates() {
  if (DEVELOPMENT) return { message: "Updates are available in installed releases, not development builds." };
  if (!installedUpdates) {
    const metadata = require("./package.json");
    let packageType = process.env.APPIMAGE ? "AppImage" : "";
    if (process.platform === "linux" && !packageType) {
      try { packageType = fs.readFileSync(path.join(process.resourcesPath, "package-type"), "utf8").trim(); }
      catch { /* unpacked Linux builds use manual downloads */ }
    }
    const { createUpdates, prepareMacInstall } = require("./updates");
    installedUpdates = createUpdates({ currentVersion: app.getVersion(),
      channel: metadata.freehandUpdateChannel, macSigned: metadata.freehandMacSigned === true,
      platform: process.platform, arch: app.runningUnderARM64Translation ? "arm64" : process.arch, packageType,
      getUpdater: () => require("electron-updater").autoUpdater,
      showDialog: (options) => dialog.showMessageBox(win, options), openExternal: (url) => shell.openExternal(url),
      callService, prepareInstall: () => prepareMacInstall(require("electron").autoUpdater),
      recoverService: () => restartService(false), saveDrafts: async () => {
        if (!win || win.isDestroyed()) throw new Error("No window to save");
        await win.webContents.executeJavaScript("keepDraft(); saveDrafts(); window.freehandStorage?.flush()");
      },
    });
  }
  return installedUpdates();
}
ipcMain.handle("check-updates", (event) => {
  if (!trusted(event)) throw new Error("Untrusted window");
  return checkUpdates();
});

ipcMain.handle("set-shortcuts", (event, keys) => {
  if (!trusted(event) || !keys || typeof keys !== "object") throw new Error("Untrusted shortcut request");
  const allowed = new Set(["new", "switcher", "settings", "sidebar", "files", "git", "terminal", "tasks", "health",
    "panel"]);
  const values = Object.values(keys);
  if (new Set(values).size !== values.length || Object.entries(keys).some(([key, value]) => !allowed.has(key)
    || typeof value !== "string" || !/^(?:Mod\+)?(?:Alt\+)?(?:Shift\+)?[A-Z0-9,./;`=-]$/.test(value)
    || !value.includes("+") || ["Mod+Q", "Mod+W", "Mod+R", "Mod+L", "Mod+T", "Mod+C", "Mod+V", "Mod+X",
      "Mod+Z", "Mod+A"].includes(value))) throw new Error("Invalid or conflicting shortcut");
  remember({ shortcuts: keys });
  buildMenu();
});
