
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
MASTERS = HERE / "icon-masters"
ICONS = HERE.parent / "zcb_console" / "static" / "icons"
WHOLE = (0, 0, 1024, 1024)
CLOSE = (90, 400, 690, 1000)

WANTED = [
    ("icon-any-1024.png", CLOSE, 32, "icon-32.png"),
    ("icon-any-1024.png", CLOSE, 48, "icon-48.png"),
    ("icon-any-1024.png", WHOLE, 180, "icon-180.png"),
    ("icon-any-1024.png", WHOLE, 192, "icon-192.png"),
    ("icon-any-1024.png", WHOLE, 512, "icon-512.png"),
    ("icon-maskable-1024.png", WHOLE, 512, "icon-maskable-512.png"),
]


def main() -> None:
    for master, box, size, name in WANTED:
        picture = Image.open(MASTERS / master).convert("RGB").crop(box)
        picture.resize((size, size), Image.LANCZOS).save(ICONS / name, optimize=True)
        print(name, (ICONS / name).stat().st_size)


if __name__ == "__main__":
    main()
