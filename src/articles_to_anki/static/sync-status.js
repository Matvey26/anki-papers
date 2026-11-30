const liveSyncStatus = document.querySelector("[data-sync-auto-refresh]");

if (liveSyncStatus) {
  window.setTimeout(function refreshWhenIdle() {
    const file = document.querySelector("#pdf-file");
    if (document.visibilityState !== "visible" || (file && (file.files.length || file === document.activeElement || !document.hasFocus()))) {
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
