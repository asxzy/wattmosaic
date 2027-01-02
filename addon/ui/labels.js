/* ==========================================================================
   WattMosaic Engine panel — labels.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.

   Human labels and one device-estimate adapter shared by the Overview, the
   Devices list and the device detail.  The engine publishes ids, the Matrix
   payload carries the readable row/column labels and the endpoint list carries
   display names; this module is the single place that resolves one to the
   other.  It imports no view module, so it cannot create an import cycle.
   ========================================================================== */

import { percent, watts } from './core.js';

const _absent = (value) => value === null || value === undefined;

// A readable bounds sentence shared by the Devices card and the device detail
// so the two surfaces can never disagree.  A published scalar prints as watts;
// a missing upper/lower bound is named as unknown rather than joining a
// dangling dash to a unit ("0.00 W – —"); two absent bounds read as one em
// dash, never "0 W".
function boundsText(bounds) {
  const b = bounds && typeof bounds === 'object' ? bounds : {};
  const low = _absent(b.lower_w) ? null : b.lower_w;
  const high = _absent(b.upper_w) ? null : b.upper_w;
  if (low === null && high === null) {
    // A reader-ceiling basis with no numeric bound is not "unknown" data:
    // the engine knows only the reader's own ceiling limits the load.  Say
    // that plainly instead of a bare em dash.
    if (String(b.basis || '') === 'reader_ceiling') {
      return 'Not yet bounded — only the reader’s own ceiling limits it';
    }
    return '—';
  }
  if (low !== null && high === null) return `${watts(low)} – upper bound unknown`;
  if (low === null && high !== null) return `lower bound unknown – ${watts(high)}`;
  return `${watts(low)} – ${watts(high)}`;
}

function _treeNodes(nodes, out = []) {
  if (!Array.isArray(nodes)) return out;
  for (const node of nodes) {
    if (!node || typeof node !== 'object') continue;
    out.push(node);
    if (Array.isArray(node.children)) _treeNodes(node.children, out);
  }
  return out;
}

function _endpointList(endpoints) {
  if (Array.isArray(endpoints)) return endpoints;
  if (endpoints && Array.isArray(endpoints.endpoints)) return endpoints.endpoints;
  return [];
}

function _lookup(map, id) {
  if (_absent(id)) return null;
  const key = String(id);
  if (map instanceof Map) return map.get(key) || null;
  if (map && typeof map === 'object' && map[key] !== undefined && map[key] !== null) {
    return String(map[key]);
  }
  return null;
}

// device_id -> human label from the Matrix row tree (already human: "Plug",
// "Boiler Zone 1 heating", ...).  Endpoint display names fill in any subject
// the matrix has not labelled yet, and estimates/pseudo rows supplied in
// ``extra`` never override a published label.
function _map() { const m = new Map(); m.get = m.get.bind(m); return m; }

function deviceLabelMap(matrix, endpoints, extra = null) {
  const map = _map();
  if (matrix && Array.isArray(matrix.rows)) {
    for (const node of _treeNodes(matrix.rows)) {
      const kind = String(node.kind || '');
      if ((kind === 'device' || kind === 'component') && node.row_id && node.label) {
        const id = String(node.row_id);
        if (!map.has(id)) map.set(id, String(node.label));
      }
    }
  }
  for (const endpoint of _endpointList(endpoints)) {
    const subject = endpoint && (endpoint.scope_subject_id || endpoint.subject_id);
    if (subject && endpoint.display_name && !map.has(String(subject))) {
      map.set(String(subject), String(endpoint.display_name));
    }
  }
  if (extra && typeof extra === 'object' && !(extra instanceof Map)) {
    for (const [id, label] of Object.entries(extra)) {
      if (label && !map.has(String(id))) map.set(String(id), String(label));
    }
  }
  return map;
}

// reader_id -> human label.  A smart-plug endpoint's own display_name is the
// owner's chosen name and wins; otherwise the Matrix column tree leaf label
// (already human, e.g. "Refoss main panel L1"); then a circuit endpoint's
// display_name; then the raw reader id.
function readerLabelMap(matrix, endpoints, extra = null) {
  const map = _map();
  const endpointNames = new Map();
  for (const endpoint of _endpointList(endpoints)) {
    const id = endpoint && (endpoint.endpoint_id || endpoint.reader_id || endpoint.id);
    if (!id || !endpoint.display_name) continue;
    const kind = String(endpoint.kind || endpoint.endpoint_type || '');
    if (kind === 'smart_plug' || kind === 'plug') map.set(String(id), plugBaseName(endpoint.display_name));
    else endpointNames.set(String(id), String(endpoint.display_name));
  }
  if (matrix && Array.isArray(matrix.columns)) {
    for (const node of _treeNodes(matrix.columns)) {
      if (String(node.kind || '') === 'reader' && node.reader_id && node.label) {
        const id = String(node.reader_id);
        const label = String(node.label);
        if (!map.has(id)) {
          map.set(id, /^plug_/i.test(id) ? plugBaseName(label) : label);
        }
      }
    }
  }
  for (const [id, name] of endpointNames) {
    if (!map.has(id)) map.set(id, name);
  }
  if (extra && typeof extra === 'object' && !(extra instanceof Map)) {
    for (const [id, label] of Object.entries(extra)) {
      if (label && !map.has(String(id))) map.set(String(id), String(label));
    }
  }
  return map;
}

// reader_id -> declared endpoint scope ("circuit", "panel_feed",
// "single_subject", "unknown").  Only endpoints that declare a scope are
// recorded, so a legacy /endpoints payload (no scope) keeps every label
// eligible as before.  Dev.72 item 478: a panel feed leg or single-subject
// endpoint is never a load circuit label.
function readerScopeMap(endpoints) {
  const map = new Map();
  for (const endpoint of _endpointList(endpoints)) {
    if (!endpoint || typeof endpoint !== 'object') continue;
    const id = endpoint.endpoint_id || endpoint.reader_id || endpoint.id;
    const scope = endpoint.scope;
    if (!id || scope === undefined || scope === null || String(scope).trim() === '') continue;
    map.set(String(id), String(scope).trim().toLowerCase());
  }
  return map;
}

// A circuit (or legacy/unknown) scope may name a load circuit; a panel feed
// leg or a single-subject endpoint never may.
function readerScopeAllowed(scope) {
  const s = String(scope === undefined || scope === null ? '' : scope).trim().toLowerCase();
  return s !== 'panel_feed' && s !== 'single_subject';
}

function _scopeOf(maps, rid) {
  const r = maps || {};
  const scopes = r.scopes || r.reader_scopes || null;
  if (!scopes) return '';
  if (scopes instanceof Map) return scopes.get(String(rid)) || '';
  const hit = scopes[String(rid)];
  return hit === undefined || hit === null ? '' : String(hit);
}

// The declared non-lighting load-circuit label named by a row's observation
// evidence, preferring a circuit-scope (or legacy/unknown scope) endpoint and
// skipping panel_feed / single_subject endpoints.  Returns null when none
// qualifies so the caller uses the generic non-lighting-circuit sentence.
function evidenceReaderLabel(refs, maps) {
  const list = Array.isArray(refs) ? refs : [];
  const labels = [];
  for (const ref of list) {
    if (!ref || typeof ref !== 'object' || String(ref.kind || '') !== 'observation') continue;
    const rid = String(ref.id || ref.reader_id || ref.endpoint_id || '');
    if (!rid) continue;
    if (!readerScopeAllowed(_scopeOf(maps, rid))) continue;
    const text = displayLabel('reader', rid, maps || {}, {
      duplicates: (maps && (maps.counts || labelCounts(maps))) || {},
    });
    const safe = _declaredReaderLabelText(text);
    if (safe && safe !== rid) labels.push(safe);
  }
  return labels.find((l) => !/light|lamp|lighting/i.test(l)) || null;
}

// Same raw-id rejection as reasons.js `_implausibleCtReaderLabel`: a raw
// reader/endpoint token is never a declared label.
function _declaredReaderLabelText(value) {
  const text = typeof value === 'string' ? value.trim() : '';
  if (!text) return null;
  if (/^plug_/i.test(text) || /^refoss_/i.test(text) || /^[a-z0-9]+(_[a-z0-9]+)+$/i.test(text)) return null;
  return text;
}

// Collapse the engine's smart-plug matrix leaf label ("Plug 2b1a8126…")
// to the owner's plain name ("Plug") so the same duplicate-name rule as the
// Devices cards and Topology applies.  Other names pass through untouched.
function plugBaseName(label) {
  const text = String(label ?? '');
  return /^Plug\s+[0-9a-f]{8,}$/i.test(text) ? 'Plug' : text;
}

// Resolve one label from ``{ devices, readers }`` maps (Map or plain object).
// ``kind`` is 'device' or 'reader' (or 'endpoint').  Falls back to the id so a
// caller never renders "undefined".
//
// P1 options (additive, the three-argument form stays exactly the P0 contract):
//   * ``options.raw`` — the Raw IDs toggle: return the raw id.
//   * ``options.duplicates`` — ``true`` or the result of ``labelCounts(maps)``.
//     When the label is shared by more than one id of the same kind, append a
//     short id suffix in parentheses: "Plug (2b1a…)" / "Plug (plug_2b1a…)".
function displayLabel(kind, id, maps, options) {
  if (_absent(id)) return '';
  const key = String(id);
  const opts = options && typeof options === 'object' ? options : {};
  if (opts.raw) return key;
  const m = maps || {};
  const isReader = kind === 'reader' || kind === 'reader_id' || kind === 'endpoint' || kind === 'reader_residual';
  let map = null;
  if (m instanceof Map) map = m;
  else if (isReader) map = m.readers || m.reader || m.readerLabels || null;
  else map = m.devices || m.device || m.deviceLabels || null;
  const base = _lookup(map, key) || key;
  if (opts.duplicates && base !== key) {
    const counts = opts.duplicates === true ? labelCounts(m) : opts.duplicates;
    const bag = counts && (isReader ? counts.readers : counts.devices);
    const count = bag && typeof bag.get === 'function' ? (bag.get(base) || 0) : 0;
    if (count > 1) return `${base} (${shortId(key)})`;
  }
  return base;
}

// Map a v3 EstimateStatus (+ InferenceMethod) onto the legacy source
// vocabulary the panel's badges and summary counters already speak.
function _sourceForStatus(status, method) {
  const value = String(status || '').toLowerCase();
  if (value === 'measured') return 'direct_measured';
  if (value === 'estimated' || value === 'allocated') {
    const m = String(method || '').toLowerCase();
    if (m === 'model_prior') return 'model_estimated';
    if (m === 'declared') return 'configured_prior';
    return 'inferred';
  }
  return null;
}

// One adapter for both shapes the engine may answer with:
//   * v3 ``DeviceEstimate`` (subject_kind, subject_id, point_w, status, ...)
//   * legacy ``{device_id, name, latest_result: {...}, model}``
// Returns a stable shape every view reads, with the v3 fields verbatim and the
// legacy fields carried alongside under their old names.
function deviceEstimate(d, maps = null) {
  const raw = d || {};
  if (raw.adapted === true && raw.id !== undefined) return raw;

  const m = maps || {};
  const isLegacy = raw.latest_result !== undefined || raw.device_id !== undefined && raw.subject_id === undefined;
  const id = String(isLegacy
    ? (raw.device_id || raw.id || '')
    : (raw.subject_id || raw.id || raw.device_id || ''));
  const lookupName = displayLabel('device', id, m);
  const explicitName = raw.display_name || raw.label || raw.name || null;
  const name = String(explicitName || (lookupName && lookupName !== id ? lookupName : id) || '');

  if (!isLegacy) {
    const point = _absent(raw.point_w) ? null : raw.point_w;
    const numericPoint = point !== null && Number.isFinite(Number(point)) ? Number(point) : null;
    const identifiability = raw.identifiability || (numericPoint !== null ? 'identifiable' : 'unknown');
    const status = raw.status || (numericPoint !== null ? 'estimated' : 'unknown');
    const bounds = raw.bounds && typeof raw.bounds === 'object'
      ? {
          lower_w: _absent(raw.bounds.lower_w) ? null : raw.bounds.lower_w,
          upper_w: _absent(raw.bounds.upper_w) ? null : raw.bounds.upper_w,
          basis: raw.bounds.basis ?? null,
        }
      : null;
    const hasPower = numericPoint !== null
      && identifiability !== 'non_identifiable'
      && identifiability !== 'insufficient_evidence'
      && identifiability !== 'group_identifiable';
    // A v3 estimate carries no confidence_tier.  Never render it as "Unknown":
    // a directly measured, identifiable load is a measured reading; a solved
    // identifiable estimate is inferred; an absent/non-identifiable value has
    // no grade at all (null), so no tier badge is drawn.
    const confidenceTier = hasPower
      ? (String(status || '').toLowerCase() === 'measured'
        ? 'tier_3_measured'
        : (String(status || '').toLowerCase() === 'estimated' || String(status || '').toLowerCase() === 'allocated'
          ? 'tier_2_inferred' : null))
      : null;
    return {
      adapted: true,
      is_v3: true,
      has_estimate: raw.has_estimate !== false,
      id,
      name,
      display_name: raw.display_name ?? null,
      point_w: hasPower ? numericPoint : null,
      has_power: hasPower,
      status,
      identifiability,
      bounds,
      source_reader_ids: Array.isArray(raw.source_reader_ids) ? raw.source_reader_ids.slice() : [],
      updated_at: raw.updated_at || null,
      method: raw.method || null,
      allocation_rule: raw.allocation_rule || null,
      group_id: raw.group_id ?? null,
      level: raw.level ?? null,
      provisional: raw.provisional === true,
      confidence: raw.confidence || null,
      versions: raw.versions || null,
      model_version_id: raw.model_version_id || null,
      unavailable_reason: raw.unavailable_reason || null,
      // Dev.43: the engine flags every member row of a scene result (siblings
      // included) with a flat is_scene_estimate; carry it onto the card facts.
      is_scene_estimate: raw.is_scene_estimate === true
        || raw.unavailable_reason === 'multi_light_scene',
      mapped: raw.mapped === true,
      evidence_refs: Array.isArray(raw.evidence_refs) ? raw.evidence_refs.slice() : [],
      // Item 213: additive transition view for an identified OFF (null when
      // absent so ordinary estimates are unchanged in meaning).
      transition: raw.transition || null,
      transition_identifiable: raw.transition_identifiable === true,
      decrease_w: raw.decrease_w !== null && raw.decrease_w !== undefined
        && Number.isFinite(Number(raw.decrease_w)) ? Number(raw.decrease_w) : null,
      transition_method: raw.transition_method || null,
      transition_confidence: raw.transition_confidence && typeof raw.transition_confidence === 'object'
        ? { ...raw.transition_confidence } : null,
      // legacy-compatible vocabulary
      source: _sourceForStatus(status, raw.method),
      confidence_tier: confidenceTier,
      operating_stage: null,
      quality_status: null,
      power_w_is_placeholder: false,
      group_members: [],
      min_w: bounds ? bounds.lower_w : null,
      max_w: bounds ? bounds.upper_w : null,
      timestamp: raw.updated_at || null,
      double_pole: raw.double_pole === true,
      model: raw.model || null,
      kind: raw.kind || null,
    };
  }

  const result = raw.latest_result || null;
  const resultPower = result && result.power_w !== null && result.power_w !== undefined
    && Number.isFinite(Number(result.power_w)) ? Number(result.power_w) : null;
  const placeholder = Boolean(result) && (
    result.power_w_is_placeholder === true
    || (Array.isArray(result.group_members) && result.group_members.length > 0)
    || result.identifiable === false
  );
  const identifiability = (result && result.identifiability)
    || (placeholder ? 'non_identifiable' : (result ? 'identifiable' : 'unknown'));
  const point = placeholder ? null : resultPower;
  const hasPower = point !== null
    && identifiability !== 'non_identifiable'
    && identifiability !== 'insufficient_evidence'
    && !placeholder;
  const bounds = result && (result.min_w !== null && result.min_w !== undefined
    || result.max_w !== null && result.max_w !== undefined)
    ? { lower_w: result.min_w ?? null, upper_w: result.max_w ?? null, basis: null }
    : null;
  return {
    adapted: true,
    is_v3: false,
    has_estimate: Boolean(result),
    id,
    name,
    display_name: raw.name ?? null,
    point_w: hasPower ? point : null,
    has_power: hasPower,
    status: result ? (result.status || result.measurement_status || result.source || 'unknown') : 'unknown',
    identifiability,
    bounds,
    source_reader_ids: Array.isArray(result && result.supporting_ct_channels)
      ? result.supporting_ct_channels.slice() : [],
    updated_at: (result && result.timestamp) || raw.updated_at || null,
    method: (result && result.method) || null,
    allocation_rule: null,
    group_id: (result && result.group_id) || null,
    level: null,
    model_version_id: raw.model_version_id || null,
    unavailable_reason: null,
    is_scene_estimate: raw.is_scene_estimate === true
      || Boolean(result && result.is_scene_estimate === true),
    evidence_refs: [],
    provisional: Boolean(result && result.provisional),
    confidence: (result && result.confidence) ?? null,
    versions: null,
    source: (result && result.source) || null,
    confidence_tier: (result && result.confidence_tier) || raw.confidence_tier || null,
    operating_stage: (result && result.operating_stage) || null,
    quality_status: (result && result.quality_status) || null,
    power_w_is_placeholder: placeholder,
    group_members: Array.isArray(result && result.group_members) ? result.group_members.slice() : [],
    min_w: result ? result.min_w ?? null : null,
    max_w: result ? result.max_w ?? null : null,
    timestamp: (result && result.timestamp) || raw.updated_at || null,
    double_pole: raw.double_pole === true,
    model: raw.model || null,
    kind: null,
  };
}

// Parse ``stale_sources`` entries.  The engine publishes plain strings such as
// ``"plug_x: missing_sample (no sample in window)"``; an older shape repeated
// the reader prefix (``"plug_x: plug_x: missing_sample"``).  Returns a Map
// keyed by reader id with the human reason text; never invents one.
function parseStaleSources(list) {
  const out = new Map();
  (Array.isArray(list) ? list : []).forEach((entry) => {
    if (!entry) return;
    if (typeof entry === 'object') {
      const rid = String(entry.reader_id || '').trim();
      if (!rid) return;
      const code = String(entry.code || entry.reason_code || 'stale').trim();
      const detail = String(entry.detail || entry.reason || code).trim();
      out.set(rid, { reader_id: rid, code, detail, reason: detail.includes(code) ? detail : `${code} (${detail})` });
      return;
    }
    const text = String(entry).trim();
    if (!text) return;
    const idx = text.indexOf(':');
    const reader = (idx >= 0 ? text.slice(0, idx) : text).trim();
    if (!reader) return;
    let detail = idx >= 0 ? text.slice(idx + 1).trim() : 'stale';
    // Older payloads double-prefixed the reader id after the colon.
    const again = detail.indexOf(':');
    if (again >= 0 && detail.slice(0, again).trim() === reader) {
      detail = detail.slice(again + 1).trim();
    }
    const codeMatch = /^([a-z][a-z0-9_]*)\b/.exec(detail);
    const code = codeMatch ? codeMatch[1] : 'stale';
    out.set(reader, {
      reader_id: reader,
      code,
      detail,
      reason: detail || 'stale',
      plain: codeMatch && detail.includes('(')
        ? detail.slice(codeMatch[0].length).trim().replace(/^\((.*)\)$/, '$1')
        : detail,
    });
  });
  return out;
}


function _humanReaderFallback(id) {
  const raw = String(id === null || id === undefined ? '' : id);
  if (!raw) return '';
  if (/^plug_/i.test(raw)) return `Plug (${raw.slice(5, 9)}…)`;
  const parts = raw.replace(/^ct_/i, '').split('_').filter(Boolean);
  if (!parts.length) return raw;
  return parts.map((w, i) => (i === 0 ? w.charAt(0).toUpperCase() + w.slice(1) : (/^l[0-9]$/i.test(w) || /^ct[0-9]+$/i.test(w) ? w.toUpperCase() : w))).join(' ');
}

// dev.51: a stored estimate is only current while every reader it cites has a
// current reading.  Freshness is read from the payload's reader state
// (snapshot.reader_measurements / snapshot.stale_sources / matrix stale_sources),
// never from wall-clock age: a reader is fresh when it appears in
// reader_measurements with a non-null active_power_w and is not in stale_sources.
// Returns a Map reader_id -> {fresh:boolean, reason:string|null} when the
// payload carries reader state; null when it carries none (older payloads keep
// their shipped behaviour).
function readerFreshness(snapshot, extraStale = null) {
  if (!snapshot || typeof snapshot !== 'object') return null;
  const measured = Array.isArray(snapshot.reader_measurements) ? snapshot.reader_measurements : null;
  if (!measured) return null;
  const measuredById = new Map();
  for (const row of measured) {
    if (!row || typeof row !== 'object') continue;
    const rid = row.reader_id !== null && row.reader_id !== undefined ? String(row.reader_id) : '';
    if (!rid) continue;
    const power = row.active_power_w;
    const hasReading = power !== null && power !== undefined && Number.isFinite(Number(power));
    measuredById.set(rid, hasReading);
  }
  const staleMap = parseStaleSources([
    ...(snapshot && Array.isArray(snapshot.stale_sources) ? snapshot.stale_sources : []),
    ...(extraStale instanceof Map ? [] : (Array.isArray(extraStale) ? extraStale : [])),
  ]);
  if (extraStale instanceof Map) {
    for (const [rid, hit] of extraStale.entries()) {
      if (!staleMap.has(rid)) staleMap.set(rid, hit);
    }
  }
  return {
    measured: measuredById,
    stale: staleMap,
    isFresh(rid) {
      const id = rid === null || rid === undefined ? '' : String(rid);
      if (!id) return false;
      if (staleMap.has(id)) return false;
      return measuredById.get(id) === true;
    },
    reasonFor(rid) {
      const id = rid === null || rid === undefined ? '' : String(rid);
      if (!id) return null;
      if (staleMap.has(id)) {
        const hit = staleMap.get(id);
        return hit ? (hit.code || hit.reason || 'stale') : 'stale';
      }
      if (!measuredById.has(id)) return 'no_current_reading';
      if (measuredById.get(id) !== true) return 'no_current_reading';
      return null;
    },
  };
}

// dev.51: the readers cited by an estimate that have no current reading, plus
// the plain caveat sentence label helper.  Returns null when the payload has no
// reader state (degrade to no caveat) or when every cited reader is fresh.
// dev.51 item 5: the sentence for a reader whose Home Assistant entity is
// absent or unknown, or whose endpoint carries a sensor_missing/sensor_unknown
// quality reason.  Distinct from an ordinary stale sample or a missing sample.
const NOT_REPORTING_TEXT = 'Reader not reporting (entity unknown/absent in Home Assistant) — stored record, not current';

// dev.51: classify each cited reader from the payload only.  Returns null when
// the snapshot carries no reader state (older payloads keep their rendering).
// States: 'fresh' | 'stale' | 'not_reporting' | 'missing'.
function readerReporting(snapshot, extraStale = null, endpoints = null) {
  const freshness = readerFreshness(snapshot, extraStale);
  if (!freshness) return null;
  const entityById = new Map();
  for (const ep of _endpointList(endpoints)) {
    if (!ep || typeof ep !== 'object') continue;
    const eid = ep.endpoint_id || ep.id;
    if (eid && ep.entity_id) entityById.set(String(eid), String(ep.entity_id));
  }
  const stateOf = (rid) => {
    const id = rid === null || rid === undefined ? '' : String(rid);
    if (!id) return 'missing';
    if (freshness.stale.has(id)) {
      const hit = freshness.stale.get(id);
      const code = String((hit && hit.code) || 'stale');
      return (code === 'sensor_missing' || code === 'sensor_unknown' || code === 'sensor_unavailable')
        ? 'not_reporting' : 'stale';
    }
    if (freshness.measured.has(id)) {
      if (freshness.measured.get(id) === true) return 'fresh';
      // Present in the snapshot with a null reading: when the endpoint names an
      // HA entity, that entity is unknown/absent (no current reading), else the
      // reader simply has no current reading.
      return entityById.has(id) ? 'not_reporting' : 'missing';
    }
    return 'missing';
  };
  return {
    freshness,
    stateOf,
    lossFor(readerIds, labelFor = null) {
      const ids = (Array.isArray(readerIds) ? readerIds : [])
        .map((rid) => (rid === null || rid === undefined ? '' : String(rid)))
        .filter(Boolean);
      const lost = ids.filter((rid) => stateOf(rid) !== 'fresh');
      if (!lost.length) return null;
      const states = lost.map((rid) => stateOf(rid));
      const anyNotReporting = states.includes('not_reporting');
      const names = lost.map((rid) => {
        const plain = typeof labelFor === 'function' ? labelFor(rid) : null;
        return String(plain || rid);
      });
      const joined = names.length === 1
        ? names[0]
        : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
      const subject = names.length === 1 ? `its source reader ${joined}` : `its source readers ${joined}`;
      return {
        reader_ids: lost,
        reader_labels: names,
        states,
        not_reporting: anyNotReporting,
        reasons: lost.map((rid, i) => ({ reader_id: rid, state: states[i] })),
        message: anyNotReporting
          ? NOT_REPORTING_TEXT
          : `Stored estimate — ${subject} ${names.length === 1 ? 'has' : 'have'} no current reading, so this value is not live.`,
      };
    },
  };
}

function readerLossFor(freshness, readerIds, labelFor = null) {
  if (!freshness || typeof freshness.isFresh !== 'function') return null;
  const ids = (Array.isArray(readerIds) ? readerIds : [])
    .map((rid) => (rid === null || rid === undefined ? '' : String(rid)))
    .filter(Boolean);
  if (!ids.length) return null;
  const lost = ids.filter((rid) => !freshness.isFresh(rid));
  if (!lost.length) return null;
  const names = lost.map((rid) => {
    const plain = typeof labelFor === 'function' ? labelFor(rid) : null;
    return String(plain || rid);
  });
  const joined = names.length === 1
    ? names[0]
    : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  const subject = names.length === 1 ? `its source reader ${joined}` : `its source readers ${joined}`;
  return {
    reader_ids: lost,
    reader_labels: names,
    reasons: lost.map((rid) => ({ reader_id: rid, reason: freshness.reasonFor(rid) })),
    message: `Stored estimate — ${subject} ${names.length === 1 ? 'has' : 'have'} no current reading, so this value is not live.`,
  };
}

// dev.51: the reader-loss caveat sentence for a single reader id, or "".
function readerLossMessage(freshness, readerIds, labelFor = null) {
  const loss = readerLossFor(freshness, readerIds, labelFor);
  return loss ? loss.message : '';
}

// The first stale source matching any of the given reader ids (reader id or
// cell reader id).  Returns null when none match so fresh payloads stay as-is.
function staleForReaders(staleMap, readerIds) {
  if (!staleMap || typeof staleMap.get !== 'function') return null;
  for (const raw of Array.isArray(readerIds) ? readerIds : []) {
    const hit = staleMap.get(String(raw));
    if (hit) return hit;
  }
  return null;
}

// Summarise the Matrix cells that cover one load row, so the Devices list and
// the device detail explain the absence with the engine's own facts
// (identifiability, bounds, mapping status, readers) instead of "reason not
// reported".  A row with no cell reports cell_count 0.  Never invents a value.
function deviceCellFacts(cells, staleMap = null) {
  const list = Array.isArray(cells) ? cells.filter((c) => c && typeof c === 'object') : [];
  const facts = {
    cell_count: list.length,
    identifiability: null,
    status: null,
    bounds: null,
    group_id: null,
    mapping_status: null,
    reader_ids: [],
    updated_at: null,
    stale: false,
    stale_reason: null,
    stale_readers: [],
    cell_numeric: false,
  };
  if (!list.length) return facts;
  const identRank = {
    identifiable: 5,
    group_identifiable: 4,
    non_identifiable: 3,
    insufficient_evidence: 2,
    unknown: 1,
  };
  const statusRank = { measured: 4, estimated: 3, allocated: 3, provisional: 2, unknown: 1 };
  let bestIdent = null;
  let bestIdentRank = 0;
  let bestStatus = null;
  let bestStatusRank = 0;
  let lower = null;
  let upper = null;
  let basis = null;
  let hasBounds = false;
  let conflicted = false;
  for (const c of list) {
    const ident = String(c.identifiability || '').toLowerCase();
    if (identRank[ident] && identRank[ident] > bestIdentRank) {
      bestIdent = ident;
      bestIdentRank = identRank[ident];
    }
    const power = c.power && typeof c.power === 'object' ? c.power : {};
    const status = String(power.measurement_status || '').toLowerCase();
    if (statusRank[status] && statusRank[status] > bestStatusRank) {
      bestStatus = status;
      bestStatusRank = statusRank[status];
    }
    if (power.estimated_power_w !== null && power.estimated_power_w !== undefined
      && Number.isFinite(Number(power.estimated_power_w))) {
      facts.cell_numeric = true;
    } else if (['measured', 'estimated', 'allocated'].includes(status)) {
      facts.cell_numeric = true;
    }
    const b = power.bounds && typeof power.bounds === 'object' ? power.bounds : null;
    if (b) {
      hasBounds = true;
      const lo = b.lower_w;
      const hi = b.upper_w;
      if (lo !== null && lo !== undefined && Number.isFinite(Number(lo))) {
        const v = Number(lo);
        lower = lower === null ? v : Math.min(lower, v);
      }
      if (hi !== null && hi !== undefined && Number.isFinite(Number(hi))) {
        const v = Number(hi);
        upper = upper === null ? v : Math.max(upper, v);
      }
      if (!basis && b.basis) basis = String(b.basis);
    }
    if (!facts.group_id && c.group_id) facts.group_id = String(c.group_id);
    const mapping = c.mapping && typeof c.mapping === 'object' ? c.mapping : {};
    const mappingStatus = mapping.mapping_status ? String(mapping.mapping_status) : null;
    if (mappingStatus === 'conflicted') conflicted = true;
    else if (!facts.mapping_status && mappingStatus) facts.mapping_status = mappingStatus;
    if (c.reader_id && !facts.reader_ids.includes(String(c.reader_id))) {
      facts.reader_ids.push(String(c.reader_id));
    }
    const updated = (c.timestamps && c.timestamps.updated_at) || null;
    if (updated && (!facts.updated_at || String(updated) > facts.updated_at)) {
      facts.updated_at = String(updated);
    }
  }
  if (conflicted) facts.mapping_status = 'conflicted';
  facts.identifiability = bestIdent;
  facts.status = bestStatus;
  facts.bounds = hasBounds ? { lower_w: lower, upper_w: upper, basis } : null;
  const staleHit = staleForReaders(staleMap, facts.reader_ids);
  if (staleHit) {
    facts.stale = true;
    facts.stale_reason = staleHit.reason || staleHit.detail || 'stale';
    facts.stale_readers = facts.reader_ids.filter((rid) => staleMap.has(String(rid)));
  }
  return facts;
}

// Cells covering one device row from a v3 MatrixPayload.
function deviceCellsFor(matrix, deviceId) {
  if (!matrix || !Array.isArray(matrix.cells) || !deviceId) return [];
  return matrix.cells.filter((c) => c && typeof c === 'object'
    && String(c.row_kind || 'device') === 'device'
    && String(c.row_id || '') === String(deviceId));
}

// Item 190: device ids placed on the active topology tree (the same
// /topology/tree the Topology view draws).  Returns null when no tree was
// supplied or it carries no device nodes, so callers keep legacy behaviour.
function placedDeviceIds(tree) {
  if (!tree || typeof tree !== 'object') return null;
  const out = new Set();
  const walk = (nodes) => {
    (Array.isArray(nodes) ? nodes : []).forEach((node) => {
      if (!node || typeof node !== 'object') return;
      if (String(node.kind || '') === 'group'
        && String(node.id || '') === 'group:Unplaced devices:1') return;
      if (String(node.kind || '') === 'device') {
        const id = node.device_id || node.row_id || null;
        if (id) out.add(String(id));
      }
      if (Array.isArray(node.children)) walk(node.children);
    });
  };
  if (Array.isArray(tree.roots)) walk(tree.roots);
  if (!out.size && tree.flat && Array.isArray(tree.flat.devices)) {
    for (const item of tree.flat.devices) {
      const id = item && (item.device_id || item.row_id);
      if (id) out.add(String(id));
    }
  }
  return out;
}

// Dev.72 item 478: the first eligible (circuit / legacy / unknown scope)
// non-lighting label from [{ rid, label }], or null.
function _nonLightingScopeLabel(pairs, maps) {
  for (const pair of (Array.isArray(pairs) ? pairs : [])) {
    if (!pair || !pair.label) continue;
    if (!readerScopeAllowed(_scopeOf(maps, pair.rid))) continue;
    const label = _declaredReaderLabelText(pair.label);
    if (label && !/light|lamp|lighting/i.test(label)) return label;
  }
  return null;
}

// A neutralised entry for a device row that is not placed on the active
// topology: never confirmed / measured / estimated, with an explicit off_tree
// marker so cards and the device page can say so plainly.
function _offTreeEntry(entry, id, name, kind, reason = null, maps = null) {
  const raw = entry && typeof entry === 'object' ? entry : {};
  const unavailable = reason || raw.unavailable_reason || null;
  // Dev.65: keep the row's own evidence facts and declared reader label so an
  // implausible CT mapping stays explainable even when the row is off-tree.
  const evidenceRefs = Array.isArray(raw.evidence_refs) ? raw.evidence_refs.slice() : [];
  const isRawId = (text) => !text || /^plug_/i.test(text) || /^refoss_/i.test(text)
    || /^[a-z0-9]+(_[a-z0-9]+)+$/i.test(text);
  const evidenceLabels = [];
  const labelScopes = {};
  for (const ref of evidenceRefs) {
    if (!ref || typeof ref !== 'object') continue;
    if (String(ref.kind || '') !== 'observation') continue;
    const rid = ref.id || ref.reader_id || ref.endpoint_id;
    if (!rid) continue;
    const label = displayLabel('reader', String(rid), maps || {}, {});
    if (label && label !== String(rid) && !isRawId(label)) {
      evidenceLabels.push(label);
      const scope = _scopeOf(maps, rid);
      if (scope) labelScopes[label] = scope;
    }
  }
  const rawLabels = Array.isArray(raw.reader_labels) ? raw.reader_labels : [];
  const labels = [...new Set([
    ...evidenceLabels,
    ...rawLabels.map((l) => (typeof l === 'string' ? l.trim() : '')).filter((l) => l && !isRawId(l)),
  ])];
  // Dev.72 item 478: only a circuit-scope (or legacy/unknown) non-lighting
  // evidence label names the load circuit; a panel feed leg never does.
  const safeEvidence = evidenceReaderLabel(evidenceRefs, maps);
  const readerLabel = safeEvidence
    || rawLabels.map((l) => _declaredReaderLabelText(l)).find((l) => l
      && !/light|lamp|lighting/i.test(l)
      && readerScopeAllowed(labelScopes[l] || ''))
    || null;
  const base = deviceEstimate({
    subject_id: String(id),
    label: String(name || id),
    status: 'unknown',
    identifiability: 'insufficient_evidence',
    point_w: null,
    bounds: null,
    source_reader_ids: [],
    unavailable_reason: unavailable,
  });
  return {
    ...base,
    name: String(name || id),
    has_estimate: false,
    has_power: false,
    point_w: null,
    bounds: null,
    status: 'unknown',
    identifiability: 'insufficient_evidence',
    mapping_status: 'unknown',
    cell_status: 'unknown',
    cell_count: 0,
    group_id: null,
    source_reader_ids: [],
    reader_labels: labels,
    reader_label: readerLabel,
    reader_label_scopes: labelScopes,
    evidence_refs: evidenceRefs,
    model_version_id: raw.model_version_id || null,
    is_scene_estimate: raw.is_scene_estimate === true,
    updated_at: null,
    timestamp: null,
    off_tree: true,
    unavailable_reason: unavailable,
    known_unplaced: unavailable === 'unplaced_no_mapping_edge',
    mapped: false,
    kind: kind || 'device',
  };
}

// Build one entry per load in the active topology: every device row of the
// Matrix payload, plus any estimate whose subject has no matrix row yet.  A
// matrix row with no published estimate is an honest unknown entry (no point
// value), not a missing device; when the matrix carries cells for that row its
// identifiability, bounds, readers and mapping status are attached so the
// absence is explained.  Duplicate display names get a short id suffix.
// Without a matrix payload the devices list is the topology as far as the
// panel knows.  An optional fourth argument is the placed-device set from
// /topology/tree: off-tree rows are neutralised (item 190).
function deviceEntries(devices, matrix, endpoints, placed = null, staleArg = null, snapshotArg = null) {
  const staleMap = staleArg instanceof Map
    ? staleArg
    : parseStaleSources([
        ...(matrix && Array.isArray(matrix.stale_sources) ? matrix.stale_sources : []),
      ]);
  const freshness = readerFreshness(snapshotArg, staleMap);
  const placedSet = placed && typeof placed.has === 'function' ? placed : null;
  const offTree = (id) => Boolean(placedSet && placedSet.size && !placedSet.has(String(id)));
  // Dev.41 item 4: when a placed set is supplied, a device on it is assigned
  // to a circuit even if it has no matrix cell yet.  Without one the panel
  // cannot tell, so mapped stays false and the older wording stands.
  const isMapped = (id) => Boolean(placedSet && placedSet.has(String(id)));
  const list = Array.isArray(devices) ? devices : [];
  const maps = {
    devices: deviceLabelMap(matrix, endpoints),
    readers: readerLabelMap(matrix, endpoints),
    scopes: readerScopeMap(endpoints),
  };
  const counts = labelCounts(maps);
  const nameFor = (id, fallback) => {
    const mapped = typeof maps.devices.get === 'function' ? maps.devices.get(String(id)) : null;
    if (mapped) return displayLabel('device', id, maps, { duplicates: counts });
    return String(fallback || id);
  };
  const readerLabelFor = (rid) => {
    const text = displayLabel('reader', rid, maps, { duplicates: counts });
    return text && text !== String(rid) ? text : _humanReaderFallback(rid);
  };
  const reporting = readerReporting(snapshotArg, staleMap, endpoints);
  // dev.52 item 4: the "Stored estimate" / "not live" caveat only describes
  // a numeric estimate.  A row with no numeric value (unknown /
  // not_yet_estimated) says it has no current reading instead.
  const lossFields = (readerIds, numeric = true) => {
    const loss = reporting ? reporting.lossFor(readerIds, readerLabelFor)
      : readerLossFor(freshness, readerIds, readerLabelFor);
    let message = loss ? loss.message : null;
    if (loss && !numeric && !loss.not_reporting) {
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
    return {
      reader_loss: Boolean(loss),
      reader_loss_message: message,
      reader_loss_readers: loss ? loss.reader_ids : [],
      reader_not_reporting: Boolean(loss && loss.not_reporting),
    };
  };
  const estimatesById = new Map();
  for (const item of list) {
    if (!item || typeof item !== 'object') continue;
    const adapted = deviceEstimate(item, maps);
    if (adapted.id && !estimatesById.has(adapted.id)) estimatesById.set(adapted.id, adapted);
  }
  const matrixRows = new Map();
  if (matrix && Array.isArray(matrix.rows)) {
    for (const node of _treeNodes(matrix.rows)) {
      if (String(node.kind || '') === 'device' && node.row_id) {
        const id = String(node.row_id);
        if (!matrixRows.has(id)) matrixRows.set(id, node);
      }
    }
  }
  if (!matrixRows.size) {
    return [...estimatesById.values()].map((estimate) => {
      const mapped = typeof maps.devices.get === 'function' ? maps.devices.get(estimate.id) : null;
      const shaped = mapped ? { ...estimate, name: nameFor(estimate.id, estimate.name) } : estimate;
      const staleHit = staleForReaders(staleMap, estimate.source_reader_ids);
      const implausibleEstimate = String(shaped.unavailable_reason || '') === 'implausible_ct_mapping';
      const withStale = {
        ...shaped,
        stale: Boolean(staleHit),
        stale_reason: staleHit ? (staleHit.reason || staleHit.detail || 'stale') : null,
        stale_readers: staleHit
          ? (estimate.source_reader_ids || []).filter((rid) => staleMap.has(String(rid))) : [],
        ...lossFields(estimate.source_reader_ids, estimate.has_power === true),
        ...(implausibleEstimate
          ? { reader_label: evidenceReaderLabel(shaped.evidence_refs, maps) }
          : {}),
      };
      return offTree(estimate.id)
        ? _offTreeEntry(withStale, estimate.id, withStale.name, withStale.kind, null, maps)
        : { ...withStale, mapped: isMapped(estimate.id) };
    });
  }
  const entries = [];
  const seen = new Set();
  for (const [id, row] of matrixRows) {
    const estimate = estimatesById.get(id);
    const cells = deviceCellsFor(matrix, id);
    const facts = deviceCellFacts(cells, staleMap);
    const label = nameFor(id, row.label || id);
    if (offTree(id)) {
      entries.push(_offTreeEntry(estimate || null, id, label, String(row.kind || 'device'), null, maps));
      seen.add(id);
      continue;
    }
    const readerLabels = facts.reader_ids.map((rid) =>
      displayLabel('reader', rid, maps, { duplicates: counts }));
    const scopeByLabelFor = (rids, labels) => {
      const out = {};
      rids.forEach((rid, i) => {
        const lbl = labels[i];
        const scope = _scopeOf(maps, rid);
        if (lbl && scope) out[lbl] = scope;
      });
      return out;
    };
    if (estimate) {
      const readers = Array.isArray(estimate.source_reader_ids) && estimate.source_reader_ids.length
        ? estimate.source_reader_ids
        : facts.reader_ids;
      const entryReaders = Array.isArray(estimate.source_reader_ids) && estimate.source_reader_ids.length
        ? estimate.source_reader_ids
        : facts.reader_ids;
      const entryStale = staleForReaders(staleMap, [...entryReaders, ...facts.reader_ids]);
      entries.push({
        ...estimate,
        name: String(label),
        stale: Boolean(entryStale),
        stale_reason: entryStale ? (entryStale.reason || entryStale.detail || 'stale') : null,
        stale_readers: entryStale
          ? [...new Set([...entryReaders, ...facts.reader_ids].filter((rid) => staleMap.has(String(rid))))]
          : [],
        cell_numeric: facts.cell_numeric,
        cell_count: facts.cell_count,
        cell_status: facts.status,
        mapping_status: facts.mapping_status,
        bounds: estimate.bounds || facts.bounds || null,
        group_id: estimate.group_id || facts.group_id || null,
        source_reader_ids: readers,
        // dev.49: label the entry's own readers (the estimate's
        // source_reader_ids when it has any, including a load with no matrix
        // cell yet), not only the matrix cell readers.
        reader_labels: readers.map((rid) =>
          displayLabel('reader', rid, maps, { duplicates: counts })),
        reader_label: String(estimate.unavailable_reason || '') === 'implausible_ct_mapping'
          ? (evidenceReaderLabel(estimate.evidence_refs, maps)
            || _nonLightingScopeLabel(
              readers.map((rid) => ({ rid, label: displayLabel('reader', rid, maps, { duplicates: counts }) })),
              maps,
            ))
          : null,
        reader_label_scopes: scopeByLabelFor(readers, readers.map((rid) =>
          displayLabel('reader', rid, maps, { duplicates: counts }))),
        updated_at: estimate.updated_at || facts.updated_at || null,
        timestamp: estimate.updated_at || facts.updated_at || null,
        identifiability: estimate.identifiability && estimate.identifiability !== 'unknown'
          ? estimate.identifiability
          : (facts.identifiability || estimate.identifiability),
        mapped: isMapped(id),
        ...lossFields(readers, estimate.has_power === true),
      });
    } else {
      const adapted = deviceEstimate({
        subject_id: id,
        label,
        status: 'unknown',
        identifiability: facts.identifiability || 'unknown',
        point_w: null,
        bounds: facts.bounds,
        source_reader_ids: facts.reader_ids,
        updated_at: facts.updated_at,
        method: facts.cell_count ? 'matrix_cell' : 'none',
        has_estimate: false,
        kind: String(row.kind || 'device'),
        group_id: facts.group_id,
      }, maps);
      const adaptedStale = staleForReaders(staleMap, facts.reader_ids);
      entries.push({
        ...adapted,
        name: String(label),
        has_estimate: false,
        stale: Boolean(adaptedStale),
        stale_reason: adaptedStale ? (adaptedStale.reason || adaptedStale.detail || 'stale') : null,
        stale_readers: facts.stale_readers,
        cell_numeric: facts.cell_numeric,
        cell_count: facts.cell_count,
        cell_status: facts.status,
        mapping_status: facts.mapping_status,
        bounds: facts.bounds,
        identifiability: facts.identifiability || 'unknown',
        group_id: facts.group_id,
        source_reader_ids: facts.reader_ids,
        reader_labels: readerLabels,
        reader_label: null,
        reader_label_scopes: scopeByLabelFor(facts.reader_ids, readerLabels),
        updated_at: facts.updated_at || null,
        timestamp: facts.updated_at || null,
        mapped: isMapped(id),
        ...lossFields(facts.reader_ids, false),
      });
    }
    seen.add(id);
  }
  for (const [id, estimate] of estimatesById) {
    if (!seen.has(id)) {
      const mapped = typeof maps.devices.get === 'function' ? maps.devices.get(id) : null;
      const shaped = mapped ? { ...estimate, name: nameFor(id, estimate.name) } : estimate;
      const loss = lossFields(estimate.source_reader_ids, estimate.has_power === true);
      entries.push(offTree(id)
        ? _offTreeEntry(shaped, id, shaped.name, shaped.kind, null, maps)
        : { ...shaped, mapped: isMapped(id), ...loss });
    }
  }
  return entries;
}

// dev.72 item 479: one shared predicate and wording for a stored estimate
// whose freshness has decayed below the same 0.5 threshold the cell drill
// already uses.  A numeric power is required (zero / null is not a displayed
// stored watt), freshness must be a finite published number (never invented
// from wall-clock age), and an off-tree row is neutralised separately.
const STALE_FRESHNESS_THRESHOLD = 0.5;

function _storedFreshness(obj) {
  if (!obj || typeof obj !== 'object') return null;
  const conf = obj.confidence;
  if (!conf || typeof conf !== 'object') return null;
  const f = conf.freshness;
  return typeof f === 'number' && Number.isFinite(f) ? f : null;
}

function _storedNumericPower(obj) {
  if (!obj || typeof obj !== 'object') return null;
  let raw;
  if (obj.point_w !== null && obj.point_w !== undefined && obj.point_w !== '') {
    raw = obj.point_w;
  } else if (obj.power && typeof obj.power === 'object'
    && obj.power.estimated_power_w !== null && obj.power.estimated_power_w !== undefined
    && obj.power.estimated_power_w !== '') {
    raw = obj.power.estimated_power_w;
  } else {
    return null;
  }
  if (typeof raw !== 'number' || !Number.isFinite(raw) || raw === 0) return null;
  return raw;
}

function isStaleStoredEstimate(obj) {
  if (!obj || typeof obj !== 'object' || obj.off_tree === true) return false;
  if (_storedNumericPower(obj) === null) return false;
  const f = _storedFreshness(obj);
  return f !== null && f < STALE_FRESHNESS_THRESHOLD;
}

function storedEstimateCaveat(obj) {
  if (!isStaleStoredEstimate(obj)) return null;
  return `Stored estimate — freshness ${percent(_storedFreshness(obj), 0)} (not a live reading).`;
}

function storedEstimateCellTooltip(obj) {
  if (!isStaleStoredEstimate(obj)) return null;
  return `Freshness ${percent(_storedFreshness(obj), 0)} — stored estimate, not a live reading`;
}

// One summary caveat for a list of estimates / matrix cells.  The lowest
// freshness among the stale rows is named (0% on the live dev.71 payload).
function storedEstimateListCaveat(items) {
  const list = Array.isArray(items) ? items : (items && typeof items === 'object' ? [items] : []);
  let lowest = null;
  for (const item of list) {
    if (!isStaleStoredEstimate(item)) continue;
    const f = _storedFreshness(item);
    if (f !== null && (lowest === null || f < lowest)) lowest = f;
  }
  if (lowest === null) return null;
  return `Includes stored estimate(s) not fresh (${percent(lowest, 0)} freshness) — not a live reading.`;
}

export {
  deviceLabelMap,
  readerLabelMap,
  readerScopeMap,
  readerScopeAllowed,
  evidenceReaderLabel,
  displayLabel,
  deviceEstimate,
  deviceEntries,
  deviceCellFacts,
  deviceCellsFor,
  placedDeviceIds,
  parseStaleSources,
  staleForReaders,
  readerFreshness,
  readerLossFor,
  readerLossMessage,
  readerReporting,
  NOT_REPORTING_TEXT,
  STALE_FRESHNESS_THRESHOLD,
  isStaleStoredEstimate,
  storedEstimateCaveat,
  storedEstimateCellTooltip,
  storedEstimateListCaveat,
};


// --- P1 additions (kept below the P0 exports so the P0 code above stays as shipped) ---

function _countValues(map) {
  const counts = new Map();
  const values = map instanceof Map ? map.values() : Object.values(map || {});
  for (const label of values) {
    if (!label) continue;
    const key = String(label);
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return counts;
}

// Count how many ids of each kind share a display label, so a caller can
// disambiguate duplicates ("Plug" ×3) per kind with a short id suffix.
function labelCounts(maps) {
  const m = maps || {};
  return { devices: _countValues(m.devices), readers: _countValues(m.readers) };
}

// "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf" -> "2b1a…" (strip the plug_
// prefix: the human short code is the same as the prompt's device code, never
// "Plug (plug_2b1a…)").
// "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf" -> "2b1a…"
// "dev_auto_soffit_south" -> "south…" (whole readable tail segment, not a
// truncated prefix), "dev_auto_unknown_model_40a6a7" -> "40a6a7…".
function shortId(id) {
  const raw = String(id || '');
  if (!raw) return '';
  if (raw.startsWith('plug_')) {
    const body = raw.slice('plug_'.length);
    return `${body.slice(0, 4)}…`;
  }
  if (raw.startsWith('dev_auto_')) {
    // Auto-created device ids carry no readable distinguishing name: the
    // engine minted them from an HA entity object_id.  Never print a hex or
    // id-tail fragment to tell two same-named loads apart; say plainly what
    // each is.  An "unknown_model" entity is an unnamed auto-added switch;
    // any other dev_auto_ load came from a named entity.
    return raw.startsWith('dev_auto_unknown_model_') ? 'auto-added load' : 'named load';
  }
  const tail = raw.includes('_') ? raw.slice(raw.lastIndexOf('_') + 1) : raw;
  return `${tail.slice(0, 4)}…`;
}

// Both maps plus their per-kind duplicate counts in one call.
function buildLabelMaps(matrix, endpoints) {
  const devices = deviceLabelMap(matrix, endpoints);
  const readers = readerLabelMap(matrix, endpoints);
  return {
    devices,
    readers,
    scopes: readerScopeMap(endpoints),
    counts: labelCounts({ devices, readers }),
  };
}

// Plain words for a Matrix column annotation.  The engine publishes enum-like
// ids (SAME_CONDUCTOR, PAIRED_LEG, ...) that belong in data-kind and the Raw
// IDs tooltip, never as the chip's visible text.  A descriptive label supplied
// by the engine passes through unchanged; an empty kind reads "Shared reading".
function annotationLabel(kind, label = '') {
  const rawKind = String(kind || '').trim();
  const given = String(label || '').trim();
  if (given && given.toLowerCase() !== rawKind.toLowerCase() && !/^[A-Z0-9_]+$/.test(given)) {
    return given;
  }
  const words = rawKind.replace(/[_-]+/g, ' ').replace(/\s+/g, ' ').trim();
  if (!words) return 'Shared reading';
  const known = {
    'same conductor': 'Same wire',
    'paired leg': 'Paired leg',
  };
  const key = words.toLowerCase();
  if (known[key]) return known[key];
  return words.replace(/\b\w/g, (c) => c.toUpperCase());
}

// Distinct Home Assistant names that differ only by letter case ("cybertruck"
// vs "Cybertruck", "Plug" vs "plug").  The panel never renames the owner's
// entities; it surfaces a note instead.  Returns {devices: [], readers: []}
// with {key, labels} per colliding case-folded name.
function caseOnlyDuplicates(maps) {
  const m = maps || {};
  const scan = (map) => {
    const exact = new Set();
    const byFold = new Map();
    const values = map instanceof Map ? map.values() : Object.values(map || {});
    for (const value of values) {
      if (!value) continue;
      const label = String(value);
      exact.add(label);
      const fold = label.toLowerCase();
      if (!byFold.has(fold)) byFold.set(fold, new Set());
      byFold.get(fold).add(label);
    }
    const out = [];
    for (const [key, labels] of byFold) {
      if (labels.size > 1 && [...labels].every((l) => exact.has(l))) {
        out.push({ key, labels: [...labels].sort() });
      }
    }
    return out.sort((a, b) => a.key.localeCompare(b.key));
  };
  return { devices: scan(m.devices), readers: scan(m.readers) };
}

// The note shown when two Home Assistant entries differ only by letter case.
const CASE_ONLY_NOTE = 'Two Home Assistant entries differ only by letter case';

// One subject's Home Assistant entity id from /endpoints, so a card can tell
// two look-alike names apart by their entity ("sensor.tesla_charger_power").
function endpointEntityIds(endpoints) {
  const map = new Map();
  for (const ep of _endpointList(endpoints)) {
    if (!ep || typeof ep !== 'object') continue;
    const subject = ep.scope_subject_id || ep.subject_id;
    const entity = ep.entity_id;
    if (!subject || !entity) continue;
    const id = String(subject);
    const list = map.get(id) || [];
    if (!list.includes(String(entity))) list.push(String(entity));
    map.set(id, list);
  }
  return map;
}

// Look-alike names across one label map: names that differ only by letter
// case, only by spacing, or where the shorter is a whole-word prefix of the
// longer with a short remainder ("Cybertruck" / "CyberTruck Beast").  Returns
// {devices: [], readers: []} with {names, kind} per pair; order-independent.
function lookAlikeDuplicates(maps) {
  const m = maps || {};
  const scan = (map) => {
    const values = map instanceof Map ? [...map.values()] : Object.values(map || {});
    const names = [...new Set(values.filter(Boolean).map(String))];
    const norm = (s) => s.toLowerCase().replace(/\s+/g, '');
    const pairs = [];
    for (let i = 0; i < names.length; i += 1) {
      for (let j = i + 1; j < names.length; j += 1) {
        const a = names[i];
        const b = names[j];
        if (a === b) continue;
        const na = norm(a);
        const nb = norm(b);
        if (!na || !nb) continue;
        let kind = null;
        if (a.toLowerCase() === b.toLowerCase()) kind = 'case';
        else if (na === nb) kind = 'spacing';
        else {
          const [short, long] = na.length <= nb.length ? [a, b] : [b, a];
          const ns = norm(short);
          const nl = norm(long);
          if (nl.startsWith(ns) && ns.length >= 2) {
            const tokens = long.trim().split(/\s+/);
            if (tokens.length > 1) {
              const remainder = tokens[tokens.length - 1].toLowerCase();
              const prefixTokens = norm(tokens.slice(0, -1).join(' '));
              if (prefixTokens === ns && remainder.length <= 12 && /^[a-z0-9]+$/.test(remainder)) {
                kind = 'prefix-word';
              }
            }
          }
        }
        if (kind) pairs.push({ names: [a, b].sort((x, y) => x.toLowerCase().localeCompare(y.toLowerCase())), kind });
      }
    }
    return pairs.sort((p, q) => p.names.join('|').toLowerCase().localeCompare(q.names.join('|').toLowerCase()));
  };
  return { devices: scan(m.devices), readers: scan(m.readers) };
}

export {
  labelCounts,
  shortId,
  buildLabelMaps,
  plugBaseName,
  boundsText,
  annotationLabel,
  caseOnlyDuplicates,
  CASE_ONLY_NOTE,
  lookAlikeDuplicates,
  endpointEntityIds,
};
