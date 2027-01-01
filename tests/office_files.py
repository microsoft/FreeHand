"""Word, Excel and PowerPoint files written the way the applications write them, for the preview tests.

Every part uses the real namespaces and relationship types, because a reader that only works on simplified XML says
nothing about real files. The content is chosen to catch the mistakes a preview makes: localized style ids, a text box
stored twice, dates stored as numbers, a second worksheet, slides listed in a different order than their file names.
"""
from __future__ import annotations

import struct
import zlib
from zipfile import ZIP_DEFLATED, ZipFile

REL = 'http://schemas.openxmlformats.org/package/2006/relationships'
DOC = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
S = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
C = 'http://schemas.openxmlformats.org/drawingml/2006/chart'
MC = 'http://schemas.openxmlformats.org/markup-compatibility/2006'
WP = 'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing'
WPS = 'http://schemas.microsoft.com/office/word/2010/wordprocessingShape'
PIC = 'http://schemas.openxmlformats.org/drawingml/2006/picture'
XDR = 'http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing'
HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def png(color=(31, 78, 120)):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    row = b'\x00' + bytes(color) * 4
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 4, 4, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(row * 4)) + chunk(b'IEND', b''))


def rels(*items):
    """(id, type, target) or (id, type, target, 'External')."""
    body = ''.join(f'<Relationship Id="{i[0]}" Type="{DOC}/{i[1]}" Target="{i[2]}"'
                   + (' TargetMode="External"' if len(i) > 3 else '') + '/>' for i in items)
    return f'<Relationships xmlns="{REL}">{body}</Relationships>'


def package(path, entry, parts):
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml',
                         f'{HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
                         'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                         '<Default Extension="png" ContentType="image/png"/></Types>')
        archive.writestr('_rels/.rels', rels(('rId1', 'officeDocument', entry)))
        for name, body in parts.items():
            archive.writestr(name, body if isinstance(body, bytes) else HEAD + body)
    return path


# ---- Word ------------------------------------------------------------------------------------------------------------
def para(text='', style=None, props='', run=''):
    style = f'<w:pStyle w:val="{style}"/>' if style else ''
    head = f'<w:pPr>{style}{props}</w:pPr>' if style or props else ''
    return f'<w:p>{head}<w:r>{run and f"<w:rPr>{run}</w:rPr>"}<w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def cell(text, props=''):
    return f'<w:tc><w:tcPr><w:tcW w:w="2400" w:type="dxa"/>{props}</w:tcPr>{para(text)}</w:tc>'


def docx(path, paragraphs=0, body=''):
    """With ``paragraphs``, a long plain document instead: the size a real report reaches. ``body`` replaces it."""
    given = body
    box = ('<w:p><w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:anchor><wp:extent cx="1828800" '
           'cy="457200"/><a:graphic><a:graphicData uri="x"><wps:wsp><wps:txbx><w:txbxContent>'
           f'{para("BOX TEXT")}</w:txbxContent></wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:anchor>'
           '</w:drawing></mc:Choice><mc:Fallback><w:pict><v:shape><v:textbox><w:txbxContent>'
           f'{para("BOX TEXT")}</w:txbxContent></v:textbox></v:shape></w:pict></mc:Fallback>'
           '</mc:AlternateContent></w:r></w:p>')
    picture = ('<w:p><w:r><w:drawing><wp:inline><wp:extent cx="914400" cy="457200"/><wp:docPr id="1" name="Logo" '
               f'descr="Company logo"/><a:graphic><a:graphicData uri="{PIC}"><pic:pic><pic:blipFill>'
               '<a:blip r:embed="rId5"/></pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline>'
               '</w:drawing></w:r></w:p>')
    links = ('<w:p><w:hyperlink r:id="rId6"><w:r><w:t>Safe link</w:t></w:r></w:hyperlink>'
             '<w:hyperlink r:id="rId7"><w:r><w:t>Script link</w:t></w:r></w:hyperlink></w:p>')
    numbered = '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
    table = ('<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/><w:tblBorders><w:top w:val="single" w:sz="4" '
             'w:color="000000"/></w:tblBorders></w:tblPr><w:tblGrid><w:gridCol w:w="2400"/><w:gridCol w:w="2400"/>'
             '<w:gridCol w:w="2400"/></w:tblGrid>'
             f'<w:tr>{cell("Region", "<w:vMerge w:val=&quot;restart&quot;/>".replace("&quot;", chr(34)))}'
             f'{cell("Revenue &amp; growth", "<w:gridSpan w:val=&quot;2&quot;/>".replace("&quot;", chr(34)))}</w:tr>'
             f'<w:tr>{cell("", "<w:vMerge/>")}{cell("224000")}{cell("18%")}</w:tr>'
             f'<w:tr>{cell("East")}{cell("98000")}{cell("&lt;b&gt;not markup&lt;/b&gt;")}</w:tr></w:tbl>')
    body = (para('季度销售回顾', style='1')
            + para('Revenue grew 18% year over year.', run='<w:b/><w:color w:val="C00000"/><w:sz w:val="28"/>')
            + '<w:p><w:pPr><w:tabs><w:tab w:val="right" w:leader="dot" w:pos="9000"/></w:tabs></w:pPr>'
              '<w:r><w:t>Introduction</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>3</w:t></w:r></w:p>'
            + para('First step', props=numbered) + para('Second step', props=numbered)
            + table + box + picture + links)
    if paragraphs:
        body = ''.join(para(f'Paragraph {n} of a long report with enough words to wrap on the page.',
                            run='<w:i/>') for n in range(paragraphs))
    body = given or body
    document = (f'<w:document xmlns:w="{W}" xmlns:r="{DOC}" xmlns:mc="{MC}" xmlns:wp="{WP}" xmlns:wps="{WPS}" '
                f'xmlns:a="{A}" xmlns:pic="{PIC}" xmlns:v="urn:schemas-microsoft-com:vml"><w:body>{body}'
                '<w:sectPr><w:headerReference w:type="default" r:id="rId3"/><w:footerReference w:type="default" '
                'r:id="rId4"/><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1800" w:bottom="1440" '
                'w:left="1800" w:header="720" w:footer="720"/></w:sectPr></w:body></w:document>')
    styles = (f'<w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri"/>'
              '<w:sz w:val="22"/></w:rPr></w:rPrDefault></w:docDefaults>'
              # Chinese Word names the style "heading 1" but gives it the id "1"
              '<w:style w:type="paragraph" w:styleId="1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/>'
              '</w:pPr><w:rPr><w:b/><w:sz w:val="44"/></w:rPr></w:style></w:styles>')
    numbering = (f'<w:numbering xmlns:w="{W}"><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:start w:val="1"/>'
                 '<w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl></w:abstractNum>'
                 '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>')
    header = f'<w:hdr xmlns:w="{W}">{para("Quarterly review")}</w:hdr>'
    footer = (f'<w:ftr xmlns:w="{W}"><w:p><w:r><w:t xml:space="preserve">Page </w:t></w:r><w:r><w:fldChar '
              'w:fldCharType="begin"/></w:r><w:r><w:instrText> PAGE </w:instrText></w:r><w:r><w:fldChar '
              'w:fldCharType="end"/></w:r></w:p></w:ftr>')
    return package(path, 'word/document.xml', {
        'word/document.xml': document, 'word/styles.xml': styles, 'word/numbering.xml': numbering,
        'word/header1.xml': header, 'word/footer1.xml': footer, 'word/media/image1.png': png(),
        'word/_rels/document.xml.rels': rels(
            ('rId1', 'styles', 'styles.xml'), ('rId2', 'numbering', 'numbering.xml'),
            ('rId3', 'header', 'header1.xml'), ('rId4', 'footer', 'footer1.xml'), ('rId5', 'image', 'media/image1.png'),
            ('rId6', 'hyperlink', 'https://example.com/report', 'External'),
            ('rId7', 'hyperlink', 'javascript:alert(1)', 'External'))})


# ---- Excel -----------------------------------------------------------------------------------------------------------
def column(index):
    name = ''
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def xlsx(path, rows=0, columns=10, chart_row=1):
    """With ``rows``, one plain sheet of numbers that large instead: an ordinary export, not an attack.

    ``chart_row`` is where the second sheet's chart starts, which can be far below that sheet's only row of cells.
    """
    styles = (f'<styleSheet xmlns="{S}"><numFmts count="3"><numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd\\ '
              'hh:mm:ss"/><numFmt numFmtId="165" formatCode="0.0%"/><numFmt numFmtId="166" '
              'formatCode="yyyy&quot;年&quot;m&quot;月&quot;d&quot;日&quot;"/></numFmts>'
              '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/>'
              '<color rgb="FFFFFFFF"/><name val="Calibri"/></font></fonts>'
              '<fills count="3"><fill><patternFill patternType="none"/></fill><fill>'
              '<patternFill patternType="gray125"/>'
              '</fill><fill><patternFill patternType="solid"><fgColor rgb="FF1F4E78"/></patternFill></fill></fills>'
              '<borders count="1"><border><left/><right/><top/><bottom/></border></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="7"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
              '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" applyFont="1" applyFill="1"/>'
              '<xf numFmtId="14" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>'
              '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>'
              '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>'
              '<xf numFmtId="4" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>'
              '<xf numFmtId="166" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/></cellXfs></styleSheet>')
    strings = (f'<sst xmlns="{S}" count="5" uniqueCount="5"><si><t>Region</t></si><si><t>Revenue</t></si>'
               '<si><r><t>East</t></r><r><rPr><b/></rPr><t> coast</t></r></si>'
               # the reading of Japanese text is stored beside it and is not part of the cell
               '<si><t>東京</t><rPh sb="0" eb="2"><t>トウキョウ</t></rPh></si><si><t>Growth</t></si></sst>')
    sales = (f'<worksheet xmlns="{S}" xmlns:r="{DOC}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" '
             'topLeftCell="A2" state="frozen"/></sheetView></sheetViews><cols><col min="1" max="1" width="22" '
             'customWidth="1"/><col min="4" max="4" width="9" hidden="1"/></cols><sheetData>'
             '<row r="1"><c r="A1" s="1" t="s"><v>0</v></c><c r="B1" s="1" t="s"><v>1</v></c><c r="C1" s="1" t="s">'
             '<v>4</v></c><c r="F1" t="s"><v>0</v></c></row>'
             '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" s="5"><v>224000</v></c><c r="C2" s="4"><v>0.125</v></c>'
             '<c r="D2"><v>7</v></c></row>'
             '<row r="3"><c r="A3" t="s"><v>3</v></c><c r="B3" s="5"><v>98000.5</v></c><c r="C3" s="4" t="str">'
             '<v>n/a</v></c></row>'
             '<row r="4"><c r="A4" s="2"><v>46357</v></c><c r="B4" s="3"><v>46357.354166666664</v></c>'
             '<c r="C4" s="6"><v>46357</v></c></row>'
             '<row r="5"><c r="A5" t="b"><v>1</v></c><c r="B5" t="e"><v>#DIV/0!</v></c><c r="C5" t="inlineStr"><is>'
             '<t>&lt;img src=x onerror=alert(1)&gt;</t></is></c></row>'
             '<row r="6"><c r="A6" s="5"><f>SUM(B2:B3)</f><v>322000.5</v></c><c r="B6"><f>NOW()</f></c>'
             # a workbook written by a broken exporter: the string and the style do not exist
             '<c r="C6" t="s"><v>99</v></c><c r="D6" s="42"><v>5</v></c></row>'
             '<row r="8" hidden="1"><c r="A8"><v>1</v></c></row>'
             '</sheetData><mergeCells count="1"><mergeCell ref="F1:G2"/></mergeCells></worksheet>')
    summary = (f'<worksheet xmlns="{S}" xmlns:r="{DOC}"><sheetData><row r="1"><c r="A1" t="inlineStr"><is>'
               '<t>Summary total</t></is></c><c r="B1"><v>322000.5</v></c></row></sheetData>'
               '<drawing r:id="rId1"/></worksheet>')
    hidden = f'<worksheet xmlns="{S}"><sheetData><row r="1"><c r="A1"><v>1</v></c></row></sheetData></worksheet>'
    if rows:
        sales = (f'<worksheet xmlns="{S}"><sheetData>' + ''.join(
            f'<row r="{r + 1}">' + ''.join(f'<c r="{column(c)}{r + 1}"><v>{r * columns + c}</v></c>'
                                           for c in range(columns)) + '</row>' for r in range(rows))
                 + '</sheetData></worksheet>')
    # Excel writes the cached numbers with a chart; other writers leave only the cell references
    chart = (f'<c:chartSpace xmlns:c="{C}" xmlns:a="{A}"><c:chart><c:plotArea><c:barChart><c:barDir val="col"/>'
             '<c:grouping val="clustered"/><c:ser><c:idx val="0"/><c:order val="0"/><c:tx><c:strRef>'
             '<c:f>Sales!$B$1</c:f></c:strRef></c:tx><c:cat><c:strRef><c:f>Sales!$A$2:$A$3</c:f></c:strRef></c:cat>'
             '<c:val><c:numRef><c:f>Sales!$B$2:$B$3</c:f></c:numRef></c:val></c:ser></c:barChart>'
             '<c:catAx><c:axId val="1"/></c:catAx><c:valAx><c:axId val="2"/></c:valAx></c:plotArea></c:chart>'
             '</c:chartSpace>')
    drawing = (f'<xdr:wsDr xmlns:xdr="{XDR}" xmlns:a="{A}" xmlns:c="{C}" xmlns:r="{DOC}"><xdr:twoCellAnchor>'
               f'<xdr:from><xdr:col>3</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>{chart_row}</xdr:row>'
               '<xdr:rowOff>0</xdr:rowOff></xdr:from><xdr:to><xdr:col>9</xdr:col><xdr:colOff>0</xdr:colOff>'
               f'<xdr:row>{chart_row + 13}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to><xdr:graphicFrame>'
               '<xdr:nvGraphicFramePr><xdr:cNvPr id="2" name="Chart 1"/>'
               '<xdr:cNvGraphicFramePr/></xdr:nvGraphicFramePr><xdr:xfrm/><a:graphic><a:graphicData '
               f'uri="{C}"><c:chart r:id="rId1"/></a:graphicData></a:graphic></xdr:graphicFrame><xdr:clientData/>'
               '</xdr:twoCellAnchor></xdr:wsDr>')
    workbook = (f'<workbook xmlns="{S}" xmlns:r="{DOC}"><sheets><sheet name="Sales" sheetId="1" r:id="rId1"/>'
                '<sheet name="Hidden" sheetId="3" state="hidden" r:id="rId3"/>'
                '<sheet name="Summary &amp; chart" sheetId="2" r:id="rId2"/></sheets></workbook>')
    return package(path, 'xl/workbook.xml', {
        'xl/workbook.xml': workbook, 'xl/styles.xml': styles, 'xl/sharedStrings.xml': strings,
        'xl/worksheets/sheet1.xml': sales, 'xl/worksheets/sheet2.xml': summary, 'xl/worksheets/sheet3.xml': hidden,
        'xl/drawings/drawing1.xml': drawing, 'xl/charts/chart1.xml': chart,
        'xl/_rels/workbook.xml.rels': rels(
            ('rId1', 'worksheet', 'worksheets/sheet1.xml'), ('rId2', 'worksheet', 'worksheets/sheet2.xml'),
            ('rId3', 'worksheet', 'worksheets/sheet3.xml'), ('rId4', 'styles', 'styles.xml'),
            ('rId5', 'sharedStrings', 'sharedStrings.xml')),
        'xl/worksheets/_rels/sheet2.xml.rels': rels(('rId1', 'drawing', '../drawings/drawing1.xml')),
        'xl/drawings/_rels/drawing1.xml.rels': rels(('rId1', 'chart', '../charts/chart1.xml'))})


# ---- PowerPoint ------------------------------------------------------------------------------------------------------
def shape(ident, text, frame='', placeholder='', size=''):
    if frame:
        frame = f'<a:xfrm><a:off x="{frame[0]}" y="{frame[1]}"/><a:ext cx="{frame[2]}" cy="{frame[3]}"/></a:xfrm>'
    run = f'<a:rPr lang="en-US"{size and f" sz={chr(34)}{size}{chr(34)}"}/>'
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{ident}" name="Shape {ident}"/><p:cNvSpPr/><p:nvPr>'
            f'{placeholder and f"<p:ph type={chr(34)}{placeholder}{chr(34)}/>"}</p:nvPr></p:nvSpPr><p:spPr>{frame}'
            f'</p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r>{run}<a:t>{text}</a:t></a:r></a:p></p:txBody>'
            '</p:sp>')


def tree(shapes, attrs=''):
    return (f'<p:sld xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{DOC}"{attrs}><p:cSld><p:spTree><p:nvGrpSpPr>'
            '<p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
            f'{shapes}</p:spTree></p:cSld></p:sld>')


def pptx(path):
    group = ('<p:grpSp><p:nvGrpSpPr><p:cNvPr id="9" name="Group"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr>'
             '<a:xfrm><a:off x="914400" y="1828800"/><a:ext cx="3657600" cy="914400"/><a:chOff x="0" y="0"/>'
             '<a:chExt cx="7315200" cy="1828800"/></a:xfrm></p:grpSpPr>'
             f'{shape(10, "Inside a group", (1828800, 0, 3657600, 914400))}</p:grpSp>')
    table = ('<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="11" name="Table"/><p:cNvGraphicFramePr/><p:nvPr/>'
             '</p:nvGraphicFramePr><p:xfrm><a:off x="914400" y="3657600"/><a:ext cx="3657600" cy="731520"/></p:xfrm>'
             '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl>'
             '<a:tblGrid><a:gridCol w="1828800"/><a:gridCol w="1828800"/></a:tblGrid>'
             '<a:tr h="365760"><a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:t>Quarter</a:t></a:r></a:p></a:txBody></a:tc>'
             '<a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:t>Revenue</a:t></a:r></a:p></a:txBody></a:tc></a:tr>'
             '<a:tr h="365760"><a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:t>Q4</a:t></a:r></a:p></a:txBody></a:tc>'
             '<a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:t>224000</a:t></a:r></a:p></a:txBody></a:tc></a:tr>'
             '</a:tbl></a:graphicData></a:graphic></p:graphicFrame>')
    picture = ('<p:pic><p:nvPicPr><p:cNvPr id="12" name="Logo" descr="Company logo"/><p:cNvPicPr/><p:nvPr/>'
               '</p:nvPicPr><p:blipFill><a:blip r:embed="rId3"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
               '<p:spPr><a:xfrm><a:off x="7315200" y="457200"/><a:ext cx="914400" cy="914400"/></a:xfrm></p:spPr>'
               '</p:pic>')
    layout = (f'<p:sldLayout xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{DOC}"><p:cSld><p:spTree><p:nvGrpSpPr>'
              '<p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
              f'{shape(2, "Click to edit title", (457200, 274320, 8229600, 1143000), "title", "4400")}'
              '</p:spTree></p:cSld></p:sldLayout>')
    master = (f'<p:sldMaster xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{DOC}"><p:cSld><p:bg><p:bgPr><a:solidFill>'
              '<a:srgbClr val="F2F2F2"/></a:solidFill></p:bgPr></p:bg><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/>'
              '<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree></p:cSld><p:clrMap bg1="lt1" tx1="dk1" '
              'bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" '
              'accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/></p:sldMaster>')
    notes = (f'<p:notes xmlns:p="{P}" xmlns:a="{A}"><p:cSld><p:spTree><p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes"/>'
             '<p:cNvSpPr/><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/>'
             '<a:p><a:r><a:t>Mention the 18% growth.</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>')
    presentation = (f'<p:presentation xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{DOC}"><p:sldMasterIdLst><p:sldMasterId '
                    'id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
                    # the order people present in, not the order of the file names
                    '<p:sldIdLst><p:sldId id="257" r:id="rId3"/><p:sldId id="256" r:id="rId2"/><p:sldId id="258" '
                    'r:id="rId4"/><p:sldId id="259" r:id="rId5"/></p:sldIdLst>'
                    '<p:sldSz cx="9144000" cy="5143500"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>')
    slide_rels = rels(('rId1', 'slideLayout', '../slideLayouts/slideLayout1.xml'))
    return package(path, 'ppt/presentation.xml', {
        'ppt/presentation.xml': presentation, 'ppt/slideMasters/slideMaster1.xml': master,
        'ppt/slideLayouts/slideLayout1.xml': layout, 'ppt/media/image1.png': png((192, 0, 0)),
        'ppt/notesSlides/notesSlide1.xml': notes,
        'ppt/slides/slide1.xml': tree(shape(2, '下一步', placeholder='title') + group + table),
        'ppt/slides/slide2.xml': tree(shape(2, 'Quarterly review', placeholder='title')
                                      + shape(3, 'Revenue grew 18%', (914400, 1828800, 5486400, 914400)) + picture),
        'ppt/slides/slide3.xml': tree(shape(2, 'Backup material', placeholder='title'), ' show="0"'),
        'ppt/slides/slide4.xml': tree(''),
        'ppt/_rels/presentation.xml.rels': rels(
            ('rId1', 'slideMaster', 'slideMasters/slideMaster1.xml'), ('rId2', 'slide', 'slides/slide1.xml'),
            ('rId3', 'slide', 'slides/slide2.xml'), ('rId4', 'slide', 'slides/slide3.xml'),
            ('rId5', 'slide', 'slides/slide4.xml')),
        'ppt/slideMasters/_rels/slideMaster1.xml.rels': slide_rels,
        'ppt/slideLayouts/_rels/slideLayout1.xml.rels': rels(
            ('rId1', 'slideMaster', '../slideMasters/slideMaster1.xml')),
        'ppt/slides/_rels/slide1.xml.rels': slide_rels,
        'ppt/slides/_rels/slide2.xml.rels': rels(
            ('rId1', 'slideLayout', '../slideLayouts/slideLayout1.xml'),
            ('rId2', 'notesSlide', '../notesSlides/notesSlide1.xml'), ('rId3', 'image', '../media/image1.png')),
        'ppt/slides/_rels/slide3.xml.rels': slide_rels, 'ppt/slides/_rels/slide4.xml.rels': slide_rels})


def build(folder):
    return docx(folder / 'document.docx'), xlsx(folder / 'workbook.xlsx'), pptx(folder / 'slides.pptx')
