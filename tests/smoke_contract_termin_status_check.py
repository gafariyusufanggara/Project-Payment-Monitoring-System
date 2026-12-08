# -*- coding: utf-8 -*-
"""Smoke check: label pill Status DPP/PPN di Detail Kontrak = status backend.

Menjaga mapping label di templates/contract_detail.html. Dulu perbandingan
Jinja memakai literal 'Ditagih &amp; Bayar Sebagian' sehingga status asli
('Ditagih & Bayar Sebagian') jatuh ke cabang else dan tampil "Belum Ditagih".

Run:  python tests/smoke_contract_termin_status_check.py
Read-only terhadap data nyata.
"""
import html as htmlmod
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as appmod
import db_contract

client = appmod.app.test_client()
with client.session_transaction() as s:
    s['authed'] = True

PILL = re.compile(r'<span class="kd-term-pill kd-term-pill--(\w+)"[^>]*>([^<]+)</span>')
# get_contracts membaca daftar exclude dari session Flask → butuh request context.
ctx = appmod.app.test_request_context('/')
ctx.push()
try:
    contracts = db_contract.get_contracts('all')
    mismatches = []
    checked = 0
    for c in contracts:
        termins = db_contract.enrich_termins(
            db_contract.get_termins(c['id']), db_contract.get_contract(c['id']))
        if not termins:
            continue
        page = client.get(f"/kontrak/{c['id']}").get_data(as_text=True)
        seg = page[page.index('Jadwal Termin'):]
        if '</table>' not in seg or seg.index('</table>') < seg.find('<table'):
            continue
        got = [htmlmod.unescape(t) for _, t in PILL.findall(seg)]
        want = [s for t in termins for s in (t['status_dpp'], t['status_ppn'])]
        checked += len(termins)
        if got != want:
            mismatches.append((c['no_kontrak'], got, want))
finally:
    ctx.pop()

assert not mismatches, f'label pill != status backend: {mismatches[:3]}'
assert checked > 0, 'tidak ada termin untuk diperiksa'
print(f'OK: label pill == status backend ({len(contracts)} kontrak, {checked} termin)')