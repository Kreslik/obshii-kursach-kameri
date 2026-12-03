import { request } from "../api/http.js";
import { element } from "./monitoring.js";

function attachFrame(disclosure, resource, alt) {
  const region = element("div", "alert-frame");
  const title = element("strong", "", "Снимок детекции");
  const status = element("p", "monitor-secondary", "Загружаем снимок…");
  status.setAttribute("role", "status");
  const image = element("img", "alert-frame-image");
  image.alt = alt;
  image.hidden = true;
  const retry = element("button", "monitor-button", "Повторить загрузку снимка");
  retry.type = "button";
  retry.hidden = true;
  region.append(title, status, image, retry);
  let controller, url, sequence = 0;
  function clear() {
    sequence++;
    controller?.abort();
    controller = undefined;
    image.hidden = true;
    image.removeAttribute("src");
    if (url) URL.revokeObjectURL(url);
    url = undefined;
  }
  async function load() {
    clear();
    const version = sequence;
    controller = new AbortController();
    retry.hidden = true;
    status.textContent = "Загружаем снимок…";
    try {
      const response = await request(resource, {
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]), cache: "no-store",
      });
      if (version !== sequence || !disclosure.open || !disclosure.isConnected) return;
      if (response.status === 204) {
        status.textContent = "Ошибка передачи снимка от узла к центру.";
        return;
      }
      const blob = await response.blob();
      if (version !== sequence || !disclosure.open || !disclosure.isConnected) return;
      url = URL.createObjectURL(blob);
      image.onload = () => {
        if (version !== sequence || !disclosure.open || !disclosure.isConnected) return;
        image.hidden = false;
        status.textContent = "";
      };
      image.onerror = () => {
        if (version !== sequence || !disclosure.open || !disclosure.isConnected) return;
        clear();
        status.textContent = "Снимок недоступен.";
        retry.hidden = false;
      };
      image.src = url;
    } catch (error) {
      if (version !== sequence || !disclosure.open || !disclosure.isConnected) return;
      status.textContent = "Снимок недоступен. Попробуйте загрузить его ещё раз.";
      retry.hidden = false;
    }
  }
  retry.addEventListener("click", load);
  disclosure.addEventListener("toggle", () => {
    if (disclosure.open) load();
    else clear();
  });
  disclosure.disposeFrame = clear;
  return region;
}

// Every disclosure owns its request and image; no state is shared between rows.
export function attachAlertFrame(card, alert) {
  return attachFrame(card, "alerts/" + alert.id + "/frame", "Кадр детекции для тревоги №" + alert.id);
}

export function attachDetectionFrame(disclosure, detection) {
  return attachFrame(disclosure, "detections/" + encodeURIComponent(detection.id) + "/frame",
    "Кадр детекции " + detection.id);
}
