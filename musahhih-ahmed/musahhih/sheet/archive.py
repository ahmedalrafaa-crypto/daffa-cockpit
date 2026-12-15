"""أرشيف الامتحانات: الأوراق الممسوحة وعليها الدرجات وعلامات التصحيح، مع سجل الدرجات.

لكل امتحان مجلد دائم داخل مجلد البيانات:
    أرشيف الامتحانات/<السنة الدراسية>/<الصف - الشعبة>/<اسم الامتحان - التاريخ>/
        الأوراق المصححة - جميع الطلاب.pdf
        الطلاب/<ت - اسم الطالب>.pdf
        سجل الدرجات.pdf ، سجل الدرجات.xlsx
صورة المسح تُدرج كما هي (JPEG) وفوقها طبقة الدرجات المتجهة، فيبقى الملف صغيراً وواضحاً.
"""
from __future__ import annotations

import re
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pymupdf

from .. import paths
from ..core import printing
from ..core.errors import AppError
from ..core.exams import ExamStore
from ..core.printing import ORDER_STUDENT, PrintSettings
from ..core.results import Register, academic_year, combined
from ..core.roster import name_key
from ..core.results_export import export_excel
from ..core.scans import ScanStore
from ..core.settings import Settings
from .overlay import OverlayItem, write_overlay
from .register_pdf import write_register_pdf

ROOT_NAME = "أرشيف الامتحانات"
ALL_SHEETS = "الأوراق المصححة - جميع الطلاب.pdf"
STUDENTS_DIR = "الطلاب"
_A4 = pymupdf.paper_rect("a4")


@dataclass(frozen=True)
class ArchiveInfo:
    exam_id: int
    folder: Path
    created_at: str
    marks_hash: str
    students: int
    pages: int

    @property
    def sheets(self) -> Path:
        return self.folder / ALL_SHEETS


def safe_name(text: str) -> str:
    """اسم صالح لملف أو مجلد على Windows."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", text).strip().rstrip(".")
    return re.sub(r"\s+", " ", text)[:80] or "بدون اسم"


def root() -> Path:
    return paths.data_dir() / ROOT_NAME


def exam_folder(conn: sqlite3.Connection, exam_id: int) -> Path:
    e = ExamStore(conn).get_exam(exam_id)
    year = academic_year(e.exam_date) or "بدون سنة"
    return (root() / safe_name(year) / safe_name(f"{e.grade_name} - {e.section_name}")
            / safe_name(f"{e.name} - {e.exam_date}"))


def info(conn: sqlite3.Connection, exam_id: int) -> ArchiveInfo | None:
    r = conn.execute("SELECT * FROM archives WHERE exam_id = ?", (exam_id,)).fetchone()
    if r is None:
        return None
    return ArchiveInfo(exam_id, paths.data_dir() / r["folder"], r["created_at"], r["marks_hash"],
                       r["students"], r["pages"])


def is_current(conn: sqlite3.Connection, exam_id: int) -> bool:
    """الأرشيف موجود ودرجاته لم تتغير بعد إنشائه."""
    a = info(conn, exam_id)
    return a is not None and a.sheets.exists() and a.marks_hash == printing.marks_signature(conn, exam_id)


def _compose(overlay: Path, scans: list[Path], out: Path) -> None:
    """صفحة لكل ورقة: صورة المسح خلفيةً وطبقة الدرجات فوقها."""
    with pymupdf.open(overlay) as layer, pymupdf.open() as doc:
        for index, scan in enumerate(scans):
            page = doc.new_page(width=_A4.width, height=_A4.height)
            if scan.exists():
                page.insert_image(page.rect, stream=scan.read_bytes())
            page.show_pdf_page(page.rect, layer, index)
        doc.save(out, garbage=3, deflate=True)


def create(conn: sqlite3.Connection, exam_id: int,
           progress: Callable[[int, int], bool] | None = None) -> ArchiveInfo:
    """ينشئ أرشيف الامتحان أو يحدّثه. progress(تم، الكل) تعيد False للإيقاف."""
    store = ExamStore(conn)
    exam = store.get_exam(exam_id)
    pages = printing.build_pages(conn, exam_id, ORDER_STUDENT)
    if not pages:
        raise AppError("لا توجد أوراق ممسوحة لهذا الامتحان لأرشفتها.")
    register = combined(conn, exam_id)   # سجل الأصلي يشمل درجات الملحق
    ps = PrintSettings.load(Settings(conn))
    scan_paths = {p.id: p.path for p in ScanStore(conn).pages(exam_id)}
    folder = exam_folder(conn, exam_id)
    work = folder.with_name(folder.name + ".جديد")
    shutil.rmtree(work, ignore_errors=True)
    (work / STUDENTS_DIR).mkdir(parents=True)

    students: dict[int, list[int]] = {}
    for i, p in enumerate(pages):
        students.setdefault(p.student_id, []).append(i)
    total = len(students) + 2
    done = 0

    def step() -> None:
        nonlocal done
        done += 1
        if progress and not progress(done, total):
            shutil.rmtree(work, ignore_errors=True)
            raise AppError("أُوقفت الأرشفة، ولم يتغير الأرشيف السابق.")

    def write(indices: list[int], out: Path) -> None:
        overlay = work / "طبقة.tmp.pdf"
        chosen = [pages[i] for i in indices]
        write_overlay(overlay, [[OverlayItem(b, t) for b, t in p.items] for p in chosen],
                      title=f"أرشيف {exam.name}", color=ps.ink,
                      ticks=[list(p.ticks) for p in chosen], tick_position=ps.ticks,
                      annotations=[list(p.annotations) for p in chosen])
        try:
            _compose(overlay, [scan_paths.get(p.scan_id, Path()) for p in chosen], out)
        finally:
            overlay.unlink(missing_ok=True)

    try:
        write(list(range(len(pages))), work / ALL_SHEETS)
        step()
        order = {s.student_id: n for n, s in enumerate(store.exam_students(exam_id), start=1)}
        for student_id, indices in students.items():
            name = pages[indices[0]].full_name
            write(indices, work / STUDENTS_DIR / safe_name(f"{order.get(student_id, 0):02d} - {name}.pdf"))
            step()
        alphabetical = Register(register.exam, register.questions,
                                sorted(register.results, key=lambda r: name_key(r.full_name)))
        write_register_pdf(alphabetical, work / "سجل الدرجات.pdf", exam.grade_name, exam.section_name)
        export_excel(register, work / "سجل الدرجات.xlsx", exam.grade_name, exam.section_name)
        step()
    except AppError:
        shutil.rmtree(work, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise AppError("تعذر إنشاء الأرشيف. تأكد من وجود مساحة كافية على القرص.") from None

    # استبدال الأرشيف القديم بالجديد دفعة واحدة (مع إزالة مجلد قديم إن تغير مكانه لتغير التاريخ)
    old = info(conn, exam_id)
    try:
        if folder.exists():
            shutil.rmtree(folder)
        work.rename(folder)
    except OSError:
        shutil.rmtree(work, ignore_errors=True)
        raise AppError(f"تعذر حفظ الأرشيف في:\n{folder}\nأغلق ملفاته إن كانت مفتوحة ثم أعد المحاولة.") from None
    if old and old.folder != folder and old.folder.exists():
        shutil.rmtree(old.folder, ignore_errors=True)
    relative = folder.relative_to(paths.data_dir()).as_posix()
    with conn:
        conn.execute(
            "INSERT INTO archives (exam_id, folder, created_at, marks_hash, students, pages)"
            " VALUES (?, ?, datetime('now', 'localtime'), ?, ?, ?)"
            " ON CONFLICT(exam_id) DO UPDATE SET folder = excluded.folder, created_at = excluded.created_at,"
            " marks_hash = excluded.marks_hash, students = excluded.students, pages = excluded.pages",
            (exam_id, relative, printing.marks_signature(conn, exam_id), len(students), len(pages)),
        )
    return info(conn, exam_id)


def copy_to(conn: sqlite3.Connection, exam_id: int, destination: Path | str) -> Path:
    """ينسخ مجلد أرشيف الامتحان إلى مكان آخر (فلاش أو قرص خارجي). يعيد مسار النسخة."""
    a = info(conn, exam_id)
    if a is None or not a.folder.exists():
        raise AppError("لم يُؤرشف هذا الامتحان بعد.")
    year = a.folder.parent.parent.name
    target = Path(destination) / ROOT_NAME / year / a.folder.parent.name / a.folder.name
    try:
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(a.folder, target)
    except OSError:
        raise AppError(f"تعذر النسخ إلى:\n{target}\nتأكد من أن القرص متصل وفيه مساحة كافية.") from None
    return target
