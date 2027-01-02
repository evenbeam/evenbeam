"""The prompts of agent versions and test workflows go to the Prompts page

Revision ID: 0023
Revises: 0022
Create Date: 2027-01-01
"""

import hashlib
import json

import sqlalchemy as sa
import yaml
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


class PromptCollector:
    """Adds the prompt texts that are in use and not saved."""

    META = sa.MetaData()
    AGENTS = sa.Table(
        "agents",
        META,
        sa.Column("id", sa.Integer),
        sa.Column("project_id", sa.Integer),
        sa.Column("slug", sa.String),
    )
    VERSIONS = sa.Table(
        "agent_versions",
        META,
        sa.Column("id", sa.Integer),
        sa.Column("agent_id", sa.Integer),
        sa.Column("spec", sa.JSON),
        sa.Column("created_by", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )
    WORKFLOWS = sa.Table(
        "workflows",
        META,
        sa.Column("id", sa.Integer),
        sa.Column("project_id", sa.Integer),
    )
    WORKFLOW_VERSIONS = sa.Table(
        "workflow_versions",
        META,
        sa.Column("id", sa.Integer),
        sa.Column("workflow_id", sa.Integer),
        sa.Column("yaml", sa.Text),
        sa.Column("created_by", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )
    PROMPTS = sa.Table(
        "prompts",
        META,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("project_id", sa.Integer),
        sa.Column("name", sa.String),
        sa.Column("description", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )
    PROMPT_VERSIONS = sa.Table(
        "prompt_versions",
        META,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("prompt_id", sa.Integer),
        sa.Column("number", sa.Integer),
        sa.Column("system", sa.Text),
        sa.Column("template", sa.Text),
        sa.Column("content_hash", sa.String),
        sa.Column("note", sa.Text),
        sa.Column("created_by", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )

    def __init__(self, connection: sa.Connection) -> None:
        self._db = connection
        self._ids: dict[tuple[int, str], int] = {}
        self._texts: dict[int, dict[int, str]] = {}

    def run(self) -> None:
        for row in self._db.execute(
            sa.select(self.PROMPTS.c.id, self.PROMPTS.c.project_id, self.PROMPTS.c.name)
        ).all():
            self._ids.setdefault((row.project_id, row.name.lower()), row.id)
        columns = self.PROMPT_VERSIONS.c
        for row in self._db.execute(
            sa.select(columns.prompt_id, columns.number, columns.content_hash)
        ).all():
            self._texts.setdefault(row.prompt_id, {})[row.number] = row.content_hash
        self._of_agents()
        self._of_workflows()

    def _of_agents(self) -> None:
        rows = self._db.execute(
            sa.select(self.VERSIONS, self.AGENTS.c.project_id, self.AGENTS.c.slug)
            .join(self.AGENTS, self.AGENTS.c.id == self.VERSIONS.c.agent_id)
            .order_by(self.VERSIONS.c.id)
        ).all()
        for row in rows:
            self._keep(row, row.spec.get("prompt") or {})
            for step in row.spec.get("steps") or []:
                if step.get("kind") == "model":
                    self._keep(row, {**step, "name": f"{row.slug}.{step['name']}"})

    def _of_workflows(self) -> None:
        rows = self._db.execute(
            sa.select(self.WORKFLOW_VERSIONS, self.WORKFLOWS.c.project_id)
            .join(
                self.WORKFLOWS,
                self.WORKFLOWS.c.id == self.WORKFLOW_VERSIONS.c.workflow_id,
            )
            .order_by(self.WORKFLOW_VERSIONS.c.id)
        ).all()
        for row in rows:
            for node in (yaml.safe_load(row.yaml) or {}).get("nodes") or []:
                if node.get("type") == "prompt_template":
                    self._keep(row, node.get("config") or {})

    def _keep(self, row: sa.Row, prompt: dict) -> None:
        name = str(prompt.get("name") or "").strip()[:100]
        system = prompt.get("system") or ""
        template = prompt.get("template") or ""
        if not name or not template:
            return
        key = (row.project_id, name.lower())
        if key not in self._ids:
            self._ids[key] = self._db.execute(
                self.PROMPTS.insert().values(
                    project_id=row.project_id,
                    name=name,
                    description="",
                    created_at=row.created_at,
                )
            ).inserted_primary_key[0]
        prompt_id = self._ids[key]
        taken = self._texts.setdefault(prompt_id, {})
        text = json.dumps({"system": system, "template": template}, sort_keys=True)
        content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if content_hash in taken.values():
            return
        number = self._number(str(prompt.get("version") or ""), taken)
        taken[number] = content_hash
        self._db.execute(
            self.PROMPT_VERSIONS.insert().values(
                prompt_id=prompt_id,
                number=number,
                system=system,
                template=template,
                content_hash=content_hash,
                note="",
                created_by=row.created_by,
                created_at=row.created_at,
            )
        )

    @staticmethod
    def _number(version: str, taken: dict[int, str]) -> int:
        if version.isdecimal() and len(version) <= 4:
            number = int(version)
            if number > 0 and number not in taken:
                return number
        return max(taken, default=0) + 1


# Alembic calls the module-level upgrade() and downgrade() of each revision.
def upgrade() -> None:
    PromptCollector(op.get_bind()).run()


def downgrade() -> None:
    """The prompts stay: nobody can tell them from the prompts of a person."""
