"""A studio with a team, an agent, a test suite and scripted models."""

import json
from contextlib import contextmanager
from pathlib import Path

from fastapi.testclient import TestClient
from node_fakes import FakeChatClient, SearchLab, TicketDataset
from studio_client import StudioTestClient

from evenbeam.auth import Principal
from evenbeam.nodes import StudioCatalog

PASSWORD = "a-long-password-1"
AGENT = "/api/v1/teams/support/agents/triage"
SUITE = """
name: tickets
version: "1"
dataset: {path: tickets.jsonl, expected_field: label, fields: [text]}
json_schema:
  type: object
  required: [label]
  properties: {label: {enum: [refund, no_refund]}}
scorer: {name: json_field, field: label}
checks:
  json_valid: {min_ci_lower: 0.9}
  match: {min_ci_lower: 0.6}
  latency: {p95_max_s: 5}
  vs_baseline: {margin: 0.05}
"""


class GateStudio:
    """Team "support" with a lead and a viewer, agent "triage", fake models."""

    @classmethod
    @contextmanager
    def open(cls, folder: Path):
        truth = TicketDataset.write(folder)
        (folder / "suites").mkdir()
        (folder / "suites" / "tickets.yaml").write_text(SUITE, encoding="utf-8")
        models = FakeChatClient(truth)
        uploads = folder / "uploads"
        resources = {
            "chat_client": models,
            "datasets_dir": folder,
            "uploads_dir": uploads,
            "lab_client": SearchLab().client(),
        }
        catalog = StudioCatalog.build(resources)
        with StudioTestClient.admin(
            folder,
            catalog,
            datasets_dir=str(folder),
            suites_dir=str(folder / "suites"),
            uploads_dir=str(uploads),
        ) as (admin, studio):
            resources["check_services"] = studio.check_services
            studio.agreement.chat_client = models
            studio.desk.use(models, resources["lab_client"])
            admin.post("/api/v1/teams", json={"slug": "support", "name": "Support"})
            StudioTestClient.join(admin, "support")
            admin.post(
                "/api/v1/teams/support/agents",
                json={"slug": "triage", "type": "extraction"},
            )
            setup = cls(admin, studio, models)
            setup.add_user("lead", "lead")
            setup.add_user("viewer", "viewer")
            setup.own_questions(folder / "tickets.jsonl")
            yield setup

    def __init__(self, admin: TestClient, studio, client: FakeChatClient) -> None:
        self.admin = admin
        self.studio = studio
        self.models = client
        self.users: dict[str, TestClient] = {}

    def add_user(self, username: str, role: str) -> TestClient:
        self.admin.post(
            "/api/v1/users", json={"username": username, "password": PASSWORD}
        )
        self.admin.put(f"/api/v1/teams/support/members/{username}", json={"role": role})
        if role != "lead":
            # A team lead leads the team's projects; the others need a
            # project role (Stage 3).
            self.admin.put(
                f"/api/v1/projects/support/members/{username}", json={"role": role}
            )
        user = TestClient(self.admin.app)
        StudioTestClient.sign_in(user, username, PASSWORD)
        self.users[username] = user
        return user

    def own_questions(self, file: Path) -> None:
        """The project uploads its tickets, and the agent's gates ask them."""
        uploaded = self.admin.post(
            "/api/v1/assets",
            params={"project": "support"},
            data={"kind": "dataset", "name": "tickets"},
            files={"file": (file.name, file.read_bytes())},
        )
        assert uploaded.status_code == 201, uploaded.text
        self.settings()

    def add_question(self, folder: Path, text: str, label: str) -> None:
        """A new version of the project's tickets with one more row."""
        row = json.dumps({"id": "extra", "text": text, "label": label})
        content = (folder / "tickets.jsonl").read_text(encoding="utf-8") + row + "\n"
        [asset] = [
            item
            for item in self.admin.get("/api/v1/assets").json()
            if item["name"] == "tickets"
        ]
        added = self.admin.post(
            f"/api/v1/assets/{asset['id']}/versions",
            files={"file": ("tickets.jsonl", content.encode())},
        )
        assert added.status_code == 201, added.text

    def settings(self, **changes) -> None:
        """The gate settings of the agent; its questions stay its own."""
        body = {"suite": "tickets", "dataset": "tickets", **changes}
        saved = self.admin.put(AGENT + "/gate-settings", json=body)
        assert saved.status_code == 200, saved.text

    def project_id(self, slug: str = "support") -> int:
        """The id of a project, for calls to the run service."""
        return self.admin.portal.call(
            self.studio.runs.project_id, Principal.system(), slug, "run.create"
        )

    def version(self, model: str) -> int:
        spec = {
            "model": model,
            "prompt": {"name": "triage", "template": "Ticket: {text}"},
        }
        return self.admin.post(AGENT + "/versions", json=spec).json()["number"]

    def gate(self, number: int, client: TestClient | None = None, **body) -> dict:
        response = (client or self.admin).post(
            f"{AGENT}/versions/{number}/gates", json={"suite": "tickets", **body}
        )
        assert response.status_code == 202, response.text
        self.admin.portal.call(self.studio.runs.wait_idle)
        return self.admin.get(f"/api/v1/gates/{response.json()['id']}").json() | {
            "reused": response.json()["reused"]
        }

    def stage(self, number: int, stage: str) -> None:
        moved = self.admin.post(
            f"{AGENT}/versions/{number}/stage", json={"stage": stage}
        )
        assert moved.status_code == 200, moved.text

    def promote(self, number: int) -> int:
        lead = self.users["lead"]
        lead.post(f"{AGENT}/versions/{number}/stage", json={"stage": "candidate"})
        return lead.post(
            f"{AGENT}/versions/{number}/stage", json={"stage": "production"}
        ).status_code
