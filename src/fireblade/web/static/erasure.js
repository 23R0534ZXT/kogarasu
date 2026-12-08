"use strict";

async function followErasure(endpoint, body, paint) {
  async function request(path, options) {
    const response = await fetch(path, options);
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || response.statusText);
    return payload;
  }
  const {job} = await request(endpoint, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  });
  for (;;) {
    const snapshot = await request(endpoint + "/" + job);
    paint(snapshot);
    if (snapshot.status === "done") return snapshot.result;
    if (snapshot.status === "failed") throw new Error(snapshot.error || "Erasure failed.");
    await new Promise(resolve => setTimeout(resolve, 350));
  }
}

let activeDriverErasure = null;

document.addEventListener("submit", async event => {
  const form = event.target.closest("form.erase-form");
  if (!form || event.defaultPrevented) return;
  event.preventDefault();
  const body = Object.fromEntries(new FormData(form));
  const result = document.getElementById("driver-erasure");
  const bar = result.querySelector("progress");
  const detail = result.querySelector("output");
  const button = form.querySelector("button");
  if (activeDriverErasure || button.disabled) return;
  const transaction = {};
  activeDriverErasure = transaction;
  const preventDismissal = event => {
    if (activeDriverErasure === transaction) event.preventDefault();
  };
  result.addEventListener("cancel", preventDismissal);
  button.disabled = true;
  result.showModal();
  bar.value = 0;
  detail.textContent = "Preparing erasure";
  const close = result.querySelector("button");
  close.disabled = true;
  try {
    const identifier = form.action.split("/").pop();
    const record = await followErasure("/api/cases/" + identifier + "/destruction/jobs", body, snapshot => {
      const percent = snapshot.progress.percent;
      bar.value = percent;
      detail.textContent = percent + "% · " + snapshot.message;
    });
    const status = record.status === "partial" ? "Erasure incomplete" : "Case erased";
    detail.textContent = status + " · " + record.deleted_files + "/" + record.files
      + " files removed · " + record.certificate
      + (record.certificate_word_error ? " · " + record.certificate_word_error : "");
    close.onclick = () => location.reload();
  } catch (error) {
    detail.textContent = error.message;
    close.onclick = () => result.close();
    button.disabled = false;
  } finally {
    result.removeEventListener("cancel", preventDismissal);
    if (activeDriverErasure === transaction) activeDriverErasure = null;
    close.disabled = false;
  }
});
