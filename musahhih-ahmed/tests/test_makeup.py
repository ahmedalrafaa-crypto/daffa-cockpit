import cv2
import pytest

from musahhih.core import results
from musahhih.core.errors import AppError
from musahhih.core.grading import GradingStore
from musahhih.core.roster import Roster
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
