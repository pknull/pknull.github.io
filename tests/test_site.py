from __future__ import annotations

import importlib.util
import json
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
from collections import Counter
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

    def test_removed_blog_outputs_and_sources_are_absent(self) -> None:
        for name in ("blog", "post", "posts", "feed.xml", "posts.json", "board-posts.json", "bin/import-board-posts.py"):
            with self.subTest(path=name):
                self.assertFalse((ROOT / name).exists())

    def test_home_board_has_static_fallback_without_cards(self) -> None:
        home = (ROOT / "index.html").read_text()
        section = re.search(r'<section[^>]*data-board="([^"]+)"[^>]*>(.*?)</section>', home, re.S)
        self.assertIsNotNone(section)
        self.assertEqual(BUILD.BOARD_URL, section[1])
        self.assertIn('data-idx="01"', section[2])
        self.assertIn('<em>Corkboard</em>', section[2])
        self.assertIn(f'<a href="{BUILD.BOARD_URL}">open the board →</a>', section[2])
        self.assertIn(f'The list comes from <a href="{BUILD.BOARD_URL}">the board</a>, which is open to visitors in the United States only.', section[2])
        self.assertIn('data-board-list', section[2])
        self.assertNotIn('post-feat', home)
        self.assertNotIn('<ol', section[2])
        self.assertIn(f'<a href="{BUILD.BOARD_URL}" class="btn-pri">Open the board →</a>', home)
        self.assertIn('id="hero-last-entry"></span>', home)
        self.assertIn('content="Engineer, worldbuilder, late-night writer. Personal writing, projects, and workshop notes."', home)

    def test_board_navigation_is_external_and_never_current(self) -> None:
        for page, parser in self.pages.items():
            if page.parent.name == "maze":
                continue
            with self.subTest(page=page.relative_to(ROOT)):
                links = [attrs for tag, attrs in parser.tags if tag == "a" and attrs.get("data-route") == "board"]
                self.assertEqual(1, len(links))
                self.assertEqual(BUILD.BOARD_URL, links[0]["href"])
                self.assertNotIn("aria-current", links[0])
                self.assertNotIn("on", (links[0].get("class") or "").split())
                self.assertNotIn(("href", "/blog/"), parser.references)

    def test_blog_feed_and_comments_references_are_gone(self) -> None:
        paths = list(self.pages) + list((ROOT / "templates").glob("*.html")) + [ROOT / "js/app.js", ROOT / "css/shell.css"]
        for path in paths:
            content = path.read_text().lower()
            with self.subTest(path=path.relative_to(ROOT)):
                for removed in ("/blog/", "/post/", "feed.xml", "posts.json", "giscus", "application/atom+xml"):
                    self.assertNotIn(removed, content)

    def test_all_source_and_output_image_references_resolve(self) -> None:
        pattern = re.compile(r"/images/[A-Za-z0-9_./%+-]+\.(?:avif|gif|ico|jpe?g|png|svg|webp|json)\b")
        text_types = {".html", ".css", ".js", ".mjs", ".py", ".md", ".json", ".txt", ".svg", ".xml", ".yml"}
        missing = []
        for path in ROOT.rglob("*"):
            relative = path.relative_to(ROOT)
            if any(part in {".git", ".asha", ".claude", "Memory", "node_modules", "__pycache__"} for part in relative.parts):
                continue
            if not path.is_file() or path.suffix not in text_types:
                continue
            for reference in pattern.findall(path.read_text()):
                if not (ROOT / reference.lstrip("/")).is_file():
                    missing.append(f"{relative}: {reference}")
        self.assertEqual([], missing)

    def test_jsonld_keeps_site_project_and_person_without_blog(self) -> None:
        types = set()
        for page in self.pages:
            for raw in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page.read_text(), re.S):
                data = json.loads(raw)
                types.add(data["@type"])
                self.assertNotIn('"Blog"', raw)
                self.assertNotIn('"BlogPosting"', raw)
        self.assertTrue({"WebSite", "CreativeWork", "Person", "BreadcrumbList"} <= types)

    def test_not_found_links_to_board(self) -> None:
        content = (ROOT / "404.html").read_text()
        self.assertIn(f'Try <a href="{BUILD.BOARD_URL}">the board</a>, the workshop, or head back home.', content)

    def test_sitemap_keeps_local_pages_without_posts(self) -> None:
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        sitemap = ET.parse(ROOT / "sitemap.xml").getroot()
        urls = [entry.findtext("s:loc", namespaces=ns) for entry in sitemap]
        expected = [BUILD.SITE_ROOT, BUILD.absolute_url("/projects/")]
        if BUILD.load_resume():
            expected.append(BUILD.absolute_url("/resume/"))
        expected.extend(project["canonical"] for project in BUILD.load_projects())
        self.assertEqual(expected, urls)

    def test_llms_indexes_point_to_board_without_post_content(self) -> None:
        index = (ROOT / "llms.txt").read_text()
        full = (ROOT / "llms-full.txt").read_text()
        self.assertIn(f"- [Corkboard]({BUILD.BOARD_URL}) - [JSON listing]({BUILD.BOARD_URL}/_host/pins.json)", index)
        for removed in ("## Posts", "posts.json", "feed.xml", "/blog/", "/post/"):
            self.assertNotIn(removed, index + full)
        # The mirror contains only the overview, résumé and current projects.
        self.assertEqual(["Site Overview", "Résumé", "Projects"], re.findall(r"^## (.+)$", full, re.M))



class GeneratorEdgeCaseTests(unittest.TestCase):
    def test_home_hero_renders_rotating_descriptors(self) -> None:
        rendered = BUILD.render_home_page([], {})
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
        rendered = BUILD.render_home_page([], {"bio": ["Bio"], "links": {"Web": []}})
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

    def test_legacy_hash_routes_return_home(self) -> None:
        for route in ("#blog", "#/blog", "#/blog/", "#blog:", "#blog:anything", "#/blog:anything", "#post/anything", "#/post/anything/"):
            with self.subTest(route=route):
                self.assertEqual("/", BUILD.path_from_hash(route))
        self.assertEqual("/projects/asha/", BUILD.path_from_hash("#/projects/asha"))

    def test_board_url_is_supplied_by_builder(self) -> None:
        app = (ROOT / "js/app.js").read_text()
        template = (ROOT / "templates/base.html").read_text()
        self.assertNotIn(BUILD.BOARD_URL, app + template)
        custom_board = "https://example.test/board"
        with patch.object(BUILD, "BOARD_URL", custom_board):
            self.assertIn(f'data-board="{custom_board}"', BUILD.render_home_page([], {}))

    def test_ci_inputs_and_tracked_outputs_exist(self) -> None:
        workflow = (ROOT / ".github/workflows/build-index.yml").read_text()
        tracked = re.search(r'TRACKED="([^"]+)"', workflow)[1].split()
        for name in tracked:
            with self.subTest(path=name):
                self.assertTrue((ROOT / name).exists())
        for removed in ("posts.json", "feed.xml", "/blog/", "post/", "import-board-posts"):
            self.assertNotIn(removed, workflow)
        for source in ("resume/index.md", "resume/resume.pdf", "llms.txt", "images/_variants.json"):
            self.assertIn(f"- '{source}'", workflow)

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
