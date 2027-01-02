"""Who may call each route. Written by hand, not read from the code: a new
route needs a line here, or test_access_matrix.py fails."""

from typing import ClassVar


class AccessRules:
    PROJECT: ClassVar[dict[str, str]] = {
        "viewer": """
            GET /projects/{slug}/members  GET /projects/{slug}/activity
            GET /projects/{slug}/quota  GET /projects/{slug}/model-tokens  GET /agents  GET /agents/{agent}
            GET /agents/{agent}/versions  GET /agents/{agent}/versions/{number}
            GET /agents/{agent}/versions/{number}/gates
            GET /agents/{agent}/gate-settings  GET /agents/{agent}/judge/samples
            GET /agents/{agent}/datasets  GET /gates  GET /gates/compare
            GET /gates/{gate_id}  GET /fleet  GET /revalidation/preview
            POST /estimates  GET /assets  GET /assets/{asset_id}
            GET /assets/{asset_id}/fields  POST /assets/{asset_id}/fields/try
            GET /assets/{asset_id}/versions/{number}/file
            GET /assets/{asset_id}/versions/{number}/rows
            POST /assets/{asset_id}/versions/{number}/text
            POST /assets/{asset_id}/versions/{number}/pieces
            GET /imports  GET /imports/{import_id}
            GET /imports/{import_id}/candidates  POST /imports/{import_id}/records
            GET /prompts  GET /prompts/in-use
            GET /prompts/{prompt_id}  GET /prompts/{prompt_id}/diff
            GET /runs  GET /runs/compare  GET /runs/queue  GET /runs/{run_id}
            GET /runs/{run_id}/version-spec
            GET /runs/{run_id}/nodes/{node_id}/answers  GET /runs/{run_id}/events
            GET /archive  GET /workflows  GET /workflows/{workflow_id}
            GET /workflows/{workflow_id}/versions/{number}
            GET /live/{project}/{agent}/use  GET /notes
            POST /notes/{note_id}/seen
            GET /projects/{project}/suites  GET /projects/{project}/suites/{name}
            GET /projects/{project}/suites/{name}/trial
            GET /projects/{project}/check-services
            GET /projects/{project}/messages
        """,
        "asker": "POST /live/{project}/{agent}",
        "reviewer": """
            POST /agents/{agent}/versions/{number}/gates
            POST /gates/{gate_id}/continue  POST /assets  POST /assets/check
            POST /assets/{asset_id}/versions  POST /assets/{asset_id}/rows
            POST /assets/{asset_id}/rows:append  POST /imports
            PUT /assets/{asset_id}/fields
            PUT /imports/{import_id}/mapping  POST /imports/{import_id}/accept
            PATCH /candidates/{candidate_id}  PUT /asset-names
            POST /runs/{run_id}/stop  POST /runs/{run_id}/pause
            POST /runs/{run_id}/resume  POST /notes  POST /notes/{note_id}/solve
        """,
        "engineer": """
            PATCH /projects/{slug}  POST /agents  POST /agents/{agent}/versions
            POST /agents/{agent}/versions/{number}/stage
            PUT /agents/{agent}/gate-settings
            POST /prompts  POST /prompts/{prompt_id}/versions  POST /runs
            POST /runs/{run_id}/continue  PUT /archive  PUT /descriptions
            POST /workflows  POST /workflows/{workflow_id}/versions
            POST /projects/{slug}/try  POST /projects/{slug}/try-flow
            PUT /projects/{project}/suites/{name}
            POST /projects/{project}/suites/{name}/propose
        """,
        "lead": """
            PATCH /agents/{agent}  POST /agents/{agent}/judge/ask
            PUT /assets/{asset_id}/official
            PUT /projects/{slug}/members/{username}
            DELETE /projects/{slug}/members/{username}
            POST /projects/{project}/suites/{name}/return
            POST /projects/{project}/suites/{name}/publish
            DELETE /projects/{project}/suites/{name}
            PUT /projects/{project}/check-services/{name}
            DELETE /projects/{project}/check-services/{name}
            POST /projects/{project}/check-services/{name}/test
            PUT /projects/{project}/messages  POST /projects/{project}/messages/test
            PATCH /notes/{note_id}  DELETE /notes/{note_id}
        """,
    }
    TEAM_LEAD = """
        GET /teams/{team}/invites  POST /teams/{team}/invites
        DELETE /teams/{team}/invites/{prefix}  PATCH /teams/{team}
        PUT /teams/{team}/members/{username}
        DELETE /teams/{team}/members/{username}
        PUT /teams/{team}/messages  POST /teams/{team}/messages/test
    """
    ADMIN = """
        GET /users  POST /users  PATCH /users/{username}
        POST /users/{username}/password-link  POST /users/{username}/sign-out
        POST /users/{username}/erase  POST /users/{username}/two-step-off
         GET /admin/keeping  PUT /admin/keeping
        POST /archive/delete
        POST /teams  POST /revalidation/nights  PUT /admin/projects/{slug}/quota
        GET /admin/person-tokens  PUT /admin/person-tokens
        PUT /admin/person-tokens/{username}  GET /admin/providers
        GET /admin/model-tokens  PUT /admin/model-tokens
        PUT /admin/egress  PUT /admin/providers/{name}
        DELETE /admin/providers/{name}  PUT /admin/providers/{name}/key
        DELETE /admin/providers/{name}/key  GET /admin/providers/{name}/models
        POST /admin/models  DELETE /admin/models/{name:path}  GET /admin/ollama
        PUT /admin/ollama  GET /admin/prices  PUT /admin/prices
        GET /admin/provider-access  GET /admin/provider-projects
        PUT /admin/provider-access/{provider}  GET /admin/operation
        PUT /admin/operation  GET /admin/outbound  PUT /admin/outbound/{host}
        GET /admin/labs  PUT /admin/labs
    """
    # Everybody who signed in. The answer has only what the person may see:
    # test_lists_hold_nothing_of_others.
    SIGNED_IN = """
        GET /system/status  GET /models  GET /me  POST /me/tour-seen
        GET /me/password-links  GET /projects  GET /teams  GET /suites
        GET /suites/{name}  GET /revalidation/nights  GET /datasets
        GET /revalidation/versions
        GET /datasets/sample  GET /observability  GET /nodes
        POST /workflows/validate
    """
    # The same, but not with an API key.
    BROWSER_ONLY = """
        PATCH /me  PUT /me/password  GET /me/api-keys  POST /me/api-keys
        DELETE /me/api-keys/{prefix}  POST /me/password-links/cancel
        POST /me/password-links/seen  POST /auth/logout  POST /me/confirm
        POST /me/two-step/start  POST /me/two-step/on  POST /me/two-step/off
        GET /me/sessions  DELETE /me/sessions/{session_id}
    """
    PUBLIC = """
        POST /auth/login  POST /password-links/preview  POST /password-links/use
        POST /invites/preview  POST /invites/accept
    """
    # Rules of their own, each with its own test.
    OTHER = """
        GET /audit  POST /audit/search  GET /audit/alerts  POST /projects  GET /projects/{slug}  GET /teams/{team}/messages
        GET /revalidation/nights/{night_id}
        GET /labs/{lab}/{path:path}  POST /labs/{lab}/{path:path}
        PUT /labs/{lab}/{path:path}  DELETE /labs/{lab}/{path:path}
    """

    @staticmethod
    def routes(text: str) -> list[str]:
        words = text.split()
        pairs = zip(words[::2], words[1::2], strict=True)
        return [f"{method} /api/v1{path}" for method, path in pairs]

    @classmethod
    def project(cls, role: str) -> list[str]:
        """Also the old addresses with the team, for the routes of an agent."""
        found = cls.routes(cls.PROJECT[role])
        old = [
            route.replace("/v1/agents", "/v1/teams/{team}/agents")
            for route in found
            if "/v1/agents" in route
        ]
        return found + old

    @classmethod
    def every(cls) -> list[str]:
        texts = (
            cls.TEAM_LEAD,
            cls.ADMIN,
            cls.SIGNED_IN,
            cls.BROWSER_ONLY,
            cls.PUBLIC,
            cls.OTHER,
        )
        return [route for role in cls.PROJECT for route in cls.project(role)] + [
            route for text in texts for route in cls.routes(text)
        ]
