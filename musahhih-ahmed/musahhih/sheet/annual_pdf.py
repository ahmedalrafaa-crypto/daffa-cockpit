"""طباعة السعي السنوي: PDF أفقي A4؛ من اليمين: ت، الاسم، أشهر الفصل الأول ومعدله، نصف السنة،
أشهر الفصل الثاني ومعدله، ثم السعي السنوي."""
from __future__ import annotations

from html import escape
from pathlib import Path

from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument

from ..core.annual import FORMULA_NOTE, AnnualReport, absent_note, cell_text, columns
from ..core.errors import AppError
from ..core.exams import format_marks
from .text import FONT_FAMILY, font


def annual_html(report: AnnualReport) -> str:
    cols = columns(report)
    heads = ["<th width='3%'>ت</th>", "<th width='20%'>اسم الطالب</th>"]
    heads += [f"<th{_shade(c.kind, True)}>{escape(c.head).replace(chr(10), '<br>')}</th>" for c in cols]
    rows = []
    for i, r in enumerate(report.rows, start=1):
        cells = [f"<td align='center'>{i}</td>", f"<td align='right'>{escape(r.full_name)}</td>"]
        for c in cols:
            text = escape(cell_text(r, c))
            if c.kind != "exam":
                text = f"<b>{text}</b>"
            cells.append(f"<td align='center'{_shade(c.kind)}>{text}</td>")
        # جداول Qt لا تدعم الاتجاه من اليمين، فتُكتب الأعمدة معكوسة ليظهر «ت» ثم الاسم في أقصى اليمين
        rows.append("<tr>" + "".join(reversed(cells)) + "</tr>")
    s = report.stats()
    avg = "—" if s["average"] is None else format_marks(round(s["average"], 2))
    return f"""
<html><body dir="rtl" style="font-family:'{FONT_FAMILY}'">
<h2 align="center">السعي السنوي — {escape(report.grade_name)} / شعبة {escape(report.section_name)}</h2>
<p align="center">السنة الدراسية {escape(report.year)}</p>
<table width="100%" border="1" cellspacing="0" cellpadding="3" style="border-collapse:collapse" align="center">
<tr style="background:#eaf0f3">{''.join(reversed(heads))}</tr>
{''.join(rows)}
</table>
<p>عدد الطلاب: {s['students']} · اكتمل سعيهم: {s['complete']} · متوسط السعي: {avg} ·
 الناجحون (50 فأكثر): {s['passed']}</p>
<p style="color:#555">{escape(FORMULA_NOTE)} · {escape(absent_note(report.absent_zero))}</p>
</body></html>"""


def _shade(kind: str, head: bool = False) -> str:
    if kind == "annual":
        return " style='background:#dde7ee'"
    if kind == "average":
        return " style='background:#eeeeee'" if not head else " style='background:#dfe3e6'"
    return ""


def write_annual_pdf(report: AnnualReport, path: Path | str) -> None:
    writer = QPdfWriter(str(path))
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Landscape,
                                     QMarginsF(10, 10, 10, 10), QPageLayout.Unit.Millimeter))
    writer.setTitle(f"السعي السنوي {report.grade_name} {report.section_name}")
    writer.setResolution(96)
    doc = QTextDocument()
    base = font(3.6)
    base.setPointSizeF(9)
    doc.setDefaultFont(base)
    doc.setHtml(annual_html(report))
    doc.setPageSize(QSizeF(writer.width(), writer.height()))
    try:
        doc.print_(writer)
    except Exception:
        raise AppError("تعذر إنشاء ملف الطباعة.") from None
    if not Path(path).exists():
        raise AppError("تعذر إنشاء ملف الطباعة. قد يكون الملف مفتوحاً في برنامج آخر.")
