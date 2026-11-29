#!/usr/bin/env node
/* Virtual Office server — plug-and-play mission control for Hermes agents.
 *
 * Probes each configured Hermes agent (read-only, via the bundled
 * collector/remote_probe.py over SSH, or locally when host is "localhost"),
 * merges the results into one live feed, and serves the board.
 *
 *   node server.js [--config config.json] [--port 3000]
 *
 * Routes:
 *   /             the board (index.html)
 *   /api/status   the live feed (JSON)
 *   /status.json  same feed, for static-dashboard compat
 *   /health       {ok, generated_at_utc, agents: {key: status}}
 *
 * Node >= 18, no dependencies. The feed carries operational metadata only:
 * gateway state, call/token/cost totals, recent model calls, session
 * counters, structured log events. No message content, no chat ids, no keys.
 */
'use strict';
const fs = require('fs');
const http = require('http');
const path = require('path');
const { spawn } = require('child_process');
const os = require('os');

const ROOT = __dirname;
const PROBE = path.join(ROOT, 'collector', 'remote_probe.py');
const STATUS_JSON = path.join(ROOT, 'status.json');

const DEFAULT_ZONES = ['Meja Kerja', 'Perpustakaan', 'Dev Room', 'Ruang Dokumen', 'Pantry'];
const DEFAULT_TOOL_ZONES = {
  terminal: 'Dev Room',
  web_search: 'Perpustakaan', web_extract: 'Perpustakaan',
  browse: 'Perpustakaan', fetch: 'Perpustakaan',
  read_file: 'Ruang Dokumen', write_file: 'Ruang Dokumen', edit: 'Ruang Dokumen',
  delegate_task: 'Meja Kerja',
};

function parseArgs() {
  const out = {};
  const argv = process.argv.slice(2);
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--config' && argv[i + 1]) out.config = argv[++i];
    else if (argv[i] === '--port' && argv[i + 1]) out.port = Number(argv[++i]);
  }
  return out;
}

function loadConfig() {
  const args = parseArgs();
  const configPath = args.config || path.join(ROOT, 'config.json');
  if (!fs.existsSync(configPath)) {
    console.error('config not found: ' + configPath);
    console.error('Copy config.json, set your agents, then run: node server.js');
    process.exit(1);
  }
  const cfg = JSON.parse(fs.readFileSync(configPath, 'utf8'));
  if (args.port) cfg.port = args.port;
  cfg.port = cfg.port || 3000;
  cfg.host = cfg.host || '0.0.0.0';
  cfg.pollIntervalSec = cfg.pollIntervalSec || 120;
  cfg.displayTzOffsetHours = (cfg.displayTzOffsetHours === undefined) ? 7 : cfg.displayTzOffsetHours;
  cfg.showCost = (cfg.showCost === undefined) ? true : cfg.showCost;
  cfg.agents = Array.isArray(cfg.agents) ? cfg.agents : [];
  cfg.zones = Array.isArray(cfg.zones) && cfg.zones.length ? cfg.zones : DEFAULT_ZONES;
  cfg.toolZones = Object.assign({}, DEFAULT_TOOL_ZONES, cfg.toolZones || {});
  return cfg;
}

const config = loadConfig();
if (!fs.existsSync(PROBE)) {
  console.error('probe script not found: ' + PROBE);
  process.exit(1);
}
const probeScript = fs.readFileSync(PROBE, 'utf8');

/* ---------- probe ---------- */

function runProbe(agent) {
  return new Promise((resolve) => {
    const local = !agent.host || agent.host === 'localhost';
    const cmd = local ? 'python3' : 'ssh';
    const args = local
      ? [PROBE, agent.key, agent.tz || 'UTC']
      : ['-F', path.join(os.homedir(), '.ssh', 'config'),
         agent.host, 'python3', '-', agent.key, agent.tz || 'UTC'];
    const child = spawn(cmd, args, { timeout: 70000 });
    let out = '', err = '';
    child.stdout.on('data', (d) => { out += d; });
    child.stderr.on('data', (d) => { err += d; });
    child.on('error', () => resolve({ ok: false, error: 'spawn failed: ' + cmd }));
    child.on('close', (code) => {
      const last = out.trim().split('\n').filter(Boolean).pop();
      try {
        resolve(JSON.parse(last));
      } catch (e) {
        resolve({ ok: false, error: 'probe output not JSON (exit ' + code + '): ' + (err || out).slice(0, 200) });
      }
    });
    if (!local) child.stdin.end(probeScript);
  });
}

/* ---------- feed assembly (mirrors collector/collect_status.py) ---------- */

function parseTs(s) {
  if (s === null || s === undefined) return null;
  if (typeof s === 'number') return Math.floor(s);
  const ms = Date.parse(String(s));
  return isNaN(ms) ? null : Math.floor(ms / 1000);
}

function fmtOffset(epoch, offsetHours) {
  const d = new Date((epoch + offsetHours * 3600) * 1000);
  const p = (n) => String(n).padStart(2, '0');
  const sign = offsetHours >= 0 ? '+' : '-';
  const abs = Math.abs(offsetHours);
  return d.getUTCFullYear() + '-' + p(d.getUTCMonth() + 1) + '-' + p(d.getUTCDate()) +
    'T' + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes()) + ':' + p(d.getUTCSeconds()) +
    sign + p(Math.floor(abs)) + ':' + p(Math.round((abs % 1) * 60));
}

function fmtCost(c) {
  const s = (Number(c) || 0).toFixed(4).replace(/0+$/, '').replace(/\.$/, '');
  return s === '' ? '0' : s;
}

function assemble(agent, data, now) {
  const base = {
    key: agent.key,
    display_name: agent.displayName || null,
    model_line: agent.modelLine || '',
  };
  if (!data || data.ok === false || typeof data !== 'object' || !('agent' in data)) {
    return Object.assign(base, { status: 'ERROR', error: 'probe failed: ' + ((data && data.error) || 'no data') });
  }
  data.key = agent.key;
  data.display_name = base.display_name;
  data.model_line = base.model_line;

  let last = null;
  (data.recent_calls || []).forEach((c) => {
    const e = parseTs(c.ts);
    if (e && (last === null || e > last)) last = e;
  });
  (data.events || []).forEach((ev) => {
    const e = ev.epoch;
    if (e && (last === null || e > last)) last = e;
  });
  data.last_activity_epoch = last;
  data.last_activity_wib = last !== null ? fmtOffset(last, config.displayTzOffsetHours) : null;
  data.last_activity_ago_s = last !== null ? now - last : null;

  const gw = data.gateway || {};
  let status;
  if (!gw.running) status = 'ERROR';
  else if (gw.telegram !== null && gw.telegram !== undefined && gw.telegram !== 'connected') status = 'ERROR';
  else if (last && now - last <= 300) status = 'WORKING';
  else status = 'IDLE';
  data.status = status;

  const toolCounts = {};
  (data.events || []).forEach((ev) => {
    const t = ev.tool || 'thinking';
    toolCounts[t] = (toolCounts[t] || 0) + 1;
  });
  data.tool_counts = toolCounts;

  const zones = {};
  config.zones.forEach((z) => { zones[z] = 0; });
  (data.events || []).forEach((ev) => {
    const e = ev.epoch;
    if (!e || e < now - 900) return;
    const zone = config.toolZones[ev.tool || ''] || config.zones[0];
    zones[zone] = (zones[zone] || 0) + 1;
  });
  if (status === 'IDLE' && Object.values(zones).reduce((a, b) => a + b, 0) === 0) {
    const pantry = config.zones.includes('Pantry') ? 'Pantry' : config.zones[config.zones.length - 1];
    zones[pantry] = 1;
  }
  data.zones = zones;

  const spark = new Array(60).fill(0);
  (data.recent_calls || []).forEach((c) => {
    const e = parseTs(c.ts);
    if (e && e >= now - 3600) spark[Math.min(59, Math.floor((now - e) / 60))] += 1;
  });
  spark.reverse();
  data.sparkline_60m = spark;

  const s = data.session || {};
  const st = parseTs(s.started_at);
  const en = parseTs(s.ended_at);
  if (st) {
    s.uptime_s = (en || now) - st;
    s.started_wib = fmtOffset(st, config.displayTzOffsetHours);
    s.open = en === null || en === undefined;
  }
  data.session = s;

  const merged = (data.events || []).slice();
  (data.recent_calls || []).forEach((c) => {
    const e = parseTs(c.ts);
    if (!e || e < now - 3600) return;
    merged.push({
      ts: c.ts, epoch: e,
      kind: c.status !== 'ok' ? 'error' : 'model_call',
      tool: c.provider,
      text: c.provider + '/' + c.model + ' · ' +
        (Number(c.prompt_tokens) || 0).toLocaleString('en-US') + ' in · $' + fmtCost(c.cost),
    });
  });
  merged.sort((a, b) => (b.epoch || 0) - (a.epoch || 0));
  const seen = new Set();
  data.events = merged.filter((ev) => {
    const k = ev.epoch + '|' + ev.kind + '|' + ev.text;
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  }).slice(0, 40);
  return data;
}

/* ---------- probe cycle ---------- */

let feedCache = null;
const lastGood = {};

function roomTool(name) {
  for (const [tool, room] of Object.entries(config.toolZones)) {
    if (room === name) return tool;
  }
  return '—';
}

async function probeCycle() {
  const started = Date.now();
  const now = Math.floor(Date.now() / 1000);
  const results = await Promise.all(config.agents.map(async (a) => {
    try {
      return [a, await runProbe(a)];
    } catch (e) {
      return [a, { ok: false, error: String(e) }];
    }
  }));
  const feed = {
    feed_version: 1,
    generated_at_utc: new Date(now * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z'),
    generated_at_wib: fmtOffset(now, config.displayTzOffsetHours),
    showCost: config.showCost,
    rooms: config.zones.map((name) => ({ name, tool: roomTool(name) })),
    toolRooms: config.toolZones,
    agents: {},
  };
  for (const [a, d] of results) {
    let assembled = assemble(a, d, now);
    if (assembled.status === 'ERROR' && lastGood[a.key]) {
      assembled = Object.assign({}, lastGood[a.key], {
        status: 'ERROR',
        error: assembled.error || 'probe failed',
      });
    }
    if (assembled.status !== 'ERROR') lastGood[a.key] = assembled;
    feed.agents[a.key] = assembled;
  }
  feedCache = feed;
  try {
    fs.writeFileSync(STATUS_JSON, JSON.stringify(feed, null, 1));
  } catch (e) {
    console.error('could not write status.json: ' + e.message);
  }
  const took = ((Date.now() - started) / 1000).toFixed(1);
  const states = Object.entries(feed.agents).map(([k, v]) => k + '=' + v.status).join(' ');
  console.log(new Date().toISOString() + ' probe cycle ' + took + 's: ' + states);
}

/* ---------- http ---------- */

function sendJson(res, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(200, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    'Access-Control-Allow-Origin': '*',
  });
  res.end(body);
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://localhost');
  if (url.pathname === '/api/status' || url.pathname === '/status.json') {
    if (!feedCache) return sendJson(res, { feed_version: 1, generated_at_utc: new Date().toISOString(), agents: {} });
    return sendJson(res, feedCache);
  }
  if (url.pathname === '/health') {
    const agents = {};
    if (feedCache) Object.entries(feedCache.agents).forEach(([k, v]) => { agents[k] = v.status; });
    return sendJson(res, { ok: true, generated_at_utc: feedCache ? feedCache.generated_at_utc : null, agents });
  }
  if (url.pathname === '/' || url.pathname === '/index.html') {
    const file = path.join(ROOT, 'index.html');
    if (!fs.existsSync(file)) { res.writeHead(404); return res.end('index.html not found'); }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
    return fs.createReadStream(file).pipe(res);
  }
  res.writeHead(404);
  res.end('not found');
});

probeCycle();
setInterval(probeCycle, config.pollIntervalSec * 1000);
server.listen(config.port, config.host, () => {
  console.log('virtual-office server on http://' + (config.host === '0.0.0.0' ? 'localhost' : config.host) + ':' + config.port +
    ' — ' + config.agents.length + ' agent(s), probe every ' + config.pollIntervalSec + 's');
});
