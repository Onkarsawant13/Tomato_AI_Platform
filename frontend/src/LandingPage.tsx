import { useEffect, useState } from "react";

type Navigate = (path: string) => void;

const CAPABILITIES = [
  { title: "Intelligent Routing", desc: "Per-team cheapest, fastest, and best-quality strategies with capability filtering and named routes." },
  { title: "Automatic Fallback", desc: "Bounded retries with jitter, deadlines, and Redis-shared CLOSED/OPEN/HALF_OPEN circuit breakers." },
  { title: "Semantic Caching", desc: "Local all-MiniLM-L6-v2 + pgvector caching with strict tenant, negation, and identifier guards." },
  { title: "Cost Governance", desc: "Atomic Redis RPM limits and integer micro-INR / Decimal budget reservations with durable ledger." },
  { title: "PII Protection", desc: "Pre-provider and pre-trace redaction for phone, email, Aadhaar-like, and PAN-like identifiers." },
  { title: "Prompt Management", desc: "Immutable versioned templates with strict variable validation, instant promote/rollback, and evals." },
  { title: "Async Observability", desc: "Non-blocking Redis Streams trace pipeline with consumer-group persistence and DLQ handling." },
  { title: "Refund Agent", desc: "LangGraph reference agent calling LLMs solely through the gateway with deterministic refund guards." },
];

export default function LandingPage({ navigate }: { navigate: Navigate }) {
  const [apiState, setApiState] = useState<"checking" | "online" | "offline">("checking");
  const [providers, setProviders] = useState<string[]>([]);

  useEffect(() => {
    void fetch("/api/eval/providers")
      .then(async (r) => {
        if (!r.ok) throw new Error("unavailable");
        const data = (await r.json()) as { providers: string[] };
        setProviders(data.providers);
        setApiState("online");
      })
      .catch(() => setApiState("offline"));
  }, []);

  return (
    <div className="landing">
      <section className="hero">
        <div className="hero-meta">
          <span className="eyebrow">Tomato AI Platform</span>
          <span className={`pill ${apiState === "online" ? "connected" : apiState === "offline" ? "error" : "neutral"}`}>
            {apiState === "online" ? `Live · ${providers.join(" + ")}` : apiState === "offline" ? "API unreachable" : "Checking gateway…"}
          </span>
        </div>
        <h1 className="hero-title">One Gateway.<br />Multiple AI Providers.</h1>
        <p className="hero-lead">
          When 40 product teams call LLM APIs directly, costs spike, outages cascade, prompts drift,
          and PII leaks into logs. Tomato centralizes OpenAI-compatible inference behind routing,
          budgets, guardrails, semantic caching, prompt governance, and async tracing.
        </p>
        <div className="hero-actions">
          <button type="button" onClick={() => navigate("/demo/")}>Explore Demo</button>
          <button type="button" className="ghost" onClick={() => navigate("/developer/")}>Developer Portal</button>
          <a className="btn-link ghost" href="https://github.com/Onkarsawant13/Tomato_AI_Platform" target="_blank" rel="noreferrer">
            GitHub Repository
          </a>
        </div>
      </section>

      <section className="entry-grid" aria-label="Platform experiences">
        <article className="entry-card" onClick={() => navigate("/demo/")}>
          <span className="entry-tag">Public · No Login</span>
          <h2>Explore Demo</h2>
          <p>Walk through routing, circuit breakers, PII redaction, verified smoke evals, isolated refund simulation, and a rate-limited live gateway demo.</p>
          <span className="entry-cta">Open demo portal →</span>
        </article>
        <article className="entry-card" onClick={() => navigate("/developer/")}>
          <span className="entry-tag">Team API Key</span>
          <h2>Developer Playground</h2>
          <p>Generate a limited self-service demo key, test streaming &amp; routes, inspect your team&apos;s own traces and budget, and copy SDK snippets.</p>
          <span className="entry-cta">Open developer portal →</span>
        </article>
        <article className="entry-card" onClick={() => navigate("/dashboard/")}>
          <span className="entry-tag">Admin Key</span>
          <h2>Admin Console</h2>
          <p>Manage teams, API key lifecycle, routing policies, RPM/INR budgets, semantic cache analytics, prompt versions, evaluations, and traces.</p>
          <span className="entry-cta">Open admin console →</span>
        </article>
      </section>

      <section className="card arch-section">
        <div className="row-between">
          <div>
            <h2>System Architecture</h2>
            <p className="note">Stateless data plane backed by PostgreSQL + pgvector, Redis, Redis Streams, and independent workers.</p>
          </div>
          <span className="pill neutral">Zero managed cloud DBs</span>
        </div>
        <div className="arch-diagram" role="img" aria-label="Tomato AI Platform Architecture Diagram">
          <div className="arch-row">
            <div className="arch-node accent">Clients / Evaluators / Portals</div>
            <span className="arch-arrow">→</span>
            <div className="arch-node">Caddy TLS + Nginx Ingress</div>
          </div>
          <div className="arch-connector">↓</div>
          <div className="arch-row wrap">
            <div className="arch-node primary">Gateway (:8000)<br /><small>Auth · RPM · Budget · Guardrails · Cache · Routing</small></div>
            <div className="arch-node">Control Plane (:8001)<br /><small>Teams · Keys · Prompts · Evals · Metrics</small></div>
            <div className="arch-node">Refund Agent (:8002)<br /><small>LangGraph (calls Gateway only)</small></div>
          </div>
          <div className="arch-connector">↓</div>
          <div className="arch-row wrap">
            <div className="arch-node">Gemini 3.5 Flash-Lite<br /><small>&amp; Groq gpt-oss-20b</small></div>
            <div className="arch-node">Redis + Streams<br /><small>Breakers · Quotas · Trace Queue</small></div>
            <div className="arch-node">PostgreSQL + pgvector<br /><small>Ledger · Cache · Prompts · Traces</small></div>
          </div>
          <div className="arch-connector">↓</div>
          <div className="arch-row wrap">
            <div className="arch-node subtle">Trace Worker (Consumer Group + DLQ)</div>
            <div className="arch-node subtle">Eval Worker (Ephemeral Team Keys)</div>
            <div className="arch-node subtle">MCP Analytics (Read-Only, Internal)</div>
          </div>
        </div>
      </section>

      <section className="cap-section">
        <h2>Core Capabilities</h2>
        <div className="cap-grid">
          {CAPABILITIES.map((cap) => (
            <div key={cap.title} className="cap-item">
              <h3>{cap.title}</h3>
              <p>{cap.desc}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="card bench-disclosure">
        <h2>Verified Evidence (No Fabricated Metrics)</h2>
        <div className="kpi-grid">
          <div className="kpi"><span>Synthetic 50-Stream Load*</span><strong>21.62 ms p95</strong><small className="note">0 errors · gateway overhead</small></div>
          <div className="kpi"><span>Automated Test Suite</span><strong>75+ Passed</strong><small className="note">GitHub Actions CI green</small></div>
          <div className="kpi"><span>Live Providers</span><strong>Gemini &amp; Groq</strong><small className="note">Free-tier models active</small></div>
          <div className="kpi"><span>Container Idle RAM</span><strong>~864 MiB</strong><small className="note">10 services on 4 GiB EC2</small></div>
        </div>
        <p className="note" style={{ marginTop: 10, marginBottom: 0 }}>
          *The 50-concurrent-stream p95 overhead (21.62 ms) was measured using an in-process controlled synthetic streaming provider fixture, not live 50-stream AWS traffic.
          All cost figures in the platform represent published standard <strong>reference INR costs</strong>, not actual provider bills.
        </p>
      </section>
    </div>
  );
}
