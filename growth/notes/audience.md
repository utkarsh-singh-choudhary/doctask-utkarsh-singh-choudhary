# Task 1 — The Audience

## Submission Narrative

I would target **solo and boutique U.S. immigration law firms with roughly 2–8 attorneys that handle high-volume, document-intensive petition work**.

This is deliberately narrower than “law firms” or “legal services.” The specific combination matters: **small team + repetitive document workflows + meaningful deadline pressure + limited internal automation.**

### 1. Who are they?

These are immigration practices handling workflows such as:

* H-1B and L-1 petitions
* PERM and employment-based cases
* I-130 family petitions
* Asylum filings
* RFE/NOID responses

The strongest initial segment is a small firm where attorneys and staff still spend significant time manually adapting existing documents for each client.

A large law firm may already have dedicated automation and document-operations resources. A small specialist practice is more likely to feel the cost of every repetitive edit directly.

### 2. What do they do today?

The likely workflow is still highly manual:

**Existing Word template → copy previous document → replace client facts → reconcile supporting documents → review → revise → repeat**

Practice-management systems such as Clio or MyCase can help manage matters, but they do not necessarily solve the underlying **document-editing workflow**.

That creates a much more specific problem for SuperDocs to solve.

### 3. What would actually make them switch?

I would **not sell this audience “AI writing.”**

For legal documents, asking an attorney to trust an AI-generated document from scratch creates an unnecessary trust barrier.

The stronger proposition is:

> **Take the document you already trust and make the specific changes you need—without disturbing everything else.**

That maps directly to their existing workflow: targeted, reviewable, reversible document changes rather than open-ended AI generation.

The strongest trigger is likely **RFE/NOID response work under deadline pressure**, where repetitive document revision becomes particularly costly.

### 4. How would I find the first ten?

I would build the initial account list from public sources:

1. **AILA’s attorney directory** — identify immigration specialists by geography and practice area.
2. **LinkedIn** — search immigration attorneys and small-firm profiles, then look for signals around RFE, H-1B, asylum and related work.
3. **State bar directories** — identify immigration practitioners and cross-check firm size using the firm's own public team/about pages.

The important distinction is that I am using these sources to **identify plausible target accounts, not to imply buying intent**.

---

## This Is Not Hypothetical

I actually researched seven real firms using public information:

| Firm                        | Public signal                                               |
| --------------------------- | ----------------------------------------------------------- |
| **Goel & Anderson**         | RFE/NOID response-focused practice content                  |
| **BCA Law Firm**            | Public RFE response guidance                                |
| **Hughes Law Group**        | RFE/evidence-focused immigration content                    |
| **JLW Law**                 | Detailed RFE response process guidance                      |
| **Champagne Law Group**     | Dedicated RFE mechanics/FAQ content                         |
| **Hammond Immigration Law** | Boutique, remote-first practice focused on O-1A/NIW matters |
| **Corstange Law Group**     | Small founder-oriented practice with a broad visa mix       |

Each firm has a public source recorded in `machine/data/real_prospects_batch.json`. None was contacted, and every record is explicitly marked `contacted: false`, with a dedicated safety test enforcing that condition.

I also corrected the research when the evidence contradicted my assumptions. **Goel & Anderson and BCA Law Firm were cross-checked against their own team information, and their firm-size classifications were adjusted accordingly.** The remaining estimates are explicitly treated as surface-level rather than independently verified headcounts.

---

## What Real Data Changed

Running the machine against these seven real firms produced a useful result:

**5/7** received a specific pain classification based on explicit public evidence.

**2/7**—Hammond Immigration Law and Corstange Law Group—were left **unclassified** because the available evidence did not justify assigning them a specific pain point.

That is intentional.

I would rather have the system say:

> **“We don't have enough evidence.”**

than generate a convincing-looking but unsupported personalization.

The real data also exposed a bug that synthetic fixtures missed: the personalization engine was lowercasing phrases such as **“RFE and NOID Response,”** producing unnatural text.

I fixed this with `smart_lower()` so domain-specific acronyms such as **RFE, NOID, H-1B, and O-1A** are preserved, with regression tests added.

That reinforced an important principle for the GTM machine:

> **Real-world data is part of the product test—not just an input to it.**

---

## Why I Chose This Audience

I originally considered a broader “law firms” outbound strategy, but narrowed it because the broader category was too heterogeneous.

This segment gives the growth machine a much stronger starting hypothesis:

**Clear ICP → identifiable document workflow → observable public signals → specific pain hypothesis → personalized outreach → measurable outcome**

It also gives SuperDocs a concrete wedge rather than asking the product to solve “documents” for everyone at once.

The remaining three accounts can be sourced using the same methodology. The seven researched firms already demonstrate that the sourcing and evidence-validation process works in practice.

### Bottom line

**I would start narrow: small immigration practices with repetitive petition and RFE workflows.**

The goal is not to claim that every immigration firm needs SuperDocs.

The goal is to find firms where **the document problem is visible, the pain is credible, the workflow is repetitive, and the value of improving it can be measured.**

That gives SuperDocs a realistic first market to test before expanding the same model into other document-heavy verticals.
