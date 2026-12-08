"""
CONTROLLER — Main routes: dashboard, CRUD, stats, categories.

Thin layer: pulls data from services (model), passes to templates (view).
"""
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, flash

import re

import db
import db_audit
import db_contract
from constants import (
    COLUMNS, FORM_FIELDS, DATE_FIELDS, NUMERIC_FIELDS,
    CATEGORIES, STATUS_DPP, STATUS_PPN, KODE_BIAYA, MONTH_NAMES,
    save_categories, calc_sisa, round_currency, CURRENCY_FIELDS,
)
from services.dashboard import build_dashboard_context

bp = Blueprint('main', __name__)


# ── Dashboard / index ──────────────────────────────────

@bp.route('/')
def index():
    return redirect(url_for('main.dashboard'))

@bp.route('/dashboard')
def dashboard():
    from services.project_context import get_read_filter
    pid = get_read_filter()
    ctx = build_dashboard_context(pid)
    ctx.update(
        tab='tabDashboard',
        categories=CATEGORIES,
        status_dpp=STATUS_DPP,
        status_ppn=STATUS_PPN,
        form_fields=FORM_FIELDS,
        date_fields=DATE_FIELDS,
        numeric_fields=NUMERIC_FIELDS,
        audited_rows=sorted(db_audit.get_audited_rows()),
    )
    return render_template('index.html', **ctx)

@bp.route('/data-hutang')
def data_hutang():
    from services.project_context import get_read_filter
    pid = get_read_filter()
    ctx = build_dashboard_context(pid, for_table=True)
    rows = ctx['data']
    # Kontrak terdaftar (menu Kontrak / Rekap PO / Progress Inv. Kontrak) —
    # sumber hukum untuk filter "Hanya Invoice Vendor Prioritas". Kunci pencocokan
    # sama dengan daftar kontrak: trim + upper pada NO PO / KONTRAK.
    # Prioritas = kontrak yang kolom Prioritas-nya diisi di Excel (Material
    # maupun Jasa — tipe hanya memfilter halaman Progress Inv. Kontrak).
    # Satu sumber dengan filter prioritas di halaman Laporan.
    prioritas_keys = db_contract.get_registered_kontrak_keys()
    prioritas_rows = {
        r['_row'] for r in rows
        if db_contract._norm_kontrak(r.get('NO PO / KONTRAK')) in prioritas_keys
    }
    # Categories actually present in the DB (so new values appear in the filter).
    db_cats = sorted({r.get('KATEGORI', '') for r in rows if r.get('KATEGORI')})
    # Union with configured categories so known ones still show even if currently unused.
    all_cats = sorted(set(CATEGORIES) | set(db_cats))
    audited_rows = sorted(db_audit.get_audited_rows())
    # Only show the Retensi column when at least one row actually has a value.
    has_retensi = any((r.get('POT. RETENSI') or '').strip() not in ('', '0', '0.0') for r in rows)
    # Verification issue level per row (honours the ignore-list) — drives the
    # row tint in the Data Invoice table. Replaces the old overdue (red) tint.
    from services.verification import get_row_levels
    verif_row_levels = get_row_levels(pid)
    # Bulan Jatuh Tempo yang benar-benar ada di data (opsi filter, label sama
    # dengan page Jatuh Tempo: 'Oktober 2026').
    jt_month_options = [
        (k, f'{MONTH_NAMES[int(k[5:7])]} {k[:4]}')
        for k in sorted({
            (r.get('JTH TEMPO') or '')[:7] for r in rows
            if re.match(r'^\d{4}-\d{2}$', (r.get('JTH TEMPO') or '')[:7])
        })
    ]
    ctx.update(
        tab='tabData',
        categories=all_cats,
        audited_rows=audited_rows,
        verif_row_levels=verif_row_levels,
        status_dpp=STATUS_DPP,
        status_ppn=STATUS_PPN,
        form_fields=FORM_FIELDS,
        date_fields=DATE_FIELDS,
        numeric_fields=NUMERIC_FIELDS,
        kode_biaya_list=KODE_BIAYA,
        has_retensi=has_retensi,
        jt_month_options=jt_month_options,
        prioritas_rows=prioritas_rows,
    )
    return render_template('index.html', **ctx)


# ── Status Dokumen (revisi dokumen) ────────────────────

@bp.route('/status-dokumen')
def status_dokumen():
    """Halaman Status Dokumen — daftar baris yang masih revisi dokumen.

    Kriteria revisi: TANGGAL BERKAS LENGKAP (field 'TGL TERIMA') masih kosong,
    sama dengan penanda "Kelengkapan" pada halaman Verifikasi Data.
    Menampilkan nominal DPP/PPN/PPh/Retensi/Total per baris + akumulasi.
    """
    from services.project_context import get_read_filter
    from services.document_status import get_document_status
    pid = get_read_filter()
    rows, summary = get_document_status(project_id=pid)
    return render_template(
        'document_status.html',
        rows=rows,
        summary=summary,
        categories=CATEGORIES,
    )


# ── CRUD ───────────────────────────────────────────────

@bp.route('/edit/<int:row_idx>', methods=['GET'])
def edit_form(row_idx):
    data = db.read_data()
    row_data = next((r for r in data if r.get('_row') == row_idx), None)
    if row_data is None:
        return jsonify({'error': 'Row not found'}), 404
    # Form edit = lapisan TAMPIL: kirim nominal yang sudah dibulatkan (rupiah
    # utuh) supaya user melihat angka bersih. Nilai MENTAH di DB tidak diubah;
    # endpoint POST /edit mempertahankan nilai mentah bila user tidak mengubah
    # angkanya (lihat pengaman CURRENCY_FIELDS di sana).
    round_currency(row_data)
    return jsonify(row_data)


@bp.route('/audit/row/<int:row_idx>')
def audit_row(row_idx):
    """Return audit change log for a single row as JSON."""
    entries = db_audit.get_audit_for_row(row_idx)
    return jsonify(entries)


@bp.route('/edit/<int:row_idx>', methods=['POST'])
def edit(row_idx):
    existing = db.read_data()
    row = next((r for r in existing if r.get('_row') == row_idx), None)
    if row is None:
        flash('Data tidak ditemukan!', 'error')
        return redirect(url_for('main.index'))

    # Start from the ORIGINAL full row (main DB is immutable).
    snapshot = {c: (row.get(c, '') if row.get(c) is not None else '') for c in COLUMNS}
    snapshot['R'] = row.get('R', '')

    # Apply only the fields the form can edit (FORM_FIELDS).
    for field in FORM_FIELDS:
        if field in request.form:
            posted = request.form.get(field, '').strip()
            snapshot[field] = posted
            # Nominal: form menampilkan angka BULAT (hasil pembulatan tampil),
            # sedangkan DB menyimpan nilai MENTAH. Bila user tidak mengubah
            # angkanya (yang terkirim == tampilan bulat dari nilai mentah),
            # pertahankan nilai mentah asli agar tidak terjadi pembulatan
            # berlapis yang menggeser nominal.
            if field in CURRENCY_FIELDS and posted != '':
                raw = row.get(field)
                try:
                    if posted == str(int(float(raw or 0) + (0.5 if float(raw or 0) >= 0 else -0.5))):
                        snapshot[field] = raw if raw is not None else ''
                except (ValueError, TypeError):
                    pass

    # Recompute auto fields from the (possibly edited) values.
    calc_sisa(snapshot)

    # Persist the full edited row as a COPY in the audit DB.
    # The main DB (db.hutang) is NEVER written here.
    # Pass the original row so the audit page can diff against the
    # true pre-edit baseline, even after the main DB is re-imported.
    sid = db_audit.save_snapshot(row_idx, snapshot, original_row=row)

    db_audit.log_changes(row_idx, row, snapshot)

    if sid:
        flash('Data berhasil diedit! Salinan tersimpan di DB Audit (DB utama tidak diubah).', 'success')
    else:
        flash('Gagal menyimpan ke DB Audit.', 'error')

    # Bila No PO / Kontrak berubah, kandidat typo No PO di badge sidebar
    # (Progress Kontrak) bisa berubah — invalidasi cache agar dihitung ulang.
    _col_po = 'NO PO / KONTRAK'
    _po_old = str(orig_for_log.get(_col_po) or '').strip()
    _po_new = str(snapshot.get(_col_po) or '').strip()
    if _po_old != _po_new:
        from services import contract_match
        contract_match.invalidate_cache()

    return redirect(url_for('main.index'))


@bp.route('/delete/<int:row_idx>', methods=['POST'])
def delete(row_idx):
    db.delete_row(row_idx)
    flash('Data berhasil dihapus!', 'success')
    return redirect(url_for('main.index'))


# ── AUDIT PAGE ───────────────────────────────────────

def _fmt_audit_val(field, val):
    """Rp formatting for currency-field diffs; raw text otherwise ('-' if empty)."""
    s = '' if val is None else str(val).strip()
    if not s or s == '-':
        return '-'
    if field in CURRENCY_FIELDS:
        try:
            return '{:,}'.format(int(float(s))).replace(',', '.')
        except (ValueError, TypeError):
            pass
    return s


@bp.route('/audit')
def audit():
    rows = db_audit.get_audit_page_data()
    for row in rows:
        for c in row['changed']:
            c['old_fmt'] = _fmt_audit_val(c['field'], c['old'])
            c['new_fmt'] = _fmt_audit_val(c['field'], c['new'])
    total_changed = sum(r['changed_count'] for r in rows)
    return render_template(
        'audit.html', audit_rows=rows, audit_count=len(rows),
        total_changed=total_changed,
        avg_changed=round(total_changed / len(rows), 1) if rows else 0,
        latest_edit=rows[0]['edited_at'] if rows else '-',
    )


@bp.route('/audit/clear/<int:row_idx>', methods=['POST'])
def audit_clear(row_idx):
    db_audit.delete_snapshots(row_idx)
    flash('Audit untuk data tersebut telah ditandai selesai.', 'success')
    return redirect(url_for('main.audit'))


@bp.route('/audit/clear-batch', methods=['POST'])
def audit_clear_batch():
    row_idxs = request.form.getlist('row_idxs', type=int)
    if not row_idxs:
        flash('Tidak ada data yang dipilih.', 'warning')
        return redirect(url_for('main.audit'))
    for row_idx in row_idxs:
        db_audit.delete_snapshots(row_idx)
    flash(f'{len(row_idxs)} audit telah ditandai selesai.', 'success')
    return redirect(url_for('main.audit'))


# ── LEVELANSIR / REKANAN RETENSI ──────────────────────

@bp.route('/levelansir-retensi')
def levelansir_retensi():
    from services.project_context import get_read_filter
    pid = get_read_filter()
    levelansir_list = db.get_levelansir_retensi(pid)
    total_retensi = sum(lv['total_retensi'] for lv in levelansir_list)
    total_cair = sum(lv['total_cair'] for lv in levelansir_list)
    total_invoices = sum(lv['jumlah_invoice'] for lv in levelansir_list)
    total_setelah_retensi = sum(
        inv.get('total', 0)
        for lv in levelansir_list
        for inv in lv['invoices']
    )

    # Retensi = UTANG proyek ke vendor yang DITAHAN sampai pekerjaan selesai /
    # syarat kontrak terpenuhi. "Retensi" sendiri artinya ditahan, jadi istilah
    # yang dipakai di UI mengikuti kata itu, bukan "cair"/"jatuh tempo".
    #
    # KPI dipecah per STATUS, bukan sekadar (total - sudah dibayar): cara lama
    # membuat dua kartu saling meniadakan ("Cair" selalu Rp 0 dan "Belum Cair"
    # selalu = Total). Pertanyaan nyata staf finance: "mana yang sudah masuk
    # tahap ditahan (DPP lunas) dan mana yang belum?"
    #   retensi_ditahan  — DPP sudah lunas, retensi penuh ditahan & tinggal
    #                      dibayar (status 'Ditahan'). Inilah "retensi" sejati.
    #   retensi_belum_ditahan — DPP belum lunas atau belum dibayar sama sekali,
    #                      retensi belum masuk tahap penahanan ('Belum Dibayar').
    #   retensi_dibayar_sebagian — retensi sudah mulai dibayar ('Cair Sebagian')
    # Identitas: ditahan + belum_ditahan == total - sudah dibayar.
    retensi_ditahan = 0.0
    retensi_belum_ditahan = 0.0
    retensi_dibayar_sebagian = 0.0
    for _lv in levelansir_list:
        for inv in _lv.get('invoices', []):
            _st = inv.get('status_retensi')
            if _st == 'Ditahan':
                retensi_ditahan += inv.get('sisa_retensi', 0.0)
            elif _st == 'Cair Sebagian':
                # DPP sudah lewat batas retensi: sisa yang masih ditahan masuk
                # kelompok ditahan, bagian yang sudah dibayar dicatat terpisah.
                retensi_dibayar_sebagian += inv.get('retensi_cair', 0.0)
                retensi_ditahan += inv.get('sisa_retensi', 0.0)
            elif _st == 'Lunas':
                pass  # utang retensi sudah dibayar penuh
            else:  # 'Belum Dibayar' — termasuk invoice yang belum dibayar sama sekali
                retensi_belum_ditahan += inv.get('sisa_retensi', 0.0)

    return render_template(
        'levelansir_retensi.html',
        levelansir_list=levelansir_list,
        total_retensi=total_retensi,
        total_cair=total_cair,
        total_belum_cair=total_retensi - total_cair,
        retensi_ditahan=retensi_ditahan,
        retensi_belum_ditahan=retensi_belum_ditahan,
        retensi_dibayar_sebagian=retensi_dibayar_sebagian,
        total_setelah_retensi=total_setelah_retensi,
        total_levelansir=len(levelansir_list),
        total_invoices=total_invoices,
        active_project_id=pid,
    )


# ── ACTIVE PROJECT SWITCH (session) ────────────────────

@bp.route('/api/set-project', methods=['POST'])
def set_project():
    """Set the active project scope stored in the session.

    Body: {"project_id": <id|"all">}. Returns the new active value.
    All read paths consume session['active_project_id'] via project_context.
    """
    from services.project_context import set_active_project_id, get_active_project_id
    data = request.get_json(silent=True) or {}
    set_active_project_id(data.get('project_id'))
    return jsonify({'active_project_id': get_active_project_id()})


# ── API: stats ─────────────────────────────────────────

@bp.route('/api/stats')
def api_stats():
    from constants import safe_float, is_excluded_row
    from services.dashboard import _dedup_debt_rows
    data = [r for r in db.read_data() if not is_excluded_row(r)]
    deduped = _dedup_debt_rows(data)
    return jsonify({
        'total_records': len(data),
        'total_tagihan': sum(safe_float(r.get('TOTAL (INCLD)')) for r in deduped),
        'lunas': sum(1 for r in data if r.get('STATUS TERHADAP DPP') == 'Lunas'),
        'belum_lunas': sum(1 for r in data if r.get('STATUS TERHADAP DPP') == 'Belum Lunas'),
    })


# ── API: categories ────────────────────────────────────

@bp.route('/api/categories', methods=['GET'])
def get_categories():
    return jsonify({'categories': CATEGORIES})


@bp.route('/api/vendor-invoices')
def vendor_invoices():
    """Detail invoice per levelansir untuk modal Dashboard.

    Query: ?rekanan=<nama>. Mengembalikan daftar invoice dalam format yang
    sama dengan modal Laporan DPP Bulanan (build_vendor_invoice_index), agar
    dashboard bisa memakai tampilan detail yang identik.
    """
    from services.laporan import build_vendor_invoice_index
    from services.project_context import get_read_filter
    rekanan = (request.args.get('rekanan') or '').strip()
    if not rekanan:
        return jsonify({'error': 'Parameter rekanan wajib diisi'}), 400
    index = build_vendor_invoice_index(project_id=get_read_filter())
    # Cocokkan nama secara persis dulu; fallback ke trim-match agar tahan
    # terhadap spasi ganda / trailing space yang berbeda antar sumber.
    invoices = index.get(rekanan)
    if invoices is None:
        target = rekanan.casefold()
        for name, invs in index.items():
            if (name or '').strip().casefold() == target:
                invoices = invs
                break
    if invoices is None:
        return jsonify({'rekanan': rekanan, 'invoices': []})
    return jsonify({'rekanan': rekanan, 'invoices': invoices})


@bp.route('/api/po-review-count')
def api_po_review_count():
    """Jumlah invoice kandidat typo No PO (badge ikon sidebar Progress Kontrak).

    Dipakai untuk menyinkronkan badge sidebar TANPA reload penuh: sidebar
    berada di luar #mainContent sehingga navigasi HTMX tidak menyegarkannya.
    Cache TTL di services.contract_match di-invalidate lebih dulu agar angka
    selalu segar setelah data No PO/kontrak berubah.
    """
    from services.project_context import get_read_filter
    from services import contract_match
    try:
        contract_match.invalidate_cache()
        count = contract_match.count_findings(get_read_filter())
    except Exception:
        count = 0
    return jsonify({'count': count})


@bp.route('/api/categories', methods=['POST'])
def add_category():
    data = request.get_json()
    new_cat = data.get('name', '').strip()
    if not new_cat:
        return jsonify({'error': 'Nama kategori kosong'}), 400
    if new_cat in CATEGORIES:
        return jsonify({'error': 'Kategori sudah ada'}), 400
    CATEGORIES.append(new_cat)
    save_categories(CATEGORIES)
    return jsonify({'categories': CATEGORIES})


@bp.route('/api/categories/<name>', methods=['DELETE'])
def delete_category(name):
    if name not in CATEGORIES:
        return jsonify({'error': 'Kategori tidak ditemukan'}), 404
    CATEGORIES.remove(name)
    save_categories(CATEGORIES)
    return jsonify({'categories': CATEGORIES, 'message': f'Kategori "{name}" dihapus'})
