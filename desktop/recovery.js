// A last-mile write-ahead copy for renderer changes made while the local HTTP service is unavailable.
const fs = require("node:fs");
const path = require("node:path");
const allowed = (key) => key.startsWith("freehand.") || ["folded", "next", "noside"].includes(key);
const object = (value) => value && typeof value === "object" && !Array.isArray(value);
function read(file) {
  try { const data = JSON.parse(fs.readFileSync(file, "utf8")); return object(data) ? data : {}; } catch { return {}; }
}
function write(file, data) {
  const encoded = JSON.stringify(data);
  if (Buffer.byteLength(encoded) > 96_000_000) throw new Error("Draft recovery storage exceeds 96 MB");
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file + ".tmp", encoded, { mode: 0o600 });
  fs.renameSync(file + ".tmp", file);
}
function save(file, changes) {
  const data = read(file);
  for (const [key, value] of Object.entries(changes)) {
    if (!allowed(key) || key.length > 200) throw new Error("Invalid UI preference key");
    data[key] = object(value) ? { ...(object(data[key]) ? data[key] : {}), ...value } : value;
  }
  write(file, data);
}
function ack(file, changes) {
  const data = read(file);
  for (const [key, value] of Object.entries(changes)) {
    if (object(value) && object(data[key])) {
      for (const [part, entry] of Object.entries(value)) {
        if (JSON.stringify(data[key][part]) === JSON.stringify(entry)) delete data[key][part];
      }
      if (!Object.keys(data[key]).length) delete data[key];
    } else if (data[key] === value) delete data[key];
  }
  write(file, data);
}
// Older versions wrote preview URLs alongside the image bytes. Keep the original patch for ack().
function forService(changes) {
  const images = changes["freehand.draftImages"];
  if (!object(images)) return changes;
  const drafts = { ...images };
  for (const [key, list] of Object.entries(images)) {
    if (!Array.isArray(list)) continue;                 // null deletes a draft
    drafts[key] = list.map(image => {
      if (!image?.data || !image.url) return image;
      const { url, ...stored } = image;
      return stored;
    });
  }
  return { ...changes, "freehand.draftImages": drafts };
}
// One draft at a time, text before attachments: text is small, and the service has a limit for all of them together.
function parts(changes) {
  const list = [];
  for (const [key, value] of Object.entries(changes)) {
    if (object(value)) for (const [name, entry] of Object.entries(value)) list.push({ [key]: { [name]: entry } });
    else list.push({ [key]: value });
  }
  const attachments = (part) => /^freehand\.draft(Images|Files)$/.test(Object.keys(part)[0]);
  return [...list.filter(part => !attachments(part)), ...list.filter(attachments)];
}
function preserve(file, changes) {
  const backup = path.join(path.dirname(file), `draft-recovery-${Date.now()}.json`);
  fs.writeFileSync(backup, JSON.stringify(changes), { flag: "wx", mode: 0o600 });
  return backup;
}
const SERVICE_MAX = 64_000_000;                       // BODY_MAX in server.py
const fits = (body) => Buffer.byteLength(JSON.stringify(body)) <= SERVICE_MAX;
// Keep the full read/merge/stringify/rename cycle off the Electron event loop. There is one
// recovery file per app instance; a single FIFO also orders acknowledgements behind their saves.
const { Worker, parentPort, workerData } = require("node:worker_threads");
if (workerData?.draftRecovery && parentPort) {
  parentPort.on("message", ({ operation, file, changes }) => {
    try {
      if (operation === "save") save(file, changes);
      else ack(file, changes);
      parentPort.postMessage(null);
    } catch (error) { parentPort.postMessage(error); }
  });
}
let writer, pending = Promise.resolve();
function update(operation, file, changes) {
  const job = pending.then(() => new Promise((resolve, reject) => {
    const thread = writer ??= new Worker(__filename, { workerData: { draftRecovery: true } });
    thread.ref();
    function finish(error) {
      thread.off("message", finish);
      thread.off("error", failed);
      thread.off("exit", exited);
      thread.unref();
      if (error) reject(error);
      else resolve();
    }
    function failed(error) { writer = null; finish(error); }
    function exited(code) { failed(new Error(`Draft recovery worker exited (${code})`)); }
    thread.once("error", failed);
    thread.once("exit", exited);
    thread.once("message", finish);
    try { thread.postMessage({ operation, file, changes }); } catch (error) { finish(error); }
  }));
  pending = job.catch(() => {}); // report this error to its caller, not to the next save
  return job;
}
const drain = () => pending;
module.exports = { read, save, ack, forService, parts, preserve, fits, SERVICE_MAX, update, drain };
