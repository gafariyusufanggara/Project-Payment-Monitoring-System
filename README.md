# Project Payment Monitoring System

Aplikasi web untuk memantau hutang vendor proyek: daftar invoice, sisa hutang DPP/PPN,
progres invoice terhadap kontrak dan termin, retensi, serta rekap pajak. Data masuk
lewat import Excel, tersimpan di SQLite, dan dipisah per proyek.

Dibangun dengan Flask + SQLite (tanpa ORM), dirender server-side dengan Jinja2.

## Daftar Isi

- [Fitur](#fitur)
- [Stack](#stack)
- [Struktur Repositori](#struktur-repositori)
- [Menjalankan Secara Lokal](#menjalankan-secara-lokal)
- [Konfigurasi](#konfigurasi)
- [Format Import Excel](#format-import-excel)
- [Tes](#tes)
- [Deploy](#deploy)
- [Dokumentasi](#dokumentasi)

## Fitur

### Ringkasan
- **Dashboard** — KPI total tagihan, lunas/belum lunas, aging, dan sebaran per vendor.
- **Status Dokumen** — kelengkapan berkas (DPP/PPN) per invoice.
- **Inv. Minggu Ini / Bulan Ini / Jatuh Tempo** — daftar invoice berdasarkan periode dan
  jatuh tempo, lengkap dengan sisa hutang dan aging.
- **Retensi** — invoice yang nilainya masih tertahan sebagai retensi.

### Data Invoice
- **Daftar Invoice** — tabel utama dengan filter proyek, pencarian, filter
  *Hanya Vendor Prioritas*, penanda ★ untuk vendor prioritas, serta ekspor Excel.
- **Exclude Invoice** — mengeluarkan invoice tertentu dari perhitungan tanpa menghapusnya.

### Kontrak
- **Rekap PO Kontrak** — ringkasan kontrak per vendor/PO.
- **Progress Inv. Kontrak** — nilai kontrak vs tertagih vs sisa, jadwal termin,
  PPN, retensi, status penagihan. Filter **Tipe Kontrak** (Material/Jasa),
  tombol **Perbesar** tabel (overlay), dan tinjauan PO yang belum tercocokkan.
- **Progress Inv. Cicilan** — invoice dengan volume progres < 100% (pembayaran bertahap).

### Rekap Invoice
- **Rekap DPP Bulanan** dan **Rekap DPP Mingguan** — rekap nilai DPP per periode, bisa diekspor.

### Rekap Pajak
- **Rekap PPN Bulanan** dan **Rekap PPN Mingguan** — rekap PPN per periode, bisa diekspor.

### Import Data
- **Import Invoice** — unggah Excel monitoring hutang (kolom tetap, 45 kolom).
- **Import Kontrak** — unggah Excel daftar kontrak/termin; template bisa diunduh
  langsung dari halaman (`/kontrak/import/template`) beserta sheet **Petunjuk**.

### Kepatuhan
- **Verifikasi Data** — menandai dan meninjau baris yang perlu dicek.
- **Catatan Audit** — riwayat perubahan/import per batch.

### Proyek
- **Daftar Proyek** — banyak proyek dalam satu database; kontrak dan invoice terikat
  ke proyek, dan proyek aktif dipakai sebagai filter global.

## Stack

| Bagian | Teknologi |
|---|---|
| Bahasa | Python 3.13 |
| Web | Flask 3.1.3, Jinja2, sesi login berbasis cookie |
| Database | SQLite (modul `sqlite3` standar) |
| Excel | openpyxl (baca), XlsxWriter (ekspor), template `.xlsx` |
| Produksi | gunicorn / WSGI |

## Struktur Repositori

```
app.py                 Application entry: route dasar, guard login, inisialisasi DB
wsgi.py                Entry WSGI untuk deployment
constants.py           Konstanta & helper angka (safe_float, dsb.)
db.py                  Koneksi/blob SQLite data invoice
db_project.py          Tabel proyek
db_contract.py         Tabel kontrak, termin, dan agregasi progres
db_ignore.py           Tabel exclude/abaikan
db_audit.py            Tabel catatan audit
controllers/           Blueprint Flask (main, import, contract, laporan, project, ...)
services/              Logika bisnis: excel_import, contract_excel, contract_match,
                       laporan, laporan_ppn, cicilan, exclusion, auth, ...
templates/             Template Jinja2 (satu file per halaman) + partials
static/                CSS/JS/gambar
tests/                 Skrip pemeriksaan manual (smoke_*.py)
docs/                  PRD, PRODUCT, DESIGN, README dokumentasi
```

## Menjalankan Secara Lokal

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

Buka <http://localhost:5000> lalu login dengan `APP_PASSWORD`.

- Database SQLite dibuat otomatis di root proyek (`monitoring_hutang.db`,
  `monitoring_hutang_audit.db`, `monitoring_hutang_ignore.db`, `monitoring_hutang_contract.db`)
  atau di folder `DATA_DIR` bila variabel itu diset.
- `app.py` berjalan dengan `debug=True` di port 5000, khusus pengembangan.

## Konfigurasi

Semua lewat environment variable (tidak ada file config rahasia yang di-commit):

| Variabel | Default | Fungsi |
|---|---|---|
| `APP_PASSWORD` | `admin123` | Password login. **Wajib diganti** di server. |
| `SECRET_KEY` | nilai bawaan | Kunci sesi Flask; set nilai acak panjang di produksi. |
| `DATA_DIR` | folder proyek | Lokasi file SQLite bila ingin dipisah dari kode. |
| `DISABLE_EXCEL_AUTOMIGRATE` | – | Set `1` untuk mematikan migrasi otomatis dari Excel saat start. |

## Format Import Excel

### Import Invoice (`/import`)
- Kolom dibaca berdasarkan **urutan tetap**, 45 kolom (A–AS): `No`, `Tgl. Terima Berkas`,
  `Nama Levelansir / Rekanan`, `Status terhadap DPP/PPN`, `No Invoice`, `No PO / Kontrak`,
  `Harga (Excl)`, `PPN`, `Total (Incl)`, pembayaran DPP/PPN, `Sisa Hutang (Incl PPN)`,
  kolom aging, dan seterusnya.
- Default sheet `Monitoring Hutang Reguler`; header menempati baris 8–9 dan
  **Data Mulai dari Baris** default `10` (bisa diubah sebelum import).
- Import mengganti data invoice proyek terpilih dan meminta konfirmasi lebih dulu.

### Import Kontrak (`/kontrak/import`)
- Header dibaca berdasarkan **nama kolom** (bukan posisi), jadi judul/catatan di atas
  tabel boleh ada; atur **Data Mulai dari Baris** (default `3`) bila header lebih ke bawah.
- **1 baris = 1 termin.** No PO, Vendor, Nilai Kontrak, tanggal cukup diisi di baris
  pertama kontrak; baris berikutnya menambah termin.
- Template 23 kolom dapat diunduh dari halaman import; kolom turunan
  (`Total DPP`, `Total PPN`, `Total Tagihan`, `Retensi (5%)`, `Normalisasi Termin (%)`)
  boleh dikosongkan karena dihitung ulang aplikasi.
- Kolom **`Prioritas`** — isi `*` untuk vendor prioritas (cukup di baris pertama kontrak),
  kosongkan bila bukan. Nilai ini yang menggerakkan filter *Hanya Vendor Prioritas*
  dan penanda ★ di Data Invoice.
- Import mengganti seluruh data kontrak proyek terpilih (proyek lain aman) setelah konfirmasi.

## Tes

Pemeriksaan berupa skrip mandiri (bukan pytest) yang mencetak `ALL CHECKS PASSED` bila lolos:

```powershell
python tests/smoke_contract_import_check.py
python tests/smoke_contract_retensi_check.py
python tests/smoke_po_similarity_check.py
```

Daftar lengkap ada di `tests/` dan `tests/README.md`.

## Deploy

Contoh untuk hosting berbasis Python app (cPanel/PythonAnywhere):

```bash
git clone <url-repo> hutang-app
mkdir -p ~/data-hutang
python -m venv ~/hutang-env
~/hutang-env/bin/pip install -r ~/hutang-app/requirements.txt
```

Arahkan aplikasi ke `wsgi.py` dengan environment berikut:

```python
import os, sys

P = '/home/USERNAME/hutang-app'
if P not in sys.path:
    sys.path.insert(0, P)

os.environ['SECRET_KEY'] = 'isi-random-panjang'
os.environ['APP_PASSWORD'] = 'password-tim'
os.environ['DATA_DIR'] = '/home/USERNAME/data-hutang'
os.environ['DISABLE_EXCEL_AUTOMIGRATE'] = '1'

from app import app as application
from app import init_db_all

init_db_all()
```

Reload aplikasi, buka URL, login dengan `APP_PASSWORD`, lalu import Excel lewat UI.
Untuk update berikutnya: `git pull` di folder aplikasi lalu reload.

## Dokumentasi

| File | Isi |
|---|---|
| [docs/README.md](docs/README.md) | Indeks dokumentasi |
| [docs/PRD.md](docs/PRD.md) | Kebutuhan produk |
| [docs/PRODUCT.md](docs/PRODUCT.md) | Ringkasan produk & alur kerja |
| [docs/DESIGN.md](docs/DESIGN.md) | Sistem desain (warna, tipografi, komponen) |
| [docs/dokumentasi_sistem.md](docs/dokumentasi_sistem.md) | Catatan teknis sistem |
| [docs/dokumentasi_hitungan.md](docs/dokumentasi_hitungan.md) | Rumus perhitungan DPP/PPN/retensi |