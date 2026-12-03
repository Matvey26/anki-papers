// Served at /dictionary/v1/worker.js. This worker only installs dictionaries;
// PDF navigation, authentication and card requests follow their ordinary routes.
import {
  DICTIONARY_PROTOCOL, dictionaryState, enableDictionary, installDictionary, removeDictionary,
} from "../../static/dictionary-store.js";
import { currentRelease, DictionaryPackageError, downloadDictionary } from "../../static/dictionary-download.js";

let transfer = null;
let queue = Promise.resolve();

function send(client, state) {
  client.postMessage({protocol: DICTIONARY_PROTOCOL, state});
}

async function broadcast(state) {
  const tabs = await self.clients.matchAll({type: "window", includeUncontrolled: true});
  for (const tab of tabs) send(tab, state);
}

async function progress(state) {
  transfer = state;
  await broadcast(state);
}

async function update(action, expected) {
  let state = await dictionaryState();
  if (action === "remove") {
    await removeDictionary();
    await broadcast({phase: "idle", enabled: false, revision: null});
    return;
  }
  if (action === "install" && !state.enabled) {
    await enableDictionary();
    state.enabled = true;
  }
  if (!state.enabled || (action === "inspect" && (!expected || expected === state.revision))) {
    return;
  }
  try {
    await progress({...state, phase: "checking"});
    // An old tab may request an update. Use the currently published revision.
    const release = await currentRelease(self.registration.scope);
    if (release.revision !== state.revision) {
      const bundle = await downloadDictionary(self.registration.scope, release,
        percent => progress({...state, phase: "download", percent}),
        () => progress({...state, phase: "installing"}),
      );
      await installDictionary(bundle, release.revision);
    }
    state = await dictionaryState();
    await broadcast({...state, phase: "idle"});
  } catch (error) {
    let message = "Не удалось установить словарь. Повторите загрузку.";
    if (error instanceof DictionaryPackageError) message = error.message;
    if (error.name === "QuotaExceededError") message = "Для словаря не хватает места на устройстве.";
    await broadcast({...state, phase: "error", message});
  } finally {
    transfer = null;
  }
}

async function handle(event) {
  const {action, expected} = event.data;
  if (action === "inspect") {
    if (transfer) { send(event.source, transfer); return; }
    const state = await dictionaryState();
    send(event.source, transfer || {...state, phase: "idle"});
    if (transfer || !state.enabled || !expected || state.revision === expected) return;
  }
  // Serialize an explicit removal with a download, including across worker upgrades.
  const write = () => update(action, expected);
  const job = queue.then(() => navigator.locks
    ? navigator.locks.request("anki-papers-dictionary-write", write)
    : write());
  queue = job.catch(() => {});
  await job;
}

self.addEventListener("message", event => {
  if (event.data?.protocol !== DICTIONARY_PROTOCOL || !["inspect", "install", "remove"].includes(event.data.action)) return;
  event.waitUntil(handle(event).catch(() => {
    send(event.source, {phase: "unavailable", message: "Хранилище словаря недоступно в этом браузере."});
  }));
});
