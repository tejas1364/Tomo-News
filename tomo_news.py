#!/usr/bin/env python3
"""
Tomo News — a self-hosted daily news brief.

Gathers today's headlines from RSS/Atom feeds, plus live market quotes and the
official NYT Wordle answer, asks an LLM to select and summarize the most
significant stories into clean sections, renders a newspaper-style web page
(with client-side, location-aware weather and a playable Wordle clone), and
deploys it to Vercel. Optionally pings a webhook when a new edition is published.

Design goals:
  * Pure Python standard library — no pip dependencies.
  * Config-driven — feeds, sections, location, markets, quotes, and the LLM
    provider all live in config.json. No code edits to retarget it.
  * Safe by construction — untrusted feed text is HTML-escaped, links are
    scheme-checked, the LLM call runs with tools disabled, and secrets come from
    the environment (.env), never from tracked config.

Run:
    python3 tomo_news.py            # build + deploy today's edition
    python3 tomo_news.py --dry-run  # build the page locally, do not deploy
"""

import os
import re
import sys
import json
import time
import base64
import shutil
import tempfile
import subprocess
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config.json"
ENV_FILE = ROOT / ".env"
DEFAULT_OUTPUT_DIR = ROOT / "site"

UA = {"User-Agent": "tomo-news/1.0 (+https://github.com/)"}
PER_SECTION_CAP = 14          # candidates gathered per section before the LLM picks


# --------------------------------------------------------------- config ---
def load_env():
    """Load KEY=VALUE lines from .env into os.environ (real env wins)."""
    try:
        if not ENV_FILE.exists():
            return
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k:
                os.environ.setdefault(k, v)
    except Exception:
        pass


def load_config():
    if not CONFIG_FILE.exists():
        sys.exit("config.json not found — copy config.example.json to config.json")
    return json.loads(CONFIG_FILE.read_text())


# ------------------------------------------------------------- helpers ---
def _esc(t) -> str:
    return (str(t).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _entry_field(entry, name: str) -> str:
    for child in entry:
        if _local(child.tag) != name:
            continue
        txt = (child.text or "").strip()
        if txt:
            return txt
        href = child.get("href")
        if href:
            return href.strip()
    return ""


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", t.lower()).strip()[:60]


_TRACKING = re.compile(r"^(at_|utm_|ocid$|cmp$|cmpid$|ito$|ns_|fbclid$|gclid$|mc_|spm$|ref$|ref_src$)", re.I)


def _clean_url(url: str) -> str:
    try:
        from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
        s = urlsplit(url)
        if not s.query:
            return url
        kept = [(k, v) for k, v in parse_qsl(s.query, keep_blank_values=True)
                if not _TRACKING.match(k)]
        return urlunsplit((s.scheme, s.netloc, s.path, urlencode(kept), s.fragment))
    except Exception:
        return url


def _split_google_source(title: str, fallback: str):
    if " - " in title:
        head, src = title.rsplit(" - ", 1)
        if 0 < len(src) <= 40:
            return head.strip(), src.strip()
    return title.strip(), fallback


# ------------------------------------------------------------- gather ---
def gather_news(sections):
    """Pull headlines for every configured section. Returns (candidate_text,
    urlmap). candidate_text is grouped per section with [ID] tags; urlmap maps
    each ID to its (cleaned, http-only) article URL."""
    seen, urlmap, parts = set(), {}, []
    for sec in sections:
        prefix, n = sec["prefix"], 0
        rows = []
        for feed in sec.get("feeds", []):
            label, url = feed[0], feed[1]
            try:
                req = urllib.request.Request(url, headers=UA)
                root = ET.fromstring(urllib.request.urlopen(req, timeout=15).read())
            except Exception:
                continue
            for it in [e for e in root.iter() if _local(e.tag) in ("item", "entry")]:
                title = _entry_field(it, "title")
                link = _clean_url(_entry_field(it, "link"))
                if not title or not link.startswith(("http://", "https://")):
                    continue
                src = _entry_field(it, "source") or label
                if label == "Google News":
                    title, src = _split_google_source(title, "Google News")
                key = _norm_title(title)
                if not key or key in seen or n >= PER_SECTION_CAP:
                    continue
                seen.add(key)
                n += 1
                iid = f"{prefix}{n}"
                urlmap[iid] = link
                rows.append(f"[{iid}] {title} [{src}]")
        if rows:
            parts.append(f"{sec['label'].upper()} candidates ({sec.get('topic','')}):\n"
                         + "\n".join(rows))
    return ("\n\n".join(parts), urlmap)


def gather_markets(symbols):
    """Day-over-day quotes from Stooq daily CSV. Per-symbol best-effort."""
    out = []
    for sym, label in symbols:
        try:
            url = f"https://stooq.com/q/d/l/?s={sym}&i=d"
            raw = urllib.request.urlopen(urllib.request.Request(url, headers=UA),
                                         timeout=12).read().decode("utf-8", "ignore")
            rows = [r for r in raw.strip().splitlines()
                    if r and not r.lower().startswith("date")]
            if len(rows) < 2:
                continue
            closes = [float(r.split(",")[4]) for r in rows[-2:]]
            if closes[0] <= 0:
                continue
            out.append({"label": label, "price": closes[1],
                        "pct": (closes[1] - closes[0]) / closes[0] * 100})
        except Exception:
            continue
    return out


def gather_wordle():
    """Today's official NYT Wordle solution -> (word, True), else (fallback, False)."""
    fallback = ["crane", "slate", "pride", "ghost", "lunar", "vivid", "quilt",
                "mango", "brisk", "ocean", "flair", "trove"]
    try:
        d = time.strftime("%Y-%m-%d")
        url = f"https://www.nytimes.com/svc/wordle/v2/{d}.json"
        j = json.loads(urllib.request.urlopen(
            urllib.request.Request(url, headers=UA), timeout=12).read())
        sol = (j.get("solution") or "").strip().lower()
        if len(sol) == 5 and sol.isalpha():
            return sol, True
    except Exception:
        pass
    return fallback[int(time.strftime("%j")) % len(fallback)], False


def pick_quote(quotes):
    q = quotes or [["The secret of getting ahead is getting started.", "Mark Twain"]]
    return tuple(q[int(time.strftime("%j")) % len(q)])


# --------------------------------------------------------------- LLM ---
def select_stories(cfg, candidates):
    """Ask the configured LLM to select + summarize stories as JSON. The model
    only transforms the provided text; it is given no tools and no web access."""
    sections = cfg["sections"]
    spec = "; ".join(f"{s['label']} = {s.get('topic','')}" for s in sections)
    counts = ", ".join(f"{s['count']} {s['label']}" for s in sections)
    keys = ", ".join(s["key"] for s in sections)
    schema_secs = ",\n    ".join(f'"{s["key"]}": [ {{"id":"{s["prefix"]}1",'
                                 '"headline":"...","source":"...","why":"..."}} ]'
                                 for s in sections)
    prompt = (
        "You are an editor assembling today's news brief. Below are real, current "
        "candidate headlines gathered from RSS feeds, grouped by topic and tagged "
        "with IDs like [T1]. Use ONLY these headlines; do not invent stories and do "
        "not use any tools.\n\n"
        f"Route each chosen story to the right section by what it is ABOUT ({spec}). "
        "The ID prefix is only a hint about which feed it came from; classify by the "
        "story's primary subject and never place the same story in two sections.\n\n"
        f"Select exactly: {counts} (fewer only if a section lacks good candidates). "
        "Deduplicate overlapping stories. Keep each story's exact ID.\n\n"
        "Respond with ONLY a single JSON object, no prose or code fences:\n"
        "{\n"
        '  "date": "<today, e.g. Wednesday, Jun 3>",\n'
        '  "top_story": "<the single biggest story in <=110 chars, no source name>",\n'
        '  "takeaway": "<1-2 sentences on the day\'s biggest themes>",\n'
        "  \"sections\": {\n    " + schema_secs + "\n  }\n}\n"
        f"(Section keys must be exactly: {keys}.) The \"why\" is your own one-sentence "
        "inference from the headline. Output ONLY the JSON.\n\n"
        "=== CANDIDATE HEADLINES ===\n" + candidates
    )
    provider = cfg.get("llm", {}).get("provider", "anthropic_api")
    raw = (_llm_claude_cli(cfg, prompt) if provider == "claude_cli"
           else _llm_anthropic_api(cfg, prompt))
    return _parse_json(raw)


def _llm_anthropic_api(cfg, prompt):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        sys.exit("ANTHROPIC_API_KEY not set (put it in .env)")
    llm = cfg.get("llm", {})
    body = json.dumps({
        "model": llm.get("model", "claude-sonnet-4-5"),
        "max_tokens": llm.get("max_tokens", 2000),
        "messages": [{"role": "user", "content": prompt}],
    }).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body,
        headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                 "content-type": "application/json"}, method="POST")
    try:
        resp = json.loads(urllib.request.urlopen(req, timeout=120).read())
        return "".join(b.get("text", "") for b in resp.get("content", []))
    except urllib.error.HTTPError as e:
        sys.exit(f"Anthropic API {e.code}: {e.read().decode('utf-8','ignore')[:300]}")


def _llm_claude_cli(cfg, prompt):
    """Alternative: the Claude Code CLI. Runs with all tools disabled in a
    throwaway dir so untrusted feed text can't trigger file/shell access."""
    bin_ = cfg.get("llm", {}).get("claude_bin", "claude")
    work = tempfile.mkdtemp(prefix="tomo-news-")
    try:
        res = subprocess.run(
            [bin_, "-p", prompt, "--disallowedTools",
             "Bash Edit Write MultiEdit Read NotebookEdit WebFetch WebSearch Task Glob Grep"],
            capture_output=True, text=True, timeout=600, cwd=work)
        return res.stdout or ""
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _parse_json(raw):
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.DOTALL).strip()
    try:
        return json.loads(s)
    except Exception:
        m = re.search(r"\{.*\}", s, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                pass
    return None


# ------------------------------------------------------------- render ---
def _fmt_price(p):
    return f"{p:,.0f}" if p >= 1000 else f"{p:,.2f}"


GAME_BLOCK = '''<section class="sec game">
<h2>Daily Word</h2>
<div id="wq-board" class="wq-board"></div>
<div id="wq-msg" class="wq-msg"></div>
<div id="wq-kb" class="wq-kb"></div>
<p class="wq-note">__NOTE__</p>
<style>
.game .wq-board{display:grid;grid-template-rows:repeat(6,1fr);gap:5px;width:206px;margin:2px auto 10px}
.game .wq-row{display:grid;grid-template-columns:repeat(5,1fr);gap:5px}
.game .wq-tile{width:36px;height:36px;border:1.5px solid #c9bca0;display:flex;align-items:center;justify-content:center;font-family:'Playfair Display',serif;font-weight:700;font-size:21px;text-transform:uppercase;background:#fbf7ec;color:#211d17}
.game .wq-tile.filled{border-color:#7a6f56}
.game .wq-tile.correct{background:#1f6b3a;border-color:#1f6b3a;color:#fff}
.game .wq-tile.present{background:#c89b3c;border-color:#c89b3c;color:#fff}
.game .wq-tile.absent{background:#b3a994;border-color:#b3a994;color:#fff}
.game .wq-msg{text-align:center;font-size:13px;font-weight:700;color:#9a3324;min-height:18px;margin:0 0 8px}
.game .wq-kb{display:flex;flex-direction:column;gap:5px;align-items:center}
.game .wq-kb .kr{display:flex;gap:4px;justify-content:center}
.game .wq-key{font-family:inherit;font-size:12px;font-weight:700;text-transform:uppercase;background:#e9e2d0;border:1px solid #b3a994;border-radius:4px;padding:9px 7px;min-width:22px;cursor:pointer;color:#211d17}
.game .wq-key.wide{min-width:42px;font-size:10px}
.game .wq-key.correct{background:#1f6b3a;color:#fff;border-color:#1f6b3a}
.game .wq-key.present{background:#c89b3c;color:#fff;border-color:#c89b3c}
.game .wq-key.absent{background:#b3a994;color:#fff;border-color:#b3a994}
.game .wq-note{text-align:center;font-size:11px;color:#8a7f66;margin:10px 0 0;font-style:italic}
</style>
<script>
(function(){
var ANSWER=atob("__ANSWER_B64__").toLowerCase();
var ROWS=6,COLS=5,row=0,col=0,done=false,grid=[],keyState={};
var board=document.getElementById('wq-board');
for(var r=0;r<ROWS;r++){var rd=document.createElement('div');rd.className='wq-row';grid[r]=[];for(var c=0;c<COLS;c++){var t=document.createElement('div');t.className='wq-tile';rd.appendChild(t);grid[r][c]=t;}board.appendChild(rd);}
var msg=document.getElementById('wq-msg'),kb=document.getElementById('wq-kb');
["qwertyuiop","asdfghjkl","#zxcvbnm<"].forEach(function(rs){var kr=document.createElement('div');kr.className='kr';rs.split('').forEach(function(ch){var k=document.createElement('button');k.className='wq-key';var label=ch;if(ch=='#'){label='enter';k.className+=' wide';}else if(ch=='<'){label='del';k.className+=' wide';}k.textContent=label;k.setAttribute('data-k',ch);k.onclick=function(){press(ch);};kr.appendChild(k);});kb.appendChild(kr);});
function setMsg(m){msg.textContent=m||'';}
function press(ch){if(done)return;if(ch=='#'){submit();}else if(ch=='<'){if(col>0){col--;grid[row][col].textContent='';grid[row][col].classList.remove('filled');}setMsg('');}else if(/^[a-z]$/.test(ch)){if(col<COLS){grid[row][col].textContent=ch;grid[row][col].classList.add('filled');col++;}}}
function submit(){if(col<COLS){setMsg('Need 5 letters');return;}var guess='';for(var c=0;c<COLS;c++)guess+=grid[row][c].textContent;guess=guess.toLowerCase();var ans=ANSWER.split(''),res=[];for(var c=0;c<COLS;c++)res[c]='absent';for(var c=0;c<COLS;c++){if(guess[c]===ans[c]){res[c]='correct';ans[c]=null;}}for(var c=0;c<COLS;c++){if(res[c]==='correct')continue;var idx=ans.indexOf(guess[c]);if(idx>-1){res[c]='present';ans[idx]=null;}}for(var c=0;c<COLS;c++){grid[row][c].classList.add(res[c]);var kk=kb.querySelector('[data-k="'+guess[c]+'"]');if(kk){var cur=keyState[guess[c]];if(res[c]==='correct'||(res[c]==='present'&&cur!=='correct')||(res[c]==='absent'&&!cur)){keyState[guess[c]]=res[c];kk.classList.remove('correct','present','absent');kk.classList.add(res[c]);}}}
if(guess===ANSWER){done=true;setMsg('Solved in '+(row+1)+'/6');return;}row++;col=0;if(row>=ROWS){done=true;setMsg('It was '+ANSWER.toUpperCase());}}
document.addEventListener('keydown',function(e){if(e.key==='Enter')press('#');else if(e.key==='Backspace')press('<');else if(/^[a-zA-Z]$/.test(e.key))press(e.key.toLowerCase());});
})();
</script>
</section>'''


WEATHER_JS = '''<script>
(function(){
var FB={lat:__FB_LAT__,lon:__FB_LON__,name:"__FB_NAME__"};
var elW=document.getElementById('tomo-wx'),elL=document.getElementById('tomo-loc');
function deg(t){return Math.round(t)+'°';}
function paint(txt,city){if(elW)elW.textContent=txt;if(city&&elL)elL.textContent=city;}
function nws(lat,lon){
  return fetch('https://api.weather.gov/points/'+lat.toFixed(4)+','+lon.toFixed(4))
   .then(function(r){if(!r.ok)throw 0;return r.json();})
   .then(function(j){
     var fc=j.properties.forecast, rl=j.properties.relativeLocation;
     var city=(rl&&rl.properties)?rl.properties.city:null;
     return fetch(fc).then(function(r){if(!r.ok)throw 0;return r.json();}).then(function(f){
       var ps=(f.properties&&f.properties.periods)||[],hi=null,lo=null,near=ps[0]||{};
       for(var i=0;i<Math.min(4,ps.length);i++){
         if(ps[i].isDaytime&&hi===null)hi=ps[i].temperature;
         if(!ps[i].isDaytime&&lo===null)lo=ps[i].temperature;
       }
       if(hi===null)hi=near.temperature;
       var sf=near.shortForecast||'';
       var pop=(near.probabilityOfPrecipitation&&near.probabilityOfPrecipitation.value)||0;
       var rain=pop>=30||/rain|shower|storm|thunder|drizzle/i.test(sf);
       var tail=rain?(', rain likely'+(pop?' ('+pop+'%)':'')):(sf?', '+sf.toLowerCase():'');
       var txt=(hi!=null?deg(hi):'—')+(lo!=null?' / '+deg(lo):'')+tail;
       return {txt:txt,city:city};
     });
   });
}
function go(lat,lon,isFB){
  nws(lat,lon).then(function(o){paint(o.txt,isFB?FB.name:o.city);})
   .catch(function(){ if(!isFB){ nws(FB.lat,FB.lon).then(function(o){paint(o.txt,FB.name);}).catch(function(){}); } });
}
if(navigator.geolocation){
  navigator.geolocation.getCurrentPosition(
    function(p){go(p.coords.latitude,p.coords.longitude,false);},
    function(){go(FB.lat,FB.lon,true);},
    {timeout:6000,maximumAge:1800000});
}else{ go(FB.lat,FB.lon,true); }
})();
</script>'''


def render_html(cfg, data, urlmap, markets, quote, wordle):
    masthead = _esc(cfg.get("masthead", "The Daily Brief"))
    motto = _esc(cfg.get("motto", ""))
    fb = cfg.get("weather", {}).get("fallback", {"lat": 38.8951, "lon": -77.0364, "name": "Washington"})
    date = _esc(data.get("date") or time.strftime("%A, %b %-d"))
    qtext, qauthor = quote
    sections = data.get("sections", {})
    label_by_key = {s["key"]: s["label"] for s in cfg["sections"]}

    blocks = []
    for sec in cfg["sections"]:
        items = sections.get(sec["key"]) or []
        if not items:
            continue
        rows = []
        for it in items:
            url = urlmap.get(it.get("id", ""), "")
            headline = _esc(it.get("headline", ""))
            safe_url = url if url.startswith(("http://", "https://")) else ""
            head = (f'<a href="{_esc(safe_url)}" rel="noopener noreferrer">{headline}</a>'
                    if safe_url else headline)
            rows.append(f'<div class="story"><p class="hl">{head}</p>'
                        f'<p class="dek"><span class="src">{_esc(it.get("source",""))}</span> '
                        f'&mdash; {_esc(it.get("why",""))}</p></div>')
        blocks.append(f'<section class="sec"><h2>{_esc(label_by_key[sec["key"]])}</h2>'
                      + "".join(rows) + "</section>")

    if wordle:
        b64 = base64.b64encode(wordle[0].encode()).decode()
        note = ("Same answer as today's NYT Wordle. Type or tap." if wordle[1]
                else "Today's word. Type or tap.")
        blocks.append(GAME_BLOCK.replace("__ANSWER_B64__", b64).replace("__NOTE__", note))

    mk_html = ""
    if markets:
        cells = []
        for m in markets:
            cls = "up" if m["pct"] >= 0 else "down"
            arrow = "&#9650;" if m["pct"] >= 0 else "&#9660;"
            cells.append(f'<span class="mq">{_esc(m["label"])} <b>{_fmt_price(m["price"])}</b> '
                         f'<span class="{cls}">{arrow}{abs(m["pct"]):.1f}%</span></span>')
        mk_html = ('<div class="ticker"><span class="lbl">Markets &middot; last close</span>'
                   + "".join(cells) + "</div>")

    weather_js = (WEATHER_JS.replace("__FB_LAT__", str(fb["lat"]))
                  .replace("__FB_LON__", str(fb["lon"]))
                  .replace("__FB_NAME__", _esc(fb["name"])))
    takeaway = _esc(data.get("takeaway", ""))

    return f"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>{masthead} — {date}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Playfair+Display:ital,wght@0,700;0,900;1,700&family=PT+Serif:ital,wght@0,400;0,700;1,400;1,700&display=swap" rel="stylesheet">
<style>
:root{{color-scheme:light}}
*{{box-sizing:border-box}}
html,body{{margin:0}}
body{{background:#fbf7ec;color:#211d17;font-family:'PT Serif',Georgia,'Times New Roman',serif;line-height:1.62;-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}}
.paper{{background:#fbf7ec;min-height:100vh;padding:0 18px 56px}}
.mast{{text-align:center;padding:22px 0 10px;border-bottom:4px double #211d17}}
.mast h1{{font-family:'Playfair Display',serif;font-weight:900;font-size:40px;line-height:.98;margin:0;letter-spacing:-.5px}}
.mast .motto{{font-style:italic;font-size:14px;color:#7a6f56;margin:7px 0 0}}
.dateline{{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px 14px;font-size:11.5px;text-transform:uppercase;letter-spacing:.11em;color:#5b5240;border-bottom:1px solid #211d17;padding:7px 0;margin:0 0 22px}}
.wx{{color:#9a3324;font-weight:700}}
.ticker{{font-size:12.5px;border-bottom:1px solid #c9bca0;padding:0 0 10px;margin:0 0 22px;display:flex;flex-wrap:wrap;gap:5px 16px;align-items:baseline}}
.ticker .lbl{{text-transform:uppercase;letter-spacing:.12em;font-size:10.5px;color:#7a6f56;font-weight:700}}
.ticker .mq{{color:#433d30}} .ticker b{{font-weight:700}}
.up{{color:#1f6b3a;font-weight:700}} .down{{color:#9a3324;font-weight:700}}
.lead{{font-size:17px;margin:0 0 24px}}
.lead::first-letter{{font-family:'Playfair Display',serif;font-weight:900;font-size:58px;float:left;line-height:.74;padding:8px 9px 0 0;color:#9a3324}}
.pq{{border-top:2px solid #211d17;border-bottom:2px solid #211d17;padding:15px 8px;margin:0 0 26px;text-align:center}}
.pq .q{{font-family:'Playfair Display',serif;font-style:italic;font-size:21px;line-height:1.3;margin:0}}
.pq .a{{font-size:11.5px;text-transform:uppercase;letter-spacing:.13em;color:#7a6f56;margin:9px 0 0}}
.sec{{margin:0 0 24px;break-inside:avoid}}
.sec h2{{font-family:'Playfair Display',serif;font-weight:700;font-size:13px;text-transform:uppercase;letter-spacing:.2em;text-align:center;color:#9a3324;border-bottom:1px solid #211d17;padding-bottom:6px;margin:0 0 14px}}
.story{{margin:0 0 16px}} .story:last-child{{margin-bottom:0}}
.hl{{font-weight:700;font-size:18px;line-height:1.24;margin:0}}
.hl a{{color:#211d17;text-decoration:none}} .hl a:hover{{text-decoration:underline}}
.dek{{font-size:14px;color:#433d30;margin:5px 0 0;line-height:1.5}}
.src{{font-style:italic;font-weight:700;color:#8a5a2b}}
footer{{text-align:center;font-size:11px;text-transform:uppercase;letter-spacing:.13em;color:#8a7f66;border-top:4px double #211d17;padding-top:16px;margin-top:30px}}
@media (min-width:760px){{
body{{background:#e3dac4;padding:30px 0}}
.paper{{max-width:1060px;margin:0 auto;min-height:auto;padding:8px 60px 80px;box-shadow:0 3px 34px rgba(0,0,0,.16)}}
.mast{{padding:30px 0 12px}} .mast h1{{font-size:68px}} .mast .motto{{font-size:16px}}
.lead{{font-size:19px;text-align:justify}} .lead::first-letter{{font-size:72px}}
.pq{{margin:0 0 30px}} .pq .q{{font-size:25px}}
.sections{{display:grid;grid-template-columns:1fr 1fr;column-gap:48px;background:linear-gradient(#c9bca0,#c9bca0) 50% 0/1px 100% no-repeat}}
}}
</style></head>
<body><div class="paper">
<header class="mast"><h1>{masthead}</h1>{f'<p class="motto">&ldquo;{motto}&rdquo;</p>' if motto else ''}</header>
<div class="dateline"><span>{date} &middot; <span id="tomo-loc">{_esc(fb["name"])}</span> Edition</span><span class="wx" id="tomo-wx">local weather&hellip;</span></div>
{mk_html}
<p class="lead">{takeaway}</p>
<div class="pq"><p class="q">&ldquo;{_esc(qtext)}&rdquo;</p><p class="a">— {_esc(qauthor)}</p></div>
<div class="sections">{''.join(blocks)}</div>
<footer>Generated by Tomo News &middot; sources linked inline &middot; a fresh edition each day</footer>
</div>{weather_js}</body></html>"""


# ------------------------------------------------------------- deploy ---
def deploy_to_vercel(cfg, html):
    """Deploy the page to Vercel via the REST API (no CLI needed). Returns the
    configured production URL on success, else None."""
    token = os.environ.get("VERCEL_TOKEN")
    vc = cfg.get("vercel", {})
    if not token:
        print("VERCEL_TOKEN not set (.env) — skipping deploy", file=sys.stderr)
        return None
    payload = {
        "name": vc.get("project", "tomo-news"),
        "files": [{"file": "index.html", "data": html}],
        "projectSettings": {"framework": None},
        "target": "production",
    }
    api = "https://api.vercel.com/v13/deployments"
    if vc.get("team_id"):
        api += "?teamId=" + vc["team_id"]
    req = urllib.request.Request(
        api, data=json.dumps(payload).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        method="POST")
    try:
        body = json.loads(urllib.request.urlopen(req, timeout=60).read())
    except urllib.error.HTTPError as e:
        print(f"Vercel API {e.code}: {e.read().decode('utf-8','ignore')[:300]}", file=sys.stderr)
        return None
    except Exception as e:
        print(f"Vercel API error: {e}", file=sys.stderr)
        return None
    return vc.get("url") or (("https://" + body["url"]) if body.get("url") else None)


def notify(cfg, url, data):
    """Optional: announce a new edition. Supports Telegram (so you can receive
    the brief as a text — see hotline.py) and/or a generic JSON webhook
    (Slack/Discord/custom). Both are optional and independent."""
    if not url:
        return
    n = cfg.get("notify", {})
    text = f"Today's brief is ready: {data.get('top_story','')}\n{url}"

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = (n.get("telegram") or {}).get("chat_id") or os.environ.get("NOTIFY_TELEGRAM_CHAT_ID")
    if token and chat:
        try:
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=json.dumps({"chat_id": chat, "text": text}).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=15)
        except Exception as e:
            print(f"telegram notify failed: {e}", file=sys.stderr)

    hook = n.get("webhook_url") or os.environ.get("NOTIFY_WEBHOOK")
    if hook:
        try:
            req = urllib.request.Request(
                hook, data=json.dumps({"text": text}).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=15)
        except Exception as e:
            print(f"webhook notify failed: {e}", file=sys.stderr)


# --------------------------------------------------------------- main ---
def main():
    load_env()
    cfg = load_config()
    dry = "--dry-run" in sys.argv

    candidates, urlmap = gather_news(cfg["sections"])
    if not candidates:
        sys.exit("No headlines gathered — check your feeds / network.")
    markets = gather_markets(cfg.get("markets", []))
    wordle = gather_wordle() if cfg.get("wordle", True) else None
    quote = pick_quote(cfg.get("quotes"))

    data = select_stories(cfg, candidates)
    if not data or not data.get("sections"):
        sys.exit("LLM did not return usable JSON.")

    html = render_html(cfg, data, urlmap, markets, quote, wordle)
    out_dir = Path(cfg.get("output_dir") or DEFAULT_OUTPUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "index.html").write_text(html)
    print(f"Wrote {out_dir/'index.html'} ({len(html)} bytes)")

    if dry:
        print("Dry run — not deploying.")
        return
    url = deploy_to_vercel(cfg, html)
    if url:
        print(f"Published: {url}")
        notify(cfg, url, data)


if __name__ == "__main__":
    main()
