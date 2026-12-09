# -*- coding: utf-8 -*-
"""Smoke check: filter Tipe Kontrak & vendor prioritas di halaman Progress Kontrak.

Opsi tipe mengikuti data import (kolom "Tipe Kontrak" Excel) + "Semua";
kontrak tanpa tipe dianggap Material. Checkbox "Hanya Vendor Prioritas"
menyaring kontrak yang kolom Prioritas-nya diisi '*'. Read-only terhadap data
nyata.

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
n_material = sum(1 for c in all_contracts
                 if db_contract._tipe_kontrak_key(c) == 'material')

rows, kpi = render('/kontrak/')
assert (rows, kpi) == (len(all_contracts), len(all_contracts)), \
    f'default bukan Semua: rows={rows} kpi={kpi} harap {len(all_contracts)}'

rows, kpi = render('/kontrak/?tipe=Jasa')
assert (rows, kpi) == (n_jasa, n_jasa), \
    f'tab Jasa: rows={rows} kpi={kpi} harap {n_jasa}'

rows, kpi = render('/kontrak/?tipe=Material')
assert (rows, kpi) == (n_material, n_material), \
    f'tab Material: rows={rows} kpi={kpi} harap {n_material}'

rows, kpi = render('/kontrak/?tipe=tidak-ada')
assert (rows, kpi) == (len(all_contracts), len(all_contracts)), \
    'tipe tak dikenal harus jatuh ke Semua'

# "Semua" = seluruh kontrak (semua nilai tipe yang ada di data import).
rows, kpi = render('/kontrak/?tipe=Semua')
assert (rows, kpi) == (len(all_contracts), len(all_contracts)), \
    f'Semua: rows={rows} kpi={kpi} harap {len(all_contracts)}'

# Opsi dropdown mengikuti data (bukan daftar tetap Material/Jasa).
_tipe_db = db_contract.get_tipe_kontrak_options()
_html = client.get('/kontrak/').get_data(as_text=True)
_sel = _html[_html.index('id="tipeKontrakSel"'):]
_sel = _sel[:_sel.index('</select>')]
_vals = re.findall(r'<option value="([^"]*)"', _sel)
assert _vals == ['Semua'] + _tipe_db, f'opsi tipe salah: {_vals} != {_tipe_db}'
assert '>Semua</option>' in _sel, 'opsi Semua tidak ter-render'

# Checkbox "Hanya Vendor Prioritas" = kontrak dengan prioritas = 1.
_n_prio = sum(1 for c in all_contracts if int(c.get('prioritas') or 0) == 1)
_n_prio_material = sum(1 for c in all_contracts
                       if int(c.get('prioritas') or 0) == 1
                       and db_contract._tipe_kontrak_key(c) == 'material')
rows, kpi = render('/kontrak/?tipe=Semua&prioritas=1')
assert (rows, kpi) == (_n_prio, _n_prio), \
    f'prioritas (semua tipe): rows={rows} kpi={kpi} harap {_n_prio}'
rows, kpi = render('/kontrak/?tipe=Material&prioritas=1')
assert (rows, kpi) == (_n_prio_material, _n_prio_material), \
    f'prioritas + Material: rows={rows} kpi={kpi} harap {_n_prio_material}'
_html = client.get('/kontrak/?prioritas=1').get_data(as_text=True)
assert re.search(r'id="filterPrioritas"[^>]*checked', _html), \
    'checkbox prioritas tidak ter-render dalam keadaan checked'
# Filter kosong (Jasa tanpa kontrak prioritas) tidak boleh menyuruh "Import Kontrak".
_html = client.get('/kontrak/?tipe=Jasa&prioritas=1').get_data(as_text=True)
assert 'Tidak Ada Kontrak Jasa Vendor Prioritas' in _html \
    and 'Buka menu "Import Kontrak"' not in _html, \
    'empty state saat filter prioritas kosong masih menyuruh import'
with appmod.app.test_request_context('/'):
    _sum_prio = db_contract.get_summary('all', None, True)['total_kontrak']
assert _sum_prio == _n_prio, \
    f'get_summary(prioritas)={_sum_prio} tidak sejalan dengan get_contracts={_n_prio}'

# Tombol "Pemeriksaan No PO" selalu di toolbar (kanan, sebelum "Perbesar").
# Card kuning "No PO belum cocok" sudah dihapus dari halaman ini — rinciannya
# ada di dalam halaman Pemeriksaan No PO.
from services import contract_match  # noqa: E402

def places(html):
    j = html.find('<div class="toolbar-actions">')
    return (j >= 0 and 'Pemeriksaan No PO' in html[j:j + 500],
            j >= 0 and 'id="kcFullBtn"' in html[j:j + 700],
            html.find('<div class="kc-unmatched-banner">'))

html = client.get('/kontrak/').get_data(as_text=True)
in_toolbar, full_ok, unmatched = places(html)
assert in_toolbar and full_ok, \
    f'tombol Pemeriksaan No PO / Perbesar tidak di toolbar (toolbar={in_toolbar} perbesar={full_ok})'
assert unmatched == -1, 'card kuning "No PO belum cocok" masih ada di halaman Progress Kontrak'

orig = contract_match.find_po_similarity
contract_match.find_po_similarity = lambda pid: {
    'count': 0, 'unmatched_value': 0, 'unmatched_count': 0}
try:
    html = client.get('/kontrak/').get_data(as_text=True)
    in_toolbar, full_ok, _ = places(html)
    assert in_toolbar and full_ok, \
        f'tombol hilang saat tidak ada temuan (toolbar={in_toolbar})'
finally:
    contract_match.find_po_similarity = orig

print(f'OK: Material {n_material} kontrak, Jasa {n_jasa} kontrak, Semua {len(all_contracts)}, '
      f'prioritas {_n_prio} (Material {_n_prio_material}), fallback OK; '
      f'tombol Pemeriksaan No PO / Perbesar di posisi baru')