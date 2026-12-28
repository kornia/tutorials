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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "tutorials_manifest.json"
REPO_URL = "https://github.com/kornia/tutorials"
COLAB_BASE = "https://colab.sandbox.google.com/github/kornia/tutorials/blob"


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


def cmd_verify(site_dir: Path, check_outputs: bool) -> int:
    m = load_manifest()
    commit = m["original_commit"]
    nbs_out = site_dir / "nbs"
    errors: list[str] = []

    active_slugs = [item["slug"] for item in m["active"]]
    redirect_slugs = [item["slug"] for item in m["redirects"]]
    retired_alias_slugs = [item["slug"] for item in m["retired_aliases"]]
    quarto_aliases = [(a, item["slug"]) for item in m["active"] for a in item.get("aliases", [])]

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
        if "cell-output" in txt:
            with_out += 1
        if "cell-output-display" in txt:
            with_display += 1
        if check_outputs:
            for stderr_blk in re.findall(r'<div class="cell-output cell-output-stderr">(.*?)</div>', txt, re.S):
                plain = html.unescape(re.sub(r"<[^>]+>", "", stderr_blk))
                for m in warn_re.finditer(plain):
                    kornia_warnings.append(f"{slug}: {m.group(0).strip()}")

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

    # 5. Verify _quarto.yml project.render matches active list exactly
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
    if args.cmd == "verify":
        return cmd_verify(args.site_dir, args.check_outputs)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
