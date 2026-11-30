# Landasan Riset

Sintesis literatur untuk implementasi Court and Pitch. Dokumen ini menjelaskan bukti yang sudah terbit, asumsi yang dipinjam, batas yang harus diakui, dan pemetaan ke komponen serta tes di repositori. Dokumen ini tidak memuat prediksi dan tidak menggantikan `docs/PRD.md`; kontrak data dan gerbang milestone tetap di PRD.

Cara membaca: angka `[n]` menunjuk sumber di bagian **Sources**. Angka statistik yang dikutip adalah angka yang dilaporkan penulis pada data mereka, bukan hasil replikasi kita. Klaim yang belum punya sumber ditandai `[unverified]`, dan klaim yang tidak diuji di repositori ini tidak boleh dipresentasikan sebagai temuan kita.

## 0. Ringkasan yang mengubah keputusan build

1. Pasar taruhan adalah pembanding terkuat, bukan sekadar baseline tambahan. Pada 15.181 pertandingan liga Inggris, model Elo mencapai log loss 1,4995 sedangkan odds pasar terbaik 1,4910, dan selisih itu signifikan.[3] Setiap klaim "model kami bagus" harus dinyatakan relatif terhadap angka pasar pada cohort yang sama.
2. Informasi pemain bukan pengganti rating tim. Rating tim dan rating pemain memberi kualitas prediksi yang kira-kira setara, tetapi model dengan keduanya sebagai kovariat secara signifikan lebih baik daripada model dengan salah satu saja.[12] Karena itu eksperimen wajib punya empat lengan: tim, pemain, tim+pemain, dan baseline frekuensi.
3. Rating plus-minus pemain tidak boleh dipakai mentah sebagai fitur individual. RPM berkorelasi dengan kualitas rekan setim dan tidak mengontrol efek komplementer, sehingga penulisnya menyimpulkan RPM tidak cocok untuk prediksi out-of-sample.[18]
4. Dependensi skor ada, kecil tetapi nyata. Model Poisson independen cukup akurat, dan model bivariat dengan korelasi 0,2 lebih baik.[1] Struktur dependensi yang dipakai industri (Dixon–Coles) tetap menjadi rujukan, tetapi asumsinya tidak selalu berdasar dan alternatif berbasis distribusi kondisional memberi perbaikan praktis.[5]
5. Leg parlay dalam satu laga tidak independen. Pada football kampus AS, tim favorit yang menutup spread lebih mungkin melewati total, dan sportsbook membatasi same-game parlay justru karena korelasi ini.[31] Mengalikan probabilitas marginal adalah asumsi yang harus dinyatakan eksplisit, bukan default.
6. Metrik utama tetap log loss, tetapi keputusan tidak boleh hanya dari satu skor. Log loss bersifat strictly proper,[25] sedangkan RPS yang populer untuk 1X2 justru dikritik karena sifat non-lokal dan sensitif jarak tidak menambah nilai, dan kalah dari ignorance score pada simulasi.[27] RPS dipakai sebagai diagnostik ordinal, bukan sebagai dasar pemilihan model.

## 1. Pertanyaan yang diuji dan target yang dipisahkan

Eksperimen pertama adalah pertanyaan prediktif-operasional: apakah informasi pemain memperbaiki probabilitas menang/seri/kalah dibanding model yang hanya mengenal tim, pada horizon dan cohort yang sama. Literatur memberi tiga hal untuk menjawabnya: bentuk model skor, cara mengukur rating pemain, dan bukti bahwa informasi ketersediaan pemain berhubungan dengan performa tim. Sebagian besar bukti tentang kualitas forecast olahraga justru berasal dari uji efisiensi pasar taruhan karena jumlah observasinya besar; tinjauan Stekler dkk. mencatat bahwa karakteristik forecast itu sendiri jarang menjadi fokus penelitian.[9]

Literatur juga memaksa pemisahan target. Model gol, hasil 1X2, dan corner adalah tiga objek berbeda; 1X2 diturunkan dari distribusi skor bersama, sedangkan corner tidak punya model rujukan yang mapan di literatur yang diperiksa `[unverified]`. Untuk NBA, unit analisisnya possession dan lineup, bukan gol, sehingga model sepak bola tidak boleh disalin ke poin basket.[15]

## 2. Sepak bola: dari skor ke probabilitas

### 2.1 Model skor dan dependensi di dalam satu laga

Maher (1982) memodelkan gol kandang dan tandang sebagai Poisson dengan parameter kekuatan serang dan bertahan per tim plus efek kandang. Uji goodness-of-fit menunjukkan Poisson independen cukup akurat, tetapi model bivariat Poisson dengan korelasi 0,2 memberi perbaikan.[1] Artinya asumsi independensi skor adalah penyederhanaan yang punya biaya, bukan kebenaran struktural.

Dixon dan Coles (1997) menambahkan peluruhan waktu dan koreksi untuk skor rendah, lalu memakainya untuk mengeksploitasi ketidakefisienan pasar 1995–96.[2] Model ini menjadi rujukan industri, tetapi Petretta dkk. (2024) menunjukkan bahwa asumsi dependensi yang rutin dipakai tidak selalu punya dasar yang kuat; mereka mengusulkan spesifikasi marginal dan kondisional yang lebih fleksibel, memvalidasinya pada lima liga Eropa, dan melaporkan keuntungan praktis pada beberapa skenario taruhan.[5]

Implikasi build: model gol harus menghasilkan distribusi bersama skor, bukan dua marginal independen yang dikalikan. Probabilitas 1X2 dihitung dengan menjumlahkan sel grid yang termasuk menang/seri/kalah, dengan batas massa ekor yang dilaporkan, sesuai PRD. Dependensi di dalam laga juga berarti probabilitas "home win" dan "over 2.5" tidak boleh dikalikan saat membentuk parlay satu laga.

### 2.2 Rating tim: Elo, pasar, dan batas atas

Hvattum dan Arntzen (2010) memakai selisih Elo dalam regresi ordered logit pada 15.181 pertandingan. Model Elo lebih baik daripada model gol (GOD) dan frekuensi, tetapi masih kalah dari odds pasar: log loss 1,4995 versus 1,4910 untuk odds maksimum dan 1,4917 untuk rata-rata odds; Brier 0,6256 versus 0,6217.[3] Mereka juga mencatat bahwa loss function lebih mampu membedakan metode daripada ukuran ekonomi seperti return taruhan.[3]

Implikasi build: odds pasar, bila tersedia dan tersimpan dengan timestamp, adalah pembanding wajib pada tabel evaluasi. Namun pasar juga tidak efisien sempurna: pasar fixed-odds Inggris menunjukkan favourite–longshot bias pada hasil maupun skor,[7] dan pasar 1X2 Eropa masih menunjukkan pola bias yang sama sementara pasar Asian handicap dapat menghasilkan prediksi efisien dengan metodologi pemetaan yang baru.[8] Pasar karena itu dipakai sebagai benchmark, bukan oracle.

Pada 2017 Soccer Prediction Challenge, entri dengan performa terbaik adalah k-NN sederhana yang dibangun di atas fitur rating (RPS rata-rata 0,2054); penulis menyimpulkan kunci sukses terletak pada seberapa baik pengetahuan domain dimasukkan ke fitur, bukan pada kompleksitas algoritma.[4] Ini alasan tambahan untuk menginvestasikan usaha pada fitur ketersediaan dan peran pemain sebelum menambah kapasitas model.

### 2.3 Informasi pemain: rating, lineup, dan ketersediaan

Arntzen dan Hvattum (2021) membandingkan rating tim Elo dengan rating pemain berbasis plus-minus. Rating pemain dihitung dari starting line-up, lalu dipakai sebagai kovariat selisih rata-rata rating pemain. Hasilnya: tidak ada perbedaan signifikan antara model ordered logit dan model competing risk untuk prediksi pra-laga; rating tim dan rating pemain kira-kira setara; gabungan keduanya signifikan lebih baik.[12] Ini adalah hasil paling langsung untuk eksperimen pertama repo ini, dan sekaligus peringatan: efek informasi pemain muncul saat digabung, bukan saat menggantikan rating tim.

Hvattum (2020) mengembangkan plus-minus sepak bola yang dipecah menjadi kontribusi ofensif dan defensif, sehingga rating pemain tidak hanya mencerminkan hasil tim secara agregat.[11] Untuk build, ini berarti rating pemain sebaiknya punya komponen terpisah (ofensif/defensif atau peran), bukan satu skalar global.

Hägglund dkk. (2013) mengikuti 24 tim profesional di sembilan negara selama 11 musim (155 team-season) dan mencatat 7.792 cedera dalam 1.026.104 jam eksposur. Beban cedera yang lebih rendah dan ketersediaan pemain yang lebih tinggi berhubungan dengan peringkat liga dan poin per laga yang lebih baik; ketersediaan rata-rata adalah 86%.[10] Bukti ini level musim, bukan level laga, sehingga tidak otomatis berarti "pemain X absen menurunkan peluang menang besok". Ia justru memvalidasi arah fitur ketersediaan dan memberi angka dasar untuk prior.

Wunderlich dkk. (2021) menganalisis lebih dari 40.000 laga sebelum dan selama pandemi, termasuk lebih dari 1.000 laga profesional tanpa penonton. Bias wasit akibat kerumunan menghilang, dominasi kandang menurun, tetapi keuntungan kandang hanya turun tidak signifikan.[6] Artinya efek kandang bukan semata-mata penonton dan tidak boleh dimodelkan sebagai konstanta abadi; ia harus punya parameter waktu atau kompetisi.

### 2.4 Valuasi pemain: nilai pasar bukan ketersediaan

Tunaru dkk. (2005) memodelkan nilai pemain sebagai contingent claim atas indeks performa, dengan cedera sebagai proses lompatan Poisson, dan menunjukkan nilai bergantung pada klub karena omzet klub dan total poin performa tim.[13] Herm dkk. (2014) menunjukkan bahwa valuasi pasar komunitas online merupakan prediktor kuat harga transfer aktual, dan dapat dijelaskan oleh dua blok determinan: bakat langsung dan penilaian sumber eksternal.[14]

Implikasi build: nilai pasar berguna sebagai prior kualitas ketika menit pemain langka, tetapi bukan fitur ketersediaan dan bukan variabel eksogen. Nilai pemain berubah karena klub, kontrak, dan perhatian publik; memasukkannya tanpa timestamp dan tanpa normalisasi klub akan membocorkan informasi masa depan.

## 3. NBA: possession, lineup, dan nilai pemain

Kubatko dkk. (2007) merumuskan dasar analisis basket: possession sebagai unit, efisiensi ofensif/defensif per 100 possession, pace adjustment, Four Factors, dan plus-minus.[15] Untuk build, ini menetapkan satuan: model NBA memprediksi winner dan distribusi poin dengan unit possession, bukan memakai parameter gol.

Deshpande dan Jensen (2016) mengevaluasi dampak pemain melalui win probability, dengan regresi Bayesian yang mengontrol pemain lain di lapangan; pendekatan ini membedakan performa saat laga masih terbuka dari sampah waktu.[16] Grassetti dkk. (2021) memperluas adjusted plus-minus ke level lineup dengan regularisasi Bayesian, menggabungkan beberapa statistik box score, dan menunjukkan estimasi efek sinergis lineup pada 240 laga Euroleague.[17] Implikasi: rotasi NBA harus dimodelkan sebagai alokasi menit dan lineup, bukan penjumlahan menit pemain independen; total 240 menit per tim adalah constraint, dan dua starter absen tidak boleh mendapat pengganti yang sama dua kali.[17]

Ghimire dkk. (2020) menguji validitas RPM dan menemukan korelasi kuat dengan kualitas rekan setim serta ketidakmampuan mengontrol komplementaritas; kesimpulan eksplisit mereka adalah RPM tidak cocok untuk prediksi out-of-sample.[18] Hoffer dan Pincin (2020) memakai point spread individual dari sportsbook Las Vegas sebagai estimasi marginal product dan menemukan hasilnya sejalan dengan PER, win shares, dan VORP.[19] Keduanya menandai batas: metrik nilai pemain adalah ringkasan retrospektif atau harga pasar, bukan input kausal yang bersih untuk prediksi laga berikutnya.

Yeh dkk. (2022) mengembangkan calibration surface untuk forecast win probability yang diperbarui terus-menerus, dan menerapkannya pada ESPN. Forecast ESPN terkalibrasi baik dan lebih baik dari model naif, tetapi tidak signifikan lebih baik dari regresi logistik sederhana yang hanya memakai kekuatan relatif tim dan selisih skor berjalan.[20] Untuk NBA, ini menyarankan baseline in-game yang sederhana dan terkalibrasi sebelum menambah fitur.

Sarlis dan Tjortjis (2024) melaporkan performa puncak pemain NBA pada usia 27–29 dan gaji tertinggi pada 29–34, serta cedera muskuloskeletal sebagai sekitar setengah biaya kesehatan.[21] Angka ini dipakai sebagai prior kurva usia untuk menit dan nilai, bukan sebagai fitur level laga.

## 4. Scoring dan kalibrasi

Brier (1950) memperkenalkan skor kuadratik untuk forecast probabilistik,[22] dan Murphy (1973) memecahnya menjadi uncertainty, reliability, dan resolution.[23] Dekomposisi ini penting secara operasional: model bisa menang Brier karena resolution (berani membedakan laga) sambil tetap miscalibrated, dan reliability plot per kelas menampilkan masalah itu langsung.

Dawid (1982) mendefinisikan kalibrasi: di antara kejadian yang diberi probabilitas 30%, proporsi jangka panjang yang terjadi adalah 30%.[24] Gneiting dan Raftery (2007) merumuskan propriety: skor proper memaksa forecaster jujur, dan strictly proper memberi optimum unik; log score dan Brier termasuk di dalamnya, begitu pula CRPS untuk forecast distribusi.[25]

Untuk target ordinal 1X2, Constantinou dan Fenton (2012) berargumen bahwa RPS adalah skor yang tepat karena menghormati urutan hasil,[26] tetapi Wheatcroft (2021) membantah nilai non-lokalitas dan sensitivitas jarak: pada dua simulasi, ignorance score (log loss) mengalahkan RPS dan Brier.[27] Perbedaan ini tidak diselesaikan oleh data kita; karena itu PRD menetapkan log loss sebagai metrik utama, Brier multikelas sebagai pendamping, dan RPS hanya dilaporkan sebagai diagnostik ordinal. Pemilihan model tidak boleh berganti metrik setelah hasil holdout terlihat.

Kalibrasi perlu diperlakukan sebagai model tersendiri. Kull dkk. (2017) menunjukkan kalibrasi logistik bisa membuat classifier yang sudah terkalibrasi menjadi lebih buruk, dan mengusulkan beta calibration yang memuat fungsi identitas serta lebih unggul pada berbagai classifier.[28] Untuk build: fitting kalibrasi hanya pada data masa lalu di dalam walk-forward, disimpan sebagai versi model, dan dilaporkan slope/intercept-nya. Untuk leg biner (over/under, handicap), beta calibration adalah default; isotonic hanya bila jumlah sampel per bin cukup.

## 5. Dependensi dan parlay

### 5.1 Di dalam satu laga

Dependensi skor sudah muncul di model dasar: korelasi 0,2 pada Poisson bivariat Maher,[1] koreksi skor rendah Dixon–Coles,[2] dan spesifikasi kondisional Petretta dkk.[5] Ini berarti probabilitas gabungan "hasil laga" dan "total gol" harus dihitung dari distribusi bersama yang sama, bukan dari dua model terpisah yang dikalikan.

### 5.2 Antar-leg dalam satu laga

Davis dkk. (2018) mendokumentasikan correlated parlay pada football kampus: ketika favorit menutup spread, laga lebih mungkin melewati total; sportsbook membatasi same-game parlay untuk mencegah eksploitasi, dan penulis menilai pembatasan itu terlalu konservatif secara komersial.[31] Bukti ini cukup untuk menolak asumsi independensi default pada parlay satu laga, meskipun arah dan besarnya korelasi bergantung olahraga dan pasangan pasar.

### 5.3 Antar-laga dalam satu tiket

Untuk leg dari laga berbeda, tidak ada sumber yang kami temukan yang mengukur dependensi residual setelah kondisi tim, wasit, dan jadwal diperhitungkan `[unverified]`. Karena itu simulator harus membedakan tiga mode: independen eksplisit, dependen dengan model bersama, dan tidak terestimasi. Untuk mode terakhir, tampilkan bounds Fréchet, bukan angka joint palsu.

### 5.4 Bahasa matematis untuk dependensi

Copula memisahkan marginal dari struktur dependensi: fungsi yang menyatukan distribusi multivariat ke marginal satu dimensinya.[29] Untuk variabel biner, kelas distribusi bersama jauh lebih kaya daripada korelasi linear, dan struktur dependensi multivariate Bernoulli punya karakterisasi tersendiri.[30] Ini alasan teknis mengapa "korelasi 0,3" saja tidak cukup untuk mendeskripsikan parlay yang terdiri dari beberapa pasar biner; simulator perlu menyimpan matriks probabilitas bersama atau model generatif, bukan satu angka korelasi.[30]

Batas Fréchet yang dipakai PRD, `[max(0, Σp − (n−1)), min(p)]`, hanya memakai marginal. Batas itu valid tetapi lebar; ia berguna untuk menyatakan "kami tidak tahu", bukan untuk mengestimasi harga tiket.

### 5.5 Mengapa ini pelajaran, bukan strategi taruhan

Kelly (1956) menunjukkan pertumbuhan kapital optimal ketika peluang diketahui dan odds fair, dan generalisasinya untuk odds arbitrer.[32] Repo ini tidak melakukan staking. Kelly dipakai hanya untuk menjelaskan dua hal: edge yang tampak besar bisa hilang karena variansi, dan perkalian marginal memberi edge yang salah tanda ketika leg berkorelasi — korelasi positif membuat probabilitas joint sebenarnya lebih tinggi daripada hasil kali, korelasi negatif membuatnya lebih rendah.

## 6. Asumsi dan batas

| Asumsi | Dasar | Yang membatalkan | Mitigasi di build |
|---|---|---|---|
| Skor kandang/tandang independen | Poisson independen "cukup akurat"[1] | Korelasi skor nyata; model bivariat lebih baik[1] | Distribusi bersama + koreksi skor rendah; uji residual dependensi |
| Rating tim stasioner dalam satu musim | Elo sebagai ringkasan hasil[3] | Promosi/degradasi, perubahan pelatih, jendela transfer | Peluruhan waktu, prior liga untuk tim promosi |
| Rating pemain mengukur kualitas individual | Plus-minus membagi kredit tim[11] | Kontaminasi kualitas rekan; komplementaritas[18] | Rating level lineup, regularisasi, uji out-of-sample |
| Ketersediaan pemain level musim berlaku level laga | Asosiasi beban cedera–peringkat[10] | Efek laga jauh lebih kecil dari efek musim | Fitur status per laga; kalibrasi ulang; jangan klaim kausal |
| Keuntungan kandang stabil | Home advantage tetap ada tanpa penonton[6] | Perubahan format, kompetisi, pandemi | Parameter per kompetisi/waktu; uji drift |
| Pasar adalah benchmark yang mendekati benar | Pasar mengalahkan model Elo[3] | Bias favourite–longshot[7][8] | Bandingkan pada cohort sama; jangan pakai odds sebagai label |
| Kalibrasi model berlaku di horizon lain | Kalibrasi bergantung skor dan data[28] | Distribusi skor berubah antar horizon | Fit kalibrasi per horizon dan per liga; simpan versi |
| Leg parlay independen | Tidak ada dasar default | Korelasi spread–total terbukti[31] | Mode eksplisit; bounds bila tidak terestimasi |

Batas tambahan yang harus ditulis di laporan eksperimen:

- Semua bukti performa berasal dari liga Eropa atau NBA; tidak ada jaminan transfer ke liga Indonesia atau kompetisi dengan data lebih tipis `[unverified]`.
- Hägglund dkk. mengukur asosiasi, bukan efek kausal; tim dengan cedera banyak juga mungkin tim dengan kedalaman skuad buruk.[10]
- Dixon–Coles melaporkan return positif pada 1995–96, bukan bukti bahwa strategi itu masih profitable hari ini; repo ini tidak boleh mengklaim profit.[2]
- Tidak ada sumber yang kami periksa untuk target corner; model corner harus diperlakukan sebagai eksplorasi tanpa klaim literatur `[unverified]`.

## 7. Peta build dan tes

Tabel ini menghubungkan klaim literatur ke komponen yang sudah ada (`courtpitch/`) atau yang direncanakan, serta tes yang harus gagal lebih dulu.

| Komponen | Klaim yang diuji | Implementasi | Tes | Kriteria lulus |
|---|---|---|---|---|
| `courtpitch/evaluate.py` | Log loss strictly proper; Brier = jumlah kuadrat multikelas[25][22] | `log_loss`, `brier` sudah ada; tambah `rps` dan `reliability_table` | `tests/test_evaluate.py` (ada) + `test_rps_matches_hand_computed`, `test_reliability_bins_report_counts` | Nilai cocok dengan hitung tangan; bin kosong tidak dilaporkan sebagai 0 |
| `courtpitch/baseline.py` | Baseline frekuensi berprior; laga serentak tidak saling melihat | Sudah ada, walk-forward per kickoff | `tests/test_baseline.py` (ada) | Mengubah hasil masa depan tidak mengubah distribusi lama |
| Model gol + 1X2 | Poisson dengan serangan/pertahanan + kandang; dependensi skor[1][2][5] | `courtpitch/models/poisson.py` (baru): parameter tim, koreksi skor rendah, grid skor dengan batas ekor | `test_grid_mass_within_tolerance`, `test_low_score_correction_changes_only_low_scores` | Massa grid ≥ 1−ε; 1X2 = jumlah sel; tidak ada massa dibuang diam-diam |
| Ablation pemain | Tim vs pemain vs gabungan[12] | Tiga tahap PRD (tim → +ketersediaan → +peran) ditambah lengan "pemain saja"; cohort/horizon identik | `test_ablation_uses_identical_fixtures`, `test_player_features_respect_cutoff` | Perbedaan dilaporkan dengan CI bootstrap per blok pekan; fitur pascalaga ditolak |
| Provenance pemain | Status harus tersedia sebelum cutoff; lineup resmi tidak boleh bocor | `observation` + `snapshot` di PRD; adapter liga | `test_late_observation_excluded`, `test_replay_twice_same_ids` | Replay identik; snapshot tidak lengkap tidak diterbitkan |
| Baseline NBA | Possession, efisiensi, 240 menit, overtime[15][16][17] | `courtpitch/nba/rotation.py`: alokasi menit dengan constraint, lineup-level ridge/Bayesian | `test_minutes_sum_to_240`, `test_overtime_is_separate_process`, `test_two_absences_do_not_double_allocate` | Constraint valid; status unknown ≠ out |
| Kalibrasi | Beta calibration lebih aman dari logistik[28]; kalibrasi diukur per bin[24][23] | `courtpitch/calibration.py`: fit pada train fold, transform pada test fold | `test_calibration_fit_only_on_past`, `test_beta_recovers_identity_on_calibrated_input` | Slope/intercept dilaporkan; tidak ada fit pada holdout |
| Simulator parlay | Leg satu laga dependen;[31] bounds Fréchet[29][30] | `courtpitch/parlay.py`: mode independen/dependen/tidak terestimasi; joint dari grid laga | `test_home_win_and_home_scores_implies_home_win`, `test_home_win_and_away_win_is_zero`, `test_void_leg_removed`, `test_bounds_when_dependence_unknown` | Tidak ada angka joint saat dependensi tidak diketahui; kontradiksi = 0 |
| Laporan | Pasar sebagai benchmark;[3] metrik per target | `courtpitch/report.py`: tabel per model, per target, coverage, paired delta | `test_report_separates_targets`, `test_market_benchmark_on_same_cohort` | Target tidak digabung; baseline pasar tampil pada irisan yang sama |

Gerbang tambahan untuk M2 (dipilih sebelum holdout dibuka):

- Metrik utama: selisih log loss model pemain terhadap model tim pada irisan prediksi yang sama. Superioritas hanya diklaim bila 95% interval bootstrap per blok pekan tidak memuat 0 dan arahnya konsisten di minimal dua dari tiga blok.
- Kalibrasi tidak boleh memburuk: slope hasil recalibration pada holdout berada di 0,8–1,2 dan reliability plot tidak menunjukkan deviasi sistematis pada bin dengan n ≥ 50.
- Coverage dilaporkan untuk seluruh fixture; abstain tidak boleh dipakai untuk menyembunyikan laga sulit, dan performa pada irisan non-abstain dilaporkan terpisah.
- Negative control: model dengan fitur yang hanya tersedia setelah laga harus gagal tes cutoff, bukan hanya menghasilkan skor lebih baik.

## 8. Celah yang jujur

- Belum ada studi yang kami temukan yang menguji secara walk-forward apakah informasi ketersediaan pemain menambah log loss di atas rating tim pada horizon T-24h dan T-15m secara terpisah `[unverified]`. Eksperimen pertama repo ini karenanya layak, tetapi hasilnya tidak bisa diprediksi dari literatur.
- Literatur valuasi pemain (opsi, nilai pasar) tidak memberi bukti bahwa nilai pasar memperbaiki prediksi laga; hubungan itu harus diuji, bukan diasumsikan.[13][14]
- Tidak ada sumber untuk dependensi antar-laga di luar satu laga, dan tidak ada sumber untuk corner `[unverified]`.
- Semua angka pembanding berasal dari pasar Eropa/AS yang likuid; liga dengan pasar tipis kemungkinan memberi gambaran berbeda.

## Sources

[1] https://doi.org/10.1111/j.1467-9574.1982.tb00782.x — Modelling association football scores
    > "Previous authors have rejected the Poisson model for association football scores in favour of the Negative Binomial. This paper, however, investigates the Poisson model further."
[2] https://doi.org/10.1111/1467-9876.00065 — Modelling Association Football Scores and Inefficiencies in the Football Betting Market
    > "SUMMARY A parametric model is developed and fitted to English league and cup football data from 1992 to 1995. The model is motivated by an aim to exploit potential inefficiencies in the association football betting market, and this is examined using bookmakers’ odds from 1995 to 1996."
[3] https://doi.org/10.1016/j.ijforecast.2009.10.002 — Using ELO ratings for match result prediction in association football
    > "Using ELO ratings for match result prediction in association football"
[4] https://doi.org/10.1007/s10994-018-5747-8 — Incorporating domain knowledge in machine learning for soccer outcome prediction
[5] https://doi.org/10.1177/1471082x241238802 — Modelling dependence in football match outcomes: Traditional assumptions and an alternative proposal
    > "The approaches routinely used to model the outcomes of football matches are characterized by strong assumptions about the dependence between the number of goals scored by the two competing teams and their marginal distribution."
[6] https://doi.org/10.1371/journal.pone.0248590 — How does spectator presence affect football? Home advantage remains in European top-class football matches played without spectators during the COVID-19 pandemic
    > "The present paper investigates factors contributing to the home advantage, by using the exceptional opportunity to study professional football matches played in the absence of spectators due to the COVID-19 pandemic in 2020."
[7] https://doi.org/10.1111/1467-9485.00151 — The Favourite‐Longshot Bias and Market Efficiency in UK Football betting
    > "It is shown that the individual fixed‐odds betting market on UK football exhibits the same favourite‐longshot bias as that found in horse‐racing. The bias appears both in betting on results (home win, away win or draw) and in betting on specific scores, and there are certain trading rules which appear to be profitable."
[8] https://doi.org/10.1016/j.ijforecast.2024.06.013 — Forecasting soccer matches with betting odds: A tale of two markets
    > "We compare the properties of betting market odds set in two distinct markets for a large sample of European soccer matches. We confirm inefficiencies in the traditional market for bets on a home win, an away win, or a draw, as found in previous studies such as Angelini and De Angelis (2019)."
[9] https://doi.org/10.1016/j.ijforecast.2010.01.003 — Issues in sports forecasting
    > "A large amount of effort is spent on forecasting the outcomes of sporting events, but few papers have focused exclusively on the characteristics of sports forecasts."
[10] https://doi.org/10.1136/bjsports-2013-092215 — Injuries affect team performance negatively in professional football: an 11-year follow-up of the UEFA Champions League injury study
    > "BACKGROUND: The influence of injuries on team performance in football has only been scarcely investigated. AIM: To study the association between injury rates and team performance in the domestic league play, and in European cups, in male professional football."
[11] https://doi.org/10.3390/app10207345 — Offensive and Defensive Plus–Minus Player Ratings for Soccer
    > "Rating systems play an important part in professional sports, for example, as a source of entertainment for fans, by influencing decisions regarding tournament seedings, by acting as qualification criteria, or as decision support for bookmakers and gamblers."
[12] https://doi.org/10.1177/1471082x20929881 — Predicting match outcomes in association football using team ratings and player ratings
    > "The main goal of this article is to compare the performance of team ratings and individual player ratings when trying to forecast match outcomes in association football."
[13] https://doi.org/10.1016/j.rfe.2004.11.002 — An option pricing framework for valuation of football players
    > "In this paper we develop a contingent claims framework for determining the financial value of professional football players. Contingent claims style modelling is used to develop two models."
[14] https://doi.org/10.1016/j.smr.2013.12.006 — When the crowd evaluates soccer players’ market values: Accuracy and evaluation attributes of an online community
    > "Highlights• This research describes how an online community with interest in professional soccer evaluates players’ market values.• The community's market-value estimates are excellent predictors of actual transfer fees.• The community evaluations can largely be predicted using an econometric model that contains two blocks of determinants.• Blocks: measures that are directly related to players’ talent and variables that result from judgments by external sources.• Organizing variables into these two blocks provides a more differentiated look at the popularity of players."
[15] https://doi.org/10.2202/1559-0410.1070 — A Starting Point for Analyzing Basketball Statistics
    > "The quantitative analysis of sports is a growing branch of science and, in many ways one that has developed through non-academic and non-traditionally peer-reviewed work."
[16] https://doi.org/10.1515/jqas-2015-0027 — Estimating an NBA player’s impact on his team’s chances of winning
    > "Traditional NBA player evaluation metrics are based on scoring differential or some pace-adjusted linear combination of box score statistics like points, rebounds, assists, etc."
[17] https://doi.org/10.1093/imaman/dpaa022 — An extended regularized adjusted plus-minus analysis for lineup management in basketball using play-by-play data
    > "In this work we analyse basketball play-by-play data in order to evaluate the efficiency of different five-man lineups employed by teams. Starting from the adjusted plus-minus framework, we present a model-based strategy for the analysis of the result of partial match outcomes, extending the current literature in two main directions."
[18] https://doi.org/10.1371/journal.pone.0237920 — Measuring individual worker output in a complementary team setting: Does regularized adjusted plus minus isolate individual NBA player contributions?
    > "Adjusted plus minus (APM) measures have redefined our understanding of player value in basketball and hockey, where both are team games featuring player productivity spillovers."
[19] https://doi.org/10.32731/ijsf.153.082020.03 — Las Vegas Point Spread Values and Quantifying the Value of an NBA Player
    > "This paper uses Las Vegas Sportsbooks individual point spread values (PSVs) to estimate the first marginal product estimates of NBA players. Starting with the individual PSVs, we predict PSVs from performance statistics and use the predicted values to estimate a player's marginal product."
[20] https://doi.org/10.1080/00031305.2021.1967781 — Evaluating Real-Time Probabilistic Forecasts With Application to National Basketball Association Outcome Prediction
    > "Motivated by the goal of evaluating real-time forecasts of home team win probabilities in the National Basketball Association, we develop new tools for measuring the quality of continuously updated probabilistic forecasts."
[21] https://doi.org/10.3390/info15040242 — Sports Analytics: Data Mining to Uncover NBA Player Position, Age, and Injury Impact on Performance and Economics
    > "In the intersecting fields of data mining (DM) and sports analytics, the impact of socioeconomic, demographic, and injury-related factors on sports performance and economics has been extensively explored."
[22] https://doi.org/10.1175/1520-0493%281950%29078%3C0001:vofeit%3E2.0.co;2 — VERIFICATION OF FORECASTS EXPRESSED IN TERMS OF PROBABILITY
    > "VERIFICATION OF FORECASTS EXPRESSED IN TERMS OF PROBABILITY"
[23] https://doi.org/10.1175/1520-0450%281973%29012%3C0595:anvpot%3E2.0.co;2 — A New Vector Partition of the Probability Score
    > "A new vector partition of the probability, or Brier, score (PS) is formulated and the nature and properties of this partition are described. The relationships between the terms in this partition and the terms in the original vector partition of the PS are indicated."
[24] https://doi.org/10.1080/01621459.1982.10477856 — The Well-Calibrated Bayesian
    > "Suppose that a forecaster sequentially assigns probabilities to events. He is well calibrated if, for example, of those events to which he assigns a probability 30 percent, the long-run proportion that actually occurs turns out to be 30 percent."
[25] https://doi.org/10.1198/016214506000001437 — Strictly Proper Scoring Rules, Prediction, and Estimation
    > "Scoring rules assess the quality of probabilistic forecasts, by assigning a numerical score based on the predictive distribution and on the event or value that materializes."
[26] https://doi.org/10.1515/1559-0410.1418 — Solving the Problem of Inadequate Scoring Rules for Assessing Probabilistic Football Forecast Models
    > "Despite the massive popularity of probabilistic (association) football forecasting models, and the relative simplicity of the outcome of such forecasts (they require only three probability values corresponding to home win, draw, and away win) there is no agreed scoring rule to determine their forecast accuracy."
[27] https://doi.org/10.1515/jqas-2019-0089 — Evaluating probabilistic forecasts of football matches: the case against the ranked probability score
    > "A scoring rule is a function of a probabilistic forecast and a corresponding outcome used to evaluate forecast performance. There is some debate as to which scoring rules are most appropriate for evaluating forecasts of sporting events."
[28] https://doi.org/10.1214/17-ejs1338si — Beyond sigmoids: How to obtain well-calibrated probabilities from binary classifiers with beta calibration
    > "For optimal decision making under variable class distributions and misclassification costs a classifier needs to produce well-calibrated estimates of the posterior probability."
[29] https://doi.org/10.1007/0-387-28678-0 — An Introduction to Copulas
    > "Copulas are functions that join multivariate distribution functions to their one-dimensional margins."
[30] https://doi.org/10.1016/j.jmva.2004.02.015 — Dependence structures of multivariate Bernoulli random vectors
[31] https://doi.org/10.5750/jpm.v12i2.1562 — Correlated Parlay Betting: An Analysis of Betting Market Profitability Scenarios in College Football
    > "In this paper we consider the case of potential “correlated parlays” in American college football wagering. The structure of college football games is such that games in which favorites prevail in “against-the-spread” (spread) bets are expected to be more likely to go over the posted “total” of the game."
[32] https://doi.org/10.1002/j.1538-7305.1956.tb03809.x — A New Interpretation of Information Rate
    > "If the input symbols to a communication channel represent the outcomes of a chance event on which bets are available at odds consistent with their probabilities (i.e., “fair” odds), a gambler can use the knowledge given him by the received symbols to cause his money to grow exponentially."
