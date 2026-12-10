# -*- coding: utf-8 -*-
"""Smoke check: keterangan Retensi di halaman Progress Inv. Kontrak & Detail.

Retensi (kolom POT. RETENSI) adalah uang yang ditahan dari tagihan, jadi
angkanya bagian dari Sisa Hutang (DPP) — bukan utang tambahan. Yang diuji:
  1. Total retensi per kontrak = jumlah POT. RETENSI baris invoice-nya
     (baris duplikat tidak dihitung dua kali, baris ter-exclude dibuang).
  2. Halaman daftar menampilkan "termasuk retensi <angka>" hanya untuk
     kontrak yang punya retensi, dan KPI memuat totalnya.
  3. Halaman detail menampilkan total yang sama di KPI + Status Penagihan.
Read-only terhadap data nyata.

Run:  python tests/smoke_contract_retensi_check.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as appmod
import db_contract

client = appmod.app.test_client()
with client.session_transaction() as s:
    s['authed'] = True


def rp(v):
    """Format rupiah sama dengan filter `money` (pemisah ribuan titik)."""
    return f'{round(v):,}'.replace(',', '.')


with appmod.app.test_request_context('/'):
    contracts = db_contract.get_contracts()
    with_ret = [c for c in contracts if (c.get('retensi') or 0) > 0]
    for c in with_ret:
        inv = db_contract.get_contract_invoices(c['no_kontrak'])
        seen, expect = set(), 0.0
        for i in inv:
            if i['excluded']:
                continue
            key = (i['rekanan'], i['no_invoice'])
            if key in seen:
                continue
            seen.add(key)
            expect += i['pot_retensi'] or 0
        assert abs(expect - c['retensi']) < 1, \
            f"{c['no_kontrak']}: retensi {c['retensi']} != jumlah invoice {expect}"
        # Retensi selalu bagian dari DPP yang belum dibayar.
        assert c['retensi'] <= (c['sisa_hutang'] or 0) + 1, \
            f"{c['no_kontrak']}: retensi > sisa hutang ({c['retensi']} > {c['sisa_hutang']})"
    n_ret = len(with_ret)
    total = sum(c['retensi'] for c in with_ret)

# 1) Halaman daftar: satu catatan per kontrak ber-retensi di tiap tab.
for tipe in ('Material', 'Jasa'):
    html = client.get('/kontrak/?tipe=' + tipe).get_data(as_text=True)
    n_tab = sum(1 for c in with_ret if (c.get('tipe_kontrak') or 'Material') == tipe
                or (tipe == 'Material' and not db_contract._is_jasa(c)))
    notes = re.findall(r'class="kc-cell-note"[^>]*>termasuk retensi ([\d.]+)', html)
    assert len(notes) == n_tab, \
        f'tab {tipe}: catatan retensi {len(notes)} baris, harap {n_tab}'
    tab_total = sum(c['retensi'] for c in with_ret
                    if (tipe == 'Jasa') == db_contract._is_jasa(c))
    kpi = re.findall(r'Retensi ditahan: ([\d.]+)', html)
    if tab_total > 0:
        assert kpi and kpi[0] == rp(tab_total), \
            f'tab {tipe}: KPI retensi {kpi} != {rp(tab_total)}'
    else:
        assert not kpi, f'tab {tipe}: KPI retensi muncul padahal total 0'
print(f'[1] daftar kontrak OK: {n_ret} kontrak ber-retensi, total {rp(total)}')

# 2) Halaman detail: angka yang sama di tiga tempat.
for c in with_ret:
    html = client.get(f"/kontrak/{c['id']}").get_data(as_text=True)
    want = rp(c['retensi'])
    assert f'Retensi ditahan: {want}' in html, f"{c['no_kontrak']}: KPI retensi hilang"
    assert re.search(r'>Retensi Ditahan</dt><dd class="kd-money">' + re.escape(want), html), \
        f"{c['no_kontrak']}: baris Status Penagihan hilang"
    assert f'<strong>Retensi ditahan: {want}</strong>' in html, \
        f"{c['no_kontrak']}: hint tabel invoice hilang"
print(f'[2] detail kontrak OK: {n_ret} halaman, angka sama di KPI/status/tabel')

# 3) Kontrak tanpa retensi (tanpa realisasi DAN tanpa tarif) tidak boleh
#    menampilkan baris/kolom kosong.
plain = next((c for c in contracts
              if not (c.get('retensi') or 0) and not (c.get('retensi_persen') or 0)), None)
if plain:
    html = client.get(f"/kontrak/{plain['id']}").get_data(as_text=True)
    assert '>Retensi Ditahan</dt>' not in html, 'baris Retensi muncul untuk kontrak tanpa retensi'
    print('[3] kontrak tanpa retensi OK: baris disembunyikan')

# 4) Kolom Retensi di tabel Jadwal Termin = RENCANA dari kontrak:
#    tarif kontrak × nilai termin, untuk SEMUA termin (termasuk yang belum
#    ditagih). Realisasi (POT. RETENSI invoice) tidak boleh tercampur ke sini —
#    realisasinya tampil di tabel Invoice pada halaman yang sama.
with appmod.app.test_request_context('/'):
    for c in with_ret:
        termins = db_contract.enrich_termins(db_contract.get_termins(c['id']), c)
        rate = (c.get('retensi_persen') or 0) / 100.0
        assert rate > 0, f"{c['no_kontrak']}: realisasi retensi tanpa tarif kontrak"
        total = sum(t['retensi'] for t in termins)
        expect = sum(float(t['nilai'] or 0) for t in termins) * rate
        assert abs(total - expect) < 2, \
            f"{c['no_kontrak']}: retensi rencana {total:,.0f} != {rate:.0%} x nilai termin {expect:,.0f}"
        for t in termins:
            assert abs(t['retensi'] - float(t['nilai'] or 0) * rate) < 1, \
                f"{c['no_kontrak']} termin {t['urutan_no']}: retensi bukan tarif x nilai termin"
        html = client.get(f"/kontrak/{c['id']}").get_data(as_text=True)
        assert '>Retensi (Rp)</th>' in html, \
            f"{c['no_kontrak']}: kolom Retensi tidak dirender"
        assert f'>{rp(total)}</td>' in html, \
            f"{c['no_kontrak']}: total retensi termin tidak tampil"
    if plain:
        html = client.get(f"/kontrak/{plain['id']}").get_data(as_text=True)
        assert 'Retensi (Rp)' not in html, 'kolom Retensi muncul tanpa retensi'
print(f'[4] kolom Retensi di Jadwal Termin OK: {n_ret} kontrak, '
      f'tarif kontrak x nilai termin')

# 5) Status DPP 'Sisa Retensi': hanya untuk termin yang sisa bayarnya tinggal
#    retensi YANG SUDAH DIPOTONG (bukan rencana kontrak). Bila masih ada
#    kekurangan bayar sungguhan, labelnya tetap 'Bayar Sebagian'.
with appmod.app.test_request_context('/'):
    n_sisa = 0
    for c in contracts:
        has_ret = (c.get('retensi') or 0) > 0
        for t in db_contract.enrich_termins(db_contract.get_termins(c['id']), c):
            if t['status_dpp'] != 'Sisa Retensi':
                continue
            n_sisa += 1
            assert has_ret and t['retensi_terpotong'] > 0, \
                f"{c['no_kontrak']}: Sisa Retensi tanpa retensi terpotong"
            assert abs(t['sisa_bayar_termin'] - t['retensi_terpotong']) < 1.01, \
                (f"{c['no_kontrak']}: sisa {t['sisa_bayar_termin']} "
                 f"!= retensi terpotong {t['retensi_terpotong']}")
    # Sebaliknya: sisa yang lebih besar dari retensi terpotong tidak boleh
    # dapat label itu.
    for c in with_ret:
        for t in db_contract.enrich_termins(db_contract.get_termins(c['id']), c):
            if t['status_dpp'] in ('Bayar Sebagian', 'Belum Dibayar'):
                assert (t['sisa_bayar_termin'] - t['retensi_terpotong']) > 1, \
                    f"{c['no_kontrak']} termin {t['urutan_no']}: " \
                    f"'{t['status_dpp']}' padahal sisa = retensi"
    if n_sisa:
        cid = next(c['id'] for c in with_ret
                   if any(t['status_dpp'] == 'Sisa Retensi'
                          for t in db_contract.enrich_termins(
                              db_contract.get_termins(c['id']), c)))
        html = client.get(f'/kontrak/{cid}').get_data(as_text=True)
        assert 'Sisa Retensi' in html, 'pill Sisa Retensi tidak dirender'
print(f'[5] status DPP "Sisa Retensi" OK: {n_sisa} termin, sisanya tetap Bayar Sebagian')

# 6) Retensi kontrak SEBELUM ada invoice: tarif dibaca dari kolom 'Retensi (5%)'
#    file import (formula '=S31*5%' → 5%). Tanpa tarif ini kolom Retensi tidak
#    bisa tampil untuk kontrak yang belum punya invoice sama sekali.
import openpyxl  # noqa: E402

from services import contract_excel as ce  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_xl = os.path.join(ROOT, 'docs', 'Rekap Kontrak Vendor Procurement.xlsx')
_wb = openpyxl.load_workbook(_xl, data_only=False)
_parsed, _, _ = ce.parse_contract_sheet(_wb['Kontrak PO Vendor'])
_rates = {p['no_kontrak']: p['retensi_persen'] for p in _parsed if p['retensi_persen']}
assert _rates, "kolom 'Retensi (5%)' tidak terbaca parser"
assert set(_rates.values()) == {5.0}, f'tarif retensi tak terduga: {set(_rates.values())}'
_ber_termin = [p for p in _parsed if p['retensi_persen'] and p['termins']]
assert _ber_termin, 'kontrak ber-retensi harus punya jadwal termin'
# File yang sudah dihitung Excel menyimpan retensi sebagai NOMINAL (bukan
# formula) — tarifnya diturunkan dari nominal / nilai termin.
_wb2 = openpyxl.Workbook()
_ws2 = _wb2.active
_ws2.append(['No PO', 'Vendor', 'Nilai Kontrak', 'Termin', 'Termin (%)',
             'Nilai DPP Termin', 'Retensi (5%)'])
_ws2.append(['UJI/1', 'PT UJI', 200_000_000, 'Termin 1', 1.0, 200_000_000, 10_000_000])
_p2, _, _ = ce.parse_contract_sheet(_ws2)
assert _p2[0]['retensi_persen'] == 5.0, \
    f"nominal retensi tidak jadi tarif: {_p2[0]['retensi_persen']}"
print(f'[6] parser retensi OK: {len(_rates)} kontrak @5% dari kolom Retensi (5%) + nominal 5%')

# 7) End-to-end tanpa invoice: parse (retensi nominal) -> import -> jadwal
#    termin. Diuji pada SALINAN database supaya data nyata tidak berubah.
import shutil  # noqa: E402
import tempfile  # noqa: E402

_tmp = tempfile.mkdtemp(prefix='retensi_')
_copy = os.path.join(_tmp, 'copy.db')
shutil.copy(db_contract.DB_FILE, _copy)
_orig_db = db_contract.DB_FILE
try:
    db_contract.DB_FILE = _copy
    _wb3 = openpyxl.Workbook()
    _ws3 = _wb3.active
    _ws3.append(['No PO', 'Vendor', 'Nilai Kontrak', 'Termin', 'Termin (%)',
                 'Nilai DPP Termin', 'Retensi (5%)'])
    _ws3.append(['UJI-RET/1', 'PT UJI RETENSI', 200_000_000, 'Termin 1', 0.5,
                 100_000_000, 5_000_000])
    _ws3.append(['', '', '', 'Termin 2', 0.5, 100_000_000, 5_000_000])
    _rows, _, _ = ce.parse_contract_sheet(_ws3, project_id='uji-ret')
    db_contract.import_contracts(_rows, project_id='uji-ret', replace=True)
    with db_contract._conn() as conn:
        _target = conn.execute(
            "SELECT id FROM vendor_contracts WHERE no_kontrak = 'UJI-RET/1'").fetchone()[0]
    with appmod.app.test_request_context('/'):
        _c = db_contract.get_contract(_target)
        _termins = db_contract.enrich_termins(db_contract.get_termins(_target), _c)
        assert _c['jumlah_invoice'] == 0, 'kontrak uji tidak boleh punya invoice'
        _nilai = sum(t['nilai'] for t in _termins)
        _rencana = sum(t['retensi'] for t in _termins)
        assert len(_termins) == 2, f'termin tidak tersimpan: {len(_termins)}'
        assert all(t['retensi'] > 0 for t in _termins), \
            'termin tanpa invoice harus tetap punya retensi rencana'
        assert abs(_rencana - _nilai * 0.05) < 2, \
            f'retensi rencana {_rencana} != 5% x nilai termin {_nilai}'
        assert _c['retensi'] == 0, 'retensi invoice harus 0 sebelum ada invoice'
    _html = client.get(f'/kontrak/{_target}').get_data(as_text=True)
    assert 'Retensi (Rp)' in _html, 'kolom Retensi tidak dirender tanpa invoice'
    assert 'Retensi 5%' in _html, 'badge tarif retensi tidak dirender'
    assert f'>{rp(_rencana)}</td>' in _html, 'total retensi rencana tidak tampil'
    assert '>5%</dd>' in _html, 'Retensi (%) tidak tampil di blok identitas'
    assert 'Retensi kontrak 5%' in _html, 'hint retensi kontrak tidak tampil'
    print(f'[7] retensi sebelum invoice OK: {len(_termins)} termin, rencana {rp(_rencana)}')

    # 8) Kontrak yang SUDAH punya invoice: kolom Retensi tetap RENCANA kontrak
    #    (tarif x nilai termin), sedangkan realisasi (POT. RETENSI) tetap
    #    terpisah di KPI/tabel invoice — dua angka tidak boleh tertukar.
    with appmod.app.test_request_context('/'):
        _cands = [(c['id'], c['no_kontrak']) for c in db_contract.get_contracts('all')
                  if (c.get('retensi') or 0) > 0 and (c.get('retensi_persen') or 0) > 0]
    assert _cands, 'tidak ada kontrak ber-retensi nyata untuk diuji'
    _cid, _no = _cands[0]
    with appmod.app.test_request_context('/'):
        _c2 = db_contract.get_contract(_cid)
        _t2 = db_contract.enrich_termins(db_contract.get_termins(_cid), _c2)
    _rate2 = (_c2.get('retensi_persen') or 0) / 100.0
    _total2 = sum(t['retensi'] for t in _t2)
    _expect2 = sum(float(t['nilai'] or 0) for t in _t2) * _rate2
    assert abs(_total2 - _expect2) < 2, \
        f'{_no}: retensi termin {_total2:,.0f} != {_rate2:.0%} x nilai termin {_expect2:,.0f}'
    assert abs(sum(t['retensi_terpotong'] for t in _t2) - _c2['retensi']) < 2, \
        f'{_no}: retensi terpotong != retensi invoice {_c2["retensi"]:,.0f}'
    print(f'[8] rencana vs realisasi terpisah OK: {_no[:34]} '
          f'rencana {rp(_total2)} / terpotong {rp(_c2["retensi"])}')
finally:
    db_contract.DB_FILE = _orig_db
    shutil.rmtree(_tmp, ignore_errors=True)
print('ALL CHECKS PASSED')
