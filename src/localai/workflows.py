"""`localai-workflow` — route inbox items, and run a vault's own workflows.

Two commands, because they are two different jobs:

    localai-workflow triage          route library memos to a vault
    localai-workflow class-note      run the tango vault's class-note

**Triage** runs the two-stage classifier measured in docs/routing-eval.md
and records its answer on the item. `none` is a real answer and is stored
as one: a memo with no home is the registry reporting a gap, and storing
it as an absent field would make that indistinguishable from "not yet
looked at". Items already carrying a `vault` are skipped, so a pass is
cheap and repeatable.

**A workflow** is a skill living in the vault it acts on
(`<vault>/.localai/skills/<name>/SKILL.md`, `dispatch.workflow: true`).
LocalAI supplies the queue, the grouping, the LLM call, and the git
discipline; the vault supplies what to write and where. That split is what
keeps a vault self-contained: clone it and its operations come with it.

Grouping is the part the corpus forced. Recording after a tango class
produces a burst — five memos inside ten minutes on 2023-10-13, each a
separate point from one lesson. One note per memo is the wrong unit, and
one *proposal* per memo would be five approvals for one evening.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import sys
import time
import uuid
from typing import Any

import httpx

from localai.config import AppConfig, VaultConfig, load_config
from localai.inbox import InboxStore
from localai.llm_remote import NO_THINKING, resolve_llm_backend
from localai.naming import slugify, title_of
from localai import outbox as outbox_module
from localai import skills as skills_module
from localai.skills import Skill, SkillRegistry, vault_skill_dirs
from localai.vault import VaultWriteError, write_note

# Two memos from the same class are minutes apart; two classes are days.
# Ninety minutes is comfortably inside that gap in both directions.
GROUP_GAP_MINUTES = 90

# Enough of a memo for the classifier to decide. Matches bench_route.py so
# what shipped is what was measured.
CLASSIFY_CHARS = 1500

KEEP_LABELS = ["keep", "noise"]

STAGE_A_SYSTEM = """You classify voice memo transcripts.

Answer "keep" if the transcript contains an idea, an observation, a plan,
a set of notes, or anything the speaker would want to find again.

Answer "noise" if it is none of those: speech recognition artefacts on
silence, repeated meaningless syllables, a truncated fragment with no
content, a test recording, or a recording of an event or conversation
rather than a thought.

Answer with one word."""

STAGE_B_SYSTEM = """You route a voice memo to the notes vault where it belongs.

Vaults:
{vaults}

Answer with the vault name if the memo's subject clearly belongs to that
vault's stated interests. Answer "none" if no vault covers it. "none" is
the correct answer far more often than not — do not stretch a memo to fit
a vault it only loosely resembles."""


def log(level: str, event: str, **extra: Any) -> None:
    """One JSON object per line on stderr, stdout kept empty — the shape
    vmpipeline.sh's stage tagger expects, so this can become a stage."""
    line = {"ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "level": level, "event": event, **extra}
    sys.stderr.write(json.dumps(line, ensure_ascii=False) + "\n")
    sys.stderr.flush()


def quiet_reporter(level: str, msg: str) -> None:
    """The skill registry's lines, for an unattended pass.

    Its inventory is dropped and its warnings are kept. Both passes run
    on a fifteen-minute timer and a quiet one must stay quiet — the same
    contract `localai-ingest` holds, and the property the whole log
    depends on: a clean pass writes nothing, so anything in there is
    worth reading.
    """
    if level != "info":
        log(level, "skills", detail=msg)


def unreachable(ep: Any, exc: Exception, *, done: int) -> None:
    """Report a classifier backend that did not answer, and stop the pass.

    Logged loudly, but the process still exits 0. The distinction is the
    point: as a vmpipeline stage, a non-zero exit sets the whole pass's
    exit code, and /status reads that as *the voice-memo pipeline is
    broken*. An inference server that is asleep does not break the
    pipeline — memos were still fetched, transcribed and ingested; only
    their annotation is missing, and the next fire adds it. The error
    line carries that fact to /status's problem list, which is the
    surface that describes it correctly.

    Whatever was classified before the failure is already recorded: both
    passes write per item, so a broken pass loses no work and the
    remainder simply re-selects.
    """
    log("error", "backend_unreachable", url=getattr(ep, "url", None),
        detail=f"{type(exc).__name__}: {exc}", completed=done)


# ── classification ───────────────────────────────────────────────────────

def describable_vaults(config: AppConfig) -> dict[str, str]:
    """Vaults that can actually be routed into. An undescribed vault is
    skipped rather than offered as a bare label: a model given
    undescribed options stops classifying and picks one, silently
    (docs/routing-eval.md)."""
    out = {}
    for vault in config.vaults:
        desc = vault.describe() if vault.exists() else ""
        if desc:
            out[vault.name] = desc
    return out


def _choice(client: httpx.Client, ep: Any, model: str, system: str,
            user: str, options: list[str]) -> str:
    headers = {"Content-Type": "application/json"}
    if ep.api_key:
        headers["Authorization"] = f"Bearer {ep.api_key}"
    r = client.post(
        f"{ep.url.rstrip('/')}/v1/chat/completions",
        headers=headers,
        json={"model": model,
              "messages": [{"role": "system", "content": system},
                           {"role": "user", "content": user}],
              "max_tokens": 16, "temperature": 0.0,
              "structured_outputs": {"choice": options},
              "chat_template_kwargs": NO_THINKING},
    )
    r.raise_for_status()
    raw = r.json()["choices"][0]["message"]["content"]
    for token in ("<end_of_turn>", "<|im_end|>", "<eos>", "</s>"):
        raw = raw.replace(token, "")
    return raw.strip()


def triage(config: AppConfig, store: InboxStore, limit: int) -> int:
    """Route un-triaged library memos. Returns the number classified."""
    vaults = describable_vaults(config)
    if not vaults:
        log("error", "no_vaults", detail="no configured vault has a description")
        return 0
    system_b = STAGE_B_SYSTEM.format(
        vaults="\n".join(f"- {n}: {d}" for n, d in vaults.items()))
    options_b = [*vaults, "none"]

    pending = [i for i in store.items()
               if i.get("source") == "memo" and not i.get("vault")]
    if len(pending) > limit:
        log("info", "backlog_capped", deferred=len(pending) - limit)
        pending = pending[:limit]
    if not pending:
        return 0

    model = config.models.llm_intent_fast_model
    ep = resolve_llm_backend(config.models)
    done = 0
    with httpx.Client(timeout=120.0) as client:
        for item in pending:
            text = (item.get("response") or "")[:CLASSIFY_CHARS]
            try:
                gate = _choice(client, ep, model, STAGE_A_SYSTEM, text, KEEP_LABELS)
                # A memo the gate drops is still routed to "none" and kept.
                # It stays in the library, searchable, for ever; `noise`
                # means "do not propose this", never "delete this".
                vault = "none"
                if gate == "keep":
                    vault = _choice(client, ep, model, system_b, text, options_b)
            except httpx.HTTPError as exc:
                unreachable(ep, exc, done=done)
                break
            store.update(item["id"], gate=gate, vault=vault)
            done += 1
    return done


# ── grouping ─────────────────────────────────────────────────────────────

# Voice Memos names a recording `YYYYMMDD HHMMSS-XXXXXXXX.m4a`, and that
# name is the only reliable record of when it was made.
_NAME_TS = re.compile(r"(\d{4})(\d{2})(\d{2})[ _-](\d{2})(\d{2})(\d{2})")


def _when(item: dict[str, Any]) -> str:
    """When the memo was *recorded*.

    Not `ts` — a backfill stamps every item with the same minute. And not
    `source_mtime` either, which is the trap: the drop-folder mtime is
    when iCloud materialised the file, so nineteen recordings spanning two
    years all carry the day they happened to sync. vmtranscribe documents
    this and sorts by filename for exactly this reason.

    The filename is the source of truth; mtime is the fallback for
    anything not named that way.
    """
    meta = item.get("meta") or {}
    m = _NAME_TS.search(str(meta.get("source") or ""))
    if m:
        y, mo, d, h, mi, sec = m.groups()
        return f"{y}-{mo}-{d}T{h}:{mi}:{sec}"
    return str(meta.get("source_mtime") or item.get("ts") or "")


def group_by_session(items: list[dict[str, Any]],
                     gap_minutes: int = GROUP_GAP_MINUTES) -> list[list[dict[str, Any]]]:
    """Split items into sessions: runs of memos recorded close together.

    The unit is the class, not the recording. Sorted oldest-first inside a
    group so the note reads in the order things were said.
    """
    dated = []
    for item in items:
        try:
            when = datetime.datetime.fromisoformat(_when(item))
        except ValueError:
            continue  # undateable: cannot be placed in a session
        dated.append((when, item))
    dated.sort(key=lambda pair: pair[0])

    groups: list[list[dict[str, Any]]] = []
    gap = datetime.timedelta(minutes=gap_minutes)
    for when, item in dated:
        if groups and when - _last_when(groups[-1]) <= gap:
            groups[-1].append(item)
        else:
            groups.append([item])
    return groups


def _last_when(group: list[dict[str, Any]]) -> datetime.datetime:
    return datetime.datetime.fromisoformat(_when(group[-1]))


def render_memos(group: list[dict[str, Any]]) -> str:
    parts = []
    for item in group:
        name = (item.get("meta") or {}).get("source") or item["id"]
        parts.append(f"### {name}\n\n{(item.get('response') or '').strip()}")
    return "\n\n".join(parts)


def prompt_version(body: str) -> str:
    """A version for a prompt, derived from the prompt.

    Not declared: a hand-maintained version number goes stale the first
    time someone edits a prompt and forgets to bump it, and a stale
    version is worse than none — it asserts that old output is current.
    Deriving it means "which items predate this prompt" is always
    answerable and always right.
    """
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:8]


def stage_is_current(item: dict[str, Any], stage: str, version: str) -> bool:
    """True when this stage has already run on this item at this prompt.

    A recorded failure counts as "has run": re-running a prompt that just
    refused this input, unchanged, would refuse it again. Change the
    prompt and the version changes, and it becomes eligible on its own.
    """
    rec = (item.get("stages") or {}).get(stage)
    return bool(rec) and rec.get("prompt_version") == version


def render_vaults(config: AppConfig) -> str:
    """The vault registry as a workflow sees it — used by a proposer to
    say what is *missing*, so it has to know what already exists."""
    described = describable_vaults(config)
    if not described:
        return "(none configured)"
    return "\n".join(f"- {n}: {d}" for n, d in described.items())


def render_prompt(body: str, *, date: str, memos: str, vaults: str = "",
                  when: str = "", ident: str = "",
                  extra: dict[str, str] | None = None) -> str:
    """Substitute every placeholder a workflow body may use.

    `{date}` was missing once and the model, left to infer a format from
    the transcript, produced `13.10.2023` for twelve notes and
    `2024-01-24` for two. An unknown placeholder is left visible rather
    than expanded to empty: a prompt that still says `{teacher}` is
    debuggable, one that silently says nothing is not.

    `{when}` is the full recording timestamp and `{id}` its digits. A
    vault whose notes are stamped `created: 2025-12-11T17:51:43` needs
    the first; one whose filenames start `20251211175143` needs the
    second. Both supplied rather than inferred, for the same reason.

    `extra` carries a voice skill's own input slots when one is run on an
    inbox item — see `item_slots`. Those are *known* placeholders that
    have no value here, which is a different thing from an unknown one,
    so they are emptied rather than left visible.
    """
    for key, value in (("date", date), ("when", when), ("id", ident),
                       ("memos", memos), ("vaults", vaults),
                       *sorted((extra or {}).items())):
        body = body.replace("{" + key + "}", value)
    return body


def item_slots(skill: Skill, group: list[dict[str, Any]]) -> dict[str, str]:
    """Fill a voice skill's input placeholders when it runs on an item.

    A built-in skill is written for a spoken command over a clipboard
    selection, and every one of its inputs — `{clipboard}`, `{selection}`,
    `{transcript}`, `{frontmost}` — is absent when the same operation is
    started from the inbox. Left alone they reach the model as the
    literal text `{clipboard}`, because an unknown placeholder is
    deliberately not expanded.

    Which slot the item belongs in is the skill's own business, and it
    genuinely differs: `key-points` reads its material from `{clipboard}`
    and treats `{transcript}` as the command that asked for it, while
    `name-concept` reads the description straight out of `{transcript}`.
    Guessing one mapping for both would put the memo in the wrong slot for
    one of them, so the skill says, under `dispatch.item_as`. Everything
    else it declares as an input is emptied.

    This is what lets one prompt serve two entry points. The alternative —
    a second copy of the prompt with `{memos}` in it — is two things to
    keep in step, and `key-points` is forty lines of tuned rules.
    """
    target = str(skill.dispatch.get("item_as") or "")
    if not target:
        return {}
    slots = {str(name): "" for name in (skill.dispatch.get("inputs") or [])}
    slots[target] = "\n\n".join(
        (i.get("response") or "").strip() for i in group).strip()
    return slots


# ── proposing ────────────────────────────────────────────────────────────

PROPOSE_SYSTEM = """You decide whether one operation applies to one item.

The operation:

  {name} — {description}

Answer "yes" if the operation applies to this item. Answer "no" if it
does not.

The transcript is automatic and often garbled — judge it on what it is
about, not on whether it is well transcribed."""


def proposable_workflows(registry: SkillRegistry, config: AppConfig) -> list[Skill]:
    """Workflows that are offered per item.

    A workflow with `propose: false` is about a *set* rather than an item
    — propose-vault reads the whole homeless corpus and asks what vaults
    are missing, which is not a question any single memo can be asked.
    Those are run directly; they are not offered.
    """
    out = list(registry.workflows())
    for vault in config.vaults:
        out += [s for s in registry.workflows(vault.name) if s.vault == vault.name]
    return [s for s in out if s.dispatch.get("propose", True)]


def proposable(items: list[dict[str, Any]], skill: Skill) -> list[dict[str, Any]]:
    """Items a workflow may be *offered* for.

    Structural only — lane, source, gate, and the loop guard. Deliberately
    not vault: which vault an item was routed to is a different classifier's
    answer to a different question, and letting it gate proposals would put
    the vault back at the top of the design, deciding what may even be
    considered. Whether a tango workflow applies is a question about the
    memo, answered from the workflow's own description.
    """
    select = skill.dispatch.get("select") or {}
    want_source = select.get("source", "memo")
    want_gate = select.get("gate", "keep")
    writes_inbox = "inbox" in str(skill.dispatch.get("output") or "")

    out = []
    for item in items:
        if item.get("lane") != "library":
            continue
        if writes_inbox and item.get("source") == "agent":
            continue
        if want_source != "any" and item.get("source") != want_source:
            continue
        if want_gate != "any" and item.get("gate") != want_gate:
            continue
        out.append(item)
    return out


def proposal_version(skill: Skill) -> str:
    """Version of everything the classifier is shown.

    The workflow's description, and the system prompt wrapped around it.
    Not the workflow's *body*: editing what an operation does when it runs
    does not change whether it applies to an item; editing what it says it
    is, does.

    Including the system prompt is not fussiness — leaving it out was a
    real bug. Changing the classifier's instructions re-selected nothing,
    so every stale answer stayed and looked current, which is the exact
    failure a derived version exists to prevent.
    """
    material = PROPOSE_SYSTEM + "\n" + skill.description
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:8]


def propose(config: AppConfig, store: InboxStore, registry: SkillRegistry,
            limit: int) -> int:
    """Ask every proposable workflow about every item it could apply to.

    Every workflow is asked rather than one classifier picking among them:
    the answers are independent, an item may warrant two operations or
    none, and a single choice would force exactly one. The cost is one
    small-model call per (item, workflow) that has not already been
    answered at the current description — which is why "no" is recorded.
    """
    workflows = proposable_workflows(registry, config)
    if not workflows:
        log("info", "no_workflows")
        return 0
    ep = resolve_llm_backend(config.models)
    model = config.models.llm_intent_fast_model

    asked = 0
    with httpx.Client(timeout=120.0) as client:
        for skill in workflows:
            version = proposal_version(skill)
            system = PROPOSE_SYSTEM.format(name=skill.name,
                                           description=skill.description.strip())
            pending = [
                i for i in proposable(store.items(), skill)
                if (i.get("proposals") or {}).get(skill.name, {}).get("version") != version
            ]
            if len(pending) > limit:
                log("info", "backlog_capped", workflow=skill.name,
                    deferred=len(pending) - limit)
                pending = pending[:limit]
            for item in pending:
                text = (item.get("response") or "")[:CLASSIFY_CHARS]
                try:
                    answer = _choice(client, ep, model, system, text, ["yes", "no"])
                except httpx.HTTPError as exc:
                    unreachable(ep, exc, done=asked)
                    return asked
                store.record_proposal(item["id"], workflow=skill.name,
                                      proposed=answer == "yes",
                                      vault=skill.vault, version=version)
                asked += 1
            if pending:
                log("info", "proposed_over", workflow=skill.name, asked=len(pending))
    return asked


# ── what a workflow operates on ──────────────────────────────────────────

def selectable(items: list[dict[str, Any]], skill: Skill,
               vault: VaultConfig | None) -> list[dict[str, Any]]:
    """The items a workflow may operate on.

    Declared by the workflow under `dispatch.select`:

        select:
          vault: none | any | <name>   default: the owning vault
          source: memo | any           default: memo
          gate: keep | any             default: keep

    One rule is *not* declarable. A workflow whose output is the inbox may
    never consume an `agent` item — that is, its own kind of output. Without
    it, a proposer reads inbox items, writes an inbox item, reads that, and
    runs for ever. Making it a config field would be a footgun with a
    switch on it, so it lives here.

    This is why generation still needs a click even with the guard in
    place: the guard stops a *cascade*, not the cost of the first pass.
    Annotation (triage: sets vault/gate, creates nothing, converges per
    item) is safe to automate. Generation creates something, so a person
    starts it.
    """
    select = skill.dispatch.get("select") or {}
    want_vault = select.get("vault")
    out = []
    for item in proposable(items, skill):
        # A proposed workflow runs on what it was proposed for. A
        # non-proposable one (about a set, not an item) falls back to its
        # declared filter — that is the only place `vault` still selects,
        # and only because a corpus-level workflow has no proposals to go
        # on.
        if skill.dispatch.get("propose", True):
            if not (item.get("proposals") or {}).get(skill.name, {}).get("proposed"):
                continue
        elif want_vault and want_vault != "any" and (item.get("vault") or "none") != want_vault:
            continue
        out.append(item)
    return out


def group_items(items: list[dict[str, Any]], how: str) -> list[list[dict[str, Any]]]:
    """How many items one run of a workflow consumes.

      session  memos recorded close together — one class, one evening
      item     one at a time; an idea is standalone, and two recorded
               minutes apart are two ideas, not one
      all      the whole set at once, for a workflow whose question is
               about the corpus rather than any single item
    """
    if how == "all":
        return [items] if items else []
    if how == "item":
        return [[i] for i in items]
    return group_by_session(items)


# ── running one workflow ─────────────────────────────────────────────────

def model_for(config: AppConfig, skill: Skill) -> str:
    """The model this workflow's generation will actually use.

    `backend:` is a *route*, not always a model id. "haiku" names
    Anthropic's cloud API and "gemma" the small local model; anything
    else is taken literally as a model id on the local server.

    Reading it as a model id was wrong in two places at once: the stage
    record said `model: haiku`, and `_llm` sent "haiku" to oMLX, which
    answered 404. It never showed because no workflow used the cloud
    route until a built-in skill became runnable on an item.
    """
    if skill.backend == "haiku":
        return config.models.llm_haiku_model
    if skill.backend == "gemma":
        return config.models.llm_intent_fast_model
    if skill.backend and skill.backend != "default":
        return skill.backend
    return config.models.llm_remote_model


class TruncatedError(RuntimeError):
    """The model hit its token limit, so the text stops mid-way."""


def _llm(config: AppConfig, skill: Skill, prompt: str) -> str:
    model = model_for(config, skill)
    if skill.backend == "haiku":
        # Same cloud route the voice path takes through /llm. Run in its
        # own event loop because a workflow runs on a plain worker thread.
        import asyncio

        from localai.llm_anthropic import call_anthropic
        return asyncio.run(call_anthropic(
            config=config.models, prompt=prompt, system=None, model=model,
            max_tokens=4000, temperature=0.2)).strip()

    ep = resolve_llm_backend(config.models)
    headers = {"Content-Type": "application/json"}
    if ep.api_key:
        headers["Authorization"] = f"Bearer {ep.api_key}"
    with httpx.Client(timeout=600.0) as client:
        r = client.post(f"{ep.url.rstrip('/')}/v1/chat/completions", headers=headers,
                        json={"model": model,
                              "messages": [{"role": "user", "content": prompt}],
                              "max_tokens": 4000, "temperature": 0.2,
                              "chat_template_kwargs": NO_THINKING})
        r.raise_for_status()
        choice = r.json()["choices"][0]
        if choice.get("finish_reason") == "length":
            # A note missing its end looks finished to whoever reads it.
            raise TruncatedError("result cut off at the 4000-token limit")
        return choice["message"]["content"].strip()


def rejected_by(content: str, patterns: list[str]) -> str | None:
    """The first `reject` pattern the generated note trips, if any.

    Negative space is the cheap oracle here: enumerating what must not
    appear is far easier than specifying what must, and it is mechanically
    checkable. Qwen drifts language occasionally on long Polish
    generation — one note in fourteen came back with a sentence in
    Russian — and a note nobody reads for a month is exactly where that
    goes unnoticed.

    A malformed pattern is reported rather than silently matching
    nothing: a check that quietly stopped checking is worse than no check.
    """
    for pattern in patterns:
        try:
            if re.search(pattern, content):
                return pattern
        except re.error as exc:
            log("warn", "bad_reject_pattern", pattern=pattern, error=str(exc))
    return None


def _strip_fence(text: str) -> str:
    """Models like to wrap markdown in a markdown fence. Unwrap one whole
    fence; leave anything else alone."""
    m = re.match(r"^\s*```(?:markdown|md)?\s*\n(.*)\n```\s*$", text, re.DOTALL)
    return m.group(1).strip() if m else text


def run_workflow(config: AppConfig, store: InboxStore, vault: VaultConfig | None,
                 skill: Skill, *, dry_run: bool, limit: int,
                 redo: bool = False, only_item: str | None = None,
                 override: bool = False) -> int:
    """Run one workflow. `vault` is None for a global one, which cannot
    write notes and must declare `output: inbox` or `output: outbox`.

    Raises `OutboxError` when the workflow names an outbox that cannot be
    used — before any model call, and as an exception rather than a zero,
    because zero means "looked and declined" and this is a broken setup.

    `only_item` narrows a pass to the one group that item belongs to —
    what a click in the inbox means. It narrows, it never widens: the
    item must still pass `selectable`, so a click cannot run a workflow
    that was not proposed for it. The unit stays the group, because that
    is what the workflow's `group:` declares it operates on: clicking one
    memo from a tango class produces the note for the whole class, not a
    note about five minutes of it.

    `override` is a person saying "run it anyway" about a workflow the
    classifier declined. It relaxes the proposal and nothing else:
    selection falls back to `proposable`, which still enforces the lane,
    the declared source and gate, and the loop guard. The stage record
    says it was chosen by hand, because "the classifier said no and a
    person overruled it" is a different fact from "the classifier said
    yes", and the difference is what tells you a description needs work.
    """
    version = prompt_version(skill.body)
    output_spec = str(skill.dispatch.get("output") or "vault")
    box = None
    if outbox_module.writes_outbox(skill.dispatch):
        if "vault" in output_spec or "inbox" in output_spec:
            # A stage record holds one `output`. Picking one of two
            # declared sinks would drop the other without a word.
            raise outbox_module.OutboxError(
                f"{skill.name}: a workflow writes to one place, got output: {output_spec}")
        box = outbox_module.resolve(config.outboxes, skill.dispatch)
    elif "vault" not in output_spec and "inbox" not in output_spec:
        # A built-in skill declares the sinks its *voice* path uses —
        # `clipboard+notification` — and neither exists here: there is no
        # clipboard to write to and nobody to notify. Of the two sinks a
        # workflow run has, only one is left.
        output_spec = "inbox"
    if vault is None and "vault" in output_spec:
        log("error", "needs_a_vault", skill=skill.name,
            detail="a global workflow cannot write notes; declare output: inbox or outbox")
        return 0

    # Selection is by stage record, not by lane. An item stays in
    # `library` for ever — it is durable content, and a memo that became a
    # class note is still a memo you may want to search. What changes is
    # its `stages`, which is the record of what has been done to it.
    #
    # A changed prompt therefore re-selects on its own: the derived
    # version stops matching and the item becomes eligible again. `redo`
    # is only needed to re-run at the *same* prompt.
    candidates = (proposable(store.items(), skill) if override
                  else selectable(store.items(), skill, vault))
    if only_item is not None and not any(i["id"] == only_item for i in candidates):
        # Refused rather than run anyway. The item is not merely absent
        # from a queue — it was never offered this operation, and a
        # surface that can run an unproposed workflow is a surface where
        # the proposal was decoration.
        log("error", "not_selectable", item=only_item, skill=skill.name)
        return 0
    items = [i for i in candidates
             if redo or not stage_is_current(i, skill.name, version)]
    groups = group_items(items, str(skill.dispatch.get("group") or "session"))
    if only_item is not None:
        groups = [g for g in groups if any(i["id"] == only_item for i in g)]
    if len(groups) > limit:
        log("info", "backlog_capped", deferred=len(groups) - limit)
        groups = groups[:limit]
    if not groups:
        return 0

    written = 0
    used: set[str] = set()
    # True whether the classifier declined or was never asked; which of
    # those it was is already on the item, in `proposals`.
    by_hand = "run by hand" if override else ""
    model = model_for(config, skill)
    template = str(skill.dispatch.get("path") or "{date}.md")
    for group in groups:
        when = _when(group[0]) if group else ""
        date, ident = when[:10], re.sub(r"[^0-9]", "", when)[:14]

        def resolve(slug: str = "{slug}") -> str:
            return (template.replace("{date}", date)
                            .replace("{id}", ident)
                            .replace("{slug}", slug))

        rel = resolve()
        # Two sessions on one day — an afternoon practica and an evening
        # class — resolve to the same path. Suffix the second rather than
        # merging them, because they may be different teachers and the
        # distinction is not recoverable once lost. Only within a pass: a
        # path that already exists on disk is left to write_note to refuse,
        # so a re-run cannot quietly produce a second copy of a note that
        # is already there.
        if rel in used:
            stem, dot, ext = rel.rpartition(".")
            n = 2
            while f"{stem}-{n}{dot}{ext}" in used:
                n += 1
            rel = f"{stem}-{n}{dot}{ext}"
        used.add(rel)
        prompt = render_prompt(skill.body, date=date, when=when, ident=ident,
                               memos=render_memos(group),
                               vaults=render_vaults(config),
                               extra=item_slots(skill, group))
        # Overwrite only where this workflow has produced something for
        # these items before. A fresh group must never clobber a note that
        # arrived some other way.
        prior = any((i.get("stages") or {}).get(skill.name, {}).get("status") == "ok"
                    for i in group)
        if dry_run:
            # Say which sink, because "would_write path=2026-08-10.md" for
            # something that writes a proposal to the inbox is a plausible
            # sentence about the wrong thing.
            if box is not None:
                log("info", "would_deliver", outbox=box.label, from_items=len(group),
                    prompt_version=version)
            elif "inbox" in output_spec:
                log("info", "would_propose", from_items=len(group),
                    prompt_version=version)
            else:
                # `{slug}` is still a placeholder here: it comes from the
                # note's own title, which does not exist until it is
                # written. Showing it unresolved beats inventing one.
                log("info", "would_write", path=rel, memos=len(group), date=date,
                    overwrite=prior, prompt_version=version)
            written += 1
            continue
        run_id = uuid.uuid4().hex[:12]
        started = time.monotonic()
        reject = [str(p) for p in (skill.dispatch.get("reject") or [])]
        try:
            content = _strip_fence(_llm(config, skill, prompt))
            tripped = rejected_by(content, reject)
            if tripped:
                # One retry: the failure is stochastic, so the same prompt
                # usually clears it. Two would be a loop pretending to be a fix.
                log("warn", "rejected_retrying", path=rel, pattern=tripped)
                content = _strip_fence(_llm(config, skill, prompt))
                tripped = rejected_by(content, reject)
        except TruncatedError as exc:
            log("warn", "truncated", path=rel, detail=str(exc))
            for item in group:
                store.record_stage(item["id"], stage=skill.name, status="failed",
                                   run=run_id, prompt_version=version, model=model,
                                   detail=str(exc),
                                   seconds=round(time.monotonic() - started, 1))
            continue
        if tripped:
            log("warn", "rejected", path=rel, pattern=tripped,
                detail="not written; the items stay unprocessed for a later pass")
            for item in group:
                store.record_stage(item["id"], stage=skill.name, status="rejected",
                                   run=run_id, prompt_version=version, model=model,
                                   detail=f"reject pattern {tripped}",
                                   seconds=round(time.monotonic() - started, 1),
                                   chars=len(content))
            continue
        # Text the workflow wants in the note but does not want *written*.
        # A class note ends with the raw transcript, and having the model
        # emit it cost 10 of one run's 11m44s: 3741 output tokens at
        # 5.3 tok/s, of which 841 characters were the note and 10,552 were
        # the transcript retyped. It also came out different — the model
        # quietly dropped part of it — which is disqualifying for a
        # section that exists to be the faithful record of what was said.
        # And at max_tokens 4000 a longer memo would have truncated it.
        #
        # So the vault still owns the format (this is its own template,
        # rendered with the same placeholders) and code does the copying.
        # Appended after the reject check on purpose: `reject` is a
        # judgement on what the model produced, and tripping it on the
        # source transcript would refuse a good note for its input.
        appendix = str(skill.dispatch.get("append") or "")
        if appendix:
            content = content.rstrip() + "\n\n" + render_prompt(
                appendix, date=date, when=when, ident=ident,
                memos=render_memos(group), vaults=render_vaults(config)).strip()

        if box is not None:
            # Always a new file, even on a re-run: the previous one has
            # left, and whoever took it may still be using that name.
            try:
                sent = outbox_module.deliver(box, outbox_module.filename_for(
                    skill.dispatch, content, fallback=skill.name,
                    date=date, ident=ident), content)
            except outbox_module.OutboxError as exc:
                log("warn", "skipped", outbox=box.label, error=str(exc))
                for item in group:
                    store.record_stage(item["id"], stage=skill.name, status="failed",
                                       run=run_id, prompt_version=version, model=model,
                                       detail=str(exc)[:200])
                continue
            for item in group:
                store.record_stage(item["id"], stage=skill.name, status="ok",
                                   run=run_id, prompt_version=version, model=model,
                                   output=f"outbox:{box.label}/{sent.name}", detail=by_hand,
                                   seconds=round(time.monotonic() - started, 1),
                                   chars=len(content))
            log("info", "delivered", outbox=box.label, file=sent.name,
                from_items=len(group), chars=len(content))
            written += 1
            continue

        if "inbox" in output_spec:
            # Which lane depends on what the result *is*, and the two are
            # genuinely different. `propose-vault` produces an open
            # decision, which is what `triage` is for. `key-points` on a
            # memo produces durable output nobody has to act on, which
            # belongs in `library` — putting it in `triage` would rebuild
            # the exact bug the lanes split fixed, an inbox of finished
            # output indistinguishable from a backlog.
            #
            # One item per run, not per finding — four separate rows for
            # one pass is four things to dismiss.
            proposal = store.add(
                skill=skill.name, snippet="", transcript="", response=content,
                source="agent", lane=str(skill.dispatch.get("lane") or "triage"),
                derived_from=[i["id"] for i in group],
                meta={"workflow": skill.name, "prompt_version": version,
                      "model": model, "from_items": len(group)},
            )
            for item in group:
                store.record_stage(item["id"], stage=skill.name, status="ok",
                                   run=run_id, prompt_version=version, model=model,
                                   output=f"inbox:{proposal['id']}", detail=by_hand,
                                   seconds=round(time.monotonic() - started, 1),
                                   chars=len(content))
            log("info", "proposed", id=proposal["id"], from_items=len(group),
                chars=len(content))
            written += 1
            continue

        # A path built from the note's own title is not stable across
        # regenerations: a slightly different title writes a new file and
        # orphans the old one. The stage record already knows where this
        # group's output went, so a re-run overwrites it rather than
        # accumulating near-duplicates.
        previous = next(
            (str((i.get("stages") or {}).get(skill.name, {}).get("output") or "")
             for i in group
             if (i.get("stages") or {}).get(skill.name, {}).get("status") == "ok"),
            "",
        )
        if previous.startswith(f"{vault.name}:" if vault else "") and ":" in previous:
            rel = previous.split(":", 1)[1]
        elif "{slug}" in rel:
            title = title_of(content)
            if not title:
                log("warn", "no_title", detail="the note has no heading to name it by")
                for item in group:
                    store.record_stage(item["id"], stage=skill.name, status="failed",
                                       run=run_id, prompt_version=version, model=model,
                                       detail="generated note has no title")
                continue
            rel = resolve(slugify(title))
            if rel in used:
                stem, dot, ext = rel.rpartition(".")
                n = 2
                while f"{stem}-{n}{dot}{ext}" in used:
                    n += 1
                rel = f"{stem}-{n}{dot}{ext}"
            used.add(rel)

        # Past the inbox branch, the output is a note — and the guard at
        # the top of this function returned when there was no vault to
        # write one into.
        assert vault is not None
        try:
            res = write_note(
                vault_root=vault.resolved_path, rel_path=rel, content=content + "\n",
                message=f"localai/{skill.name}: {date} ({len(group)} memos)",
                overwrite=prior or redo,
            )
        except VaultWriteError as exc:
            log("warn", "skipped", path=rel, error=str(exc))
            for item in group:
                store.record_stage(item["id"], stage=skill.name, status="failed",
                                   run=run_id, prompt_version=version, model=model,
                                   detail=str(exc)[:200])
            continue
        for item in group:
            store.record_stage(
                item["id"], stage=skill.name, status="ok", run=run_id,
                prompt_version=version, model=model,
                # vault-qualified, because a path alone does not say which
                # vault it is in and two vaults may hold the same one.
                output=f"{vault.name}:{rel}", detail=by_hand,
                seconds=round(time.monotonic() - started, 1), chars=len(content),
            )
        log("info", "wrote", path=rel, memos=len(group),
            committed=res.committed, sha=(res.sha or "")[:12],
            ungoverned=res.ungoverned)
        written += 1
    return written


def main() -> int:
    try:
        return _main()
    except outbox_module.OutboxError as exc:
        log("error", "outbox", detail=str(exc))
        return 2


def _main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command",
                    help="'triage', 'propose', or a workflow name (e.g. class-note)")
    ap.add_argument("--vault", help="restrict to one vault")
    ap.add_argument("--limit", type=int, default=25,
                    help="cap per pass; the remainder is logged, not dropped")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--redo", action="store_true",
                    help="rerun even where the recorded prompt version already "
                         "matches; a changed prompt re-selects on its own")
    args = ap.parse_args()

    # This CLI's stderr is a machine surface — one JSON object per line —
    # and, scheduled, an unattended one. The skill registry writes its own
    # plain-text lines there, so it is told both the shape and the volume
    # before anything constructs it: its inventory is dropped, its
    # warnings are not.
    skills_module.set_reporter(quiet_reporter)

    config = load_config()
    store = InboxStore(config.data_logging.dir)

    if args.command == "triage":
        n = triage(config, store, args.limit)
        if n:
            log("info", "triaged", count=n)
        return 0

    registry = SkillRegistry(watch=False, vault_dirs=vault_skill_dirs())

    if args.command == "propose":
        n = propose(config, store, registry, args.limit)
        if n:
            log("info", "asked", count=n)
        return 0

    found = False
    ran = 0
    for vault in config.vaults:
        if args.vault and vault.name != args.vault:
            continue
        skill = registry.get(args.command, vault=vault.name)
        if skill is None:
            continue
        if not skill.is_workflow:
            log("error", "not_a_workflow", skill=args.command, vault=vault.name)
            return 2
        found = True
        ran += run_workflow(config, store, vault, skill, dry_run=args.dry_run,
                            limit=args.limit, redo=args.redo)

    # A global workflow — one that acts on items regardless of where they
    # were routed, which is most of them: the majority of a corpus has no
    # vault, and without this nothing could ever touch it.
    if not found and not args.vault:
        skill = registry.get(args.command)
        if skill is not None and skill.is_workflow:
            found = True
            ran += run_workflow(config, store, None, skill, dry_run=args.dry_run,
                                limit=args.limit, redo=args.redo)

    if not found:
        log("error", "unknown_workflow", command=args.command)
        return 2
    if ran == 0 and not args.dry_run:
        log("info", "nothing_to_do", command=args.command)
    return 0


if __name__ == "__main__":
    sys.exit(main())
