import { FormEvent, useCallback, useEffect, useState } from "react";

type DevTab = "dashboard" | "playground" | "traces" | "docs";

type TeamMe = {
  team_id: string;
  team_name: string;
  key_prefix: string;
  key_expires_at: string | null;
  rpm_limit: number | null;
  budget_period: string;
  budget_inr: string | null;
  remaining_inr: string | null;
  spent_reference_inr: string | null;
  token_budget: number | null;
  remaining_tokens: number | null;
  spent_tokens: number;
  requests_made: number;
  p50_latency_ms: number | null;
  cache_hit_rate: number;
  eval_hooks_enabled: boolean;
};

type OwnTrace = {
  request_id: string;
  route: string;
  policy: string;
  provider: string | null;
  model: string | null;
  status: string;
  status_code: number;
  total_latency_ms: number;
  input_tokens: number | null;
  output_tokens: number | null;
  cache_hit: boolean;
  cache_match_type: string | null;
  reference_cost_inr: string | null;
  prompt_version: string | null;
  created_at: string | null;
};

type OwnLedger = {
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
};

type GeneratedDemoKey = {
  team_name: string;
  api_key: string;
  rpm_limit: number;
  budget_inr: string;
  token_budget: number;
  expires_at: string;
};

async function teamFetch<T>(path: string, apiKey: string): Promise<T> {
  const resp = await fetch(path, {
    headers: { Authorization: `Bearer ${apiKey}` },
  });
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const b = (await resp.json()) as { detail?: string };
      if (b.detail) msg = b.detail;
    } catch {
      // keep status code message
    }
    throw new Error(msg);
  }
  return (await resp.json()) as T;
}

export default function DeveloperPortal() {
  const [tab, setTab] = useState<DevTab>("dashboard");
  const [keyInput, setKeyInput] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [authError, setAuthError] = useState("");
  const [me, setMe] = useState<TeamMe | null>(null);
  const [traces, setTraces] = useState<OwnTrace[]>([]);
  const [ledger, setLedger] = useState<OwnLedger[]>([]);
  const [loading, setLoading] = useState(false);

  const [genBusy, setGenBusy] = useState(false);
  const [genError, setGenError] = useState("");
  const [genKey, setGenKey] = useState<GeneratedDemoKey | null>(null);

  const [pgModel, setPgModel] = useState("auto");
  const [pgRoute, setPgRoute] = useState("default");
  const [pgChaos, setPgChaos] = useState("");
  const [pgStream, setPgStream] = useState(false);
  const [pgMessage, setPgMessage] = useState("Reply with one sentence explaining why fallback matters.");
  const [pgMeta, setPgMeta] = useState("");
  const [pgOutput, setPgOutput] = useState("");
  const [pgBusy, setPgBusy] = useState(false);
  const [copied, setCopied] = useState("");

  const baseUrl = `${window.location.origin}/v1`;

  const loadTeamData = useCallback(async (key: string) => {
    setLoading(true);
    try {
      const [profile, trRes, ledRes] = await Promise.all([
        teamFetch<TeamMe>("/api/team/me", key),
        teamFetch<{ traces: OwnTrace[] }>("/api/team/traces?limit=50", key),
        teamFetch<{ entries: OwnLedger[] }>("/api/team/usage-ledger?limit=30", key),
      ]);
      setMe(profile);
      setTraces(trRes.traces);
      setLedger(ledRes.entries);
      setAuthError("");
      setApiKey(key);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Authentication failed");
      setMe(null);
      setApiKey("");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!apiKey) return;
    const t = window.setInterval(() => {
      if (!document.hidden) void loadTeamData(apiKey);
    }, 10000);
    return () => window.clearInterval(t);
  }, [apiKey, loadTeamData]);

  const handleLogin = (e: FormEvent) => {
    e.preventDefault();
    void loadTeamData(keyInput.trim());
  };

  const handleLogout = () => {
    setApiKey("");
    setKeyInput("");
    setMe(null);
    setTraces([]);
    setLedger([]);
    setAuthError("");
  };

  const handleGenerateDemoKey = async () => {
    setGenBusy(true);
    setGenError("");
    try {
      const resp = await fetch("/api/public/demo/key", { method: "POST" });
      const data = (await resp.json()) as GeneratedDemoKey & { detail?: string };
      if (!resp.ok) {
        setGenError(data.detail ?? `HTTP ${resp.status}`);
      } else {
        setGenKey(data);
      }
    } catch (err) {
      setGenError(err instanceof Error ? err.message : "Failed to generate demo key");
    } finally {
      setGenBusy(false);
    }
  };

  const handleCopy = (text: string, label: string) => {
    void navigator.clipboard.writeText(text).then(() => {
      setCopied(label);
      window.setTimeout(() => setCopied(""), 2500);
    });
  };

  const handlePlayground = async (e: FormEvent) => {
    e.preventDefault();
    if (!apiKey) return;
    setPgBusy(true);
    setPgOutput("");
    setPgMeta("");
    try {
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
        Authorization: `Bearer ${apiKey}`,
        "X-Tomato-Route": pgRoute,
      };
      if (me?.eval_hooks_enabled && pgChaos) {
        headers["X-Tomato-Chaos"] = `fail-provider=${pgChaos}`;
      }
      const started = performance.now();
      const resp = await fetch("/v1/chat/completions", {
        method: "POST",
        headers,
        body: JSON.stringify({ model: pgModel, stream: pgStream, messages: [{ role: "user", content: pgMessage }] }),
      });
      const metaBase = `HTTP ${resp.status} · provider=${resp.headers.get("X-Tomato-Served-Provider") ?? "—"} · model=${resp.headers.get("X-Tomato-Served-Model") ?? "—"} · cache=${resp.headers.get("X-Tomato-Cache") ?? "miss"}`;
      if (pgStream && resp.ok && resp.body) {
        const reader = resp.body.getReader();
        const dec = new TextDecoder();
        let buf = "";
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          setPgOutput(buf);
        }
        setPgMeta(`${metaBase} · ${(performance.now() - started).toFixed(0)} ms`);
      } else {
        setPgOutput(await resp.text());
        setPgMeta(`${metaBase} · ${(performance.now() - started).toFixed(0)} ms`);
      }
      void loadTeamData(apiKey);
    } catch (err) {
      setPgOutput(err instanceof Error ? err.message : "Request failed");
    } finally {
      setPgBusy(false);
    }
  };

  const pythonSnippet = `from openai import OpenAI\n\nclient = OpenAI(base_url="${baseUrl}", api_key="YOUR_TEAM_API_KEY")\nresp = client.chat.completions.create(\n    model="auto",\n    messages=[{"role": "user", "content": "Hello from Tomato!"}],\n)\nprint(resp.choices[0].message.content)`;
  const jsSnippet = `import OpenAI from "openai";\n\nconst client = new OpenAI({ baseURL: "${baseUrl}", apiKey: process.env.TOMATO_API_KEY });\nconst resp = await client.chat.completions.create({\n  model: "auto",\n  messages: [{ role: "user", content: "Hello from Tomato!" }],\n});\nconsole.log(resp.choices[0].message.content);`;
  const curlSnippet = `curl -N -X POST "${baseUrl}/chat/completions" \\\n  -H "Authorization: Bearer $TOMATO_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '{"model":"auto","stream":true,"messages":[{"role":"user","content":"Count 1 to 3."}]}'`;

  return (
    <div className="grid-stack">
      <div className="page-intro">
        <div>
          <p className="eyebrow">Developer Portal · Team-Scoped Access</p>
          <h1>Build on Tomato Gateway</h1>
          <p className="note">Drop-in OpenAI-compatible API. Credentials stay in page memory only — never written to browser storage.</p>
        </div>
        {me && (
          <div className="row" style={{ flex: "none", alignItems: "center" }}>
            <span className="pill connected">{me.team_name}</span>
            <button type="button" className="ghost" onClick={handleLogout}>Sign out</button>
          </div>
        )}
      </div>

      {copied && <div className="card success-banner">Copied {copied}.</div>}

      {!me && (
        <div className="grid-two">
          <form className="card form-stack" onSubmit={handleLogin}>
            <h2>Sign in with Team API Key</h2>
            <p className="note">Access strictly your own team&apos;s quotas, usage ledger, traces, and playground. Zero admin permissions.</p>
            <label>Team API key
              <input type="password" value={keyInput} onChange={(e) => setKeyInput(e.target.value)} placeholder="tm_live_..." required />
            </label>
            <button type="submit" disabled={loading}>{loading ? "Validating…" : "Open Developer Portal"}</button>
            {authError && <p className="error" role="alert">{authError}</p>}
          </form>

          <div className="card form-stack">
            <h2>Generate a Limited Demo API Key</h2>
            <p className="note">
              Creates an isolated sandbox team with <strong>5 RPM</strong>, <strong>₹2.00 reference budget</strong>,{" "}
              <strong>10,000 tokens</strong>, and <strong>24-hour expiry</strong>. Rate-limited per IP and globally.
            </p>
            <button type="button" className="ghost" onClick={() => void handleGenerateDemoKey()} disabled={genBusy}>
              {genBusy ? "Generating…" : "Generate self-service demo key"}
            </button>
            {genError && <p className="error" role="alert">{genError}</p>}
            {genKey && (
              <div className="key-reveal-banner card" style={{ marginBottom: 0 }}>
                <strong>Copy now (shown once) — expires {genKey.expires_at.slice(0, 16).replace("T", " ")} UTC</strong>
                <input readOnly value={genKey.api_key} className="mono" />
                <div className="row">
                  <button type="button" onClick={() => handleCopy(genKey.api_key, "demo API key")}>Copy key</button>
                  <button type="button" className="ghost" onClick={() => { setKeyInput(genKey.api_key); void loadTeamData(genKey.api_key); }}>
                    Sign in with this key
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      <nav className="tabs" aria-label="Developer portal tabs">
        <button type="button" className={tab === "dashboard" ? "tab active" : "tab"} onClick={() => setTab("dashboard")}>Overview</button>
        <button type="button" className={tab === "playground" ? "tab active" : "tab"} onClick={() => setTab("playground")}>Playground</button>
        <button type="button" className={tab === "traces" ? "tab active" : "tab"} onClick={() => setTab("traces")}>My Traces</button>
        <button type="button" className={tab === "docs" ? "tab active" : "tab"} onClick={() => setTab("docs")}>SDK Docs</button>
      </nav>

      {tab === "dashboard" && me && (
        <div className="grid-stack">
          <div className="kpi-grid">
            <div className="kpi"><span>Requests</span><strong>{me.requests_made}</strong></div>
            <div className="kpi"><span>Remaining INR (ref)</span><strong>{me.remaining_inr ? `₹${me.remaining_inr}` : "unlimited"}</strong></div>
            <div className="kpi"><span>Remaining Tokens</span><strong>{me.remaining_tokens ?? "unlimited"}</strong></div>
            <div className="kpi"><span>Cache Hit Rate</span><strong>{(me.cache_hit_rate * 100).toFixed(1)}%</strong></div>
            <div className="kpi"><span>p50 Latency</span><strong>{me.p50_latency_ms ? `${me.p50_latency_ms.toFixed(1)} ms` : "—"}</strong></div>
            <div className="kpi"><span>RPM Limit</span><strong>{me.rpm_limit ?? "unlimited"}</strong></div>
          </div>
          <section className="card">
            <h2>My Team Usage Ledger</h2>
            <p className="note">Key prefix: <code>{me.key_prefix}…</code>{me.key_expires_at ? ` · Expires ${me.key_expires_at.slice(0, 16).replace("T", " ")} UTC` : ""} · Reference cost estimates only.</p>
            {ledger.length > 0 ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Attempt</th><th>Provider / Model</th><th>Tokens (in/out)</th><th>Status</th><th>Ref Cost (INR)</th></tr></thead>
                  <tbody>
                    {ledger.map((l) => (
                      <tr key={l.id}>
                        <td>{l.attempt_type}</td>
                        <td className="mono">{l.provider} / {l.model}</td>
                        <td>{l.input_tokens ?? "—"} / {l.output_tokens ?? "—"}</td>
                        <td>{l.usage_status}</td>
                        <td className="mono">{l.reference_cost_inr ? `₹${l.reference_cost_inr}` : "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">No usage records yet. Send a request in the Playground tab!</p>}
          </section>
        </div>
      )}

      {tab === "dashboard" && !me && (
        <div className="card"><p className="empty">Sign in above or generate a limited demo key to view your team dashboard.</p></div>
      )}

      {tab === "playground" && (
        <form className="card form-stack" onSubmit={(e) => void handlePlayground(e)}>
          <h2>Team Playground</h2>
          {!me && <p className="note">Sign in with a team API key above to execute requests.</p>}
          <div className="row">
            <label>Model
              <select value={pgModel} onChange={(e) => setPgModel(e.target.value)}>
                <option value="auto">auto (team routing policy)</option>
                <option value="gemini-3.5-flash-lite">gemini-3.5-flash-lite</option>
                <option value="openai/gpt-oss-20b">openai/gpt-oss-20b</option>
              </select>
            </label>
            <label>Route<input value={pgRoute} onChange={(e) => setPgRoute(e.target.value)} /></label>
            {me?.eval_hooks_enabled && (
              <label>Chaos test
                <select value={pgChaos} onChange={(e) => setPgChaos(e.target.value)}>
                  <option value="">none</option>
                  <option value="gemini">fail-provider=gemini</option>
                  <option value="groq">fail-provider=groq</option>
                </select>
              </label>
            )}
            <label className="check-label" style={{ alignSelf: "flex-end", paddingBottom: 8 }}>
              <input type="checkbox" checked={pgStream} onChange={(e) => setPgStream(e.target.checked)} />
              SSE Streaming
            </label>
          </div>
          <label>Message<textarea rows={3} value={pgMessage} onChange={(e) => setPgMessage(e.target.value)} required /></label>
          <button type="submit" disabled={pgBusy || !apiKey}>{pgBusy ? "Sending…" : "Send request"}</button>
          {pgMeta && <p className="mono note">{pgMeta}</p>}
          {pgOutput && <pre className="json-view">{pgOutput}</pre>}
        </form>
      )}

      {tab === "traces" && (
        <section className="card">
          <h2>My Team Traces</h2>
          {!me ? (
            <p className="empty">Sign in with your team API key to view your own traces.</p>
          ) : traces.length > 0 ? (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Request ID</th><th>Route / Policy</th><th>Provider / Model</th><th>Status</th><th>Latency</th><th>Cache</th><th>Ref Cost</th></tr></thead>
                <tbody>
                  {traces.map((t) => (
                    <tr key={t.request_id}>
                      <td className="mono">{t.request_id.slice(0, 14)}…</td>
                      <td>{t.route} / {t.policy}</td>
                      <td className="mono">{t.provider ?? "—"} / {t.model ?? "—"}</td>
                      <td><span className={`badge ${t.status}`}>{t.status} ({t.status_code})</span></td>
                      <td>{t.total_latency_ms.toFixed(1)} ms</td>
                      <td>{t.cache_hit ? t.cache_match_type : "miss"}</td>
                      <td className="mono">{t.reference_cost_inr ? `₹${t.reference_cost_inr}` : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <p className="empty">No traces recorded for this team yet.</p>}
        </section>
      )}

      {tab === "docs" && (
        <div className="grid-stack">
          <div className="card form-stack">
            <div className="row-between">
              <h2 style={{ margin: 0 }}>Base URL</h2>
              <button type="button" className="ghost" onClick={() => handleCopy(baseUrl, "Base URL")}>Copy Base URL</button>
            </div>
            <pre className="json-view">{baseUrl}</pre>
          </div>
          <div className="card">
            <div className="row-between"><h2>Python OpenAI SDK</h2><button type="button" className="ghost" onClick={() => handleCopy(pythonSnippet, "Python snippet")}>Copy</button></div>
            <pre className="json-view">{pythonSnippet}</pre>
          </div>
          <div className="card">
            <div className="row-between"><h2>JavaScript OpenAI SDK</h2><button type="button" className="ghost" onClick={() => handleCopy(jsSnippet, "JS snippet")}>Copy</button></div>
            <pre className="json-view">{jsSnippet}</pre>
          </div>
          <div className="card">
            <div className="row-between"><h2>Streaming cURL</h2><button type="button" className="ghost" onClick={() => handleCopy(curlSnippet, "cURL snippet")}>Copy</button></div>
            <pre className="json-view">{curlSnippet}</pre>
          </div>
          <div className="card">
            <h2>Common HTTP Status Codes</h2>
            <ul className="clean-list">
              <li><strong>401</strong> — Missing, invalid, revoked, or expired Bearer API key.</li>
              <li><strong>400</strong> — Blocked topic violation (<code>content_policy_violation</code>) or invalid JSON schema.</li>
              <li><strong>429</strong> — RPM rate limit (<code>Retry-After</code> header) or team budget exhausted (<code>insufficient_quota</code>).</li>
              <li><strong>503</strong> — Shared Redis state unavailable (fails closed) or all provider circuit breakers open.</li>
              <li><strong>504</strong> — Overall request deadline exceeded.</li>
            </ul>
          </div>
        </div>
      )}
    </div>
  );
}
