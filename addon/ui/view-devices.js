/* ==========================================================================
   WattMosaic Engine panel — view-devices.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.
   ========================================================================== */

import { absentNextStep, absentReason, estimateCounts, identifiedOffReason, renderStatusBanner, statusBanner } from './reasons.js';
import { TIER_ORDER, ago, badge, card, clear, clock, copyWithFallback, describeError, duration, el, emptyState, fetchDevice, get, kWh, kv, label, notify, num, percent, post, sourceTone, statCard, state, statusBadge, tierBadge, tierInfo, titleCase, toneFor, watts } from './core.js';
import { CASE_ONLY_NOTE, NOT_REPORTING_TEXT, boundsText, buildLabelMaps, caseOnlyDuplicates, deviceCellFacts, deviceCellsFor, deviceEntries, deviceEstimate, deviceLabelMap, displayLabel, endpointEntityIds, evidenceReaderLabel, labelCounts, lookAlikeDuplicates, parseStaleSources, placedDeviceIds, readerFreshness, readerLabelMap, readerLossMessage, readerReporting, readerScopeAllowed, shortId, staleForReaders, storedEstimateCaveat } from './labels.js';

/* --- Devices ---------------------------------------------------------- */

// Raw engine ids are auditing detail: hidden by default (still in the DOM and
// in the element title tooltip) and revealed by the shared Raw IDs switch.
const _showRawIds = () => Boolean(state && state.matrix && state.matrix.showRawIds);

function _rawIdSpan(raw) {
  const value = String(raw);
  const rawOn = _showRawIds();
  return el('span', { class: 'raw-id', title: rawOn ? value : undefined, hidden: !rawOn }, value);
}

// A plain-name wrapper title: the human label when Raw IDs is off, the raw
// engine id only once the Raw IDs switch is on.
function _rawTitle(plain, raw) {
  return _showRawIds() ? String(raw) : String(plain);
}

// The plain label for a model version / model-set id: the version number when
// the id carries one, otherwise the short audit id.  Never the raw id itself.
function _versionPlainLabel(raw) {
  const value = String(raw);
  const m = /-(\d+)$/.exec(value);
  return m ? `v${m[1]}` : (shortId(value) || '—');
}

// Look-alike note text: case-only (existing wording), spacing/word-break, or
// prefix-word pairs ("Cybertruck" / "CyberTruck Beast").  Never renames.
function _lookAlikeNoteText(alikes) {
  const pairs = [
    ...((alikes && alikes.devices) || []),
    ...((alikes && alikes.readers) || []),
  ];
  const caseNames = new Set();
  const other = new Set();
  for (const pair of pairs) {
    if (!pair || !Array.isArray(pair.names)) continue;
    if (pair.kind === 'case') for (const n of pair.names) caseNames.add(String(n));
    else other.add(pair.names.slice().sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase())).join(' / '));
  }
  const parts = [];
  if (caseNames.size) parts.push(`${CASE_ONLY_NOTE} (${[...caseNames].sort().join(', ')})`);
  if (other.size) parts.push(`Look-alike names (${[...other].sort().join('; ')}) — each card shows its Home Assistant entity`);
  return parts.length ? parts.join(' · ') : null;
}


// The Devices tab reads the v3 DeviceEstimate list plus the active Matrix rows
// (the load list and its human labels) and the endpoint list.  Every request is
// tolerant: an older engine without /matrix still shows the estimates it has.
async function renderDevices(root, signal) {
  const [devices, matrix, endpoints, health, status, snapshot, diagnostics, tree] = await Promise.all([
    get('/devices', signal).catch(() => []),
    get('/matrix', signal).catch(() => null),
    get('/endpoints', signal).catch(() => null),
    get('/health', signal).catch(() => null),
    get('/status', signal).catch(() => null),
    get('/snapshot', signal).catch(() => null),
    // One /diagnostics per Devices render: it names each load's active learned
    // model (version) without a /models/{id} request per card.
    get('/diagnostics', signal).catch(() => null),
    // Item 190: the active topology tree decides which rows are placed.
    // Tolerated as null so an engine without the route keeps the raw list.
    get('/topology/tree', signal).catch(() => null),
  ]);
  if (signal.aborted) return;
  // Item 190: device/component rows not in the active topology tree are
  // neutralised before cards and counts are built; placed rows are unchanged.
  const placed = placedDeviceIds(tree);
  // Dev.46: a stale reader's last stored value is not fresh.  Both the matrix
  // and snapshot publish stale_sources; read both shapes (never invent one).
  const staleMap = parseStaleSources([
    ...(snapshot && Array.isArray(snapshot.stale_sources) ? snapshot.stale_sources : []),
    ...(matrix && Array.isArray(matrix.stale_sources) ? matrix.stale_sources : []),
  ]);
  const entries = deviceEntries(devices, matrix, endpoints, placed, staleMap, snapshot);
  // Dev.65 (F2): stairs card/page scene parity.  A placed shared row can carry
  // the honest flat reason while its newest stored record is a scene step.
  // Fetch the records for those rows only and let the newest record set the
  // scene flag on the card entry; plain shared rows stay shared.
  const sharedForScene = entries.filter((e) => e && !e.off_tree
    && (String(e.unavailable_reason || '') === 'shared_ct_mapping_unconfirmed'
      || String(e.unavailable_reason || '') === 'negative_estimate')
    && e.is_scene_estimate !== true);
  if (sharedForScene.length) {
    const recordLists = await Promise.all(sharedForScene.map((e) =>
      get(`/devices/${encodeURIComponent(String(e.id))}/records`, signal).catch(() => null)));
    if (signal.aborted) return;
    sharedForScene.forEach((entry, i) => {
      const recs = Array.isArray(recordLists[i]) ? recordLists[i] : [];
      if (!recs.length) return;
      const ordered = recs.map((r, idx) => ({
        r, idx, t: r && (r.created_at ?? r.timestamp ?? r.updated_at)
          ? Date.parse(String(r.created_at ?? r.timestamp ?? r.updated_at)) : NaN,
      })).sort((a, b) => {
        const ta = Number.isFinite(a.t) ? a.t : -Infinity;
        const tb = Number.isFinite(b.t) ? b.t : -Infinity;
        return tb !== ta ? tb - ta : b.idx - a.idx;
      });
      const top = ordered[0].r || {};
      const est = top.estimate && typeof top.estimate === 'object' ? top.estimate : {};
      const scene = top.is_scene_estimate === true || est.is_scene_estimate === true
        || String(top.unavailable_reason || est.unavailable_reason || '') === 'multi_light_scene';
      if (scene) entry.is_scene_estimate = true;
    });
  }
  const caseMaps = buildLabelMaps(matrix, endpoints);
  const entityMap = endpointEntityIds(endpoints);
  const cardOptions = { entityMap, diagnostics };
  state.lastDevices = entries;
  devicesExpanded = false;

  root.append(
    el('div', { class: 'page-head' }, [
      el('div', {}, [
        el('h1', {}, 'Devices'),
        el('p', { class: 'lede' },
          placed && placed.size
            ? 'Loads the engine knows, with their latest estimate, evidence grade and measurement source. Rows not placed on the active topology are marked and never shown as confirmed.'
            : 'Every load in the active topology with its latest estimate, evidence grade and measurement source.'),
      ]),
    ])
  );

  const banner = _devicesStatusBanner(health, status, snapshot);
  if (banner) root.append(banner);

  if (!entries.length) {
    root.append(
      emptyState(
        'No devices in the topology',
        'The engine has no devices to disaggregate. Map CTs and devices in the WattMosaic integration; the active topology is used automatically as soon as devices appear.',
        { action: el('a', { class: 'btn btn-primary', href: '#/topology' }, 'View topology') }
      )
    );
    return;
  }

  const summary = deviceSummary(entries, placed);
  root.append(summary);
  root.append(deviceToolbar(entries, cardOptions));
  const noteText = _lookAlikeNoteText(lookAlikeDuplicates(caseMaps)) || _caseOnlyNoteText(
    [...(caseOnlyDuplicates(caseMaps).devices || []), ...(caseOnlyDuplicates(caseMaps).readers || [])]);
  // The combined look-alike note already includes the case-only wording.
  if (_lookAlikeNoteText(lookAlikeDuplicates(caseMaps))) {
    root.append(el('p', { class: 'stat-hint case-only-note' }, _lookAlikeNoteText(lookAlikeDuplicates(caseMaps))));
  } else if (noteText) {
    root.append(el('p', { class: 'stat-hint case-only-note' }, noteText));
  }

  const container = el('div', { class: 'device-grid', id: 'device-grid' });
  root.append(container);
  paintDeviceGrid(container, entries, cardOptions);
}

// Count one entry per topology load.  v3 estimates carry ``status``/``method``
// and the adapter maps them to the panel's source vocabulary; a legacy
// ``latest_result.source`` is read the same way.  A matrix row with no
// estimate has no source and counts as unknown.
// CASE-ONLY duplicates: the owner's two entities differ only by letter case
// ("Cybertruck" vs "cybertruck").  Never rename them; show one plain note.
function _caseOnlyNoteText(pairs) {
  const names = new Set();
  for (const pair of pairs || []) {
    if (pair && Array.isArray(pair.labels)) {
      for (const l of pair.labels) names.add(String(l));
    }
  }
  return names.size ? `${CASE_ONLY_NOTE} (${[...names].sort().join(', ')})` : null;
}

function _caseOnlyNote(maps) {
  if (!maps) return null;
  const pairs = caseOnlyDuplicates(maps);
  const text = _caseOnlyNoteText([...(pairs.devices || []), ...(pairs.readers || [])]);
  return text ? el('p', { class: 'stat-hint case-only-note' }, text) : null;
}

function deviceSummary(devices, placed = null) {
  const totals = { measured: 0, inferred: 0, modelled: 0, prior: 0, unknown: 0 };
  const list = Array.isArray(devices) ? devices : [];
  for (const raw of list) {
    const d = raw && raw.adapted ? raw : deviceEstimate(raw);
    const source = d.source;
    switch (source) {
      case 'direct_measured': totals.measured += 1; break;
      case 'inferred': totals.inferred += 1; break;
      case 'model_estimated': totals.modelled += 1; break;
      case 'configured_prior': totals.prior += 1; break;
      default: totals.unknown += 1;
    }
  }
  // Item 190 / dev.41: the Devices total is every known load the API lists
  // (measured, placed-but-not-yet-estimated and known-unplaced), and the
  // hint splits the placed rows from the unplaced ones so the numbers
  // reconcile with Topology.
  const placedSet = placed && typeof placed.has === 'function' && placed.size ? placed : null;
  const total = list.length;
  const placedCount = placedSet
    ? list.filter((raw) => placedSet.has(String(raw && raw.id))).length
    : total;
  const unplacedCount = Math.max(0, total - placedCount);
  const placedUnknown = placedSet
    ? list.filter((raw) => {
        const d = raw && raw.adapted ? raw : deviceEstimate(raw);
        const source = d.source;
        const unknownSource = source !== 'direct_measured' && source !== 'inferred'
          && source !== 'model_estimated' && source !== 'configured_prior';
        return unknownSource && placedSet.has(String(d.id));
      }).length
    : null;
  const unplacedUnknown = placedUnknown === null
    ? null
    : Math.max(0, totals.unknown - placedUnknown);
  const notEstimatedHint = 'A learned model can exist before a device has a number.'
    + (placedSet && totals.unknown
      ? ` ${placedUnknown} placed load${placedUnknown === 1 ? '' : 's'} await an estimate; ${unplacedUnknown} are not placed yet.`
      : '');
  return el('div', { class: 'grid cols-5', style: 'margin-bottom:16px' }, [
    statCard('Devices', String(total), {
      hint: placedSet
        ? `${total} load${total === 1 ? '' : 's'} · ${placedCount} placed · ${unplacedCount} unplaced`
        : 'In the active topology',
    }),
    statCard('Direct measured', String(totals.measured), {
      hint: 'Own CT',
      tone: totals.measured ? 'ok' : null,
    }),
    statCard('Inferred', String(totals.inferred), {
      hint: 'Solved from shared CTs',
      tone: totals.inferred ? 'accent' : null,
    }),
    statCard('Model / prior', String(totals.modelled + totals.prior), {
      hint: 'No direct evidence',
      tone: totals.modelled + totals.prior ? 'warn' : null,
    }),
    statCard('Not yet estimated', String(totals.unknown), {
      hint: notEstimatedHint,
      tone: totals.unknown ? 'bad' : null,
    }),
  ]);
}

function deviceToolbar(devices, options = null) {
  const search = el('input', {
    type: 'search',
    placeholder: 'Filter by name or id…',
    value: state.devicesFilter,
    'aria-label': 'Filter devices',
    oninput: (event) => {
      state.devicesFilter = event.target.value;
      paintDeviceGrid(document.getElementById('device-grid'), devices, options);
    },
  });

  const sort = el(
    'div',
    { class: 'segmented', role: 'group', 'aria-label': 'Sort devices' },
    [
      ['power', 'Power'],
      ['name', 'Name'],
      ['tier', 'Evidence'],
    ].map(([key, text]) =>
      el('button', {
        type: 'button',
        'aria-pressed': String(state.devicesSort === key),
        onclick: (event) => {
          state.devicesSort = key;
          for (const btn of event.currentTarget.parentNode.children) {
            btn.setAttribute('aria-pressed', String(btn.textContent === text));
          }
          paintDeviceGrid(document.getElementById('device-grid'), devices, options);
        },
      }, text)
    )
  );

  return el('div', { class: 'toolbar' }, [
    el('label', { class: 'field' }, ['Search', search]),
    el('span', { class: 'spacer' }),
    el('span', { class: 'field', style: 'flex-direction:row;align-items:center;gap:10px' }, [
      el('span', {}, 'Sort'),
      sort,
    ]),
    el('span', { class: 'stat-hint device-sort-hint' }, 'Ties keep name order'),
  ]);
}

// On a phone the single-column card grid is 38 cards tall (12,336 px on the
// live dev.15 payload).  The first DEVICE_BATCH cards paint visible; the rest
// stay in the DOM behind one 44 px reveal button (CSS hides only the extra
// cards on a phone, so the desktop grid is unchanged and find-in-page still
// reaches every card).  Filtering/sorting always runs over the full list.
const DEVICE_BATCH = 10;
let devicesExpanded = false;

function paintDeviceGrid(container, devices, options = null) {
  if (!container) return;
  clear(container);
  container.className = devicesExpanded ? 'device-grid' : 'device-grid device-grid-collapsed';
  const adapted = (Array.isArray(devices) ? devices : []).map((d) =>
    (d && d.adapted ? d : deviceEstimate(d)));

  let list = [...adapted];
  const query = state.devicesFilter.trim().toLowerCase();
  if (query) {
    list = list.filter((d) =>
      `${d.name || ''} ${d.id || ''}`.toLowerCase().includes(query)
    );
  }
  const tierRank = (d) => tierInfo(d.confidence_tier).index;
  // A measured reading (including an honest 0.0 W) is a real power value and
  // ranks above a load that has no value yet; only within the "has power"
  // and "not yet estimated" groups do watt/name ties decide the order.
  const hasPowerOf = (d) => Boolean(d.has_power && d.point_w !== null && d.point_w !== undefined
    && Number.isFinite(Number(d.point_w)));
  const powerOf = (d) => (hasPowerOf(d) ? Number(d.point_w) : 0);
  const byPower = (a, b) => {
    const ga = hasPowerOf(a) ? 0 : 1;
    const gb = hasPowerOf(b) ? 0 : 1;
    if (ga !== gb) return ga - gb;
    if (ga === 0) return powerOf(b) - powerOf(a);
    return 0;
  };
  // Ties keep name order, then id order, so two paints of the same list are
  // identical (the live install has many 0 W / unknown rows).
  const byName = (a, b) =>
    String(a.name || a.id).localeCompare(String(b.name || b.id))
    || String(a.id || '').localeCompare(String(b.id || ''));
  if (state.devicesSort === 'name') {
    list.sort((a, b) => byName(a, b));
  } else if (state.devicesSort === 'tier') {
    list.sort((a, b) => tierRank(b) - tierRank(a) || byPower(a, b) || byName(a, b));
  } else {
    list.sort((a, b) => byPower(a, b) || byName(a, b));
  }

  if (list.length === 0) {
    container.append(
      emptyState('No matching devices', 'Adjust the filter to see devices again.')
    );
    return;
  }
  const hiddenCount = devicesExpanded ? 0 : Math.max(0, list.length - DEVICE_BATCH);
  for (const device of list) container.append(deviceCard(device, options));
  if (hiddenCount) {
    const more = el('button', {
      class: 'btn device-more-btn',
      type: 'button',
      'aria-expanded': 'false',
      onclick: (event) => {
        devicesExpanded = true;
        container.className = 'device-grid';
        event.currentTarget.setAttribute('aria-expanded', 'true');
        event.currentTarget.hidden = true;
      },
    }, `Show ${hiddenCount} more device${hiddenCount === 1 ? '' : 's'}`);
    container.append(more);
  }
}

// dev.63: implausible CT mapping copy helpers.  The declared reader label is
// used verbatim (never a raw id); a blank/absent label falls back to the plain
// phrase in reasons.js.  A declared lighting circuit names light/lamp/lighting;
// any other declared label is a non-lighting circuit.
const IMPLAUSIBLE_CT_REASON = 'implausible_ct_mapping';

function _declaredReaderLabel(value) {
  const text = typeof value === 'string' ? value.trim() : '';
  if (!text) return null;
  // Dev.65: a raw reader/endpoint id is never a declared label.
  if (/^plug_/i.test(text) || /^refoss_/i.test(text) || /^[a-z0-9]+(_[a-z0-9]+)+$/i.test(text)) return null;
  return text;
}

function _isLightingReaderLabel(label) {
  return /light|lamp|lighting/i.test(String(label || ''));
}

// A load is a light fixture when one of its linked entities is a light.* or
// its published name names a light/lamp/lighting load.
function _loadIsLight(name, entityIds = null) {
  if (Array.isArray(entityIds)
    && entityIds.some((eid) => /^light\./i.test(String(eid || '')))) return true;
  return /(^|[^a-z])(light|lights|lamp|lamps|lighting)([^a-z]|$)/i.test(String(name || ''));
}

// Dev.65: the declared non-lighting reader a row's own observation evidence
// names, even when the load is off-tree and its matrix cell sits elsewhere.
// Dev.72 item 478: only a circuit-scope (or legacy/unknown scope) endpoint may
// name the load circuit; a panel_feed leg or single_subject endpoint is
// skipped, returning null so the generic sentence is used.
function _rowEvidenceReaderLabel(row, maps) {
  return evidenceReaderLabel(row && row.evidence_refs, maps);
}

// Dev.72 item 478: the label carries the endpoint scope it was resolved from
// (and the same circuit-only eligibility) so a panel feed leg is never named
// as the non-lighting load circuit on a card.
function _labelScope(d, label) {
  const scopes = d && d.reader_label_scopes && typeof d.reader_label_scopes === 'object'
    ? d.reader_label_scopes : null;
  if (!scopes || !label) return '';
  const hit = scopes[label];
  return hit === undefined || hit === null ? '' : String(hit);
}

function _implausibleCtNote(readerLabel) {
  const label = _declaredReaderLabel(readerLabel);
  return label
    ? `Mapped to ${label} — a declared non-lighting circuit; this light cannot be on it, so no wattage is shown.`
    : 'Mapped to a declared non-lighting circuit; this light cannot be on it, so no wattage is shown.';
}

function _cardReaderLabel(d) {
  const directLabel = _declaredReaderLabel(d && d.reader_label);
  if (directLabel) {
    if (readerScopeAllowed(_labelScope(d, directLabel))) return directLabel;
  }
  const labels = (Array.isArray(d && d.reader_labels) ? d.reader_labels : [])
    .map((value) => {
      const label = _declaredReaderLabel(value);
      if (!label) return null;
      return readerScopeAllowed(_labelScope(d, label)) ? label : null;
    }).filter(Boolean);
  if (!labels.length) return null;
  return labels.find((l) => !_isLightingReaderLabel(l)) || null;
}

function _estimateAbsentReason(d, readerLabel = null) {
  const facts = d || {};
  const factsReaderLabel = _declaredReaderLabel(readerLabel || facts.reader_label);
  const cellCount = facts.cell_count === undefined || facts.cell_count === null
    ? null : Number(facts.cell_count);
  const ident = String(facts.identifiability || '').toLowerCase();
  const status = String(facts.cell_status || '').toLowerCase();
  const mapping = String(facts.mapping_status || '').toLowerCase();
  const unavailable = String(facts.unavailable_reason || '');
  // Dev.65: an implausible CT mapping outranks off-tree masking.
  if (unavailable === IMPLAUSIBLE_CT_REASON) {
    return absentReason('card', {
      unavailable_reason: unavailable,
      reader_label: factsReaderLabel,
    });
  }
  if (unavailable === 'unplaced_no_mapping_edge') {
    return absentReason('card', { unavailable_reason: facts.unavailable_reason });
  }
  // Dev.43: a scene step is shared by every member, siblings included.  Even
  // when a sibling also carries shared_ct_mapping_unconfirmed, the scene
  // wording wins on the reason line (the mapping blocker stays the next step
  // only for non-scene rows).
  const isScene = facts.is_scene_estimate === true
    || unavailable === 'multi_light_scene'
    || Boolean(facts.estimate && facts.estimate.is_scene_estimate === true);
  if (isScene) {
    return absentReason('card', { unavailable_reason: unavailable, is_scene_estimate: true });
  }
  // Dev.42: a placed load on a provisional shared-circuit mapping names the
  // mapping blocker (matching the detail page) and still states plainly that
  // it is placed with no published estimate yet.
  const sharedMapping = unavailable === 'shared_ct_mapping_unconfirmed'
    || (mapping === 'provisional'
      && ['insufficient_evidence', 'non_identifiable', 'group_identifiable'].includes(ident));
  if (sharedMapping && cellCount !== 0) {
    return `${absentReason('card', { unavailable_reason: 'shared_ct_mapping_unconfirmed' })} — `
      + 'this load is placed on the active topology, but the engine has not published a power estimate for it yet';
  }
  if (unavailable === 'not_yet_estimated') {
    return absentReason('card', { unavailable_reason: facts.unavailable_reason });
  }
  if (unavailable === 'negative_transition_published_as_unknown'
    || unavailable === 'negative_estimate') {
    return absentReason('card', { unavailable_reason: facts.unavailable_reason });
  }
  if (unavailable === 'off_transition_identified') {
    return identifiedOffReason(facts);
  }
  if (mapping === 'conflicted') return 'mapping is conflicted';
  if (ident === 'insufficient_evidence' || ident === 'non_identifiable' || ident === 'group_identifiable') {
    return absentReason('card', {
      identifiability: facts.identifiability,
      unavailable_reason: facts.unavailable_reason,
      group_id: facts.group_id,
      confidence_tier: facts.confidence_tier,
      model_validity: facts.model_validity,
      stale: facts.stale === true,
      stale_reason: facts.stale_reason || null,
    });
  }
  if (ident === 'identifiable' && (status === 'estimated' || status === 'allocated' || status === 'measured')) {
    return 'estimated per reader in the matrix — no device estimate published yet';
  }
  if (cellCount === 0) {
    // Dev.41 item 4: a load assigned to a circuit (on the tree) with no matrix
    // cell yet is a different absence from an unmapped load.
    return facts.mapped === true
      ? 'Assigned to its circuit — no matrix cell yet'
      : 'No matrix cell for this load yet';
  }
  return absentReason('card', {
    identifiability: facts.identifiability,
    group_id: facts.group_id,
    cell_count: cellCount,
    cell_status: facts.cell_status,
    mapping_status: facts.mapping_status,
    confidence_tier: facts.confidence_tier,
    model_validity: facts.model_validity,
    stale: facts.stale === true,
    stale_reason: facts.stale_reason || null,
    unavailable_reason: facts.unavailable_reason,
    is_scene_estimate: facts.is_scene_estimate === true,
  });
}

// Dev.41 item 1: an unconfirmed shared-circuit mapping is a mapping blocker,
// not a learning one.  True when the current reason names the mapping or the
// cell is provisional with an unidentifiable load on it.
function _sharedMappingBlocker(model, cellFacts) {
  const facts = cellFacts || {};
  const ident = String(facts.identifiability || (model && model.identifiability) || '').toLowerCase();
  return String((model && model.unavailable_reason) || '') === 'shared_ct_mapping_unconfirmed'
    || (String(facts.mapping_status || '').toLowerCase() === 'provisional'
      && ['insufficient_evidence', 'non_identifiable', 'group_identifiable'].includes(ident));
}

// One sentence beside a learned model when the device has no published
// estimate yet: say whether learning or mapping is what is missing.
function _learnedModelBlockerLine(learned, sharedMappingBlocker) {
  if (!learned) return null;
  // Dev.43 finding 5: a median over a thin level sample hides the spread and
  // the separate OFF delta.  When the model publishes them, name the MAD, the
  // sample count and the learned OFF step; a legacy payload without them
  // keeps the original wording.
  const hasMad = typeof learned.mad_w === 'number' && Number.isFinite(learned.mad_w);
  const offDelta = learned.transition_off && typeof learned.transition_off === 'object'
    ? learned.transition_off : null;
  let whenOn = null;
  if (learned.median_w !== null && learned.median_w !== undefined) {
    let inside = `about ${watts(learned.median_w)} when on`;
    // Without a published MAD (legacy payload) keep the pinned original
    // wording: the spread context only joins when the model publishes it.
    if (hasMad) {
      inside += ` ± ${watts(learned.mad_w)} MAD`;
      if (learned.sample_count !== null && learned.sample_count !== undefined
        && Number.isFinite(Number(learned.sample_count))) {
        const n = Number(learned.sample_count);
        inside += `, ${n} reading${n === 1 ? '' : 's'}`;
      }
    }
    whenOn = ` (${inside})`;
  }
  const offPart = offDelta && typeof offDelta.median_w === 'number'
    && Number.isFinite(offDelta.median_w)
    ? `; learned OFF step about ${watts(Math.abs(offDelta.median_w))}`
      + (offDelta.n !== undefined && offDelta.n !== null && Number.isFinite(Number(offDelta.n))
        ? ` (${Number(offDelta.n)} change${Number(offDelta.n) === 1 ? '' : 's'})` : '')
    : '';
  return `Model v${learned.version} learned${whenOn || ''}${offPart}${sharedMappingBlocker
    ? ' — what is missing is a confirmed mapping for the shared circuit, not more training.'
    : '; device-level estimate appears once the engine can tell it apart from other loads on the reader.'}`;
}

function _diagnosticsModelEntry(diagnostics, id) {
  const devices = diagnostics && diagnostics.models && diagnostics.models.devices;
  if (!id || !devices || typeof devices !== 'object') return null;
  const entry = devices[String(id)];
  return entry && typeof entry === 'object' ? entry : null;
}

function _diagnosticsLearnedHint(diagnostics, id, mode = null) {
  const entry = _diagnosticsModelEntry(diagnostics, id);
  if (!entry) return null;
  const version = entry.version ?? entry.number ?? null;
  const versionText = version !== null && version !== undefined ? `v${version}` : 'published';
  const sample = entry.sample_count ?? null;
  const sampleText = sample !== null && sample !== undefined && Number.isFinite(Number(sample))
    ? ` (${sample} learned reading${Number(sample) === 1 ? '' : 's'})` : '';
  const m = mode && typeof mode === 'object' ? mode : {};
  // Dev.46 finding 1: a card that already shows a numeric estimate must never
  // say "no device estimate yet" — a learned model sits beside a real value.
  if (m.hasPower === true) {
    const learned = `Learned model ${versionText}${sampleText}`;
    // dev.54 F7: the null-provenance clause attaches whenever the estimate
    // recorded no model version, whatever the mapping/staleness branch — a
    // provisional mapping must not hide it.
    const noVersion = m.modelVersionRecorded === false
      ? '; no model version recorded for this estimate' : '';
    if (m.provisional === true || m.stale === true) {
      return `${learned} — ${m.stale === true
        ? 'reader stale; the stored estimate is not fresh'
        : 'the stored estimate is provisional'}${noVersion}`;
    }
    if (m.mapping_status && String(m.mapping_status).toLowerCase() === 'provisional') {
      return `${learned} — estimate from a confirmed stored record; mapping provisional${noVersion}`;
    }
    // dev.53 P12: keep the core sentence; when the estimate recorded no model
    // version, say so so the active learned model is not read as its source.
    if (noVersion) {
      return `${learned} — estimate from a confirmed stored record${noVersion}`;
    }
    return `${learned} — estimate from a confirmed stored record`;
  }
  // Dev.42: a learned model beside an unconfirmed shared mapping says what is
  // actually missing; a learned model on a confirmed mapping says the mapping
  // is confirmed so the remaining wait is not more training.
  if (m.sharedMappingBlocker === true) {
    return `Learned model ${versionText}${sampleText} — mapping not confirmed yet`;
  }
  if (String(m.mapping_status || '').toLowerCase() === 'confirmed') {
    return `Learned model ${versionText}${sampleText} — no device estimate yet; mapping confirmed`;
  }
  return `Learned model ${versionText}${sampleText} — no device estimate yet`;
}

function deviceCard(device, options = null) {
  const d = device && device.adapted ? device : deviceEstimate(device);
  const opts = options && typeof options === 'object' ? options : {};
  const entityIds = opts.entityMap instanceof Map
    ? (opts.entityMap.get(String(d.id)) || [])
    : [];
  const cardReaderLabel = _cardReaderLabel(d);
  const offTree = d.off_tree === true;
  // Dev.65 (F2): a placed shared row whose newest stored record is a scene
  // step reads as a scene on the card too.  renderDevices() derives this from
  // the records and passes it on the entry; a flat scene flag already wins.
  const cardScene = d.is_scene_estimate === true;
  const cardFacts = cardScene ? { ...d, is_scene_estimate: true } : d;
  const dEff = cardFacts;
  const implausibleCaveat = !d.has_power && String(d.unavailable_reason || '') === IMPLAUSIBLE_CT_REASON;
  const cardSharedMapping = _sharedMappingBlocker(dEff, {
    mapping_status: d.mapping_status,
    identifiability: d.identifiability,
  });
  const learnedEntry = (offTree && !implausibleCaveat) ? null : _diagnosticsModelEntry(opts.diagnostics, d.id);
  const learnedHint = (offTree && !implausibleCaveat) ? null : _diagnosticsLearnedHint(opts.diagnostics, d.id, {
    sharedMappingBlocker: cardSharedMapping,
    mapping_status: d.mapping_status,
    hasPower: !offTree && d.has_power && d.point_w !== null && d.point_w !== undefined
      && Number.isFinite(Number(d.point_w)),
    provisional: d.provisional === true,
    stale: d.stale === true,
    modelVersionRecorded: !offTree && d.has_power === true
      && d.point_w !== null && d.point_w !== undefined && Number.isFinite(Number(d.point_w))
      ? Boolean(d.model_version_id
        || (d.estimate && (d.estimate.model_version_id || d.estimate.model_id)))
      : null,
  });
  const hasEstimate = d.has_estimate !== false && !offTree;
  const result = hasEstimate ? d : null;
  const hasPower = !offTree && d.has_power
    && d.point_w !== null && d.point_w !== undefined
    && Number.isFinite(Number(d.point_w));
  const source = d.source;
  const tier = d.confidence_tier;
  const model = d.model;
  const id = d.id;
  const name = d.name || id;
  const point = d.point_w;
  const knownUnplaced = d.known_unplaced === true
    || String(d.unavailable_reason || '') === 'unplaced_no_mapping_edge';
  // Dev.65: an implausible CT mapping outranks off-tree masking on the card.
  const reason = hasPower ? null
    : (implausibleCaveat
      ? _estimateAbsentReason(dEff, cardReaderLabel)
      : (knownUnplaced
        ? 'Not placed on the active topology yet — linked to Home Assistant, but no circuit mapping edge'
        : (offTree ? 'Not placed on the active topology yet' : _estimateAbsentReason(dEff, cardReaderLabel))));
  // A card shows the human name only.  Duplicate display names (three
  // "Plug" plugs, two "Soffit South" rows) are already disambiguated by
  // deviceEntries() with a short-id suffix; the raw device id stays in the
  // link target and the search filter, never as a visible subtitle.
  //
  // P1-6: every card carries the matrix facts the engine published for the
  // load (identifiability, bounds, mapping status, observing readers, update)
  // instead of a blanket "No learned model" footer.  The footer names the
  // model only when one exists and otherwise gives the next step.

  const powerNode = hasPower
    ? el('div', { class: 'dc-power' }, [
        el('span', { class: 'n' }, num(point, Math.abs(Number(point)) >= 100 ? 0 : 1)),
        ' ',
        el('span', { class: 'u' }, 'W'),
      ])
    : (implausibleCaveat
      ? el('div', { class: 'dc-power unknown' }, [
          el('span', { class: 'n' }, 'Power'),
          ' ',
          el('span', { class: 'u' }, '—'),
        ])
      : el('div', { class: 'dc-power unknown' }, [
          el('span', { class: 'n' }, 'Not yet estimated'),
        ]));

  const ident = String(d.identifiability || '').toLowerCase();
  const identLabel = ident && ident !== 'unknown' ? label(ident) : null;
  const stale = d.stale === true;
  const staleReason = stale ? String(d.stale_reason || 'stale') : null;
  const readerLossMessage = typeof d.reader_loss_message === 'string' && d.reader_loss_message
    ? d.reader_loss_message : null;
  // dev.72 item 479: a stale stored estimate shown as current carries a plain
  // caveat; fresh measured readings and fresh estimates stay unchanged.
  const storedCaveat = hasPower && !offTree ? storedEstimateCaveat(d) : null;
  const notReporting = d.reader_not_reporting === true;
  const mappingRaw = String(d.mapping_status || '').toLowerCase();
  // Dev.46: never a bare grey "Provisional" beside a confirmed number, and a
  // stale reader never reads as a confirmed fresh reading.
  const mapping = d.mapping_status
    ? ((hasPower && mappingRaw === 'provisional') ? 'Mapping provisional' : label(d.mapping_status))
    : null;
  const mappingTone = hasPower && mappingRaw === 'provisional' ? 'warn'
    : toneFor(mappingRaw);
  // A load with no published device estimate never wears a device-level
  // grade: "Identifiable" and the mapping's "Confirmed" state belong to the
  // matrix cells behind the load, not to a value the engine has not published.
  // The absence state itself (Insufficient Evidence / Non-identifiable) stays
  // visible as the cell-evidence reason.
  const absenceGrade = identLabel && ident !== 'identifiable';
  const tags = el('div', { class: 'dc-tags' }, [
    notReporting
      ? badge('Reader not reporting', 'warn')
      : (hasPower
          ? badge(label(source), sourceTone(source))
          : (absenceGrade ? badge(identLabel, 'warn') : null)),
    hasPower && tier ? tierBadge(tier) : null,
    hasPower && identLabel && ident !== 'identifiable'
      ? badge(identLabel, 'warn')
      : null,
    hasPower && !stale && !notReporting && mapping
      ? badge(mapping, mappingTone)
      : null,
    stale ? badge('Stale reader', 'warn') : null,
    d.quality_status && d.quality_status !== 'good'
      ? statusBadge(d.quality_status)
      : null,
  ]);

  const facts = [];
  const b = d.bounds && typeof d.bounds === 'object' ? d.bounds : null;
  const hasAnyBound = Boolean(b && (b.lower_w !== null && b.lower_w !== undefined
    || b.upper_w !== null && b.upper_w !== undefined));
  const boundsOpen = Boolean(b && (b.lower_w === null || b.lower_w === undefined
    || b.upper_w === null || b.upper_w === undefined));
  // Closed 0–0 bounds describe one matrix cell, never a device without an
  // estimate; an open upper bound (insufficient evidence) stays a real fact.
  // A cell's bounds are shown whenever they say something honest: closed
  // 0–0 bounds on a load with no device estimate are cell evidence only and
  // stay hidden, while an open bound or two absent bounds ("—") show the same
  // sentence the detail uses.
  const closedZero = Boolean(b)
    && !hasPower
    && b.lower_w !== null && b.lower_w !== undefined
    && b.upper_w !== null && b.upper_w !== undefined
    && Number(b.lower_w) === 0 && Number(b.upper_w) === 0;
  const bounds = b && !closedZero ? boundsText(b) : null;
  if (bounds) facts.push(el('div', { class: 'dc-fact' }, [el('span', { class: 'k' }, 'Bounds '), bounds]));
  const readers = Array.isArray(d.reader_labels) && d.reader_labels.length
    ? d.reader_labels
    : [];
  if (readers.length) {
    facts.push(el('div', { class: 'dc-fact' }, [
      el('span', { class: 'k' }, readers.length > 1 ? 'Readers ' : 'Reader '),
      readers.join(', '),
    ]));
  } else if (Array.isArray(d.source_reader_ids) && d.source_reader_ids.length) {
    // dev.49: flat children (one span per id, plain ', ' separator siblings) —
    // nested arrays rendered as "[object HTMLSpanElement]".
    const fallbackChildren = [];
    d.source_reader_ids.forEach((raw, idx) => {
      if (idx) fallbackChildren.push(', ');
      fallbackChildren.push(el('span', { title: _rawTitle(shortId(raw) || '—', raw) }, _rawIdSpan(raw)));
    });
    facts.push(el('div', { class: 'dc-fact' }, [
      el('span', { class: 'k' }, 'Readers '),
      el('span', { class: 'dc-reader-fallback' }, fallbackChildren),
    ]));
  }

  const footText = [];
  if (offTree) {
    if (!implausibleCaveat) footText.push('Not placed on the active topology yet');
  } else if (model) footText.push(`Model v${model.version} · ${label(model.status)}`);
  else if (d.cell_count === 0 || d.cell_count === undefined) {
    // Dev.41 item 4 + item 229: a placed load with no matrix cell yet is
    // assigned to its circuit, not unmapped; an unplaced row is not placed.
    if (d.mapped === true) footText.push('Assigned to a circuit — no matrix cell yet');
    else if (String(d.unavailable_reason || '') === 'not_yet_estimated') footText.push('No matrix cell yet');
    else footText.push('Not placed on a circuit yet');
  }
  else if (d.cell_count > 0) {
    // Dev.46 finding 5: do not print "1 matrix cell" beside an unknown/null
    // cell as if it backed the value.
    if (d.cell_numeric === false) footText.push('Matrix cell present — no reading yet');
    else footText.push(`${d.cell_count} matrix cell${d.cell_count === 1 ? '' : 's'}`);
  }
  if (stale) footText.push(`reader stale (${staleReason})`);
  if (d.updated_at) footText.push(ago(d.updated_at));
  // P1-8: an unknown / unavailable load spells out the plain next step, while
  // the engine's own reason stays visible above as a secondary hint.
  const nextStep = !hasPower
    ? (implausibleCaveat
      ? absentNextStep({
          identifiability: d.identifiability,
          group_id: d.group_id,
          cell_count: d.cell_count,
          cell_status: d.cell_status,
          mapping_status: d.mapping_status,
          unavailable_reason: d.unavailable_reason,
          reader_label: cardReaderLabel,
          mapped: d.mapped === true,
          has_model: Boolean(learnedEntry),
          is_scene_estimate: d.is_scene_estimate === true,
          stale: d.stale === true,
          stale_reason: d.stale_reason || null,
        })
      : (offTree
        ? { text: 'What to do: place this load on a circuit in Topology — it is not part of the active topology and has no estimate until then.', href: '#/topology', linkText: 'Topology' }
        : absentNextStep({
            identifiability: d.identifiability,
            group_id: d.group_id,
            cell_count: d.cell_count,
            cell_status: d.cell_status,
            mapping_status: d.mapping_status,
            unavailable_reason: d.unavailable_reason,
            reader_label: cardReaderLabel,
            mapped: d.mapped === true,
            has_model: Boolean(learnedEntry),
            is_scene_estimate: d.is_scene_estimate === true,
            stale: d.stale === true,
            stale_reason: d.stale_reason || null,
          })))
    : null;
  // Dev.63 + dev.65: one plain sentence for a light fixture on a declared
  // non-lighting circuit.  Shown when the engine withheld the estimate as
  // implausible (even for an off-tree row), or when a light row sits on a
  // non-lighting reader label with no wattage.
  // Dev.66: the note is the engine's own implausible-CT verdict, never a
  // guess from a reader label that happens not to say "light" (a scene step on
  // Refoss main panel L2 is not an implausible CT mapping).
  const implausibleNote = !hasPower
    && _loadIsLight(d.name || name, entityIds)
    && String(d.unavailable_reason || '') === IMPLAUSIBLE_CT_REASON
    ? _implausibleCtNote(cardReaderLabel)
    : null;
  // Dev.65: an implausible unplaced load is not placed on the active topology;
  // say so as a secondary hint, never as the primary reason or next step.
  // Dev.72 item 478: a placed implausible row is on the active topology, so
  // it never claims it has no circuit mapping edge.
  const alsoNotPlacedHint = implausibleCaveat && offTree
    ? 'Also not placed on the active topology yet — it has no circuit mapping edge.'
    : null;

  return el(
    'a',
    {
      class: `device-card${offTree ? ' device-card-off-tree' : ''}`,
      href: `#/device/${encodeURIComponent(id)}`,
      'aria-label': `${name}: ${hasPower ? watts(point) : 'not yet estimated'}`,
    },
    [
      el('div', { class: 'dc-head' }, [
        el('div', { style: 'min-width:0;flex:1 1 auto' }, [
          el('div', { class: 'dc-name' }, name),
          entityIds.length
            ? el('div', { class: 'dc-entity' }, entityIds.join(' · '))
            : null,
        ]),
        d.double_pole ? badge('240 V', 'info') : null,
      ]),
      el('div', { class: 'dc-body' }, [
        powerNode,
        tags,
        learnedHint
          ? el('div', { class: 'dc-learned stat-hint' }, learnedHint)
          : null,
        facts.length ? el('div', { class: 'dc-facts' }, facts) : null,
        reason
          ? el('div', { class: 'dc-reason absent-reason stat-hint' }, reason)
          : null,
        staleReason
          ? el('div', { class: 'dc-reason absent-reason stat-hint stale-reason' },
              `Reader stale — ${staleReason}; the last stored value is not fresh`)
          : null,
        readerLossMessage
          ? el('div', { class: 'dc-reason absent-reason stat-hint reader-loss-caveat' },
              readerLossMessage)
          : null,
        storedCaveat
          ? el('div', { class: 'dc-reason absent-reason stat-hint stored-estimate-caveat' },
              storedCaveat)
          : null,
        nextStep
          ? el('div', { class: 'next-step stat-hint' }, nextStep.text)
          : null,
        implausibleNote
          ? el('div', { class: 'dc-reason absent-reason stat-hint implausible-ct-note' }, implausibleNote)
          : null,
        alsoNotPlacedHint
          ? el('div', { class: 'stat-hint implausible-also-off-tree' }, alsoNotPlacedHint)
          : null,
        d.operating_stage
          ? el('div', { class: 'stat-hint' }, `Stage: ${titleCase(d.operating_stage)}`)
          : null,
      ]),
      el('div', { class: 'dc-foot' }, [
        el('span', {}, footText.join(' · ') || 'No model yet'),
        el('span', {}, d.updated_at ? '' : 'No update yet'),
      ]),
    ]
  );
}

/* --- Device detail ---------------------------------------------------- */

// Resolve a raw-ish device hash against the /devices collection without
// leaking or probing: plug_<hex> maps to the load it measures
// (pd_from_ha_<hex>, or plug_<hex> itself when listed as a device row); any
// other id stays exact.  Returns null when a plug alias is not a known device.
function _resolveDeviceId(requestedId, list) {
  const id = String(requestedId || '');
  const items = Array.isArray(list) ? list : [];
  const ids = items.map((item) => item && typeof item === 'object'
    ? String(item.subject_id ?? item.device_id ?? '') : '');
  if (!id || ids.includes(id)) return id;
  const match = /^plug_([0-9a-f]{8,})$/i.exec(id);
  if (!match) return id;
  const hex = match[1].toLowerCase();
  for (const candidate of [`pd_from_ha_${hex}`, `plug_${hex}`]) {
    if (ids.includes(candidate)) return candidate;
  }
  return null;
}

async function renderDevice(root, signal) {
  const requestedId = String(state.deviceId || '');

  // Fetch the /devices list, matrix, endpoints, diagnostics and status once.
  // The model gate reads diagnostics/status, the v3 detail routes need the
  // resolved device id (a pasted #/device/plug_<hex> URL lands on its
  // pd_from_ha_<hex> load), and the list + matrix tell us whether the id is a
  // known load at all before we probe detail routes that would 404.
  const [listResult, matrix, endpointsPayload, diagnostics, status] = await Promise.all([
    get('/devices', signal).then((list) => ({ list }), (err) => ({ err })),
    get('/matrix', signal).catch(() => null),
    get('/endpoints', signal).catch(() => null),
    get('/diagnostics', signal).catch(() => null),
    get('/status', signal).catch(() => null),
  ]);
  if (signal.aborted) return;
  if (listResult.err && listResult.err.name === 'AbortError') throw listResult.err;
  const list = Array.isArray(listResult.list) ? listResult.list : null;
  const resolved = list !== null
    ? _resolveDeviceId(requestedId, list)
    : (matrix ? _resolveDeviceId(requestedId, []) : requestedId);
  const deviceId = resolved === null ? requestedId : resolved;
  const rawDeviceAlias = list !== null && resolved === null;

  // A known load is listed in /devices or is a device row of the live matrix.
  // Anything else is "Device not found" and must issue zero detail requests
  // (/devices/{id}/records, /matrix/rows/{id}, /models/{id}) so an unknown
  // hash never produces 404 console errors or failed requests.
  const listItems = Array.isArray(list) ? list : [];
  const listedItem = listItems.find((item) => item && typeof item === 'object'
    && String(item.subject_id ?? item.device_id ?? '') === String(deviceId)) || null;
  const listedInDevices = Boolean(listedItem);
  const matrixRowKnown = Boolean(_matrixDeviceRow(matrix, deviceId));
  const knownDevice = Boolean(deviceId) && (listedInDevices || matrixRowKnown);
  const canLoadDetail = knownDevice && !rawDeviceAlias;
  const knownUnplaced = Boolean(listedItem
    && String(listedItem.unavailable_reason || '') === 'unplaced_no_mapping_edge');

  // Fetch the legacy/lookup shape, the v3 records/matrix row in parallel.
  // Both are fetched only for a known load.  A matrix-row-only load answers
  // 404 on /devices/{id}; it is resolved from the matrix row instead, so the
  // base lookup is only called when the id is listed in /devices.
  const [base, v3data, tree, recentEvents, health] = await Promise.all([
    canLoadDetail
      ? fetchDevice(deviceId, signal, { diagnostics, status, list }).catch((err) => {
          if (err && err.name === 'AbortError') throw err;
          return { device: null, models: null, modelsError: null, error: err };
        })
      : Promise.resolve({ device: null, models: null, modelsError: null }),
    canLoadDetail
      ? fetchDeviceV3(deviceId, signal, endpointsPayload, matrix).catch((err) => {
          if (err && err.name === 'AbortError') throw err;
          return { records: [], cells: [], endpoints: _endpointList(endpointsPayload) };
        })
      : Promise.resolve({ records: [], cells: [], endpoints: _endpointList(endpointsPayload) }),
    // Item 190: only for a known load (the unknown/not-found path stays
    // exactly the five base requests).  Tolerated as null so an older engine
    // without /topology/tree keeps the legacy page.
    canLoadDetail
      ? get('/topology/tree', signal).catch(() => null)
      : Promise.resolve(null),
    // Item 221: recent HA events for a known-unplaced linked load.  Only
    // requested on that path so other pages keep their exact requests.
    knownUnplaced
      ? get(`/devices/${encodeURIComponent(deviceId)}/recent-events`, signal).catch(() => [])
      : Promise.resolve([]),
    // dev.60 item 3: the shared HA-not-connected banner card on the known-load
    // path; only requested for a known load so the unknown-id request pin holds.
    canLoadDetail
      ? get('/health', signal).catch(() => null)
      : Promise.resolve(null),
  ]);
  if (signal.aborted) return;
  // dev.51: reader state for the freshness/loss caveat, fetched only for a
  // known load (the unknown-id path keeps its exact five base requests).
  const snapshot = canLoadDetail ? await get('/snapshot', signal).catch(() => null) : null;
  if (signal.aborted) return;
  const placed = placedDeviceIds(tree);
  const offTree = Boolean(placed && placed.size && !placed.has(String(deviceId)));
  // Dev.65: an implausible CT mapping is a class contradiction and outranks
  // off-tree masking; keep the row's mapping facts (cells/evidence) visible.
  const implausibleRow = Boolean(listedItem
    && String(listedItem.unavailable_reason || '') === IMPLAUSIBLE_CT_REASON);
  let implausibleResult = null;

  let device = base.device || null;
  let models = base.models || null;
  const modelState = {
    payload: models && typeof models === 'object' ? models : null,
    error: base.modelsError || null,
    diagnostics,
    deviceId,
  };
  const endpoints = v3data.endpoints || [];
  const matrixRow = _matrixDeviceRow(matrix, deviceId);
  const maps = buildLabelMaps(matrix, endpoints);
  const uniqueName = (id, fallback) => {
    const mapped = maps.devices && typeof maps.devices.get === 'function'
      ? maps.devices.get(String(id)) : null;
    if (mapped) return displayLabel('device', id, maps, { duplicates: maps.counts });
    return String(fallback || id);
  };

  // A v3 DeviceEstimate (subject_id, point_w, status) is adapted to the same
  // shape the legacy cards read, so deviceHero / the side cards work for both.
  if (device && device.subject_id !== undefined && device.device_id === undefined) {
    const adapted = deviceEstimate(device, { devices: deviceLabelMap(matrix, endpoints) });
    device = {
      device_id: adapted.id,
      name: uniqueName(adapted.id, adapted.name),
      estimate: device,
      latest_result: {
        power_w: adapted.has_power ? adapted.point_w : null,
        source: adapted.source,
        identifiability: adapted.identifiability,
        status: adapted.status,
        timestamp: adapted.updated_at,
        power_w_is_placeholder: !adapted.has_power,
        confidence: adapted.confidence,
        confidence_tier: adapted.confidence_tier,
        confidence_is_calibrated: false,
        method: adapted.method,
        group_id: adapted.group_id,
        min_w: adapted.bounds ? adapted.bounds.lower_w : null,
        max_w: adapted.bounds ? adapted.bounds.upper_w : null,
        model_version_id: adapted.model_version_id,
        unavailable_reason: adapted.unavailable_reason,
        unavailable_detail: adapted.unavailable_reason
          ? _v3UnavailableText(adapted.unavailable_reason, adapted)
          : null,
        is_scene_estimate: adapted.is_scene_estimate === true,
        transition: adapted.transition,
        transition_identifiable: adapted.transition_identifiable,
        decrease_w: adapted.decrease_w,
        v3: true,
      },
      topology: null,
      history: [],
      configuration: null,
    };
  } else if (!device && matrixRow) {
    device = {
      device_id: deviceId,
      name: uniqueName(deviceId, matrixRow.label || deviceId),
      latest_result: null,
      estimate: null,
      topology: null,
      history: [],
      configuration: null,
    };
  }

  if (!device) {
    // Never print a raw engine id as the heading: the raw token stays in a
    // hidden raw-id span (revealed only with Raw IDs on), links use names.
    root.append(
      el('div', { class: 'page-head' }, [
        el('div', {}, [
          el('div', { style: 'display:flex;gap:10px;align-items:center;margin-bottom:4px' }, [
            el('a', { class: 'btn btn-sm btn-ghost', href: '#/devices' }, '← Devices'),
          ]),
          el('h1', { class: 'device-not-found-title' }, 'Device not found'),
        ]),
      ])
    );
    root.append(
      emptyState('Device not found', [
        'The engine does not know this device. It may have been removed from the topology. ',
        'Links use device names, not engine ids — pick the load from the Devices list. ',
        el('span', { class: 'device-not-found-raw' }, _rawIdSpan(requestedId || '')),
      ])
    );
    return;
  }

  // The detail fetches /matrix/rows/{id} for this load's cells.  When that
  // route is absent (404) the row's cells are still in the /matrix payload the
  // view already fetched, so derive the same facts from there.
  const rawCells = Array.isArray(v3data.cells) && v3data.cells.length
    ? v3data.cells
    : deviceCellsFor(matrix, deviceId);
  // Item 190: a load not placed on the active topology is neutralised here,
  // so its page never presents stored confirmed cells or an estimate.
  const cells = (offTree && !implausibleRow) ? [] : rawCells;
  if (implausibleRow && device) {
    // Keep only the honest implausible-absence facts; never present a stored
    // numeric estimate for this load.
    const prior = device.latest_result && typeof device.latest_result === 'object'
      ? device.latest_result : {};
    implausibleResult = {
      ...prior,
      v3: true,
      source: prior.source || 'inference',
      status: 'unknown',
      identifiability: 'insufficient_evidence',
      power_w: null,
      power_w_is_placeholder: true,
      point_w: null,
      unavailable_reason: IMPLAUSIBLE_CT_REASON,
      is_scene_estimate: false,
    };
  }
  if (offTree) {
    // Item 190: never present a stored estimate for a load that is not on the
    // active topology (the stored device record is left untouched).
    device = {
      ...device,
      estimate: null,
      latest_result: null,
      topology: null,
      history: [],
    };
  }
  const staleMap = parseStaleSources([
    ...(snapshot && Array.isArray(snapshot.stale_sources) ? snapshot.stale_sources : []),
    ...(matrix && Array.isArray(matrix.stale_sources) ? matrix.stale_sources : []),
  ]);
  const reporting = readerReporting(snapshot, staleMap, endpoints);
  const readerLabelOf = (rid) => {
    const raw = String(rid);
    const text = displayLabel('reader', raw, maps, { duplicates: maps.counts || labelCounts(maps) });
    return text && text !== raw ? text : raw;
  };
  const model = v3DeviceModel(device, cells, v3data.records, models, endpoints);
  // Dev.63: the declared reader label for this load's cells (verbatim from
  // /endpoints or the matrix column, never a raw id), preferring one that is
  // not a lighting circuit.  Carried on the model so hero, Why, next step and
  // the observed-by note all name the same circuit.
  const deviceReaderIds = [...new Set([
    ...(model.observed_by || []).map((r) => r && r.reader_id),
    ...cells.map((c) => c && c.reader_id),
    ...(device && device.estimate && Array.isArray(device.estimate.source_reader_ids)
      ? device.estimate.source_reader_ids : []),
    ...(device && device.latest_result && Array.isArray(device.latest_result.source_reader_ids)
      ? device.latest_result.source_reader_ids : []),
  ].filter(Boolean).map(String))];
  const deviceReaderLabels = deviceReaderIds.map((rid) => {
    const text = displayLabel('reader', rid, maps, { duplicates: maps.counts || labelCounts(maps) });
    if (!text || text === rid) return null;
    // Dev.72 item 478: a panel feed leg or single-subject endpoint never names
    // the non-lighting load circuit.
    if (maps.scopes && maps.scopes.size) {
      const scope = maps.scopes.get(String(rid)) || '';
      if (!readerScopeAllowed(scope)) return null;
    }
    return text;
  }).filter(Boolean);
  model.reader_label = deviceReaderLabels.find((l) => !_isLightingReaderLabel(l))
    || deviceReaderLabels[0] || null;
  if (implausibleRow) {
    // The row's declared non-lighting reader label comes first (bar fridge 1),
    // never a matrix cell's label; never a raw id, and never a panel feed leg.
    const evidenceLabel = _rowEvidenceReaderLabel(listedItem, maps);
    const circuitLabel = deviceReaderLabels.find((l) => !_isLightingReaderLabel(l)) || null;
    model.reader_label = evidenceLabel || circuitLabel || null;
    model.unavailable_reason = IMPLAUSIBLE_CT_REASON;
    model.implausible = true;
    model.is_scene_estimate = false;
  }
  if (device && device.latest_result && typeof device.latest_result === 'object'
    && String(device.latest_result.unavailable_reason || '') === IMPLAUSIBLE_CT_REASON) {
    device.latest_result = {
      ...device.latest_result,
      unavailable_detail: _v3UnavailableText(IMPLAUSIBLE_CT_REASON, model),
    };
  }
  // Dev.67: the hero reads the implausible result built before
  // model.reader_label was final, so its unavailable_detail (and the fallback
  // result object) must be rebuilt with the labelled model too.
  if (implausibleResult) {
    implausibleResult = {
      ...implausibleResult,
      unavailable_detail: _v3UnavailableText(IMPLAUSIBLE_CT_REASON, model),
    };
  }
  const deviceStale = staleForReaders(staleMap, [
    ...(model.observed_by || []).map((r) => r.reader_id),
    ...(device && device.latest_result && Array.isArray(device.latest_result.extra_reader_ids)
      ? device.latest_result.extra_reader_ids : []),
    ...(device && device.estimate && Array.isArray(device.estimate.source_reader_ids)
      ? device.estimate.source_reader_ids : []),
  ]);
  model.stale = Boolean(deviceStale);
  model.stale_reason = deviceStale ? (deviceStale.reason || deviceStale.detail || 'stale') : null;
  model.stale_readers = deviceStale
    ? [...new Set([
        ...(model.observed_by || []).map((r) => r.reader_id),
        ...(device && device.estimate && Array.isArray(device.estimate.source_reader_ids)
          ? device.estimate.source_reader_ids : []),
      ].filter((rid) => staleMap.has(String(rid))))]
    : [];
  // dev.51: reader-loss / reader-not-reporting caveat from payload reader
  // state, never from wall-clock age.  Carried on the model and the adapted
  // result so hero, Estimate, Why, history and observed-by rows agree.
  const modelReaderIds = [...new Set([
    ...(model.observed_by || []).map((r) => r.reader_id),
    ...(device && device.estimate && Array.isArray(device.estimate.source_reader_ids)
      ? device.estimate.source_reader_ids : []),
    ...(device && device.latest_result && Array.isArray(device.latest_result.source_reader_ids)
      ? device.latest_result.source_reader_ids : []),
    ...(device && device.latest_result && Array.isArray(device.latest_result.extra_reader_ids)
      ? device.latest_result.extra_reader_ids : []),
  ].filter(Boolean).map(String))];
  const modelLoss = reporting ? reporting.lossFor(modelReaderIds, readerLabelOf) : null;
  // dev.54 F5 follow-up: a load with no numeric estimate never claims a
  // "Stored estimate"; it says its source reader has no current reading — the
  // same sentence deviceEntries() uses on the /devices list.  Numeric
  // estimates keep the "Stored estimate ... not live" caveat.
  let modelLossMessage = modelLoss ? modelLoss.message : null;
  if (modelLoss && !_numericModel(model) && !modelLoss.not_reporting) {
    const names = Array.isArray(modelLoss.reader_labels) ? modelLoss.reader_labels : [];
    if (!names.length) {
      modelLossMessage = 'No current reading — the source reader has no current reading.';
    } else {
      const joined = names.length === 1
        ? names[0]
        : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
      const subject = names.length === 1
        ? `its source reader ${joined}`
        : `its source readers ${joined}`;
      modelLossMessage = `No current reading — ${subject} ${names.length === 1 ? 'has' : 'have'} no current reading.`;
    }
  }
  model.reader_loss = Boolean(modelLoss);
  model.reader_loss_message = modelLossMessage;
  model.reader_not_reporting = Boolean(modelLoss && modelLoss.not_reporting);
  model.reader_states = {};
  if (reporting) {
    for (const rid of modelReaderIds) model.reader_states[String(rid)] = reporting.stateOf(rid);
  }
  // Dev.46: carry the stale flag onto the adapted result and the model so the
  // hero, Why card and Estimate card all say the same thing.
  if (device && device.latest_result && typeof device.latest_result === 'object') {
    device.latest_result = {
      ...device.latest_result,
      stale: Boolean(deviceStale),
      stale_reason: model.stale_reason,
      reader_loss_message: model.reader_loss_message,
      reader_not_reporting: model.reader_not_reporting,
    };
  }
  if (device && device.estimate && typeof device.estimate === 'object') {
    device.estimate = {
      ...device.estimate,
      reader_loss_message: model.reader_loss_message,
      reader_not_reporting: model.reader_not_reporting,
    };
  }
  model.reader_loss_readers = modelLoss ? modelLoss.reader_ids : [];
  if (knownUnplaced) model.unavailable_reason = 'unplaced_no_mapping_edge';
  // Dev.41 item 1 + dev.42: when the current estimate carries no unavailable
  // reason, the newest stored interpretation record still names the real
  // blocker (e.g. shared_ct_mapping_unconfirmed, an identified OFF, or a
  // scene step).  Read it from the records already fetched; never invent one.
  let concreteRecordReason = false;
  // Dev.45: the /devices row can carry a stale negative_transition reason
  // while the newest stored record is an identified OFF (or a scene step).
  // Read the record in that case too so the hero never contradicts the table.
  // Dev.46 finding 2: a confirmed numeric estimate explains itself; a newer
  // placeholder record is separate history, never the "why" for the number.
  const numericNow = _numericEstimate(device.latest_result)
    || _numericEstimate({
      power_w: device.estimate ? device.estimate.point_w : null,
      status: device.estimate ? device.estimate.status : null,
      power_w_is_placeholder: false,
      provisional: device.estimate ? device.estimate.provisional : null,
      unavailable_reason: device.estimate ? device.estimate.unavailable_reason : null,
    })
    && _numericModel(model);
  if (!numericNow && (!model.unavailable_reason || model.unavailable_reason === 'not_yet_estimated'
    || model.unavailable_reason === 'negative_transition_published_as_unknown')) {
    const recordRowsForReason = _newestFirst(
      Array.isArray(v3data.records) ? v3data.records : [],
      (r) => _timeValue(r && (r.created_at ?? r.timestamp ?? r.updated_at)),
    );
    // dev.58 item 5: only the NEWEST stored record may explain this load.
    // Searching past a newest record with no reason resurrected an older
    // scene/negative record the newest record does not support.
    const newestRecord = recordRowsForReason.find((r) => r && typeof r === 'object') || null;
    const newestWithReason = newestRecord
      && (_str(newestRecord.unavailable_reason)
        || _str(newestRecord.estimate && newestRecord.estimate.unavailable_reason))
      ? newestRecord : null;
    if (newestWithReason) {
      const recordEst = newestWithReason.estimate && typeof newestWithReason.estimate === 'object'
        ? newestWithReason.estimate : {};
      const recordReason = _str(newestWithReason.unavailable_reason)
        || _str(recordEst.unavailable_reason);
      // A generic ``not_yet_estimated`` placeholder never hides a concrete
      // mapping blocker named by the newest stored record.
      if (recordReason && recordReason !== 'not_yet_estimated') {
        concreteRecordReason = true;
        model.unavailable_reason = recordReason;
        // Carry the record's own additive facts (scene flag, identified OFF
        // transition, measured decrease) so every surface tells one story.
        const recScene = newestWithReason.is_scene_estimate === true
          || recordEst.is_scene_estimate === true;
        const recDecrease = (newestWithReason.decrease_w !== undefined && newestWithReason.decrease_w !== null)
          ? newestWithReason.decrease_w
          : (recordEst.decrease_w !== undefined ? recordEst.decrease_w : null);
        const recTransition = _str(newestWithReason.transition) || _str(recordEst.transition);
        const recTransitionIdent = newestWithReason.transition_identifiable === true
          || recordEst.transition_identifiable === true;
        if (recScene) model.is_scene_estimate = true;
        if (recDecrease !== null && Number.isFinite(Number(recDecrease))) {
          model.decrease_w = Number(recDecrease);
        }
        if (recTransition) model.transition = recTransition;
        if (recTransitionIdent) model.transition_identifiable = true;
        // The hero, Estimate card and "Why this number" read the adapted
        // latest_result; keep it honest about the same blocker the record and
        // the next-step line name rather than leaving the generic placeholder.
        if (device.latest_result && typeof device.latest_result === 'object') {
          device.latest_result = {
            ...device.latest_result,
            unavailable_reason: recordReason,
            is_scene_estimate: recScene || device.latest_result.is_scene_estimate === true
              || model.is_scene_estimate === true,
            decrease_w: model.decrease_w !== null && model.decrease_w !== undefined
              ? model.decrease_w : device.latest_result.decrease_w,
            transition: recTransition || device.latest_result.transition,
            transition_identifiable: recTransitionIdent
              || device.latest_result.transition_identifiable === true,
          };
          device.latest_result.unavailable_detail = _v3UnavailableText(recordReason, model);
        }
      }
    }
  }
  // Dev.44: a scene step can arrive only on the newest stored record while the
  // /devices row still carries the honest flat reason (``negative_estimate`` or
  // ``shared_ct_mapping_unconfirmed``).  The hero and the Estimate card read
  // the adapted result, while the next step reads the model; keep both on the
  // scene wording so one device page never tells two stories.
  if (model.is_scene_estimate === true && device.latest_result
    && typeof device.latest_result === 'object') {
    const resultReason = device.latest_result.unavailable_reason
      || model.unavailable_reason;
    device.latest_result = {
      ...device.latest_result,
      is_scene_estimate: true,
    };
    if (resultReason) {
      device.latest_result.unavailable_detail = _v3UnavailableText(resultReason, model);
    }
  }
  // Dev.46: separate the confirmed numeric story from newer placeholder rows.
  const orderedRecordsForModel = _newestFirst(
    Array.isArray(v3data.records) ? v3data.records : [],
    (r) => _timeValue(r && (r.created_at ?? r.timestamp ?? r.updated_at)),
  );
  const newestRec = orderedRecordsForModel[0] || null;
  const numericConfirmed = numericNow && !(newestRec && _recordIsNumericPlaceholder(newestRec));
  if (numericNow) {
    model.numeric_estimate = true;
    const timeOf = (r) => (r && (r.created_at ?? r.timestamp ?? r.updated_at)) || null;
    const timeMs = (r) => {
      const t = timeOf(r);
      const ms = t ? Date.parse(String(t)) : NaN;
      return Number.isFinite(ms) ? ms : null;
    };
    const confirmedCandidates = orderedRecordsForModel.filter(_recordIsConfirmedNumeric);
    const displayedPoint = model.point_w !== null && model.point_w !== undefined
      ? Number(model.point_w)
      : (device.latest_result && device.latest_result.power_w !== null
        && device.latest_result.power_w !== undefined
        ? Number(device.latest_result.power_w)
        : (device.estimate && device.estimate.point_w !== null
          && device.estimate.point_w !== undefined ? Number(device.estimate.point_w) : null));
    const pointOf = (r) => {
      const est = _recordEstimate(r);
      const pt = r.point_w !== undefined ? r.point_w : est.point_w;
      return pt !== null && pt !== undefined && Number.isFinite(Number(pt)) ? Number(pt) : null;
    };
    const displayedStamp = device.latest_result && device.latest_result.timestamp
      ? device.latest_result.timestamp
      : (device.estimate && device.estimate.updated_at) || (device.latest_result && device.latest_result.updated_at) || null;
    const displayedMs = displayedStamp ? Date.parse(String(displayedStamp)) : NaN;
    const matching = confirmedCandidates.filter((r) => {
      const pt = pointOf(r);
      if (pt === null || displayedPoint === null) return false;
      return Math.abs(pt - displayedPoint) <= 1e-6;
    });
    let numericRec = null;
    if (matching.length) {
      const atOrBefore = Number.isFinite(displayedMs)
        ? matching.filter((r) => {
            const ms = timeMs(r);
            return ms !== null && ms <= displayedMs;
          }).sort((a, b) => (timeMs(b) ?? 0) - (timeMs(a) ?? 0))
        : [];
      numericRec = atOrBefore[0] || matching.sort((a, b) => {
        const ma = timeMs(a);
        const mb = timeMs(b);
        const da = ma !== null && Number.isFinite(displayedMs) ? Math.abs(ma - displayedMs) : Infinity;
        const db = mb !== null && Number.isFinite(displayedMs) ? Math.abs(mb - displayedMs) : Infinity;
        if (da !== db) return da - db;
        return (mb ?? 0) - (ma ?? 0);
      })[0] || null;
    }
    model.numeric_confirmed = Boolean(numericRec);
    model.confirmed_at = numericRec ? timeOf(numericRec) : null;
    if (numericRec && numericRec.versions && typeof numericRec.versions === 'object') {
      model.numeric_versions = numericRec.versions;
    }
    const numericMv = _numericModelVersionId(numericRec, device, model.model_summary);
    if (numericMv) {
      model.numeric_model_version_id = numericMv;
    }
    if (model.numeric_confirmed) {
      // The confirmed number wins the hero reason even if a placeholder record
      // arrived later; the record stays visible in the history table.
      model.unavailable_reason = '';
      if (device.latest_result && typeof device.latest_result === 'object') {
        device.latest_result = {
          ...device.latest_result,
          unavailable_reason: null,
          unavailable_detail: null,
        };
      }
    }
  }
  if (newestRec && _recordIsNumericPlaceholder(newestRec)
    && (numericNow || model.confirmed_at)) {
    model.newest_event = {
      at: newestRec.created_at || newestRec.timestamp || null,
      text: _recordReasonText(newestRec) || null,
      record_status: newestRec.record_status || newestRec.status || null,
      estimate_status: newestRec.estimate_status || null,
      point_w: newestRec.point_w !== undefined ? newestRec.point_w
        : _recordEstimate(newestRec).point_w,
    };
  }
  model.models_error = base.modelsError || null;
  model.model_error = base.modelsError || null;
  model.model_payload = modelState.payload;
  model.model_summary = _learnedModelSummary(modelState);
  // Version triple: compare the estimate's triple to the active matrix triple.
  const activeTriple = matrix && matrix.versions && typeof matrix.versions === 'object'
    ? matrix.versions : null;
  const estTriple = model.numeric_versions || model.versions || null;
  model.version_triple = estTriple;
  if (activeTriple && estTriple && numericNow) {
    const topoOld = activeTriple.topology_version_id && estTriple.topology_version_id
      && String(activeTriple.topology_version_id) !== String(estTriple.topology_version_id);
    const mapOld = activeTriple.mapping_version_id && estTriple.mapping_version_id
      && String(activeTriple.mapping_version_id) !== String(estTriple.mapping_version_id);
    model.version_triple_stale = Boolean(topoOld || mapOld);
  }
  const summaryNow = model.model_summary;
  if (numericNow && summaryNow) {
    if (model.numeric_model_version_id) {
      model.estimate_model_version = _versionPlainLabel(model.numeric_model_version_id);
    }
    model.active_model_version = summaryNow.version !== null && summaryNow.version !== undefined
      ? `v${summaryNow.version}` : null;
  }
  // dev.53 P12: the active learned model is a provenance fact on its own; name
  // it even when the stored estimate recorded no model version (E8: /devices
  // model_version_id is contract provenance only, /models/{id} is authoritative).
  if (!model.active_model_version && model.model_summary
    && model.model_summary.version !== null && model.model_summary.version !== undefined) {
    model.active_model_version = `v${model.model_summary.version}`;
  }
  const cellFacts = deviceCellFacts(cells, staleMap);

  // dev.58 item 7 + dev.60 item 1: wire the residual decomposition card to the
  // device page, scoped to this load's source reader.  The engine returns the
  // reader's residual POINTS for `?reader_id=`; without `limit` that series is
  // unbounded (tens of thousands of rows), so ask for the newest 25.  A
  // missing/failed/empty payload, or a reader query that only answers with the
  // global 500-row `components` shape (old fixture / older engine), omits the
  // card quietly — never render other readers' components on the device page.
  const sourceReaderCandidates = [
    ...(Array.isArray(device && device.source_reader_ids) ? device.source_reader_ids : []),
    ...(device && device.estimate && Array.isArray(device.estimate.source_reader_ids)
      ? device.estimate.source_reader_ids : []),
    ...(device && device.latest_result && Array.isArray(device.latest_result.source_reader_ids)
      ? device.latest_result.source_reader_ids : []),
  ].filter((v) => v !== null && v !== undefined && String(v) !== '')
    .map((v) => String(v));
  const sourceReaderId = sourceReaderCandidates.length ? sourceReaderCandidates[0] : null;
  let residualCard = null;
  if (sourceReaderId && !offTree) {
    const residuals = await get(
      '/residuals?reader_id=' + encodeURIComponent(sourceReaderId) + '&limit=25', signal
    ).catch(() => null);
    if (signal.aborted) return;
    const residualPoints = residuals && Array.isArray(residuals.points) ? residuals.points : [];
    if (residualPoints.length) {
      residualCard = residualDecompositionCard(residuals, { devices: maps.devices, readers: maps.readers });
    }
  }
  const result = device.latest_result || null;
  const topology = device.topology || null;
  const mapped = Boolean(placed && placed.has(String(deviceId))) && !offTree;
  const hasEstimate = !offTree && (Boolean(result) || Boolean(matrixRow && matrixRow.estimate));
  const entry = offTree ? null : (matrixRow || null);

  root.append(
    el('div', { class: 'page-head' }, [
      el('div', {}, [
        el('div', { style: 'display:flex;gap:10px;align-items:center;margin-bottom:4px' }, [
          el('a', { class: 'btn btn-sm btn-ghost', href: '#/devices' }, '← Devices'),
        ]),
        el('h1', {}, device.name || device.device_id || 'Device'),
        _caseOnlyNote(maps),
      ]),
      el('div', { class: 'head-actions' }, [
        el('button', {
          class: 'btn btn-sm',
          type: 'button',
          onclick: () => downloadExport(device.device_id),
        }, 'Download JSON'),
        el('button', {
          class: 'btn btn-sm btn-ghost',
          type: 'button',
          onclick: () => copyExport(device.device_id),
        }, 'Copy export'),
      ]),
    ])
  );

  // dev.60 item 3: the shared status banner (e.g. Home Assistant not
  // connected) on the device detail page, same model as Overview/Devices.
  // The render helper keeps this view to one direct statusBanner call
  // (the shared-view wiring pin in test_panel_reasons).
  if (canLoadDetail) root.append(_devicesStatusBanner(health, status, snapshot));

  const placementSentence = knownUnplaced
    ? `This load is linked to Home Assistant but not placed on the active topology yet — no power estimate can be published for it until it is placed on a circuit.`
    : (offTree
      ? `This load is not placed on the active topology yet, but it is still known to the engine — no power estimate can be published for it until it is placed on a circuit.`
      : (concreteRecordReason
        ? `This load is in the active topology; its newest stored record explains why there is no device-level estimate yet.`
        : `The load is in the active topology, but the engine has not published a power estimate for it yet.`));

  if (placed && placed.size && !offTree) {
    root.append(el('p', { class: 'stat-hint device-placement' }, 'Placement: this load is in the active topology.'));
  } else if (placed && placed.size && offTree && !implausibleRow) {
    root.append(el('p', { class: 'stat-hint device-placement off-tree' }, 'Placement: this load is not placed on the active topology yet.'));
  }

  if (implausibleRow) {
    // Dev.65: hero Power — with the implausible reason, one next step (mapping
    // repair, not placement), one also-not-placed hint (unplaced rows only);
    // the note itself is rendered once by observedByReadersCard.
    const resultNow = implausibleResult || {
      v3: true,
      source: 'inference',
      status: 'unknown',
      identifiability: 'insufficient_evidence',
      power_w: null,
      power_w_is_placeholder: true,
      unavailable_reason: IMPLAUSIBLE_CT_REASON,
    };
    const cellMapsNow = deviceCellFacts(cells, staleMap);
    root.append(deviceHero(device, resultNow, model));
    const step = absentNextStep({
      identifiability: cellMapsNow.identifiability || model.identifiability,
      group_id: cellMapsNow.group_id || model.group_id,
      cell_count: cellMapsNow.cell_count,
      cell_status: cellMapsNow.status,
      mapping_status: cellMapsNow.mapping_status,
      unavailable_reason: IMPLAUSIBLE_CT_REASON,
      reader_label: model.reader_label,
      mapped: false,
      has_model: Boolean(_learnedModelSummary(modelState)),
      is_scene_estimate: false,
      stale: model.stale === true || cellMapsNow.stale === true,
      stale_reason: model.stale_reason || cellMapsNow.stale_reason || null,
    });
    root.append(el('div', { class: 'next-step-panel' }, [
      step ? el('p', { class: 'next-step' }, step.text) : null,
      offTree
        ? el('p', { class: 'stat-hint implausible-also-off-tree' },
            'Also not placed on the active topology yet — it has no circuit mapping edge.')
        : null,
      el('p', { class: 'stat-hint' }, [
        'Plain-language guide to ',
        el('a', { class: 'help-link', href: '#/help' }, 'Help'),
        ' — identifiability means whether this load’s power can be told apart from other loads on the same circuit; bounds are the lowest and highest watts the engine can honestly give.',
      ]),
    ]));
    const cardMaps = { devices: maps.devices, readers: maps.readers };
    mainColNoEstimate(root, device, model, cardMaps, modelState, staleMap);
    return;
  }

  if (offTree || (!hasEstimate && !topology)) {
    const reason = _estimateAbsentReason({
      identifiability: cellFacts.identifiability || model.identifiability,
      unavailable_reason: model.unavailable_reason,
      group_id: cellFacts.group_id,
      cell_count: cellFacts.cell_count,
      cell_status: cellFacts.status,
      mapping_status: cellFacts.mapping_status,
      mapped,
      is_scene_estimate: model.is_scene_estimate === true,
    }, model.reader_label);
    // P1-8: the absence is explained in plain words, with the technical term
    // kept as a secondary hint and a concrete "What to do" line that names the
    // place to act.  The matrix cell is explained as one load × one reader.
    const pairings = cellFacts.cell_count;
    const pairingVerb = pairings === 1 ? 'observes' : 'observe';
    const pairingReport = pairings === 1 ? 'reports' : 'report';
    const pairingCover = pairings === 1 ? 'covers' : 'cover';
    const learned = _learnedModelSummary(modelState);
    const cellDetail = cellFacts.cell_count
      ? (cellFacts.identifiability === 'identifiable'
        ? `A matrix cell is one pairing of one load with one reader; ${cellFacts.cell_count} such pairing${pairings === 1 ? '' : 's'} ${pairingCover} this load with per-reader estimates, but they are cell evidence and no device-level estimate has been published yet.`
        : `A matrix cell is one pairing of one load with one reader; ${cellFacts.cell_count} such pairing${pairings === 1 ? '' : 's'} ${pairingVerb} this load and ${pairingReport} ${label(cellFacts.identifiability || 'unknown')} / ${label(cellFacts.status || 'unknown')}, so ${String(reason).replace(/^not yet/, 'not yet')}.`)
      : `${reason.charAt(0).toUpperCase()}${reason.slice(1)}. A matrix cell is one pairing of one load with one reader.`;
    // Dev.41 item 1: when the blocker is an unconfirmed shared-circuit mapping,
    // more training is not what is missing; say that plainly instead of the
    // generic "tell it apart from other loads" training sentence.
    const learnedLine = _learnedModelBlockerLine(learned, _sharedMappingBlocker(model, cellFacts));
    const parts = [];
    if (entry && entry.operating_state) {
      parts.push(`Entry state: ${titleCase(String(entry.operating_state))}.`);
    } else if (!cellFacts.cell_count) {
      parts.push('Entry state: unknown.');
    }
    parts.push(cellDetail);
    const step = offTree
      ? { text: 'What to do: place this load on a circuit in Topology — it is not part of the active topology and has no estimate until then.', href: '#/topology', linkText: 'Topology' }
      : absentNextStep({
          identifiability: cellFacts.identifiability || model.identifiability,
          group_id: cellFacts.group_id || model.group_id,
          cell_count: cellFacts.cell_count,
          cell_status: cellFacts.status,
          mapping_status: cellFacts.mapping_status,
          unavailable_reason: model.unavailable_reason || (result && result.unavailable_reason),
          reader_label: model.reader_label,
          mapped,
          has_model: Boolean(learned),
          is_scene_estimate: model.is_scene_estimate === true,
          stale: model.stale === true || cellFacts.stale === true,
          stale_reason: model.stale_reason || cellFacts.stale_reason || null,
        });
    root.append(
      emptyState(
        'No estimate yet for this device',
        `${placementSentence} ${parts.join(' ')}${learnedLine ? ` ${learnedLine}` : ''}${learnedLine ? '' : ' It appears here once inference produces one.'}`
      )
    );
    root.append(el('div', { class: 'next-step-panel' }, [
      el('p', { class: 'next-step' }, step.text),
      el('p', { class: 'stat-hint' }, [
        'Plain-language guide to ',
        el('a', { class: 'help-link', href: '#/help' }, 'Help'),
        ' — identifiability means whether this load’s power can be told apart from other loads on the same circuit; bounds are the lowest and highest watts the engine can honestly give.',
      ]),
    ]));
    if (knownUnplaced) root.append(deviceRecentTogglesCard(recentEvents));
    const cardMaps = { devices: maps.devices, readers: maps.readers };
    mainColNoEstimate(root, device, model, cardMaps, modelState, staleMap);
    return;
  }

  const mainCol = el('div', { style: 'display:flex;flex-direction:column;gap:16px' });
  const sideCol = el('div', { class: 'detail-side' });

  // P1-8: an unknown / unavailable estimate names the plain next step right
  // under its explanation, with a Help link for the terms.
  const hasResultPower = result && result.power_w !== null && result.power_w !== undefined
    && Number.isFinite(Number(result.power_w)) && result.power_w_is_placeholder !== true;
  if (!hasResultPower) {
    const step = absentNextStep({
      identifiability: model.identifiability || (result && result.identifiability),
      group_id: model.group_id || (result && result.group_id),
      cell_count: model.observed_by ? model.observed_by.length : cellFacts.cell_count,
      mapping_status: cellFacts.mapping_status,
      unavailable_reason: model.unavailable_reason || (result && result.unavailable_reason),
      reader_label: model.reader_label,
      mapped,
      has_model: Boolean(_learnedModelSummary(modelState)),
      is_scene_estimate: model.is_scene_estimate === true,
      stale: model.stale === true || cellFacts.stale === true,
      stale_reason: model.stale_reason || cellFacts.stale_reason || null,
    });
    const learnedLine = _learnedModelBlockerLine(
      _learnedModelSummary(modelState),
      _sharedMappingBlocker(model, cellFacts),
    );
    root.append(el('div', { class: 'next-step-panel' }, [
      el('p', { class: 'next-step' }, step.text),
      learnedLine ? el('p', { class: 'stat-hint learned-blocker-line' }, learnedLine) : null,
      el('p', { class: 'stat-hint' }, [
        'Plain-language guide to ',
        el('a', { class: 'help-link', href: '#/help' }, 'Help'),
        ' — identifiability means whether this load’s power can be told apart from other loads on the same circuit; bounds are the lowest and highest watts the engine can honestly give.',
      ]),
    ]));
  }

  mainCol.append(deviceHero(device, result, model));
  mainCol.append(deviceHistoryCard(device, { records: model.records, model }));
  mainCol.append(deviceEvidenceCard(result, model));
  // U2 v3: status / identifiability / bounds / group / provisional, the
  // "Observed by readers" row drill, and mapping/model history.
  const cardMaps = { devices: maps.devices, readers: maps.readers };
  // dev.52 item 6: the Estimate foot must say "latest stored record" when the
  // estimate was not refreshed in the current snapshot (source reader stale/
  // unread, or updated_at much older than the snapshot's computed_at).  With
  // no snapshot/freshness payload the legacy "latest reading" wording stays
  // so older payloads render unchanged.
  {
    const snapObj = snapshot && typeof snapshot === 'object' ? snapshot : null;
    const computedAt = snapObj ? (snapObj.computed_at || snapObj.observed_at || null) : null;
    const updatedAt = model.updated_at || model.confirmed_at || null;
    const srcReaders = [...new Set([
      ...(model.observed_by || []).map((r) => r && r.reader_id),
      ...((device && device.estimate && Array.isArray(device.estimate.source_reader_ids))
        ? device.estimate.source_reader_ids : []),
      ...((device && device.latest_result && Array.isArray(device.latest_result.source_reader_ids))
        ? device.latest_result.source_reader_ids : []),
    ].filter(Boolean).map(String))];
    const lossStale = Boolean(model.stale)
      || (reporting && srcReaders.some((rid) => reporting.stateOf(rid) !== 'fresh'));
    const updMs = updatedAt ? Date.parse(String(updatedAt)) : NaN;
    const compMs = computedAt ? Date.parse(String(computedAt)) : NaN;
    // 15 minutes: a live estimate can lag the snapshot by seconds or a few
    // minutes of inference cadence; a stored record is hours old.
    const olderThanSnapshot = Number.isFinite(updMs) && Number.isFinite(compMs)
      && (compMs - updMs) > 15 * 60 * 1000;
    const staleBySnapshot = lossStale || olderThanSnapshot;
    const hasNumericPoint = !offTree && device && device.estimate
      ? (device.estimate.point_w !== null && device.estimate.point_w !== undefined
        && Number.isFinite(Number(device.estimate.point_w))
        && String(device.estimate.status || '').toLowerCase() !== 'unknown'
        && String(device.estimate.unavailable_reason || '') !== 'not_yet_estimated')
      : (model.numeric_estimate === true);
    // dev.53 P5: only a numeric estimate can be called the latest reading;
    // a not-yet-estimated load has no reading to point at.
    const noEstimateFoot = 'No estimate yet — the engine has not published a numeric estimate for this load.';
    model.estimate_foot = !hasNumericPoint
      ? noEstimateFoot
      : (!snapObj || !computedAt
        ? 'Status and bounds come from the engine’s latest reading for this load.'
        : (staleBySnapshot && updatedAt
          ? `Status and bounds come from the engine’s latest stored record for this load (updated ${clock(updatedAt)}); it is not a live reading.`
          : 'Status and bounds come from the engine’s latest reading for this load.'));
  }
  mainCol.append(v3DeviceEstimateCard(model));
  const learnedCard = learnedModelCard(modelState, model);
  if (learnedCard) mainCol.append(learnedCard);
  mainCol.append(observedByReadersCard(model, cardMaps, staleMap));
  mainCol.append(v3HistoryCard(model, cardMaps));
  const scopeCard = endpointScopeCard(model);
  if (scopeCard) mainCol.append(scopeCard);
  // Additive B4-UIb: this device's model versions come from the /models payload
  // this view already fetches, so no extra request is needed.
  const versionCard = versionHistoryCard(topology, models, null, device.name || null);
  if (versionCard) mainCol.append(versionCard);
  if (device.configuration) mainCol.append(deviceConfigurationCard(device.configuration));
  if (residualCard) mainCol.append(residualCard);

  sideCol.append(deviceSourceCard(result, model));
  sideCol.append(deviceTierCard(result, model));
  sideCol.append(deviceModelCard(device, models, model));
  if (topology) sideCol.append(deviceTopologyCard(topology));

  root.append(el('div', { class: 'detail-layout' }, [mainCol, sideCol]));
}

// Item 221: recent HA toggles of a known-unplaced linked load.  Visible (never
// hidden in a collapsed block) so the owner can see the load is active while
// still honest that no watts are estimated.
function deviceRecentTogglesCard(events) {
  const rows = (Array.isArray(events) ? events : []).filter((e) => e && typeof e === 'object');
  const body = rows.length
    ? el('div', { class: 'table-wrap' }, [
        el('table', { class: 'data recent-toggles' }, [
          el('thead', {}, [el('tr', {}, [
            el('th', {}, 'When'),
            el('th', {}, 'Entity'),
            el('th', {}, 'Change'),
          ])]),
          el('tbody', {}, rows.map((e) => el('tr', {}, [
            el('td', {}, String(e.observed_at || '—')),
            el('td', {}, String(e.entity_id || '—')),
            el('td', {}, `${String(e.from_state ?? '—')} → ${String(e.to_state ?? '—')}`),
          ]))),
        ]),
      ])
    : el('p', { class: 'stat-hint' }, 'No toggle events recorded yet.');
  return card('Recent toggles', [body], { foot: 'Home Assistant state changes for the entities linked to this load.' });
}

// The extra cards shown for a topology load with no estimate yet: the v3
// estimate card explains the absence, and the mapping/model history still
// renders whatever the engine published.
function mainColNoEstimate(root, device, model, maps = null, modelState = null, staleMap = null) {
  // dev.54 F10: this path is only reached when no estimate exists (unplaced,
  // unknown or off-tree); the Estimate card foot must say so, never "latest
  // reading for this load".
  if (model && typeof model === 'object') {
    model.estimate_foot = 'No estimate yet — the engine has not published a numeric estimate for this load.';
  }
  const mainCol = el('div', { style: 'display:flex;flex-direction:column;gap:16px' });
  mainCol.append(v3DeviceEstimateCard(model));
  const learnedCard = learnedModelCard(modelState, model);
  if (learnedCard) mainCol.append(learnedCard);
  mainCol.append(observedByReadersCard(model, maps, staleMap));
  mainCol.append(v3HistoryCard(model, maps));
  root.append(el('div', { class: 'detail-layout' }, [mainCol]));
}

// A device row from the Matrix row tree, with its optional published estimate
// derived from the row's cells.  Returns null when the id is not a device row.
function _matrixDeviceRow(matrix, deviceId) {
  if (!matrix || !Array.isArray(matrix.rows) || !deviceId) return null;
  const stack = [...matrix.rows];
  while (stack.length) {
    const node = stack.pop();
    if (!node || typeof node !== 'object') continue;
    if (Array.isArray(node.children)) stack.push(...node.children);
    if (String(node.kind || '') === 'device' && String(node.row_id) === String(deviceId)) {
      return {
        row_id: String(node.row_id),
        label: node.label ? String(node.label) : String(deviceId),
        operating_state: node.operating_state || null,
        estimate: null,
      };
    }
  }
  return null;
}

// Dev.46: a confirmed numeric estimate is a published point value with no
// unavailable reason and no provisional flag.  Only that shape is allowed to
// explain itself as the number; a newer placeholder record is separate history.
function _numericEstimate(result) {
  if (!result || typeof result !== 'object') return false;
  if (result.power_w === null || result.power_w === undefined) return false;
  if (!Number.isFinite(Number(result.power_w))) return false;
  if (result.power_w_is_placeholder === true) return false;
  if (result.provisional === true) return false;
  if (result.unavailable_reason) return false;
  const status = String(result.status || '').toLowerCase();
  return ['estimated', 'measured', 'allocated'].includes(status);
}

function _numericModel(m) {
  if (!m || m.has_estimate === false) return false;
  if (m.point_w === null || m.point_w === undefined) return false;
  if (!Number.isFinite(Number(m.point_w))) return false;
  if (m.provisional === true) return false;
  if (m.unavailable_reason) return false;
  const status = String(m.status || '').toLowerCase();
  return ['estimated', 'measured', 'allocated'].includes(status);
}

// dev.48: every panel stamp is explicit UTC, never the browser's local zone.
// A bare local time beside an engine record cannot be compared with the
// engine logs or another operator's screen.
const _stamp = (iso) => {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())} UTC`;
};

// dev.48: a reason sentence is joined into a longer note with its own
// punctuation (``; `` or `` — ``), so a trailing stop/semicolon is trimmed
// first and the line never reads ``confirmed yet.;`` or ``off..``.
const _trimStop = (text) => String(text === null || text === undefined ? '' : text)
  .trim()
  .replace(/[.;]+$/, '')
  .trim();

// dev.48: the confirmed numeric record is a stored estimate; readings are not
// inferred from its age, but after a day the hero says the figure has not been
// refreshed by current readings.  Returns "" for a fresh (or absent/dateless)
// record so the caller can append it directly.  Takes ``now`` for tests.
const numericFreshness = (confirmedAt, now = Date.now()) => {
  if (!confirmedAt) return '';
  const t = Date.parse(String(confirmedAt));
  if (!Number.isFinite(t)) return '';
  const ageMs = Number(now) - t;
  if (!Number.isFinite(ageMs) || ageMs <= 24 * 60 * 60 * 1000) return '';
  const days = Math.floor(ageMs / (24 * 60 * 60 * 1000));
  return ` (${days} day${days === 1 ? '' : 's'} ago — stored estimate, not refreshed by current readings)`;
};

function _recordEstimate(r) {
  return r && r.estimate && typeof r.estimate === 'object' ? r.estimate : {};
}

function _recordReasonText(r) {
  const est = _recordEstimate(r);
  const reason = _str(r && r.unavailable_reason) || _str(est.unavailable_reason);
  if (!reason) return null;
  return _v3UnavailableText(reason, {
    is_scene_estimate: (r && r.is_scene_estimate === true) || est.is_scene_estimate === true,
    decrease_w: (r && r.decrease_w !== undefined && r.decrease_w !== null) ? r.decrease_w : est.decrease_w,
    transition: _str(r && r.transition) || _str(est.transition),
    transition_identifiable: (r && r.transition_identifiable === true) || est.transition_identifiable === true,
  });
}

function _newestRecord(records) {
  const ordered = _newestFirst(Array.isArray(records) ? records : [],
    (r) => _timeValue(r && (r.created_at ?? r.timestamp ?? r.updated_at)));
  return ordered[0] || null;
}

function _recordIsNumericPlaceholder(r) {
  if (!r || typeof r !== 'object') return false;
  const est = _recordEstimate(r);
  const point = r.point_w !== undefined ? r.point_w : est.point_w;
  const numeric = point !== null && point !== undefined && Number.isFinite(Number(point));
  const reason = _str(r.unavailable_reason) || _str(est.unavailable_reason);
  const status = String(r.estimate_status || est.status || '').toLowerCase();
  const recStatus = String(r.record_status || r.status || '').toLowerCase();
  // Dev.65: an unresolved or provisional record is never the confirmed story.
  if (recStatus === 'unresolved' || recStatus === 'provisional') return true;
  if (est.status && String(est.status).toLowerCase() === 'unresolved') return true;
  if (reason) return true;
  if (!numeric) return true;
  return !['estimated', 'measured', 'allocated'].includes(status);
}

// Dev.65 (F3b): a record is a candidate for the confirmed numeric story only
// when its own record status is confirmed, it carries no unavailable reason,
// and its point is a finite numeric estimate.
function _recordIsConfirmedNumeric(r) {
  if (!r || typeof r !== 'object') return false;
  const est = _recordEstimate(r);
  const point = r.point_w !== undefined ? r.point_w : est.point_w;
  if (point === null || point === undefined || !Number.isFinite(Number(point))) return false;
  const reason = _str(r.unavailable_reason) || _str(est.unavailable_reason);
  if (reason) return false;
  const status = String(r.estimate_status || est.status || '').toLowerCase();
  if (!['estimated', 'measured', 'allocated'].includes(status)) return false;
  const recStatus = String(r.record_status || r.status || '').toLowerCase();
  return recStatus === 'confirmed';
}

// Dev.65: the model version recorded on a numeric record (flat or estimate),
// or on the row/device estimate, else the active model itself.  The live
// record keeps it on ``estimate.model_version_id``, never flat.
function _numericModelVersionId(numericRec, device, activeSummary) {
  const rec = numericRec && typeof numericRec === 'object' ? numericRec : null;
  const recEst = rec && rec.estimate && typeof rec.estimate === 'object' ? rec.estimate : null;
  const row = device && typeof device === 'object' ? device : null;
  const rowEst = row && row.estimate && typeof row.estimate === 'object' ? row.estimate : null;
  const candidates = [
    rec && (rec.model_version_id || rec.model_id),
    recEst && (recEst.model_version_id || recEst.model_id),
    row && (row.model_version_id || row.model_id),
    rowEst && (rowEst.model_version_id || rowEst.model_id),
  ];
  for (const c of candidates) {
    if (c !== null && c !== undefined && String(c) !== '') return String(c);
  }
  if (activeSummary && activeSummary.version_id) return String(activeSummary.version_id);
  return null;
}

function deviceHero(device, result, model = null) {
  const hasPower = result !== null && result.power_w !== null && result.power_w !== undefined
    && Number.isFinite(Number(result.power_w)) && result.power_w_is_placeholder !== true;
  const estimate = (device && device.estimate) || {};
  const stale = Boolean(result && result.stale === true);
  const staleReason = (result && result.stale_reason) || (model && model.stale_reason) || null;
  const readerLoss = (result && result.reader_loss_message) || (model && model.reader_loss_message) || null;
  const notReporting = Boolean((result && result.reader_not_reporting === true)
    || (model && model.reader_not_reporting === true));
  const decrease = (result && result.decrease_w !== null && result.decrease_w !== undefined)
    ? result.decrease_w : estimate.decrease_w;
  const reason = hasPower ? null : absentReason('card', {
    identifiability: (result && result.identifiability) || estimate.identifiability,
    unavailable_reason: (result && result.unavailable_reason) || estimate.unavailable_reason,
    reader_label: (model && model.reader_label) || null,
    is_scene_estimate: (result && result.is_scene_estimate === true)
      || estimate.is_scene_estimate === true,
    decrease_w: decrease,
    transition: (result && result.transition) || estimate.transition,
    group_id: (result && result.group_id) || estimate.group_id,
    confidence_tier: (result && result.confidence_tier) || estimate.confidence_tier,
    model_validity: (result && result.model_validity) || estimate.model_validity,
    stale: Boolean(result && result.stale === true),
    stale_reason: (result && result.stale_reason) || null,
  });
  return el('section', { class: 'card' }, [
    el('div', { class: 'card-body' }, [
      el('div', { class: 'detail-hero' }, [
        el('div', {}, [
          el('div', { class: 'stat-label' }, hasPower ? 'Estimated power' : 'Power'),
          el('div', { class: 'big' }, [
            hasPower ? num(result.power_w, Math.abs(Number(result.power_w)) >= 100 ? 0 : 1) : '—',
            hasPower ? ' ' : null,
            el('span', { class: 'unit' }, hasPower ? 'W' : ''),
          ]),
          !hasPower
            ? el('p', { class: 'stat-hint', style: 'margin-top:6px;max-width:40ch' },
                'No honest device-level value. The load stays in the unknown residual.')
            : null,
          reason
            ? el('p', { class: 'stat-hint absent-reason', style: 'margin-top:4px;max-width:40ch' }, reason)
            : null,
          hasPower && model && model.confirmed_at && !notReporting
            ? (String(model.status || '').toLowerCase() === 'measured'
              && String(model.method || '').toLowerCase() === 'direct_reading'
              ? el('p', { class: 'stat-hint estimate-confirmed-note estimate-measured-note', style: 'margin-top:4px;max-width:52ch' },
                  `Directly measured reading — one reader sees this load alone, so the reading is the estimate (${_stamp(model.confirmed_at)}`
                  + `${numericFreshness(model.confirmed_at)}).`)
              : el('p', { class: 'stat-hint estimate-confirmed-note', style: 'margin-top:4px;max-width:52ch' },
                  `Confirmed numeric estimate — from the confirmed stored record at ${_stamp(model.confirmed_at)}`
                  + `${_v3MethodText(model.method) ? `, ${_v3MethodText(model.method)}` : ''}`
                  + `${numericFreshness(model.confirmed_at)}.`))
            : (hasPower && model && model.numeric_estimate === true && !model.confirmed_at && !notReporting
              ? el('p', { class: 'stat-hint stored-numeric-note', style: 'margin-top:4px;max-width:52ch' },
                  'Stored numeric estimate — no matching confirmed record found')
              : null),
          hasPower && readerLoss
            ? el('p', { class: 'stat-hint absent-reason reader-loss-caveat', style: 'margin-top:4px;max-width:52ch' },
                readerLoss)
            : null,
          stale
            ? el('p', { class: 'stat-hint absent-reason stale-reason', style: 'margin-top:4px;max-width:52ch' },
                `Reader stale — ${staleReason || 'no recent sample'}. This last stored value is not a fresh reading.`)
            : null,
          !hasPower && result && result.unavailable_detail
            ? el('p', { class: 'stat-hint', style: 'margin-top:4px;max-width:52ch' }, result.unavailable_detail)
            : null,
        ]),
        el('div', { class: 'meta' }, [
          notReporting
            ? badge('Reader not reporting', 'warn', { dot: true })
            : stale
              ? badge('Stale reader', 'warn', { dot: true })
              : (result ? badge(label(result.source), sourceTone(result.source), { dot: true }) : null),
          !stale && !notReporting && result && result.confidence_tier ? tierBadge(result.confidence_tier) : null,
          result && result.energy_kwh !== null && result.energy_kwh !== undefined
            ? el('span', { class: 'chip' }, kWh(result.energy_kwh))
            : null,
          result && result.operating_stage
            ? el('span', { class: 'chip' }, `Stage: ${titleCase(result.operating_stage)}`)
            : null,
        ]),
      ]),
    ]),
    el('div', { class: 'card-foot' }, [
      el('span', {}, `Last update ${ago(result && result.timestamp)}`),
      result && result.measurement_age_seconds !== undefined
        ? el('span', {}, ` · Measurement age ${duration(result.measurement_age_seconds)}`)
        : null,
    ]),
  ]);
}

//: Rows shown in the Inference records and Recent history tables.
const RECORD_LIMIT = 12;

const _timeValue = (value) => {
  if (!value) return null;
  const t = Date.parse(String(value));
  return Number.isFinite(t) ? t : null;
};

// Newest-first order for an append-only chain. Rows with a usable timestamp
// sort descending; rows without one keep the API's oldest-first chain order
// reversed, so the last stored row is always shown first.
function _newestFirst(rows, timeOf) {
  return rows
    .map((row, index) => ({ row, index, t: timeOf(row) }))
    .sort((a, b) => {
      if (a.t !== null && b.t !== null) {
        if (a.t !== b.t) return b.t - a.t;
        return b.index - a.index;
      }
      if (a.t === null && b.t === null) return b.index - a.index;
      return a.t === null ? 1 : -1;
    })
    .map((entry) => entry.row);
}

function deviceHistoryCard(device, context = null) {
  const rawHistory = Array.isArray(device.history) ? device.history : [];
  const history = _newestFirst(rawHistory, (row) => _timeValue(row && row.timestamp));
  if (!history.length) {
    const latest = device.latest_result && typeof device.latest_result === 'object'
      ? device.latest_result : null;
    const estimate = device.estimate && typeof device.estimate === 'object'
      ? device.estimate : null;
    const ctx = context && typeof context === 'object' ? context : null;
    const records = Array.isArray(ctx && ctx.records) ? ctx.records : null;
    const measured = Boolean((latest
      && String(latest.status || '').toLowerCase() === 'measured')
      || (estimate && String(estimate.status || '').toLowerCase() === 'measured'));
    if (measured) {
      // A directly measured load still has stored records: direct measured
      // readings, not estimates. With no stored rows, keep the plain note.
      const source = String((latest && latest.source) || (estimate && estimate.source) || '').toLowerCase();
      const isPlug = source === 'direct_measured' || source === 'direct_reading' || source === 'plug';
      const count = records ? records.length : 0;
      const note = count > 0
        ? `Measured directly — ${isPlug ? 'this load is read from a plug' : 'this load is read from its own sensor'}. `
          + `The engine keeps ${count} stored record${count === 1 ? '' : 's'} for it; `
          + `${count === 1 ? 'it is a direct measured reading, not an estimate, and is' : 'they are direct measured readings, not estimates, and are'} listed below.`
        : (isPlug
          ? 'Measured directly — this load is read from a plug, so the engine keeps no estimate history for it.'
          : 'Measured directly — this load is read from its own sensor, so the engine keeps no estimate history for it.');
      return card('History', [
        el('p', { class: 'stat-hint measured-history-note' }, note),
      ]);
    }
    // Branch on what the engine actually returned: stored records (when the
    // caller passes them) or, for direct 1-arg callers, an update timestamp.
    // The adapted /devices entries always carry ``estimate`` (even status
    // "unknown"), so that field alone cannot mean the engine has run.
    const hasRecords = records ? records.length > 0 : false;
    // The adapted /devices entries always carry ``estimate`` (even status
    // "unknown"), so only an actual stored row or an engine update timestamp
    // means inference has touched this load.
    const hasRun = Boolean(device.updated_at || (latest && latest.timestamp)
      || (estimate && estimate.updated_at)) || hasRecords;
    if (hasRecords) {
      const shown = Math.min(records.length, RECORD_LIMIT);
      const model = ctx && ctx.model ? ctx.model : null;
      const newestEvent = model && model.newest_event ? model.newest_event : null;
      const confirmAt = model && model.confirmed_at ? model.confirmed_at : null;
      return card('History', [
        el('p', { class: 'stat-hint' },
          `The Inference records table below shows the latest ${shown} of ${records.length} interpretation record${records.length === 1 ? '' : 's'}, newest first.`),
        newestEvent && confirmAt
          ? el('p', { class: 'stat-hint placeholder-note' },
              `The newest stored record${newestEvent.at ? ` (${_stamp(newestEvent.at)})` : ''} is a placeholder`
              + `${newestEvent.text ? ` — ${_trimStop(newestEvent.text)}` : ''}; the estimate above is the newest confirmed numeric record at ${_stamp(confirmAt)}.`)
          : (newestEvent && model.numeric_estimate === true && !model.confirmed_at
            ? el('p', { class: 'stat-hint placeholder-note' },
                `The newest stored record${newestEvent.at ? ` (${_stamp(newestEvent.at)})` : ''} is a placeholder`
                + `${newestEvent.text ? ` — ${_trimStop(newestEvent.text)}` : ''}; the stored numeric estimate above has no matching confirmed record.`)
            : null),
      ]);
    }
    const unavailable = estimate && estimate.unavailable_reason
      ? String(estimate.unavailable_reason) : '';
    const shared = unavailable === 'shared_ct_mapping_unconfirmed';
    const scene = unavailable === 'multi_light_scene';
    return card('History', [
      hasRun
        ? emptyState('No estimate history stored yet',
            shared
              ? 'The engine has run, but no estimate history is stored for this load yet. Its readings are on a shared circuit mapping that is not confirmed, so it has no individual estimate.'
              : scene
                ? 'The engine has run, but no estimate history is stored for this load yet. This load changed together with several other loads in one scene, so the step cannot be assigned to it alone.'
                : 'The engine has run, but no estimate history is stored for this load yet.')
        : emptyState('No stored history',
            'Inference results appear here once the engine has run a few cycles for this device.'),
    ]);
  }
  const shownHistory = history.slice(0, RECORD_LIMIT);
  return card(
    'Recent history',
    [
      sparkline(history),
      history.length > shownHistory.length
        ? el('p', { class: 'stat-hint', style: 'margin-top:8px' },
            `Showing the latest ${shownHistory.length} of ${history.length} results, newest first.`)
        : null,
      el('div', { class: 'table-wrap', style: 'margin-top:14px' }, [
        el('table', { class: 'data device-stack' }, [
          el('thead', {}, el('tr', {}, [
            el('th', {}, 'Time'),
            el('th', { class: 'num' }, 'Power'),
            el('th', {}, 'Source'),
            el('th', { class: 'num' }, 'Confidence'),
            el('th', {}, 'Quality'),
            el('th', {}, 'Stage'),
          ])),
          el('tbody', {},
            shownHistory.map((row) =>
              el('tr', {}, [
                el('td', { 'data-label': 'Time' }, ago(row.timestamp)),
                el('td', { class: 'num', 'data-label': 'Power' }, watts(row.power_w)),
                el('td', { 'data-label': 'Source' }, badge(label(row.source), sourceTone(row.source))),
                el('td', { class: 'num', 'data-label': 'Confidence' }, row.confidence === null || row.confidence === undefined ? '—' : percent(row.confidence, 0)),
                el('td', { 'data-label': 'Quality' }, statusBadge(row.quality_status)),
                el('td', { 'data-label': 'Stage' }, row.operating_stage ? titleCase(row.operating_stage) : '—'),
              ])
            )),
        ]),
      ]),
    ],
    { foot: 'Newest first. Historical rows are stored inference results, not re-simulated values.' }
  );
}

function sparkline(history) {
  // ``history`` arrives newest-first from the API, so sort by time before
  // mapping to x: computing the domain from the reversed array produced
  // enormous negative coordinates and painted the polygon across the page.
  const points = history
    .map((row) => ({ t: new Date(row.timestamp).getTime(), v: Number(row.power_w) }))
    .filter((p) => Number.isFinite(p.t) && Number.isFinite(p.v))
    .sort((a, b) => a.t - b.t);
  if (points.length < 2) return el('div', { class: 'stat-hint' }, 'Not enough points for a chart.');

  const w = 600;
  const h = 56;
  const pad = 4;
  const minT = points[0].t;
  const maxT = points[points.length - 1].t;
  const spanT = maxT - minT || 1;
  const maxV = Math.max(1, ...points.map((p) => p.v));
  const minV = Math.min(0, ...points.map((p) => p.v));
  const spanV = maxV - minV || 1;
  const x = (t) => pad + ((t - minT) / spanT) * (w - pad * 2);
  const y = (v) => h - pad - ((v - minV) / spanV) * (h - pad * 2);
  const line = points.map((p) => `${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ');
  const area = `${pad},${h - pad} ${line} ${w - pad},${h - pad}`;

  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('class', 'spark');
  svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
  svg.setAttribute('preserveAspectRatio', 'none');
  svg.setAttribute('role', 'img');
  svg.setAttribute('aria-label', `Power over the last ${points.length} results, peak ${watts(maxV)}`);
  const areaNode = document.createElementNS('http://www.w3.org/2000/svg', 'polygon');
  areaNode.setAttribute('class', 'area');
  areaNode.setAttribute('points', area);
  const lineNode = document.createElementNS('http://www.w3.org/2000/svg', 'polyline');
  lineNode.setAttribute('points', line);
  svg.append(areaNode, lineNode);
  return svg;
}

const _V3_METHOD_LABELS = {
  direct_reading: 'Direct reading',
  joint_delta: 'Joint inference (change)',
  joint_absolute: 'Joint inference (absolute)',
  model_prior: 'Model prior',
  declared: 'Declared configuration',
  none: 'No method — no estimate yet',
};

const _V3_REASON_LABELS = {
  shared_ct_mapping_unconfirmed: 'Shared CT mapping unconfirmed — this load shares a circuit with other loads and its mapping is not confirmed yet.',
  not_yet_estimated: 'Not yet estimated — this load is placed on the active topology, but the engine has not published a power estimate for it yet.',
  multi_light_scene: 'Several lights or devices changed together in one scene — the measured step cannot be assigned to this one load alone.',
  negative_transition_published_as_unknown: 'Switched off — this change shows how much power dropped, not the load’s current power. The next reading or steady estimate replaces this.',
  negative_estimate: 'Stored negative reading — a saved reading before negative power was refused for this load. It is not a real load level and is shown as unknown until the next reading or steady estimate replaces it.',
  off_transition_identified: 'Identified OFF — the switch-off was measured as a power decrease; the remaining load is unknown (never 0 W, never negative) until the next reading or steady estimate.',
  insufficient_evidence: 'Not enough evidence yet — the engine has not seen readings that separate this load.',
  no_model_for_device: 'No learned model for this device yet.',
  implausible_ct_mapping: 'Implausible CT mapping — this light cannot be on a circuit declared as non-lighting; the reading is withheld as implausible.',
};

function _v3MethodText(method) {
  if (!method) return null;
  return _V3_METHOD_LABELS[String(method)] || titleCase(String(method));
}

function _v3UnavailableText(reason, model) {
  if (!reason) return null;
  // Dev.42: a scene step keeps the honest ``negative_estimate`` reason but
  // must read as a scene everywhere, never as one stored negative reading.
  // Dev.43: a scene sibling can also carry shared_ct_mapping_unconfirmed; the
  // scene wording still wins on the reason line.
  if (model && model.is_scene_estimate === true
    && (reason === 'negative_estimate' || reason === 'multi_light_scene'
      || reason === 'shared_ct_mapping_unconfirmed'
      || reason === 'negative_transition_published_as_unknown')) {
    return _V3_REASON_LABELS.multi_light_scene;
  }
  if (reason === 'off_transition_identified') {
    return identifiedOffReason(model);
  }
  if (reason === IMPLAUSIBLE_CT_REASON) {
    const label = _declaredReaderLabel(model && model.reader_label);
    const circuit = label
      ? `this light cannot be on a circuit declared as ${label}`
      : 'this light cannot be on a circuit declared as non-lighting';
    return `Implausible CT mapping — ${circuit}; the reading is withheld as implausible.`;
  }
  if (_V3_REASON_LABELS[reason]) return _V3_REASON_LABELS[reason];
  const ident = String((model && model.identifiability) || '').toLowerCase();
  if (ident === 'non_identifiable' || ident === 'group_identifiable') {
    return 'Not yet an estimate — this load cannot be separated from a shared circuit on its own.';
  }
  if (ident === 'insufficient_evidence') {
    return 'Not yet an estimate — there is not enough evidence yet.';
  }
  return `Not yet an estimate — ${titleCase(String(reason).replace(/_/g, ' '))}.`;
}

// The published confidence dimensions, never blended into one score.  Only
// the dimensions the engine actually assessed are named.
const _CONFIDENCE_DIM_LABELS = [
  ['measurement_quality', 'Measurement quality'],
  ['event_association', 'Event association'],
  ['model_fit', 'Model fit'],
  ['topology_consistency', 'Topology consistency'],
  ['identifiability', 'Identifiability score'],
  ['sample_coverage', 'Sample coverage'],
  ['freshness', 'Freshness'],
];

function _confidenceVector(confidence) {
  if (!confidence || typeof confidence !== 'object') return [];
  return _CONFIDENCE_DIM_LABELS
    .filter(([key]) => typeof confidence[key] === 'number' && Number.isFinite(confidence[key]))
    .map(([key, name]) => [name, percent(confidence[key], 0)]);
}

function deviceEvidenceCard(result, model = null) {
  const m = result || {};
  const v3 = m.v3 === true;
  const v3Lines = [];
  const numeric = model && (model.numeric_confirmed === true || (model.has_estimate !== false
    && typeof model.point_w === 'number' && !model.unavailable_reason && !model.provisional));
  if (v3) {
    if (model && model.stale === true) {
      v3Lines.push(`Reader stale — ${model.stale_reason || 'no recent sample'}. The last stored value is not fresh.`);
    }
    const lossLine = (model && model.reader_loss_message) || m.reader_loss_message || null;
    const notReporting = Boolean((model && model.reader_not_reporting === true)
      || m.reader_not_reporting === true);
    if (lossLine) v3Lines.push(lossLine);
    if (m.unavailable_reason) {
      v3Lines.push(_v3UnavailableText(m.unavailable_reason, model));
    } else if (notReporting) {
      // dev.51: an absent/unknown entity reader never claims plain measurement.
    } else if (String(m.status || '').toLowerCase() === 'measured') {
      v3Lines.push('Directly measured — one reader sees this load alone, so the reading is the estimate.');
    } else if (numeric) {
      const readerText = Array.isArray(m.source_reader_ids) && m.source_reader_ids.length
        ? `Source reader ${shortId(m.source_reader_ids[0]) || m.source_reader_ids[0]}`
        : 'Source reader recorded with the estimate';
      const methodText = _v3MethodText(m.method) || 'Joint inference';
      if (model && model.numeric_confirmed === true && model.confirmed_at) {
        v3Lines.push(`Confirmed numeric estimate from the stored record at ${_stamp(model.confirmed_at)} — ${readerText}; method: ${methodText}.`);
      } else {
        v3Lines.push(`Stored numeric estimate — no matching confirmed record found — ${readerText}; method: ${methodText}.`);
      }
    } else if (_v3MethodText(m.method)) {
      v3Lines.push(`Method: ${_v3MethodText(m.method)}.`);
    }
    if (model && model.newest_event) {
      const ev = model.newest_event;
      v3Lines.push(`Newest event (separate from this estimate): ${ev.text ? _trimStop(ev.text) : 'newer stored record'}`
        + `${ev.at ? ` — ${_stamp(ev.at)}` : ''}.`);
    }
    const bounds = (model && model.bounds) || null;
    const basis = bounds && bounds.basis ? String(bounds.basis) : null;
    if (basis) {
      const plain = {
        posterior: 'posterior from the published estimate',
        group_sum: 'the sum of the shared group',
        reader_ceiling: 'the reader’s own total',
        non_negativity: 'non-negativity',
        declared_ceiling: 'the declared ceiling',
      }[basis] || titleCase(String(basis).replace(/_/g, ' '));
      v3Lines.push(`Bounds come from ${plain}.`);
      if (basis === 'reader_ceiling' && _absent(bounds.lower_w) && _absent(bounds.upper_w)) {
        v3Lines.push('Not yet bounded — bounds stay unknown until this load has confirmed on/off events, and without them the engine cannot separate it from the other loads on the reader.');
      }
    }
  }
  const explanation = (result && result.explanation) || [];
  const tierReasons = (result && result.tier_reasons) || [];
  const supporting = (result && result.supporting_ct_channels) || [];
  const items = [
    ...v3Lines.filter(Boolean).map((text) => ({ kind: 'explanation', text })),
    ...explanation.map((text) => ({ kind: 'explanation', text })),
    ...tierReasons.map((text) => ({ kind: 'tier', text })),
  ];
  return card(
    'Why this number',
    [
      items.length
        ? el(
            'ul',
            { class: 'explain' },
            items.map((item) =>
              el('li', {}, [
                el('span', { class: `marker${item.kind === 'tier' ? ' marker-tier' : ''}`, 'aria-hidden': 'true' },
                  item.kind === 'tier' ? 'T' : '·'),
                el('span', {}, v3 && item.kind === 'explanation' ? item.text : titleCase(item.text)),
              ])
            )
          )
        : el('p', { class: 'stat-hint' }, 'The engine recorded no explanation for this result.'),
      supporting.length
        ? el('div', { style: 'margin-top:14px' }, [
            el('div', { class: 'stat-label', style: 'margin-bottom:8px' }, 'Supporting CT channels'),
            el('div', { style: 'display:flex;gap:6px;flex-wrap:wrap' },
              supporting.map((ct) => el('span', { class: 'chip chip-ct' }, ct))),
          ])
        : null,
    ],
    { foot: 'Explanations are generated by the engine, not by this panel.' }
  );
}

function deviceSourceCard(result, model = null) {
  const m = result || null;
  const rows = [];
  if (m) rows.push(['Source', badge(label(m.source), sourceTone(m.source))]);
  const method = m && m.method ? _v3MethodText(m.method) : null;
  if (method) rows.push(['Method', method]);
  // dev.58 item 5: a load with no honest device-level value (unknown / null
  // point / no numeric estimate) must not print freshness or confidence
  // dimension percentages as if it had an estimate.  Measured and estimated
  // pages keep the vector.
  const statusRaw = String(((m && m.status) || (model && model.status) || '')).toLowerCase();
  const modelPoint = model && (model.point_w !== null && model.point_w !== undefined)
    ? Number(model.point_w) : null;
  const resultPoint = m && m.point_w !== null && m.point_w !== undefined ? Number(m.point_w) : null;
  const numericPoint = Number.isFinite(modelPoint) || Number.isFinite(resultPoint);
  const noHonestValue = statusRaw === 'unknown'
    || (model && model.has_estimate === false)
    || (!numericPoint && statusRaw !== 'measured' && statusRaw !== 'estimated');
  const vector = noHonestValue ? [] : _confidenceVector(m && m.confidence);
  if (vector.length) {
    for (const [dim, value] of vector) rows.push([dim, value]);
  } else if (!noHonestValue && m && typeof m.confidence === 'number') {
    rows.push(['Confidence', percent(m.confidence, 0)]);
  }
  if (m && m.v3 === true) {
    rows.push(['Calibrated', 'No — engineering score, not a probability']);
  } else if (m && m.confidence_is_calibrated !== undefined) {
    rows.push(['Calibrated', m.confidence_is_calibrated ? 'Yes' : 'No — engineering score']);
  }
  const confidenceIdent = m && m.confidence && typeof m.confidence === 'object'
    && typeof m.confidence.identifiability === 'number' ? m.confidence.identifiability : null;
  const noteConfidenceIdent = !noHonestValue
    && confidenceIdent === 0
    && m.v3 === true
    && String(m.status || '').toLowerCase() === 'measured';
  if (noteConfidenceIdent) {
    rows.push(['Identifiability score', 'The Identifiability score above is the engineering confidence score component for this reader association — separate from the categorical identifiability grade ("Identifiable"), which says the load can be told apart on the circuit.']);
  }
  // Legacy result fields are shown only when the payload actually carries
  // them: a v3 estimate publishes no sample count or measurement age, and an
  // em dash beside a label the engine never sent reads as a missing value.
  if (m && m.quality_status !== null && m.quality_status !== undefined) {
    rows.push(['Quality', statusBadge(m.quality_status)]);
  }
  if (m && m.measurement_age_seconds !== null && m.measurement_age_seconds !== undefined) {
    rows.push(['Measurement age', duration(m.measurement_age_seconds)]);
  }
  if (m && m.sample_count !== null && m.sample_count !== undefined) {
    rows.push(['Sample count', String(m.sample_count)]);
  }
  // Dev.46 finding 4: name the estimate's model version in plain vN terms,
  // and say when it is older than the active model version.
  // Dev.66: a row with no numeric estimate has no estimate model to name.
  // The /devices row can carry a stale model_version_id from an older numeric
  // record; never print "Estimate from model vN" beside Point — and Unknown.
  const hasNumericModel = Boolean(model) && (model.numeric_estimate === true
    || model.numeric_confirmed === true || _numericModel(model));
  const rawModel = hasNumericModel
    ? ((model && model.numeric_model_version_id)
      || (m && (m.model_id || m.model_version_id))
      || (model && model.model_version_id) || null)
    : null;
  if (rawModel) {
    const plain = model && model.estimate_model_version
      ? model.estimate_model_version : _versionPlainLabel(rawModel);
    const active = model && model.active_model_version ? model.active_model_version : null;
    const text = active && active !== plain
      ? `Estimate from model ${plain} (active model ${active})`
      : `Model ${plain}`;
    rows.push(['Model', text]);
  } else if (hasNumericModel && model && model.estimate_model_version) {
    const active = model.active_model_version || null;
    const text = active && active !== model.estimate_model_version
      ? `Estimate from model ${model.estimate_model_version} (active model ${active})`
      : `Estimate from model ${model.estimate_model_version}`;
    rows.push(['Model', text]);
  } else if (model && (model.numeric_estimate || model.numeric_confirmed)) {
    rows.push(['Model', model.active_model_version
      ? `No model version recorded for this estimate; the active learned model is ${model.active_model_version}`
      : 'No model version recorded for this estimate']);
  }
  if (model && model.version_triple && model.version_triple_stale) {
    const t = model.version_triple;
    const a = (model.model_payload && model.model_payload.model_set_id) || null;
    rows.push(['Versions', `Estimate computed under topology ${_versionPlainLabel(t.topology_version_id || '—')} / mapping ${_versionPlainLabel(t.mapping_version_id || '—')} (older topology/mapping than the active versions)`]);
  }
  const lossMsg = (model && model.reader_loss_message) || (result && m && m.reader_loss_message) || null;
  return card('Estimate', [
    ...(rows.length ? [kv(rows)] : [
      el('p', { class: 'stat-hint' }, 'The engine has not published an estimate for this load yet.'),
    ]),
    lossMsg
      ? el('p', { class: 'stat-hint absent-reason reader-loss-caveat', style: 'margin-top:10px' }, lossMsg)
      : null,
  ].filter(Boolean), {
    foot: 'Confidence is an engineering score, not a probability.',
  });
}

function deviceTierCard(result, model = null) {
  const tierKey = result && result.confidence_tier ? String(result.confidence_tier) : null;
  const current = tierKey ? tierInfo(tierKey) : null;
  const list = (state.tiers && state.tiers.tiers) || [];
  const rows = (list.length ? list : TIER_ORDER.map((tier) => ({ tier, label: tierInfo(tier).label }))).map(
    (entry) => {
      const info = tierInfo(entry.tier);
      return el('div', { class: `ts-row${current && entry.tier === current.key ? ' active' : ''}` }, [
        el('span', { class: 'nm' }, entry.label || info.label),
        el('span', { class: 'ds' }, entry.description ? shorten(entry.description, 96) : ''),
      ]);
    }
  );
  return card(
    'Evidence grade',
    [
      current
        ? el('div', { style: 'margin-bottom:12px;display:flex;align-items:center;gap:8px' }, [
            tierBadge(current.key),
            el('span', { class: 'stat-hint' }, 'An evidence grade, not a probability.'),
          ])
        : el('div', { style: 'margin-bottom:12px;display:flex;align-items:center;gap:8px' }, [
            el('span', { class: 'stat-hint' },
              'No evidence grade yet — the engine has not published an estimate for this load.'),
          ]),
      el('div', { class: 'tier-scale' }, rows),
    ],
    { foot: 'Tiers are ordered from "nothing supports it" to "measured and corroborated".' }
  );
}

function deviceModelCard(device, models, model = null) {
  const payloadActive = models && models.active && typeof models.active === 'object'
    && (models.active.number !== undefined || models.active.version_id || models.active.model_class)
    ? models.active : null;
  const active = payloadActive || (models && models.active) || device.model;
  if (!active) {
    const modelVersion = (device && device.latest_result && device.latest_result.model_version_id)
      || (model && model.model_version_id) || null;
    const direct = device && device.latest_result && device.latest_result.v3 === true
      && String(device.latest_result.status || '').toLowerCase() === 'measured';
    return card('Model', [
      kv([
        ['Version', modelVersion ? String(modelVersion) : '—'],
        ['Required', direct ? 'No — direct measurement' : 'Not published yet'],
      ]),
      el('p', { class: 'stat-hint', style: 'margin-top:8px' },
        modelVersion
          ? 'A model version is published for this load; no learned model is active yet.'
          : (direct
              ? 'No model version published. A directly measured load needs no learned model.'
              : 'No model version published yet. A learned model is created only after repeated, validated cycles for this device.')),
    ]);
  }
  // Dev.46: read the v3 /models payload fields; when the payload carries no
  // active model, say so in plain words rather than a row of dashes.
  const v3 = Boolean(payloadActive);
  if (v3) {
    const spec = active.spec && typeof active.spec === 'object' ? active.spec : {};
    const level = spec.levels && spec.levels.active ? spec.levels.active : {};
    const rows = [
      ['Type', `${titleCase(active.model_class || active.model_type || '—')}${active.basis ? ` · ${titleCase(active.basis)}` : ''}`],
      ['Version', active.number !== undefined && active.number !== null
        ? `v${active.number}` : (active.version_id ? _versionPlainLabel(active.version_id) : '—')],
      ['Status', active.status ? statusBadge(active.status) : badge('Active', 'ok')],
      ['Samples', level.n !== undefined && level.n !== null ? String(level.n)
        : (active.sample_count !== undefined && active.sample_count !== null ? String(active.sample_count) : '—')],
    ];
    // The Learned model card names the when-on range and spread; do not repeat
    // the same line here (dev.43 pins a single range line per page).
    if (active.created_at) rows.push(['Learned', ago(active.created_at)]);
    const estVersion = model && model.estimate_model_version ? model.estimate_model_version
      : (model && model.numeric_model_version_id ? _versionPlainLabel(model.numeric_model_version_id) : null);
    const activeVersion = active.number !== undefined && active.number !== null
      ? `v${active.number}` : (active.version_id ? _versionPlainLabel(active.version_id) : null);
    const body = [kv(rows)];
    if (estVersion && activeVersion && estVersion !== activeVersion) {
      body.push(el('p', { class: 'stat-hint estimate-model-note', style: 'margin-top:8px' },
        `The current estimate came from model ${estVersion}; the active learned model is ${activeVersion}.`));
    } else if (!estVersion && activeVersion && model && (model.numeric_estimate || model.numeric_confirmed)) {
      // dev.53 P12: E8 — /devices model_version_id is contract provenance only;
      // when the stored estimate recorded none, name the active learned model.
      body.push(el('p', { class: 'stat-hint estimate-model-note', style: 'margin-top:8px' },
        `This stored estimate did not record a model version; the active learned model is ${activeVersion}.`));
    }
    return card('Model', body);
  }
  return card('Model', [
    kv([
      ['Type', active.model_type ? titleCase(active.model_type) : 'Unknown'],
      ['Version', active.version !== undefined && active.version !== null ? String(active.version) : 'Unknown'],
      ['Status', active.status ? statusBadge(active.status) : 'Unknown'],
      ['Samples', active.sample_count !== undefined && active.sample_count !== null ? String(active.sample_count) : '—'],
      ['Confidence', active.confidence === null || active.confidence === undefined ? '—' : percent(active.confidence, 0)],
      ['Trained to', active.trained_to ? ago(active.trained_to) : '—'],
    ]),
  ]);
}

function deviceTopologyCard(topology) {
  const rows = [
    ['Phase', label(topology.phase)],
    ['Double pole', topology.double_pole ? 'Yes' : 'No'],
    ['Status', statusBadge(topology.topology_status)],
    ['Monitored by', (topology.branch_ct_ids || []).join(', ') || '—'],
    ['Branch CTs', (topology.branch_ct_ids || []).join(', ') || '—'],
    ['Parent device', topology.parent_device_id || '—'],
  ];
  return card('Placement', [kv(rows)]);
}

function deviceConfigurationCard(configuration) {
  const rows = [
    ['Device type', titleCase(configuration.device_type || '—')],
    ['Connectivity', titleCase(configuration.connectivity || '—')],
    ['Behavior', titleCase(configuration.behavior || '—')],
    ['Expected on', configuration.expected_on_w === null || configuration.expected_on_w === undefined ? '—' : watts(configuration.expected_on_w)],
    ['Expected standby', configuration.expected_standby_w === null || configuration.expected_standby_w === undefined ? '—' : watts(configuration.expected_standby_w)],
    ['Load entities', (configuration.load_entity_ids || []).join(', ') || '—'],
    ['Mode entities', (configuration.mode_entity_ids || []).join(', ') || '—'],
    ['Monitored by', (configuration.monitored_by_ct_ids || []).join(', ') || '—'],
  ];
  return card('Declared configuration', [kv(rows)], {
    foot: 'Declarations are user knowledge, never inferred from a name or an area.',
  });
}

const shorten = (text, max) => {
  const value = String(text || '');
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
};

async function fetchExportPayload(deviceId) {
  return get(`/export/${encodeURIComponent(deviceId)}`);
}

// Dev.46 finding 7: an export can honestly have no stored inference results
// while learning observations and model versions are present.  Say so in the
// toast/hint without changing the exported JSON bytes.
function exportCoverageNote(payload) {
  if (!payload || typeof payload !== 'object') return '';
  const results = payload.inference_results;
  if (!Array.isArray(results) || results.length !== 0) return '';
  // dev.48: a fully empty export (results, observations AND model versions
  // all present and empty) is a coverage gap worth saying; when the learning
  // keys are absent the export is an engine shape that never carried them and
  // keeps the original empty note.
  const observationsList = payload.learning_observations;
  const versionsList = payload.model_versions;
  const observations = Array.isArray(observationsList) ? observationsList.length : 0;
  const versions = Array.isArray(versionsList) ? versionsList.length : 0;
  if (!observations && !versions) {
    if (Array.isArray(observationsList) && Array.isArray(versionsList)) {
      return 'no stored inference results, learning observations or model versions are in this export yet.';
    }
    return '';
  }
  const parts = [];
  if (observations) parts.push(`${observations} learning observation${observations === 1 ? '' : 's'}`);
  if (versions) parts.push(`${versions} model version${versions === 1 ? '' : 's'}`);
  return `no stored inference results are in this export yet; it includes ${parts.join(' and ')}.`;
}

// P1-11: clipboard failure is not an export failure.  The payload is fetched
// once, tried on the clipboard, and on refusal shown in a selectable textarea
// with a plain "Copy failed — select and copy below" toast.
async function copyExport(deviceId) {
  let payload;
  try {
    payload = await fetchExportPayload(deviceId);
  } catch (err) {
    notify('Export failed', describeError(err), 'bad');
    return false;
  }
  const note = exportCoverageNote(payload);
  return copyWithFallback(JSON.stringify(payload, null, 2), {
    label: 'Export',
    sub: note ? `${deviceId} JSON is on the clipboard — ${note}` : `${deviceId} JSON is on the clipboard.`,
  });
}

// A JSON file download (Blob + <a download>) is the reliable alternative to
// the clipboard when a browser blocks or refuses clipboard writes.
async function downloadExport(deviceId) {
  try {
    const payload = await fetchExportPayload(deviceId);
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = el('a', { href: url, download: `${deviceId}.json` });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
    const note = exportCoverageNote(payload);
    notify('Export downloaded', note ? `${deviceId}.json — ${note}` : `${deviceId}.json`);
    return true;
  } catch (err) {
    notify('Export failed', describeError(err), 'bad');
    return false;
  }
}


/* --- Derived backend data (completion sprint B4-UIa) ------------------- *
 * Three additive renderers for data the engine now publishes: the residual
 * decomposition, the derived device/reader mapping matrix, and identifiability
 * group ranges.  Every field comes from an API payload and is inserted as text.
 * A value the engine did not publish (``null``/absent) reads "—", never 0 W,
 * and a non-identifiable device shows a *group range*, never a fabricated
 * per-device watt.
 * ---------------------------------------------------------------------- */

// GET /api/v1/residuals has three shapes, all read without inventing a number:
//   * reader points (contract 4.5+, `?reader_id=<id>&limit=25`):
//     { points: [ReaderResidualPoint], points_total, limit, unknown_prior,
//     diagnostics } — the newest points, oldest first, for ONE reader;
//   * global basis components (contract 4.x):
//     { window_hours, count, components: [{ reader_id, at, residual_w,
//     baseline_w, dynamic_w, noise_sigma_w, basis }] } — the residual model is
//     named by ``basis`` ("unknown" means no residual model exists yet);
//   * legacy components: { timestamp, residual_w, baseline_w, dynamic_w,
//     noise_w, baseline_estimator, resolved, kind }.
// A value the engine did not publish reads "—", never 0 W.  ``maps`` (optional)
// resolves reader ids to their human labels; the raw id stays available.
function residualDecompositionCard(payload, maps = null) {
  const data = payload || {};
  const pointsShape = Array.isArray(data.points);
  const components = Array.isArray(data.components) ? data.components : [];
  const rawTotal = pointsShape ? data.points_total : data.count;
  const shown = pointsShape ? data.points : components;
  const total = _absent(rawTotal) ? shown.length : Number(rawTotal);
  const isBasisShape = pointsShape || components.some((c) => c && c.basis !== undefined);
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
    // No human label: the short code stays visible, the raw id is hidden
    // behind Raw IDs (and in the title).
    return el('span', { title: _rawTitle(shortId(raw) || '—', raw), class: 'raw-id-fallback' }, [shortId(raw) || '— ', _rawIdSpan(raw)]);
  };
  // dev.54 F5 follow-up (F6 MINOR): same basis_kind-aware row wording as the
  // Overview decomposition.  A row's `basis: "unknown"` is unexplained load,
  // not "no residual model yet", when the payload names a basis kind; legacy
  // payloads without basis_kind keep the old wording.
  const basisText = (component) => {
    const c = component && typeof component === 'object' ? component : {};
    const b = String(c.basis || 'unknown');
    const kindRaw = _absent(c.basis_kind)
      ? (_absent(data.basis_kind) ? null : String(data.basis_kind))
      : String(c.basis_kind);
    if (b === 'unknown') {
      if (kindRaw && kindRaw !== 'unknown') {
        return `Basis: ${kindRaw.replace(/_/g, ' ')} — unexplained load (basis_kind ${kindRaw})`;
      }
      return 'Basis: unknown — no residual model yet';
    }
    return `Basis: ${label(b)}`;
  };
  // dev.60 item 1: reader points arrive oldest-first, newest 25 last, scoped
  // to one reader.  Show the newest first; keep the Reader column only when
  // the rows span more than one reader id.
  let rows;
  let pointsMultiReader = false;
  if (pointsShape) {
    const readerIds = new Set(data.points.map((p) => String((p && p.reader_id) || '')).filter(Boolean));
    pointsMultiReader = readerIds.size > 1;
    const ordered = data.points.slice().reverse().slice(0, 25);
    rows = ordered.map((p) => {
      const at = p && (p.at || p.timestamp);
      const cells = [
        at ? clock(at) : '—',
        watts(p && p.residual_w),
        watts(p && p.baseline_w),
        watts(p && p.dynamic_w),
        watts(p && p.noise_sigma_w),
        basisText(p),
      ];
      if (pointsMultiReader) cells.splice(1, 0, readerLabel(p && p.reader_id));
      return cells;
    });
  } else {
    rows = components.slice(0, 25).map((c) => {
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
    });
  }
  const headings = pointsShape
    ? [
        el('th', {}, 'Time'),
        ...(pointsMultiReader ? [el('th', {}, 'Reader')] : []),
        el('th', { class: 'num' }, 'Residual'),
        el('th', { class: 'num' }, 'Baseline'),
        el('th', { class: 'num' }, 'Dynamic'),
        el('th', { class: 'num' }, 'Noise'),
        el('th', {}, 'Basis'),
      ]
    : (isBasisShape
      ? [
          el('th', {}, 'Time'),
          el('th', {}, 'Reader'),
          el('th', { class: 'num' }, 'Residual'),
          el('th', { class: 'num' }, 'Baseline'),
          el('th', { class: 'num' }, 'Dynamic'),
          el('th', { class: 'num' }, 'Noise'),
          el('th', {}, 'Basis'),
        ]
      : [
          el('th', {}, 'Time'),
          el('th', { class: 'num' }, 'Residual'),
          el('th', { class: 'num' }, 'Baseline'),
          el('th', { class: 'num' }, 'Dynamic'),
          el('th', { class: 'num' }, 'Noise'),
          el('th', {}, 'Estimator'),
          el('th', {}, 'State'),
          el('th', {}, 'Kind'),
        ]);
  // For reader points the total is the whole series (`points_total`), not
  // the length of the returned page, so compare against that.
  const countTotal = pointsShape ? num(total) : total;
  const countLine = pointsShape
    ? (total > rows.length
      ? `Showing latest ${rows.length} of ${countTotal}`
      : `Showing all ${rows.length} of ${countTotal}`)
    : (isBasisShape && components.length > rows.length
      ? `Showing latest ${rows.length} of ${countTotal}`
      : (isBasisShape ? `Showing all ${rows.length} of ${countTotal}` : null));
  // P1-10: the decomposition history is a long table (25 rows on the live
  // payload, 500 in the window).  It starts behind a closed native disclosure
  // so the overview and device pages stay short; the rows are still in the
  // DOM for find-in-page once opened.  The class is ``decomp-more`` (not
  // ``more-rows``) so it never collides with the reader-residual disclosure.
  const table = el('div', { class: 'table-wrap' }, [
    el('table', { class: 'data residual-decomposition' }, [
      el('thead', {}, el('tr', {}, headings)),
      el('tbody', {},
        rows.map((cells) => el('tr', {}, cells.map((value) => el('td', {}, value))))),
    ]),
  ]);
  // dev.60 item 1: the cut disclosure rides on the device card too.  The
  // reader-points payload says how many rows exist in the whole series; when
  // more points exist than the latest 25 shown here, name the count outside
  // the closed disclosure so a row below the cut is never silently omitted.
  const beyond = pointsShape && Number.isFinite(total) ? Math.max(0, total - rows.length) : 0;
  const cutNote = beyond > 0
    ? `${num(beyond)} older point${beyond === 1 ? '' : 's'} in this reader's series are not listed here — only the latest ${rows.length} are shown.`
    : null;
  const body = rows.length
    ? el('div', {}, [
        cutNote
          ? el('p', { class: 'stat-hint decomp-cut-note-top' }, cutNote)
          : null,
        el('details', { class: 'decomp-more' }, [
          el('summary', {}, countLine || `Show ${rows.length} residual observations`),
          el('div', { class: 'decomp-more-body' }, [table]),
        ]),
      ])
    : emptyState(
        'No residual observations',
        'The engine has not recorded a residual decomposition in this window.'
      );
  return card('Residual decomposition', [body], {
    foot: 'A signed measurement of what the engine could not attribute. Baseline, dynamic and noise are the residual’s own split — never redistributed to a device.',
  });
}

// GET /api/v1/mapping -> { cells: [...], coverage: { counts: {...} } }.
// Each cell states a device↔reader relation with its status, observability
// and contribution bounds.  A NON_IDENTIFIABLE cell carries bounds but no
// point contribution, so this never turns a shared conductor into a per-device
// watt.
function mappingMatrixCard(payload) {
  const data = payload || {};
  const cells = Array.isArray(data.cells) ? data.cells : [];
  const rows = cells.map((cell) => {
    const status = String((cell && cell.status) || 'unknown');
    const nonIdentifiable = status.toLowerCase() === 'non_identifiable';
    const estimate = cell && cell.estimated_contribution_w;
    const contribution = nonIdentifiable || estimate === null || estimate === undefined
      ? '—'
      : watts(estimate);
    const low = cell && cell.min_contribution_w;
    const high = cell && cell.max_contribution_w;
    const bounds =
      (low === null || low === undefined) && (high === null || high === undefined)
        ? '—'
        : `${watts(low)} – ${watts(high)}`;
    return [
      String((cell && cell.device_id) || '—'),
      String((cell && cell.reader_id) || '—'),
      badge(label(status), toneFor(status)),
      label((cell && cell.observability) || 'unknown'),
      contribution,
      bounds,
      label((cell && cell.relation_type) || 'unknown'),
      cell && cell.is_unknown_load ? badge('unknown load', 'warn') : null,
    ];
  });
  const coverage = (data.coverage && data.coverage.counts) || {};
  const byStatus = coverage.by_status || {};
  const summary = kv([
    ['Cells', String(coverage.cell_count === undefined ? cells.length : coverage.cell_count)],
    ['Unknown loads', String(coverage.unknown_load_count === undefined ? 0 : coverage.unknown_load_count)],
    ...Object.keys(byStatus).sort().map((key) => [label(key), String(byStatus[key])]),
  ]);
  const body = rows.length
    ? el('div', {}, [
        el('div', { class: 'table-wrap' }, [
          el('table', { class: 'data mapping-matrix' }, [
            el('thead', {}, el('tr', {}, [
              el('th', {}, 'Device'),
              el('th', {}, 'Reader'),
              el('th', {}, 'Status'),
              el('th', {}, 'How observed'),
              el('th', { class: 'num' }, 'Contribution'),
              el('th', { class: 'num' }, 'Bounds'),
              el('th', {}, 'Relation'),
              el('th', {}, 'Marker'),
            ])),
            el('tbody', {},
              rows.map((cellsRow) => el('tr', {}, cellsRow.map((value) => el('td', {}, value))))),
          ]),
        ]),
        el('div', { class: 'mapping-coverage', style: 'margin-top:14px' }, [
          el('div', { class: 'stat-label' }, 'Coverage'),
          summary,
        ]),
      ])
    : emptyState('No mapping cells', 'The engine has not derived a device/reader mapping matrix yet.');
  return card('Device-reader mapping', [body], {
    foot: 'A cell states how a reader observes a device and the bounds of its contribution. Non-identifiable cells carry a range, not an invented per-device watt.',
  });
}

// The /devices payload carries each result's min_w/max_w/group_members: the
// honest floor and cap of an inseparable group's SUM.  A device with such a
// range is non-identifiable on its own, so this renderer shows the group range
// and the members and NEVER reads the result's 0.0 ``power_w`` placeholder as a
// device measurement.
function groupRangesCard(devices) {
  const list = Array.isArray(devices) ? devices : [];
  const ranged = list.filter((d) => {
    const r = d && d.latest_result;
    if (!r) return false;
    const hasBounds =
      (r.min_w !== null && r.min_w !== undefined) ||
      (r.max_w !== null && r.max_w !== undefined);
    const hasMembers = Array.isArray(r.group_members) && r.group_members.length > 0;
    return hasBounds || hasMembers;
  });
  if (!ranged.length) return null;

  const rows = ranged.map((d) => {
    const r = d.latest_result;
    const range = `${watts(r.min_w)} – ${watts(r.max_w)}`;
    const members = Array.isArray(r.group_members) && r.group_members.length
      ? r.group_members.join(', ')
      : String((d && (d.name || d.device_id)) || 'device');
    return el('div', { class: 'group-range-row', dataset: { status: 'non_identifiable' } }, [
      el('span', { class: 'group-range-name' }, String((d && (d.name || d.device_id)) || 'device')),
      el('span', { class: 'chip chip-non-identifiable' }, 'NON-IDENTIFIABLE'),
      el('span', { class: 'group-range-value' }, range),
      el('span', { class: 'group-range-members' }, `Group total of: ${members}`),
    ]);
  });
  return card('Identifiability ranges', rows, {
    foot: 'A non-identifiable group is observable only as a total. The range is the group sum; no per-device watt is shown because the split is not measured.',
  });
}

/* --- Version history, suspected changes and event evidence ------------- *
 * Completion sprint B4-UIb (REQ-UI-009/010/011, gap G-09).  All three cards
 * are additive and read only fields the panel already receives from the API:
 * there is no new route.  Topology/config versions come from the current
 * /topology and /models payloads plus the version records mirrored into the
 * status/diagnostics bundles; suspected changes come from the audit bundle
 * (``status.audit.last_pass.configuration_changes``) and from the mirrored
 * ``configuration_change`` system events in diagnostics; event evidence comes
 * from the diagnostics event log and the isolation verdict list.
 *
 * A SUSPECTED change is NEVER shown as confirmed: its status badge is derived
 * only from the published ``status`` field, and a change whose status is not
 * literally ``confirmed`` is rendered with the SUSPECTED status and a "not
 * applied" marker.  Nothing here mutates configuration.
 * ---------------------------------------------------------------------- */

// A topology version record is the wire shape of TopologyVersion (contract
// 2.4.0): version_number, status, created_at, edge_count, created_by, summary.
// The current /topology payload is an authoritative single-row history when
// a fuller version list is not published.  Accept either a bare array or the
// common {versions: [...]} envelope, and add the current topology when no
// record duplicates it.
function versionHistoryCard(topology, modelPayload, versionPayload, deviceName = null) {
  const versions = [];
  const seen = new Set();
  const add = (record) => {
    if (!record || typeof record !== 'object') return;
    const num = record.version_number ?? record.number ?? null;
    const id =
      record.version_id !== undefined && record.version_id !== null
        ? String(record.version_id)
        : num !== null
          ? `v${num}`
          : null;
    if (id !== null && seen.has(id)) return;
    if (id !== null) seen.add(id);
    versions.push(record);
  };

  const bundle = versionPayload || {};
  const records = Array.isArray(bundle)
    ? bundle
    : Array.isArray(bundle.versions)
      ? bundle.versions
      : Array.isArray(bundle.topology_versions)
        ? bundle.topology_versions
        : [];
  records.forEach(add);
  const topoVersion = topology && typeof topology === 'object'
    ? (topology.version ?? null) : null;
  const topoVersionId = topology && typeof topology === 'object'
    ? (topology.version_id ?? null) : null;
  if (topoVersion !== null || topoVersionId !== null) {
    // Only add the live topology when the version list does not already carry
    // its version number or id, so the same version is never shown twice.
    const already = versions.some(
      (v) => v && (
        (topoVersion !== null
          && (v.version_number !== undefined && v.version_number !== null
            ? Number(v.version_number) === Number(topoVersion)
            : (v.number !== undefined && v.number !== null
              && Number(v.number) === Number(topoVersion))))
        || (topoVersionId !== null && String(v.version_id ?? '') === String(topoVersionId))
      )
    );
    if (!already) {
      add({
        version_id: topoVersionId,
        version_number: topoVersion,
        status: topology.status,
        created_at: topology.created_at,
        edge_count: topology.edge_count,
        created_by: topology.created_by,
        summary: topology.summary,
      });
    }
  }

  // Model versions come from /models/{device_id}: {device_id, active, versions}.
  const models = [];
  const modelList = modelPayload || {};
  const deviceId =
    modelList.device_id || (topology && topology.device_id) || 'device';
  const activeVersion = modelList.active && modelList.active.version;
  (Array.isArray(modelList.versions) ? modelList.versions : []).forEach((model) => {
    if (!model || typeof model !== 'object') return;
    models.push(model);
  });
  if (!models.length && modelList.active) models.push(modelList.active);

  // /topology/versions publishes {version_id, number, status, edge_ids_json,
  // created_at}; older payloads publish {version_number, edge_count, ...}.
  // Read both shapes so the history is real and never a row of dashes.
  const edgeCountOf = (v) => {
    if (v.edge_count !== undefined && v.edge_count !== null) return v.edge_count;
    if (Array.isArray(v.edge_ids)) return v.edge_ids.length;
    if (typeof v.edge_ids_json === 'string' && v.edge_ids_json) {
      try {
        const parsed = JSON.parse(v.edge_ids_json);
        return Array.isArray(parsed) ? parsed.length : null;
      } catch {
        return null;
      }
    }
    return null;
  };
  const numberOf = (v) => (v.version_number ?? v.number ?? null);
  const topRowsFor = (v) => {
    const number = numberOf(v);
    const edgeCount = edgeCountOf(v);
    const versionId = v.version_id !== undefined && v.version_id !== null
      ? String(v.version_id)
      : number !== null
        ? `v${number}`
        : null;
    // /topology/versions rows often carry no created_by/summary; state that
    // the version was written automatically rather than printing a dash row.
    const changeEvent = _str(v.change_event_id);
    // Dev.42: neutral labels when the payload carries no creator or summary;
    // never assume what changed.
    // Dev.46 finding 6: a null creator/summary names no human action and no
    // change event.  Use a neutral structural label, never "Automatic".
    const by = _str(v.created_by)
      || (changeEvent ? 'Change event recorded' : 'Structural inference update');
    const summary = _str(v.summary)
      || (changeEvent ? 'Change event recorded' : 'No configuration change recorded');
    // Raw engine ids (topo-352) are auditing detail: keep them in the DOM
    // and title, hidden until Raw IDs is on; the human "v352" / number stays
    // visible.
    const isRawVersionId = versionId !== null && !/^v\d+$/.test(versionId);
    const versionLabel = number !== null
      ? `v${number}`
      : (isRawVersionId ? '—' : versionId);
    const versionCell = isRawVersionId
      ? el('span', { title: _rawTitle(versionLabel, versionId) }, [number !== null ? `${versionLabel} ` : '— ', _rawIdSpan(versionId)])
      : (versionLabel || '—');
    return [
      versionCell,
      number === null ? '—' : String(number),
      v.status ? statusBadge(v.status) : '—',
      edgeCount === null ? '—' : String(edgeCount),
      v.created_at ? ago(v.created_at) : '—',
      by,
      summary,
    ];
  };
  // The live install has 315 topology versions.  Rendering every one made the
  // Topology tab a 23,000-px phone page: the active (or newest) record stays
  // visible, a bounded page of recent history follows, and the rest lives
  // behind a closed disclosure.
  const rank = (v) => (String(v.status || '').toLowerCase() === 'active' ? 0 : 1);
  const numberOrder = (v) => {
    const n = numberOf(v);
    return n !== null && Number.isFinite(Number(n)) ? Number(n) : null;
  };
  const timeOrder = (v) => _timeValue(v && v.created_at) ?? -Infinity;
  const ordered = versions.slice().sort((a, b) => {
    const r = rank(a) - rank(b);
    if (r !== 0) return r;
    const na = numberOrder(a);
    const nb = numberOrder(b);
    if (na !== null && nb !== null && na !== nb) return nb - na;
    return timeOrder(b) - timeOrder(a);
  });
  // The active version first, then the newest prior rows: a bounded page of
  // recent history is visible directly and every older version stays one tap
  // away behind the closed disclosure.
  const directVersions = ordered.slice(0, 6);
  const olderVersions = ordered.slice(6);
  const topRows = directVersions.map(topRowsFor);
  const olderRows = olderVersions.map(topRowsFor);

  // Dev.46 finding 4: /models/{id} v3 renders versions with ``number`` and
  // ``model_class`` beside the payload's ``subject_id``.  Read both shapes so
  // the model history never prints a row of dashes.
  // The human device name (when the caller knows it), never the raw subject id
  // in visible text; the raw id stays hidden behind Raw IDs.
  const modelSubjectRaw = _str(modelList.subject_id) || _str(modelList.device_id)
    || _str(modelList.active && modelList.active.subject_id) || _str(deviceId) || null;
  const modelDevice = _str(deviceName) || _str(modelList.display_name) || 'This device';
  const activeId = _str(modelList.active && modelList.active.version_id);
  const activeNumber = modelList.active
    ? (modelList.active.number ?? modelList.active.version ?? activeVersion)
    : activeVersion;
  const modelRows = models.map((m) => {
    const num = m.version ?? m.number ?? null;
    const kind = m.model_type || m.model_class || null;
    const isActive = (activeId && _str(m.version_id) === activeId)
      || (activeNumber !== undefined && activeNumber !== null && num !== null
        && Number(num) === Number(activeNumber) && (!activeId || !_str(m.version_id) || _str(m.version_id) === activeId));
    const status = m.status ? statusBadge(m.status) : (isActive ? badge('Active', 'ok') : badge('Previous', 'mute'));
    const conf = m.confidence !== undefined && m.confidence !== null
      ? percent(m.confidence, 0)
      : (m.spec && m.spec.confidence !== undefined && m.spec.confidence !== null
        ? percent(m.spec.confidence, 0) : '—');
    return [
      el('span', {}, [
        modelDevice,
        modelSubjectRaw ? _rawIdSpan(modelSubjectRaw) : null,
      ]),
      kind ? titleCase(kind) : '—',
      num === null || num === undefined ? '—' : `v${num}`,
      status,
      conf,
      m.created_at ? ago(m.created_at) : '—',
      isActive ? badge('Active', 'ok') : null,
    ];
  });

  const hasTopology = topRows.length > 0;
  const hasModels = modelRows.length > 0;
  // P1-5: an empty version-history card adds no information; the caller hides
  // it (the same rule as Topology's version-history gating).
  if (!hasTopology && !hasModels) return null;

  const table = (headings, rows) =>
    el('div', { class: 'table-wrap' }, [
      el('table', { class: 'data version-history' }, [
        el('thead', {}, el('tr', {}, headings.map((h) => el('th', {}, h)))),
        el('tbody', {}, rows.map((cells) =>
          el('tr', {}, cells.map((value) => el('td', {}, value === null ? '—' : value))))),
      ]),
    ]);

  const body = [];
  if (hasTopology) {
    body.push(el('div', { class: 'stat-label' }, 'Topology versions'));
    body.push(table(['Version', 'Number', 'Status', 'Edge ids in this version', 'Created', 'By', 'Summary'], topRows));
    if (olderRows.length) {
      body.push(el('details', { class: 'version-older' }, [
        el('summary', {}, `Show ${olderRows.length} older version${olderRows.length === 1 ? '' : 's'}`),
        table(['Version', 'Number', 'Status', 'Edge ids in this version', 'Created', 'By', 'Summary'], olderRows),
      ]));
    }
  }
  if (hasModels) {
    body.push(el('div', { class: 'stat-label', style: hasTopology ? 'margin-top:14px' : null }, 'Model versions'));
    body.push(table(['Device', 'Type', 'Version', 'Status', 'Confidence', 'Created', 'Active'], modelRows));
  }
  return card('Version history', body, {
    foot: 'Topology and model versions are append-only history. A candidate or suspected version is never treated as confirmed. The edge count is the ids recorded on that version; the live graph also carries provisional and conflicted evidence edges.',
  });
}

// A suspected configuration change is a ConfigurationChangeEvent (contract
// 2.4.0): kind, status ('suspected' | 'confirmed'), confidence, evidence_event_ids,
// occurred_at, device_id/reader_id.  It may arrive as the audit bundle's
// ``configuration_changes`` list or mirrored into a ``configuration_change``
// system event whose details carry the event under ``details.event``.  Neither
// shape is promoted: only a literal ``status === 'confirmed'`` reads confirmed,
// and even that is shown with its published status, never auto-confirmed here.
function suspectedChangesCard(status, diagnostics) {
  const changes = [];
  const add = (raw) => {
    if (!raw || typeof raw !== 'object') return;
    // The details envelope of a mirrored system event: {status, event}.
    const event = raw.event && typeof raw.event === 'object' ? raw.event : raw;
    if (!event.kind && !event.change_id) return;
    changes.push(event);
  };

  const audit = (status && status.audit) || {};
  const lastPass = audit.last_pass || {};
  (Array.isArray(lastPass.configuration_changes) ? lastPass.configuration_changes : []).forEach(add);

  const errors = (diagnostics && diagnostics.errors) || {};
  (Array.isArray(errors.recent_system_events) ? errors.recent_system_events : [])
    .filter((row) => row && row.category === 'configuration_change')
    .forEach((row) => {
      const details = row.details || row.details_json || {};
      add(details.event || details);
    });

  // P1-5: hide the card when there is no suspected change to review.
  if (!changes.length) return null;

  const rows = changes.map((change) => {
    const statusValue = String(change.status || 'suspected').toLowerCase();
    const confirmed = statusValue === 'confirmed';
    // Deliberately NOT derived from detection/confidence: only the published
    // status decides, and a missing status stays suspected.
    const statusCell = confirmed
      ? statusBadge('confirmed')
      : el('span', { class: 'badge', dataset: { tone: 'warn' } }, [
          el('span', { class: 'dot', 'aria-hidden': 'true' }),
          'SUSPECTED',
        ]);
    const evidence = Array.isArray(change.evidence_event_ids)
      ? change.evidence_event_ids.length
      : 0;
    return el('div', { class: 'suspected-change-row', dataset: { status: confirmed ? 'confirmed' : 'suspected' } }, [
      el('span', { class: 'change-kind' }, change.kind ? titleCase(change.kind) : 'Unknown change'),
      statusCell,
      confirmed ? null : badge('not applied', 'mute'),
      el('span', { class: 'change-confidence' },
        `Confidence ${change.confidence === undefined || change.confidence === null ? '—' : percent(change.confidence, 0)}`),
      el('span', { class: 'change-evidence' }, `${evidence} evidence ${evidence === 1 ? 'event' : 'events'}`),
      el('span', { class: 'change-where' },
        [change.device_id, change.reader_id].filter(Boolean).join(' · ') || '—'),
      el('span', { class: 'change-when' }, change.occurred_at ? ago(change.occurred_at) : '—'),
    ]);
  });

  return card('Suspected configuration changes', rows, {
    foot: 'A SUSPECTED change is an uncertain proposal shown with its confidence and evidence count; it is never applied or auto-confirmed. Confirmation is an operator decision.',
  });
}

// Event evidence is drawn from two payloads the panel already fetches: the
// diagnostics event log (system/quality events, including configuration_change
// mirrors) and the isolation verdict list from /isolation.  A verdict shows its
// status, window bounds, competing device ids and reason code, as REQ-UI-009
// requires.  The two sources are labelled so they are never confused.
function eventEvidenceCard(diagnostics, isolation) {
  const entries = [];
  const errors = (diagnostics && diagnostics.errors) || {};
  const system = Array.isArray(errors.recent_system_events) ? errors.recent_system_events : [];
  const quality = Array.isArray(errors.recent_quality_events) ? errors.recent_quality_events : [];
  [...system.map((row) => ({ ...row, source: 'system' })),
   ...quality.map((row) => ({ ...row, source: 'quality' }))]
    .sort((a, b) => String(b.timestamp || b.created_at || '').localeCompare(String(a.timestamp || a.created_at || '')))
    .slice(0, 25)
    .forEach((row) => {
      const tag = row.category || row.code || row.level || row.severity || row.source;
      entries.push({
        when: row.timestamp || row.created_at,
        label: tag ? String(tag) : 'event',
        status: row.level || row.severity || null,
        detail: row.message || row.detail || '',
        evidence: null,
      });
    });

  const verdicts = (isolation && isolation.verdicts) || [];
  (Array.isArray(verdicts) ? verdicts : []).slice(0, 25).forEach((v) => {
    const competitors = Array.isArray(v.competing_device_ids) ? v.competing_device_ids : [];
    const window =
      v.window_start && v.window_end
        ? `${clock(v.window_start)} – ${clock(v.window_end)}`
        : '—';
    entries.push({
      when: v.occurred_at,
      label: v.device_id ? `Isolation · ${v.device_id}` : 'Isolation verdict',
      status: v.status,
      detail: [
        v.reason ? `Reason: ${v.reason}` : null,
        competitors.length ? `Competitors: ${competitors.join(', ')}` : null,
        v.power_window_contaminated ? 'Power window contaminated' : null,
      ].filter(Boolean).join(' · '),
      evidence: window,
    });
  });

  // P1-5: hide the card when the engine has no event evidence to show.
  if (!entries.length) return null;

  const rows = entries.map((entry) =>
    el('div', { class: 'event-evidence-row' }, [
      el('span', { class: 'ee-when' }, entry.when ? ago(entry.when) : '—'),
      el('span', { class: 'ee-label' }, entry.label),
      entry.status ? statusBadge(String(entry.status).toLowerCase()) : null,
      entry.evidence ? el('span', { class: 'ee-window' }, `Window ${entry.evidence}`) : null,
      el('span', { class: 'ee-detail' }, entry.detail || '—'),
    ])
  );
  return card('Event evidence', rows, {
    foot: 'Engine event-log entries and isolation verdicts, newest first. A verdict names the window examined, competing devices and the reason code.',
  });
}

/* ====================================================================== *
 *  U2 — v3 device detail model (pure, node-testable).
 * ---------------------------------------------------------------------- *
 *  A device detail carries its estimate status, identifiability, bounds,
 *  group and provisional flag, the readers that observe it, its mapping/model
 *  history and any candidate single-subject endpoint scope.  Every value is
 *  taken from a published payload; an UNKNOWN or group member never renders a
 *  measured watt, and absent values are null (never 0.0).
 * ====================================================================== */

const _absent = (value) => value === null || value === undefined;
const _str = (value) => (_absent(value) || value === '' ? null : String(value));

// From a v3 device estimate (D4 /devices/{id}) plus its matrix cells, build the
// honest detail the panel shows.  ``device`` may carry ``latest_result`` in the
// legacy shape or a v3 ``estimate``; both are read without inventing values.
function v3DeviceModel(device, cells, records, models, endpoints) {
  const d = device || {};
  const v3 = d.estimate || null;
  const rawEstimate = v3 || d.latest_result || null;
  const hasEstimate = Boolean(rawEstimate) && typeof rawEstimate === 'object';
  const estimate = rawEstimate || {};
  const deviceId = _str(d.device_id) || _str(v3 && v3.subject_id) || _str(d.subject_id);
  const foundCells = Array.isArray(cells) ? cells : [];
  const facts = deviceCellFacts(foundCells);
  // A topology load with no published estimate still has matrix evidence:
  // read the cell's identifiability and bounds rather than calling it
  // "unknown" whenever the engine's own payload already answered.
  const status = _str(estimate.status) || _str(estimate.measurement_status)
    || (hasEstimate ? 'unknown' : (facts.status || 'unknown'));
  const ident = _str(estimate.identifiability)
    || (Array.isArray(estimate.group_members) && estimate.group_members.length
      ? 'non_identifiable' : (facts.identifiability || (hasEstimate ? 'unknown' : 'unknown')));
  const bounds = (estimate.bounds && typeof estimate.bounds === 'object')
    ? estimate.bounds
    : (hasEstimate ? {} : (facts.bounds || {}));
  const low = bounds.lower_w !== undefined ? bounds.lower_w : estimate.min_w;
  const high = bounds.upper_w !== undefined ? bounds.upper_w : estimate.max_w;
  const hasNumber = !_absent(estimate.point_w)
    || (!_absent(estimate.power_w) && !estimate.power_w_is_placeholder
        && ident !== 'non_identifiable');
  const point = !_absent(estimate.point_w) ? estimate.point_w
    : (hasNumber ? estimate.power_w : null);
  // Dev.43: a scene sibling can carry the scene flag flat on the /devices
  // row, on the estimate, or on its newest stored record (records arrive
  // oldest first or unordered; pick the newest by created_at).
  const recordList = Array.isArray(records) ? records : [];
  const newestRecord = _newestFirst(recordList, (r) => _timeValue(
    r && (r.created_at ?? r.timestamp ?? r.updated_at)))[0] || null;
  const newestEst = newestRecord && newestRecord.estimate && typeof newestRecord.estimate === 'object'
    ? newestRecord.estimate : {};
  const newestScene = Boolean(newestRecord)
    && (newestRecord.is_scene_estimate === true || newestEst.is_scene_estimate === true
      || _str(newestRecord.unavailable_reason) === 'multi_light_scene'
      || _str(newestEst.unavailable_reason) === 'multi_light_scene');
  const rowVersions = (d.versions && typeof d.versions === 'object' && !Array.isArray(d.versions))
    ? d.versions
    : ((v3 && v3.versions && typeof v3.versions === 'object' ? v3.versions : null)
      || (estimate.versions && typeof estimate.versions === 'object' ? estimate.versions : null));
  const observedBy = foundCells.map((c) => ({
    reader_id: _str(c && c.reader_id),
    status: _str((c && c.mapping || {}).mapping_status),
    observability: _str((c && c.mapping || {}).observability),
    drill: `/matrix/cells/${encodeURIComponent(_str(c && c.row_id) || deviceId || 'row')}/${encodeURIComponent(_str(c && c.reader_id) || 'reader')}`,
  })).filter((r) => r.reader_id);
  return {
    device_id: deviceId,
    name: _str(d.name) || _str(v3 && (v3.display_name || v3.subject_id)) || deviceId,
    status,
    has_estimate: hasEstimate,
    // dev.55 item 2: the estimate's method (e.g. direct_reading) so the hero
    // never calls a measured direct reading a confirmed stored estimate.
    method: _str(estimate.method) || _str(d.method) || null,
    // dev.52 item 6: the record's own updated_at (never invented) so the
    // Estimate foot can say stored vs live.
    updated_at: _str(estimate.updated_at) || _str(d.updated_at) || _str(v3 && v3.updated_at) || null,
    identifiability: ident,
    unavailable_reason: _str(estimate.unavailable_reason),
    // Item 213: an identified OFF keeps its measured decrease magnitude; the
    // level stays unknown (point_w null, never a negative or a 0 W level).
    transition: _str(estimate.transition) || null,
    transition_identifiable: estimate.transition_identifiable === true,
    decrease_w: estimate.decrease_w !== null && estimate.decrease_w !== undefined
      && Number.isFinite(Number(estimate.decrease_w)) ? Number(estimate.decrease_w) : null,
    // Dev.43: a scene flag can arrive flat on the /devices row (all scene
    // siblings now carry it) or on the estimate; read both.
    is_scene_estimate: estimate.is_scene_estimate === true
      || estimate.unavailable_reason === 'multi_light_scene'
      || d.is_scene_estimate === true
      || (v3 && v3.is_scene_estimate === true)
      || newestScene,
    // Dev.43 finding 6: carry the device's current topology/mapping versions
    // so history rows computed on older versions can be marked.
    versions: rowVersions,
    point_w: hasNumber ? point : null,
    bounds: { lower_w: _absent(low) ? null : low, upper_w: _absent(high) ? null : high, basis: bounds.basis ?? null },
    group_id: _str(estimate.group_id) || _str(facts.group_id)
      || (Array.isArray(estimate.group_members)
        ? 'group' : null),
    provisional: estimate.provisional === true || status === 'provisional',
    observed_by: observedBy,
    records: Array.isArray(records) ? records : [],
    models: Array.isArray(models) ? models : ((models && models.versions) || []),
    model_active: (models && typeof models === 'object' && models.active) || null,
    model_versions: (models && Array.isArray(models.versions)) ? models.versions : [],
    model_error: (models && models.__models_error) || null,
    endpoint_scope: _endpointScope(endpoints, deviceId),
  };
}

// boundsText is shared with the Devices card through labels.js so the card
// and the detail always print the same sentence for the same bounds pair.
const _closedBounds = (bounds) => Boolean(bounds) && typeof bounds === 'object'
  && !_absent(bounds.lower_w) && !_absent(bounds.upper_w)
  && Number(bounds.lower_w) === Number(bounds.upper_w);

// GET /endpoints answers ``{endpoints: [...]}``; tolerate a bare list.
const _endpointList = (payload) => {
  if (Array.isArray(payload)) return payload;
  if (payload && Array.isArray(payload.endpoints)) return payload.endpoints;
  return [];
};

// The candidate single-subject endpoint that names *this* device (DEC-05/06).
// A circuit CT is also scope_status=candidate but is never single-subject, so
// it must not offer a scope review on an unrelated device page.
function _endpointScope(endpoints, deviceId = null) {
  const list = _endpointList(endpoints);
  const subjectOf = (e) => _str(e.scope_subject_id) || _str(e.subject_id);
  const candidate = list.find((e) => e
    && (e.scope_status === 'candidate' || e.scope === 'candidate')
    && (_absent(e.scope) || e.scope === 'single_subject' || e.scope === 'candidate')
    && (deviceId === null || subjectOf(e) === deviceId));
  if (!candidate) return null;
  return {
    endpoint_id: _str(candidate.endpoint_id) || _str(candidate.id),
    subject_id: subjectOf(candidate),
    status: 'candidate',
    confirm_path: `/endpoints/${encodeURIComponent(_str(candidate.endpoint_id) || _str(candidate.id))}/scope`,
  };
}

// The "Observed by readers" card reuses the v3 row drill per reader: each row
// names the reader and links to the cell evidence, never a fabricated watt.
function observedByReadersCard(model, maps = null, staleMap = null) {
  const rows = (model && model.observed_by) || [];
  const notReportingOf = (id) => Boolean(model && model.reader_not_reporting === true
    && (model.reader_loss_readers || []).map(String).includes(String(id))
    && (!model.reader_states || model.reader_states[String(id)] === 'not_reporting'));
  const staleOf = (id) => {
    if (staleMap && typeof staleMap.get === 'function') {
      const hit = staleMap.get(String(id));
      if (hit) return hit;
    }
    if (model && model.stale === true && (model.stale_readers || []).map(String).includes(String(id))) {
      return { reason: model.stale_reason || 'stale' };
    }
    return null;
  };
  const readerCell = (id) => {
    const raw = _absent(id) ? '—' : String(id);
    if (raw === '—') return raw;
    if (!maps) return el('span', { title: _rawTitle(shortId(raw) || '—', raw) }, [shortId(raw) || '— ', _rawIdSpan(raw)]);
    const text = displayLabel('reader', raw, maps, { duplicates: maps.counts || labelCounts(maps) });
    if (!text || text === raw) {
      return el('span', { title: _rawTitle(shortId(raw) || '—', raw) }, [shortId(raw) || '— ', _rawIdSpan(raw)]);
    }
    return el('span', { title: _rawTitle(text, raw) }, [text, _rawIdSpan(raw)]);
  };
  // Dev.63: one plain note for a light load on a declared non-lighting
  // circuit, next to the observed-by readers.  Shown when the engine withheld
  // the reading as implausible, or when a light with no wattage sits on a
  // non-lighting declared reader label.  Never a raw reader id.
  const implausibleLabel = _declaredReaderLabel(model && model.reader_label);
  const hasNumericPower = Boolean(model && model.point_w !== null && model.point_w !== undefined
    && Number.isFinite(Number(model.point_w)) && model.has_estimate !== false);
  const implausibleNote = model
    && !hasNumericPower
    && _loadIsLight(model.name || '')
    && String(model.unavailable_reason || '') === IMPLAUSIBLE_CT_REASON
    ? el('p', { class: 'stat-hint implausible-ct-note' }, _implausibleCtNote(implausibleLabel))
    : null;
  return card('Observed by readers', [
    ...(implausibleNote ? [implausibleNote] : []),
    ...(rows.length ? rows.map((r) => {
    const hit = staleOf(r.reader_id);
    const absent = notReportingOf(r.reader_id);
    const hidden = Boolean(hit) || absent;
    return el('div', { class: 'device-observer-row' }, [
      el('span', { class: 'chip chip-ct' }, readerCell(r.reader_id)),
      absent ? badge('Reader not reporting', 'warn') : (hit ? badge('Stale reader', 'warn') : null),
      // Dev.46 finding 5: a stale reader must not sit beside a bare
      // Confirmed/Direct badge as if the cell were fresh evidence.
      !hidden && r.status ? badge(label(r.status), 'info') : null,
      !hidden && r.observability ? badge(label(r.observability), 'mute') : null,
      el('a', { class: 'v3-provenance', href: `#${r.drill}` }, 'Evidence'),
      absent
        ? el('p', { class: 'stat-hint absent-reason reader-not-reporting' }, NOT_REPORTING_TEXT)
        : null,
      hit
        ? el('p', { class: 'stat-hint stale-reader-reason' },
            `Stale reader — ${hit.reason || 'no recent sample'}; its last stored value is not fresh.`)
        : null,
    ]);
  }) : [el('p', { class: 'stat-hint' }, 'No matrix cell observes this device yet.')])],
  {
    foot: 'A reader is an observation, not a device. Shared conductors are shown with their bounds, never a per-device watt.',
  });
}

// --- Learned model card --------------------------------------------------- *
// The /models/{id} payload is the only place a topology load's learned model
// is published (the /devices list carries only loads with a published
// estimate).  Two sources are read: the payload itself (active version, its
// spec and the full version list) and, when the route is absent, the
// diagnostics model summary so a known active model is never called absent.
// Raw ids stay behind the Raw IDs switch / element titles.

const _modelClassText = (modelClass) => {
  const value = String(modelClass || '').toLowerCase();
  if (value === 'fixed') return 'Fixed level';
  if (value === 'delta') return 'On/off changes';
  if (!value) return null;
  return titleCase(value);
};

const _modelBasisText = (basis) => {
  const value = String(basis || '').toLowerCase();
  if (value === 'delta') return 'On/off changes';
  if (value === 'fixed') return 'Fixed level';
  if (!value) return null;
  return titleCase(value);
};

function _diagnosticsModel(modelState) {
  const id = modelState && modelState.deviceId;
  const devices = modelState && modelState.diagnostics
    && modelState.diagnostics.models && modelState.diagnostics.models.devices;
  if (!id || !devices || typeof devices !== 'object') return null;
  const entry = devices[String(id)];
  return entry && typeof entry === 'object' ? entry : null;
}

function _learnedModelSummary(modelState) {
  const payload = modelState && modelState.payload;
  const active = payload && typeof payload === 'object' ? payload.active : null;
  if (active && typeof active === 'object') {
    const spec = active.spec && typeof active.spec === 'object' ? active.spec : null;
    const level = spec && spec.levels && spec.levels.active ? spec.levels.active : null;
    // Dev.43 finding 5: keep the active level's MAD and the learned on/off
    // transition deltas (median, MAD, n) when published; null when absent so
    // a legacy model payload still renders the original wording.
    const delta = spec && spec.transition_delta && typeof spec.transition_delta === 'object'
      ? spec.transition_delta : null;
    const deltaOf = (key) => {
      const item = delta && delta[key] && typeof delta[key] === 'object' ? delta[key] : null;
      if (!item) return null;
      return {
        median_w: typeof item.median_w === 'number' && Number.isFinite(item.median_w) ? item.median_w : null,
        mad_w: typeof item.mad_w === 'number' && Number.isFinite(item.mad_w) ? item.mad_w : null,
        n: item.n !== undefined && item.n !== null && Number.isFinite(Number(item.n)) ? Number(item.n) : null,
      };
    };
    return {
      source: 'models',
      version: active.number ?? active.version ?? active.version_number ?? null,
      version_id: _str(active.version_id),
      model_class: _str(active.model_class || active.model_type),
      basis: _str(active.basis),
      median_w: level && typeof level.median_w === 'number' ? level.median_w : null,
      mad_w: level && typeof level.mad_w === 'number' && Number.isFinite(level.mad_w) ? level.mad_w : null,
      sample_count: level && level.n !== undefined && level.n !== null ? level.n : null,
      transition_on: deltaOf('on'),
      transition_off: deltaOf('off'),
      transition_delta: deltaOf('delta'),
      created_at: active.created_at || null,
    };
  }
  const diag = _diagnosticsModel(modelState);
  if (diag) {
    const diagDelta = diag.transition_delta && typeof diag.transition_delta === 'object'
      ? diag.transition_delta : null;
    return {
      source: 'diagnostics',
      version: diag.version ?? null,
      version_id: _str(diag.version_id),
      model_class: _str(diag.model_class || diag.model_type),
      basis: _str(diag.basis),
      median_w: null,
      mad_w: null,
      sample_count: diag.sample_count ?? null,
      transition_on: diagDelta ? diagDelta.on || null : null,
      transition_off: diagDelta ? diagDelta.off || null : null,
      transition_delta: diagDelta ? diagDelta.delta || null : null,
      created_at: diag.created_at || null,
    };
  }
  return null;
}

function _transitionRow(labelText, prior) {
  if (!prior || typeof prior !== 'object') return null;
  const n = prior.n !== undefined && prior.n !== null ? Number(prior.n) : null;
  const median = typeof prior.median_w === 'number' ? prior.median_w : null;
  if (median === null) return null;
  const sign = median > 0 ? '+' : '';
  return [`${labelText}`, `${sign}${watts(median)}${n !== null ? ` · ${n} change${n === 1 ? '' : 's'}` : ''}`];
}

function learnedModelCard(modelState, model = null) {
  const summary = _learnedModelSummary(modelState);
  if (!summary) return null;
  const payload = modelState && modelState.payload;
  const active = payload && payload.active && typeof payload.active === 'object'
    ? payload.active : null;
  const spec = active && active.spec && typeof active.spec === 'object' ? active.spec : null;
  const transitions = spec && spec.transition_delta && typeof spec.transition_delta === 'object'
    ? spec.transition_delta : null;
  const rows = [
    ['Status', badge('Active', 'ok')],
    ['Version', summary.version !== null && summary.version !== undefined ? `v${summary.version}` : '—'],
  ];
  const classText = _modelClassText(summary.model_class);
  const basisText = _modelBasisText(summary.basis);
  if (classText || basisText) {
    const parts = [classText, basisText && basisText !== classText ? basisText : null].filter(Boolean);
    rows.push(['Type', parts.join(' · ')]);
  }
  if (summary.median_w !== null && summary.median_w !== undefined) {
    // Dev.43 finding 5: show the learned spread beside the level when the
    // model publishes it, matching the blocker sentence's range wording.
    const hasMad = typeof summary.mad_w === 'number' && Number.isFinite(summary.mad_w);
    rows.push(['When on', hasMad
      ? `About ${watts(summary.median_w)} ± ${watts(summary.mad_w)} MAD`
      : `About ${watts(summary.median_w)}`]);
  }
  if (summary.sample_count !== null && summary.sample_count !== undefined) {
    rows.push(['Samples', `${summary.sample_count} learned reading${Number(summary.sample_count) === 1 ? '' : 's'}`]);
  }
  if (summary.created_at) rows.push(['Learned', ago(summary.created_at)]);
  const on = transitions ? _transitionRow('Turning on', transitions.on) : null;
  const off = transitions ? _transitionRow('Turning off', transitions.off) : null;
  const delta = transitions ? _transitionRow('Small step', transitions.delta) : null;
  const meta = [
    summary.version_id
      ? el('span', {
        class: 'raw-id',
        title: _rawTitle(_versionPlainLabel(summary.version_id), summary.version_id),
        hidden: !_showRawIds(),
      }, summary.version_id)
      : null,
    payload && payload.model_set_id
      ? el('span', {
        class: 'raw-id',
        title: _rawTitle(_versionPlainLabel(payload.model_set_id), payload.model_set_id),
        hidden: !_showRawIds(),
      }, String(payload.model_set_id))
      : null,
  ];
  const activeLabel = summary.version !== null && summary.version !== undefined
    ? `v${summary.version}` : null;
  const estimateFromOlder = Boolean(model && activeLabel
    && (model.numeric_estimate || model.numeric_confirmed)
    && ((model.estimate_model_version && model.estimate_model_version !== activeLabel)
      || !model.estimate_model_version));
  const olderNote = estimateFromOlder
    ? (model.estimate_model_version
        ? `The current estimate came from model ${model.estimate_model_version}; the active learned model is ${activeLabel} (${summary.created_at ? ago(summary.created_at) : 'newer'}). The learned level above is not the value shown as the estimate.`
        : `The current estimate has no model version recorded; the active learned model is ${activeLabel} (${summary.created_at ? ago(summary.created_at) : 'newer'}). The learned level above is not the value shown as the estimate.`)
    : null;
  const body = [
    kv(rows),
    olderNote
      ? el('p', { class: 'stat-hint estimate-model-note', style: 'margin-top:8px' }, olderNote)
      : null,
    on || off || delta
      ? el('div', { class: 'stat-label', style: 'margin-top:14px' }, 'Learned changes')
      : null,
    on || off || delta
      ? kv([on, off, delta].filter(Boolean))
      : null,
    summary.source === 'diagnostics'
      ? el('p', { class: 'stat-hint', style: 'margin-top:10px' },
          `A learned model is active for this load (v${summary.version ?? '—'}).`)
      : null,
    meta.some(Boolean)
      ? el('div', { style: 'margin-top:10px' }, meta.filter(Boolean))
      : null,
  ];
  return card('Learned model', body, {
    foot: 'The engine learns this load’s level and on/off changes from validated cycles; the model is used once the engine can tell this load apart from the other loads on its reader.',
  });
}

// The v3 estimate card: status, identifiability, bounds, group, provisional.
// P1-8: the heading leads in plain language; "v3" stays a secondary hint and
// each technical term is explained beside its value.
function v3DeviceEstimateCard(model) {
  const m = model || {};
  const bounds = m.bounds || {};
  const nonIdentifiable = m.identifiability === 'non_identifiable';
  // A load with no published device estimate carries only its matrix cells'
  // per-reader facts.  When those cells say "identifiable / estimated / 0-0
  // posterior", that is cell evidence, never a device-level grade or a
  // device bound of 0.00 W - 0.00 W.  Say plainly that no estimate exists yet.
  const cellOnly = m.has_estimate === false && m.identifiability === 'identifiable';
  return card('Estimate', [
    kv([
      cellOnly
        ? ['Status', badge('Not yet estimated', 'mute')]
        : ['Status', badge(label(m.status || 'unknown'), m.provisional ? 'warn' : 'info')],
      cellOnly
        ? ['Identifiability', badge('Per-reader matrix cells only', 'mute')]
        : ['Identifiability', badge(label(m.identifiability || 'unknown'), 'warn')],
      ['Point', _absent(m.point_w) ? '—' : watts(m.point_w)],
      // Cell-only evidence with closed 0–0 bounds is not a device bound (it
      // would read as "0.00 W – 0.00 W" beside "no estimate yet"); show the
      // same em dash the absent card uses.  An open bound is real evidence and
      // prints in the shared wording.
      ['Bounds', cellOnly && _closedBounds(bounds) ? '—' : boundsText(bounds)],
      ['Group', m.group_id || '—'],
      ['Provisional', m.provisional ? badge('PROVISIONAL', 'warn') : badge('No', 'mute')],
    ]),
    m.stale === true
      ? el('p', { class: 'stat-hint absent-reason stale-reason' },
          `Reader stale — ${m.stale_reason || 'no recent sample'}. This last stored value is not a fresh reading.`)
      : null,
    m.reader_loss_message
      ? el('p', { class: 'stat-hint absent-reason reader-loss-caveat' }, m.reader_loss_message)
      : null,
    m.estimate_model_version && m.active_model_version
      && m.estimate_model_version !== m.active_model_version
      ? el('p', { class: 'stat-hint estimate-model-note' },
          `This estimate came from model ${m.estimate_model_version}; the active learned model is ${m.active_model_version}.`)
      : null,
    (m.numeric_estimate || m.numeric_confirmed) && !m.estimate_model_version
      ? el('p', { class: 'stat-hint estimate-model-note' },
          m.active_model_version
            ? `This stored estimate did not record a model version; the active learned model is ${m.active_model_version}.`
            : 'This stored estimate did not record a model version.')
      : null,
    cellOnly
      ? el('p', { class: 'stat-hint', style: 'margin-top:10px' },
          'The matrix cells behind this load carry per-reader estimates only. No device-level estimate has been published yet, so there is no device status, identifiability grade or bounds to show.')
      : null,
    !cellOnly && m.has_estimate === true
      && String(m.status || '').toLowerCase() === 'measured'
      && String(m.identifiability || '').toLowerCase() === 'identifiable'
      && typeof m.point_w === 'number' && m.point_w === 0
      ? el('p', { class: 'stat-hint', style: 'margin-top:10px' },
          'A measured 0.00 W is a real zero reading (the load is idle or nothing is plugged in), not a missing value.')
      : null,
    el('p', { class: 'stat-hint', style: 'margin-top:10px' },
      'Identifiability means whether the engine can tell this load’s power apart from other loads on the same circuit. Bounds are the lowest and highest watts it can honestly give.'),
    nonIdentifiable
      ? el('p', { class: 'stat-hint', style: 'margin-top:10px' },
          'This load is not identifiable on its own. Only the group sum has an honest value; no per-device watt is published.')
      : null,
    nonIdentifiable
      ? el('p', { class: 'stat-hint absent-reason' },
          absentReason('card', { identifiability: m.identifiability, group_id: m.group_id }))
      : null,
    ['negative_estimate', 'off_transition_identified', 'multi_light_scene',
      'shared_ct_mapping_unconfirmed'].includes(String(m.unavailable_reason || ''))
      ? el('p', { class: 'stat-hint absent-reason' },
          _v3UnavailableText(m.unavailable_reason, m))
      : null,
  ], { foot: m.estimate_foot || 'Status and bounds come from the engine’s latest reading for this load.' });
}

// Mapping/model history from /devices/{id}/records and /matrix/rows/{id}, plus
// the L1 /models/{id} version list.  A candidate scope is never auto-confirmed.
function v3HistoryCard(model, maps = null) {
  const m = model || {};
  const readerCell = (id) => {
    const raw = _absent(id) ? '—' : String(id);
    if (raw === '—') return raw;
    if (!maps) return el('span', { title: _rawTitle(shortId(raw) || '—', raw) }, [shortId(raw) || '— ', _rawIdSpan(raw)]);
    const text = displayLabel('reader', raw, maps, { duplicates: maps.counts || labelCounts(maps) });
    if (!text || text === raw) {
      return el('span', { title: _rawTitle(shortId(raw) || '—', raw) }, [shortId(raw) || '— ', _rawIdSpan(raw)]);
    }
    return el('span', { title: _rawTitle(text, raw) }, [text, _rawIdSpan(raw)]);
  };
  // v3 interpretation chain entries carry record status, estimate status,
  // point_w (null stays "—"), revision, created_at and event group.  A minimal
  // legacy-shaped row (record_id + reason/status + created_at only) still
  // renders every heading with em dashes for the absent columns.
  const recordId = (r) => _str(r && (r.record_id || r.id));
  const recordStatus = (r) => _str(r && (r.record_status || r.result_status
    || (r && typeof r.status === 'string' && !r.estimate_status ? r.status : null)
    || (r && r.status)));
  const estimate = (r) => (r && r.estimate && typeof r.estimate === 'object'
    ? r.estimate
    : (r && typeof r === 'object' ? r : null));
  const recordEstimateStatus = (r) => {
    const est = estimate(r);
    if (!est) return null;
    return _str(r && r.estimate_status) || _str(est.status) || null;
  };
  const recordPoint = (r) => {
    // Dev.65: an unresolved record is not a confirmed numeric estimate.
    if (String(r && (r.record_status || r.status) || '').toLowerCase() === 'unresolved') return null;
    if (r && r.point_w !== undefined) return r.point_w;
    const est = estimate(r);
    if (est && est.point_w !== undefined) return est.point_w;
    return null;
  };
  const recordRevision = (r) => (_absent(r && (r.interpretation_revision ?? r.revision))
    ? null
    : String(r.interpretation_revision ?? r.revision));
  const recordGroup = (r) => _str(r && (r.event_group_id || r.group_id));
  const recordCell = (r) => {
    const rid = recordId(r);
    if (!rid) return '—';
    return el('span', { title: _rawTitle(shortId(rid) || rid, rid) }, [shortId(rid) || rid, _rawIdSpan(rid)]);
  };
  const groupCell = (r) => {
    const gid = recordGroup(r);
    if (!gid) return '—';
    const plain = shortId(gid) || gid;
    return el('a', { href: `#/debug?group=${encodeURIComponent(gid)}`, title: _rawTitle(plain, gid) }, [
      plain,
      _rawIdSpan(gid),
    ]);
  };
  // /devices/{id}/records serves the chain oldest first (newest `limit` rows).
  // Show the newest rows first and cap the table; state the count honestly.
  const allRecords = Array.isArray(m.records) ? m.records : [];
  const orderedRecords = _newestFirst(allRecords, (r) => _timeValue(
    r && (r.created_at ?? r.timestamp ?? r.updated_at)));
  const shownRecords = orderedRecords.slice(0, RECORD_LIMIT);
  const recordCount = allRecords.length
    ? (allRecords.length > shownRecords.length
      ? `Showing the latest ${shownRecords.length} of ${allRecords.length} interpretation records, newest first.`
      : `Showing all ${allRecords.length} interpretation record${allRecords.length === 1 ? '' : 's'}, newest first.`)
    : null;
  // Dev.43 finding 6: a record row computed under an older topology or mapping
  // version than the device's current versions gets a plain cue beside its
  // reason.  Rows without versions, or matching either current pair, carry no
  // cue; all ids stay in the title path only.
  const currentVersions = m.versions && typeof m.versions === 'object' && !Array.isArray(m.versions)
    ? m.versions : null;
  const versionPairText = (topo, map) => [
    topo ? `Topology ${_versionPlainLabel(topo)}` : null,
    map ? `Mapping ${_versionPlainLabel(map)}` : null,
  ].filter(Boolean).join(' / ');
  const oldVersionsCue = (r) => {
    if (!currentVersions) return null;
    const rv = (r && r.versions && typeof r.versions === 'object' && !Array.isArray(r.versions))
      ? r.versions
      : ((r && r.estimate && r.estimate.versions && typeof r.estimate.versions === 'object')
        ? r.estimate.versions : null);
    if (!rv) return null;
    const curTopo = _str(currentVersions.topology_version_id);
    const curMap = _str(currentVersions.mapping_version_id);
    const rowTopo = _str(rv.topology_version_id);
    const rowMap = _str(rv.mapping_version_id);
    const topoOld = Boolean(curTopo && rowTopo && String(rowTopo) !== String(curTopo));
    const mapOld = Boolean(curMap && rowMap && String(rowMap) !== String(curMap));
    if (!topoOld && !mapOld) return null;
    const rowPlain = versionPairText(rowTopo, rowMap);
    const curPlain = versionPairText(curTopo, curMap);
    const rawTitle = `Older versions: record ${rowTopo || '—'} / ${rowMap || '—'} vs current ${curTopo || '—'} / ${curMap || '—'}`;
    return badge('Older versions', 'warn', {
      title: _showRawIds() ? rawTitle : `Older versions: record ${rowPlain} vs current ${curPlain}`,
    });
  };
  const recordReasonText = (r) => {
    const est = (r && r.estimate && typeof r.estimate === 'object') ? r.estimate : {};
    const flatReason = _str(r && r.unavailable_reason);
    const estReason = _str(est.unavailable_reason);
    // Dev.41 item 2 + dev.43: a scene step kept the honest reason, but the
    // panel can tell a scene from one stored negative reading and must name
    // the scene.  A scene sibling may also carry shared_ct_mapping_unconfirmed;
    // the scene wording still wins on the reason line.
    const recSceneFlag = Boolean(r && (r.is_scene_estimate === true || est.is_scene_estimate === true));
    const isScene = recSceneFlag || flatReason === 'multi_light_scene' || estReason === 'multi_light_scene';
    if (isScene && (recSceneFlag || flatReason === 'negative_estimate' || estReason === 'negative_estimate'
      || flatReason === 'multi_light_scene' || estReason === 'multi_light_scene'
      || flatReason === 'shared_ct_mapping_unconfirmed' || estReason === 'shared_ct_mapping_unconfirmed')) {
      return 'Several lights or devices changed together in one scene — the measured step cannot be assigned to this one load alone.';
    }
    // Dev.42: a concrete mapping blocker wins over the generic lifecycle
    // "Window Closed" reason.
    // Dev.65: for an implausible CT mapping the load's stored placeholder
    // rows must not name the shared-mapping blocker as the reason.
    if (m.implausible === true && (flatReason === 'shared_ct_mapping_unconfirmed'
      || estReason === 'shared_ct_mapping_unconfirmed'
      || flatReason === IMPLAUSIBLE_CT_REASON || estReason === IMPLAUSIBLE_CT_REASON)) {
      return 'Implausible CT mapping — the reading is withheld as implausible.';
    }
    if (flatReason === 'shared_ct_mapping_unconfirmed'
      || estReason === 'shared_ct_mapping_unconfirmed') {
      return _V3_REASON_LABELS.shared_ct_mapping_unconfirmed;
    }
    // Dev.65: an unresolved record is placeholder history, never a confirmed
    // story; do not print its numeric point beside a confirmed status.
    if (String(r && (r.record_status || r.status) || '').toLowerCase() === 'unresolved') {
      return 'Unresolved record — not a confirmed estimate';
    }
    if (flatReason === 'negative_estimate') {
      return 'Negative stored reading — shown as unknown';
    }
    if (_str(r && r.unavailable_reason) === 'off_transition_identified') {
      const est = estimate(r) || {};
      const drop = r.decrease_w !== undefined && r.decrease_w !== null
        ? r.decrease_w : est.decrease_w;
      const dropText = drop !== undefined && drop !== null && Number.isFinite(Number(drop))
        ? ` — ${watts(Number(drop))} decrease` : '';
      return `Identified OFF${dropText}`;
    }
    return label(_str((r && r.reason) || recordStatus(r)) || 'unknown');
  };
  const recordReasonCell = (r) => {
    const cue = oldVersionsCue(r);
    const reason = recordReasonText(r);
    if (!cue) return reason;
    return el('div', { class: 'record-reason' }, [
      el('span', {}, reason),
      ' ',
      cue,
    ]);
  };
  // dev.48/dev.49: when the reader is stale every stored record row carries a
  // plain cue beside its status badge, and the caption names it once above the
  // table.  The rows are stored history and stay visible, never removed.  A
  // fresh cue node is created per row: one DOM node inserted into several rows
  // is moved by the DOM and only the last row keeps it.
  const staleCue = () => (m.reader_not_reporting === true
    ? badge(NOT_REPORTING_TEXT, 'warn', { dot: true })
    : (m.stale === true ? badge('Stored record — reader stale', 'warn', { dot: true }) : null));
  const recordStatusCell = (r) => {
    const status = recordStatus(r) ? statusBadge(recordStatus(r)) : '—';
    const cue = staleCue();
    if (!cue) return status;
    return el('span', { class: 'record-status' }, [status, ' ', cue]);
  };
  const recordRows = shownRecords.map((r) => [
    recordCell(r),
    recordReasonCell(r),
    recordStatusCell(r),
    recordEstimateStatus(r) ? statusBadge(recordEstimateStatus(r)) : '—',
    recordPoint(r) === null || recordPoint(r) === undefined ? '—' : watts(recordPoint(r)),
    recordRevision(r) === null ? '—' : `Rev ${recordRevision(r)}`,
    r && r.created_at ? ago(r.created_at) : '—',
    groupCell(r),
  ]);
  const cellRows = (m.observed_by || []).map((r) => {
    const state = m.reader_states ? m.reader_states[String(r.reader_id)] : null;
    const hit = (m.stale === true && (m.stale_readers || []).map(String).includes(String(r.reader_id)))
      ? { reason: m.stale_reason || 'stale' } : null;
    if (state === 'not_reporting') {
      return [
        el('span', {}, [readerCell(r.reader_id), ' ', badge('Reader not reporting', 'warn')]),
        NOT_REPORTING_TEXT,
        '—',
      ];
    }
    return [
      hit
        ? el('span', {}, [readerCell(r.reader_id), ' ', badge('Stale reader', 'warn')])
        : readerCell(r.reader_id),
      hit ? 'stale reader' : (r.status || '—'),
      hit ? '—' : (r.observability || '—'),
    ];
  });
  const activeModel = m.model_active || null;
  const activeVersionId = activeModel ? _str(activeModel.version_id) : null;
  const published = Array.isArray(m.model_versions) ? m.model_versions : (m.models || []);
  // When the /models route is unavailable but diagnostics names an active
  // model, show that model as the one published row instead of calling the
  // load model-less.
  const fallbackSummary = !published.length ? (m.model_summary || null) : null;
  const modelVersions = published.length
    ? published
    : (fallbackSummary && fallbackSummary.source === 'diagnostics'
      ? [{
          version_id: fallbackSummary.version_id,
          number: fallbackSummary.version,
          model_class: fallbackSummary.model_class,
          sample_count: fallbackSummary.sample_count,
          created_at: fallbackSummary.created_at,
          status: 'active',
        }]
      : []);
  const versionStatus = (v) => {
    if (!v) return 'Previous';
    if (activeVersionId && _str(v.version_id) === activeVersionId) return 'Active';
    if (v.status) return label(_str(v.status));
    return 'Superseded';
  };
  const sampleCountOf = (v) => {
    const spec = v && v.spec && typeof v.spec === 'object' ? v.spec : null;
    const level = spec && spec.levels && spec.levels.active ? spec.levels.active : null;
    const n = level && level.n !== undefined && level.n !== null
      ? level.n
      : (v && v.sample_count !== undefined && v.sample_count !== null ? v.sample_count : null);
    return n === null ? '—' : String(n);
  };
  const modelRows = modelVersions.map((v) => [
    v && (v.number ?? v.version) !== undefined && (v.number ?? v.version) !== null
      ? `v${v.number ?? v.version}` : '—',
    versionStatus(v),
    _str(v && (v.model_class || v.model_type)) ? titleCase(_str(v.model_class || v.model_type)) : '—',
    sampleCountOf(v),
    v && v.created_at ? ago(v.created_at) : '—',
  ]);
  const measuredOnly = m.has_estimate === true
    && String(m.status || '').toLowerCase() === 'measured';
  const modelEmpty = fallbackSummary
    ? null
    : (m.model_error && m.model_error.status !== 404
      ? 'The learned model could not be loaded from the engine right now.'
      : (measuredOnly
        ? 'No model version published yet — a directly measured load needs no learned model.'
        : 'No learned model published yet — a model is created after repeated, validated cycles.'));
  // Each cell carries its column heading in data-label so the phone layout
  // (<=480 px, CSS block "dev31-g2") stacks a row as labelled key/value lines
  // instead of hiding the right-hand columns behind sideways scroll.
  const table = (headings, rows, empty) => rows.length
    ? el('div', { class: 'table-wrap' }, [el('table', { class: 'data device-stack' }, [
        el('thead', {}, el('tr', {}, headings.map((h) => el('th', {}, h)))),
        el('tbody', {}, rows.map((cells) => el('tr', {}, cells.map((c, i) =>
          el('td', { 'data-label': headings[i] || '' }, c))))),
      ])])
    : el('p', { class: 'stat-hint' }, empty);
  return card('Mapping & model history', [
    el('div', { class: 'stat-label' }, 'Inference records'),
    recordCount ? el('p', { class: 'stat-hint record-count-note' }, recordCount) : null,
    m.reader_loss_message
      ? el('p', { class: 'stat-hint stale-records-note reader-loss-note' }, m.reader_loss_message)
      : null,
    m.stale === true && m.reader_not_reporting !== true
      ? el('p', { class: 'stat-hint stale-records-note' },
          'Stored record — reader stale: these saved records are history, not a fresh reading.')
      : null,
    table(
      ['Record', 'Reason', 'Record status', 'Estimate status', 'Power', 'Revision', 'When', 'Event group'],
      recordRows,
      'No event inference records published.'
    ),
    el('div', { class: 'stat-label', style: 'margin-top:14px' }, 'Mapping cells'),
    table(['Reader', 'Status', 'How observed'], cellRows, 'No mapping cells published.'),
    el('div', { class: 'stat-label', style: 'margin-top:14px' }, 'Model versions'),
    table(['Version', 'Status', 'Type', 'Samples', 'Learned'], modelRows, modelEmpty),
  ], { foot: 'History is append-only. A rejected or candidate version is never shown as active.' });
}

// Endpoint scope review (D2, DEC-05/06): confirm or reject a candidate
// single-subject scope.  These are the only writes and happen on user action.
// The body is the D2 route's contract: ``{action: 'confirm'|'reject'}`` plus
// an optional ``subject_id`` (api/routes/endpoints.py).
async function confirmEndpointScope(endpointId, http = post, subjectId = null) {
  if (_absent(endpointId)) return null;
  const body = { action: 'confirm' };
  if (!_absent(subjectId)) body.subject_id = String(subjectId);
  return http(`/endpoints/${encodeURIComponent(String(endpointId))}/scope`, body);
}

async function rejectEndpointScope(endpointId, http = post) {
  if (_absent(endpointId)) return null;
  return http(`/endpoints/${encodeURIComponent(String(endpointId))}/scope`, { action: 'reject' });
}

function endpointScopeCard(model) {
  const scope = model && model.endpoint_scope;
  if (!scope) return null;
  return card('Endpoint scope review', [
    kv([
      ['Endpoint', scope.endpoint_id || '—'],
      ['Subject', scope.subject_id || '—'],
      ['Status', badge('CANDIDATE', 'warn')],
    ]),
    el('div', { style: 'margin-top:12px;display:flex;gap:8px' }, [
      el('button', {
        class: 'btn btn-sm', type: 'button',
        onclick: () => confirmEndpointScope(scope.endpoint_id, post, scope.subject_id).then(
          () => notify('Scope confirmed', 'This endpoint is now a single-subject measurement.'),
          (err) => notify('Could not confirm scope', describeError(err), 'bad')
        ),
      }, 'Confirm scope'),
      el('button', {
        class: 'btn btn-sm btn-ghost', type: 'button',
        onclick: () => rejectEndpointScope(scope.endpoint_id).then(
          () => notify('Scope rejected', 'The candidate scope was rejected.'),
          (err) => notify('Could not reject scope', describeError(err), 'bad')
        ),
      }, 'Reject scope'),
    ]),
  ], { foot: 'A single-subject endpoint measures one load. Only an operator may confirm its scope.' });
}

// Wire the v3 cards into the device detail view.  Called by renderDevice with
// data from the payloads it already fetches plus the additive v3 routes.
// dev.60 item 2: a current /matrix payload may pin the published snapshot id;
// carry it onto /matrix/rows/{id} exactly like the Matrix cell drills.  A
// historical `at=` view or an old payload without snapshot_id keeps the plain URL.
// dev.71 item 470: carry it onto /devices/{id}/records and /devices/{id} too, so
// the device page tells the same instant as the grid/snapshot it renders.
// dev.60 item 3: one statusBanner call shared by the Devices list and the
// Device detail page (the shared-view wiring pin expects one call per view).
function _devicesStatusBanner(health, status, snapshot) {
  return renderStatusBanner(statusBanner(health, status, snapshot, null, null));
}

function _deviceSnapshotQuery(payload) {
  const id = payload && typeof payload === 'object' ? payload.snapshot_id : null;
  if (id === null || id === undefined || id === '') return '';
  if (payload.at !== undefined && payload.at !== null) return '';
  return `?snapshot_id=${encodeURIComponent(String(id))}`;
}

async function fetchDeviceV3(deviceId, signal, preloadedEndpoints = undefined, matrixPayload = undefined) {
  const snapshotQuery = _deviceSnapshotQuery(matrixPayload);
  const [records, row, endpoints] = await Promise.all([
    get(`/devices/${encodeURIComponent(deviceId)}/records${snapshotQuery}`, signal).catch(() => []),
    get(`/matrix/rows/${encodeURIComponent(deviceId)}${snapshotQuery}`, signal).catch(() => null),
    preloadedEndpoints !== undefined
      ? Promise.resolve(preloadedEndpoints)
      : get('/endpoints', signal).catch(() => null),
  ]);
  // /matrix/rows/{id} is a RowDetail whose ``cells`` are the device's cells.
  const cells = Array.isArray(row) ? row : (row && Array.isArray(row.cells) ? row.cells : []);
  return { records, cells, endpoints: _endpointList(endpoints) };
}

export {
  _matrixDeviceRow,
  v3DeviceModel,
  observedByReadersCard,
  v3DeviceEstimateCard,
  v3HistoryCard,
  endpointScopeCard,
  confirmEndpointScope,
  rejectEndpointScope,
  fetchDeviceV3,
  renderDevices,
  deviceSummary,
  deviceToolbar,
  paintDeviceGrid,
  deviceCard,
  renderDevice,
  deviceHero,
  deviceHistoryCard,
  sparkline,
  deviceEvidenceCard,
  deviceSourceCard,
  deviceTierCard,
  deviceModelCard,
  deviceTopologyCard,
  deviceConfigurationCard,
  shorten,
  copyExport,
  downloadExport,
  exportCoverageNote,
  numericFreshness,
  _trimStop,
  residualDecompositionCard,
  mappingMatrixCard,
  groupRangesCard,
  versionHistoryCard,
  suspectedChangesCard,
  eventEvidenceCard
};
