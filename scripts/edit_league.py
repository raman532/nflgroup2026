"""Make approved changes to MY team in one Yahoo fantasy football league.

Only what MOVES lists, nothing else: lineup position changes on my roster page,
and waiver claims (add one player, drop one of mine, FAB bid). Signs in with the
YAHOO_COOKIES secret. Everything it sees is encrypted for LEAGUE_PUBKEY (the repo
is public) and printed as base64 between markers; only counts are printed in clear.

MOVES (JSON): {"league": "807799", "team": "8",
               "lineup": {"<player id>": "<position>", ...},
               "claims": [{"add": "<player id>", "drop": "<player id>", "faab": 1}, ...]}
"""
import base64, json, os, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from update_standings import load_cookies
from read_league import encrypt, OUT, STRUCT_JS

POSITIONS = {"QB", "RB", "WR", "TE", "W/R/T", "K", "DEF", "BN", "IR"}
log = []


def snap(page, label):
    log.append({"step": label, "url": page.url.split("?")[0], "title": page.title(),
                "text": page.inner_text("body")[:20000]})


def submit_form(page, form_id):
    """Click the form's own submit control; return what was clicked."""
    sel = (f"#{form_id} [type=submit], #{form_id} button[type=submit], [form={form_id}][type=submit], "
           f"#{form_id} input[type=submit]")
    btns = page.query_selector_all(sel)
    visible = [b for b in btns if b.is_visible()]
    # Yahoo may save in the background or load a new page: allow both.
    if visible:
        label = (visible[0].inner_text() or visible[0].get_attribute("value") or "").strip()
        visible[0].click()
        how = "clicked " + label
    else:
        page.evaluate(f"document.getElementById('{form_id}').requestSubmit()")
        how = "requestSubmit"
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(3000)
    return how


def main(m):
    from playwright.sync_api import sync_playwright
    base = f"https://football.fantasysports.yahoo.com/f1/{m['league']}"
    team = f"{base}/{m['team']}"
    result = {"moves": m, "done": []}
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                       "Chrome/131.0.0.0 Safari/537.36", locale="en-US", timezone_id="America/Chicago",
                            viewport={"width": 1400, "height": 1000})
        ctx.add_cookies(load_cookies(os.environ["YAHOO_COOKIES"]))
        page = ctx.new_page()

        if m.get("lineup"):
            page.goto(team, wait_until="domcontentloaded", timeout=60000); page.wait_for_timeout(3000)
            for pid, pos in m["lineup"].items():
                ok = page.evaluate("""([pid, pos]) => { const s = document.querySelector('#roster-edit-form select[name="' + pid + '"]');
                    if (!s || ![...s.options].some(o => o.value === pos)) return false;
                    s.value = pos; s.dispatchEvent(new Event('change', {bubbles: true})); return true; }""", [pid, pos])
                if not ok:
                    raise RuntimeError(f"cannot set {pid} to {pos}")
            how = submit_form(page, "roster-edit-form"); page.wait_for_timeout(3000)
            snap(page, "lineup submitted (" + how + ")")
            page.goto(team, wait_until="domcontentloaded", timeout=60000); page.wait_for_timeout(3000)
            now = {pid: page.eval_on_selector(f'#roster-edit-form select[name="{pid}"]', "e => e.value")
                   for pid in m["lineup"]}
            result["done"].append({"lineup": now, "ok": now == m["lineup"]})
            snap(page, "roster after lineup")

        for c in m.get("claims", []):
            page.goto(f"{base}/addplayer?apid={c['add']}", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)
            n = page.evaluate("""([d]) => { const f = document.getElementById('add-drop-players-form'); if (!f) return -1;
                let k = 0; f.querySelectorAll('input[name=dpid]').forEach(x => { x.checked = (x.value === d); if (x.checked) { k++;
                x.dispatchEvent(new Event('change', {bubbles: true})); } }); return k; }""", [str(c["drop"])])
            if n != 1:
                result["done"].append({"claim": c, "ok": False, "why": f"drop box found {n}"}); snap(page, "claim page"); continue
            page.fill('#add-drop-players-form input[name=faab]', str(int(c.get("faab", 0))))
            how = submit_form(page, "add-drop-players-form"); page.wait_for_timeout(3000)
            snap(page, f"claim {c['add']} step 1 ({how})")
            log[-1]["structure"] = page.evaluate(STRUCT_JS)
            # Bid page: "Your Bid $__". Fill the bid in the form on this page and submit it once.
            if re.search(r"Your Bid", page.inner_text("body")):
                if m.get("dry"):
                    result["done"].append({"claim": c, "ok": None, "why": "dry run: stopped at bid page"}); continue
                fid = page.evaluate("""() => { const i = [...document.querySelectorAll('input[name=faab]')].find(x => x.offsetParent !== null) || document.querySelector('input[name=faab]');
                    return i && i.form ? (i.form.id || '') : ''; }""")
                if not fid:
                    result["done"].append({"claim": c, "ok": False, "why": "no bid form"}); continue
                page.evaluate("""([fid, v]) => { const i = document.getElementById(fid).querySelector('input[name=faab]'); i.value = v;
                    i.dispatchEvent(new Event('input', {bubbles: true})); i.dispatchEvent(new Event('change', {bubbles: true})); }""",
                              [fid, str(int(c.get("faab", 0)))])
                how = submit_form(page, fid); page.wait_for_timeout(3000)
                snap(page, f"claim {c['add']} step 2 ({how})")
                log[-1]["structure"] = page.evaluate(STRUCT_JS)
            result["done"].append({"claim": c, "after_url": page.url.split("?")[0]})
        page.goto(team, wait_until="domcontentloaded", timeout=60000); page.wait_for_timeout(3000)
        snap(page, "team page at end")
        for path in ("/transactions?transactionsfilter=pending", ""):
            try:
                page.goto(f"{base}{path}", wait_until="domcontentloaded", timeout=60000); page.wait_for_timeout(3000)
                snap(page, "pending check " + (path or "league home"))
            except Exception:
                pass
        b.close()
    result["log"] = log
    return result


if __name__ == "__main__":
    m = json.loads(os.environ["MOVES"])
    assert re.fullmatch(r"\d+", str(m["league"])) and re.fullmatch(r"\d+", str(m["team"]))
    assert all(re.fullmatch(r"\d+", k) and v in POSITIONS for k, v in m.get("lineup", {}).items())
    assert all(re.fullmatch(r"\d+", str(c["add"])) and re.fullmatch(r"\d+", str(c["drop"])) and 0 <= int(c.get("faab", 0)) <= 100
               for c in m.get("claims", []))
    try:
        res = main(m)
    except Exception as e:
        res = {"error": f"{type(e).__name__}: {str(e)[:300]}", "log": log}
    encrypt(res, os.environ["LEAGUE_PUBKEY"])
    print("steps:", len(res.get("log", [])), "| results:", [d.get("ok") for d in res.get("done", [])])
    for f in ("key.enc", "league.json.enc"):
        print(f"-----BEGIN {f}-----")
        enc = base64.b64encode((OUT / f).read_bytes()).decode()
        for i in range(0, len(enc), 4000):
            print(enc[i:i + 4000])
        print(f"-----END {f}-----")
