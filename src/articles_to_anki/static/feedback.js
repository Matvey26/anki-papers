const dialog = document.querySelector("#feedback-dialog");
const launcher = document.querySelector("#feedback-open");
const form = document.querySelector("#feedback-form");
const fields = form.querySelector(".feedback-fields");
const picker = form.querySelector("#feedback-files");
const previews = form.querySelector("#feedback-previews");
const error = form.querySelector(".feedback-error");
const submit = form.querySelector(".feedback-submit");
const toast = document.querySelector("#feedback-sent");
const files = [];
const maxFiles = Number(form.dataset.maxFiles);
const maxBytes = Number(form.dataset.maxBytes);
const acceptedTypes = picker.accept.split(",");
let submissionId;
let toastTimer;

function draftChanged() {
  submissionId = null;
  error.textContent = "";
}

function updatePreviews() {
  previews.replaceChildren();
  for (const item of files) {
    const row = document.createElement("li");
    const image = document.createElement("img");
    image.src = item.url;
    image.alt = "";
    const name = document.createElement("span");
    name.textContent = item.file.name;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "feedback-remove";
    remove.textContent = "×";
    remove.setAttribute("aria-label", "Убрать " + item.file.name);
    remove.addEventListener("click", () => {
      files.splice(files.indexOf(item), 1);
      URL.revokeObjectURL(item.url);
      draftChanged();
      updatePreviews();
      picker.focus();
    });
    row.append(image, name, remove);
    previews.append(row);
  }
}

function addFiles(incoming) {
  if (fields.disabled || !incoming.length) return;
  if (files.length + incoming.length > maxFiles) {
    error.textContent = "Можно приложить до " + maxFiles + " скриншотов.";
    return;
  }
  for (const file of incoming) {
    if (!acceptedTypes.includes(file.type) && (file.type || !/\.(png|jpe?g|webp)$/i.test(file.name))) {
      error.textContent = "Выберите изображение PNG, JPEG или WebP.";
      return;
    }
    if (file.size > maxBytes) {
      error.textContent = "Один скриншот должен быть не больше " + (maxBytes / 1048576) + " МБ.";
      return;
    }
  }
  for (const file of incoming) files.push({file, url: URL.createObjectURL(file)});
  draftChanged();
  updatePreviews();
}

launcher.addEventListener("click", () => {
  toast.textContent = "";
  dialog.showModal();
  if (window.matchMedia("(pointer: fine)").matches) form.elements.message.focus();
});
form.querySelector(".feedback-close").addEventListener("click", () => dialog.close());
form.elements.message.addEventListener("input", draftChanged);
form.elements.kind.forEach(radio => radio.addEventListener("change", () => {
  draftChanged();
  form.elements.message.placeholder = radio.value === "idea" ? "Что хотелось бы изменить?" : "Что произошло?";
}));
picker.addEventListener("change", () => {
  addFiles(Array.from(picker.files));
  picker.value = "";
});
dialog.addEventListener("paste", event => {
  const images = Array.from(event.clipboardData?.files || []);
  if (images.length) {
    event.preventDefault();
    addFiles(images);
  }
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (fields.disabled) return;
  if (!form.elements.message.value.trim() && !files.length) {
    error.textContent = "Добавьте описание или скриншот.";
    form.elements.message.focus();
    return;
  }
  submissionId ||= crypto.randomUUID();
  const data = new FormData(form);
  data.set("id", submissionId);
  for (const {file} of files) data.append("screenshots", file);
  error.textContent = "";
  fields.disabled = true;
  submit.textContent = "Отправляем…";
  try {
    const response = await fetch(form.action, {
      method: "POST",
      headers: {"X-CSRF-Token": form.elements.csrf_token.value},
      body: data,
    });
    const result = await response.json().catch(() => null);
    if (!response.ok || result?.id !== submissionId) {
      if (response.status === 409) submissionId = null;
      error.textContent = result?.error || "Не удалось отправить сообщение. Попробуйте ещё раз.";
      return;
    }
    form.reset();
    form.elements.message.placeholder = "Что произошло?";
    for (const item of files) URL.revokeObjectURL(item.url);
    files.length = 0;
    updatePreviews();
    draftChanged();
    dialog.close();
    toast.textContent = "Сообщение отправлено";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.textContent = ""; }, 6000);
  } catch {
    error.textContent = "Соединение прервалось. Попробуйте отправить ещё раз.";
  } finally {
    fields.disabled = false;
    submit.textContent = "Отправить";
  }
});
