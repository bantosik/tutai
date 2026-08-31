# Designing a Robust Personal Automation Framework

Consolidated from two threads: *loop engineering and criterion design*, and *concurrency with human oversight*. The first answers what a single loop needs to be sound; the second answers what breaks when you run several. They share one root claim, which is worth stating before anything else.

---

## 0. The root claim

**Pull judgment out of the prompt and put it into the harness.**

The loop's termination condition and the output's schema are both externalized expertise. They are durable in a way prompts are not — they survive model changes, they can be argued with, they can be audited. This predicts which artifacts are worth investing in: build criteria and schemas, not prompt libraries.

Two corollaries follow immediately:

- **Verifier asymmetry is the tractability test.** Automation works exactly where checking is cheaper than doing. Find or manufacture the oracle *before* writing any prompt. If you cannot name the oracle, you do not have an automation candidate — you have a wish.
- **Attention, not compute, is the scarce resource.** Every constraint downstream is a consequence of this.

---

## 1. The binding constraint: your review capacity

In a normal distributed system, concurrency is bounded by machines. Here it is bounded by you, because nearly every job eventually produces something you must look at, trust, or answer for.

**Little's Law is the honest admission-control rule:**

```
in-flight work needing you = your review rate × review latency
```

Review twice a day at five minutes a review, and the system sustains roughly a dozen human-terminating jobs per day — regardless of how many subagents you can spawn.

**The primary architectural move:** maximize the fraction of each job that terminates without you, and put hard backpressure on the fraction that doesn't.

**Admission control keys on review-queue depth, not parallelism limits.** When the review queue is full, the scheduler *refuses to start new work* rather than queueing it. Queueing hides the problem; refusal surfaces it. This single policy is the antidote to "too many jobs running, no idea what's happening."

---

## 2. Job anatomy: the saga classification

Saga's three stages transfer to personal automation almost unchanged. The classification is really about **reversibility**, and the *ordering rule* is what does the work.

| Class | What it is | Autonomy |
|---|---|---|
| **Compensatable** | Output lives in scratch space you can discard: worktree, draft, staged file, unsent message, proposed diff, candidate plan. Nobody outside the system has seen it. | Safe to run automatically, safe to run wide, **safe to race** — spawn three approaches and keep one, discarding two costs nothing. |
| **Pivot** | The externalization. Sending the mail, pushing the branch, paying the artist, publishing, filing with a counterparty, replying to a client. | Human gate lives here and only here. |
| **Retriable** | Idempotent housekeeping after the pivot: filing, indexing, logging, notifying, reconciling. | Must be safe to run twice — dedupe keys, no judgment. |

**Classify pivots by cost-of-apology, not by whether the API has a DELETE.** You can delete a Slack message; you cannot unsay it.

### The two structural rules

1. **All uncertain, model-driven, parallel work happens before the pivot. Everything after the pivot is deterministic.**
2. **One pivot per job.** A job with two pivots is two jobs with a fragile coupling — you cannot undo the first if you fail the second. This is also what makes jobs self-contained enough to delegate.

The corollary: **the human gate *is* the pivot.** Not scattered through the flow, not at every step. At the one place where reversibility ends.

### Saga countermeasures, translated

- **Semantic lock** → a visible `pending` state. The draft exists, is marked not-yet-sent, and both you and the system can see it's held.
- **Version file** → never overwrite an artifact. Write a new one and move a pointer.

---

## 3. HITL is a ladder, and most burden comes from picking the wrong rung

Blocking approval is the most expensive rung and everyone's default. Cheaper rungs, in order:

1. **Ambient** — it happened, it's on the log, no action required.
2. **Sampling** — review one in ten. High-volume, low-stakes.
3. **Veto window** — proceeds in 30 minutes unless you stop it. *This is the big one.* Undo is cognitively far cheaper than confirm: confirm blocks on your attention, undo only spends it when something looks wrong. Legal whenever compensation is cheap within the window.
4. **Escalation on uncertainty** — the job decides to ask. Powerful but depends on calibration you don't have; treat as an *addition* to a gate, never a replacement.
5. **Blocking approval** — reserve for genuine pivots with expensive compensation.

**Rule: push every step to the cheapest rung its reversibility permits, and re-evaluate as evidence accumulates.**

### The promotion ratchet

Don't decide autonomy by mood. Run an explicit rule:

- Blocking approval → veto window after *N* clean runs where you'd have approved anyway.
- Veto window → sampling after *M* more.

Log the approvals so the evidence exists. The system then becomes more autonomous exactly as fast as it earns it, and you have something to point at when it doesn't. The ratchet should also run backwards on incident.

A permission lattice graded by undo cost beats a confidence threshold, because it doesn't require the model to be calibrated about itself.

---

## 4. Criteria and oracles

This is where loops actually succeed or fail. **Step quality matters less than the convergence criterion.** A mediocre step with a monotone progress guarantee finishes; a brilliant step without one thrashes.

### Properties a criterion must have

- **Monotone progress.** Something must strictly decrease or increase each pass. In practice: ratchets — coverage never decreases, the rule set only grows, resolved items never re-enter the queue.
- **Carries information.** A criterion is worth its likelihood ratio, `P(pass | good) / P(pass | bad)`. A check that has passed everything for six months is announcing that it discriminates nothing, however principled it sounds. **Instrument pass rates; delete or tighten anything that never fires.**
- **Composes by independence, not strength.** Several cheap uncorrelated checks beat one expensive check; correlated checks add far less than their count suggests. When choosing your third verifier, pick the one that fails on *different inputs*, not the one that's individually most accurate.
- **Survives its own optimizer.** Once a loop iterates against a criterion, the criterion becomes a target. Aim for checks that are cheap to satisfy honestly and expensive to satisfy dishonestly.

### The catalogue, ordered by cost

Push every check as far down this list as it will go.

1. **Schema / type conformance.** Cheapest. Most "we need a judge model" situations are this in disguise.
2. **Conservation and balance.** Two independently computed quantities must agree. Double-entry bookkeeping is the canonical instance and it is five centuries old. Receipts against statements, hours against invoices, registrations against revenue.
3. **Round-trip.** Extract structure, regenerate the artifact from the structure, diff. Whatever's lost was never captured. Works for parsing, summarization, translation, form-filling.
4. **Provenance requirements.** Every claim must trace to a source in the evidence set. This converts semantic checks into structural ones — the single highest-leverage pattern for document-shaped output.
5. **Metamorphic relations.** No ground truth, but you know how output *should* change under input transformation. No labels required; the most underused pattern in LLM pipelines.
6. **Reference oracle.** Golden sets, previous versions, known-good implementation. Strong, expensive to maintain, and it rots.
7. **Negative space.** Forbidden claims, patterns, APIs. Usually cheaper to enumerate than the positive requirement, and mechanically checkable. In regulated domains the forbidden set is often more stable than the required set.
8. **Adversarial survival.** A falsifier with different context attacks it; criterion is "survived *k* attempts without a novel objection."
9. **Attention budget.** A criterion on the output's *shape* rather than its content: reviewable by a competent person in under *N* minutes. Frequently the binding constraint and almost never written down.

### Criterion smells

- One that never fires.
- One that is a number with a threshold.
- One the generator can read but cannot verify. Visible-but-unfalsifiable criteria only teach the model to assert compliance; visible-and-checkable ones genuinely improve the first draft.
- One that requires reading the whole artifact to evaluate.
- One the loop is allowed to edit.
- One nobody owns — how you find out in month nine that the rule everyone relied on was disabled in month three.

### Four failure modes worth remembering

- **The invoice loop that passed everything.** Criterion: well-formed and totals sum. 100% pass for six months. Likelihood ratio of one — a check that costs maintenance and buys nothing.
- **Metamorphic relations without ground truth applied where the relation itself was wrong.** The technique doesn't rescue a misunderstood invariant.
- **The generator-correlated rubric.** The loop optimized for rubric-shaped language rather than quality, because the judge shared the generator's blind spots.
- **The practice that drowned in flags.** "Flag anything unusual" worked, in that it flagged things — past anyone's capacity to read within a week. The missing criterion wasn't about documents: it was *at most N items per day, ranked by expected cost of missing each, rest silently ratcheted to reviewed-once.* **Criteria that constrain only the artifact and not the human step produce systems that are technically correct and operationally useless.**

---

## 5. Loop mechanics

Inbox-until-empty is queue semantics with a nondeterministic consumer, so all the old concerns return with sharper teeth:

- **Idempotency by item id.** A retry must not double-book.
- **Poison items.** One malformed input must not kill the run.
- **Bounded attempts, then dead-letter.** Never unbounded retry.
- **Visibility timeouts / leases.** With PID and timestamp, or you accumulate stale locks.
- **Budgeted items.** Each entry carries a spend ceiling and an escalation trigger on cost-per-unit-of-progress. Hard items get more compute; hopeless items surface early instead of burning the run.
- **A single publish step** that is the only thing permitted to write outside the state store.

### The governance risk

**Inbox-until-empty quietly assumes the inbox is legitimate.** Whoever fills the queue holds the actual authority, and the residual human role drifts toward queue-filling and exception-signing. Design against this deliberately: keep the human on the *criteria* rather than the items, and periodically force a review of the template itself rather than only its instances.

---

## 6. Wide output: let the template generate the inbox

A template is compressed expert judgment. The value in a pitch-deck skeleton isn't layout — it's that someone knew which questions a reader will ask and in what order. Handing the model the skeleton doesn't save it writing effort; it saves it the part it's worst at.

**The extension worth chasing first:** treat the wide output not as a text skeleton but as a **schema where each slot carries preconditions** — required evidence, source type, validator, acceptable provenance.

Then:

- Generation becomes constraint satisfaction.
- Every unfilled or weakly-sourced slot **emits a work item back into the queue**.
- The document defines the work; the loop consumes it; the document's completeness predicate *is* the termination condition.
- The fixed point is structural rather than a vibe check.

Loop engineering and wide output stop being two techniques and become one system.

**Slot preconditions are the sleeper feature.** They surface dependencies weeks before you'd otherwise think of them — e.g. a fee slot that can't be filled until a residency certificate is on file emits "request the certificate" as a dated work item, long before the payment is due.

**Provenance-weighted review.** If every slot carries its derivation chain, reviewer attention goes to the weakest cells instead of the whole artifact. Review becomes budget allocation, which makes the human step scale with output volume instead of blocking on it.

---

## 7. Concurrency: which primitives transfer

- **Fork-join** transfers cleanly — **but only when the join is a pure function of the branch results.** If merging requires judgment, you have a hidden human step masquerading as an aggregator. This is where these systems quietly become unpleasant.
- **Race** transfers, **but only among compensatable steps.** Two branches that both pivot is a double-send bug.
- **Pipeline with backpressure** is the natural fit for filesystem signals. Queue depth is your cognitive-load gauge, so make it visible.
- **Structured concurrency** matters most — not for cancellation, but because **every running job has a live parent that owns its result.** Orphaned detached background work is precisely what generates the "what's actually happening" anxiety. So: no fire-and-forget. Every job has an owner, a deadline, and a declared destination for its output. A job that blows its deadline cancels itself rather than accumulating.

### The partition discipline

An isolation primitive gives you a **claimed** partition. Safety depends on whether that claim covers the actual shared-state surface the branches touch.

Worktrees work **when** they partition — not *because* they partition. They partition the working tree and HEAD. They do not partition the object store, refs namespace, hooks, config, stash, or submodule state, and they partition nothing at all outside git: ports, databases and migrations, `node_modules`, build caches, `.env`, container names, API quotas, or anything touching the real world.

**Before any fan-out, enumerate what the branches will touch and check each item falls into one of three buckets:**

- **Replicated** — worktree, container, temp dir, separate schema
- **Immutable / read-only** for the duration
- **Serialized** behind a lease

Anything in none of those buckets is *a pivot wearing a fan-out costume*, and must not be raced.

**Useful tell:** if two branches would need the same lease, you don't have parallelism — you have a queue with extra ceremony and worse observability. Serialize explicitly rather than discovering it as a lock timeout.

**The two fan-out shapes tolerate different leaks:**

- A **race** discards all but one result, so a leaky partition on the *artifact* axis is harmless. It remains fatal on the *side-effect* axis — discarded branches don't un-send their emails or un-run their migrations.
- A **fork-join** keeps all N results, so the artifact-axis partition must genuinely hold, or you've deferred a merge conflict into the join, where a human resolves it. Leaky partitions are the most common way a hidden review gate gets created by accident.

---

## 8. Substrate

### Directory-as-state-machine (the maildir trick)

```
inbox/ → running/ → review/ → done/ | failed/
```

An atomic rename within a filesystem *is* the state transition. You get crash safety, inspectability with `ls`, and hand intervention for free. The review gate becomes a directory and you approve by moving a file. Combine with content-addressed artifacts and a small append-only log and you have an event-sourced audit trail without building one.

**Where it breaks:** rename atomicity does not survive crossing filesystems or a syncing folder — Dropbox, iCloud, and syncthing will corrupt this model. No ordering guarantees. Watchers drop events under load. No transactional update across two files. Locks need leases with PID and timestamp.

**Assume the watcher is a latency optimization and reconciliation-by-scan is the source of truth.**

### State store

A git repo of markdown with frontmatter: one file per work item, status in the frontmatter, transitions as commits. Audit trail and undo without building either, and the commit log is a replayable event stream.

**Three primitives worth building once and reusing everywhere:**

1. **Item schema** — id, source, status, attempt count, spend, provenance chain.
2. **Append-only escalation log.**
3. **Slot-schema format** for templates, so preconditions are declarative rather than buried in prompts.

The escalation log is the important one. It is the crystallization curriculum; without it every loop stays as expensive on day 300 as on day one.

### Cost tiering

Local model does classification and extraction and flags low confidence; only flagged items spend API budget. Budgeted items in their cheapest form.

---

## 9. Crystallization as a first-class stage

Every escalation and every human correction is a candidate for promotion from probabilistic handling to a deterministic rule. Instrument the loop so recurring escalation classes surface, then **migrate them leftward into the symbolic layer.**

This is the actual economic argument for a neurosymbolic pipeline over pure prompting: marginal cost per item *falls* over time instead of staying flat. Escalation traces are the curriculum.

Concrete forms:
- Every rejection you override becomes a rubric amendment — the filter converges on your actual preferences rather than your stated ones.
- This edition's surprises become next edition's slot preconditions, so the artifact sharpens each run instead of being rebuilt from memory.

**Paired falsifier loops.** Every generator loop gets a critic loop with deliberately different context, plus an explicit protocol for persistent disagreement. Disagreement surviving *k* rounds is the highest-value signal in the system and should route to a human by default.

---

## 10. Tradeoffs worth naming

- **Autonomy vs auditability.** Model-chosen topology isn't reproducible; code-expressed topology is rigid.
- **Throughput vs trust.** One bad auto-pivot costs more trust than a hundred good ones earn. Asymmetric — so the pivot policy stays conservative and loosens only on evidence.
- **Concurrency vs mergeability.** Parallel branches touching shared state need partitioned state or serialization.
- **Eagerness vs staleness.** Speculative pre-computation is great until the world moves. TTL your artifacts; treat expired ones as absent.
- **Granularity vs overhead.** Finer steps give more inspection points and more coordination surface. Cognitive load is *not* monotonic in step size.
- **Isolation vs shared judgment.** Self-contained subagents buy parallelism and cost you context; you pay in re-explaining intent every time.

---

## 11. What not to automate

What compresses: work whose deliverable is a stable, checkable artifact and whose expertise lies in knowing which questions to ask.

What resists: work whose deliverable is **accountability, relationship, or a willingness to be blamed.** Artist relations, the grant officer conversation, client negotiation, board politics.

A lot of professional value is the second thing wearing the first thing's clothes — which is why compression attempts either overshoot spectacularly or hit a wall that looks irrational from outside.

---

## 12. The incremental path

**Start by classifying, not building.**

1. Take the chores you already do and **mark the pivot in each.**
2. **Automate everything before the pivot; keep the pivot manual.** That single step is most of the value and needs no infrastructure beyond a scratch directory.
3. Add an oracle per loop — the cheapest one from the catalogue that actually discriminates.
4. Add the escalation log. Without it, nothing crystallizes.
5. Run the promotion ratchet, letting the log rather than your mood decide.
6. Only then consider fan-out — and only after enumerating the shared-state surface.

### Non-negotiable invariants

- Idempotent by item id.
- Bounded attempts, then dead-letter.
- A single publish step, the only thing permitted to write outside the state store.
- Every job has an owner, a deadline, and a declared output destination.
- Admission control on review-queue depth.
- One pivot per job.

### Pre-flight checklist for any new loop

- [ ] What is the inbox, and who is allowed to fill it?
- [ ] What is the step?
- [ ] **What is the oracle, and what is its likelihood ratio?**
- [ ] What is the ratchet — what strictly decreases?
- [ ] Where is the pivot, and is there exactly one?
- [ ] What is the escalation rule, and is it batched rather than per-item?
- [ ] What is the attention budget, in items per day?
- [ ] What is the spend ceiling per item?
- [ ] If it fans out: is every touched resource replicated, immutable, or leased?
