import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(shutil.which("bun"), "Terminal mods require Bun")
class TestTerminalModsJs(unittest.TestCase):
    _SCRIPT = Path(__file__).resolve().parents[1] / "src" / "freehand" / "terminal_mods.js"
    _TALLY = """
let calls = 0
export function register(on) {
  on('session.start', async ($, e, next) => {
    await $.command.register({ name: 'tally', description: 'Show how many tool calls Claude has made' })
    return next(e)
  })
  on('tool.call', async ($, e, next) => {
    calls += 1
    $.ui.invalidate('ui.render')
    return next(e)
  })
  on('command.run', { command: 'tally' }, async ($, e, next) => {
    return { text: 'Claude has made ' + calls + ' tool calls since this mod loaded' }
  })
  on('ui.render', { component: 'Spinner' }, async ($, e, next) => {
    return next({ ...e, props: { ...e.props, suffix: ' · tool calls: ' + calls + '…' } })
  })
  on('ui.render', { component: 'BesidePrompt' }, async ($, e, next) => {
    const { Text } = $.ui.resolve(e)
    const status = (e.props.isWorking ? 'busy ' : 'idle ') + calls
    if (status.length > e.props.maxColumns) return next(e)
    return Text({ children: [status] })
  })
}
"""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def _run(self, paths: list[Path], lines: list[str]) -> list[dict]:
        result = subprocess.run(
            ["bun", self._SCRIPT, *paths], cwd=self.root, input="\n".join(lines) + "\n",
            capture_output=True, encoding="utf-8", check=True, timeout=10,
        )
        self.assertEqual(len(lines), len(result.stdout.splitlines()), result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_documented_handlers__count_only_new_calls_and_render_while_busy(self) -> None:
        plugin = self.root / "first mod"
        hooks = plugin / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "hooks.json").write_text('{"modules":["./register.js"]}', encoding="utf-8")
        (hooks / "register.js").write_text(self._TALLY, encoding="utf-8")
        lines = [json.dumps(dict(columns=width, busy=busy, toolCalls=calls, session="one"))
                 for width, busy, calls in [(80, True, 2), (80, False, 2), (4, True, 5)]]
        self.assertEqual([
            {"above": [], "beside": "busy 2", "spinner": " · tool calls: 2…"},
            {"above": [], "beside": "idle 2", "spinner": ""},
            {"above": [], "beside": "", "spinner": " · tool calls: 5…"},
        ], self._run([plugin], lines))

    def test_typescript_and_failing_mods__isolate_errors_and_keep_stdout_plain(self) -> None:
        good = self.root / "band.ts"
        good.write_text(r"""
console.log('loading')
export function register(on: any, options: Record<string, string>) {
  let starts: number = 0
  on('session.start', async ($, e, next) => { starts++; return next(e) })
  on('ui.render', { component: ['AbovePrompt'], surface: /^terminal$/ }, async ($, e, next) => {
    const { Box, Text } = $.ui.resolve(e)
    return Box({ flexDirection: 'column', children: [
      Text({ children: ['\x1b[31mhello\x1b[0m', ` ${starts}`] }),
      Text({ children: [String(e.props.bodyColumns)] })
    ] })
  })
}
""", encoding="utf-8")
        bad = self.root / "bad.js"
        bad.write_text("""
export function register(on) {
  on('ui.render', async ($, e, next) => { throw Error('broken') })
}
""", encoding="utf-8")
        line = '{"session":"a","columns":80,"busy":true,"toolCalls":0}'
        frame = {"above": ["hello 1", "80"], "beside": "", "spinner": ""}
        self.assertEqual([frame, {"above": [], "beside": "", "spinner": ""}, frame],
                         self._run([bad, self.root / "missing.ts", good], [line, "{", line]))

    def test_text_children_render_numbers_and_skip_booleans_without_stringifying_objects(self) -> None:
        plugin = self.root / "counter.js"
        plugin.write_text("""
export function register(on) {
  on('ui.render', { component: 'AbovePrompt' }, ($, e) => {
    const { Text } = $.ui.resolve(e)
    return Text({ children: ['calls: ', 3, ' pending: ', 0, ' busy: ', false, null, {}, Infinity, NaN] })
  })
}
""", encoding="utf-8")
        line = '{"session":"a","columns":80,"busy":false,"toolCalls":0}'
        self.assertEqual(["calls: 3 pending: 0 busy: InfinityNaN"], self._run([plugin], [line])[0]["above"])

    def test_unnamed_and_outside_modules__do_not_load(self) -> None:
        outside = self.root / "outside.js"
        outside.write_text(self._TALLY, encoding="utf-8")
        plugin = self.root / "plugin"
        hooks = plugin / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "hooks.json").write_text('{"modules":["../../outside.js"]}', encoding="utf-8")
        line = '{"session":"a","columns":80,"busy":true,"toolCalls":1}'
        self.assertEqual([{"above": [], "beside": "", "spinner": ""}],
                         self._run([plugin, Path("outside.js")], [line]))
