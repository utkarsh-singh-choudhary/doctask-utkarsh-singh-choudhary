# Draft Answers — THE QUESTIONS

These go on the submission form when it arrives; drafting here first so I can
refine them with real product/testing experience before submitting.

## Question 1. What broke?

While using SuperDocs during the task, I noticed the following issues:

- 1. Draft message disappears when a queued message is sent

If a message is already queued and I start writing another message in the text box, the text I have written disappears when the queued message is sent.

**Expected:** The message I was drafting should remain in the input box after the queued message finishes, so I can continue or send it.

**Impact:** High. It can cause users to lose work they have already typed, which is especially frustrating for longer instructions.

---

- 2. Unable to remove multiple uploaded documents

When I uploaded multiple documents one after another, I was sometimes unable to remove them using the **X** button.

**Expected:** Each uploaded document should be removable immediately through its X button.

**Impact:** Medium–High. Once unwanted files are attached, the user can be forced to continue with documents they did not intend to include.

---

- 3. Pasting long text and choosing "text" cannot be undone with Ctrl+Z

When I pasted a long piece of text, SuperDocs asked whether I wanted to paste it as a **document or text**. When I selected **text**, I could not undo that action using **Ctrl+Z**.

**Expected:** Ctrl+Z should undo the insertion in the normal way users expect from a document editor.

**Impact:** Medium. This breaks an established editing expectation and makes experimenting with large pasted content less safe.

---

- 4. Timeout/error message is misleading during heavy document operations

When I asked SuperDocs to perform continuous modifications to documents, I sometimes received a message similar to:

> "I can't do that in 120s or 120ms. Try sending again."

This makes it feel as if the operation itself cannot be performed.

However, after refreshing the page, the message sometimes changes to a different message indicating that the operation is related to a **heavy/long-running operation**.

The bigger problem is that repeatedly sending the same request **without refreshing does not appear to resolve the issue**. The user has no clear indication that they should wait, refresh, or handle the operation differently.

**Expected:** The UI should clearly distinguish between:

* a genuine failure,
* a timeout,
* a long-running/heavy operation,
* and an operation that is still processing.

If the operation is still valid but takes longer, I would rather see something like:

> **This is a heavy operation and may take several minutes. Your request is still being processed. Please don't resend it.**

If the operation actually failed:

> **This operation timed out. Refresh the page before retrying.**

**Impact:** High. This is not just an error-message problem; it creates uncertainty about whether the user should wait, retry, refresh, or change the request. Repeated retries can also make the product feel unreliable when the underlying operation may simply be long-running.


## Question 2. If you were running this company, what one number would you watch every morning?

**Median time from signup to first successful document export.**

I would choose this over signup count, MAU, or raw operation volume because it measures how quickly a new user reaches the **core value of SuperDocs**—actually completing useful document work.

I would define the successful journey as:

**Signup → document created/uploaded → meaningful operation → successful result → export**

The goal is not to maximize the number of operations a user performs. Different document tasks naturally require different workflows. What matters is whether the user can **successfully complete the job they came to SuperDocs to do, and how quickly they get there.**

I would therefore track two things together:

* **Median time to first successful export** — how quickly users reach value.
* **% of new signups reaching a successful export** — how consistently users reach value.

Underneath this, I would monitor the funnel to understand *why* users are getting stuck:

**Signup → first document → first operation → successful operation → accepted result → export → return usage**

I would also watch failure signals such as failed operations, safety-denied requests, legitimate requests incorrectly refused, abandoned workflows, undo/revert behavior, and repeat exports.

This gives me a much clearer picture than vanity metrics. If signups are growing but fewer users reach export—or the time to reach export is increasing—we likely have an **activation or product-friction problem**. If users can reach a successful export quickly and then return to complete more document work, that is much stronger evidence that SuperDocs is delivering real value.



## Question 3. Five features you'd build next, in order; what to drop; what frictions/bugs to fix immediately

If I were running SuperDocs, I’d prioritize features based on **how directly they improve successful document completion, repeat usage, and customer value**.

- 1. Faster and more reliable first request

Reduce the initial warm-up time and eliminate avoidable first-request failures. The first successful interaction is critical to activation; a slow or failed first experience can lose a new user before they understand the product’s value.

- 2. Bulk/batch editing across documents

Allow users to apply the same operation across multiple documents. This is especially valuable for teams handling large volumes of similar documents, such as immigration, consulting, legal, and operations teams.

- 3. Fast diff/preview mode

Provide a lightweight view that clearly highlights what changed without requiring users to inspect a full document re-render. This would make reviewing AI-generated edits significantly faster and more trustworthy.

- 4. Better version comparison and rollback

Make it effortless to compare versions, understand what changed, and restore an earlier version. For document workflows, confidence and recoverability are essential—users should never feel that an AI operation could permanently damage their work.

- 5. Template and style-guide enforcement

Allow teams to define their own formatting, terminology, and document rules, then automatically check or enforce them. This turns SuperDocs from a tool that simply edits documents into one that helps teams **consistently produce documents to their standards**.

- What I’d drop

I would deprioritize **speculative roadmap features that do not yet demonstrate a clear connection to activation, successful exports, retention, or customer value**. I would only make that decision after validating the current product and usage data rather than dropping features based on assumptions.

**Immediate frictions to fix:** whatever surfaces in "What broke" above.

## Question 4. How would you make the entire GTM operation run itself (agents doing the work of 20-100 people)?


The outbound machine from Task 1 would become the first component of a broader GTM system. I would extend the same **research → enrich → personalize → human approval** pattern across outbound, content, and community, with one shared **Audience Research Layer** powering all three.

The goal is not to automate sending. It is to automate the repetitive research and preparation while keeping humans in control of anything customer-facing.

- 1. Shared Audience Research Layer

Everything starts here.

Agents continuously identify companies and people within the verticals defined by Task 3, then build an evidence-backed profile for each target:

**Company → relevant workflow → document problem → evidence → relevant persona → likely use case → confidence score**

Every personalization claim should have a source or observable signal behind it.

For example, instead of:

> “Your team probably processes hundreds of documents.”

the system should know **why it believes that**, such as a public job description, company service offering, published workflow, or another verifiable signal.

If evidence is weak, the system should **not manufacture personalization**. It should downgrade the account or use a more generic message.

This becomes the foundation for every GTM channel.

---

- 2. Sourcing & Prioritization Loop

Agents continuously:

**Discover → deduplicate → enrich → validate → score → prioritize → queue**

The system should prioritize accounts based on a combination of:

* ICP fit
* strength of the identified document workflow
* evidence quality
* likely document volume
* relevant trigger events
* potential business value
* confidence that SuperDocs can actually solve the problem

This prevents the system from optimizing for the number of companies found.

The objective is:

> **Find fewer, higher-confidence accounts that have a credible reason to care about SuperDocs.**

---

- 3. Outbound Loop

For high-confidence accounts, agents generate:

* target persona
* reason for contact
* relevant SuperDocs use case
* supporting evidence
* personalized message
* suggested CTA
* confidence level

Every draft enters a **human approval queue**.

**No automatic sending.**

The reviewer should be able to see the evidence behind every important personalization claim before approving it.

This is critical because a beautifully written email containing one false claim can damage trust.

---

- 4. Content Loop

The same research layer identifies recurring problems across accounts.

For example, if research repeatedly shows immigration firms struggling with repetitive document preparation and review, the content agent can turn that pattern into:

> **“How immigration firms can reduce RFE document turnaround without rebuilding their workflow.”**

But content should not be generated from assumptions.

The agent should distinguish between:

**Observed product/customer evidence → validated pattern → content hypothesis**

rather than:

**AI assumption → published claim**

Drafts are again placed behind a human publishing gate.

---

- 5. Community Loop

I would add community carefully.

The system can identify relevant discussions and questions across communities, then suggest:

* which discussions are genuinely relevant
* what the user's actual problem appears to be
* whether SuperDocs can legitimately help
* a useful response
* supporting documentation or examples

But I would **not automate community posting**.

Community participation is reputation-sensitive. The agent should assist with research and drafting; a human decides whether the response is genuinely useful and appropriate.

---

- 6. Measurement & Learning Loop

Every batch should produce measurable feedback:

**Research quality → enrichment accuracy → personalization quality → approval rate → reply rate → qualified conversation → opportunity → customer → activation → retention**

The system then learns which combinations actually produce results.

For example:

**Vertical + pain category + persona + trigger + message → conversion outcome**

If one pain category consistently produces qualified opportunities and another produces nothing, the system automatically changes prioritization.

This creates a genuine feedback loop instead of requiring someone to manually redefine the GTM strategy after every campaign.

---

- 7. The Most Important Quality Gate

The biggest constraint at scale will not be generating copy.

It will be **finding accurate, differentiated evidence about each target**.

Therefore, I would introduce an explicit **Evidence Score** for every account.

For example:

**High confidence**

* multiple independent signals
* recent information
* directly relevant workflow
* clear SuperDocs use case

**Medium confidence**

* relevant company characteristics
* some supporting evidence
* reasonable use-case hypothesis

**Low confidence**

* mostly inferred
* outdated information
* no clear document workflow

Only high-confidence accounts should receive highly personalized outbound.

Low-confidence accounts should either receive conservative messaging or remain in the research queue.

This prevents the classic failure mode of AI GTM systems:

> **high-volume personalization built on low-quality data.**

---

## Where Humans Always Stay

I would keep three hard gates:

- 1. Before sending

A human approves outbound communication.

- 2. Before publishing

A human approves external content/community responses.

- 3. Before making product claims

A human validates that the messaging accurately represents what SuperDocs currently supports.

For replies, humans should also remain responsible for **final classification and high-value sales decisions**, while agents can prepare the analysis and recommended next action.

---

- What the Complete System Looks Like

**Audience Research Layer** → **Discover Companies** → **Enrich + Verify Evidence** → **Identify Document Workflow** → **Score Opportunity** → **Generate Outbound / Content / Community Draft** → **Human Approval Gate** → **Publish / Send** → **Measure Outcomes** → **Learn What Converts** ↺ **Feed Learnings Back into Audience Research**

---

- The principle I'd use

**Automate research, preparation, prioritization, and learning.
Keep humans responsible for reputation, accuracy, and external communication.**

That is much more likely to work in the real world than trying to build a completely autonomous GTM bot.

And the key success metric should ultimately move beyond **activity** to:

> **How many high-fit accounts become successfully activated SuperDocs customers per unit of GTM effort?**

That connects the GTM system directly to the product outcome rather than rewarding the agents simply for producing more leads, drafts, or messages.


## Question 5. Fresh-eyes read of superdocs.app and docs.superdocs.app

My overall reaction: SuperDocs has a strong product story, but the public experience makes visitors work too hard to understand who it is for, why it is different, and whether they should trust it. The biggest opportunity is not adding more features—it is making the existing value much clearer and more credible.

1. Clarify the audience immediately

The hero, “Your AI can write. It’s time it could edit,” is memorable, but it doesn't immediately tell me whether SuperDocs is for someone editing documents, a team automating workflows, or a developer building a product.

I would put a simple audience fork above the fold:

Edit documents →
Build with SuperDocs →

Then route teams, developers, and AI-agent use cases into dedicated landing pages.

2. Stop making four audiences compete on one homepage

SuperDocs currently speaks to individual users, teams, developers, and AI agents. All are interesting, but equal emphasis weakens the primary positioning.

I would identify the segment with the strongest activation, retention, and revenue potential, make that the primary homepage story, and move the others to dedicated pages such as:

/for-teams · /for-developers · /for-agents

3. Move the live document demo to the top

The interactive “edit this real document” experience is the strongest proof on the site because visitors can experience the product rather than simply read claims.

I would make it part of the hero or immediately below it.

The visitor should be able to go:

Land → try a real document → see the result → understand the value → sign up.

I would also hide the “3 demo edits remaining” message until after the first interaction; showing scarcity before the user experiences value creates unnecessary friction.

4. Replace unsupported marketing numbers with proof

Claims such as 97% fewer tokens, 95%+ infrastructure savings, <1-hour integration, and zero maintenance are powerful—but without customer evidence or transparent benchmarks, they risk looking like marketing math.

I would either:

back each claim with a reproducible benchmark/customer result, or
reduce the section to the strongest defensible metrics.

Credibility is worth more than four impressive numbers.

5. Add social proof

This is one of the biggest missing growth assets.

I would add even a small amount of credible proof:

customer logos → named testimonials → real before/after examples → case studies

For a product asking companies to trust it with important document workflows, one credible customer story can be more persuasive than another feature section.

6. Make pricing easier to discover

Pricing currently requires additional navigation. I would surface a concise pricing comparison on the homepage so prospects can understand the commercial model without hunting for it.

7. Promote the AI-agent story

The ability for an AI agent to sign up and operate SuperDocs is genuinely differentiated.

But the current presentation makes the visitor understand the technical mechanism before understanding why it matters.

I would lead with the human-readable value:

Your AI can decide what should happen to a document. SuperDocs can actually execute the document operation.

Then show the technical implementation.

8. Turn the docs' strongest UX pattern into the marketing site

The documentation's persona → choose your path → start here structure is excellent.

I would bring that same self-selection pattern onto the homepage so visitors immediately know where to go instead of navigating through a broad product story.

9. Treat trust and naming as growth issues

The “Not to be confused with SuperDoc” notice is useful, but it highlights a genuine brand/SEO recall problem that copy alone won't solve.

Similarly, if enterprise buyers are important, the security section should lead with what SuperDocs already has, rather than placing limitations such as “SOC 2 on the roadmap” beside enterprise-oriented messaging.

What I would do first

If I joined SuperDocs tomorrow, my first priorities would be:

1. Choose and clearly expose the primary ICP.
2. Put the interactive document demo immediately above the fold.
3. Create dedicated journeys for teams, developers, and AI agents.
4. Replace marketing claims with verifiable customer proof.
5. Add social proof and clearer pricing.
6. Instrument the funnel from landing → first document → successful operation → export → repeat usage.

Bottom line

SuperDocs doesn't need a bigger story—it needs a sharper one.

The product appears more compelling when I experience it than when I read about it. So I would make the strategy:

Let me identify myself quickly → let me try the product immediately → show me a concrete outcome → prove that others trust it → give me the clearest path to become a customer.

If I could make one change, I'd make the interactive demo the center of the acquisition experience while giving the visitor an immediate “which SuperDocs are you here for?” choice.

That would make the site feel less like a comprehensive product catalogue and much more like a focused growth funnel.

## naming/branding thoughts
*SuperDocs* 