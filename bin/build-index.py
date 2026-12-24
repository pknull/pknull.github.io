#!/usr/bin/env python3
"""Build the one-page site and its crawler files."""

from __future__ import annotations

import hashlib
import html
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

try:
    import markdown
except ImportError:
    print("ERROR: python-markdown is required. Install with: pip install markdown", file=sys.stderr)
    sys.exit(2)

try:
    from jinja2 import Environment, FileSystemLoader, select_autoescape
except ImportError:
    print("ERROR: Jinja2 is required. Install with: pip install jinja2", file=sys.stderr)
    sys.exit(2)


ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = ROOT / "templates"
TEMPLATE_NAME = "base.html"
REPOS_JSON = ROOT / "repos.json"
SITEMAP_XML = ROOT / "sitemap.xml"
IMAGE_VARIANTS_JSON = ROOT / "images" / "_variants.json"
INDEX_HTML = ROOT / "index.html"
NOT_FOUND_HTML = ROOT / "404.html"
LLMS_TXT = ROOT / "llms.txt"
LLMS_FULL_TXT = ROOT / "llms-full.txt"
SECURITY_TXT = ROOT / ".well-known" / "security.txt"

SITE_NAME = "PKNULL.AI"
SITE_DESCRIPTION = "Engineer, worldbuilder, late-night writer. About PK, with the projects on GitHub and the writing on a self-hosted board."
SITE_ROOT = "https://pknull.ai/"
OWN_HOSTS = {"pknull.ai", "www.pknull.ai"}
BOARD_URL = "https://board.pknull.duckdns.org"
PROJECTS_FEED = "https://raw.githubusercontent.com/pknull/pknull.github.io/projects-feed/repos.json"
DEFAULT_OG_IMAGE = "https://pknull.ai/images/meta_headshot-1440.webp"
DEFAULT_OG_IMAGE_WIDTH = 809
DEFAULT_OG_IMAGE_HEIGHT = 1079
AUTHOR_NAME = "Louis Grenzebach"
AUTHOR_URL = "https://pknull.ai/"
PICTURE_DEFAULT_SIZES = "(max-width: 720px) 100vw, 720px"
HERO_DESCRIPTORS = (
    "Engineer",
    "Worldbuilder",
    "Writer",
    "Keeper",
    "Coder",
    "Game Master",
    "Game Designer",
    "Pilot",
    "Martial Artist",
    "Aquarist",
    "Builder",
    "Curator",
    "Lorekeeper",
    "Discordian",
)
EDGE_ROTATION_PHRASES = (
    "holding it like water",
    "freshest cut on the longest circle",
    "not yet flag free",
    "ravens I betrayed",
    "an aged meat in the club",
    "Expectations hide the real person",
    "Bees don't tell flies about honey",
    "Someone built a you in their head.",
    "Don't stay up for what you won't wake for",
)

# The only address a listed repository may open.
REPOSITORY_PATTERN = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/?")
ANCHOR_PATTERN = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.DOTALL)
HREF_PATTERN = re.compile(r'\bhref="([^"]*)"')
# The mark and the spoken note every link off the site carries. js/app.js has the same pair.
OUTBOUND = (
    '<span class="out-mark" aria-hidden="true">\u2197\ufe0e</span>'
    '<span class="sr-only"> (opens elsewhere, in a new tab)</span>'
)

PROJECTS_NOTE = "Public ones open on GitHub, where the code lives; private ones have no link."
CORKBOARD_NOTE = "These open on a board I host myself. It answers visitors in the United States only."


def current_utc_date() -> date:
    """Return the build date independent of the runner's local timezone."""
    return datetime.now(timezone.utc).date()


def absolute_url(path: str) -> str:
    return SITE_ROOT.rstrip("/") + "/" + path.lstrip("/")


def validator_url_for(canonical: str) -> str:
    return "https://validator.w3.org/nu/?doc=" + quote(canonical, safe="")


def normalize_content_url(url: str) -> str:
    """Make an image path from the data files work from any address."""
    if url.startswith("./images/"):
        return url[1:]
    if url.startswith("images/"):
        return "/" + url
    return url


def leaves_site(href: str) -> bool:
    host = urlsplit(href).netloc.lower()
    return bool(host) and host not in OWN_HOSTS


def mark_outbound(page: str) -> str:
    """Give every link that leaves the site a new tab, a mark and a spoken note.

    `noopener` only: the board uses the referrer for its own link back.
    """

    def repl(match: re.Match[str]) -> str:
        attrs, inner = match.groups()
        href = HREF_PATTERN.search(attrs)
        if not href or not leaves_site(html.unescape(href[1])):
            return match[0]
        return f'<a{attrs} target="_blank" rel="noopener">{inner}{OUTBOUND}</a>'

    return ANCHOR_PATTERN.sub(repl, page)


def load_image_manifest():
    if not IMAGE_VARIANTS_JSON.exists():
        return {}
    return json.loads(IMAGE_VARIANTS_JSON.read_text())


IMAGE_MANIFEST = load_image_manifest()


def picture_for(src: str, alt: str = "", *, sizes: str = PICTURE_DEFAULT_SIZES, lazy: bool = True) -> str:
    """Render <picture> markup for src if responsive variants exist; else <img>."""
    info = IMAGE_MANIFEST.get(src)
    if not info or not info.get("variants"):
        attrs = [f'src="{html.escape(src, quote=True)}"', f'alt="{html.escape(alt, quote=True)}"']
        if lazy:
            attrs.append('loading="lazy"')
        return f"<img {' '.join(attrs)}>"

    variants = sorted(info["variants"], key=lambda v: v["width"])
    srcset = ", ".join(f'{html.escape(v["url"], quote=True)} {v["width"]}w' for v in variants)
    fallback = next((v for v in variants if v["width"] >= 960), variants[-1])
    fallback_w = fallback["width"]
    fallback_h = fallback["height"]
    fallback_url = html.escape(fallback["url"], quote=True)
    img_attrs = [
        f'src="{fallback_url}"',
        f'alt="{html.escape(alt, quote=True)}"',
        f'width="{fallback_w}"',
        f'height="{fallback_h}"',
    ]
    if lazy:
        img_attrs.append('loading="lazy"')
    img_attrs.append('decoding="async"')
    return (
        f'<picture><source type="image/webp" srcset="{srcset}" sizes="{html.escape(sizes, quote=True)}">'
        f'<img {" ".join(img_attrs)}></picture>'
    )


def render_inline_markdown(text: str) -> str:
    rendered = markdown.markdown(text.strip(), extensions=["extra"])
    match = re.fullmatch(r"<p>(.*)</p>", rendered, re.DOTALL)
    return match.group(1) if match else rendered


def write_if_changed(path: Path, content: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text() == content:
        print(f"  · {path.relative_to(ROOT)} unchanged")
        return False
    path.write_text(content)
    print(f"  ✓ {path.relative_to(ROOT)} written")
    return True


def iter_build_id_sources():
    fixed = [
        ROOT / "bin" / "build-index.py",
        ROOT / "js" / "app.js",
        ROOT / "js" / "head.js",
        ROOT / "css" / "shell.css",
        ROOT / "css" / "_fonts.css",
        ROOT / "css" / "normalize.css",
        ROOT / "css" / "noscript.css",
        ROOT / "meta.json",
        REPOS_JSON,
        ROOT / "reading.json",
        ROOT / "gaming.json",
        ROOT / "coding.json",
        IMAGE_VARIANTS_JSON,
        TEMPLATES_DIR / TEMPLATE_NAME,
    ]
    for path in fixed:
        if path.exists():
            yield path


def compute_build_id() -> str:
    digest = hashlib.sha256()
    for path in iter_build_id_sources():
        digest.update(str(path.relative_to(ROOT)).encode("utf-8"))
        digest.update(path.read_text().encode("utf-8"))
    return digest.hexdigest()[:12]


def load_json(path: Path):
    return json.loads(path.read_text()) if path.exists() else {}


def load_repos():
    """The account's repositories, as bin/sync-repos.py last wrote them."""
    return (load_json(REPOS_JSON) or {}).get("repos") or []


def ordered_repos(repos):
    """Newest push first; within a day the data file's order, which is by the hour."""
    return sorted(repos, key=lambda repo: repo.get("pushed") or "", reverse=True)


def is_public(repo):
    return repo.get("visibility") == "public"


def repo_address(repo):
    """Where a repository opens: nowhere unless it is public."""
    url = repo.get("url") or ""
    return url if is_public(repo) and REPOSITORY_PATTERN.fullmatch(url) else ""


def repo_marks(repo):
    return [word for word in ("fork", "archived") if repo.get(word)]


LLMS_INVENTORY_PATTERN = re.compile(r"^## Inventory\b.*\Z", re.DOTALL | re.MULTILINE)
ASCII_PUNCTUATION = {
    "—": "-",   # em dash
    "–": "-",   # en dash
    "…": "...", # horizontal ellipsis
    "·": "/",   # middle dot
    "“": '"', "”": '"',  # curly double quotes
    "‘": "'", "’": "'",  # curly single quotes
}


def asciify_punctuation(text: str) -> str:
    if not text:
        return text
    for src, dst in ASCII_PUNCTUATION.items():
        text = text.replace(src, dst)
    return text


def _render_llms_repo(repo) -> str:
    """One line for a repository; for a private one no address."""
    address = repo_address(repo)
    pushed = repo.get("pushed")
    bits = [
        f"[{repo['name']}]({address})" if address else repo["name"],
        None if is_public(repo) else "private",
        repo.get("language"),
        f"pushed {pushed}" if pushed else None,
        *repo_marks(repo),
        asciify_punctuation(repo.get("description") or ""),
    ]
    return "- " + " - ".join(bit for bit in bits if bit)


def build_llms_txt(repos):
    if not LLMS_TXT.exists():
        return
    current = LLMS_TXT.read_text()
    if not LLMS_INVENTORY_PATTERN.search(current):
        return

    lines = [
        "## Inventory",
        "",
        "> Auto-generated from the board URL and `repos.json` on every build. Edits below this point are overwritten.",
        "",
        f"- [Corkboard]({BOARD_URL}) - [JSON listing]({BOARD_URL}/_host/pins.json)",
        "",
        "### Résumé",
        "",
        f"- [Résumé]({resume_url()}) - a pin on the board",
        "",
        "### Projects",
        "",
    ]
    lines.extend(_render_llms_repo(repo) for repo in ordered_repos(repos))
    lines.append("")
    replacement = "\n".join(lines)
    updated = LLMS_INVENTORY_PATTERN.sub(lambda _: replacement, current)
    write_if_changed(LLMS_TXT, updated)


def expand_markdown_links(text: str) -> str:
    return re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)


def build_llms_full_txt(repos, *, meta=None):
    """Single-file content dump for one-shot agent ingestion: all the page says."""
    today = current_utc_date().isoformat()
    sections = [
        "# PKNULL.AI — Full Content Mirror",
        f"> Single-file inlined-content mirror for agent crawlers. "
        f"Generated {today}. Canonical HTML at {SITE_ROOT}.",
        "> The site is one page. Projects live on GitHub and pins on the board; "
        "see https://pknull.ai/llms.txt for the structured index.",
        "\n## Site Overview\n",
        "PKNULL.AI is the personal site of Louis Grenzebach: one hand-built landing page "
        "with an introduction, a list of GitHub repositories and the contents of a self-hosted board.",
    ]
    if meta and meta.get("bio"):
        sections.append("")
        sections.extend(expand_markdown_links(line) for line in meta["bio"])

    if repos:
        sections.append("\n## Projects\n")
        sections.append("The GitHub repositories, newest push first. Private ones are listed without a link.\n")
        sections.extend(_render_llms_repo(repo) for repo in ordered_repos(repos))

    sections.append("\n## Corkboard\n")
    sections.append(f"URL: {BOARD_URL}")
    sections.append(f"JSON listing: {BOARD_URL}/_host/pins.json")
    sections.append("Pages and posts, on a self-hosted board reachable from the United States only.")

    sections.append("\n## Résumé\n")
    sections.append(f"URL: {resume_url()}")

    content = "\n".join(sections).rstrip() + "\n"
    write_if_changed(LLMS_FULL_TXT, content)


def render_repo_row(repo):
    """A row like the board's. A private repository says so and gets no link."""
    public = is_public(repo)
    title = f'<span class="repo-name">{html.escape(repo["name"])}</span>'
    if repo.get("description"):
        # The page cuts a long one short; the title keeps all of it for a pointer.
        said = html.escape(repo["description"])
        title += f' <span class="repo-desc" title="{said}">{said}</span>'
    tags = []
    if repo.get("language"):
        tags.append(f'<span class="repo-lang">{html.escape(repo["language"])}</span>')
    tags.extend(f'<span class="repo-mark">{word}</span>' for word in repo_marks(repo))
    if not public:
        tags.append('<span class="repo-private-word">private</span>')
    cells = (
        f'<span class="pl-date">{html.escape((repo.get("pushed") or "").replace("-", "."))}</span> '
        f'<span class="pl-title">{title}</span> '
        f'<span class="pl-tag">{" ".join(tags)}</span>'
    )
    address = repo_address(repo)
    if address:
        row = f'<a class="repo-row" href="{html.escape(address, quote=True)}">{cells}</a>'
    else:
        row = f'<div class="repo-row">{cells}</div>'
    return f'<li class="repo-{"public" if public else "private"}">{row}</li>'


def render_repo_list(repos):
    if not repos:
        return '<p class="empty">The list of repositories is not here yet.</p>'
    rows = "".join(render_repo_row(repo) for repo in ordered_repos(repos))
    return f'<ol class="post-list tight repo-list">{rows}</ol>'


def render_standing(standing):
    if not standing:
        return ""
    rows = []
    for item in standing:
        rows.append(
            '<div class="aside-row"><dt>{key}</dt><dd>{val}</dd></div>'.format(
                key=html.escape(item.get("key", "")),
                val=render_inline_markdown(item.get("val", "")),
            )
        )
    return (
        '<aside class="hero-aside" aria-label="Standing">'
        '<div class="aside-hd">Standing</div>'
        '<dl class="aside-list">{rows}</dl>'
        "</aside>"
    ).format(rows="".join(rows))


def render_about(meta):
    bio = meta.get("bio") or []
    portrait = normalize_content_url(meta.get("portrait", ""))
    bio_html = "".join(f"<p>{render_inline_markdown(paragraph)}</p>" for paragraph in bio)
    if not portrait and not bio_html:
        return ""
    return '<div class="about-body">{portrait}<div class="about-bio">{bio}</div></div>'.format(
        portrait=(
            f'<div class="about-portrait">{picture_for(portrait, "", sizes="(max-width: 640px) 180px, 220px")}</div>'
            if portrait
            else ""
        ),
        bio=bio_html,
    )


def render_link_groups(links):
    if not links:
        return ""
    groups = []
    for group_name, items in links.items():
        item_html = "".join(
            '<li><a href="{href}">{label}</a></li>'.format(
                href=html.escape(item["href"], quote=True),
                label=html.escape(item["label"]),
            )
            for item in items
        )
        groups.append(
            '<div class="link-col"><div class="col-hd mono caps dim">{name}</div><ul class="plain">{items}</ul></div>'.format(
                name=html.escape(group_name),
                items=item_html,
            )
        )
    return (
        '<div class="home-links"><h3 class="about-sub">Elsewhere</h3>'
        '<div class="link-grid">{groups}</div></div>'
    ).format(groups="".join(groups))


def section_heading(index, ident, name, action=""):
    solo = "" if action else " col-hd--solo"
    return (
        f'<div class="col-hd col-hd--major{solo}" data-idx="{index}">'
        f'<h2 id="{ident}-h2"><em>{name}</em></h2>{action}</div>'
    )


def render_home_page(repos, meta):
    standing = (meta.get("standing") or [])[:6]
    hero_descriptors = html.escape(json.dumps(HERO_DESCRIPTORS), quote=True)
    board = html.escape(BOARD_URL, quote=True)
    hero = (
        '<section class="hero" aria-labelledby="hero-title">'
        '<div class="hero-body">'
        '<div class="hero-kicker"><span class="hero-node">[ NODE.00101 ]</span><span class="hero-last-entry" id="hero-last-entry"></span> / EST.2025 / AUTH.LOUIS.G</div>'
        '<h1 class="hero-title" id="hero-title" aria-label="Engineer, worldbuilder, and writer. Writing things down before we forget them."><span class="hero-descriptor" id="hero-descriptor" aria-hidden="true" data-descriptors="{hero_descriptors}">{hero_descriptor}</span>, writing things down before we forget them.</h1>'
        '<p class="hero-lede">Three decades in software, mostly systems and security. Currently in Eugene, building <a href="https://github.com/pknull/asha">Asha</a> and a cosmic horror novel called The Hush. Updated whenever the day quiets down.</p>'
        "</div>{standing}</section>"
    ).format(
        standing=render_standing(standing),
        hero_descriptors=hero_descriptors,
        hero_descriptor=html.escape(HERO_DESCRIPTORS[0]),
    )
    about = (
        '<section id="about" class="home-about" aria-labelledby="about-h2">'
        + section_heading("03", "about", "About")
        + render_about(meta)
        + render_link_groups(meta.get("links"))
        + "</section>"
    )
    project_section = (
        f'<section id="projects" class="home-projects" aria-labelledby="projects-h2" data-projects-feed="{PROJECTS_FEED}">'
        + section_heading("02", "projects", "Projects")
        + f'<p class="section-note">{PROJECTS_NOTE}</p>'
        + f'<div data-projects-list>{render_repo_list(repos)}</div>'
        + "</section>"
    )
    corkboard = (
        f'<section id="corkboard" class="col-recent" aria-labelledby="corkboard-h2" data-board="{board}">'
        + section_heading("01", "corkboard", "Corkboard", f'<a href="{board}">open the board</a>')
        + f'<p class="section-note">{CORKBOARD_NOTE}</p>'
        + f'<div data-board-list><p>The list comes from <a href="{board}">the board</a>, which is open to visitors in the United States only.</p></div>'
        + "</section>"
    )
    # Under the hero the two lists stand side by side, where the screen is wide
    # enough; About closes the page beneath them.
    return f'{hero}<div class="home-split">{corkboard}{project_section}</div>{about}'


def resume_url() -> str:
    """The résumé is a pin on the board."""
    return f"{BOARD_URL}/resume/"


def render_not_found_page():
    return (
        '<header class="page-hd"><p class="hd-kicker dim"><a href="/">← home</a></p><h1>Not Found</h1><p class="page-lede">That page does not exist.</p></header>'
        f'<p class="empty">Head back <a href="/">home</a>, or try <a href="{html.escape(BOARD_URL, quote=True)}">the board</a>.</p>'
    )


def page_context(
    *,
    build_id,
    main_html,
    page_kind,
    anchor_base="",
    title="",
    description=SITE_DESCRIPTION,
    canonical=SITE_ROOT,
    json_ld="",
    edge_label="",
    edge_labels="",
):
    full_title = f"{title} · {SITE_NAME}" if title else SITE_NAME
    return {
        "build_id": build_id,
        "current_year": current_utc_date().year,
        "full_title": full_title,
        "description": description,
        "canonical": canonical,
        "og_image": DEFAULT_OG_IMAGE,
        "og_image_width": DEFAULT_OG_IMAGE_WIDTH,
        "og_image_height": DEFAULT_OG_IMAGE_HEIGHT,
        "resume_url": resume_url(),
        "anchor_base": anchor_base,
        "page_kind": page_kind,
        "main_html": main_html,
        "validator_url": validator_url_for(canonical),
        "json_ld": json_ld,
        "edge_label": edge_label,
        "edge_labels": edge_labels,
    }


def make_environment():
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )


def write_page(template, path: Path, **context):
    write_if_changed(path, mark_outbound(template.render(**context)))


def build_sitemap():
    sitemap = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url>\n    <loc>{html.escape(SITE_ROOT)}</loc>\n  </url>\n"
        "</urlset>\n"
    )
    write_if_changed(SITEMAP_XML, sitemap)


def build_security_txt():
    """RFC 9116 security.txt with rolling Expires (today + 12 months).

    Rewriting on every build keeps the file from going stale. The Expires
    field is required by RFC 9116 and must be in the future for crawlers
    that validate it (e.g. securitytxt.org, Google security tooling).
    """
    today = current_utc_date()
    try:
        expiry_date = today.replace(year=today.year + 1)
    except ValueError:
        # 29 February has no direct counterpart in a non-leap year.
        expiry_date = today.replace(year=today.year + 1, month=2, day=28)
    expires = expiry_date.isoformat() + "T00:00:00.000Z"
    body = (
        "# Security contact for pknull.ai (RFC 9116)\n"
        f"Contact: mailto:louis.grenzebach@gmail.com\n"
        f"Expires: {expires}\n"
        "Preferred-Languages: en\n"
        "Canonical: https://pknull.ai/.well-known/security.txt\n"
    )
    SECURITY_TXT.parent.mkdir(parents=True, exist_ok=True)
    write_if_changed(SECURITY_TXT, body)


def jsonld_website(meta):
    author = {"@type": "Person", "name": AUTHOR_NAME, "url": AUTHOR_URL}
    profiles = [link["href"] for link in (meta.get("links") or {}).get("work", [])]
    if profiles:
        author["sameAs"] = profiles
    return {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": SITE_NAME,
        "url": SITE_ROOT,
        "description": SITE_DESCRIPTION,
        "author": author,
    }


def render_jsonld(payload):
    return (
        '<script type="application/ld+json">'
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        + "</script>"
    )


def main():
    build_id = compute_build_id()
    template = make_environment().get_template(TEMPLATE_NAME)

    repos = load_repos()
    meta = load_json(ROOT / "meta.json")

    print("llms.txt:")
    build_llms_txt(repos)

    print("llms-full.txt:")
    build_llms_full_txt(repos, meta=meta)

    print("security.txt:")
    build_security_txt()

    print("pages:")
    write_page(
        template,
        INDEX_HTML,
        **page_context(
            build_id=build_id,
            main_html=render_home_page(repos, meta),
            page_kind="home",
            edge_label="PK / 00101 / EUG / " + EDGE_ROTATION_PHRASES[0].upper(),
            edge_labels=json.dumps(
                ["PK / 00101 / EUG / " + phrase.upper() for phrase in EDGE_ROTATION_PHRASES]
            ),
            json_ld=render_jsonld(jsonld_website(meta)),
        ),
    )
    write_page(
        template,
        NOT_FOUND_HTML,
        **page_context(
            build_id=build_id,
            main_html=render_not_found_page(),
            page_kind="error",
            anchor_base="/",
            title="Not Found",
            description="That page does not exist.",
            canonical=absolute_url("404.html"),
        ),
    )
    print("sitemap:")
    build_sitemap()
    return 0


if __name__ == "__main__":
    sys.exit(main())
