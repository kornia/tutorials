#!/usr/bin/env python3
"""Single-inventory tooling for kornia/tutorials.

Reads tutorials_manifest.json to drive:
  - list-active: list the active nbs/<slug>.ipynb files for Makefile / CI execution
  - write-stubs: write lightweight valid .ipynb redirect stubs for retired/merged notebooks
  - write-redirects <site_dir>: emit HTML redirects for all retired/merged notebooks & aliases
  - verify <site_dir> [--check-outputs]: validate all 45 HTML paths, 20 stubs, and Quarto parity
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "tutorials_manifest.json"
SITE_URL = "https://www.kornia.org/tutorials"
REPO_URL = "https://github.com/kornia/tutorials"
RAW_BASE = "https://raw.githubusercontent.com/kornia/tutorials/master"
COLAB_BASE = "https://colab.sandbox.google.com/github/kornia/tutorials/blob"


class FigureParser(HTMLParser):
    """Collect images and caption text belonging to each rendered figure."""

    def __init__(self) -> None:
        super().__init__()
        self.figures: list[tuple[list[str], str]] = []
        self.stack: list[dict] = []
        self.in_caption = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "figure":
            self.stack.append({"alts": [], "caption": []})
        elif tag == "img" and self.stack:
            self.stack[-1]["alts"].append(dict(attrs).get("alt", ""))
        elif tag == "figcaption" and self.stack:
            self.in_caption += 1

    def handle_data(self, data: str) -> None:
        if self.stack and self.in_caption:
            self.stack[-1]["caption"].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "figcaption" and self.in_caption:
            self.in_caption -= 1
        elif tag == "figure" and self.stack:
            figure = self.stack.pop()
            self.figures.append((figure["alts"], " ".join("".join(figure["caption"]).split())))


def load_manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def render_redirect_html(target: str, label: str) -> str:
    esc_target = html.escape(target, quote=True)
    esc_label = html.escape(label)
    js_target = json.dumps(target)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="UTF-8">\n'
        f"  <title>Moved — {esc_label}</title>\n"
        '  <meta name="robots" content="noindex">\n'
        f'  <link rel="canonical" href="{esc_target}">\n'
        f'  <meta http-equiv="refresh" content="0; url={esc_target}">\n'
        f"  <script>window.location.replace({js_target} + window.location.hash);</script>\n"
        "</head>\n"
        "<body>\n"
        f'  <p>This tutorial has moved to <a href="{esc_target}">{esc_label}</a>.</p>\n'
        "</body>\n"
        "</html>\n"
    )


def cmd_list_active() -> int:
    m = load_manifest()
    for item in m["active"]:
        print(f"nbs/{item['slug']}.ipynb")
    return 0


def cmd_write_stubs() -> int:
    m = load_manifest()
    commit = m["original_commit"]
    for item in m["redirects"]:
        slug = item["slug"]
        authors = ", ".join(item["authors"])
        verb = "consolidated into" if item["kind"] == "merged" else "replaced by"
        orig_gh = f"{REPO_URL}/blob/{commit}/nbs/{slug}.ipynb"
        orig_colab = f"{COLAB_BASE}/{commit}/nbs/{slug}.ipynb"
        md = (
            f"# {item['original_title']} (Moved)\n\n"
            f"This tutorial has been {verb} **[{item['target_label']}]({item['target']})**.\n\n"
            f"- **Original author(s):** {authors}\n"
            f"- **Replacement:** [{item['target_label']}]({item['target']})\n"
            f"- **Archived original notebook:** [GitHub (`{commit}`)]({orig_gh}) · [Open archived revision in Colab]({orig_colab})\n"
        )
        lines = md.splitlines()
        src = [line + "\n" for line in lines[:-1]] + [lines[-1]]
        nb = {
            "cells": [
                {
                    "cell_type": "markdown",
                    "metadata": {},
                    "source": src,
                }
            ],
            "metadata": {
                "kernelspec": {
                    "display_name": "Python 3",
                    "language": "python",
                    "name": "python3",
                },
                "language_info": {"name": "python"},
            },
            "nbformat": 4,
            "nbformat_minor": 5,
        }
        out_path = ROOT / "nbs" / f"{slug}.ipynb"
        out_path.write_text(json.dumps(nb, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {len(m['redirects'])} valid redirect stub notebooks in nbs/.")
    return 0


def cmd_write_redirects(site_dir: Path) -> int:
    m = load_manifest()
    nbs_out = site_dir / "nbs"
    nbs_out.mkdir(parents=True, exist_ok=True)
    count = 0
    for item in m["redirects"] + m["retired_aliases"]:
        out = nbs_out / f"{item['slug']}.html"
        out.write_text(render_redirect_html(item["target"], item["target_label"]), encoding="utf-8")
        count += 1
    print(f"Wrote {count} HTML redirect pages into {nbs_out}/.")
    return 0


def _extract_meta(text: str, name: str) -> str:
    m = re.search(rf'<meta\s+name="{re.escape(name)}"\s+content="([^"]*)"', text, re.I)
    return html.unescape(m.group(1)).strip() if m else ""


def _extract_prop(text: str, prop: str) -> str:
    m = re.search(rf'<meta\s+property="{re.escape(prop)}"\s+content="([^"]*)"', text, re.I)
    return html.unescape(m.group(1)).strip() if m else ""


def _extract_title(text: str) -> str:
    m = re.search(r"<title>(.*?)</title>", text, re.S | re.I)
    if not m:
        return ""
    raw = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
    return re.sub(r"\s*[–—-]\s*kornia\.org\s*$", "", raw).strip()


def _upsert_head_tags(text: str, *, canonical: str, extra_head: str, json_ld: dict) -> str:
    # Normalize or insert canonical URL
    canon_tag = f'<link rel="canonical" href="{html.escape(canonical, quote=True)}">'
    if re.search(r'<link\s+[^>]*rel="canonical"[^>]*>', text, re.I):
        text = re.sub(r'<link\s+[^>]*rel="canonical"[^>]*>', canon_tag, text, count=1, flags=re.I)
    else:
        text = text.replace("</head>", f"{canon_tag}\n</head>", 1)

    # Remove any previous injected SEO block so re-runs stay idempotent
    text = re.sub(r"\n?<!-- kornia-seo:start -->.*?<!-- kornia-seo:end -->\n?", "\n", text, flags=re.S)
    ld_json = json.dumps(json_ld, ensure_ascii=False, indent=2)
    block = (
        "<!-- kornia-seo:start -->\n"
        f"{extra_head}"
        '<script type="application/ld+json">\n'
        f"{ld_json}\n"
        "</script>\n"
        "<!-- kornia-seo:end -->\n"
    )
    return text.replace("</head>", f"{block}</head>", 1)


def cmd_enhance_seo(site_dir: Path) -> int:
    m = load_manifest()
    active = m["active"]
    nbs_out = site_dir / "nbs"
    guides: list[dict[str, str]] = []

    for item in active:
        slug = item["slug"]
        tier = item.get("tier", "specialist")
        p = nbs_out / f"{slug}.html"
        if not p.exists():
            continue
        txt = p.read_text(encoding="utf-8")
        title = _extract_title(txt) or slug.replace("_", " ").title()
        desc = _extract_meta(txt, "description") or _extract_prop(txt, "og:description")
        author_raw = _extract_meta(txt, "author") or "The Kornia team"
        date_iso = _extract_meta(txt, "dcterms.date")
        og_img = _extract_prop(txt, "og:image") or f"{SITE_URL}/tutorials/assets/{slug}.png"
        url = f"{SITE_URL}/nbs/{slug}.html"
        raw_nb = f"{RAW_BASE}/nbs/{slug}.ipynb"
        colab_url = f"{COLAB_BASE}/master/nbs/{slug}.ipynb"

        authors = [a.strip() for a in author_raw.split(",") if a.strip()]
        author_ld: dict | list[dict] = (
            [{"@type": "Person", "name": a} for a in authors]
            if len(authors) > 1
            else {"@type": "Organization" if "kornia" in author_raw.lower() else "Person", "name": authors[0] if authors else author_raw}
        )
        article_ld: dict = {
            "@type": ["TechArticle", "LearningResource"],
            "headline": title,
            "name": title,
            "description": desc,
            "url": url,
            "author": author_ld,
            "publisher": {"@type": "Organization", "name": "Kornia", "url": "https://www.kornia.org/"},
            "image": og_img,
            "isPartOf": {"@type": "CollectionPage", "name": "Kornia Tutorials", "url": f"{SITE_URL}/"},
            "codeRepository": REPO_URL,
            "programmingLanguage": "Python",
            "mainEntityOfPage": {"@type": "WebPage", "@id": url},
        }
        if date_iso:
            article_ld["datePublished"] = date_iso

        json_ld = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "BreadcrumbList",
                    "itemListElement": [
                        {"@type": "ListItem", "position": 1, "name": "Kornia", "item": "https://www.kornia.org/"},
                        {"@type": "ListItem", "position": 2, "name": "Tutorials", "item": f"{SITE_URL}/"},
                        {"@type": "ListItem", "position": 3, "name": title, "item": url},
                    ],
                },
                article_ld,
            ],
        }
        extra = (
            f'<link rel="alternate" type="application/x-ipynb+json" title="{html.escape(title, quote=True)} (.ipynb)" href="{html.escape(raw_nb, quote=True)}">\n'
            f'<meta property="og:url" content="{html.escape(url, quote=True)}">\n'
        )
        p.write_text(_upsert_head_tags(txt, canonical=url, extra_head=extra, json_ld=json_ld), encoding="utf-8")
        guides.append(
            {
                "slug": slug,
                "tier": tier,
                "title": title,
                "description": desc,
                "author": author_raw,
                "url": url,
                "raw_nb": raw_nb,
                "colab": colab_url,
            }
        )

    # Enhance tutorials index.html
    index_path = site_dir / "index.html"
    if index_path.exists():
        itxt = index_path.read_text(encoding="utf-8")
        idesc = (
            _extract_meta(itxt, "description")
            or _extract_prop(itxt, "og:description")
            or "Reproducible end-to-end computer vision tutorials for Kornia (PyTorch) and kornia-rs (Rust). Every notebook runs in Google Colab."
        )
        extra_idx = ""
        if not _extract_meta(itxt, "description"):
            extra_idx += f'<meta name="description" content="{html.escape(idesc, quote=True)}">\n'
        extra_idx += (
            f'<meta property="og:url" content="{SITE_URL}/">\n'
            f'<link rel="alternate" type="text/plain" title="Kornia Tutorials llms.txt" href="{SITE_URL}/llms.txt">\n'
        )
        idx_ld = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "BreadcrumbList",
                    "itemListElement": [
                        {"@type": "ListItem", "position": 1, "name": "Kornia", "item": "https://www.kornia.org/"},
                        {"@type": "ListItem", "position": 2, "name": "Tutorials", "item": f"{SITE_URL}/"},
                    ],
                },
                {
                    "@type": "CollectionPage",
                    "name": "Kornia Tutorials",
                    "description": idesc,
                    "url": f"{SITE_URL}/",
                    "mainEntity": {
                        "@type": "ItemList",
                        "itemListElement": [
                            {
                                "@type": "ListItem",
                                "position": i + 1,
                                "name": g["title"],
                                "url": g["url"],
                            }
                            for i, g in enumerate(guides)
                        ],
                    },
                },
            ],
        }
        index_path.write_text(
            _upsert_head_tags(itxt, canonical=f"{SITE_URL}/", extra_head=extra_idx, json_ld=idx_ld),
            encoding="utf-8",
        )

    # Quarto lists index.html, while the catalog and its canonical link use the directory URL.
    sitemap = site_dir / "sitemap.xml"
    xml = sitemap.read_text(encoding="utf-8")
    sitemap.write_text(xml.replace(f"<loc>{SITE_URL}/index.html</loc>", f"<loc>{SITE_URL}/</loc>"), encoding="utf-8")

    # Generate _site/llms.txt
    llms_lines = [
        "# Kornia Tutorials",
        "",
        "> Reproducible end-to-end computer vision tutorials and runnable Jupyter notebooks for Kornia (PyTorch) and kornia-rs (Rust). Every notebook runs in Google Colab.",
        "",
        f"- [Tutorials Index]({SITE_URL}/): Filterable catalog of {len(guides)} runnable guides",
        "- [Kornia Site Index (llms.txt)](https://www.kornia.org/llms.txt): Full Kornia ecosystem index",
        "- [Kornia API Docs (llms.txt)](https://kornia.readthedocs.io/en/latest/llms.txt): PyTorch API reference for agents",
        f"- [Source Repository]({REPO_URL}): Jupyter notebooks and build scripts",
        "",
        "## Featured Runnable Guides",
        "",
    ]
    for g in [x for x in guides if x["tier"] == "featured"]:
        llms_lines.append(
            f"- [{g['title']}]({g['url']}): {g['description']} ([.ipynb]({g['raw_nb']}) | [Colab]({g['colab']}))"
        )
    llms_lines += ["", "## Specialist Guides", ""]
    for g in [x for x in guides if x["tier"] != "featured"]:
        llms_lines.append(
            f"- [{g['title']}]({g['url']}): {g['description']} ([.ipynb]({g['raw_nb']}) | [Colab]({g['colab']}))"
        )
    (site_dir / "llms.txt").write_text("\n".join(llms_lines) + "\n", encoding="utf-8")
    print(f"Enhanced SEO/JSON-LD on {len(guides) + 1} pages and wrote {site_dir / 'llms.txt'}.")
    return 0


def cmd_verify(site_dir: Path, check_outputs: bool) -> int:
    m = load_manifest()
    commit = m["original_commit"]
    nbs_out = site_dir / "nbs"
    errors: list[str] = []

    active_slugs = [item["slug"] for item in m["active"]]
    redirect_slugs = [item["slug"] for item in m["redirects"]]
    retired_alias_slugs = [item["slug"] for item in m["retired_aliases"]]
    quarto_aliases = [(a, item["slug"]) for item in m["active"] for a in item.get("aliases", [])]

    sitemap = site_dir / "sitemap.xml"
    if not sitemap.exists():
        errors.append("Missing tutorials sitemap")
    else:
        urls = [loc.text for loc in ET.parse(sitemap).iterfind(".//{*}loc")]
        if urls.count(f"{SITE_URL}/") != 1 or f"{SITE_URL}/index.html" in urls:
            errors.append(f"Expected a single canonical catalog URL in sitemap: {SITE_URL}/")

    # 1. Verify active HTML guides exist and are real Quarto pages (not redirects/stubs)
    with_out = 0
    with_display = 0
    kornia_warnings: list[str] = []
    warn_re = re.compile(
        r"(?:DeprecationWarning|FutureWarning|BoxFrameWarning|UserWarning):[^\n<]*(?:kornia|bbox|image_to_tensor|tensor_to_image|draw_rectangle)[^\n<]*",
        re.I,
    )
    for slug in active_slugs:
        p = nbs_out / f"{slug}.html"
        if not p.exists():
            errors.append(f"Missing active guide HTML: {p}")
            continue
        txt = p.read_text(encoding="utf-8")
        if 'http-equiv="refresh"' in txt or "This tutorial has moved to" in txt:
            errors.append(f"Active guide rendered as redirect: {p}")
        if 'rel="canonical"' not in txt:
            errors.append(f"Active guide missing canonical link: {p}")
        if 'application/ld+json' not in txt:
            errors.append(f"Active guide missing JSON-LD: {p}")
        if "cell-output" in txt:
            with_out += 1
        if "cell-output-display" in txt:
            with_display += 1
        for tag in re.findall(r"<img\b[^>]*>", txt, re.I):
            if "figure-html/" in tag and not re.search(r'\balt="[^"]*[^"\s][^"]*"', tag, re.I):
                errors.append(f"Missing figure description in {slug}. Set fig-alt in the notebook cell metadata.")
        if check_outputs:
            parser = FigureParser()
            parser.feed(txt)
            notebook = json.loads((ROOT / "nbs" / f"{slug}.ipynb").read_text(encoding="utf-8"))
            for cell in notebook.get("cells", []):
                metadata = cell.get("metadata", {})
                if "fig-cap" not in metadata:
                    continue
                caption = " ".join(metadata["fig-cap"].split())
                alt = metadata.get("fig-alt")
                if not any(alt in alts and caption == rendered for alts, rendered in parser.figures):
                    errors.append(f"Missing figure caption attached to its image in {slug}: {caption}")
            for stderr_blk in re.findall(r'<div class="cell-output cell-output-stderr">(.*?)</div>', txt, re.S):
                plain = html.unescape(re.sub(r"<[^>]+>", "", stderr_blk))
                for wm in warn_re.finditer(plain):
                    kornia_warnings.append(f"{slug}: {wm.group(0).strip()}")

    if check_outputs:
        if with_out != len(active_slugs):
            errors.append(f"Expected all {len(active_slugs)} active guides to contain cell-output, got {with_out}")
        im_txt = (nbs_out / "image_matching.html").read_text(encoding="utf-8")
        if "cell-output-display" not in im_txt:
            errors.append("image_matching.html is missing cell-output-display visual outputs")
        if kornia_warnings:
            print(f"Kornia warnings detected in executed tutorial outputs ({len(kornia_warnings)}):")
            for w in kornia_warnings[:25]:
                print(f"  WARNING: {w}")
            # Fail on Kornia deprecation / BoxFrame warnings so noisy diagnostics don't regress
            fatal_warns = [w for w in kornia_warnings if "DeprecationWarning" in w or "BoxFrameWarning" in w]
            if fatal_warns:
                errors.append(
                    f"Found {len(fatal_warns)} Kornia DeprecationWarning/BoxFrameWarning message(s) in executed outputs"
                )

    # 2. Verify retired/merged HTML redirects point to exact targets and were NOT overwritten by stubs
    for item in m["redirects"] + m["retired_aliases"]:
        slug = item["slug"]
        p = nbs_out / f"{slug}.html"
        if not p.exists():
            errors.append(f"Missing redirect HTML: {p}")
            continue
        txt = p.read_text(encoding="utf-8")
        if 'http-equiv="refresh"' not in txt or item["target"] not in txt:
            errors.append(f"Redirect HTML {p} does not redirect to {item['target']}")
        if "quarto-content" in txt:
            errors.append(f"Stub notebook was rendered by Quarto over redirect: {p}")

    # 3. Verify Quarto-managed aliases for active guides
    for alias, target_slug in quarto_aliases:
        p = nbs_out / f"{alias}.html"
        if not p.exists():
            errors.append(f"Missing Quarto alias HTML: {p}")
            continue
        txt = p.read_text(encoding="utf-8")
        if f"{target_slug}.html" not in txt or "window.location.replace" not in txt:
            errors.append(f"Quarto alias {p} does not redirect to {target_slug}.html")

    # 4. Verify all 20 retired/merged stub notebooks in nbs/
    for item in m["redirects"]:
        slug = item["slug"]
        nb_path = ROOT / "nbs" / f"{slug}.ipynb"
        if not nb_path.exists():
            errors.append(f"Missing stub notebook: {nb_path}")
            continue
        nb = json.loads(nb_path.read_text(encoding="utf-8"))
        if any(c.get("cell_type") == "code" for c in nb.get("cells", [])):
            errors.append(f"Stub notebook {nb_path} should not contain executable code cells")
        body = "".join("".join(c.get("source", [])) for c in nb.get("cells", []))
        for req in (item["target"], commit, item["authors"][0]):
            if req not in body:
                errors.append(f"Stub notebook {nb_path} missing required text: {req!r}")

    # 5. Verify index.html SEO and llms.txt
    idx_path = site_dir / "index.html"
    if idx_path.exists():
        itxt = idx_path.read_text(encoding="utf-8")
        if 'rel="canonical"' not in itxt:
            errors.append(f"Tutorials index missing canonical link: {idx_path}")
        if not re.search(r'<meta\s+name="description"', itxt, re.I):
            errors.append(f"Tutorials index missing meta description: {idx_path}")
        if "application/ld+json" not in itxt:
            errors.append(f"Tutorials index missing JSON-LD: {idx_path}")
    llms_path = site_dir / "llms.txt"
    if not llms_path.exists() or not llms_path.read_text(encoding="utf-8").strip():
        errors.append(f"Missing or empty llms.txt: {llms_path}")

    # 6. Verify _quarto.yml project.render matches active list exactly
    qy = (ROOT / "_quarto.yml").read_text(encoding="utf-8")
    for slug in active_slugs:
        if f"nbs/{slug}.ipynb" not in qy:
            errors.append(f"_quarto.yml missing active notebook: nbs/{slug}.ipynb")
    for slug in redirect_slugs:
        if f"nbs/{slug}.ipynb" in qy:
            errors.append(f"_quarto.yml must not render stub notebook: nbs/{slug}.ipynb")

    total_paths = len(active_slugs) + len(redirect_slugs) + len(retired_alias_slugs) + len(quarto_aliases)
    print(
        f"Verified {total_paths} HTML paths "
        f"({len(active_slugs)} active guides, {len(redirect_slugs)} former paths, "
        f"{len(retired_alias_slugs) + len(quarto_aliases)} aliases) and {len(redirect_slugs)} stub notebooks."
    )
    if check_outputs:
        print(f"Cell outputs: {with_out}/{len(active_slugs)} with cell-output, {with_display}/{len(active_slugs)} with cell-output-display.")

    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print("ALL VERIFICATION CHECKS PASSED!")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage kornia/tutorials inventory, stubs, and redirects.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list-active")
    sub.add_parser("write-stubs")
    p_red = sub.add_parser("write-redirects")
    p_red.add_argument("site_dir", type=Path)
    p_seo = sub.add_parser("enhance-seo")
    p_seo.add_argument("site_dir", type=Path)
    p_ver = sub.add_parser("verify")
    p_ver.add_argument("site_dir", type=Path)
    p_ver.add_argument("--check-outputs", action="store_true")

    args = parser.parse_args()
    if args.cmd == "list-active":
        return cmd_list_active()
    if args.cmd == "write-stubs":
        return cmd_write_stubs()
    if args.cmd == "write-redirects":
        return cmd_write_redirects(args.site_dir)
    if args.cmd == "enhance-seo":
        return cmd_enhance_seo(args.site_dir)
    if args.cmd == "verify":
        return cmd_verify(args.site_dir, args.check_outputs)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
