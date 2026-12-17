#!/usr/bin/env python3
"""Unit tests for GoCharting CDP footprint reader and 15m HTF swing/range/AMT analyzer."""
import datetime
import os
import sys
import unittest
from unittest.mock import patch

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if THIS_DIR not in sys.path:
    sys.path.insert(0, THIS_DIR)

import gocharting_feed as gcf  # noqa: E402


class TestFootprintParser(unittest.TestCase):
    def test_parse_footprint_bars_delta_cvd_poc_imbalances_and_absorption(self):
        # Raw GoCharting footprint format:
        # [rawPrice, [buyTrades, buyVol], [sellTrades, sellVol]] with price_divisor=10 (so 255500 -> 25550.0)
        bars = [
            {
                "date_str": "2026-12-17T10:00:00+05:30",
                "open": 25550.0,
                "high": 25555.0,
                "low": 25548.0,
                "close": 25554.0,
                "volume": 2000,
                "open_interest": 12200000,
                "oiChange": 500,
            },
            {
                "date_str": "2026-12-17T10:01:00+05:30",
                "open": 25554.0,
                "high": 25560.0,
                "low": 25552.0,
                "close": 25559.0,
                "volume": 2600,
                "open_interest": 12201500,
                "oiChange": 1500,
            },
        ]
        # Bar 0: heavy negative delta (-800) yet closes GREEN near high -> BUY ABSORPTION (passive buyers absorbing market sells)
        # Bar 1: stacked 3:1 diagonal buy imbalances at 3 consecutive price levels
        raw_fp_candles = {
            "2026-12-17T10:00:00+05:30": [
                [255480, [1, 50], [10, 450]],
                [255490, [2, 100], [12, 500]],
                [255500, [5, 250], [8, 350]],
                [255540, [4, 200], [2, 100]],
            ],
            "2026-12-17T10:01:00+05:30": [
                [255520, [1, 40], [2, 60]],
                [255530, [8, 400], [2, 80]],    # ask(400) >= 3 * bid_below(60) -> buy imb
                [255540, [10, 500], [2, 70]],   # ask(500) >= 3 * bid_below(80) -> buy imb
                [255550, [12, 600], [1, 50]],   # ask(600) >= 3 * bid_below(70) -> buy imb (3 stacked!)
                [255590, [5, 300], [1, 30]],
            ],
        }
        summary = gcf.analyze_footprint_bars(bars, raw_fp_candles, price_divisor=10.0)
        self.assertTrue(summary["available"])
        self.assertEqual(len(summary["bars"]), 2)

        b0 = summary["bars"][0]
        self.assertEqual(b0["buy_vol"], 600.0)
        self.assertEqual(b0["sell_vol"], 1400.0)
        self.assertEqual(b0["delta"], -800.0)
        self.assertEqual(b0["poc_price"], 25549.0)  # 100+500 = 600 max vol level
        self.assertEqual(b0["absorption"], "BUY_ABSORPTION")

        b1 = summary["bars"][1]
        self.assertGreater(b1["delta"], 0)
        self.assertGreaterEqual(b1["stacked_buy_imbalances"], 3)
        self.assertEqual(b1["poc_price"], 25555.0)
        self.assertEqual(b1["cum_delta"], round(b0["delta"] + b1["delta"], 1))
        self.assertEqual(summary["poc_migration"], "UP")
        self.assertEqual(summary["active_imbalance_bias"], "BUY_STACKED")
        self.assertIn("BUY_ABSORPTION", summary["absorption_signals"])

    def test_empty_footprint_marks_unavailable_honestly(self):
        bars = [
            {
                "date_str": "2026-12-17T10:00:00+05:30",
                "open": 25550.0,
                "high": 25555.0,
                "low": 25548.0,
                "close": 25554.0,
                "volume": 2000,
            }
        ]
        summary = gcf.analyze_footprint_bars(bars, {}, price_divisor=10.0)
        self.assertFalse(summary["available"])
        self.assertEqual(summary["bars"], [])
        self.assertIsNone(summary["last_bar_delta"])

    def test_previous_session_bars_excluded_at_market_open(self):
        bars = [
            {"date_str": "2026-12-16T15:28:00+05:30", "open": 25700, "high": 25705, "low": 25690, "close": 25692, "volume": 3000},
            {"date_str": "2026-12-16T15:29:00+05:30", "open": 25692, "high": 25695, "low": 25680, "close": 25682, "volume": 3000},
            {"date_str": "2026-12-17T09:15:00+05:30", "open": 25600, "high": 25615, "low": 25598, "close": 25612, "volume": 1200},
        ]
        raw_fp = {
            "2026-12-16T15:28:00+05:30": [[256950, [2, 200], [20, 2800]]],
            "2026-12-16T15:29:00+05:30": [[256850, [2, 200], [20, 2800]]],
            "2026-12-17T09:15:00+05:30": [[256100, [10, 1000], [2, 200]]],
        }
        out = gcf.analyze_footprint_bars(bars, raw_fp, price_divisor=10.0)
        self.assertTrue(out["available"])
        self.assertEqual(len(out["bars"]), 1)
        self.assertEqual(out["delta_3m"], 800.0)
        self.assertEqual(out["delta_5m"], 800.0)
        self.assertEqual(out["window_cum_delta"], 800.0)

    def test_price_gap_breaks_imbalance_stack(self):
        # Levels 25548, 25549, 25550 (gap to 25553, 25554) should NOT form a 3-level stack across the gap
        bars = [
            {"date_str": "2026-12-17T10:05:00+05:30", "open": 25548, "high": 25554, "low": 25548, "close": 25554, "volume": 2000}
        ]
        raw_fp = {
            "2026-12-17T10:05:00+05:30": [
                [255480, [1, 50], [1, 20]],
                [255490, [5, 500], [1, 20]],
                [255500, [5, 500], [1, 20]],
                [255530, [5, 500], [1, 20]],
                [255540, [5, 500], [1, 20]],
            ]
        }
        out = gcf.analyze_footprint_bars(bars, raw_fp, price_divisor=10.0)
        self.assertTrue(out["available"])
        self.assertEqual(out["bars"][0]["stacked_buy_imbalances"], 2)
        self.assertEqual(out["active_imbalance_bias"], "BALANCED")


class TestHTF15mStructure(unittest.TestCase):
    def _make_15m_bars(self, ohlc_list):
        bars = []
        base_min = 9 * 60 + 15
        for idx, (o, h, l, c, v) in enumerate(ohlc_list):
            tot = base_min + idx * 15
            hh, mm = divmod(tot, 60)
            bars.append({
                "date_str": f"2026-12-17T{hh:02d}:{mm:02d}:00+05:30",
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": float(v),
            })
        return bars

    def test_15m_swing_highs_lows_uptrend_range_and_amt(self):
        # Construct clear HH/HL 15m swing sequence with a breakout at the end
        ohlc = [
            (25500, 25520, 25490, 25515, 10000),
            (25515, 25545, 25510, 25540, 12000),
            (25540, 25570, 25535, 25560, 15000),  # Swing High 1: 25570
            (25560, 25562, 25530, 25535, 11000),
            (25535, 25540, 25515, 25525, 13000),  # Swing Low 1: 25515
            (25525, 25555, 25520, 25550, 14000),
            (25550, 25595, 25548, 25590, 18000),  # Swing High 2: 25595 (HH)
            (25590, 25592, 25560, 25565, 11000),
            (25565, 25570, 25545, 25555, 12000),  # Swing Low 2: 25545 (HL)
            (25555, 25585, 25550, 25580, 16000),
            (25580, 25615, 25578, 25610, 22000),  # BOS UP above 25595
        ]
        bars = self._make_15m_bars(ohlc)
        htf = gcf.analyze_htf_15m_structure(bars, source="gocharting_15m_tab")
        self.assertTrue(htf["available"])
        self.assertEqual(htf["source"], "gocharting_15m_tab")
        self.assertEqual(htf["latest_swing_high"]["price"], 25595.0)
        self.assertEqual(htf["latest_swing_low"]["price"], 25545.0)
        self.assertIn(htf["structure"], ("HH_HL_UPTREND", "BOS_UP"))
        self.assertEqual(htf["bos_signal"], "BOS_UP")
        self.assertIsNotNone(htf["range"]["high"])
        self.assertIsNotNone(htf["range"]["low"])
        self.assertIsNotNone(htf["amt"]["poc"])
        self.assertGreaterEqual(htf["amt"]["vah"], htf["amt"]["poc"])
        self.assertLessEqual(htf["amt"]["val"], htf["amt"]["poc"])

    def test_15m_poor_high_and_discount_zone(self):
        # Two highs within 2 pts at 25600/25599 -> poor high; price drops to lower quartile
        ohlc = [
            (25550, 25600, 25545, 25590, 15000),
            (25590, 25599, 25560, 25565, 14000),
            (25565, 25575, 25530, 25535, 16000),
            (25535, 25550, 25500, 25510, 18000),
            (25510, 25525, 25502, 25512, 13000),
        ]
        bars = self._make_15m_bars(ohlc)
        htf = gcf.analyze_htf_15m_structure(bars, source="groww_15m_resampled")
        self.assertTrue(htf["available"])
        self.assertTrue(htf["amt"]["poor_high"])
        self.assertEqual(htf["range"]["zone"], "LOWER_QUARTILE_DISCOUNT")

    def test_resample_groww_candles_to_15m(self):
        # 6 x 5-minute Groww candles with cumulative intraday volume -> 2 x 15-minute bars (3000 vol each)
        base_ts = 1797479100  # 2026-12-17 09:15:00 IST
        candles = [
            [base_ts + i * 300, 25500 + i, 25510 + i, 25495 + i, 25505 + i, 1000 * (i + 1)]
            for i in range(6)
        ]
        bars_15m = gcf.groww_candles_to_15m_bars(candles)
        self.assertEqual(len(bars_15m), 2)
        self.assertEqual(bars_15m[0]["open"], 25500.0)
        self.assertEqual(bars_15m[0]["high"], 25512.0)
        self.assertEqual(bars_15m[0]["low"], 25495.0)
        self.assertEqual(bars_15m[0]["close"], 25507.0)
        self.assertEqual(bars_15m[0]["volume"], 3000.0)
        self.assertEqual(bars_15m[1]["volume"], 3000.0)

    def test_forming_15m_candle_does_not_claim_premature_acceptance(self):
        # 4 heavy bars building value around 25550, 1 closed bar above VAH (10:15), 1 forming bar above VAH (10:30, now=10:35)
        ohlc = [
            (25545, 25560, 25540, 25550, 40000),
            (25550, 25562, 25542, 25552, 40000),
            (25552, 25560, 25544, 25548, 40000),
            (25548, 25558, 25542, 25550, 40000),
            (25555, 25610, 25555, 25605, 10000),
            (25605, 25620, 25600, 25618, 5000),
        ]
        bars = self._make_15m_bars(ohlc)  # last bar starts at 10:30 IST
        ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
        now_forming = datetime.datetime(2026, 12, 17, 10, 35, tzinfo=ist)
        htf_forming = gcf.analyze_htf_15m_structure(bars, now=now_forming)
        self.assertEqual(htf_forming["amt"]["auction_state"], "IMBALANCE_UP")
        now_closed = datetime.datetime(2026, 12, 17, 10, 46, tzinfo=ist)
        htf_closed = gcf.analyze_htf_15m_structure(bars, now=now_closed)
        self.assertEqual(htf_closed["amt"]["auction_state"], "ACCEPTANCE_ABOVE_VAH")


class TestCDPFallback(unittest.TestCase):
    def test_cdp_unreachable_returns_clean_unavailable_snapshot(self):
        with patch.object(gcf, "_cdp_list_targets", side_effect=OSError("connection refused")):
            snap = gcf.fetch_gocharting_snapshot(cdp_urls=["http://127.0.0.1:29229"], timeout=0.5)
        self.assertFalse(snap["cdp_connected"])
        self.assertFalse(snap["footprint"]["available"])
        self.assertFalse(snap["htf_15m"]["available"])
        self.assertEqual(snap["footprint"]["status"], "CDP_UNAVAILABLE")

    def test_untrusted_third_party_urls_are_rejected(self):
        self.assertTrue(gcf._is_gocharting_url("https://gocharting.com/terminal/chart/-QR5t7Dmu"))
        self.assertTrue(gcf._is_gocharting_url("https://app.gocharting.com/terminal"))
        self.assertFalse(gcf._is_gocharting_url("https://evil.com/?next=gocharting.com"))
        self.assertFalse(gcf._is_gocharting_url("https://gocharting.com.evil.com/terminal"))
        self.assertFalse(gcf._is_gocharting_url("javascript:gocharting.com"))

    def test_non_nifty_and_wrong_interval_tabs_are_ignored(self):
        targets = [
            {"type": "page", "url": "https://gocharting.com/terminal?ticker=NSE:BANKNIFTY-I", "webSocketDebuggerUrl": "ws://1"},
            {"type": "page", "url": "https://gocharting.com/terminal/chart/-QR5t7Dmu", "webSocketDebuggerUrl": "ws://2"},
        ]
        eval_results = {
            "ws://1": {"ok": True, "comboKey": "NSE:FUTURE:BANKNIFTY-I", "interval": "15m", "url": targets[0]["url"], "bars": []},
            "ws://2": {"ok": True, "comboKey": "NSE:FUTURE:NIFTY-I", "interval": "5m", "url": targets[1]["url"], "bars": []},
        }
        with patch.object(gcf, "_cdp_list_targets", return_value=targets), \
             patch.object(gcf, "_cdp_eval", side_effect=lambda ws, *a, **kw: eval_results[ws]):
            snap = gcf.fetch_gocharting_snapshot(cdp_urls=["http://127.0.0.1:29229"], timeout=0.5)
        self.assertFalse(snap["footprint"]["available"])
        self.assertEqual(snap["footprint"]["status"], "NO_1M_TAB")
        self.assertFalse(snap["htf_15m"]["available"])


if __name__ == "__main__":
    unittest.main()
