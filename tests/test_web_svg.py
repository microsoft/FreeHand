"""Local SVG drawings use the text endpoint and the existing fitted image viewer, never the model API."""
from __future__ import annotations

import base64
import json
import urllib.parse

import pytest

from browser_ui import click, key
from freehand import server, session
from freehand.runtime.providers import image_mime
from repl_driver import wait_until
from test_server import Client
import test_web_timeline as timeline

page = timeline.page
NAME = "电路&图.SVG"
DRAWING = '''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="600" height="300" viewBox="0 0 600 300">
  <defs><linearGradient id="tone"><stop stop-color="blue"/></linearGradient></defs>
  <style>.box { fill: url(#tone); }</style>
  <rect width="100" height="120" class="box"/>
  <text x="100" y="100">电源模块 &amp; AUX</text>
</svg>'''


@pytest.mark.parametrize("content", ["<script>1</script>", "<foreignObject/>", "<animate/>",
                                     '<rect onclick="noop()"/>', '<image href="https://example.invalid/remote.png"/>',
                                     '<style>@import "external.css";</style>', '<use href="other.svg#id"/>',
                                     "<invalid>", '<rect fill="url(other.svg#grad)"/>'])
def test_unsupported_drawing_stays_plain_source(tmp_path, content):
    path = tmp_path / NAME
    text = DRAWING.replace("</svg>", content + "</svg>")
    path.write_bytes(text.encode())
    info = server.file_preview(path)
    assert info["kind"] == "text" and info["text"] == text and not info["static_svg"]


def test_only_a_bounded_svg_file_with_an_svg_root_is_a_drawing(tmp_path):
    path = tmp_path / NAME
    path.write_bytes(DRAWING.encode())
    assert server.file_preview(path)["static_svg"]
    assert not image_mime(path.read_bytes())
    for text in ["<html/>", "<svg/>", '<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"/>']:
        path.write_bytes(text.encode())
        assert not server.file_preview(path)["static_svg"]
    path.write_bytes(b" " * (server.TEXT_PREVIEW_MAX + 1))
    with pytest.raises(server.ApiError) as caught:
        server.file_preview(path)
    assert caught.value.status == 413


def test_svg_preview_is_json_and_original_is_an_attachment(tmp_path):
    session.set_trust(tmp_path, True)
    client = Client(tmp_path)
    try:
        (tmp_path / NAME).write_bytes(DRAWING.encode())
        sid = client.request("/api/sessions", {})[1]["id"]
        base = f"/api/sessions/{sid}/"
        query = "?path=" + urllib.parse.quote(NAME)
        headers, body = client.raw(base + "file-preview" + query)
        assert headers["Content-Type"].startswith("application/json")
        assert json.loads(body)["static_svg"] and json.loads(body)["text"] == DRAWING
        assert client.request(base + "file" + query)[0] == 404
        assert client.request(base + "file-preview?path=https://example.invalid/remote.svg")[0] == 400
        headers, body = client.raw(base + "download" + query)
        assert headers["Content-Disposition"].startswith("attachment;")
        assert headers["Content-Type"] == "application/octet-stream" and body == DRAWING.encode()
    finally:
        client.close()


@pytest.fixture()
def drawing(page, tmp_path):
    session.set_trust(tmp_path, True)
    path = tmp_path / NAME
    path.write_bytes(DRAWING.encode())
    page.eval("api('/api/sessions', {}).then(made => openSession(made.id)).then(() => true)")
    return path


def reply(page, text):
    page.eval("drawHistory(" + json.dumps([{"type": "assistant", "text": text}]) + ")")


def test_svg_image_source_copy_save_and_mixed_navigation(page, drawing, tmp_path):
    (tmp_path / "dot.png").write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="))
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    page.call("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(downloads)})
    page.eval("""navigator.clipboard.writeText = async (text) => { window.copied = text; };
      navigator.clipboard.write = async ([item]) => {
        const bitmap = await createImageBitmap(await item.getType('image/png'));
        window.png = [bitmap.width, bitmap.height]; bitmap.close();
      }; true""")
    reply(page, f"![diagram]({NAME}) ![dot](dot.png) ![remote](https://example.invalid/external.svg)")
    assert page.eval("log.querySelectorAll('img.md-img').length") == 2
    assert page.eval("log.querySelector('a[href=\"https://example.invalid/external.svg\"]').textContent") == "remote"
    page.wait_for("log.querySelector('img.md-img')?.naturalWidth === 600")
    assert page.eval("log.querySelector('img.md-img').src.startsWith('data:image/svg+xml')")
    click(page, "img.md-img")
    page.wait_for("dialog.querySelector('.picture-stage img')?.naturalWidth === 600")
    click(page, ".picture-zoom-in")
    assert page.eval("dialog.querySelector('.picture-stage img').width") > 600
    click(page, ".picture-copy")
    page.wait_for("Boolean(window.png)")
    assert page.eval("png") == [600, 300]
    click(page, ".picture-toggle")
    assert page.eval("dialog.querySelector('.picture-source').textContent") == DRAWING
    assert not page.eval("dialog.querySelector('.picture-source svg')")
    click(page, ".picture-copy-source")
    page.wait_for("Boolean(window.copied)")
    assert page.eval("copied") == DRAWING
    click(page, ".picture-save")
    saved = downloads / NAME
    wait_until(lambda: saved.is_file() and saved.stat().st_size == len(DRAWING.encode()), what="SVG download")
    assert saved.read_bytes() == DRAWING.encode()
    click(page, ".picture-toggle")
    click(page, ".picture-next")
    page.wait_for("dialog.querySelector('.picture-stage img')?.naturalWidth === 1")
    assert page.eval("dialog.querySelector('.picture-toggle').hidden")
    click(page, ".picture-previous")
    page.wait_for("dialog.querySelector('.picture-stage img')?.naturalWidth === 600")
    key(page, "Escape")
    page.wait_for("!dialog.open")


def test_svg_link_reloads_and_invalid_image_has_source(page, drawing):
    reply(page, f"[open]({NAME})")
    click(page, ".file-open")
    page.wait_for("dialog.querySelector('.picture-stage img')?.naturalWidth === 600")
    key(page, "Escape")
    drawing.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"><script>window.unexpected = 1</script></svg>')
    reply(page, f"![unavailable]({NAME})")
    page.wait_for("Boolean(log.querySelector('.md-img-error'))")
    click(page, ".md-img-error")
    page.wait_for("Boolean(dialog.querySelector('.picture-error'))")
    assert not page.eval("window.unexpected || dialog.querySelector('.picture-stage img')")
    click(page, ".picture-toggle")
    assert page.eval("dialog.querySelector('.picture-source').textContent") == drawing.read_text(encoding='utf-8')
    assert page.eval("!dialog.querySelector('.picture-save').disabled && "
                     "dialog.querySelector('.picture-copy').disabled")


def test_svg_stream_reuses_thumbnail_and_hidden_work_waits_until_open(page, drawing):
    page.eval("window.svgReads = 0; window.origRead = window.fetch; window.fetch = (url, ...args) => {"
              "if (String(url).includes('/file-preview?')) window.svgReads++; return origRead(url, ...args); }; true")
    events = [{"type": "user", "text": "show", "n": 0}, {"type": "assistant", "text": f"![graph]({NAME})"},
              {"type": "tool", "name": "bash", "args": {"command": "echo"}, "done": True, "ok": True},
              {"type": "assistant", "text": "done"}]
    page.eval("drawHistory(" + json.dumps(events) + ")")
    page.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")
    assert page.eval("svgReads") == 0
    page.eval("log.querySelector('details.turn').open = true")
    page.wait_for("log.querySelector('img.md-img')?.naturalWidth === 600")
    page.eval("window.held = log.querySelector('img.md-img'); renderMarkdown(held.closest('.say'), "
              + json.dumps(f"![graph]({NAME}) more") + ")")
    assert page.eval("svgReads === 1 && held === log.querySelector('img.md-img')")


@pytest.mark.parametrize("supported", [True, False])
def test_streamed_link_owns_the_click_even_for_an_unsupported_drawing(page, drawing, tmp_path, supported):
    (tmp_path / "notes.md").write_text("# Notes", encoding="utf-8")
    if not supported:
        drawing.write_text("<svg/>", encoding="utf-8")
    image = f"![Figure]({NAME})"
    reply(page, image)
    page.wait_for("log.querySelector('img.md-img')?.naturalWidth === 600" if supported
                  else "Boolean(log.querySelector('button.md-img-error'))")
    page.eval("window.first = log.querySelector('img.md-img'); renderMarkdown(log.querySelector('.say'), "
              + json.dumps(f"[{image}](notes.md)") + ")")
    if supported:
        assert page.eval("log.querySelector('.file-open img') === first && !first.role && first.tabIndex < 0")
    else:
        page.wait_for("Boolean(log.querySelector('.file-open code.md-img-error'))")
        assert not page.eval("log.querySelector('.file-open button')")
    click(page, ".file-open .md-img" if supported else ".file-open .md-img-error")
    page.wait_for("activeFile?.data?.name === 'notes.md'")
    assert not page.eval("dialog.open")


def test_svg_viewbox_spaces_narrow_window_and_refresh(page, drawing, tmp_path):
    page.set_viewport(375, 660)
    path = tmp_path / "绘图 01.svg"
    path.write_bytes(DRAWING.replace('width="600" height="300" ', '').encode())
    reply(page, f"![图](<{path}>)")
    page.wait_for("Boolean(log.querySelector('img.md-img')?.naturalWidth)")
    click(page, "img.md-img")
    page.wait_for("Boolean(dialog.querySelector('.picture-stage img')?.naturalWidth)")
    assert page.eval("dialog.scrollWidth <= dialog.clientWidth")
    assert page.eval("dialog.querySelector('.picture-stage img').width <= dialog.clientWidth")
    page.eval("freehandLanguage('zh')")
    page.wait_for("dialog.querySelector('.picture-toggle').textContent === '源码'")
    click(page, ".picture-toggle")
    page.eval("freehandLanguage('fr')")
    page.wait_for("dialog.querySelector('.picture-source').getAttribute('aria-label') === 'Code source SVG'")
    assert page.eval("dialog.querySelector('.picture-source').textContent") == path.read_text(encoding="utf-8")
    assert page.eval("dialog.scrollWidth <= dialog.clientWidth")
    key(page, "Escape")
    path.write_bytes(DRAWING.replace('width="600"', 'width="450"').encode())
    click(page, "img.md-img")
    page.wait_for("dialog.querySelector('.picture-stage img')?.naturalWidth === 450")
    page.eval("clearSession()")
    page.wait_for("!dialog.open")


def test_saved_svg_reply_reopens_without_embedding_svg_in_history(page, tmp_path):
    d = session.create(tmp_path, interactive=True, web=True)
    (tmp_path / NAME).write_bytes(DRAWING.encode())
    (d / "log").mkdir(exist_ok=True)
    journal = d / "log" / "journal.jsonl"
    text = f"![diagram]({NAME})"
    journal.write_text(json.dumps({"kind": "assistant", "text": text}) + "\n", encoding="utf-8")
    for _ in range(2):
        page.eval(f"openSession('{d.name}').then(() => true)")
        page.wait_for("log.querySelector('img.md-img')?.naturalWidth === 600")
        assert page.eval("api(`/api/sessions/${view.session}`).then(data => data.history[0].text)") == text
        page.eval("clearSession()")
    assert json.loads(journal.read_text())["text"] == text


def test_oversized_svg_has_download_but_never_enters_the_viewer_as_markup(page, drawing):
    drawing.write_bytes(b" " * (server.TEXT_PREVIEW_MAX + 1))
    reply(page, f"[large]({NAME})")
    click(page, ".file-open")
    page.wait_for("Boolean(dialog.querySelector('.picture-error'))")
    assert "2 MB" in page.eval("dialog.querySelector('.picture-error').textContent")
    assert page.eval("!dialog.querySelector('.picture-save').disabled && "
                     "dialog.querySelector('.picture-toggle').disabled")
