import { FormEvent, useCallback, useEffect, useState } from "react";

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
  const response = await fetch(path, {
    ...init,
    headers,
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`HTTP ${response.status}: ${detail}`);
  }
  return (await response.json()) as T;
}

export default function App() {
  const [status, setStatus] = useState<ConnectionStatus>("checking");
  const [providers, setProviders] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [adminInput, setAdminInput] = useState("");
  const [adminKey, setAdminKey] = useState("");
  const [adminError, setAdminError] = useState("");
  const [teams, setTeams] = useState<Team[]>([]);
  const [teamId, setTeamId] = useState("");
  const [health, setHealth] = useState<ProviderHealth[]>([]);
  const [policies, setPolicies] = useState<RoutingPolicy[]>([]);
  const [route, setRoute] = useState("default");
  const [strategy, setStrategy] = useState<Strategy>("cheapest");
  const [geminiQuality, setGeminiQuality] = useState("0.5");
  const [groqQuality, setGroqQuality] = useState("0.5");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const load = async () => {
      try {
        const response = await fetch("/api/eval/providers");
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = (await response.json()) as { providers: string[] };
        setProviders(data.providers);
        setStatus("connected");
      } catch (caught) {
        setError(caught instanceof Error ? caught.message : "Unknown connection error");
        setStatus("error");
      }
    };
    void load();
  }, []);

  const loadAdminData = useCallback(async () => {
    if (!adminKey) return;
    try {
      const [teamData, healthData] = await Promise.all([
        adminFetch<{ teams: Team[] }>("/api/admin/teams", adminKey),
        adminFetch<{ providers: ProviderHealth[] }>("/api/admin/providers/health", adminKey),
      ]);
      setTeams(teamData.teams);
      setHealth(healthData.providers);
      setAdminError("");
      if (!teamId && teamData.teams.length) setTeamId(teamData.teams[0].id);
    } catch (caught) {
      setAdminError(caught instanceof Error ? caught.message : "Admin request failed");
    }
  }, [adminKey, teamId]);

  useEffect(() => {
    if (!adminKey) return;
    void loadAdminData();
    const timer = window.setInterval(() => void loadAdminData(), 5000);
    return () => window.clearInterval(timer);
  }, [adminKey, loadAdminData]);

  useEffect(() => {
    if (!adminKey || !teamId) {
      setPolicies([]);
      return;
    }
    void adminFetch<{ policies: RoutingPolicy[] }>(
      `/api/admin/teams/${teamId}/routing-policies`,
      adminKey,
    )
      .then(({ policies: current }) => {
        setPolicies(current);
        const selected = current.find((item) => item.route === route);
        if (selected) {
          setStrategy(selected.strategy);
          setGeminiQuality(String(selected.quality_scores.gemini ?? 0.5));
          setGroqQuality(String(selected.quality_scores.groq ?? 0.5));
        }
      })
      .catch((caught: unknown) => {
        setAdminError(caught instanceof Error ? caught.message : "Unable to load team policies");
      });
  }, [adminKey, teamId, route]);

  const savePolicy = async (event: FormEvent) => {
    event.preventDefault();
    if (!adminKey || !teamId) return;
    setSaving(true);
    setAdminError("");
    try {
      const saved = await adminFetch<RoutingPolicy>(
        `/api/admin/teams/${teamId}/routing-policies`,
        adminKey,
        {
          method: "PUT",
          body: JSON.stringify({
            route,
            strategy,
            quality_scores: {
              gemini: Number(geminiQuality),
              groq: Number(groqQuality),
            },
          }),
        },
      );
      setPolicies((current) => [
        ...current.filter((policy) => policy.route !== saved.route),
        saved,
      ].sort((a, b) => a.route.localeCompare(b.route)));
    } catch (caught) {
      setAdminError(caught instanceof Error ? caught.message : "Unable to save policy");
    } finally {
      setSaving(false);
    }
  };

  const loginAdmin = (event: FormEvent) => {
    event.preventDefault();
    setAdminError("");
    setAdminKey(adminInput.trim());
  };

  return (
    <main className="shell">
      <header>
        <p className="eyebrow">Tomato AI Platform</p>
        <h1>Control dashboard</h1>
      </header>

      <nav aria-label="Dashboard navigation">
        <a className="active" href="/dashboard/">Overview</a>
        <a href="#provider-health">Provider health</a>
        <a href="#routing-policies">Routing policies</a>
      </nav>

      <section className="card">
        <div>
          <p className="label">API connection</p>
          <p className={`status ${status}`}>{status}</p>
        </div>
        {status === "error" && <p className="error">{error}</p>}
      </section>

      <section className="card">
        <div>
          <p className="label">Enabled provider integrations</p>
          {providers.length > 0 ? (
            <ul>
              {providers.map((provider) => (
                <li key={provider}>
                  <strong>{provider}</strong> — {providerModels[provider] ?? "model configurable"}
                </li>
              ))}
            </ul>
          ) : (
            <p>{status === "checking" ? "Loading providers..." : "No provider list returned."}</p>
          )}
          <p className="note">Published rates are reference costs, not actual free-tier charges.</p>
        </div>
      </section>

      <form className="card admin-login" onSubmit={loginAdmin}>
        <label htmlFor="admin-key">Admin API key</label>
        <input
          id="admin-key"
          type="password"
          autoComplete="current-password"
          value={adminInput}
          onChange={(event) => setAdminInput(event.target.value)}
          placeholder="Enter ADMIN_API_KEY"
        />
        <p className="note">The key is used for authenticated management requests and is not persisted.</p>
        <button type="submit">Load admin data</button>
        {adminError && <p className="error" role="alert">{adminError}</p>}
      </form>

      {adminKey && (
        <>
          <section className="card" id="provider-health">
            <div className="wide">
              <p className="label">Provider health (live Redis observations)</p>
              {health.length ? (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Provider</th><th>Availability</th><th>Circuit</th>
                        <th>Observed latency</th><th>Failures</th><th>Fallbacks</th>
                      </tr>
                    </thead>
                    <tbody>
                      {health.map((provider) => (
                        <tr key={provider.name}>
                          <td>{provider.name} <span className="note">{providerModels[provider.name]}</span></td>
                          <td>{provider.availability}</td>
                          <td>{provider.circuit_state}</td>
                          <td>{provider.observed_latency_ms === null ? "No observation" : `${provider.observed_latency_ms.toFixed(1)} ms`}</td>
                          <td>{provider.failure_count}</td>
                          <td>{provider.fallback_count}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : <p>Loading provider health…</p>}
            </div>
          </section>

          <section className="card" id="routing-policies">
            <form className="policy-form" onSubmit={(event) => void savePolicy(event)}>
              <p className="label">Team and route policy</p>
              <label>
                Team
                <select value={teamId} onChange={(event) => setTeamId(event.target.value)}>
                  {teams.map((team) => <option key={team.id} value={team.id}>{team.name}</option>)}
                </select>
              </label>
              <label>
                Route name
                <input value={route} onChange={(event) => setRoute(event.target.value)} required maxLength={120} />
              </label>
              <label>
                Strategy
                <select value={strategy} onChange={(event) => setStrategy(event.target.value as Strategy)}>
                  <option value="cheapest">Cheapest (reference estimate)</option>
                  <option value="fastest">Fastest (observed latency)</option>
                  <option value="best_quality">Best quality (configured score)</option>
                </select>
              </label>
              <div className="quality-inputs">
                <label>Gemini quality (0–1)
                  <input type="number" min="0" max="1" step="0.01" value={geminiQuality} onChange={(event) => setGeminiQuality(event.target.value)} />
                </label>
                <label>Groq quality (0–1)
                  <input type="number" min="0" max="1" step="0.01" value={groqQuality} onChange={(event) => setGroqQuality(event.target.value)} />
                </label>
              </div>
              <button type="submit" disabled={saving || !teamId}>{saving ? "Saving…" : "Save route policy"}</button>
              <p className="note">Configured scores apply only to best_quality; evaluation-driven scores can replace them later.</p>
              {policies.length > 0 && (
                <ul className="policy-list">
                  {policies.map((policy) => (
                    <li key={policy.route}>
                      <button type="button" className="link-button" onClick={() => setRoute(policy.route)}>{policy.route}</button>
                      {" — "}{policy.strategy}
                    </li>
                  ))}
                </ul>
              )}
            </form>
          </section>
        </>
      )}
    </main>
  );
}
