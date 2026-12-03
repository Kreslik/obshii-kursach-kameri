import { request } from "../api/http.js";
import { requestFilters, requestStatuses } from "../components/filters.js";
import { element, timestamp } from "../components/monitoring.js";
import { recordTable } from "../components/recordTable.js";

const moscowOffset = "+03:00";

function action(label, handler, className = "monitor-button") {
  const button = element("button", className, label);
  button.type = "button";
  button.addEventListener("click", () => {
    if (!button.disabled && button.getAttribute("aria-disabled") !== "true") handler();
  });
  return button;
}

function selectedFilters(form) {
  const params = new URLSearchParams();
  for (const [key, text] of new FormData(form)) {
    if (text.trim()) params.set(key, text.trim());
  }
  return params;
}

function selectionLabel(filters, form) {
  const parts = [];
  for (const [key, value] of filters) {
    const field = form.elements.namedItem(key);
    if (field instanceof HTMLSelectElement) {
      parts.push(Array.from(field.options).find(option => option.value === value)?.text ?? value);
    } else if (key === "q") {
      parts.push("поиск «" + value + "»");
    } else {
      const date = value.split("-").reverse().join(".");
      parts.push((key === "date_from" ? "с " : "по ") + date + " МСК");
    }
  }
  return parts.join(" · ") || "все заявки";
}

function formatMoscowInput(value) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Europe/Moscow", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(new Date(value));
  const values = Object.fromEntries(parts.map(part => [part.type, part.value]));
  return `${values.year}-${values.month}-${values.day}T${values.hour}:${values.minute}`;
}

function localMoscowToIso(value) {
  const parsed = new Date(`${value}:00${moscowOffset}`);
  return Number.isNaN(parsed.getTime()) ? null : parsed.toISOString();
}

function currentStatus(item) {
  const now = Date.now();
  const start = Date.parse(item.valid_from);
  const end = Date.parse(item.valid_to);
  if (item.status === "rejected") return "rejected";
  if (item.status === "closed") return "closed";
  if (item.status === "pending") {
    if (now > end) return "closed";
    if (now >= start) return "active";
    return "pending";
  }
  if (item.status === "active" && now > end) return "closed";
  return item.status;
}

function requestRows(items, onOpen) {
  const rows = document.createDocumentFragment();
  for (const item of items) {
    const row = element("tr");
    const numberCell = element("th", "request-number");
    numberCell.scope = "row";
    numberCell.append(action("№" + item.id, () => onOpen(item.id), "request-open"));
    row.append(numberCell);
    row.insertCell().textContent = item.substation_name;
    row.insertCell().textContent = item.responsible;
    row.insertCell().append(timestamp(item.valid_from));
    row.insertCell().append(timestamp(item.valid_to));
    const statusValue = currentStatus(item);
    const status = element("span", "status-badge", requestStatuses[statusValue] ?? statusValue);
    status.dataset.status = statusValue;
    row.insertCell().append(status);
    rows.append(row);
  }
  return rows;
}

function field(form, title, name, type, options = {}) {
  const label = element("label", "request-form-field", title);
  let control;
  if (options.items) {
    control = element("select");
    control.add(new Option("Выберите значение", ""));
    for (const item of options.items) control.add(new Option(item.name, item.id));
  } else if (type === "textarea") {
    control = element("textarea");
  } else {
    control = element("input");
    control.type = type;
  }
  control.name = name;
  control.id = "request-field-" + name;
  control.required = options.required !== false;
  if (options.maxlength) control.maxLength = options.maxlength;
  if (options.min) control.min = options.min;
  if (options.step) control.step = options.step;
  if (options.value != null) control.value = options.value;
  label.append(control);
  return { label, control };
}

function requestsPage(operator) {
  const view = element("div", "requests-page");
  const listPanel = element("div", "requests-list-panel");
  const detailsPanel = element("section", "request-details");
  detailsPanel.hidden = true;
  const pageActions = element("div", "request-page-actions");
  const create = action("Создать заявку", () => openEditor(), "primary request-create");
  pageActions.append(create);

  const search = element("search");
  const form = requestFilters();
  search.append(form);
  const fields = form.elements;
  const catalogError = element("p", "request-catalog-error");
  catalogError.setAttribute("role", "status");
  const catalogRetry = action("Повторить загрузку справочников", loadCatalogs);
  catalogRetry.hidden = true;
  const catalogFeedback = element("div", "request-feedback");
  catalogFeedback.append(catalogError, catalogRetry);

  const progress = element("span");
  const message = element("span");
  message.id = "request-list-feedback";
  message.setAttribute("role", "status");
  const retry = action("Повторить запрос", () => load(failedPage));
  retry.hidden = true;
  const feedback = element("div", "request-feedback");
  feedback.append(progress, message, retry);
  const pane = element("div", "requests-pane");
  const region = element("div", "monitor-table-scroll");
  region.tabIndex = 0;
  region.setAttribute("role", "region");
  region.setAttribute("aria-labelledby", "request-table-title");
  const table = recordTable(["Номер", "Подстанция", "Ответственный", "Начало действия", "Окончание действия", "Статус"]);
  const caption = table.createCaption();
  caption.id = "request-table-title";
  caption.className = "request-caption";
  caption.textContent = "Список заявок";
  const empty = element("p", "monitor-empty");
  empty.setAttribute("role", "status");
  empty.tabIndex = -1;
  empty.hidden = true;
  region.append(table);
  const pager = element("div", "monitor-pager");
  const pageLabel = element("span", "monitor-secondary");
  const back = action("Назад", () => load(displayed.page - 1));
  const next = action("Далее", () => load(displayed.page + 1));
  pager.append(pageLabel, back, next);
  pager.hidden = true;
  pane.append(region, empty, pager);
  const fetchedAt = element("p", "request-timestamp monitor-secondary");
  listPanel.append(pageActions, search, catalogFeedback, feedback, pane, fetchedAt);
  view.append(listPanel, detailsPanel);

  const editor = element("dialog", "request-editor");
  editor.setAttribute("aria-labelledby", "request-editor-title");
  view.append(editor);
  const lifetime = new AbortController();
  let currentLoad;
  let typingTimer;
  let displayed;
  let failedPage = 1;
  let stations = [];
  let requestTypes = [];

  function updatePager(busy) {
    if (busy) {
      for (const control of [back, next]) control.setAttribute("aria-disabled", "true");
      return;
    }
    const focused = document.activeElement;
    const differentFilters = displayed?.filters.toString() !== selectedFilters(form).toString();
    for (const control of [back, next]) control.removeAttribute("aria-disabled");
    back.disabled = differentFilters || !(displayed?.page > 1);
    next.disabled = differentFilters || !displayed?.hasMore;
    pager.hidden = !displayed || (displayed.page === 1 && !displayed.hasMore);
    if ((focused === back || focused === next) && (focused.disabled || pager.hidden)) {
      const available = [back, next].find(control => !control.disabled && !pager.hidden);
      (available ?? (region.hidden ? empty : region)).focus({ preventScroll: true });
    }
  }

  function previousRowsNote() {
    if (!displayed) return "";
    return " Сохранена выборка «" + selectionLabel(displayed.filters, form) + "», стр. " + displayed.page + ".";
  }

  async function loadCatalogs() {
    catalogRetry.hidden = true;
    catalogError.textContent = "";
    try {
      const signal = AbortSignal.any([lifetime.signal, AbortSignal.timeout(15000)]);
      const [equipmentResponse, typesResponse] = await Promise.all([
        request("catalog/equipment", { signal, cache: "no-store" }),
        request("catalog/request-types", { signal, cache: "no-store" }),
      ]);
      const equipment = await equipmentResponse.json();
      const types = await typesResponse.json();
      if (lifetime.signal.aborted) return;
      stations = equipment.items;
      requestTypes = types.items;
      const selected = fields.substation_id.value;
      fields.substation_id.replaceChildren(new Option("Все подстанции", ""));
      for (const station of stations) fields.substation_id.add(new Option(station.name, station.id));
      fields.substation_id.value = selected;
    } catch {
      if (lifetime.signal.aborted) return;
      catalogError.textContent = "Не удалось загрузить справочники подстанций и типов заявок.";
      catalogRetry.hidden = false;
    }
  }

  function prepare() {
    clearTimeout(typingTimer);
    currentLoad?.abort();
    if (document.activeElement === retry) retry.setAttribute("aria-disabled", "true");
    else retry.hidden = true;
    updatePager(true);
    const { date_from: start, date_to: end } = fields;
    const reversed = start.value && end.value && start.value > end.value;
    for (const control of [start, end]) {
      const invalid = control.validity.badInput || (control === end && reversed);
      control.setAttribute("aria-invalid", invalid ? "true" : "false");
      if (invalid) control.setAttribute("aria-describedby", message.id);
      else control.removeAttribute("aria-describedby");
    }
    let error = "";
    if (start.validity.badInput || end.validity.badInput) error = "Введите день, месяц и год полностью.";
    else if (reversed) error = "Дата окончания периода должна быть не раньше даты начала.";
    message.textContent = error ? error + previousRowsNote() : "";
    progress.textContent = error ? "" : "Загружаем заявки…";
    pane.setAttribute("aria-busy", error ? "false" : "true");
    return !error;
  }

  async function load(page = 1) {
    if (!prepare()) return;
    const filters = selectedFilters(form);
    const params = new URLSearchParams(filters);
    params.set("page", page);
    params.set("per_page", "10");
    const controller = new AbortController();
    currentLoad = controller;
    try {
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
      const response = await request("requests?" + params, { signal, cache: "no-store" });
      const result = await response.json();
      if (controller.signal.aborted) return;
      table.tBodies[0].replaceChildren(requestRows(result.items, showDetails));
      displayed = { page: result.page, hasMore: result.has_more, filters };
      region.hidden = !result.items.length;
      empty.hidden = !region.hidden;
      empty.textContent = filters.size ? "По выбранным фильтрам заявок нет." : "Заявок нет.";
      pageLabel.textContent = "Страница " + result.page;
      fetchedAt.replaceChildren("Данные получены ", timestamp(new Date().toISOString()));
      message.textContent = "";
      const focusFromRetry = document.activeElement === retry;
      retry.hidden = true;
      if (focusFromRetry) (region.hidden ? empty : region).focus({ preventScroll: true });
    } catch {
      if (controller.signal.aborted) return;
      failedPage = page;
      message.textContent = "Не удалось загрузить заявки." + previousRowsNote();
      retry.removeAttribute("aria-disabled");
      retry.hidden = false;
    } finally {
      if (!controller.signal.aborted) {
        progress.textContent = "";
        pane.setAttribute("aria-busy", "false");
        updatePager(false);
      }
    }
  }

  async function showDetails(id, existing) {
    listPanel.hidden = true;
    detailsPanel.hidden = false;
    detailsPanel.setAttribute("aria-busy", "true");
    detailsPanel.replaceChildren(element("p", "monitor-secondary", "Загружаем карточку…"));
    try {
      let item = existing;
      if (!item) {
        const response = await request("requests/" + id, { cache: "no-store" });
        item = await response.json();
      }
      renderDetails(item);
    } catch (error) {
      detailsPanel.replaceChildren(element("p", "form-error", error.detail ?? "Не удалось загрузить карточку заявки."));
      detailsPanel.append(action("Повторить", () => showDetails(id)));
      detailsPanel.append(action("К списку заявок", backToList));
    } finally {
      detailsPanel.removeAttribute("aria-busy");
    }
  }

  function detailLine(container, label, value) {
    const line = element("p", "request-detail-line");
    const term = element("strong", "", label + " ");
    line.append(term, value);
    container.append(line);
  }

  function renderDetails(item) {
    detailsPanel.replaceChildren();
    const heading = element("h2", "", "Заявка №" + item.id);
    detailsPanel.append(heading);
    const status = currentStatus(item);
    const badge = element("span", "status-badge", requestStatuses[status] ?? status);
    badge.dataset.status = status;
    detailsPanel.append(badge);
    detailLine(detailsPanel, "Подстанция", item.substation_name);
    detailLine(detailsPanel, "Тип работ", item.request_type_name);
    detailLine(detailsPanel, "Ответственный", item.responsible);
    detailLine(detailsPanel, "Количество людей", String(item.people_count));
    const startLine = element("p", "request-detail-line");
    startLine.append(element("strong", "", "Начало действия (МСК) "), timestamp(item.valid_from));
    detailsPanel.append(startLine);
    const endLine = element("p", "request-detail-line");
    endLine.append(element("strong", "", "Окончание действия (МСК) "), timestamp(item.valid_to));
    detailsPanel.append(endLine);
    detailLine(detailsPanel, "Автор", item.creator_name);
    detailLine(detailsPanel, "Служебный комментарий", item.admin_comment || "Нет");

    const controls = element("div", "request-detail-actions");
    if (operator.role === "admin" && status === "awaiting_approval") {
      controls.append(action("Подтвердить", () => changeStatus(item.id, "approve")));
      controls.append(action("Отклонить", () => changeStatus(item.id, "reject")));
    }
    if (operator.role === "admin" && status === "pending" && Date.now() >= Date.parse(item.valid_from)) {
      controls.append(action("Активировать сейчас", () => changeStatus(item.id, "activate")));
    }
    if (["dispatcher", "admin"].includes(operator.role) && status === "active") {
      controls.append(action("Закрыть", () => changeStatus(item.id, "close")));
    }
    if (operator.role === "admin") {
      controls.append(action("Редактировать", () => openEditor(item)));
      controls.append(action("Удалить", () => deleteRequest(item.id)));
    }
    controls.append(action("К списку заявок", backToList));
    detailsPanel.append(controls);
  }

  async function changeStatus(id, actionName) {
    try {
      const response = await request(`requests/${id}/${actionName}`, {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
      const item = await response.json();
      await showDetails(id, item);
      await load(displayed?.page ?? 1);
    } catch (error) {
      if (error.status === 409 && error.payload?.request) renderDetails(error.payload.request);
      const note = element("p", "form-error", error.detail ?? "Не удалось изменить статус.");
      detailsPanel.prepend(note);
      if (error.status === 409) await load(displayed?.page ?? 1);
    }
  }

  async function deleteRequest(id) {
    if (!window.confirm("Пометить заявку №" + id + " как удалённую?")) return;
    try {
      await request("requests/" + id, {method: "DELETE"});
      backToList();
      await load(displayed?.page ?? 1);
    } catch (error) {
      const note = element("p", "form-error", error.detail ?? "Не удалось удалить заявку.");
      detailsPanel.prepend(note);
    }
  }

  function backToList() {
    detailsPanel.hidden = true;
    listPanel.hidden = false;
    load(displayed?.page ?? 1);
    create.focus({preventScroll: true});
  }

  function openEditor(item = null) {
    if (!stations.length || !requestTypes.length) {
      catalogError.textContent = "Справочники ещё не загружены. Повторите загрузку.";
      catalogRetry.hidden = false;
      return;
    }
    editor.replaceChildren();
    const heading = element("h2", "", item ? "Редактирование заявки №" + item.id : "Создать заявку");
    heading.id = "request-editor-title";
    const editorForm = element("form", "request-create-form");
    editorForm.method = "post";
    editorForm.action = item ? "/api/v1/requests/" + item.id : "/api/v1/requests";
    editorForm.setAttribute("aria-labelledby", heading.id);
    const fieldset = element("fieldset", "request-fields");
    fieldset.append(element("legend", "", "Реквизиты заявки"));
    const startDefault = item ? formatMoscowInput(item.valid_from) : formatMoscowInput(new Date().toISOString());
    const endDefault = item ? formatMoscowInput(item.valid_to) : formatMoscowInput(new Date(Date.now() + 2 * 60 * 60 * 1000).toISOString());
    const controls = [
      field(editorForm, "Подстанция", "substation_id", "select", {items: stations, value: item?.substation_id}),
      field(editorForm, "Тип заявки", "type_id", "select", {items: requestTypes, value: item?.type_id}),
      field(editorForm, "Ответственный", "responsible", "text", {value: item?.responsible}),
      field(editorForm, "Количество людей", "people_count", "number", {min: 1, step: 1, value: item?.people_count ?? 1}),
      field(editorForm, "Начало действия (МСК)", "valid_from", "datetime-local", {step: 60, value: startDefault}),
      field(editorForm, "Окончание действия (МСК)", "valid_to", "datetime-local", {step: 60, value: endDefault}),
    ];
    for (const entry of controls) fieldset.append(entry.label);
    editorForm.append(fieldset);
    if (item) {
      const comment = field(editorForm, "Служебный комментарий администратора", "admin_comment", "textarea", {required: false, value: item.admin_comment ?? ""});
      editorForm.append(comment.label);
    }
    const hint = element("p", "monitor-secondary", "Время вводится по Москве (UTC+03:00). Период включает указанные начало и окончание.");
    hint.id = "request-form-hint";
    editorForm.append(hint);
    if (!item) editorForm.append(element("p", "monitor-secondary", operator.role === "admin"
      ? "Заявка будет активна в пределах указанного срока."
      : "Заявка начнёт действовать после подтверждения администратором и начала срока."));
    const formError = element("p", "form-error");
    formError.id = "request-form-error";
    formError.setAttribute("role", "status");
    editorForm.append(formError);
    const formActions = element("div", "request-detail-actions");
    const save = element("button", "primary", item ? "Сохранить изменения" : "Создать заявку");
    save.type = "submit";
    formActions.append(save, action("Отмена", () => editor.close()));
    editorForm.append(formActions);
    editor.append(heading, editorForm);
    editor.addEventListener("close", () => create.focus({preventScroll: true}), {once: true});

    editorForm.addEventListener("submit", async event => {
      event.preventDefault();
      formError.textContent = "";
      const entries = Object.fromEntries(new FormData(editorForm));
      const startControl = editorForm.elements.valid_from;
      const endControl = editorForm.elements.valid_to;
      const start = localMoscowToIso(startControl.value);
      const end = localMoscowToIso(endControl.value);
      if (!start || !end || Date.parse(end) <= Date.parse(start)) {
        endControl.setCustomValidity("Окончание должно быть позже начала.");
        endControl.reportValidity();
        endControl.focus();
        endControl.addEventListener("input", () => endControl.setCustomValidity(""), {once: true});
        return;
      }
      const body = {
        substation_id: Number(entries.substation_id), type_id: Number(entries.type_id),
        responsible: entries.responsible, people_count: Number(entries.people_count),
        valid_from: start, valid_to: end,
      };
      if (item) body.admin_comment = entries.admin_comment;
      save.disabled = true;
      try {
        const response = await request(item ? "requests/" + item.id : "requests", {
          method: item ? "PATCH" : "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify(body),
        });
        const saved = await response.json();
        editor.close();
        if (!item) {
          await showDetails(saved.id, saved);
        } else {
          await showDetails(saved.id, saved);
          await load(displayed?.page ?? 1);
        }
      } catch (error) {
        formError.textContent = error.detail ?? "Не удалось сохранить заявку.";
        const invalid = error.field && editorForm.elements.namedItem(error.field);
        if (invalid) {
          invalid.setAttribute("aria-invalid", "true");
          invalid.setAttribute("aria-describedby", formError.id);
          invalid.focus();
        }
      } finally {
        save.disabled = false;
      }
    });
    editor.showModal();
    editorForm.elements.substation_id.focus();
  }

  function scheduleLoad() {
    if (prepare()) typingTimer = setTimeout(() => load(), 250);
  }
  fields.q.addEventListener("input", event => { if (!event.isComposing) scheduleLoad(); });
  fields.q.addEventListener("compositionend", scheduleLoad);
  for (const control of [fields.date_from, fields.date_to]) {
    let value = control.value;
    let incomplete = control.validity.badInput;
    function dateEdited() {
      if (control.value === value && control.validity.badInput === incomplete) return;
      value = control.value;
      incomplete = control.validity.badInput;
      scheduleLoad();
    }
    for (const event of ["input", "change", "keyup", "blur"]) control.addEventListener(event, dateEdited);
  }
  form.addEventListener("change", event => { if (event.target instanceof HTMLSelectElement) load(); });
  form.addEventListener("submit", event => { event.preventDefault(); load(); });
  loadCatalogs();
  load();
  const refresh = setInterval(() => {
    if (!listPanel.hidden) load(displayed?.page ?? 1);
  }, 30000);
  return { view, dispose() {
    clearInterval(refresh);
    clearTimeout(typingTimer);
    currentLoad?.abort();
    lifetime.abort();
    if (editor.open) editor.close();
  } };
}

let active;
export const requests = {
  title: "Заявки",
  render(operator) {
    this.dispose();
    active = requestsPage(operator);
    return active.view;
  },
  dispose() { active?.dispose(); active = undefined; },
};
