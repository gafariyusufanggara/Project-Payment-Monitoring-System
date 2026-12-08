# -*- coding: utf-8 -*-
"""Smoke check: termin_progress() mengklasifikasi tagihan sebagian dengan benar.

Regresi: tagihan yang menutup >50% termin berjalan dulu salah dianggap
'lebih' ("melewati jadwal termin") karena rumus membandingkan total tagihan
dengan SISA termin, bukan dengan nilai kumulatif termin.

Run:  python tests/smoke_termin_progress_check.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db_contract

TERMS = [{'nilai': 100.0, 'label': 'Termin A', 'urutan_no': 1},
         {'nilai': 50.0, 'label': 'Termin B', 'urutan_no': 2}]


def run(tertagih):
    return db_contract.termin_progress(TERMS, tertagih)


r = run(0)
assert r['status'] == 'belum' and r['ditagih'] == 0, r

r = run(60)  # 60% termin pertama — sudah ditagih (sebagian)
assert r['status'] == 'berjalan', r
assert (r['ditagih'], r['jumlah']) == (1, 2), r
assert r['berjalan'] == 'Termin A', r

r = run(100)  # tepat di batas termin pertama
assert r['status'] == 'pas' and r['ditagih'] == 1, r

r = run(150)  # tepat seluruh jadwal
assert r['status'] == 'pas' and r['ditagih'] == 2, r

r = run(175)  # melewati seluruh jadwal → 'lebih' + selisih
assert r['status'] == 'lebih' and r['ditagih'] == 2, r
assert abs(r['selisih'] - 25.0) < 0.5, r

print('OK: termin_progress sebagian/penuh/lebih sesuai definisi')