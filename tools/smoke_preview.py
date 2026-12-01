#!/usr/bin/env python3
"""Build the static preview, check its allowlist and smoke-test it offline.

The UI sprint owns ``build_demo.py`` and exposes exactly:

    python3 build_demo.py --output-dir PATH

This script is the deployment side of that contract. It never uploads or
publishes. It builds into a temporary or empty directory, asks
``courtpitch.deploy`` which files may be served, then requests each file from
a loopback server and reports status codes.

Usage:
    python3 tools/smoke_preview.py --dry-run
    python3 tools/smoke_preview.py --dry-run --output-dir /tmp/preview
    python3 tools/smoke_preview.py                  # keeps serving on 127.0.0.1
"""

from __future__ import annotations

import argparse
import http.client
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from courtpitch.deploy import ArtifactError, collect, format_count  # noqa: E402


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass


def fail(message: str) -> int:
    print(f"smoke_preview: {message}", file=sys.stderr)
    return 2


def fetch(host: str, port: int, path: str) -> int:
    connection = http.client.HTTPConnection(host, port, timeout=10)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Offline build and smoke for the demo preview.")
    parser.add_argument("--builder", default="build_demo.py", help="builder script path")
    parser.add_argument("--output-dir", help="empty build directory (default: a temporary one)")
    parser.add_argument("--dry-run", action="store_true", help="check only, do not keep serving")
    args = parser.parse_args(argv)

    builder = Path(args.builder).expanduser()
    if not builder.is_absolute():
        builder = (Path.cwd() / builder).resolve()
    if not builder.is_file():
        return fail(f"builder not found: {args.builder}")

    temporary = None
    if args.output_dir:
        out = Path(args.output_dir).expanduser().resolve()
        if out.exists() and any(out.iterdir()):
            return fail(f"output directory is not empty: {out}")
        out.mkdir(parents=True, exist_ok=True)
    else:
        temporary = tempfile.TemporaryDirectory(prefix="courtpitch-preview-")
        out = Path(temporary.name) / "site"

    print(f"building with {builder.name} --output-dir {out}")
    built = subprocess.run(
        [sys.executable, str(builder), "--output-dir", str(out)],
        cwd=str(builder.parent),
        capture_output=True,
        text=True,
    )
    if built.stdout:
        print(built.stdout, end="")
    if built.returncode != 0:
        if built.stderr:
            print(built.stderr, end="", file=sys.stderr)
        return fail(f"builder exited with {built.returncode}")

    try:
        files = collect(out)
    except ArtifactError as exc:
        return fail(f"artifact allowlist rejected the build: {exc}")

    if "index.html" not in files:
        return fail("artifact allowlist has no index.html")

    print(f"artifact allowlist approved {format_count(len(files), 'file')}")

    handler = lambda *a, **kw: QuietHandler(*a, directory=str(out), **kw)  # noqa: E731
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(f"serving http://{host}:{port}/")

    failures = 0
    targets = [("GET /", "/")] + [(f"GET /{name}", f"/{name}") for name in files]
    for label, path in targets:
        status = fetch(host, port, path)
        print(f"{label} -> {status}")
        if status != 200:
            failures += 1

    if failures:
        server.shutdown()
        return fail(f"{failures} preview request(s) did not return 200")

    print(
        f"built {format_count(len(files), 'file')}; "
        "artifact allowlist and loopback smoke passed"
    )
    if args.dry_run:
        server.shutdown()
        return 0

    print("press Ctrl-C to stop")
    try:
        thread.join()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())