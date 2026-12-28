/* Ekran çevirisi pencerelerinin ortak parçası: köprü ve arayüz dili */
"use strict";
const $ = (s) => document.querySelector(s);
const api = () => window.pywebview && window.pywebview.api;

// Arayüz dili: ana pencereyle aynı sözlük (dil değişince Python tarafı yeniden gönderir)
const loadUiLanguage = () => api() && api().ui_dictionary && api().ui_dictionary()
  .then((r) => r && window.I18N && I18N.set(r.language, r.dict)).catch(() => {});
if (api()) loadUiLanguage(); else addEventListener("pywebviewready", loadUiLanguage);
