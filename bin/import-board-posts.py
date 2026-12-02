#!/usr/bin/env python3
"""Import public, listed, dated board pins into the site's metadata index.

Usage: python3 bin/import-board-posts.py PINS_DIR [--board URL]
Pin sources are read-only; no post bodies are copied into the index.
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import date
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BOARD = "https://board.pknull.duckdns.org"
DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
IMAGE_PATTERN = re.compile(r"!\[[^\]]*\]\(([^\s()]+)\)")


def is_date(value) -> bool:
    if not isinstance(value, str) or not DATE_PATTERN.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def first_image(markdown: str) -> str | None:
    """Return the first inline image with a relative file destination."""
    for match in IMAGE_PATTERN.finditer(markdown):
        file = match.group(1)
        parsed = urlsplit(file)
        if (parsed.scheme or parsed.netloc or not parsed.path
                or parsed.path.startswith("/") or ".." in PurePosixPath(parsed.path).parts):
            continue
        return file
    return None


def load_pins(pins_dir: Path, board: str):
    posts = []
    for folder in sorted(pins_dir.iterdir()):
        if not folder.is_dir():
            continue
        if not is_date(folder.name):
            print(f"Skipped {folder.name}: folder name is not a YYYY-MM-DD date")
            continue
        try:
            meta = json.loads((folder / "app.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"Skipped {folder.name}: cannot read app.json ({exc})")
            continue
        if not isinstance(meta, dict):
            print(f"Skipped {folder.name}: app.json must be an object")
            continue
        reasons = []
        if not is_date(meta.get("published")):
            reasons.append("published is unset or not a YYYY-MM-DD date")
        if meta.get("read", "public") != "public":
            reasons.append("read is not public")
        if meta.get("listed") is not True:
            reasons.append("listed is not true")
        if reasons:
            print(f"Skipped {folder.name}: {', '.join(reasons)}")
            continue
        try:
            body = (folder / "www" / "index.md").read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            print(f"Skipped {folder.name}: cannot read www/index.md ({exc})")
            continue
        url = f"{board.rstrip('/')}/{folder.name}/"
        img = first_image(body)
        posts.append({
            "slug": folder.name,
            "date": folder.name,
            "title": meta.get("title", ""),
            "blurb": meta.get("description", ""),
            "url": url,
            "img": url + img if img else None,
        })
    return sorted(posts, key=lambda post: post["date"], reverse=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pins_dir", type=Path, metavar="PINS_DIR")
    parser.add_argument("--board", default=DEFAULT_BOARD, metavar="URL")
    args = parser.parse_args(argv)
    if not args.pins_dir.is_dir():
        parser.error("PINS_DIR must be a directory")
    board = urlsplit(args.board)
    if board.scheme not in {"http", "https"} or not board.netloc or board.query or board.fragment:
        parser.error("--board must be an HTTP(S) URL without a query or fragment")

    posts = load_pins(args.pins_dir, args.board)
    content = (json.dumps(posts, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    output = ROOT / "board-posts.json"
    if output.exists() and output.read_bytes() == content:
        print(f"board-posts.json unchanged ({len(posts)} entries)")
    else:
        output.write_bytes(content)
        print(f"board-posts.json written ({len(posts)} entries)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
