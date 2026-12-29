"""Main ImaMax window."""

import html
import json
import os
import shutil
from pathlib import Path

from PyQt6.QtCore import QEvent, QFile, QPoint, QPointF, QRect, QSettings, QSize, Qt, QTimer, QUrl
from PyQt6.QtGui import (
    QAction, QColor, QCursor, QDesktopServices, QGuiApplication, QKeySequence,
    QMouseEvent, QMovie, QTransform,
)
from PyQt6.QtWidgets import (
    QAbstractSpinBox, QApplication, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
    QMainWindow, QMenu, QMessageBox, QScrollArea, QSizePolicy, QStatusBar,
    QToolBar, QVBoxLayout, QWidget,
)

from . import __version__
from .canvas import ImageCanvas
from .color import apply_edit, blur_radius, clean_edit
from .dialogs import (
    PasteDialog, ResizeDialog, ShortcutsDialog, action_label, ask_save_path, shortcut_text,
)
from .icons import icon
from .utils import (
    LOSSY_FORMATS, MAX_ZOOM, MIN_ZOOM, OPEN_FILTER, SUPPORTED_FORMATS, can_save,
    clipboard_pixmap, compose_side_by_side, load_image, natural_key, pil_to_qpixmap,
    qpixmap_to_pil, resize_pixmap, save_image, step_zoom,
)
from .widgets import CropBar, ZoomControl, busy_cursor

UNDO_LIMIT = 30
UNDO_MEMORY = 1024 ** 3  # bytes of pixels kept for undo: big photos fill memory fast
MAX_RECENT_FILES = 10
PREVIEW_MAX_DIM = 1600  # the color preview works on a downscaled copy
VIEW_BG = QColor(43, 43, 43)
FULLSCREEN_BG = QColor(0, 0, 0)
AUTOSCROLL_MAX = 40     # px per tick when dragging a crop past the view edge

# Enabled only when an image is loaded
IMAGE_ACTIONS = (
    "save", "save_as", "properties", "copy", "zoom_in", "zoom_out", "zoom_fit",
    "zoom_100", "crop", "resize_img", "rot_ccw", "rot_cw", "flip_h", "flip_v",
    "adjust", "filters", "grayscale", "add_to_wallpaper",
)
# Disabled while cropping: they would change the image under the selection
# (and the arrow / Space / Home / End keys are needed by the crop tool)
CROP_BLOCKED = (
    "prev", "next", "first", "last", "undo", "redo", "paste_replace", "paste_side",
    "rot_ccw", "rot_cw", "flip_h", "flip_v", "adjust", "filters", "repeat_color", "grayscale",
    "resize_img", "delete_file",
)
# Disabled while the color panel is open: they would act on the image without
# the changes being previewed. Adjustments and Filters switch tabs instead.
COLOR_BLOCKED = tuple(k for k in CROP_BLOCKED if k not in ("adjust", "filters")) + (
    "crop", "save", "save_as", "copy", "add_to_wallpaper")

EXTRA_SHORTCUTS = [
    ("Crop tool", [
        ("Resize the selection", "Drag an edge or corner"),
        ("Move the selection", "Drag inside it"),
        ("Keep proportions (square when drawing)", "Shift + drag"),
        ("Nudge the selection", "Arrow keys (Shift: 10 px)"),
        ("Swap portrait / landscape", "X"),
        ("Reset to the whole image", "Ctrl+A"),
        ("Pan the view", "Space + drag, middle drag"),
        ("Crop", "Enter, double-click inside"),
        ("Cancel", "Esc"),
    ]),
    ("Adjustments and filters", [
        ("Reset a slider", "Double-click it"),
        ("Apply", "Enter"),
        ("Cancel", "Esc"),
    ]),
    ("Wallpaper Maker", [
        ("Select a neighboring cell", "Arrow keys"),
        ("Paste the clipboard beside the cell", "Ctrl+Shift+arrow"),
        ("Reposition / zoom an image", "Drag, mouse wheel"),
        ("Swap images, or dock one beside another", "Ctrl+drag onto a cell (center / edge)"),
        ("Resize cells", "Drag the gap between them"),
        ("Fit / fill, rotate, reset the image", "F, R, 0"),
        ("Remove the cell", "Delete"),
        ("Add images, paste, undo", "Ctrl+O, Ctrl+V, Ctrl+Z"),
    ]),
    ("Mouse", [
        ("Zoom at the cursor", "Ctrl + wheel"),
        ("Pan (when zoomed in)", "Drag, middle drag"),
        ("Toggle fit / 100%", "Double-click"),
        ("Previous / next image", "Mouse back / forward buttons"),
        ("More actions", "Right-click"),
        ("Open an image", "Drop a file or folder, or double-click the empty window"),
    ]),
]


class ImageViewer(QMainWindow):
    """Main image viewer window."""

    def __init__(self, filepath=None):
        super().__init__()
        self.setMinimumSize(800, 600)
        self.setAcceptDrops(True)

        self._settings = QSettings("ImaMax", "ImaMax")
        self._current_file = None
        self._file_size = None
        self._is_animation = False  # the file on disk has more than one frame
        self._pixmap = None       # full-resolution image (first frame if animated)
        self._movie = None        # QMovie when displaying an animation
        self._zoom_factor = 1.0
        self._fit_mode = True
        self._saved_key = None    # cacheKey of the pixmap as last loaded/saved
        self._dir_files = []
        self._dir_index = -1
        self._undo_stack = []     # [(pixmap, file, file is an animation)]
        self._redo_stack = []
        self._crop_mode = False
        self._color_panel = None   # adjustments and filters, created on first use
        self._color_source = None  # preview-sized Pillow image while the panel is open
        self._color_part = (None, None)  # (key, Pillow image) of the part in view
        self._wheel_accum = 0
        self._forwarding_mouse = False
        self._chrome_state = None  # bar visibility saved while full screen
        self._maker = None         # Wallpaper Maker window, created on first use

        self._autoscroll = QTimer(self)
        self._autoscroll.setInterval(30)
        self._autoscroll.timeout.connect(self._on_autoscroll)
        self._color_timer = QTimer(self)  # keeps up with a slider without queueing renders
        self._color_timer.setSingleShot(True)
        self._color_timer.setInterval(15)
        self._color_timer.timeout.connect(self._update_color_preview)

        self._create_actions()
        self._setup_ui()
        self._create_toolbar()
        self._create_menus()
        self._restore_view_settings()
        self._update_actions()
        self._update_title()
        self._update_status()

        geometry = self._settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        else:
            self.resize(1200, 800)

        if filepath:
            self.open_path(filepath)

    # ── UI Setup ─────────────────────────────────────────────────────

    def _setup_ui(self):
        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)

        self._crop_bar = CropBar()
        self._crop_bar.setVisible(False)
        central_layout.addWidget(self._crop_bar)

        # The canvas is sized manually so zooming past the viewport
        # produces scrollbars instead of clipping.
        self._scroll_area = QScrollArea()
        self._scroll_area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scroll_area.setWidgetResizable(False)
        self._scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        self._scroll_area.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._scroll_area.customContextMenuRequested.connect(self._show_context_menu)
        self._scroll_area.installEventFilter(self)
        self._scroll_area.viewport().installEventFilter(self)

        self._canvas = ImageCanvas()
        self._canvas.set_placeholder(
            "Open an image", "Double-click or press Ctrl+O, drop a file or folder here, "
                             "or paste with Ctrl+V  ·  F1 lists every shortcut")
        self._canvas.crop_changed.connect(self._on_crop_selection_changed)
        self._canvas.crop_drag_active.connect(self._on_crop_drag_active)
        self._canvas.crop_apply_requested.connect(self._on_crop_apply)
        self._canvas.hover_changed.connect(self._on_hover)
        self._canvas.pan_delta.connect(self._on_pan)
        self._canvas.double_clicked.connect(self._on_double_click)
        self._scroll_area.setWidget(self._canvas)
        for bar in (self._scroll_area.horizontalScrollBar(), self._scroll_area.verticalScrollBar()):
            bar.valueChanged.connect(self._queue_color_preview)
        self._set_view_background(VIEW_BG)
        self._view_row = QHBoxLayout()  # the color panel joins on the right
        self._view_row.setSpacing(0)
        self._view_row.addWidget(self._scroll_area, 1)
        central_layout.addLayout(self._view_row)
        self.setCentralWidget(central)

        bar = self._crop_bar
        bar.ratio_changed.connect(self._canvas.set_crop_ratio)
        bar.swap_requested.connect(self._canvas.swap_crop)
        bar.field_edited.connect(self._canvas.set_crop_field)
        bar.reset_requested.connect(self._canvas.reset_crop)
        bar.apply_requested.connect(self._on_crop_apply)
        bar.cancel_requested.connect(self._on_crop_cancel)

        self._status_bar = QStatusBar()
        self.setStatusBar(self._status_bar)
        self._pos_label = QLabel()
        self._pos_label.setMinimumWidth(90)
        self._pos_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._pos_label.setToolTip("Pixel under the cursor")
        self._pos_label.setStyleSheet("color: #999;")
        self._status_bar.addPermanentWidget(self._pos_label)
        self._info_label = QLabel("No image loaded")
        self._status_bar.addPermanentWidget(self._info_label)
        self._zoom_control = ZoomControl(self._actions)
        self._zoom_control.zoom_requested.connect(self._apply_zoom)
        self._zoom_control.finished.connect(self._on_zoom_edit_finished)
        self._status_bar.addPermanentWidget(self._zoom_control)

    def _set_view_background(self, color):
        self._scroll_area.setStyleSheet(f"QScrollArea {{ background-color: {color.name()}; }}")
        self._canvas.set_background(color)

    def _create_actions(self):
        self._actions = {}

        def act(name, text, shortcut=None, slot=None, tip=None, icon_name=None,
                checkable=False, icon_text=None):
            a = QAction(text, self)
            if icon_name:
                a.setIcon(icon(icon_name))
            if icon_text:
                a.setIconText(icon_text)
            a.setCheckable(checkable)
            if shortcut:
                keys = shortcut if isinstance(shortcut, (list, tuple)) else [shortcut]
                a.setShortcuts([QKeySequence(k) for k in keys])
            if slot:
                a.triggered.connect(slot)
            if tip:
                a.setStatusTip(tip)
            label = action_label(a)
            keys_text = a.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
            a.setToolTip(f"{label} ({keys_text})" if keys_text else label)
            # Registering on the window keeps shortcuts alive when the menu
            # bar and toolbar are hidden (full screen)
            self.addAction(a)
            self._actions[name] = a
            return a

        # File
        act("open", "&Open…", "Ctrl+O", self._on_open, "Open an image file", "open")
        act("save", "&Save", "Ctrl+S", self._on_save, "Save the image", "save")
        act("save_as", "Save &As…", "Ctrl+Shift+S", self._on_save_as, "Save under a new name or format")
        act("open_folder", "Open Containing &Folder", None, self._on_open_folder,
            "Show the image's folder in the file manager", "folder")
        act("properties", "P&roperties…", ["Alt+Return", "I"], self._on_info,
            "Dimensions, file size and camera details", "info")
        act("delete_file", "Move to &Trash", "Delete", self._on_delete, "Move the file to the trash", "trash")
        act("quit", "&Quit", "Ctrl+Q", self.close, icon_name="quit")

        # Edit
        act("undo", "&Undo", "Ctrl+Z", self._on_undo, icon_name="undo")
        act("redo", "&Redo", ["Ctrl+Shift+Z", "Ctrl+Y"], self._on_redo, icon_name="redo")
        act("copy", "&Copy", "Ctrl+C", self._on_copy,
            "Copy the image (or the crop selection) to the clipboard", "copy")
        act("paste_replace", "&Paste", "Ctrl+V", self._on_paste_replace,
            "Replace the image with the clipboard image", "paste")
        act("paste_side", "Paste to &Side…", "Ctrl+Shift+V", self._on_paste_side,
            "Attach the clipboard image to a side of this image", "paste_side")

        # View
        act("zoom_in", "Zoom &In", ["Ctrl++", "Ctrl+=", "+"], self._on_zoom_in, icon_name="zoom_in")
        act("zoom_out", "Zoom &Out", ["Ctrl+-", "-"], self._on_zoom_out, icon_name="zoom_out")
        act("zoom_100", "&Actual Size", "Ctrl+1", self._on_zoom_100, "Show at 100% (one image pixel per screen pixel)",
            "zoom_100", icon_text="100%")
        act("zoom_fit", "&Fit to Window", "Ctrl+0", self._on_zoom_fit, "Show the whole image",
            "zoom_fit", checkable=True, icon_text="Fit")
        act("enlarge_small", "&Enlarge Small Images to Fit", None, self._on_enlarge_toggled,
            "Let Fit to Window zoom past 100% for images smaller than the window", checkable=True)
        act("fullscreen", "F&ull Screen", ["F11", "Ctrl+Shift+F"], self._on_fullscreen,
            "Show only the image", "fullscreen", checkable=True)
        act("show_statusbar", "Show Status &Bar", None, self._on_statusbar_toggled, checkable=True)

        # Image
        act("crop", "&Crop", "C", self._on_crop_toggle, "Select an area to keep", "crop", checkable=True)
        act("resize_img", "Re&size…", "Ctrl+Alt+I", self._on_resize, "Change the pixel dimensions", "resize")
        act("rot_ccw", "Rotate &Left", ["Ctrl+L", "Ctrl+Shift+R"], self._on_rotate_ccw,
            "Rotate 90° counter-clockwise", "rotate_left")
        act("rot_cw", "Rotate &Right", "Ctrl+R", self._on_rotate_cw, "Rotate 90° clockwise", "rotate_right")
        act("flip_h", "Flip &Horizontal", "H", self._on_flip_h, "Mirror left to right", "flip_h")
        act("flip_v", "Flip &Vertical", "V", self._on_flip_v, "Mirror top to bottom", "flip_v")
        act("adjust", "&Adjustments…", "A", lambda: self._open_color_panel("adjust"),
            "Exposure, contrast, highlights, shadows, temperature, vibrance, sharpness…", "adjust")
        act("filters", "Fi&lters…", "F", lambda: self._open_color_panel("filters"),
            "Give the image a ready-made look, or use .cube files", "filters")
        act("repeat_color", "Rep&eat Last Adjustments", "Shift+A", self._on_repeat_color,
            "Apply the last adjustments and filter to this image", "repeat")
        act("grayscale", "&Grayscale", None, self._on_grayscale, "Remove all color", "grayscale")

        # Go
        act("prev", "&Previous Image", ["Left", "Backspace"], self._on_prev, "Previous image in the folder", "prev")
        act("next", "&Next Image", ["Right", "Space"], self._on_next, "Next image in the folder", "next")
        act("first", "&First Image", "Home", self._on_first, "First image in the folder", "first")
        act("last", "&Last Image", "End", self._on_last, "Last image in the folder", "last")

        # Tools
        act("wallpaper", "&Wallpaper Maker…", "Ctrl+Shift+M", self._on_wallpaper_maker,
            "Design a wallpaper from several images", "wallpaper", icon_text="Wallpaper")
        act("add_to_wallpaper", "&Add to Wallpaper", "W", self._on_add_to_wallpaper,
            "Add this image (or the crop selection) to the Wallpaper Maker", "add_to_wallpaper")

        # Help
        act("shortcuts", "&Keyboard Shortcuts", "F1", self._on_shortcuts, icon_name="keyboard")
        act("about", "&About ImaMax", None, self._on_about, icon_name="info")
        act("about_qt", "About &Qt", None, QApplication.aboutQt)

    def _create_toolbar(self):
        tb = QToolBar("Main Toolbar")
        tb.setObjectName("MainToolbar")
        tb.setMovable(False)
        tb.setIconSize(QSize(20, 20))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.addToolBar(tb)

        groups = (("open", "save"), ("undo", "redo"), ("prev", "next"),
                  ("rot_ccw", "rot_cw"), ("crop", "resize_img", "adjust", "filters"),
                  ("copy", "paste_side", "wallpaper"))
        for i, group in enumerate(groups):
            if i:
                tb.addSeparator()
            for k in group:
                tb.addAction(self._actions[k])
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb.addWidget(spacer)
        for k in ("properties", "delete_file", "fullscreen"):
            tb.addAction(self._actions[k])

        # The signature features get text labels so they're easy to find
        for k in ("paste_side", "wallpaper"):
            tb.widgetForAction(self._actions[k]).setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle = tb.toggleViewAction()
        toggle.setText("Show &Toolbar")
        toggle.toggled.connect(self._on_toolbar_toggled)
        self._actions["show_toolbar"] = toggle
        self._toolbar = tb

    def _create_menus(self):
        mb = self.menuBar()
        self._menus = []

        def menu(title, keys):
            m = mb.addMenu(title)
            for k in keys:
                if k is None:
                    m.addSeparator()
                elif k == "recent":
                    self._recent_menu = m.addMenu("Open &Recent")
                    self._rebuild_recent_menu()
                else:
                    m.addAction(self._actions[k])
            self._menus.append(m)

        menu("&File", ["open", "recent", None, "save", "save_as", None,
                       "open_folder", "properties", None, "delete_file", None, "quit"])
        menu("&Edit", ["undo", "redo", None, "copy", "paste_replace", "paste_side"])
        menu("&View", ["zoom_in", "zoom_out", "zoom_100", "zoom_fit", None, "enlarge_small", None,
                       "fullscreen", None, "show_toolbar", "show_statusbar"])
        menu("&Image", ["crop", "resize_img", None, "rot_ccw", "rot_cw", "flip_h", "flip_v", None,
                        "adjust", "filters", "repeat_color", "grayscale"])
        menu("&Go", ["prev", "next", None, "first", "last"])
        menu("&Tools", ["wallpaper", "add_to_wallpaper"])
        menu("&Help", ["shortcuts", None, "about", "about_qt"])

    def _restore_view_settings(self):
        s = self._settings
        self._toolbar.setVisible(s.value("view/toolbar", True, type=bool))
        status_on = s.value("view/statusbar", True, type=bool)
        self._status_bar.setVisible(status_on)
        self._actions["show_statusbar"].setChecked(status_on)
        self._actions["enlarge_small"].setChecked(s.value("view/enlarge_small", False, type=bool))

    def _update_actions(self):
        has_img = self._pixmap is not None
        for k in IMAGE_ACTIONS:
            self._actions[k].setEnabled(has_img)
        for k in ("open_folder", "delete_file"):
            self._actions[k].setEnabled(self._current_file is not None)
        self._actions["paste_replace"].setEnabled(True)
        self._actions["paste_side"].setEnabled(True)
        self._actions["undo"].setEnabled(bool(self._undo_stack))
        self._actions["redo"].setEnabled(bool(self._redo_stack))
        has_nav = len(self._dir_files) > 1
        for k in ("prev", "next", "first", "last"):
            self._actions[k].setEnabled(has_nav)
        self._actions["repeat_color"].setEnabled(has_img and bool(self._last_color_edit()))
        blocked = CROP_BLOCKED if self._crop_mode else COLOR_BLOCKED if self._color_source else ()
        for k in blocked:
            self._actions[k].setEnabled(False)
        self._actions["crop"].setChecked(self._crop_mode)
        self._actions["zoom_fit"].setChecked(has_img and self._fit_mode)
        self._zoom_control.setEnabled(has_img)

    def _update_title(self):
        if self._pixmap is None:
            self.setWindowTitle("ImaMax")
            self.setWindowModified(False)
            return
        name = os.path.basename(self._current_file) if self._current_file else "Untitled"
        self.setWindowTitle(f"{name}[*] — ImaMax")
        self.setWindowModified(self._is_modified())

    def _is_modified(self):
        """Unsaved changes? Undoing back to the saved image counts as clean."""
        return self._pixmap is not None and self._pixmap.cacheKey() != self._saved_key

    def _update_status(self):
        if self._pixmap is None:
            self._info_label.setText("No image loaded")
            self._zoom_control.set_zoom(None)
            return
        parts = []
        if self._current_file and self._dir_files:
            parts.append(f"{self._dir_index + 1} / {len(self._dir_files)}")
        parts.append(f"{self._pixmap.width()} × {self._pixmap.height()} px")
        if self._file_size is not None and not self._is_modified():
            size = self._file_size
            parts.append(f"{size / 1048576:.1f} MB" if size >= 1048576 else f"{size / 1024:.0f} KB")
        self._info_label.setText("    ".join(parts))
        self._zoom_control.set_zoom(self._zoom_factor)

    # ── Recent files ─────────────────────────────────────────────────

    def _recent_files(self):
        files = self._settings.value("recent_files", []) or []
        if isinstance(files, str):
            files = [files]
        return list(files)

    def _add_recent(self, filepath):
        files = self._recent_files()
        if filepath in files:
            files.remove(filepath)
        files.insert(0, filepath)
        self._settings.setValue("recent_files", files[:MAX_RECENT_FILES])
        self._rebuild_recent_menu()

    def _rebuild_recent_menu(self):
        self._recent_menu.clear()
        self._recent_menu.setToolTipsVisible(True)
        files = [f for f in self._recent_files() if os.path.isfile(f)]
        for f in files:
            action = QAction(os.path.basename(f).replace("&", "&&"), self._recent_menu)
            action.setStatusTip(f)
            action.setToolTip(f)
            action.triggered.connect(lambda checked, p=f: self.open_file(p))
            self._recent_menu.addAction(action)
        self._recent_menu.setEnabled(bool(files))
        if files:
            self._recent_menu.addSeparator()
            clear = QAction("Clear Recent", self._recent_menu)
            clear.triggered.connect(self._clear_recent)
            self._recent_menu.addAction(clear)

    def _clear_recent(self):
        self._settings.setValue("recent_files", [])
        self._rebuild_recent_menu()

    # ── File Operations ──────────────────────────────────────────────

    def open_path(self, path):
        """Open a file, or the first image in a folder (command line, drops)."""
        path = os.path.abspath(path)
        if os.path.isdir(path):
            files = self._images_in(path)
            if not files:
                QMessageBox.information(self, "Open Folder", f"There are no images in\n{path}")
                return
            if self._confirm_discard():
                previous = self._dir_files, self._dir_index
                self._dir_files, self._dir_index = files, -1
                if not self._go_to_index(0, 1, confirm=False):
                    self._dir_files, self._dir_index = previous
        elif not os.path.exists(path):
            QMessageBox.warning(self, "Open Image", f"This file doesn't exist:\n{path}")
        else:
            self.open_file(path)

    def open_file(self, filepath, confirm=True, quiet=False):
        """Show an image file. Returns False if it was cancelled or can't be read."""
        if confirm and not self._confirm_discard():
            return False
        filepath = os.path.abspath(filepath)
        pixmap, is_animated = load_image(filepath)
        if pixmap.isNull():
            if not quiet:
                QMessageBox.warning(self, "Open Image",
                                    "This file couldn't be opened. It may be damaged, or not a "
                                    f"supported image type.\n\n{filepath}")
            return False
        self._current_file = filepath
        self._is_animation = is_animated
        try:
            self._file_size = os.path.getsize(filepath)
        except OSError:
            self._file_size = None
        self._set_image(pixmap, clear_undo=True)
        if is_animated:
            movie = QMovie(filepath)
            if movie.isValid():
                self._movie = movie
                movie.frameChanged.connect(self._on_movie_frame)
                movie.start()
        self._scan_directory(filepath)
        self._add_recent(filepath)
        self._settings.setValue("last_dir", os.path.dirname(filepath))
        self._update_title()
        self._update_status()
        return True

    @staticmethod
    def _images_in(folder):
        try:
            with os.scandir(folder) as entries:
                files = [e.path for e in entries
                         if e.name.lower().endswith(SUPPORTED_FORMATS) and e.is_file()]
        except OSError:
            return []
        return sorted(files, key=natural_key)

    def _scan_directory(self, filepath):
        files = self._images_in(os.path.dirname(filepath))
        self._dir_files = files
        try:
            self._dir_index = files.index(os.path.abspath(filepath))
        except ValueError:
            self._dir_index = 0
        self._update_actions()

    def _confirm_discard(self):
        """Return True if it is OK to replace the current image."""
        if not self._is_modified():
            return True
        ret = QMessageBox.warning(
            self, "Unsaved Changes",
            "The current image has unsaved changes.\nSave them first?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if ret == QMessageBox.StandardButton.Save:
            return self._on_save()
        return ret == QMessageBox.StandardButton.Discard

    def _on_movie_frame(self, _frame):
        if self._movie is not None:
            self._canvas.set_frame(self._movie.currentPixmap())

    def _stop_movie(self):
        if self._movie is not None:
            self._movie.stop()
            self._movie.deleteLater()
            self._movie = None
            if self._pixmap is not None:
                self._canvas.set_frame(self._pixmap)

    def _file_state(self):
        return self._current_file, self._is_animation

    def _set_untitled(self, pixmap):
        """Show an image that has no file yet; Undo returns to the previous file."""
        previous = self._file_state()
        self._current_file = None
        self._file_size = None
        self._is_animation = False
        self._set_image(pixmap, undo_file=previous)
        self._update_status()

    def _trim_undo(self):
        """Drop the oldest steps beyond the count or memory limit (always keep one)."""
        stack = self._undo_stack
        del stack[:-UNDO_LIMIT]
        used, keep = 0, 0
        for pixmap, *_file in reversed(stack):
            used += pixmap.width() * pixmap.height() * 4
            if keep and used > UNDO_MEMORY:
                break
            keep += 1
        del stack[:len(stack) - keep]

    def _set_image(self, pixmap, clear_undo=False, record_undo=True, undo_file=None):
        if self._crop_mode:
            self._exit_crop_mode()
        self._close_color_panel()
        old = self._pixmap
        is_edit = record_undo and not clear_undo and old is not None
        if is_edit:
            self._undo_stack.append((old, *(undo_file or self._file_state())))
            self._trim_undo()
            self._redo_stack.clear()
        if clear_undo:
            self._undo_stack.clear()
            self._redo_stack.clear()
            self._saved_key = pixmap.cacheKey()

        if self._movie is not None:
            self._stop_movie()
            if is_edit:
                self._status_bar.showMessage(
                    "Animation flattened to a single frame for editing.", 4000)

        # Same-size edits (adjustments, flips…) keep the current zoom and scroll
        self._show_pixmap(pixmap, keep_view=not clear_undo and old is not None
                          and old.size() == pixmap.size())

    def _show_pixmap(self, pixmap, keep_view=False):
        self._pixmap = pixmap
        if not keep_view:
            self._fit_mode = True
        self._canvas.set_pixmap(pixmap)
        self._display_image()
        self._update_actions()
        self._update_title()

    def _show_placeholder(self):
        self._canvas.set_pixmap(None)
        self._canvas.resize(self._scroll_area.viewport().size())

    def _fit_zoom(self):
        vp = self._scroll_area.viewport().size()
        margin = 2 * self._canvas.pad() + 2
        z = min((vp.width() - margin) / self._pixmap.width(),
                (vp.height() - margin) / self._pixmap.height())
        if not self._actions["enlarge_small"].isChecked():
            z = min(z, 1.0)
        return max(z, 0.001)

    def _display_image(self):
        if self._pixmap is None:
            self._show_placeholder()
            return
        policy = (Qt.ScrollBarPolicy.ScrollBarAlwaysOff if self._fit_mode
                  else Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll_area.setHorizontalScrollBarPolicy(policy)
        self._scroll_area.setVerticalScrollBarPolicy(policy)
        if self._fit_mode:
            self._zoom_factor = self._fit_zoom()
        self._canvas.set_zoom(self._zoom_factor)
        self._queue_color_preview()
        self._update_pannable()
        self._update_status()
        self._actions["zoom_fit"].setChecked(self._fit_mode)

    def _update_pannable(self):
        vp = self._scroll_area.viewport()
        self._canvas.set_pannable(
            self._pixmap is not None
            and (self._canvas.width() > vp.width() or self._canvas.height() > vp.height()))

    # ── Slots: file ──────────────────────────────────────────────────

    def _on_open(self):
        if self._current_file:
            start_dir = os.path.dirname(self._current_file)
        else:
            start_dir = self._settings.value("last_dir") or str(Path.home())
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Image", start_dir, OPEN_FILTER)
        if path:
            self.open_file(path)

    def _save_quality_for(self, path):
        """Encoder quality: stored preference for lossy formats, default otherwise."""
        if os.path.splitext(path)[1].lower() in LOSSY_FORMATS:
            return int(self._settings.value("save_quality", 90))
        return -1

    def _do_save(self, path=None):
        """Save to path (or the current file). Returns True on success."""
        if self._pixmap is None:
            return False
        path = path or self._current_file
        if not path:
            return self._on_save_as()
        quality = self._save_quality_for(path)
        try:
            with busy_cursor():
                if (self._is_animation and self._current_file and not self._is_modified()
                        and self._same_type(path, self._current_file)):
                    if not os.path.exists(path) or not os.path.samefile(path, self._current_file):
                        shutil.copyfile(self._current_file, path)  # keeps every frame
                    quality = -1
                else:
                    save_image(self._pixmap, path, quality, metadata_from=self._current_file)
        except OSError as e:
            QMessageBox.warning(self, "Save Image", f"Couldn't save {path}\n\n{e}")
            return False
        self._saved_key = self._pixmap.cacheKey()
        try:
            self._file_size = os.path.getsize(path)
        except OSError:
            self._file_size = None
        self._update_title()
        self._update_status()
        if quality >= 0:
            self._status_bar.showMessage(f"Saved (quality {quality}).", 3000)
        else:
            self._status_bar.showMessage("Saved.", 3000)
        return True

    @staticmethod
    def _same_type(a, b):
        return os.path.splitext(a)[1].lower() == os.path.splitext(b)[1].lower()

    def _on_save(self):
        """Save over the current file when that's safe, else ask for a new name."""
        path = self._current_file
        if path and not self._is_modified() and os.path.exists(path):
            self._status_bar.showMessage("No changes to save.", 3000)
            return True
        if path and self._is_animation:
            QMessageBox.information(
                self, "Save Image", "Editing keeps only one frame of an animation, so the edited "
                "picture will be saved as a new file. The original stays as it is.")
            return self._on_save_as()
        if path and not can_save(path):
            return self._on_save_as()  # e.g. SVG: readable but not writable
        return self._do_save()

    def _on_save_as(self):
        if self._pixmap is None:
            return False
        start = self._current_file or os.path.join(
            self._settings.value("last_dir") or str(Path.home()), "image.png")
        keep_frames = self._is_animation and not self._is_modified()
        if keep_frames:
            pass  # a straight copy, whatever the format
        elif self._is_animation or not can_save(start):
            start = os.path.splitext(start)[0] + ".png"
        path = self._ask_save_path(start, keep_frames)
        if not path:
            return False
        copying = keep_frames and self._same_type(path, self._current_file)
        if os.path.splitext(path)[1].lower() in LOSSY_FORMATS and not copying:
            quality, ok = QInputDialog.getInt(
                self, "Save Quality", "Encoder quality (1–100):",
                int(self._settings.value("save_quality", 90)), 1, 100)
            if not ok:
                return False
            self._settings.setValue("save_quality", quality)
        if not self._do_save(path):
            return False
        if not copying:
            self._stop_movie()  # the new file is a still
        # Undo steps of this image now belong to the new file; steps from before
        # a paste still belong to theirs
        old, new = self._file_state(), (path, copying)
        for stack in (self._undo_stack, self._redo_stack):
            stack[:] = [(pm, *(new if tuple(state) == old else state)) for pm, *state in stack]
        self._current_file, self._is_animation = new
        self._scan_directory(path)
        self._add_recent(path)
        self._settings.setValue("last_dir", os.path.dirname(path))
        self._update_title()
        self._update_status()
        return True

    def _ask_save_path(self, start, keep_frames):
        if keep_frames and not can_save(start):  # GIF: can be copied but not written
            ext = os.path.splitext(start)[1].lower()
            path, _ = QFileDialog.getSaveFileName(self, "Save Animation As", start,
                                                  f"{ext[1:].upper()} animation (*{ext})")
            if path and not path.lower().endswith(ext):
                path += ext
                if os.path.exists(path) and QMessageBox.question(
                        self, "Save Animation As", f"{os.path.basename(path)} already exists. "
                        "Replace it?") != QMessageBox.StandardButton.Yes:
                    return None
            return path or None
        return ask_save_path(self, "Save Image As", start)

    def _on_open_folder(self):
        if self._current_file:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(self._current_file)))

    def _on_next(self):
        self._step_directory(1)

    def _on_prev(self):
        self._step_directory(-1)

    def _on_first(self):
        self._go_to_index(0, 1)

    def _on_last(self):
        self._go_to_index(len(self._dir_files) - 1, -1)

    def _step_directory(self, step):
        if self._dir_files:
            self._go_to_index((self._dir_index + step) % len(self._dir_files), step)

    def _go_to_index(self, index, step, confirm=True):
        """Open the image at `index`, or the nearest readable one after it in the
        direction of `step`. Returns False if none could be opened."""
        if index == self._dir_index or (confirm and not self._confirm_discard()):
            return False
        files, skipped = self._dir_files, []
        for i in range(len(files)):
            path = files[(index + i * step) % len(files)]
            if path == self._current_file:
                break  # been all the way round
            if self.open_file(path, confirm=False, quiet=True):
                if skipped:
                    what = skipped[0] if len(skipped) == 1 else f"{len(skipped)} files"
                    self._status_bar.showMessage(f"Skipped {what} — couldn't be opened.", 5000)
                return True
            skipped.append(os.path.basename(path))
        self._status_bar.showMessage("No other images here could be opened.", 5000)
        return False

    def _on_delete(self):
        if not self._current_file:
            return
        name = os.path.basename(self._current_file)
        reply = QMessageBox.question(
            self, "Move to Trash", f"Move {name} to the trash?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._stop_movie()  # it holds the file open
        if not QFile.moveToTrash(self._current_file)[0]:
            QMessageBox.warning(self, "Move to Trash",
                                f"{name} couldn't be moved to the trash, so it was left alone. The "
                                "folder may be read-only, or on a drive that has no trash.")
            return

        deleted, index = self._current_file, max(0, self._dir_index)
        self._current_file = None
        self._saved_key = self._pixmap.cacheKey()
        self._dir_files = [f for f in self._dir_files if f != deleted]
        self._dir_index = -1
        if self._dir_files and self._go_to_index(min(index, len(self._dir_files) - 1), 1, confirm=False):
            return
        self._pixmap = None
        self._file_size = None
        self._is_animation = False
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._show_placeholder()
        self._update_status()
        self._update_actions()
        self._update_title()

    # ── Undo / Redo ──────────────────────────────────────────────────

    def _on_undo(self):
        if not self._undo_stack or self._crop_mode or self._color_source:
            return
        self._redo_stack.append((self._pixmap, *self._file_state()))
        self._restore(*self._undo_stack.pop())

    def _on_redo(self):
        if not self._redo_stack or self._crop_mode or self._color_source:
            return
        self._undo_stack.append((self._pixmap, *self._file_state()))
        self._restore(*self._redo_stack.pop())

    def _restore(self, pixmap, filepath, is_animation):
        if filepath != self._current_file:  # undoing a paste that replaced the image
            try:
                self._file_size = os.path.getsize(filepath) if filepath else None
            except OSError:
                self._file_size = None
        self._current_file, self._is_animation = filepath, is_animation
        self._show_pixmap(pixmap, keep_view=pixmap.size() == self._pixmap.size())

    # ── Clipboard ────────────────────────────────────────────────────

    def _on_copy(self):
        if self._pixmap is None:
            return
        if self._crop_mode:
            r = self._canvas.crop_selection()
            QApplication.clipboard().setPixmap(self._pixmap.copy(r))
            self._status_bar.showMessage(
                f"Selection ({r.width()} × {r.height()} px) copied to clipboard.", 3000)
        else:
            QApplication.clipboard().setPixmap(self._pixmap)
            self._status_bar.showMessage("Image copied to clipboard.", 3000)

    def _on_paste_replace(self):
        pixmap = clipboard_pixmap()
        if pixmap.isNull():
            self._status_bar.showMessage("There's no image on the clipboard.", 4000)
            return
        self._set_untitled(pixmap)

    def _on_paste_side(self):
        """The star feature: paste clipboard image to a chosen side of the current image."""
        if self._pixmap is None:
            self._on_paste_replace()
            return

        clip_pixmap = clipboard_pixmap()
        if clip_pixmap.isNull():
            QMessageBox.information(self, "Paste to Side", "There's no image on the clipboard. Copy a "
                                    "picture first, then paste it beside this one.")
            return

        dlg = PasteDialog(self._pixmap, clip_pixmap, self._settings, self)
        result = dlg.exec()
        opts = dlg.get_options()
        if result == PasteDialog.TO_WALLPAPER:
            maker = self._wallpaper_maker()
            name = os.path.basename(self._current_file) if self._current_file else "Untitled"
            maker.load_pair(self._pixmap, name, clip_pixmap, "Clipboard image", opts["side"])
            maker.show_and_raise()
            return
        if result != QDialog.DialogCode.Accepted:
            return
        result = compose_side_by_side(self._pixmap, clip_pixmap, opts["side"], opts["align"],
                                      opts["gap"], opts["bg_color"], opts["scale_to_match"])
        self._set_image(result)
        self._status_bar.showMessage(f"Pasted image to the {opts['side']}.", 3000)

    # ── Wallpaper Maker ──────────────────────────────────────────────

    def _wallpaper_maker(self):
        if self._maker is None:
            from .wallpaper import WallpaperMaker  # loaded on first use
            self._maker = WallpaperMaker(self, self._settings)
        return self._maker

    def current_image(self):
        """(pixmap, name) being shown — just the selection while cropping — or None."""
        if self._pixmap is None:
            return None
        name = os.path.basename(self._current_file) if self._current_file else "Untitled"
        if self._crop_mode and not self._canvas.is_crop_full():
            return self._pixmap.copy(self._canvas.crop_selection()), f"{name} (cropped)"
        return self._pixmap, name

    def receive_image(self, pixmap):
        """Show an image made elsewhere (the Wallpaper Maker) as a new, unsaved image."""
        if self._crop_mode:
            self._exit_crop_mode()
        self._set_untitled(pixmap)
        self._status_bar.showMessage("Wallpaper opened here — use Save As to keep it.", 5000)
        self.raise_()
        self.activateWindow()

    def _on_wallpaper_maker(self):
        maker = self._wallpaper_maker()
        if maker.mosaic.is_empty():
            item = self.current_image()
            if item is not None:
                maker.add_images([item])
        maker.show_and_raise()

    def _on_add_to_wallpaper(self):
        item = self.current_image()
        if item is None:
            return
        maker = self._wallpaper_maker()
        maker.add_images([item])
        n = maker.mosaic.image_count()
        self._status_bar.showMessage(
            f"Added to the wallpaper ({n} image{'s' if n != 1 else ''}) — "
            "Tools ▸ Wallpaper Maker (Ctrl+Shift+M) to arrange it.", 5000)

    # ── Zoom / Pan ───────────────────────────────────────────────────

    def _apply_zoom(self, factor, global_pos=None):
        """Zoom keeping the image point under global_pos (default: view center) fixed."""
        if self._pixmap is None:
            return
        factor = max(MIN_ZOOM, min(factor, MAX_ZOOM))
        vp = self._scroll_area.viewport()
        if global_pos is None:
            global_pos = vp.mapToGlobal(vp.rect().center())
        anchor = self._canvas.map_to_image(QPointF(self._canvas.mapFromGlobal(global_pos)))
        vp_pos = vp.mapFromGlobal(global_pos)

        self._fit_mode = False
        self._zoom_factor = factor
        self._display_image()

        target = self._canvas.map_from_image(anchor)
        self._scroll_area.horizontalScrollBar().setValue(round(target.x() - vp_pos.x()))
        self._scroll_area.verticalScrollBar().setValue(round(target.y() - vp_pos.y()))

    def _on_zoom_in(self):
        self._apply_zoom(step_zoom(self._zoom_factor, 1))

    def _on_zoom_out(self):
        self._apply_zoom(step_zoom(self._zoom_factor, -1))

    def _on_zoom_fit(self):
        self._fit_mode = True
        self._display_image()  # also re-checks the action if it was toggled off

    def _on_zoom_100(self):
        self._apply_zoom(1.0)

    def _on_zoom_edit_finished(self):
        self._scroll_area.setFocus()
        self._update_status()

    def _on_enlarge_toggled(self, on):
        self._settings.setValue("view/enlarge_small", on)
        if self._fit_mode:
            self._display_image()

    def _on_pan(self, delta):
        hbar = self._scroll_area.horizontalScrollBar()
        vbar = self._scroll_area.verticalScrollBar()
        hbar.setValue(hbar.value() - delta.x())
        vbar.setValue(vbar.value() - delta.y())

    def _on_hover(self, px):
        self._pos_label.setText(f"{px.x()}, {px.y()}" if px is not None else "")

    def _on_double_click(self):
        if self._pixmap is None:
            self._on_open()
        elif self._fit_mode:
            self._on_zoom_100()
        else:
            self._on_zoom_fit()

    def _on_toolbar_toggled(self, on):
        if self._chrome_state is None:  # not a temporary full-screen hide
            self._settings.setValue("view/toolbar", on)

    def _on_statusbar_toggled(self, on):
        self._status_bar.setVisible(on)
        if self._chrome_state is None:
            self._settings.setValue("view/statusbar", on)

    def _on_fullscreen(self):
        if self.isFullScreen():
            self._leave_fullscreen()
        else:
            self._chrome_state = (self.menuBar().isVisible(), self._toolbar.isVisible(),
                                  self._status_bar.isVisible(), self.isMaximized())
            for w in (self.menuBar(), self._toolbar, self._status_bar):
                w.hide()
            self._set_view_background(FULLSCREEN_BG)
            self.showFullScreen()
        self._actions["fullscreen"].setChecked(self.isFullScreen())

    def _leave_fullscreen(self):
        if self.isFullScreen():
            if self._chrome_state and self._chrome_state[3]:
                self.showMaximized()
            else:
                self.showNormal()
        self._restore_chrome()

    def _restore_chrome(self):
        if self._chrome_state is not None:
            menu_on, tool_on, status_on, _ = self._chrome_state
            self.menuBar().setVisible(menu_on)
            self._toolbar.setVisible(tool_on)
            self._status_bar.setVisible(status_on)
            self._chrome_state = None
            self._set_view_background(VIEW_BG)
        self._actions["fullscreen"].setChecked(False)

    # ── Transforms ───────────────────────────────────────────────────

    def _on_rotate_cw(self):
        if self._pixmap:
            self._set_image(self._pixmap.transformed(QTransform().rotate(90)))

    def _on_rotate_ccw(self):
        if self._pixmap:
            self._set_image(self._pixmap.transformed(QTransform().rotate(-90)))

    def _on_flip_h(self):
        if self._pixmap:
            self._set_image(self._pixmap.transformed(QTransform().scale(-1, 1)))

    def _on_flip_v(self):
        if self._pixmap:
            self._set_image(self._pixmap.transformed(QTransform().scale(1, -1)))

    # ── Adjustments and filters ──────────────────────────────────────

    def _open_color_panel(self, tab):
        if self._pixmap is None or self._crop_mode:
            return
        if self._color_source is not None:  # already open
            self._color_panel.show_tab(tab)
            return
        if self._color_panel is None:
            from .color_panel import ColorPanel  # loaded on first use
            self._color_panel = ColorPanel(self._settings)
            self._color_panel.changed.connect(self._queue_color_preview)
            self._color_panel.apply_requested.connect(self._on_color_apply)
            self._color_panel.cancel_requested.connect(self._close_color_panel)
            self._view_row.addWidget(self._color_panel)
        if self._movie is not None:
            self._stop_movie()
            self._status_bar.showMessage(
                "Animation paused on its first frame for editing.", 4000)

        source = self._pixmap
        longest = max(source.width(), source.height())
        if longest > PREVIEW_MAX_DIM:
            source = source.scaled(
                PREVIEW_MAX_DIM, PREVIEW_MAX_DIM,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
        self._color_source = qpixmap_to_pil(source)
        self._color_panel.start(self._color_source, longest, tab, self._last_color_edit())
        self._color_panel.show()
        self._update_actions()

    def _close_color_panel(self):
        if self._color_source is None:
            return
        self._color_source, self._color_part = None, (None, None)
        self._color_timer.stop()
        self._color_panel.finish()
        self._color_panel.hide()
        self._canvas.set_preview(None)
        self._scroll_area.setFocus()
        self._update_actions()

    def _queue_color_preview(self, *_args):
        if self._color_source is not None and not self._color_timer.isActive():
            self._color_timer.start()

    def _update_color_preview(self):
        if self._color_source is None:
            return
        edit = self._color_panel.edit() if self._color_panel.is_previewing() else {}
        image, detail = self._color_source, (None, None)
        longest = max(self._pixmap.width(), self._pixmap.height())
        try:
            if edit:
                image = apply_edit(image, edit, longest, max(image.size) / longest)
                part, rect, scale = self._color_view(edit)
                if part is not None:
                    detail = pil_to_qpixmap(apply_edit(part, edit, longest, scale)), rect
        except ValueError as e:
            self._status_bar.showMessage(f"This filter can't be used: {e}", 5000)
        self._canvas.set_preview(None if image is self._color_source else pil_to_qpixmap(image), *detail)
        visible = image.getchannel("A")  # leaves out fully transparent pixels
        self._color_panel.set_histogram(image.convert("RGB").histogram(visible))

    def _color_view(self, edit):
        """The part of the image in view, at screen resolution, for an exact preview:
        (Pillow image or None, its rect in the image, its scale)."""
        full = self._pixmap
        scale = min(1.0, self._zoom_factor * self._canvas.devicePixelRatioF())
        # Blurring needs the surroundings of what's in view
        blur = blur_radius(edit.get("adjust", {}).get("blur", 0), max(full.width(), full.height()))
        margin = 8 + round(3 * blur)
        rect = self._canvas.visible_image_rect().adjusted(-margin, -margin, margin, margin)

        def snap(edge, step):
            """Move an edge outward to where it falls on a whole screen pixel; between
            pixels, the preview would be drawn slightly soft."""
            return min((edge + step * i for i in range(24)),
                       key=lambda v: round(abs(v * scale - round(v * scale)), 2))
        rect = QRect(QPoint(snap(rect.left(), -1), snap(rect.top(), -1)),
                     QPoint(snap(rect.right() + 1, 1) - 1, snap(rect.bottom() + 1, 1) - 1))
        rect = rect.intersected(full.rect())
        if rect.isEmpty():
            return None, rect, scale
        key = (full.cacheKey(), rect.getRect(), scale)
        if self._color_part[0] != key:  # the same while sliders move
            part = full if rect == full.rect() else full.copy(rect)
            if scale < 1:
                part = part.scaled(max(1, round(rect.width() * scale)), max(1, round(rect.height() * scale)),
                                   Qt.AspectRatioMode.IgnoreAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
            self._color_part = key, qpixmap_to_pil(part)
        return self._color_part[1], rect, scale

    def _on_color_apply(self):
        if self._color_source is None:
            return
        edit = self._color_panel.edit()
        if not edit:
            self._close_color_panel()
        elif self._apply_color_edit(edit):
            self._settings.setValue("color/last_edit", json.dumps(edit))
            self._update_actions()
            self._status_bar.showMessage("Applied. Shift+A does the same to another image.", 5000)

    def _on_repeat_color(self):
        edit = self._last_color_edit()
        if self._pixmap is not None and edit and self._apply_color_edit(edit):
            self._status_bar.showMessage("Last adjustments applied to this image.", 3000)

    def _apply_color_edit(self, edit):
        try:
            with busy_cursor():
                pixmap = pil_to_qpixmap(apply_edit(qpixmap_to_pil(self._pixmap), edit))
        except ValueError as e:
            QMessageBox.warning(self, "Filters", f"This filter can't be used: {e}")
            return False
        self._set_image(pixmap)  # closes the panel
        return True

    def _last_color_edit(self):
        try:
            return clean_edit(json.loads(self._settings.value("color/last_edit", "") or "{}"))
        except (TypeError, ValueError):
            return {}

    def _on_grayscale(self):
        if not self._pixmap:
            return
        with busy_cursor():
            pil = qpixmap_to_pil(self._pixmap)
            alpha = pil.getchannel("A")
            gray = pil.convert("L").convert("RGBA")
            gray.putalpha(alpha)
            pixmap = pil_to_qpixmap(gray)
        self._set_image(pixmap)

    def _on_resize(self):
        if not self._pixmap:
            return
        dlg = ResizeDialog(self._pixmap.width(), self._pixmap.height(), self._settings, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_w, new_h = dlg.get_size()
            if (new_w, new_h) != (self._pixmap.width(), self._pixmap.height()):
                with busy_cursor():
                    resized = resize_pixmap(self._pixmap, new_w, new_h, dlg.get_method())
                self._set_image(resized)
                self._status_bar.showMessage(f"Resized to {new_w} × {new_h} px.", 3000)

    # ── Crop ─────────────────────────────────────────────────────────

    def _on_crop_toggle(self):
        if self._crop_mode:
            self._on_crop_cancel()
        else:
            self._enter_crop_mode()

    def _enter_crop_mode(self):
        if self._pixmap is None or self._crop_mode or self._color_source:
            self._update_actions()
            return
        if self._movie is not None:
            self._stop_movie()
            self._status_bar.showMessage(
                "Animation paused on its first frame for cropping.", 4000)
        self._crop_mode = True
        self._crop_bar.start(self._pixmap.width(), self._pixmap.height())
        self._canvas.set_crop_ratio(self._crop_bar.current_ratio())
        self._canvas.set_crop_mode(True)
        self._shift_scroll(self._canvas.pad())
        self._crop_bar.setVisible(True)
        self._display_image()
        self._scroll_area.viewport().setCursor(Qt.CursorShape.CrossCursor)
        self._scroll_area.setFocus()
        self._update_actions()
        self._status_bar.showMessage(
            "Drag an edge or corner to crop, or drag inside to move · Enter to crop, Esc to cancel")

    def _exit_crop_mode(self):
        if not self._crop_mode:
            return
        pad = self._canvas.pad()
        self._crop_mode = False
        self._autoscroll.stop()
        self._crop_bar.setVisible(False)
        self._canvas.set_space_pan(False)
        self._canvas.set_crop_mode(False)
        self._shift_scroll(-pad)
        self._scroll_area.viewport().unsetCursor()
        self._status_bar.clearMessage()
        self._display_image()
        self._update_actions()

    def _shift_scroll(self, delta):
        """Keep the view steady when the crop margin appears or disappears."""
        if not self._fit_mode:
            for bar in (self._scroll_area.horizontalScrollBar(), self._scroll_area.verticalScrollBar()):
                bar.setValue(bar.value() + delta)

    def _on_crop_selection_changed(self, rect):
        self._crop_bar.set_selection(rect, not self._canvas.is_crop_full())

    def _on_crop_apply(self):
        if not self._crop_mode:
            return
        r = self._canvas.crop_selection().intersected(
            QRect(0, 0, self._pixmap.width(), self._pixmap.height()))
        if r.isEmpty() or self._canvas.is_crop_full():
            self._exit_crop_mode()
            return
        cropped = self._pixmap.copy(r)
        self._set_image(cropped)  # leaves crop mode
        self._status_bar.showMessage(f"Cropped to {cropped.width()} × {cropped.height()} px.", 3000)

    def _on_crop_cancel(self):
        self._exit_crop_mode()

    def _on_crop_drag_active(self, active):
        if active:
            self._scroll_area.setFocus()  # so arrow keys nudge after using the fields
            self._autoscroll.start()
        else:
            self._autoscroll.stop()

    def _on_autoscroll(self):
        """While dragging a crop past the edge of the view, scroll towards the cursor."""
        if not self._canvas.is_crop_dragging():
            self._autoscroll.stop()
            return
        vp = self._scroll_area.viewport()
        pos = vp.mapFromGlobal(QCursor.pos())
        r = vp.rect()

        def overshoot(v, lo, hi):
            return v - lo if v < lo else (v - hi if v > hi else 0)

        moved = False
        for bar, over in ((self._scroll_area.horizontalScrollBar(), overshoot(pos.x(), r.left(), r.right())),
                          (self._scroll_area.verticalScrollBar(), overshoot(pos.y(), r.top(), r.bottom()))):
            if over:
                before = bar.value()
                bar.setValue(before + max(-AUTOSCROLL_MAX, min(AUTOSCROLL_MAX, over)))
                moved |= bar.value() != before
        if moved:
            self._canvas.continue_crop_drag(QCursor.pos(), QGuiApplication.keyboardModifiers())

    def _handle_crop_key(self, event):
        """Crop-tool keys while the image has focus. Returns True if handled."""
        key, mods = event.key(), event.modifiers()
        arrows = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
                  Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        if key in arrows:
            step = 10 if mods & Qt.KeyboardModifier.ShiftModifier else 1
            dx, dy = arrows[key]
            self._canvas.nudge_crop(dx * step, dy * step)
            return True
        if key == Qt.Key.Key_X and not mods & (Qt.KeyboardModifier.ControlModifier
                                               | Qt.KeyboardModifier.AltModifier):
            self._crop_bar.toggle_orientation()
            return True
        if key == Qt.Key.Key_A and mods & Qt.KeyboardModifier.ControlModifier:
            self._canvas.reset_crop()
            return True
        if key == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self._canvas.set_space_pan(True)
            return True
        return False

    def _forward_mouse(self, event):
        """Relay a viewport mouse event to the canvas (crops can start off-image)."""
        vp = self._scroll_area.viewport()
        local = self._canvas.mapFrom(vp, event.position())
        relay = QMouseEvent(event.type(), local, event.globalPosition(), event.button(),
                            event.buttons(), event.modifiers())
        handler = {QEvent.Type.MouseButtonPress: self._canvas.mousePressEvent,
                   QEvent.Type.MouseMove: self._canvas.mouseMoveEvent,
                   QEvent.Type.MouseButtonRelease: self._canvas.mouseReleaseEvent}[event.type()]
        handler(relay)

    # ── Context menu ─────────────────────────────────────────────────

    def _show_context_menu(self, _pos):
        m = QMenu(self)
        a = self._actions
        if self._crop_mode:
            apply = m.addAction(icon("check"), "Crop")
            apply.setEnabled(not self._canvas.is_crop_full())
            apply.triggered.connect(self._on_crop_apply)
            m.addAction(icon("close"), "Cancel").triggered.connect(self._on_crop_cancel)
            m.addSeparator()
            m.addAction(icon("copy"), "Copy Selection").triggered.connect(self._on_copy)
            m.addAction(icon("reset"), "Reset Selection").triggered.connect(self._canvas.reset_crop)
            m.addAction(icon("swap"), "Swap Orientation").triggered.connect(
                self._crop_bar.toggle_orientation)
            m.addAction(icon("add_to_wallpaper"), "Add Selection to Wallpaper").triggered.connect(
                self._on_add_to_wallpaper)
        elif self._pixmap is None:
            for k in ("open", "paste_replace"):
                m.addAction(a[k])
        else:
            groups = (("copy", "paste_replace", "paste_side"), ("add_to_wallpaper",),
                      ("rot_ccw", "rot_cw", "crop"), ("adjust", "filters", "repeat_color"),
                      ("zoom_fit", "zoom_100", "fullscreen"), ("open_folder", "properties"),
                      ("delete_file",))
            for i, group in enumerate(groups):
                if i:
                    m.addSeparator()
                for k in group:
                    m.addAction(a[k])
        m.exec(QCursor.pos())

    # ── Info / Help ──────────────────────────────────────────────────

    def _on_info(self):
        if self._pixmap is None:
            return
        rows = []
        if self._current_file:
            rows.append(("File", os.path.basename(self._current_file)))
            rows.append(("Folder", os.path.dirname(self._current_file)))
            try:
                size = os.path.getsize(self._current_file)
                if size >= 1024 * 1024:
                    rows.append(("File size", f"{size / (1024 * 1024):.2f} MB"))
                else:
                    rows.append(("File size", f"{size / 1024:.1f} KB"))
            except OSError:
                pass
        w, h = self._pixmap.width(), self._pixmap.height()
        rows.append(("Dimensions", f"{w} × {h} px"))
        rows.append(("Megapixels", f"{w * h / 1e6:.2f} MP"))
        if self._movie is not None:
            rows.append(("Animation", f"{self._movie.frameCount()} frames"))

        if self._current_file:
            rows.extend(self._exif_rows(self._current_file))

        text = "".join(f"<tr><td><b>{k}</b></td><td>{html.escape(str(v))}</td></tr>" for k, v in rows)
        box = QMessageBox(QMessageBox.Icon.NoIcon, "Properties", f"<table cellpadding='4'>{text}</table>",
                          QMessageBox.StandardButton.Close, self)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.exec()

    @staticmethod
    def _exif_rows(filepath):
        """A few common EXIF fields, if the file has them."""
        rows = []
        try:
            from PIL import Image
            with Image.open(filepath) as im:
                rows.append(("Format", f"{im.format} ({im.mode})"))
                exif = im.getexif()
                details = exif.get_ifd(0x8769)
                for value, label in ((exif.get(271), "Camera make"), (exif.get(272), "Camera model"),
                                     (details.get(36867) or exif.get(306), "Date taken")):
                    if value:
                        rows.append((label, str(value).strip("\0 ")))
                settings = []
                if details.get(33434):
                    t = float(details[33434])
                    settings.append(f"1/{round(1 / t)} s" if 0 < t < 0.5 else f"{t:g} s")
                if details.get(33437):
                    settings.append(f"f/{float(details[33437]):.1f}")
                if details.get(34855):
                    iso = details[34855]
                    settings.append(f"ISO {iso[0] if isinstance(iso, tuple) else iso}")
                if details.get(37386):
                    settings.append(f"{float(details[37386]):g} mm")
                if settings:
                    rows.append(("Exposure", "   ".join(settings)))
        except Exception:
            pass
        return rows

    def _on_about(self):
        QMessageBox.about(
            self, "About ImaMax",
            f"<h2>ImaMax {__version__}</h2>"
            "<p>A lightweight image viewer for Linux with IrfanView-style "
            "clipboard paste-to-side support.</p>"
            "<p><b>Key Feature:</b> Ctrl+Shift+V to paste a clipboard image "
            "to the top, bottom, left, or right of the current image.</p>"
            "<p>Built with PyQt6 &amp; Pillow. "
            "<a href='https://github.com/Donal13/ImaMax'>github.com/Donal13/ImaMax</a></p>"
        )

    def _on_shortcuts(self):
        sections = []
        for m in self._menus:
            rows = [(action_label(act), shortcut_text(act)) for act in m.actions()
                    if not act.isSeparator() and act.shortcuts()]
            if rows:
                sections.append((m.title().replace("&", ""), rows))
        ShortcutsDialog(sections + EXTRA_SHORTCUTS, self).exec()

    # ── Events ───────────────────────────────────────────────────────

    def eventFilter(self, obj, event):
        vp = self._scroll_area.viewport()
        t = event.type()
        if obj is vp:
            if t == QEvent.Type.Resize:
                if self._pixmap is None:
                    self._canvas.resize(vp.size())
                elif self._fit_mode:
                    self._display_image()
                else:
                    self._update_pannable()
                    self._queue_color_preview()
            elif t == QEvent.Type.Wheel:
                if event.modifiers() & Qt.KeyboardModifier.ControlModifier and self._pixmap is not None:
                    # Accumulate so high-resolution wheels/touchpads step once per notch
                    self._wheel_accum += event.angleDelta().y()
                    while abs(self._wheel_accum) >= 120:
                        direction = 1 if self._wheel_accum > 0 else -1
                        self._wheel_accum -= 120 * direction
                        self._apply_zoom(step_zoom(self._zoom_factor, direction),
                                         event.globalPosition().toPoint())
                    return True
            elif self._crop_mode and self._pixmap is not None and t in (
                    QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
                # Presses beside the image still start / continue a crop drag
                if (t == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton
                        and not self._canvas.geometry().contains(event.position().toPoint())):
                    self._forwarding_mouse = True
                if self._forwarding_mouse:
                    self._forward_mouse(event)
                    if t == QEvent.Type.MouseButtonRelease:
                        self._forwarding_mouse = False
                    return True
        elif obj is self._scroll_area and self._crop_mode:
            if t == QEvent.Type.KeyPress and self._handle_crop_key(event):
                return True
            if (t == QEvent.Type.KeyRelease and event.key() == Qt.Key.Key_Space
                    and not event.isAutoRepeat()):
                self._canvas.set_space_pan(False)
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Escape:
            if self._crop_mode:
                self._on_crop_cancel()
            elif self._color_source:
                self._close_color_panel()
            elif self.isFullScreen():
                self._leave_fullscreen()
            else:
                super().keyPressEvent(event)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._crop_mode:
            focus = QApplication.focusWidget()
            if isinstance(focus, QAbstractSpinBox) and self._crop_bar.isAncestorOf(focus):
                self._scroll_area.setFocus()  # value committed; next Enter crops
            else:
                self._on_crop_apply()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._color_source:
            self._on_color_apply()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.BackButton and self._actions["prev"].isEnabled():
            self._on_prev()
        elif event.button() == Qt.MouseButton.ForwardButton and self._actions["next"].isEnabled():
            self._on_next()
        else:
            super().mousePressEvent(event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if (event.type() == QEvent.Type.WindowStateChange and not self.isFullScreen()
                and self._chrome_state is not None):
            self._restore_chrome()  # left full screen via the window manager

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if path:
                self.open_path(path)

    def closeEvent(self, event):
        if self._maker is not None and self._maker.has_unsaved_work():
            reply = QMessageBox.question(
                self, "Wallpaper Maker",
                "Your wallpaper design hasn't been saved and will be lost. Quit anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                self._maker.show_and_raise()
                return
        if not self._confirm_discard():
            event.ignore()
            return
        if self.isFullScreen():
            self._leave_fullscreen()
        self._settings.setValue("geometry", self.saveGeometry())
        event.accept()
