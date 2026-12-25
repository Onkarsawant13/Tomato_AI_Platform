import { FormEvent, useCallback, useEffect, useState } from "react";

type Tab = "overview" | "governance" | "cache" | "prompts" | "traces" | "playground" | "agent";
type ConnectionStatus = "checking" | "connected" | "error";
type Strategy = "cheapest" | "fastest" | "best_quality";

type ProviderHealth = {
  name: "gemini" | "groq";
  configured: boolean;
  availability: "unknown" | "available" | "unavailable" | "unconfigured";
  circuit_state: "CLOSED" | "OPEN" | "HALF_OPEN";
  observed_latency_ms: number | null;
  failure_count: number;
  fallback_count: number;
};

type Team = { id: string; name: string };
type RoutingPolicy = {
  route: string;
  strategy: Strategy;
  quality_scores: Partial<Record<"gemini" | "groq", number>>;
};

type GovernanceData = {
  team_id: string;
  team_name: string;
  budget_period: string;
  rpm_limit: number | null;
  budget_inr: string | null;
  token_budget: number | null;
  guardrail_policy_version: number;
  blocked_topics: string[];
  usage: {
    spent_reference_inr: string | null;
    reserved_reference_inr: string | null;
    conservative_hold_inr: string | null;
    remaining_inr: string | null;
    spent_tokens: number;
    reserved_tokens: number;
    conservative_hold_tokens: number;
    remaining_tokens: number | null;
    cost_basis: string;
  };
};

type OverviewMetrics = {
  total_requests: number;
  error_count: number;
  error_rate: number;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  avg_gateway_overhead_ms: number | null;
  avg_ttft_ms: number | null;
  fallback_count: number;
  fallback_rate: number;
  total_input_tokens: number;
  total_output_tokens: number;
  trace_stream_backlog: number;
  trace_dlq_length: number;
  cache: CacheAnalytics;
  spend_by_team: Array<{
    team_id: string;
    team_name: string;
    reference_spend_inr: string | null;
    input_tokens: number;
    output_tokens: number;
    cost_basis: string;
  }>;
};

type CacheAnalytics = {
  exact_hits: number;
  semantic_hits: number;
  total_hits: number;
  misses: number;
  bypasses: number;
  hit_rate: number;
  avg_exact_latency_ms: number | null;
  avg_semantic_latency_ms: number | null;
  saved_reference_inr?: string | null;
  saved_reference_micro_inr: number;
  active_entries: number;
};

type TraceItem = {
  request_id: string;
  team_id: string | null;
  route: string;
  policy: string;
  requested_model: string;
  provider: string | null;
  model: string | null;
  fallback_used: boolean;
  input_tokens: number | null;
  output_tokens: number | null;
  reference_cost_inr: string | null;
  total_latency_ms: number;
  ttft_ms: number | null;
  gateway_overhead_ms: number | null;
  cache_hit: boolean;
  cache_match_type: string | null;
  prompt_version: string | null;
  status_code: number;
  status: string;
  error_code: string | null;
  guardrail_decisions?: Record<string, unknown>;
  error_message?: string | null;
  created_at: string | null;
};

type LedgerEntry = {
  id: string;
  request_id: string;
  attempt_type: string;
  provider: string;
  model: string;
  input_tokens: number | null;
  output_tokens: number | null;
  usage_status: string;
  reference_cost_inr: string | null;
  cost_basis: string;
  created_at: string | null;
};

type Violation = {
  id: string;
  request_id: string;
  violation_type: string;
  rule: string | null;
  details: Record<string, unknown>;
  created_at: string | null;
};

type PromptRecord = {
  id: string;
  slug: string;
  description: string;
  active_version: number | null;
  versions: Array<{
    id: string;
    version: number;
    system_template: string;
    user_template: string | null;
    variables: string[];
    created_at: string | null;
  }>;
};

type EvalSummary = {
  id: string;
  status: string;
  total_cases: number;
  completed_cases: number;
  models: string[];
  summary: Record<string, {
    prompt_slug: string;
    prompt_version: number;
    requested_model: string;
    accuracy: number | null;
    avg_latency_ms: number | null;
    reference_cost_inr: string | null;
    failures: number;
    attribution_mismatches: number;
  }>;
};

const providerModels: Record<string, string> = {
  gemini: "gemini-3.5-flash-lite",
  groq: "openai/gpt-oss-20b",
};

async function adminFetch<T>(path: string, key: string, init?: RequestInit): Promise<T> {
  const isLoopback = ["localhost", "127.0.0.1", "::1"].includes(window.location.hostname);
  if (window.location.protocol !== "https:" && !isLoopback) {
    throw new Error("Admin access requires HTTPS outside localhost.");
  }
  const headers = new Headers(init?.headers);
  headers.set("Content-Type", "application/json");
  headers.set("Authorization", `Bearer ${key}`);
  const response = await fetch(path, { ...init, headers });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`HTTP ${response.status}: ${detail}`);
  }
  return (await response.json()) as T;
}

function fmtMs(val: number | null | undefined): string {
  return val === null || val === undefined ? "—" : `${val.toFixed(1)} ms`;
}

function fmtPct(val: number | null | undefined): string {
  return val === null || val === undefined ? "—" : `${(val * 100).toFixed(1)}%`;
}

export default function App() {
  const [tab, setTab] = useState<Tab>("overview");
  const [status, setStatus] = useState<ConnectionStatus>("checking");
  const [providers, setProviders] = useState<string[]>([]);
  const [adminInput, setAdminInput] = useState("");
  const [adminKey, setAdminKey] = useState("");
  const [adminError, setAdminError] = useState("");

  const [teams, setTeams] = useState<Team[]>([]);
  const [teamId, setTeamId] = useState("");
  const [health, setHealth] = useState<ProviderHealth[]>([]);
  const [overview, setOverview] = useState<OverviewMetrics | null>(null);

  const [policies, setPolicies] = useState<RoutingPolicy[]>([]);
  const [route, setRoute] = useState("default");
  const [strategy, setStrategy] = useState<Strategy>("cheapest");
  const [geminiQuality, setGeminiQuality] = useState("0.5");
  const [groqQuality, setGroqQuality] = useState("0.5");

  const [gov, setGov] = useState<GovernanceData | null>(null);
  const [rpmInput, setRpmInput] = useState("");
  const [budgetInrInput, setBudgetInrInput] = useState("");
  const [tokenBudgetInput, setTokenBudgetInput] = useState("");
  const [topicsInput, setTopicsInput] = useState("");
  const [ledger, setLedger] = useState<LedgerEntry[]>([]);
  const [violations, setViolations] = useState<Violation[]>([]);

  const [cacheData, setCacheData] = useState<CacheAnalytics | null>(null);
  const [prompts, setPrompts] = useState<PromptRecord[]>([]);
  const [newSlug, setNewSlug] = useState("assistant");
  const [newSysPrompt, setNewSysPrompt] = useState("You are a concise Tomato support assistant.");
  const [evals, setEvals] = useState<EvalSummary[]>([]);

  const [traces, setTraces] = useState<TraceItem[]>([]);
  const [selectedTrace, setSelectedTrace] = useState<TraceItem | null>(null);

  const [pgKey, setPgKey] = useState("");
  const [pgModel, setPgModel] = useState("auto");
  const [pgRoute, setPgRoute] = useState("default");
  const [pgChaos, setPgChaos] = useState("");
  const [pgMessage, setPgMessage] = useState("Explain how Tomato AI gateway handles provider fallback.");
  const [pgOutput, setPgOutput] = useState("");
  const [pgMeta, setPgMeta] = useState("");
  const [pgBusy, setPgBusy] = useState(false);

  const [agentCustomer, setAgentCustomer] = useState("cust_asha");
  const [agentMessage, setAgentMessage] = useState("My order ORD-1001 arrived damaged. Please help me get a refund.");
  const [agentConfirmed, setAgentConfirmed] = useState(false);
  const [agentBusy, setAgentBusy] = useState(false);
  const [agentResult, setAgentResult] = useState<Record<string, unknown> | null>(null);

  useEffect(() => {
    void fetch("/api/eval/providers")
      .then(async (r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const data = (await r.json()) as { providers: string[] };
        setProviders(data.providers);
        setStatus("connected");
      })
      .catch(() => setStatus("error"));
  }, []);

  const refreshCore = useCallback(async () => {
    if (!adminKey) return;
    try {
      const [teamRes, healthRes, ovRes, cacheRes, traceRes] = await Promise.all([
        adminFetch<{ teams: Team[] }>("/api/admin/teams", adminKey),
        adminFetch<{ providers: ProviderHealth[] }>("/api/admin/providers/health", adminKey),
        adminFetch<OverviewMetrics>("/api/admin/metrics/overview", adminKey),
        adminFetch<CacheAnalytics>("/api/admin/cache/analytics", adminKey),
        adminFetch<{ traces: TraceItem[] }>("/api/admin/traces?limit=50", adminKey),
      ]);
      setTeams(teamRes.teams);
      setHealth(healthRes.providers);
      setOverview(ovRes);
      setCacheData(cacheRes);
      setTraces(traceRes.traces);
      setAdminError("");
      if (!teamId && teamRes.teams.length > 0) {
        setTeamId(teamRes.teams[0].id);
      }
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to load admin data");
    }
  }, [adminKey, teamId]);

  const refreshTeamDetails = useCallback(async () => {
    if (!adminKey || !teamId) return;
    try {
      const [polRes, govRes, ledRes, vioRes, prRes, evRes] = await Promise.all([
        adminFetch<{ policies: RoutingPolicy[] }>(`/api/admin/teams/${teamId}/routing-policies`, adminKey),
        adminFetch<GovernanceData>(`/api/admin/teams/${teamId}/governance`, adminKey),
        adminFetch<{ entries: LedgerEntry[] }>(`/api/admin/teams/${teamId}/usage-ledger?limit=30`, adminKey),
        adminFetch<{ violations: Violation[] }>(`/api/admin/policy-violations?team_id=${teamId}&limit=30`, adminKey),
        adminFetch<{ prompts: PromptRecord[] }>(`/api/admin/teams/${teamId}/prompts`, adminKey),
        adminFetch<{ evaluations: EvalSummary[] }>(`/api/admin/teams/${teamId}/evaluations`, adminKey),
      ]);
      setPolicies(polRes.policies);
      setGov(govRes);
      setRpmInput(govRes.rpm_limit === null ? "" : String(govRes.rpm_limit));
      setBudgetInrInput(govRes.budget_inr ?? "");
      setTokenBudgetInput(govRes.token_budget === null ? "" : String(govRes.token_budget));
      setTopicsInput(govRes.blocked_topics.join(", "));
      setLedger(ledRes.entries);
      setViolations(vioRes.violations);
      setPrompts(prRes.prompts);
      setEvals(evRes.evaluations);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to load team governance data");
    }
  }, [adminKey, teamId]);

  useEffect(() => {
    if (!adminKey) return;
    void refreshCore();
    const timer = window.setInterval(() => void refreshCore(), 6000);
    return () => window.clearInterval(timer);
  }, [adminKey, refreshCore]);

  useEffect(() => {
    if (!adminKey || !teamId) return;
    void refreshTeamDetails();
  }, [adminKey, teamId, refreshTeamDetails]);

  const handleLogin = (e: FormEvent) => {
    e.preventDefault();
    setAdminError("");
    setAdminKey(adminInput.trim());
  };

  const handleSavePolicy = async (e: FormEvent) => {
    e.preventDefault();
    if (!adminKey || !teamId) return;
    await adminFetch<RoutingPolicy>(`/api/admin/teams/${teamId}/routing-policies`, adminKey, {
      method: "PUT",
      body: JSON.stringify({
        route,
        strategy,
        quality_scores: { gemini: Number(geminiQuality), groq: Number(groqQuality) },
      }),
    });
    await refreshTeamDetails();
  };

  const handleSaveGovernance = async (e: FormEvent) => {
    e.preventDefault();
    if (!adminKey || !teamId) return;
    const topics = topicsInput.split(",").map((t) => t.trim()).filter(Boolean);
    await adminFetch(`/api/admin/teams/${teamId}/governance`, adminKey, {
      method: "PUT",
      body: JSON.stringify({
        rpm_limit: rpmInput === "" ? null : Number(rpmInput),
        budget_inr: budgetInrInput === "" ? null : budgetInrInput,
        token_budget: tokenBudgetInput === "" ? null : Number(tokenBudgetInput),
        blocked_topics: topics,
      }),
    });
    await refreshTeamDetails();
  };

  const handleCreatePrompt = async (e: FormEvent) => {
    e.preventDefault();
    if (!adminKey || !teamId) return;
    await adminFetch(`/api/admin/teams/${teamId}/prompts`, adminKey, {
      method: "POST",
      body: JSON.stringify({ slug: newSlug, system_template: newSysPrompt, activate: true }),
    });
    await refreshTeamDetails();
  };

  const handlePromote = async (slug: string, version: number) => {
    if (!adminKey || !teamId) return;
    await adminFetch(`/api/admin/teams/${teamId}/prompts/${slug}/promote`, adminKey, {
      method: "POST",
      body: JSON.stringify({ version }),
    });
    await refreshTeamDetails();
  };

  const handleSelectTrace = async (reqId: string) => {
    if (!adminKey) return;
    const detail = await adminFetch<TraceItem>(`/api/admin/traces/${reqId}`, adminKey);
    setSelectedTrace(detail);
  };

  const handlePlayground = async (e: FormEvent) => {
    e.preventDefault();
    setPgBusy(true);
    setPgOutput("");
    setPgMeta("");
    try {
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
        Authorization: `Bearer ${pgKey.trim()}`,
        "X-Tomato-Route": pgRoute,
      };
      if (pgChaos) headers["X-Tomato-Chaos"] = `fail-provider=${pgChaos}`;
      const started = performance.now();
      const resp = await fetch("/v1/chat/completions", {
        method: "POST",
        headers,
        body: JSON.stringify({
          model: pgModel,
          messages: [{ role: "user", content: pgMessage }],
        }),
      });
      const elapsed = performance.now() - started;
      const text = await resp.text();
      setPgMeta(
        `HTTP ${resp.status} · ${elapsed.toFixed(0)} ms · provider=${resp.headers.get("X-Tomato-Served-Provider") ?? "—"} · cache=${resp.headers.get("X-Tomato-Cache") ?? "miss"} · req=${resp.headers.get("X-Tomato-Request-Id") ?? "—"}`,
      );
      setPgOutput(text);
    } catch (err) {
      setPgOutput(err instanceof Error ? err.message : "Request failed");
    } finally {
      setPgBusy(false);
    }
  };

  return (
    <main className="shell">
      <header className="topbar">
        <div>
          <p className="eyebrow">Tomato AI Platform</p>
          <h1>LLM Gateway Control Console</h1>
        </div>
        <div className="status-pill-wrap">
          <span className={`pill ${status}`}>API {status}</span>
          {providers.map((p) => (
            <span key={p} className="pill neutral">{p}: {providerModels[p] ?? "configured"}</span>
          ))}
        </div>
      </header>

      <nav className="tabs" aria-label="Dashboard sections">
        {(["overview", "governance", "cache", "prompts", "traces", "playground", "agent"] as Tab[]).map((t) => (
          <button
            key={t}
            type="button"
            className={tab === t ? "tab active" : "tab"}
            onClick={() => setTab(t)}
          >
            {t.charAt(0).toUpperCase() + t.slice(1)}
          </button>
        ))}
      </nav>

      {!adminKey && tab !== "playground" && tab !== "agent" ? (
        <form className="card login-card" onSubmit={handleLogin}>
          <h2>Admin Authentication</h2>
          <p className="note">Enter <code>ADMIN_API_KEY</code> to load live metrics, governance, prompts, evaluations, and traces. Kept in page memory only (never stored in browser storage).</p>
          <div className="row">
            <input
              type="password"
              value={adminInput}
              onChange={(e) => setAdminInput(e.target.value)}
              placeholder="ADMIN_API_KEY"
            />
            <button type="submit">Unlock console</button>
          </div>
          {adminError && <p className="error">{adminError}</p>}
        </form>
      ) : null}

      {adminError && adminKey && <div className="card error-banner">{adminError}</div>}

      {adminKey && teams.length > 0 && tab !== "playground" && tab !== "agent" && (
        <div className="team-bar">
          <label>
            Active team:
            <select value={teamId} onChange={(e) => setTeamId(e.target.value)}>
              {teams.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select>
          </label>
          <button type="button" className="ghost" onClick={() => { void refreshCore(); void refreshTeamDetails(); }}>Refresh</button>
        </div>
      )}

      {tab === "overview" && adminKey && (
        <div className="grid-stack">
          <div className="kpi-grid">
            <div className="kpi"><span>Requests</span><strong>{overview?.total_requests ?? 0}</strong></div>
            <div className="kpi"><span>p50 Latency</span><strong>{fmtMs(overview?.p50_latency_ms)}</strong></div>
            <div className="kpi"><span>p95 Latency</span><strong>{fmtMs(overview?.p95_latency_ms)}</strong></div>
            <div className="kpi"><span>Error Rate</span><strong>{fmtPct(overview?.error_rate)}</strong></div>
            <div className="kpi"><span>Cache Hit Rate</span><strong>{fmtPct(overview?.cache.hit_rate)}</strong></div>
            <div className="kpi"><span>Fallback Rate</span><strong>{fmtPct(overview?.fallback_rate)}</strong></div>
            <div className="kpi"><span>Trace Backlog</span><strong>{overview?.trace_stream_backlog ?? 0}</strong></div>
            <div className="kpi"><span>Trace DLQ</span><strong>{overview?.trace_dlq_length ?? 0}</strong></div>
          </div>

          <section className="card">
            <h2>Provider Health &amp; Circuit Breakers</h2>
            <p className="note">Live shared Redis observations. Unobserved providers display unknown/— with no synthetic data.</p>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr><th>Provider</th><th>Model</th><th>Availability</th><th>Circuit</th><th>Latency</th><th>Failures</th><th>Fallbacks</th></tr>
                </thead>
                <tbody>
                  {health.map((p) => (
                    <tr key={p.name}>
                      <td><strong>{p.name}</strong></td>
                      <td className="mono">{providerModels[p.name]}</td>
                      <td>{p.availability}</td>
                      <td><span className={`badge ${p.circuit_state.toLowerCase()}`}>{p.circuit_state}</span></td>
                      <td>{fmtMs(p.observed_latency_ms)}</td>
                      <td>{p.failure_count}</td>
                      <td>{p.fallback_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="card">
            <h2>Reference Spend by Team</h2>
            <p className="note">Calculated using published standard reference rates (not actual free-tier billed charges).</p>
            {overview && overview.spend_by_team.length > 0 ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Team</th><th>Input Tokens</th><th>Output Tokens</th><th>Reference Spend (INR)</th></tr></thead>
                  <tbody>
                    {overview.spend_by_team.map((s) => (
                      <tr key={s.team_id}>
                        <td>{s.team_name}</td>
                        <td>{s.input_tokens}</td>
                        <td>{s.output_tokens}</td>
                        <td className="mono">₹{s.reference_spend_inr ?? "0.000000"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">No reported usage ledger entries yet.</p>}
          </section>
        </div>
      )}

      {tab === "governance" && adminKey && (
        <div className="grid-two">
          <form className="card form-stack" onSubmit={(e) => void handleSavePolicy(e)}>
            <h2>Routing Policy</h2>
            <label>Route name<input value={route} onChange={(e) => setRoute(e.target.value)} required /></label>
            <label>Strategy
              <select value={strategy} onChange={(e) => setStrategy(e.target.value as Strategy)}>
                <option value="cheapest">cheapest (reference estimate)</option>
                <option value="fastest">fastest (observed latency)</option>
                <option value="best_quality">best_quality (configured score)</option>
              </select>
            </label>
            <div className="row">
              <label>Gemini quality<input type="number" min="0" max="1" step="0.01" value={geminiQuality} onChange={(e) => setGeminiQuality(e.target.value)} /></label>
              <label>Groq quality<input type="number" min="0" max="1" step="0.01" value={groqQuality} onChange={(e) => setGroqQuality(e.target.value)} /></label>
            </div>
            <button type="submit">Save route policy</button>
            <p className="note">Active routes: {policies.map((p) => `${p.route} (${p.strategy})`).join(", ") || "none"}</p>
          </form>

          <form className="card form-stack" onSubmit={(e) => void handleSaveGovernance(e)}>
            <h2>Rate Limits, Budgets &amp; Blocked Topics</h2>
            <div className="row">
              <label>RPM limit<input type="number" min="0" value={rpmInput} onChange={(e) => setRpmInput(e.target.value)} placeholder="unlimited" /></label>
              <label>INR budget<input type="number" min="0" step="0.000001" value={budgetInrInput} onChange={(e) => setBudgetInrInput(e.target.value)} placeholder="unlimited" /></label>
              <label>Token budget<input type="number" min="0" value={tokenBudgetInput} onChange={(e) => setTokenBudgetInput(e.target.value)} placeholder="unlimited" /></label>
            </div>
            <label>Blocked topics (comma separated)
              <input value={topicsInput} onChange={(e) => setTopicsInput(e.target.value)} placeholder="e.g. medical advice, insider trading" />
            </label>
            <button type="submit">Save governance policy</button>
            {gov && (
              <div className="mini-stats">
                <span>Period: <strong>{gov.budget_period}</strong></span>
                <span>Spent: <strong>₹{gov.usage.spent_reference_inr ?? "0"}</strong></span>
                <span>Reserved: <strong>₹{gov.usage.reserved_reference_inr ?? "0"}</strong></span>
                <span>Remaining: <strong>{gov.usage.remaining_inr ? `₹${gov.usage.remaining_inr}` : "unlimited"}</strong></span>
                <span>Policy v{gov.guardrail_policy_version}</span>
              </div>
            )}
          </form>

          <section className="card span-two">
            <h2>Usage Ledger (Recent)</h2>
            {ledger.length ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Attempt</th><th>Provider / Model</th><th>Tokens (in/out)</th><th>Status</th><th>Ref Cost (INR)</th><th>Basis</th></tr></thead>
                  <tbody>
                    {ledger.map((e) => (
                      <tr key={e.id}>
                        <td>{e.attempt_type}</td>
                        <td className="mono">{e.provider} / {e.model}</td>
                        <td>{e.input_tokens ?? "—"} / {e.output_tokens ?? "—"}</td>
                        <td>{e.usage_status}</td>
                        <td className="mono">{e.reference_cost_inr ? `₹${e.reference_cost_inr}` : "—"}</td>
                        <td>{e.cost_basis}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">No usage ledger entries yet.</p>}
          </section>

          <section className="card span-two">
            <h2>Policy Violations &amp; Guardrail Decisions</h2>
            {violations.length ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Type</th><th>Rule</th><th>Details (redacted)</th><th>Request ID</th></tr></thead>
                  <tbody>
                    {violations.map((v) => (
                      <tr key={v.id}>
                        <td>{v.violation_type}</td>
                        <td>{v.rule ?? "—"}</td>
                        <td className="mono">{JSON.stringify(v.details)}</td>
                        <td className="mono">{v.request_id}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">No policy violations recorded.</p>}
          </section>
        </div>
      )}

      {tab === "cache" && adminKey && (
        <section className="card">
          <h2>Semantic Cache Analytics (pgvector + all-MiniLM-L6-v2)</h2>
          <p className="note">Similarity thresholds alone do not guarantee identical intent. Context-hash, polarity/negation, numeric-token, tool, schema, and chaos guards are strictly enforced.</p>
          <div className="kpi-grid">
            <div className="kpi"><span>Exact Hits</span><strong>{cacheData?.exact_hits ?? 0}</strong></div>
            <div className="kpi"><span>Semantic Hits</span><strong>{cacheData?.semantic_hits ?? 0}</strong></div>
            <div className="kpi"><span>Misses</span><strong>{cacheData?.misses ?? 0}</strong></div>
            <div className="kpi"><span>Bypasses</span><strong>{cacheData?.bypasses ?? 0}</strong></div>
            <div className="kpi"><span>Hit Rate</span><strong>{fmtPct(cacheData?.hit_rate)}</strong></div>
            <div className="kpi"><span>Active Entries</span><strong>{cacheData?.active_entries ?? 0}</strong></div>
            <div className="kpi"><span>Exact Latency</span><strong>{fmtMs(cacheData?.avg_exact_latency_ms)}</strong></div>
            <div className="kpi"><span>Ref Saved (INR)</span><strong>₹{cacheData?.saved_reference_inr ?? "0.000000"}</strong></div>
          </div>
        </section>
      )}

      {tab === "prompts" && adminKey && (
        <div className="grid-stack">
          <form className="card form-stack" onSubmit={(e) => void handleCreatePrompt(e)}>
            <h2>Create Immutable Prompt Version</h2>
            <div className="row">
              <label>Slug<input value={newSlug} onChange={(e) => setNewSlug(e.target.value)} required /></label>
            </div>
            <label>System template (use <code>{"{var}"}</code> placeholders)
              <textarea rows={3} value={newSysPrompt} onChange={(e) => setNewSysPrompt(e.target.value)} required />
            </label>
            <button type="submit">Create &amp; activate new version</button>
          </form>

          <section className="card">
            <h2>Registered Prompts</h2>
            {prompts.length ? prompts.map((p) => (
              <div key={p.id} className="prompt-block">
                <div className="row-between">
                  <strong>{p.slug}</strong>
                  <span className="pill neutral">active: v{p.active_version ?? "—"}</span>
                </div>
                <div className="version-list">
                  {p.versions.map((v) => (
                    <div key={v.id} className="version-row">
                      <span><strong>v{v.version}</strong> — <span className="mono">{v.system_template.slice(0, 90)}</span></span>
                      {p.active_version !== v.version && (
                        <button type="button" className="ghost" onClick={() => void handlePromote(p.slug, v.version)}>Promote v{v.version}</button>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )) : <p className="empty">No prompts created for this team yet.</p>}
          </section>

          <section className="card">
            <h2>Evaluation Comparison Reports</h2>
            {evals.length ? evals.map((ev) => (
              <div key={ev.id} className="eval-block">
                <p><strong>{ev.status.toUpperCase()}</strong> ({ev.completed_cases}/{ev.total_cases} cases)</p>
                <div className="table-wrap">
                  <table>
                    <thead><tr><th>Prompt</th><th>Requested Model</th><th>Accuracy</th><th>Avg Latency</th><th>Ref Cost (INR)</th><th>Failures</th><th>Mismatches</th></tr></thead>
                    <tbody>
                      {Object.values(ev.summary).map((s) => (
                        <tr key={`${s.prompt_slug}@v${s.prompt_version}::${s.requested_model}`}>
                          <td className="mono">{s.prompt_slug}@v{s.prompt_version}</td>
                          <td className="mono">{s.requested_model}</td>
                          <td>{fmtPct(s.accuracy)}</td>
                          <td>{fmtMs(s.avg_latency_ms)}</td>
                          <td className="mono">{s.reference_cost_inr ? `₹${s.reference_cost_inr}` : "—"}</td>
                          <td>{s.failures}</td>
                          <td>{s.attribution_mismatches}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )) : <p className="empty">No evaluation jobs recorded yet.</p>}
          </section>
        </div>
      )}

      {tab === "traces" && adminKey && (
        <div className="grid-stack">
          <section className="card">
            <h2>Recent Request Traces (Async Redis Streams Pipeline)</h2>
            {traces.length ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Request ID</th><th>Route / Policy</th><th>Provider / Model</th><th>Status</th><th>Latency</th><th>Cache</th><th>Prompt</th></tr></thead>
                  <tbody>
                    {traces.map((tr) => (
                      <tr key={tr.request_id} className="clickable" onClick={() => void handleSelectTrace(tr.request_id)}>
                        <td className="mono">{tr.request_id.slice(0, 14)}…</td>
                        <td>{tr.route} / {tr.policy}</td>
                        <td className="mono">{tr.provider ?? "—"} / {tr.model ?? "—"}</td>
                        <td><span className={`badge ${tr.status}`}>{tr.status} ({tr.status_code})</span></td>
                        <td>{fmtMs(tr.total_latency_ms)}</td>
                        <td>{tr.cache_hit ? tr.cache_match_type : "miss"}</td>
                        <td className="mono">{tr.prompt_version ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">No persisted traces yet.</p>}
          </section>

          {selectedTrace && (
            <section className="card">
              <div className="row-between">
                <h2>Trace Detail: <span className="mono">{selectedTrace.request_id}</span></h2>
                <button type="button" className="ghost" onClick={() => setSelectedTrace(null)}>Close</button>
              </div>
              <pre className="json-view">{JSON.stringify(selectedTrace, null, 2)}</pre>
            </section>
          )}
        </div>
      )}

      {tab === "playground" && (
        <form className="card form-stack" onSubmit={(e) => void handlePlayground(e)}>
          <h2>Gateway API Playground</h2>
          <p className="note">Sends a live request directly to <code>POST /v1/chat/completions</code> through the Tomato gateway.</p>
          <div className="row">
            <label>Team API key<input type="password" value={pgKey} onChange={(e) => setPgKey(e.target.value)} placeholder="tm_live_..." required /></label>
            <label>Model<input value={pgModel} onChange={(e) => setPgModel(e.target.value)} /></label>
            <label>Route<input value={pgRoute} onChange={(e) => setPgRoute(e.target.value)} /></label>
            <label>Chaos header
              <select value={pgChaos} onChange={(e) => setPgChaos(e.target.value)}>
                <option value="">none</option>
                <option value="gemini">fail-provider=gemini</option>
                <option value="groq">fail-provider=groq</option>
              </select>
            </label>
          </div>
          <label>Message<textarea rows={3} value={pgMessage} onChange={(e) => setPgMessage(e.target.value)} required /></label>
          <button type="submit" disabled={pgBusy}>{pgBusy ? "Sending…" : "Send request"}</button>
          {pgMeta && <p className="mono note">{pgMeta}</p>}
          {pgOutput && <pre className="json-view">{pgOutput}</pre>}
        </form>
      )}

      {tab === "agent" && (
        <form
          className="card form-stack"
          onSubmit={(e) => {
            e.preventDefault();
            setAgentBusy(true);
            setAgentResult(null);
            void fetch("/api/agent/chat", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                customer_id: agentCustomer,
                message: agentMessage,
                confirmed: agentConfirmed,
              }),
            })
              .then(async (r) => setAgentResult((await r.json()) as Record<string, unknown>))
              .catch((err: unknown) => setAgentResult({ error: err instanceof Error ? err.message : "Agent request failed" }))
              .finally(() => setAgentBusy(false));
          }}
        >
          <h2>LangGraph Refund-Resolution Reference Agent</h2>
          <p className="note">Communicates with LLMs exclusively through Tomato&apos;s OpenAI-compatible gateway. Ownership, eligibility, explicit confirmation, and idempotent writes are enforced in application code.</p>
          <div className="row">
            <label>Customer ID
              <select value={agentCustomer} onChange={(e) => setAgentCustomer(e.target.value)}>
                <option value="cust_asha">cust_asha (ORD-1001 damaged, ORD-1002 delivered, ORD-1003 expired)</option>
                <option value="cust_rohan">cust_rohan (ORD-2001 damaged)</option>
              </select>
            </label>
          </div>
          <label>Customer message<textarea rows={3} value={agentMessage} onChange={(e) => setAgentMessage(e.target.value)} required /></label>
          <label style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
            <input type="checkbox" checked={agentConfirmed} onChange={(e) => setAgentConfirmed(e.target.checked)} />
            I explicitly confirm issuing a refund if eligible
          </label>
          <button type="submit" disabled={agentBusy}>{agentBusy ? "Running agent…" : "Run refund agent"}</button>
          {agentResult && <pre className="json-view">{JSON.stringify(agentResult, null, 2)}</pre>}
        </form>
      )}
    </main>
  );
}
