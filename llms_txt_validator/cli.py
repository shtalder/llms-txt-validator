#!/usr/bin/env python3
"""
llms-txt-validator — Zero-dependency byte-level validator for /llms.txt.

Detects real-world production defects identified in the Promo-Star Runet audit
(https://promo-star.ru/research/):
1. Byte-level encoding defects: CP1251/Windows-1251 bytes served instead of UTF-8,
   UTF-8/UTF-16 BOM headers, and U+FFFD replacement characters.
2. SPA 200 OK HTML fallback (`fake_spa_200_html`).
3. `robots.txt` rewrite served at `/llms.txt` (`fake_robots_rewrite`).
4. llmstxt.org Markdown structure issues (missing H1, missing links, oversized file).
5. Regional subdomain city mismatch (`subdomain_city_mismatch`), e.g. `ekb.site.ru/llms.txt`
   mentioning Moscow while omitting Yekaterinburg.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

__version__ = "0.1.0"

MAX_RECOMMENDED_BYTES = 512 * 1024  # 512 KB

# Regional subdomain prefixes and Russian/translit city aliases
CITY_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "moscow": {
        "prefixes": ("msk", "moscow", "moskva"),
        "aliases": ("москва", "москве", "москвы", "москву", "moscow"),
    },
    "spb": {
        "prefixes": ("spb", "piter", "saint-petersburg"),
        "aliases": ("санкт-петербург", "санкт-петербурге", "петербург", "спб", "saint petersburg"),
    },
    "ekaterinburg": {
        "prefixes": ("ekb", "ekaterinburg", "yekaterinburg"),
        "aliases": ("екатеринбург", "екатеринбурге", "екатеринбурга", "ekaterinburg", "yekaterinburg"),
    },
    "novosibirsk": {
        "prefixes": ("nsk", "novosibirsk"),
        "aliases": ("новосибирск", "новосибирске", "новосибирска", "novosibirsk"),
    },
    "chelyabinsk": {
        "prefixes": ("chel", "chelyabinsk", "74"),
        "aliases": ("челябинск", "челябинске", "челябинска", "chelyabinsk"),
    },
    "magnitogorsk": {
        "prefixes": ("mgn", "magnitogorsk", "magnitka"),
        "aliases": ("магнитогорск", "магнитогорске", "магнитогорска", "magnitogorsk"),
    },
    "vologda": {
        "prefixes": ("vologda", "vlg35"),
        "aliases": ("вологда", "вологде", "вологды", "vologda"),
    },
    "cherepovets": {
        "prefixes": ("cherepovets", "che", "cher"),
        "aliases": ("череповец", "череповце", "череповца", "cherepovets"),
    },
    "petrozavodsk": {
        "prefixes": ("petrozavodsk", "ptz"),
        "aliases": ("петрозаводск", "петрозаводске", "петрозаводска", "petrozavodsk"),
    },
    "kazan": {
        "prefixes": ("kazan", "kzn"),
        "aliases": ("казань", "казани", "kazan"),
    },
    "nizhny": {
        "prefixes": ("nn", "nnov", "nizhny"),
        "aliases": ("нижний новгород", "нижнем новгороде", "nizhny novgorod"),
    },
    "samara": {
        "prefixes": ("samara", "smr"),
        "aliases": ("самара", "самаре", "самары", "samara"),
    },
    "ufa": {
        "prefixes": ("ufa",),
        "aliases": ("уфа", "уфе", "уфы"),
    },
    "perm": {
        "prefixes": ("perm", "prm"),
        "aliases": ("пермь", "перми", "perm"),
    },
    "krasnodar": {
        "prefixes": ("krd", "krasnodar"),
        "aliases": ("краснодар", "краснодаре", "краснодара", "krasnodar"),
    },
    "rostov": {
        "prefixes": ("rnd", "rostov"),
        "aliases": ("ростов-на-дону", "ростове-на-дону", "rostov-on-don"),
    },
}


@dataclasses.dataclass
class Issue:
    severity: str  # "error" | "warning"
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
        }


@dataclasses.dataclass
class ValidationResult:
    source: str
    ok: bool
    http_status: int | None
    byte_length: int
    encoding_detected: str
    has_bom: bool
    h1_title: str | None
    h2_count: int
    link_count: int
    issues: list[Issue]

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "ok": self.ok,
            "http_status": self.http_status,
            "byte_length": self.byte_length,
            "encoding_detected": self.encoding_detected,
            "has_bom": self.has_bom,
            "h1_title": self.h1_title,
            "h2_count": self.h2_count,
            "link_count": self.link_count,
            "errors_count": sum(1 for i in self.issues if i.severity == "error"),
            "warnings_count": sum(1 for i in self.issues if i.severity == "warning"),
            "issues": [i.to_dict() for i in self.issues],
        }


def _clean_host(host_or_url: str) -> str:
    raw = (host_or_url or "").strip().lower()
    if "://" in raw:
        raw = urllib.parse.urlparse(raw).hostname or ""
    raw = raw.split(":")[0].strip(".")
    if raw.startswith("www."):
        raw = raw[4:]
    return raw


def _detect_cp1251_cyrillic(raw: bytes) -> bool:
    """Return True if raw bytes decode cleanly as cp1251 with meaningful Cyrillic text."""
    try:
        decoded = raw.decode("cp1251")
    except UnicodeDecodeError:
        return False
    cyr_count = sum(1 for ch in decoded if "\u0400" <= ch <= "\u04ff")
    return cyr_count >= 4


def _check_subdomain_city_mismatch(text: str, host: str) -> Issue | None:
    h = _clean_host(host)
    parts = [p for p in h.split(".") if p]
    if len(parts) < 3:
        return None
    sub = parts[0]
    matched_city: str | None = None
    for city_slug, cfg in CITY_ALIASES.items():
        if sub == city_slug or sub in cfg["prefixes"]:
            matched_city = city_slug
            break
    if not matched_city:
        return None

    body_low = text.lower()
    own_aliases = CITY_ALIASES[matched_city]["aliases"]
    mentions_own = any(al in body_low for al in own_aliases)
    if mentions_own:
        return None

    other_found: list[str] = []
    for other_slug, cfg in CITY_ALIASES.items():
        if other_slug == matched_city:
            continue
        if any(al in body_low for al in cfg["aliases"] if len(al) >= 5):
            other_found.append(other_slug)
    if other_found:
        return Issue(
            severity="error",
            code="subdomain_city_mismatch",
            message=(
                f"Subdomain '{sub}.*' expects city '{matched_city}', "
                f"but /llms.txt mentions {', '.join(other_found[:3])} without mentioning '{matched_city}'."
            ),
        )
    return None


def validate_bytes(
    raw: bytes,
    source: str = "<bytes>",
    host: str = "",
    http_status: int | None = None,
    content_type: str = "",
    strict: bool = False,
) -> ValidationResult:
    """Perform full byte-level and structural validation of /llms.txt payload."""
    issues: list[Issue] = []
    byte_len = len(raw)

    if http_status is not None and http_status != 200:
        issues.append(
            Issue("error", "http_status_not_200", f"Expected HTTP 200, got HTTP {http_status}.")
        )

    if byte_len == 0:
        issues.append(Issue("error", "empty_payload", "/llms.txt payload is empty (0 bytes)."))
        return ValidationResult(
            source=source,
            ok=False,
            http_status=http_status,
            byte_length=0,
            encoding_detected="empty",
            has_bom=False,
            h1_title=None,
            h2_count=0,
            link_count=0,
            issues=issues,
        )

    # 1. BOM forensics
    has_bom = False
    payload = raw
    if raw.startswith(b"\xef\xbb\xbf"):
        has_bom = True
        payload = raw[3:]
        issues.append(
            Issue(
                "warning",
                "utf8_bom_present",
                "UTF-8 BOM (EF BB BF) detected at start of file; strip BOM to avoid parser glitches.",
            )
        )
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        has_bom = True
        issues.append(
            Issue(
                "error",
                "utf16_bom_present",
                "UTF-16 BOM detected; /llms.txt must be encoded in plain UTF-8 without BOM.",
            )
        )

    # 2. Strict UTF-8 vs CP1251 byte-level check
    encoding_detected = "utf-8"
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        if _detect_cp1251_cyrillic(payload):
            encoding_detected = "cp1251"
            text = payload.decode("cp1251", errors="replace")
            issues.append(
                Issue(
                    "error",
                    "broken_cp1251_encoding",
                    f"Invalid UTF-8 byte sequence at offset {exc.start}; payload decodes as Windows-1251 (cp1251).",
                )
            )
        else:
            encoding_detected = "invalid-utf8"
            text = payload.decode("utf-8", errors="replace")
            issues.append(
                Issue(
                    "error",
                    "invalid_utf8_bytes",
                    f"Payload is not valid UTF-8 (first invalid byte at offset {exc.start}).",
                )
            )

    if "\ufffd" in text[:4000] and not any(i.code == "broken_cp1251_encoding" for i in issues):
        issues.append(
            Issue(
                "error",
                "broken_cp1251_encoding",
                "Unicode replacement character U+FFFD found in payload (corrupted encoding / double-decoded cp1251).",
            )
        )

    stripped = text.strip()
    if len(stripped) < 20:
        issues.append(
            Issue("error", "payload_too_short", f"Payload is too short ({len(stripped)} chars) to be a valid /llms.txt.")
        )

    # 3. SPA 200 HTML fallback check
    head_low = stripped[:600].lower()
    ct_low = (content_type or "").lower()
    is_html_body = (
        head_low.startswith(("<!doctype", "<html", "<?xml"))
        or "<head" in head_low
        or "<div" in head_low
        or "<script" in head_low
    )
    if is_html_body or ("text/html" in ct_low):
        issues.append(
            Issue(
                "error",
                "fake_spa_200_html",
                "HTML/SPA document returned instead of Markdown text (probable SPA catch-all 200 OK fallback).",
            )
        )

    # 4. robots.txt rewrite check
    if head_low.startswith("user-agent:") or ("user-agent:" in head_low and "disallow:" in head_low):
        issues.append(
            Issue(
                "error",
                "fake_robots_rewrite",
                "Payload looks like robots.txt (User-agent/Disallow directives) rewritten onto /llms.txt.",
            )
        )

    # 5. Markdown structure (llmstxt.org)
    h1_matches = re.findall(r"(?m)^#\s+(.+?)\s*$", text)
    h2_matches = re.findall(r"(?m)^##\s+(.+?)\s*$", text)
    blockquote_matches = re.findall(r"(?m)^>\s+.+$", text)
    link_matches = re.findall(r"\[[^\]]+\]\(([^)\s]+)\)", text)

    h1_title = h1_matches[0].strip() if h1_matches else None

    if not is_html_body and not any(i.code == "fake_robots_rewrite" for i in issues):
        if not h1_matches:
            issues.append(
                Issue("error", "missing_h1", "Missing required Markdown H1 heading ('# Project Name') per llmstxt.org.")
            )
        if not blockquote_matches:
            issues.append(
                Issue(
                    "warning",
                    "missing_summary_blockquote",
                    "Recommended short summary blockquote ('> ...') right below H1 is missing.",
                )
            )
        if not h2_matches:
            issues.append(
                Issue("warning", "missing_h2_sections", "No Markdown H2 ('## Section') blocks found.")
            )
        if not link_matches:
            issues.append(
                Issue("warning", "missing_markdown_links", "No Markdown links '[Title](https://...)' found.")
            )
        else:
            rel_links = [u for u in link_matches if not u.startswith(("http://", "https://", "mailto:"))]
            if rel_links:
                issues.append(
                    Issue(
                        "warning",
                        "relative_links_found",
                        f"Found {len(rel_links)} relative link(s) (e.g. '{rel_links[0]}'); absolute https:// URLs are recommended for LLM fetchers.",
                    )
                )

    if byte_len > MAX_RECOMMENDED_BYTES:
        issues.append(
            Issue(
                "warning",
                "file_too_large",
                f"File size is {byte_len} bytes (> {MAX_RECOMMENDED_BYTES} bytes); large /llms.txt files risk context truncation.",
            )
        )

    # 6. Regional subdomain city mismatch
    if host:
        mismatch = _check_subdomain_city_mismatch(text, host)
        if mismatch is not None:
            issues.append(mismatch)

    has_errors = any(i.severity == "error" for i in issues)
    has_warnings = any(i.severity == "warning" for i in issues)
    ok = (not has_errors) and (not strict or not has_warnings)

    return ValidationResult(
        source=source,
        ok=ok,
        http_status=http_status,
        byte_length=byte_len,
        encoding_detected=encoding_detected,
        has_bom=has_bom,
        h1_title=h1_title,
        h2_count=len(h2_matches),
        link_count=len(link_matches),
        issues=issues,
    )


def validate_file(path: str | Path, host: str = "", strict: bool = False) -> ValidationResult:
    """Validate a local llms.txt file."""
    p = Path(path)
    raw = p.read_bytes()
    return validate_bytes(raw, source=str(p), host=host, http_status=None, strict=strict)


def validate_url(
    url: str,
    host: str = "",
    timeout: float = 10.0,
    strict: bool = False,
    verify_ssl: bool = True,
) -> ValidationResult:
    """Fetch and validate a live /llms.txt URL."""
    target = url.strip()
    if not target.startswith(("http://", "https://")):
        target = "https://" + target
    parsed = urllib.parse.urlparse(target)
    if parsed.path in ("", "/"):
        target = target.rstrip("/") + "/llms.txt"
    effective_host = host or (parsed.hostname or "")

    req = urllib.request.Request(
        target,
        headers={
            "User-Agent": f"llms-txt-validator/{__version__} (+https://promo-star.ru/research/)",
            "Accept": "text/markdown,text/plain;q=0.9,*/*;q=0.5",
        },
    )
    ctx = ssl.create_default_context() if verify_ssl else ssl._create_unverified_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read(2 * 1024 * 1024)
            return validate_bytes(
                raw=raw,
                source=resp.geturl(),
                host=effective_host,
                http_status=resp.status,
                content_type=resp.headers.get("Content-Type") or "",
                strict=strict,
            )
    except urllib.error.HTTPError as he:
        raw = he.read(65536) if he.fp else b""
        return validate_bytes(
            raw=raw,
            source=target,
            host=effective_host,
            http_status=he.code,
            content_type=(he.headers.get("Content-Type") if he.headers else "") or "",
            strict=strict,
        )


def _format_human(res: ValidationResult) -> str:
    status_label = "PASS" if res.ok else "FAIL"
    lines = [
        f"[{status_label}] {res.source}",
        f"  bytes={res.byte_length} encoding={res.encoding_detected} bom={res.has_bom} "
        f"h1={res.h1_title!r} h2={res.h2_count} links={res.link_count}",
    ]
    for iss in res.issues:
        lines.append(f"  - {iss.severity.upper()} [{iss.code}]: {iss.message}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="llms-txt-validator",
        description="Byte-level validator for /llms.txt (UTF-8/cp1251, BOM, SPA 200 HTML, Markdown, subdomain city mismatch).",
    )
    parser.add_argument("path", nargs="?", help="Path to local llms.txt file (optional if --file or --url is used)")
    parser.add_argument("--file", dest="file_path", help="Path to local llms.txt file")
    parser.add_argument("--url", dest="url", help="Live URL to validate (e.g. https://example.com/llms.txt)")
    parser.add_argument("--host", default="", help="Expected hostname for regional subdomain city mismatch check (e.g. ekb.example.ru)")
    parser.add_argument("--timeout", type=float, default=10.0, help="HTTP timeout in seconds (default: 10.0)")
    parser.add_argument("--strict", action="store_true", help="Treat warnings (BOM, missing blockquote/H2) as errors")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output structured JSON report")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    file_target = args.file_path or args.path
    if not file_target and not args.url:
        parser.print_usage(sys.stderr)
        sys.stderr.write("error: specify a local file path or --url\n")
        return 2

    try:
        if args.url:
            result = validate_url(args.url, host=args.host, timeout=args.timeout, strict=args.strict)
        else:
            result = validate_file(file_target, host=args.host, strict=args.strict)
    except (OSError, urllib.error.URLError) as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            sys.stderr.write(f"error: {exc}\n")
        return 2

    if args.as_json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(_format_human(result))

    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
