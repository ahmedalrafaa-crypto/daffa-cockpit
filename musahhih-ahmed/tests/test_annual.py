"""السعي السنوي: معدل الفصل الأول، نصف السنة، معدل الفصل الثاني، ثم السعي = مجموعها ÷ 3."""
from types import SimpleNamespace

import pytest

from musahhih.core import annual
from musahhih.core.errors import AppError

from tests.test_grading import _pages, graded_exam  # noqa: F401
from tests.test_makeup import _grade


def _approved_exam(store, conn, section, name, date, total=100):
    exam_id = store.create_exam(name, "الفيزياء", section, date, total)
    store.add_part(store.add_question(exam_id), "س", total)
    conn.execute("UPDATE exams SET status = 'approved' WHERE id = ?", (exam_id,))
    return exam_id


@pytest.fixture
def year(store, conn, roster, section, monkeypatch):
    """شعبة فيها ثلاث طالبات وامتحانات سنة كاملة؛ الدرجات مزروعة مباشرة بدل الأوراق الممسوحة."""
    ids = roster.add_students(section, ["زينب", "آمنة", "مريم"])
    exams = {
        "oct": _approved_exam(store, conn, section, "الشهر الأول", "2026-10-20"),
        "nov": _approved_exam(store, conn, section, "الشهر الثاني", "2026-11-20"),
        "mid": _approved_exam(store, conn, section, "امتحان نصف السنة", "2027-01-20", total=50),
        "mar": _approved_exam(store, conn, section, "الشهر الأول ف2", "2027-03-10"),
        "apr": _approved_exam(store, conn, section, "الشهر الثاني ف2", "2027-04-10"),
        "old": _approved_exam(store, conn, section, "امتحان السنة الماضية", "2026-05-01"),
    }
    # (زينب، آمنة، مريم): None = غائبة، "x" = تصحيح ناقص
    marks = {
        "oct": (90, 70, 61), "nov": (81, None, 50), "mid": (40, 30, 25),
        "mar": (77, 60, "x"), "apr": (88, 55, 40), "old": (10, 10, 10),
    }
    by_id = {exams[k]: v for k, v in marks.items()}

    def fake_combined(_conn, exam_id):
        rows = []
        for sid, name, v in zip(ids, ["زينب", "آمنة", "مريم"], by_id[exam_id]):
            rows.append(SimpleNamespace(student_id=sid, full_name=name, absent=v is None,
                                        final=None if v in (None, "x") else float(v), source=""))
        return SimpleNamespace(results=rows)

    monkeypatch.setattr(annual, "combined", fake_combined)
    return exams, dict(zip(["زينب", "آمنة", "مريم"], ids))


def test_guess_period():
    def e(name, d):
        return SimpleNamespace(name=name, exam_date=d)
    assert annual.guess_period(e("الشهر الأول", "2026-10-01")) == annual.TERM1
    assert annual.guess_period(e("الشهر الثالث", "2027-01-05")) == annual.TERM1
    assert annual.guess_period(e("امتحان نصف السنة", "2027-01-25")) == annual.MIDYEAR
    assert annual.guess_period(e("الشهر الأول", "2027-03-01")) == annual.TERM2
    assert annual.round_half_up(85.5) == 86 and annual.round_half_up(85.49) == 85


def test_annual_formula(year, conn, section):
    exams, ids = year
    report = annual.build(conn, section, "2026-2027")
    assert exams["old"] not in [e.id for e in report.exams]            # سنة أخرى خارج السجل
    assert [e.id for e in report.exams_of(annual.MIDYEAR)] == [exams["mid"]]
    rows = {r.full_name: r for r in report.rows}
    assert [r.full_name for r in report.rows] == ["آمنة", "زينب", "مريم"]   # أبجدياً
    z = rows["زينب"]
    assert (z.term1, z.midyear, z.term2) == (86, 80, 83)    # (90+81)/2=85.5→86، نصف السنة 40/50→80، (77+88)/2=82.5→83
    assert z.annual == 83                                   # (86+80+83)/3 = 83
    # الغائبة: معدلها من الامتحانات التي حضرتها فقط (الافتراضي)
    a = rows["آمنة"]
    assert a.scores[exams["nov"]].status == annual.ABSENT
    assert (a.term1, a.midyear, a.term2, a.annual) == (70, 60, 58, 63)    # 57.5→58، (70+60+58)/3=62.67→63
    # تصحيح ناقص في الفصل الثاني: لا معدل له ولا سعي سنوي بعد
    m = rows["مريم"]
    assert m.term1 == 56 and m.term2 is None and m.annual is None
    s = report.stats()
    assert s["complete"] == 2 and s["passed"] == 2


def test_absent_counts_as_zero_when_chosen(year, conn, section):
    exams, ids = year
    a = next(r for r in annual.build(conn, section, "2026-2027", absent_zero=True).rows if r.full_name == "آمنة")
    assert a.term1 == 35                                    # (70+0)/2


def test_teacher_period_overrides_guess(year, store, conn, section):
    exams, ids = year
    store.set_period(exams["apr"], annual.EXCLUDED)
    store.set_period(exams["mar"], annual.TERM1)            # مثال: أُدخل في الفصل الأول
    report = annual.build(conn, section, "2026-2027")
    assert exams["apr"] not in [e.id for e in report.exams]
    assert [e.id for e in report.exams_of(annual.TERM1)] == [exams["oct"], exams["nov"], exams["mar"]]
    z = next(r for r in report.rows if r.full_name == "زينب")
    assert z.term1 == 83 and z.term2 is None and z.annual is None   # (90+81+77)/3=82.67، ولا أشهر للفصل الثاني
    with pytest.raises(AppError):
        store.set_period(exams["apr"], "غلط")
    store.set_period(exams["apr"], annual.AUTO)
    assert store.get_exam(exams["apr"]).period == ""


def test_real_register_feeds_annual(graded_exam, store, conn):
    """من درجات محفوظة فعلاً: الامتحان من 25 يُحوَّل إلى 100، والغائب يظهر غائباً."""
    exam, grading, students = graded_exam
    _grade(grading, exam, store)
    e = store.get_exam(exam)
    report = annual.build(conn, e.section_id, "2026-2027")
    assert [x.id for x in report.exams] == [exam] and annual.period_of(e) == annual.TERM1
    scores = [r.scores[exam] for r in report.rows if exam in r.scores]
    assert sorted(s.status for s in scores).count(annual.ABSENT) == 1
    assert all(s.value == 100 for s in scores if s.status == annual.OK)
    assert annual.sections_with_exams(store, "2026-2027") == [(e.section_id, "الرابع العلمي — شعبة أ")]


def test_annual_page_shows_prints_and_exports(year, qapp, data_dir, conn, section, store, monkeypatch, tmp_path):
    import openpyxl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QFileDialog

    from musahhih.sheet.annual_pdf import annual_html
    from musahhih.ui import dialogs
    from musahhih.ui.main_window import MainWindow

    exams, ids = year
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    monkeypatch.setattr(dialogs, "info", lambda *a, **k: None)
    window = MainWindow(conn)
    window.nav.button(7).click()                                   # زر «السعي السنوي» في الشريط
    page = window.annual
    assert window.stack.currentWidget() is page
    page.year_box.setCurrentIndex(page.year_box.findData("2026-2027"))
    page.section_box.setCurrentIndex(page.section_box.findData(section))
    heads = [page.table.horizontalHeaderItem(c).text() for c in range(page.table.columnCount())]
    assert heads[:2] == ["ت", "اسم الطالب"] and heads[-1] == "السعي السنوي"
    assert heads.index("معدل الفصل الأول") < heads.index("نصف السنة\n(من 50 ← من 100)") < heads.index("معدل الفصل الثاني")
    z = next(r for r in range(page.table.rowCount()) if page.table.item(r, 1).text() == "زينب")
    assert page.table.item(z, len(heads) - 1).text() == "83"

    page.absent_box.setChecked(True)                                # يُحفظ ويُعاد الحساب
    assert page.report.absent_zero and MainWindow(conn).annual.absent_box.isChecked()

    page._print()
    assert opened and opened[-1].endswith(".pdf")
    html = annual_html(page.report).split("<tr", 2)[1]
    assert html.rindex("ت</th>") > html.index("السعي السنوي")      # معكوس: «ت» في أقصى اليمين
    target = tmp_path / "سعي.xlsx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), ""))
    page._export()
    ws = openpyxl.load_workbook(target).active
    assert ws.sheet_view.rightToLeft
    row = next(r for r in ws.iter_rows(values_only=True) if r[1] == "زينب")
    assert row[-1] == 83
