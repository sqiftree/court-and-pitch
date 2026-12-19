# M3 rotation scaffold

Status: kode dan tes saja. Semua input sintetis. Belum ada data pemain asli, belum ada evaluasi, belum ada klaim performa.

Modul: `courtpitch/nba/rotation.py`. Tes: `tests/test_nba_rotation.py`. Demo: `python3 run_nba_rotation.py`.

## Aturan yang dikunci

- Menit regulasi satu tim selalu tepat 240. Alokasi dibulatkan dengan metode sisa terbesar, urut `(-sisa, player_id)` supaya hasilnya deterministik.
- Overtime adalah proses terpisah: kolam menit sendiri (5 menit x periode x 5 pemain di lapangan), pemain dipilih dari yang masih eligible. Alokasi regulasi tidak berubah karena overtime.
- Satu pemain `confirmed_out` dapat satu pengganti, pengganti yang sudah dipakai tidak dipakai lagi untuk absen lain. Kalau tidak ada pengganti tersisa, alokasi gagal dengan `RotationConstraintError`.
- `unknown` berbeda dari `confirmed_out`: pemain `unknown` tetap dapat menit (chance 0.85), sedangkan `confirmed_out` dapat 0.
- Substitusi menukar menit dua pemain dan menjaga total tetap 240. Pemain `confirmed_out` tidak bisa jadi sisi substitusi.
- Gerbang kebocoran waktu: `published_at`, `first_seen_at`, `starter_announced_at`, dan `observed_at` untuk `actual_minutes` harus <= cutoff. Baris live tanpa timestamp terverifikasi ditolak. `actual_minutes` tanpa waktu observasi ditolak.

## Batas

- Bobot peran masih tetap (starter 32, rotation 18, bench 8). Belum diestimasi dari data.
- `starter_history` dan evaluasi walk-forward belum ada.
- Tes hanya membuktikan batas aritmetika dan gerbang waktu. Akurasi menit belum diuji.
