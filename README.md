# ImaMax

A lightweight image viewer for Linux with IrfanView-style clipboard
**paste-to-side** support — press `Ctrl+Shift+V` to paste a clipboard image to
the top, bottom, left, or right of the current image — and a **Wallpaper
Maker** that grows the same idea into multi-image mosaic wallpapers sized for
your screen. Built with PyQt6 and Pillow.

## Features

- Paste-to-side compositing (the star feature) with a live preview and
  remembered settings — repeating the last paste is just `Ctrl+Shift+V`, `Enter`
- **Wallpaper Maker** (below) for mosaic wallpapers from many images
- Crop tool with edge and corner handles, drag-to-move, numeric position/size
  fields, arrow-key nudging, and auto-scroll when dragging past the edge of a
  zoomed view. Aspect-ratio presets cover photo, monitor and phone shapes —
  including **Screen** (your monitor's own ratio), 16:9, 16:10, 21:9 and
  32:9 — with a portrait/landscape swap
- Zoom at the mouse cursor (Ctrl+wheel) through standard zoom stops, sharp
  pixels from 200% up, drag-to-pan, double-click to toggle fit/100%, and a
  zoom box in the status bar
- **Adjustments and filters** (below) in a side panel, with a live histogram;
  repeat the last ones on the next image with `Shift+A`
- Rotate, flip, resize (pixels or %, Lanczos / bilinear / nearest-neighbor),
  grayscale
- Folder navigation in natural order (`img2` before `img10`), animated GIF
  playback, EXIF-aware orientation
- Undo/redo, unsaved-changes protection, safe move-to-trash
- True colors for wide-gamut photos (Display P3, Adobe RGB…): embedded color
  profiles are converted to sRGB on opening, and edited images are saved as sRGB
- Careful saving: keeps camera details (EXIF), never overwrites an animation
  with a single frame, and leaves the original intact if a save fails
- Full screen that hides everything but the image; right-click context menu
- Remembers window geometry, last folder, recent files, and view options

## Adjustments and filters

Press `A` for adjustments or `F` for filters. Both open a panel beside the
image, so you can keep zooming and panning while you work.

- **Adjust**: exposure, brightness, contrast, highlights, shadows, temperature,
  tint, vibrance, saturation, sharpness and blur. **Auto** sets the sliders
  from the image as a starting point; double-click a slider to reset it.
- **Filters**: Vivid, Warm, Cool, Faded Film, Teal & Orange, Sepia, Black &
  White and Noir, with a strength slider. *Add .cube Files…* adds any look in
  the standard `.cube` format (1D, or 3D up to 65 points per side). They are
  kept in `~/.config/ImaMax/filters`.
- The preview shows what you'll get: at 100% zoom and above, it's exact.
- `Shift+A` applies the last adjustments and filter to the image on screen, so
  a whole folder can get the same treatment.

## Wallpaper Maker

Open it with **Tools ▸ Wallpaper Maker** (`Ctrl+Shift+M`). The canvas starts
at your screen's resolution; presets cover common monitors and phones.

- **Collect images** by pressing `W` in the viewer as you browse (while
  cropping, `W` adds just the selection), with *Add Images*, by pasting, or by
  dropping files onto the canvas. From *Paste to Side*, the **Wallpaper
  Maker…** button carries the pair across.
- **Auto layout** arranges the images in rows or columns that crop them as
  little as possible, and keeps re-flowing as you add images or change the
  canvas shape — until you arrange things by hand.
- **Arrange by hand**: pick a layout template, drag the gaps between images
  to resize them, `Ctrl`+drag an image onto another to swap them or onto its
  edge to dock it there, and `Ctrl+Shift`+arrow to paste the clipboard beside
  the selected image (paste-to-side, as often as you like).
- **Frame each image**: drag to reposition it, wheel to zoom, `F` to fit the
  whole image instead of filling the cell, `R` to rotate. A warning appears
  if an image would be enlarged enough to look soft.
- **Style**: gap, outer margin, rounded corners and background color.
- **Color**: *Match* brings the images towards one brightness and color balance
  so they look like a set, and *Filter* gives them all the same look.
- **Finish**: *Set as Wallpaper* saves to `~/Pictures/Wallpapers` and applies
  it (KDE Plasma, GNOME/Cinnamon or Windows); *Save As* writes PNG, JPEG or
  WebP; *Open in Viewer* hands it to the main window for further editing.

Everything is undoable (`Ctrl+Z`), and the design stays put if you close the
window, until you quit.

## Install

```bash
git clone https://github.com/Donal13/ImaMax.git
cd ImaMax
bash install.sh
```

This adds ImaMax to your application menu and to *Open With* in your file
manager, plus an `imamax` command. It installs for your user only and doesn't
need root.

On Kubuntu, Ubuntu or Debian, install the system libraries first for the best
desktop integration (native file dialogs and theme):

```bash
sudo apt install python3-pyqt6 python3-pyqt6.qtsvg python3-pil qt6-image-formats-plugins
```

(`qt6-image-formats-plugins` lets animated WebP files play.) Without the
PyQt6 packages, the installer downloads PyQt6 and Pillow into a private
environment instead.

- **Update:** `git pull && bash install.sh`
- **Remove:** `bash install.sh --uninstall` (settings in `~/.config/ImaMax` are kept)
- **Make it the default viewer:** right-click an image ▸ *Properties* ▸ change
  the *Open with* application, or run
  `xdg-mime default ImaMax.desktop image/png image/jpeg image/webp image/gif`

If ImaMax stops starting after a distribution upgrade, run `bash install.sh`
again. It needs Python 3.9+, PyQt6 6.4+ and Pillow 9.1+.

## Run

```bash
imamax [image or folder]
```

To run it without installing: `pip install -r requirements.txt`, then
`python3 image_viewer.py [image or folder]`.

## Keyboard shortcuts

Press `F1` in the app for a searchable list.

| Key | Action |
| --- | --- |
| `Ctrl+O` | Open image |
| `Ctrl+S` / `Ctrl+Shift+S` | Save / Save As |
| `Alt+Enter` or `I` | Properties |
| `Delete` | Move to trash |
| `Ctrl+Z` / `Ctrl+Shift+Z` (or `Ctrl+Y`) | Undo / Redo |
| `Ctrl+C` | Copy (the crop selection, while cropping) |
| `Ctrl+V` | Paste (replace) |
| `Ctrl+Shift+V` | **Paste to side** |
| `Ctrl++` / `Ctrl+-` (or `+` / `-`) | Zoom in / out |
| `Ctrl+1` / `Ctrl+0` | Actual size / Fit to window |
| `F11` | Full screen |
| `C` | Crop |
| `Ctrl+Alt+I` | Resize |
| `Ctrl+L` / `Ctrl+R` | Rotate left / right |
| `H` / `V` | Flip horizontal / vertical |
| `A` / `F` | Adjustments / Filters |
| `Shift+A` | Repeat the last adjustments and filter |
| `Ctrl+Shift+M` | Wallpaper Maker |
| `W` | Add the image (or crop selection) to the wallpaper |
| `←` `→`, `Backspace` `Space` | Previous / Next image |
| `Home` / `End` | First / Last image |
| `F1` | Keyboard shortcuts |

**While cropping:** drag an edge or corner to resize, drag inside to move,
drag outside to start over; `Shift` keeps proportions; arrow keys nudge
(`Shift`: 10 px); `X` swaps portrait/landscape; `Ctrl+A` resets; `Space`+drag
or middle-drag pans; `Enter` or double-click crops; `Esc` cancels.

**While adjusting:** `Enter` applies, `Esc` cancels.

**In the Wallpaper Maker:** arrow keys select a neighboring cell;
`Ctrl+Shift`+arrow pastes beside it; `F` fit/fill, `R` rotate, `0` reset,
`+`/`-` zoom the image; `Delete` removes the cell.

**Mouse:** `Ctrl`+wheel zooms at the cursor, drag or middle-drag pans,
double-click toggles fit/100%, back/forward buttons change image.

## Code layout

```
image_viewer.py        thin launcher (kept for existing shortcuts/.desktop files)
imamax/
  main.py              QApplication setup, dark theme
  viewer.py            main window: actions, menus, toolbar, file handling
  canvas.py            image display: zoomed rendering, crop tool, panning
  widgets.py           crop options bar, status-bar zoom control
  color.py             adjustments, filters, .cube files, color matching
  color_panel.py       adjustments and filters side panel, histogram
  dialogs.py           paste-to-side, resize, shortcuts dialogs
  wallpaper.py         Wallpaper Maker window and its interactive canvas
  mosaic.py            mosaic model: split-tree layout, templates, rendering
  icons.py             built-in toolbar/menu icons (tinted to the theme)
  utils.py             image loading and saving, color profiles, compositing
  imamax.svg           application icon
install.sh             per-user installer for Linux desktops
ImaMax.desktop         menu entry (install.sh fills in the path)
tests/                 python3 -m unittest discover tests
```

## License

ImaMax is released under the [MIT License](LICENSE).
