"""Ekran okuyucu, hareket ve okunurluk: her alanın adı vardır, ilerleme ve bildirim duyurulur, açılır menüler durumunu
söyler, "hareketi azalt" yer değiştiren her animasyonu durdurur, yazılar iki temada da zeminden ayrılır, Stüdyo düğmeleri tek satırdır."""
import json
import time

import pytest

from test_ui_dialogs import press, start
from test_ui_headless import _until, ui  # noqa: F401
from test_ui_languages import DEMO, EDITOR, PAGES

# Demo oyunun üç hâli; en çok düğme "çeviriye hazır" ve "çevrildi" durumlarında çıkar
STATES = {
    "hazır": "status: 'ready'",
    "duraklatıldı": "status: 'paused', paused_done: 10, paused_total: 100",
    "çevrildi": "status: 'translated', last_result: {written: 5}",
}
READY = """S.analysis = Object.assign({}, S.analysis, {bepinex: {needed: true, installed: false},
             estimate: {pending: 90000, lines: 90000, text: '10 dk'}});"""


def each_page(ui, script):
    """Bütün sayfalarda (açık ayrıntılarla) script'in döndürdüğü sorunları sayfa adıyla toplar."""
    found = {}
    for page in PAGES:
        ui.js(f"showPage('{page}'); S.tour != null && endTour()")
        if page == "studio":
            ui.js("$('#advPanel').classList.remove('hidden')")
        if page == "models":
            ui.js("S.llmAll = true; renderLlm()")
        if page == "editor":
            time.sleep(0.3)
            ui.js(EDITOR)
        if page == "glossary":
            time.sleep(0.1)
            ui.js("S.glossary.rows = [['Inn', 'Han']]; renderGlossary()")
        time.sleep(0.25)
        for problem in ui.js(script):
            found.setdefault(problem, page)
    return found


def told(problems):
    return "\n".join(f"{page}: {p}" for p, page in problems.items())


# ── Ad ───────────────────────────────────────────────────────────────────────
UNNAMED = r"""
(() => {
  const bad = new Set(), text = (s) => (s || "").trim();
  const who = (el) => `${el.tagName.toLowerCase()}${el.id ? "#" + el.id : ""}.${el.className} ${JSON.stringify(el.dataset)}`;
  for (const el of document.querySelectorAll("input, select, textarea, button, [role=progressbar], [role=tablist], [role=tab]")) {
    if (el.closest(".hidden, [hidden], .tour, .mascot") || !el.checkVisibility()) continue;
    const by = (el.getAttribute("aria-labelledby") || "").split(" ").map((id) => document.getElementById(id)).filter(Boolean).map((e) => text(e.textContent)).join("");
    const own = text(el.getAttribute("aria-label")) || by || text(el.title);
    const name = el.matches("button, [role=tab]") ? own || text(el.textContent)
      : own || [...(el.labels || [])].map((l) => text(l.textContent)).join("");
    if (!name) bad.add("adsız: " + who(el));
    if (el.matches("[role=tab]") && !el.hasAttribute("aria-selected")) bad.add("seçili mi belli değil: " + who(el));
    if (el.matches("[role=tablist]") && [...el.children].some((c) => c.matches("button") && c.getAttribute("role") !== "tab")) bad.add("sekme rolü eksik: " + who(el));
    if (el.matches("[data-menu], [aria-haspopup]") && !el.hasAttribute("aria-expanded")) bad.add("açık mı belli değil: " + who(el));
  }
  return [...bad];
})()
"""


def test_every_control_has_a_name(ui):
    start(ui, "studio")
    problems = each_page(ui, UNNAMED)
    assert not problems, told(problems)


# ── Okunurluk ────────────────────────────────────────────────────────────────
# Yazının rengi, arkasındaki (yarı saydam olanlar üst üste bindirilmiş) zeminden en az 4,5:1 (büyük yazıda 3:1) ayrılır.
CONTRAST = r"""
(() => {
  const parse = (c) => { const m = (c || "").match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(/[,/ ]+/).map(Number); return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1]; };
  const lum = (c) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]); };
  const over = (a, b) => [0, 1, 2].map((i) => a[i] * a[3] + b[i] * (1 - a[3])).concat(1);
  const behind = (el) => {
    const layers = [];
    for (let e = el; e; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.backgroundImage !== "none") return null;                       // resim ya da geçiş üstünde ölçülmez
      const c = parse(cs.backgroundColor);
      if (c && c[3] > 0) { layers.push(c); if (c[3] === 1) break; }
    }
    return layers.reverse().reduce((a, b) => over(b, a), [255, 255, 255, 1]);
  };
  const bad = new Set(), walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = walker.nextNode())) {
    const el = n.parentElement, text = n.textContent.replace(/\s+/g, " ").trim();
    if (!text || el.closest("script, style, option, .tour, .mascot, .art, .poster, .card-art, [disabled], .hidden, [aria-hidden=true]") || !el.checkVisibility({ checkVisibilityCSS: true, checkOpacity: true })) continue;
    if (el.closest("label") && el.closest("label").querySelector("input:disabled")) continue;
    const cs = getComputedStyle(el), back = behind(el), color = parse(cs.color);
    if (!back || !color) continue;
    let fade = 1;
    for (let e = el; e; e = e.parentElement) fade *= Number(getComputedStyle(e).opacity);
    const size = parseFloat(cs.fontSize), big = size >= 24 || (size >= 18.66 && Number(cs.fontWeight) >= 700);
    const [x, y] = [lum(over([color[0], color[1], color[2], color[3] * fade], back)), lum(back)].sort((p, q) => q - p);
    const ratio = (x + 0.05) / (y + 0.05);
    if (ratio < (big ? 3 : 4.5) - 0.005) bad.add(`${ratio.toFixed(2)} .${el.className || el.tagName} "${text.slice(0, 30)}"`);
  }
  return [...bad];
})()
"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_text_stands_out_from_its_background(ui, theme):
    ui.js(f"S.settings.ui_theme = '{theme}'; applyAppearance()")
    start(ui, "studio")
    problems = each_page(ui, CONTRAST)
    assert not problems, f"[{theme}]\n{told(problems)}"


# ── Hareketi azalt ───────────────────────────────────────────────────────────
MOVING = r"""
document.getAnimations().filter((a) => { const t = a.effect.getComputedTiming(); return t.iterations === Infinity || t.duration > 50; })
  .map((a) => (a.animationName || a.transitionProperty) + " " + (a.effect.target.className || a.effect.target.tagName))
"""


@pytest.mark.parametrize("page", ["index.html", "ocr_pin.html", "ocr_popup.html"])
def test_reduced_motion_stops_every_animation(ui, page):
    ui.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
    if page != "index.html":
        ui.js(f"location.href = {json.dumps(page)}")
        time.sleep(0.8)
        ui.js("document.body.insertAdjacentHTML('beforeend', '<span class=\"pill live\">x</span><div class=\"skeleton\"><i></i></div>')")
        time.sleep(0.1)
        assert ui.js(MOVING) == []
        return
    start(ui, "studio")
    ui.js("""S.busy = true; S.busyLabel = 'Çeviri'; S.progress = null; renderHero(); renderProgress(); toggleDrawer(true);
             toast({title: 'Deneme'}); askYesNo({title: 'Soru', text: 'Soru'});""")
    assert ui.js("!!document.querySelector('.bar.indeterminate')")
    moving = ui.js(MOVING)
    assert moving and all(m.startswith("breathe ") for m in moving), "yalnızca bekleme göstergeleri, yer değiştirmeden soluklaşır"
    assert ui.js("""document.getAnimations().filter((a) => a.animationName === 'breathe')
                    .every((a) => a.effect.getKeyframes().every((k) => !('transform' in k) && 'opacity' in k))""")
    ui.js("dialogs[0].close(); S.busy = false; renderHero(); renderProgress(); toggleDrawer(false); startTour('intro')")
    time.sleep(0.4)
    assert ui.js(MOVING) == []


# ── Duyurular ────────────────────────────────────────────────────────────────
def test_progress_and_notifications_are_announced(ui):
    start(ui, "studio")
    ui.js("""OT.receive([{e: 'busy', d: {busy: true, label: 'Çeviri'}}, {e: 'stage', d: {key: 'translate', label: 'Çevriliyor'}}]);""")
    _until(ui, "document.querySelector('#announce').textContent === 'Çevriliyor'")
    bars = "['#heroBar', '#taskBar'].map((q) => document.querySelector(q)).map((b) => [b.getAttribute('role'), b.getAttribute('aria-valuenow')])"
    assert ui.js(bars) == [["progressbar", None]] * 2, "yüzde bilinmiyorken değer verilmez"
    ui.js("OT.receive([{e: 'progress', d: {done: 52, total: 100, pct: 52, unit: 'satır'}}])")
    assert ui.js(bars) == [["progressbar", "52"]] * 2
    _until(ui, "document.querySelector('#announce').textContent === '%50'")
    ui.js("OT.receive([{e: 'progress', d: {done: 53, total: 100, pct: 53, unit: 'satır'}}])")
    assert ui.js("document.querySelector('#announce').textContent") == "%50", "her satırda konuşmaz"
    assert ui.js("[document.querySelector('#announce'), document.querySelector('#toasts')].every((e) => e.getAttribute('aria-live') === 'polite')")
    ui.js("toast({title: 'Hata', tone: 'error'}); toast({title: 'Bilgi'})")
    assert ui.js("[...document.querySelectorAll('.toast')].map((t) => t.getAttribute('role'))") == ["alert", None]


def test_menus_tell_whether_they_are_open_and_close_with_escape(ui):
    start(ui, "studio")
    for opener, menu in (('[data-menu="viewMenu"]', "#viewMenu"), ("#langBtn", "#langMenu"), ("#heroActions [data-menu]", "#heroMore")):
        state = f"[document.querySelector('{opener}').getAttribute('aria-expanded'), document.querySelector('{menu}').classList.contains('hidden')]"
        assert ui.js(state) == ["false", True], opener
        ui.js(f"document.querySelector('{opener}').focus(); document.querySelector('{opener}').click()")
        assert ui.js(state) == ["true", False], opener
        ui.js(f"document.querySelector('{menu} button').focus()")
        press(ui, "Escape")
        assert ui.js(state) == ["false", True], opener
        assert ui.js(f"document.activeElement === document.querySelector('{opener}')"), "odak menüyü açan düğmeye döner"
        ui.js(f"document.querySelector('{opener}').click(); document.querySelector('.page-head').click()")
        assert ui.js(state) == ["false", True], "dışarı tıklayınca kapanır"
    ui.js("document.querySelector('#bellBtn').click()")
    assert ui.js("document.querySelector('#bellBtn').getAttribute('aria-expanded')") == "true"
    ui.js("showPage('library')")
    assert ui.js("[...document.querySelectorAll('.nav[aria-current=page]')].map((b) => b.dataset.page)") == ["library"]


# ── Stüdyo ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("width", [1440, 1280, 1100])
@pytest.mark.parametrize("state", STATES)
def test_studio_buttons_stay_on_one_line(ui, width, state):
    ui.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": 860, "deviceScaleFactor": 1, "mobile": False})
    start(ui, "studio")
    ui.js(READY)
    ui.js(f"Object.assign(activeProject(), {{{STATES[state]}}}); S.taskError = null; renderHero()")
    rows = "new Set([...document.querySelectorAll('{0}')].filter((e) => e.checkVisibility()).map((e) => {{ const r = e.getBoundingClientRect(); return Math.round((r.top + r.bottom) / 2); }})).size"
    assert ui.js(rows.format("#heroActions > button, #heroActions > .menu-pick > button")) == 1
    assert ui.js("document.querySelectorAll('#heroActions > button, #heroActions > .menu-pick').length") <= 4
    assert ui.js(rows.format("#modelSelect, #advToggle")) == 1, "Gelişmiş ayarlar tek başına alta düşmez"
    assert ui.js(rows.format(".ss-row select, #advToggle")) == (1 if width > 1100 else 2)


def test_studio_menu_keeps_every_action(ui):
    start(ui, "studio")
    ui.js(READY)
    wanted = {"hazır": {"translate", "translate-trial", "translate-pick", "bepinex-install", "analyze", "play-game", "restore"},
              "duraklatıldı": {"translate", "translate-pick", "bepinex-install", "analyze", "restore"},
              "çevrildi": {"translate", "play-game", "open-game", "bepinex-install", "restore"}}
    for state, actions in wanted.items():
        ui.js(f"Object.assign(activeProject(), {{{STATES[state]}}}); S.taskError = null; renderHero()")
        assert set(ui.js("[...document.querySelectorAll('#heroActions [data-action]')].map((b) => b.dataset.action)")) == actions, state
        assert ui.js("!!document.querySelector('#heroActions [data-page=editor]')"), state
    ui.js("document.querySelector('#heroActions [data-menu]').click(); __calls.length = 0; document.querySelector('#heroMore [data-action=\"open-game\"]').click()")
    assert ui.js("document.querySelector('#heroMore').classList.contains('hidden')"), "seçince kapanır"
    assert ui.js("__calls.length") == 1


# ── Yarım kalan indirme ──────────────────────────────────────────────────────
def test_partial_download_can_be_continued_or_deleted(ui):
    start(ui, "models")
    ui.js("""S.models.llm = {models: [{id: 'm', label: 'Model M', family: 'hymt', tier: 'light', size: 4000000000, partial: 1000000000,
             quality: {tr: 55}, recommended: true, rank: 1, use: 'x', speed: ''}], runtimes: []}; renderLlm()""")
    assert "Sürdür (%25)" in ui.js("document.querySelector('[data-action=llm-download]').textContent")
    ui.js("document.querySelector('[data-action=llm-remove]').click()")
    _until(ui, "!!document.querySelector('.modal')")
    assert "yarım" in ui.js("document.querySelector('.modal').textContent").lower()


def test_partial_classic_download_can_be_continued_or_deleted(ui):
    start(ui, "models")
    ui.js("""S.models.llm = {models: [{id: 'opus', label: 'OPUS-MT', family: 'classic', kind: 'classic', tier: 'light', size: 400000000,
             partial: 100000000, quality: {tr: 52}, recommended: false, rank: 1, use: 'x', speed: ''}], runtimes: []};
             S.models.opus = {is_ready: false}; renderLlm()""")
    assert "Sürdür (%25)" in ui.js("document.querySelector('[data-action=download-model]').textContent")
    ui.js("document.querySelector('[data-action=llm-remove][data-id=opus]').click()")
    _until(ui, "!!document.querySelector('.modal')")
    assert "yarım" in ui.js("document.querySelector('.modal').textContent").lower()


# ── Sözlük araması ───────────────────────────────────────────────────────────
def test_searching_a_long_glossary_is_quick(ui):
    start(ui, "glossary")
    time.sleep(0.2)
    ui.js("S.glossary.rows = Array.from({length: 3000}, (_, i) => ['Term ' + i, 'Terim ' + i]); renderGlossary()")
    took = ui.js("""(() => { const q = document.querySelector('#glossarySearch'), t = performance.now();
                    for (const word of ['t', 'te', 'ter', 'term', 'term 2']) { q.value = word; q.dispatchEvent(new Event('input', {bubbles: true}));
                      document.querySelector('#glossaryTable').getBoundingClientRect(); }
                    return (performance.now() - t) / 5; })()""")
    assert took < 60, f"tuş başına {took:.0f} ms"
