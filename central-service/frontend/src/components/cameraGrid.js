import { element, emptyState, statusBadge, timestamp } from "./monitoring.js";

function equipmentRow(label, name, status) {
  const row = element("li", "equipment-row");
  const title = element("div", "equipment-name");
  title.append(element("small", "monitor-secondary", label), element("span", "", name));
  row.append(title, statusBadge(status));
  return row;
}

function renameButton(row, target, onRename) {
  if (!onRename) return;
  const edit = element("button", "equipment-edit", "Переименовать");
  edit.type = "button";
  edit.dataset.resource = target.resource;
  edit.setAttribute("aria-label", "Переименовать · " + target.label);
  edit.addEventListener("click", () => onRename(target));
  row.querySelector(".equipment-name").append(edit);
}

function appendChangeBadges(summary, counts) {
  if (!counts) return;
  if (counts.inactive) {
    const badge = element("span", "camera-change camera-change-inactive", "Неактивно +" + counts.inactive);
    badge.setAttribute("aria-label", "Камер стало неактивно: " + counts.inactive);
    summary.append(badge);
  }
  if (counts.active) {
    const badge = element("span", "camera-change camera-change-active", "Активно +" + counts.active);
    badge.setAttribute("aria-label", "Камер стало активно: " + counts.active);
    summary.append(badge);
  }
}

export function cameraGrid(stations, onRename, onCreateNode, canViewSetup = false, visibility) {
  const grid = element("div", "equipment-groups");
  if (!stations.length) grid.append(emptyState("Подстанций нет."));
  for (const station of stations) {
    const group = element("div", "equipment-group");
    const title = element("div", "equipment-station");
    title.append(element("h3", "", station.name), element("small", "monitor-secondary", "Подстанция №" + station.id));
    if (onCreateNode) {
      const create = element("button", "monitor-button node-create", "+ Узел");
      create.type = "button";
      create.setAttribute("aria-label", "Создать узел · " + station.name + " · Подстанция №" + station.id);
      create.addEventListener("click", () => onCreateNode(station));
      title.append(create);
    }
    group.append(title);
    const list = element("ul", "station-equipment-list");
    const renderCamera = camera => {
      const row = equipmentRow(
        "Камера " + camera.camera_id + " · узел " + camera.node_id,
        camera.name,
        camera.is_active ? "camera_active" : "camera_inactive",
      );
      if (canViewSetup) {
        row.querySelector(".equipment-name").append(
          element("small", "heartbeat monitor-secondary",
            "node_id = " + camera.node_id + " · camera_id = " + camera.camera_id),
        );
      }
      renameButton(row, {
        name: camera.name, label: station.name + " · узел " + camera.node_id + " · камера " + camera.camera_id,
        resource: "catalog/nodes/" + camera.node_id + "/cameras/" + camera.camera_id,
        stationId: station.id, nodeId: camera.node_id, cameraId: camera.camera_id,
      }, onRename);
      return row;
    };
    for (const node of station.nodes) {
      const row = equipmentRow(
        canViewSetup ? "Узел " + node.id : "Узел", node.name, "node_" + node.status,
      );
      const heartbeat = element("small", "heartbeat monitor-secondary");
      if (node.last_heartbeat_at) heartbeat.append("Последний heartbeat · ", timestamp(node.last_heartbeat_at));
      else heartbeat.textContent = "Heartbeat ещё не поступал";
      row.append(heartbeat);
      if (canViewSetup) {
        const setup = element("small", "node-setup");
        setup.append(element("span", "", "node_id = " + node.id));
        const copy = element("button", "node-copy", "Скопировать");
        copy.type = "button";
        copy.addEventListener("click", async () => {
          await navigator.clipboard.writeText("node_id = " + node.id);
          copy.textContent = "Скопировано";
          setTimeout(() => { copy.textContent = "Скопировать"; }, 1800);
        });
        setup.append(copy);
        row.append(setup);
      }
      renameButton(row, {
        name: node.name, label: station.name + " · Узел " + node.id,
        resource: "catalog/nodes/" + node.id,
        stationId: station.id, nodeId: node.id,
      }, onRename);
      const cameras = station.cameras.filter(camera => camera.node_id === node.id);
      if (cameras.length) {
        const nodeKey = station.id + ":" + node.id;
        const nodeOnline = node.status === "online";
        if (!nodeOnline) visibility?.collapsedNodes.add(nodeKey);

        if (nodeOnline) {
          const cameraDisclosure = element("details", "node-camera-disclosure");
          cameraDisclosure.open = !visibility?.collapsedNodes.has(nodeKey);
          const cameraSummary = element("summary", "camera-disclosure-summary", "Камеры · " + cameras.length);
          appendChangeBadges(cameraSummary, visibility?.nodeChanges.get(nodeKey));
          cameraDisclosure.append(cameraSummary);
          const cameraList = element("ul", "node-cameras");
          for (const camera of cameras) cameraList.append(renderCamera(camera));
          cameraDisclosure.append(cameraList);
          cameraDisclosure.addEventListener("toggle", () => {
            if (cameraDisclosure.open) {
              visibility?.collapsedNodes.delete(nodeKey);
              visibility?.nodeChanges.delete(nodeKey);
              cameraSummary.querySelectorAll(".camera-change").forEach(badge => badge.remove());
            } else {
              visibility?.collapsedNodes.add(nodeKey);
            }
          });
          row.append(cameraDisclosure);
        } else {
          const lockedFolder = element("div", "node-camera-disclosure node-camera-disclosure-locked");
          const lockedLabel = element("span", "camera-disclosure-summary camera-disclosure-summary-disabled",
            "Камеры · " + cameras.length + " · узел offline");
          appendChangeBadges(lockedLabel, visibility?.nodeChanges.get(nodeKey));
          lockedFolder.append(lockedLabel);
          row.append(lockedFolder);
        }
      }
      list.append(row);
    }
    const equipmentDisclosure = element("details", "station-equipment-disclosure");
    const stationKey = String(station.id);
    equipmentDisclosure.open = !visibility?.collapsedStations.has(stationKey);
    const equipmentSummary = element("summary", "camera-disclosure-summary",
      "Оборудование · " + station.cameras.length + " камер");
    appendChangeBadges(equipmentSummary, visibility?.stationChanges.get(stationKey));
    equipmentDisclosure.append(equipmentSummary,
      list.childElementCount ? list : emptyState("Оборудование пока не зарегистрировано"));
    equipmentDisclosure.addEventListener("toggle", () => {
      if (equipmentDisclosure.open) {
        visibility?.collapsedStations.delete(stationKey);
        visibility?.stationChanges.delete(stationKey);
        equipmentSummary.querySelectorAll(".camera-change").forEach(badge => badge.remove());
      } else {
        visibility?.collapsedStations.add(stationKey);
      }
    });
    group.append(equipmentDisclosure);
    grid.append(group);
  }
  return grid;
}
