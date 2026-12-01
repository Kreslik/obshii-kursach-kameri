import { request } from "../api/http.js";
import { element } from "./monitoring.js";

export function openEquipmentForm(host, target, signal, onSaved) {
  const invoker = document.activeElement;
  const dialog = element("dialog", "equipment-dialog");
  const title = element("h2", "", target ? "Переименование оборудования" : "Новая подстанция");
  title.id = "equipment-form-title";
  dialog.setAttribute("aria-labelledby", title.id);
  const form = element("form", "equipment-form");
  form.append(title);
  if (target) form.append(element("p", "monitor-secondary", target.label));
  const fieldNames = target ? ["name"] : ["code", "name", "address"];
  const labels = { code: "Код", name: "Название", address: "Адрес" };
  const errors = new Map();
  for (const name of fieldNames) {
    const group = element("div", "equipment-field");
    const label = element("label", "", labels[name]);
    const input = element("input");
    input.name = name;
    input.id = "equipment-field-" + name;
    input.required = name !== "address";
    if (name !== "address") input.maxLength = 255;
    input.autofocus = name === fieldNames[0];
    input.value = target?.name ?? "";
    label.htmlFor = input.id;
    const error = element("small", "equipment-field-error");
    error.id = input.id + "-error";
    input.addEventListener("input", () => {
      error.textContent = "";
      input.removeAttribute("aria-invalid");
      input.removeAttribute("aria-describedby");
    });
    errors.set(name, error);
    group.append(label, input, error);
    form.append(group);
  }
  const message = element("p", "equipment-form-status");
  message.setAttribute("role", "status");
  const actions = element("div", "equipment-form-actions");
  const cancel = element("button", "monitor-button", "Отмена");
  cancel.type = "button";
  cancel.addEventListener("click", () => dialog.close());
  const submit = element("button", "monitor-button save-equipment", target ? "Сохранить" : "Создать");
  submit.type = "submit";
  actions.append(cancel, submit);
  form.append(message, actions);
  dialog.append(form);
  host.append(dialog);
  dialog.addEventListener("close", () => {
    dialog.remove();
    // A heartbeat can replace the original equipment row while this form is open.
    if (target && !invoker?.isConnected && host.isConnected && document.activeElement === document.body) {
      host.querySelector('[data-resource="' + CSS.escape(target.resource) + '"]')?.focus();
    }
  }, { once: true });
  dialog.showModal();

  function fieldError(name, text) {
    const field = form.elements.namedItem(name);
    const error = errors.get(name);
    error.textContent = text;
    field.setAttribute("aria-invalid", "true");
    field.setAttribute("aria-describedby", error.id);
    field.focus();
  }

  let saving = false;
  dialog.addEventListener("cancel", event => {
    if (saving) event.preventDefault();
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (saving) return;
    const data = {};
    for (const name of fieldNames) {
      const input = form.elements.namedItem(name);
      data[name] = input.value.trim();
      if (input.required && !data[name]) {
        fieldError(name, "Заполните поле «" + labels[name] + "».");
        return;
      }
    }
    saving = true;
    for (const input of form.querySelectorAll("input")) input.readOnly = true;
    submit.disabled = cancel.disabled = true;
    message.textContent = "Сохраняем…";
    try {
      const response = await request(target?.resource ?? "catalog/substations", {
        method: target ? "PATCH" : "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data), signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
      });
      const result = await response.json();
      if (signal.aborted) return;
      dialog.close();
      onSaved(result);
    } catch (error) {
      if (signal.aborted) return;
      message.textContent = "";
      if (errors.has(error.field)) fieldError(error.field, error.detail);
      else if (error.status === 404 && target?.cameraId != null) {
        message.textContent = "Камера " + target.nodeId + ":" + target.cameraId
          + " не найдена. Обновите список оборудования и повторите.";
      } else {
        message.textContent = error.detail || "Не удалось сохранить изменения. Проверьте соединение и повторите попытку.";
      }
    } finally {
      saving = false;
      for (const input of form.querySelectorAll("input")) input.readOnly = false;
      submit.disabled = cancel.disabled = false;
    }
  });
}

export function openNodeForm(host, station, signal, onSaved) {
  const dialog = element("dialog", "equipment-dialog");
  const title = element("h2", "", "Новый узел · " + station.name);
  title.id = "node-form-title";
  dialog.setAttribute("aria-labelledby", title.id);
  const form = element("form", "equipment-form");
  form.setAttribute("aria-labelledby", title.id);
  form.append(title, element("p", "monitor-secondary", "Подстанция «" + station.name + "» · №" + station.id));
  const label = element("label", "", "Название узла");
  const input = element("input");
  input.name = "name";
  input.id = "new-node-name";
  input.required = true;
  input.maxLength = 255;
  input.autofocus = true;
  label.htmlFor = input.id;
  const fieldError = element("small", "equipment-field-error");
  fieldError.id = input.id + "-error";
  input.addEventListener("input", () => { fieldError.textContent = ""; input.removeAttribute("aria-invalid"); });
  form.append(label, input, fieldError);
  const feedback = element("p", "equipment-form-status");
  feedback.setAttribute("role", "status");
  const actions = element("div", "equipment-form-actions");
  const cancel = element("button", "monitor-button", "Отмена");
  cancel.type = "button";
  cancel.addEventListener("click", () => dialog.close());
  const submit = element("button", "monitor-button save-equipment", "Создать узел");
  submit.type = "submit";
  actions.append(cancel, submit);
  form.append(feedback, actions);
  dialog.append(form);
  host.append(dialog);
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  dialog.showModal();
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const name = input.value.trim();
    if (!name) {
      fieldError.textContent = "Введите название узла.";
      input.setAttribute("aria-invalid", "true");
      input.setAttribute("aria-describedby", fieldError.id);
      input.focus();
      return;
    }
    input.readOnly = true;
    submit.disabled = cancel.disabled = true;
    feedback.textContent = "Сохраняем…";
    try {
      const response = await request("catalog/substations/" + station.id + "/nodes", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }), signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
      });
      const result = await response.json();
      if (!signal.aborted) { dialog.close(); onSaved(result); }
    } catch (error) {
      if (signal.aborted) return;
      feedback.textContent = "";
      if (error.field === "name") {
        fieldError.textContent = error.detail;
        input.setAttribute("aria-invalid", "true");
        input.setAttribute("aria-describedby", fieldError.id);
        input.focus();
      } else feedback.textContent = error.detail || "Не удалось сохранить узел. Повторите попытку.";
    } finally {
      input.readOnly = false;
      submit.disabled = cancel.disabled = false;
    }
  });
}
