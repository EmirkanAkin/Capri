/* Canlı çeviri penceresi */
"use strict";
let speakOn = false;
function setSpeak(on) {
  speakOn = !!on;
  $("#speak").classList.toggle("on", speakOn);
  if (!speakOn) CapriSpeech.stop();
}
const PAUSE = '<path d="M8 5v14M16 5v14"/>', PLAY = '<path d="M7 5v14l11-7z"/>';

function fit() {
  requestAnimationFrame(() => api() && api().ocr_resize("pin", Math.ceil($("#card").scrollHeight)));
}

window.OCRPIN = {
  update(d) {
    if (d.lang) CapriSpeech.setLang(d.lang);
    if (d.speak !== undefined) setSpeak(d.speak);
    if (d.items) {                                  /* izlenen her alanın son çevirisi alt alta */
      const texts = d.notice ? [...d.items, d.notice] : d.items.length ? d.items : [I18N.t("Alan izleniyor…")];
      $("#tr").replaceChildren(...texts.map((text) => Object.assign(document.createElement("p"), { textContent: text || "…" })));
    }
    if (speakOn && d.say) CapriSpeech.speak(d.say);
    if (d.meta !== undefined) $("#meta").textContent = d.meta;
    if (d.state) {
      const map = { live: ["Canlı", "pill ok live"], paused: ["Duraklatıldı", "pill warn"], busy: ["Çevriliyor", "pill ok live"], error: ["Hata", "pill warn"] };
      const [text, cls] = map[d.state] || map.live;
      $("#state").textContent = text;
      $("#state").className = cls;
      $("#toggleIcon").innerHTML = d.state === "paused" ? PLAY : PAUSE;
    }
    fit();
  },
};
$("#toggle").addEventListener("click", () => api().ocr_pin_toggle());
$("#close").addEventListener("click", () => { CapriSpeech.stop(); api().ocr_pin_stop(); });
$("#speak").addEventListener("click", () => {
  const next = !speakOn;
  if (next && !CapriSpeech.available()) { $("#meta").textContent = I18N.t(CapriSpeech.missingHint()); fit(); return; }
  setSpeak(next);
  if (next) CapriSpeech.speak($("#tr").innerText, true);
  if (api()) api().update_settings({ ocr_speak: next });
});
