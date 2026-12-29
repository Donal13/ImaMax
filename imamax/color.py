"""Color tools: adjustments, filters (built-in looks and .cube files) and
matching the colors of several images.

Works on RGBA Pillow images and has no widget code. Blur and sharpness are
measured in pixels of the full image; a preview says how it is scaled, so it
looks like the full-size result.

A color edit is a plain dict — {"adjust": {...}, "filter": id, "strength": n} —
so the last one can be stored in the settings and repeated on another image.
"""

import math
import os
import shutil
from array import array
from functools import lru_cache

from PIL import Image, ImageFilter, ImageStat
from PyQt6.QtCore import QStandardPaths

# Every adjustment is a slider position: -100…100, or 0…100 for the last two
ADJUSTMENTS = ("exposure", "brightness", "contrast", "highlights", "shadows",
               "temperature", "tint", "saturation", "vibrance", "sharpness", "blur")
_TONE = ADJUSTMENTS[:7]     # handled by one lookup table per channel

LUT_SIZE = 33               # grid points per axis for the built-in looks
MAX_CUBE_SIZE = 65          # the largest table Pillow accepts
MAX_CUBE_BYTES = 64 * 1024 * 1024


def _clamp(v, lo=0.0, hi=1.0):
    return lo if v < lo else hi if v > hi else v


def _luma(r, g, b):
    return 0.299 * r + 0.587 * g + 0.114 * b


def _to_linear(v):
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _from_linear(v):
    return v * 12.92 if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def _table(size, values):
    """A Pillow 3D lookup table. As an array it takes an eighth of a list's memory."""
    lut = ImageFilter.Color3DLUT(size, values)
    lut.table = array("f", lut.table)
    return lut


def _generate(size, shade):
    return _table(size, ImageFilter.Color3DLUT.generate(size, shade).table)


# ── Tone curves ──────────────────────────────────────────────────────
# All map 0–1 to 0–1 and never decrease, so no setting turns tones inside out,
# and brightening compresses highlights gradually instead of cutting them off.

def _gain(v, k):
    """Scale the light by `k`; gains above 1 roll off towards white."""
    x = _to_linear(v)
    return _from_linear(x * k if k <= 1 else 1 - (1 - x) ** k)


def _contrast(v, amount):
    if amount > 0:
        g = 2.2 * amount
        return 0.5 + 0.5 * math.tanh(g * (2 * v - 1)) / math.tanh(g)
    return 0.5 + (v - 0.5) * (1 + 0.75 * amount)


def _balance_gains(temperature, tint):
    """Light gains per channel for a warmer / more magenta image, at constant luminance."""
    r, g, b = 2 ** (0.5 * temperature), 2 ** (-0.35 * tint), 2 ** (-0.5 * temperature)
    luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return r / luminance, g / luminance, b / luminance


def _tone(v, a, gain):
    """One channel value (0–1) through the tone settings `a` (each -1…1)."""
    v = _clamp(_gain(v, gain))
    v = v ** (2 ** -a["brightness"])
    h, s = a["highlights"], a["shadows"]
    v += h * (1 if h > 0 else 2) * v ** 3 * (1 - v)
    v += s * (2 if s > 0 else 1) * (1 - v) ** 3 * v
    if a["contrast"]:
        v = _contrast(v, a["contrast"])
    return _clamp(v)


def _tone_tables(values):
    a = {k: values.get(k, 0) / 100 for k in _TONE}
    exposure = 2 ** (2 * a["exposure"])
    table = []
    for balance in _balance_gains(a["temperature"], a["tint"]):
        table += [round(255 * _tone(i / 255, a, exposure * balance)) for i in range(256)]
    return table + list(range(256))  # alpha stays as it is


@lru_cache(maxsize=4)
def _saturation_lut(saturation, vibrance):
    s, v = saturation / 100, vibrance / 100

    def shade(r, g, b):
        y = _luma(r, g, b)
        # Vibrance mostly moves dull colors; vivid ones are left alone
        k = (1 + s) * (1 + v * (1 - (max(r, g, b) - min(r, g, b))))
        return y + (r - y) * k, y + (g - y) * k, y + (b - y) * k
    return _generate(LUT_SIZE, shade)


# ── Adjustments ──────────────────────────────────────────────────────

def blur_radius(amount, longest):
    """Blur radius in pixels: up to 1% of the image's longest side."""
    return amount / 100 * longest / 100


def apply_adjustments(image, values, longest=None, scale=1.0):
    """Apply slider positions (see ADJUSTMENTS; missing ones count as 0).

    For a preview, `longest` is the longest side of the full image and `scale`
    the size of `image`'s pixels relative to it.
    """
    longest = longest or max(image.size)
    if any(values.get(k) for k in _TONE):
        image = image.point(_tone_tables(values))
    if values.get("saturation") or values.get("vibrance"):
        image = image.filter(_saturation_lut(values.get("saturation", 0), values.get("vibrance", 0)))
    if values.get("sharpness"):
        alpha = image.getchannel("A")
        radius = max(0.8, longest / 2000) * scale
        image = image.filter(ImageFilter.UnsharpMask(radius, round(2 * values["sharpness"]), 0))
        image.putalpha(alpha)
    if values.get("blur"):
        image = image.filter(ImageFilter.GaussianBlur(blur_radius(values["blur"], longest) * scale))
    return image


def _thumbnail(image, size):
    image = image.copy()
    image.thumbnail((size, size), Image.Resampling.BILINEAR)
    return image


def _percentile(histogram, share):
    target, seen = share * sum(histogram), 0
    for i, n in enumerate(histogram):
        seen += n
        if seen >= target:
            return i / 255
    return 1.0


def auto_adjustments(image):
    """Slider positions that give an image fuller tones, less haze and less of a color cast."""
    small = _thumbnail(image, 256)
    visible = small.getchannel("A").point([0] * 128 + [255] * 128)
    histogram = small.convert("RGB").convert("L").histogram(visible)
    if not sum(histogram):
        return {}
    low, mid, high = (_percentile(histogram, p) for p in (0.005, 0.5, 0.995))
    if high - low < 0.02:
        return {}  # one flat color: nothing to go by

    # Search for the gentlest settings that use the full range of tones and
    # bring the middle a little closer to a medium gray
    aim = mid + 0.35 * (0.45 - mid)
    a = dict.fromkeys(_TONE, 0.0)
    best = None
    for exposure in range(-40, 65, 5):
        gain = 2 ** (2 * exposure / 100)
        for contrast in range(-10, 85, 5):
            for brightness in range(-40, 45, 5):
                a.update(contrast=contrast / 100, brightness=brightness / 100)
                lo, md, hi = (_tone(v, a, gain) for v in (low, mid, high))
                effort = (exposure ** 2 + contrast ** 2 + brightness ** 2) / 10000
                cost = (max(0, lo - 0.03) ** 2 + max(0, 0.95 - hi) ** 2 + (md - aim) ** 2
                        + 0.015 * effort)
                if best is None or cost < best[0]:
                    best = cost, exposure, contrast, brightness
    values = dict(zip(("exposure", "contrast", "brightness"), best[1:]))

    pixels = _thumbnail(image, 64).tobytes()
    light, neutrals, count, chroma = [0.0, 0.0, 0.0], 0, 0, 0.0
    for i in range(0, len(pixels), 4):
        r, g, b, alpha = pixels[i:i + 4]
        if alpha < 128:
            continue
        count += 1
        brightest = max(r, g, b)
        spread = brightest - min(r, g, b)
        chroma += spread / 255
        if spread < 0.25 * brightest and 50 < _luma(r, g, b) < 235:
            neutrals += 1
            for c, value in enumerate((r, g, b)):
                light[c] += _to_linear(value / 255)
    if count and chroma / count > 0.02:  # not a black-and-white picture
        values["vibrance"] = round(_clamp((0.3 - chroma / count) * 80, 0, 20))
        if neutrals > count / 10:
            # Near-gray areas show the color cast. Only undo part of it: evening
            # light is meant to be warm
            r, g, b = light
            values["temperature"] = round(_clamp(-50 * math.log2(r / b), -35, 35))
            values["tint"] = round(_clamp(50 * math.log2(g / math.sqrt(r * b)) / 0.35, -20, 20))
    return {k: v for k, v in values.items() if abs(v) >= 4}


# ── Filters ──────────────────────────────────────────────────────────

class Filter:
    """A color look: per-channel curves and / or a 3D table."""

    def __init__(self, filter_id, name, lut=None, curves=None):
        self.id = filter_id
        self.name = name
        self._lut = lut
        self._curves = curves + list(range(256)) if curves else None

    def apply(self, image, strength=100):
        if strength <= 0:
            return image
        out = image
        if self._curves:
            out = out.point(self._curves)
        if self._lut:
            out = out.filter(self._lut)
        return out if strength >= 100 else Image.blend(image, out, strength / 100)


def _saturate(rgb, k):
    y = _luma(*rgb)
    return [y + (c - y) * k for c in rgb]


def _rebalance(rgb, temperature):
    return [_gain(c, k) for c, k in zip(rgb, _balance_gains(temperature, 0))]


def _vivid(*rgb):
    return _saturate([_contrast(c, 0.3) for c in rgb], 1.3)


def _warm(*rgb):
    return _saturate(_rebalance(rgb, 0.45), 1.05)


def _cool(*rgb):
    return _rebalance(rgb, -0.45)


def _faded_film(*rgb):
    r, g, b = _saturate(rgb, 0.78)
    return 0.09 + 0.86 * r, 0.085 + 0.85 * g, 0.12 + 0.76 * b


def _teal_orange(*rgb):
    y = _luma(*rgb)
    r, g, b = [_contrast(c, 0.2) for c in rgb]
    shift = 0.36 * (y - 0.45) * 4 * y * (1 - y)  # black and white stay neutral
    lift = 0.10 * (1 - y) * 4 * y * (1 - y)
    return r + shift, g + 0.15 * shift + 0.35 * lift, b - shift + 0.3 * lift


def _sepia(*rgb):
    y = _contrast(_luma(*rgb), 0.1)
    return y ** 0.82, y ** 1.02 * 0.95, y ** 1.3 * 0.82


def _black_white(r, g, b):
    return (_contrast(0.34 * r + 0.52 * g + 0.14 * b, 0.15),) * 3


def _noir(r, g, b):
    return (_contrast((0.45 * r + 0.45 * g + 0.10 * b) ** 1.25, 0.65),) * 3


_LOOKS = {
    "vivid": ("Vivid", _vivid),
    "warm": ("Warm", _warm),
    "cool": ("Cool", _cool),
    "faded": ("Faded Film", _faded_film),
    "teal-orange": ("Teal & Orange", _teal_orange),
    "sepia": ("Sepia", _sepia),
    "bw": ("Black & White", _black_white),
    "noir": ("Noir", _noir),
}


def read_cube(path):
    """Load a .cube file (1D or 3D). Raises ValueError with a readable message."""
    name = os.path.splitext(os.path.basename(path))[0]
    size_1d = size_3d = 0
    low, high = [0.0] * 3, [1.0] * 3
    rows = []
    try:
        if os.path.getsize(path) > MAX_CUBE_BYTES:
            raise ValueError("the file is too large.")
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                words = line.split("#", 1)[0].split()
                if not words:
                    continue
                key = words[0].upper()
                if key == "LUT_3D_SIZE":
                    size_3d = int(words[1])
                elif key == "LUT_1D_SIZE":
                    size_1d = int(words[1])
                elif key == "DOMAIN_MIN":
                    low = [float(w) for w in words[1:4]]
                elif key == "DOMAIN_MAX":
                    high = [float(w) for w in words[1:4]]
                elif key in ("LUT_3D_INPUT_RANGE", "LUT_1D_INPUT_RANGE"):
                    low, high = [float(words[1])] * 3, [float(words[2])] * 3
                elif not key[0].isalpha():
                    rows.append((float(words[0]), float(words[1]), float(words[2])))
    except OSError as e:
        raise ValueError(e.strerror or str(e)) from e
    except (IndexError, ValueError) as e:
        if "too large" in str(e):
            raise
        raise ValueError("it isn't a valid .cube file.") from e

    if len(low) != 3 or len(high) != 3 or any(h <= l for l, h in zip(low, high)):
        raise ValueError("its input range makes no sense.")
    if not all(math.isfinite(v) for row in rows for v in row):
        raise ValueError("it contains invalid numbers.")
    if size_3d > MAX_CUBE_SIZE:
        raise ValueError(f"its table is larger than {MAX_CUBE_SIZE} points per side.")
    if size_3d < 2 and size_1d < 2:
        raise ValueError("it isn't a valid .cube file.")
    if len(rows) != (size_3d ** 3 if size_3d else size_1d):
        raise ValueError("it is incomplete.")

    def position(i, c):
        """Where 8-bit value i of channel c falls in the table, 0–1."""
        return _clamp((i / 255 - low[c]) / (high[c] - low[c]))

    if size_3d:
        curves = None
        if low != [0.0] * 3 or high != [1.0] * 3:
            curves = [round(255 * position(i, c)) for c in range(3) for i in range(256)]
        lut = _table(size_3d, [v for row in rows for v in row])
        return Filter(os.path.basename(path), name, lut, curves)

    curves = []
    for c in range(3):
        for i in range(256):
            x = position(i, c) * (size_1d - 1)
            j = min(int(x), size_1d - 2)
            v = rows[j][c] + (rows[j + 1][c] - rows[j][c]) * (x - j)
            curves.append(round(255 * _clamp(v)))
    return Filter(os.path.basename(path), name, curves=curves)


def filters_folder():
    """Where added .cube files are kept (~/.config/ImaMax/filters on Linux)."""
    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericConfigLocation)
    return os.path.join(base, "ImaMax", "filters")


def is_user_filter(filter_id):
    return bool(filter_id) and filter_id.lower().endswith(".cube")


def available_filters():
    """[(id, name)]: the built-in looks, then the user's .cube files."""
    found = [(key, name) for key, (name, _look) in _LOOKS.items()]
    try:
        files = sorted((f for f in os.listdir(filters_folder()) if is_user_filter(f)), key=str.lower)
    except OSError:
        files = []
    return found + [(f, os.path.splitext(f)[0]) for f in files]


@lru_cache(maxsize=None)
def _look(filter_id):
    name, look = _LOOKS[filter_id]
    return Filter(filter_id, name, _generate(LUT_SIZE, look))


@lru_cache(maxsize=16)
def _cube(path, _modified):
    return read_cube(path)


def get_filter(filter_id):
    """The Filter for an id. Raises ValueError with a readable message."""
    if filter_id in _LOOKS:
        return _look(filter_id)
    path = os.path.join(filters_folder(), os.path.basename(str(filter_id)))
    try:
        modified = os.path.getmtime(path)
    except OSError:
        raise ValueError("it is no longer in your filters.") from None
    return _cube(path, modified)


def add_filter_file(path):
    """Copy a .cube file into the user's filters; returns its id. Raises ValueError."""
    read_cube(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    folder = filters_folder()
    try:
        os.makedirs(folder, exist_ok=True)
        with open(path, "rb") as f:
            data = f.read()
        n = 1
        while True:
            filter_id = f"{stem}.cube" if n == 1 else f"{stem} ({n}).cube"
            target = os.path.join(folder, filter_id)
            if not os.path.exists(target):
                shutil.copyfile(path, target)
                return filter_id
            with open(target, "rb") as f:
                if f.read() == data:
                    return filter_id  # added before
            n += 1
    except OSError as e:
        raise ValueError(e.strerror or str(e)) from e


def remove_filter(filter_id):
    """Delete one of the user's added filters (never the file it came from)."""
    if is_user_filter(filter_id):
        os.remove(os.path.join(filters_folder(), os.path.basename(filter_id)))


# ── Edits ────────────────────────────────────────────────────────────

def apply_edit(image, edit, longest=None, scale=1.0):
    """Run a color edit (longest, scale: see apply_adjustments). Raises ValueError
    if its filter can't be loaded."""
    image = apply_adjustments(image, edit.get("adjust") or {}, longest, scale)
    if edit.get("filter"):
        image = get_filter(edit["filter"]).apply(image, edit.get("strength", 100))
    return image


def clean_edit(data):
    """A valid edit from stored settings, dropping anything unusable; {} if nothing is left."""
    if not isinstance(data, dict):
        return {}
    edit = {}
    adjust = data.get("adjust")
    if isinstance(adjust, dict):
        kept = {}
        for k in ADJUSTMENTS:
            v = adjust.get(k)
            if isinstance(v, (int, float)) and math.isfinite(v):
                lo = 0 if k in ("sharpness", "blur") else -100
                v = round(_clamp(v, lo, 100))
                if v:
                    kept[k] = v
        if kept:
            edit["adjust"] = kept
    strength = data.get("strength", 100)
    if not isinstance(strength, (int, float)) or not math.isfinite(strength):
        strength = 100
    if isinstance(data.get("filter"), str) and data["filter"] and strength > 0:
        edit["filter"] = data["filter"]
        edit["strength"] = round(_clamp(strength, 0, 100))
    return edit


# ── Matching several images ──────────────────────────────────────────

def image_tone(image):
    """(brightness, blue, red, colorfulness): the overall look of an image, or
    None if it is fully transparent. Blue and red are 0 for neutral colors."""
    small = _thumbnail(image, 64)
    visible = small.getchannel("A").point([0] * 128 + [255] * 128)
    if visible.getbbox() is None:
        return None
    stat = ImageStat.Stat(small.convert("RGB").convert("YCbCr"), visible)
    y, cb, cr = stat.mean
    _, sb, sr = stat.stddev
    return (round(y / 255, 3), round((cb - 128) / 255, 3), round((cr - 128) / 255, 3),
            round(math.hypot(sb, sr) / 255, 3))


def average_tone(tones):
    return tuple(round(sum(t[i] for t in tones) / len(tones), 3) for i in range(4))


@lru_cache(maxsize=256)
def match_filter(tone, target):
    """A Filter giving an image of `tone` the look of `target`."""
    y, cb, cr, spread = tone
    ty, tcb, tcr, tspread = target
    # Meet the shared brightness only partway: a night shot shouldn't become day
    goal = _clamp(y + 0.6 * (ty - y), 0.02, 0.98)
    gamma = _clamp(math.log(goal) / math.log(_clamp(y, 0.02, 0.98)), 0.55, 1.8)
    k = _clamp(tspread / spread, 0.6, 1.5) if spread > 0.01 else 1.0
    shift_b, shift_r = tcb - cb * k, tcr - cr * k

    def shade(r, g, b):
        v = _luma(r, g, b)
        w = 1 - (2 * v - 1) ** 4  # black and white stay neutral
        blue = (b - v) * 0.564 * k + shift_b * w
        red = (r - v) * 0.713 * k + shift_r * w
        v = _clamp(v) ** gamma
        return v + 1.403 * red, v - 0.344 * blue - 0.714 * red, v + 1.773 * blue
    return Filter("match", "Match", _generate(17, shade))
