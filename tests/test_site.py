from __future__ import annotations

import html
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
from urllib.parse import parse_qs, urljoin, urlsplit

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
                               CODING_JSON=root / "coding.json")
        self.addCleanup(paths.stop)
        paths.start()
        CODING.META_JSON.write_text(json.dumps({"links": {"work": [{"href": "https://github.com/example"}]}}))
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

    def test_main_names_the_repository_and_links_to_it(self) -> None:
        stdout, stderr = self.run_main({"items": [self.commit("example/current")], "incomplete_results": True})
        self.assertEqual({"label": "current", "href": "https://github.com/example/current", "syncedAt": "2026-12-02T12:00:00Z"},
                         json.loads(CODING.CODING_JSON.read_text()))
        self.assertEqual("  ✓ coding.json written: current\n", stdout)
        self.assertEqual("", stderr)

    def test_main_unchanged_record_ignores_synced_at(self) -> None:
        original = b'{ "label": "current", "href": "https://github.com/example/current", "syncedAt": "before" }\r\n'
        CODING.CODING_JSON.write_bytes(original)
        stdout, stderr = self.run_main({"items": [self.commit("example/current")]})
        self.assertEqual(original, CODING.CODING_JSON.read_bytes())
        self.assertEqual("  · coding.json unchanged (still: current)\n", stdout)
        self.assertEqual("", stderr)


API_ANSWER = ROOT / "tests" / "fixtures" / "repos-api.json"
# Both kinds are listed alike; only a public one has an address.
PRIVATE_KEYS = {"name", "visibility", "language", "pushed", "description", "fork", "archived"}
PUBLIC_KEYS = PRIVATE_KEYS | {"url"}


class SyncReposTests(unittest.TestCase):
    """bin/sync-repos.py against a made-up copy of GitHub's answer, never the account."""

    def setUp(self) -> None:
        self.script = load_script("sync-repos")
        self.answer = json.loads(API_ANSWER.read_text())

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        paths = patch.multiple(self.script, ROOT=root, META_JSON=root / "meta.json", REPOS_JSON=root / "repos.json")
        self.addCleanup(paths.stop)
        paths.start()
        self.script.META_JSON.write_text(json.dumps({"links": {"work": [{"href": "https://github.com/example"}]}}))

        commands = patch.object(self.script.subprocess, "run", side_effect=self.gh)
        self.addCleanup(commands.stop)
        self.commands = commands.start()
        self.login = "example"
        self.pages = [self.answer]
        self.error = None

    def gh(self, command, **options):
        if self.error:
            raise self.error
        if command[2] == "user":
            body = {"login": self.login}
        else:
            number = int(parse_qs(urlsplit(command[2]).query)["page"][0])
            body = self.pages[number - 1] if number <= len(self.pages) else []
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(body), stderr="")

    def run_main(self, *args):
        with (
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            status = self.script.main(args)
        return status, stdout.getvalue(), stderr.getvalue()

    def written(self):
        return {repo["name"]: repo for repo in json.loads(self.script.REPOS_JSON.read_text())["repos"]}

    def test_a_public_repository_is_written_whole(self) -> None:
        self.assertEqual(0, self.run_main()[0])
        repos = self.written()
        self.assertEqual({
            "name": "alpha", "visibility": "public", "language": "Python", "pushed": "2026-05-02",
            "description": "A public thing with a second line", "fork": False, "archived": False,
            "url": "https://github.com/example/alpha",
        }, repos["alpha"])
        for name, repo in repos.items():
            if repo["visibility"] == "public":
                with self.subTest(name=name):
                    self.assertEqual(PUBLIC_KEYS, set(repo))
        self.assertEqual(("", None, True), (repos["charlie"]["description"], repos["charlie"]["language"], repos["charlie"]["fork"]))
        self.assertTrue(repos["delta"]["archived"])
        self.assertIsNone(repos["golf"]["pushed"])

    def test_a_private_repository_is_written_as_the_same_listing_without_an_address(self) -> None:
        self.run_main()
        repos = self.written()
        self.assertEqual({
            "name": "bravo-hidden", "visibility": "private", "language": "Rust", "pushed": "2026-06-01",
            "description": "A private plan for bravo", "fork": True, "archived": True,
        }, repos["bravo-hidden"])
        text = self.script.REPOS_JSON.read_text()
        # Nothing that leads to the contents: neither its address nor its homepage.
        self.assertNotIn("github.com/example/bravo-hidden", text)
        self.assertNotIn("contents.example.test", text)

    def test_anything_not_plainly_public_is_treated_as_private(self) -> None:
        unsure = {"name": "unsure", "owner": {"login": "example"}, "description": "Unsure", "pushed_at": None,
                  "html_url": "https://github.com/example/unsure"}
        for extra in ({"private": False, "visibility": "internal"}, {"private": True, "visibility": "public"},
                      {"private": False}, {"visibility": "public"}, {}):
            with self.subTest(extra=extra):
                [record] = self.script.make_records([{**unsure, **extra}], "example")
                self.assertEqual(PRIVATE_KEYS, set(record))
                self.assertEqual(("private", "Unsure"), (record["visibility"], record["description"]))

    def test_only_the_accounts_own_repositories_newest_push_first(self) -> None:
        self.run_main()
        self.assertEqual(["delta", "bravo-hidden", "hotel", "alpha", "charlie", "echo-internal", "golf"],
                         list(self.written()))

    def test_it_asks_gh_for_every_page_and_never_for_a_token(self) -> None:
        def item(number):
            return {**self.answer[0], "name": f"r{number:03}"}

        self.pages = [[item(n) for n in range(100)], [item(n) for n in range(100, 103)]]
        self.run_main()
        self.assertEqual(103, len(self.written()))
        commands = [call.args[0] for call in self.commands.call_args_list]
        self.assertEqual([["gh", "api", "user", "--hostname", "github.com"]] + [
            ["gh", "api", f"user/repos?affiliation=owner&visibility=all&per_page=100&page={page}", "--hostname", "github.com"]
            for page in (1, 2)
        ], commands)
        source = (ROOT / "bin" / "sync-repos.py").read_text()
        for reach in ("auth token", "GITHUB_TOKEN", "GH_TOKEN", "Authorization", "environ"):
            self.assertNotIn(reach, source)

    def assert_left_alone(self, reason):
        before = b'{ "syncedAt": "before", "repos": [{"name": "kept", "visibility": "private"}] }\r\n'
        self.script.REPOS_JSON.write_bytes(before)
        status, stdout, stderr = self.run_main()
        self.assertNotEqual(0, status)
        self.assertEqual(before, self.script.REPOS_JSON.read_bytes())
        self.assertEqual("", stdout)
        self.assertIn("leaving repos.json untouched", stderr)
        self.assertIn(reason, stderr)

    def test_another_accounts_login_writes_nothing(self) -> None:
        self.login = "someone-else"
        self.assert_left_alone("someone-else")

    def test_a_failing_gh_writes_nothing(self) -> None:
        for error in (FileNotFoundError("gh"), subprocess.CalledProcessError(1, "gh"), subprocess.TimeoutExpired("gh", 60)):
            with self.subTest(error=type(error).__name__):
                self.error = error
                self.assert_left_alone("gh")

    def test_a_strange_answer_writes_nothing(self) -> None:
        for page in ([], {"message": "no"}, [None], [{"owner": {"login": "example"}}],
                     [{"owner": {"login": "example"}, "name": "../x", "private": False, "visibility": "public"}]):
            with self.subTest(page=page):
                self.pages = [page]
                self.assert_left_alone("")

    def test_a_login_that_sees_no_private_repositories_does_not_drop_them(self) -> None:
        self.pages = [[self.answer[0]]]
        self.assert_left_alone("private")

    def test_an_unchanged_list_is_not_rewritten(self) -> None:
        self.run_main()
        data = json.loads(self.script.REPOS_JSON.read_text())
        before = json.dumps({**data, "syncedAt": "before"}).encode()
        self.script.REPOS_JSON.write_bytes(before)
        status, stdout, _ = self.run_main()
        self.assertEqual(0, status)
        self.assertEqual(before, self.script.REPOS_JSON.read_bytes())
        self.assertIn("repos.json unchanged", stdout)

    def test_feed_refreshes_the_list_without_publishing_new_private_metadata(self) -> None:
        approved = b'{"repos":[{"name":"bravo-hidden","visibility":"private","description":"Reviewed text"}]}'
        self.script.REPOS_JSON.write_bytes(approved)
        feed = self.script.ROOT / "feed.json"
        self.assertEqual(0, self.run_main("--feed-output", str(feed))[0])
        self.assertEqual(approved, self.script.REPOS_JSON.read_bytes())
        records = {item["name"]: item for item in json.loads(feed.read_text())["repos"]}
        self.assertEqual("2026-06-01", records["bravo-hidden"]["pushed"])
        self.assertEqual("Reviewed text", records["bravo-hidden"]["description"])
        self.assertEqual(PRIVATE_KEYS, set(records["bravo-hidden"]))
        self.assertEqual("https://github.com/example/alpha", records["alpha"]["url"])
        self.assertNotIn("echo-internal", records)
        before = feed.read_bytes()
        self.pages = [[self.answer[0]]]
        self.assertNotEqual(0, self.run_main("--feed-output", str(feed))[0])
        self.assertEqual(before, feed.read_bytes())

    def test_live_output_cannot_overwrite_the_reviewed_snapshot(self) -> None:
        self.script.REPOS_JSON.write_text('{"repos":[]}')
        with self.assertRaises(SystemExit), patch("sys.stderr", new_callable=io.StringIO):
            self.run_main("--feed-output", str(self.script.REPOS_JSON))
        self.assertEqual('{"repos":[]}', self.script.REPOS_JSON.read_text())


class RepositoryListTests(unittest.TestCase):
    """How the page and the crawler files treat the list, on made-up records."""

    PUBLIC = {"name": "open-one", "visibility": "public", "language": "Python", "pushed": "2026-05-02",
              "description": "Does <one> thing & no more", "fork": False, "archived": False,
              "url": "https://github.com/example/open-one"}
    # A private record carrying an address it should not: the build must not open it.
    PRIVATE = {"name": "shut-one", "visibility": "private", "language": "Rust", "pushed": "2026-06-01",
               "description": "Keeps <two> things", "url": "https://github.com/example/shut-one",
               "fork": False, "archived": False}

    def rows(self, *repos):
        return repo_rows(BUILD.mark_outbound(
            f'<section id="projects">{BUILD.render_repo_list(list(repos))}</section>'))

    def test_a_private_entry_shows_its_short_listing_and_has_no_link(self) -> None:
        row = self.rows(self.PRIVATE)["shut-one"]
        self.assertEqual("2026.06.01 shut-one Keeps <two> things Rust private", words(row))
        self.assertNotIn("<two>", row)
        self.assertEqual([], anchors(row))
        for absent in ("github.com", "out-mark", ELSEWHERE):
            self.assertNotIn(absent, row)

    def test_a_public_entry_links_out_under_the_outbound_rules(self) -> None:
        row = self.rows(self.PUBLIC)["open-one"]
        [anchor] = anchors(row)
        self.assertEqual(self.PUBLIC["url"], anchor["href"])
        self.assertEqual("_blank", anchor["attrs"].get("target"))
        self.assertEqual("noopener", anchor["attrs"].get("rel"))
        self.assertTrue(anchor["marked"])
        self.assertEqual(
            "2026.05.02 open-one Does <one> thing & no more Python (opens elsewhere, in a new tab)", anchor["name"])
        self.assertNotIn("<one>", row)

    def test_a_description_with_quotes_stays_inside_its_title(self) -> None:
        said = 'Says "hello" & <waves>'
        row = self.rows({**self.PRIVATE, "description": said})["shut-one"]
        [title] = re.findall(r'<span class="repo-desc" title="([^"]*)">', row)
        self.assertEqual(said, html.unescape(title))
        self.assertNotIn("<waves>", row)

    def test_an_entry_without_a_description_shows_none(self) -> None:
        for repo, said in ((self.PUBLIC, "2026.05.02 open-one"), (self.PRIVATE, "2026.06.01 shut-one private")):
            with self.subTest(visibility=repo["visibility"]):
                row = self.rows({**repo, "description": "", "language": None})[repo["name"]]
                self.assertNotIn("repo-desc", row)
                self.assertNotIn("repo-lang", row)
                self.assertEqual(said, words(row))

    def test_fork_and_archived_are_marked_where_they_apply(self) -> None:
        for repo in (self.PUBLIC, self.PRIVATE):
            for fork, archived in ((False, False), (True, False), (False, True), (True, True)):
                with self.subTest(visibility=repo["visibility"], fork=fork, archived=archived):
                    row = self.rows({**repo, "fork": fork, "archived": archived})[repo["name"]]
                    self.assertEqual([word for word, applies in (("fork", fork), ("archived", archived)) if applies],
                                     re.findall(r'<span class="repo-mark">([^<]+)</span>', row))

    def test_newest_push_comes_first_and_never_pushed_last(self) -> None:
        def at(name, pushed):
            return {**self.PUBLIC, "name": name, "pushed": pushed}

        rows = self.rows(at("old", "2025-01-01"), at("never", None), at("new", "2026-06-01"),
                         at("same-a", "2026-02-01"), at("same-b", "2026-02-01"))
        # Within a day the data file's order, which is by the hour, stands.
        self.assertEqual(["new", "same-a", "same-b", "old", "never"], list(rows))

    def test_the_crawler_files_list_a_private_repository_without_an_address(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            index, full = root / "llms.txt", root / "llms-full.txt"
            index.write_text("# Site\n\n## Inventory\n")
            with (
                patch.multiple(BUILD, ROOT=root, LLMS_TXT=index, LLMS_FULL_TXT=full),
                patch("sys.stdout", new_callable=io.StringIO),
            ):
                listed = [self.PUBLIC, {**self.PRIVATE, "fork": True, "archived": True}]
                BUILD.build_llms_txt(listed)
                BUILD.build_llms_full_txt(listed)
            for target in (index, full):
                with self.subTest(file=target.name):
                    text = target.read_text()
                    self.assertNotIn("github.com/example/shut-one", text)
                    self.assertIn("\n- shut-one - private - Rust - pushed 2026-06-01 - fork - archived - "
                                  "Keeps <two> things\n", text)
                    self.assertIn("\n- [open-one](https://github.com/example/open-one) - Python - pushed 2026-05-02 - "
                                  "Does <one> thing & no more\n", text)
                    self.assertLess(text.index("shut-one"), text.index("open-one"))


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


BUILT_PAGES = ("index.html", "404.html")
CRAWLER_FILES = ("sitemap.xml", "robots.txt", "humans.txt", "llms.txt", "llms-full.txt", ".well-known/security.txt")
# Files the page's script reads, whose addresses it turns into links.
DATA_FILES = ("meta.json", "coding.json", "gaming.json", "reading.json")
LOCAL_ONLY = {".git", ".asha", ".claude", ".idea", "Memory", "Work", "node_modules", "__pycache__"}
ELSEWHERE = "opens elsewhere"

PROJECTS_NOTE = "Public ones open on GitHub, where the code lives; private ones have no link."
CORKBOARD_NOTE = "These open on a board I host myself. It answers visitors in the United States only."

class AnchorParser(HTMLParser):
    """Every link with its attributes, its accessible name and whether it is marked."""

    VOID = {"br", "hr", "img", "input", "link", "meta", "source"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.anchors: list[dict] = []
        self.current: dict | None = None
        self.hidden: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a":
            self.current = {"attrs": values, "name": "", "marked": False}
            self.anchors.append(self.current)
            return
        if self.current is None:
            return
        if "out-mark" in (values.get("class") or "").split():
            self.current["marked"] = values.get("aria-hidden") == "true"
        if tag in self.VOID:
            if tag == "img" and not self.hidden:
                self.current["name"] += values.get("alt") or ""
        elif self.hidden or values.get("aria-hidden") == "true":
            self.hidden.append(tag)

    def handle_endtag(self, tag):
        if tag == "a":
            self.current, self.hidden = None, []
        elif self.hidden:
            self.hidden.pop()

    def handle_data(self, data):
        if self.current is not None and not self.hidden:
            self.current["name"] += data


def anchors(markup: str) -> list[dict]:
    parser = AnchorParser()
    parser.feed(markup)
    for anchor in parser.anchors:
        label = anchor["attrs"].get("aria-label") or anchor["name"]
        anchor["name"] = " ".join(label.split())
        anchor["href"] = anchor["attrs"].get("href") or ""
    return parser.anchors


def leaves_site(href: str) -> bool:
    host = urlsplit(href).netloc.lower()
    return bool(host) and host not in {"pknull.ai", "www.pknull.ai"}


def section(markup: str, ident: str) -> str:
    start = re.search(rf'<section id="{ident}"[^>]*>', markup)
    if not start:
        raise AssertionError(f"no section #{ident}")
    depth = 0
    for tag in re.finditer(r"<(/?)section\b[^>]*>", markup[start.start():]):
        depth += -1 if tag[1] else 1
        if not depth:
            return markup[start.start():start.start() + tag.end()]
    raise AssertionError(f"section #{ident} is not closed")


def repo_rows(markup: str) -> dict[str, str]:
    result = {}
    for row in re.findall(r'<li class="repo-(?:public|private)">.*?</li>', section(markup, "projects"), re.S):
        result[html.unescape(re.search(r'<span class="repo-name">([^<]+)</span>', row)[1])] = row
    return result


def words(row: str) -> str:
    """What a row says, without the outbound mark and its spoken note."""
    bare = re.sub(r'<span class="(?:out-mark|sr-only)"[^>]*>[^<]*</span>', "", row)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", bare)).split())


def committed_repos() -> list[dict]:
    return json.loads((ROOT / "repos.json").read_text())["repos"]


class LandingPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.home = (ROOT / "index.html").read_text()
        cls.lost = (ROOT / "404.html").read_text()

    def site_files(self, *suffixes):
        found = set()
        for path in ROOT.rglob("*"):
            relative = path.relative_to(ROOT)
            if relative.parts[0] in {"templates", "tests"} or LOCAL_ONLY & set(relative.parts):
                continue
            if path.is_file() and path.suffix in suffixes:
                found.add(relative.as_posix())
        return found

    def test_only_the_allowed_pages_exist(self) -> None:
        self.assertEqual(set(BUILT_PAGES), self.site_files(".html", ".htm"))
        self.assertEqual({"BUILDING.md"}, self.site_files(".md"))  # the repository's notes
        self.assertEqual(
            {"robots.txt", "humans.txt", "llms.txt", "llms-full.txt",
             "7e182561dc1badb418d28390590658bc.txt", ".well-known/security.txt"},
            self.site_files(".txt"),
        )
        self.assertTrue((ROOT / "CNAME").is_file())

    def test_pages_carry_no_inline_code(self) -> None:
        """The site's Content-Security-Policy allows no inline script, style or
        event handler, and scripts and stylesheets only from this site."""
        for name in BUILT_PAGES:
            parser = ReferenceParser()
            parser.feed((ROOT / name).read_text())
            for tag, attrs in parser.tags:
                with self.subTest(page=name, tag=tag, attrs=attrs):
                    self.assertEqual([], [attr for attr in attrs if attr.startswith("on")])
                    self.assertNotIn("style", attrs)
                    self.assertNotEqual("style", tag)
                    if tag == "script" and attrs.get("type") != "application/ld+json":
                        self.assertTrue(attrs.get("src"))
                        self.assertEqual("", urlsplit(attrs["src"]).netloc)
                    if tag == "link" and "stylesheet" in (attrs.get("rel") or "").split():
                        self.assertEqual("", urlsplit(attrs.get("href") or "").netloc)

    def test_what_served_only_removed_pages_is_gone(self) -> None:
        for name in ("projects", "maze", "test.md", "css/hljs-light.css", "css/hljs-dark.css",
                     "fonts/JetBrainsMonoMaze-Regular.woff2", ".github/workflows/maze-smoke.yml",
                     "tests/maze-generation.mjs", "tests/maze-smoke.mjs",
                     "tests/shade-reentry.mjs", "tests/shade-transition.mjs", "projects.json"):
            with self.subTest(path=name):
                self.assertFalse((ROOT / name).exists())
        shipped = "".join((ROOT / name).read_text() for name in (
            "templates/base.html", "js/app.js", "css/shell.css", "bin/build-index.py", "bin/sync-coding.py",
            "index.html", "llms.txt", "humans.txt", ".github/workflows/build-index.yml"))
        for leftover in ("highlight.min", "hljs", "mermaid", "code-toolbar", "routePathFromHash", "/maze", "/projects/",
                         "projects.json", "proj-card", "proj-list", "proj-language", "proj-repos", "etymology",
                         "Notable Projects", "--gb-blue"):
            with self.subTest(leftover=leftover):
                self.assertNotIn(leftover, shipped)

    def test_nothing_points_at_a_removed_page(self) -> None:
        removed = re.compile(r"""(?:pknull\.ai|["'(`\s=])/(?:projects(?!\.json)|maze|blog|post)\b""")
        names = BUILT_PAGES + CRAWLER_FILES + DATA_FILES + (
            "templates/base.html", "js/app.js", "css/shell.css", "bin/build-index.py", "bin/sync-coding.py",
            ".github/workflows/build-index.yml")
        for name in names:
            with self.subTest(file=name):
                content = (ROOT / name).read_text()
                self.assertEqual([], removed.findall(content))
                for url in re.findall(r"""https://pknull\.ai(/[^\s"'<>)`,\\]*)?""", content):
                    if url.startswith("/$"):
                        continue  # a shell variable in the workflow: the IndexNow key file
                    path = urlsplit(url).path.rstrip(".")
                    # The 404 page names itself as canonical; every other address is a file here.
                    target = ROOT / path.lstrip("/")
                    self.assertTrue((target / "index.html" if target.is_dir() else target).is_file(), url)

    def test_the_page_has_corkboard_projects_and_about_in_that_order(self) -> None:
        self.assertEqual(["corkboard", "projects", "about"], re.findall(r'<section id="([^"]+)"', self.home))
        self.assertEqual([("01", "Corkboard"), ("02", "Projects"), ("03", "About")],
                         re.findall(r'data-idx="(\d+)"><h2 id="[^"]+-h2"><em>([^<]+)</em></h2>', self.home))
        about = section(self.home, "about")
        for kept in ('class="about-portrait"', 'class="about-bio"', 'class="link-grid"'):
            self.assertIn(kept, about)
        for kept in ('id="hero-title"', 'id="hero-descriptor"', 'id="hero-last-entry"', 'class="hero-aside"',
                     'id="now-val-now"', 'id="now-val-reading"', 'id="now-val-gaming"', 'id="now-val-building"',
                     'id="mode-toggle"', "data-edge-labels="):
            self.assertIn(kept, self.home)

    def test_menu_jumps_to_the_sections_and_sends_the_resume_out(self) -> None:
        for markup, prefix in ((self.home, ""), (self.lost, "/")):
            nav = re.search(r'<nav class="nb-nav"[^>]*>.*?</nav>', markup, re.S)[0]
            entries = [(anchor["href"], anchor["name"].split(" (")[0]) for anchor in anchors(nav)]
            self.assertEqual([
                (f"{prefix}#corkboard", "Corkboard"), (f"{prefix}#projects", "Projects"),
                (f"{prefix}#about", "About"), (RESUME_PIN, "Résumé"),
            ], entries)
        # A jump lands on the section's own heading: the hero is no part of About.
        for ident in ("about", "projects", "corkboard"):
            self.assertRegex(section(self.home, ident),
                             rf'^<section id="{ident}"[^>]*><div class="col-hd [^>]*><h2 id="{ident}-h2">')

    def test_corkboard_and_projects_share_one_band_between_the_hero_and_about(self) -> None:
        about = section(self.home, "about")
        corkboard, projects = section(self.home, "corkboard"), section(self.home, "projects")
        # The hero opens the page, the band holds the two lists and nothing else,
        # and About closes it outside the band, full width.
        self.assertRegex(self.home, r'<main [^>]*>\s*<section class="hero"')
        self.assertIn(f'</aside></section><div class="home-split">{corkboard}{projects}</div>{about}', self.home)
        self.assertRegex(self.home, rf'{re.escape(about)}\s*</main>')
        self.assertEqual(1, self.home.count('class="home-split"'))
        self.assertIn("<div data-board-list>", corkboard)
        rows = re.findall(r'<li class="repo-(?:public|private)">', projects)
        self.assertEqual(len(committed_repos()), len(rows))
        for hiding in ("show all", "<details", "<button", " hidden"):
            with self.subTest(hiding=hiding):
                self.assertNotIn(hiding, (corkboard + projects).lower())

    def test_a_cut_description_is_whole_for_a_pointer_and_a_screen_reader(self) -> None:
        described = [repo for repo in committed_repos() if repo["description"]]
        self.assertTrue(described)
        rows = repo_rows(self.home)
        for repo in described:
            with self.subTest(repository=repo["name"]):
                [(attrs, text)] = re.findall(r'<span class="repo-desc"([^>]*)>([^<]*)</span>', rows[repo["name"]])
                self.assertEqual(repo["description"], html.unescape(text))
                title = re.search(r'\btitle="([^"]*)"', attrs)
                self.assertIsNotNone(title, "no full text for a pointer")
                self.assertEqual(repo["description"], html.unescape(title[1]))
                self.assertNotIn("aria-hidden", attrs)

    def test_the_hero_has_no_buttons_of_its_own(self) -> None:
        for gone in ("hero-actions", "btn-pri", "btn-sec"):
            self.assertNotIn(gone, self.home)

    def test_every_outbound_link_opens_elsewhere_and_says_so(self) -> None:
        for page, markup in (("index.html", self.home), ("404.html", self.lost)):
            outbound = [anchor for anchor in anchors(markup) if leaves_site(anchor["href"])]
            self.assertTrue(outbound)
            for anchor in outbound:
                with self.subTest(page=page, href=anchor["href"], name=anchor["name"]):
                    rel = (anchor["attrs"].get("rel") or "").split()
                    self.assertEqual("_blank", anchor["attrs"].get("target"))
                    self.assertIn("noopener", rel)
                    if anchor["href"].startswith(BUILD.BOARD_URL):
                        self.assertNotIn("noreferrer", rel)
                    self.assertTrue(anchor["marked"], "no outbound mark")
                    self.assertEqual(1, anchor["name"].count(ELSEWHERE))
        hrefs = {anchor["href"] for anchor in anchors(self.home) if leaves_site(anchor["href"])}
        for expected in (BUILD.BOARD_URL, RESUME_PIN, "https://github.com/pknull/asha",
                         "https://www.linkedin.com/in/louisg"):
            self.assertIn(expected, hrefs)

    def test_links_that_stay_on_the_site_are_plain(self) -> None:
        for page, markup in (("index.html", self.home), ("404.html", self.lost)):
            staying = [anchor for anchor in anchors(markup) if not leaves_site(anchor["href"])]
            self.assertTrue(any("#" in anchor["href"] for anchor in staying))
            for anchor in staying:
                with self.subTest(page=page, href=anchor["href"]):
                    self.assertNotIn("target", anchor["attrs"])
                    self.assertNotIn("noopener", anchor["attrs"].get("rel") or "")
                    self.assertFalse(anchor["marked"])
                    self.assertNotIn(ELSEWHERE, anchor["name"])

    def test_the_projects_are_the_repositories_newest_push_first(self) -> None:
        repos = committed_repos()
        rows = repo_rows(self.home)
        self.assertEqual([repo["name"] for repo in repos], list(rows))
        dates = [repo["pushed"] or "" for repo in repos]
        self.assertEqual(sorted(dates, reverse=True), dates)
        for repo in repos:
            with self.subTest(repository=repo["name"]):
                row = rows[repo["name"]]
                said = [(repo["pushed"] or "").replace("-", "."), repo["name"], repo["description"], repo["language"],
                        "fork" if repo["fork"] else "", "archived" if repo["archived"] else ""]
                if repo["visibility"] == "public":
                    self.assertEqual([repo["url"]], [anchor["href"] for anchor in anchors(row)])
                    self.assertRegex(repo["url"], r"\Ahttps://github\.com/pknull/[\w.-]+\Z")
                else:
                    said.append("private")
                    self.assertEqual([], anchors(row))
                self.assertEqual(" ".join(" ".join(filter(None, said)).split()), words(row))

    def test_the_committed_list_gives_no_private_repository_an_address(self) -> None:
        repos = committed_repos()
        self.assertTrue(repos)
        for repo in repos:
            with self.subTest(repository=repo["name"]):
                self.assertIn(repo["visibility"], ("public", "private"))
                self.assertEqual(PUBLIC_KEYS if repo["visibility"] == "public" else PRIVATE_KEYS, set(repo))

    def test_each_section_that_leaves_has_one_plain_notice_under_its_heading(self) -> None:
        for ident, note in (("projects", PROJECTS_NOTE), ("corkboard", CORKBOARD_NOTE)):
            with self.subTest(section=ident):
                body = section(self.home, ident)
                self.assertRegex(body, rf'</h2>(?:(?!</div>).)*</div><p class="section-note">{re.escape(note)}</p>')
                self.assertEqual(1, body.count('class="section-note"'))
        self.assertEqual(2, self.home.count('class="section-note"'))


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
        body = section(home, "corkboard")
        self.assertEqual(BUILD.BOARD_URL, re.search(r'data-board="([^"]+)"', body)[1])
        self.assertIn('data-idx="01"', body)
        self.assertIn("open the board", [anchor["name"].split(" (")[0] for anchor in anchors(body)])
        fallback = re.search(r"<div data-board-list>(.*?)</div>", body, re.S)[1]
        self.assertEqual("The list comes from the board, which is open to visitors in the United States only.",
                         re.sub(r'<span class="(?:out-mark|sr-only)"[^>]*>.*?</span>|<[^>]+>', "", fallback))
        self.assertNotIn("<ol", body)
        self.assertIn('id="hero-last-entry"></span>', home)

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

    def test_jsonld_describes_the_one_page(self) -> None:
        found = []
        for page in self.pages:
            for raw in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page.read_text(), re.S):
                found.append(json.loads(raw))
        self.assertEqual(["WebSite"], [data["@type"] for data in found])
        self.assertEqual(BUILD.SITE_ROOT, found[0]["url"])
        self.assertEqual(BUILD.SITE_DESCRIPTION, found[0]["description"])
        self.assertIn("https://github.com/pknull", found[0]["author"]["sameAs"])
        self.assertIn(f'<meta name="description" content="{BUILD.SITE_DESCRIPTION}">', (ROOT / "index.html").read_text())

    def test_not_found_points_home(self) -> None:
        content = (ROOT / "404.html").read_text()
        body = re.search(r"<main[^>]*>(.*?)</main>", content, re.S)[1]
        self.assertEqual(["/", "/", BUILD.BOARD_URL], [anchor["href"] for anchor in anchors(body)])
        self.assertNotIn("workshop", body)

    def test_sitemap_lists_only_the_home_page(self) -> None:
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        sitemap = ET.parse(ROOT / "sitemap.xml").getroot()
        self.assertEqual([BUILD.SITE_ROOT], [entry.findtext("s:loc", namespaces=ns) for entry in sitemap])

    def test_crawler_files_describe_the_one_page(self) -> None:
        index = (ROOT / "llms.txt").read_text()
        full = (ROOT / "llms-full.txt").read_text()
        humans = (ROOT / "humans.txt").read_text()
        self.assertIn(f"- [Corkboard]({BUILD.BOARD_URL}) - [JSON listing]({BUILD.BOARD_URL}/_host/pins.json)", index)
        self.assertIn("in three parts: Corkboard, Projects and About.", index)
        self.assertIn("Shape: one page (Corkboard, Projects, About);", humans)
        written = index.split("## Inventory")[0] + full.split("## Projects")[0] + humans
        for removed in ("## Posts", "posts.json", "feed.xml", "index.md", "index.txt", "/<slug>", "maze",
                        "highlight.js", "multipage", "Notable Projects", "projects.json"):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, written)
        for name, text in (("llms.txt", index), ("humans.txt", humans)):
            with self.subTest(file=name):
                self.assertIn("https://pknull.ai/repos.json", text)
                self.assertIn("private", text)
        for withheld in ("named only", "only named", "no description"):
            with self.subTest(claim=withheld):
                self.assertNotIn(withheld, " ".join((written + full.split("## Projects")[1].split("\n- ")[0]).split()))
        self.assertEqual(["Site Overview", "Projects", "Corkboard", "Résumé"], re.findall(r"^## (.+)$", full, re.M))
        listed = {
            "llms.txt": index.split("### Projects\n")[1],
            "llms-full.txt": full.split("## Projects\n")[1].split("\n## ")[0],
        }
        for name, body in listed.items():
            lines = [line for line in body.splitlines() if line.startswith("- ")]
            self.assertEqual(len(committed_repos()), len(lines), name)
            for repo, line in zip(committed_repos(), lines):
                with self.subTest(file=name, repository=repo["name"]):
                    if repo["visibility"] == "public":
                        self.assertTrue(line.startswith(f"- [{repo['name']}]({repo['url']}) - "), line)
                    else:
                        parts = [repo["name"], "private", repo["language"], repo["pushed"] and f"pushed {repo['pushed']}",
                                 repo["fork"] and "fork", repo["archived"] and "archived",
                                 BUILD.asciify_punctuation(repo["description"])]
                        self.assertEqual("- " + " - ".join(filter(None, parts)), line)

    def test_resume_page_is_gone(self) -> None:
        for name in ("resume", "resume.txt"):
            with self.subTest(path=name):
                self.assertFalse((ROOT / name).exists())
        self.assertNotIn(".resume", (ROOT / "css/shell.css").read_text())

    def test_every_resume_link_points_at_the_pin(self) -> None:
        for page, parser in self.pages.items():
            with self.subTest(page=page.relative_to(ROOT)):
                links = [attrs for tag, attrs in parser.tags if tag == "a" and attrs.get("data-route") == "resume"]
                self.assertEqual([RESUME_PIN], [link["href"] for link in links])
        for name in ("llms.txt", "llms-full.txt", "humans.txt"):
            with self.subTest(file=name):
                self.assertIn(RESUME_PIN, (ROOT / name).read_text())

    def test_nothing_on_the_built_site_links_to_the_old_resume_address(self) -> None:
        own_hosts = {urlsplit(BUILD.SITE_ROOT).netloc, "www." + urlsplit(BUILD.SITE_ROOT).netloc}
        linked = []
        for page, parser in self.pages.items():
            address = urljoin(BUILD.SITE_ROOT, page.relative_to(ROOT).as_posix())
            for attr, url in parser.references:
                target = urlsplit(urljoin(address, url))
                if target.netloc.lower() in own_hosts and re.match(r"/resume(?:[/.]|$)", target.path):
                    linked.append(f"{page.relative_to(ROOT)}: {attr}={url}")
        self.assertEqual([], linked)

        # Addresses outside link attributes: metadata, JSON-LD, scripts and crawler files.
        old = re.compile(r"""pknull\.ai/resume|["'(`\s=]/resume\b|resume\.txt|resume\.pdf|resume/index\.""")
        paths = set(self.pages)
        for pattern in ("*.txt", "*.xml", "*.json", ".well-known/*", "js/*.js", "css/*.css",
                        "templates/*.html", ".github/workflows/*.yml"):
            paths.update(ROOT.glob(pattern))
        for path in sorted(paths):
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
        attribute = re.search(r'data-edge-labels="([^"]*)"', rendered)
        self.assertIsNotNone(attribute)
        # Compare what the browser reads: the attribute unescaped, then parsed as JSON.
        self.assertEqual(
            ["PK / 00101 / EUG / " + phrase.upper() for phrase in BUILD.EDGE_ROTATION_PHRASES],
            json.loads(html.unescape(attribute.group(1))),
        )

    def test_home_headers_without_actions_use_two_column_grid(self) -> None:
        rendered = BUILD.render_home_page([], {"bio": ["Bio"], "links": {"Web": []}})
        # About and Projects have no action of their own; Corkboard does.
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

    def test_no_scheduled_job_writes_or_commits_the_repository_list(self) -> None:
        """Scheduled jobs leave the reviewed snapshot on main to the owner."""
        for workflow in sorted((ROOT / ".github/workflows").glob("*.yml")):
            with self.subTest(workflow=workflow.name):
                text = workflow.read_text()
                if workflow.name == "sync-projects-feed.yml":
                    self.assertIn('FEED_DIR="$RUNNER_TEMP/projects-feed"', text)
                    self.assertIn(">> \"$GITHUB_ENV\"", text)
                    self.assertIn('bin/sync-repos.py --feed-output "$FEED_DIR/repos.json"', text)
                    self.assertIn('"$feed_commit:refs/heads/projects-feed"', text)
                    self.assertIn('git -C "$FEED_DIR" add -- repos.json', text)
                    continue
                self.assertNotIn("sync-repos", text)
                for line in re.findall(r"^.*(?:git add|git commit|TRACKED=).*$", text, re.M):
                    self.assertNotIn("repos.json", line)
                    self.assertNotRegex(line, r"git add (?:-A|--all|\.)|git commit -a")
        for name in ("build-index", "sync-coding", "sync-gaming", "sync-reading"):
            with self.subTest(script=name):
                self.assertNotRegex((ROOT / "bin" / f"{name}.py").read_text(), r"REPOS_JSON\.write")

    def test_the_building_notes_say_the_list_is_synced_by_hand(self) -> None:
        notes = " ".join((ROOT / "BUILDING.md").read_text().split())
        for said in ("python3 bin/sync-repos.py", "by hand", "before a push", "private", "description"):
            self.assertIn(said, notes)
        self.assertNotIn("nothing else", notes)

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

    def test_board_url_is_supplied_by_builder(self) -> None:
        app = (ROOT / "js/app.js").read_text()
        template = (ROOT / "templates/base.html").read_text()
        self.assertNotIn(BUILD.BOARD_URL, app + template)
        custom_board = "https://example.test/board"
        with patch.object(BUILD, "BOARD_URL", custom_board):
            self.assertIn(f'data-board="{custom_board}"', BUILD.render_home_page([], {}))
            self.assertEqual(f"{custom_board}/resume/", BUILD.resume_url())

    def test_ci_inputs_and_tracked_outputs_exist(self) -> None:
        workflow = (ROOT / ".github/workflows/build-index.yml").read_text()
        tracked = re.search(r'TRACKED="([^"]+)"', workflow)[1].split()
        for name in tracked:
            with self.subTest(path=name):
                self.assertTrue((ROOT / name).exists())
        for removed in ("posts.json", "feed.xml", "/blog/", "post/", "import-board-posts", "projects/", "pyyaml"):
            self.assertNotIn(removed, workflow)
        self.assertNotIn("repos.json", tracked, "repos.json is written by hand")
        for source in ("llms.txt", "images/_variants.json", "repos.json"):
            self.assertIn(f"- '{source}'", workflow)
        for retired in ("resume/", "resume.txt"):
            self.assertNotIn(retired, workflow)


if __name__ == "__main__":
    unittest.main()
