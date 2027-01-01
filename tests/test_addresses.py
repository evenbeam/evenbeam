"""An address stays in logs, in the history of a browser and at a proxy, so
no route may take a secret or free text in it."""

from typing import ClassVar

import pytest
from studio_client import StudioTestClient


class TestAddresses:
    SECRET: ClassVar[set[str]] = {"token", "password", "key", "secret", "api_key"}
    FREE_TEXT: ClassVar[set[str]] = {
        "search",
        "find",
        "text",
        "q",
        "question",
        "email",
        "message",
    }

    @pytest.fixture(scope="class")
    def paths(self, tmp_path_factory):
        with StudioTestClient.admin(tmp_path_factory.mktemp("a")) as (admin, _):
            return admin.get("/openapi.json").json()["paths"]

    def test_no_secret_or_free_text_in_an_address(self, paths):
        found = [
            f"{method.upper()} {path}: {parameter['name']}"
            for path, methods in paths.items()
            for method, route in methods.items()
            for parameter in route.get("parameters", [])
            if parameter["in"] in ("path", "query")
            and parameter["name"] in self.SECRET | self.FREE_TEXT
        ]
        assert found == []

    def test_a_refused_body_does_not_come_back(self, tmp_path):
        with StudioTestClient.admin(tmp_path) as (admin, _):
            sent = {"token": "the-secret-token", "password": "short-pass"}
            answer = admin.post("/api/v1/password-links/use", json=sent)
            assert answer.status_code == 422
            assert "short-pass" not in answer.text
            assert "the-secret-token" not in answer.text
