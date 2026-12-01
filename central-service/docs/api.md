# API центрального сервиса

Базовый путь REST API — /api/v1. Клиент написан на обычных JavaScript-модулях; сгенерированного клиента и спецификации OpenAPI в проекте нет.

## Идентификация камер и каталог оборудования

Камера идентифицируется только составным ключом (node_id, camera_id). Значение camera_id уникально только внутри узла. Не используйте отдельный camera_id или прежний cameras.id как идентификатор камеры.

### GET /catalog/equipment

Возвращает подстанции, вложенные в них узлы и камеры. Принадлежность камеры определяется по связи cameras.node_id → edge_nodes.id → edge_nodes.substation_id; у камеры нет собственного substation_id.

```json
{
  "items": [
    {
      "id": 13,
      "name": "Подстанция Северная",
      "nodes": [
        {
          "id": 7,
          "name": "Северный узел",
          "status": "online",
          "last_heartbeat_at": "2026-12-01T10:00:15+03:00"
        }
      ],
      "cameras": [
        {
          "node_id": 7,
          "camera_id": 1,
          "name": "Въезд",
          "is_active": true
        }
      ]
    }
  ]
}
```

nodes[].status — текущее состояние связи с узлом (online или offline). Если heartbeat не поступал 45 секунд, фоновая задача меняет это состояние на `offline`; интерфейс показывает текущее значение, но история переходов heartbeat не ведётся и запись в `audit_log` не создаётся. cameras[].is_active — состояние камеры (true или false). Эти значения независимы, API не выводит одно из другого. Устаревшее поле cameras[].status не возвращается.

### PATCH /catalog/nodes/{node_id}/cameras/{camera_id}

Меняет отображаемое имя камеры. Обе части составного ключа обязательны в пути. Переименование не меняет ни один ключ камеры и не затрагивает внешние ключи в журнале камеры или детекциях.

Запрос:

```json
{"node_id": 7, "camera_id": 1, "name": "Северный въезд"}
```

Успешный ответ:

```json
{"name": "Северный въезд"}
```

Старый маршрут по подстанции /catalog/substations/{substation_id}/cameras/{camera_id} удалён: в нём отсутствует node_id и локальный номер камеры может быть неоднозначен. Для отсутствующей пары (node_id, camera_id) возвращается 404, для неверных полей запроса — 400, для изменения справочника пользователем без роли администратора — 403.

### Размещение узла

POST /catalog/substations/{substation_id}/nodes создаёт узел на выбранной подстанции. Имя узла меняется через PATCH /catalog/nodes/{node_id}. Этот запрос принимает поле name; передача substation_id возвращает 409 с полем field: "substation_id", поскольку размещение узла неизменно после создания.

## Детекции и тревоги

GET /detections и GET /alerts возвращают страницу items. Оба маршрута принимают query-параметры substation_id, page и per_page. Подстанция и её название определяются через узел события.

Поля элемента GET /detections:

| Поле | Тип | Значение |
|---|---|---|
| id | строка | UUID детекции, значение detections.id |
| detected_at | строка | Время в ISO 8601 |
| node_id, camera_id | целые числа | Составной ключ камеры |
| substation_id | целое число | Подстанция, связанная с edge_nodes |
| substation_name, camera_name | строки | Отображаемые названия |
| matched_request_id | целое число или null | Заявка, сопоставленная с детекцией |
| alert_id | строка или null | Идентификатор созданной тревоги |

Пример ответа GET /detections:

```json
{
  "items": [
    {
      "id": "59639911-f069-4f59-befb-0f17b6290d3c",
      "detected_at": "2026-12-01T10:00:10+03:00",
      "node_id": 7,
      "substation_id": 13,
      "substation_name": "Подстанция Северная",
      "camera_id": 1,
      "camera_name": "Въезд",
      "matched_request_id": null,
      "alert_id": "42"
    }
  ],
  "page": 1,
  "per_page": 20,
  "has_more": false
}
```

Элемент GET /alerts содержит id (строка), detection_id (UUID в строке), status, processed_at, detected_at, node_id, camera_id, matched_request_id, substation_id, substation_name и camera_name. API выдаёт UUID в канонической нижней форме и не преобразует идентификаторы детекций в целые числа.

Пример элемента GET /alerts:

```json
{
  "id": "42",
  "detection_id": "59639911-f069-4f59-befb-0f17b6290d3c",
  "status": "new",
  "processed_at": null,
  "substation_id": 13,
  "substation_name": "Подстанция Северная",
  "detected_at": "2026-12-01T10:00:10+03:00",
  "node_id": 7,
  "camera_id": 1,
  "matched_request_id": null,
  "camera_name": "Въезд"
}
```

В карточках тревог камера показывается вместе с node_id и camera_id. Центральная система не управляет ROI и не отображает ROI: API не предоставляет для него поля или маршруты, а интерфейс не показывает ROI. `camera_log` пока не представлен в API и интерфейсе как история камеры; отдельный экран истории не добавлялся.

## События обновления оборудования

Событие update содержит type: "update" и substation_id. Если более новое событие камеры изменило её состояние, в нём также передаются node_id, camera_id, previous_is_active и is_active. Последние два поля — JSON boolean. Состояние связи с узлом по-прежнему отдельно доступно через GET /catalog/equipment.
