# Building the site

The site is one page and a not-found page. `bin/build-index.py` writes them and
the crawler files from the JSON data files and `templates/base.html`.

## Before a push

The Projects section is the list of the account's GitHub repositories, in
`repos.json`. It is written by hand, on a machine where `gh` is logged in as the
site's GitHub user, since only that login can see the private repositories:

    python3 bin/sync-repos.py
    python3 bin/build-index.py
    python3 -m unittest discover -s tests

Read the changes to `repos.json` before a push. It is public: every name and
description in it will be, private repositories' included. Each repository gets
the same short listing; a private one is marked and has no address.

No scheduled job runs `bin/sync-repos.py`. The hourly jobs sync reading, gaming
and the "building" entry, and leave `repos.json` alone.

## Tests

`python3 -m unittest discover -s tests` runs the Python tests, which also run
`tests/board-list.mjs` under node. A second build should change nothing.
