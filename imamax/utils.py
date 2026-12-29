"""Shared helpers: image loading and saving, color profiles, PIL/Qt conversion,
sorting, paste-to-side compositing, resizing and zoom steps."""

import io
import os
import re
from pathlib import Path

from PyQt6.QtCore import QBuffer, QIODevice, QRect, QSaveFile, QSize, Qt
from PyQt6.QtGui import (
    QColor, QColorSpace, QGuiApplication, QImage, QImageReader, QImageWriter, QPainter, QPixmap,
)
from PIL import Image, ImageOps, features

SUPPORTED_FORMATS = (
    ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tiff", ".tif",
    ".webp", ".ico", ".ppm", ".pgm", ".pbm", ".xbm", ".xpm", ".svg", ".jfif",
)

# Written with Pillow, which can carry the photo's metadata across
_PILLOW_WRITERS = {
    ".jpg": "JPEG", ".jpeg": "JPEG", ".jfif": "JPEG", ".png": "PNG",
    ".webp": "WEBP", ".tif": "TIFF", ".tiff": "TIFF",
}
if "avif" in features.modules and features.check("avif"):  # Pillow 11.3+
    SUPPORTED_FORMATS += (".avif",)
    _PILLOW_WRITERS[".avif"] = "AVIF"

LOSSY_FORMATS = (".jpg", ".jpeg", ".jfif", ".webp", ".avif")
_ALPHA_FORMATS = (".png", ".webp", ".avif", ".tif", ".tiff", ".ico", ".xpm")

OPEN_FILTER = "Images (" + " ".join("*" + ext for ext in SUPPORTED_FORMATS) + ");;All Files (*)"
SAVE_FILTERS = ("PNG (*.png)", "JPEG (*.jpg *.jpeg)", "WebP (*.webp)", "TIFF (*.tiff *.tif)",
                "BMP (*.bmp)", "All Files (*)")

# Qt refuses images over 256 MB in memory by default: a 108 MP phone photo needs 430
QImageReader.setAllocationLimit(2048)


def natural_key(path):
    """Sort key that orders img2.png before img10.png."""
    name = Path(path).name.lower()
    return [int(part) if part.isdecimal() else part for part in re.split(r"(\d+)", name)]


# ── Color profiles ───────────────────────────────────────────────────
# Images are converted to sRGB as they load, so wide-gamut photos show their
# real colors and images from different sources can be combined.

_SRGB = QColorSpace(QColorSpace.NamedColorSpace.SRgb)


def _is_srgb(space):
    """sRGB, or so close (a PNG that only says "gamma 2.2") that it's meant to be."""
    if space == _SRGB:
        return True
    return (space.primaries() == QColorSpace.Primaries.SRgb
            and space.transferFunction() == QColorSpace.TransferFunction.Gamma
            and abs(space.gamma() - 2.2) < 0.05)


def _to_srgb(image):
    space = image.colorSpace()
    if not space.isValid() or _is_srgb(space):
        return image
    converted = image.convertedToColorSpace(_SRGB)
    return image if converted.isNull() else converted


def _saved_profile(profile):
    """The profile to embed when saving an image whose file had `profile`."""
    space = QColorSpace.fromIccProfile(profile)
    if space.isValid() and not _is_srgb(space):
        return bytes(_SRGB.iccProfile())  # load_image() converted the pixels
    return profile


def load_image(filepath):
    """Load an image respecting EXIF orientation and its color profile.

    Returns (pixmap, is_animated); pixmap is null on failure.
    """
    reader = QImageReader(filepath)
    reader.setAutoTransform(True)
    is_animated = reader.supportsAnimation() and reader.imageCount() > 1
    image = reader.read()
    if not image.isNull():
        return QPixmap.fromImage(_to_srgb(image)), is_animated
    # Pillow reads some files Qt can't (which ones depends on Qt's plugins)
    try:
        with Image.open(filepath) as im:
            # Shown as a still, but saving must know there are more frames
            is_animated = getattr(im, "is_animated", False)
            image = pil_to_qimage(ImageOps.exif_transpose(im))
            if im.info.get("icc_profile") and im.mode in _PROFILE_MODES:
                image.setColorSpace(QColorSpace.fromIccProfile(im.info["icc_profile"]))
            return QPixmap.fromImage(_to_srgb(image)), is_animated
    except Exception:  # Pillow raises many types on damaged files
        return QPixmap(), False


# ── Saving ───────────────────────────────────────────────────────────

# EXIF tags worth keeping: description, make, model, software, date, artist,
# copyright, and the camera-settings and GPS blocks. The rest (orientation,
# strip offsets…) describes the old pixels and would be wrong for the new ones.
_KEPT_EXIF = {270, 271, 272, 305, 306, 315, 33432, 0x8769, 0x8825}

# Images whose profile still describes them once they are RGB
_PROFILE_MODES = ("RGB", "RGBA", "P")


def can_save(path):
    """Can this file type be written?"""
    ext = os.path.splitext(path)[1].lower()
    return ext in _PILLOW_WRITERS or ext[1:].encode() in [
        bytes(f) for f in QImageWriter.supportedImageFormats()]


def save_filter_for(path):
    """The SAVE_FILTERS entry matching a file name."""
    ext = os.path.splitext(path)[1].lower()
    return next((f for f in SAVE_FILTERS if ext and re.search(rf"\*{re.escape(ext)}\b", f)),
                SAVE_FILTERS[-1])


def with_image_suffix(path, name_filter):
    """`path`, plus the chosen filter's extension if it doesn't end in an image type."""
    ext = os.path.splitext(path)[1].lower()
    if ext in SUPPORTED_FORMATS or can_save(path):
        return path
    match = re.search(r"\*(\.\w+)", name_filter)
    return path + (match.group(1) if match else ".png")


def _source_metadata(source, size):
    """Pillow save options carrying over EXIF and colour profile from `source`."""
    options = {}
    try:
        with Image.open(source) as im:
            if im.info.get("icc_profile") and im.mode in _PROFILE_MODES:
                options["icc_profile"] = _saved_profile(im.info["icc_profile"])
            exif = im.getexif()
            for tag in list(exif):
                if tag not in _KEPT_EXIF:
                    del exif[tag]
            if len(exif):
                details = exif.get_ifd(0x8769)
                if 40962 in details:  # recorded pixel dimensions
                    details[40962], details[40963] = size
                options["exif"] = exif.tobytes()
    except Exception:  # metadata is a bonus: never let it block a save
        pass
    return options


def save_image(pixmap, path, quality=-1, metadata_from=None):
    """Write a pixmap to `path`; the format follows the extension.

    The file is encoded in memory and swapped into place, so a failure never
    damages an existing file. Raises OSError with a readable message.
    """
    ext = os.path.splitext(path)[1].lower()
    if pixmap.hasAlphaChannel() and ext not in _ALPHA_FORMATS:
        flat = QPixmap(pixmap.size())
        flat.fill(Qt.GlobalColor.white)  # otherwise transparency turns black
        painter = QPainter(flat)
        painter.drawPixmap(0, 0, pixmap)
        painter.end()
        pixmap = flat

    if ext in _PILLOW_WRITERS:
        options = {}
        if ext in LOSSY_FORMATS and quality >= 0:
            options["quality"] = quality
        metadata = _source_metadata(metadata_from, (pixmap.width(), pixmap.height())) \
            if metadata_from else {}
        if ext in (".tif", ".tiff") and "exif" not in metadata:
            options["compression"] = "tiff_lzw"  # this writer can't embed EXIF blocks
        pil = qpixmap_to_pil(pixmap)
        if not pixmap.hasAlphaChannel():
            pil = pil.convert("RGB")
        try:
            out = io.BytesIO()
            try:
                pil.save(out, _PILLOW_WRITERS[ext], **options, **metadata)
            except Exception:
                if not metadata:
                    raise
                out = io.BytesIO()  # e.g. more EXIF than a JPEG can hold: save the picture
                pil.save(out, _PILLOW_WRITERS[ext], **options)
        except Exception as e:
            raise OSError(f"The image couldn't be encoded: {e}") from e
        data = out.getvalue()
    else:
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        writer = QImageWriter(buffer, ext[1:].encode())
        if not writer.write(pixmap.toImage()):
            raise OSError(writer.errorString())
        data = bytes(buffer.data())

    out_file = QSaveFile(path)
    out_file.setDirectWriteFallback(True)  # writable file in a read-only folder
    if (not out_file.open(QIODevice.OpenModeFlag.WriteOnly)
            or out_file.write(data) != len(data) or not out_file.commit()):
        raise OSError(out_file.errorString())


def clipboard_pixmap():
    """Image on the clipboard — or an image file copied in a file manager — as
    a QPixmap (null if there is none)."""
    clipboard = QGuiApplication.clipboard()
    pixmap = clipboard.pixmap()
    if pixmap.isNull():
        img = clipboard.image()
        if not img.isNull():
            pixmap = QPixmap.fromImage(img)
    if pixmap.isNull():
        mime = clipboard.mimeData()
        for url in mime.urls() if mime is not None else []:
            if url.isLocalFile() and url.toLocalFile().lower().endswith(SUPPORTED_FORMATS):
                pixmap, _ = load_image(url.toLocalFile())
                if not pixmap.isNull():
                    break
    return pixmap


def screen_pixel_size(screen=None):
    """Physical pixel size of `screen` (default: the primary screen)."""
    screen = screen or QGuiApplication.primaryScreen()
    if screen is None:
        return QSize(1920, 1080)
    dpr = screen.devicePixelRatio()
    size = screen.size()
    return QSize(round(size.width() * dpr), round(size.height() * dpr))


def qpixmap_to_pil(pixmap):
    image = pixmap.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    width, height = image.width(), image.height()
    ptr = image.bits()
    ptr.setsize(height * width * 4)
    return Image.frombytes("RGBA", (width, height), bytes(ptr))


def pil_to_qimage(pil_image):
    if pil_image.mode != "RGBA":
        pil_image = pil_image.convert("RGBA")
    data = pil_image.tobytes("raw", "RGBA")
    return QImage(data, pil_image.width, pil_image.height,
                  QImage.Format.Format_RGBA8888).copy()


def pil_to_qpixmap(pil_image):
    return QPixmap.fromImage(pil_to_qimage(pil_image))


def paste_layout(current_size, pasted_size, side, align, gap, scale_to_match):
    """Geometry of a paste-to-side result.

    Returns (canvas QSize, current QRect, pasted QRect). With scale_to_match
    the pasted image is scaled to the current image's height (left/right) or
    width (top/bottom).
    align: 'start' | 'center' | 'end' — cross-axis placement of the smaller image
    """
    cw, ch = current_size.width(), current_size.height()
    pw, ph = pasted_size.width(), pasted_size.height()
    horizontal = side in ("left", "right")
    if scale_to_match and pw > 0 and ph > 0:
        if horizontal:
            pw, ph = max(1, round(pw * ch / ph)), ch
        else:
            pw, ph = cw, max(1, round(ph * cw / pw))

    if horizontal:
        total_w, total_h = cw + pw + gap, max(ch, ph)
    else:
        total_w, total_h = max(cw, pw), ch + ph + gap

    def offset(size, total):
        if align == "start":
            return 0
        if align == "end":
            return total - size
        return (total - size) // 2

    if side == "left":
        pasted = QRect(0, offset(ph, total_h), pw, ph)
        current = QRect(pw + gap, offset(ch, total_h), cw, ch)
    elif side == "right":
        current = QRect(0, offset(ch, total_h), cw, ch)
        pasted = QRect(cw + gap, offset(ph, total_h), pw, ph)
    elif side == "top":
        pasted = QRect(offset(pw, total_w), 0, pw, ph)
        current = QRect(offset(cw, total_w), ph + gap, cw, ch)
    else:  # bottom
        current = QRect(offset(cw, total_w), 0, cw, ch)
        pasted = QRect(offset(pw, total_w), ch + gap, pw, ph)
    return QSize(total_w, total_h), current, pasted


def compose_side_by_side(current, pasted, side, align, gap, bg_color, scale_to_match=False):
    """Join `pasted` onto the given side of `current` (both QPixmaps).

    bg_color: (r, g, b[, a]) fill for the gap and any unmatched area
    """
    size, cur_rect, paste_rect = paste_layout(
        current.size(), pasted.size(), side, align, gap, scale_to_match)
    if paste_rect.size() != pasted.size():
        pasted = pasted.scaled(paste_rect.size(), Qt.AspectRatioMode.IgnoreAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
    result = QPixmap(size)
    result.fill(QColor(*bg_color))
    painter = QPainter(result)
    painter.drawPixmap(cur_rect.topLeft(), current)
    painter.drawPixmap(paste_rect.topLeft(), pasted)
    painter.end()
    return result


RESAMPLING = {
    "lanczos": Image.Resampling.LANCZOS,
    "bilinear": Image.Resampling.BILINEAR,
    "nearest": Image.Resampling.NEAREST,
}


def resize_pixmap(pixmap, width, height, method="lanczos"):
    """Resize with Pillow's resamplers (Lanczos is sharper than Qt's smooth scale)."""
    pil = qpixmap_to_pil(pixmap)
    return pil_to_qpixmap(pil.resize((width, height), RESAMPLING.get(method, Image.Resampling.LANCZOS)))


# Standard zoom stops (like most editors) so stepping lands on 100%, 200%…
ZOOM_LEVELS = (
    0.02, 0.03, 0.05, 0.0625, 0.0833, 0.125, 0.1667, 0.25, 0.3333, 0.5, 0.6667,
    1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 16.0, 24.0, 32.0,
)
MIN_ZOOM, MAX_ZOOM = ZOOM_LEVELS[0], ZOOM_LEVELS[-1]


def step_zoom(zoom, direction):
    """Next zoom stop above (direction > 0) or below (< 0) the current zoom."""
    if direction > 0:
        return next((z for z in ZOOM_LEVELS if z > zoom * 1.001), MAX_ZOOM)
    return next((z for z in reversed(ZOOM_LEVELS) if z < zoom / 1.001), MIN_ZOOM)
