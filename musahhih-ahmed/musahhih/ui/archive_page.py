"""صفحة أرشيف الامتحانات: حفظ الأوراق المصححة وعليها الدرجات، مرتبةً حسب السنة الدراسية."""
from __future__ import annotations

import sqlite3

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QProgressDialog,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core import results
from ..core.errors import AppError
from ..core.exams import ExamStore
from ..core.scans import MATCHED, ScanStore
from ..sheet import archive
from . import dialogs
from .exams_page import ui_date

OK, OLD, NONE = "#2f6f68", "#b26a00", "#6b7280"


class ArchivePage(QWidget):
    def __init__(self, conn: sqlite3.Connection, store: ExamStore):
        super().__init__()
        self.setObjectName("page")
        self.conn, self.store, self.scans = conn, store, ScanStore(conn)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)

        top = QHBoxLayout()
        title = QLabel("أرشيف الامتحانات")
        title.setObjectName("pageTitle")
        top.addWidget(title)
        top.addStretch()
        top.addWidget(QLabel("السنة الدراسية:"))
        self.year_box = QComboBox()
        self.year_box.setMinimumWidth(160)
        self.year_box.currentIndexChanged.connect(lambda *_: self._load())
        top.addWidget(self.year_box)
        root.addLayout(top)

        hint = QLabel("يحفظ الأرشيف أوراق كل امتحان كما مسحتها، وعليها الدرجات وعلامات التصحيح والدرجة النهائية، "
                      "في ملف واحد لكل الطلاب وملف لكل طالب، مع سجل الدرجات (PDF وExcel). "
                      "إن عدّلت درجة بعد الأرشفة يظهر «يحتاج تحديثاً»؛ اضغط «أرشفة» مرة أخرى.")
        hint.setObjectName("pageHint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["السنة", "الامتحان", "الصف / الشعبة", "التاريخ", "الأوراق", "الأرشيف"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemDoubleClicked.connect(lambda *_: self._open_sheets())
        root.addWidget(self.table, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.archive_button = QPushButton("أرشفة الامتحان")
        self.archive_button.setObjectName("primary")
        self.archive_button.clicked.connect(self._archive)
        self.all_button = QPushButton("أرشفة كل ما يحتاج")
        self.all_button.setToolTip("كل امتحان له أوراق ممسوحة ولم يُؤرشف أو تغيرت درجاته بعد أرشفته")
        self.all_button.clicked.connect(self._archive_all)
        self.sheets_button = QPushButton("فتح الأوراق المصححة")
        self.sheets_button.clicked.connect(self._open_sheets)
        self.folder_button = QPushButton("فتح مجلد الأرشيف")
        self.folder_button.clicked.connect(self._open_folder)
        self.copy_button = QPushButton("نسخ إلى فلاش…")
        self.copy_button.clicked.connect(self._copy)
        for b in (self.archive_button, self.all_button):
            row.addWidget(b)
        row.addStretch()
        root.addLayout(row)
        row = QHBoxLayout()
        row.setSpacing(8)
        for b in (self.sheets_button, self.folder_button, self.copy_button):
            row.addWidget(b)
        row.addStretch()
        root.addLayout(row)

    # ---------- تحميل ----------
    def _exams(self):
        return [e for e in self.store.list_exams() if e.approved and self.scans.summary(e.id).matched]

    def refresh(self) -> None:
        current = self.year_box.currentData()
        years = sorted({results.academic_year(e.exam_date) for e in self._exams()} - {""}, reverse=True)
        self.year_box.blockSignals(True)
        self.year_box.clear()
        self.year_box.addItem("كل السنوات", "")
        for y in years:
            self.year_box.addItem(y, y)
        self.year_box.setCurrentIndex(max(self.year_box.findData(current), 0))
        self.year_box.blockSignals(False)
        self._load()

    def _status(self, exam_id: int) -> tuple[str, str]:
        a = archive.info(self.conn, exam_id)
        if a is None or not a.sheets.exists():
            return "غير مؤرشف", NONE
        if not archive.is_current(self.conn, exam_id):
            return f"يحتاج تحديثاً (تغيرت الدرجات بعد {a.created_at[:16]})", OLD
        return f"✓ مؤرشف {a.created_at[:16]}", OK

    def _load(self) -> None:
        selected = self._exam_id()
        year = self.year_box.currentData()
        exams = [e for e in self._exams() if not year or results.academic_year(e.exam_date) == year]
        exams.sort(key=lambda e: e.exam_date, reverse=True)
        self.table.setRowCount(len(exams))
        for r, e in enumerate(exams):
            status, color = self._status(e.id)
            cells = (results.academic_year(e.exam_date), f"{e.name} — {e.subject}",
                     f"{e.grade_name} / {e.section_name}", ui_date(e.exam_date),
                     str(len(self.scans.pages(e.id, MATCHED))), status)
            for c, value in enumerate(cells):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, e.id)
                if c == 5:
                    item.setForeground(QBrush(QColor(color)))
                self.table.setItem(r, c, item)
        ids = [e.id for e in exams]
        if ids:   # يبقى المحدد سابقاً، وإلا أول امتحان (الأحدث)
            self.table.setCurrentCell(ids.index(selected) if selected in ids else 0, 0)
        self._update_buttons()

    def _exam_id(self) -> int | None:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _update_buttons(self) -> None:
        exam_id = self._exam_id()
        archived = exam_id is not None and archive.info(self.conn, exam_id) is not None
        self.archive_button.setEnabled(exam_id is not None)
        self.archive_button.setText("تحديث أرشيف الامتحان" if archived else "أرشفة الامتحان")
        for b in (self.sheets_button, self.folder_button, self.copy_button):
            b.setEnabled(archived)
        self.all_button.setEnabled(any(not archive.is_current(self.conn, e.id) for e in self._exams()))

    # ---------- أوامر ----------
    def _run(self, exam_ids: list[int]) -> int:
        """يؤرشف الامتحانات مع شريط تقدم. يعيد عدد ما نجح."""
        progress = QProgressDialog("جارٍ إنشاء الأرشيف…", "إيقاف", 0, 100, self)
        progress.setWindowTitle("أرشفة الامتحانات")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        done = 0
        for n, exam_id in enumerate(exam_ids, start=1):
            e = self.store.get_exam(exam_id)
            progress.setLabelText(f"({n} من {len(exam_ids)}) {e.name} — {e.grade_name} / {e.section_name}")

            def report(step: int, total: int) -> bool:
                progress.setMaximum(max(total, 1))
                progress.setValue(step)
                QApplication.processEvents()
                return not progress.wasCanceled()

            try:
                archive.create(self.conn, exam_id, report)
                done += 1
            except AppError as exc:
                progress.close()
                dialogs.error(self, f"{e.name} — {e.section_name}:\n{exc}")
                break
        progress.close()
        self._load()
        return done

    def _incomplete_warning(self, exam_id: int) -> str:
        s = results.combined(self.conn, exam_id).stats()
        return f"\n(تنبيه: {s['incomplete']} طالباً لم يكتمل تصحيحهم بعد، فتظهر أوراقهم بما صُحح منها فقط.)" \
            if s["incomplete"] else ""

    def _archive(self) -> None:
        exam_id = self._exam_id()
        if exam_id is None:
            return
        if self._run([exam_id]):
            a = archive.info(self.conn, exam_id)
            dialogs.info(self, f"تم حفظ {a.pages} ورقة مصححة لـ {a.students} طالباً في:\n{a.folder}"
                               + self._incomplete_warning(exam_id))

    def _archive_all(self) -> None:
        pending = [e.id for e in self._exams() if not archive.is_current(self.conn, e.id)]
        if not pending:
            dialogs.info(self, "كل الامتحانات مؤرشفة ومحدَّثة.")
            return
        if not dialogs.confirm(self, f"سيُؤرشف {len(pending)} امتحاناً. قد يستغرق ذلك بضع دقائق. هل تريد المتابعة؟",
                               yes="أرشفة"):
            return
        done = self._run(pending)
        dialogs.info(self, f"تمت أرشفة {done} من {len(pending)} امتحاناً.\nالمجلد:\n{archive.root()}")

    def _open_sheets(self) -> None:
        exam_id = self._exam_id()
        a = archive.info(self.conn, exam_id) if exam_id is not None else None
        if a and a.sheets.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(a.sheets)))
        elif exam_id is not None:
            dialogs.error(self, "لم يُؤرشف هذا الامتحان بعد. اضغط «أرشفة الامتحان».")

    def _open_folder(self) -> None:
        exam_id = self._exam_id()
        a = archive.info(self.conn, exam_id) if exam_id is not None else None
        if a and a.folder.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(a.folder)))

    def _copy(self) -> None:
        exam_id = self._exam_id()
        if exam_id is None:
            return
        folder = QFileDialog.getExistingDirectory(self, "اختر الفلاش أو المجلد الذي تُنسخ إليه")
        if not folder:
            return
        try:
            target = archive.copy_to(self.conn, exam_id, folder)
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        dialogs.info(self, f"تم النسخ إلى:\n{target}")
