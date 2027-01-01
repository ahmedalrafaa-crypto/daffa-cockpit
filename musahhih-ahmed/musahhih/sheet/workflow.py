"""خطوات إنتاج ملفات الامتحان: المعاينة، الاعتماد، واختبار المحاذاة."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from .. import paths
from ..core.errors import AppError
from ..core.exams import ExamStore, ExamStudent
from ..core.roster import Roster
from ..core.settings import Settings
from .overlay import alignment_test_pages, write_overlay
from .render import SheetRenderer

OFFSET_X_KEY = "print_offset_x_mm"
OFFSET_Y_KEY = "print_offset_y_mm"


def _replace(tmp: Path, final: Path) -> None:
    try:
        os.replace(tmp, final)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise AppError(f"تعذر حفظ الملف:\n{final}\nأغلقه إن كان مفتوحاً في برنامج آخر ثم أعد المحاولة.") from None


def _render(renderer: SheetRenderer, tmp: Path, students, progress=None):
    """يرسم الملف المؤقت، ولا يترك ملفاً ناقصاً إن فشل الرسم."""
    try:
        return renderer.render(tmp, students, progress)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def preview(store: ExamStore, exam_id: int) -> Path:
    """ورقة معاينة بطالب افتراضي؛ لا تُعتمد ولا تُحفظ مواضعها."""
    exam = store.get_exam(exam_id)
    questions = [q for q in store.questions(exam_id) if q.parts]
    if not questions:
        raise AppError("أضف سؤالاً فيه فرع واحد على الأقل لمعاينة الورقة.")
    final = paths.exam_dir(exam_id) / "preview.pdf"
    tmp = final.with_suffix(".tmp")
    _render(SheetRenderer(exam, questions), tmp, [ExamStudent(0, "(معاينة — ليست ورقة طالب)")])
    _replace(tmp, final)
    return final


def layout_info(store: ExamStore, exam_id: int) -> tuple[int, dict[int, int]]:
    """(عدد صفحات ورقة الطالب، الأسطر المطبوعة فعلاً لكل فرع) كما ستخرج عند الاعتماد."""
    exam = store.get_exam(exam_id)
    questions = [q for q in store.questions(exam_id) if q.parts]
    if not questions:
        return 0, {}
    tmp = paths.exam_dir(exam_id) / "layout-check.tmp"
    renderer = SheetRenderer(exam, questions)
    try:
        _render(renderer, tmp, [ExamStudent(0, "")])
    finally:
        tmp.unlink(missing_ok=True)
    return len(renderer.pages), dict(renderer.part_lines)


def sheet_pages(store: ExamStore, exam_id: int) -> int:
    """عدد صفحات ورقة الطالب الواحد كما ستُطبع (من ورقة المعاينة)."""
    import pymupdf
    with pymupdf.open(preview(store, exam_id)) as doc:
        return doc.page_count


def approve(store: ExamStore, roster: Roster, exam_id: int,
            progress: Callable[[int, int], None] | None = None, student_ids: list[int] | None = None) -> Path:
    """يعتمد الامتحان وينشئ ملف أوراق جميع طلاب الشعبة (الملحق: الغائبون؛ التحسين: من يختارهم المدرّس)."""
    store.check_ready(exam_id)
    exam = store.get_exam(exam_id)
    if exam.approved:
        raise AppError("الامتحان معتمد مسبقاً.")
    if exam.is_improvement:
        chosen = set(student_ids or [])
        students = [s for s in improvement_candidates(store, exam_id) if s.student_id in chosen]
        if not students:
            raise AppError("اختر الطلاب الذين يعيدون الامتحان للتحسين.")
    elif exam.is_makeup:
        students = makeup_candidates(store, exam_id)
        if not students:
            raise AppError("لا يوجد طلاب غائبون عن الامتحان الأصلي ينتظرون الملحق؛ كل الطلاب لهم أوراق.")
    else:
        students = [ExamStudent(s.id, s.full_name) for s in roster.list_students(exam.section_id)]
    if not students:
        raise AppError("لا يوجد طلاب في شعبة هذا الامتحان. أضف الطلاب أولاً.")
    final = paths.exam_dir(exam_id) / "sheets.pdf"
    tmp = final.with_suffix(".tmp")
    boxes = _render(SheetRenderer(exam, store.questions(exam_id)), tmp, students, progress)
    _replace(tmp, final)
    store.approve(exam_id, students, boxes, final.relative_to(paths.data_dir()).as_posix())
    return final


def makeup_candidates(store: ExamStore, exam_id: int) -> list[ExamStudent]:
    """طلاب الامتحان الأصلي الغائبون عنه (بلا أي ورقة) وليسوا ضمن ملحق معتمد آخر."""
    from ..core.scans import ScanStore
    root = store.root_of(exam_id)
    scans = ScanStore(store.conn)
    present = {r.student_id for r in scans.student_report(root) if r.present} | {
        row[0] for row in store.conn.execute(
            "SELECT DISTINCT student_id FROM marks WHERE exam_id = ? AND status = 'graded'", (root,))}
    taken = {s.student_id for m in store.makeups(root) if m.approved and m.id != exam_id
             for s in store.exam_students(m.id)}
    # ومعهم طلاب أُضيفوا للشعبة بعد اعتماد الأصلي ولم تُطبع لهم أوراقه
    students = store.exam_students(root) + store.section_newcomers(root)
    return [s for s in students if s.student_id not in present | taken]


def improvement_candidates(store: ExamStore, exam_id: int) -> list[ExamStudent]:
    """كل طلاب الامتحان الأصلي، أبجدياً؛ المدرّس يختار منهم من يعيد الامتحان للتحسين."""
    from ..core.roster import name_key
    root = store.root_of(exam_id)
    students = store.exam_students(root) + store.section_newcomers(root)   # ومن أُضيف للشعبة بعد اعتماده
    return sorted(students, key=lambda s: (name_key(s.full_name), s.student_id))


def late_students(store: ExamStore, roster: Roster, exam_id: int) -> list[ExamStudent]:
    """طلاب أُضيفوا بعد اعتماد الامتحان فليسوا ضمنه (للملحق: غائبون جدد عن الأصلي؛
    للتحسين: بقية طلاب الأصلي ليختار منهم المدرّس)."""
    exam = store.get_exam(exam_id)
    if exam.is_improvement:
        present = {s.student_id for s in store.exam_students(exam_id)}
        return [s for s in improvement_candidates(store, exam_id) if s.student_id not in present]
    if exam.is_makeup:
        present = {s.student_id for s in store.exam_students(exam_id)}
        return [s for s in makeup_candidates(store, exam_id) if s.student_id not in present]
    present = {s.student_id for s in store.exam_students(exam_id)}
    return [ExamStudent(s.id, s.full_name) for s in roster.list_students(exam.section_id) if s.id not in present]


def add_late_students(store: ExamStore, roster: Roster, exam_id: int, student_ids: list[int] | None = None) -> Path:
    """يضيف الطلاب الجدد للامتحان المعتمد وينشئ ملف أوراقهم فقط (بالتخطيط نفسه). يعيد مسار الملف."""
    from datetime import datetime
    exam = store.get_exam(exam_id)
    if not exam.approved:
        raise AppError("الامتحان غير معتمد بعد؛ طلاب الشعبة كلهم يُضافون تلقائياً عند الاعتماد.")
    students = [s for s in late_students(store, roster, exam_id)
                if student_ids is None or s.student_id in student_ids]
    if not students:
        raise AppError("لا يوجد طلاب آخرون لإضافتهم لامتحان التحسين." if exam.is_improvement
                       else "لا يوجد في الشعبة طلاب جدد خارج هذا الامتحان.")
    final = paths.exam_dir(exam_id) / f"sheets-new-{datetime.now():%Y%m%d-%H%M%S}.pdf"
    tmp = final.with_suffix(".tmp")
    _render(SheetRenderer(exam, store.questions(exam_id)), tmp, students)
    _replace(tmp, final)
    store.add_late_students(exam_id, students)
    return final


def sheets_path(store: ExamStore, exam_id: int) -> Path:
    exam = store.get_exam(exam_id)
    path = paths.data_dir() / (exam.sheets_file or "")
    if not exam.sheets_file or not path.exists():
        raise AppError("ملف أوراق الطلاب غير موجود.")
    _refresh_sheets(store, exam_id, path)
    return path


def _refresh_sheets(store: ExamStore, exam_id: int, path: Path) -> None:
    """إن عُدّل اسم طالب بعد الاعتماد، أو أُضيف طلاب جدد للامتحان، يُعاد إنشاء ملف الأوراق بالأسماء الحالية
    ولكل طلاب الامتحان. لا يُستبدل الملف إلا إذا خرجت مواضع الخانات مطابقة تماماً لما اعتُمد (ورمز QR لا يتغير)،
    فالأوراق المطبوعة سابقاً تبقى صالحة للاستيراد والتصحيح."""
    import pymupdf
    renamed = store.conn.execute(
        "SELECT COUNT(*) FROM exam_students es JOIN students st ON st.id = es.student_id"
        " WHERE es.exam_id = ? AND st.full_name <> es.full_name", (exam_id,)).fetchone()[0]
    students = store.exam_students(exam_id)
    try:
        with pymupdf.open(path) as doc:
            pages = len(doc)
    except Exception:
        return
    if not renamed and pages == len(students) * store.page_count(exam_id):
        return
    tmp = path.with_suffix(".refresh.tmp")
    try:
        boxes = _render(SheetRenderer(store.get_exam(exam_id), store.questions(exam_id)), tmp, students)
    except Exception:
        return                                           # يبقى الملف القديم كما هو
    def key(b):
        return (b.page, b.kind, b.question_id, b.part_id, round(b.x, 2), round(b.y, 2), round(b.w, 2), round(b.h, 2))
    if sorted(map(key, boxes)) != sorted(map(key, store.layout(exam_id))):
        tmp.unlink(missing_ok=True)
        return
    try:
        _replace(tmp, path)
    except AppError:
        return                                           # الملف مفتوح في برنامج آخر: يُفتح القديم
    with store.conn:
        store.conn.execute(
            "UPDATE exam_students SET full_name = (SELECT full_name FROM students WHERE id = student_id)"
            " WHERE exam_id = ? AND student_id IN (SELECT id FROM students)", (exam_id,))


def alignment_test(store: ExamStore, settings: Settings, exam_id: int) -> Path:
    """ملف يُطبع فوق ورقة طالب مطبوعة للتأكد من وقوع الدرجات داخل خاناتها."""
    exam = store.get_exam(exam_id)
    if not exam.approved:
        raise AppError("اعتمد الامتحان أولاً.")
    from ..core.printing import PrintSettings
    pages = alignment_test_pages(store.layout(exam_id), store.questions(exam_id), exam.total_marks)
    final = paths.exam_dir(exam_id) / "alignment-test.pdf"
    tmp = final.with_suffix(".tmp")
    ps = PrintSettings.load(settings)
    # على الوجهين: الصفحة الثانية من ورقة الطالب على الوجه الخلفي فتأخذ إزاحته
    write_overlay(tmp, pages, guides=True, title="اختبار المحاذاة", color=ps.ink,
                  offsets=[ps.offset(i) for i in range(len(pages))])
    _replace(tmp, final)
    return final


def print_marks(conn, exam_id: int, order: str, print_settings) -> tuple[Path, int]:
    """ينشئ ملف طباعة الدرجات (درجات فقط بلا خلفية) ويسجّله في سجل الطباعة. يعيد (المسار، عدد الصفحات)."""
    from datetime import datetime

    from ..core import printing
    from .overlay import OverlayItem
    pages = printing.build_pages(conn, exam_id, order)
    if not pages:
        raise AppError("لا توجد أوراق ممسوحة لهذا الامتحان.")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    final = paths.exam_dir(exam_id) / f"marks-print-{stamp}.pdf"
    n = 2
    while final.exists():                      # طباعتان في الثانية نفسها (والأولى قد تكون مفتوحة)
        final = paths.exam_dir(exam_id) / f"marks-print-{stamp}-{n}.pdf"
        n += 1
    tmp = final.with_suffix(".tmp")
    try:
        write_overlay(tmp, [[OverlayItem(b, t) for b, t in p.items] for p in pages],
                      title="طباعة الدرجات", color=print_settings.ink,
                      offsets=[print_settings.offset(i) for i in range(len(pages))],
                      ticks=[list(p.ticks) for p in pages], tick_position=print_settings.ticks,
                      annotations=[list(p.annotations) for p in pages])
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    _replace(tmp, final)
    printing.record_job(conn, exam_id, len(pages), final.relative_to(paths.data_dir()).as_posix(), order)
    return final, len(pages)
