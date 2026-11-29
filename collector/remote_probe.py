#!/usr/bin/env python3
"""Remote probe: runs on an agent host via ssh stdin. Read-only.

Collects ONLY operational metadata. Never emits message content, chat ids,
log payloads, API keys, or raw log lines. Event text is built from regex
captures only.
Usage: python3 remote_probe.py <agent-name> <host-tz>
  host-tz: the agent host's timezone, e.g. Asia/Shanghai or UTC
"""
import json, os, re, sqlite3, subprocess, sys
from datetime import datetime, timezone, timedelta

AGENT = sys.argv[1] if len(sys.argv) > 1 else "unknown"
HOST_TZ = sys.argv[2] if len(sys.argv) > 2 else "UTC"
TZOFF = {"Asia/Shanghai": 8, "UTC": 0}.get(HOST_TZ, 0)
NOW_EPOCH = int(datetime.now(timezone.utc).timestamp())

def sh(cmd):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=25)
        return r.stdout
    except Exception:
        return ""

def parse_log_ts(s):
    """'2026-11-29 12:51:17,208' in host-local time -> epoch (UTC)."""
    try:
        dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        return int((dt - timedelta(hours=TZOFF)).replace(tzinfo=timezone.utc).timestamp())
    except Exception:
        return None

def iso_utc(epoch):
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

# log-line patterns (defined up here: the session picker below uses LINE)
LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+\s+\w+\s+(?:\[(\S+)\]\s+)?(\S+):\s+(.*)$")
TOOL_ERR = re.compile(r"Tool\s+(\S+)\s+returned error\s*\(([\d.]+)s\)")
TOOL_OK = re.compile(r"tool\s+(\S+)\s+completed\s*\(([\d.]+)s")
TOOL_ANY = re.compile(r"Tool\s+(\S+)")
REVIEW = re.compile(r"Background review complete:.*?calls=(\d+).*?in=(\d+).*?out=(\d+)")
TURN = re.compile(r"conversation turn:.*?model=(\S+).*?provider=(\S+)")
RESP_CALLS = re.compile(r"api_calls=(\d+)")
RESP_TIME = re.compile(r"time=([\d.]+)s")

out = {"agent": AGENT, "host_tz": HOST_TZ, "ok": True}
home = os.path.expanduser("~")
hdir = os.path.join(home, ".hermes")

# --- gateway state -------------------------------------------------------
try:
    with open(os.path.join(hdir, "gateway_state.json")) as f:
        gs = json.load(f)
    tel = (gs.get("platforms") or {}).get("telegram") or {}
    out["gateway"] = {
        "running": gs.get("gateway_state") == "running",
        "pid": gs.get("pid"),
        "code_version": gs.get("code_version"),
        "telegram": tel.get("state"),
        "telegram_needs_attention": bool(tel.get("needs_attention")),
        "active_agents": gs.get("active_agents"),
        "updated_at": gs.get("updated_at"),
    }
except Exception as e:
    out["gateway"] = {"running": False, "error": "gateway_state.json unreadable: %s" % e}

# --- 9Router usage -------------------------------------------------------
db9 = None
for p in ("/home/ubuntu/.9router/db/data.sqlite", "/root/.9router/db/data.sqlite"):
    if os.path.exists(p):
        db9 = p
        break
try:
    c = sqlite3.connect("file:%s?mode=ro" % db9, uri=True)
    rows = c.execute("SELECT dateKey, data FROM usageDaily ORDER BY dateKey DESC LIMIT 2").fetchall()
    daily = []
    for dk, data in rows:
        try:
            d = json.loads(data)
        except Exception:
            continue
        daily.append({
            "date": dk,
            "requests": d.get("requests"),
            "prompt_tokens": d.get("promptTokens"),
            "completion_tokens": d.get("completionTokens"),
            "cost": round(d.get("cost") or 0, 4),
            "by_provider": {k: {"requests": v.get("requests"), "cost": round(v.get("cost") or 0, 4)}
                            for k, v in (d.get("byProvider") or {}).items()},
            "by_model": {k: {"requests": v.get("requests"), "cost": round(v.get("cost") or 0, 4)}
                         for k, v in (d.get("byModel") or {}).items()},
        })
    out["usage_daily"] = daily
    calls = []
    for (cid, ts, prov, model, pt, ct, cost, status) in c.execute(
            "SELECT id, timestamp, provider, model, promptTokens, completionTokens, cost, status "
            "FROM usageHistory ORDER BY id DESC LIMIT 40"):
        calls.append({"id": cid, "ts": ts, "provider": prov, "model": model,
                      "prompt_tokens": pt, "completion_tokens": ct,
                      "cost": round(cost or 0, 4), "status": status})
    out["recent_calls"] = calls
    # error calls in the last hour (UTC)
    try:
        one_h_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
        out["error_calls_1h"] = c.execute(
            "SELECT COUNT(*) FROM usageHistory WHERE timestamp >= ? AND status != 'ok'",
            (one_h_ago,)).fetchone()[0]
    except Exception:
        out["error_calls_1h"] = None
    c.close()
except Exception as e:
    out["usage_error"] = str(e)

# --- latest session (state.db, metadata only) ---------------------------
# Current session = the session id most seen in recent agent.log lines
# (the one actually turning right now), else latest with messages.
sdb = os.path.join(hdir, "state.db")
live_session_id = None
try:
    from collections import Counter
    seen = Counter()
    cutoff = NOW_EPOCH - 900
    for line in sh("tail -n 200 %s" % os.path.join(hdir, "logs", "agent.log")).splitlines():
        m = LINE.match(line)
        if m and m.group(2):
            ep = parse_log_ts(m.group(1))
            if ep and ep >= cutoff:
                seen[m.group(2)] += 1
    if seen:
        live_session_id = seen.most_common(1)[0][0]
except Exception:
    pass
try:
    c = sqlite3.connect("file:%s?mode=ro" % sdb, uri=True)
    q = ("SELECT id, display_name, model, started_at, ended_at, message_count, "
         "tool_call_count, input_tokens, output_tokens, cache_read_tokens, reasoning_tokens "
         "FROM sessions WHERE id = ?")
    r = c.execute(q, (live_session_id,)).fetchone() if live_session_id else None
    if not r:
        r = c.execute(
            "SELECT id, display_name, model, started_at, ended_at, message_count, "
            "tool_call_count, input_tokens, output_tokens, cache_read_tokens, reasoning_tokens "
            "FROM sessions WHERE message_count > 0 ORDER BY rowid DESC LIMIT 1").fetchone()
    if r:
        out["session"] = {"id": r[0], "display_name": r[1], "model": r[2],
                          "started_at": r[3], "ended_at": r[4],
                          "message_count": r[5], "tool_call_count": r[6],
                          "input_tokens": r[7], "output_tokens": r[8],
                          "cache_read_tokens": r[9], "reasoning_tokens": r[10]}
    out["open_sessions"] = c.execute(
        "SELECT COUNT(*) FROM sessions WHERE ended_at IS NULL").fetchone()[0]
    c.close()
except Exception as e:
    out["session_error"] = str(e)

# --- log tail -> structured events only ----------------------------------
events = []
now_epoch = NOW_EPOCH

def add_event(epoch, kind, tool, text):
    if epoch is None or epoch < now_epoch - 3600 or epoch > now_epoch + 600:
        return
    events.append({"ts": iso_utc(epoch), "epoch": epoch, "kind": kind,
                   "tool": tool, "text": text[:120]})

for fname in ("agent.log", "gateway.log"):
    p = os.path.join(hdir, "logs", fname)
    try:
        lines = sh("tail -n 80 %s" % p).splitlines()
    except Exception:
        lines = []
    for line in lines:
        m = LINE.match(line)
        if not m:
            continue
        ts_s, _sess, logger, msg = m.groups()
        epoch = parse_log_ts(ts_s)
        if logger.startswith("agent.tool_executor"):
            me = TOOL_ERR.search(msg)
            if me:
                add_event(epoch, "error", me.group(1),
                          "%s tool error (%ss)" % (me.group(1), me.group(2)))
                continue
            mo = TOOL_OK.search(msg)
            if mo:
                add_event(epoch, "tool_call", mo.group(1),
                          "%s completed (%ss)" % (mo.group(1), mo.group(2)))
                continue
            ma = TOOL_ANY.search(msg)
            if ma:
                add_event(epoch, "tool_call", ma.group(1),
                          "%s tool call" % ma.group(1))
        elif logger.startswith("agent.background_review") and "Background review complete" in msg:
            mr = REVIEW.search(msg)
            add_event(epoch, "thinking", None,
                      "background review complete" +
                      (" · calls=%s in=%s out=%s" % mr.groups() if mr else ""))
        elif logger.startswith("agent.turn_context") and "conversation turn" in msg:
            mt = TURN.search(msg)
            add_event(epoch, "thinking", None,
                      "conversation turn" +
                      (" · model=%s provider=%s" % mt.groups() if mt else ""))
        elif logger.startswith("gateway.run") and "response ready" in msg:
            mc = RESP_CALLS.search(msg)
            mt = RESP_TIME.search(msg)
            add_event(epoch, "thinking", None,
                      "response ready" +
                      (" · api_calls=%s" % mc.group(1) if mc else "") +
                      (" time=%ss" % mt.group(1) if mt else ""))

# errors.log: count WARNING/ERROR lines in last 60 min (host-local ts)
err_count = 0
last_err_tool = None
try:
    for line in sh("tail -n 200 %s" % os.path.join(hdir, "logs", "errors.log")).splitlines():
        m = LINE.match(line)
        if not m:
            continue
        epoch = parse_log_ts(m.group(1))
        if epoch and epoch >= now_epoch - 3600:
            err_count += 1
            me = TOOL_ERR.search(m.group(4))
            if me:
                last_err_tool = me.group(1)
except Exception:
    pass
out["log_errors_1h"] = err_count
out["last_error_tool"] = last_err_tool

events.sort(key=lambda e: e["epoch"], reverse=True)
out["events"] = events[:30]
print(json.dumps(out))
