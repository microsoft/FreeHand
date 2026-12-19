"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");
const { install } = require("../desktop/development");
const root = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-ui-source-"));

async function check() {
  fs.writeFileSync(path.join(root, "index.html"), "current page");
  fs.writeFileSync(path.join(root, "app.js"), "current script");
  fs.writeFileSync(path.join(root, "private.json"), "not a UI asset");
  fs.writeFileSync(path.join(root, "splash.js"), "new script");
  let handler, registrations = 0, forwarded, upstream;
  const session = {
    protocol: { handle(scheme, fn) { assert.equal(scheme, "http"); handler = fn; registrations++; } },
    async fetch(request, options) {
      assert.equal(options.bypassCustomProtocolHandlers, true);
      forwarded = request;
      return upstream;
    },
  };
  const origin = "http://127.0.0.1:8123";
  const request = (route, options) => new Request(origin + route, options);
  const old = () => new Response("old UI", { headers: { "content-length": "6", etag: "old",
    "content-security-policy": "default-src 'self'", "x-content-type-options": "nosniff" } });
  install(session, root, () => origin);
  install(session, root, () => origin);
  assert.equal(registrations, 1);
  upstream = old();
  const page = await handler(request("/"));
  assert.equal(await page.text(), "current page");
  assert.equal(page.headers.get("content-security-policy"), "default-src 'self'");
  assert.equal(page.headers.get("cache-control"), "no-store");
  assert.equal(page.headers.get("content-type"), "text/html; charset=utf-8");
  assert.equal(page.headers.get("content-length"), null);
  assert.equal(page.headers.get("etag"), null);
  upstream = new Response('<!doctype html>\n<html lang="en" data-theme="dark">\nold page');
  fs.writeFileSync(path.join(root, "index.html"), '<!doctype html>\n<html lang="en">\ncurrent page');
  assert.equal(await (await handler(request("/"))).text(),
    '<!doctype html>\n<html data-theme="dark" lang="en">\ncurrent page', "the chosen theme is kept");
  fs.writeFileSync(path.join(root, "app.js"), "edited after launch");
  upstream = old();
  assert.equal(await (await handler(request("/app.js"))).text(), "edited after launch");

  for (const status of [303, 401, 403, 404, 503]) {
    upstream = new Response("service response", { status, headers: { location: "/" } });
    assert.equal(await handler(request("/")), upstream, `keep service status ${status}`);
  }
  // a file added to the UI after the service started: the old service does not know it
  upstream = new Response("not found", { status: 404, headers: { "content-type": "text/plain" } });
  const added = await handler(request("/splash.js"));
  assert.equal(added.status, 200);
  assert.equal(await added.text(), "new script");
  assert.equal(added.headers.get("content-type"), "text/javascript; charset=utf-8");
  upstream = new Response("not found", { status: 404 });
  assert.equal(await handler(request("/missing.js")), upstream);
  upstream = new Response("sign in", { status: 403 });
  assert.equal(await handler(request("/splash.js")), upstream, "a refused sign-in is never bypassed");
  upstream = old();
  const signedIn = await handler(request("/?token=test-only"));
  assert.equal(signedIn.status, 200);
  assert.match(await signedIn.text(), /current page/);      // auth.js reads the token from the address
  upstream = old();
  assert.equal(await handler(request("/private.json")), upstream);
  assert.equal(await handler(new Request("http://localhost:9000/app.js")), upstream);
  const post = request("/api/workbench/state", { method: "POST", body: '{"changes":{}}' });
  assert.equal(await handler(post), upstream);
  assert.equal(forwarded, post);
  assert.equal(await forwarded.text(), '{"changes":{}}');
  const stream = new ReadableStream({ start(controller) { controller.enqueue(new TextEncoder().encode("data: hi\n"));
    controller.close(); } });
  upstream = new Response(stream, { headers: { "content-type": "text/event-stream" } });
  assert.equal(await handler(request("/api/sessions/test/events")), upstream);
  assert.equal(await upstream.text(), "data: hi\n");

  const main = fs.readFileSync(path.join(__dirname, "..", "desktop", "main.js"), "utf8");
  const cliModule = require("../desktop/cli");
  // the app asks the module for a CLI and passes on what it knows about the machine
  const asked = [];
  const context = vm.createContext({ __dirname: "/repo/desktop", path, os, app: { isPackaged: false },
    process: { env: { PATH: "/installed" }, platform: "darwin", resourcesPath: "/resources" },
    readState: () => ({}),
    developmentBin: cliModule.developmentBin,
    discoverCli(options) { asked.push(options); return "/found/freehand"; },
  });
  vm.runInContext(main.slice(main.indexOf("function findFreehand()"), main.indexOf("const statePath =")), context);
  assert.equal(vm.runInContext("findFreehand()", context), "/found/freehand");
  assert.equal(asked.length, 1);
  assert.equal(asked[0].platform, "darwin");
  assert.equal(asked[0].resourcesPath, "/resources");
  assert.equal(asked[0].env.FREEHAND_BIN, undefined);
  assert.equal(asked[0].developmentBin, cliModule.developmentBin(path.join("/repo/desktop", ".."), "darwin"));
  context.process.env.FREEHAND_BIN = "/explicit/freehand";
  vm.runInContext("findFreehand()", context);
  assert.equal(asked[1].env.FREEHAND_BIN, "/explicit/freehand");
  context.app.isPackaged = true;
  vm.runInContext("findFreehand()", context);
  assert.equal(asked[2].developmentBin, null, "a packaged app has no development CLI");

  // the module itself: the first candidate that answers --version wins
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-cli-"));
  const development = cliModule.developmentBin(path.join(home, "repo"), "darwin");
  fs.mkdirSync(path.dirname(development), { recursive: true });
  fs.writeFileSync(development, "");
  const bundled = cliModule.bundledPath("/resources", "darwin");
  const installed = path.join("/installed", "freehand");
  const working = new Set([development, bundled, installed, "/explicit/freehand"]);
  const run = (file) => ({ status: working.has(file) ? 0 : 1 });
  const found = (options) => cliModule.discoverCli({ ...options, testRun: run });
  assert.equal(found({ platform: "darwin", resourcesPath: "/resources", state: {}, env: {},
    developmentBin: development }), development, "the development CLI comes first");
  assert.equal(found({ platform: "darwin", resourcesPath: "/resources", state: {}, env: { FREEHAND_BIN: "/explicit/freehand" },
    developmentBin: development }), "/explicit/freehand", "FREEHAND_BIN names the command outright");
  assert.equal(found({ platform: "darwin", resourcesPath: "/resources", state: {}, env: {},
    developmentBin: null }), bundled, "a packaged app finds the bundled CLI");
  working.delete(development);
  working.delete(bundled);
  assert.equal(found({ platform: "darwin", resourcesPath: "/resources", state: {}, env: { PATH: "/installed" },
    developmentBin: null }), installed, "a CLI on the PATH is used last");
  fs.rmSync(home, { recursive: true, force: true });

  let setShortcuts, remembered;
  const shortcuts = vm.createContext({ trusted: () => true, buildMenu() {},
    remember(value) { remembered = value; }, ipcMain: { handle(name, handler) {
      assert.equal(name, "set-shortcuts"); setShortcuts = handler;
    } },
  });
  vm.runInContext(main.slice(main.indexOf('ipcMain.handle("set-shortcuts"')), shortcuts);
  setShortcuts({}, { new: "Mod+N", panel: "Mod+Alt+B" });
  assert.equal(remembered.shortcuts.panel, "Mod+Alt+B");
  assert.throws(() => setShortcuts({}, { panel: "Mod+Q" }), /conflicting/);
}

check().then(() => console.log("ok")).catch((error) => { console.error(error); process.exitCode = 1; })
  .finally(() => fs.rmSync(root, { recursive: true, force: true }));
