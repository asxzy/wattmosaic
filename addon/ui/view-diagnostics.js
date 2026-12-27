/* ==========================================================================
   WattMosaic Engine panel — view-diagnostics.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.
   ========================================================================== */

import { ago, api, badge, card, clear, copyWithFallback, describeError, duration, el, get, kv, label, notice, notify, num, percent, post, rawCaptureText, render, state, statusBadge, titleCase } from './core.js';
import { eventEvidenceCard, suspectedChangesCard } from './view-devices.js';
import { effectiveLearningState, haConnected, persistedObservationSummary, renderStatusBanner, statusBanner } from './reasons.js';

/* --- Diagnostics ------------------------------------------------------ */

function _readinessSubjects(readiness) {
  return (readiness && Array.isArray(readiness.subjects)) ? readiness.subjects : [];
}

function _readinessEntry(subject, required) {
  const e = (subject && typeof subject === 'object') ? subject : {};
  const subjectId = String(e.subject_id || 'subject');
  const independent = Number(e.independent_events || 0);
  const need = Number(e.required_events || required);
  const reason = e.reason ? String(e.reason) : null;
  let suffix = '';
  if (e.blocked_by_validation === true) {
    suffix = ` (failed validation: ${reason || 'blocked_by_validation'})`;
  } else if (e.has_active_model === true) {
    suffix = ' (active model)';
  }
  return `${subjectId} ${independent}/${need}${suffix}`;
}

// One honest sentence for confirmed evidence with no promoted model yet.
// Mirrors the engine's ``_no_model_sentence``: a subject that reached the
// DEC-32 independent-event bar but failed validation is reported with its
// real validation reason and is never described as "awaiting" the gate.
function promotionReadinessSentence(learning) {
  const readiness = (learning && learning.promotion_readiness
    && typeof learning.promotion_readiness === 'object')
    ? learning.promotion_readiness : null;
  if (!readiness || readiness.available !== true) return null;
  const subjects = _readinessSubjects(readiness);
  if (!subjects.length) return null;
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
  if (awaiting <= 0 && blocked <= 0 && ready <= 0) return null;
  const parts = [];
  if (awaiting > 0) {
    const listed = awaitingSubjects.length ? awaitingSubjects : subjects;
    const top = listed.slice(0, 3).map((s) => _readinessEntry(s, required)).join(', ');
    parts.push(`${awaiting} subject${awaiting === 1 ? ' is' : 's are'} awaiting the promotion gate `
      + `(${required} independent confirmed events per subject; highest readiness: ${top})`);
  }
  if (blocked > 0) {
    const listed = blockedSubjects.slice(0, 3)
      .map((s) => _readinessEntry(s, required)).join(', ');
    parts.push(`${blocked} subject${blocked === 1 ? '' : 's'} reached ${required} independent `
      + `confirmed events but failed validation${listed ? ` (${listed})` : ''}`);
  }
  if (ready > 0) {
    parts.push(`${ready} subject${ready === 1 ? '' : 's'} reached ${required} independent `
      + 'confirmed events and pending promotion');
  }
  const total = Number(learning && learning.persisted && learning.persisted.total || 0);
  return `No model version yet: ${parts.join('; ')}.`
    + (total > 0 ? ` Learning has ${total} persisted observation${total === 1 ? '' : 's'}.` : '');
}

// Raw CT capture (ADR-0042) is described by the shared ``rawCaptureText`` in
// core.js: the Debug trace view shows the same setting, and one helper keeps
// the two surfaces from describing it differently.

async function renderDiagnostics(root, signal) {
  // Additive B4-UIb evidence payload: a /status without an audit bundle still
  // gets the full diagnostics view.  Contract 3.0 removed the legacy
  // isolation-verdict route with no replacement, so the event-evidence card
  // reads the diagnostics event log only.
  const [report, status, health, snapshot] = await Promise.all([
    get('/diagnostics', signal),
    get('/status', signal).catch(() => null),
    get('/health', signal).catch(() => null),
    // One shared snapshot count so the Diagnostics banner agrees with every
    // other tab (1 of 38, never 0 of 38 beside them).
    get('/snapshot', signal).catch(() => null),
  ]);
  if (signal.aborted) return;

  root.append(
    el('div', { class: 'page-head' }, [
      el('div', {}, [
        el('h1', {}, 'Diagnostics'),
        el('p', { class: 'lede' },
          'A redacted support bundle: what the engine is doing, what it rejected, and why. Safe to attach to an issue.'),
      ]),
      el('div', { class: 'head-actions' }, [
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
  const engineHealth = {
    ...bundleHealth,
    ...(liveHealth.status ? { status: liveHealth.status } : {}),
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
  const learningActiveNow = liveLearning && typeof liveLearning.active === 'boolean'
    ? liveLearning.active
    : Boolean(engineHealth.learning_active);
  const learningPersisted = liveLearning && typeof liveLearning.persisted === 'object'
    ? liveLearning.persisted : null;
  const persistedSummary = persistedObservationSummary(learningPersisted);
  const persistedUnavailable = Boolean(learningPersisted && learningPersisted.available === false);
  const readinessSentence = promotionReadinessSentence(liveLearning);
  const truthfulSummary = persistedSummary || (learningSummary
    && !/no sample has been offered yet|no sample has been offered/i.test(learningSummary)
    ? learningSummary : null)
    || (persistedUnavailable
      ? 'Persisted learning observations are unavailable; no learning history can be reported.'
      : null);
  const learningCell = learningActiveNow
    ? (readinessSentence
        ? [badge('Still learning', 'info', { dot: true }), ` ${readinessSentence}`]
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
  const models = report.models || {};
  // The diagnostics support bundle is generated on demand and can carry a
  // cached ``home_assistant.connected:true`` while /health already reports the
  // live disconnection (dev.13 App).  ``haConnected`` gives live health/status
  // precedence over the cached bundle so the badge never contradicts the banner.
  const liveConnected = haConnected(health, status, report);
  const haConnectedNow = liveConnected === null ? Boolean(cachedHa.connected) : liveConnected;
  const haStateNow = liveConnected === false
    ? (String((status && status.ha_connected === false ? cachedHa.state : null) || 'disconnected'))
    : cachedHa.state;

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

  root.append(modelsTable(models));
  root.append(channelHealthCard(report.channels || {}, report.aligner || {}));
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
      onclick: () => { closeResetDatabaseDialog(); render(); },
    }, 'Reload panel');
    if (result) result.append(done);
  } catch (err) {
    show(notice('Reset failed', describeError(err), 'bad'));
    if (confirmBtn) confirmBtn.disabled = false;
  }
}
/* RESET_UI_BLOCK_END */

function modelsTable(models) {
  const devices = models.devices || {};
  const readiness = (models.promotion_readiness && typeof models.promotion_readiness === 'object')
    ? models.promotion_readiness : null;
  const noModelsReason = models.no_models_reason ? String(models.no_models_reason) : null;
  const rows = Object.entries(devices).map(([id, model]) =>
    el('tr', {}, [
      el('td', {}, [el('a', { href: `#/device/${encodeURIComponent(id)}` }, id)]),
      el('td', {}, titleCase(model.model_type || '—')),
      el('td', { class: 'num' }, String(model.version ?? '—')),
      el('td', {}, statusBadge(model.status)),
      el('td', { class: 'num' }, String(model.sample_count ?? '—')),
      el('td', { class: 'num' }, model.confidence === null || model.confidence === undefined ? '—' : percent(model.confidence, 0)),
    ])
  );
  return card(
    'Learned models',
    [
      rows.length
        ? el('div', { class: 'table-wrap' }, [
            el('table', { class: 'data' }, [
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
              ? [el('p', { class: 'stat-hint' }, `Promotion readiness (${readiness.required_events ?? 5} independent confirmed events required per subject): `
                  + readiness.subjects.map((s) => _readinessEntry(s, Number(readiness.required_events || 5))).join(', ') + '.')]
              : []),
          ]),
    ],
    { flush: true }
  );
}

function channelHealthCard(channels, aligner) {
  const entries = Object.entries(channels);
  return card(
    'Channel health',
    [
      el('p', { class: 'stat-hint', style: 'margin-bottom:10px' },
        `Event-aligner channels (structural): ${aligner.channels ?? entries.length} tracked in the aligner`
        + (aligner.samples !== undefined ? ` · ${aligner.samples} samples buffered.` : '.')),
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
        : el('p', { class: 'stat-hint' }, 'No event-aligner channels are tracked yet. Data-quality channel health lives on the Data quality tab.'),
    ],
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
  RESET_CONFIRM_WORD,
  resetDatabaseCard,
  openResetDatabaseDialog,
  closeResetDatabaseDialog,
  confirmResetDatabase,
  promotionReadinessSentence,
  modelsTable,
  channelHealthCard,
  errorsCard,
  detailsPanel,
  downloadDiagnostics,
  copyDiagnostics
};
