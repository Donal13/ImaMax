"""Side panel for adjustments and filters, with a live histogram.

The panel only collects settings: the viewer renders the preview, hands back
its histogram, and applies the finished edit.
"""

import os

from PIL import Image
from PyQt6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap, QPolygonF
from PyQt6.QtWidgets import (
    QCheckBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QListView, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSlider, QTabWidget,
    QVBoxLayout, QWidget,
)

from . import color
from .icons import icon
from .utils import pil_to_qpixmap

PANEL_WIDTH = 310
TILE = QSize(82, 56)        # filter thumbnails

# (section, [(key, label, tooltip)])
SECTIONS = [
    ("Light", [
        ("exposure", "Exposure", "Scale the light, as a longer or shorter exposure would"),
        ("brightness", "Brightness", "Lift or lower the midtones; black and white stay put"),
        ("contrast", "Contrast", "Spread tones apart, or pull them together"),
        ("highlights", "Highlights", "Bright areas only: lower to bring back detail in skies"),
        ("shadows", "Shadows", "Dark areas only: raise to open them up"),
    ]),
    ("Color", [
        ("temperature", "Temperature", "Cooler (bluer) or warmer (more orange)"),
        ("tint", "Tint", "Greener or more magenta"),
        ("vibrance", "Vibrance", "Strengthen dull colors more than vivid ones"),
        ("saturation", "Saturation", "Strengthen or fade all colors equally"),
    ]),
    ("Detail", [
        ("sharpness", "Sharpness", "Make edges crisper"),
        ("blur", "Blur", "Soften the whole image"),
    ]),
]


class HistogramView(QWidget):
    """How many pixels are dark (left) to bright (right), per color channel."""

    COLORS = (QColor(225, 70, 70), QColor(70, 190, 80), QColor(70, 120, 240))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(84)
        self.setToolTip("Histogram: dark tones on the left, bright on the right.\n"
                        "Piled up against an edge means detail there is lost.")
        self._curves = []

    def set_histogram(self, counts):
        """counts: 256 values each for red, green and blue, one after another."""
        channels = [counts[i * 256:(i + 1) * 256] for i in range(3)]
        # Pure black / white borders would dwarf everything else
        peak = max(max(c[1:255]) for c in channels) or max(max(c) for c in channels) or 1
        self._curves = [[min(1.0, n / peak) ** 0.5 for n in c] for c in channels]
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(24, 24, 24))
        p.drawRoundedRect(QRectF(self.rect()), 4, 4)
        r = QRectF(self.rect()).adjusted(5, 5, -5, -4)
        p.setPen(QColor(255, 255, 255, 22))
        for i in (1, 2, 3):
            x = r.left() + r.width() * i / 4
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
        p.setPen(Qt.PenStyle.NoPen)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        for curve, shade in zip(self._curves, self.COLORS):
            points = [QPointF(r.left() + r.width() * i / 255, r.bottom() - r.height() * v)
                      for i, v in enumerate(curve)]
            p.setBrush(shade)
            p.drawPolygon(QPolygonF([r.bottomLeft(), *points, r.bottomRight()]))
        p.end()


class FilterList(QListWidget):
    """Filters shown as small versions of the image."""

    filter_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thumb = None
        self._waiting = []      # items whose thumbnail hasn't been drawn yet
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setUniformItemSizes(True)
        self.setIconSize(TILE)
        self.setGridSize(QSize(TILE.width() + 7, TILE.height() + 26))
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.currentItemChanged.connect(lambda *_: self.filter_changed.emit())
        # Added .cube files can be slow to read: one per turn of the event loop
        self._timer = QTimer(self)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._draw_next)

    def set_image(self, image):
        """Use `image` (Pillow) for the thumbnails; None stops drawing them."""
        self._thumb = None
        if image is None:
            self._timer.stop()
            return
        dpr = self.devicePixelRatioF()
        w, h = round(TILE.width() * dpr), round(TILE.height() * dpr)
        scale = max(w / image.width, h / image.height)
        crop_w, crop_h = w / scale, h / scale
        x, y = (image.width - crop_w) / 2, (image.height - crop_h) / 2
        self._thumb = image.resize((w, h), Image.Resampling.BILINEAR,
                                   box=(x, y, x + crop_w, y + crop_h), reducing_gap=2.0)
        self.reload()

    def reload(self, select=None):
        """Rebuild the list, selecting filter `select` (default: keep the current one)."""
        select = select or self.current_filter()
        self.blockSignals(True)
        self.clear()
        self._waiting = []
        for filter_id, name in [(None, "Original"), *color.available_filters()]:
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, filter_id)
            item.setToolTip(name)
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.addItem(item)
            if color.is_user_filter(filter_id):
                item.setIcon(self._blank())
                self._waiting.append(item)
            else:
                self._draw(item)
        self.blockSignals(False)
        self.set_current_filter(select)
        if self._waiting:
            self._timer.start()

    def _blank(self):
        pm = QPixmap(TILE)
        pm.fill(QColor(60, 60, 60))
        return QIcon(pm)

    def _draw(self, item):
        filter_id = item.data(Qt.ItemDataRole.UserRole)
        try:
            image = self._thumb
            if filter_id:
                image = color.get_filter(filter_id).apply(image)
        except ValueError as e:
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            item.setToolTip(f"{item.text()} can't be used: {e}")
            return
        pm = pil_to_qpixmap(image)
        pm.setDevicePixelRatio(self.devicePixelRatioF())
        tile = QIcon(pm)
        tile.addPixmap(pm, QIcon.Mode.Selected)  # no blue wash over the selected thumbnail
        item.setIcon(tile)

    def _draw_next(self):
        if not self._waiting or self._thumb is None:
            self._timer.stop()
            return
        self._draw(self._waiting.pop(0))

    def current_filter(self):
        item = self.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def set_current_filter(self, filter_id):
        """Select a filter by id; returns False (selecting Original) if it's not in the list."""
        for i in range(self.count()):
            if self.item(i).data(Qt.ItemDataRole.UserRole) == filter_id:
                self.setCurrentRow(i)
                return True
        self.setCurrentRow(0)
        return False


def choose_cube_files(parent, settings):
    """Ask for .cube files and add them to the user's filters. Returns the new ids."""
    paths, _ = QFileDialog.getOpenFileNames(
        parent, "Add Filters", settings.value("color/last_dir") or settings.value("last_dir") or "",
        "Color filters (*.cube *.CUBE);;All Files (*)")
    if not paths:
        return []
    settings.setValue("color/last_dir", os.path.dirname(paths[0]))
    added, problems = [], []
    for path in paths:
        try:
            added.append(color.add_filter_file(path))
        except ValueError as e:
            problems.append(f"{os.path.basename(path)}: {e}")
    if problems:
        QMessageBox.warning(parent, "Add Filters",
                            "These files couldn't be added:\n\n" + "\n".join(problems[:10]))
    return added


class ColorPanel(QFrame):
    """Adjustments and filters for the image in the viewer."""

    changed = pyqtSignal()            # the edit is different: refresh the preview
    apply_requested = pyqtSignal()
    cancel_requested = pyqtSignal()

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self._settings = settings
        self._image = None            # preview-sized Pillow image
        self._longest = 0             # longest side of the full image, in pixels
        self._last = {}
        self._loading = False
        self.setObjectName("ColorPanel")
        self.setFixedWidth(PANEL_WIDTH)
        self.setStyleSheet(
            "#ColorPanel { border-left: 1px solid #1c1c1c; }"
            "QPushButton#ColorApply { background: #3d6fb8; color: white; border: 1px solid #4b82d0;"
            " border-radius: 3px; padding: 5px 18px; font-weight: bold; }"
            "QPushButton#ColorApply:hover { background: #4a80cc; }"
            "QPushButton#ColorApply:disabled { background: #3a3a3a; color: #7a7a7a; border-color: #454545; }")

        col = QVBoxLayout(self)
        col.setContentsMargins(10, 10, 10, 10)
        col.setSpacing(8)
        self._histogram = HistogramView()
        col.addWidget(self._histogram)

        self._tabs = QTabWidget()
        self._tabs.setDocumentMode(True)
        self._tabs.tabBar().setDrawBase(False)
        self._tabs.addTab(self._create_sliders(), "Adjust")
        self._tabs.addTab(self._create_filters(), "Filters")
        col.addWidget(self._tabs, 1)

        row = QHBoxLayout()
        self._preview = QCheckBox("Preview")
        self._preview.setToolTip("Untick to compare with the original")
        self._preview.toggled.connect(self._emit_changed)
        row.addWidget(self._preview)
        row.addStretch()
        self._last_btn = self._button("Last Used", "Load the settings you applied last", self._on_last)
        row.addWidget(self._last_btn)
        self._reset_btn = self._button("Reset", "Set every slider to zero and remove the filter",
                                       lambda: self.set_edit({}))
        row.addWidget(self._reset_btn)
        col.addLayout(row)

        row = QHBoxLayout()
        self._apply_btn = self._button("Apply", "Change the image (Enter)", self.apply_requested)
        self._apply_btn.setObjectName("ColorApply")
        row.addWidget(self._apply_btn, 1)
        row.addWidget(self._button("Cancel", "Leave the image as it is (Esc)", self.cancel_requested))
        col.addLayout(row)

    @staticmethod
    def _button(text, tip, slot):
        b = QPushButton(text)
        b.setToolTip(tip)
        b.clicked.connect(slot)
        return b

    # ── Tabs ─────────────────────────────────────────────────────────

    def _create_sliders(self):
        self._sliders, self._labels = {}, {}
        page = QWidget()
        grid = QGridLayout(page)
        grid.setContentsMargins(0, 8, 6, 0)
        grid.setVerticalSpacing(5)
        grid.setColumnStretch(1, 1)

        auto = self._button("Auto", "Set the sliders for fuller tones and more natural colors — "
                                    "then fine-tune them", self._on_auto)
        grid.addWidget(auto, 0, 0, 1, 3)
        r = 1
        for title, rows in SECTIONS:
            heading = QLabel(title)
            heading.setStyleSheet("color: #aaa; font-weight: bold; padding-top: 5px;")
            grid.addWidget(heading, r, 0, 1, 3)
            r += 1
            for key, text, tip in rows:
                slider = QSlider(Qt.Orientation.Horizontal)
                slider.setRange(0 if key in ("sharpness", "blur") else -100, 100)
                slider.setPageStep(10)
                slider.setToolTip(f"{tip}.\nDouble-click to reset.")
                slider.installEventFilter(self)
                slider.valueChanged.connect(self._emit_changed)
                value = QLabel()
                value.setMinimumWidth(value.fontMetrics().horizontalAdvance("000.0 px"))
                value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                name = QLabel(text)
                name.setToolTip(slider.toolTip())
                for c, w in enumerate((name, slider, value)):
                    grid.addWidget(w, r, c)
                self._sliders[key], self._labels[key] = slider, value
                r += 1
        grid.setRowStretch(r, 1)

        scroll = QScrollArea()
        scroll.setWidget(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return scroll

    def _create_filters(self):
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 8, 0, 0)
        self._filters = FilterList()
        self._filters.filter_changed.connect(self._emit_changed)
        col.addWidget(self._filters, 1)

        row = QHBoxLayout()
        self._strength_name = QLabel("Strength")
        row.addWidget(self._strength_name)
        self._strength = QSlider(Qt.Orientation.Horizontal)
        self._strength.setRange(0, 100)
        self._strength.setPageStep(10)
        self._strength.setToolTip("How much of the filter to mix in.\nDouble-click for 100%.")
        self._strength.installEventFilter(self)
        self._strength.valueChanged.connect(self._emit_changed)
        row.addWidget(self._strength)
        self._strength_label = QLabel()
        self._strength_label.setMinimumWidth(self._strength_label.fontMetrics().horizontalAdvance("100%"))
        self._strength_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._strength_label)
        col.addLayout(row)

        row = QHBoxLayout()
        add = self._button("Add .cube Files…", "Add filters in the standard .cube format", self._on_add)
        add.setIcon(icon("open"))
        add.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row.addWidget(add)
        self._remove_btn = self._button("Remove", "Remove the selected filter (only ones you added)",
                                        self._on_remove)
        row.addWidget(self._remove_btn)
        col.addLayout(row)
        return page

    # ── Driven by the viewer ─────────────────────────────────────────

    def start(self, image, longest, tab, last):
        """Begin a new edit. image: preview-sized Pillow image; longest: longest side
        of the full image; last: the previous edit, for the Last Used button."""
        self._image, self._longest, self._last = image, longest, last
        self._last_btn.setEnabled(bool(last))
        self._loading = True
        self._preview.setChecked(True)
        self._filters.set_image(image)
        self._loading = False
        self.set_edit({})
        self.show_tab(tab)

    def finish(self):
        self._image = None
        self._filters.set_image(None)

    def show_tab(self, tab):
        self._tabs.setCurrentIndex(1 if tab == "filters" else 0)
        (self._filters if tab == "filters" else self._sliders["exposure"]).setFocus()

    def edit(self):
        """The settings as a color edit (see color.py); {} if nothing would change."""
        return color.clean_edit({
            "adjust": {k: s.value() for k, s in self._sliders.items()},
            "filter": self._filters.current_filter(), "strength": self._strength.value()})

    def set_edit(self, edit):
        self._loading = True
        adjust = edit.get("adjust", {})
        for key, slider in self._sliders.items():
            slider.setValue(adjust.get(key, 0))
        self._filters.set_current_filter(edit.get("filter"))
        self._strength.setValue(edit.get("strength", 100))
        self._loading = False
        self._emit_changed()

    def is_previewing(self):
        return self._preview.isChecked()

    def set_histogram(self, counts):
        self._histogram.set_histogram(counts)

    # ── Internal ─────────────────────────────────────────────────────

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.MouseButtonDblClick and isinstance(obj, QSlider):
            obj.setValue(100 if obj is self._strength else 0)
            return True
        if event.type() == QEvent.Type.Wheel and isinstance(obj, QSlider) and not obj.hasFocus():
            event.ignore()  # scroll the panel rather than nudge a slider in passing
            return True
        return super().eventFilter(obj, event)

    def _emit_changed(self, *_args):
        if self._loading:
            return
        for key, label in self._labels.items():
            value = self._sliders[key].value()
            if key == "blur":
                label.setText(f"{color.blur_radius(value, self._longest):.1f} px")
            elif key == "sharpness":
                label.setText(str(value))
            else:
                label.setText(f"{value:+d}" if value else "0")
        filter_id = self._filters.current_filter()
        for w in (self._strength_name, self._strength, self._strength_label):
            w.setEnabled(filter_id is not None)
        self._strength_label.setText(f"{self._strength.value()}%")
        self._remove_btn.setEnabled(color.is_user_filter(filter_id))
        dirty = bool(self.edit())
        self._apply_btn.setEnabled(dirty)
        self._reset_btn.setEnabled(dirty)
        self.changed.emit()

    def _on_auto(self):
        if self._image is not None:
            edit = self.edit()
            detail = {k: v for k, v in edit.get("adjust", {}).items() if k in ("sharpness", "blur")}
            edit["adjust"] = {**color.auto_adjustments(self._image), **detail}
            self.set_edit(edit)

    def _on_last(self):
        self.set_edit(self._last)

    def _on_add(self):
        added = choose_cube_files(self, self._settings)
        if added:
            self._filters.reload(select=added[-1])

    def _on_remove(self):
        filter_id = self._filters.current_filter()
        if not color.is_user_filter(filter_id):
            return
        name = os.path.splitext(filter_id)[0]
        if QMessageBox.question(self, "Remove Filter", f"Remove {name} from your filters?") \
                != QMessageBox.StandardButton.Yes:
            return
        try:
            color.remove_filter(filter_id)
        except OSError as e:
            QMessageBox.warning(self, "Remove Filter", f"{name} couldn't be removed.\n\n{e}")
        self._filters.set_current_filter(None)
        self._filters.reload()
