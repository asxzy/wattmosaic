/* ==========================================================================
   WattMosaic Engine panel — view-matrix.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.

   U1 — the matrix is now a primary, user-facing view (HB §19).  It renders the
   K05 v3 MatrixPayload from ``GET /matrix`` (relative URL, like every other
   panel call: core.js resolves it under /api/v1).  Until M3 lands the panel
   builds against the K05 fixture; when /matrix is unavailable it renders an
   explicit "matrix API unavailable" state and NEVER falls back to the legacy
   /mapping payload.  A cheap poll of /status.mapping_version_id triggers a
   refetch only when the version changes.
   ========================================================================== */

import { badge, card, clear, el, emptyState, get, label, parseHash, render, statCard, state, watts } from './core.js';
import { applyFilters, cellView, cellProvenanceSkew, leafReaders, matrixObserveVersion, matrixContext, matrixObserveChange, matrixVersions, negativeResidualNote, neutraliseOffTreeCells, provenanceSkewSummary, rowTree } from './matrix-model.js';
import { matrixApplyFilter, matrixCellsCard, matrixCompactCell, matrixHeaderRowEls, matrixHeaderTable, matrixLegend, matrixPivotCard, matrixTraceCard } from './matrix-cell.js';
import { matrixDrillDrawer, matrixIdentifiabilityCard, matrixReaderDrill, matrixRowDrill, matrixSourceLedgerCard } from './matrix-drill.js';
import { renderStatusBanner, statusBanner } from './reasons.js';
import { placedDeviceIds, shortId } from './labels.js';

// The compact default hides the debug trace, raw ids, source ledger and
// identifiability cards.  They move behind the "Diagnostic" toggle (DEC-29).
// The selector for the button that opened the drill, remembered across the
// hash-change re-render so closing can put focus back on the matching button.
let _pendingDrillReturnSelector = null;
// The selector for the button that opened the current drill, remembered across
// the hash-change re-render (which builds a fresh drill host) so close/Escape
// can put focus back on the matching button.
let _drillReturnSelector = null;
// dev.33 I5: index-based selectors for each row/reader header in the grid just
// built, so a deep-link drill (#/matrix/rows/<id>, #/matrix/readers/<id>) can
// return focus to the matching header on Close/Escape without relying on raw
// ids being visible (they are absent from the DOM while Raw IDs is off).
let _drillSubjectSelectors = new Map();
// Monotonic token for the asynchronous per-cell detail fetch (dev.37 item 187).
// A fetch that resolves after another drill was mounted, the drawer was closed
// or the view re-rendered is ignored instead of overwriting the current card.
let _cellDetailToken = 0;

function _matrixIsUnavailable() {
  return emptyState(
    'Matrix API unavailable',
    'The engine has not published a v3 matrix yet. This view needs GET /api/v1/matrix; it will not show the legacy /mapping payload.'
  );
}

// dev.31: human version label for titles/tooltips ("Topology v1386",
// "Mapping v292").  A raw id like topo-1386 / map-292 is reduced to its
// numeric version; an opaque id is shown as-is only when Raw IDs is on.
function _plainVersion(raw, kind) {
  const text = raw === null || raw === undefined ? '' : String(raw).trim();
  if (!text || text === '—') return `${kind} —`;
  const m = /^(?:topo|map|mdl|mset)-v?(\d+)$/i.exec(text);
  if (m) return `${kind} v${m[1]}`;
  if (/^v?\d+$/.test(text)) return `${kind} v${text.replace(/^v/i, '')}`;
  return `${kind} ${shortId(text)}`;
}
const _plainVersionPair = (topo, map, topoKind = 'Topology', mapKind = 'Mapping') =>
  `${_plainVersion(topo, topoKind)} / ${_plainVersion(map, mapKind)}`;
// A comma-separated list of raw version ids, each reduced to "Topology vN".
const _plainVersionList = (list, kind) => {
  const items = (Array.isArray(list) ? list : [list]).filter((v) => v !== null && v !== undefined && String(v) !== '');
  if (!items.length) return `${kind} —`;
  const nums = items.map((raw) => {
    const text = String(raw).trim();
    const m = /^(?:topo|map|mdl|mset)-v?(\d+)$/i.exec(text);
    if (m) return m[1];
    if (/^v?\d+$/.test(text)) return text.replace(/^v/i, '');
    return null;
  });
  if (nums.every((n) => n !== null)) {
    return `${kind} ${nums.map((n) => `v${n}`).join(', ')}`;
  }
  return `${kind} ${items.map((raw) => shortId(String(raw))).join(', ')}`;
};

// Fetch the v3 matrix payload.  A 404 (or any error) returns null so the caller
// renders the explicit unavailable state — never the legacy /mapping shape.
async function fetchMatrix(signal) {
  try {
    return await get('/matrix', signal);
  } catch {
    return null;
  }
}

// The published per-cell detail (GET /matrix/cells/{row}/{reader}) carries the
// uncertainty_reasons and contradictions the /matrix list omits (dev.37 item
// 187).  A missing route or failed call returns null so the drill keeps its
// honest local fallback instead of breaking.
// dev.58: a current /matrix payload may pin the exact published snapshot
// identity.  Drills carry it back so they render that frozen view even after a
// newer snapshot is published; historical `at=` views and old payloads omit it.
function _snapshotQuery(payload) {
  const id = payload && typeof payload === 'object' ? payload.snapshot_id : null;
  if (id === null || id === undefined || id === '') return '';
  if (payload.at !== undefined && payload.at !== null) return '';
  return `?snapshot_id=${encodeURIComponent(String(id))}`;
}

async function fetchCellDetail(rowId, readerId, signal, payload) {
  const row = rowId === null || rowId === undefined ? '' : String(rowId);
  const reader = readerId === null || readerId === undefined ? '' : String(readerId);
  if (!row || !reader) return null;
  try {
    const detail = await get(
      `/matrix/cells/${encodeURIComponent(row)}/${encodeURIComponent(reader)}${_snapshotQuery(payload)}`,
      signal
    );
    return detail && typeof detail === 'object' ? detail : null;
  } catch {
    return null;
  }
}

// dev.43: the reader/row drills fetch their own stamped detail endpoints
// (GET /matrix/readers/{id}, GET /matrix/rows/{id}) which carry fresh totals /
// cells with generated_at and versions.  Same catch -> null contract as the
// cell detail: a missing route leaves the local matrix-list card in place.
async function fetchReaderDetail(readerId, signal, payload) {
  const id = readerId === null || readerId === undefined ? '' : String(readerId);
  if (!id) return null;
  try {
    const detail = await get(`/matrix/readers/${encodeURIComponent(id)}${_snapshotQuery(payload)}`, signal);
    return detail && typeof detail === 'object' ? detail : null;
  } catch {
    return null;
  }
}

async function fetchRowDetail(rowId, signal, payload) {
  const id = rowId === null || rowId === undefined ? '' : String(rowId);
  if (!id) return null;
  try {
    const detail = await get(`/matrix/rows/${encodeURIComponent(id)}${_snapshotQuery(payload)}`, signal);
    return detail && typeof detail === 'object' ? detail : null;
  } catch {
    return null;
  }
}

// Render one matrix body cell from a v3 cell, wired to the cell drill drawer.
// A cell computed under older versions than the matrix header carries a small
// marker (with the versions in its title) so version skew is visible per cell.
function _v3Cell(cell, onDrill, payload, rowLabel, readerLabel, rowIndex = -1, colIndex = -1) {
  const view = cellView(cell);
  const skew = cellProvenanceSkew(cell, payload);
  const showRawIds = Boolean(state.matrix.showRawIds);
  const skewText = skew.skewed
    ? (showRawIds
      ? `Computed on topology ${skew.cellTopo || '—'} / mapping ${skew.cellMap || '—'}, older than the matrix header (${skew.topo || '—'} / ${skew.map || '—'})`
      : `Computed on ${_plainVersionPair(skew.cellTopo, skew.cellMap)}, older than the matrix header (${_plainVersionPair(skew.topo, skew.map)})`)
    : null;
  const btn = el('button', {
    class: `matrix-cell-btn matrix-cat-${view.category}`,
    type: 'button',
    dataset: {
      rowIndex: String(rowIndex),
      colIndex: String(colIndex),
      category: view.category,
      ...(showRawIds ? { rowId: cell.row_id || '', readerId: cell.reader_id || '' } : {}),
    },
    title: skewText || (rowLabel && readerLabel ? `${rowLabel} × ${readerLabel}` : null),
    'aria-label': rowLabel && readerLabel ? `Open cell: ${rowLabel} × ${readerLabel}` : null,
    onclick: (event) => onDrill && onDrill(cell, event),
  }, [
    matrixCompactCell(cell),
    skew.skewed
      ? el('span', { class: 'matrix-cell-skew', title: skewText },
          'Older version')
      : null,
  ]);
  return el('td', { class: 'matrix-grid-cell', dataset: { category: view.category } }, btn);
}

// A (row, reader) pair with no cell.  Cells are sparse by design (design §8):
// no mapping edge, no EXPECTED ancestor and no match history means this reader
// does not observe the row, so the pair renders as not observable — a quiet
// dot rather than a dash that reads like missing data.
function _absentCell(rowLabel, readerLabel) {
  return el('td', {
    class: 'matrix-grid-cell matrix-grid-empty',
    title: `${rowLabel} · ${readerLabel}: not observable (no mapping, expected path or match history)`,
  }, '·');
}

// Per-reader total rows, from the engine's ``reader_totals`` (HB §19.4).  The
// residual is reported per reader, never distributed; totals are never summed
// across readers.  These replace the one-residual-row-per-reader block.
const TOTAL_ROWS = [
  { key: 'measured_w', label: 'Measured', place: 'top',
    hint: 'What each reader measures now' },
  { key: 'known_contrib_w', label: 'Known contributions', place: 'bottom',
    hint: 'Sum of the published device contributions on each reader' },
  { key: 'unknown_w', label: 'Unknown loads', place: 'bottom', optional: true,
    hint: 'Unknown-load profiles active on each reader' },
  { key: 'residual_w', label: 'Unexplained residual', place: 'bottom',
    hint: 'Measured minus known and unknown, per reader — reported, never distributed' },
];

function _staleReaders(data) {
  const out = new Map();
  (Array.isArray(data.stale_sources) ? data.stale_sources : []).forEach((entry) => {
    const text = String(entry || '');
    const idx = text.indexOf(':');
    const reader = (idx >= 0 ? text.slice(0, idx) : text).trim();
    if (reader) out.set(reader, idx >= 0 ? text.slice(idx + 1).trim() : 'stale');
  });
  return out;
}

function _totalsRow(spec, leaves, totals, stale) {
  const tds = leaves.map((leaf) => {
    const t = totals[leaf.readerId] || {};
    const value = t[spec.key];
    if ((value === null || value === undefined) && stale.has(leaf.readerId)) {
      return el('td', {
        class: 'matrix-grid-total matrix-grid-stale',
        title: `${leaf.label}: ${stale.get(leaf.readerId)}`,
      }, 'stale');
    }
    // dev.49: a null residual where known contributions exceed the measured
    // reading is refused arithmetic, not missing data; name the arithmetic in
    // the cell title and disclose it in text below the grid.
    const negative = spec.key === 'residual_w' ? negativeResidualNote(t) : null;
    return el('td', {
      class: `matrix-grid-total${negative ? ' matrix-grid-negative-residual' : ''}`,
      title: negative
        ? `${spec.label} · ${leaf.label}: ${negative}`
        : `${spec.label} · ${leaf.label}`,
    }, value === null || value === undefined ? '—' : watts(value));
  });
  return el('tr', { class: `matrix-row-total matrix-row-total-${spec.place}`, dataset: { rowKind: 'total', total: spec.key } }, [
    el('th', { class: 'matrix-grid-identity matrix-row-total-label', scope: 'row', title: spec.hint }, spec.label),
    el('td', { class: 'matrix-grid-now' }, ''),
    ...tds,
  ]);
}

// The row's current value, from the published snapshot (``/devices`` for
// devices and components, ``group_estimates`` for groups).  A non-identifiable
// subject shows its interval, never an invented number (DEC-19).
function _nowCell(node, ctx) {
  const est = node.kind === 'group' ? ctx.groupById.get(node.rowId) : ctx.nowById.get(node.rowId);
  if (!est) {
    return el('td', { class: 'matrix-grid-now matrix-grid-now-none', title: 'No published estimate' }, '—');
  }
  const point = est.point_w;
  const bounds = est.bounds || {};
  const status = est.status ? label(String(est.status)) : (est.identifiability ? label(String(est.identifiability)) : '');
  let text = '—';
  if (point !== null && point !== undefined) text = watts(point);
  else if (bounds.upper_w !== null && bounds.upper_w !== undefined) {
    text = `${watts(bounds.lower_w === null || bounds.lower_w === undefined ? 0 : bounds.lower_w)} – ${watts(bounds.upper_w)}`;
  }
  return el('td', { class: 'matrix-grid-now', title: status ? `Now: ${status}` : 'Now' }, [
    el('span', { class: 'matrix-now-value' }, text),
    status ? el('span', { class: 'matrix-now-status' }, status) : null,
  ]);
}

const _KIND_TAG = {
  component: 'component',
  group: 'group',
  unknown_profile: 'unknown load',
};

// Render the v3 matrix grid: one <thead> holding the L0–L4 levels plus the
// frozen identity and "Now" columns, then the row tree (rooms → devices →
// components; groups collapsed), the per-reader total rows and the legend.
// P1-10: plain-word filtering for the v3 grid.  Structured tokens (panel:,
// status:, reader: …) go through matrix-model applyFilters; plain words narrow
// the visible row tree by human label, raw id, or a reader label on the row's
// cells, so "#/matrix?filter=Plug" lands on Matrix already filtered.
function _hasStructuredToken(text) {
  return String(text || '').split(/\s+/).some((token) => /^[a-z_]+:/i.test(token));
}

function _plainQueryText(text) {
  return String(text || '')
    .split(/\s+/)
    .filter((token) => token && !/^[a-z_]+:/i.test(token))
    .map((token) => token.toLowerCase());
}

function _filterV3RowsByText(payload, words, readerName) {
  if (!words.length) return payload;
  const data = payload || {};
  const rows = Array.isArray(data.rows) ? data.rows : [];
  const cells = Array.isArray(data.cells) ? data.cells : [];
  const readerById = readerName || new Map();
  const rowHits = new Map();
  const rowText = (id) => String(rowHits.get(id) || '').toLowerCase();
  cells.forEach((cell) => {
    if (!cell) return;
    const rowId = String(cell.row_id || '');
    if (!rowId) return;
    const reader = String(readerById.get(String(cell.reader_id || '')) || cell.reader_id || '');
    rowHits.set(rowId, `${rowHits.get(rowId) || ''} ${reader} ${cell.reader_id || ''} ${cell.row_kind || ''}`);
  });
  const matches = (node) => {
    const label = String(node.label || '').toLowerCase();
    const id = String(node.rowId || node.row_id || '').toLowerCase();
    const text = `${label} ${id} ${rowText(node.rowId || node.row_id)}`;
    return words.every((word) => text.includes(word));
  };
  const filterTree = (nodes) => {
    const out = [];
    (Array.isArray(nodes) ? nodes : []).forEach((node) => {
      if (!node) return;
      const children = filterTree(node.children || []);
      if (matches(node)) {
        // A matching room keeps its children; a matching load row stays.
        out.push({ ...node, children });
      } else if (children.length) {
        out.push({ ...node, children });
      }
    });
    return out;
  };
  return { ...data, rows: filterTree(rows) };
}

function _headerLeafLabel(leaf) {
  const label = String(leaf && leaf.label || '');
  const id = leaf && leaf.readerId ? String(leaf.readerId) : '';
  if (id && /^Plug [0-9a-f]{8,}$/i.test(label)) return `Plug (${shortId(id)})`;
  return label;
}

// dev.48: the matrix view prints the UTC instant its snapshot of the matrix
// was generated from, so a reader can tell how old the totals are.  The
// matrix-drill stamps keep their own pinned format; this one always carries
// the explicit UTC suffix.
function matrixGeneratedStamp(iso) {
  const raw = iso === null || iso === undefined ? '' : String(iso).trim();
  if (!raw) return '';
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} `
    + `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())} UTC`;
}

function matrixGridCard(payload, onDrill, context, onRow) {
  const data = payload || {};
  const ctx = {
    nowById: (context && context.nowById) || new Map(),
    groupById: (context && context.groupById) || new Map(),
    nameById: (context && context.nameById) || new Map(),
  };
  const readerClick = context && typeof context.onReader === 'function' ? context.onReader : null;
  const rowClick = (context && typeof context.onRow === 'function' ? context.onRow : null)
    || (typeof onRow === 'function' ? onRow : null);
  const showRawIds = Boolean(context && typeof context.showRawIds === 'boolean' ? context.showRawIds : state.matrix.showRawIds);
  const columns = Array.isArray(data.columns) ? data.columns : [];
  const tree = rowTree(data.rows);
  const cells = Array.isArray(data.cells) ? data.cells : [];
  const leaves = leafReaders(columns).map((leaf) => ({ ...leaf, label: _headerLeafLabel(leaf) }));
  _drillSubjectSelectors = new Map();
  if (readerClick) {
    leaves.forEach((leaf, colIndex) => {
      if (leaf.readerId) {
        _drillSubjectSelectors.set(`reader:${leaf.readerId}`,
          `th.matrix-hdr-clickable[data-col-index="${colIndex}"]`);
      }
    });
  }
  const totals = (data.reader_totals && typeof data.reader_totals === 'object') ? data.reader_totals : {};
  const stale = _staleReaders(data);

  // Duplicate load names (three "Plug", two "Soffit South") are disambiguated
  // with the same short-id suffix the Devices cards use, so two rows never
  // read the same.  The raw id is never a visible label or a title.
  const rowLabelCounts = new Map();
  const countRows = (nodes) => {
    for (const node of Array.isArray(nodes) ? nodes : []) {
      if (!node || !node.rowId || node.kind === 'room') continue;
      const key = String(node.label || node.rowId);
      rowLabelCounts.set(key, (rowLabelCounts.get(key) || 0) + 1);
      countRows(node.children);
    }
  };
  countRows(tree);
  const rowLabelFor = (node) => {
    const base = String(node.label || node.rowId || '');
    if ((rowLabelCounts.get(base) || 0) > 1 && node.rowId) return `${base} (${shortId(node.rowId)})`;
    return base;
  };

  const byPair = new Map();
  cells.forEach((cell) => {
    if (!cell || !cell.row_id || !cell.reader_id) return;
    byPair.set(`${cell.row_id}|${cell.reader_id}`, cell);
  });

  // Reader residual and summary rows are shown as the total rows instead.
  const totalKinds = new Set(['reader_residual', 'summary']);
  const treeIds = new Set();
  (function collect(nodes) {
    nodes.forEach((n) => { if (n.rowId) treeIds.add(n.rowId); collect(n.children || []); });
  })(tree);

  // Never drop data silently: a cell whose row is not in the row tree, or a
  // device with a published estimate but no registry row, still gets a row.
  const extra = new Map();
  const addExtra = (id, kind) => {
    if (!id || treeIds.has(id) || extra.has(id)) return;
    extra.set(id, {
      nodeId: `row::unregistered::${id}`, kind: kind || 'device',
      label: ctx.nameById.get(id) || id, rowId: id, children: [], unregistered: true,
    });
  };
  cells.forEach((cell) => {
    if (cell && !totalKinds.has(String(cell.row_kind || ''))) addExtra(String(cell.row_id || ''), String(cell.row_kind || 'device'));
  });
  ctx.nowById.forEach((_, id) => addExtra(id, 'device'));

  // Column widths are fixed (matrix.css custom properties) so 41 readers
  // never stretch the table to the 17k px the free-form headers used to
  // produce; the grid scrolls inside its wrapper with the identity column
  // pinned.  The reader count feeds the table width via --matrix-readers, so
  // the narrow-screen media query can shrink the pinned columns.
  const rowsRendered = [];
  const colgroup = el('colgroup', {}, [
    el('col', { class: 'matrix-col-identity' }),
    el('col', { class: 'matrix-col-now' }),
    ...leaves.map(() => el('col', { class: 'matrix-col-reader' })),
  ]);

  const rowEl = (node, depth) => {
    const tag = node.unregistered ? 'not in device registry' : _KIND_TAG[node.kind];
    const rowClickable = Boolean(rowClick && node.kind !== 'room' && node.rowId);
    const rowHuman = node.kind === 'room' ? String(node.label || '') : rowLabelFor(node);
    const rowIndex = rowsRendered.length;
    if (rowClickable) {
      _drillSubjectSelectors.set(`row:${node.rowId}`,
        `th.matrix-row-clickable[data-row-index="${rowIndex}"]`);
    }
    const thProps = {
      class: `matrix-grid-identity matrix-row-${node.kind}${rowClickable ? ' matrix-row-clickable' : ''}`,
      scope: 'row',
      dataset: {
        rowKind: node.kind,
        rowIndex: String(rowIndex),
        depth: String(depth),
        ...(showRawIds ? { rowId: node.rowId || '', nodeId: node.nodeId } : {}),
      },
      title: rowHuman,
    };
    if (rowClickable) {
      thProps.role = 'button';
      thProps['aria-label'] = `Row: ${rowHuman}. Open row drill`;
      thProps.onclick = (e) => {
        if (e && e.target && typeof e.target.closest === 'function' && e.target.closest('button')) return;
        // dev.33 I5: rowClick is (rowId, event); pass the DOM event, not the
        // row node, so the drill can remember its invoking header.
        rowClick(String(node.rowId), e);
      };
      thProps.onkeydown = (e) => {
        if (e && (e.key === 'Enter' || e.key === ' ')) rowClick(String(node.rowId), e);
      };
      thProps.tabindex = '0';
    }
    const th = el('th', thProps, [
      el('span', { class: 'matrix-row-label' }, `${node.kind === 'room' ? '▾ ' : ''}${rowHuman}`),
      tag ? el('span', { class: 'matrix-row-tag' }, tag) : null,
    ]);
    const tds = leaves.map((leaf, colIndex) => {
      if (!leaf.readerId || !node.rowId || node.kind === 'room') {
        return el('td', { class: 'matrix-grid-cell matrix-grid-empty' }, '');
      }
      const cell = byPair.get(`${node.rowId}|${leaf.readerId}`);
      return cell ? _v3Cell(cell, onDrill, data, rowHuman, leaf.label, rowIndex, colIndex) : _absentCell(rowHuman, leaf.label);
    });
    const now = node.kind === 'room' ? el('td', { class: 'matrix-grid-now' }, '') : _nowCell(node, ctx);
    const tr = el('tr', {
      dataset: {
        rowKind: node.kind,
        rowIndex: String(rowIndex),
        depth: String(depth),
        ...(showRawIds ? { rowId: node.rowId || '' } : {}),
      },
    }, [th, now, ...tds]);
    rowsRendered.push(tr);
    return tr;
  };

  const body = [];
  let loadRows = 0;
  const renderNode = (node, depth) => {
    if (totalKinds.has(node.kind)) return;
    const tr = rowEl(node, depth);
    body.push(tr);
    if (node.kind !== 'room') loadRows += 1;
    const children = Array.isArray(node.children) ? node.children : [];
    if (node.kind === 'group' && children.length) {
      // Group members are collapsed by default (perf: 500×100 fixture) and
      // show their own cells only: never a share of the group value.
      const memberTrs = children.map((child) => {
        const m = rowEl(child, depth + 1);
        m.className = 'matrix-row-member';
        m.hidden = true;
        return m;
      });
      const toggle = el('button', {
        class: 'matrix-group-toggle', type: 'button', 'aria-expanded': 'false',
        onclick: () => {
          const open = toggle.getAttribute('aria-expanded') !== 'true';
          memberTrs.forEach((m) => { m.hidden = !open; });
          toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
          toggle.textContent = `${open ? '▾' : '▸'} ${children.length} members`;
        },
      }, `▸ ${children.length} members`);
      tr.children[0].append(el('span', { class: 'matrix-group-toggle-wrap' }, toggle));
      body.push(...memberTrs);
      return;
    }
    children.forEach((child) => renderNode(child, depth + 1));
  };
  tree.forEach((node) => renderNode(node, 0));
  extra.forEach((node) => renderNode(node, 0));

  const top = TOTAL_ROWS.filter((s) => s.place === 'top');
  const bottom = TOTAL_ROWS.filter((s) => s.place === 'bottom' && (!s.optional
    || leaves.some((leaf) => {
      const v = (totals[leaf.readerId] || {})[s.key];
      return v !== null && v !== undefined;
    })));

  const lead = [
    el('th', { class: 'matrix-grid-identity matrix-grid-corner', rowspan: '5', scope: 'col' }, 'Load'),
    el('th', { class: 'matrix-grid-now-head', rowspan: '5', scope: 'col', title: 'Current published estimate' }, 'Now'),
  ];

  const total = data.physical_total || {};
  const fmt = (v) => (v !== undefined && v !== null ? watts(v) : '—');
  // dev.52 item 10: an identified estimate with no matrix cell is disclosed in
  // one plain line when the additive field is present and non-zero; absent ->
  // silent (older payloads render unchanged).
  const uncelledRaw = total.identified_uncelled_w !== undefined
    ? total.identified_uncelled_w : data.identified_uncelled_w;
  const uncelledW = uncelledRaw !== null && uncelledRaw !== undefined
    && Number.isFinite(Number(uncelledRaw)) ? Number(uncelledRaw) : null;
  const offGridNote = uncelledW !== null && uncelledW > 0
    ? el('p', { class: 'stat-hint matrix-offgrid-note' },
        `${uncelledW.toFixed(2).replace(/\.?0+$/, '')} W identified estimate has no matrix cell (off-grid)`)
    : null;
  const notice = loadRows === 0
    ? el('p', { class: 'matrix-notice' },
        'No devices are registered with the engine yet, so the matrix has no load rows. Accept placements in Discover (or add devices) and they appear here as rows.')
    : null;
  // Version skew: the matrix is served under one declared topology/mapping
  // version while cells still carry the versions they were computed under.
  // Say so once, with both sides and the counts, instead of silently showing
  // old provenance beside new headers.
  const skew = provenanceSkewSummary(data);
  // Titles/tooltips use plain version labels ("Topology v1386 / Mapping v292")
  // while Raw IDs is off; the raw ids live in hidden spans and reveal with the
  // Raw IDs switch.
  const rawTitles = Boolean(state.matrix.showRawIds);
  const skewTitle = skew
    ? (rawTitles
      ? [
          `Matrix header: topology ${skew.topo || '—'}, mapping ${skew.map || '—'}.`,
          `Cells used topology ${skew.cellTopos.join(', ') || '—'} and mapping ${skew.cellMaps.join(', ') || '—'}.`,
          'The engine serves cells computed under older versions; select a cell for its exact provenance.',
        ].join(' ')
      : [
          `Matrix header: ${_plainVersion(skew.topo, 'Topology')}, ${_plainVersion(skew.map, 'Mapping')}.`,
          `Cells used ${_plainVersionList(skew.cellTopos, 'Topology')} and ${_plainVersionList(skew.cellMaps, 'Mapping')}.`,
          'The engine serves cells computed under older versions; select a cell for its exact provenance.',
        ].join(' '))
    : '';
  const skewBadge = skew
    ? el('span', { class: 'badge', dataset: { tone: 'warn' }, title: skewTitle }, [
        `${skew.count} of ${skew.total} cells from older versions`,
        // The raw versions stay in the DOM/title and show when Raw IDs is on,
        // never in the default badge line.
        el('span', { class: 'matrix-drill-raw', hidden: !showRawIds },
          ` — header: topology ${skew.topo || '—'} / mapping ${skew.map || '—'}`),
      ])
    : null;
  // The per-version dump is auditing detail: keep it in a closed disclosure so
  // the banner line stays a short summary instead of a multi-line id wall.
  const cellVersions = `Cells: topology ${skew ? (skew.cellTopos.join(', ') || '—') : '—'} / mapping ${skew ? (skew.cellMaps.join(', ') || '—') : '—'}.`;
  const headerVersions = `Header: topology ${skew ? (skew.topo || '—') : '—'} / mapping ${skew ? (skew.map || '—') : '—'}.`;
  const skewDetails = skew
    ? el('details', { class: 'matrix-skew-details', title: skewTitle }, [
        el('summary', {}, 'Which versions?'),
        // Raw version ids stay in the DOM/title and show when Raw IDs is on.
        el('p', {}, [
          el('span', { class: 'matrix-drill-raw', hidden: !showRawIds }, `${cellVersions} ${headerVersions}`),
          showRawIds ? null : el('span', { class: 'matrix-skew-fallback' },
            'Version ids are hidden while Raw IDs is off; turn Raw IDs on to audit them.'),
        ]),
      ])
    : null;
  const filterBase = `${loadRows} load row${loadRows === 1 ? '' : 's'} · ${leaves.length} reader${leaves.length === 1 ? '' : 's'} · ${cells.length} cell${cells.length === 1 ? '' : 's'}`;
  const generatedStamp = matrixGeneratedStamp(data.generated_at);
  return card('Mapping matrix', [
    el('div', { class: 'matrix-filter-count', id: 'matrix-filter-count', dataset: { base: filterBase } },
      filterBase),
    generatedStamp
      ? el('p', { class: 'stat-hint matrix-generated-stamp', title: String(data.generated_at) },
          `Matrix view generated at ${generatedStamp}`)
      : null,
    skewBadge ? el('div', { class: 'matrix-provenance-skew' }, [skewBadge, skewDetails]) : null,
    // Dev.18 finding 4: whichever "stale" meaning shows (an older-version cell
    // or a reader with no recent sample), explain it in one plain line with the
    // Help glossary link.  Hidden when no stale cell or reader is present.
    (skew || stale.size)
      ? el('p', { class: 'stat-hint matrix-stale-note' }, [
          skew ? '“Older version” = cell computed under an older topology or mapping version. ' : '',
          stale.size ? 'A “stale” reader has not reported recently. ' : '',
          el('a', { class: 'help-link', href: '#/help' }, 'Help'),
          ' explains stale.',
        ])
      : null,
    offGridNote,
    notice,
    matrixLegend(),
    el('div', { class: 'table-wrap matrix-grid-wrap' }, [
      el('table', {
        class: `data matrix-grid${showRawIds ? ' raw-ids-on' : ''}`,
        style: `--matrix-readers:${leaves.length}`,
      }, [
        colgroup,
        el('thead', {}, matrixHeaderRowEls(columns, lead, readerClick, showRawIds)),
        el('tbody', {}, [
          ...top.map((s) => _totalsRow(s, leaves, totals, stale)),
          ...body,
          ...bottom.map((s) => _totalsRow(s, leaves, totals, stale)),
        ]),
      ]),
    ]),
    (() => {
      const notes = leaves
        .map((leaf) => ({ leaf, note: negativeResidualNote(totals[leaf.readerId] || {}) }))
        .filter((entry) => entry.note);
      if (!notes.length) return null;
      return el('div', { class: 'matrix-negative-residual-notes' }, notes.map(({ leaf, note }) =>
        el('p', { class: 'stat-hint matrix-negative-residual-note' },
          [el('span', { class: 'matrix-negative-residual-reader' }, leaf.label), ': ', note])));
    })(),
    el('div', { class: 'matrix-totals' }, [
      statCard('Total', fmt(total.total_w), { hint: 'Physical total (= mains: identified + residual)' }),
      statCard('Measured', fmt(total.measured_w), { hint: 'Directly measured devices' }),
      statCard('Identified', fmt(total.identified_w)),
      statCard('Group', fmt(total.group_w)),
      statCard('Unknown', fmt(total.unknown_w)),
      statCard('Residual', fmt(total.residual_w), { hint: 'Main − identified − group (− unknown when known) — same view as Reconciliation' }),
    ]),
  ], {
    foot: 'Columns come from the topology (domain → panel → subpanel → circuit → reader). Cells are reader-level measurements; select a cell for its mapping status and evidence, a reader column header for that reader’s totals, or a row name for that row’s readers. "·" means this reader does not observe the load. Group members never get a share of the group value.',
  });
}

// Render the user-facing matrix.  The /matrix payload is authoritative; 404
// renders the explicit unavailable state.  Polling /status is cheap and only
// refetches the matrix when mapping_version_id changes.
async function renderMatrix(root, signal) {
  // A re-render invalidates any per-cell detail fetch from the previous view.
  _cellDetailToken += 1;
  const [rawPayload, devices, snapshot, status, health, tree, endpoints] = await Promise.all([
    fetchMatrix(signal),
    get('/devices', signal).catch(() => []),
    get('/snapshot', signal).catch(() => null),
    get('/status', signal).catch(() => null),
    get('/health', signal).catch(() => null),
    // Item 190: the active topology tree decides which device/component
    // rows are placed.  Tolerated as null so an engine without the route
    // keeps the raw matrix presentation.
    get('/topology/tree', signal).catch(() => null),
    // Dev.72 item 478: endpoint scopes keep a panel feed leg from being named
    // as a non-lighting load circuit in an implausible-row drill.  Tolerated
    // as null so an older engine without the route keeps the prior labels.
    get('/endpoints', signal).catch(() => null),
  ]);
  if (signal.aborted) return;

  const dbg = state.matrix;
  const versionChanged = matrixObserveVersion(status);

  // Page head: compact default with a "Diagnostic" toggle.
  const debugBtn = el('button', {
    class: `btn btn-sm ${dbg.debug ? 'btn-primary' : 'btn-ghost'}`,
    type: 'button',
    'aria-pressed': dbg.debug ? 'true' : 'false',
    onclick: () => { state.matrix.debug = !state.matrix.debug; render(); },
  }, dbg.debug ? 'Diagnostic: on' : 'Diagnostic: off');

  // The Raw IDs switch is independent of the Diagnostic toggle: default off
  // means human labels only (raw ids stay in the DOM, hidden), on shows the
  // raw ids in headers and the cell readout.
  const rawBtn = el('button', {
    class: `btn btn-sm ${dbg.showRawIds ? 'btn-primary' : 'btn-ghost'}`,
    type: 'button',
    'aria-pressed': dbg.showRawIds ? 'true' : 'false',
    title: dbg.showRawIds ? 'Hide raw ids and show human labels' : 'Show raw ids alongside labels',
    onclick: () => { state.matrix.showRawIds = !state.matrix.showRawIds; render(); },
  }, dbg.showRawIds ? 'Raw IDs: on' : 'Raw IDs: off');

  const filterInput = el('input', {
    class: 'input matrix-filter',
    type: 'search',
    placeholder: 'Filter the matrix…',
    value: dbg.filter,
    'aria-label': 'Filter the matrix',
    oninput: (e) => {
      state.matrix.filter = e.target.value;
      matrixApplyFilter();
    },
  });

  root.append(
    el('div', { class: 'page-head' }, [
      el('div', {}, [
        el('h1', {}, 'Matrix'),
        el('p', { class: 'lede' },
          'Where each reader sees each load, with its evidence. Select a cell, a reader column header, or a row name for the full detail.'),
      ]),
      el('div', { class: 'head-actions' }, [
        filterInput,
        rawBtn,
        debugBtn,
        el('button', { class: 'btn', type: 'button', onclick: () => render({ keepScroll: true }) }, 'Refresh'),
      ]),
    ])
  );

  const banner = renderStatusBanner(statusBanner(health, status, snapshot, null, null));
  if (banner) root.append(banner);

  if (!rawPayload) {
    root.append(_matrixIsUnavailable());
    return;
  }
  // Item 190: off-tree rows are neutralised at read time before filtering,
  // grid painting, drills and diagnostic cards.  The raw payload is untouched.
  const payload = neutraliseOffTreeCells(rawPayload, placedDeviceIds(tree));
  if (versionChanged) {
    // The version changed since the last poll: the fetch above is fresh.  A
    // future tick with the same version will not refetch.
    state.matrix.lastChangedAt = Date.now();
  }

  // A stable host for every drill-down (cell, reader, row).  The drawer is
  // mounted here and Close hides the host again; it is never discarded.
  const drillHost = el('section', {
    id: 'matrix-drill-host',
    hidden: true,
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': 'Matrix detail',
  });

  const ctx = _gridContext(devices, snapshot);
  const structured = _parseFilters(dbg.filter);
  const words = _plainQueryText(dbg.filter);
  let v3 = applyFilters(payload, structured);
  if (words.length) {
    const readerName = new Map();
    leafReaders(payload.columns).forEach((leaf) => {
      if (leaf.readerId) readerName.set(String(leaf.readerId), _headerLeafLabel(leaf));
    });
    v3 = _filterV3RowsByText(v3, words, readerName);
  }
  // The published cell detail (uncertainty_reasons/contradictions) lives on
  // GET /matrix/cells/{row}/{reader}, not the /matrix list payload.  The drill
  // still mounts synchronously with the local data; when the detail arrives it
  // re-renders the card in place with the published lists (dev.37 item 187).
  const requestCellDetail = (host, cell) => {
    const token = ++_cellDetailToken;
    fetchCellDetail(cell && cell.row_id, cell && cell.reader_id, signal, payload)
      .then((detail) => {
        if (!detail || token !== _cellDetailToken || !host || host.hidden) return;
        _replaceDrillCard(host, matrixDrillDrawer('cell', {
          cell,
          payload,
          devices,
          snapshot,
          detail,
          endpoints,
        }));
      })
      .catch(() => {});
  };
  // dev.43: reader/row drills mount synchronously from the local /matrix data
  // and then swap in their stamped detail endpoints (fresh totals/cells plus
  // generated_at/versions) when those arrive, under the same shared token as
  // the cell detail so a stale response never overwrites another drill or a
  // closed host.
  const requestReaderDetail = (host, readerId) => {
    const token = ++_cellDetailToken;
    fetchReaderDetail(readerId, signal, payload)
      .then((detail) => {
        if (!detail || token !== _cellDetailToken || !host || host.hidden) return;
        _replaceDrillCard(host, matrixDrillDrawer('reader', { payload, readerId, detail }));
      })
      .catch(() => {});
  };
  const requestRowDetail = (host, rowId) => {
    const token = ++_cellDetailToken;
    fetchRowDetail(rowId, signal, payload)
      .then((detail) => {
        if (!detail || token !== _cellDetailToken || !host || host.hidden) return;
        _replaceDrillCard(host, matrixDrillDrawer('row', { payload, rowId, detail, devices, endpoints }));
      })
      .catch(() => {});
  };
  // Clicking a cell, reader header or row opens the drill and pushes a hash
  // the router already understands, so Back closes it, refresh reopens it,
  // and Escape returns to #/matrix.  The drawer is mounted immediately; the
  // hashchange that follows re-applies the same one-shot drill (idempotent).
  const onDrill = (cell, event) => {
    _pushDrillHash('cells', [cell && cell.row_id, cell && cell.reader_id]);
    _mountDrill(drillHost, matrixDrillDrawer('cell', {
      cell,
      payload,
      devices,
      snapshot,
      endpoints,
    }), event);
    requestCellDetail(drillHost, cell);
  };
  const onReader = (readerId, event) => {
    _pushDrillHash('readers', [readerId]);
    _mountDrill(drillHost, matrixReaderDrill(payload, readerId), event);
    requestReaderDetail(drillHost, readerId);
  };
  const onRow = (rowId, event) => {
    _pushDrillHash('rows', [rowId]);
    _mountDrill(drillHost, matrixRowDrill(payload, rowId, null, devices, endpoints), event);
    requestRowDetail(drillHost, rowId);
  };

  root.append(matrixGridCard(v3, onDrill, {
    ...ctx,
    onReader,
    onRow,
    showRawIds: Boolean(dbg.showRawIds),
  }));
  root.append(drillHost);
  _wireEscape(drillHost);

  // A deep link such as #/matrix/readers/<id> or #/matrix/rows/<id> opens the
  // matching drill as soon as the view renders.  Dev.67: a plain Refresh (or a
  // Diagnostic / Raw IDs toggle) re-renders without consuming a route drill,
  // so when the one-shot request is spent the drawer is rebuilt from the
  // current hash drill route while that hash is a drill.  Close and Escape
  // clear the hash to #/matrix, so a later Refresh stays closed.
  const hashDrill = (() => {
    try {
      const route = parseHash();
      return route && route.view === 'matrix' && route.drill ? route.drill : null;
    } catch {
      return null;
    }
  })();
  const pending = dbg.drill || hashDrill;
  dbg.drill = null;
  if (pending) {
    // A deep link is a fresh drill with no invoking node: drop any selector
    // left from an earlier clicked drill, then resolve the matching header
    // from the grid just built (cell -> its row/col button, row/reader ->
    // their header; absent -> null so focus falls back to the Matrix heading).
    _drillReturnSelector = null;
    if (typeof document !== 'undefined') document._wmDrillReturnSelector = null;
  }
  if (pending && pending.kind === 'reader' && pending.readerId) {
    _mountDrill(drillHost, matrixReaderDrill(payload, pending.readerId), null,
      _drillSubjectSelectors.get(`reader:${pending.readerId}`) || null);
    requestReaderDetail(drillHost, pending.readerId);
  } else if (pending && pending.kind === 'row' && pending.rowId) {
    _mountDrill(drillHost, matrixRowDrill(payload, pending.rowId, null, devices, endpoints), null,
      _drillSubjectSelectors.get(`row:${pending.rowId}`) || null);
    requestRowDetail(drillHost, pending.rowId);
  } else if (pending && pending.kind === 'cell' && pending.rowId && pending.readerId) {
    const hit = (Array.isArray(payload.cells) ? payload.cells : []).find(
      (cell) => cell && String(cell.row_id) === String(pending.rowId)
        && String(cell.reader_id) === String(pending.readerId),
    );
    if (hit) {
      // A deep-linked cell returns focus to its cell button when the grid
      // holds one; otherwise to the row header, else the Matrix heading.
      const rowSel = _drillSubjectSelectors.get(`row:${pending.rowId}`) || '';
      const rowMatch = /data-row-index="(\d+)"/.exec(rowSel);
      const deepLeaves = leafReaders(payload.columns);
      const colIndex = deepLeaves.findIndex((l) => l.readerId === String(pending.readerId));
      const cellSel = rowMatch && colIndex >= 0
        ? `.matrix-cell-btn[data-row-index="${rowMatch[1]}"][data-col-index="${colIndex}"]`
        : null;
      _mountDrill(drillHost, matrixDrillDrawer('cell', { cell: hit, payload, devices, snapshot, endpoints }),
        null, cellSel || rowSel || null);
      requestCellDetail(drillHost, hit);
    }
  }

  // Column and row drill-downs (HB §19.4).
  root.append(el('div', { class: 'matrix-drill-actions' }, [
    el('button', { class: 'btn btn-ghost btn-sm', type: 'button',
      onclick: () => _mountDrill(drillHost, matrixReaderDrill(payload)) }, 'Reader detail'),
    el('button', { class: 'btn btn-ghost btn-sm', type: 'button',
      onclick: () => _mountDrill(drillHost, matrixRowDrill(payload, null, null, devices, endpoints)) }, 'Row detail'),
  ]));

  if (dbg.debug) {
    const trace = matrixObserveChange(payload);
    root.append(matrixTraceCard(trace, payload));
    root.append(matrixSourceLedgerCard(devices, snapshot, payload));
    root.append(matrixIdentifiabilityCard(devices, snapshot));
  }

  // The Legacy cards are kept behind the Diagnostic toggle only; the matrix
  // grid itself always comes from the v3 payload, never /mapping.
  if (dbg.debug && payload.legacyMapping) {
    const ctx = matrixContext(payload.legacyMapping, null);
    root.append(matrixPivotCard(payload.legacyMapping, ctx));
    root.append(matrixCellsCard(payload.legacyMapping, ctx));
  }

  matrixApplyFilter();
  // Only put focus back on the invoking button once the drawer is closed; a
  // re-render caused by opening the drill must leave focus inside the dialog.
  if (drillHost.hidden) _focusPendingDrillReturn();

  // Cheap poll: only /status.mapping_version_id.  A refetch happens solely when
  // the version changes; an unchanged version never re-requests /matrix.
  _scheduleVersionPoll(signal);
}

// Find the first heading inside a drill card (the drawer's accessible name).
function _findHeading(node) {
  if (!node || typeof node !== 'object') return null;
  const tag = String(node.tagName || '').toLowerCase();
  if (tag === 'h2' || tag === 'h3') return node;
  // Real DOM children are an HTMLCollection, not an Array, so iterate the
  // live collection instead of an Array.isArray guard.
  const children = node.children ? Array.from(node.children) : [];
  for (const child of children) {
    const hit = _findHeading(child);
    if (hit) return hit;
  }
  return null;
}

// Find a descendant button whose visible text is exactly ``text``.
function _findButton(node, text) {
  if (!node || typeof node !== 'object') return null;
  const tag = String(node.tagName || '').toLowerCase();
  if (tag === 'button' && String(node.textContent || '').trim() === text) return node;
  const children = node.children ? Array.from(node.children) : [];
  for (const child of children) {
    const hit = _findButton(child, text);
    if (hit) return hit;
  }
  return null;
}

// The hash for a drill route: plural segment keeps any Matrix filter query.
function _drillHash(kind, parts) {
  const filter = state.matrix && state.matrix.filter ? String(state.matrix.filter).trim() : '';
  const tail = parts
    .filter((p) => p !== null && p !== undefined && String(p) !== '')
    .map((p) => encodeURIComponent(String(p)))
    .join('/');
  if (!tail) return '#/matrix';
  return `#/matrix/${kind}/${tail}${filter ? `?filter=${encodeURIComponent(filter)}` : ''}`;
}

// Push a drill hash without letting an unmodified click stack duplicate
// history entries for the already-open drill.
function _pushDrillHash(kind, parts) {
  const next = _drillHash(kind, parts);
  try {
    if (typeof location === 'undefined') return;
    if (String(location.hash || '') === next) return;
    if (next === '#/matrix' && !/^#\/matrix\/(cells|rows|readers)\//.test(String(location.hash || ''))) return;
    location.hash = next;
  } catch {
    // A read-only location in a test shim simply skips the history update.
  }
}

// dev.33 I5: a drill opened from a deep link has no invoking header node (and
// no selector), and a selector can go stale when the row tree changed.  Never
// leave focus on BODY: fall back to the Matrix heading.
function _focusMatrixHeading() {
  if (typeof document === 'undefined' || typeof document.querySelector !== 'function') return false;
  for (const sel of ['#view h1', '.page-head h1', 'h1']) {
    let node = null;
    try { node = document.querySelector(sel); } catch { node = null; }
    if (node && typeof node.focus === 'function') {
      try {
        if (typeof node.setAttribute === 'function' && typeof node.getAttribute === 'function'
            && !node.getAttribute('tabindex')) node.setAttribute('tabindex', '-1');
        node.focus();
        return true;
      } catch { /* try the next heading selector */ }
    }
  }
  return false;
}

// Return focus to the element that opened the drill.  The original node may
// have been replaced by a re-render after the hash change; in that case find
// the matching button by its dataset selector.  A deep link has neither and
// lands on the Matrix heading instead of BODY.
function _restoreDrillFocus(host) {
  const selector = (host && host._wmReturnSelector) || _drillReturnSelector
    || (typeof document !== 'undefined' ? document._wmDrillReturnSelector : null);
  // Remember a pending return (even an empty selector for a deep link) so the
  // post-render pass can restore focus after the grid is redrawn.
  _pendingDrillReturnSelector = selector || '';
  let target = host && host._wmReturnFocus;
  if ((!target || (typeof target.isConnected === 'boolean' && !target.isConnected))
      && selector && typeof document !== 'undefined'
      && typeof document.querySelector === 'function') {
    try { target = document.querySelector(selector); } catch { target = null; }
  }
  if (target && typeof target.focus === 'function') {
    try { target.focus(); } catch { /* best-effort focus restore */ }
    return;
  }
  if (!selector) _focusMatrixHeading();
}

// After the grid re-renders (a close changes the hash and the router redraws),
// put focus back on the row/reader/cell button that opened the drill.
function _focusPendingDrillReturn() {
  let selector = _pendingDrillReturnSelector;
  if ((selector === null || selector === undefined)
      && typeof document !== 'undefined'
      && document._wmDrillReturnSelector !== null
      && document._wmDrillReturnSelector !== undefined) {
    selector = document._wmDrillReturnSelector;
    document._wmDrillReturnSelector = null;
  }
  if (selector === null || selector === undefined) return;
  _pendingDrillReturnSelector = null;
  let el = null;
  if (selector && typeof document !== 'undefined' && typeof document.querySelector === 'function') {
    try { el = document.querySelector(selector); } catch { el = null; }
  }
  if (el && typeof el.focus === 'function') {
    try { el.focus(); return; } catch { /* fall through to the heading */ }
  }
  _focusMatrixHeading();
}

// Escape closes an open Matrix drill and returns to the plain #/matrix route.
// Bound once per document; the handler checks the live host so a re-render
// never stacks listeners.
function _wireEscape(host) {
  try {
    if (typeof document === 'undefined' || typeof document.addEventListener !== 'function') return;
    if (document._wmMatrixEscWired) return;
    document._wmMatrixEscWired = true;
    document.addEventListener('keydown', (event) => {
      if (!event || event.key !== 'Escape') return;
      if (state.view !== 'matrix') return;
      const live = document.getElementById('matrix-drill-host');
      if (!live || live.hidden) return;
      live.hidden = true;
      _restoreDrillFocus(live);
      try {
        if (/^#\/matrix\/(cells|rows|readers)\//.test(String(location.hash || ''))) location.hash = '#/matrix';
      } catch { /* read-only location */ }
    });
  } catch {
    // A document without listener support keeps the Close button path.
  }
}

// Mount one drill card into the stable drill host: clear the previous drill,
// append the new card, reveal the host and focus its Close button.
function _mountDrill(host, node, event = null, deepLinkSelector = null) {
  if (!host) return;
  _cellDetailToken += 1;
  _pendingDrillReturnSelector = null;
  if (event) {
    _drillReturnSelector = null;
    if (typeof document !== 'undefined') document._wmDrillReturnSelector = null;
  } else if (deepLinkSelector) {
    // dev.33 I5: a deep link has no invoking node, but when the row/reader is
    // present in this grid remember its header selector so Escape/Close can
    // return focus there; otherwise focus lands on the Matrix heading.
    _drillReturnSelector = deepLinkSelector;
    host._wmReturnSelector = deepLinkSelector;
  } else if (_drillReturnSelector) {
    // A deep-link re-render builds a fresh host; keep the trigger selector so
    // Close can still restore focus to the cell/header/row that opened it.
    host._wmReturnSelector = _drillReturnSelector;
  } else if (event) {
    // A clicked drill always records a return selector; an empty string means
    // close should still run the pending-return pass (heading fallback).
    host._wmReturnSelector = '';
  }
  clear(host);
  if (!node) {
    host.hidden = true;
    return;
  }
  host.append(node);
  host.hidden = false;
  // Remember the element that opened the drill so Close/Escape can return
  // focus to it (the trigger is usually the clicked button / th ancestor).
  try {
    const target = event && event.target;
    let trigger = target && typeof target.closest === 'function'
      ? target.closest('.matrix-cell-btn, th.matrix-row-clickable, th.matrix-hdr-clickable') : null;
    if (!trigger && target && typeof target.focus === 'function') trigger = target;
    if (trigger) host._wmReturnFocus = trigger;
    // The drill hash change re-renders the grid, replacing the clicked node; a
    // selector lets close/Escape find the matching row/reader button again.
    const ds = trigger && trigger.dataset;
    const cls = trigger && trigger.classList;
    // Some reduced DOMs have className but no classList; CSS.escape may be
    // absent too.  Both are guarded so focus return still works everywhere.
    const hasCls = (name) => (cls && typeof cls.contains === 'function')
      ? cls.contains(name)
      : String((trigger && trigger.className) || '').split(/\s+/).includes(name);
    const escSel = (value) => (typeof CSS !== 'undefined' && CSS && typeof CSS.escape === 'function')
      ? CSS.escape(String(value))
      : String(value).replace(/["\\]/g, '\\$&');
    if (ds && ds.rowIndex !== undefined && ds.colIndex !== undefined
        && hasCls('matrix-cell-btn')) {
      host._wmReturnSelector = `.matrix-cell-btn[data-row-index="${escSel(ds.rowIndex)}"]`
        + `[data-col-index="${escSel(ds.colIndex)}"]`;
    } else if (ds && ds.rowId !== undefined && ds.readerId !== undefined) {
      host._wmReturnSelector = `.matrix-cell-btn[data-row-id="${escSel(ds.rowId)}"]`
        + `[data-reader-id="${escSel(ds.readerId)}"]`;
    } else if (ds && ds.colIndex !== undefined
        && hasCls('matrix-hdr-clickable')) {
      host._wmReturnSelector = `th.matrix-hdr-clickable[data-col-index="${escSel(ds.colIndex)}"]`;
    } else if (ds && ds.readerId !== undefined
        && hasCls('matrix-hdr-clickable')) {
      host._wmReturnSelector = `th.matrix-hdr-clickable[data-reader="${escSel(ds.readerId)}"]`;
    } else if (ds && ds.rowIndex !== undefined
        && hasCls('matrix-row-clickable')) {
      host._wmReturnSelector = `th.matrix-row-clickable[data-row-index="${escSel(ds.rowIndex)}"]`;
    } else if (ds && ds.device !== undefined
        && hasCls('matrix-row-clickable')) {
      host._wmReturnSelector = `th.matrix-row-clickable[data-device="${escSel(ds.device)}"]`;
    }
    if (host._wmReturnSelector) {
      _drillReturnSelector = host._wmReturnSelector;
    }
  } catch {
    // Focus restoration is best-effort.
  }
  try {
    // P10: align the drill's top just below the sticky topbar.  The topbar
    // height varies with wrapping, so measure it when the DOM is available
    // and fall back to the CSS scroll-margin-top when it is not.
    if (typeof document !== 'undefined' && typeof document.querySelector === 'function') {
      const bar = document.querySelector('.topbar');
      const bottom = bar && typeof bar.getBoundingClientRect === 'function'
        ? Math.ceil(bar.getBoundingClientRect().bottom) : 0;
      if (bottom > 0 && host.style) host.style.scrollMarginTop = `${bottom + 10}px`;
    }
    // Bring the drill's heading into view below the bar instead of rendering
    // it under the header or ~900 px below the grid.
    if (typeof host.scrollIntoView === 'function') host.scrollIntoView({ block: 'start' });
  } catch {
    // Scrolling is best-effort: an environment without layout still shows it.
  }
  try {
    // dev.31 a11y: move focus into the dialog on open — the heading first,
    // then the Close button as a fallback, so activeElement is never BODY.
    const heading = _findHeading(node);
    const close = _findButton(node, 'Close');
    const target = (heading && typeof heading.focus === 'function') ? heading
      : (close && typeof close.focus === 'function') ? close : null;
    if (target) {
      if (target === heading && typeof heading.setAttribute === 'function'
          && !heading.getAttribute('tabindex')) {
        heading.setAttribute('tabindex', '-1');
      }
      target.focus();
    }
  } catch {
    // Focusing is best-effort: a host without focus support still shows the drill.
  }
}

// Swap the mounted drill card in place without re-running the open side
// effects (focus, scroll, return-selector): used when the published cell
// detail arrives after the synchronous first paint.
function _replaceDrillCard(host, node) {
  if (!host || host.hidden || !node) return;
  let hadFocus = false;
  try {
    const active = typeof document !== 'undefined' ? document.activeElement : null;
    hadFocus = Boolean(active && typeof host.contains === 'function' && host.contains(active));
  } catch {
    hadFocus = false;
  }
  clear(host);
  host.append(node);
  if (hadFocus) {
    try {
      const heading = _findHeading(node);
      const close = _findButton(node, 'Close');
      const target = (heading && typeof heading.focus === 'function') ? heading
        : (close && typeof close.focus === 'function') ? close : null;
      if (target) {
        if (target === heading && typeof heading.setAttribute === 'function'
            && !heading.getAttribute('tabindex')) {
          heading.setAttribute('tabindex', '-1');
        }
        target.focus();
      }
    } catch {
      // Focus restoration is best-effort.
    }
  }
}

// Lookups for the grid's "Now" column, from payloads the view already fetches:
// /devices (v3 DeviceEstimate[], or the legacy {device_id, name} shape) and the
// snapshot's group estimates.  Nothing is computed here, only indexed.
function _gridContext(devices, snapshot) {
  const nowById = new Map();
  const nameById = new Map();
  (Array.isArray(devices) ? devices : []).forEach((d) => {
    if (!d || typeof d !== 'object') return;
    const id = d.subject_id || d.device_id;
    if (!id) return;
    if (d.name) nameById.set(String(id), String(d.name));
    if (d.subject_id) nowById.set(String(id), d);
  });
  const groupById = new Map();
  const groups = snapshot && Array.isArray(snapshot.group_estimates) ? snapshot.group_estimates : [];
  groups.forEach((g) => { if (g && g.group_id) groupById.set(String(g.group_id), g); });
  return { nowById, nameById, groupById };
}

// A single in-flight matrix version poll, restarted on each render.  The token
// stops a stale timer from a previous (aborted) render from refetching.
// Tests may shorten the interval via window.__WM_MATRIX_POLL_MS.
//
// 15 s, not 5 s: this is only a mapping-version probe (a changed version
// triggers the real refetch), and the matrix view is rarely the active one on a
// wall panel.  At 5 s it was the single most frequent request the UI made to a
// constrained engine, for a value that changes when a user re-maps a device.
let _pollToken = 0;
const MATRIX_POLL_MS = (typeof window !== 'undefined' && window.__WM_MATRIX_POLL_MS)
  ? window.__WM_MATRIX_POLL_MS : 15000;

function _scheduleVersionPoll(signal) {
  const token = ++_pollToken;
  if (typeof window === 'undefined' || !window.setTimeout) return;
  const tick = async () => {
    if (token !== _pollToken || signal.aborted || state.view !== 'matrix') return;
    let status;
    try {
      status = await get('/status', signal);
    } catch {
      status = null;
    }
    if (token !== _pollToken || signal.aborted) return;
    if (status && matrixObserveVersion(status)) {
      // A new mapping version: refetch and repaint the whole view without
      // yanking the reader back to the top (dev.33 I3).
      render({ keepScroll: true });
      return;
    }
    window.setTimeout(tick, MATRIX_POLL_MS);
  };
  window.setTimeout(tick, MATRIX_POLL_MS);
}

// Parse a filter expression into structured filter keys.  A free-text token
// like "status:provisional" maps to the structured filter; plain words narrow
// by label via applyFilters's panel/circuit/reader matching.
function _parseFilters(text) {
  const out = {};
  const raw = String(text || '').trim();
  if (!raw) return out;
  for (const token of raw.split(/\s+/)) {
    const [key, value] = token.split(':', 2);
    if (!value) continue;
    const k = key.toLowerCase();
    if (['reader', 'status', 'category', 'identifiability', 'panel', 'subpanel', 'circuit', 'room', 'type'].includes(k)) {
      out[k] = value;
    } else if (k === 'unknown') {
      out.unknownOnly = String(value).toLowerCase() !== 'false';
    } else if (k === 'confidence') {
      out.confidence = Number(value) || 0;
    }
  }
  return out;
}

export {
  renderMatrix,
  matrixGridCard,
  matrixGeneratedStamp,
  matrixHeaderTable,
  matrixLegend,
};
