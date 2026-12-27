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

import { card, el } from './core.js';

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

  const glossary = card('What the words mean', [
    el('dl', { class: 'help-glossary' }, [
      _glossaryTerm(
        'Identifiability',
        'Whether the engine can tell this load’s power apart from the other loads sharing the same circuit. When it cannot be told apart, only the group total has an honest number.',
        'The engine publishes this as identifiability: identifiable, group_identifiable, non_identifiable or insufficient_evidence.'
      ),
      _glossaryTerm(
        'Estimate (v3)',
        'The engine’s current estimate for one device or circuit, with the evidence behind it. The panel shows it as published.',
        'Version 3 estimate format: status, bounds, identifiability and confidence components.'
      ),
      _glossaryTerm(
        'Bounds',
        'The lowest and highest watts the engine can honestly give for a load. A wide range means the value is less certain; “upper bound unknown” means no ceiling has been learned yet.',
        'Published by the engine as a lower and upper bound around the estimate.'
      ),
      _glossaryTerm(
        'Matrix cell',
        'One pairing of one load with one reader. A filled cell says that reader observes that load; an empty cell means no observation has been matched yet.',
        'The Matrix tab lays rows (loads) against columns (readers) to make these pairings visible.'
      ),
      _glossaryTerm(
        'Phase could not be determined',
        'A reader’s data quality report says the engine cannot tell which electrical leg (phase) that circuit is on yet. This is a warning about the reading, not a wrong value.',
        'Published in Data quality as the phase_unknown issue code.'
      ),
      _glossaryTerm(
        'Not yet an estimate',
        'There is no honest per-device watt for this load yet: either it shares a circuit with other loads or there is not enough evidence so far. No number is shown instead of a guess.',
        'The engine publishes the reason in unavailable_reason and identifiability.'
      ),
      _glossaryTerm(
        'CT (current transformer) or reader',
        'A clamp or smart plug that measures the power on one electrical point. A circuit CT measures a whole circuit; a panel-feed CT measures the main supply; a smart plug measures the one device plugged into it.',
        'Published as an endpoint with kind ct or smart_plug and a scope of panel_feed, circuit or single_subject.'
      ),
      _glossaryTerm(
        'Provisional',
        'A link between two parts of the topology that the engine believes from the evidence but has not frozen. It is used for inference and can still change as new readings arrive; a structural link is the frozen kind.',
        'Published as lifecycle provisional (or candidate) on a topology edge; structural edges are the pinned, settled ones.'
      ),
      _glossaryTerm(
        'Stale reader',
        'A reader whose most recent reading is older than expected, so the engine will not treat it as current evidence. Data quality flags it; Topology lists the reader and whether it is reporting.',
        'Published as the stale_sample issue code with the reading age.'
      ),
      _glossaryTerm(
        'Shared lighting CT',
        'One CT that measures several lighting circuits together, so it sees their combined power rather than one light. The engine can only split it when the individual lights reveal themselves; until then the group keeps only a shared total.',
        'Published as a shared CT mapping with several loads on one reader; the loads are group_identifiable or non_identifiable until separated.'
      ),
      _glossaryTerm(
        'Group',
        'Several loads that share one reader and cannot be told apart yet. Only the group total has an honest number; each member is left without a per-device watt rather than given a guess.',
        'Published with a group_id and an identifiability of group_identifiable or non_identifiable.'
      ),
      _glossaryTerm(
        'Measured and estimated',
        'Measured means a reader directly reads that device’s own power (a smart plug, or a CT on its own circuit). Estimated means the engine separated it from a shared reader using models and events. The two are labelled differently everywhere.',
        'Published as status direct_measured versus model_estimated or inferred.'
      ),
      _glossaryTerm(
        'Unknown residual',
        'The part of the main reading that is not yet attributed to any known device. It is reported as its own total, never spread across devices, and can include unmapped or not-yet-learned loads.',
        'Published as unknown_w (with residual_w at the main reader) in the reconciliation payload.'
      ),
      _glossaryTerm(
        'Mapping and placement',
        'Placement says which circuit or panel a reader or device belongs to in the topology. Mapping says which device a matrix cell pairs with which reader. They are separate facts and have separate versions.',
        'Published as topology placements (topology version) and measurement-matrix cells (mapping version).'
      ),
      _glossaryTerm(
        'Confirm placement',
        'A user action that freezes one placement so discovery does not move it. The panel currently shows placements and links them to their circuits, but offers no place or confirm control on Devices; review them in Topology.',
        'Published as a pinned edge on the topology; candidate and provisional edges move until pinned.'
      ),
      _glossaryTerm(
        'Rejected: another load changed at the same time',
        'A confirmed event was thrown away for learning because something else switched on or off in the same moment, so the engine could not tell which load caused the change. This is normal in a busy home and is not an error.',
        'Published in rejection reasons as not_independent.'
      ),
      _glossaryTerm(
        'Rejected: did not match the learned model',
        'A change was expected to fit a device’s learned power model, but the measured watts did not match it closely enough, so the observation was not used for training.',
        'Published in rejection reasons as model_inconsistent.'
      ),
      _glossaryTerm(
        'Topology version',
        'The identity of the current set of panels, circuits and placements. When a placement changes, a new topology version is published; power models are versioned separately.',
        'Published as topo-N (version) and version_id; independent of the mapping version.'
      ),
    ]),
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

async function renderHelp(root, _signal) {
  const model = helpModel();
  root.append(
    el('div', { class: 'page-head' }, [
      el('div', {}, [
        el('h1', {}, model.heading),
        el('p', { class: 'lede' }, model.lede),
      ]),
    ])
  );
  root.append(...renderHelpBody());
}

export { renderHelp, helpModel, renderHelpBody };
