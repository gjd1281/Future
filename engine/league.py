# =============================================================================
# engine/league.py  —  THE LEAGUE (13 desks), league engine v1.4
# -----------------------------------------------------------------------------
# WHAT: runs nine extra FAKE-MONEY desks beside Gavin Duffy's original US share
#       desk, so ten trading styles race each other and SPY. US$1,000 each.
# WHY:  17 Dec 2026, Gavin: "Do 10 trade styles with $1k each. Show in app."
#       The aim is learning which style (if any) deserves real money later.
# HOW IT FITS:
#   * Desk 1 "Old Faithful" is the original desk. Its rules live in engine.py and
#     are NOT touched here; this file only copies its numbers into the app file.
#   * Desks 2-3 trade on news. They reuse engine.py's own settle()/decide() with
#     their own books, so they see exactly the same news scores as desk 1.
#   * Desks 4-10 are pure price rules on fixed lists (UNIVERSE / FUNDS). No AI
#     judgement, so they can be back-tested and replayed after a missed day.
# COSTS (same as desk 1, every fill): US$3 brokerage + 0.5% currency + 0.1% slippage.
# TIMING: a rule looks at a finished day's close and trades the NEXT session
#   (stops and take-profits at its open, everything else at its close), so no
#   desk ever uses a price it could not have known.
# v1.1 (18 Dec 2026, Gavin's OK): league gains count from LEVEL_DATE's close, the
#   day desks 2-10 and SPY first bought. v1.0 counted desk 1 from the day before,
#   so it banked one day's move while the rest sat in cash. Scoring only: no
#   trade, price, fee or trading rule changed. index.html uses the same date.
# v1.2 (21 Dec 2026, Gavin: "Yeah, okay, do it"): DIVIDENDS. Desks 4-10 and the
#   SPY yardstick are paid each holding's cash dividend at its ex-date, less 15%
#   US withholding tax, read from the adjusted closes (dividend_cut). Desks 1-3
#   get the same through engine.py v5.1. Before this, an ex-date price drop
#   counted as a loss. Trading rules, fees and scoring dates are untouched.
# v1.3 (23 Dec 2026, Gavin: "Yep"): FAST LEARNER HOLDS LONGER. It no longer sells
#   because a share closes below its 10-day average, and it holds up to 60 trading
#   days, not 20. The 10% stop, 25% target, bad-news exit and swap rule all stay.
#   WHY: fees. A back-test of a stand-in for these desks (any 5-25% jump in 101 big
#   shares, 200 three-month windows, Oct 2018 - Dec 2026, fees paid) averaged -7.8%
#   on the old exits (15 closed trades, 14.8% lost to costs) and +0.3% holding
#   longer (4 trades, 4.8%). SPY made +3.4%, so this narrows the gap, no more.
#   The stand-in could not read news, so the live desk is the real test.
#   Desks 1 and 3 are untouched: Old Faithful stays the fair comparison.
# v1.4 (23 Dec 2026, Gavin: "Add all"): THREE SQUAD DESKS (11-13) that pick from what
#   the other desks hold, so every system feeds them. Nothing restarted: desks 1-10
#   and their books are untouched; each new desk starts with US$1,000 on the first
#   session played after this change, and is scored against SPY from ITS OWN start.
#   * The Selectors (vote): holds up to 3 shares that 2+ desks hold, most votes first.
#   * Bandwagon (follow the leader): copies the holdings of the desk furthest ahead
#     of SPY over the last 10 sessions.
#   * The Coach (core + picks): 50% always in SPY; 2 picks (25% each) from the most
#     votes, weighted by each desk's form vs SPY once 20 sessions exist; a pick must
#     be above its 10-day average and not have a news score of -0.3 or lower; while
#     Weather Watcher sits in cash a pick needs 2+ votes; a pick is swapped only for
#     one with 2+ more votes. Votes: desks 1-9 (Dartboard is the luck test, no vote);
#     a share with a sell already queued doesn't count.
#   All three: check once a week (first session of the week); between checks they
#   only sell on a 10% stop-loss (The Coach's SPY base has no stop). Same fees.
# NEVER talks to a broker. Fake money only.
# =============================================================================
import copy, json, random, base64, datetime as dt
import numpy as np
import pandas as pd

LEAGUE_VERSION = "1.4"
FAST_HOLD_DAYS = 60                 # v1.3: Fast Learner's time limit in trading days (desks 1 and 3 keep 20)
LEVEL_DATE = "2026-12-17"          # every desk's league gain counts from this US close
COST = {"brokerage": 3.0, "fx": 0.005, "slip": 0.001, "min_trade": 100.0, "kill": 0.35,
        "div_tax": 0.15}                 # v1.2: US tax kept from dividends (W-8BEN rate), same as engine.py
DIV_MIN, DIV_MAX = 0.0002, 0.10          # v1.2: same dividend band as engine.py (outside it: noise or a split)
START_CASH = 1000.0

# ---- What the price-rule desks may buy --------------------------------------
# Big, liquid US companies across sectors (winners AND strugglers).
UNIVERSE = """AAPL MSFT NVDA AMZN GOOGL META AVGO TSLA ORCL CRM ADBE AMD INTC CSCO QCOM TXN IBM MU AMAT NFLX
DIS CMCSA T VZ TMUS JPM BAC WFC C GS MS BLK SCHW AXP V MA PYPL BRK-B UNH JNJ LLY PFE MRK ABBV BMY AMGN GILD TMO
ABT MDT ISRG CVS PG KO PEP COST WMT TGT HD LOW MCD SBUX NKE MDLZ CL PM MO XOM CVX COP SLB OXY LIN FCX NEM CAT DE
HON GE BA LMT RTX UPS FDX UNP MMM EMR NEE DUK SO AMT PLD SPG GM F BKNG INTU NOW LRCX DHR KHC""".split()
# Exchange-traded funds: whole markets, sectors, gold, bonds.
FUNDS = "SPY QQQ IWM EFA EEM XLK XLF XLE XLV XLI XLP XLU XLY XLB GLD TLT".split()

# ---- The ten desks: names and plain-English rules shown in the app ----------
DESKS = [
 {"id": "old_faithful", "name": "Old Faithful", "style": "Earnings jumps",
  "how": "The original desk. Buys shares jumping 5-25% on good earnings news. Up to 3 at once.",
  "exits": "Sells 10% under cost, 25% over cost, below the 10-day average, or after 20 trading days."},
 {"id": "fast_learner", "name": "Fast Learner", "style": "Earnings jumps, smarter",
  "how": "Same buys as Old Faithful, but holds longer to save fees, keeps a third in cash around Fed and inflation news, and swaps out its weakest loser when a better share turns up.",
  "exits": "Sells 10% under cost, 25% over cost, on bad news, on a swap, or after 60 trading days. Rule changed 23 Dec 2026."},
 {"id": "headline_hunter", "name": "Headline Hunter", "style": "Any big news",
  "how": "Buys 5-25% jumps on any solid news: earnings, trial results, contracts, upgrades or deals. Up to 3 at once.",
  "exits": "Same as Old Faithful."},
 {"id": "bargain_bin", "name": "Bargain Bin", "style": "Buy the dip",
  "how": "Buys big companies in a long-term uptrend that have dropped 8% or more in 10 trading days. Up to 3 at once.",
  "exits": "Sells 12% under cost, 12% over cost, or after 30 trading days."},
 {"id": "high_flyer", "name": "High Flyer", "style": "New highs",
  "how": "Buys big companies that jump 2% or more to a new 52-week high. Up to 3 at once.",
  "exits": "Sells once a share closes 15% below its best close since it was bought."},
 {"id": "front_runner", "name": "Front Runner", "style": "Back the strongest",
  "how": "Holds the 3 big companies with the best last 6 months. Checks once a month.",
  "exits": "Sells at the monthly check if a share has left the top 10."},
 {"id": "steady_eddie", "name": "Steady Eddie", "style": "Calm and boring",
  "how": "Holds 3 of the calmest big companies that are still trending up. Checks every 3 months.",
  "exits": "Sells at the check if a share is no longer calm or has lost its uptrend."},
 {"id": "slow_coach", "name": "Slow Coach", "style": "Strongest funds",
  "how": "Holds the 2 strongest market funds (sectors, countries, gold, bonds). Checks once a month.",
  "exits": "Sells at the monthly check if a fund leaves the top 4 or loses its uptrend."},
 {"id": "weather_watcher", "name": "Weather Watcher", "style": "Market on or off",
  "how": "Holds the whole US market (SPY) when it is above its 200-day average, and sits in cash when it is below. Checks once a week.",
  "exits": "Sells at the weekly check if SPY is below its 200-day average."},
 {"id": "dartboard", "name": "Dartboard", "style": "Random picks",
  "how": "Buys 3 big companies at random. It is the luck test: a style that can't beat this isn't adding anything.",
  "exits": "Sells 10% under cost, 25% over cost, or after 20 trading days."},
 # v1.4 squad desks: they pick from what desks 1-9 hold
 {"id": "the_selectors", "name": "The Selectors", "style": "Vote of the desks",
  "how": "Holds up to 3 shares that two or more of the other desks own, most votes first. Checks once a week. Started 23 Dec 2026.",
  "exits": "Sells 10% under cost, or at the weekly check if fewer than two desks still hold it."},
 {"id": "bandwagon", "name": "Bandwagon", "style": "Follow the leader",
  "how": "Copies the holdings of whichever desk is furthest ahead of SPY over the last 10 trading days. Checks once a week. Started 23 Dec 2026.",
  "exits": "Sells 10% under cost, or at the weekly check if the leading desk no longer holds it."},
 {"id": "the_coach", "name": "The Coach", "style": "SPY plus the squad's picks",
  "how": "Keeps half in SPY at all times. The other half goes into the 2 shares the desks back most (in-form desks count for more), if they are above their 10-day average and the news isn't bad. Checks once a week. Started 23 Dec 2026.",
  "exits": "A pick sells 10% under cost, on bad news, if no desk holds it, or when swapped for one with 2+ more votes. The SPY half is never sold."},
]
SLOTS = {"bargain_bin": 3, "high_flyer": 3, "front_runner": 3, "steady_eddie": 3,
         "slow_coach": 2, "weather_watcher": 1, "dartboard": 3,
         "the_selectors": 3, "bandwagon": 3, "the_coach": 3}           # v1.4
NEWS_DESKS = ["fast_learner", "headline_hunter"]
r2 = lambda x: round(float(x) + 0.0, 2)


# -----------------------------------------------------------------------------
# SECTION 1 — price panel: every series lined up on SPY's trading calendar
# -----------------------------------------------------------------------------
class Panel:
    """bars = {ticker: [{date, open, close, adj_close}...]} (engine.fetch_bars shape).
    total_return=True (back-test only) trades at dividend-adjusted prices."""
    def __init__(self, bars, total_return=False):
        self.dates = [b["date"] for b in bars["SPY"]]
        self.pos = {d: i for i, d in enumerate(self.dates)}
        def grid(f):
            return pd.DataFrame({t: pd.Series({b["date"]: f(b) for b in rows}) for t, rows in bars.items()}
                                ).reindex(self.dates).astype(float)
        C, O, A = grid(lambda b: b["close"]), grid(lambda b: b["open"]), grid(lambda b: b["adj_close"])
        if total_return:
            O, C = O * A / C, A.copy()
        self.C, self.O, self.M = C, O, C.ffill()          # M = last known price, for valuing
        self.F = (C / A).ffill()                          # jumps when a share splits
        S = A.ffill(limit=3)                              # signals use adjusted prices
        self.chg = S.pct_change(fill_method=None)
        self.ret10, self.ret126 = S / S.shift(10) - 1, S / S.shift(126) - 1
        self.up200 = S > S.rolling(200).mean()
        self.newhigh = S >= S.rolling(252).max()
        self.vol = self.chg.rolling(252, min_periods=240).std()

    def row(self, frame, i, names):
        """One day's values for some tickers, missing ones dropped."""
        s = getattr(self, frame).iloc[i]
        return s[[t for t in names if t in s.index]].dropna()


# -----------------------------------------------------------------------------
# SECTION 2 — one desk's book: new, fill, value
# -----------------------------------------------------------------------------
def new_book():
    return {"cash": START_CASH, "positions": {}, "pending": [], "trades": [], "snapshots": [],
            "peak": START_CASH, "kill_switch": False, "last_check": None}

def _trade(bk, date, t, side, qty, px, reason, pnl=None):
    fx = qty * px * COST["fx"]
    tr = {"id": "T%04d" % (len(bk["trades"]) + 1), "date": date, "ticker": t, "side": side, "qty": round(qty, 6),
          "price": round(px, 4), "brokerage": COST["brokerage"], "fx_fee": r2(fx), "fee": r2(fx + COST["brokerage"]),
          "value": r2(qty * px), "reason": reason}
    if pnl is not None: tr["pnl"] = r2(pnl)
    bk["trades"].append(tr)

def _fill(bk, P, i):
    """Fill orders decided on an earlier day. Opens first, then closes; sells before buys."""
    date, keep = P.dates[i], []
    order = {("open", "sell"): 0, ("open", "buy"): 1, ("close", "sell"): 2, ("close", "buy"): 3}
    for o in sorted(bk["pending"], key=lambda o: order[(o["fill_at"], o["side"])]):
        t = o["ticker"]
        frame = P.O if o["fill_at"] == "open" else P.C
        px = frame.at[date, t] if t in frame.columns else np.nan
        if o["signal_date"] >= date or not (px > 0):
            age = (dt.date.fromisoformat(date) - dt.date.fromisoformat(o["signal_date"])).days
            if age <= 7: keep.append(o)                   # halted: wait up to a week, then drop
            continue
        if o["side"] == "sell":
            p = bk["positions"].pop(t, None)
            if not p: continue
            px *= 1 - COST["slip"]
            got = p["qty"] * px * (1 - COST["fx"]) - COST["brokerage"]
            bk["cash"] = r2(bk["cash"] + got)
            _trade(bk, date, t, "sell", p["qty"], px, o["reason"], got - p["qty"] * p["avg_cost"])
        else:
            px *= 1 + COST["slip"]
            spend = min(o["spend"], bk["cash"])           # never spends more than the cash there is
            qty = int((spend - COST["brokerage"]) / (px * (1 + COST["fx"])) * 1e4) / 1e4
            if qty * px < COST["min_trade"] or t in bk["positions"]: continue
            cost = qty * px * (1 + COST["fx"]) + COST["brokerage"]
            bk["cash"] = r2(bk["cash"] - cost)
            bk["positions"][t] = {"qty": qty, "avg_cost": cost / qty, "entry_date": date,
                                  "best": float(P.M.at[date, t]), "reason": o["reason"]}
            _trade(bk, date, t, "buy", qty, px, o["reason"])
    bk["pending"] = keep

def dividend_cut(P, t, i):
    """v1.2: cash dividend per share going ex on day i, read from the adjusted closes
    (F = close / adjusted, so a dividend lowers F by its share of the previous close).
    The same sum as engine.py's dividend_per_share. 0.0 when there is none; always 0.0
    for a total_return back-test panel, whose prices already include dividends."""
    if not i or t not in P.F.columns: return 0.0
    f0, f1 = float(P.F[t].iloc[i - 1]), float(P.F[t].iloc[i])
    if not (f0 > 0 and f1 > 0): return 0.0
    cut = 1 - f1 / f0
    return float(P.M[t].iloc[i - 1]) * cut if DIV_MIN < cut < DIV_MAX else 0.0

def _pay_dividends(bk, P, i):
    """v1.2: every holding owned at the previous close is paid its dividend going ex today."""
    for t, p in bk["positions"].items():
        d = dividend_cut(P, t, i)
        if d <= 0: continue
        gross = p["qty"] * d; net = r2(gross * (1 - COST["div_tax"]))
        bk["cash"] = r2(bk["cash"] + net)
        bk.setdefault("dividends", []).append({"date": P.dates[i], "ticker": t, "qty": round(p["qty"], 6), "per_share": round(d, 4),
                                               "gross": r2(gross), "tax": r2(gross - net), "net": net})

def _value(bk, P, i):
    return bk["cash"] + sum(p["qty"] * float(P.M.at[P.dates[i], t]) for t, p in bk["positions"].items())


# -----------------------------------------------------------------------------
# SECTION 3 — the seven price-rule styles. Each returns (sells, buys):
#   sells = {ticker: (fill_at, reason)}, buys = [(ticker, reason)] best first
# -----------------------------------------------------------------------------
def _cost_exits(bk, P, i, stop, tp, days):
    """Shared exits measured against cost (which includes fees)."""
    out = {}
    for t, p in bk["positions"].items():
        c, held = float(P.M.at[P.dates[i], t]), i - P.pos.get(p["entry_date"], i)
        if c <= p["avg_cost"] * (1 - stop): out[t] = ("open", "stop-loss: %.0f%% under cost" % (stop * 100))
        elif c >= p["avg_cost"] * (1 + tp): out[t] = ("open", "take-profit: %.0f%% over cost" % (tp * 100))
        elif held >= days: out[t] = ("close", "time limit: held %d trading days" % held)
    return out

def _due(bk, P, i, every):
    """Is a calendar check due? month / week = first close in a new one; a number = that many sessions."""
    last = bk["last_check"]
    if last is None: return True
    a, b = dt.date.fromisoformat(last), dt.date.fromisoformat(P.dates[i])
    if every == "month": return (a.year, a.month) != (b.year, b.month)
    if every == "week": return a.isocalendar()[:2] != b.isocalendar()[:2]
    return i - P.pos.get(last, -10**6) >= every

def bargain_bin(bk, P, i, seed):
    d = P.row("ret10", i, UNIVERSE); up = P.row("up200", i, UNIVERSE)
    d = d[(d <= -0.08) & up.reindex(d.index).astype(bool)].sort_values()
    return _cost_exits(bk, P, i, .12, .12, 30), [(t, "down %.1f%% in 10 days, long-term trend still up" % (-v * 100)) for t, v in d.items()]

def high_flyer(bk, P, i, seed):
    sells = {}
    for t, p in bk["positions"].items():
        c = float(P.M.at[P.dates[i], t]); p["best"] = max(p["best"], c)
        if c <= p["best"] * .85: sells[t] = ("open", "15% below its best close")
    c = P.row("chg", i, UNIVERSE); hi = P.row("newhigh", i, UNIVERSE)
    c = c[(c >= .02) & hi.reindex(c.index).astype(bool)].sort_values(ascending=False)
    return sells, [(t, "up %.1f%% to a new 52-week high" % (v * 100)) for t, v in c.items()]

def _ranked(bk, P, i, ranks, keep_n, note):
    """Hold the best of a ranking; keep a holding while it stays in the top keep_n (saves fees)."""
    bk["last_check"] = P.dates[i]
    top = list(ranks.index[:keep_n])
    sells = {t: ("close", "dropped out of the top %d" % keep_n) for t in bk["positions"] if t not in top}
    return sells, [(t, note(v)) for t, v in ranks.items()]

def front_runner(bk, P, i, seed):
    if not _due(bk, P, i, "month"): return {}, []
    r = P.row("ret126", i, UNIVERSE).sort_values(ascending=False)
    return _ranked(bk, P, i, r[r > 0], 10, lambda v: "6-month return %+.0f%%" % (v * 100))

def steady_eddie(bk, P, i, seed):
    if not _due(bk, P, i, 63): return {}, []
    v = P.row("vol", i, UNIVERSE); up = P.row("up200", i, UNIVERSE)
    v = v[up.reindex(v.index).fillna(False).astype(bool)].sort_values()
    return _ranked(bk, P, i, v, 15, lambda x: "calm: usual daily move %.1f%%" % (x * 100))

def slow_coach(bk, P, i, seed):
    if not _due(bk, P, i, "month"): return {}, []
    r = P.row("ret126", i, FUNDS); up = P.row("up200", i, FUNDS)
    r = r[(r > 0) & up.reindex(r.index).astype(bool)].sort_values(ascending=False)
    return _ranked(bk, P, i, r, 4, lambda v: "6-month return %+.0f%%" % (v * 100))

def weather_watcher(bk, P, i, seed):
    if not _due(bk, P, i, "week"): return {}, []
    bk["last_check"] = P.dates[i]
    if bool(P.up200["SPY"].iloc[i]): return {}, [("SPY", "market above its 200-day average")]
    return ({"SPY": ("close", "market below its 200-day average")} if "SPY" in bk["positions"] else {}), []

def dartboard(bk, P, i, seed):
    names = sorted(P.row("chg", i, UNIVERSE).index)
    random.Random("%s|%s" % (seed, P.dates[i])).shuffle(names)      # same date -> same darts, so it can be checked
    return _cost_exits(bk, P, i, .10, .25, 20), [(t, "random pick") for t in names]

RULES = {"bargain_bin": bargain_bin, "high_flyer": high_flyer, "front_runner": front_runner, "steady_eddie": steady_eddie,
         "slow_coach": slow_coach, "weather_watcher": weather_watcher, "dartboard": dartboard}


# -----------------------------------------------------------------------------
# SECTION 3b — v1.4 squad desks: they pick from what the other desks hold.
#   advance_meta() fills CTX (votes, form, leader, news scores) before each step.
#   CTX["decide"] is True only on the newest session of a run: on catch-up days
#   they just fill orders and watch stops, because the other desks' holdings
#   for those past days are not kept.
# -----------------------------------------------------------------------------
META_IDS = ["the_selectors", "bandwagon", "the_coach"]
VOTERS = ["old_faithful", "fast_learner", "headline_hunter", "bargain_bin", "high_flyer",
          "front_runner", "steady_eddie", "slow_coach", "weather_watcher"]    # Dartboard: luck test, no vote
CTX = {}

def _stops(bk, P, i, keep=()):
    """10% stop-loss only (no target, no time limit). keep = holdings with no stop (The Coach's SPY)."""
    return {t: x for t, x in _cost_exits(bk, P, i, .10, 99.0, 10**6).items() if t not in keep}

def _above10(P, t, i):
    """Last close above its own 10-session average (unadjusted closes, like engine.py)."""
    c = P.M[t].iloc[max(0, i - 9): i + 1]
    return len(c) == 10 and float(P.M[t].iloc[i]) > float(c.mean())

def the_selectors(bk, P, i, seed):
    sells = _stops(bk, P, i)
    if not CTX.get("decide") or not _due(bk, P, i, "week"): return sells, []
    bk["last_check"] = P.dates[i]; v = CTX["votes"]
    for t in bk["positions"]:
        if v.get(t, 0) < 2 and t not in sells: sells[t] = ("close", "fewer than 2 desks hold it now")
    r10 = lambda t: float(P.ret10[t].iloc[i]) if t in P.ret10.columns and pd.notna(P.ret10[t].iloc[i]) else 0.0
    pick = sorted([t for t, n in v.items() if n >= 2 and t in P.M.columns], key=lambda t: (-v[t], -r10(t)))
    return sells, [(t, "held by %d desks" % v[t]) for t in pick]

def bandwagon(bk, P, i, seed):
    sells = _stops(bk, P, i)
    if not CTX.get("decide") or not _due(bk, P, i, "week"): return sells, []
    bk["last_check"] = P.dates[i]
    lead, g = CTX["leader"]; team = [t for t in CTX["team"] if t in P.M.columns][:3]
    bk["leader"] = lead
    if not lead: return sells, []
    for t in bk["positions"]:
        if t not in team and t not in sells: sells[t] = ("close", "%s no longer holds it" % CTX["names"][lead])
    w = 1 / max(1, len(team))
    return sells, [(t, "copying %s, the desk furthest ahead of SPY lately (%+.1f%%)" % (CTX["names"][lead], g * 100), w) for t in team]

def the_coach(bk, P, i, seed):
    sells, buys = _stops(bk, P, i, keep=("SPY",)), []
    if "SPY" not in bk["positions"]:
        buys.append(("SPY", "the base: half always in the US market", 0.5))
    if not CTX.get("decide") or not _due(bk, P, i, "week"): return sells, buys
    bk["last_check"] = P.dates[i]
    v, sig = CTX["wvotes"], CTX["signals"]; need = 2.0 if CTX["ww_cash"] else 1.0
    bad = lambda t: bool(sig.get(t)) and float(sig[t].get("score", 0)) <= -0.3
    picks = [t for t in bk["positions"] if t != "SPY" and t not in sells]
    for t in list(picks):
        if v.get(t, 0) <= 0 or bad(t):
            sells[t] = ("close", "no desk holds it now" if v.get(t, 0) <= 0 else "bad news score"); picks.remove(t)
    ok = lambda t: t != "SPY" and t in P.M.columns and v.get(t, 0) >= need and not bad(t) and _above10(P, t, i)
    new = sorted([t for t in v if ok(t) and t not in picks], key=lambda t: -v[t])
    if len(picks) >= 2 and new:                                      # full: swap the weakest only for a clear winner
        weak = min(picks, key=lambda t: v.get(t, 0))
        if v[new[0]] >= v.get(weak, 0) + 2:
            sells[weak] = ("close", "swapped for %s (%.1f votes vs %.1f)" % (new[0], v[new[0]], v.get(weak, 0))); picks.remove(weak)
    return sells, buys + [(t, "backed by %.1f desk votes" % v[t], 0.25) for t in new]

META_RULES = {"the_selectors": the_selectors, "bandwagon": bandwagon, "the_coach": the_coach}


# -----------------------------------------------------------------------------
# SECTION 4 — one trading day for one price-rule desk
# -----------------------------------------------------------------------------
def step(desk, bk, P, i, seed="gavin", kill=True):
    date = P.dates[i]
    if i:                                                  # share splits: more shares, lower cost each
        for t, p in bk["positions"].items():
            k = float(P.F[t].iloc[i - 1] / P.F[t].iloc[i])
            if k > 1.5 or k < .67: p["qty"] *= k; p["avg_cost"] /= k; p["best"] /= k
        _pay_dividends(bk, P, i)                           # v1.2: before fills, so an open sale today is still paid
    _fill(bk, P, i)
    eq = _value(bk, P, i); bk["peak"] = max(bk["peak"], eq); dd = 1 - eq / bk["peak"]
    bk["snapshots"].append({"date": date, "equity": r2(eq), "cash": r2(bk["cash"]), "drawdown_pct": r2(dd * 100), "positions": len(bk["positions"])})
    if kill and dd >= COST["kill"] and not bk["kill_switch"]:
        bk["kill_switch"] = True
        bk["pending"] = [{"ticker": t, "side": "sell", "fill_at": "open", "signal_date": date, "reason": "kill switch: 35% drop"} for t in bk["positions"]]
    if bk["kill_switch"]: return
    sells, buys = (RULES.get(desk) or META_RULES[desk])(bk, P, i, seed)   # v1.4: squad desks too
    busy = {o["ticker"] for o in bk["pending"]}
    for t, (at, why) in sells.items():
        if t not in busy: bk["pending"].append({"ticker": t, "side": "sell", "fill_at": at, "signal_date": date, "reason": why})
    leaving = {o["ticker"] for o in bk["pending"] if o["side"] == "sell"}
    coming = [o for o in bk["pending"] if o["side"] == "buy"]
    free = SLOTS[desk] - len([t for t in bk["positions"] if t not in leaving]) - len(coming)
    # cash on hand + what today's sells should bring (less ~1% for costs) - what is already promised
    cash = bk["cash"] - sum(o["spend"] for o in coming) + sum(bk["positions"][t]["qty"] * float(P.M.at[date, t]) * .99 for t in leaving if t in bk["positions"])
    for item in buys:
        t, why = item[0], item[1]
        w = item[2] if len(item) > 2 else 1 / SLOTS[desk]           # v1.4: a squad desk may size a buy itself
        if free <= 0: break
        if t in bk["positions"] or t in busy: continue
        spend = min(eq * w, cash)
        if spend < COST["min_trade"] + 10: break
        bk["pending"].append({"ticker": t, "side": "buy", "fill_at": "close", "signal_date": date, "spend": r2(spend), "reason": why})
        cash -= spend; free -= 1


# -----------------------------------------------------------------------------
# SECTION 5 — back-test results (17 Dec 2026), shown in the app as a guide only
#   218 overlapping 3-month windows, Jan 2018 - Dec 2026, all fees paid, rules
#   fixed beforehand and NOT tuned. avg = average 3-month return, beat = % of
#   windows ahead of SPY (SPY itself averaged +3.1%). UNIVERSE is made of firms
#   that are big TODAY, so these numbers flatter the share-picking styles.
#   Desks 1-3 trade on news and have no back-test.
# -----------------------------------------------------------------------------
BACKTEST = {"bargain_bin": [-3.7, 22], "high_flyer": [0.3, 36], "front_runner": [8.1, 51], "steady_eddie": [1.0, 38],
            "slow_coach": [-0.3, 29], "weather_watcher": [1.3, 9], "dartboard": [-5.2, 15]}
BACKTEST_SPY = 3.1

REPO = {"owner": "gjd1281", "repo": "Future"}
STATE_PATH, APP_PATH = "engine/league_state.json", "desks.json"


# -----------------------------------------------------------------------------
# SECTION 6 — saved state on GitHub (the workbench gets wiped, GitHub doesn't)
# -----------------------------------------------------------------------------
def load_league(E):
    """Read the league's books. Any failure raises: never start from scratch by accident."""
    r, err = E["run_composio_tool"]("GITHUB_GET_REPOSITORY_CONTENT", dict(REPO, path=STATE_PATH))
    if err: raise RuntimeError("league state not readable: %s" % str(err)[:200])
    return json.loads(base64.b64decode(r["data"]["content"]["content"].replace("\n", "")).decode("utf-8"))

def save_league(E, L, app, message, branch="main"):
    """Books and app file go up in ONE commit, so they can never disagree."""
    dump = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    r, err = E["run_composio_tool"]("GITHUB_COMMIT_MULTIPLE_FILES", dict(REPO, branch=branch, message=message, upserts=[
        {"path": STATE_PATH, "content": dump(L), "encoding": "utf-8"}, {"path": APP_PATH, "content": dump(app), "encoding": "utf-8"}]))
    return err or "saved"

def new_league(start_date, audusd, news_config):
    """One-off set-up (done 17 Dec 2026). Every desk starts with US$1,000 at start_date's close."""
    def news_book(extra):
        cfg = dict(copy.deepcopy(news_config), start_cash=START_CASH, start_audusd=audusd, **extra)
        return {"config": cfg, "engine_version": "5.0.2", "cash": START_CASH, "positions": {}, "pending": [], "trades": [],
                "snapshots": [], "peak_equity": START_CASH, "kill_switch": False, "next_order_id": 1,
                "benchmark": {"ticker": "SPY", "cash": START_CASH, "pending": True, "qty": 0}}
    return {"version": LEAGUE_VERSION, "start_date": start_date, "start_audusd": audusd, "last_session": None, "last_news_date": None,
            "spy": {"qty": None, "date": None, "price": None}, "spy_snapshots": [], "books": {d: new_book() for d in RULES},
            "news": {"fast_learner": news_book({}),
                     "headline_hunter": news_book({"buy_catalysts": ["earnings_guidance", "earnings_beat", "upgrade", "deal", "biotech", "contract"]})}}

def news_holdings(L):
    """Shares the two news desks hold or have on order, so the daily run judges them too.
    v1.4: plus The Coach's picks, because a bad news score is one of its exits."""
    coach = L.get("meta", {}).get("the_coach", {"positions": {}, "pending": []})
    return sorted(({t for d in NEWS_DESKS for t in L["news"][d]["positions"]} | {o["ticker"] for d in NEWS_DESKS for o in L["news"][d]["pending"]}
                   | set(coach["positions"]) | {o["ticker"] for o in coach["pending"]}) - {"SPY"})

def meta_tickers(L):
    """v1.4: everything the squad desks hold or have on order (their prices must be fetched)."""
    return {t for b in L.get("meta", {}).values() for t in list(b["positions"]) + [o["ticker"] for o in b["pending"]]}


# -----------------------------------------------------------------------------
# SECTION 7 — moving every desk forward
# -----------------------------------------------------------------------------
def advance_rules(L, bars):
    """Desks 4-10 and the SPY yardstick: play every finished session not yet played
    (so a missed day catches up by itself, with the same trades it would have made)."""
    P = Panel(bars); played = []
    first = L["last_session"] or ""
    for i, d in enumerate(P.dates):
        if d < L["start_date"] or d <= first: continue
        for desk in RULES: step(desk, L["books"][desk], P, i)
        px = float(P.M["SPY"].iloc[i])
        if L["spy"]["qty"] and d > L["spy"]["date"]:                 # v1.2: the yardstick is paid SPY's dividends too
            dv = dividend_cut(P, "SPY", i)
            if dv > 0: L["spy"]["dividends"] = r2(L["spy"].get("dividends", 0) + L["spy"]["qty"] * dv * (1 - COST["div_tax"]))
        if L["spy"]["qty"] is None and d > L["start_date"]:          # SPY buys with the desks' first fills, 0.5% currency fee
            L["spy"] = {"qty": START_CASH * (1 - COST["fx"]) / px, "date": d, "price": px}
        L["spy_snapshots"].append({"date": d, "equity": r2(L["spy"]["qty"] * px + L["spy"].get("dividends", 0) if L["spy"]["qty"] else START_CASH)})
        L["last_session"] = d; played.append(d)
    return P, played

def advance_news(E, L, desk, signals, ind, bars, now_iso, audusd, event_risk):
    """Desks 2-3: the original engine's own rules on their own book."""
    st = L["news"][desk]; cfg = st["config"]; notes = []
    E["settle"](st, bars, L["last_session"], audusd)
    today = E["_ny_now"](now_iso).date().isoformat()
    if L["last_news_date"] == today: return ["already decided today"]
    sig, normal = copy.deepcopy(signals), cfg["cash_reserve"]
    if desk == "fast_learner":
        # v1.3: hold longer. engine.py stays untouched; this desk is simply told every share it holds is still
        # above its 10-day average, which switches off that one exit. ind is copied first because Headline Hunter
        # reads the same numbers next. Buys are not affected: they test "short_up", not this flag.
        cfg["max_hold_days"] = FAST_HOLD_DAYS
        ind = dict(ind, **{t: dict(ind[t], close_above_sma10=True) for t in st["positions"] if t in ind})
        if event_risk:                                               # Fed or inflation news within 24h: keep a third in cash
            cfg["cash_reserve"] = max(normal, st["snapshots"][-1]["equity"] / 3); notes.append("holding a third in cash: Fed or inflation news is close")
        trial = E["decide"](copy.deepcopy(st), sig, ind, bars, now_iso)
        better = [t for t, w in trial["rejected"].items() if "slots full" in w]
        leaving = {o["ticker"] for o in trial["queued"] if o["side"] == "sell"}
        weak = sorted((ind[t]["price"] / p["avg_cost"] - 1, t) for t, p in st["positions"].items()
                      if t in ind and t not in leaving and E["held_days"](st, bars, t, L["last_session"]) >= 3 and ind[t]["price"] < p["avg_cost"])
        if better and weak:                                          # swap: weakest loser (3+ days held) makes room
            sig[weak[0][1]] = {"score": -1.0, "confidence": 1.0, "reason": "swapped out for " + better[0]}
            notes.append("swapping %s for %s" % (weak[0][1], better[0]))
    E["decide"](st, sig, ind, bars, now_iso)
    cfg["cash_reserve"] = normal
    return notes

def _gain(bk, a, b):
    eq = {s["date"]: s["equity"] for s in bk["snapshots"]}
    return eq[b] / eq[a] - 1 if eq.get(a) and eq.get(b) else None

def _form(L, books, window):
    """Each voting desk's gain minus SPY's over the last `window` league sessions (or since
    LEVEL_DATE if fewer). Returns ({desk: excess}, sessions available)."""
    days = [s["date"] for s in L["spy_snapshots"] if s["date"] >= LEVEL_DATE]
    if len(days) < 2: return {}, 0
    spy = {s["date"]: s["equity"] for s in L["spy_snapshots"]}
    a, b = days[max(0, len(days) - 1 - window)], days[-1]; sg = spy[b] / spy[a] - 1
    out = {d: g - sg for d in VOTERS if (g := _gain(books[d], a, b)) is not None}
    return out, len(days) - 1

def advance_meta(L, P, played, state1, signals):
    """v1.4: desks 11-13. Run AFTER advance_rules and advance_news, so every vote is
    each desk's holdings at the newest close. A new desk starts on its first session here."""
    L.setdefault("meta", {})
    if not played: return {}
    books = {"old_faithful": state1}; books.update({d: L["news"][d] for d in NEWS_DESKS}); books.update(L["books"])
    held = {}
    for d in VOTERS:
        leaving = {o["ticker"] for o in books[d]["pending"] if o["side"] == "sell"}
        held[d] = [t for t in books[d]["positions"] if t not in leaving]
    votes = {}
    for d, ts in held.items():
        for t in ts: votes[t] = votes.get(t, 0) + 1
    f20, n = _form(L, books, 20)
    wt = {d: min(2.0, max(0.25, 1 + f20.get(d, 0) * 10)) for d in VOTERS} if n >= 20 else {d: 1.0 for d in VOTERS}
    wvotes = {}
    for d, ts in held.items():
        for t in ts: wvotes[t] = round(wvotes.get(t, 0) + wt[d], 4)
    f10, _ = _form(L, books, 10)
    lead = max(VOTERS, key=lambda d: f10.get(d, -9)) if f10 else None
    i_last = P.pos[played[-1]]
    val = lambda d, t: books[d]["positions"][t]["qty"] * float(P.M[t].iloc[i_last]) if t in P.M.columns else 0
    team = sorted(held.get(lead, []), key=lambda t: -val(lead, t)) if lead else []
    names = {m["id"]: m["name"] for m in DESKS}
    CTX.clear(); CTX.update(votes=votes, wvotes=wvotes, team=team, leader=(lead, f10.get(lead, 0) if lead else 0),
                            signals=signals or {}, ww_cash="SPY" not in held["weather_watcher"], names=names)
    for d in META_IDS:
        bk = L["meta"].setdefault(d, dict(new_book(), start=played[0]))
        for k, day in enumerate(played):
            if day < bk["start"]: continue
            CTX["decide"] = k == len(played) - 1
            step(d, bk, P, P.pos[day])
    weighted = "form-weighted" if n >= 20 else "equal votes until 20 sessions"
    return {"bandwagon": ["leader is %s (%+.1f%% vs SPY over %d sessions)" % (names[lead], f10[lead] * 100, min(10, n))] if lead else [],
            "the_coach": ["%s; Weather Watcher %s" % (weighted, "in cash, so picks need 2+ votes" if CTX["ww_cash"] else "in the market")]}


# -----------------------------------------------------------------------------
# SECTION 8 — the app file: all ten desks in one shape, from one run
# -----------------------------------------------------------------------------
def build_app(L, P, state1, audusd, now_iso, last_run, notes=None):
    """desks.json. Every figure the app compares comes from here; checks lists anything that doesn't add up."""
    asof, out, checks = L["last_session"], [], []
    spy = {s["date"]: s["equity"] for s in L["spy_snapshots"]}
    for meta in DESKS:
        d = meta["id"]
        if d == "old_faithful": bk, cfg = state1, state1["config"]
        elif d in NEWS_DESKS: bk, cfg = L["news"][d], L["news"][d]["config"]
        elif d in META_IDS:                                          # v1.4: not shown until its first session is played
            bk, cfg = L.get("meta", {}).get(d), None
            if bk is None: continue
        else: bk, cfg = L["books"][d], None
        pos = []
        for t, p in bk["positions"].items():
            last = p["last_close"] if cfg else float(P.M[t].iloc[P.pos[asof]])
            c = p["avg_cost"]
            stop, target = ((None if t == "SPY" and d == "the_coach" else c * .9), None) if d in META_IDS else (c * .9, c * 1.25) if cfg or d == "dartboard" else (c * .88, c * 1.12) if d == "bargain_bin" else (p["best"] * .85, None) if d == "high_flyer" else (None, None)
            pos.append({"ticker": t, "qty": p["qty"], "avg_cost": round(c, 4), "close": last, "value": r2(p["qty"] * last), "pnl": r2(p["qty"] * (last - c)),
                        "stop": stop and r2(stop), "target": target and r2(target), "since": p["entry_date"], "catalyst": p.get("catalyst"), "reason": p.get("reason", "")})
        snaps = [{k: s.get(k) for k in ("date", "equity", "cash", "drawdown_pct", "audusd", "benchmark")} for s in bk["snapshots"]]
        if d != "old_faithful":                                      # same SPY yardstick for every league desk
            rates = {s["date"]: s.get("audusd") for s in L["spy_snapshots"]}
            for s in snaps: s["benchmark"], s["audusd"] = spy.get(s["date"]), rates.get(s["date"]) or audusd
            if d in META_IDS and spy.get(bk["start"]):              # v1.4: its SPY yardstick starts with it, at US$1,000
                for s in snaps: s["benchmark"] = s["benchmark"] and r2(s["benchmark"] / spy[bk["start"]] * START_CASH)
        # Level start: desk 1 counts from its value at LEVEL_DATE's close. The rest still held US$1,000 cash going into
        # that close, so their start_date value is already right. Before LEVEL_DATE is booked, desk 1 falls back to start_date.
        base = next((s for day in ([LEVEL_DATE] if d == "old_faithful" else []) + [L["start_date"]] for s in snaps if s["date"] == day), None)
        now = snaps[-1] if snaps else {"date": asof, "equity": START_CASH, "cash": START_CASH, "drawdown_pct": 0, "benchmark": spy.get(asof, START_CASH), "audusd": audusd}
        if abs(now["cash"] + sum(p["value"] for p in pos) - now["equity"]) > .06: checks.append(meta["name"] + ": cash + shares does not equal total")
        if snaps and now["date"] != asof: checks.append("%s: last valued %s, the league is at %s" % (meta["name"], now["date"], asof))
        # queued orders and the latest trades, in plain words
        q = ["%s %s" % ("Sell" if o["side"] == "sell" else "Buy", o["ticker"]) for o in bk["pending"]]
        new = [t for t in bk["trades"] if t["date"] == asof]
        did = ["%s %s%s" % ("Sold" if t["side"] == "sell" else "Bought", t["ticker"], " (%s)" % t["reason"] if t["side"] == "sell" else "") for t in new]
        brief = ("Kill switch on: no new trades. " if bk["kill_switch"] else "") + ("; ".join(did) if did else "No trades at the last close") + (". Next: " + ", ".join(q) if q else ". Nothing queued") + "."
        if d == "weather_watcher" and not pos and not q: brief = "In cash: the US market is below its 200-day average. " + brief
        own = {"date": bk["start"], "equity": START_CASH, "audusd": rates.get(bk["start"]) or audusd} if d in META_IDS else None   # v1.4
        out.append(dict(meta, backtest=BACKTEST.get(d), base=own or {"date": LEVEL_DATE, "equity": base["equity"] if base else (None if d == "old_faithful" else START_CASH), "audusd": L["start_audusd"]},
            start=own or {"date": "2026-12-09" if d == "old_faithful" else L["start_date"], "equity": START_CASH, "audusd": cfg["start_audusd"] if cfg else L["start_audusd"]},
            status=dict(now, positions=len(pos), days=len(snaps), last_run=last_run, kill_switch=bk["kill_switch"], pending=", ".join(q) or None, brief=brief + (" Note: " + "; ".join(notes[d]) + "." if notes and notes.get(d) else ""),
                        fees_to_date=r2(sum(t["fee"] for t in bk["trades"])), dividends_to_date=r2(sum(g["net"] for g in bk.get("dividends", [])))),
            snapshots=snaps, positions=pos, trades=bk["trades"]))
    return {"generated": now_iso, "league": {"start_date": L["start_date"], "start_audusd": L["start_audusd"], "asof": asof, "audusd": audusd, "last_run": last_run,
            "spy": L["spy_snapshots"], "backtest_spy": BACKTEST_SPY, "checks": checks}, "desks": out}


# -----------------------------------------------------------------------------
# SECTION 9 — the one call the daily run makes
# -----------------------------------------------------------------------------
def run_league(E, state1, signals, ind, bars, live, audusd, now_iso, event_risk, branch="main", save=True, L=None):
    """E = the engine.py namespace. state1 = desk 1's state AFTER its own settle()/decide(): read, never changed.
    event_risk = True when a Fed decision or US CPI release is due within 24 hours. Returns a short report."""
    L = L or load_league(E)
    today = E["_ny_now"](now_iso).date()
    want = sorted((set(UNIVERSE) | set(FUNDS) | set(news_holdings(L)) | set(signals) | meta_tickers(L)) - set(bars))   # v1.4: + squad desks
    start = (today - dt.timedelta(days=460)).isoformat()
    more, errs = E["fetch_bars"](want + ["SPY"], start, today.isoformat())
    if errs:                                                         # one retry, then carry on unless a held share is missing
        again, errs = E["fetch_bars"](sorted(errs), start, today.isoformat()); more.update(again)
    bars = dict(bars, **E["completed_bars"](more, now_iso))
    held = {t for b in L["books"].values() for t in list(b["positions"]) + [o["ticker"] for o in b["pending"]]} | set(news_holdings(L)) | meta_tickers(L) | {"SPY"}
    if held - set(bars): raise RuntimeError("no prices for held shares %s: league not moved, it will catch up next run" % sorted(held - set(bars)))
    P, played = advance_rules(L, bars)
    for s in L["spy_snapshots"]: s.setdefault("audusd", audusd)
    ind = dict(ind); need = [t for t in news_holdings(L) if t not in ind]
    if need:
        lv, _ = E["fetch_live"](need); ind.update({t: E["indicators"](bars[t], lv.get(t)) for t in need})
    notes = {d: advance_news(E, L, d, signals, ind, bars, now_iso, audusd, event_risk) for d in NEWS_DESKS}
    L["last_news_date"] = today.isoformat()
    notes.update(advance_meta(L, P, played, state1, signals))         # v1.4: squad desks, after every other desk has moved
    app = build_app(L, P, state1, audusd, now_iso, today.isoformat(), notes)
    saved = save_league(E, L, app, "League run " + today.isoformat(), branch) if save else "not saved (test)"
    lines = ["%-16s US$%8.2f  %s" % (d["name"], d["status"]["equity"], d["status"]["brief"]) for d in app["desks"]]
    return {"saved": saved, "played": played, "fetch_errors": errs, "checks": app["league"]["checks"], "lines": lines, "app": app, "L": L}
