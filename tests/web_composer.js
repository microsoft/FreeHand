"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../src/freehand/web/app.js"), "utf8");

function composer(platform = "Linux x86_64", storage = new Map()) {
  const sent = [], picked = [];
  const view = { popupItems: [], popupAt: 0, popupPick: (item) => picked.push(item) };
  const context = vm.createContext({
    navigator: { platform }, view, fileSuggestPending: false, window: {},
    localStorage: { getItem: (key) => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    addEventListener() {}, drawSendButton() {}, hint() {}, send: (mode) => sent.push(mode),
    input: { selectionStart: 0, selectionEnd: 0, value: "first line" },
  });
  const load = (start, end) => {
    const from = source.indexOf(start), to = source.indexOf(end, from);
    assert.ok(from >= 0 && to > from, `Could not find ${start}`);
    vm.runInContext(source.slice(from, to), context);
  };
  load("const macKeys =", "const view =");
  load("const recall =", "view.folded =");
  load("function continueList(", "function drawThumbs(");
  load("const composing =", '$("composer").addEventListener');
  load("function composerKeydown(", 'input.addEventListener("keydown", composerKeydown)');
  const enter = (modifiers = {}) => {
    let prevented = false;
    context.composerKeydown({ key: "Enter", ...modifiers, preventDefault() { prevented = true; } });
    return prevented;
  };
  return { sent, picked, view, storage, enter,
    requireModifier: (on) => vm.runInContext(`setRequireModifiedEnter(${on})`, context) };
}

test("the default still sends on Enter and queues on Ctrl+Enter or Cmd+Enter", () => {
  const c = composer();
  assert.equal(c.enter(), true);
  assert.equal(c.enter({ ctrlKey: true }), true);
  assert.equal(c.enter({ metaKey: true }), true);
  assert.equal(c.enter({ shiftKey: true }), false);
  assert.deepEqual(c.sent, ["steer", "queue", "queue"]);
});

for (const [platform, sendKey, otherKey] of [["Linux x86_64", "ctrlKey", "metaKey"], ["MacIntel", "metaKey", "ctrlKey"]]) {
  test(`${platform}: opt in, reload, and require the platform's send modifier`, () => {
    const first = composer(platform);
    first.requireModifier(true);
    const c = composer(platform, first.storage);
    assert.equal(c.enter(), false, "plain Enter should be left to the textarea");
    assert.equal(c.enter({ shiftKey: true }), false);
    assert.equal(c.enter({ [otherKey]: true }), false);
    assert.equal(c.enter({ [sendKey]: true, altKey: true }), false);
    assert.equal(c.enter({ [sendKey]: true, isComposing: true }), false);
    assert.equal(c.enter({ [sendKey]: true, keyCode: 229 }), false);
    assert.equal(c.enter({ [sendKey]: true }), true);
    assert.deepEqual(c.sent, ["queue"]);
    c.requireModifier(false);
    assert.equal(c.enter(), true);
    assert.deepEqual(c.sent, ["queue", "steer"]);
  });
}

test("plain Enter still picks a suggestion; Ctrl+Enter sends the draft", () => {
  const c = composer();
  c.requireModifier(true);
  c.view.popupItems = ["suggestion"];
  assert.equal(c.enter(), true);
  assert.deepEqual(c.picked, ["suggestion"]);
  assert.deepEqual(c.sent, []);
  assert.equal(c.enter({ ctrlKey: true }), true);
  assert.deepEqual(c.picked, ["suggestion"]);
  assert.deepEqual(c.sent, ["queue"]);
});
