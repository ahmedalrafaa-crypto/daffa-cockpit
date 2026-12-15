"""تصدير السعي السنوي إلى Excel (من اليمين لليسار)."""
from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .annual import FORMULA_NOTE, AnnualReport, absent_note, cell_text, columns
from .errors import AppError


def export_annual_excel(report: AnnualReport, path: Path | str) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "السعي السنوي"
    ws.sheet_view.rightToLeft = True
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    thin = Side(style="thin", color="999999")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill("solid", fgColor="EAF0F3")
    avg_fill = PatternFill("solid", fgColor="F3F3F3")
    ws.append([f"السعي السنوي — {report.grade_name} / شعبة {report.section_name} — السنة الدراسية {report.year}"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([f"{FORMULA_NOTE} · {absent_note(report.absent_zero)}"])
    ws.append([])
    cols = columns(report)
    ws.append(["ت", "اسم الطالب"] + [c.head.replace("\n", " ") for c in cols])
    head_row = ws.max_row
    for cell in ws[head_row]:
        cell.font, cell.alignment, cell.border, cell.fill = Font(bold=True), center, border, head_fill
    for i, r in enumerate(report.rows, start=1):
        ws.append([i, r.full_name] + [_number(cell_text(r, c)) for c in cols])
        for j, cell in enumerate(ws[ws.max_row]):
            cell.border = border
            if j != 1:
                cell.alignment = center
            if j >= 2 and cols[j - 2].kind != "exam":
                cell.fill = avg_fill
                cell.font = Font(bold=True, size=12 if cols[j - 2].kind == "annual" else 11)
    ws.column_dimensions["A"].width = 5
    ws.column_dimensions["B"].width = 28
    for j in range(len(cols)):
        ws.column_dimensions[get_column_letter(j + 3)].width = 13
    ws.row_dimensions[head_row].height = 34
    ws.freeze_panes = ws.cell(row=head_row + 1, column=3)
    try:
        wb.save(str(path))
    except OSError:
        raise AppError("تعذر حفظ ملف Excel. تأكد أن الملف غير مفتوح في برنامج آخر.") from None


def _number(text: str):
    try:
        return int(text)
    except ValueError:
        try:
            return float(text)
        except ValueError:
            return text
