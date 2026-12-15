"""صفحة استيراد أوراق الإجابة الممسوحة ومراجعتها."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QProgressDialog, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core.errors import AppError
from ..core.exams import ExamStore
from ..core.scans import DUPLICATE, MATCHED, UNKNOWN, ScanStore
from ..scan import importer
from . import dialogs
from .theme import exam_combo

STATUS_TEXT = {MATCHED: "مطابقة", DUPLICATE: "مكررة", UNKNOWN: "غير معروفة"}


class AssignDialog(QDialog):
    def __init__(self, parent, students, page_count: int, late=()):
        super().__init__(parent)
        self.setWindowTitle("تعيين الورقة لطالب")
        form = QFormLayout()
        self.student = QComboBox()
        for s in students:
            self.student.addItem(s.full_name, s.student_id)
        # طلاب أُضيفوا للشعبة بعد الاعتماد: يُضافون للامتحان عند التعيين
        self.late_ids = {s.student_id for s in late}
        for s in late:
            self.student.addItem(f"{s.full_name} (جديد — يُضاف للامتحان)", s.student_id)
        self.page = QSpinBox()
        self.page.setRange(1, max(page_count, 1))
        form.addRow("الطالب:", self.student)
        form.addRow("رقم الصفحة:", self.page)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        box = QDialogButtonBox()
        box.addButton("تعيين", QDialogButtonBox.ButtonRole.AcceptRole).setObjectName("primary")
        box.addButton("إلغاء", QDialogButtonBox.ButtonRole.RejectRole)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)


class ViewDialog(QDialog):
    def __init__(self, parent, path: Path, title: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        label = QLabel()
        label.setPixmap(QPixmap(str(path)).scaledToHeight(820, Qt.TransformationMode.SmoothTransformation))
        layout = QVBoxLayout(self)
        layout.addWidget(label)


class ScanPage(QWidget):
    def __init__(self, store: ExamStore, scans: ScanStore):
        super().__init__()
        self.setObjectName("page")
        self.store, self.scans = store, scans
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 24)
        root.setSpacing(12)
        title = QLabel("استيراد أوراق الإجابة")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        top = QHBoxLayout()
        top.addWidget(QLabel("الامتحان:"))
        self.exam = exam_combo()
        self.exam.setMinimumWidth(320)
        self.exam.currentIndexChanged.connect(lambda *_: self._load())
        top.addWidget(self.exam)
        top.addStretch()
        self.import_button = QPushButton("استيراد ملفات المسح (PDF أو صور)")
        self.import_button.setObjectName("primary")
        self.import_button.clicked.connect(self._import)
        top.addWidget(self.import_button)
        root.addLayout(top)

        self.summary = QLabel()
        self.summary.setObjectName("pageHint")
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)

        show = QHBoxLayout()
        show.addWidget(QLabel("عرض:"))
        self.filter_box = QComboBox()
        self.filter_box.addItem("ما يحتاج مراجعة فقط", "review")
        self.filter_box.addItem("كل الأوراق المستوردة", "all")
        self.filter_box.currentIndexChanged.connect(lambda *_: self._load())
        show.addWidget(self.filter_box)
        hint = QLabel("لتحديد عدة أوراق: Ctrl أو Shift مع النقر")
        hint.setObjectName("pageHint")
        show.addWidget(hint)
        show.addStretch()
        root.addLayout(show)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["ت", "الحالة", "الطالب", "الصفحة", "المصدر", "ملاحظة"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemDoubleClicked.connect(lambda *_: self._view())
        root.addWidget(self.table, 1)

        self.missing = QLabel()
        self.missing.setObjectName("pageHint")
        self.missing.setWordWrap(True)
        root.addWidget(self.missing)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.view_button = QPushButton("عرض الورقة")
        self.view_button.clicked.connect(self._view)
        self.assign_button = QPushButton("تعيين لطالب")
        self.assign_button.clicked.connect(self._assign)
        self.promote_button = QPushButton("اعتماد المكررة بدل الأصل")
        self.promote_button.clicked.connect(self._promote)
        self.realign_button = QPushButton("إعادة تقويم غير المقوَّمة")
        self.realign_button.setToolTip("محاولة جديدة لتقويم الأوراق غير المقوَّمة المحفوظة، دون إعادة الاستيراد")
        self.realign_button.clicked.connect(self._realign)
        self.delete_button = QPushButton("حذف المحدد")
        self.delete_button.setObjectName("danger")
        self.delete_button.clicked.connect(self._delete)
        self.delete_file_button = QPushButton("حذف أوراق هذا الملف")
        self.delete_file_button.setObjectName("danger")
        self.delete_file_button.setToolTip("كل الصفحات التي جاءت من ملف المسح نفسه الذي منه الورقة المحددة")
        self.delete_file_button.clicked.connect(self._delete_file)
        self.delete_all_button = QPushButton("حذف جميع الأوراق")
        self.delete_all_button.setObjectName("danger")
        self.delete_all_button.clicked.connect(self._delete_all)
        self.confirm_button = QPushButton("تأكيد اكتمال الاستيراد")
        self.confirm_button.setObjectName("primary")
        self.confirm_button.clicked.connect(self._confirm)
        # صفان حتى لا تُقصّ نصوص الأزرار: أدوات الورقة المحددة، ثم الحذف وتأكيد الاكتمال
        for b in (self.view_button, self.assign_button, self.promote_button, self.realign_button):
            row.addWidget(b)
        row.addStretch()
        root.addLayout(row)
        row = QHBoxLayout()
        row.setSpacing(8)
        for b in (self.delete_button, self.delete_file_button, self.delete_all_button):
            row.addWidget(b)
        row.addStretch()
        row.addWidget(self.confirm_button)
        root.addLayout(row)

    def refresh(self) -> None:
        current = self.exam.currentData()
        self.exam.blockSignals(True)
        self.exam.clear()
        for e in self.store.list_exams():
            if e.approved:
                self.exam.addItem(f"{e.name} — {e.subject} ({e.grade_name} / {e.section_name})", e.id)
        index = self.exam.findData(current)
        self.exam.setCurrentIndex(max(index, 0))
        self.exam.blockSignals(False)
        self._load()

    def select_exam(self, exam_id: int) -> None:
        self.refresh()
        index = self.exam.findData(exam_id)
        if index >= 0:
            self.exam.setCurrentIndex(index)

    def _exam_id(self) -> int | None:
        return self.exam.currentData()

    def _selected_ids(self) -> list[int]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self.table.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in rows]

    def _selected(self):
        """الورقة المحددة إن كانت واحدة فقط (للعرض والتعيين والاعتماد)."""
        ids = self._selected_ids()
        return self.scans.get(ids[0]) if len(ids) == 1 else None

    def _load(self) -> None:
        exam_id = self._exam_id()
        self.table.setRowCount(0)
        if exam_id is None:
            self.summary.setText("لا توجد امتحانات معتمدة. اعتمد امتحاناً أولاً من صفحة «الامتحانات».")
            self.missing.setText("")
            self._update_buttons()
            return
        names = {s.student_id: s.full_name for s in self.store.exam_students(exam_id)}
        pages = self.scans.pages(exam_id)
        if self.filter_box.currentData() == "review":
            pages = [p for p in pages if p.status != MATCHED or not p.aligned]
        self.table.setRowCount(len(pages))
        for r, p in enumerate(pages):
            status = STATUS_TEXT[p.status] + ("" if p.aligned or p.status == UNKNOWN else " (غير مقوَّمة)")
            cells = (str(p.seq), status, names.get(p.student_id, "—"), str(p.page or "—"), p.source, p.note)
            for c, value in enumerate(cells):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, p.id)
                self.table.setItem(r, c, item)
        s = self.scans.summary(exam_id)
        confirmed = "  ✓ تم تأكيد الاكتمال" if self.scans.is_confirmed(exam_id) else ""
        self.summary.setText(
            f"الأوراق المستوردة: {s.total}   ·   مطابقة: {s.matched}   ·   مكررة: {s.duplicate}   ·   "
            f"غير معروفة: {s.unknown}   ·   غير مقوَّمة: {s.misaligned}\n"
            f"الطلاب: {s.students}   ·   مكتملة أوراقهم: {s.complete}   ·   بلا أي ورقة: {s.absent}{confirmed}"
        )
        incomplete = [f"{r.full_name} (ناقص: {'، '.join(map(str, r.missing))})"
                      for r in self.scans.student_report(exam_id) if r.missing and r.present]
        absent = [r.full_name for r in self.scans.student_report(exam_id) if not r.present]
        parts = []
        if incomplete:
            parts.append("أوراق ناقصة: " + "؛ ".join(incomplete))
        if absent:
            parts.append("لم تُستورد لهم أوراق: " + "، ".join(absent))
        self.missing.setText("\n".join(parts))
        self._update_buttons()

    def _update_buttons(self) -> None:
        has_exam = self._exam_id() is not None
        scan = self._selected()
        self.import_button.setEnabled(has_exam)
        self.view_button.setEnabled(scan is not None)
        self.assign_button.setEnabled(scan is not None)
        self.promote_button.setEnabled(scan is not None and scan.status == DUPLICATE)
        count = len(self._selected_ids())
        self.delete_button.setEnabled(count > 0)
        self.delete_button.setText(f"حذف المحدد ({count})" if count > 1 else "حذف المحدد")
        self.delete_file_button.setEnabled(scan is not None)
        self.realign_button.setEnabled(has_exam and self.scans.summary(self._exam_id()).misaligned > 0)
        self.delete_all_button.setEnabled(has_exam and bool(self.scans.pages(self._exam_id())))
        self.confirm_button.setEnabled(has_exam and self.scans.summary(self._exam_id()).total > 0)

    def _try(self, action) -> bool:
        try:
            action()
            return True
        except AppError as exc:
            dialogs.error(self, str(exc))
            return False

    def _import(self) -> None:
        exam_id = self._exam_id()
        files, _ = QFileDialog.getOpenFileNames(
            self, "اختيار ملفات المسح", "", "ملفات المسح (*.pdf *.jpg *.jpeg *.png *.tif *.tiff *.bmp)")
        if not files:
            return
        progress = QProgressDialog("جارٍ استيراد الأوراق…", "إيقاف", 0, 100, self)
        progress.setWindowTitle("استيراد الأوراق")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)

        def report(done: int, total: int) -> bool:
            progress.setMaximum(max(total, 1))
            progress.setValue(done)
            QApplication.processEvents()
            return not progress.wasCanceled()

        result: list = []
        ok = self._try(lambda: result.append(importer.import_files(self.scans, exam_id, files, report)))
        progress.close()
        self._load()
        if not ok:
            return
        r = result[0]
        lines = [f"استُوردت {r.pages} صفحة: {r.matched} مطابقة، {r.duplicate} مكررة، {r.unknown} غير معروفة."]
        if r.misaligned:
            lines.append(f"{r.misaligned} ورقة لم تُقوَّم بالعلامات المرجعية؛ راجعها في الجدول.")
        if r.cancelled:
            lines.append("أُوقف الاستيراد قبل اكتماله، والأوراق التي دخلت محفوظة.")
        if r.failed_files:
            lines.append("تعذر قراءة: " + "، ".join(r.failed_files))
        dialogs.info(self, "\n".join(lines))

    def _realign(self) -> None:
        exam_id = self._exam_id()
        progress = QProgressDialog("جارٍ تقويم الأوراق…", "إيقاف", 0, 100, self)
        progress.setWindowTitle("إعادة التقويم")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)

        def report(done: int, total: int) -> bool:
            progress.setMaximum(max(total, 1))
            progress.setValue(done)
            QApplication.processEvents()
            return not progress.wasCanceled()

        result: list = []
        ok = self._try(lambda: result.append(importer.realign(self.scans, exam_id, report)))
        progress.close()
        self._load()
        if not ok:
            return
        fixed, total = result[0]
        text = f"قُوِّمت {fixed} من {total} ورقة."
        if fixed < total:
            text += ("\nالباقية تبقى صالحة للتصحيح بالدرجات، وتُعرض كاملة بدل قصّ السؤال.\n"
                     "غالباً خرجت مربعات زواياها السوداء من حدود المسح بسبب ميل كبير؛ "
                     "إن أردت، أعد مسحها مستقيمة ثم احذف القديمة.")
        dialogs.info(self, text)

    def _view(self) -> None:
        scan = self._selected()
        if scan:
            ViewDialog(self, scan.path, scan.source).exec()

    def _assign(self) -> None:
        scan = self._selected()
        if not scan:
            return
        exam_id = self._exam_id()
        from ..core.roster import Roster
        from ..sheet import workflow
        late = workflow.late_students(self.store, Roster(self.store.conn), exam_id)
        dialog = AssignDialog(self, self.store.exam_students(exam_id), self.store.page_count(exam_id), late)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        student_id = dialog.student.currentData()

        def run():
            if student_id in dialog.late_ids:
                self.store.add_late_students(exam_id, [s for s in late if s.student_id == student_id])
            importer.assign_manually(self.scans, scan.id, student_id, dialog.page.value())

        if self._try(run):
            self._load()

    def _promote(self) -> None:
        scan = self._selected()
        if scan and self._try(lambda: self.scans.promote(scan.id)):
            self._load()

    def _confirm_delete(self, ids: list[int], what: str) -> bool:
        """تأكيد الحذف مع العدد، وتنبيه إن كان لأصحاب هذه الأوراق درجات محفوظة."""
        exam_id = self._exam_id()
        graded = self.scans.graded_students(exam_id, ids)
        names = {s.student_id: s.full_name for s in self.store.exam_students(exam_id)}
        matched = [i for i in ids if self.scans.get(i).status == MATCHED]
        if self.scans.graded_students(exam_id, matched) and not self._archive_before_delete(exam_id):
            return False
        text = f"هل تريد حذف {what} ({len(ids)} ورقة) مع صورها؟\nلا يمكن التراجع عن الحذف."
        if graded:
            text += ("\n\nتنبيه: لهؤلاء درجات محفوظة: " + "، ".join(names.get(s, "") for s in graded[:6])
                     + (" …" if len(graded) > 6 else "")
                     + ".\nالدرجات لا تُحذف، لكنهم سيظهرون بلا أوراق حتى تعيد استيراد أوراقهم.")
        return dialogs.confirm(self, text, yes="حذف")

    def _archive_before_delete(self, exam_id: int) -> bool:
        """أوراق مصححة: صورها لازمة لطباعة الدرجات وللأرشيف ولمراجعة التصحيح.
        لا تُحذف قبل أن يُحفظ أرشيف محدَّث للامتحان (فيه الأوراق وعليها الدرجات)."""
        from ..sheet import archive
        if archive.is_current(self.store.conn, exam_id):
            return True
        if not dialogs.confirm(
            self,
            "هذه أوراق مصححة، وصورها يحتاجها البرنامج في:\n"
            "• طباعة الدرجات على الأوراق\n• أرشيف الامتحان\n• مراجعة التصحيح إن اعترض طالب\n\n"
            "ولم يُؤرشف هذا الامتحان بعد (أو تغيرت درجاته بعد أرشفته).\n"
            "لا يُسمح بحذفها إلا بعد حفظ أرشيف محدَّث فيه الأوراق وعليها الدرجات. هل تريد الأرشفة الآن؟\n\n"
            "نصيحة: لا حاجة لحذف الأوراق بعد التصحيح أصلاً؛ مساحتها صغيرة.",
            yes="أرشفة الآن ثم متابعة الحذف", no="إلغاء الحذف",
        ):
            return False
        progress = QProgressDialog("جارٍ أرشفة الامتحان قبل الحذف…", "إيقاف", 0, 100, self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)

        def report(done: int, total: int) -> bool:
            progress.setMaximum(max(total, 1))
            progress.setValue(done)
            QApplication.processEvents()
            return not progress.wasCanceled()

        ok = self._try(lambda: archive.create(self.store.conn, exam_id, report))
        progress.close()
        if ok:
            dialogs.info(self, f"تم حفظ الأرشيف في:\n{archive.info(self.store.conn, exam_id).folder}")
        return ok

    def _delete(self) -> None:
        ids = self._selected_ids()
        if ids and self._confirm_delete(ids, "الأوراق المحددة" if len(ids) > 1 else "هذه الورقة"):
            self.scans.delete_many(ids)
            self._load()

    def _delete_file(self) -> None:
        scan = self._selected()
        if scan is None:
            return
        name = self.scans.source_file(scan)
        ids = [p.id for p in self.scans.pages(self._exam_id()) if self.scans.source_file(p) == name]
        if self._confirm_delete(ids, f"كل أوراق الملف «{name}»"):
            self.scans.delete_many(ids)
            self._load()

    def _delete_all(self) -> None:
        exam_id = self._exam_id()
        ids = [p.id for p in self.scans.pages(exam_id)]
        if not ids or not self._confirm_delete(ids, "جميع الأوراق المستوردة لهذا الامتحان"):
            return
        if not dialogs.confirm(self, f"تأكيد أخير: سيُحذف {len(ids)} ورقة. هل أنت متأكد؟", yes="نعم، احذف الكل"):
            return
        self.scans.delete_all(exam_id)
        self._load()
        dialogs.info(self, "حُذفت جميع الأوراق المستوردة. يمكنك استيراد ملفات المسح من جديد.")

    def _confirm(self) -> None:
        exam_id = self._exam_id()
        s = self.scans.summary(exam_id)
        if s.complete < s.students and not dialogs.confirm(
            self, f"{s.students - s.complete} طالباً أوراقهم ناقصة أو غائبة. هل تؤكد اكتمال الاستيراد على ذلك؟",
            yes="تأكيد",
        ):
            return
        if self._try(lambda: self.scans.confirm(exam_id)):
            self._load()
            dialogs.info(self, "تم تأكيد اكتمال الاستيراد. يمكنك الآن البدء من صفحة «تصحيح الامتحانات».")
