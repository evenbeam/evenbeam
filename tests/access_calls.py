"""One valid call for each route of the API, on things of project "support"."""

from dataclasses import dataclass, field
from typing import Any, ClassVar

FLOW = {
    "name": "secret-flow",
    "nodes": [
        {
            "id": "d",
            "type": "dataset_loader",
            "config": {
                "path": "tickets.jsonl",
                "expected_field": "label",
                "fields": ["text"],
            },
        }
    ],
}
LINES = b'{"text": "secret-row", "label": "refund", "id": "r1"}\n'


@dataclass
class Call:
    query: dict[str, Any] = field(default_factory=dict)
    json: Any = None
    data: dict[str, Any] | None = None
    file: tuple[str, bytes] | None = None
    path: dict[str, Any] = field(default_factory=dict)


class AccessCalls:
    """Routes with a body, a query or a name in the path that is not one of
    the usual ones. The others need only the ids of ``usual``."""

    IN_PROJECT: ClassVar[tuple[str, ...]] = (
        "/agents",
        "/gates",
        "/fleet",
        "/assets",
        "/imports",
        "/prompts",
        "/runs",
        "/workflows",
        "/archive",
        "/descriptions",
        "/asset-names",
        "/notes",
        "/datasets",
        "/labs",
        "/revalidation",
        "/estimates",
        "/observability",
    )

    def __init__(self, ids: dict[str, Any]) -> None:
        self.ids = ids
        self.special = self._special()

    def of(self, route: str) -> Call:
        call = self.special.get(route, Call())
        path = route.split(" ", 1)[1].removeprefix("/api/v1")
        if path.startswith(self.IN_PROJECT) and "project" not in call.query:
            call.query = {"project": "support", **call.query}
        call.path = {**self.ids, **call.path}
        return call

    def _special(self) -> dict[str, Call]:
        ids = self.ids
        password = "another-long-password"
        version = {"model": "m", "prompt": {"name": "p", "template": "{text}"}}
        named = {"name": "x"}
        suite = ids["suite_body"]
        calls = {
            "POST /auth/login": Call(json={"username": "nobody", "password": "x"}),
            "PATCH /me": Call(json={"display_name": "Name"}),
            "PUT /me/password": Call(json={"current": "wrong", "password": password}),
            "POST /password-links/preview": Call(json={"token": "no"}),
            "POST /password-links/use": Call(
                json={"token": "no", "password": password}
            ),
            "POST /me/confirm": Call(json={"password": "wrong"}),
            "POST /me/two-step/on": Call(json={"code": "000000"}),
            "POST /me/two-step/off": Call(json={"code": "000000"}),
            "POST /me/api-keys": Call(json={"name": "k"}),
            "DELETE /me/api-keys/{prefix}": Call(path={"prefix": "none"}),
            "POST /users": Call(json={"username": "fresh", "password": password}),
            "PATCH /users/{username}": Call(json={"is_auditor": False}),
            "POST /teams/{team}/invites": Call(json={"role": "viewer"}),
            "DELETE /teams/{team}/invites/{prefix}": Call(
                path={"prefix": ids["invite"]}
            ),
            "POST /invites/preview": Call(json={"token": "no"}),
            "POST /invites/accept": Call(
                json={"token": "no", "username": "fresh2", "password": password}
            ),
            "POST /projects": Call(
                json={"slug": "made", "name": "Made", "team": "support"}
            ),
            "PATCH /projects/{slug}": Call(json={"description": "d"}),
            "PUT /projects/{slug}/members/{username}": Call(json={"role": "viewer"}),
            "POST /teams": Call(json={"slug": "fresh", "name": "Fresh"}),
            "PATCH /teams/{team}": Call(json={"name": "Support"}),
            "PUT /teams/{team}/members/{username}": Call(json={"role": "viewer"}),
            "POST /agents": Call(json={"slug": "fresh", "type": "chat"}),
            "PATCH /agents/{agent}": Call(json={"description": "d"}),
            "POST /agents/{agent}/versions": Call(json=version),
            "POST /agents/{agent}/versions/{number}/stage": Call(
                json={"stage": "candidate"}
            ),
            "POST /agents/{agent}/versions/{number}/gates": Call(
                json={"suite": "tickets"}
            ),
            "GET /gates/compare": Call(
                query={"a": ids["gate_id"], "b": ids["gate_id"]}
            ),
            "PUT /agents/{agent}/gate-settings": Call(json={"margin": 0.05}),
            "POST /agents/{agent}/judge/ask": Call(
                json={"model": "m", "question": "Is it good?", "item_id": "1"}
            ),
            "PUT /admin/projects/{slug}/quota": Call(
                json={"requests_per_day": 1000000}
            ),
            "PUT /admin/model-tokens": Call(json={"model": "no-such-model"}),
            "PUT /admin/person-tokens": Call(json={"tokens_per_day": 100000000}),
            "PUT /admin/person-tokens/{username}": Call(
                json={"tokens_per_day": 100000000}
            ),
            "POST /estimates": Call(json={"gate": {"agent": "triage", "version": 1}}),
            "GET /datasets/sample": Call(query={"path": "tickets.jsonl"}),
            "POST /assets": Call(
                data={"kind": "dataset", "name": "fresh"}, file=("f.jsonl", LINES)
            ),
            "POST /assets/check": Call(
                data={"kind": "dataset"}, file=("f.jsonl", LINES)
            ),
            "POST /assets/{asset_id}/versions": Call(file=("f.jsonl", LINES)),
            "POST /assets/{asset_id}/rows": Call(
                json={"rows": [{"id": "r1", "text": "t", "label": "refund"}]}
            ),
            "PUT /assets/{asset_id}/official": Call(json={"version": 1}),
            "PUT /assets/{asset_id}/fields": Call(json={"rules": []}),
            "POST /assets/{asset_id}/fields/try": Call(json={"rules": []}),
            "POST /assets/{asset_id}/rows:append": Call(
                json={"rows": [{"id": "r9", "text": "t", "label": "refund"}]}
            ),
            "POST /assets/{asset_id}/versions/{number}/text": Call(
                json={}, path={"asset_id": ids["corpus_id"]}
            ),
            "POST /assets/{asset_id}/versions/{number}/pieces": Call(
                json={"question": "q"}, path={"asset_id": ids["corpus_id"]}
            ),
            "POST /audit/search": Call(json={}),
            "POST /imports/{import_id}/records": Call(json={}),
            "POST /imports": Call(
                data={"format": "jsonl"},
                file=("t.jsonl", b'{"question": "secret-trace 2"}\n'),
            ),
            "PUT /imports/{import_id}/mapping": Call(
                json={"fields": {"question": "last_user"}}
            ),
            "POST /imports/{import_id}/accept": Call(
                json={
                    "candidate_ids": [ids["candidate_id"]],
                    "new_dataset_name": "from-traces",
                }
            ),
            "PATCH /candidates/{candidate_id}": Call(
                json={"fields": {"question": "q"}}
            ),
            "POST /prompts": Call(json={"name": "fresh", "template": "{text}"}),
            "GET /prompts/{prompt_id}/diff": Call(query={"base": 1, "head": 1}),
            "POST /prompts/{prompt_id}/versions": Call(json={"template": "{text} 2"}),
            "POST /workflows/validate": Call(json=FLOW),
            "POST /runs": Call(json={"workflow": FLOW}),
            "GET /runs/compare": Call(query={"a": ids["run_id"], "b": ids["run_id"]}),
            "PUT /archive": Call(
                json={
                    "kind": "prompt",
                    "key": str(ids["prompt_id"]),
                    "project": "support",
                    "archived": False,
                }
            ),
            "POST /archive/delete": Call(
                json={"kind": "prompt", "key": str(ids["prompt_id"])}
            ),
            "PUT /admin/keeping": Call(
                json={"archived_days": 30, "run_days": 90, "audit_days": 365}
            ),
            "PUT /descriptions": Call(
                json={
                    "kind": "prompt",
                    "key": str(ids["prompt_id"]),
                    "description": "d",
                }
            ),
            "PUT /asset-names": Call(
                json={"key": str(ids["asset_id"]), "name": "secret-set"}
            ),
            "POST /workflows": Call(json={"workflow": {**FLOW, "name": "fresh"}}),
            "POST /workflows/{workflow_id}/versions": Call(json={"workflow": FLOW}),
            "PUT /admin/egress": Call(json={"allowlist": []}),
            "PUT /admin/providers/{name}": Call(
                json={"base_url": "https://api.example.com/v1"}, path=named
            ),
            "DELETE /admin/providers/{name}": Call(path=named),
            "PUT /admin/providers/{name}/key": Call(
                json={"key": "12345678"}, path=named
            ),
            "DELETE /admin/providers/{name}/key": Call(path=named),
            "GET /admin/providers/{name}/models": Call(path=named),
            "POST /admin/models": Call(
                json={"name": "x", "provider": "x", "model": "x"}
            ),
            "DELETE /admin/models/{name:path}": Call(path=named),
            "PUT /admin/ollama": Call(json={"url": None}),
            "PUT /admin/prices": Call(json={"prices": []}),
            "PUT /admin/provider-access/{provider}": Call(
                json={"projects": None}, path={"provider": "x"}
            ),
            "PUT /admin/operation": Call(
                json={
                    "nightly_hour_utc": 2,
                    "max_running": 4,
                    "max_running_per_project": 2,
                }
            ),
            "POST /projects/{slug}/try": Call(json={"model": "m", "question": "q"}),
            "POST /live/{project}/{agent}": Call(json={"question": "q"}),
            "POST /projects/{slug}/try-flow": Call(
                json={
                    "flow": {
                        "steps": [
                            {
                                "name": "a",
                                "kind": "model",
                                "model": "m",
                                "template": "{question}",
                            }
                        ]
                    },
                    "fields": {"question": "q"},
                }
            ),
            "GET /notes": Call(query={"target_kind": "agent", "target": "triage"}),
            "POST /notes": Call(
                json={"target_kind": "agent", "target": "triage", "body": "hello"}
            ),
            "PATCH /notes/{note_id}": Call(json={"body": "changed"}),
            "POST /notes/{note_id}/seen": Call(),
            "POST /notes/{note_id}/solve": Call(json={"solved": True}),
            "GET /suites/{name}": Call(path={"name": "tickets"}),
            "PUT /projects/{project}/suites/{name}": Call(
                json={"base": "tickets", "suite": suite}
            ),
            "POST /projects/{project}/suites/{name}/return": Call(json={"reason": "r"}),
            "PUT /projects/{project}/check-services/{name}": Call(
                json={"url": "https://checks.example.com/x"}
            ),
            "POST /projects/{project}/check-services/{name}/test": Call(json={}),
            "PUT /teams/{team}/messages": Call(json={"url": None}),
            "PUT /projects/{project}/messages": Call(json={"way": "team"}),
            "PUT /admin/outbound/{host}": Call(
                json={"state": "refused"}, path={"host": "a.example.com"}
            ),
            "PUT /admin/labs": Call(json={"modes": {}}),
        }
        named_routes = {}
        for route, call in calls.items():
            method, path = route.split(" ", 1)
            named_routes[f"{method} /api/v1{path}"] = call
        for route, call in list(named_routes.items()):
            if "/api/v1/agents" in route:
                old = route.replace("/api/v1/agents", "/api/v1/teams/{team}/agents")
                named_routes[old] = Call(
                    call.query, call.json, call.data, call.file, call.path
                )
        return named_routes
