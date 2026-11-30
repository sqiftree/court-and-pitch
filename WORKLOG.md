# Worklog

- Inisialisasi oleh Mes: membuat repo privat dan mendokumentasikan usulan eksperimen pemain. Belum mengimpor data atau menjalankan backtest.
- Membuka repo untuk komunitas, menambahkan lisensi MIT, panduan kontribusi dan PRD implementasi serta evaluasi.
- Mes: menambahkan katalog GitHub dan Kaggle serta menguji baseline frekuensi pada EPL 2023/24 tanpa mengunggah data mentah.
- Mes: menyiapkan PR M0 untuk review, dengan CLI offline, fixture sintetis, kartu model dan CI.

## Checkpoint untuk sesi baru

M0 sudah masuk `main` lewat PR #1. Pekerjaan berikutnya dimulai di `feat/upcoming-training`. Cek `git status -sb` dan PR terbaru dulu; jangan hapus file untracked atau ulang eksperimen yang hasilnya sudah bisa diverifikasi.

- Jalur agent: CLI JSON untuk laga mendatang tanpa skor. Gunakan hanya hasil yang sudah diketahui saat prediksi dibuat; simpan prediksi sebelum kickoff di SQLite. Lihat `docs/FORECAST.md` dan `tests/test_forecast.py`.
- Jalur eksperimen: cek `experiments/`, bandingkan metode dan panjang riwayat 1/2/4 musim pada laga validasi yang sama. Pilih lewat log loss validasi, lalu laporkan log loss, Brier, dan jumlah laga musim uji terpisah. Jangan simpulkan efek pemain tanpa perbandingan tim saja vs tim+pemain.
- Mes: CLI JSON dan penyimpanan SQLite selesai diuji, termasuk batas kickoff dan replay sintetis. Eksperimen 12 kandidat selesai; Poisson 4 musim terpilih di validasi 2023/24. Pada 380 laga uji 2024/25: log loss 1,038779 dan Brier 0,625362. Hasil lengkap dan cara reproduksi ada di `docs/EPL_EXPERIMENT.md`.
- Checkpoint: 86 tes lokal lulus. Pembekuan tepat saat kickoff ditolak untuk data nyata dan ditandai replay untuk data sintetis. Waktu diambil setelah SQLite mendapat kunci tulis. Berikutnya review branch `feat/upcoming-training` sebelum merge. Model eksperimen belum menggantikan baseline CLI; efek pemain belum diuji.
