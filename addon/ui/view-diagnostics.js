/* ==========================================================================
   WattMosaic Engine panel — view-diagnostics.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.
   ========================================================================== */

import { ago, api, badge, card, clear, copyWithFallback, describeError, duration, el, get, kv, label, notice, notify, num, percent, post, rawCaptureText, render, state, statusBadge, titleCase } from './core.js';
import { buildLabelMaps, displayLabel, labelCounts } from './labels.js';
import { eventEvidenceCard, suspectedChangesCard } from './view-devices.js';
import { effectiveLearningState, haConnected, persistedObservationSummary, renderStatusBanner, statusBanner } from './reasons.js';

/* --- Diagnostics ------------------------------------------------------ */

function _readinessSubjects(readiness) {
  return (readiness && Array.isArray(readiness.subjects)) ? readiness.subjects : [];
}

// A subject id rendered as a plain device name.  The raw id stays available
// in the row/link title and behind the Raw IDs toggle; when no label map is
// supplied (unit callers), fall back to readable words, never a raw id.
function _subjectName(subjectId, maps = null) {
  const raw = String(subjectId || '');
  if (!raw) return 'subject';
  if (maps) {
    const label = displayLabel('device', raw, maps, {
      duplicates: maps.counts || labelCounts(maps),
    });
    if (label && label !== raw) return label;
  }
  const words = raw.replace(/^dev_auto_/, '').replace(/[_-]+/g, ' ').trim();
  return words ? titleCase(words) : raw;
}

function _rawIdSpan(raw) {
  const value = String(raw || '');
  const shown = Boolean(state && state.matrix && state.matrix.showRawIds);
  // Raw engine ids never sit in a title while Raw IDs is off; with Raw IDs on
  // the title keeps the id auditable even where the text is styled compactly.
  return el('span', { class: 'raw-id', title: shown ? value : null, hidden: !shown }, value);
}

function _readinessEntry(subject, required, maps = null) {
  const e = (subject && typeof subject === 'object') ? subject : {};
  const subjectId = String(e.subject_id || 'subject');
  const name = _subjectName(subjectId, maps);
  const independent = Number(e.independent_events || 0);
  const need = Number(e.required_events || required);
  const reason = e.reason ? String(e.reason) : null;
  let suffix = '';
  if (e.blocked_by_validation === true) {
    suffix = ` (failed validation: ${reason || 'blocked_by_validation'})`;
  } else if (e.has_active_model === true) {
    suffix = ' (active model)';
  }
  return `${name} ${independent}/${need}${suffix}`;
}

// One honest sentence for learning progress: active models first (by plain
// device name and version), then every subject still awaiting / blocked /
// ready for the promotion gate.  It never says "No model version yet" while an
// active model exists, never truncates the awaiting list, never prints a raw
// subject id, and leaves the persisted-observation sentence to the banner so
// the page does not repeat it.
function promotionReadinessSentence(learning, options = null) {
  const opts = (options && typeof options === 'object') ? options : {};
  const maps = opts.maps || null;
  const models = opts.models && typeof opts.models === 'object' ? opts.models : null;
  const readiness = (learning && learning.promotion_readiness
    && typeof learning.promotion_readiness === 'object')
    ? learning.promotion_readiness : null;
  const subjects = readiness ? _readinessSubjects(readiness) : [];

  // Active models from the diagnostics bundle when present (name + version),
  // otherwise from the readiness subject that carries has_active_model.
  const active = [];
  const modelDevices = (models && models.devices && typeof models.devices === 'object')
    ? models.devices : null;
  if (modelDevices) {
    for (const [id, model] of Object.entries(modelDevices)) {
      const m = (model && typeof model === 'object') ? model : {};
      const status = String(m.status || '').toLowerCase();
      if (status && status !== 'active') continue;
      const name = _subjectName(id, maps);
      const version = m.version !== undefined && m.version !== null ? ` (v${m.version})` : '';
      active.push(`${name}${version}`);
    }
  }
  if (!active.length) {
    for (const s of subjects) {
      if (s && typeof s === 'object' && s.has_active_model === true) {
        active.push(_subjectName(s.subject_id, maps));
      }
    }
  }
  const declaredActive = Number(learning && learning.active_model_count);
  const modelsCount = Number(models && models.count);
  const activeCount = active.length
    || (Number.isFinite(declaredActive) && declaredActive > 0 ? declaredActive : 0)
    || (Number.isFinite(modelsCount) && modelsCount > 0 ? modelsCount : 0);
  let activeLead = null;
  if (active.length) {
    const listed = active.slice();
    // If the count exceeds the names we have, say how many are known by name
    // rather than inventing names.
    const suffix = activeCount > listed.length ? ` and ${activeCount - listed.length} more` : '';
    activeLead = `${activeCount > listed.length ? activeCount : listed.length} model`
      + `${(activeCount > listed.length ? activeCount : listed.length) === 1 ? '' : 's'} active: `
      + `${listed.join(', ')}${suffix}.`;
  } else if (activeCount > 0) {
    activeLead = `${activeCount} model${activeCount === 1 ? '' : 's'} active.`;
  }

  if (!readiness || readiness.available !== true) return activeLead;
  const required = Number(readiness.required_events || 5);
  const blockedSubjects = subjects.filter((s) => s && typeof s === 'object'
    && s.blocked_by_validation === true && !s.has_active_model);
  const awaitingSubjects = subjects.filter((s) => s && typeof s === 'object'
    && !s.has_active_model && !s.blocked_by_validation && s.ready !== true);
  const readySubjects = subjects.filter((s) => s && typeof s === 'object'
    && !s.has_active_model && s.ready === true && !s.blocked_by_validation);
  const countOr = (value, fallback) => (
    typeof value === 'number' && Number.isFinite(value) ? value : fallback);
  const awaiting = countOr(readiness.awaiting_count, awaitingSubjects.length);
  const blocked = countOr(readiness.blocked_count, blockedSubjects.length);
  const ready = countOr(readiness.ready_count, readySubjects.length);
  const parts = [];
  if (awaiting > 0) {
    const listed = awaitingSubjects.length ? awaitingSubjects : subjects;
    const top = listed.map((s) => _readinessEntry(s, required, maps)).join(', ');
    parts.push(`${awaiting} load${awaiting === 1 ? ' is' : 's are'} still learning — each needs `
      + `${required} confirmed on/off changes (separate from other loads changing at the same time) `
      + `before it gets a model: ${top}`);
  }
  if (blocked > 0) {
    const listed = blockedSubjects
      .map((s) => _readinessEntry(s, required, maps)).join(', ');
    parts.push(`${blocked} load${blocked === 1 ? '' : 's'} reached ${required} confirmed `
      + `on/off changes but failed validation${listed ? ` (${listed})` : ''}`);
  }
  if (ready > 0) {
    parts.push(`${ready} load${ready === 1 ? '' : 's'} reached ${required} confirmed `
      + `on/off changes and ${ready === 1 ? 'is' : 'are'} waiting to be promoted`);
  }
  if (!parts.length) return activeLead;
  const body = parts.join('; ');
  const lead = activeLead ? `${activeLead} ${body}.` : `No model version yet: ${body}.`;
  // Honest scope for a stalled install: the readiness list only covers loads
  // with confirmed observations, and when the newest stored learning reading
  // is many hours older than the last inference run the counts above are
  // stale by that much.  Only shown when the caller supplies the live
  // inference timestamp (always the case in renderDiagnostics); synthetic and
  // fresh fixtures keep the exact earlier sentence.
  const newestRaw = (learning && (learning.newest_observation_at
    || (learning.persisted && learning.persisted.newest_observation_at))) || null;
  const runRaw = opts.inference_last_run_at || null;
  const newest = newestRaw ? Date.parse(String(newestRaw)) : NaN;
  const runAt = runRaw ? Date.parse(String(runRaw)) : NaN;
  const gapMs = Number.isFinite(newest) && Number.isFinite(runAt) ? runAt - newest : NaN;
  if (!Number.isFinite(gapMs) || gapMs <= 6 * 60 * 60 * 1000) return lead;
  const hours = Math.round(gapMs / (60 * 60 * 1000));
  const stamp = new Date(newest);
  const hh = String(stamp.getUTCHours()).padStart(2, '0');
  const mm = String(stamp.getUTCMinutes()).padStart(2, '0');
  const scope = 'Only loads with confirmed readings are listed here.';
  const stalled = `The newest stored learning reading is from ${hh}:${mm} UTC, `
    + `about ${hours} h before the last inference run.`;
  return `${lead} ${stalled} ${scope}`;
}

// Raw CT capture (ADR-0042) is described by the shared ``rawCaptureText`` in
// core.js: the Debug trace view shows the same setting, and one helper keeps
// the two surfaces from describing it differently.

// The Engine / Home Assistant header state across the three payloads.  Each
// source was sampled at a different instant: a healthy live /health does not
// erase a support bundle that already reported the engine degraded or Home
// Assistant reconnecting (dev.45), and a stale bundle claiming ok never hides
// a live degraded /health (dev.15).  Degraded and disconnected always win;
// only when every known source agrees healthy is the header ok/connected.
function diagnosticsHeaderState(report, health, status) {
  const rep = report && typeof report === 'object' ? report : {};
  const h = health && typeof health === 'object' ? health : {};
  const st = status && typeof status === 'object' ? status : {};
  const bundle = rep.engine_health && typeof rep.engine_health === 'object'
    ? rep.engine_health : {};
  const norm = (value) => String(value || '').trim().toLowerCase();
  const statuses = [bundle.status, h.status, st.status]
    .map(norm)
    .filter(Boolean);
  const degraded = statuses.find((value) => value !== 'ok');
  const known = [];
  if (typeof h.ha_connected === 'boolean') known.push(h.ha_connected);
  const healthState = norm((h.details && h.details.ha_state) || h.ha_state);
  if (healthState) {
    known.push(['connected', 'running', 'ok'].includes(healthState));
  }
  const ha = rep.home_assistant && typeof rep.home_assistant === 'object'
    ? rep.home_assistant : null;
  if (ha && typeof ha.connected === 'boolean') known.push(ha.connected);
  if (typeof st.ha_connected === 'boolean') known.push(st.ha_connected);
  return {
    status: degraded || 'ok',
    ha_connected: known.length ? known.every(Boolean) : true,
  };
}

async function renderDiagnostics(root, signal) {
  // Additive B4-UIb evidence payload: a /status without an audit bundle still
  // gets the full diagnostics view.  Contract 3.0 removed the legacy
  // isolation-verdict route with no replacement, so the event-evidence card
  // reads the diagnostics event log only.
  const [report, status, health, snapshot, matrix] = await Promise.all([
    get('/diagnostics', signal),
    get('/status', signal).catch(() => null),
    get('/health', signal).catch(() => null),
    // One shared snapshot count so the Diagnostics banner agrees with every
    // other tab (1 of 38, never 0 of 38 beside them).
    get('/snapshot', signal).catch(() => null),
    // Human device labels for the Learned models table and readiness copy.
    get('/matrix', signal).catch(() => null),
  ]);
  if (signal.aborted) return;
  const maps = buildLabelMaps(matrix, null);

  root.append(
    el('div', { class: 'page-head' }, [
      el('div', {}, [
        el('h1', {}, 'Diagnostics'),
        el('p', { class: 'lede' },
          'A redacted support bundle: what the engine is doing, what it rejected, and why. Safe to attach to an issue.'),
      ]),
      el('div', { class: 'head-actions' }, [
        el('button', { class: 'btn', type: 'button', onclick: () => render({ keepScroll: true }) }, 'Refresh'),
        el('button', { class: 'btn', type: 'button', onclick: () => downloadDiagnostics(report) }, 'Download JSON'),
        el('button', { class: 'btn btn-ghost', type: 'button', onclick: () => copyDiagnostics(report) }, 'Copy'),
      ]),
    ])
  );

  const banner = renderStatusBanner(statusBanner(health, status, snapshot, null, report));
  if (banner) root.append(banner);

  // The support bundle's ``engine_health`` block is generated with the report
  // and can be stale (dev.15: "Status OK / Learning Active" beside a degraded
  // /health and an HA-down banner).  Live /health and /status win; the bundle
  // fills fields the live endpoints do not carry.
  const bundleHealth = report.engine_health || {};
  const liveHealth = health || {};
  const liveStatus = status || {};
  const headerState = diagnosticsHeaderState(report, health, status);
  const engineHealth = {
    ...bundleHealth,
    ...(headerState.status ? { status: headerState.status } : {}),
    ...(liveHealth.engine_version ? { engine_version: liveHealth.engine_version } : {}),
    ...(liveHealth.contract_version ? { contract_version: liveHealth.contract_version } : {}),
    ...(liveHealth.uptime_seconds !== undefined ? { uptime_seconds: liveHealth.uptime_seconds } : {}),
    ...(liveHealth.inference_last_run_at !== undefined
      ? { inference_last_run_at: liveHealth.inference_last_run_at } : {}),
  };
  const statusLearning = liveStatus.learning && typeof liveStatus.learning === 'object'
    ? liveStatus.learning : null;
  const backendLearning = liveStatus.inference && liveStatus.inference.backend_status
    && liveStatus.inference.backend_status.learning_status;
  const healthLearning = liveHealth.details && liveHealth.details.learning_status;
  const liveLearning = [healthLearning, backendLearning, statusLearning]
    .filter((v) => v && typeof v === 'object')
    .reduce((acc, v) => ({ ...acc, ...v }), null);
  const learningSamples = liveLearning && liveLearning.samples_seen !== undefined
    ? Number(liveLearning.samples_seen)
    : null;
  const learningSummary = liveLearning && liveLearning.summary ? String(liveLearning.summary) : null;
  const liveConnected = haConnected(health, status, report);
  const haDownNow = liveConnected === false;
  const learningActiveNow = !haDownNow && (liveLearning && typeof liveLearning.active === 'boolean'
    ? liveLearning.active
    : Boolean(engineHealth.learning_active));
  const learningPersisted = liveLearning && typeof liveLearning.persisted === 'object'
    ? liveLearning.persisted : null;
  const persistedSummary = persistedObservationSummary(learningPersisted, learningSamples);
  const persistedUnavailable = Boolean(learningPersisted && learningPersisted.available === false);
  const models = report.models || {};
  const readinessSentence = promotionReadinessSentence(liveLearning, {
    maps,
    models,
    inference_last_run_at: engineHealth.inference_last_run_at,
  });
  const readiness = (liveLearning && liveLearning.promotion_readiness
    && typeof liveLearning.promotion_readiness === 'object')
    ? liveLearning.promotion_readiness : null;
  const hasActiveModel = Number(liveLearning && liveLearning.active_model_count) > 0
    || Number(models && models.count) > 0
    || Boolean(readiness && Array.isArray(readiness.subjects)
      && readiness.subjects.some((s) => s && typeof s === 'object' && s.has_active_model === true));
  const truthfulSummary = persistedSummary || (learningSummary
    && !/no sample has been offered yet|no sample has been offered/i.test(learningSummary)
    ? learningSummary : null)
    || (persistedUnavailable
      ? 'Persisted learning observations are unavailable; no learning history can be reported.'
      : null);
  const learningCell = learningActiveNow
    ? (readinessSentence
        ? [hasActiveModel
            ? badge('Active', 'ok', { dot: true })
            : badge('Still learning', 'info', { dot: true }), ` ${readinessSentence}`]
        : (learningSamples === 0
        ? (persistedSummary
            ? [effectiveLearningState(liveLearning) === 'blocked'
              ? badge('Blocked', 'warn', { dot: true })
              : badge('Active', 'ok', { dot: true }),
              ` ${persistedSummary}`]
            : [badge('Waiting for readings', 'info', { dot: true }),
               learningSummary && !persistedUnavailable
                 ? ` ${learningSummary}`
                 : ` ${truthfulSummary || 'Learning is running; no sample has been offered yet.'}`])
        : [badge('Active', 'ok', { dot: true })]))
    : [badge('Paused', 'mute', { dot: true })];
  const db = report.database || {};
  const cachedHa = report.home_assistant || {};
  const runtime = report.runtime || {};
  // The diagnostics support bundle is generated on demand and can carry a
  // cached ``home_assistant.connected:true`` while /health already reports the
  // live disconnection (dev.13 App), or the reverse (dev.45: the bundle says
  // reconnecting while an older /health still says connected).  The merged
  // state names either disagreement so the badge never claims Connected beside
  // a Reconnecting report.
  const haConnectedNow = headerState.ha_connected;
  const reportHaConnected = typeof cachedHa.connected === 'boolean'
    ? cachedHa.connected : null;
  const haStateNow = haConnectedNow
    ? (cachedHa.state || (liveConnected ? 'connected' : undefined))
    : (reportHaConnected === false && cachedHa.state && cachedHa.state !== 'connected'
      ? cachedHa.state : 'disconnected');

  // dev.51 item 4: the engine and contract versions come from /health; the
  // integration version is only known when the engine receives an additive
  // report from the integration.  Never fabricate one, and name a mismatch.
  const engineVersion = engineHealth.engine_version || (health && health.engine_version) || null;
  const integrationVersion = report.integration_version
    || (liveHealth && liveHealth.integration_version)
    || (bundleHealth && bundleHealth.integration_version) || null;
  const integrationNote = integrationVersion
    ? el('p', { class: 'stat-hint integration-version-note' },
        `Integration ${integrationVersion} · Engine ${engineVersion || 'unknown'}`
        + (engineVersion && String(integrationVersion) !== String(engineVersion)
          ? ` — mismatch: integration version ${integrationVersion} differs from engine version ${engineVersion}.`
          : ''))
    : el('p', { class: 'stat-hint integration-version-note' },
        'Integration version: not reported by Home Assistant to the engine');
  root.append(
    el('div', { class: 'grid cols-2', style: 'margin-bottom:16px' }, [
      card('Engine', [
        kv([
          ['Status', statusBadge(engineHealth.status)],
          ['Version', engineHealth.engine_version || '—'],
          ['Contract', (health && health.contract_version) || report.contract_version || '—'],
          ['Uptime', duration(engineHealth.uptime_seconds)],
          ['Learning', learningCell],
          ['Last inference', ago(engineHealth.inference_last_run_at)],
          ['Last successful cycle', ago(report.last_successful_processing_at)],
          ['Raw CT capture', rawCaptureText(engineHealth.raw_capture)],
          ['Generated', ago(report.generated_at)],
          ['Report generated', report.ok ? badge('Yes', 'ok') : badge('No', 'bad')],
        ]),
        integrationNote,
      ]),
      card('Home Assistant and storage', [
        kv([
          ['HA connected', haConnectedNow ? badge('Connected', 'ok', { dot: true }) : badge('Disconnected', 'warn', { dot: true })],
          ['HA state', label(haStateNow)],
          ['Last event', ago(cachedHa.last_event_at)],
          ['Reconnect attempt', String(cachedHa.reconnect_attempt ?? '—')],
          ['Database', !db.available
            ? badge('Not configured', 'mute')
            : db.healthy === true
              ? badge('Healthy', 'ok')
              : db.healthy === false
                ? badge('Unhealthy', 'bad')
                : badge('Unknown', 'mute')],
          ['Schema current', db.schema_current ? 'Yes' : 'No'],
          ['Models learned', models.count !== undefined && models.count !== null ? String(models.count) : (models.available === false ? '—' : '0')],
        ]),
      ]),
    ])
  );

  root.append(modelsTable(models, { maps }));
  const qualityChannels = (report.inference_quality && report.inference_quality.report
    && report.inference_quality.report.channels) || null;
  root.append(channelHealthCard(report.channels || {}, report.aligner || {}, qualityChannels, runtime));
  const coverage = endpointCoverageCard(report.endpoints);
  if (coverage) root.append(coverage);
  root.append(errorsCard(report.errors || {}));

  // Additive B4-UIb: suspected changes (from the status audit bundle and the
  // diagnostics event log) and the event evidence list (the event log).
  // All fields come from the payloads above.
  const suspected = suspectedChangesCard(status, report);
  if (suspected) root.append(suspected);
  const evidence = eventEvidenceCard(report, null);
  if (evidence) root.append(evidence);

  root.append(
    detailsPanel('Configuration (redacted)', [
      el('pre', { class: 'code' }, JSON.stringify(report.configuration || {}, null, 2)),
    ])
  );
  root.append(
    detailsPanel('Runtime counters', [
      el('pre', { class: 'code' }, JSON.stringify(runtime, null, 2)),
    ])
  );
  root.append(
    detailsPanel('Full support bundle', [
      el('p', { class: 'stat-hint', style: 'margin-bottom:10px' },
        'The complete response from /api/v1/diagnostics, already redacted by the engine.'),
      el('pre', { class: 'code' }, JSON.stringify(report, null, 2)),
    ])
  );

  // Destructive admin action lives at the bottom of Diagnostics, past the
  // read-only support data, so it cannot be reached by a stray click.
  root.append(resetDatabaseCard());
}

/* --- Database reset (destructive) -------------------------------------- */
/* RESET_UI_BLOCK_START */
//: A true fresh start wipes ALL app data.  The panel offers no other undo, so
//: the action is guarded twice: the control sits at the end of Diagnostics, and
//: the dialog requires the operator to TYPE ``RESET`` before confirm is enabled.
//: The engine takes a timestamped backup first and returns its path, which the
//: dialog shows on success.
const RESET_CONFIRM_WORD = 'RESET';

function resetDatabaseCard() {
  // Priya (dev.15): the destructive control sat expanded among ordinary
  // support data.  It stays on the page, but behind a closed native <details>
  // whose summary says plainly what is inside; the button and dialog ids are
  // unchanged so the typed-confirmation flow is identical once opened.
  return card(
    'Reset database',
    [
      el('details', { class: 'reset-disclosure' }, [
        el('summary', {}, 'Danger: Reset database — erases all app data (open to continue)'),
        el('div', { class: 'reset-disclosure-body' }, [
          notice(
            'Danger: this erases all app data',
            'Learned models, topology history, events, device state and configuration are all wiped. '
            + 'The engine writes a timestamped backup first; its path is shown after the reset.'
          ),
          el('div', { class: 'reset-card-actions' }, [
            el('button', {
              class: 'btn btn-danger',
              type: 'button',
              id: 'reset-db-button',
              onclick: openResetDatabaseDialog,
            }, 'Reset database'),
          ]),
        ]),
      ]),
    ],
    { foot: 'Destructive administrator action. A backup is created before any data is removed.' }
  );
}

function openResetDatabaseDialog() {
  // One dialog at a time — a second click on the card button is a no-op.
  if (document.getElementById('reset-db-dialog')) return null;

  const input = el('input', {
    class: 'reset-confirm-input',
    type: 'text',
    id: 'reset-db-confirm-input',
    autocomplete: 'off',
    placeholder: `Type ${RESET_CONFIRM_WORD}`,
    'aria-label': `Type ${RESET_CONFIRM_WORD} to confirm the reset`,
  });
  const confirmBtn = el('button', {
    class: 'btn btn-danger',
    type: 'button',
    id: 'reset-db-confirm',
    disabled: true,
    onclick: () => confirmResetDatabase(input, confirmBtn),
  }, 'Erase all data');
  const cancelBtn = el('button', {
    class: 'btn',
    type: 'button',
    id: 'reset-db-cancel',
    onclick: closeResetDatabaseDialog,
  }, 'Cancel');

  // Confirm stays disabled until the field holds the exact token.  A wrong
  // value (including trailing whitespace) never enables the destructive path.
  input.addEventListener('input', () => {
    confirmBtn.disabled = input.value !== RESET_CONFIRM_WORD;
  });

  const result = el('div', {
    class: 'reset-result',
    id: 'reset-db-dialog-result',
    role: 'status',
  });
  const dialog = el('dialog', { class: 'reset-dialog', id: 'reset-db-dialog' }, [
    el('h2', {}, 'Reset the database?'),
    notice(
      'This wipes ALL app data',
      'Every learned model, topology version, event, device record and saved setting is erased. '
      + 'This cannot be undone from the panel. A timestamped backup is created before anything is removed.'
    ),
    el('p', {}, `Type ${RESET_CONFIRM_WORD} to confirm:`),
    input,
    el('div', { class: 'reset-dialog-actions' }, [cancelBtn, confirmBtn]),
    result,
  ]);
  document.body.append(dialog);
  if (typeof dialog.showModal === 'function') dialog.showModal();
  else dialog.setAttribute('open', '');
  return dialog;
}

function closeResetDatabaseDialog() {
  const dialog = document.getElementById('reset-db-dialog');
  if (!dialog) return;
  if (typeof dialog.close === 'function') dialog.close();
  dialog.remove();
}

async function confirmResetDatabase(input, confirmBtn) {
  // Typed confirmation is mandatory even if a caller reaches this handler
  // directly (a disabled button is a visual guard, not the only one).
  if (!input || input.value !== RESET_CONFIRM_WORD) return;
  if (confirmBtn) confirmBtn.disabled = true;

  const result = document.getElementById('reset-db-dialog-result');
  const show = (node) => {
    if (!result) return;
    clear(result);
    result.append(node);
  };

  try {
    const data = await post('/commands/reset-db', { confirm: RESET_CONFIRM_WORD }) || {};
    const backup = data.backup_path || 'unknown';
    const schema = data.schema_version ?? '—';
    show(notice(
      'Database reset — backup created',
      `All app data was wiped. A timestamped backup was saved at ${backup}. `
      + `Schema version ${schema}. Reload to see the empty state.`,
      'ok'
    ));
    const done = el('button', {
      class: 'btn btn-primary',
      type: 'button',
      onclick: () => { closeResetDatabaseDialog(); render({ keepScroll: true }); },
    }, 'Reload panel');
    if (result) result.append(done);
  } catch (err) {
    show(notice('Reset failed', describeError(err), 'bad'));
    if (confirmBtn) confirmBtn.disabled = false;
  }
}
/* RESET_UI_BLOCK_END */

function modelsTable(models, options = null) {
  const opts = (options && typeof options === 'object') ? options : {};
  const maps = opts.maps || null;
  const devices = models.devices || {};
  const readiness = (models.promotion_readiness && typeof models.promotion_readiness === 'object')
    ? models.promotion_readiness : null;
  const noModelsReason = models.no_models_reason ? String(models.no_models_reason) : null;
  const showRawIds = Boolean(state && state.matrix && state.matrix.showRawIds);
  const rows = Object.entries(devices).map(([id, model]) => {
    const name = _subjectName(id, maps);
    const samples = model.sample_count === null || model.sample_count === undefined
      ? '—'
      : `${model.sample_count} sample${Number(model.sample_count) === 1 ? '' : 's'}`;
    return el('tr', {}, [
      el('td', { class: 'model-device', 'data-label': 'Device' }, [
        el('a', {
          class: 'model-device-link',
          href: `#/device/${encodeURIComponent(id)}`,
          // Plain name by default; the raw engine id only while Raw IDs is on.
          title: showRawIds ? id : name,
        }, name),
        _rawIdSpan(id),
      ]),
      el('td', { 'data-label': 'Type' }, titleCase(model.model_type || '—')),
      el('td', { class: 'num', 'data-label': 'Version' }, String(model.version ?? '—')),
      el('td', { 'data-label': 'Status' }, statusBadge(model.status)),
      el('td', { class: 'num', 'data-label': 'Samples' }, samples),
      el('td', { class: 'num', 'data-label': 'Confidence' }, model.confidence === null || model.confidence === undefined ? '—' : percent(model.confidence, 0)),
    ]);
  });
  return card(
    'Learned models',
    [
      rows.length
        ? el('div', { class: 'table-wrap' }, [
            el('table', { class: 'data models-table' }, [
              el('thead', {}, el('tr', {}, [
                el('th', {}, 'Device'),
                el('th', {}, 'Type'),
                el('th', { class: 'num' }, 'Version'),
                el('th', {}, 'Status'),
                el('th', { class: 'num' }, 'Samples'),
                el('th', { class: 'num' }, 'Confidence'),
              ])),
              el('tbody', {}, rows),
            ]),
          ])
        : el('div', {}, [
            el('p', { class: 'stat-hint' }, noModelsReason
              || 'No model has been learned yet. Learning needs repeated, validated cycles.'),
            ...(readiness && readiness.available === true && Array.isArray(readiness.subjects) && readiness.subjects.length
              ? [el('p', { class: 'stat-hint' }, `Still learning (${readiness.required_events ?? 5} confirmed on/off changes each): `
                  + readiness.subjects.map((s) => _readinessEntry(s, Number(readiness.required_events || 5), maps)).join(', ') + '.')]
              : []),
          ]),
    ],
    { flush: true }
  );
}

// dev.51 item 3: additive endpoint coverage summary from /diagnostics
// (``endpoints: {enabled, with_current_reading, stale_or_missing, missing}``).
// The older payloads do not carry it; the card is omitted rather than
// inventing counts from a different source.
const _ENDPOINT_REASON_TEXT = {
  sensor_missing: 'entity missing from Home Assistant',
  sensor_unavailable: 'entity unavailable in Home Assistant',
  sensor_unknown: 'entity unknown in Home Assistant',
  missing_sample: 'no sample in the interval',
};

// dev.53 E6: stale endpoint reasons (the sample exists but is not current).
const _ENDPOINT_STALE_REASON_TEXT = {
  stale_sample: 'stale sample',
  age_high: 'sample too old',
  repeated_sample: 'repeated sample',
  timestamp_skew: 'timestamp skew',
};

function _endpointRows(items, whyOf) {
  return items.map((item) => {
    const ep = item && typeof item === 'object' ? item : {};
    const id = ep.endpoint_id || ep.reader_id || ep.id || '';
    const name = ep.display_name || ep.label || id || 'endpoint';
    return el('tr', {}, [
      el('td', {}, [name, id ? el('span', {}, ' ', _rawIdSpan(id)) : null]),
      el('td', {}, whyOf(ep)),
    ]);
  });
}

function endpointCoverageCard(endpoints) {
  if (!endpoints || typeof endpoints !== 'object') return null;
  const enabled = Number(endpoints.enabled);
  if (!Number.isFinite(enabled) || enabled <= 0) return null;
  const withReading = Number.isFinite(Number(endpoints.with_current_reading))
    ? Number(endpoints.with_current_reading) : null;
  const staleOrMissing = Number.isFinite(Number(endpoints.stale_or_missing))
    ? Number(endpoints.stale_or_missing) : null;
  const missing = Array.isArray(endpoints.missing) ? endpoints.missing : [];
  // dev.53 E6: with_current_reading counts good+fresh only; stale and missing
  // are separate counts and stale endpoints are listed with their reason.
  const hasSplit = endpoints.stale !== undefined || endpoints.missing_count !== undefined
    || Array.isArray(endpoints.stale_endpoints);
  const staleCount = Number.isFinite(Number(endpoints.stale)) ? Number(endpoints.stale) : null;
  const missingCount = Number.isFinite(Number(endpoints.missing_count))
    ? Number(endpoints.missing_count) : missing.length;
  const staleList = Array.isArray(endpoints.stale_endpoints) ? endpoints.stale_endpoints : [];
  const parts = [`${enabled} enabled endpoints`];
  if (withReading !== null) parts.push(`${withReading} have a current reading`);
  if (hasSplit) {
    if (staleCount !== null) parts.push(`${staleCount} stale`);
    if (Number.isFinite(missingCount)) parts.push(`${missingCount} missing`);
  } else if (staleOrMissing !== null) {
    parts.push(`${staleOrMissing} stale or missing`);
  }
  const summary = parts.join(' · ');
  const reasonTextOf = (reason, fallback) => {
    const code = String(reason || '').trim();
    return _ENDPOINT_REASON_TEXT[code] || (code ? code.replace(/_/g, ' ') : fallback);
  };
  const staleRows = _endpointRows(staleList.slice(0, 60), (ep) => {
    const code = String(ep.reason || ep.code || '').trim();
    const reasonText = _ENDPOINT_STALE_REASON_TEXT[code]
      || (code ? code.replace(/_/g, ' ') : 'stale sample');
    const age = Number(ep.age_seconds);
    const ageText = Number.isFinite(age) && age >= 0
      ? ` (age ${age >= 3600 ? `${Math.round(age / 360) / 10} h` : (age >= 60 ? `${Math.round(age / 6) / 10} min` : `${Math.round(age)} s`)})`
      : '';
    return `stale: ${code ? code.replace(/_/g, ' ') : reasonText}${ageText}`;
  });
  const missingRows = _endpointRows(missing.slice(0, 60), (ep) =>
    reasonTextOf(ep.reason || ep.code, 'no current reading'));
  const tableFor = (title, rows) => el('div', { class: 'table-wrap' }, [
    el('div', { class: 'stat-label', style: 'margin:10px 0 4px' }, title),
    el('table', { class: 'data' }, [
      el('thead', {}, el('tr', {}, [
        el('th', {}, 'Endpoint'),
        el('th', {}, 'Why there is no current reading'),
      ])),
      el('tbody', {}, rows),
    ]),
  ]);
  const body = [el('p', { class: 'stat-hint', style: 'margin-bottom:10px' }, summary)];
  const hasAny = staleRows.length || missingRows.length;
  if (staleRows.length) body.push(tableFor('Stale endpoints (have a sample, not current)', staleRows));
  if (missingRows.length) body.push(tableFor('Missing endpoints (no current sample)', missingRows));
  if (!hasAny) body.push(el('p', { class: 'stat-hint' }, 'Every enabled endpoint has a current reading.'));
  return card('Endpoint coverage', body, { flush: true });
}

function channelHealthCard(channels, aligner, qualityChannels = null, runtime = null) {
  const entries = Object.entries(channels || {});
  const a = aligner && typeof aligner === 'object' ? aligner : {};
  const count = a.channels ?? entries.length;
  const hasSamples = a.samples !== undefined && a.samples !== null;
  // The aligner buffer can be empty while the quality audit has already
  // scored every configured channel.  Say both, or the page reads as "no
  // channels" beside a Data quality tab that shows 41 audited channels.
  const audited = qualityChannels && typeof qualityChannels === 'object'
    ? Object.values(qualityChannels) : [];
  const tally = {};
  for (const item of audited) {
    const st = String((item && typeof item === 'object' ? item.status : '') || 'unknown');
    tally[st] = (tally[st] || 0) + 1;
  }
  // dev.52 item 3: every status the audit can carry is tallied, and anything
  // left over is stated as "N other" so the parts always sum to the audited
  // count (30 good + 14 missing + 1 degraded = 45, never 44 of 45).
  const auditedParts = ['good', 'missing', 'stale', 'degraded', 'bad'].filter((k) => tally[k])
    .map((k) => `${tally[k]} ${k}`);
  const shown = auditedParts.reduce((acc, part) => acc + Number(part.split(' ')[0]), 0);
  const other = audited.length - shown;
  if (other > 0) auditedParts.push(`${other} other`);
  const auditedText = audited.length
    ? ` ${audited.length} channel${audited.length === 1 ? ' is' : 's are'} audited on the Data quality tab`
      + `${auditedParts.length ? `: ${auditedParts.join(', ')}` : ''}.`
    : '';
  // dev.51 item 3: an empty aligner buffer with samples flowing through the
  // runtime is not "no readings" — the aligner stats are simply not being fed
  // on this install path.  Say so instead of implying the channels are absent.
  const samplesIngested = runtime && typeof runtime === 'object'
    ? Number(runtime.samples_ingested) : NaN;
  const alignerUnfed = count === 0 && entries.length === 0
    && Number.isFinite(samplesIngested) && samplesIngested > 0;
  const plainBuffer = count > 0 || entries.length > 0
    ? `Reading channels buffered: ${count}${hasSamples ? ` · ${a.samples} samples held.` : '.'}`
    : (alignerUnfed
      ? `The event aligner stats are not being fed on this install path: the aligner holds 0 channels while ${samplesIngested} samples have been ingested.`
      : (audited.length
        ? 'The event aligner holds no reading channels right now.'
        : 'No reading channels have been buffered yet. Channel readings and their quality are on the Data quality tab.'));
  const plain = `${plainBuffer}${auditedText}`;
  const engineDetail = count > 0 || entries.length > 0 || alignerUnfed || (hasSamples && Number(a.samples) > 0)
    ? el('details', { class: 'panel' }, [
        el('summary', {}, 'Engine detail'),
        el('p', { class: 'stat-hint' },
          `Event-aligner channels (structural): ${count} tracked in the aligner`
          + (hasSamples ? ` · ${a.samples} samples buffered.` : '.')),
      ])
    : null;
  return card(
    'Channel health',
    [
      el('p', { class: 'stat-hint', style: 'margin-bottom:10px' }, plain),
      entries.length
        ? el('div', { class: 'table-wrap' }, [
            el('table', { class: 'data' }, [
              el('thead', {}, el('tr', {}, [
                el('th', {}, 'Channel'),
                el('th', { class: 'num' }, 'Samples'),
                el('th', { class: 'num' }, 'Median interval'),
                el('th', {}, 'Last update'),
                el('th', {}, 'Quality'),
              ])),
              el('tbody', {},
                entries.slice(0, 40).map(([name, info]) => {
                  const data = info && typeof info === 'object' ? info : {};
                  // The aligner reports ``quality`` / ``last_received_at`` and
                  // ``last_update_age_s``; there is no ``status`` or
                  // ``last_seen`` field, and inventing one showed a table of
                  // em dashes on every installation.
                  const quality = data.quality || (data.missing ? 'missing' : data.stale ? 'stale' : null);
                  const age = data.last_update_age_s;
                  return el('tr', {}, [
                    el('td', {}, name),
                    el('td', { class: 'num' }, String(data.sample_count ?? '—')),
                    el('td', { class: 'num' }, data.interval_median_s === null || data.interval_median_s === undefined ? '—' : `${num(data.interval_median_s, 1)} s`),
                    el('td', {}, age === null || age === undefined ? ago(data.last_received_at) : `${duration(age)} ago`),
                    el('td', {}, quality ? statusBadge(quality) : '—'),
                  ]);
                })),
            ]),
          ])
        : null,
      engineDetail,
    ].filter(Boolean),
    { flush: true }
  );
}

function errorsCard(errors) {
  const system = errors.recent_system_events || [];
  const quality = errors.recent_quality_events || [];
  const rows = [...system.map((row) => ({ ...row, kind: 'system' })), ...quality.map((row) => ({ ...row, kind: 'quality' }))]
    .sort((a, b) => String(b.timestamp || b.created_at || '').localeCompare(String(a.timestamp || a.created_at || '')))
    .slice(0, 25);

  return card(
    'Recent events',
    [
      rows.length
        ? el('div', { class: 'log-list' }, rows.map((row) => {
            const level = String(row.level || row.severity || 'info').toLowerCase();
            // System events carry ``category``; quality events carry ``code``
            // and ``channel_id``.
            const tag = row.category || row.code || row.kind;
            const where = row.channel_id ? ` (${row.channel_id})` : '';
            return el('div', { class: 'log-row' }, [
              el('span', { class: 'ts' }, ago(row.timestamp || row.created_at)),
              el('span', { class: 'lvl', dataset: { l: level } }, level.toUpperCase()),
              el('span', { class: 'msg' }, `${tag ? `[${tag}] ` : ''}${row.message || row.detail || JSON.stringify(row)}${where}`),
            ]);
          }))
        : el('p', { class: 'stat-hint' }, 'No recent system or quality events were recorded.'),
    ],
    { foot: 'Newest first, redacted by the engine before it leaves the process.' }
  );
}

function detailsPanel(title, body) {
  return el('details', { class: 'panel' }, [
    el('summary', {}, title),
    el('div', { class: 'panel-body' }, body),
  ]);
}

async function downloadDiagnostics(report) {
  const blob = new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const link = el('a', { href: url, download: 'wattmosaic-diagnostics.json' });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

async function copyDiagnostics(report) {
  return copyWithFallback(JSON.stringify(report, null, 2), {
    label: 'Diagnostics',
    sub: 'The redacted bundle is on the clipboard.',
  });
}

export {
  renderDiagnostics,
  diagnosticsHeaderState,
  RESET_CONFIRM_WORD,
  resetDatabaseCard,
  openResetDatabaseDialog,
  closeResetDatabaseDialog,
  confirmResetDatabase,
  promotionReadinessSentence,
  modelsTable,
  channelHealthCard,
  endpointCoverageCard,
  errorsCard,
  detailsPanel,
  downloadDiagnostics,
  copyDiagnostics
};
