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

# 3) Kontrak tanpa retensi tidak boleh menampilkan baris kosong.
plain = next((c for c in contracts if not (c.get('retensi') or 0)), None)
if plain:
    html = client.get(f"/kontrak/{plain['id']}").get_data(as_text=True)
    assert '>Retensi Ditahan</dt>' not in html, 'baris Retensi muncul untuk kontrak tanpa retensi'
    print('[3] kontrak tanpa retensi OK: baris disembunyikan')

# 4) Kolom Retensi di tabel Jadwal Termin: hanya untuk kontrak ber-retensi,
#    totalnya sama dengan retensi kontrak, dan termin yang belum ditagih
#    tidak boleh menampilkan potongan yang belum pernah terjadi.
with appmod.app.test_request_context('/'):
    for c in with_ret:
        termins = db_contract.enrich_termins(db_contract.get_termins(c['id']), c)
        total = sum(t['retensi'] for t in termins)
        assert abs(total - c['retensi']) < 1, \
            f"{c['no_kontrak']}: total retensi termin {total} != {c['retensi']}"
        for t in termins:
            if t['cocok_status'] == 'belum':
                assert t['retensi'] == 0, \
                    f"{c['no_kontrak']} termin {t['urutan_no']}: retensi muncul padahal belum ditagih"
        html = client.get(f"/kontrak/{c['id']}").get_data(as_text=True)
        assert '<th class="num" title="Retensi yang dipotong' in html, \
            f"{c['no_kontrak']}: kolom Retensi tidak dirender"
        assert f'>{rp(total)}</td>' in html, \
            f"{c['no_kontrak']}: total retensi termin tidak tampil"
    if plain:
        html = client.get(f"/kontrak/{plain['id']}").get_data(as_text=True)
        assert 'Retensi (Rp)' not in html, 'kolom Retensi muncul tanpa retensi'
print(f'[4] kolom Retensi di Jadwal Termin OK: {n_ret} kontrak, total = retensi kontrak')

# 5) Status DPP 'Sisa Retensi': hanya untuk termin yang sisa bayarnya tinggal
#    retensi. Bila masih ada kekurangan bayar sungguhan, labelnya tetap
#    'Bayar Sebagian' supaya tidak menyembunyikan utang.
with appmod.app.test_request_context('/'):
    n_sisa = 0
    for c in contracts:
        has_ret = (c.get('retensi') or 0) > 0
        for t in db_contract.enrich_termins(db_contract.get_termins(c['id']), c):
            if t['status_dpp'] != 'Sisa Retensi':
                continue
            n_sisa += 1
            assert has_ret and t['retensi'] > 0, \
                f"{c['no_kontrak']}: Sisa Retensi tanpa retensi"
            assert abs(t['sisa_bayar_termin'] - t['retensi']) < 1.01, \
                f"{c['no_kontrak']}: sisa {t['sisa_bayar_termin']} != retensi {t['retensi']}"
    # Sebaliknya: sisa yang lebih besar dari retensi tidak boleh dapat label itu.
    for c in with_ret:
        for t in db_contract.enrich_termins(db_contract.get_termins(c['id']), c):
            if t['status_dpp'] in ('Bayar Sebagian', 'Belum Dibayar'):
                assert (t['sisa_bayar_termin'] - t['retensi']) > 1, \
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
print('ALL CHECKS PASSED')
