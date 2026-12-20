"""Session history, exports and live terminal output must not read whole multi-GB output files into memory."""
from __future__ import annotations

import json
import tracemalloc
from pathlib import Path

from rich.console import Console

from freehand import control, export, server, session, ui


def _make_session(
    tmp_path: Path, monkeypatch, output_bytes: bytes, command: str = "seq 1 2000000",
) -> tuple[Path, Path]:
    monkeypatch.setenv("FREEHAND_HOME", str(tmp_path / "home"))
    sdir = session.create(tmp_path, interactive=True)
    (sdir / ".state").mkdir(exist_ok=True)
    (sdir / ".state" / "meta.json").write_text('{"turn": 1}', encoding="utf-8")
    out_dir = sdir / "log" / "outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "t001_c1.txt"
    out_file.write_bytes(f"$ {command}\n".encode("utf-8") + output_bytes)
    entries = [
        {"ts": 1.0, "turn": 1, "kind": "user", "text": "run the command", "images": 0},
        {"ts": 1.1, "turn": 1, "kind": "tool_call", "tool": "bash", "args": json.dumps({"command": command})},
        {"ts": 2.0, "turn": 1, "kind": "tool_result", "tool": "bash", "exit_code": -9, "killed": True,
         "duration_s": 120.0, "chars": len(output_bytes), "output": str(out_file)},
    ]
    (sdir / "log" / "journal.jsonl").write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    return sdir, out_file


def test_bash_output_reads_bounded_head_and_tail_of_large_file(tmp_path):
    path = tmp_path / "out.txt"
    path.write_bytes(b"$ seq\n" + b"0123456789abcdef\n" * 1_500_000)  # ~25 MB
    entry = {"args": {"command": "seq"}, "result": {"output": str(path)}}

    tracemalloc.start()
    text = export.bash_output(entry)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert text.startswith("0123456789abcdef\n")
    assert text.endswith("0123456789abcdef\n")
    assert "bytes omitted" in text
    assert peak < path.stat().st_size // 4, f"peak {peak:,} bytes: too much of the file was read"


def test_bash_output_small_and_medium_files_match_exact_behavior(tmp_path):
    small = tmp_path / "small.txt"
    small.write_text("$ echo hi\nhello\nworld\n", encoding="utf-8")
    entry = {"args": {"command": "echo hi"}, "result": {"output": str(small)}}
    assert export.bash_output(entry) == "hello\nworld\n"
    assert export.bash_output(entry, max_chars=20000, rstrip_newlines=True) == "hello\nworld"

    medium = tmp_path / "medium.txt"
    medium.write_text("$ echo a\n" + ("a" * 30_000) + "\n", encoding="utf-8")
    med_entry = {"args": {"command": "echo a"}, "result": {"output": str(medium)}}
    clipped = export.bash_output(med_entry, max_chars=20_000, rstrip_newlines=True)
    assert "10,000 characters" in clipped
    assert clipped.startswith("a" * 10_000)
    assert clipped.endswith("a" * 10_000)


def test_bounded_read_respects_utf8_boundaries_and_multiline_commands(tmp_path):
    path = tmp_path / "utf8.txt"
    cmd = "python3 - <<'PY'\nprint('ok')\nPY\ngrep -rn pattern ."
    body = ("中文测试🚀" * 10_000) + "\n"
    path.write_bytes(f"$ {cmd}\n{body}".encode("utf-8"))

    # Sweep consecutive byte caps so cuts land on every byte position of 3-byte and 4-byte UTF-8 sequences.
    for cap in (101, 102, 103, 104, 1000, 1001, 1002, 1003):
        out = export.read_output_file(path, cmd, max_bytes=cap)
        assert "\ufffd" not in out, f"split UTF-8 character at max_bytes={cap}"
        assert out.startswith("中文")
        assert out.endswith("\n")
        assert "bytes omitted" in out


def test_history_html_and_markdown_export_bound_memory_and_preserve_omitted_notice(tmp_path, monkeypatch):
    line = b"row-0123456789abcdef\n"
    body = b"FIRST-LINE\n" + (line * 1_000_000) + b"LAST-LINE\n"  # ~21 MB
    sdir, out_file = _make_session(tmp_path, monkeypatch, body)
    file_size = out_file.stat().st_size

    tracemalloc.start()
    hist = control.history(sdir)
    _, hist_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    tool_entry = next(e for e in hist if e["type"] == "tool")
    assert tool_entry["output"].startswith("FIRST-LINE\n")
    assert tool_entry["output"].endswith("LAST-LINE")
    assert "bytes omitted" in tool_entry["output"]
    assert "characters" not in tool_entry["output"]
    assert hist_peak < file_size // 4

    tracemalloc.start()
    html_doc = export.export_html(sdir)
    _, html_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert "FIRST-LINE" in html_doc
    assert "LAST-LINE" in html_doc
    assert "bytes omitted" in html_doc
    assert html_peak < file_size // 4

    tracemalloc.start()
    md_doc = session.export_markdown(sdir)
    _, md_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert "FIRST-LINE" in md_doc
    assert "LAST-LINE" in md_doc
    assert "bytes omitted" in md_doc
    assert md_peak < file_size // 4


def test_ui_output_so_far_and_live_tail_bound_large_running_output(tmp_path):
    path = tmp_path / "live.txt"
    path.write_bytes(b"$ yes\n" + (b"line-abcdef0123456789\n" * 1_000_000))  # ~22 MB
    file_size = path.stat().st_size

    renderer = ui.Renderer(Console(record=True, width=100))
    renderer.tool = ("bash", {"command": "yes"})
    renderer.tool_file = path

    tracemalloc.start()
    text = renderer.output_so_far()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert "bytes omitted" in text
    assert text.startswith("line-abcdef0123456789\n")
    assert peak < file_size // 4

    tail = renderer.live_tail(5)
    assert len(tail) == 5
    assert tail[-1] == "line-abcdef0123456789"


def test_oversized_image_is_not_read_before_size_check(tmp_path, monkeypatch):
    oversized = tmp_path / "huge.png"
    oversized.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (export.IMAGE_MAX_BYTES + 1))

    def fail_open(*_args, **_kwargs):
        raise AssertionError("oversized image must not be opened or read")

    monkeypatch.setattr(Path, "open", fail_open)
    monkeypatch.setattr(Path, "read_bytes", fail_open)
    assert export._img(oversized) == ""


def test_small_valid_image_is_embedded_in_html(tmp_path):
    tiny_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
        b"\x00\x02\x00\x01\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    img = tmp_path / "ok.png"
    img.write_bytes(tiny_png)
    tag = export._img(img)
    assert tag.startswith('<img class="att" alt="ok.png" src="data:image/png;base64,')


def test_hub_search_streams_journal_lines(tmp_path, monkeypatch):
    sdir, _ = _make_session(tmp_path, monkeypatch, b"ok\n", command="echo ok")
    hub = server.Hub(tmp_path)
    hits = hub.search("run the command")
    assert any(hit["id"] == sdir.name for hit in hits)
