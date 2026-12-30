"""Pencereler, klavye odağı ve yerleşim: her pencere aynı kurala uyar, odak her zaman görünür, arama I / İ / ı / i ayırmaz.
(Tuşlar gizli Edge'in kendi sayfasına gönderilir; ekrana dokunulmaz.)"""
import json
import time

import pytest

from test_ui_headless import _until, ui  # noqa: F401
from test_ui_languages import DEMO, EDITOR, PAGES

KEYS = {"Tab": 9, "Escape": 27, "Enter": 13}
RECORD = "window.__calls = []; call = async (name, ...args) => { __calls.push([name, ...args]); return null; };"


def press(ui, key, shift=False):
    for kind in ("keyDown", "keyUp"):
        ui.call("Input.dispatchKeyEvent", {"type": kind, "key": key, "code": key, "windowsVirtualKeyCode": KEYS[key],
                                           "modifiers": 8 if shift else 0})


def start(ui, page="library"):
    ui.js(RECORD)
    ui.js(DEMO)
    ui.js(f"showPage('{page}'); S.tour != null && endTour()")


DIALOGS = {
    "onay": "openConfirm({id: 'q1', title: 'Yedeği geri yükle', text: 'Devam edilsin mi?'})",
    "güncelleme": "S.update = {latest: '9.9.9', available: true, can_apply: true}; openUpdate(false)",
    "dosya seçimi": "call = async () => [{name: 'a.rpy', size: 10}, {name: 'b.rpy', size: 20}]; openScriptPicker()",
    "kaydedilmemiş": "S.editor = {dirty: {a: 'b'}, model: 'gemini'}; void leaveEdits()",
    "alanlar": "openAreaPicker({areas: [[0.1, 0.7, 0.8, 0.2]], ignored: [], image: '', origin: 'found', text: 'x'})",
    "oyunu kaldır": "document.querySelector('#fullLibrary .card-remove').click()",
    "modeli sil": "S.models.llm = {models: [{id: 'm', label: 'Model M'}]}; "
                  "{ const b = document.createElement('button'); b.dataset.action = 'llm-remove'; b.dataset.id = 'm'; "
                  "document.body.appendChild(b); b.click(); b.remove(); }",
}


@pytest.mark.parametrize("name", DIALOGS)
def test_every_dialog_is_named_keeps_focus_and_closes_with_escape(ui, name):
    start(ui)
    ui.js("document.querySelector('#searchInput').focus()")
    ui.js(DIALOGS[name])
    _until(ui, "!!document.querySelector('.modal-wrap .modal')")
    box = ui.js("""(() => { const m = document.querySelector('.modal'), by = document.getElementById(m.getAttribute('aria-labelledby'));
                   return {role: m.getAttribute('role'), modal: m.getAttribute('aria-modal'), name: by ? by.textContent.trim() : ''}; })()""")
    assert box["role"] == "dialog" and box["modal"] == "true" and box["name"], box
    inside = "!!document.activeElement.closest('.modal')"
    assert ui.js(inside), "açılınca odak pencerede"
    count = ui.js("document.querySelectorAll('.modal button, .modal input, .modal [tabindex]').length") + 2
    for shift in (False, True):
        for _ in range(count):
            press(ui, "Tab", shift)
            assert ui.js(inside), "Tab pencerenin dışına çıkmaz"
    ui.js("document.activeElement.blur()")
    press(ui, "Escape")
    _until(ui, "!document.querySelector('.modal-wrap')")
    assert ui.js("document.activeElement.id") == "searchInput", "kapanınca odak eski yerine döner"
    assert ui.js("__errs") == []


def test_escape_on_a_question_answers_no(ui):
    start(ui)
    ui.js(DIALOGS["onay"])
    press(ui, "Escape")
    _until(ui, "__calls.some((c) => c[0] === 'answer_confirm')")
    assert [c for c in ui.js("__calls") if c[0] == "answer_confirm"] == [["answer_confirm", "q1", False]]


def test_expired_question_disappears_without_an_answer(ui):
    start(ui)
    ui.js(DIALOGS["onay"])
    ui.js("OT.receive([{e: 'confirm_close', d: {id: 'baska'}}])")
    assert ui.js("document.querySelectorAll('.modal-wrap').length") == 1, "yalnızca kendi penceresi kapanır"
    ui.js("OT.receive([{e: 'confirm_close', d: {id: 'q1'}}])")
    assert ui.js("document.querySelectorAll('.modal-wrap').length") == 0
    assert not [c for c in ui.js("__calls") if c[0] == "answer_confirm"]


def test_update_in_progress_cannot_be_closed(ui):
    start(ui)
    ui.js("S.update = {latest: '9.9.9', available: true, can_apply: true}; openUpdate(false); "
          "S.updateProgress = {done: 1, total: 9}; renderUpdate()")
    press(ui, "Escape")
    assert ui.js("!!document.querySelector('#updateModal')")


def test_shortcuts_do_not_change_the_page_behind_a_dialog(ui):
    start(ui, "studio")
    ui.js(DIALOGS["onay"])
    ui.js("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'k', ctrlKey: true, bubbles: true}))")
    assert ui.js("document.querySelector('#page-studio').classList.contains('active')")


def test_removing_a_game_asks_first(ui):
    start(ui)
    ui.js(DIALOGS["oyunu kaldır"])
    _until(ui, "!!document.querySelector('.modal')")
    assert ui.js("document.activeElement.dataset.answer") == "0", "yanlışlıkla Enter kaldırmasın"
    ui.js("document.querySelector('[data-answer=\"0\"]').click()")
    time.sleep(0.1)
    assert ui.js("S.projects.length") == 3 and not [c for c in ui.js("__calls") if c[0] == "remove_project"]
    ui.js(DIALOGS["oyunu kaldır"])
    _until(ui, "!!document.querySelector('.modal')")
    ui.js("document.querySelector('[data-answer=\"1\"]').click()")
    _until(ui, "S.projects.length === 2")
    assert [c for c in ui.js("__calls") if c[0] == "remove_project"] == [["remove_project", "C:/G/a"]]


# ── Arama ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("query", ["indigo", "INDIGO", "İndigo", "ındıgo"])
def test_library_search_ignores_the_dot_on_i(ui, query):
    start(ui)
    ui.js("S.projects[0].title = 'Indigo Isle'; S.projects[1].title = 'IŞIK'; S.projects[2].title = 'İstanbul'")
    ui.js(f"S.search = {json.dumps(query)}")
    assert ui.js("filtered().map((p) => p.title)") == ["Indigo Isle"]
    ui.js("S.search = 'ışık'")
    assert ui.js("filtered().map((p) => p.title)") == ["IŞIK"]


def test_glossary_search_ignores_the_dot_on_i(ui):
    start(ui, "glossary")
    ui.js("S.glossary.rows = [['Inn', 'Han'], ['Sword', 'KILIÇ'], ['Map', 'Harita']]")
    for query, expected in (("inn", "Inn"), ("kılıç", "Sword"), ("kiliç", "Sword")):
        ui.js(f"S.glossary.filter = {json.dumps(query)}; renderGlossary()")
        assert ui.js("[...document.querySelectorAll('#glossaryTable [data-c=\"0\"]')].map((x) => x.value)") == [expected]


# ── Odak ─────────────────────────────────────────────────────────────────────
def test_closed_drawer_is_out_of_the_tab_order(ui):
    start(ui)
    time.sleep(0.4)
    assert ui.js("getComputedStyle(document.querySelector('#drawer')).visibility") == "hidden"
    ui.js("document.querySelector('#drawerClose').focus()")
    assert ui.js("document.activeElement.id") != "drawerClose"
    ui.js("document.querySelector('#bellBtn').focus(); toggleDrawer(true)")
    time.sleep(0.4)
    ui.js("document.querySelector('#drawerClose').focus()")
    assert ui.js("document.activeElement.id") == "drawerClose", "açıkken kullanılır"
    press(ui, "Escape")
    assert ui.js("document.activeElement.id") == "bellBtn", "kapanınca odak kaybolmaz"


# Odaktaki öğenin çizgisi (kendisinde ya da hemen yanındaki / saran kutuda) zeminden en az 3:1 ayrılır ve öğe saydam değildir.
FOCUS = r"""
(() => {
  const parse = (c) => { const m = (c || "").match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(",").map(Number); return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1]; };
  const lum = ([r, g, b]) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
  const bgOf = (el) => { for (let e = el; e; e = e.parentElement) { const c = parse(getComputedStyle(e).backgroundColor); if (c && c[3] > 0.5) return c; } return parse(getComputedStyle(document.body).backgroundColor); };
  const bad = new Set();
  for (const el of document.querySelectorAll("button, input, select, textarea, summary, [tabindex='0']")) {
    if (el.disabled || el.closest(".hidden, [hidden], .tour, .mascot")) continue;
    if (!el.checkVisibility({ checkVisibilityCSS: true })) continue;
    el.focus({ preventScroll: true });
    if (document.activeElement !== el) continue;
    document.getAnimations().forEach((a) => { if (a instanceof CSSTransition) a.finish(); });
    const name = `${el.tagName.toLowerCase()}${el.id ? "#" + el.id : ""}.${el.className} "${(el.getAttribute("aria-label") || el.textContent || el.title || "").trim().slice(0, 30)}"`;
    const drawn = el.matches(".switch input") ? el.nextElementSibling : el;
    if (Number(getComputedStyle(drawn).opacity) < 0.6) { bad.add("saydam: " + name); continue; }
    const cs = getComputedStyle(drawn), color = parse(cs.outlineColor);
    if (cs.outlineStyle === "none" || parseFloat(cs.outlineWidth) < 1.5 || !color || color[3] < 0.5) { bad.add("çizgisiz: " + name); continue; }
    const behind = parseFloat(cs.outlineOffset) < 0 ? bgOf(drawn) : bgOf(drawn.parentElement);
    if (ratio(color, behind) < 3) bad.add(`soluk (${ratio(color, behind).toFixed(2)}): ` + name);
  }
  return [...bad];
})()
"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_focus_is_visible_on_every_control(ui, theme):
    ui.js(f"S.settings.ui_theme = '{theme}'; applyAppearance()")
    start(ui, "studio")
    ui.js("$('#advPanel').classList.remove('hidden')")
    press(ui, "Tab")                                       # klavye kipi: :focus-visible betikle verilen odakta da geçerli
    problems = {}
    for page in PAGES:
        ui.js(f"showPage('{page}'); S.tour != null && endTour()")
        if page == "editor":
            time.sleep(0.3)
            ui.js(EDITOR)
        if page == "glossary":
            time.sleep(0.1)
            ui.js("S.glossary.rows = [['Inn', 'Han']]; renderGlossary()")
        time.sleep(0.1)
        for problem in ui.js(FOCUS):
            problems.setdefault(problem, page)
    assert not problems, f"[{theme}] " + "; ".join(f"{page}: {p}" for p, page in problems.items())


# ── Yerleşim ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("width, columns", [(1440, 2), (1181, 2), (1180, 1), (1120, 1)])
def test_panels_stack_in_a_narrow_window(ui, width, columns):
    ui.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": 860, "deviceScaleFactor": 1, "mobile": False})
    for name in ("panels", "form-grid"):
        got = ui.js(f"""(() => {{ const d = document.createElement('div'); d.className = '{name}'; d.style.width = '800px';
                        document.body.appendChild(d); const n = getComputedStyle(d).gridTemplateColumns.split(' ').length; d.remove(); return n; }})()""")
        assert got == columns, f"{name} {width} pikselde"


def test_closed_drawer_casts_no_shadow(ui):
    start(ui)
    time.sleep(0.4)
    assert ui.js("getComputedStyle(document.querySelector('#drawer')).boxShadow") == "none"
    ui.js("toggleDrawer(true)")
    time.sleep(0.4)
    assert ui.js("getComputedStyle(document.querySelector('#drawer')).boxShadow") != "none"


def test_selected_menu_item_stands_out_in_the_light_theme(ui):
    ui.js("S.settings.ui_theme = 'light'; applyAppearance()")
    start(ui)
    time.sleep(0.3)
    marked = ui.js("""(() => { const on = getComputedStyle(document.querySelector('.nav.active'));
                      const side = getComputedStyle(document.querySelector('.sidebar'));
                      return on.backgroundColor === 'rgb(255, 255, 255)' && on.boxShadow !== 'none' && side.backgroundColor !== on.backgroundColor; })()""")
    assert marked, "seçili öğe beyaz zemin ve çerçeveyle ayrılır"


def test_initial_is_centred_on_cards_without_cover(ui):
    start(ui)
    off = ui.js("""[...document.querySelectorAll('#fullLibrary .card-art.art-fallback')].map((box) => {
                   const a = box.getBoundingClientRect(), range = document.createRange();
                   range.selectNodeContents(box.querySelector('.initial')); const b = range.getBoundingClientRect();
                   return [(a.left + a.right) / 2 - (b.left + b.right) / 2, (a.top + a.bottom) / 2 - (b.top + b.bottom) / 2]; })""")
    assert off and all(abs(x) < 1.5 and abs(y) < 1.5 for x, y in off), off
