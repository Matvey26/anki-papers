const results = new Map();

export function dictionaryLookup(endpoint, word) {
  if (results.has(word)) return results.get(word);
  const url = new URL(endpoint, window.location.origin);
  url.searchParams.set("word", word);
  const request = fetch(url).then(async (response) => {
    if (!response.ok) throw new Error("Быстрый перевод недоступен.");
    const result = await response.json();
    return result.groups || [];
  }).catch((error) => {
    if (results.get(word) === request) results.delete(word);
    throw error;
  });
  if (results.size >= 512) results.delete(results.keys().next().value);
  results.set(word, request);
  return request;
}

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

export function renderDictionary(container, groups, emptyText) {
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
  if (!groups.length) container.textContent = emptyText;
}
