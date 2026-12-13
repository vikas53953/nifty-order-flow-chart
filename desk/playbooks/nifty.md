# Nifty Bot — Editable Trading Playbook (Vikas)

- Read the **NIFTY futures** chart (never spot) for bias, VWAP, and levels.
- Weekly options expire **Tuesday**; new weekly cycle opens **Wednesday**; NIFTY futures expire monthly.
- Minimum **1:1.5 R:R** on every entry; no entry within 25 pts of a 100/500 option wall unless R:R >= 1.5.
- Book **50% at T1** and move runner to breakeven.
- On `TREND_UP` / `TREND_DOWN` days, drop the T2 cap and trail the runner behind the 15m low/high until 3:15 PM; allow pullback re-entries at VWAP+1SD or support; block counter-trend trades against VWAP when >= 7/10 heavyweights agree.
- Global Pulse (Nasdaq futures, India VIX, USD/INR) is display-only (`veto_weight = 0`).
- Every 3-minute tick emits **2 messages**:
  1. Message 1 (`action_call`): single action call (`DO LONG`, `DO SHORT`, `DO HOLD`, `SCALE OUT`, `MOVE STOP TO BE`, `DO EXIT`, or `DO WAIT`) + exact Groww 1-strike ITM CE/PE contract, live LTP, and lot cost.
  2. Message 2 (`tape_card`): supporting tape read + tool pills + visual Order-Flow Card **ONLY when setup changes**.
- Never stay silent on quiet ticks: post `DO WAIT` visibly.
