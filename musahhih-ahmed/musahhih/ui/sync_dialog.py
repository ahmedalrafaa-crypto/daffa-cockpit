"""نافذة «الدرجات على الموبايل»: اختيار مجلد Google Drive (أو OneDrive) وتفعيل المزامنة التلقائية."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from ..core.errors import AppError
from ..core.settings import Settings
from ..sheet import mobile_sync
from . import dialogs

HELP = (
    "لتصلك الدرجات على الموبايل في أي وقت، حتى والحاسوب مطفأ:\n"
    "١. ثبّت على الحاسوب «Google Drive للكمبيوتر» وسجّل الدخول بحسابك (أو استعمل OneDrive الموجود في ويندوز).\n"
    "٢. اختر هنا مجلداً داخل Google Drive (مثل «My Drive»)، وفعّل المزامنة التلقائية.\n"
    "٣. على الموبايل افتح تطبيق Google Drive بالحساب نفسه، ستجد مجلد «مصحح أحمد - الدرجات».\n\n"
    "يضع البرنامج فيه PDF لسجل كل امتحان وللسعي السنوي لكل شعبة، ويحدّثها كل دقيقتين ما دام مفتوحاً، "
    "وعند إغلاقه. الملفات في حسابك الخاص، ولا يراها غيرك ما لم تشاركها بنفسك."
)


class SyncDialog(QDialog):
    def __init__(self, parent, conn):
        super().__init__(parent)
        self.conn = conn
        self.settings = Settings(conn)
        self.setWindowTitle("الدرجات على الموبايل")
        layout = QVBoxLayout(self)
        hint = QLabel(HELP)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        row = QHBoxLayout()
        row.addWidget(QLabel("مجلد المزامنة:"))
        self.folder = QLineEdit(self.settings.get(mobile_sync.FOLDER_KEY))
        self.folder.setReadOnly(True)
        self.folder.setPlaceholderText("اختر مجلداً داخل Google Drive")
        row.addWidget(self.folder, 1)
        choose = QPushButton("اختيار…")
        choose.clicked.connect(self._choose)
        row.addWidget(choose)
        layout.addLayout(row)
        self.enabled = QCheckBox("مزامنة تلقائية (كل دقيقتين وعند إغلاق البرنامج)")
        self.enabled.setChecked(self.settings.get(mobile_sync.ENABLED_KEY) == "1")
        self.enabled.toggled.connect(self._toggle)
        layout.addWidget(self.enabled)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setObjectName("pageHint")
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        self.sync_button = QPushButton("مزامنة الآن")
        self.sync_button.setObjectName("primary")
        self.sync_button.clicked.connect(self._sync)
        self.open_button = QPushButton("فتح المجلد")
        self.open_button.clicked.connect(self._open)
        close = QPushButton("إغلاق")
        close.clicked.connect(self.accept)
        for b in (self.sync_button, self.open_button):
            buttons.addWidget(b)
        buttons.addStretch()
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.resize(620, 360)
        self._update()

    def _update(self) -> None:
        has = bool(self.folder.text())
        self.sync_button.setEnabled(has)
        self.open_button.setEnabled(has)
        self.enabled.setEnabled(has)
        last = self.settings.get(mobile_sync.LAST_KEY)
        self.status.setText(f"آخر مزامنة: {last}" if last else "لم تتم أي مزامنة بعد.")

    def _choose(self) -> None:
        start = self.folder.text() or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "اختر مجلداً داخل Google Drive", start)
        if not folder:
            return
        try:
            folder = str(mobile_sync.resolve_folder(folder))
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        self.folder.setText(folder)
        self.settings.set(mobile_sync.FOLDER_KEY, folder)
        if not self.enabled.isChecked():
            self.enabled.setChecked(True)
        self._update()
        self._sync()

    def _toggle(self, checked: bool) -> None:
        self.settings.set(mobile_sync.ENABLED_KEY, "1" if checked else "0")

    def _sync(self) -> None:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = mobile_sync.sync(self.conn, self.folder.text())
        except AppError as exc:
            QApplication.restoreOverrideCursor()
            dialogs.error(self, str(exc))
            return
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            dialogs.error(self, f"تعذرت المزامنة: {exc}")
            return
        QApplication.restoreOverrideCursor()
        self._update()
        self.status.setText(self.status.text() + f" — كُتب {result.written} ملف، ولم يتغير {result.unchanged}"
                            + (f"، وحُذف {result.removed}" if result.removed else "") + ".")

    def _open(self) -> None:
        target = Path(self.folder.text()) / mobile_sync.ROOT_NAME
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target if target.exists() else Path(self.folder.text()))))
