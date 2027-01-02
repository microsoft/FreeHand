"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs"), os = require("node:os"), path = require("node:path");
const recovery = require("../desktop/recovery");
const root = fs.mkdtempSync(path.join(os.tmpdir(), "freehand-recovery-test-"));
const file = path.join(root, "recovery.json");
try {
  for (const raw of ['{"freehand.drafts":{"s":"keep"},', 'null', '[]']) {
    fs.writeFileSync(file, raw);
    const next = { "freehand.drafts": { t: "new" } };
    assert.throws(() => recovery.save(file, next), SyntaxError);
    assert.throws(() => recovery.ack(file, next), SyntaxError);
    assert.equal(fs.readFileSync(file, "utf8"), raw);
    let backup;
    assert.deepEqual(recovery.read(file, name => { backup = name; }), {});
    recovery.save(file, next);
    assert.equal(fs.readFileSync(backup, "utf8"), raw);
    assert.deepEqual(recovery.read(file), next);
  }
  assert.throws(() => recovery.read(root, () => assert.fail("not malformed JSON")), { code: "EISDIR" });
  const invalid = Buffer.concat([Buffer.from('{"freehand.drafts":{"s":"'), Buffer.of(0xff), Buffer.from('"}}')]);
  fs.writeFileSync(file, invalid);
  assert.throws(() => recovery.save(file, { "freehand.drafts": { t: "edit" } }), /UTF-8/);
  let original;
  recovery.read(file, path => { original = path; });
  assert.deepEqual(fs.readFileSync(original), invalid);
  recovery.save(file, { "freehand.drafts": { s: "漢字🙂�" } });
  assert.equal(recovery.read(file)["freehand.drafts"].s, "漢字🙂�");
  fs.unlinkSync(file);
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
