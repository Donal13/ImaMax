"""Run with: python3 -m unittest discover tests"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image  # noqa: E402
from PyQt6.QtCore import QMimeData, QSettings, QUrl  # noqa: E402
from PyQt6.QtGui import QColor, QPixmap  # noqa: E402
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from imamax import mosaic, utils, viewer, wallpaper  # noqa: E402

app = QApplication.instance() or QApplication([])


def solid(w, h, color="red"):
    pm = QPixmap(w, h)
    pm.fill(QColor(color))
    return pm


class AppTest(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True) if sys.version_info >= (3, 10) \
            else tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "pictures"
        self.dir.mkdir()
        ini = str(Path(tmp.name) / "settings.ini")
        self.dialogs = []

        def answer(kind, reply):
            def show(_parent, _title, text, *_args):
                self.dialogs.append((kind, text))
                return reply
            return staticmethod(show)

        yes = QMessageBox.StandardButton.Yes
        for patch in (
                mock.patch.object(viewer, "QSettings",
                                  lambda *a: QSettings(ini, QSettings.Format.IniFormat)),
                mock.patch.object(QMessageBox, "question", answer("question", yes)),
                mock.patch.object(QMessageBox, "information", answer("information", yes)),
                mock.patch.object(QMessageBox, "warning", answer(
                    "warning", QMessageBox.StandardButton.Discard))):
            patch.start()
            self.addCleanup(patch.stop)

    def open(self, path=None):
        v = viewer.ImageViewer(str(path) if path else None)
        v.show()

        def close():
            v._stop_movie()
            v._saved_key = v._pixmap.cacheKey() if v._pixmap else None
            v._maker = None
            v.close()
        self.addCleanup(close)
        return v

    def photo(self, name="photo.jpg", size=(120, 80)):
        exif = Image.Exif()
        exif[271] = "Canon"
        exif[274] = 6  # orientation: rotated
        exif[306] = "2024:01:01 10:00:00"
        Image.new("RGB", size, "teal").save(self.dir / name, exif=exif)
        return self.dir / name

    def animation(self, name):
        frames = [Image.new("RGB", (60, 60), c) for c in ("red", "blue", "green")]
        frames[0].save(self.dir / name, save_all=True, append_images=frames[1:])
        return self.dir / name

    def save_as(self, v, path, name_filter="PNG (*.png)"):
        with mock.patch.object(QFileDialog, "getSaveFileName",
                               staticmethod(lambda *a: (str(path), name_filter))), \
                mock.patch.object(viewer.QInputDialog, "getInt", staticmethod(lambda *a: (90, True))):
            return v._on_save_as()

    # ── Saving ───────────────────────────────────────────────────────

    def test_saving_keeps_photo_metadata(self):
        path = self.photo()
        v = self.open(path)
        self.assertEqual((v._pixmap.width(), v._pixmap.height()), (80, 120))  # shown upright
        v._on_flip_h()
        self.assertTrue(v._on_save())
        with Image.open(path) as im:
            self.assertEqual(im.size, (80, 120))
            self.assertEqual(im.getexif()[271], "Canon")
            self.assertEqual(im.getexif()[306], "2024:01:01 10:00:00")
            self.assertNotIn(274, im.getexif())  # pixels are upright now

    def test_metadata_blocks_survive_and_dimensions_update(self):
        exif = Image.Exif()
        exif[271] = "Canon"
        details = {33437: 2.8, 36867: "2023:05:05 05:05:05", 40962: 999, 40963: 999}
        exif[0x8769] = details
        path = self.dir / "a.jpg"
        Image.new("RGB", (50, 40)).save(path, exif=exif)
        for name in ("b.jpg", "b.png", "b.webp", "b.tiff"):
            with self.subTest(name):
                utils.save_image(solid(30, 20), str(self.dir / name), 90, str(path))
                with Image.open(self.dir / name) as im:
                    saved = im.getexif()
                    self.assertEqual(saved[271], "Canon")
                    block = saved.get_ifd(0x8769)
                    self.assertEqual(block[36867], "2023:05:05 05:05:05")
                    self.assertEqual((block[40962], block[40963]), (30, 20))

    def test_oversized_metadata_does_not_block_a_save(self):
        exif = Image.Exif()
        exif[270] = "x" * 70000
        Image.new("RGB", (50, 40)).save(self.dir / "a.png", exif=exif)
        utils.save_image(solid(30, 20), str(self.dir / "b.jpg"), 90, str(self.dir / "a.png"))
        self.assertEqual(utils.load_image(str(self.dir / "b.jpg"))[0].width(), 30)

    def test_every_offered_format_saves(self):
        for ext in (".png", ".jpg", ".webp", ".tiff", ".bmp", ".ppm"):
            with self.subTest(ext):
                path = str(self.dir / f"out{ext}")
                utils.save_image(solid(40, 30), path, 90)
                self.assertEqual(utils.load_image(path)[0].width(), 40)

    def test_transparency_becomes_white_in_jpeg_and_survives_png(self):
        clear = solid(20, 20, "transparent")
        utils.save_image(clear, str(self.dir / "a.jpg"), 90)
        utils.save_image(clear, str(self.dir / "a.png"))
        with Image.open(self.dir / "a.jpg") as im:
            self.assertGreater(min(im.getpixel((5, 5))), 250)
        with Image.open(self.dir / "a.png") as im:
            self.assertEqual(im.getpixel((5, 5))[3], 0)

    def test_failed_save_leaves_the_file_alone(self):
        path = self.photo()
        before = path.read_bytes()
        with mock.patch.object(Image.Image, "save", side_effect=ValueError("no")):
            with self.assertRaises(OSError):
                utils.save_image(solid(10, 10), str(path), 90)
        self.assertEqual(path.read_bytes(), before)

    def test_save_without_changes_does_not_rewrite(self):
        for path in (self.photo(), self.animation("anim.webp")):
            before = path.read_bytes()
            self.assertTrue(self.open(path)._on_save())
            self.assertEqual(path.read_bytes(), before)

    def test_edited_animation_is_saved_as_a_new_file(self):
        path = self.animation("anim.gif")
        before = path.read_bytes()
        v = self.open(path)
        v._on_flip_h()
        with mock.patch.object(QFileDialog, "getSaveFileName",
                               staticmethod(lambda _p, _t, start, *a: (start, "PNG (*.png)"))):
            self.assertTrue(v._on_save())
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(Path(v._current_file).name, "anim.png")

    def test_copying_an_animation_keeps_its_frames(self):
        for name in ("anim.gif", "anim.webp"):
            with self.subTest(name):
                v = self.open(self.animation(name))
                target = self.dir / f"copy-{name}"
                self.assertTrue(self.save_as(v, target))
                with Image.open(target) as im:
                    self.assertEqual(im.n_frames, 3)

    def test_animation_is_protected_without_qts_webp_plugin(self):
        path = self.animation("anim.webp")  # Ubuntu packages the plugin separately
        before = path.read_bytes()
        with mock.patch.object(utils.QImageReader, "read", lambda _self: utils.QImage()):
            v = self.open(path)
        self.assertTrue(v._is_animation)
        v._on_flip_h()
        with mock.patch.object(QFileDialog, "getSaveFileName",
                               staticmethod(lambda _p, _t, start, *a: (start, "PNG (*.png)"))):
            self.assertTrue(v._on_save())
        self.assertEqual(path.read_bytes(), before)

    def test_missing_extension_comes_from_the_filter(self):
        v = self.open(self.photo())
        self.assertTrue(self.save_as(v, self.dir / "my.holiday", "JPEG (*.jpg *.jpeg)"))
        with Image.open(self.dir / "my.holiday.jpg") as im:
            self.assertEqual(im.format, "JPEG")

    # ── Opening and browsing ─────────────────────────────────────────

    def test_unreadable_files_are_skipped(self):
        self.photo("a.jpg")
        (self.dir / "b.jpg").write_bytes(b"not an image")
        self.photo("c.jpg")
        v = self.open(self.dir / "a.jpg")
        v._on_next()
        self.assertEqual(Path(v._current_file).name, "c.jpg")
        self.assertEqual(v._dir_index, 2)
        v._on_prev()
        self.assertEqual(Path(v._current_file).name, "a.jpg")
        self.assertEqual(self.dialogs, [])

    def test_opening_a_folder(self):
        self.photo("img10.jpg")
        self.photo("img2.jpg")
        v = self.open(self.dir)
        self.assertEqual(Path(v._current_file).name, "img2.jpg")

    def test_missing_path_is_reported(self):
        v = self.open(self.dir / "nope.jpg")
        self.assertIsNone(v._pixmap)
        self.assertEqual(len(self.dialogs), 1)

    def test_natural_order_copes_with_odd_digits(self):
        self.assertEqual(sorted(["a10.png", "a2.png", "1²3.png"], key=utils.natural_key),
                         ["1²3.png", "a2.png", "a10.png"])

    def test_large_photos_are_allowed(self):
        self.assertGreaterEqual(utils.QImageReader.allocationLimit(), 1024)

    def test_trash_moves_on_to_the_next_image(self):
        self.photo("a.jpg")
        self.photo("b.jpg")
        v = self.open(self.dir / "a.jpg")

        def trash(path):
            os.remove(path)
            return True, ""
        with mock.patch.object(viewer.QFile, "moveToTrash", staticmethod(trash)):
            v._on_delete()
            self.assertEqual(Path(v._current_file).name, "b.jpg")
            v._on_delete()
        self.assertIsNone(v._pixmap)
        self.assertFalse(v._actions["delete_file"].isEnabled())

    def test_failed_trash_keeps_the_file(self):
        path = self.photo()
        v = self.open(path)
        with mock.patch.object(viewer.QFile, "moveToTrash", staticmethod(lambda p: (False, ""))):
            v._on_delete()
        self.assertTrue(path.exists())
        self.assertEqual(v._current_file, str(path))

    # ── Clipboard and undo ───────────────────────────────────────────

    def test_undoing_a_paste_returns_to_the_file(self):
        path = self.photo()
        v = self.open(path)
        QApplication.clipboard().setPixmap(solid(50, 50))
        v._on_paste_replace()
        self.assertIsNone(v._current_file)
        v._on_undo()
        self.assertEqual(v._current_file, str(path))
        self.assertFalse(v._is_modified())
        v._on_redo()
        self.assertIsNone(v._current_file)

    def test_undo_after_save_as_stays_with_the_new_file(self):
        v = self.open(self.photo())
        v._on_flip_h()
        self.save_as(v, self.dir / "new.png")
        v._on_undo()
        self.assertEqual(Path(v._current_file).name, "new.png")

    def test_undo_memory_is_bounded(self):
        v = self.open(self.photo())
        with mock.patch.object(viewer, "UNDO_MEMORY", 80 * 120 * 4 * 3):
            for _ in range(10):
                v._on_flip_h()
        self.assertEqual(len(v._undo_stack), 3)

    def test_file_copied_in_a_file_manager_can_be_pasted(self):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(self.photo()))])
        QApplication.clipboard().setMimeData(mime)
        self.assertEqual(utils.clipboard_pixmap().width(), 80)

    # ── Crop bar and wallpaper maker ─────────────────────────────────

    def test_crop_buttons_fit_in_a_narrow_window(self):
        v = self.open(self.photo(size=(1600, 1000)))
        v.resize(800, 600)
        v._enter_crop_mode()
        app.processEvents()
        button = v._crop_bar._apply_btn
        self.assertGreaterEqual(button.width(), button.sizeHint().width())
        v.resize(1400, 800)
        app.processEvents()
        self.assertTrue(v._crop_bar._captions[1].isVisible())

    def test_docking_in_auto_layout_keeps_every_image(self):
        for zone in ("left", "right", "top", "bottom", "center"):
            with self.subTest(zone):
                m = mosaic.Mosaic()
                for i in range(5):
                    m.add_image(solid(100 + 30 * i, 100), str(i))
                cells = m.leaves()
                m.move(cells[0], cells[3], zone)
                self.assertEqual(sorted(c.name for c in m.leaves()), list("01234"))

    def test_wallpaper_saves(self):
        v = self.open(self.photo())
        maker = v._wallpaper_maker()
        maker.add_images([(solid(300, 200), "one"), (solid(200, 300, "blue"), "two")])
        with mock.patch.object(QFileDialog, "getSaveFileName",
                               staticmethod(lambda *a: (str(self.dir / "wall"), "WebP (*.webp)"))):
            maker._on_save_as()
        with Image.open(self.dir / "wall.webp") as im:
            self.assertEqual(im.size, (maker.mosaic.width, maker.mosaic.height))
        self.assertFalse(maker.has_unsaved_work())

    def test_wallpaper_path_is_escaped_for_gnome(self):
        calls = []

        def run(cmd, **_kw):
            calls.append(cmd)
            return mock.Mock(returncode=0, stderr="", stdout="")
        with mock.patch.object(wallpaper.sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}), \
                mock.patch.object(wallpaper.shutil, "which", return_value="gsettings"), \
                mock.patch.object(wallpaper.subprocess, "run", run):
            self.assertTrue(wallpaper.apply_wallpaper(str(self.dir / "my wall.png"))[0])
        self.assertTrue(calls[0][-1].endswith("/my%20wall.png"))


if __name__ == "__main__":
    unittest.main()
