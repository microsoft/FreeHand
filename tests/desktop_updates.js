const assert = require("node:assert/strict");
const { test } = require("node:test");
const { EventEmitter } = require("node:events");
const { createUpdates, publishedReleases, latestRelease, installerURL, prepareMacInstall }
  = require("../desktop/updates");
const base = "https://github.com/microsoft/FreeHand/releases";
function release(version = "0.2.0", changes = {}) {
  const names = [`Freehand-${version}-arm64.dmg`, `Freehand-${version}.dmg`, `Freehand-${version}.AppImage`,
    `freehand-desktop_${version}_amd64.deb`, `freehand-desktop-${version}.x86_64.rpm`,
    `Freehand-Setup-${version}.exe`];
  return { tag_name: `v${version}`, draft: false, prerelease: true,
    assets: names.map((name) => ({ name, browser_download_url: `${base}/download/v${version}/${name}` })), ...changes };
}
function fixture(options = {}) {
  const calls = [], answers = [], engine = new EventEmitter();
  Object.defineProperty(engine, "channel", {
    get() { return this.selectedChannel; },
    set(value) { this.selectedChannel = value; this.allowDowngrade = true; },
  });
  engine.setFeedURL = (feed) => calls.push(["feed", feed]);
  engine.checkForUpdates = async () => {
    calls.push(["check"]);
    return { updateInfo: { version: "0.2.0", freehandMacSigned: true,
      files: ["Freehand-0.2.0-arm64-mac.zip", "Freehand-0.2.0-mac.zip", "Freehand-0.2.0.AppImage",
        "freehand-desktop_0.2.0_amd64.deb"].map((url) => ({ url, sha512: "fixture-hash" })) } };
  };
  engine.downloadUpdate = async () => { calls.push(["download"]); };
  engine.quitAndInstall = (...args) => { calls.push(["quit", ...args]); };
  const config = { currentVersion: "0.1.1", channel: "preview", platform: "darwin", arch: "arm64", macSigned: true,
    getUpdater: () => { calls.push(["updater"]); return engine; },
    releases: async (channel) => { calls.push(["releases", channel]); return [release()]; },
    showDialog: async (dialog) => { calls.push(["dialog", dialog]); return { response: answers.shift() ?? 1 }; },
    openExternal: async (url) => { calls.push(["open", url]); },
    callService: async (route) => { calls.push([route]); return { busy: false }; },
    prepareInstall: async () => { calls.push(["verify"]); },
    recoverService: async () => { calls.push(["recover"]); },
    saveDrafts: async () => { calls.push(["save"]); }, ...options };
  return { calls, answers, engine, config, check: createUpdates(config),
    count: (name) => calls.filter((entry) => entry[0] === name).length };
}

test("preview discovers numeric GitHub prereleases; stable excludes previews and drafts; never downgrade", () => {
  const versions = [release("0.10.0"), release("0.9.0"), release("2.0.0", { draft: true }),
    release("0.8.0", { prerelease: false }), release("3.0.0-beta.1", { prerelease: false }),
    release("0.3.0", { tag_name: "other-tag" })];
  assert.equal(latestRelease(versions, "0.1.1", "preview").tag_name, "v3.0.0-beta.1");
  assert.equal(latestRelease(versions.slice(0, 4), "0.1.1", "preview").tag_name, "v0.10.0");
  assert.equal(latestRelease(versions, "0.1.1", "stable").tag_name, "v0.8.0");
  assert.equal(latestRelease([release("0.1.1"), release("0.1.0")], "0.1.1", "preview"), null);
  assert.throws(() => latestRelease([], "invalid", "stable"));
  assert.throws(() => latestRelease([], "0.1.1", "unknown"));
});

test("release requests are bounded and unauthenticated, with stable-only 404 handling", async () => {
  const request = async (url, options) => {
    assert.equal(url, "https://api.github.com/repos/microsoft/FreeHand/releases?per_page=100");
    assert.ok(options.signal instanceof AbortSignal);
    assert.equal(options.headers.Authorization, undefined);
    return { ok: true, json: async () => [release()] };
  };
  assert.equal((await publishedReleases("preview", request))[0].tag_name, "v0.2.0");
  assert.deepEqual(await publishedReleases("stable", async (url) => {
    assert.ok(url.endsWith("/latest")); return { status: 404 };
  }), []);
  for (const status of [403, 429, 500]) {
    await assert.rejects(publishedReleases("preview", async () => ({ status })), /discovery failed/);
  }
  await assert.rejects(publishedReleases("preview", async () => ({ ok: true, json: async () => ({}) })));
  await assert.rejects(publishedReleases("stable", async () => { throw new Error("offline"); }), /offline/);
});

test("manual links select the exact architecture and package, never arbitrary asset URLs", () => {
  assert.ok(installerURL(release(), "darwin", "arm64").endsWith("-arm64.dmg"));
  assert.ok(installerURL(release(), "darwin", "x64").endsWith("0.2.0.dmg"));
  assert.ok(installerURL(release(), "linux", "x64", "deb").endsWith("_amd64.deb"));
  assert.ok(installerURL(release(), "linux", "x64", "AppImage").endsWith(".AppImage"));
  assert.ok(installerURL(release(), "linux", "x64", "rpm").endsWith(".x86_64.rpm"));
  assert.equal(installerURL(release(), "linux", "arm64"), null);
  const malicious = release();
  malicious.assets.forEach((asset) => { asset.browser_download_url = "https://example.invalid/installer"; });
  assert.equal(installerURL(malicious, "darwin", "arm64"), null);
});

test("unsigned Mac uses the matching manual installer, without loading the native updater", async () => {
  const f = fixture({ macSigned: false }); f.answers.push(0);
  assert.match((await f.check()).message, /Opened the official download/);
  assert.equal(f.count("updater"), 0);
  assert.equal(f.calls.find(([name]) => name === "open")[1], `${base}/download/v0.2.0/Freehand-0.2.0-arm64.dmg`);
});

test("scheduled notices respect Later without silencing manual checks or a newer release", async () => {
  let latest = release();
  const f = fixture({ macSigned: false, releases: async () => [latest] });
  await f.check({ scheduled: true });
  await f.check({ scheduled: true });
  assert.equal(f.count("dialog"), 1);
  await f.check();
  assert.equal(f.count("dialog"), 2);
  latest = release("0.2.1");
  await f.check({ scheduled: true });
  assert.equal(f.count("dialog"), 3);
});

test("a scheduled check never starts installation of a postponed native update", async () => {
  const f = fixture();
  f.answers.push(0, 1);
  await f.check();
  await f.check({ scheduled: true });
  assert.equal(f.count("dialog"), 2);
  assert.equal(f.count("download"), 1);
  assert.equal(f.count("quit"), 0);
});

test("unsupported and missing packages offer the official release page instead of another architecture", async () => {
  const f = fixture({ platform: "linux", arch: "arm64" }); f.answers.push(0);
  await f.check();
  assert.equal(f.calls.find(([name]) => name === "open")[1], `${base}/tag/v0.2.0`);
  assert.equal(f.count("updater"), 0);
});

test("download Later retains the update; the next check installs without network or a second download", async () => {
  const f = fixture(); f.answers.push(0, 1, 0);
  assert.match((await f.check()).message, /Update downloaded/);
  assert.equal(f.count("quit"), 0);
  assert.match((await f.check()).message, /Restarting/);
  for (const name of ["releases", "updater", "check", "download", "quit"]) assert.equal(f.count(name), 1, name);
  assert.deepEqual(f.calls.filter(([name]) => ["/api/ping", "verify", "save", "/api/shutdown", "quit"].includes(name)),
    [["/api/ping"], ["verify"], ["save"], ["/api/shutdown"], ["quit", false, true]]);
  assert.equal(f.engine.autoDownload, false);
  assert.equal(f.engine.autoInstallOnAppQuit, false);
  assert.equal(f.engine.allowPrerelease, true);
  assert.equal(f.engine.allowDowngrade, false);
  assert.equal(f.engine.channel, "latest");
  assert.equal(f.engine.listenerCount("error"), 1);
  assert.equal(f.calls.find(([name]) => name === "feed")[1].url, `${base}/download/v0.2.0/`);
});

test("Download Later does not download and can be retried", async () => {
  const f = fixture();
  assert.match((await f.check()).message, /postponed/);
  assert.equal(f.count("download"), 0);
  f.answers.push(0, 1);
  await f.check();
  assert.equal(f.count("download"), 1);
  assert.equal(f.engine.listenerCount("error"), 1);
});

test("busy and unknown service state block installation but keep the downloaded update", async () => {
  for (const health of [{ busy: true }, {}]) {
    let state = health;
    const f = fixture({ callService: async () => state }); f.answers.push(0, 0, 0);
    assert.match((await f.check()).message, /Finish running tasks/);
    assert.equal(f.count("save"), 0); assert.equal(f.count("quit"), 0);
    state = { busy: false };
    await f.check();
    assert.equal(f.count("download"), 1); assert.equal(f.count("quit"), 1);
  }
});

for (const failing of ["/api/ping", "save", "/api/shutdown"]) {
  test(`${failing} failure never quits or loses the downloaded update`, async () => {
    let fail = true;
    const invoke = async (step) => {
      if (fail && failing === step) throw new Error("not ready");
      return { busy: false };
    };
    const f = fixture({ saveDrafts: () => invoke("save"), callService: invoke }); f.answers.push(0, 0, 0);
    assert.match((await f.check()).message, /Installation could not start/);
    assert.equal(f.count("quit"), 0);
    fail = false;
    await f.check();
    assert.equal(f.count("quit"), 1); assert.equal(f.count("download"), 1);
  });
}

test("concurrent checks share one operation and do not duplicate dialogs", async () => {
  let resolve;
  const f = fixture({ releases: () => new Promise((done) => { resolve = done; }) });
  const a = f.check(), b = f.check();
  assert.equal(a, b);
  resolve([release()]);
  await Promise.all([a, b]);
  assert.equal(f.count("dialog"), 1);
});

for (const eventError of [false, true]) {
  test(`failed downloads are retryable, including asynchronous errors (${eventError})`, async () => {
    const f = fixture(); f.answers.push(0, 1);
    f.engine.downloadUpdate = async () => {
      if (eventError) f.engine.emit("error", new Error("signature or checksum"));
      else throw new Error("offline");
    };
    await f.check();
    assert.equal(f.count("quit"), 0);
    assert.match(f.calls.filter(([name]) => name === "dialog").at(-1)[1].detail, /Automatic update failed/);
    f.engine.downloadUpdate = async () => {};
    f.answers.push(0, 0);
    await f.check();
    assert.equal(f.count("quit"), 1);
    assert.equal(f.engine.listenerCount("error"), 1);
  });
}

test("a signed client refuses automatic installation of an unsigned target or mismatched metadata", async () => {
  for (const info of [{ version: "0.2.0", freehandMacSigned: false }, { version: "0.1.0" }, null]) {
    const f = fixture();
    f.engine.checkForUpdates = async () => info && { updateInfo: info };
    await f.check();
    assert.equal(f.count("download"), 0); assert.equal(f.count("quit"), 0);
    assert.match(f.calls.find(([name]) => name === "dialog")[1].buttons[0], /download/);
  }
});

test("Linux AppImage and deb use native updates; stable clients opt out of prereleases", async () => {
  for (const packageType of ["AppImage", "deb"]) {
    const f = fixture({ platform: "linux", arch: "x64", packageType, channel: "stable",
      releases: async () => [release("0.2.0", { prerelease: false })] });
    f.answers.push(0, 0);
    await f.check();
    assert.equal(f.count("quit"), 1); assert.equal(f.engine.allowPrerelease, false);
  }
});

test("offline discovery is not reported as up to date; a later check can retry", async () => {
  let offline = true;
  const f = fixture({ releases: async () => { if (offline) throw new Error("network"); return []; } });
  assert.match((await f.check()).message, /check failed/);
  offline = false;
  assert.match((await f.check()).message, /up to date/);
  assert.equal(f.count("updater"), 0);
});


test("Mac native signature validation completes before service shutdown, and removes its listeners", async () => {
  for (const outcome of ["success", "error", "throw", "timeout"]) {
    const native = new EventEmitter();
    native.checkForUpdates = () => {
      if (outcome === "throw") throw new Error("signature");
      if (outcome === "success") native.emit("update-downloaded");
      if (outcome === "error") native.emit("error", new Error("signature"));
    };
    const staged = prepareMacInstall(native, 5);
    if (outcome === "success") await staged;
    else await assert.rejects(staged, /signature|timed out/);
    assert.equal(native.listenerCount("error"), 0);
    assert.equal(native.listenerCount("update-downloaded"), 0);
  }
});

test("native signature failure never shuts down the service", async () => {
  const f = fixture({ prepareInstall: async () => {
    f.engine.emit("error", new Error("signature mismatch"));
    throw new Error("signature mismatch");
  } });
  f.answers.push(0, 0, 1);
  await f.check();
  assert.equal(f.count("/api/shutdown"), 0);
  assert.equal(f.count("save"), 0);
  assert.equal(f.count("quit"), 0);
  assert.match(f.calls.filter(([name]) => name === "dialog").at(-1)[1].detail, /verification or installation failed/);
});

test("installer rejection after shutdown restores the service and offers a manual download", async () => {
  const f = fixture({ platform: "linux", arch: "x64", packageType: "deb" }); f.answers.push(0, 0, 1);
  f.engine.quitAndInstall = () => f.engine.emit("error", new Error("package manager refused"));
  await f.check();
  assert.equal(f.count("/api/shutdown"), 1);
  assert.equal(f.count("recover"), 1);
});


test("an incomplete feed never silently falls back from Apple Silicon to Intel", async () => {
  const f = fixture();
  f.engine.checkForUpdates = async () => ({ updateInfo: { version: "0.2.0", freehandMacSigned: true,
    files: [{ url: "Freehand-0.2.0-mac.zip", sha512: "fixture-hash" }] } });
  await f.check();
  assert.equal(f.count("download"), 0);
  assert.match(f.calls.find(([name]) => name === "dialog")[1].detail, /Automatic update failed/);
});


test("Windows offers only a matching official x64 installer and never installs in place", async () => {
  const f = fixture({ platform: "win32", arch: "x64" });
  f.answers.push(0);
  await f.check();
  assert.equal(f.calls.find(([name]) => name === "open")[1], `${base}/download/v0.2.0/Freehand-Setup-0.2.0.exe`);
  assert.equal(f.count("updater"), 0);
  assert.equal(f.count("/api/shutdown"), 0);
  assert.equal(installerURL(release(), "win32", "arm64"), null);
});

test("Windows checks without offering another platform or a non-official URL", async () => {
  const version = release();
  version.assets.at(-1).browser_download_url = "https://example.invalid/Freehand-Setup-0.2.0.exe";
  const f = fixture({ platform: "win32", arch: "x64", releases: async () => [version] });
  const result = await f.check();
  assert.match(result.message, /source/);
  assert.deepEqual(f.calls, []);
});

test("RPM updates offer a manual RPM download, never native installation or another package format", async () => {
  for (const missing of [false, true]) {
    const published = release();
    if (missing) published.assets = published.assets.filter((asset) => !asset.name.endsWith(".rpm"));
    const f = fixture({ platform: "linux", arch: "x64", packageType: "rpm", releases: async () => [published] });
    f.answers.push(0);
    await f.check();
    assert.equal(f.count("updater"), 0);
    assert.equal(f.count("quit"), 0);
    assert.equal(f.calls.find(([name]) => name === "open")[1], missing ? `${base}/tag/v0.2.0`
      : `${base}/download/v0.2.0/freehand-desktop-0.2.0.x86_64.rpm`);
  }
});

const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const { createHash } = require('node:crypto');
const content = Buffer.from('offline installer');
const digest = `sha256:${createHash('sha256').update(content).digest('hex')}`;
async function background(t, platform, packageType, changes = {}) {
  const { createBackground } = require('../desktop/background-updates');
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'updates '));
  t.after(() => fs.rm(directory, { recursive: true, force: true }));
  const calls = [], target = release();
  for (const asset of target.assets) Object.assign(asset, { size: content.length, digest });
  const options = { directory, platform, packageType, arch: 'x64', currentVersion: '0.1.0', channel: 'preview',
    enabled: () => true, releases: async () => [target],
    download: async (url, file) => { calls.push('download'); await fs.writeFile(file, content); },
    onReady: platform === 'darwin' ? () => calls.push('mac') : null, reveal: () => calls.push('reveal'),
    saveDrafts: async () => { calls.push('save'); },
    callService: async (route) => { calls.push(route); return { busy: false }; },
    launch: (file, args, options) => {
      calls.push(path.basename(file));
      assert.equal(file, path.join(directory, 'Freehand-Setup.exe'));
      assert.deepEqual(args, ['/S', '--updated']);
      assert.deepEqual(options, { detached: true, stdio: 'ignore' });
      const setup = new EventEmitter();
      setup.unref = () => calls.push('detached');
      queueMicrotask(() => setup.emit('spawn'));
      return setup;
    },
    install: async (file) => { calls.push(path.basename(file)); }, ...changes };
  return { ...createBackground(options), calls, target, directory };
}
for (const [platform, type, file] of [['win32', '', 'Freehand-Setup.exe'],
  ['linux', 'AppImage', 'Freehand-0.2.0.AppImage'], ['linux', 'deb', 'freehand-desktop_0.2.0_amd64.deb'],
  ['linux', 'rpm', 'freehand-desktop-0.2.0.x86_64.rpm']]) {
  test(`${platform} ${type} only installs the verified package on idle exit`, async (t) => {
    const b = await background(t, platform, type);
    await Promise.all([b.check(), b.check()]);
    assert.deepEqual(b.calls, ['download']);
    assert.ok(b.ready());
    await b.apply();
    const expected = ['download', '/api/ping', 'save', '/api/ping', '/api/shutdown', file];
    if (platform === 'win32') expected.push('detached');
    assert.deepEqual(b.calls, expected);
    assert.equal(b.ready(), false);
  });
}

test('Windows full quit installs a verified update without contacting the stopped service', async (t) => {
  const b = await background(t, 'win32', '');
  await b.check();
  await b.apply({ serviceStopped: true });
  assert.deepEqual(b.calls, ['download', 'Freehand-Setup.exe', 'detached']);
});

test('Windows rechecks its fixed local installer after service shutdown', async (t) => {
  let stopped = false;
  const b = await background(t, 'win32', '', {
    callService: async (route) => {
      if (route === '/api/shutdown') {
        await fs.writeFile(path.join(b.directory, 'Freehand-Setup.exe'), 'changed');
        stopped = true;
      }
      return { busy: false };
    },
  });
  await b.check();
  await b.apply();
  assert.ok(stopped);
  assert.deepEqual(b.calls, ['download', 'save']);
});

test('Mac downloads for the exact architecture, reveals it and never runs it', async (t) => {
  const b = await background(t, 'darwin', '', { arch: 'arm64' });
  await b.check();
  assert.ok((await fs.readdir(b.directory)).includes('Freehand-0.2.0-arm64.dmg'));
  await b.apply();
  assert.deepEqual(b.calls, ['download', 'mac']);
});

test('invalid, mismatched or changed assets are never installed', async (t) => {
  for (const change of ['url', 'missing', 'hash', 'size', 'after']) {
    const b = await background(t, 'win32', '');
    const asset = b.target.assets.at(-1);
    if (change === 'url') asset.browser_download_url = 'https://example.invalid';
    if (change === 'missing') delete asset.digest;
    if (change === 'hash') asset.digest = 'sha256:' + '0'.repeat(64);
    if (change === 'size') asset.size++;
    await b.check();
    if (change === 'after') await fs.writeFile(path.join(b.directory, 'Freehand-Setup.exe'), 'tampered');
    await b.apply();
    assert.ok(!b.calls.includes('/api/shutdown') && !b.calls.some((call) => call.endsWith('.exe')));
  }
});

test('disabled updates, busy services, draft errors and shutdown refusal never launch an installer', async (t) => {
  for (const failure of ['off', 'late', 'busy', 'unknown', 'race', 'save', 'shutdown']) {
    let enabled = failure !== 'off', pings = 0;
    const b = await background(t, 'win32', '', { enabled: () => enabled,
      saveDrafts: async () => { if (failure === 'save') throw new Error('disk full'); },
      callService: async (route) => {
        if (route === '/api/shutdown') {
          assert.equal(failure, 'shutdown'); throw new Error('refused');
        }
        return failure === 'unknown' ? {} : { busy: failure === 'busy' || (failure === 'race' && ++pings > 1) };
      } });
    await b.check();
    if (failure === 'late') enabled = false;
    await b.apply();
    assert.deepEqual(b.calls, failure === 'off' ? [] : ['download']);
  }
});

test('an offline recheck preserves the queued installer and a verified newer one can replace it', async (t) => {
  let offline = false;
  const b = await background(t, 'linux', 'deb', { releases: async () => {
    if (offline) throw new Error('offline');
    return [b.target];
  } });
  await b.check();
  offline = true;
  await b.check();
  assert.ok(b.ready());
  assert.deepEqual(b.calls, ['download']);
  offline = false;
  b.target.tag_name = 'v0.2.1';
  b.target.assets = release('0.2.1').assets.map(asset => ({ ...asset, digest, size: content.length }));
  await b.check();
  await b.apply();
  assert.equal(b.calls.at(-1), 'freehand-desktop_0.2.1_amd64.deb');
  assert.equal(b.calls.filter(call => call === 'download').length, 2);
});

test('a failed newer download leaves the previous Windows installer ready for idle quit', async (t) => {
  const b = await background(t, 'win32', '');
  await b.check();
  b.target.tag_name = 'v0.2.1';
  b.target.assets = release('0.2.1').assets.map(asset => ({ ...asset, digest: 'sha256:' + '0'.repeat(64),
    size: content.length }));
  await b.check();
  assert.ok(b.ready());
  await b.apply();
  assert.equal(b.calls.at(-1), 'detached');
});

test('automatic Mac checks only offer each download once and still discover new versions', async (t) => {
  const b = await background(t, 'darwin', '');
  await b.check();
  await b.check();
  assert.deepEqual(b.calls, ['download', 'mac']);
  b.target.tag_name = 'v0.2.1';
  b.target.assets = release('0.2.1').assets.map(asset => ({ ...asset, digest, size: content.length }));
  await b.check();
  assert.deepEqual(b.calls, ['download', 'mac', 'download', 'mac']);
});

test('Mac Finder action reuses a verified disk image and refuses a changed one', async (t) => {
  const b = await background(t, 'darwin', '', { onReady: null });
  await b.check();
  await b.check();
  assert.equal(await b.showDownloaded(), true);
  await fs.writeFile(path.join(b.directory, 'Freehand-0.2.0.dmg'), 'changed');
  assert.equal(await b.showDownloaded(), false);
  assert.deepEqual(b.calls, ['download', 'reveal']);
});

test('AppImage preserves its path and keeps the old executable on verification failure',
  { skip: process.platform === 'win32' }, async (t) => {
    const { installPackage } = require('../desktop/background-updates');
    const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'image '));
    t.after(() => fs.rm(folder, { recursive: true, force: true }));
    const current = path.join(folder, 'Custom.AppImage'), cache = path.join(folder, 'installer');
    const asset = { digest, size: content.length };
    await fs.writeFile(current, 'previous');
    await fs.writeFile(cache, 'broken');
    await assert.rejects(installPackage(cache, 'AppImage', asset, current), /verification/);
    assert.equal(await fs.readFile(current, 'utf8'), 'previous');
    await fs.writeFile(cache, content);
    const refuse = () => { throw new Error('relaunch refused'); };
    await assert.rejects(installPackage(cache, 'AppImage', asset, current, refuse), /relaunch refused/);
    assert.equal(await fs.readFile(current, 'utf8'), 'previous');
    await installPackage(cache, 'AppImage', asset, current);
    assert.deepEqual(await fs.readFile(current), content);
    assert.ok((await fs.stat(current)).mode & 0o100);
  });

test('only an explicit restart asks NSIS to reopen Freehand, and a late veto preserves the download', async (t) => {
  const launches = [];
  const b = await background(t, 'win32', '', { launch(file, args) {
    launches.push(args);
    const child = new EventEmitter();
    child.unref = () => {};
    queueMicrotask(() => child.emit('spawn'));
    return child;
  } });
  await b.check();
  assert.equal(b.version(), '0.2.0');
  await assert.rejects(b.installAndRestart(async () => { throw new Error('busy'); }), /busy/);
  assert.ok(b.ready());
  assert.equal(launches.length, 0);
  await b.installAndRestart(async version => assert.equal(version, '0.2.0'));
  assert.deepEqual(launches, [['/S', '--updated', '--force-run']]);
  assert.equal(b.ready(), false);
});

test('idle installs reject privileged packages and damaged AppImages before shutdown', async t => {
  for (const type of ['deb', 'rpm', 'AppImage']) {
    const b = await background(t, 'linux', type);
    await b.check();
    if (type === 'AppImage') await fs.writeFile(path.join(b.directory, 'Freehand-0.2.0.AppImage'), 'broken');
    let stopped = false;
    await assert.rejects(b.installAndRestart(async () => { stopped = true; }));
    assert.ok(!stopped);
  }
});

test('manual and scheduled checks expose only newer versions, including a postponed native install', async () => {
  let current = false;
  const seen = [];
  const f = fixture({ releases: async () => [release(current ? '0.1.1' : '0.2.0')],
    onAvailable: (version, scheduled) => seen.push([version, scheduled]) });
  await f.check({ scheduled: true });
  assert.equal(f.count('dialog'), 0);
  current = true;
  await f.check({ scheduled: true });
  current = false;
  f.answers.push(0, 1);
  await f.check();
  assert.deepEqual(seen, [['0.2.0', true], ['', true], ['0.2.0', false]]);
  assert.equal(f.check.version(), '0.2.0');
  assert.equal(f.count('quit'), 0);
});

test('a withdrawn download clears the reminder but a failed check preserves it', async t => {
  let status = 'new', cleared = 0;
  const b = await background(t, 'darwin', '', { onCurrent: () => cleared++, releases: async () => {
    if (status === 'offline') throw new Error('offline');
    return status === 'new' ? [b.target] : [];
  } });
  await b.check();
  status = 'offline';
  await b.check();
  assert.equal(b.version(), '0.2.0');
  status = 'current';
  await b.check();
  assert.equal(b.version(), undefined);
  assert.equal(cleared, 1);
  status = 'new';
  await b.check();
  assert.deepEqual(b.calls, ['download', 'mac', 'mac']);
});
