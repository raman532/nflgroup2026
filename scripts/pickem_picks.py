"""Read (MODE=read) or set (MODE=submit) MY picks and confidence points in the
NFLGROUP2026 Yahoo pick'em group, with the YAHOO_COOKIES secret.

read:   opens the group overview and my picks page, saves their text and form
        structure. Changes nothing.
submit: sets exactly the picks given in PICKS and saves the form once, then reads
        the page back. PICKS (JSON): {"week": 15, "picks": {"<game id>": {"side": "f"|"u", "points": <n>}}}
        side f = the team in Yahoo's Favorite column, u = Underdog column.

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
            # Yahoo frees a point value from another game when it is chosen again,
            # so first clear the points of every game being set, then set them.
            for gid in picks["picks"]:
                sel = page.locator(f'select[name="c{gid}"]')
                if sel.count() == 1 and not sel.is_disabled():
                    sel.select_option("0")
            page.wait_for_timeout(500)
            done = []
            for gid, v in picks["picks"].items():
                radio = page.locator(f"#p{v['side']}{gid}")
                if radio.count() != 1 or radio.is_disabled():
                    raise RuntimeError(f"game {gid}: pick not available (locked?); nothing saved")
                radio.check(force=True)
                page.select_option(f'select[name="c{gid}"]', str(v["points"]))
                done.append(gid)
            page.wait_for_timeout(1000)
            result["filled"] = page.evaluate(READ_JS)
            bad = [g for g, v in picks["picks"].items()
                   if result["filled"].get(g, {}).get("side") != v["side"] or result["filled"].get(g, {}).get("points") != str(v["points"])]
            if bad:
                raise RuntimeError(f"form did not take the picks for {bad}; nothing saved")
            save = page.locator("a:has-text('Save Picks'), button:has-text('Save Picks'), input[value='Save Picks']").first
            save.click()
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            page.wait_for_timeout(4000)
            snap(page, "after save")
            page.goto(url, wait_until="domcontentloaded", timeout=60000); page.wait_for_timeout(3500)
            snap(page, "picks page after save")
            result["saved"] = page.evaluate(READ_JS)
        b.close()
    result["log"] = log
    return result


# What the form holds now: per game, the side checked (f/u/"") and the points.
READ_JS = r"""() => Object.fromEntries([...document.querySelectorAll('#confPointForm input[type=radio][id^=pf]')].map(r => {
  const g = r.id.slice(2); const u = document.getElementById('pu' + g); const c = document.querySelector('select[name="c' + g + '"]');
  return [g, {side: r.checked ? 'f' : (u && u.checked ? 'u' : ''), points: c ? c.value : null}]; }))"""


if __name__ == "__main__":
    mode = os.environ.get("MODE", "read")
    assert mode in ("read", "submit")
    picks = json.loads(os.environ.get("PICKS") or "{}")
    if mode == "submit":
        assert isinstance(picks.get("picks"), dict) and picks["picks"]
        assert all(re.fullmatch(r"\d+", g) and v["side"] in ("f", "u") and 1 <= int(v["points"]) <= 16
                   for g, v in picks["picks"].items())
        pts = [int(v["points"]) for v in picks["picks"].values()]
        assert len(pts) == len(set(pts)), "confidence points must be distinct"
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
