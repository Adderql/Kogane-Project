# KOGANE — CODE CLEANUP & REFACTOR WORKFLOW (Phases M · C · S · P)
## Measure first, consolidate second, split third, optimise last.

Target: kogane.py, ~12,000 lines, grown through ~60 incremental AI-assisted
fix sessions. That history produces a PREDICTABLE redundancy signature, and
three instances are already confirmed in this project:
  1. Parallel implementations of the same guard on different code paths —
     the leak-guard test covered the streaming path while the non-streaming
     fallback had no bracket-marker regex at all.
  2. Specced but never implemented — the source domain-tier preference sat
     in the spec unwritten until an audit found it.
  3. Fixed per-call-site instead of at a shared layer — status/bubble
     de-duplication was fixed for calendar and open_url, then reappeared for
     contacts, reminders and others.
Expect more of exactly this: duplicated retry logic per call site,
overlapping sanitizers that should be one pipeline, several near-identical
"honest failure" wording helpers, repeated provider/client selection, dead
Groq-only branches left from the OpenRouter migration, an orphaned
non-streaming path, deprecated model names, and ad-hoc overlapping telemetry.

Tooling basis (verified current): ruff for locally unused code (F401 unused
imports with autofix, F811 redefined-unused, F841 unused variables) — fast
but only catches a small slice; vulture for GLOBALLY unused functions and
classes with --min-confidence and --make-whitelist; deadcode as the newer
alternative with --fix and --show-unreachable and better false-positive
handling; coverage.py to find never-executed code (complementary, finds
different things than static analysis); radon for complexity; py-spy as a
sampling profiler that attaches to a RUNNING process without restarting or
modifying it — essential for a GUI app; pydeps to visualise the import graph
when splitting.

CRITICAL FALSE-POSITIVE WARNING for this codebase: static analysis will
report as "unused" (a) every tool function looked up by name from the schema
registry, (b) every Qt slot connected via signals, (c) every Qt override
(paintEvent, closeEvent, eventFilter, keyPressEvent), and (d) anything
reached only through getattr or a dispatch dict. Deleting those breaks the
app silently. Every phase below treats vulture output as a QUESTION, never
an instruction.

Standing rules: one prompt per session · verify → commit → bump BUILD_TAG ·
kogane_animation.py NEVER modified · P palette / QFontMetrics / signals-only
workers / pure tool functions preserved · data-level over prompt-level ·
convenience and speed are the standing priority.

ORDER: M1 → M2 → M3 → M4 → C1 → C2 → C3 → C4 → S1 → S2…Sn → P1 → P2 → P3
Do not start C until all of M is done. Do not start S until C is done.

---

# PHASE M — MEASURE (change nothing)

## M1 — BASELINE METRICS + TOOLING SETUP

Read CLAUDE.md first. IDEMPOTENT SESSION. MEASUREMENT ONLY — do not modify
kogane.py in this session at all.

PRE-CHECK: report whether ruff, vulture, deadcode, radon, coverage,
py-spy are installed and their versions.

1. INSTALL (dev-only, add to a new requirements-dev.txt, not
   requirements.txt): ruff, vulture, deadcode, radon, coverage, py-spy,
   pydeps.
2. BASELINE REPORT — write it to docs/refactor_baseline.md and print it:
   - total lines in kogane.py; count of top-level functions and classes
   - the 20 longest functions with line counts
   - radon cc kogane.py -s -a  → average complexity, plus every function
     rated D or worse
   - radon mi kogane.py        → maintainability index
   - ruff check kogane.py --select F401,F811,F841,ARG,ERA --statistics
     (ERA finds commented-out code, which 60 sessions will have left)
   - count of print( calls containing "[Kogane]" — the telemetry surface
   - count of distinct except blocks and of `retry` occurrences — the
     duplication surface
3. CONFIGURE the tools for this codebase in pyproject.toml:
   [tool.vulture] with ignore_decorators and ignore_names covering Qt
   overrides (paintEvent, closeEvent, eventFilter, keyPressEvent,
   resizeEvent, enterEvent, leaveEvent, mousePressEvent, showEvent,
   hideEvent) and any tool-function naming convention (e.g. tool_*).
   [tool.ruff] selecting the rules above, target-version py313.
4. Commit ONLY the config, requirements-dev.txt, and the baseline doc.

VERIFY: paste the baseline report. py run_tests.py PASS (unchanged).
Commit. Bump BUILD_TAG.

## M2 — COVERAGE MAP (what is never executed)

Read CLAUDE.md first. IDEMPOTENT SESSION. MEASUREMENT ONLY.

1. Run the suite under coverage: coverage run run_tests.py, then
   coverage report -m and coverage html.
2. Report: overall percentage, and the LIST of functions with 0%
   coverage grouped into three buckets you must classify by reading them:
   (a) genuinely dead — superseded approaches, old provider paths
   (b) alive but untested — real code the tests never touch
   (c) untestable-by-design — GUI paint paths, hotkey handlers
3. Cross-reference bucket (a) against git log: for each, name the commit
   that superseded it. That evidence is what makes deletion safe later.
4. Append the buckets to docs/refactor_baseline.md.

VERIFY: paste the three bucket lists with counts. Nothing deleted this
session. py run_tests.py PASS. Commit. Bump BUILD_TAG.

## M3 — DEAD CODE + DUPLICATION CANDIDATES

Read CLAUDE.md first. IDEMPOTENT SESSION. MEASUREMENT ONLY — produce a
candidate list, delete nothing.

1. vulture kogane.py --min-confidence 60 --sort-by-size, and
   deadcode kogane.py --show-unreachable (NO --fix). Merge the results.
2. TRIAGE every hit into: CONFIRMED DEAD / REGISTRY-OR-SIGNAL (false
   positive — reached by name lookup, signal connection, or Qt override)
   / UNSURE. For each CONFIRMED DEAD, grep the whole repo including the
   bakeoff and eval scripts to prove nothing references it.
3. vulture kogane.py --make-whitelist > vulture_whitelist.py, then EDIT
   it down to only the genuine dynamic-dispatch and Qt entries, so future
   runs are quiet without hiding real findings.
4. DUPLICATION PASS (AST-based, write a throwaway script
   tools/find_dupes.py): parse kogane.py with the ast module, normalise
   each function body (strip names and literals), hash the normalised
   subtree, and report groups of functions whose bodies hash the same or
   whose difflib ratio exceeds 0.85. This finds the parallel-guard and
   copy-paste-retry pattern that line-based tools miss.
5. Also grep for the SPECIFIC known signature: functions whose names or
   bodies mention sanitize/strip/clean, retry, client/provider selection,
   or failure/honest wording — list every distinct implementation of each
   category with line numbers. This becomes Phase C's worklist.

VERIFY: paste the triaged dead list, the duplicate groups, and the
per-category implementation counts. Nothing changed. Commit the
whitelist and the script. Bump BUILD_TAG.

## M4 — RUNTIME PROFILE (real hot paths, not guessed ones)

Read CLAUDE.md first. IDEMPOTENT SESSION. MEASUREMENT ONLY.

1. STARTUP: time the launch with a simple instrumented run — record ms
   for each startup stage (imports, palette audit, font load, icon load,
   gaze detection, app index build of ~273 entries, DB open, hotkey
   registration, window construction). The app index is a prime suspect.
2. RUNNING PROCESS: with Kogane running, attach py-spy — it samples a
   live process without restarting or modifying it, which is what a GUI
   app needs:
   py-spy record -o profile.svg --pid <pid> --duration 60
   During those 60s: send a chat turn, a tool turn, a snip, and a
   grounded question. Also run py-spy top --pid <pid> briefly.
3. Report separately: GUI-thread time vs worker-thread time (py-spy
   shows per-thread), and the top 15 functions by own-time.
4. Cross-reference with the existing SP1 session latency report so
   measured hot paths line up with felt slowness.
5. Append to docs/refactor_baseline.md.

VERIFY: paste the startup stage breakdown, the top-15 table, and name the
three biggest real opportunities. Nothing changed. Commit. Bump BUILD_TAG.

---

# PHASE C — CONSOLIDATE (one shared layer per concern)

Each C session unifies ONE category. Do not combine them — that is how
the parallel-implementation problem was created in the first place.

## C1 — ONE SANITIZER PIPELINE

Read CLAUDE.md first. IDEMPOTENT SESSION. Uses M3's category list.

Evidence of the problem: markup, marker, dash, filler and fabrication
stripping were each added in separate sessions, and leaks kept
reappearing on paths a given fix did not cover (the [Actions performed]
bracket leaked on the non-streaming fallback because the leak-guard test
only exercised streaming).

1. Build ONE ordered pipeline function, e.g. sanitize_for_display(text,
   context) composed of named stages in a list: fabrication strip →
   internal-marker strip ([Actions performed...], OK:, tool-name
   prefixes) → dash normalisation → citation-bracket strip → filler strip
   → markdown handling. Each stage is a small pure function, individually
   testable.
2. EVERY display path calls this one function: streaming completion,
   non-streaming reply, short-circuit display, grounded synthesis,
   vision reply, status lines. Grep to prove no path bypasses it and
   report the call sites you found and rewired.
3. Delete the superseded per-path implementations found in M3.
4. Keep the model-facing channel untouched — sanitisation is display-only.
5. Port every existing sanitizer regression test to the unified pipeline
   and ADD one test per stage, plus one asserting each display path
   routes through it.

VERIFY: py run_tests.py PASS with no reduction in test count; manually
exercise a streamed reply, a short-circuited action, a grounded answer
and a vision answer — no markers, no stray asterisks, no filler.
Commit. Bump BUILD_TAG.

## C2 — ONE RETRY / FALLBACK LAYER

Read CLAUDE.md first. IDEMPOTENT SESSION.

Evidence: retry logic exists separately for parse failures, tool_use
failures, truncated tool calls, 429 TPM, 429 TPD, provider fallback, the
vision 3-stage chain, and open_url cold-start. Several were added
independently and log in different formats.

1. ONE call wrapper: execute_with_recovery(fn, policy) where policy names
   the classified failure types it handles and the actions in order
   (retry-same, retry-with-tools-added, retry-lower-temperature,
   retry-higher-max-tokens, advance-provider, sleep-then-retry, give-up).
2. Every existing recovery behaviour becomes a POLICY, not a code path.
   Chat, vision, search, and grounding each declare their policy.
3. ONE classifier maps an exception to a failure type (the error taxonomy
   already exists — reuse it, do not duplicate it).
4. ONE log format for every attempt, preserving the existing
   "attempt <n>: <model> <outcome> <ms>" line since it is already good.
5. Delete the per-call-site retry code M3 listed.

VERIFY: force each failure class (bad model id, mocked 429 TPM, mocked
truncated tool call, mocked parse failure) and confirm identical
behaviour to before, same log shape. py run_tests.py PASS with the
existing recovery tests re-pointed at the wrapper. Commit. Bump
BUILD_TAG.

## C3 — ONE PROVIDER/CLIENT SELECTION + ONE FAILURE-WORDING SOURCE

Read CLAUDE.md first. IDEMPOTENT SESSION.

1. PROVIDER: a single resolver returning (client, model, provider_label)
   for a given stage (chat | vision | search | synthesis | decompose).
   Every call site uses it. This is where the "hardcoded groq_client"
   bugs came from — two were found in web_answers and research synthesis
   after the migration; make that class of bug impossible by having no
   other way to get a client.
2. WORDING: one module-level dict of player-facing failure strings keyed
   by failure type, used by the error taxonomy. Delete near-identical
   wording helpers. Rules preserved: cause plus next step, sentence case,
   no apologies, provider named from config not hardcoded.
3. Grep and report any remaining direct references to a raw client object
   or a hardcoded provider name anywhere in the file.

VERIFY: grep proves zero direct client references outside the resolver;
force a failure on each stage and confirm the copy names the right
provider. py run_tests.py PASS. Commit. Bump BUILD_TAG.

## C4 — DELETE CONFIRMED DEAD CODE

Read CLAUDE.md first. IDEMPOTENT SESSION. Deletion only — no
restructuring, no behaviour change.

1. Delete ONLY the CONFIRMED DEAD list from M3, cross-checked against
   M2's bucket (a). For each deletion, the commit message names the
   commit that superseded it.
2. Expect to find: Groq-only chat paths superseded by the OpenRouter
   migration, the pre-streaming reply path if orphaned, deprecated model
   name constants (llama-4-scout, retired llama chat models), abandoned
   prompt-strategy branches, commented-out blocks flagged by ruff ERA.
3. Run ruff --select F401 --fix for unused imports afterwards.
4. Anything UNSURE stays. Deleting something reachable by registry or
   signal is worse than carrying it another month.

VERIFY: py run_tests.py PASS; launch Kogane and run a chat turn, a tool
turn, a snip, a grounded question, a reminder — all working; report
lines removed and the new total. Commit. Bump BUILD_TAG.

---

## C5 — UNIFORM TOOL RETURN CONTRACT (deferred from UNIVERSAL UNCERTAINTY
CONTRACT + DECISION GATE)

Read CLAUDE.md first. That ticket built the reusable uncertainty
infrastructure (_uncertainty_gate, _semantic_resolve_from_inventory,
the resolved_aliases learned cache, numbered-key picker selection) and
wired it into exactly what its VERIFY block exercised: open_app,
start_call, compose_email. Every OTHER tool still returns an ad-hoc
string (some already carry _OK_PREFIX / [NEED_PARAM:...] / [CONFIRM:...]
/ [ASSUME:...] markers, most don't distinguish ok/ambiguous/need_param/
failed at all). Explicitly out of scope for that ticket — this is the
real migration, deferred here per item 6.

1. Define the ONE return contract: {status: ok|ambiguous|need_param|
   failed, candidates:[{name, confidence, why}], missing:<param>,
   assumption:<text>}. Decide whether tools return this dict directly
   (breaking the current string-return convention every call site
   depends on) or a thin adapter renders it to the existing marker-
   string format so _pop_*_tag/_finalize_turn_reply don't all change at
   once — the second is almost certainly the lower-risk path.
2. Migrate tool by tool, in order of actual ambiguity risk (M2's
   coverage map + real reported bugs), not alphabetically. Candidates
   already identified during the UNIVERSAL UNCERTAINTY CONTRACT audit:
   create_document (filename collisions), set_calendar_provider,
   any future inventory-backed lookup.
3. Every migrated tool consults _uncertainty_gate — no tool hand-rolls
   its own budget/ask/act logic the way set_reminder still does (its
   own inline version was deliberately left untouched by the prior
   ticket per explicit instruction; migrating it is in scope here).
4. Retire the ad-hoc marker conventions ([NEED_PARAM:...] etc.) ONLY
   once every caller of the old string shape is confirmed migrated —
   never a half-and-half state where some tools speak the old marker
   language and others the new dict one without an adapter bridging them.

VERIFY: py run_tests.py PASS; every migrated tool's existing VERIFY
scenarios still pass; the picker/gate/cache behavior confirmed live in
the UNIVERSAL UNCERTAINTY CONTRACT ticket is unchanged for open_app/
start_call/compose_email. Commit. Bump BUILD_TAG.

---

# PHASE S — SPLIT INTO MODULES (one module per session)

Only after C. Convert kogane.py into a package, extracting LEAF modules
first (things that import nothing else from the app), running the full
suite between every single move.

Suggested boundaries and extraction order (each is its own session):
  S1  kogane/config.py      constants, model ids, budgets, feature flags
  S2  kogane/palette.py     the P class, FS_* type scale, pill_metrics
  S3  kogane/db.py          SQLite schema, connection, all queries
  S4  kogane/sanitize.py    the C1 pipeline and its stages
  S5  kogane/providers.py   the C3 resolver, C2 recovery wrapper, clients
  S6  kogane/tools/*.py     pure tool functions grouped by domain
                            (music, files, comms, system, web)
  S7  kogane/grounding.py   detection, retrieval, agreement, synthesis
  S8  kogane/workers.py     QThread workers and signals
  S9  kogane/widgets/*.py   bubbles, chips, input bar, header, pickers
  S10 kogane/window.py      the main panel
  S11 kogane.py             thin entry point only

PER-SESSION PROMPT TEMPLATE (fill in the module):

Read CLAUDE.md first. MODULE EXTRACTION: <module>. Move ONLY the listed
symbols. No behaviour changes, no renames beyond what the move requires,
no new features.

1. Create kogane/<module>.py and move the symbols listed above into it.
2. Fix imports. If a circular import appears, resolve it in this order of
   preference: (a) move the shared symbol down into a lower leaf module,
   (b) inject the dependency as a parameter, (c) LAST RESORT a function-
   local import with a comment naming the cycle. Never a module-level
   circular import.
3. Keep the public surface stable: kogane/__init__.py re-exports what
   external scripts (run_tests.py, model_bakeoff.py, vision_bakeoff.py,
   grounding_eval.py, uri_probe.py) already import, so none of them need
   editing. Report if any of them still break.
4. QT HAZARDS to respect: QApplication must still be constructed before
   any widget; fonts must still load BEFORE app.setFont (the Inter
   lesson); signal/slot connections must survive the move — grep for
   .connect( and confirm both ends resolve; kogane_animation.py's public
   interface is unchanged and the file itself untouched.
5. Run py run_tests.py after the move and BEFORE committing.

VERIFY: py run_tests.py PASS; launch Kogane and confirm the icon
appears, the panel summons, a chat turn completes, and a snip works;
report the new line count of kogane.py and of the new module.
Commit (one module per commit). Bump BUILD_TAG.

---

# PHASE P — PERFORMANCE (driven by M4's profile, not guesses)

## P1 — STARTUP TIME

Read CLAUDE.md first. IDEMPOTENT SESSION. Targets chosen from M4's stage
breakdown — do not optimise a stage M4 showed to be cheap.

1. LAZY IMPORTS: heavy optional deps (reportlab, python-docx, pypdf,
   pycaw, screen-brightness-control, trafilatura, tavily) move to
   function-local imports at first use. They are already guarded; make
   them lazy too.
2. DEFER THE APP INDEX: the ~273-entry index builds at startup. Move it
   to a background thread that starts AFTER the icon is visible, with
   any app-search request before it completes waiting on a ready flag.
3. Defer anything else M4 flagged that is not needed to draw the icon.
4. Report before/after startup ms per stage.

VERIFY: measured startup improvement reported; app index still works on
first request; py run_tests.py PASS. Commit. Bump BUILD_TAG.

## P2 — DATABASE AND PER-REQUEST OVERHEAD

Read CLAUDE.md first. IDEMPOTENT SESSION.

1. SQLITE: enable WAL mode and a sane synchronous setting at open; reuse
   ONE connection per thread instead of connecting per call (report which
   pattern is currently used); add indices for the queries M4 showed hot
   — likely conversation lookups by conversation_id, reminders by
   fire time, entity_profiles by entity_key, contacts by name.
2. HTTP: use a requests.Session for page fetching so connections are
   pooled and TLS handshakes are reused across the concurrent fetches.
3. REQUEST BUILD: cache the serialised JSON of tool schemas per gate
   combination instead of re-serialising every turn; confirm the static
   system-prompt prefix is built once, not per request (it must stay
   byte-identical for prompt caching anyway).
4. Re-measure the same operations M4 profiled and report deltas.

VERIFY: measured deltas; grounding, chat, music and reminders all still
work; py run_tests.py PASS. Commit. Bump BUILD_TAG.

## P3 — RENDERING AND GUI RESPONSIVENESS

Read CLAUDE.md first. IDEMPOTENT SESSION. Only act on GUI-thread hot
spots M4 actually found.

1. Cache composited QPixmaps rather than rebuilding per paint; confirm no
   pixmap is loaded or scaled inside a paintEvent.
2. Confirm no blocking I/O, DB call, or network call runs on the GUI
   thread — grep the paint and event handlers and report any found.
3. Confirm the animation timer parks correctly in stealth and that
   reduce_motion short-circuits early.
4. Batch layout work: avoid per-message full relayout when appending
   bubbles during streaming.

VERIFY: py-spy shows reduced GUI-thread own-time on the same 60s
scenario; scrolling a long conversation and streaming a long reply feel
smooth; py run_tests.py PASS. Commit. Bump BUILD_TAG.

---

# WHAT "DONE" LOOKS LIKE (measured against M1's baseline)

- kogane.py reduced from ~12,000 lines to a thin entry point; no module
  over ~1,200 lines
- Zero functions rated D or worse by radon; longest function under 120
  lines
- One sanitizer pipeline, one recovery wrapper, one provider resolver,
  one failure-wording source — each provably the only implementation
  (grep evidence in the commit)
- Confirmed-dead code removed with the superseding commit named for each
- Coverage measured and reported; the pure functions (sanitizers,
  parsers, normalizers, formatters) at high coverage
- Startup time reduced with per-stage before/after numbers
- py-spy shows lower GUI-thread own-time on the same scenario
- Test count never decreased at any step; every session ended PASS

# DO NOT

- Do NOT modify kogane_animation.py.
- Do NOT refactor and add a feature in the same session.
- Do NOT split before consolidating — you would duplicate the duplicates
  across modules.
- Do NOT delete anything vulture flags without checking the tool registry,
  signal connections, and Qt overrides first.
- Do NOT chase 100% coverage. GUI paint paths and hotkey handlers are
  legitimately untested.
- Do NOT run deadcode --fix or ruff --fix on anything except unused
  imports. Automated deletion on a 12k-line file with dynamic dispatch is
  how you get a silent breakage.
- Do NOT optimise a stage the profile showed to be cheap.
