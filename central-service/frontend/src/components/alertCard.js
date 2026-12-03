import { request } from "../api/http.js";
import { element, statusBadge, timestamp } from "./monitoring.js";
import { attachAlertFrame } from "./alertFrame.js";

export function alertCard(alert, onDecision) {
  const card = element("details", "alert-card");
  card.dataset.alertId = alert.id;
  card.dataset.snapshot = JSON.stringify(alert);
  const row = element("summary", "alert-summary");
  const site = element("span", "alert-location");
  site.append(element("strong", "", alert.substation_name), element("span", "monitor-secondary",
    "Узел " + alert.node_id + " · камера " + alert.camera_id + " · " + alert.camera_name));
  const when = element("span", "alert-time");
  when.append(element("small", "monitor-secondary", "Время обнаружения"), timestamp(alert.detected_at));
  row.append(element("strong", "alert-number", "Тревога №" + alert.id), statusBadge(alert.status), site, when);
  const metadata = element("dl", "alert-metadata");
  const fields = [["Время обнаружения", timestamp(alert.detected_at)], ["UUID детекции", alert.detection_id],
    ["Автоматическая заявка", alert.matched_request_id == null ? "Нет" : "№" + alert.matched_request_id],
    ["Ручная связь с заявкой", alert.linked_request_id == null ? "Нет" : "№" + alert.linked_request_id]];
  if (alert.processed_at) fields.push(["Обработал", alert.processor_name], ["Время обработки", timestamp(alert.processed_at)]);
  for (const [label, value] of fields) {
    const pair = element("div"), definition = element("dd");
    definition.append(value);
    pair.append(element("dt", "", label), definition);
    metadata.append(pair);
  }
  card.append(row, metadata, attachAlertFrame(card, alert));
  if (alert.status !== "new") return card;
  const actions = element("div", "alert-actions");
  const notice = element("p", "monitor-message");
  notice.setAttribute("role", "status");
  const makeButton = (text, handler) => {
    const button = element("button", "monitor-button", text);
    button.type = "button";
    button.addEventListener("click", handler);
    return button;
  };
  async function save(action, requestId) {
    for (const button of actions.querySelectorAll("button")) button.disabled = true;
    notice.textContent = "Сохраняем…";
    try {
      const body = { action };
      if (requestId !== undefined) body.request_id = requestId;
      const response = await request("alerts/" + alert.id + "/decision", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      onDecision(await response.json(), "Решение сохранено.");
    } catch (error) {
      if (error.status === 409 && error.payload?.alert) onDecision(error.payload.alert, error.detail);
      else notice.textContent = error.detail ?? "Не удалось сохранить решение.";
    } finally {
      for (const button of actions.querySelectorAll("button")) button.disabled = false;
    }
  }
  const choose = element("div");
  choose.hidden = true;
  const form = element("form");
  form.setAttribute("aria-label", "Выбор заявки для тревоги №" + alert.id);
  const label = element("label", "", "Подходящая заявка");
  const select = element("select");
  select.id = "alert-request-" + alert.id;
  select.name = "request_id";
  select.required = true;
  label.htmlFor = select.id;
  select.add(new Option("Выберите заявку", ""));
  const submit = element("button", "monitor-button", "Сохранить связь");
  submit.type = "submit";
  const cancel = makeButton("Отмена", () => { choose.hidden = true; select.value = ""; });
  form.append(label, select, submit, cancel);
  form.addEventListener("submit", event => { event.preventDefault(); save("link", Number(select.value)); });
  choose.append(form);
  const link = makeButton("Связать с заявкой", async () => {
    choose.hidden = false;
    notice.textContent = "Загружаем заявки…";
    try {
      let page = 1, result;
      select.replaceChildren(new Option("Выберите заявку", ""));
      do {
        result = await (await request(`alerts/${alert.id}/requests?page=${page}&per_page=100`)).json();
        for (const item of result.items) {
          const date = value => new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "short", timeZone: "Europe/Moscow" }).format(new Date(value));
          select.add(new Option(`№${item.id} · ${item.responsible} · ${item.request_type_name} · ${date(item.valid_from)} — ${date(item.valid_to)} МСК · ${item.status}`, item.id));
        }
        page++;
      } while (result.has_more);
      notice.textContent = select.options.length === 1 ? "Подходящих заявок нет." : "";
      select.focus();
    } catch (error) { notice.textContent = error.detail ?? "Не удалось загрузить заявки."; }
  });
  actions.append(makeButton("Подтвердить", () => save("confirm")),
    makeButton("Ложное срабатывание", () => save("false_positive")), link, choose, notice);
  card.append(actions);
  return card;
}
