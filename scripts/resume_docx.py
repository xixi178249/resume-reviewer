"""把简历正文导成 .docx。

和 review.write_docx 的区别：那个把「Markdown 评审报告」转成文档，这个把
「简历正文」原样排成可继续编辑的 Word。两件事的排版规则不一样（报告有标题层级、
简历有列表和空行），混在一个函数里迟早互相踩。
"""
from __future__ import annotations

import re
from pathlib import Path

FONT_CN = "宋体"
FONT_EN = "Calibri"


def _clean_line(line: str) -> str:
    return re.sub(r"[ \t]+", " ", line).rstrip()


def write_resume_docx(text: str, out_path: Path | str, title: str = "") -> Path:
    from docx import Document
    from docx.shared import Cm, Pt, RGBColor
    from docx.oxml.ns import qn

    doc = Document()
    sec = doc.sections[0]
    sec.page_height = Cm(29.7)
    sec.page_width = Cm(21.0)
    for side in ("top_margin", "bottom_margin"):
        setattr(sec, side, Cm(2.0))
    for side in ("left_margin", "right_margin"):
        setattr(sec, side, Cm(2.0))

    normal = doc.styles["Normal"]
    normal.font.size = Pt(10.5)
    normal.font.name = FONT_EN
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), FONT_CN)
    normal.paragraph_format.space_after = Pt(2)
    normal.paragraph_format.line_spacing = 1.15

    if title.strip():
        head = doc.add_paragraph()
        run = head.add_run(title.strip())
        run.bold = True
        run.font.size = Pt(16)
        run.font.name = FONT_EN
        run._element.rPr.rFonts.set(qn("w:eastAsia"), FONT_CN)
        run.font.color.rgb = RGBColor(0x1A, 0x1A, 0x1A)

    for raw in (text or "").splitlines():
        line = _clean_line(raw)
        if not line.strip():
            doc.add_paragraph("")
            continue
        bullet = re.match(r"^\s*([-*•·])\s+(.*)$", line)
        if bullet:
            doc.add_paragraph(bullet.group(2).strip(), style="List Bullet")
        else:
            doc.add_paragraph(line.strip())

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out)
    return out
