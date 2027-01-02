
from __future__ import annotations

import io
import struct
import zipfile
import zlib

SOURCE = '''"""Retry a job with growing pauses."""
import random
import time


def pause(attempt: int, *, first: float = 0.5, most: float = 30.0) -> float:
    """Seconds before the next try: doubled each time, never over `most`, a little of it left to chance."""
    return min(most, first * 2 ** attempt) * random.uniform(0.8, 1.2)


def run(job, tries: int = 5):
    for attempt in range(tries):
        try:
            return job()
        except ConnectionError as error:
            if attempt == tries - 1:
                raise
            wait = pause(attempt)
            print(f"第 {attempt + 1} 次没成：{error}；{wait:.1f} 秒后再试")
            time.sleep(wait)
'''

GB_TEXT = "会议记录\r\n时间：周三下午\r\n地点：三号会议室\r\n结论：先做导出，再做预览。\r\n"

PAGE_SOURCE = ("<!doctype html>\n<title>不该运行</title>\n<h1 onclick=\"window.__ran = 1\">标题</h1>\n"
               "<script>window.__ran = 2; fetch('/c/me')</script>\n<img src=\"https://tracker.example.test/a.png\">\n")

NOTES = '''# 导出功能说明

这一版先做 **CSV 导出**，表格超过一万行时分批写，界面上看得到进度。

## 怎么用

1. 打开「报表」页，选好日期；
2. 点右上角的「导出」；
3. 文件在 `downloads/` 下面，名字带日期。

| 行数 | 批次 | 用时 |
|---:|---:|---:|
| 1,000 | 1 | 0.4 秒 |
| 50,000 | 5 | 6.1 秒 |

重试的停顿按 $t_n = t_0 \\cdot 2^{n}$ 增长，总共不超过：

$$
T = \\sum_{n=0}^{N-1} t_0 \\cdot 2^{n} = t_0 (2^{N} - 1)
$$

```python
for batch in batches(rows, size=10_000):
    writer.writerows(batch)
```

> 取消时已经写好的批次会留着，下次从断的地方接着导。
'''

HOSTILE = '''# 不该运行的东西

<script>window.__ran = 1</script>
<img src="x" onerror="window.__ran = 2">

[点我](javascript:window.__ran=3) 和 [数据](data:text/html,<script>window.__ran=4</script>)

![远处的图](https://tracker.example.test/pixel.png)

[旁边的文件](other.md) 和 ![旁边的图](images/chart.png)

[正常的链接](https://docs.example.test/guide)

最后一行。
'''


FAX = "ffffffff001001"
JPX = ("0000000c6a5020200d0a870a00000014667479706a703220000000006a7032200000002d6a70326800000016696864720000002000000020000307"
       "0700000000000f636f6c7201000000000010000000b36a703263ff4fff51002f000000000020000000200000000000000000000000200000002000"
       "000000000000000003070101070101070101ff52000c00000001000504040001ff5c00134040484850484850484850484850484850ff6400250001"
       "43726561746564206279204f70656e4a5045472076657273696f6e20322e352e34ff90000a00000000002c0001ff93cfb40805c9cfb408072fcfb4"
       "08044f808080808080808080808080808080ffd9")


def pdf(pages: int = 3, *, password: bool = False, odd: bool = False, scan: bool = False) -> bytes:
    objects = ["<< /Type /Catalog /Pages 2 0 R /OpenAction << /S /JavaScript /JS (app.alert\\(1\\)) >> >>", "",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               "<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H /DescendantFonts [5 0 R] >>",
               "<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light /DW 1000 /FontDescriptor 6 0 R "
               "/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 2 >> >>",
               "<< /Type /FontDescriptor /FontName /STSong-Light /Flags 6 /FontBBox [-25 -254 1000 880] /ItalicAngle 0 "
               "/Ascent 880 /Descent -120 /CapHeight 880 /StemV 93 >>"]
    pictures = ""
    if scan:
        size = "/Type /XObject /Subtype /Image /Width 32 /Height 32"
        for how, data in (("/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter [/ASCIIHexDecode /CCITTFaxDecode] "
                           "/DecodeParms [null << /K -1 /Columns 32 /Rows 32 /BlackIs1 true >>]", FAX),
                          ("/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter [/ASCIIHexDecode /JPXDecode]", JPX)):
            objects.append(f"<< {size} {how} /Length {len(data) + 1} >>\nstream\n{data}>\nendstream")
        pictures = f" /XObject << /I1 {len(objects) - 1} 0 R /I2 {len(objects)} 0 R >>"
    kids = []
    for n in range(1, pages + 1):
        lines = [f"第 {n} 页，共 {pages} 页", "", "本周的导出任务都按时跑完，最慢的一次用了六分钟。",
                 "下周先把重试的停顿改短，再看高峰时段的用时。", "附表里的数字都是编出来的。"]
        text = "BT /F1 26 Tf 60 760 Td (Weekly report " + str(n) + ") Tj ET\n"
        for i, line in enumerate(lines):
            text += f"BT /F2 {20 if i == 0 else 15} Tf 60 {715 - i * 30} Td <{line.encode('utf-16-be').hex()}> Tj ET\n"
        for i in range(6):
            text += f"0.27 0.32 0.77 rg {60 + i * 78} 380 52 {40 + (i * 37 + n * 23) % 130} re f\n"
        if scan:
            text += "q 200 0 0 200 60 100 cm /I1 Do Q q 200 0 0 200 320 100 cm /I2 Do Q\n"
        objects.append(f"<< /Length {len(text)} >>\nstream\n{text}endstream")
        objects.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R /F2 4 0 R >>"
                       f"{pictures} >> "
                       f"/Contents {len(objects)} 0 R /Annots [<< /Type /Annot /Subtype /Link /Rect [60 600 400 700] "
                       "/A << /S /URI /URI (https://tracker.example.test/) >> >>] >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Count {pages} /Kids [{' '.join(kids)}] >>"
    out = bytearray(b"%PDF-1.4\n")
    places = []
    for number, body in enumerate(objects, 1):
        places.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{at:010d} 00000 n \n".encode() for at in places)
    lock = (f"/Encrypt << /Filter /Standard /V 1 /R 2 /P -4 /O <{'5a' * 32}> /U <{'a5' * 32}> >> /ID [<00> <00>] "
            if password else "/Encrypt << /Filter /Made.Up /V 1 >> /ID [<00> <00>] " if odd else "")
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R {lock}>>\nstartxref\n{start}\n%%EOF\n".encode()
    return bytes(out)


def png(width: int = 240, height: int = 90) -> bytes:
    rows = b""
    for y in range(height):
        row = b"".join(b"\x44\x52\xc4" if x % 40 > 8 and height - y < 15 + (x // 40 * 29) % 70 else b"\xee\xf0\xfa"
                       for x in range(width))
        rows += b"\0" + row

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def _run(text: str, more: str = "") -> str:
    return f'<w:r>{"<w:rPr>" + more + "</w:rPr>" if more else ""}<w:t xml:space="preserve">{text}</w:t></w:r>'


def _paragraph(inner: str, style: str = "") -> str:
    return f'<w:p>{f"""<w:pPr><w:pStyle w:val="{style}"/></w:pPr>""" if style else ""}{inner}</w:p>'


def _picture(how: str, alt: str) -> str:
    return ('<w:r><w:drawing><wp:inline><wp:extent cx="2286000" cy="857250"/>'
            f'<wp:docPr id="1" name="p" descr="{alt}"/><a:graphic><a:graphicData '
            'uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:blipFill>'
            f'<a:blip {how}/></pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')


def _cell(text: str, more: str = "") -> str:
    return f"<w:tc><w:tcPr>{more}</w:tcPr>{_paragraph(_run(text))}</w:tc>"


def docx(*, hostile: bool = False) -> bytes:
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    body = [_paragraph(_run("第三季度小结"), "Heading1"),
            _paragraph(_run("导出任务的成功率从 ") + _run("97.2%", "<w:b/>") + _run(" 升到 ") + _run("99.6%", "<w:b/>")
                       + _run("，平均每天处理 1.3×10") + _run("5", '<w:vertAlign w:val="superscript"/>') + _run(" 行。")),
            _paragraph(_run("各周用时"), "Heading2"),
            "<w:tbl><w:tblGrid><w:gridCol/><w:gridCol/><w:gridCol/></w:tblGrid>"
            "<w:tr>" + _cell("周") + _cell("用时（分）", '<w:gridSpan w:val="2"/>') + "</w:tr>"
            "<w:tr>" + _cell("第 40 周") + _cell("最短 2.1") + _cell("最长 6.4") + "</w:tr>"
            "<w:tr>" + _cell("第 41 周") + _cell("最短 1.9") + _cell("最长 5.8") + "</w:tr></w:tbl>",
            _paragraph(_picture('r:embed="rId1"', "每周用时的柱状图")),
            _paragraph(_run("下一步"), "Heading2")]
    for text in ("把重试的停顿改短；", "高峰时段分两批跑；", "月底再看一次数字。"):
        body.append('<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>' + _run(text) + "</w:p>")
    body.append(_paragraph('<w:hyperlink r:id="rId2">' + _run("完整的说明") + "</w:hyperlink>"))
    links = [("rId1", "image", "media/one.png", ""), ("rId2", "hyperlink", "https://docs.example.test/q3", "External"),
             ("rId3", "styles", "styles.xml", ""), ("rId4", "numbering", "numbering.xml", "")]
    if hostile:
        body += [_paragraph('<w:hyperlink r:id="rId5">' + _run("点我") + "</w:hyperlink>"),
                 _paragraph(_picture('r:link="rId6"', "远处的图")),
                 _paragraph(_picture('r:embed="rId7"', "矢量图")),
                 _paragraph(_run("&lt;script&gt;window.__ran = 1&lt;/script&gt;&lt;img src=x onerror=&quot;window.__ran = 2&quot;&gt;")),
                 _paragraph(_run("window.__ran = 3"), "Evil"), _paragraph(_run("最后一行。"))]
        links += [("rId5", "hyperlink", "javascript:window.__ran=4", "External"),
                  ("rId6", "image", "https://tracker.example.test/pixel.png", "External"), ("rId7", "image", "media/two.emf", "")]
    spaces = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
              f'xmlns:r="{office}" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
              'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
              'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"')
    relation = "http://schemas.openxmlformats.org/package/2006/relationships"
    styles = "".join(f'<w:style w:type="paragraph" w:styleId="{key}"><w:name w:val="{name}"/></w:style>'
                     for key, name in (("Heading1", "heading 1"), ("Heading2", "heading 2"), ("Evil", "Evil")))
    parts = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                               '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
                               '<Default Extension="emf" ContentType="image/x-emf"/><Default Extension="rels" '
                               'ContentType="application/vnd.openxmlformats-package.relationships+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{relation}"><Relationship Id="rId1" Type="{office}/officeDocument" '
                       'Target="word/document.xml"/></Relationships>',
        "word/document.xml": f"<w:document {spaces}><w:body>{''.join(body)}</w:body></w:document>",
        "word/styles.xml": f"<w:styles {spaces}>{styles}</w:styles>",
        "word/numbering.xml": f'<w:numbering {spaces}><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/>'
                              '</w:lvl></w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>',
        "word/_rels/document.xml.rels": f'<Relationships xmlns="{relation}">' + "".join(
            f'<Relationship Id="{key}" Type="{office}/{kind}" Target="{target}"{f""" TargetMode="{mode}" """ if mode else ""}/>'
            for key, kind, target, mode in links) + "</Relationships>",
        "word/media/one.png": png(),
    }
    if hostile:
        parts["word/media/two.emf"] = b"\x01\x00\x00\x00" + bytes(84)
        parts["mammoth/style-map"] = "p[style-name='Evil'] => script"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, data in parts.items():
            bundle.writestr(zipfile.ZipInfo(name, (2026, 12, 1, 9, 0, 0)), data)
    return out.getvalue()


MADE = {
    "source": lambda data: SOURCE.encode(),
    "markdown": lambda data: NOTES.encode(),
    "hostile": lambda data: HOSTILE.encode(),
    "gb18030": lambda data: GB_TEXT.encode("gb18030"),
    "html": lambda data: PAGE_SOURCE.encode(),
    "pdf": lambda data: pdf(int(data.get("pages", 3))),
    "pdf_scan": lambda data: pdf(1, scan=True),
    "pdf_password": lambda data: pdf(1, password=True),
    "pdf_odd": lambda data: pdf(1, odd=True),
    "pdf_broken": lambda data: b"%PDF-1.4\nthis is not one\n",
    "docx": lambda data: docx(),
    "docx_hostile": lambda data: docx(hostile=True),
    "binary": lambda data: bytes(range(256)) * 8,
}


def make(data: dict) -> bytes | None:
    maker = MADE.get(str(data.get("made")))
    return maker(data) if maker else None
