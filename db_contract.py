"""
SQLite database layer for vendor contracts (procurement).

Satu baris = satu kontrak vendor. Pencocokan ke invoice dilakukan lewat
kolom "NO PO / KONTRAK" pada tabel hutang (exact match, case-insensitive
setelah di-trim) — tidak ada tabel penghubung tambahan.

Jadwal termin disimpan di tabel vendor_contract_termin (1 baris Excel = 1
termin). Nilai Kontrak dari Excel DIPERTAHANKAN apa adanya; jumlah termin
hanya dipakai sebagai cadangan bila kolom Nilai Kontrak kosong. PPN Include
membuat Nilai Kontrak lebih besar dari jumlah Nilai DPP Termin, jadi keduanya
memang boleh berbeda. Lihat services/contract_excel.py.

Tabel disimpan di DB yang sama dengan hutang (monitoring_hutang.db).
"""
import os
import re
import sqlite3
from datetime import date

from constants import safe_float, effective_invoice, is_excluded_values

DB_DIR = os.environ.get('DATA_DIR', os.path.dirname(os.path.abspath(__file__)))
DB_FILE = os.path.join(DB_DIR, 'monitoring_hutang.db')


def _conn():
    return sqlite3.connect(DB_FILE)


def _ppn_or_none(v):
    """None tetap None — kolom PPN yang memang kosong di Excel.

    Bedanya dengan 0 penting: 0 = kontrak tidak dikenai PPN (0% di Excel),
    None = kolomnya belum diisi, jadi halaman boleh memperingatkan.
    """
    return None if v is None else safe_float(v)


def _dict_factory(cursor, row):
    d = {}
    for i, col in enumerate(cursor.description):
        d[col[0]] = row[i]
    return d


def _norm_kontrak(val):
    """Kunci pencocokan nomor kontrak: trim + upper."""
    return (str(val or '')).strip().upper()


def get_registered_kontrak_keys():
    """Himpunan kunci NO KONTRAK yang ditandai PRIORITAS (trim + upper).

    Sumber: kolom Prioritas pada import kontrak Excel (berlaku untuk kontrak
    Material maupun Jasa). Dipakai checkbox "Hanya Invoice Vendor Prioritas"
    di Daftar Invoice dan filter prioritas di halaman Laporan.
    """
    with _conn() as conn:
        rows = conn.execute(
            'SELECT no_kontrak FROM vendor_contracts WHERE prioritas = 1').fetchall()
    return {_norm_kontrak(r[0]) for r in rows if r[0]}



def _no_kontrak_sort_key(no):
    """Kunci urut ALAMIAH (natural sort) untuk No. PO / No. Kontrak.

    `ORDER BY no_kontrak` di SQLite mengurutkan sebagai TEKS, sehingga
    "PB.10" < "PB.9" dan "PB.100" < "PB.2" - nomor 01 tidak dijamin di atas.
    Di sini nomor pada segmen pertama (sebelum "/") dipecah menjadi
    (prefix teks, angka) supaya urutannya numerik:

        PB.1 -> ('PB.', 1)   PB.9 -> ('PB.', 9)   PB.10 -> ('PB.', 10)

    Format nyata: "PB.001/PO/NK-WIKA/03/SINTONG/12/2025" -> nomor 1.

    Kontrak tanpa angka (kosong / format lain) SELALU diletakkan di bawah
    nomor berangka, lalu diurutkan menurut teksnya. Karena itu elemen pertama
    tuple adalah 0 untuk yang berangka dan 1 untuk yang tidak - sehingga
    keduanya tidak pernah tercampur.

    Elemen terakhir (teks asli) menjadi tie-breaker agar urutan STABIL saat
    nomornya kembar (mis. PB.021 dan PB.21).
    """
    text = str(no or '').strip()
    segmen = text.split('/')[0]
    m = re.search(r'(\d+)', segmen)
    if not m:
        # Tak ada nomor -> taruh paling bawah, urut teks.
        return (1, '', 0, text.upper())
    prefix = segmen[:m.start()].strip().upper()
    return (0, prefix, int(m.group(1)), text.upper())


# ---------------------------------------------------------------------------
# INIT
# ---------------------------------------------------------------------------

def init_contract_tables():
    """Create vendor_contracts + vendor_contract_termin if missing."""
    with _conn() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS vendor_contracts (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                no_kontrak    TEXT UNIQUE NOT NULL,
                vendor        TEXT NOT NULL,
                project_id    TEXT DEFAULT '',
                nilai_kontrak REAL DEFAULT 0,
                tgl_kontrak   TEXT DEFAULT '',
                tgl_mulai     TEXT DEFAULT '',
                tgl_selesai   TEXT DEFAULT '',
                keterangan    TEXT DEFAULT '',
                created_at    TEXT DEFAULT (datetime('now','localtime'))
            )
        ''')
        conn.execute('''
            CREATE INDEX IF NOT EXISTS idx_kontrak_no
            ON vendor_contracts (no_kontrak)
        ''')
        # Jadwal termin per kontrak (dokumentasi): 1 baris Excel = 1 termin.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS vendor_contract_termin (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                contract_id INTEGER NOT NULL,
                urutan      INTEGER DEFAULT 0,
                label       TEXT DEFAULT '',
                persen      REAL DEFAULT 0,
                nilai       REAL DEFAULT 0,
                created_at  TEXT DEFAULT (datetime('now','localtime'))
            )
        ''')
        conn.execute('''
            CREATE INDEX IF NOT EXISTS idx_termin_contract
            ON vendor_contract_termin (contract_id)
        ''')
        # Migrasi ringan: kolom tambahan format procurement (idempotent).
        existing = {r[1] for r in conn.execute('PRAGMA table_info(vendor_contracts)')}
        for col, ddl in (('tipe_pekerjaan', "TEXT DEFAULT ''"),
                         ('item_pekerjaan', "TEXT DEFAULT ''"),
                         ('metode_pembayaran', "TEXT DEFAULT ''"),
                         ('durasi_termin', 'REAL DEFAULT 0'),
                         ('tipe_kontrak', "TEXT DEFAULT ''"),
                         ('metode_penetapan', "TEXT DEFAULT ''"),
                 ('ppn_rate', 'REAL DEFAULT 0'),
                 ('total_dpp', 'REAL DEFAULT 0'),
                 ('total_ppn', 'REAL DEFAULT 0'),
                 ('prioritas', 'INTEGER DEFAULT 0'),
                 # Tarif retensi kontrak dalam persen (mis. 5). Diisi manual /
                 # import; dipakai untuk menampilkan retensi SEBELUM ada invoice,
                 # karena POT. RETENSI baru ada setelah invoice masuk.
                 ('retensi_persen', 'REAL DEFAULT 0')):
            if col not in existing:
                conn.execute(f'ALTER TABLE vendor_contracts ADD COLUMN {col} {ddl}')
        # PPN per termin: diambil dari kolom 'PPN per Termin' Excel bila ada;
        # bila 0, diturunkan saat tampil dari tarif DEFAULT_PPN_RATE.
        tcols = {r[1] for r in conn.execute('PRAGMA table_info(vendor_contract_termin)')}
        if 'ppn_nilai' not in tcols:
            conn.execute('ALTER TABLE vendor_contract_termin ADD COLUMN ppn_nilai REAL DEFAULT 0')
        if 'tgl_termin' not in tcols:
            conn.execute("ALTER TABLE vendor_contract_termin ADD COLUMN tgl_termin TEXT DEFAULT ''")
        if 'durasi_termin' not in tcols:
            conn.execute('ALTER TABLE vendor_contract_termin ADD COLUMN durasi_termin REAL DEFAULT 0')
            # Backfill sekali: data lama hanya punya durasi di level kontrak.
            conn.execute('''
                UPDATE vendor_contract_termin
                   SET durasi_termin = COALESCE((
                       SELECT v.durasi_termin FROM vendor_contracts v
                        WHERE v.id = vendor_contract_termin.contract_id), 0)
                 WHERE durasi_termin IS NULL OR durasi_termin = 0
            ''')
        conn.commit()


# ---------------------------------------------------------------------------
# INVOICE AGGREGATION (dari tabel hutang)
# ---------------------------------------------------------------------------

def _fetch_invoice_rows(project_id=None):
    """Ambil baris hutang untuk agregasi kontrak, dengan cache per-request.

    project_id: 'all'/None → semua proyek. Selain itu filter project_id.
    Hasil di-cache pada flask.g selama satu request: halaman daftar kontrak
    memanggil ini beberapa kali (get_contracts + get_summary), cukup query
    sekali. Di luar request context (script/test) cache dilewati.
    Mengembalikan list dict; [] bila tabel hutang belum ada.
    """
    cache_key = f'_ctr_inv_rows::{"" if project_id is None else project_id}'
    try:
        from flask import g, has_request_context
    except ImportError:
        g = has_request_context = None
    if has_request_context and has_request_context():
        cached = getattr(g, 'contract_invoice_cache', None)
        if cached is None:
            cached = {}
            g.contract_invoice_cache = cached
        if cache_key in cached:
            return cached[cache_key]
        rows = _query_invoice_rows(project_id)
        cached[cache_key] = rows
        return rows
    return _query_invoice_rows(project_id)


def _query_invoice_rows(project_id=None):
    """Query sebenarnya ke tabel hutang (tanpa cache)."""
    where = ''
    params = ()
    if project_id is not None and str(project_id) not in ('all', ''):
        where = 'WHERE "project_id" = ?'
        params = (str(project_id),)
    try:
        with _conn() as conn:
            conn.row_factory = _dict_factory
            return conn.execute(f'''
                SELECT _row,
                       "NO PO / KONTRAK"              AS no_kontrak,
                       "NAMA LEVELANSIR / REKANAN"    AS rekanan,
                       "KATEGORI"                     AS kategori,
                       "NO INVOICE"                   AS no_invoice,
                       "NO INVOICE INTERNAL"          AS no_invoice_internal,
                       "HARGA (EXLD)"                 AS harga,
                       "PPN"                          AS ppn,
                       "PEMBAYARAN DPP"               AS bayar,
                       "PEMBAYARAN PPN"               AS bayar_ppn,
                       "POT. PPH"                     AS pot_pph,
                       "POT. RETENSI"                 AS pot_retensi,
                       "TOTAL (INCLD)"                AS total,
                       "STATUS TERHADAP DPP"          AS status_dpp,
                       "JTH TEMPO"                    AS jth_tempo,
                       "VOLUME PROGRESS"              AS volume,
                       "TGL TERIMA"                   AS tgl_terima,
                       "TGL INV"                      AS tgl_inv,
                       "TGL BAYAR DPP"                AS tgl_bayar_dpp,
                       "TGL BAYAR PPN"                AS tgl_bayar_ppn,
                       "DESKRIPSI"                    AS deskripsi,
                       "KODE BIAYA2"                  AS kode_biaya,
                       "project_id"                   AS project_id
                FROM hutang
                {where}
                ORDER BY _row
            ''', params).fetchall()
    except sqlite3.Error:
        # Tabel hutang belum dibuat (init_db belum jalan) — kontrak tetap tampil.
        return []


def _invoice_identity(r):
    """Identitas invoice untuk dedup, dari hasil alias _fetch_invoice_rows.

    Tidak bisa memakai constants.effective_invoice() mentah: fungsi itu
    membaca nama kolom asli ('NO INVOICE' / 'NO INVOICE INTERNAL'), sedangkan
    _fetch_invoice_rows meng-alias keduanya. Logikanya tetap sama persis:
    NO INVOICE INTERNAL kalau ada, selain itu NO INVOICE.
    """
    inv_int = (r.get('no_invoice_internal') or '').strip()
    if inv_int:
        return inv_int
    return (r.get('no_invoice') or '').strip()

def _dedup_key(r):
    """Kunci dedup invoice yang SERAGAM untuk agregasi & daftar invoice.

    Identitas = (rekanan uppercase, no invoice efektif). Bila invoice kosong,
    fallback ke _row baris agar baris tanpa nomor tetap dihitung sekali.
    Dipakai _aggregate, get_contract_invoices, dan _linked_invoice_counts
    supaya ketiganya tidak menyimpang satu sama lain.
    """
    rekan = (r.get('rekanan') or '').strip().upper()
    inv = _norm_kontrak(_invoice_identity(r))
    if inv:
        return (rekan, inv)
    return (rekan, f'__row_{r.get("_row")}')


def _invoice_ppn(r):
    """PPN satu baris invoice.

    Sumber utamanya kolom "PPN" — sama persis dengan yang tampil di Daftar
    Invoice. Selisih TOTAL (INCLD) − HARGA (EXLD) HANYA fallback untuk baris
    lama yang kolom PPN-nya kosong: begitu TOTAL dipotong PPH/retensi (mis.
    kontrak Jasa), selisih itu bukan PPN lagi.
    """
    raw = str(r.get('ppn') or '').strip()
    if raw:
        return safe_float(raw)
    # Kolom PPN kosong (data lama): pakai rumus halaman Retensi —
    # (DPP − retensi) x 11%, bukan selisih TOTAL−HARGA yang sudah kena PPH.
    return max(0.0, safe_float(r.get('harga')) - safe_float(r.get('pot_retensi'))) * 0.11


def _aggregate(invoice_rows):
    """Kelompokkan baris hutang per nomor kontrak.

    Return: {norm_no_kontrak: {tertagih, dibayar, sisa_hutang, jumlah_invoice,
                               jumlah_invoice_excluded}}
    Dedup identik dengan db_project._dedup_hutang_rows: nilai HARGA (EXLD)
    dihitung sekali per (rekanan, invoice efektif), sedangkan PEMBAYARAN DPP
    dijumlahkan dari semua baris (cicilan dibayar per baris).
    """
    agg = {}
    seen = {}
    for r in invoice_rows:
        key = _norm_kontrak(r.get('no_kontrak'))
        if not key:
            continue
        slot = agg.setdefault(key, {'tertagih': 0.0, 'tertagih_ppn': 0.0,
                                    'dibayar': 0.0, 'dibayar_ppn': 0.0,
                                    'retensi': 0.0,
                                    'sisa_hutang': 0.0, 'jumlah_invoice': 0,
                                    'jumlah_invoice_excluded': 0})
        # Aturan Exclude Invoice: baris ter-exclude tidak dihitung sama sekali,
        # dan tidak boleh memakai slot dedup (invoice sama bisa punya baris aktif).
        if is_excluded_values(r.get('kategori'), r.get('rekanan')):
            slot['jumlah_invoice_excluded'] += 1
            continue
        seen.setdefault(key, set())
        dedup_key = _dedup_key(r)
        if dedup_key in seen[key]:
            pass  # baris duplikat — nilai tidak dihitung lagi
        else:
            seen[key].add(dedup_key)
            slot['tertagih'] += safe_float(r.get('harga'))
            # PPN tertagih = kolom PPN (lihat _invoice_ppn).
            slot['tertagih_ppn'] += _invoice_ppn(r)
            # Retensi = uang yang DITAHAN dari tagihan (kolom POT. RETENSI).
            # Bagian dari DPP yang belum dibayar, bukan tambahan utang.
            slot['retensi'] += safe_float(r.get('pot_retensi'))
            slot['jumlah_invoice'] += 1
        slot['dibayar'] += safe_float(r.get('bayar'))
        slot['dibayar_ppn'] += safe_float(r.get('bayar_ppn'))
    for slot in agg.values():
        slot['sisa_hutang'] = max(0.0, slot['tertagih'] - slot['dibayar'])
    return agg


# ---------------------------------------------------------------------------
# CONTRACTS CRUD
# ---------------------------------------------------------------------------

def _is_jasa(c):
    """Hanya tipe tertulis 'Jasa' (case-insensitive) yang masuk tab Jasa."""
    return (c.get('tipe_kontrak') or '').strip().lower() == 'jasa'


def _tipe_kontrak_key(c):
    """Nilai tipe kontrak yang dipakai filter: trim + lower, kosong = 'material'.

    Kosong dianggap Material agar kontrak lama (yang belum punya kolom tipe di
    Excel) tetap tampil di tab Material seperti sebelumnya.
    """
    return (c.get('tipe_kontrak') or '').strip().lower() or 'material'


def get_tipe_kontrak_options():
    """Daftar tipe kontrak yang benar-benar ada di data import (untuk filter).

    Halaman Progress Kontrak tidak lagi mengunci pilihan ke Material/Jasa:
    tipe apa pun yang tertulis di kolom "Tipe Kontrak" file Excel muncul di
    sini. Kosong dipetakan ke 'Material' (aturan sama dengan _tipe_kontrak_key).
    """
    with _conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT COALESCE(NULLIF(TRIM(tipe_kontrak), ''), 'Material') "
            "FROM vendor_contracts").fetchall()
    # Filter membandingkan case-insensitive, jadi 'Material' & 'material' cukup
    # satu opsi (pakai ejaan yang pertama ditemukan).
    unik = {}
    for (v,) in rows:
        v = (v or '').strip()
        if v:
            unik.setdefault(v.lower(), v)
    return sorted(unik.values(), key=str.lower)


def get_contracts(project_id=None, tipe_kontrak=None, hanya_prioritas=False):
    """Return all contracts with derived progress (tertagih, sisa, status).

    tipe_kontrak: nilai dari get_tipe_kontrak_options(); None/'all' = semua tipe.
    Tipe kosong/lain dianggap Material agar kontrak lama tidak hilang.
    hanya_prioritas: True = hanya kontrak yang kolom Prioritas-nya diisi '*'
    saat import Excel (vendor prioritas).
    """
    with _conn() as conn:
        conn.row_factory = _dict_factory
        rows = conn.execute('SELECT * FROM vendor_contracts ORDER BY no_kontrak').fetchall()

    agg = _aggregate(_fetch_invoice_rows(project_id))
    out = []
    for c in rows:
        key = _norm_kontrak(c.get('no_kontrak'))
        a = agg.get(key, {'tertagih': 0.0, 'tertagih_ppn': 0.0,
                          'dibayar': 0.0, 'dibayar_ppn': 0.0, 'retensi': 0.0,
                          'sisa_hutang': 0.0, 'jumlah_invoice': 0,
                          'jumlah_invoice_excluded': 0})
        nilai = safe_float(c.get('nilai_kontrak'))
        # Basis DPP: Total DPP dari Excel; fallback nilai_kontrak bila kosong
        # (Nilai Kontrak kadang sudah termasuk PPN, kadang tidak).
        dpp = safe_float(c.get('total_dpp')) or nilai
        c['nilai_dpp'] = dpp
        # Aturan fallback sama dengan get_summary agar jumlah kolom = KPI.
        c['nilai_ppn'] = (safe_float(c.get('total_ppn'))
                          or dpp * safe_float(c.get('ppn_rate')) / 100.0)
        c['sisa_ppn'] = c['nilai_ppn'] - a['tertagih_ppn']
        tertagih = a['tertagih']
        c['tertagih'] = tertagih
        c['tertagih_ppn'] = a['tertagih_ppn']
        c['dibayar'] = a['dibayar']
        c['dibayar_ppn'] = a['dibayar_ppn']
        # Retensi yang sudah ditahan dari invoice kontrak ini. Nilainya bagian
        # dari DPP yang belum dibayar (sisa_hutang), bukan utang tambahan.
        c['retensi'] = a['retensi']
        c['sisa_hutang'] = a['sisa_hutang']
        c['jumlah_invoice'] = a['jumlah_invoice']
        c['jumlah_invoice_excluded'] = a['jumlah_invoice_excluded']
        c['sisa_kontrak'] = dpp - tertagih
        # Tiga angka sisa yang HARUS dibedakan (lihat catatan di get_summary):
        #   sisa_kontrak      = dpp - tertagih          -> belum ditagih
        #   sisa_hutang       = tertagih - dibayar       -> utang tagihan nyata
        #   sisa_tagihan      = dpp - dibayar            -> jumlah keduanya
        # Sisa Tagihan (kolom tabel & KPI daftar kontrak) = bagian kontrak
        # yang belum dibayar, termasuk yang belum ditagih.
        c['sisa_tagihan'] = dpp - a['dibayar']
        c['sisa_tagihan_ppn'] = c['nilai_ppn'] - a['dibayar_ppn']
        # Sisa hutang PPN = PPN yang SUDAH DITAGIH tapi belum dibayar.
        # Sengaja memakai tertagih_ppn (bukan nilai_ppn): PPN yang belum
        # ditagih bukan hutang. Di-clip 0 per kontrak supaya kelebihan bayar
        # tidak tampil sebagai angka negatif.
        c['sisa_hutang_ppn'] = max(0.0, a['tertagih_ppn'] - a['dibayar_ppn'])
        # Progres = pembayaran (PEMBAYARAN DPP), bukan nilai invoice —
        # invoice belum dibayar tidak menaikkan progres.
        c['progres'] = (a['dibayar'] / dpp * 100) if dpp > 0 else 0.0
        # Progres PPN = pembayaran PPN terhadap Total PPN kontrak.
        c['progres_ppn'] = ((a['dibayar_ppn'] / c['nilai_ppn'] * 100)
                            if c['nilai_ppn'] > 0 else 0.0)
        c['over_ppn'] = bool(c['nilai_ppn'] > 0 and a['dibayar_ppn'] > c['nilai_ppn'])
        if a['jumlah_invoice'] > 0:
            c['status_invoice'] = 'Ada Invoice'
        elif a['jumlah_invoice_excluded'] > 0:
            c['status_invoice'] = 'Semua Invoice Ter-exclude'
        else:
            c['status_invoice'] = 'Belum Ada Invoice'
        c['over'] = bool(dpp > 0 and a['dibayar'] > dpp)
        out.append(c)

    if project_id is not None and str(project_id) not in ('all', ''):
        pid = str(project_id)
        # Tampilkan juga kontrak yang BELUM diikat proyek (project_id kosong)
        # dan kontrak yang punya invoice di proyek ini — supaya data yang baru
        # diimport tanpa memilih proyek tidak "hilang" dari daftar.
        out = [c for c in out
               if str(c.get('project_id') or '') == pid
               or str(c.get('project_id') or '') == ''
               or (c.get('jumlah_invoice') or 0) > 0
               or (c.get('jumlah_invoice_excluded') or 0) > 0]

    if tipe_kontrak:
        want = tipe_kontrak.strip().lower()
        out = [c for c in out if _tipe_kontrak_key(c) == want]

    if hanya_prioritas:
        out = [c for c in out if int(c.get('prioritas') or 0) == 1]

    # Pencocokan termin vs invoice per kontrak. Satu query untuk semua termin
    # (bukan per kontrak) supaya halaman daftar tidak kena N+1.
    cocok = get_termin_progress_map(
        {c['id']: (c.get('tertagih') or 0.0) for c in out})
    for c in out:
        c['termin_cocok'] = cocok.get(c['id'])

    # Urut ALAMIAH menurut No. PO/Kontrak: nomor 01 di atas, dan "PB.100"
    # tetap setelah "PB.99" (bukan sebelum "PB.2" seperti urutan teks).
    # SQLite tak punya natural sort, jadi pengurutan dilakukan di sini -
    # setelah filter proyek, agar urutan yang dilihat = urutan final.
    # Tie-breaker teks di dalam kunci membuat urutan stabil.
    out.sort(key=lambda c: _no_kontrak_sort_key(c.get('no_kontrak')))
    return out


def get_contract(contract_id):
    with _conn() as conn:
        conn.row_factory = _dict_factory
        c = conn.execute('SELECT * FROM vendor_contracts WHERE id = ?',
                         (contract_id,)).fetchone()
    if not c:
        return None
    a = _aggregate(_fetch_invoice_rows()).get(
        _norm_kontrak(c.get('no_kontrak')),
        {'tertagih': 0.0, 'tertagih_ppn': 0.0, 'dibayar': 0.0,
         'dibayar_ppn': 0.0, 'retensi': 0.0, 'sisa_hutang': 0.0,
         'jumlah_invoice': 0, 'jumlah_invoice_excluded': 0})
    nilai = safe_float(c.get('nilai_kontrak'))
    # Basis DPP, konsisten dengan get_contracts.
    dpp = safe_float(c.get('total_dpp')) or nilai
    c['nilai_dpp'] = dpp
    c['nilai_ppn'] = (safe_float(c.get('total_ppn'))
                      or dpp * safe_float(c.get('ppn_rate')) / 100.0)
    c['sisa_ppn'] = c['nilai_ppn'] - a['tertagih_ppn']
    tertagih = a['tertagih']
    c['tertagih'] = tertagih
    c['tertagih_ppn'] = a['tertagih_ppn']
    c['dibayar'] = a['dibayar']
    c['dibayar_ppn'] = a['dibayar_ppn']
    # Retensi ditahan (bagian dari sisa_hutang, bukan utang tambahan).
    c['retensi'] = a['retensi']
    c['sisa_hutang'] = a['sisa_hutang']
    c['jumlah_invoice'] = a['jumlah_invoice']
    c['jumlah_invoice_excluded'] = a['jumlah_invoice_excluded']
    c['sisa_kontrak'] = dpp - tertagih
    c['sisa_tagihan'] = dpp - a['dibayar']
    c['sisa_tagihan_ppn'] = c['nilai_ppn'] - a['dibayar_ppn']
    # Sisa hutang PPN = PPN sudah ditagih tapi belum dibayar (bukan nilai_ppn).
    c['sisa_hutang_ppn'] = max(0.0, a['tertagih_ppn'] - a['dibayar_ppn'])
    c['progres'] = (a['dibayar'] / dpp * 100) if dpp > 0 else 0.0
    c['progres_ppn'] = ((a['dibayar_ppn'] / c['nilai_ppn'] * 100)
                        if c['nilai_ppn'] > 0 else 0.0)
    # Pencocokan termin vs invoice (dipasang setelah semua nominal siap).
    c['termin_cocok'] = termin_progress(get_termins(contract_id), tertagih)
    c['over_ppn'] = bool(c['nilai_ppn'] > 0 and a['dibayar_ppn'] > c['nilai_ppn'])
    if a['jumlah_invoice'] > 0:
        c['status_invoice'] = 'Ada Invoice'
    elif a['jumlah_invoice_excluded'] > 0:
        c['status_invoice'] = 'Semua Invoice Ter-exclude'
    else:
        c['status_invoice'] = 'Belum Ada Invoice'
    c['over'] = bool(dpp > 0 and a['dibayar'] > dpp)
    return c


def get_contract_by_no(no_kontrak):
    with _conn() as conn:
        conn.row_factory = _dict_factory
        return conn.execute(
            'SELECT * FROM vendor_contracts WHERE UPPER(TRIM(no_kontrak)) = ?',
            (_norm_kontrak(no_kontrak),)).fetchone()


def create_contract(no_kontrak, vendor, project_id='', nilai_kontrak=0,
                    tgl_kontrak='', tgl_mulai='', tgl_selesai='', keterangan='',
                    tipe_pekerjaan='', item_pekerjaan='', metode_pembayaran='',
                    durasi_termin=0, tipe_kontrak='', metode_penetapan='',
                    ppn_rate=0):
    # tgl_mulai tidak dipakai lagi (kolom DB dibiarkan kosong) — dipertahankan
    # di signature agar 3 call-site (create/update/import) tidak perlu diubah.
    with _conn() as conn:
        cur = conn.execute('''
            INSERT INTO vendor_contracts (no_kontrak, vendor, project_id,
                                          nilai_kontrak, tgl_kontrak,
                                          tgl_selesai, keterangan, tipe_pekerjaan,
                                          item_pekerjaan, metode_pembayaran,
                                          durasi_termin, tipe_kontrak,
                                          metode_penetapan, ppn_rate)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (no_kontrak.strip(), vendor.strip(), str(project_id or ''),
              nilai_kontrak, tgl_kontrak, tgl_selesai, keterangan,
              tipe_pekerjaan.strip(), item_pekerjaan.strip(),
              metode_pembayaran.strip(), safe_float(durasi_termin),
              tipe_kontrak.strip(), metode_penetapan.strip(), safe_float(ppn_rate)))
        conn.commit()
        return cur.lastrowid


def update_contract(contract_id, no_kontrak, vendor, project_id, nilai_kontrak,
                    tgl_kontrak, tgl_mulai, tgl_selesai, keterangan,
                    tipe_pekerjaan='', item_pekerjaan='', metode_pembayaran='',
                    durasi_termin=0, tipe_kontrak='', metode_penetapan='',
                    ppn_rate=0, retensi_persen=0):
    # tgl_mulai diabaikan — lihat create_contract.
    # Edit manual adalah sumber kebenaran: setelah user mengubah Nilai Kontrak,
    # total_dpp/total_ppn dari file Excel lama (bila ada) jadi usang, jadi ikut
    # di-reset. total_dpp = nilai_kontrak; total_ppn = 0 (diturunkan dari
    # ppn_rate saat ditampilkan). Tanpa ini, KPI/progres tetap memakai nilai
    # Excel lama dan perubahan user terabaikan.
    with _conn() as conn:
        conn.execute('''
            UPDATE vendor_contracts
               SET no_kontrak=?, vendor=?, project_id=?, nilai_kontrak=?,
                   tgl_kontrak=?, tgl_selesai=?, keterangan=?,
                   tipe_pekerjaan=?, item_pekerjaan=?, metode_pembayaran=?,
                   durasi_termin=?, tipe_kontrak=?, metode_penetapan=?, ppn_rate=?,
                   retensi_persen=?, total_dpp=?, total_ppn=0
             WHERE id=?
        ''', (no_kontrak.strip(), vendor.strip(), str(project_id or ''),
              nilai_kontrak, tgl_kontrak, tgl_selesai,
              keterangan, tipe_pekerjaan.strip(), item_pekerjaan.strip(),
              metode_pembayaran.strip(), safe_float(durasi_termin),
              tipe_kontrak.strip(), metode_penetapan.strip(), safe_float(ppn_rate),
              safe_float(retensi_persen), safe_float(nilai_kontrak), contract_id))
        conn.commit()


def delete_contract(contract_id):
    with _conn() as conn:
        conn.execute('DELETE FROM vendor_contracts WHERE id = ?', (contract_id,))
        conn.execute('DELETE FROM vendor_contract_termin WHERE contract_id = ?',
                     (contract_id,))
        conn.commit()


# ---------------------------------------------------------------------------
# TERMIN (jadwal pembayaran — dokumentasi)
# ---------------------------------------------------------------------------

def replace_termins(contract_id, termins):
    """Ganti seluruh termin kontrak (delete-then-insert, sesuai filosofi
    import 'replace, bukan akumulasi').

    termins: list dict {label, persen, nilai[, ppn_nilai, durasi_termin]} —
    urutan list = urutan termin. Nilai kontrak di-recalc = SUM(nilai termin)
    bila ada minimal satu termin dengan nilai > 0; persen di-recalc = nilai/total
    bila kosong.
    """
    with _conn() as conn:
        conn.execute('DELETE FROM vendor_contract_termin WHERE contract_id = ?',
                     (contract_id,))
        for i, t in enumerate(termins or [], start=1):
            conn.execute('''
                INSERT INTO vendor_contract_termin
                    (contract_id, urutan, label, persen, nilai, ppn_nilai,
                     tgl_termin, durasi_termin)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (contract_id, i,
                  (t.get('label') or '').strip(),
                  safe_float(t.get('persen')),
                  safe_float(t.get('nilai')),
                  safe_float(t.get('ppn_nilai')),
                  (t.get('tgl_termin') or '').strip(),
                  safe_float(t.get('durasi_termin'))))
        total = conn.execute(
            'SELECT SUM(nilai) FROM vendor_contract_termin WHERE contract_id = ?',
            (contract_id,)).fetchone()[0] or 0.0
        # Hanya isi nilai_kontrak bila masih KOSONG. Kolom "Nilai Kontrak" dari
        # Excel harus dipertahankan: pada PPN Include nilainya LEBIH BESAR dari
        # jumlah Nilai DPP Termin, jadi jangan ditimpa dengan total termin.
        if total > 0:
            conn.execute(
                'UPDATE vendor_contracts SET nilai_kontrak = ? '
                'WHERE id = ? AND (nilai_kontrak IS NULL OR nilai_kontrak = 0)',
                (total, contract_id))
        conn.commit()
    _recalc_percent(contract_id)


def _recalc_percent(contract_id):
    """Isi persen dari nilai bila kolom % kosong (dan sebaliknya tak diubah)."""
    with _conn() as conn:
        conn.row_factory = _dict_factory
        terms = conn.execute(
            'SELECT id, persen, nilai FROM vendor_contract_termin '
            'WHERE contract_id = ? ORDER BY urutan', (contract_id,)).fetchall()
    total = sum(t['nilai'] for t in terms)
    if total <= 0:
        return
    update = []
    for t in terms:
        if not t['persen'] and t['nilai']:
            update.append((t['nilai'] / total * 100, t['id']))
    if update:
        with _conn() as conn:
            conn.executemany('UPDATE vendor_contract_termin SET persen = ? WHERE id = ?',
                             update)
            conn.commit()


def get_termins(contract_id):
    with _conn() as conn:
        conn.row_factory = _dict_factory
        return conn.execute(
            'SELECT * FROM vendor_contract_termin WHERE contract_id = ? '
            'ORDER BY urutan, id', (contract_id,)).fetchall()


PPN_RATE = 0.12   # tarif PPN berlaku (UU HPP)


def enrich_termins(termins, contract=None):
    """Turunkan kolom tampilan termin dari data yang tersimpan.

    Ditambahkan per baris:
      * normalisasi — persen terhadap nilai kontrak (Total Termin / Nilai
        Kontrak x 100). Ini yang dipakai untuk PPN, bukan persen mentah,
        karena file procurement bisa menulis total persen != 100%.
      * ppn_nilai   — dari file bila ada, selain itu Total Termin x PPN_RATE.
      * total_bayar — Total Termin + PPN bila metode 'PPN Include',
        selain itu Total Termin saja (PPN Reimburse ditagihkan terpisah).
    """
    # Basis DPP (Total DPP dari Excel; fallback nilai_kontrak bila kosong)
    # supaya normalisasi konsisten dengan halaman daftar kontrak.
    nilai_kontrak = (safe_float((contract or {}).get('total_dpp'))
                     or safe_float((contract or {}).get('nilai_kontrak')))
    metode = ((contract or {}).get('metode_pembayaran') or '').strip().lower()
    include = 'include' in metode
    # Tarif PPN fallback: dari kolom 'PPN (%)' file (disimpan sebagai persen,
    # mis. 11.0) bila ada, selain itu tarif global PPN_RATE (fraksi).
    rate_pct = safe_float((contract or {}).get('ppn_rate'))
    rate = rate_pct / 100.0 if rate_pct > 0 else PPN_RATE
    out = []
    kumulatif = 0.0
    for i, t in enumerate(termins or [], start=1):
        d = dict(t)
        nilai = safe_float(d.get('nilai'))
        if nilai_kontrak > 0:
            d['normalisasi'] = round(nilai / nilai_kontrak * 100, 4)
        else:
            d['normalisasi'] = safe_float(d.get('persen'))
        if safe_float(d.get('ppn_nilai')):
            d['ppn'] = safe_float(d.get('ppn_nilai'))
        else:
            d['ppn'] = round(nilai * rate, 2)
        # PPN (%) = PPN per Termin / Nilai Kontrak x 100 (sesuai file procurement).
        if nilai_kontrak > 0:
            d['ppn_persen'] = round(d['ppn'] / nilai_kontrak * 100, 4)
        else:
            d['ppn_persen'] = round(d['normalisasi'] * rate, 4)
        d['total_bayar'] = nilai + d['ppn'] if include else nilai
        d['durasi_termin'] = (safe_float(d.get('durasi_termin'))
                              or safe_float((contract or {}).get('durasi_termin')))
        d['urutan_no'] = i
        d['kumulatif'] = kumulatif + nilai
        kumulatif += nilai
        out.append(d)
    # Kumulatif PPN per termin (basis penagihan/pembayaran PPN).
    kum_ppn = 0.0
    for d in out:
        kum_ppn += safe_float(d.get('ppn'))
        d['kumulatif_ppn'] = kum_ppn

    # Tandai status pencocokan tiap termin terhadap invoice yang sudah masuk
    # (tertagih). Dipakai halaman detail untuk menampilkan kolom Status DPP
    # dan Status PPN.
    tertagih_pagu = safe_float((contract or {}).get('tertagih'))
    tertagih_ppn = safe_float((contract or {}).get('tertagih_ppn'))

    def _cocok(kumulatif, nilai, pagu):
        if kumulatif <= pagu + TERMIN_EPS:
            return 'ditagih'
        if kumulatif - nilai < pagu - TERMIN_EPS:
            return 'sebagian'
        return 'belum'

    for d in out:
        d['cocok_status'] = _cocok(d['kumulatif'], safe_float(d.get('nilai')),
                                   tertagih_pagu)
        d['cocok_status_ppn'] = _cocok(d['kumulatif_ppn'],
                                       safe_float(d.get('ppn')), tertagih_ppn)

    # Retensi per termin: MURNI dari data kontrak (tarif retensi_persen × nilai
    # termin) — angka RENCANA, jadi sudah tampil sebelum ada invoice.
    # Retensi yang benar-benar dipotong (kolom POT. RETENSI) sengaja TIDAK
    # dicampur ke sini: realisasinya tampil di tabel invoice pada halaman yang
    # sama, sehingga "rencana kontrak" dan "sudah dipotong" tidak tertukar.
    retensi_persen = safe_float((contract or {}).get('retensi_persen'))
    ret_rate = retensi_persen / 100.0 if retensi_persen > 0 else 0.0
    # Status "Sisa Retensi" butuh retensi yang SUDAH dipotong, bukan rencana:
    # alokasikan retensi nyata (kontrak.retensi) ke termin sesuai bagian yang
    # sudah ditagih. Tanpa ini, kontrak ber-tarif 5% yang invoicenya tidak
    # dipotong retensi akan salah diberi label "Sisa Retensi".
    retensi_real = safe_float((contract or {}).get('retensi'))
    real_rate = (retensi_real / tertagih_pagu) if tertagih_pagu > 0 else 0.0
    kum_tagih = 0.0
    for d in out:
        pagu = safe_float(d.get('nilai'))
        ditagih_ke = max(0.0, min(tertagih_pagu, kum_tagih + pagu) - kum_tagih)
        kum_tagih += ditagih_ke
        d['retensi'] = round(pagu * ret_rate, 2) if ret_rate > 0 else 0.0
        d['retensi_rate'] = ret_rate
        d['retensi_terpotong'] = round(ditagih_ke * real_rate, 2) if real_rate > 0 else 0.0
        # Nama lama dipertahankan: bila termin ditagih penuh, rencana = potongan.
        d['retensi_penuh'] = d['retensi']

    # Status pembayaran per termin. DPP / PPN yang sudah dibayar dialokasikan
    # berurutan ke termin (termin awal dibayar lebih dulu), sama seperti
    # penagihan berjalan berurutan: dibayar s/d termin = min(total bayar,
    # kumulatif termin) - akumulasi bayar termin sebelumnya.
    def _alokasi(kum_key, bayar_total):
        kum = 0.0
        for d in out:
            dibayar_ke = max(0.0, min(bayar_total, d[kum_key]) - kum)
            kum += dibayar_ke
            yield d, dibayar_ke

    for d, dibayar_ke in _alokasi('kumulatif',
                                  safe_float((contract or {}).get('dibayar'))):
        pagu = safe_float(d.get('nilai'))
        d['dibayar_termin'] = dibayar_ke
        d['sisa_bayar_termin'] = max(0.0, pagu - dibayar_ke)
        d['status_dpp'], d['status_tone_dpp'] = _termin_status(
            d['cocok_status'], dibayar_ke, pagu, retensi=d['retensi_terpotong'])
    for d, dibayar_ke in _alokasi('kumulatif_ppn',
                                  safe_float((contract or {}).get('dibayar_ppn'))):
        pagu_ppn = safe_float(d.get('ppn'))
        d['dibayar_ppn_termin'] = dibayar_ke
        d['sisa_bayar_ppn_termin'] = max(0.0, pagu_ppn - dibayar_ke)
        d['status_ppn'], d['status_tone_ppn'] = _termin_status(
            d['cocok_status_ppn'], dibayar_ke, pagu_ppn)
    return out


def _termin_status(cocok_status, dibayar, pagu, retensi=0.0):
    """Label + tone kolom status termin (dipakai DPP dan PPN).

    Penagihan menjadi syarat pertama: termin yang belum tertagih penuh tidak
    bisa disebut lunas walau pembayarannya sudah menutup pagu. Pembayaran
    dibedakan tiga tingkat supaya "belum dibayar sama sekali" tidak tertukar
    dengan "baru dibayar sebagian".

    retensi: retensi yang sudah dipotong pada termin ini. Bila sisa bayar
    tinggal sebesar retensi, sisa itu memang SENGAJA ditahan (dibayar setelah
    masa retensi) — bukan pembayaran yang kurang, jadi labelnya 'Sisa Retensi'.
    """
    belum_dibayar = dibayar <= TERMIN_EPS
    lunas = pagu - dibayar <= TERMIN_EPS
    if cocok_status == 'belum':
        return 'Belum Ditagih', 'belum'
    if cocok_status == 'sebagian':
        if belum_dibayar:
            return 'Ditagih Sebagian', 'jalan'
        return 'Ditagih & Bayar Sebagian', 'jalan'
    if belum_dibayar:
        return 'Belum Dibayar', 'warn'
    if lunas:
        return 'Lunas', 'ok'
    # Sisa bayar tinggal sebesar retensi = sisa itu memang ditahan, bukan
    # kekurangan pembayaran. DPP saja (PPN tidak kena retensi → retensi=0).
    if retensi > 0 and (pagu - dibayar) - retensi <= TERMIN_EPS:
        return 'Sisa Retensi', 'retensi'
    return 'Bayar Sebagian', 'jalan'



# Toleransi Rp 1 untuk semua perbandingan nominal kontrak/termin (konsisten
# dengan EPS tabel: selisih floating point bukan temuan).
TERMIN_EPS = 1.0


def termin_progress(termins, tertagih):
    """Cocokkan nilai invoice yang sudah ditagih dengan jadwal termin kontrak.

    Inilah inti halaman Progress Kontrak: memastikan invoice yang masuk
    sejalan dengan termin yang disepakati di kontrak. Tanpa pencocokan ini
    pengguna hanya melihat tiga deret angka (Nilai Kontrak, Ditagih, Dibayar)
    dan harus menyimpulkan sendiri termin mana yang sudah ditagih.

    Cara kerja: termin dijalankan berurutan (sesuai urutan kontrak). Sebuah
    termin dianggap SUDAH DITAGIH bila nilai kumulatifnya masih tertutup oleh
    nilai invoice yang sudah masuk. Termin pertama yang melewati nilai itu
    adalah termin BERJALAN (sebagian tertagih); sisanya belum ditagih.

    Args:
        termins: hasil get_termins() atau enrich_termins(); nilai per termin
            dibaca dari key 'nilai'.
        tertagih: total HARGA (EXLD) invoice yang memakai nomor kontrak ini.

    Returns:
        dict:
          ada_jadwal   False bila kontrak tidak punya baris termin.
          jumlah       banyak termin.
          ditagih      jumlah termin yang sudah ditagih — penuh ATAU baru
                       sebagian (termin berjalan ikut dihitung).
          berjalan     label termin yang sedang berjalan (sebagian tertagih),
                       None bila tagihan tepat di batas termin.
          pagu         nilai kumulatif termin yang sudah ditagih penuh.
          persen_pagu  pagu / total termin x 100.
          selisih      tertagih - pagu. Hanya berarti saat status 'lebih'.
          status       lihat catatan di bawah.
          pesan        kalimat siap tampil yang menjelaskan kondisinya.

    Status:
        'tanpa_jadwal'  kontrak belum punya baris termin; tidak bisa dicocokkan.
        'belum'         belum ada invoice sama sekali.
        'pas'           tagihan tepat di batas termin.
        'berjalan'      tagihan menutup sebagian termin berikutnya. Ini NORMAL:
                        vendor menagih sebagian termin adalah hal biasa.
        'lebih'         tagihan melewati termin berikutnya secara penuh, jadi
                        jumlahnya tidak bisa dijelaskan oleh jadwal termin.
                        Inilah temuan yang layak diperiksa (mis. nilai termin
                        belum lengkap diimport, atau vendor menagih lebih cepat).
    """
    terms = list(termins or [])
    tertagih = safe_float(tertagih)

    if not terms:
        return {'ada_jadwal': False, 'jumlah': 0, 'ditagih': 0,
                'berjalan': None, 'pagu': 0.0, 'persen_pagu': 0.0,
                'selisih': 0.0, 'status': 'tanpa_jadwal',
                'pesan': 'Kontrak ini belum punya jadwal termin, jadi invoice '
                         'tidak bisa dicocokkan ke termin.'}

    nilai_termin = [safe_float(t.get('nilai')) for t in terms]
    total_nilai = sum(nilai_termin)

    # Jalan berurutan: berapa termin yang tertutup penuh, dan termin mana
    # (bila ada) yang baru tertagih sebagian.
    pagu = 0.0
    penuh = 0
    ditagih = 0
    berjalan = None
    for idx, nilai in enumerate(nilai_termin):
        if pagu + nilai <= tertagih + TERMIN_EPS:
            penuh += 1
            ditagih += 1
            pagu += nilai
            continue
        if tertagih > pagu + TERMIN_EPS:
            t = terms[idx]
            berjalan = t.get('label') or f"Termin {t.get('urutan_no') or idx + 1}"
            ditagih += 1   # termin ini sudah ditagih walau baru sebagian
        break

    persen_pagu = (pagu / total_nilai * 100) if total_nilai > 0 else 0.0
    # Tagihan yang menutup sebagian termin berikutnya itu NORMAL. Status
    # 'lebih' hanya untuk tagihan yang melewati SELURUH jadwal termin —
    # termin yang tertutup penuh sudah habis dikonsumsi loop di atas.
    if tertagih <= TERMIN_EPS:
        status = 'belum'
    elif tertagih <= pagu + TERMIN_EPS:
        status = 'pas'          # tepat di batas termin
    elif penuh < len(nilai_termin):
        status = 'berjalan'
    else:
        status = 'lebih'
    selisih = (tertagih - pagu) if status == 'lebih' else 0.0

    if status == 'belum':
        pesan = f"Belum ada invoice. {len(terms)} termin belum ditagih."
    elif status == 'lebih':
        pesan = (f"Tagihan Rp {tertagih:,.0f} melewati jadwal termin sebesar "
                 f"Rp {selisih:,.0f} — periksa nilai termin atau urutan tagihan.")
    elif status == 'berjalan':
        sisa_termin = pagu + nilai_termin[penuh] - tertagih
        pesan = (f"{ditagih} dari {len(terms)} termin sudah ditagih, "
                 f"terakhir baru sebagian. Termin berjalan: {berjalan} — "
                 f"kurang Rp {sisa_termin:,.0f} lagi untuk melunasi termin ini.")
    elif penuh >= len(terms):
        pesan = f"Semua {len(terms)} termin sudah ditagih penuh."
    else:
        pesan = (f"{ditagih} dari {len(terms)} termin sudah ditagih penuh, "
                 f"tepat di batas termin.")
    return {
        'ada_jadwal': True,
        'jumlah': len(terms),
        'ditagih': ditagih,
        'berjalan': berjalan,
        'pagu': pagu,
        'persen_pagu': persen_pagu,
        'selisih': selisih,
        'status': status,
        'pesan': pesan,
    }


def get_termin_progress_map(tertagih_by_id):
    """termin_progress untuk banyak kontrak sekaligus (dipakai halaman daftar).

    Daftar kontrak butuh pencocokan termin per baris; memanggil get_termins
    per kontrak berarti N+1 query. Di sini termin diambil dalam SATU query
    lalu dikelompokkan per contract_id.

    Args:
        tertagih_by_id: {contract_id: nilai tertagih (Σ HARGA EXLD)} — sudah
            dihitung oleh get_contracts, jadi tidak perlu query invoice lagi.

    Returns: {contract_id: dict hasil termin_progress(...)}
    """
    pairs = [(int(cid), safe_float(val))
             for cid, val in (tertagih_by_id or {}).items() if cid is not None]
    if not pairs:
        return {}
    ids = [cid for cid, _ in pairs]
    try:
        with _conn() as conn:
            conn.row_factory = _dict_factory
            marks = ','.join('?' * len(ids))
            termin_rows = conn.execute(
                f'SELECT * FROM vendor_contract_termin WHERE contract_id IN ({marks}) '
                'ORDER BY contract_id, urutan, id', ids).fetchall()
            contract_rows = conn.execute(
                f'SELECT id, metode_pembayaran, ppn_rate, total_dpp, nilai_kontrak '
                f'FROM vendor_contracts WHERE id IN ({marks})', ids).fetchall()
    except sqlite3.Error:
        # Tabel termin/kontrak belum dibuat — halaman tetap bisa dirender.
        return {cid: termin_progress([], 0) for cid in ids}

    by_contract = {}
    for row in termin_rows:
        by_contract.setdefault(row['contract_id'], []).append(row)
    contracts = {row['id']: row for row in contract_rows}

    return {cid: termin_progress(enrich_termins(by_contract.get(cid, []),
                                                contracts.get(cid)),
                                 tertagih)
            for cid, tertagih in pairs}


def upsert_contract(no_kontrak, vendor, project_id='', nilai_kontrak=0,
                    tgl_kontrak='', tgl_mulai='', tgl_selesai='', keterangan='',
                    tipe_pekerjaan='', item_pekerjaan='', metode_pembayaran='',
                    durasi_termin=0, tipe_kontrak='', metode_penetapan='',
                    ppn_rate=0, total_dpp=0, total_ppn=0, retensi_persen=0):
    """Insert-or-replace untuk import Excel.

    Nilai kontrak DIGANTI (bukan diakumulasi) karena satu file bisa berisi
    ulang kontrak yang sudah pernah diimport.
    Return (outcome, contract_id) dengan outcome 'inserted' | 'updated'.
    """
    key = _norm_kontrak(no_kontrak)
    if not key:
        return None, None
    with _conn() as conn:
        conn.row_factory = _dict_factory
        row = conn.execute(
            'SELECT id FROM vendor_contracts WHERE UPPER(TRIM(no_kontrak)) = ?',
            (key,)).fetchone()
        if row:
            conn.execute('''
                UPDATE vendor_contracts
                   SET vendor=?, project_id=?, nilai_kontrak=?,
                       tgl_kontrak=?, tgl_mulai=?, tgl_selesai=?, keterangan=?,
                       tipe_pekerjaan=?, item_pekerjaan=?, metode_pembayaran=?,
                       durasi_termin=?, tipe_kontrak=?, metode_penetapan=?,
                       ppn_rate=?, retensi_persen=?, total_dpp=?, total_ppn=?
                 WHERE id=?
             ''', (vendor.strip(), str(project_id or ''), nilai_kontrak,
                   tgl_kontrak, tgl_mulai, tgl_selesai, keterangan,
                   tipe_pekerjaan.strip(), item_pekerjaan.strip(),
                   metode_pembayaran.strip(), safe_float(durasi_termin),
                   tipe_kontrak.strip(), metode_penetapan.strip(),
                   safe_float(ppn_rate), safe_float(retensi_persen),
                   safe_float(total_dpp), safe_float(total_ppn), row['id']))
            conn.commit()
            return 'updated', row['id']
        cur = conn.execute('''
            INSERT INTO vendor_contracts (no_kontrak, vendor, project_id,
                                          nilai_kontrak, tgl_kontrak, tgl_mulai,
                                          tgl_selesai, keterangan, tipe_pekerjaan,
                                          item_pekerjaan, metode_pembayaran,
                                          durasi_termin, tipe_kontrak,
                                          metode_penetapan, ppn_rate,
                                          retensi_persen, total_dpp, total_ppn)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (no_kontrak.strip(), vendor.strip(), str(project_id or ''),
              nilai_kontrak, tgl_kontrak, tgl_mulai, tgl_selesai, keterangan,
              tipe_pekerjaan.strip(), item_pekerjaan.strip(),
              metode_pembayaran.strip(), safe_float(durasi_termin),
              tipe_kontrak.strip(), metode_penetapan.strip(), safe_float(ppn_rate),
              safe_float(retensi_persen), safe_float(total_dpp),
              safe_float(total_ppn)))
        conn.commit()
        return 'inserted', cur.lastrowid


def import_contracts(rows, project_id=None, replace=True, also_unbound=True):
    """Simpan hasil parse import Excel dalam SATU transaksi atomik.

    rows: list dict dari services.contract_excel.parse_contract_sheet.
    project_id: proyek yang di-import. Wajib diisi untuk mode 'replace'.
    replace: True (default) = ganti seluruh kontrak milik proyek terpilih
        (meniru pola Import Invoice: delete-per-proyek lalu insert ulang).
        False = mode upsert lama (per baris), untuk kompatibilitas.
    also_unbound: hanya berlaku saat replace=True. Bila True, kontrak legacy
        dengan project_id kosong yang nomornya TIDAK dipakai proyek lain ikut
        dihapus (membersihkan data lama yang belum terikat proyek).

    Return dict statistik:
        {'inserted', 'updated', 'deleted', 'deleted_termin', 'total_termin',
         'warnings', 'vendor_kosong', 'di_luar_excel', 'near_duplicate'}
    warnings    : total DPP termin != Nilai (DPP) kontrak, plus vendor kosong.
    di_luar_excel: kontrak di scope proyek yang TIDAK ada di file Excel
        (kandidat data lama/duplikat) — hanya DILAPORKAN, tidak dihapus otomatis.
    near_duplicate: pasangan kontrak 'mirip & vendor sama' (kemungkinan typo /
        duplikat legacy) — hanya DILAPORKAN.
    """
    inserted = updated = total_termin = vendor_kosong = 0
    deleted_contracts = deleted_termin = 0
    warn = []
    pid = str(project_id) if project_id not in (None, '') else None

    with _conn() as conn:
        conn.row_factory = _dict_factory

        # ── Langkah 1: autolink kontrak legacy (project_id kosong) yang nomornya
        #    PERSIS ada di file Excel → ikat ke proyek import. Ini mencegah
        #    kontrak lama "nyangkut" tanpa proyek lalu terhitung di scope lain.
        if pid is not None:
            for r in rows:
                key = _norm_kontrak(r.get('no_kontrak'))
                if not key:
                    continue
                conn.execute(
                    "UPDATE vendor_contracts SET project_id = ? "
                    "WHERE UPPER(TRIM(no_kontrak)) = ? "
                    "AND (project_id IS NULL OR project_id = '')",
                    (pid, key))

        # ── Langkah 2: mode replace → hapus seluruh kontrak proyek ini (+ termin).
        if replace and pid is not None:
            stat = _delete_contracts_by_project_conn(conn, pid, also_unbound)
            deleted_contracts = stat['contracts']
            deleted_termin = stat['termins']

        # ── Langkah 3: upsert setiap baris Excel.
        for r in rows:
            key = _norm_kontrak(r['no_kontrak'])
            if not key:
                continue
            existing = conn.execute(
                'SELECT id FROM vendor_contracts WHERE UPPER(TRIM(no_kontrak)) = ?',
                (key,)).fetchone()
            if existing:
                cid = existing['id']
                conn.execute('''
                    UPDATE vendor_contracts
                       SET vendor=?, project_id=?, nilai_kontrak=?,
                           tgl_kontrak=?, tgl_mulai=?, tgl_selesai=?, keterangan=?,
                           tipe_pekerjaan=?, item_pekerjaan=?, metode_pembayaran=?,
                           durasi_termin=?, tipe_kontrak=?, metode_penetapan=?,
                           ppn_rate=?, retensi_persen=?, total_dpp=?, total_ppn=?, prioritas=?
                     WHERE id=?
                 ''', (r['vendor'].strip(), str(r.get('project_id') or pid or ''),
                       r['nilai_kontrak'], r.get('tgl_kontrak', ''),
                       r.get('tgl_mulai', ''), r.get('tgl_selesai', ''),
                       r.get('keterangan', ''), r.get('tipe_pekerjaan', '').strip(),
                       r.get('item_pekerjaan', '').strip(),
                       r.get('metode_pembayaran', '').strip(),
                       safe_float(r.get('durasi_termin', 0)),
                       r.get('tipe_kontrak', '').strip(),
                       r.get('metode_penetapan', '').strip(),
                       _ppn_or_none(r.get('ppn_rate')),
                       safe_float(r.get('retensi_persen', 0)),
                       safe_float(r.get('total_dpp', 0)),
                       _ppn_or_none(r.get('total_ppn')),
                       int(r.get('prioritas') or 0), cid))
                updated += 1
            else:
                cur = conn.execute('''
                    INSERT INTO vendor_contracts (no_kontrak, vendor, project_id,
                          nilai_kontrak, tgl_kontrak, tgl_mulai, tgl_selesai,
                          keterangan, tipe_pekerjaan, item_pekerjaan,
                          metode_pembayaran, durasi_termin, tipe_kontrak,
                          metode_penetapan, ppn_rate, retensi_persen, total_dpp,
                          total_ppn, prioritas)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (r['no_kontrak'].strip(), r['vendor'].strip(),
                      str(r.get('project_id') or pid or ''), r['nilai_kontrak'],
                      r.get('tgl_kontrak', ''), r.get('tgl_mulai', ''),
                      r.get('tgl_selesai', ''), r.get('keterangan', ''),
                      r.get('tipe_pekerjaan', '').strip(),
                      r.get('item_pekerjaan', '').strip(),
                      r.get('metode_pembayaran', '').strip(),
                      safe_float(r.get('durasi_termin', 0)),
                      r.get('tipe_kontrak', '').strip(),
                      r.get('metode_penetapan', '').strip(),
                      _ppn_or_none(r.get('ppn_rate')),
                      safe_float(r.get('retensi_persen', 0)),
                      safe_float(r.get('total_dpp', 0)),
                      _ppn_or_none(r.get('total_ppn')),
                      int(r.get('prioritas') or 0)))
                cid = cur.lastrowid
                inserted += 1

            # Ganti termin kontrak (delete-then-insert) dalam transaksi yang sama.
            conn.execute('DELETE FROM vendor_contract_termin WHERE contract_id = ?',
                         (cid,))
            termins = r.get('termins') or []
            for i, t in enumerate(termins, start=1):
                conn.execute('''
                    INSERT INTO vendor_contract_termin
                        (contract_id, urutan, label, persen, nilai, ppn_nilai,
                         tgl_termin, durasi_termin)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ''', (cid, i, (t.get('label') or '').strip(),
                      safe_float(t.get('persen')), safe_float(t.get('nilai')),
                      safe_float(t.get('ppn_nilai')),
                      (t.get('tgl_termin') or '').strip(),
                      safe_float(t.get('durasi_termin'))))
            total_termin += len(termins)

            # Isi nilai_kontrak bila kosong (jangan timpa nilai Excel).
            total_nilai = sum(safe_float(t.get('nilai')) for t in termins)
            if total_nilai > 0:
                conn.execute(
                    'UPDATE vendor_contracts SET nilai_kontrak = ? '
                    'WHERE id = ? AND (nilai_kontrak IS NULL OR nilai_kontrak = 0)',
                    (total_nilai, cid))

            # Validasi ringan: total DPP termin vs Nilai (DPP) kontrak.
            nilai_ref = safe_float(r.get('total_dpp')) or safe_float(r['nilai_kontrak'])
            if nilai_ref > 0 and total_nilai > 0 and abs(total_nilai - nilai_ref) > 1:
                warn.append(f"{r['no_kontrak']} — termin {total_nilai:,.0f} "
                            f"vs nilai DPP {nilai_ref:,.0f} "
                            f"(selisih {total_nilai - nilai_ref:+,.0f})")

            # Kontrak tanpa Nama Vendor di Excel: tetap diimport (data termin &
            # nilai tetap tersimpan), tapi dilaporkan agar pengguna melengkapi
            # nama vendor di Detail Kontrak. TIDAK diisi placeholder buatan.
            if not (r.get('vendor') or '').strip() or r.get('vendor_kosong'):
                vendor_kosong += 1
                warn.append(f"{r['no_kontrak']} — Nama Vendor kosong di Excel, "
                            f"lengkapi di Detail Kontrak")

        conn.commit()

        # ── Laporan: kontrak di scope proyek import yang TIDAK ada di file Excel
        #    (kandidat data lama/duplikat). Discope ke proyek import agar tidak
        #    melaporkan kontrak milik proyek lain.
        excel_keys = {_norm_kontrak(r['no_kontrak']) for r in rows
                      if _norm_kontrak(r['no_kontrak'])}
        di_luar = []
        near_dup = []
        if pid is not None:
            db_rows = conn.execute(
                'SELECT id, no_kontrak, vendor, project_id FROM vendor_contracts '
                'ORDER BY no_kontrak').fetchall()
            # Nomor + vendor kontrak yang ADA di file Excel (untuk cek kemiripan).
            excel_index = []
            for r in rows:
                k = _norm_kontrak(r.get('no_kontrak'))
                if k:
                    excel_index.append((k, (r.get('vendor') or '').strip(),
                                        (r.get('no_kontrak') or '').strip()))
            scope = [row for row in db_rows
                     if str(row.get('project_id') or '') in (pid, '')]
            for row in scope:
                k = _norm_kontrak(row['no_kontrak'])
                if k in excel_keys:
                    continue
                v = (row['vendor'] or '').strip() or '(vendor kosong)'
                di_luar.append(f"{row['no_kontrak']} ({v})")
                # Cek kemungkinan duplikat legacy: mirip & vendor sama.
                for kk, ev, eno in excel_index:
                    if not ev or not (row['vendor'] or '').strip():
                        continue
                    if _norm_vendor(ev) != _norm_vendor(row['vendor']):
                        continue
                    if _sim_kontrak(k, kk) >= SIMILARITY_THRESHOLD:
                        near_dup.append(
                            f"{row['no_kontrak']} ({v}) mirip dengan "
                            f"{eno} di file Excel")
                        break

    _recalc_percent_all()
    return {'inserted': inserted, 'updated': updated,
            'deleted': deleted_contracts, 'deleted_termin': deleted_termin,
            'total_termin': total_termin, 'warnings': warn,
            'vendor_kosong': vendor_kosong, 'di_luar_excel': di_luar,
            'near_duplicate': near_dup}


def _delete_contracts_by_project_conn(conn, project_id, also_unbound=False):
    """Varian delete-per-proyek yang memakai koneksi yang sudah terbuka.

    Dipakai di dalam transaksi import agar delete + insert atomik.
    Return {'contracts', 'termins'}.
    """
    pid = str(project_id)
    conn.row_factory = _dict_factory
    rows = conn.execute(
        'SELECT id, no_kontrak, project_id FROM vendor_contracts').fetchall()

    other_nos = set()
    if also_unbound:
        other_nos = {
            _norm_kontrak(r.get('no_kontrak'))
            for r in conn.execute(
                'SELECT no_kontrak FROM vendor_contracts WHERE '
                "project_id IS NOT NULL AND project_id <> '' AND project_id <> ?",
                (pid,)).fetchall()
        }

    ids_to_delete = []
    for r in rows:
        p = str(r.get('project_id') or '')
        if p == pid:
            ids_to_delete.append(r['id'])
        elif also_unbound and p == '' and _norm_kontrak(r.get('no_kontrak')) not in other_nos:
            ids_to_delete.append(r['id'])

    if not ids_to_delete:
        return {'contracts': 0, 'termins': 0}

    placeholders = ','.join('?' for _ in ids_to_delete)
    tcur = conn.execute(
        f'DELETE FROM vendor_contract_termin WHERE contract_id IN ({placeholders})',
        ids_to_delete)
    termins_deleted = tcur.rowcount
    ccur = conn.execute(
        f'DELETE FROM vendor_contracts WHERE id IN ({placeholders})',
        ids_to_delete)
    contracts_deleted = ccur.rowcount
    return {'contracts': contracts_deleted, 'termins': termins_deleted}


def preview_import_impact(rows, project_id, also_unbound=True):
    """Hitung dampak import 'replace' TANPA mengubah data (untuk konfirmasi).

    Return dict:
        replace   : jumlah kontrak proyek ini yang akan diganti/dihapus.
        delete    : jumlah kontrak legacy (project_id kosong) yang ikut dihapus.
        excel_only: jumlah nomor unik di file Excel.
        new_only  : jumlah nomor di Excel yang belum ada di registri.
    """
    pid = str(project_id)
    excel_keys = {_norm_kontrak(r['no_kontrak']) for r in rows
                  if _norm_kontrak(r['no_kontrak'])}
    with _conn() as conn:
        conn.row_factory = _dict_factory
        db_rows = conn.execute(
            'SELECT id, no_kontrak, project_id FROM vendor_contracts').fetchall()
        other_nos = set()
        if also_unbound:
            other_nos = {
                _norm_kontrak(r.get('no_kontrak'))
                for r in conn.execute(
                    'SELECT no_kontrak FROM vendor_contracts WHERE '
                    "project_id IS NOT NULL AND project_id <> '' AND project_id <> ?",
                    (pid,)).fetchall()
            }

    replace = 0
    legacy_delete = 0
    existing_all = set()
    for r in db_rows:
        k = _norm_kontrak(r.get('no_kontrak'))
        if k:
            existing_all.add(k)
        p = str(r.get('project_id') or '')
        if p == pid:
            replace += 1
        elif also_unbound and p == '' and k not in other_nos:
            legacy_delete += 1
    return {
        'replace': replace,
        'delete': legacy_delete,
        'excel_only': len(excel_keys),
        'new_only': len(excel_keys - existing_all),
    }


# ── Utilitas mirip (dipakai untuk laporan duplikat legacy) ────────────────
SIMILARITY_THRESHOLD = 0.90


def _sim_kontrak(a, b):
    """Kemiripan dua nomor kontrak (case-insensitive), 0..1."""
    from difflib import SequenceMatcher
    return SequenceMatcher(None, str(a or '').upper(),
                           str(b or '').upper()).ratio()


def _norm_vendor(name):
    """Normalisasi nama vendor (konsisten dgn verification._normalize_rekanan).

    Handles "PT. ABC" == "PT ABC" (dot after prefix anywhere via word boundary),
    collapses whitespace, strips trailing punctuation. Cocokkan vendor invoice
    dengan vendor kontrak yang ditandai prioritas tanpa terlewat karena variasi
    penulisan titik.
    """
    if not name:
        return ''
    s = str(name).lower().strip()
    s = re.sub(r'\s+', ' ', s)
    s = re.sub(r'\b(pt|cv|ud|pd)\.\s*', r'\1 ', s)
    s = s.strip(' .,-;:')
    return s


def _recalc_percent_all():
    """Isi persen kosong dari nilai untuk SEMUA termin (sekali, setelah import)."""
    with _conn() as conn:
        conn.row_factory = _dict_factory
        rows = conn.execute(
            'SELECT id, contract_id, persen, nilai FROM vendor_contract_termin '
            'ORDER BY contract_id, urutan').fetchall()
    totals = {}
    for r in rows:
        totals[r['contract_id']] = totals.get(r['contract_id'], 0.0) + (r['nilai'] or 0.0)
    update = []
    for r in rows:
        if not r['persen'] and r['nilai'] and totals.get(r['contract_id'], 0) > 0:
            update.append((r['nilai'] / totals[r['contract_id']] * 100, r['id']))
    if update:
        with _conn() as conn:
            conn.executemany('UPDATE vendor_contract_termin SET persen = ? WHERE id = ?',
                             update)
            conn.commit()


# ---------------------------------------------------------------------------
# INVOICE PER KONTRAK
# ---------------------------------------------------------------------------

def get_contract_invoices(no_kontrak):
    """Daftar invoice yang memakai nomor kontrak ini (exact match).

    Baris ter-exclude tetap ditampilkan (dengan flag 'excluded') agar bisa
    diaudit, tetapi tidak ikut agregasi KPI kontrak.
    """
    key = _norm_kontrak(no_kontrak)
    out = []
    seen = set()
    for r in _fetch_invoice_rows():
        if _norm_kontrak(r.get('no_kontrak')) != key:
            continue
        inv = _invoice_identity(r)
        rekan = (r.get('rekanan') or '').strip()
        dedup_key = _dedup_key(r)
        is_dup = dedup_key in seen
        seen.add(dedup_key)
        out.append({
            '_row': r.get('_row'),
            'rekanan': rekan,
            'no_invoice': inv,
            'excluded': is_excluded_values(r.get('kategori'), rekan),
            'tgl_terima': r.get('tgl_terima') or '',
            'jth_tempo': r.get('jth_tempo') or '',
            'tgl_inv': r.get('tgl_inv') or '',
            'deskripsi': r.get('deskripsi') or '',
            'kode_biaya': r.get('kode_biaya') or '',
            'harga': 0.0 if is_dup else safe_float(r.get('harga')),
            'total': 0.0 if is_dup else safe_float(r.get('total')),
            'pot_pph': safe_float(r.get('pot_pph')),
            # Potongan retensi (kolom asli "POT. RETENSI"). Sama seperti
            # pot_pph, ini informasi per baris invoice, tidak ikut agregasi.
            'pot_retensi': safe_float(r.get('pot_retensi')),
            # Nilai PPN = kolom PPN (sama dengan Daftar Invoice); duplikat di-nol-kan.
            'nilai_ppn': 0.0 if is_dup else _invoice_ppn(r),
            'bayar': safe_float(r.get('bayar')),
            'bayar_ppn': safe_float(r.get('bayar_ppn')),
            # Tanggal pembayaran per baris invoice (kolom asli "TGL BAYAR
            # DPP" / "TGL BAYAR PPN"). Informasi saja, tidak ikut agregasi.
            'tgl_bayar_dpp': r.get('tgl_bayar_dpp') or '',
            'tgl_bayar_ppn': r.get('tgl_bayar_ppn') or '',
            'volume': r.get('volume') or '',
            'status_dpp': r.get('status_dpp') or '',
            'project_id': r.get('project_id') or '',
            'dup': is_dup,
        })
    return out


def _linked_invoice_counts(project_id, known_keys):
    """Jumlah invoice terhubung kontrak: belum lunas & jatuh tempo.

    Belum lunas = sisa DPP > 0 (HARGA (EXLD) - PEMBAYARAN DPP).
    Jatuh tempo = belum lunas dan JTH TEMPO <= hari ini.
    Dedup per (rekanan, invoice efektif) — sighting ganda tidak dihitung dua kali.
    Baris ter-exclude (Exclude Invoice) tidak dihitung.
    """
    from constants import parse_date
    import datetime as _dt
    today = _dt.date.today()
    belum = jatuh = 0
    seen = set()
    for r in _fetch_invoice_rows(project_id):
        if _norm_kontrak(r.get('no_kontrak')) not in known_keys:
            continue
        if is_excluded_values(r.get('kategori'), r.get('rekanan')):
            continue
        dk = _dedup_key(r)
        if dk in seen:
            continue
        seen.add(dk)
        sisa = safe_float(r.get('harga')) - safe_float(r.get('bayar'))
        if sisa <= 0.005:
            continue
        belum += 1
        jth = parse_date((r.get('jth_tempo') or '').strip())
        if jth and jth.date() <= today:
            jatuh += 1
    return belum, jatuh


def get_summary(project_id=None, tipe_kontrak=None, hanya_prioritas=False):
    """Ringkasan untuk KPI halaman daftar kontrak.

    KPI = Σ Total DPP / Total PPN per kontrak, memakai basis yang SAMA dengan
    kolom tabel (c.nilai_dpp / c.nilai_ppn dari get_contracts). Ini penting:
    kontrak yang kolom "Total DPP"-nya kosong di Excel memakai fallback
    nilai_kontrak, dan kontrak tanpa Total PPN memakai DPP x ppn_rate. Bila
    KPI memakai total_dpp/total_ppn mentah, jumlah KPI akan berbeda dari
    jumlah kolom yang terlihat pengguna.
    """
    contracts = get_contracts(project_id, tipe_kontrak, hanya_prioritas)
    total_dpp = sum(safe_float(c.get('nilai_dpp')) for c in contracts)
    total_ppn = sum(safe_float(c.get('nilai_ppn')) for c in contracts)
    total_tertagih = sum(float(c.get('tertagih') or 0) for c in contracts)
    total_tertagih_ppn = sum(float(c.get('tertagih_ppn') or 0) for c in contracts)
    # Pembayaran — DPP dan PPN selalu dipisah, tidak pernah digabung.
    total_dibayar = sum(float(c.get('dibayar') or 0) for c in contracts)
    total_dibayar_ppn = sum(float(c.get('dibayar_ppn') or 0) for c in contracts)
    # TIGA angka sisa yang berbeda dan tidak boleh tertukar:
    #   total_belum_ditagih  = Σ (dpp - tertagih)      -> pekerjaan belum ditagih
    #   total_sisa_hutang    = Σ max(0, tertagih-dibayar) -> utang tagihan nyata
    #   total_sisa_dpp       = Σ (dpp - dibayar)       -> jumlah keduanya
    # total_sisa_dpp sengaja TETAP = belum_ditagih + sisa_hutang supaya angka
    # lama (dan KPI yang sudah dilaporkan) tidak berubah; yang berubah hanya
    # cara halaman memecahnya menjadi dua kolom.
    total_belum_ditagih = sum(float(c.get('sisa_kontrak') or 0) for c in contracts)
    total_belum_ditagih_ppn = sum(float(c.get('sisa_ppn') or 0) for c in contracts)
    total_sisa_hutang = sum(float(c.get('sisa_hutang') or 0) for c in contracts)
    total_sisa_hutang_ppn = sum(float(c.get('sisa_hutang_ppn') or 0)
                                for c in contracts)
    total_sisa_dpp = sum(float(c.get('sisa_tagihan') or 0) for c in contracts)
    total_sisa_ppn = sum(float(c.get('sisa_tagihan_ppn') or 0) for c in contracts)
    # Retensi yang sudah ditahan = bagian dari total_sisa_hutang, BUKAN
    # tambahan. Ditampilkan terpisah supaya KPI Sisa Hutang tidak terbaca
    # sebagai "semua utang menunggu bayar" padahal sebagian ditahan.
    total_retensi = sum(float(c.get('retensi') or 0) for c in contracts)
    total_belum_dibayar = total_sisa_hutang
    total_belum_dibayar_ppn = total_sisa_hutang_ppn
    # Hitungan kontrak untuk konteks KPI "Sisa Hutang": berapa kontrak yang
    # benar-benar masih punya utang (utang > 0) vs sudah lunas (sudah ditagih
    # tapi tak ada sisa). Ini yang membuat angka Rupiah jadi actionable.
    kontrak_ada_utang = sum(1 for c in contracts
                            if float(c.get('sisa_hutang') or 0) > 0)
    kontrak_ada_utang_ppn = sum(1 for c in contracts
                                if float(c.get('sisa_hutang_ppn') or 0) > 0)
    kontrak_ditagih_lunas = sum(
        1 for c in contracts
        if float(c.get('tertagih') or 0) > 0
        and float(c.get('sisa_hutang') or 0) <= 0)
    kontrak_ditagih_lunas_ppn = sum(
        1 for c in contracts
        if float(c.get('tertagih_ppn') or 0) > 0
        and float(c.get('sisa_hutang_ppn') or 0) <= 0)
    known_keys = {_norm_kontrak(c.get('no_kontrak')) for c in contracts}
    belum_lunas, jatuh_tempo = _linked_invoice_counts(project_id, known_keys)
    belum = sum(1 for c in contracts if c.get('status_invoice') == 'Belum Ada Invoice')
    ada = sum(1 for c in contracts if c.get('status_invoice') == 'Ada Invoice')
    return {
        'total_kontrak': len(contracts),
        'total_dpp': total_dpp,
        'total_ppn': total_ppn,
        'total_tertagih': total_tertagih,
        'total_tertagih_ppn': total_tertagih_ppn,
        'total_sisa': total_dpp - total_tertagih,
        'total_dibayar': total_dibayar,
        'total_dibayar_ppn': total_dibayar_ppn,
        'total_sisa_dpp': total_sisa_dpp,
        'total_sisa_ppn': total_sisa_ppn,
        'total_sisa_hutang': total_sisa_hutang,
        'total_sisa_hutang_ppn': total_sisa_hutang_ppn,
        'total_belum_ditagih': total_belum_ditagih,
        'total_belum_ditagih_ppn': total_belum_ditagih_ppn,
        'total_belum_dibayar': total_belum_dibayar,
        'total_belum_dibayar_ppn': total_belum_dibayar_ppn,
        'total_retensi': total_retensi,
        'kontrak_ada_utang': kontrak_ada_utang,
        'kontrak_ada_utang_ppn': kontrak_ada_utang_ppn,
        'kontrak_ditagih_lunas': kontrak_ditagih_lunas,
        'kontrak_ditagih_lunas_ppn': kontrak_ditagih_lunas_ppn,
        'belum_lunas': belum_lunas,
        'jatuh_tempo': jatuh_tempo,
        'belum_invoice': belum,
        'ada_invoice': ada,
    }


def get_unmatched_contract_nos(project_id=None):
    """Nomor kontrak di tabel hutang yang TIDAK ada di registri kontrak.

    Berguna untuk memastikan registri procurement lengkap.
    """
    known = set()
    for c in get_contracts('all'):
        known.add(_norm_kontrak(c.get('no_kontrak')))
    import db_ignore
    ignored_vendors = db_ignore.get_ignored_vendor_set()
    missing = {}
    for r in _fetch_invoice_rows(project_id):
        if db_ignore.normalize_vendor(r.get('rekanan')) in ignored_vendors:
            continue
        if is_excluded_values(r.get('kategori'), r.get('rekanan')):
            continue
        key = _norm_kontrak(r.get('no_kontrak'))
        if key and key not in known:
            slot = missing.setdefault(key, {'no_kontrak': (r.get('no_kontrak') or '').strip(),
                                            'rekanan': (r.get('rekanan') or '').strip(),
                                            'jumlah': 0})
            slot['jumlah'] += 1
    return sorted(missing.values(), key=lambda x: x['no_kontrak'])
