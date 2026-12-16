#!/usr/bin/env python3
"""Build the two-page static preview: match report and slip report.

Both report builders write a single standalone ``index.html``. This script
runs each one into a scratch directory, adds a small navigation bar that
links the two pages, and writes ``index.html`` and ``slip.html`` into the
output directory. The pages stay self-contained: no external requests, no
shared assets.

Usage:
    python3 tools/build_site.py --output-dir dist
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PAGES = (
    ("index.html", "build_demo.py", "Match report"),
    ("slip.html", "build_slip_demo.py", "Slip report"),
)

NAV_STYLE = (
    "display:flex;gap:.75rem;justify-content:center;align-items:center;"
    "padding:.6rem 1rem;font:600 14px/1.4 system-ui,sans-serif;"
    "background:#0f172a;color:#e2e8f0"
)
LINK_STYLE = "color:inherit;text-decoration:none;padding:.15rem .4rem;border-radius:4px"
CURRENT_STYLE = "background:#e2e8f0;color:#0f172a"


def fail(message: str) -> int:
    print(f"build_site: {message}", file=sys.stderr)
    return 2


def nav_html(current: str) -> str:
    links = []
    for name, _builder, label in PAGES:
        style = LINK_STYLE + (";" + CURRENT_STYLE if name == current else "")
        current_attr = ' aria-current="page"' if name == current else ""
        links.append(f'<a href="{name}" style="{style}"{current_attr}>{label}</a>')
    return f'<nav aria-label="Demo pages" style="{NAV_STYLE}">{"".join(links)}</nav>\n'


def inject_nav(page: str, current: str) -> str:
    marker = "<body>"
    if marker not in page:
        raise ValueError(f"{current}: no <body> tag to attach the navigation to")
    return page.replace(marker, marker + "\n" + nav_html(current), 1)


def output_dir_is_safe(output_dir: Path) -> None:
    if output_dir.exists() and not output_dir.is_dir():
        raise ValueError(f"refusing to write: {output_dir} exists and is not a directory")
    if output_dir.is_dir():
        allowed = {name for name, _builder, _label in PAGES}
        unexpected = sorted(entry.name for entry in output_dir.iterdir() if entry.name not in allowed)
        if unexpected:
            raise ValueError(
                f"refusing to write into {output_dir}: it contains other entries "
                f"({', '.join(unexpected)})"
            )


def build(output_dir: Path) -> list[Path]:
    output_dir_is_safe(output_dir)
    pages: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="courtpitch-site-") as tmp:
        for name, builder, _label in PAGES:
            scratch = Path(tmp) / name.replace(".html", "")
            result = subprocess.run(
                [sys.executable, str(ROOT / builder), "--output-dir", str(scratch)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                message = result.stderr.strip() or result.stdout.strip() or "no error output"
                raise RuntimeError(f"{builder} failed: {message}")
            source = scratch / "index.html"
            if not source.is_file():
                raise RuntimeError(f"{builder} did not write index.html")
            pages[name] = inject_nav(source.read_text(encoding="utf-8"), name)

    output_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, _builder, _label in PAGES:
        target = output_dir / name
        descriptor, temporary = tempfile.mkstemp(dir=str(output_dir), prefix=f".{name}-", suffix=".tmp")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(pages[name])
            os.chmod(temporary, 0o644)
            os.replace(temporary, target)
        except BaseException:
            if os.path.exists(temporary):
                os.unlink(temporary)
            raise
        written.append(target)
    return written


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build the two-page static preview.")
    parser.add_argument("--output-dir", required=True, help="Directory for index.html and slip.html.")
    args = parser.parse_args(argv)
    output_dir = Path(args.output_dir)
    try:
        written = build(output_dir)
    except (ValueError, RuntimeError, OSError) as error:
        return fail(str(error))
    for target in written:
        print(f"wrote {target} ({target.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
