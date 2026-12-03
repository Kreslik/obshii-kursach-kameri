import { recordTable } from "./recordTable.js";
import { element, emptyState, timestamp } from "./monitoring.js";
import { attachDetectionFrame } from "./alertFrame.js";

export function detectionTable(detections) {
  if (!detections.length) return emptyState("Детекций нет.");
  const table = recordTable(["Время обнаружения", "Подстанция", "Узел", "Камера", "Результат обработки", "Снимок"]);
  table.setAttribute("aria-labelledby", "detections-heading");
  const region = element("div", "monitor-table-scroll");
  region.tabIndex = 0;
  region.setAttribute("role", "region");
  region.setAttribute("aria-labelledby", "detections-heading");
  for (const item of detections) {
    const row = table.tBodies[0].insertRow();
    row.insertCell().append(timestamp(item.detected_at));
    row.insertCell().textContent = item.substation_name;
    row.insertCell().textContent = "№" + item.node_id;
    row.insertCell().textContent = "№" + item.camera_id + " · " + item.camera_name;
    const result = row.insertCell();
    if (item.alert_id != null) {
      result.textContent = "Тревога №" + item.alert_id;
      result.className = "detection-alert";
    } else if (item.matched_request_id != null) {
      result.textContent = "Заявка №" + item.matched_request_id;
    } else {
      result.textContent = "Без тревоги";
    }
    const photo = row.insertCell();
    if (item.alert_id != null) {
      photo.textContent = "В карточке тревоги";
      photo.className = "monitor-secondary";
    } else if (!item.has_frame) {
      photo.textContent = "Снимок не указан";
      photo.className = "monitor-secondary";
    } else {
      const disclosure = element("details", "detection-frame");
      disclosure.append(element("summary", "detection-frame-summary", "Открыть снимок"),
        attachDetectionFrame(disclosure, item));
      photo.append(disclosure);
    }
  }
  region.append(table);
  return region;
}
