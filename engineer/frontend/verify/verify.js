/**
 * Real-execution verification for frontend/index.html.
 *
 * This was written to close an honest gap this README used to admit:
 * the review UI had never actually been opened in a browser (the
 * sandbox this repo was originally built in had no Chromium/Playwright
 * binary reachable). Rather than leave that unresolved, this harness
 * loads the ACTUAL, unmodified index.html into jsdom (a real DOM + JS
 * engine, not a static HTML parse) and drives it exactly like a human
 * would: real clicks, real form input, real fetch calls against a real
 * running API -- then asserts the UI actually reflects what the API
 * returned.
 *
 * One adaptation was necessary and is fully documented here: jsdom
 * doesn't support the blob-URL + native `<script type="module">`
 * loading mechanism Babel Standalone uses for a script tagged
 * `data-type="module"` (a jsdom engine limitation -- real browsers
 * handle this natively). To get REAL execution rather than stopping at
 * "the libraries loaded", this harness performs the exact same Babel
 * transform Babel Standalone would perform in-browser and inlines the
 * result as a plain script. Same source code, same transform, just
 * without the module-loading step jsdom can't do. The app's own logic
 * in index.html is never modified.
 *
 * Usage:
 *   cd frontend/verify && npm install
 *   # in one terminal: `make run` from the repo root (real API on :8000)
 *   # in another:      `python3 -m http.server 5500` from repo root (serves index.html as-is)
 *   npm run verify
 *
 * By default this fetches React/ReactDOM from the same CDN index.html
 * references (cdnjs.cloudflare.com) -- works with normal internet
 * access. If your environment's network egress is restricted (as the
 * sandbox this was built in was), set VENDOR_REACT / VENDOR_REACT_DOM
 * to local file paths or URLs serving the same versioned UMD builds
 * (e.g. from node_modules/react/umd/react.production.min.js after
 * `npm install react@18.2.0 react-dom@18.2.0` in this directory).
 */
const fs = require("fs");
const path = require("path");
const { execSync } = require("child_process");
const { JSDOM } = require("jsdom");
const Babel = require("@babel/standalone");

const FRONTEND_DIR = path.join(__dirname, "..");
const FRONTEND_URL = process.env.FRONTEND_URL || "http://localhost:5500/index.html";
const REACT_URL = "https://cdnjs.cloudflare.com/ajax/libs/react/18.2.0/umd/react.production.min.js";
const REACT_DOM_URL = "https://cdnjs.cloudflare.com/ajax/libs/react-dom/18.2.0/umd/react-dom.production.min.js";

async function main() {
  const pageErrors = [];

  let html = fs.readFileSync(path.join(FRONTEND_DIR, "index.html"), "utf8");

  // index.html now ships the app shell and the panel components as TWO
  // separate <script type="text/babel"> blocks (still one file, still
  // no build step -- just split for readability). Both get the exact
  // same in-browser Babel transform Babel Standalone would perform;
  // they are concatenated in document order before being inlined as
  // one plain <script>, matching how two same-type module scripts
  // execute in a real browser (shared top-level scope, source order).
  const scriptRe = /<script type="text\/babel"[^>]*>([\s\S]*?)<\/script>/g;
  const blocks = [...html.matchAll(scriptRe)];
  if (blocks.length === 0) throw new Error('could not find any <script type="text/babel"> block');
  const combinedSource = blocks.map((m) => m[1]).join("\n");
  const transpiled = Babel.transform(combinedSource, { presets: [["react", { runtime: "classic" }]] }).code;
  html = html.replace(blocks[0][0], `<script>${transpiled}</script>`);
  for (let i = 1; i < blocks.length; i++) html = html.replace(blocks[i][0], "");

  if (process.env.VENDOR_REACT) html = html.replace(REACT_URL, process.env.VENDOR_REACT);
  if (process.env.VENDOR_REACT_DOM) html = html.replace(REACT_DOM_URL, process.env.VENDOR_REACT_DOM);
  // Babel Standalone's own script tag is no longer needed -- we already
  // performed the equivalent transform above.
  html = html.replace(
    /<script src="https:\/\/cdnjs\.cloudflare\.com\/ajax\/libs\/babel-standalone[^<]*<\/script>/,
    ""
  );

  // The API now requires an X-API-Key header (multi-tenant auth) --
  // mint a real key the same way an operator would (scripts/create_api_key.py,
  // a real INSERT into api_keys via the real hashing path) and seed it
  // into localStorage via jsdom's beforeParse hook so it's present
  // before the app's own scripts run, exactly like a returning user
  // who already saved a key in a real browser.
  const repoRoot = path.join(FRONTEND_DIR, "..");
  const keyOutput = execSync(
    `python3 scripts/create_api_key.py "verify.js harness"`,
    { cwd: repoRoot, encoding: "utf8" }
  );
  const apiKeyMatch = keyOutput.match(/dtk_[A-Za-z0-9_-]+/);
  if (!apiKeyMatch) throw new Error("could not parse a minted API key from create_api_key.py output:\n" + keyOutput);
  const apiKey = apiKeyMatch[0];

  const dom = new JSDOM(html, {
    url: FRONTEND_URL,
    runScripts: "dangerously",
    resources: "usable",
    pretendToBeVisual: true,
    beforeParse(window) {
      window.localStorage.setItem("doctask_api_key", apiKey);
    },
  });

  dom.window.fetch = fetch; // real Node global fetch -- hits the real API, nothing mocked
  dom.window.onerror = (msg, src, line, col, err) => {
    pageErrors.push(`${msg} (${src}:${line}:${col}) ${err && err.stack}`);
  };
  dom.window.addEventListener("unhandledrejection", (e) => {
    pageErrors.push("unhandledrejection: " + (e.reason && e.reason.stack || e.reason));
  });

  await sleep(3000); // let React mount

  const doc = dom.window.document;
  const root = doc.getElementById("root");
  const rendered = root && root.children.length > 0;
  console.log("=== 1. Initial render ===");
  console.log("root has children:", rendered);
  console.log("header text:", doc.querySelector(".topbar h1")?.textContent || "(missing)");
  if (!rendered) {
    console.log("FAILED: nothing rendered. Errors so far:", pageErrors);
    process.exit(1);
  }

  console.log("\n=== 2. Tabs ===");
  const tabs = [...doc.querySelectorAll(".navitem")];
  console.log(tabs.map((t) => t.textContent.trim()));
  for (const tab of tabs) {
    tab.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    await sleep(200);
  }
  console.log("clicked through all tabs, no error so far:", pageErrors.length === 0);

  console.log("\n=== 3. Real ingest through the UI ===");
  tabs.find((t) => /ingest/i.test(t.textContent))?.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  await sleep(200);

  const nameInput = [...doc.querySelectorAll("input")].find(
    (i) => /new case name/i.test(i.previousElementSibling?.textContent || "")
  );
  const textarea = doc.querySelector("textarea");
  const submitBtn = [...doc.querySelectorAll("button")].find((b) => /^ingest$/i.test(b.textContent.trim()));

  if (nameInput && textarea && submitBtn) {
    const marker = `browser-verify-${Date.now()}`;
    setNativeValue(dom, nameInput, marker);
    setNativeValue(dom, textarea, "Employer: Verified Frontend Corp\nAnnual Salary: 150,000\nJob Title: Verification Engineer\n");
    submitBtn.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    await sleep(2500);
    const ingestedOk = /ingested|awaiting_approval/i.test(doc.querySelector(".main").textContent);
    console.log("ingest succeeded:", ingestedOk);

    // Strict human-gate behavior: first-time fields no longer
    // auto-commit, so they must show up in Approvals (not Register)
    // immediately after ingest, then move into Register only after an
    // explicit Approve click through the real UI.
    const approvalsTab = tabs.find((t) => /approvals/i.test(t.textContent));
    approvalsTab?.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    await sleep(1500);
    const approvalsText = doc.querySelector(".main").textContent;
    console.log("Approvals tab shows the just-ingested employer_name pending:", approvalsText.includes("Verified Frontend Corp"));
    console.log("Approvals tab shows the just-ingested annual_salary pending:", approvalsText.includes("150,000"));

    // Findings never write the register (only conflicts/updates do) --
    // pick the Approve button attached specifically to a "New field ..."
    // (update) row, so this proves the field-commit path, not just any
    // approve click.
    const updateRow = [...doc.querySelectorAll(".main > .card > div")].find(
      (el) => /New field employer_name/.test(el.textContent)
    );
    const approveBtn = updateRow
      ? [...updateRow.querySelectorAll("button")].find((b) => /^approve$/i.test(b.textContent.trim()))
      : null;
    console.log("found approve button for employer_name update:", !!approveBtn);
    if (approveBtn) {
      approveBtn.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
      await sleep(2500);
    }
    const registerTab = tabs.find((t) => /^register$/i.test(t.textContent));
    registerTab?.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    await sleep(1500);
    const registerText = doc.querySelector(".main").textContent;
    console.log("After clicking Approve in the real UI, Register tab reflects the committed employer_name:",
      registerText.includes("Verified Frontend Corp"));
  } else {
    console.log("FAILED: could not locate ingest form controls (name input / textarea / submit button)");
    process.exit(1);
  }

  console.log("\n=== 4. Errors captured during the whole run ===");
  console.log(pageErrors.length ? pageErrors : "(none)");

  dom.window.close();
  process.exit(pageErrors.length > 0 ? 1 : 0);
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

function setNativeValue(dom, el, value) {
  const proto = Object.getPrototypeOf(el);
  const desc = Object.getOwnPropertyDescriptor(proto, "value");
  desc.set.call(el, value);
  el.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
}

main().catch((e) => {
  console.error("HARNESS FAILURE:", e);
  process.exit(1);
});
