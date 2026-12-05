#!/usr/bin/env python3
"""Write the reviewed snapshot or the independently published Projects feed.

Run by hand to write repos.json with the owner's gh login. The scheduled job
writes a separate feed and includes private names only from the reviewed snapshot.

repos.json is published. Every repository gets the same short listing: name,
description, main language, date of the last push, and whether it is a fork or
archived. Only a plainly public one also gets its address; nothing that leads
into a private one is written. The `gh` command does its own signing in; this
script handles no credential.

On any fetch failure or doubtful answer the destination is left as it was.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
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
    result = subprocess.run(['gh', 'api', path, '--hostname', 'github.com'], capture_output=True, text=True, timeout=60, check=True)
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
    language = item.get('language')
    if language is not None and not isinstance(language, str):
        raise ValueError('expected a repository language or null')
    record = {
        'name': name,
        'visibility': 'private',
        'language': language,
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


def read_existing(path):
    try:
        existing = json.loads(path.read_text())
        return existing if isinstance(existing, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def has_private(repos):
    return any(repo.get('visibility') == 'private' for repo in repos)


def main(argv=()):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--feed-output', type=Path, help='write the live feed to a separate file')
    args = parser.parse_args(argv)
    output = args.feed_output if args.feed_output is not None else REPOS_JSON
    if args.feed_output is not None and output.resolve() == REPOS_JSON.resolve():
        parser.error('the live feed must be separate from the reviewed repos.json')

    try:
        user = find_github_user()
        if not user:
            raise ValueError('no github user in meta.json (links.work)')
        repos = make_records(fetch_repos(user), user)
        if not repos:
            raise ValueError('GitHub listed no repositories')
        reviewed = read_existing(REPOS_JSON).get('repos') or []
        existing = (read_existing(output).get('repos') or []) if args.feed_output is not None else reviewed
        if (has_private(reviewed) or has_private(existing)) and not has_private(repos):
            raise ValueError('this gh login sees no private repositories, and the list has some')
        if args.feed_output is not None:
            approved = {repo['name'].casefold(): repo for repo in reviewed if repo.get('visibility') == 'private'}
            repos = [repo for repo in repos if repo['visibility'] == 'public' or repo['name'].casefold() in approved]
            if not repos:
                raise ValueError('no repositories eligible for the live feed')
            for repo in repos:
                if repo['visibility'] == 'private':
                    description = approved[repo['name'].casefold()].get('description', '')
                    if not isinstance(description, str):
                        raise ValueError('expected a reviewed private description')
                    repo['description'] = description
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        print(f'  ! gh fetch failed, leaving {output.name} untouched: {exc}', file=sys.stderr)
        return 1

    private = sum(repo['visibility'] == 'private' for repo in repos)
    counts = f'{len(repos)} repositories, {private} private'
    if repos == existing:
        print(f'  · {output.name} unchanged ({counts})')
        return 0
    record = {'syncedAt': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'repos': repos}
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        draft = Path(directory) / output.name
        draft.write_text(json.dumps(record, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        draft.replace(output)
    print(f'  ✓ {output.name} written: {counts}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
