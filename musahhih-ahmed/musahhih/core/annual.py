"""السعي السنوي لشعبة في سنة دراسية.

- معدل الفصل الأول = معدل درجات امتحانات أشهره (كل امتحان محوَّل إلى 100).
- نصف السنة = درجة امتحان نصف السنة (محوَّلة إلى 100).
- معدل الفصل الثاني = معدل درجات امتحانات أشهره.
- السعي السنوي = (معدل الفصل الأول + نصف السنة + معدل الفصل الثاني) ÷ 3.
كل معدل يُقرَّب إلى عدد صحيح (الكسر نصف فأكثر يُجبر للأعلى)، والسعي يُحسب من المعدلات المقرَّبة
كما تظهر في السجل. درجة الغائب الذي أدى الملحق تؤخذ من الملحق.
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import date

from .exams import Exam, ExamStore
from .results import academic_year, combined
from .roster import Roster, name_key

TERM1, MIDYEAR, TERM2, EXCLUDED = "term1", "midyear", "term2", "none"
AUTO = ""
PERIODS = (AUTO, TERM1, MIDYEAR, TERM2, EXCLUDED)
PERIOD_NAMES = {
    TERM1: "شهر — الفصل الأول",
    MIDYEAR: "نصف السنة",
    TERM2: "شهر — الفصل الثاني",
    EXCLUDED: "لا يُحتسب في السعي",
}

OK, ABSENT, INCOMPLETE = "ok", "absent", "incomplete"
ABSENT_ZERO_KEY = "annual_absent_zero"   # إعداد: الغياب بلا ملحق يُحتسب صفراً


def guess_period(exam: Exam) -> str:
    """تصنيف تلقائي حين لا يحدده المدرّس: «نصف» في الاسم ← نصف السنة؛ أيلول–كانون الثاني ← الفصل الأول."""
    if "نصف" in exam.name:
        return MIDYEAR
    try:
        month = date.fromisoformat(exam.exam_date).month
    except ValueError:
        return TERM1
    return TERM1 if month >= 9 or month == 1 else TERM2


def period_of(exam: Exam) -> str:
    return exam.period or guess_period(exam)


def round_half_up(value: float) -> int:
    return math.floor(value + 0.5 + 1e-9)


@dataclass(frozen=True)
class Score:
    status: str                  # ok / absent / incomplete
    value: float | None = None   # من 100
    source: str = ""             # اسم الملحق إن جاءت منه


@dataclass(frozen=True)
class AnnualRow:
    student_id: int
    full_name: str
    scores: dict[int, Score]     # رقم الامتحان ← الدرجة
    term1: int | None
    midyear: int | None
    term2: int | None
    annual: int | None


@dataclass(frozen=True)
class AnnualReport:
    section_id: int
    grade_name: str
    section_name: str
    year: str
    exams: list[Exam]            # بترتيب التاريخ، بلا الملاحق والمستثناة
    rows: list[AnnualRow]
    absent_zero: bool

    def exams_of(self, period: str) -> list[Exam]:
        return [e for e in self.exams if period_of(e) == period]

    def stats(self) -> dict:
        annual = [r.annual for r in self.rows if r.annual is not None]
        return {
            "students": len(self.rows),
            "complete": len(annual),
            "average": sum(annual) / len(annual) if annual else None,
            "passed": sum(a >= 50 for a in annual),
        }


def year_exams(store: ExamStore, section_id: int, year: str) -> list[Exam]:
    """امتحانات الشعبة المعتمدة في السنة (بلا الملاحق؛ درجاتها تدخل عبر امتحانها الأصلي)."""
    exams = [e for e in store.list_exams() if e.approved and not e.is_makeup and e.section_id == section_id
             and academic_year(e.exam_date) == year]
    return sorted(exams, key=lambda e: (e.exam_date, e.id))


def _average(scores: list[Score], absent_zero: bool) -> int | None:
    """None إن لم يوجد امتحان، أو كان تصحيح أحدها ناقصاً، أو لم يحضر أياً منها (والغياب لا يُحتسب صفراً)."""
    if not scores or any(s.status == INCOMPLETE for s in scores):
        return None
    values = [s.value if s.status == OK else 0.0 for s in scores if s.status == OK or absent_zero]
    return round_half_up(sum(values) / len(values)) if values else None


def build(conn: sqlite3.Connection, section_id: int, year: str, absent_zero: bool = False) -> AnnualReport:
    store, roster = ExamStore(conn), Roster(conn)
    section, grade_name = roster.get_section(section_id)
    all_exams = year_exams(store, section_id, year)
    exams = [e for e in all_exams if period_of(e) != EXCLUDED]
    names = {s.id: s.full_name for s in roster.list_students(section_id)}
    scores: dict[int, dict[int, Score]] = {}
    for exam in exams:
        for r in combined(conn, exam.id).results:
            names.setdefault(r.student_id, r.full_name)
            if r.absent:
                score = Score(ABSENT)
            elif r.final is None:
                score = Score(INCOMPLETE)
            else:
                ratio = 100 / exam.total_marks if exam.total_marks else 1.0
                score = Score(OK, round(r.final * ratio, 2), r.source)
            scores.setdefault(r.student_id, {})[exam.id] = score

    rows = []
    for sid, name in sorted(names.items(), key=lambda kv: (name_key(kv[1]), kv[0])):
        mine = scores.get(sid, {})

        def avg(period, mine=mine):
            return _average([mine[e.id] for e in exams if period_of(e) == period and e.id in mine], absent_zero)

        t1, mid, t2 = avg(TERM1), avg(MIDYEAR), avg(TERM2)
        annual = round_half_up((t1 + mid + t2) / 3) if None not in (t1, mid, t2) else None
        rows.append(AnnualRow(sid, name, mine, t1, mid, t2, annual))
    return AnnualReport(section_id, grade_name, section.name, year, exams, rows, absent_zero)


def sections_with_exams(store: ExamStore, year: str) -> list[tuple[int, str]]:
    """الشعب التي لها امتحانات معتمدة في السنة: (رقم الشعبة، «الصف — شعبة أ»)."""
    seen: dict[int, str] = {}
    for e in store.list_exams():
        if e.approved and not e.is_makeup and academic_year(e.exam_date) == year:
            seen.setdefault(e.section_id, f"{e.grade_name} — شعبة {e.section_name}")
    return sorted(seen.items(), key=lambda kv: kv[1])


# ---------- أعمدة السجل (مشتركة بين الشاشة والطباعة وExcel) ----------
@dataclass(frozen=True)
class Column:
    head: str
    kind: str                    # exam / average / annual
    exam_id: int | None = None
    attr: str = ""               # term1 / midyear / term2 / annual


def columns(report: AnnualReport) -> list[Column]:
    """أشهر الفصل الأول ثم معدله، ثم نصف السنة، ثم أشهر الفصل الثاني ثم معدله، ثم السعي السنوي."""
    from .exams import format_marks

    def exam_col(e):
        return Column(f"{e.name}\n{_dm(e.exam_date)}", "exam", e.id)

    cols = [exam_col(e) for e in report.exams_of(TERM1)]
    cols.append(Column("معدل الفصل الأول", "average", attr="term1"))
    mids = report.exams_of(MIDYEAR)
    if len(mids) == 1:
        e = mids[0]
        suffix = "" if e.total_marks == 100 else f"\n(من {format_marks(e.total_marks)} ← من 100)"
        cols.append(Column(f"نصف السنة{suffix}", "average", attr="midyear"))
    else:
        cols += [exam_col(e) for e in mids]
        cols.append(Column("نصف السنة", "average", attr="midyear"))
    cols += [exam_col(e) for e in report.exams_of(TERM2)]
    cols.append(Column("معدل الفصل الثاني", "average", attr="term2"))
    cols.append(Column("السعي السنوي", "annual", attr="annual"))
    return cols


def _dm(iso: str) -> str:
    try:
        d = date.fromisoformat(iso)
    except ValueError:
        return iso
    return f"⁦{d.day}/{d.month}⁩"


def cell_text(row: AnnualRow, col: Column) -> str:
    from .exams import format_marks
    if col.kind == "exam":
        s = row.scores.get(col.exam_id)
        if s is None:
            return ""
        if s.status == ABSENT:
            return "غ"
        if s.status == INCOMPLETE:
            return "ناقص"
        return format_marks(round_half_up(s.value) if abs(s.value - round(s.value)) > 1e-9 else s.value)
    value = getattr(row, col.attr)
    return "—" if value is None else str(value)


FORMULA_NOTE = ("معدل الفصل = معدل درجات أشهره (من 100) · السعي السنوي = (معدل الفصل الأول + نصف السنة + "
                "معدل الفصل الثاني) ÷ 3 · الكسر نصف فأكثر يُجبر للأعلى · غ = غائب")


def absent_note(absent_zero: bool) -> str:
    return "الغياب بلا ملحق يُحتسب صفراً" if absent_zero else "الغياب بلا ملحق لا يدخل في المعدل"
