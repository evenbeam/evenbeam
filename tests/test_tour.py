"""The tour of the menus opens one time for each new user."""

from fastapi.testclient import TestClient
from studio_client import StudioTestClient

PASSWORD = "a-long-password-1"


class TestTour:
    def test_opens_one_time_on_every_computer(self, tmp_path):
        with StudioTestClient.admin(tmp_path) as (admin, _):
            admin.post("/api/v1/users", json={"username": "lena", "password": PASSWORD})
            lena = TestClient(admin.app)
            StudioTestClient.sign_in(lena, "lena", PASSWORD)
            assert lena.get("/api/v1/me").json()["tour_seen"] is False
            assert lena.post("/api/v1/me/tour-seen").status_code == 204
            assert lena.post("/api/v1/me/tour-seen").status_code == 204

            other = TestClient(admin.app)
            StudioTestClient.sign_in(other, "lena", PASSWORD)
            assert other.get("/api/v1/me").json()["tour_seen"] is True
            # Only for this user.
            assert admin.get("/api/v1/me").json()["tour_seen"] is False
