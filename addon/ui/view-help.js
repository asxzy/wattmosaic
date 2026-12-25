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

function _glossaryTerm(term, plain, tech = null) {
  return el('div', { class: 'help-term' }, [
    el('dt', {}, term),
    el('dd', {}, [
      el('p', {}, plain),
      tech ? el('p', { class: 'stat-hint help-tech' }, tech) : null,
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
    ]),
  ], {
    foot: 'Terms are shown as the engine publishes them, with a plain explanation first.',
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
