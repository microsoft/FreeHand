// Freehand's desktop app: a window around `freehand web`.
//
// The shell has no agent logic. It asks the bundled (or development) CLI for the browser interface's server running
// in the background (`freehand web --background`, which starts one when there is none), and shows its page. The
// server normally outlives the window. Windows also offers a full quit that stops an idle server. The server
// ends by itself once idle. Sessions, settings and credentials are the terminal's, in ~/.freehand.
const { app, BrowserWindow, Menu, Tray, dialog, ipcMain, shell, nativeImage, nativeTheme, screen }
  = require("electron");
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
const { loginShellEnvironment, mergeShellEnvironment } = require("./shellenv");
const SCRIPTS = "https://raw.githubusercontent.com/microsoft/FreeHand/main";
const INSTALL = process.platform === "win32" ? ".\\install.ps1 (in the Windows Beta source folder)"
  : `curl -LsSf ${SCRIPTS}/install.sh | sh`;
let win = null, tray = null, quittingFully = false;
let unseenTurns = 0, taskbarArt;
let serviceBin = null, restarting = null, serviceStale = false;
let serviceEnv = process.env;                        // the child service gets the login shell's missing exports
let shellTimedOut = false;                            // said once, on the first page
let address = null;                                   // the page's address, token included
let allowedOrigin = null;                             // updated whenever keepServer starts a server on a new port

// An app started from the Finder or a launcher does not get the shell's PATH, so the usual install locations are
// looked at too. FREEHAND_BIN names the command outright.
function findFreehand() {
  if (process.env.FREEHAND_BIN) return process.env.FREEHAND_BIN;
  const windows = process.platform === "win32", cli = windows ? "freehand.exe" : "freehand";
  if (!app.isPackaged) {
    const local = path.join(__dirname, "..", ".venv", windows ? "Scripts" : "bin", cli);
    try { fs.accessSync(local, fs.constants.X_OK); return local; } catch { /* use the installed CLI */ }
  }
  const bundled = path.join(process.resourcesPath || __dirname, "freehand", cli);
  try { fs.accessSync(bundled, fs.constants.X_OK); return bundled; } catch { /* development checkout */ }
  const chosen = readState().cli;
  if (chosen) { try { fs.accessSync(chosen, fs.constants.X_OK); return chosen; } catch { /* moved */ } }
  const dirs = [...(process.env.PATH || "").split(path.delimiter), path.join(os.homedir(), ".local", "bin"),
                "/opt/homebrew/bin", "/usr/local/bin"];
  for (const dir of dirs) {
    const candidate = path.join(dir, cli);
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

// Resolves to the page's address and whether a busy older build is still serving it.
function startServer(bin) {
  return new Promise((resolve, reject) => {
    let out = "", err = "";
    // windowsHide: the CLI is a console program, and Windows would otherwise open a console window for it.
    const run = spawn(bin, ["web", "--background"],
      { cwd: lastFolder(), env: serviceEnv, stdio: ["ignore", "pipe", "pipe"], windowsHide: true });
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
    if (!address || !win || restarting || checking || applyingUpdate || quittingFully) return;
    checkIfDue();
    checking = true;
    try {
      let replace = false;
      const url = new URL(address);
      try {
        const monitor = shouldRetryUpdate();
        const reply = await fetch(`${url.origin}/api/ping${monitor ? "?update=1" : ""}`,
          { headers: { Authorization: `Bearer ${url.searchParams.get("token")}` }, signal: AbortSignal.timeout(5000) });
        misses = reply.ok ? 0 : misses + 1;
        const health = reply.ok && (serviceStale || monitor) ? await reply.json() : null;
        replace = serviceStale && health?.busy === false;
        if (monitor) considerUpdate(health);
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

function showShellTimeout() {
  if (!win || !shellTimedOut) return;
  shellTimedOut = false;
  const message = "Your shell took too long to start, so Freehand could not read the API keys set there. "
    + "Save the key in Settings, or remove slow commands from your shell's startup files.";
  win.webContents.executeJavaScript(`notice(window.freehandI18n?.translate(${JSON.stringify(message)})
    ?? ${JSON.stringify(message)});`)
    .catch(() => {});
}

function showServiceUpdate() {
  if (!win || !serviceStale) return;
  const message = "The app was updated. The local service will switch to the new version when running tasks finish.";
  // The running service may still be serving a page from before language packs were added.
  win.webContents.executeJavaScript(`notice(window.freehandI18n?.translate(${JSON.stringify(message)})
    ?? ${JSON.stringify(message)});`)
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

// The window's own top edge. macOS: no title bar, the window's buttons sit in the sidebar. Windows: no title bar and
// no menu bar (its shortcuts still work), only the three window buttons over the page's top strip: the system's light
// title bar and a white menu bar sat on a dark page. Linux keeps what its desktop draws.
// The buttons have no background of their own, so the page shows behind them, dimmed with it under a dialog; a
// colour of theirs stayed a bright block in the corner.
const TITLE_BAR_HEIGHT = 32, TITLE_BAR_CLEAR = "#00000000";
function titleBarColors(dark) {
  return { color: TITLE_BAR_CLEAR, symbolColor: dark ? "#ededef" : "#18181b" };
}
function windowChrome(platform, dark) {
  if (platform === "darwin") return { titleBarStyle: "hiddenInset" };
  if (platform !== "win32") return {};
  return { titleBarStyle: "hidden", titleBarOverlay: { ...titleBarColors(dark), height: TITLE_BAR_HEIGHT } };
}

function buildMenu() {
  const mac = process.platform === "darwin";
  const quit = process.platform === "win32"
    ? { label: quitLabel(), accelerator: "Ctrl+Q", click: quitFreehand } : { role: "quit" };
  // Electron's zoomIn answers to Ctrl+Plus, which a keyboard types as Ctrl+Shift+=: zooming out worked and zooming in
  // did not. Ctrl+= zooms in as it does in a browser, and so do the number pad's keys.
  const zoomKeys = mac ? [] : [["zoomIn", "CmdOrCtrl+="], ["zoomIn", "CmdOrCtrl+numadd"],
    ["zoomOut", "CmdOrCtrl+numsub"]].map(([role, accelerator]) => ({ role, accelerator, visible: false }));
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
      ...(mac ? [] : [{ type: "separator" }, settings, { type: "separator" }, quit]),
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
                               { role: "resetZoom" }, { role: "zoomIn" }, { role: "zoomOut" }, ...zoomKeys,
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

// A hidden Electron window may have a ready DOM while the compositor still shows only backgroundColor.
async function smokeFrame(contents) {
  let waiting;
  for (let attempt = 0; attempt < 120; attempt++) {
    waiting = await contents.executeJavaScript(`
      document.getElementById('splash') ? 'opening animation' :
      (typeof iconsAsking !== 'undefined' && iconsAsking) || document.querySelector('.setup-tile .initial')
        ? 'service icons' : ''`);
    if (!waiting) {
      // A hidden window's last painted frame can still contain the initials the DOM just replaced.
      await contents.executeJavaScript(`new Promise((resolve, reject) => {
        const timeout = setTimeout(() => reject(new Error('No paint')), 3000);
        requestAnimationFrame(() => requestAnimationFrame(() => { clearTimeout(timeout); resolve(); }));
      })`);
      const image = await contents.capturePage();
      const pixels = image.resize({ width: 96, height: 64 }).toBitmap();
      if (pixels.some((value, i) => Math.abs(value - pixels[i % 4]) > 12)) return image;
    }
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error(waiting ? `Still waiting for ${waiting}` : 'The desktop window stayed blank');
}

const MIN_WIDTH = 420, MIN_HEIGHT = 480, MAX_WINDOW_DIMENSION = 32_768;
// Both Electron rectangles are in device-independent pixels, even across displays with different scales.
function onScreen({ x, y, width, height }) {
  return screen.getAllDisplays().some(({ workArea: area }) =>
    x < area.x + area.width && x + width > area.x && y < area.y + area.height && y + height > area.y);
}

function centeredBounds() {
  const area = screen.getPrimaryDisplay().workArea;
  const width = Math.min(1280, area.width), height = Math.min(860, area.height);
  return { x: area.x + Math.floor((area.width - width) / 2), y: area.y + Math.floor((area.height - height) / 2),
    width, height };
}

function initialBounds(bounds) {
  const { x, y, width, height } = bounds || {};
  // Reject corrupt sizes, not windows that happen to be larger than today's work area.
  if (![x, y, width, height].every(Number.isSafeInteger) || width < MIN_WIDTH || height < MIN_HEIGHT
      || width > MAX_WINDOW_DIMENSION || height > MAX_WINDOW_DIMENSION || !onScreen(bounds)) return centeredBounds();
  return { x, y, width, height };
}

function windowMode() {
  return { maximized: win.isMaximized(), fullscreen: win.isFullScreen() };
}
// A tray-only restart may be followed by a quit or another update before the window is ever shown.
const modeToSave = () => win.pendingMode || windowMode();
function restoreWindowMode(mode) {
  if (mode.fullscreen === true) win.setFullScreen(true);
  else if (mode.maximized === true) win.maximize();
}

function centerWindow() {
  const mode = windowMode();
  const move = () => {
    if (win.isMaximized()) win.unmaximize();
    win.setBounds(centeredBounds());
    restoreWindowMode(mode);
  };
  if (!mode.fullscreen) return move();
  // On macOS leaving full screen is asynchronous. Move the normal window, not its full-screen space.
  win.once("leave-full-screen", move);
  win.setFullScreen(false);
}

function showWindow() {
  if (!win) return;
  if (win.isMinimized()) win.restore();
  if (!onScreen(win.getBounds())) centerWindow();
  win.show();
  win.focus();
}

const chinese = () => app.getLocale().startsWith("zh");
const quitLabel = () => chinese() ? "完全退出 Freehand" : "Quit Freehand completely";

function createWindowsTray() {
  try {
    tray = new Tray(ICON);
    tray.setToolTip("Freehand");
    tray.on("click", showWindow);
    tray.on("balloon-click", showWindow);
    tray.setContextMenu(Menu.buildFromTemplate([
      { label: chinese() ? "打开 Freehand" : "Open Freehand", click: showWindow },
      { type: "separator" },
      { label: quitLabel(), click: quitFreehand },
    ]));
  } catch {
    // Never hide the window if Windows could not create a way back in.
    tray?.destroy();
    tray = null;
  }
}

async function saveWindowDrafts() {
  if (!win || win.isDestroyed()) throw new Error("No window to save");
  const saved = await win.webContents.executeJavaScript(
    "keepDraft(); saveDrafts(); window.freehandStorage.flush()");
  if (saved !== true) throw new Error("Drafts were not saved");
}

async function quitFreehand() {
  if (!win || quittingFully || applyingUpdate) return;
  const zh = chinese();
  if (restarting) { showWindow(); return; }
  quittingFully = true;
  win.setEnabled(false);
  let message = zh ? "无法连接本机服务，请稍后重试。" : "Could not reach the local service. Try again shortly.";
  try {
    const health = await callService("/api/ping");
    message = zh ? "请先结束正在运行的任务并关闭内置终端，再完全退出 Freehand。"
      : "Finish running tasks and close integrated terminals before quitting Freehand.";
    if (health.busy !== false) throw new Error("Service busy");
    message = zh ? "未能保存草稿，请检查草稿后重试。" : "Could not save drafts. Check your drafts and try again.";
    await saveWindowDrafts();
    message = zh ? "本机服务未能停止。请检查是否有任务或终端正在运行。"
      : "Could not stop the local service. Check for running tasks or terminals.";
    await callService("/api/shutdown", { only_if_idle: true });
  } catch {
    win.setEnabled(true);
    showWindow();
    await dialog.showMessageBox(win, { type: "warning", title: "Freehand", message });
    quittingFully = false;
    return;
  }
  // A queued installer must not try to save drafts or stop the same service twice.
  try { if (backgroundUpdates && installOnQuit()) await backgroundUpdates.apply({ serviceStopped: true }); }
  finally { app.quit(); }
}

function createWindow(url) {
  allowedOrigin = new URL(url).origin;
  win = new BrowserWindow({
    ...initialBounds(readState().bounds), minWidth: MIN_WIDTH, minHeight: MIN_HEIGHT,
    // shown once the page has drawn its first frame, never as an empty window first; until then, and while it is
    // resized, the window is the colour of the system's appearance
    show: false, title: "Freehand", icon: ICON,
    backgroundColor: nativeTheme?.shouldUseDarkColors ? "#0f0f11" : "#ffffff",
    ...windowChrome(process.platform, nativeTheme?.shouldUseDarkColors),
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, nodeIntegration: false,
                      sandbox: true, backgroundThrottling: !SMOKE },
  });
  if (process.platform === "win32" && !SMOKE) createWindowsTray();
  if (!app.isPackaged) {
    require("./development").install(win.webContents.session,
      path.join(__dirname, "..", "src", "freehand", "web"), () => allowedOrigin);
  }
  win.on("close", () => { if (!SMOKE) remember({ bounds: win.getNormalBounds(), ...modeToSave() }); });
  win.on("focus", () => {
    notices.clear();
    if (app.dock) app.dock.setBadge("");
    else if (process.platform === "win32") {
      if (unseenTurns) win.setIcon(ICON);
    } else win.flashFrame(false);
    unseenTurns = 0;
  });
  win.webContents.on("context-menu", (_, { isEditable, selectionText, editFlags }) => {
    if (isEditable) {
      Menu.buildFromTemplate([
        { role: "undo", enabled: editFlags.canUndo }, { role: "redo", enabled: editFlags.canRedo },
        { type: "separator" },
        { role: "cut", enabled: editFlags.canCut }, { role: "copy", enabled: editFlags.canCopy },
        { role: "paste", enabled: editFlags.canPaste },
        { type: "separator" }, { role: "selectAll", enabled: editFlags.canSelectAll },
      ]).popup({ window: win });
    } else if (selectionText && editFlags.canCopy) {
      Menu.buildFromTemplate([{ role: "copy" }]).popup({ window: win });
    }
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
      let passed = false;
      try {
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
        const frame = await smokeFrame(win.webContents);
        if (process.env.FREEHAND_DESKTOP_SHOT) fs.writeFileSync(process.env.FREEHAND_DESKTOP_SHOT, frame.toPNG());
        console.log(JSON.stringify(report));
        passed = report.page && report.ready && report.bridge === "function";
      } catch (error) {
        console.error("The desktop smoke check could not capture a rendered page.");
        if (error.message === "Still waiting for service icons") console.error("Service icons still show initials.");
      }
      // Only this smoke profile owns the service. Release its installed executable before uninstalling.
      try {
        await callService("/api/shutdown", {});
        app.exit(passed ? 0 : 1);
      } catch {
        app.exit(1);
      }
    });
  }
  if (!SMOKE) {
    let shown = false;
    const reveal = () => {
      if (shown || !win || win.isDestroyed()) return;
      shown = true;
      revealAfterUpdate();
    };
    win.once("ready-to-show", reveal);
    // a page that failed to load, or never drew, still gets its window
    win.webContents.once("did-finish-load", reveal);
    win.webContents.once("did-fail-load", reveal);
  }
  win.webContents.on("did-finish-load", showServiceUpdate);
  win.webContents.on("did-finish-load", showShellTimeout);
  win.loadURL(url);
  win.webContents.on("did-navigate-in-page", (_event, target, isMainFrame) => {
    if (isMainFrame) {
      const url = new URL(target);
      if (url.origin === allowedOrigin) remember({ session: url.hash });
    }
  });
  let explainedTray = false;
  // A normal window close can precede before-quit. Keep the renderer alive until its drafts are flushed.
  win.on("close", (event) => {
    if (quittingFully && app.isQuitting) return;
    if (applyingUpdate || quittingFully) { event.preventDefault(); return; }
    if (tray && !app.isQuitting) {
      event.preventDefault();
      win.hide();
      if (!explainedTray) {
        explainedTray = true;
        tray.displayBalloon({ title: "Freehand", silent: true, content: chinese()
          ? "Freehand 仍在后台运行。右键点击托盘图标可完全退出。"
          : "Freehand is still running. Right-click its tray icon to quit completely." });
      }
      return;
    }
    if (!backgroundUpdates?.ready() || !installOnQuit()) return;
    event.preventDefault();
    applyingUpdate = true;
    win.setEnabled(false);
    backgroundUpdates.apply().finally(() => {
      applyingUpdate = false;
      app.quit();
    });
  });
  win.on("closed", () => {
    tray?.destroy();
    tray = null;
    win = null;
    notices.close();
  });
}

ipcMain.handle("pick-folder", (event) => { assertTrusted(event); return pickFolder(); });
ipcMain.handle("last-folder", (event) => { assertTrusted(event); return selectedFolder(); });
ipcMain.on("folder", (event, folder) => { if (trusted(event)) rememberFolder(folder); });
ipcMain.on("focus", (event) => { if (trusted(event)) showWindow(); });
if (process.platform === "win32") ipcMain.handle("quit-freehand", (event) => {
  assertTrusted(event);
  return quitFreehand();
});
// A turn ended out of sight, with notifications on: Freehand's own card (notice.js), which needs no signature.
const notices = createNotices({ BrowserWindow, screen, platform: process.platform, onOpen(id) {
  showWindow();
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
  if (app.dock) app.dock.setBadge(String(unseenTurns));
  else if (process.platform === "win32") {
    // Windows fixes native overlays at the lower right. Compose the window icon for an upper-right count.
    taskbarArt ??= nativeImage.createFromPath(ICON).resize({ width: 128 }).toDataURL();
    win.webContents.send("taskbar-badge", unseenTurns, taskbarArt);
  } else win.flashFrame(true);
});
ipcMain.on("taskbar-badge", (event, count, png) => {
  // Drawing in the renderer takes a round trip. A focus change or another turn can supersede it.
  if (process.platform !== "win32" || !trusted(event) || !win || win.isFocused() || !unseenTurns) return;
  if (count !== unseenTurns || typeof png !== "string" || !png.startsWith("data:image/png;base64,")) return;
  win.setIcon(nativeImage.createFromDataURL(png));
});

// Take the snapshot before Electron adds its lock and Chromium preferences. An absent update key alone
// is ambiguous: older builds never wrote it for people who kept the default.
function emptyProfile() {
  if (DEVELOPMENT || SMOKE) return false;
  try { return fs.readdirSync(app.getPath("userData")).length === 0; }
  catch (error) { return error.code === "ENOENT"; }
}
const newProfile = emptyProfile();
let updateIntro = false;
function initializeUpdates() {
  if (!newProfile || !canRestartForUpdate()) return;
  try {
    fs.mkdirSync(path.dirname(statePath()), { recursive: true });
    const defaults = { updateMode: "auto", automaticUpdates: true };
    fs.writeFileSync(statePath(), JSON.stringify(defaults) + "\n", { flag: "wx", mode: 0o600 });
    updateIntro = true;
  } catch { /* Never overwrite an existing profile or infer restart permission after a failed write. */ }
}

// A check of a build is an app of its own: with the app's folder it would find the open app's lock and quit at once,
// reporting nothing, as if it had passed (and bring the open app's window forward).
if (SMOKE) {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-smoke-"));
  app.setPath("userData", profile);
  process.env.FREEHAND_HOME = path.join(profile, "home");
}
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", showWindow);
  app.on("before-quit", () => { app.isQuitting = true; });
  app.on("window-all-closed", () => app.quit());
  app.whenReady().then(async () => {
    if (app.dock && !app.isPackaged) app.dock.setIcon(DOCK_ICON);   // run from source, the Dock would show Electron's
    require("electron").powerMonitor?.on("resume", cancelCountdown);
    buildMenu();
    await launchWithRecovery();
  });
}

const recoveryPath = () => path.join(app.getPath("userData"), "draft-recovery.json");
function trusted(event) {
  const source = event?.senderFrame?.url || "";
  try { return event.sender === win?.webContents && new URL(source).origin === allowedOrigin; } catch { return false; }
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
  if (!result.ok) {
    const error = new Error(data.error || "The local service refused this operation.");
    error.status = result.status;
    throw error;
  }
  return data;
}
async function replayRecovery() {
  const changes = recovery.read(recoveryPath());
  if (!Object.keys(changes).length || await replay(changes)) return;
  // One draft that is too large must not take the other drafts out of the app with it.
  const refused = {};
  for (const part of recovery.parts(changes)) {
    if (await replay(part)) continue;
    for (const [key, value] of Object.entries(part)) {
      refused[key] = value && typeof value === "object" ? { ...refused[key], ...value } : value;
    }
  }
  if (!Object.keys(refused).length) return;
  // Retrying a rejected draft on every launch would keep the window from ever opening.
  const backup = recovery.preserve(recoveryPath(), refused);
  recovery.ack(recoveryPath(), refused);
  const answer = await dialog.showMessageBox({ type: "warning", title: "Freehand",
    message: "Some unsaved changes could not be restored.",
    detail: `Freehand saved a separate recovery copy at:\n${backup}`,
    buttons: ["Continue", "Show in folder"], defaultId: 0, cancelId: 0 });
  if (answer.response === 1) shell.showItemInFolder(backup);
}
// False when the service will never take these changes; other failures are worth another try.
async function replay(changes) {
  const body = { changes: recovery.forService(changes) };
  // The service hangs up on a larger request before reading it, which looks like a lost connection here.
  if (!recovery.fits(body)) return false;
  try { await callService("/api/workbench/state", body); } catch (error) {
    if (error.status === 400 || error.status === 413) return false;
    throw error;
  }
  recovery.ack(recoveryPath(), changes);
  return true;
}
async function restartService(stop = true, bin = serviceBin) {
  if (quittingFully) return;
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
// An installed app opened from the Finder or Dock has launchd's environment, not the shell startup files'. Read
// them once before asking the CLI for the service. The app itself keeps its environment; only the child gets it.
let preparedEnvironment = null;
function prepareServiceEnvironment() {
  if (!preparedEnvironment) preparedEnvironment = (async () => {
    if (process.platform === "win32" || !app.isPackaged || SMOKE) return;
    serviceEnv = mergeShellEnvironment(process.env, await loginShellEnvironment({
      env: process.env, onTimeout: () => { shellTimedOut = true; } }));
  })();
  return preparedEnvironment;
}

async function launchWithRecovery() {
  initializeUpdates();
  await prepareServiceEnvironment();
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
        if (!DEVELOPMENT && !SMOKE) setTimeout(checkIfDue, 15000);
        return;
      } catch (failure) { error = failure.message; }
    } else error = "The bundled CLI is missing. Reinstall Freehand, or choose an existing CLI for development.";
    if (SMOKE) { app.exit(1); return; }
    const answer = await dialog.showMessageBox({ type: "error", title: "Freehand recovery",
      message: "The local service could not start",
      detail: error + "\n\nConversations and credentials were not removed.",
      buttons: ["Retry", "Choose CLI…", "Open data folder", "Installation help", "Quit"], defaultId: 0, cancelId: 4 });
    if (answer.response === 4) { app.quit(); return; }
    if (answer.response === 1) {
      const chosen = await dialog.showOpenDialog({ title: "Choose the freehand executable", properties: ["openFile"] });
      if (!chosen.canceled && chosen.filePaths[0]) remember({ cli: chosen.filePaths[0] });
    }
    if (answer.response === 2) await shell.openPath(process.env.FREEHAND_HOME || path.join(os.homedir(), ".freehand"));
    if (answer.response === 3) await dialog.showMessageBox({ type: "info", message: "Development installation",
      detail: "To install from a source checkout, run:\n\n" + INSTALL });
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
    // A square box gives portrait pages enough pixels for the card's width. macOS labels the thumbnail with the
    // requested size whatever the page's shape, and toDataURL() stretches it to that; toPNG() keeps the real pixels.
    const image = await nativeImage.createThumbnailFromPath(file, { width: 320, height: 320 });
    return image.isEmpty() ? "" : "data:image/png;base64," + image.toPNG().toString("base64");
  } catch { return ""; }
});
ipcMain.handle("save-as", async (event, name) => {
  if (!trusted(event)) throw new Error("Untrusted window");
  const result = await dialog.showSaveDialog(win, { defaultPath: path.basename(String(name || "artifact")) });
  return result.canceled ? null : result.filePath;
});
ipcMain.handle("restart-service", async (event) => {
  if (!trusted(event)) throw new Error("Untrusted window");
  if (applyingUpdate) throw new Error("Update in progress");
  await restartService(true);
  return { ok: true };
});
ipcMain.handle("save-ui-state", (event, changes) => {
  if (!trusted(event)) throw new Error("Untrusted window");
  recovery.save(recoveryPath(), changes);
});
ipcMain.handle("ack-ui-state", (event, changes) => {
  if (!trusted(event)) throw new Error("Untrusted window");
  recovery.ack(recoveryPath(), changes);
});
let installedUpdates = null, backgroundUpdates = null, applyingUpdate = false;
function updateOptions() {
  const metadata = require("./package.json");
  let packageType = process.env.APPIMAGE ? "AppImage" : "";
  if (process.platform === "linux" && !packageType) {
    try { packageType = fs.readFileSync(path.join(process.resourcesPath, "package-type"), "utf8").trim(); }
    catch { /* unpacked Linux builds use manual downloads */ }
  }
  return { currentVersion: app.getVersion(), channel: metadata.freehandUpdateChannel,
    macSigned: metadata.freehandMacSigned === true,
    platform: process.platform, arch: app.runningUnderARM64Translation ? "arm64" : process.arch, packageType,
    callService, saveDrafts: saveWindowDrafts };
}

function automaticUpdates() {
  const value = readState().automaticUpdates;
  return value === undefined || value === true;
}
// An old preference to install at quit is not permission to restart an open app.
function canRestartForUpdate() {
  return !DEVELOPMENT && !SMOKE && (process.platform === "win32" ||
    (process.platform === "linux" && path.isAbsolute(process.env.APPIMAGE || "")));
}
function updateMode() {
  const state = readState();
  if (state.updateMode === "off") return "off";
  if (state.automaticUpdates !== undefined && state.automaticUpdates !== true) return "notify";
  if (canRestartForUpdate() && state.updateMode !== "auto") return "quit";
  return "auto";
}
const installOnQuit = () => automaticUpdates() && updateMode() !== "off";
let availableVersion = "", held = "", later = null, countdown = null;
function setHold(reason) {
  if (held === reason) return;
  held = reason;
  if (reason && reason !== "later") tell("update-ready", backgroundUpdates.version());
  else tell("update-status");
}
function cancelCountdown() {
  if (countdown) tell("cancel-update");
  countdown = null;
}
function canStartUpdate() {
  return canRestartForUpdate() && win && !win.isDestroyed() && !serviceStale && !restarting && !quittingFully
    && !applyingUpdate && !checkingUpdates && backgroundUpdates?.ready() && automaticUpdates();
}
function shouldRetryUpdate() {
  return canStartUpdate() && !countdown && updateMode() === "auto" &&
    !(later?.version === backgroundUpdates.version() && later.until > Date.now());
}
function foreground() {
  return win.isFocused() && win.isVisible() && !win.isMinimized();
}
async function askRenderer(script, seconds) {
  let timer;
  try {
    return await Promise.race([win.webContents.executeJavaScript(script),
      new Promise(resolve => { timer = setTimeout(() => resolve(false), seconds * 1000); })]);
  } finally { clearTimeout(timer); }
}

// Receiving the download and finishing a turn are both reasons to retry. The heartbeat covers missed events.
async function considerUpdate(health) {
  if (!shouldRetryUpdate()) return;
  const attempt = { version: backgroundUpdates.version() };
  countdown = attempt;
  try {
    health ??= await callService("/api/ping?update=1");
    if (countdown !== attempt) return;
    if (health.busy !== false || !health.update_ticket) return setHold(health.update_blocked || "work");
    if (await askRenderer("canSaveForUpdate()", 5) !== true) return setHold("draft");
    if (countdown !== attempt) return;
    setHold("");
    const warn = foreground();
    if (warn) {
      // No countdown in a stalled, removed or reloaded page may silently authorize a restart.
      const answer = await askRenderer(`confirmDesktopUpdate(${JSON.stringify(attempt.version)})`, 40);
      if (countdown !== attempt) return;
      if (answer === "later") {
        later = { version: attempt.version, until: Date.now() + UPDATE_INTERVAL };
        return setHold("later");
      }
      if (answer !== "now" && answer !== "timeout") return;
    }
    if (countdown === attempt && attempt.version === backgroundUpdates.version()) {
      await restartForUpdate({ ticket: health.update_ticket, warn, version: attempt.version });
    }
  } catch {
    if (countdown === attempt) setHold("work");
  } finally {
    if (countdown === attempt) cancelCountdown();
  }
}

async function restartForUpdate(attempt = null) {
  if (!canStartUpdate()) return false;
  if (!attempt) cancelCountdown();
  applyingUpdate = true;
  let stopped = false, committed = false, blocker = "work";
  try {
    const health = attempt || await callService("/api/ping?update=1");
    const ticket = health.ticket || health.update_ticket;
    if (!ticket) {
      setHold(health.update_blocked || "work");
      return false;
    }
    blocker = "install";
    await backgroundUpdates.installAndRestart(async (version) => {
      const valid = () => !restarting && !quittingFully && automaticUpdates() && (!attempt ||
        (version === attempt.version && updateMode() === "auto" && (attempt.warn || !foreground())));
      blocker = "work";
      if (!valid()) throw new Error("Activity resumed");
      win.setEnabled(false);
      blocker = "draft";
      if (await askRenderer("prepareDesktopUpdate()", 30) !== true || !valid()) throw new Error("Not safe to restart");
      const resume = { version, at: Date.now(), hidden: Boolean(tray && !win.isVisible() && !win.isMinimized()),
        minimized: win.isMinimized(), ...modeToSave(), inactive: !foreground() };
      remember({ resume, bounds: win.getNormalBounds(), session: new URL(win.webContents.getURL()).hash });
      if (readState().resume?.at !== resume.at) throw new Error("Could not save window state");
      blocker = "work";
      const response = await callService("/api/shutdown", { only_if_idle: true, update_ticket: ticket });
      if (response.ok !== true) throw new Error("Shutdown refused");
      stopped = true;
      blocker = "install";
      if (!valid()) throw new Error("Activity resumed");
    }, () => {
      // NSIS reopens the app itself. Electron's default Linux executable lives on the old, temporary mount.
      app.relaunch({ execPath: process.env.APPIMAGE, args: ["--updated"] });
    });
    committed = true;
    quittingFully = true;
    app.quit();
    return true;
  } catch {
    setHold(blocker);
    if (blocker === "install") later = { version: backgroundUpdates.version(), until: Date.now() + UPDATE_INTERVAL };
    // A refused shutdown leaves the original page intact. A failed handoff must bring its service back.
    if (stopped) {
      try { await restartService(false); } catch { /* keepServer retries on the next heartbeat */ }
    }
    return false;
  } finally {
    if (!committed) {
      applyingUpdate = false;
      remember({ resume: null });
      if (win && !win.isDestroyed()) win.setEnabled(true);
    }
  }
}

function revealAfterUpdate() {
  const state = readState();
  const { resume } = state;
  if (resume) remember({ resume: null });
  if (!resume || !process.argv.includes("--updated") || resume.version !== app.getVersion()
      || Date.now() - resume.at > 600_000) {
    restoreWindowMode(state);
    return win.show();
  }
  if (resume.hidden && tray) {
    // maximize() can show a hidden window. Wait for the user to open it from the tray.
    win.pendingMode = { maximized: resume.maximized === true, fullscreen: resume.fullscreen === true };
    win.once("show", () => {
      win.pendingMode = null;
      restoreWindowMode(resume);
    });
    return;
  }
  restoreWindowMode(resume);
  if (resume.minimized) return win.minimize();
  if (resume.inactive) win.showInactive();
  else win.show();
}

ipcMain.handle("update-settings", (event, mode) => {
  assertTrusted(event);
  const restart = canRestartForUpdate();
  if (mode !== undefined) {
    if (applyingUpdate || quittingFully || !["auto", "notify", "off"].includes(mode)) {
      throw new Error("Invalid update preference");
    }
    const previous = updateMode();
    remember({ updateMode: mode, automaticUpdates: mode === "auto" });
    if (readState().updateMode !== mode) throw new Error("Could not save update preference");
    updateIntro = false;
    cancelCountdown();
    later = null;
    held = availableVersion = "";
    if (mode !== "auto") backgroundUpdates?.clear();
    if (previous === "quit" && mode === "auto" && backgroundUpdates?.ready()) considerUpdate();
    else if (mode !== "off" && !DEVELOPMENT && !SMOKE) checkUpdates(true);
  }
  const native = installedUpdates?.version?.();
  const version = native || backgroundUpdates?.version?.() || "";
  const intro = updateIntro;
  updateIntro = false;
  return { mode: updateMode(), restart, held, available: availableVersion, version, native: Boolean(native), intro };
});
ipcMain.on("work-finished", event => { if (trusted(event)) considerUpdate(); });
ipcMain.handle("install-update", (event) => {
  assertTrusted(event);
  if (process.platform === "linux" && !canRestartForUpdate() && backgroundUpdates?.ready()
      && !checkingUpdates && !serviceStale && installOnQuit()) return quitFreehand();
  return restartForUpdate();
});

const UPDATE_INTERVAL = 6 * 60 * 60 * 1000;
let lastUpdateCheck = null, checkingUpdates = false;

// The service heartbeat also runs in the tray. Use wall time so the first tick after sleep catches up once.
function checkIfDue() {
  if (DEVELOPMENT || SMOKE || !win || win.isDestroyed() || restarting || applyingUpdate || quittingFully) return;
  if (updateMode() === "off") return;
  const elapsed = Date.now() - lastUpdateCheck;
  if (lastUpdateCheck !== null && elapsed >= 0 && elapsed < UPDATE_INTERVAL) return;
  return checkUpdates(true);
}

function startBackgroundUpdates(options) {
  backgroundUpdates ??= require("./background-updates").createBackground({ ...options,
    directory: path.join(app.getPath("userData"), "updates"),
    enabled: () => !restarting && automaticUpdates(),
    reveal: (file) => shell.showItemInFolder(file),
    onCurrent: () => {
      cancelCountdown();
      held = availableVersion = "";
      tell("update-status");
    },
    onReady: (version) => {
      cancelCountdown();
      later = null;
      held = "";
      if (!canRestartForUpdate() || updateMode() !== "auto") tell("update-ready", version);
      else tell("update-status");
    },
  });
  return backgroundUpdates.check();
}

ipcMain.handle("automatic-updates", (event, value) => {
  assertTrusted(event);
  if (value !== undefined) {
    if (typeof value !== "boolean") throw new Error("Invalid update preference");
    if (applyingUpdate) throw new Error("Update in progress");
    remember({ automaticUpdates: value, updateMode: null });
    if (automaticUpdates() !== value) throw new Error("Could not save update preference");
    if (value && !DEVELOPMENT && !SMOKE) checkUpdates(true);
    else backgroundUpdates?.clear();
  }
  return automaticUpdates();
});

async function checkUpdates(scheduled = false) {
  if (DEVELOPMENT) return { message: "Updates are available in installed releases, not development builds." };
  if (checkingUpdates || applyingUpdate || quittingFully) return { message: "An update check is already in progress." };
  checkingUpdates = true;
  lastUpdateCheck = Date.now();
  try {
    return await runUpdateCheck(scheduled);
  } finally {
    checkingUpdates = false;
    if (scheduled) considerUpdate();
    else tell("update-status");
  }
}

async function runUpdateCheck(scheduled) {
  const options = updateOptions();
  if (scheduled) {
    // A native download awaits explicit confirmation. Never start another installer alongside it.
    if (installedUpdates?.ready()) return;
    if (automaticUpdates() && !(options.platform === "darwin" && options.macSigned)) {
      return startBackgroundUpdates(options);
    }
  } else {
    if (await backgroundUpdates?.showDownloaded()) return { message: "Open the downloaded disk image to install." };
    if (backgroundUpdates?.ready()) return { message: canRestartForUpdate()
      ? "Update downloaded. Open Settings → About to install it." : "Update downloaded. Quit when idle to install." };
  }
  if (!installedUpdates) {
    const { createUpdates, prepareMacInstall } = require("./updates");
    installedUpdates = createUpdates({ ...options,
      onAvailable: (version, scheduled) => {
        if (scheduled && updateMode() === "off") return;
        availableVersion = version;
        if (scheduled) tell(version ? "update-available" : "update-status", version);
      },
      getUpdater: () => require("electron-updater").autoUpdater,
      showDialog: (options) => dialog.showMessageBox(win, options), openExternal: (url) => shell.openExternal(url),
      prepareInstall: () => prepareMacInstall(require("electron").autoUpdater),
      recoverService: () => restartService(false),
    });
  }
  return installedUpdates({ scheduled });
}
ipcMain.handle("check-updates", (event) => {
  if (!trusted(event)) throw new Error("Untrusted window");
  return checkUpdates();
});

// The page's theme can differ from the system's: the window's buttons on Windows are drawn in the page's ink.
ipcMain.on("title-bar", (event, symbolColor) => {
  if (!trusted(event) || process.platform !== "win32" || typeof symbolColor !== "string"
    || !/^#[0-9a-f]{6}$/i.test(symbolColor)) return;
  win.setTitleBarOverlay({ color: TITLE_BAR_CLEAR, symbolColor, height: TITLE_BAR_HEIGHT });
});

ipcMain.handle("set-shortcuts", (event, keys) => {
  if (!trusted(event) || !keys || typeof keys !== "object") throw new Error("Untrusted shortcut request");
  const allowed = new Set(["new", "switcher", "settings", "sidebar", "files", "git", "terminal", "tasks", "health",
    "panel"]);
  const values = Object.values(keys);
  if (new Set(values).size !== values.length || Object.entries(keys).some(([key, value]) => !allowed.has(key)
    || typeof value !== "string" || !/^(?:Mod\+)?(?:Alt\+)?(?:Shift\+)?[A-Z0-9,./;`=-]$/.test(value)
    || !value.includes("+") || ["Mod+Q", "Mod+W", "Mod+R", "Mod+L", "Mod+T", "Mod+C", "Mod+V", "Mod+X",
      "Mod+Z", "Mod+A", "Mod+O"].includes(value))) throw new Error("Invalid or conflicting shortcut");
  remember({ shortcuts: keys });
  buildMenu();
});
