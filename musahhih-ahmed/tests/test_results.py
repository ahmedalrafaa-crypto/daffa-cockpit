import pymupdf
import pytest
from openpyxl import load_workbook

from musahhih.core import results
from musahhih.core.results_export import export_excel
from musahhih.sheet.register_pdf import write_register_pdf
from tests.test_grading import graded_exam  # noqa: F401  (fixture)


def _grade(grading, store, exam, sid, values):
    """values: درجات الفروع بالترتيب لكل الأسئلة."""
    parts = [p for q in store.questions(exam) for p in q.parts]
    for q in store.questions(exam):
        grading.save(exam, sid, {p.id: values[parts.index(p)] for p in q.parts})


def test_example_from_the_specification(graded_exam, store, conn):
    """مثال الطلب: الأول أ 5/5 ب 4/5 = 9/10؛ الثاني أ 8/10 ب 5/5 = 13/15؛ النهائية 22/25."""
    exam, grading, students = graded_exam
    sid = grading.students(exam)[0].student_id
    _grade(grading, store, exam, sid, [5, 4, 8, 5])
    r = next(x for x in results.build(conn, exam).results if x.student_id == sid)
    assert r.questions == [9, 13] and r.final == 22 and r.complete
    assert list(r.parts.values()) == [5, 4, 8, 5]


def test_absent_incomplete_and_stats(graded_exam, store, conn):
    exam, grading, students = graded_exam
    present = grading.students(exam)
    _grade(grading, store, exam, present[0].student_id, [5, 5, 10, 5])      # 25
    _grade(grading, store, exam, present[1].student_id, [2, 3, 4, 1])       # 10
    q1 = store.questions(exam)[0]
    grading.save(exam, present[2].student_id, {p.id: 1 for p in q1.parts})  # ناقص: السؤال الثاني
    reg = results.build(conn, exam)
    by_id = {r.student_id: r for r in reg.results}
    absent = by_id[students[1].student_id]
    assert absent.absent and absent.final is None
    partial = by_id[present[2].student_id]
    assert partial.final is None and partial.questions == [2, None] and partial.partial == 2
    s = reg.stats()
    assert (s["students"], s["absent"], s["incomplete"], s["graded"]) == (5, 1, 2, 2)
    assert (s["average"], s["highest"], s["lowest"], s["passed"]) == (17.5, 25, 10, 1)
    assert s["pass_rate"] == 50.0                     # 1 من 2 مكتمل تصحيحهما؛ الغائب والناقص خارج الحساب


def test_best_n_of_m(store, section, conn):
    from musahhih.core.exams import ExamStore
    assert results.counted_questions([20, 25, 10, 25, 15], 4) == [True, True, False, True, True]
    assert results.counted_questions([5, 5, 5], 2) == [True, True, False]       # التساوي: الأسبق
    assert results.counted_questions([1, 2], 0) == [True, True]


def test_academic_year():
    assert results.academic_year("2026-11-15") == "2026-2027"
    assert results.academic_year("2027-03-01") == "2026-2027"
    assert results.academic_year("2027-09-01") == "2027-2028"
    assert results.academic_year("bad") == ""


def test_excel_and_pdf_exports(graded_exam, store, conn, tmp_path):
    exam, grading, students = graded_exam
    present = grading.students(exam)
    for sid in [s.student_id for s in present]:
        _grade(grading, store, exam, sid, [5, 4, 8, 5])
    reg = results.build(conn, exam)
    path = tmp_path / "r.xlsx"
    export_excel(reg, path, "الرابع العلمي", "أ")
    ws = load_workbook(path).active
    assert ws.sheet_view.rightToLeft
    rows = list(ws.iter_rows(values_only=True))
    header_index = next(i for i, r in enumerate(rows) if r and r[0] == "ت")
    header = rows[header_index]
    final_col = next(i for i, h in enumerate(header) if h and str(h).startswith("الدرجة النهائية"))
    data = rows[header_index + 1: header_index + 1 + len(students)]
    assert [r[final_col] for r in data].count(22) == 4
    assert [r[final_col + 1] for r in data].count("اثنان وعشرون") == 4      # النهائية كتابةً
    assert "غائب" in [r[final_col + 2] for r in data]
    labels = {r[2]: r[3] for r in rows[header_index + 1 + len(students):] if r and len(r) > 3 and r[2]}
    assert labels["نسبة النجاح"] == 1.0                   # الأربعة 22 من 25؛ رقم بتنسيق نسبة مئوية
    ws_rows = list(ws.iter_rows())
    rate_cell = next(r[3] for r in ws_rows if r[2].value == "نسبة النجاح")
    assert "%" in rate_cell.number_format
    # بلا فروع: أعمدة أقل
    export_excel(reg, tmp_path / "s.xlsx", "الرابع العلمي", "أ", with_parts=False)
    short = list(load_workbook(tmp_path / "s.xlsx").active.iter_rows(values_only=True))[header_index]
    assert len([h for h in short if h]) == len([h for h in header if h]) - 4

    pdf = tmp_path / "r.pdf"
    write_register_pdf(reg, pdf, "الرابع العلمي", "أ")
    doc = pymupdf.open(pdf)
    assert len(doc) >= 1 and doc[0].rect.width > doc[0].rect.height       # أفقي
    # الخط مقروء: ارتفاع سطر النص في الجدول لا يقل عن 6 نقاط
    sizes = [span["size"] for block in doc[0].get_text("dict")["blocks"] for line in block.get("lines", [])
             for span in line["spans"] if span["text"].strip()]
    assert sizes and min(sizes) >= 6


def test_results_page(graded_exam, store, conn):
    from musahhih.ui.main_window import MainWindow
    exam, grading, students = graded_exam
    present = grading.students(exam)
    _grade(grading, store, exam, present[0].student_id, [5, 4, 8, 5])
    _grade(grading, store, exam, present[1].student_id, [1, 1, 1, 1])
    window = MainWindow(conn)
    window.show_page(7)
    page = window.results
    page.select_exam(exam)
    assert page.year_box.findData("2026-2027") >= 0
    name_col = 2
    final_col = page.table.columnCount() - 2
    page.sort_box.setCurrentIndex(page.sort_box.findData("high"))
    finals = [page.table.item(r, final_col).text() for r in range(page.table.rowCount())]
    assert finals[:2] == ["22", "4"] and finals.count("—") == 3
    page.search.setText(present[1].full_name.split()[0])
    assert page.table.rowCount() >= 1
    assert present[1].full_name in [page.table.item(r, name_col).text() for r in range(page.table.rowCount())]
    page.search.clear()
    page.parts_box.setChecked(False)
    assert page.table.columnCount() == 3 + 2 + 2
    assert "الغائبون: 1" in page.summary.text()
    assert "نسبة النجاح: \u206650%\u2069" in page.summary.text()     # 22/25 ناجح و 4/25 راسب
    assert page.table.horizontalHeaderItem(3).text().startswith("س1")
    # عناوين الأعمدة لا تُقصّ: عرض كل عمود يتسع لأطول سطر في عنوانه بالخط العريض
    from PySide6.QtGui import QFont, QFontMetrics
    f = QFont(page.table.horizontalHeader().font())
    f.setBold(True)
    m = QFontMetrics(f)
    for c in range(page.table.columnCount()):
        if c == 2:
            continue
        text = page.table.horizontalHeaderItem(c).text()
        assert page.table.columnWidth(c) >= max(m.horizontalAdvance(t) for t in text.split("\n")) + 20, text


def test_pass_rate_edge_cases():
    from musahhih.core.results_export import percent
    assert percent(None) == "—"
    assert percent(50.0) == "\u206650%\u2069" and percent(66.7) == "\u206666.7%\u2069"


def test_wrong_year_warning_and_date_fix(qapp, data_dir, store, conn, exam, monkeypatch):
    from musahhih.core.roster import Roster
    from musahhih.sheet import workflow
    from musahhih.ui import exam_dialogs
    from musahhih.ui.main_window import MainWindow
    workflow.approve(store, Roster(conn), exam)
    store.set_date(exam, "2025-03-01")                      # تاريخ خاطئ: سنة 2024-2025
    monkeypatch.setattr(exam_dialogs.DateDialog, "exec", lambda self: 1)
    monkeypatch.setattr(exam_dialogs.DateDialog, "value", lambda self: "2026-11-15")
    window = MainWindow(conn)
    window.show_page(7)
    page = window.results
    page.select_exam(exam)
    assert not page.year_warning.isHidden() and "2024-2025" in page.year_warning_text.text()
    page.date_button.click()
    assert store.get_exam(exam).exam_date == "2026-11-15"
    assert page.exam_box.currentData() == exam and page.year_warning.isHidden()


def test_renamed_student_shows_new_name_in_register(qapp, data_dir, store, conn, exam):
    from musahhih.core import results
    from musahhih.core.roster import Roster
    from musahhih.sheet import workflow
    roster = Roster(conn)
    workflow.approve(store, roster, exam)
    first = store.exam_students(exam)[0]
    roster.rename_student(first.student_id, "أحمد محمد علي حسين")
    assert store.exam_students(exam)[0].full_name == "أحمد محمد علي حسين"
    names = [r.full_name for r in results.combined(conn, exam).results]
    assert "أحمد محمد علي حسين" in names and first.full_name not in names


def test_printed_register_columns_name_then_final_then_questions(graded_exam, store, conn):
    """في الورقة المطبوعة من اليمين إلى اليسار: الاسم، النهائية، النهائية كتابةً، ثم مجموع كل سؤال."""
    from musahhih.sheet.register_pdf import register_html
    exam, grading, students = graded_exam
    register = results.combined(conn, exam)
    heads = register_html(register, "الرابع العلمي", "أ").split("<tr", 2)[1]
    assert "/ أ" not in heads and "الرقم" not in heads          # بلا أعمدة فروع ولا رقم تعريفي
    # جداول Qt تُرسم من اليسار، فترتيب الأعمدة في HTML معكوس: آخرها (الاسم) يظهر في أقصى اليمين
    order = [heads.index(t) for t in ("اسم الطالب", "النهائية<br>", "كتابةً", "السؤال الأول", "السؤال الثاني")]
    assert order == sorted(order, reverse=True)
    assert heads.split("<th")[-1].split(">", 1)[1].startswith("ت<")    # «ت» آخر عمود = أقصى اليمين


def test_student_added_after_approval_appears_in_register(graded_exam, store, conn, roster):
    """طالبة أُضيفت في «إدارة الطلاب» بعد اعتماد الامتحان تظهر في سجله غائبةً، ويمكن إدخال درجة لها."""
    from musahhih.sheet import workflow
    exam, grading, students = graded_exam
    section = store.get_exam(exam).section_id
    new_id = roster.add_student(section, "سارة جديدة")
    rows = {r.student_id: r for r in results.combined(conn, exam).results}
    assert new_id in rows and rows[new_id].absent and "بعد اعتماد" in rows[new_id].note
    assert rows[new_id].full_name == "سارة جديدة"
    assert new_id in {s.student_id for s in workflow.makeup_candidates(store, exam)}   # تدخل الملحق
    results.set_external_marks(conn, exam, {new_id: 20})                              # أو درجة يدوية
    assert {r.student_id: r.final for r in results.combined(conn, exam).results}[new_id] == 20


def test_names_everywhere_after_rename_and_late_addition(graded_exam, store, conn, roster, tmp_path, monkeypatch):
    """بعد اعتماد الامتحان: تعديل اسم طالبة وإضافة طالبة جديدة يظهران في كل مكان يحتاج الأسماء."""
    import openpyxl

    from musahhih.core import annual, printing
    from musahhih.core.annual_export import export_annual_excel
    from musahhih.core.grading import GradingStore
    from musahhih.core.results_export import export_excel
    from musahhih.core.scans import ScanStore
    from musahhih.sheet import workflow
    from musahhih.sheet.annual_pdf import annual_html
    from musahhih.sheet.register_pdf import register_html
    from musahhih.ui import dialogs
    from musahhih.ui.main_window import MainWindow
    from tests.test_makeup import _grade

    exam, grading, students = graded_exam
    _grade(grading, exam, store)
    section = store.get_exam(exam).section_id
    renamed, new = "زينب حسن كاظم الجبوري", "سارة جديدة"
    roster.rename_student(students[0].student_id, renamed)
    new_id = roster.add_student(section, new)

    def has_both(names):
        names = list(names)
        assert renamed in names and new in names and students[0].full_name not in names, names

    register = results.combined(conn, exam)
    has_both(r.full_name for r in register.results)                              # سجل الدرجات
    html = register_html(register, "الرابع العلمي", "أ")
    assert renamed in html and new in html                                       # السجل المطبوع
    export_excel(register, tmp_path / "r.xlsx", "الرابع العلمي", "أ")
    has_both(c for row in openpyxl.load_workbook(tmp_path / "r.xlsx").active.iter_rows(values_only=True)
             for c in row if isinstance(c, str))                                  # Excel السجل
    report = annual.build(conn, section, "2026-2027")
    has_both(r.full_name for r in report.rows)                                   # السعي السنوي
    assert renamed in annual_html(report) and new in annual_html(report)          # السعي المطبوع
    export_annual_excel(report, tmp_path / "a.xlsx")
    has_both(c for row in openpyxl.load_workbook(tmp_path / "a.xlsx").active.iter_rows(values_only=True)
             for c in row if isinstance(c, str))                                  # Excel السعي
    assert new in {s.full_name for s in workflow.makeup_candidates(store, exam)}     # الملحق
    has_both(s.full_name for s in workflow.improvement_candidates(store, exam))    # التحسين

    # أوراق الطالبة الجديدة: «أوراق الطلاب الجدد» ثم تظهر في الاستيراد والتصحيح
    assert [s.full_name for s in workflow.late_students(store, roster, exam)] == [new]
    path = workflow.add_late_students(store, roster, exam)
    assert path.exists() and store.section_newcomers(exam) == []
    has_both(r.full_name for r in ScanStore(conn).student_report(exam))            # تقرير الاستيراد
    assert new in {s.full_name for s in GradingStore(conn).absent(exam)}            # صفحة التصحيح
    assert renamed in {s.full_name for s in GradingStore(conn).students(exam)}
    assert renamed in {p.full_name for p in printing.build_pages(conn, exam, printing.ORDER_STUDENT)}  # الطباعة
    has_both(r.full_name for r in results.combined(conn, exam).results)

    # تنبيه في الشاشات لطالبة أُضيفت ولم تُطبع لها ورقة
    another = roster.add_student(section, "هدى أخيرة")
    monkeypatch.setattr(dialogs, "info", lambda *a, **k: None)
    window = MainWindow(conn)
    window.show_page(7)
    window.results.select_exam(exam)
    assert "هدى أخيرة" in window.results.summary.text() and "أوراق الطلاب الجدد" in window.results.summary.text()
    window.editor.load(exam)
    assert "هدى أخيرة" in window.editor.info.text()
    assert another in {r.student_id for r in window.results.register.results}
