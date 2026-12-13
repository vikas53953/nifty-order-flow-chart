#!/usr/bin/env python3
"""Comprehensive unit & integration tests for Nifty Live Engine v3 + Auto Journal."""
import datetime
import json
import os
import tempfile
import unittest

import journal
import live_engine as eng


def _make_sample_oc_raw(spot_atm=25900, ltp_ce=145.0, ltp_pe=120.0, oi_scale=1, expiry="2026-12-15"):
    chains = []
    for sp in range(spot_atm - 400, spot_atm + 450, 50):
        ce_oi = (100000 if sp == spot_atm + 100 else 30000) * oi_scale
        pe_oi = (120000 if sp == spot_atm - 100 else 25000) * oi_scale
        chains.append({
            "strikePrice": sp * 100,
            "callOption": {
                "strikePrice": sp * 100,
                "growwContractId": f"NIFTY26D15{sp}CE",
                "longDisplayName": f"NIFTY 15 Dec {sp} Call",
                "ltp": ltp_ce if sp <= spot_atm else max(ltp_ce - 60, 5.0),
                "dayChangePerc": 12.5,
                "openInterest": ce_oi,
                "prevOpenInterest": int(ce_oi * 0.9),
            },
            "putOption": {
                "strikePrice": sp * 100,
                "growwContractId": f"NIFTY26D15{sp}PE",
                "longDisplayName": f"NIFTY 15 Dec {sp} Put",
                "ltp": ltp_pe if sp >= spot_atm else max(ltp_pe - 50, 5.0),
                "dayChangePerc": -10.2,
                "openInterest": pe_oi,
                "prevOpenInterest": int(pe_oi * 0.9),
            },
        })
    return {
        "optionChain": {
            "expiryDetailsDto": {
                "expiryDates": ["2026-12-15", "2026-12-22", "2026-12-29", "2027-01-25"],
                "currentExpiry": expiry,
                "expiryLotSize": 65,
            },
            "optionChains": chains,
        }
    }


class TestNiftyEngineV3(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_file = os.path.join(self.tmpdir.name, "live_state.json")
        self.risk_file = os.path.join(self.tmpdir.name, "risk_config.json")
        self.csv_file = os.path.join(self.tmpdir.name, "trade_journal.csv")
        self.html_file = os.path.join(self.tmpdir.name, "trade_journal_report.html")

    def tearDown(self):
        self.tmpdir.cleanup()

    # 1. Spot-based option strikes & ATM PCR (NOT Futures)
    def test_option_strikes_and_pcr_use_spot_not_futures(self):
        spot = 25921.8
        fut = 26016.7  # +95 pts premium over Spot
        now = datetime.datetime(2026, 12, 14, 10, 0, tzinfo=eng.IST)
        raw = _make_sample_oc_raw(spot_atm=25900, ltp_ce=140.0, ltp_pe=130.0)
        oc, _, _ = eng.parse_option_chain(raw, spot, fut, {}, now, india_vix=13.5)
        self.assertIsNotNone(oc)
        self.assertEqual(oc["pricing_ref"], "SPOT")
        self.assertEqual(oc["atm"], 25900)  # Spot ATM 25900, NOT Futures ATM 26000
        self.assertEqual(oc["groww_options"]["long_pick"]["strike"], 25900)
        self.assertEqual(oc["groww_options"]["long_pick"]["moneyness"], "ITM")
        self.assertEqual(oc["groww_options"]["short_pick"]["strike"], 25950)
        self.assertEqual(oc["groww_options"]["short_pick"]["moneyness"], "ITM")

    # 2 & 8. Persistent trade state, T1 scale-out, 15m runner trail, daily loss lock, max trades, R:R gate
    def test_persistent_trade_lifecycle_and_guardrails(self):
        now = datetime.datetime(2026, 12, 14, 9, 45, tzinfo=eng.IST)

        # Reject R:R < 1.5
        bad_rr = eng.open_trade(
            side="LONG", entry=25900, stop=25860, t1=25940,
            state_file=self.state_file, risk_config_file=self.risk_file, now=now,
        )
        self.assertFalse(bad_rr["ok"])
        self.assertIn("R:R", bad_rr["error"])

        # Open valid LONG (risk 30, reward 50 -> 1.67 R:R)
        opened = eng.open_trade(
            side="LONG", entry=25900, stop=25870, t1=25950,
            setup_tag="orb_breakout_long", option_contract="NIFTY26D1525800CE",
            option_ltp=165.0, state_file=self.state_file, risk_config_file=self.risk_file, now=now,
        )
        self.assertTrue(opened["ok"])

        # Live tick hits T1 -> flags scale out
        st = eng.load_state("2026-12-14", state_file=self.state_file)
        flags = eng.evaluate_active_trade(
            st["trade_state"], ltp=25955.0,
            trail_15m={"trail_15m_low": 25920.0, "trail_15m_high": 25965.0},
            risk_cfg=eng.load_risk_config(self.risk_file),
        )
        self.assertTrue(any("T1_HIT_SCALE_50_MOVE_BE" in f for f in flags))

        # Scale out 50% at T1 -> stop moves to breakeven (25900)
        sc = eng.scale_t1(25950.0, state_file=self.state_file, now=now)
        self.assertTrue(sc["ok"])
        self.assertEqual(sc["trade"]["stop_loss"], 25900.0)

        # Runner ratchets up behind 15m swing low monotonically
        st = eng.load_state("2026-12-14", state_file=self.state_file)
        eng.evaluate_active_trade(
            st["trade_state"], ltp=26010.0,
            trail_15m={"trail_15m_low": 25975.0, "trail_15m_high": 26020.0},
            risk_cfg=eng.load_risk_config(self.risk_file),
        )
        self.assertEqual(st["trade_state"]["active_trade"]["stop_loss"], 25975.0)
        # Never ratchets backward if 15m low dips
        eng.evaluate_active_trade(
            st["trade_state"], ltp=25990.0,
            trail_15m={"trail_15m_low": 25960.0, "trail_15m_high": 26015.0},
            risk_cfg=eng.load_risk_config(self.risk_file),
        )
        self.assertEqual(st["trade_state"]["active_trade"]["stop_loss"], 25975.0)

        # Close trade -> weighted P&L = 0.5*(+50) + 0.5*(+90) = +70.0 pts & auto-journaled
        closed = eng.close_trade(
            25990.0, reason="15m runner trail hit", state_file=self.state_file,
            risk_config_file=self.risk_file, csv_path=self.csv_file, html_path=self.html_file, now=now,
        )
        self.assertTrue(closed["ok"])
        self.assertEqual(closed["closed_trade"]["pnl_pts"], 70.0)
        self.assertTrue(os.path.exists(self.csv_file))
        self.assertTrue(os.path.exists(self.html_file))

    def test_daily_loss_lock_blocks_new_trades(self):
        now = datetime.datetime(2026, 12, 14, 10, 0, tzinfo=eng.IST)
        # Lose -65 pts (exceeds default -60 pts daily loss cap)
        r1 = eng.open_trade(
            "SHORT", 26000, 26065, t1=25900,
            state_file=self.state_file, risk_config_file=self.risk_file, now=now,
        )
        self.assertTrue(r1["ok"])
        c1 = eng.close_trade(
            26065, reason="stopped out", state_file=self.state_file,
            risk_config_file=self.risk_file, csv_path=self.csv_file, html_path=self.html_file, now=now,
        )
        self.assertTrue(c1["daily_loss_locked"])
        # Next trade must be blocked
        r2 = eng.open_trade(
            "LONG", 26070, 26040, t1=26130,
            state_file=self.state_file, risk_config_file=self.risk_file, now=now,
        )
        self.assertFalse(r2["ok"])
        self.assertIn("DAILY_LOSS_CAP_HIT", r2["error"])

    # 3. Real 1m session bar VWAP (cumulative volume delta, NO fake 250-lot fallback)
    def test_vwap_from_1m_bars_cumulative_volume_and_no_fake_fallback(self):
        base_ts = int(datetime.datetime(2026, 12, 14, 9, 15, tzinfo=eng.IST).timestamp())
        # Cumulative volumes: bar0=1000, bar1=3000 (delta 2000), bar2=3000 (delta 0 -> skipped!), bar3=4000 (delta 1000)
        candles = [
            [base_ts, 25900, 25900, 25900, 25900, 1000],
            [base_ts + 60, 26000, 26000, 26000, 26000, 3000],
            [base_ts + 120, 26500, 26500, 26500, 26500, 3000],  # zero delta vol: must NOT get 250-lot fake weight
            [base_ts + 180, 26100, 26100, 26100, 26100, 4000],
        ]
        prof, _ = eng.compute_vwap_from_1m_bars(candles, target_date="2026-12-14")
        self.assertIsNotNone(prof)
        self.assertEqual(prof["source"], "groww_1m_bars")
        self.assertEqual(prof["bars_used"], 3)
        self.assertEqual(prof["total_volume"], 4000)
        # Exact VWAP = (25900*1000 + 26000*2000 + 26100*1000) / 4000 = 26000.0
        self.assertEqual(prof["vwap"], 26000.0)
        self.assertEqual(prof["dpoc"], 26000)

        # Snapshot fallback with all-zero dvol returns None (never fabricates 250 lots)
        self.assertIsNone(eng.compute_vwap_from_snapshots([{"ltp": 26000, "dvol": 0}, {"ltp": 26050, "dvol": 0}]))

    # 4. Prior-day structure levels (PDH, PDL, prior POC/VAH/VAL, Wednesday weekly open)
    def test_prior_structure_levels(self):
        wed_ts = int(datetime.datetime(2026, 12, 9, 9, 15, tzinfo=eng.IST).timestamp())
        fri_ts = int(datetime.datetime(2026, 12, 11, 9, 15, tzinfo=eng.IST).timestamp())
        weekly = [
            [wed_ts, 26100.0, 26120.0, 26080.0, 26110.0, 10000],
            [fri_ts, 25738.0, 25760.0, 25670.0, 25750.0, 50000],
            [fri_ts + 300, 25750.0, 25900.0, 25740.0, 25890.0, 250000],  # heavy volume at ~25840
            [fri_ts + 600, 25890.0, 26057.4, 25880.0, 26014.0, 300000],
        ]
        ps = eng.compute_prior_structure(weekly, today_str="2026-12-14")
        self.assertEqual(ps["prior_date"], "2026-12-11")
        self.assertEqual(ps["pdh"], 26057.4)
        self.assertEqual(ps["pdl"], 25670.0)
        self.assertEqual(ps["pdc"], 26014.0)
        self.assertIsNotNone(ps["prior_poc"])
        self.assertIsNotNone(ps["prior_vah"])
        self.assertIsNotNone(ps["prior_val"])
        self.assertEqual(ps["wednesday_weekly_open"], 26100.0)
        self.assertEqual(ps["wednesday_open_date"], "2026-12-09")

    # 5. Option quality checks (IV, delta, Tuesday expiry theta warning) + blank tick cache
    def test_option_quality_and_blank_tick_cache(self):
        # Tuesday expiry day (Dec 15, 2026 is Tuesday)
        tue_now = datetime.datetime(2026, 12, 15, 11, 0, tzinfo=eng.IST)
        qual = eng.evaluate_option_quality(
            spot=25920.0, strike=25900, side="CE", ltp=85.0,
            expiry_str="2026-12-15", now=tue_now, india_vix=14.0,
        )
        self.assertTrue(qual["is_expiry_day"])
        self.assertIsNotNone(qual["iv_pct"])
        self.assertIsNotNone(qual["delta"])
        self.assertTrue(any("TUESDAY_EXPIRY_THETA_WARNING" in w for w in qual["quality_warnings"]))

        # Blank Groww tick (all zero OI) returns None so last-valid cache is preserved
        blank_raw = _make_sample_oc_raw(spot_atm=25900, oi_scale=0)
        oc_blank, _, _ = eng.parse_option_chain(blank_raw, 25920.0, 26010.0, {}, tue_now)
        self.assertIsNone(oc_blank)

    # 6. Monthly futures rollover auto-detection before Dec 29 expiry
    def test_futures_rollover_detection(self):
        # Dec 12: 17 days before Dec 29 expiry, curr OI >> next OI -> no rollover
        d1 = datetime.datetime(2026, 12, 12, 10, 0, tzinfo=eng.IST)
        r1 = eng.detect_futures_rollover(
            "NIFTY26DECFUT", {"openInterest": 180000}, d1,
            next_fq={"openInterest": 19000}, expiry_dates=["2026-12-15", "2026-12-22", "2026-12-29"],
            auto_mode=True,
        )
        self.assertEqual(r1["expiry_date"], "2026-12-29")
        self.assertFalse(r1["rollover_recommended"])
        self.assertEqual(r1["active_symbol"], "NIFTY26DECFUT")

        # Dec 27: 2 days before Dec 29 expiry -> auto-roll to NIFTY27JANFUT
        d2 = datetime.datetime(2026, 12, 27, 10, 0, tzinfo=eng.IST)
        r2 = eng.detect_futures_rollover(
            "NIFTY26DECFUT", {"openInterest": 90000}, d2,
            next_fq={"openInterest": 140000}, expiry_dates=["2026-12-29"],
            auto_mode=True,
        )
        self.assertTrue(r2["rollover_recommended"])
        self.assertTrue(r2["auto_rolled"])
        self.assertEqual(r2["active_symbol"], "NIFTY27JANFUT")

    # 7. Lot sizing calculator (with and without rupee capital)
    def test_position_sizing_calculator(self):
        no_cap = eng.calculate_position_size(stop_pts=30, capital_inr=None, lot_size=65)
        self.assertFalse(no_cap["capital_configured"])
        self.assertEqual(no_cap["futures"]["risk_per_lot_inr"], 1950)

        with_cap = eng.calculate_position_size(
            stop_pts=30, capital_inr=500000, risk_pct=1.0, lot_size=65, option_ltp=150, option_delta=0.55
        )
        self.assertTrue(with_cap["capital_configured"])
        self.assertEqual(with_cap["max_risk_inr"], 5000)
        self.assertEqual(with_cap["futures"]["recommended_lots"], 2)  # 5000 // 1950 = 2
        self.assertGreaterEqual(with_cap["options"]["recommended_lots"], 1)

    # 9. Journal backfill + HTML report verification
    def test_journal_backfill_and_html(self):
        rows = journal.ensure_backfilled(csv_path=self.csv_file, html_path=self.html_file)
        self.assertEqual(len(rows), 8)
        stats = journal.compute_stats(rows)
        self.assertEqual(stats["net_pts"], 211.4)
        self.assertEqual(stats["win_rate_pct"], 62.5)
        self.assertEqual(stats["profit_factor"], 3.54)
        self.assertEqual(stats["green_days"], 3)
        with open(self.html_file, encoding="utf-8") as f:
            html_txt = f.read()
        self.assertIn("+211.4 PTS", html_txt)
        self.assertIn("<svg", html_txt)


class TestNiftyEngineV4Edges(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_file = os.path.join(self.tmpdir.name, "live_state.json")
        self.risk_file = os.path.join(self.tmpdir.name, "risk_config.json")
        self.metrics_file = os.path.join(self.tmpdir.name, "live_metrics_log.jsonl")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_engine_version_is_v4(self):
        self.assertEqual(eng.ENGINE_VERSION, "v4")

    # Edge 1: Shallow PDH/PDL SFP (0-40 pts, <=4 bars) + hard >40-pt fade veto on 5m
    def test_edge1_shallow_sfp_and_deep_break_veto(self):
        prior = {"pdh": 26000.0, "pdl": 25800.0}
        # Shallow PDH sweep (depth 22 pts, reclaimed in 2 bars)
        bars_shallow = [
            {"hhmm": "09:30", "open": 25980, "high": 25995, "low": 25970, "close": 25990, "volume": 1000},
            {"hhmm": "09:35", "open": 25990, "high": 26022, "low": 25988, "close": 26010, "volume": 1200},
            {"hhmm": "09:40", "open": 26010, "high": 26015, "low": 25985, "close": 25992, "volume": 1400},
        ]
        res = eng.evaluate_sfp_signals(bars_shallow, [], prior, {})
        self.assertFalse(res["fade_vetoed_5m"])
        self.assertEqual(len(res["signals"]), 1)
        self.assertEqual(res["signals"][0]["direction"], "SHORT")
        self.assertEqual(res["signals"][0]["depth_pts"], 22.0)
        self.assertIn("PDH_SHALLOW_SFP_SHORT", res["signals"][0]["flag"])

        # Deep >40-pt PDH breakout on 5m -> HARD VETO
        bars_deep = [
            {"hhmm": "09:35", "open": 25995, "high": 26055, "low": 25990, "close": 26045, "volume": 2000},
            {"hhmm": "09:40", "open": 26045, "high": 26050, "low": 25985, "close": 25990, "volume": 1800},
        ]
        res_veto = eng.evaluate_sfp_signals(bars_deep, [], prior, {})
        self.assertTrue(res_veto["fade_vetoed_5m"])
        self.assertEqual(len(res_veto["vetoes"]), 1)
        self.assertIn("SFP_5M_DEEP_BREAK_VETO_PDH", res_veto["vetoes"][0]["flag"])

        # Shallow PDL sweep (depth 18 pts, reclaimed in 1 bar)
        bars_pdl = [
            {"hhmm": "10:00", "open": 25810, "high": 25825, "low": 25782, "close": 25815, "volume": 1500},
        ]
        res_pdl = eng.evaluate_sfp_signals(bars_pdl, [], prior, {})
        self.assertEqual(len(res_pdl["signals"]), 1)
        self.assertEqual(res_pdl["signals"][0]["direction"], "LONG")
        self.assertIn("PDL_SHALLOW_SFP_LONG", res_pdl["signals"][0]["flag"])

    # Edge 2: Prior Month High/Low (PMH/PML) HTF SFP with 60m >40-pt wick snap-back allowed
    def test_edge2_pmh_pml_and_60m_deep_wick_snapback(self):
        # Synthetic daily bars spanning Nov 2026 and Dec 2026
        daily_bars = []
        base_px = 25500.0
        for d in range(1, 26):
            daily_bars.append({
                "date": f"2026-11-{d:02d}",
                "open": base_px,
                "high": 26250.0 if d == 15 else base_px + 120.0,
                "low": 25100.0 if d == 5 else base_px - 100.0,
                "close": base_px + (20.0 if d % 2 == 0 else -15.0),
            })
            base_px += 10.0
        for d in range(1, 13):
            daily_bars.append({
                "date": f"2026-12-{d:02d}",
                "open": 25900.0,
                "high": 26500.0,  # Current month high must NOT leak into PMH
                "low": 25750.0,
                "close": 25920.0,
            })
        htf = eng.compute_daily_metrics_and_htf(daily_bars, "2026-12-14")
        self.assertEqual(htf["prior_month"], "2026-11")
        self.assertEqual(htf["pmh"], 26250.0)
        self.assertEqual(htf["pml"], 25100.0)
        self.assertIsNotNone(htf["atr_14"])
        self.assertIsNotNone(htf["rv_20_pct"])

        # 60m bar wicks 58 pts above PMH (26250) and closes back below -> ALLOWED (not vetoed)
        bars_60m = [
            {"hhmm": "10:15", "open": 26210, "high": 26308, "low": 26195, "close": 26220, "volume": 50000},
        ]
        res = eng.evaluate_sfp_signals([], bars_60m, {}, htf)
        self.assertEqual(len(res["signals"]), 1)
        self.assertTrue(res["signals"][0]["deep_wick_allowed"])
        self.assertEqual(res["signals"][0]["timeframe"], "60m")
        self.assertIn("PMH_60M_WICK_SNAPBACK_SHORT", res["signals"][0]["flag"])

    # Edge 3: Asymmetric Gap Playbook (ToM SIP bid filter + gap-down continuation + panic bounce)
    def test_edge3_asymmetric_gap_playbook(self):
        # Mid-month (day 14) small/med gap-up (+0.30%) -> SHORT fade
        g_up_mid = eng.evaluate_gap_playbook(26078.0, 26000.0, datetime.date(2026, 12, 14), india_vix=14.5)
        self.assertEqual(g_up_mid["regime"], "GAP_UP_FADE_SHORT")
        self.assertEqual(g_up_mid["bias"], "SHORT")
        self.assertTrue(g_up_mid["actionable"])

        # Turn-of-Month (day 29 & day 2) gap-up -> SKIPPED due to SIP bid
        g_up_tom1 = eng.evaluate_gap_playbook(26078.0, 26000.0, datetime.date(2026, 12, 29), india_vix=14.5)
        self.assertEqual(g_up_tom1["regime"], "GAP_UP_SKIPPED_TOM_SIP")
        self.assertFalse(g_up_tom1["actionable"])
        self.assertTrue(g_up_tom1["is_turn_of_month_sip"])

        g_up_tom2 = eng.evaluate_gap_playbook(26078.0, 26000.0, datetime.date(2027, 1, 2), india_vix=14.5)
        self.assertEqual(g_up_tom2["regime"], "GAP_UP_SKIPPED_TOM_SIP")

        # Small/med gap-down (-0.30%) -> continuation SHORT
        g_dn_cont = eng.evaluate_gap_playbook(25922.0, 26000.0, datetime.date(2026, 12, 14), india_vix=12.0)
        self.assertEqual(g_dn_cont["regime"], "GAP_DOWN_CONTINUATION_SHORT")
        self.assertEqual(g_dn_cont["bias"], "SHORT")

        # Panic gap-down (-0.75% in -0.5% to -1.0%) -> bounce LONG
        g_dn_panic = eng.evaluate_gap_playbook(25805.0, 26000.0, datetime.date(2026, 12, 14), india_vix=17.0)
        self.assertEqual(g_dn_panic["regime"], "PANIC_GAP_DOWN_BOUNCE_LONG")
        self.assertEqual(g_dn_panic["bias"], "LONG")

    # Edge 4: Initial Balance (IB) width regime filter vs 14d ATR
    def test_edge4_ib_width_regime(self):
        wide = eng.evaluate_ib_regime([], atr_14=200.0, hhmm="10:20", ib_high=26100.0, ib_low=25900.0)  # 1.0x ATR
        self.assertEqual(wide["regime"], "WIDE")
        self.assertFalse(wide["fade_allowed"])
        self.assertIn("WIDE_IB_NEVER_FADE", wide["flag"])

        normal = eng.evaluate_ib_regime([], atr_14=200.0, hhmm="10:20", ib_high=26020.0, ib_low=25900.0)  # 0.60x ATR
        self.assertEqual(normal["regime"], "NORMAL")
        self.assertTrue(normal["fade_allowed"])
        self.assertFalse(normal["require_extra_oi_absorption"])

        narrow = eng.evaluate_ib_regime([], atr_14=200.0, hhmm="10:20", ib_high=25970.0, ib_low=25900.0)  # 0.35x ATR
        self.assertEqual(narrow["regime"], "NARROW")
        self.assertTrue(narrow["require_extra_oi_absorption"])
        self.assertIn("NARROW_IB_REQUIRE_EXTRA_OI_ABSORPTION", narrow["flag"])

    # Edge 5: India VIX & VRP regime switch + first-30m Spot DN + VIX UP warning
    def test_edge5_vix_vrp_regime_and_first30m_warning(self):
        r_low = eng.evaluate_vix_vrp_regime(11.2, rv_20_pct=9.5)
        self.assertEqual(r_low["regime"], "COMPRESSION")
        self.assertFalse(r_low["uncapped_runner"])

        r_bal = eng.evaluate_vix_vrp_regime(14.0, rv_20_pct=12.0)
        self.assertEqual(r_bal["regime"], "BALANCED_ORB")
        self.assertEqual(r_bal["stop_multiplier"], 1.0)
        self.assertFalse(r_bal["uncapped_runner"])

        r_vrp_neg = eng.evaluate_vix_vrp_regime(14.0, rv_20_pct=16.5)  # VRP = -2.5 < 0
        self.assertTrue(r_vrp_neg["uncapped_runner"])
        self.assertTrue(any("VRP_NEGATIVE_UNCAPPED_RUNNER" in f for f in r_vrp_neg["flags"]))

        r_high = eng.evaluate_vix_vrp_regime(19.5, rv_20_pct=15.0, spot_first30m_pct=-0.35, vix_first30m_pct=2.8)
        self.assertEqual(r_high["regime"], "HIGH_VOL_RUNNER")
        self.assertTrue(r_high["uncapped_runner"])
        self.assertGreater(r_high["stop_multiplier"], 1.2)
        self.assertTrue(r_high["spot_dn_vix_up_warning"])
        self.assertTrue(any("FIRST_30M_SPOT_DN_VIX_UP_WARNING" in f for f in r_high["flags"]))

    # Edge 6: Tuesday weekly expiry afternoon gamma-blast mode
    def test_edge6_tuesday_expiry_gamma_blast(self):
        # Dec 15, 2026 is a Tuesday weekly expiry
        tue_afternoon = datetime.datetime(2026, 12, 15, 14, 15, tzinfo=eng.IST)
        t_open = int(datetime.datetime(2026, 12, 15, 9, 20, tzinfo=eng.IST).timestamp())
        t_mid = int(datetime.datetime(2026, 12, 15, 12, 30, tzinfo=eng.IST).timestamp())
        bars_1m = [
            [t_open, 25900, 25980, 25870, 25950, 5000],
            [t_mid, 25950, 25990, 25910, 25960, 12000],
        ]
        oc_unwinding = {
            "groww_options": {"expiry": "2026-12-15"},
            "call_wall_3m": -1500,
            "put_wall_3m": 800,
            "gamma_walls": {"call_gamma_wall_3m": -1200, "put_gamma_wall_3m": 500},
        }
        gb = eng.evaluate_tuesday_gamma_blast(tue_afternoon, bars_1m, ltp=26015.0, oc_summary=oc_unwinding, expiry_dates=["2026-12-15"])
        self.assertTrue(gb["is_tuesday_expiry"])
        self.assertTrue(gb["gamma_blast_active"])
        self.assertTrue(gb["lift_1424_absorption_exit"])
        self.assertEqual(gb["direction"], "LONG")
        self.assertIn("TUESDAY_GAMMA_BLAST_LONG", gb["flag"])

        # Same breakout on a Wednesday (non-expiry) -> NOT gamma blast
        wed_afternoon = datetime.datetime(2026, 12, 16, 14, 15, tzinfo=eng.IST)
        gb_wed = eng.evaluate_tuesday_gamma_blast(wed_afternoon, bars_1m, ltp=26015.0, oc_summary=oc_unwinding, expiry_dates=["2026-12-22"])
        self.assertFalse(gb_wed["gamma_blast_active"])
        self.assertFalse(gb_wed["lift_1424_absorption_exit"])

    # Edge 7: Gamma-weighted walls (Gamma x OI) + ATM straddle +/-0.5SD/1SD + 25D skew
    def test_edge7_gamma_walls_straddle_and_25d_skew(self):
        spot = 25900.0
        now = datetime.datetime(2026, 12, 14, 10, 0, tzinfo=eng.IST)
        expiry = "2026-12-15"
        t_yrs = 29.5 / (365.0 * 24.0)
        chains = []
        for sp in range(25400, 26500, 50):
            # Put skew: puts priced at 16% IV, calls at 12.5% IV -> positive 25D skew (~+3.5 pts)
            ce_px = max(eng.bs_price(spot, sp, t_yrs, eng.RISK_FREE_RATE, 0.125, "CE"), 1.0)
            pe_px = max(eng.bs_price(spot, sp, t_yrs, eng.RISK_FREE_RATE, 0.160, "PE"), 1.0)
            # Far OTM 26400 has massive raw OI (500k) but tiny gamma; 26000 has 120k OI & huge gamma
            ce_oi = 500000 if sp == 26400 else (120000 if sp == 26000 else 20000)
            pe_oi = 500000 if sp == 25400 else (130000 if sp == 25800 else 20000)
            chains.append({
                "strikePrice": sp * 100,
                "callOption": {"strikePrice": sp * 100, "ltp": round(ce_px, 2), "openInterest": ce_oi, "prevOpenInterest": ce_oi},
                "putOption": {"strikePrice": sp * 100, "ltp": round(pe_px, 2), "openInterest": pe_oi, "prevOpenInterest": pe_oi},
            })
        raw = {
            "optionChain": {
                "expiryDetailsDto": {"expiryDates": [expiry], "currentExpiry": expiry, "expiryLotSize": 65},
                "optionChains": chains,
            }
        }
        oc, _, _ = eng.parse_option_chain(raw, spot, spot + 80.0, {}, now, india_vix=14.0)
        self.assertIsNotNone(oc)
        # Gamma-weighted walls pick 26000 / 25800 instead of far-OTM 26400 / 25400
        self.assertEqual(oc["gamma_walls"]["call_gamma_wall"], 26000)
        self.assertEqual(oc["gamma_walls"]["put_gamma_wall"], 25800)
        # Straddle range +/-0.5SD and +/-1SD
        sr = oc["straddle_range"]
        self.assertIsNotNone(sr)
        self.assertAlmostEqual(sr["plus_1sd"] - spot, sr["atm_straddle_px"], places=1)
        self.assertAlmostEqual(sr["plus_05sd"] - spot, 0.5 * sr["atm_straddle_px"], places=1)
        # 25D Put-Call IV skew detects put hedging skew (~+3.5 pts)
        sk = oc["skew_25d"]
        self.assertIsNotNone(sk)
        self.assertGreater(sk["skew_25d_pts"], 2.0)
        self.assertEqual(sk["skew_regime"], "PUT_SKEW_HEDGING")

    # Edge 8: Time-of-day microstructure + 15:15 no naked shorts + monthly rollover T-3 short drift
    def test_edge8_tod_microstructure_and_monthly_t3(self):
        self.assertEqual(eng.get_session_window("09:30")["priority"], "HIGH")
        self.assertTrue(eng.get_session_window("12:15")["strict_chop_filter"])
        self.assertTrue(eng.get_session_window("15:20")["no_naked_shorts"])

        # Hard guardrail in open_trade blocks new SHORT past 15:15 IST
        late = datetime.datetime(2026, 12, 14, 15, 20, tzinfo=eng.IST)
        res_short = eng.open_trade(
            "SHORT", 26000, 26030, t1=25940,
            state_file=self.state_file, risk_config_file=self.risk_file, now=late,
        )
        self.assertFalse(res_short["ok"])
        self.assertIn("NO_NAKED_SHORTS_PAST_1515", res_short["error"])

        # Monthly T-3 short drift: Dec 24 (Thu) -> Dec 25 (Fri, 1), Dec 28 (Mon, 2), Dec 29 (Tue, 3) = T-3
        d_t3 = datetime.datetime(2026, 12, 24, 10, 0, tzinfo=eng.IST)
        tod = eng.evaluate_tod_and_calendar(d_t3, {"expiry_date": "2026-12-29"})
        self.assertEqual(tod["trading_days_to_monthly_expiry"], 3)
        self.assertTrue(tod["is_monthly_t_minus_3"])
        self.assertTrue(any("MONTHLY_ROLLOVER_T3_SHORT_DRIFT" in f for f in tod["flags"]))

    # Edge 9: AMT Poor High/Low magnets + 1.8x-volume pin-bar absorption at walls
    def test_edge9_amt_poor_extremes_and_pinbar_absorption(self):
        # Two 30m TPO periods (09:15 & 10:15) both reach ~26000 -> Poor High; only one touches 25800 -> NOT Poor Low
        bars_tpo = [
            {"hhmm": "09:20", "high": 25998.0, "low": 25800.0},
            {"hhmm": "09:25", "high": 26000.0, "low": 25840.0},
            {"hhmm": "09:50", "high": 25950.0, "low": 25880.0},
            {"hhmm": "09:55", "high": 25960.0, "low": 25890.0},
            {"hhmm": "10:20", "high": 25995.0, "low": 25910.0},
            {"hhmm": "10:25", "high": 25992.0, "low": 25920.0},
        ]
        amt = eng.compute_amt_poor_extremes(bars_tpo)
        self.assertTrue(amt["poor_high"])
        self.assertFalse(amt["poor_low"])
        self.assertEqual(amt["high"], 26000.0)

        # 10 normal bars (vol=1000) followed by 1.8x+ vol (2200) bullish rejection pin-bar at 25900 wall
        bars_5m = [
            {"hhmm": f"09:{15 + i * 5:02d}", "open": 25930, "high": 25940, "low": 25920, "close": 25932, "volume": 1000}
            for i in range(10)
        ]
        bars_5m.append({
            "hhmm": "10:05",
            "open": 25930,
            "high": 25935,
            "low": 25895,   # within 5 pts of 25900 wall; range=40, body=2, lower_wick=35 (87.5%)
            "close": 25932,
            "volume": 2200,  # 2.2x median
        })
        abs_res = eng.detect_pinbar_absorption(bars_5m, wall_levels=[25900, 26000], proximity_pts=25.0)
        self.assertTrue(abs_res["detected"])
        self.assertEqual(abs_res["signals"][0]["direction"], "LONG")
        self.assertTrue(abs_res["signals"][0]["at_wall"])
        self.assertEqual(abs_res["signals"][0]["wall_level"], 25900.0)
        self.assertIn("WALL_ABSORPTION_PINBAR_LONG", abs_res["signals"][0]["flag"])

    # 3-minute telemetry logger (live_metrics_log.jsonl)
    def test_metrics_jsonl_logger(self):
        sample_payload = {
            "engine_version": "v4",
            "time_ist": "10:15 AM IST",
            "symbol": "NIFTY26DECFUT",
            "ltp": 26010.0,
            "markets": {"^NSEI": {"price": 25920.0}},
            "breadth": {"basis": 90.0, "basis_3m": 2.5},
            "options_walls": {
                "call_wall": 26000, "call_wall_3m": -600,
                "put_wall": 25800, "put_wall_3m": 900,
                "gamma_walls": {
                    "call_gamma_wall": 26000, "call_gamma_wall_gex": 420.5, "call_gamma_wall_3m": -600,
                    "put_gamma_wall": 25800, "put_gamma_wall_gex": 510.2, "put_gamma_wall_3m": 900,
                },
                "straddle_range": {"atm_straddle_px": 240.0, "minus_05sd": 25800.0, "plus_05sd": 26040.0, "minus_1sd": 25680.0, "plus_1sd": 26160.0},
                "skew_25d": {"skew_25d_pts": 1.85},
            },
            "vix_vrp_regime": {"india_vix": 13.8, "vrp": 1.4, "regime": "BALANCED_ORB"},
            "ib_regime": {"regime": "NORMAL"},
            "gap_playbook": {"regime": "GAP_UP_FADE_SHORT"},
            "tuesday_gamma_blast": {"gamma_blast_active": False},
        }
        ok = eng.log_live_metrics(sample_payload, log_file=self.metrics_file)
        self.assertTrue(ok)
        with open(self.metrics_file, encoding="utf-8") as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(lines), 1)
        rec = lines[0]
        self.assertEqual(rec["gamma_walls"]["call_gamma_wall"], 26000)
        self.assertEqual(rec["wall_oi_delta"]["call_wall_3m"], -600)
        self.assertEqual(rec["atm_straddle_px"], 240.0)
        self.assertEqual(rec["25d_skew"], 1.85)
        self.assertEqual(rec["basis"], 90.0)
        self.assertEqual(rec["vix"], 13.8)


if __name__ == "__main__":
    unittest.main(verbosity=2)
