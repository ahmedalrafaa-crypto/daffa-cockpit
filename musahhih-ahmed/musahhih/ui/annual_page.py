"""صفحة السعي السنوي: لكل شعبة وسنة دراسية جدول فيه أشهر الفصل الأول ومعدله، ونصف السنة،
وأشهر الفصل الثاني ومعدله، ثم السعي السنوي."""
from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import paths
from ..core import annual, results
from ..core.annual_export import export_annual_excel
from ..core.errors import AppError
from ..core.exams import ExamStore
from ..core.settings import Settings
from ..sheet.annual_pdf import write_annual_pdf
from . import dialogs

ABSENT_ZERO_KEY = annual.ABSENT_ZERO_KEY
AVERAGE_FILL = QColor("#eeeeee")
ANNUAL_FILL = QColor("#dde7ee")


class PeriodsDialog(QDialog):
    """تصنيف امتحانات الشعبة في السنة: أي شهر لأي فصل، وأيها نصف السنة، وأيها لا يُحتسب."""

    def __init__(self, parent, store: ExamStore, section_id: int, year: str):
        super().__init__(parent)
        self.setWindowTitle("تصنيف الامتحانات في السعي السنوي")
        self.store = store
        self.exams = annual.year_exams(store, section_id, year)
        layout = QVBoxLayout(self)
        hint = QLabel("حدّد لكل امتحان مكانه. «تلقائي» يعتمد على التاريخ: أيلول إلى كانون الثاني للفصل الأول، "
                      "وما بعده للفصل الثاني، والامتحان الذي في اسمه «نصف» هو نصف السنة.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.table = QTableWidget(len(self.exams), 3)
        self.table.setHorizontalHeaderLabels(["الامتحان", "التاريخ", "مكانه في السعي"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.boxes: list[QComboBox] = []
        for i, e in enumerate(self.exams):
            self.table.setItem(i, 0, QTableWidgetItem(e.name))
            date_item = QTableWidgetItem(e.exam_date)
            date_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(i, 1, date_item)
            box = QComboBox()
            box.addItem(f"تلقائي ({annual.PERIOD_NAMES[annual.guess_period(e)]})", annual.AUTO)
            for key in (annual.TERM1, annual.MIDYEAR, annual.TERM2, annual.EXCLUDED):
                box.addItem(annual.PERIOD_NAMES[key], key)
            box.setCurrentIndex(max(box.findData(e.period), 0))
            self.table.setCellWidget(i, 2, box)
            self.boxes.append(box)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table)
        buttons = QDialogButtonBox()
        buttons.addButton("حفظ", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("إلغاء", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(720, 420)

    def _save(self) -> None:
        for e, box in zip(self.exams, self.boxes):
            if box.currentData() != e.period:
                self.store.set_period(e.id, box.currentData())
        self.accept()


class AnnualPage(QWidget):
    def __init__(self, conn, store: ExamStore, settings: Settings):
        super().__init__()
        self.setObjectName("page")
        self.conn, self.store, self.settings = conn, store, settings
        self.report: annual.AnnualReport | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)
        top = QHBoxLayout()
        title = QLabel("السعي السنوي")
        title.setObjectName("pageTitle")
        top.addWidget(title)
        top.addStretch()
        top.addWidget(QLabel("السنة الدراسية:"))
        self.year_box = QComboBox()
        self.year_box.setMinimumWidth(130)
        self.year_box.currentIndexChanged.connect(lambda *_: self._load_sections())
        top.addWidget(self.year_box)
        top.addWidget(QLabel("الشعبة:"))
        self.section_box = QComboBox()
        self.section_box.setMinimumWidth(260)
        self.section_box.currentIndexChanged.connect(lambda *_: self._load())
        top.addWidget(self.section_box)
        root.addLayout(top)

        tools = QHBoxLayout()
        self.absent_box = QCheckBox("احتساب الغياب (بلا ملحق) صفراً")
        self.absent_box.setChecked(self.settings.get(ABSENT_ZERO_KEY) == "1")
        self.absent_box.toggled.connect(self._absent_toggled)
        tools.addWidget(self.absent_box)
        tools.addStretch()
        self.periods_button = QPushButton("تصنيف الامتحانات…")
        self.periods_button.clicked.connect(self._edit_periods)
        self.excel_button = QPushButton("تصدير إلى Excel")
        self.excel_button.clicked.connect(self._export)
        self.print_button = QPushButton("طباعة السعي")
        self.print_button.setObjectName("primary")
        self.print_button.clicked.connect(self._print)
        for b in (self.periods_button, self.excel_button, self.print_button):
            tools.addWidget(b)
        root.addLayout(tools)

        self.table = QTableWidget()
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        root.addWidget(self.table, 1)
        self.summary = QLabel()
        self.summary.setObjectName("pageHint")
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)

    # ---------- تحميل ----------
    def refresh(self) -> None:
        from PySide6.QtCore import QDate
        current = self.year_box.currentData()
        now = results.academic_year(QDate.currentDate().toString("yyyy-MM-dd"))
        years = sorted({results.academic_year(e.exam_date) for e in self.store.list_exams()
                        if e.approved} - {""}, reverse=True)
        self.year_box.blockSignals(True)
        self.year_box.clear()
        for y in years:
            self.year_box.addItem(y, y)
        index = self.year_box.findData(current)
        self.year_box.setCurrentIndex(index if index >= 0 else max(self.year_box.findData(now), 0))
        self.year_box.blockSignals(False)
        self._load_sections()

    def _load_sections(self) -> None:
        current = self.section_box.currentData()
        year = self.year_box.currentData()
        self.section_box.blockSignals(True)
        self.section_box.clear()
        for section_id, label in annual.sections_with_exams(self.store, year) if year else []:
            self.section_box.addItem(label, section_id)
        self.section_box.setCurrentIndex(max(self.section_box.findData(current), 0))
        self.section_box.blockSignals(False)
        self._load()

    def _load(self) -> None:
        section_id, year = self.section_box.currentData(), self.year_box.currentData()
        self.report = annual.build(self.conn, section_id, year, self.absent_box.isChecked()) \
            if section_id is not None and year else None
        self._fill()

    def _absent_toggled(self, checked: bool) -> None:
        self.settings.set(ABSENT_ZERO_KEY, "1" if checked else "0")
        self._load()

    def _edit_periods(self) -> None:
        if self.report is None:
            return
        if PeriodsDialog(self, self.store, self.report.section_id, self.report.year).exec() == QDialog.DialogCode.Accepted:
            self._load()

    # ---------- الجدول ----------
    def _fill(self) -> None:
        enabled = self.report is not None
        for w in (self.periods_button, self.excel_button, self.print_button, self.absent_box):
            w.setEnabled(enabled)
        self.table.clear()
        if not enabled:
            self.table.setRowCount(0)
            self.table.setColumnCount(0)
            self.summary.setText("لا توجد امتحانات معتمدة بعد.")
            return
        cols = annual.columns(self.report)
        heads = ["ت", "اسم الطالب"] + [c.head for c in cols]
        self.table.setColumnCount(len(heads))
        self.table.setHorizontalHeaderLabels(heads)
        self.table.setRowCount(len(self.report.rows))
        bold = QFont()
        bold.setBold(True)
        exams = {e.id: e for e in self.report.exams}
        for i, r in enumerate(self.report.rows):
            items = [QTableWidgetItem(str(i + 1)), QTableWidgetItem(r.full_name)]
            for c in cols:
                item = QTableWidgetItem(annual.cell_text(r, c))
                if c.kind == "exam":
                    s = r.scores.get(c.exam_id)
                    e = exams[c.exam_id]
                    if s is not None and s.source:
                        item.setToolTip(f"الدرجة من {s.source}")
                    elif s is not None and s.status == annual.OK and e.total_marks != 100:
                        item.setToolTip(f"محوَّلة إلى 100 (الامتحان من {e.total_marks:g})")
                    if s is not None and s.status != annual.OK:
                        item.setForeground(QBrush(QColor("#b3261e")))
                else:
                    item.setFont(bold)
                    item.setBackground(ANNUAL_FILL if c.kind == "annual" else AVERAGE_FILL)
                items.append(item)
            for col, item in enumerate(items):
                if col != 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(i, col, item)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(1, max(190, self.table.sizeHintForColumn(1) + 16))   # الاسم كاملاً لا مقصوصاً
        s = self.report.stats()
        avg = "—" if s["average"] is None else f"{s['average']:.2f}".rstrip("0").rstrip(".")
        missing = [name for name, period in (("أشهر الفصل الأول", annual.TERM1), ("نصف السنة", annual.MIDYEAR),
                                             ("أشهر الفصل الثاني", annual.TERM2)) if not self.report.exams_of(period)]
        lines = [f"الطلاب: {s['students']}   ·   اكتمل سعيهم: {s['complete']}   ·   متوسط السعي: {avg}   ·   "
                 f"الناجحون (50 فأكثر): {s['passed']}",
                 f"{annual.FORMULA_NOTE} · {annual.absent_note(self.report.absent_zero)}"]
        if missing:
            lines.append(f"<span style='color:#b3261e'>لم تُضف بعد: {'، '.join(missing)} — "
                         "يظهر السعي السنوي بعد اكتمال الفصلين ونصف السنة.</span>")
        self.summary.setText("<br>".join(lines))

    # ---------- التصدير والطباعة ----------
    def _file_stem(self) -> str:
        r = self.report
        return f"السعي السنوي - {r.grade_name} {r.section_name} - {r.year}"

    def _export(self) -> None:
        if self.report is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "حفظ السعي السنوي", f"{self._file_stem()}.xlsx",
                                              "ملفات Excel (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            export_annual_excel(self.report, path)
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        dialogs.info(self, f"تم تصدير السعي السنوي إلى:\n{path}")

    def _print(self) -> None:
        if self.report is None:
            return
        folder = paths.data_dir() / "السعي السنوي"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{self._file_stem()}.pdf"
        try:
            write_annual_pdf(self.report, path)
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
