"""طباعة سجل الدرجات: PDF أفقي A4 بجدول عربي، بالخط المضمَّن مع البرنامج."""
from __future__ import annotations

from html import escape
from pathlib import Path

from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument

from ..core.errors import AppError
from ..core.exams import format_marks, question_title
from ..core.results import Register
from ..core.results_export import percent, status_text
from ..core.numwords import in_words
from .render import display_date
from .text import FONT_FAMILY, font


WIDTHS = {0: " width='4%'", 1: " width='24%'"}   # «ت» ضيق، والاسم عريض


def _cell(value) -> str:
    return "—" if value is None else format_marks(value)


def register_html(register: Register, grade_name: str, section_name: str, with_parts: bool = False) -> str:
    """السجل المطبوع: الاسم ثم النهائية مباشرة ثم مجموع كل سؤال (بلا تفاصيل الفروع)، بترتيب الصفوف كما وصلت."""
    exam, questions = register.exam, register.questions
    heads = ["ت", "اسم الطالب", f"النهائية<br>(من {format_marks(exam.total_marks)})", "النهائية كتابةً"]
    heads += [f"{question_title(qi)}<br>(من {format_marks(q.total)})" for qi, q in enumerate(questions)]
    heads.append("الحالة")
    # جداول Qt لا تدعم الاتجاه من اليمين، فتُكتب الأعمدة معكوسة ليظهر «ت» ثم الاسم في أقصى اليمين
    rows = []
    for i, r in enumerate(register.results, start=1):
        cells = [str(i), f"<p align='right'>{escape(r.full_name)}</p>", f"<b>{_cell(r.final)}</b>",
                 in_words(r.final) if r.final is not None else "—"]
        for qi in range(len(questions)):
            value = _cell(r.questions[qi])
            cells.append(value if r.counted[qi] or not r.complete else f"<i style='color:#888'>{value}</i>")
        cells.append(status_text(r))
        shade = " style='background:#f4f6f8'" if i % 2 == 0 else ""
        rows.append(f"<tr{shade}>" + "".join(f"<td align='center'>{c}</td>" for c in reversed(cells)) + "</tr>")
    s = register.stats()
    avg = "—" if s["average"] is None else format_marks(round(s["average"], 2))
    note = f" · يُحتسب أفضل {exam.answer_count} أسئلة (غير المحتسب بخط مائل)" if exam.answer_count else ""
    return f"""
<html><body dir="rtl" style="font-family:'{FONT_FAMILY}'">
<h2 align="center">سجل درجات: {escape(exam.name)} — {escape(exam.subject)}</h2>
<p align="center">{escape(exam.school_name)} · الصف: {escape(grade_name)} / شعبة {escape(section_name)}
 · التاريخ: {display_date(exam.exam_date)} · الدرجة الكلية: {format_marks(exam.total_marks)}{note}</p>
<table width="100%" border="1" cellspacing="0" cellpadding="3" style="border-collapse:collapse" align="center">
<tr style="background:#eaf0f3">{''.join(reversed([f"<th{WIDTHS.get(i, '')}>{h}</th>" for i, h in enumerate(heads)]))}</tr>
{''.join(rows)}
</table>
<p>عدد الطلاب: {s['students']} · الغائبون: {s['absent']} · تصحيحهم ناقص: {s['incomplete']} ·
 المتوسط: {avg} · أعلى درجة: {_cell(s['highest'])} · أدنى درجة: {_cell(s['lowest'])} ·
 الناجحون (نصف الدرجة فأكثر): {s['passed']} ·
 <b>نسبة النجاح: {percent(s['pass_rate'])}</b></p>
</body></html>"""


def write_register_pdf(register: Register, path: Path | str, grade_name: str, section_name: str,
                       with_parts: bool = False) -> None:
    writer = QPdfWriter(str(path))
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Landscape,
                                     QMarginsF(10, 10, 10, 10), QPageLayout.Unit.Millimeter))
    writer.setTitle(f"سجل درجات {register.exam.name}")
    writer.setResolution(96)   # تخطيط الجدول بمقياس الشاشة؛ بدقة الطابعة العالية يخرج الخط مجهرياً
    doc = QTextDocument()
    base = font(3.6)
    base.setPointSizeF(9)
    doc.setDefaultFont(base)
    doc.setHtml(register_html(register, grade_name, section_name, with_parts))
    doc.setPageSize(QSizeF(writer.width(), writer.height()))
    try:
        doc.print_(writer)
    except Exception:
        raise AppError("تعذر إنشاء ملف الطباعة.") from None
    if not Path(path).exists():
        raise AppError("تعذر إنشاء ملف الطباعة. قد يكون الملف مفتوحاً في برنامج آخر.")
