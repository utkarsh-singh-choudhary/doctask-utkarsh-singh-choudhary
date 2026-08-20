const fs = require("fs");
const path = require("path");
const { JSDOM } = require("jsdom");
const Babel = require("@babel/standalone");

const FRONTEND_DIR = path.join(__dirname, "..");
const FRONTEND_URL = process.env.FRONTEND_URL || "http://localhost:5500/index.html";
const REACT_URL = "https://cdnjs.cloudflare.com/ajax/libs/react/18.2.0/umd/react.production.min.js";
const REACT_DOM_URL = "https://cdnjs.cloudflare.com/ajax/libs/react-dom/18.2.0/umd/react-dom.production.min.js";

function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }
function setNativeValue(dom, el, value) {
  const proto = el.tagName === "TEXTAREA" ? dom.window.HTMLTextAreaElement.prototype : dom.window.HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
  setter.call(el, value);
  el.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
}

async function main() {
  const pageErrors = [];
  let html = fs.readFileSync(path.join(FRONTEND_DIR, "index.html"), "utf8");
  const scriptMatch = html.match(/<script type="text\/babel"[^>]*>([\s\S]*?)<\/script>/);
  const transpiled = Babel.transform(scriptMatch[1], { presets: [["react", { runtime: "classic" }]] }).code;
  html = html.replace(scriptMatch[0], `<script>${transpiled}</script>`);
  if (process.env.VENDOR_REACT) html = html.replace(REACT_URL, process.env.VENDOR_REACT);
  if (process.env.VENDOR_REACT_DOM) html = html.replace(REACT_DOM_URL, process.env.VENDOR_REACT_DOM);
  html = html.replace(/<script src="https:\/\/cdnjs\.cloudflare\.com\/ajax\/libs\/babel-standalone[^<]*<\/script>/, "");

  const dom = new JSDOM(html, { url: FRONTEND_URL, runScripts: "dangerously", resources: "usable", pretendToBeVisual: true });
  dom.window.fetch = fetch;
  dom.window.onerror = (msg, src, line, col, err) => pageErrors.push(`${msg} ${err && err.stack}`);
  dom.window.addEventListener("unhandledrejection", (e) => pageErrors.push("unhandledrejection: " + (e.reason && e.reason.stack || e.reason)));
  await sleep(2500);
  const doc = dom.window.document;

  // Set the pile id directly to the one we already seeded via curl (env var)
  const pileId = process.env.TEST_PILE_ID;
  const pileInput = [...doc.querySelectorAll("input")].find(i => /paste a pile_id/i.test(i.placeholder || ""));
  setNativeValue(dom, pileInput, pileId);
  await sleep(300);

  console.log("=== Overview tab (new) ===");
  const tabs = [...doc.querySelectorAll(".tab")];
  tabs.find(t => /overview/i.test(t.textContent))?.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  await sleep(1500);
  let mainText = doc.querySelector(".main").textContent;
  console.log("shows Case Health tile:", mainText.includes("Case Health"));
  console.log("shows conflict field name (annual_salary):", mainText.includes("annual_salary"));

  console.log("\n=== Register tab provenance card (new) ===");
  tabs.find(t => /^register$/i.test(t.textContent))?.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  await sleep(1200);
  const provToggle = [...doc.querySelectorAll(".expand-toggle")].find(e => /show provenance/i.test(e.textContent));
  console.log("found provenance toggle:", !!provToggle);
  if (provToggle) {
    provToggle.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    await sleep(1200);
    mainText = doc.querySelector(".main").textContent;
    console.log("shows extraction confidence after expand:", mainText.includes("Extraction confidence"));
    console.log("shows value history after expand:", mainText.includes("Value history"));
  }

  console.log("\n=== Pending tab reasoning inspector (new) ===");
  tabs.find(t => /^pending$/i.test(t.textContent))?.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  await sleep(1200);
  const whyToggle = [...doc.querySelectorAll(".expand-toggle")].find(e => /why\?/i.test(e.textContent));
  console.log("found why? toggle:", !!whyToggle);
  if (whyToggle) {
    whyToggle.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    await sleep(800);
    mainText = doc.querySelector(".main").textContent;
    console.log("shows Existing value column:", mainText.includes("Existing value"));
    console.log("shows Incoming value column:", mainText.includes("Incoming value"));
    console.log("shows the actual conflicting numbers 140000/145000:", mainText.includes("140000") && mainText.includes("145000"));
  }

  console.log("\n=== Copilot widget (new) ===");
  const copilotHeader = doc.querySelector(".copilot-header");
  console.log("copilot widget present:", !!copilotHeader);
  copilotHeader.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  await sleep(300);
  const riskBtn = [...doc.querySelectorAll(".copilot-suggest button")].find(b => /why at risk/i.test(b.textContent));
  console.log("found 'Why at risk?' suggestion button:", !!riskBtn);
  riskBtn.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  await sleep(1500);
  const copilotText = doc.querySelector(".copilot-body").textContent;
  console.log("copilot answered with real conflict data:", copilotText.includes("annual_salary") || copilotText.includes("conflict"));

  console.log("\n=== Errors captured ===");
  console.log(pageErrors.length ? pageErrors : "(none)");
  dom.window.close();
  process.exit(pageErrors.length > 0 ? 1 : 0);
}
main().catch(e => { console.error(e); process.exit(1); });
