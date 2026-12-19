#!/usr/bin/env node
// `npm run smoke` in a form cmd.exe also understands.
const { spawnSync } = require("node:child_process");
const path = require("node:path");
const electron = require("electron");
const result = spawnSync(electron, [path.resolve(__dirname, "..")], {
  stdio: "inherit", env: { ...process.env, FREEHAND_DESKTOP_SMOKE: "1" },
});
process.exit(result.status ?? 1);
