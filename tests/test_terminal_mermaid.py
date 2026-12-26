"""Local previews supplement, never replace, the fenced source in a reply."""
from __future__ import annotations

import io

import pytest
from rich.console import Console

from freehand import ui


def display(text, width=80):
    out = io.StringIO()
    renderer = ui.Renderer(Console(file=out, width=width, force_terminal=False, highlight=False))
    for i in range(0, len(text), 5):
        renderer.write(text[i:i + 5], 'text')
    renderer.close_line()
    return out.getvalue()


def test_complete_mermaid_fence_keeps_source_and_adds_one_preview():
    source = 'flowchart LR\nA[Read] --> B[Parse]\nB --> C[Save]'
    text = 'Pipeline:\n```mermaid\n' + source + '\n```\nDone.'
    shown = display(text)
    preview = '[Read] → [Parse] → [Save]'
    assert shown.count(preview) == 1
    assert shown.index('A[Read] --> B[Parse]') < shown.index(preview) < shown.index('Done.')
    assert ui.code_blocks(text) == [('mermaid', source)]
    assert preview not in display(text, width=22)
    assert preview not in display(text.split('C[Save]')[0] + 'C[Save]')
    assert preview not in display(text.replace('mermaid', 'text'))


def test_sequence_directions_follow_the_participants_not_the_line_number():
    shown = display('~~~mermaid\nsequenceDiagram\nApp->>DB: Read\nApp->>DB: Next\nDB-->>App: Row\n~~~')
    assert 'App ──▶ DB  Read' in shown and 'App ──▶ DB  Next' in shown and 'App ◀┄┄ DB  Row' in shown


@pytest.mark.parametrize('source', [
    'flowchart LR\nA --> B\nA --> C', 'graph LR\nA --> B --> A', 'graph LR\nA -->|skip| C',
    'flowchart LR\nA --> B\nclick B "https://example.org"', 'graph LR\nA --> B\nC --> D',
    'sequenceDiagram\nA->>B: Table\trow',
    'sequenceDiagram\nA->>B: Ping\nC->>B: Pong', 'sequenceDiagram\nA->>B: Ping\nNote right of B: hold',
    'graph LR\nA --> B[' + 'x' * 2100 + ']', 'graph LR\nA[你好] --> B[你好]',
])
def test_no_partial_or_wrapped_preview(source):
    assert ui.diagram_preview(source, 12) == ''
    if '你好' not in source:
        assert ui.diagram_preview(source, 3000) == ''


def test_vertical_and_wide_labels_fit_the_terminal():
    assert ui.diagram_preview('graph TD\nA --> B', 20) == '  [A]\n↓ [B]'
    assert ui.diagram_preview('graph LR\nA[你好] --> B[你好]', 15) == '[你好] → [你好]'
