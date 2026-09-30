"""Artwork helpers: Plex-shaped (2:3) posters from square avatars / 16:9 thumbnails."""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger("ytarr.images")

# Plex show / season posters are 2:3 portrait
_POSTER_RATIO = 1.5


def make_portrait_poster(src: Path, dest: Path | None = None) -> bool:
    """Pad an image onto a 2:3 canvas over a blurred copy of itself.

    No-op (returns False) when the image is already portrait-shaped or unreadable.
    """
    dest = dest or src
    try:
        from PIL import Image, ImageEnhance, ImageFilter

        with Image.open(src) as im:
            im = im.convert("RGB")
            w, h = im.size
            if w <= 0 or h <= 0 or h / w >= _POSTER_RATIO - 0.05:
                return False
            cw = max(w, 600)
            ch = int(round(cw * _POSTER_RATIO))
            # Background: cover-scaled, blurred, darkened copy
            scale = max(cw / w, ch / h)
            bg = im.resize((int(w * scale) + 1, int(h * scale) + 1), Image.LANCZOS)
            left = (bg.width - cw) // 2
            top = (bg.height - ch) // 2
            bg = bg.crop((left, top, left + cw, top + ch))
            bg = bg.filter(ImageFilter.GaussianBlur(radius=max(12, cw // 25)))
            bg = ImageEnhance.Brightness(bg).enhance(0.55)
            # Foreground: fit to width
            fg_scale = cw / w
            fg = im.resize((cw, max(1, int(h * fg_scale))), Image.LANCZOS)
            bg.paste(fg, (0, (ch - fg.height) // 2))
            tmp = dest.with_name(dest.stem + ".__ytarr__.jpg")
            bg.save(tmp, "JPEG", quality=90)
        tmp.replace(dest)
        return True
    except Exception as exc:  # noqa: BLE001
        log.debug("portrait poster failed for %s: %s", src, exc)
        return False
