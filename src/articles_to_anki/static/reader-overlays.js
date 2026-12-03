import { popover, popoverWord, popoverTranslation, popoverDictionary, popoverActionError, selectionPopover, viewerBack, pageStates, highlights, state as readerState } from "./reader-state.js";
import { scheduleQualityRefresh } from "./reader-pdf.js";
import { renderQuickTranslation } from "./reader-dictionary.js";
import { saveHighlight } from "./reader-highlights.js";

let openRectIndex = 0;

export function visualBounds() {
  const viewport = window.visualViewport;
  const left = viewport?.offsetLeft || 0;
  const top = viewport?.offsetTop || 0;
  return {
    left,
    top,
    width: viewport?.width || window.innerWidth,
    height: viewport?.height || window.innerHeight,
  };
}

export function readerZoom() {
  const visualZoom = window.visualViewport?.scale || 1;
  const outerToInner = window.outerWidth && window.innerWidth
    ? window.outerWidth / window.innerWidth
    : 1;
  const desktopZoom = outerToInner > 1.25 ? outerToInner : 1;
  return Math.max(1, visualZoom, desktopZoom);
}

export function updateOverlayScale(element) {
  element.style.setProperty("--reader-control-scale", String(1 / readerZoom()));
}

export function updateReaderControlScales() {
  for (const element of [viewerBack, selectionPopover, popover]) {
    if (element) updateOverlayScale(element);
  }
}

export function positionOverlay(element, anchor, centered = false) {
  if (!anchor || element.hidden) return;
  const bounds = visualBounds();
  const gap = 10 / readerZoom();
  updateOverlayScale(element);
  element.style.maxWidth = `${Math.max(0, bounds.width - gap * 2)}px`;
  element.style.maxHeight = `${Math.max(0, bounds.height - gap * 2)}px`;
  const width = element.offsetWidth;
  const height = element.offsetHeight;
  const preferredLeft = centered
    ? anchor.left + anchor.width / 2 - width / 2
    : anchor.left;
  const left = Math.min(
    bounds.left + bounds.width - width - gap,
    Math.max(bounds.left + gap, preferredLeft),
  );
  const above = anchor.top - height - 8;
  const below = anchor.bottom + 8;
  const top = above >= bounds.top + gap
    ? above
    : Math.min(bounds.top + bounds.height - height - gap, Math.max(bounds.top + gap, below));
  element.style.left = `${left}px`;
  element.style.top = `${top}px`;
}

export function showTranslation(event, highlight, rectIndex) {
  event.stopPropagation();
  if (highlight.status === "failed" && highlight.source !== "pdf_import") {
    void saveHighlight(highlight);
  }
  readerState.openHighlightId = highlight.id;
  openRectIndex = rectIndex;
  popoverWord.textContent = highlight.target;
  popoverDictionary.textContent = "Ищем быстрый перевод…";
  popoverActionError.textContent = "";
  popover.hidden = false;
  renderHighlightContext(highlight);
  void refreshHighlightDictionary();
}

export function renderHighlightContext(highlight) {
  let text = "Готовим перевод…";
  if (highlight.status === "ready") {
    text = highlight.replacement || highlight.translations.join(" · ") || "Перевод недоступен.";
  } else if (highlight.status === "failed") {
    text = highlight.error || "Перевод недоступен.";
  }
  if (popoverTranslation.textContent !== text) popoverTranslation.textContent = text;
  positionOpenHighlight();
}

export async function refreshHighlightDictionary() {
  const highlight = highlights.get(readerState.openHighlightId);
  if (!highlight || popover.hidden) return;
  await renderQuickTranslation(popoverDictionary, highlight.target);
  positionOpenHighlight();
}

export function hideTranslation(event) {
  if (event?.target?.closest?.(".word-highlight, .highlight-popover")) return;
  popover.hidden = true;
  readerState.openHighlightId = null;
}

function positionOpenHighlight() {
  const highlight = highlights.get(readerState.openHighlightId);
  if (popover.hidden || !highlight) return;
  const page = pageStates.get(highlight.page);
  const rects = page?.shell.querySelectorAll(`[data-highlight-id="${CSS.escape(highlight.id)}"]`);
  const anchor = rects?.[openRectIndex] || rects?.[0];
  if (anchor) positionOverlay(popover, anchor.getBoundingClientRect());
}

export function refreshZoomDependentUi() {
  updateReaderControlScales();
  scheduleQualityRefresh();
  if (!selectionPopover.hidden) positionOverlay(selectionPopover, readerState.selectionAnchor, true);
  positionOpenHighlight();
}

