import { request } from "../api/http.js";
import { alertFeed } from "../components/alertFeed.js";
import { alertCard } from "../components/alertCard.js";
import { cameraGrid } from "../components/cameraGrid.js";
import { detectionTable } from "../components/detectionTable.js";
import { openEquipmentForm, openNodeForm } from "../components/equipmentForm.js";
import { element, timestamp } from "../components/monitoring.js";

function button(label, action) {
  const control = element("button", "monitor-button", label);
  control.type = "button";
  control.addEventListener("click", action);
  return control;
}

function panel(id, title) {
  const section = element("section", "monitor-panel " + id);
  const heading = element("h2", "panel-heading", title);
  heading.id = id + "-heading";
  section.setAttribute("aria-labelledby", heading.id);
  const body = element("div", "panel-body");
  section.append(heading, body);
  return { section, body, heading };
}

function pager(title, onChange) {
  let current = 1;
  const bar = element("div", "monitor-pager");
  const label = element("span", "monitor-secondary");
  const back = button("Назад", () => onChange(current - 1));
  const next = button("Далее", () => onChange(current + 1));
  back.setAttribute("aria-label", title + " · Предыдущая страница");
  next.setAttribute("aria-label", title + " · Следующая страница");
  bar.append(label, back, next);
  bar.hidden = true;
  return { bar, update(page) {
    current = page.page;
    label.textContent = "Страница " + current;
    back.disabled = current <= 1;
    next.disabled = !page.has_more;
    bar.hidden = current === 1 && !page.has_more;
  } };
}

function listUrl(resource, station, page, filters = {}) {
  const search = new URLSearchParams({ page, per_page: 10 });
  if (station) search.set("substation_id", station);
  for (const [key, value] of Object.entries(filters)) if (value) search.set(key, value);
  return resource + "?" + search;
}

function dashboard(operator) {
  const view = element("div", "dispatcher");
  const toolbar = element("div", "monitor-toolbar");
  const filter = element("search", "station-filter");
  const select = element("select");
  select.id = "station-filter";
  select.add(new Option("Все подстанции", ""));
  const label = element("label", "", "Подстанция");
  label.htmlFor = select.id;
  filter.append(label, select);
  const connection = element("span", "stream-state");
  connection.setAttribute("role", "status");
  const fetchedAt = element("span", "monitor-secondary");
  const status = element("div", "monitor-status");
  status.append(connection, fetchedAt);
  toolbar.append(filter, status);
  const message = element("p", "monitor-message");
  message.setAttribute("role", "status");
  const retry = button("Повторить запрос", () => load(failedSelection ?? displayed));
  retry.hidden = true;
  const feedback = element("div", "monitor-feedback");
  feedback.append(message, retry);

  const alerts = panel("alerts", "Лента тревог");
  const search = element("search", "alert-filter-region");
  const filterForm = element("form", "request-filters alert-filters");
  filterForm.setAttribute("aria-label", "Фильтры тревог");
  const controls = {};
  function field(name, title, type) {
    const wrap = element("label", "", title);
    const control = element(type === "select" ? "select" : "input");
    if (type !== "select") control.type = type;
    control.name = name;
    wrap.append(control);
    filterForm.append(wrap);
    controls[name] = control;
    return control;
  }
  const query = field("q", "Поиск: номер тревоги, UUID, подстанция, камера", "search");
  query.maxLength = 200;
  const camera = field("camera", "Камера (узел и номер)", "select");
  camera.add(new Option("Все камеры", ""));
  const alertStatus = field("status", "Статус тревоги", "select");
  for (const [value, title] of [["", "Все статусы"], ["new", "Новая"], ["confirmed", "Подтверждена"],
    ["false_positive", "Ложная"], ["linked", "Связана с заявкой"]]) alertStatus.add(new Option(title, value));
  field("date_from", "Обнаружена с (МСК)", "date");
  field("date_to", "Обнаружена по (МСК)", "date");
  const apply = element("button", "primary alert-filter-apply", "Применить");
  apply.type = "submit";
  filterForm.append(apply);
  search.append(filterForm);
  alerts.section.insertBefore(search, alerts.body);
  const decisionNotice = element("p", "monitor-message");
  decisionNotice.setAttribute("role", "status");
  alerts.section.insertBefore(decisionNotice, alerts.body);
  const equipment = panel("equipment", "Оборудование");
  const canEdit = operator?.role === "admin";
  const lifetime = new AbortController();
  const equipmentNotice = element("p", "equipment-notice");
  equipmentNotice.setAttribute("role", "status");
  if (canEdit) {
    const header = element("div", "equipment-heading");
    const create = button("+ Подстанция", () => editEquipment());
    equipment.heading.replaceWith(header);
    header.append(equipment.heading, create);
    equipment.section.insertBefore(equipmentNotice, equipment.body);
  }
  const detections = panel("detections", "Последние детекции");
  const top = element("div", "monitor-grid");
  top.append(alerts.section, equipment.section);
  view.append(toolbar, feedback, top, detections.section);
  let displayed = { station: "", alerts: 1, detections: 1, filters: {} };
  let hasSnapshot = false;
  let failedSelection;
  let loadingSelection;
  let catalogKey;
  let equipmentKey;
  let stations = [];
  const equipmentVisibility = {
    collapsedStations: new Set(),
    collapsedNodes: new Set(),
    stationChanges: new Map(),
    nodeChanges: new Map(),
    previousStatuses: new Map(),
  };
  let currentLoad;
  const queuedUpdates = new Map();
  let stopStream;
  let disposed = false;
  let alertIds = new Set();
  let pinnedAlert = null;

  function onDecision(alert, text) {
    pinnedAlert = alert;
    decisionNotice.textContent = text;
    load({ ...displayed }, true);
  }

  function updateAlerts(items, openSnapshots = []) {
    const previousCards = Array.from(alerts.body.querySelectorAll("details.alert-card"));
    const old = new Map(Array.from(alerts.body.querySelectorAll("details[open]"), row => [row.dataset.alertId, row]));
    const feed = alertFeed(items, onDecision);
    for (const row of feed.querySelectorAll("details")) {
      const previous = old.get(row.dataset.alertId);
      if (previous) {
        row.open = true;
        if (previous.dataset.snapshot === row.dataset.snapshot) row.replaceWith(previous);
        old.delete(row.dataset.alertId);
      }
    }
    // Keep an open card visible even when its status no longer matches the filter.
    for (const [id, row] of old) {
      const item = openSnapshots.find(snapshot => String(snapshot.id) === id)
        ?? (pinnedAlert && String(pinnedAlert.id) === id ? pinnedAlert : null);
      if (item) {
        const updated = alertCard(item, onDecision);
        updated.open = true;
        feed.prepend(element("p", "monitor-secondary", "Открытая карточка вне текущей выборки"), updated);
      } else feed.prepend(row);
    }
    for (const previous of previousCards) {
      if (!feed.contains(previous)) previous.disposeFrame?.();
    }
    alerts.body.replaceChildren(feed);
  }

  function showEquipment(stationId) {
    const key = JSON.stringify(stations.map(({id, name}) => [id, name]));
    if (catalogKey !== key) {
      select.replaceChildren(new Option("Все подстанции", ""),
        ...stations.map(station => new Option(station.name, station.id)));
      catalogKey = key;
    }
    select.value = stationId;
    const selectedCamera = camera.value;
    camera.replaceChildren(new Option("Все камеры", ""), ...stations.flatMap(station =>
      station.cameras.map(item => new Option(station.name + " · узел " + item.node_id + " · камера " + item.camera_id + " · " + item.name,
        item.node_id + ":" + item.camera_id))));
    camera.value = selectedCamera;
    const visible = stations.filter(station => !stationId || String(station.id) === stationId);
    const nextKey = JSON.stringify(visible);
    if (nextKey === equipmentKey) return;
    equipmentKey = nextKey;
    const focusedResource = document.activeElement?.dataset.resource;
    equipment.body.replaceChildren(cameraGrid(visible, canEdit ? editEquipment : undefined,
      canEdit ? station => editEquipment({ createNode: true, station }) : undefined, canEdit,
      equipmentVisibility));
    if (focusedResource) {
      equipment.body.querySelector('[data-resource="' + CSS.escape(focusedResource) + '"]')?.focus({ preventScroll: true });
    }
  }

  function editEquipment(target) {
    if (target?.createNode) {
      openNodeForm(view, target.station, lifetime.signal, result => {
        const station = stations.find(item => String(item.id) === String(result.substation_id));
        if (station && !station.nodes.some(node => String(node.id) === String(result.node_id))) {
          station.nodes.push({ id: result.node_id, name: result.name, status: "offline", last_heartbeat_at: null });
        }
        showEquipment(displayed.station);
        equipmentNotice.textContent = "Узел создан на подстанции №" + result.substation_id + ". node_id: " + result.node_id + ".";
      });
      return;
    }
    openEquipmentForm(view, target, lifetime.signal, result => {
      if (target) {
        const station = stations.find(item => item.id === target.stationId);
        const device = target.cameraId != null
          ? station?.cameras.find(camera => camera.camera_id === target.cameraId && camera.node_id === target.nodeId)
          : station?.nodes.find(node => node.id === target.nodeId);
        if (device) device.name = result.name;
        equipmentNotice.textContent = "Сохранено название «" + result.name + "».";
        showEquipment(displayed.station);
        load(loadingSelection ?? displayed, true);
        return;
      }
      // The committed POST identifies the new station even if the next GET is delayed.
      const id = String(result.id);
      if (!stations.some(item => item.id === result.id)) stations.push({ ...result, nodes: [], cameras: [] });
      displayed = { ...displayed, station: id, alerts: 1, detections: 1 };
      showEquipment(id);
      equipmentNotice.textContent = "Подстанция «" + result.name + "» создана. Создайте на ней узел и используйте его node_id в сообщениях Kafka.";
      // The previous rows and timestamp describe a different filter.
      hasSnapshot = false;
      alertIds.clear();
      fetchedAt.replaceChildren();
      for (const card of alerts.body.querySelectorAll("details.alert-card")) card.disposeFrame?.();
      for (const disclosure of detections.body.querySelectorAll("details.detection-frame")) disclosure.disposeFrame?.();
      alerts.body.replaceChildren();
      detections.body.replaceChildren();
      alertPages.update({ page: 1, has_more: false });
      detectionPages.update({ page: 1, has_more: false });
      load(displayed);
    });
  }

  function changePage(resource, page) {
    load({ ...displayed, [resource]: page });
  }
  const alertPages = pager("Тревоги", page => changePage("alerts", page));
  const detectionPages = pager("Детекции", page => changePage("detections", page));
  alerts.section.append(alertPages.bar);
  detections.section.append(detectionPages.bar);

  select.addEventListener("change", () => {
    equipmentNotice.textContent = "";
    const target = { ...displayed, station: select.value, alerts: 1, detections: 1 };
    select.value = displayed.station;
    load(target);
  });

  filterForm.addEventListener("submit", event => {
    event.preventDefault();
    const [node_id, camera_id] = camera.value ? camera.value.split(":") : ["", ""];
    if (controls.date_from.value && controls.date_to.value && controls.date_from.value > controls.date_to.value) {
      decisionNotice.textContent = "Дата окончания раньше даты начала.";
      controls.date_to.focus();
      return;
    }
    decisionNotice.textContent = "";
    load({ ...displayed, alerts: 1, filters: { q: query.value.trim(), status: alertStatus.value,
      node_id, camera_id, date_from: controls.date_from.value, date_to: controls.date_to.value } });
  });

  function describe(selection) {
    const station = Array.from(select.options).find(option => option.value === selection.station);
    return (station?.text ?? "Подстанция №" + selection.station)
      + " · тревоги, стр. " + selection.alerts + " · детекции, стр. " + selection.detections;
  }

  function showFailure() {
    message.textContent = hasSnapshot
      ? "Не удалось загрузить «" + describe(failedSelection) + "». Показаны последние полученные данные."
      : "Не удалось загрузить данные центра. Проверьте соединение.";
    retry.hidden = false;
  }

  async function load(selection, background = false) {
    currentLoad?.abort();
    const controller = new AbortController();
    currentLoad = controller;
    loadingSelection = selection;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]);
    const json = async url => (await request(url, { signal, cache: "no-store" })).json();
    if (!background) {
      failedSelection = undefined;
      message.textContent = hasSnapshot ? "Загружаем «" + describe(selection) + "»…" : "Загружаем данные центра…";
      retry.hidden = true;
    }
    try {
      const [catalog, alertPage, detectionPage] = await Promise.all([
        json("catalog/equipment"),
        json(listUrl("alerts", selection.station, selection.alerts, selection.filters)),
        json(listUrl("detections", selection.station, selection.detections)),
      ]);
      const visibleIds = new Set(alertPage.items.map(item => String(item.id)));
      const missingOpen = Array.from(alerts.body.querySelectorAll("details[open]"))
        .map(row => row.dataset.alertId).filter(id => !visibleIds.has(id));
      const openSnapshots = await Promise.all(missingOpen.map(id => json("alerts/" + id)));
      if (controller.signal.aborted) return;
      stations = catalog.items;
      recordCameraStatusChanges(stations);
      showEquipment(selection.station);
      updateAlerts(alertPage.items, openSnapshots);
      alertIds = new Set(alertPage.items.map(alert => String(alert.id)));
      for (const disclosure of detections.body.querySelectorAll("details.detection-frame")) disclosure.disposeFrame?.();
      detections.body.replaceChildren(detectionTable(detectionPage.items));
      alertPages.update(alertPage);
      detectionPages.update(detectionPage);
      displayed = selection;
      hasSnapshot = true;
      fetchedAt.replaceChildren("Данные получены ", timestamp(new Date().toISOString()));
      if (failedSelection?.station === selection.station && failedSelection.alerts === selection.alerts
        && failedSelection.detections === selection.detections) failedSelection = undefined;
      if (failedSelection) showFailure();
      else {
        message.textContent = "";
        retry.hidden = true;
      }
    } catch {
      if (controller.signal.aborted) return;
      select.value = displayed.station;
      failedSelection ??= selection;
      showFailure();
    } finally {
      if (currentLoad === controller) {
        currentLoad = null;
        loadingSelection = undefined;
        const relevant = Array.from(queuedUpdates).filter(([station]) => matches(displayed, station));
        queuedUpdates.clear();
        if (relevant.length && !disposed) reconcile(null, relevant.some(([, first]) => first));
      }
    }
  }

  function recordCameraStatusChanges(nextStations) {
    const nextStatuses = new Map();
    for (const station of nextStations) {
      for (const camera of station.cameras) {
        const cameraKey = station.id + ":" + camera.node_id + ":" + camera.camera_id;
        nextStatuses.set(cameraKey, {
          stationId: String(station.id), nodeId: camera.node_id, isActive: camera.is_active,
        });
        const previous = equipmentVisibility.previousStatuses.get(cameraKey);
        if (!previous || previous.isActive === camera.is_active) continue;
        const change = camera.is_active ? "active" : "inactive";
        const stationKey = String(station.id);
        const nodeKey = stationKey + ":" + camera.node_id;
        if (equipmentVisibility.collapsedStations.has(stationKey)) {
          addStatusChange(equipmentVisibility.stationChanges, stationKey, change);
        } else if (camera.node_id != null && equipmentVisibility.collapsedNodes.has(nodeKey)) {
          addStatusChange(equipmentVisibility.nodeChanges, nodeKey, change);
        }
      }
    }
    equipmentVisibility.previousStatuses = nextStatuses;
  }

  function recordCameraStatusEvent(event) {
    if (!Number.isInteger(event.node_id) || !Number.isInteger(event.camera_id)
      || typeof event.is_active !== "boolean") return;
    const stationKey = String(event.substation_id);
    const cameraKey = stationKey + ":" + event.node_id + ":" + event.camera_id;
    const current = equipmentVisibility.previousStatuses.get(cameraKey);
    const previousIsActive = event.previous_is_active ?? current?.isActive;
    const nodeId = event.node_id;
    if (typeof previousIsActive === "boolean" && previousIsActive !== event.is_active) {
      const nodeKey = stationKey + ":" + nodeId;
      const change = event.is_active ? "active" : "inactive";
      if (equipmentVisibility.collapsedStations.has(stationKey)) {
        addStatusChange(equipmentVisibility.stationChanges, stationKey, change);
      } else if (nodeId != null && equipmentVisibility.collapsedNodes.has(nodeKey)) {
        addStatusChange(equipmentVisibility.nodeChanges, nodeKey, change);
      }
    }
    equipmentVisibility.previousStatuses.set(cameraKey, {
      stationId: stationKey, nodeId, isActive: event.is_active,
    });
  }

  function addStatusChange(collection, key, status) {
    const counts = collection.get(key) ?? { inactive: 0, active: 0 };
    counts[status] += 1;
    collection.set(key, counts);
  }

  // Finish the current snapshot before fetching another one during an event burst.
  function matches(selection, stationId) {
    return selection && (!selection.station || stationId == null || selection.station === String(stationId));
  }

  function reconcile(stationId, firstAlertPage = false) {
    if (disposed) return;
    if (!matches(displayed, stationId) && !matches(loadingSelection, stationId)) return;
    if (currentLoad) {
      queuedUpdates.set(stationId, firstAlertPage || queuedUpdates.get(stationId));
      return;
    }
    load(firstAlertPage ? { ...displayed, alerts: 1 } : displayed, true);
  }

  load(displayed);
  return {
    view,
    attachStream(startStream) {
      stopStream?.();
      connection.textContent = "Подключение…";
      stopStream = startStream({
        onReady() {
          connection.textContent = "Связь установлена";
          connection.dataset.state = "online";
          reconcile(null, true);
        },
        onReconnect() {
          connection.textContent = "Переподключение…";
          connection.dataset.state = "offline";
        },
        onAlert(id, stationId) {
          if (!alertIds.has(String(id))) reconcile(stationId, true);
        },
        onUpdate(stationId, event) {
          if (event?.camera_id != null) recordCameraStatusEvent(event);
          reconcile(stationId);
        },
      });
    },
    dispose() {
      disposed = true;
      for (const card of alerts.body.querySelectorAll("details.alert-card")) card.disposeFrame?.();
      for (const disclosure of detections.body.querySelectorAll("details.detection-frame")) disclosure.disposeFrame?.();
      lifetime.abort();
      currentLoad?.abort();
      stopStream?.();
    },
  };
}

let active;
export const dispatcher = {
  title: "Панель диспетчера",
  render(operator) {
    this.dispose();
    active = dashboard(operator);
    return active.view;
  },
  attachStream(startStream) { active?.attachStream(startStream); },
  dispose() { active?.dispose(); active = undefined; },
};
