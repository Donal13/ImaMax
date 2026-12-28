"""Application entry point: theme, settings identity, argument handling."""

import argparse
import signal
import sys
import traceback

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QColor, QGuiApplication, QPalette
from PyQt6.QtWidgets import QApplication, QMessageBox

from . import __version__
from .icons import app_icon
from .viewer import ImageViewer


def _dark_palette():
    """Dark theme that fits well on KDE/Kubuntu."""
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(43, 43, 43))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(220, 220, 220))
    palette.setColor(QPalette.ColorRole.Base, QColor(35, 35, 35))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(50, 50, 50))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(60, 60, 60))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(220, 220, 220))
    palette.setColor(QPalette.ColorRole.Text, QColor(220, 220, 220))
    palette.setColor(QPalette.ColorRole.Button, QColor(55, 55, 55))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(220, 220, 220))
    palette.setColor(QPalette.ColorRole.BrightText, QColor(255, 80, 80))
    palette.setColor(QPalette.ColorRole.Link, QColor(100, 160, 255))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(80, 120, 200))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(130, 130, 130))
    # Without distinct disabled colours, unavailable menu items look clickable
    disabled = QPalette.ColorGroup.Disabled
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                 QPalette.ColorRole.ButtonText):
        palette.setColor(disabled, role, QColor(120, 120, 120))
    palette.setColor(disabled, QPalette.ColorRole.Light, QColor(43, 43, 43))
    palette.setColor(disabled, QPalette.ColorRole.Highlight, QColor(70, 70, 70))
    return palette


def _parse_args(argv):
    parser = argparse.ArgumentParser(prog="imamax", description="Image viewer with paste-to-side "
                                     "and a wallpaper maker.")
    parser.add_argument("path", nargs="?", help="image file, or a folder of images")
    parser.add_argument("--version", action="version", version=f"ImaMax {__version__}")
    return parser.parse_known_args(argv)[0]


def _install_error_handler():
    """Report unexpected errors in a dialog. By default PyQt aborts the whole
    app instead, taking any unsaved work with it."""
    showing = False

    def handle(kind, value, tb):
        nonlocal showing
        details = "".join(traceback.format_exception(kind, value, tb))
        sys.stderr.write(details)
        if showing or QApplication.instance() is None:
            return
        showing = True
        try:
            QApplication.restoreOverrideCursor()
            box = QMessageBox(QMessageBox.Icon.Warning, "ImaMax",
                              "Something went wrong and that action didn't finish.",
                              QMessageBox.StandardButton.Close, QApplication.activeWindow())
            box.setInformativeText("You can keep working, but it's a good idea to save first.")
            box.setDetailedText(details)
            box.exec()
        finally:
            showing = False

    sys.excepthook = handle


def main():
    _parse_args(sys.argv[1:])  # --help and --version work without a display
    signal.signal(signal.SIGINT, signal.SIG_DFL)  # Ctrl+C in a terminal quits
    app = QApplication(sys.argv)
    app.setApplicationName("ImaMax")
    app.setOrganizationName("ImaMax")
    app.setApplicationVersion(__version__)
    # Lets KDE/Wayland associate the window with the .desktop launcher
    QGuiApplication.setDesktopFileName("ImaMax")
    app.setWindowIcon(app_icon())
    app.setPalette(_dark_palette())
    _install_error_handler()

    path = _parse_args(app.arguments()[1:]).path  # Qt has removed its own options
    if path and path.startswith("file:"):
        path = QUrl(path).toLocalFile()
    viewer = ImageViewer(filepath=path)
    viewer.show()
    sys.exit(app.exec())
