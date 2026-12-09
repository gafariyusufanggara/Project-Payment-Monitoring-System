# -*- coding: utf-8 -*-
"""Smoke check: halaman Progress Inv. Cicilan.

Memverifikasi:
- checkbox "Hanya belum lunas" ada & tiap grup membawa data-sisa yang cocok
  dengan sisa_dpp dari service;
- pencarian menjangkau No. PO (data-po), bukan hanya rekanan + invoice;
- tfoot total per grup = jumlah baris di tabelnya;
- badge status & chip invoice punya title penjelas;
- ada empty state untuk hasil filter kosong (tersembunyi saat normal).

Run:  python smoke_cicilan_page_check.py
Read-only terhadap data nyata.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as appmod
from services.cicilan import get_cicilan_data

app = appmod.app
money = app.jinja_env.filters['money']

with app.test_request_context('/'):
    groups = get_cicilan_data()

client = app.test_client()
with client.session_transaction() as s:
    s['authed'] = True
resp = client.get('/invoice-cicilan')
assert resp.status_code == 200, 'halaman Progress Inv. Cicilan tidak HTTP 200'
html = resp.get_data(as_text=True)

# --- 1. Filter "hanya belum lunas" ---
assert 'id="icOnlyOpen"' in html, 'checkbox Hanya belum lunas tidak render'
assert 'Hanya belum lunas' in html, 'label checkbox tidak render'
for g in groups:
    flag = 'y' if g['sisa_dpp'] > 1 else 'n'
    assert f'data-sisa="{flag}"' in html, f'data-sisa salah/hilang: {g["invoice"]}'
belum = sum(1 for g in groups if g['sisa_dpp'] > 1)
print(f'[1] checkbox belum lunas OK: {belum} dari {len(groups)} grup punya sisa')

# --- 2. Pencarian menjangkau No. PO ---
pos = [p['no_po'] for g in groups for p in g['payments'] if p['no_po']]
assert pos, 'tidak ada No. PO di data untuk uji pencarian'
for g in groups:
    joined = ' '.join(p['no_po'] for p in g['payments']).lower()
    assert f'data-po="{joined}"' in html, \
        f'data-po tidak memuat No. PO grup: {g["invoice"]}'
print(f'[2] data-po OK: {len(pos)} No. PO bisa dicari (contoh {pos[0]})')

# --- 3. Total per grup di tfoot ---
for g in groups:
    body_rows = f'data-invoice="{g["invoice"].lower()}"'
    i = html.find(body_rows)
    assert i != -1, f'grup tidak render: {g["invoice"]}'
    foot = html[i:html.find('</section>', i)]
    assert f'Total {g["row_count"]} baris' in foot, \
        f'tfoot total baris hilang: {g["invoice"]}'
    for field in ('dpp_total', 'total_bayar_dpp', 'sisa_dpp'):
        assert f'<td class="cell-money">{money(g[field])}</td>' in foot, \
            f'tfoot {field} salah: {g["invoice"]}'
print(f'[3] tfoot total per grup OK: {len(groups)} grup')

# --- 4. Title penjelas pada badge & chip ---
assert 'title="No. Invoice"' in html, 'chip invoice tanpa title penjelas'
assert 'title="No. Invoice Internal"' in html, 'chip invoice internal tanpa title'
for g in groups:
    if g['sisa_dpp'] > 1:
        assert f'title="Sisa DPP {money(g["sisa_dpp"])} dari total {money(g["dpp_total"])}"' in html, \
            f'title badge sisa hilang: {g["invoice"]}'
    else:
        assert f'title="Seluruh DPP {money(g["dpp_total"])} sudah dibayar"' in html, \
            f'title badge lunas hilang: {g["invoice"]}'
print('[4] title badge status & chip invoice OK')

# --- 5. Empty state hasil filter kosong ---
assert 'id="icEmpty"' in html and 'hidden' in html[html.find('id="icEmpty"'):html.find('id="icEmpty"') + 80], \
    'empty state filter kosong tidak ada / tidak tersembunyi'
print('[5] empty state filter kosong OK')

# --- 6. Klik baris → modal VIEW yang sama dengan Daftar Invoice ---
for g in groups:
    i = html.find(f'data-invoice="{g["invoice"].lower()}"')
    foot = html[i:html.find('</section>', i)]
    for p in g['payments']:
        assert f'data-row-idx="{p["row_idx"]}"' in foot, \
            f'data-row-idx hilang untuk baris {p["no_po"] or g["invoice"]}'
assert 'wireCicilanRows' in html and 'window.viewRow' in html, \
    'handler klik baris → viewRow tidak ada'
_first = next(p for g in groups for p in g['payments'] if p['row_idx'] is not None)
assert client.get(f'/edit/{_first["row_idx"]}').status_code == 200, \
    'endpoint detail baris (dipakai modal) tidak HTTP 200'
print(f'[6] klik baris OK: {sum(len(g["payments"]) for g in groups)} baris punya data-row-idx, /edit/{_first["row_idx"]} 200')

print('ALL CHECKS PASSED')
