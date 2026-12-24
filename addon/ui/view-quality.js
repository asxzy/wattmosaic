/* ==========================================================================
   WattMosaic Engine panel — view-quality.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.
   ========================================================================== */

import { renderStatusBanner, statusBanner } from './reasons.js';
import { ago, badge, card, el, emptyState, get, kWh, label, percent, render, state, statusBadge, titleCase, watts } from './core.js';

/* --- Quality ---------------------------------------------------------- */

// One raw issue string from /quality is shaped like
//   "<channel>: <code> (<detail>)"
// e.g. "plug_2b1a...: stale_sample (age=237.7s)".  Split it so the code can
// stay available (title / Show codes) while the owner sees plain language.
const _ISSUE_RE = /^\s*([^:\s]+):\s*([a-z0-9_]+)\s*(?:\(([^)]*)\))?\s*$/i;

function issueParts(text) {
  const raw = String(text ?? '');
  const match = _ISSUE_RE.exec(raw);
  if (!match) {
    return { raw, channel: null, code: null, detail: '', label: raw };
  }
  const [, channel, code, detail] = match;
  return { raw, channel, code, detail: detail || '', label: humaniseIssue(raw) };
}

// A readable age from a seconds value, used by the stale_sample humanisation:
// under a minute "Ns ago", under an hour "N min ago", otherwise "Nh ago".
function _ageText(seconds) {
  const s = Number(seconds);
  if (!Number.isFinite(s) || s < 0) return null;
  if (s < 60) return `${Math.round(s)}s ago`;
  const mins = Math.round(s / 60);
  if (mins < 60) return `${mins} min ago`;
  const hours = Math.round(mins / 60);
  if (hours < 48) return `${hours}h ago`;
  return `${Math.round(hours / 24)}d ago`;
}

// Humanise one issue string.  Known codes get plain English; any other code
// falls back to a title-cased form of the code so underscores never leak into
// the primary label.  The raw string stays available via issueParts().raw.
function humaniseIssue(text) {
  const raw = String(text ?? '');
  const match = _ISSUE_RE.exec(raw);
  if (!match) return raw;
  const code = String(match[2] || '').toLowerCase();
  const detail = match[3] || '';
  if (code === 'stale_sample') {
    const ageMatch = /age\s*=\s*([0-9.]+)\s*s/i.exec(detail);
    const age = ageMatch ? _ageText(Number(ageMatch[1])) : null;
    return age ? `Stale sample (last seen ${age})` : 'Stale sample';
  }
  if (code === 'missing_sample') return 'No sample in the window';
  if (code === 'phase_unknown') return 'Phase unknown';
  return titleCase(code.replace(/_/g, ' '));
}

// The raw technical code (e.g. "stale_sample") from an issue string.
function issueCode(text) {
  const parts = issueParts(text);
  return parts.code || null;
}

// One issue row: humanised label, raw code in the title attribute, and the
// full raw string as secondary <code> text when "Show codes" is on.
function _issueRow(text, showCodes) {
  const parts = issueParts(text);
  return el('div', { class: 'issue' }, [
    el('span', { class: 'sev', 'aria-hidden': 'true' }),
    el('div', { class: 'txt' }, [
      el('span', { class: 'issue-label', title: parts.raw }, parts.label),
      showCodes
        ? el('code', { class: 'issue-code', title: parts.raw }, parts.raw)
        : null,
    ]),
  ]);
}

function qualityIssuesCard(issues, showCodes) {
  const list = Array.isArray(issues) ? issues : [];
  const show = showCodes === undefined ? Boolean(state.qualityShowCodes) : Boolean(showCodes);
  const toggle = el('button', {
    class: `btn btn-sm ${show ? 'btn-primary' : 'btn-ghost'}`,
    type: 'button',
    'aria-pressed': show ? 'true' : 'false',
    title: show ? 'Hide technical issue codes' : 'Show technical issue codes',
    onclick: () => { state.qualityShowCodes = !show; render(); },
  }, show ? 'Hide codes' : 'Show codes');
  return card(
    'Issues',
    [
      list.length
        ? el('div', {}, list.map((text) => _issueRow(text, show)))
        : el('p', { class: 'stat-hint' }, 'The engine reported no data-quality issues.'),
    ],
    {
      flush: true,
      actions: [toggle],
      foot: 'Issues are deduplicated by the engine, one per cluster. Turn on Show codes to see the engine’s raw code.',
    }
  );
}

// Build the score dial and its audited-count line from a /quality report.
// The count is honest about the coverage gap: "measured this cycle" counts
// channels that published a numeric value in the window; readers with no
// sample at all still contribute to the audited total and are named in the
// footnote.
function qualityScoreCard(report) {
  const data = report || {};
  const score = Number(data.overall_score);
  const tone = score >= 0.85 ? 'ok' : score >= 0.6 ? 'warn' : 'bad';
  const channels = Object.values(data.channels || {});
  const issues = Array.isArray(data.issues) ? data.issues : [];
  const measured = channels.filter((ch) =>
    ch && ((ch.value_w !== null && ch.value_w !== undefined)
      || (ch.value_kwh !== null && ch.value_kwh !== undefined))).length;
  const line = `${channels.length} channels audited (${measured} measured this cycle) · score ${percent(score, 0)} · ${ago(data.timestamp)}`;
  return el('section', { class: 'card', style: 'margin-bottom:16px' }, [
    el('div', { class: 'card-body' }, [
      el('div', { class: 'score-dial' }, [
        el('div', {
          class: 'dial',
          style: `--v:${Number.isFinite(score) ? Math.round(score * 100) : 0};--tone:var(--${tone})`,
          role: 'img',
          'aria-label': `Overall data quality ${percent(score, 0)}`,
        }, el('span', { class: 'n' }, percent(score, 0))),
        el('div', {}, [
          el('h2', {}, 'Overall channel health'),
          el('p', { class: 'stat-hint' }, line),
          el('div', { style: 'display:flex;gap:8px;margin-top:10px;flex-wrap:wrap' }, [
            statusBadge(score >= 0.85 ? 'good' : score >= 0.6 ? 'degraded' : 'bad'),
            issues.length ? badge(`${issues.length} open issues`, 'warn') : badge('No issues', 'ok'),
          ]),
        ]),
      ]),
    ]),
    el('div', { class: 'card-foot' },
      'Audits every configured reader, including readers with no sample in the window. The Overview stat is the latest snapshot score; the channel audit here counts stale and missing readers.'),
  ]);
}

async function renderQuality(root, signal) {
  const report = await get('/quality', signal);
  if (signal.aborted) return;

  root.append(
    el('div', { class: 'page-head' }, [
      el('div', {}, [
        el('h1', {}, 'Data quality'),
        el('p', { class: 'lede' },
          'Per-channel health and the concrete problems the engine found. A low score is information, not a failure.'),
      ]),
      el('div', { class: 'head-actions' }, [
        el('button', { class: 'btn', type: 'button', onclick: () => render() }, 'Re-evaluate view'),
      ]),
    ])
  );

  const banner = renderStatusBanner(statusBanner(null, null, null, report, null));
  if (banner) root.append(banner);

  const channels = Object.entries(report.channels || {});
  const issues = report.issues || [];

  root.append(qualityScoreCard(report));

  root.append(
    el('div', { class: 'grid cols-2' }, [
      qualityIssuesCard(issues),
      qualityChannelsCard(channels),
    ])
  );
}

function qualityChannelsCard(channels) {
  const filter = state.qualityFilter;
  const visible = channels.filter(([, ch]) => {
    if (filter === 'all') return true;
    const status = String(ch.status || '').toLowerCase();
    if (filter === 'issues') return (ch.issues || []).length > 0;
    return status === filter;
  });

  const filterBar = el('div', { class: 'segmented', role: 'group', 'aria-label': 'Filter channels' },
    [['all', 'All'], ['good', 'Good'], ['degraded', 'Degraded'], ['issues', 'With issues']].map(([key, text]) =>
      el('button', {
        type: 'button',
        'aria-pressed': String(filter === key),
        onclick: () => { state.qualityFilter = key; render(); },
      }, text)
    ));

  return el('section', { class: 'card' }, [
    el('div', { class: 'card-head' }, [
      el('h2', {}, 'Channels'),
      el('span', { class: 'spacer' }),
      filterBar,
    ]),
    el('div', { class: 'card-body flush' },
      visible.length
        ? visible.map(([name, ch]) => qualityChannelRow(name, ch))
        : emptyState('No channels match', 'Change the filter to see the evaluated channels.')),
  ]);
}

function qualityChannelRow(name, ch) {
  const issues = ch.issues || [];
  const show = Boolean(state.qualityShowCodes);
  const value =
    ch.value_kwh !== null && ch.value_kwh !== undefined
      ? kWh(ch.value_kwh)
      : ch.value_w !== null && ch.value_w !== undefined
        ? watts(ch.value_w)
        : '—';
  const detail = issues.length
    ? el('div', { class: 'qc-detail' }, issues.map((text) => {
        const parts = issueParts(text);
        return el('span', { class: 'qc-issue', title: parts.raw }, [
          parts.label,
          show ? el('code', { class: 'issue-code' }, parts.raw) : null,
        ]);
      }))
    : null;
  return el('div', { class: 'qchannel' }, [
    el('div', { class: 'qc-head' }, [
      el('span', { class: 'qc-name' }, name),
      statusBadge(ch.status),
      ch.domain ? badge(String(ch.domain), 'mute') : null,
      el('span', { class: 'spacer' }),
      el('span', { class: 'stat-hint' }, value),
      el('span', { style: 'min-width:52px;text-align:right;font-variant-numeric:tabular-nums;font-weight:600' },
        percent(ch.score, 0)),
    ]),
    detail,
    ch.repeated ? el('div', { class: 'qc-detail' }, 'Repeated value: not counted as a new measurement.') : null,
  ]);
}

export {
  renderQuality,
  qualityScoreCard,
  qualityIssuesCard,
  qualityChannelsCard,
  qualityChannelRow,
  humaniseIssue,
  issueCode,
  issueParts
};
