"""The documents that a flow searches now."""

import hashlib

from sqlalchemy.ext.asyncio import AsyncSession

from evenbeam.errors import InvalidInputError
from evenbeam.flow import AgentFlow

from .refs import AssetRefs


class FlowDocuments:
    """The sha256 behind each corpus name of a flow, at one moment."""

    @staticmethod
    async def now(
        session: AsyncSession, project_id: int, flow: AgentFlow
    ) -> dict[str, str]:
        found: dict[str, str] = {}
        for step in flow.searches():
            ref = step.corpus_ref
            sha256 = await AssetRefs.sha256(session, project_id, "corpus", ref)
            if sha256 is None:
                raise InvalidInputError(
                    f"corpus_ref {ref}: the project has no such corpus"
                )
            found[ref] = sha256
        return found

    @staticmethod
    def fingerprint(documents: dict[str, str]) -> str | None:
        """One value for all documents: a new version of any one changes it."""
        shas = sorted(set(documents.values()))
        if len(shas) <= 1:
            return shas[0] if shas else None
        return hashlib.sha256("\n".join(shas).encode()).hexdigest()
