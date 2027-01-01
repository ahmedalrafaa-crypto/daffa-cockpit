"""اختبار دخاني للواجهة: تُبنى النافذة وتعرض البيانات الحقيقية من القاعدة."""
import pytest
from PySide6.QtWidgets import QApplication

from musahhih.app import create_app
from musahhih.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def app(qapp):
    return qapp


def test_navigation_and_live_data(app, conn, roster, section, tmp_path, monkeypatch):
    monkeypatch.setenv("MUSAHHIH_DATA", str(tmp_path))
    roster.add_students(section, ["زينب حسن", "أحمد كريم"])
    window = MainWindow(conn)
    assert [n.text() for n in window.home.numbers] == ["1", "1", "2"]

    window.show_page(1)
    assert window.classes.grades.count() == 1 and window.classes.sections.count() == 1
    window.classes._open_students()
    assert window.stack.currentWidget() is window.students
    assert window.students.section_id() == section
    table = window.students.table
    assert [table.item(r, 2).text() for r in range(table.rowCount())] == ["أحمد كريم", "زينب حسن"]

    window.students.search.setText("زينب")
    assert table.rowCount() == 1
    assert not window.students.rename_button.isEnabled()
    table.setCurrentCell(0, 2)
    assert window.students.rename_button.isEnabled() and window.students.delete_button.isEnabled()


def test_empty_database_disables_actions(app, conn, tmp_path, monkeypatch):
    monkeypatch.setenv("MUSAHHIH_DATA", str(tmp_path))
    window = MainWindow(conn)
    window.show_page(2)
    assert not window.students.add_button.isEnabled()
    assert not window.students.import_button.isEnabled()
    window.show_page(1)
    assert not window.classes.section_add.isEnabled()


def test_exam_editor_flow(qapp, conn, data_dir, store, exam):
    window = MainWindow(conn)
    window.show_page(3)
    assert window.exams.table.rowCount() == 1
    window._open_exam(exam)
    editor = window.editor
    assert window.stack.currentWidget() is editor
    assert editor.tree.topLevelItemCount() == 2 and editor.tree.topLevelItem(0).childCount() == 2
    assert "25 من 25" in editor.sum_label.text() and "✓" in editor.sum_label.text()
    assert editor.add_part.isEnabled() and not editor.approve.isHidden() and editor.open_sheets.isHidden()

    from musahhih.sheet import workflow
    workflow.approve(store, window.roster, exam)
    editor.refresh()
    assert not editor.add_question.isEnabled() and not editor.delete.isEnabled()
    assert editor.approve.isHidden() and not editor.open_sheets.isHidden() and not editor.alignment.isHidden()
    window.show_page(3)
    assert window.exams.table.item(0, 5).text() == "معتمد"


def test_scan_page_lists_only_approved_exams(qapp, conn, data_dir, store, exam):
    window = MainWindow(conn)
    window.show_page(5)
    assert window.scan.exam.count() == 0 and not window.scan.import_button.isEnabled()
    from musahhih.sheet import workflow
    workflow.approve(store, window.roster, exam)
    window.scan.select_exam(exam)
    assert window.scan.exam.count() == 1 and window.scan.import_button.isEnabled()
    assert "الأوراق المستوردة: 0" in window.scan.summary.text()


def test_completing_a_text_only_question(qapp, conn, data_dir, store, exam, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from musahhih.ui import exam_editor_page as page_module

    q = store.add_question(exam, "سؤال قديم بلا درجة")
    window = MainWindow(conn)
    window._open_exam(exam)
    editor = window.editor
    with pytest.raises(Exception, match="بلا فروع ولا درجة"):
        store.check_ready(exam)

    class AutoDialog(page_module.PartDialog):
        def exec(self):
            self.marks.setValue(7)
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(page_module, "PartDialog", AutoDialog)
    question = next(x for x in store.questions(exam) if x.id == q)
    editor._complete_question(question)
    done = next(x for x in store.questions(exam) if x.id == q)
    assert done.intro == "" and [(p.text, p.max_marks) for p in done.parts] == [("سؤال قديم بلا درجة", 7.0)]


def test_editing_single_part_question_edits_its_marks(qapp, conn, data_dir, store, section, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from musahhih.ui import exam_editor_page as page_module

    exam_id = store.create_exam("x", "م", section, "2026-01-01", 10)
    q, part = store.add_question_with_part(exam_id, "عرّف الكثافة.", 4, 3)
    window = MainWindow(conn)
    window._open_exam(exam_id)
    shown = []

    class AutoDialog(page_module.PartDialog):
        def exec(self):
            shown.append(self.windowTitle())
            self.marks.setValue(10)
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(page_module, "PartDialog", AutoDialog)
    window.editor.tree.setCurrentItem(window.editor.tree.topLevelItem(0))
    window.editor._edit()
    assert shown == ["تعديل السؤال"]
    assert store.questions(exam_id)[0].parts[0].max_marks == 10
    window.editor.refresh()
    assert "10 من 10" in window.editor.sum_label.text()


def test_exam_dialog_fits_small_screens_and_keeps_buttons(qapp, conn, data_dir, roster, section):
    from PySide6.QtWidgets import QDialogButtonBox, QScrollArea

    from musahhih.ui.exam_dialogs import ExamDialog

    dialog = ExamDialog(None, roster, defaults={"name": "x", "subject": "م", "total_marks": 100})
    dialog.show()
    qapp.processEvents()
    available = dialog.screen().availableGeometry().height()
    assert dialog.height() <= available
    buttons = dialog.findChild(QDialogButtonBox)
    assert buttons.isVisible() and buttons.mapTo(dialog, buttons.rect().bottomLeft()).y() <= dialog.height()
    assert dialog.findChild(QScrollArea) is not None
    texts = [b.text() for b in buttons.buttons()]
    assert "استيراد" in texts and "إلغاء" in texts


def test_light_theme_overrides_dark_system(qapp):
    """وضع ويندوز الداكن لا يغيّر ألوان البرنامج: الخلفيات فاتحة والنص داكن."""
    from pathlib import Path

    from PySide6.QtGui import QColor, QPalette

    from musahhih.ui.theme import apply_light_theme, stylesheet
    dark = QPalette()
    for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base):
        dark.setColor(role, QColor("#202020"))
    qapp.setPalette(dark)
    apply_light_theme(qapp)
    palette = qapp.palette()
    assert palette.color(QPalette.ColorRole.Window).lightness() > 200
    assert palette.color(QPalette.ColorRole.Base).lightness() > 200
    assert palette.color(QPalette.ColorRole.Text).lightness() < 80
    sheet = stylesheet()
    assert "{ICONS}" not in sheet
    for icon in ("up.svg", "down.svg"):
        assert icon in sheet
    icons = Path(sheet.split("url(")[1].split(")")[0]).parent
    assert (icons / "up.svg").exists() and (icons / "down.svg").exists()


def test_selftest_runs_full_path(qapp, tmp_path, monkeypatch):
    """الفحص الذاتي لملف EXE: إنشاء أوراق، قراءة QR، سجل، Excel، نسخة احتياطية، الواجهة."""
    from musahhih import selftest
    monkeypatch.setenv("MUSAHHIH_DATA", str(tmp_path))          # يُعاد بعد الاختبار
    report = tmp_path / "report.txt"
    assert selftest.run(report) == 0, report.read_text(encoding="utf-8")
    assert report.read_text(encoding="utf-8").endswith("OK")
