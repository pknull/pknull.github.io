from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import redirect_stdout
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image


ROOT = Path(__file__).resolve().parent.parent


def load_script(name):
    path = ROOT / "bin" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILD = load_script("build-index")
IMPORT = load_script("import-board-posts")


class ReferenceParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids: list[str] = []
        self.tags_by_id: dict[str, str] = {}
        self.references: list[tuple[str, str]] = []
        self.images: list[dict[str, str | None]] = []
        self.tags: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        self.tags.append((tag, values))
        if values.get("id"):
            self.ids.append(values["id"] or "")
            self.tags_by_id[values["id"] or ""] = tag

        attr = {"a": "href", "img": "src", "script": "src", "link": "href"}.get(tag)
        if attr and values.get(attr):
            self.references.append((attr, values[attr] or ""))

        if tag == "source" and values.get("srcset"):
            for candidate in (values["srcset"] or "").split(","):
                url = candidate.strip().split()[0]
                self.references.append(("srcset", url))

        if tag == "img":
            self.images.append(values)


def local_target(page: Path, url: str) -> Path | None:
    if not url or url.startswith(("#", "mailto:", "tel:", "sms:", "data:")):
        return None
    parsed = urlsplit(url)
    if parsed.scheme or parsed.netloc or not parsed.path:
        return None
    target = ROOT / parsed.path.lstrip("/") if parsed.path.startswith("/") else page.parent / parsed.path
    return target / "index.html" if parsed.path.endswith("/") else target


class GeneratedSiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pages: dict[Path, ReferenceParser] = {}
        for page in ROOT.rglob("*.html"):
            if "templates" in page.parts:
                continue
            parser = ReferenceParser()
            parser.feed(page.read_text())
            cls.pages[page] = parser

    def test_internal_references_exist(self) -> None:
        missing: list[str] = []
        for page, parser in self.pages.items():
            for attr, url in parser.references:
                target = local_target(page, url)
                if target is not None and not target.exists():
                    missing.append(f"{page.relative_to(ROOT)}: {attr}={url} -> {target}")
        self.assertEqual([], missing)

    def test_html_ids_are_unique_per_page(self) -> None:
        duplicates: list[str] = []
        for page, parser in self.pages.items():
            repeated = [value for value, count in Counter(parser.ids).items() if count > 1]
            if repeated:
                duplicates.append(f"{page.relative_to(ROOT)}: {', '.join(repeated)}")
        self.assertEqual([], duplicates)

    def test_declared_image_dimensions_match_files(self) -> None:
        mismatches: list[str] = []
        for page, parser in self.pages.items():
            for image in parser.images:
                src = image.get("src")
                width = image.get("width")
                height = image.get("height")
                if not src or not width or not height:
                    continue
                target = local_target(page, src)
                if target is None or not target.exists():
                    continue
                if target.suffix.lower() not in {".gif", ".jpg", ".jpeg", ".png", ".webp"}:
                    continue
                with Image.open(target) as specimen:
                    actual = specimen.size
                declared = (int(width), int(height))
                if actual != declared:
                    mismatches.append(
                        f"{page.relative_to(ROOT)}: {src} declares {declared}, actual {actual}"
                    )
        self.assertEqual([], mismatches)

    def test_json_outputs_parse(self) -> None:
        for path in sorted(ROOT.glob("*.json")) + [ROOT / "images" / "_variants.json"]:
            with self.subTest(path=path.relative_to(ROOT)):
                json.loads(path.read_text())

    def test_board_index_and_posts_json(self) -> None:
        source = json.loads((ROOT / "board-posts.json").read_text())
        self.assertEqual(13, len(source))
        self.assertEqual("2026-08-09", source[0]["slug"])
        self.assertEqual(sorted(source, key=lambda post: post["date"], reverse=True), source)
        output = json.loads((ROOT / "posts.json").read_text())
        self.assertEqual(len(source), len(output))
        for entry, post in zip(source, output):
            with self.subTest(slug=entry["slug"]):
                expected = {key: entry[key] for key in ("slug", "date", "blurb", "url")}
                expected["displayDate"] = entry["date"].replace("-", ".")
                for key in ("title", "img"):
                    if entry[key]:
                        expected[key] = entry[key]
                self.assertEqual(expected, post)

    def test_home_cards_recent_list_and_blog_link_to_board(self) -> None:
        posts = BUILD.load_posts()
        home = self.pages[ROOT / "index.html"]
        blog = self.pages[ROOT / "blog" / "index.html"]
        for post in posts[:8]:
            self.assertIn(("href", post["url"]), home.references)
        for post in posts:
            self.assertIn(("href", post["url"]), blog.references)
        for post in posts[:3]:
            img = next(image for image in home.images if image["src"] == post["img"])
            self.assertEqual("", img["alt"])
            self.assertEqual("lazy", img["loading"])
            self.assertEqual("async", img["decoding"])
            self.assertNotIn("srcset", img)
        self.assertFalse(any("/post/" in url for _, url in home.references + blog.references))

    def test_post_routes_are_script_free_redirects_without_text_mirrors(self) -> None:
        for post in BUILD.load_posts():
            with self.subTest(slug=post["slug"]):
                directory = ROOT / "post" / post["slug"]
                page = self.pages[directory / "index.html"]
                self.assertIn(("meta", {"http-equiv": "refresh", "content": "0; url=" + post["url"]}), page.tags)
                self.assertIn(("link", {"rel": "canonical", "href": post["url"]}), page.tags)
                self.assertIn(("meta", {"name": "robots", "content": "noindex"}), page.tags)
                self.assertTrue(any(tag == "a" and attrs.get("href") == post["url"] for tag, attrs in page.tags))
                self.assertFalse(any(tag in {"script", "article"} for tag, _ in page.tags))
                self.assertFalse((directory / "index.md").exists())
                self.assertFalse((directory / "index.txt").exists())

    def test_feed_contains_board_links_and_summaries_only(self) -> None:
        ns = {"a": "http://www.w3.org/2005/Atom"}
        feed = ET.parse(ROOT / "feed.xml").getroot()
        entries = feed.findall("a:entry", ns)
        posts = BUILD.load_posts()
        self.assertEqual(len(posts), len(entries))
        for post, entry in zip(posts, entries):
            with self.subTest(slug=post["slug"]):
                self.assertEqual(post["url"], entry.find("a:link", ns).get("href"))
                self.assertEqual(post["url"], entry.findtext("a:id", namespaces=ns))
                self.assertEqual(post["title"] or post["displayDate"], entry.findtext("a:title", namespaces=ns))
                self.assertEqual(post["blurb"], entry.findtext("a:summary", namespaces=ns))
                for key in ("published", "updated"):
                    self.assertEqual(post["date"] + "T00:00:00Z", entry.findtext(f"a:{key}", namespaces=ns))
                self.assertIsNone(entry.find("a:content", ns))

    def test_sitemap_keeps_local_pages_without_posts(self) -> None:
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        sitemap = ET.parse(ROOT / "sitemap.xml").getroot()
        urls = [entry.findtext("s:loc", namespaces=ns) for entry in sitemap]
        expected = [BUILD.SITE_ROOT, BUILD.absolute_url("/blog/"), BUILD.absolute_url("/projects/")]
        if BUILD.load_resume():
            expected.append(BUILD.absolute_url("/resume/"))
        expected.extend(project["canonical"] for project in BUILD.load_projects())
        self.assertEqual(expected, urls)
        for entry in list(sitemap)[:2]:
            self.assertEqual(BUILD.load_posts()[0]["date"], entry.findtext("s:lastmod", namespaces=ns))

    def test_llms_indexes_link_to_board_without_post_bodies(self) -> None:
        index = (ROOT / "llms.txt").read_text()
        full = (ROOT / "llms-full.txt").read_text()
        expected = []
        for post in BUILD.load_posts():
            self.assertIn(f']({post["url"]})', index)
            expected.extend([f'### {post["title"] or post["displayDate"]}', "", f'URL: {post["url"]}', f'Date: {post["date"]}', ""])
        self.assertEqual("\n".join(expected).strip(), full.split("## Posts (newest first)\n", 1)[1].strip())
        self.assertNotIn("https://pknull.ai/post/", index + full)


class BoardImporterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.pins = self.root / "pins"
        self.pins.mkdir()

    def pin(self, slug, *, body="A post.", **metadata):
        folder = self.pins / slug
        (folder / "www").mkdir(parents=True)
        meta = {"title": "A title", "description": "A summary", "published": "2026-01-01", "listed": True}
        meta.update(metadata)
        (folder / "app.json").write_text(json.dumps(meta), encoding="utf-8")
        (folder / "www" / "index.md").write_text(body, encoding="utf-8")
        return folder

    def test_only_published_public_listed_dated_folders_are_included(self) -> None:
        self.pin("2026-01-02")  # An absent read field means public; date comes from folder.
        self.pin("2026-01-03", read="public")
        self.pin("2026-01-04", read="private")
        self.pin("2026-01-05", read="members")
        self.pin("2026-01-06", listed=False)
        self.pin("2026-01-07", published=None)
        self.pin("2026-01-08", published="")
        self.pin("2026-01-09", listed="true")
        self.pin("2026-01-10", published="tomorrow")
        self.pin("2026-02-30")
        self.pin("undated")
        self.pin("2026-1-11")
        missing = self.pin("2026-01-12")
        (missing / "app.json").write_text('{"listed": true}')
        (self.pins / "2026-01-13").write_text("A file is not a pin folder.")
        output = io.StringIO()
        with redirect_stdout(output):
            posts = IMPORT.load_pins(self.pins, IMPORT.DEFAULT_BOARD)
        self.assertEqual(["2026-01-03", "2026-01-02"], [post["slug"] for post in posts])
        self.assertEqual("2026-01-02", posts[1]["date"])
        skipped = output.getvalue().splitlines()
        self.assertEqual(11, len(skipped))
        for name, reason in (("2026-01-04", "read is not public"), ("2026-01-06", "listed is not true"), ("2026-01-07", "published"), ("undated", "folder name")):
            self.assertTrue(any(name in line and reason in line for line in skipped))

    def test_first_relative_image_and_custom_board(self) -> None:
        self.pin("2026-01-02", body="![external](https://example.org/a.png)\n![first](photo.webp)\n![second](second.png)")
        self.pin("2026-01-01")
        posts = IMPORT.load_pins(self.pins, "https://example.org/board/")
        self.assertEqual({"slug": "2026-01-02", "date": "2026-01-02", "title": "A title", "blurb": "A summary", "url": "https://example.org/board/2026-01-02/", "img": "https://example.org/board/2026-01-02/photo.webp"}, posts[0])
        self.assertIsNone(posts[1]["img"])
        self.assertIsNone(IMPORT.first_image("![root](/image.png) ![remote](//example.org/image.png) ![parent](../image.png)"))

    def test_import_is_deterministic_and_does_not_rewrite_unchanged_output(self) -> None:
        self.pin("2026-01-01", title="Café")
        self.pin("2026-01-03")
        self.pin("2026-01-02")
        before = {path: path.read_bytes() for path in self.pins.rglob("*") if path.is_file()}
        with patch.object(IMPORT, "ROOT", self.root), redirect_stdout(io.StringIO()):
            self.assertEqual(0, IMPORT.main([str(self.pins)]))
            output = self.root / "board-posts.json"
            content = output.read_bytes()
            parsed = json.loads(content)
            self.assertEqual(["2026-01-03", "2026-01-02", "2026-01-01"], [post["date"] for post in parsed])
            self.assertEqual((json.dumps(parsed, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode(), content)
            os.utime(output, ns=(1_000_000_000, 1_000_000_000))
            modified = output.stat().st_mtime_ns
            IMPORT.main([str(self.pins)])
            self.assertEqual(modified, output.stat().st_mtime_ns)
            self.assertEqual(content, output.read_bytes())
            self.pin("2026-01-04")
            IMPORT.main([str(self.pins)])
            self.assertNotEqual(content, output.read_bytes())
        for path, content in before.items():
            self.assertEqual(content, path.read_bytes())

    def test_cli_uses_only_standard_library_and_writes_at_script_root(self) -> None:
        self.pin("2026-01-01", body="![cover](cover.webp)")
        scripts = self.root / "checkout" / "bin"
        scripts.mkdir(parents=True)
        script = scripts / "import-board-posts.py"
        shutil.copyfile(ROOT / "bin" / script.name, script)
        result = subprocess.run([sys.executable, "-I", "-S", str(script), str(self.pins), "--board", "https://example.org"], cwd=self.pins, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        output = json.loads((scripts.parent / "board-posts.json").read_text())
        self.assertEqual("https://example.org/2026-01-01/cover.webp", output[0]["img"])
        self.assertFalse((self.pins / "board-posts.json").exists())


class GeneratorEdgeCaseTests(unittest.TestCase):
    def test_home_hero_renders_rotating_descriptors(self) -> None:
        rendered = BUILD.render_home_page([], [], {})
        self.assertIn('id="hero-descriptor"', rendered)
        self.assertIn('data-descriptors=', rendered)
        for descriptor in BUILD.HERO_DESCRIPTORS:
            self.assertIn(descriptor, rendered)
        self.assertIn("writing things down before we forget them.", rendered)

    def test_home_edge_label_contains_rotating_phrases(self) -> None:
        rendered = (ROOT / "index.html").read_text()
        self.assertIn('data-edge-label="PK / 00101 / EUG / HOLDING IT LIKE WATER"', rendered)
        self.assertIn("data-edge-labels=", rendered)
        for phrase in BUILD.EDGE_ROTATION_PHRASES:
            self.assertIn(phrase.upper(), rendered)

    def test_home_headers_without_actions_use_two_column_grid(self) -> None:
        rendered = BUILD.render_home_page([], [], {"bio": ["Bio"], "links": {"Web": []}})
        self.assertEqual(2, rendered.count("col-hd--major col-hd--solo"))

    def test_weather_location_is_explicit_and_metric(self) -> None:
        parser = ReferenceParser()
        parser.feed((ROOT / "index.html").read_text())
        self.assertEqual("button", parser.tags_by_id.get("now-val-now"))

        app = (ROOT / "js" / "app.js").read_text()
        self.assertIn("navigator.geolocation.getCurrentPosition", app)
        self.assertIn("temperature_unit=celsius", app)
        self.assertNotIn("temperature_unit=fahrenheit", app)
        self.assertIn("pk-weather-location-v1", app)

    def test_projects_declare_and_render_principal_languages(self) -> None:
        projects = BUILD.load_projects()
        self.assertTrue(projects)
        for project in projects:
            with self.subTest(project=project["slug"]):
                self.assertTrue(project["languages"])
                rendered = BUILD.render_project_languages(project)
                self.assertIn('class="proj-languages"', rendered)
                for language in project["languages"]:
                    self.assertIn(language, rendered)

    def test_security_expiry_handles_leap_day(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "security.txt"
            with (
                patch.object(BUILD, "current_utc_date", return_value=date(2028, 2, 29)),
                patch.object(BUILD, "ROOT", Path(directory)),
                patch.object(BUILD, "SECURITY_TXT", target),
            ):
                BUILD.build_security_txt()
            self.assertIn("Expires: 2029-02-28T00:00:00.000Z", target.read_text())

    def test_missing_board_index_means_no_posts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(BUILD, "BOARD_POSTS_JSON", Path(directory) / "missing.json"):
                self.assertEqual([], BUILD.load_posts())

    def test_board_posts_are_metadata_only_and_fingerprint_input(self) -> None:
        self.assertIn(ROOT / "board-posts.json", list(BUILD.iter_build_id_sources()))
        self.assertFalse(any(path.parent == ROOT / "posts" for path in BUILD.iter_build_id_sources()))
        for post in BUILD.load_posts():
            self.assertEqual({"slug", "date", "displayDate", "title", "blurb", "img", "url"}, set(post))

    def test_card_without_image_keeps_date_placeholder(self) -> None:
        post = {**BUILD.load_posts()[0], "img": None}
        rendered = BUILD.render_featured_posts([post])
        self.assertIn(f'<span class="ph-date">{post["displayDate"]}</span>', rendered)
        self.assertNotIn("<img", rendered)
        self.assertIn(post["url"], rendered)

    def test_card_image_never_uses_local_variants(self) -> None:
        post = BUILD.load_posts()[0]
        with patch.object(BUILD, "picture_for", side_effect=AssertionError("board image entered local pipeline")):
            rendered = BUILD.render_featured_posts([post])
        self.assertNotIn("srcset", rendered)
        self.assertNotIn("<picture", rendered)
        self.assertIn(post["img"], rendered)

    def test_redirect_escapes_metadata_and_removes_only_generated_text(self) -> None:
        post = {**BUILD.load_posts()[0], "title": 'A <title> & "quote"', "url": "https://example.org/post/?a=1&b=2"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            route = root / "post" / post["slug"]
            route.mkdir(parents=True)
            for name in ("index.md", "index.txt", "keep.txt"):
                (route / name).write_text("Old content")
            with patch.object(BUILD, "ROOT", root), patch.object(BUILD, "POST_ROUTE_DIR", root / "post"), redirect_stdout(io.StringIO()):
                BUILD.build_post_redirects([post])
            rendered = (route / "index.html").read_text()
            parser = ReferenceParser()
            parser.feed(rendered)
            self.assertIn(("href", post["url"]), parser.references)
            self.assertIn("A &lt;title&gt; &amp; &quot;quote&quot;", rendered)
            self.assertFalse((route / "index.md").exists())
            self.assertFalse((route / "index.txt").exists())
            self.assertEqual("Old content", (route / "keep.txt").read_text())

    def test_blog_jsonld_has_board_urls_without_article_content(self) -> None:
        posts = BUILD.load_posts()
        data = BUILD.jsonld_blog_home(posts, limit=len(posts))
        self.assertEqual([post["url"] for post in posts], [post["url"] for post in data["blogPost"]])
        for entry in data["blogPost"]:
            self.assertNotIn("articleBody", entry)
            self.assertNotIn("wordCount", entry)
        self.assertIn(BUILD.render_jsonld(data), (ROOT / "blog" / "index.html").read_text())

    def test_resume_build_id_is_stable_across_local_and_ci_sources(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            local_source = Path(directory) / "source.md"
            ci_source = Path(directory) / "index.md"
            local_source.write_text("résumé content\n\n")
            ci_source.write_text("résumé content\n")
            with (
                patch.object(BUILD, "RESUME_SRC", local_source),
                patch.object(BUILD, "RESUME_FALLBACK", ci_source),
            ):
                local_parts = BUILD.build_id_source_parts(local_source)
                ci_parts = BUILD.build_id_source_parts(ci_source)
            self.assertEqual(local_parts, ci_parts)


if __name__ == "__main__":
    unittest.main()
