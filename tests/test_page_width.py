"""Every page takes its content width from the one variable in site-nav.css."""

import pathlib
import re
import unittest

WEB = pathlib.Path(__file__).resolve().parents[1] / "web"
TEMPLATES = WEB / "templates"
USE = "var(--cw-page-width)"


def _with_parents(path):
    """The template's text plus that of every template it extends or includes."""
    text = path.read_text(encoding="utf-8")
    for name in re.findall(r"""{%-?\s*(?:extends|include)\s+["']([^"']+)["']""", text):
        text += _with_parents(TEMPLATES / name)
    return text


class PageWidthTests(unittest.TestCase):
    def test_the_width_is_defined_once(self):
        css = (WEB / "static" / "site-nav.css").read_text(encoding="utf-8")
        self.assertEqual(css.count("--cw-page-width:"), 1)

    def test_no_template_hard_codes_the_old_width(self):
        for path in TEMPLATES.glob("*.html"):
            self.assertNotIn("70rem", path.read_text(encoding="utf-8"), path.name)

    def test_pages_using_the_width_load_its_definition(self):
        users = [p for p in TEMPLATES.glob("*.html") if USE in p.read_text(encoding="utf-8")]
        self.assertTrue(users)
        for path in users:
            self.assertIn("site-nav.css", _with_parents(path), path.name)


if __name__ == "__main__":
    unittest.main()
