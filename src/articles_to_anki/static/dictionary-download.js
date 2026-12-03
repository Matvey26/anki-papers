import { FORMAT } from "./dictionary-store.js";

export class DictionaryPackageError extends Error {}

export async function currentRelease(baseUrl) {
  const response = await fetch(new URL("manifest.json", baseUrl), {cache: "no-store"});
  if (!response.ok || response.redirected) throw new DictionaryPackageError("Пакет словаря недоступен.");
  const manifest = await response.json();
  if (manifest.format !== FORMAT || !/^[0-9a-f]{64}$/.test(manifest.revision)
      || !Number.isSafeInteger(manifest.bytes) || manifest.bytes <= 0) {
    throw new DictionaryPackageError("Версия словаря несовместима с этой читалкой.");
  }
  return manifest;
}

export async function downloadDictionary(baseUrl, release, onProgress, onInstall) {
  const url = new URL(release.revision + ".gz", baseUrl);
  const response = await fetch(url, {cache: "no-store"});
  if (!response.ok || response.redirected || !response.body) throw new DictionaryPackageError("Загрузка словаря прервана.");
  const bytes = new Uint8Array(release.bytes);
  const reader = response.body.getReader();
  let offset = 0;
  let lastPercent = -1;
  for (;;) {
    const {value, done} = await reader.read();
    if (done) break;
    if (offset + value.length > bytes.length) {
      await reader.cancel();
      throw new DictionaryPackageError("Размер пакета не совпал. Повторите загрузку.");
    }
    bytes.set(value, offset);
    offset += value.length;
    const percent = Math.floor(offset / bytes.length * 100);
    if (percent !== lastPercent) {
      await onProgress(percent);
      lastPercent = percent;
    }
  }
  if (offset !== bytes.length) throw new DictionaryPackageError("Пакет скачан не полностью.");
  await onInstall();
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  const hex = Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("");
  if (hex !== release.revision) throw new DictionaryPackageError("Контрольная сумма словаря не совпала.");
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).json();
}
