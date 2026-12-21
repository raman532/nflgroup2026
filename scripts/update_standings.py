"""Pull NFLGROUP2026 pick'em standings from Yahoo and update the site's JSON files.

Runs headless (GitHub Actions) with a signed-in Yahoo session supplied as cookies
in the YAHOO_COOKIES environment variable. It never changes anything on Yahoo:
it only opens two read-only pages and reads their tables.

Writes (in the repo root, only when the data actually changed):
  standings.json  this week's table
  overall.json    season table (Yahoo's season totals + this week so far)
  winnings.json   weekly results record, once every game of the week is final

Exit codes: 0 ok / nothing to do, 1 a check failed (nothing written for that part),
2 Yahoo sign-in needed (cookies expired).
"""
import datetime as dt
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

GROUP = os.environ.get("YAHOO_GROUP_ID", "4668")
GROUP_URL = os.environ.get("GROUP_PICKS_URL", f"https://football.fantasysports.yahoo.com/pickem/{GROUP}/grouppicks")
OVERVIEW_URL = os.environ.get("OVERVIEW_URL", f"https://football.fantasysports.yahoo.com/pickem/{GROUP}")
EXPECTED = int(os.environ.get("EXPECTED_ENTRIES", "43"))
LAST_DAY = dt.date.fromisoformat(os.environ.get("LAST_DAY", "2027-01-10"))
ROOT = Path(os.environ.get("REPO_ROOT", Path(__file__).resolve().parent.parent))
CT = ZoneInfo("America/Chicago")
TIE = "TIE"   # the "winner" of a game that ended in a tie: decided, but neither a win nor a loss
ESPN_URL = os.environ.get("ESPN_SCOREBOARD_URL",
                          "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?seasontype=2&week={week}&dates={season}")
ESPN_ABBR = {"WAS": "WSH"}   # Yahoo's code -> ESPN's, where they differ

# The two table readers below are the same ones the Claude routine uses.
JS_WEEKLY = r"""(()=>{const t=document.querySelector('table');if(!t)return 'NO_TABLE';const tr=[...t.rows];const n=tr[0].cells.length-2;const fav=[...tr[0].cells].slice(1,1+n).map(c=>c.innerText.trim()),dog=[...tr[2].cells].slice(1,1+n).map(c=>c.innerText.trim());const games=fav.map((f,i)=>({fav:f,dog:dog[i],winner:null,favN:0,dogN:0,hidden:0}));const issues=[];const cl=x=>x.innerText.trim().replace(/\s+/g,'');const dr=[...t.querySelectorAll('tr.data-row')].filter(r=>r.cells[0].querySelector('a'));dr.forEach(r=>[...r.cells].slice(1,1+n).forEach((x,i)=>{if(cl(x)==='--')games[i].hidden++;}));const rows=dr.map(r=>{const c=[...r.cells];let L=0,P=0,W=0,B=0,sumW=0;const pk=[];c.slice(1,1+n).forEach((x,i)=>{const s=cl(x);pk.push(s);const m=s.match(/^(\w+)\((\d+)\)$/);const k=x.className.includes('incorrect')?'L':x.className.includes('correct')?'W':'P';const g=games[i];if(m){if(m[1]===g.fav)g.favN++;else g.dogN++;if(k!=='P'){const w=(k==='W')===(m[1]===g.fav)?g.fav:g.dog;if(g.winner&&g.winner!==w)issues.push('winner conflict '+g.fav);g.winner=w;}}if(s===''||(!m&&s!=='--')){B++;if(g.hidden===0)L++;else P++;}else if(k==='L')L++;else if(k==='W'){W++;sumW+=+m[2];}else P++;});const pts=+c[1+n].innerText.trim()||0;if(sumW!==pts)issues.push(c[0].innerText.trim()+' pts '+pts+' vs '+sumW);return {name:c[0].innerText.trim(),L,W,P,B,pts,pk}});rows.sort((a,b)=>a.L-b.L||b.pts-a.pts);games.forEach(g=>{if(g.hidden>0){g.favN=0;g.dogN=0;}});const hs=[...document.querySelectorAll('h1,h2,h3,h4,.current,.selected')].map(e=>e.innerText.trim());const wi=hs.indexOf('Week');const wk=wi>=0?+hs[wi+1]:null;return JSON.stringify({week:wk,count:rows.length,issues,games,rows});})()"""

JS_SEASON = r"""(()=>{const t=document.querySelector('table#top-50');if(!t)return 'NO_TABLE';const issues=[];const rows=[...t.rows].slice(1).filter(r=>r.cells.length>=4).map(r=>{const c=[...r.cells].map(x=>x.innerText.trim().replace(/\s+/g,' '));const m=c[3].match(/^(\d+)-(\d+)$/);if(!m)issues.push('bad W-L '+c[1]);return {rank:+c[0],name:c[1],pts:+c[2],W:m?+m[1]:0,L:m?+m[2]:0}});const g=new Set(rows.map(r=>r.W+r.L));if(g.size!==1)issues.push('games differ '+[...g].join(','));rows.forEach((r,i)=>{if(!Number.isFinite(r.pts)||!r.rank)issues.push('bad row '+r.name);if(i&&r.pts>rows[i-1].pts)issues.push('order '+r.name)});const my=document.querySelector('table#my-standings');const avgRow=my&&[...my.rows].find(r=>/Group Average/.test(r.innerText));const avg=avgRow?parseFloat(avgRow.cells[avgRow.cells.length-1].innerText):null;const calc=rows.length?Math.round(10*rows.reduce((a,r)=>a+r.pts,0)/rows.length)/10:0;if(avg!==null&&Math.abs(avg-calc)>0.051)issues.push('avg '+avg+' vs '+calc);return JSON.stringify({count:rows.length,games:[...g][0],avg,calc,issues,rows})})()"""


class SignInNeeded(Exception):
    pass


class CheckFailed(Exception):
    pass


def load_cookies(raw):
    """Accept a Playwright storage-state JSON, or a cookie list as exported by
    browser extensions such as Cookie-Editor (JSON export)."""
    data = json.loads(raw)
    if isinstance(data, dict) and "cookies" in data:
        data = data["cookies"]
    same = {"no_restriction": "None", "none": "None", "lax": "Lax", "strict": "Strict"}
    out = []
    for c in data:
        if "yahoo.com" not in c.get("domain", ""):
            continue
        k = {"name": c["name"], "value": c["value"], "domain": c["domain"], "path": c.get("path", "/"),
             "httpOnly": bool(c.get("httpOnly", False)), "secure": bool(c.get("secure", False))}
        exp = c.get("expires", c.get("expirationDate"))
        if exp and float(exp) > 0:
            k["expires"] = float(exp)
        ss = same.get(str(c.get("sameSite", "")).lower())
        if ss:
            k["sameSite"] = ss
            if ss == "None":
                k["secure"] = True
        out.append(k)
    if not out:
        raise SignInNeeded("YAHOO_COOKIES has no yahoo.com cookies")
    return out


def check_signed_in(page):
    url = page.url
    text = page.inner_text("body")[:4000] if page.query_selector("body") else ""
    if "login.yahoo.com" in url or "not a member of this group" in text or "Error #113" in text:
        raise SignInNeeded(f"Yahoo is not signed in for this group (page: {url.split('?')[0]})")


def read_table(page, url, js, gate):
    """Open url, run js, and return the parsed result if gate(result) is empty;
    reload and retry once otherwise."""
    last = None
    for attempt in range(2):
        if attempt == 0:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
        else:
            page.reload(wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        check_signed_in(page)
        raw = page.evaluate(js)
        if raw == "NO_TABLE":
            last = ["no table on page"]
            continue
        res = json.loads(raw)
        last = gate(res)
        if not last:
            return res
    raise CheckFailed("; ".join(map(str, last))[:500])


def weekly_gate(w):
    errs = []
    if w["count"] != EXPECTED:
        errs.append(f"count {w['count']} (expected {EXPECTED})")
    errs += w["issues"]
    if not w.get("week"):
        errs.append("week number not found")
    return errs


def season_gate(s):
    errs = []
    if s["count"] != EXPECTED:
        errs.append(f"count {s['count']} (expected {EXPECTED})")
    return errs + s["issues"]


PICK = re.compile(r"^(\w+)\((\d+)\)$")


def espn_ties(week, pairs, season):
    """Which of the given (fav, dog) games ESPN's scoreboard shows as final with
    equal scores. Returns a set of indices into pairs. Any error: an empty set."""
    try:
        req = urllib.request.Request(ESPN_URL.format(week=week, season=season), headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            events = json.loads(r.read().decode("utf-8")).get("events", [])
    except Exception as e:
        print(f"::warning::ESPN scoreboard not read, so ties cannot be checked: {e}")
        return set()
    final_ties = set()
    for ev in events:
        comp = (ev.get("competitions") or [{}])[0]
        done = (comp.get("status") or ev.get("status") or {}).get("type", {}).get("completed")
        teams = comp.get("competitors") or []
        if not done or len(teams) != 2:
            continue
        try:
            a, b = (float(t.get("score")) for t in teams)
        except (TypeError, ValueError):
            continue
        if a == b:
            final_ties.add(frozenset(str(t.get("team", {}).get("abbreviation", "")).upper() for t in teams))
    code = lambda x: ESPN_ABBR.get(x.upper(), x.upper())
    return {i for i, (f, d) in enumerate(pairs) if frozenset((code(f), code(d))) in final_ties}


def mark_ties(w, today):
    """Yahoo leaves every pick on a tied game unmarked (neither right nor wrong), so
    the table reader sees it as still open. For each locked game with no winner,
    ask ESPN whether it ended in a tie; if so mark it decided with winner TIE and
    take it off each entry's games still pending. Wins and losses stay as they are."""
    open_games = [i for i, g in enumerate(w["games"]) if not g["winner"] and g.get("hidden", 0) == 0]
    if not open_games:
        return []
    season = today.year if today.month >= 8 else today.year - 1
    found = espn_ties(w["week"], [(w["games"][i]["fav"], w["games"][i]["dog"]) for i in open_games], season)
    tied = [open_games[k] for k in sorted(found)]
    for i in tied:
        w["games"][i]["winner"] = TIE
        for r in w["rows"]:
            pk = r.get("pk") or []
            if i < len(pk) and PICK.match(pk[i]) and r["P"] > 0:
                r["P"] -= 1
    return tied


def open_picks(w, row):
    """Each entry's pick for every game that has locked (picks visible) but has no
    winner yet: [game index, team, points], team "" for a blank pick. The page
    uses these to show who takes the weekly prizes under each remaining outcome."""
    pk = row.get("pk") or []
    out = []
    for i, g in enumerate(w["games"]):
        if g["winner"] or g.get("hidden", 0) > 0 or i >= len(pk):
            continue
        m = PICK.match(pk[i])
        out.append([i, m[1], int(m[2])] if m else [i, "", 0])
    return out


def pick_codes(w, row):
    """Each entry's picks as one string, a code per game separated by spaces:
    F<pts> = picked the favorite, D<pts> = the underdog, ? = still hidden,
    empty = no pick. Used for the upset stats and the player cards."""
    out = []
    for i, s in enumerate(row.get("pk") or []):
        g = w["games"][i]
        if g.get("hidden", 0) > 0:   # not locked: Yahoo shows the signed-in user their own pick, keep it private too
            out.append("?")
            continue
        m = PICK.match(s)
        if m:
            out.append(("F" if m[1] == g["fav"] else "D" if m[1] == g["dog"] else "X") + m[2])
        else:
            out.append("?" if s == "--" else "")
    return " ".join(out)


def build_data(w, now):
    return {"week": w["week"], "updatedAt": now,
            "games": [{k: g[k] for k in ("fav", "dog", "winner", "favN", "dogN")} for g in w["games"]],
            "rows": [dict({k: r[k] for k in ("name", "L", "pts", "P")}, op=open_picks(w, r), p=pick_codes(w, r)) for r in w["rows"]]}


def merge_season(w, s, prev, now):
    """Same rules as the routine's merge.py."""
    wk = w["week"]; G = s["games"]; N = len(w["games"])
    DA = sum(1 for g in w["games"] if g["winner"])                    # decided, ties included (for the label)
    D = sum(1 for g in w["games"] if g["winner"] and g["winner"] != TIE)   # decided with a winner (what Yahoo's W-L counts)
    if D == 0:
        base = G
    elif prev.get("week") == wk and "baseGames" in prev:
        base = prev["baseGames"]
    else:
        base = G
    wr = {r["name"]: r for r in w["rows"]}
    if not (set(wr) == set(r["name"] for r in s["rows"]) and len(wr) == EXPECTED):
        raise CheckFailed("name mismatch between weekly and season tables")
    if G == base:
        rows = [dict(name=r["name"], pts=r["pts"] + wr[r["name"]]["pts"], W=r["W"] + wr[r["name"]]["W"],
                     L=r["L"] + D - wr[r["name"]]["W"], yr=r["rank"]) for r in s["rows"]]
        label = f"Through Week {wk-1}" if DA == 0 else (f"Through Week {wk}" if DA == N else f"Live: Week {wk} so far ({DA} of {N} games)")
    elif G == base + D:
        rows = [dict(name=r["name"], pts=r["pts"], W=r["W"], L=r["L"], yr=r["rank"]) for r in s["rows"]]
        label = f"Through Week {wk}" if DA == N else f"Live: Week {wk} so far ({DA} of {N} games)"
    elif base < G < base + D and all(r.get("pk") for r in w["rows"]):
        # Yahoo has taken in only the first (G - base) decided games, in kickoff order
        # (the order of the group-picks table): add the rest from each entry's picks.
        dec = [i for i, g in enumerate(w["games"]) if g["winner"] and g["winner"] != TIE]
        missing = dec[G - base:]
        rows = []
        for r in s["rows"]:
            pts, W, L = r["pts"], r["W"], r["L"]
            for i in missing:
                m = PICK.match(wr[r["name"]]["pk"][i])
                if m and m[1] == w["games"][i]["winner"]:
                    pts += int(m[2]); W += 1
                else:
                    L += 1
            rows.append(dict(name=r["name"], pts=pts, W=W, L=L, yr=r["rank"]))
        label = f"Through Week {wk}" if DA == N else f"Live: Week {wk} so far ({DA} of {N} games)"
    else:
        rows = [dict(name=r["name"], pts=r["pts"], W=r["W"], L=r["L"], yr=r["rank"]) for r in s["rows"]]
        label = f"Week {wk} in progress (Yahoo)"
    rows.sort(key=lambda r: (-r["pts"], r["yr"]))
    # Rank at the end of last week, for the movement arrows ("pr"). While Yahoo's
    # table has not yet taken in this week, its order is exactly that. Once it
    # has, keep what was saved earlier this week. Before any game of the week is
    # decided, keep showing last week's movement if it was saved.
    prev_pr = {r["name"]: r["pr"] for r in prev.get("rows", []) if "pr" in r}
    yahoo_pr = {r["name"]: i + 1 for i, r in enumerate(sorted(s["rows"], key=lambda r: (-r["pts"], r["rank"])))}
    pr, pr_week = None, None
    if G == base and D == 0 and prev_pr and prev.get("prWeek") == wk - 1:
        pr, pr_week = prev_pr, wk - 1
    elif G == base:
        pr, pr_week = yahoo_pr, wk
    elif prev.get("week") == wk and prev_pr:
        pr, pr_week = prev_pr, prev.get("prWeek", wk)
    elif G == base + D:
        # Yahoo already counts this week and nothing was saved earlier: take this
        # week's points back off to get last week's order (ties by Yahoo's order).
        before = sorted(s["rows"], key=lambda r: (-(r["pts"] - wr[r["name"]]["pts"]), r["rank"]))
        pr, pr_week = {r["name"]: i + 1 for i, r in enumerate(before)}, wk
    out = []
    for i, r in enumerate(rows):
        o = dict(rank=i + 1, name=r["name"], pts=r["pts"], W=r["W"], L=r["L"])
        if pr and r["name"] in pr:
            o["pr"] = pr[r["name"]]
        out.append(o)
    res = {"label": label, "week": wk, "baseGames": base, "yahooGames": G,
           "games": base + D if G in (base, base + D) or (base < G < base + D and all(r.get("pk") for r in w["rows"])) else G,
           "updatedAt": now, "rows": out}
    if pr:
        res["prWeek"] = pr_week
    return res


def build_winnings(data, prev):
    weeks = [x for x in prev.get("weeks", []) if x.get("week") != data["week"]]
    ties = sum(1 for g in data["games"] if g["winner"] == TIE)
    entry = {"week": data["week"], "games": len(data["games"]) - ties,   # games with a winner: wins = games - losses
             "rows": [dict({"name": r["name"], "L": r["L"], "pts": r["pts"]}, **({"p": r["p"]} if "p" in r else {}))
                      for r in data["rows"]]}
    if all("p" in r for r in data["rows"]):
        entry["gm"] = [[g["fav"], g["dog"], g["winner"], g["favN"], g["dogN"]] for g in data["games"]]
    if ties:
        entry["ties"] = ties
    weeks.append(entry)
    weeks.sort(key=lambda x: x["week"])
    return {"updatedAt": data["updatedAt"], "weeks": weeks}


def read_json(name):
    try:
        return json.loads((ROOT / name).read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_if_changed(name, obj):
    """Write obj unless only updatedAt differs from what is there. Returns True if written."""
    old = read_json(name)
    strip = lambda o: {k: v for k, v in o.items() if k != "updatedAt"} if isinstance(o, dict) else o
    if old and strip(old) == strip(obj):
        return False
    (ROOT / name).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return True


def main():
    now_ct = dt.datetime.now(CT)
    if now_ct.date() > LAST_DAY and not os.environ.get("IGNORE_LAST_DAY"):
        print(f"Season over (after {LAST_DAY}); nothing to do.")
        return 0
    now = now_ct.replace(microsecond=0).isoformat()

    from playwright.sync_api import sync_playwright
    problems = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/131.0.0.0 Safari/537.36",
            viewport={"width": 1400, "height": 1000}, locale="en-US", timezone_id="America/Chicago")
        cookies_raw = os.environ.get("YAHOO_COOKIES", "")
        if cookies_raw:
            ctx.add_cookies(load_cookies(cookies_raw))
        elif not GROUP_URL.startswith("file:"):
            print("::notice::YAHOO_COOKIES secret is not set yet, so there is nothing to do. See AUTOMATION.md.")
            browser.close()
            return 0
        page = ctx.new_page()

        w = read_table(page, GROUP_URL, JS_WEEKLY, weekly_gate)   # raises if the weekly check fails
        for i in mark_ties(w, now_ct.date()):
            print(f"Tie: {w['games'][i]['fav']}-{w['games'][i]['dog']} (ESPN final, equal scores)")
        data = build_data(w, now)
        season = None
        try:
            s = read_table(page, OVERVIEW_URL, JS_SEASON, season_gate)
            season = merge_season(w, s, read_json("overall.json"), now)
        except CheckFailed as e:
            problems.append(f"Season table skipped: {e}")
        browser.close()

    changed = []
    if write_if_changed("standings.json", data):
        changed.append("standings.json")
    if season and write_if_changed("overall.json", season):
        changed.append("overall.json")
    if data["games"] and all(g["winner"] for g in data["games"]):
        if write_if_changed("winnings.json", build_winnings(data, read_json("winnings.json"))):
            changed.append("winnings.json")

    done = sum(1 for g in data["games"] if g["winner"])
    print(f"Week {data['week']}: {done} of {len(data['games'])} games decided; "
          f"leader {data['rows'][0]['name']} ({data['rows'][0]['L']} L, {data['rows'][0]['pts']} pts)")
    if season:
        print(f"Season: {season['label']}")
    print("Changed: " + (", ".join(changed) if changed else "nothing"))
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a") as f:
            f.write(f"week={data['week']}\nupdated_at={now}\nchanged={' '.join(changed)}\n")
    for msg in problems:
        print("::warning::" + msg)
    return 1 if problems else 0


def cli(argv):
    """Helpers so the Claude routine runs exactly this code:
      --js weekly|season         print the table reader to run in the browser
      --build OUTDIR WEEKLY_RAW SEASON_RAW|- PREV_OVERALL|- PREV_WINNINGS|-
                                 write DATA.json, SEASON.json (if the season table
                                 passed) and WINNINGS.json (if the week is final)"""
    if argv[0] == "--js":
        print({"weekly": JS_WEEKLY, "season": JS_SEASON}[argv[1]])
        return 0
    out, wf, sf, pf, wnf = Path(argv[1]), argv[2], argv[3], argv[4], argv[5]
    rd = lambda f: {} if f == "-" else json.loads(Path(f).read_text(encoding="utf-8"))
    w = rd(wf)
    errs = weekly_gate(w)
    if errs:
        raise CheckFailed("; ".join(map(str, errs)))
    mark_ties(w, dt.datetime.now(CT).date())
    now = dt.datetime.now(CT).replace(microsecond=0).isoformat()
    data = build_data(w, now)
    (out / "DATA.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    made = ["DATA.json"]
    rc = 0
    if sf != "-":
        try:
            s = rd(sf)
            errs = season_gate(s)
            if errs:
                raise CheckFailed("; ".join(map(str, errs)))
            season = merge_season(w, s, rd(pf), now)
            (out / "SEASON.json").write_text(json.dumps(season, ensure_ascii=False), encoding="utf-8")
            made.append("SEASON.json (" + season["label"] + ")")
        except CheckFailed as e:
            print(f"SEASON FAILED: {e}")
            rc = 3
    if data["games"] and all(g["winner"] for g in data["games"]):
        (out / "WINNINGS.json").write_text(json.dumps(build_winnings(data, rd(wnf)), ensure_ascii=False), encoding="utf-8")
        made.append("WINNINGS.json")
    print("Wrote: " + ", ".join(made))
    return rc


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("--js", "--build"):
        try:
            sys.exit(cli(sys.argv[1:]))
        except CheckFailed as e:
            print(f"CHECK FAILED, nothing written: {e}")
            sys.exit(1)
    try:
        sys.exit(main())
    except SignInNeeded as e:
        print(f"::error::Yahoo sign-in needed: {e}. Re-export your Yahoo cookies into the YAHOO_COOKIES secret.")
        sys.exit(2)
    except CheckFailed as e:
        print(f"::error::Standings check failed, nothing written: {e}")
        sys.exit(1)
