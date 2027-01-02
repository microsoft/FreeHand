// A last-mile write-ahead copy for renderer changes made while the local HTTP service is unavailable.
const fs = require("node:fs");
const path = require("node:path");
const allowed = (key) => key.startsWith("freehand.") || ["folded", "next", "noside"].includes(key);
const object = (value) => value && typeof value === "object" && !Array.isArray(value);
function read(file, onDamaged) {
  let raw;
  try { raw = fs.readFileSync(file); } catch (error) {
    if (error.code === "ENOENT") return {};
    throw error;
  }
  try {
    // Lossy decoding can turn damaged bytes inside a string into syntactically valid JSON.
    if (!require("node:buffer").isUtf8(raw)) throw new SyntaxError("Invalid UTF-8 in the draft recovery file");
    const data = JSON.parse(raw.toString("utf8"));
    if (!object(data)) throw new SyntaxError("Expected an object in the draft recovery file");
    return data;
  } catch (error) {
    // A save or ack must not replace bytes we couldn't read. Only startup can notify the user.
    if (!(error instanceof SyntaxError) || !onDamaged) throw error;
    const backup = `${file}.damaged-${require("node:crypto").randomUUID()}`;
    fs.renameSync(file, backup);
    onDamaged(backup);
    return {};
  }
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
module.exports = { read, save, ack, forService, parts, preserve, fits, SERVICE_MAX };
