// The stores stay stable. Package formats have separate keys so older readers
// can keep using their own edition during a rolling update.
export const FORMAT = 1;
export const DICTIONARY_PROTOCOL = `reader-dictionary-${FORMAT}`;
const PAGE_SIZE = 64;
let connection;

function database() {
  if (!connection) {
    connection = new Promise((resolve, reject) => {
      const request = indexedDB.open("anki-papers-dictionary", 1);
      request.onupgradeneeded = () => {
        request.result.createObjectStore("settings");
        request.result.createObjectStore("entries");
      };
      request.onerror = () => reject(request.error);
      request.onsuccess = () => {
        const db = request.result;
        db.onversionchange = () => { db.close(); connection = undefined; };
        db.onclose = () => { connection = undefined; };
        resolve(db);
      };
    }).catch(error => { connection = undefined; throw error; });
  }
  return connection;
}

function result(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function write(stores, change, {requireEnabled = false} = {}) {
  const db = await database();
  const transaction = db.transaction(stores, "readwrite");
  return new Promise((resolve, reject) => {
    transaction.oncomplete = resolve;
    transaction.onabort = () => reject(transaction.error || new Error("Запись словаря прервана."));
    function apply() {
      try {
        change(transaction);
      } catch (error) {
        transaction.abort();
        reject(error);
      }
    }
    if (requireEnabled) {
      const preference = transaction.objectStore("settings").get("enabled");
      preference.onsuccess = () => { if (preference.result) apply(); };
    } else {
      apply();
    }
  });
}

export async function dictionaryState() {
  const db = await database();
  const settings = db.transaction("settings").objectStore("settings");
  const [enabled, revision] = await Promise.all([
    result(settings.get("enabled")), result(settings.get(FORMAT)),
  ]);
  return {enabled: Boolean(enabled), revision: revision || null};
}

export function enableDictionary() {
  return write("settings", transaction => {
    transaction.objectStore("settings").put(true, "enabled");
  });
}

export function removeDictionary() {
  return write(["settings", "entries"], transaction => {
    transaction.objectStore("settings").clear();
    transaction.objectStore("entries").clear();
  });
}

export async function installDictionary(bundle, revision) {
  const {words, articles} = bundle;
  if (bundle.format !== FORMAT || !Array.isArray(articles) || !articles.length || !words) {
    throw new Error("Формат пакета словаря не поддерживается.");
  }
  // Store small pages so reopening a PDF never needs to parse the entire dictionary.
  const buckets = new Map();
  for (const [word, id] of Object.entries(words)) {
    if (!Number.isInteger(id) || id < 0 || id >= articles.length) {
      throw new Error("Ошибочный индекс словаря.");
    }
    const prefix = word.slice(0, 2);
    if (!buckets.has(prefix)) buckets.set(prefix, Object.create(null));
    buckets.get(prefix)[word] = id;
  }
  await write(["settings", "entries"], transaction => {
    const entries = transaction.objectStore("entries");
    entries.delete(IDBKeyRange.bound([FORMAT], [FORMAT + 1], false, true));
    for (const [prefix, bucket] of buckets) entries.put(bucket, [FORMAT, "words", prefix]);
    for (let start = 0; start < articles.length; start += PAGE_SIZE) {
      entries.put(articles.slice(start, start + PAGE_SIZE), [FORMAT, "articles", start / PAGE_SIZE]);
    }
    const settings = transaction.objectStore("settings");
    settings.put(bundle.credits || {}, [FORMAT, "credits"]);
    settings.put(bundle.folds || {}, [FORMAT, "folds"]);
    settings.put(revision, FORMAT);
  }, {requireEnabled: true});
}

export async function dictionaryLookup(word) {
  const db = await database();
  const transaction = db.transaction(["settings", "entries"]);
  const entries = transaction.objectStore("entries");
  const settings = transaction.objectStore("settings");
  let key = word.toLowerCase();
  if (/[^\x00-\x7f]/.test(key)) {
    const folds = await result(settings.get([FORMAT, "folds"]));
    key = Array.from(key, letter => folds?.[letter] ?? letter).join("");
  }
  const [revision, bucket] = await Promise.all([
    result(settings.get(FORMAT)),
    result(entries.get([FORMAT, "words", key.slice(0, 2)])),
  ]);
  if (!revision) return null;
  if (!bucket || !Object.hasOwn(bucket, key)) return [];
  const id = bucket[key];
  const page = await result(entries.get([FORMAT, "articles", Math.floor(id / PAGE_SIZE)]));
  return page[id % PAGE_SIZE];
}
