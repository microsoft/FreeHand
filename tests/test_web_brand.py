"""The larger sidebar wordmark leaves room for its toggle at every supported sidebar size."""
from __future__ import annotations

import json

import pytest

from browser_ui import click
import test_web_timeline as timeline

page = timeline.page


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_sidebar_wordmark_is_larger_without_covering_toggle(page, theme):
    page.eval(f"applyTheme({json.dumps(theme)})")
    for width in [1440, 390]:
        page.set_viewport(width, 800)
        if width < 600:
            page.eval("$('app').classList.add('nav'); drawSideButtons()")
        assert page.eval("(() => { const logo = [...document.querySelectorAll('#side .logo img')]"
                         ".find(i => i.checkVisibility()); const r = logo.getBoundingClientRect(), "
                         "b = $('hide-side').getBoundingClientRect(); "
                         "return r.height === 40 && r.width > 130 && r.right + 8 <= b.left && "
                         "r.left >= 0 && b.right <= $('side').getBoundingClientRect().right; })()")
        assert page.eval("document.documentElement.scrollWidth <= innerWidth")
    click(page, "#hide-side")
    assert page.eval("!$('app').classList.contains('nav')")


def test_larger_wordmark_fits_resized_sidebar(page):
    page.eval("$('app').style.setProperty('--sidebar-width', '210px')")
    assert page.eval("(() => { const logo = [...document.querySelectorAll('#side .logo img')]"
                     ".find(i => i.checkVisibility()).getBoundingClientRect(); "
                     "return logo.right + 8 <= $('hide-side').getBoundingClientRect().left && "
                     "document.querySelector('.brand').scrollWidth <= "
                     "document.querySelector('.brand').clientWidth; })()")
