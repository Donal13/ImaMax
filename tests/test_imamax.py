"""Run with: python3 -m unittest discover tests"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, ImageChops, ImageDraw, ImageStat  # noqa: E402
from PyQt6.QtCore import QMimeData, QSettings, Qt, QUrl  # noqa: E402
from PyQt6.QtGui import QColor, QColorSpace, QPixmap  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from imamax import color, mosaic, utils, viewer, wallpaper  # noqa: E402

app = QApplication.instance() or QApplication([])


def solid(w, h, color="red"):
    pm = QPixmap(w, h)
    pm.fill(QColor(color))
    return pm


def stripes(w, h, step):
    """Vertical dark / light stripes: plenty of detail to blur or sharpen."""
    image = Image.new("RGBA", (w, h), (60, 60, 60, 255))
    draw = ImageDraw.Draw(image)
    for x in range(0, w, 2 * step):
        draw.rectangle([x, 0, x + step - 1, h], fill=(200, 190, 180, 255))
    return image


def difference(a, b):
    """Largest mean difference of any channel, 0–255."""
    return max(ImageStat.Stat(ImageChops.difference(a.convert("RGB"), b.convert("RGB"))).mean)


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
                mock.patch.object(color, "filters_folder", lambda: str(Path(tmp.name) / "filters")),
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

    # ── Adjustments ──────────────────────────────────────────────────

    def test_sliders_keep_tones_in_order_and_highlights_intact(self):
        for key in color.ADJUSTMENTS[:7]:
            for value in (-100, -40, 40, 100):
                with self.subTest(key=key, value=value):
                    table = color._tone_tables({key: value})
                    for c in range(3):
                        curve = table[c * 256:c * 256 + 256]
                        self.assertEqual(curve, sorted(curve))
        for key, value in (("exposure", 50), ("brightness", 100)):
            self.assertLess(color._tone_tables({key: value})[240], 255)
        self.assertEqual(color._tone_tables({}), list(range(256)) * 4)

    def test_adjustments_keep_transparency(self):
        image = Image.new("RGBA", (64, 64), (200, 90, 40, 77))
        edit = {"adjust": {"contrast": 50, "vibrance": 80, "sharpness": 100}, "filter": "warm", "strength": 40}
        result = color.apply_edit(image, edit)
        self.assertNotEqual(result.getpixel((5, 5))[:3], (200, 90, 40))
        self.assertEqual(result.getchannel("A").getextrema(), (77, 77))

    def test_preview_matches_the_result_on_large_photos(self):
        full = stripes(4800, 600, 60)
        small = full.resize((1600, 200), Image.Resampling.BOX)
        for values in ({"blur": 40}, {"sharpness": 100}):
            with self.subTest(values):
                preview = color.apply_adjustments(small, values, 4800, 1 / 3)
                result = color.apply_adjustments(full, values).resize((1600, 200), Image.Resampling.BOX)
                effect = difference(result, small)
                self.assertGreater(effect, 1)
                self.assertLess(difference(preview, result), effect / 5)

    def test_auto_brightens_hazy_photos_and_leaves_blank_ones(self):
        self.assertEqual(color.auto_adjustments(Image.new("RGBA", (50, 50), "white")), {})
        self.assertEqual(color.auto_adjustments(Image.new("RGBA", (50, 50), (0, 0, 0, 0))), {})
        hazy = Image.linear_gradient("L").point([90 + i // 4 for i in range(256)]).convert("RGBA")
        spread = [hi - lo for lo, hi in (im.convert("L").getextrema() for im in (
            hazy, color.apply_adjustments(hazy, color.auto_adjustments(hazy))))]
        self.assertGreater(spread[1], 1.8 * spread[0])

    def test_stored_edit_is_cleaned(self):
        self.assertEqual(color.clean_edit({"adjust": {"contrast": 500, "blur": -5, "tint": "x", "no": 1},
                                           "filter": 7}), {"adjust": {"contrast": 100}})
        self.assertEqual(color.clean_edit({"filter": "bw", "strength": 0}), {})
        for junk in (None, [], {"adjust": [1]}, {"adjust": {"contrast": float("nan")}}):
            self.assertEqual(color.clean_edit(junk), {})

    def test_panel_previews_applies_and_repeats(self):
        for name in ("a.png", "b.png"):
            stripes(2400, 1500, 60).save(self.dir / name)
        v = self.open(self.dir / "a.png")
        self.assertFalse(v._actions["repeat_color"].isEnabled())
        v._actions["adjust"].trigger()
        panel = v._color_panel
        self.assertTrue(panel.isVisible())
        self.assertFalse(v._actions["next"].isEnabled())
        panel.set_edit({"adjust": {"contrast": 40, "sharpness": 60}, "filter": "sepia", "strength": 80})
        for zoom in (1.0, None):
            v._apply_zoom(zoom) if zoom else v._on_zoom_fit()
            app.processEvents()
            v._update_color_preview()
            preview = utils.qpixmap_to_pil(v._scroll_area.viewport().grab())
            v._canvas.set_preview(None)
            before = utils.qpixmap_to_pil(v._scroll_area.viewport().grab())
            original = v._pixmap
            v._canvas.set_pixmap(utils.pil_to_qpixmap(
                color.apply_edit(utils.qpixmap_to_pil(original), panel.edit())))
            result = utils.qpixmap_to_pil(v._scroll_area.viewport().grab())
            v._canvas.set_pixmap(original)
            self.assertGreater(difference(before, result), 5)
            self.assertLess(difference(preview, result), 0.1 if zoom else 3)
        self.assertFalse(v._is_modified())
        QTest.keyClick(panel, Qt.Key.Key_Return)
        self.assertFalse(panel.isVisible())
        self.assertTrue(v._is_modified())
        self.assertEqual(len(v._undo_stack), 1)
        first = utils.qpixmap_to_pil(v._pixmap)

        v._saved_key = v._pixmap.cacheKey()
        v._on_next()
        self.assertEqual(Path(v._current_file).name, "b.png")
        v._actions["repeat_color"].trigger()
        self.assertEqual(difference(first, utils.qpixmap_to_pil(v._pixmap)), 0)

    def test_cancelling_the_panel_changes_nothing(self):
        v = self.open(self.photo())
        v._actions["filters"].trigger()
        v._color_panel.set_edit({"filter": "noir"})
        v._update_color_preview()
        QTest.keyClick(v, Qt.Key.Key_Escape)
        self.assertFalse(v._color_panel.isVisible())
        self.assertIsNone(v._canvas._preview)
        self.assertFalse(v._is_modified())
        self.assertEqual(v._undo_stack, [])
        self.assertTrue(v._actions["save"].isEnabled())

    def test_panel_copes_with_unusual_images(self):
        Image.new("RGBA", (1, 1), "red").save(self.dir / "dot.png")
        Image.new("RGB", (9000, 2), "red").save(self.dir / "line.png")
        Image.new("RGBA", (40, 40), (0, 0, 0, 0)).save(self.dir / "clear.png")
        self.animation("anim.gif")
        for name in ("dot.png", "line.png", "clear.png", "anim.gif"):
            with self.subTest(name):
                v = self.open(self.dir / name)
                v._open_color_panel("filters")
                v._color_panel._on_auto()
                v._color_panel.set_edit({"adjust": {"blur": 100, "sharpness": 100, "tint": 9}, "filter": "cool"})
                v._update_color_preview()
                v._on_color_apply()
                self.assertTrue(v._is_modified())

    def test_opening_another_image_closes_the_panel(self):
        v = self.open(self.photo("a.jpg"))
        v._open_color_panel("adjust")
        v.open_file(str(self.photo("b.jpg")))
        self.assertFalse(v._color_panel.isVisible())
        self.assertIsNone(v._color_source)

    # ── Filters ──────────────────────────────────────────────────────

    def cube(self, name, text):
        (self.dir / name).write_text(text, encoding="utf-8")
        return str(self.dir / name)

    def test_cube_files_load(self):
        gray = Image.new("RGBA", (4, 4), (255, 128, 0, 200))
        corners = [(b, g, r) for b in (0, 1) for g in (0, 1) for r in (0, 1)]  # red changes fastest
        rows = "\n".join(f"{b} {g} {r}" for b, g, r in corners)               # …and swaps with blue
        swap = color.read_cube(self.cube("swap.cube", f'# note\nTITLE "Swap"\nLUT_3D_SIZE 2\n\n{rows}\n'))
        self.assertEqual(swap.apply(gray).getpixel((0, 0)), (0, 128, 255, 200))
        self.assertEqual(swap.apply(gray, 0).getpixel((0, 0)), (255, 128, 0, 200))
        self.assertEqual(swap.apply(gray, 50).getpixel((0, 0))[1:], (128, 127, 200))
        invert = color.read_cube(self.cube("invert.cube", "LUT_1D_SIZE 2\n1 1 1\n0 0 0\n"))
        self.assertEqual(invert.apply(gray).getpixel((0, 0)), (0, 127, 255, 200))
        half = color.read_cube(self.cube("half.cube", "LUT_1D_SIZE 2\nDOMAIN_MAX 0.5 0.5 0.5\n0 0 0\n1 1 1\n"))
        self.assertEqual(half.apply(gray).getpixel((0, 0)), (255, 255, 0, 200))

    def test_bad_cube_files_are_refused(self):
        for text in ("", "hello", "LUT_3D_SIZE 2\n0 0 0\n", "LUT_3D_SIZE x\n", "LUT_3D_SIZE 200\n0 0 0\n",
                     "LUT_1D_SIZE 2\n0 0\n1 1 1\n", "LUT_1D_SIZE 2\n0 0 nan\n1 1 1\n",
                     "LUT_1D_SIZE 2\nDOMAIN_MIN 1 1 1\nDOMAIN_MAX 0 0 0\n0 0 0\n1 1 1\n"):
            with self.subTest(text), self.assertRaises(ValueError):
                color.read_cube(self.cube("bad.cube", text))
        with self.assertRaises(ValueError):
            color.read_cube(str(self.dir / "missing.cube"))

    def test_added_filters_are_kept_and_can_be_removed(self):
        path = self.cube("My Look.cube", "LUT_1D_SIZE 2\n1 1 1\n0 0 0\n")
        v = self.open(self.photo())
        v._open_color_panel("filters")
        with mock.patch.object(QFileDialog, "getOpenFileNames", staticmethod(lambda *a: ([path], ""))):
            v._color_panel._on_add()
            v._color_panel._on_add()  # again: no second copy
        self.assertEqual(color.available_filters()[-1], ("My Look.cube", "My Look"))
        self.assertEqual(len(os.listdir(color.filters_folder())), 1)
        self.assertEqual(v._color_panel.edit(), {"filter": "My Look.cube", "strength": 100})
        os.remove(path)  # the copy is independent of the original
        v._on_color_apply()
        self.assertTrue(v._is_modified())
        v._open_color_panel("filters")
        v._color_panel._on_last()
        v._color_panel._on_remove()
        self.assertEqual(os.listdir(color.filters_folder()), [])
        v._close_color_panel()
        self.dialogs.clear()
        v._on_repeat_color()  # its filter is gone: say so and change nothing
        self.assertEqual([kind for kind, _ in self.dialogs], ["warning"])
        self.assertEqual(len(v._undo_stack), 1)

    # ── Color profiles ───────────────────────────────────────────────

    def test_wide_gamut_photos_are_converted_and_saved_as_srgb(self):
        p3 = QColorSpace(QColorSpace.NamedColorSpace.DisplayP3)
        for name in ("p3.png", "p3.jpg"):
            with self.subTest(name):
                Image.new("RGB", (40, 30), (200, 100, 100)).save(
                    self.dir / name, icc_profile=bytes(p3.iccProfile()), quality=100)
                pixmap, _ = utils.load_image(str(self.dir / name))
                shown = pixmap.toImage().pixelColor(5, 5).getRgb()[:3]
                for value, expected in zip(shown, (215, 93, 97)):  # from LittleCMS
                    self.assertAlmostEqual(value, expected, delta=2)
                out = str(self.dir / ("saved-" + name))
                utils.save_image(pixmap, out, 100, metadata_from=str(self.dir / name))
                again = utils.load_image(out)[0].toImage().pixelColor(5, 5).getRgb()[:3]
                for value, expected in zip(again, shown):  # not converted twice
                    self.assertAlmostEqual(value, expected, delta=2)

    def test_ordinary_and_unreadable_profiles_are_left_alone(self):
        srgb = bytes(QColorSpace(QColorSpace.NamedColorSpace.SRgb).iccProfile())
        for profile in (srgb, b"not a profile" * 20):
            path = str(self.dir / "photo.png")
            Image.new("RGB", (40, 30), (200, 100, 100)).save(path, icc_profile=profile)
            pixmap, _ = utils.load_image(path)
            self.assertEqual(pixmap.toImage().pixelColor(5, 5).getRgb()[:3], (200, 100, 100))
            utils.save_image(pixmap, path, metadata_from=path)
            with Image.open(path) as im:
                self.assertEqual(im.info["icc_profile"], profile)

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

    def test_matching_brings_images_together(self):
        m = mosaic.Mosaic(800, 400)
        m.spacing = 0
        for name, shade in (("dark blue", "#203060"), ("light orange", "#e0b080")):
            m.add_image(solid(400, 400, shade), name)

        def gap():
            image = mosaic.render(m)
            left, right = image.pixelColor(100, 200), image.pixelColor(700, 200)
            return sum(abs(a - b) for a, b in zip(left.getRgb(), right.getRgb()))
        before = gap()
        m.match = 50
        halfway = gap()
        m.match = 100
        self.assertLess(gap(), halfway)
        self.assertLess(halfway, before)

    def test_wallpaper_colors_are_undoable_and_exported(self):
        v = self.open(self.photo())
        maker = v._wallpaper_maker()
        maker.show()
        maker.add_images([(solid(300, 200), "one"), (solid(200, 300, "blue"), "two")])
        plain = mosaic.render(maker.mosaic)
        maker._on_filter(maker._filter_combo.findData("bw"))
        maker._match.setValue(0)
        maker._on_color("match", 60)
        app.processEvents()
        x, y = maker.mosaic.width // 4, maker.mosaic.height // 4
        r, g, b, _ = mosaic.render(maker.mosaic).pixelColor(x, y).getRgb()
        self.assertEqual((r, g), (g, b))
        self.assertEqual(maker._match.value(), 60)
        maker._on_undo()
        maker._on_undo()
        self.assertEqual(mosaic.render(maker.mosaic), plain)
        self.assertEqual(maker._filter_combo.currentText(), "None")
        maker._on_redo()
        self.assertEqual(maker._filter_combo.currentText(), "Black & White")
        maker._on_new()
        self.assertIsNone(maker.mosaic.filter)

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
