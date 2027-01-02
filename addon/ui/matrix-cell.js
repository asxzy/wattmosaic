/* ==========================================================================
   WattMosaic Engine panel — matrix-cell.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.
   ========================================================================== */

import { badge, card, clock, el, emptyState, get, kv, label, num, state, statusBadge, watts } from './core.js';
import { CATEGORIES, cellView, headerRows, mappingSummary, matrixConfidence, matrixContext } from './matrix-model.js';
import { absentReason } from './reasons.js';
import { annotationLabel, displayLabel, isStaleStoredEstimate, labelCounts, shortId, storedEstimateCellTooltip } from './labels.js';

// A version value (topology/mapping/reader config): numeric versions are not
// raw ids, so they read plainly as "v1386" / "v7" and the raw id stays in a
// hidden span revealed by the Raw IDs switch.  A non-numeric id keeps the
// raw-id hiding rule: a dash while Raw IDs is off, the raw value when on.
// Titles stay plain (never carry the raw id).
function _versionValue(raw) {
  if (raw === null || raw === undefined || String(raw) === '') return '—';
  const value = String(raw);
  const rawOn = Boolean(state && state.matrix && state.matrix.showRawIds);
  const digits = (() => {
    const m = /^v(\d+)$/i.exec(value) || /^[a-z][a-z0-9_]*-?(\d+)$/i.exec(value);
    return m ? m[1] : null;
  })();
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
}

function matrixTraceCard(trace, mapping) {
  const dbg = state.matrix;
  const rows = (trace || []).map((entry) =>
    el('div', { class: 'matrix-trace-row' }, [
      el('span', { class: 'matrix-trace-when' }, clock(new Date(entry.at).toISOString())),
      el('span', { class: 'matrix-trace-summary' }, String(entry.summary)),
    ]));
  const changed = dbg.lastChangedAt
    ? clock(new Date(dbg.lastChangedAt).toISOString()) : '—';
  return card('Matrix change trace', [
    kv([
      ['Changes observed', String(dbg.changeCount)],
      ['Last changed at', changed],
      ['Topology version', _versionValue((mapping && (mapping.topology_version || (mapping.versions || {}).topology_version_id)) || null)],
    ]),
    rows.length
      ? el('div', { class: 'matrix-trace' }, rows)
      : el('p', { class: 'stat-hint' }, 'No changes recorded yet.'),
  ], {
    foot: 'Debug mode: each entry is a distinct matrix projection observed this session. Refresh to sample again — the matrix is recomputed read-time from the engine’s current state.',
  });
}

// Apply the Matrix filter to the currently painted cards without a full
// re-render (so typing does not re-fetch /mapping). Rows and columns whose
// visible label / id / group text matches stay visible; a row is hidden only
// when none of its cells or its own label match.
function matrixApplyFilter() {
  const query = String(state.matrix.filter || '').trim().toLowerCase();
  // P1-10: the user-facing v3 grid filters too.  A structured token uses the
  // data-driven applyFilters path in the view; here plain words hide whichever
  // load/summary rows do not mention the query in a label, id or cell.
  const grid = document.querySelector('table.matrix-grid');
  if (grid) {
    const gridRows = [...grid.querySelectorAll('tbody tr')];
    const loadRows = gridRows.filter((row) => row.dataset && row.dataset.rowKind !== 'total');
    const matches = (row) => {
      if (!query) return true;
      const words = query.split(/\s+/).filter((w) => w && !/^[a-z_]+:/i.test(w));
      if (!words.length) return true;
      // Raw IDs off: match the visible text only (row ids are not in the DOM).
      const revealed = Boolean(state && state.matrix && state.matrix.showRawIds);
      const text = `${row.textContent || ''} ${(revealed && row.dataset && row.dataset.rowId) || ''}`.toLowerCase();
      return words.every((word) => text.includes(word));
    };
    gridRows.forEach((row) => { row.hidden = !matches(row); });
    const counter = document.getElementById('matrix-filter-count');
    if (counter) {
      const shown = gridRows.filter((row) => !row.hidden
        && row.dataset && (row.dataset.rowKind === 'device' || row.dataset.rowKind === 'group'
          || row.dataset.rowKind === 'component' || row.dataset.rowKind === 'unknown_profile')).length;
      // Keep the reader/cell counts from the unfiltered summary beside the
      // match count so a filter never hides them (dev.45).
      const base = String((counter.dataset && counter.dataset.base) || '');
      const tail = base.includes(' · ') ? ` · ${base.split(' · ').slice(1).join(' · ')}` : '';
      counter.textContent = query
        ? `${shown} of ${loadRows.length} rows match “${state.matrix.filter}”${tail}`
        : `${loadRows.length} loads shown${tail}`;
    }
    return;
  }
  const table = document.querySelector('table.matrix-pivot');
  if (!table) return;
  const bodyRows = [...table.querySelectorAll('tbody tr')];
  bodyRows.forEach((row) => {
    const own = (row.querySelector('th.matrix-pivot-device')?.textContent || '').toLowerCase();
    let visible = !query || own.includes(query);
    if (!visible) {
      const cells = [...row.querySelectorAll('td.matrix-pivot-cell')];
      visible = cells.some((cell) => {
        const label = cell.getAttribute('data-filter-text') || cell.textContent || '';
        return label.toLowerCase().includes(query);
      });
    }
    row.hidden = !visible;
  });
  // Hide reader columns when no visible row has a match in that column.
  if (query) {
    const headerCells = [...table.querySelectorAll('thead th.matrix-pivot-reader')];
    headerCells.forEach((th) => {
      const idx = [...th.parentElement.children].indexOf(th);
      const anyVisible = bodyRows.some((row) => {
        if (row.hidden) return false;
        const cell = row.querySelectorAll('td.matrix-pivot-cell')[idx - 1];
        if (!cell) return false;
        const label = cell.getAttribute('data-filter-text') || cell.textContent || '';
        return label.toLowerCase().includes(query);
      });
      const colVisible = anyVisible || (th.textContent || '').toLowerCase().includes(query);
      th.hidden = !colVisible;
      bodyRows.forEach((row) => {
        const cell = row.querySelectorAll('td.matrix-pivot-cell')[idx - 1];
        if (cell) cell.hidden = !colVisible;
      });
    });
  } else {
    // Clear any column hiding from a previous filter.
    [...table.querySelectorAll('thead th.matrix-pivot-reader')].forEach((th) => { th.hidden = false; });
    bodyRows.forEach((row) =>
      [...row.querySelectorAll('td.matrix-pivot-cell')].forEach((cell) => { cell.hidden = false; }));
  }
  const counter = document.getElementById('matrix-filter-count');
  if (counter) {
    const shown = bodyRows.filter((r) => !r.hidden).length;
    const base = String((counter.dataset && counter.dataset.base) || '');
    const tail = base.includes(' · ') ? ` · ${base.split(' · ').slice(1).join(' · ')}` : '';
    counter.textContent = query
      ? `${shown} of ${bodyRows.length} devices${tail}`
      : base;
  }
}

// Per-kind duplicate counts for the shared label maps, cached per map object
// so a re-render does not recount 28 device and 45 reader labels per cell.
const _LABEL_COUNTS = new WeakMap();
function _labelCountsFor(labels) {
  if (!labels || typeof labels !== 'object') return null;
  if (labels.counts) return labels.counts;
  let counts = _LABEL_COUNTS.get(labels);
  if (!counts) {
    counts = labelCounts({ devices: labels.devices, readers: labels.readers });
    _LABEL_COUNTS.set(labels, counts);
  }
  return counts;
}

// Resolve one id through the shared label maps carried on the context.  Returns
// null when no map is present, or when the map has no label for the id, so the
// caller keeps its own fallback (raw id or topology name).
function _labelFromMaps(kind, id, ctx, showRaw) {
  const labels = ctx && ctx.labels;
  if (!labels) return null;
  if (showRaw) return String(id);
  const counts = _labelCountsFor(labels);
  const text = displayLabel(kind, id, labels, { duplicates: counts });
  if (!text || text === String(id)) return null;
  return text;
}

// Human label for a device id: prefer the HA name from the projection, then a
// topology device node name, then the shared label map, then the raw id (never
// an invented placeholder).  Duplicate labels ("Plug" x3) carry a short-id
// suffix so two loads never read the same; the Raw IDs switch drops the label.
function matrixDeviceLabel(id, ctx, showRaw) {
  const name = ctx && ctx.deviceLabel ? ctx.deviceLabel[String(id)] : null;
  if (name && !showRaw) return name;
  if (name && showRaw) return `${name} · ${id}`;
  const mapped = _labelFromMaps('device', id, ctx, showRaw);
  if (mapped) return mapped;
  return String(id);
}

// Device-major pivot of the mapping matrix, built from the backend's additive
// axes: rows are the real devices (``devices``), columns the CT readers
// (``readers``).  CT ids therefore only ever appear as column headers, never
// as row labels.  Each cell shows a compact signal (status + observability +
// contribution) and carries its full detail in a hover/focus panel, reusing
// the cell-detail helpers below.  A non-identifiable cell shows "—" for its
// contribution, never an invented per-device watt.  Older backends without
// both axes fall back to the flat cell list.
function matrixPivotCard(mapping, ctx) {
  const data = mapping || {};
  const base = ctx || matrixContext(mapping, null);
  // Callers may hand over only ``{labels}`` (the shared label maps); the
  // topology lookups still come from the mapping payload itself so a partial
  // context never throws on ``readerPath``.
  const context = base && base.readerPath && base.deviceLabel ? base : { ...matrixContext(mapping, null), ...base };
  const showRaw = Boolean(state.matrix.showRawIds);
  const devices = Array.isArray(data.devices) ? data.devices : [];
  const readers = Array.isArray(data.readers) ? data.readers : [];
  if (!devices.length || !readers.length) return matrixCellsCard(mapping, ctx);

  const cells = Array.isArray(data.cells) ? data.cells : [];
  const byPair = new Map();
  cells.forEach((cell) => {
    const c = cell || {};
    byPair.set(`${c.device_id}|${c.reader_id}`, c);
  });

  const contributionOf = (c) => {
    const status = String(c.status || 'unknown');
    if (status.toLowerCase() === 'non_identifiable') return '—';
    const estimate = c.estimated_contribution_w;
    return estimate === null || estimate === undefined ? '—' : watts(estimate);
  };

  const detail = (c) => {
    const status = String(c.status || 'unknown');
    const low = c.min_contribution_w;
    const high = c.max_contribution_w;
    const bounds = (low === null || low === undefined) && (high === null || high === undefined)
      ? '—' : `${watts(low)} – ${watts(high)}`;
    const sources = (Array.isArray(c.sources_used) ? c.sources_used : [])
      .map((s) => String((s && s.source) || 'unknown'));
    return el('div', { class: 'matrix-pivot-detail' }, [
      el('div', { class: 'stat-label' }, 'Cell detail'),
      kv([
        ['Status', label(status)],
        ['How observed', label(c.observability || 'unknown')],
        ['Relation', c.relation_type ? label(c.relation_type) : '—'],
        ['Contribution', contributionOf(c)],
        ['Bounds', bounds],
        ['Evidence count', c.evidence_count === undefined || c.evidence_count === null
          ? '—' : String(c.evidence_count)],
        ['Model version', c.model_version === undefined || c.model_version === null
          ? '—' : `v${c.model_version}`],
        ['Topology version', _versionValue(c.topology_version)],
        ['Reader config', _versionValue(data.reader_configuration_version)],
        ['Sources used', sources.length ? sources.join(', ') : '—'],
        ['Unknown load', c.is_unknown_load ? badge('unknown load', 'warn') : '—'],
      ]),
      el('div', { class: 'stat-label', style: 'margin-top:8px' }, 'Confidence'),
      matrixConfidence(c.confidence),
    ]);
  };

  // Reader label: prefer the electrical circuit name from /topology/tree, then
  // the shared label map (/endpoints display name or /matrix column label, with
  // a short-id suffix for duplicate names), then the raw reader id.
  const readerLabel = (reader) => {
    if (showRaw) return String(reader);
    const path = context.readerPath[String(reader)];
    if (path && path.circuit) return String(path.circuit);
    return _labelFromMaps('reader', reader, context, false) || String(reader);
  };
  // dev.31: tooltips never expose a raw engine id while Raw IDs is off.  The
  // rendered label is always a human name; the raw id stays in dataset / the
  // quiet hidden span and becomes a title again only when Raw IDs is on.
  const readerTitle = (reader) => (showRaw ? String(reader) : readerLabel(reader));
  const deviceTitle = (device) => {
    const plain = matrixDeviceLabel(device, context, false);
    return showRaw ? `${plain} · ${device}` : plain;
  };
  // The header is a STACK: one row for the panel/group level, one for the
  // circuit/reader level, instead of a single flat line of opaque ids.  Each
  // column keeps its reader id in dataset so cells still line up by index.
  const panelRow = el('tr', { class: 'matrix-hdr-panel' }, [
    el('th', { class: 'matrix-pivot-corner', rowspan: '2' }, 'Device / circuit'),
    ...readers.map((reader, col) => {
      const path = context.readerPath[String(reader)];
      const group = path && (path.panel || path.group) ? String(path.panel || path.group) : '';
      return el('th', {
        class: 'matrix-hdr-group', dataset: { col: String(col), ...(showRaw ? { reader: String(reader) } : {}) },
        title: group || 'Reader grouped under no published panel',
      }, group || '—');
    }),
  ]);
  const circuitRow = el('tr', { class: 'matrix-hdr-circuit' },
    readers.map((reader, col) => el('th', {
      class: 'matrix-pivot-reader', dataset: { col: String(col), ...(showRaw ? { reader: String(reader) } : {}) },
      title: readerTitle(reader),
    }, readerLabel(reader)))
  );
  const header = [panelRow, circuitRow];
  const pivotBase = `${devices.length} load row${devices.length === 1 ? '' : 's'} · ${readers.length} reader${readers.length === 1 ? '' : 's'} · ${cells.length} cell${cells.length === 1 ? '' : 's'}`;

  const bodyRows = devices.map((device, row) => el('tr', {}, [
    el('th', {
      class: 'matrix-pivot-device', scope: 'row',
      dataset: { row: String(row), ...(showRaw ? { device: String(device) } : {}) },
      title: deviceTitle(device),
    }, matrixDeviceLabel(device, context, showRaw)),
    ...readers.map((reader, col) => {
      const c = byPair.get(`${device}|${reader}`);
      const plainReader = (() => {
        const path = context.readerPath[String(reader)];
        if (path && path.circuit) return String(path.circuit);
        return _labelFromMaps('reader', reader, context, false) || '';
      })();
      const plainDevice = (() => {
        const name = context.deviceLabel ? context.deviceLabel[String(device)] : null;
        if (name) return String(name);
        return _labelFromMaps('device', device, context, false) || '';
      })();
      const filterText = showRaw
        ? `${plainDevice} ${readerLabel(reader)} ${reader}`
        : `${plainDevice} ${plainReader}`.trim();
      const cellDataset = { row: String(row), col: String(col), filterText, ...(showRaw ? { device: String(device), reader: String(reader) } : {}) };
      if (!c) {
        return el('td', {
          class: 'matrix-pivot-cell matrix-pivot-empty',
          dataset: cellDataset,
          title: `No mapping for ${deviceTitle(device)} / ${readerLabel(reader)}`,
        }, '—');
      }
      return el('td', {
        class: 'matrix-pivot-cell', tabindex: '0',
        dataset: cellDataset,
        title: `${label(c.status || 'unknown')} · ${label(c.observability || 'unknown')}`,
      }, [
        el('span', { class: 'matrix-pivot-signal' }, [
          statusBadge(String(c.status || 'unknown')),
          el('span', { class: 'matrix-pivot-obs' }, label(c.observability || 'unknown')),
          el('span', { class: 'matrix-pivot-watt' }, contributionOf(c)),
        ]),
        detail(c),
      ]);
    }),
  ]));

  return card('Mapping matrix — device × reader', [
    el('div', { class: 'matrix-filter-count', id: 'matrix-filter-count', dataset: { base: pivotBase } }, pivotBase),
    el('div', { class: 'table-wrap matrix-pivot-wrap' }, [
      el('table', { class: 'data matrix-pivot' }, [
        el('thead', {}, header),
        el('tbody', {}, bodyRows),
      ]),
    ]),
  ], {
    foot: 'Rows are real devices, labelled with their Home Assistant names; columns are CT readers grouped by electrical panel/circuit. The header is a stack: panel above circuit. Hover or focus a cell for its full detail — bounds, confidence and provenance are the engine’s published values, never an invented per-device watt.',
  });
}

// The short reason beside a blank Estimate in the cell-detail table: the
// same facts ``absentReason`` uses (non-identifiable, stale, unknown model),
// falling back to the documented "reason not reported".
function _absentReasonForCellsRow(cell) {
  const c = cell || {};
  const status = String(c.status || '').toLowerCase();
  return absentReason('card', {
    identifiability: status === 'non_identifiable' ? 'non_identifiable' : c.identifiability,
    stale: c.stale === true || Boolean(c.stale_reason),
    stale_reason: c.stale_reason || null,
    model_validity: c.model_validity,
    confidence_tier: c.confidence_tier,
  });
}

// GET /api/v1/mapping -> {cells:[...], coverage:{counts, ...}, ...}.  Richer
// than the overview's compact card: it exposes every field the cell publishes
// so a person can audit the mapping cell by cell.  A non-identifiable cell has
// bounds but no point estimate, rendered "—" and never a fabricated watt.
function _cellsMappingField(c, key, fallback = null) {
  const direct = c[key];
  if (direct !== undefined && direct !== null) return direct;
  const mapping = c.mapping && typeof c.mapping === 'object' ? c.mapping : {};
  return mapping[key] !== undefined && mapping[key] !== null ? mapping[key] : fallback;
}

// Accept both the legacy /mapping cell shape and a v3 MatrixPayload cell
// (``row_id``/``reader_id``/``mapping``/``power``/``provenance``), so the same
// readout table names a live payload through the shared label maps.
function matrixCellsCard(mapping, ctx) {
  const data = mapping || {};
  const base = ctx || matrixContext(mapping, null);
  const context = base && base.readerPath && base.deviceLabel
    ? base : { ...matrixContext(mapping, null), ...base };
  const showRaw = Boolean(state.matrix.showRawIds);
  const cells = Array.isArray(data.cells) ? data.cells : [];
  const rows = cells.map((cell) => {
    const c = cell || {};
    const power = c.power && typeof c.power === 'object' ? c.power : {};
    const powerBounds = power.bounds && typeof power.bounds === 'object' ? power.bounds : {};
    const prov = c.provenance && typeof c.provenance === 'object' ? c.provenance : {};
    const identifiability = String(c.identifiability || '').toLowerCase();
    const status = String(_cellsMappingField(c, 'status', power.measurement_status || 'unknown'));
    const nonIdentifiable = status.toLowerCase() === 'non_identifiable'
      || identifiability === 'non_identifiable';
    const legacyEstimate = c.estimated_contribution_w;
    const estimate = legacyEstimate !== undefined && legacyEstimate !== null
      ? legacyEstimate : power.estimated_power_w;
    const contribution = nonIdentifiable || estimate === null || estimate === undefined
      ? '—'
      : watts(estimate);
    const low = c.min_contribution_w !== undefined && c.min_contribution_w !== null
      ? c.min_contribution_w : powerBounds.lower_w;
    const high = c.max_contribution_w !== undefined && c.max_contribution_w !== null
      ? c.max_contribution_w : powerBounds.upper_w;
    const bounds = (low === null || low === undefined) && (high === null || high === undefined)
      ? '—'
      : `${watts(low)} – ${watts(high)}`;
    const sourcesRaw = Array.isArray(c.sources_used) ? c.sources_used
      : (Array.isArray(prov.sources_used) ? prov.sources_used : []);
    const sources = sourcesRaw
      .map((s) => String((s && s.source) || 'unknown'));
    const deviceId = c.device_id || c.row_id || null;
    const readerId = c.reader_id || null;
    return el('tr', {}, [
      el('td', {}, deviceId
        ? matrixDeviceLabel(deviceId, context, showRaw) : '—'),
      el('td', {}, readerId
        ? (showRaw ? String(readerId) : (_labelFromMaps('reader', readerId, context, false) || String(readerId)))
        : '—'),
      el('td', {}, statusBadge(status)),
      el('td', {}, contribution === '—'
        ? el('span', { class: 'matrix-cells-reason' }, _absentReasonForCellsRow(c))
        : '—'),
      el('td', {}, label(_cellsMappingField(c, 'observability', c.observability || 'unknown'))),
      el('td', {}, _cellsMappingField(c, 'relation_type', c.relation_type)
        ? label(_cellsMappingField(c, 'relation_type', c.relation_type)) : '—'),
      el('td', { class: 'num' }, contribution),
      el('td', { class: 'num' }, bounds),
      el('td', {}, matrixConfidence(c.confidence)),
      el('td', { class: 'num' },
        c.evidence_count === undefined || c.evidence_count === null
          ? '—' : String(c.evidence_count)),
      el('td', {}, sources.length ? sources.join(', ') : '—'),
      el('td', {}, (c.model_version === undefined || c.model_version === null)
        ? (prov.model_version_id ? String(prov.model_version_id) : '—')
        : `v${c.model_version}`),
      el('td', {}, _versionValue(c.topology_version || prov.topology_version_id)),
      el('td', {}, c.is_unknown_load ? badge('unknown load', 'warn') : '—'),
    ]);
  });

  const coverage = (data.coverage && data.coverage.counts) || {};
  const byStatus = coverage.by_status || {};
  const byCardinality = coverage.by_cardinality || {};
  const summaryRows = [
    ['Reader config version', _versionValue(data.reader_configuration_version)],
    ['Matrix topology version', _versionValue(data.topology_version || (data.versions || {}).topology_version_id)],
    ['Cells', String(coverage.cell_count === undefined ? cells.length : coverage.cell_count)],
    ['Unknown loads', String(coverage.unknown_load_count === undefined ? 0 : coverage.unknown_load_count)],
    ...Object.keys(byStatus).sort().map((key) => [`Status: ${label(key)}`, String(byStatus[key])]),
    ...Object.keys(byCardinality).sort().map((key) => [`Relation: ${label(key)}`, String(byCardinality[key])]),
  ];

  const body = rows.length
    ? el('div', {}, [
        el('div', { class: 'table-wrap' }, [
          el('table', { class: 'data matrix-cells' }, [
            el('thead', {}, el('tr', {}, [
              el('th', {}, 'Device'),
              el('th', {}, 'Reader'),
              el('th', {}, 'Status'),
              el('th', {}, 'Why no estimate'),
              el('th', {}, 'How observed'),
              el('th', {}, 'Relation'),
              el('th', { class: 'num' }, 'Estimate'),
              el('th', { class: 'num' }, 'Bounds'),
              el('th', {}, 'Confidence'),
              el('th', { class: 'num' }, 'Evidence'),
              el('th', {}, 'Sources used'),
              el('th', {}, 'Model'),
              el('th', {}, 'Topology'),
              el('th', {}, 'Marker'),
            ])),
            el('tbody', {}, rows),
          ]),
        ]),
        el('div', { class: 'mapping-coverage', style: 'margin-top:14px' }, [
          el('div', { class: 'stat-label' }, 'Coverage'),
          kv(summaryRows),
        ]),
      ])
    : emptyState(
        'No mapping cells',
        'The engine has not derived a device/reader mapping matrix yet.'
      );
  return card('Mapping matrix — cell detail', [body], {
    foot: 'Each row is one device↔reader relation as published by the engine. A non-identifiable cell carries a range, not an invented per-device watt; confidence dimensions stay separate, never blended.',
  });
}

/* --- U1 — v3 matrix header, cells and legend --------------------------- *
 * The nested L0–L4 header is built ONLY from the K05 column tree.  One <tr>
 * per level, one <th> per node at that level, and colSpan from the pure
 * model.  Σ colSpan per level equals the number of reader leaves (AT-12).
 * ---------------------------------------------------------------------- */

// One <tr> per header level (L0–L4), one <th> per node at that level, with
// colSpan from the pure model.  ``lead`` cells (the grid's frozen identity
// columns) are prepended to the first row and span every level.
function matrixHeaderRowEls(columns, lead, onReaderClick, showRawIds = false) {
  const rows = headerRows(columns);
  const clickableReader = typeof onReaderClick === 'function';
  const showRaw = showRawIds === true;
  return rows.map((row, idx) => {
    let leafIndex = 0;
    return el('tr', { dataset: { level: row.level } }, [
    ...(idx === 0 && Array.isArray(lead) ? lead : []),
    ...row.cells.map((cell) => {
      const colIndex = leafIndex;
      leafIndex += Math.max(1, Number(cell.colSpan) || 1);
      const chips = (Array.isArray(cell.annotations) ? cell.annotations : [])
        .map((a) => {
          const plain = annotationLabel(a && a.kind, a && a.label);
          return el('span', {
            class: 'matrix-anno',
            title: plain,
            dataset: { kind: String((a && a.kind) || '') },
          }, plain);
        });
      // HB §19.1: a leaf shows its readable name and, when different, its id.
      // Two smart-plug leaves publish the owner's name plus the device hex
      // ("Plug 2b1a…"); the header reads like the Devices cards instead:
      // "Plug (plug_2b1a…)" with the full raw id only in the quiet span.
      const isReader = cell.kind === 'reader' && cell.readerId;
      const hasReader = Boolean(cell.readerId);
      // dev.32 H3: synthetic spanning cells carry the same raw Plug <hex>
      // label as the leaf; convert it to the same short plain name so no
      // header title/aria leaks the full raw id with Raw IDs off.
      const rawPlug = /^Plug [0-9a-f]{8,}$/i.test(String(cell.label || ''));
      const humanLabel = hasReader && rawPlug
        ? `Plug (${shortId(cell.readerId)})`
        : cell.label;
      const showId = hasReader && cell.readerId !== humanLabel;
      const clickable = Boolean(isReader && clickableReader);
      const titleText = rawPlug && showRaw ? String(cell.label || cell.readerId) : String(humanLabel);
      const props = {
        class: `matrix-hdr-${row.level.toLowerCase()}${cell.synthetic ? ' matrix-hdr-span' : ''}${clickable ? ' matrix-hdr-clickable' : ''}`,
        colspan: String(cell.colSpan),
        scope: 'colgroup',
        dataset: {
          level: row.level,
          kind: cell.kind,
          colIndex: String(colIndex),
          ...(showRaw ? { nodeId: cell.nodeId, reader: cell.readerId || '' } : {}),
        },
        // A human title only; the raw id stays the quiet secondary span.
        title: titleText,
      };
      if (clickable) {
        props.role = 'button';
        props['aria-label'] = `Reader column: ${humanLabel}`;
        // dev.33 I5: pass the event so the drill can remember which reader
        // header invoked it and return focus there on Close/Escape.
        props.onclick = (e) => onReaderClick(String(cell.readerId), e);
        props.onkeydown = (e) => {
          if (e && (e.key === 'Enter' || e.key === ' ')) onReaderClick(String(cell.readerId), e);
        };
        props.tabindex = '0';
      }
      return el('th', props, [
        // The readable label is the visible header; the raw id is a separate,
        // secondary line (never a "LABEL · RAW_ID" run-on and never uppercase;
        // in-page matching and AT-12 still find the id here).
        el('span', { class: 'matrix-hdr-label' }, cell.synthetic ? '' : humanLabel),
        // The raw id stays in the DOM for the Raw IDs switch and AT-12; off
        // it is hidden, never visible while the control reads "off".
        showId ? el('span', { class: 'matrix-hdr-raw', hidden: !showRaw }, cell.readerId) : null,
        ...chips,
      ]);
    }),
    ]);
  });
}

// Render the nested column header as a DOM <table> with one thead row per
// level.  Exposed for the AT-12 acceptance test which inspects the DOM; the
// grid itself puts the same rows straight into its own <thead>.
function matrixHeaderTable(columns) {
  return el('table', { class: 'data matrix-grid-header' }, [
    el('thead', {}, matrixHeaderRowEls(columns)),
  ]);
}

// The legend lists all eight categories with their distinct text + glyph,
// never relying on colour alone (HB §19.3).
function matrixLegend() {
  return el('div', { class: 'matrix-legend' }, CATEGORIES.map((c) =>
    el('span', {
      class: `matrix-legend-item matrix-cat-${c.category}`,
      dataset: { category: c.category },
      title: c.text,
    }, [
      el('span', { class: 'matrix-legend-glyph' }, c.glyph),
      el('span', { class: 'matrix-legend-text' }, c.text),
    ])
  ));
}

// The engine facts behind a cell with no number, so ``absentReason`` can say
// why in one short line beside the em dash.  Absent facts stay absent rather
// than guessed; the reason falls back to the documented "reason not reported".
function _cellAbsentContext(cell, view) {
  const c = cell || {};
  const v = view || {};
  const power = c.power || {};
  const mapping = c.mapping || {};
  const bounds = power.bounds || {};
  return {
    identifiability: c.identifiability,
    group_id: c.group_id,
    stale: c.stale === true || Boolean(c.stale_reason) || Boolean(c.stale_sample),
    stale_reason: c.stale_reason || c.stale_sample || null,
    model_validity: c.model_validity,
    confidence_tier: c.confidence_tier,
    evidence_tier: c.evidence_tier,
    has_model: c.has_model,
    mapping_status: v.mappingStatus || mapping.mapping_status,
    observability: v.observability || mapping.observability,
    has_bounds: bounds.lower_w !== undefined || bounds.lower_w !== null
      || bounds.upper_w !== undefined || bounds.upper_w !== null,
  };
}

// A short human reason beside a missing value.  Mapping status fills the
// engine-silent case only where it is an obvious fact (conflicted, retired);
// everything else falls through to "reason not reported".
function _absentReasonForCell(cell, view) {
  const ctx = _cellAbsentContext(cell, view);
  const direct = absentReason('matrix', ctx);
  if (direct !== 'reason not reported') return direct;
  if (String(ctx.mapping_status || '').toLowerCase() === 'conflicted') {
    return 'mapping is conflicted';
  }
  if (String(ctx.mapping_status || '').toLowerCase() === 'retired') {
    return 'mapping is retired';
  }
  if (String(ctx.observability || '').toLowerCase() === 'not_observable') {
    return 'not observable on this reader';
  }
  return direct;
}

// A compact cell (DEC-29): glyph + value (or the interval when there is no
// point), the category text, then mapping status · observability · matched
// events and the evidence age (HB §19.3).  The rest lives in the drill-down.
// When no number is available the cell also carries its short absent reason.
function matrixCompactCell(cell) {
  const view = cellView(cell);
  const hasValue = view.value !== '—';
  const primary = hasValue ? view.value : (view.interval || '—');
  const events = view.matchedEvents
    ? `${view.matchedEvents} event${view.matchedEvents === 1 ? '' : 's'}` : '';
  const offTree = Boolean(cell && cell.off_tree === true);
  const meta = offTree ? '' : [mappingSummary(view), events].filter(Boolean).join(' · ');
  const reason = offTree
    ? 'Not in the active topology'
    : (hasValue ? '' : _absentReasonForCell(cell, view));
  const staleStored = hasValue && !offTree && isStaleStoredEstimate(cell);
  const staleTip = staleStored ? storedEstimateCellTooltip(cell) : null;
  const tip = [
    view.text,
    offTree ? 'Not in the active topology' : 'Reader-level measurement (what this reader sees)',
    meta,
    reason && !offTree ? `No estimate: ${reason}` : '',
    view.relation ? `Relation: ${label(view.relation)}` : '',
    view.interval ? `Interval: ${view.interval}` : '',
    staleTip || '',
    view.confidence !== '—' ? `Confidence ${view.confidence} (dimensions assessed; not a probability)` : '',
    view.age !== '—' ? `Last evidence ${view.age}` : '',
  ].filter(Boolean).join('\n');
  return el('span', {
    class: `matrix-cell-compact matrix-cat-${view.category}${offTree ? ' matrix-cell-off-tree' : ''}`,
    dataset: { category: view.category, ...(offTree ? { offTree: 'true' } : {}) },
    title: tip,
  }, [
    el('span', { class: 'matrix-cell-line' }, [
      el('span', { class: 'matrix-cell-glyph' }, view.glyph),
      el('span', { class: `matrix-cell-value${hasValue ? '' : ' matrix-cell-value-none'}` }, primary),
      hasValue && view.interval ? el('span', { class: 'matrix-cell-interval' }, view.interval) : null,
      el('span', { class: 'matrix-cell-confidence' }, view.confidence),
    ]),
    el('span', { class: 'matrix-cell-text' }, view.text),
    reason ? el('span', { class: 'matrix-cell-reason' }, reason) : null,
    staleStored ? el('span', { class: 'matrix-cell-stale-hint' }, 'stored, not fresh') : null,
    meta ? el('span', { class: 'matrix-cell-meta' }, meta) : null,
    el('span', { class: 'matrix-cell-age' }, view.age),
  ]);
}

export {
  matrixTraceCard,
  matrixApplyFilter,
  matrixDeviceLabel,
  matrixPivotCard,
  matrixCellsCard,
  matrixHeaderTable,
  matrixHeaderRowEls,
  matrixLegend,
  matrixCompactCell
};
