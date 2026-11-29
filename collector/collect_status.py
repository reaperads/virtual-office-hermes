#!/usr/bin/env python3
"""Mission-control collector (runs on your own machine, e.g. via a cron).

SSHes to your agents (read-only probes), merges their status into one
JSON, and publishes it to the box that serves the feed (see CONFIG below).

The JSON contains ONLY operational metadata: gateway state, today's call /
token / cost totals per provider, recent model-call rows (provider, model,
tokens, cost, status, timestamp), latest session counters, and structured
log events (tool name + kind only). No message content, no chat ids, no log
payloads, no keys.
"""
import json, os, subprocess, sys
from datetime import datetime, timezone, timedelta

HOME = os.path.expanduser("~")
WS = os.path.join(HOME, "workspace", "virtual-office")
REMOTE = os.path.join(WS, "collector", "remote_probe.py")
LOCAL_JSON = os.path.join(WS, "status.json")
SSH = ["ssh", "-F", os.path.join(HOME, ".ssh", "config")]
SCP = ["scp", "-F", os.path.join(HOME, ".ssh", "config")]

# ---- configuration: fill in your own setup ---------------------------
# Each agent is probed over SSH (read-only, see remote_probe.py) using an
# SSH alias from ~/.ssh/config. "key" must match the agent id used in the
# dashboard feed; "tz" is the agent host's timezone (drives log timestamps).
AGENTS = [
    {"key": "atlas", "host": "agent-a", "tz": "UTC",
     "model_line": "demo-router/auto · demo-model", "combo": "main"},
    {"key": "nova", "host": "agent-b", "tz": "UTC",
     "model_line": "demo-duo · demo-model-2", "combo": "duo"},
]

# Box that serves the feed: SSH alias + path of the published status.json.
# FEED_URL is the public URL the dashboard fetches (same file).
PUBLISH_HOST = "myserver"
PUBLISH_PATH = "/var/www/mission/status.json"
FEED_URL = "https://example.com/mission/status.json"
# ------------------------------------------------------------------------

TOOL_ZONE = {
    "terminal": "Dev Room",
    "web_search": "Perpustakaan",
    "web_extract": "Perpustakaan",
    "browse": "Perpustakaan",
    "fetch": "Perpustakaan",
    "read_file": "Ruang Dokumen",
    "write_file": "Ruang Dokumen",
    "edit": "Ruang Dokumen",
    "delegate_task": "Meja Kerja",
}
ZONES = ["Meja Kerja", "Perpustakaan", "Dev Room", "Ruang Dokumen", "Pantry"]

def run(cmd, inp=None, timeout=70):
    r = subprocess.run(cmd, input=inp, capture_output=True, text=True, timeout=timeout)
    return r

def parse_ts(s):
    """ISO UTC string OR epoch float -> epoch seconds."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return int(s)
    try:
        s2 = str(s).replace("Z", "+00:00")
        return int(datetime.fromisoformat(s2).timestamp())
    except Exception:
        return None

def wib_iso(epoch):
    return (datetime.fromtimestamp(epoch, tz=timezone.utc) + timedelta(hours=7)).strftime("%Y-%m-%dT%H:%M:%S+07:00")

def collect_agent(a):
    with open(REMOTE) as f:
        script = f.read()
    try:
        r = run(SSH + [a["host"], "python3 -", a["key"], a["tz"]], inp=script)
        data = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception as e:
        return {"key": a["key"], "status": "ERROR", "error": "probe failed: %s" % e,
                "model_line": a["model_line"], "combo": a["combo"]}
    now = int(datetime.now(timezone.utc).timestamp())
    data["key"] = a["key"]
    data["model_line"] = a["model_line"]
    data["combo"] = a["combo"]

    # last activity = newest model call or log event
    last = None
    for c in data.get("recent_calls") or []:
        e = parse_ts(c.get("ts"))
        if e and (last is None or e > last):
            last = e
    for ev in data.get("events") or []:
        e = ev.get("epoch")
        if e and (last is None or e > last):
            last = e
    data["last_activity_epoch"] = last
    data["last_activity_wib"] = wib_iso(last) if last else None
    data["last_activity_ago_s"] = (now - last) if last else None

    gw = data.get("gateway") or {}
    if not gw.get("running"):
        status = "ERROR"
    elif gw.get("telegram") not in (None, "connected"):
        status = "ERROR"
    elif last and now - last <= 300:
        status = "WORKING"
    else:
        status = "IDLE"
    data["status"] = status

    # tool traffic: counts by tool from recent log events (last 60 min)
    tool_counts = {}
    for ev in data.get("events") or []:
        t = ev.get("tool") or "thinking"
        tool_counts[t] = tool_counts.get(t, 0) + 1
    data["tool_counts"] = tool_counts

    # zones: classified events in last 15 min
    zones = {z: 0 for z in ZONES}
    for ev in data.get("events") or []:
        e = ev.get("epoch")
        if not e or e < now - 900:
            continue
        zone = TOOL_ZONE.get(ev.get("tool") or "", "Meja Kerja")
        zones[zone] += 1
    if status == "IDLE" and sum(zones.values()) == 0:
        zones["Pantry"] = 1  # idle agent rests at the pantry
    data["zones"] = zones

    # sparkline: model calls per minute, last 60 min (UTC buckets)
    spark = [0] * 60
    for c in data.get("recent_calls") or []:
        e = parse_ts(c.get("ts"))
        if e and e >= now - 3600:
            spark[min(59, (now - e) // 60)] += 1
    spark.reverse()  # oldest -> newest
    data["sparkline_60m"] = spark

    # session uptime
    s = data.get("session") or {}
    st = parse_ts(s.get("started_at"))
    en = parse_ts(s.get("ended_at"))
    if st:
        s["uptime_s"] = (en or now) - st
        s["started_wib"] = wib_iso(st)
        s["open"] = en is None
    data["session"] = s

    # merge model calls into the event stream (the real heartbeat)
    merged = list(data.get("events") or [])
    for c in data.get("recent_calls") or []:
        e = parse_ts(c.get("ts"))
        if not e or e < now - 3600:
            continue
        merged.append({
            "ts": c.get("ts"), "epoch": e,
            "kind": "error" if c.get("status") != "ok" else "model_call",
            "tool": c.get("provider"),
            "text": "%s/%s · %s in · $%s" % (
                c.get("provider"), c.get("model"),
                "{:,}".format(c.get("prompt_tokens") or 0),
                ("%.4f" % (c.get("cost") or 0)).rstrip("0").rstrip(".")),
        })
    merged.sort(key=lambda ev: ev.get("epoch") or 0, reverse=True)
    seen_ev = set()
    deduped = []
    for ev in merged:
        k = (ev.get("epoch"), ev.get("kind"), ev.get("text"))
        if k in seen_ev:
            continue
        seen_ev.add(k)
        deduped.append(ev)
    data["events"] = deduped[:40]
    return data

def main():
    now = datetime.now(timezone.utc)
    out = {"feed_version": 1,
           "generated_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "generated_at_wib": (now + timedelta(hours=7)).strftime("%Y-%m-%dT%H:%M:%S+07:00"),
           "agents": {}}
    for a in AGENTS:
        try:
            out["agents"][a["key"]] = collect_agent(a)
        except Exception as e:
            out["agents"][a["key"]] = {"key": a["key"], "status": "ERROR",
                                       "error": "collector exception: %s" % e,
                                       "model_line": a["model_line"], "combo": a["combo"]}
    with open(LOCAL_JSON, "w") as f:
        json.dump(out, f, indent=1)
    # publish to VPS1 (nginx worker runs as www-data: file must be world-readable)
    run(SSH + [PUBLISH_HOST, "mkdir -p " + os.path.dirname(PUBLISH_PATH)])
    r = run(SCP + [LOCAL_JSON, PUBLISH_HOST + ":" + PUBLISH_PATH])
    if r.returncode != 0:
        print("SCP FAILED", r.stderr[:500]); return 1
    run(SSH + [PUBLISH_HOST, "chmod 644 " + PUBLISH_PATH])
    # verify: authoritative = file on VPS1; public URL best-effort with a browser UA
    # (Cloudflare may 403 datacenter curl; the artifact fetches from the user's browser)
    r = run(SSH + [PUBLISH_HOST, "python3 -c \"import json; d=json.load(open('%s')); print(d['generated_at_utc'])\"" % PUBLISH_PATH])
    on_disk = r.stdout.strip() == out["generated_at_utc"]
    r = run(["curl", "-sS", "-A",
             "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
             "-D", "-", "-o", "/tmp/vo-status-check.json", "--max-time", "20",
             FEED_URL], timeout=30)
    head = r.stdout or ""
    first = head.splitlines()[0] if head.splitlines() else ""
    ok = "200" in first
    cors = "access-control-allow-origin: *" in head.lower()
    try:
        chk = json.load(open("/tmp/vo-status-check.json"))
        same = chk.get("generated_at_utc") == out["generated_at_utc"]
    except Exception:
        same = False
    print(json.dumps({"published": True, "on_disk_vps1": on_disk,
                      "public_443": first, "cors_star": cors, "fresh": same,
                      "generated_at_wib": out["generated_at_wib"],
                      "statuses": {k: v.get("status") for k, v in out["agents"].items()}}))
    return 0 if on_disk else 1

if __name__ == "__main__":
    sys.exit(main())
