"""An audit entry cannot change, and cannot go in its first 30 days

Encrypting a text of an earlier release and forgetting a deleted project or
user stay possible.

Revision ID: 0027
Revises: 0026
Create Date: 2027-01-01
"""

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

MESSAGE = "an audit entry cannot change"

POSTGRES_CHECK = f"""
CREATE FUNCTION audit_log_only_grows() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.at > now() - interval '30 days' THEN
      RAISE EXCEPTION '{MESSAGE}';
    END IF;
    RETURN OLD;
  END IF;
  IF NEW.id <> OLD.id OR NEW.at <> OLD.at
    OR NEW.action <> OLD.action OR NEW.target <> OLD.target
    OR (NEW.actor_id IS NOT NULL AND NEW.actor_id IS DISTINCT FROM OLD.actor_id)
    OR (NEW.project_id IS NOT NULL
        AND NEW.project_id IS DISTINCT FROM OLD.project_id)
    OR (NEW.reason <> OLD.reason AND OLD.reason LIKE 'enc1:%')
    OR (NEW.detail::text <> OLD.detail::text AND OLD.detail::text LIKE '"enc1:%')
  THEN
    RAISE EXCEPTION '{MESSAGE}';
  END IF;
  RETURN NEW;
END $$
"""

SQLITE_CHECKS = (
    f"""
CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
WHEN OLD.at > strftime('%Y-%m-%d %H:%M:%S', 'now', '-30 days')
BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END
""",
    f"""
CREATE TRIGGER audit_log_no_change BEFORE UPDATE ON audit_log
WHEN NEW.id <> OLD.id OR NEW.at <> OLD.at
  OR NEW.action <> OLD.action OR NEW.target <> OLD.target
  OR (NEW.actor_id IS NOT NULL AND NEW.actor_id IS NOT OLD.actor_id)
  OR (NEW.project_id IS NOT NULL AND NEW.project_id IS NOT OLD.project_id)
  OR (NEW.reason <> OLD.reason AND OLD.reason LIKE 'enc1:%')
  OR (NEW.detail <> OLD.detail AND OLD.detail LIKE '"enc1:%')
BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END
""",
)


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(POSTGRES_CHECK)
        op.execute(
            "CREATE TRIGGER audit_log_only_grows BEFORE UPDATE OR DELETE ON"
            " audit_log FOR EACH ROW EXECUTE FUNCTION audit_log_only_grows()"
        )
        # TRUNCATE passes no row trigger.
        op.execute(
            "CREATE FUNCTION audit_log_no_truncate() RETURNS trigger"
            f" LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION '{MESSAGE}'; END $$"
        )
        op.execute(
            "CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log"
            " EXECUTE FUNCTION audit_log_no_truncate()"
        )
        return
    for check in SQLITE_CHECKS:
        op.execute(check)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for name in ("only_grows", "no_truncate"):
            op.execute(f"DROP TRIGGER audit_log_{name} ON audit_log")
            op.execute(f"DROP FUNCTION audit_log_{name}()")
        return
    for name in ("no_delete", "no_change"):
        op.execute(f"DROP TRIGGER audit_log_{name}")
