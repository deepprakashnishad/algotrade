# Dashboard

React, TypeScript and Vite. `npm run build` writes the page to `../algotrade/web`, which `algotrade/dashboard.py` serves. Nothing else runs in production: no Node, no second server.

```bash
npm install          # once
npm run build        # after every change; reload the page, no restart needed
npm test             # vitest, offline
npm run dev          # live reload at http://127.0.0.1:5173; needs the app or `python -m algotrade dashboard` running
```

| Path | |
|---|---|
| `src/api.ts` | every request: token handling, polling intervals |
| `src/types.ts` | API shapes, described in `docs/api.md` |
| `src/pages/` | one file per page; `App.tsx` has the menu and the status header |
| `src/components/` | tables, filters, SVG charts, dialogs |
| `src/styles/` | `themes.css` holds all colours, light and dark |

Rules to keep:
- The server's content security policy blocks inline scripts, inline styles in HTML, and anything from another host. No CDN fonts or scripts.
- Every command goes through `useConfirm`. In live mode the dialog must say that real money is used.
- Show the data label and "hypothetical" next to replay and shadow results, and the small-sample warning next to metrics.
- Never add paper and live trades, or different variants, into one number.
