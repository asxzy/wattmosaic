/* ==========================================================================
   WattMosaic Engine panel — main.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.
   ========================================================================== */

import { slots } from './slots.js';
import { applyRoute, el, get, hideBanner, notify, parseHash, pollTick, render, startPolling, state, stopPolling } from './core.js';
import { renderOverview } from './view-overview.js';
import { eventEvidenceCard, groupRangesCard, mappingMatrixCard, renderDevice, renderDevices, residualDecompositionCard, suspectedChangesCard, versionHistoryCard } from './view-devices.js';
import { renderEvents } from './view-events.js';
import { renderTopology, reviewTopologyEdges } from './view-topology.js';
import { discoverWindowSelect, runDiscovery, topologyDiscoverSlot, topologyLearningBanner } from './view-discover.js';
import { renderQuality } from './view-quality.js';
import { renderDiagnostics } from './view-diagnostics.js';
import { renderMatrix } from './view-matrix.js';
import { renderDebug } from './view-debug.js';
import { renderHelp } from './view-help.js';
import { matrixContext } from './matrix-model.js';

/* ---------------------------------------------------------------------- *
 * Wiring
 * ---------------------------------------------------------------------- */

function wire() {
  // dev.32 H1: the router owns the scroll position on every navigation
  // (including back/forward).  The browser's automatic scroll restoration
  // would otherwise put a history entry back at its old scroll offset after
  // applyRoute() has reset it to the top.
  try {
    if (typeof history !== 'undefined' && 'scrollRestoration' in history) {
      history.scrollRestoration = 'manual';
    }
  } catch {
    // History API unavailable in a reduced DOM.
  }
  window.addEventListener('hashchange', () => {
    applyRoute();
    if (state.view === 'overview') startPolling();
    else stopPolling();
  });

  // A data refresh is not a navigation: keep the current scroll position.
  document.getElementById('refresh')?.addEventListener('click', () => {
    render({ keepScroll: true });
    notify('Refreshed', 'Pulled the latest values from the engine.', 'ok');
  });

  document.getElementById('banner-retry')?.addEventListener('click', () => {
    hideBanner();
    render({ keepScroll: true });
  });

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) return;
    // Touch the API on *every* resume, not just the overview.  The ingress
    // session is renewed per request, so a tab hidden past the Supervisor's
    // 15-minute window comes back expired; probing here makes the 401 (and the
    // reload that fixes it) happen immediately instead of on the next click.
    if (state.view === 'overview') pollTick();
    else get('/health').catch(() => {});
  });

  // Escape returns to the section list from a detail page.
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && state.view === 'device') {
      location.hash = '#/devices';
    }
  });
}


// Register the cross-module slots.  This is the only place that writes them;
// doing it before boot() keeps core's view dispatch and the views' cross-calls
// working with an acyclic import graph.
Object.assign(slots, {
  renderOverview,
  renderDevices,
  renderEvents,
  renderDevice,
  renderTopology,
  renderQuality,
  renderDiagnostics,
  renderMatrix,
  renderDebug,
  renderHelp,
  residualDecompositionCard,
  mappingMatrixCard,
  groupRangesCard,
  versionHistoryCard,
  suspectedChangesCard,
  eventEvidenceCard,
  discoverWindowSelect,
  topologyDiscoverSlot,
  runDiscovery,
  topologyLearningBanner,
  reviewTopologyEdges,
});

function boot() {
  wire();
  applyRoute();
  // The overview is the only view that consumes the poll.  Starting it
  // unconditionally meant a cold load straight onto #/topology kept an 8 s
  // /health poll running behind a slow request, competing for the same
  // connection and delaying the first paint.
  if (state.view === 'overview') startPolling();
  else stopPolling();
  pollTick();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', boot, { once: true });
} else {
  boot();
}

// Export a couple of helpers for debugging from the browser console without
// exposing engine data through any other surface.
window.WattMosaicUI = Object.freeze({
  reload: () => render(),
  route: parseHash,
  // Matrix debug: inspect/toggle the tracing aids from the console.
  matrixDebug: {
    state: () => ({ ...state.matrix, trace: state.matrix.trace.slice() }),
    enable: (on = true) => { state.matrix.debug = Boolean(on); render(); },
    rawIds: (on = true) => { state.matrix.showRawIds = Boolean(on); render(); },
    filter: (text = '') => { state.matrix.filter = String(text); render(); },
    context: (mapping) => matrixContext(mapping, null),
  },
});

export {
  wire,
  boot
};
