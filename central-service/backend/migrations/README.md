# PostgreSQL schema migrations

The ORM models live in `backend/app/`. The desired table structure is documented by the project ER diagram in [`НОВАЯ БД.md`](../../../НОВАЯ%20БД.md); Kafka wire fields are defined once in [`kafka-contract.md`](../../docs/kafka-contract.md).

## Current schema

There is one baseline migration, `0001_current_schema`, which creates the final schema from an empty PostgreSQL database. The schema follows the [ER diagram](../../../НОВАЯ%20БД.md) and the SQLAlchemy models in `backend/app/`.

Cameras are keyed by `(node_id, camera_id)`. Detections carry that pair as a composite foreign key and use their UUID `id` as the Kafka event ID. `camera_log` stores camera status history. Alerts point to detections through a unique UUID foreign key. The schema has no ROI tables or fields. Audit records store the actor, action, entity and timestamp.

The baseline creates the PostgreSQL enum types before the tables that use them. It also installs the triggers for append-only audit records, automatic request timestamps and immutable node substations.

When resetting a database, recreate only the project's PostgreSQL database before applying this baseline. The Kafka and MinIO volumes are independent and are not part of the database reset.

## Applying migrations

The Compose `migrate` service runs `alembic upgrade head` before Flask and the Kafka consumer start. From PowerShell in `central-service`:

```powershell
docker compose up -d --build --wait
docker compose exec backend alembic current
docker compose exec backend alembic check
docker compose exec backend flask --app app seed-demo
```

`show-camera` now takes `node_id` and `camera_id`:

```powershell
docker compose exec backend flask --app app show-camera 1 1
```
