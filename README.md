# Court and Pitch

Lab open source untuk belajar membaca pertandingan lewat data. Sepak bola jadi fokus pertama; NBA jadi ruang untuk mengenal pemain, rotasi, dan jalannya laga. Mulai dari [PRD untuk agent](docs/PRD.md) untuk kontrak logika dan urutan build. Baca [panduan kontribusi](CONTRIBUTING.md) sebelum menambahkan data. Belum ada prediksi pertandingan nyata.

## Eksperimen pertama

Apakah informasi pemain memperbaiki probabilitas menang, seri, atau kalah dibanding model yang hanya mengenal tim?

1. Pilih satu liga dan bandingkan frekuensi hasil historis, rating tim, lalu model dengan informasi pemain pada pertandingan uji yang sama.
2. Catat sumber dan waktu publikasi kabar pemain. Bedakan absen terkonfirmasi, diragukan, dan belum diketahui. Jangan pakai susunan resmi untuk prediksi yang dibuat sebelum pengumuman.
3. Untuk tiap pemain yang absen, catat peran, perkiraan menit dan kandidat pengganti. Menit aktual laga itu bukan masukan sebelum pertandingan.
4. Uji berurutan menurut waktu. Bandingkan log loss dan kalibrasi, bukan hanya jumlah tebakan benar. Simpan prediksi asli, waktu, versi model, dan hasil akhir secara terpisah.

## Jalur NBA

Buat catatan sebelum laga: siapa tersedia, bagaimana perkiraan rotasinya, siapa mengambil lebih banyak penguasaan bola jika starter absen? Setelah laga, bandingkan dugaan dengan menit serta peran aktual. Ini membantu memahami pertandingan bahkan ketika prediksi hasil tidak berubah.

## Pengembangan

- Kaitkan tiap eksperimen dengan paper, asumsi, data yang diperlukan, dan hasil replikasi sendiri.
- Bandingkan model per target. Hasil laga, gol, dan corner bukan satu target yang sama.
- Simulator parlay untuk mempelajari probabilitas gabungan dan ketergantungan antarleg, tanpa transaksi.
