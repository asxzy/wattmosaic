/* ==========================================================================
   WattMosaic Engine panel — view-help.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.

   The in-panel Help view (P1-8).  An install may have no external docs link, so
   this view is the help itself: it explains the words the panels use in plain
   language, says what to do when a value is unknown or unavailable, and links
   to the in-panel place where that step happens.  Every link stays ``#/…``.
   ========================================================================== */

import { card, el, get, parseHash } from './core.js';
import { renderStatusBanner, statusBanner } from './reasons.js';

// Raw engine values (enum tokens, payload field names) are useful to someone
// reading the API, but they are not the help an owner needs first.  Each
// term's technical note goes in one closed native <details>; the plain
// explanation stays the visible text.
function _glossaryTerm(term, plain, tech = null) {
  return el('div', { class: 'help-term' }, [
    el('dt', {}, term),
    el('dd', {}, [
      el('p', {}, plain),
      tech ? el('details', { class: 'help-tech-details' }, [
        el('summary', {}, 'Engine detail'),
        el('p', { class: 'stat-hint help-tech' }, tech),
      ]) : null,
    ]),
  ]);
}

// One glossary entry: term, plain text, optional closed technical detail.
function _terms() {
  return {
    identifiability: [
      'Identifiability',
      'Whether the engine can tell this load’s power apart from the other loads sharing the same circuit. When it cannot be told apart, only the group total has an honest number.',
      'The engine publishes this as identifiability: identifiable, group_identifiable, non_identifiable or insufficient_evidence.',
    ],
    estimate: [
      'Estimate',
      'The engine’s latest published power estimate for a load: status, bounds, identifiability and confidence. Older technical notes call this the v3 estimate format.',
      'Version 3 estimate format: status, bounds, identifiability and confidence components.',
    ],
    bounds: [
      'Bounds',
      'The lowest and highest watts the engine can honestly give for a load. A wide range means the value is less certain; “upper bound unknown” means no ceiling has been learned yet.',
      'Published by the engine as a lower and upper bound around the estimate.',
    ],
    matrixCell: [
      'Matrix cell',
      'One pairing of one load with one reader. A filled cell says that reader observes that load; an empty cell means no observation has been matched yet.',
      'The Matrix tab lays rows (loads) against columns (readers) to make these pairings visible.',
    ],
    phase: [
      'Phase could not be determined',
      'A reader’s data quality report says the engine cannot tell which electrical leg (phase) that circuit is on yet. This is a warning about the reading, not a wrong value.',
      'Published in Data quality as the phase_unknown issue code.',
    ],
    notYet: [
      'Not yet an estimate',
      'There is no honest per-device watt for this load yet: either it shares a circuit with other loads, it just switched off, or there is not enough evidence so far. A load that just switched off is not shown as 0 W; the next reading or steady estimate replaces the unknown. A measured switch-off backed by the power drop is shown as an identified OFF with its decrease, while the remaining level stays unknown. A saved negative reading from before negative power was refused is also shown as unknown, never as a negative watt. No number is shown instead of a guess.',
      'The engine publishes the reason in unavailable_reason and identifiability.',
    ],
    ct: [
      'CT (current transformer) or reader',
      'A clamp or smart plug that measures the power on one electrical point. A circuit CT measures a whole circuit; a panel-feed CT measures the main supply; a smart plug measures the one device plugged into it.',
      'Published as an endpoint with kind ct or smart_plug and a scope of panel_feed, circuit or single_subject.',
    ],
    provisional: [
      'Provisional',
      'A link between two parts of the topology that the engine believes from the evidence but has not frozen. It is used for inference and can still change as new readings arrive; a structural link is the frozen kind.',
      'Published as lifecycle provisional (or candidate) on a topology edge; structural edges are the pinned, settled ones.',
    ],
    stale: [
      'Stale reader',
      'A reader whose most recent reading is older than expected, so the engine will not treat it as current evidence. Data quality flags it; Topology lists the reader and whether it is reporting.',
      'Published as the stale_sample issue code with the reading age.',
    ],
    sharedLighting: [
      'Shared lighting CT',
      'One CT that measures several lighting circuits together, so it sees their combined power rather than one light. The engine can only split it when the individual lights reveal themselves; until then the group keeps only a shared total.',
      'Published as a shared CT mapping with several loads on one reader; the loads are group_identifiable or non_identifiable until separated.',
    ],
    group: [
      'Group',
      'Several loads that share one reader and cannot be told apart yet. Only the group total has an honest number; each member is left without a per-device watt rather than given a guess.',
      'Published with a group_id and an identifiability of group_identifiable or non_identifiable.',
    ],
    measured: [
      'Measured and estimated',
      'Measured means a reader directly reads that device’s own power (a smart plug, or a CT on its own circuit). Estimated means the engine separated it from a shared reader using models and events. The two are labelled differently everywhere.',
      'Published as status direct_measured versus model_estimated or inferred.',
    ],
    residual: [
      'Measured residual (Unknown residual)',
      'Measured residual — power measured at the mains that is not yet attributed to any device. It is reported as its own total, never spread across devices, and can include unmapped or not-yet-learned loads. The engine also publishes unknown_w when its unknown-load scopes are constrained; when it cannot split unknown load it reports unknown_w as not yet known rather than guessing.',
      'Published as unknown_w (with residual_w at the main reader) in the reconciliation payload; unknown_w excludes unresolved primed-only scopes under contract B. When every unknown scope has a numeric estimate the panel names each scope, its event_group_id and versions from unknown_estimates.',
    ],
    mapping: [
      'Mapping and placement',
      'Placement says which circuit or panel a reader or device belongs to in the topology. Mapping says which device a matrix cell pairs with which reader. They are separate facts and have separate versions.',
      'Published as topology placements (topology version) and measurement-matrix cells (mapping version).',
    ],
    confirm: [
      'Confirm placement',
      'A user action that freezes one placement so discovery does not move it. The panel currently shows placements and links them to their circuits, but offers no place or confirm control on Devices; review them in Topology.',
      'Published as a pinned edge on the topology; candidate and provisional edges move until pinned.',
    ],
    rejectedSameTime: [
      'Rejected: another load changed at the same time',
      'A confirmed event was thrown away for learning because something else switched on or off in the same moment, so the engine could not tell which load caused the change. This is normal in a busy home and is not an error.',
      'Published in rejection reasons as not_independent.',
    ],
    rejectedModel: [
      'Rejected: did not match the learned model',
      'A change was expected to fit a device’s learned power model, but the measured watts did not match it closely enough, so the observation was not used for training.',
      'Published in rejection reasons as model_inconsistent.',
    ],
    topologyVersion: [
      'Topology version',
      'The identity of the current set of panels, circuits and placements. When a placement changes, a new topology version is published; power models are versioned separately.',
      'Published as topo-N (version) and version_id; independent of the mapping version.',
    ],
    sameWire: [
      'Same wire',
      'Two CTs clamped on the same wire (the same conductor), so they see the same current. The engine treats them as one measurement point, not two independent witnesses.',
      'Published as a same_conductor topology edge between readers or endpoints.',
    ],
    feeds: [
      'Feeds',
      'Feeds (also shown as Contains): a parent circuit that supplies a child circuit. The parent meter measures everything on the child too, so the child’s power sits inside the parent’s reading and is never added twice.',
      'Published as a feeder (feeds / contains) edge between topology nodes; nested readers are checked against it.',
    ],
    pairedLeg: [
      'Paired leg',
      'Two readers clamped on the two legs of a split-phase pair (for example the two live legs of a 240 V circuit). Together they describe one circuit.',
      'Published as a paired_leg topology edge pairing two CT endpoints.',
    ],
    sharedReading: [
      'Shared reading',
      'More than one load on one reader. The reader sees their combined power; the engine splits it only when events identify which load changed, otherwise the group keeps a shared total.',
      'Published as a reader with several mapped loads; each load is group_identifiable or non_identifiable until separated.',
    ],
    nestedReader: [
      'Nested reader',
      'A sub-panel feed meter measured inside a root meter: the sub-panel CT is a child of the main CT, so its power is already part of the root reading and is never double counted.',
      'Published as a nested reader relationship in the topology tree; see Feeds.',
    ],
    activeModel: [
      'Active model',
      'Model means a learned power pattern for one load. An active model is the pattern the engine currently uses to estimate that load’s power from on/off changes, not a guess.',
      'Published in diagnostics.models.devices with status active, version and sample_count.',
    ],
    stillLearning: [
      'Still learning',
      'A load is still learning until it has enough confirmed on/off changes — 5 by default — that happened separately from other loads changing at the same time. After that it gets a model (it is promoted).',
      'Published in the learning readiness list (promotion readiness) of loads with independent_events versus required_events.',
    ],
    confirmedReading: [
      'Confirmed reading',
      'A reading that matched a load cleanly and counts toward its model. Readings rejected because another load changed at the same time, or because the change did not match the learned model, do not count.',
      'Published in status.learning.persisted as confirmed versus rejected observations.',
    ],
    excessiveNoise: [
      'Excessive noise',
      'A reader’s readings jump around more than expected, often because of a loose CT clamp or electrical noise. The engine still reads its power but confidence is lower; check the reader’s clamp and connection in Topology.',
      'Published in Data quality as the excessive_noise issue code, with noise_mad_w above the channel threshold.',
    ],
    primedEvidence: [
      'Primed evidence only',
      'A group whose evidence is primed evidence only — a primed seed, the first reading of a scope before any confirmed change, not a measured switch — is not confirmed. Its evidence window may be finalized in its own right; it still becomes an estimate only once non-primed measured evidence exists. The read layer shows such a group as Not confirmed and reports the read-layer status separately from any stored record that still says Confirmed.',
      'Published as grouping_reasons=primed_only_evidence; evidence rows carry quality_flags=primed (and may carry finalized=true once the window closed).',
    ],
    unfinalizedEvidence: [
      'Unfinalized evidence',
      'Evidence whose observation window has not settled yet. A group may carry a stored status of Confirmed while its confirmed basis still includes unfinalized evidence; the panel flags Confirmed on unfinalized evidence and treats it as unconfirmed until the evidence finalizes.',
      'Published as confirmed_basis.readers[].finalized=false, confirmed_basis.finalized=false, and the additive confirmation_state.',
    ],
    unknownProvenance: [
      'Unknown load provenance',
      'Unknown load (unknown_w) is the engine’s estimate of power it cannot attribute to a modelled load yet. When it publishes per-reader unknown estimates, the panel names each reader scope, its watts, the event group and the topology/mapping/model-set versions behind it. Without published bounds or sigma it is a point estimate only (no bounds/sigma published), never shown as a confirmed measured device.',
      'Published in snapshot.unknown_estimates[] with scope_reader_id, delta_w, event_group_id, versions (topology_version_id, mapping_version_id, model_set_id), and optional status/finalized. unknown_w excludes unresolved primed-only scopes since contract B.',
    ],
    windowClamp: [
      'Window end clamped to closed_at',
      'An evidence window should close with its event group. When a stored window_end is later than the group’s closed_at, the panel shows window_end ≤ closed_at (clamped to closed_at) and says so instead of drawing a window that runs past the group close.',
      'Published as the additive window_end_clamped flag (detail or evidence row); older payloads are clamped locally when window_end > closed_at. windows_end in the runtime metrics is clamped the same way.',
    ],
    implausibleCt: [
      'Implausible CT mapping',
      'A light fixture is mapped to a circuit that is declared as non-lighting (for example a bar fridge). A light cannot be on that circuit, so the engine withholds the reading as implausible instead of showing a wattage. Open Topology to check or change the mapping.',
      'Published as unavailable_reason=implausible_ct_mapping; the reading is withheld rather than published as a number.',
    ],
    sensorReasons: [
      'Reader not reporting (sensor missing, unknown or unavailable)',
      'A reader whose Home Assistant entity is missing, unknown or unavailable cannot provide a current reading. The panel says Reader not reporting — stored record, not current instead of presenting an old value as live.',
      'Published as stale_sources codes sensor_missing, sensor_unknown and sensor_unavailable, and as endpoint reasons.',
    ],
  };
}

function _glossaryList() {
  const terms = _terms();
  return Object.values(terms);
}

// dev.32 H1: map a Help topic from the hash (#/help?topic=excessive_noise) to
// the glossary term's visible title.  Topics are the plain engine issue codes
// (or a lowercased title); the comparison ignores case, spaces, hyphens and
// underscores so `excessive_noise`, `excessive-noise` and `Excessive noise`
// all land on the same entry.  Returns null for an absent or unknown topic,
// which opens Help at the top like plain #/help.
function _topicKey(value) {
  return String(value || '').toLowerCase().replace(/[\s_-]+/g, '');
}

function helpTopicTerm(topic) {
  const want = _topicKey(topic);
  if (!want) return null;
  for (const [title] of _glossaryList()) {
    if (_topicKey(title) === want) return title;
  }
  // A few short topic names point at a glossary entry whose visible title is
  // longer (e.g. the residual entry).
  const aliases = {
    residual: 'Measured residual (Unknown residual)',
    unexplained: 'Measured residual (Unknown residual)',
    ct: 'CT (current transformer) or reader',
    stale: 'Stale reader',
    phase: 'Phase could not be determined',
    implausible_ct_mapping: 'Implausible CT mapping',
    implausibleCt: 'Implausible CT mapping',
  };
  for (const [alias, title] of Object.entries(aliases)) {
    if (_topicKey(alias) === want) return title;
  }
  return null;
}

// Find the rendered .help-term for a glossary title inside the current root.
// Walks the root's children directly (class + child <dt>) because the node
// test shim has no full CSS selector engine on every element.
function _classList(node) {
  return String((node && node.className) || '').split(/\s+/).filter(Boolean);
}

function _helpTermNode(root, title) {
  const host = root || (typeof document !== 'undefined' ? document : null);
  if (!host || typeof host.querySelectorAll !== 'function') return null;
  const shown = _topicKey(title);
  const candidates = _classList(host).includes('help-term')
    ? [host]
    : Array.from(host.querySelectorAll('.help-term'));
  for (const node of candidates) {
    const kids = Array.from((node && node.children) || []);
    const dt = kids.find((c) => c && String(c.tagName || '').toLowerCase() === 'dt');
    const label = dt ? dt.textContent : (node.textContent || '');
    if (_topicKey(label) === shown) return node;
  }
  return null;
}

// Scroll the targeted entry into view inside the viewport (not merely into
// some scroll container) and mark it so it reads as the link's destination.
// Uses getBoundingClientRect + window.scrollTo because the browser's own
// scrollIntoView is not implemented in the node test shim and can be blocked
// by the sticky topbar; a small top margin keeps the term clear of the header.
function _revealHelpTerm(root, title) {
  if (!title || typeof window === 'undefined') return false;
  const node = _helpTermNode(root, title);
  if (!node) return false;
  if (node.classList && typeof node.classList.add === 'function') {
    node.classList.add('help-term-target');
  } else if (typeof node.className === 'string') {
    node.className = `${node.className} help-term-target`.trim();
  }
  if (node.setAttribute) node.setAttribute('data-help-target', '1');
  try {
    if (typeof node.scrollIntoView === 'function') {
      // Instant scroll only: route changes must land deterministically at the
      // entry (the reduced-motion rule already disables animation).
      node.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
    }
  } catch {
    // Fall through to the geometric scroll below.
  }
  try {
    if (typeof node.getBoundingClientRect === 'function' && typeof window.scrollTo === 'function') {
      const rect = node.getBoundingClientRect();
      const bar = document.querySelector ? document.querySelector('.topbar') : null;
      const barBottom = bar && typeof bar.getBoundingClientRect === 'function'
        ? Math.max(0, bar.getBoundingClientRect().bottom) : 0;
      const top = (typeof window.scrollY === 'number' ? window.scrollY : 0) + rect.top - barBottom - 12;
      const height = typeof window.innerHeight === 'number' && window.innerHeight > 0
        ? window.innerHeight : (typeof document !== 'undefined' ? document.documentElement.clientHeight : 0) || 844;
      // Only scroll when the entry is not already fully in the viewport
      // (some shims report a zero rect for every node; leave those at the top).
      const visible = rect.height > 0 && rect.top >= barBottom && rect.bottom <= height;
      if (!visible && rect.height > 0) window.scrollTo(0, Math.max(0, Math.round(top)));
    }
  } catch {
    // Reduced DOM: the highlight class is still applied.
  }
  return true;
}

function _step(text, href, linkText) {
  return el('li', {}, [
    el('span', {}, text),
    ' ',
    el('a', { href, class: 'help-link' }, linkText),
  ]);
}

function helpModel() {
  return {
    heading: 'Help',
    lede: 'Plain-language guide to what the panel shows, what the words mean, and what to do when a value is not there yet.',
  };
}

function renderHelpBody() {
  const intro = el('p', { class: 'stat-hint', style: 'max-width:74ch' },
    'WattMosaic is read-only: it measures and learns from the readers you already have, and never switches a device. The engine publishes every number; the panel explains it without inventing a value.');

  const allTerms = _glossaryList();
  const list = el('dl', { class: 'help-glossary' });
  const empty = el('p', { class: 'stat-hint help-search-empty', hidden: true },
    'No Help entry matches that search. Try a shorter word, or clear the search to see every entry.');
  const fill = (query) => {
    const q = String(query || '').trim().toLowerCase();
    while (list.firstChild) list.removeChild(list.firstChild);
    const shown = allTerms.filter(([term, plain, tech]) => {
      if (!q) return true;
      return `${term} ${plain} ${tech || ''}`.toLowerCase().includes(q);
    });
    for (const [term, plain, tech] of shown) list.append(_glossaryTerm(term, plain, tech));
    empty.hidden = shown.length > 0;
  };
  fill('');
  const searchInput = el('input', {
    type: 'search',
    class: 'help-search',
    id: 'help-search',
    placeholder: 'Search Help…',
    'aria-label': 'Search Help',
    autocomplete: 'off',
    oninput: (event) => fill(event && event.target ? event.target.value : ''),
  });
  const glossary = card('What the words mean', [
    el('div', { class: 'help-search-row' }, [
      searchInput,
    ]),
    list,
    empty,
  ], {
    foot: 'Terms are shown as the engine publishes them, with a plain explanation first. Open “Engine detail” to see the raw field names and values.',
  });

  const nextSteps = card('What to do when a value is missing', [
    el('ul', { class: 'help-steps' }, [
      _step(
        'Wait for learning — when a load has not enough evidence yet, more readings let the engine tell it apart. Still learning is normal on a new install.',
        '#/quality', 'Check Data quality'
      ),
      _step(
        'Check readers in Topology — a stale or missing reader cannot feed an estimate. Review the endpoints and readers that see each circuit.',
        '#/topology', 'Open Topology'
      ),
      _step(
        'Review Topology — if a load shares a circuit or has no matrix cell yet, Topology and its Discover preview show the circuits the engine has found. There is no place or confirm control on Devices.',
        '#/topology', 'Open Topology'
      ),
      _step(
        'Look at the Matrix for the evidence behind one load and one reader.',
        '#/matrix', 'Open Matrix'
      ),
      _step(
        'Return to the overview for the whole-home totals and the current engine status.',
        '#/overview', 'Open Overview'
      ),
    ]),
  ], {
    foot: 'Every step is read-only; nothing on this page changes the engine.',
  });

  return [intro, el('div', { class: 'grid cols-2', style: 'margin-top:16px' }, [glossary, nextSteps])];
}

async function renderHelp(root, signal) {
  if (signal && signal.aborted) return;
  // dev.60 item 3: read /health and /status so the shared HA-not-connected
  // card sits under the page head, exactly like Overview/Devices/Events.
  // Both are tolerant: an older engine or a failed read yields no banner.
  const [health, status] = await Promise.all([
    get('/health', signal).catch(() => null),
    get('/status', signal).catch(() => null),
  ]);
  if (signal && signal.aborted) return;
  const model = helpModel();
  root.append(
    el('div', { class: 'page-head' }, [
      el('div', {}, [
        el('h1', {}, model.heading),
        el('p', { class: 'lede' }, model.lede),
      ]),
    ])
  );
  const banner = renderStatusBanner(statusBanner(health, status, null, null, null));
  if (banner) root.append(banner);
  root.append(...renderHelpBody());
  // dev.32 H1: a topical link (#/help?topic=excessive_noise) lands with that
  // glossary entry visible in the viewport.  An absent or unknown topic opens
  // Help at the top, exactly like plain #/help.
  let topic = null;
  try {
    topic = parseHash().topic || null;
  } catch {
    topic = null;
  }
  const target = helpTopicTerm(topic);
  if (target) _revealHelpTerm(root, target);
}

export { renderHelp, helpModel, renderHelpBody, helpTopicTerm };
