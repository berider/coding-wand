
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
MASTERS = HERE.parent / "console" / "pagedev" / "icon-masters"
RES = HERE / "res"
DENSITIES = {"mdpi": 1.0, "hdpi": 1.5, "xhdpi": 2.0, "xxhdpi": 3.0, "xxxhdpi": 4.0}
WANTED = (("icon-any-1024.png", 48, "ic_launcher.png"), ("icon-adaptive-1024.png", 108, "ic_launcher_foreground.png"))


def main() -> None:
    for master, dp, name in WANTED:
        picture = Image.open(MASTERS / master).convert("RGB")
        for density, scale in DENSITIES.items():
            folder = RES / f"mipmap-{density}"
            folder.mkdir(parents=True, exist_ok=True)
            size = round(dp * scale)
            picture.resize((size, size), Image.LANCZOS).save(folder / name, optimize=True)
            print(density, name, size)


if __name__ == "__main__":
    main()
