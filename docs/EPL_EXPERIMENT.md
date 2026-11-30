# Eksperimen EPL: panjang riwayat 1/2/4 musim

Status: selesai dijalankan pada data openfootball yang dipin.
Ruang lingkup: `experiments/`, `tests/test_experiment_runner.py`, dokumen ini.
Tidak ada perubahan pada paket M0 (`courtpitch/`) maupun CLI forecast.

## Ringkasan

Empat metode peramalan H/D/A dibandingkan pada panjang riwayat 1, 2, dan 4
musim, seluruhnya dievaluasi pada **kohort validasi yang sama**: 380 laga
Premier League 2023-24. Metode dipilih murni dari log loss validasi. Metrik
holdout (2024-25) dilaporkan terpisah untuk setiap kandidat dan **tidak pernah**
dipakai untuk memilih.

Kandidat terpilih: **`poisson` dengan riwayat 4 musim** (log loss validasi
0,9263 pada n=380). Pada holdout terpisah, kandidat tersebut memperoleh log loss
1,0388 dan Brier 0,6254 pada n=380.

## Data dan split

- Sumber: `https://github.com/openfootball/football.json`, commit
  `e6744429ee395bc86f247348c6184bb08d4eb361` (2026-09-22).
- Musim yang dipakai: 2016-17, 2017-18, 2018-19, 2020-21, 2021-22, 2022-23,
  2023-24, 2024-25 (8 musim, 3.040 laga). **2019-20 dikecualikan** karena file
  upstream memiliki tanggal matchday 32-38 yang basi dan satu laga tanpa skor
  babak pertama; skor akhir lengkap tetapi tanggal yang bertentangan tidak layak
  untuk eksperimen temporal.
- Data mentah **tidak masuk repo**. File JSON disimpan di cache lokal
  `~/.cache/courtpitch-openfootball/` dan tiap file diverifikasi terhadap
  SHA-256 yang dipin sebelum dipakai (hash per musim tercatat di
  `artifacts/epl_experiment.json`).
- Split berbasis musim, bukan tanggal pilihan tangan:
  - Validasi: 2023-24, dilatih dari `n` musim terakhir yang tersedia
    **sebelum** 2023-24.
  - Holdout: 2024-25, dilatih dari `n` musim terakhir sebelum 2024-25.
  - Untuk setiap kandidat, `experiments/splits.py` menolak split bila ada laga
    evaluasi yang bocor ke latihan, jumlah laga evaluasi bukan 380, atau kickoff
    latihan tidak sepenuhnya mendahului musim evaluasi.

## Metode yang dibandingkan

| Nama | Definisi singkat |
|---|---|
| `league_frequency` | Frekuensi H/D/A seluruh liga dengan smoothing aditif (alpha=1) |
| `team_frequency` | Laju hasil kandang/tandang per tim, disusutkan ke frekuensi liga (k=5) |
| `poisson` | Kekuatan serang/bertahan Poisson independen + keuntungan kandang, penalti ridge 0,5, Adam 4.000 iterasi |
| `poisson_dc` | Sama seperti `poisson` ditambah koreksi Dixon-Coles untuk skor 0-0/1-0/0-1/1-1 |

Panjang riwayat: 1, 2, dan 4 musim → 12 kandidat (metode × riwayat).

## Protokol pemilihan

1. Latih setiap kandidat pada jendela yang ditentukan split untuk musim validasi.
2. Hitung log loss dan Brier pada 380 laga validasi 2023-24.
3. Pilih kandidat dengan **log loss validasi terendah**; seri dipecah
   deterministik oleh Brier, nama metode, lalu riwayat lebih pendek.
4. Bekukan pilihan. Baru setelah itu hitung metrik holdout 2024-25 untuk semua
   kandidat, termasuk yang kalah, agar hasil test tidak dapat disalahartikan
   sebagai hasil pemilihan.

Log loss adalah metrik pemilihan karena *strictly proper*; Brier dilaporkan
sebagai pendamping. Tidak ada pergantian metrik setelah holdout terlihat.

## Hasil validasi (kohort identik, 2023-24, n=380)

| Metode | Riwayat | Log loss | Brier |
|---|---:|---:|---:|
| league_frequency | 1 | 1,0563 | 0,6386 |
| league_frequency | 2 | 1,0538 | 0,6369 |
| league_frequency | 4 | 1,0540 | 0,6372 |
| team_frequency | 1 | 1,0205 | 0,6120 |
| team_frequency | 2 | 0,9919 | 0,5916 |
| team_frequency | 4 | 0,9746 | 0,5771 |
| poisson | 1 | 1,0053 | 0,5994 |
| poisson | 2 | 0,9575 | 0,5669 |
| **poisson** | **4** | **0,9263** | **0,5459** |
| poisson_dc | 1 | 1,0077 | 0,6003 |
| poisson_dc | 2 | 0,9591 | 0,5678 |
| poisson_dc | 4 | 0,9274 | 0,5466 |

Pemenang validasi: `poisson/h4` (0,9263), unggul tipis 0,0011 log loss atas
`poisson_dc/h4`.

## Hasil holdout terpisah (2024-25, n=380)

Tidak dipakai untuk memilih; angka ini hanya laporan.

| Metode | Riwayat | Log loss | Brier | n |
|---|---:|---:|---:|---:|
| league_frequency | 1 | 1,0832 | 0,6571 | 380 |
| league_frequency | 2 | 1,0859 | 0,6594 | 380 |
| league_frequency | 4 | 1,0797 | 0,6545 | 380 |
| team_frequency | 1 | 1,0612 | 0,6396 | 380 |
| team_frequency | 2 | 1,0438 | 0,6258 | 380 |
| team_frequency | 4 | 1,0532 | 0,6332 | 380 |
| poisson | 1 | 1,0463 | 0,6309 | 380 |
| poisson | 2 | 1,0241 | 0,6139 | 380 |
| **poisson** | **4** | **1,0388** | **0,6254** | **380** |
| poisson_dc | 1 | 1,0456 | 0,6302 | 380 |
| poisson_dc | 2 | 1,0236 | 0,6133 | 380 |
| poisson_dc | 4 | 1,0387 | 0,6251 | 380 |

Penting untuk dibaca apa adanya: kandidat terpilih **bukan** yang terbaik di
holdout. `poisson/h2` memperoleh log loss holdout 1,0241, lebih rendah 0,0147
dari kandidat terpilih, dan `poisson_dc/h2` memperoleh 1,0236. Selisih validasi
antar-kandidat teratas kecil (0,9263 vs 0,9575 untuk h2), sehingga peringkat
holdout yang berbeda adalah bukti bahwa satu musim validasi saja tidak cukup
untuk memilih panjang riwayat secara stabil. Sesuai protokol, pilihan tetap
`poisson/h4`; angka holdout di atas dilaporkan tanpa penyesuaian ulang.

## Reproduksi

Prasyarat: Python 3.11+ (dijalankan dengan CPython 3.14.9), tanpa dependensi
pihak ketiga. Cache lokal harus tersedia; `--no-download` memaksa kegagalan bila
ada musim yang hilang alih-alih mengunduh.

```bash
cd /home/vic/court-and-pitch
python3 -m experiments.run_experiment --no-download \
    --output artifacts/epl_experiment.json
python3 -m unittest tests.test_experiment_runner -v
python3 -m unittest discover -s tests -v
```

Keluaran tabel identik dengan dua tabel di atas. Hasil JSON memuat
`provenance_sha256` = `c7041a0c4277f27b68492574c647b46365551d5e509a970b61729161f4961205`
atas objek hasil (tanpa field provenance), commit sumber, hash tiap musim, versi
Python, perintah reproduksi, serta metrik validasi dan holdout per kandidat.

## Artefak

- Runner: `experiments/run_experiment.py`
- Split dan loader: `experiments/splits.py`, `experiments/epldata.py`
- Model: `experiments/models.py`
- Tes offline: `tests/test_experiment_runner.py` (11 tes; dataset sintetis,
  tanpa jaringan)
- Hasil: `artifacts/epl_experiment.json` — **di-ignore git**, berisi agregat
  metrik dan provenance, bukan data mentah
- Dokumen ini: `docs/EPL_EXPERIMENT.md`

## Batasan

- Hanya satu musim validasi (2023-24) dan satu musim holdout (2024-25), masing-
  masing 380 laga. Tidak ada interval kepercayaan; selisih 0,01-0,03 log loss
  antar-kandidat teratas berada dalam derau sampling yang belum diukur.
- 2019-20 tidak dipakai, sehingga jendela 4 musim melewati musim tersebut dan
  mencakup 2020-21, 2021-22, 2022-23 untuk validasi.
- Holdout 2024-25 dilatih dari musim-musim sebelumnya termasuk 2023-24; ini
  evaluasi expanding-window, bukan model yang dibekukan dari 2022-23.
- Tidak ada pembanding pasar taruhan pada kohort ini, jadi angka di atas tidak
  dapat dibandingkan langsung dengan benchmark odds di `docs/RESEARCH.md`
  (kohort dan n berbeda).
- Parameter model memakai nilai bawaan (ridge 0,5; 4.000 iterasi) dan tidak
  disetel pada validasi; hanya metode × panjang riwayat yang dibandingkan.
- Eksperimen ini murni pada level pertandingan/liga. **Tidak ada klaim tentang
  pemain**: tidak ada rating pemain, statistik individu, cedera, atau susunan
  tim yang dimodelkan atau disimpulkan.
