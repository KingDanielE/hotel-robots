"""Build the AI-use and decision-journal PDFs from their Markdown sources.

ReportLab is needed only to make submission documents; the app is stdlib-only.
"""

from __future__ import annotations

from datetime import datetime
import html
import re
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
INK = colors.HexColor("#183D37")
TEAL = colors.HexColor("#287268")
MUTED = colors.HexColor("#536A63")
PALE = colors.HexColor("#EAF2EF")
RULE = colors.HexColor("#C8DAD3")
AMBER = colors.HexColor("#A56327")

styles = getSampleStyleSheet()
styles.add(ParagraphStyle(
    name="NoteKicker", fontName="Helvetica-Bold", fontSize=8, leading=10,
    textColor=TEAL, spaceAfter=5,
))
styles.add(ParagraphStyle(
    name="NoteTitle", fontName="Helvetica-Bold", fontSize=20, leading=24,
    textColor=INK, spaceAfter=8,
))
styles.add(ParagraphStyle(
    name="NoteSection", fontName="Helvetica-Bold", fontSize=11.3, leading=13.4,
    textColor=INK, spaceBefore=10, spaceAfter=4, keepWithNext=True,
))
styles.add(ParagraphStyle(
    name="NoteBody", fontName="Helvetica", fontSize=8.8, leading=11.6,
    textColor=INK, spaceAfter=4,
))
styles.add(ParagraphStyle(
    name="NoteBullet", parent=styles["NoteBody"], leftIndent=12,
    bulletIndent=0, spaceAfter=4,
))
styles.add(ParagraphStyle(
    name="JournalDate", fontName="Helvetica-Bold", fontSize=9.2, leading=12,
    textColor=TEAL, spaceBefore=12, spaceAfter=5, keepWithNext=True,
))
styles.add(ParagraphStyle(
    name="JournalEntry", fontName="Helvetica", fontSize=8.55, leading=11.5,
    textColor=INK, leftIndent=11, bulletIndent=0, spaceAfter=5,
))
styles.add(ParagraphStyle(
    name="JournalIntro", fontName="Helvetica", fontSize=9, leading=12.4,
    textColor=INK,
))


def inline(value: str) -> str:
    value = html.escape(value)
    value = re.sub(r"`([^`]+)`", r'<font name="Courier">\1</font>', value)
    value = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", value)
    value = re.sub(r"(Superseded by [^.]+\.)", rf'<font color="{AMBER.hexval()}"><b>\1</b></font>', value)
    return value


def page_furniture(canvas, doc, short_title: str) -> None:
    canvas.saveState()
    width, height = A4
    if doc.page > 1:
        canvas.setFont("Helvetica-Bold", 7.3)
        canvas.setFillColor(MUTED)
        canvas.drawString(18 * mm, height - 13 * mm, short_title.upper())
        canvas.setStrokeColor(RULE)
        canvas.line(18 * mm, height - 15 * mm, width - 18 * mm, height - 15 * mm)
    canvas.setStrokeColor(RULE)
    canvas.line(18 * mm, 15 * mm, width - 18 * mm, 15 * mm)
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(MUTED)
    canvas.drawString(18 * mm, 10 * mm, "HOTEL ROBOT OPERATOR  /  DOCUMENTATION")
    canvas.drawRightString(width - 18 * mm, 10 * mm, str(doc.page))
    canvas.restoreState()


def document(output: Path, title: str, story: list) -> None:
    doc = SimpleDocTemplate(
        str(output), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
        topMargin=19 * mm, bottomMargin=22 * mm, title=title,
        author="Hotel Atlantic",
    )
    callback = lambda canvas, current: page_furniture(canvas, current, title)
    doc.build(story, onFirstPage=callback, onLaterPages=callback)
    print(output)


def title_block(title: str, kicker: str) -> list:
    return [
        Paragraph(kicker, styles["NoteKicker"]),
        Paragraph(inline(title), styles["NoteTitle"]),
        HRFlowable(width="100%", thickness=1.3, color=TEAL, spaceAfter=11),
    ]


def build_ai_use() -> None:
    source = DOCS / "ai-use.md"
    output = DOCS / "ai-use.pdf"
    story: list = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            story.append(Paragraph(inline(" ".join(paragraph)), styles["NoteBody"]))
            paragraph.clear()

    for line in source.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            flush()
        elif line.startswith("# "):
            flush()
            story.extend(title_block(line[2:], "SUBMISSION NOTE  /  4 OCTOBER 2026"))
        elif line.startswith("## "):
            flush()
            story.append(Paragraph(inline(line[3:]), styles["NoteSection"]))
        elif line.startswith("- "):
            flush()
            story.append(Paragraph(inline(line[2:]), styles["NoteBullet"], bulletText="\u2022"))
        else:
            paragraph.append(text)
    flush()
    document(output, "Notes On AI Use", story)


def build_decision_journal() -> None:
    source = DOCS / "decision-journal.md"
    output = DOCS / "decision-journal.pdf"
    lines = source.read_text(encoding="utf-8").splitlines()
    story = title_block("Decision Journal", "DECISION RECORD  /  THROUGH 4 OCTOBER 2026")
    width = A4[0] - 36 * mm
    last_date = None
    pending_date = None
    entry_count = 0

    for line in lines[1:]:
        if not line.strip():
            continue
        match = re.fullmatch(r"- (\d{4}-\d{2}-\d{2})(?: \(([^)]+)\))?: (.+)", line)
        if match is None:
            panel = Table([[Paragraph(inline(line), styles["JournalIntro"])]], colWidths=[width])
            panel.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), PALE),
                ("LINEBEFORE", (0, 0), (0, -1), 3, TEAL),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 9),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
            ]))
            story.extend([panel, Spacer(1, 3)])
            continue
        date, note, body = match.groups()
        if date != last_date:
            label = datetime.strptime(date, "%Y-%m-%d").strftime("%d %B %Y").upper()
            pending_date = Paragraph(label, styles["JournalDate"])
            last_date = date
        prefix = ""
        if note:
            prefix = f'<font color="{AMBER.hexval()}" size="7.4"><b>{html.escape(note.upper())}</b></font><br/>'
        entry = Paragraph(prefix + inline(body), styles["JournalEntry"], bulletText="\u2022")
        story.append(KeepTogether([pending_date, entry] if pending_date else [entry]))
        pending_date = None
        entry_count += 1

    assert entry_count > 0, "No decision entries were found"
    document(output, "Decision Journal", story)


if __name__ == "__main__":
    build_ai_use()
    build_decision_journal()
