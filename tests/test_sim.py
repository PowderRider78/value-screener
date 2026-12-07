"""Paper-trading sim: calendar, frozen selection rules, replay accounting, FIFO tax lots, wash sales, persistence."""
import json, sys
from datetime import date, datetime, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pytest
from screener import sim as S
from screener.util import ET

PW = "test-password-not-real"


def row(t, sector, comp, flags="", price=100.0):
    return {"ticker": t, "sector": sector, "composite": comp, "flags": flags, "price": price, "sector_rank": 1,
            "blk_value": 80, "blk_quality": 70, "blk_momentum": 60, "blk_yield": 50, "name": t}


def rankings(rows, started=None):
    secs = {}
    for r in rows:
        secs.setdefault(r["sector"], []).append(r)
    st = (started or datetime(2026, 12, 11, 15, 35, tzinfo=ET)).isoformat()
    return {"scoring_version": "v2", "started_at": st, "generated_at": st, "sectors": secs}


def base_rows():
    sectors = ["A", "B", "C", "D", "E", "F", "G", "H"]
    rows = []
    for i in range(40):
        rows.append(row(f"T{i:02d}", sectors[i % 8], 95 - i))
    return rows


# ---------------- calendar
def test_calendar():
    rb = S.rebalance_days()
    assert rb[0] == date(2026, 12, 11) and rb[-1] == date(2027, 3, 25)
    assert date(2026, 12, 24) in rb and date(2026, 12, 25) not in rb      # Christmas: Thursday close (early, 1 PM)
    assert date(2026, 12, 31) in rb and date(2027, 3, 26) not in rb       # New Year's Day / Good Friday
    assert S.close_dt(date(2026, 12, 24)).hour == 13
    assert len(rb) == 16
    assert S.next_week_window(date(2026, 12, 11)) == (date(2026, 12, 14), date(2026, 12, 18))
    assert S.next_week_window(date(2026, 12, 31)) == (date(2027, 1, 4), date(2027, 1, 8))
    assert S.END_DT == datetime(2027, 3, 31, 16, 0, tzinfo=ET)


# ---------------- selection
def test_initial_selection_exclusions_sector_cap_earnings():
    rows = base_rows()
    rows[0]["flags"] = "knife"           # T00 excluded
    rows[1]["flags"] = "gap_peer,lowz"   # T01 excluded
    rows[2]["ticker"] = "SO"             # MNPI exclusion
    rows[3]["flags"] = "distress"        # not even ranked
    earn = {"T04": [datetime(2026, 12, 9, 16, 5, tzinfo=ET).timestamp()]}      # earnings in buy week
    d = S.select(rankings(rows), [], S.START_DAY, earn, initial=True)
    got = [b["ticker"] for b in d["buys"]]
    assert len(got) == 10
    for bad in ("T00", "T01", "SO", "T03", "T04"):
        assert bad not in got
    secs = [r["sector"] for r in rows if r["ticker"] in got]
    assert max(secs.count(s) for s in set(secs)) <= 2
    why = {s["ticker"]: s["why"] for s in d["skipped"]}
    assert "earnings" in why["T04"] and "MNPI" in why["SO"] and "knife" in why["T00"]


def test_earnings_next_week_ok_for_holding_but_blocks_new_buy():
    rows = base_rows()
    earn = {"T00": [datetime(2026, 12, 16, 8, 0, tzinfo=ET).timestamp()]}     # week of Dec 14
    d = S.select(rankings(rows), [], date(2026, 12, 11), earn)
    assert "T00" not in [b["ticker"] for b in d["buys"]]
    held = ["T00"] + [f"T{i:02d}" for i in range(1, 10)]
    d2 = S.select(rankings(rows), held, date(2026, 12, 11), earn)
    assert "T00" not in [s["ticker"] for s in d2["sells"]]          # held through earnings


def test_hysteresis_and_turnover_limit():
    rows = base_rows()
    held = [f"T{i:02d}" for i in range(31, 39)] + ["T00", "T01"]      # 8 names ranked below #30
    d = S.select(rankings(rows), held, date(2026, 12, 11), {})
    assert len(d["sells"]) == 2                                         # turnover limit
    assert [s["ticker"] for s in d["sells"]] == ["T38", "T37"]          # worst first
    # a holding ranked #25 (inside the exit band) is not sold for rank
    held2 = [f"T{i:02d}" for i in range(0, 9)] + ["T24"]
    d2 = S.select(rankings(rows), held2, date(2026, 12, 11), {})
    assert not any("rank" in s["reason"] for s in d2["sells"])


def test_swap_margin_and_forced_sells():
    rows = base_rows()
    # holdings 0-8 plus T19 (composite 76); best non-held buyable is T09 (86): 10 pts > 5 margin -> swap
    held = [f"T{i:02d}" for i in range(9)] + ["T19"]
    d = S.select(rankings(rows), held, date(2026, 12, 11), {})
    assert any(s["ticker"] == "T19" and s["reason"].startswith("swap") for s in d["sells"])
    rows2 = base_rows()
    rows2[5]["flags"] = "distress"
    held3 = [f"T{i:02d}" for i in range(10)] + ["GONE"]
    d3 = S.select(rankings(rows2), held3, date(2026, 12, 11), {})
    forced = {s["ticker"]: s["reason"] for s in d3["sells"] if s["reason"].startswith("forced")}
    assert "distress" in forced["T05"] and "no longer ranked" in forced["GONE"]


def test_wash_sale_rebuy_block_and_harvest_tiebreak():
    rows = base_rows()
    d = S.select(rankings(rows), [], date(2026, 12, 31), {}, loss_sales={"T00": date(2026, 12, 11)})
    assert "T00" not in [b["ticker"] for b in d["buys"]]
    d2 = S.select(rankings(rows), [], date(2027, 1, 15), {}, loss_sales={"T00": date(2026, 12, 11)})
    assert "T00" in [b["ticker"] for b in d2["buys"]]                # > 31 days later
    # tie-break: T19 (76.0) at a gain, T18 (77.0, within 1 pt) at a loss -> sell T18
    held = [f"T{i:02d}" for i in range(8)] + ["T18", "T19"]
    rws = base_rows()
    d3 = S.select(rankings(rws), held, date(2026, 12, 11), {}, cost_basis={"T18": 120.0, "T19": 80.0})
    first = d3["sells"][0]
    assert first["ticker"] == "T18" and "loss-harvest" in first["reason"]


# ---------------- replay + tax
def strategy(picks=("T00", "T01")):
    rules = dict(S.RULES, portfolio_size=2)
    return {"initial_cash": 1000.0, "rules": rules, "rules_text": [], "created_at": "2026-12-06T20:00:00-05:00",
            "start": S.START_DT.isoformat(), "end": S.END_DT.isoformat(), "rankings_generated_at": "x",
            "rebalance_days": [d.isoformat() for d in S.rebalance_days()],
            "checkpoints": [[n, d.isoformat()] for n, d in S.CHECKPOINTS],
            "initial_picks": [{"ticker": t, "why": "test", "sector": "A"} for t in picks],
            "benchmarks": {"spy": "SPY", "sector_no1": ["T00", "T05"]}}


def fill(p, t="2026-12-07T09:30:00-05:00", src="test"):
    return {"price": p, "time": t, "source": src}


def test_replay_slippage_and_equal_weight():
    st = strategy()
    state = {"entry": {"fills": {"T00": fill(100.0), "T01": fill(50.0), "SPY": fill(700.0), "T05": fill(10.0)}}, "weeks": []}
    led = S.replay(st, state)
    assert len(led["trades"]) == 2 and abs(led["cash"]) < 1e-9
    t0 = led["trades"][0]
    assert t0["exec"] == pytest.approx(100.0 * 1.0005) and t0["amount"] == pytest.approx(500.0)
    assert led["positions"]["T00"] == pytest.approx(500 / 100.05)
    # week 1: sell T01 at 40 (loss), buy T02 at 20
    state["weeks"] = [{"date": "2026-12-11", "sells": [{"ticker": "T01", "reason": "r"}],
                       "buys": [{"ticker": "T02", "why": "w"}],
                       "fills": {"T01": fill(40.0, "2026-12-11T16:00:00-05:00"), "T02": fill(20.0, "2026-12-11T16:00:00-05:00")}}]
    led = S.replay(st, state)
    sell = [t for t in led["trades"] if t["side"] == "SELL"][0]
    sh = 500 / 50.025
    assert sell["amount"] == pytest.approx(sh * 40 * 0.9995)
    buy = led["trades"][-1]
    assert buy["amount"] == pytest.approx(sell["amount"]) and led["loss_sales"]["T01"] == date(2026, 12, 11)


def test_tax_fifo_year_split_and_wash_sale():
    # buy X Dec 7 @ $100 (2 lots), sell Dec 11 at a loss, rebuy Dec 31 (within 30 days) -> wash sale;
    # sell the replacement Jan 15 2027: the disallowed loss is in its basis (2027 tax year)
    tr = [
        {"time": "2026-12-07T09:30:00-05:00", "date": "2026-12-07", "ticker": "X", "side": "BUY", "shares": 1.0, "amount": 100.0},
        {"time": "2026-12-07T09:31:00-05:00", "date": "2026-12-07", "ticker": "X", "side": "BUY", "shares": 1.0, "amount": 110.0},
        {"time": "2026-12-07T09:30:00-05:00", "date": "2026-12-07", "ticker": "Y", "side": "BUY", "shares": 2.0, "amount": 100.0},
        {"time": "2026-12-11T16:00:00-05:00", "date": "2026-12-11", "ticker": "X", "side": "SELL", "shares": 2.0, "amount": 180.0},
        {"time": "2026-12-18T16:00:00-05:00", "date": "2026-12-18", "ticker": "Y", "side": "SELL", "shares": 2.0, "amount": 130.0},
        {"time": "2026-12-31T16:00:00-05:00", "date": "2026-12-31", "ticker": "X", "side": "BUY", "shares": 1.0, "amount": 95.0},
        {"time": "2027-01-15T16:00:00-05:00", "date": "2027-01-15", "ticker": "X", "side": "SELL", "shares": 1.0, "amount": 105.0},
    ]
    tr.sort(key=lambda t: t["time"])
    rep = S.tax_report(tr, {}, datetime(2027, 1, 20, 12, tzinfo=ET))
    xs = [r for r in rep["realized"] if r["ticker"] == "X" and r["sold"] == "2026-12-11"]
    assert [r["acquired"] for r in xs] == ["2026-12-07", "2026-12-07"]         # FIFO, two lots
    assert xs[0]["gain"] == pytest.approx(-10.0) and xs[1]["gain"] == pytest.approx(-20.0)
    # 1 replacement share for 2 sold: the first lot's loss (-10) is disallowed (FIFO order), the second stays
    assert sum(r["disallowed"] for r in xs) == pytest.approx(10.0)
    assert len(rep["washes"]) == 1 and rep["washes"][0]["replacement"] == "2026-12-31"
    y26, y27 = rep["years"]["2026"], rep["years"]["2027"]
    assert y26["net_st"] == pytest.approx(-20.0 + 30.0)                          # X -20 allowed, Y +30
    jan = [r for r in rep["realized"] if r["sold"] == "2027-01-15"][0]
    assert jan["basis"] == pytest.approx(95.0 + 10.0) and jan["gain"] == pytest.approx(0.0)
    assert y27["net_st"] == pytest.approx(0.0)
    assert all(r["term"] == "short" for r in rep["realized"])
    assert rep["label"] == "estimate, confirm with CPA"


def test_tax_unrealized_and_open_wash_window():
    tr = [{"time": "2026-12-07T09:30:00-05:00", "date": "2026-12-07", "ticker": "X", "side": "BUY", "shares": 2.0, "amount": 200.0},
          {"time": "2027-03-25T16:00:00-05:00", "date": "2027-03-25", "ticker": "X", "side": "SELL", "shares": 1.0, "amount": 90.0}]
    rep = S.tax_report(tr, {"X": 120.0}, datetime(2027, 3, 31, 16, tzinfo=ET))
    assert rep["unrealized_st"] == pytest.approx(120 - 100)
    assert rep["years"]["2027"]["net_st"] == pytest.approx(-10.0)
    assert rep["open_wash_windows"][0]["window_closes"] == "2027-04-24"
    assert rep["if_liquidated_2027_net_st"] == pytest.approx(10.0)


# ---------------- prices / curve
def test_prices_at_prefers_official_close_and_curve_downsampling():
    d0 = date(2026, 12, 7)
    daily = {"X": {d: (10.0, 10.0 + i) for i, d in enumerate(S.trading_days(d0, date(2026, 12, 31)))}}
    intr = {"X": [(datetime(2026, 12, 31, 10, 0, tzinfo=ET), 99.0), (datetime(2026, 12, 31, 16, 0, tzinfo=ET), 98.0)]}
    p = S.Prices(daily, intr)
    assert p.at("X", datetime(2026, 12, 31, 16, 0, tzinfo=ET)) == daily["X"][date(2026, 12, 31)][1]
    assert p.at("X", datetime(2026, 12, 31, 10, 5, tzinfo=ET)) == 99.0
    assert p.at("X", datetime(2026, 12, 30, 12, 0, tzinfo=ET)) == daily["X"][date(2026, 12, 29)][1]
    bars = {"X": []}
    for d in S.trading_days(date(2026, 12, 21), date(2026, 12, 31)):
        t = S.at(d, S.OPEN_T)
        while t < S.close_dt(d):
            t += timedelta(minutes=15)
            bars["X"].append((t, 1.0))
    times = S.curve_times(datetime(2026, 12, 31, 18, 0, tzinfo=ET), S.Prices(daily, bars))
    old = [t for t in times if t.date() < date(2026, 12, 24) and t != S.START_DT]
    assert all(t == S.close_dt(t.date()) for t in old)            # older sessions: one point a day
    recent = [t for t in times if t.date() == date(2026, 12, 30)]
    assert len(recent) == 26                                         # 25 bar ends + the close


# ---------------- persistence / no double-writing / freeze
def _fixture(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", PW)
    monkeypatch.setattr(S, "LOCAL_DIR", tmp_path / "local")
    store = S.DirStore(tmp_path)
    key = S._key(PW)
    st = strategy()
    (tmp_path / "sim").mkdir()
    (tmp_path / "sim" / "strategy.enc").write_bytes(S.enc_json(key, st))
    return store, key, st


def fake_prices(tickers, now):
    daily = {t: {d: (100.0, 100.0 + (i % 3)) for i, d in enumerate(S.trading_days(S.START_DAY, now.date()))
                 if S.close_dt(d) <= now} for t in tickers}
    return S.Prices(daily, {})


def fake_open(tickers, day):
    return {t: {"price": 100.0, "time": S.START_DT.isoformat(), "source": "fake"} for t in tickers}


def test_step_records_once_and_second_writer_noops(tmp_path, monkeypatch):
    store, key, st = _fixture(tmp_path, monkeypatch)
    rk = tmp_path / "rk.json"
    rk.write_text(json.dumps(rankings(base_rows())))
    out = tmp_path / "sim.json"
    kw = dict(store=store, rankings_path=rk, password=PW, prices_fn=fake_prices, open_prints_fn=fake_open,
              earnings_fn=lambda ts: {}, out_path=out)
    # pre-market
    o, ch = S.step(now=datetime(2026, 12, 6, 21, tzinfo=ET), **kw)
    assert o["status"] == "pre-market" and ch == [] and len(o["planned"]) == 2
    # Monday 9:45: entry fills recorded
    o, ch = S.step(now=datetime(2026, 12, 7, 9, 45, tzinfo=ET), role="actions", **kw)
    assert any(c.startswith("entry fills") for c in ch)
    state = S.dec_json(key, store.read("sim/state.enc"))
    assert state["entry"]["captured_by"] == "actions" and state["strategy_sha256"] == S.sha256_obj(st)
    # same moment, second writer (box): nothing new to write
    o, ch = S.step(now=datetime(2026, 12, 7, 9, 50, tzinfo=ET), role="box", **kw)
    assert ch == []
    # Friday 15:40 with rankings started 15:35 (T01 has turned distress): decision recorded once
    rows = base_rows()
    rows[1]["flags"] = "distress"
    rk.write_text(json.dumps(rankings(rows)))
    o, ch = S.step(now=datetime(2026, 12, 11, 15, 40, tzinfo=ET), role="actions", **kw)
    assert any(c.startswith("decision 2026-12-11") for c in ch)
    o, ch = S.step(now=datetime(2026, 12, 11, 15, 50, tzinfo=ET), role="box", **kw)
    assert not any(c.startswith("decision") for c in ch)
    # after the close: fills
    o, ch = S.step(now=datetime(2026, 12, 11, 16, 30, tzinfo=ET), role="box", **kw)
    assert any(c.startswith("fills 2026-12-11") for c in ch)
    sides = [(t["side"], t["ticker"]) for t in o["trades"]]
    assert ("SELL", "T01") in sides and ("BUY", "T02") in sides
    assert o["checkpoints"][0]["status"] == "final" and o["checkpoints"][0]["portfolio"] is not None
    assert "tax" in o and o["tax"]["label"] == "estimate, confirm with CPA"


def test_week_missed_only_after_grace(tmp_path, monkeypatch):
    store, key, st = _fixture(tmp_path, monkeypatch)
    rk = tmp_path / "rk.json"
    rk.write_text(json.dumps(rankings(base_rows(), started=datetime(2026, 12, 11, 9, 0, tzinfo=ET))))   # too early
    kw = dict(store=store, rankings_path=rk, password=PW, prices_fn=fake_prices, open_prints_fn=fake_open,
              earnings_fn=lambda ts: {}, out_path=tmp_path / "sim.json")
    S.step(now=datetime(2026, 12, 7, 9, 45, tzinfo=ET), **kw)
    _, ch = S.step(now=datetime(2026, 12, 11, 16, 15, tzinfo=ET), **kw)
    assert not any("missed" in c for c in ch)
    _, ch = S.step(now=datetime(2026, 12, 11, 17, 5, tzinfo=ET), **kw)
    assert "missed 2026-12-11" in ch


def test_tampered_strategy_refused(tmp_path, monkeypatch):
    store, key, st = _fixture(tmp_path, monkeypatch)
    kw = dict(store=store, rankings_path=tmp_path / "none.json", password=PW, prices_fn=fake_prices,
              open_prints_fn=fake_open, earnings_fn=lambda ts: {}, out_path=tmp_path / "sim.json")
    S.step(now=datetime(2026, 12, 7, 9, 45, tzinfo=ET), **kw)
    st2 = dict(st, initial_picks=st["initial_picks"][::-1])
    (tmp_path / "sim" / "strategy.enc").write_bytes(S.enc_json(key, st2))
    with pytest.raises(SystemExit):
        S.step(now=datetime(2026, 12, 7, 10, 0, tzinfo=ET), **kw)


def test_freeze_refuses_after_open():
    with pytest.raises(SystemExit):
        S.freeze(now=datetime(2026, 12, 7, 9, 31, tzinfo=ET))
