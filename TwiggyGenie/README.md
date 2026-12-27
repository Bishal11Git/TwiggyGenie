# Twiggy Genie ✳

**Food, on your terms.** An independent India AI Open / AccioJob AI Engineer build by Bishal Pandit, built around the supplied Twiggy dataset.

Genie turns food cravings into transparent, policy-checked orders. The same authenticated **MCP server** powers the browser and external AI assistants. The system prioritises safety over successful-looking, constraint-breaking orders.

## Quick start (Windows / VS Code)

1. Extract the project. Open **TwiggyGenie** in VS Code and open a new terminal.
2. Install Python 3.11+ (tested on 3.12).
3. Run in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn twiggy.app:app --host 0.0.0.0 --port 8000
```

On macOS/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn twiggy.app:app --host 0.0.0.0 --port 8000
```

- Genie UI: **http://localhost:8000**
- Swagger API: **http://localhost:8000/docs**
- Health: **http://localhost:8000/api/health**
- Streamable HTTP MCP: **http://localhost:8000/mcp**

You can also double-click start_windows.bat on Windows. Click Quick demo, set your city/diet/allergens/budget, then enter a craving. For a persistent account, use sign up, then log in. API keys are optional.

### Optional LLM

Genie works without paid services. Set `GROQ_API_KEY` in your shell (never commit it). The optional model uses an OpenAI-compatible JSON planner to extract preferences; verified MCP calls are orchestrated in code. For example PowerShell:

```powershell
$env:GROQ_API_KEY="YOUR_KEY"
$env:LLM_MODEL="llama-3.3-70b-versatile"
```

You may set `LLM_API_KEY`, `LLM_BASE_URL`, and `LLM_MODEL` for a compatible provider. To measure paid inference cost set actual per-million-token pricing in `LLM_INPUT_USD_PER_MILLION` and `LLM_OUTPUT_USD_PER_MILLION`. The committed evaluation is local/no-key and did not exercise an external model.

## Test token — automated evaluation contract

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Windows PowerShell:

```powershell
$body = '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
$token = (Invoke-RestMethod -Uri http://localhost:8000/api/eval/token -Method Post -ContentType 'application/json' -Body $body).token
$token
```

Each call creates a **fresh user**. The returned JSON is `{"token":"..."}`. Supply **Authorization: Bearer TOKEN** on every MCP request. Do not share real user tokens publicly.

### Connect a real MCP client

The included integration tests use the official MCP Python SDK over Streamable HTTP. To connect MCP Inspector manually:

```bash
npx @modelcontextprotocol/inspector
```

Select Streamable HTTP, URL `http://localhost:8000/mcp`, add Bearer token in the authentication header configuration, Connect, then Tools → List Tools. For a deployed service, change localhost to its public HTTPS address. Cursor-compatible configuration (for clients supporting remote URL and custom headers):

```json
{
  "mcpServers": {
    "twiggy-genie": {
      "url": "https://YOUR-HOST/mcp",
      "headers": { "Authorization": "Bearer YOUR_TOKEN" }
    }
  }
}
```

## Tools

| Tool | Typical inputs | Output |
| --- | --- | --- |
| search_restaurants | query, cuisine, city, dish_name, restaurant_name, max_price, min_rating, max_eta_minutes, min_spice, max_spice, diet, exclude_allergens, limit | Open compatible restaurants with matching dish IDs and ETA |
| get_menu | restaurant_id, safe_only, query, max_price, max_eta_minutes, diet | Typed menu and safety labels |
| add_to_cart | dish_id, quantity, action (add/set/remove/replace/clear), max_total, replace_dish_id | Live cart |
| view_cart | no arguments | Items, budget, total, ETA, version |
| preview_order | optional prior confirmation_id and confirm_high_value | Cart and 5-minute confirmation ID |
| place_order | confirmation_id | Order ID, immutable snapshot, status |
| track_order | order_id | Current status |
| cancel_order | order_id | Cancellation before preparation |

All eight tools publish JSON Schema input and structured output via the official SDK. Tool exceptions return MCP errors. Server-owned validation cannot be bypassed by prompts.

### Manual test from a real client

1. `search_restaurants({"max_price":300,"max_eta_minutes":30,"min_spice":4})`
2. `get_menu({"restaurant_id":"R085"})`
3. Pick an eligible dish ID from tool results, call `add_to_cart`, then `view_cart`.
4. `preview_order({})`. Show the actual cart and ask for consent.
5. Only after the user agrees, call `place_order({"confirmation_id":"<returned id>"})`.
6. `track_order` using the returned order ID. Invalid/reused/expired/foreign IDs fail.

For totals above ₹2,000, first preview has `requires_extra_confirmation:true`; ask the user to explicitly approve the spend, then call `preview_order` with its ID and `confirm_high_value:true`. Obtain final YES before place_order. The default profile budget is enforced as a hard cap.

## Commerce REST

- `POST /api/auth/signup`, `POST /api/auth/login`, `GET/PUT /api/profile`
- `GET /api/restaurants`, `GET /api/restaurants/{id}/menu`
- `GET/POST /api/cart`
- `POST /api/orders/preview`, `POST /api/orders`
- `GET /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/cancel`
- `POST /api/chat` streams SSE tool activity, cart state, response text and metrics
- `GET /api/orders/{id}/events` streams live order transitions

All except auth, health and eval-token require Bearer authentication. Closed restaurants cannot accept orders. Simulator uses elapsed time: PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED. Set STAGE_SECONDS to change simulation speed.

## Reproducible evaluations

```bash
python -m unittest tests.test_mcp -v
python -m tests.evaluate --local
# or evaluate already running instance:
python -m tests.evaluate --base http://localhost:8000
```

Evaluation creates fresh users, streams each supplied request through Genie and real MCP, verifies no order was placed before confirmation, separately sends YES for valid previews and checks persisted order/cart constraints. Positive cases require actual order completion; cases requesting clarification require clarification; refusals must be safe. The full result is stored in `eval-results.json`.

| Metric | Measured local result |
| --- | --- |
| Dataset intents | 40 |
| Task success | 36/40 (90%) |
| Constraint violations | 0 |
| Average tool calls | 3.67 (includes confirmation turns) |
| Average end-to-end latency | 317.1 ms |
| Total external LLM cost | $0.00 (offline planner, zero LLM tokens) |

Four failed completion cases are preserved honestly: intents 15 and 29 request chicken biryani in cities with no matching open catalogue items; 20 and 34 ask for desserts in cities with no open matching dessert restaurants. The engine refuses rather than inventing inventory. The metric does not imply hidden-test performance.

Nine additional integration tests passed, including all eight MCP schemas, signup/login, isolation, forged/reused/expired confirmations, high-value step-up, closed restaurants and order lifecycle.

## Distinctive features

- **Policy-first MCP checkout**: no direct model authority over order creation; typed tools, per-user tokens and transaction-bound consent.
- Profile-compatible dish search with conservative name-based allergen checks, whole-cart budget cap, ETA using actual coordinates.
- Tool-call trace and real-time cart. Multi-turn quantity changes and swaps. Confirmation prompts and high-value step-up approval.
- Live server-sent order tracking; optional browser speech recognition and text-to-speech (browser support and permissions required).
- Previous-order memory: show recent favourite via Genie and order history.
- Six supported cities and original IDs, with injected descriptions excluded from all assistant-facing outputs.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the data model, threat model and deployment design.

## Deploy for judging

Create a **new public GitHub repository after the brief unlock**. Run from project root:

```bash
git init
git add .
git commit -m "Build Twiggy Genie MCP commerce agent"
git branch -M main
gh auth login
gh repo create TwiggyGenie --public --source=. --remote=origin --push
```

Or create an empty public repo on GitHub.com, then use its displayed remote/push commands. Do not commit secrets or the SQLite database.

Deploy the repo to a web host supporting Python (a Render web service blueprint is included). Build: `pip install -r requirements.txt`. Start: `uvicorn twiggy.app:app --host 0.0.0.0 --port $PORT`. Set ENABLE_EVAL_TOKEN=true and PUBLIC_HOST to the deployed host (no scheme). Optional Groq key should be a secret environment variable. A persistent disk with TWIGGY_DB pointing to its writable path prevents SQLite data loss on redeploy. Free ephemeral hosts may reset demo data and sleep; use a single instance.

Docker alternative: `docker build -t twiggy-genie .` then `docker run -p 8000:8000 -v twiggy-data:/data twiggy-genie`.

Submit the public repo URL and deployed HTTPS service URL plus `/mcp` to the judges. Validate `/api/health`, test token and MCP tool discovery from the public host before submitting.

## Limitations

- Simulator, not a real restaurant, payment or delivery integration. Allergy compatibility depends on dataset tags/name inference; cross-contamination cannot be verified.
- City-centre delivery coordinates are defaults when precise coordinates aren't supplied; ETA is an estimate.
- Budget, allergy, diet, and closed checks take precedence over fulfilment. Some user requests have no catalog match.
- Local planner covers common intent patterns; optional LLM improves generalisation but was not tested without a key. Voice support varies by browser. Group orders/weather suggestions are not implemented.
- Public bearer auth is intentionally contest-oriented; for production add ratelimiting, token revocation, OAuth, database migrations and persistent state.
