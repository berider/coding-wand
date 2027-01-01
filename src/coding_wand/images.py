
from __future__ import annotations

import logging
from pathlib import Path

from .transport import PARTIAL_SUFFIX

log = logging.getLogger(__name__)

QUALITY = 82
METHOD = 4
LOSSY_SUFFIXES = frozenset({".jpg", ".jpeg"})
CONVERTIBLE = LOSSY_SUFFIXES | {".png", ".gif"}


def shrink(path: Path) -> tuple[Path, int] | None:
    suffix = path.suffix.lower()
    if suffix not in CONVERTIBLE:
        return None
    try:
        from PIL import Image
    except ImportError:
        log.info("Pillow is not installed; keeping %s as it arrived", path.name)
        return None

    target = path.with_suffix(".webp")
    if target.exists():
        log.info("%s already exists; keeping %s as it arrived", target.name, path.name)
        return None
    partial = target.with_name(target.name + PARTIAL_SUFFIX)
    try:
        original_size = path.stat().st_size
        with Image.open(path) as image:
            if getattr(image, "is_animated", False) or getattr(image, "n_frames", 1) > 1:
                return None
            if suffix in LOSSY_SUFFIXES:
                image.convert("RGB").save(partial, "WEBP", quality=QUALITY, method=METHOD)
            else:
                if image.mode == "P":
                    image = image.convert("RGBA" if "transparency" in image.info else "RGB")
                image.save(partial, "WEBP", lossless=True, method=METHOD)
        size = partial.stat().st_size
        if size >= original_size:
            partial.unlink()
            return None
        partial.replace(target)
    except Exception as exc:
        log.warning("could not shrink %s: %s", path.name, exc)
        partial.unlink(missing_ok=True)
        return None
    if target != path:
        path.unlink(missing_ok=True)
    log.info("shrank %s: %d -> %d bytes", path.name, original_size, size)
    return target, size
