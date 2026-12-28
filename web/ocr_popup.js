/* Tek seferlik çevirinin sonuç penceresi */
"use strict";
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
let lastText = "";
let metaText = "";

function fit() {
  requestAnimationFrame(() => api() && api().ocr_resize("popup", Math.ceil($("#card").scrollHeight)));
}

window.OCRPOP = {
  show(d) {
    $("#engine").textContent = d.engine || "—";
    $("#orig").textContent = d.original || "";
    $("#orig").style.display = d.original ? "block" : "none";
    if (d.state === "loading") $("#content").innerHTML = `<div class="skeleton"><i></i><i></i></div>`;
    else if (d.state === "empty") $("#content").innerHTML = `<div class="err">Bu alanda okunabilir metin bulunamadı.</div>`;
    else if (d.state === "error") $("#content").innerHTML = `<div class="err">${esc(d.error)}</div>`;
    else $("#content").innerHTML = `<div class="tr selectable">${esc(d.translation)}</div>`;
    lastText = d.state === "ok" ? (d.translation || "") : "";
    metaText = d.meta || "";
    $("#meta").textContent = metaText;
    $("#advice").hidden = !d.advice;
    $("#getReader").textContent = I18N.t(`PP-OCR'ı indir (≈${d.advice} MB)`);
    $("#getReader").disabled = false;
    $("#copy").disabled = !lastText;
    $("#speak").disabled = !lastText;
    if (d.lang) CapriSpeech.setLang(d.lang);
    if (d.speak && lastText) CapriSpeech.speak(lastText, true);
    fit();
  },
};
$("#close").addEventListener("click", () => { CapriSpeech.stop(); api().ocr_hide("popup"); });
$("#speak").addEventListener("click", () => {
  if (!CapriSpeech.speak(lastText, true)) { $("#meta").textContent = I18N.t(CapriSpeech.missingHint()); fit(); }
});
$("#getReader").addEventListener("click", async () => {
  const button = $("#getReader"), label = button.textContent;
  button.disabled = true;
  button.textContent = I18N.t("PP-OCR indiriliyor…");
  if (await api().install_ocr_reader(true) === false) {      /* başka bir işlem sürüyor */
    button.disabled = false;
    button.textContent = label;
  }
});
$("#pin").addEventListener("click", () => api().ocr_pin_last());
$("#copy").addEventListener("click", () => navigator.clipboard.writeText(lastText).then(() => {
  $("#copy").lastChild.textContent = "Kopyalandı";
  setTimeout(() => { $("#copy").lastChild.textContent = "Kopyala"; }, 1200);
}));
addEventListener("keydown", (e) => { if (e.key === "Escape") { CapriSpeech.stop(); api().ocr_hide("popup"); } });
