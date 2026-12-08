# -*- coding: utf-8 -*-
"""Smoke check: filter Tipe Kontrak di halaman Progress Inv. Kontrak.

Tab Material / Jasa memakai tabel & KPI yang sama, hanya difilter; kontrak
tanpa tipe dianggap Material. Read-only terhadap data nyata.

Run:  python tests/smoke_contract_tipe_check.py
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


def render(url):
    html = client.get(url).get_data(as_text=True)
    rows = html.count('data-no-kontrak="')
    kpi = re.search(r'Total Kontrak</div><div class="ds-kpi__value">(\d+)', html)
    return rows, int(kpi.group(1)) if kpi else None


with appmod.app.test_request_context('/'):
    all_contracts = db_contract.get_contracts()
n_jasa = sum(1 for c in all_contracts if db_contract._is_jasa(c))
n_material = len(all_contracts) - n_jasa

rows, kpi = render('/kontrak/')
assert (rows, kpi) == (n_material, n_material), \
    f'default bukan Material: rows={rows} kpi={kpi} harap {n_material}'

rows, kpi = render('/kontrak/?tipe=Jasa')
assert (rows, kpi) == (n_jasa, n_jasa), \
    f'tab Jasa: rows={rows} kpi={kpi} harap {n_jasa}'

rows, kpi = render('/kontrak/?tipe=tidak-ada')
assert (rows, kpi) == (n_material, n_material), 'tipe tak dikenal harus jatuh ke Material'

# Tombol "Pemeriksaan No PO" duduk di kanan banner kuning; "Perbesar" di
# toolbar. Kalau banner kuning tidak tampil, tombolnya harus jatuh ke toolbar
# supaya halaman Pemeriksaan No PO tetap bisa dijangkau.
from services import contract_match  # noqa: E402

MARK = '<div class="dt-invoice kc-page">'


def places(html):
    i = html.find('<div class="kc-unmatched-banner">')
    j = html.find('<div class="toolbar-actions">')
    card = html.find(MARK)
    return (i >= 0 and 'Pemeriksaan No PO' in html[i:i + 900],
            j >= 0 and 'Pemeriksaan No PO' in html[j:j + 500],
            j >= 0 and 'id="kcFullBtn"' in html[j:j + 700],
            i >= 0 and card >= 0 and i < card)   # banner di luar kartu tabel


html = client.get('/kontrak/').get_data(as_text=True)
in_banner, in_toolbar, full_ok, banner_outside = places(html)
assert in_banner and full_ok and not in_toolbar, \
    f'posisi tombol salah (banner={in_banner} toolbar={in_toolbar} perbesar={full_ok})'
assert banner_outside, 'banner No PO ikut masuk ke kartu tabel (ikut modal Perbesar)'

orig = contract_match.find_po_similarity
contract_match.find_po_similarity = lambda pid: {
    'count': 0, 'unmatched_value': 0, 'unmatched_count': 0}
try:
    html = client.get('/kontrak/').get_data(as_text=True)
    in_banner, in_toolbar, full_ok, _ = places(html)
    assert in_toolbar and full_ok and not in_banner, \
        f'tombol hilang saat banner kuning tidak tampil (toolbar={in_toolbar})'
finally:
    contract_match.find_po_similarity = orig

print(f'OK: Material {n_material} kontrak, Jasa {n_jasa} kontrak, fallback OK; '
      f'tombol Pemeriksaan No PO / Perbesar di posisi baru')