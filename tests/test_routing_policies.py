import pytest
from sqlalchemy import select

from gateway_app.main import app as gateway_app
from gateway_app.provider_registry import ProviderRegistry
from gateway_app import routes as gateway_routes
from tomato_shared.models import RoutingPolicy, Team
from tomato_shared.providers.gemini import GeminiProvider
from tomato_shared.providers.groq import GroqProvider


class Provider:
    def __init__(self, name, model, capable=True):
        self.name = name
        self.model = model
        self.capable = capable

    def supports_request(self, _request):
        return self.capable


class RankedRegistry:
    def order_by_configured_cost(self, providers, _request=None):
        return sorted(providers, key=lambda provider: {"groq": 1, "gemini": 2}[provider.name])

    def order_by_observed_latency(self, providers, _observed_latency=None):
        return sorted(providers, key=lambda provider: {"gemini": 1, "groq": 2}[provider.name])


class FakeProvider:
    def __init__(self, name):
        self.name = name
        self.model = f"{name}-model"
        self.calls = 0

    async def complete(self, _request):
        self.calls += 1
        return {"choices": [{"message": {"content": self.name}}]}

    async def stream(self, _request):
        if False:
            yield {}


@pytest.mark.parametrize(
    ("strategy", "scores", "expected"),
    [
        ("cheapest", {}, ["groq", "gemini"]),
        ("fastest", {}, ["gemini", "groq"]),
        ("best_quality", {"gemini": 0.6, "groq": 0.9}, ["groq", "gemini"]),
    ],
)
def test_routing_strategies_rank_candidates(strategy, scores, expected):
    providers = [Provider("gemini", "gemini-model"), Provider("groq", "groq-model")]
    ranked = gateway_routes._provider_order(
        RankedRegistry(), providers, "auto", strategy, scores, {"messages": []}
    )
    assert [provider.name for provider in ranked] == expected


def test_cold_start_fastest_is_deterministic_and_explicit_model_is_first():
    providers = [Provider("groq", "groq-model"), Provider("gemini", "gemini-model")]
    first = gateway_routes._provider_order(None, providers, "auto", "fastest")
    second = gateway_routes._provider_order(None, list(reversed(providers)), "auto", "fastest")
    assert [provider.name for provider in first] == ["gemini", "groq"]
    assert [provider.name for provider in second] == ["gemini", "groq"]
    explicit = gateway_routes._provider_order(None, providers, "groq-model", "fastest")
    assert [provider.name for provider in explicit] == ["groq", "gemini"]


def test_provider_capability_filter_precedes_ranking():
    providers = [Provider("gemini", "gemini-model", False), Provider("groq", "groq-model")]
    ranked = gateway_routes._provider_order(
        RankedRegistry(), providers, "auto", "cheapest", payload={"messages": []}
    )
    assert [provider.name for provider in ranked] == ["groq"]


def test_registry_uses_observed_latency_and_deterministic_cold_start():
    registry = ProviderRegistry()
    providers = [Provider("groq", "groq-model"), Provider("gemini", "gemini-model")]
    assert [item.name for item in registry.order_by_observed_latency(providers)] == [
        "gemini",
        "groq",
    ]
    assert [
        item.name
        for item in registry.order_by_observed_latency(
            providers, {"gemini": 42.0, "groq": 18.0}
        )
    ] == ["groq", "gemini"]


def test_registry_estimates_cost_using_reference_rates():
    registry = ProviderRegistry()
    registry.prices = {"gemini": (0.3, 2.5), "groq": (0.17, 0.36)}
    providers = [Provider("gemini", "gemini-model"), Provider("groq", "groq-model")]
    ranked = registry.order_by_configured_cost(
        providers,
        {
            "messages": [{"role": "user", "content": "short prompt"}],
            "max_completion_tokens": 64,
        },
    )
    assert [provider.name for provider in ranked] == ["groq", "gemini"]


def test_provider_adapters_filter_known_unsupported_request_shapes():
    gemini = GeminiProvider(None, "https://example.test", "gemini-model", None)
    groq = GroqProvider(None, "https://example.test", "groq-model", None)
    base = {"messages": [{"role": "user", "content": "hi"}]}
    assert gemini.supports_request(base)
    assert groq.supports_request(base)
    assert gemini.supports_request({**base, "response_format": {"type": "json_object"}})
    assert not gemini.supports_request({**base, "presence_penalty": 0.2})
    assert not groq.supports_request({**base, "presence_penalty": 0.2})


@pytest.mark.asyncio
async def test_admin_policy_api_authenticates_and_upserts_route(clients, monkeypatch):
    control, _, sessions = clients
    response = await control.post("/api/eval/team", json={})
    async with sessions() as session:
        team = (await session.scalars(select(Team))).one()
    monkeypatch.setattr(
        "control_plane_app.routes.get_settings",
        lambda: type("Settings", (), {"admin_api_key": "admin-secret", "api_key_pepper": ""})(),
    )
    path = f"/api/admin/teams/{team.id}/routing-policies"

    denied = await control.put(
        path, json={"route": "priority", "strategy": "best_quality"}
    )
    assert denied.status_code == 401

    saved = await control.put(
        path,
        headers={"Authorization": "Bearer admin-secret"},
        json={
            "route": "priority",
            "strategy": "best_quality",
            "quality_scores": {"gemini": 0.8, "groq": 0.95},
        },
    )
    assert saved.status_code == 200
    assert saved.json()["route"] == "priority"
    assert saved.json()["quality_scores"]["groq"] == 0.95
    listed = await control.get(path, headers={"Authorization": "Bearer admin-secret"})
    policies = listed.json()["policies"]
    assert any(row["route"] == "priority" and row["strategy"] == "best_quality" for row in policies)
    admin_teams = await control.get(
        "/api/admin/teams", headers={"Authorization": "Bearer admin-secret"}
    )
    assert admin_teams.status_code == 200
    assert admin_teams.json()["teams"][0]["id"] == str(team.id)
    async with sessions() as session:
        row = await session.scalar(
            select(RoutingPolicy).where(
                RoutingPolicy.team_id == team.id,
                RoutingPolicy.route == "priority",
            )
        )
    assert row is not None


@pytest.mark.asyncio
async def test_unknown_route_uses_team_default_policy(clients, monkeypatch):
    control, gateway, sessions = clients
    created = await control.post("/api/eval/team", json={})
    api_key = created.json()["api_key"]
    async with sessions() as session:
        team = (await session.scalars(select(Team))).one()
    async with sessions() as session:
        row = await session.scalar(
            select(RoutingPolicy).where(
                RoutingPolicy.team_id == team.id,
                RoutingPolicy.route == "default",
            )
        )
        row.strategy = "best_quality"
        row.quality_scores = {"gemini": 0.4, "groq": 0.9}
        await session.commit()

    gemini = FakeProvider("gemini")
    groq = FakeProvider("groq")
    gateway_app.state.providers = type("Registry", (), {"configured": lambda self: [gemini, groq]})()
    monkeypatch.setattr(
        gateway_routes,
        "get_settings",
        lambda: type("Settings", (), {"enable_eval_hooks": False, "api_key_pepper": ""})(),
    )
    response = await gateway.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "X-Tomato-Route": "missing-route"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 200
    assert groq.calls == 1
    assert gemini.calls == 0
