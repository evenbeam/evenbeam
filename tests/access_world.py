"""Project "support" with one of everything, and people with every role."""

from collections.abc import Iterator
from typing import Any

from access_calls import FLOW, LINES, AccessCalls
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from gate_setup import PASSWORD, GateStudio
from studio_client import StudioTestClient


class AccessWorld:
    """Each text of the project has the word "secret-"."""

    PEOPLE = (
        "anonymous",
        "foreign_key",
        "outsider",
        "member",
        "auditor",
        "sysadmin",
        "viewer_key",
        "viewer",
        "reviewer",
        "engineer",
        "lead",
    )

    def __init__(self, gates: GateStudio) -> None:
        self.gates = gates
        self.admin = gates.admin
        self.lead = gates.users["lead"]
        self.people: dict[str, TestClient] = {
            "anonymous": TestClient(self.admin.app, raise_server_exceptions=False),
            "viewer": gates.users["viewer"],
            "lead": self.lead,
        }
        for role in ("reviewer", "engineer"):
            self.people[role] = self._person(
                role, "viewer" if role == "reviewer" else role, role
            )
        self.people["member"] = self._person("member", "engineer", None)
        self._ok(
            self.admin.post("/api/v1/teams", json={"slug": "other", "name": "Other"})
        )
        self.people["outsider"] = self._person("outsider", "lead", None, team="other")
        self.people["sysadmin"] = self._person("sysadmin", None, None, is_admin=True)
        self.people["auditor"] = self._person("auditor", None, None, is_auditor=True)
        self.people["viewer_key"] = self._key(self.lead, "support", "viewer")
        self.people["foreign_key"] = self._key(self.people["outsider"], "other", "lead")
        self.ids = self._things()
        self.calls = AccessCalls(self.ids)
        for person in self.people.values():
            person._transport.raise_server_exceptions = False

    def routes(self) -> list[str]:
        """Every route of the API, also one that the schema does not show."""
        return list(self._routes(self.admin.app.routes, ""))

    @classmethod
    def _routes(cls, routes, prefix: str) -> Iterator[str]:
        for route in routes:
            if isinstance(route, APIRoute):
                if (prefix + route.path).startswith("/api/"):
                    for method in route.methods:
                        yield f"{method} {prefix}{route.path}"
            elif (router := getattr(route, "original_router", None)) is not None:
                yield from cls._routes(router.routes, prefix)

    def ask(self, who: str, route: str):
        method, path = route.split(" ", 1)
        call = self.calls.of(route)
        return self.people[who].request(
            method,
            path.replace(":path}", "}").format(**call.path),
            params=call.query,
            json=call.json,
            data=call.data,
            files={"file": call.file} if call.file else None,
        )

    @staticmethod
    def _ok(response) -> Any:
        assert response.status_code < 300, f"{response.request.url} {response.text}"
        return response.json() if response.content else None

    def _person(self, name, team_role, role, team="support", **rights) -> TestClient:
        self._ok(
            self.admin.post(
                "/api/v1/users", json={"username": name, "password": PASSWORD, **rights}
            )
        )
        if team_role:
            self._ok(
                self.admin.put(
                    f"/api/v1/teams/{team}/members/{name}", json={"role": team_role}
                )
            )
        if role:
            self._ok(
                self.admin.put(
                    f"/api/v1/projects/{team}/members/{name}", json={"role": role}
                )
            )
        client = TestClient(self.admin.app)
        StudioTestClient.sign_in(client, name, PASSWORD)
        return client

    def _key(self, owner: TestClient, project: str, role: str) -> TestClient:
        made = self._ok(
            owner.post(
                "/api/v1/me/api-keys",
                json={"name": "app", "project": project, "role": role},
            )
        )
        return TestClient(
            self.admin.app, headers={"Authorization": f"Bearer {made['key']}"}
        )

    def _things(self) -> dict[str, Any]:
        api, here, ok = self.lead, {"project": "support"}, self._ok
        upload = lambda kind, name, file: ok(
            api.post(
                "/api/v1/assets",
                params=here,
                data=(
                    {"kind": kind, "name": name, "suite": "tickets"}
                    if kind == "dataset"
                    else {"kind": kind, "name": name}
                ),
                files={"file": file},
            )
        )
        asset = upload("dataset", "secret-set", ("s.jsonl", LINES))
        corpus = upload(
            "corpus", "secret-corpus", ("s.txt", b"secret-text of the corpus")
        )
        made = ok(
            api.post(
                "/api/v1/imports",
                params=here,
                data={"format": "jsonl"},
                files={"file": ("t.jsonl", b'{"question": "secret-trace"}\n')},
            )
        )
        ok(
            api.put(
                f"/api/v1/imports/{made['id']}/mapping",
                json={"fields": {"question": "last_user"}},
            )
        )
        found = ok(api.get(f"/api/v1/imports/{made['id']}/candidates"))
        prompt = ok(
            api.post(
                "/api/v1/prompts",
                params=here,
                json={"name": "secret-prompt", "template": "secret-template {text}"},
            )
        )
        flow = ok(api.post("/api/v1/workflows", params=here, json={"workflow": FLOW}))
        run = ok(api.post("/api/v1/runs", params=here, json={"workflow": FLOW}))
        ok(
            api.post(
                "/api/v1/agents/triage/versions",
                params=here,
                json={
                    "model": "m",
                    "prompt": {"name": "secret-p", "template": "secret-version {text}"},
                },
            )
        )
        gate = ok(
            api.post(
                "/api/v1/agents/triage/versions/1/gates",
                params=here,
                json={"suite": "tickets"},
            )
        )
        note = ok(
            api.post(
                "/api/v1/notes",
                params=here,
                json={
                    "target_kind": "agent",
                    "target": "triage",
                    "body": "secret-note",
                },
            )
        )
        invite = ok(api.post("/api/v1/teams/support/invites", json={"role": "viewer"}))
        suite = ok(api.get("/api/v1/suites/tickets"))["suite"]
        ok(
            self.admin.put(
                "/api/v1/projects/support/suites/own",
                json={"base": "tickets", "suite": {**suite, "name": "own"}},
            )
        )
        return {
            "team": "support",
            "slug": "support",
            "project": "support",
            "agent": "triage",
            "number": 1,
            "username": "viewer",
            "asset_id": asset["id"],
            "corpus_id": corpus["id"],
            "import_id": made["id"],
            "session_id": "0" * 16,
            "candidate_id": (found["items"] if isinstance(found, dict) else found)[0][
                "id"
            ],
            "prompt_id": prompt["id"],
            "workflow_id": flow["id"],
            "run_id": run.get("id") or run["run_id"],
            "gate_id": gate["id"],
            "node_id": "d",
            "note_id": note["id"],
            "night_id": 1,
            "invite": (invite.get("invite") or invite["record"])["prefix"],
            "lab": "schema",
            "path": "extract",
            "name": "own",
            "suite_body": {**suite, "name": "own"},
        }
