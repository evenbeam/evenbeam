"""What one gate asks, read from the database before it starts."""

from dataclasses import dataclass

from evenbeam.agents import VersionSpec
from evenbeam.db.tables import AgentRow, AgentVersionRow
from evenbeam.engine import Workflow

from .suites import Suite, SuiteCompiler


@dataclass(frozen=True)
class GateInputs:
    project_id: int
    project_slug: str
    agent: AgentRow
    version: AgentVersionRow
    baseline: AgentVersionRow | None
    candidate_spec: VersionSpec
    baseline_spec: VersionSpec | None
    suite: Suite
    # Corpus name -> sha256, for both versions.
    documents: dict[str, str]
    # The same for the candidate only.
    searched: dict[str, str]

    def workflow(self, ref: str) -> Workflow:
        return SuiteCompiler(self.suite).compile(
            ref, self.candidate_spec, self.baseline_spec, self.documents
        )
