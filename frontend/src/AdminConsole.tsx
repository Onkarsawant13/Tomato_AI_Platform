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

type Team = {
  id: string;
  name: string;
  rpm_limit: number | null;
  budget_inr: string | null;
  token_budget: number | null;
  blocked_topics: string[];
  active_api_keys: number;
  revoked_api_keys: number;
  created_at: string | null;
};

type TeamApiKey = {
  id: string;
  key_prefix: string;
  revoked: boolean;
  created_at: string | null;
};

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
  trace_stream_lag?: number;
  trace_stream_pending?: number;
  trace_stream_retained?: number;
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
  total_tokens?: number | null;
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

type EvalDataset = { id: string; name: string; description: string; case_count: number; created_at: string | null };

type EvalSummary = {
  id: string;
  status: string;
  total_cases: number;
  completed_cases: number;
  models: string[];
  error_message?: string | null;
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

type MockOrder = {
  order_code: string;
  customer_id: string;
  item_summary: string;
  amount_inr: string;
  status: string;
  delivered_at: string | null;
};

type AgentResponse = {
  answer?: string;
  tool_executions?: Array<{ tool: string; arguments: Record<string, unknown>; result: Record<string, unknown> }>;
  gateway_request_ids?: string[];
  iterations?: number;
  detail?: string;
  error?: string;
};

const providerModels: Record<string, string> = {
  gemini: "gemini-3.5-flash-lite",
  groq: "openai/gpt-oss-20b",
};

const DEFAULT_EVAL_CASES = JSON.stringify(
  [
    { input_text: "What is the refund decision?", expected_output: "REFUND_OK" },
  ],
  null,
  2,
);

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
    let msg = `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) msg = `HTTP ${response.status}: ${body.detail}`;
    } catch {
      const text = await response.text();
      if (text) msg = `HTTP ${response.status}: ${text.slice(0, 200)}`;
    }
    throw new Error(msg);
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
  const [notice, setNotice] = useState("");
  const [loadingCore, setLoadingCore] = useState(false);
  const [lastUpdated, setLastUpdated] = useState<string>("");
  const [policyDirty, setPolicyDirty] = useState(false);
  const [govDirty, setGovDirty] = useState(false);

  const [teams, setTeams] = useState<Team[]>([]);
  const [teamId, setTeamId] = useState("");
  const [apiKeys, setApiKeys] = useState<TeamApiKey[]>([]);
  const [revealedKey, setRevealedKey] = useState<{ teamName: string; rawKey: string } | null>(null);
  const [showCreateTeam, setShowCreateTeam] = useState(false);
  const [newTeamName, setNewTeamName] = useState("");
  const [newTeamRpm, setNewTeamRpm] = useState("60");
  const [newTeamBudgetInr, setNewTeamBudgetInr] = useState("100");
  const [newTeamTokenBudget, setNewTeamTokenBudget] = useState("");
  const [newTeamTopics, setNewTeamTopics] = useState("");
  const [newTeamStrategy, setNewTeamStrategy] = useState<Strategy>("cheapest");
  const [creatingTeam, setCreatingTeam] = useState(false);

  const [health, setHealth] = useState<ProviderHealth[]>([]);
  const [overview, setOverview] = useState<OverviewMetrics | null>(null);

  const [policies, setPolicies] = useState<RoutingPolicy[]>([]);
  const [route, setRoute] = useState("default");
  const [strategy, setStrategy] = useState<Strategy>("cheapest");
  const [geminiQuality, setGeminiQuality] = useState("0.5");
  const [groqQuality, setGroqQuality] = useState("0.5");
  const [savingPolicy, setSavingPolicy] = useState(false);

  const [gov, setGov] = useState<GovernanceData | null>(null);
  const [rpmInput, setRpmInput] = useState("");
  const [budgetInrInput, setBudgetInrInput] = useState("");
  const [tokenBudgetInput, setTokenBudgetInput] = useState("");
  const [topicsInput, setTopicsInput] = useState("");
  const [savingGov, setSavingGov] = useState(false);
  const [ledger, setLedger] = useState<LedgerEntry[]>([]);
  const [violations, setViolations] = useState<Violation[]>([]);

  const [cacheData, setCacheData] = useState<CacheAnalytics | null>(null);
  const [prompts, setPrompts] = useState<PromptRecord[]>([]);
  const [newSlug, setNewSlug] = useState("assistant");
  const [newSysPrompt, setNewSysPrompt] = useState("You are a concise Tomato support assistant.");
  const [datasets, setDatasets] = useState<EvalDataset[]>([]);
  const [dsName, setDsName] = useState("smoke-eval");
  const [dsCasesJson, setDsCasesJson] = useState(DEFAULT_EVAL_CASES);
  const [evals, setEvals] = useState<EvalSummary[]>([]);
  const [evalDatasetId, setEvalDatasetId] = useState("");
  const [evalPromptSlug, setEvalPromptSlug] = useState("");
  const [evalVersions, setEvalVersions] = useState("1");
  const [evalUseGemini, setEvalUseGemini] = useState(true);
  const [evalUseGroq, setEvalUseGroq] = useState(true);

  const [traces, setTraces] = useState<TraceItem[]>([]);
  const [traceStatusFilter, setTraceStatusFilter] = useState("");
  const [traceProviderFilter, setTraceProviderFilter] = useState("");
  const [selectedTrace, setSelectedTrace] = useState<TraceItem | null>(null);

  const [pgKey, setPgKey] = useState("");
  const [pgModel, setPgModel] = useState("auto");
  const [pgRoute, setPgRoute] = useState("default");
  const [pgPromptSlug, setPgPromptSlug] = useState("");
  const [pgPromptVersion, setPgPromptVersion] = useState("");
  const [pgChaos, setPgChaos] = useState("");
  const [pgStream, setPgStream] = useState(false);
  const [pgMessage, setPgMessage] = useState("Explain how Tomato AI gateway handles provider fallback.");
  const [pgOutput, setPgOutput] = useState("");
  const [pgMeta, setPgMeta] = useState("");
  const [pgBusy, setPgBusy] = useState(false);

  const [agentCustomer, setAgentCustomer] = useState("cust_asha");
  const [agentOrders, setAgentOrders] = useState<MockOrder[]>([]);
  const [agentOrdersErr, setAgentOrdersErr] = useState("");
  const [agentMessage, setAgentMessage] = useState("My order ORD-1001 arrived damaged. Please check eligibility.");
  const [agentConfirmed, setAgentConfirmed] = useState(false);
  const [agentBusy, setAgentBusy] = useState(false);
  const [agentResult, setAgentResult] = useState<AgentResponse | null>(null);

  const flashNotice = (msg: string) => {
    setNotice(msg);
    setAdminError("");
    window.setTimeout(() => setNotice((cur) => (cur === msg ? "" : cur)), 5000);
  };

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

  const loadAgentOrders = useCallback(async (cid: string) => {
    setAgentOrdersErr("");
    try {
      const r = await fetch(`/api/agent/orders?customer_id=${encodeURIComponent(cid)}`);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = (await r.json()) as { orders: MockOrder[] };
      setAgentOrders(d.orders);
    } catch (err) {
      setAgentOrders([]);
      setAgentOrdersErr(err instanceof Error ? err.message : "Failed to load orders");
    }
  }, []);

  useEffect(() => {
    if (tab === "agent") {
      void loadAgentOrders(agentCustomer);
    }
  }, [tab, agentCustomer, loadAgentOrders]);

  const refreshCore = useCallback(async () => {
    if (!adminKey) return;
    setLoadingCore(true);
    try {
      const traceParams = new URLSearchParams({ limit: "50" });
      if (traceStatusFilter) traceParams.set("status", traceStatusFilter);
      if (traceProviderFilter) traceParams.set("provider", traceProviderFilter);
      const [teamRes, healthRes, ovRes, cacheRes, traceRes] = await Promise.all([
        adminFetch<{ teams: Team[] }>("/api/admin/teams", adminKey),
        adminFetch<{ providers: ProviderHealth[] }>("/api/admin/providers/health", adminKey),
        adminFetch<OverviewMetrics>("/api/admin/metrics/overview", adminKey),
        adminFetch<CacheAnalytics>("/api/admin/cache/analytics", adminKey),
        adminFetch<{ traces: TraceItem[] }>(`/api/admin/traces?${traceParams.toString()}`, adminKey),
      ]);
      setTeams(teamRes.teams);
      setHealth(healthRes.providers);
      setOverview(ovRes);
      setCacheData(cacheRes);
      setTraces(traceRes.traces);
      setAdminError("");
      setLastUpdated(new Date().toLocaleTimeString());
      if ((!teamId || !teamRes.teams.some((t) => t.id === teamId)) && teamRes.teams.length > 0) {
        setTeamId(teamRes.teams[0].id);
      }
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to load admin data");
    } finally {
      setLoadingCore(false);
    }
  }, [adminKey, teamId, traceStatusFilter, traceProviderFilter]);

  const refreshTeamDetails = useCallback(async () => {
    if (!adminKey || !teamId) return;
    try {
      const [polRes, govRes, keyRes, ledRes, vioRes, prRes, dsRes, evRes] = await Promise.all([
        adminFetch<{ policies: RoutingPolicy[] }>(`/api/admin/teams/${teamId}/routing-policies`, adminKey),
        adminFetch<GovernanceData>(`/api/admin/teams/${teamId}/governance`, adminKey),
        adminFetch<{ api_keys: TeamApiKey[] }>(`/api/admin/teams/${teamId}/api-keys`, adminKey),
        adminFetch<{ entries: LedgerEntry[] }>(`/api/admin/teams/${teamId}/usage-ledger?limit=30`, adminKey),
        adminFetch<{ violations: Violation[] }>(`/api/admin/policy-violations?team_id=${teamId}&limit=30`, adminKey),
        adminFetch<{ prompts: PromptRecord[] }>(`/api/admin/teams/${teamId}/prompts`, adminKey),
        adminFetch<{ datasets: EvalDataset[] }>(`/api/admin/teams/${teamId}/eval-datasets`, adminKey),
        adminFetch<{ evaluations: EvalSummary[] }>(`/api/admin/teams/${teamId}/evaluations`, adminKey),
      ]);
      setPolicies(polRes.policies);
      if (!policyDirty) {
        const selectedPol = polRes.policies.find((p) => p.route === route);
        if (selectedPol) {
          setStrategy(selectedPol.strategy);
          setGeminiQuality(String(selectedPol.quality_scores.gemini ?? 0.5));
          setGroqQuality(String(selectedPol.quality_scores.groq ?? 0.5));
        }
      }
      setGov(govRes);
      setApiKeys(keyRes.api_keys);
      if (!govDirty) {
        setRpmInput(govRes.rpm_limit === null ? "" : String(govRes.rpm_limit));
        setBudgetInrInput(govRes.budget_inr ?? "");
        setTokenBudgetInput(govRes.token_budget === null ? "" : String(govRes.token_budget));
        setTopicsInput(govRes.blocked_topics.join(", "));
      }
      setLedger(ledRes.entries);
      setViolations(vioRes.violations);
      setPrompts(prRes.prompts);
      if (!evalPromptSlug && prRes.prompts.length > 0) setEvalPromptSlug(prRes.prompts[0].slug);
      setDatasets(dsRes.datasets);
      if (!evalDatasetId && dsRes.datasets.length > 0) setEvalDatasetId(dsRes.datasets[0].id);
      setEvals(evRes.evaluations);
      setLastUpdated(new Date().toLocaleTimeString());
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to load team details");
    }
  }, [adminKey, teamId, route, evalDatasetId, evalPromptSlug, policyDirty, govDirty]);

  // Reset dirty flags when switching teams or routes.
  useEffect(() => {
    setGovDirty(false);
    setPolicyDirty(false);
  }, [teamId]);

  useEffect(() => {
    setPolicyDirty(false);
  }, [route]);

  // Auto-refresh core metrics/health/traces every 8s (pauses when tab is backgrounded).
  useEffect(() => {
    if (!adminKey) return;
    void refreshCore();
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      void refreshCore();
    }, 8000);
    return () => window.clearInterval(timer);
  }, [adminKey, refreshCore]);

  useEffect(() => {
    if (!adminKey || !teamId) return;
    void refreshTeamDetails();
  }, [adminKey, teamId, refreshTeamDetails]);

  // Auto-refresh team details faster (4s) while an evaluation job is queued/running;
  // never overwrites dirty form inputs.
  useEffect(() => {
    if (!adminKey || !teamId) return;
    const hasActiveEval = evals.some((ev) => ev.status === "queued" || ev.status === "running");
    const intervalMs = hasActiveEval ? 4000 : 12000;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      void refreshTeamDetails();
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [adminKey, teamId, evals, refreshTeamDetails]);

  const handleLogin = (e: FormEvent) => {
    e.preventDefault();
    setAdminError("");
    setAdminKey(adminInput.trim());
  };

  const handleLogout = () => {
    setAdminKey("");
    setAdminInput("");
    setRevealedKey(null);
    setTeams([]);
    setTeamId("");
    setAdminError("");
    setNotice("");
  };

  const handleCreateTeam = async (e: FormEvent) => {
    e.preventDefault();
    if (!adminKey) return;
    setCreatingTeam(true);
    setAdminError("");
    try {
      const topics = newTeamTopics.split(",").map((t) => t.trim()).filter(Boolean);
      const created = await adminFetch<{ id: string; name: string; api_key: string }>(
        "/api/admin/teams",
        adminKey,
        {
          method: "POST",
          body: JSON.stringify({
            name: newTeamName.trim(),
            rpm_limit: newTeamRpm === "" ? null : Number(newTeamRpm),
            budget_inr: newTeamBudgetInr === "" ? null : newTeamBudgetInr,
            token_budget: newTeamTokenBudget === "" ? null : Number(newTeamTokenBudget),
            blocked_topics: topics,
            default_strategy: newTeamStrategy,
          }),
        },
      );
      setRevealedKey({ teamName: created.name, rawKey: created.api_key });
      setTeamId(created.id);
      setNewTeamName("");
      setNewTeamTopics("");
      setShowCreateTeam(false);
      await refreshCore();
      flashNotice(`Created team "${created.name}" and generated its first API key.`);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to create team");
    } finally {
      setCreatingTeam(false);
    }
  };

  const handleGenerateKey = async () => {
    if (!adminKey || !teamId) return;
    try {
      const created = await adminFetch<{ api_key: string }>(
        `/api/admin/teams/${teamId}/api-keys`,
        adminKey,
        { method: "POST", body: "{}" },
      );
      const activeTeam = teams.find((t) => t.id === teamId);
      setRevealedKey({ teamName: activeTeam?.name ?? teamId, rawKey: created.api_key });
      await refreshTeamDetails();
      await refreshCore();
      flashNotice("Generated new API key. Copy it now — it will not be shown again.");
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to generate API key");
    }
  };

  const handleRevokeKey = async (keyId: string, prefix: string) => {
    if (!adminKey || !teamId) return;
    if (!window.confirm(`Revoke API key ${prefix}…? Clients using it will immediately receive HTTP 401.`)) return;
    try {
      await adminFetch(`/api/admin/teams/${teamId}/api-keys/${keyId}/revoke`, adminKey, { method: "POST" });
      await refreshTeamDetails();
      await refreshCore();
      flashNotice(`Revoked API key ${prefix}….`);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to revoke API key");
    }
  };

  const handleSavePolicy = async (e: FormEvent) => {
    e.preventDefault();
    if (!adminKey || !teamId) return;
    setSavingPolicy(true);
    try {
      await adminFetch<RoutingPolicy>(`/api/admin/teams/${teamId}/routing-policies`, adminKey, {
        method: "PUT",
        body: JSON.stringify({
          route,
          strategy,
          quality_scores: { gemini: Number(geminiQuality), groq: Number(groqQuality) },
        }),
      });
      setPolicyDirty(false);
      await refreshTeamDetails();
      flashNotice(`Saved routing policy "${route}" (${strategy}).`);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to save routing policy");
    } finally {
      setSavingPolicy(false);
    }
  };

  const handleSaveGovernance = async (e: FormEvent) => {
    e.preventDefault();
    if (!adminKey || !teamId) return;
    setSavingGov(true);
    try {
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
      setGovDirty(false);
      await refreshTeamDetails();
      await refreshCore();
      flashNotice("Saved RPM, budgets, and blocked-topic policy.");
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to save governance policy");
    } finally {
      setSavingGov(false);
    }
  };

  const handleCreatePrompt = async (e: FormEvent) => {
    e.preventDefault();
    if (!adminKey || !teamId) return;
    try {
      const res = await adminFetch<{ slug: string; version: number }>(
        `/api/admin/teams/${teamId}/prompts`,
        adminKey,
        { method: "POST", body: JSON.stringify({ slug: newSlug.trim(), system_template: newSysPrompt, activate: true }) },
      );
      setEvalPromptSlug(res.slug);
      await refreshTeamDetails();
      flashNotice(`Created & activated prompt ${res.slug}@v${res.version}.`);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to create prompt");
    }
  };

  const handlePromote = async (slug: string, version: number) => {
    if (!adminKey || !teamId) return;
    try {
      await adminFetch(`/api/admin/teams/${teamId}/prompts/${slug}/promote`, adminKey, {
        method: "POST",
        body: JSON.stringify({ version }),
      });
      await refreshTeamDetails();
      flashNotice(`Promoted ${slug} to v${version} (live immediately, no restart).`);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to promote prompt");
    }
  };

  const handleCreateDataset = async (e: FormEvent) => {
    e.preventDefault();
    if (!adminKey || !teamId) return;
    try {
      const parsed = JSON.parse(dsCasesJson) as Array<{ input_text: string; expected_output: string }>;
      const ds = await adminFetch<{ id: string; name: string; case_count: number }>(
        `/api/admin/teams/${teamId}/eval-datasets`,
        adminKey,
        { method: "POST", body: JSON.stringify({ name: dsName.trim(), cases: parsed }) },
      );
      setEvalDatasetId(ds.id);
      await refreshTeamDetails();
      flashNotice(`Created dataset "${ds.name}" with ${ds.case_count} case(s).`);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Invalid dataset JSON or request failed");
    }
  };

  const handleRunEvaluation = async (e: FormEvent) => {
    e.preventDefault();
    if (!adminKey || !teamId || !evalDatasetId || !evalPromptSlug) return;
    const models: string[] = [];
    if (evalUseGemini) models.push("gemini-3.5-flash-lite");
    if (evalUseGroq) models.push("openai/gpt-oss-20b");
    if (!models.length) {
      setAdminError("Select at least one model to evaluate.");
      return;
    }
    const versions = evalVersions
      .split(",")
      .map((s) => Number(s.trim().replace(/^v/i, "")))
      .filter((n) => Number.isInteger(n) && n >= 1);
    if (!versions.length) {
      setAdminError("Enter one or more prompt version numbers (e.g. 1, 2).");
      return;
    }
    try {
      const ev = await adminFetch<{ id: string; total_cases: number }>(
        `/api/admin/teams/${teamId}/evaluations`,
        adminKey,
        {
          method: "POST",
          body: JSON.stringify({
            dataset_id: evalDatasetId,
            prompt_versions: versions.map((v) => ({ prompt_slug: evalPromptSlug, version: v })),
            models,
          }),
        },
      );
      await refreshTeamDetails();
      flashNotice(`Queued evaluation job (${ev.total_cases} case runs) for eval-worker.`);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to launch evaluation");
    }
  };

  const handleSelectTrace = async (reqId: string) => {
    if (!adminKey) return;
    try {
      const detail = await adminFetch<TraceItem>(`/api/admin/traces/${reqId}`, adminKey);
      setSelectedTrace(detail);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "Failed to load trace detail");
    }
  };

  const buildCurl = () => {
    const hdrs = [`-H "Content-Type: application/json"`, `-H "Authorization: Bearer $TOMATO_API_KEY"`];
    if (pgRoute && pgRoute !== "default") hdrs.push(`-H "X-Tomato-Route: ${pgRoute}"`);
    if (pgChaos) hdrs.push(`-H "X-Tomato-Chaos: fail-provider=${pgChaos}"`);
    if (pgPromptSlug) hdrs.push(`-H "X-Tomato-Prompt: ${pgPromptSlug}"`);
    if (pgPromptVersion) hdrs.push(`-H "X-Tomato-Prompt-Version: ${pgPromptVersion}"`);
    const body = JSON.stringify({ model: pgModel, stream: pgStream, messages: [{ role: "user", content: pgMessage }] });
    return `curl ${pgStream ? "-N " : "-sS "}-X POST "${window.location.origin}/v1/chat/completions" \\\n  ${hdrs.join(" \\\n  ")} \\\n  -d '${body}'`;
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
      if (pgPromptSlug.trim()) headers["X-Tomato-Prompt"] = pgPromptSlug.trim();
      if (pgPromptVersion.trim()) headers["X-Tomato-Prompt-Version"] = pgPromptVersion.trim();
      const started = performance.now();
      const resp = await fetch("/v1/chat/completions", {
        method: "POST",
        headers,
        body: JSON.stringify({
          model: pgModel,
          stream: pgStream,
          messages: [{ role: "user", content: pgMessage }],
        }),
      });
      const baseMeta = `HTTP ${resp.status} · provider=${resp.headers.get("X-Tomato-Served-Provider") ?? "—"} · model=${resp.headers.get("X-Tomato-Served-Model") ?? "—"} · cache=${resp.headers.get("X-Tomato-Cache") ?? "miss"} · prompt=${resp.headers.get("X-Tomato-Prompt-Version") ?? "—"} · req=${resp.headers.get("X-Tomato-Request-Id") ?? "—"}`;
      if (pgStream && resp.ok && resp.body) {
        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          setPgOutput(buffer);
        }
        setPgMeta(`${baseMeta} · ${(performance.now() - started).toFixed(0)} ms`);
      } else {
        const text = await resp.text();
        setPgOutput(text);
        setPgMeta(`${baseMeta} · ${(performance.now() - started).toFixed(0)} ms`);
      }
    } catch (err) {
      setPgOutput(err instanceof Error ? err.message : "Request failed");
    } finally {
      setPgBusy(false);
    }
  };

  const handleCopy = (val: string, label: string) => {
    void navigator.clipboard.writeText(val).then(() => flashNotice(`Copied ${label} to clipboard.`));
  };

  return (
    <div className="admin-shell">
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

      {notice && <div className="card success-banner" role="status">{notice}</div>}
      {adminError && adminKey && <div className="card error-banner" role="alert">{adminError}</div>}

      {revealedKey && (
        <div className="card key-reveal-banner" role="alert">
          <div className="row-between">
            <strong>New API key for &ldquo;{revealedKey.teamName}&rdquo; — copy now (shown only once!)</strong>
            <button type="button" className="ghost" onClick={() => setRevealedKey(null)}>Dismiss</button>
          </div>
          <div className="row">
            <input readOnly value={revealedKey.rawKey} className="mono" />
            <button type="button" onClick={() => handleCopy(revealedKey.rawKey, "API key")}>Copy key</button>
            <button
              type="button"
              className="ghost"
              onClick={() => {
                setPgKey(revealedKey.rawKey);
                setTab("playground");
                flashNotice("Loaded key into Playground.");
              }}
            >
              Use in Playground
            </button>
          </div>
        </div>
      )}

      {!adminKey && tab !== "playground" && tab !== "agent" ? (
        <form className="card login-card" onSubmit={handleLogin}>
          <h2>Admin Authentication</h2>
          <p className="note">Enter <code>ADMIN_API_KEY</code> to manage teams, API keys, budgets, routing policies, prompts, evaluations, and traces. Kept in page memory only (never stored in browser storage).</p>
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

      {adminKey && tab !== "playground" && tab !== "agent" && (
        <div className="team-bar">
          <div className="row" style={{ alignItems: "center", flex: 1 }}>
            {teams.length > 0 ? (
              <label style={{ flexDirection: "row", alignItems: "center", gap: 8, margin: 0 }}>
                Active team:
                <select value={teamId} onChange={(e) => setTeamId(e.target.value)}>
                  {teams.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name} ({t.rpm_limit ?? "∞"} RPM · {t.budget_inr ? `₹${t.budget_inr}` : "∞ budget"} · {t.active_api_keys} key{t.active_api_keys === 1 ? "" : "s"})
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <span className="note" style={{ margin: 0 }}>
                {loadingCore ? "Loading teams…" : "No teams yet — create your first team to begin."}
              </span>
            )}
          </div>
          <div className="row" style={{ flex: "none", alignItems: "center" }}>
            {lastUpdated && <span className="note" style={{ margin: 0 }}>Updated {lastUpdated}</span>}
            <button type="button" onClick={() => setShowCreateTeam((v) => !v)}>
              {showCreateTeam ? "Close form" : "+ New team"}
            </button>
            <button type="button" className="ghost" onClick={() => { void refreshCore(); void refreshTeamDetails(); }} disabled={loadingCore}>
              {loadingCore ? "Refreshing…" : "Refresh"}
            </button>
            <button type="button" className="ghost" onClick={handleLogout}>Lock</button>
          </div>
        </div>
      )}

      {adminKey && showCreateTeam && tab !== "playground" && tab !== "agent" && (
        <form className="card form-stack" style={{ marginBottom: 16 }} onSubmit={(e) => void handleCreateTeam(e)}>
          <h2>Create Team &amp; Initial API Key</h2>
          <div className="row">
            <label>Team name<input value={newTeamName} onChange={(e) => setNewTeamName(e.target.value)} placeholder="e.g. checkout-team" required maxLength={120} /></label>
            <label>Default strategy
              <select value={newTeamStrategy} onChange={(e) => setNewTeamStrategy(e.target.value as Strategy)}>
                <option value="cheapest">cheapest</option>
                <option value="fastest">fastest</option>
                <option value="best_quality">best_quality</option>
              </select>
            </label>
          </div>
          <div className="row">
            <label>RPM limit<input type="number" min="0" value={newTeamRpm} onChange={(e) => setNewTeamRpm(e.target.value)} placeholder="unlimited" /></label>
            <label>INR budget<input type="number" min="0" step="0.01" value={newTeamBudgetInr} onChange={(e) => setNewTeamBudgetInr(e.target.value)} placeholder="unlimited" /></label>
            <label>Token budget<input type="number" min="0" value={newTeamTokenBudget} onChange={(e) => setNewTeamTokenBudget(e.target.value)} placeholder="unlimited" /></label>
          </div>
          <label>Blocked topics (comma separated)
            <input value={newTeamTopics} onChange={(e) => setNewTeamTopics(e.target.value)} placeholder="e.g. medical advice, insider trading" />
          </label>
          <button type="submit" disabled={creatingTeam}>{creatingTeam ? "Creating…" : "Create team & generate API key"}</button>
        </form>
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
            <div className="kpi" title={`Unprocessed lag: ${overview?.trace_stream_lag ?? 0}, Pending ACK: ${overview?.trace_stream_pending ?? 0}, Retained stream entries: ${overview?.trace_stream_retained ?? 0}`}>
              <span>Trace Backlog</span>
              <strong>{overview?.trace_stream_backlog ?? 0}</strong>
              {typeof overview?.trace_stream_retained === "number" && (
                <small className="note" style={{ margin: 0 }}>{overview.trace_stream_retained} retained</small>
              )}
            </div>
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
          <section className="card span-two">
            <div className="row-between">
              <h2>API Keys for Active Team</h2>
              <button type="button" onClick={() => void handleGenerateKey()} disabled={!teamId}>+ Generate API key</button>
            </div>
            <p className="note">Raw API keys are shown once on creation and persisted only as HMAC-SHA256 digests.</p>
            {apiKeys.length > 0 ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Prefix</th><th>Status</th><th>Created</th><th>Action</th></tr></thead>
                  <tbody>
                    {apiKeys.map((k) => (
                      <tr key={k.id}>
                        <td className="mono">{k.key_prefix}…</td>
                        <td><span className={`badge ${k.revoked ? "error" : "ok"}`}>{k.revoked ? "revoked" : "active"}</span></td>
                        <td className="mono">{k.created_at ? k.created_at.slice(0, 19).replace("T", " ") : "—"}</td>
                        <td>
                          {!k.revoked && (
                            <button type="button" className="ghost" onClick={() => void handleRevokeKey(k.id, k.key_prefix)}>Revoke</button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">No API keys found for this team.</p>}
          </section>

          <form className="card form-stack" onSubmit={(e) => void handleSavePolicy(e)}>
            <div className="row-between">
              <h2 style={{ margin: 0 }}>Routing Policy</h2>
              {policyDirty && <span className="badge half_open">Unsaved edits</span>}
            </div>
            <label>Route name<input value={route} onChange={(e) => setRoute(e.target.value)} required /></label>
            <label>Strategy
              <select value={strategy} onChange={(e) => { setStrategy(e.target.value as Strategy); setPolicyDirty(true); }}>
                <option value="cheapest">cheapest (reference estimate)</option>
                <option value="fastest">fastest (observed latency)</option>
                <option value="best_quality">best_quality (configured score)</option>
              </select>
            </label>
            <div className="row">
              <label>Gemini quality (0–1)<input type="number" min="0" max="1" step="0.01" value={geminiQuality} onChange={(e) => { setGeminiQuality(e.target.value); setPolicyDirty(true); }} /></label>
              <label>Groq quality (0–1)<input type="number" min="0" max="1" step="0.01" value={groqQuality} onChange={(e) => { setGroqQuality(e.target.value); setPolicyDirty(true); }} /></label>
            </div>
            <button type="submit" disabled={savingPolicy || !teamId}>{savingPolicy ? "Saving…" : "Save route policy"}</button>
            <p className="note">Active routes: {policies.map((p) => `${p.route} (${p.strategy})`).join(", ") || "none"}</p>
          </form>

          <form className="card form-stack" onSubmit={(e) => void handleSaveGovernance(e)}>
            <div className="row-between">
              <h2 style={{ margin: 0 }}>Rate Limits, Budgets &amp; Blocked Topics</h2>
              {govDirty && <span className="badge half_open">Unsaved edits</span>}
            </div>
            <div className="row">
              <label>RPM limit<input type="number" min="0" value={rpmInput} onChange={(e) => { setRpmInput(e.target.value); setGovDirty(true); }} placeholder="unlimited" /></label>
              <label>INR budget<input type="number" min="0" step="0.000001" value={budgetInrInput} onChange={(e) => { setBudgetInrInput(e.target.value); setGovDirty(true); }} placeholder="unlimited" /></label>
              <label>Token budget<input type="number" min="0" value={tokenBudgetInput} onChange={(e) => { setTokenBudgetInput(e.target.value); setGovDirty(true); }} placeholder="unlimited" /></label>
            </div>
            <label>Blocked topics (comma separated)
              <input value={topicsInput} onChange={(e) => { setTopicsInput(e.target.value); setGovDirty(true); }} placeholder="e.g. medical advice, insider trading" />
            </label>
            <button type="submit" disabled={savingGov || !teamId}>{savingGov ? "Saving…" : "Save governance policy"}</button>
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
            <div className="kpi"><span>Semantic Latency</span><strong>{fmtMs(cacheData?.avg_semantic_latency_ms)}</strong></div>
            <div className="kpi"><span>Ref Saved (INR)</span><strong>₹{cacheData?.saved_reference_inr ?? "0.000000"}</strong></div>
          </div>
        </section>
      )}

      {tab === "prompts" && adminKey && (
        <div className="grid-stack">
          <div className="grid-two">
            <form className="card form-stack" onSubmit={(e) => void handleCreatePrompt(e)}>
              <h2>Create Immutable Prompt Version</h2>
              <label>Slug<input value={newSlug} onChange={(e) => setNewSlug(e.target.value)} required /></label>
              <label>System template (use <code>{"{var}"}</code> placeholders)
                <textarea rows={4} value={newSysPrompt} onChange={(e) => setNewSysPrompt(e.target.value)} required />
              </label>
              <button type="submit" disabled={!teamId}>Create &amp; activate new version</button>
            </form>

            <form className="card form-stack" onSubmit={(e) => void handleCreateDataset(e)}>
              <h2>Create Evaluation Dataset</h2>
              <label>Dataset name<input value={dsName} onChange={(e) => setDsName(e.target.value)} required /></label>
              <label>Cases (JSON array)
                <textarea rows={4} className="mono" value={dsCasesJson} onChange={(e) => setDsCasesJson(e.target.value)} required />
              </label>
              <button type="submit" disabled={!teamId}>Save dataset</button>
            </form>
          </div>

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

          <form className="card form-stack" onSubmit={(e) => void handleRunEvaluation(e)}>
            <h2>Launch Evaluation Job</h2>
            <p className="note">Runs through the Tomato gateway with cache bypass using an ephemeral API key strictly scoped to the active team (revoked automatically when complete).</p>
            <div className="row">
              <label>Dataset
                <select value={evalDatasetId} onChange={(e) => setEvalDatasetId(e.target.value)}>
                  <option value="">Select dataset…</option>
                  {datasets.map((ds) => <option key={ds.id} value={ds.id}>{ds.name} ({ds.case_count} cases)</option>)}
                </select>
              </label>
              <label>Prompt slug<input value={evalPromptSlug} onChange={(e) => setEvalPromptSlug(e.target.value)} placeholder="e.g. assistant" required /></label>
              <label>Versions (comma separated)<input value={evalVersions} onChange={(e) => setEvalVersions(e.target.value)} placeholder="1, 2" required /></label>
            </div>
            <div className="row">
              <label className="check-label"><input type="checkbox" checked={evalUseGemini} onChange={(e) => setEvalUseGemini(e.target.checked)} /> gemini-3.5-flash-lite</label>
              <label className="check-label"><input type="checkbox" checked={evalUseGroq} onChange={(e) => setEvalUseGroq(e.target.checked)} /> openai/gpt-oss-20b</label>
            </div>
            <button type="submit" disabled={!evalDatasetId || !evalPromptSlug}>Queue evaluation job</button>
          </form>

          <section className="card">
            <h2>Evaluation Comparison Reports</h2>
            {evals.length ? evals.map((ev) => (
              <div key={ev.id} className="eval-block">
                <p><strong>{ev.status.toUpperCase()}</strong> ({ev.completed_cases}/{ev.total_cases} cases){ev.error_message ? ` — ${ev.error_message}` : ""}</p>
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
            <div className="row-between" style={{ marginBottom: 12 }}>
              <h2 style={{ margin: 0 }}>Recent Request Traces (Async Redis Streams Pipeline)</h2>
              <div className="row" style={{ flex: "none" }}>
                <select value={traceStatusFilter} onChange={(e) => setTraceStatusFilter(e.target.value)}>
                  <option value="">All statuses</option>
                  <option value="ok">ok</option>
                  <option value="cache_hit">cache_hit</option>
                  <option value="rate_limited">rate_limited</option>
                  <option value="blocked">blocked</option>
                  <option value="error">error</option>
                </select>
                <select value={traceProviderFilter} onChange={(e) => setTraceProviderFilter(e.target.value)}>
                  <option value="">All providers</option>
                  <option value="gemini">gemini</option>
                  <option value="groq">groq</option>
                </select>
              </div>
            </div>
            {traces.length ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Request ID</th><th>Route / Policy</th><th>Provider / Model</th><th>Status</th><th>Latency</th><th>Overhead</th><th>Cache</th><th>Prompt</th></tr></thead>
                  <tbody>
                    {traces.map((tr) => (
                      <tr key={tr.request_id} className="clickable" onClick={() => void handleSelectTrace(tr.request_id)}>
                        <td className="mono">{tr.request_id.slice(0, 14)}…</td>
                        <td>{tr.route} / {tr.policy}</td>
                        <td className="mono">{tr.provider ?? "—"} / {tr.model ?? "—"}</td>
                        <td><span className={`badge ${tr.status}`}>{tr.status} ({tr.status_code})</span></td>
                        <td>{fmtMs(tr.total_latency_ms)}</td>
                        <td>{fmtMs(tr.gateway_overhead_ms)}</td>
                        <td>{tr.cache_hit ? tr.cache_match_type : "miss"}</td>
                        <td className="mono">{tr.prompt_version ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">No persisted traces match the current filters.</p>}
          </section>

          {selectedTrace && (
            <section className="card">
              <div className="row-between">
                <h2>Trace Detail: <span className="mono">{selectedTrace.request_id}</span></h2>
                <button type="button" className="ghost" onClick={() => setSelectedTrace(null)}>Close</button>
              </div>
              <div className="kpi-grid" style={{ marginBottom: 12 }}>
                <div className="kpi"><span>Provider</span><strong>{selectedTrace.provider ?? "—"}</strong></div>
                <div className="kpi"><span>Total Latency</span><strong>{fmtMs(selectedTrace.total_latency_ms)}</strong></div>
                <div className="kpi"><span>TTFT</span><strong>{fmtMs(selectedTrace.ttft_ms)}</strong></div>
                <div className="kpi"><span>Overhead</span><strong>{fmtMs(selectedTrace.gateway_overhead_ms)}</strong></div>
                <div className="kpi"><span>Tokens</span><strong>{selectedTrace.total_tokens ?? "—"}</strong></div>
                <div className="kpi"><span>Ref Cost</span><strong>{selectedTrace.reference_cost_inr ? `₹${selectedTrace.reference_cost_inr}` : "—"}</strong></div>
              </div>
              <pre className="json-view">{JSON.stringify(selectedTrace, null, 2)}</pre>
            </section>
          )}
        </div>
      )}

      {tab === "playground" && (
        <form className="card form-stack" onSubmit={(e) => void handlePlayground(e)}>
          <div className="row-between">
            <h2 style={{ margin: 0 }}>Gateway API Playground</h2>
            <button type="button" className="ghost" onClick={() => handleCopy(buildCurl(), "curl command")}>Copy curl</button>
          </div>
          <p className="note">Calls <code>POST /v1/chat/completions</code> directly through Tomato Gateway. Create a key in Governance (or click &ldquo;Use in Playground&rdquo; after creating a team).</p>
          <div className="row">
            <label>Team API key<input type="password" value={pgKey} onChange={(e) => setPgKey(e.target.value)} placeholder="tm_live_..." required /></label>
            <label>Model
              <select value={pgModel} onChange={(e) => setPgModel(e.target.value)}>
                <option value="auto">auto (team policy)</option>
                <option value="gemini-3.5-flash-lite">gemini-3.5-flash-lite</option>
                <option value="openai/gpt-oss-20b">openai/gpt-oss-20b</option>
              </select>
            </label>
            <label>Route<input value={pgRoute} onChange={(e) => setPgRoute(e.target.value)} /></label>
            <label>Chaos header
              <select value={pgChaos} onChange={(e) => setPgChaos(e.target.value)}>
                <option value="">none</option>
                <option value="gemini">fail-provider=gemini</option>
                <option value="groq">fail-provider=groq</option>
              </select>
            </label>
          </div>
          <div className="row">
            <label>Prompt slug (optional)<input value={pgPromptSlug} onChange={(e) => setPgPromptSlug(e.target.value)} placeholder="e.g. assistant" /></label>
            <label>Prompt version (optional)<input value={pgPromptVersion} onChange={(e) => setPgPromptVersion(e.target.value)} placeholder="e.g. 2" /></label>
            <label className="check-label" style={{ alignSelf: "flex-end", paddingBottom: 8 }}>
              <input type="checkbox" checked={pgStream} onChange={(e) => setPgStream(e.target.checked)} />
              Stream SSE incrementally
            </label>
          </div>
          <label>Message<textarea rows={3} value={pgMessage} onChange={(e) => setPgMessage(e.target.value)} required /></label>
          <button type="submit" disabled={pgBusy || !pgKey.trim()}>{pgBusy ? "Sending…" : "Send request"}</button>
          {pgMeta && <p className="mono note">{pgMeta}</p>}
          {pgOutput && <pre className="json-view">{pgOutput}</pre>}
        </form>
      )}

      {tab === "agent" && (
        <div className="grid-stack">
          <section className="card">
            <div className="row-between">
              <h2 style={{ margin: 0 }}>Customer Mock Orders</h2>
              <select value={agentCustomer} onChange={(e) => setAgentCustomer(e.target.value)}>
                <option value="cust_asha">cust_asha</option>
                <option value="cust_rohan">cust_rohan</option>
              </select>
            </div>
            {agentOrdersErr && <p className="error">{agentOrdersErr}</p>}
            {agentOrders.length > 0 ? (
              <div className="table-wrap" style={{ marginTop: 10 }}>
                <table>
                  <thead><tr><th>Order</th><th>Items</th><th>Amount</th><th>Status</th><th>Delivered</th></tr></thead>
                  <tbody>
                    {agentOrders.map((o) => (
                      <tr key={o.order_code}>
                        <td className="mono"><strong>{o.order_code}</strong></td>
                        <td>{o.item_summary}</td>
                        <td className="mono">₹{o.amount_inr}</td>
                        <td><span className={`badge ${o.status === "damaged" ? "half_open" : o.status === "refunded" ? "ok" : "closed"}`}>{o.status}</span></td>
                        <td className="mono">{o.delivered_at ? o.delivered_at.slice(0, 10) : "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="empty">No orders loaded for {agentCustomer}.</p>}
          </section>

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
                .then(async (r) => {
                  const body = (await r.json()) as AgentResponse;
                  setAgentResult(body);
                  void loadAgentOrders(agentCustomer);
                })
                .catch((err: unknown) => setAgentResult({ error: err instanceof Error ? err.message : "Agent request failed" }))
                .finally(() => setAgentBusy(false));
            }}
          >
            <h2>LangGraph Refund-Resolution Reference Agent</h2>
            <p className="note">Communicates with LLMs exclusively through Tomato&apos;s OpenAI-compatible gateway. Ownership, eligibility, explicit confirmation, and idempotent writes are enforced in application code.</p>
            <label>Customer message<textarea rows={3} value={agentMessage} onChange={(e) => setAgentMessage(e.target.value)} required /></label>
            <label className="check-label">
              <input type="checkbox" checked={agentConfirmed} onChange={(e) => setAgentConfirmed(e.target.checked)} />
              I explicitly confirm issuing a refund if eligible
            </label>
            <button type="submit" disabled={agentBusy}>{agentBusy ? "Running agent…" : "Run refund agent"}</button>

            {agentResult?.detail && <div className="error-banner card">{agentResult.detail}</div>}
            {agentResult?.error && <div className="error-banner card">{agentResult.error}</div>}
            {agentResult?.answer && (
              <div className="agent-answer">
                <strong>Agent response:</strong>
                <p>{agentResult.answer}</p>
                {agentResult.gateway_request_ids && agentResult.gateway_request_ids.length > 0 && (
                  <p className="mono note">Gateway traces: {agentResult.gateway_request_ids.join(", ")}</p>
                )}
              </div>
            )}
            {agentResult?.tool_executions && agentResult.tool_executions.length > 0 && (
              <div className="version-list">
                {agentResult.tool_executions.map((te, idx) => (
                  <div key={`${te.tool}-${idx}`} className="version-row" style={{ flexDirection: "column", alignItems: "flex-start" }}>
                    <strong>{idx + 1}. {te.tool}({JSON.stringify(te.arguments)})</strong>
                    <span className="mono">{JSON.stringify(te.result)}</span>
                  </div>
                ))}
              </div>
            )}
          </form>
        </div>
      )}
    </div>
  );
}
