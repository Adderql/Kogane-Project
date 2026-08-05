# KOGANE — PARITY WORKFLOW: SCREEN READING & INTELLIGENCE
## Phases V and X · plus my recommendations on direction

---

# READ THIS FIRST — MY RECOMMENDATION AS PROJECT LEAD

**Stop adding features until the queue is empty.** There are currently
eight prompts I have handed you that are unconfirmed: typo tolerance in
grounding detection, pending-intent state, brevity budgets, the vision
empty-content crash, the vision people policy, reverse image search,
compound command handling, and typed facts. Every session in the last
week surfaced two new bugs while fixing one. That is not a model problem
or a discipline problem — it is a queue problem. Adding this workflow on
top of eight unrun prompts guarantees none of them land cleanly.

So the order is: **clear the eight → X1 (one config change, biggest
single intelligence gain in the project) → runbook 5.1 regression → then
the rest of V and X as appetite allows.**

**What I would cut entirely, permanently:** Phase SY (system settings),
the browser agent / add-to-cart, Phase AS (in-app search and calls),
animation AN1–AN3, and Whisper voice. Every one is a capability Kogane
does not need to be excellent, and each adds surface area that generates
the bugs eating your time. Kogane's thesis per your own PRODUCT.md is
character, precision, and speed — not breadth. Six well-behaved tools
beat sixteen flaky ones.

**The honest ceiling:** Kogane cannot out-reason a frontier model,
because its intelligence is rented from whatever model it calls. It is
currently renting gpt-oss-20b, which is small. X1 fixes that for the
turns where it matters. On everything else — acting on your machine,
persisting memory, verifying its own claims — Kogane already exceeds
what a chat window can do, and that gap is the product.

---

# PHASE X — INTELLIGENCE PARITY

## X1 — FRONTIER MODEL ON ESCALATED TURNS  ← highest value in the project

Read CLAUDE.md first. IDEMPOTENT SESSION. FRONTIER ESCALATION ROUTING.
Kogane's reasoning ceiling is gpt-oss-20b, chosen for speed. I3 already
detects hard turns; route those to a frontier model instead of a bigger
open model. Fast path unchanged.

PRE-CHECK: report the current model for each stage (fast chat, I3-
escalated chat, grounded synthesis, vision) and confirm I3's triggers
are live.

1. MODEL TIERS via the existing provider resolver — no new client code:
   FAST    = openai/gpt-oss-20b        (unchanged, default)
   SMART   = anthropic/claude-sonnet-4.6   (I3-escalated turns,
             grounded synthesis, verifier pass)
   VISION  = google/gemini-3-flash-preview (unchanged)
   Verify each id against OpenRouter's /models list at startup and print
   what resolved.
2. ROUTING: an I3-escalated turn (why|how come|compare|plan|analyze|
   debug|explain in detail, >220 chars, or an explicit think-hard
   phrase) uses SMART with its own max_tokens budget (1200). Grounded
   synthesis also uses SMART — better prose from the same ground truth.
   Everything else stays FAST.
3. COST GUARD: a monthly spend estimate accumulates in the session
   stats (tokens x published rate per model). Add a setting
   smart_model_enabled (default 1) so it can be switched off in one
   place. Log "[Kogane] tier: SMART (trigger: <which>)" on escalation.
4. CACHING: Anthropic models via OpenRouter require explicit
   cache_control breakpoints rather than automatic prefix caching.
   Report whether the SDK path supports it; if yes, mark the static
   system-prefix as a cache breakpoint so escalated turns get the
   discount. If not, note it and move on.
5. FALLBACK: SMART unavailable or erroring -> fall back to
   gpt-oss-120b, then FAST, using the existing recovery wrapper.

VERIFY: "hey" -> FAST, sub-second; "why does OSPF elect a DR on
broadcast networks, compare with point-to-point" -> SMART, trigger
logged, visibly better answer; a grounded entity question -> SMART
synthesis, cleaner prose than before, sources intact; smart_model_
enabled=0 -> everything on FAST. Report the cost estimate line.
py run_tests.py PASS (tier-selection table >=10 cases). Commit. Bump
BUILD_TAG.

## X2 — DEEP MEMORY: FULL-HISTORY RETRIEVAL

Read CLAUDE.md first. IDEMPOTENT SESSION. CONVERSATION RETRIEVAL.
Kogane sees 14 verbatim messages plus a ~120-word rolling summary. A
frontier chat holds the entire conversation. Close most of that gap with
retrieval rather than context length.

1. FTS5 INDEX over all stored messages (SQLite built-in, zero new
   dependencies): a virtual table indexing message text with
   conversation id, role, timestamp. Backfill existing history and
   report the row count.
2. RETRIEVE ON DEMAND (data-level, not model-decided): when the incoming
   message references the past (earlier|before|last time|you said|we
   discussed|that thing|remember when) OR names an entity absent from
   the current 14-message window, run an FTS5 query (BM25 ranked) and
   inject the top 3 matching exchanges as a system-adjacent block:
   "EARLIER IN YOUR HISTORY: ...". Log
   "[Kogane] history recall: <n> hits for '<query>'".
3. TYPED FACTS come first: identity and preference facts always
   available; events filtered by date; retrieval supplements, never
   replaces, the facts table. (Depends on the pending typed-facts
   session — run that first.)
4. BUDGET: injected recall capped at 800 chars so it cannot bloat the
   request or break prompt caching for the static prefix.
5. DEFER embeddings. FTS5 keyword search handles names, dates and terms,
   which is what personal recall actually needs. Revisit only if
   paraphrase misses appear in practice, and report if they do.

VERIFY: reference something from a conversation weeks old -> recalled
correctly with the recall line logged; "what did we decide about the
calendar provider" -> finds it; a normal turn -> no recall fired, no
added latency. py run_tests.py PASS (FTS5 query test, trigger table).
Commit. Bump BUILD_TAG.

## X3 — PLAN-THEN-EXECUTE FOR MULTI-STEP TASKS

Read CLAUDE.md first. IDEMPOTENT SESSION. Requires the compound-command
session. Frontier assistants decompose a request before acting; Kogane
issues one tool call per round and gpt-oss cannot emit parallel calls.

1. PLAN STEP for COMPOUND or multi-intent requests only: one SMART call
   returning strict JSON (structured outputs, guaranteed schema) —
   {steps: [{tool, args, why}], risky: bool}. Max 4 steps. Log the plan.
2. EXECUTE the steps in order through the existing tool loop, appending
   each result. Stop on the first failure and report which step failed
   and which completed — never silently continue past a failure.
3. CONFIRM BEFORE EXECUTING when risky is true or any step is tagged
   irreversible (reuse the confirm gate if built, else an inline
   restatement plus yes/no).
4. Single-intent turns skip planning entirely — the fast path must not
   pay for this.
5. Cap: one plan per turn, no re-planning mid-execution.

VERIFY: "set a reminder for 20 minutes, open spotify and play asake" ->
plan of 3 logged, all three happen, one summary bubble; a plan whose
step 2 fails -> reports step 1 done, step 2 failed, step 3 skipped;
"play asake" -> no plan step, unchanged latency. py run_tests.py PASS
(plan-parse test, partial-failure reporting test). Commit. Bump
BUILD_TAG.

## X4 — GROUNDED VERIFIER PASS

Read CLAUDE.md first. IDEMPOTENT SESSION. The last anti-fabrication
layer, and the one item from the intelligence research never built.
Intrinsic self-correction is unreliable; verification against external
ground truth is not.

1. TRIGGER: only on turns that produced factual or computed claims AND
   have tool ground truth available (grounded answers, math from vision,
   fact-combining answers). Never on smalltalk or actions.
2. VERIFIER CALL: cheap FAST-tier call with strict JSON output —
   {supported: bool, unsupported_claims: [str], corrected: str|null} —
   given (a) the drafted reply and (b) the model-facing ground truth
   that Kogane already produces in the two-channel results.
3. ON FAILURE: replace the unsupported clause with the corrected text,
   or hedge it, and log "[Kogane] verifier: <n> claims corrected".
   Never silently pass an unsupported claim.
4. LATENCY GUARD: verifier runs only when the turn's budget allows
   (skip if the turn already exceeded 8s), and its cost is logged.
5. Report the verifier's catch rate over a grounding_eval run — if it
   catches nothing across 10 entities, say so and we will disable it
   rather than pay for theatre.

VERIFY: a grounded answer with a deliberately injected false claim
(mock) -> corrected and logged; a normal grounded answer -> passes
untouched with under 400ms added; run grounding_eval and report the
catch rate. py run_tests.py PASS. Commit. Bump BUILD_TAG.

## X5 — TOOL-FAILURE SELF-CORRECTION

Read CLAUDE.md first. IDEMPOTENT SESSION. When a tool fails, Kogane
reports the failure. A frontier assistant tries a different approach.

1. On a tool result flagged failure, the model gets ONE more round with
   the failure text and an instruction to try a DIFFERENT approach or
   explain honestly — not to retry the identical call (the recovery
   wrapper already handles identical retries).
2. Bound it: one alternative attempt per turn, per tool. Log
   "[Kogane] self-correct: <tool> failed, trying <alternative>".
3. Examples the alternative should cover: app not found -> offer the
   web version; Spotify no device -> launch Spotify then retry;
   document write fails -> different folder; site search unsupported ->
   plain web search, said honestly.
4. Two failures -> honest report of both attempts. No third try.

VERIFY: request an app that is not installed -> the web alternative is
offered in the same turn; quit Spotify then "play asake" -> launches and
plays without a second prompt from you; two genuine failures -> both
named honestly. py run_tests.py PASS (single-alternative cap test).
Commit. Bump BUILD_TAG.

---

# PHASE V — SCREEN READING PARITY

The real gap is FIDELITY, not the model. Gemini tiles images into
768x768 chunks; a 1440p screen downscaled to a 1536px long edge loses
small text before the model ever sees it. Claude typically receives the
original file. Fix the pipeline, not the model.

## V1 — NATIVE-RESOLUTION TILING FOR TEXT-HEAVY CAPTURES

Read CLAUDE.md first. IDEMPOTENT SESSION.

PRE-CHECK: report the current capture pipeline — capture resolution,
the long-edge cap, encoding, and whether media_resolution is set on
Gemini calls.

1. MEDIA RESOLUTION: Gemini 3 exposes a media_resolution token-budget
   knob. Set it HIGH for captures classified text-heavy, default
   otherwise. Report the parameter shape actually accepted and log what
   was sent.
2. CLASSIFY THE CAPTURE cheaply before sending: estimate text density
   locally (edge/contrast heuristic or a quick binarised-pixel ratio —
   no extra model call). text_heavy | mixed | pictorial.
3. STOP DOWNSCALING TEXT: for text_heavy captures, do NOT downscale to
   1536. If the long edge exceeds 1536, split into overlapping tiles at
   NATIVE resolution (1024px tiles, 128px overlap) and send them as
   multiple images in one request, with the prompt told they are tiles
   of one screen in reading order. Pictorial captures keep the existing
   single downscaled image.
4. LOG the decision: "[Kogane] capture: text_heavy 2560x1400 -> 4 tiles
   native, media_resolution=high" plus total KB.
5. Cost guard: cap at 6 tiles; beyond that, downscale and say so.

VERIFY: snip a dense page of small text at 150% DPI -> every line read
correctly (compare against the actual text); snip a photo -> single
image path, unchanged cost; log shows the tiling decision and KB.
py run_tests.py PASS (classification test, tiling-geometry test).
Commit. Bump BUILD_TAG.

## V2 — WHOLE-SCREEN READING

Read CLAUDE.md first. IDEMPOTENT SESSION. Requires V1.

1. New hotkey and phrase ("read my screen", "what's on my screen") that
   captures the FULL active monitor rather than a snipped region, then
   routes through V1's tiling path.
2. Multi-monitor: capture the monitor containing the cursor.
3. The reply answers about the screen content, never describes the
   layout (the transcribe-internally rule applies).

VERIFY: "read my screen" with a dense IDE window open -> accurate
answers about the code visible, no description; second monitor ->
correct monitor captured. py run_tests.py PASS. Commit. Bump BUILD_TAG.

## V3 — MULTI-CAPTURE MEMORY

Read CLAUDE.md first. IDEMPOTENT SESSION.

Kogane holds one capture and strips prior images from history, so
"compare these two screenshots" is impossible.

1. Hold up to 3 recent captures with an explicit slot list; each expires
   after 10 turns or when displaced. The context chip (if built) shows
   how many are held.
2. Comparison phrasing (compare|difference|before and after|these two|
   both) sends all held captures in one request, labelled in capture
   order.
3. Token guard: multi-capture requests cap tiles per image at 2 so a
   3-image comparison stays bounded.
4. "drop captures" clears the slots.

VERIFY: snip two states of a UI -> "what changed" identifies the
difference; three captures held then a fourth -> oldest displaced,
logged; "drop captures" clears. py run_tests.py PASS (slot rotation
test). Commit. Bump BUILD_TAG.

## V4 — STRUCTURED EXTRACTION FROM SCREEN

Read CLAUDE.md first. IDEMPOTENT SESSION.

1. When a capture contains tabular or form-like content and the player
   asks for extraction (extract|list|table|get the|copy the|values),
   use structured outputs (strict JSON schema) so the result is parsed,
   not prose.
2. Render the extracted data as a real table in the bubble (rich
   rendering already exists) and offer it as a file when it exceeds 10
   rows.
3. Never invent a cell. Missing or unreadable values come back null and
   render as a dash.

VERIFY: snip a table of numbers -> correct values in a rendered table,
no invented cells; snip a form -> field/value pairs; an unreadable cell
-> dash, not a guess. py run_tests.py PASS (schema-parse test, null
handling test). Commit. Bump BUILD_TAG.

---

# ORDER & DEPENDENCIES

1. The eight pending prompts (typo tolerance, pending intent, brevity,
   vision empty-content crash, vision people policy, reverse image
   search, compound commands, typed facts)
2. X1 — frontier escalation routing  ← do this immediately after
3. Runbook 5.1 full regression
4. V1 — native-resolution tiling (the real screen-reading gap)
5. X2 — history retrieval (needs typed facts)
6. X5 — self-correction, X4 — verifier
7. V2, V3, V4, X3 as appetite allows
8. Refactor Phase M when the queue is clear

# WHAT "DONE" LOOKS LIKE

- Escalated turns visibly reason at frontier level; fast turns still
  sub-second; monthly cost estimate visible and under $10
- A dense small-text screenshot at 150% DPI is read line-perfect
- A reference to a weeks-old conversation is recalled correctly
- A compound request executes every step or names exactly which failed
- The verifier's catch rate is measured, and it is disabled if it
  catches nothing
- No new capability phases opened until the queue is empty

# DO NOT

- Do NOT open Phase SY, AS, browser agent, animation, or Whisper. Cut.
- Do NOT run two of these in one session.
- Do NOT route fast turns to SMART — the speed priority outranks
  marginal quality on simple messages.
- Do NOT add embeddings before FTS5 proves insufficient.
- Do NOT let the verifier or planner run on the fast path.
