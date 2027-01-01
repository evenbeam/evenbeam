"""The limits and the headers that every request gets."""

import pytest
from engine_fakes import FakeCatalog
from studio_client import StudioTestClient

from evenbeam.config.settings import StudioConfig
from evenbeam.hardening import BodyLimit


class TestHardening:
    @pytest.fixture
    def client(self, tmp_path):
        with StudioTestClient.admin(tmp_path, FakeCatalog.build()) as (client, _):
            yield client

    @staticmethod
    def endless(megabytes: int):
        for _ in range(megabytes):
            yield b" " * 1024 * 1024

    def test_a_large_body_is_refused(self, client, monkeypatch):
        monkeypatch.setattr(BodyLimit, "MAX_BYTES", 1024 * 1024)
        told = client.post("/api/v1/prompts", content=b"x" * (1024 * 1024 + 1))
        assert (told.status_code, told.json()["error"]["code"]) == (413, "too_large")

    def test_a_body_without_a_size_is_counted(self, client, monkeypatch):
        monkeypatch.setattr(BodyLimit, "MAX_BYTES", 1024 * 1024)
        response = client.post("/api/v1/prompts", content=self.endless(3))
        assert response.status_code == 413

    def test_an_answer_is_never_a_page(self, client):
        headers = client.get("/api/v1/me").headers
        assert headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in headers["content-security-policy"]
        assert headers["cache-control"] == "no-store"
        assert headers["x-frame-options"] == "DENY"

    def test_no_other_origin_may_read(self, client):
        headers = client.get(
            "/api/v1/me", headers={"Origin": "http://localhost:3000"}
        ).headers
        assert "access-control-allow-origin" not in headers


class TestApiPages:
    @pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
    def test_the_switch(self, tmp_path, path: str) -> None:
        for shown, status in ((True, 200), (False, 404)):
            with StudioTestClient.admin(tmp_path, api_docs=shown) as (client, _):
                assert client.get(path).status_code == status

    @pytest.mark.parametrize("origins", ["*", "https://*.example.com", "null"])
    def test_an_origin_for_everybody_stops_the_start(self, monkeypatch, origins):
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", origins)
        with pytest.raises(ValueError, match="CORS_ALLOWED_ORIGINS"):
            StudioConfig.from_env()

    def test_a_named_origin_is_kept(self, monkeypatch):
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://a.example.com, ")
        assert StudioConfig.from_env().cors_origins == ["https://a.example.com"]
