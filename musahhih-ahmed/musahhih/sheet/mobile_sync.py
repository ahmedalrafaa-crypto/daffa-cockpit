"""المزامنة مع الموبايل: نسخ PDF من سجلات الدرجات والسعي السنوي إلى مجلد سحابي على الحاسوب
(Google Drive أو OneDrive أو Dropbox)، فيرفعها برنامج السحابة ويفتحها المدرّس من موبايله في أي وقت،
حتى والحاسوب مطفأ. حساب السحابة خاص بالمدرّس؛ لا يراها غيره ما لم يشاركها بنفسه.

يُعاد إنشاء ملف فقط إذا تغيّر محتواه (بصمة من الدرجات والأسماء)، ولا يُحذف إلا ما أنشأه البرنامج نفسه.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..core import annual, results
from ..core.errors import AppError
from ..core.exams import ExamStore
from ..core.roster import name_key
from ..core.settings import Settings
from .archive import safe_name

FOLDER_KEY = "mobile_sync_folder"
ENABLED_KEY = "mobile_sync_enabled"
STATE_KEY = "mobile_sync_state"        # {المسار النسبي: البصمة} لما كتبه البرنامج
LAST_KEY = "mobile_sync_last"
ROOT_NAME = "مصحح أحمد - الدرجات"


@dataclass(frozen=True)
class SyncResult:
    written: int
    removed: int
    unchanged: int
    folder: Path


@dataclass(frozen=True)
class _Item:
    relative: str
    signature: str
    write: object          # دالة تكتب الملف إلى مسار


def _digest(data) -> str:
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _register_items(conn: sqlite3.Connection) -> list[_Item]:
    from .register_pdf import write_register_pdf
    items = []
    for e in ExamStore(conn).list_exams():
        if not e.approved or e.is_makeup:
            continue
        reg = results.combined(conn, e.id)
        ordered = results.Register(reg.exam, reg.questions, sorted(reg.results, key=lambda r: name_key(r.full_name)))
        year = results.academic_year(e.exam_date) or "بدون سنة"
        relative = "/".join([safe_name(year), safe_name(f"{e.grade_name} - {e.section_name}"),
                             safe_name(f"سجل - {e.name} - {e.exam_date}") + ".pdf"])
        signature = _digest([e.name, e.subject, e.exam_date, e.total_marks, e.grade_name, e.section_name,
                             [(r.full_name, r.absent, r.questions, r.counted, r.final, r.source) for r in ordered.results]])
        items.append(_Item(relative, signature, lambda path, reg=ordered, e=e: write_register_pdf(
            reg, path, e.grade_name, e.section_name)))
    return items


def _annual_items(conn: sqlite3.Connection, absent_zero: bool) -> list[_Item]:
    from .annual_pdf import write_annual_pdf
    store = ExamStore(conn)
    years = {results.academic_year(e.exam_date) for e in store.list_exams() if e.approved} - {""}
    items = []
    for year in sorted(years):
        for section_id, _label in annual.sections_with_exams(store, year):
            report = annual.build(conn, section_id, year, absent_zero)
            relative = "/".join([safe_name(year), safe_name(f"{report.grade_name} - {report.section_name}"),
                                 "السعي السنوي.pdf"])
            signature = _digest([report.grade_name, report.section_name, year, absent_zero,
                                 [(e.name, e.exam_date, annual.period_of(e)) for e in report.exams],
                                 [(r.full_name, r.term1, r.midyear, r.term2, r.annual,
                                   sorted((k, s.status, s.value) for k, s in r.scores.items())) for r in report.rows]])
            items.append(_Item(relative, signature, lambda path, report=report: write_annual_pdf(report, path)))
    return items


# مجلدات خاصة في Google Drive لا يمكن إنشاء شيء فيها (نسخ احتياطي للأجهزة، محاريك مشتركة للقراءة...)
_SPECIAL = {"other computers", "computers", "أجهزة الكمبيوتر الأخرى", "أجهزة كمبيوتر أخرى", "أجهزة الكمبيوتر",
            "shared with me", "تمت مشاركتها معي"}
_MY_DRIVE = ("My Drive", "ملفاتي", "drive الخاص بي", "Drive الخاص بي")
WRONG_FOLDER = ("«{name}» مجلد خاص في Google Drive لا يقبل ملفات من البرامج.\n"
                "اختر «My Drive» (أو «ملفاتي») أو مجلداً داخله.")


def resolve_folder(folder: Path | str) -> Path:
    """يصحح اختيار المجلد: جذر Google Drive (مثل G:\\) ← «My Drive» داخله؛ والمجلدات الخاصة مرفوضة."""
    base = Path(folder)
    for part in base.parts:
        if part.strip().lower() in _SPECIAL:
            raise AppError(WRONG_FOLDER.format(name=part))
    for name in _MY_DRIVE:
        if (base / name).is_dir():
            return base / name
    return base


def sync(conn: sqlite3.Connection, folder: Path | str, force: bool = False) -> SyncResult:
    """يحدّث ملفات المجلد: يكتب الجديد والمتغير فقط، ويحذف ما أنشأه سابقاً ولم يعد له امتحان."""
    settings = Settings(conn)
    base = resolve_folder(folder)
    if not base.is_dir():
        raise AppError(f"مجلد المزامنة غير موجود:\n{base}\nتأكد أن Google Drive (أو OneDrive) يعمل على الحاسوب.")
    target = base / ROOT_NAME
    try:
        state: dict[str, str] = json.loads(settings.get(STATE_KEY) or "{}")
    except ValueError:
        state = {}
    if state.get("__folder__") != str(target):
        state = {}                                          # مجلد جديد: اكتب كل شيء
    items = _register_items(conn) + _annual_items(conn, settings.get(annual.ABSENT_ZERO_KEY) == "1")
    try:
        target.mkdir(exist_ok=True)
    except OSError:
        raise AppError(f"تعذر إنشاء مجلد في:\n{base}\nاختر «My Drive» (أو «ملفاتي») داخل Google Drive، "
                       "أو مجلداً عادياً داخله.") from None
    written = unchanged = removed = 0
    new_state = {"__folder__": str(target)}
    for item in items:
        path = target / item.relative
        if not force and state.get(item.relative) == item.signature and path.exists():
            unchanged += 1
        else:
            tmp = path.with_name(path.stem + ".tmp")
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                item.write(tmp)
                os.replace(tmp, path)                       # لا يرى برنامج السحابة ملفاً نصف مكتوب
            except OSError:
                tmp.unlink(missing_ok=True)
                raise AppError(f"تعذر حفظ الملف:\n{path}\nأغلقه إن كان مفتوحاً، ثم أعد المحاولة.") from None
            written += 1
        new_state[item.relative] = item.signature
    for relative in set(state) - set(new_state):
        old = target / relative
        if relative != "__folder__" and old.is_file():
            old.unlink()
            removed += 1
            try:
                old.parent.rmdir()                          # المجلد الفارغ فقط
            except OSError:
                pass
    settings.set(STATE_KEY, json.dumps(new_state, ensure_ascii=False))
    settings.set(LAST_KEY, datetime.now().strftime("%Y-%m-%d %H:%M"))
    return SyncResult(written, removed, unchanged, target)


def auto_sync(conn: sqlite3.Connection) -> SyncResult | None:
    """للمؤقت وعند الإغلاق: يزامن إن كانت المزامنة مفعّلة، ولا يُظهر خطأ (يُعاد المحاولة لاحقاً)."""
    settings = Settings(conn)
    folder = settings.get(FOLDER_KEY)
    if settings.get(ENABLED_KEY) != "1" or not folder:
        return None
    try:
        return sync(conn, folder)
    except Exception:
        return None
