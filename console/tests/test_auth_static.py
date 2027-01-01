
from __future__ import annotations

import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

import zcb_auth

STATIC = Path(zcb_auth.__file__).parent / "static"
FILES = {path.name: path.read_text(encoding="utf-8") for path in sorted(STATIC.iterdir())}
HTML = {name: text for name, text in FILES.items() if name.endswith(".html")}
SCRIPTS = {name: text for name, text in FILES.items() if name.endswith(".js")}
TEXT_KEYS = set(re.findall(r"^  ([A-Za-z]+): ", FILES["texts.js"], re.MULTILINE))


class Tags(HTMLParser):

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.script_text = ""
        self._in_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))
        self._in_script = tag == "script"

    def handle_endtag(self, tag: str) -> None:
        self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self.script_text += data


def tags_of(page: str) -> Tags:
    parser = Tags()
    parser.feed(HTML[page])
    parser.close()
    return parser


class Lint(unittest.TestCase):
    def test_the_files_are_the_ones_expected(self) -> None:
        self.assertEqual(sorted(FILES), ["api.js", "auth.css", "closed.html", "closed.js", "devices.html", "devices.js",
                                         "enroll.html", "enroll.js", "texts.js"])

    def test_nothing_inline_in_the_pages(self) -> None:
        for page in HTML:
            parsed = tags_of(page)
            self.assertEqual(parsed.script_text.strip(), "", f"{page}: a script with text in it")
            for tag, attrs in parsed.tags:
                with self.subTest(page=page, tag=tag):
                    self.assertNotEqual(tag, "style", "a style element")
                    self.assertNotIn(tag, ("iframe", "object", "embed", "base", "img"))
                    for name, value in attrs.items():
                        self.assertFalse(name.startswith("on"), f"an inline handler: {name}")
                        self.assertNotEqual(name, "style", "an inline style")
                        self.assertNotEqual(name, "srcdoc")
                        self.assertNotIn("javascript:", (value or "").lower())
                    if tag == "script":
                        self.assertEqual(attrs.get("type"), "module")
                        self.assertIn("src", attrs)
                    if tag == "form":
                        self.assertNotIn("action", attrs)
                        self.assertNotIn("method", attrs)

    def test_everything_a_page_loads_is_the_module_s_own(self) -> None:
        for page in HTML:
            for tag, attrs in tags_of(page).tags:
                for name in ("src", "href"):
                    if name not in attrs:
                        continue
                    target = attrs[name] or ""
                    with self.subTest(page=page, target=target):
                        if tag == "a":
                            self.assertEqual(target, "/")
                        else:
                            self.assertRegex(target, r"\A/auth/static/[a-z]+\.(js|css)\Z")
                            self.assertIn(target.rpartition("/")[2], FILES)

    def test_no_address_of_another_origin_anywhere(self) -> None:
        for name, text in FILES.items():
            with self.subTest(file=name):
                self.assertNotRegex(text, r"(?i)\b(https?|wss?|ftp):")
                self.assertNotRegex(text, r"(?i)\b(data|blob|javascript):[a-z/]")
                self.assertNotRegex(text, r"""["'(=]\s*//[A-Za-z0-9]""")

    def test_the_style_sheet_loads_nothing(self) -> None:
        css = FILES["auth.css"]
        for banned in ("url(", "@import", "expression(", "@font-face", "behavior:"):
            self.assertNotIn(banned, css.lower())

    def test_the_scripts_build_the_page_from_text_only(self) -> None:
        for name, script in SCRIPTS.items():
            with self.subTest(file=name):
                for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "Function(",
                               "setAttribute(", "srcdoc", "localStorage", "sessionStorage", "document.cookie",
                               "console."):
                    self.assertNotIn(banned, script)
                self.assertNotRegex(script, r"setTimeout\(\s*[\"'`]")
                self.assertEqual([spec for spec in re.findall(r"""from\s+["']([^"']+)["']""", script)
                                  if not re.fullmatch(r"\./[a-z]+\.js", spec) or spec[2:] not in FILES], [])
                for path in re.findall(r"""call\(\s*"[A-Z]+",\s*"([^"]*)""", script):
                    self.assertRegex(path, r"\A/auth/[a-z-]+\Z")
                self.assertNotIn("import(", script)

    def test_the_token_goes_into_the_body_only(self) -> None:
        enroll = SCRIPTS["enroll.js"]
        self.assertIn("location.hash", enroll)
        self.assertLess(enroll.index("history.replaceState"), enroll.index("addEventListener"))
        self.assertLess(enroll.index("history.replaceState"), enroll.index("call("))
        for script in SCRIPTS.values():
            self.assertNotRegex(script, r"\?[A-Za-z_]+=")
            self.assertNotRegex(script, r"location\.(href|assign|search)")
        self.assertNotIn("location.hash", SCRIPTS["devices.js"] + SCRIPTS["api.js"])
        self.assertRegex(enroll, r'addEventListener\("hashchange", \(\) => \{\s+if \(location\.hash\.length > 1\) '
                                 r'location\.reload\(\);')

    def test_pages_scripts_and_texts_fit_together(self) -> None:
        self.assertGreater(len(TEXT_KEYS), 30)
        used: set[str] = set()
        for page in HTML:
            parsed = tags_of(page)
            ids = [attrs["id"] for _, attrs in parsed.tags if "id" in attrs]
            self.assertEqual(len(ids), len(set(ids)), f"{page}: an id twice")
            keys = {value for _, attrs in parsed.tags for name, value in attrs.items()
                    if name in ("data-t", "data-t-placeholder")}
            self.assertEqual(keys - TEXT_KEYS, set(), f"{page}: texts that do not exist")
            used |= keys
            script = SCRIPTS[page.replace(".html", ".js")]
            self.assertIn(f"/auth/static/{page.replace('.html', '.js')}", HTML[page])
            wanted = set(re.findall(r"""getElementById\("([^"]+)"\)""", script))
            self.assertEqual(wanted - set(ids), set(), f"{page}: its script looks for ids it does not have")
            for label in (attrs["for"] for tag, attrs in parsed.tags if tag == "label"):
                self.assertIn(label, ids)
        for name, script in SCRIPTS.items():
            keys = set(re.findall(r"\bT\.([A-Za-z]+)", script))
            self.assertEqual(keys - TEXT_KEYS, set(), f"{name}: texts that do not exist")
            used |= keys
        self.assertEqual(TEXT_KEYS - used, set(), "texts nobody shows")

    def test_the_pages_are_chinese_phone_first_and_follow_the_system_s_colours(self) -> None:
        for page, text in HTML.items():
            self.assertIn('<html lang="{{lang}}">', text)
            self.assertIn('name="viewport" content="width=device-width, initial-scale=1', text)
            self.assertIn('name="referrer" content="no-referrer"', text)
            self.assertIn("{{app}}", text)
        self.assertIn("prefers-color-scheme: dark", FILES["auth.css"])
        self.assertIn("color-scheme: light dark", FILES["auth.css"])
        typed_into = ("form", "input", "button", "textarea", "select")
        self.assertEqual([tag for tag, _ in tags_of("closed.html").tags if tag in typed_into], [])
        for page in ("enroll.html", "devices.html"):
            code = next(attrs for tag, attrs in tags_of(page).tags if attrs.get("id") == "code")
            self.assertEqual((code["inputmode"], code["autocomplete"], code["maxlength"]), ("numeric", "one-time-code", "6"))


if __name__ == "__main__":
    unittest.main()
