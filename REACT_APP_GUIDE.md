Recommended Architecture
Keep the Python app as the backend and add a React frontend:

React + TypeScript + Vite
Separate /frontend/src/styles/*.css files
Python dashboard server remains at 127.0.0.1
Extend existing JSON endpoints instead of introducing a new framework initially
SQLite remains the source of truth
React development server can run separately; production serves compiled React assets from Python
Phase 1: API Stabilization
Turn the dashboard endpoints into a documented internal API:

GET /api/state
GET /api/trades
GET /api/trades/:id
GET /api/shadow
GET /api/replays
GET /api/reports
POST /api/replay
Existing stock and watchlist control endpoints
Add:

Consistent JSON errors
Pagination and sorting
Filters for mode, variant, symbol, date, and exit reason
Database readiness and replay job status
UTF-8 handling for Markdown and CSV outputs
API and CSRF tests
Phase 2: React Shell
Replace PAGE in dashboard.py with a React build:

Professional dark/light institutional trading aesthetic
Sidebar navigation
Status header
Responsive layout
Loading, empty, error, and confirmation states
Separate CSS for layout, components, tables, charts, and themes
No inline CSS or inline JavaScript
Suggested sections:

Overview
Live / Paper
Trades
Reports
Replay
Configuration
Alerts
Phase 3: Live Monitoring
Build graphical views for:

Account mode and kill-switch status
Feed health
Square-off countdown
Open positions
Monitored stocks
Setup and trigger levels
2m, 5m, and 15m indicators
Mandatory conditions and filters
Stock testing progress
Enable, disable, quantity, and approve controls
Confirmation dialogs for destructive or quantity actions
The existing event-loop command mechanism must remain unchanged.

Phase 4: Trade and Report Explorer
Add:

Sortable, filterable trades table
Trade detail drawer
Entry, stop, exit, R-multiple, MFE, MAE, and charges
Indicator and setup snapshots
Real versus shadow versus replay badges
Export links for every existing report
Summary and variant performance cards
Win/loss, P&L, profit factor, drawdown, and expectancy charts
Small-sample warning everywhere results appear
Use trades.csv, by_variant.csv, and summary.md as starting datasets, but the UI should primarily read structured SQLite/API data.

Phase 5: Replay Workspace
Create a graphical replay runner:

Date range picker
Kite history or CSV source selector
Watchlist display
Variant selection
Out-of-sample percentage
Virtual slippage and square-off display
Replay run button
Job progress and cancellation
Replay run history
Comparison between variants and samples
Direct navigation to affected trades
Clear “hypothetical” and synthetic/real-data labels
Replay processing should run as a controlled background job and never use real-order execution.

Phase 6: Production Polish
WebSocket or short polling for live updates
Charts using Recharts or a similar React library
TanStack Table for trading tables
TanStack Query for API caching and refresh
Keyboard navigation
Responsive desktop/tablet layouts
Chart and table accessibility
Unit, integration, CSRF, and browser tests
Windows startup instructions
Optional Electron packaging later, only if a native desktop application becomes necessary
Safety Requirements
The GUI must not weaken:

Paper mode defaults
Live trading authorization guard
Quantity caps
Broker-side protective-stop rules
One-position-per-stock limits
Square-off timing
No overnight-position behavior
Existing exit logic
A suitable implementation sequence is:

Fix and test API/report encoding.
Set up the React build.
Migrate read-only views.
Add safe controls.
Add replay execution and history.
Polish and package.
This can be developed without replacing the existing Python trading engine or changing strategy rules.