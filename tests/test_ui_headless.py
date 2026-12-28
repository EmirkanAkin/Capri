"""
Arayüz regresyon testi: web/index.html headless Edge'de, gerçek köprünün (CapriBridge) yanıtlarıyla açılır.
Bütün sayfalar gezilir; JavaScript hatası olmamalı, sağlayıcılar iki grupta olmalı ve arayüz İngilizce seçildiğinde
ekranda çevrilmemiş (Türkçe harfli) metin kalmamalı. Edge yoksa atlanır. Pencere açılmaz, genel girdi gönderilmez.
"""
import json
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

from cdp_client import CDP
from i18n_en import EN
from test_app import make_bridge

ROOT = Path(__file__).resolve().parent.parent
EDGE = next((p for p in (Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                         Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")) if p.exists()), None)
pytestmark = pytest.mark.skipif(EDGE is None, reason="Microsoft Edge bulunamadı")

STUB = r"""
(() => {
  const REC = __REC__;
  window.__errs = [];
  window.addEventListener("error", (e) => __errs.push(String(e.message)));
  window.addEventListener("unhandledrejection", (e) => __errs.push(String(e.reason)));
  const api = new Proxy({}, { get: (_, name) => async (...args) =>
    (name in REC ? JSON.parse(JSON.stringify(REC[name])) : null) });
  window.pywebview = { api };
})();
"""

LEAKS = r"""
(() => {
  const SKIP = "textarea, input, code, pre, .cell-src, .cell-tr, .selectable, #logBox, #txOutput, [data-no-i18n], script, style, .demo";
  const out = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = walker.nextNode())) {
    const el = n.parentElement;
    if (!el || el.closest(SKIP)) continue;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const t = n.textContent.replace(/\s+/g, " ").trim();
    if (/[çğıöşüÇĞİÖŞÜ]/.test(t)) out.add(t);
  }
  return [...out];
})()
"""

PAGES = ["studio", "library", "editor", "backups", "glossary", "json", "providers", "models", "translator", "ocr", "guide"]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def ui(tmp_path, monkeypatch):
    import secrets_store
    monkeypatch.setattr(secrets_store, "PREFIX", "CapriTest/")      # kullanıcının gerçek anahtarları okunmaz
    bridge = make_bridge(tmp_path, monkeypatch)
    rec = {"get_state": bridge.get_state(), "model_status": bridge.model_status(), "ocr_status": bridge.ocr_status(),
           "glossary_load": bridge.glossary_load("general"), "list_backups": [], "editor_sources": [],
           "ocr_windows": {"windows": [{"hwnd": 5, "title": "Demo Game", "width": 1920, "height": 1080}], "selected": 5}}
    port = _free_port()
    profile = tmp_path / "edge"
    proc = subprocess.Popen([str(EDGE), "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
                             "--window-size=1440,900", "--no-first-run", "--disable-extensions", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        page = None
        for _ in range(150):
            try:
                pages = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2))
                page = next(p for p in pages if p.get("type") == "page")
                break
            except Exception:
                time.sleep(0.1)
        assert page, "Edge başlatılamadı"
        c = CDP(page["webSocketDebuggerUrl"])
        c.call("Page.enable")
        c.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        c.call("Page.addScriptToEvaluateOnNewDocument",
               {"source": STUB.replace("__REC__", json.dumps(rec, ensure_ascii=False, default=str))})
        c.call("Page.navigate", {"url": (ROOT / "web" / "index.html").as_uri()})
        for _ in range(150):
            if c.js("typeof S !== 'undefined' && !!S.state && !!S.ui"):
                break
            time.sleep(0.1)
        c.js("typeof stopDemo === 'function' && stopDemo()")
        yield c
    finally:
        try:
            c.call("Browser.close")
        except Exception:
            pass
        try:
            proc.wait(10)
        except Exception:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)


def _visit_all(c) -> None:
    for page in PAGES:
        c.js(f"document.querySelector('[data-page=\"{page}\"]').click()")
        time.sleep(0.25)
        if page == "models":                                    # ayrıntılı model listesi de taransın
            c.js("document.querySelector('[data-action=\"llm-all\"]') && document.querySelector('[data-action=\"llm-all\"]').click()")
            time.sleep(0.25)
        if page == "providers":
            for prov in c.js("[...document.querySelectorAll('[data-prov]')].map(e => e.dataset.prov)"):
                c.js(f"document.querySelector('[data-prov=\"{prov}\"]').click()")


def test_every_page_renders_without_javascript_errors(ui):
    _visit_all(ui)
    assert ui.js("__errs") == []
    ui.js("document.querySelector('[data-page=\"providers\"]').click()")
    assert ui.js("[...document.querySelectorAll('.prov-group')].map(e => e.textContent)") == ["Bulut", "Bilgisayarında"]
    engines = ui.js("[...document.querySelectorAll('#modelSelect option')].map(e => e.value)")
    assert sorted(engines) == sorted(ui.js("S.state.full_models")), "çeviri ekranındaki listede bütün motorlar olmalı"
    ui.js("S.modelNotes = {openai: 'gpt-4o şu tarihte kapanıyor'}; S.provSel = 'openai'; renderProviders()")
    assert ui.js("document.querySelector('#modelNote').textContent") == "gpt-4o şu tarihte kapanıyor"
    assert ui.js("document.querySelector('[data-field=\"openai_model\"]').placeholder") == "Boş: gpt-6-luna"
    ui.js("showPage('studio')")
    assert ui.js("document.querySelector('#hero').classList.contains('empty')"), "proje yokken Stüdyo bırakma alanını gösterir"
    assert "Ren'Py" in ui.js("document.querySelector('#heroEngines').textContent")
    assert ui.js("!!document.querySelector('#heroActions [data-action=\"pick\"]')")


def test_english_interface_leaves_no_turkish_text_on_screen(ui):
    ui.js(f"I18N.set('en', {json.dumps(EN, ensure_ascii=False)})")
    for text, english in {
        "Maliyet: ücretsiz kotada 0 $, ücretli anahtarda yaklaşık 0,12 $ (fiyatlar değişebilir)":
            "Cost: $0 on the free quota, about $0.12 with a paid key (prices may change)",
        "gpt-4o şu tarihte kapanıyor: 14.01.2027. O günden sonra gpt-6-luna kullanılacak.":
            "gpt-4o shuts down on 14.01.2027. After that, gpt-6-luna will be used.",
        "deepseek-chat kapatıldı; yerine deepseek-flash kullanılıyor.": "deepseek-chat was shut down; deepseek-flash is used instead.",
    }.items():
        assert ui.js(f"I18N.t({json.dumps(text)})") == english
    leaks = {}
    for page in PAGES:
        ui.js(f"document.querySelector('[data-page=\"{page}\"]').click()")
        time.sleep(0.3)
        for y in (0, 900, 1800, 2700):
            ui.js(f"document.querySelector('#scroll').scrollTop = {y}")
            time.sleep(0.05)
            for text in ui.js(LEAKS) or []:
                leaks.setdefault(text, page)
    assert not leaks, "İngilizce arayüzde çevrilmemiş metin: " + "; ".join(f"{p}: {t[:80]}" for t, p in leaks.items())
    assert ui.js("__errs") == []


def test_ctrl_s_saves_editor_changes(ui):
    ui.js("document.querySelector('[data-page=\"editor\"]').click()")
    time.sleep(0.3)
    ui.js("""window.__calls = []; call = async (name, ...args) => { __calls.push([name, ...args]); return {ok: true, msg: "ok"}; };
             S.editor = {model: "gemini", dirty: {"Hello": "Merhaba"}, items: [], offset: 0};
             document.querySelector('#editorBody').insertAdjacentHTML('beforeend', '<button id="edSave">Kaydet</button>');""")
    ui.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 's', ctrlKey: true, bubbles: true}))")
    time.sleep(0.3)
    assert ["editor_save", "gemini", {"Hello": "Merhaba"}] in ui.js("__calls")
    ui.js("__calls.length = 0; S.editor.dirty = {}")
    ui.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 's', ctrlKey: true, bubbles: true}))")
    time.sleep(0.2)
    assert not [c for c in ui.js("__calls") if c[0] == "editor_save"], "değişiklik yoksa kaydetmez"


def test_mascot_blinks_and_talks_only_with_its_own_frames(ui):
    """Söz balonu açılınca ağzı açık kareyle konuşur, sonra asıl pozuna döner; karesi olmayan poz hiç değişmez."""
    ui.js("""S.state.mascot_frames = ['selam_talk', 'selam_blink']; S.mascotLoaded = null;
             window.__srcs = []; startTour('intro');
             const img = document.querySelector('#tourMascot .m-img');
             new MutationObserver(() => __srcs.push(img.getAttribute('src'))).observe(img, {attributes: true});
             playMascotFx(document.querySelector('#tourMascot'));""")
    time.sleep(1.4)
    srcs = ui.js("__srcs")
    assert "mascot/selam_talk.webp" in srcs and srcs[-1] == "mascot/selam.webp", srcs
    assert ui.js("document.querySelector('#tourMascot').dataset.pose") == "selam"
    ui.js("__srcs.length = 0; S.state.mascot_frames = ['selam_talk']; mascotTalk(document.querySelector('#tourMascot'))")
    ui.js("const m = document.querySelector('#tourMascot'); setMascotPose(m, 'bak', false); mascotTalk(m)")
    time.sleep(0.6)
    assert set(ui.js("__srcs")) <= {"mascot/selam_talk.webp", "mascot/selam.webp", "mascot/bak.webp"}
    assert ui.js("document.querySelector('#tourMascot .m-img').getAttribute('src')") == "mascot/bak.webp"
    ui.js("__srcs.length = 0; S.state.mascot_frames = ['bak_blink']; window.__rnd = Math.random; Math.random = () => 0;"
          "mascotBlinkLoop(); Math.random = __rnd")
    time.sleep(2.8)
    srcs = ui.js("__srcs")
    assert "mascot/bak_blink.webp" in srcs and srcs[-1] == "mascot/bak.webp", srcs
    ui.js("endTour()")
    assert ui.js("__errs") == []


def test_editor_rows_render_with_tags_and_review_marks(ui):
    """Editör satırları çizilir: oyun etiketleri vurgulanır, incelenecek satırın nedeni görünür, araç çubuğu tek satırdır."""
    ui.js("""S.editor = {model: "gemini", query: "", onlyReview: false, total: 2, dirty: {}, compare: null,
               sources: [{model: "gemini", label: "Google Gemini", count: 2, review: 1}],
               items: [{src: "{player} joined.", tr: "{player} katıldı."},
                       {src: "Quit?", tr: "Quit?", flag: true, why: ["İngilizce kalmış"]}]};
             showPage("editor"); S.tour != null && endTour(); renderEditor();""")
    time.sleep(0.2)
    assert ui.js("document.querySelectorAll('#editorBody .trow:not(.head)').length") == 2
    assert ui.js("document.querySelector('#editorBody .cell-src .tag').textContent") == "{player}"
    assert "İngilizce kalmış" in ui.js("document.querySelector('#editorBody .cell-why').textContent")
    assert ui.js("[...document.querySelectorAll('.ed-bar [data-edtab]')].map(b => b.dataset.edtab)") == ["all", "review", "incons", "dirty"]
    assert ui.js("!!document.querySelector('#page-editor .page-head [data-ed=\"apply\"]')"), "Oyuna uygula başlıkta"
    ui.js("document.querySelector('#editorBody textarea').value = 'X'; document.querySelector('#editorBody textarea').dispatchEvent(new Event('input', {bubbles: true}))")
    assert ui.js("document.querySelector('#edSave').disabled") is False, "değişiklik olunca Kaydet etkin"
    assert ui.js("__errs") == []


def test_editor_consistency_tab_and_find_replace(ui):
    """Tutarsız sekmesi grupları gösterir ve seçilen çeviriyi gönderir; bul-değiştir önce önizler, sonra uygular."""
    ui.js("""window.__calls = [];
             call = async (name, ...args) => { __calls.push([name, ...args]);
               if (name === "editor_replace") return args[5] ? {ok: true, msg: "ok", count: 1} : {ok: true, count: 1, samples: [{src: "A", old: "Siz", new: "Sen"}]};
               if (name === "editor_unify") return {ok: true, msg: "ok"};
               return null; };
             S.editor = {model: "gemini", query: "", onlyReview: false, onlyDirty: false, total: 3, dirty: {}, compare: null,
               sources: [{model: "gemini", label: "Google Gemini", count: 3, review: 0}], items: [{src: "Save", tr: "Kaydet"}],
               incons: [{key: "save", best: "Kaydet", items: [{src: "Save", tr: "Kaydet"}, {src: "Save.", tr: "Kurtar."}]}]};
             showPage("editor"); S.tour != null && endTour(); renderEditor();""")
    time.sleep(0.2)
    assert "1" in ui.js("document.querySelector('[data-edtab=\"incons\"]').textContent")
    ui.js("document.querySelector('[data-edtab=\"incons\"]').click()")
    time.sleep(0.1)
    assert ui.js("document.querySelectorAll('.inc-group .inc-row').length") == 2
    ui.js("document.querySelector('[data-inc-best=\"0\"]').value = 'Kaydet'; document.querySelector('[data-unify=\"0\"]').click()")
    time.sleep(0.2)
    assert ["editor_unify", "gemini", ["Save", "Save."], "Kaydet"] in ui.js("__calls")
    ui.js("S.editor.onlyIncons = false; renderEditor(); document.querySelector('#edFindBtn').click()")
    ui.js("""const f = document.querySelector('#edFind'); f.value = 'Siz'; f.dispatchEvent(new Event('input', {bubbles: true}));
             const r = document.querySelector('#edRepl'); r.value = 'Sen'; r.dispatchEvent(new Event('input', {bubbles: true}));""")
    assert ui.js("document.querySelector('#edFindApply').disabled") is True, "önizlemeden uygulanmaz"
    ui.js("document.querySelector('#edFindPreview').click()")
    time.sleep(0.2)
    assert ui.js("document.querySelectorAll('.find-item').length") == 1
    ui.js("document.querySelector('#edFindApply').click()")
    time.sleep(0.2)
    assert ["editor_replace", "gemini", "Siz", "Sen", False, False, True] in ui.js("__calls")
    assert ui.js("__errs") == []


def test_compare_box_shows_the_similar_line_with_its_source(ui):
    html = ui.js("""compareBox({results: [{ok: true, model: "Benzer satır", text: "Sağa!", hint: "Go <b>right</b>!", latency: 0}]})""")
    assert "Sağa!" in html and "<small" in html and "Kullan" in html and "<b>right" not in html


def test_inconsistent_tab_shows_glossary_groups_and_undo(ui):
    """Tutarsız sekmesi: sözlük terimi grupları (Sözlükle düzelt) ve aynı cümle grupları; kaydedilen son değişiklik
    için Geri al düğmesi. İngilizce arayüzde Türkçe metin kalmaz."""
    ui.js("""S.editor = {model: "gemini", query: "", onlyReview: false, onlyIncons: true, total: 2, dirty: {}, compare: null,
               undo: "Bul ve değiştir", items: [],
               sources: [{model: "gemini", label: "Google Gemini", count: 2, review: 1}],
               incons: [{kind: "term", key: "Elena", target: "Elena", count: 3,
                         items: [{src: "Talk to Elena now.", tr: "Şimdi onunla konuş."}, {src: "Ask Elena.", tr: "Ona sor."}]},
                        {key: "save", best: "Kaydet", items: [{src: "Save", tr: "Kaydet"}, {src: "save", tr: "kurtar"}]}]};
             showPage("editor"); S.tour != null && endTour(); renderEditor();""")
    time.sleep(0.2)
    assert ui.js("document.querySelectorAll('#editorBody .inc-group').length") == 2
    assert ui.js("!!document.querySelector('[data-term-fix=\"0\"]') && !!document.querySelector('[data-unify=\"1\"]')")
    assert "1 satır daha" in ui.js("document.querySelector('#editorBody .inc-group').textContent")
    assert ui.js("document.querySelector('#edUndo').title") == "Geri al: Bul ve değiştir"
    ui.js("""window.__calls = []; call = async (name, ...args) => { __calls.push([name, ...args]); return {ok: true, msg: "ok"}; };
             loadEditor = () => {}; document.querySelector('[data-term-fix="0"]').click();""")
    time.sleep(0.2)
    assert ["editor_fix_review", "gemini", ["Talk to Elena now.", "Ask Elena."]] in ui.js("__calls")
    ui.js("document.querySelector('#edUndo').click()")
    time.sleep(0.2)
    assert ["editor_undo", "gemini"] in ui.js("__calls")
    ui.js(f"I18N.set('en', {json.dumps(EN, ensure_ascii=False)}); renderEditor();")
    time.sleep(0.3)
    assert ui.js(LEAKS) == [], ui.js(LEAKS)
    assert ui.js("document.querySelector('#edUndo').title") == "Undo: Find and replace"
    assert ui.js("document.querySelector('.ed-bar').getBoundingClientRect().height") < 60, "araç çubuğu tek satır"
    import os
    if os.environ.get("CAPRI_UI_SHOT"):
        import base64
        Path(os.environ["CAPRI_UI_SHOT"]).write_bytes(base64.b64decode(ui.call("Page.captureScreenshot", {"format": "png"})["data"]))
    assert ui.js("__errs") == []


def test_short_line_engine_row_follows_the_hybrid_switch(ui):
    ui.js("""window.__calls = []; call = async (name, ...args) => { __calls.push([name, ...args]); return S.settings; };
             S.settings.hybrid = false; showPage("studio"); S.tour != null && endTour(); syncSettingsUi();
             document.querySelector('#advPanel').classList.remove('hidden');""")
    time.sleep(0.2)
    assert ui.js("document.querySelector('#hybridEngineRow').getBoundingClientRect().height") == 0
    ui.js("const t = document.querySelector('#hybridToggle'); t.checked = true; t.dispatchEvent(new Event('change', {bubbles: true}))")
    time.sleep(0.2)
    assert ui.js("document.querySelector('#hybridEngineRow').getBoundingClientRect().height") > 0
    ui.js("const s = document.querySelector('#hybridEngine'); s.value = 'local'; s.dispatchEvent(new Event('change', {bubbles: true}))")
    time.sleep(0.2)
    assert ["update_settings", {"hybrid_engine": "local"}] in ui.js("__calls")
    import os
    if os.environ.get("CAPRI_UI_SHOT"):
        import base64
        ui.js("document.querySelector('#hybridEngineRow').scrollIntoView({block: 'center'})")
        time.sleep(0.2)
        Path(os.environ["CAPRI_UI_SHOT"]).write_bytes(base64.b64decode(ui.call("Page.captureScreenshot", {"format": "png"})["data"]))
    assert ui.js("__errs") == []


def test_script_picker_sends_only_the_chosen_files(ui):
    ui.js("""window.__calls = [];
             call = async (name, ...args) => { __calls.push([name, ...args]);
               return name === "translatable_files" ? [{name: "chapter1", size: 52000}, {name: "story/chapter2", size: 2400000},
                                                  {name: "screens", size: 900}] : true; };
             S.tour != null && endTour(); openScriptPicker();""")
    time.sleep(0.3)
    assert ui.js("document.querySelectorAll('.pick-list input').length") == 3
    assert ui.js("document.querySelector('[data-pick-go]').disabled"), "seçim yokken düğme kapalı"
    assert ui.js("document.querySelector('.pick-size').textContent") == "51 KB"
    ui.js("const b = document.querySelectorAll('.pick-list input'); b[0].click(); b[1].click();")
    time.sleep(0.1)
    assert ui.js("document.querySelector('.pick-count').textContent") == "2 / 3 dosya"
    ui.js(f"I18N.set('en', {json.dumps(EN, ensure_ascii=False)})")
    time.sleep(0.3)
    assert ui.js(LEAKS) == [], ui.js(LEAKS)
    import os
    if os.environ.get("CAPRI_UI_SHOT"):
        import base64
        Path(os.environ["CAPRI_UI_SHOT"]).write_bytes(base64.b64decode(ui.call("Page.captureScreenshot", {"format": "png"})["data"]))
    ui.js("document.querySelector('[data-pick-go]').click()")
    time.sleep(0.3)
    assert ["translate", 0, ["chapter1", "story/chapter2"], False] in ui.js("__calls")
    assert not ui.js("document.querySelector('.pick-modal')")
    assert ui.js("__errs") == []


def test_subtitle_area_is_adjusted_on_the_window_preview(ui):
    ui.js("""window.__calls = [];
             const cv = document.createElement("canvas"); cv.width = 1280; cv.height = 720;
             const g = cv.getContext("2d"); g.fillStyle = "#345"; g.fillRect(0, 0, 1280, 720);
             g.fillStyle = "#fff"; g.font = "32px Segoe UI"; g.fillText("Where did everyone go?", 200, 620);
             window.__shot = cv.toDataURL("image/jpeg");
             call = async (name, ...args) => { __calls.push([name, ...args]);
               if (name === "ocr_area_text") return "Hello there";
               return name === "ocr_area_preview" ? { ok: true, image: __shot, areas: [args[1] ? [0.2, 0.2, 0.2, 0.2] : [0.1, 0.7, 0.5, 0.2]], ignored: [],
                 origin: args[1] ? "none" : "found", text: "Where did everyone go?" } : true; };
             showPage("ocr");""")
    time.sleep(0.2)
    ui.js("""S.tour != null && endTour(); document.documentElement.style.zoom = 1.25;       // büyük yazı boyutu
             $("#ocrAutoBtn").disabled = false; $("#ocrAutoBtn").click();""")
    time.sleep(0.5)
    assert "everyone" in ui.js("document.querySelector('.area-read b').textContent")
    box = "document.querySelector('.area-box')"
    stage = ui.js("(() => { const r = document.querySelector('.area-stage img').getBoundingClientRect(); return [r.width, r.height]; })()")

    def drag(target, dx, dy):                                    # fare olayları yalnızca headless Edge'in içinde
        x, y = ui.js(f"(() => {{ const r = {target}.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})()")
        for kind, px, py in (("mousePressed", x, y), ("mouseMoved", x + dx, y + dy), ("mouseReleased", x + dx, y + dy)):
            ui.call("Input.dispatchMouseEvent", {"type": kind, "x": px, "y": py, "button": "left", "buttons": 1, "clickCount": 1})

    def area():
        return [round(float(v.rstrip("%")) / 100, 2) for v in
                ui.js(f"['left', 'top', 'width', 'height'].map((k) => {box}.style[k])")]
    drag(box, stage[0] * 0.1, -stage[1] * 0.1)
    assert area() == [0.2, 0.6, 0.5, 0.2]
    drag(f"{box}.querySelector('[data-grip=se]')", stage[0] * 0.9, stage[1] * 0.1)
    assert area() == [0.2, 0.6, 0.8, 0.3], "pencerenin dışına taşmaz"
    ui.js(f"""{box}.dispatchEvent(new KeyboardEvent("keydown", {{ key: "ArrowUp", bubbles: true }}));
              {box}.dispatchEvent(new KeyboardEvent("keydown", {{ key: "ArrowLeft", shiftKey: true, bubbles: true }}));""")
    assert area() == [0.2, 0.59, 0.79, 0.3]
    time.sleep(0.5)
    assert ui.js("document.querySelector('.area-read b').textContent") == "Hello there"
    assert ui.js("__calls.filter((c) => c[0] === 'ocr_area_text').length") in (1, 2), "dört adımın her birinde okunmaz (yavaş makinede arada bir kez okunabilir)"
    ui.js(f"I18N.set('en', {json.dumps(EN, ensure_ascii=False)})")
    time.sleep(0.3)
    assert ui.js(LEAKS) == [], ui.js(LEAKS)
    import os
    if os.environ.get("CAPRI_UI_SHOT"):
        import base64
        Path(os.environ["CAPRI_UI_SHOT"]).write_bytes(base64.b64decode(ui.call("Page.captureScreenshot", {"format": "png"})["data"]))
    ui.js("document.querySelector('[data-area=go]').click()")
    time.sleep(0.1)
    sent = ui.js("__calls.filter((c) => c[0] === 'ocr_area_watch')")
    assert len(sent) == 1 and [round(v, 2) for v in sent[0][1]["areas"][0]] == [0.2, 0.59, 0.79, 0.3] and sent[0][1]["ignored"] == []
    assert not ui.js("!!document.querySelector('.area-modal')")

    ui.js("$('#ocrAutoBtn').click()")
    time.sleep(0.3)
    ui.js("document.querySelector('[data-area=search]').click()")
    time.sleep(0.3)
    assert area() == [0.2, 0.2, 0.2, 0.2] and "No subtitles" in ui.js("document.querySelector('.area-note').textContent")
    ui.js(f"{box}.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Escape', bubbles: true }}))")
    time.sleep(0.1)
    assert ui.js("__calls.filter((c) => c[0] === 'ocr_area_watch').at(-1)") == ["ocr_area_watch", None] and ui.js("__errs") == []


def test_several_areas_and_ignored_places_are_picked(ui):
    ui.js("""window.__calls = [];
             const cv = document.createElement("canvas"); cv.width = 1280; cv.height = 720;
             cv.getContext("2d").fillRect(0, 0, 1280, 720);
             call = async (name, ...args) => { __calls.push([name, ...args]); return name === "ocr_area_text" ? "Hello there" : null; };
             S.tour != null && endTour();
             openAreaPicker({ image: cv.toDataURL("image/jpeg"), areas: [[0.1, 0.7, 0.5, 0.2]], ignored: [], origin: "saved", text: "Hi" });""")
    boxes = lambda: ui.js("[...document.querySelectorAll('.area-box')].map((b) => [b.classList.contains('skip'), b.classList.contains('on'), b.dataset.n || ''])")
    disabled = lambda what: ui.js(f"document.querySelector('[data-area={what}]').disabled")
    assert boxes() == [[False, True, ""]] and disabled("remove"), "tek alan silinemez"
    ui.js("document.querySelector('[data-area=add-read]').click(); document.querySelector('[data-area=add-skip]').click()")
    assert boxes() == [[False, False, "1"], [False, False, "2"], [True, True, ""]] and not disabled("remove")
    time.sleep(0.4)
    assert ui.js("__calls.at(-1)[0]") == "ocr_area_text" and len(ui.js("__calls.at(-1)[2]")) == 1, "okuma yok sayılan yeri bilir"
    ui.js(f"I18N.set('en', {json.dumps(EN, ensure_ascii=False)})")
    time.sleep(0.3)
    assert ui.js(LEAKS) == [], ui.js(LEAKS)
    import os
    if os.environ.get("CAPRI_UI_SHOT"):
        import base64
        Path(os.environ["CAPRI_UI_SHOT"]).write_bytes(base64.b64decode(ui.call("Page.captureScreenshot", {"format": "png"})["data"]))
    ui.js("for (let i = 0; i < 9; i++) document.querySelector('[data-area=add-read]').click()")
    assert len(boxes()) == 5 and disabled("add-read"), "en çok dört alan"
    ui.js("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Delete', bubbles: true }))")
    assert len(boxes()) == 4 and not disabled("add-read")
    ui.js("document.querySelector('[data-area=go]').click()")
    sent = ui.js("__calls.find((c) => c[0] === 'ocr_area_watch')[1]")
    assert len(sent["areas"]) == 3 and len(sent["ignored"]) == 1 and ui.js("__errs") == []


def test_saved_games_and_reader_choice_on_the_ocr_page(ui):
    ui.js("""window.__calls = []; S.tour != null && endTour();
             call = async (name, ...args) => { __calls.push([name, ...args]); return name === "ocr_profiles" ? [
               { exe: "demo.exe", title: "Demo Quest", areas: 2, ignored: 1, place: "over", hwnd: 42 },
               { exe: "old.exe", title: "Old Demo", areas: 1, ignored: 0, place: "below", hwnd: 0 }] : null; };
             S.ocr = { available: true, languages: "tr", reader: { ready: false, active: false, mb: 47, supported: true },
               missing_pack: { level: "unreadable", language: "日本語", pp: true } };
             showPage("ocr"); renderOcr(); loadOcrProfiles();""")
    time.sleep(0.3)
    rows = "document.querySelectorAll('#ocrProfiles .list-row')"
    assert ui.js(f"{rows}.length") == 2 and "2 alan" in ui.js(f"{rows}[0].innerText") and "1 yok sayılan yer" in ui.js(f"{rows}[0].innerText")
    assert ui.js(f"[...{rows}].map((r) => !!r.querySelector('[data-action=ocr-profile-start]'))") == [True, False], "kapalı oyun izlenemez"
    ui.js("document.querySelector('[data-action=ocr-profile-start]').click(); document.querySelectorAll('[data-action=ocr-profile-forget]')[1].click()")
    ui.js("document.querySelector('[data-action=ocr-reader-install]').click()")
    for want in (["ocr_profile_start", 42], ["ocr_profile_forget", "old.exe", "Old Demo"], ["install_ocr_reader"]):
        assert want in ui.js("__calls"), want
    ui.js("S.ocr.reader = { ready: true, active: true, mb: 47, supported: true }; S.ocr.missing_pack = {}; renderOcr()")
    assert "PP-OCR" in ui.js("document.querySelector('#ocrRows').innerText")
    ui.js(f"I18N.set('en', {json.dumps(EN, ensure_ascii=False)})")
    time.sleep(0.3)
    assert ui.js(LEAKS) == [], ui.js(LEAKS)
    ui.js("document.querySelector('[data-reader=windows]').click()")
    assert ui.js("__calls.at(-1)") == ["update_settings", {"ocr_reader": "windows"}] and ui.js("__errs") == []


def _editor_with_edits(ui):
    """İki motorla çevrilmiş iki proje; etkin projenin editöründe kaydedilmemiş bir düzeltme."""
    ui.js("""window.__calls = [];
             S.projects = [{path: "C:/a", title: "A", active: true, status: "translated"}, {path: "C:/b", title: "B", status: "translated"}];
             call = async (name, ...args) => { __calls.push([name, ...args]);
               if (name === "editor_sources") return [{model: "gemini", label: "Gemini", review: 0}, {model: "ollama", label: "Ollama", review: 0}];
               if (name === "editor_load") return {total: 1, items: [{src: "Hello", tr: "Selam"}]};
               if (name === "editor_inconsistent") return [];
               if (name === "editor_save") return {ok: true, msg: "ok"};
               if (name === "open_project") return {path: args[0], title: "B", active: true, status: "translated"};
               return null; };
             S.editor = null; S.tour != null && endTour(); showPage("editor");""")
    _until(ui, "!!document.querySelector('#edModel')")
    ui.js("""{ const box = document.querySelector('#editorBody textarea'); box.value = 'Merhaba';
             box.dispatchEvent(new Event('input', {bubbles: true})); }""")
    assert ui.js("Object.keys(S.editor.dirty).length") == 1


def _until(ui, condition):
    for _ in range(40):
        if ui.js(condition):
            return
        time.sleep(0.05)
    raise AssertionError(condition)


def _change(ui, selector, value):
    ui.js(f"""{{ const s = document.querySelector('{selector}'); s.value = '{value}';
              s.dispatchEvent(new Event('change', {{bubbles: true}})); }}""")
    _until(ui, "!!document.querySelector('.modal-wrap.leave')")


def test_changing_engine_or_project_asks_before_losing_edits(ui):
    _editor_with_edits(ui)
    _change(ui, "#edModel", "ollama")
    ui.js("document.querySelector('[data-leave=\"stay\"]').click()")
    _until(ui, "document.querySelector('#edModel').value === 'gemini'")
    assert ui.js("S.editor.model") == "gemini" and ui.js("S.editor.dirty.Hello") == "Merhaba", "vazgeçince her şey yerinde"

    _change(ui, "#edModel", "ollama")
    ui.js("document.querySelector('[data-leave=\"save\"]').click()")
    _until(ui, "S.editor.model === 'ollama'")
    assert ["editor_save", "gemini", {"Hello": "Merhaba"}] in ui.js("__calls"), "eski motorun belleğine kaydedilir"
    _until(ui, "!!document.querySelector('#editorBody textarea')")

    _editor_with_edits(ui)
    _change(ui, "#edProject", "C:/b")
    assert not [c for c in ui.js("__calls") if c[0] == "open_project"], "yanıt verilmeden proje değişmez"
    ui.js("document.querySelector('.modal-wrap.leave [data-leave]').dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
    _until(ui, "document.querySelector('#edProject').value === 'C:/a'")
    _change(ui, "#edProject", "C:/b")
    ui.js("document.querySelector('[data-leave=\"drop\"]').click()")
    _until(ui, "S.editor && S.editor.path === 'C:/b'")
    assert not [c for c in ui.js("__calls") if c[0] == "editor_save"], "kaydetme denince kaydedilmez"
    assert ui.js("__errs") == []


def test_closing_the_window_asks_before_losing_edits(ui):
    _editor_with_edits(ui)
    ui.js("document.querySelector('[data-win=\"close\"]').click()")
    _until(ui, "!!document.querySelector('.modal-wrap.leave')")
    ui.js("document.querySelector('[data-win=\"close\"]').click()")
    assert ui.js("document.querySelectorAll('.modal-wrap.leave').length") == 1, "soru üst üste açılmaz"
    ui.js("document.querySelector('[data-leave=\"stay\"]').click()")
    time.sleep(0.1)
    assert not [c for c in ui.js("__calls") if c[0] == "win_close"]
    ui.js("S.editor.dirty = {}; document.querySelector('[data-win=\"close\"]').click()")
    _until(ui, "__calls.some((c) => c[0] === 'win_close')")


def test_edits_survive_a_project_switch_that_cannot_ask(ui):
    """Toplu çeviri başka oyuna geçince düzeltmeler bekletilir; projeye dönünce geri gelir."""
    _editor_with_edits(ui)
    ui.js("S.projects[0].active = false; S.projects[1].active = true; loadEditor(true)")
    _until(ui, "S.editor.path === 'C:/b'")
    assert ui.js("Object.keys(S.editor.dirty).length") == 0
    ui.js("S.projects[0].active = true; S.projects[1].active = false; loadEditor(true)")
    _until(ui, "S.editor.path === 'C:/a'")
    assert ui.js("S.editor.dirty.Hello") == "Merhaba"


def test_unwritten_files_and_missing_ocr_pack_are_shown_in_both_languages(ui):
    ui.js("""S.projects = [{path: "C:/a", title: "A", active: true, status: "paused", engine: "rpgmaker",
             unwritten: ["Map001.json", "Map002.json", "Map003.json", "Map004.json"]}]; showPage('studio'); renderHero();""")
    assert "4 dosya yazılamadı" in ui.js("document.querySelector('#hero').textContent")
    assert "Map001.json, Map002.json, Map003.json ve 1 dosya daha" in ui.js("document.querySelector('#hero').textContent")
    assert "Yeniden dene" in ui.js("document.querySelector('#heroActions .cta').textContent")
    ui.js("showPage('ocr')")
    time.sleep(0.2)                                   # sayfa açılınca durum bir kez daha sorulur
    ui.js("""S.ocr = {available: true, languages: "tr", missing_pack: {level: "unreadable", language: "日本語"}}; renderOcr()""")
    assert "日本語 dil paketi yüklü değil" in ui.js("document.querySelector('#ocrPack').textContent")
    ui.js(f"I18N.set('en', {json.dumps(EN, ensure_ascii=False)}); renderHero(); renderOcr()")
    time.sleep(0.3)
    assert ui.js(LEAKS) == []
    assert "language pack isn't installed" in ui.js("document.querySelector('#ocrPack').textContent")
    ui.js("showPage('studio')")
    time.sleep(0.3)
    hero = ui.js("document.querySelector('#hero').textContent")
    assert "4 files couldn't be written" in hero and "and 1 more files" in hero and "Retry" in hero
    ui.js("S.ocr = {available: true, languages: 'tr', missing_pack: {}}; renderOcr()")
    assert ui.js("document.querySelector('#ocrPack').classList.contains('hidden')")


EDITOR_ROWS = """window.__calls = [];
             call = async (name, ...args) => { __calls.push([name, ...args]);
               if (name === "editor_sources") return [{model: "gemini", label: "Google Gemini", count: 3, review: 0}];
               if (name === "editor_inconsistent") return [];
               if (name === "editor_counts") return {review: 2};
               if (name === "editor_approve") return {ok: true, approved: 1};
               if (name === "editor_save") return {ok: true, msg: "ok"};
               if (name === "editor_load") return {total: 3, undo: "", approved: 0,
                 kinds: args[2] ? [{id: "number", label: "Sayı farklı", count: 1}, {id: "ending", label: "Cümle sonu farklı", count: 1}] : [],
                 items: [{src: "You need 50 gold.", tr: "30 altın gerekiyor.", flag: true, why: ["Sayı farklı"], who: "Guard", before: null,
                          after: {src: "Is that all?", tr: "Hepsi bu mu?"}, approved: false},
                         {src: "Is that all?", tr: "Hepsi bu mu?", before: {src: "You need 50 gold.", tr: "30 altın gerekiyor."}, after: null, approved: false},
                         {src: "Fine.", tr: "İyi.", approved: true}]};
               return null; };
             S.projects = [{path: "C:/x", title: "Demo", active: true, status: "translated"}]; S.editor = null;
             showPage("editor"); S.tour != null && endTour();"""


def test_editor_kinds_approval_and_neighbouring_lines(ui):
    """İncelenmeli sekmesi türe göre süzülür ve yalnızca o tür düzelttirilir; onay düğmesi ve Ctrl+Enter satırı onaylar;
    üzerinde çalışılan satırın oyunda önceki / sonraki satırı altta görünür."""
    ui.call("Emulation.setFocusEmulationEnabled", {"enabled": True})      # görünmeyen pencerede odak olayları
    ui.js(EDITOR_ROWS)
    time.sleep(0.4)
    assert "2" in ui.js("document.querySelector('[data-edtab=\"review\"] span').textContent"), "sayı sonradan gelir"
    assert ui.js("document.querySelector('.cell-who').textContent") == "Guard"
    ui.js("document.querySelector('[data-edtab=\"review\"]').click()")
    time.sleep(0.3)
    assert ui.js("[...document.querySelectorAll('[data-edkind]')].map(b => b.dataset.edkind)") == ["", "number", "ending"]
    ui.js("document.querySelector('[data-edkind=\"number\"]').click()")
    time.sleep(0.3)
    assert ui.js("__calls.filter(c => c[0] === 'editor_load').at(-1)")[1:] == ["gemini", "", True, 0, 80, "number"]
    ui.js("document.querySelector('#edFix').click()")
    assert ui.js("__calls.at(-1)") == ["editor_fix_review", "gemini", None, "number"]
    ui.js("document.querySelector('#editorBody textarea').focus()")
    around = ui.js("document.querySelector('#edAround').textContent")
    assert "Is that all?" in around and "Hepsi bu mu?" in around and ui.js("!document.querySelector('#edAround').classList.contains('hidden')")
    ui.js("document.querySelector('[data-approve=\"0\"]').click()")
    time.sleep(0.2)
    assert ["editor_approve", "gemini", ["You need 50 gold."], True] in ui.js("__calls")
    assert ui.js("document.querySelector('[data-approve=\"0\"]').getAttribute('aria-pressed')") == "true"
    assert not ui.js("document.querySelector('#editorBody .trow:not(.head)').classList.contains('flag')")
    ui.js("""const t = document.querySelector('[data-edit="1"]'); t.value = 'Bu kadar mı?'; t.dispatchEvent(new Event('input', {bubbles: true}));
             t.focus(); t.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', ctrlKey: true, bubbles: true}))""")
    time.sleep(0.3)
    assert ["editor_save", "gemini", {"Is that all?": "Bu kadar mı?"}] in ui.js("__calls"), "değişen satır kaydedilerek onaylanır"
    assert ui.js("document.activeElement.dataset.edit") == "2" and not ui.js("Object.keys(S.editor.dirty).length")
    ui.js("document.querySelector('[data-approve=\"2\"]').click()")
    time.sleep(0.2)
    assert ["editor_approve", "gemini", ["Fine."], False] in ui.js("__calls")
    assert ui.js("__errs") == []


GLOSSARY_PAGE = """window.__calls = [];
             call = async (name, ...args) => { __calls.push([name, JSON.parse(JSON.stringify(args))]);
               if (name === "project_glossary_load") return {title: "Demo", engine: "rpgmaker", rows: [["Sword", "Kılıç"]], address: "sen", notes: "",
                 people: [{name: "Marcus", gender: "m", note: ""}],
                 proposals: __calls.some(c => c[0] === "project_proposals_accept") ? {done: true} :
                   {people: [{name: "Elena", target: "Elena", gender: "f", note: "resmi konuşur"}],
                    terms: [{term: "Moonlight Order", target: "Ay Işığı Tarikatı", note: "gizli örgüt"}, {term: "Old Bay", target: "Eski Koy", note: ""}]}};
               if (name === "project_glossary_save") return {ok: true, count: 1};
               if (name === "project_proposals_accept") return {ok: true, count: 2};
               return null; };
             S.projects = [{path: "C:/x", title: "Demo", active: true, status: "analyzed"}]; S.glossary.kind = "project";
             showPage("glossary"); S.tour != null && endTour();"""


def test_glossary_character_cards_and_proposals(ui):
    """Öneriler işaretlenip düzeltilerek onaylanır; karakter kartları sözlükle birlikte kaydedilir."""
    ui.js(GLOSSARY_PAGE)
    time.sleep(0.4)
    assert ui.js("document.querySelectorAll('.prop').length") == 3 and ui.js("document.querySelectorAll('.person').length") == 1
    ui.js("""document.querySelector('#gPersonAdd').click();
             const n = document.querySelector('[data-person="1"][data-f="name"]'); n.value = 'Aster'; n.dispatchEvent(new Event('input', {bubbles: true}));
             const g = document.querySelector('[data-person="1"][data-f="gender"]'); g.value = 'f'; g.dispatchEvent(new Event('input', {bubbles: true}));
             const t = document.querySelector('[data-prop="1"][data-f="target"]'); t.value = 'Ay Tarikatı'; t.dispatchEvent(new Event('input', {bubbles: true}));
             const c = document.querySelector('[data-prop="2"][data-f="on"]'); c.checked = false; c.dispatchEvent(new Event('input', {bubbles: true}));
             document.querySelector('#gPropTake').click()""")
    time.sleep(0.4)
    calls = {name: args for name, args in ui.js("__calls")}
    assert [p["name"] for p in calls["project_glossary_save"][4]] == ["Marcus", "Aster"], "formdaki değişiklik kaybolmaz"
    people, terms = calls["project_proposals_accept"]
    assert [(p["name"], p["gender"]) for p in people] == [("Elena", "f")]
    assert [(t["term"], t["target"]) for t in terms] == [("Moonlight Order", "Ay Tarikatı")]
    assert ui.js("document.querySelector('#glossaryProposals').classList.contains('hidden')")
    assert ui.js("__errs") == []


HALF_PRICE = r"""
(job) => {
  const now = Date.now() / 1000;
  S.projects = [{ active: true, path: "C:/demo", title: "Demo Game", engine: "renpy", engine_label: "Ren'Py", status: job.cache ? "paused" : "analyzed",
                  half_price: job.cache ? { ...job, at: now - 300 } : {} }];
  S.analysis = { path: "C:/demo", stats: { unique: 4200, words: 30000 }, estimate: { pending: 4200, cached: 0, lines: 4200, text: "yaklaşık 9 dk",
                 model: "Google Gemini", cost: { text: "yaklaşık 0,42 $", usd: 0.42, half_usd: 0.21 } } };
  showPage("studio"); renderHero(); renderAnalysis();
  return { text: document.querySelector("#hero").textContent.replace(/\s+/g, " "),
           offer: !!document.querySelector('[data-action="translate-half"]'),
           actions: [...document.querySelectorAll("#heroActions [data-action]")].map((b) => b.dataset.action) };
}
"""


def test_half_price_request_is_offered_then_waited_for(ui):
    waiting = {"cache": "C:/x.json", "engine": "Google Gemini", "lines": 4200, "done": 1, "total": 105, "ready": False}

    def show(job):
        ui.js(f"window.__half = ({HALF_PRICE})({json.dumps(job)})")
        time.sleep(0.4)
        return ui.js("({...__half, text: document.querySelector('#hero').textContent.replace(/\\s+/g, ' ')})")

    assert show({})["offer"], "fiyatı bilinen motorda yarı fiyat seçeneği görünür"
    seen = show(waiting)
    assert "Yanıt bekleniyor" in seen["text"] and "Geldi mi, bak" in seen["text"] and not seen["offer"]
    assert {"translate", "half-cancel"} <= set(seen["actions"])
    assert "Sonucu al" in show({**waiting, "ready": True})["text"]
    ui.js(f"I18N.set('en', {json.dumps(EN, ensure_ascii=False)})")
    for job in ({}, waiting, {**waiting, "ready": True}):
        text = show(job)["text"]
        assert not ui.js(LEAKS), "bekleme durumu İngilizcede de tam"
    assert "4,200 lines were sent to your Google Gemini account at half price (5 min ago)" in text
    for turkish, english in {
        "4.200 satır tek seferde Google Gemini hesabına gönderilir. Normal fiyatı yaklaşık 0,42 $, böyle yaklaşık 0,21 $. Yanıt çoğunlukla "
        "bir saat içinde, en geç 24 saatte gelir; bu sürede Capri'yi kapatabilirsin. Oyun, yanıt gelince yazılır. Gemini'de yalnızca "
        "faturalandırması açık anahtarla çalışır; ücretsiz anahtarla normal çeviriyi kullan. Gönderilsin mi?":
            "The normal price is about $0.42, this way about $0.21.",
        "4.200 satır OpenAI hesabında sırada. Capri açıksa yanıt gelince haber verir; kapatırsan sonra açıp 'Sonucu al' de.":
            "4,200 lines are queued in your OpenAI account.",
    }.items():
        assert english in ui.js(f"I18N.t({json.dumps(turkish)})")
    assert ui.js("__errs") == []
