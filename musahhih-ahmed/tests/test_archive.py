import pymupdf
import pytest

from musahhih.core.errors import AppError
from musahhih.sheet import archive

from tests.test_grading import graded_exam  # noqa: F401  (امتحان بأوراق ممسوحة وتأكيد استيراد)


def _grade_all(grading, exam, store, students):
    for s in grading.students(exam):
        for q in store.questions(exam):
            grading.save(exam, s.student_id, {p.id: p.max_marks - 1 for p in q.parts})


def test_archive_holds_scans_with_marks_and_register(graded_exam, store, conn, tmp_path):
    exam, grading, students = graded_exam
    assert archive.info(conn, exam) is None
    _grade_all(grading, exam, store, students)
    calls = []
    a = archive.create(conn, exam, lambda d, t: calls.append((d, t)) or True)
    present = grading.students(exam)
    assert a.students == len(present) and calls[-1][0] == calls[-1][1]
    assert a.folder.parts[-4:-2] == (archive.ROOT_NAME, "2026-2027")
    with pymupdf.open(a.sheets) as doc:
        assert doc.page_count == a.pages
        page = doc[0]
        assert page.get_images()                       # صورة المسح نفسها
        text = page.get_text()
        assert str(int(store.questions(exam)[0].parts[0].max_marks - 1)) in text  # الدرجة فوقها
    files = sorted((a.folder / archive.STUDENTS_DIR).iterdir())
    assert len(files) == len(present) and files[0].name.startswith("01 - ")
    assert (a.folder / "سجل الدرجات.pdf").exists() and (a.folder / "سجل الدرجات.xlsx").exists()
    assert archive.is_current(conn, exam)

    # تعديل درجة بعد الأرشفة يجعل الأرشيف قديماً، وإعادة الأرشفة تحدّثه في المكان نفسه
    part = store.questions(exam)[0].parts[0]
    grading.save(exam, present[0].student_id, {part.id: 0})
    assert not archive.is_current(conn, exam)
    again = archive.create(conn, exam)
    assert again.folder == a.folder and archive.is_current(conn, exam)

    # تغيير التاريخ ينقل الأرشيف إلى سنته ويزيل المجلد القديم
    store.set_date(exam, "2025-03-01")
    moved = archive.create(conn, exam)
    assert "2024-2025" in moved.folder.parts and not a.folder.exists()

    copy = archive.copy_to(conn, exam, tmp_path / "فلاش")
    assert (copy / archive.ALL_SHEETS).exists()


def test_cancel_keeps_previous_archive(graded_exam, store, conn):
    exam, grading, students = graded_exam
    first = archive.create(conn, exam)
    with pytest.raises(AppError, match="أُوقفت"):
        archive.create(conn, exam, lambda d, t: False)
    assert first.sheets.exists() and not first.folder.with_name(first.folder.name + ".جديد").exists()


def test_safe_name():
    assert archive.safe_name('امتحان: "أ/ب"?') == "امتحان- -أ-ب--"


def test_archive_page(graded_exam, store, conn, monkeypatch):
    from musahhih.ui import dialogs
    from musahhih.ui.main_window import MainWindow
    infos = []
    monkeypatch.setattr(dialogs, "info", lambda parent, text, title="": infos.append(text))
    monkeypatch.setattr(dialogs, "error", lambda parent, text, title="": infos.append("خطأ " + text))
    exam, grading, students = graded_exam
    window = MainWindow(conn)
    window.show_page(9)
    page = window.archive
    assert page.table.rowCount() == 1 and page.table.item(0, 5).text() == "غير مؤرشف"
    assert page.archive_button.isEnabled() and not page.sheets_button.isEnabled()
    page.archive_button.click()
    assert infos and "تم حفظ" in infos[-1]
    assert page.table.item(0, 5).text().startswith("✓") and not page.all_button.isEnabled()
