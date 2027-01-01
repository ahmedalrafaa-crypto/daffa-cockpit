"""المزامنة مع الموبايل: PDF للسجلات والسعي السنوي في مجلد سحابي، تُحدَّث عند التغيير فقط."""
import pytest

from musahhih.core import results
from musahhih.core.errors import AppError
from musahhih.core.settings import Settings
from musahhih.sheet import mobile_sync

from tests.test_grading import _pages, graded_exam  # noqa: F401
from tests.test_makeup import _grade


def _files(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.pdf"))


def test_sync_writes_only_changes_and_cleans_up(graded_exam, store, conn, tmp_path):
    exam, grading, students = graded_exam
    _grade(grading, exam, store)
    cloud = tmp_path / "Google Drive"
    with pytest.raises(AppError, match="غير موجود"):
        mobile_sync.sync(conn, cloud)
    cloud.mkdir()
    first = mobile_sync.sync(conn, cloud)
    root = cloud / mobile_sync.ROOT_NAME
    files = _files(root)
    assert first.written == 2 and files == [
        "2026-2027/الرابع العلمي - أ/السعي السنوي.pdf",
        "2026-2027/الرابع العلمي - أ/سجل - امتحان الشهر الأول - 2026-11-15.pdf"]
    assert not list(root.rglob("*.tmp"))
    assert mobile_sync.sync(conn, cloud).unchanged == 2                      # لا تغيير: لا كتابة

    register = root / files[1]
    stamp = register.stat().st_mtime_ns
    results.set_external_marks(conn, exam, {students[1].student_id: 20})      # تغيّرت درجة
    again = mobile_sync.sync(conn, cloud)
    assert again.written == 2 and register.stat().st_mtime_ns != stamp       # السجل والسعي

    store.set_date(exam, "2026-11-20")                                        # تغيّر اسم الملف
    moved = mobile_sync.sync(conn, cloud)
    assert moved.removed == 1 and "سجل - امتحان الشهر الأول - 2026-11-20.pdf" in _files(root)[1]
    (root / "ملاحظاتي.pdf").write_text("x")                                   # ملف المدرّس لا يُمس
    mobile_sync.sync(conn, cloud, force=True)
    assert (root / "ملاحظاتي.pdf").exists()


def test_auto_sync_only_when_enabled(graded_exam, conn, tmp_path):
    settings = Settings(conn)
    assert mobile_sync.auto_sync(conn) is None
    settings.set(mobile_sync.FOLDER_KEY, str(tmp_path / "غير موجود"))
    settings.set(mobile_sync.ENABLED_KEY, "1")
    assert mobile_sync.auto_sync(conn) is None                                # مجلد غائب: بلا خطأ
    settings.set(mobile_sync.FOLDER_KEY, str(tmp_path))
    assert mobile_sync.auto_sync(conn).written >= 1


def test_sync_dialog_from_sidebar(graded_exam, conn, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QFileDialog

    from musahhih.ui import sync_dialog
    from musahhih.ui.main_window import MainWindow
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(tmp_path))
    seen = []

    def fake_exec(dialog):
        dialog._choose()
        seen.append(dialog.status.text())
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(sync_dialog.SyncDialog, "exec", fake_exec)
    window = MainWindow(conn)
    window.mobile_button.click()
    assert "آخر مزامنة" in seen[0] and "كُتب 2 ملف" in seen[0]
    assert Settings(conn).get(mobile_sync.ENABLED_KEY) == "1"
    assert _files(tmp_path / mobile_sync.ROOT_NAME)
    window.close()                                                            # مزامنة عند الإغلاق بلا خطأ


def test_google_drive_special_folders(graded_exam, conn, tmp_path):
    drive = tmp_path / "G"
    (drive / "Other computers").mkdir(parents=True)
    (drive / "My Drive").mkdir()
    with pytest.raises(AppError, match="My Drive"):
        mobile_sync.sync(conn, drive / "Other computers")
    assert mobile_sync.resolve_folder(drive) == drive / "My Drive"       # جذر القرص ← My Drive
    result = mobile_sync.sync(conn, drive)
    assert result.folder == drive / "My Drive" / mobile_sync.ROOT_NAME and result.written >= 1
