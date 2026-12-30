"""The questions of the demo agents: a gate needs the agent's own ones."""

import json

import httpx


class DemoQuestions:
    """Puts the questions of a suite into a demo project as a dataset, and
    makes them the questions of a demo agent."""

    LIMIT = 100

    def __init__(self, http: httpx.Client) -> None:
        self._http = http

    def give(self, project: str, agent: str, suite: str) -> str:
        """An agent that has questions keeps them."""
        path = f"/api/v1/agents/{agent}/gate-settings"
        params = {"project": project}
        view = self._check(self._http.get(path, params=params)).json()
        if view["dataset"]:
            return f"questions of {agent}: exists"
        name = f"demo-{suite}"
        self._upload(project, name, suite)
        settings = {**view["settings"], "dataset": name}
        self._check(self._http.put(path, params=params, json=settings))
        return f"questions of {agent}: created"

    def _upload(self, project: str, name: str, suite: str) -> None:
        detail = self._check(self._http.get(f"/api/v1/suites/{suite}")).json()
        params = {"path": detail["suite"]["dataset"]["path"], "limit": self.LIMIT}
        sample = self._check(self._http.get("/api/v1/datasets/sample", params=params))
        rows = "\n".join(json.dumps(row) for row in sample.json()["rows"])
        created = self._http.post(
            "/api/v1/assets",
            params={"project": project},
            data={"kind": "dataset", "name": name, "description": "Demo questions"},
            files={"file": (f"{name}.jsonl", rows.encode())},
        )
        # 409: an earlier agent of the project brought it.
        if created.status_code != 409:
            self._check(created)

    @staticmethod
    def _check(response: httpx.Response) -> httpx.Response:
        if response.is_error:
            raise RuntimeError(
                f"{response.request.method} {response.request.url.path}: "
                f"{response.status_code} {response.text[:300]}"
            )
        return response
