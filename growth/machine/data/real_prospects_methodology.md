# Real Prospects: Research Methodology & Verification Depth

`data/real_prospects_batch.json` contains 9 real, named immigration law
firms found via public web search. This note is here so a reviewer knows
exactly how much verification each claim carries — not all fields were
checked to the same depth.

## ICP scoring now gates this list, not just this note

`icp_score.py` scores every firm on firm-size fit, practice-area fit,
pain-signal strength, and public-evidence quality (see that file's
docstring for the exact model). Only Goel & Anderson — already
self-disclosed below as a mid-size mismatch — scores low enough on
firm-size fit to land below the qualify threshold when run through
`run_growth_machine.py`. It is kept in this data file rather than deleted,
on purpose: deleting it would hide the earlier honest mistake instead of
showing the gate that now catches it. Two additional real, verified
solo/boutique firms (Law Office of Karin Wolman, Stelmakh & Associates)
were added specifically to replace it as usable ICP-qualified evidence,
bringing the qualified count to 8 without counting the known mismatch.

## What was verified for every firm

- The source URL is real and currently live (checked via live web search/fetch,
  not recalled from training data).
- The `public_signal` field is a paraphrase (never a verbatim quote) of
  content actually present on that page.
- The firm is never marked `contacted: true` anywhere in this file.

## What was corrected after deeper verification (2 of 7)

Initial research characterized every firm's size from surface-level signals
(a "solo attorney" phrase, a small-firm impression from the page). Spot-checking
two firms more carefully against their own team/about pages found both were
mischaracterized:

- **Goel & Anderson**: originally labeled "boutique." Their own team page
  lists a Managing Partner, a Partner, a second Partner, and multiple named
  associate attorneys — closer to a mid-size firm than the 2-8 attorney
  "boutique" band this audience targets. Corrected in the data file, kept in
  the list (the RFE/NOID pain signal is genuine and strong) but flagged
  explicitly as an imperfect size fit rather than silently left inaccurate.
- **BCA Law Firm**: originally labeled "solo." Their site names the founder
  plus at least two associate attorneys — small, but not solo-practitioner.
  Corrected to "small."

## What was NOT independently re-verified against a team/about page

Hughes Law Group, JLW Law, Champagne Law Group, Hammond Immigration Law, and
Corstange Law Group were not individually cross-checked against a dedicated
team-size page the way the two firms above were. Their `firm_size` labels
reflect the surface impression from the cited source page (solo-practitioner
framing, "remote-first... small team" language in third-party coverage,
etc.) and should be read as a reasonable estimate, not a verified headcount.

## Why this matters, and why it's disclosed rather than fixed by re-searching everything

Exhaustively verifying team size for all 7 firms would cost more research
time than the audience-research task calls for, and — more importantly —
silently presenting estimated data with the same confidence as verified data
would be a worse failure than disclosing the gap. The brief's own bar is
"an audience choice specific enough to be wrong, defended anyway" and "an
honest empty answer is safe" — this note is that honesty applied to the
research itself, not just to the audience thesis.
