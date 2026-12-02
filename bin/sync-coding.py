#!/usr/bin/env python3
"""Sync the leading GitHub repo to coding.json from unauthenticated commit search.

Fetch the newest 100 commits by the meta.json user over seven days, weighting
each with a two-day half-life. Link the leader through projects.json if mapped,
otherwise to GitHub. Fetch or response parse errors leave coding.json untouched.
"""
import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
META_JSON = ROOT / 'meta.json'
PROJECTS_JSON = ROOT / 'projects.json'
CODING_JSON = ROOT / 'coding.json'

WINDOW_DAYS = 7
HALF_LIFE_DAYS = 2
GITHUB_USER_RE = re.compile(r'github\.com/([\w-]+)/?$')
GITHUB_REPO_RE = re.compile(r'github\.com/([\w-]+)/([\w.-]+?)/?$')


def find_github_user():
    meta = json.loads(META_JSON.read_text())
    work = (meta.get('links') or {}).get('work') or []
    for entry in work:
        m = GITHUB_USER_RE.search(entry.get('href', ''))
        if m:
            return m.group(1)
    return None


def fetch_commits(user):
    since = (datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)).date()
    query = urllib.parse.urlencode({
        'q': f'author:{user} committer-date:>={since.isoformat()}',
        'sort': 'committer-date',
        'order': 'desc',
        'per_page': 100,
    })
    url = f'https://api.github.com/search/commits?{query}'
    req = urllib.request.Request(
        url,
        headers={
            'User-Agent': 'pknull-journal/1.0 (+https://pknull.ai)',
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


def build_repo_to_project_map():
    """Return dict: 'owner/repo' -> {'slug': str, 'title': str}."""
    if not PROJECTS_JSON.exists():
        return {}
    projects = json.loads(PROJECTS_JSON.read_text())
    mapping = {}
    for p in projects:
        slug = p.get('slug')
        title = p.get('title') or slug
        if not slug:
            continue
        for link in p.get('links') or []:
            href = link.get('href', '')
            m = GITHUB_REPO_RE.search(href)
            if m:
                mapping[f'{m.group(1)}/{m.group(2)}'] = {'slug': slug, 'title': title}
    return mapping


def pick_leader(items):
    """Rank by weighted commits, then latest commit, then ascending repo name."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=WINDOW_DAYS)
    scores = {}
    latest = {}
    for item in items:
        try:
            repo_name = item['repository']['full_name']
            ts = datetime.fromisoformat(item['commit']['committer']['date'].replace('Z', '+00:00'))
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
        if not isinstance(repo_name, str) or not repo_name or ts.tzinfo is None:
            continue
        if ts < cutoff:
            continue
        age_days = max(0, (now - ts).total_seconds() / 86400)
        scores[repo_name] = scores.get(repo_name, 0) + 0.5 ** (age_days / HALF_LIFE_DAYS)
        latest[repo_name] = max(latest.get(repo_name, ts), ts)
    return max(sorted(scores), key=lambda name: (scores[name], latest[name]), default=None)


def make_record(repo, project_map):
    if not repo:
        return {
            'label': None,
            'href': None,
            'syncedAt': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        }
    project = project_map.get(repo)
    if project:
        label = project['title']
        href = f'/projects/{project["slug"]}/'
    else:
        label = repo.split('/', 1)[-1]
        href = f'https://github.com/{repo}'
    return {
        'label': label,
        'href': href,
        'syncedAt': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    }


def diff_excluding_timestamp(a, b):
    return {k: v for k, v in a.items() if k != 'syncedAt'} != {
        k: v for k, v in b.items() if k != 'syncedAt'
    }


def main():
    user = find_github_user()
    if not user:
        print('  ! no github user in meta.json (links.work)', file=sys.stderr)
        return

    try:
        response = fetch_commits(user)
        if not isinstance(response, dict) or not isinstance(response.get('items'), list):
            raise ValueError('expected a JSON object with an items list')
    except Exception as exc:
        print(f'  ! github fetch failed, leaving coding.json untouched: {exc}', file=sys.stderr)
        return

    repo = pick_leader(response['items'])
    project_map = build_repo_to_project_map()
    record = make_record(repo, project_map)
    new_text = json.dumps(record, indent=2, ensure_ascii=False) + '\n'

    if CODING_JSON.exists():
        try:
            existing = json.loads(CODING_JSON.read_text())
            if not diff_excluding_timestamp(existing, record):
                print(f'  · coding.json unchanged (still: {record.get("label") or "—"})')
                return
        except json.JSONDecodeError:
            pass  # malformed — overwrite

    CODING_JSON.write_text(new_text)
    print(f'  ✓ coding.json written: {record.get("label") or "—"}')


if __name__ == '__main__':
    main()
