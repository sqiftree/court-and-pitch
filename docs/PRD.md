# PRD: Court and Pitch

Versi 0.1. Dokumen ini menentukan perilaku target; modul hanya dianggap tersedia jika punya perintah reproduksi dan tes. Produk untuk penonton dan kontributor riset, bukan eksekutor taruhan. Sasaran pertama: pengguna bisa menelusuri satu probabilitas dari laporan sampai input yang tersedia saat prediksi, dan mengulang evaluasinya tanpa koneksi jaringan.

## Alur pengguna dan batas keputusan

Sebelum laga, pilih pertandingan, target, horizon, dan model. Baca distribusi lengkap, status pemain, sumber terakhir, dan alasan model abstain bila ada. Sesudah laga, lihat hasil, skor tiap model dan selisih dengan baseline pada kelompok pertandingan yang sama. Tanya asisten tentang alasan atau paper: jawaban harus menautkan ID prediksi, data atau referensi. Asisten tidak boleh mengisi probabilitas, kutipan, status cedera, atau hasil yang tidak ditemukan. Tidak ada transaksi, akun sportsbook, atau prediksi live di v1.

## Kontrak data dan waktu

Gunakan UTC dengan zona eksplisit, ID internal stabil dan tabel pemetaan ID penyedia. Nama bukan primary key. Pisahkan waktu kejadian, waktu sumber mempublikasikan, dan waktu sistem pertama mengobservasi versi. Snapshot live hanya boleh memakai versi dengan published_at (jika diketahui) dan first_seen_at tidak melewati cutoff. Waktu publikasi yang tidak diketahui tidak boleh ditebak mundur. Untuk replay arsip, gunakan bukti waktu ketersediaan historis; tanpa itu tandai retrospective/unverified, bukan performa live. Dilarang mengubah baris lama untuk koreksi sumber.

- `fixture`: id, sport, competition, season, home/away, scheduled_start, versi jadwal, status. Jadwal berubah setelah prediksi: simpan revisi, jangan menggeser cutoff lama. Laga batal tidak menjadi kekalahan model.
- `observation`: source_id, source_record_id, revision, subject_id, nilai, unit, event_time, published_at, first_seen_at, license_ref, checksum. Duplikat identik = no-op; nilai berbeda dengan identitas versi sama = karantina.
- `snapshot`: hash atas versi observasi terurut, cutoff dan konfigurasi. `run`: id, git revision, model/config version, seed, training cutoff, dataset hash. Model hanya belajar label yang sudah tersedia sebelum batas latih.
- `prediction`: id, fixture_revision, target_version, cutoff, snapshot_hash, run_id, mode (live/replay/synthetic), horizon, ordered_labels, probabilities atau abstain_reason. Gunakan unique key semantik agar retry tidak mencatat dua prediksi. Tolak NaN, inf, nilai di luar [0,1], label hilang/ganda, dan selisih jumlah probabilitas dari 1 > 1e-9. Jangan membulatkan angka untuk perhitungan.
- `settlement`: prediction_id, result_revision, observed_at, status dan label aktual. Alur: scheduled → predicted/abstained → settled/void; koreksi menambah revisi dengan supersedes, tidak menimpa settlement. Publikasikan versi laporan yang dipakai. Penyimpanan awal: SQLite dengan transaksi dan unique constraints, bukan layanan terpisah.

## Logika olahraga dan eksperimen pemain

Football 1X2 = home/draw/away setelah waktu normal plus injury time, tanpa extra time/penalti. NBA winner = home/away termasuk overtime. Total gol, poin, corner memakai target, satuan, interval dan aturan settlement sendiri. ID target yang berbeda tidak boleh digabung untuk satu skor. Untuk prediksi independen dari jadwal publikasi lineup, pilih horizon tetap, misalnya T-24h dan T-15m; laporkan masing-masing. Jika pipeline terlambat, jangan backdate prediksi.

Baseline liga memakai frekuensi kelas berprior positif. Berikutnya bandingkan model gol dengan kekuatan serang/bertahan dan efek kandang, lalu varian dengan pemain. Dari distribusi skor, jumlahkan semua pasangan skor di wilayah menang/seri/kalah; untuk grid terbatas tetapkan batas massa ekor, uji error, jangan membuang ekor diam-diam. Tim promosi dan pemain baru kembali ke prior liga/posisi, bukan diberi kekuatan nol.

Pemain: modelkan status (confirmed out, uncertain, available, unknown), peluang bermain, menit bersyarat, peran dan calon pengganti. Estimasi dari laga sebelumnya; jangan memasukkan menit aktual atau starting XI yang diumumkan sesudah cutoff. Untuk skenario lineup yang saling eksklusif, P(hasil)=Σ P(skenario) P(hasil|skenario). Bedakan missing dan confirmed out. NBA: rotasi regulasi harus mengalokasikan total 240 menit per tim; overtime adalah proses terpisah. Jangan mengalokasikan menit yang sama dua kali ketika dua starter absen. Untuk football, modelkan pergantian dan kartu merah sesuai definisi target, atau dokumentasikan jika tidak dimodelkan.

Uji ablation pada cohort dan horizon identik: tim saja → tim + availability → tim + peran/pengganti. Laporkan coverage seluruh fixtures serta hasil paired pada irisan prediksi; abstain tidak boleh menyembunyikan pertandingan sulit. Jika performa tidak naik, simpan temuan dan jangan mengganti default. NBA dimulai dengan baseline winner dan jurnal rotasi; jangan menyalin distribusi gol sepak bola ke poin basket.

## Evaluasi dan simulator

Split walk-forward menurut waktu; pilih parameter dan fit kalibrasi hanya di masa lalu, kunci sebelum final holdout. Laga serentak diprediksi sebagai batch sebelum update hasil. Log loss = rata-rata -ln(p_label aktual); bila p=0 laporkan tak hingga atau kebijakan smoothing praregistrasi, bukan koreksi setelah hasil. Brier multikelas = rata-rata jumlah kuadrat selisih probabilitas dan one-hot, tanpa membagi jumlah kelas. Tambahkan reliability plot per kelas dengan jumlah contoh per bin; bin kosong bukan angka nol. Untuk perbandingan paired, laporkan beda mean, ukuran sampel, rentang waktu dan interval bootstrap per blok pekan; tanpa dukungan sampel jangan simpulkan superioritas. Pisahkan synthetic, replay dan live di semua laporan.

Parlay edukasi: tiket menang hanya jika semua leg aktif benar. Marginal bukan probabilitas tiket. Perkalian hanya di mode independen eksplisit. Untuk laga yang sama gunakan simulasi bersama dari satu hasil laga per draw; tanpa model dependensi tampilkan “tidak terestimasi” atau bounds [max(0, Σp−(n−1)), min(p)]. Validasi identitas pertandingan, duplikat, kontradiksi dan implikasi logis. Aturan sandbox: leg void dikeluarkan saat settlement; semua void = tiket void. Simpan aturan versi dan probabilitas asli, jangan hitung ulang peluang awal sebagai hasil prediksi baru. Tes: home win AND home scores = home win; home win AND away win = 0. Tidak ada staking atau janji profit.

## Urutan implementasi dan gerbang penerimaan

|Tahap|Keluaran agent|Syarat selesai|
|---|---|---|
|M0 offline|CLI baseline + fixture sintetis + skor|Perhitungan tangan cocok; ubah hasil masa depan tidak mengubah distribusi lama; tidak perlu token|
|M1 provenance|Adapter satu liga berizin, skema di atas, import idempotent, tracker SQLite|Replay dua kali menghasilkan ID/angka sama; rollback saat crash; revisi tidak menghapus histori; laga ditunda dan batas zona waktu dites|
|M2 football|Model gol dan ablation pemain, evaluasi walk-forward|Snapshot prapertandingan dapat diaudit; negative control dengan fitur pascalaga ditolak; laporan coverage + baseline di holdout|
|M3 NBA|Winner, rotasi, laporan sebelum/sesudah laga|Status unknown berbeda dari out; menit valid; overtime dan pergantian tim dites|
|M4 parlay|Simulator sintetis, model dependen opsional|Uji implikasi, kontradiksi, void, dan bounds; tanpa dependensi yang diketahui tidak ada angka joint palsu|
|M5 riset + otomasi|Asisten read-only dan job ingest → snapshot → predict → settle → report|Sumber bisa diklik; tanpa bukti abstain; retry dengan backoff terbatas; kegagalan satu sumber tidak menerbitkan snapshot seolah lengkap; mute/disable job tersedia|

## Instruksi untuk agent dan komunitas

Satu PR per milestone atau potongan vertikal yang lebih kecil. Nyatakan requirement, paper/dataset beserta izin, asumsi, kasus yang membatalkan klaim, perintah offline dan hasil tes. Tulis tes gagal dahulu untuk logika baru. Sertakan fixture normal, batas, missing dan adversarial (mis. timestamp terlambat); PR model wajib menyertakan kartu model dengan fitur, batas waktu, cohort, performa dan kegagalan. Raw data pihak ketiga tidak masuk Git. CI tidak memakai kredensial untuk tes. Jangan otomatis mengganti default ketika satu fold menang. Jika data berlisensi atau histori waktu tidak tersedia, blokir milestone terkait dan lanjutkan hanya dengan fixture berlabel sintetis. UI dan chatbot tidak boleh mendahului ledger yang bisa diaudit.
