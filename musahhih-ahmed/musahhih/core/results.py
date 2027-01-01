"""سجل الدرجات: مجموع كل سؤال من فروعه والدرجة النهائية لكل طالب، محسوبة من الدرجات المحفوظة فقط."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import date

from .exams import IMPROVE, Exam, ExamStore, Question, format_marks
from .grading import GRADED, GradingStore


@dataclass(frozen=True)
class StudentResult:
    student_id: int
    full_name: str
    absent: bool
    parts: dict[int, float | None]           # درجة كل فرع (None = لم يُصحح)
    questions: list[float | None]            # مجموع كل سؤال (None = فرع فيه لم يُصحح)
    counted: list[bool]                      # هل يدخل السؤال في الدرجة النهائية (أجب عن N من M)
    final: float | None                      # None إن كان غائباً أو التصحيح ناقصاً
    partial: float                           # مجموع ما صُحح حتى الآن
    source: str = ""                         # اسم الامتحان الملحق أو التحسين إن جاءت الدرجة منه
    source_kind: str = ""                    # '' ملحق، 'improve' تحسين
    note: str = ""                           # توضيح للمدرّس (مثل درجتي الأصلي والتحسين)

    @property
    def complete(self) -> bool:
        return self.final is not None


@dataclass(frozen=True)
class Register:
    exam: Exam
    questions: list[Question]
    results: list[StudentResult]

    @property
    def finals(self) -> list[float]:
        return [r.final for r in self.results if r.final is not None]

    def stats(self) -> dict:
        finals = self.finals
        half = self.exam.total_marks / 2
        return {
            "students": len(self.results),
            "absent": sum(r.absent for r in self.results),
            "incomplete": sum(not r.absent and not r.complete for r in self.results),
            "graded": len(finals),
            "average": sum(finals) / len(finals) if finals else None,
            "highest": max(finals) if finals else None,
            "lowest": min(finals) if finals else None,
            "passed": sum(f >= half for f in finals),
            # نسبة النجاح من الطلاب المكتمل تصحيحهم فقط (الغائبون ومن تصحيحه ناقص خارج الحساب)
            "pass_rate": round(100 * sum(f >= half for f in finals) / len(finals), 1) if finals else None,
        }


def counted_questions(totals: list[float], answer_count: int) -> list[bool]:
    """أعلى N أسئلة تُحتسب (أجب عن N من M)؛ عند التساوي يُحتسب الأسبق ترتيباً."""
    n = answer_count or len(totals)
    order = sorted(range(len(totals)), key=lambda i: (-totals[i], i))
    chosen = set(order[:n])
    return [i in chosen for i in range(len(totals))]


def build(conn: sqlite3.Connection, exam_id: int) -> Register:
    store = ExamStore(conn)
    grading = GradingStore(conn)
    exam = store.get_exam(exam_id)
    questions = store.questions(exam_id)
    marks = grading.marks(exam_id)
    # حاضر: له ورقة ممسوحة، أو له درجات محفوظة (حتى لو حُذفت أوراقه أو أُعيد استيرادها لاحقاً)
    present = {s.student_id for s in grading.students(exam_id)} | {
        sid for (sid, _), m in marks.items() if m.status == GRADED}
    results = []
    # ومعهم طلاب أُضيفوا للشعبة بعد اعتماد الامتحان: يظهرون في سجله (غائبين ما لم تُدخل لهم درجة)
    newcomers = store.section_newcomers(exam_id) if exam.approved and not exam.is_makeup else []
    new_ids = {s.student_id for s in newcomers}
    students = store.exam_students(exam_id) + newcomers
    for s in students:
        parts: dict[int, float | None] = {}
        totals: list[float | None] = []
        for q in questions:
            values = []
            for p in q.parts:
                m = marks.get((s.student_id, p.id))
                value = m.value if m and m.status == GRADED else None
                parts[p.id] = value
                values.append(value)
            totals.append(None if None in values else round(sum(values), 2))
        absent = s.student_id not in present
        partial = round(sum(v for v in parts.values() if v is not None), 2)
        if absent or None in totals:
            counted = [True] * len(totals) if absent or not exam.answer_count else \
                counted_questions([t or 0 for t in totals], exam.answer_count)
            final = None
        else:
            counted = counted_questions(totals, exam.answer_count)
            final = round(sum(t for t, c in zip(totals, counted) if c), 2)
        note = "أُضيف للشعبة بعد اعتماد الامتحان؛ لم تُطبع له ورقة" if s.student_id in new_ids and absent else ""
        results.append(StudentResult(s.student_id, s.full_name, absent, parts, totals, counted, final, partial,
                                     note=note))
    return Register(exam, questions, results)


def combined(conn: sqlite3.Connection, exam_id: int, external: bool = True) -> Register:
    """سجل الامتحان الأصلي مع درجات ملاحقه: الغائب عن الأصلي تؤخذ درجته من الملحق الذي حضره.
    امتحان التحسين: تُعتمد الدرجة النهائية الأعلى بينه وبين ما سبقه (وللغائب درجة التحسين).

    إن اختلفت الدرجة الكلية للملحق عن الأصلي تُحوَّل درجته بالنسبة إلى درجة الأصلي.
    سجل الملحق نفسه (exam_id ملحق) يبقى سجله الخاص كما هو.
    """
    register = build(conn, exam_id)
    store = ExamStore(conn)
    if register.exam.is_makeup:
        return register
    root = register.exam
    for makeup in store.makeups(exam_id):
        if not makeup.approved:
            continue
        extra = {r.student_id: r for r in build(conn, makeup.id).results if not r.absent}
        ratio = root.total_marks / makeup.total_marks if makeup.total_marks else 1.0
        makeup_questions = store.questions(makeup.id)
        same_shape = len(makeup_questions) == len(register.questions)
        # نفس الأسئلة والفروع عدداً: تُعرض درجات الفروع أيضاً في أعمدة الأصلي المقابلة
        part_map = {mp.id: rp.id for mq, rq in zip(makeup_questions, register.questions)
                    if len(mq.parts) == len(rq.parts) for mp, rp in zip(mq.parts, rq.parts)} if same_shape else {}
        updated = []
        improve = makeup.kind == IMPROVE
        for r in register.results:
            m = extra.get(r.student_id)
            if improve and m is not None and m.final is not None:
                new = round(m.final * ratio, 2)
                if r.final is not None and new <= r.final:      # درجته السابقة أعلى أو مساوية: تبقى
                    updated.append(replace(r, note=f"أعاد للتحسين ({makeup.name}): {format_marks(new)}، "
                                                   f"وبقيت درجته {format_marks(r.final)} لأنها الأعلى"))
                    continue
                if not r.absent and r.final is None:              # تصحيح الأصلي ناقص: لا مقارنة بعد
                    updated.append(r)
                    continue
                before = "غائب" if r.absent else format_marks(r.final)
                note = f"درجة التحسين {format_marks(new)} أعلى من السابقة ({before})"
            elif not r.absent or r.source or m is None or improve:
                updated.append(r)
                continue
            else:
                note = ""
            def scale(v, ratio=ratio):
                return None if v is None else round(v * ratio, 2)
            updated.append(replace(
                r, absent=False, parts={part_map[k]: scale(v) for k, v in m.parts.items() if k in part_map},
                questions=[scale(v) for v in m.questions] if same_shape else [None] * len(register.questions),
                counted=m.counted if same_shape else [True] * len(register.questions),
                final=scale(m.final), partial=scale(m.partial), source=makeup.name,
                source_kind=makeup.kind, note=note,
            ))
        register = Register(root, register.questions, updated)
    return _apply_external(conn, register) if external else register


EXTERNAL_SOURCE = "تحسين من خارج البرنامج"


def external_marks(conn: sqlite3.Connection, exam_id: int) -> dict[int, float]:
    """درجات التحسين المُدخلة يدوياً (امتحان أُجري خارج البرنامج): رقم الطالب ← الدرجة النهائية."""
    return {r[0]: r[1] for r in conn.execute(
        "SELECT student_id, value FROM external_marks WHERE exam_id = ?", (exam_id,))}


def set_external_marks(conn: sqlite3.Connection, exam_id: int, values: dict[int, float | None]) -> None:
    """يحفظ درجات التحسين اليدوية (None = حذف درجة الطالب). أعداد صحيحة بين 0 والدرجة الكلية."""
    from .errors import AppError
    exam = ExamStore(conn).get_exam(exam_id)
    if exam.is_makeup:
        raise AppError("تُدخل درجات التحسين في سجل الامتحان الأصلي.")
    for value in values.values():
        if value is not None and (value < 0 or value > exam.total_marks or value != int(value)):
            raise AppError(f"درجة التحسين عدد صحيح من 0 إلى {format_marks(exam.total_marks)}.")
    with conn:
        for student_id, value in values.items():
            if value is None:
                conn.execute("DELETE FROM external_marks WHERE exam_id = ? AND student_id = ?",
                             (exam_id, student_id))
            else:
                conn.execute(
                    "INSERT INTO external_marks (exam_id, student_id, value) VALUES (?, ?, ?)"
                    " ON CONFLICT(exam_id, student_id) DO UPDATE SET value = excluded.value,"
                    " updated_at = datetime('now')", (exam_id, student_id, float(value)))


def _apply_external(conn: sqlite3.Connection, register: Register) -> Register:
    """درجة التحسين اليدوية: تُعتمد إن كانت أعلى (وللغائب تُعتمد كما هي)؛ لا تفاصيل أسئلة لها."""
    marks = external_marks(conn, register.exam.id)
    if not marks:
        return register
    n = len(register.questions)
    updated = []
    for r in register.results:
        v = marks.get(r.student_id)
        if v is None:
            updated.append(r)
        elif r.final is not None and v <= r.final:
            updated.append(replace(r, note=f"درجة التحسين (من خارج البرنامج) {format_marks(v)}، "
                                           f"وبقيت درجته {format_marks(r.final)} لأنها الأعلى"))
        elif not r.absent and r.final is None:
            updated.append(replace(r, note=f"درجة التحسين {format_marks(v)} تنتظر اكتمال تصحيح الامتحان الأصلي"))
        else:
            before = "غائب" if r.absent else format_marks(r.final)
            updated.append(replace(
                r, absent=False, parts={}, questions=[None] * n, counted=[True] * n, final=v, partial=v,
                source=EXTERNAL_SOURCE, source_kind=IMPROVE,
                note=f"درجة التحسين (من خارج البرنامج) {format_marks(v)} أعلى من السابقة ({before})"))
    return Register(register.exam, register.questions, updated)


def academic_year(iso_date: str) -> str:
    """السنة الدراسية العراقية تبدأ في أيلول: 2026-11-15 ← «2026-2027»، و 2027-03-01 ← «2026-2027»."""
    try:
        d = date.fromisoformat(iso_date)
    except ValueError:
        return ""
    start = d.year if d.month >= 9 else d.year - 1
    return f"{start}-{start + 1}"
