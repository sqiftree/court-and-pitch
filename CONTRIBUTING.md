# Contributing

Start with the [project requirements](docs/PRD.md). Pick one milestone and a question your experiment could disprove. Open an issue with your hypothesis, data sources and a test case. In the pull request, include the commands needed to reproduce your results, test results and limitations. Negative results are welcome. If you change both the baseline and the test dataset, report their effects separately.

Write documentation, comments and user-facing messages in English.

## Documented commands

Commands in fenced `sh`, `bash` and `console` blocks of `README.md` and `docs/*.md` are treated as real instructions. Continuous integration runs `python tools/check_docs_commands.py`, and that check fails when a command calls a Python script or a local `-m` module that is not in the repository, when a `--builder`, `--input` or `--schedule` path does not exist, or when a command uses an absolute path into a home directory. Run it locally after renaming a script or moving a fixture. Write paths relative to the repository root and say where to start instead of pasting your own checkout path.

## Data and licensing

The MIT license covers the project's original code and documentation. It does not cover third-party papers, feeds, team logos or datasets. For each source, record its origin, permissions, redistribution terms, version and access date. If permission is unclear, share a link or a synthetic fixture instead.

Do not upload credentials, private caches or nonpublic medical records. Use public reports about a player's availability to participate, not speculation about a diagnosis.
