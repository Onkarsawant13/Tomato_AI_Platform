import { FormEvent, useEffect, useState } from "react";

type DemoSection = "live" | "routing" | "pii" | "evals" | "refund";

type DemoStatus = {
  providers: string[];
  live_demo_enabled: boolean;
  eval_hooks_enabled: boolean;
  limits: {
    demo_rpm_per_ip: number;
    demo_global_hourly: number;
    demo_max_output_tokens: number;
    self_service_keys_per_ip_hourly: number;
    self_service_key_ttl_hours: number;
    self_service_key_rpm: number;
    self_service_key_budget_inr: string;
    self_service_key_token_budget: number;
  };
};

// Mirrors backend guardrails.py patterns purely for zero-data-egress client preview.
function previewRedact(text: string): { redacted: string; counts: Record<string, number> } {
  const counts: Record<string, number> = {};
  const rules: Array<[string, RegExp, string]> = [
    ["email", /(?<![\w.+-])[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(?![\w+-]|\.[A-Za-z0-9])/g, "[EMAIL]"],
    ["aadhaar", /(?<!\d)(?:[2-9]\d{3}[\s-]\d{4}[\s-]\d{4}|[2-9]\d{11})(?!\d)/g, "[AADHAAR]"],
    ["pan", /(?<![A-Za-z0-9])[A-Za-z]{5}\d{4}[A-Za-z](?![A-Za-z0-9])/g, "[PAN]"],
    ["phone", /(?<!\d)(?:(?:\+|00)91[\s.-]?[6-9]\d{4}[\s.-]?\d{5}|(?:\+|00)91[\s.-]?[6-9]\d{9}|0[6-9]\d{9}|[6-9]\d{9})(?!\d)/g, "[PHONE]"],
  ];
  let out = text;
  for (const [cat, re, ph] of rules) {
    out = out.replace(re, () => {
      counts[cat] = (counts[cat] ?? 0) + 1;
      return ph;
    });
  }
  return { redacted: out, counts };
}

// Isolated static mock fixture for public read-only refund workflow walkthrough.
const ISOLATED_DEMO_ORDERS = [
  { code: "DEMO-101", item: "Paneer Tikka Bowl + Mango Lassi", amount: "450.00", status: "damaged", ageDays: 1, eligible: true, reason: "Damaged on delivery within 7-day window." },
  { code: "DEMO-102", item: "Masala Dosa Combo", amount: "220.00", status: "delivered", ageDays: 2, eligible: true, reason: "Within 7-day window; requires explicit confirmation." },
  { code: "DEMO-103", item: "Cold Coffee Pack", amount: "180.00", status: "delivered", ageDays: 14, eligible: false, reason: "refund_window_expired (> 7 days)." },
];

export default function DemoPortal({ navigate }: { navigate: (p: string) => void }) {
  const [section, setSection] = useState<DemoSection>("live");
  const [demoStatus, setDemoStatus] = useState<DemoStatus | null>(null);
  const [prompt, setPrompt] = useState("Explain in two sentences how an LLM gateway reduces outages.");
  const [model, setModel] = useState<"auto" | "gemini-3.5-flash-lite" | "openai/gpt-oss-20b">("auto");
  const [busy, setBusy] = useState(false);
  const [reply, setReply] = useState<{ content?: string; provider?: string; model?: string; cache?: string; request_id?: string; error?: string } | null>(null);

  const [piiInput, setPiiInput] = useState(
    "Reach Asha at +91 98765 43210 or asha@example.in. Aadhaar 2345 6789 0123, PAN ABCDE1234F."
  );
  const piiResult = previewRedact(piiInput);

  const [selectedOrder, setSelectedOrder] = useState(ISOLATED_DEMO_ORDERS[0]);
  const [simStep, setSimStep] = useState(0);

  useEffect(() => {
    void fetch("/api/public/demo/status")
      .then((r) => (r.ok ? r.json() : null))
      .then((d: DemoStatus | null) => setDemoStatus(d))
      .catch(() => setDemoStatus(null));
  }, []);

  const runLiveDemo = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setReply(null);
    try {
      const resp = await fetch("/api/public/demo/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: prompt, model, route: "default" }),
      });
      const data = (await resp.json()) as Record<string, unknown>;
      if (!resp.ok) {
        setReply({ error: String(data.detail ?? `HTTP ${resp.status}`) });
      } else {
        setReply({
          content: String(data.content ?? ""),
          provider: String(data.provider ?? "—"),
          model: String(data.model ?? "—"),
          cache: String(data.cache ?? "miss"),
          request_id: String(data.request_id ?? "—"),
        });
      }
    } catch (err) {
      setReply({ error: err instanceof Error ? err.message : "Demo request failed" });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid-stack">
      <div className="page-intro">
        <div>
          <p className="eyebrow">Public Explore Demo · No Admin Key Required</p>
          <h1>Interactive Platform Walkthrough</h1>
          <p className="note">Safely inspect how Tomato routes, caches, protects PII, runs evaluations, and gates refund tools without exposing private team data or shared production records.</p>
        </div>
        <button type="button" onClick={() => navigate("/developer/")}>Get a Demo API Key →</button>
      </div>

      <nav className="tabs" aria-label="Demo sections">
        {([
          ["live", "Live Gateway Demo"],
          ["routing", "Routing & Circuit Breakers"],
          ["pii", "PII Redaction"],
          ["evals", "Prompts & Evals"],
          ["refund", "Refund Agent (Read-Only)"],
        ] as Array<[DemoSection, string]>).map(([id, label]) => (
          <button key={id} type="button" className={section === id ? "tab active" : "tab"} onClick={() => setSection(id)}>
            {label}
          </button>
        ))}
      </nav>

      {section === "live" && (
        <form className="card form-stack" onSubmit={(e) => void runLiveDemo(e)}>
          <div className="row-between">
            <h2 style={{ margin: 0 }}>Restricted Live Gateway Demo</h2>
            <span className={`pill ${demoStatus?.live_demo_enabled ? "connected" : "neutral"}`}>
              {demoStatus?.live_demo_enabled ? "Live server-side key active" : "Fixture / key pending"}
            </span>
          </div>
          <p className="note">
            Routed exclusively through Tomato Gateway using the server-side <code>Hackathon-Public-Demo</code> key (never exposed to the browser).
            Enforced server-side limits: <strong>{demoStatus?.limits.demo_rpm_per_ip ?? 5} req/min per IP</strong>,{" "}
            <strong>{demoStatus?.limits.demo_global_hourly ?? 60} req/hr global</strong>, max{" "}
            <strong>{demoStatus?.limits.demo_max_output_tokens ?? 256} output tokens</strong>.
          </p>
          <div className="row">
            <label>Model
              <select value={model} onChange={(e) => setModel(e.target.value as typeof model)}>
                <option value="auto">auto (cheapest team policy)</option>
                <option value="gemini-3.5-flash-lite">gemini-3.5-flash-lite</option>
                <option value="openai/gpt-oss-20b">openai/gpt-oss-20b</option>
              </select>
            </label>
          </div>
          <label>Prompt (max 500 characters)
            <textarea rows={3} maxLength={500} value={prompt} onChange={(e) => setPrompt(e.target.value)} required />
          </label>
          <div className="row">
            <button type="submit" disabled={busy || !demoStatus?.live_demo_enabled}>
              {busy ? "Calling gateway…" : "Send demo request"}
            </button>
            <button type="button" className="ghost" onClick={() => navigate("/developer/")}>
              Need streaming or tool calls? Open Developer Portal
            </button>
          </div>
          {!demoStatus?.live_demo_enabled && (
            <p className="note">The server-side <code>HACKATHON_DEMO_API_KEY</code> is not configured yet. You can still generate an isolated self-service demo key in the Developer Portal.</p>
          )}
          {reply?.error && <div className="card error-banner" role="alert">{reply.error}</div>}
          {reply?.content && (
            <div className="agent-answer">
              <div className="status-pill-wrap" style={{ marginBottom: 8 }}>
                <span className="pill connected">provider: {reply.provider}</span>
                <span className="pill neutral">model: {reply.model}</span>
                <span className="pill neutral">cache: {reply.cache}</span>
                <span className="pill neutral mono">{reply.request_id}</span>
              </div>
              <p>{reply.content}</p>
            </div>
          )}
        </form>
      )}

      {section === "routing" && (
        <div className="grid-two">
          <div className="card">
            <h2>Routing Strategies</h2>
            <ul className="clean-list">
              <li><strong>cheapest</strong> — Ranks using configured published reference rates and request size estimates.</li>
              <li><strong>fastest</strong> — Ranks observed Redis latency with deterministic Gemini → Groq cold start.</li>
              <li><strong>best_quality</strong> — Ranks administrator-configured per-route provider scores (0–1).</li>
              <li><strong>X-Tomato-Route</strong> — Per-request named route override; unknown routes safely fall back to <code>default</code>.</li>
            </ul>
          </div>
          <div className="card">
            <h2>Circuit Breaker Lifecycle (Redis Lua)</h2>
            <div className="lifecycle-flow">
              <span className="badge ok">CLOSED</span>
              <span>→ threshold failures →</span>
              <span className="badge open">OPEN</span>
              <span>→ cooldown expiry →</span>
              <span className="badge half_open">HALF_OPEN</span>
              <span>→ atomic probe ok →</span>
              <span className="badge ok">CLOSED</span>
            </div>
            <p className="note" style={{ marginTop: 12 }}>
              HTTP 429 rate limits never retry the same free-tier provider; the gateway immediately falls back.
              Streaming prefetches the first chunk so fallback finishes before any SSE event reaches the client.
            </p>
          </div>
          <div className="card span-two">
            <h2>Semantic Cache &amp; Budget Enforcement Safeguards</h2>
            <p className="note">
              Exact-match lookup always runs before local <code>all-MiniLM-L6-v2</code> + PostgreSQL <code>pgvector</code> similarity search.
              Semantic matches require identical team ID, context hash (system prompt, prompt version, route, generation params, guardrail version),
              polarity/negation signature, and numeric tokens — preventing false hits on negations or different order IDs.
              Budgets reserve estimated max tokens and integer micro-INR atomically in Redis before every billable attempt (primary, retry, fallback, schema repair).
            </p>
          </div>
        </div>
      )}

      {section === "pii" && (
        <div className="card form-stack">
          <div className="row-between">
            <h2 style={{ margin: 0 }}>PII Redaction Preview (Client-Side Simulation)</h2>
            <span className="pill neutral">Runs locally in browser · zero data sent</span>
          </div>
          <label>Sample input containing sensitive identifiers
            <textarea rows={3} value={piiInput} onChange={(e) => setPiiInput(e.target.value)} />
          </label>
          <div className="agent-answer">
            <strong>Redacted output sent to providers &amp; traces:</strong>
            <p className="mono">{piiResult.redacted}</p>
            <p className="note" style={{ marginTop: 8, marginBottom: 0 }}>
              Counts logged (never raw values): {Object.keys(piiResult.counts).length ? JSON.stringify(piiResult.counts) : "none detected"}
            </p>
          </div>
        </div>
      )}

      {section === "evals" && (
        <div className="card">
          <div className="row-between">
            <h2 style={{ margin: 0 }}>Prompt Versioning &amp; Verified Smoke Evaluation Example</h2>
            <span className="pill neutral">Static snapshot · single-case smoke dataset</span>
          </div>
          <p className="note">
            Actual output recorded during live smoke verification on a <strong>1-case dataset</strong> (2 prompt versions × 2 real models = 4 runs).
            This demonstrates the evaluation pipeline end-to-end — <strong>not</strong> general model accuracy.
          </p>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Prompt Version</th><th>Requested Model</th><th>Accuracy (1 case)</th><th>Latency</th><th>Ref Cost (INR)</th><th>Failures</th></tr></thead>
              <tbody>
                <tr><td className="mono">e2e-tag@v1</td><td className="mono">openai/gpt-oss-20b</td><td>0.0%</td><td>376.4 ms</td><td className="mono">₹0.002785</td><td>0</td></tr>
                <tr><td className="mono">e2e-tag@v2</td><td className="mono">openai/gpt-oss-20b</td><td>100.0%</td><td>474.4 ms</td><td className="mono">₹0.003268</td><td>0</td></tr>
                <tr><td className="mono">e2e-tag@v1</td><td className="mono">gemini-3.5-flash-lite</td><td>0.0%</td><td>1211.2 ms</td><td className="mono">₹0.001218</td><td>0</td></tr>
                <tr><td className="mono">e2e-tag@v2</td><td className="mono">gemini-3.5-flash-lite</td><td>100.0%</td><td>2527.4 ms</td><td className="mono">₹0.001218</td><td>0</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      )}

      {section === "refund" && (
        <div className="card form-stack">
          <div className="row-between">
            <h2 style={{ margin: 0 }}>Refund Agent Workflow (Isolated Read-Only Fixture)</h2>
            <span className="pill neutral">Does NOT modify production DB</span>
          </div>
          <p className="note">
            The LangGraph reference agent holds zero Gemini/Groq keys and enforces ownership, eligibility, explicit confirmation,
            and idempotent writes in deterministic application code — never relying on the LLM alone.
          </p>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Demo Order</th><th>Items</th><th>Amount</th><th>Status</th><th>Age</th><th>Select</th></tr></thead>
              <tbody>
                {ISOLATED_DEMO_ORDERS.map((o) => (
                  <tr key={o.code} className={selectedOrder.code === o.code ? "selected-row" : ""}>
                    <td className="mono"><strong>{o.code}</strong></td>
                    <td>{o.item}</td>
                    <td className="mono">₹{o.amount}</td>
                    <td><span className={`badge ${o.status === "damaged" ? "half_open" : "closed"}`}>{o.status}</span></td>
                    <td>{o.ageDays}d</td>
                    <td><button type="button" className="ghost" onClick={() => { setSelectedOrder(o); setSimStep(1); }}>Simulate</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {simStep > 0 && (
            <div className="version-list">
              <div className="version-row"><span><strong>1. get_order_details({selectedOrder.code})</strong> → verified owner, ₹{selectedOrder.amount}, status={selectedOrder.status}</span></div>
              <div className="version-row">
                <span><strong>2. check_refund_eligibility()</strong> → eligible=<strong>{String(selectedOrder.eligible)}</strong> ({selectedOrder.reason})</span>
              </div>
              <div className="version-row">
                <span>
                  <strong>3. issue_refund(confirmed=false)</strong> →{" "}
                  {selectedOrder.eligible ? "blocked: confirmation_required (deterministic code gate)" : "rejected: not eligible"}
                </span>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
