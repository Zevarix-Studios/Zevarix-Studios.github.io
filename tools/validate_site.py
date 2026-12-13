#!/usr/bin/env python3
"""Deterministic source validation for the Zevarix Studios public site."""

from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
CANONICAL_ORIGIN = "https://zevarix.com/"
REQUIRED_FILES = {
    "index.html", "site.css", "site-accessibility.css",
    "site-brand-controls.css", "site-planet.css",
    "site-public-brand.css", "site-easter-egg.css",
    "site.js", "CNAME", "robots.txt", "sitemap.xml", ".nojekyll",
}


class ReferenceParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.refs: list[str] = []
        self.canonicals: list[str] = []
        self.meta: dict[tuple[str, str], str] = {}
        self.json_ld: list[str] = []
        self._json_ld_parts: list[str] | None = None

    def handle_data(self, data: str) -> None:
        if self._json_ld_parts is not None:
            self._json_ld_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._json_ld_parts is not None:
            self.json_ld.append("".join(self._json_ld_parts))
            self._json_ld_parts = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value for key, value in attrs if value is not None}
        if tag == "script" and values.get("type") == "application/ld+json":
            self._json_ld_parts = []
        for key in ("href", "src"):
            value = values.get(key)
            if value:
                self.refs.append(value)

        if tag == "link" and values.get("rel") == "canonical":
            href = values.get("href")
            if href:
                self.canonicals.append(href)

        if tag == "meta" and "content" in values:
            if "name" in values:
                self.meta[("name", values["name"])] = values["content"]
            if "property" in values:
                self.meta[("property", values["property"])] = values["content"]


def _local_path(root: Path, value: str) -> Path | None:
    if value.startswith(("#", "mailto:", "tel:", "data:")):
        return None
    parsed = urlparse(value)
    if parsed.scheme or parsed.netloc:
        return None
    clean = value.split("?", 1)[0].split("#", 1)[0].lstrip("/")
    return root / clean if clean else None


def validate_identity(parser: ReferenceParser) -> list[str]:
    """Check the canonical site and studio identities without external requests."""
    try:
        if len(parser.json_ld) != 1:
            return ["expected exactly one homepage JSON-LD identity graph"]
        data = json.loads(parser.json_ld[0])
        if not isinstance(data, dict) or data.get("@context") != "https://schema.org":
            return ["homepage JSON-LD must use the schema.org context"]
        graph = data.get("@graph")
        if not isinstance(graph, list) or len(graph) != 2 or not all(isinstance(node, dict) for node in graph):
            return ["homepage identity graph must contain exactly two objects"]
        nodes = {node.get("@type"): node for node in graph}
        if set(nodes) != {"WebSite", "Organization"}:
            return ["homepage identity graph must define WebSite and Organization"]
        website, studio = nodes["WebSite"], nodes["Organization"]
        for identity in (website, studio):
            if (identity.get("name"), identity.get("alternateName"), identity.get("url")) != (
                "Zevarix Studios", "Zevarix", CANONICAL_ORIGIN
            ):
                return ["JSON-LD identity must use the canonical Zevarix name, alias, and URL"]
        if website.get("@id") != CANONICAL_ORIGIN + "#website" or studio.get("@id") != CANONICAL_ORIGIN + "#organization":
            return ["JSON-LD identities must use stable canonical IDs"]
        if website.get("publisher") != {"@id": studio["@id"]}:
            return ["WebSite publisher must reference the studio organization"]
        if parser.meta.get(("property", "og:site_name")) != website["name"]:
            return ["og:site_name must agree with the structured site name"]
        if studio.get("sameAs") != ["https://github.com/Zevarix-Studios"] or studio["sameAs"][0] not in parser.refs:
            return ["studio sameAs must identify the linked public organization profile"]
        founder = studio.get("founder")
        if (not isinstance(founder, dict) or founder.get("@type") != "Person"
                or founder.get("name") != "Peder Klockmann"
                or founder.get("url") != "https://www.pederklockmann.com/"
                or founder["url"] not in parser.refs):
            return ["studio founder must identify the linked public personal portfolio"]
        if studio.get("logo") != "https://avatars.githubusercontent.com/u/321502725?s=512&v=4" or studio["logo"] not in parser.refs:
            return ["studio logo must match an existing public brand image"]
    except (TypeError, ValueError):
        return ["homepage identity graph contains invalid JSON-LD"]
    return []


def validate_site(root: Path) -> list[str]:
    errors: list[str] = []
    for relative in sorted(REQUIRED_FILES):
        if not (root / relative).is_file():
            errors.append(f"missing required file: {relative}")

    index = root / "index.html"
    if not index.is_file():
        return errors

    parser = ReferenceParser()
    parser.feed(index.read_text(encoding="utf-8"))
    errors.extend(validate_identity(parser))

    if parser.canonicals != [CANONICAL_ORIGIN]:
        errors.append("index.html must contain exactly one canonical zevarix.com URL")

    required_meta = {
        ("name", "description"),
        ("name", "twitter:card"),
        ("property", "og:title"),
        ("property", "og:description"),
        ("property", "og:url"),
        ("property", "og:image"),
    }
    for key in sorted(required_meta):
        if not parser.meta.get(key):
            errors.append(f"missing metadata: {key[1]}")

    if parser.meta.get(("property", "og:url")) != CANONICAL_ORIGIN:
        errors.append("og:url must match the canonical origin")

    for value in parser.refs:
        local = _local_path(root, value)
        if local is not None and not local.exists():
            errors.append(f"missing local HTML reference: {value}")

    if (root / "CNAME").is_file():
        if (root / "CNAME").read_text(encoding="utf-8").strip() != "zevarix.com":
            errors.append("CNAME must contain zevarix.com")

    robots = root / "robots.txt"
    if robots.is_file() and "Sitemap: https://zevarix.com/sitemap.xml" not in robots.read_text(encoding="utf-8"):
        errors.append("robots.txt must point at the canonical sitemap")

    sitemap = root / "sitemap.xml"
    if sitemap.is_file():
        try:
            tree = ET.parse(sitemap)
            locations = [element.text for element in tree.findall("{*}url/{*}loc")]
            if locations != [CANONICAL_ORIGIN]:
                errors.append("sitemap.xml must contain only the canonical root URL")
        except ET.ParseError as exc:
            errors.append(f"sitemap.xml is invalid XML: {exc}")

    key_files = [
        path for path in root.glob("*.txt")
        if re.fullmatch(r"[0-9a-f]{32}\.txt", path.name)
    ]
    if len(key_files) != 1:
        errors.append("expected exactly one 32-hex IndexNow key file")
    else:
        key = key_files[0].stem
        if key_files[0].read_text(encoding="utf-8").strip() != key:
            errors.append("IndexNow key file content must match its filename")
        workflow = root / ".github" / "workflows" / "indexnow.yml"
        if workflow.is_file():
            text = workflow.read_text(encoding="utf-8")
            if f"INDEXNOW_KEY: {key}" not in text:
                errors.append("IndexNow workflow key does not match the published key file")

    for workflow in sorted((root / ".github" / "workflows").glob("*.yml")):
        for line_number, line in enumerate(workflow.read_text(encoding="utf-8").splitlines(), 1):
            match = re.search(r"\buses:\s*[^@\s]+@([^\s#]+)", line)
            if match and not re.fullmatch(r"[0-9a-f]{40}", match.group(1)):
                errors.append(f"{workflow.relative_to(root)}:{line_number}: action is not pinned to a full SHA")

    return errors


def main() -> int:
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT
    errors = validate_site(root)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print("Public site source validation PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
