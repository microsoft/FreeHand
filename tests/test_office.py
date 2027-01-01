"""Office previews: what is read from packages written the way Word, Excel and PowerPoint write them."""
from __future__ import annotations

import time
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

import office_files
import test_web_files as files
from freehand import office, server
from freehand.office import docx, numfmt, ooxml, xlsx

client = files.client


def said(blocks):
    """The text of paragraphs, tables and text boxes, in reading order."""
    out = []
    for block in blocks:
        if block['t'] == 'p':
            out.append(''.join(run.get('x', '\t' if run.get('tab') else '') for run in block['runs']))
        elif block['t'] == 'table':
            out += [text for row in block['rows'] for cell in row['cells'] for text in said(cell['blocks'])]
        else:
            out += said(block['blocks'])
    return out


def rewrite(path, changes):
    with ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    parts.update(changes)
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return path


def test_word_keeps_headings_lists_tabs_tables_boxes_pictures_and_safe_links(tmp_path):
    doc = office.preview(office_files.docx(tmp_path / 'Report.DOCX'))
    assert doc['format'] == 'docx' and not doc['partial']
    section, = doc['sections']
    assert section['page']['w'] == pytest.approx(595.3) and section['page']['left'] == 90
    blocks = section['blocks']
    heading = blocks[0]
    # a Chinese edition names the style "1"; the outline level, not the name, is what makes it a heading
    assert heading['h'] == 1 and heading['runs'][0]['css']['fontSize'] == '22pt'
    assert blocks[1]['runs'][0]['css'] == {'fontWeight': '700', 'color': '#c00000', 'fontSize': '14pt',
                                           'fontFamily': '"Calibri"'}
    contents = blocks[2]
    assert contents['tabs'] == [[450.0, 'right', 'dot']] and said([contents]) == ['Introduction\t3']
    assert [b['list']['x'] for b in blocks if 'list' in b] == ['1.', '2.']
    table = next(b for b in blocks if b['t'] == 'table')
    assert table['cols'] == [120.0, 120.0, 120.0]
    tall, wide = table['rows'][0]['cells']
    assert tall['rows'] == 2 and wide['span'] == 2 and said(wide['blocks']) == ['Revenue & growth']
    assert [said(cell['blocks']) for cell in table['rows'][1]['cells']] == [['224000'], ['18%']]
    assert said(table['rows'][2]['cells'][2]['blocks']) == ['<b>not markup</b>']        # text, never markup
    assert said(blocks).count('BOX TEXT') == 1          # the VML fallback repeats every text box
    picture = next(run for b in blocks if b['t'] == 'p' for run in b['runs'] if 'img' in run)
    assert picture == {'img': 'word/media/image1.png', 'w': 72.0, 'h': 36.0, 'alt': 'Company logo'}
    links = [run.get('href') for run in blocks[-1]['runs']]
    assert links == ['https://example.com/report', None]
    assert said(section['header']) == ['Quarterly review']
    assert [run.get('field') or run['x'] for run in section['footer'][0]['runs']] == ['Page ', 'page']


def test_sheet_shows_what_excel_shows_for_formats_formulas_and_hidden_parts(tmp_path):
    book = office.preview(office_files.xlsx(tmp_path / 'book.xlsx'))
    assert [entry['name'] for entry in book['sheets']] == ['Sales', 'Summary & chart'] and book['active'] == 0
    sheet = book['sheet']
    rows = {row['r']: {cell[0]: cell[1:] for cell in row.get('c', [])} for row in sheet['rows']}
    assert [rows[0][c][0] for c in range(3)] == ['Region', 'Revenue', 'Growth']
    assert book['styles'][rows[0][0][1]]['css']['backgroundColor'] == '#1f4e78'
    assert rows[1][1] == ['224,000.00', 5, 'n', {'v': '224000'}] and rows[1][2][0] == '12.5%'
    assert rows[2][0][0] == '東京'                      # without the phonetic guide stored beside it
    assert rows[2][2][0] == 'n/a'                       # text in a percentage cell is still text
    assert [rows[3][c][0] for c in range(3)] == ['12/1/2026', '2026-12-01 08:30:00', '2026年12月1日']
    assert [rows[4][c][0] for c in range(3)] == ['TRUE', '#DIV/0!', '<img src=x onerror=alert(1)>']
    assert rows[5][0] == ['322,000.50', 5, 'n', {'v': '322000.5', 'f': '=SUM(B2:B3)'}]
    assert rows[5][1] == ['=NOW()', 0, 'f', {'f': '=NOW()'}]       # never calculated: no result is made up
    assert sheet['merges'] == [[0, 5, 1, 6]] and sheet['freeze'] == [1, 0]
    assert sheet['hidden'] == [3] and {'r': 7, 'hide': True} in sheet['rows']
    assert sheet['cols'] == {0: 159} and not sheet['partial']


def test_each_sheet_is_read_on_request_and_charts_find_their_numbers(tmp_path):
    path = office_files.xlsx(tmp_path / 'book.xlsx')
    book = office.preview(path, 1)
    assert book['active'] == 1 and book['sheet']['rows'][0]['c'][0][1] == 'Summary total'
    drawing, = book['sheet']['drawings']
    assert drawing['at'][:2] == [1, 3] and drawing['to'][:2] == [14, 9]
    chart = drawing['chart']
    # this chart has no cached values, as when a library wrote the file: they come from the cells it names
    assert chart['kind'] == 'bar' and chart['cats'] == ['East coast', '東京'] and chart['title'] == 'Revenue'
    assert chart['series'][0]['values'] == [224000.0, 98000.5]
    assert chart['axis']['min'] == 0 and chart['axis']['max'] == 250000
    assert office.preview(path, 99)['active'] == 1     # a sheet that is gone leaves the last one, not an error


def test_slides_keep_order_layout_positions_groups_tables_notes_and_hidden_state(tmp_path):
    deck = office.preview(office_files.pptx(tmp_path / 'deck.pptx'))
    assert (deck['w'], deck['h'], deck['count']) == (720.0, 405.0, 4) and not deck['partial']
    first, second, third, last = deck['slides']
    titles = [slide.get('title') for slide in deck['slides']]
    assert titles == ['Quarterly review', '下一步', 'Backup material', None]
    title = first['shapes'][0]
    assert title['title'] and (title['x'], title['y'], title['w']) == (36.0, 21.6, 648.0)      # from the layout
    assert first['bg'] == {'css': '#f2f2f2'} and first['shapes'][-1]['img'] == 'ppt/media/image1.png'
    assert first['notes'] == 'Mention the 18% growth.'
    grouped = second['shapes'][1]
    assert grouped['text']['paras'][0]['runs'][0]['x'] == 'Inside a group'
    assert (grouped['x'], grouped['y']) == (144, 144)                   # moved and scaled by its group
    table = second['shapes'][2]['table']
    assert table['cols'] == [144.0, 144.0] and len(table['rows']) == 2
    assert third['hidden'] and 'hidden' not in first and last['shapes'] == []


@pytest.mark.parametrize('value, code, shown', [
    (1234.5, 'General', '1234.5'), (0.1 + 0.2, 'General', '0.3'), (1e15, 'General', '1E+15'),
    (1234.5, '0', '1235'), (1234567.891, '#,##0.00', '1,234,567.89'), (0.125, '0%', '13%'), (0.125, '0.0%', '12.5%'),
    (12345.678, '0.00E+00', '1.23E+04'), (-1234.5, '#,##0.00_);(#,##0.00)', '(1,234.50)'),
    (0, '_(* #,##0.00_);_(* (#,##0.00);_(* "-"??_);_(@_)', ' -   '), (1234.5, '[$€-407]#,##0.00', '€1,234.50'),
    (46357.35416666666, 'm/d/yyyy', '12/1/2026'), (46357.35416666666, 'yyyy-mm-dd hh:mm:ss', '2026-12-01 08:30:00'),
    (46357, 'yyyy"年"m"月"d"日"', '2026年12月1日'), (46357, 'd-mmm-yy', '1-Dec-26'),
    (46357, 'dddd, mmmm d, yyyy', 'Tuesday, December 1, 2026'), (0.75, 'h:mm AM/PM', '6:00 PM'),
    (1.5, '[h]:mm:ss', '36:00:00'), (46357.5, '[$-409]m/d/yy h:mm AM/PM;@', '12/1/26 12:00 PM'),
    (60, 'm/d/yyyy', '2/29/1900'), (61, 'm/d/yyyy', '3/1/1900'), (2.25, '# ?/?', '2 1/4'),
    (1234567, '0.0,,"M"', '1.2M'), (5551234567, '(000) 000-0000', '(555) 123-4567'),
    (150, '[>100]"big";"small"', 'big'), (0, '0;-0;"zero"', 'zero'), (46357.999999, 'yyyy-mm-dd', '2026-12-01'),
])
def test_numbers_are_shown_the_way_excel_formats_them(value, code, shown):
    assert numfmt.render(value, code)[0] == shown


def test_number_format_colour_text_sections_and_date_detection():
    assert numfmt.render(-5, '#,##0;[Red]-#,##0') == ('-5', '#ff0000')
    assert numfmt.text('abc', '0;0;0;"<"@">"') == '<abc>'
    assert numfmt.is_date('[$-409]d-mmm') and not numfmt.is_date('0.00') and not numfmt.is_date('"d"0')


def test_ordinary_exports_and_long_reports_are_previewed_whole(tmp_path):
    book = office.preview(office_files.xlsx(tmp_path / 'export.xlsx', rows=12000))
    sheet = book['sheet']
    assert len(sheet['rows']) == 12000 and sheet['size'] == [12000, 10] and not sheet['partial']
    assert sheet['rows'][-1]['c'][-1][:2] == [9, '119999']
    doc = office.preview(office_files.docx(tmp_path / 'long.docx', paragraphs=8000))
    assert len(doc['sections'][0]['blocks']) == 8000 and not doc['partial']


def test_a_sheet_over_the_limit_is_cut_and_says_so_without_hiding_the_next_sheet(tmp_path):
    path = office_files.xlsx(tmp_path / 'huge.xlsx', rows=xlsx.ROWS_MAX + 500, columns=3)
    book = office.preview(path)
    assert len(book['sheet']['rows']) == xlsx.ROWS_MAX and book['sheet']['partial']
    assert [entry['name'] for entry in book['sheets']] == ['Sales', 'Summary & chart']
    after = office.preview(path, 1)['sheet']
    assert after['rows'][0]['c'][0][1] == 'Summary total' and not after['partial']


@pytest.mark.parametrize('name', ['file.docx', 'file.xlsx', 'file.pptx'])
@pytest.mark.parametrize('content', [b'', b'not a zip at all', b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\0' * 600, 'cut',
                                     'empty zip'])
def test_damaged_encrypted_and_legacy_files_keep_open_and_download(tmp_path, name, content):
    path = tmp_path / name
    if content == 'cut':
        whole = office_files.build(tmp_path)[('docx', 'xlsx', 'pptx').index(path.suffix[1:])].read_bytes()
        path.write_bytes(whole[:len(whole) // 2])
    elif content == 'empty zip':
        with ZipFile(path, 'w') as archive:
            archive.writestr('readme.txt', 'nothing else')
    else:
        path.write_bytes(content)
    assert office.preview(path) is None
    with pytest.raises(server.ApiError) as refused:
        server.file_preview(path)
    assert refused.value.status == 415 and 'could not be previewed' in refused.value.payload['error']
    kept = refused.value.payload['file']                # the page still offers the original
    assert kept['name'] == name and kept['can_open']


def test_one_bad_cell_does_not_take_the_workbook_with_it(tmp_path):
    path = office_files.xlsx(tmp_path / 'book.xlsx')
    with ZipFile(path) as archive:
        sheet = archive.read('xl/worksheets/sheet1.xml').decode()
    bad = '<row r="9"><c r="A9" t="s"><v>999</v></c><c r="B9" s="77"><v>5</v></c><c r="C9" s="4"><v>x</v></c></row>'
    rewrite(path, {'xl/worksheets/sheet1.xml': sheet.replace('</sheetData>', bad + '</sheetData>')})
    rows = {row['r']: row for row in office.preview(path)['sheet']['rows']}
    assert rows[1]['c'][0][1] == 'East coast'
    assert [cell[:2] for cell in rows[8]['c']] == [[1, '5'], [2, 'x']]


def test_hostile_packages_end_early_instead_of_exhausting_memory_or_time(tmp_path):
    path = office_files.docx(tmp_path / 'bomb.docx')
    runs = '<w:r><w:t>a</w:t></w:r>' * (ooxml.BLOCK_NODES_MAX // 2 + 10)
    body = f'<w:document xmlns:w="{office_files.W}"><w:body><w:p>{runs}</w:p><w:p><w:r><w:t>after</w:t></w:r></w:p>'
    rewrite(path, {'word/document.xml': body + '</w:body></w:document>'})
    started = time.monotonic()
    doc = office.preview(path)
    assert time.monotonic() - started < ooxml.SECONDS + 4
    assert doc is None or doc['partial']
    laughs = ('<?xml version="1.0"?><!DOCTYPE w [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>'
              f'<w:document xmlns:w="{office_files.W}"><w:body><w:p><w:r><w:t>&b;</w:t></w:r></w:p></w:body>'
              '</w:document>')
    rewrite(path, {'word/document.xml': laughs})
    doc = office.preview(path)
    assert doc is None or 'aaaa' not in str(doc)


def test_only_pictures_inside_the_package_are_served(tmp_path):
    path = office_files.docx(tmp_path / 'doc.docx')
    body, kind = office.media(path, 'word/media/image1.png')
    assert kind == 'image/png' and body == office_files.png()
    outside = ('word/document.xml', '../doc.docx', 'word/media/../document.xml', 'word/media/none.png', '',
               '/etc/hosts')
    for part in outside:
        with pytest.raises(office.Unreadable):
            office.media(path, part)


def test_preview_and_picture_routes_need_the_session_and_never_run_document_content(client):
    sid = client.request('/api/sessions', {})[1]['id']
    office_files.build(client.hub.cwd)
    at = f'/api/sessions/{sid}'
    code, data = client.request(at + '/file-preview?path=workbook.xlsx&sheet=1')
    assert code == 200 and data['kind'] == 'office' and data['document']['active'] == 1 and data['can_open']
    assert client.request(at + '/file-preview?path=workbook.xlsx&sheet=x')[1]['document']['active'] == 0
    assert client.request(at + '/file-preview?path=slides.pptx')[1]['document']['count'] == 4
    picture = at + '/office-media?path=document.docx&part=' + quote('word/media/image1.png')
    headers, body = client.raw(picture)
    assert body == office_files.png() and headers['Content-Type'] == 'image/png'
    assert headers['X-Content-Type-Options'] == 'nosniff' and 'sandbox' in headers['Content-Security-Policy']
    assert client.request(picture, token=False)[0] == 403
    assert client.request(at + '/office-media?path=document.docx&part=word/document.xml')[0] == 404
    (client.hub.cwd / 'notes.txt').write_text('plain')
    assert client.request(at + '/office-media?path=notes.txt&part=word/media/image1.png')[0] == 404


def test_a_text_box_that_gives_no_position_still_shows_its_words(tmp_path):
    p, a, r = (f'http://schemas.openxmlformats.org/{name}' for name in (
        'presentationml/2006/main', 'drawingml/2006/main', 'officeDocument/2006/relationships'))
    box = ('<p:sp><p:nvSpPr><p:cNvPr id="{0}" name="T"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr><p:spPr/>'
           '<p:txBody><a:bodyPr/><a:p><a:r><a:t>{1}</a:t></a:r></a:p></p:txBody></p:sp>')
    path = office_files.package(tmp_path / 'loose.pptx', 'ppt/presentation.xml', {
        'ppt/presentation.xml': f'<p:presentation xmlns:p="{p}" xmlns:r="{r}"><p:sldIdLst><p:sldId id="256" '
                                'r:id="rId1"/></p:sldIdLst><p:sldSz cx="9144000" cy="6858000"/></p:presentation>',
        'ppt/_rels/presentation.xml.rels': office_files.rels(('rId1', 'slide', 'slides/slide1.xml')),
        'ppt/slides/slide1.xml': f'<p:sld xmlns:p="{p}" xmlns:a="{a}"><p:cSld><p:spTree>{box.format(2, "First")}'
                                 f'{box.format(3, "Second")}{box.format(4, "")}</p:spTree></p:cSld></p:sld>',
    })
    shapes = office.preview(path)['slides'][0]['shapes']
    assert [shape['text']['paras'][0]['runs'][0]['x'] for shape in shapes] == ['First', 'Second']
    assert 0 < shapes[0]['y'] < shapes[1]['y'] < 540 and shapes[0]['x'] + shapes[0]['w'] < 720


def test_a_page_break_inside_a_paragraph_sends_the_rest_of_it_to_the_next_page(tmp_path):
    cut = '<w:r><w:br w:type="page"/></w:r>'
    numbered = '<w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr><w:spacing w:after="200"/></w:pPr>'
    body = (office_files.para('Report')
            + f'<w:p>{numbered}<w:r><w:t>First page</w:t></w:r>{cut}<w:r><w:t>Second page</w:t></w:r></w:p>'
            + f'<w:p>{cut}<w:r><w:t>Third page</w:t></w:r></w:p>'
            + f'<w:p><w:r><w:t>Still third</w:t></w:r>{cut}</w:p>' + office_files.para('Fourth page'))
    blocks = office.preview(office_files.docx(tmp_path / 'break.docx', body=body))['sections'][0]['blocks']
    assert said(blocks) == ['Report', 'First page', 'Second page', 'Third page', 'Still third', 'Fourth page']
    assert [bool(block.get('break')) for block in blocks] == [False, False, True, True, False, False]
    first, second = blocks[1:3]
    # the label and the space below belong to the paragraph once, not to each half of it
    assert 'list' in first and 'list' not in second
    assert 'marginBottom' not in first['css'] and second['css']['marginBottom'] == '10pt'
    # a break that ends a paragraph turns the page after it, and adds no empty paragraph
    assert blocks[4]['runs'][-1] == {'page': True}
    # one paragraph cannot become more pages than a whole document may have blocks
    many = f'<w:p>{(cut + "<w:r><w:t>a</w:t></w:r>") * (docx.BLOCKS_MAX + 50)}</w:p>'
    doc = office.preview(office_files.docx(tmp_path / 'many.docx', body=many + office_files.para('after')))
    assert doc['partial'] and len(doc['sections'][0]['blocks']) <= docx.BLOCKS_MAX + 1
