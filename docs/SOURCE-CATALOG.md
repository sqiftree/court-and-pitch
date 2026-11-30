# Katalog sumber dan pilot Liga Inggris

## Keputusan awal

Pakai hasil liga untuk baseline dan data aksi untuk eksperimen pemain. Jangan gabungkan dua sumber hanya berdasarkan nama tim: periksa kompetisi, musim, tanggal, identitas pemain dan irisan laga. [Pilot prediksi Opta dan analisis UEFA](WEB-PILOT.md) tetap terpisah dari data latih.

## Repo rujukan

* **openfootball/football.json**: skor untuk baseline; lisensi repo CC0-1.0.[1] Pilot menggunakan [berkas versi tetap](https://raw.githubusercontent.com/openfootball/football.json/e6744429ee395bc86f247348c6184bb08d4eb361/2023-24/en.1.json), SHA-256 `03e13eafbf78dfe00d7e89dd3bf6643986eb6e8fd86c7664aeb8c5bc0bed88d0`.
* **StatsBomb Open Data**: JSON kompetisi, pertandingan, susunan pemain dan aksi dengan ID pertandingan.[2] Kandidat untuk tembakan dan tekanan dari laga terdahulu. Cek atribusi dan ketentuan data sebelum publikasi; jangan anggap semua musim tersedia penuh.
* **socceraction**: implementasi SPADL, xT dan VAEP untuk menilai aksi pemain, kode MIT.[3] Model nilai aksi bukan prediktor hasil laga siap pakai. Fit penilai aksi hanya pada periode latih.

## Pilihan Kaggle

* **European Soccer Database**: liga utama 11 negara, musim 2008 sampai 2016, atribut FIFA, lineup dan hasil; sebagian pemain kosong.[4] Prioritas untuk eksperimen klub: mulai dari satu liga dan bandingkan pada laga yang sama. Rating bertanggal sebelum laga boleh diuji dengan jeda konservatif; tanpa bukti waktu pengumuman, jangan pakai XI aktual laga target. Izin sumber penyusun belum diaudit.
* **International Football Results**: timnas putra sejak 1872, hasil dan pencetak gol, CC0. Skor dapat mencakup extra time tetapi tidak mencakup adu penalti.[5] Pisahkan dari model klub dan jangan pakai sebagai label 90 menit tanpa verifikasi durasi.
* **NBA Games Data**: `games.csv` untuk laga dan `games_details.csv` untuk statistik pemain per laga.[6] Kandidat jalur NBA: estimasi menit dari penampilan sebelumnya, bukan menit aktual laga target. Periksa cakupan musim, menit kosong dan hak penggunaan sebelum impor.

## Hasil pilot yang dihitung

EPL 2023/24: 380 laga; urutan hasil kandang/seri/tandang = 175/82/123. Untuk mereplikasi, urutkan berdasarkan tanggal dan mulai hitungan H/D/A dari (1,1,1). Setiap laga memakai probabilitas hitungan dibagi total; baru tambahkan seluruh hasil tanggal itu setelah semua laga tanggal tersebut dinilai. Rata-rata −ln(p hasil aktual) = **1.0667**, dibanding **1.0986** untuk peluang rata. Lebih kecil lebih baik. Ini replay retrospektif satu musim, bukan prediksi beku atau bukti fitur pemain. Belum mengimpor Kaggle atau menyalin data mentah ke repo.

## Sources

[1] https://github.com/openfootball/football.json
[2] https://github.com/hudl/open-data
[3] https://github.com/ML-KULeuven/socceraction
[4] https://www.kaggle.com/datasets/hugomathien/soccer
[5] https://www.kaggle.com/datasets/martj42/international-football-results-from-1872-to-2017
[6] https://www.kaggle.com/datasets/nathanlauga/nba-games
