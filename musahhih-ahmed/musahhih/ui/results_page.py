"""صفحة سجل الدرجات: جدول النتائج، البحث والترتيب، التصدير إلى Excel والطباعة."""
from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont, QFontMetrics
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import paths
from ..core import results
from ..core.errors import AppError
from ..core.exams import ExamStore, format_marks, part_letter, question_title
from ..core.results_export import export_excel, percent, status_text
from ..core.roster import Roster, format_student_code, name_key
from ..sheet.register_pdf import write_register_pdf
from . import dialogs
from .theme import exam_combo

SORTS = [("أبجدياً", "name"), ("الدرجة: الأعلى أولاً", "high"), ("الدرجة: الأدنى أولاً", "low"),
         ("الرقم التعريفي", "code")]


class NumberItem(QTableWidgetItem):
    """خلية رقمية تُرتب بالقيمة لا بالنص، والفارغة («—») في الآخر."""

    def __init__(self, value: float | None):
        super().__init__("—" if value is None else format_marks(value))
        self.value = value
        self.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

    def __lt__(self, other):
        a = -1e9 if self.value is None else self.value
        b = -1e9 if getattr(other, "value", None) is None else other.value
        return a < b


class ExternalMarksDialog(QDialog):
    """إدخال درجات تحسين لامتحان أُجري خارج البرنامج: درجة نهائية لكل طالب أعاد الامتحان."""

    def __init__(self, parent, conn, exam_id: int):
        from PySide6.QtGui import QIntValidator
        from PySide6.QtWidgets import QDialogButtonBox
        super().__init__(parent)
        self.conn, self.exam_id = conn, exam_id
        register = results.combined(conn, exam_id, external=False)
        total = register.exam.total_marks
        self.saved = results.external_marks(conn, exam_id)
        self.setWindowTitle("درجات تحسين من خارج البرنامج")
        layout = QVBoxLayout(self)
        hint = QLabel(f"اكتب الدرجة النهائية (من {format_marks(total)}) لكل طالبة أعادت الامتحان خارج البرنامج، "
                      "واترك الخانة فارغة لغيرها. في السجل والسعي السنوي تُعتمد الدرجة الأعلى بين الدرجتين.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.search = QLineEdit()
        self.search.setPlaceholderText("بحث بالاسم")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        rows = sorted(register.results, key=lambda r: name_key(r.full_name))
        self.table = QTableWidget(len(rows), 3)
        self.table.setHorizontalHeaderLabels(["اسم الطالب", "الدرجة الحالية", "درجة التحسين"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.edits: dict[int, QLineEdit] = {}
        for i, r in enumerate(rows):
            self.table.setItem(i, 0, QTableWidgetItem(r.full_name))
            current = "غائب" if r.absent else ("—" if r.final is None else format_marks(r.final))
            item = QTableWidgetItem(current)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(i, 1, item)
            edit = QLineEdit("" if r.student_id not in self.saved else format_marks(self.saved[r.student_id]))
            edit.setValidator(QIntValidator(0, int(total), edit))
            edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            edit.setPlaceholderText("—")
            edit.setStyleSheet("margin: 2px 6px; padding: 0 4px; min-height: 28px; max-height: 28px;")
            self.table.setCellWidget(i, 2, edit)
            self.edits[r.student_id] = edit
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(2, 140)
        layout.addWidget(self.table, 1)
        buttons = QDialogButtonBox()
        buttons.addButton("حفظ", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("إلغاء", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(560, 600)

    def _filter(self, text: str) -> None:
        needle = name_key(text)
        for i in range(self.table.rowCount()):
            self.table.setRowHidden(i, bool(needle) and needle not in name_key(self.table.item(i, 0).text()))

    def values(self) -> dict[int, float | None]:
        """ما تغيّر فقط: درجة جديدة، أو None لحذف درجة محفوظة."""
        changed = {}
        for sid, edit in self.edits.items():
            text = edit.text().strip()
            value = float(text) if text else None
            if value != self.saved.get(sid):
                changed[sid] = value
        return changed

    def _save(self) -> None:
        try:
            results.set_external_marks(self.conn, self.exam_id, self.values())
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        self.accept()


class ResultsPage(QWidget):
    def __init__(self, conn, store: ExamStore, roster: Roster):
        super().__init__()
        self.setObjectName("page")
        self.conn, self.store, self.roster = conn, store, roster
        self.register: results.Register | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)
        top = QHBoxLayout()
        title = QLabel("سجل الدرجات")
        title.setObjectName("pageTitle")
        top.addWidget(title)
        top.addStretch()
        top.addWidget(QLabel("السنة الدراسية:"))
        self.year_box = QComboBox()
        self.year_box.setMinimumWidth(130)
        self.year_box.currentIndexChanged.connect(lambda *_: self._load_exams())
        top.addWidget(self.year_box)
        top.addWidget(QLabel("الامتحان:"))
        self.exam_box = exam_combo()
        self.exam_box.setMinimumWidth(320)
        self.exam_box.currentIndexChanged.connect(lambda *_: self._load())
        top.addWidget(self.exam_box)
        root.addLayout(top)

        tools = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("بحث بالاسم أو الرقم")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda *_: self._fill())
        self.search.setMinimumWidth(170)
        tools.addWidget(self.search)
        tools.addWidget(QLabel("الترتيب:"))
        self.sort_box = QComboBox()
        for text, key in SORTS:
            self.sort_box.addItem(text, key)
        self.sort_box.currentIndexChanged.connect(lambda *_: self._fill())
        tools.addWidget(self.sort_box)
        self.parts_box = QCheckBox("عرض درجات الفروع")
        self.parts_box.setChecked(True)
        self.parts_box.toggled.connect(lambda *_: self._fill())
        tools.addWidget(self.parts_box)
        tools.addStretch()
        self.external_button = QPushButton("إدخال درجات تحسين…")
        self.external_button.setToolTip("لامتحان تحسين أُجري خارج البرنامج: أدخل الدرجة النهائية فقط، وتُعتمد الأعلى")
        self.external_button.clicked.connect(self._external)
        self.excel_button = QPushButton("تصدير إلى Excel")
        self.excel_button.clicked.connect(self._export)
        self.print_button = QPushButton("طباعة السجل")
        self.print_button.setObjectName("primary")
        self.print_button.clicked.connect(self._print)
        tools.addWidget(self.excel_button)
        tools.addWidget(self.print_button)
        root.addLayout(tools)

        # تنبيه حين يقع تاريخ الامتحان في سنة دراسية غير الحالية (غالباً خطأ في إدخال التاريخ)
        self.year_warning = QFrame()
        self.year_warning.setObjectName("card")
        warn_row = QHBoxLayout(self.year_warning)
        self.year_warning_text = QLabel()
        self.year_warning_text.setWordWrap(True)
        self.year_warning_text.setStyleSheet("color: #b3261e; font-weight: bold;")
        warn_row.addWidget(self.year_warning_text, 1)
        self.date_button = QPushButton("تصحيح تاريخ الامتحان")
        self.date_button.setObjectName("primary")
        self.date_button.clicked.connect(self._fix_date)
        warn_row.addWidget(self.date_button)
        self.year_warning.hide()
        root.addWidget(self.year_warning)

        self.table = QTableWidget()
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        root.addWidget(self.table, 1)
        self.summary = QLabel()
        self.summary.setObjectName("pageHint")
        self.summary.setWordWrap(True)
        bottom = QHBoxLayout()
        bottom.addWidget(self.summary, 1)
        bottom.addWidget(self.external_button, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(bottom)

    # ---------- تحميل ----------
    def refresh(self) -> None:
        current_year = self.year_box.currentData()
        years = sorted({results.academic_year(e.exam_date) for e in self.store.list_exams() if e.approved}, reverse=True)
        self.year_box.blockSignals(True)
        self.year_box.clear()
        self.year_box.addItem("كل السنوات", "")
        for y in years:
            if y:
                self.year_box.addItem(y, y)
        self.year_box.setCurrentIndex(max(self.year_box.findData(current_year), 0))
        self.year_box.blockSignals(False)
        self._load_exams()

    def select_exam(self, exam_id: int) -> None:
        self.refresh()
        index = self.exam_box.findData(exam_id)
        if index >= 0:
            self.exam_box.setCurrentIndex(index)

    def _load_exams(self) -> None:
        current = self.exam_box.currentData()
        year = self.year_box.currentData()
        self.exam_box.blockSignals(True)
        self.exam_box.clear()
        for e in self.store.list_exams():
            if e.approved and (not year or results.academic_year(e.exam_date) == year):
                self.exam_box.addItem(f"{e.name} — {e.subject} ({e.grade_name} / {e.section_name})"
                                      f" — {results.academic_year(e.exam_date)}", e.id)
        self.exam_box.setCurrentIndex(max(self.exam_box.findData(current), 0))
        self.exam_box.blockSignals(False)
        self._load()

    def _load(self) -> None:
        exam_id = self.exam_box.currentData()
        self.register = results.combined(self.conn, exam_id) if exam_id is not None else None
        self._update_year_warning()
        self._fill()

    def _update_year_warning(self) -> None:
        from PySide6.QtCore import QDate
        from .exams_page import ui_date
        if self.register is None:
            self.year_warning.hide()
            return
        exam = self.register.exam
        year = results.academic_year(exam.exam_date)
        now = results.academic_year(QDate.currentDate().toString("yyyy-MM-dd"))
        self.year_warning.setVisible(year != now)
        self.year_warning_text.setText(
            f"تاريخ الامتحان {ui_date(exam.exam_date)} يجعله من سنة {year} لا السنة الحالية {now}. "
            "إن كان خطأ فصحّحه.")

    def _fix_date(self) -> None:
        from .exam_dialogs import DateDialog
        exam_id = self.exam_box.currentData()
        if exam_id is None:
            return
        dialog = DateDialog(self, self.store.get_exam(exam_id).exam_date)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.store.set_date(exam_id, dialog.value())
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        self.year_box.setCurrentIndex(0)      # «كل السنوات» حتى لا يختفي الامتحان بعد انتقاله لسنته
        self.select_exam(exam_id)

    def _names(self) -> tuple[str, str]:
        e = self.register.exam
        return e.grade_name, e.section_name

    # ---------- الجدول ----------
    def _rows(self):
        rows = list(self.register.results)
        needle = name_key(self.search.text())
        if needle:
            rows = [r for r in rows if needle in name_key(r.full_name) or needle in format_student_code(r.student_id)]
        return self._sorted(rows)

    def _sorted(self, rows):
        """بترتيب «الترتيب:» المختار (أبجدياً افتراضياً)؛ يُستعمل للجدول وللسجل المطبوع."""
        rows = list(rows)
        key = self.sort_box.currentData()
        if key == "name":
            rows.sort(key=lambda r: name_key(r.full_name))
        elif key == "code":
            rows.sort(key=lambda r: r.student_id)
        else:
            def score(r):
                return r.final if r.final is not None else -1
            rows.sort(key=score, reverse=(key == "high"))
        return rows

    def _fill(self) -> None:
        enabled = self.register is not None
        for w in (self.excel_button, self.print_button, self.search, self.sort_box, self.parts_box):
            w.setEnabled(enabled)
        self.external_button.setEnabled(enabled and not self.register.exam.is_makeup)
        if not enabled:
            self.table.setRowCount(0)
            self.table.setColumnCount(0)
            self.summary.setText("لا توجد امتحانات معتمدة بعد.")
            return
        exam, questions = self.register.exam, self.register.questions
        with_parts = self.parts_box.isChecked()
        # عناوين مختصرة في الجدول (س1، س1/أ) حتى يتسع الجدول؛ الكاملة في التلميح وفي Excel والطباعة
        heads, tips = ["ت", "الرقم", "اسم الطالب"], ["", "", ""]
        for qi, q in enumerate(questions):
            if with_parts and len(q.parts) > 1:
                for pi, p in enumerate(q.parts):
                    letter = part_letter(pi, exam.label_style)
                    heads.append(f"س{qi + 1}/{letter}\n(من {format_marks(p.max_marks)})")
                    tips.append(f"{question_title(qi)} — الفرع {letter}")
            heads.append(f"س{qi + 1}\n(من {format_marks(q.total)})")
            tips.append(f"{question_title(qi)} — المجموع")
        heads += [f"النهائية\n(من {format_marks(exam.total_marks)})", "الحالة"]
        tips += ["الدرجة النهائية", ""]
        rows = self._rows()
        self.table.setSortingEnabled(False)
        self.table.clear()
        self.table.setColumnCount(len(heads))
        self.table.setHorizontalHeaderLabels(heads)
        for c, tip in enumerate(tips):
            if tip:
                self.table.horizontalHeaderItem(c).setToolTip(tip)
        self.table.setRowCount(len(rows))
        bold = QFont()
        bold.setBold(True)
        grey = QBrush(QColor("#888888"))
        for i, r in enumerate(rows):
            cells: list[QTableWidgetItem] = [NumberItem(i + 1), QTableWidgetItem(format_student_code(r.student_id)),
                                             QTableWidgetItem(r.full_name)]
            for qi, q in enumerate(questions):
                if with_parts and len(q.parts) > 1:
                    cells += [NumberItem(r.parts.get(p.id)) for p in q.parts]
                item = NumberItem(r.questions[qi])
                if r.complete and not r.counted[qi]:
                    item.setForeground(grey)
                    item.setToolTip("لا يدخل في الدرجة النهائية (يُحتسب أفضل الأسئلة)")
                cells.append(item)
            final = NumberItem(r.final)
            final.setFont(bold)
            if not r.complete and not r.absent:
                final.setToolTip(f"ما صُحح حتى الآن: {format_marks(r.partial)}")
            elif r.note:
                final.setToolTip(r.note)
            cells += [final, QTableWidgetItem(status_text(r))]
            for c, item in enumerate(cells):
                if c == 1 or c == len(cells) - 1:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(i, c, item)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(48)
        # العناوين بخط عريض: يُحسب عرضها بالخط العريض حتى لا تُقصّ («السؤال الأول (من 20)»)
        bold_header = QFont(header.font())
        bold_header.setBold(True)
        metrics = QFontMetrics(bold_header)
        for c, text in enumerate(heads):
            if c == 2:
                self.table.setColumnWidth(c, max(180, self.table.sizeHintForColumn(c) + 16))
                continue
            needed = max(metrics.horizontalAdvance(line) for line in text.split("\n")) + 24
            header.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(c, max(needed, self.table.sizeHintForColumn(c) + 16))
        s = self.register.stats()
        avg = "—" if s["average"] is None else format_marks(round(s["average"], 2))
        note = f"   ·   يُحتسب أفضل {exam.answer_count} أسئلة (غير المحتسب باللون الرمادي)" if exam.answer_count else ""
        self.summary.setText(
            f"الطلاب: {s['students']}   ·   الغائبون: {s['absent']}   ·   تصحيحهم ناقص: {s['incomplete']}   ·   "
            f"المتوسط: {avg}   ·   الأعلى: {format_marks(s['highest']) if s['highest'] is not None else '—'}   ·   "
            f"الأدنى: {format_marks(s['lowest']) if s['lowest'] is not None else '—'}   ·   "
            f"الناجحون: {s['passed']}   ·   <b>نسبة النجاح: {percent(s['pass_rate'])}</b>{note}"
            + self._completion_note()
        )

    def _completion_note(self) -> str:
        """هل اكتملت درجات الامتحان (مع ملحقه) لكل الطلاب؟ وإلا: من بقي وماذا يفعل المدرّس."""
        results_ = self.register.results
        from_makeup = sum(bool(r.source) and r.source_kind != "improve" for r in results_)
        improved = sum(r.source_kind == "improve" for r in results_)
        kept = sum(bool(r.note) and not r.source for r in results_)
        lines = []
        if from_makeup:
            lines.append(f"منها {from_makeup} درجة من الامتحان الملحق.")
        if improved or kept:
            lines.append(f"امتحان التحسين: تحسّنت درجة {improved}، وبقيت الدرجة الأصلية الأعلى لـ {kept} "
                         "(مرّر المؤشر على الدرجة النهائية لترى الدرجتين).")
        newcomers = [r.full_name for r in results_ if r.absent and "بعد اعتماد" in r.note]
        if newcomers:
            lines.append(f"<span style='color:#b3261e'>أُضيفوا للشعبة بعد اعتماد الامتحان: {'، '.join(newcomers)}</span>"
                         " — لطباعة أوراقهم: افتح الامتحان واضغط «أوراق الطلاب الجدد»، "
                         "أو اكتب درجاتهم من «إدخال درجات تحسين…».")
        absent = [r.full_name for r in results_ if r.absent]
        incomplete = sum(not r.absent and not r.complete for r in results_)
        if not absent and not incomplete:
            lines.append("<b style='color:#2f6f68'>✓ اكتملت درجات جميع الطلاب في هذا الامتحان.</b>")
        elif absent and not self.register.exam.is_makeup:
            lines.append(f"<span style='color:#b3261e'>بلا درجة (غائبون): {'، '.join(absent)}</span> — "
                         "لإدخال درجاتهم: افتح الامتحان من «الامتحانات» واضغط «امتحان ملحق للغائبين».")
        return "<br>" + "<br>".join(lines) if lines else ""

    def _external(self) -> None:
        if self.register is None or self.register.exam.is_makeup:
            return
        exam_id = self.register.exam.id
        if ExternalMarksDialog(self, self.conn, exam_id).exec() == QDialog.DialogCode.Accepted:
            self._load()

    # ---------- التصدير والطباعة ----------
    def _warn_incomplete(self) -> bool:
        s = self.register.stats()
        if s["incomplete"]:
            return dialogs.confirm(self, f"تصحيح {s['incomplete']} طالباً لم يكتمل، وستظهر درجاتهم النهائية «—».\n"
                                         "هل تريد المتابعة؟", yes="متابعة")
        return True

    def _export(self) -> None:
        if not self.register or not self._warn_incomplete():
            return
        e = self.register.exam
        path, _ = QFileDialog.getSaveFileName(self, "حفظ سجل الدرجات", f"درجات {e.name} - {e.grade_name} {e.section_name}.xlsx",
                                              "ملفات Excel (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            export_excel(self.register, path, *self._names(), with_parts=self.parts_box.isChecked())
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        dialogs.info(self, f"تم تصدير سجل الدرجات إلى:\n{path}")

    def _print(self) -> None:
        if not self.register or not self._warn_incomplete():
            return
        path = paths.exam_dir(self.register.exam.id) / "results.pdf"
        try:
            ordered = results.Register(self.register.exam, self.register.questions,
                                       self._sorted(self.register.results))
            write_register_pdf(ordered, path, *self._names())
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
