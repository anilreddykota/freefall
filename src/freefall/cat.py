"""The companion at rest: an orange cat that looks out from an edge of the
screen, head and paws. Its drawing and where it sits. No Windows calls."""

from __future__ import annotations

import math

from PIL import Image, ImageDraw, ImageFilter

SIZE = (250, 130)  # the companion's window (overlay_win.py), in 96 dpi pixels
REACH = 62  # how far along the edge it needs room, from its middle
SS = 3
EDGES = ("right", "left", "top", "bottom")
FUR, DARK, CREAM = (244, 150, 72, 255), (214, 108, 38, 255), (255, 238, 218, 255)
PINK, INK, WHITE = (240, 130, 130, 255), (62, 38, 28, 255), (255, 255, 255, 255)


def snap(point, area) -> tuple[str, tuple[int, int]]:
    """(edge, the spot on it) nearest to a point. `area`: left, top, right, bottom."""
    left, top, right, bottom = area
    x, y = max(left, min(point[0], right)), max(top, min(point[1], bottom))
    gaps = {"right": right - x, "left": x - left, "top": y - top, "bottom": bottom - y}
    edge = min(EDGES, key=gaps.__getitem__)
    if edge in ("left", "right"):
        room = min(REACH, (bottom - top) // 2)
        return edge, (right if edge == "right" else left, round(max(top + room, min(y, bottom - room))))
    room = min(REACH, (right - left) // 2)
    return edge, (round(max(left + room, min(x, right - room))), bottom if edge == "bottom" else top)


def origin(edge: str, spot: tuple[int, int], width: int, height: int) -> tuple[int, int]:
    """Where the window goes, so that its side lies on that edge."""
    x, y = spot
    if edge in ("left", "right"):
        return (x - width if edge == "right" else x), y - height // 2
    return x - width // 2, (y - height if edge == "bottom" else y)


def _head(k: float, awake: bool) -> Image.Image:
    """The head, its middle in the middle."""
    n = round(110 * k)
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def at(*points):
        return [(n / 2 + x * k, n / 2 + y * k) for x, y in points]

    def oval(x, y, rx, ry, fill):
        d.ellipse([*at((x - rx, y - ry))[0], *at((x + rx, y + ry))[0]], fill=fill)

    def stroke(points, fill, width):
        d.line(at(*points), fill=fill, width=round(width * k), joint="curve")

    for s in (-1, 1):
        d.polygon(at((s * 33, -6), (s * 29, -41), (s * 5, -25)), fill=FUR)
        d.polygon(at((s * 28, -15), (s * 26, -33), (s * 12, -24)), fill=PINK)
    oval(0, 0, 36, 30, FUR)
    for x, y in ((0, -17), (-10, -18), (10, -18)):  # stripes
        stroke([(x, -28 if x == 0 else -26), (x * 0.8, y)], DARK, 4)
    for s in (-1, 1):
        for y in (-1, 7):
            stroke([(s * 35, y), (s * 26, y + 1)], DARK, 3.4)
        oval(s * 7, 12, 9.5, 8, CREAM)
        if awake:
            oval(s * 14, -2, 6, 7, WHITE)
            oval(s * 13, -1.5, 3.4, 5.4, INK)
            oval(s * 13 + 1.2, -4, 1.3, 1.6, WHITE)
        else:
            curve = [math.pi * i / 12 for i in range(13)]
            stroke([(s * 14 + 6 * math.cos(a), -1 + 4 * math.sin(a)) for a in curve], INK, 2.2)
        stroke([(s * 20, 11), (s * 42, 7)], (255, 255, 255, 230), 1.2)
        stroke([(s * 20, 15), (s * 41, 17)], (255, 255, 255, 230), 1.2)
        stroke([(0, 11), (s * 2.5, 15), (s * 7, 14.5)], INK, 1.6)
    d.polygon(at((-4, 6), (4, 6), (0, 10.5)), fill=PINK)
    return img


def _paw(k: float) -> Image.Image:
    """A paw that points up, its tip at the top."""
    w, h = round(24 * k), round(60 * k)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, w - 1, h + w], w / 2, fill=FUR)
    d.ellipse([1 * k, 0, w - 1 * k, 17 * k], fill=CREAM)
    for x in (8.5, 15.5):
        d.line([(x * k, 3 * k), (x * k, 10 * k)], fill=DARK, width=round(1.7 * k))
    d.line([(4 * k, 25 * k), (20 * k, 25 * k)], fill=DARK, width=round(3 * k))
    return img


def render(edge: str, awake: bool, phase: float, scale: float) -> Image.Image:
    """One frame, RGBA. `phase` is 0..1 of a breath."""
    k = scale * SS
    size = (round(SIZE[0] * k), round(SIZE[1] * k))
    cat = Image.new("RGBA", size, (0, 0, 0, 0))
    out = 1.5 * math.sin(2 * math.pi * phase)

    def put(part: Image.Image, x: float, y: float) -> None:
        """With its middle at (x, y); what is past the side is cut off."""
        layer = Image.new("RGBA", size, (0, 0, 0, 0))
        layer.paste(part, (round(x * k - part.width / 2), round(y * k - part.height / 2)))
        cat.alpha_composite(layer)

    head, paw = _head(k, awake), _paw(k)
    if edge in ("top", "bottom"):
        put(head, SIZE[0] / 2, SIZE[1] - 36 - out)
        for s in (-1, 1):
            put(paw, SIZE[0] / 2 + s * 27, SIZE[1] + 10)
    else:  # drawn at the right edge, the head leaning out
        put(head.rotate(16, Image.Resampling.BICUBIC), SIZE[0] - 30 - out, 52)
        side = paw.rotate(90, Image.Resampling.BICUBIC, expand=True)
        put(side, SIZE[0] - 8, 85)
        put(side, SIZE[0] - 14, 113)
    # A white rim, so it shows on any wallpaper.
    rim = cat.getchannel("A").filter(ImageFilter.GaussianBlur(1.8 * k)).point(lambda v: min(255, v * 5))
    img = Image.new("RGBA", size, (255, 255, 255, 0))
    img.putalpha(rim)
    img.alpha_composite(cat)
    img = img.resize((round(SIZE[0] * scale), round(SIZE[1] * scale)), Image.Resampling.LANCZOS)
    if edge == "left":
        return img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    return img.transpose(Image.Transpose.ROTATE_180) if edge == "top" else img
