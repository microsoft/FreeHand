"""The browser's terminal screen, the model names in the composer and the numbered diff lines a review comment is
made on: plain JavaScript run in node, no browser and no model."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from freehand import server

WEB = Path(server.__file__).parent / "web"


def run(script: str, *files: str) -> object:
    node = shutil.which("node")
    if not node:
        pytest.skip("no node")
    js = ("const fs=require('fs'), vm=require('vm'); const ctx={console}; vm.createContext(ctx); "
          + "".join(f"vm.runInContext(fs.readFileSync({str(WEB / f)!r}, 'utf8'), ctx); " for f in files)
          + f"process.stdout.write(JSON.stringify(vm.runInContext({json.dumps(script)}, ctx)));")
    out = subprocess.run([node, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def screen(data: str, cols: int = 20, rows: int = 4, then: str = "s.text()") -> object:
    return run(f"(() => {{ const s = new FreehandTerminal.Screen({rows}, {cols}); s.write({json.dumps(data)}); "
               f"return {then}; }})()", "terminal.js")


def test_the_terminal_moves_its_cursor_erases_and_overwrites_as_a_shell_expects():
    assert screen("hello\r\nworld\x1b[1;3HX\x1b[2;1H\x1b[K") == "heXlo"
    assert screen("abc\x1b[2D\x1b[1P") == "ac"                                   # delete a character
    assert screen("abc\x1b[1G\x1b[2@") == "  abc"                                # insert blanks


def test_style_changes_keep_the_last_character_and_wrap_only_when_more_text_arrives():
    for style in ("", "\x1b[m", "\x1b[0m", "\x1b[1m", "\x1b[31m\x1b[0m"):
        assert screen("abcd" + style + "Z", cols=4) == "abcd\nZ"
    then = "(s.write('1mZ'), [s.text(), s.lines[1][0].attr.fg, s.lines[0][3].attr.fg])"
    assert screen("abcd\x1b[3", cols=4, then=then) == ["abcd\nZ", "#cd3131", None]
    assert screen("ab漢\x1b[31mZ", cols=4) == "ab漢\nZ"
    assert screen("1234\r\nabcd\x1b[0mZ", cols=4, rows=2, then="s.text(true)") == "1234\nabcd\nZ"


def test_queries_and_input_modes_at_the_margin_do_not_move_the_cursor_or_cancel_the_wrap():
    result = run(r"""(() => {
      const replies = [], s = new FreehandTerminal.Screen(2, 4, r => replies.push(r));
      s.write('abcd\x1b[31m\x1b[6n\x1b[5n\x1b[c\x1b[?1;25;2004h\x1b[?25l');
      const before = s.text();
      s.write('Z');
      return [replies, before, s.text(), s.cursorVisible, s.appCursor, s.bracketedPaste];
    })()""", "terminal.js")
    assert result == [["\x1b[1;4R", "\x1b[0n", "\x1b[?1;2c"], "abcd", "abcd\nZ", False, True, True]


def test_cursor_movement_and_erasure_still_cancel_a_pending_wrap_after_a_style_change():
    edge = "abcd\x1b[31m"
    assert screen(edge + "\x1bEZ", cols=4) == "abcd\nZ"
    assert screen(edge + "\x1bDZ", cols=4) == "abcd\n   Z"
    assert screen(edge + "\x1bMZ", cols=4) == "   Z\nabcd"
    assert screen(edge + "\tZ", cols=4) == "abcd\nZ"                               # a tab stays at the margin
    assert screen(edge + "\rZ", cols=4) == "Zbcd"
    assert screen(edge + "\x1b[2GZ", cols=4) == "aZcd"
    assert screen(edge + "\x1b[KZ", cols=4) == "abcZ"


def test_colours_and_attributes_are_kept_per_cell():
    cells = screen("\x1b[1;31mR\x1b[0m\x1b[38;5;208mO\x1b[38;2;1;2;3mT\x1b[7mI",
                   then="s.lines[0].slice(0, 4).map((c) => [c.ch, c.attr.fg, c.attr.bold, c.attr.inverse])")
    assert cells == [["R", "#cd3131", True, False], ["O", "rgb(255,135,0)", False, False],
                     ["T", "rgb(1,2,3)", False, False], ["I", "rgb(1,2,3)", False, True]]


def test_combining_marks_stay_with_their_base_across_writes_and_at_the_margin():
    report = run(r"""['e\u0301!', 'é!', 'A\u0308!', 'Ä!', '漢\u0301!'].map(text => {
      const replies = [], s = new FreehandTerminal.Screen(3, 12, r => replies.push(r));
      for (const ch of text) s.write(ch);
      s.write('\x1b[6n');
      return [s.text(), replies[0]];
    })""", "terminal.js")
    assert report[:4] == [[text, "\x1b[1;3R"] for text in ("e\u0301!", "é!", "A\u0308!", "Ä!")]
    assert report[4] == ["漢\u0301!", "\x1b[1;4R"]
    assert screen("abc\u0301!", cols=4) == "abc\u0301!"
    assert screen("abcd\u0301\u0308!", cols=4) == "abcd\u0301\u0308\n!"
    assert screen("abか\u3099!", cols=4) == "abか\u3099\n!"
    assert screen("e\u0301!\rA") == "A!"


def test_marks_keep_the_base_style_and_do_not_displace_the_next_character():
    then = "s.lines[0].slice(0, 2).map(c => [c.ch, c.attr.fg])"
    assert screen("\x1b[31ma\x1b[m\u20dd!", then=then) == [["a\u20dd", "#cd3131"], ["!", None]]
    assert screen("😃\ufe0f!", then="[s.lines[0][0].ch, s.x]") == ["😃\ufe0f", 3]
    assert screen("e\u0301!\x1b[2GZ") == "e\u0301Z"


def test_a_mark_without_a_base_does_not_consume_a_column_or_replace_existing_text():
    for prefix, before, after in (("", "", "N"), ("abc\r", "abc", "Nbc"), ("a\r\n", "a", "a\nN")):
        data = prefix + "\u0301"
        assert screen(data, then="[s.text(), s.x]") == [before, 0]
        assert screen(data + "N", then="[s.text(), s.x]") == [after, 1]


def test_combining_runs_stay_bounded_without_advancing_or_forcing_an_early_wrap():
    marks = "e" + "\u0301" * 35 + "!"
    assert screen(marks, then="[s.text(), s.x]") == [marks, 2]
    then = "[s.text(), s.x, s.y, s.lines[0][3].ch.length]"
    assert screen("abce" + "\u0301" * 256 + "!", cols=4, then=then) == ["abce" + "\u0301" * 63 + "\n!", 1, 1, 64]


def test_wide_characters_take_two_cells_and_lines_wrap_at_the_edge():
    assert screen("中文ab", cols=5, then="[s.text(), s.x, s.y]") == ["中文a\nb", 1, 1]


def test_overwriting_either_half_of_a_wide_character_keeps_columns_and_one_visible_cursor():
    then = "[s.text(), s.runs()[0].filter(r => r.cursor).map(r => r.text)]"
    assert screen("漢XYZ\rN", then=then) == ["N XYZ", [" "]]
    assert screen("漢XYZ\x1b[2GN", then=then) == [" NXYZ", ["X"]]
    assert screen("好漢X\x1b[2G界", then=then) == [" 界 X", [" "]]
    assert screen("ab漢", cols=4, then=then) == ["ab漢", ["漢"]]
    assert screen("ab漢\x1b[?25l", cols=4, then=then) == ["ab漢", []]
    assert screen("aXYZ\rN", then=then) == ["NXYZ", ["X"]]


def test_erasing_and_shifting_cells_cannot_split_a_wide_character():
    for column in (1, 2):
        data = f"漢XYZ\x1b[{column}G"
        assert screen(data + "\x1b[X") == "  XYZ"
        assert screen(data + "\x1b[P") == " XYZ"
    assert screen("漢XYZ\r\x1b[1K") == "  XYZ"
    assert screen("漢XYZ\x1b[2G\x1b[@") == "   XYZ"
    assert screen("abc漢\r\x1b[@", cols=5) == " abc"
    assert screen("abc漢\r\x1b[2@", cols=7) == "  abc漢"
    assert screen("漢XY\x1b[5G\x1b[5@", cols=6) == "漢XY"
    then = "[s.text(), s.lines[0][1].ch, s.lines[0][1].attr.bg]"
    assert screen("漢XYZ\r\x1b[44mN", then=then) == ["N XYZ", " ", "#2472c8"]


def test_narrowing_the_screen_clears_a_clipped_wide_character_even_in_hidden_rows():
    data = "123456789漢"
    assert screen(data, cols=12, then="(s.resize(4, 10), s.text())") == "123456789"
    then = "(s.resize(2, 10), s.text(true))"
    assert screen(data + "\r\na\r\nb", rows=2, cols=12, then=then) == "123456789\na\nb"
    then = r"(s.resize(4, 10), s.write('\x1b[?1049l'), [s.text(), s.lines[0][9].attr.bg])"
    assert screen(data + "\x1b[?1049h\x1b[44m", cols=12, then=then) == ["123456789", None]


def test_a_clipped_wide_character_returns_whole_when_the_screen_widens_unless_it_was_overwritten():
    data = "123456789漢"
    assert screen(data, cols=12, then="(s.resize(4, 10), s.resize(4, 12), s.text())") == data
    then = r"(s.resize(4, 10), s.write('\r\x1b[9CX'), s.resize(4, 12), s.text())"
    assert screen(data, cols=12, then=then) == "123456789X"


def test_full_screen_programs_get_their_alternate_screen_and_scroll_region_back():
    assert screen("shell\x1b[?1049h\x1b[2Jvim\x1b[?1049l", then="[s.text(), s.lines === s.main]") == ["shell", True]
    # a scroll region scrolls only its own lines
    data = "top\r\n1\r\n2\r\nbottom\x1b[2;3r\x1b[3;1H\n"
    assert screen(data, then="s.lines.map((l) => l.map((c) => c.ch).join('').trimEnd())") == \
        ["top", "2", "", "bottom"]


def test_lines_scrolled_off_stay_in_the_scrollback_and_resizing_keeps_the_last_lines():
    data = "\r\n".join(f"line{i}" for i in range(8))
    then = "[s.scrollback.length, (s.resize(2, 20), s.lines.map((l) => l.map((c) => c.ch).join('').trim()))]"
    assert screen(data, then=then) \
        == [4, ["line6", "line7"]]


def test_a_cursor_saved_before_the_screen_shrank_comes_back_on_the_screen():
    # less and vim save the shell's cursor on entering the alternate screen; the drawer may shrink before they quit
    for save, restore in (("\x1b[?1049h", "\x1b[?1049l"), ("\x1b7", "\x1b8"), ("\x1b[s", "\x1b[u")):
        then = f"(s.resize(2, 10), s.write({json.dumps(restore + 'x')}), [s.text(), s.x, s.y])"
        assert screen("\r\n\r\n\x1b[20G" + save, then=then) == ["\n         x", 9, 1]


def test_shell_output_survives_resizing_the_screen_under_a_full_screen_program():
    shell = "\r\n".join(f"out{i}" for i in range(1, 8)) + "\r\n$ "
    whole = shell.replace("\r", "") + "x"
    leave = json.dumps("\x1b[?1049lx")
    # less may save a cursor of its own, which is not the shell's
    for program in ("\x1b[?1049h", "\x1b[?1049h\x1b[2;5H\x1b7"):
        then = f"(s.resize(4, 20), s.write({leave}), [s.text(true), s.text(), s.x, s.y])"
        assert screen(shell + program, rows=8, then=then) == [whole, "out5\nout6\nout7\n$ x", 3, 3]
        then = f"(s.resize(4, 20), s.resize(8, 20), s.write({leave}), [s.text(), s.x, s.y])"
        assert screen(shell + program, rows=8, then=then) == [whole, 3, 7]
    # empty rows below the prompt go before any output does
    then = f"(s.resize(4, 20), s.write({leave}), [s.scrollback.length, s.text(), s.x, s.y])"
    assert screen("out1\r\n$ \x1b[?1049h", rows=8, then=then) == [0, "out1\n$ x", 3, 1]


def test_widening_restores_clipped_cells_in_scrollback_and_on_screen():
    text = "0123456789-HISTORY\r\n0123456789-LIVE\r\nshort"
    then = "(s.resize(2, 10), [s.text(true), (s.resize(2, 14), s.text(true)), (s.resize(2, 20), s.text(true))])"
    assert screen(text, rows=2, then=then) == [
        "0123456789\n0123456789\nshort", "0123456789-HIS\n0123456789-LIV\nshort", text.replace("\r", "")]


def test_widening_restores_a_wide_glyph_and_its_colour_in_the_rendered_rows():
    then = "(s.resize(2, 10), [s.runs()[0].map(r => r.text).join(''), (s.resize(2, 12), s.runs()[0])])"
    narrow, wide = screen("123456789\x1b[31m漢X\r\n", rows=2, cols=12, then=then)
    assert narrow == "123456789 "
    assert wide[-1]["text"] == "漢X"
    assert "#cd3131" in wide[-1]["style"]


def test_widening_does_not_restore_erased_or_rewritten_output():
    for edit in (r"\r\x1b[K", r"\rnew", r"\r\x1b[P", r"\r\x1b[@"):
        then = f"(s.resize(2, 10), s.write('{edit}'), s.resize(2, 20), s.text())"
        assert "OLD" not in screen("0123456789-OLD", rows=2, then=then)


def test_the_shell_s_questions_are_answered_and_keys_follow_its_cursor_mode():
    assert run("(() => { const got = []; const s = new FreehandTerminal.Screen(10, 3, (r) => got.push(r)); "
               "s.write('ab\\x1b[6n\\x1b[c'); return got; })()", "terminal.js") == ["\x1b[1;3R", "\x1b[?1;2c"]
    keys = run("(() => { const s = new FreehandTerminal.Screen(3, 10); const k = (key, extra = {}) => "
               "FreehandTerminal.keyInput({ key, ...extra }, s); const out = [k('ArrowUp')]; "
               "s.write('\\x1b[?1h'); out.push(k('ArrowUp'), k('c', { ctrlKey: true }), k('b', { altKey: true }));"
               " return out; })()", "terminal.js")
    assert keys == ["\x1b[A", "\x1bOA", "\x03", "\x1bb"]


def test_model_commands_share_one_menu_entry_and_keep_the_whole_argument():
    source = (WEB / "app.js").read_text(encoding="utf-8")
    commands = source[source.index("const COMMANDS = ["):source.index("function fadeEdges(")]
    result = run(r"""
        const calls = [], view = { commands: [{name: "models-extra"}] };
        const guard = fn => fn, notice = text => calls.push(text);
        const pickModelAndEffort = () => calls.push("picker"), chooseModel = name => calls.push(name);
    """ + commands + r"""
        const texts = ["/model", "/models", "/models foo", "/model  bar baz ", "/models\t a  b "];
        const results = texts.map(text => runCommand(text));
        [COMMANDS.map(c => c[0]).filter(name => name.startsWith("/mod")), results, calls, runCommand("/models-extra")]
    """)
    assert result == [["/model"], ["ran"] * 5, ["picker", "picker", "foo", "bar baz", "a  b"], "message"]


def model_label(name: str) -> str:
    source = (WEB / "app.js").read_text(encoding="utf-8")
    start = source.index("function modelLabel(")
    end = source.index("\n}\n", start) + 3
    return run(f"{source[start:end]}; modelLabel({json.dumps(name)})")  # type: ignore[return-value]


@pytest.mark.parametrize("name, label", [
    ("acme-dev-anthropic-claude-opus-5-5", "Claude Opus 5.5"),
    ("claude-sonnet-4-5-20250929", "Claude Sonnet 4.5"),
    ("gpt-5.1-codex", "GPT-5.1 Codex"),
    ("o4-mini", "o4-mini"),
    ("gemini-2.5-pro", "Gemini 2.5 Pro"),
    ("kimi-k2-0905-preview", "Kimi K2 0905"),
    ("my-own-model", "My Own Model"),
])
def test_the_composer_names_a_model_as_people_say_it(name, label):
    assert model_label(name) == label


@pytest.mark.parametrize("split", [False, True])
def test_missing_newline_markers_are_notes_not_comment_targets(split):
    marker = r"\ No newline at end of file"
    patch = f"diff --git a/a.txt b/a.txt\n@@ -1 +1 @@\n-old\n{marker}\n+new\n{marker}\n"
    html = run(f"diffHtml({json.dumps(patch)}, {json.dumps(split)})", "md.js")
    assert html.count("No newline at end of file") == 2
    assert html.count('data-line="1"') == 2
    assert html.count('class="d-num"') == 2
    assert "Comment on line 0" not in html


def test_diff_lines_carry_their_numbers_and_file_for_a_review_comment_and_are_coloured():
    patch = ("diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -3,2 +3,3 @@\n"
             " keep = 1\n-old = 2\n+new = 2  # changed\n+added = 3\n")
    html = run(f"diffHtml({json.dumps(patch)})", "md.js")
    assert 'data-path="app.py"' in html
    numbers = [int(n) for n in __import__("re").findall(r'class="d-num" data-line="(\d+)"', html)]
    assert numbers == [3, 4, 4, 5]                    # kept 3; old line 4 removed; new lines 4 and 5 added
    assert '<span class="t-c"># changed</span>' in html                     # coloured as Python
    assert "d-ctx" in html and not html.rstrip().endswith('<span class="d-num">0</span>')
