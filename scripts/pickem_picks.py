"""Read (MODE=read) or set (MODE=submit) MY picks and confidence points in the
NFLGROUP2026 Yahoo pick'em group, with the YAHOO_COOKIES secret.

read:   opens the group overview and my picks page, saves their text and form
        structure. Changes nothing.
submit: sets exactly the picks given in PICKS and saves the form once, then reads
        the page back. PICKS (JSON): {"week": 15, "picks": {"<game key>": {"team": "<value>", "points": <n>}}}
        The game keys and team values are the form's own, as found by read.

Everything it sees is encrypted for LEAGUE_PUBKEY (the repo is public) and printed
as base64 between markers; only counts are printed in clear.
"""
import base64, json, os, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from update_standings import load_cookies, check_signed_in, GROUP
from read_league import encrypt, OUT

BASE = f"https://football.fantasysports.yahoo.com/pickem/{GROUP}"
log = []

FORM_JS = r"""() => ({
  forms: [...document.forms].map(f => ({action: f.getAttribute('action'), method: f.method, id: f.id, cls: f.className,
     inputs: [...f.elements].map(e => ({tag: e.tagName, type: e.type, name: e.name, id: e.id, cls: String(e.className || '').slice(0, 80),
        value: String(e.value || '').slice(0, 80), checked: e.checked, disabled: e.disabled,
        label: (e.labels && e.labels[0] ? e.labels[0].innerText : (e.closest('td,li,label,div') || {}).innerText || '').trim().replace(/\s+/g, ' ').slice(0, 80),
        options: e.tagName === 'SELECT' ? [...e.options].map(o => o.value + '=' + o.text.trim()) : undefined}))})),
  links: [...document.querySelectorAll('a[href]')].map(a => (a.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 50) + ' | ' + a.getAttribute('href')).filter(x => /pick|week/i.test(x)).slice(0, 150)
})"""


def snap(page, label, structure=True):
    e = {"step": label, "url": page.url, "title": page.title(), "text": page.inner_text("body")[:40000]}
    if structure:
        e["structure"] = page.evaluate(FORM_JS)
    log.append(e)
    return e


def find_picks_page(page):
    page.goto(BASE, wait_until="domcontentloaded", timeout=60000); page.wait_for_timeout(3500)
    check_signed_in(page)
    snap(page, "overview")
    hrefs = page.evaluate("""() => [...document.querySelectorAll('a[href]')].map(a => [(a.innerText||'').trim(), a.href])""")
    cand = [h for t, h in hrefs if re.search(r"make picks|edit picks|my picks|^picks$", t, re.I) and "pickem" in h]
    cand += [h for t, h in hrefs if re.search(r"/pickem/(\d+/)?(pick|picks)(\?|$|/)", h)]
    return cand[0] if cand else None


def main(mode, picks):
    from playwright.sync_api import sync_playwright
    result = {"mode": mode}
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                       "Chrome/131.0.0.0 Safari/537.36", locale="en-US", timezone_id="America/Chicago",
                            viewport={"width": 1400, "height": 1000})
        ctx.add_cookies(load_cookies(os.environ["YAHOO_COOKIES"]))
        page = ctx.new_page()
        url = os.environ.get("PICKS_URL") or find_picks_page(page)
        result["picks_url"] = url
        if not url:
            raise RuntimeError("no picks link found on the overview page")
        page.goto(url, wait_until="domcontentloaded", timeout=60000); page.wait_for_timeout(3500)
        check_signed_in(page)
        snap(page, "picks page")
        if mode == "submit":
            result["set"] = page.evaluate(SET_JS, picks["picks"])
            if not all(r.get("ok") for r in result["set"]):
                raise RuntimeError("could not set every pick; nothing saved")
            btns = [x for x in page.query_selector_all("form [type=submit], form button") if x.is_visible()
                    and re.search(r"save|submit", (x.inner_text() or x.get_attribute("value") or ""), re.I)]
            if not btns:
                raise RuntimeError("no visible Save/Submit button; nothing saved")
            btns[0].click()
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            page.wait_for_timeout(4000)
            snap(page, "after save")
            page.goto(url, wait_until="domcontentloaded", timeout=60000); page.wait_for_timeout(3500)
            snap(page, "picks page after save")
        b.close()
    result["log"] = log
    return result


# Sets each game's pick (radio with the given value) and points (select or text
# input) by the form element names found on the picks page.
SET_JS = r"""(picks) => Object.entries(picks).map(([g, v]) => {
  const out = {game: g};
  const radios = [...document.querySelectorAll('input[type=radio][name="' + g + '"]')];
  const r = radios.find(x => x.value === String(v.team));
  if (!r) { out.ok = false; out.why = 'no team option'; return out; }
  if (r.disabled) { out.ok = false; out.why = 'locked'; return out; }
  r.checked = true; r.dispatchEvent(new Event('click', {bubbles: true})); r.dispatchEvent(new Event('change', {bubbles: true}));
  if (v.points_name) {
    const s = document.querySelector('[name="' + v.points_name + '"]');
    if (!s) { out.ok = false; out.why = 'no points field'; return out; }
    s.value = String(v.points); s.dispatchEvent(new Event('input', {bubbles: true})); s.dispatchEvent(new Event('change', {bubbles: true}));
    if (s.value !== String(v.points)) { out.ok = false; out.why = 'points not accepted'; return out; }
  }
  out.ok = true; return out;
})"""


if __name__ == "__main__":
    mode = os.environ.get("MODE", "read")
    assert mode in ("read", "submit")
    picks = json.loads(os.environ.get("PICKS") or "{}")
    if mode == "submit":
        assert isinstance(picks.get("picks"), dict) and picks["picks"]
    try:
        res = main(mode, picks)
    except Exception as e:
        res = {"error": f"{type(e).__name__}: {str(e)[:300]}", "log": log}
    encrypt(res, os.environ["LEAGUE_PUBKEY"])
    print("mode:", mode, "| steps:", len(res.get("log", [])), "| error:", "yes" if res.get("error") else "no")
    for f in ("key.enc", "league.json.enc"):
        print(f"-----BEGIN {f}-----")
        enc = base64.b64encode((OUT / f).read_bytes()).decode()
        for i in range(0, len(enc), 4000):
            print(enc[i:i + 4000])
        print(f"-----END {f}-----")
