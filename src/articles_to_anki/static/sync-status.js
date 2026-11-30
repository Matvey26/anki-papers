const liveSyncStatus = document.querySelector("[data-sync-auto-refresh]");

if (liveSyncStatus) {
  window.setTimeout(function refreshWhenIdle() {
    const file = document.querySelector("#pdf-file");
    const selectingFile = file && (file.files.length || file === document.activeElement || !document.hasFocus());
    if (document.visibilityState !== "visible" || selectingFile || document.querySelector("dialog[open]")) {
      window.setTimeout(refreshWhenIdle, 4000);
      return;
    }
    window.location.reload();
  }, 4000);
}

const disconnectForm = document.querySelector("[data-confirm-disconnect]");
disconnectForm?.addEventListener("submit", (event) => {
  if (!window.confirm("Отключить AnkiWeb? Карточки в AnkiWeb останутся, но реквизиты и локальное зеркало будут удалены.")) {
    event.preventDefault();
  }
});
