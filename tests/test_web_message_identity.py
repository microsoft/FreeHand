"""User and AI messages remain distinct without adding speaker labels to copied content."""
from __future__ import annotations

import json

import pytest

from browser_ui import click, review_screenshots
import test_web_timeline as timeline

page = timeline.page


def conversation(page):
    page.eval("drawHistory(" + json.dumps([
        {"type": "user", "n": 0, "text": "Can you help me improve this project?"},
        {"type": "assistant", "text": "Absolutely. We can improve the layout, navigation, and accessibility."},
        {"type": "turn_end", "status": "done", "at": 1732500060},
        {"type": "user", "n": 1, "text": "Make it neumorphic, with clear speaker labels."},
        {"type": "assistant", "text": "Your messages now appear in **green-tinted bubbles on the right**.\n\n"
                                       "My responses stay on the left, with a **Freehand · AI** label."},
        {"type": "turn_end", "status": "done", "at": 1732500120},
    ]) + ")")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_speaker_labels_alignment_and_surfaces(page, theme):
    page.eval(f"applyTheme({json.dumps(theme)})")
    conversation(page)
    assert page.eval("[...log.querySelectorAll('.you')].every(n => n.dataset.speaker === 'You' "
                     "&& n.getAttribute('aria-label') === 'Your message' && n.getAttribute('role') === 'group')")
    assert page.eval("[...log.querySelectorAll('.say')].every(n => n.dataset.speaker === 'Freehand · AI' "
                     "&& n.getAttribute('aria-label') === 'Freehand response')")
    for width, height in [(1440, 900), (390, 740), (320, 620)]:
        page.set_viewport(width, height)
        assert page.eval("(() => {const user = log.querySelector('.you'), ai = log.querySelector('.say'); "
                         "const a = user.getBoundingClientRect(), b = ai.getBoundingClientRect(); "
                         "return a.left > b.left && Math.abs(a.right - b.right) < 2 && "
                         "getComputedStyle(user).backgroundColor !== getComputedStyle(ai).backgroundColor})()")
        assert page.eval("getComputedStyle(log.querySelector('.you'), '::before').content") == '"You"'
        assert page.eval("getComputedStyle(log.querySelector('.say'), '::before').content") == '"Freehand · AI"'
        assert page.eval("document.documentElement.scrollWidth <= innerWidth")
        review_screenshots(page, f"message-speakers-{width}")


def test_speaker_labels_do_not_change_message_copy_or_history_text(page):
    conversation(page)
    page.eval("window.copiedText = ''; Object.defineProperty(navigator, 'clipboard', "
              "{configurable:true, value:{writeText: async t => {window.copiedText=t}}})")
    assert page.eval("log.querySelector('.you').textContent") == "Can you help me improve this project?"
    assert page.eval("log.querySelector('.say').textContent").startswith("Absolutely.")
    click(page, ".you .acts .act")
    page.wait_for("copiedText === 'Can you help me improve this project?'")
    click(page, '.say .foot [aria-label="Copy"]')
    page.wait_for("copiedText === 'Absolutely. We can improve the layout, navigation, and accessibility.'")


def test_streamed_replies_get_same_identity_as_replayed_replies(page):
    page.eval("drawHistory([]); show({type:'text', delta:'Streaming reply'}); show({type:'block_end'})")
    page.wait_for("log.querySelector('.say')?.textContent.includes('Streaming reply')")
    assert page.eval("log.querySelector('.say').dataset.speaker") == "Freehand · AI"
    assert page.eval("log.querySelector('.say').getAttribute('aria-label')") == "Freehand response"
    assert page.eval("log.querySelector('.say').dataset.raw") == "Streaming reply"


def test_attachment_and_queued_message_labels_do_not_hide_content(page):
    page.eval("drawHistory([{type:'user',text:'Please review this image',queued:true, "
              "pics:['data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7']}])")
    assert page.eval("log.querySelector('.you').dataset.speaker") == "You"
    assert page.eval("log.querySelector('.you .tag').textContent") == "Sent while the model worked"
    assert page.eval("log.querySelector('.you > .text').textContent") == "Please review this image"
    assert page.eval("Boolean(log.querySelector('.you .pics img'))")
    assert page.eval("getComputedStyle(log.querySelector('.you')).boxShadow") == "none"


def test_long_messages_and_code_stay_inside_reading_column(page):
    page.set_viewport(320, 620)
    page.eval("drawHistory(" + json.dumps([
        {"type": "user", "text": "x" * 2000},
        {"type": "assistant", "text": "```python\n" + "print('example') " * 80 + "\n```"},
    ]) + ")")
    assert page.eval("document.documentElement.scrollWidth <= innerWidth")
    assert page.eval("log.querySelector('.say').getBoundingClientRect().right <= innerWidth")
    assert page.eval("log.querySelector('pre').scrollWidth > log.querySelector('pre').clientWidth")


def test_plain_user_message_has_only_one_bubble_surface(page):
    conversation(page)
    assert page.eval("""[...log.querySelectorAll('.you:not(.has-attachments) > .text')].every(text => {
        const css = getComputedStyle(text);
        return css.backgroundColor === 'rgba(0, 0, 0, 0)' && css.boxShadow === 'none'
          && css.padding === '0px' && css.maxWidth === '100%';
    })""")
