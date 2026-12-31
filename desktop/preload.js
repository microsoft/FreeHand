// What the page cannot do by itself: ask the system for a folder, hear the application menu, raise a hand in the
// Dock or taskbar when a turn ends in the background, show a notice and come to the front when it is clicked, and
// know where a dropped file is. Everything else goes through the same local API the browser uses.
const { contextBridge, ipcRenderer, webUtils } = require("electron");

// Match the Dock proportions at 2x: the badge overlaps the rounded corner and leaves the logo visible.
if (process.platform === "win32") {
  ipcRenderer.on("taskbar-badge", (_event, count, artwork) => {
    const icon = new Image();
    icon.onload = () => {
      const size = 128, margin = 16, radius = 30;
      const x = size - 18, y = margin + 16;
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = size + margin;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(icon, 0, margin, size, size);
      ctx.save();
      ctx.shadowColor = "rgba(0, 0, 0, .24)";
      ctx.shadowBlur = 7;
      ctx.shadowOffsetY = 3;
      ctx.fillStyle = "#f63c33";
      ctx.arc(x, y, radius, 0, 2 * Math.PI);
      ctx.fill();
      ctx.restore();
      ctx.fillStyle = "white";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.font = '500 30px "Segoe UI", system-ui, sans-serif';
      ctx.fillText(count > 99 ? "99+" : String(count), x, y, 48);
      ipcRenderer.send("taskbar-badge", count, canvas.toDataURL());
    };
    icon.src = artwork;
  });
}

contextBridge.exposeInMainWorld("freehandDesktop", {
  platform: process.platform,
  ...(process.platform === "win32" ? { quitFreehand: () => ipcRenderer.invoke("quit-freehand") } : {}),
  pickFolder: () => ipcRenderer.invoke("pick-folder"),
  setShortcuts: (keys) => ipcRenderer.invoke("set-shortcuts", keys),
  saveAs: (name) => ipcRenderer.invoke("save-as", String(name)),
  restartService: () => ipcRenderer.invoke("restart-service"),
  automaticUpdates: (value) => ipcRenderer.invoke("automatic-updates", value),
  updateSettings: (mode) => ipcRenderer.invoke("update-settings", mode),
  workFinished: () => ipcRenderer.send("work-finished"),
  installUpdate: () => ipcRenderer.invoke("install-update"),
  checkUpdates: () => ipcRenderer.invoke("check-updates"),
  saveUIState: (changes) => ipcRenderer.invoke("save-ui-state", changes),
  ackUIState: (changes) => ipcRenderer.invoke("ack-ui-state", changes),
  lastFolder: () => ipcRenderer.invoke("last-folder"),
  rememberFolder: (folder) => ipcRenderer.send("folder", folder === null ? null : String(folder)),
  attention: () => ipcRenderer.send("attention"),
  // Windows: the window's buttons are drawn over the page, in the colour of the page's text
  setTitleBar: (symbolColor) => ipcRenderer.send("title-bar", String(symbolColor || "")),
  focus: () => ipcRenderer.send("focus"),
  notify: (title, body, id, look) => ipcRenderer.send("notify", String(title || ""), String(body || ""),
    String(id || ""), { ok: Boolean(look?.ok), dark: Boolean(look?.dark), lang: String(look?.lang || "") }),
  // a file dropped on the page or picked: its path on disk ("" for one that has none, such as pasted data)
  pathFor: (file) => { try { return webUtils.getPathForFile(file) || ""; } catch { return ""; } },
  thumbnailFor: async (file) => {
    try {
      const path = webUtils.getPathForFile(file);
      return path ? await ipcRenderer.invoke("file-thumbnail", path) : "";
    } catch { return ""; }
  },
  onCommand: (listener) => ipcRenderer.on("command", (event, name, value) => listener(name, value)),
});
