"""Чтение и управление заявками на доступ."""

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, g, request
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from ..audit.models import AuditLog
from ..catalog.models import RequestType, Substation
from ..db import get_session
from ..pagination import event_page
from .models import AccessRequest
from .service import add_audit, advance_request, request_values, transition

bp = Blueprint("access_requests", __name__, url_prefix="/api/v1/requests")
MOSCOW = ZoneInfo("Europe/Moscow")
EDITABLE_FIELDS = {"substation_id", "type_id", "responsible", "people_count", "valid_from", "valid_to"}


def date_filter(name):
    raw = request.args.get(name)
    if raw is None:
        return None
    try:
        day = date.fromisoformat(raw)
        if day.isoformat() != raw:
            raise ValueError
    except ValueError:
        raise ValueError(f"{name}: ожидается дата ГГГГ-ММ-ДД") from None
    return day


def parse_instant(value, field):
    if not isinstance(value, str):
        return None, {"field": field, "error": "Укажите дату и время с часовым поясом."}
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None, {"field": field, "error": "Введите дату и время в формате ISO 8601 с часовым поясом."}
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None, {"field": field, "error": "Укажите часовой пояс, например +03:00 для Москвы."}
    return parsed.astimezone(timezone.utc), None


def positive_integer(value, field, maximum=2_147_483_647):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        return None, {"field": field, "error": "Введите положительное целое число."}
    return value, None


def parse_fields(data, *, editing=False):
    allowed = EDITABLE_FIELDS | ({"admin_comment"} if editing else set())
    if not isinstance(data, dict) or set(data) - allowed:
        return None, {"error": "Проверьте поля запроса."}, 400

    fields = {}
    errors = []
    for name, maximum in (("substation_id", 2_147_483_647), ("type_id", 32_767),
                          ("people_count", 32_767)):
        if name not in data:
            if not editing:
                errors.append({"field": name, "error": "Заполните обязательное поле."})
            continue
        value, error = positive_integer(data[name], name, maximum)
        if error:
            errors.append(error)
        else:
            fields[name] = value

    if "responsible" in data:
        value = data["responsible"]
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            errors.append({"field": "responsible", "error": "Укажите ответственного."})
        else:
            fields["responsible"] = value.strip()
    elif not editing:
        errors.append({"field": "responsible", "error": "Укажите ответственного."})

    for name in ("valid_from", "valid_to"):
        if name not in data:
            if not editing:
                errors.append({"field": name, "error": "Заполните обязательное поле."})
            continue
        value, error = parse_instant(data[name], name)
        if error:
            errors.append(error)
        else:
            fields[name] = value

    if "admin_comment" in data:
        value = data["admin_comment"]
        if value is not None and (not isinstance(value, str) or "\x00" in value):
            errors.append({"field": "admin_comment", "error": "Введите текст комментария."})
        else:
            fields["admin_comment"] = value.strip() if isinstance(value, str) and value.strip() else None

    if errors:
        return None, {"error": errors[0]["error"], "field": errors[0]["field"]}, 400
    if not editing and ("valid_from" not in fields or "valid_to" not in fields):
        return None, {"error": "Укажите время начала и окончания.", "field": "valid_from"}, 400
    if "valid_from" in fields and "valid_to" in fields:
        start = fields.get("valid_from")
        end = fields.get("valid_to")
        if end <= start:
            return None, {"error": "Окончание должно быть позже начала.", "field": "valid_to"}, 400
    return fields, None, None


def serialize_request(item):
    return {
        "id": item.id,
        **request_values(item),
        "substation_name": item.substation.name,
        "request_type_name": item.request_type.name,
        "created_by": item.created_by,
        "creator_name": item.creator.full_name,
        "updated_at": item.updated_at.isoformat(),
        "deleted_at": item.deleted_at.isoformat() if item.deleted_at else None,
    }


def find_request(session, request_id, *, lock=False):
    query = select(AccessRequest).where(
        AccessRequest.id == request_id,
        AccessRequest.deleted_at.is_(None),
    ).options(
        joinedload(AccessRequest.substation),
        joinedload(AccessRequest.request_type),
        joinedload(AccessRequest.creator),
    )
    if lock:
        query = query.with_for_update(of=AccessRequest)
    return session.scalar(query)


def mutation_error(session, error, code=400):
    session.rollback()
    return {"error": error}, code


def commit_mutation(session):
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return {"error": "Данные заявки конфликтуют с текущими справочниками."}, 409
    return None


@bp.get("")
def list_requests():
    query = (
        select(
            AccessRequest.id, AccessRequest.substation_id, Substation.name.label("substation_name"),
            AccessRequest.responsible, AccessRequest.valid_from, AccessRequest.valid_to, AccessRequest.status,
        )
        .join(AccessRequest.substation)
        .where(AccessRequest.deleted_at.is_(None))
        .order_by(AccessRequest.valid_from.desc(), AccessRequest.id.desc())
    )
    status = request.args.get("status")
    if status is not None:
        if status not in ("awaiting_approval", "pending", "active", "closed", "rejected"):
            return {"error": "Неизвестный статус заявки"}, 400
        query = query.where(AccessRequest.status == status)

    try:
        start = date_filter("date_from")
        end = date_filter("date_to")
    except ValueError as error:
        return {"error": str(error)}, 400
    if start and end and start > end:
        return {"error": "Дата окончания фильтра раньше даты начала"}, 400
    if start:
        query = query.where(AccessRequest.valid_to >= datetime.combine(start, time.min, MOSCOW))
    if end:
        query = query.where(AccessRequest.valid_from <= datetime.combine(end, time.max, MOSCOW))

    search = request.args.get("q", "").strip()
    if search:
        if "\x00" in search:
            return {"error": "Некорректный текст поиска"}, 400
        matches = [
            AccessRequest.responsible.icontains(search, autoescape=True),
            Substation.name.icontains(search, autoescape=True),
        ]
        if search.isascii() and search.isdecimal() and len(search) <= 10:
            request_id = int(search)
            if request_id <= 2_147_483_647:
                matches.append(AccessRequest.id == request_id)
        query = query.where(or_(*matches))
    return event_page(query, AccessRequest.substation_id)


@bp.post("")
def create_request():
    data = request.get_json(silent=True)
    fields, error, code = parse_fields(data)
    if error:
        return error, code
    session = get_session()
    station = session.get(Substation, fields["substation_id"])
    request_type = session.get(RequestType, fields["type_id"])
    if station is None:
        return {"field": "substation_id", "error": "Подстанция не найдена."}, 400
    if request_type is None:
        return {"field": "type_id", "error": "Тип заявки не найден."}, 400
    now = datetime.now(timezone.utc)
    if g.operator.role == "dispatcher":
        status = "awaiting_approval"
    elif now > fields["valid_to"]:
        status = "closed"
    elif now >= fields["valid_from"]:
        status = "active"
    else:
        status = "pending"
    item = AccessRequest(**fields, created_by=g.operator.id, status=status)
    session.add(item)
    session.flush()
    values = request_values(item)
    add_audit(session, item, "created", g.operator.id,
              {
                  "values": values,
                  "changes": {
                      name: {"before": None, "after": value}
                      for name, value in values.items()
                  },
              })
    failed = commit_mutation(session)
    if failed:
        return failed
    item = find_request(session, item.id)
    return serialize_request(item), 201


@bp.get("/<int:request_id>")
def get_request(request_id):
    session = get_session()
    item = find_request(session, request_id)
    if item is None:
        return {"error": "Заявка не найдена."}, 404
    return serialize_request(item)


@bp.post("/<int:request_id>/<action>")
def change_status(request_id, action):
    if action not in ("approve", "activate", "close", "reject"):
        return {"error": "Действие не найдено."}, 404
    if action in ("approve", "activate", "reject") and g.operator.role != "admin":
        return {"error": "Подтверждать и отклонять заявки может только администратор."}, 403
    session = get_session()
    item = find_request(session, request_id, lock=True)
    if item is None:
        return {"error": "Заявка не найдена."}, 404
    now = datetime.now(timezone.utc)
    advanced = advance_request(session, item, now)
    if action == "approve":
        if item.status != "awaiting_approval" or now > item.valid_to:
            session.rollback()
            return {"error": "Заявка уже рассмотрена или срок её действия истёк."}, 409
        new_status = "active" if now >= item.valid_from else "pending"
        transition(session, item, new_status, action="approved", user_id=g.operator.id)
        failed = commit_mutation(session)
        if failed:
            return failed
        return serialize_request(find_request(session, request_id))
    transitions = {
        "activate": (("pending",), "active"),
        "close": (("active",), "closed"),
        "reject": (("awaiting_approval",), "rejected"),
    }
    allowed_statuses, new_status = transitions[action]
    if action == "activate" and (now < item.valid_from or now > item.valid_to):
        session.rollback()
        return {"error": "Активация возможна только в пределах срока заявки."}, 409
    if item.status not in allowed_statuses:
        current = serialize_request(item)
        if advanced:
            failed = commit_mutation(session)
            if failed:
                return failed
        else:
            session.rollback()
        return {"error": "Статус заявки уже изменился. Обновлена актуальная карточка.", "request": current}, 409
    if action == "reject" and g.operator.role != "admin":
        return mutation_error(session, "Отклонять заявку может только администратор.", 403)
    transition(session, item, new_status, action=action, user_id=g.operator.id)
    failed = commit_mutation(session)
    if failed:
        return failed
    return serialize_request(find_request(session, request_id))


@bp.patch("/<int:request_id>")
def update_request(request_id):
    if g.operator.role != "admin":
        return {"error": "Редактировать заявку может только администратор."}, 403
    fields, error, code = parse_fields(request.get_json(silent=True), editing=True)
    if error:
        return error, code
    if not fields:
        return {"error": "Укажите поля для изменения."}, 400
    session = get_session()
    item = find_request(session, request_id, lock=True)
    if item is None:
        return {"error": "Заявка не найдена."}, 404
    if "substation_id" in fields and session.get(Substation, fields["substation_id"]) is None:
        return mutation_error(session, "Подстанция не найдена.")
    if "type_id" in fields and session.get(RequestType, fields["type_id"]) is None:
        return mutation_error(session, "Тип заявки не найден.")
    new_start = fields.get("valid_from", item.valid_from)
    new_end = fields.get("valid_to", item.valid_to)
    if new_end <= new_start:
        return mutation_error(session, "Окончание должно быть позже начала.")
    now = datetime.now(timezone.utc)
    advanced_before_edit = advance_request(session, item, now)
    before = request_values(item)
    changes = {}
    for name, value in fields.items():
        previous = getattr(item, name)
        if previous != value:
            after = value.isoformat() if isinstance(value, datetime) else value
            changes[name] = {"before": before[name], "after": after}

    if not changes:
        if advanced_before_edit:
            failed = commit_mutation(session)
            if failed:
                return failed
            return serialize_request(find_request(session, request_id))
        current = serialize_request(item)
        session.rollback()
        return current

    for name in changes:
        setattr(item, name, fields[name])
    item.updated_at = now
    add_audit(session, item, "updated", g.operator.id, {
        "before": before,
        "after": request_values(item),
        "changes": changes,
    })
    advance_request(session, item, now)
    failed = commit_mutation(session)
    if failed:
        return failed
    return serialize_request(find_request(session, request_id))


@bp.delete("/<int:request_id>")
def delete_request(request_id):
    if g.operator.role != "admin":
        return {"error": "Удалять заявку может только администратор."}, 403
    session = get_session()
    item = find_request(session, request_id, lock=True)
    if item is None:
        return {"error": "Заявка не найдена."}, 404
    before = request_values(item)
    item.deleted_at = datetime.now(timezone.utc)
    item.updated_at = item.deleted_at
    add_audit(session, item, "deleted", g.operator.id, {
        "before": before,
        "deleted_at": item.deleted_at.isoformat(),
        "changes": {"deleted_at": {"before": None, "after": item.deleted_at.isoformat()}},
    })
    failed = commit_mutation(session)
    if failed:
        return failed
    return {"id": request_id, "deleted": True}
