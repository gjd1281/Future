# =============================================================================
# paper_desk_us/engine.py  —  US SHORT-TERM MOVERS PAPER DESK, engine v5.2.0
# -----------------------------------------------------------------------------
# WHAT: the rules engine for Gavin Duffy's FAKE-MONEY US share trial
#       (US$1,000 start, 9 Dec 2026, 3-month test). It never talks to a broker.
# WHY v5: on 10 Dec 2026 Gavin said "Apply all data learned". v5 is v4.1-r1
#       (sha d6631b68...) plus the six ideas from the 10 Dec research
#       (listed on the Future page):
#   1. FX COST     — every buy and sale also pays a currency-conversion fee
#                    (config fx_fee_pct, 0.5% = CMC Invest's published example),
#                    so results match what Australian dollars would get.
#   2. CATALYST    — every signal carries a catalyst tag; it is stored on the
#                    order, the holding and the trade so wins can be split by
#                    kind of news later.
#   3. EARNINGS ONLY — a buy needs a catalyst in config buy_catalysts
#                    (earnings beat with raised guidance, or earnings beat).
#   4. 2 BUYS A DAY — max_new_buys_per_day 3 -> 2.
#   5. NEAR THE HIGH — candidates within near_high_pct of their 52-week high
#                    get a ranking bonus (they're looked at first).
#   6. RISK SIZING — a jumpy share gets a smaller slice: size = risk budget /
#                    expected swing (atr_mult x ATR14%), capped at 33%.
#   Also new: the AUD/USD rate is fetched each run and stored on snapshots so
#   the Future page can show A$ values.
#   v5.0.2 (10 Dec 2026, Gavin: "Put in the $100 holding"): CASH RESERVE -
#                    new buys may only use cash above config cash_reserve
#                    (US$100), both when queued and when they fill, so a
#                    fresh earnings idea can still be afforded. Holdings,
#                    sells and sizes are untouched.
#   v5.1.0 (21 Dec 2026, Gavin: "Yeah, okay, do it"): DIVIDENDS - a share held
#                    at the close before its ex-dividend date now pays its cash
#                    dividend into the book, less 15% US withholding tax (config
#                    dividend_withholding_pct: what an Australian with a W-8BEN
#                    pays). The SPY yardstick is paid the same way, so the race
#                    stays fair. Before this, SPY's price drop on an ex-date
#                    counted as a loss and nobody got the cash. The amount per
#                    share is read from EODHD's own adjusted closes, so there is
#                    no extra fetch. Every payment is listed in
#                    state["dividends"]. Buy/sell rules, sizes and fees untouched.
#   v5.2.0 (29 Dec 2026, Gavin: "Find a free one" / "Yes"): FREE PRICES - all
#                    prices now come from Yahoo Finance's public chart feed (no
#                    key, no cost) instead of EODHD, whose paid credit ran out
#                    on 28 Dec and stopped the run. Only the fetch functions
#                    changed. It is an unofficial feed: Yahoo can change or
#                    block it, and then fetches fail and the run stops safely.
#
# RULES (all read from state["config"]):
#   BUY   catalyst on the buy list, today's move +5% to +25% (live vs previous
#         close), price above its 10-day average, AI score >= 0.5 and
#         confidence >= 0.6, at least 21 days of history.
#         Max 3 holdings; size per idea 6 (never above 33% of equity);
#         max 2 new buys a day. Buys QUEUE at the run, FILL AT THAT DAY'S CLOSE.
#   SELL  stop-loss  : close <= cost x 0.90  -> sells at the NEXT OPEN
#         take-profit: close >= cost x 1.25  -> sells at the NEXT OPEN
#         trend exit : last close below the 10-day average, after >= 1 day held
#         AI exit    : AI score <= -0.3
#         time stop  : held >= 20 trading days
#   COSTS US$3 brokerage + 0.1% slippage + fx_fee_pct of the trade value, per fill.
#   KILL SWITCH: equity 35% below its peak -> sell everything at next open.
#
# PRICES: Yahoo Finance chart feed over plain HTTPS (v5.2). The daily run
#   exec()s this file inside the Composio workbench. Raw prices for fills,
#   adjusted closes for indicators; held shares rescale on splits.
#   v5.1: dividends are worked out from the same adjusted closes
#   (dividend_per_share), credited at the ex-date close.
# MONEY: the book is kept in US$. A position's avg_cost INCLUDES its buy
#   brokerage and FX fee, so stop/take-profit levels and P&L are net of fees.
# =============================================================================

import json
import math
import time
import urllib.parse
import urllib.request
import datetime as dt
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor

ENGINE_VERSION = "5.2.0"
NY = ZoneInfo("America/New_York")

# Config keys added in v5, with their defaults. migrate_config() adds any that
# a v4 state is missing, and sets the v5 buy cap, without touching other keys.
V5_DEFAULTS = {
    "fx_fee_pct": 0.005,                                   # 0.5% per conversion
    "cash_reserve": 100,                                   # v5.0.2: US$ kept back from new buys
    "dividend_withholding_pct": 0.15,                      # v5.1: US tax kept from dividends (W-8BEN rate)
    "buy_catalysts": ["earnings_guidance", "earnings_beat"],
    "risk_per_trade_pct": 0.03,                            # 3% of equity per idea...
    "atr_mult": 2.0,                                       # ...against a 2 x ATR14 swing
    "near_high_pct": 5.0,                                  # within 5% of the 52-week high
    "near_high_bonus": 0.10,                               # ranking bonus
    "start_audusd": 0.65768,                               # rate used at the 9 Dec set-up
}
CATALYSTS = ["earnings_guidance", "earnings_beat", "upgrade", "deal",
             "biotech", "contract", "macro", "other", "none"]


# -----------------------------------------------------------------------------
# SECTION 1 — small helpers
# -----------------------------------------------------------------------------
def _r2(x):
    '''Round money to cents.'''
    return round(float(x) + 0.0, 2)


def _ny_now(now_iso):
    '''Parse an ISO time with offset and return it in New York time.'''
    return dt.datetime.fromisoformat(now_iso).astimezone(NY)


def _floor_step(q, step):
    '''Round a share quantity DOWN to the allowed step (fractional shares).'''
    return round(math.floor(q / step + 1e-9) * step, 6)


def _num(v):
    '''Feeds send "NA" or null for missing values; turn anything non-numeric into None.'''
    try:
        f = float(v)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def _bar_on(bars_t, date):
    '''The bar for an exact date, or None.'''
    for b in bars_t or []:
        if b["date"] == date:
            return b
    return None


def _last_bar_upto(bars_t, date):
    '''The latest bar on or before a date, or None.'''
    best = None
    for b in bars_t or []:
        if b["date"] <= date:
            best = b
    return best


def held_days(state, bars, ticker, asof):
    '''Trading days a holding has been held: SPY sessions after its entry date up to asof.'''
    p = state["positions"].get(ticker)
    if not p:
        return 0
    spy = bars.get(state["config"].get("benchmark", "SPY"), [])
    return sum(1 for b in spy if p["entry_date"] < b["date"] <= asof)


def migrate_config(state):
    '''Bring a v4.x state up to v5: add the new config keys, set the 2-buys
    cap, stamp the version. Safe to call every run (it only fills gaps).
    Returns the list of keys it changed.'''
    cfg = state["config"]
    changed = [k for k in V5_DEFAULTS if k not in cfg]
    for k in changed:
        cfg[k] = V5_DEFAULTS[k]
    if str(state.get("engine_version") or "").split(".")[0] != "5":       # null-safe
        cfg["max_new_buys_per_day"] = 2
        changed.append("max_new_buys_per_day")
    state["engine_version"] = ENGINE_VERSION
    return changed


# -----------------------------------------------------------------------------
# SECTION 2 — what to fetch, and fetching it
# -----------------------------------------------------------------------------
def tickers_to_fetch(state, candidates):
    '''Candidates + everything held + everything with an open order + the SPY yardstick.'''
    s = {str(t).upper().strip() for t in candidates if t}
    s |= set(state.get("positions", {}).keys())
    s |= {o["ticker"] for o in state.get("pending", [])}
    s.add(state["config"].get("benchmark", "SPY"))
    return sorted(s)


def _yahoo(sym, query):
    '''NEW in v5.2. One reply from Yahoo's free chart feed: tries its two servers,
    twice each, with a short wait between. Raises if none of them answer.'''
    last = None
    for n, host in enumerate(("query1", "query2", "query1", "query2")):
        try:
            url = "https://%s.finance.yahoo.com/v8/finance/chart/%s?%s" % (host, urllib.parse.quote(sym), query)
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.load(r)["chart"]["result"][0]
        except Exception as ex:
            last = ex
            if getattr(ex, "code", None) == 404:         # no such ticker: don't keep asking
                break
            time.sleep(1 + n)
    raise RuntimeError("Yahoo: %s" % last)


def _yahoo_day(ts, meta):
    '''Yahoo's time stamp -> the exchange's own calendar date (YYYY-MM-DD).'''
    zone = ZoneInfo(meta.get("exchangeTimezoneName") or "America/New_York")
    return dt.datetime.fromtimestamp(ts, zone).date().isoformat()


def fetch_bars(tickers, start, end):
    '''Daily OHLC history for each ticker between start and end (YYYY-MM-DD).
    v5 needs about 260 sessions for the 52-week high, so the run asks for
    400 calendar days. Returns (bars, errs) as in v4.
    Yahoo's open/high/low/close are already split-adjusted, but the rest of this
    engine expects prices AS TRADED on the day (that is how it spots a split),
    so prices before a split are multiplied back up by the split ratio.'''
    stamp = lambda d: int(dt.datetime.fromisoformat(d + "T00:00:00+00:00").timestamp())
    query = "period1=%d&period2=%d&interval=1d&events=div%%2Csplits" % (stamp(start), stamp(end) + 2 * 86400)

    def one(t):
        try:
            r = _yahoo(t.replace(".", "-"), query)
            q = r["indicators"]["quote"][0]
            adj = r["indicators"]["adjclose"][0]["adjclose"]
            splits = [(_yahoo_day(s["date"], r["meta"]), s["numerator"] / s["denominator"])
                      for s in ((r.get("events") or {}).get("splits") or {}).values()]
            out = {}                                     # keyed by date, so a repeated day can't count twice
            for i, ts in enumerate(r.get("timestamp") or []):
                c, a, d = _num(q["close"][i]), _num(adj[i]), _yahoo_day(ts, r["meta"])
                if c is None or c <= 0 or not start <= d <= end:
                    continue
                k = 1.0
                for split_day, ratio in splits:
                    if d < split_day:
                        k *= ratio
                px = lambda f: round((_num(q[f][i]) or c) * k, 6)
                out[d] = {"date": d, "open": px("open"), "high": px("high"), "low": px("low"),
                          "close": px("close"), "adj_close": a if a and a > 0 else c,
                          "volume": _num(q["volume"][i]) or 0.0}
            if not out:
                return t, None, "no price history from Yahoo"
            return t, [out[d] for d in sorted(out)], None
        except Exception as ex:                          # never let one ticker kill the run
            return t, None, "fetch error: %s" % ex

    bars, errs = {}, {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for t, out, err in pool.map(one, tickers):
            if out:
                bars[t] = out
            else:
                errs[t] = err
    return bars, errs


def completed_bars(bars, now_iso):
    '''Drop today's still-forming bar. Before 4:15pm New York, any bar dated
    today (or later) is partial; after that, only later-dated bars are dropped.'''
    now = _ny_now(now_iso)
    today = now.date().isoformat()
    after_close = (now.hour, now.minute) >= (16, 15)
    out = {}
    for t, rows in bars.items():
        keep = [b for b in rows if (b["date"] <= today if after_close else b["date"] < today)]
        if keep:
            out[t] = keep
    return out


def fetch_live(tickers):
    '''Latest Yahoo quote for each ticker, against the last close BEFORE its day.'''
    def one(t):
        try:
            r = _yahoo(t.replace(".", "-"), "range=5d&interval=1d")
            m, q = r["meta"], r["indicators"]["quote"][0]
            ts, px = m["regularMarketTime"], _num(m.get("regularMarketPrice"))
            today = _yahoo_day(ts, m)
            days = [_yahoo_day(x, m) for x in r["timestamp"]]
            before = [_num(c) for d, c in zip(days, q["close"]) if d < today and _num(c)]
            if not px or not before:
                return t, None, "no live quote"
            opens = [_num(o) for d, o in zip(days, q["open"]) if d == today]
            pc = before[-1]
            return t, {"price": px, "prev_close": pc, "chg_pct": round((px / pc - 1) * 100, 2),
                       "open": opens[-1] if opens else None, "high": _num(m.get("regularMarketDayHigh")),
                       "low": _num(m.get("regularMarketDayLow")), "volume": _num(m.get("regularMarketVolume")),
                       "ts_utc": dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}, None
        except Exception as ex:
            return t, None, "quote error: %s" % ex

    live, errs = {}, {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for t, out, err in pool.map(one, list(tickers)):
            if out:
                live[t] = out
            else:
                errs[t] = err
    return live, errs


def fetch_fx(state):
    '''Latest AUD/USD rate (US$ per A$1) from Yahoo (v5.2; was EODHD).
    Returns (rate, source_note). On any failure it falls back to the last
    stored rate (or the set-up rate) and says so, so a run never stops for it.'''
    try:
        px = _num(_yahoo("AUDUSD=X", "range=5d&interval=1d")["meta"].get("regularMarketPrice"))
        if px and 0.3 < px < 1.5:                        # sanity range for AUD/USD
            state["audusd"] = round(px, 5)
            return state["audusd"], "Yahoo AUDUSD=X"
        why = "no usable rate in the reply"
    except Exception as ex:
        why = "fx error: %s" % ex
    fallback = state.get("audusd") or state["config"].get("start_audusd", 0.65768)
    return fallback, "FALLBACK (%s) — used %.5f" % (why, fallback)


# -----------------------------------------------------------------------------
# SECTION 3 — indicators the judge and the rules look at
# -----------------------------------------------------------------------------
def _rsi(vals, n=14):
    '''Wilder RSI on a list of closes; None if too short.'''
    if len(vals) < n + 1:
        return None
    gains, losses = [], []
    for a, b in zip(vals[:-1], vals[1:]):
        d = b - a
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n
    if al == 0:
        return 100.0
    return round(100 - 100 / (1 + ag / al), 1)


def _atr_pct(bars_t, n=14):
    '''NEW in v5. Average true range over n sessions as a % of the last close
    (how much the share normally swings in a day). None if too short.'''
    if len(bars_t) < n + 1:
        return None
    trs = []
    for prev, cur in zip(bars_t[-n - 1:-1], bars_t[-n:]):
        trs.append(max(cur["high"] - cur["low"], abs(cur["high"] - prev["close"]),
                       abs(cur["low"] - prev["close"])))
    return round(sum(trs) / n / bars_t[-1]["close"] * 100, 2)


def indicators(bars_t, live_t=None):
    '''Numbers for one ticker. Averages/returns/high use ADJUSTED closes (so
    splits don't fake a crash) converted back to today's raw price scale.'''
    adj = [b["adj_close"] for b in bars_t]
    last = bars_t[-1]
    factor = last["close"] / last["adj_close"] if last["adj_close"] else 1.0
    sma10 = sum(adj[-10:]) / min(10, len(adj)) * factor
    high252 = max(adj[-252:]) * factor                         # NEW: 52-week high (closing basis)
    price = live_t["price"] if live_t else last["close"]
    chg = live_t["chg_pct"] if live_t else None
    tail = bars_t[-20:]
    return {
        "bars": len(bars_t),
        "last_date": last["date"],
        "close": round(last["close"], 4),                      # last COMPLETED close (raw)
        "sma10": round(sma10, 4),
        "price": round(price, 4),                              # live if we have it
        "live": bool(live_t),
        "live_chg_pct": chg,
        "live_prev_close": live_t["prev_close"] if live_t else None,
        "prev_close_gap_pct": round((live_t["prev_close"] / last["close"] - 1) * 100, 2) if live_t else None,
        "short_up": price > sma10,                             # price above its 10-day average
        "close_above_sma10": last["close"] > sma10,
        "ret5_pct": round((adj[-1] / adj[-6] - 1) * 100, 2) if len(adj) >= 6 else None,
        "ret20_pct": round((adj[-1] / adj[-21] - 1) * 100, 2) if len(adj) >= 21 else None,
        "rsi14": _rsi(adj),
        "avg_dollar_vol20": round(sum(b["close"] * b["volume"] for b in tail) / len(tail)),
        "atr14_pct": _atr_pct(bars_t),                         # NEW: normal daily swing, %
        "high252": round(high252, 4),
        # NEW: how far today's price is from the 52-week high (0 or more = at/above it).
        "near_high_pct": round((price / high252 - 1) * 100, 2) if high252 else None,
        "history_days": min(len(bars_t), 252),                 # <252 means "high of the history we have"
    }


# -----------------------------------------------------------------------------
# SECTION 4 — settle: fills, splits, marks, stop/take-profit, kill switch
# -----------------------------------------------------------------------------
def _new_order(state, ticker, side, qty, fill_at, when, reason, est_price=None, catalyst=None):
    '''Create a queued order. fill_at="close": fills at the close of date `when`.
    fill_at="open": fills at the open of the first session AFTER date `when`.'''
    oid = "O%04d" % state["next_order_id"]
    state["next_order_id"] += 1
    o = {"id": oid, "ticker": ticker, "side": side, "qty": qty, "fill_at": fill_at,
         "date": when, "reason": reason, "est_price": est_price, "catalyst": catalyst}
    state["pending"].append(o)
    return o


def _record_trade(state, date, ticker, side, qty, price, reason, pnl=None, order_id=None,
                  fx_fee=0.0, catalyst=None):
    '''Append a fill to the trade list (T0001, T0002 ...). v5 adds fx_fee,
    fee (brokerage + FX, what the Future scorecard sums) and catalyst.'''
    brok = state["config"]["brokerage"]
    t = {"id": "T%04d" % (len(state["trades"]) + 1), "date": date, "ticker": ticker,
         "side": side, "qty": qty, "price": round(price, 4), "brokerage": brok,
         "fx_fee": _r2(fx_fee), "fee": _r2(brok + fx_fee),
         "value": _r2(qty * price), "reason": reason, "order_id": order_id,
         "catalyst": catalyst or "untagged"}
    if pnl is not None:
        t["pnl"] = _r2(pnl)
    state["trades"].append(t)
    return t


def _fill_pass(state, bars, asof, events, only_open=False):
    '''Try to fill every queued order whose fill bar now exists. Sells go first
    so their cash is there for buys filling on the same close.'''
    cfg = state["config"]
    slip, brok, fx = cfg["slippage"], cfg["brokerage"], cfg.get("fx_fee_pct", 0.0)
    keep = []
    orders = sorted(state["pending"], key=lambda o: 0 if o["side"] == "sell" else 1)
    for o in orders:
        if only_open and o["fill_at"] != "open":
            keep.append(o)
            continue
        t = o["ticker"]
        bt = bars.get(t, [])
        if o["fill_at"] == "close":
            bar = _bar_on(bt, o["date"]) if o["date"] <= asof else None
            px_raw = bar["close"] if bar else None
        else:
            nxt = [b for b in bt if o["date"] < b["date"] <= asof]
            bar = nxt[0] if nxt else None
            px_raw = bar["open"] if bar else None
        if bar is None:
            # still waiting — unless the fill date passed with no bar (halted/delisted)
            age = (dt.date.fromisoformat(asof) - dt.date.fromisoformat(o["date"])).days
            if o["date"] < asof and age > cfg["stale_order_days"]:
                events.append("CANCELLED %s %s %s: no price bar to fill on" % (o["id"], o["side"], t))
            else:
                keep.append(o)
            continue

        if o["side"] == "sell":
            p = state["positions"].get(t)
            if not p:
                events.append("CANCELLED %s sell %s: not held" % (o["id"], t))
                continue
            px = px_raw * (1 - slip)
            qty = p["qty"]
            fx_fee = qty * px * fx                              # converting the US$ back to A$
            proceeds = qty * px - brok - fx_fee
            pnl = proceeds - qty * p["avg_cost"]
            state["cash"] = _r2(state["cash"] + proceeds)
            tr = _record_trade(state, bar["date"], t, "sell", qty, px, o["reason"], pnl, o["id"],
                               fx_fee, p.get("catalyst"))
            del state["positions"][t]
            events.append("FILLED %s SELL %s %s @ %.4f, P&L US$%.2f (fees US$%.2f)" % (tr["id"], qty, t, px, pnl, brok + fx_fee))
        else:
            px = px_raw * (1 + slip)
            qty = o["qty"]
            spendable = state["cash"] - cfg.get("cash_reserve", 0)   # v5.0.2: keep the reserve at fill too
            if qty * px * (1 + fx) + brok > spendable:          # shrink to the cash we can spend
                qty = _floor_step((spendable - brok) / (px * (1 + fx)), cfg["qty_step"])
            if qty <= 0 or qty * px < cfg["min_trade_value"]:
                events.append("CANCELLED %s buy %s: not enough cash at fill" % (o["id"], t))
                continue
            fx_fee = qty * px * fx                              # converting A$ to buy in US$
            cost = qty * px + brok + fx_fee
            state["cash"] = _r2(state["cash"] - cost)
            old = state["positions"].get(t)
            if old:                                             # top-up (rare): average the cost
                nq = old["qty"] + qty
                old["avg_cost"] = (old["qty"] * old["avg_cost"] + cost) / nq
                old["qty"] = nq
            else:
                state["positions"][t] = {"ticker": t, "qty": qty, "avg_cost": cost / qty,
                                         "entry_date": bar["date"], "last_date": bar["date"],
                                         "last_close": bar["close"], "checked_through": bar["date"],
                                         "reason": o["reason"], "catalyst": o.get("catalyst") or "untagged"}
            tr = _record_trade(state, bar["date"], t, "buy", qty, px, o["reason"], None, o["id"],
                               fx_fee, o.get("catalyst"))
            events.append("FILLED %s BUY %s %s @ %.4f, cost US$%.2f incl. fees" % (tr["id"], qty, t, px, cost))
            # The SPY yardstick buys with the desk's first filled trade. In v5
            # it pays the same one-off FX fee going in, so the race is fair.
            bm = state["benchmark"]
            if bm.get("pending"):
                spy = _bar_on(bars.get(bm["ticker"], []), bar["date"])
                if spy:
                    bm["qty"] = bm["cash"] * (1 - fx) / spy["close"]
                    bm["price"] = spy["close"]
                    bm["date"] = bar["date"]
                    bm["pending"] = False
                    events.append("YARDSTICK bought %.4f SPY @ %.2f on %s (after %.1f%% FX fee)" % (bm["qty"], spy["close"], bar["date"], fx * 100))
    state["pending"] = keep


def _apply_splits(state, bars, asof, events):
    '''Rescale held shares when the adjustment factor jumps (a split).'''
    for t, p in state["positions"].items():
        bt = [b for b in bars.get(t, []) if b["date"] <= asof]
        for prev, cur in zip(bt[:-1], bt[1:]):
            if cur["date"] <= p["last_date"]:
                continue
            f_prev = prev["close"] / prev["adj_close"]
            f_cur = cur["close"] / cur["adj_close"]
            ratio = f_prev / f_cur if f_cur else 1.0
            if ratio > 1.5 or ratio < 0.67:
                p["qty"] = round(p["qty"] * ratio, 6)
                p["avg_cost"] = p["avg_cost"] / ratio
                events.append("SPLIT %s on %s: x%.4f shares" % (t, cur["date"], ratio))


# A dividend shifts the adjustment factor by its share of the price: between
# 0.02% (smaller is rounding noise) and 10% (bigger is a split or a one-off).
DIV_MIN, DIV_MAX = 0.0002, 0.10


def dividend_per_share(prev, cur):
    '''NEW in v5.1. Cash dividend per share going ex on cur's date, read from
    the adjusted closes. On an ex-date every earlier adjusted close is
    scaled by (1 - dividend / previous close), so with g = adj_close / close:
        dividend = previous close x (1 - g_prev / g_cur)
    Returns 0.0 on a normal day, on a split (handled by _apply_splits) and on
    rounding noise.'''
    try:
        g_prev = prev["adj_close"] / prev["close"]
        g_cur = cur["adj_close"] / cur["close"]
        cut = 1 - g_prev / g_cur
    except (KeyError, TypeError, ZeroDivisionError):
        return 0.0
    return prev["close"] * cut if DIV_MIN < cut < DIV_MAX else 0.0


def _pay_dividends(state, bars, asof, events):
    '''NEW in v5.1. Pay each holding, and the SPY yardstick, every dividend that
    went ex after it was bought, up to asof. A share bought at a close is owed
    dividends going ex from the next session on; one sold at an ex-date's open
    is still owed (it was held at the record close). Each holding keeps a
    div_through date, so a re-run or a missed day never pays twice or skips one.
    The cash lands in the book at the ex-date (real money arrives on the pay
    date a few weeks later; the amount is the same).'''
    wh = state["config"].get("dividend_withholding_pct", 0.15)
    log = state.setdefault("dividends", [])

    def owed(t, qty, since):
        bt = [b for b in bars.get(t, []) if b["date"] <= asof]
        got, last = [], since
        for prev, cur in zip(bt[:-1], bt[1:]):
            if cur["date"] <= since:
                continue
            last = cur["date"]
            d = dividend_per_share(prev, cur)
            if d > 0:
                gross = qty * d
                got.append({"date": cur["date"], "ticker": t, "qty": round(qty, 6), "per_share": round(d, 4),
                            "gross": _r2(gross), "tax": _r2(gross - _r2(gross * (1 - wh))), "net": _r2(gross * (1 - wh))})
        return got, last                      # no bars (failed fetch): last stays put, tried again next run

    for t, p in state["positions"].items():
        got, p["div_through"] = owed(t, p["qty"], p.get("div_through", p["entry_date"]))
        for g in got:
            state["cash"] = _r2(state["cash"] + g["net"])
            p["dividends"] = _r2(p.get("dividends", 0) + g["net"])
            log.append(g)
            events.append("DIVIDEND %s ex %s: US$%.4f a share x %s = US$%.2f, less US$%.2f US tax = US$%.2f"
                          % (t, g["date"], g["per_share"], g["qty"], g["gross"], g["tax"], g["net"]))
    bm = state["benchmark"]
    if not bm.get("pending") and bm.get("qty"):
        got, bm["div_through"] = owed(bm["ticker"], bm["qty"], bm.get("div_through", bm["date"]))
        for g in got:
            bm["dividends"] = _r2(bm.get("dividends", 0) + g["net"])
            events.append("YARDSTICK DIVIDEND %s ex %s: US$%.4f a share = US$%.2f after US tax"
                          % (bm["ticker"], g["date"], g["per_share"], g["net"]))


def settle(state, bars, asof, audusd=None):
    '''Bring the book up to date with completed sessions up to asof:
    splits -> dividends -> fills -> stop/take-profit checks -> next-open fills ->
    dividends on anything just bought -> marks -> kill switch -> snapshot. v5: the snapshot also carries the AUD/USD rate
    and A$ values (audusd = US$ per A$1, from fetch_fx). Returns events.'''
    cfg = state["config"]
    events = []
    _apply_splits(state, bars, asof, events)
    _pay_dividends(state, bars, asof, events)              # v5.1: before fills, so an ex-date open sale still gets paid
    _fill_pass(state, bars, asof, events)

    # stop-loss / take-profit on each completed close since last checked
    for t, p in list(state["positions"].items()):
        if any(o["ticker"] == t and o["side"] == "sell" for o in state["pending"]):
            continue
        stop = p["avg_cost"] * (1 - cfg["stop_loss_pct"])
        tp = p["avg_cost"] * (1 + cfg["take_profit_pct"])
        for b in bars.get(t, []):
            if b["date"] <= p.get("checked_through", p["entry_date"]) or b["date"] > asof:
                continue
            p["checked_through"] = b["date"]
            if b["close"] <= stop:
                _new_order(state, t, "sell", p["qty"], "open", b["date"],
                           "stop-loss: close %.4f <= stop %.4f" % (b["close"], stop), None, p.get("catalyst"))
                events.append("STOP-LOSS hit %s on %s close %.4f" % (t, b["date"], b["close"]))
                break
            if b["close"] >= tp:
                _new_order(state, t, "sell", p["qty"], "open", b["date"],
                           "take-profit: close %.4f >= target %.4f" % (b["close"], tp), None, p.get("catalyst"))
                events.append("TAKE-PROFIT hit %s on %s close %.4f" % (t, b["date"], b["close"]))
                break
    _fill_pass(state, bars, asof, events, only_open=True)  # a missed day's next-open fill
    _pay_dividends(state, bars, asof, events)              # v5.1: shares (or SPY) bought in this catch-up

    # mark every holding at its latest completed close
    for t, p in state["positions"].items():
        b = _last_bar_upto(bars.get(t, []), asof)
        if b:
            p["last_close"], p["last_date"] = b["close"], b["date"]
    equity = state["cash"] + sum(p["qty"] * p["last_close"] for p in state["positions"].values())
    state["peak_equity"] = max(state.get("peak_equity", equity), equity)
    dd = 1 - equity / state["peak_equity"] if state["peak_equity"] else 0.0

    if not state["kill_switch"] and dd >= cfg["kill_switch_drawdown"]:
        state["kill_switch"] = True
        events.append("KILL SWITCH: equity US$%.2f is %.1f%% below peak US$%.2f" % (equity, dd * 100, state["peak_equity"]))
        for t, p in state["positions"].items():
            if not any(o["ticker"] == t and o["side"] == "sell" for o in state["pending"]):
                _new_order(state, t, "sell", p["qty"], "open", asof, "kill switch", None, p.get("catalyst"))

    bm = state["benchmark"]
    if bm.get("pending"):
        bench = bm["cash"]
    else:
        sb = _last_bar_upto(bars.get(bm["ticker"], []), asof)
        bench = (bm["qty"] * sb["close"] if sb else bm["cash"]) + bm.get("dividends", 0)   # v5.1: SPY's dividends count too

    rate = audusd or state.get("audusd") or cfg.get("start_audusd", 0.65768)
    snap = {"date": asof, "equity": _r2(equity), "cash": _r2(state["cash"]),
            "benchmark": _r2(bench), "drawdown_pct": round(dd * 100, 2),
            "positions": len(state["positions"]),
            # NEW in v5: what the same numbers are worth in Australian dollars
            "audusd": round(rate, 5), "equity_aud": _r2(equity / rate),
            "benchmark_aud": _r2(bench / rate), "start_aud": _r2(cfg["start_cash"] / cfg.get("start_audusd", rate))}
    state["snapshots"] = [s for s in state["snapshots"] if s["date"] != asof] + [snap]
    state["snapshots"].sort(key=lambda s: s["date"])
    return events


# -----------------------------------------------------------------------------
# SECTION 5 — decide: today's sells and buys from the AI signals + indicators
# -----------------------------------------------------------------------------
def _size_pct(cfg, i):
    '''NEW in v5 (idea 6, risk sizing). Share of equity for one buy:
    risk budget / expected swing, where the swing is the bigger of the -10%
    stop and atr_mult x ATR14%. Capped at max_position_pct (33%).
    Example: ATR 3% -> swing 10% -> 3%/10% = 30%; ATR 8% -> 16% -> 18.75%.'''
    swing = cfg["stop_loss_pct"]
    if i.get("atr14_pct"):
        swing = max(swing, cfg.get("atr_mult", 2.0) * i["atr14_pct"] / 100)
    return min(cfg["max_position_pct"], cfg.get("risk_per_trade_pct", cfg["max_position_pct"]) / swing)


def _rank_key(cfg, s, i):
    '''NEW in v5 (idea 5). Higher is looked at first: score x confidence,
    plus a bonus when the price is within near_high_pct of its 52-week high.'''
    k = s.get("score", 0) * s.get("confidence", 0)
    nh = (i or {}).get("near_high_pct")
    if nh is not None and nh >= -cfg.get("near_high_pct", 5.0):
        k += cfg.get("near_high_bonus", 0.0)
    return k


def decide(state, signals, ind, bars, now_iso):
    '''signals[t] = {score -1..1, confidence 0..1, reason, catalyst}. Queues
    orders that fill at TODAY's close (the run is mid-morning: no look-ahead).
    Returns {actions, queued, rejected, equity_est, cash_projected, sizes}.'''
    cfg = state["config"]
    today = _ny_now(now_iso).date().isoformat()
    bm_bars = bars.get(cfg.get("benchmark", "SPY")) or []    # a failed SPY fetch must not crash decide()
    asof = bm_bars[-1]["date"] if bm_bars else today
    slip, brok, fx = cfg["slippage"], cfg["brokerage"], cfg.get("fx_fee_pct", 0.0)
    actions, rejected, queued, sizes = {}, {}, [], {}

    def px_of(t, p=None):
        i = ind.get(t)
        return i["price"] if i else (p["last_close"] if p else None)

    # ---- 5a. exits for what we hold -----------------------------------------
    for t, p in list(state["positions"].items()):
        q = [o for o in state["pending"] if o["ticker"] == t and o["side"] == "sell"]
        if q:
            actions[t] = "Sell queued: %s (fills at next open)" % q[0]["reason"]
            continue
        hd = held_days(state, bars, t, asof)
        i, s = ind.get(t), signals.get(t)
        why = None
        if hd >= cfg["max_hold_days"]:
            why = "time stop: held %d trading days" % hd
        elif s and s.get("score", 0) <= cfg["sell_max_score"]:
            why = "AI exit: score %.2f <= %.2f (%s)" % (s["score"], cfg["sell_max_score"], s.get("reason", ""))
        elif i and hd >= cfg["min_hold_days"] and not i["close_above_sma10"]:
            why = "trend exit: last close %.4f below 10-day average %.4f" % (i["close"], i["sma10"])
        if why:
            o = _new_order(state, t, "sell", p["qty"], "close", today, why, px_of(t, p), p.get("catalyst"))
            queued.append(o)
            actions[t] = "Sell queued: %s (fills at %s close)" % (why, today)
        else:
            actions[t] = "Hold"

    # ---- 5b. buys -------------------------------------------------------------
    equity = state["cash"] + sum(p["qty"] * (px_of(t, p) or p["last_close"])
                                 for t, p in state["positions"].items())
    selling_today = {o["ticker"] for o in state["pending"] if o["side"] == "sell"}
    proceeds = sum(state["positions"][o["ticker"]]["qty"] * (o["est_price"] or 0) * (1 - slip) * (1 - fx) - brok
                   for o in state["pending"]
                   if o["side"] == "sell" and o["fill_at"] == "close" and o["date"] == today
                   and o["ticker"] in state["positions"])
    reserved = sum(o["qty"] * (o["est_price"] or 0) * (1 + slip) * (1 + fx) + brok
                   for o in state["pending"] if o["side"] == "buy")
    # v5.0.2: never plan buys with the last cash_reserve US$ (kept spare for a fresh idea)
    cash_free = state["cash"] - reserved + proceeds - cfg.get("cash_reserve", 0)
    occupied = (len([t for t in state["positions"] if t not in selling_today])
                + len({o["ticker"] for o in state["pending"] if o["side"] == "buy"}))
    buys_today = len([o for o in state["pending"] if o["side"] == "buy" and o["date"] == today])

    held_or_pending = set(state["positions"]) | {o["ticker"] for o in state["pending"]}
    cands = [t for t in signals if t not in held_or_pending and t != cfg.get("benchmark", "SPY")]
    cands.sort(key=lambda t: -_rank_key(cfg, signals[t], ind.get(t)))
    allowed = cfg.get("buy_catalysts")

    for t in cands:
        s, i = signals[t], ind.get(t)
        cat = s.get("catalyst") or "untagged"
        why = None
        if i is None:
            why = "No buy: no price history"
        elif i["bars"] < cfg["min_bars"]:
            why = "No buy: only %d days of price history (need %d)" % (i["bars"], cfg["min_bars"])
        elif cat not in (allowed or []):                         # NEW in v5 (idea 3); an empty list buys nothing
            why = "No buy: catalyst '%s' is not on the buy list (%s)" % (cat, ", ".join(allowed or []) or "empty")
        elif s.get("score", 0) < cfg["buy_min_score"]:
            why = "No buy: score below %.1f" % cfg["buy_min_score"]
        elif s.get("confidence", 0) < cfg["buy_min_confidence"]:
            why = "No buy: confidence %.2f below %.1f" % (s.get("confidence", 0), cfg["buy_min_confidence"])
        elif not i["live"] or i["live_chg_pct"] is None:
            why = "No buy: no live price"
        elif i["live_chg_pct"] < cfg["min_gap_pct"]:
            why = "No buy: up only %.1f%% today (need %d-%d%%)" % (i["live_chg_pct"], cfg["min_gap_pct"], cfg["max_chase_pct"])
        elif i["live_chg_pct"] > cfg["max_chase_pct"]:
            why = "No buy: up %.1f%% today, above the %d%% chase limit" % (i["live_chg_pct"], cfg["max_chase_pct"])
        elif not i["short_up"]:
            why = "No buy: price not above its 10-day average"
        elif i["price"] < cfg["min_price"] or i["avg_dollar_vol20"] < cfg["min_avg_dollar_volume"]:
            why = "No buy: below price/liquidity floor"
        elif state["kill_switch"]:
            why = "No buy: kill switch on"
        elif buys_today >= cfg["max_new_buys_per_day"]:
            why = "No buy: already %d buys today (limit %d)" % (buys_today, cfg["max_new_buys_per_day"])
        elif occupied >= cfg["max_positions"]:
            why = "No buy: all %d slots full" % cfg["max_positions"]
        if why is None:
            pct = _size_pct(cfg, i)                              # NEW in v5 (idea 6)
            target = min(pct * equity, cash_free)
            qty = _floor_step((target - brok) / (i["price"] * (1 + slip) * (1 + fx)), cfg["qty_step"])
            if qty <= 0 or qty * i["price"] < cfg["min_trade_value"]:
                why = "No buy: only US$%.2f free after the US$%d cash reserve (min trade US$%d)" % (
                    max(target, 0), cfg.get("cash_reserve", 0), cfg["min_trade_value"])
        if why:
            rejected[t] = why
            actions[t] = why
            continue
        o = _new_order(state, t, "buy", qty, "close", today, s.get("reason", ""), i["price"], cat)
        queued.append(o)
        est = qty * i["price"] * (1 + slip) * (1 + fx) + brok
        sizes[t] = round(pct * 100, 1)
        cash_free -= est
        occupied += 1
        buys_today += 1
        actions[t] = "Buy %s queued, %.0f%% size (fills at %s close)" % (qty, pct * 100, today)

    return {"actions": actions, "queued": queued, "rejected": rejected, "sizes": sizes,
            "equity_est": _r2(equity), "cash_projected": _r2(cash_free)}
