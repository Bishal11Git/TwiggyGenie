# Twiggy Genie — architecture and trust boundaries

## Deployment

One FastAPI process serves the browser (HTML/CSS/JS), REST commerce API and the official Python MCP SDK's stateless Streamable HTTP server at **/mcp**. The app can run in Docker or on a Python web service. The Genie orchestrator consumes MCP over loopback HTTP using the official SDK ClientSession, not private tool-function calls. Third-party assistants use the same endpoint over HTTPS.

```mermaid
flowchart LR
  UI[Genie web UI] -->|Bearer + SSE| API[FastAPI /api/chat]
  API --> Planner[Local or optional LLM constraint planner]
  Planner --> Agent[Bounded deterministic orchestrator]
  Agent -->|Authenticated MCP client| MCP[Streamable HTTP /mcp]
  Assistant[External MCP client] -->|Bearer| MCP
  MCP --> Commerce[Commerce policy and transactions]
  REST[REST commerce endpoints] --> Commerce
  Commerce --> SQLite[(SQLite)]
  Commerce --> Catalogue[120 restaurants / 3000 dishes]
  Commerce --> Sim[Timestamp-based order simulator]
  Sim -->|SSE| UI
```

## Data and identity

- The dataset's original IDs remain unchanged. Catalogue JSON is immutable and loaded on startup.
- User records contain the diet, excluded allergens, delivery address/city/coordinates and budget. Passwords use PBKDF2-HMAC-SHA256 with per-user random salt and 310,000 iterations. Random 256-bit tokens are stored only as SHA-256 hashes, expire at seven days and bind to a user.
- All cart, confirmation and order reads/writes are scoped to the authenticated identity; MCP does not accept an identity parameter.
- Each cart has a monotonically increasing version. Cart mutation, confirmation consumption, order insertion, and cart clearing are transactional.
- SQLite is ideal for a single-instance contest demo. For a scaled service, migrate these tables to Postgres with transactional row locks and move agent state to Redis; keep one process for the current demo.

## Decision pipeline

The local constraint parser understands specific dishes, cuisine, quantity, budget, eta, spice, diet and exclusions. An optional OpenAI-compatible LLM proposes additional search constraints; output is validated and may never call checkout or invent dish IDs. The actual tools are invoked through MCP. Candidate dishes must match the real catalogue. Selection ranks eligible items by rating, ETA, price, then ID. No-match responses make the limitation explicit rather than violate a constraint.

A plain "yes" only acts when Genie retains a current preview for that user. Edits invalidate that preview; the server independently validates it anyway. High-value checkout needs an extra explicit approval, a second preview and final consent. Remote clients are instructed to show preview and ask a human first. A remote bearer-token holder is trusted to relay the human's confirmation; MCP cannot independently verify their human UI.

## Safety boundaries

| Risk | Enforcement |
|---|---|
| Diet and allergies | Predicate in search plus independent checks on add, preview and place; name-based conservative ingredient exclusions supplement dataset tags. |
| Closed/out-of-city restaurant | Recheck availability and city on every cart write, preview and placement. |
| Budget | Default budget is a hard cap; explicit lower cap stored on the cart. Changing budget via profile clears cart; high-value checkout needs two approvals. |
| Prompt injection | Free-text restaurant descriptions are dropped via explicit field allowlist. Optional model sees user text and restricted preferences, no catalogue prose. |
| Forged/stale/reused confirmation | Random ID, 5-minute TTL, owner, amount and cart version binding, consumed atomically. |
| Privacy | Server never takes owner ID from tool input. Browser uses textContent for catalogue/chat output; tokens are in sessionStorage, not embedded in source. |
| Cancellation | Only PLACED/ACCEPTED may cancel; terminal cancellation persists. |

Allergen safety is determined by the supplied demo metadata and conservative name checks, not verified kitchen practices or cross-contamination. ETA uses haversine distance × 1.2 road factor, estimated vehicle speed 25 km/h, 3 minutes pickup + dish prep. Missing coordinates use the dataset city's centre. Delivery fee is zero for the simulation. Orders may contain dishes from multiple restaurants; ETA is max estimated line ETA. Timestamp-derived state survives server restart, with each stage 20 seconds by default.

## Production hardening beyond this demo

TLS termination, rate limiting on signup/eval-token and login, account recovery, token revocation/rotation, verified address geocoding, true restaurant opening timezone, actual delivery and payment integrations, CSP, persistent database disk, and OAuth discovery for clients requiring OAuth authorization. Keep eval token enabled ONLY for the competition's synthetic environment. Explicitly configure PUBLIC_HOST to enable MCP DNS rebinding protection. The current session state is in memory by design; losing it safely requires another preview.
