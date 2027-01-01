
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
STATIC = APP.parent / "console" / "zcb_console" / "static"
A = "{http://schemas.android.com/apk/res/android}"
EARLIER_TOOLCHAIN, TOOLCHAIN = ".local/share/zcb-android-toolchain", ".local/share/coding-wand-android-toolchain"
EARLIER_KEY, KEY = ".config/zcb-console-android", ".config/coding-wand-android"
SETTINGS = tuple(f"{prefix}_ANDROID_{what}" for prefix in ("WAND", "ZCB") for what in ("TOOLCHAIN", "KEY_DIR", "OUT_DIR"))


def jdk_tool(name: str) -> str | None:
    said = os.environ.get("WAND_ANDROID_TOOLCHAIN") or os.environ.get("ZCB_ANDROID_TOOLCHAIN")
    places = [Path(said)] if said else [Path.home() / EARLIER_TOOLCHAIN, Path.home() / TOOLCHAIN]
    there = next((place for place in places if place.exists()), places[-1])
    ours = there / "jdk-17" / "bin" / name
    return str(ours) if ours.exists() else shutil.which(name)


def environment(home: Path, **settings: str) -> dict[str, str]:
    return {**{key: value for key, value in os.environ.items() if key not in SETTINGS}, "HOME": str(home), **settings}


class Rules(unittest.TestCase):
    def test_names_java(self) -> None:
        javac, java = jdk_tool("javac"), jdk_tool("java")
        if not javac or not java:
            self.skipTest("no JDK here (README.md, the toolchain)")
        with tempfile.TemporaryDirectory(prefix="zcb-android-") as tmp:
            made = subprocess.run([javac, "-J-Xmx256m", "-encoding", "UTF-8", "-d", tmp,
                                   str(APP / "java/app/codingbot/console/Names.java"), str(APP / "tests/NamesTest.java")],
                                  capture_output=True, text=True, timeout=300)
            self.assertEqual(made.returncode, 0, made.stderr)
            ran = subprocess.run([java, "-Xmx128m", "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8", "-cp", tmp,
                                  "app.codingbot.console.NamesTest"], capture_output=True, text=True, timeout=300)
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        self.assertRegex(ran.stdout, r"\d+ checks, 0 wrong")


class Configured(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="zcb-android-")
        self.addCleanup(tmp.cleanup)
        self.copy = Path(tmp.name) / "android-console"
        self.copy.mkdir()
        for name in ("build.sh", "app.properties", "AndroidManifest.xml"):
            shutil.copy(APP / name, self.copy / name)

    def run_with(self, **changes: str) -> subprocess.CompletedProcess[str]:
        path = self.copy / "app.properties"
        text = path.read_text(encoding="utf-8")
        for key, value in changes.items():
            text, found = re.subn(rf"(?m)^{key}=.*$", lambda _: f"{key}={value}", text)
            self.assertEqual(found, 1, key)
        path.write_text(text, encoding="utf-8")
        self.key = self.copy.parent / "key"
        env = environment(self.copy.parent, WAND_ANDROID_KEY_DIR=str(self.key), WAND_ANDROID_TOOLCHAIN="/nonexistent")
        return subprocess.run(["bash", str(self.copy / "build.sh"), "--manifest"], capture_output=True, text=True,
                              env=env, timeout=120)

    def configured(self, **changes: str) -> tuple[ET.Element, dict[str, str]]:
        ran = self.run_with(**changes)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertFalse(self.key.exists())
        strings = ET.parse(self.copy / "build/gen-res/values/config.xml").getroot()
        return (ET.parse(self.copy / "build/AndroidManifest.xml").getroot(),
                {item.get("name", ""): item.text or "" for item in strings})

    def filters(self, manifest: ET.Element) -> dict[str, dict[str, str]]:
        return {found.find("action").get(A + "name").rsplit(".", 1)[1]:
                {key.replace(A, ""): value for data in found.iter("data") for key, value in data.items()}
                for found in manifest.iter("intent-filter")}

    def test_with_an_address_of_its_own(self) -> None:
        manifest, strings = self.configured(url="https://Console.Example.org/", label="A & B's <wand>")
        self.assertEqual(self.filters(manifest), {"MAIN": {}, "SEND": {"mimeType": "text/plain"},
                                                  "VIEW": {"scheme": "https", "host": "console.example.org"}})
        self.assertEqual(manifest.get("package"), "app.codingbot.console")
        self.assertEqual(strings, {"app_name": r"A & B\'s <wand>", "built_in_host": "console.example.org"})

    def test_the_name_on_a_chinese_phone(self) -> None:
        _, strings = self.configured()
        self.assertEqual(strings["app_name"], "Wand")
        chinese = self.copy / "build/gen-res/values-zh/config.xml"
        self.assertEqual([(item.get("name"), item.text) for item in ET.parse(chinese).getroot()], [("app_name", "我的魔杖")])
        self.configured(labelZh="")
        self.assertFalse(chinese.exists())

    def test_without_an_address(self) -> None:
        manifest, strings = self.configured(url="")
        self.assertEqual(self.filters(manifest), {"MAIN": {}, "SEND": {"mimeType": "text/plain"}})
        self.assertEqual(strings["built_in_host"], "")

    def test_the_tracked_file_has_no_address(self) -> None:
        lines = (APP / "app.properties").read_text(encoding="utf-8").splitlines()
        self.assertEqual([line for line in lines if line.startswith("url")], ["url="],
                         "an address of your own belongs in app.local.properties")

    def test_the_local_file_is_read_over_the_tracked_one(self) -> None:
        local = self.copy / "app.local.properties"
        local.write_text("# mine\nurl=https://wand.example.org/\nversionCode=7\n", encoding="utf-8")
        manifest, strings = self.configured(url="https://console.example.org/")
        self.assertEqual(self.filters(manifest)["VIEW"], {"scheme": "https", "host": "wand.example.org"})
        self.assertEqual(strings, {"app_name": "Wand", "built_in_host": "wand.example.org"})
        ran = self.run_with()
        self.assertIn("app.local.properties", ran.stdout)
        self.assertIn(" (7) ", ran.stdout)
        local.write_text("url=\n", encoding="utf-8")
        self.assertEqual(self.configured()[1]["built_in_host"], "")
        local.write_text("url=http://wand.example.org/\n", encoding="utf-8")
        self.assertIn("url must be https://host/", self.run_with().stderr)

    def test_an_address_that_is_refused(self) -> None:
        for url in ("http://console.example.org/", "https://console.example.org:8443/", "https://a@console.example.org/",
                    "https://console.example.org/chat/", "https://console.example.org/?a=b", "console.example.org"):
            with self.subTest(url):
                ran = self.run_with(url=url)
                self.assertNotEqual(ran.returncode, 0)
                self.assertIn("url must be https://host/", ran.stderr)

    def test_what_the_app_asks_for(self) -> None:
        manifest, _ = self.configured()
        self.assertEqual({item.get(A + "name") for item in manifest.iter("uses-permission")},
                         {"android.permission.INTERNET", "android.permission.RECORD_AUDIO",
                          "android.permission.MODIFY_AUDIO_SETTINGS",
                          "android.permission.ACCESS_NETWORK_STATE"})
        self.assertEqual([], list(manifest.iter("service")))
        self.assertEqual([("package", "com.tailscale.ipn")],
                         [(item.tag, item.get(A + "name")) for item in manifest.find("queries")])
        application = manifest.find("application")
        self.assertEqual("false", application.get(A + "allowBackup"))
        self.assertEqual("false", application.get(A + "usesCleartextTraffic"))
        self.assertNotIn("uiMode", application.find("activity").get(A + "configChanges"))


class Key(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="zcb-android-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.copy = Path(tmp.name) / "android-console"
        self.copy.mkdir()
        for name in ("build.sh", "app.properties", "AndroidManifest.xml"):
            shutil.copy(APP / name, self.copy / name)
        self.toolchain(self.home / TOOLCHAIN)

    def toolchain(self, place: Path) -> None:
        tools = place / "sdk/build-tools/35.0.1"
        for path in (place / "jdk-17/bin/javac", place / "jdk-17/bin/java", tools / "zipalign", tools / "lib/d8.jar",
                     tools / "lib/apksigner.jar", tools / "core-lambda-stubs.jar",
                     place / "sdk/platforms/android-35/android.jar"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        for path, does in ((place / "jdk-17/bin/keytool",
                            'while [ $# -gt 0 ]; do if [ "$1" = -keystore ]; then : > "$2"; fi; shift; done'),
                           (tools / "aapt2", "exit 7")):
            path.write_text(f"#!/bin/sh\n{does}\n", encoding="utf-8")
            path.chmod(0o755)

    def key(self, place: str, *names: str) -> None:
        (self.home / place).mkdir(parents=True)
        for name in names or ("release.jks", "keystore.pass"):
            (self.home / place / name).write_text(f"{place}\n", encoding="utf-8")

    def build(self, **settings: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(self.copy / "build.sh")], capture_output=True, text=True,
                              env=environment(self.home, **settings), timeout=120)

    def signs_with(self, place: str | Path, **settings: str) -> str:
        directory = self.home / place
        before = {path.name: path.read_bytes() for path in directory.glob("*")}
        ran = self.build(**settings)
        self.assertEqual(ran.returncode, 7, ran.stdout + ran.stderr)
        self.assertIn(f"signing with the key in {directory}\n", ran.stdout)
        after = {path.name: path.read_bytes() for path in directory.glob("*")}
        self.assertEqual(sorted(after), ["keystore.pass", "release.jks"])
        if before:
            self.assertEqual(before, after)
        return ran.stdout + ran.stderr

    def there(self) -> list[str]:
        config = self.home / ".config"
        return sorted(f".config/{path.name}" for path in config.iterdir()) if config.is_dir() else []

    def test_neither_directory_a_key_is_made_in_the_new_one(self) -> None:
        self.assertIn("first build: making the signing key", self.signs_with(KEY))
        self.assertEqual(self.there(), [KEY])
        self.assertEqual((self.home / KEY).stat().st_mode & 0o777, 0o700)
        self.assertNotIn("first build", self.signs_with(KEY))

    def test_the_earlier_directory_alone_is_used_and_no_new_one_made(self) -> None:
        self.key(EARLIER_KEY)
        self.assertNotIn("first build", self.signs_with(EARLIER_KEY))
        self.assertEqual(self.there(), [EARLIER_KEY])

    def test_the_new_directory_alone_is_used(self) -> None:
        self.key(KEY)
        self.assertNotIn("first build", self.signs_with(KEY))
        self.assertEqual(self.there(), [KEY])

    def test_of_both_the_earlier_one_wins_and_the_build_says_so(self) -> None:
        self.key(EARLIER_KEY)
        self.key(KEY)
        said = self.signs_with(EARLIER_KEY)
        self.assertIn(f"both {self.home / EARLIER_KEY} and {self.home / KEY} are there: using {self.home / EARLIER_KEY}", said)

    def test_half_a_key_stops_the_build_and_nothing_is_made(self) -> None:
        for place, names in ((EARLIER_KEY, ("release.jks",)), (EARLIER_KEY, ("keystore.pass",)), (KEY, ("release.jks",))):
            with self.subTest(place=place, names=names):
                self.key(place, *names)
                ran = self.build()
                self.assertEqual(ran.returncode, 1, ran.stdout + ran.stderr)
                self.assertIn("not both release.jks and keystore.pass in it", ran.stderr)
                self.assertEqual(self.there(), [place])
                self.assertEqual([path.name for path in (self.home / place).iterdir()], list(names))
                shutil.rmtree(self.home / place)

    def test_an_earlier_directory_that_is_a_dangling_link_or_empty_makes_no_key_either(self) -> None:
        (self.home / ".config").mkdir()
        (self.home / EARLIER_KEY).symlink_to(self.home / "a-disk-that-is-not-mounted")
        self.assertEqual(self.build().returncode, 1)
        self.assertEqual(self.there(), [EARLIER_KEY])
        (self.home / EARLIER_KEY).unlink()
        (self.home / EARLIER_KEY).mkdir()
        self.assertEqual(self.build().returncode, 1)
        self.assertEqual(self.there(), [EARLIER_KEY])

    def test_a_setting_says_where_and_its_earlier_name_is_still_read(self) -> None:
        self.key(EARLIER_KEY)
        self.key("mine")
        self.key("mine-before")
        mine, before = str(self.home / "mine"), str(self.home / "mine-before")
        self.signs_with("mine", WAND_ANDROID_KEY_DIR=mine)
        self.signs_with("mine-before", ZCB_ANDROID_KEY_DIR=before)
        self.signs_with("mine", WAND_ANDROID_KEY_DIR=mine, ZCB_ANDROID_KEY_DIR=before)

    def test_the_toolchains_directory_goes_the_same_way(self) -> None:
        self.key(KEY)
        shutil.move(self.home / TOOLCHAIN, self.home / EARLIER_TOOLCHAIN)
        self.signs_with(KEY)
        (self.home / TOOLCHAIN).mkdir()
        self.assertIn(f"using {self.home / EARLIER_TOOLCHAIN}", self.signs_with(KEY))
        shutil.move(self.home / EARLIER_TOOLCHAIN, self.home / "elsewhere")
        ran = self.build()
        self.assertEqual(ran.returncode, 1)
        self.assertIn(f"It belongs in {self.home / TOOLCHAIN}: see README.md", ran.stderr)
        self.signs_with(KEY, WAND_ANDROID_TOOLCHAIN=str(self.home / "elsewhere"))
        self.signs_with(KEY, ZCB_ANDROID_TOOLCHAIN=str(self.home / "elsewhere"))


class Resources(unittest.TestCase):
    def values(self, folder: str, name: str) -> dict[str, str]:
        return {item.get("name", ""): item.text or "" for item in ET.parse(APP / "res" / folder / name).getroot()}

    def test_the_colours_are_the_pages(self) -> None:
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        for folder, scheme in (("values", "light"), ("values-night", "dark")):
            bar = re.search(rf'name="theme-color" content="(#\w+)" media="\(prefers-color-scheme: {scheme}\)"', page)
            self.assertEqual(self.values(folder, "colors.xml")["background"], bar.group(1))

    def test_chinese_has_every_text(self) -> None:
        english = ET.parse(APP / "res/values/strings.xml").getroot()
        wanted = {item.get("name") for item in english if item.get("translatable") != "false"}
        chinese = self.values("values-zh", "strings.xml")
        self.assertEqual(wanted, set(chinese))
        for item in english:
            if item.get("name") in chinese:
                self.assertEqual(re.findall(r"%\S\$s", item.text), re.findall(r"%\S\$s", chinese[item.get("name")]))

    def test_the_page_gets_no_java_object(self) -> None:
        self.assertNotIn("addJavascriptInterface", (APP / "java/app/codingbot/console/MainActivity.java").read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
