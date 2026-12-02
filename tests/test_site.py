from __future__ import annotations

import importlib.util
import io
import json
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from itertools import permutations
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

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
CODING = load_script("sync-coding")
RESUME_PIN = f"{BUILD.BOARD_URL}/resume/"
MOVED_PAGE = ROOT / "resume" / "index.html"


class SyncCodingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        clock = patch.object(CODING, "datetime", wraps=datetime)
        self.addCleanup(clock.stop)
        self.clock = clock.start()
        self.clock.now.return_value = self.now

        network = patch.object(CODING.urllib.request, "urlopen", side_effect=AssertionError("Unexpected network request"))
        self.addCleanup(network.stop)
        self.urlopen = network.start()

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        paths = patch.multiple(CODING, ROOT=root, META_JSON=root / "meta.json",
                               PROJECTS_JSON=root / "projects.json", CODING_JSON=root / "coding.json")
        self.addCleanup(paths.stop)
        paths.start()
        CODING.META_JSON.write_text(json.dumps({"links": {"work": [{"href": "https://github.com/example"}]}}))
        CODING.PROJECTS_JSON.write_text(json.dumps([
            {"slug": "current", "title": "Current Project", "links": [{"href": "https://github.com/example/current"}]},
        ]))
        self.original = b'{ "label": "Previous", "href": "/previous/", "syncedAt": "before" }\r\n'
        CODING.CODING_JSON.write_bytes(self.original)

    def commit(self, repo, age_days=0, timestamp=None):
        return {
            "repository": {"full_name": repo},
            "commit": {"committer": {"date": timestamp or (self.now - timedelta(days=age_days)).isoformat()}},
        }

    def run_main(self, response=None, error=None):
        with (
            patch.object(CODING, "fetch_commits", return_value=response, side_effect=error) as fetch,
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            CODING.main()
        fetch.assert_called_once_with("example")
        self.urlopen.assert_not_called()
        return stdout.getvalue(), stderr.getvalue()

    def test_recency_beats_volume(self) -> None:
        items = [self.commit("example/old", age_days=6) for _ in range(10)]
        items += [self.commit("example/current") for _ in range(4)]
        # Scores are 10 * 0.125 = 1.25 versus 4 * 1 = 4; raw counts choose old.
        self.assertEqual("example/current", CODING.pick_leader(items))

    def test_commits_older_than_window_count_nothing(self) -> None:
        old = self.commit("example/old", timestamp=(self.now - timedelta(days=7, microseconds=1)).isoformat())
        self.assertIsNone(CODING.pick_leader([old]))
        self.assertEqual("example/boundary", CODING.pick_leader([self.commit("example/boundary", age_days=7)]))

    def test_future_commit_counts_as_age_zero(self) -> None:
        items = [self.commit("example/future", age_days=-10)]
        items += [self.commit("example/current") for _ in range(2)]
        self.assertEqual("example/current", CODING.pick_leader(items))
        # At weight 1 the future commit ties today's commit and wins on date.
        self.assertEqual("example/future", CODING.pick_leader(items[:2]))

    def test_iso8601_dates_parse_and_respect_offsets(self) -> None:
        for timestamp in (
            "2026-11-30T12:00:00Z",
            "2026-11-30T04:00:00-08:00",
            "2026-11-30T17:30:00+05:30",
            "2026-11-30T12:00:00.500000Z",
            "2026-11-30T04:00:00.500000-08:00",
        ):
            with self.subTest(timestamp=timestamp):
                # Two two-day-old commits tie one today, so the newer repo wins.
                # A fractional second makes the pair slightly younger and heavier.
                items = [self.commit("example/older", timestamp=timestamp) for _ in range(2)]
                items.append(self.commit("example/today"))
                self.assertEqual("example/older", CODING.pick_leader(items[:2]))
                expected = "example/older" if ".500000" in timestamp else "example/today"
                self.assertEqual(expected, CODING.pick_leader(items))

    def test_malformed_items_are_skipped(self) -> None:
        invalid = [
            {}, None, [],
            {"commit": {"committer": {"date": self.now.isoformat()}}},
            {"repository": {}},
            {"repository": None},
            {"repository": {"full_name": "example/bad"}, "commit": {"committer": {}}},
            {"repository": {"full_name": "example/bad"}, "commit": None},
        ]
        invalid += [self.commit(repo) for repo in (None, "", [], 123)]
        invalid += [self.commit("example/bad", timestamp=value) for value in (
            "not-a-date", "2026-13-01T00:00:00Z", "2026-12-02T12:00:00", 123,
        )]
        invalid.append({"repository": {"full_name": "example/bad"}, "commit": {"committer": {"date": None}}})
        self.assertIsNone(CODING.pick_leader(invalid))
        self.assertEqual("example/valid", CODING.pick_leader(invalid + [self.commit("example/valid")]))

    def test_ties_use_latest_commit_then_ascending_name(self) -> None:
        # Each repo scores 1: two older commits or one today. Name comes last.
        items = [self.commit("example/a-old", age_days=2) for _ in range(2)]
        items += [self.commit("example/z-new"), self.commit("example/b-new")]
        for ordering in permutations(items):
            self.assertEqual("example/b-new", CODING.pick_leader(ordering))
        for ordering in permutations(items[:3]):
            self.assertEqual("example/z-new", CODING.pick_leader(ordering))

    def test_tie_uses_latest_commit_even_when_it_is_not_first(self) -> None:
        # Both score 1.25, but z-mixed's newest commit is today.
        items = [self.commit("example/z-mixed", age_days=4), self.commit("example/z-mixed")]
        items += [self.commit("example/a-steady", age_days=2) for _ in range(2)]
        items.append(self.commit("example/a-steady", age_days=4))
        self.assertEqual("example/z-mixed", CODING.pick_leader(items))
        self.assertEqual("example/z-mixed", CODING.pick_leader(list(reversed(items))))

    def test_request_encodes_author_cutoff_and_sort_without_auth(self) -> None:
        self.urlopen.side_effect = None
        self.urlopen.return_value.__enter__.return_value.read.return_value = b'{"items": []}'
        self.assertEqual({"items": []}, CODING.fetch_commits("example-owner"))
        self.urlopen.assert_called_once()
        request = self.urlopen.call_args.args[0]
        self.assertEqual({"timeout": 20}, self.urlopen.call_args.kwargs)
        self.assertEqual(
            "https://api.github.com/search/commits?"
            "q=author%3Aexample-owner+committer-date%3A%3E%3D2026-11-25"
            "&sort=committer-date&order=desc&per_page=100",
            request.full_url,
        )
        self.assertEqual({
            "q": ["author:example-owner committer-date:>=2026-11-25"],
            "sort": ["committer-date"], "order": ["desc"], "per_page": ["100"],
        }, parse_qs(urlsplit(request.full_url).query))
        self.assertEqual({
            "user-agent": "pknull-journal/1.0 (+https://pknull.ai)",
            "accept": "application/vnd.github+json",
            "x-github-api-version": "2022-11-28",
        }, {key.lower(): value for key, value in request.header_items()})
        self.clock.now.assert_called_once_with(timezone.utc)

    def test_fetch_invalid_json_raises(self) -> None:
        self.urlopen.side_effect = None
        self.urlopen.return_value.__enter__.return_value.read.return_value = b'not JSON'
        with self.assertRaises(json.JSONDecodeError):
            CODING.fetch_commits("example")

    def test_main_fetch_errors_preserve_existing_bytes(self) -> None:
        for error in (OSError("offline"), json.JSONDecodeError("invalid JSON", "!", 0)):
            with self.subTest(error=type(error).__name__):
                stdout, stderr = self.run_main(error=error)
                self.assertEqual(self.original, CODING.CODING_JSON.read_bytes())
                self.assertEqual("", stdout)
                self.assertIn("  ! github fetch failed, leaving coding.json untouched:", stderr)

    def test_main_invalid_response_preserves_existing_bytes(self) -> None:
        for response in (None, [], "error", 42, {}, {"items": None}, {"items": {}}, {"items": "bad"}):
            with self.subTest(response=response):
                stdout, stderr = self.run_main(response)
                self.assertEqual(self.original, CODING.CODING_JSON.read_bytes())
                self.assertEqual("", stdout)
                self.assertIn("  ! github fetch failed, leaving coding.json untouched:", stderr)

    def test_main_zero_items_writes_null_label_and_href(self) -> None:
        stdout, stderr = self.run_main({"items": []})
        self.assertEqual({"label": None, "href": None, "syncedAt": "2026-12-02T12:00:00Z"},
                         json.loads(CODING.CODING_JSON.read_text()))
        self.assertEqual("  ✓ coding.json written: —\n", stdout)
        self.assertEqual("", stderr)

    def test_main_incomplete_results_keep_project_mapping(self) -> None:
        stdout, stderr = self.run_main({"items": [self.commit("example/current")], "incomplete_results": True})
        self.assertEqual({"label": "Current Project", "href": "/projects/current/", "syncedAt": "2026-12-02T12:00:00Z"},
                         json.loads(CODING.CODING_JSON.read_text()))
        self.assertEqual("  ✓ coding.json written: Current Project\n", stdout)
        self.assertEqual("", stderr)

    def test_main_unmapped_repo_links_to_github(self) -> None:
        self.run_main({"items": [self.commit("example/unmapped")]})
        self.assertEqual({"label": "unmapped", "href": "https://github.com/example/unmapped", "syncedAt": "2026-12-02T12:00:00Z"},
                         json.loads(CODING.CODING_JSON.read_text()))

    def test_main_unchanged_record_ignores_synced_at(self) -> None:
        original = b'{ "label": "Current Project", "href": "/projects/current/", "syncedAt": "before" }\r\n'
        CODING.CODING_JSON.write_bytes(original)
        stdout, stderr = self.run_main({"items": [self.commit("example/current")]})
        self.assertEqual(original, CODING.CODING_JSON.read_bytes())
        self.assertEqual("  · coding.json unchanged (still: Current Project)\n", stdout)
        self.assertEqual("", stderr)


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
            if page.parent.name == "maze" or page == MOVED_PAGE:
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

    def test_jsonld_keeps_site_and_project_without_blog(self) -> None:
        types = set()
        for page in self.pages:
            for raw in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page.read_text(), re.S):
                data = json.loads(raw)
                types.add(data["@type"])
                self.assertNotIn('"Blog"', raw)
                self.assertNotIn('"BlogPosting"', raw)
        self.assertTrue({"WebSite", "CreativeWork", "BreadcrumbList"} <= types)

    def test_not_found_links_to_board(self) -> None:
        content = (ROOT / "404.html").read_text()
        self.assertIn(f'Try <a href="{BUILD.BOARD_URL}">the board</a>, the workshop, or head back home.', content)

    def test_sitemap_keeps_local_pages_without_posts(self) -> None:
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        sitemap = ET.parse(ROOT / "sitemap.xml").getroot()
        urls = [entry.findtext("s:loc", namespaces=ns) for entry in sitemap]
        expected = [BUILD.SITE_ROOT, BUILD.absolute_url("/projects/"), RESUME_PIN]
        expected.extend(project["canonical"] for project in BUILD.load_projects())
        self.assertEqual(expected, urls)

    def test_llms_indexes_point_to_board_without_post_content(self) -> None:
        index = (ROOT / "llms.txt").read_text()
        full = (ROOT / "llms-full.txt").read_text()
        self.assertIn(f"- [Corkboard]({BUILD.BOARD_URL}) - [JSON listing]({BUILD.BOARD_URL}/_host/pins.json)", index)
        for removed in ("## Posts", "posts.json", "feed.xml", "/blog/", "/post/"):
            self.assertNotIn(removed, index + full)
        # The mirror contains only the overview, the résumé's address and current projects.
        self.assertEqual(["Site Overview", "Résumé", "Projects"], re.findall(r"^## (.+)$", full, re.M))

    def test_old_resume_address_only_sends_the_visitor_to_the_pin(self) -> None:
        content = MOVED_PAGE.read_text()
        self.assertIn(f'<meta http-equiv="refresh" content="0; url={RESUME_PIN}">', content)
        self.assertIn(f'<link rel="canonical" href="{RESUME_PIN}">', content)
        self.assertIn('<meta name="robots" content="noindex">', content)
        self.assertEqual([("href", RESUME_PIN), ("href", RESUME_PIN)], self.pages[MOVED_PAGE].references)
        self.assertEqual(
            ["html", "head", "meta", "title", "meta", "meta", "link", "meta", "body", "p", "a"],
            [tag for tag, _ in self.pages[MOVED_PAGE].tags],
        )

    def test_resume_content_and_pdf_are_gone(self) -> None:
        self.assertEqual(["index.html"], sorted(path.name for path in (ROOT / "resume").iterdir()))
        self.assertFalse((ROOT / "resume.txt").exists())
        self.assertNotIn(".resume", (ROOT / "css/shell.css").read_text())

    def test_every_resume_link_points_at_the_pin(self) -> None:
        for page, parser in self.pages.items():
            if page.parent.name == "maze" or page == MOVED_PAGE:
                continue
            with self.subTest(page=page.relative_to(ROOT)):
                links = [attrs for tag, attrs in parser.tags if tag == "a" and attrs.get("data-route") == "resume"]
                self.assertEqual([RESUME_PIN], [link["href"] for link in links])
        discovery = ["sitemap.xml", "llms.txt", "llms-full.txt", "humans.txt"]
        for name in discovery:
            with self.subTest(file=name):
                self.assertIn(RESUME_PIN, (ROOT / name).read_text())
        old = re.compile(r"""pknull\.ai/resume|["'(`\s]/resume\b|resume\.txt|resume\.pdf|resume/index\.md""")
        generated = [page for page in self.pages if page != MOVED_PAGE]
        sources = [ROOT / name for name in discovery] + list((ROOT / "projects").rglob("*.md"))
        sources += list((ROOT / "projects").rglob("*.txt")) + list((ROOT / "templates").glob("*.html"))
        for path in generated + sources:
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertEqual([], old.findall(path.read_text()))



class HomeBoardScriptTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_home_board_script(self) -> None:
        """The home page's list of the board, run in tests/board-list.mjs."""
        result = subprocess.run(
            ["node", str(ROOT / "tests" / "board-list.mjs")],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)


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
            self.assertIn(f'url={custom_board}/resume/"', BUILD.render_resume_moved_page())

    def test_ci_inputs_and_tracked_outputs_exist(self) -> None:
        workflow = (ROOT / ".github/workflows/build-index.yml").read_text()
        tracked = re.search(r'TRACKED="([^"]+)"', workflow)[1].split()
        for name in tracked:
            with self.subTest(path=name):
                self.assertTrue((ROOT / name).exists())
        for removed in ("posts.json", "feed.xml", "/blog/", "post/", "import-board-posts"):
            self.assertNotIn(removed, workflow)
        for source in ("llms.txt", "images/_variants.json"):
            self.assertIn(f"- '{source}'", workflow)
        for retired in ("resume/index.md", "resume/resume.pdf", "resume.txt"):
            self.assertNotIn(retired, workflow)


if __name__ == "__main__":
    unittest.main()
