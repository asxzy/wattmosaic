/* ==========================================================================
   WattMosaic Engine panel — matrix-model.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.

   This module is the pure, node-testable contract between the v3 MatrixPayload
   (K05) and the DOM renderers.  It never fetches and never touches the DOM:
   ``headerRows``, ``rowTree``, ``cellView`` and ``applyFilters`` can be imported
   directly under node with a DOM shim (tests/unit/panel_harness.py).
   ========================================================================== */

import { badge, el, label, percent, state, watts } from './core.js';

/* --- Matrix diagnostic view (TASK-UI-MATRIX-DIAGNOSTIC) ----------------- *
 * A read-only view that explains HOW a result was produced.  It reads only
 * payloads the panel already fetches: /mapping for the cell matrix,
 * /devices and /snapshot for the source ledger and identifiability ranges, and
 * /status for version context.  Nothing is invented: an absent field reads
 * "—", and a NON_IDENTIFIABLE device shows a group range, never a per-device
 * watt.  These renderers are pure so the DOM harness can execute them.
 * ---------------------------------------------------------------------- */

// A ConfidenceVector has no blended score by design (it even refuses
// __float__).  Show only the dimensions the engine actually assessed, each as
// its own labelled percentage, plus the derivation method — never collapse
// them into one invented number.
function matrixConfidence(confidence) {
  if (!confidence || typeof confidence !== 'object') return '—';
  const dims = [
    ['measurement_quality', 'Measurement'],
    ['event_association', 'Events'],
    ['model_fit', 'Model fit'],
    ['topology_consistency', 'Topology'],
    ['identifiability', 'Identifiability'],
    ['sample_coverage', 'Coverage'],
    ['freshness', 'Freshness'],
    ['power', 'Power'],
    ['ct_association', 'CT assoc.'],
    ['circuit_classification', 'Circuit'],
    ['residual', 'Residual'],
  ].filter(([key]) => confidence[key] !== null && confidence[key] !== undefined);
  if (!dims.length) return confidence.method ? String(confidence.method) : '—';
  return el('span', { class: 'matrix-confidence' }, [
    ...dims.map(([key, name]) =>
      el('span', { class: 'chip' }, `${name} ${percent(confidence[key], 0)}`)),
    confidence.method ? el('span', { class: 'stat-hint' }, String(confidence.method)) : null,
  ]);
}

// dev.49: a reader whose known contributions exceed its measured reading has
// no residual (negative residual is refused, not clamped).  Return the plain
// disclosure sentence for that arithmetic, or null otherwise.
function negativeResidualNote(row) {
  const t = row || {};
  const measured = t.measured_w;
  const known = t.known_contrib_w;
  const residual = t.residual_w;
  if (measured === null || measured === undefined || measured === ''
      || known === null || known === undefined || known === '') return null;
  if (residual !== null && residual !== undefined && residual !== '') return null;
  const m = Number(measured);
  const k = Number(known);
  if (!Number.isFinite(m) || !Number.isFinite(k) || k <= m) return null;
  // dev.53 P4 + dev.54 F4: when every known contribution is an estimated (not
  // measured) value, say so: the stored estimate is what exceeds the measured
  // reading.  /matrix reader_totals now carries the same additive
  // known_contributions list and known_contributions_estimated bool as the
  // reader drill detail; prefer them when present, fall back to the generic
  // wording when absent (older payloads).
  const contribs = Array.isArray(t.known_contributions) ? t.known_contributions : [];
  const estimatedOnly = (contribs.length > 0 && contribs.every((c) =>
    c && typeof c === 'object' && String(c.measurement_status || '').toLowerCase() === 'estimated'))
    || (t.known_contributions_estimated === true && !contribs.some((c) =>
      c && typeof c === 'object' && String(c.measurement_status || '').toLowerCase() !== 'estimated'));
  const stamp = contribs.map((c) => c && (c.updated_at || c.created_at))
    .filter(Boolean).sort().pop() || null;
  const stamped = stamp && !Number.isNaN(Date.parse(String(stamp)))
    ? ` (from ${String(stamp).slice(0, 10)})` : '';
  if (estimatedOnly) {
    return `Estimated contribution ${watts(k)}${stamped} exceeds the measured reading ${watts(m)} by ${watts(k - m)} — residual not reported`;
  }
  // dev.58: measured contributions get the same dated, arithmetic-open wording
  // as estimated ones; only an entirely undated/absent payload stays generic.
  if (contribs.length > 0 && stamped && t.known_contributions_estimated !== true) {
    return `Measured contribution ${watts(k)}${stamped} exceeds the measured reading ${watts(m)} by ${watts(k - m)} — residual not reported`;
  }
  return `Known contributions exceed the measured reading by ${watts(k - m)} — residual not reported`;
}

// dev.49: the current cell mapping can overlay the latest read-time estimate,
// while mapping_history keeps the persisted rows.  True when the mapping block
// differs from the newest history row's mapping.
function mappingBlocksDiffer(current, previous) {
  const a = current && typeof current === 'object' ? current : {};
  const b = previous && typeof previous === 'object' ? previous : {};
  const norm = (v) => (v === null || v === undefined ? '' : String(v));
  return ['mapping_status', 'observability', 'relation_type', 'valid_from', 'valid_until']
    .some((key) => norm(a[key]) !== norm(b[key]));
}

// A ledger entry is {source, reason}, both published verbatim by the engine.
function matrixLedgerList(entries, tone) {
  const list = Array.isArray(entries) ? entries : [];
  if (!list.length) {
    return el('p', { class: 'stat-hint' }, 'None recorded for this cycle.');
  }
  return el('div', { class: 'matrix-ledger' },
    list.map((entry) => el('div', { class: 'matrix-ledger-row' }, [
      badge(label(String((entry && entry.source) || 'unknown')), tone),
      el('span', { class: 'matrix-ledger-reason' },
        String((entry && entry.reason) || '—')),
    ]))
  );
}

/* --- Matrix debug helpers (legacy /mapping payload) -------------------- *
 * Pure functions over data the legacy panel fetches.  They never invent a
 * value; kept for the diagnostic cards and for the existing panel tests.
 * ---------------------------------------------------------------------- */

// Flatten /topology/tree into the lookups the legacy matrix needs.
function matrixContext(mapping, topology) {
  const data = mapping || {};
  const deviceNames = (data.device_names && typeof data.device_names === 'object')
    ? data.device_names : {};
  const deviceLabel = Object.create(null);
  const readerPath = Object.create(null);
  const panelLabels = Object.create(null);
  const ancestors = [];

  const walk = (node) => {
    if (!node || typeof node !== 'object') return;
    const kind = String(node.kind || '');
    const name = node.label ? String(node.label) : null;
    if (kind === 'panel') {
      ancestors.length = 0;
      ancestors.push({ panel: name, circuit: null, group: null });
      if (name && node.id) panelLabels[String(node.id)] = name;
    } else if (kind === 'group') {
      if (ancestors.length) ancestors[0].group = name;
    } else if (kind === 'circuit') {
      const ctx = ancestors.length ? { ...ancestors[0] } : { panel: null, group: null };
      ctx.circuit = name;
      if (node.ct_id) readerPath[String(node.ct_id)] = ctx;
      ancestors.push(ctx);
    } else if (kind === 'device') {
      const id = node.device_id || (String(node.id || '').startsWith('device:')
        ? String(node.id).slice('device:'.length) : null);
      if (id && name) deviceLabel[String(id)] = name;
    }
    (Array.isArray(node.children) ? node.children : []).forEach(walk);
    if (kind === 'circuit') ancestors.pop();
  };
  (topology && Array.isArray(topology.roots) ? topology.roots : []).forEach(walk);

  Object.keys(deviceNames).forEach((id) => {
    deviceLabel[id] = String(deviceNames[id]);
  });

  return { deviceLabel, readerPath, panelLabels, deviceNames };
}

function matrixSignature(mapping) {
  const d = mapping || {};
  const cells = Array.isArray(d.cells) ? d.cells : [];
  const cellSig = cells.map((c) => [
    c && c.device_id, c && c.reader_id, c && c.status, c && c.observability,
    c && c.relation_type, c && c.estimated_contribution_w, c && c.min_contribution_w,
    c && c.max_contribution_w, c && c.model_version,
  ].join('~')).join('|');
  return [
    d.reader_configuration_version, d.topology_version,
    (d.devices || []).join(','), (d.readers || []).join(','), cellSig,
  ].join('::');
}

function matrixObserveChange(mapping) {
  const dbg = state.matrix;
  const sig = matrixSignature(mapping);
  if (sig !== dbg.lastSignature) {
    const now = Date.now();
    const count = Array.isArray(mapping && mapping.cells) ? mapping.cells.length : 0;
    dbg.changeCount += 1;
    dbg.lastSignature = sig;
    dbg.lastChangedAt = now;
    dbg.trace.unshift({
      at: now,
      summary: dbg.changeCount === 1 ? 'first observation' : `${count} cell(s)`,
    });
    if (dbg.trace.length > 20) dbg.trace.length = 20;
  }
  return dbg.trace;
}

/* ====================================================================== *
 *  U1 — v3 MatrixPayload model (pure, node-testable).
 * ====================================================================== */

const LEVELS = ['L0', 'L1', 'L2', 'L3', 'L4'];

// The eight HB §19.3 visual categories.  Each has DISTINCT text and glyph so
// no category relies on colour alone (HB §19.3 / DEC-29).
const CATEGORIES = [
  { category: 'directly_measured', text: 'Directly measured', glyph: '●', tone: 'ok' },
  { category: 'confirmed_inferred', text: 'Confirmed inferred', glyph: '◆', tone: 'ok' },
  { category: 'provisional', text: 'Provisional', glyph: '◇', tone: 'warn' },
  { category: 'group_only', text: 'Group-only (non-identifiable)', glyph: '⊞', tone: 'warn' },
  { category: 'unknown', text: 'Unknown', glyph: '?', tone: 'mute' },
  { category: 'not_observable', text: 'Not observable', glyph: '∅', tone: 'mute' },
  { category: 'conflicted', text: 'Conflicted', glyph: '!', tone: 'bad' },
  { category: 'retired', text: 'Retired', glyph: '×', tone: 'mute' },
];
const CATEGORY_BY_ID = Object.fromEntries(CATEGORIES.map((c) => [c.category, c]));

function levelIndex(level) {
  const i = LEVELS.indexOf(String(level || '').toUpperCase());
  return i < 0 ? 0 : i;
}

// Number of reader leaves below a column node.  A reader leaf is a node with a
// reader_id or kind "reader", or any node without children.
function countLeaves(node) {
  if (!node || typeof node !== 'object') return 0;
  const children = Array.isArray(node.children) ? node.children : [];
  if (node.reader_id || node.kind === 'reader' || children.length === 0) return 1;
  return children.reduce((sum, child) => sum + countLeaves(child), 0);
}

// Flatten the reader leaves of a column tree in display order.
function leafReaders(columns) {
  const out = [];
  const walk = (node, path) => {
    if (!node || typeof node !== 'object') return;
    const nextPath = [...path, node];
    const children = Array.isArray(node.children) ? node.children : [];
    if (node.reader_id || node.kind === 'reader' || children.length === 0) {
      out.push({
        nodeId: String(node.node_id || ''),
        readerId: node.reader_id ? String(node.reader_id) : null,
        reader_id: node.reader_id ? String(node.reader_id) : null,
        label: String(node.label || node.reader_id || node.node_id || ''),
        level: String(node.level || 'L4'),
        path: nextPath,
        annotations: Array.isArray(node.annotations) ? node.annotations : [],
      });
      return;
    }
    children.forEach((child) => walk(child, nextPath));
  };
  (Array.isArray(columns) ? columns : []).forEach((root) => walk(root, []));
  return out;
}

// Build the L0–L4 header rows from a column tree.  Each row has one cell per
// node at that level (plus spanning placeholders where a branch skips a
// level), so Σ colSpan for every row equals the number of reader leaves.
// Cells carry parentId to express nesting and annotations from secondary
// edges — which never become extra leaves.
function headerRows(columns) {
  const rows = LEVELS.map((level) => ({ level, cells: [] }));
  const roots = Array.isArray(columns) ? columns : [];

  const makeCell = (node, parentId, targetIdx, synthetic) => {
    const idx = levelIndex(node.level);
    return {
      nodeId: synthetic ? `${node.node_id || 'col'}@${LEVELS[targetIdx]}` : String(node.node_id || ''),
      level: LEVELS[targetIdx],
      label: String(node.label || node.reader_id || node.node_id || ''),
      kind: synthetic ? 'span' : String(node.kind || ''),
      readerId: node.reader_id ? String(node.reader_id) : null,
      colSpan: countLeaves(node),
      parentId: parentId === undefined ? null : parentId,
      annotations: synthetic || !Array.isArray(node.annotations) ? [] : node.annotations,
      synthetic: Boolean(synthetic),
    };
  };

  const collect = (node, targetIdx, out, parentId) => {
    if (!node || typeof node !== 'object') return;
    const idx = levelIndex(node.level);
    if (idx === targetIdx) {
      out.push(makeCell(node, parentId, targetIdx, false));
      return;
    }
    if (idx > targetIdx) {
      // A branch skipped this level: emit a spanning placeholder so the row
      // still sums to the leaf count, pointing at the nearest upper ancestor.
      out.push(makeCell(node, parentId, targetIdx, true));
      return;
    }
    const children = Array.isArray(node.children) ? node.children : [];
    children.forEach((child) => collect(child, targetIdx, out, String(node.node_id || '')));
  };

  rows.forEach((row, idx) => {
    roots.forEach((root) => collect(root, idx, row.cells, null));
  });
  return rows;
}

// Normalise the v3 row tree.  GROUP rows expose their member row ids from
// their children; every node records its declared derived flag (SUMMARY rows).
function rowTree(rows) {
  const build = (node) => {
    if (!node || typeof node !== 'object') return null;
    const children = (Array.isArray(node.children) ? node.children : [])
      .map(build).filter(Boolean);
    const out = {
      nodeId: String(node.node_id || ''),
      kind: String(node.kind || 'device'),
      label: String(node.label || node.row_id || node.node_id || ''),
      rowId: node.row_id ? String(node.row_id) : null,
      // SUMMARY rows are derived by definition (K05 validator): a hand-built
      // fixture that omits the flag still renders as a derived row.
      derived: Boolean(node.derived) || String(node.kind || '').toLowerCase() === 'summary',
      children,
    };
    if (out.kind === 'group') {
      out.memberRowIds = children
        .filter((c) => c.rowId && c.kind !== 'group')
        .map((c) => c.rowId);
    }
    return out;
  };
  return (Array.isArray(rows) ? rows : []).map(build).filter(Boolean);
}

// Depth-first flatten of a row tree with depth and group membership.
function flattenRows(tree) {
  const out = [];
  const walk = (node, depth) => {
    if (!node) return;
    out.push({
      nodeId: node.nodeId,
      kind: node.kind,
      label: node.label,
      rowId: node.rowId,
      derived: Boolean(node.derived),
      depth,
      memberRowIds: Array.isArray(node.memberRowIds) ? node.memberRowIds.slice() : [],
    });
    (Array.isArray(node.children) ? node.children : []).forEach((c) => walk(c, depth + 1));
  };
  (Array.isArray(tree) ? tree : []).forEach((root) => walk(root, 0));
  return out;
}

function _isAbsent(value) {
  return value === null || value === undefined;
}

// A simple relative-age label for a timestamp.  No value is fabricated: an
// absent or invalid timestamp reads "—".
function _age(iso) {
  if (!iso) return '—';
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return '—';
  const seconds = Math.max(0, (Date.now() - then.getTime()) / 1000);
  if (seconds < 60) return `${Math.round(seconds)}s ago`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)}h ago`;
  return `${Math.round(seconds / 86400)}d ago`;
}

function _confidenceGlyph(confidence) {
  if (!confidence || typeof confidence !== 'object') return '—';
  const n = Object.keys(confidence).filter(
    (k) => !_isAbsent(confidence[k]) && typeof confidence[k] === 'number'
  ).length;
  // How many confidence dimensions were assessed — never a blended score.
  // Bars, so the meter cannot be mistaken for a category glyph (◇ provisional).
  if (n >= 5) return '▰▰▰';
  if (n >= 3) return '▰▰▱';
  if (n >= 1) return '▰▱▱';
  return '—';
}

// Item 190: a device/component cell whose row is not placed on the active
// topology is neutralised at read time (the same shape the engine serves).
// Pure and non-mutating: the input payload is never changed.
function _offTreeCell(cell) {
  const c = cell || {};
  const mapping = c.mapping && typeof c.mapping === 'object' ? c.mapping : {};
  const power = c.power && typeof c.power === 'object' ? c.power : {};
  return {
    ...c,
    mapping: { ...mapping, mapping_status: 'unknown', observability: 'unknown' },
    power: { ...power, measurement_status: 'unknown', estimated_power_w: null, bounds: null },
    visual: 'unknown',
    identifiability: 'insufficient_evidence',
    off_tree: true,
  };
}

function neutraliseOffTreeCell(cell, placed) {
  if (!cell || typeof cell !== 'object') return cell;
  if (!placed || typeof placed.has !== 'function' || !placed.size) return cell;
  const kind = String(cell.row_kind || '');
  if (kind !== 'device' && kind !== 'component') return cell;
  return placed.has(String(cell.row_id || '')) ? cell : _offTreeCell(cell);
}

function neutraliseOffTreeCells(payload, placed) {
  if (!payload || typeof payload !== 'object' || !Array.isArray(payload.cells)) return payload;
  if (!placed || typeof placed.has !== 'function' || !placed.size) return payload;
  return {
    ...payload,
    cells: payload.cells.map((cell) => neutraliseOffTreeCell(cell, placed)),
  };
}

// cellView(cell) -> {category, text, glyph, value, interval, confidence, age}.
// The M1 ``visual`` field is the deterministic category; a fallback derives it
// from mapping status/observability for hand-built or legacy cells.  The text
// and glyph are taken from CATEGORIES, so all eight categories are distinct
// without relying on colour (HB §19.3).
function cellView(cell) {
  const c = cell || {};
  const power = c.power || {};
  const mapping = c.mapping || {};
  const timestamps = c.timestamps || {};
  const bounds = power.bounds || {};
  const offTree = c.off_tree === true;
  const status = offTree ? 'unknown' : String(mapping.mapping_status || '').toLowerCase();
  const obs = offTree ? 'unknown' : String(mapping.observability || '').toLowerCase();
  const measureStatus = String(power.measurement_status || '').toLowerCase();
  const estimateAbsent = _isAbsent(power.estimated_power_w);
  let category = String(c.visual || '').toLowerCase();
  // dev.37 (item 186): a neutralised cell (no current estimate, measurement
  // status unknown) keeps its stored ``visual`` for audit, but the panel must
  // not present a stored measured / confirmed-inferred category or glyph as
  // current.  Any other category (group_only, provisional, retired, conflicted,
  // not_observable) is an honest lifecycle state on its own.
  const staleMeasuredVisual = (category === 'directly_measured' || category === 'confirmed_inferred')
    && (measureStatus === 'unknown' || estimateAbsent);
  if (offTree) {
    // Item 190: an off-tree row is never confirmed / measured / estimated.
    category = 'unknown';
  } else if (!CATEGORY_BY_ID[category] || staleMeasuredVisual) {
    if (obs === 'not_observable') category = 'not_observable';
    else if (status === 'retired') category = 'retired';
    else if (status === 'conflicted') category = 'conflicted';
    else if (status === 'provisional') category = 'provisional';
    else if (status === 'unknown' || obs === 'unknown') category = 'unknown';
    else if (String(c.identifiability || '').toLowerCase() === 'non_identifiable'
             || c.group_id) category = 'group_only';
    else if (staleMeasuredVisual) category = 'unknown';
    else if (measureStatus === 'measured' && !estimateAbsent) category = 'directly_measured';
    else if (status === 'confirmed' && !estimateAbsent) category = 'confirmed_inferred';
    else category = 'unknown';
  }
  const meta = CATEGORY_BY_ID[category] || CATEGORY_BY_ID.unknown;
  const nonIdentifiable = !offTree
    && (category === 'group_only'
      || String(c.identifiability || '').toLowerCase() === 'non_identifiable'
      || (obs === 'unknown' && _isAbsent(power.estimated_power_w)));

  const estimate = power.estimated_power_w;
  // An UNKNOWN / NOT_OBSERVABLE cell never publishes a number, even if a
  // legacy 0 W placeholder leaks through (HB §18: absent is None, never 0).
  const noNumber = category === 'unknown' || category === 'not_observable'
    || nonIdentifiable || _isAbsent(estimate);
  const value = noNumber ? '—' : watts(estimate);
  const low = bounds.lower_w !== undefined ? bounds.lower_w : bounds.low;
  const high = bounds.upper_w !== undefined ? bounds.upper_w : bounds.high;
  const interval = _interval(low, high);

  let text = meta.text;
  if (nonIdentifiable && category !== 'group_only') {
    text = `${meta.text} — non-identifiable`;
  }
  const events = c.event_association || {};
  const matched = Number(events.matched_event_count);
  return {
    category,
    text,
    glyph: meta.glyph,
    tone: meta.tone,
    value,
    interval,
    confidence: _confidenceGlyph(c.confidence),
    age: _age(timestamps.updated_at || timestamps.last_observed_at),
    // HB §19.3: a cell also communicates its mapping status and observability,
    // which stay meaningful when there is no current number to show.
    mappingStatus: status || null,
    observability: obs || null,
    relation: mapping.relation_type ? String(mapping.relation_type).toLowerCase() : null,
    matchedEvents: Number.isFinite(matched) && matched > 0 ? matched : 0,
  };
}

// The matrix header's declared versions (``versions`` on the v3 payload).
function matrixVersions(payload) {
  const data = payload || {};
  const versions = data.versions && typeof data.versions === 'object' ? data.versions : {};
  const topo = versions.topology_version_id || data.topology_version_id || data.topology_version || null;
  const map = versions.mapping_version_id || data.mapping_version_id || null;
  return {
    topo: topo === null || topo === undefined ? null : String(topo),
    map: map === null || map === undefined ? null : String(map),
  };
}

// A cell's published provenance vs the matrix header it is rendered under.
// Cells are computed read-time and can lag a newly promoted topology or
// mapping version; the panel reports that skew rather than hiding it.
function cellProvenanceSkew(cell, payload) {
  const prov = (cell && cell.provenance) || {};
  const versions = matrixVersions(payload);
  const cellTopo = prov.topology_version_id ? String(prov.topology_version_id) : null;
  const cellMap = prov.mapping_version_id ? String(prov.mapping_version_id) : null;
  const topoOlder = Boolean(cellTopo && versions.topo && cellTopo !== versions.topo);
  const mapOlder = Boolean(cellMap && versions.map && cellMap !== versions.map);
  return {
    skewed: topoOlder || mapOlder,
    topoOlder,
    mapOlder,
    cellTopo,
    cellMap,
    topo: versions.topo,
    map: versions.map,
  };
}

// Summarise how many published cells lag the matrix header's versions.
// Returns null when the payload declares no versions or no cell is skewed.
function provenanceSkewSummary(payload) {
  const data = payload || {};
  const cells = Array.isArray(data.cells) ? data.cells : [];
  const versions = matrixVersions(data);
  if (!cells.length || (!versions.topo && !versions.map)) return null;
  const cellTopos = new Set();
  const cellMaps = new Set();
  let count = 0;
  cells.forEach((cell) => {
    const skew = cellProvenanceSkew(cell, data);
    if (!skew.skewed) return;
    count += 1;
    if (skew.topoOlder && skew.cellTopo) cellTopos.add(skew.cellTopo);
    if (skew.mapOlder && skew.cellMap) cellMaps.add(skew.cellMap);
  });
  if (!count) return null;
  const sorted = (set) => [...set].sort();
  return {
    count,
    total: cells.length,
    cellTopos: sorted(cellTopos),
    cellMaps: sorted(cellMaps),
    topo: versions.topo,
    map: versions.map,
  };
}

// A readable interval.  The bare non-negativity bound [0, —] says nothing a
// person does not already know, so it is not shown; one-sided bounds read
// "≥ x" / "≤ y" instead of a dangling dash.  No value is invented.
function _interval(low, high) {
  const lo = _isAbsent(low) ? null : Number(low);
  const hi = _isAbsent(high) ? null : Number(high);
  if (lo === null && hi === null) return null;
  if (hi === null) return lo > 0 ? `≥ ${watts(lo)}` : null;
  if (lo === null) return `≤ ${watts(hi)}`;
  // A degenerate interval is just the point again; it adds nothing.
  if (watts(lo) === watts(hi)) return null;
  return `${watts(lo)} – ${watts(hi)}`;
}

// Short human text for a mapping status / observability pair, e.g.
// "Confirmed · direct".  Absent parts are skipped, never guessed.
function mappingSummary(view) {
  const v = view || {};
  const parts = [];
  if (v.mappingStatus && v.mappingStatus !== 'unknown') {
    parts.push(v.mappingStatus.charAt(0).toUpperCase() + v.mappingStatus.slice(1));
  }
  if (v.observability && v.observability !== 'unknown') {
    parts.push(v.observability.replace(/_/g, ' '));
  }
  return parts.join(' · ');
}

function _leavesForLabel(columns, kind, needle) {
  const wanted = String(needle || '').toLowerCase();
  return leafReaders(columns)
    .filter((leaf) => leaf.path.some((node) =>
      String(node.kind || '').toLowerCase() === kind &&
      String(node.label || '').toLowerCase().includes(wanted)))
    .map((leaf) => leaf.readerId)
    .filter(Boolean);
}

function _rowIdsForRoom(rows, needle) {
  const wanted = String(needle || '').toLowerCase();
  const ids = new Set();
  const walk = (node) => {
    if (!node || typeof node !== 'object') return;
    if (String(node.kind || '').toLowerCase() === 'room' &&
        String(node.label || '').toLowerCase().includes(wanted)) {
      (function collect(n) {
        if (!n || typeof n !== 'object') return;
        if (n.row_id) ids.add(String(n.row_id));
        (Array.isArray(n.children) ? n.children : []).forEach(collect);
      })(node);
      return;
    }
    (Array.isArray(node.children) ? node.children : []).forEach(walk);
  };
  (Array.isArray(rows) ? rows : []).forEach(walk);
  return ids;
}

// Prune a column tree to the given reader ids, preserving ancestors.
function _pruneColumns(columns, readerIds) {
  const allowed = new Set(readerIds);
  const prune = (node) => {
    if (!node || typeof node !== 'object') return null;
    if (node.reader_id || node.kind === 'reader') {
      return allowed.has(String(node.reader_id)) ? { ...node, children: [] } : null;
    }
    const children = (Array.isArray(node.children) ? node.children : [])
      .map(prune).filter(Boolean);
    return children.length ? { ...node, children } : null;
  };
  return (Array.isArray(columns) ? columns : []).map(prune).filter(Boolean);
}

// Structured filters over a v3 MatrixPayload.  Supported keys: reader, status,
// category, identifiability, unknownOnly, panel, subpanel, circuit, room, type
// (row_kind), confidence (minimum) and activeStandby (operating_state).
// Filters combine with AND.  An empty filter object returns the full payload.
function applyFilters(payload, filters) {
  const data = payload || {};
  const f = filters || {};
  const columns = Array.isArray(data.columns) ? data.columns : [];
  const rows = Array.isArray(data.rows) ? data.rows : [];
  // Item 190: an off-tree row (marked off_tree, or neutralised by the engine
  // with unknown status / no estimate) never counts as confirmed / measured /
  // estimated in a status or category filter.  Non-load rows are untouched.
  const cells = (Array.isArray(data.cells) ? data.cells : []).map((cell) => {
    const c = cell || {};
    if (c.off_tree === true) {
      return {
        ...c,
        mapping: { ...(c.mapping || {}), mapping_status: 'unknown', observability: 'unknown' },
        power: { ...(c.power || {}), measurement_status: 'unknown', estimated_power_w: null, bounds: null },
        visual: 'unknown',
        identifiability: 'insufficient_evidence',
      };
    }
    return c;
  });

  const readerSet = new Set();
  const restrictReaders = (ids) => ids.forEach((id) => readerSet.add(id));
  if (f.reader) restrictReaders([String(f.reader)]);
  if (f.panel) {
    restrictReaders(_leavesForLabel(columns, 'panel', f.panel));
    // "Unassigned measurements" is an L1 container of kind "unassigned".
    restrictReaders(_leavesForLabel(columns, 'unassigned', f.panel));
  }
  if (f.subpanel) restrictReaders(_leavesForLabel(columns, 'subpanel', f.subpanel));
  if (f.circuit) restrictReaders(_leavesForLabel(columns, 'circuit', f.circuit));
  // When any column-level filter was given, only its readers survive.
  const hasColumnFilter = Boolean(f.reader || f.panel || f.subpanel || f.circuit);

  const roomIds = f.room ? _rowIdsForRoom(rows, f.room) : null;

  const filteredCells = cells.filter((cell) => {
    const c = cell || {};
    if (hasColumnFilter && !readerSet.has(String(c.reader_id))) return false;
    if (f.status && String((c.mapping || {}).mapping_status || '') !== String(f.status)) return false;
    if (f.category && cellView(c).category !== String(f.category)) return false;
    if (f.identifiability && String(c.identifiability || '') !== String(f.identifiability)) return false;
    if (f.unknownOnly && String(c.row_kind || '') !== 'unknown_profile') return false;
    if (f.type && String(c.row_kind || '') !== String(f.type)) return false;
    if (f.room && !(c.row_id && roomIds.has(String(c.row_id)))) return false;
    if (f.confidence !== undefined && f.confidence !== null && f.confidence !== '') {
      const conf = (c.confidence || {});
      const values = Object.keys(conf)
        .filter((k) => typeof conf[k] === 'number')
        .map((k) => conf[k]);
      const min = values.length ? Math.min(...values) : null;
      if (min === null || min < Number(f.confidence)) return false;
    }
    if (f.activeStandby !== undefined && f.activeStandby !== null && f.activeStandby !== '') {
      const os = String((c.power || {}).operating_state || '').toLowerCase();
      if (f.activeStandby === 'active' && os !== 'active') return false;
      if (f.activeStandby === 'standby' && os !== 'standby') return false;
    }
    return true;
  });

  const keptColumns = hasColumnFilter ? _pruneColumns(columns, readerSet) : columns;
  return {
    ...data,
    cells: filteredCells,
    columns: keptColumns,
    leafReaders: leafReaders(keptColumns),
    rows,
  };
}

// The last /status.mapping_version_id observed by the matrix view.  Kept here
// (not in core.js) so this task stays inside its owned files.
let _lastMappingVersion = null;

// Observe /status.mapping_version_id: return true only on a *change* from the
// last observed version.  An absent version never counts as a change.
function matrixObserveVersion(status) {
  const s = status || {};
  const version = s.mapping_version_id !== undefined && s.mapping_version_id !== null
    ? s.mapping_version_id
    : (s.versions && s.versions.mapping_version_id !== undefined
        ? s.versions.mapping_version_id : null);
  if (version === null || version === undefined) return false;
  if (_lastMappingVersion === version) return false;
  _lastMappingVersion = version;
  return true;
}

export {
  negativeResidualNote,
  mappingBlocksDiffer,
  // Legacy diagnostic helpers (kept for the diagnostic cards and old tests).
  matrixConfidence,
  matrixLedgerList,
  matrixContext,
  matrixSignature,
  matrixObserveChange,
  // U1 v3 model.
  CATEGORIES,
  LEVELS,
  levelIndex,
  countLeaves,
  leafReaders,
  headerRows,
  rowTree,
  flattenRows,
  cellView,
  neutraliseOffTreeCell,
  neutraliseOffTreeCells,
  mappingSummary,
  applyFilters,
  matrixObserveVersion,
  matrixVersions,
  cellProvenanceSkew,
  provenanceSkewSummary,
};
