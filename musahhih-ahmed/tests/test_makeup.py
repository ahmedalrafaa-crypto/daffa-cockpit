import cv2
import pytest

from musahhih.core import results
from musahhih.core.errors import AppError
from musahhih.core.grading import GradingStore
from musahhih.core.roster import Roster, name_key
from musahhih.core.scans import ScanStore
from musahhih.scan import importer
from musahhih.sheet import workflow

from tests.test_grading import _pages, graded_exam  # noqa: F401


def _grade(grading, exam_id, store, value_of=lambda p: p.max_marks):
    for s in grading.students(exam_id):
        for q in store.questions(exam_id):
            grading.save(exam_id, s.student_id, {p.id: value_of(p) for p in q.parts})


def _import(pdf, exam_id, conn, tmp_path, prefix):
    files = []
    for i, image in enumerate(_pages(pdf)):
        path = tmp_path / f"{prefix}{i}.png"
        cv2.imwrite(str(path), image)
        files.append(path)
    scans = ScanStore(conn)
    importer.import_files(scans, exam_id, files)
    scans.confirm(exam_id)


def test_makeup_marks_join_the_original_register(graded_exam, store, conn, tmp_path):
    exam, grading, students = graded_exam                  # الطالب الثاني غائب
    _grade(grading, exam, store)
    before = results.combined(conn, exam)
    absent = [r for r in before.results if r.absent]
    assert len(absent) == 1 and before.stats()["absent"] == 1

    makeup = store.create_makeup(exam, "2026-12-14")
    m = store.get_exam(makeup)
    assert m.is_makeup and m.makeup_of == exam and m.name.endswith("ملحق") and not m.approved
    assert [len(q.parts) for q in store.questions(makeup)] == [len(q.parts) for q in store.questions(exam)]
    assert [s.full_name for s in workflow.makeup_candidates(store, makeup)] == [absent[0].full_name]

    pdf = workflow.approve(store, Roster(conn), makeup)
    assert [s.student_id for s in store.exam_students(makeup)] == [absent[0].student_id]
    _import(pdf, makeup, conn, tmp_path, "m")
    _grade(GradingStore(conn), makeup, store, lambda p: p.max_marks - 1)

    after = results.combined(conn, exam)
    row = next(r for r in after.results if r.student_id == absent[0].student_id)
    assert not row.absent and row.source == m.name and row.complete
    first_part = store.questions(exam)[0].parts[0]
    assert row.parts[first_part.id] == first_part.max_marks - 1   # درجات الفروع في أعمدة الأصلي
    assert row.final == m.total_marks - sum(len(q.parts) for q in store.questions(makeup))
    s = after.stats()
    assert s["absent"] == 0 and s["incomplete"] == 0 and s["graded"] == len(students)
    # سجل الملحق نفسه يبقى خاصاً به
    assert len(results.combined(conn, makeup).results) == 1

    # الغائب الذي دخل ملحقاً معتمداً لا يُرشَّح لملحق آخر، والأصلي لا يُلغى اعتماده وله ملحق
    assert workflow.makeup_candidates(store, exam) == []
    with pytest.raises(AppError):
        store.unapprove(exam)


def test_makeup_with_different_total_is_scaled(graded_exam, store, conn, tmp_path):
    exam, grading, students = graded_exam
    makeup = store.create_makeup(exam, "2026-12-14")
    # ملحق بأسئلة مختلفة ودرجة كلية 50 (ضعف الأصلي 25)
    for q in store.questions(makeup):
        store.delete_question(q.id)
    q = store.add_question(makeup)
    store.add_part(q, "سؤال الملحق", 50, 5)
    store.update_exam(makeup, store.get_exam(makeup).name, "الفيزياء", store.get_exam(makeup).section_id,
                      "2026-12-14", 50, 45, "")
    pdf = workflow.approve(store, Roster(conn), makeup)
    _import(pdf, makeup, conn, tmp_path, "d")
    _grade(GradingStore(conn), makeup, store, lambda p: 40)
    row = next(r for r in results.combined(conn, exam).results if r.source)
    assert row.final == 20                                   # 40 من 50 ← 20 من 25
    assert row.questions == [None, None]                     # أسئلة مختلفة: لا تُعرض مجاميع الأسئلة


def test_makeup_requires_approved_original_and_absent_students(store, roster, conn, exam, data_dir, qapp):
    with pytest.raises(AppError, match="اعتمد"):
        store.create_makeup(exam, "2026-12-14")
    workflow.approve(store, roster, exam)
    makeup = store.create_makeup(exam, "2026-12-14")
    # لا أوراق مستوردة للأصلي بعد: كل الطلاب «غائبون» فيُرشَّحون للملحق
    assert len(workflow.makeup_candidates(store, makeup)) == 5
    with pytest.raises(AppError, match="ملحق"):
        store.unapprove(exam)
    assert store.create_makeup(makeup, "2026-12-15") and store.makeups(exam)[-1].name.endswith("ملحق 2")


def test_makeup_from_editor_and_results_note(graded_exam, store, conn, monkeypatch):
    from musahhih.ui import dialogs
    from musahhih.ui.main_window import MainWindow
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(dialogs, "info", lambda *a, **k: None)
    exam, grading, students = graded_exam
    _grade(grading, exam, store)
    window = MainWindow(conn)
    window.show_page(7)
    window.results.select_exam(exam)
    assert "بلا درجة (غائبون)" in window.results.summary.text()
    window.editor.load(exam)
    window.show_page(4)
    assert window.editor.makeup_button.isVisibleTo(window.editor)
    window.editor.makeup_button.click()
    makeup = window.editor.exam_id
    assert makeup != exam and store.get_exam(makeup).makeup_of == exam
    assert "امتحان ملحق" in window.editor.info.text() and window.editor.approve.isVisibleTo(window.editor)
    assert not window.editor.makeup_button.isVisibleTo(window.editor)


def test_marks_survive_deleting_original_scans(graded_exam, store, conn):
    """حذف أوراق الامتحان الأصلي (مثلاً أثناء استيراد الملحق) لا يُخفي درجات من صُحح لهم."""
    exam, grading, students = graded_exam
    _grade(grading, exam, store)
    complete = {r.student_id for r in results.combined(conn, exam).results if r.complete}
    ScanStore(conn).delete_all(exam)
    after = results.combined(conn, exam)
    assert {r.student_id for r in after.results if r.complete} == complete
    assert after.stats()["absent"] == 1
    assert len(workflow.makeup_candidates(store, exam)) == 1   # الغائب فعلاً فقط


def test_improvement_exam_keeps_the_higher_mark(graded_exam, store, conn, tmp_path):
    """امتحان تحسين لطالبين يختارهما المدرّس: تُعتمد الدرجة الأعلى بين الأصلي والتحسين."""
    from musahhih.core import annual
    from musahhih.core.exams import IMPROVE
    from musahhih.core.results_export import status_text

    exam, grading, students = graded_exam
    _grade(grading, exam, store, lambda p: p.max_marks - 2)            # كل الحاضرين: 25 - 8 = 17
    before = {r.student_id: r for r in results.combined(conn, exam).results}
    present = [s for s in students if not before[s.student_id].absent]
    up, down = present[0].student_id, present[1].student_id
    absent = next(s.student_id for s in students if before[s.student_id].absent)

    improve = store.create_makeup(exam, "2026-12-20", IMPROVE)
    e = store.get_exam(improve)
    assert e.is_improvement and not e.is_absent_makeup and e.name.endswith("تحسين")
    assert [s.student_id for s in workflow.improvement_candidates(store, improve)] \
        == [s.student_id for s in sorted(store.exam_students(exam), key=lambda s: name_key(s.full_name))]
    with pytest.raises(AppError, match="اختر"):
        workflow.approve(store, Roster(conn), improve)

    pdf = workflow.approve(store, Roster(conn), improve, student_ids=[up, down, absent])
    assert {s.student_id for s in store.exam_students(improve)} == {up, down, absent}
    assert absent not in {s.student_id for s in workflow.late_students(store, Roster(conn), improve)}
    _import(pdf, improve, conn, tmp_path, "i")
    g = GradingStore(conn)
    marks = {up: lambda p: p.max_marks, down: lambda p: p.max_marks - 3, absent: lambda p: p.max_marks - 1}
    for s in g.students(improve):
        for q in store.questions(improve):
            g.save(improve, s.student_id, {p.id: marks[s.student_id](p) for p in q.parts})

    after = {r.student_id: r for r in results.combined(conn, exam).results}
    assert after[up].final == 25 and after[up].source == e.name and status_text(after[up]) == "مكتمل (تحسين)"
    assert "17" in after[up].note
    assert after[down].final == 17 and not after[down].source and "الأعلى" in after[down].note   # 13 أقل
    assert after[absent].final == 21 and not after[absent].absent                               # الغائب: درجة التحسين
    # السعي السنوي يأخذ الدرجة المعتمدة (الأعلى)
    row = next(r for r in annual.build(conn, store.get_exam(exam).section_id, "2026-2027").rows if r.student_id == up)
    assert row.scores[exam].value == 100
    # الغائب الذي أدى التحسين لا يُرشَّح لملحق
    assert absent not in {s.student_id for s in workflow.makeup_candidates(store, exam)}


def test_improvement_from_editor_with_student_picker(graded_exam, store, conn, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QDialog

    from musahhih.ui import dialogs, exam_editor_page
    from musahhih.ui.exam_dialogs import StudentPickerDialog
    from musahhih.ui.main_window import MainWindow
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(dialogs, "info", lambda *a, **k: None)
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda *a: True)
    exam, grading, students = graded_exam
    _grade(grading, exam, store)
    shown = []

    class Picker(StudentPickerDialog):
        def exec(self):
            shown.append([self.list.item(i).text() for i in range(self.list.count())])
            self.search.setText(students[0].full_name)     # البحث ثم «تحديد الكل» يحدد الظاهر فقط
            self._set_all(Qt.CheckState.Checked)
            return QDialog.DialogCode.Accepted
    monkeypatch.setattr(exam_editor_page, "StudentPickerDialog", Picker)

    window = MainWindow(conn)
    window.editor.load(exam)
    window.show_page(4)
    assert window.editor.improve_button.isVisibleTo(window.editor)
    window.editor.improve_button.click()
    improve = window.editor.exam_id
    assert store.get_exam(improve).is_improvement and "امتحان تحسين" in window.editor.info.text()
    window.editor.approve.click()
    assert [s.student_id for s in store.exam_students(improve)] == [students[0].student_id]
    assert any("(17)" in t or "(25)" in t for t in shown[0])           # درجة كل طالب الحالية بجانب اسمه
    assert window.editor.late_button.text() == "إضافة طلاب للتحسين"
    assert not window.editor.improve_button.isVisibleTo(window.editor)


def test_external_improvement_marks_typed_in_register(graded_exam, store, conn, monkeypatch):
    """امتحان تحسين أُجري خارج البرنامج: تُدخل الدرجة النهائية يدوياً وتُعتمد الأعلى."""
    from PySide6.QtWidgets import QDialog

    from musahhih.core import annual
    from musahhih.core.results_export import status_text
    from musahhih.ui import results_page
    from musahhih.ui.main_window import MainWindow

    exam, grading, students = graded_exam
    _grade(grading, exam, store, lambda p: p.max_marks - 2)            # 17 من 25
    rows = {r.student_id: r for r in results.combined(conn, exam).results}
    up, down = [s.student_id for s in students if not rows[s.student_id].absent][:2]
    absent = next(sid for sid, r in rows.items() if r.absent)

    with pytest.raises(AppError):
        results.set_external_marks(conn, exam, {up: 26})                # أكبر من الدرجة الكلية
    with pytest.raises(AppError):
        results.set_external_marks(conn, exam, {up: 20.5})              # أعداد صحيحة فقط
    results.set_external_marks(conn, exam, {up: 23, down: 15, absent: 19})
    after = {r.student_id: r for r in results.combined(conn, exam).results}
    assert after[up].final == 23 and status_text(after[up]) == "مكتمل (تحسين)" and "17" in after[up].note
    assert after[down].final == 17 and "الأعلى" in after[down].note
    assert after[absent].final == 19 and not after[absent].absent
    assert results.combined(conn, exam, external=False).results[0].final in (17, None)
    section = store.get_exam(exam).section_id
    row = next(r for r in annual.build(conn, section, "2026-2027").rows if r.student_id == up)
    assert row.scores[exam].value == 92                                  # 23 من 25 ← 92 من 100

    # من الشاشة: حذف درجة الطالب الأول وتعديل الثاني
    def fake_exec(dialog):
        dialog.edits[up].setText("")
        dialog.edits[down].setText("24")
        assert dialog.table.cellWidget(0, 2) is not None
        dialog._save()
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(results_page.ExternalMarksDialog, "exec", fake_exec)
    window = MainWindow(conn)
    window.show_page(7)
    window.results.select_exam(exam)
    assert window.results.external_button.isEnabled()
    window.results.external_button.click()
    assert results.external_marks(conn, exam) == {down: 24, absent: 19}
    final = {r.student_id: r.final for r in window.results.register.results}
    assert final[up] == 17 and final[down] == 24
    assert "تحسّنت درجة 2" in window.results.summary.text()
