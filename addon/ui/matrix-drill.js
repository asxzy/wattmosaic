/* ==========================================================================
   WattMosaic Engine panel — matrix-drill.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.
   ========================================================================== */

import { card, el, emptyState, kv, label, percent, state, watts } from './core.js';
import { cellProvenanceSkew, cellView, matrixLedgerList, matrixVersions, rowTree } from './matrix-model.js';
import { deviceLabelMap, displayLabel, labelCounts, readerLabelMap } from './labels.js';

// The joint-inference source ledger: used vs available-but-unused, each with
// the engine's concrete reason.  The engine attaches sources_used/sources_unused
// to every inference result for the cycle; /mapping cells also carry their own
// sources_used.  De-duplicate by source|reason so one shared reason is not
// printed once per device.  There is no per-cell sources_unused in any payload,
// so unused sources come from results only — an honest empty line when absent.
function matrixSourceLedgerCard(devices, snapshot, mapping) {
  const used = new Map();
  const unused = new Map();
  const add = (target, entry) => {
    if (!entry || typeof entry !== 'object') return;
    const source = String(entry.source || 'unknown');
    const reason = String(entry.reason || '—');
    target.set(`${source}|${reason}`, { source, reason });
  };
  const readResult = (result) => {
    if (!result) return;
    (Array.isArray(result.sources_used) ? result.sources_used : []).forEach((e) => add(used, e));
    (Array.isArray(result.sources_unused) ? result.sources_unused : []).forEach((e) => add(unused, e));
  };
  (Array.isArray(devices) ? devices : []).forEach((d) => readResult(d && d.latest_result));
  const snapResults = (snapshot && snapshot.results) || [];
  (Array.isArray(snapResults) ? snapResults : []).forEach(readResult);
  // Per-cell sources_used are always present on /mapping when the backend
  // publishes a matrix, so the "used" side still has real data without results.
  ((mapping && mapping.cells) || []).forEach((cell) => {
    (Array.isArray(cell && cell.sources_used) ? cell.sources_used : []).forEach((e) => add(used, e));
  });

  const sorted = (m) => [...m.values()].sort((a, b) =>
    a.source.localeCompare(b.source) || a.reason.localeCompare(b.reason));
  const hasAny = used.size > 0 || unused.size > 0;
  const body = hasAny
    ? el('div', {}, [
        el('div', { class: 'stat-label' }, 'Used this cycle'),
        matrixLedgerList(sorted(used), 'ok'),
        el('div', { class: 'stat-label', style: 'margin-top:14px' },
          'Available but unused (with reason)'),
        matrixLedgerList(sorted(unused), 'warn'),
      ])
    : emptyState(
        'No source ledger published',
        'The engine names the sources it consumed after the first inference cycle. No source list has been published yet.'
      );
  return card('What the engine used — source ledger', [body], {
    foot: 'Every source and reason here is published by the engine, never inferred by the panel. A source the engine did not consume is marked unused with its own reason.',
  });
}

// The identifiability/group-range outcome.  A device with min_w/max_w or
// group_members is observable only as a GROUP SUM: show that range and label
// it NON_IDENTIFIABLE.  The engine writes power_w: 0.0 as a placeholder for
// such devices; that is NOT a measurement, so it is never rendered as a watt.
// Group rows are de-duplicated by the sorted member set: one group = one range.
function matrixIdentifiabilityCard(devices, snapshot) {
  const byGroup = new Map();
  const add = (result, fallbackId) => {
    if (!result) return;
    const hasBounds =
      (result.min_w !== null && result.min_w !== undefined) ||
      (result.max_w !== null && result.max_w !== undefined);
    const members = Array.isArray(result.group_members) ? result.group_members : [];
    if (!hasBounds && !members.length) return;
    const id = String((result.device_id || fallbackId || 'device'));
    const key = members.length ? members.slice().sort().join('|') : `id:${id}`;
    if (byGroup.has(key)) return;
    byGroup.set(key, { id, result, members });
  };
  (Array.isArray(devices) ? devices : []).forEach((d) =>
    add(d && d.latest_result, d && d.device_id));
  const snapResults = (snapshot && snapshot.results) || [];
  (Array.isArray(snapResults) ? snapResults : []).forEach((r) => add(r, r && r.device_id));

  if (!byGroup.size) {
    return card('Group ranges — identifiability', [
      emptyState(
        'No group ranges',
        'The engine has not published an identifiability group range. A device with its own measurement needs no range.'
      ),
    ], {
      foot: 'A group range exists only where the reader sees a combined load it cannot split into per-device watts.',
    });
  }

  const rows = [...byGroup.values()].map(({ id, result, members }) => {
    const range = `${watts(result.min_w)} – ${watts(result.max_w)}`;
    const shown = members.length ? members.join(', ') : id;
    return el('div', { class: 'group-range-row', dataset: { status: 'non_identifiable' } }, [
      el('span', { class: 'group-range-name' }, id),
      el('span', { class: 'chip chip-non-identifiable' }, 'NON-IDENTIFIABLE'),
      el('span', { class: 'group-range-value' }, range),
      el('span', { class: 'group-range-members' }, `Group total of: ${shown}`),
    ]);
  });
  return card('Group ranges — identifiability', rows, {
    foot: 'NON_IDENTIFIABLE: the reader observes only the group SUM. The range is that sum’s honest floor and cap — the engine does not fabricate a per-device split, so the 0 W placeholder is never shown as a measurement.',
  });
}

/* --- U1 — cell / reader / row drill-downs (HB §19.4) ------------------- *
 * A drawer surfaces the evidence behind a selection: mapping history, event
 * groups, evidence refs, confidence components, reasons for uncertainty and
 * contradictions.  The v3 payload already carries these on each cell, so the
 * drawer is pure over the published data and needs no new endpoint.  M3's
 * cell/reader/row routes can enrich it later; until then the same fields are
 * read from the matrix payload.
 * ---------------------------------------------------------------------- */

function _confidenceComponents(confidence) {
  const c = confidence || {};
  const rows = Object.keys(c)
    .filter((k) => typeof c[k] === 'number')
    .sort()
    .map((k) => [label(k), percent(c[k], 0)]);
  return rows.length
    ? kv(rows)
    : el('p', { class: 'stat-hint' }, 'No confidence components published.');
}

const _rawIdsOn = () => Boolean(state && state.matrix && state.matrix.showRawIds);

function _evidenceRefs(refs) {
  const list = Array.isArray(refs) ? refs : [];
  if (!list.length) return el('p', { class: 'stat-hint' }, 'No evidence references published.');
  const rawOn = _rawIdsOn();
  return el('div', { class: 'matrix-evidence-refs' }, list.map((r) => {
    const kind = String((r && r.kind) || 'evidence');
    const id = String((r && r.id) || '—');
    return el('span', { class: 'chip', title: rawOn ? `${kind}: ${id}` : kind }, [
      `${kind}: `,
      el('span', { class: 'matrix-drill-raw matrix-drill-evidence-id', hidden: !rawOn }, id),
    ]);
  }));
}

function _drillShell(title, body) {
  return card(title, body, {
    actions: [el('button', {
      class: 'btn btn-ghost btn-sm', type: 'button',
      onclick: (e) => {
        const target = e && e.target;
        const close = target && typeof target.closest === 'function' ? target.closest('#matrix-drill-host') : null;
        const host = close || (target && typeof target.closest === 'function' ? target.closest('.card') : null);
        if (host) host.hidden = true;
      },
    }, 'Close')],
    foot: 'Every value here is published by the engine. Nothing is inferred by the panel.',
  });
}

// Both label maps for the payload (columns -> readers, rows -> devices).  A
// drill title uses the human label primary with the raw id kept as a quiet
// secondary, so the same names the grid shows lead the drawer.
function _drillLabels(payload) {
  const data = payload || {};
  return {
    readers: readerLabelMap(data, null),
    devices: deviceLabelMap(data, null),
  };
}

function _oneLabel(kind, id, maps, rawId = null) {
  if (id === null || id === undefined || String(id) === '') return '—';
  const raw = rawId === null || rawId === undefined ? String(id) : String(rawId);
  const counts = labelCounts(maps);
  const label = displayLabel(kind, raw, maps, { duplicates: counts });
  return { label: label && label !== raw ? label : raw, raw, isRaw: !label || label === raw };
}

// A drill title: "Cell · Soffit East × Refoss main panel L2", with the raw ids
// appended as a quiet secondary line when they differ from the labels.
function _titleWithRaw(title, rawParts) {
  const hasRaw = Boolean(rawParts && rawParts.length);
  return el('div', { class: 'matrix-drill-title', title: hasRaw ? rawParts.join(' × ') : undefined }, [
    el('span', { class: 'matrix-drill-title-main' }, title),
    hasRaw
      ? el('span', { class: 'matrix-drill-title-raw', hidden: !_rawIdsOn() }, rawParts.join(' × '))
      : null,
  ]);
}

// The bounds text for a cell: an unknown lower/upper bound is named instead
// of a dangling em dash next to a unit ("0.00 W – upper bound unknown").
function _boundsWords(low, high) {
  const lo = (low === undefined || low === null) ? null : low;
  const hi = (high === undefined || high === null) ? null : high;
  if (lo === null && hi === null) return '—';
  if (lo !== null && hi === null) return `${watts(lo)} – upper bound unknown`;
  if (lo === null && hi !== null) return `lower bound unknown – ${watts(hi)}`;
  return `${watts(lo)} – ${watts(hi)}`;
}

// Cell drill: power, mapping, identifiability, event groups, evidence refs,
// confidence components and uncertainty/contradiction reasons.
function _publishedDeviceEstimate(devices, snapshot, rowId) {
  const id = rowId === null || rowId === undefined ? '' : String(rowId);
  if (!id) return false;
  const published = (e) => {
    if (!e || typeof e !== 'object') return false;
    if (e.subject_kind !== undefined && e.subject_kind !== null && String(e.subject_kind) !== 'device') return false;
    const subject = e.subject_id !== undefined && e.subject_id !== null ? e.subject_id : e.device_id;
    if (String(subject || '') !== id) return false;
    if (e.point_w === null || e.point_w === undefined || e.point_w === '') return false;
    if (typeof e.point_w !== 'number' || !Number.isFinite(e.point_w)) return false;
    const status = String(e.status || '').toLowerCase();
    if (!status || status === 'unknown') return false;
    const ident = String(e.identifiability || '').toLowerCase();
    if (ident === 'insufficient_evidence' || ident === 'non_identifiable' || ident === 'group_identifiable') return false;
    return true;
  };
  const list = Array.isArray(devices) ? devices : (devices && Array.isArray(devices.devices) ? devices.devices : []);
  if (list.some(published)) return true;
  const snap = snapshot && typeof snapshot === 'object' ? snapshot : null;
  const estimates = snap && Array.isArray(snap.device_estimates) ? snap.device_estimates : [];
  return estimates.some(published);
}

// The published estimate the engine actually produced for a measured load.
function matrixCellDrill(cell, payload, context = null) {
  const c = cell || {};
  const view = cellView(c);
  const power = c.power || {};
  const mapping = c.mapping || {};
  const events = c.event_association || {};
  const prov = c.provenance || {};
  const bounds = power.bounds || {};
  const low = bounds.lower_w !== undefined ? bounds.lower_w : bounds.low;
  const high = bounds.upper_w !== undefined ? bounds.upper_w : bounds.high;
  const interval = _boundsWords(low, high);
  // A per-reader cell is evidence, not a device-level estimate.  When the
  // engine has published no device estimate for this load yet (dev.17: Soffit
  // East read "Identifiable" beside 0.00 W – 0.00 W), the drill must not grade
  // the row as a device or print cell bounds as device bounds.
  const noDeviceEstimate = Boolean(context) && typeof context === 'object'
    && String(c.row_kind || '') === 'device'
    && !_publishedDeviceEstimate(context.devices, context.snapshot, c.row_id);
  if (noDeviceEstimate) {
    let intervalNote = 'Per-reader cell bounds are evidence only and are not a device-level bound.';
    if (low !== null && low !== undefined && (high === null || high === undefined)) {
      intervalNote = `Per-reader cell bounds are evidence only: ${watts(low)} – upper bound unknown.`;
    } else if ((low === null || low === undefined) && high !== null && high !== undefined) {
      intervalNote = `Per-reader cell bounds are evidence only: lower bound unknown – ${watts(high)}.`;
    }
    const maps = _drillLabels(payload);
    const row = _oneLabel('device', c.row_id, maps);
    const reader = _oneLabel('reader', c.reader_id, maps);
    const rawParts = [];
    if (row.isRaw || row.label !== row.raw) rawParts.push(row.raw);
    if (reader.isRaw || reader.label !== reader.raw) rawParts.push(reader.raw);
    const title = `Cell · ${row.label} × ${reader.label}`;
    const skew = cellProvenanceSkew(c, payload);
    const versions = matrixVersions(payload);
    const reasons = [];
    if (String(mapping.observability || '').toLowerCase() === 'not_observable') {
      reasons.push('No measurement or mapping edge observes this load at this reader.');
    }
    if (String(mapping.mapping_status || '').toLowerCase() === 'conflicted') {
      reasons.push('Competing mapping evidence conflicts; the estimate is withheld.');
    }
    if (String(mapping.mapping_status || '').toLowerCase() === 'suspected_change') {
      reasons.push('A recent configuration change makes this mapping suspect.');
    }
    return _drillShell(_titleWithRaw(title, rawParts), [
      el('div', { class: 'matrix-drill-summary matrix-cat-' + view.category }, [
        el('span', { class: 'matrix-cell-glyph' }, view.glyph),
        el('span', {}, 'Not yet estimated — cell evidence only'),
        el('strong', {}, '—'),
        el('span', { class: 'stat-hint' }, '—'),
      ]),
      el('div', { class: 'stat-label' }, 'Mapping & power'),
      kv([
        ['Mapping status', label(mapping.mapping_status || 'unknown')],
        ['How the reader observes it', label(mapping.observability || 'unknown')],
        ['Relation', mapping.relation_type ? label(mapping.relation_type) : '—'],
        ['Measurement status', label(power.measurement_status || 'unknown')],
        ['Estimate', '—'],
        ['Bounds', '—'],
        ['Identifiability', 'Per-reader matrix cells only'],
        ['Group', c.group_id ? String(c.group_id) : '—'],
      ]),
      el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Event groups'),
      kv([
        ['Matched events', events.matched_event_count === undefined ? '—' : String(events.matched_event_count)],
        ['Confirmed matches', events.confirmed_match_count === undefined ? '—' : String(events.confirmed_match_count)],
        ['Provisional matches', events.provisional_match_count === undefined ? '—' : String(events.provisional_match_count)],
        ['Avg response delay', events.avg_response_delay_ms === undefined || events.avg_response_delay_ms === null
          ? '—' : `${events.avg_response_delay_ms} ms`],
        ['Last matched', events.last_matched_at ? String(events.last_matched_at) : '—'],
      ]),
      el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Provenance & evidence'),
      kv([
        ['Sources used', (Array.isArray(prov.sources_used) ? prov.sources_used : []).map(label).join(', ') || '—'],
        ['Topology version', prov.topology_version_id ? String(prov.topology_version_id) : '—'],
        ['Model version', prov.model_version_id ? String(prov.model_version_id) : '—'],
        ['Mapping version', prov.mapping_version_id ? String(prov.mapping_version_id) : '—'],
        ['Matrix header', versions.topo || versions.map
          ? `topology ${versions.topo || '—'} / mapping ${versions.map || '—'}` : '—'],
      ]),
      skew.skewed
        ? el('p', { class: 'stat-hint matrix-cell-skew-note' },
            `This cell was computed on older versions (topology ${skew.cellTopo || '—'} / mapping ${skew.cellMap || '—'}) than the matrix header now serves (topology ${skew.topo || '—'} / mapping ${skew.map || '—'}).`)
        : null,
      el('p', { class: 'stat-hint matrix-cell-no-estimate', style: 'margin-top:10px' },
        `No device-level estimate has been published for this load yet; this cell is per-reader evidence only, so no device grade or bounds are shown here. ${intervalNote}`),
      el('p', { class: 'stat-hint matrix-cell-reconcile' },
        'The grid cell number is a reader-level measurement (what this reader sees); a device-level estimate is published separately for the load when one exists.'),
      _evidenceRefs(prov.evidence_refs),
      el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Confidence components'),
      _confidenceComponents(c.confidence),
      el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Reasons for uncertainty / contradictions'),
      reasons.length
        ? el('ul', { class: 'matrix-reasons' }, reasons.map((r) => el('li', {}, r)))
        : el('p', { class: 'stat-hint' }, 'No uncertainty or contradiction reason published.'),
    ]);
  }
  const maps = _drillLabels(payload);
  const row = _oneLabel('device', c.row_id, maps);
  const reader = _oneLabel('reader', c.reader_id, maps);
  const rawParts = [];
  if (row.isRaw || row.label !== row.raw) rawParts.push(row.raw);
  if (reader.isRaw || reader.label !== reader.raw) rawParts.push(reader.raw);
  const title = `Cell · ${row.label} × ${reader.label}`;
  const skew = cellProvenanceSkew(c, payload);
  const versions = matrixVersions(payload);
  const reasons = [];
  if (view.category === 'group_only' || String(c.identifiability).toLowerCase() === 'non_identifiable') {
    reasons.push('The reader observes only the group sum; no per-device split is identifiable.');
  }
  if (String(mapping.observability || '').toLowerCase() === 'not_observable') {
    reasons.push('No measurement or mapping edge observes this load at this reader.');
  }
  if (String(mapping.mapping_status || '').toLowerCase() === 'conflicted') {
    reasons.push('Competing mapping evidence conflicts; the estimate is withheld.');
  }
  if (String(mapping.mapping_status || '').toLowerCase() === 'suspected_change') {
    reasons.push('A recent configuration change makes this mapping suspect.');
  }
  return _drillShell(_titleWithRaw(title, rawParts), [
    el('div', { class: 'matrix-drill-summary matrix-cat-' + view.category }, [
      el('span', { class: 'matrix-cell-glyph' }, view.glyph),
      el('span', {}, view.text),
      el('strong', {}, view.value),
      el('span', { class: 'stat-hint' }, interval),
    ]),
    el('div', { class: 'stat-label' }, 'Mapping & power'),
    kv([
      ['Mapping status', label(mapping.mapping_status || 'unknown')],
      ['How the reader observes it', label(mapping.observability || 'unknown')],
      ['Relation', mapping.relation_type ? label(mapping.relation_type) : '—'],
      ['Measurement status', label(power.measurement_status || 'unknown')],
      ['Estimate', view.value],
      ['Bounds', interval],
      ['Identifiability', label(c.identifiability || 'unknown')],
      ['Group', c.group_id ? String(c.group_id) : '—'],
    ]),
    el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Event groups'),
    kv([
      ['Matched events', events.matched_event_count === undefined ? '—' : String(events.matched_event_count)],
      ['Confirmed matches', events.confirmed_match_count === undefined ? '—' : String(events.confirmed_match_count)],
      ['Provisional matches', events.provisional_match_count === undefined ? '—' : String(events.provisional_match_count)],
      ['Avg response delay', events.avg_response_delay_ms === undefined || events.avg_response_delay_ms === null
        ? '—' : `${events.avg_response_delay_ms} ms`],
      ['Last matched', events.last_matched_at ? String(events.last_matched_at) : '—'],
    ]),
    el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Provenance & evidence'),
    kv([
      ['Sources used', (Array.isArray(prov.sources_used) ? prov.sources_used : []).map(label).join(', ') || '—'],
      ['Topology version', prov.topology_version_id ? String(prov.topology_version_id) : '—'],
      ['Model version', prov.model_version_id ? String(prov.model_version_id) : '—'],
      ['Mapping version', prov.mapping_version_id ? String(prov.mapping_version_id) : '—'],
      ['Matrix header', versions.topo || versions.map
        ? `topology ${versions.topo || '—'} / mapping ${versions.map || '—'}` : '—'],
    ]),
    skew.skewed
      ? el('p', { class: 'stat-hint matrix-cell-skew-note' },
          `This cell was computed on older versions (topology ${skew.cellTopo || '—'} / mapping ${skew.cellMap || '—'}) than the matrix header now serves (topology ${skew.topo || '—'} / mapping ${skew.map || '—'}).`)
      : null,
    el('p', { class: 'stat-hint matrix-cell-reconcile' },
      'The grid cell number is a reader-level measurement (what this reader sees); the device-level estimate for this load is shown on its device page. A cell interval is reader-level evidence, never a device bound.'),
    _evidenceRefs(prov.evidence_refs),
    el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Confidence components'),
    _confidenceComponents(c.confidence),
    el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Reasons for uncertainty / contradictions'),
    reasons.length
      ? el('ul', { class: 'matrix-reasons' }, reasons.map((r) => el('li', {}, r)))
      : el('p', { class: 'stat-hint' }, 'No uncertainty or contradiction reason published.'),
  ]);
}

function matrixReaderDrill(payload, readerId) {
  const data = payload || {};
  const totals = data.reader_totals || {};
  const maps = _drillLabels(data);
  const one = readerId !== undefined && readerId !== null && String(readerId) !== '';
  const readers = one
    ? (Object.prototype.hasOwnProperty.call(totals, String(readerId)) ? [String(readerId)] : [])
    : Object.keys(totals).sort();
  const rawOn = _rawIdsOn();
  const readerCell = (reader, raw) => {
    const info = _oneLabel('reader', raw || reader, maps);
    if (info.isRaw) return info.raw;
    return el('span', { class: 'matrix-drill-labelled', title: info.raw }, [
      info.label,
      el('span', { class: 'matrix-drill-raw', hidden: !rawOn }, info.raw),
    ]);
  };
  // One selected reader: the heading already names it once (human label +
  // raw secondary), so its single totals row carries only the numbers.
  const rows = readers.map((reader) => {
    const t = totals[reader] || {};
    const tds = [
      el('td', { class: 'num' }, watts(t.measured_w)),
      el('td', { class: 'num' }, watts(t.known_contrib_w)),
      el('td', { class: 'num' }, watts(t.residual_w)),
      el('td', { class: 'num' }, watts(t.unknown_w)),
    ];
    return el('tr', {}, one ? tds : [el('th', {}, readerCell(reader)), ...tds]);
  });
  const headCells = one
    ? [
        el('th', { class: 'num' }, 'Measured'), el('th', { class: 'num' }, 'Known'),
        el('th', { class: 'num' }, 'Residual'), el('th', { class: 'num' }, 'Unknown'),
      ]
    : [
        el('th', {}, 'Reader'), el('th', { class: 'num' }, 'Measured'),
        el('th', { class: 'num' }, 'Known'), el('th', { class: 'num' }, 'Residual'),
        el('th', { class: 'num' }, 'Unknown'),
      ];
  const table = readers.length
    ? el('div', { class: 'table-wrap' }, [
        el('table', { class: 'data' }, [
          el('thead', {}, el('tr', {}, headCells)),
          el('tbody', {}, rows),
        ]),
      ])
    : el('p', { class: 'stat-hint' }, 'No published totals for this reader.');
  const selected = one ? _oneLabel('reader', readerId, maps) : null;
  const body = el('div', {}, [
    one
      ? el('div', { class: 'matrix-drill-title' }, [
          el('span', { class: 'matrix-drill-title-main' }, `Reader · ${selected.label}`),
          selected.isRaw
            ? null
            : el('span', { class: 'matrix-drill-title-raw', hidden: !rawOn }, selected.raw),
        ])
      : null,
    el('p', { class: 'stat-hint' },
      'A reader column shows its own measured total, known contributions and unexplained residual. Columns are never summed. These are reader-level measurements, not per-device estimates.'),
    table,
  ]);
  return _drillShell('Reader drill-down', body);
}

// row_id -> {label, kind} from payload.rows (nested rooms -> devices/groups).
function _rowLabels(payload) {
  const out = new Map();
  const walk = (nodes) => {
    (Array.isArray(nodes) ? nodes : []).forEach((node) => {
      if (node && node.row_id && node.label) out.set(String(node.row_id), String(node.label));
      if (node && Array.isArray(node.children)) walk(node.children);
    });
  };
  walk(payload && payload.rows);
  return out;
}

function matrixRowDrill(payload, rowId) {
  const data = payload || {};
  const cells = Array.isArray(data.cells) ? data.cells : [];
  const maps = _drillLabels(data);
  const rowLabels = _rowLabels(data);
  const rowName = (id) => {
    const raw = String(id);
    if (rowLabels.has(raw)) return rowLabels.get(raw);
    const info = _oneLabel('device', raw, maps);
    return info.label;
  };
  const rawOn = _rawIdsOn();
  const readerText = (readerId) => {
    const info = _oneLabel('reader', readerId, maps);
    const node = info.isRaw
      ? info.raw
      : el('span', { title: info.raw }, [
          rawOn ? `${info.label} (${info.raw})` : info.label,
          rawOn ? null : el('span', { class: 'matrix-drill-raw', hidden: true }, info.raw),
        ]);
    return {
      label: info.isRaw ? info.raw : (rawOn ? `${info.label} (${info.raw})` : info.label),
      raw: info.raw,
      node,
    };
  };

  const byRow = new Map();
  cells.forEach((c) => {
    if (!c || !c.row_id) return;
    if (!byRow.has(c.row_id)) byRow.set(c.row_id, []);
    byRow.get(c.row_id).push(c);
  });
  const one = rowId !== undefined && rowId !== null && String(rowId) !== '';
  const body = el('div', {}, [
    el('p', { class: 'stat-hint' },
      'A row shows its observed readers and mapping history. A group row represents its members; it does not identify them individually. Each reader line is a reader-level measurement; the device-level estimate for this row is published separately on its device page.'),
  ]);
  if (one) {
    const id = String(rowId);
    const rcells = byRow.get(id) || [];
    const label = rowName(id);
    body.append(el('div', { class: 'matrix-drill-title', title: label !== id ? id : undefined }, [
      el('span', { class: 'matrix-drill-title-main' }, label),
      label !== id ? el('span', { class: 'matrix-drill-title-raw', hidden: !rawOn }, id) : null,
    ]));
    if (!rcells.length) {
      body.append(el('p', { class: 'stat-hint' }, 'No cells published for this row.'));
    } else {
      const readerLine = el('div', { class: 'stat-hint' }, rcells.flatMap((c, i) => [
        i ? ', ' : null,
        readerText(c.reader_id).node,
        `: ${cellView(c).text}`,
      ].filter((x) => x !== null)));
      body.append(readerLine);
    }
  } else {
    [...byRow.entries()].sort((a, b) => a[0].localeCompare(b[0])).forEach(([rid, rcells]) => {
      const readerLine = el('div', { class: 'stat-hint' }, rcells.flatMap((c, i) => [
        i ? ', ' : null,
        readerText(c.reader_id).node,
        `: ${cellView(c).text}`,
      ].filter((x) => x !== null)));
      body.append(el('div', { class: 'matrix-row-drill-item' }, [
        el('div', { class: 'matrix-drill-title', title: rowName(rid) !== rid ? rid : undefined }, [
          el('span', { class: 'matrix-drill-title-main' }, rowName(rid)),
          rowName(rid) !== rid ? el('span', { class: 'matrix-drill-title-raw', hidden: !rawOn }, rid) : null,
        ]),
        readerLine,
      ]));
    });
  }
  return _drillShell('Row drill-down', body);
}

// Append a cell drill drawer to the DOM root.  Kept as a function (not a card
// in the grid) so clicking a cell opens it on demand without a full re-render.
function matrixDrillDrawer(kind, context) {
  if (kind === 'cell') return matrixCellDrill(context.cell, context.payload, context);
  if (kind === 'reader') return matrixReaderDrill(context.payload, context.readerId);
  if (kind === 'row') return matrixRowDrill(context.payload, context.rowId);
  return _drillShell('Detail', el('p', { class: 'stat-hint' }, 'No detail available.'));
}

export {
  matrixSourceLedgerCard,
  matrixIdentifiabilityCard,
  matrixCellDrill,
  matrixReaderDrill,
  matrixRowDrill,
  matrixDrillDrawer,
};
