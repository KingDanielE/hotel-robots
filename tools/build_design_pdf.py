"""Rebuild the submission design PDF from its maintained Markdown source.

Requires ReportLab for document authoring only; the application is stdlib-only.
"""
import html
import re
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Preformatted, Spacer, Table, TableStyle

ROOT = Path(__file__).resolve().parents[1]
VERSION = (ROOT / 'VERSION').read_text().strip()
OUTPUT = ROOT / 'docs/design-document.pdf'
styles = getSampleStyleSheet()
styles.add(ParagraphStyle(name='DesignTitle', fontName='Helvetica-Bold', fontSize=20, leading=24, spaceAfter=12, textColor=colors.HexColor('#173f36')))
styles.add(ParagraphStyle(name='DesignHeading', fontName='Helvetica-Bold', fontSize=12, leading=15, spaceBefore=10, spaceAfter=5, keepWithNext=True, textColor=colors.HexColor('#173f36')))
styles.add(ParagraphStyle(name='DesignBody', fontName='Helvetica', fontSize=9, leading=10.6, spaceAfter=4, allowWidows=0, allowOrphans=0))
styles.add(ParagraphStyle(name='DesignCode', fontName='Courier', fontSize=8, leading=10, spaceAfter=8))


def inline(text):
    text = html.escape(text)
    text = re.sub(r'`([^`]+)`', r'<font name="Courier">\1</font>', text)
    return re.sub(r'\*\*([^*]+)\*\*', r'<b>\1</b>', text)


def footer(canvas, doc):
    canvas.saveState()
    canvas.setStrokeColor(colors.HexColor('#c9d6d0'))
    canvas.line(18*mm, 14*mm, 192*mm, 14*mm)
    canvas.setFont('Helvetica', 7)
    canvas.drawString(18*mm, 9*mm, f'Hotel Robot Operator | Release {VERSION}')
    canvas.drawRightString(192*mm, 9*mm, str(doc.page))
    canvas.restoreState()


def main():
    lines = (ROOT / 'docs/design-document.md').read_text(encoding='utf-8').splitlines()
    story, paragraph = [], []
    def flush():
        if paragraph:
            story.append(Paragraph(inline(' '.join(paragraph)), styles['DesignBody']))
            paragraph.clear()
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            flush()
        elif line.startswith('# '):
            flush(); story.append(Paragraph(inline(line[2:]), styles['DesignTitle']))
        elif line.startswith('## '):
            flush()
            story.append(Paragraph(inline(line[3:]), styles['DesignHeading']))
        elif line.startswith('```'):
            flush(); code = []
            index += 1
            while index < len(lines) and not lines[index].startswith('```'):
                code.append(lines[index]); index += 1
            story.append(Preformatted('\n'.join(code), styles['DesignCode']))
        elif line.startswith('|'):
            flush(); rows = []
            while index < len(lines) and lines[index].startswith('|'):
                cells = [cell.strip() for cell in lines[index].strip('|').split('|')]
                if not all(re.fullmatch(r'[-: ]+', cell) for cell in cells):
                    rows.append([Paragraph(inline(cell), styles['DesignBody']) for cell in cells])
                index += 1
            table = Table(rows, colWidths=[61*mm, 32*mm, 81*mm], repeatRows=1)
            table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e9f0ed')),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('GRID', (0, 0), (-1, -1), .4, colors.HexColor('#c9d6d0')),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 5)]))
            story.extend([table, Spacer(1, 7)])
            continue
        elif re.match(r'^\d+\. ', line):
            flush(); story.append(Paragraph(inline(line), styles['DesignBody']))
        else:
            paragraph.append(line)
        index += 1
    flush()
    SimpleDocTemplate(str(OUTPUT), pagesize=A4, leftMargin=18*mm, rightMargin=18*mm,
        topMargin=17*mm, bottomMargin=22*mm, title='Hotel Robot Operator Design Document',
        author='Hotel Atlantic').build(story, onFirstPage=footer, onLaterPages=footer)
    print(OUTPUT)


if __name__ == '__main__': main()
