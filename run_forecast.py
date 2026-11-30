#!/usr/bin/env python3
"""CLI offline untuk prakiraan laga mendatang.

Contoh:

    python run_forecast.py --input data/synthetic_upcoming.json \
        --as-of 2025-09-01T12:00:00+07:00 --db hasil.sqlite --json

Tidak ada akses jaringan. Semua data berasal dari berkas JSON dan hasil beku
ditulis ke SQLite yang ditentukan pemanggil.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from typing import List, Optional

from courtpitch.forecast import (
    ForecastError,
    forecast_upcoming,
    load_forecast_request,
    render_text,
)
from courtpitch.store import ForecastStore, StoreError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prakiraan offline laga mendatang dari riwayat yang sudah diamati."
    )
    parser.add_argument(
        "--input",
        required=True,
        help="Berkas JSON berisi as_of, history, dan upcoming.",
    )
    parser.add_argument(
        "--as-of",
        required=True,
        dest="as_of",
        help="Batas waktu eksplisit, ISO 8601 dengan offset, misalnya 2025-09-01T12:00:00+07:00.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Berkas SQLite tujuan pembekuan hasil. Opsional.",
    )
    parser.add_argument(
        "--alpha",
        type=float,
        default=None,
        help="Penghalusan Laplace. Default mengikuti JSON atau 1.0.",
    )
    parser.add_argument(
        "--window",
        type=int,
        default=None,
        help="Jumlah laga terakhir yang dipakai. Default mengikuti JSON atau semua.",
    )
    parser.add_argument(
        "--mode",
        default=None,
        help="Label mode data, misalnya synthetic. Default mengikuti JSON.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Cetak keluaran JSON untuk integrasi agen.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        request = load_forecast_request(args.input, as_of=args.as_of)
        alpha = args.alpha if args.alpha is not None else request.alpha
        window = args.window if args.window is not None else request.window
        mode = args.mode if args.mode is not None else request.mode

        forecast = forecast_upcoming(
            request.history,
            request.upcoming,
            args.as_of,
            alpha=alpha,
            window=window,
            mode=mode,
        )

        freeze_info = None
        if args.db:
            with ForecastStore(args.db) as store:
                result = store.freeze(forecast)
                freeze_info = {
                    "db": args.db,
                    "inserted": result.inserted,
                    "skipped": result.skipped,
                    "prediction_ids": list(result.prediction_ids),
                    "replay": result.replay,
                }

        if args.as_json:
            payload = forecast.to_payload()
            payload["freeze"] = freeze_info
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print(render_text(forecast))
            if freeze_info is not None:
                print(
                    "dibekukan: inserted={inserted} skipped={skipped} "
                    "replay={replay} db={db}".format(**freeze_info)
                )
        return 0
    except (ForecastError, StoreError, OSError, sqlite3.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
