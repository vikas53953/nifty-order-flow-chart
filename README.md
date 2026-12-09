# Nifty Futures Order-Flow Chart (Sprint 1)

Private, read-only Nifty futures order-flow chart (**observed values only**, **made-up data first**).

- **No broker connection**, no broker login, and no order placement/modify/cancel code.
- **Recording OFF** by default (`0 bytes` of market data written to disk).
- **Export OFF** by default (export controls hidden).
- **Estimates OFF** by design (all gated outputs display `Not available on this feed`, never `0` or blank).

## Run locally on your PC

```bash
npm ci
npm run dev
```

Then open `http://127.0.0.1:5173` in your browser.

## Run verification checks

```bash
npm run typecheck
npm run test:fixtures
npm run test:sprint1
npm run build
```

See `docs/sprint-1-dod.md` for the full Sprint 1 Definition of Done and 6-step PC test script.
