"""Document-first previews and explicit native actions, using only generated local fixtures."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

from freehand import server
from repl_driver import wait_until
import test_web_e2e as e2e
import test_web_files as files
from browser_ui import click, key
from test_web_images import assert_fitted, attach_images, picture_rect

client = files.client
launches = files.launches
chrome_page = e2e.chrome_page


def sample_pdf():
    stream = (b"0.12 0.30 0.32 rg 48 736 500 3 re f\n"
              b"BT /F1 11 Tf 48 709 Td (FREEHAND  /  DOCUMENT PREVIEW) Tj ET\n"
              b"0.10 0.12 0.14 rg BT /F1 26 Tf 48 653 Td (Room for the work.) Tj ET\n"
              b"BT /F1 12 Tf 48 621 Td (A quiet workspace for your ideas, files and finished work.) Tj ET\n"
              b"0.94 0.96 0.96 rg 48 445 500 130 re f\n"
              b"0.10 0.12 0.14 rg BT /F1 16 Tf 68 542 Td (Built around the document) Tj ET\n"
              b"BT /F1 12 Tf 68 510 Td (Open files beside the conversation. Stay in the flow.) Tj ET\n"
              b"BT /F1 12 Tf 68 486 Td (Native apps are one right-click away.) Tj ET\n"
              b"BT /F1 17 Tf 48 391 Td (01    Less interface. More focus.) Tj ET\n"
              b"BT /F1 12 Tf 48 359 Td (Compact tabs. A clear breadcrumb. Your work, front and centre.) Tj ET\n"
              b"BT /F1 17 Tf 48 291 Td (02    The details, when you need them.) Tj ET\n"
              b"BT /F1 12 Tf 48 259 Td (Preview, reveal, download or open with your favourite app.) Tj ET\n"
              b"0.45 0.48 0.49 rg BT /F1 10 Tf 48 45 Td (Freehand - generated test document) Tj ET")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 792] /Resources << /Font << /F1 4 0 R >> >> "
               b"/Contents 5 0 R >>", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"]
    data = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += str(i).encode() + b" 0 obj\n" + obj + b"\nendobj\n"
    start = len(data)
    data += b"xref\n0 6\n0000000000 65535 f \n"
    data += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return data + f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF".encode()


@pytest.fixture()
def preview(client, chrome_page):
    return load_preview(client, chrome_page)


def load_preview(client, chrome_page):
    sid = client.request('/api/sessions', {})[1]['id']
    cwd = client.hub.cwd
    (cwd / 'report.pdf').write_bytes(sample_pdf())
    (cwd / 'notes.md').write_text('# Preview notes\n\n' + 'A little room for the work.\n\n' * 100)
    (cwd / 'budget.xlsx').write_bytes(b'Not read as text or opened automatically')
    (cwd / 'figure.png').write_bytes(base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII='))
    c = client.hub.controller(sid)
    c.agent.journal('user', text=f'Can you review this document?\n\n{cwd / "report.pdf"}')
    c.agent.journal('assistant', text='The document is ready. Open it beside our conversation to take a look.\n\n'
                    '- [Report](report.pdf)\n- [Notes](notes.md)\n- [Spreadsheet](budget.xlsx)\n\n'
                    '![Figure](figure.png)')
    c.mine()
    page = chrome_page
    page.navigate(server.address(client.httpd, client.hub))
    page.eval(f'openSession({json.dumps(sid)})')
    page.wait_for("Boolean(log.querySelector('.file-open'))")
    return page, sid, cwd


def open_pdf(page):
    page.eval("log.querySelector('.file-open').click()")
    page.wait_for("activeFile?.data?.kind === 'pdf' && Boolean(document.querySelector('.preview-pdf'))")


def menu_item(page, label):
    page.wait_for("Boolean(document.querySelector('.pop'))")
    page.eval(f"[...document.querySelectorAll('.pop button')].find(b => b.textContent === {json.dumps(label)}).click()")


def test_markdown_images_resolve_from_the_document_folder(preview):
    page, sid, cwd = preview
    folder = cwd / "docs%20v1"
    folder.mkdir()
    links = [("chart.png", "chart.png?v=1#preview"), ("chart 1.png", "./chart%201.png"),
             ("chart%201.png", "chart%25201.png"), ("100%.png", "100%.png"), ("图#1.png", "%E5%9B%BE%231.png")]
    for name, _ in links:
        (folder / name).write_bytes((cwd / "figure.png").read_bytes())
    body = "\n\n".join(f"![Chart]({url})" for _, url in links)
    (folder / "notes.md").write_text(body + "\n\n![Parent](../figure.png)")
    page.eval("previewFile(view.session, 'docs%2520v1/notes.md')")
    images = "[...document.querySelectorAll('.preview-markdown img.md-img')]"
    page.wait_for("!!document.querySelector('.preview-markdown')")
    page.wait_for(f"{images}.filter(img => img.naturalWidth === 1).length === {len(links) + 1}")
    paths = page.eval(f"{images}.slice(0, -1).map(img => img.dataset.path)")
    assert [Path(path).resolve() for path in paths] == [folder.resolve() / name for name, _ in links]


def test_markdown_preview_resolves_links_relative_to_the_document(preview):
    page, sid, cwd = preview
    docs = cwd / "docs"
    docs.mkdir()
    (docs / "README.md").write_text("[Open notes](./notes.md)")
    (docs / "notes.md").write_text("# Docs notes\n\n[More](more.md)")
    (docs / "more.md").write_text("[Root notes](../notes.md)")
    page.eval(f"previewFile({json.dumps(sid)}, 'docs/README.md')")
    link = ".file-preview:not([hidden]) .file-open"
    page.wait_for(f"Boolean(document.querySelector('{link}'))")
    click(page, link)
    page.wait_for("activeFile?.data?.name === 'notes.md'")
    assert page.eval("activeFile.data.path") == str(docs.resolve() / "notes.md")
    click(page, link)
    page.wait_for("activeFile?.data?.name === 'more.md'")
    click(page, link)
    page.wait_for("activeFile?.data?.text.startsWith('# Preview notes')")
    assert page.eval("activeFile.data.path") == str(cwd.resolve() / "notes.md")


def test_csv_row_numbers_scroll_with_their_data_below_the_fixed_header(preview):
    page, _, cwd = preview
    (cwd / "data.csv").write_text('a,b\n' + 'foo,bar\n"two\nlines",baz\n' * 40)
    page.eval("previewFile(view.session, 'data.csv')")
    page.wait_for("!!document.querySelector('.data-table')")

    def positions(fraction):
        # Use the rendered height because quoted newlines make alternate rows taller.
        return page.eval("""(fraction => {
          const table = document.querySelector('.data-table'), [header, ...rows] = table.rows;
          table.closest('.file-preview').scrollTop = table.offsetHeight * fraction;
          const top = cell => cell.getBoundingClientRect().top;
          const detached = rows.filter(row => top(row.cells[0]) !== top(row.cells[1]));
          return [[...header.cells].map(top), top(rows[0].cells[1]), detached.map(row => row.rowIndex)];
        })""" + f"({fraction})")

    heads, first, detached = positions(0.25)
    assert heads == [heads[0]] * 3 and first < heads[0]
    assert not detached
    for fraction in (0.5, 1):
        pinned, current, detached = positions(fraction)
        assert pinned == heads
        assert not detached
        assert current < first
    assert positions(0.25) == [heads, first, []]
    assert page.eval("""(() => {
      const header = document.querySelector('.data-table').rows[0].cells[1], box = header.getBoundingClientRect();
      return document.elementFromPoint(box.left + 12, box.top + box.height / 2) === header;
    })()""")


def test_preview_default_and_context_actions(preview, launches):
    page, sid, cwd = preview
    # Sent attachments use the same keyboard-accessible entry point as reply file links.
    page.eval("log.querySelector('.sent-file').click()")
    page.wait_for("activeFile?.data?.kind === 'pdf'")
    assert not launches
    assert page.eval("document.querySelector('.sent-file').tagName") == 'BUTTON'
    page.eval("document.querySelector('.tab-name').dispatchEvent(new MouseEvent('contextmenu', "
              "{bubbles:true, cancelable:true}))")
    menu_item(page, 'Open in Preview')
    wait_until(lambda: len(launches) == 1, what='explicit Preview action')
    assert launches[-1][0] == ['/usr/bin/open', '-a', 'Preview', str(cwd / 'report.pdf')]
    page.eval("document.querySelector('.preview-breadcrumb').dispatchEvent(new MouseEvent('contextmenu', "
              "{bubbles:true, cancelable:true}))")
    menu_item(page, 'Show in Finder')
    wait_until(lambda: len(launches) == 2, what='explicit Finder action')
    assert launches[-1][0] == ['/usr/bin/open', '-R', str(cwd / 'report.pdf')]
    page.eval("document.querySelector('.preview-tools [aria-haspopup]').click()")
    menu_item(page, 'Open with default app')
    wait_until(lambda: len(launches) == 3, what='explicit default application action')
    assert launches[-1][0] == ['/usr/bin/open', str(cwd / 'report.pdf')]
    assert not page.exceptions


def test_closing_the_drawer_unloads_html_but_keeps_the_tab_and_pdf(preview):
    page, sid, cwd = preview
    (cwd / "sample.html").write_text("<p>Preview</p>")
    page.eval("previewFile(view.session, 'sample.html')")
    page.wait_for("!!document.querySelector('.preview-html')")
    page.eval("window.frameBeforeClose = document.querySelector('.preview-html'); "
              "previewFile(view.session, 'report.pdf')")
    page.wait_for("!!document.querySelector('.preview-pdf')")
    page.eval("window.pdfBeforeClose = document.querySelector('.preview-pdf'); closeDrawer()")
    assert page.eval("!frameBeforeClose.isConnected && pdfBeforeClose.isConnected")
    page.eval("previewFile(view.session, 'report.pdf')")
    assert page.eval("!document.querySelector('.preview-html')")
    page.eval("previewFile(view.session, 'sample.html')")
    page.wait_for("!!document.querySelector('.preview-html')?.contentWindow")
    assert page.eval("document.querySelectorAll('.file-tabs [role=tab]').length") == 2


def test_tabs_keep_pdf_mounted_scroll_refresh_and_keyboard(preview, launches):
    page, sid, cwd = preview
    open_pdf(page)
    page.eval("window.pdfFrame = document.querySelector('.preview-pdf'); "
              "window.pdfWindow = pdfFrame.contentWindow; true")
    page.eval("log.querySelector('[data-file=\"notes.md\"]').click()")
    page.wait_for("activeFile?.data?.name === 'notes.md'")
    page.eval("activeFile.panel.scrollTop = 320; window.textScroll = activeFile.panel.scrollTop")
    assert page.eval('textScroll') == 320
    page.eval("document.querySelector('.tab-name').focus()")
    e2e._press(page, 'ArrowRight', 39)
    assert page.eval("document.activeElement.getAttribute('aria-selected')") == 'true'
    page.eval("document.querySelector('.tab-name').click()")
    assert page.eval('pdfFrame.isConnected && pdfFrame.contentWindow === pdfWindow && !activeFile.panel.hidden')
    page.eval("document.querySelectorAll('.tab-name')[1].click()")
    assert page.eval('activeFile.panel.scrollTop') == 320
    (cwd / 'notes.md').write_text('# Updated notes\n\n' + 'Changed on disk.\n\n' * 100)
    page.eval("document.querySelector('.preview-toolbar [aria-label=Refresh]').click()")
    page.wait_for("document.querySelector('.file-preview:not([hidden]) h1')?.textContent === 'Updated notes'")
    assert page.eval('activeFile.panel.scrollTop') == 320
    assert page.eval("document.querySelectorAll('.file-preview').length") == 2
    assert page.eval('pdfFrame.isConnected && pdfFrame.contentWindow === pdfWindow')
    page.eval("document.querySelector('[aria-label=\"Close notes.md\"]').click()")
    assert page.eval("activeFile.path === 'report.pdf' && document.activeElement.matches('.tab-name')")
    assert page.eval('pdfFrame.isConnected && pdfFrame.contentWindow === pdfWindow')
    page.eval("document.querySelector('.preview-tools [aria-haspopup]').click()")
    menu_item(page, 'Show PDF controls')
    assert '#toolbar=1&' in page.eval("document.querySelector('.preview-pdf').src")
    assert not launches and not page.exceptions


def test_unsupported_document_stays_inline_and_file_browser_has_context_menu(preview, launches):
    page, sid, cwd = preview
    page.eval("log.querySelector('[data-file=\"budget.xlsx\"]').click()")
    page.wait_for("Boolean(document.querySelector('.preview-unavailable'))")
    assert not launches
    assert 'Open with default app' in page.eval("document.querySelector('.preview-unavailable').textContent")
    page.eval("document.querySelector('[aria-label=\"Browse files\"]').click()")
    page.wait_for("Boolean(document.querySelector('.file-row .file-name'))")
    assert page.eval("!$('drawer').classList.contains('document-preview')")
    page.eval("[...document.querySelectorAll('.file-row .file-name')].find(b => b.textContent === 'report.pdf')"
              ".dispatchEvent(new MouseEvent('contextmenu', {bubbles:true, cancelable:true}))")
    menu_item(page, 'Show in Finder')
    wait_until(lambda: len(launches) == 1, what='file tree Finder action')
    assert launches[-1][0] == ['/usr/bin/open', '-R', str(cwd / 'report.pdf')]
    assert not page.exceptions


def test_linked_reply_images_activate_the_link_instead_of_the_picture_viewer(preview):
    page, _, _ = preview
    # The same image can be on screen before the rest of its enclosing link arrives.
    page.wait_for("Boolean(log.querySelector('img.md-img')?.naturalWidth)")
    page.eval("window.figure = log.querySelector('img.md-img'); renderMarkdown(log.querySelector('.say'), "
              "'[![Figure](figure.png)](https://docs.example) [![Notes](figure.png)](notes.md)')")
    assert page.eval("log.querySelector('a.web-link img.md-img') === figure")
    assert page.eval("Boolean(log.querySelector('.file-open img.md-img'))")
    page.wait_for("[...log.querySelectorAll('img.md-img')].every(img => img.naturalWidth)")
    assert page.eval("[...log.querySelectorAll('img.md-img')].every(img => img.tabIndex < 0 && !img.role)")
    # Observe the default action after delegation, then cancel it so the test never opens a site.
    page.eval("""document.addEventListener('click', event => {
      window.followsLink = !event.defaultPrevented;
      event.preventDefault();
    }, {once: true})""")
    click(page, '#log a.web-link img.md-img')
    assert page.eval("window.followsLink && !dialog.open")
    click(page, '#log .file-open img.md-img')
    page.wait_for("activeFile?.data?.name === 'notes.md'")
    assert not page.eval("dialog.open") and not page.exceptions


@pytest.mark.parametrize('with_document', [False, True])
def test_reply_image_opens_popup_with_keyboard_without_changing_sidebar(preview, launches, with_document):
    page, sid, cwd = preview
    if with_document:
        open_pdf(page)
        page.eval("window.originalPanel = activeFile.panel; "
                  "window.originalFrame = originalPanel.querySelector('iframe')")
    page.eval("window.originalDrawer = view.drawer; window.originalFile = activeFile")
    page.wait_for("Boolean(log.querySelector('img.md-img')?.naturalWidth)")
    page.eval("log.querySelector('img.md-img').focus()")
    e2e._press(page, 'Enter', 13)
    picture_rect(page)
    assert_fitted(page)
    assert page.eval("dialog.open && view.drawer === originalDrawer && activeFile === originalFile")
    assert page.eval("!fileTabs.some(t => t.path === 'figure.png')")
    click(page, '.picture-zoom-in')
    assert picture_rect(page)['width'] > 1
    key(page, 'Escape')
    assert page.eval("document.activeElement === log.querySelector('img.md-img')")
    if with_document:
        assert page.eval("activeFile.panel === originalPanel && originalFrame.isConnected")
    assert not launches and not page.exceptions


@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_document_layout_and_responsive_chrome(preview, launches, theme):
    page, sid, cwd = preview
    page.eval(f"applyTheme({theme!r})")
    page.set_viewport(1440, 960)
    open_pdf(page)
    assert '#toolbar=0&navpanes=0&pagemode=none&view=FitH' in page.eval("document.querySelector('.preview-pdf').src")
    assert page.eval("getComputedStyle(document.querySelector('.drawer-tabs')).display") == 'none'
    assert page.eval("Boolean($('drawer-tools').querySelector('[role=tablist]'))")
    assert str(cwd) not in page.eval("$('drawer-body').textContent")
    # The entire remaining height goes to the document, not a 70vh card with a second outer scrollbar.
    for width in [1440, 390, 320]:
        page.set_viewport(width, 960 if width > 1000 else 700)
        assert page.eval("""(() => {
          const drawer = $('drawer').getBoundingClientRect();
          const frame = document.querySelector('.preview-pdf').getBoundingClientRect();
          return frame.height >= drawer.height - 100 && Math.abs(frame.bottom - drawer.bottom) < 2
            && document.documentElement.scrollWidth <= innerWidth
            && $('drawer-body').scrollHeight <= $('drawer-body').clientHeight + 1;
        })()""")
        if os.environ.get('FREEHAND_PREVIEW_ARTIFACTS'):
            folder = Path(os.environ['FREEHAND_PREVIEW_ARTIFACTS'])
            folder.mkdir(parents=True, exist_ok=True)
            # Native PDF paint completes independently of the surrounding app's DOM.
            page.eval('new Promise(resolve => setTimeout(resolve, 700))')
            shot = page.call('Page.captureScreenshot', {'format': 'png'})
            (folder / f'preview-{theme}-{width}.png').write_bytes(base64.b64decode(shot['data']))
    assert not launches and not page.exceptions


@pytest.mark.parametrize('entry', ['link', 'attachment', 'file-browser', 'context-menu'])
def test_image_file_entry_points_share_popup(preview, launches, entry):
    page, sid, cwd = preview
    if entry == 'link':
        page.eval("log.append(sayNode('[Image file](figure.png)'))")
        click(page, '[data-file="figure.png"]')
    elif entry == 'attachment':
        page.eval('log.append(userNode({text:' + json.dumps(str(cwd / 'figure.png')) + '}))')
        click(page, '.sent-file[data-file$="figure.png"]')
    elif entry == 'file-browser':
        page.eval("freehandWorkbench.open('files')")
        page.wait_for("Boolean(document.querySelector('.file-row .file-name'))")
        page.eval("[...document.querySelectorAll('.file-row .file-name')]"
                  ".find(b => b.textContent === 'figure.png').click()")
    else:
        page.eval("log.querySelector('img.md-img').dispatchEvent(new MouseEvent('contextmenu', "
                  "{bubbles:true, cancelable:true}))")
        menu_item(page, 'Preview image')
    picture_rect(page)
    assert_fitted(page)
    assert page.eval("dialog.open && !fileTabs.some(t => t.path.endsWith('figure.png')) && !activeFile")
    if entry == 'file-browser':
        assert page.eval("Boolean(document.querySelector('.file-row')) "
                         "&& !$('drawer').classList.contains('document-preview')")
    key(page, 'Escape')
    assert not launches and not page.exceptions


def test_image_symlink_with_document_name_uses_server_type(preview, launches):
    page, sid, cwd = preview
    (cwd / 'alias.txt').symlink_to(cwd / 'figure.png')
    open_pdf(page)
    page.eval("log.append(sayNode('[Image alias](alias.txt)'))")
    click(page, '[data-file="alias.txt"]')
    picture_rect(page)
    assert page.eval("dialog.open && activeFile.path === 'report.pdf' && fileTabs.length === 1")
    assert page.eval("new URL(dialog.querySelector('img').src).searchParams.get('path').endsWith('figure.png')")
    key(page, 'Escape')
    assert page.eval("Boolean(document.querySelector('.preview-pdf')) && !document.querySelector('.preview-image')")
    assert not launches and not page.exceptions


def test_desktop_picture_menu_distinguishes_files_from_attachments(client, chrome_page, launches):
    page = chrome_page
    page.call('Page.addScriptToEvaluateOnNewDocument', {'source': "window.freehandDesktop = {platform:'darwin'}"})
    page.set_viewport(1280, 660)
    page, _, cwd = load_preview(client, page)
    page.wait_for("Boolean(log.querySelector('img.md-img')?.naturalWidth)")
    click(page, 'img.md-img')
    picture_rect(page)

    def right_click():
        assert not page.eval("dialog.querySelector('img').dispatchEvent(new MouseEvent('contextmenu', "
                             "{bubbles:true, cancelable:true, clientX:450, clientY:300}))")
        page.wait_for("Boolean(dialog.querySelector('.pop:focus'))")
        return page.eval("[...dialog.querySelectorAll('.pop button')].map(b => b.firstChild.textContent)")

    basic = ['Copy image', 'Save image as…']
    assert right_click() == basic + ['Open in Preview', 'Show in Finder', 'Copy path']
    key(page, 'Escape')
    assert page.eval("dialog.open && !dialog.querySelector('.pop')")
    right_click()
    menu_item(page, 'Show in Finder')
    wait_until(lambda: len(launches) == 1, what='reveal the current picture')
    assert launches[0][0] == ['/usr/bin/open', '-R', str(cwd / 'figure.png')]
    assert page.eval('dialog.open')
    key(page, 'Escape')
    # Use a real attachment large enough to click outside the menu, not the 1px file from the reply.
    attach_images(page, [(640, 400, 'photo.png')])
    # Let the conversation follow the new message before the click helper measures its thumbnail.
    page.eval("add(userNode({text:'Attachment', pics:[view.images[0].url]}))")
    page.eval("log.querySelector('.pics img').decode()")
    click(page, '.pics img')
    picture_rect(page)
    assert right_click() == basic
    page.eval("navigator.clipboard.write = async ([item]) => {"
              "window.copied = (await item.getType('image/png')).size > 0; }")
    click(page, '.picture-menu button')
    page.wait_for("window.copied && !dialog.querySelector('.pop')")
    assert page.eval("dialog.open && dialog.contains(document.activeElement)")
    right_click()
    click(page, '.picture-stage img')
    assert page.eval("dialog.open && !dialog.querySelector('.pop')")
    assert not page.exceptions


def test_copy_web_link_keeps_the_address_and_does_not_open_it(preview):
    page, _, _ = preview
    url = 'https://github.com/example/docs?lang=zh&tab=api#install'
    text = f'Visit [the guide]({url}) or http://localhost:8000.'
    page.eval(f'log.replaceChildren(sayNode({json.dumps(text)}))')
    page.eval("""
        window.links = log.querySelectorAll('a.web-link');
        window.copies = log.querySelectorAll('.web-copy');
        navigator.clipboard.writeText = async text => { window.copied = text; };
        log.addEventListener('click', e => {
          if (e.target.closest('a')) { window.opened = true; e.preventDefault(); }
        });
    """)
    assert page.eval('copies.length') == 2
    assert page.eval("getComputedStyle(copies[0]).pointerEvents") == 'none'
    assert page.eval("links[0].dispatchEvent(new MouseEvent('contextmenu', {bubbles:true, cancelable:true}))")
    x, y = page.eval('((r) => [r.x+r.width/2,r.y+r.height/2])(links[0].getBoundingClientRect())')
    page.call('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    page.wait_for("getComputedStyle(copies[0]).pointerEvents === 'auto'")
    click(page, '#log .web-copy')
    page.wait_for("copies[0].classList.contains('copied')")
    assert page.eval('copied') == url and not page.eval('window.opened')
    assert page.eval("copies[0].getAttribute('aria-label')") == 'Link copied'
    assert page.eval("copies[0].querySelector('.link-confirmation')?.checkVisibility()")
    assert page.eval("copies[0].querySelector('.link-confirmation').dataset.label") == 'Link copied'
    assert page.eval("!log.textContent.includes('Link copied')")
    page.call('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 1, 'y': 1})
    page.wait_for("copies[0].title === 'Copy link address' && getComputedStyle(copies[0]).opacity === '0'")
    page.eval('links[1].focus()')
    key(page, 'Tab')
    assert page.eval('document.activeElement === copies[1]')
    key(page, 'Enter')
    page.wait_for("window.copied === 'http://localhost:8000'")
    assert not page.eval('window.opened')
    page.eval("freehandLanguage('zh')")
    assert page.eval("copies[0].getAttribute('aria-label')") == '复制链接地址'
    page.call('Emulation.setTouchEmulationEnabled', {'enabled': True})
    page.wait_for("getComputedStyle(copies[0]).position === 'static'")
    before = page.eval('links[1].getBoundingClientRect().toJSON()')
    click(page, '#log .web-copy')
    page.wait_for("copies[0].getAttribute('aria-label') === '链接已复制'")
    assert page.eval('links[1].getBoundingClientRect().toJSON()') == before
    assert page.eval("copies[0].querySelector('.link-confirmation').getBoundingClientRect().width > 50")
    click(page, '#log a.web-link')
    assert page.eval('window.opened')


def test_link_copy_stays_reachable_in_a_scrollable_table_header(preview):
    page, _, cwd = preview
    (cwd / 'notes.md').write_text('| [Guide](https://github.com) | Name |\n| --- | --- |\n| A | B |')
    click(page, '#log .file-open[data-file="notes.md"]')
    page.wait_for("Boolean(document.querySelector('#drawer th .web-copy'))")
    page.eval("navigator.clipboard.writeText = async text => { window.copied = text; }; "
              "document.querySelector('#drawer th .web-link').focus()")
    key(page, 'Tab')
    page.wait_for('''(() => {
      const button = document.querySelector('#drawer th .web-copy'), r = button.getBoundingClientRect();
      return button.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
    })()''')
    click(page, '#drawer th .web-copy')
    assert page.eval('window.copied') == 'https://github.com'
    assert page.eval("document.querySelector('#drawer .link-confirmation').getBoundingClientRect().left >= "
                     "document.querySelector('#drawer .table').getBoundingClientRect().left - 1")


def test_empty_file_and_automatic_refresh_keep_generic_native_actions(chrome_page, client, launches):
    sid = client.request('/api/sessions', {})[1]['id']
    folder = client.hub.cwd
    empty = folder / 'empty.txt'
    other = folder / 'other.md'
    empty.write_bytes(b'')
    other.write_text('# Other\n')
    page = chrome_page
    page.navigate(server.address(client.httpd, client.hub))
    page.eval(f'openSession({json.dumps(sid)})')
    page.wait_for('Boolean(view.session)')
    page.eval(f"previewFile({json.dumps(sid)}, 'empty.txt')")
    page.wait_for("activeFile?.data?.text === '' && !activeFile.loading")
    assert page.eval("document.querySelector('.file-preview:not([hidden])').textContent.includes('0 B')")
    assert page.eval("document.querySelector('.file-preview:not([hidden]) code').textContent") == ''
    page.eval("fileAction(view.session, 'empty.txt', 'editor')")
    wait_until(lambda: len(launches) == 1, what='the explicit editor action')
    assert launches[-1][0][-1] == str(empty)

    # A version poll, not the end-of-turn changes event, picks up an edit while the agent is still working.
    page.eval("view.state = {...view.state, busy:true}; window.versionReads = 0; window.realApi = api; "
              "api = (path, body) => { if (path.includes('/file-info?')) versionReads++; return realApi(path, body); }")
    empty.write_text('first version')
    page.wait_for("document.querySelector('.file-preview:not([hidden]) code')?.textContent === 'first version'",
                  timeout=5)
    assert page.eval('versionReads') >= 1
    reads = page.eval('versionReads')
    page.eval('watchFileVersion(true)')
    page.wait_for(f'versionReads > {reads}')
    assert page.eval("document.querySelector('.file-preview:not([hidden]) code').textContent") == 'first version'

    page.eval(f"previewFile({json.dumps(sid)}, 'other.md')")
    page.wait_for("activeFile?.path === 'other.md' && !activeFile.loading")
    page.eval("window.otherPanel = activeFile.panel")
    empty.write_text('second version')
    page.eval("showEvent({type:'changes', files:[{path:'empty.txt', added:1, deleted:1}]})")
    assert page.eval("fileTabs.find(t => t.path === 'empty.txt').stale") is True
    assert page.eval("otherPanel.isConnected && otherPanel === activeFile.panel") is True
    page.eval(f"previewFile({json.dumps(sid)}, 'empty.txt')")
    page.wait_for("document.querySelector('.file-preview:not([hidden]) code')?.textContent === 'second version'")
    assert not page.exceptions


def test_visible_preview_refresh_preserves_source_mode_and_scroll(chrome_page, client):
    sid = client.request('/api/sessions', {})[1]['id']
    path = client.hub.cwd / 'notes.md'
    path.write_text('# First\n\n' + 'line\n' * 200)
    page = chrome_page
    page.navigate(server.address(client.httpd, client.hub))
    page.eval(f'openSession({json.dumps(sid)})')
    page.wait_for('Boolean(view.session)')
    page.eval(f"previewFile({json.dumps(sid)}, 'notes.md')")
    page.wait_for("Boolean(document.querySelector('.preview-markdown'))")
    page.eval("document.querySelector('.preview-mode').click()")
    page.wait_for("Boolean(document.querySelector('.preview-source'))")
    page.eval('activeFile.panel.scrollTop = 240')
    path.write_text('# Second\n\n' + 'changed\n' * 200)
    page.wait_for("document.querySelector('.file-preview:not([hidden]) code')?.textContent.includes('# Second')",
                  timeout=5)
    assert page.eval('activeFile.source') is True
    assert page.eval('activeFile.panel.scrollTop') == 240
    page.eval('closeDrawer()')
    assert page.eval('fileVersionTimer') == 0
    page.eval(f"previewFile({json.dumps(sid)}, 'notes.md')")
    page.wait_for("view.drawer === 'files' && fileVersionTimer !== 0")
    path.write_text('# Third\n')
    page.wait_for("document.querySelector('.file-preview:not([hidden])')?.textContent.includes('# Third')", timeout=5)
    assert not page.exceptions


def test_preview_checks_again_after_returning_to_the_browser(preview):
    page, sid, cwd = preview
    page.eval("previewFile(view.session, 'notes.md')")
    page.wait_for('Boolean(activeFile?.data && fileVersionTimer)')
    page.eval("Object.defineProperty(document, 'hidden', {configurable:true, value:true})")
    page.wait_for('fileVersionTimer === 0', timeout=5)
    (cwd / 'notes.md').write_text('# While away')
    page.eval("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for("activeFile?.data?.text === '# While away' && fileVersionTimer !== 0")
    assert not page.exceptions


@pytest.mark.parametrize('missing', [False, True])
def test_late_file_info_cannot_refresh_a_closed_drawer(preview, missing):
    page, sid, cwd = preview
    page.eval("previewFile(view.session, 'notes.md')")
    page.wait_for('Boolean(activeFile?.data && fileVersionTimer)')
    page.eval("""window.realApi = api; window.oldPanel = activeFile.panel; window.oldRequest = activeFile.request;
        api = (path, body) => path.includes('/file-info?') ? new Promise((resolve, reject) => {
          window.finishInfo = missing => missing ? reject({httpStatus:404}) : resolve({version:{size:999}});
        }) : realApi(path, body); watchFileVersion(true)""")
    page.wait_for('Boolean(window.finishInfo)')
    page.eval(f'closeDrawer(); finishInfo({json.dumps(missing)})')
    assert page.eval('!activeFile.stale && activeFile.panel === oldPanel && activeFile.request === oldRequest '
                     '&& !view.drawer && fileVersionTimer === 0')
    assert not page.exceptions
