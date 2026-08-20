# doctask review UI — command center

A single-page React app that gives the human gate (behavior #3) an
operational command-center layout instead of a flat set of tabs:
sidebar navigation with a live pending-item badge, a real pipeline
strip showing where the most recent run actually is, an Approvals
view that surfaces conflicts, findings, *and* first-time field updates
together as one queue (with evidence), a Register deliverable view
with provenance/X-ray/history per field, a Sources browser, an Audit
Log, and Ruleset/Cost panels — plus a sticky "N items awaiting review"
bar that follows you across tabs whenever there's pending work.

## Run it

No build step. No `npm install`.

```
python3 -m http.server 5500
```

then open `http://localhost:5500/frontend/` in a browser, with the API
running (`make run`, or `uvicorn app.api.main:app`) at
`http://localhost:8000`. The API base is editable in the top-right
input if you're running the API somewhere else.

Every endpoint now requires an API key (multi-tenant auth -- see the
main README's "Real LLM extraction + multi-tenant auth" section).
Mint one with `python3 scripts/create_api_key.py "My Org"` and paste
it into the password-style "X-API-Key" field next to the API base
input in the top bar; it's stored in `localStorage` alongside the API
base so it persists across reloads. Without a key, every panel will
show a "Missing or invalid API key" error instead of data.

Or just open `frontend/index.html` directly from disk (`file://`) --
CORS is wide open on the API for exactly this (see `app/api/main.py`),
so either works.

## Why zero build step

React 18 + Babel Standalone, both loaded from a CDN
(`cdnjs.cloudflare.com`), transpiling JSX in the browser at load time.
This is a deliberate trade-off, not an oversight:

- **Buys**: a stranger can go from clone to a working review UI in the
  time it takes to run one `python3 -m http.server` command -- no
  `npm install`, no `vite build`, no Node version to match.
- **Costs**: no TypeScript, no component library, no build-time
  optimization, and in-browser JSX transpilation is slower than a
  precompiled bundle (fine at this UI's scale; wouldn't be at a much
  larger one).

The app ships as two `<script type="text/babel">` blocks in one
`index.html` (app shell/nav in the first, the panel components in the
second) rather than one giant block, purely for readability -- both
execute in the same top-level scope, in document order, exactly as
two same-type module scripts would in a real browser.

## What it talks to

Every panel is a real fetch against the live API -- no UI-only code
path, no mock data:

- `POST /ingest`, `POST /ingest/upload` (Ingest panel -- paste text or
  drop a PDF/DOCX/TXT/MD file)
- `GET /piles/{id}/pending`, `POST /piles/{id}/resolve` (Approvals --
  `item_type` is `"conflict"`, `"finding"`, or `"update"`; every
  first-time field waits here too, see "The human gate" below)
- `GET /piles/{id}/register`, `GET /piles/{id}/diff`,
  `GET /piles/{id}/documents/{id}` (Register -- value, provenance,
  full change history, and an exact-span X-ray into the source text)
- `GET /piles/{id}/documents` (Sources -- added alongside this
  redesign specifically to back this panel with real data instead of
  a placeholder)
- `GET /piles/{id}/diff` again, reversed into an activity feed (Audit
  Log)
- `GET/POST /piles/{id}/ruleset`, `GET /piles/{id}/cost`
  (Ruleset / Cost)
- `GET /runs/{id}` (Overview -- renders the pipeline strip from the
  real `stage_log` the graph itself recorded for the most recent run)
- `GET /metrics` (topbar -- a real reachability probe every 15s; this
  is the *only* "system status" signal shown. There's no fake "5
  services all green" strip standing in for health checks the backend
  doesn't expose yet)
- `POST /piles/{id}/copilot` (floating Case Copilot widget)

## The human gate, made literal in the UI

Approving isn't a formality anywhere in this app. A newly-ingested
document's facts never appear in the Register tab -- they show up in
Approvals as `"New field <name>: <value>"` rows, next to any conflicts
and rule findings, each with a "why?" expander showing the evidence
(source document, confidence, exact value). Nothing reaches the
Register without an explicit Approve click going through the same
`POST /piles/{id}/resolve` call a machine caller (MCP) would use.
Rejecting one item never touches the others.

## Verified with real execution, not just static inspection

A true GUI browser (Chromium/Playwright) still isn't reachable in the
sandbox this repo lives in. `frontend/verify/` drives the actual,
unmodified `index.html` through **jsdom** -- a real DOM and JS engine,
not a static parse: real React mount, real clicks through every nav
item, real form input (including a real file-free text ingest), and
real `fetch` calls against a live running API, then asserts the UI
reflects exactly what came back.

```bash
cd frontend/verify && npm install
# terminal 1: make run                        (real API on :8000)
# terminal 2: python3 -m http.server 5500      (from the repo root)
npm run verify
```

If your sandbox's network egress blocks the React CDN (as this
project's build environment does), point the harness at a locally
vendored copy instead of the CDN:

```bash
cd frontend/verify && npm install   # also installs react/react-dom locally
python3 -m http.server 5501 --directory node_modules &   # serves the vendored UMD builds
VENDOR_REACT=http://localhost:5501/react/umd/react.production.min.js \
VENDOR_REACT_DOM=http://localhost:5501/react-dom/umd/react-dom.production.min.js \
npm run verify
```

What this actually proved, live, against a real Postgres-backed API:
- a real API key is minted the normal way (`scripts/create_api_key.py`'s
  own code path -- a real row in `api_keys`, real SHA-256 hashing) and
  seeded into `localStorage` before the app mounts, exactly like a
  returning user in a real browser
- the app mounts (`root has children: true`), header renders correctly
- all 8 nav items (Overview / Ingest / Approvals / Register / Sources
  / Audit Log / Ruleset / Cost) render and are clickable with zero
  console or page errors
- typing into the real ingest form and clicking "Ingest" produces a
  real, authenticated `POST /ingest` call and a real success response
- the just-ingested `employer_name` and `annual_salary` show up in
  **Approvals**, not Register -- proving the strict human-gate change
  actually reflects in the UI, not just the API
- clicking the real "Approve" button next to the `employer_name`
  update fires a real `POST /piles/{id}/resolve` call, and switching
  to Register then shows the field genuinely committed -- fetched
  fresh from `GET /piles/{id}/register`, not cached or mocked

One adaptation was required and is fully documented in
`verify/verify.js`: jsdom can't execute the blob-URL +
`<script type="module">` mechanism Babel Standalone uses for a script
tagged `data-type="module"` (a jsdom engine limitation, not an app
bug -- real browsers handle this natively). The harness performs the
identical Babel transform in Node -- now across *both* `text/babel`
blocks, concatenated in document order -- and inlines the result as a
plain script instead of relying on jsdom's module loader; the app's
own `index.html` logic is never touched or modified.

**What this still doesn't prove**: pixel-level layout/CSS rendering,
and real browser-specific behavior (focus handling, real click
hit-testing, actual visual overflow). If a true browser becomes
available before the demo video, an actual click-through pass is
still worth 10 minutes -- but the functional gap (does the code
actually run and talk to the API correctly) is closed.
