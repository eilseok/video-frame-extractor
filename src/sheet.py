"""Contact sheet building and image statistics (Pillow)."""

from __future__ import annotations

import io
import math

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageStat

MAX_COLUMNS = 4
CELL_WIDTH = 320
LABEL_HEIGHT = 24
PADDING = 8
BACKGROUND = (18, 20, 24)
TEXT_COLOR = (240, 240, 240)
FONT_SIZE = 14


def grid_shape(count: int, max_columns: int = MAX_COLUMNS) -> tuple[int, int]:
    """Choose (columns, rows) for `count` cells: at most 4 columns, near-square."""
    if count <= 0:
        return 0, 0
    columns = min(max(1, max_columns), max(1, math.ceil(math.sqrt(count))))
    rows = math.ceil(count / columns)
    return columns, rows


def _load_font(size: int = FONT_SIZE) -> ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # older Pillow without sized default font
        return ImageFont.load_default()


def image_stats(data: bytes) -> dict:
    """Return {"width", "height", "sharpness"} for encoded image bytes.

    Sharpness is the standard deviation of a FIND_EDGES high-pass filter on the
    grayscale image (downscaled to 480 px wide so the number is comparable
    between sources). Higher = more edge energy.
    """
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        width, height = image.size
        gray = image.convert("L")
    if gray.width > 480:
        new_height = max(1, round(gray.height * 480 / gray.width))
        gray = gray.resize((480, new_height), Image.BILINEAR)
    edges = gray.filter(ImageFilter.FIND_EDGES)
    sharpness = round(float(ImageStat.Stat(edges).stddev[0]), 1)
    return {"width": width, "height": height, "sharpness": sharpness}


def build_contact_sheet(
    images: list[bytes],
    labels: list[str] | None = None,
    *,
    cell_width: int = CELL_WIDTH,
    max_columns: int = MAX_COLUMNS,
    padding: int = PADDING,
) -> tuple[bytes, dict]:
    """Compose the frame images into a labeled PNG grid.

    Returns (png_bytes, {"columns", "rows", "width", "height", "bytes"}).
    """
    if not images:
        raise ValueError("build_contact_sheet needs at least one image")
    columns, rows = grid_shape(len(images), max_columns)
    labels = list(labels or [""] * len(images))

    thumbs: list[Image.Image] = []
    for data in images:
        with Image.open(io.BytesIO(data)) as image:
            rgb = image.convert("RGB")
        if cell_width > 0 and rgb.width != cell_width:
            height = max(1, round(rgb.height * cell_width / rgb.width))
            rgb = rgb.resize((cell_width, height), Image.LANCZOS)
        thumbs.append(rgb)

    cell_width_used = max(t.width for t in thumbs)
    cell_height_used = max(t.height for t in thumbs) + LABEL_HEIGHT
    sheet_width = padding + columns * (cell_width_used + padding)
    sheet_height = padding + rows * (cell_height_used + padding)
    sheet = Image.new("RGB", (sheet_width, sheet_height), BACKGROUND)
    draw = ImageDraw.Draw(sheet)
    font = _load_font(FONT_SIZE)

    for position, thumb in enumerate(thumbs):
        row, column = divmod(position, columns)
        x = padding + column * (cell_width_used + padding)
        y = padding + row * (cell_height_used + padding)
        sheet.paste(thumb, (x, y))
        label = str(labels[position] if position < len(labels) else "")[:60]
        if label:
            draw.text((x + 2, y + thumb.height + 4), label, fill=TEXT_COLOR, font=font)

    buffer = io.BytesIO()
    sheet.save(buffer, format="PNG", optimize=True)
    data = buffer.getvalue()
    meta = {
        "columns": columns,
        "rows": rows,
        "width": sheet_width,
        "height": sheet_height,
        "bytes": len(data),
    }
    return data, meta
