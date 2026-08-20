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

  const pileId = process.env.TEST_PILE_ID;
  const pileInput = [...doc.querySelectorAll("input")].find(i => /paste a pile_id/i.test(i.placeholder || ""));
  setNativeValue(dom, pileInput, pileId);
  await sleep(300);

  console.log("=== Document X-ray (new) ===");
  const tabs = [...doc.querySelectorAll(".tab")];
  tabs.find(t => /^register$/i.test(t.textContent))?.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  await sleep(1200);
  const provToggle = [...doc.querySelectorAll(".expand-toggle")].find(e => /show provenance/i.test(e.textContent));
  console.log("found provenance toggle:", !!provToggle);
  provToggle.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  await sleep(1200);
  const xrayToggle = [...doc.querySelectorAll(".expand-toggle")].find(e => /X-ray/i.test(e.textContent));
  console.log("found X-ray toggle:", !!xrayToggle);
  if (xrayToggle) {
    xrayToggle.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    await sleep(1200);
    const mark = doc.querySelector("mark");
    console.log("highlighted <mark> element present:", !!mark);
    console.log("highlighted span text:", mark ? JSON.stringify(mark.textContent) : null);
    // The highlighted span should be a real substring of the field value shown above it
    const mainText = doc.querySelector(".main").textContent;
    console.log("full source text visible around highlight:", mainText.includes("Beneficiary") || mainText.includes("Employer"));
  }

  console.log("\n=== Multi-turn Copilot (new) ===");
  const copilotHeader = doc.querySelector(".copilot-header");
  copilotHeader.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  await sleep(300);
  const input = doc.querySelector(".copilot-input input");
  const askBtn = doc.querySelector(".copilot-input button");

  setNativeValue(dom, input, "What has this cost so far?");
  askBtn.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  await sleep(1500);
  let copilotText = doc.querySelector(".copilot-body").textContent;
  console.log("first turn answered:", copilotText.includes("spent across"));

  setNativeValue(dom, input, "why?");
  askBtn.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  await sleep(1500);
  copilotText = doc.querySelector(".copilot-body").textContent;
  const msgCount = doc.querySelectorAll(".copilot-msg").length;
  console.log("message count after 2 real turns (>= 5 incl. greeting):", msgCount, msgCount >= 5);
  console.log("second turn (follow-up) got a real response, not an error:", !copilotText.includes("Couldn't reach the API"));

  console.log("\n=== Errors captured ===");
  console.log(pageErrors.length ? pageErrors : "(none)");
  dom.window.close();
  process.exit(pageErrors.length > 0 ? 1 : 0);
}
main().catch(e => { console.error(e); process.exit(1); });
