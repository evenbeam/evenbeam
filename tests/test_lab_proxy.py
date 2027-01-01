"""Lab calls through the studio: S8 (a viewer reads, does not run), S11
(files of the selected project only), S20 (the provider of the model)."""

import json

import httpx
import pytest
from studio_client import StudioTestClient
from team_world import Team

from evenbeam.client.labs import LabClient

SUPPORT = {"project": "support"}


class FakeLabs:
    """Answers every lab call with what it got."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        # What the lab says about its own model calls.
        self.usage: dict[str, str] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return httpx.Response(
            200,
            headers=self.usage,
            json={"path": request.url.path, "query": str(request.url.query, "utf-8")},
        )


@pytest.fixture
def world(tmp_path):
    with StudioTestClient.admin(tmp_path) as (admin, studio):
        labs = FakeLabs()
        studio.lab_proxy._client = httpx.AsyncClient(
            transport=httpx.MockTransport(labs.handle)
        )
        team = Team(admin)
        yield team, labs, studio


class TestLabProxy:
    def test_engineer_runs_a_lab_call(self, world):
        team, labs, _ = world
        team.give("support", "can", "engineer")

        response = team["can"].post(
            "/api/v1/labs/prompt/run",
            params={**SUPPORT, "n": "5"},
            json={"prompt": "Hi", "model": "mock"},
        )
        assert response.status_code == 200
        assert response.json() == {"path": "/run", "query": "n=5"}
        assert json.loads(labs.calls[0].content) == {"prompt": "Hi", "model": "mock"}

    def test_ten_model_calls_cost_ten_of_the_quota(self, world):
        team, labs, _ = world
        team.give("support", "can", "engineer")
        limit = {"requests_per_day": 15, "tokens_per_day": None}
        team.admin.put("/api/v1/admin/projects/support/quota", json=limit)
        labs.usage = {LabClient.CALLS: "10", LabClient.TOKENS: "500"}

        def run():
            return team["can"].post(
                "/api/v1/labs/prompt/run", params=SUPPORT, json={"prompt": "Hi"}
            )

        def used():
            return team["can"].get("/api/v1/projects/support/quota").json()

        assert run().status_code == 200
        assert (used()["requests_today"], used()["tokens_today"]) == (10, 500)
        assert run().status_code == 200
        assert run().status_code == 429
        assert len(labs.calls) == 2

    def test_viewer_reads_but_does_not_run(self, world):
        """S8."""
        team, labs, _ = world
        team.give("support", "can", "viewer")
        can = team["can"]

        assert can.get("/api/v1/labs/prompt/health", params=SUPPORT).status_code == 200
        run = can.post("/api/v1/labs/prompt/run", params=SUPPORT, json={"prompt": "Hi"})
        assert run.status_code == 403
        assert len(labs.calls) == 1

    def test_file_of_another_project_is_refused(self, world):
        """S11."""
        team, labs, _ = world
        response = team["lena"].post(
            "/api/v1/labs/rag/retrieve",
            params=SUPPORT,
            json={"question": "?", "corpus_sha256": "f" * 64},
        )
        assert response.status_code == 403
        assert labs.calls == []

    def test_provider_of_another_project_is_refused(self, world):
        """S20, lab side."""
        team, labs, studio = world
        studio.providers._providers = {"groq-fast": "groq"}
        studio.providers._providers_at = float("inf")
        team.admin.put(
            "/api/v1/admin/provider-access/groq", json={"projects": ["triage"]}
        )

        response = team["lena"].post(
            "/api/v1/labs/prompt/run", params=SUPPORT, json={"model": "groq-fast"}
        )
        assert response.status_code == 403
        assert labs.calls == []

    def test_unknown_lab_and_hidden_project(self, world):
        team, _, _ = world
        assert (
            team["lena"].get("/api/v1/labs/nope/health", params=SUPPORT).status_code
            == 404
        )
        assert (
            team["burak"].get("/api/v1/labs/rag/health", params=SUPPORT).status_code
            == 404
        )


class TestLabRequests:
    """What reaches a lab is what the studio read and checked."""

    @pytest.fixture
    def closed(self, world):
        """groq is open to the project 'triage' only."""
        team, labs, studio = world
        studio.providers._providers = {"groq-fast": "groq"}
        studio.providers._providers_at = float("inf")
        team.admin.put(
            "/api/v1/admin/provider-access/groq", json={"projects": ["triage"]}
        )
        return team["lena"], labs

    @pytest.mark.parametrize(
        "body",
        [
            {"models": ["mock", "groq-fast"]},
            {"judge_model": "groq-fast"},
            {"options": {"deep": [{"answer_models": ["groq-fast"]}]}},
        ],
    )
    def test_closed_provider_in_any_field(self, closed, body):
        lena, labs = closed
        url = "/api/v1/labs/rag/benchmark"
        assert lena.post(url, params=SUPPORT, json=body).status_code == 403
        assert labs.calls == []

    @pytest.mark.parametrize("kind", [None, "text/plain", "application/octet-stream"])
    def test_closed_provider_without_the_json_type(self, closed, kind):
        lena, labs = closed
        response = lena.post(
            "/api/v1/labs/rag/benchmark",
            params=SUPPORT,
            content=b'{"models": ["groq-fast"]}',
            headers={"content-type": kind} if kind else {},
        )
        assert response.status_code == 403
        assert labs.calls == []

    @pytest.mark.parametrize("name", ["model", "models", "judge_model"])
    def test_closed_provider_in_the_query(self, closed, name):
        lena, labs = closed
        response = lena.post(
            "/api/v1/labs/prompt/run", params={**SUPPORT, name: "groq-fast"}, json={}
        )
        assert response.status_code == 403
        assert labs.calls == []

    @pytest.mark.parametrize(
        "content", [b"model=groq-fast", b"{", b'"text"', b"[" * 5000 + b"]" * 5000]
    )
    def test_body_that_is_not_a_json_object(self, closed, content):
        lena, labs = closed
        response = lena.post("/api/v1/labs/prompt/run", params=SUPPORT, content=content)
        assert response.status_code == 422
        assert labs.calls == []

    def test_lab_gets_the_checked_json(self, world):
        team, labs, _ = world
        response = team["lena"].post(
            "/api/v1/labs/prompt/run",
            params=SUPPORT,
            content=b'{"model": "other", "model": "mock"}',
        )
        assert response.status_code == 200
        assert json.loads(labs.calls[0].content) == {"model": "mock"}
        assert labs.calls[0].content.count(b"model") == 1
        assert labs.calls[0].headers["content-type"] == "application/json"

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("POST", "review/webhook/github"),
            ("DELETE", "prompt/prompts"),
            ("POST", "rag/new-route"),
            ("GET", "prompt/prompts/%2e%2e%2fmetrics"),
        ],
    )
    def test_only_the_known_lab_routes(self, world, method, path):
        team, labs, _ = world
        response = team["lena"].request(method, f"/api/v1/labs/{path}", params=SUPPORT)
        assert response.status_code == 404
        assert labs.calls == []

    def test_lab_knows_the_person_from_the_studio(self, world):
        team, labs, _ = world
        team.give("support", "can", "engineer")
        forged = {"X-Evenbeam-Owner": "user-1", "X-Evenbeam-Project": "1"}
        for name in ("lena", "can"):
            team[name].post(
                "/api/v1/labs/memory/chat",
                params=SUPPORT,
                json={"session_id": "s", "message": "Hi"},
                headers=forged,
            )
        first, second = (call.headers for call in labs.calls)
        assert first["X-Evenbeam-Project"] == second["X-Evenbeam-Project"] != "1"
        owners = {first["X-Evenbeam-Owner"], second["X-Evenbeam-Owner"]}
        assert len(owners) == 2
        assert "user-1" not in owners


class TestLabUploads:
    URL = "/api/v1/labs/rag/extract-document"

    def send(self, client, name: str, content: bytes):
        return client.post(self.URL, params=SUPPORT, files={"file": (name, content)})

    def test_text_reaches_the_lab(self, world):
        team, labs, _ = world
        assert self.send(team["lena"], "guide.md", b"# Returns").status_code == 200
        assert b"# Returns" in labs.calls[0].content
        assert b'filename="guide.md"' in labs.calls[0].content

    @pytest.mark.parametrize(
        ("name", "content"),
        [
            ("a.pdf", b"%PDF-1.4\n1 0 obj<</OpenAction 2 0 R>>endobj\n%%EOF"),
            ("a.pdf", b"%PDF-1.4\n1 0 obj<</JavaScript (x)>>endobj\n%%EOF"),
            ("A.PDF", b"%PDF-1.4\n1 0 obj<</Java#53cript (x)>>endobj\n%%EOF"),
            ("a.txt", b"PK\x03\x04" + b"0" * 40),
            ("a.exe", b"text"),
            ("a.txt", b"x" * (10 * 1024 * 1024 + 1)),
        ],
    )
    def test_refused_file_does_not_reach_the_lab(self, world, name, content):
        team, labs, _ = world
        assert self.send(team["lena"], name, content).status_code == 422
        assert labs.calls == []

    def test_body_over_the_limit(self, world):
        team, labs, _ = world
        response = self.send(team["lena"], "a.txt", b"x" * (13 * 1024 * 1024))
        assert response.status_code == 413
        assert labs.calls == []

    def test_refused_file_is_in_the_audit_log(self, world):
        team, _, _ = world
        self.send(team["lena"], "a.pdf", b"%PDF-1.4\n<</OpenAction 2 0 R>>")
        entries = team.admin.get(
            "/api/v1/audit", params={"action": "upload.rejected"}
        ).json()
        assert "a.pdf" in json.dumps(entries)

    def test_upload_without_a_file(self, world):
        team, labs, _ = world
        response = team["lena"].post(self.URL, params=SUPPORT, json={"model": "x"})
        assert response.status_code == 422
        assert labs.calls == []
