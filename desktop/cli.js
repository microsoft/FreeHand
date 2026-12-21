const { join } = require("node:path");
const { homedir } = require("node:os");
const { spawnSync } = require("node:child_process");
const { existsSync } = require("node:fs");

function commandNames(platform) {
  if (platform === "win32") {
    return ["freehand.exe", "freehand.cmd", "freehand.bat"];
  }
  return ["freehand"];
}

function bundledPath(resourcesPath, platform) {
  const exeName = platform === "win32" ? "freehand.exe" : "freehand";
  return join(resourcesPath, "freehand", exeName);
}

function developmentBin(appDir, platform) {
  if (!appDir) return null;
  const relative = platform === "win32" ? join("Scripts", "freehand.exe") : join("bin", "freehand");
  return join(appDir, ".venv", relative);
}

function scanPythonScriptsDir(appData, run = spawnSync) {
  if (!appData) return [];
  const base = join(appData, "Python");
  try {
    const entries = run("cmd.exe", ["/d", "/s", "/c", "dir /b"], { cwd: base, encoding: "utf8" });
    if (entries.status !== 0 || !entries.stdout) return [];
    // `dir /b` reports CRLF lines; a stray carriage return would break every joined path.
    const versions = entries.stdout.split(/\r?\n/).map((version) => version.trim()).filter(Boolean);
    return versions.map((version) => join(base, version, "Scripts"));
  } catch {
    return [];
  }
}

function probeCli(candidate, platform, run) {
  const options = { stdio: "ignore", windowsHide: true };
  const isWin = platform === "win32";
  if (isWin && candidate.endsWith(".js")) {
    return run("node", [candidate, "--version"], options);
  }
  if (isWin && (candidate.endsWith(".cmd") || candidate.endsWith(".bat"))) {
    // Windows refuses to run batch files directly; the shell needs the path quoted.
    options.shell = true;
    return run(`"${candidate}"`, ["--version"], options);
  }
  return run(candidate, ["--version"], options);
}

function discoverCli(optionsOrPlatform, resourcesPath, stateBin, freehandBinEnv, testRun) {
  let platform, platformResourcesPath, platformStateBin, platformFreehandBinEnv;
  let platformPath, platformAppData, run, developmentBinPath;

  if (typeof optionsOrPlatform === "object" && optionsOrPlatform !== null) {
    const options = optionsOrPlatform;
    platform = options.platform;
    platformResourcesPath = options.resourcesPath;
    platformStateBin = options.state?.cli ?? options.state?.cliPath;
    platformFreehandBinEnv = options.env?.FREEHAND_BIN;
    platformPath = options.env?.PATH ?? process.env.PATH;
    platformAppData = options.env?.APPDATA ?? process.env.APPDATA;
    run = options.testRun ?? spawnSync;
    developmentBinPath = options.developmentBin;
  } else {
    platform = optionsOrPlatform;
    platformResourcesPath = resourcesPath;
    platformStateBin = stateBin;
    platformFreehandBinEnv = freehandBinEnv;
    platformPath = process.env.PATH;
    platformAppData = process.env.APPDATA;
    run = testRun ?? spawnSync;
  }

  const candidates = [];

  if (platformFreehandBinEnv) {
    candidates.push(platformFreehandBinEnv);
  }

  if (platformStateBin) {
    candidates.push(platformStateBin);
  }

  if (developmentBinPath && existsSync(developmentBinPath)) {
    candidates.push(developmentBinPath);
  }

  candidates.push(bundledPath(platformResourcesPath, platform));

  const pathDirs = (platformPath ?? "").split(platform === "win32" ? ";" : ":").filter(Boolean);
  const extraDirs = [
    join(homedir(), ".local", "bin"),
    "/opt/homebrew/bin",
    "/usr/local/bin",
  ];

  if (platform === "win32") {
    extraDirs.push(...scanPythonScriptsDir(platformAppData, run));
  }

  for (const dir of [...pathDirs, ...extraDirs]) {
    for (const name of commandNames(platform)) {
      candidates.push(join(dir, name));
    }
  }

  for (const candidate of candidates) {
    try {
      const result = probeCli(candidate, platform, run);
      if (result.status === 0) {
        return candidate;
      }
    } catch {
      continue;
    }
  }

  return null;
}

function stop(child, platform, run = spawnSync) {
  if (platform === "win32") {
    try {
      // Windows does not end the child processes of a killed shell, so the whole tree is taken down.
      const result = run("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore" });
      if (result.status === 0) {
        return;
      }
    } catch {
    }
  }
  try {
    child.kill();
  } catch {
  }
}

function getInstallHelp(platform) {
  if (platform === "win32") {
    return "Run `uv tool install freehand-ai` or `pip install freehand-ai` to install the CLI.";
  }
  return "Run `curl -fsSL https://freehand.ai/install.sh | sh` to install the CLI.";
}

module.exports = { commandNames, bundledPath, discoverCli, stop, getInstallHelp, developmentBin };
