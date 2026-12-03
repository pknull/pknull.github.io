#!/usr/bin/env python3
"""Write repos.json, the home page's list of the account's GitHub repositories.

Run by hand, on a machine where `gh` is logged in as the meta.json GitHub user:
only that login can see the private repositories. No scheduled job runs this.

repos.json is published. Every repository gets the same short listing: name,
description, main language, date of the last push, and whether it is a fork or
archived. Only a plainly public one also gets its address; nothing that leads
into a private one is written. The `gh` command does its own signing in; this
script handles no credential.

On any failure or doubtful answer repos.json is left as it was.
"""
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
META_JSON = ROOT / 'meta.json'
REPOS_JSON = ROOT / 'repos.json'

PAGE_SIZE = 100
MAX_PAGES = 50
GITHUB_USER_RE = re.compile(r'github\.com/([\w-]+)/?$')
REPO_NAME_RE = re.compile(r'[\w.-]+')


def find_github_user():
    meta = json.loads(META_JSON.read_text())
    work = (meta.get('links') or {}).get('work') or []
    for entry in work:
        m = GITHUB_USER_RE.search(entry.get('href', ''))
        if m:
            return m.group(1)
    return None


def gh_api(path):
    result = subprocess.run(['gh', 'api', path], capture_output=True, text=True, timeout=60, check=True)
    return json.loads(result.stdout)


def fetch_repos(user):
    """Every repository the account owns, as GitHub's API answers."""
    login = gh_api('user')['login']
    # The list is of whoever is signed in, so it must be the right account.
    if login.lower() != user.lower():
        raise ValueError(f'gh is logged in as {login}, not {user}')
    items = []
    for page in range(1, MAX_PAGES + 1):
        batch = gh_api(f'user/repos?affiliation=owner&visibility=all&per_page={PAGE_SIZE}&page={page}')
        if not isinstance(batch, list):
            raise ValueError('expected a list of repositories')
        items.extend(batch)
        if len(batch) < PAGE_SIZE:
            return items
    raise ValueError('too many pages of repositories')


def make_record(item, owner):
    name = item.get('name')
    if not isinstance(name, str) or not REPO_NAME_RE.fullmatch(name) or not name.strip('.'):
        raise ValueError('a repository has no usable name')
    pushed = item.get('pushed_at')
    record = {
        'name': name,
        'visibility': 'private',
        'language': item.get('language'),
        'pushed': datetime.fromisoformat(pushed.replace('Z', '+00:00')).date().isoformat() if pushed else None,
        'description': ' '.join((item.get('description') or '').split()),
        'fork': bool(item.get('fork')),
        'archived': bool(item.get('archived')),
    }
    # Public only when GitHub says so both ways; "internal" and silence are not.
    if item.get('private') is False and item.get('visibility') == 'public':
        record.update(visibility='public', url=f'https://github.com/{owner}/{name}')
    return record


def make_records(items, owner):
    """The published records of the owner's repositories, newest push first."""
    owned = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get('owner'), dict):
            raise ValueError('expected repository objects with an owner')
        if str(item['owner'].get('login', '')).lower() == owner.lower():
            owned.append(item)
    records = [(item.get('pushed_at') or '', make_record(item, owner)) for item in owned]
    records.sort(key=lambda pair: pair[1]['name'].lower())
    records.sort(key=lambda pair: pair[0], reverse=True)
    return [record for _, record in records]


def read_existing():
    try:
        existing = json.loads(REPOS_JSON.read_text())
        return existing if isinstance(existing, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def has_private(repos):
    return any(repo.get('visibility') == 'private' for repo in repos)


def main():
    try:
        user = find_github_user()
        if not user:
            raise ValueError('no github user in meta.json (links.work)')
        repos = make_records(fetch_repos(user), user)
        if not repos:
            raise ValueError('GitHub listed no repositories')
        existing = read_existing().get('repos') or []
        if has_private(existing) and not has_private(repos):
            raise ValueError('this gh login sees no private repositories, and the list has some')
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        print(f'  ! gh fetch failed, leaving repos.json untouched: {exc}', file=sys.stderr)
        return 1

    private = sum(repo['visibility'] == 'private' for repo in repos)
    counts = f'{len(repos)} repositories, {private} private'
    if repos == existing:
        print(f'  · repos.json unchanged ({counts})')
        return 0
    record = {'syncedAt': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'repos': repos}
    REPOS_JSON.write_text(json.dumps(record, indent=2, ensure_ascii=False) + '\n')
    print(f'  ✓ repos.json written: {counts}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
