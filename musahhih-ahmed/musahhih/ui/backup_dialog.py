"""نافذة «النسخ الاحتياطي»: نسخة كاملة الآن، نسخ تلقائية عند الإغلاق، واستعادة."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QVBoxLayout,
)

from ..core import backup
from ..core.errors import AppError
from ..core.settings import Settings
from . import dialogs

HELP = (
    "النسخة الاحتياطية تحفظ بياناتك في ملف واحد خارج الحاسوب، لتسترجعها إن تعطّل الحاسوب أو انتقلت إلى حاسوب جديد.\n"
    "• اختر مكان الحفظ: مجلد داخل Google Drive (My Drive) أو فلاش.\n"
    "• «نسخة كاملة الآن»: كل شيء، مع الأوراق الممسوحة والأرشيف.\n"
    "• النسخ التلقائية: الطلاب والامتحانات وكل الدرجات، عند إغلاق البرنامج إن تغيّر شيء (تُحفظ آخر 10 نسخ)."
)


class BackupDialog(QDialog):
    def __init__(self, parent, conn):
        super().__init__(parent)
        self.conn = conn
        self.settings = Settings(conn)
        self.restored = None             # معلومات النسخة المستعادة (ليُغلق البرنامج بعدها)
        self.setWindowTitle("النسخ الاحتياطي")
        layout = QVBoxLayout(self)
        hint = QLabel(HELP)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        row = QHBoxLayout()
        row.addWidget(QLabel("مكان الحفظ:"))
        self.folder = QLineEdit(self.settings.get(backup.FOLDER_KEY) or self._suggested())
        self.folder.setReadOnly(True)
        self.folder.setPlaceholderText("اختر مجلداً داخل Google Drive أو فلاشاً")
        row.addWidget(self.folder, 1)
        choose = QPushButton("اختيار…")
        choose.clicked.connect(self._choose)
        row.addWidget(choose)
        layout.addLayout(row)

        self.auto = QCheckBox("نسخة تلقائية عند إغلاق البرنامج")
        self.auto.setChecked(self.settings.get(backup.AUTO_KEY) == "1")
        self.auto.toggled.connect(self._toggle)
        layout.addWidget(self.auto)
        self.status = QLabel()
        self.status.setObjectName("pageHint")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        layout.addWidget(QLabel("النسخ الموجودة (الأحدث أولاً):"))
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda item: self._restore(item.data(Qt.ItemDataRole.UserRole)))
        layout.addWidget(self.list, 1)

        buttons = QHBoxLayout()
        self.backup_button = QPushButton("نسخة كاملة الآن")
        self.backup_button.setObjectName("primary")
        self.backup_button.clicked.connect(self._backup)
        self.restore_selected = QPushButton("استعادة المحددة")
        self.restore_selected.clicked.connect(self._restore_current)
        restore_file = QPushButton("استعادة من ملف…")
        restore_file.clicked.connect(self._restore_file)
        self.open_button = QPushButton("فتح المجلد")
        self.open_button.clicked.connect(self._open)
        close = QPushButton("إغلاق")
        close.clicked.connect(self.reject)
        for b in (self.backup_button, self.restore_selected, restore_file, self.open_button):
            buttons.addWidget(b)
        buttons.addStretch()
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.resize(720, 520)
        self._refresh()

    def _suggested(self) -> str:
        """مجلد «الدرجات على الموبايل» إن كان مختاراً (Google Drive)."""
        from ..sheet import mobile_sync
        folder = self.settings.get(mobile_sync.FOLDER_KEY)
        try:
            return str(mobile_sync.resolve_folder(folder)) if folder and Path(folder).is_dir() else ""
        except AppError:
            return ""

    def _base(self) -> Path | None:
        return Path(self.folder.text()) / backup.FOLDER_NAME if self.folder.text() else None

    def _refresh(self) -> None:
        has = bool(self.folder.text())
        if has and not self.settings.get(backup.FOLDER_KEY):
            self.settings.set(backup.FOLDER_KEY, self.folder.text())
        for w in (self.backup_button, self.open_button, self.auto):
            w.setEnabled(has)
        last = self.settings.get(backup.LAST_KEY)
        self.status.setText(f"آخر نسخة: {last}" if last else "لم تُؤخذ أي نسخة بعد.")
        self.list.clear()
        for info in backup.list_backups(self._base()):
            item = QListWidgetItem(info.label)
            item.setData(Qt.ItemDataRole.UserRole, str(info.path))
            item.setToolTip(info.path.name)
            self.list.addItem(item)
        self.restore_selected.setEnabled(self.list.count() > 0)
        if self.list.count():
            self.list.setCurrentRow(0)

    def _choose(self) -> None:
        start = self.folder.text() or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "اختر مكان حفظ النسخ الاحتياطية", start)
        if not folder:
            return
        from ..sheet import mobile_sync
        try:
            folder = str(mobile_sync.resolve_folder(folder))   # يرفض مجلدات Google Drive الخاصة
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        self.folder.setText(folder)
        self.settings.set(backup.FOLDER_KEY, folder)
        if not self.auto.isChecked():
            self.auto.setChecked(True)
        self._refresh()

    def _toggle(self, checked: bool) -> None:
        self.settings.set(backup.AUTO_KEY, "1" if checked else "0")

    def _busy(self, func):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return func()
        finally:
            QApplication.restoreOverrideCursor()

    def _backup(self) -> None:
        try:
            path = self._busy(lambda: backup.create_backup(
                self.conn, self.folder.text(), full=True, progress=lambda i, n: QApplication.processEvents()))
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        self._refresh()
        size = path.stat().st_size / 1_048_576
        dialogs.info(self, f"حُفظت النسخة الكاملة ({size:.1f} ميغابايت):\n{path}")

    def _restore_current(self) -> None:
        item = self.list.currentItem()
        if item is not None:
            self._restore(item.data(Qt.ItemDataRole.UserRole))

    def _restore_file(self) -> None:
        start = str(self._base() or Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "اختر ملف النسخة الاحتياطية", start, "نسخة احتياطية (*.zip)")
        if path:
            self._restore(path)

    def _restore(self, path: str) -> None:
        try:
            info = backup.read_backup(path)
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        what = ("كل البيانات والأوراق" if info.full
                else "الطلاب والامتحانات والدرجات (الأوراق الممسوحة الحالية تبقى كما هي)")
        if not dialogs.confirm(
                self, f"استعادة النسخة المأخوذة في {info.created or info.path.name}؟\n"
                      f"فيها {info.students} طالب و {info.exams} امتحان.\n\n"
                      f"سيُستبدل بها: {what}.\n"
                      "تُحفظ قبل ذلك نسخة كاملة من وضعك الحالي، ثم يُغلق البرنامج لتعيد فتحه.",
                yes="استعادة", title="استعادة نسخة احتياطية"):
            return
        try:
            self._busy(lambda: backup.safety_backup(self.conn))
        except AppError as exc:
            dialogs.error(self, f"لم تتم الاستعادة: تعذر حفظ نسخة من الوضع الحالي أولاً.\n{exc}")
            return
        self.restored = info
        self.accept()

    def _open(self) -> None:
        base = self._base()
        if base is None:
            return
        target = base if base.exists() else base.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
