#!/usr/bin/env python3
"""
Edge Router — Smart Compute Routing for AI Agents
Routes tasks to cheapest viable backend: local → cloud GPU → quantum.

Edge Router by Quantum Bridge Labs
"""

import http.server
import json
import sqlite3
import os
import time
import threading
import urllib.request
from datetime import datetime, timezone

PORT = 3825
HOST = "127.0.0.1"
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "edgerouter.db")

# Backend configs
BACKENDS = {
    "local": {
        "name": "Local (Ollama)",
        "url": "http://localhost:11434",
        "cost_per_call": 0.0,
        "capabilities": ["inference"],
        "priority": 1,
    },
    "cloud_gpu": {
        "name": "Cloud GPU (Vast.ai)",
        "url": "https://api.gpupulse.dev",
        "cost_per_call": 0.01,
        "capabilities": ["inference", "training"],
        "priority": 2,
    },
    "quantum": {
        "name": "Quantum (Wukong 72Q)",
        "url": "https://quantum-api.gpupulse.dev",
        "cost_per_call": 0.10,
        "capabilities": ["quantum"],
        "priority": 3,
    },
}

TASK_ROUTES = {
    "inference": ["local", "cloud_gpu"],
    "training": ["cloud_gpu"],
    "quantum": ["quantum"],
    "auto": ["local", "cloud_gpu", "quantum"],
}


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS routing_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_type TEXT NOT NULL,
            backend_chosen TEXT NOT NULL,
            estimated_cost REAL DEFAULT 0,
            actual_cost REAL DEFAULT 0,
            latency_ms REAL DEFAULT 0,
            status TEXT DEFAULT 'routed',
            payload_size INTEGER DEFAULT 0,
            timestamp REAL
        );
        CREATE TABLE IF NOT EXISTS backend_status (
            backend_id TEXT PRIMARY KEY,
            status TEXT DEFAULT 'unknown',
            last_check REAL,
            avg_latency_ms REAL DEFAULT 0,
            success_count INTEGER DEFAULT 0,
            error_count INTEGER DEFAULT 0,
            last_error TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_routing_ts ON routing_log(timestamp);
    """)
    conn.close()


def _conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def check_backend(backend_id):
    """Check if a backend is online."""
    cfg = BACKENDS.get(backend_id)
    if not cfg:
        return False, "Unknown backend"
    try:
        url = cfg["url"]
        if backend_id == "local":
            url += "/api/tags"
        elif backend_id == "quantum":
            url += "/api/v1/health"
        elif backend_id == "cloud_gpu":
            url += "/api/v1/health"

        req = urllib.request.Request(url, method="GET")
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=5) as resp:
            latency = (time.time() - t0) * 1000
            data = resp.read()
        
        c = _conn()
        c.execute(
            "INSERT OR REPLACE INTO backend_status (backend_id, status, last_check, avg_latency_ms, success_count, error_count) "
            "VALUES (?, 'online', ?, ?, COALESCE((SELECT success_count FROM backend_status WHERE backend_id=?), 0) + 1, "
            "COALESCE((SELECT error_count FROM backend_status WHERE backend_id=?), 0))",
            (backend_id, time.time(), latency, backend_id, backend_id),
        )
        c.commit()
        c.close()
        return True, latency
    except Exception as e:
        c = _conn()
        c.execute(
            "INSERT OR REPLACE INTO backend_status (backend_id, status, last_check, last_error, error_count, success_count) "
            "VALUES (?, 'offline', ?, ?, COALESCE((SELECT error_count FROM backend_status WHERE backend_id=?), 0) + 1, "
            "COALESCE((SELECT success_count FROM backend_status WHERE backend_id=?), 0))",
            (backend_id, time.time(), str(e)[:200], backend_id, backend_id),
        )
        c.commit()
        c.close()
        return False, str(e)


def route_task(task_type, payload=None, preferences=None):
    """Pick the best backend for a task."""
    eligible = TASK_ROUTES.get(task_type, TASK_ROUTES["auto"])
    prefer_cost = (preferences or {}).get("optimize", "cost") == "cost"

    for backend_id in eligible:
        online, info = check_backend(backend_id)
        if online:
            cfg = BACKENDS[backend_id]
            route_id = f"rt_{int(time.time())}_{os.urandom(3).hex()}"
            
            c = _conn()
            c.execute(
                "INSERT INTO routing_log (task_type, backend_chosen, estimated_cost, payload_size, timestamp) VALUES (?,?,?,?,?)",
                (task_type, backend_id, cfg["cost_per_call"], len(json.dumps(payload or {})), time.time()),
            )
            c.commit()
            c.close()

            return {
                "route_id": route_id,
                "backend": backend_id,
                "backend_name": cfg["name"],
                "estimated_cost": cfg["cost_per_call"],
                "estimated_latency_ms": info if isinstance(info, float) else 0,
                "task_type": task_type,
                "fallback_available": len(eligible) > 1,
            }

    return None


def execute_task(task_type, payload):
    """Route AND execute a task."""
    route = route_task(task_type, payload)
    if not route:
        return None, "No available backend for this task type"

    backend_id = route["backend"]
    t0 = time.time()

    try:
        if backend_id == "local":
            result = _execute_local(payload)
        elif backend_id == "cloud_gpu":
            result = _execute_cloud(payload)
        elif backend_id == "quantum":
            result = _execute_quantum(payload)
        else:
            return None, f"Unknown backend: {backend_id}"

        latency = (time.time() - t0) * 1000
        result["_routing"] = {
            "backend": backend_id,
            "latency_ms": round(latency, 2),
            "cost": route["estimated_cost"],
        }
        return result, None

    except Exception as e:
        return None, str(e)


def _execute_local(payload):
    """Execute inference on local Ollama."""
    model = payload.get("model", "llama3.2:1b")
    prompt = payload.get("prompt", "")

    data = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode()
    req = urllib.request.Request(
        "http://localhost:11434/api/generate",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        result = json.loads(resp.read())
    return {"response": result.get("response", ""), "model": model, "backend": "local"}


def _execute_cloud(payload):
    """Return cloud GPU pricing recommendation."""
    return {
        "type": "recommendation",
        "message": "Cloud GPU execution requires provisioning. Use the GPU price API for current rates.",
        "pricing_api": "https://api.gpupulse.dev/api/v1/prices",
        "backend": "cloud_gpu",
    }


def _execute_quantum(payload):
    """Proxy to Quantum Bridge API."""
    qasm = payload.get("qasm", "")
    action = payload.get("action", "transpile")

    if action == "transpile" and qasm:
        data = json.dumps({"qasm": qasm}).encode()
        req = urllib.request.Request(
            "http://localhost:3810/api/v1/transpile",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    
    return {"error": "Provide 'qasm' in payload for quantum tasks", "backend": "quantum"}


LANDING_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>Edge Router — Smart Compute Routing</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:system-ui,sans-serif;background:#06060b;color:#e0e0e0;padding:3rem 2rem;max-width:800px;margin:0 auto}
h1{font-size:2rem;background:linear-gradient(135deg,#c084fc,#22d3ee);-webkit-background-clip:text;-webkit-text-fill-color:transparent;margin-bottom:1rem}
h2{color:#a78bfa;margin:2rem 0 0.5rem;font-size:1.1rem}
pre{background:#111;padding:1rem;border-radius:8px;overflow-x:auto;font-size:0.85rem;border:1px solid #222}
code{color:#67e8f9}
p{color:#888;line-height:1.6;margin:0.5rem 0}
.tier{display:inline-block;background:#16162a;border:1px solid #2a2a40;border-radius:6px;padding:0.6rem 1rem;margin:0.3rem;font-size:0.85rem}
.tier b{color:#22d3ee} .tier .cost{color:#4ade80;font-size:0.75rem}
a{color:#a78bfa}
</style></head><body>
<h1>Edge Router</h1>
<p>Smart compute routing for AI agents. Routes tasks to the cheapest viable backend.</p>

<h2>Backends</h2>
<div class="tier"><b>Local (Ollama)</b><br><span class="cost">Free — inference</span></div>
<div class="tier"><b>Cloud GPU</b><br><span class="cost">$0.01/call — training + inference</span></div>
<div class="tier"><b>Quantum (Wukong)</b><br><span class="cost">$0.10/call — quantum circuits</span></div>

<h2>Route a Task</h2>
<pre><code>curl -X POST /api/v1/route \\
  -H "Content-Type: application/json" \\
  -d '{"task_type": "inference", "payload": {"prompt": "hello"}}'</code></pre>

<h2>Execute a Task</h2>
<pre><code>curl -X POST /api/v1/execute \\
  -H "Content-Type: application/json" \\
  -d '{"task_type": "inference", "payload": {"model": "llama3.2:1b", "prompt": "Explain quantum computing"}}'</code></pre>

<h2>Task Types</h2>
<p><code>inference</code> → local, cloud | <code>training</code> → cloud | <code>quantum</code> → Wukong | <code>auto</code> → best available</p>

<p style="margin-top:3rem;color:#444;font-size:0.75rem">Edge Router by Quantum Bridge Labs</p>
</body></html>"""


class EdgeRouterHandler(http.server.BaseHTTPRequestHandler):

    def do_OPTIONS(self):
        self._cors(200)

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")

        if path == "/api/v1/health":
            statuses = {}
            for bid in BACKENDS:
                online, info = check_backend(bid)
                statuses[bid] = {"online": online, "latency_ms": round(info, 2) if isinstance(info, float) else None}
            self._json({"status": "ok", "service": "edge-router", "backends": statuses})

        elif path == "/api/v1/backends":
            result = []
            for bid, cfg in BACKENDS.items():
                online, info = check_backend(bid)
                result.append({
                    "id": bid, "name": cfg["name"], "cost_per_call": cfg["cost_per_call"],
                    "capabilities": cfg["capabilities"], "online": online,
                    "latency_ms": round(info, 2) if isinstance(info, float) else None,
                })
            self._json({"backends": result})

        elif path == "/api/v1/stats":
            c = _conn()
            total = c.execute("SELECT COUNT(*) as n FROM routing_log").fetchone()["n"]
            by_backend = c.execute(
                "SELECT backend_chosen, COUNT(*) as n, SUM(estimated_cost) as cost FROM routing_log GROUP BY backend_chosen"
            ).fetchall()
            c.close()
            self._json({
                "total_routes": total,
                "by_backend": {r["backend_chosen"]: {"count": r["n"], "total_cost": round(r["cost"] or 0, 4)} for r in by_backend},
            })

        elif path == "/api/v1/history":
            c = _conn()
            rows = c.execute(
                "SELECT task_type, backend_chosen, estimated_cost, latency_ms, status, timestamp FROM routing_log ORDER BY timestamp DESC LIMIT 20"
            ).fetchall()
            c.close()
            self._json({"history": [dict(r) for r in rows]})

        elif path == "" or path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(LANDING_HTML.encode())

        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/")

        if path == "/api/v1/route":
            body = self._read_json()
            if not body:
                return
            task_type = body.get("task_type", "auto")
            payload = body.get("payload", {})
            preferences = body.get("preferences", {})
            result = route_task(task_type, payload, preferences)
            if result:
                self._json(result)
            else:
                self._json({"error": "No available backend for this task type", "task_type": task_type}, 503)

        elif path == "/api/v1/execute":
            body = self._read_json()
            if not body:
                return
            task_type = body.get("task_type", "auto")
            payload = body.get("payload", {})
            result, error = execute_task(task_type, payload)
            if result:
                self._json(result)
            else:
                self._json({"error": error}, 503)

        else:
            self._json({"error": "not found"}, 404)

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(length))
        except Exception:
            self._json({"error": "Invalid JSON"}, 400)
            return None

    def _json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _cors(self, status=200):
        self.send_response(status)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def log_message(self, fmt, *args):
        pass


def main():
    init_db()
    http.server.HTTPServer.allow_reuse_address = True
    server = http.server.HTTPServer((HOST, PORT), EdgeRouterHandler)
    print(f"🔀 Edge Router on http://{HOST}:{PORT}")
    print(f"   Backends: {', '.join(BACKENDS.keys())}")
    server.serve_forever()


if __name__ == "__main__":
    main()
