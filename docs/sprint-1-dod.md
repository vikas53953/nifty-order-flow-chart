# Sprint 1 Definition of Done — Private Nifty Futures Order-Flow Chart

Version: 1.0 · Date: 2026-12-08 (IST) · Mode: Simulated data only · Read-only · Observed values only

Labels:
- **CONFIRMED** = directly verified in code, test output, or approved Foundation documents.
- **REPORTED** = stated by a prior session or third party.
- **UNVERIFIED** = not yet checked or awaiting a future gate.

---

## 1. Sprint 1 Scope and Hard Boundaries

Sprint 1 builds one thin, verifiable slice on **made-up data only** across four confirmed features:

| Feature | Screen | Feature IDs | Spec Rules |
|---|---|---|---|
| **A. Permissions first** | Screen 04 | F07 | SP-01, SP-24, SP-26 |
| **B. Sampled price and volume chart** | Screen 01 | F02, F03, F08–F10 | SP-02, SP-03, SP-05–SP-07, SP-09, SP-18, SP-29 |
| **C. Breaks and data quality** | Screen 03 | F04, F05 | SP-08, SP-10, SP-12–SP-17 |
| **D. Made-up data replay** | Screen 05 | F24 | SP-04, SP-20, SP-21 |

**Hard boundaries (must hold on every PR):**
1. No broker connection, no broker login, and no paid data purchase.
2. No order placement, modification, or cancellation code anywhere (SP-01).
3. Observed values only: estimates switch stays OFF; no estimated footprint, delta, CVD, imbalance, or profile.
4. No market data written to disk when recording is OFF (`0 bytes`, SP-24).
5. No export controls rendered when export is OFF (SP-24).

---

## 2. Definition of Done Rules (Mapped to Sprint 1)

| # | Rule | Sprint 1 Exit Proof | Status at Lock Time |
|---|---|---|---|
| 1 | **Test written first (red proof)** | Automated Sprint 1 test suite (`tests/sprint1/*.test.ts`) runs before implementation code exists and fails with `NotImplementedError`. Once implementation passes all tests, tests are locked. | **CONFIRMED** (red proof captured before build) |
| 2 | **Made-up data is not enough** | Sprint 1 features are marked **"proven on made-up data"**, never **"done"**, until verified on a real broker feed on Vikas's PC (Sprint 3, gated on G1 & G2). | **UNVERIFIED** (blocked on G1, G2) |
| 3 | **Builder is not the tester** | A different model independently verifies Sprint 1 implementation and files a written report with CONFIRMED / REPORTED / UNVERIFIED labels. | **UNVERIFIED** (runs after build) |
| 4 | **Evidence, not words** | Every PR includes CI test output and before/after screenshot or short video. | **UNVERIFIED** (runs per PR) |
| 5 | **Vikas's PC test passes** | All 6 steps in Section 5 pass on Vikas's PC with screenshot or short video. | **UNVERIFIED** (runs after build) |
| 6 | **Missing or failed proof means not done** | Any missing or failed proof sends the feature back to build; Sprint 2 does not start. | **CONFIRMED** (enforced policy) |
| 7 | **Poster's live-AI gate (G7) decided** | Awaits Vikas's recorded answer to Decision D5. Never counted as passed by default. | **UNVERIFIED** (open gate G7) |
| 8 | **Version 1.0 daily-use proof** | One week of daily use with no major bug (dated use log) at Release. | **UNVERIFIED** (Release gate) |

---

## 3. Feature-to-Test Traceability Matrix

### A. Permissions First (`tests/sprint1/feature-a-permissions.test.ts`)

| Spec / Feature | Verification Check |
|---|---|
| SP-24, F07 | With no permission record, app opens on `permissions` screen only; all 5 switches (`display`, `recording`, `replay_recorded`, `estimates`, `export`) are OFF and `UNVERIFIED`; no market data visible. |
| SP-24 | Attempting to enable any switch without `source`, `recordedDateIso`, and `wording` keeps it OFF. |
| SP-24 | Valid permission record enables only that switch and keeps the other four OFF. |
| SP-24 | After simulated replay with `recording` OFF, disk holds `0 bytes` of market data. |
| SP-24 | With `export` OFF, `exportControlPresent` is `false`. |
| SP-26 | Secrets never appear in logs; zero outbound network hosts in Sprint 1 simulated mode. |
| SP-01 | Snapshot-only adapter exposes no order placement, modify, or cancel methods. |

### B. Sampled Price and Volume Chart (`tests/sprint1/feature-b-sampled-chart.test.ts`)

| Spec / Feature | Verification Check |
|---|---|
| SP-02, F02 | One Nifty future and expiry shown on screen; rolling Expiry A -> Expiry B carries `0` units across and records a `roll` break. |
| SP-03 | `Lots = units / lotSizeUnits`: lot size 50 and 150 units shows `3` lots. |
| SP-05 | Depth-only snapshot (day volume unchanged at 115) adds `0` volume and does not recount last fill. |
| SP-06 | Same-bar day volume 100 -> 115 adds `+15` to bar and `+15` to `notPlacedUnits`; no price row gets an allocation (`"Not available"`, never `0`). |
| SP-07 | Volume jump `+300` with last fill `75` adds `+300` to bar; side stays `unknown`, price stays `not_placed`, no price row allocated. |
| SP-09, F08 | Every displayed number carries both `sideLabel` and `priceLabel`; quote list title is `"Sampled quote history"` and `"tape"` never appears on screen. |
| SP-18, F10 | Snapshots at `09:15:59` and `09:16:01 IST` (`+20`) give `0` to `09:15` bar, `0` to `09:16` bar, and `20` to `edgeVolumeUnits`; screen displays `"The feed is irregular. Bar volume has no fixed error bound."`. |
| SP-29, F03 | All times display in IST (`03:45:00 UTC` -> `09:15:00`). |
| Primary totals | Primary fixture reconciles exactly: `bar 4,950 + break 500 + edge 0 + notSeen 20,000 = 25,450` (`difference = 0`). |

### C. Breaks and Data Quality (`tests/sprint1/feature-c-breaks-quality.test.ts`)

| Spec / Feature | Verification Check |
|---|---|
| SP-08 | Snapshot-only adapter marks `footprint_cells`, `delta`, `cvd`, `imbalance`, `price_profile`, `poc`, and `tape` as `"Not available on this feed"` (never `0` or empty). |
| SP-10, F05 | Quality panel displays coverage percent alongside `"Accuracy: not measured"`. |
| SP-12, F04 | Stream with one break of each of the 6 kinds (`late_start`, `gap`, `reconnect`, `volume_reset`, `session_change`, `roll`) shows 6 marks and `breakCount === 6`. |
| SP-12 | 8-second gap (`09:15:06` to `09:15:14 IST`) splits price line into 2 segments and marks `"No data"`. |
| SP-13 | Comparable reconnect (`10,000` -> `10,500`) holds `+500` on break as `not_placed` / `unknown`; non-comparable reconnect starts a fresh baseline and shows `"Volume during break: unavailable"`. |
| SP-14 | Volume reset (`41,000 -> 200`), session change, and roll start fresh baselines and never produce a negative number. |
| SP-15 | Late start at `40,000` creates no initial `IntervalVolume` and displays `"Not seen: 40,000"`. |
| SP-16 | Duplicate tick at `09:15:04 IST` adds `0` volume and increments `repeatCount` to `1`. |
| SP-17 | Feed without source sequence displays `"This feed has no sequence number. A lost update cannot be detected."`. |

### D. Made-Up Data Replay (`tests/sprint1/feature-d-synthetic-replay.test.ts`)

| Spec / Feature | Verification Check |
|---|---|
| SP-04 | 100 made-up snapshots produce `100` Snapshot records and `0` Execution records. |
| F24 | Replay shows `"Made-up data"` label with no broker, account, or market-data permission. |
| SP-20 | Live step-by-step (`runLiveStream`) and batch replay (`runSyntheticReplay`) produce strictly equal results on both primary and 100-snapshot fixtures. |
| SP-20, SP-21 | Result stores all 5 calculation rule names and versions (`barEdge`, `rowSize`, `imbalanceCompare`, `valueArea`, `estimateRule`) and shows them on screen. |
| SP-21 | Updating a rule version changes the new result's stored version while older results keep their original version. |

---

## 4. Deterministic Simulated-Data Fixtures (`tests/fixtures/synthetic-fixtures.ts`)

| Fixture | Purpose | Exact Known Totals / Invariants |
|---|---|---|
| `PRIMARY_SYNTHETIC_SNAPSHOTS` | Main Sprint 1 session (aligned with Screens 01, 03, 05 & PC test) | 13 raw snapshots (12 unique + **1 duplicate tick** at `09:15:04 IST`), **1 missing-quote gap** (`09:15:06`–`09:15:14 IST`, 8s). Lot size `50`. `notSeen = 20,000` (400 L), `bar = 4,950` (99 L), `break = 500` (10 L), `edge = 0`, `lastDayVolume = 25,450` (509 L), `difference = 0`. |
| `DEPTH_ONLY_AND_BAR_VOLUME_FIXTURE` | SP-05 & SP-06 | `100 -> 115` (`+15` bar) followed by depth-only snapshot at `115` (`+0`). |
| `VOLUME_JUMP_MISSING_FILLS_FIXTURE` | SP-07 | `1,000 -> 1,300` (`+300` bar) with `lastFill = 75`. No price row allocation. |
| `CROSS_BAR_EDGE_FIXTURE` | SP-18 | `09:15:59 -> 09:16:01 IST`, `+20` units -> `edgeVolume = 20`, both bars `0`. |
| `EXPIRY_ROLL_FIXTURE` | SP-02 | Expiry `2026-11-26` -> `2026-12-31`: `1` roll break, `0` units carried across. |
| `SIX_BREAK_KINDS_FIXTURE` | SP-12, SP-14, SP-15 | Exactly 1 of each break kind (`late_start` at 40,000, `gap`, `reconnect`, `volume_reset` 41,000->200, `session_change`, `roll`). |
| `RECONNECT_COMPARABLE_FIXTURE` / `RECONNECT_NON_COMPARABLE_FIXTURE` | SP-13 | Comparable (`10,000 -> 10,500`, `+500` on break) vs non-comparable (`counterId` changed -> `"Volume during break: unavailable"`). |
| `HUNDRED_SNAPSHOTS_FIXTURE` | SP-04 & SP-20 | 100 snapshots (`10,000` to `14,950`, `+50`/step) -> `0` Execution records; live == replay. |

---

## 5. Vikas's PC Test Script for Sprint 1 (Runs After Build)

| # | Action | Required Result |
|---|---|---|
| 1 | Open the app. | Permission screen only. Five switches are OFF. No price shown. |
| 2 | Start the made-up day replay. | Price points and volume bars appear. Label says `'Made-up data'`. Expiry and IST times visible. |
| 3 | Inspect the gap from `09:15:06` to `09:15:14 IST`. | Price line is broken. `'No data'` shown. No bar inside the gap. |
| 4 | Open the data quality panel. | Break count shown. `'Accuracy: not measured'` visible. `'no sequence number'` warning visible. |
| 5 | Check footprint, delta, CVD, imbalance, and profile. | Each shows `'Not available on this feed'`. Never `0`. Never blank. |
| 6 | Close the app and inspect its data folder. | `0 bytes` of market data on disk. |

---

## 6. Open Gates

| Gate | Description | State | Blocks |
|---|---|---|---|
| **G1** | Vikas selects a broker | Open | Sprint 3 |
| **G2** | Selected broker's terms recorded | Open (**UNVERIFIED**) | Sprint 3 |
| **G3** | Remaining Foundation decisions (D2–D5) | Open (D1 answered: observed values only) | See G7 |
| **G6** | Tests exist and fail first (red proof) | **CONFIRMED** (suite locked and failing on stubs) | Unblocks Sprint 1 build PRs |
| **G7** | Poster's live-AI test gate (Decision D5) | Open (Owner: Vikas) | End of Sprint 1 |
