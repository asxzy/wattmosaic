/* ==========================================================================
   WattMosaic Engine panel — view-overview.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.
   ========================================================================== */

import { slots } from './slots.js';
import { SOURCE_SWATCH, accountedText, ago, badge, card, clock, duration, el, emptyState, get, haConnected, kv, label, mainPowerStat, notice, num, percent, render, residualStat, setConnection, setFooter, sourceTone, statCard, state, statusBadge, tierBadge, titleCase, toneFor, watts } from './core.js';
import { cellView, neutraliseOffTreeCells } from './matrix-model.js';
import { buildLabelMaps, deviceEntries, deviceEstimate, displayLabel, labelCounts, placedDeviceIds, storedEstimateCaveat, storedEstimateListCaveat } from './labels.js';
import { absentReason, effectiveLearningState, estimateCounts, persistedLearning, persistedObservationSummary, renderStatusBanner, statusBanner } from './reasons.js';

/* ====================================================================== *
 *  U2 — v3 overview model (pure, node-testable).
 * ---------------------------------------------------------------------- *
 *  Every number the overview shows carries its status, identifiability and
 *  a path to its provenance.  The model is derived only from the v3
 *  MatrixPayload (K05) the panel already fetches from GET /api/v1/matrix —
 *  no number is invented and no UNKNOWN / group member is printed as a
 *  measured watt (HB §18).  Rendering cards consume this same model, so
 *  what the tests assert is what the panel actually paints.
 * ====================================================================== */

const _absent = (value) => value === null || value === undefined;
// Raw engine ids are auditing detail: hidden by default (still in the DOM and
// in the element title tooltip) and revealed by the shared Raw IDs switch.
const _showRawIds = () => Boolean(state && state.matrix && state.matrix.showRawIds);
const _rawIdSpan = (raw) => {
  const value = String(raw);
  const rawOn = _showRawIds();
  return el('span', { class: 'raw-id', title: rawOn ? value : undefined, hidden: !rawOn }, value);
};
// A plain-name wrapper title: the raw engine id only once Raw IDs is on.
const _rawTitle = (plain, raw) => (_showRawIds() ? String(raw) : String(plain));
// A version id (topology/mapping/model).  A numeric version is not a raw id:
// it reads plainly as "v1386" (never "vtopo-1386"); the raw id stays in the
// hidden span for the Raw IDs switch and the title stays plain.  A
// non-numeric id keeps the raw-id hiding rule (— until Raw IDs is on).
const _versionNumber = (value) => {
  const text = String(value);
  const m = /^v(\d+)$/i.exec(text) || /^[a-z][a-z0-9_]*-?(\d+)$/i.exec(text);
  return m ? m[1] : null;
};
const _versionValue = (raw) => {
  if (_absent(raw) || raw === '') return '—';
  const value = String(raw);
  const rawOn = _showRawIds();
  const digits = _versionNumber(value);
  if (digits !== null) {
    return el('span', { class: 'version-value' }, [
      rawOn ? null : `v${digits} `,
      el('span', { class: 'raw-id', hidden: !rawOn }, value),
    ]);
  }
  return el('span', {}, [
    rawOn ? null : '— ',
    el('span', { class: 'raw-id', hidden: !rawOn }, value),
  ]);
};
const _text = (value) => (_absent(value) || value === '' ? null : String(value));

// The eight HB §19.3 categories have distinct status text.  A cell's status
// text is the engine-published category, never a guess from the wattage.
const _statusText = (cell) => {
  const view = cellView(cell);
  return view.text || null;
};

// A provenance drill is a relative API path the user can open to see where a
// number came from.  It is built only from ids the payload actually carries.
function _provenanceDrill(cell, payload) {
  const c = cell || {};
  const rowId = _text(c.row_id);
  const readerId = _text(c.reader_id);
  const prov = c.provenance || {};
  if (rowId && readerId) return `/matrix/cells/${encodeURIComponent(rowId)}/${encodeURIComponent(readerId)}`;
  if (String(c.row_kind || '') === 'reader_residual' && readerId) {
    return `/matrix/readers/${encodeURIComponent(readerId)}`;
  }
  if (rowId) return `/matrix/rows/${encodeURIComponent(rowId)}`;
  const evidence = Array.isArray(prov.evidence_refs) ? prov.evidence_refs[0] : null;
  if (evidence && _text(evidence.kind) && _text(evidence.id)) {
    return `/provenance/${encodeURIComponent(String(evidence.kind))}/${encodeURIComponent(String(evidence.id))}`;
  }
  return _text(payload && payload.mapping_version_id)
    ? `/matrix?at=${encodeURIComponent(String(payload.mapping_version_id))}`
    : '/matrix';
}

// One rendered number in a view model.  ``value`` is display text: an UNKNOWN
// or non-identifiable cell renders "—", never "0 W".  ``watts`` is the raw
// published estimate (None when absent) so cards never read a placeholder.
function _renderedNumber(cell, payload, id) {
  const c = cell || {};
  const view = cellView(c);
  const power = c.power || {};
  const bounds = power.bounds || {};
  const low = bounds.lower_w !== undefined ? bounds.lower_w : bounds.low;
  const high = bounds.upper_w !== undefined ? bounds.upper_w : bounds.high;
  const identifiability = _text(c.identifiability);
  const versions = (payload && payload.versions) || {};
  const prov = c.provenance || {};
  const versionsPresent =
    _text(versions.topology_version_id) || _text(prov.topology_version_id)
    || _text(versions.mapping_version_id) || _text(prov.mapping_version_id)
    || _text(versions.model_set_id) || _text(prov.model_version_id);
  return {
    id: id || `${_text(c.row_id) || 'row'}@${_text(c.reader_id) || 'reader'}`,
    value: view.value,
    watts: _absent(power.estimated_power_w) ? null : power.estimated_power_w,
    status_text: _statusText(c) || 'Unknown',
    identifiability: identifiability || 'unknown',
    // Bounds are always present as an object (HB §18: absence is None, never
    // 0.0).  A cell that published no interval still explains that honestly:
    // lower_w and upper_w are null rather than invented zeros.
    bounds: { lower_w: _absent(low) ? null : low, upper_w: _absent(high) ? null : high },
    provenance_drill: _provenanceDrill(c, payload),
    versions_present: Boolean(versionsPresent),
  };
}

// HA entity attributes for every device estimate.  Per HB §18 / H1, a device
// with no MEASURED (or ESTIMATED+IDENTIFIABLE) value exposes None for its power
// and its lower/upper bounds, plus the three version ids and the status.
function _haAttribute(cell, payload) {
  const c = cell || {};
  const view = cellView(c);
  const power = c.power || {};
  const bounds = power.bounds || {};
  const low = bounds.lower_w !== undefined ? bounds.lower_w : bounds.low;
  const high = bounds.upper_w !== undefined ? bounds.upper_w : bounds.high;
  const prov = c.provenance || {};
  const versions = (payload && payload.versions) || {};
  const noNumber = view.category === 'unknown' || view.category === 'not_observable'
    || view.category === 'group_only' || _absent(power.estimated_power_w);
  return {
    status: _text(power.measurement_status) || view.category,
    identifiability: _text(c.identifiability) || 'unknown',
    lower_w: _absent(low) ? null : low,
    upper_w: _absent(high) ? null : high,
    group_id: _text(c.group_id),
    point_w: noNumber ? null : power.estimated_power_w,
    provisional: String(view.category) === 'provisional'
      || String((c.mapping || {}).mapping_status || '').toLowerCase() === 'provisional',
    topology_version_id: _text(prov.topology_version_id) || _text(versions.topology_version_id),
    mapping_version_id: _text(prov.mapping_version_id) || _text(versions.mapping_version_id),
    model_version_id: _text(prov.model_version_id) || _text(versions.model_set_id),
  };
}

// The whole view model for the v3 overview.  Cells are de-duplicated by
// (row_id, reader_id) so nested readers do not render a value twice, and a
// group member never masquerades as a measured per-device number.
function v3ViewModel(payload) {
  const data = payload || {};
  const cells = Array.isArray(data.cells) ? data.cells : [];
  const seen = new Set();
  const renderedNumbers = [];
  const haAttributes = {};
  const groups = [];
  const readers = [];
  const unknown = [];
  const summary = {
    mapping_version_id: _text(data.mapping_version_id),
    generated_at: _text(data.generated_at) || null,
    measured_w: null, identified_w: null, group_w: null, unknown_w: null, residual_w: null,
  };

  for (const cell of cells) {
    const c = cell || {};
    const key = `${_text(c.row_id) || ''}|${_text(c.reader_id) || ''}`;
    if (!seen.has(key)) {
      seen.add(key);
      renderedNumbers.push(_renderedNumber(c, data));
    }
    const ident = String(c.identifiability || '').toLowerCase();
    const kind = String(c.row_kind || '');
    if (kind === 'group') {
      groups.push(renderedNumbers.find((n) => n.id === `${_text(c.row_id)}@${_text(c.reader_id)}`));
    } else if (kind === 'unknown_profile') {
      unknown.push(renderedNumbers.find((n) => n.id === `${_text(c.row_id)}@${_text(c.reader_id)}`));
    } else if (kind === 'reader_residual') {
      readers.push(renderedNumbers.find((n) => n.id === `${_text(c.row_id)}@${_text(c.reader_id)}`));
    }
    if (kind === 'device' && _text(c.row_id)) haAttributes[String(c.row_id)] = _haAttribute(c, data);
  }

  const total = data.physical_total || {};
  summary.measured_w = _absent(total.measured_w) ? null : total.measured_w;
  summary.identified_w = _absent(total.identified_w) ? null : total.identified_w;
  summary.group_w = _absent(total.group_w) ? null : total.group_w;
  summary.unknown_w = _absent(total.unknown_w) ? null : total.unknown_w;
  summary.residual_w = _absent(total.residual_w) ? null : total.residual_w;
  // dev.52 item 10: additive off-grid identified estimate; absent -> null
  // so older payloads render unchanged.
  const uncelled = total.identified_uncelled_w !== undefined
    ? total.identified_uncelled_w
    : (data.identified_uncelled_w !== undefined ? data.identified_uncelled_w : null);
  summary.identified_uncelled_w = _absent(uncelled) || !Number.isFinite(Number(uncelled))
    ? null : Number(uncelled);

  const readerTotals = data.reader_totals || {};
  const readerRows = Object.keys(readerTotals).sort().map((reader) => {
    const t = readerTotals[reader] || {};
    return {
      reader_id: reader,
      measured_w: _absent(t.measured_w) ? null : t.measured_w,
      residual_w: _absent(t.residual_w) ? null : t.residual_w,
      unknown_w: _absent(t.unknown_w) ? null : t.unknown_w,
      drill: `/matrix/readers/${encodeURIComponent(reader)}`,
    };
  });

  return {
    rendered_numbers: renderedNumbers.filter(Boolean),
    ha_attributes: haAttributes,
    groups: groups.filter(Boolean),
    readers: readerRows,
    unknown: unknown.filter(Boolean),
    residual: readers.filter(Boolean),
    summary,
  };
}

// A bound pair in words.  An absent lower/upper is "unknown", never a unitless
// dash joined to a watt figure (0.00 W – — reads as a broken number).
function boundsText(bounds) {
  if (!bounds || typeof bounds !== 'object') return '—';
  const low = bounds.lower_w;
  const high = bounds.upper_w;
  const hasLow = low !== null && low !== undefined;
  const hasHigh = high !== null && high !== undefined;
  if (!hasLow && !hasHigh) return '—';
  const lowText = hasLow ? watts(low) : 'lower bound unknown';
  const highText = hasHigh ? watts(high) : 'upper bound unknown';
  if (!hasLow) return `${highText} max`;
  if (!hasHigh) return `${lowText} – upper bound unknown`;
  return `${lowText} – ${highText}`;
}

// A numeric cell rendered as a card row: status + identifiability + provenance
// link, with bounds but never a fabricated watt for UNKNOWN / group members.
function _numberRow(item) {
  const attrs = {
    class: 'v3-number-row',
    dataset: { status: String(item.status_text).toLowerCase().replace(/\s+/g, '_') },
  };
  const idNode = item.raw_id && String(item.raw_id) !== String(item.id)
    ? el('span', { class: 'v3-number-id', title: _rawTitle(item.id, item.raw_id) }, [
        item.id,
        _rawIdSpan(item.raw_id),
      ])
    : el('span', { class: 'v3-number-id' }, item.id);
  if (item.plain) {
    return el('div', attrs, [
      idNode,
      el('strong', { class: 'v3-number-value' }, item.value === '—' ? '—' : item.value),
      el('a', { class: 'v3-provenance', href: `#${item.provenance_drill}` }, 'Why?'),
    ]);
  }
  return el('div', attrs, [
    idNode,
    el('strong', { class: 'v3-number-value' }, item.value === '—' ? '—' : item.value),
    badge(item.status_text, item.status_text === 'Unknown' ? 'mute' : 'info'),
    badge(label(item.identifiability), 'warn'),
    item.bounds
      ? el('span', { class: 'stat-hint' }, boundsText(item.bounds))
      : el('span', { class: 'stat-hint' }, 'no bounds published'),
    el('a', { class: 'v3-provenance', href: `#${item.provenance_drill}` }, 'Why?'),
  ]);
}

// dev.48: an explicit UTC wall-time stamp for the comparison note.  The
// panel never prints a bare local clock time.
function _utcStamp(iso) {
  const raw = iso === null || iso === undefined ? '' : String(iso).trim();
  if (!raw) return '';
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} `
    + `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())} UTC`;
}

const _nearW = (a, b) => {
  const left = a === null || a === undefined ? 0 : Number(a);
  const right = b === null || b === undefined ? 0 : Number(b);
  if (!Number.isFinite(left) || !Number.isFinite(right)) return false;
  return Math.abs(left - right) <= 0.01;
};

// Whether the matrix physical_total and the snapshot reconciliation describe
// the same balance at one instant.  The matrix counts a directly measured
// load under ``measured_w`` while the reconciliation counts it under
// ``identified_w``, so the identified comparison adds Measured back; total,
// group, unknown and residual must agree within 0.01 W.
function _matrixMatchesReconciliation(s, recon) {
  if (!recon || recon.legacy) return false;
  const mIdentified = s.identified_w !== null && s.identified_w !== undefined
    ? Number(s.identified_w) : Number(s.measured_w || 0);
  const mMeasured = s.measured_w === null || s.measured_w === undefined ? 0 : Number(s.measured_w);
  const mTerms = [mMeasured, mIdentified, s.group_w, s.unknown_w, s.residual_w]
    .map((v) => (v === null || v === undefined ? null : Number(v)))
    .filter((v) => v !== null && Number.isFinite(v));
  const mTotal = mTerms.reduce((acc, v) => acc + v, 0);
  const rTerms = [recon.identified, recon.group, recon.unknown, recon.residual]
    .map((v) => (v === null || v === undefined ? null : Number(v)))
    .filter((v) => v !== null && Number.isFinite(v));
  const rTotal = rTerms.reduce((acc, v) => acc + v, 0);
  return _nearW(mIdentified + mMeasured, recon.identified)
    && _nearW(s.group_w, recon.group)
    && _nearW(s.unknown_w, recon.unknown)
    && _nearW(s.residual_w, recon.residual)
    && _nearW(mTotal, rTotal);
}

// The summary card always says where its numbers came from.  The live /matrix
// payload carries physical_total and reader_totals; when that request was
// unavailable the overview derives a payload from the snapshot and must not
// claim it came from GET /api/v1/matrix (P0-6).
function matrixSummaryCard(model, { fromMatrix = true, snapshot = null, matrix = null } = {}) {
  const s = model.summary || {};
  // P0 (dev.13): the headline figures are the SAME source as Reconciliation
  // (snapshot.reconciliation) and use the same labels.  The matrix payload's
  // physical_total counts a measured load under ``measured_w`` while the
  // reconciliation counts it under ``identified_w``; reading the two
  // independently made "Identified —" sit beside "Identified 0.30 W".
  const recon = snapshot && snapshot.reconciliation ? _reconciliation(snapshot.reconciliation, snapshot) : null;
  let identified = s.identified_w !== null && s.identified_w !== undefined ? s.identified_w : s.measured_w;
  let group = s.group_w;
  let unknown = s.unknown_w;
  let residual = s.residual_w;
  if (recon && !recon.legacy) {
    identified = recon.identified;
    group = recon.group;
    unknown = recon.unknown;
    residual = recon.residual;
  }
  const unknownText = unknown === null || unknown === undefined ? UNKNOWN_NOT_KNOWN : watts(unknown);
  const foot = fromMatrix
    ? 'From the matrix summary, reconciled with the snapshot. Columns are never summed across readers.'
    : 'Derived from the snapshot; GET /api/v1/matrix was not available. Columns are never summed across readers.';
  // dev.48: never claim "Same figures as Reconciliation" unconditionally.  The
  // matrix view and the snapshot reconciliation are two reads at two instants
  // and can disagree; say which one holds and stamp both when they differ.
  let compareText = 'Each number carries its own status and provenance in the cell drill-down.';
  if (recon && !recon.legacy) {
    if (_matrixMatchesReconciliation(s, recon)) {
      compareText = 'Total, group and residual match Reconciliation; the identified figure here excludes '
        + 'directly measured loads (reported separately as Measured). Each number carries its own status '
        + 'and provenance in the cell drill-down.';
    } else {
      const matrixStamp = _utcStamp(s.generated_at);
      const snapStamp = _utcStamp(snapshot.observed_at || snapshot.computed_at || snapshot.timestamp);
      const stamps = [];
      if (matrixStamp) stamps.push(`matrix generated at ${matrixStamp}`);
      if (snapStamp) stamps.push(`snapshot at ${snapStamp}`);
      if (!stamps.length) stamps.push('snapshot stamp unavailable');
      compareText = `The matrix view and the snapshot Reconciliation differ (${stamps.join(', ')}). `
        + 'Each keeps its own values and stamp; the cell drill-down shows per-cell provenance.';
    }
  }
  // dev.52 item 10: disclose an identified estimate with no matrix cell only
  // when the additive field is present and non-zero; absent -> silent.
  const uncelled = s.identified_uncelled_w;
  const offGridNote = uncelled !== null && uncelled !== undefined && Number(uncelled) > 0
    ? el('p', { class: 'stat-hint matrix-offgrid-note', style: 'margin-top:10px' },
        `${_offGridWatts(uncelled)} identified estimate has no matrix cell (off-grid)`)
    : null;
  // dev.72 item 479: the Identified figure keeps its published value, but
  // when the snapshot/matrix it comes from carries a not-fresh stored
  // estimate the card says so plainly.
  const staleNoteText = storedEstimateListCaveat([
    ...((snapshot && Array.isArray(snapshot.device_estimates)) ? snapshot.device_estimates : []),
    ...((matrix && Array.isArray(matrix.cells)) ? matrix.cells : []),
  ]);
  const staleNote = staleNoteText
    ? el('p', { class: 'stat-hint stored-estimate-caveat matrix-summary-stale-caveat', style: 'margin-top:10px' },
        staleNoteText)
    : null;
  return card('Matrix summary', [
    kv([
      ['Identified', watts(identified)],
      ['Group', watts(group)],
      ['Unknown loads', unknownText],
      ['Measured residual', watts(residual)],
      ['Mapping version', _versionValue(s.mapping_version_id)],
    ]),
    staleNote,
    offGridNote,
    el('div', { class: 'stat-hint', style: 'margin-top:10px' }, compareText),
  ], { foot });
}

function _numberCard(title, items, foot, emptyText = 'No values published for this cycle.', limit = null) {
  const list = Array.isArray(items) ? items : [];
  if (!list.length) {
    return card(title, [el('p', { class: 'stat-hint' }, emptyText)], { foot });
  }
  // A long list stays bounded: only the first ``limit`` rows paint in the
  // card body, the rest sit behind a native closed <details> (no JS, CSP-safe,
  // still in the DOM for find-in-page once opened).
  let body;
  if (typeof limit === 'number' && limit > 0 && list.length > limit) {
    const closed = `Show all ${list.length} (${list.length - limit} more)`;
    const summary = el('summary', {}, closed);
    const disclosure = el('details', { class: 'more-rows' }, [summary,
      el('div', { class: 'more-rows-body' }, list.slice(limit).map(_numberRow)),
    ]);
    // Keep the summary honest after opening: the rows are now on screen, so
    // "(N more)" would be false (CSP-safe listener, no inline handler).
    disclosure.addEventListener('toggle', () => {
      summary.textContent = disclosure.open
        ? `Showing all ${list.length} — collapse`
        : closed;
    });
    body = [...list.slice(0, limit).map(_numberRow), disclosure];
  } else {
    body = list.map(_numberRow);
  }
  return card(title, body, { foot });
}

// U2: build a MatrixPayload-shaped view from the snapshot/devices/residuals the
// overview already fetches.  This avoids a second /matrix request on first
// render (the Matrix tab owns that request) and never calls the legacy
// /mapping.  v3 fields are read verbatim; a legacy result is rendered with its
// published status/identifiability and honest bounds, never an invented number.
function overviewMatrixPayload(snapshot, devices, residuals, matrix = null) {
  // The live GET /matrix payload is the authoritative matrix: it carries the
  // engine's own physical_total and reader_totals and the human row/column
  // labels.  Use it verbatim when the overview fetched it (P0-1/P0-2/P0-6);
  // only derive a smaller payload from the snapshot when /matrix was absent.
  if (matrix && typeof matrix === 'object' && Array.isArray(matrix.cells)) {
    return matrix;
  }
  const snap = snapshot || {};
  const list = Array.isArray(devices) ? devices : [];
  const cells = [];
  const add = (rowId, readerId, rowKind, estimate) => {
    if (!rowId || !readerId) return;
    const e = estimate || {};
    cells.push({
      row_id: String(rowId),
      reader_id: String(readerId),
      row_kind: rowKind,
      identifiability: e.identifiability || 'unknown',
      group_id: e.group_id || null,
      power: {
        measurement_status: e.status || e.measurement_status || null,
        estimated_power_w: _absent(e.point_w)
          ? (_absent(e.power_w) ? null : e.power_w) : e.point_w,
        bounds: e.bounds || null,
      },
      mapping: { mapping_status: e.mapping_status || null, observability: e.observability || null },
      provenance: e.provenance || {},
    });
  };
  (Array.isArray(snap.device_estimates) ? snap.device_estimates : []).forEach((e) => {
    const readers = Array.isArray(e && e.source_reader_ids) ? e.source_reader_ids : [null];
    readers.forEach((r) => add(e && e.subject_id, r, 'device', e));
  });
  (Array.isArray(snap.group_estimates) ? snap.group_estimates : []).forEach((e) => {
    const readers = Array.isArray(e && e.source_reader_ids) ? e.source_reader_ids : [null];
    readers.forEach((r) => add(e && e.group_id, r, 'group', { ...e, identifiability: 'group_identifiable' }));
  });
  (Array.isArray(snap.unknown_estimates) ? snap.unknown_estimates : []).forEach((e) => {
    add(e && e.scope_reader_id, e && e.scope_reader_id, 'unknown_profile',
      { ...e, identifiability: 'insufficient_evidence', status: 'estimated' });
  });
  // The legacy /devices shape: a group placeholder (0 W) is never a number.
  list.forEach((d) => {
    const r = d && d.latest_result;
    if (!r) return;
    const ident = Array.isArray(r.group_members) && r.group_members.length
      ? 'non_identifiable' : (r.identifiable === false ? 'non_identifiable' : 'identifiable');
    add(d.device_id, (r.supporting_ct_channels || [])[0] || 'reader', 'device', {
      ...r,
      identifiability: ident,
      bounds: (!_absent(r.min_w) || !_absent(r.max_w))
        ? { lower_w: r.min_w ?? null, upper_w: r.max_w ?? null } : null,
      power_w: r.power_w_is_placeholder ? null : r.power_w,
    });
  });
  const recon = snap.reconciliation || {};
  const total = {
    measured_w: recon.main_w ?? recon.main_power_w ?? null,
    identified_w: recon.identified_w ?? null,
    group_w: recon.group_w ?? null,
    unknown_w: recon.unknown_w ?? null,
    residual_w: recon.residual_w ?? recon.unknown_residual_w ?? null,
  };
  // ``reader_totals`` come from the fetched /matrix payload when present; a
  // derived payload has none, and the reader card simply stays empty.
  const readerTotals = matrix && typeof matrix === 'object' && matrix.reader_totals
    ? matrix.reader_totals
    : {};
  return {
    mapping_version_id: (snap.versions && snap.versions.mapping_version_id) || null,
    versions: snap.versions || {},
    cells,
    reader_totals: readerTotals,
    physical_total: total,
  };
}

// U2: fetch only what the overview renders.  The old fetchOverview() also
// requested the flat /mapping payload on first render; that card is gone, so
// this local fetch deliberately omits /mapping (core.js is not owned by U2).
async function fetchOverviewV3(signal) {
  const [health, status, snapshot, devices, residuals, matrix, tree] = await Promise.all([
    get('/health', signal),
    get('/status', signal).catch(() => null),
    get('/snapshot', signal).catch(() => null),
    get('/devices', signal).catch(() => []),
    get('/residuals', signal).catch(() => null),
    // The live matrix (physical_total, reader_totals, row labels).  Tolerated
    // as null so an engine without the route still renders the overview.
    get('/matrix', signal).catch(() => null),
    // Item 190: the active topology tree; tolerated as null so an older engine
    // without the route keeps the raw overview.
    get('/topology/tree', signal).catch(() => null),
  ]);
  return { health, status, snapshot, devices, residuals, matrix, tree };
}

async function renderOverview(root, signal) {
  const fetched = await fetchOverviewV3(signal);
  if (signal.aborted) return;
  const { health, status, snapshot, devices, residuals, tree } = fetched;
  // Item 190: off-tree device/component cells are neutralised before any card
  // or count reads the matrix; the original payload is untouched.
  const placed = placedDeviceIds(tree);
  const matrix = fetched.matrix
    ? neutraliseOffTreeCells(fetched.matrix, placed)
    : fetched.matrix;
  // U2: the flat /mapping card is gone, and the first render never calls
  // /mapping.  The live /matrix payload (fetched above, tolerated as null)
  // supplies the physical total, reader totals and human labels; without it
  // the v3 cards read the snapshot/devices data the overview already fetched.

  state.lastHealth = health;
  state.lastSnapshot = snapshot;
  state.lastDevices = devices;
  state.lastMatrix = matrix;
  state.lastEndpoints = null;
  const maps = buildLabelMaps(matrix, null);
  setConnection(health);
  setFooter(health);
  root.append(overviewHeader());

  const recon = (snapshot && snapshot.reconciliation) || {};
  const topology = (health.details && health.details.topology) || {};

  if (topology.configured === false) {
    root.append(
      notice(
        'No topology configured',
        topology.reason ||
          'The engine is ingesting samples but has no CT topology, so it cannot emit device values. Configure the connection in the WattMosaic integration.',
        'warn'
      )
    );
  }
  if (health.status === 'error') {
    root.append(
      notice(
        'Engine reports an error',
        health.database && health.database !== 'ok'
          ? `Database: ${health.database}`
          : 'See Diagnostics for the full report.',
        'bad'
      )
    );
  }

  const firstRun = overviewFirstRunState(health, status, recon, snapshot);
  // One status callout on the Overview (dev.17): the first-run "Still
  // learning" explanation (Accounted for, Snapshot quality, nothing to do) is
  // appended inside the banner body instead of stacking a second notice.
  const firstRunDetail = firstRun && firstRun.children && firstRun.children[1]
    && firstRun.children[1].children && firstRun.children[1].children[1]
    ? String(firstRun.children[1].children[1].textContent || '')
    : null;
  const banner = renderStatusBanner(statusBanner(health, status, snapshot, null, null), firstRunDetail);
  if (banner) root.append(banner);
  if (firstRun && (!banner || banner.dataset.merged !== 'true')) root.append(firstRun);
  root.append(overviewStats(health, status, recon, snapshot));
  root.append(overviewHero(recon, health, snapshot));

  const cols = el('div', { class: 'grid cols-2' }, [
    reconciliationCard(recon, snapshot, matrix, tree),
    systemCard(health, status, snapshot),
  ]);
  root.append(cols);

  root.append(overviewDevices(devices, snapshot, matrix, maps, placed));

  const groupRanges = slots.groupRangesCard ? slots.groupRangesCard(devices) : null;
  if (groupRanges) root.append(groupRanges);
  // The Overview shows the latest residual rows open (never a count line with
  // a hidden/empty block); when /residuals has no usable components the card
  // is omitted entirely.
  const decomp = overviewResidualDecomposition(residuals, maps);
  if (decomp) root.append(decomp);

  // U2 v3 cards, built from the data this view already fetched.
  const derived = overviewMatrixPayload(snapshot, devices, residuals, matrix);
  const model = v3ViewModel(derived);
  if (!model.rendered_numbers.length && !residuals) {
    root.append(emptyState(
      'Matrix v3 unavailable',
      'No v3 estimate or matrix payload was published yet. The summary, group, residual and unknown cards need one; no value is guessed in the meantime.'
    ));
  } else {
    overviewMatrixCards(root, derived, snapshot, matrix);
  }
}

function overviewMatrixCards(root, payload, snapshot = null, matrix = null) {
  const model = v3ViewModel(payload);
  const maps = buildLabelMaps(matrix, null);
  const recon = (snapshot && snapshot.reconciliation) || {};
  const fromMatrix = Boolean(matrix && Array.isArray(matrix.cells));
  root.append(matrixSummaryCard(model, { fromMatrix, snapshot, matrix }));
  root.append(_numberCard(
    'Group estimates',
    model.groups,
    'A group is observable only as its SUM. Members show "—", never a per-device watt.',
    'No groups yet — groups appear when loads share a circuit'
  ));
  const readerResiduals = model.readers.filter((r) => !_absent(r.residual_w));
  const readerFoot = model.readers.length
    ? (readerResiduals.length < model.readers.length
        ? `${readerResiduals.length} of ${model.readers.length} readers published a residual; the rest reported none in this window. Residual is a signed measurement of what a reader could not attribute — never a device.`
        : 'Residual is a signed measurement of what a reader could not attribute — never a device.')
    : 'Residual is a signed measurement of what a reader could not attribute — never a device.';
  root.append(_numberCard(
    'Residual by reader',
    readerResiduals.map((r) => ({
      id: displayReader(r.reader_id, maps),
      raw_id: _absent(r.reader_id) ? null : String(r.reader_id),
      value: _absent(r.residual_w) ? '—' : watts(r.residual_w),
      status_text: 'Reader residual',
      identifiability: 'identifiable',
      bounds: null,
      provenance_drill: r.drill,
      plain: true,
    })),
    readerFoot,
    'No reader residuals published for this cycle.',
    6
  ));
  // The snapshot reconciliation can report unknown_w (the engine's estimate
  // of unknown load) while /matrix publishes no per-reader unknown-profile
  // rows (dev.15: unknown_w 102 W, unknown_estimates []).  The card must
  // agree with Reconciliation instead of saying none was published.
  const reconView = _reconciliation(recon, snapshot);
  const provenance = _unknownProvenanceText(snapshot);
  const unknownEmpty = reconView.unknown !== null && !reconView.legacy
    ? `The engine reports ${watts(reconView.unknown)} of unknown load this cycle in Reconciliation; `
      + (provenance
        ? `published provenance: ${provenance}.`
        : 'no per-reader unknown-load detail was published.')
    : 'No unknown loads published for this cycle.';
  root.append(_numberCard(
    'Unknown loads',
    model.unknown,
    provenance
      ? `Published provenance: ${provenance}. ${_unknownProvenanceNote(snapshot)}`
      : _unknownProvenanceNote(snapshot),
    unknownEmpty
  ));
}

// Resolve a reader id through the labels map for display; the raw id stays
// available in the link target and title.
function displayReader(id, maps) {
  if (_absent(id)) return '—';
  const raw = String(id);
  if (!maps || !maps.readers) return raw;
  const counts = maps.counts || labelCounts(maps);
  return displayLabel('reader', raw, maps, { duplicates: counts });
}

// Plain whole-home state for the first run (dev.13): "Still learning — 1 of
// 34 devices measured yet", and one sentence explaining why Snapshot quality
// can read 98% while Accounted for reads 0%: the snapshot score is reader
// freshness/reading quality, not the share of power explained.
function overviewFirstRunState(health, status, recon, snapshot) {
  // Home Assistant disconnected: the banner already says so and nothing can be
  // ingested.  "Nothing to do — results appear as readers report" is false
  // while disconnected, so the first-run notice stays silent (dev.15).
  if (haConnected(health, status, null) === false) return null;
  const snap = snapshot || {};
  const r = _reconciliation(recon, snap);
  // One shared count builder: the notice's number always equals the banner's.
  const firstCounts = estimateCounts(snapshot, health);
  const deviceTotal = firstCounts.loads;
  if (!deviceTotal) return null;
  const measured = firstCounts.estimated === null ? 0 : firstCounts.estimated;
  const main = r.main;
  const accounted = r.accounted;
  // Only the first-run state: fewer than half the measured mains explained.
  if (!(accounted === null || accounted === undefined || accounted < 0.5)) return null;
  const quality = _snapshotQuality(snap);
  const qualityText = quality.score !== null ? `Snapshot quality ${percent(quality.score, 0)} is how fresh and clean the reader readings are — not how much power is explained.` : '';
  // The banner already states the estimate count and the persisted-observation
  // sentence; this notice adds only what the banner lacks — accounted-for %,
  // snapshot quality and the "nothing to do" line — so the page says each
  // fact once (dev.30 trust fix).
  const parts = [];
  const staleAttributed = storedEstimateListCaveat(
    Array.isArray(snap.device_estimates) ? snap.device_estimates : []) !== null;
  if (r.identified !== null || r.group !== null) {
    const explained = (Number(r.identified) || 0) + (Number(r.group) || 0);
    if (main !== null && main > 0) {
      const clause = staleAttributed
        ? '; that attributed figure is a stored estimate, not fresh (not a live reading)'
        : '';
      parts.push(`Accounted for says ${accountedText(accounted, r.legacy)} because only ${watts(explained)} of ${watts(main)} is attributed to a device${clause}.`);
    }
  }
  if (qualityText) parts.push(qualityText);
  parts.push(status && status.learning && status.learning.active
    ? 'Nothing to do — results appear here as readers report and the engine learns.'
    : 'Results appear here as readers report.');
  return notice('Still learning', parts.join(' '), 'info');
}

function overviewHeader() {
  return el('div', { class: 'page-head' }, [
    el('div', {}, [
      el('h1', {}, 'Home overview'),
      el('p', { class: 'lede' },
        'Measured total, what the engine could attribute, and the residual it refuses to hide.'),
    ]),
    el('div', { class: 'head-actions' }, [
      el('button', { class: 'btn', type: 'button', onclick: () => render({ keepScroll: true }) }, 'Refresh'),
    ]),
  ]);
}

// The reconciliation shapes the panel can meet.  Contract 4.x publishes
// ReconciliationV3 (main_w, identified_w, group_w, unknown_w, residual_w,
// export_w, meter_spread_w); an engine that predates 4.x may still answer the
// legacy flat fields below.  Every card reads through this one normaliser so
// no number is read twice under two different names (P0-1).
function _reconciliation(recon, snapshot) {
  const r = recon || {};
  const snap = snapshot || {};
  const legacy = r.main_power_w !== undefined || r.unknown_residual_w !== undefined
    || r.accounted_fraction !== undefined;
  if (!legacy) {
    const main = _absent(r.main_w) ? null : Number(r.main_w);
    const identified = _absent(r.identified_w) ? null : Number(r.identified_w);
    const group = _absent(r.group_w) ? null : Number(r.group_w);
    const unknown = _absent(r.unknown_w) ? null : Number(r.unknown_w);
    const residual = _absent(r.residual_w) ? null : Number(r.residual_w);
    // "Accounted for" is derived, never copied: (identified + group) / main.
    let accounted = null;
    if (main !== null && Number.isFinite(main) && main > 0) {
      const parts = [identified, group].filter((v) => v !== null && Number.isFinite(v));
      if (parts.length) {
        accounted = parts.reduce((acc, v) => acc + v, 0) / main;
      }
    }
    return {
      legacy: false,
      main,
      identified,
      group,
      unknown,
      residual,
      export_w: _absent(r.export_w) ? null : Number(r.export_w),
      meter_spread_w: _absent(r.meter_spread_w) ? null : Number(r.meter_spread_w),
      accounted,
      direct_measured_w: identified,
      inferred_w: identified,
      model_estimated_w: group,
      configured_prior_w: null,
      unknown_residual_w: residual,
      reconciliation_error_w: _absent(r.reconciliation_error_w) ? null : Number(r.reconciliation_error_w),
      l1_power_w: _absent(r.l1_power_w) ? null : r.l1_power_w,
      l2_power_w: _absent(r.l2_power_w) ? null : r.l2_power_w,
      explanation: Array.isArray(r.explanation) ? r.explanation : [],
      reasons: Array.isArray(r.reasons) ? r.reasons : [],
      quality_status: (snap.system_quality && snap.system_quality.overall_score) !== undefined
        ? null : null,
    };
  }
  // Legacy flat shape (pre-4.x engine).
  const main = _absent(r.main_power_w) ? null : Number(r.main_power_w);
  return {
    legacy: true,
    main,
    identified: _absent(r.inferred_w) ? null : r.inferred_w,
    group: _absent(r.model_estimated_w) ? null : r.model_estimated_w,
    unknown: null,
    residual: _absent(r.unknown_residual_w) ? null : r.unknown_residual_w,
    export_w: null,
    meter_spread_w: null,
    accounted: _absent(r.accounted_fraction) ? null : r.accounted_fraction,
    direct_measured_w: r.direct_measured_w,
    inferred_w: r.inferred_w,
    model_estimated_w: r.model_estimated_w,
    configured_prior_w: r.configured_prior_w,
    unknown_residual_w: r.unknown_residual_w,
    reconciliation_error_w: r.reconciliation_error_w,
    l1_power_w: r.l1_power_w,
    l2_power_w: r.l2_power_w,
    explanation: Array.isArray(r.explanation) ? r.explanation : [],
    reasons: [],
    quality_status: r.quality_status,
  };
}

// The one sentence for a null unknown residual.  Absent is not zero: no
// numeric unknown load is published right now, not that the unknown part of
// the mains is 0 W (P0-1, HB §18, dev.53 P6: never claim a cause the engine
// does not publish).
const UNKNOWN_NOT_KNOWN = 'not yet known';

// Which time the snapshot was observed; fall back to when it was computed.
const _snapshotTime = (snapshot) => {
  const snap = snapshot || {};
  return snap.observed_at || snap.computed_at || snap.timestamp || null;
};

// Quality for the overview is the snapshot's own system_quality score; the
// /quality channel audit can differ (it counts readers with no sample).
const _snapshotQuality = (snapshot) => {
  const snap = snapshot || {};
  const q = snap.system_quality || snap.quality || null;
  if (!q) return { score: null, timestamp: null };
  return {
    score: _absent(q.overall_score) ? null : Number(q.overall_score),
    timestamp: q.timestamp || null,
  };
};

// The value text for the unknown residual stat card.  Number only: the card
// appends its own ``unit`` span ("W"), so returning ``watts(value)`` here
// printed "102 W W".  Digits follow ``watts`` (0 decimals at 100 W and up).
const _unknownText = (value) => {
  if (value === null || value === undefined) return UNKNOWN_NOT_KNOWN;
  const n = Number(value);
  if (!Number.isFinite(n)) return UNKNOWN_NOT_KNOWN;
  const abs = Math.abs(n);
  const d = abs >= 100 ? 0 : abs >= 10 ? 1 : 2;
  return num(n, d);
};

function overviewStats(health, status, recon, snapshot = null) {
  const r = _reconciliation(recon, snapshot);
  const snap = snapshot || state.lastSnapshot || null;
  const quality = _snapshotQuality(snap);
  // Legacy engines that predate system_quality still report a channel score.
  // Commented as the pre-4.x fallback only.
  let qualityScore = quality.score;
  if (qualityScore === null && !snap) {
    qualityScore =
      (status && status.quality && status.quality.overall_score) ??
      (state.lastSnapshot && state.lastSnapshot.quality && state.lastSnapshot.quality.overall_score);
  }
  // The unknown-load estimate and the measured (unattributed) residual are
  // different facts.  When the engine publishes no unknown-load model
  // (unknown_w === null) the tile leads with the Measured residual — its real
  // published number with the W unit, or an em dash with NO unit when there
  // is no number either — and one plain sentence; it is never called an
  // unknown load (HB §18).  A published unknown_w is the "Unknown loads"
  // figure (same label as Reconciliation); its hint names the measured
  // residual plainly so 6 W of unmodelled load is never read as "only 6 W is
  // unexplained" (dev.32 H2, Dana N1 / Marcus).  A legacy payload keeps its
  // own Unknown residual wording.
  // dev.33 I1: one shared rule (core.residualStat) for first paint and the
  // 8 s poll, so the tile never disagrees with itself after a poll tick.
  const tile = residualStat(recon);
  const residualTile = statCard(tile.label, tile.value, {
    unit: tile.unit,
    hint: tile.hint,
    tone: tile.tone,
  });
  const qualityHint = qualityScore === null || qualityScore === undefined
    ? 'No snapshot score yet — reader freshness, not explained power; the channel audit is under Data quality'
    : (quality.timestamp
        ? `Snapshot ${_utcTime(quality.timestamp)} (${ago(quality.timestamp)}) — reader freshness, not explained power; the channel audit is under Data quality`
        : 'Latest snapshot score — reader freshness, not explained power; the channel audit is under Data quality');
  // dev.37: while Home Assistant is disconnected the cached snapshot power is
  // last-known, never live; one shared rule (core.mainPowerStat) keeps the
  // first paint and the 8 s poll in step.
  const mainTile = mainPowerStat(r.main, {
    haDown: haConnected(health, status, null) === false,
    snapshot: snap,
  });
  return el('div', { class: 'grid cols-5', style: 'margin-bottom:16px' }, [
    statCard(mainTile.label, mainTile.value, {
      unit: mainTile.unit,
      hint: mainTile.hint,
      tone: mainTile.tone,
    }),
    statCard('Accounted for', accountedText(r.accounted, r.legacy), {
      hint: r.accounted === null
        ? 'Attributed to a device'
        : (r.accounted > 0 && r.accounted < 0.005 && !r.legacy
            ? 'Under 0.5% of main power is attributed to a device yet'
            : 'Attributed to a device'),
      tone: r.accounted === null ? null : r.accounted >= 0.8 ? 'ok' : r.accounted >= 0.4 ? 'warn' : null,
    }),
    residualTile,
    statCard('Engine', label(health.status), {
      hint: health.engine_version ? `v${health.engine_version}` : '',
      tone: toneFor(health.status),
    }),
    statCard('Snapshot quality', qualityScore === null || qualityScore === undefined ? '—' : percent(qualityScore, 0), {
      hint: qualityHint,
      tone: qualityScore === null || qualityScore === undefined ? null
        : qualityScore >= 0.85 ? 'ok' : qualityScore >= 0.6 ? 'warn' : 'bad',
    }),
  ]);
}

// Absolute UTC wall time (23:09 UTC) so a "9m ago" hint is traceable.
function _utcTime(iso) {
  const date = new Date(String(iso));
  if (Number.isNaN(date.getTime())) return '';
  const hh = String(date.getUTCHours()).padStart(2, '0');
  const mm = String(date.getUTCMinutes()).padStart(2, '0');
  return `${hh}:${mm} UTC`;
}

function overviewHero(recon, health, snapshot) {
  const r = _reconciliation(recon, snapshot);
  const snap = snapshot || null;
  const topology = (health && health.details && health.details.topology) || {};
  const versions = (snap && snap.versions) || {};
  const topologyVersion = topology.version || versions.topology_version_id || null;
  // The topology state is the engine-published edge state (ADR-0043:
  // structural, not a terminal "confirmed").  A legacy engine may only report
  // status, which is kept as the fallback.
  const topologyState = topology.state || topology.status || null;
  const quality = _snapshotQuality(snap);
  const updatedAt = _snapshotTime(snap) || recon.timestamp || null;

  const total = el('div', { class: 'hero-total' }, [
    el('span', { class: 'watts' }, r.main === null ? '—' : num(r.main, 0)),
    el('span', { class: 'unit' }, 'W'),
  ]);

  // Phase values are optional: a single-phase install reports neither, and
  // two "—" pills would imply a measurement that does not exist.
  const hasPhases =
    (r.l1_power_w !== null && r.l1_power_w !== undefined) ||
    (r.l2_power_w !== null && r.l2_power_w !== undefined);
  const phases = hasPhases
    ? el('div', { class: 'hero-phases' }, [
        phasePill('L1', r.l1_power_w),
        phasePill('L2', r.l2_power_w),
      ])
    : null;

  const qualityText = quality.score !== null && quality.score !== undefined
    ? `${percent(quality.score, 0)}${quality.timestamp ? ` · ${ago(quality.timestamp)}` : ''}`
    : label(r.quality_status);
  const meta = el('div', { class: 'hero-meta' }, [
    el('span', {}, [
      'Topology ',
      _versionValue(topologyVersion),
      ` · ${label(topologyState)}`,
    ]),
    el('span', {}, `Updated ${updatedAt ? ago(updatedAt) : '—'}`),
    el('span', {}, `Snapshot quality ${qualityText}`),
  ]);

  const main = el('section', { class: 'card hero-main' }, [
    el('div', { class: 'stat-label' }, 'Total incoming power'),
    total,
    phases,
    meta,
  ]);

  const breakdown = reconciliationBreakdown(recon, snapshot);
  const side = card('Where the watts went', [breakdown], {
    foot: 'Measured residual is what the engine could not attribute. It is never redistributed to a device.',
  });

  return el('div', { class: 'hero' }, [main, side]);
}

function phasePill(name, value) {
  return el('div', { class: 'phase-pill' }, [
    el('div', { class: 'lbl' }, name),
    el('div', { class: 'v' }, value === null || value === undefined ? '—' : watts(value)),
  ]);
}

function reconciliationBreakdown(recon, snapshot = null) {
  const r = _reconciliation(recon, snapshot);
  // Contract 4.x split: direct measured == identified, model estimated ==
  // group; the legacy flat vocabulary is kept below for an old engine.
  const noUnknownModel = !r.legacy && r.unknown === null;
  const rows = r.legacy
    ? [
        ['direct_measured', 'Direct measured', r.direct_measured_w, 'var(--ok)'],
        ['inferred', 'Inferred', r.inferred_w, 'var(--info)'],
        ['model_estimated', 'Model estimated', r.model_estimated_w, 'var(--accent)'],
        ['configured_prior', 'Configured prior', r.configured_prior_w, 'var(--warn)'],
        ['unknown', 'Measured residual', r.residual, 'var(--mute)'],
      ].filter(([, , value]) => value !== undefined)
    : [
        ['direct_measured', 'Identified', r.identified, 'var(--ok)'],
        ['model_estimated', 'Group', r.group, 'var(--accent)'],
        ['unknown', 'Measured residual', r.residual, 'var(--mute)'],
      ].filter(([key, , value]) => (value !== null && value !== undefined)
        || (noUnknownModel && key === 'unknown'));

  const total = Math.max(
    Number(r.main) || 0,
    rows.reduce((acc, [, , value]) => acc + (Number(value) || 0), 0)
  );

  const meter = el(
    'div',
    { class: 'meter', role: 'img', 'aria-label': 'Power attribution breakdown' },
    rows.map(([key, , value]) => {
      const pct = total > 0 ? (Math.max(0, Number(value) || 0) / total) * 100 : 0;
      return el('span', {
        class:
          key === 'direct_measured'
            ? 'seg-direct'
            : key === 'inferred'
              ? 'seg-inferred'
              : key === 'model_estimated'
                ? 'seg-model'
                : key === 'configured_prior'
                  ? 'seg-prior'
                  : 'seg-unknown',
        style: `width:${pct.toFixed(2)}%`,
        title: `${label(key)} ${watts(value)}`,
      });
    })
  );

  const legend = el(
    'div',
    { class: 'legend' },
    [
      ...rows.map(([key, name, value, colour]) =>
        el('span', { class: 'legend-item' }, [
          el('span', { class: 'legend-swatch', style: `background:${colour}` }),
          el('span', {}, name),
          el('span', { class: 'val' }, watts(value)),
          !r.legacy && key === 'unknown' && r.unknown === null
            ? el('span', {
                class: 'stat-hint legend-note',
                dataset: { reason: absentReason('matrix', { unknown_model: true }) },
              }, 'not attributed to any device')
            : null,
        ])
      ),
    ].filter(Boolean)
  );

  return el('div', {}, [meter, legend]);
}

// Item 222: mirrors engine `placement_nests`.  A placement only nests its
// reader when it is confident: structural, high band, medium band with
// score >= 0.05, or both_legs.  A low / low_confidence placement (e.g. a stale
// candidate edge scoring 0.0) must never hide a root reader from mains.
const SCORE_MEDIUM = 0.05;

function _placementNests(placement) {
  if (!placement || typeof placement !== 'object') return false;
  const both = Array.isArray(placement.both_legs) ? placement.both_legs : [];
  if (both.length) return true;
  const parent = placement.parent;
  if (parent === null || parent === undefined || String(parent) === '') return false;
  if (placement.reason === 'structural') return true;
  const band = String(placement.band || '');
  if (band === 'low' || placement.reason === 'low_confidence') return false;
  if (band === 'medium') {
    const score = Number(placement.score);
    return Number.isFinite(score) && score >= SCORE_MEDIUM;
  }
  // High band, or a legacy/partial placement without a band: trust the link.
  return true;
}

// Item 219/222: readers the active placement tree confidently draws under
// another reader.  The engine's shared root definition drops these from mains,
// so the Overview must drop them from the Included meters list and the
// nested-reader note too.  With no placement data this stays empty and the
// old matrix-column fallback is unchanged.
function _placedChildReaders(tree) {
  const out = new Set();
  const placements = tree && typeof tree === 'object' ? tree.placements : null;
  if (!placements || typeof placements !== 'object') return out;
  for (const id of Object.keys(placements)) {
    if (_placementNests(placements[id])) out.add(String(id));
  }
  return out;
}

// Disabled sensors are hidden by the engine's root definition too; the tree
// lists them separately from placements.
function _disabledReaders(tree) {
  const out = new Set();
  const disabled = tree && typeof tree === 'object' ? tree.disabled_sensors : null;
  if (Array.isArray(disabled)) {
    for (const id of disabled) {
      if (id !== null && id !== undefined) out.add(String(id));
    }
  }
  return out;
}

// The root CTs that make up the whole-home total: every L1 panel's direct
// reader child in the Matrix column tree, with its published measured_w from
// ``reader_totals``, minus readers the active placement tree nests under
// another reader (item 219).  Derived only from payload fields; returns []
// when the payload does not make the composition knowable.
function _rootMeters(matrix, tree = null) {
  if (!matrix || !Array.isArray(matrix.columns)) return [];
  const totals = matrix.reader_totals && typeof matrix.reader_totals === 'object'
    ? matrix.reader_totals
    : {};
  const excluded = new Set([..._placedChildReaders(tree), ..._disabledReaders(tree)]);
  const out = [];
  const seen = new Set();
  const visit = (nodes) => {
    for (const node of nodes || []) {
      if (!node || typeof node !== 'object') continue;
      if (String(node.kind || '') === 'panel' && String(node.level || '') === 'L1') {
        for (const child of node.children || []) {
          if (!child || String(child.kind || '') !== 'reader' || !child.reader_id) continue;
          const id = String(child.reader_id);
          if (seen.has(id) || excluded.has(id)) continue;
          const row = totals[id];
          if (!row || row.measured_w === null || row.measured_w === undefined) continue;
          const value = Number(row.measured_w);
          if (!Number.isFinite(value)) continue;
          seen.add(id);
          out.push({ reader_id: id, label: String(child.label || node.label || id), measured_w: value });
        }
      }
      if (Array.isArray(node.children)) visit(node.children);
    }
  };
  visit(matrix.columns);
  return out;
}

// Snapshot-shaped reader measurements on the matrix column tree: same roots,
// values from the snapshot's own ``reader_measurements`` (the same instant as
// its reconciliation mains).  Used only when the snapshot and the matrix
// were computed at different instants, so a fresh matrix reader total is
// never printed as the breakdown of an older mains figure.  Returns [] when
// the snapshot carries no measurement for any listed root.
function _snapshotRootMeters(matrix, tree, snapshot) {
  const snap = snapshot && typeof snapshot === 'object' ? snapshot : null;
  const measurements = snap && Array.isArray(snap.reader_measurements)
    ? snap.reader_measurements
    : [];
  if (!measurements.length) return [];
  const byId = new Map();
  for (const row of measurements) {
    if (!row || typeof row !== 'object' || !row.reader_id) continue;
    const value = row.active_power_w === null || row.active_power_w === undefined
      ? null : Number(row.active_power_w);
    if (value === null || !Number.isFinite(value)) continue;
    byId.set(String(row.reader_id), value);
  }
  if (!byId.size) return [];
  const roots = _rootMeters(matrix, tree);
  const out = [];
  for (const root of roots) {
    if (!byId.has(root.reader_id)) continue;
    out.push({ ...root, measured_w: byId.get(root.reader_id) });
  }
  return out.length ? out : [];
}

const _instantMs = (value) => {
  if (!value) return null;
  const ms = Date.parse(String(value));
  return Number.isFinite(ms) ? ms : null;
};

// Whether the matrix projection and the snapshot were generated far enough
// apart that the matrix reader totals cannot honestly be called a breakdown
// of the snapshot mains.  Missing stamps never count as a mismatch (older
// payloads keep the plain Included meters list).
function _matrixInstantDiffers(matrix, snapshot) {
  const m = matrix && typeof matrix === 'object' ? matrix : null;
  const s = snapshot && typeof snapshot === 'object' ? snapshot : null;
  if (!m || !s) return false;
  const matrixMs = _instantMs(m.generated_at || m.computed_at);
  const snapMs = _instantMs(s.observed_at || s.computed_at || s.timestamp);
  if (matrixMs === null || snapMs === null) return false;
  return Math.abs(matrixMs - snapMs) > 5000;
}

// The largest nested non-zero reader under a listed root meter, if any.
// Root meters are the direct reader children of an L1 panel in the matrix
// column tree, minus readers the active placement tree nests under another
// reader (item 219); any placed child reader and any leaf further down a
// subpanel/circuit is nested inside a listed root and must never be added to
// the mains total a second time.
function _nestedReaders(matrix, tree = null) {
  if (!matrix || !Array.isArray(matrix.columns)) return [];
  const totals = matrix.reader_totals && typeof matrix.reader_totals === 'object'
    ? matrix.reader_totals
    : {};
  const placed = _placedChildReaders(tree);
  const disabled = _disabledReaders(tree);
  const labels = new Map();
  const out = [];
  const seen = new Set();
  const measured = (id) => {
    const row = totals[id];
    if (!row || row.measured_w === null || row.measured_w === undefined) return null;
    const value = Number(row.measured_w);
    return Number.isFinite(value) ? value : null;
  };
  const push = (id, label) => {
    if (seen.has(id) || disabled.has(id)) return;
    const value = measured(id);
    if (value === null || value <= 0) return;
    seen.add(id);
    out.push({ reader_id: id, label: String(label || labels.get(id) || id), measured_w: value });
  };
  const nestedLeaves = (node, acc) => {
    for (const child of node.children || []) {
      if (!child || typeof child !== 'object') continue;
      if (String(child.kind || '') === 'reader' && child.reader_id) {
        acc.push(child);
      } else if (Array.isArray(child.children) && child.children.length) {
        nestedLeaves(child, acc);
      }
    }
  };
  const visit = (nodes) => {
    for (const node of nodes || []) {
      if (!node || typeof node !== 'object') continue;
      if (String(node.kind || '') === 'reader' && node.reader_id) {
        labels.set(String(node.reader_id), String(node.label || node.reader_id));
      }
      if (String(node.kind || '') === 'panel' && String(node.level || '') === 'L1') {
        for (const child of node.children || []) {
          if (child && String(child.kind || '') === 'reader' && child.reader_id) {
            labels.set(String(child.reader_id), String(child.label || child.reader_id));
          }
        }
        const hasRoot = (node.children || []).some((child) =>
          child && String(child.kind || '') === 'reader' && child.reader_id
          && measured(String(child.reader_id)) !== null);
        if (hasRoot) {
          for (const child of node.children || []) {
            if (!child || String(child.kind || '') === 'reader') continue;
            const leaves = [];
            nestedLeaves(child, leaves);
            for (const leaf of leaves) {
              push(String(leaf.reader_id), leaf.label);
            }
          }
        }
        continue;
      }
      if (Array.isArray(node.children)) visit(node.children);
    }
  };
  visit(matrix.columns);
  // Placement-aware roots: a reader the engine's placement tree puts under
  // another reader is nested even when the Matrix column tree still lists its
  // panel at the top level (the live Refoss sub panel L1 under main L2).
  for (const id of placed) {
    push(String(id), labels.get(String(id)));
  }
  return out.sort((a, b) => b.measured_w - a.measured_w);
}

// dev.52 item 10: two decimal watts (116.67 W) for the off-grid disclosure.
function _offGridWatts(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  return `${n.toFixed(2).replace(/\.?0+$/, '')} W`;
}

// dev.51 item 7 / dev.52 item 5: unknown_w provenance when the engine
// publishes the per-scope unknown estimates.  Each entry names its scope and
// watts, and (when the payload carries them) the event group and the
// topology/mapping/model-set versions that produced it.  Additive status /
// finalized are shown only when present; absent -> no invented claim.
function _unknownProvenanceText(snapshot) {
  const snap = snapshot && typeof snapshot === 'object' ? snapshot : null;
  if (!snap) return null;
  const list = Array.isArray(snap.unknown_estimates) ? snap.unknown_estimates : [];
  const rows = list.map((e) => {
    const o = e && typeof e === 'object' ? e : {};
    const scope = o.scope_reader_id || o.reader_id || o.scope || null;
    const w = o.delta_w !== null && o.delta_w !== undefined ? Number(o.delta_w)
      : (o.point_w !== null && o.point_w !== undefined ? Number(o.point_w) : null);
    const group = o.event_group_id || o.group_id || null;
    const versions = o.versions && typeof o.versions === 'object' ? o.versions : null;
    const hasStatus = o.status !== undefined && o.status !== null && o.status !== '';
    const hasFinalized = o.finalized === true || o.finalized === false;
    return {
      scope,
      w: w !== null && Number.isFinite(w) ? w : null,
      group: group ? String(group) : null,
      topo: versions && versions.topology_version_id ? String(versions.topology_version_id) : null,
      map: versions && versions.mapping_version_id ? String(versions.mapping_version_id) : null,
      mset: versions && (versions.model_set_id || versions.model_set_version_id)
        ? String(versions.model_set_id || versions.model_set_version_id) : null,
      status: hasStatus ? String(o.status) : null,
      finalized: hasFinalized ? o.finalized : null,
      bounds: o.bounds && typeof o.bounds === 'object'
        ? o.bounds : (o.sigma_w !== null && o.sigma_w !== undefined ? { sigma_w: o.sigma_w } : null),
    };
  }).filter((r) => r.scope && r.w !== null);
  if (!rows.length) return null;
  const total = rows.reduce((acc, r) => acc + r.w, 0);
  const precise = (w) => `${Number(w).toFixed(2).replace(/\.?0+$/, '')} W`;
  const parts = rows.map((r) => {
    let text = `${String(r.scope)} ${precise(r.w)}`;
    if (r.group) text += ` from group ${r.group}`;
    const versions = [r.topo, r.map, r.mset].filter(Boolean);
    if (versions.length) text += `, versions ${versions.join(' / ')}`;
    // Show status/finalized only when the payload actually carries them.
    const qualifiers = [];
    if (r.status) qualifiers.push(r.status);
    if (r.finalized === false) qualifiers.push('unfinalized');
    else if (r.finalized === true) qualifiers.push('finalized');
    if (qualifiers.length) text += ` (${qualifiers.join(', ')})`;
    return text;
  });
  // Single scope: show the precise two-decimal total (231.41 W).  Several
  // scopes keep the whole-watt total the panel uses everywhere (176 W) and
  // list each precise scope after it.
  const totalText = rows.length === 1 ? precise(total) : watts(total);
  return `${totalText} from ${rows.length} reader scope${rows.length === 1 ? '' : 's'}: ${parts.join(', ')}`;
}

// dev.52 item 5: one honest sentence about how to read an unknown_w entry,
// without claiming bounds or a provisional status when those are absent.
function _unknownProvenanceNote(snapshot) {
  const snap = snapshot && typeof snapshot === 'object' ? snapshot : null;
  const list = snap && Array.isArray(snap.unknown_estimates) ? snap.unknown_estimates : [];
  const withBounds = list.some((e) => e && typeof e === 'object'
    && ((e.bounds && typeof e.bounds === 'object'
        && (e.bounds.lower_w !== null && e.bounds.lower_w !== undefined
            || e.bounds.upper_w !== null && e.bounds.upper_w !== undefined))
      || (e.sigma_w !== null && e.sigma_w !== undefined)));
  return withBounds
    ? 'An unknown load is a point estimate with the published bounds; it is never shown as a confirmed measured device.'
    : 'An unknown load is a point estimate only (no bounds/sigma published); it is never shown as a confirmed measured device.';
}

function reconciliationCard(recon, snapshot = null, matrix = null, tree = null) {
  const r = _reconciliation(recon, snapshot);
  const main = r.main;
  const residual = r.residual;
  // The residual share is the unknown part of the measured mains.  It is not
  // ``reconciliation_error_ratio``: that is the least-squares fit error of the
  // device estimates against the CT rows, a different diagnostic.
  const residualShare = main !== null && main > 0 && residual !== null
    ? residual / main
    : undefined;
  // The whole-home figure is the sum of every root CT (both panels), not just
  // L1 + L2.  Label it plainly and list the included meters when the Matrix
  // payload names them.  The active placement tree (item 219) drops readers
  // nested under another reader so the list matches the engine's main_w.
  const roots = _rootMeters(matrix, tree);
  const includedMeters = roots.length
    ? roots.map((m) => `${m.label} ${watts(m.measured_w)}`).join(' · ')
    : null;
  // Dev.45: the snapshot mains and the matrix reader totals are computed at
  // different instants on a live install.  When the matrix view is newer,
  // print the snapshot's own reader measurements as the breakdown and label
  // the matrix rows as the separate matrix view at its own stamp (with the
  // matrix physical total), never mixing the two under one figure.
  const mixedInstants = roots.length > 0 && _matrixInstantDiffers(matrix, snapshot);
  const snapshotRoots = mixedInstants ? _snapshotRootMeters(matrix, tree, snapshot) : [];
  const snapshotMeters = snapshotRoots.length
    ? snapshotRoots.map((m) => `${m.label} ${watts(m.measured_w)}`).join(' · ')
    : null;
  const matrixStamp = mixedInstants && matrix && matrix.generated_at
    ? clock(matrix.generated_at) : null;
  const matrixTotal = matrix && matrix.physical_total
    && matrix.physical_total.total_w !== null && matrix.physical_total.total_w !== undefined
    && Number.isFinite(Number(matrix.physical_total.total_w))
    ? Number(matrix.physical_total.total_w) : null;
  const matrixRows = [];
  if (mixedInstants) {
    if (matrixStamp) matrixRows.push(['Matrix view at', matrixStamp]);
    if (includedMeters) {
      matrixRows.push([snapshotMeters ? 'Matrix readers' : 'Included meters (matrix view)', includedMeters]);
    }
    if (matrixTotal !== null) matrixRows.push(['Matrix total', watts(matrixTotal)]);
  }
  const rows = r.legacy
    ? [
        ['Measured mains (all root CTs)', watts(r.main)],
        ['Direct measured', watts(r.direct_measured_w)],
        ['Inferred', watts(r.inferred_w)],
        ['Model estimated', watts(r.model_estimated_w)],
        ['Configured prior', watts(r.configured_prior_w)],
        ['Measured residual', watts(r.unknown_residual_w)],
        ['Residual share', residualShare === undefined ? '—' : percent(residualShare, 1)],
        ['Measurement fit error', watts(r.reconciliation_error_w)],
      ]
    : [
        ['Measured mains (all root CTs)', main === null ? '—' : watts(main)],
        ...(snapshotMeters
          ? [['Included meters', snapshotMeters]]
          : (!mixedInstants && includedMeters ? [['Included meters', includedMeters]] : [])),
        ...matrixRows,
        ['Identified', r.identified === null ? '—' : watts(r.identified)],
        ['Group', r.group === null ? '—' : watts(r.group)],
        ['Unknown loads', r.unknown === null ? UNKNOWN_NOT_KNOWN : watts(r.unknown)],
        ['Unknown-load provenance', _unknownProvenanceText(snapshot) || 'no per-reader unknown-load detail was published'],
        ['Measured residual', residual === null ? '—' : watts(residual)],
        ['Residual share', residualShare === undefined ? '—' : percent(residualShare, 1)],
        ['Export', r.export_w === null ? '—' : watts(r.export_w)],
        ['Meter spread', r.meter_spread_w === null ? '—' : watts(r.meter_spread_w)],
        ['Measurement fit error', r.reconciliation_error_w === null ? '—' : watts(r.reconciliation_error_w)],
      ];
  // What the headline mains number really covers.  Shown for both payload
  // shapes so the reader rows below are never expected to sum to it.
  const mainsNote = el('p', { class: 'stat-hint overview-mains-note', style: 'margin-top:10px' },
    includedMeters
      ? 'The mains figure sums the root CTs the engine reads as the whole-home total (listed above); per-reader rows show each CT separately, so they are not expected to add up to it.'
      : 'The mains figure sums the root CTs the engine reads as the whole-home total; per-reader rows show each CT separately, so they are not expected to add up to it.');
  // Measured residual is a published measurement; unknown_w null only means
  // the engine has no unknown-load model, not that the residual is absent.
  const nested = _nestedReaders(matrix, tree);
  const nestedNote = nested.length && roots.length
    ? el('p', { class: 'stat-hint overview-nested-note', style: 'margin-top:10px' },
        `Nested readers (e.g. ${nested[0].label}, ${watts(nested[0].measured_w)}) sit inside a listed root meter, are measured separately, and are therefore not added again to the mains total.`)
    : null;
  const measuredResidualNote = !r.legacy && r.unknown === null
    && residual !== null && residual !== undefined && Number(residual) !== 0
    ? el('p', { class: 'stat-hint overview-residual-note', style: 'margin-top:10px' },
        `Measured residual ${watts(residual)}` +
        `${residualShare !== undefined ? ` (${percent(residualShare, 1)} of mains)` : ''} — ` +
        `not yet attributed to any device; not split into unknown loads, so Unknown loads stays not yet known.`)
    : null;
  const explanations = (r.explanation || []).length
    ? r.explanation
    : (r.unknown === null && !r.legacy ? ['no_unknown_load_model'] : []);
  // The engine publishes identified, group, unknown and residual as separate
  // figures.  Unknown loads is the solver's estimate of unmodelled load and
  // the measured residual is the root CT's unexplained remainder; the residual
  // is not reduced by the unknown load, so the parts need not add up to Main
  // (dev.15: 0 + 0 + 102 + 4,016 = 4,118 W against a 4,095 W main).  Say so
  // plainly and never recompute or redistribute a term.
  const parts = !r.legacy
    ? [r.identified, r.group, r.unknown, residual]
    : [];
  const partsTotal = parts.length === 4 && parts.every((v) => v !== null && Number.isFinite(Number(v)))
    ? parts.reduce((acc, v) => acc + Number(v), 0)
    : null;
  const mismatch = partsTotal !== null && main !== null && Number.isFinite(Number(main))
    ? partsTotal - Number(main)
    : null;
  const arithmeticNote = mismatch !== null && Math.abs(mismatch) >= 0.5
    ? el('p', { class: 'stat-hint', style: 'margin-top:10px' },
        `Published parts total ${watts(partsTotal)} against Main ${watts(main)} ` +
        `(${watts(Math.abs(mismatch))} ${mismatch > 0 ? 'more' : 'less'}). ` +
        'Each figure is published by the engine on its own; Unknown loads is the solver’s estimate of unmodelled load and is not subtracted from Measured residual, so the parts need not add up to Main.')
    : null;
  // dev.72 item 479: the Identified row is unchanged; when the snapshot or
  // matrix carries a not-fresh stored estimate, disclose it under the card.
  const staleNoteText = storedEstimateListCaveat([
    ...((snapshot && Array.isArray(snapshot.device_estimates)) ? snapshot.device_estimates : []),
    ...((matrix && Array.isArray(matrix.cells)) ? matrix.cells : []),
  ]);
  const staleNote = staleNoteText
    ? el('p', { class: 'stat-hint stored-estimate-caveat reconciliation-stale-caveat', style: 'margin-top:10px' },
        staleNoteText)
    : null;
  const node = card(
    'Reconciliation',
    [
      kv(rows),
      staleNote,
      mainsNote,
      nestedNote,
      measuredResidualNote,
      arithmeticNote,
      explanations.length
        ? el(
            'ul',
            { class: 'explain', style: 'margin-top:14px' },
            explanations.map((item) =>
              el('li', {}, [
                el('span', { class: 'marker', 'aria-hidden': 'true' }, '·'),
                el('span', {}, item === 'no_unknown_load_model'
                  ? 'Unknown loads: numeric unknown loads come only from a settled confirmed event; nothing is split into unknown loads and nothing is shown as 0.'
                  : titleCase(item)),
              ])
            )
          )
        : null,
    ],
    { foot: 'Residual = measured mains minus what the model could attribute.' }
  );
  if (typeof node.className === 'string' && !node.className.split(/\s+/).includes('overview-recon')) {
    node.className = `${node.className} overview-recon`.trim();
  }
  return node;
}

function systemCard(health, status, snapshot = null) {
  const inference = (status && status.inference) || {};
  const learning = (status && status.learning) || {};
  const details = health.details || {};
  const topology = details.topology || {};
  const versions = (snapshot && snapshot.versions) || {};
  const topologyVersion = topology.version || versions.topology_version_id || null;
  const topologyState = topology.state || topology.status || null;
  // First-run (dev.15): "Inference backend WattMosaicBackend · Inference
  // cycles 0 · Last inference —" are engine internals.  The card leads with
  // what the owner can act on — connection, learning, topology, freshness —
  // and keeps the backend/cycle counters behind a closed Engine detail.
  const samplesSeen = learning.samples_seen !== undefined ? Number(learning.samples_seen)
    : (details.learning_status && details.learning_status.samples_seen !== undefined
      ? Number(details.learning_status.samples_seen) : null);
  const persisted = persistedLearning(health, status);
  const persistedObserved = Boolean(persistedObservationSummary(persisted));
  const learningState = effectiveLearningState({
    ...(details.learning_status || {}),
    ...learning,
    persisted,
  });
  // HA disconnected means nothing can be ingested, so learning is not
  // progressing even when /status (or a stale learning block) still says
  // active — the same gate Diagnostics uses (dev.32 H2, Priya P4).
  const haDown = haConnected(health, status, null) === false;
  const learningCell = haDown
    ? [badge('Paused', 'mute', { dot: true })]
    : learning.active
    ? (persistedObserved
        ? [learningState === 'blocked'
          ? badge('Blocked', 'warn', { dot: true })
          : badge('Active', 'ok', { dot: true })]
        : (samplesSeen === 0
          ? [badge('Waiting for readings', 'info', { dot: true })]
          : [badge('Active', 'ok', { dot: true })]))
    : [badge('Idle', 'mute', { dot: true })];
  const cycles = inference.cycles;
  const lastRun = health.inference_last_run_at || inference.last_run_at || null;
  const runCell = lastRun ? ago(lastRun)
    : (cycles === 0 || cycles === undefined || cycles === null
        ? 'No inference cycle yet'
        : `${cycles} cycle${cycles === 1 ? '' : 's'}`);
  const rows = [
    ['Home Assistant', health.ha_connected ? badge('Connected', 'ok', { dot: true }) : badge('Disconnected', 'warn', { dot: true })],
    ['Database', statusBadge(health.database)],
    ['Learning', learningCell],
    ['Last engine update', runCell],
    ['Topology', topologyState ? label(topologyState) : '—'],
    ['Topology version', _versionValue(topologyVersion)],
    ['Uptime', health.uptime_seconds === undefined || health.uptime_seconds === null ? '—' : duration(health.uptime_seconds)],
  ];
  const rawRows = [
    ['Inference backend', details.inference_backend || '—'],
    ['Inference cycles', cycles === undefined ? '—' : String(cycles)],
    ['Queue depth', String(health.queue_depth ?? '—')],
    ['Contract', health.contract_version || '—'],
  ];
  return card('Engine', [
    kv(rows),
    el('details', { class: 'help-tech-details engine-detail' }, [
      el('summary', {}, 'Engine detail'),
      kv(rawRows),
    ]),
  ], {
    foot: 'The engine reads Home Assistant; it never switches a device.',
  });
}

// One reader-residual row for the Top consumers fallback.  Plain reader name
// first, the raw reader id hidden in its quiet span and title, its own
// published residual_w in watts (never summed or averaged client-side).
function overviewResidualReaderRow(m, maps) {
  const id = String(m.reader_id);
  const name = displayReader(id, maps);
  const showRaw = name !== id;
  const p = Number(m.residual_w);
  const width = Math.min(100, (Math.max(0, p) / 1000) * 100);
  return el('a', { class: 'device-mini', href: `#/matrix/readers/${encodeURIComponent(id)}` }, [
    el('div', { class: 'who' }, [
      el('div', { class: 'nm', title: showRaw ? _rawTitle(name, id) : undefined }, name),
      el('div', { class: 'sub' }, [
        badge('Reader residual', 'warn'),
        showRaw ? _rawIdSpan(id) : null,
      ]),
    ]),
    el('div', { class: 'bar' }, [
      el('div', { class: 'meter', role: 'img', 'aria-label': `Reader residual ${watts(p)}` }, [
        el('span', { style: `width:${width}%;background:var(--warn)` }),
      ]),
    ]),
    el('div', { class: 'watts' }, [watts(p), el('span', { class: 'unit' }, '')]),
  ]);
}

function overviewDevices(devices, snapshot, matrix = null, maps = null, placed = null) {
  const list = Array.isArray(devices) ? devices : [];
  const labelMaps = maps || buildLabelMaps(matrix, null);
  const entries = deviceEntries(list, matrix, null, placed, null, snapshot)
    .map((e) => ({ ...e, name: e.name || displayName(e, labelMaps) }));
  const placedSet = placed && typeof placed.has === 'function' && placed.size ? placed : null;
  // dev.51 item 6: "All devices" is the full Devices total, never only the
  // placed subset; when placement is known the split is named beside it.
  const shownCount = entries.length;
  const placedCount = placedSet ? entries.filter((e) => !e.off_tree).length : null;
  const unplacedCount = placedCount === null ? null : Math.max(0, entries.length - placedCount);
  const withPower = entries
    .filter((e) => !e.off_tree && e.has_estimate && e.has_power && Number(e.point_w) !== 0)
    .sort((a, b) => Number(b.point_w) - Number(a.point_w))
    .slice(0, 8);

  // When no device has a real measured value but readers report a residual,
  // show where the unaccounted watts sit instead of a lone 0.00 W plug.
  const totals = matrix && matrix.reader_totals && typeof matrix.reader_totals === 'object'
    ? matrix.reader_totals
    : {};
  const readerResiduals = Object.entries(totals)
    .map(([readerId, row]) => ({
      reader_id: readerId,
      residual_w: row && row.residual_w !== null && row.residual_w !== undefined ? Number(row.residual_w) : null,
      measured_w: row && row.measured_w !== null && row.measured_w !== undefined ? Number(row.measured_w) : null,
    }))
    .filter((m) => m.residual_w !== null && Number.isFinite(m.residual_w) && m.residual_w !== 0
      && (m.measured_w === null || !Number.isFinite(m.measured_w) || m.measured_w > 0))
    .sort((a, b) => b.residual_w - a.residual_w);
  const snap = snapshot || {};
  const recon = _reconciliation(snap.reconciliation || {}, snap);
  const residualNonZero = recon.residual !== null && Number(recon.residual) !== 0;

  let heading = null;
  let body;
  if (withPower.length) {
    body = withPower.map((e) => deviceMiniRow(e, null, labelMaps));
  } else if (residualNonZero && readerResiduals.length) {
    heading = el('div', { class: 'card-subhead' }, 'Not yet attributed — reader residual');
    body = readerResiduals.slice(0, 8).map((m) => overviewResidualReaderRow(m, labelMaps));
  } else if (entries.some((e) => !e.off_tree && e.has_estimate && e.has_power)) {
    const zeroDevices = entries
      .filter((e) => !e.off_tree && e.has_estimate && e.has_power)
      .slice(0, 8);
    body = zeroDevices.map((e) => deviceMiniRow(e, null, labelMaps));
  } else {
    body = emptyState(
      'No device values yet',
      entries.length
        ? 'Devices exist but none has a power value yet. Direct CTs appear first; inferred and learned values follow as the engine observes the home.'
        : 'No topology devices. Configure the WattMosaic integration to map your CTs and devices.'
    );
  }

  return el('section', { class: 'card overview-top', style: 'margin-top:16px' }, [
    el('div', { class: 'card-head' }, [
      el('h2', {}, 'Top consumers'),
      el('span', { class: 'spacer' }),
      ...(placedCount === null
        ? []
        : [el('span', { class: 'stat-hint overview-placement-split' },
            `${placedCount} placed · ${unplacedCount} unplaced`)]),
      el('a', { class: 'btn btn-sm btn-ghost', href: '#/devices' }, `All devices (${shownCount})`),
    ]),
    heading,
    el('div', {}, body),
  ]);
}

// Overview-local residual decomposition card.  The Overview paints the
// largest rows directly in the card body (CSS shows the 3 largest at <=480 px
// and 8 at wider widths) so a phone first screen is never header-only, then a
// CLOSED disclosure opens the latest 25 rows in a bounded scrollable table.
// When /residuals carries no usable components the card is omitted entirely.
function overviewResidualDecomposition(payload, maps = null) {
  const data = payload || {};
  const components = Array.isArray(data.components) ? data.components : [];
  if (!components.length) return null;
  const total = _absent(data.count) ? components.length : Number(data.count);
  const isBasisShape = components.some((c) => c && c.basis !== undefined);
  const hasReaders = Boolean(maps && maps.readers);
  const counts = hasReaders ? (maps.counts || labelCounts(maps)) : null;
  const readerLabel = (id) => {
    if (_absent(id)) return '—';
    const raw = String(id);
    if (hasReaders) {
      const text = displayLabel('reader', raw, maps, { duplicates: counts });
      if (text && text !== raw) {
        return el('span', { title: _rawTitle(text, raw) }, [text, _rawIdSpan(raw)]);
      }
    }
    return raw;
  };
  // dev.54 F5: a component's `basis: "unknown"` means the residual itself is
  // unexplained load, not that no basis metadata exists.  When the payload
  // (top level or component) names the basis kind as a signed residual, say
  // so in the row instead of claiming "no residual model yet"; legacy
  // payloads without basis_kind keep the old wording.
  const basisText = (component) => {
    const c = component && typeof component === 'object' ? component : {};
    const b = String(c.basis || 'unknown');
    const kindRaw = _absent(c.basis_kind) ? (_absent(data.basis_kind) ? null : String(data.basis_kind)) : String(c.basis_kind);
    if (b === 'unknown') {
      if (kindRaw && kindRaw !== 'unknown') {
        return `Basis: ${kindRaw.replace(/_/g, ' ')} — unexplained load (basis_kind ${kindRaw})`;
      }
      return 'Basis: unknown — no residual model yet';
    }
    return `Basis: ${label(b)}`;
  };
  const latest = components.slice(0, 25);
  const renderCells = (c) => {
    if (isBasisShape) {
      const at = c && (c.at || c.timestamp);
      return [
        at ? clock(at) : '—',
        readerLabel(c && c.reader_id),
        watts(c && c.residual_w),
        watts(c && c.baseline_w),
        watts(c && c.dynamic_w),
        watts(c && c.noise_sigma_w),
        basisText(c),
      ];
    }
    const estimator = c && (c.baseline_estimator || c.estimator);
    return [
      c && c.timestamp ? clock(c.timestamp) : '—',
      watts(c && c.residual_w),
      watts(c && c.baseline_w),
      watts(c && c.dynamic_w),
      watts(c && c.noise_w),
      estimator ? String(estimator) : '—',
      c && c.resolved === true ? 'Resolved' : 'Unresolved',
      label((c && c.kind) || 'unknown'),
    ];
  };
  const labels = isBasisShape
    ? ['Time', 'Reader', 'Residual', 'Baseline', 'Dynamic', 'Noise', 'Basis']
    : ['Time', 'Residual', 'Baseline', 'Dynamic', 'Noise', 'Estimator', 'State', 'Kind'];
  const headings = labels
    .map((h, i) => el('th', (isBasisShape ? i >= 2 && i <= 5 : i >= 1 && i <= 4) ? { class: 'num' } : {}, h));
  // Every cell carries its column heading in data-label so the <=480 px
  // rule can stack each row as labelled key/value lines (app.css
  // overview-decomp-table) instead of a clipped 596 px sideways table.
  const tableFor = (items, extraClass = '') => el('div', { class: 'table-wrap' }, [
    el('table', { class: `data residual-decomposition overview-decomp-table${extraClass ? ` ${extraClass}` : ''}` }, [
      el('thead', {}, el('tr', {}, headings)),
      el('tbody', {}, items.map((c) => el('tr', {}, renderCells(c).map((v, i) =>
        el('td', { 'data-label': labels[i] || '' }, v))))),
    ]),
  ]);
  // The largest rows among the latest 25 paint in the card body: 3 on a phone
  // (CSS hides the rest as a guard) and 8 on wider screens.
  const narrow = typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && window.matchMedia('(max-width: 480px)').matches;
  const topLimit = narrow ? 3 : 8;
  const ranked = latest
    .map((c, i) => ({ c, i }))
    .sort((a, b) => {
      const av = Math.abs(Number(a.c && a.c.residual_w));
      const bv = Math.abs(Number(b.c && b.c.residual_w));
      const an = Number.isFinite(av) ? av : -1;
      const bn = Number.isFinite(bv) ? bv : -1;
      return bn - an || a.i - b.i;
    });
  const largest = ranked.slice(0, topLimit).map(({ c }) => c);
  // dev.33 I4: the disclosure holds only the rows NOT already painted above,
  // so opening it never repeats the top rows.  The count line names how many
  // rows sit above and how many the disclosure adds.
  const topIndices = new Set(ranked.slice(0, topLimit).map(({ i }) => i));
  const remaining = latest.filter((_, i) => !topIndices.has(i));
  const topTable = tableFor(largest, 'residual-decomposition-top');
  const nodes = [topTable];
  if (remaining.length) {
    const countLine = `Show ${remaining.length} more of the latest ${latest.length} rows — top ${largest.length} shown above`;
    nodes.push(el('details', { class: 'decomp-more overview-decomp' }, [
      el('summary', {}, countLine),
      el('div', { class: 'decomp-more-body' }, [tableFor(remaining)]),
    ]));
  }
  // dev.58 item 8a: the Overview table shows only the newest 25 components.
  // Say how many rows in the published window are not listed here so a
  // negative or small residual below the cut is never silently omitted.
  const beyond = Number.isFinite(total) ? Math.max(0, total - latest.length) : 0;
  if (beyond > 0) {
    nodes.push(el('p', { class: 'stat-hint overview-decomp-cut' },
      `${beyond} more row${beyond === 1 ? '' : 's'} in the window are not listed here — only the latest ${latest.length} of ${total} rows are shown; a row below the cut (including a negative residual) is not omitted from the engine's published list, just not listed in this table.`));
  }
  // dev.53 E7: the engine labels each residual row as a signed residual and
  // publishes the definition, aggregation window and note.  Show them as an
  // additive line; older payloads omit the fields and render unchanged.
  const basisLines = [];
  const basisKind = _absent(data.basis_kind) ? null : String(data.basis_kind);
  const aggregation = _absent(data.aggregation) ? null : String(data.aggregation);
  if (basisKind) {
    const aggText = aggregation === 'newest_rows_in_window'
      ? ' (newest rows in the window)'
      : (aggregation ? ` (${aggregation.replace(/_/g, ' ')})` : '');
    // dev.54 F6: name the window duration and row count the engine published
    // (window_hours 24.0, count 500); absent fields leave the line unchanged.
    const windowHours = _absent(data.window_hours) ? null : Number(data.window_hours);
    const count = _absent(data.count) ? null : Number(data.count);
    const windowBits = [];
    if (windowHours !== null && Number.isFinite(windowHours) && windowHours > 0) {
      const hours = Number.isInteger(windowHours) ? String(windowHours) : String(Number(windowHours.toFixed(2)));
      windowBits.push(`last ${hours} h`);
    }
    if (count !== null && Number.isFinite(count) && count > 0) {
      windowBits.push(`${count} row${count === 1 ? '' : 's'}`);
    }
    const windowText = windowBits.length ? ` — ${windowBits.join(', ')}` : '';
    basisLines.push(el('p', { class: 'stat-hint overview-decomp-basis' },
      `Basis: ${basisKind.replace(/_/g, ' ')}${aggText}${windowText}.`));
  }
  const definition = _absent(data.definition) ? null : String(data.definition);
  if (definition) {
    basisLines.push(el('p', { class: 'stat-hint overview-decomp-definition' }, definition));
  }
  const dataNote = _absent(data.note) ? null : String(data.note);
  if (dataNote && dataNote !== definition) {
    basisLines.push(el('p', { class: 'stat-hint overview-decomp-note' }, dataNote));
  }
  if (basisLines.length) nodes.push(el('div', { class: 'overview-decomp-basis-notes' }, basisLines));
  const node = card('Residual decomposition', nodes, {
    foot: 'A signed measurement of what the engine could not attribute. Baseline, dynamic and noise are the residual’s own split — never redistributed to a device.',
  });
  return node;
}

function displayName(entry, maps) {
  if (!entry) return '';
  if (entry.name && entry.name !== entry.id) return entry.name;
  const map = maps && maps.devices ? maps.devices.get(String(entry.id)) : null;
  return map || entry.name || entry.id;
}

// One top-consumer row.  Accepts either an adapted entry (from labels.js) or
// a legacy ``(device, latest_result)`` pair so existing callers keep working.
function deviceMiniRow(device, result, maps = null) {
  const adapted = device && device.adapted ? device
    : deviceEstimate({ ...(device || {}), latest_result: result || (device && device.latest_result) }, maps);
  const p = adapted.has_power && adapted.point_w !== null ? Number(adapted.point_w) : 0;
  const max = 5000;
  const width = Math.min(100, (Math.max(0, p) / max) * 100);
  const source = adapted.source;
  const id = adapted.id;
  const name = displayName(adapted, maps);
  const rawId = _absent(id) ? '' : String(id);
  const showRaw = Boolean(rawId) && name !== rawId;
  const lossNote = adapted.reader_loss_message || adapted.reader_loss || null;
  // dev.72 item 479: a stale stored estimate shown in top consumers says so.
  const storedCaveat = storedEstimateCaveat(adapted);
  return el('a', { class: 'device-mini', href: `#/device/${encodeURIComponent(id)}` }, [
    el('div', { class: 'who' }, [
      el('div', { class: 'nm', title: showRaw ? _rawTitle(name, rawId) : undefined }, name),
      el('div', { class: 'sub' }, [
        badge(label(source), sourceTone(source)),
        tierBadge(adapted.confidence_tier),
        showRaw ? _rawIdSpan(rawId) : null,
      ]),
      lossNote
        ? el('div', { class: 'stat-hint device-mini-reader-loss' }, String(lossNote))
        : null,
      storedCaveat
        ? el('div', { class: 'stat-hint device-mini-stale stored-estimate-caveat' }, storedCaveat)
        : null,
    ]),
    el('div', { class: 'bar' }, [
      el('div', { class: 'meter', role: 'img', 'aria-label': `${label(source)} ${watts(p)}` }, [
        el('span', {
          style: `width:${width}%;background:${SOURCE_SWATCH[source] || 'var(--mute)'}`,
        }),
      ]),
    ]),
    el('div', { class: 'watts' }, [watts(p), el('span', { class: 'unit' }, '')]),
  ]);
}

export {
  v3ViewModel,
  boundsText,
  overviewMatrixPayload,
  matrixSummaryCard,
  fetchOverviewV3,
  renderOverview,
  overviewHeader,
  overviewFirstRunState,
  overviewStats,
  overviewHero,
  phasePill,
  reconciliationBreakdown,
  reconciliationCard,
  overviewResidualDecomposition,
  systemCard,
  overviewDevices,
  overviewMatrixCards,
  deviceMiniRow
};
