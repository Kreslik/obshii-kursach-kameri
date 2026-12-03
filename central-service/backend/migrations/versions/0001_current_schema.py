"""Create the current central-service database schema from an empty database."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg


revision = "0001_current_schema"
down_revision = None
branch_labels = None
depends_on = None


user_role = pg.ENUM("dispatcher", "admin", "auditor", name="user_role", create_type=False)
node_status = pg.ENUM("online", "offline", name="node_status", create_type=False)
request_status = pg.ENUM("awaiting_approval", "pending", "active", "closed", "rejected", name="request_status", create_type=False)
alert_status = pg.ENUM("new", "confirmed", "false_positive", "linked", name="alert_status", create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    # Create PostgreSQL enum types before any table refers to them.
    for enum in (user_role, node_status, request_status, alert_status):
        enum.create(bind, checkfirst=True)

    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("login", sa.String(), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("full_name", sa.String(), nullable=False),
        sa.Column("role", user_role, nullable=False),
        sa.Column("is_blocked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "substations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(), nullable=False, unique=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("address", sa.String()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "request_types",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False, unique=True),
    )
    op.create_table(
        "edge_nodes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("substation_id", sa.Integer(), sa.ForeignKey("substations.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("api_key_hash", sa.String()),
        sa.Column("status", node_status, nullable=False, server_default="offline"),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("substation_id", "name", name="uq_edge_nodes_station_name"),
    )
    op.execute("""
        CREATE FUNCTION next_edge_node_id() RETURNS integer LANGUAGE plpgsql VOLATILE
        SET search_path FROM CURRENT AS $$
        DECLARE candidate integer;
        BEGIN
            LOOP
                candidate := nextval('edge_nodes_id_seq');
                PERFORM pg_advisory_xact_lock('edge_nodes'::regclass::integer, candidate);
                IF NOT EXISTS (SELECT 1 FROM edge_nodes WHERE id = candidate) THEN
                    RETURN candidate;
                END IF;
            END LOOP;
        END;
        $$
    """)
    op.alter_column("edge_nodes", "id", server_default=sa.text("next_edge_node_id()"))

    op.create_table(
        "cameras",
        sa.Column("node_id", sa.Integer(), sa.ForeignKey("edge_nodes.id"), primary_key=True),
        sa.Column("camera_id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("rtsp_url", sa.String()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_frame_at", sa.DateTime(timezone=True)),
        sa.Column("status_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("camera_id > 0", name="ck_cameras_local_id_positive"),
    )
    op.create_table(
        "access_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("substation_id", sa.Integer(), sa.ForeignKey("substations.id"), nullable=False),
        sa.Column("type_id", sa.SmallInteger(), sa.ForeignKey("request_types.id"), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("responsible", sa.String(), nullable=False),
        sa.Column("people_count", sa.SmallInteger(), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", request_status, nullable=False, server_default="pending"),
        sa.Column("admin_comment", sa.Text()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("valid_to > valid_from", name="ck_access_requests_period"),
        sa.CheckConstraint("people_count > 0", name="ck_access_requests_people_count"),
    )
    op.create_index(
        "ix_access_requests_station_status_from", "access_requests",
        ["substation_id", "status", "valid_from"],
    )
    op.execute("""
        CREATE FUNCTION touch_access_request() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at := statement_timestamp();
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER tr_access_requests_updated_at
        BEFORE UPDATE ON access_requests
        FOR EACH ROW EXECUTE FUNCTION touch_access_request()
    """)
    op.create_table(
        "detections",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("node_id", sa.Integer(), sa.ForeignKey("edge_nodes.id"), nullable=False),
        sa.Column("camera_id", sa.Integer(), nullable=False),
        sa.Column("matched_request_id", sa.Integer(), sa.ForeignKey("access_requests.id")),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("person_count", sa.SmallInteger(), nullable=False),
        sa.Column("confidence", sa.REAL(), nullable=False),
        sa.Column("file", sa.String(), nullable=False),
        sa.CheckConstraint("confidence BETWEEN 0 AND 1", name="ck_detections_confidence"),
        sa.CheckConstraint("person_count > 0", name="ck_detections_person_count"),
        sa.ForeignKeyConstraint(
            ["node_id", "camera_id"], ["cameras.node_id", "cameras.camera_id"],
            name="fk_detections_camera",
        ),
    )
    op.create_table(
        "camera_log",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("node_id", sa.Integer(), sa.ForeignKey("edge_nodes.id"), nullable=False),
        sa.Column("camera_id", sa.Integer(), nullable=False),
        sa.Column("time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["node_id", "camera_id"], ["cameras.node_id", "cameras.camera_id"],
            name="fk_camera_log_camera",
        ),
    )
    op.create_table(
        "alerts",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("detection_id", pg.UUID(as_uuid=True), sa.ForeignKey("detections.id"), nullable=False),
        sa.Column("processed_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("status", alert_status, nullable=False, server_default="new"),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("detection_id", name="uq_alerts_detection_id"),
    )
    op.create_table(
        "audit_log",
        sa.Column(
            "id", pg.UUID(as_uuid=True), primary_key=True, nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("entity_type", sa.String()),
        sa.Column("entity_id", sa.BigInteger()),
        sa.Column("details", pg.JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.execute("""
        CREATE FUNCTION reject_audit_log_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_log is append-only' USING ERRCODE = '55000';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER tr_audit_log_append_only
        BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
        FOR EACH STATEMENT EXECUTE FUNCTION reject_audit_log_change()
    """)
    op.execute("""
        CREATE FUNCTION reject_edge_node_substation_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.substation_id IS DISTINCT FROM OLD.substation_id THEN
                RAISE EXCEPTION 'edge_nodes.substation_id cannot be changed after creation'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER tr_edge_nodes_substation_immutable
        BEFORE UPDATE OF substation_id ON edge_nodes
        FOR EACH ROW EXECUTE FUNCTION reject_edge_node_substation_change()
    """)


def downgrade() -> None:
    op.drop_table("audit_log")
    op.drop_table("alerts")
    op.drop_table("camera_log")
    op.drop_table("detections")
    op.drop_table("access_requests")
    op.drop_table("cameras")
    op.drop_table("edge_nodes")
    op.drop_table("request_types")
    op.drop_table("substations")
    op.drop_table("users")
    op.execute("DROP FUNCTION reject_edge_node_substation_change()")
    op.execute("DROP FUNCTION reject_audit_log_change()")
    op.execute("DROP FUNCTION touch_access_request()")
    op.execute("DROP FUNCTION next_edge_node_id()")
    for enum in (alert_status, request_status, node_status, user_role):
        enum.drop(op.get_bind(), checkfirst=True)
