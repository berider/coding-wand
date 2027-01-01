import tempfile
import unittest
from pathlib import Path

from PIL import Image

from coding_wand.images import shrink
from coding_wand.transport import PARTIAL_SUFFIX


def photo(path: Path, size: tuple[int, int] = (600, 400)) -> Path:
    image = Image.new("RGB", size)
    image.putdata([
        ((x * 7 + y * 3) % 256, (x * 3) % 256, (y * 5) % 256)
        for y in range(size[1]) for x in range(size[0])
    ])
    image.save(path, "JPEG", quality=95)
    return path


class ShrinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_a_photo_becomes_a_smaller_webp_at_the_same_resolution(self) -> None:
        source = photo(self.root / "a.jpg")
        before = source.stat().st_size
        result = shrink(source)
        assert result is not None
        target, size = result
        self.assertEqual(target.name, "a.webp")
        self.assertFalse(source.exists())
        self.assertEqual(size, target.stat().st_size)
        self.assertLess(size, before)
        with Image.open(target) as converted:
            self.assertEqual(converted.size, (600, 400))
            self.assertEqual(converted.format, "WEBP")

    def test_a_screenshot_keeps_every_pixel_and_its_alpha(self) -> None:
        source = self.root / "shot.png"
        original = Image.new("RGBA", (120, 80), (0, 0, 0, 0))
        for x in range(0, 120, 2):
            for y in range(0, 80, 3):
                original.putpixel((x, y), (10, 200, 30, 255))
        original.save(source, "PNG")
        result = shrink(source)
        assert result is not None
        target, _ = result
        with Image.open(target) as converted:
            self.assertEqual(converted.mode, "RGBA")
            self.assertEqual(converted.convert("RGBA").tobytes(), original.tobytes())

    def test_an_animation_is_left_alone(self) -> None:
        source = self.root / "anim.png"
        frames = [Image.new("RGBA", (20, 20), (index * 80, 0, 0, 255)) for index in (1, 2, 3)]
        frames[0].save(source, "PNG", save_all=True, append_images=frames[1:])
        with Image.open(source) as opened:
            self.assertEqual(opened.n_frames, 3)
        self.assertIsNone(shrink(source))
        self.assertTrue(source.exists())

    def test_a_static_gif_converts_but_an_animated_one_does_not(self) -> None:
        from PIL import ImageDraw

        def frame(offset: int) -> Image.Image:
            image = Image.new("RGB", (60, 60), (255, 255, 255))
            ImageDraw.Draw(image).rectangle(
                [offset, offset, offset + 15, offset + 15], fill=(200, 20, 20)
            )
            return image.convert("P", palette=Image.ADAPTIVE)

        still = self.root / "still.gif"
        frame(0).save(still, "GIF")
        before = still.stat().st_size
        result = shrink(still)
        assert result is not None
        self.assertEqual(result[0].name, "still.webp")
        self.assertLess(result[1], before)

        moving = self.root / "moving.gif"
        frames = [frame(offset) for offset in (0, 12, 24, 36)]
        frames[0].save(moving, "GIF", save_all=True, append_images=frames[1:], loop=0)
        with Image.open(moving) as opened:
            self.assertTrue(opened.is_animated)
        self.assertIsNone(shrink(moving))
        self.assertTrue(moving.exists())

    def test_formats_we_do_not_convert_are_left_alone(self) -> None:
        for name in ("notes.txt", "diagram.svg", "already.webp"):
            path = self.root / name
            path.write_bytes(b"x" * 10)
            with self.subTest(name=name):
                self.assertIsNone(shrink(path))
                self.assertTrue(path.exists())

    def test_a_result_that_is_not_smaller_is_discarded(self) -> None:
        import random

        random.seed(7)
        source = self.root / "noise.png"
        pixels = bytes(random.randrange(256) for _ in range(32 * 32 * 4))
        Image.frombytes("RGBA", (32, 32), pixels).save(source, "PNG", optimize=True)
        before = source.read_bytes()
        self.assertIsNone(shrink(source))
        self.assertEqual(source.read_bytes(), before)
        self.assertFalse((self.root / "noise.webp").exists())
        self.assertFalse((self.root / ("noise.webp" + PARTIAL_SUFFIX)).exists())

    def test_a_name_collision_leaves_the_second_file_as_it_arrived(self) -> None:
        photo(self.root / "same.jpg")
        (self.root / "same.webp").write_bytes(b"taken")
        self.assertIsNone(shrink(self.root / "same.jpg"))
        self.assertTrue((self.root / "same.jpg").exists())
        self.assertEqual((self.root / "same.webp").read_bytes(), b"taken")

    def test_an_unreadable_image_costs_nothing(self) -> None:
        source = self.root / "broken.png"
        source.write_bytes(b"not actually a png")
        self.assertIsNone(shrink(source))
        self.assertTrue(source.exists())
        self.assertFalse((self.root / "broken.webp").exists())
        self.assertFalse((self.root / ("broken.webp" + PARTIAL_SUFFIX)).exists())

    def test_without_pillow_the_file_is_kept_as_it_arrived(self) -> None:
        import builtins

        source = photo(self.root / "b.jpg")
        real_import = builtins.__import__

        def refuse(name, *args, **kwargs):
            if name == "PIL":
                raise ImportError("no Pillow here")
            return real_import(name, *args, **kwargs)

        builtins.__import__ = refuse
        try:
            self.assertIsNone(shrink(source))
        finally:
            builtins.__import__ = real_import
        self.assertTrue(source.exists())


if __name__ == "__main__":
    unittest.main()
