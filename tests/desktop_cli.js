const { describe, it, before, after } = require('node:test');
const assert = require('node:assert');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const os = require('node:os');
const fs = require('node:fs');

const cli = require('../desktop/cli.js');

describe('desktop/cli.js', () => {
  describe('commandNames', () => {
    it('returns Windows command names on win32', () => {
      const names = cli.commandNames('win32');
      assert.deepStrictEqual(names, ['freehand.exe', 'freehand.cmd', 'freehand.bat']);
    });

    it('returns POSIX command names on other platforms', () => {
      const names = cli.commandNames('linux');
      assert.deepStrictEqual(names, ['freehand']);
      const names2 = cli.commandNames('darwin');
      assert.deepStrictEqual(names2, ['freehand']);
    });
  });

  describe('bundledPath', () => {
    it('returns Windows bundled path on win32', () => {
      const resourcesPath = '/fake/resources';
      const result = cli.bundledPath(resourcesPath, 'win32');
      assert.strictEqual(result, path.join(resourcesPath, 'freehand', 'freehand.exe'));
    });

    it('returns POSIX bundled path on other platforms', () => {
      const resourcesPath = '/fake/resources';
      const result = cli.bundledPath(resourcesPath, 'linux');
      assert.strictEqual(result, path.join(resourcesPath, 'freehand', 'freehand'));
    });
  });

  describe('discoverCli', () => {
    function createMockRun(expectedPaths, calls = []) {
      return (cmd, args, options) => {
        calls.push({ cmd, args, options });
        const seen = [cmd, ...(args ?? [])]
          .filter((value) => typeof value === 'string')
          .map((value) => value.replace(/^"|"$/g, ''));
        const matches = expectedPaths.some((expected) => seen.includes(expected));
        return { status: matches ? 0 : 1 };
      };
    }

    it('finds bundled CLI when it exists', () => {
      const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'freehand-test-'));
      const binDir = path.join(tempDir, 'freehand');
      fs.mkdirSync(binDir, { recursive: true });
      const bundledExe = path.join(binDir, 'freehand.exe');
      // Create the file so it exists
      fs.writeFileSync(bundledExe, 'dummy');

      const mockRun = createMockRun([bundledExe]);
      const result = cli.discoverCli({
        resourcesPath: tempDir,
        platform: 'win32',
        env: {},
        state: {},
        testRun: mockRun,
      });

      assert.strictEqual(result, bundledExe);

      fs.rmSync(tempDir, { recursive: true });
    });

    it('falls back to PATH when bundled CLI not found', () => {
      const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'freehand-test-'));
      const binDir = path.join(tempDir, 'bin');
      fs.mkdirSync(binDir, { recursive: true });
      const pathExe = path.join(binDir, 'freehand.exe');
      fs.writeFileSync(pathExe, 'dummy');

      const oldPath = process.env.PATH;
      process.env.PATH = binDir + path.delimiter + oldPath;

      const mockRun = createMockRun([pathExe]);
      const result = cli.discoverCli({
        resourcesPath: tempDir,
        platform: 'win32',
        env: {},
        state: {},
        testRun: mockRun,
      });

      assert.strictEqual(result, pathExe);

      process.env.PATH = oldPath;
      fs.rmSync(tempDir, { recursive: true });
    });

    it('respects FREEHAND_BIN env override', () => {
      const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'freehand-test-'));
      const customExe = path.join(tempDir, 'custom-freehand.exe');
      fs.writeFileSync(customExe, 'dummy');

      const mockRun = createMockRun([customExe]);
      const result = cli.discoverCli({
        resourcesPath: '/nonexistent',
        platform: 'win32',
        env: { FREEHAND_BIN: customExe },
        state: {},
        testRun: mockRun,
      });

      assert.strictEqual(result, customExe);

      fs.rmSync(tempDir, { recursive: true });
    });

    it('respects state.json cliPath override', () => {
      const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'freehand-test-'));
      const customExe = path.join(tempDir, 'state-freehand.exe');
      fs.writeFileSync(customExe, 'dummy');

      const mockRun = createMockRun([customExe]);
      const result = cli.discoverCli({
        resourcesPath: '/nonexistent',
        platform: 'win32',
        env: {},
        state: { cliPath: customExe },
        testRun: mockRun,
      });

      assert.strictEqual(result, customExe);

      fs.rmSync(tempDir, { recursive: true });
    });

    it('probes Windows batch files through the shell', () => {
      const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'freehand-test-'));
      const cmdPath = path.join(tempDir, 'freehand.cmd');
      fs.writeFileSync(cmdPath, '@echo off\n');

      const calls = [];
      const mockRun = createMockRun([cmdPath], calls);
      const result = cli.discoverCli({
        resourcesPath: '/nonexistent',
        platform: 'win32',
        env: { FREEHAND_BIN: cmdPath },
        state: {},
        testRun: mockRun,
      });

      assert.strictEqual(result, cmdPath);
      const batchCall = calls.find((call) => call.cmd === `"${cmdPath}"`);
      assert.ok(batchCall, 'the batch file is probed through the shell');
      assert.strictEqual(batchCall.options.shell, true);

      fs.rmSync(tempDir, { recursive: true });
    });

    it('returns null when no candidate answers', () => {
      const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'freehand-test-'));

      const mockRun = createMockRun([]);
      const result = cli.discoverCli({
        resourcesPath: tempDir,
        platform: 'win32',
        env: {},
        state: {},
        testRun: mockRun,
      });

      assert.strictEqual(result, null);

      fs.rmSync(tempDir, { recursive: true });
    });

    it('probes Python Scripts directories listed by the Windows APPDATA folder', () => {
      const appData = path.join('C:\\Users\\test', 'AppData', 'Roaming');
      const scripts = path.join(appData, 'Python', 'Python 3.12', 'Scripts');
      const calls = [];
      const mockRun = (cmd, args, options) => {
        calls.push({ cmd, args, options });
        if (cmd === 'cmd.exe') {
          return { status: 0, stdout: 'Python 3.12\r\nPython 3.13\r\n' };
        }
        const seen = [cmd, ...(args ?? [])]
          .filter((value) => typeof value === 'string')
          .map((value) => value.replace(/^"|"$/g, ''));
        return { status: seen.includes(path.join(scripts, 'freehand.exe')) ? 0 : 1 };
      };

      const result = cli.discoverCli({
        resourcesPath: '/nonexistent',
        platform: 'win32',
        env: { PATH: '', APPDATA: appData },
        state: {},
        testRun: mockRun,
      });

      // The carriage return of the CRLF listing must not leak into the joined path.
      assert.strictEqual(result, path.join(scripts, 'freehand.exe'));
      assert.ok(!result.includes('\r'));
    });
  });

  describe('stop', () => {
    it('uses taskkill on Windows', () => {
      let called = false;
      const fakeRun = (cmd, args) => {
        called = true;
        assert.strictEqual(cmd, 'taskkill');
        assert.deepStrictEqual(args, ['/pid', '1234', '/T', '/F']);
        return { status: 0 };
      };

      cli.stop({ pid: 1234 }, 'win32', fakeRun);
      assert.strictEqual(called, true);
    });

    it('uses child.kill() on non-Windows', () => {
      let killed = false;
      const child = { kill: () => { killed = true; } };

      cli.stop(child, 'linux', () => { throw new Error('should not be called'); });
      assert.strictEqual(killed, true);
    });

    it('falls back to child.kill() when taskkill fails', () => {
      let taskkillCalled = false;
      let killCalled = false;
      const child = { kill: () => { killCalled = true; } };

      const fakeRun = (cmd, args) => {
        taskkillCalled = true;
        throw new Error('taskkill failed');
      };

      cli.stop(child, 'win32', fakeRun);
      assert.strictEqual(taskkillCalled, true);
      assert.strictEqual(killCalled, true);
    });

    it('falls back to child.kill() when taskkill returns non-zero', () => {
      let taskkillCalled = false;
      let killCalled = false;
      const child = { kill: () => { killCalled = true; } };

      const fakeRun = (cmd, args) => {
        taskkillCalled = true;
        return { status: 1 };
      };

      cli.stop(child, 'win32', fakeRun);
      assert.strictEqual(taskkillCalled, true);
      assert.strictEqual(killCalled, true);
    });
  });

  describe('getInstallHelp', () => {
    it('returns Windows install help on win32', () => {
      const help = cli.getInstallHelp('win32');
      assert.ok(help.includes('uv tool install freehand-ai'));
      assert.ok(help.includes('pip install freehand-ai'));
    });

    it('returns POSIX install help on other platforms', () => {
      const help = cli.getInstallHelp('linux');
      assert.ok(help.includes('curl'));
      assert.ok(help.includes('sh'));
      assert.ok(!help.includes('uv tool'));
    });
  });
});