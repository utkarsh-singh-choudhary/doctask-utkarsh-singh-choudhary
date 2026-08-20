# Task 4 — One-Page Write-Up

## What I Built

I built an **outbound growth machine targeting solo and boutique immigration law firms**, the audience with the clearest structural fit for SuperDocs’ targeted-document-editing capabilities.

The end-to-end pipeline runs as a single command:

**DISCOVER → ICP SCORE → QUALIFY/REJECT → ENRICH → PERSONALIZE → HUMAN REVIEW QUEUE → LOG**

The machine was successfully run twice on **two completely disjoint batches**, without modifying the system between runs. The two outputs are stored in `machine/output/growth_run_1.json` and `growth_run_2.json`, with `machine/compare_runs.py` confirming **zero firm overlap**.

The underlying enrichment and personalization engine was also independently validated against **two synthetic batches of five firms each** and **seven real, hand-researched immigration firms**. Detailed measurements are documented in `measurement/numbers.md`.

---

## The Decisions I Made

### Outbound over content and community

I chose to build outbound deeply rather than sketch three channels. It is the channel I could implement and validate most credibly within the available time, and it fits an audience that does not appear to be concentrated in one highly discoverable online community.

### Deterministic enrichment over an LLM dependency

The enrichment layer uses a **rules-based pain-tag classifier** rather than requiring an LLM call. This keeps the system deterministic, auditable, reproducible, and runnable without API cost.

The trade-off is explicit: this approach is reliable for the submission but will need a stronger enrichment/research layer to scale to broader and more ambiguous real-world signals.

### Never-send by construction

The system has **no send-capable code path**.

This is stronger than simply deciding not to send: the machine cannot accidentally contact a real person or company. Every generated draft stops at a human review queue.

---

## What I Deliberately Cut

* **Content/community automation:** I prioritized depth over breadth; one channel built properly is more valuable than three superficial implementations.
* **Live enrichment providers:** I did not introduce Clay/Apollo-style dependencies that would require external accounts, rate limits, and additional setup for this submission.
* **Real outreach and conversion measurement:** The brief prohibits contacting real companies, so I did not fabricate conversion results. The measurement plan is defined, but real conversion data will only exist once outreach is legitimately activated.

---

## Honest Results

Across the two independent personalization-engine batches:

* **10/10 synthetic firms** were correctly assigned a defensible pain category.
* Both runs completed in **under one second with zero errors**.
* The full growth pipeline was executed twice on fresh, non-overlapping batches.
* **5/5 discovered firms** were qualified and drafted across those runs.
* **0 firm overlap** occurred between runs.
* **0 errors** were recorded.

The full pipeline ran offline using the deterministic `FakeSearchClient` because an `ANTHROPIC_API_KEY` was unavailable in the submission environment. With a valid key, the same pipeline switches to `RealAnthropicSearchClient` without code changes.

I have not represented simulated execution as live conversion data.

---

## What I Hardened After the First Pass

Real growth systems fail on messy inputs, not clean demos, so I specifically hardened the machine against those failure modes.

### 1. Faulty records

The first version could crash when a firm was missing fields such as `practice_areas` or `contact_role`.

It now **skips malformed records individually, logs the reason, and continues processing**.

### 2. Personalization collapse

Firms sharing the same pain tag originally received identical copy.

Each pain category now has **three deterministic copy variants**, producing different messaging while remaining reproducible for the same firm.

Tests verify both:

* variation across firms
* identical output when the same input is processed again

### 3. No-send regression

A static test verifies that send-capable libraries are not imported, helping ensure the **never-send guarantee cannot silently regress**.

---

## Live Discovery, Not Just a Static List

The discovery layer was upgraded from reading a pre-built JSON file to supporting **runtime web discovery**.

`machine/discover.py` and `machine/discovery/search_client.py` can:

**search → parse candidates → validate → deduplicate → append genuinely new firms**

Every discovered record is also forced to:

`contacted: false`

in code.

If a live API key is unavailable, the system automatically falls back to the deterministic offline client so the pipeline remains executable.

The honest limitation is that the live network path could not be round-trip verified inside the submission sandbox because no `ANTHROPIC_API_KEY` was available. The integration is covered against the documented API contract, while real-world discovery was separately validated through hand-researched firms.

---

## What Real Data Exposed

The seven real firms were particularly valuable because they exposed problems that clean synthetic fixtures did not.

### Acronym mangling

The generator originally lowercased practice areas indiscriminately, turning:

**“RFE and NOID Response”**

into:

**“rfe and noid response”**

That would immediately make outreach look automated to the exact audience being targeted.

I introduced `smart_lower()` to preserve meaningful acronyms and added regression coverage.

### Weak fallback personalization

Two real firms—**Hammond Immigration Law** and **Corstange Law Group**—could not be confidently assigned a specific pain category.

The original fallback generated identical boilerplate for both.

I fixed this by introducing genuine variation into the fallback category as well, with regression tests based directly on the real-data finding.

Importantly, **5 of the 7 real firms received a specific pain classification, while 2 were honestly left “unclassified.”**

The system does not invent a pain point simply to produce a more impressive-looking personalized message.

---

## What This Demonstrates

The strongest part of this build is not that it can generate outreach.

It is that the system is designed around **repeatability, evidence, safety, and learning from failure**.

It can:

**Find new accounts → qualify them → enrich them → personalize them → queue them for human approval → log the result → learn from what breaks.**

And when real-world data contradicted assumptions, I fixed the system rather than hiding the failures.

### The next step

The logical next evolution is to turn this from a strong outbound machine into the foundation of a broader GTM system:

**Audience Research → Outbound → Content → Community → Human Approval → Measurement → Learning**

with the shared audience-research layer determining **which verticals, pain points, and signals deserve more attention next**.

The goal is not to automate sending more messages.

It is to build a **repeatable, evidence-driven GTM engine that gets better every time it runs.**
