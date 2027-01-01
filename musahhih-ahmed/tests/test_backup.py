"""النسخ الاحتياطي والاستعادة."""
import json
import sqlite3
import zipfile

import pytest

from musahhih import paths
from musahhih.core import backup
from musahhih.core.db import SCHEMA_VERSION, open_db
from musahhih.core.errors import AppError
from musahhih.core.roster import Roster
from musahhih.core.settings import Settings


@pytest.fixture
def live(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("MUSAHHIH_DATA", str(data))
    conn = open_db(paths.db_path())
    roster = Roster(conn)
    section = roster.add_section(roster.add_grade("السادس العلمي"), "ب")
    for name in ("زينب علي", "مريم حسن"):
        roster.add_student(section, name)
    sheet = paths.exam_dir(1) / "sheets.pdf"
    sheet.write_bytes(b"%PDF original")
    (paths.logs_dir() / "errors.log").write_text("x")
    yield conn, roster, section, data
    try:
        conn.close()
    except Exception:
        pass


def _count(conn):
    return conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]


def test_full_backup_and_restore(live, tmp_path):
    conn, roster, section, data = live
    usb = tmp_path / "فلاش"
    usb.mkdir()
    path = backup.create_backup(conn, usb, full=True)
    assert path.parent == usb / backup.FOLDER_NAME and path.name.startswith(backup.FULL_PREFIX)
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        manifest = json.loads(z.read("manifest.json"))
    assert {"musahhih.db", "data/exams/00001/sheets.pdf"} <= names
    assert not any(n.startswith(("data/logs", "data/backups", "data/musahhih.db")) for n in names)
    assert manifest["full"] and manifest["students"] == 2 and manifest["schema"] == SCHEMA_VERSION
    info = backup.read_backup(path)
    assert info.full and info.students == 2 and "2 طالب" in info.label
    assert [i.path for i in backup.list_backups(usb / backup.FOLDER_NAME)] == [path]

    # تغييرات بعد النسخة
    roster.add_student(section, "طالبة لاحقة")
    (data / "exams" / "00001" / "sheets.pdf").write_bytes(b"%PDF changed")
    (data / "exams" / "00002").mkdir()
    (data / "exams" / "00002" / "new.pdf").write_bytes(b"new")
    safety = backup.safety_backup(conn)
    assert safety.parent == data / "backups" and backup.read_backup(safety).students == 3
    conn.close()

    backup.restore(path)
    conn2 = open_db(paths.db_path())
    try:
        assert _count(conn2) == 2
    finally:
        conn2.close()
    assert (data / "exams" / "00001" / "sheets.pdf").read_bytes() == b"%PDF original"
    assert not (data / "exams" / "00002").exists()
    assert safety.exists() and (data / "logs" / "errors.log").exists()       # لا تُمس


def test_database_only_restore_keeps_sheets(live, tmp_path):
    conn, roster, section, data = live
    path = backup.create_backup(conn, tmp_path, full=False)
    assert not backup.read_backup(path).full
    roster.add_student(section, "طالبة لاحقة")
    (data / "exams" / "00001" / "later.pdf").write_bytes(b"later")
    conn.close()
    backup.restore(path)
    conn2 = open_db(paths.db_path())
    assert _count(conn2) == 2
    conn2.close()
    assert (data / "exams" / "00001" / "later.pdf").exists()


def test_auto_backup_only_on_change_and_keeps_last(live, tmp_path, monkeypatch):
    conn, roster, section, _ = live
    settings = Settings(conn)
    assert backup.auto_backup(conn) is None                                   # غير مفعّلة
    settings.set(backup.FOLDER_KEY, str(tmp_path))
    settings.set(backup.AUTO_KEY, "1")
    first = backup.auto_backup(conn)
    assert first and first.name.startswith(backup.AUTO_PREFIX)
    assert backup.auto_backup(conn) is None                                   # لا تغيير
    monkeypatch.setattr(backup, "KEEP_AUTO", 2)
    made = []
    for i in range(3):
        roster.add_student(section, f"طالبة {i}")
        monkeypatch.setattr(backup, "_stamp", lambda i=i: f"2027-01-0{i + 2} 100000")
        made.append(backup.auto_backup(conn))
    autos = sorted((tmp_path / backup.FOLDER_NAME).glob(f"{backup.AUTO_PREFIX} *.zip"))
    assert autos == made[1:] and backup.read_backup(autos[-1]).students == 5
    settings.set(backup.FOLDER_KEY, str(tmp_path / "فلاش غير موصول"))
    roster.add_student(section, "أخرى")
    assert backup.auto_backup(conn) is None                                   # بلا خطأ


def test_rejects_bad_files(live, tmp_path):
    conn = live[0]
    bad = tmp_path / "other.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("readme.txt", "x")
    with pytest.raises(AppError, match="ليس نسخة"):
        backup.read_backup(bad)
    (tmp_path / "broken.zip").write_bytes(b"not a zip")
    with pytest.raises(AppError, match="تعذرت قراءة"):
        backup.read_backup(tmp_path / "broken.zip")
    newer = backup.create_backup(conn, tmp_path, full=False)
    db = tmp_path / "n.db"
    with zipfile.ZipFile(newer) as z:
        db.write_bytes(z.read("musahhih.db"))
    c = sqlite3.connect(db)
    c.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    c.close()
    with zipfile.ZipFile(newer, "w") as z:
        z.write(db, "musahhih.db")
    with pytest.raises(AppError, match="أحدث"):
        backup.read_backup(newer)
    with pytest.raises(AppError, match="مكان حفظ"):
        backup.create_backup(conn)


def test_backup_dialog_backup_and_restore(live, tmp_path, monkeypatch, qapp):
    from PySide6.QtWidgets import QApplication, QDialog, QFileDialog

    from musahhih.ui import backup_dialog, dialogs
    from musahhih.ui.main_window import MainWindow
    conn, roster, section, data = live
    drive = tmp_path / "drive"
    drive.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(drive))
    monkeypatch.setattr(dialogs, "info", lambda *a, **k: None)
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(QApplication, "quit", lambda *a: None)
    seen = {}

    def fake_exec(dialog):
        if "path" not in seen:
            dialog._choose()
            dialog._backup()
            seen["path"] = dialog.list.item(0).data(256)
            seen["count"] = dialog.list.count()
            return QDialog.DialogCode.Rejected
        dialog._restore_current()
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(backup_dialog.BackupDialog, "exec", fake_exec)
    window = MainWindow(conn)
    window.backup_button.click()
    assert seen["count"] == 1 and Settings(conn).get(backup.AUTO_KEY) == "1"
    roster.add_student(section, "طالبة لاحقة")
    window.backup_button.click()                                              # استعادة ← إغلاق القاعدة
    conn2 = open_db(paths.db_path())
    assert _count(conn2) == 2
    conn2.close()
    assert list((data / "backups").glob(f"{backup.SAFETY_PREFIX} *.zip"))


def test_close_takes_auto_backup(live, tmp_path, qapp):
    from musahhih.ui.main_window import MainWindow
    conn = live[0]
    Settings(conn).set(backup.FOLDER_KEY, str(tmp_path))
    Settings(conn).set(backup.AUTO_KEY, "1")
    window = MainWindow(conn)
    window.close()
    assert list((tmp_path / backup.FOLDER_NAME).glob(f"{backup.AUTO_PREFIX} *.zip"))
