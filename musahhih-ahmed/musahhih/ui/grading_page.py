"""شاشة التصحيح اليدوي: سؤال واحد لطالب واحد في كل مرة، والحفظ فوري عند كل اعتماد."""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFrame, QGraphicsPixmapItem, QGraphicsScene, QGraphicsView, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QProgressBar, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from ..core.annotations import AnnotationStore
from ..core.errors import AppError
from ..core.exams import ExamStore, format_marks, is_whole, part_letter, question_title
from ..core.grading import GRADED, GradingStore
from ..core.roster import format_student_code
from ..core.scans import ScanStore
from ..core.settings import Settings
from ..scan import align, crops, importer
from . import dialogs
from .theme import exam_combo

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫،,", "0123456789...")
CACHE_SIZE = 10
MARK_STYLE = "padding: 2px 6px; min-height: 36px; max-height: 36px;"  # الارتفاع في النمط نفسه: النمط يتغلب على setFixedHeight في إصدارات Qt الحديثة


def parse_mark(text: str) -> float | None:
    """«٤٫٥» أو «4,5» أو «4.5» ← 4.5؛ النص الفارغ أو غير الرقمي ← None."""
    text = text.strip().translate(_DIGITS)
    try:
        return float(text) if text else None
    except ValueError:
        return None


def to_pixmap(image: np.ndarray) -> QPixmap:
    h, w = image.shape[:2]
    qimage = QImage(image.data, w, h, image.strides[0], QImage.Format.Format_BGR888)
    return QPixmap.fromImage(qimage.copy())


class ZoomView(QGraphicsView):
    """عرض الصورة مع التكبير (Ctrl + العجلة أو الأزرار) والتحريك بالسحب.

    إن فُعّلت أداة رسم (دائرة أو خط) يرسم المدرّس بالسحب على صورة الإجابة، فتُرسل الإشارة drawn
    بالمليمتر على الورقة: كل صورة معروضة معها (رقم الصفحة، موضع زاويتها العليا اليسرى على الورقة بالمليمتر).
    """

    drawn = Signal(str, int, float, float, float, float)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(Qt.GlobalColor.lightGray)
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.tool: str | None = None
        self._items: list[tuple[QGraphicsPixmapItem, tuple | None]] = []
        self._marks: list = []
        self._start = None
        self._target = None
        self._temp = None

    def show_pixmaps(self, pixmaps: list[QPixmap], meta: list | None = None) -> None:
        scene = self.scene()
        scene.clear()
        self._items, self._marks, self._temp = [], [], None
        y = 0
        for i, pixmap in enumerate(pixmaps):
            item = QGraphicsPixmapItem(pixmap)
            item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            item.setPos(0, y)
            scene.addItem(item)
            self._items.append((item, meta[i] if meta else None))
            y += pixmap.height() + 12
        scene.setSceneRect(scene.itemsBoundingRect())
        self.fit_width()

    # ---------- الرسم ----------
    def set_tool(self, tool: str | None) -> None:
        self.tool = tool
        self.setDragMode(QGraphicsView.DragMode.NoDrag if tool else QGraphicsView.DragMode.ScrollHandDrag)
        self.viewport().setCursor(Qt.CursorShape.CrossCursor if tool else Qt.CursorShape.OpenHandCursor)

    def can_draw(self) -> bool:
        return any(m is not None for _, m in self._items)

    def _hit(self, point):
        for item, m in self._items:
            if m is not None and item.sceneBoundingRect().contains(point):
                return item, m
        return None

    def to_mm(self, item, meta, point) -> tuple[float, float]:
        k = align.PX_PER_MM
        _, ox, oy = meta
        return ox + (point.x() - item.x()) / k, oy + (point.y() - item.y()) / k

    def draw_annotations(self, annotations) -> None:
        """يعرض فوق الصور الدوائر والخطوط المحفوظة لهذا الطالب (ما يقع منها داخل الصور المعروضة)."""
        for mark in self._marks:
            self.scene().removeItem(mark)
        self._marks = []
        k = align.PX_PER_MM
        pen = QPen(QColor("#c00000"))
        pen.setWidthF(0.5 * k)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        for item, m in self._items:
            if m is None:
                continue
            page, ox, oy = m
            bounds = item.sceneBoundingRect()
            for a in annotations:
                if a.page != page:
                    continue
                p1 = QPointF(item.x() + (a.x1 - ox) * k, item.y() + (a.y1 - oy) * k)
                p2 = QPointF(item.x() + (a.x2 - ox) * k, item.y() + (a.y2 - oy) * k)
                if not bounds.intersects(QRectF(p1, p2).normalized().adjusted(-1, -1, 1, 1)):
                    continue
                if a.kind == "circle":
                    mark = self.scene().addEllipse(QRectF(p1, p2).normalized(), pen)
                else:
                    mark = self.scene().addLine(QLineF(p1, p2), pen)
                self._marks.append(mark)

    def mousePressEvent(self, event) -> None:
        if self.tool and event.button() == Qt.MouseButton.LeftButton:
            point = self.mapToScene(event.position().toPoint())
            hit = self._hit(point)
            if hit:
                self._start, self._target = point, hit
                pen = QPen(QColor("#c00000"))
                pen.setWidthF(0.5 * align.PX_PER_MM)
                self._temp = (self.scene().addEllipse(QRectF(point, point), pen) if self.tool == "circle"
                              else self.scene().addLine(QLineF(point, point), pen))
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._start is not None and self._temp is not None:
            point = self.mapToScene(event.position().toPoint())
            if self.tool == "circle":
                self._temp.setRect(QRectF(self._start, point).normalized())
            else:
                self._temp.setLine(QLineF(self._start, point))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._start is not None:
            point = self.mapToScene(event.position().toPoint())
            item, meta = self._target
            x1, y1 = self.to_mm(item, meta, self._start)
            x2, y2 = self.to_mm(item, meta, point)
            if self._temp is not None:
                self.scene().removeItem(self._temp)
            self._start = self._target = self._temp = None
            self.drawn.emit(self.tool, meta[0], x1, y1, x2, y2)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # ---------- التكبير ----------
    def fit_width(self) -> None:
        rect = self.scene().sceneRect()
        if rect.width() <= 0:
            return
        self.resetTransform()
        scale = (self.viewport().width() - 4) / rect.width()
        self.scale(scale, scale)
        self.centerOn(rect.center().x(), rect.top())

    def zoom(self, factor: float) -> None:
        self.scale(factor, factor)

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(1.15 if event.angleDelta().y() > 0 else 1 / 1.15)
        else:
            super().wheelEvent(event)


class MarkEdit(QLineEdit):
    focused = None   # يُستدعى عند التركيز ليمرّر اللوحة إلى الخانة الحالية

    def focusInEvent(self, event):
        super().focusInEvent(event)
        QTimer.singleShot(0, self.selectAll)
        if self.focused:
            self.focused()


class PendingDialog(QDialog):
    def __init__(self, parent, items):
        super().__init__(parent)
        self.setWindowTitle("الإجابات غير المصححة")
        self.setMinimumSize(460, 480)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("انقر نقرتين على إجابة للانتقال إليها:"))
        self.list = QListWidget()
        for p in items:
            text = f"{question_title(p.question_index)} — {p.student.full_name}" + ("  (متخطّاة)" if p.skipped else "")
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, (p.question_index, p.student.student_id))
            self.list.addItem(item)
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        layout.addWidget(self.list)
        close = QPushButton("إغلاق")
        close.clicked.connect(self.reject)
        layout.addWidget(close)

    def choice(self):
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None


class GradingPage(QWidget):
    import_requested = Signal(int)   # فتح صفحة الاستيراد على هذا الامتحان

    def __init__(self, store: ExamStore, scans: ScanStore, grading: GradingStore, settings: Settings):
        super().__init__()
        self.setObjectName("page")
        self.store, self.scans, self.grading, self.settings = store, scans, grading, settings
        self.exam_id: int | None = None
        self.questions, self.students, self.boxes = [], [], []
        self.qi = self.si = 0
        self.full_page = False
        self._cache: dict[tuple[int, int, bool], tuple[list[QPixmap], bool]] = {}
        self.edits: list[tuple[int, MarkEdit, float]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)
        top = QHBoxLayout()
        title = QLabel("تصحيح الامتحانات")
        title.setObjectName("pageTitle")
        top.addWidget(title)
        top.addStretch()
        top.addWidget(QLabel("الامتحان:"))
        self.exam_box = exam_combo()
        self.exam_box.setMinimumWidth(320)
        self.exam_box.currentIndexChanged.connect(lambda *_: self._load_exam())
        top.addWidget(self.exam_box)
        root.addLayout(top)
        self.info = QLabel()
        self.info.setObjectName("pageHint")
        self.info.setWordWrap(True)
        root.addWidget(self.info)
        # تنبيه واضح حين لا يمكن تصحيح الامتحان المختار بعد (بدل ترك بيانات الامتحان السابق ظاهرة)
        self.blocked = QFrame()
        self.blocked.setObjectName("card")
        blocked_row = QHBoxLayout(self.blocked)
        self.blocked_text = QLabel()
        self.blocked_text.setWordWrap(True)
        self.blocked_text.setStyleSheet("color: #b3261e; font-weight: bold; font-size: 15px;")
        blocked_row.addWidget(self.blocked_text, 1)
        self.blocked_button = QPushButton("فتح «استيراد الأوراق» لهذا الامتحان")
        self.blocked_button.setObjectName("primary")
        self.blocked_button.clicked.connect(lambda: self.import_requested.emit(self.exam_id))
        blocked_row.addWidget(self.blocked_button)
        self.blocked.hide()
        root.addWidget(self.blocked)

        body = QHBoxLayout()
        body.setSpacing(14)
        root.addLayout(body, 1)

        # --- لوحة التحكم ---
        panel = QFrame()
        panel.setObjectName("card")
        panel.setFixedWidth(350)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 0)
        # محتوى اللوحة داخل منطقة تمرير: على الشاشات القصيرة أو مع فروع كثيرة يظهر شريط تمرير
        # بدل أن تنضغط الخانات فوق بعضها.
        inner = QWidget()
        inner.setObjectName("panelInner")
        side = QVBoxLayout(inner)
        side.setContentsMargins(16, 14, 16, 14)
        side.setSpacing(8)
        self.panel_scroll = QScrollArea()
        self.panel_scroll.setWidgetResizable(True)
        self.panel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.panel_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.panel_scroll.setWidget(inner)
        outer.addWidget(self.panel_scroll)
        side.addWidget(QLabel("السؤال:"))
        self.question_box = QComboBox()
        self.question_box.currentIndexChanged.connect(self._question_changed)
        side.addWidget(self.question_box)
        self.question_bar = QProgressBar()
        side.addWidget(self.question_bar)
        self.student_name = QLabel()
        self.student_name.setObjectName("panelTitle")
        self.student_name.setWordWrap(True)
        side.addWidget(self.student_name)
        self.student_info = QLabel()
        self.student_info.setObjectName("pageHint")
        side.addWidget(self.student_info)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.hide()
        side.addWidget(self.status)
        self.marks_grid = QGridLayout()
        self.marks_grid.setVerticalSpacing(6)
        self.marks_grid.setColumnStretch(0, 1)
        side.addLayout(self.marks_grid)
        side.addStretch()
        # الأزرار ثابتة أسفل اللوحة خارج منطقة التمرير: ظاهرة دائماً مهما قصرت الشاشة
        bottom = QVBoxLayout()
        bottom.setContentsMargins(16, 6, 16, 12)
        bottom.setSpacing(6)
        outer.addLayout(bottom)
        self.approve_button = QPushButton("اعتماد والانتقال للتالي")
        self.approve_button.setToolTip("أو اضغط Enter في خانة الدرجة الأخيرة")
        self.approve_button.setObjectName("primary")
        self.approve_button.clicked.connect(self.approve_next)
        bottom.addWidget(self.approve_button)
        row = QHBoxLayout()
        self.prev_button = QPushButton("الطالب السابق")
        self.prev_button.clicked.connect(self.previous)
        self.skip_button = QPushButton("تخطٍّ")
        self.skip_button.setToolTip("ترك هذه الإجابة للعودة إليها لاحقاً")
        self.skip_button.clicked.connect(self.skip)
        row.addWidget(self.prev_button)
        row.addWidget(self.skip_button)
        bottom.addLayout(row)
        self.pending_button = QPushButton("قائمة غير المصحح")
        self.pending_button.clicked.connect(self.show_pending)
        bottom.addWidget(self.pending_button)
        self.total_bar = QProgressBar()
        self.total_bar.setToolTip("الإنجاز الكلي لكل الأسئلة")
        bottom.addWidget(self.total_bar)
        body.addWidget(panel)

        # --- الصورة ---
        viewer = QVBoxLayout()
        tools = QHBoxLayout()
        for text, slot in (("تكبير +", lambda: self.view.zoom(1.25)), ("تصغير −", lambda: self.view.zoom(0.8)),
                           ("ملاءمة", lambda: self.view.fit_width())):
            b = QPushButton(text)
            b.clicked.connect(slot)
            tools.addWidget(b)
        self.page_button = QPushButton("الصفحة كاملة")
        self.page_button.setCheckable(True)
        self.page_button.toggled.connect(self._toggle_page)
        tools.addWidget(self.page_button)
        tools.addStretch()
        viewer.addLayout(tools)
        # صف مستقل لأدوات الرسم على الإجابة: تُطبع لاحقاً في موضعها على ورقة الطالب
        tools = QHBoxLayout()
        drawing = QLabel("علامات على الإجابة:")
        drawing.setObjectName("pageHint")
        tools.addWidget(drawing)
        self.circle_tool = QPushButton("دائرة حول الخطأ")
        self.line_tool = QPushButton("خط تحت الخطأ")
        for button, kind in ((self.circle_tool, "circle"), (self.line_tool, "underline")):
            button.setCheckable(True)
            button.setToolTip("فعّلها ثم اسحب بالفأرة على صورة الإجابة؛ تُطبع مع الدرجات في الموضع نفسه")
            button.toggled.connect(lambda on, k=kind: self._tool_toggled(k, on))
            tools.addWidget(button)
        self.undo_tool = QPushButton("تراجع")
        self.undo_tool.setToolTip("حذف آخر دائرة أو خط رسمته على هذه الإجابة")
        self.undo_tool.clicked.connect(self._undo_annotation)
        tools.addWidget(self.undo_tool)
        tools.addStretch()
        viewer.addLayout(tools)
        # تنبيه الورقة غير المقوَّمة في سطر مستقل يلتف، حتى لا يوسّع النافذة خارج الشاشة
        self.image_note = QLabel()
        self.image_note.setStyleSheet("color: #b3392f;")
        self.image_note.setWordWrap(True)
        self.image_note.hide()
        viewer.addWidget(self.image_note)
        self.view = ZoomView()
        self.view.drawn.connect(self._on_drawn)
        viewer.addWidget(self.view, 1)
        body.addLayout(viewer, 1)
        self._set_enabled(False)

    # ---------- تحميل ----------
    def refresh(self) -> None:
        current = self.exam_box.currentData()
        self.exam_box.blockSignals(True)
        self.exam_box.clear()
        # كل الامتحانات المعتمدة تظهر، ومعها حالتها، حتى لا يختفي امتحان دون سبب واضح
        for e in self.store.list_exams():
            if not e.approved:
                continue
            summary = self.scans.summary(e.id)
            if not summary.total:
                state = "  — لم تُستورد أوراقه"
            elif not self.scans.is_confirmed(e.id):
                state = "  — بانتظار تأكيد الاستيراد"
            else:
                state = ""
            self.exam_box.addItem(f"{e.name} — {e.subject} ({e.grade_name} / {e.section_name}){state}", e.id)
        index = self.exam_box.findData(current)
        self.exam_box.setCurrentIndex(max(index, 0))
        self.exam_box.blockSignals(False)
        self._load_exam()

    def select_exam(self, exam_id: int) -> None:
        self.refresh()
        index = self.exam_box.findData(exam_id)
        if index >= 0:
            self.exam_box.setCurrentIndex(index)

    def _set_enabled(self, on: bool) -> None:
        for w in (self.question_box, self.approve_button, self.prev_button, self.skip_button, self.pending_button,
                  self.page_button):
            w.setEnabled(on)

    def _load_exam(self) -> None:
        self.exam_id = self.exam_box.currentData()
        self._cache.clear()
        self._clear_marks()
        self.view.show_pixmaps([])
        if self.exam_id is None:
            self.info.setText("لا توجد امتحانات معتمدة. اعتمد امتحاناً ثم استورد أوراقه الممسوحة.")
            self._set_enabled(False)
            return
        self.blocked.hide()
        try:
            self.grading.check_ready(self.exam_id)
        except AppError as exc:
            self._show_blocked(str(exc))
            return
        exam = self.store.get_exam(self.exam_id)
        self.questions = self.store.questions(self.exam_id)
        self.students = self.grading.students(self.exam_id)
        self.boxes = self.store.layout(self.exam_id)
        absent = self.grading.absent(self.exam_id)
        self.info.setText(
            f"{exam.grade_name} / شعبة {exam.section_name}   ·   الطلاب: {len(self.students) + len(absent)}"
            f"   ·   الحاضرون: {len(self.students)}   ·   الأوراق المستوردة: {self.scans.summary(self.exam_id).matched}"
            + (f"\nبلا أوراق (لا يُصحح لهم): {'، '.join(s.full_name for s in absent)}" if absent else "")
        )
        if not self.students:
            self._set_enabled(False)
            return
        self._set_enabled(True)
        self.question_box.blockSignals(True)
        self.question_box.clear()
        for i, q in enumerate(self.questions):
            self.question_box.addItem(f"{question_title(i)} ({format_marks(q.total)} درجة)", i)
        self.question_box.blockSignals(False)
        qi, si = self._saved_position()
        self.qi, self.si = qi, si
        self.question_box.blockSignals(True)
        self.question_box.setCurrentIndex(qi)
        self.question_box.blockSignals(False)
        self._show()

    def _show_blocked(self, reason: str) -> None:
        """يمسح كل ما يخص الامتحان السابق ويشرح لماذا لا يبدأ تصحيح هذا الامتحان."""
        exam = self.store.get_exam(self.exam_id)
        summary = self.scans.summary(self.exam_id)
        self.info.setText(f"{exam.grade_name} / شعبة {exam.section_name}   ·   الأوراق المستوردة: {summary.total}")
        lines = [reason]
        if not summary.total:
            lines = ["لم تُستورد أي ورقة ممسوحة لهذا الامتحان بعد. استورد أوراقه ثم أكّد اكتمال الاستيراد."]
        elif summary.unknown or summary.duplicate:
            lines.append(f"يوجد {summary.unknown} ورقة غير معروفة و{summary.duplicate} مكررة: "
                         "عيّن كل ورقة غير معروفة لطالبها أو احذفها، ثم اضغط «تأكيد اكتمال الاستيراد».")
        self.blocked_text.setText("\n".join(lines))
        self.blocked.show()
        self.students, self.questions = [], []
        self.question_box.blockSignals(True)
        self.question_box.clear()
        self.question_box.blockSignals(False)
        for label in (self.student_name, self.student_info, self.status):
            label.setText("")
        self._note("")
        for bar in (self.question_bar, self.total_bar):
            bar.setValue(0)
            bar.setFormat("")
        self._set_enabled(False)

    def _note(self, text: str) -> None:
        """تنبيه فوق الصورة؛ يختفي سطره حين يكون فارغاً."""
        self.image_note.setText(text)
        self.image_note.setVisible(bool(text))

    def _position_key(self) -> str:
        return f"grading_position_{self.exam_id}"

    def _saved_position(self) -> tuple[int, int]:
        try:
            qi, si = (int(x) for x in self.settings.get(self._position_key(), "0,0").split(","))
        except ValueError:
            qi, si = 0, 0
        qi = qi if 0 <= qi < len(self.questions) else 0
        si = si if 0 <= si < len(self.students) else 0
        return qi, si

    def _save_position(self) -> None:
        self.settings.set(self._position_key(), f"{self.qi},{self.si}")

    # ---------- العرض ----------
    def _clear_marks(self) -> None:
        while self.marks_grid.count():
            w = self.marks_grid.takeAt(0).widget()
            if w:
                w.hide()              # يُخفى فوراً؛ الحذف الفعلي يتم لاحقاً
                w.setParent(None)
                w.deleteLater()
        self.edits = []

    def _images(self, si: int, qi: int, full: bool) -> tuple[list[QPixmap], bool, list]:
        """(الصور، هل كلها مقصوصة بدقة، لكل صورة: (الصفحة، x، y بالمليمتر) أو None إن لم تكن مقوَّمة)."""
        key = (si, qi, full)
        if key not in self._cache:
            student = self.students[si]
            question = self.questions[qi]
            pixmaps, exact, meta = [], True, []
            if full:
                pages = sorted({r.page for r in crops.question_regions(self.boxes, question.id)})
                for page in pages:
                    scan = self.scans.matched_page(self.exam_id, student.student_id, page)
                    image = importer.read_image(scan.path) if scan else None
                    if image is not None:
                        pixmaps.append(to_pixmap(image))
                        meta.append((page, 0.0, 0.0) if scan.aligned else None)
                    exact = exact and scan is not None
            else:
                for region, image, ok in crops.question_images(self.scans, self.exam_id, student.student_id,
                                                               self.boxes, question.id):
                    if image is not None:
                        pixmaps.append(to_pixmap(image))
                        meta.append((region.page, region.x, region.y) if ok else None)
                    exact = exact and ok
            if len(self._cache) >= CACHE_SIZE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (pixmaps, exact, meta)
        return self._cache[key]

    def _show(self) -> None:
        if not self.students:
            return
        student = self.students[self.si]
        question = self.questions[self.qi]
        exam = self.store.get_exam(self.exam_id)
        self.student_name.setText(student.full_name)
        self.student_info.setText(
            f"الرقم: {format_student_code(student.student_id)}   ·   الطالب {self.si + 1} من {len(self.students)}")
        pixmaps, exact, meta = self._images(self.si, self.qi, self.full_page)
        self.view.show_pixmaps(pixmaps, meta)
        self._draw_annotations()
        if not pixmaps:
            self._note("لا توجد صفحة ممسوحة لهذا السؤال عند الطالب")
        elif not exact and not self.full_page:
            self._note("الورقة لم تُقوَّم بدقة؛ تُعرض كاملة")
        else:
            self._note("")

        self._clear_marks()
        saved = self.grading.student_marks(self.exam_id, student.student_id)
        single = len(question.parts) == 1
        for row, part in enumerate(question.parts):
            # علامة RLM في البداية تُبقي السطر من اليمين لليسار حتى لو بدأ بحرف لاتيني (A)
            label = QLabel("الدرجة المستحقة:" if single else
                           f"\u200fالفرع {part_letter(row, exam.label_style)}:")
            edit = MarkEdit()
            edit.setFixedHeight(36)       # ارتفاع ثابت مضغوط؛ اللوحة تتمرر بدل أن تتداخل الخانات
            edit.setStyleSheet(MARK_STYLE)
            edit.focused = lambda e=edit: self.panel_scroll.ensureWidgetVisible(e, 0, 40)
            edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            edit.setFixedWidth(80)
            mark = saved.get(part.id)
            if mark and mark.status == GRADED:
                edit.setText(format_marks(mark.value))
            edit.returnPressed.connect(self._enter_pressed)
            edit.textChanged.connect(lambda _t, e=edit, m=part.max_marks: self._validate_edit(e, m))
            self.marks_grid.addWidget(label, row, 0)
            self.marks_grid.addWidget(edit, row, 1)
            self.marks_grid.addWidget(QLabel(f"من {format_marks(part.max_marks)}"), row, 2)
            self.edits.append((part.id, edit, part.max_marks))
        # منطقة التمرير لا تعيد حساب الحد الأدنى للوحة عند تغيّر عدد الفروع؛ نفرضه صراحة
        inner = self.panel_scroll.widget()
        inner.layout().activate()
        inner.setMinimumHeight(inner.minimumSizeHint().height())
        states = [saved.get(p.id) for p in question.parts]
        if all(m and m.status == GRADED for m in states):
            self.status.setText("✓ مصحَّح — يمكنك تعديل الدرجة ثم الاعتماد")
            self.status.setStyleSheet("color: #2f8f83;")
        elif any(m and m.status == "skipped" for m in states):
            self.status.setText("متخطّى سابقاً")
            self.status.setStyleSheet("color: #b3392f;")
        else:
            self.status.setText("")
        self.status.setVisible(bool(self.status.text()))
        self._update_progress()
        self._save_position()
        if self.edits:
            self.edits[0][1].setFocus()
        QTimer.singleShot(30, self._prefetch)

    def _prefetch(self) -> None:
        if self.exam_id is not None and self.si + 1 < len(self.students):
            try:
                self._images(self.si + 1, self.qi, self.full_page)
            except Exception:
                pass

    def _update_progress(self) -> None:
        question = self.questions[self.qi]
        done, total = self.grading.question_progress(self.exam_id, question)
        self.question_bar.setMaximum(max(total, 1))
        self.question_bar.setValue(done)
        self.question_bar.setFormat(f"صُحّح لـ {done} من {total}")
        done, total = self.grading.overall_progress(self.exam_id)
        self.total_bar.setMaximum(max(total, 1))
        self.total_bar.setValue(done)
        self.total_bar.setFormat(f"%p%  ({done} من {total} درجة)")

    @staticmethod
    def _validate_edit(edit: QLineEdit, maximum: float) -> bool:
        value = parse_mark(edit.text())
        ok = edit.text().strip() == "" or (value is not None and 0 <= value <= maximum + 1e-9 and is_whole(value))
        edit.setStyleSheet(MARK_STYLE + ("" if ok else " border: 2px solid #b3392f;"))
        return ok

    # ---------- الأفعال ----------
    def _enter_pressed(self) -> None:
        """Enter في خانة غير الأخيرة ينقل للتالية، وفي الأخيرة يعتمد."""
        sender = self.sender()
        widgets = [e for _, e, _ in self.edits]
        if sender in widgets and widgets.index(sender) < len(widgets) - 1:
            widgets[widgets.index(sender) + 1].setFocus()
        else:
            self.approve_next()

    def approve_next(self) -> None:
        if self.exam_id is None or not self.students:
            return
        values = {}
        for part_id, edit, maximum in self.edits:
            value = parse_mark(edit.text())
            if value is None:
                edit.setFocus()
                dialogs.error(self, "أدخل درجة كل فرع رقماً، أو اضغط «تخطٍّ» لتأجيل هذه الإجابة.")
                return
            if value < 0 or value > maximum + 1e-9:
                edit.setFocus()
                dialogs.error(self, f"الدرجة يجب أن تكون بين 0 و {format_marks(maximum)}.")
                return
            if not is_whole(value):
                edit.setFocus()
                dialogs.error(self, "الدرجة يجب أن تكون عدداً صحيحاً بلا كسور (مثل 4 لا 4.5).")
                return
            values[part_id] = value
        try:
            self.grading.save(self.exam_id, self.students[self.si].student_id, values)
        except AppError as exc:
            dialogs.error(self, str(exc))
            return
        self._advance()

    def skip(self) -> None:
        if self.exam_id is None:
            return
        self.grading.skip(self.exam_id, self.students[self.si].student_id, [p for p, _, _ in self.edits])
        self._advance()

    def _advance(self) -> None:
        """ينتقل لأول طالب بعد الحالي لم يُصحح سؤاله؛ فإن رجعتَ لتعديل درجة سابقة تعود حيث كنت."""
        question = self.questions[self.qi]
        nxt = self.grading.next_pending(self.exam_id, question, self.si)
        if nxt is not None:
            if nxt <= self.si:
                dialogs.info(self, "وصلت إلى آخر طالب. ستنتقل إلى أول إجابة لم تُصحح في هذا السؤال.", title="تنبيه")
            self.si = nxt
            self._show()
            return
        self._show()
        title = question_title(self.qi)
        if self.qi + 1 < len(self.questions):
            if dialogs.confirm(self, f"اكتمل تصحيح {title} لجميع الطلاب.\nهل تنتقل إلى {question_title(self.qi + 1)}؟",
                               yes="الانتقال", no="البقاء"):
                self.question_box.setCurrentIndex(self.qi + 1)
        else:
            pending = self.grading.pending(self.exam_id)
            if pending:
                dialogs.info(self, f"اكتمل {title}، وبقيت {len(pending)} إجابة غير مصححة في أسئلة أخرى. "
                                   "افتح «قائمة غير المصحح».")
            else:
                dialogs.info(self, "اكتمل تصحيح جميع الأسئلة لجميع الطلاب. الدرجات محفوظة.")

    def previous(self) -> None:
        if self.si > 0:
            self.si -= 1
            self._show()

    def _question_changed(self, index: int) -> None:
        if index < 0 or self.exam_id is None:
            return
        self.qi = index
        nxt = self.grading.next_pending(self.exam_id, self.questions[index], len(self.students) - 1)
        self.si = nxt if nxt is not None else 0
        self._show()

    # ---------- علامات الرسم ----------
    def _annotations(self) -> AnnotationStore:
        return AnnotationStore(self.grading.conn)

    def _draw_annotations(self) -> None:
        if self.exam_id is None or not self.students:
            return
        self.view.draw_annotations(self._annotations().for_student(self.exam_id, self.students[self.si].student_id))

    def _tool_toggled(self, kind: str, on: bool) -> None:
        other = self.line_tool if kind == "circle" else self.circle_tool
        if on:
            other.blockSignals(True)
            other.setChecked(False)
            other.blockSignals(False)
            self.view.set_tool(kind)
            if not self.view.can_draw():
                self._note("هذه الورقة لم تُقوَّم عند المسح، فلا يمكن الرسم عليها بدقة")
        elif not other.isChecked():
            self.view.set_tool(None)

    def _on_drawn(self, kind: str, page: int, x1: float, y1: float, x2: float, y2: float) -> None:
        try:
            self._annotations().add(self.exam_id, self.students[self.si].student_id, page, kind, x1, y1, x2, y2)
        except AppError as exc:
            dialogs.error(self, str(exc))
        self._draw_annotations()

    def _undo_annotation(self) -> None:
        if self.exam_id is None or not self.students:
            return
        pages = {m[0] for _, m in self.view._items if m}
        self._annotations().undo_last(self.exam_id, self.students[self.si].student_id, pages or None)
        self._draw_annotations()

    def _toggle_page(self, on: bool) -> None:
        self.full_page = on
        self._show()

    def go_to(self, question_index: int, student_id: int) -> None:
        self.qi = question_index
        self.si = next(i for i, s in enumerate(self.students) if s.student_id == student_id)
        self.question_box.blockSignals(True)
        self.question_box.setCurrentIndex(question_index)
        self.question_box.blockSignals(False)
        self._show()

    def show_pending(self) -> None:
        items = self.grading.pending(self.exam_id)
        if not items:
            dialogs.info(self, "لا توجد إجابات غير مصححة.")
            return
        dialog = PendingDialog(self, items)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.choice():
            self.go_to(*dialog.choice())
