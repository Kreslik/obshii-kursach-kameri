import { request } from "../api/http.js";
import { alertFeed } from "../components/alertFeed.js";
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

function listUrl(resource, station, page) {
  const search = new URLSearchParams({ page, per_page: 10 });
  if (station) search.set("substation_id", station);
  return resource + "?" + search;
}

function updateAlerts(container, items) {
  const openIds = new Set(Array.from(container.querySelectorAll("details[open]"), row => row.dataset.alertId));
  const focusedId = container.contains(document.activeElement)
    ? document.activeElement.closest("details")?.dataset.alertId : null;
  const feed = alertFeed(items);
  let restoreFocus;
  for (const row of feed.querySelectorAll("details")) {
    row.open = openIds.has(row.dataset.alertId);
    if (row.dataset.alertId === focusedId) restoreFocus = row.querySelector("summary");
  }
  container.replaceChildren(feed);
  restoreFocus?.focus({ preventScroll: true });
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
  let displayed = { station: "", alerts: 1, detections: 1 };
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

  function showEquipment(stationId) {
    const key = JSON.stringify(stations.map(({id, name}) => [id, name]));
    if (catalogKey !== key) {
      select.replaceChildren(new Option("Все подстанции", ""),
        ...stations.map(station => new Option(station.name, station.id)));
      catalogKey = key;
    }
    select.value = stationId;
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
      displayed = { station: id, alerts: 1, detections: 1 };
      showEquipment(id);
      equipmentNotice.textContent = "Подстанция «" + result.name + "» создана. Создайте на ней узел и используйте его node_id в сообщениях Kafka.";
      // The previous rows and timestamp describe a different filter.
      hasSnapshot = false;
      alertIds.clear();
      fetchedAt.replaceChildren();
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
    const target = { station: select.value, alerts: 1, detections: 1 };
    select.value = displayed.station;
    load(target);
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
        json(listUrl("alerts", selection.station, selection.alerts)),
        json(listUrl("detections", selection.station, selection.detections)),
      ]);
      if (controller.signal.aborted) return;
      stations = catalog.items;
      recordCameraStatusChanges(stations);
      showEquipment(selection.station);
      updateAlerts(alerts.body, alertPage.items);
      alertIds = new Set(alertPage.items.map(alert => String(alert.id)));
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
