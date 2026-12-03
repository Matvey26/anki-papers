import { DICTIONARY_PROTOCOL, dictionaryState } from "./dictionary-store.js";

const meta = document.querySelector('meta[name="reader-dictionary"]');
const workerUrl = new URL(meta.dataset.worker, location.href).href;
const controls = document.querySelectorAll("[data-dictionary-control]");
let activeRevision;
let registration;

function render(state) {
  const busy = ["checking", "download", "installing"].includes(state.phase);
  const installed = Boolean(state.phase === "unavailable" ? activeRevision : state.revision);
  const failed = state.phase === "error";
  const unavailable = state.phase === "unavailable";
  for (const control of controls) {
    const place = control.dataset.dictionaryControl;
    const showOnHome = state.phase === "download" || state.phase === "installing" || failed;
    control.hidden = (place === "home" && !showOnHome) || (place === "reader" && installed);
    const install = control.querySelector("[data-dictionary-install]");
    const remove = control.querySelector("[data-dictionary-remove]");
    const progress = control.querySelector("[data-dictionary-progress]");
    const status = control.querySelector("[data-dictionary-status]");
    install.dataset.label ||= install.textContent;
    install.hidden = busy || unavailable || (installed && !failed);
    install.disabled = busy || !registration?.active;
    install.textContent = failed ? "Повторить загрузку" : install.dataset.label;
    if (remove) {
      remove.hidden = busy || !state.enabled;
      remove.disabled = !registration?.active;
      remove.textContent = installed ? "Удалить с устройства" : "Отменить загрузку";
    }
    progress.hidden = !busy;
    if (busy) {
      const bar = progress.querySelector("progress");
      let label = installed ? "Обновляем словарь" : "Скачиваем словарь";
      if (state.phase === "download") {
        bar.value = state.percent;
        label += ` · ${state.percent}%`;
      } else {
        bar.removeAttribute("value");
        label = state.phase === "checking" ? "Проверяем версию…" : "Устанавливаем словарь…";
        if (installed && state.phase === "installing") label = "Устанавливаем обновление…";
      }
      bar.setAttribute("aria-label", label);
      progress.querySelector("span").textContent = label;
    }
    let message = state.message || "";
    if (failed && installed) message += " Предыдущая версия доступна.";
    if (!message && place === "settings" && installed && !busy) message = "Словарь установлен.";
    status.textContent = message;
  }
  if (state.phase !== "unavailable" && activeRevision !== state.revision) {
    activeRevision = state.revision;
    window.dispatchEvent(new Event("dictionarychange"));
  }
}

function command(action) {
  registration?.active?.postMessage({protocol: DICTIONARY_PROTOCOL, action, expected: meta.content});
}

async function connect() {
  const state = await dictionaryState();
  render({...state, phase: "idle"});
  if (!navigator.serviceWorker) throw new Error();
  navigator.serviceWorker.addEventListener("message", event => {
    if (event.source?.scriptURL === workerUrl && event.data?.protocol === DICTIONARY_PROTOCOL) {
      render(event.data.state);
    }
  });
  // The registration is scoped to the package directory. Send directly to its
  // active worker so a download can continue when the initiating page closes.
  registration = await navigator.serviceWorker.register(workerUrl, {
    type: "module", updateViaCache: "none",
  });
  const worker = registration.active || registration.installing || registration.waiting;
  if (!worker) throw new Error();
  if (worker.state !== "activated") {
    await new Promise((resolve, reject) => {
      function changed() {
        if (worker.state === "activated") resolve();
        else if (worker.state === "redundant") reject(new Error());
        else return;
        worker.removeEventListener("statechange", changed);
      }
      worker.addEventListener("statechange", changed);
      changed();
    });
  }
  for (const control of controls) {
    control.querySelector("[data-dictionary-install]").addEventListener("click", () => command("install"));
    control.querySelector("[data-dictionary-remove]")?.addEventListener("click", () => command("remove"));
  }
  window.addEventListener("pageshow", event => { if (event.persisted) command("inspect"); });
  command("inspect");
}

connect().catch(() => render({
  revision: activeRevision, phase: "unavailable",
  message: "Браузер не разрешил установить локальный словарь.",
}));
