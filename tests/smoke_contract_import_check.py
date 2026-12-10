# -*- coding: utf-8 -*-
"""Smoke check: import Kontrak Excel (parser services/contract_excel.py).

Fokus: file procurement nyata "docs/Rekap Kontrak Vendor Procurement Only.xlsx"
memakai header "Tgl Kontrak Mulai" (bukan "Tgl Kontrak"). Regresi pernah
membuat kolom tanggal kontrak tidak terbaca (tgl_kontrak kosong). Skrip ini
memastikan:
  1. File nyata diparse: tgl_kontrak terisi untuk SEMUA kontrak.
  2. Format lama (docs/Template Kontrak Vendor.xlsx) tetap dikenali.
  3. Template yang di-download strukturnya identik dgn file nyata dan
     header-nya bisa di-round-trip (generate -> parse) dengan tanggal utuh.

Run:  python smoke_contract_import_check.py
Read-only: hanya membaca file di docs/ dan workbook in-memory.
"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import openpyxl

from services import contract_excel as ce

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _parse(path):
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[ce.detect_contract_sheet(wb)]
    res = ce.parse_contract_sheet(ws, project_id='1')
    wb.close()
    return res


# --- 1. File procurement nyata: tgl_kontrak WAJIB terisi semua -------------
# Nama berkas bisa berubah saat pengguna memperbarui dokumen; terima keduanya.
real = next((p for p in (
    os.path.join(ROOT, 'docs', 'Rekap Kontrak Vendor Procurement Only.xlsx'),
    os.path.join(ROOT, 'docs', 'Rekap Kontrak Vendor Procurement.xlsx'),
) if os.path.exists(p)), None)
assert real, 'file procurement nyata tidak ditemukan di docs/'
rows, imported, skipped = _parse(real)
assert rows, 'tidak ada kontrak terbaca dari file nyata'
n_tgl = sum(1 for r in rows if r['tgl_kontrak'])
n_selesai = sum(1 for r in rows if r['tgl_selesai'])
assert n_tgl == len(rows), (
    f'regresi: tgl_kontrak terisi {n_tgl}/{len(rows)} — header '
    f'"Tgl Kontrak Mulai" tidak dikenali parser')
assert n_selesai == len(rows), f'tgl_selesai terisi {n_selesai}/{len(rows)}'
assert all(r['vendor'] for r in rows), 'ada kontrak tanpa vendor di file nyata'
print(f'[1] file nyata OK: {len(rows)} kontrak, {imported} baris, '
      f'tgl_kontrak {n_tgl}/{len(rows)}, tgl_selesai {n_selesai}/{len(rows)}')

# --- 2. Format lama tetap dikenali (tidak regresi) -------------------------
legacy = os.path.join(ROOT, 'docs', 'Template Kontrak Vendor.xlsx')
if os.path.exists(legacy):
    rows_l, imported_l, _ = _parse(legacy)
    assert rows_l, 'format lama tidak terbaca'
    n_tgl_l = sum(1 for r in rows_l if r['tgl_kontrak'])
    assert n_tgl_l == len(rows_l), (
        f'regresi format lama: tgl_kontrak {n_tgl_l}/{len(rows_l)}')
    print(f'[2] format lama OK: {len(rows_l)} kontrak, '
          f'tgl_kontrak {n_tgl_l}/{len(rows_l)}')
else:
    print('[2] file format lama tidak ada, dilewati')

# --- 3. Template download identik dgn file nyata + round-trip --------------
import app as appmod  # noqa: E402  (butuh sys.path di atas)

app = appmod.app
with app.test_request_context('/'):
    from controllers.contract_bp import import_template
    resp = import_template()
    resp.direct_passthrough = False
    data = resp.get_data()

wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
assert 'Kontrak Vendor' in wb.sheetnames, 'sheet "Kontrak Vendor" hilang'
ws = wb['Kontrak Vendor']

# Header template harus sama persis dgn file nyata (23 kolom fungsional).
wb_real = openpyxl.load_workbook(real, data_only=True)
ws_real = wb_real['Kontrak PO Vendor']
hdr_tpl = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
hdr_real = [ws_real.cell(row=1, column=c).value
            for c in range(1, 24)]  # file nyata: 23 kolom fungsional pertama
assert hdr_tpl == hdr_real, (
    'header template download tidak sama dengan file procurement nyata:\n'
    f'  template: {hdr_tpl}\n  nyata   : {hdr_real}')

# Semua field wajib parser harus dikenali dari header template.
_, cmap = ce._find_header(ws)
required = {'no_kontrak', 'vendor', 'nilai', 'tgl_kontrak', 'tgl_selesai',
            'termin', 'termin_persen', 'termin_nilai', 'ppn_nilai',
            'total_dpp', 'total_ppn', 'ppn_rate', 'metode_pembayaran',
            'durasi_termin', 'metode_penetapan', 'tipe_kontrak', 'prioritas'}
missing = required - set(cmap)
assert not missing, f'header template tidak dikenali parser: {missing}'

# Round-trip: salin baris contoh sheet Petunjuk -> sheet Kontrak Vendor,
# pastikan tanggal kontrak tetap terbaca.
guide = wb['Petunjuk']
hdr_row = next(rr for rr in range(1, guide.max_row + 1)
               if 'No PO' in [guide.cell(row=rr, column=c).value
                              for c in range(1, guide.max_column + 1)])
wb2 = openpyxl.Workbook()
ws2 = wb2.active
ws2.title = 'Kontrak Vendor'
for c in range(1, 24):
    ws2.cell(row=1, column=c, value=guide.cell(row=hdr_row, column=c).value)
r2 = 2
for rr in range(hdr_row + 1, guide.max_row + 1):
    vals = [guide.cell(row=rr, column=c).value for c in range(1, 24)]
    if all(v in (None, '') for v in vals):
        continue
    for c, v in enumerate(vals, 1):
        ws2.cell(row=r2, column=c, value=v)
    r2 += 1
rows_rt, _, _ = ce.parse_contract_sheet(ws2, project_id='1')
assert rows_rt, 'round-trip template tidak menghasilkan kontrak'
assert all(r['tgl_kontrak'] for r in rows_rt), (
    'round-trip: tgl_kontrak kosong — template contoh tidak konsisten')
assert all('durasi_termin' in t for r in rows_rt for t in r['termins']), (
    'round-trip: termin tidak membawa durasi_termin')
assert any(r.get('prioritas') == 1 for r in rows_rt), (
    'round-trip: kolom Prioritas template tidak terbaca')
print(f'[3] template download OK: {len(hdr_tpl)} kolom identik, '
      f'round-trip {len(rows_rt)} kontrak tanggal utuh')

# --- 4. Kolom Prioritas (penanda vendor prioritas) --------------------------
wb_p = openpyxl.Workbook()
ws_p = wb_p.active
ws_p.append(['No', 'Prioritas', 'No PO', 'Vendor', 'Nilai Kontrak'])
ws_p.append([1, '*', 'PO-PRIO', 'PT PRIORITAS', 1000])
ws_p.append([2, '', 'PO-BIASA', 'PT BIASA', 2000])
rows_p, _, _ = ce.parse_contract_sheet(ws_p, project_id='1')
flag = {r['no_kontrak']: r.get('prioritas') for r in rows_p}
assert flag.get('PO-PRIO') == 1, f'kolom Prioritas "*" tidak terbaca: {flag}'
assert flag.get('PO-BIASA') == 0, f'kolom Prioritas kosong bukan 0: {flag}'
print(f'[4] kolom Prioritas OK: {flag}')

# --- 5. PPN 0% di Excel vs kolom PPN kosong --------------------------------
# 0 = kontrak memang tidak dikenai PPN (jangan diperingatkan),
# None = kolomnya belum diisi (boleh diperingatkan "PPN Kontrak belum diisi").
import db_contract  # noqa: E402
import shutil  # noqa: E402
import sqlite3  # noqa: E402
import tempfile  # noqa: E402

wb_n = openpyxl.Workbook()
ws_n = wb_n.active
ws_n.append(['No PO', 'Vendor', 'Nilai Kontrak', 'PPN (%)', 'Total PPN'])
ws_n.append(['PO-PPN-0', 'PT NOL', 1000000, '0%', 0])
ws_n.append(['PO-PPN-KOSONG', 'PT KOSONG', 2000000, '', ''])
rows_n, _, _ = ce.parse_contract_sheet(ws_n, project_id='1')
by_no = {r['no_kontrak']: r for r in rows_n}
n0, nk = by_no['PO-PPN-0'], by_no['PO-PPN-KOSONG']
assert n0['ppn_rate'] == 0 and n0['total_ppn'] == 0, f'PPN 0% salah: {n0}'
assert nk['ppn_rate'] is None and nk['total_ppn'] is None, \
    f'PPN kosong harus None, bukan 0: {nk}'
assert db_contract._ppn_or_none(None) is None, 'None berubah jadi angka'
assert db_contract._ppn_or_none(0) == 0, 'PPN 0 ikut dianggap kosong'
print('[5] PPN 0% vs kosong OK: 0 tetap 0, sel kosong jadi None')

# --- 6. Halaman: PPN 0% maupun kosong sama-sama 0,0% tanpa peringatan ------
client = app.test_client()
with client.session_transaction() as s:
    s['authed'] = True
NOTE = 'PPN Kontrak belum diisi'
jasa = client.get('/kontrak/?tipe=Jasa').get_data(as_text=True)
assert NOTE not in jasa, 'kontrak PPN 0% masih diberi peringatan belum diisi'

tmpdir = tempfile.mkdtemp()
orig_db = db_contract.DB_FILE
try:
    copy_db = os.path.join(tmpdir, 'copy.db')
    shutil.copy(orig_db, copy_db)
    db_contract.DB_FILE = copy_db
    con = sqlite3.connect(copy_db)
    cur = con.execute(
        'UPDATE vendor_contracts SET total_ppn = NULL, ppn_rate = NULL '
        'WHERE UPPER(TRIM(no_kontrak)) = ?', ('016/SPMK/NK-WIKA/SINTONG/04/2026',))
    assert cur.rowcount == 1, 'kontrak uji tidak ditemukan di salinan DB'
    con.commit()
    con.close()
    jasa_null = client.get('/kontrak/?tipe=Jasa').get_data(as_text=True)
    assert NOTE not in jasa_null, 'PPN kosong (NULL) masih diberi peringatan'
finally:
    db_contract.DB_FILE = orig_db
    shutil.rmtree(tmpdir, ignore_errors=True)
print('[6] halaman OK: PPN 0% / kosong tampil 0,0% tanpa peringatan')

# --- 7. "Data Mulai dari Baris": header tidak harus di baris 1 --------------
wb_s = openpyxl.Workbook()
ws_s = wb_s.active
ws_s.append(['REKAP KONTRAK VENDOR'])
ws_s.append([])
ws_s.append(['Catatan: data per 2026'])
ws_s.append([])
ws_s.append(['No PO', 'Vendor', 'Nilai Kontrak'])
ws_s.append(['PO-MULAI-5', 'PT BARIS LIMA', 1000])
rows_s, _, _ = ce.parse_contract_sheet(ws_s, project_id='1', start_row=5)
assert [r['no_kontrak'] for r in rows_s] == ['PO-MULAI-5'], \
    f'header baris 5 tidak terbaca dgn start_row=5: {rows_s}'
rows_s_def, _, _ = ce.parse_contract_sheet(ws_s, project_id='1')
assert [r['no_kontrak'] for r in rows_s_def] == ['PO-MULAI-5'], \
    'header baris 5 gagal saat start_row default'
rows_s_fb, _, _ = ce.parse_contract_sheet(ws2, project_id='1', start_row=5)
assert rows_s_fb, 'start_row=5 membuat header di baris 1 tidak terbaca (cadangan gagal)'
print('[7] Data Mulai dari Baris OK: header baris 5 terbaca, start_row besar tetap aman')

print('ALL CHECKS PASSED')
