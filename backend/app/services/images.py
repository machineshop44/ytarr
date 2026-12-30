"""Artwork helpers: Plex-shaped (2:3) posters from square avatars / 16:9 thumbnails."""

from __future__ import annotations

import io
import logging
import secrets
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


MAX_UPLOAD_BYTES = 10 * 1024 * 1024
_MAX_PIXELS = 40_000_000
_ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP"}


def save_custom_poster(data: bytes, dest: Path, *, portrait: bool = True) -> Path:
    """Re-encode an uploaded image as a clean JPEG at ``dest``. Raises ValueError."""
    from PIL import Image, ImageOps

    if not data:
        raise ValueError("The image is empty")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("Images must be 10 MB or smaller")
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in _ALLOWED_FORMATS:
                raise ValueError("Use a JPEG, PNG, WebP, GIF or BMP image")
            if im.width * im.height > _MAX_PIXELS:
                raise ValueError("That image is too large")
            im.seek(0)
            rgb = ImageOps.exif_transpose(im).convert("RGB")
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValueError("That file is not a readable image") from exc
    rgb.thumbnail((1600, 2400), Image.LANCZOS)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.stem}.{secrets.token_hex(4)}.jpg")
    try:
        rgb.save(tmp, "JPEG", quality=90)
        if portrait:
            make_portrait_poster(tmp)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest

def trim_letterbox(data: bytes) -> bytes:
    """Cut the black bars off YouTube's 4:3 hqdefault thumbnails."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            target = int(round(w * 9 / 16))
            if target >= h:
                return data
            top = (h - target) // 2
            out = io.BytesIO()
            im.convert("RGB").crop((0, top, w, top + target)).save(out, "JPEG", quality=92)
            return out.getvalue()
    except Exception:  # noqa: BLE001
        return data