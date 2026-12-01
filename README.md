# Paperless Portal

> **English:** a self-hosted web portal for managing several Paperless-ngx instances: status dashboard, combined full-text search, document migration between instances (original file, OCR text, metadata, notes, custom fields), verified source deletion, file lookup, and failed-task overview. UI in Indonesian. Free for noncommercial use ([PolyForm Noncommercial 1.0.0](LICENSE)); commercial use requires a paid license: alsyarwani@gmail.com.

Satu halaman web untuk mengelola beberapa Paperless-ngx sekaligus:

- **Dasbor**: status semua instance (online/offline, versi, jumlah dokumen, inbox, task gagal, waktu respons).
- **Folder**: tampilan ala Windows Explorer di atas Paperless (dokumen) dan Immich (foto & video). Folder hanya peta bernomor: 3 angka per tingkat, maksimal 5 tingkat, misalnya `001.014.002`. Lihat [Folder](#folder).
- **Cari**: pencarian full-text ke semua Paperless sekaligus, sama dengan "pencarian lanjutan" Paperless. Yang dicari: isi dokumen (teks OCR), judul, tag, koresponden, tipe dokumen, dan catatan. Hasilnya dilengkapi thumbnail dan cuplikan teks, 20 per instance, dengan tombol *Tampilkan 20 lagi*. Frasa persis ditulis dengan tanda kutip, misalnya `"penetapan halal"`.
- **Migrasi**: salin dokumen antar Paperless dengan filter storage path, tag, atau query. Yang ikut tersalin: file original, judul, tanggal, ASN, tag, correspondent, document type, storage path, custom field, teks OCR, dan notes. Ada mode dry-run dan progres langsung.
- **Hapus dari sumber**: lihat pratinjau dulu, lalu hapus hanya dokumen yang file identiknya (checksum sama) **terverifikasi ada di tujuan**.
- **Riwayat job**: log per dokumen (OK / DUPLIKAT / GAGAL / ...) yang bisa difilter dan diunduh sebagai CSV.
- **Cek file**: cari berdasarkan nama file asli di semua instance, termasuk di Trash.
- **Task gagal**: daftar task consume yang error. Bisa langsung dicek file-nya atau ditandai sudah dibaca.
- **Pengaturan**: tambah, edit, dan tes instance, dengan centang **Aktif** per instance. Instance yang tidak aktif disembunyikan dari menu lain. Satu Paperless boleh ditambahkan beberapa kali dengan token user yang berbeda (namanya harus beda), misalnya satu instance per "lemari".

Mendukung Paperless-ngx 2.x dan 3.x. Versi API dinegosiasikan otomatis per instance (maksimal v9), lewat `/api/statistics/`, karena di 3.x root `/api/` membalas 406 untuk permintaan JSON.

Token API Paperless disimpan **terenkripsi** di server portal dan tidak pernah dikirim ke browser.

## Pasang (Docker)

Ambil kode ke server, misalnya dengan `sudo git clone https://github.com/alsyarwani/paperless-portal.git /opt/paperless-portal`. Lalu jalankan:

```bash
sudo bash -c '
set -e
cd /opt/paperless-portal
[ -f .env ] || cp .env.example .env
grep -q "^SECRET_KEY=.\+" .env || sed -i "s/^SECRET_KEY=.*/SECRET_KEY=$(openssl rand -hex 32)/" .env
mkdir -p data && chown 1000:1000 data
grep -E "^(PORTAL_USER|PORTAL_BIND|PORTAL_PORT|COOKIE_SECURE)=" .env
echo ">> Edit .env: isi PORTAL_PASSWORD (dan PORTAL_BIND bila perlu)"
'
```

Setelah `.env` diisi, pakai image siap pakai dari GHCR (publik, tidak perlu login):

```bash
cd /opt/paperless-portal && sudo docker compose pull && sudo docker compose up -d && sudo docker compose logs --tail 20
```

Image dibangun otomatis oleh GitHub Actions setiap ada push ke `main` (tag `latest` dan `sha-xxxxxxx`). Untuk memperbarui portal di server, cukup jalankan `docker compose pull && docker compose up -d`. Kalau mau build sendiri di server tanpa GHCR, jalankan `docker compose up -d --build`.

### Lewat Portainer (tanpa .env)

Buat folder data dulu di host (portal berjalan sebagai uid 1000):

```bash
sudo mkdir -p /srv/paperless-portal/data && sudo chown 1000:1000 /srv/paperless-portal/data
```

Lalu buka Stacks → Add stack → *Web editor*. Image-nya publik, jadi tidak perlu mendaftarkan registry di Portainer.

```yaml
services:
  paperless-portal:
    image: ghcr.io/alsyarwani/paperless-portal:latest
    container_name: paperless-portal
    restart: unless-stopped
    environment:
      PORTAL_USER: admin
      PORTAL_PASSWORD: "ganti-password"
      SECRET_KEY: "hasil-openssl-rand-hex-32"   # jangan pakai tanda $ di depan nilai
      COOKIE_SECURE: "true"                    # "false" kalau diakses lewat http biasa
      TZ: Asia/Makassar
    volumes:
      - /srv/paperless-portal/data:/data
    networks:
      - paperless_net        # network Docker yang juga dipakai container Paperless Anda
networks:
  paperless_net:
    external: true
```

Kalau portal berada di network Docker yang sama dengan Paperless, portal bisa memanggil Paperless langsung lewat nama container. Isi URL instance dengan, misalnya, `http://paperless:8000`, dan matikan verifikasi TLS. Portal sendiri dibuka lewat reverse proxy (misalnya Nginx Proxy Manager) yang diarahkan ke `paperless-portal` port `8000`.

Untuk update: buka stack di Portainer → *Update the stack* → nyalakan **Re-pull image and redeploy** → *Update*.

### Akses dan reverse proxy

- Secara default port **8650** hanya terbuka di `127.0.0.1`. Untuk membukanya lewat tailnet, set `PORTAL_BIND` ke IP tailnet host.
- Di aaPanel, buat reverse proxy ke `http://<IP>:8650`. Kalau diakses lewat HTTPS, set `COOKIE_SECURE=true` lalu jalankan `docker compose up -d`.
- **`SECRET_KEY` jangan diganti** setelah instance disimpan. Token terenkripsi dengan kunci ini; kalau kuncinya berubah, semua token harus diisi ulang.

## Pemakaian

1. **Pengaturan → Tambah instance**: isi nama, URL, dan API token (dari Profil → API Auth Token di Paperless). URL bisa alamat internal seperti `http://paperless:8000` (satu network Docker) atau domain seperti `https://paperless.example.com`. Klik *Tes koneksi*, lalu *Simpan*. Centang *Aktif* untuk instance yang mau dipakai.
2. **Migrasi**: pilih sumber, tujuan, dan filter, lalu *Dry-run* untuk melihat hasilnya dulu, kemudian *Jalankan migrasi*. Progres bisa dipantau di halaman job. Kalau halaman ditutup, job tetap berjalan di server.
3. **Hapus dari sumber**: klik *Pratinjau yang akan dihapus* dengan sumber, tujuan, dan filter yang sama. Di halaman job, ketik `HAPUS` lalu tekan tombol hapus. Setiap dokumen diverifikasi ulang sebelum dihapus. Di Paperless versi baru, dokumen yang dihapus masuk Trash dulu.
4. **Sudah pernah memakai `paperless_migrate.py`?** Buka Migrasi → *Impor riwayat*, lalu unggah `migrate_state.json`, supaya dokumen yang sudah dipindah tidak diproses lagi. Kalaupun tidak diimpor, dokumen yang sudah ada di tujuan akan terdeteksi sebagai DUPLIKAT lewat checksum dan tidak diunggah ulang.

### Folder

- Portal menyimpan nomor, nama, dan catatan folder. Isi folder ditandai di tempat penyimpanannya: custom field teks **Nomor Folder** di Paperless (dibuat otomatis saat pertama dipakai; nama bisa diganti lewat `FOLDER_FIELD` sebelum mulai dipakai) dan tag `Nomor Folder/001/014/002/000` di Immich. Anak `000` berarti "langsung di folder ini".
- Satu file hanya ada di satu folder. Ganti nama folder tidak menyentuh file. Memindah folder mengubah nomornya, dan nomor di semua file di dalamnya ikut ditulis ulang. Kalau terputus, klik *Lanjutkan pemindahan*.
- Folder hanya bisa dihapus kalau kosong. Untuk hapus dan pindah folder, semua instance yang terdaftar (termasuk yang tidak aktif) harus bisa dihubungi.
- Pencarian di dalam folder ikut mencakup subfolder: full-text di Paperless dan pencarian makna gambar di Immich.
- Keterbatasan: dokumen di Trash atau yang masih diproses Paperless saat foldernya dipindah tetap memakai nomor lama. *Belum dikelompokkan* di Immich berarti belum punya tag sama sekali.
- Nama folder hanya ada di `data/portal.db`, jadi backup file itu.

### Duplikat di folder

Folder hanya peta, jadi berkas yang isinya sudah ada di Paperless tidak disimpan dua kali:

| Keadaan dokumen kembarannya | Yang terjadi |
|---|---|
| Terbaca dan boleh diubah, belum punya folder | Diberi nomor folder ini. |
| Terbaca, tetapi sudah di folder lain atau hanya hak baca | Folder ini **merujuk** ke sana (tanda *↪ rujukan*). Rujukan disimpan di portal, dokumennya tidak diubah. |
| Terbaca lewat instance lain yang URL-nya sama (token user lain) | Sama seperti di atas, lewat token itu. |
| Tidak terbaca (milik user lain, atau di sampah) | Masuk menu **Rekap duplikat** dengan nomor dokumennya; bisa diunduh CSV. Setelah hak baca diberikan, *Periksa ulang* langsung membuat rujukan tanpa unggah lagi. |

File yang tampil di lebih dari satu folder terdaftar di **Rekap duplikat → Di beberapa folder** untuk diputuskan: *Lepas* dari salah satu folder (kalau yang dilepas nomor utamanya, nomor diserahkan ke folder lain) atau *Biarkan*. Filenya tidak pernah dihapus.

Paperless 3 bawaannya menerima berkas kembar sebagai salinan baru, dan portal tidak bisa tahu ada kembaran milik user lain. Supaya ditolak dan masuk rekap, pasang `PAPERLESS_CONSUMER_DELETE_DUPLICATES=true` di Paperless.

### Pipeline

Profil isian untuk mengunggah banyak dokumen dengan metadata yang sama, pengganti workflow Paperless yang dinyalakan-matikan.

- Isian: koresponden, jenis dokumen, tag, storage path, judul (`{nama}`, `{urut}`, `{tanggal}`), tanggal, ASN, custom field, Nomor Folder, pemilik, dan izin. Profil bisa diisi dari workflow (aksi *Assignment*) yang sudah ada di Paperless.
- Isian bisa diubah untuk satu batch saja tanpa disimpan ke profil. Profil berlaku untuk satu Paperless.
- Berkas ditampung di `data/pipeline` lalu dikirim maksimal 3 sekaligus; halaman boleh ditutup setelah unggahan ke portal selesai. Kalau portal dimulai ulang, job dilanjutkan sendiri. Yang gagal disimpan 7 hari untuk *Ulangi yang belum masuk*.
- Berkas yang isinya sudah ada di Paperless tidak diunggah lagi: dilewati, atau (pilihan profil) isian diterapkan ke dokumen yang ada.

### Impor folder

Untuk memasukkan banyak folder sekaligus, pasang direktori server ke `/impor` (hanya-baca), misalnya `- /disk2/portal-uji/impor:/impor:ro`, salin folder ke sana, lalu buka **Impor folder**: pilih sumber, *Pratinjau*, *Impor sekarang*.

- Susunan folder dan nomor dibuat otomatis. `001 PT Contoh` mendapat nomor 001; yang tanpa nomor mendapat nomor kosong terkecil. Folder bernama sama di tempat yang sama dipakai lagi.
- Foto/video ke Immich, dokumen ke Paperless (maksimal 3 sekaligus). Jenis lain dan file kosong dilewati. Isi tingkat ke-6 dan seterusnya masuk ke folder tingkat 5-nya.
- Sumber tidak pernah diubah. Kalau terputus, impor lagi: file yang isinya sudah ada tidak dikirim ulang. File kembar tidak disalin; foldernya merujuk ke dokumen yang sudah ada.
- Impor berhenti sendiri kalau sisa disk sumber di bawah 5 GB atau 20 file berturut-turut gagal.

### Perilaku migrasi

| Status | Arti |
|---|---|
| `OK` | Berhasil disalin. Dokumen sumber diberi tag `migrated`. |
| `DUPLIKAT` | File identik sudah ada di tujuan, jadi tidak diunggah. Dokumen sumber diberi tag `migrate-duplikat`. |
| `GAGAL` | Gagal diproses di tujuan (misalnya Tika/Gotenberg tidak ada untuk file Office). Dokumen sumber diberi tag `migrate-gagal` dan **tidak pernah dihapus**. |
| `DILEWATI` | Sudah tercatat dipindah sebelumnya. |

- Tag penanda hanya dipasang di sumber dan tidak pernah ikut disalin ke tujuan.
- Teks OCR di tujuan ditimpa dengan teks dari sumber, jadi hasil OCR paperless-gpt tetap terbawa.
- Hanya satu job yang berjalan pada satu waktu. Job berikutnya masuk antrian, supaya Paperless tidak kewalahan.
- Kalau container di-restart saat job berjalan, status job menjadi `terhenti`. Jalankan ulang job dengan filter yang sama; dokumen yang sudah sukses akan dilewati.
- Migrasi antara dua instance dengan URL yang sama (Paperless yang sama, hanya beda user) ditolak, karena file-nya pasti terdeteksi sebagai duplikat. Untuk memindah dokumen antar user, atur pemilik/izin di Paperless.

### Keterbatasan (dari API Paperless)

- File archive (PDF hasil OCR) tidak ikut disalin. Tujuan membuat archive sendiri dari file original.
- Tanggal "added" menjadi waktu impor. Notes tercatat atas nama pemilik token tujuan, tapi penulis dan tanggal aslinya ditulis di awal teks note.
- **Belum didukung:** versi dokumen di Paperless 3.x (`versions`), pemilik, dan izin dokumen belum ikut disalin. Yang disalin hanya file original dokumen utama.
- File Office (docx/xlsx) gagal di tujuan kalau Paperless tujuan tidak punya Tika dan Gotenberg. Untuk Paperless 3, pakai Tika 3.x (`apache/tika:3.3.0.0-full`).

## Rencana

- Salin versi dokumen, pemilik, dan izin saat migrasi.
- Pindah dokumen antar user ("lemari") di satu Paperless lewat pemilik/izin, dengan dry-run.
- Tag kualitas OCR otomatis (`ocr-bersih`, `ocr-perlu-cek`, `ocr-arab-ulang`).
- Pencarian Arab yang toleran harakat, hamzah/alif, ى/ي, dan ة/ه.
- Cek duplikat lintas semua instance, dan task gagal dikelompokkan per penyebab.

## Keamanan

- Login memakai satu akun dari `.env`. Ada jeda dan penguncian 5 menit setelah 5 kali salah password.
- Cookie sesi `SameSite=Lax` dan `HttpOnly`, dan setiap request yang mengubah data wajib membawa header khusus (perlindungan CSRF).
- Jangan buka port ini ke internet tanpa HTTPS. Sebaiknya akses lewat tailnet atau reverse proxy saja.
- Data portal (instance, riwayat, mapping) ada di `./data/portal.db`. Sertakan file ini dalam backup.

## Script CLI

Folder `cli/` berisi versi baris perintah yang dipakai sebelum portal ini ada:

- `paperless_migrate.py`: migrasi dengan filter, log CSV, tag penanda, dan `--delete-source`.
- `cek_file.py`: cek apakah file (berdasarkan nama aslinya) ada di sumber, Trash, dan tujuan.

## Lisensi

Hak cipta (c) 2026 Muhammad Syarwani (AlBanjari Project).

Proyek ini memakai **[PolyForm Noncommercial License 1.0.0](LICENSE)**:

- **Gratis** untuk penggunaan nonkomersial: pribadi, belajar, riset, hobi, ibadah, lembaga pendidikan, lembaga amal/sosial, dan instansi pemerintah. Boleh diubah dan dibagikan ulang, asalkan menyertakan file `LICENSE` dan `NOTICE`.
- **Penggunaan komersial** (dijual, dipakai di produk atau layanan berbayar, atau dipakai perusahaan untuk mencari keuntungan) memerlukan **lisensi komersial berbayar**. Hubungi **alsyarwani@gmail.com**.

Catatan: ini lisensi *source-available*, bukan lisensi open source versi OSI, karena membatasi penggunaan komersial.
