"""Build the lift-controller findings PDF from its Markdown source.

ReportLab is needed only for document authoring; the application remains stdlib-only.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    Paragraph,
    PageBreak,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs/what-we-learned-about-the-lift-controller.md"
OUTPUT = ROOT / "docs/what-we-learned-about-the-lift-controller.pdf"
INK = colors.HexColor("#173C37")
TEAL = colors.HexColor("#287269")
PALE = colors.HexColor("#EAF2EF")
LINE = colors.HexColor("#C8D8D2")
MUTED = colors.HexColor("#52645F")
WHITE = colors.white


styles = getSampleStyleSheet()
styles.add(ParagraphStyle(
    name="ReportKicker", fontName="Helvetica-Bold", fontSize=8, leading=10,
    textColor=TEAL, spaceAfter=5,
))
styles.add(ParagraphStyle(
    name="ReportTitle", fontName="Helvetica-Bold", fontSize=20, leading=24,
    textColor=INK, spaceAfter=9,
))
styles.add(ParagraphStyle(
    name="ReportIntro", fontName="Helvetica", fontSize=9.5, leading=13,
    textColor=INK,
))
styles.add(ParagraphStyle(
    name="ReportHeading", fontName="Helvetica-Bold", fontSize=11.4, leading=14,
    textColor=INK, spaceBefore=11, spaceAfter=5, keepWithNext=True,
))
styles.add(ParagraphStyle(
    name="ReportBody", fontName="Helvetica", fontSize=8.8, leading=11.5,
    textColor=INK, spaceAfter=5,
))
styles.add(ParagraphStyle(
    name="ReportList", parent=styles["ReportBody"], leftIndent=12,
    firstLineIndent=0, bulletIndent=0, spaceAfter=3,
))
styles.add(ParagraphStyle(
    name="ReportTable", fontName="Helvetica", fontSize=8.1, leading=10.3,
    textColor=INK,
))
styles.add(ParagraphStyle(
    name="ReportTableHead", parent=styles["ReportTable"], fontName="Helvetica-Bold",
    textColor=WHITE,
))
styles.add(ParagraphStyle(
    name="ReportCode", fontName="Courier", fontSize=8.0, leading=10,
    textColor=INK,
))


def markup(value: str) -> str:
    value = html.escape(value)
    value = re.sub(r"`([^`]+)`", r'<font name="Courier">\1</font>', value)
    value = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", value)
    return value


def footer(canvas, doc) -> None:
    canvas.saveState()
    width, _ = A4
    canvas.setStrokeColor(LINE)
    canvas.line(17 * mm, 15 * mm, width - 17 * mm, 15 * mm)
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(MUTED)
    canvas.drawString(17 * mm, 10.2 * mm, "VC-200 / ELEVATOR 1  |  BLACK-BOX FINDINGS")
    canvas.drawRightString(width - 17 * mm, 10.2 * mm, str(doc.page))
    canvas.restoreState()


def make_table(rows: list[list[str]], width: float) -> Table:
    columns = len(rows[0])
    if columns == 3:
        widths = [width * 0.34, width * 0.19, width * 0.47]
    else:
        widths = [width / columns] * columns
    cells = [
        [Paragraph(markup(cell), styles["ReportTableHead"] if i == 0 else styles["ReportTable"])
         for cell in row]
        for i, row in enumerate(rows)
    ]
    table = Table(cells, colWidths=widths, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), INK),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, PALE]),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, INK),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return table


def main() -> None:
    lines = SOURCE.read_text(encoding="utf-8").splitlines()
    width = A4[0] - 34 * mm
    story: list = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            prose = " ".join(paragraph)
            rendered = Paragraph(markup(prose), styles["ReportBody"])
            story.append(KeepTogether([rendered]) if prose.startswith("This is a hazardous pause") else rendered)
            paragraph.clear()

    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            flush()
        elif line.startswith("# "):
            flush()
            story.extend([
                Paragraph("FIELD NOTES  /  24 AUGUST 2026", styles["ReportKicker"]),
                Paragraph(markup(line[2:]), styles["ReportTitle"]),
                HRFlowable(width="100%", thickness=1.2, color=TEAL, spaceAfter=11),
            ])
            # The opening paragraph is a scope statement, so give it a panel.
            index += 1
            while index < len(lines) and not lines[index].strip():
                index += 1
            intro = lines[index].strip()
            panel = Table([[Paragraph(markup(intro), styles["ReportIntro"])]], colWidths=[width])
            panel.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), PALE),
                ("LINEBEFORE", (0, 0), (0, -1), 3, TEAL),
                ("LEFTPADDING", (0, 0), (-1, -1), 11),
                ("RIGHTPADDING", (0, 0), (-1, -1), 11),
                ("TOPPADDING", (0, 0), (-1, -1), 9),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
            ]))
            story.extend([panel, Spacer(1, 4)])
        elif line.startswith("## ") or line.startswith("### "):
            flush()
            heading = line.split(" ", 1)[1]
            if heading == "Out Of Service Mid-Ride":
                story.append(PageBreak())
            story.append(Paragraph(markup(heading), styles["ReportHeading"]))
        elif line.startswith("|"):
            flush()
            rows = []
            while index < len(lines) and lines[index].startswith("|"):
                cells = [cell.strip() for cell in lines[index].strip("|").split("|")]
                if not all(re.fullmatch(r"[-: ]+", cell) for cell in cells):
                    rows.append(cells)
                index += 1
            story.extend([make_table(rows, width), Spacer(1, 7)])
            continue
        elif line.startswith("```"):
            flush()
            code = []
            index += 1
            while index < len(lines) and not lines[index].startswith("```"):
                code.append(lines[index])
                index += 1
            block = Table([[Preformatted("\n".join(code), styles["ReportCode"])]], colWidths=[width])
            block.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), PALE),
                ("LINEBEFORE", (0, 0), (0, -1), 2, TEAL),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]))
            story.extend([block, Spacer(1, 5)])
        elif re.match(r"^(?:- |\d+\. )", line):
            flush()
            match = re.match(r"^(?:- |(\d+)\. )", line)
            assert match
            label = match.group(1) + "." if match.group(1) else "\u2022"
            story.append(Paragraph(markup(line[match.end():]), styles["ReportList"], bulletText=label))
        else:
            paragraph.append(stripped)
        index += 1
    flush()

    SimpleDocTemplate(
        str(OUTPUT), pagesize=A4, leftMargin=17 * mm, rightMargin=17 * mm,
        topMargin=17 * mm, bottomMargin=23 * mm,
        title="What We Learned About The Lift Controller",
        author="Hotel Atlantic",
    ).build(story, onFirstPage=footer, onLaterPages=footer)
    print(OUTPUT)


if __name__ == "__main__":
    main()
