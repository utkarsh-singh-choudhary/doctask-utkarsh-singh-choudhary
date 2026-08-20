# The Piece: 3-Email Cold Outreach Sequence

**Audience:** Solo & boutique immigration law firm attorneys/paralegals
**Channel:** Cold email (produced by the machine in `machine/outbound_machine.py`)
**Status:** Drafted only. Never sent to any real firm, per task rules.

This is the produced artifact called for in Task 1, Part 3 — one real piece of
work the machine would carry out, shown as it would actually read to the
audience. Email 1 is machine-generated per firm (see `machine/output/*.json`
for live examples). Emails 2 and 3 are the human-authored follow-up sequence
that would run if email 1 got no reply — these are handwritten here because a
follow-up needs to reference the *specific* silence and add new value, which
is a judgment call, not a template fill.

---

## Email 1 — Initial outreach (machine-generated, personalized per firm)

*Example, generated for "Rivas Immigration Law PLLC" — see the full JSON log for method:*

> **Subject:** A faster way to handle family-based immigration paperwork at Rivas Immigration Law PLLC
>
> Hi — reaching out to the Managing Attorney at Rivas Immigration Law PLLC.
>
> Came across your firm's work in family-based immigration, and noticed the
> turnaround hit whenever an RFE comes back and half your supporting documents
> need re-drafting under deadline pressure. That's usually a sign the
> bottleneck isn't the legal judgment — it's the manual editing loop around it.
>
> SuperDocs makes targeted, reviewed edits directly inside a document instead
> of you rebuilding it by hand: you point at what needs to change, it proposes
> the edit in place, you approve or reject each one, and the rest of the
> document stays untouched.
>
> Happy to show a 10-minute version of this against a real petition letter
> template if useful — no pressure either way.
>
> — [Your name], SuperDocs

**Why this would stop the reader:** it names their specific public pain
(RFE rework), not a generic "streamline your workflow" line, and the ask is
low-commitment (10 minutes, optional).

---

## Email 2 — Follow-up (day 4, no reply)

> **Subject:** Re: A faster way to handle family-based immigration paperwork
>
> Following up in case this got buried — no worries if the timing's off.
>
> One thing I didn't mention: SuperDocs keeps a version history with revert on
> every document, so nothing you approve is a one-way door. If an edit turns
> out wrong, you roll it back in one click rather than reconstructing the
> original from memory.
>
> If a quick look would help, I'm glad to send a 2-minute recording instead of
> asking for a call — whichever is easier on your end.
>
> — [Your name]

**Why this follow-up, specifically:** it doesn't repeat the pitch — it adds
one new, concrete fact (revert/version history) that lowers the perceived
risk of trying the product, and offers an even lower-friction format (async
video vs. a call).

---

## Email 3 — Final touch (day 9, no reply)

> **Subject:** Last note from me
>
> I'll leave it here so I'm not cluttering your inbox — if document editing
> ever becomes the bottleneck it sounded like from your RFE post, feel free to
> reach out any time: [link].
>
> Either way, appreciate you reading this far.
>
> — [Your name]

**Why this closes the loop honestly:** no manufactured urgency, no fake
scarcity. It respects that silence is often just "not now," and leaves the
door open without nagging — which matters for a law-firm audience that will
remember being spammed.

---

### Sequencing logic
- Day 0 → Email 1 (machine-generated, personalized)
- Day 4 → Email 2 (adds new information, doesn't just "bump")
- Day 9 → Email 3 (graceful exit, no pressure)
- No further contact after Email 3 without an inbound signal.

This sequence itself was **never sent**. It exists as the artifact this task
asks for — the "would send" output of the machine, shown in full.
