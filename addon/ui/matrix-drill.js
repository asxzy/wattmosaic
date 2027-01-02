/* ==========================================================================
   WattMosaic Engine panel — matrix-drill.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.
   ========================================================================== */

import { ago, card, el, emptyState, kv, label, percent, state, watts } from './core.js';
import { cellProvenanceSkew, cellView, mappingBlocksDiffer, matrixLedgerList, matrixVersions, negativeResidualNote, rowTree } from './matrix-model.js';
import { deviceLabelMap, displayLabel, isStaleStoredEstimate, labelCounts, readerLabelMap, readerReporting, readerScopeAllowed, readerScopeMap, shortId, storedEstimateCaveat } from './labels.js';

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

function _confidenceComponents(confidence, opts = {}) {
  const c = confidence || {};
  // dev.37 (chloe F1): a cell computed under older versions can still carry
  // stored association confidence.  Show the stored value, but mark it as
  // older right beside Event Association instead of letting it read current.
  const older = Boolean(opts && opts.skew && opts.skew.skewed);
  const rows = Object.keys(c)
    .filter((k) => typeof c[k] === 'number')
    .sort()
    .map((k) => [label(k), (k === 'event_association' && older)
      ? el('span', {}, [
          percent(c[k], 0),
          el('span', {
            class: 'matrix-drill-older',
            title: 'Stored association computed on older versions than the matrix header',
          }, 'Older version'),
        ])
      : percent(c[k], 0)]);
  return rows.length
    ? kv(rows)
    : el('p', { class: 'stat-hint' }, 'No confidence components published.');
}

// The published per-cell detail (GET /matrix/cells/{row}/{reader}) carries
// uncertainty_reasons and contradictions that the matrix list payload omits.
// Render both verbatim; local flag reasons are only a fallback when the
// published detail was not available.
function _publishedReasons(detail) {
  const list = detail && Array.isArray(detail.uncertainty_reasons) ? detail.uncertainty_reasons : [];
  return list
    .filter((r) => typeof r === 'string' && r.trim())
    .map((r) => r.trim());
}

function _publishedContradictions(detail) {
  const list = detail && Array.isArray(detail.contradictions) ? detail.contradictions : [];
  const out = [];
  list.forEach((entry) => {
    if (!entry || typeof entry !== 'object') return;
    const from = entry.from === null || entry.from === undefined ? '' : String(entry.from);
    const to = entry.to === null || entry.to === undefined ? '' : String(entry.to);
    if (!from && !to) return;
    const at = entry.at === null || entry.at === undefined ? '' : String(entry.at);
    const text = `${from || '—'} → ${to || '—'}${at ? ` at ${at}` : ''}`;
    out.push({ text, from, to, at });
  });
  return out;
}

//: Visible rows for long published reason / contradiction lists.
const REASON_LIMIT = 5;

// dev.73 item 480: the engine caps the published `contradictions` list at 200
// entries and reports the full count in `contradictions_total`.  Count the
// published total when the field is a finite non-negative integer; a legacy
// payload without it falls back to the list length (today's behaviour).  There
// is no `uncertainty_reasons_total` field (the reasons list is never capped).
function _contradictionTotal(published, detail) {
  const raw = detail && typeof detail === 'object' ? detail.contradictions_total : undefined;
  if (typeof raw === 'number' && Number.isFinite(raw) && Number.isInteger(raw) && raw >= 0) {
    return raw;
  }
  return published.contradictions.length;
}

function _reasonList(published, localReasons, detail) {
  const reasons = detail
    ? [
        ...published.reasons,
        ...published.contradictions.map((c) => c.text),
      ]
    : localReasons;
  if (!reasons.length) {
    return el('p', { class: 'stat-hint' }, 'No uncertainty or contradiction reason published.');
  }
  const shown = reasons.slice(0, REASON_LIMIT);
  const rest = reasons.length - shown.length;
  const reasonCount = published.reasons.length;
  const contradictionCount = _contradictionTotal(published, detail);
  // The entries are plain `confirmed → unknown at <time>` mapping-history
  // transitions, so name them plainly; when the total is 0 the clause keeps
  // the plain "0 contradictions" copy.
  const contradictionClause = contradictionCount > 0
    ? `${contradictionCount} mapping-history transition${contradictionCount === 1 ? '' : 's'}`
    : '0 contradictions';
  const publishedSummary = detail
    ? ` (${reasonCount} uncertainty reason${reasonCount === 1 ? '' : 's'} and `
      + `${contradictionClause} published in total)`
    : '';
  return el('div', { class: 'matrix-reasons-wrap' }, [
    el('ul', { class: 'matrix-reasons' }, shown.map((r) => el('li', {}, r))),
    rest > 0
      ? el('p', { class: 'stat-hint matrix-reasons-more' },
          `… and ${rest} more${publishedSummary}.`)
      : null,
  ]);
}

const _rawIdsOn = () => Boolean(state && state.matrix && state.matrix.showRawIds);

// A ref chip renders only when the engine published an id or label; an empty
// "observation:" / "ha_event:" chip is dropped.  The raw id stays behind the
// Raw IDs switch (and in the chip title); the kind is always visible.
function _evidenceRefs(refs) {
  const list = (Array.isArray(refs) ? refs : []).filter((r) => {
    if (!r) return false;
    const id = r.id === null || r.id === undefined ? '' : String(r.id).trim();
    const lbl = r.label === null || r.label === undefined ? '' : String(r.label).trim();
    return Boolean(id || lbl);
  });
  if (!list.length) return el('p', { class: 'stat-hint' }, 'No evidence references published.');
  const rawOn = _rawIdsOn();
  // dev.31: never render a chip whose only visible content is a bare
  // "kind:" prefix.  With Raw IDs off and no plain label the chip is dropped;
  // with Raw IDs on the kind + raw id is the audit chip; a plain label shows
  // in both modes.  Rule holds for every kind (observation, ha_event, record…).
  const chips = [];
  list.forEach((r) => {
    const kind = String((r && r.kind) || 'evidence');
    const id = r && r.id !== null && r.id !== undefined ? String(r.id).trim() : '';
    const lbl = r && r.label !== null && r.label !== undefined ? String(r.label).trim() : '';
    if (!lbl && !rawOn) return;
    const plain = lbl || (id ? `${label(kind)} ${id}` : label(kind));
    const title = rawOn ? (id ? `${kind}: ${id}` : `${kind}: ${lbl || kind}`) : plain;
    chips.push(el('span', {
      class: `chip matrix-evidence-chip${rawOn ? ' raw-ids-on' : ''}`,
      dataset: { kind },
      title,
    }, [
      el('span', { class: 'matrix-drill-kind' }, rawOn ? `${kind}: ` : `${label(kind)}: `),
      rawOn
        ? (lbl
          ? el('span', { class: 'matrix-drill-label' }, lbl)
          : el('span', { class: 'matrix-drill-evidence-id' }, id))
        : el('span', { class: 'matrix-drill-label' }, lbl),
    ]));
  });
  if (!chips.length) {
    return el('p', { class: 'stat-hint' }, 'No evidence references published.');
  }
  return el('div', { class: 'matrix-evidence-refs' }, chips);
}

// A raw engine id value: visible only with Raw IDs on, always in title and in
// the DOM (hidden) so auditing and find-in-page still reach it.
function _rawValueNode(raw, cls = 'matrix-drill-raw', plain = null) {
  const value = String(raw);
  const rawOn = _rawIdsOn();
  // dev.31: the title carries the raw id only with Raw IDs on; off it is a
  // plain em dash (the id stays hidden in the DOM for auditing).  dev.32 H3:
  // an optional plain label stands in for the raw id while Raw IDs is off.
  return el('span', { title: rawOn ? value : undefined }, [
    rawOn ? null : `${plain === null || plain === undefined || plain === '' ? '—' : plain} `,
    el('span', { class: cls, hidden: !rawOn }, value),
  ]);
}

// The plain version label for a topology/mapping/model id: numeric versions
// read as "v220" / "v30" / "v5"; an opaque id falls back to its short audit
// form, never the full raw id (and never a raw prefix like mset-/mdl-).
function _versionPlain(raw) {
  const value = String(raw === null || raw === undefined ? '' : raw).trim();
  if (!value) return '';
  const m = /^v(\d+)$/i.exec(value) || /-(\d+)$/.exec(value);
  if (m) return `v${m[1]}`;
  return shortId(value) || '';
}

// A kv-style row whose value is a raw version id (topology/mapping/model).
function _versionRow(labelText, raw) {
  if (raw === null || raw === undefined || String(raw) === '') return [labelText, '—'];
  return [labelText, _rawValueNode(raw, 'matrix-drill-raw', _versionPlain(raw))];
}

// The "last matched" row: relative time primary, ISO timestamp hidden unless
// Raw IDs is on (the title always carries the ISO value).
function _lastMatchedRow(iso) {
  if (!iso) return ['Last matched', '—'];
  const rawOn = _rawIdsOn();
  return ['Last matched', el('span', { title: String(iso) }, [
    el('span', { class: 'matrix-drill-when' }, ago(iso)),
    el('span', { class: 'matrix-drill-raw matrix-drill-when-raw', hidden: !rawOn }, ` (${String(iso)})`),
  ])];
}

// The cell's group id: hidden behind Raw IDs off (the group is not a human
// name, so off shows a dash rather than a raw group id).
function _groupRow(groupId) {
  if (groupId === null || groupId === undefined || String(groupId) === '') return ['Group', '—'];
  return ['Group', _rawValueNode(groupId)];
}

// Version-provenance rows shared by both cell drill branches.
function _provenanceRows(prov, versions, skew) {
  const rawOn = _rawIdsOn();
  const hasTopo = versions.topo !== null && versions.topo !== undefined && String(versions.topo) !== '';
  const hasMap = versions.map !== null && versions.map !== undefined && String(versions.map) !== '';
  const matrixHeader = hasTopo || hasMap
    ? `topology ${versions.topo || '—'} / mapping ${versions.map || '—'}` : '';
  const plainHeader = hasTopo || hasMap
    ? `topology ${hasTopo ? (_versionPlain(versions.topo) || '—') : '—'} / mapping ${hasMap ? (_versionPlain(versions.map) || '—') : '—'}`
    : '—';
  const rows = [
    ['Sources used', (Array.isArray(prov.sources_used) ? prov.sources_used : []).map(label).join(', ') || '—'],
    _versionRow('Topology version', prov.topology_version_id),
    _versionRow('Model version', prov.model_version_id),
    _versionRow('Mapping version', prov.mapping_version_id),
    ['Matrix header', el('span', { title: rawOn && matrixHeader ? matrixHeader : undefined }, [
      rawOn ? null : `${plainHeader} `,
      matrixHeader ? el('span', { class: 'matrix-drill-raw', hidden: !rawOn }, matrixHeader) : null,
    ])],
  ];
  return rows;
}

// dev.53 P4: a cell carries its own timestamps and freshness (E1: synthesized
// cells use the estimate's updated_at and exp(-age/300s)).  Show them so a
// stale synthesized value cannot read as current; absent -> no rows.
function _cellFreshnessRows(c, opts = {}) {
  const cell = c && typeof c === 'object' ? c : {};
  const ts = cell.timestamps && typeof cell.timestamps === 'object' ? cell.timestamps : {};
  const iso = ts.updated_at || ts.last_observed_at || ts.first_observed_at || null;
  const conf = cell.confidence && typeof cell.confidence === 'object' ? cell.confidence : {};
  const fresh = typeof conf.freshness === 'number' && Number.isFinite(conf.freshness)
    ? conf.freshness : null;
  const skew = opts && typeof opts === 'object' ? opts.skew : null;
  const older = Boolean(skew && skew.skewed);
  const rows = [];
  if (iso) {
    const at = String(iso);
    const valid = !Number.isNaN(Date.parse(at));
    rows.push(['Updated', `${valid ? _stampAbsolute(at) : at}${valid ? ` (${ago(at)})` : ''}`]);
  }
  if (fresh !== null) {
    const stale = fresh < 0.5;
    rows.push(['Freshness', el('span', {}, [
      percent(fresh, 0),
      older ? el('span', {
        class: 'matrix-drill-older',
        title: 'Freshness decayed from a cell computed on older versions than the matrix header',
      }, ' Older version') : null,
      stale ? el('span', { class: 'stat-hint matrix-cell-stale' },
        ' — not fresh (the stored value decays with age and is not a live reading)') : null,
    ])]);
  } else if (opts && opts.estimated === true) {
    // dev.55 item 5: an estimated cell with no published freshness still says
    // so (the device page shows 0%); shared unknown cells keep no row.
    rows.push(['Freshness', el('span', {}, [
      el('span', { class: 'stat-hint' }, '— no freshness published for this cell'),
    ])]);
  }
  return rows;
}

function _skewNote(skew) {
  if (!skew || !skew.skewed) return null;
  const rawOn = _rawIdsOn();
  return el('p', { class: 'stat-hint matrix-cell-skew-note' }, [
    'This cell was computed on older versions',
    el('span', {
      class: 'matrix-drill-raw',
      hidden: !rawOn,
      title: rawOn ? `topology ${skew.cellTopo || '—'} / mapping ${skew.cellMap || '—'}` : undefined,
    }, ` (topology ${skew.cellTopo || '—'} / mapping ${skew.cellMap || '—'})`),
    ' than the matrix header now serves',
    el('span', {
      class: 'matrix-drill-raw',
      hidden: !rawOn,
      title: rawOn ? `topology ${skew.topo || '—'} / mapping ${skew.map || '—'}` : undefined,
    }, ` (topology ${skew.topo || '—'} / mapping ${skew.map || '—'})`),
    '.',
  ]);
}

// Closing a drill returns to the plain #/matrix route when the hash is a
// drill deep link, so Back/refresh stay consistent and the router does not
// reopen the drawer.
function _closeDrill(event) {
  const target = event && event.target;
  const close = target && typeof target.closest === 'function' ? target.closest('#matrix-drill-host') : null;
  const host = close || (target && typeof target.closest === 'function' ? target.closest('.card') : null);
  if (host) host.hidden = true;
  try {
    if (typeof location !== 'undefined' && /^#\/matrix\/(cells|rows|readers)\//.test(String(location.hash || ''))) {
      location.hash = '#/matrix';
    }
  } catch {
    // A read-only location in a test shim simply skips the hash reset.
  }
  if (host) {
    const target = host._wmReturnFocus;
    const selector = host._wmReturnSelector
      || (typeof document !== 'undefined' ? document._wmDrillReturnSelector : null);
    if (target && typeof target.focus === 'function') {
      try { target.focus(); } catch { /* best-effort focus restore */ }
    }
    // The close resets the hash, which redraws the grid and replaces the
    // trigger node; view-matrix re-focuses the matching button after render.
    // dev.33 I5: an empty string still records the request so a deep-link
    // Close lands on the Matrix heading rather than BODY.
    if (typeof document !== 'undefined') {
      document._wmDrillReturnSelector = selector || '';
    }
  }
}

function _drillShell(title, body) {
  return card(title, body, {
    actions: [el('button', {
      class: 'btn btn-ghost btn-sm', type: 'button',
      onclick: _closeDrill,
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
  return el('div', { class: 'matrix-drill-title', title: hasRaw && _rawIdsOn() ? rawParts.join(' × ') : undefined }, [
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

// Dev.72 item 478: true when the device row is withheld as implausible but is
// PLACED on the active topology tree (no off_tree marker on the row or cell).
function _rowCellOffTree(payload, rowId) {
  if (!payload || !Array.isArray(payload.cells) || !rowId) return false;
  return payload.cells.some((cell) => cell && cell.off_tree === true
    && String(cell.row_id || '') === String(rowId));
}

function _placedImplausibleRow(c, devices = null, rowId = null, payload = null) {
  const rid = rowId || (c && c.row_id) || null;
  if (!rid) return false;
  if (c && c.off_tree === true) return false;
  if (_rowCellOffTree(payload, rid)) return false;
  const list = Array.isArray(devices) ? devices
    : (devices && Array.isArray(devices.devices) ? devices.devices : []);
  const row = list.find((d) => d && (String(d.subject_id || d.device_id || d.id || '') === String(rid)));
  if (!row || row.off_tree === true) return false;
  return String(row.unavailable_reason || '') === 'implausible_ct_mapping';
}

// Item 190: a device/component row that is not placed on the active topology
// is not current confirmation evidence.  The drill says so plainly beside the
// neutralised facts and keeps the stored provenance for audit.
function _offTreeCaveat(c, payload = null, devices = null, rowId = null, endpoints = null) {
  const rid = rowId || (c && c.row_id) || null;
  const list = Array.isArray(devices) ? devices
    : (devices && Array.isArray(devices.devices) ? devices.devices : []);
  const row = rid
    ? list.find((d) => d && (String(d.subject_id || d.device_id || d.id || '') === String(rid)))
    : null;
  const unavailable = row ? String(row.unavailable_reason || '') : '';
  const cellOff = Boolean(c && c.off_tree === true);
  const rowImplausible = unavailable === 'implausible_ct_mapping';
  const rowUnplaced = Boolean(row && (row.off_tree === true
    || unavailable === 'unplaced_no_mapping_edge'));
  // Dev.72 item 478: a placed implausible row is on the active topology; it
  // keeps the non-lighting circuit caveat but never claims it is not placed.
  // A placed row has an off_tree:false witness when the device list carries it
  // (the tree placed it); absent that, the row is placed unless marked off.
  const rowPlaced = rowImplausible && !rowUnplaced
    && !(row && row.off_tree === true) && !cellOff
    && !_rowCellOffTree(payload, rid);
  // Dev.66: a placed row gets no off-tree caveat.  Only a neutralised cell,
  // an explicitly unplaced device row, or an implausible CT mapping (which
  // outranks off-tree masking) produces one.
  if (!cellOff && !rowImplausible && !rowUnplaced) return null;
  if (rowImplausible) {
    // Dev.65: an implausible CT mapping outranks off-tree masking; never a raw
    // reader id and never the generic only-off-tree sentence.  Dev.72: the
    // label must come from a circuit-scope (or legacy/unknown) endpoint, never
    // a panel feed leg or single-subject endpoint.
    const scopes = readerScopeMap(endpoints);
    const maps = payload
      ? { readers: readerLabelMap(payload, null), devices: new Map(), scopes }
      : null;
    const labels = [];
    for (const ref of (Array.isArray(row.evidence_refs) ? row.evidence_refs : [])) {
      if (!ref || typeof ref !== 'object' || String(ref.kind || '') !== 'observation') continue;
      const id = String(ref.id || ref.reader_id || ref.endpoint_id || '');
      if (!id) continue;
      if (!readerScopeAllowed(scopes.get(id) || '')) continue;
      const lbl = maps ? displayLabel('reader', id, maps, { duplicates: labelCounts(maps) }) : '';
      if (lbl && lbl !== id && !/^plug_/i.test(lbl) && !/^refoss_/i.test(lbl)
        && !/^[a-z0-9]+(_[a-z0-9]+)+$/i.test(lbl)) labels.push(lbl);
    }
    const label = labels.find((l) => !/light|lamp|lighting/i.test(l)) || null;
    const caveat = label
      ? `Mapped to ${label} — a declared non-lighting circuit; this light cannot be on it, so no wattage is shown.`
      : 'Mapped to a declared non-lighting circuit; this light cannot be on it, so no wattage is shown.';
    if (rowPlaced) {
      return el('p', { class: 'stat-hint matrix-cell-off-tree-note' }, caveat);
    }
    return el('p', { class: 'stat-hint matrix-cell-off-tree-note' },
      'Not in the active topology — ' + caveat
      + ' Also not placed on the active topology yet — it has no circuit mapping edge.');
  }
  return el('p', { class: 'stat-hint matrix-cell-off-tree-note' },
    'Not in the active topology — this load is not placed on the active topology, so stored confirmation and measurement are not shown here.');
}

// The published estimate the engine actually produced for a measured load.
function matrixCellDrill(cell, payload, context = null) {
  const c = cell || {};
  const view = cellView(c);
  const ctx = context && typeof context === 'object' ? context : null;
  const offTreeCaveat = _offTreeCaveat(c, payload, ctx ? ctx.devices : null,
    null, ctx ? (ctx.endpoints || null) : null);
  const placedImplausible = _placedImplausibleRow(c, ctx ? ctx.devices : null, null, payload);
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
  // dev.31: a cell that publishes a numeric estimate with a usable
  // identifiability grade (e.g. the 227 W laundry cell) IS a real estimate;
  // never demote it to "Not yet estimated — cell evidence only".  The override
  // is only for a cell that carries no published device estimate at all.
  const estimate = power.estimated_power_w;
  const numericEstimate = estimate !== null && estimate !== undefined && estimate !== ''
    && Number.isFinite(Number(estimate));
  const ident = String(c.identifiability || '').toLowerCase();
  const measureStatus = String(power.measurement_status || '').toLowerCase();
  const hasEstimate = numericEstimate
    && (measureStatus === 'estimated' || measureStatus === 'measured')
    && ident !== 'non_identifiable' && ident !== 'group_identifiable' && ident !== 'insufficient_evidence';
  const noDeviceEstimate = Boolean(context) && typeof context === 'object'
    && String(c.row_kind || '') === 'device'
    && !hasEstimate
    && !_publishedDeviceEstimate(context.devices, context.snapshot, c.row_id);
  const detail = context && typeof context === 'object' ? context.detail : null;
  const snapForLoss = context && typeof context === 'object' ? context.snapshot : null;
  const lossCaveat = (() => {
    if (!snapForLoss || !c.reader_id) return null;
    const reporting = readerReporting(snapForLoss, null, null);
    if (!reporting) return null;
    const maps = _drillLabels(payload);
    const readerLabel = (rid) => _oneLabel('reader', rid, maps).label;
    const loss = reporting.lossFor([String(c.reader_id)], readerLabel);
    if (!loss) return null;
    let message = loss.message;
    // dev.55 Chloe residual: only a numeric estimate is a "Stored estimate";
    // a null/unknown cell has no current reading instead (not_reporting keeps
    // its own sentence).  Mirrors labels.js lossFields(..., numeric).
    if (!numericEstimate && !loss.not_reporting) {
      const names = Array.isArray(loss.reader_labels) ? loss.reader_labels : [];
      const joined = names.length === 1
        ? names[0]
        : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
      const subject = names.length === 1
        ? `its source reader ${joined}`
        : `its source readers ${joined}`;
      message = names.length
        ? `No current reading — ${subject} ${names.length === 1 ? 'has' : 'have'} no current reading.`
        : 'No current reading — the source reader has no current reading.';
    }
    return el('p', { class: 'stat-hint matrix-cell-reader-loss' }, message);
  })();
  const published = {
    reasons: _publishedReasons(detail),
    contradictions: _publishedContradictions(detail),
  };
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
    const freshnessRows = _cellFreshnessRows(c, { skew });
    return _drillShell(_titleWithRaw(title, rawParts), [
      offTreeCaveat,
      lossCaveat,
      el('div', { class: 'matrix-drill-summary matrix-cat-' + view.category }, [
        el('span', { class: 'matrix-cell-glyph' }, view.glyph),
        el('span', {}, offTreeCaveat && !placedImplausible ? 'Not in the active topology' : 'Not yet estimated — cell evidence only'),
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
        _groupRow(c.group_id),
      ]),
      freshnessRows.length
        ? el('div', {}, [
            el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Cell timestamps & freshness'),
            kv(freshnessRows),
          ])
        : null,
      _mappingHistoryNote(c, detail),
      el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Event groups'),
      kv([
        ['Matched events', events.matched_event_count === undefined ? '—' : String(events.matched_event_count)],
        ['Confirmed matches', events.confirmed_match_count === undefined ? '—' : String(events.confirmed_match_count)],
        ['Provisional matches', events.provisional_match_count === undefined ? '—' : String(events.provisional_match_count)],
        ['Avg response delay', events.avg_response_delay_ms === undefined || events.avg_response_delay_ms === null
          ? '—' : `${events.avg_response_delay_ms} ms`],
        _lastMatchedRow(events.last_matched_at),
      ]),
      el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Provenance & evidence'),
      kv(_provenanceRows(prov, versions, skew)),
      _skewNote(skew),
      el('p', { class: 'stat-hint matrix-cell-no-estimate', style: 'margin-top:10px' },
        `No device-level estimate has been published for this load yet; this cell is per-reader evidence only, so no device grade or bounds are shown here. ${intervalNote}`),
      el('p', { class: 'stat-hint matrix-cell-reconcile' },
        'The grid cell number is a reader-level measurement (what this reader sees); a device-level estimate is published separately for the load when one exists.'),
      _evidenceRefs(prov.evidence_refs),
      el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Confidence components'),
      _confidenceComponents(c.confidence, { skew }),
      el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Reasons for uncertainty / contradictions'),
      _reasonList(published, reasons, detail),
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
    offTreeCaveat,
    lossCaveat,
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
      _groupRow(c.group_id),
    ]),
    _cellFreshnessRows(c, { skew, estimated: hasEstimate }).length
      ? el('div', {}, [
          el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Cell timestamps & freshness'),
          kv(_cellFreshnessRows(c, { skew, estimated: hasEstimate })),
        ])
      : null,
    _mappingHistoryNote(c, detail),
    el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Event groups'),
    kv([
      ['Matched events', events.matched_event_count === undefined ? '—' : String(events.matched_event_count)],
      ['Confirmed matches', events.confirmed_match_count === undefined ? '—' : String(events.confirmed_match_count)],
      ['Provisional matches', events.provisional_match_count === undefined ? '—' : String(events.provisional_match_count)],
      ['Avg response delay', events.avg_response_delay_ms === undefined || events.avg_response_delay_ms === null
        ? '—' : `${events.avg_response_delay_ms} ms`],
      _lastMatchedRow(events.last_matched_at),
    ]),
    el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Provenance & evidence'),
    kv(_provenanceRows(prov, versions, skew)),
    _skewNote(skew),
    el('p', { class: 'stat-hint matrix-cell-reconcile' },
      'The grid cell number is a reader-level measurement (what this reader sees); the device-level estimate for this load is shown on its device page. A cell interval is reader-level evidence, never a device bound.'),
    _evidenceRefs(prov.evidence_refs),
    el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Confidence components'),
    _confidenceComponents(c.confidence, { skew }),
    el('div', { class: 'stat-label', style: 'margin-top:10px' }, 'Reasons for uncertainty / contradictions'),
    _reasonList(published, reasons, detail),
  ]);
}

// True when a reader's total includes the residual of nested child readers.
// The engine's display tree puts a parent reader's leaf beside the branches
// (subpanels/circuits) holding its child reader leaves, under one grouping
// node (see view-overview.js::_nestedReaders).  A reader counts as a parent
// only when at least one sibling/descendant reader leaf publishes a finite
// residual; leaf readers, unknown readers and readers whose children publish
// nothing get no note.
function _readerHasNestedChildResidual(payload, readerId) {
  const data = payload || {};
  const id = String(readerId);
  const totals = data.reader_totals && typeof data.reader_totals === 'object'
    ? data.reader_totals : {};
  const leavesUnder = (node, out) => {
    for (const child of (Array.isArray(node.children) ? node.children : [])) {
      if (!child || typeof child !== 'object') continue;
      if (String(child.kind || '') === 'reader' && child.reader_id) {
        out.push(String(child.reader_id));
      }
      if (Array.isArray(child.children) && child.children.length) {
        leavesUnder(child, out);
      }
    }
    return out;
  };
  const hasPublishedResidual = (rid) => {
    const row = totals[rid];
    if (!row || typeof row !== 'object') return false;
    const raw = row.residual_w;
    return raw !== null && raw !== undefined && raw !== '' && Number.isFinite(Number(raw));
  };
  const check = (nodes) => {
    for (const node of (Array.isArray(nodes) ? nodes : [])) {
      if (!node || typeof node !== 'object') continue;
      const children = Array.isArray(node.children) ? node.children : [];
      if (children.some((c) => c && String(c.kind || '') === 'reader'
        && String(c.reader_id || '') === id)) {
        const nested = [];
        for (const child of children) {
          if (String(child.kind || '') === 'reader' && child.reader_id) {
            nested.push(String(child.reader_id));
          }
          leavesUnder(child, nested);
        }
        if (nested.filter((rid) => rid !== id).some(hasPublishedResidual)) return true;
      }
      if (check(children)) return true;
    }
    return false;
  };
  return check(data.columns);
}

// dev.43: the stamped-detail provenance note for the reader/row drills.
// generated_at is shown as an absolute UTC stamp with the relative age beside
// it (the full ISO value stays in the title); versions are reduced to the
// human "Topology v1878 / Mapping v363" form matching view-matrix.js.
function _stampAbsolute(iso) {
  const raw = iso === null || iso === undefined ? '' : String(iso).trim();
  if (!raw) return '';
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  return d.toISOString().replace('T', ' ').replace(/\.\d+Z$/, 'Z');
}

function _stampVersion(raw, kind) {
  const text = raw === null || raw === undefined ? '' : String(raw).trim();
  if (!text || text === '—') return `${kind} —`;
  const m = /^(?:topo|map|mdl|mset)-v?([a-z0-9]+)$/i.exec(text);
  if (m) {
    const id = m[1];
    if (/^\d+$/.test(id) || kind !== 'Model') return `${kind} v${id}`;
    return `${kind} ${id.slice(0, 6)}…`;
  }
  if (/^v?\d+$/.test(text)) return `${kind} v${text.replace(/^v/i, '')}`;
  return `${kind} ${shortId(text)}`;
}

function _stampNote(detail, gridPayload = null) {
  if (!detail || typeof detail !== 'object') return null;
  const iso = detail.generated_at;
  if (iso === null || iso === undefined || String(iso).trim() === '') return null;
  const absolute = _stampAbsolute(iso);
  const versions = detail.versions && typeof detail.versions === 'object' ? detail.versions : {};
  const parts = [
    _stampVersion(versions.topology_version_id, 'Topology'),
    _stampVersion(versions.mapping_version_id, 'Mapping'),
  ];
  if (versions.model_set_id !== null && versions.model_set_id !== undefined
      && String(versions.model_set_id) !== '') {
    parts.push(_stampVersion(versions.model_set_id, 'Model'));
  }
  // dev.51 item 9: when the grid payload carries its own instant and it
  // differs from the detail instant, print both so the grid totals and this
  // drill can never be read as one snapshot.  Same instant adds nothing.
  const gridIso = gridPayload && typeof gridPayload === 'object' ? gridPayload.generated_at : null;
  let gridNote = '';
  if (gridIso !== null && gridIso !== undefined && String(gridIso).trim() !== '') {
    const tDetail = new Date(String(iso)).getTime();
    const tGrid = new Date(String(gridIso)).getTime();
    if (Number.isFinite(tDetail) && Number.isFinite(tGrid) && tDetail !== tGrid) {
      gridNote = ` · grid instant ${_stampAbsolute(gridIso)}`;
    }
  }
  return el('p', {
    class: 'stat-hint matrix-drill-stamp',
    title: gridNote ? `Published ${String(iso)} · grid ${String(gridIso)}` : `Published ${String(iso)}`,
  }, `Stamped ${absolute}${Number.isNaN(new Date(iso).getTime()) ? '' : ` (${ago(String(iso))})`} · ${parts.join(' / ')}${gridNote}`);
}

// dev.49: the read-time view can overlay the latest numeric estimate on the
// current cell, so current mapping can differ from the newest stored history
// row.  Say so plainly beside the mapping facts, only when they differ.
function _mappingHistoryNote(cell, detail) {
  const history = detail && Array.isArray(detail.mapping_history) ? detail.mapping_history : [];
  if (!history.length) return null;
  const currentCell = cell && typeof cell === 'object' ? cell : {};
  const currentPower = currentCell.power && typeof currentCell.power === 'object' ? currentCell.power : {};
  const currentW = currentPower.estimated_power_w;
  const currentNumeric = currentW !== null && currentW !== undefined && currentW !== ''
    && Number.isFinite(Number(currentW));
  // dev.51 item 8: only a current cell that carries a numeric estimate can
  // differ from history as a read-time overlay; an unknown/null cell (even
  // when both sides are unknown) carries no overlay note.
  if (!currentNumeric) return null;
  const newest = history[history.length - 1];
  const previous = newest && typeof newest === 'object' ? newest.mapping : null;
  const current = currentCell.mapping;
  const historyPower = newest && typeof newest === 'object' && newest.power && typeof newest.power === 'object'
    ? newest.power : {};
  const historyW = historyPower.estimated_power_w;
  const historyNumeric = historyW !== null && historyW !== undefined && historyW !== ''
    && Number.isFinite(Number(historyW));
  const numericDiffers = !historyNumeric || Math.abs(Number(currentW) - Number(historyW)) > 0.01;
  if (!numericDiffers && !mappingBlocksDiffer(current, previous)) return null;
  return el('p', { class: 'stat-hint matrix-cell-mapping-history-note' },
    'The current cell is the read-time view (it can overlay the latest numeric estimate); the newest stored history row shows the persisted mapping.');
}

function _detailFor(detail, key, id) {
  if (!detail || typeof detail !== 'object') return null;
  const actual = detail[key];
  if (actual === null || actual === undefined || String(actual) === '') return null;
  if (String(actual) !== String(id)) return null;
  return detail;
}

function matrixReaderDrill(payload, readerId, detail = null) {
  const data = payload || {};
  const totals = data.reader_totals || {};
  const maps = _drillLabels(data);
  const one = readerId !== undefined && readerId !== null && String(readerId) !== '';
  const detailHit = one ? _detailFor(detail, 'reader_id', readerId) : null;
  const readers = one
    ? ((Object.prototype.hasOwnProperty.call(totals, String(readerId)) || detailHit) ? [String(readerId)] : [])
    : Object.keys(totals).sort();
  const rawOn = _rawIdsOn();
  const readerCell = (reader, raw) => {
    const info = _oneLabel('reader', raw || reader, maps);
    if (info.isRaw) return info.raw;
    return el('span', { class: 'matrix-drill-labelled', title: rawOn ? info.raw : undefined }, [
      info.label,
      el('span', { class: 'matrix-drill-raw', hidden: !rawOn }, info.raw),
    ]);
  };
  // One selected reader: the heading already names it once (human label +
  // raw secondary), so its single totals row carries only the numbers.  A
  // matched detail endpoint supersedes the list totals with its fresher ones.
  // dev.49: a null residual where known contributions exceed the measured
  // reading is arithmetic, not missing data; disclose why per reader row.
  // Each note is bound to its reader so a multi-reader table never mislabels.
  const residualNotes = [];
  const rows = readers.map((reader) => {
    const t = (detailHit && one ? detailHit : totals[reader]) || {};
    const residual = watts(t.residual_w);
    const note = negativeResidualNote(t);
    if (note) residualNotes.push({ reader, note });
    const tds = [
      el('td', { class: 'num' }, watts(t.measured_w)),
      el('td', { class: 'num' }, watts(t.known_contrib_w)),
      el('td', { class: 'num' }, residual),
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
  const contributions = detailHit && Array.isArray(detailHit.known_contributions)
    ? detailHit.known_contributions.filter((c) => c && typeof c === 'object') : [];
  const body = el('div', {}, [
    one
      ? el('div', { class: 'matrix-drill-title' }, [
          el('span', { class: 'matrix-drill-title-main' }, `Reader · ${selected.label}`),
          selected.isRaw
            ? null
            : el('span', { class: 'matrix-drill-title-raw', hidden: !rawOn }, selected.raw),
        ])
      : null,
    detailHit
      ? _stampNote(detailHit, data)
      : (data.generated_at ? _stampNote({
        generated_at: data.generated_at,
        versions: (data.versions && typeof data.versions === 'object') ? data.versions : {},
      }, data) : null),
    el('p', { class: 'stat-hint' },
      'A reader column shows its own measured total, known contributions and unexplained residual. Columns are never summed. These are reader-level measurements, not per-device estimates.'),
    one && _readerHasNestedChildResidual(data, readerId)
      ? el('p', { class: 'stat-hint matrix-reader-nested-note' },
          'The residual of nested child readers is included in this reader’s total.')
      : null,
    table,
    residualNotes.length
      ? el('div', { class: 'matrix-reader-residual-notes' }, residualNotes.map(({ reader, note }) =>
          el('p', { class: 'stat-hint matrix-reader-negative-residual-note' },
            one || residualNotes.length === 1
              ? note
              : [readerCell(reader), ': ', note])))
      : null,
    contributions.length
      ? el('div', { class: 'matrix-reader-contributions' }, [
          el('div', { class: 'stat-label' }, 'Known contributions'),
          ...contributions.map((c) => {
            const row = _oneLabel('device', c.row_id, maps);
            return el('p', { class: 'stat-hint matrix-reader-contribution' }, [
              el('span', { class: 'matrix-reader-contribution-row' }, row.isRaw ? '—' : row.label),
              ' · ',
              c.estimated_power_w === null || c.estimated_power_w === undefined
                ? '—' : watts(c.estimated_power_w),
              c.measurement_status ? ` · ${label(c.measurement_status)}` : '',
              // dev.55 Chloe residual: say when the stored contribution was
              // last observed when the engine supplies its own stamp.
              c.updated_at && !Number.isNaN(Date.parse(String(c.updated_at)))
                ? ` · from ${String(c.updated_at).slice(0, 10)}` : '',
            ]);
          }),
        ])
      : null,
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

// row_id -> kind (e.g. device, reader_residual, summary) from payload.rows.
function _rowKinds(payload) {
  const out = new Map();
  const walk = (nodes) => {
    (Array.isArray(nodes) ? nodes : []).forEach((node) => {
      if (node && node.row_id && node.kind) out.set(String(node.row_id), String(node.kind));
      if (node && Array.isArray(node.children)) walk(node.children);
    });
  };
  walk(payload && payload.rows);
  return out;
}

function matrixRowDrill(payload, rowId, detail = null, devices = null, endpoints = null) {
  const data = payload || {};
  const one = rowId !== undefined && rowId !== null && String(rowId) !== '';
  const detailHit = one ? _detailFor(detail, 'row_id', rowId) : null;
  const detailCells = detailHit && Array.isArray(detailHit.cells) ? detailHit.cells : null;
  const cells = detailCells || (Array.isArray(data.cells) ? data.cells : []);
  const maps = _drillLabels(data);
  const rowLabels = _rowLabels(data);
  const rowKinds = _rowKinds(data);
  if (detailHit && detailHit.label && one) rowLabels.set(String(rowId), String(detailHit.label));
  const rowName = (id) => {
    const raw = String(id);
    // dev.67 P4: a reader_residual row id is the raw reader id and the engine
    // label is "<raw id> residual".  When that reader has a declared label,
    // lead with "<label> residual" so the title reads like every other row;
    // the raw id stays the quiet secondary line (visible only with Raw IDs).
    // Device rows and the grid are untouched.
    if (rowKinds.get(raw) === 'reader_residual') {
      const reader = _oneLabel('reader', raw, maps);
      if (!reader.isRaw && reader.label !== raw) return `${reader.label} residual`;
    }
    if (rowLabels.has(raw)) return rowLabels.get(raw);
    const info = _oneLabel('device', raw, maps);
    return info.label;
  };
  const rawOn = _rawIdsOn();
  const readerText = (readerId) => {
    const info = _oneLabel('reader', readerId, maps);
    const node = info.isRaw
      ? info.raw
      : el('span', { title: rawOn ? info.raw : undefined }, [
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
  const body = el('div', {}, [
    detailHit ? _stampNote(detailHit) : null,
    el('p', { class: 'stat-hint' },
      'A row shows its observed readers and mapping history. A group row represents its members; it does not identify them individually. Each reader line is a reader-level measurement; the device-level estimate for this row is published separately on its device page.'),
  ]);
  // dev.52 item 7: a row drill line describes the mapping cell, not the
  // device-level identifiability: say "mapping provisional" and "cell
  // unmeasured" separately so it never reads as "Provisional — non-identifiable"
  // beside a row that has an identifiable estimate.  A directly measured cell
  // keeps its existing wording.
  const cellLineText = (c) => {
    const view = cellView(c);
    const mappingStatus = String(view.mappingStatus || '').toLowerCase();
    const obs = String(view.observability || '').toLowerCase();
    const hasNumber = view.value && view.value !== '—';
    const base = String(view.text || '').replace(/\s+—\s+non-identifiable$/, '');
    if (view.category === 'directly_measured') return view.text;
    if (mappingStatus === 'provisional' || obs === 'unknown') {
      const parts = [];
      if (mappingStatus === 'provisional') parts.push('mapping provisional');
      if (hasNumber) {
        parts.push(`${view.value}${/confirmed|estimated/i.test(base) ? '' : ' estimated'}`);
      } else {
        parts.push('cell unmeasured');
      }
      return parts.join(', ');
    }
    if (!hasNumber && view.category !== 'group_only') {
      const prefix = mappingStatus ? `mapping ${mappingStatus}, ` : '';
      return `${prefix}cell unmeasured`;
    }
    return view.text;
  };
  const rowLine = (rcells, rowKey = null) => {
    const line = el('div', { class: 'stat-hint' }, rcells.flatMap((c, i) => [
      i ? ', ' : null,
      readerText(c.reader_id).node,
      `: ${cellLineText(c)}`,
    ].filter((x) => x !== null)));
    const key = rowKey || (rcells[0] && rcells[0].row_id) || null;
    const cellOff = rcells.some((c) => c && c.off_tree === true);
    const caveat = _offTreeCaveat(cellOff ? { off_tree: true, row_id: key } : { row_id: key },
      payload, devices, key, endpoints);
    // dev.72 item 479: a row carrying a not-fresh numeric stored estimate
    // says so once, before its reader lines; fresh/measured/off-tree rows are
    // unchanged.
    const staleCell = rcells.find((c) => c && c.off_tree !== true && isStaleStoredEstimate(c));
    const staleCaveat = staleCell
      ? el('p', { class: 'stat-hint stored-estimate-caveat matrix-row-stale-caveat' },
          storedEstimateCaveat(staleCell))
      : null;
    const head = [caveat, staleCaveat].filter(Boolean);
    if (!head.length) return [line];
    return [...head, line];
  };
  if (one) {
    const id = String(rowId);
    const rcells = byRow.get(id) || [];
    const label = rowName(id);
    body.append(el('div', { class: 'matrix-drill-title', title: rawOn && label !== id ? id : undefined }, [
      el('span', { class: 'matrix-drill-title-main' }, label),
      label !== id ? el('span', { class: 'matrix-drill-title-raw', hidden: !rawOn }, id) : null,
    ]));
    if (!rcells.length) {
      // dev.67: an unplaced (or off_tree) device row with no published cells
      // keeps the off-tree caveat before the honest empty line, just like a
      // row that has neutralised cells.  Placed rows, reader_residual rows
      // and the summary row get no caveat.
      const emptyCaveat = _offTreeCaveat({ row_id: id }, payload, devices, id, endpoints);
      if (emptyCaveat) body.append(emptyCaveat);
      body.append(el('p', { class: 'stat-hint' }, 'No cells published for this row.'));
    } else {
      body.append(...rowLine(rcells, id));
    }
    const observed = detailHit && Array.isArray(detailHit.observed_readers)
      ? detailHit.observed_readers.filter((r) => r !== null && r !== undefined && String(r) !== '')
      : [];
    const seen = new Set(rcells.map((c) => String(c.reader_id)));
    const extra = observed.filter((r) => !seen.has(String(r)));
    if (extra.length) {
      body.append(el('p', { class: 'stat-hint matrix-row-observed-readers' }, [
        'Observed readers: ',
        ...extra.flatMap((r, i) => [i ? ', ' : null, readerText(r).node]),
      ].filter((x) => x !== null)));
    }
  } else {
    [...byRow.entries()].sort((a, b) => a[0].localeCompare(b[0])).forEach(([rid, rcells]) => {
      body.append(el('div', { class: 'matrix-row-drill-item' }, [
        el('div', { class: 'matrix-drill-title', title: rawOn && rowName(rid) !== rid ? rid : undefined }, [
          el('span', { class: 'matrix-drill-title-main' }, rowName(rid)),
          rowName(rid) !== rid ? el('span', { class: 'matrix-drill-title-raw', hidden: !rawOn }, rid) : null,
        ]),
        ...rowLine(rcells, rid),
      ]));
    });
  }
  return _drillShell('Row drill-down', body);
}

// Append a cell drill drawer to the DOM root.  Kept as a function (not a card
// in the grid) so clicking a cell opens it on demand without a full re-render.
function matrixDrillDrawer(kind, context) {
  if (kind === 'cell') return matrixCellDrill(context.cell, context.payload, context);
  if (kind === 'reader') return matrixReaderDrill(context.payload, context.readerId, context.detail || null);
  if (kind === 'row') return matrixRowDrill(context.payload, context.rowId, context.detail || null, context.devices || null, context.endpoints || null);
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
