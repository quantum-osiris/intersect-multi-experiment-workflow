"""Interactive Operational Web Dashboard for INTERSECT Multi-Experiment Workflows (Sprint 3)."""

from __future__ import annotations


def render_dashboard_html() -> str:
    """Return a self-contained HTML5/SVG/JS operational dashboard for the INTERSECT platform."""
    return """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>ORNL INTERSECT — Multi-Experiment Workflow Operational Console</title>
  <style>
    :root {
      --bg: #0b1020;
      --panel: #131c33;
      --border: #26355d;
      --accent: #38bdf8;
      --ok: #22c55e;
      --warn: #f59e0b;
      --err: #ef4444;
      --text: #e2e8f0;
      --muted: #94a3b8;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 20px;
    }
    header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      border-bottom: 1px solid var(--border);
      padding-bottom: 14px;
      margin-bottom: 20px;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(380px, 1fr));
      gap: 16px;
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
    }
    h1, h2, h3 { margin-top: 0; }
    button {
      background: var(--accent);
      color: #0f172a;
      border: none;
      border-radius: 6px;
      padding: 8px 14px;
      font-weight: 600;
      cursor: pointer;
      margin-right: 8px;
      margin-bottom: 8px;
    }
    button.danger { background: var(--err); color: #fff; }
    button.warn { background: var(--warn); color: #0f172a; }
    pre {
      background: #070b16;
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 10px;
      max-height: 280px;
      overflow: auto;
      font-size: 12px;
      color: #a5f3fc;
    }
    svg { width: 100%; height: 220px; background: #070b16; border-radius: 8px; }
    .node rect { fill: #1e293b; stroke: #38bdf8; stroke-width: 2px; rx: 6px; }
    .node text { fill: #f8fafc; font-size: 11px; text-anchor: middle; dominant-baseline: middle; }
    .edge { stroke: #64748b; stroke-width: 2px; marker-end: url(#arrow); }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>INTERSECT Multi-Experiment Workflow Console</h1>
      <span style="color: var(--muted)">System-of-Systems DAG Orchestrator &bull; Automated Chemical Lab (ACL) Digital Twin</span>
    </div>
    <div>
      <button onclick="runWorkflow(true)">Run ACL Workflow (Steering + DoE)</button>
      <button class="danger" onclick="triggerEmergencyStop()">EMERGENCY STOP</button>
    </div>
  </header>

  <div class="grid">
    <div class="card">
      <h3>Multi-Experiment Workflow DAG Topology</h3>
      <svg viewBox="0 0 680 220">
        <defs>
          <marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" fill="#64748b" />
          </marker>
        </defs>
        <line class="edge" x1="115" y1="110" x2="175" y2="110" />
        <line class="edge" x1="295" y1="110" x2="365" y2="45" />
        <line class="edge" x1="295" y1="110" x2="365" y2="110" />
        <line class="edge" x1="295" y1="110" x2="365" y2="175" />
        <line class="edge" x1="495" y1="45" x2="555" y2="110" />
        <line class="edge" x1="495" y1="110" x2="555" y2="110" />
        <line class="edge" x1="495" y1="175" x2="555" y2="110" />

        <g class="node"><rect x="15" y="88" width="100" height="44"/><text x="65" y="110">synthesis (Steer+DoE)</text></g>
        <g class="node"><rect x="175" y="88" width="120" height="44"/><text x="235" y="110">sample_splitting (Robot)</text></g>
        <g class="node"><rect x="365" y="23" width="130" height="44"/><text x="430" y="45">gas_chromatography</text></g>
        <g class="node"><rect x="365" y="88" width="130" height="44"/><text x="430" y="110">hplc_characterization</text></g>
        <g class="node"><rect x="365" y="153" width="130" height="44"/><text x="430" y="175">xray_microscopy</text></g>
        <g class="node"><rect x="555" y="88" width="115" height="44"/><text x="612" y="110">quality_consolidation</text></g>
      </svg>
    </div>

    <div class="card">
      <h3>Digital Twin Fault &amp; Drift Injector</h3>
      <p style="color: var(--muted); font-size: 13px;">Inject transient hardware faults or sensor drift to test RetryPolicy, CircuitBreakers, and Safety Interlocks.</p>
      <button class="warn" onclick="injectFault('gc_instrument', 1)">Inject 1 Transient GC Fault (Auto-Retry)</button>
      <button class="warn" onclick="injectDrift('reactor_pressure_sensor', 14.0)">Inject Reactor Overpressure (+14 bar)</button>
      <button onclick="resetDigitalTwin()">Reset Digital Twin</button>
      <pre id="twin-out">Ready.</pre>
    </div>

    <div class="card">
      <h3>Workflow Execution &amp; W3C PROV-O Lineage</h3>
      <button onclick="loadProvenance('ui-acl-run')">Load W3C PROV-O Lineage</button>
      <button onclick="loadCustody('ACL-BATCH-2026-01')">Load Sample Chain-of-Custody</button>
      <pre id="wf-out">Click "Run ACL Workflow" to execute.</pre>
    </div>

    <div class="card">
      <h3>Live Event Bus &amp; Prometheus Metrics</h3>
      <button onclick="refreshEvents()">Refresh Event Bus Log</button>
      <button onclick="loadMetrics()">View Prometheus /metrics</button>
      <pre id="events-out">Loading telemetry...</pre>
    </div>
  </div>

  <script>
    async function runWorkflow(enableDoe) {
      const res = await fetch('/workflows', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({use_acl_template: true, enable_doe: enableDoe, run_id: 'ui-acl-run'})
      });
      const data = await res.json();
      document.getElementById('wf-out').textContent = JSON.stringify(data, null, 2);
      refreshEvents();
    }
    async function triggerEmergencyStop() {
      const res = await fetch('/workflows/emergency-stop', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({reason: 'Operator Dashboard Emergency Stop'})
      });
      document.getElementById('wf-out').textContent = JSON.stringify(await res.json(), null, 2);
    }
    async function injectFault(targetId, count) {
      const res = await fetch('/digital-twin/inject', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({type: 'transient_fault', target_id: targetId, fail_next_n_calls: count})
      });
      document.getElementById('twin-out').textContent = JSON.stringify(await res.json(), null, 2);
    }
    async function injectDrift(sensorId, delta) {
      const res = await fetch('/digital-twin/inject', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({type: 'sensor_drift', sensor_id: sensorId, delta: delta})
      });
      document.getElementById('twin-out').textContent = JSON.stringify(await res.json(), null, 2);
    }
    async function resetDigitalTwin() {
      const res = await fetch('/digital-twin/reset', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
      document.getElementById('twin-out').textContent = JSON.stringify(await res.json(), null, 2);
    }
    async function loadProvenance(runId) {
      const res = await fetch('/provenance/' + runId);
      document.getElementById('wf-out').textContent = JSON.stringify(await res.json(), null, 2);
    }
    async function loadCustody(sampleId) {
      const res = await fetch('/custody/' + sampleId);
      document.getElementById('wf-out').textContent = JSON.stringify(await res.json(), null, 2);
    }
    async function refreshEvents() {
      const res = await fetch('/events?limit=15');
      document.getElementById('events-out').textContent = JSON.stringify(await res.json(), null, 2);
    }
    async function loadMetrics() {
      const res = await fetch('/metrics');
      document.getElementById('events-out').textContent = await res.text();
    }
  </script>
</body>
</html>
"""
