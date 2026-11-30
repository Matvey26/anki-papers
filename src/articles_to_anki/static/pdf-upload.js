const uploadForm = document.querySelector("#pdf-upload");
const pdfFile = uploadForm.elements.file;
const submitPdf = uploadForm.querySelector("button[type=submit]");
const uploadStatus = document.querySelector("#upload-status");
const uploadProgress = document.querySelector("#upload-progress");
const maxBytes = Number(uploadForm.dataset.maxBytes);

function finishUpload() {
  pdfFile.disabled = false;
  submitPdf.disabled = false;
  uploadProgress.hidden = true;
}

function reportError(message) {
  finishUpload();
  uploadStatus.classList.add("is-error");
  uploadStatus.textContent = message;
}

pdfFile.addEventListener("invalid", () => reportError("Выберите PDF для загрузки."));
pdfFile.addEventListener("change", () => {
  uploadStatus.classList.remove("is-error");
  uploadStatus.textContent = "";
});

uploadForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (submitPdf.disabled) return;
  const file = pdfFile.files[0];
  if (!file || !/\.pdf$/i.test(file.name)) {
    reportError("Выберите файл с расширением .pdf.");
    return;
  }
  if (file.size > maxBytes) {
    reportError(`Файл больше ${maxBytes / 1048576} МБ.`);
    return;
  }

  const data = new FormData(uploadForm);
  const request = new XMLHttpRequest();
  request.open("POST", uploadForm.action);
  request.setRequestHeader("Accept", "application/json");
  request.responseType = "json";
  pdfFile.disabled = true;
  submitPdf.disabled = true;
  uploadStatus.classList.remove("is-error");
  uploadStatus.textContent = `Загружаем ${file.name}…`;
  uploadProgress.hidden = false;
  uploadProgress.value = 0;
  request.upload.onprogress = ({ lengthComputable, loaded, total }) => {
    if (lengthComputable && total > 0) {
      uploadProgress.value = Math.floor(100 * loaded / total);
      uploadStatus.textContent = `Загружаем ${file.name} · ${uploadProgress.value}%`;
    } else {
      uploadProgress.removeAttribute("value");
    }
  };
  request.upload.onload = () => {
    uploadProgress.removeAttribute("value");
    uploadStatus.textContent = "Файл передан. Сервер подготавливает статью…";
  };
  request.onerror = () => reportError("Соединение прервалось. Проверьте библиотеку перед повторной загрузкой.");
  request.onabort = () => reportError("Загрузка прервана.");
  request.onload = () => {
    if (request.status === 201 && request.response?.redirect_url) {
      finishUpload();
      pdfFile.value = "";
      uploadStatus.textContent = "Статья загружена.";
      window.location.replace(request.response.redirect_url);
    } else if (request.response?.error) {
      reportError(request.response.error);
    } else if (request.status === 413) {
      reportError("Сервер отклонил файл из-за размера.");
    } else if (request.responseURL && ["/login", "/claim"].includes(new URL(request.responseURL).pathname)) {
      reportError("Сеанс завершён. Войдите снова и повторите загрузку.");
    } else {
      reportError(`Сервер не подтвердил загрузку (HTTP ${request.status}). Проверьте библиотеку перед повторной отправкой.`);
    }
  };
  request.send(data);
});
