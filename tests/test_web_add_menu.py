"""The composer's + menu: files first, and what else can go with a message or be asked beside it."""
import browser_ui
import test_web_timeline as timeline

page = timeline.page
LABELS = "[...document.querySelectorAll('.add-menu .menu-label')].map(e => e.textContent)"


def open_menu(page):
    browser_ui.click(page, "#attach")
    page.wait_for("!!document.querySelector('.add-menu')")


def test_files_come_first_and_open_the_file_picker(page):
    page.eval("freehandLanguage('en'); window.picked = 0; $('file').click = () => { picked += 1; }")
    open_menu(page)
    # a side question needs a conversation to ask about
    assert page.eval(LABELS) == ["Attach images or files", "Additional folders…", "Skills", "MCP servers"]
    assert page.eval("$('attach').getAttribute('aria-expanded')") == "true"
    page.wait_for("document.activeElement === document.querySelector('.add-menu')")
    browser_ui.key(page, "ArrowDown")
    browser_ui.key(page, "Enter")
    page.wait_for("picked === 1 && !document.querySelector('.add-menu')")
    open_menu(page)
    browser_ui.key(page, "Escape")
    page.wait_for("!document.querySelector('.add-menu') && $('attach').getAttribute('aria-expanded') !== 'true'")


def test_a_side_question_opens_its_panel_and_keeps_the_draft(page):
    page.eval("freehandLanguage('en'); view.session = 'example'; "
              "setState({id:'example', model:'fake', project:null, busy:true}); setInput('A draft')")
    open_menu(page)
    assert "Ask a side question" in page.eval(LABELS)
    page.eval("[...document.querySelectorAll('.add-menu button')]"
              ".find(b => b.textContent.includes('Ask a side question')).click()")
    page.wait_for("view.drawer === 'side' && document.activeElement === document.querySelector('.side-ask textarea')")
    assert page.eval("$('input').value") == "A draft"


def test_the_menu_stays_over_the_composer_and_inside_the_window(page):
    for width, height in [(1280, 820), (390, 700)]:
        page.set_viewport(width, height)
        open_menu(page)
        box = page.eval("(() => { const m = document.querySelector('.add-menu').getBoundingClientRect(), "
                        "c = $('composer').getBoundingClientRect(); "
                        "return {left: m.left, right: m.right, top: m.top, over: m.bottom <= c.top, at: c.left}; })()")
        assert box["over"] and box["top"] >= 0 and box["left"] >= 0 and box["right"] <= width, (width, box)
        assert abs(box["left"] - max(box["at"], 8)) < 1, (width, box)
        browser_ui.key(page, "Escape")
        page.wait_for("!document.querySelector('.add-menu')")
