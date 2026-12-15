"""Read one of my Yahoo fantasy leagues (read-only) and save what it shows, encrypted.

Signs in with the YAHOO_COOKIES secret, finds the league whose name contains
LEAGUE_QUERY on the Yahoo Fantasy home page, and saves the visible text of its
main pages. The repository is public, so the result is encrypted for
LEAGUE_PUBKEY (base64 PEM RSA public key) before it leaves the job: AES-256 for
the text, RSA-OAEP for the AES key. Nothing is printed except counts.
Never clicks anything or changes anything on Yahoo.
"""
import base64, json, os, re, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from update_standings import load_cookies, SignInNeeded

QUERY = os.environ.get("LEAGUE_QUERY", "").strip().lower()
OUT = Path(os.environ.get("OUT_DIR", "league_out"))
HOMES = ["https://football.fantasysports.yahoo.com/", "https://sports.yahoo.com/fantasy/"]


def text(page):
    return page.inner_text("body")[:60000]


STRUCT_JS = r"""() => ({
  forms: [...document.forms].map(f => ({action: f.getAttribute('action'), method: f.method, id: f.id, cls: f.className,
     inputs: [...f.elements].map(e => ({tag: e.tagName, type: e.type, name: e.name, id: e.id,
        value: (e.type === 'hidden' ? '(hidden)' : String(e.value || '').slice(0, 60)),
        text: (e.innerText || '').trim().slice(0, 60),
        options: e.tagName === 'SELECT' ? [...e.options].map(o => o.value + '=' + o.text).slice(0, 40) : undefined}))})).slice(0, 20),
  buttons: [...document.querySelectorAll('button,a.Btn,a[role=button],input[type=submit]')].map(b => ((b.innerText || b.value || '').trim().slice(0, 40)) + ' | ' + (b.getAttribute('href') || b.getAttribute('data-target') || b.className || '').slice(0, 120)).filter(x => x.length > 3).slice(0, 80),
  links: [...document.querySelectorAll('a[href]')].map(a => (a.innerText || '').trim().slice(0, 40) + ' | ' + a.getAttribute('href')).filter(x => /addplayer|dropplayer|editroster|playerswap|\/players\/|swap|lineup|starting/i.test(x)).slice(0, 120)
})"""


def main():
    from playwright.sync_api import sync_playwright
    found = {"query": QUERY, "leagues_on_home": [], "pages": {}}
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                       "Chrome/131.0.0.0 Safari/537.36", locale="en-US", timezone_id="America/Chicago",
                            viewport={"width": 1400, "height": 1000})
        ctx.add_cookies(load_cookies(os.environ["YAHOO_COOKIES"]))
        page = ctx.new_page()
        links = {}
        for home in HOMES:
            page.goto(home, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)
            if "login.yahoo.com" in page.url:
                raise SignInNeeded("not signed in")
            for a in page.query_selector_all("a[href]"):
                href = a.get_attribute("href") or ""
                t = (a.inner_text() or "").strip()
                if re.search(r"fantasysports\.yahoo\.com/(f1|nfl|pickem|b1|hockey|nba|mlb)/\d+|/f1/\d+$|/f1/\d+/", href) and t:
                    href = href if href.startswith("http") else "https://football.fantasysports.yahoo.com" + href
                    links.setdefault(href.split("?")[0], t)
        found["leagues_on_home"] = [{"name": t, "url": u} for u, t in links.items()]
        match = [u for u, t in links.items() if QUERY and QUERY in t.lower()]
        if QUERY.isdigit():   # a league number: open that football league directly
            match = [f"https://football.fantasysports.yahoo.com/f1/{QUERY}"]
        found["matched"] = match
        if match:
            base = re.match(r"(https://[^/]+/[a-z0-9]+/\d+)", match[0]).group(1)
            extra = [x.strip() for x in os.environ.get("EXTRA_PATHS", "").split(",") if x.strip().startswith("/")]
            pages = [(x, base + x) for x in extra] or [("league_home", base), ("standings", base + "?lhst=stand#lhststand"),
                                                         ("matchups", base + "/matchup"), ("my_team", match[0])]
            for name, url in pages:
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(3500)
                    found["pages"][name] = {"url": page.url.split("?")[0], "title": page.title(), "text": text(page)}
                    if os.environ.get("STRUCTURE"):
                        found["pages"][name]["structure"] = page.evaluate(STRUCT_JS)
                except Exception as e:
                    found["pages"][name] = {"error": type(e).__name__}
        b.close()
    print(f"leagues on home: {len(found['leagues_on_home'])}; matched: {len(found.get('matched', []))}; pages: {len(found['pages'])}")
    return found


def encrypt(data, pub_b64):
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "pub.pem").write_bytes(base64.b64decode(pub_b64))
        (d / "plain.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        key = os.urandom(32).hex()
        (d / "key").write_text(key)
        subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-in", str(d / "plain.json"),
                        "-out", str(OUT / "league.json.enc"), "-pass", f"file:{d / 'key'}"], check=True)
        subprocess.run(["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", str(d / "pub.pem"),
                        "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
                        "-in", str(d / "key"), "-out", str(OUT / "key.enc")], check=True)


if __name__ == "__main__":
    pub = os.environ.get("LEAGUE_PUBKEY", "")
    if not pub or not os.environ.get("YAHOO_COOKIES"):
        print("::error::LEAGUE_PUBKEY input and YAHOO_COOKIES secret are both needed")
        sys.exit(1)
    try:
        data = main()
    except SignInNeeded as e:
        data = {"error": f"Yahoo sign-in needed: {e}"}
        print("::warning::Yahoo sign-in needed")
    encrypt(data, pub)
    # Artifact downloads are not reachable from every reader, so also print the
    # encrypted files (base64) between markers. Without the private key they are noise.
    for f in ("key.enc", "league.json.enc"):
        print(f"-----BEGIN {f}-----")
        enc = base64.b64encode((OUT / f).read_bytes()).decode()
        for i in range(0, len(enc), 4000):
            print(enc[i:i + 4000])
        print(f"-----END {f}-----")
