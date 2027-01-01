"""النافذة الرئيسية: شريط جانبي للتنقل وصفحات المحتوى."""
from __future__ import annotations

import sqlite3

from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import APP_NAME, APP_SUBTITLE, __version__
from ..core.exams import ExamStore
from ..core.grading import GradingStore
from ..core.roster import Roster
from ..core.scans import ScanStore
from ..core.settings import Settings
from . import dialogs
from .annual_page import AnnualPage
from .archive_page import ArchivePage
from .classes_page import ClassesPage
from .exam_editor_page import ExamEditorPage
from .exams_page import ExamsPage
from .grading_page import GradingPage
from .home_page import HomePage
from .print_page import PrintPage
from .results_page import ResultsPage
from .scan_page import ScanPage
from .students_page import StudentsPage

# أقسام لم تُنفَّذ بعد: تظهر معطّلة مع رقم مرحلتها، حتى لا يوجد زر شكلي.
UPCOMING: list[tuple[str, int]] = []


class MainWindow(QMainWindow):
    def __init__(self, conn: sqlite3.Connection):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — {APP_SUBTITLE}")
        self.resize(1180, 740)
        self.setMinimumSize(1100, 640)
        self.roster = Roster(conn)

        self.home = HomePage(self.roster)
        self.classes = ClassesPage(self.roster)
        self.students = StudentsPage(self.roster)
        self.store = ExamStore(conn)
        self.settings = Settings(conn)
        self.exams = ExamsPage(self.store, self.roster, self.settings)
        self.editor = ExamEditorPage(self.store, self.roster, self.settings)
        # محرّر الامتحان صفحة داخلية تُفتح من قائمة الامتحانات وليس لها زر في الشريط
        self.scan = ScanPage(self.store, ScanStore(conn))
        self.grading = GradingPage(self.store, ScanStore(conn), GradingStore(conn), self.settings)
        self.results = ResultsPage(conn, self.store, self.roster)
        self.printing = PrintPage(conn, self.store, self.settings)
        self.archive = ArchivePage(conn, self.store)
        self.annual = AnnualPage(conn, self.store, self.settings)
        self.pages = [self.home, self.classes, self.students, self.exams, self.editor, self.scan, self.grading,
                      self.results, self.printing, self.archive, self.annual]

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.setCentralWidget(central)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(250)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(0, 0, 0, 12)
        side.setSpacing(0)
        name = QLabel(APP_NAME)
        name.setObjectName("appTitle")
        subtitle = QLabel(APP_SUBTITLE)
        subtitle.setObjectName("appSubtitle")
        side.addWidget(name)
        side.addWidget(subtitle)

        self.nav = QButtonGroup(self)
        for index, text in enumerate(("الرئيسية", "الصفوف والشعب", "إدارة الطلاب", "الامتحانات", "استيراد الأوراق", "تصحيح الامتحانات", "سجل الدرجات", "السعي السنوي", "طباعة الدرجات", "أرشيف الامتحانات")):
            button = QPushButton(text)
            button.setCheckable(True)
            self.nav.addButton(button, index)
            side.addWidget(button)
        self.nav.idClicked.connect(lambda i: self.show_page(self.NAV_PAGES[i]))
        new_exam = QPushButton("＋ إنشاء امتحان جديد")
        new_exam.clicked.connect(self._new_exam)
        side.addWidget(new_exam)
        self.mobile_button = QPushButton("الدرجات على الموبايل")
        self.mobile_button.clicked.connect(self._mobile)
        side.addWidget(self.mobile_button)
        self.backup_button = QPushButton("النسخ الاحتياطي")
        self.backup_button.clicked.connect(self._backup)
        side.addWidget(self.backup_button)

        if UPCOMING:
            note = QLabel("أقسام قيد الإنجاز")
            note.setObjectName("sidebarNote")
            side.addWidget(note)
        for text, phase in UPCOMING:
            button = QPushButton(f"{text}  (المرحلة {phase})")
            button.setEnabled(False)
            side.addWidget(button)
        side.addStretch()
        version = QLabel(f"الإصدار {__version__}")
        version.setObjectName("sidebarNote")
        side.addWidget(version)

        self.stack = QStackedWidget()
        for page in self.pages:
            self.stack.addWidget(page)
        layout.addWidget(sidebar)
        layout.addWidget(self.stack, 1)

        self.home.open_classes.connect(lambda: self.show_page(1))
        self.home.open_students.connect(lambda: self.show_page(2))
        self.classes.open_section.connect(self._open_section)
        self.exams.open_exam.connect(self._open_exam)
        self.editor.back.connect(lambda: self.show_page(3))
        self.grading.import_requested.connect(lambda exam_id: (self.scan.select_exam(exam_id), self.show_page(5)))
        self.editor.import_requested.connect(lambda: (self.scan.select_exam(self.editor.exam_id), self.show_page(5)))
        self.show_page(0)

        # مزامنة الدرجات مع مجلد السحابة (إن فُعّلت): بعد التشغيل بقليل ثم كل دقيقتين، وعند الإغلاق
        from PySide6.QtCore import QTimer
        self.conn = conn
        self.sync_timer = QTimer(self)
        self.sync_timer.setInterval(120_000)
        self.sync_timer.timeout.connect(self._auto_sync)
        self.sync_timer.start()
        QTimer.singleShot(5_000, self._auto_sync)

    # زر الشريط ← رقم الصفحة (المحرّر صفحة داخلية بلا زر، ويُضاء زر «الامتحانات» عند فتحه)
    NAV_PAGES = {0: 0, 1: 1, 2: 2, 3: 3, 4: 5, 5: 6, 6: 7, 7: 10, 8: 8, 9: 9}
    PAGE_NAV = {0: 0, 1: 1, 2: 2, 3: 3, 4: 3, 5: 4, 6: 5, 7: 6, 10: 7, 8: 8, 9: 9}

    def show_page(self, index: int) -> None:
        self.nav.button(self.PAGE_NAV[index]).setChecked(True)
        self.pages[index].refresh()
        self.stack.setCurrentIndex(index)

    def _open_section(self, section_id: int) -> None:
        self.show_page(2)
        self.students.show_section(section_id)

    def _auto_sync(self) -> None:
        from ..sheet import mobile_sync
        mobile_sync.auto_sync(self.conn)

    def _mobile(self) -> None:
        from .sync_dialog import SyncDialog
        SyncDialog(self, self.conn).exec()

    def _backup(self) -> None:
        from .backup_dialog import BackupDialog
        dialog = BackupDialog(self, self.conn)
        dialog.exec()
        if dialog.restored is not None:
            self._finish_restore(dialog.restored.path)

    def _finish_restore(self, path) -> None:
        """تُغلق القاعدة ثم تُستبدل البيانات، ثم يُغلق البرنامج ليُعاد فتحه على البيانات المستعادة."""
        from ..core import backup
        from ..core.errors import AppError
        self.sync_timer.stop()
        self._closing_after_restore = True
        self.conn.close()
        try:
            backup.restore(path)
            dialogs.info(self, "تمت الاستعادة بنجاح.\nسيُغلق البرنامج الآن؛ افتحه من جديد.")
        except AppError as exc:
            dialogs.error(self, f"{exc}\n\nسيُغلق البرنامج الآن؛ افتحه من جديد.")
        self.close()
        from PySide6.QtWidgets import QApplication
        QApplication.instance().quit()

    def closeEvent(self, event) -> None:
        if not getattr(self, "_closing_after_restore", False):
            self._auto_sync()
            from ..core import backup
            backup.auto_backup(self.conn)
        super().closeEvent(event)

    def _new_exam(self) -> None:
        self.show_page(3)
        self.exams.new_exam()

    def _open_exam(self, exam_id: int) -> None:
        self.editor.load(exam_id)
        self.show_page(4)
