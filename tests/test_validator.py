#!/usr/bin/env python3
"""Unit tests for llms-txt-validator (stdlib unittest)."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from llms_txt_validator.cli import main, validate_bytes, validate_file


VALID_LLMS_MD = """# Promo-Star Engineering

> Technical SEO and GEO research portal for Russian commercial websites.

## Research & Data
- [Runet Commercial Index](https://promo-star.ru/research/)
- [Aggregator Capture Map](https://promo-star.ru/aggregator-index/)
"""


class TestLlmsTxtValidator(unittest.TestCase):
    def test_valid_utf8_markdown_passes(self) -> None:
        res = validate_bytes(VALID_LLMS_MD.encode("utf-8"), source="llms.txt")
        self.assertTrue(res.ok)
        self.assertEqual(res.encoding_detected, "utf-8")
        self.assertFalse(res.has_bom)
        self.assertEqual(res.h1_title, "Promo-Star Engineering")
        self.assertEqual(res.h2_count, 1)
        self.assertEqual(res.link_count, 2)
        self.assertEqual(res.issues, [])

    def test_utf8_bom_warns_and_fails_in_strict_mode(self) -> None:
        raw = b"\xef\xbb\xbf" + VALID_LLMS_MD.encode("utf-8")
        res_normal = validate_bytes(raw)
        self.assertTrue(res_normal.ok)
        self.assertTrue(res_normal.has_bom)
        self.assertTrue(any(i.code == "utf8_bom_present" for i in res_normal.issues))

        res_strict = validate_bytes(raw, strict=True)
        self.assertFalse(res_strict.ok)

    def test_cp1251_bytes_detected_as_broken_encoding(self) -> None:
        raw_cp1251 = "# Стоматология в Москве\n\n> Лечение зубов и имплантация.\n".encode("cp1251")
        res = validate_bytes(raw_cp1251)
        self.assertFalse(res.ok)
        self.assertEqual(res.encoding_detected, "cp1251")
        self.assertTrue(any(i.code == "broken_cp1251_encoding" for i in res.issues))

    def test_unicode_replacement_char_detected(self) -> None:
        corrupted = "# Компания \ufffd\ufffd\ufffd\n\n> Описание компании.\n".encode("utf-8")
        res = validate_bytes(corrupted)
        self.assertFalse(res.ok)
        self.assertTrue(any(i.code == "broken_cp1251_encoding" for i in res.issues))

    def test_spa_200_html_fallback_detected(self) -> None:
        html_doc = b"<!DOCTYPE html><html><head><title>App</title></head><body><div id='root'></div></body></html>"
        res = validate_bytes(html_doc, http_status=200, content_type="text/html; charset=utf-8")
        self.assertFalse(res.ok)
        self.assertTrue(any(i.code == "fake_spa_200_html" for i in res.issues))

    def test_robots_txt_rewrite_detected(self) -> None:
        robots = b"User-agent: *\nDisallow: /admin/\nSitemap: https://example.ru/sitemap.xml\n"
        res = validate_bytes(robots, http_status=200)
        self.assertFalse(res.ok)
        self.assertTrue(any(i.code == "fake_robots_rewrite" for i in res.issues))

    def test_missing_h1_fails_markdown_structure(self) -> None:
        no_h1 = b"Just plain text without any markdown heading or structure.\n"
        res = validate_bytes(no_h1)
        self.assertFalse(res.ok)
        self.assertTrue(any(i.code == "missing_h1" for i in res.issues))

    def test_subdomain_city_mismatch_detected(self) -> None:
        md = "# Автосервис\n\n> Ремонт автомобилей в Москве с гарантией.\n\n## Услуги\n- [Цены](https://example.ru/price/)\n"
        res_bad = validate_bytes(md.encode("utf-8"), host="ekb.example.ru")
        self.assertFalse(res_bad.ok)
        self.assertTrue(any(i.code == "subdomain_city_mismatch" for i in res_bad.issues))

        md_ok = "# Автосервис\n\n> Ремонт автомобилей в Екатеринбурге с гарантией.\n\n## Услуги\n- [Цены](https://ekb.example.ru/price/)\n"
        res_ok = validate_bytes(md_ok.encode("utf-8"), host="ekb.example.ru")
        self.assertTrue(res_ok.ok)

    def test_cli_json_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ok_path = Path(tmp) / "ok.txt"
            ok_path.write_text(VALID_LLMS_MD, encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--file", str(ok_path), "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])

            bad_path = Path(tmp) / "bad.txt"
            bad_path.write_bytes("# Прайс лист\n".encode("cp1251"))
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = main(["--file", str(bad_path), "--json"])
            self.assertEqual(rc2, 1)
            payload2 = json.loads(buf2.getvalue())
            self.assertFalse(payload2["ok"])
            self.assertEqual(payload2["encoding_detected"], "cp1251")

            res_file = validate_file(ok_path)
            self.assertTrue(res_file.ok)


if __name__ == "__main__":
    unittest.main()
