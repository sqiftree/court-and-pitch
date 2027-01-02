# Preview deployment

GitHub Pages serves the `preview` branch. The [Match Lab snapshot](https://sqiftree.github.io/court-and-pitch/v1/) lives in `v1/` alongside the older synthetic reports at the branch root. The snapshot contains `index.html`, `swap.html` and `performance.html`. It does not run Team Scout or a Python server.

> **Before publishing:** The report tools below replace the branch tree. Preserve the `v1/` pages and any other reports you want to keep in the outgoing tree. Check all three snapshot URLs after deployment.

The instructions below cover the synthetic report workflow only.

## What leaves the repository

`courtpitch.deploy` collects a built directory by allowlist and refuses
everything else, so the published tree contains static assets only:

- allowed suffixes: `html`, `css`, `js`, `mjs`, `svg`, `png`, `jpg`, `jpeg`,
  `gif`, `webp`, `avif`, `ico`, `woff`, `woff2`, `txt`, `webmanifest`, `map`,
  plus `.nojekyll`;
- blocked even when requested by name: SQLite stores and their `-wal`, `-shm`
  and `-journal` sidecars, `.csv`, `.json`, `.md`, `.py`, `.env*`, `id_rsa`,
  `id_ed25519`, and anything outside the allowed suffix list;
- any text artifact that looks like a credential (`ghp_`, `gho_`, `ghu_`,
  `ghs_`, `ghr_`, `AKIA`, `xox[baprs]-`, PEM private key headers) fails the
  build instead of being redacted.

The commit is built with `commit-tree` against a temporary index, has no
working tree and carries only the allowlisted files. `main` is never checked
out, never moved and never merged by these tools.

## Verified hosting state

Checked on 1 December 2026:

- `sqiftree/court-and-pitch` is public, which is what a free Pages site needs;
- Pages is not enabled yet: `GET /repos/sqiftree/court-and-pitch/pages` returns
  404, and https://sqiftree.github.io/court-and-pitch/ returns 404;
- no `preview` branch exists on `origin` yet;
- the real match-report build (from `feat/synthetic-match-report`) passed the
  smoke path from a scratch copy of that worktree: `built 1 file; artifact
  allowlist and loopback smoke passed`, one 17 KB `index.html`, no external
  requests and no `file://` references.

Enabling Pages is a repository admin action with a side effect on the public
repository, so it is not part of this pull request. The commands below are for
whoever runs the publication.

## Before publishing

The report builders must be present at the repository root as `build_demo.py`
and `build_slip_demo.py`, each with the contract
`python3 build_demo.py --output-dir PATH`, producing `index.html`. To publish
both reports as one two-page site, use `tools/build_site.py`: it runs both
builders, adds a navigation bar linking the pages and writes `index.html`
(match report) and `slip.html` (slip report).

```sh
python3 -m unittest discover -s tests
python3 tools/smoke_preview.py --builder tools/build_site.py --dry-run
```

`smoke_preview.py` builds into a temporary directory, applies the artifact
allowlist, serves the result on `127.0.0.1` with an ephemeral port and requests
every file. `--dry-run` guarantees the repository `dist/` directory is never
written. It exits 2 when the builder is missing, the build is unsafe or a file
does not return 200. Add `--builder PATH` to build from a different location.

## Publish

```sh
python3 tools/publish_preview.py --site dist
python3 tools/publish_preview.py --site dist --confirm
```

The dry run prints the prepared commit and changes nothing on the remote; the
commit object it creates locally is unreachable and is garbage collected. The
confirmed run pushes to `refs/heads/preview` and prints the published `commit`
plus its `parent`, which is the previous preview commit. Record both lines:
the parent is the rollback target. The first publication has no parent.

Nothing else is pushed. No pull request is merged, no Pages setting is
changed and no tag is created.

## Turn Pages on, once

Publish first: Pages refuses a source branch that does not exist. Then enable
the site from the `preview` branch root:

```sh
printf '%s' '{"source":{"branch":"preview","path":"/"}}' \
  | gh api --method POST repos/sqiftree/court-and-pitch/pages --input -
gh api repos/sqiftree/court-and-pitch/pages --jq '.html_url, .status'
gh api repos/sqiftree/court-and-pitch/pages/builds/latest --jq '.status'
```

The first build takes a minute or two. The site URL is
https://sqiftree.github.io/court-and-pitch/ because this is a project site.

## Verify the public URL

```sh
curl -sS -o /dev/null -w '%{http_code}\n' https://sqiftree.github.io/court-and-pitch/
```

Then open the URL in a browser, at desktop width and at phone width, and check
all of the following before calling the demo ready:

- the page is the Court and Pitch report, not a repository file listing;
- exactly one match is shown, with home, draw and away probabilities that match
  the builder output printed by the CLI, not numbers invented by the page;
- the synthetic and replay labelling is visible, so a reader cannot mistake it
  for a live forecast or a track record;
- the browser console is clean and the page makes no external requests;
- a reload after a fresh publish shows the new content (Pages caches for a few
  minutes; add `?v=<commit>` to bypass the cache while checking).

A green CI run only proves the scripts are self-consistent. It does not prove
the site is reachable, so the URL check above is part of the publication, not
an optional extra.

## Re-publish after a change

Rebuild, smoke, publish again. Each publication chains onto the previous
preview commit, so history stays readable and rollback has a target.

```sh
python3 tools/build_site.py --output-dir dist
python3 tools/smoke_preview.py --builder tools/build_site.py --dry-run
python3 tools/publish_preview.py --site dist --confirm
```

## Roll back

```sh
python3 tools/rollback_preview.py --to previous
python3 tools/rollback_preview.py --to previous --confirm
```

`--to previous` resolves the parent of the published commit. Any preview
commit can be named instead: `--to <sha>`. The target tree is revalidated
against the artifact allowlist, so a rollback cannot publish a commit that
carries source, stores or data, and a commit without `index.html` is refused.
The push uses `--force-with-lease` after fetching, so a concurrent publication
aborts the rollback instead of being overwritten.

To remove the demo entirely:

```sh
python3 tools/rollback_preview.py --delete --confirm
```

The branch disappears and the host returns 404 after its next build. To also
delete the Pages site rather than leave it pointing at a missing branch:

```sh
gh api --method DELETE repos/sqiftree/court-and-pitch/pages
```

Deleting the branch does not touch `main`, the pull request or the branch that
holds the report work.

## Limits and follow-ups

- Two pages, no routing: only `/` (match report) and `/slip.html` (slip
  report) exist; any other path under the site returns 404.
- Do not merge the published branch into `main`.
- GitHub Pages serves the repository name in the path, so absolute links that
  assume `/` will break. The report must use relative URLs.
- The smoke check is local. Wiring `python3 tools/smoke_preview.py --dry-run`
  into `.github/workflows/offline.yml` needs a change to a workflow file, which
  this pull request deliberately leaves alone.
- The root match report is a synthetic replay of one match. It is not a live prediction, not
  a verified historical performance and not evidence for any track record. The
  licensed single-league source with verifiable observation times is still open
  M1 work.
