import { useEffect, useState } from "react";

type ConnectionStatus = "checking" | "connected" | "error";

const providerModels: Record<string, string> = {
  gemini: "gemini-3.5-flash-lite",
  groq: "openai/gpt-oss-20b",
};

export default function App() {
  const [status, setStatus] = useState<ConnectionStatus>("checking");
  const [providers, setProviders] = useState<string[]>([]);
  const [error, setError] = useState("");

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

  return (
    <main className="shell">
      <header>
        <p className="eyebrow">Tomato AI Platform</p>
        <h1>Control dashboard</h1>
      </header>

      <nav aria-label="Dashboard navigation">
        <a className="active" href="/dashboard/">Overview</a>
        <a href="/dashboard/">Providers</a>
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
    </main>
  );
}
