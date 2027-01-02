import pytest
from gate_setup import GateStudio

PROMPTS = "/api/v1/prompts"


@pytest.fixture
def gates(tmp_path):
    with GateStudio.open(tmp_path) as setup:
        yield setup


class TestPromptStore:
    def create(self, client, template="Ticket: {text}"):
        return client.post(
            PROMPTS,
            params={"project": "support"},
            json={"name": "triage", "template": template, "note": "first"},
        )

    def test_create_gives_version_1_with_variables(self, gates):
        response = self.create(gates.admin)

        assert response.status_code == 201, response.text
        prompt = response.json()
        assert prompt["latest"]["number"] == 1
        assert prompt["latest"]["variables"] == ["text"]
        assert prompt["project"] == "support"

    def test_a_new_text_is_a_new_version_and_the_same_text_is_not(self, gates):
        prompt = self.create(gates.admin).json()
        versions = f"{PROMPTS}/{prompt['id']}/versions"

        changed = gates.admin.post(versions, json={"template": "T: {text}"}).json()
        same = gates.admin.post(versions, json={"template": "T: {text}"}).json()

        assert changed["created"] is True and changed["number"] == 2
        assert same["created"] is False and same["number"] == 2
        detail = gates.users["viewer"].get(f"{PROMPTS}/{prompt['id']}").json()
        assert [v["number"] for v in detail["history"]] == [2, 1]

    def test_the_rules_of_a_code_reviewer_have_no_field(self, gates):
        """The store takes them; an agent that asks refuses them later."""
        rules = self.create(gates.admin, template="Flag every use of eval.")
        assert rules.status_code == 201
        assert self.create(gates.admin, template="").status_code == 422

    def test_used_by_lists_versions_with_the_same_text(self, gates):
        prompt = self.create(gates.admin).json()
        gates.version("good")

        detail = gates.admin.get(f"{PROMPTS}/{prompt['id']}").json()

        assert detail["history"][0]["used_by"] == ["support/triage@v1"]

    def test_a_prompt_of_a_version_form_is_in_the_store_with_its_result(self, gates):
        """Nobody has to remember in which agent a good prompt was."""
        gates.gate(gates.version("good"))

        (prompt,) = gates.users["viewer"].get(PROMPTS).json()

        assert (prompt["name"], prompt["latest"]["number"]) == ("triage", 1)
        assert prompt["uses"] == [
            {"ref": "support/triage@v1", "stage": "dev", "verdict": "PASS"}
        ]

        # The same text in a second version adds no prompt version.
        gates.version("bad")
        (prompt,) = gates.admin.get(PROMPTS).json()
        assert prompt["versions"] == 1
        assert [use["ref"] for use in prompt["uses"]] == [
            "support/triage@v2",
            "support/triage@v1",
        ]

    def test_a_prompt_in_use_comes_back_from_the_archive(self, gates):
        prompt = self.create(gates.admin, template="Old: {text}").json()
        gates.admin.put(
            "/api/v1/archive",
            json={"kind": "prompt", "key": str(prompt["id"]), "archived": True},
        )

        gates.version("good")

        (prompt,) = gates.admin.get(PROMPTS).json()
        assert prompt["latest"]["number"] == 2

    def test_viewer_cannot_write(self, gates):
        assert self.create(gates.users["viewer"]).status_code == 403

    def test_diff_of_two_versions(self, gates):
        prompt = self.create(
            gates.admin, template="Ticket: {text}\nAnswer briefly."
        ).json()
        gates.admin.post(
            f"{PROMPTS}/{prompt['id']}/versions",
            json={"system": "Be kind.", "template": "Ticket: {text}\nAnswer in steps."},
        )

        response = gates.users["viewer"].get(
            f"{PROMPTS}/{prompt['id']}/diff", params={"base": 1, "head": 2}
        )

        assert response.status_code == 200, response.text
        diff = response.json()
        assert [(line["op"], line["text"]) for line in diff["template"]] == [
            (" ", "Ticket: {text}"),
            ("-", "Answer briefly."),
            ("+", "Answer in steps."),
        ]
        assert diff["system"] == [{"op": "+", "text": "Be kind."}]

    def test_diff_with_a_missing_version_is_404(self, gates):
        prompt = self.create(gates.admin).json()

        response = gates.admin.get(
            f"{PROMPTS}/{prompt['id']}/diff", params={"base": 1, "head": 9}
        )

        assert response.status_code == 404
