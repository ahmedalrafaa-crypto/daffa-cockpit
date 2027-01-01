"""النسخ الاحتياطي والاستعادة.

- النسخة ملف ZIP واحد فيه: musahhih.db (لقطة متسقة من القاعدة) و manifest.json،
  و(في النسخة الكاملة) كل ملفات مجلد البيانات: الأوراق الممسوحة وملفات الأوراق والأرشيف...
- النسخة التلقائية: القاعدة فقط (كل الدرجات والطلاب والامتحانات)، عند الإغلاق إن تغيّر شيء،
  ويُحتفظ بآخر KEEP_AUTO منها.
- الاستعادة: تتحقق من الملف أولاً، ثم تأخذ نسخة كاملة من الوضع الحالي (للتراجع)، ثم تستبدل البيانات.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .. import __version__, paths
from .db import SCHEMA_VERSION
from .errors import AppError
from .settings import Settings

FOLDER_KEY = "backup_folder"
AUTO_KEY = "backup_auto"
LAST_KEY = "backup_last"
HASH_KEY = "backup_last_hash"
FOLDER_NAME = "مصحح أحمد - نسخ احتياطية"
AUTO_PREFIX = "نسخة تلقائية"
FULL_PREFIX = "نسخة كاملة"
SAFETY_PREFIX = "قبل الاستعادة"
KEEP_AUTO = 10
DB_NAME = "musahhih.db"
MANIFEST = "manifest.json"
SKIP_DIRS = {"backups", "logs"}          # لا تُنسخ ولا تُستبدل عند الاستعادة


@dataclass(frozen=True)
class BackupInfo:
    path: Path
    created: str
    full: bool
    version: str
    schema: int
    students: int
    exams: int

    @property
    def label(self) -> str:
        kind = "كاملة (مع الأوراق)" if self.full else "البيانات والدرجات"
        return f"{self.created} — {kind} — {self.students} طالب، {self.exams} امتحان"


def _snapshot(conn: sqlite3.Connection, target: Path) -> None:
    """لقطة متسقة من القاعدة المفتوحة (تشمل ما في ملف WAL)."""
    out = sqlite3.connect(str(target))
    try:
        conn.backup(out)
    finally:
        out.close()


def _counts(db: Path) -> tuple[int, int, int]:
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        schema = c.execute("PRAGMA user_version").fetchone()[0]
        students = c.execute("SELECT COUNT(*) FROM students").fetchone()[0]
        exams = c.execute("SELECT COUNT(*) FROM exams").fetchone()[0]
        return schema, students, exams
    finally:
        c.close()


def _data_files(base: Path):
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(base)
        if not path.is_file() or rel.parts[0] in SKIP_DIRS or rel.parts[0].startswith(DB_NAME):
            continue
        if path.suffix.lower() == ".tmp":
            continue
        yield path, rel.as_posix()


def _write_zip(conn: sqlite3.Connection, target: Path, full: bool, progress=None) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    with tempfile.TemporaryDirectory() as work:
        db = Path(work) / DB_NAME
        _snapshot(conn, db)
        schema, students, exams = _counts(db)
        manifest = {"app": "musahhih", "version": __version__, "schema": schema, "full": full,
                    "created": datetime.now().strftime("%Y-%m-%d %H:%M"), "students": students, "exams": exams}
        files = list(_data_files(paths.data_dir())) if full else []
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
                z.write(db, DB_NAME)
                for i, (path, rel) in enumerate(files, 1):
                    z.write(path, "data/" + rel)
                    if progress:
                        progress(i, len(files))
            os.replace(tmp, target)
        except OSError as exc:
            Path(tmp).unlink(missing_ok=True)
            raise AppError(f"تعذر حفظ النسخة الاحتياطية في:\n{target.parent}\n({exc.strerror or exc})") from None
    return target


def backup_folder(conn: sqlite3.Connection) -> Path | None:
    folder = Settings(conn).get(FOLDER_KEY)
    return Path(folder) / FOLDER_NAME if folder else None


def _stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H%M%S")


def create_backup(conn: sqlite3.Connection, folder: Path | str | None = None, full: bool = True,
                  progress=None) -> Path:
    """نسخة يدوية. folder: المجلد المختار (تُنشأ داخله «مصحح أحمد - نسخ احتياطية»)."""
    base = Path(folder) / FOLDER_NAME if folder else backup_folder(conn)
    if base is None:
        raise AppError("اختر أولاً مكان حفظ النسخ الاحتياطية.")
    if not base.parent.is_dir():
        raise AppError(f"المجلد غير موجود:\n{base.parent}\nإن كان فلاشاً أو Google Drive فتأكد أنه متصل.")
    prefix = FULL_PREFIX if full else AUTO_PREFIX
    path = _write_zip(conn, base / f"{prefix} {_stamp()}.zip", full, progress)
    Settings(conn).set(LAST_KEY, datetime.now().strftime("%Y-%m-%d %H:%M"))
    return path


_VOLATILE = (LAST_KEY, HASH_KEY, "mobile_sync_last", "mobile_sync_state")


def _db_hash(conn: sqlite3.Connection) -> str:
    """بصمة محتوى القاعدة؛ لا تُحتسب أوقات المزامنة والنسخ نفسها تغييراً."""
    h = hashlib.sha256()
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for table in tables:
        for row in conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid'):
            if table == "settings" and row[0] in _VOLATILE:
                continue
            h.update(repr((table, tuple(row))).encode())
    return h.hexdigest()


def auto_backup(conn: sqlite3.Connection) -> Path | None:
    """عند الإغلاق: نسخة للقاعدة إن كانت مفعّلة وتغيّر شيء منذ آخر نسخة. لا يُظهر أخطاء."""
    settings = Settings(conn)
    try:
        base = backup_folder(conn)
        if settings.get(AUTO_KEY) != "1" or base is None or not base.parent.is_dir():
            return None
        digest = _db_hash(conn)
        if digest == settings.get(HASH_KEY) and any(base.glob(f"{AUTO_PREFIX} *.zip")):
            return None
        path = _write_zip(conn, base / f"{AUTO_PREFIX} {_stamp()}.zip", full=False)
        for old in sorted(base.glob(f"{AUTO_PREFIX} *.zip"))[:-KEEP_AUTO]:
            old.unlink(missing_ok=True)
        settings.set(HASH_KEY, digest)
        settings.set(LAST_KEY, datetime.now().strftime("%Y-%m-%d %H:%M"))
        return path
    except Exception:
        return None


def read_backup(path: Path | str) -> BackupInfo:
    """يتحقق من ملف النسخة ويقرأ معلوماته، دون أن يغيّر شيئاً."""
    path = Path(path)
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if DB_NAME not in names:
                raise AppError("هذا الملف ليس نسخة احتياطية من «مصحّح أحمد».")
            manifest = json.loads(z.read(MANIFEST)) if MANIFEST in names else {}
            with tempfile.TemporaryDirectory() as work:
                z.extract(DB_NAME, work)
                db = Path(work) / DB_NAME
                c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                try:
                    ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                finally:
                    c.close()
                if not ok:
                    raise AppError("ملف النسخة الاحتياطية تالف.")
                schema, students, exams = _counts(db)
    except (zipfile.BadZipFile, sqlite3.DatabaseError, KeyError, ValueError, OSError):
        raise AppError("تعذرت قراءة الملف: ليس نسخة احتياطية سليمة من «مصحّح أحمد».") from None
    if schema > SCHEMA_VERSION:
        raise AppError("هذه النسخة أُخذت بإصدار أحدث من البرنامج. حدّث البرنامج أولاً ثم استعدها.")
    full = bool(manifest.get("full")) or any(n.startswith("data/") for n in names)
    return BackupInfo(path, manifest.get("created", ""), full, manifest.get("version", ""), schema, students, exams)


def list_backups(folder: Path | None) -> list[BackupInfo]:
    if folder is None or not folder.is_dir():
        return []
    items = []
    for p in sorted(folder.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            items.append(read_backup(p))
        except AppError:
            continue
    return items


def safety_backup(conn: sqlite3.Connection) -> Path:
    """نسخة كاملة من الوضع الحالي قبل الاستعادة، داخل مجلد البيانات (backups)."""
    return _write_zip(conn, paths.backups_dir() / f"{SAFETY_PREFIX} {_stamp()}.zip", full=True)


def restore(path: Path | str) -> BackupInfo:
    """يستبدل البيانات بمحتوى النسخة. يجب أن تكون القاعدة مغلقة قبل الاستدعاء.
    النسخة الكاملة تستبدل كل ملفات البيانات؛ نسخة القاعدة وحدها تستبدل القاعدة وتُبقي الأوراق كما هي."""
    info = read_backup(path)
    base = paths.data_dir()
    db = paths.db_path()
    with tempfile.TemporaryDirectory(dir=base) as work:
        work = Path(work)
        with zipfile.ZipFile(info.path) as z:
            for name in z.namelist():
                target = (work / name).resolve()
                if not str(target).startswith(str(work.resolve())):     # مسارات خبيثة
                    raise AppError("ملف النسخة الاحتياطية غير صالح.")
            z.extractall(work)
        try:
            for suffix in ("-wal", "-shm"):
                Path(str(db) + suffix).unlink(missing_ok=True)
            os.replace(work / DB_NAME, db)
            if info.full:
                for child in base.iterdir():
                    if child.name in SKIP_DIRS or child.name.startswith(DB_NAME) or child == work:
                        continue
                    shutil.rmtree(child) if child.is_dir() else child.unlink()
                data = work / "data"
                if data.is_dir():
                    for child in data.iterdir():
                        shutil.move(str(child), str(base / child.name))
        except OSError as exc:
            raise AppError(f"تعذرت الاستعادة: {exc.strerror or exc}\n"
                           f"أغلق أي ملف مفتوح من مجلد البيانات ثم أعد المحاولة.\n"
                           f"بياناتك السابقة محفوظة في:\n{paths.backups_dir()}") from None
    return info
