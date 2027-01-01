// The manual updater also works for old releases. Background installs require GitHub's exact asset digest and size.
const fs = require("node:fs/promises");
const path = require("node:path");
const { createHash } = require("node:crypto");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { publishedReleases, latestRelease, installerURL } = require("./updates");

async function verified(file, asset) {
  try {
    const stat = await fs.lstat(file);
    if (!stat.isFile() || stat.size !== asset.size) return false;
    const hash = createHash("sha256");
    for await (const chunk of require("node:fs").createReadStream(file)) hash.update(chunk);
    return `sha256:${hash.digest("hex")}` === asset.digest;
  } catch { return false; }
}

// Let Chromium handle OS download marking. Isolate it from browsing, cookies and user-initiated downloads.
function downloadInstaller(url, file, size) {
  const session = require("electron").session.fromPartition("freehand-updates");
  return new Promise((resolve, reject) => {
    let item;
    const timer = setTimeout(() => { item?.cancel(); finish(false); }, 600_000);
    const finish = (ok) => {
      clearTimeout(timer);
      session.removeListener("will-download", begin);
      if (ok) resolve(); else reject(new Error("Incomplete update download"));
    };
    const begin = (event, candidate) => {
      if (candidate.getURLChain()[0] !== url || candidate.getTotalBytes() !== size) {
        event.preventDefault(); finish(false); return;
      }
      item = candidate;
      item.setSavePath(file);
      item.once("done", (_, state) => finish(state === "completed"));
    };
    session.once("will-download", begin);
    try { session.downloadURL(url); } catch { finish(false); }
  });
}

// Only the local cache directory and a fixed name determine the executable, never release metadata.
const windowsSetup = (directory) => path.join(directory, "Freehand-Setup.exe");

async function installWindows(directory, asset, launch, restart) {
  const file = windowsSetup(directory);
  if (!await verified(file, asset)) throw new Error("Installer changed");
  const args = ["/S", "--updated"];
  if (restart) args.push("--force-run");
  const setup = launch(file, args, { detached: true, stdio: "ignore" });
  await once(setup, "spawn");
  setup.unref();
}

async function installPackage(file, packageType, asset, appImage = process.env.APPIMAGE, relaunch) {
  if (packageType === "AppImage") {
    if (!path.isAbsolute(appImage) || !(await fs.lstat(appImage)).isFile()) throw new Error("No installed AppImage");
    // A cache on another filesystem must not turn replacement into an unlink followed by a partial copy.
    const temp = await fs.mkdtemp(path.join(path.dirname(appImage), ".freehand-"));
    try {
      const copy = path.join(temp, "new.AppImage");
      await fs.copyFile(file, copy);
      if (!await verified(copy, asset)) throw new Error("AppImage copy failed verification");
      await fs.chmod(copy, 0o755);
      const previous = path.join(temp, "old.AppImage");
      if (relaunch) await fs.link(appImage, previous);
      await fs.rename(copy, appImage);
      if (relaunch) {
        try { relaunch(); } catch (error) {
          await fs.rename(previous, appImage);
          throw error;
        }
      }
    } finally { await fs.rm(temp, { recursive: true, force: true }).catch(() => {}); }
  } else {
    // Use system authorization, with normal package signature policy. Do not disable GPG checks for RPMs.
    const args = packageType === "deb" ? ["/usr/bin/apt-get", "-y", "--no-remove", "install", file]
      : ["/usr/bin/dnf", "-y", "upgrade", file];
    // Never kill a package manager mid-transaction because of an output limit or a timer.
    const manager = spawn("/usr/bin/pkexec", args, { stdio: "ignore" });
    const [code] = await once(manager, "exit");
    if (code !== 0) throw new Error("Package installation refused");
  }
}

function createBackground({ directory, platform, arch, packageType, currentVersion, channel, enabled,
  callService, saveDrafts, onReady, onCurrent, reveal, releases = publishedReleases, download = downloadInstaller,
  install = installPackage, launch = spawn }) {
  let pending, queued, diskImage, notified;
  async function stage() {
    if (!enabled() || (platform === "linux" && !["AppImage", "deb", "rpm"].includes(packageType))) return;
    const release = latestRelease(await releases(channel), currentVersion, channel);
    if (!enabled()) return;
    // A successful check can retract a previously offered release. Network errors never reach here.
    if (!release) {
      if (queued || diskImage) {
        clear();
        onCurrent?.();
      }
      return;
    }
    const url = installerURL(release, platform, arch, packageType);
    if (!url) return;
    const asset = release.assets.find((entry) => entry.browser_download_url === url
      && entry.name === decodeURIComponent(url.split("/").at(-1)));
    if (!asset || !/^sha256:[0-9a-f]{64}$/.test(asset.digest) || !Number.isSafeInteger(asset.size)
      || asset.size < 1 || asset.size > 1024 ** 3) return;
    await fs.mkdir(directory, { recursive: true, mode: 0o700 });
    const file = platform === "win32" ? windowsSetup(directory) : path.join(directory, asset.name);
    // A quit during download can leave a partial file behind. This directory belongs to the single app instance.
    for (const old of await fs.readdir(directory, { withFileTypes: true })) {
      if (old.isDirectory() && /^download-[a-zA-Z0-9]{6}$/.test(old.name)) {
        await fs.rm(path.join(directory, old.name), { recursive: true, force: true });
      }
    }
    if (!await verified(file, asset)) {
      const temp = await fs.mkdtemp(path.join(directory, "download-"));
      try {
        const partial = path.join(temp, path.basename(file));
        await download(url, partial, asset.size);
        if (!enabled() || !await verified(partial, asset)) return;
        await fs.rename(partial, file);
      } finally { await fs.rm(temp, { recursive: true, force: true }); }
    }
    if (!enabled()) return;
    // Keep only the latest verified installer in this private cache, never files in the user's Downloads folder.
    for (const old of await fs.readdir(directory, { withFileTypes: true })) {
      if (old.isFile() && old.name !== path.basename(file) && /^(Freehand-|freehand-desktop[-_])/.test(old.name)) {
        await fs.unlink(path.join(directory, old.name)).catch(() => {});
      }
    }
    if (!enabled()) return;
    const staged = { file, asset, version: release.tag_name.slice(1) };
    if (platform === "darwin") diskImage = staged;
    else queued = staged;
    if (notified !== staged.version) {
      notified = staged.version;
      onReady?.(staged.version);
    }
  }
  async function showDownloaded() {
    const image = diskImage;
    if (!image || !await verified(image.file, image.asset)) return false;
    reveal(image.file);
    return true;
  }
  function check() {
    if (!pending) pending = stage().catch(() => {}).finally(() => { pending = null; });
    return pending;
  }
  function ready() { return Boolean(queued && enabled()); }
  // The caller owns service recovery. Keep the staged file when a late activity check vetoes the restart.
  async function installAndRestart(stop, relaunch) {
    if (!ready() || pending || !(platform === "win32" || (platform === "linux" && packageType === "AppImage"))) {
      throw new Error("No restartable update");
    }
    const item = queued;
    if (!await verified(item.file, item.asset) || item !== queued || !ready()) throw new Error("Update changed");
    await stop(item.version);
    if (platform === "win32") await installWindows(directory, item.asset, launch, true);
    else await install(item.file, packageType, item.asset, process.env.APPIMAGE, relaunch);
    queued = null;
  }
  async function apply({ serviceStopped = false } = {}) {
    if (!ready()) return;
    const { file, asset } = queued;
    queued = null;
    try {
      if (!await verified(file, asset)) return;
      if (!serviceStopped) {
        if ((await callService("/api/ping")).busy !== false) return;
        await saveDrafts();
        if (!enabled() || (await callService("/api/ping")).busy !== false) return;
        await callService("/api/shutdown", { only_if_idle: true });
      }
      if (platform === "win32") await installWindows(directory, asset, launch);
      else await install(file, packageType, asset);
    } catch { /* Ordinary quit still succeeds. The next launch rechecks the release and verifies the cache. */ }
  }
  const version = () => (queued || diskImage)?.version;
  function clear() { queued = diskImage = notified = null; }
  return { check, ready, apply, installAndRestart, version, showDownloaded, clear };
}

module.exports = { createBackground, installPackage };
