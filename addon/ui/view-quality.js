/* ==========================================================================
   WattMosaic Engine panel — view-quality.js
   --------------------------------------------------------------------------
   Native ES module; relative imports only so the same file works at "/" and
   under /api/hassio_ingress/<token>/.  No build step, no network beyond origin.
   ========================================================================== */

import { estimateCounts, renderStatusBanner, statusBanner } from './reasons.js';
import { ago, badge, card, el, emptyState, get, kWh, label, percent, render, state, statusBadge, titleCase, watts } from './core.js';
import { buildLabelMaps, displayLabel } from './labels.js';

/* --- Quality ---------------------------------------------------------- */

// One raw issue string from /quality is shaped like
//   "<channel>: <code> (<detail>)"
// e.g. "plug_2b1a...: stale_sample (age=237.7s)".  Split it so the code can
// stay available behind Show codes while the owner sees plain language.
const _ISSUE_RE = /^\s*([^:\s]+):\s*([a-z0-9_]+)\s*(?:\(([^)]*)\))?\s*$/i;
// Engine-wide issues carry no leading channel: "no_channels_available (39 requested)".
const _ENGINE_ISSUE_RE = /^\s*([a-z0-9_]+)\s*(?:\(([^)]*)\))?\s*$/i;

function _parseIssue(text) {
  const raw = String(text ?? '');
  const match = _ISSUE_RE.exec(raw);
  if (match) {
    const [, channel, code, detail] = match;
    return { raw, channel, code, detail: detail || '' };
  }
  const engine = _ENGINE_ISSUE_RE.exec(raw);
  if (engine) {
    const [, code, detail] = engine;
    return { raw, channel: null, code, detail: detail || '' };
  }
  return { raw, channel: null, code: null, detail: '' };
}

// The plain-language label for a parsed issue (known codes get plain English;
// any other code falls back to a title-cased form so underscores never leak).
function _issueLabel(parts) {
  if (!parts.raw.trim()) return '';
  const code = String(parts.code || '').toLowerCase();
  const detail = parts.detail || '';
  if (!code) return parts.raw;
  if (code === 'stale_sample') {
    const ageMatch = /age\s*=\s*([0-9.]+)\s*s/i.exec(detail);
    const age = ageMatch ? _ageText(Number(ageMatch[1])) : null;
    return age ? `Stale sample (last seen ${age})` : 'Stale sample';
  }
  if (code === 'missing_sample') return 'No sample in the window';
  // P1-13: plain words instead of the terse jargon code label.
  if (code === 'phase_unknown') return 'Phase could not be determined';
  if (code === 'sensor_unavailable') return 'Sensor unavailable';
  if (code === 'sensor_missing') return 'Sensor entity missing from Home Assistant';
  if (code === 'sensor_unknown') return 'Sensor state unknown in Home Assistant';
  // Live engine code for a channel whose readings jump around (quality/engine.py
  // penalises health.noise_mad_w above the threshold as excessive_noise).
  if (code === 'excessive_noise') return 'Excessive noise';
  if (code === 'no_channels_available') return 'No channels available';
  return titleCase(code.replace(/_/g, ' '));
}

function issueParts(text) {
  const parsed = _parseIssue(text);
  return { ...parsed, label: _issueLabel(parsed) };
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
  return _issueLabel(_parseIssue(text));
}

// The raw technical code (e.g. "stale_sample") from an issue string.
function issueCode(text) {
  const parts = issueParts(text);
  return parts.code || null;
}

// Group raw issue strings by their issue code so forty identical
// "No sample in the window" entries become one row that names the affected
// channels.  Engine-wide issues (no leading channel, e.g.
// "no_channels_available (39 requested)") keep ``channels: []``.
function issueGroups(issues) {
  const list = Array.isArray(issues) ? issues : [];
  const byKey = new Map();
  const groups = [];
  for (const text of list) {
    if (text === null || text === undefined) continue;
    const parts = issueParts(String(text));
    // A stale_sample carries a per-channel age in its detail; group by the
    // humanised age ("4 min ago"), not the raw seconds, so channels reported
    // a few seconds apart still collapse into one row.
    const key = parts.code
      ? (parts.code === 'stale_sample' ? `${parts.code}|${parts.label}` : parts.code)
      : `other:${parts.label}`;
    let group = byKey.get(key);
    if (!group) {
      group = {
        code: parts.code,
        label: parts.label,
        detail: parts.detail,
        raw: parts.raw,
        count: 0,
        channels: [],
      };
      byKey.set(key, group);
      groups.push(group);
    }
    group.count += 1;
    if (parts.channel && !group.channels.includes(parts.channel)) {
      group.channels.push(parts.channel);
    }
  }
  return groups;
}

const _Q_CHANNELS_INLINE = 12;

// A readable fallback for a raw reader id when the Matrix/endpoint labels were
// unavailable (cold deep link with a pre-v3 engine, or a reader added after
// the cached matrix): never show an unreplaced `plug_<hex>` or
// `refoss_sub_panel_*` token as the primary name.  The raw id stays available
// as the row's secondary line and title.
function _humanChannelId(id) {
  const raw = String(id ?? '');
  if (!raw) return '';
  if (/^plug_/i.test(raw)) {
    const tail = raw.slice(raw.indexOf('_') + 1);
    return `Plug (${tail.slice(0, 4)}…)`;
  }
  if (/^pd_from_ha_/i.test(raw)) {
    return `Device (${raw.slice(raw.indexOf('_ha_') + 4, raw.indexOf('_ha_') + 8)}…)`;
  }
  const parts = raw.replace(/^ct_/i, '').split('_').filter(Boolean);
  if (!parts.length) return raw;
  return parts
    .map((word, index) => {
      if (index === 0) return `${word.charAt(0).toUpperCase()}${word.slice(1)}`;
      if (/^l[0-9]$/i.test(word)) return word.toUpperCase();
      if (/^ct[0-9]+$/i.test(word)) return word.toUpperCase();
      return word;
    })
    .join(' ');
}

// P1-13: quality rows audit raw reader values.  A strictly positive value
// that rounds to zero at the panel's 0.01 W precision is shown as below
// resolution instead of a misleading "0.00 W".  An exact zero measured
// reading (the live measured plug reports 0.0 W at 0.1 W resolution) is a
// real zero and renders at the panel's standard 0.01 W precision ("0.00 W",
// dev.69 item 461); absent values stay an em dash.
// A threshold or resolution can arrive as a float-noise artefact
// (0.0009999999999976694).  Read it as the decimal it represents: three
// decimals when a 1 mW / 3 mW scale is meant, two otherwise, never noise.
function _formatThreshold(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return '0.01';
  if (n >= 0.01) return '0.01';
  const milli = Math.round(n * 1000) / 1000;
  if (milli > 0 && milli < 0.01) return String(Number(milli.toFixed(3)));
  return '0.01';
}

function _qualityWatts(value, ch = null) {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  if (n === 0) return watts(0, 2);
  const resolution = Number(ch && ch.resolution_w);
  if (Math.abs(n) < 0.005) {
    const floor = Number.isFinite(resolution) && resolution > 0 ? resolution : 0.01;
    return `<${_formatThreshold(floor)} W`;
  }
  return watts(n, 2);
}

function _channelLookup(maps) {
  return (id) => {
    const raw = String(id);
    if (!maps) return _humanChannelId(raw);
    const human = displayLabel('reader', raw, maps, { duplicates: maps.counts });
    // displayLabel falls back to the raw id when the map has no entry; in that
    // case derive a readable fallback rather than leading with the token.
    return human && human !== raw ? human : _humanChannelId(raw);
  };
}

// P1-8: a plain next step beside each issue type, saying who or what can
// resolve it.  Only point at a control that exists: the reader list lives in
// Topology, phase has no editor yet, and unknown codes fall back to Help.
function _issueNextStep(code) {
  const c = String(code || '').toLowerCase();
  if (c === 'age_high') {
    return {
      text: "What to do: Check this reader's integration or cable — it has not reported recently. Open Topology to see the reader and its last reading.",
      href: '#/topology',
      linkText: 'Open Topology',
    };
  }
  if (c === 'phase_unknown') {
    return {
      text: 'What to do: Phase (electrical leg) is not known for this circuit; the engine still reads its power. There is no phase control in this panel yet.',
    };
  }
  if (c === 'missing_sample') {
    return {
      text: 'What to do: check readers in Topology — no sample arrived from this reader in the window.',
      href: '#/topology',
      linkText: 'Open Topology',
    };
  }
  if (c === 'sensor_unavailable') {
    return {
      text: 'What to do: check the sensor is powered and connected, then open Topology to confirm the reader.',
      href: '#/topology',
      linkText: 'Open Topology',
    };
  }
  if (c === 'sensor_missing' || c === 'sensor_unknown') {
    return {
      text: 'What to do: the endpoint’s Home Assistant entity is missing or unknown — check the entity name in the WattMosaic integration, then open Topology to confirm the reader.',
      href: '#/topology',
      linkText: 'Open Topology',
    };
  }
  if (c === 'stale_sample') {
    return {
      text: 'What to do: check the reader is online in Topology so it sends a fresh reading.',
      href: '#/topology',
      linkText: 'Open Topology',
    };
  }
  if (c === 'no_channels_available') {
    return {
      text: 'What to do: check the reader is online in Topology; none of the requested channels reported a value.',
      href: '#/topology',
      linkText: 'Open Topology',
    };
  }
  if (c === 'excessive_noise') {
    return {
      text: 'What to do: the reader’s readings jump around more than expected, often a loose CT clamp or electrical noise. The engine still reads its power but confidence is lower — open Topology to check the reader’s clamp and connection.',
      href: '#/topology',
      linkText: 'Open Topology',
      helpHref: '#/help?topic=excessive_noise',
      helpText: 'Help: Excessive noise',
    };
  }
  // Unknown code: never point at a Help entry that does not exist.  Say there
  // is no automatic fix and keep the channel in mind when reading confidence.
  return {
    text: 'What to do: no automatic fix — note this channel when reading confidence.',
  };
}

// Render a next step: a plain sentence plus, when the remedy points at a page
// that can act, a link to it.  Kept inside .next-step so the row stays one
// readable line for screen readers and tests.
function _nextStepNode(code) {
  const step = _issueNextStep(code);
  if (!step.href) return el('span', { class: 'next-step issue-next' }, step.text);
  const links = [el('a', { class: 'help-link', href: step.href }, step.linkText || 'Open')];
  if (step.helpHref) {
    links.push(' ', el('a', { class: 'help-link', href: step.helpHref }, step.helpText || 'Help'));
  }
  return el('span', { class: 'next-step issue-next' }, [step.text, ' ', ...links]);
}

// One grouped issue row: humanised label, the affected channels (humanised,
// bounded), and the representative raw string as secondary <code> text when
// "Show codes" is on.  Raw codes never appear in a title attribute.
function _issueRow(group, showCodes, nameOf) {
  const channels = Array.isArray(group.channels) ? group.channels : [];
  // P1-13: one channel is named with its count too ("· 1 channel"), so a
  // single-channel group such as Sensor unavailable never reads as if the
  // channel name were part of the label.
  let countText = '';
  if (group.count > 1) {
    countText = channels.length > 1 ? ` · ${channels.length} channels` : ` · ${group.count} reports`;
  } else if (channels.length === 1) {
    countText = ' · 1 channel';
  }
  const labelText = `${group.label}${countText}`;
  const names = channels.map((id) => nameOf(id));
  const unique = [...new Set(names)];
  const shown = unique.slice(0, _Q_CHANNELS_INLINE);
  const rest = unique.slice(_Q_CHANNELS_INLINE);
  const channelList = unique.length
    ? el('div', { class: 'issue-channels' }, [
        ...shown.map((name) => el('span', { class: 'issue-channel' }, name)),
        rest.length
          ? el('details', { class: 'issue-more' }, [
              el('summary', {}, `Show ${rest.length} more channel${rest.length === 1 ? '' : 's'}`),
              el('div', { class: 'issue-more-body' },
                rest.map((name) => el('span', { class: 'issue-channel' }, name))),
            ])
          : null,
      ])
    : null;
  return el('div', { class: 'issue' }, [
    el('span', { class: 'sev', 'aria-hidden': 'true' }),
    el('div', { class: 'txt' }, [
      el('span', { class: 'issue-label' }, labelText),
      _nextStepNode(group.code),
      channelList,
      showCodes
        ? el('code', { class: 'issue-code' }, group.raw)
        : null,
    ]),
  ]);
}

function qualityIssuesCard(issues, showCodes, maps = null, options = null) {
  const list = Array.isArray(issues) ? issues : [];
  const coverageNote = options && options.coverageNote ? String(options.coverageNote) : null;
  const show = showCodes === undefined ? Boolean(state.qualityShowCodes) : Boolean(showCodes);
  const groups = issueGroups(list);
  // Callers that only pass the report's issue strings (or mount the card
  // without the full view) still get the human labels when an earlier view
  // has already cached the matrix columns.
  const labelMaps = maps || (state.lastMatrix ? buildLabelMaps(state.lastMatrix, state.lastEndpoints || null) : null);
  const nameOf = _channelLookup(labelMaps);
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
      coverageNote
        ? el('p', { class: 'stat-hint quality-coverage-note' }, coverageNote)
        : null,
      !show
        ? el('p', { class: 'stat-hint' }, 'Raw channel ids are behind Show codes; channel names stay beside their measured value.')
        : null,
      groups.length
        ? el('div', {}, groups.map((group) => _issueRow(group, show, nameOf)))
        : el('p', { class: 'stat-hint' }, 'The engine reported no data-quality issues.'),
    ],
    {
      flush: true,
      actions: [toggle],
      foot: `${list.length} reported issue${list.length === 1 ? '' : 's'} grouped into ${groups.length || 0} type${groups.length === 1 ? '' : 's'}; each group names the channels affected. Turn on Show codes to see the engine’s raw code and the raw channel ids.`,
    }
  );
}

// Build the score dial and its audited-count line from a /quality report.
// The count is honest about the coverage gap: "measured this cycle" counts
// channels that published a numeric value in the window; readers with no
// sample at all still contribute to the audited total and are named in the
// footnote.
function qualityScoreCard(report, options = null) {
  const data = report || {};
  const haDown = Boolean(options && options.haDown);
  const endpointCounts = (options && options.endpointCounts) || _qualityEndpointCounts(data, options);
  const score = Number(data.overall_score);
  const tone = score >= 0.85 ? 'ok' : score >= 0.6 ? 'warn' : 'bad';
  const channels = Object.values(data.channels || {});
  const issues = Array.isArray(data.issues) ? data.issues : [];
  const hasValue = (ch) => Boolean(ch) && ((ch.value_w !== null && ch.value_w !== undefined)
    || (ch.value_kwh !== null && ch.value_kwh !== undefined));
  // dev.54 F9: a channel with a stored value is not necessarily a current
  // reading (a stale floor-heating channel holds value_w 0.0 with fresh false
  // and status stale).  Count a current reading separately when the channel
  // carries the status/fresh fields; older fixtures without them keep the
  // dev.51 value-based count.
  const hasStatus = channels.some((ch) => ch && (ch.fresh !== undefined || ch.status !== undefined));
  const isCurrent = (ch) => hasValue(ch)
    && String((ch && ch.status) || '').toLowerCase() !== 'missing'
    && String((ch && ch.status) || '').toLowerCase() !== 'stale'
    && (ch && ch.fresh !== undefined ? ch.fresh !== false : true);
  const storedValue = channels.filter((ch) => hasValue(ch)).length;
  const currentValue = hasStatus ? channels.filter(isCurrent).length : storedValue;
  // Legacy (non-additive) payloads score by "channels with a value"; the
  // additive branch (dev.51+) counts current readings separately.
  const measured = endpointCounts && endpointCounts.additive === true ? currentValue : storedValue;
  const missing = Math.max(0, channels.length - storedValue);
  let line = `${channels.length} channels audited (${measured} measured this cycle) · score ${percent(score, 0)} · ${ago(data.timestamp)}`;
  if (endpointCounts && endpointCounts.enabled > 0) {
    const unread = Math.max(0, endpointCounts.enabled - endpointCounts.withReading);
    if (endpointCounts.additive === true) {
      const split = [];
      if (endpointCounts.stale !== null && endpointCounts.stale !== undefined) {
        split.push(`${endpointCounts.stale} stale`);
      }
      if (endpointCounts.missing !== null && endpointCounts.missing !== undefined) {
        split.push(`${endpointCounts.missing} missing`);
      }
      // dev.54 F9: separate current readings from channels that merely hold
      // a stored value; a stale channel is never called "measured this cycle".
      const storedOnly = Math.max(0, storedValue - currentValue);
      const channelBits = [`${currentValue} with a current reading`];
      if (storedOnly > 0) channelBits.push(`${storedValue} with a stored value`);
      const channelLine = `${channels.length} channels audited (${channelBits.join(', ')}) · score ${percent(score, 0)} · ${ago(data.timestamp)}`;
      line = `${endpointCounts.withReading} of ${endpointCounts.enabled} enabled endpoints have a current reading`
        + `${split.length ? ` · ${split.join(' · ')}` : ''}`
        + `${!split.length && unread ? ` · ${unread} enabled endpoint${unread === 1 ? '' : 's'} have no current reading` : ''}`
        + ` · ${channelLine}`;
    } else {
      line = `${endpointCounts.audited} of ${endpointCounts.enabled} enabled endpoints are covered by the audit`
        + ` (${endpointCounts.withReading} have a current reading)`
        + `${unread ? ` · ${unread} enabled endpoint${unread === 1 ? '' : 's'} have no current reading` : ''}`
        + ` · ${line}`;
    }
  }
  // With Home Assistant disconnected the audit is the last reading, not live
  // data: say so beside the score so it never reads as the current state.
  const staleLine = haDown
    ? 'This score is based on the last reading before Home Assistant disconnected.'
    : null;
  // dev.51: the engine now scores every audited channel, including channels
  // with no value (missing scores 0 and lowers the overall score).  Older
  // payloads omitted missing channels from the mean.  Say which rule the
  // payload follows rather than carrying one stale sentence for both: the
  // additive endpoint counts are the dev.51 marker.
  const additiveCoverage = Boolean(endpointCounts && endpointCounts.additive === true);
  let explain;
  if (additiveCoverage) {
    if (!channels.length) {
      explain = 'No channels were audited this cycle.';
    } else if (storedValue === 0) {
      explain = 'No channel reported a value this cycle, so every audited channel scores 0 and the score is 0%; every channel is listed as an open issue below.';
    } else if (missing > 0) {
      explain = `The score is the mean of all ${channels.length} audited channels, including ${missing} channel${missing === 1 ? '' : 's'} with no value this cycle; a channel with no reading scores 0, so unread channels pull the score down.`;
    } else {
      explain = `The score is the mean of all ${channels.length} audited channels; every channel reported a value this cycle.`;
    }
  } else if (measured > 0) {
    // dev.50 and earlier: the mean covered only channels that published a
    // value; a channel with no sample was an open issue but outside the mean,
    // so a high score beside open issues was not a contradiction.
    explain = `The score is the mean of the ${measured} channels that reported a value this cycle; ${missing} channel${missing === 1 ? '' : 's'} with no value ${missing === 1 ? 'is' : 'are'} listed as open issues but ${missing === 1 ? 'is' : 'are'} not part of the score.`;
  } else {
    explain = 'No channel reported a value this cycle, so the score is 0%; every channel is listed as an open issue below.';
  }
  const coverage = endpointCounts && endpointCounts.enabled > 0
    ? (endpointCounts.additive === true
      ? (endpointCounts.stale !== null && endpointCounts.stale !== undefined) || (endpointCounts.missing !== null && endpointCounts.missing !== undefined)
        ? `Coverage: ${endpointCounts.withReading} of ${endpointCounts.enabled} enabled endpoints have a current reading`
          + `${endpointCounts.stale !== null && endpointCounts.stale !== undefined ? ` · ${endpointCounts.stale} stale` : ''}`
          + `${endpointCounts.missing !== null && endpointCounts.missing !== undefined ? ` · ${endpointCounts.missing} missing` : ''}`
          + `${endpointCounts.enabled - endpointCounts.withReading > 0 ? '; stale and missing endpoints are listed below.' : '.'}`
        : `Coverage: ${endpointCounts.withReading} of ${endpointCounts.enabled} enabled endpoints have a current reading`
          + `${endpointCounts.enabled - endpointCounts.withReading > 0
            ? `; ${endpointCounts.enabled - endpointCounts.withReading} enabled endpoint${endpointCounts.enabled - endpointCounts.withReading === 1 ? '' : 's'} have no current reading and are listed below.`
            : '.'}`
      : `Coverage: ${endpointCounts.audited} of ${endpointCounts.enabled} enabled endpoints appear in this audit`
        + `${endpointCounts.withReading < endpointCounts.audited ? `; ${endpointCounts.audited - endpointCounts.withReading} audited channel${endpointCounts.audited - endpointCounts.withReading === 1 ? '' : 's'} have no current reading` : ''}`
        + `${endpointCounts.enabled > endpointCounts.audited ? `; ${endpointCounts.enabled - endpointCounts.audited} enabled endpoint${endpointCounts.enabled - endpointCounts.audited === 1 ? '' : 's'} are not in this audit and are listed below` : ''}.`)
    : '';
  const channelAuditNote = additiveCoverage && endpointCounts
    ? (endpointCounts.audited >= endpointCounts.enabled
      ? `the channel audit here covers every enabled endpoint (${endpointCounts.audited} audited).`
      : `the channel audit here covers ${endpointCounts.audited} of ${endpointCounts.enabled} enabled endpoints.`)
    : 'the channel audit here counts only channels with a sample or a reported issue.';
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
          staleLine ? el('p', { class: 'stat-hint quality-ha-down' }, staleLine) : null,
          el('div', { style: 'display:flex;gap:8px;margin-top:10px;flex-wrap:wrap' }, [
            statusBadge(score >= 0.85 ? 'good' : score >= 0.6 ? 'degraded' : 'bad'),
            issues.length ? badge(`${issues.length} open issues`, 'warn') : badge('No issues', 'ok'),
          ]),
          el('p', { class: 'stat-hint score-explain' }, explain),
        ]),
      ]),
    ]),
    el('div', { class: 'card-foot' },
      `${coverage ? `${coverage} ` : ''}The Overview stat is the latest snapshot score; ${channelAuditNote} Values here are the raw reader readings the engine audited, not the engine’s published device estimate: a plug channel reading and its device estimate are two different published facts, not disagreeing views of one value.`),
  ]);
}

// dev.51: endpoint coverage counts from the payload when present, otherwise
// derived from /endpoints (enabled endpoints) and the channels that carry a
// reading.  Never claims all configured readers were audited.
function _finiteCount(value) {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function _qualityEndpointCounts(report, options = null) {
  const data = report || {};
  const opts = options && typeof options === 'object' ? options : {};
  const channelList = Object.values(data.channels || {});
  const hasValue = (ch) => Boolean(ch) && ((ch.value_w !== null && ch.value_w !== undefined)
    || (ch.value_kwh !== null && ch.value_kwh !== undefined));
  // Engine semantics (dev.51): an endpoint has a current sample when it has a
  // value AND its channel status is not `missing`.  A stale channel with a
  // value still counts (stale is a reported issue, not an unread endpoint).
  const isCurrent = (ch) => hasValue(ch) && String(ch.status || '').toLowerCase() !== 'missing';
  const audited = channelList.length;
  const derivedWithReading = channelList.filter(isCurrent).length;
  const reportedEnabled = _finiteCount(data.endpoints_enabled);
  const reportedWithSample = _finiteCount(data.endpoints_with_sample);
  const additive = reportedEnabled !== null || reportedWithSample !== null;
  const enabled = reportedEnabled !== null
    ? reportedEnabled
    : (opts.endpointIds && opts.endpointIds.size ? opts.endpointIds.size
      : (Array.isArray(opts.endpointList) ? opts.endpointList.filter((e) => !e || e.enabled !== false).length : 0));
  if (!enabled) return null;
  if (additive) {
    return {
      enabled,
      audited,
      withReading: reportedWithSample !== null ? reportedWithSample : derivedWithReading,
      stale: _finiteCount(data.endpoints_stale),
      missing: _finiteCount(data.endpoints_missing),
      additive: true,
    };
  }
  return { enabled, audited, withReading: derivedWithReading, additive: false };
}

// dev.51: enabled endpoints with no current reading that the audit channels
// do not already name: produced as ordinary issue strings with a reason
// derived from the endpoint payload (sensor_missing / sensor_unavailable /
// sensor_unknown / missing_sample), so the Issues card names them.
function _endpointCoverageIssues(report, options = null) {
  const data = report || {};
  const opts = options && typeof options === 'object' ? options : {};
  const list = Array.isArray(opts.endpointList) ? opts.endpointList : [];
  if (!list.length) return [];
  const channels = data.channels || {};
  const covered = new Set(Object.keys(channels).map(String));
  const issues = new Set((Array.isArray(data.issues) ? data.issues : []).map(String));
  const extra = [];
  for (const ep of list) {
    if (!ep || typeof ep !== 'object' || ep.enabled === false) continue;
    const id = String(ep.endpoint_id || ep.id || '');
    if (!id || covered.has(id)) continue;
    const ch = channels[id];
    if (ch && ((ch.value_w !== null && ch.value_w !== undefined)
      || (ch.value_kwh !== null && ch.value_kwh !== undefined))) continue;
    const rawReason = String(ep.unavailable_reason || ep.reason || ep.sensor_status || '').toLowerCase();
    let code = 'missing_sample';
    if (rawReason === 'sensor_missing' || rawReason === 'entity_missing' || rawReason === 'absent') code = 'sensor_missing';
    else if (rawReason === 'sensor_unknown' || rawReason === 'unknown') code = 'sensor_unknown';
    else if (rawReason === 'sensor_unavailable' || rawReason === 'unavailable') code = 'sensor_unavailable';
    else if (ep.entity_id && opts.entityReason && opts.entityReason(id)) code = opts.entityReason(id);
    const line = `${id}: ${code} (enabled endpoint has no current reading)`;
    if (!issues.has(line)) extra.push(line);
  }
  return extra;
}

async function renderQuality(root, signal) {
  qualityExpanded = false;
  // The channel/issue labels come from the Matrix column tree and the endpoint
  // display names, both already served by the engine; /quality alone carries
  // only raw ids.  If the Overview already cached /matrix this session, reuse
  // it instead of re-fetching; otherwise fetch both best-effort once so a cold
  // deep link onto #/quality still names readers instead of printing raw ids.
  const cachedMatrix = state.lastMatrix || null;
  const cachedEndpoints = state.lastEndpoints || null;
  const [report, matrix, endpoints, health, snapshot] = await Promise.all([
    get('/quality', signal),
    cachedMatrix ? Promise.resolve(cachedMatrix) : get('/matrix', signal).catch(() => null),
    cachedEndpoints ? Promise.resolve(cachedEndpoints) : get('/endpoints', signal).catch(() => null),
    get('/health', signal).catch(() => null),
    get('/snapshot', signal).catch(() => null),
  ]);
  if (signal.aborted) return;
  state.lastMatrix = matrix || cachedMatrix;
  state.lastEndpoints = endpoints || cachedEndpoints;
  const maps = (matrix || endpoints) ? buildLabelMaps(matrix, endpoints) : null;

  root.append(
    el('div', { class: 'page-head' }, [
      el('div', {}, [
        el('h1', {}, 'Data quality'),
        el('p', { class: 'lede' },
          'Per-channel health and the concrete problems the engine found. A low score is information, not a failure.'),
        el('p', { class: 'stat-hint' }, [
          'Each issue names what to do next; ',
          el('a', { class: 'help-link', href: '#/help' }, 'Help'),
          ' explains the terms in plain words.',
        ]),
      ]),
      el('div', { class: 'head-actions' }, [
        el('a', { class: 'btn btn-sm btn-ghost', href: '#/help' }, 'Help'),
        el('button', { class: 'btn', type: 'button', onclick: () => render({ keepScroll: true }) }, 'Re-evaluate view'),
      ]),
    ])
  );

  const banner = renderStatusBanner(statusBanner(health, null, snapshot, report, null));
  if (banner) root.append(banner);

  const channels = Object.entries(report.channels || {});
  const endpointList = Array.isArray(endpoints) ? endpoints
    : (endpoints && Array.isArray(endpoints.endpoints) ? endpoints.endpoints : []);
  const endpointIds = new Set(endpointList.filter((e) => e && e.enabled !== false)
    .map((e) => String(e.endpoint_id || e.id || '')).filter(Boolean));
  const endpointCounts = _qualityEndpointCounts(report, { endpointList, endpointIds });
  const coverageIssues = _endpointCoverageIssues(report, { endpointList });
  const issues = [...(Array.isArray(report.issues) ? report.issues : []), ...coverageIssues];

  // Home Assistant down: health.ha_connected:false or a degraded status with
  // a disconnected HA state.  No extra request is made for this.
  const haDown = Boolean(health && (
    health.ha_connected === false
    || (String(health.status || '').toLowerCase() === 'degraded'
      && String(health.details && health.details.ha_state || '').toLowerCase() === 'disconnected')
    || (health.details && health.details.ha_connected === false)
  ));
  root.append(qualityScoreCard(report, { haDown, endpointCounts }));

  // dev.50 and earlier: an enabled endpoint outside the audit is also unread;
  // add the audited channels that lack a reading so the count is honest.
  const missingCount = !endpointCounts ? 0
    : (endpointCounts.additive === true
      ? Math.max(0, endpointCounts.enabled - endpointCounts.withReading)
      : Math.max(0, (endpointCounts.enabled - endpointCounts.audited)
        + Math.max(0, endpointCounts.audited - endpointCounts.withReading)));
  const coverageNote = endpointCounts && missingCount > 0
    ? `${missingCount} enabled endpoint${missingCount === 1 ? '' : 's'} have no current reading; they are listed as issues below.`
    : null;
  root.append(
    el('div', { class: 'grid cols-2' }, [
      qualityIssuesCard(issues, undefined, maps, { coverageNote }),
      qualityChannelsCard(channels, maps),
    ])
  );
}

// On a phone the card stacked all 41 channel rows (~5,265 px).  The first
// QUALITY_BATCH rows paint visible; the rest stay in the DOM behind one 44 px
// reveal button (CSS hides the extra rows on a phone only, so desktop and
// find-in-page still reach every row).  Changing the filter re-renders and
// collapses the list again.
const QUALITY_BATCH = 10;
let qualityExpanded = false;

function qualityChannelsCard(channels, maps = null) {
  const labelMaps = maps || (state.lastMatrix ? buildLabelMaps(state.lastMatrix, state.lastEndpoints || null) : null);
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
    el('div', { class: `card-body flush${visible.length && !qualityExpanded ? ' quality-list-collapsed' : ''}` }, [
      ...(visible.length
        ? visible.map(([name, ch]) => qualityChannelRow(name, ch, labelMaps))
        : [emptyState('No channels match', 'Change the filter to see the evaluated channels.')]),
      ...(visible.length > QUALITY_BATCH && !qualityExpanded ? [
        el('button', {
          class: 'btn quality-more-btn',
          type: 'button',
          'aria-expanded': 'false',
          onclick: (event) => {
            qualityExpanded = true;
            const list = event.currentTarget.parentNode;
            if (list) list.className = 'card-body flush';
            event.currentTarget.setAttribute('aria-expanded', 'true');
            event.currentTarget.hidden = true;
          },
        }, `Show ${visible.length - QUALITY_BATCH} more channel${visible.length - QUALITY_BATCH === 1 ? '' : 's'}`),
      ] : []),
    ]),
  ]);
}

function qualityChannelRow(name, ch, maps = null) {
  const rawId = String(name ?? '');
  const labelMaps = maps || (state.lastMatrix ? buildLabelMaps(state.lastMatrix, state.lastEndpoints || null) : null);
  const human = _channelLookup(labelMaps)(rawId);
  const issues = ch.issues || [];
  const show = Boolean(state.qualityShowCodes);
  const value =
    ch.value_kwh !== null && ch.value_kwh !== undefined
      ? kWh(ch.value_kwh)
      : ch.value_w !== null && ch.value_w !== undefined
        ? _qualityWatts(ch.value_w, ch)
        : '—';
  const detail = issues.length
    ? el('div', { class: 'qc-detail' }, issues.map((text) => {
        const parts = issueParts(text);
        return el('span', { class: 'qc-issue' }, [
          parts.label,
          show ? el('code', { class: 'issue-code' }, parts.raw) : null,
        ]);
      }))
    : null;
  return el('div', { class: 'qchannel' }, [
    el('div', { class: 'qc-head' }, [
      el('span', { class: 'qc-name' }, human),
      // The raw channel id stays in the DOM for Show codes, never as ordinary
      // visible text under every row (and never in a title).
      human !== rawId ? el('span', { class: 'qc-raw', hidden: !show }, rawId) : null,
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
  issueParts,
  issueGroups
};
