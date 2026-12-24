# Building the site

The site is one page and a not-found page. `bin/build-index.py` writes them and
the crawler files from the JSON data files and `templates/base.html`.

## Before a push

The Projects fallback and crawler inventory come from the reviewed `repos.json`
on `main`. Refresh it by hand on a machine where `gh` is logged in as the site's
GitHub user, before a push that updates the snapshot or approves a private listing:

    python3 bin/sync-repos.py
    python3 bin/build-index.py
    python3 -m unittest discover -s tests

Read the changes to `repos.json` before a push. It is public: every name and
description in it will be, private repositories' included. Each repository gets
the same short listing; a private one is marked and has no address.

## Live Projects feed

The browser tries the `repos.json` served from the `projects-feed` branch on
raw.githubusercontent.com on page load. The page's built list covers missing,
failed or invalid feeds. The crawler files use the reviewed snapshot on `main`.

The **Sync Projects feed** workflow runs every ten minutes and on demand.
Configure its `PROJECT_REPOS_READ_TOKEN` repository secret with a fine-grained
token for the site's GitHub user, with read-only Metadata access to the owner's
repositories. The workflow publishes just the generated feed to `projects-feed`,
using the runner's separate repository credential. Its first successful run
creates the branch. A feed refresh does not rebuild Pages.

Public repositories can appear automatically. A private name must already be in
the reviewed snapshot as private, and the feed uses that approved description.
Add or revise private listings by reviewing `repos.json` on `main` as above.

## Tests

`python3 -m unittest discover -s tests` runs the Python tests, which also run
`tests/board-list.mjs` under node. A second build should change nothing.

The site's Content-Security-Policy refuses inline script, inline style and
event-handler attributes, and loads scripts and stylesheets from this site
only. Put code in `js/` or `css/` and link it; a test checks the built pages.
