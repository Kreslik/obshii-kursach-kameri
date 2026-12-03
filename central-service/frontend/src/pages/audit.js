import { request } from "../api/http.js";
import { element, timestamp } from "../components/monitoring.js";
import { recordTable } from "../components/recordTable.js";
import { requestStatuses } from "../components/filters.js";

const alertActions = {
  "alert.confirmed": "Подтверждена",
  "alert.false_positive": "Ложное срабатывание",
  "alert.linked": "Связана с заявкой",
};

const requestActions = {
  "access_request.created": "Создана",
  "access_request.approved": "Подтверждена",
  "access_request.updated": "Изменена",
  "access_request.deleted": "Удалена",
  "access_request.activate": "Активирована вручную",
  "access_request.close": "Закрыта вручную",
  "access_request.reject": "Отклонена",
  "access_request.auto_activated": "Автоматически активирована",
  "access_request.auto_closed": "Автоматически закрыта",
};

const requestFieldLabels = {
  substation_id: "Подстанция",
  type_id: "Тип заявки",
  responsible: "Ответственный",
  people_count: "Число людей",
  valid_from: "Начало срока",
  valid_to: "Окончание срока",
  status: "Статус",
  admin_comment: "Комментарий администратора",
  deleted_at: "Удаление",
};

function requestValue(field, value) {
  if (value == null || value === "") return "—";
  if (field === "status") return requestStatuses[value] ?? value;
  if (["valid_from", "valid_to", "deleted_at"].includes(field)) {
    const instant = new Date(value);
    if (!Number.isNaN(instant.getTime())) {
      return new Intl.DateTimeFormat("ru-RU", {
        timeZone: "Europe/Moscow", dateStyle: "short", timeStyle: "short",
      }).format(instant);
    }
  }
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function requestChanges(item) {
  const details = item.details ?? {};
  let changes = details.changes;
  if (!changes && details.before && details.after) {
    changes = Object.fromEntries(Object.keys(details.after)
      .filter(field => JSON.stringify(details.before[field]) !== JSON.stringify(details.after[field]))
      .map(field => [field, {before: details.before[field], after: details.after[field]}]));
  }
  if (!changes && details.values) {
    changes = Object.fromEntries(Object.entries(details.values)
      .map(([field, value]) => [field, {before: null, after: value}]));
  }
  if (!changes && details.previous_status !== undefined) {
    changes = {status: {before: details.previous_status, after: details.new_status}};
  }
  if (!changes && details.deleted_at) {
    changes = {deleted_at: {before: null, after: details.deleted_at}};
  }
  const entries = Object.entries(changes ?? {});
  if (!entries.length) return element("span", "", "—");
  const list = element("ul", "audit-changes");
  for (const [field, value] of entries) {
    const row = element("li");
    const values = element("div", "audit-change-values");
    for (const [label, current] of [["Было", value.before], ["Стало", value.after]]) {
      const block = element("div", "audit-change-value");
      block.append(element("span", "audit-change-label", label),
        element("span", "audit-change-text", requestValue(field, current)));
      values.append(block);
    }
    row.append(element("strong", "audit-change-field", requestFieldLabels[field] ?? field), values);
    list.append(row);
  }
  if (entries.length === 1) return list;
  const disclosure = element("details", "audit-change-disclosure");
  disclosure.append(element("summary", "", `Показать изменения (${entries.length})`), list);
  return disclosure;
}

function historySection({title, searchLabel, queryName, endpoint, columns, renderRow}) {
  const section = element("section", "audit-history");
  section.append(element("h2", "", title));

  const form = element("form", "audit-search");
  form.setAttribute("aria-label", `Поиск: ${title.toLowerCase()}`);
  const input = element("input");
  input.id = `audit-${queryName}`;
  input.name = queryName;
  input.inputMode = "numeric";
  input.pattern = "[0-9]+";
  const label = element("label", "", searchLabel);
  label.htmlFor = input.id;
  label.append(input);
  const submit = element("button", "monitor-button", "Найти");
  submit.type = "submit";
  form.append(label, submit);

  const message = element("p", "monitor-message audit-message");
  message.setAttribute("role", "status");
  const table = recordTable(columns);
  const caption = table.createCaption();
  caption.className = "request-caption";
  caption.textContent = title;
  caption.id = `audit-caption-${queryName}`;
  const wrapper = element("div", "monitor-table-scroll");
  wrapper.setAttribute("role", "region");
  wrapper.setAttribute("aria-labelledby", caption.id);
  wrapper.tabIndex = 0;
  wrapper.append(table);

  const pager = element("div", "monitor-pager");
  const back = element("button", "monitor-button", "Назад");
  const next = element("button", "monitor-button", "Далее");
  back.type = next.type = "button";
  const pageLabel = element("span");
  pager.append(back, pageLabel, next);
  section.append(form, wrapper, message, pager);

  let page = 1;
  let selected = "";
  async function load(target) {
    try {
      const params = new URLSearchParams({page: target, per_page: 20});
      if (selected) params.set(queryName, selected);
      const response = await request(`${endpoint}?${params}`);
      const result = await response.json();
      const body = table.tBodies[0];
      body.replaceChildren();
      for (const item of result.items) {
        const row = body.insertRow();
        renderRow(row, item);
        Array.from(row.cells).forEach((cell, index) => { cell.dataset.label = columns[index]; });
      }
      page = result.page;
      pageLabel.textContent = `Страница ${page}`;
      back.disabled = page === 1;
      next.disabled = !result.has_more;
      message.textContent = result.items.length ? "" : (selected ? "Записей не найдено. Проверьте номер или очистите поиск." : "Записей пока нет.");
    } catch (error) {
      message.textContent = error.detail ?? "Не удалось загрузить журнал.";
    }
  }

  form.addEventListener("submit", event => {
    event.preventDefault();
    selected = input.value.trim();
    load(1);
  });
  back.addEventListener("click", () => load(page - 1));
  next.addEventListener("click", () => load(page + 1));
  load(1);
  return section;
}

export const audit = {
  title: "Журнал действий",
  render() {
    const view = element("div", "audit-page");
    view.append(historySection({
      title: "Обработка тревог",
      searchLabel: "Номер тревоги",
      queryName: "alert_id",
      endpoint: "audit/alerts",
      columns: ["Время", "Автор", "Действие", "Тревога", "Заявка"],
      renderRow(row, item) {
        row.insertCell().append(timestamp(item.created_at));
        row.insertCell().textContent = item.author_name ?? "—";
        row.insertCell().textContent = alertActions[item.action] ?? item.action;
        row.insertCell().textContent = "№" + item.alert_id;
        row.insertCell().textContent = item.request_id == null ? "—" : "№" + item.request_id;
      },
    }));
    view.append(historySection({
      title: "Изменения заявок",
      searchLabel: "Номер заявки",
      queryName: "request_id",
      endpoint: "audit/requests",
      columns: ["Время", "Автор", "Действие", "Заявка", "Изменённые поля: было → стало"],
      renderRow(row, item) {
        row.insertCell().append(timestamp(item.created_at));
        row.insertCell().textContent = item.author_name ?? (item.user_id == null ? "Система" : "—");
        row.insertCell().textContent = requestActions[item.action] ?? item.action;
        row.insertCell().textContent = "№" + item.request_id;
        row.insertCell().append(requestChanges(item));
      },
    }));
    return view;
  },
};
