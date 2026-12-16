#!/usr/bin/env python3
"""Retail sentiment contrarian experiment (PAPER ONLY, no real trades).

Modes:
  python3 run.py morning [--myfxbook-md FILE] [--date YYYY-MM-DD] [--force]
  python3 run.py midday  [--date YYYY-MM-DD]
  python3 run.py evening [--date YYYY-MM-DD]
  python3 run.py export          (rebuild CSV, dashboard.json, dashboard.html)
  python3 run.py test-sources    (live check of every source, writes nothing to the log)

All times are Europe/Moscow (GMT+3).
"""
import argparse, csv, datetime as dt, html, json, os, re, shutil, sys, time
from urllib.parse import quote
from zoneinfo import ZoneInfo
import requests
try:
    import fcntl
except ImportError:  # Windows local runs have no fcntl; the lock only matters on the runner
    fcntl = None

TZ = ZoneInfo("Europe/Moscow")
BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
RAW = os.path.join(BASE, "raw")
DOCS = os.path.join(BASE, "docs")
DB_PATH = os.path.join(DATA, "experiment.json")
ATTEMPTS = os.path.join(DATA, "attempts.jsonl")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
HDR = {"User-Agent": UA, "Accept-Language": "en-GB,en;q=0.9", "Accept": "text/html,application/json,*/*"}

THRESHOLD = 70.0
LATE_AFTER_MIN = 5

INSTR = [
  dict(id="EURUSD", name="EUR/USD", mfx="EURUSD", oanda="EURUSD.pro", ig="https://www.ig.com/uk/forex/markets-forex/eur-usd", sq="EUR/USD", yahoo="EURUSD=X", pip=0.0001, min_win=0.0020, unit="pips", dec=5),
  dict(id="USDJPY", name="USD/JPY", mfx="USDJPY", oanda="USDJPY.pro", ig="https://www.ig.com/uk/forex/markets-forex/usd-jpy", sq="USD/JPY", yahoo="JPY=X", pip=0.01, min_win=0.20, unit="pips", dec=3),
  dict(id="USDCAD", name="USD/CAD", mfx="USDCAD", oanda="USDCAD.pro", ig="https://www.ig.com/uk/forex/markets-forex/usd-cad", sq="USD/CAD", yahoo="CAD=X", pip=0.0001, min_win=0.0020, unit="pips", dec=5),
  dict(id="USDCHF", name="USD/CHF", mfx="USDCHF", oanda="USDCHF.pro", ig="https://www.ig.com/uk/forex/markets-forex/usd-chf", sq="USD/CHF", yahoo="CHF=X", pip=0.0001, min_win=0.0020, unit="pips", dec=5),
  dict(id="GBPUSD", name="GBP/USD", mfx="GBPUSD", oanda="GBPUSD.pro", ig="https://www.ig.com/uk/forex/markets-forex/gbp-usd", sq="GBP/USD", yahoo="GBPUSD=X", pip=0.0001, min_win=0.0020, unit="pips", dec=5),
  dict(id="XAUUSD", name="Gold (XAU/USD)", mfx="XAUUSD", oanda="GOLD.pro", ig="https://www.ig.com/uk/commodities/markets-commodities/gold", sq="XAU/USD", yahoo=None, pip=1.0, min_win=2.00, unit="USD", dec=2),
  dict(id="BTCUSD", name="Bitcoin (BTC/USD)", mfx="BTCUSD", oanda="BTCUSD", ig="https://www.ig.com/uk/forex/markets-forex/bitcoin-1", sq=None, yahoo="BTC-USD", pip=1.0, min_win=200.0, unit="USD", dec=2),
]
BY_ID = {i["id"]: i for i in INSTR}

def now(): return dt.datetime.now(TZ)
def ts(d=None): return (d or now()).strftime("%Y-%m-%d %H:%M:%S GMT+3")

def log_attempt(kind, source, ok, detail):
    os.makedirs(DATA, exist_ok=True)
    with open(ATTEMPTS, "a") as f:
        f.write(json.dumps({"time": ts(), "kind": kind, "source": source, "ok": ok, "detail": str(detail)[:300]}) + "\n")

def get(url, timeout=20):
    return requests.get(url, headers=HDR, timeout=timeout)

def strip_tags(s):
    s = re.sub(r"<script.*?<\/script>|<style.*?</style>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s))

# ---------------- sentiment sources ----------------
def parse_myfxbook(text):
    t = strip_tags(text) if "</td>" in text or "</div>" in text else re.sub(r"\s+", " ", text)
    out = {}
    for i in INSTR:
        m = re.search(r"Positions\s+" + i["mfx"] + r"\s+Short\s+(\d+(?:\.\d+)?)%.*?Long\s+(\d+(?:\.\d+)?)%", t)
        if m:
            short, long_ = float(m.group(1)), float(m.group(2))
            if 95 <= short + long_ <= 105:
                out[i["id"]] = {"long": long_, "short": short}
    for i in INSTR:
        m = re.search(r"\|\s*" + i["mfx"] + r"\s*\|[^\n]*?\|\s*([\d,]+\.\d+)\s*\|\s*Symbol Action", text)
        if m and i["id"] in out:
            out[i["id"]]["price"] = float(m.group(1).replace(",", ""))
    return out

def fetch_myfxbook_api():
    """Myfxbook's own JSON API. Needs MYFXBOOK_EMAIL and MYFXBOOK_PASSWORD in the environment.
    Returns {id: {long, short, lots_long, lots_short, positions_long, positions_short}} or {}."""
    email, pw = os.environ.get("MYFXBOOK_EMAIL"), os.environ.get("MYFXBOOK_PASSWORD")
    if not email or not pw:
        return {}
    try:
        j = get("https://www.myfxbook.com/api/login.json?email=" + quote(email) + "&password=" + quote(pw)).json()
        if j.get("error") or not j.get("session"):
            raise RuntimeError("login failed: " + str(j.get("message"))[:120])
        j2 = get("https://www.myfxbook.com/api/get-community-outlook.json?session=" + quote(j["session"])).json()
        if j2.get("error"):
            raise RuntimeError("outlook failed: " + str(j2.get("message"))[:120])
        out = {}
        for row in (j2.get("symbols") or j2.get("outlook") or []):
            sym = re.sub(r"[^A-Z0-9]", "", str(row.get("symbol", "")).upper())
            i = next((x for x in INSTR if x["mfx"] == sym), None)
            if not i: continue
            lp, sp = row.get("longPercentage"), row.get("shortPercentage")
            if lp is None or sp is None: continue
            rec = {"long": float(lp), "short": float(sp)}
            for src, dst in (("longVolume", "lots_long"), ("shortVolume", "lots_short"),
                             ("longPositions", "positions_long"), ("shortPositions", "positions_short")):
                if row.get(src) is not None: rec[dst] = row[src]
            out[i["id"]] = rec
        if len(out) >= 5:
            log_attempt("sentiment", "myfxbook-api", True, f"{len(out)} instruments")
            return out
        log_attempt("sentiment", "myfxbook-api", False, f"parsed only {len(out)}")
    except Exception as e:
        log_attempt("sentiment", "myfxbook-api", False, e)
    return {}

def fetch_myfxbook(md_file=None, retry_wait=60):
    """Priority: saved markdown file (manual run) -> official Myfxbook API (needs secrets) -> direct HTTP scrape.
    Myfxbook sits behind Cloudflare, so direct HTTP usually gets 403 and the backups (OANDA, IG) decide."""
    if md_file:
        try:
            age = time.time() - os.path.getmtime(md_file)
            txt = open(md_file, encoding="utf-8").read()
            data = parse_myfxbook(txt)
            if age > 15 * 60:
                log_attempt("sentiment", "myfxbook-file", False, f"file too old ({int(age)}s)")
            elif len(data) >= 5:
                log_attempt("sentiment", "myfxbook-file", True, f"{len(data)} instruments")
                return data, "Myfxbook Community Outlook (via WebFetch)", dt.datetime.fromtimestamp(os.path.getmtime(md_file), TZ)
            else:
                log_attempt("sentiment", "myfxbook-file", False, f"parsed only {len(data)}")
        except Exception as e:
            log_attempt("sentiment", "myfxbook-file", False, e)
    api = fetch_myfxbook_api()
    if api:
        return api, "Myfxbook Community Outlook (API)", now()
    for attempt in (1, 2):
        try:
            r = get("https://www.myfxbook.com/community/outlook")
            data = parse_myfxbook(r.text) if r.status_code == 200 else {}
            if len(data) >= 5:
                log_attempt("sentiment", "myfxbook-http", True, f"{len(data)} instruments")
                return data, "Myfxbook Community Outlook (direct HTTP)", now()
            log_attempt("sentiment", "myfxbook-http", False, f"HTTP {r.status_code}, parsed {len(data)}")
        except Exception as e:
            log_attempt("sentiment", "myfxbook-http", False, e)
        if attempt == 1 and retry_wait:
            time.sleep(retry_wait)
    return {}, None, None

def fetch_oanda():
    """OANDA TMS client sentiment. Each row shows a percent, a bar with class 'buying', a bar with class 'selling',
    then a percent. The first percent is the share of client trades that BUY (long)."""
    r = get("https://www.oanda.com/eu-en/market/client-sentiment")
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    out = {}
    for i in INSTR:
        m = re.search(r'<tr data-symbol="' + re.escape(i["oanda"]) + r'".*?</tr>', r.text, re.S)
        if not m: continue
        row = m.group(0)
        b = re.search(r'<span class="mr-3">\s*(\d+(?:\.\d+)?)%\s*</span>\s*<span class="buying', row)
        s = re.search(r'class="selling[^"]*"[^>]*></span>\s*<span class="ml-3">\s*(\d+(?:\.\d+)?)%', row)
        if b and s:
            out[i["id"]] = {"long": float(b.group(1)), "short": float(s.group(1))}
    return out

def fetch_ig_one(i):
    r = get(i["ig"])
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    m = re.search(r"--long-percent:\s*(\d+(?:\.\d+)?)%", r.text)
    if not m:
        m = re.search(r'price-ticket__percent">\s*(\d+(?:\.\d+)?)%\s*</span>\s*of client accounts are\s*<strong>long', r.text)
    if not m:
        raise RuntimeError("no sentiment on page")
    v = float(m.group(1))
    return {"long": v, "short": round(100 - v, 2)}

def fetch_ig(ids=None):
    out, errs = {}, {}
    for i in INSTR:
        if ids and i["id"] not in ids: continue
        for attempt in range(2):
            try:
                out[i["id"]] = fetch_ig_one(i); break
            except Exception as e:
                errs[i["id"]] = str(e); time.sleep(3)
    return out, errs

def fetch_btc_crypto():
    try:
        r = get("https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio?ccy=BTC&period=5m").json()
        ratio = float(r["data"][0][1]); long_ = round(100 * ratio / (1 + ratio), 1)
        return {"long": long_, "short": round(100 - long_, 1)}, "OKX BTC futures long/short account ratio"
    except Exception as e:
        log_attempt("sentiment", "okx", False, e)
    try:
        r = get("https://api.bitget.com/api/v2/mix/market/account-long-short?symbol=BTCUSDT&period=5m").json()
        row = max(r["data"], key=lambda x: int(x["ts"]))
        long_ = round(100 * float(row["longAccountRatio"]), 1)
        return {"long": long_, "short": round(100 - long_, 1)}, "Bitget BTCUSDT long/short account ratio"
    except Exception as e:
        log_attempt("sentiment", "bitget", False, e)
    return None, None

# ---------------- prices ----------------
def price_swissquote(i):
    if not i["sq"]: raise RuntimeError("n/a")
    j = get("https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/" + i["sq"], 15).json()
    for feed in j:
        for p in feed.get("spreadProfilePrices", []):
            if p.get("bid") and p.get("ask"):
                return (float(p["bid"]) + float(p["ask"])) / 2
    raise RuntimeError("empty quote")

def price_yahoo(i):
    if not i["yahoo"]: raise RuntimeError("n/a")
    j = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{i['yahoo']}?interval=1m&range=1d", 15).json()
    return float(j["chart"]["result"][0]["meta"]["regularMarketPrice"])

def price_goldapi(i):
    if i["id"] != "XAUUSD": raise RuntimeError("n/a")
    j = get("https://api.gold-api.com/price/XAU", 15).json()
    return float(j["price"])

def price_coinbase(i):
    if i["id"] != "BTCUSD": raise RuntimeError("n/a")
    return float(get("https://api.coinbase.com/v2/prices/BTC-USD/spot", 15).json()["data"]["amount"])

def price_kraken(i):
    if i["id"] != "BTCUSD": raise RuntimeError("n/a")
    j = get("https://api.kraken.com/0/public/Ticker?pair=XBTUSD", 15).json()["result"]
    k = list(j.values())[0]; return (float(k["a"][0]) + float(k["b"][0])) / 2

PRICE_SOURCES = [("Swissquote public quote (mid)", price_swissquote), ("Gold API spot", price_goldapi),
                 ("Coinbase spot", price_coinbase),
                 ("Kraken ticker (mid)", price_kraken), ("Yahoo Finance chart", price_yahoo)]

def get_price(i, max_minutes=12, prefer=None):
    """Try every source in order (the 10:00 source first when given), loop every 30 s until success or max_minutes."""
    deadline = time.time() + max_minutes * 60
    order = sorted(PRICE_SOURCES, key=lambda s: 0 if s[0] == prefer else 1)
    rnd = 0
    while True:
        rnd += 1
        for name, fn in order:
            try:
                p = fn(i)
                if p and p > 0:
                    return {"price": round(p, i["dec"] + 1), "source": name, "time": ts(), "attempt_rounds": rnd}
            except Exception as e:
                if str(e) != "n/a": log_attempt("price", f"{name}:{i['id']}", False, e)
        if time.time() > deadline:
            return {"price": None, "source": None, "time": ts(), "error": f"all price sources failed for {max_minutes} min", "attempt_rounds": rnd}
        time.sleep(30)

# ---------------- storage ----------------
def load_db():
    if os.path.exists(DB_PATH):
        return json.load(open(DB_PATH))
    return {"meta": {}, "days": {}, "failures": []}

def atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: f.write(text)
    os.replace(tmp, path)

def save_db(db):
    db["meta"] = {"experiment": "Retail sentiment contrarian experiment (paper only, no real trades)",
                  "timezone": "Europe/Moscow (GMT+3)", "threshold_pct": THRESHOLD, "updated": ts(),
                  "min_win_price_units": {i["id"]: i["min_win"] for i in INSTR}}
    atomic_write(DB_PATH, json.dumps(db, indent=1, ensure_ascii=True))

def add_failure(db, date, slot, what, detail):
    db["failures"].append({"date": date, "slot": slot, "what": what, "detail": detail, "time": ts()})

def side_of(s):
    if s is None: return None
    return "long" if s["long"] > s["short"] else ("short" if s["short"] > s["long"] else "even")

def evaluate(rec, slot):
    i = BY_ID[rec["id"]]; p0 = (rec.get("price_10") or {}).get("price"); p = (rec.get("price_" + slot) or {}).get("price")
    if rec.get("direction") not in ("BUY", "SELL") or p0 is None or p is None: return None
    d = 1 if rec["direction"] == "BUY" else -1
    move = (p - p0) * d
    eps = i["pip"] * 1e-6
    outcome = "WIN" if move >= i["min_win"] - eps else ("LOSS" if move <= -i["min_win"] + eps else "NEUTRAL")
    val = move / i["pip"]
    return {"move_price": round(move, i["dec"] + 1), "result": round(val, 1 if i["unit"] == "pips" else 2), "unit": i["unit"], "outcome": outcome}

# ---------------- modes ----------------
def run_morning(db, date, md_file, force):
    started = now()
    day = db["days"].setdefault(date, {"date": date, "weekday": dt.date.fromisoformat(date).strftime("%A"), "instruments": {}})
    existing = day["instruments"]
    todo = [i for i in INSTR if force or not (existing.get(i["id"], {}).get("sentiment_ok") and (existing.get(i["id"], {}).get("price_10") or {}).get("price") is not None)]
    if not todo:
        print("morning: already complete for", date, "(use --force to redo)"); return
    mfx, mfx_src, mfx_time = fetch_myfxbook(md_file)
    if not mfx:
        add_failure(db, date, "10:00", "Myfxbook (main source)", "Myfxbook failed after retry, backups used")
    try:
        oanda = fetch_oanda(); log_attempt("sentiment", "oanda", bool(oanda), f"{len(oanda)} instruments")
    except Exception as e:
        oanda = {}; log_attempt("sentiment", "oanda", False, e)
    oanda_time = ts()
    ig, ig_errs = fetch_ig(); ig_time = ts()
    for k, v in ig_errs.items():
        if k not in ig: log_attempt("sentiment", f"ig:{k}", False, v)
    sched = dt.datetime.fromisoformat(date + "T10:00:00").replace(tzinfo=TZ)
    for i in todo:
        k = i["id"]
        rec = {"id": k, "name": i["name"]}
        primary, src, stime, backup = None, None, None, False
        if k in mfx:
            primary, src, stime = mfx[k], mfx_src, ts(mfx_time)
        elif k in oanda:
            primary, src, stime, backup = oanda[k], "OANDA client sentiment", oanda_time, True
        elif k in ig:
            primary, src, stime, backup = ig[k], "IG client sentiment", ig_time, True
        elif k == "BTCUSD":
            c, cs = fetch_btc_crypto()
            if c: primary, src, stime, backup = c, cs, ts(), True
        rec["sentiment_ok"] = primary is not None
        rec["sentiment"] = {"long": primary["long"], "short": primary["short"], "source": src, "time": stime, "backup_used": backup} if primary else None
        rec["myfxbook"] = {kk: mfx[k][kk] for kk in ("long", "short")} if k in mfx else None
        if k in mfx and len(mfx[k]) > 2:
            rec["myfxbook_sizes"] = {kk: v for kk, v in mfx[k].items() if kk not in ("long", "short")}
        rec["oanda"] = oanda.get(k); rec["ig"] = ig.get(k)
        ps = side_of(primary)
        rec["oanda_agrees"] = (side_of(oanda.get(k)) == ps) if (primary and k in oanda and not (backup and "OANDA" in src)) else None
        rec["ig_agrees"] = (side_of(ig.get(k)) == ps) if (primary and k in ig and not (backup and "IG" in src)) else None
        direction = None
        if primary:
            if primary["long"] >= THRESHOLD: direction = "SELL"
            elif primary["short"] >= THRESHOLD: direction = "BUY"
        rec["selected"] = direction is not None
        rec["direction"] = direction
        rec["crowd_side"] = ps
        if not primary:
            add_failure(db, date, "10:00", f"sentiment {k}", "all sentiment sources failed")
        pr = get_price(i)
        if pr["price"] is None and k in mfx and mfx[k].get("price"):
            pr = {"price": mfx[k]["price"], "source": "Myfxbook current price (backup)", "time": ts(mfx_time)}
        if pr["price"] is None:
            add_failure(db, date, "10:00", f"price {k}", pr.get("error"))
        late_min = int((now() - sched).total_seconds() // 60)
        rec["price_10"] = pr
        rec["late_minutes_10"] = late_min if late_min > LATE_AFTER_MIN else 0
        old = existing.get(k)
        if old and not force:
            if old.get("sentiment_ok") and not rec["sentiment_ok"]: continue
            if old.get("sentiment_ok"):
                for f in ("sentiment", "myfxbook", "oanda", "ig", "oanda_agrees", "ig_agrees", "selected", "direction", "crowd_side", "sentiment_ok"):
                    rec[f] = old.get(f)
            if (old.get("price_10") or {}).get("price") is not None:
                rec["price_10"] = old["price_10"]; rec["late_minutes_10"] = old.get("late_minutes_10", 0)
            for f in ("price_13", "price_20", "result_13", "result_20"):
                if old.get(f): rec[f] = old[f]
        existing[k] = rec
    day["morning_run"] = {"started": ts(started), "finished": ts(), "myfxbook_ok": bool(mfx), "oanda_ok": bool(oanda), "ig_count": len(ig)}

def run_check(db, date, slot):
    hh = "13" if slot == "midday" else "20"
    day = db["days"].get(date)
    if not day or not day.get("instruments"):
        add_failure(db, date, hh + ":00", "no morning reading", "the 10:00 capture is missing for this date, nothing to check")
        print(slot, ": no morning reading for", date); return
    sel = [r for r in day["instruments"].values() if r.get("selected")]
    if not sel:
        print(slot, ": no selected instruments on", date)
    for rec in sel:
        if (rec.get("price_" + hh) or {}).get("price") is not None:
            continue
        if (rec.get("price_10") or {}).get("price") is None:
            add_failure(db, date, hh + ":00", f"price {rec['id']}", "missing 10:00 price, result cannot be computed")
        pr = get_price(BY_ID[rec["id"]], prefer=(rec.get("price_10") or {}).get("source"))
        sched = dt.datetime.fromisoformat(f"{date}T{hh}:00:00").replace(tzinfo=TZ)
        late = int((now() - sched).total_seconds() // 60)
        pr["late_minutes"] = late if late > LATE_AFTER_MIN else 0
        if pr["price"] is None:
            add_failure(db, date, hh + ":00", f"price {rec['id']}", pr.get("error"))
        rec["price_" + hh] = pr
        rec["result_" + hh] = evaluate(rec, hh)
    day[slot + "_run"] = {"finished": ts()}

# ---------------- exports ----------------
CSV_FIELDS = ["date", "weekday", "instrument", "selected", "direction", "crowd_side", "long_pct", "short_pct", "sentiment_source", "sentiment_time", "backup_used",
              "myfxbook_long", "oanda_long", "ig_long", "oanda_agrees", "ig_agrees",
              "price_10", "price_10_source", "price_10_time", "late_min_10",
              "price_13", "price_13_source", "price_13_time", "late_min_13", "result_13", "outcome_13",
              "price_20", "price_20_source", "price_20_time", "late_min_20", "result_20", "outcome_20", "result_unit"]

def flat_rows(db):
    rows = []
    for date in sorted(db["days"]):
        day = db["days"][date]
        for i in INSTR:
            r = day["instruments"].get(i["id"])
            if not r: continue
            s = r.get("sentiment") or {}
            g = lambda key, f: (r.get(key) or {}).get(f)
            rows.append({"date": date, "weekday": day.get("weekday"), "instrument": i["name"], "selected": r.get("selected"), "direction": r.get("direction") or "",
                "crowd_side": r.get("crowd_side"), "long_pct": s.get("long"), "short_pct": s.get("short"), "sentiment_source": s.get("source") or "FAILED",
                "sentiment_time": s.get("time"), "backup_used": s.get("backup_used"), "myfxbook_long": g("myfxbook", "long"), "oanda_long": g("oanda", "long"),
                "ig_long": g("ig", "long"), "oanda_agrees": r.get("oanda_agrees"), "ig_agrees": r.get("ig_agrees"),
                "price_10": g("price_10", "price"), "price_10_source": g("price_10", "source"), "price_10_time": g("price_10", "time"), "late_min_10": r.get("late_minutes_10"),
                "price_13": g("price_13", "price"), "price_13_source": g("price_13", "source"), "price_13_time": g("price_13", "time"), "late_min_13": g("price_13", "late_minutes"),
                "result_13": g("result_13", "result"), "outcome_13": g("result_13", "outcome"),
                "price_20": g("price_20", "price"), "price_20_source": g("price_20", "source"), "price_20_time": g("price_20", "time"), "late_min_20": g("price_20", "late_minutes"),
                "result_20": g("result_20", "result"), "outcome_20": g("result_20", "outcome"), "result_unit": i["unit"]})
    return rows

def stats(rows, hh):
    ev = [r for r in rows if r["selected"] and r["outcome_" + hh]]
    w = sum(1 for r in ev if r["outcome_" + hh] == "WIN"); l = sum(1 for r in ev if r["outcome_" + hh] == "LOSS")
    n = len(ev)
    return {"evaluated": n, "wins": w, "losses": l, "neutral": n - w - l, "win_rate_pct": round(100 * w / n, 1) if n else None,
            "avg_result": round(sum(r["result_" + hh] for r in ev) / n, 2) if n else None}

def totals(rows):
    sig = [r for r in rows if r["selected"]]
    t = {"signals": len(sig), "days": len({r["date"] for r in rows}), "at_13": stats(rows, "13"), "at_20": stats(rows, "20"),
         "note": "avg_result across all instruments mixes pips and dollars; use by_instrument for averages", "by_instrument": {}, "by_direction": {}}
    for i in INSTR:
        rr = [r for r in rows if r["instrument"] == i["name"]]
        t["by_instrument"][i["name"]] = {"signals": sum(1 for r in rr if r["selected"]), "unit": i["unit"], "at_13": stats(rr, "13"), "at_20": stats(rr, "20")}
    for d in ("BUY", "SELL"):
        rr = [r for r in rows if r["direction"] == d]
        t["by_direction"][d] = {"signals": len(rr), "at_13": stats(rr, "13"), "at_20": stats(rr, "20")}
    return t

def export(db):
    rows = flat_rows(db)
    with open(os.path.join(DATA, "readings.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS); w.writeheader(); w.writerows(rows)
    today = now().date().isoformat()
    latest = max(db["days"]) if db["days"] else None
    shown = today if today in db["days"] else latest
    dash = {"generated": ts(), "timezone": "GMT+3 (Europe/Moscow)", "paper_only": True, "threshold_pct": THRESHOLD,
            "rules": {"selection": "Myfxbook share of retail on one side >= 70%. Long crowd: hypothetical SELL; short crowd: hypothetical BUY, at the 10:00 price.",
                      "min_win": {i["name"]: (f"20 pips ({i['min_win']})" if i["unit"] == "pips" else "USD " + format(i["min_win"], ".2f")) for i in INSTR},
                      "outcome": "WIN if move in trade direction >= min win, LOSS if move against >= min win, else NEUTRAL. Spreads ignored."},
            "today_date": shown, "today": [r for r in rows if r["date"] == shown],
            "history": rows, "totals": totals(rows), "failures": db["failures"][-200:],
            "runs": {d: {k: v for k, v in db["days"][d].items() if k.endswith("_run")} for d in sorted(db["days"])}}
    atomic_write(os.path.join(DATA, "dashboard.json"), json.dumps(dash, indent=1, ensure_ascii=True, default=str))
    page = render_html(dash)
    atomic_write(os.path.join(BASE, "dashboard.html"), page)
    os.makedirs(DOCS, exist_ok=True)
    atomic_write(os.path.join(DOCS, "index.html"), page)

def fmt(v, dec=None):
    if v is None or v == "": return "-"
    if isinstance(v, bool): return "yes" if v else "no"
    if isinstance(v, float) and dec is not None: return f"{v:,.{dec}f}"
    return html.escape(str(v))

def badge(o):
    if not o: return '<span class="b n">-</span>'
    c = {"WIN": "w", "LOSS": "l", "NEUTRAL": "u", "BUY": "buy", "SELL": "sell"}.get(o, "n")
    return f'<span class="b {c}">{o}</span>'

def money(v):
    return ("+" if v >= 0 else "-") + "$" + format(abs(v), ",.2f")

def res(r, hh):
    if r["result_" + hh] is None: return "-"
    v = r["result_" + hh]
    return (f"{v:+.1f} pips" if r["result_unit"] == "pips" else money(v)) + " " + badge(r["outcome_" + hh])

def render_html(d):
    dec = {i["name"]: i["dec"] for i in INSTR}
    def agree(v): return "-" if v is None else ("agrees" if v else "disagrees")
    def pct(v): return "-" if v is None else f"{v:g}%"
    trs = []
    for r in d["today"]:
        sent = "FAILED" if r["long_pct"] is None else f"{r['long_pct']:g}% long / {r['short_pct']:g}% short"
        src = html.escape(r["sentiment_source"] or "") + (" <em>(backup)</em>" if r["backup_used"] else "")
        late = f' <span class="late">late {r["late_min_10"]} min</span>' if r["late_min_10"] else ""
        trs.append(f"<tr class='{'sel' if r['selected'] else ''}'><td><b>{html.escape(r['instrument'])}</b></td><td>{sent}<div class='sub'>{src}</div></td>"
                   f"<td>{pct(r['oanda_long'])} <span class='sub'>{agree(r['oanda_agrees'])}</span></td><td>{pct(r['ig_long'])} <span class='sub'>{agree(r['ig_agrees'])}</span></td>"
                   f"<td>{badge(r['direction']) if r['selected'] else '<span class=sub>not selected</span>'}</td>"
                   f"<td>{fmt(r['price_10'], dec[r['instrument']])}<div class='sub'>{fmt(r['price_10_time'])}{late}</div></td>"
                   f"<td>{fmt(r['price_13'], dec[r['instrument']])}<div class='sub'>{fmt(r['price_13_time'])}</div></td><td>{res(r,'13')}</td>"
                   f"<td>{fmt(r['price_20'], dec[r['instrument']])}<div class='sub'>{fmt(r['price_20_time'])}</div></td><td>{res(r,'20')}</td></tr>")
    t = d["totals"]
    def st(s): return (f"{s['wins']}W / {s['losses']}L / {s['neutral']}N" + (f" ({s['win_rate_pct']}% win)" if s["win_rate_pct"] is not None else "")) if s["evaluated"] else "-"
    def avg(s, unit): return "-" if s["avg_result"] is None else (f"{s['avg_result']:+.1f} pips" if unit == "pips" else money(s["avg_result"]))
    split = "".join(f"<tr><td>{html.escape(k)}</td><td>{v['signals']}</td><td>{st(v['at_13'])}</td><td>{avg(v['at_13'], v['unit'])}</td><td>{st(v['at_20'])}</td><td>{avg(v['at_20'], v['unit'])}</td></tr>" for k, v in t["by_instrument"].items())
    dsplit = "".join(f"<tr><td>{k}</td><td>{v['signals']}</td><td>{st(v['at_13'])}</td><td>{st(v['at_20'])}</td></tr>" for k, v in t["by_direction"].items())
    hist = "".join(f"<tr class='{'sel' if r['selected'] else ''}'><td>{r['date']}</td><td>{html.escape(r['instrument'])}</td><td>{pct(r['long_pct']) if r['long_pct'] is not None else 'FAILED'}</td><td class='sub'>{html.escape(r['sentiment_source'] or '')}{' (backup)' if r['backup_used'] else ''}</td>"
                   f"<td>{badge(r['direction']) if r['selected'] else '-'}</td><td>{fmt(r['price_10'], dec[r['instrument']])}</td><td>{fmt(r['price_13'], dec[r['instrument']])}</td><td>{res(r,'13')}</td><td>{fmt(r['price_20'], dec[r['instrument']])}</td><td>{res(r,'20')}</td></tr>"
                   for r in reversed(d["history"]))
    fails = "".join(f"<tr><td>{html.escape(str(f['date']))}</td><td>{html.escape(str(f['slot']))}</td><td>{html.escape(str(f['what']))}</td><td>{html.escape(str(f['detail']))}</td><td>{html.escape(str(f['time']))}</td></tr>" for f in reversed(d["failures"])) or "<tr><td colspan=5>No failures recorded.</td></tr>"
    a13, a20 = t["at_13"], t["at_20"]
    def wr(s): return "-" if s["win_rate_pct"] is None else f"{s['win_rate_pct']}%"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Retail sentiment contrarian experiment</title><style>
body{{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;margin:0;background:#f5f6f8;color:#1d2330}}
.wrap{{max-width:1280px;margin:0 auto;padding:24px}} h1{{margin:0 0 4px;font-size:24px}} h2{{font-size:18px;margin:28px 0 10px}}
.muted,.sub{{color:#6b7280;font-size:12px}} .cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin-top:16px}}
.card{{background:#fff;border-radius:10px;padding:14px 16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}} .card .v{{font-size:22px;font-weight:700}}
table{{width:100%;border-collapse:collapse;background:#fff;border-radius:10px;overflow:hidden;box-shadow:0 1px 3px rgba(0,0,0,.08);font-size:13px}}
th,td{{padding:8px 10px;text-align:left;border-bottom:1px solid #eef0f3;vertical-align:top}} th{{background:#fafbfc;font-weight:600;color:#4b5563}}
tr.sel td{{background:#fffbea}} .b{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700}}
.w{{background:#d1fae5;color:#065f46}} .l{{background:#fee2e2;color:#991b1b}} .u{{background:#e5e7eb;color:#374151}} .buy{{background:#dbeafe;color:#1e40af}} .sell{{background:#fce7f3;color:#9d174d}} .n{{color:#9ca3af}}
.late{{color:#b45309;font-weight:600}} .scroll{{overflow-x:auto}}
</style></head><body><div class="wrap">
<h1>Retail sentiment contrarian experiment</h1>
<div class="muted">Paper only, no real trades. Times GMT+3. Generated {d['generated']}. Selection: Myfxbook retail share on one side &gt;= 70%, trade against the crowd at the 10:00 price. Highlighted rows are selected.</div>
<div class="cards">
<div class="card"><div class="muted">Days logged</div><div class="v">{t['days']}</div></div>
<div class="card"><div class="muted">Signals</div><div class="v">{t['signals']}</div></div>
<div class="card"><div class="muted">Win rate at 13:00</div><div class="v">{wr(a13)}</div><div class="sub">{st(a13)}</div></div>
<div class="card"><div class="muted">Win rate at 20:00</div><div class="v">{wr(a20)}</div><div class="sub">{st(a20)}</div></div>
<div class="card"><div class="muted">Failures logged</div><div class="v">{len(d['failures'])}</div></div>
</div>
<h2>Today ({d['today_date']})</h2><div class="scroll"><table><tr><th>Instrument</th><th>Sentiment at 10:00</th><th>OANDA long</th><th>IG long</th><th>Trade</th><th>10:00 price</th><th>13:00 price</th><th>Result 13:00</th><th>20:00 price</th><th>Result 20:00</th></tr>{''.join(trs)}</table></div>
<h2>Totals by instrument</h2><div class="scroll"><table><tr><th>Instrument</th><th>Signals</th><th>13:00</th><th>Avg 13:00</th><th>20:00</th><th>Avg 20:00</th></tr>{split}</table></div>
<h2>Totals by direction</h2><table><tr><th>Direction</th><th>Signals</th><th>13:00</th><th>20:00</th></tr>{dsplit}</table>
<h2>Failures and missing readings</h2><div class="scroll"><table><tr><th>Date</th><th>Slot</th><th>What</th><th>Detail</th><th>Logged</th></tr>{fails}</table></div>
<h2>Full history</h2><div class="scroll"><table><tr><th>Date</th><th>Instrument</th><th>Long %</th><th>Source</th><th>Trade</th><th>10:00</th><th>13:00</th><th>Result 13:00</th><th>20:00</th><th>Result 20:00</th></tr>{hist}</table></div>
<p class="muted">Minimal win: 20 pips on forex (0.0020, USD/JPY 0.20), $2.00 on gold, $200 on BTC. Spreads ignored. Gold and BTC results are in dollars per unit.</p>
</div></body></html>"""

# ---------------- reports and notifications ----------------
def _fmt_result(res):
    if not res: return "no result"
    v, u = res.get("result"), res.get("unit")
    num = f"{v:+.1f} pips" if u == "pips" else f"{v:+.2f} USD"
    return num + " " + {"WIN": "WIN", "LOSS": "LOSS"}.get(res.get("outcome"), "still open")

def report_text(db, date, slot):
    hh = "13" if slot == "midday" else "20"
    day = db["days"].get(date, {})
    recs = day.get("instruments", {})
    lines = [f"{hh}:00 check, {day.get('weekday', '')} {date}"]
    if not recs:
        lines.append("No morning capture for this date, nothing to check.")
        return "\n".join(lines)
    w = l = n = 0
    skipped = []
    for i in INSTR:
        r = recs.get(i["id"])
        if not r: continue
        s = r.get("sentiment") or {}
        if not r.get("selected"):
            if s.get("long") is not None: skipped.append(f"{i['name']} {s['long']:g}% long")
            continue
        p0 = (r.get("price_10") or {}).get("price")
        ph = (r.get("price_" + hh) or {}).get("price")
        p0s = f"{p0:.{i['dec']}f}" if p0 is not None else "no 10:00 price"
        phs = f"{ph:.{i['dec']}f}" if ph is not None else "price failed"
        res = r.get("result_" + hh)
        oc = (res or {}).get("outcome")
        if oc == "WIN": w += 1
        elif oc == "LOSS": l += 1
        elif oc: n += 1
        late = (r.get("price_" + hh) or {}).get("late_minutes") or 0
        lines.append(f"{i['name']} {r.get('direction')} ({s.get('long'):g}% long): {p0s} -> {phs}, {_fmt_result(res)}" + (f", late {late} min" if late else ""))
    lines.append(f"Today at {hh}:00: {w} win, {l} loss, {n} still open")
    if skipped: lines.append("Not selected: " + ", ".join(skipped))
    fl = [f for f in db.get("failures", []) if f.get("date") == date]
    if fl: lines.append(f"Failures logged today: {len(fl)}")
    return "\n".join(lines)

def week_text(db, date):
    d = dt.date.fromisoformat(date)
    monday = d - dt.timedelta(days=d.weekday())
    f = lambda x: x.strftime("%a %d %b")
    week = {(monday + dt.timedelta(days=k)).isoformat() for k in range(5)}
    rows = [r for r in flat_rows(db) if r["date"] in week]
    out = [f"Week {f(monday)} to {f(d)}:"]
    for hh in ("13", "20"):
        ev = [r for r in rows if r["selected"] and r["outcome_" + hh]]
        w = sum(1 for r in ev if r["outcome_" + hh] == "WIN")
        l = sum(1 for r in ev if r["outcome_" + hh] == "LOSS")
        out.append(f"{hh}:00  {w} win, {l} loss, {len(ev) - w - l} still open, {len(ev)} checked")
    return "\n".join(out)

def morning_text(db, date):
    day = db["days"].get(date, {})
    recs = day.get("instruments", {})
    lines = [f"10:00 capture {date}"]
    sel = []
    for i in INSTR:
        r = recs.get(i["id"])
        if not r: continue
        s = r.get("sentiment") or {}
        if r.get("selected"):
            sel.append(f"{i['name']} {r['direction']} ({s.get('long'):g}% long" + (" via backup" if s.get("backup_used") else "") + ")")
    lines.append("Selected: " + ("; ".join(sel) if sel else "none"))
    for f in db.get("failures", []):
        if f.get("date") == date:
            lines.append(f"FAIL {f.get('slot')} {f.get('what')}: {f.get('detail')}")
    return "\n".join(lines)

def notify(text):
    """Print the report and, if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set, send it to Telegram."""
    print("----- report -----"); print(text); print("------------------")
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        print("telegram secrets not set, report printed only"); return
    try:
        r = requests.post("https://api.telegram.org/bot" + token + "/sendMessage",
                          json={"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True}, timeout=20)
        ok = r.status_code == 200 and r.json().get("ok")
        log_attempt("notify", "telegram", bool(ok), f"HTTP {r.status_code}")
    except Exception as e:
        log_attempt("notify", "telegram", False, e)

def test_sources(md_file):
    print("myfxbook:", fetch_myfxbook(md_file, retry_wait=0)[0])
    print("oanda:", fetch_oanda())
    print("ig:", fetch_ig())
    print("btc crypto:", fetch_btc_crypto())
    for i in INSTR:
        for name, fn in PRICE_SOURCES:
            try: print(i["id"], name, fn(i))
            except Exception as e:
                if str(e) != "n/a": print(i["id"], name, "FAIL", e)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["morning", "midday", "evening", "export", "test-sources"])
    ap.add_argument("--date"); ap.add_argument("--myfxbook-md"); ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    os.makedirs(DATA, exist_ok=True); os.makedirs(RAW, exist_ok=True)
    if a.mode == "test-sources": return test_sources(a.myfxbook_md)
    date = a.date or now().date().isoformat()
    if a.mode in ("morning", "midday", "evening") and dt.date.fromisoformat(date).weekday() >= 5 and not a.force:
        print("weekend, experiment runs Monday to Friday only; nothing done"); return
    lk = None
    if fcntl:
        lk = open(os.path.join(DATA, ".lock"), "w"); fcntl.flock(lk, fcntl.LOCK_EX)
    try:
        db = load_db()
        if a.mode == "morning": run_morning(db, date, a.myfxbook_md, a.force)
        elif a.mode in ("midday", "evening"): run_check(db, date, a.mode)
        save_db(db); export(db)
        day = db["days"].get(date, {})
        for r in day.get("instruments", {}).values():
            s = r.get("sentiment") or {}
            print(f"{r['id']}: long {s.get('long')}% via {s.get('source')}{' (BACKUP)' if s.get('backup_used') else ''} | {r.get('direction') or 'not selected'} | 10:00 {(r.get('price_10') or {}).get('price')} | 13:00 {(r.get('price_13') or {}).get('price')} {(r.get('result_13') or {}).get('outcome','')} | 20:00 {(r.get('price_20') or {}).get('price')} {(r.get('result_20') or {}).get('outcome','')}")
        fl = [f for f in db["failures"] if f["date"] == date]
        print("FAILURES today:", len(fl))
        for f in fl: print("  FAILURE", f)
        if a.mode == "midday":
            notify(report_text(db, date, "midday"))
        elif a.mode == "evening":
            txt = report_text(db, date, "evening")
            if dt.date.fromisoformat(date).weekday() == 4:
                txt += "\n\n" + week_text(db, date)
            notify(txt)
        elif a.mode == "morning" and fl:
            notify(morning_text(db, date))
    finally:
        if lk: lk.close()

if __name__ == "__main__":
    main()
