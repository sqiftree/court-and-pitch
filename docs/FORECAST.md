# Prakiraan laga mendatang untuk integrasi agen

Dokumen ini menjelaskan alat offline baru untuk memprakirakan laga yang belum
dimainkan. Alat ini membaca satu berkas JSON, menghitung probabilitas kandang,
seri, dan tandang (H/D/A), lalu dapat membekukan hasilnya ke SQLite.

Tidak ada akses jaringan dan tidak ada kredensial di dalam berkas masukan.

## Berkas baru

| Berkas | Isi |
|---|---|
| `courtpitch/forecast.py` | Validasi `as_of`, penyaringan riwayat, model frekuensi berpenghalus, snapshot, dan pemuatan JSON |
| `courtpitch/store.py` | Pembekuan SQLite yang idempoten dan trigger imutabilitas |
| `run_forecast.py` | CLI `argparse` dengan kode keluar 0 atau 2 |
| `tests/test_forecast.py` | Tes unit dan tes end-to-end sintetis |
| `data/synthetic_upcoming.json` | Contoh sintetis, semua tim dan skor adalah rekaan |
| `docs/FORECAST.md` | Dokumen ini |

Berkas lama tidak diubah.

## Perintah

```bash
python run_forecast.py \
  --input data/synthetic_upcoming.json \
  --as-of 2025-09-01T12:00:00+07:00 \
  --db /tmp/courtpitch-forecast.sqlite \
  --json
```

Opsi:

| Opsi | Wajib | Arti |
|---|---|---|
| `--input` | ya | Berkas JSON permintaan |
| `--as-of` | ya | Batas waktu eksplisit, ISO 8601, harus punya offset |
| `--db` | tidak | Berkas SQLite tujuan pembekuan |
| `--json` | tidak | Cetak JSON untuk agen, bukan teks |
| `--alpha` | tidak | Penghalus Laplace, default dari JSON atau 1.0 |
| `--window` | tidak | Jumlah laga terakhir yang dipakai |
| `--mode` | tidak | Label mode, default dari JSON |

Kode keluar 0 berarti sukses. Kode keluar 2 berarti masukan tidak sah, dengan
pesan `error: ...` di stderr.

Pemakaian dari Python untuk agen:

```python
from courtpitch.forecast import forecast_upcoming, load_forecast_request
from courtpitch.store import ForecastStore

request = load_forecast_request("data/synthetic_upcoming.json", as_of=cutoff)
forecast = forecast_upcoming(
    request.history,
    request.upcoming,
    cutoff,
    alpha=request.alpha,
    window=request.window,
    mode=request.mode,
)
payload = forecast.to_payload()

with ForecastStore("frozen.sqlite") as store:
    result = store.freeze(forecast)
```

## Kontrak JSON

```json
{
  "as_of": "2025-09-01T12:00:00+07:00",
  "mode": "synthetic",
  "alpha": 1.0,
  "window": null,
  "history": [
    {
      "fixture_id": "SYN-UP-H1",
      "kickoff": "2025-08-03T19:00:00+07:00",
      "home": "Alpha",
      "away": "Beta",
      "home_goals": 2,
      "away_goals": 0,
      "observed_at": "2025-08-03T21:00:00+07:00"
    }
  ],
  "upcoming": [
    {
      "fixture_id": "SYN-UP-U1",
      "kickoff": "2025-09-06T19:00:00+07:00",
      "home": "Alpha",
      "away": "Gamma"
    }
  ]
}
```

Aturan yang ditegakkan:

1. `as_of` wajib eksplisit dan sadar zona waktu. Nilai tanpa offset ditolak.
   Nilai yang sah dinormalkan ke UTC, sehingga `2025-09-01T12:00:00+07:00` dan
   `2025-09-01T05:00:00+00:00` adalah cutoff yang sama: hash, `prediction_id`,
   dan baris SQLite-nya identik.
2. Setiap baris `history` wajib punya `observed_at`, yaitu kapan hasil laga
   benar-benar diketahui. Baris tanpa `observed_at` ditolak. Skor
   `home_goals` dan `away_goals` juga wajib ada agar laga selesai tidak
   dianggap seri 0-0 secara diam-diam.
3. Baris riwayat dengan `observed_at` setelah `as_of` tidak dipakai. Ini
   mencegah kebocoran hasil yang belum diketahui saat cutoff.
4. `observed_at` harus setelah kickoff. Observasi yang mendahului kickoff
   ditolak.
5. Setiap baris `upcoming` wajib punya kickoff setelah `as_of`. Kickoff yang
   sama dengan atau sebelum cutoff ditolak.
6. Baris `upcoming` tidak boleh membawa `observed_at`, dan skor yang mungkin
   ada diabaikan. Hasil laga mendatang tidak pernah masuk ke riwayat.
7. `fixture_id` unik di dalam riwayat dan di dalam daftar mendatang. ID yang
   muncul di kedua daftar ditolak.
8. Duplikat identik diabaikan. Duplikat dengan isi berbeda ditolak sebagai
   konflik.
9. `home` dan `away` wajib terisi dan tidak boleh sama.
10. `alpha` harus bilangan positif. `window` harus bilangan bulat positif atau
    `null`.

Jika `--as-of` dan `as_of` di JSON sama-sama ada, keduanya harus menunjuk
waktu yang sama. Perbedaan waktu ditolak agar cutoff tidak ambigu.

## Model dan keluaran

Probabilitas H/D/A dihitung dari frekuensi hasil pada riwayat yang lolos
filter, ditambah penghalus Laplace. Dengan `alpha = 1.0` dan `n` laga:

```text
p(H) = (jumlah_H + alpha) / (n + 3 * alpha)
p(D) = (jumlah_D + alpha) / (n + 3 * alpha)
p(A) = (jumlah_A + alpha) / (n + 3 * alpha)
```

Jika `window` diisi, hanya `window` laga terakhir yang dipakai. Snapshot
diidentifikasi oleh SHA-256 atas `as_of`, mode, alpha, window, riwayat yang
sudah diurutkan, dan daftar laga mendatang. Setiap prediksi mendapat
`prediction_id` turunan dari snapshot dan `fixture_id`.

Keluaran `--json` memuat:

- `as_of`, `mode`, `snapshot_hash`
- `history`, yaitu riwayat yang benar-benar dipakai
- `upcoming`, yaitu satu objek per laga dengan `probs`, `history_size`, dan
  `prediction_id`
- `freeze`, yaitu `db`, `inserted`, `skipped`, `replay`, dan daftar ID jika
  `--db` diberikan

Semua timestamp pada keluaran (`as_of`, `kickoff`, `frozen_at`) ditulis dalam
UTC dengan sufiks `+00:00`.

Agen dapat membaca `upcoming[].probs` dan memakai `prediction_id` sebagai kunci
stabil.

## Pembekuan SQLite

`ForecastStore.freeze` menulis satu baris di `forecast_runs` dan satu baris per
laga di `predictions` dalam satu transaksi `BEGIN IMMEDIATE`.

- Pemanggilan pertama melaporkan `inserted` sesuai jumlah prediksi.
- Pemanggilan ulang dengan snapshot yang sama melaporkan `skipped` dan tidak
  menambah baris.
- Snapshot dengan kunci yang sama tetapi isi berbeda ditolak dengan
  `StoreError`.
- Trigger SQLite menolak `UPDATE` dan `DELETE` pada kedua tabel. Imutabilitas
  tidak bergantung pada kode pemanggil.
- Jika satu baris gagal, seluruh transaksi di-rollback.
- Baris `forecast_runs` menyimpan `frozen_at` (jam dinding UTC saat pembekuan
  benar-benar terjadi) dan `replay`.

Verifikasi manual:

```bash
python run_forecast.py \
  --input data/synthetic_upcoming.json \
  --as-of 2025-09-01T12:00:00+07:00 \
  --db /tmp/courtpitch-forecast.sqlite \
  --json

python run_forecast.py \
  --input data/synthetic_upcoming.json \
  --as-of 2025-09-01T12:00:00+07:00 \
  --db /tmp/courtpitch-forecast.sqlite \
  --json

python - <<'PY'
import sqlite3

connection = sqlite3.connect("/tmp/courtpitch-forecast.sqlite")
print(connection.execute("SELECT COUNT(*) FROM forecast_runs").fetchone()[0])
print(connection.execute("SELECT COUNT(*) FROM predictions").fetchone()[0])
try:
    connection.execute("UPDATE predictions SET home = 'diubah'")
except sqlite3.DatabaseError as error:
    print("immutable:", error)
PY
```

Pemanggilan kedua harus melaporkan `inserted = 0` dan `skipped` sama dengan
jumlah prediksi. Perintah `UPDATE` harus gagal.

## Batas waktu bekukan: tepat waktu vs replay

`freeze` membaca jam setelah mendapat kunci tulis SQLite, bukan sebelum menunggu kunci:

| Kondisi | Mode `synthetic` | Mode `real` |
|---|---|---|
| `frozen_at <` kickoff pertama | diterima, `replay = false` | diterima, `replay = false` |
| `frozen_at >=` kickoff pertama | diterima, `replay = true` | ditolak `StoreError` |
| `as_of > frozen_at` | ditolak `StoreError` | ditolak `StoreError` |

Artinya snapshot yang dibekukan setelah kickoff tidak pernah bisa menyamar
sebagai prakiraan tepat waktu. Untuk data sintetis, replay tetap diizinkan
tetapi ditandai `replay = 1` pada baris run dan `replay = true` pada
`load_run`, `load_prediction`, dan keluaran `--json`. Untuk data nyata, replay
ditolak karena hasil laga sudah diketahui pada saat pembekuan.

`frozen_at` dapat diinjeksi lewat `store.freeze(forecast, frozen_at=...)` untuk
pengujian, tetapi tetap divalidasi dengan aturan yang sama dan wajib punya
offset. Contoh:

```python
from datetime import datetime, timezone

with ForecastStore("frozen.sqlite") as store:
    result = store.freeze(
        forecast,
        frozen_at=datetime(2025, 9, 5, 10, 0, tzinfo=timezone.utc),
    )
    assert result.replay is True
```

Basis data lama yang belum punya kolom `replay` dimigrasi otomatis saat
`ForecastStore` dibuka, dengan nilai default `0`. Status `replay` yang sudah
tersimpan tidak bisa diturunkan: pembekuan ulang snapshot yang sama dengan
`frozen_at` lebih awal ditolak, sedangkan pembekuan ulang yang lebih lambat
tetap melaporkan `replay` dari baris pertama.

## Verifikasi otomatis

```bash
python -m unittest discover -s tests -v
```

Tes baru mencakup:

- `as_of` tanpa offset, format salah, dan `as_of` yang tidak konsisten
- riwayat tanpa `observed_at`, observasi setelah cutoff, dan observasi sebelum
  kickoff
- duplikat identik dan duplikat konflik
- kickoff mendatang yang sama dengan atau sebelum cutoff
- hasil laga mendatang yang tidak boleh bocor
- probabilitas yang cocok dengan hitungan tangan
- snapshot yang stabil terhadap urutan masukan dan berubah saat riwayat berubah
- pembekuan pertama, pembekuan ulang, penolakan isi berbeda, rollback, dan
  trigger imutabilitas
- `as_of` dengan offset berbeda tetapi instan sama menghasilkan hash dan
  `prediction_id` yang sama, lalu pembekuan ulang dilaporkan `skipped`
- penolakan pembekuan mode `real` setelah kickoff, penerimaan sebelum kickoff,
  dan penandaan `replay` untuk data sintetis
- penolakan `as_of` yang lebih baru daripada `frozen_at` dan `frozen_at` tanpa
  offset
- CLI JSON end-to-end dengan SQLite, termasuk flag `replay`

## Batas

- Model ini hanya frekuensi hasil berpenghalus, bukan model kekuatan tim atau
  model skor. Ia berguna sebagai baseline integrasi, bukan klaim akurasi.
- `data/synthetic_upcoming.json` seluruhnya sintetis. Jangan mencampurnya
  dengan data nyata tanpa label.
- Alat ini tidak mengambil data dari jaringan dan tidak mengelola kredensial.
  Pemanggil bertanggung jawab menyiapkan berkas JSON yang sudah bersih.
- `replay = true` berarti snapshot dihitung jauh setelah kickoff. Jangan
  memakainya untuk mengklaim kinerja prakiraan tepat waktu.
- Hasil beku tidak boleh diperbarui. Perubahan cutoff atau riwayat menghasilkan
  snapshot baru dengan `snapshot_hash` dan `prediction_id` baru.
