"""Did a gate ask the agent's own questions?"""

from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import aliased

from evenbeam.db.tables import (
    AgentRow,
    AgentVersionRow,
    AssetRow,
    AssetVersionRow,
    GateRunRow,
)


class OwnData:
    """A gate on other questions, like the sample file of a suite, says
    nothing about the agent. It stays in the history, but it is not a result."""

    @staticmethod
    def of_gate() -> ColumnElement[bool]:
        """For a query on ``GateRunRow``: the gate read a dataset version of
        the agent's own project."""
        agent, version = aliased(AgentRow), aliased(AgentVersionRow)
        asset, upload = aliased(AssetRow), aliased(AssetVersionRow)
        return (
            select(upload.id)
            .join(asset, asset.id == upload.asset_id)
            .join(agent, agent.project_id == asset.project_id)
            .join(version, version.agent_id == agent.id)
            .where(
                version.id == GateRunRow.agent_version_id,
                asset.kind == "dataset",
                upload.sha256 == GateRunRow.resolved["dataset_sha256"].as_string(),
            )
            .correlate(GateRunRow)
            .exists()
        )
