"""حذف الأوراق المستوردة بالخطأ: المحددة، وأوراق ملف واحد، وجميعها."""
import cv2
import pytest

from musahhih.core.errors import AppError
from musahhih.core.grading import GradingStore
from musahhih.core.roster import Roster
from musahhih.core.scans import ScanStore
from musahhih.scan import importer
from musahhih.sheet import workflow
from tests.test_grading import _pages


@pytest.fixture
def imported(qapp, data_dir, store, conn, exam, tmp_path):
    """أوراق الامتحان مستوردة من ملفين: الطالبان الأولان من a، والبقية من b."""
    pdf = workflow.approve(store, Roster(conn), exam)
    pages = _pages(pdf)
    per = len(pages) // len(store.exam_students(exam))
    scans = ScanStore(conn)
    for name, chunk in (("a", pages[:2 * per]), ("b", pages[2 * per:])):
        files = []
        for i, image in enumerate(chunk):
            path = tmp_path / f"{name}{i}.png"
            cv2.imwrite(str(path), image)
            files.append(path)
        importer.import_files(scans, exam, files)
    return exam, scans, per


def test_delete_selected_and_files_removed(imported):
    exam, scans, per = imported
    pages = scans.pages(exam)
    victims = [pages[0], pages[3]]
    assert scans.delete_many([p.id for p in victims]) == 2
    remaining = {p.id for p in scans.pages(exam)}
    assert all(v.id not in remaining and not v.path.exists() for v in victims)
    assert len(remaining) == len(pages) - 2


def test_delete_one_source_file(imported):
    exam, scans, per = imported
    assert set(scans.sources(exam)) == {f"a{i}.png" for i in range(2 * per)} | {f"b{i}.png" for i in range(3 * per)}
    one = scans.pages(exam)[0]
    assert scans.delete_source(exam, scans.source_file(one)) == 1
    assert scans.source_file(one) not in scans.sources(exam)


def test_delete_all_keeps_marks_and_allows_reimport_and_unapprove(imported, store, conn, tmp_path):
    exam, scans, per = imported
    grading = GradingStore(conn)
    scans.confirm(exam)
    sid = grading.students(exam)[0].student_id
    q1 = store.questions(exam)[0]
    grading.save(exam, sid, {p.id: 1 for p in q1.parts})
    ids = [p.id for p in scans.pages(exam)]
    assert scans.graded_students(exam, ids) == [sid]                         # للتنبيه قبل الحذف
    with pytest.raises(AppError):
        store.unapprove(exam)                                                # ما دامت هناك أوراق
    assert scans.delete_all(exam) == len(ids)
    assert scans.pages(exam) == [] and not scans.is_confirmed(exam)
    assert grading.marks(exam)                                               # الدرجات باقية
    assert sid not in {s.student_id for s in grading.students(exam)}         # الطالب يظهر غائباً حتى إعادة أوراقه
    with pytest.raises(AppError, match="درجات"):                             # الدرجات تمنع إلغاء الاعتماد
        store.unapprove(exam)


def test_unapprove_possible_after_deleting_all_when_nothing_graded(imported, store):
    exam, scans, per = imported
    scans.delete_all(exam)
    store.unapprove(exam)                                                    # استيراد خاطئ بلا تصحيح: يُعاد العمل
    assert not store.get_exam(exam).approved


def test_import_page_delete_actions(imported, store, conn, monkeypatch):
    from musahhih.ui import dialogs
    from musahhih.ui.main_window import MainWindow
    exam, scans, per = imported
    grading = GradingStore(conn)
    sid = store.exam_students(exam)[0].student_id
    q1 = store.questions(exam)[0]
    grading.save(exam, sid, {p.id: 1 for p in q1.parts})
    asked, answers = [], []
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: asked.append(a[1]) or answers.pop(0))
    monkeypatch.setattr(dialogs, "info", lambda *a, **k: None)

    window = MainWindow(conn)
    window.show_page(5)
    page = window.scan
    page.select_exam(exam)
    total = len(scans.pages(exam))
    assert page.table.rowCount() == 0                         # «ما يحتاج مراجعة»: كلها سليمة
    page.filter_box.setCurrentIndex(page.filter_box.findData("all"))
    assert page.table.rowCount() == total and page.delete_all_button.isEnabled()

    from PySide6.QtCore import QItemSelectionModel

    def pick(*rows):     # كالنقر مع Ctrl على عدة صفوف
        model = page.table.selectionModel()
        model.clearSelection()
        for r in rows:
            model.select(page.table.model().index(r, 0),
                         QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)

    # الأوراق المصححة لا تُحذف إلا بعد أرشيف محدَّث للامتحان
    from musahhih.sheet import archive
    archive.create(conn, exam)

    # حذف ورقتين محددتين، مع تنبيه بأسماء من لهم درجات
    pick(0, 1)
    assert page._selected_ids() and len(page._selected_ids()) == 2 and "(2)" in page.delete_button.text()
    answers.append(False)                                      # رفض: لا يُحذف شيء
    page._delete()
    assert len(scans.pages(exam)) == total
    assert store.exam_students(exam)[0].full_name in asked[-1]  # الطالب الأول له درجات
    answers.append(True)
    page._delete()
    assert len(scans.pages(exam)) == total - 2 and page.table.rowCount() == total - 2

    # حذف أوراق ملف واحد
    pick(0)
    name = scans.source_file(page._selected())
    answers.append(True)
    page._delete_file()
    assert name not in scans.sources(exam)

    # حذف الكل: تأكيدان
    answers.extend([True, False])                              # رفض في التأكيد الأخير
    page._delete_all()
    assert scans.pages(exam)
    answers.extend([True, True])
    page._delete_all()
    assert scans.pages(exam) == [] and page.table.rowCount() == 0 and not page.delete_all_button.isEnabled()


def test_graded_sheets_need_current_archive_before_delete(qapp, data_dir, store, conn, exam, tmp_path, monkeypatch):
    from musahhih.core.grading import GradingStore
    from musahhih.sheet import archive
    from musahhih.ui import dialogs
    from musahhih.ui.main_window import MainWindow
    from tests.test_makeup import _grade, _import
    from musahhih.core.roster import Roster
    from musahhih.sheet import workflow
    pdf = workflow.approve(store, Roster(conn), exam)
    _import(pdf, exam, conn, tmp_path, "x")
    _grade(GradingStore(conn), exam, store)
    answers = []
    monkeypatch.setattr(dialogs, "info", lambda *a, **k: None)
    monkeypatch.setattr(dialogs, "confirm", lambda parent, text, **k: answers.append(text) or "أرشفة" not in text)
    window = MainWindow(conn)
    window.show_page(5)
    page = window.scan
    page.select_exam(exam)
    page.filter_box.setCurrentIndex(page.filter_box.findData("all"))
    page._delete_all()                                       # رُفضت الأرشفة ← لا حذف
    assert ScanStore(conn).pages(exam) and "أرشفة" in answers[0]
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)
    page._delete_all()                                       # أرشفة ثم حذف
    assert archive.is_current(conn, exam) and not ScanStore(conn).pages(exam)
