import { dictionaryLookup } from "./dictionary-store.js";

const pendingLookups = new WeakMap();

export async function renderQuickTranslation(container, word) {
  const lookup = dictionaryLookup(word);
  pendingLookups.set(container, lookup);
  try {
    const groups = await lookup;
    if (pendingLookups.get(container) !== lookup) return;
    if (groups === null) {
      container.textContent = "Для быстрого перевода нужен словарь на этом устройстве.";
    } else {
      renderDictionary(container, groups);
    }
  } catch {
    if (pendingLookups.get(container) === lookup) container.textContent = "Быстрый перевод недоступен.";
  }
}

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function renderDictionary(container, groups) {
  container.replaceChildren();
  for (const group of groups) {
    const section = document.createElement("section");
    if (group.part_of_speech) section.append(element("strong", group.part_of_speech));
    const rows = document.createElement("ol");
    for (const sense of group.senses || [group]) {
      const row = document.createElement("li");
      for (const translation of sense.translations) {
        row.append(element("span", translation));
      }
      if (sense.gloss) row.append(element("small", sense.gloss));
      rows.append(row);
    }
    section.append(rows);
    container.append(section);
  }
  if (!groups.length) container.textContent = "Быстрый перевод не найден.";
}
