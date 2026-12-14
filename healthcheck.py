#!/usr/bin/env python3
"""
Site health check for discusguides.com (petzonesd/discusguides).

Checks:
  - internal links resolve to real files
  - images referenced exist on disk
  - JSON-LD blocks are valid JSON
  - sitemap.xml has exactly one entry per real HTML file (byte-exact parity)
  - llms.txt links all resolve to real files
  - footer sibling cross-links (Pet Zone SD, Masterscaper, Apistogrammarama,
    Flowerhorn Hobby, Got Kok?, Fish & Coffee) present on every page
  - author byline ("Pet Zone SD Team") present on hub/article pages
    (home is exempt by design: WebSite+publisher pattern)
  - meta title/description length warnings (informational only)

Run from the repo root: python3 healthcheck.py
"""
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.abspath(__file__))

SIBLINGS = [
    "petzonesd.com",
    "masterscaper.com",
    "apistogrammarama.com",
    "flowerhornhobby.com",
    "gotkok.com",
    "fishandcoffee.com",
]

AUTHOR_EXEMPT = {"index.html"}  # homepage: WebSite+publisher, no author box


def find_html_files():
    out = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        if ".git" in dirpath.split(os.sep):
            continue
        for fn in filenames:
            if fn.endswith(".html"):
                out.append(os.path.relpath(os.path.join(dirpath, fn), ROOT))
    return sorted(out)


class LinkImgExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.imgs = []
        self.jsonld_blocks = []
        self._in_jsonld = False
        self._jsonld_buf = []
        self.text_chunks_by_tag = {}
        self._cur_tag_stack = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and "href" in attrs:
            self.links.append(attrs["href"])
        if tag == "img" and "src" in attrs:
            self.imgs.append(attrs["src"])
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self._in_jsonld = True
            self._jsonld_buf = []

    def handle_endtag(self, tag):
        if tag == "script" and self._in_jsonld:
            self._in_jsonld = False
            self.jsonld_blocks.append("".join(self._jsonld_buf))

    def handle_data(self, data):
        if self._in_jsonld:
            self._jsonld_buf.append(data)


def resolve_link(src_file, href):
    """Resolve an href relative to src_file's directory; return abs fs path or None if external/anchor/mailto."""
    if href.startswith(("http://", "https://", "mailto:", "tel:", "javascript:", "#")):
        return None
    href_path = href.split("#")[0].split("?")[0]
    if href_path == "":
        return None
    if href_path.startswith("/"):
        fs_path = os.path.join(ROOT, href_path.lstrip("/"))
    else:
        fs_path = os.path.join(ROOT, os.path.dirname(src_file), href_path)
    fs_path = os.path.normpath(fs_path)
    return fs_path


def main():
    errors = []
    warnings = []

    html_files = find_html_files()
    html_set = set(html_files)

    footer_missing = []
    author_missing = []

    for f in html_files:
        full = os.path.join(ROOT, f)
        with open(full, "r", encoding="utf-8") as fh:
            content = fh.read()

        parser = LinkImgExtractor()
        parser.feed(content)

        # Links
        for href in parser.links:
            target = resolve_link(f, href)
            if target is None:
                continue
            # directory index shorthand
            if os.path.isdir(target):
                target = os.path.join(target, "index.html")
            if not os.path.isfile(target):
                errors.append(f"[BROKEN LINK] {f}: href='{href}' -> missing {os.path.relpath(target, ROOT)}")

        # Images
        for src in parser.imgs:
            if src.startswith(("http://", "https://", "data:")):
                continue
            target = resolve_link(f, src)
            if target is None:
                continue
            if not os.path.isfile(target):
                errors.append(f"[BROKEN IMAGE] {f}: src='{src}' -> missing {os.path.relpath(target, ROOT)}")

        # JSON-LD validity
        for block in parser.jsonld_blocks:
            block_stripped = block.strip()
            if not block_stripped:
                continue
            try:
                json.loads(block_stripped)
            except json.JSONDecodeError as e:
                errors.append(f"[INVALID JSON-LD] {f}: {e}")

        # Footer sibling cross-links
        missing_sibs = [s for s in SIBLINGS if s not in content]
        if missing_sibs:
            footer_missing.append((f, missing_sibs))

        # Author byline check (Pet Zone SD Team), skip exempt pages
        if f not in AUTHOR_EXEMPT:
            if "Pet Zone SD Team" not in content:
                author_missing.append(f)

        # Meta title/description length (informational)
        title_m = re.search(r"<title>(.*?)</title>", content, re.DOTALL)
        if title_m:
            title_len = len(title_m.group(1).strip())
            if title_len > 60:
                warnings.append(f"[TITLE LEN {title_len}] {f}")
        desc_m = re.search(r'<meta\s+name=["\']description["\']\s+content=["\'](.*?)["\']', content, re.DOTALL)
        if desc_m:
            desc_len = len(desc_m.group(1).strip())
            if desc_len > 160:
                warnings.append(f"[DESC LEN {desc_len}] {f}")

    if footer_missing:
        for f, sibs in footer_missing:
            errors.append(f"[MISSING FOOTER SIBLING(S)] {f}: missing {sibs}")

    if author_missing:
        for f in author_missing:
            warnings.append(f"[NO AUTHOR BYLINE] {f} (verify this page type is exempt by design)")

    # Sitemap parity
    sitemap_path = os.path.join(ROOT, "sitemap.xml")
    if os.path.isfile(sitemap_path):
        try:
            tree = ET.parse(sitemap_path)
            ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
            locs = [el.text.strip() for el in tree.getroot().findall("s:url/s:loc", ns)]
            sitemap_paths = set()
            for loc in locs:
                m = re.search(r"https?://[^/]+/?(.*)", loc)
                rel = m.group(1) if m else ""
                if rel == "" or rel.endswith("/"):
                    rel = rel + "index.html"
                sitemap_paths.add(rel.rstrip("/") if rel != "index.html" else rel)
            # Normalize html_set entries the same way for comparison
            norm_html = set(html_files)
            missing_from_sitemap = norm_html - sitemap_paths
            extra_in_sitemap = sitemap_paths - norm_html
            if missing_from_sitemap:
                errors.append(f"[SITEMAP GAP] files missing from sitemap.xml: {sorted(missing_from_sitemap)}")
            if extra_in_sitemap:
                errors.append(f"[SITEMAP STALE] sitemap.xml entries with no matching file: {sorted(extra_in_sitemap)}")
            print(f"Sitemap parity: {len(norm_html) - len(missing_from_sitemap)}/{len(norm_html)} files present, {len(locs)} sitemap entries")
        except ET.ParseError as e:
            errors.append(f"[SITEMAP INVALID XML] {e}")
    else:
        warnings.append("[NO SITEMAP] sitemap.xml not found")

    # llms.txt parity
    llms_path = os.path.join(ROOT, "llms.txt")
    if os.path.isfile(llms_path):
        with open(llms_path, "r", encoding="utf-8") as fh:
            llms_content = fh.read()
        llms_links = re.findall(r"https?://(?:www\.)?discusguides\.com(/[^\s)]*)", llms_content)
        checked = 0
        broken_llms = []
        for link in llms_links:
            link_path = link.split("#")[0]
            if link_path.startswith("http"):
                continue
            target = resolve_link("llms.txt", link_path if not link_path.startswith("/") else link_path)
            if target is None:
                continue
            checked += 1
            if os.path.isdir(target):
                target = os.path.join(target, "index.html")
            if not os.path.isfile(target):
                broken_llms.append(link)
        if broken_llms:
            errors.append(f"[LLMS.TXT BROKEN LINKS] {broken_llms}")
        print(f"llms.txt: {checked - len(broken_llms)}/{checked} links resolve")
    else:
        warnings.append("[NO LLMS.TXT] llms.txt not found")

    print(f"\nChecked {len(html_files)} HTML files.")
    print(f"\n{len(errors)} error(s), {len(warnings)} warning(s)\n")

    if warnings:
        print("--- WARNINGS ---")
        for w in warnings:
            print(w)

    if errors:
        print("\n--- ERRORS ---")
        for e in errors:
            print(e)
        sys.exit(1)
    else:
        print("All checks passed clean.")
        sys.exit(0)


if __name__ == "__main__":
    main()
