"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs"), os = require("node:os"), path = require("node:path");
const recovery = require("../desktop/recovery");
const root = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-recovery-test-"));
const file = path.join(root, "recovery.json");
try {
  recovery.save(file, { "freehand.drafts": { a: "first", b: "other" }, "freehand.sideWidth": "300" });
  recovery.save(file, { "freehand.drafts": { a: "latest" } });
  recovery.ack(file, { "freehand.drafts": { a: "first", b: "other" }, "freehand.sideWidth": "300" });
  assert.deepEqual(recovery.read(file), { "freehand.drafts": { a: "latest" } });
  recovery.ack(file, { "freehand.drafts": { a: "latest" } });
  assert.deepEqual(recovery.read(file), {});
  assert.throws(() => recovery.save(file, { credentials: "forbidden" }));
  const image = { data: "YWJj", url: "data:image/png;base64,YWJj" };
  const pending = { "freehand.draftImages": { first: [image], removed: null }, "freehand.drafts": { s: "notes" } };
  recovery.save(file, pending);
  const backup = recovery.preserve(file, pending);
  recovery.save(file, { "freehand.drafts": { s: "newer" } });
  recovery.ack(file, pending);
  assert.deepEqual(recovery.read(backup), pending);
  assert.deepEqual(recovery.read(file), { "freehand.drafts": { s: "newer" } });
  assert.deepEqual(recovery.parts(pending), [{ "freehand.drafts": { s: "notes" } },
    { "freehand.draftImages": { first: [image] } }, { "freehand.draftImages": { removed: null } }]);
  const server = fs.readFileSync(path.join(__dirname, "../src/freehand/server.py"), "utf8");
  const limit = /^BODY_MAX = ([\d_]+)/m.exec(server);
  assert.equal(recovery.SERVICE_MAX, Number(limit[1].replaceAll("_", "")));
  assert.deepEqual(recovery.forService(pending)["freehand.draftImages"], { first: [{ data: "YWJj" }], removed: null });
  if (process.platform !== "win32") assert.equal(fs.statSync(file).mode & 0o777, 0o600);   // no mode bits there
} finally { fs.rmSync(root, { recursive: true, force: true }); }

async function writes() {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "fh-writer-"));
  const file = path.join(folder, "recovery.json");
  const patch = text => ({ "freehand.drafts": { s: text } });
  try {
    const first = recovery.update("save", file, patch("first"));
    const next = recovery.update("save", file, patch("next"));
    const ack = recovery.update("ack", file, patch("first"));
    await recovery.drain();
    assert.deepEqual(recovery.read(file), patch("next"));
    await Promise.all([first, next, ack]);
    await assert.rejects(recovery.update("save", file, { invalid: "x" }), /Invalid UI preference/);
    await recovery.update("ack", file, patch("next"));
    assert.deepEqual(recovery.read(file), {});
  } finally { fs.rmSync(folder, { recursive: true, force: true }); }
}
writes().catch(error => { console.error(error); process.exitCode = 1; });
