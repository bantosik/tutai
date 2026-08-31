# Architecture Review: background processing, agent fan-out, and human review capacity

You are doing an architectural review of this codebase. Run it from the repository root. Read the code before forming opinions.

## Rules of engagement

1. **Discovery before design.** Complete Phase 1 and stop. Do not propose an architecture, write code, or recommend tools until I have responded to your Phase 1 report.
2. **Cite everything.** Every claim about how the system works must reference `path/to/file.py:line`. If you cannot cite it, mark it as an inference.
3. **Separate observation from inference.** Use two explicit labels: `[FOUND]` for what the code does, `[INFERRED]` for what you believe follows. Never blend them in the same sentence.
4. **Name your unknowns.** When you cannot determine something from the code, list it as an open question rather than assuming a plausible answer. Assumed detail is worse than an acknowledged gap.
5. **Disagree with me.** Several premises below are mine, not established facts. If the code suggests a different framing, say so directly.

## What I'm trying to achieve

Four goals, in rough priority order:

1. **Make background processing visible.** Right now work happens asynchronously and I have limited insight into what is queued, running, stalled, or failed.
2. **Run many background agents concurrently** without them contending destructively for local inference capacity or corrupting shared state.
3. **Optimize the work** — reduce the wall-clock and attention cost of getting from raw capture to something useful in my Zettelkasten.
4. **Not drown in it.** More automation means more output demanding my review. I want the system to stay within my actual review capacity rather than silently accumulating a backlog I abandon.

Goal 4 constrains goals 1–3. A design that maximizes throughput and produces more than I can review is a failure, not a success.

## Context you should verify rather than trust

I am giving you my own understanding of my system. Treat it as a hypothesis to check against the code, not as specification. Where I am wrong, correct me.

- There is a **skill** mechanism. One available action is placing an item into an **inbox**. I trigger skills manually today; I do not know whether they can be triggered by external events.
- The **inbox** has proven valuable as a low-friction capture and deferral surface — I can offload something mid-task via a hardware button and review it later without losing focus.
- A **voice memo ingestion pipeline** exists or is being built: iPhone recordings, offline transcription, further downstream processing. Jobs run asynchronously via macOS **launch agents**.
- Files landing in a directory is a plausible **event source** I have not yet wired up.
- My **Zettelkasten** is an Obsidian vault that is also a Claude Code enabled directory, so agents can operate on it directly.
- I want to add **research gathering / Zettelkasten preparation** as a downstream capability.
- Local inference runs on a single machine: M4, 48GB unified memory, MLX-served models, embeddings, a vector store.

## Phase 1 — Inventory

Produce a factual map of the current system. Structure it as follows.

### 1.1 Execution surfaces

Enumerate every way work currently gets started: launch agents (list the plists and their trigger types), CLI entry points, HTTP endpoints, skill invocations, manual scripts, cron. For each: what starts it, what it does, whether it can run concurrently with itself.

### 1.2 Unit of work and state

- Is there a persistent record of an individual item moving through the system? Where does it live (SQLite, files, directory-as-state, nothing)?
- What identifies an item? Is identity content-derived or path-derived?
- What states can an item be in, and where are transitions written?
- If state is implicit in filesystem layout, say so plainly — that is a finding, not a defect by itself.

### 1.3 The skill mechanism

- How is a skill defined, discovered, and invoked?
- Is invocation interactive-only, or is there a non-interactive path?
- What actions can a skill take? Where is the inbox-placement action implemented?
- What is the boundary between a skill and the code it calls?

### 1.4 The inbox

- What is its data model and storage?
- What operations exist on an item (create, read, act, dismiss, edit)?
- Is there any notion of item type, stage, source, or status beyond presence?
- What surfaces render it, and what actions do they expose?

### 1.5 Inference capacity

- How is the local model server called? One shared endpoint or per-process loading?
- Is there any queueing, admission control, concurrency limit, or timeout?
- Which operations are expensive (model load, transcription, embedding, long-context generation)?
- What happens today if two jobs request inference simultaneously?

### 1.6 Zettelkasten write path

- How does anything currently write into the vault?
- Is the vault under version control? Is it synced (iCloud, Syncthing, git)?
- What is the undo story for an unwanted write?

### 1.7 Observability

- What logging exists, where does it go, and would it let me answer "what is running right now" and "what failed last night"?
- Is there any run history, or only current state?

### 1.8 Failure handling

- Retries, dead letter, partial-failure recovery, crash recovery.
- What happens to an in-flight item if the machine sleeps or the process dies?

**End Phase 1 with:**
- A one-paragraph plain-language description of the system as it actually is.
- The five most significant gaps between the current system and the four goals above.
- Every open question you could not resolve from the code.

Then stop and wait.

## Phase 2 — Design review (only after I respond)

When I confirm Phase 1, evaluate the following design questions. For each: state the options, the tradeoff, your recommendation, and what in my codebase makes that recommendation fit. Be concrete about what would need to change.

### Q1 — Event ingress
Files landing in a directory as a trigger. Consider launchd `WatchPaths` versus an in-process watcher versus polling. Address: partial-write and debounce, iCloud dataless placeholder files, duplicate events, missed events while the agent was not running, and how backfill of already-present files works. Recommend one and say why.

### Q2 — Item identity and replay
The downstream steps are LLM-based, so I will iterate on prompts and want to reprocess history without redoing expensive stable work like transcription. Evaluate keying stage outputs on `(content_hash, stage, prompt_version, model_id)`. Does the current state model support this, and what is the smallest change that would? If you think this is premature, say so.

### Q3 — Concurrency and the inference bottleneck
I want many background agents, but I have one machine and one model server. Address: an admission-control queue in front of inference, concurrency limits per class of work, what should be serialized versus parallel, memory headroom on 48GB with models resident, and what the failure mode looks like when the queue saturates. Include how to keep an interactive foreground request responsive while background work is running.

### Q4 — Agent isolation
For background agents writing to the Zettelkasten and to code: what isolation is warranted? Consider git worktrees, branch-per-agent with review-before-merge, a staging directory, or direct writes with git as undo. Weigh this against my stated preference for low friction — the answer that requires me to merge twelve branches a day is wrong.

### Q5 — The inbox's role
This is my most uncertain point and I want you to push back on it.

I have wondered whether the inbox should become a general review gate — items awaiting my approval before proceeding to the next stage — rather than only a capture destination. Evaluate honestly:
- Does the existing inbox model extend to this cleanly, or would it be overloading a component that works because it is simple?
- Should human review be a state in a pipeline, or should it stay a separate surface that a pipeline can write into?
- Which stages actually warrant a gate? Propose a rule. My current thinking is **reversibility rather than confidence** — gate an action when undoing it is expensive, auto-run it with an undo affordance when it is cheap — but I have not tested this against the real stages.
- Specifically: does a note landing in a git-backed, Claude-Code-enabled vault need an approval gate at all, given that git is already an undo mechanism?

### Q6 — Not drowning
Design the backpressure. Address:
- How the system measures my actual review throughput rather than assuming it.
- What happens when reviewable items exceed that rate — does generation of new proposals stop, degrade, or continue?
- Whether stages should be able to graduate from gated to automatic based on observed accept-without-edit rate, and what that would require instrumenting.
- Aging: what happens to an item I have not looked at in two weeks.
- What the system should do to make the review session small and finishable rather than an open-ended backlog.

### Q7 — Visibility
Specify the smallest thing that would let me answer, in under five seconds: what is running, what is queued, what failed, what needs me. Recommend a concrete surface (extend an existing page, a CLI command, a status file, a menu bar item) and justify why that one fits what already exists here rather than what would be nicest in the abstract. If Q8 concludes the inbox/registers surface should also serve as the visibility surface, say so and reconcile the two answers — don't let them silently propose two different UIs.

### Q8 — Inbox UI rework

Switch hats for this question. Answer as a UX designer, not an architect. The audience is a single power user (me), not a general consumer product — do not default to onboarding flows, empty-state illustrations, or hand-holding. Optimize for someone who will use this dozens of times a day and wants speed, density, and keyboard control over friendliness.

The inbox as it exists was built for one action: capture something now, look at it later. It's about to be asked to carry more — different item types, possibly different stages of a pipeline, possibly items proposed by agents rather than by me. The current UI may not survive that without a rework. Evaluate whether it needs one, and if so what shape.

Concretely:

- Find the **registers page** concept in this codebase and understand what it currently does and for whom. I believe there may be a natural combination between the inbox and the registers page — evaluate whether that's actually true or whether it's forcing two things together that want to stay separate. Don't assume the combination is correct just because I suggested it.
- What does the inbox look like today (layout, information density, actions per item, how it handles more than a handful of items)? Would it hold up at 50 items across several types? At 200?
- Power-user UI patterns worth considering on their merits, not by default: command-palette-style action dispatch, single-key triage (think email client or Superhuman — archive/snooze/act without touching a mouse), keyboard-driven bulk actions, a queue view versus a list view, split-pane preview, inline diff for proposed edits before accept.
- Think out of the box. I'm explicitly not asking for a conventional "inbox with filters" — if there's a fundamentally different interaction model that fits a power user reviewing machine-generated proposals faster than a list ever could, propose it. Consider: is a linear inbox even the right metaphor once items have type and stage, or does something like a kanban-by-stage, a diff-review queue, or a triage-then-batch-confirm pattern serve better?
- How should the UI communicate provenance — this item came from a skill, this one from an agent, this one from me — without adding visual noise?
- Tie this back to Q6 (not drowning): what UI behavior actively discourages backlog accumulation, as opposed to just displaying the backlog? Consider session framing (a bounded "clear the queue" mode), visual pressure as items age, or forced triage before new items are shown.

Give a point of view. State the interaction model you'd actually build, not a menu of options with no pick.

## Phase 3 — Sequenced plan

After I respond to Phase 2, produce an ordered plan. Constraints:

- Each step independently valuable and shippable in one sitting. No step whose payoff depends on a later step.
- Explicitly identify the one-way doors — decisions that are expensive to reverse — and pull them earlier so they are made deliberately.
- Explicitly identify what to defer, and name the signal that would tell me it is time.
- Prefer extending what exists over introducing a framework. If you recommend a new dependency, justify it against the option of a few hundred lines of my own code, and state what it would cost to remove later.
- Nothing in the plan should require me to keep an additional daemon healthy unless you argue specifically for it.

## Output discipline

- Prose over bullet soup where reasoning matters; lists for enumerations.
- No summary of what I asked for. Start with findings.
- If a section has nothing to report, write one line saying so and move on.
- Flag anything you would want to challenge about my framing before it shapes the design.
