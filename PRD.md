# PRD: Campaign Allocation Agent (HackerRank Orchestrate Dec 2026, Challenge 1)

Status: v1 agent selesai, v2 direncanakan. Dokumen ini menjelaskan apa yang sudah ada, celah yang tersisa, dan apa yang harus dibuat berikutnya.

## 1. Ringkasan keputusan

- **Posisi:** v1 sudah menyelesaikan bagian paling keras (alokasi deterministik yang benar di 37/37 contoh). Nilai tambah berikutnya ada di **menjawab pertanyaan spesifik tiap request** dan **melengkapi artefak submission**, bukan di mengubah mesin alokasi.
- **Edge:** execution speed (agen deterministik berjalan <1 detik, jadi iterasi murah). Edge ini cepat habis: peserta lain bisa menyalin pola yang sama. Setengah-hidup perkiraan: sampai deadline.
- **Keyakinan:** 65% (±15%) bahwa alokasi v1 benar di data skor; sensitif terhadap jebakan data yang tidak muncul di 37 contoh.
- **Argumen tandingan terkuat:** skor kemungkinan dihitung dari jawaban per-pertanyaan dan kualitas rationale/kreatif, bukan hanya alokasi. Jika benar, menyempurnakan alokasi lebih jauh memberi hasil menurun, dan lapisan LLM adalah satu-satunya jalan ke skor tinggi. Sebaliknya LLM menambah biaya, non-determinisme, dan risiko halusinasi angka.
- **Deadline submission:** Unknown. Perlu dicek di halaman challenge (HackerRank diblokir dari sesi cloud ini).

## 2. Tujuan dan non-tujuan

Tujuan:
1. Menghasilkan `output.csv` 500 baris yang benar, dapat direproduksi, dan sesuai kontrak di `problem_statement.md`.
2. Setiap rencana menjawab pertanyaan spesifik request (bukan hanya alokasi).
3. Evaluator independen yang menemukan kesalahan nyata, bukan sekadar menyetujui agen.
4. Tiga file submission lengkap: `code.zip`, `output.csv`, `chat_transcript.zip`.

Non-tujuan: dashboard, UI, deployment produksi, mengubah dataset.

## 3. Status saat ini (v1, commit `5bfcf08`)

| Area | Status | Bukti |
| --- | --- | --- |
| Alokasi 37 contoh | Selesai | 37/37 persis sama, 270/270 baris metrik sama |
| `output.csv` 500 baris | Selesai | header, `case_id`, JSON valid |
| Evaluator | Selesai, perlu diperkuat | PASS 500, tetapi memakai tafsiran aturan yang sama dengan agen |
| `code.zip` | Selesai | diekstrak ulang dan menghasilkan `output.csv` identik |
| `usage_report.md` | Selesai (0 panggilan model) | perlu diperbarui jika LLM ditambahkan |
| `log.txt` | Berjalan | perlu dilanjutkan tiap turn |
| `chat_transcript.zip` | **Belum** | butuh ekspor sesi setelah sesi ditutup |
| Upload dan wawancara AI | **Belum** | MCP/browser, di komputer pengguna |

## 4. Celah yang terukur (audit atas 500 request skor)

Pemindaian kata kunci pada teks request dibandingkan dengan output v1:

| Jenis permintaan | Jumlah kasus | Tanpa keluaran kreatif/perbandingan |
| --- | --- | --- |
| Menyebut test/eksperimen | 200 | 42 |
| Menyebut timestamp/video/opening | 81 | 18 |
| Menyebut window/mature/partial | 102 | 56 |
| Menyebut gambar/foto/artwork | 64 | 2 |
| Menyebut peer/benchmark/competitor | 57 | 38 |
| Menyebut forecast/proyeksi/ketidakpastian | 49 | 35 |
| Menyebut tenggat/tanggal hasil | 46 | 40 |
| Menyebut pending | 31 | 1 |
| Menyebut bahasa/locale | 2 | 0 |
| Meminta brief kreatif baru | 6 | 0 |

Catatan: angka ini berasal dari pencocokan kata kunci dan hanya perkiraan kasar, bukan klasifikasi yang akurat. Tetap, polanya jelas.

Temuan lain dari output v1:
- Status metrik yang pernah dikeluarkan hanya `confirmed`, `pending`, `unavailable`. **`partial_window` dan `projected` tidak pernah dikeluarkan**, padahal didefinisikan di `output_json.md`.
- Hanya 2 dari 500 kasus yang menahan seluruh dana (di contoh ada kasus seperti ini, misalnya `case_13`). Perlu diperiksa apakah ada kasus "tahan dana" yang terlewat.
- Banyak request meminta hitungan spesifik (selisih poin persentase, "bagaimana jika satu retur lagi", klaim per $100, urutan pemesanan). Rationale v1 berupa template dan tidak menjawabnya. Ini celah terbesar.
- Pemeriksaan kreatif yang ditulis dalam prosa (misalnya "artwork harus menampilkan trim yang tepat") belum dicocokkan dengan isi gambar atau video.
- `remaining_capacity` di `ad_limits` belum dipakai.
- Benchmark peer belum diperiksa kelayakannya (tujuan, audiens, dan jendela pengukuran harus sebanding).

## 5. Persyaratan

### P0: wajib sebelum submit

| ID | Persyaratan | Kriteria penerimaan |
| --- | --- | --- |
| P0-1 | Klasifikasi tipe pertanyaan | Setiap dari 500 request diberi satu atau lebih tipe (sensitivitas, konversi ke per-$100, urutan pemesanan, selisih poin, kebutuhan tes, peer, brief baru, dll.) dan hasilnya disimpan di trace |
| P0-2 | Jawaban numerik per pertanyaan | Untuk tiap tipe, nilai yang diminta dihitung dari data dan ditulis di `rationale` dan/atau field tambahan; evaluator menghitung ulang dan cocok |
| P0-3 | Status metrik lengkap | `partial_window` dan `projected` dikeluarkan saat data memang demikian; `meets_limit` bernilai `null` saat tidak bisa dipastikan |
| P0-4 | Jebakan data skor | Audit semua pola `measurement_definition`, `reason` di `ad_limits`, dan snapshot ganda; setiap pola punya aturan eksplisit dan tes |
| P0-5 | Evaluator lebih independen | Evaluator tidak berbagi aturan tafsir yang sama secara diam-diam; ditambah uji mutasi (rusak sengaja satu aturan, evaluator harus FAIL) |
| P0-6 | `chat_transcript.zip` | `log.txt` dan `agent-trace.zip` di akar zip; sudah diperiksa terhadap kunci/rahasia |
| P0-7 | Paket akhir | `code.zip` baru, bersih, direproduksi dari ekstraksi segar; `output.csv` UTF-8, LF, JSON satu baris |

### P1: sangat disarankan

| ID | Persyaratan | Kriteria penerimaan |
| --- | --- | --- |
| P1-1 | Lapisan LLM untuk teks bebas | LLM hanya menulis rationale dan brief kreatif dari angka yang sudah dihitung; semua angka di teks lolos pemeriksaan "angka harus ada di evidence"; panggilan dan token tercatat di `usage_report.md` |
| P1-2 | Inspeksi multimodal | Gambar dan video yang dirujuk keputusan dilihat; klaim kreatif mengutip timestamp, detail gambar, atau baris teks yang nyata |
| P1-3 | Kelayakan benchmark peer | Peer dipakai hanya jika tujuan, audiens, dan jendela pengukuran sebanding; kalau tidak, dinyatakan tidak layak beserta alasannya |
| P1-4 | Pemeriksaan tes lebih ketat | Biaya dua lengan, biaya sekali bayar, sisa anggaran setelah rollout, dan tanggal hasil (hari pengiriman + hari tinjau) dihitung dan diuji pada semua request bertarif |
| P1-5 | Uji otomatis | Tes unit untuk aturan cutoff, snapshot, limit iklan, batas `>=`/`<=`; dijalankan dengan satu perintah |

### P2: opsional

- Tautan ke `remaining_capacity` sebagai batas tambahan.
- Mode "jelaskan" yang mencetak jejak keputusan satu kasus.
- Laporan kasus yang paling tidak yakin untuk ditinjau manual.

## 6. Rencana kerja

1. **Hari 1: audit.** Klasifikasi 500 request, ekstrak semua pola aturan di data, daftar jawaban numerik yang diminta. Keluaran: tabel tipe pertanyaan dan daftar aturan.
2. **Hari 2: jawaban per pertanyaan.** Implementasikan perhitungan tiap tipe di `agent/`, tambah status `partial_window` dan `projected`. Cocokkan dengan 37 contoh.
3. **Hari 3: evaluator dan tes.** Perkuat evaluator, tambah uji mutasi dan tes unit.
4. **Hari 4: lapisan LLM (jika ada API key).** Hanya untuk teks bebas dan brief kreatif, dengan pemeriksaan angka. Perbarui `usage_report.md` dari run penuh akhir.
5. **Hari 5: paket dan submit.** Jalankan ulang penuh, bangun `code.zip`, ekspor sesi untuk `agent-trace.zip`, bangun `chat_transcript.zip`, unggah, lalu selesaikan wawancara AI sebelum tenggatnya.

Urutan ini bisa dipadatkan. Jangka waktu hanya perkiraan, karena deadline asli Unknown.

## 7. Risiko

| Risiko | Dampak | Mitigasi |
| --- | --- | --- |
| Jebakan data di skor yang tidak ada di contoh | Alokasi salah di sebagian kasus | Audit pola (P0-4), uji mutasi |
| Evaluator setuju dengan agen karena tafsir sama | Rasa aman palsu | P0-5, tinjau manual sampel acak 30 kasus |
| LLM menulis angka yang tidak ada di data | Klaim tidak mendukung evidence | Pemeriksaan angka otomatis, LLM hanya memformat |
| Biaya dan non-determinisme dari LLM | Sulit direproduksi | Temperatur 0, cache jawaban, catat versi model |
| Ekspor sesi mengandung rahasia | Kebocoran | Tinjau salinan, sunting, catat di `log.txt` |
| Tenggat terlewat | Submission gagal | Unknown: cek halaman challenge hari ini |
| Push tidak sengaja ke repo HackerRank | Solusi bocor ke pihak lain | Remote `origin` bukan milik pengguna; push hanya ke `mine` |

## 8. Pertanyaan terbuka (butuh jawaban pengguna)

1. Berapa tenggat submission dan wawancara AI? (Unknown, perlu halaman challenge.)
2. Apakah ada API key Claude yang boleh dipakai untuk P1-1? Diberikan lewat formulir aman, bukan chat. Jika tidak, P1-1 dan P1-2 diganti penulisan rationale berbasis template yang lebih kaya.
3. Apakah ingin tetap mempertahankan agen tanpa LLM sebagai jalur utama dan LLM sebagai tambahan opsional?

## 9. Definisi selesai

- `python3 code/main.py` menghasilkan `output.csv` 500 baris yang sama persis dari ekstraksi `code.zip` segar.
- Evaluator: 0 FAIL di run skor, dan semua uji mutasi gagal sebagaimana mestinya.
- 37/37 contoh tetap cocok.
- `evaluation/evaluation.md` dan `evaluation/usage_report.md` ada di `code.zip`.
- `chat_transcript.zip` berisi `log.txt` dan `agent-trace.zip` di akar.
- Tidak ada kunci API atau berkas `.env` di arsip mana pun.
