/* ==========================================================================
   WattMosaic Engine panel — reasons.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.

   Plain-language explanations for two questions the panel must answer without
   pretending to know more than the engine reported:

   * ``statusBanner(health, status, snapshot, quality, diagnostics)`` — one
     sentence about what the engine is doing and up to three next links.
     Every branch is driven by a reported fact; when a payload is missing or
     partial the banner stays silent rather than guessing "not configured".
   * ``absentReason(kind, context)`` — a short reason string to place beside
     an em dash / unknown / unavailable value.  Never invents a cause: when
     the engine is silent it returns the documented fallback.
   ========================================================================== */

import { el, haConnected } from './core.js';

const _obj = (value) => (value && typeof value === 'object' ? value : null);
const _isNum = (value) => typeof value === 'number' && Number.isFinite(value);

//: Returned whenever the engine publishes no reason for an absent value.
const ABSENT_FALLBACK = 'reason not reported';

//: Plain wording for a measured, identified OFF transition (item 213).  The
//: engine reports the level as unknown (never 0 W, never negative) and the
//: event delta as a positive decrease magnitude; the panel formats the
//: magnitude itself and never prints a negative level.
const OFF_TRANSITION_REASON = 'off_transition_identified';

function _decreaseText(context) {
  const ctx = _obj(context) || {};
  const raw = ctx.decrease_w;
  if (!_isNum(raw) || raw <= 0) return null;
  const digits = raw >= 100 ? 0 : (raw >= 10 ? 1 : 2);
  return `${raw.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })} W`;
}

// One shared plain sentence for an identified OFF transition: names the
// transition and its measured decrease, then says plainly that the remaining
// level is unknown (not 0 W, not negative).
function identifiedOffReason(context) {
  const ctx = _obj(context) || {};
  const drop = _decreaseText(ctx);
  return drop
    ? `identified OFF — the load switched off, a ${drop} decrease was measured; the remaining power level is unknown`
    : 'identified OFF — the load switched off; the remaining power level is unknown';
}

//: The next links the banner may offer, in priority order, capped at three.
const LINKS = {
  topology: { href: '#/topology', text: 'Topology' },
  devices: { href: '#/devices', text: 'Devices' },
  quality: { href: '#/quality', text: 'Data quality' },
  diagnostics: { href: '#/diagnostics', text: 'Diagnostics' },
  debug: { href: '#/debug', text: 'Debug trace' },
};

const _links = (...keys) => keys.filter((key) => LINKS[key]).slice(0, 3).map((key) => ({ ...LINKS[key] }));

// Counts of endpoints in lifecycle/scope terms, tolerant of either shape
// (``/endpoints`` returns ``{endpoints: [...]}``; a list is accepted too).
function _endpoints(raw) {
  if (Array.isArray(raw)) return raw;
  const wrapped = _obj(raw);
  if (wrapped && Array.isArray(wrapped.endpoints)) return wrapped.endpoints;
  return [];
}

// Field getters that read the live shapes and their additive aliases, so a
// real payload and a hand-built test fixture both resolve.
const _topology = (health) => _obj(_obj(_obj(health)?.details)?.topology);
const _learning = (health, status) =>
  _obj(_obj(_obj(health)?.details)?.learning_status) ||
  _obj(_obj(status)?.learning) ||
  null;

// Durable persisted learning-observation evidence, additive on the learning
// status (``persisted``).  Health is authoritative; the nested backend status
// and the /status learning block are fallbacks for partial payloads.
function persistedLearning(health, status) {
  const h = _obj(health);
  const st = _obj(status);
  const candidates = [
    _obj(_obj(_obj(h)?.details)?.learning_status)?.persisted,
    _obj(_obj(_obj(_obj(st)?.inference)?.backend_status)?.learning_status)?.persisted,
    _obj(_obj(st)?.learning)?.persisted,
  ];
  for (const candidate of candidates) {
    const p = _obj(candidate);
    if (p) return p;
  }
  return null;
}

const _persistedCount = (p, key) => {
  const n = Number(_obj(p)?.[key]);
  return Number.isFinite(n) && n >= 0 ? n : 0;
};

const _learningModelCount = (learning) => {
  const l = _obj(learning);
  if (!l) return null;
  const direct = l.active_model_count;
  if (typeof direct === 'number' && Number.isFinite(direct)) return direct;
  const worker = _obj(l.worker);
  const fromWorker = worker && worker.active_models;
  if (typeof fromWorker === 'number' && Number.isFinite(fromWorker)) return fromWorker;
  return null;
};

// The honest effective state of a learning status block.  The engine reports
// ``blocked`` only when learning truly cannot train: almost every sample is
// rejected AND there are no trainable confirmed observations and no active
// model in service.  A payload from an older engine can still say ``blocked``
// while trainable confirmed observations or an active model are reported; in
// that case learning is in fact working, so it is treated as ``learning``
// (never showing "Blocked" beside "21 confirmed, 21 trainable").
function effectiveLearningState(learning) {
  const l = _obj(learning);
  if (!l) return null;
  const raw = String(l.effective_state || '').trim().toLowerCase();
  if (!raw) return null;
  if (raw !== 'blocked') return raw;
  const p = _obj(l.persisted);
  if (p && p.available !== false) {
    const rawTrainable = p.trainable_confirmed !== undefined
      ? p.trainable_confirmed : p.confirmed;
    const trainable = Number(rawTrainable);
    if (Number.isFinite(trainable) && trainable > 0) return 'learning';
  }
  const activeModels = _learningModelCount(l);
  if (activeModels !== null && activeModels > 0) return 'learning';
  return 'blocked';
}

// True only when the persisted block is available AND reports at least one
// observation.  A missing/unavailable block is not zero and never claims so.
function persistedObservationCount(p) {
  const block = _obj(p);
  if (!block || block.available !== true) return null;
  const total = Number(block.total);
  if (!Number.isFinite(total) || total <= 0) return 0;
  return total;
}

// Plain-words labels for the learning observation rejection codes.  One shared
// map so the banner, the Overview first-run notice and the Help glossary say
// the same thing; an unknown code is humanised rather than printed raw.
const REJECTION_REASON_LABELS = {
  not_independent: 'another load changed at the same time',
  model_inconsistent: 'the change did not match the learned model',
  no_model: 'no learned model yet',
  insufficient_delta: 'the change was too small to tell apart from noise',
  ambiguous: 'more than one load could explain the change',
  provisional: 'the evidence was still provisional',
  duplicate: 'the same change was already counted',
  stale: 'the evidence was already out of date',
};

// Turn a raw rejection code into plain words.  Never returns a snake_case token:
// an unknown code is split into readable words.
function rejectionReasonLabel(code) {
  const raw = String(code ?? '').trim();
  if (!raw) return '';
  const key = raw.toLowerCase();
  if (REJECTION_REASON_LABELS[key]) return REJECTION_REASON_LABELS[key];
  const words = key.replace(/[_-]+/g, ' ').replace(/\s+/g, ' ').trim();
  return words || 'unclassified reason';
}

// "487 rejected, mostly because another load changed at the same time" — the
// count stays numeric, the reason is always plain words.
function rejectionTail(total, rejected, dominant) {
  const code = typeof dominant === 'string' ? dominant.trim() : '';
  const plain = rejectionReasonLabel(code);
  if (!plain) return '';
  const count = Number(total);
  const rej = Number(rejected);
  if (Number.isFinite(count) && count > 0 && Number.isFinite(rej) && rej > 0 && rej === count) {
    return `, mostly because ${plain}`;
  }
  return `, mostly because ${plain}`;
}

// The current-run sample count (reset on restart) from the learning status block.
// Returns null when no payload carries the counter, so a missing diagnostics
// bundle never fabricates "0 new this run".
function _currentRunSamples(...blocks) {
  for (const block of blocks) {
    const l = _obj(block);
    if (!l) continue;
    const raw = l.samples_seen;
    if (raw !== undefined && raw !== null && raw !== '' && _isNum(Number(raw)) && Number(raw) >= 0) {
      return Number(raw);
    }
  }
  return null;
}

// One plain sentence for persisted observations, or null when none exist.
// ``samplesSeen`` (optional) is the current-run counter from diagnostics; when
// present the sentence distinguishes the all-time stored total from what this
// run has seen so far.  Without it only the stored total is stated.
function persistedObservationSummary(p, samplesSeen = null) {
  const total = persistedObservationCount(p);
  if (!total) return null;
  const confirmed = _persistedCount(p, 'confirmed');
  const rejected = _persistedCount(p, 'rejected');
  const provisional = _persistedCount(p, 'provisional');
  const parts = [];
  if (confirmed > 0) parts.push(`${confirmed} confirmed`);
  if (rejected > 0) parts.push(`${rejected} rejected`);
  if (provisional > 0) parts.push(`${provisional} provisional`);
  const dominant = rejected > 0 && typeof p.dominant_rejection_reason === 'string'
    ? p.dominant_rejection_reason
    : null;
  const tail = rejectionTail(total, rejected, dominant);
  const body = parts.length ? ` (${parts.join(', ')}${tail})` : '';
  const current = samplesSeen !== null && samplesSeen !== undefined && _isNum(Number(samplesSeen))
    && Number(samplesSeen) >= 0 ? Number(samplesSeen) : null;
  const runTail = current !== null
    ? `; ${current} new this run so far.`
    : '.';
  return `Learning has ${total} reading${total === 1 ? '' : 's'} stored all-time${body}${runTail}`;
}

// haConnected(health, status, diagnostics) lives in core.js so the Overview
// tile, its 8 s poll and the status banner share one rule.

function _modelsUnavailable(health, diagnostics) {
  const diag = _obj(diagnostics);
  if (!diag) return false;
  const models = _obj(diag.models);
  if (!models) return false;
  return models.available === false;
}

function _qualityScore(status, quality) {
  const q = _obj(quality);
  if (q && q.overall_score !== null && q.overall_score !== undefined && q.overall_score !== ''
    && _isNum(Number(q.overall_score))) return Number(q.overall_score);
  const s = _obj(_obj(status)?.quality);
  if (s && s.overall_score !== null && s.overall_score !== undefined && s.overall_score !== ''
    && _isNum(Number(s.overall_score))) return Number(s.overall_score);
  return null;
}

// Statistics the banner may quote for the healthy message.  All are optional;
// an absent value is skipped rather than rendered as a zero.  The denominator
// is the topology's device count when the engine publishes one (dev.15: 38
// devices, while the snapshot carries an estimate row for only a few), so the
// banner never says "0 of 2 loads" beside "1 of 38 devices measured".  When
// the topology block has no device count the snapshot length is the fallback.
function _estimateCounts(snapshot, health = null) {
  const snap = _obj(snapshot);
  const topo = _topology(health);
  const topoDevices = topo && topo.devices !== undefined && topo.devices !== null
    && _isNum(Number(topo.devices)) && Number(topo.devices) > 0
    ? Number(topo.devices)
    : null;
  const noun = topoDevices !== null ? 'devices' : 'loads';
  if (!snap || !Array.isArray(snap.device_estimates)) {
    return { loads: topoDevices, estimated: topoDevices !== null ? 0 : null, noun };
  }
  const estimates = snap.device_estimates;
  const estimated = estimates.filter((d) => {
    const e = _obj(d);
    if (!e) return false;
    if (e.identifiability === 'non_identifiable' || e.identifiability === 'group_identifiable'
      || e.identifiability === 'insufficient_evidence') return false;
    if (String(e.status || '').toLowerCase() === 'unknown') return false;
    if (e.point_w === null || e.point_w === undefined || e.point_w === '') return false;
    return _isNum(Number(e.point_w));
  }).length;
  return { loads: topoDevices !== null ? topoDevices : estimates.length, estimated, noun };
}

function _lastUpdate(snapshot, health, status) {
  const snap = _obj(snapshot);
  const candidates = [
    snap && (snap.observed_at || snap.computed_at || snap.timestamp),
    _obj(health)?.ha_last_event_at,
    _obj(status)?.inference?.last_run_at,
  ];
  for (const value of candidates) {
    if (typeof value === 'string' && value) {
      const date = new Date(value);
      if (!Number.isNaN(date.getTime())) {
        const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
        if (seconds < 60) return `${seconds}s ago`;
        if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
        if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
        return `${Math.floor(seconds / 86400)}d ago`;
      }
    }
  }
  return null;
}

/**
 * Plain-language status for the top of a view.
 *
 * Returns ``{tone, headline, detail, links}``.  ``tone`` is one of
 * ``ok|info|warn|bad``; ``links`` has at most three ``{href, text}`` entries
 * and every href is an in-panel ``#/…`` route.  Unknown or partial inputs
 * yield the ``quiet`` tone (no banner) rather than a false "not configured".
 */
function statusBanner(health, status, snapshot, quality, diagnostics) {
  const h = _obj(health);
  const st = _obj(status);
  const diag = _obj(diagnostics);
  const topo = _topology(h);

  const snap = _obj(snapshot);
  const qual = _obj(quality);
  if (!h && !st && !snap && !qual && !diag) {
    return { tone: 'quiet', headline: '', detail: '', links: [] };
  }

  // 0. Home Assistant disconnected: plain words, an explicit check link and
  //    no guessing about samples.  ``health`` wins over a stale status truthy
  //    (dev.13 App).  This runs before every other learning branch because
  //    nothing can be ingested while Home Assistant is down.
  if (haConnected(h, st, diag) === false) {
    return {
      tone: 'warn',
      headline: 'Home Assistant is not connected.',
      detail: 'WattMosaic cannot see live readings until Home Assistant reconnects. Check the Home Assistant connection, then wait for readers to report.',
      links: [
        { href: '#/diagnostics', text: 'Check the Home Assistant connection' },
        ..._links('devices', 'quality'),
      ].slice(0, 3),
    };
  }

  // 1. Topology not configured: only when the engine actually says so.
  if (topo && topo.configured === false) {
    return {
      tone: 'warn',
      headline: 'No circuits are declared yet.',
      detail: 'Open the integration options to connect your CTs.',
      links: _links('topology', 'diagnostics'),
    };
  }

  // 2. Declared topology, discovery never run.
  const endpoints = _endpoints(diag && diag.endpoints);
  const discovery = _obj(diag && diag.discovery);
  const discovered = discovery && _isNum(Number(discovery.discovered))
    ? Number(discovery.discovered)
    : discovery && Array.isArray(discovery.confirmed)
      ? discovery.confirmed.length
      : null;
  const allCandidate = endpoints.length > 0 && endpoints.every((e) => {
    const ep = _obj(e);
    if (!ep) return true;
    const state = String(ep.state || ep.lifecycle || ep.status || ep.scope_status || '').toLowerCase();
    return state === 'candidate' || state === 'unconfirmed';
  });
  if (topo && topo.configured === true && ((discovered === 0 && !endpoints.length) || (discovered !== null && discovered === 0) || (discovery && _isNum(Number(discovery.count)) && Number(discovery.count) === 0) || allCandidate)) {
    return {
      tone: 'info',
      headline: 'Circuits are declared.',
      detail: 'Run Discover devices & topology on Topology to place loads (Preview first).',
      links: _links('topology', 'diagnostics'),
    };
  }

  // 3. No samples seen yet / learning has 0 samples.
  // "No samples" is only reported when the payload actually carries a sample
  // count.  A partial payload without the learning block stays quiet.
  const learning = _learning(h, st);
  const nestedLearning = _obj(_obj(_obj(st)?.inference)?.backend_status)?.learning_status || null;
  let samplesRaw = null;
  if (learning && learning.samples_seen !== undefined && learning.samples_seen !== null) {
    samplesRaw = learning.samples_seen;
  } else if (nestedLearning && nestedLearning.samples_seen !== undefined && nestedLearning.samples_seen !== null) {
    samplesRaw = nestedLearning.samples_seen;
  }
  const samplesSeen = samplesRaw !== null ? Number(samplesRaw) : null;
  const ingestedRaw = _obj(_obj(h)?.details)?.samples_ingested;
  const ingested = ingestedRaw !== undefined && ingestedRaw !== null ? Number(ingestedRaw) : null;
  if ((samplesSeen !== null && samplesSeen === 0) || (ingested !== null && ingested === 0)) {
    // First-run banner in plain words.  The Home Assistant disconnection case
    // already returned above, so the engine is connected (or silent) here; the
    // counts come from the snapshot when one exists, never invented.  When
    // persisted learning observations exist, say what is true about them
    // instead of claiming no sample was offered (the since-start counter reset
    // on the last engine restart).
    const firstCounts = _estimateCounts(snapshot, h);
    const loads = firstCounts.loads;
    const estimated = firstCounts.estimated || 0;
    const persisted = persistedLearning(h, st);
    const persistedSummary = persistedObservationSummary(persisted, _currentRunSamples(learning, nestedLearning, diag && diag.learning));
    const persistedUnavailable = Boolean(_obj(persisted) && persisted.available === false);
    const observedNote = persistedSummary
      || (persistedUnavailable
        ? 'Stored readings are unavailable; no learning history can be reported.'
        : null);
    // A count is only quoted when a snapshot (or topology) actually supports
    // it: "estimated so far" needs the snapshot, not just the topology total.
    const snap = _obj(snapshot);
    const countKnown = Boolean(snap && Array.isArray(snap.device_estimates))
      || (firstCounts.loads !== null && firstCounts.loads > 0 && !observedNote);
    let detail;
    if (observedNote) {
      if (countKnown && loads !== null && loads > 0) {
        detail = `${estimated} of ${loads} ${firstCounts.noun} estimated so far. ${observedNote}`;
      } else {
        detail = observedNote;
      }
    } else if (loads !== null && loads > 0 && estimated > 0) {
      detail = `${estimated} of ${loads} ${firstCounts.noun} estimated so far; learning has not accepted a sample yet.`;
    } else if (loads !== null && loads > 0) {
      detail = `No readings yet — 0 of ${loads} ${firstCounts.noun} estimated.`;
    } else {
      detail = 'No readings yet. Loads appear here once readers report a sample.';
    }
    return {
      tone: 'info',
      headline: 'Still learning.',
      detail,
      links: _links('devices', 'quality', 'diagnostics'),
    };
  }

  // 4. Inference backend running without learned load models.
  const diagModels = _obj(diag && diag.models);
  if (_modelsUnavailable(h, diagnostics)
    || (diagModels && diagModels.available !== true && diagModels.reason === 'no model registry wired')) {
    return {
      tone: 'warn',
      headline: 'The inference backend is running without learned load models.',
      detail: 'Loads cannot be estimated until learning completes.',
      links: _links('diagnostics', 'devices', 'debug'),
    };
  }

  // 5. Channel quality low.
  const score = _qualityScore(st, quality);
  if (score !== null && score < 0.6) {
    const pct = Math.round(score * 100);
    return {
      tone: 'warn',
      headline: `${pct}% of reader channels are current.`,
      detail: 'Check Data quality for the readers that are stale or missing.',
      links: _links('quality', 'topology', 'debug'),
    };
  }

  // 6. Healthy with estimates.
  const counts = _estimateCounts(snapshot, h);
  const lastUpdate = _lastUpdate(snapshot, h, st);
  if (counts.loads !== null && counts.loads > 0 && (counts.estimated || 0) > 0) {
    const summary = `${counts.estimated} of ${counts.loads} ${counts.noun} estimated`;
    return {
      tone: 'ok',
      headline: 'Running.',
      detail: lastUpdate ? `${summary}, last update ${lastUpdate}.` : `${summary}.`,
      links: _links('devices', 'quality', 'diagnostics'),
    };
  }
  if (counts.loads !== null && counts.loads > 0) {
    return {
      tone: 'info',
      headline: 'Running.',
      detail: `0 of ${counts.loads} ${counts.noun} estimated yet — learning is in progress.`,
      links: _links('devices', 'quality', 'diagnostics'),
    };
  }

  return { tone: 'quiet', headline: '', detail: '', links: [] };
}

/**
 * Render the banner model as a DOM node, or ``null`` when it should stay
 * silent.  Uses a distinct ``.status-banner`` class so it never collides with
 * the engine-unreachable ``.banner`` shell element, and renders links as
 * plain anchors — no inline handlers.
 */
function renderStatusBanner(model, extraDetail = null) {
  const m = _obj(model);
  if (!m || !m.tone || m.tone === 'quiet' || !m.headline) return null;
  const linkEls = (Array.isArray(m.links) ? m.links : [])
    .map((link) => {
      const href = String((_obj(link) && link.href) || '');
      if (!href.startsWith('#/')) return null;
      return el('a', { class: 'status-banner-link', href }, String(link.text || href));
    })
    .filter(Boolean)
    .slice(0, 3);
  const extra = typeof extraDetail === 'string' && extraDetail ? extraDetail : null;
  const body = [
    el('div', { class: 'status-banner-body' }, [
      el('strong', {}, String(m.headline)),
      m.detail ? el('p', {}, String(m.detail)) : null,
      extra ? el('p', {}, extra) : null,
      linkEls.length
        ? el('div', { class: 'status-banner-links' }, linkEls)
        : null,
    ]),
  ];
  const node = el('div', {
    class: 'status-banner',
    role: 'status',
    dataset: { tone: m.tone },
  }, body);
  if (extra) node.dataset.merged = 'true';
  return node;
}

/**
 * Short reason beside an absent value (an em dash, ``unknown`` or an
 * unavailable entity).  ``kind`` names the place the value is missing; the
 * context is the engine facts for that value.  Always returns a non-empty
 * string: when the engine reports nothing, the documented fallback is used.
 */
// Dev.63: the declared reader label named in the implausible-CT copy, never
// a raw reader id; falls back to the plain phrase when no label is published.
function _implausibleCtReaderLabel(ctx) {
  const raw = ctx && typeof ctx.reader_label === 'string' ? ctx.reader_label.trim() : '';
  if (!raw) return null;
  // Dev.65: a raw reader/endpoint id is never a declared label.
  if (/^plug_/i.test(raw) || /^refoss_/i.test(raw) || /^[a-z0-9]+(_[a-z0-9]+)+$/i.test(raw)) return null;
  return raw;
}

function absentReason(kind, context) {
  const ctx = _obj(context) || {};
  const k = String(kind || '').toLowerCase();

  const ident = String(ctx.identifiability || '').toLowerCase();
  const stale = ctx.stale === true || ctx.stale === 'true' || Boolean(ctx.stale_reason) || Boolean(ctx.stale_sample);
  const staleText = typeof ctx.stale_reason === 'string' && ctx.stale_reason
    ? ctx.stale_reason
    : (typeof ctx.stale_sample === 'string' && ctx.stale_sample ? ctx.stale_sample : null);
  const modelValidity = String(ctx.model_validity || '').toLowerCase();
  const tier = String(ctx.evidence_tier || ctx.confidence_tier || '').toLowerCase();
  const hasModel = ctx.has_model === true || (ctx.models && ctx.models.available === true);

  const reason = String(ctx.unavailable_reason || '');
  // Dev.65: an implausible CT mapping is a class contradiction and outranks
  // off-tree masking and every other absent reason.
  if (reason === 'implausible_ct_mapping') {
    const label = _implausibleCtReaderLabel(ctx);
    return label
      ? `unknown — this load is a light, but it is mapped to a circuit declared as a non-lighting circuit (${label}); the reading is withheld as implausible`
      : 'unknown — this load is a light, but it is mapped to a non-lighting circuit; the reading is withheld as implausible';
  }
  if (reason === 'unplaced_no_mapping_edge') {
    return 'not placed on a circuit yet (no active mapping edge)';
  }
  // Dev.42: a multi-light scene step is its own explanation (both the flat
  // multi_light_scene reason and a stored negative flagged as a scene), never
  // a single stored negative reading.
  const isScene = ctx.is_scene_estimate === true
    || reason === 'multi_light_scene'
    || Boolean(ctx.estimate && ctx.estimate.is_scene_estimate === true);
  if (isScene) {
    return 'unknown (several loads changed together in one scene — the step stays shared)';
  }
  if (reason === 'not_yet_estimated') {
    return 'not yet estimated — this load is placed on the active topology, but the engine has not published a power estimate for it yet';
  }
  if (reason === 'negative_transition_published_as_unknown') {
    return 'switched off (the change shows the power drop, not the current level)';
  }
  if (reason === OFF_TRANSITION_REASON) {
    return identifiedOffReason(ctx);
  }
  if (reason === 'negative_estimate') {
    return 'unknown (the stored reading was a negative power, not a real load level)';
  }
  if (reason === 'shared_ct_mapping_unconfirmed') {
    return 'not yet an estimate (shared circuit mapping is not confirmed yet)';
  }
  if (ident === 'non_identifiable') {
    const group = ctx.group_id ? 'group' : 'shared circuit';
    return `not yet an estimate (positions unidentifiable — ${group})`;
  }
  if (ident === 'group_identifiable') {
    return 'not yet an estimate (positions unidentifiable — group)';
  }
  if (ident === 'insufficient_evidence') {
    return 'not yet an estimate (insufficient evidence)';
  }
  if (ident === 'identifiable' && Number(ctx.cell_count) > 0) {
    return 'not yet an estimate (this load shares a reader with other loads)';
  }
  if (stale) {
    const detail = staleText || (typeof ctx.age === 'string' && ctx.age ? ctx.age : null);
    return detail
      ? `reader stale (last sample ${detail.replace(/^age=/, '')})`
      : 'reader stale (no recent sample)';
  }
  if (ctx.unknown_model === true || modelValidity === 'no_unknown_model' || ctx.no_unknown_model === true) {
    return 'no numeric unknown load published';
  }
  if (modelValidity === 'invalid' || modelValidity === 'not_learned' || (ctx.learned === false && k !== 'matrix')) {
    return 'not learned yet';
  }
  if (tier === 'tier_0_unknown' || tier === 'tier0') {
    // A tier-0 device with no other fact is simply not learned yet.
    return 'not learned yet';
  }
  if (k === 'cycle' || k === 'this_cycle' || ctx.cycle === true) {
    return 'no value in this cycle';
  }
  if (ctx.reason && typeof ctx.reason === 'string') return ctx.reason;
  if (k === 'matrix' && !hasModel) return ABSENT_FALLBACK;
  return ABSENT_FALLBACK;
}

// P1-8: a plain "what to do" next step for an unknown / unavailable value,
// derived from the engine facts.  Each branch names one concrete place in the
// panel where the owner can act; a silent payload never invents a cause and
// points at Help instead.  The technical term stays visible elsewhere on the
// device/Quality card as a secondary hint.
function absentNextStep(context) {
  const ctx = _obj(context) || {};
  const reason = String(ctx.unavailable_reason || '');
  const ident = String(ctx.identifiability || '').toLowerCase();
  const mapping = String(ctx.mapping_status || '').toLowerCase();
  const status = String(ctx.cell_status || '').toLowerCase();
  const hasCells = ctx.cell_count !== undefined && ctx.cell_count !== null
    ? Number(ctx.cell_count) > 0 : null;
  const stale = ctx.stale === true || ctx.stale === 'true' || Boolean(ctx.stale_reason) || Boolean(ctx.stale_sample);
  const unidentifiable = ['insufficient_evidence', 'non_identifiable', 'group_identifiable'].includes(ident);
  const sharedMappingBlocker = reason === 'shared_ct_mapping_unconfirmed'
    || (mapping === 'provisional' && unidentifiable);
  // Dev.42: a scene step is shared across several loads, never a single
  // stored negative reading; check it before the plain negative branch.
  const isScene = ctx.is_scene_estimate === true
    || reason === 'multi_light_scene'
    || Boolean(ctx.estimate && ctx.estimate.is_scene_estimate === true);
  // There is no place or confirm control on the Devices page.  Every branch
  // that would have pointed there names a real place in the panel instead:
  // Topology shows the circuits and readers the engine found (and its
  // Discover preview can apply proven placements), Quality shows reader
  // health, and the copy says plainly when this install has nothing to
  // confirm yet rather than sending the owner to a dead end.
  // Dev.65: an implausible CT mapping outranks off-tree masking; check it
  // before unplaced/scene/shared branches.
  if (reason === 'implausible_ct_mapping') {
    const label = _implausibleCtReaderLabel(ctx);
    return {
      text: label
        ? `What to do: the circuit mapping is implausible — this light cannot be on a circuit declared as ${label}; open Topology to check or change the mapping.`
        : 'What to do: the circuit mapping is implausible — this light cannot be on a non-lighting circuit; open Topology to check or change the mapping.',
      href: '#/topology',
      linkText: 'Topology',
    };
  }
  if (reason === 'unplaced_no_mapping_edge') {
    return {
      text: 'What to do: this load is linked but not placed on the active topology yet; open Topology to see the circuits and let a clean single-light toggle place it.',
      href: '#/topology',
      linkText: 'Topology',
    };
  }
  // Dev.43: a scene sibling can also carry shared_ct_mapping_unconfirmed.
  // The shared scene step is the honest explanation there (the load is one of
  // several that changed together), so the scene branch comes before the
  // mapping blocker; plain shared-mapping rows keep the mapping step.
  if (isScene) {
    return {
      text: 'What to do: no action needed — several loads changed at once in one scene, so the step stays shared until they switch separately.',
      href: '#/help',
      linkText: 'Help',
    };
  }
  // Dev.41 item 1 + dev.42: an unconfirmed shared-circuit mapping is a mapping
  // blocker, not a learning one.  It names what is missing even when the
  // newest record is an identified OFF, because the circuit mapping still
  // blocks a device-level estimate.  Dev.62: a stale reader cannot feed an
  // estimate, so the stale-reader step below wins for a stale row on a
  // shared-mapping cell; non-stale shared-mapping rows keep this branch.
  if (sharedMappingBlocker && !stale) {
    return {
      text: 'What to do: this load shares a circuit with other loads and its mapping is not confirmed yet — this panel has no control to place or confirm it. Open Topology to see the circuit; wait for a clean single-load toggle or confirm the mapping.',
      href: '#/topology',
      linkText: 'Topology',
    };
  }
  if (reason === 'negative_transition_published_as_unknown') {
    return {
      text: 'What to do: no action needed — switching off only shows the power drop, not the remaining level; the next reading or steady estimate replaces this.',
      href: '#/help',
      linkText: 'Help',
    };
  }
  if (reason === OFF_TRANSITION_REASON) {
    return {
      text: 'What to do: no action needed — the switch-off is identified by the measured power drop; the remaining level is unknown (not 0 W) until the next reading or steady estimate.',
      href: '#/help',
      linkText: 'Help',
    };
  }
  if (reason === 'negative_estimate') {
    return {
      text: 'What to do: no action needed — a saved negative reading is not a real power level; the next reading or steady estimate replaces this.',
      href: '#/help',
      linkText: 'Help',
    };
  }
  // Dev.61 + dev.62: a stale reader cannot feed an estimate, so it is the
  // action even when a learned model already exists or the row also carries
  // the shared-mapping blocker.  Checked before the learned-model branch so a
  // stale reader is never told "no action needed".
  if (stale) {
    return {
      text: 'What to do: check readers in Topology — a stale reader cannot feed an estimate.',
      href: '#/topology',
      linkText: 'Topology',
    };
  }
  // A learned model on a confirmed mapping is not waiting for training; say
  // the engine still has to tell this load apart from its reader's neighbours.
  if (ctx.has_model === true && mapping === 'confirmed' && unidentifiable) {
    return {
      text: 'What to do: no action needed — the circuit mapping is confirmed and a learned model exists for this load; the engine publishes a device estimate once it can tell this load apart from other loads on the reader.',
      href: '#/quality',
      linkText: 'Check Data quality',
    };
  }
  if (mapping === 'conflicted' || status === 'conflicted') {
    return {
      text: 'What to do: the mapping is conflicted between readers, and this panel has no control to confirm it. Open Topology to review the readers that see this circuit.',
      href: '#/topology',
      linkText: 'Topology',
    };
  }
  if (hasCells === false) {
    const mapped = ctx.mapped === true || ctx.on_circuit === true;
    if (mapped) {
      // Dev.41 item 4: the load is assigned to a circuit but has no matrix
      // cell yet — do not say no reader has been matched.
      return {
        text: 'What to do: this load is assigned to its circuit but has no matrix cell (estimate) yet — open Topology to see its circuit and reader.',
        href: '#/topology',
        linkText: 'Topology',
      };
    }
    return {
      text: 'What to do: no reader has been matched to this load yet, and this panel has no control to place it. Open Topology to see how readers are placed on circuits.',
      href: '#/topology',
      linkText: 'Topology',
    };
  }
  if (ident === 'non_identifiable' || ident === 'group_identifiable' || ctx.group_id) {
    return {
      text: 'What to do: this load shares a circuit with other loads, and this panel has no control to place or confirm it. Open Topology to see the circuits the engine has found.',
      href: '#/topology',
      linkText: 'Topology',
    };
  }
  if (ident === 'insufficient_evidence' || String(ctx.reason || '') === 'insufficient_evidence' || reason === 'insufficient_evidence') {
    return {
      text: 'What to do: wait for learning — more readings let the engine tell this load apart.',
      href: '#/quality',
      linkText: 'Check Data quality',
    };
  }
  if (ident === 'identifiable' && hasCells === true) {
    return {
      text: 'What to do: wait for learning — more readings let the engine tell this load apart from the other loads on its reader.',
      href: '#/quality',
      linkText: 'Check Data quality',
    };
  }
  if (reason === 'not_yet_estimated') {
    return {
      text: 'What to do: wait for learning — the engine knows this load and its circuit, and more readings let it publish a power estimate for it.',
      href: '#/quality',
      linkText: 'Check Data quality',
    };
  }
  return {
    text: 'What to do: open Help for the plain-language guide to this value.',
    href: '#/help',
    linkText: 'Help',
  };
}

// Public name for the one shared estimate-count builder used by the banners
// and the Overview first-run notice.
const estimateCounts = _estimateCounts;

export {
  estimateCounts,
  effectiveLearningState,
  OFF_TRANSITION_REASON,
  identifiedOffReason,
  statusBanner,
  renderStatusBanner,
  haConnected,
  persistedLearning,
  persistedObservationCount,
  persistedObservationSummary,
  _currentRunSamples,
  rejectionReasonLabel,
  REJECTION_REASON_LABELS,
  absentReason,
  absentNextStep,
  ABSENT_FALLBACK,
};
