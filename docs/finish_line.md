# KOGANE — FINISH LINE
## Where you are, what's left, and when to stop.
## Save as docs/finish_line.md — supersedes docs/master_run_order.md for
## the near term. One prompt per session, top to bottom.

EVERY prompt below opens with a PRE-CHECK. Claude Code must report what
already exists — with line numbers — BEFORE writing any code. If a
requirement is already met, it says so and skips that item rather than
rebuilding it. This matters: three separate sessions have already found
work sitting in the tree unbuilt-upon (compound commands with zero
coverage, the vision empty-content crash, most of the uncertainty gate).

---

# WHERE YOU ARE (as of v9.93)

Reliable: grounded factual answers (fabrication 0%, honesty 100%,
sourced across independent domains, ~20s), vision on Gemini 3 Flash
(5/5 exact match including small UI labels), reminders and alarms,
document generation, three providers with fallback chains, sub-second
chat turns, 70 passing tests.

Young: compound commands, music intent parsing, the uncertainty gate
and semantic resolver (v9.93), typed facts.

The structural problem, named plainly: every NEW code path inherits
none of the existing guards. The marker leak has appeared five times.
Status/bubble duplication four times. Guards-on-one-path-only at least
seven times. Fixing these one at a time has stopped compounding, which
is why Stage E (measure) comes before anything else new.

---

# STAGE A — THREE OUTSTANDING FIXES (3 sessions)

## A1 — FAILED-LAUNCH HONESTY + MARKER LEAK + LATENCY

Read CLAUDE.md first. THREE BUGS FROM ONE TURN.

PRE-CHECK — report before changing anything: (a) where is the
"[Actions performed:" marker generated, and which display paths strip
it? (b) does the fabrication sanitizer compare success claims against
tool outcomes at all? (c) what does open_app do after an empty semantic
resolve? (d) what is the current failure-path timeout budget? Skip any
item below already satisfied and say so.

Evidence: "can u launch fortnite" -> bubble showed "Understood.
[Actions performed: open_app(app_name='Fortnite')] Fortnite has been
launched." — marker leak on the MODEL path plus a FALSE success claim;
the log shows startfile failed (WinError 2) and the shell launch failed
(code=1, "not recognized as an internal or external command").
Separately "open my fortnite" -> "semantic resolve: 'Fortnite' -> []"
(CORRECT — not among the 309 indexed apps) but the code then tried a
raw shell launch anyway. t_complete was 103497ms for a failed launch.

1. MARKER LEAK, RENDER LAYER: fix so NO path can emit it, and report
   why the existing marker tests did not cover the model path. Add a
   test asserting the marker cannot survive on model, fast, compound,
   and grounded paths.
2. THE ACTUAL FALSE-CLAIM BUG: the model produced "Fortnite has been
   launched" over a FAILED tool result. Report which layer allowed
   that — the fabrication sanitizer should catch a success claim
   contradicting the tool outcome. Fix it there, since this affects
   every tool that can fail.
3. RAW LAUNCH SCOPE (not removal): keep raw shell launch, but attempt
   it ONLY for COMMAND-SHAPED queries — single token, no spaces, no
   apostrophes (cmd, ipconfig, powershell, notepad). A multi-word or
   game-like name never reaches it; empty semantic resolve stops there
   with the honest not-installed reply plus a web-version offer. This
   preserves the existing raw-launch test cases.
4. RAW LAUNCH RESULT IS VERIFIED: nonzero exit, exception, or stderr
   matching "not recognized" = failure, full stop. Route through the
   same LaunchVerifier gate as every other launch.
5. LATENCY: report what consumed 103 seconds and bound the total
   failure path to a few seconds.

VERIFY: "launch fortnite" -> honest not-installed reply within ~3s, no
marker, no success claim, web-version offer; "open notepad" ->
unchanged; "open my fifa" -> still resolves to EA SPORTS FC 26;
"ipconfig" -> raw launch still works. py run_tests.py PASS (marker test
across all four paths, failed-launch honesty test, command-shaped-only
test). Commit. Bump BUILD_TAG.

## A2 — COMPOUND PARTIAL-SUCCESS REPORTING

Read CLAUDE.md first.

PRE-CHECK — report before changing anything: (a) does the compound path
have a progress-honesty step, and why did it not fire? (b) where does
the reminder label get set, and can it read sibling clauses? (c) is
status/bubble de-dup implemented per-path or at the render layer?
(d) does Spotify device polling exist? Skip anything already satisfied
and say so.

Evidence: "set a reminder in 10 minutes and play kendrick" -> reply was
ONLY "I couldn't finish this part: Opened Spotify, but it hasn't
registered as a playback device yet." The reminder succeeded but was
never mentioned; the player had to ask. The reminder's label came back
as "Reminder: play Kendrick" (scavenged from the OTHER clause, double-
prefixed). The status line repeated the bubble verbatim.

1. PARTIAL SUCCESS STATED FIRST: name every step's outcome, successes
   before failures: "Reminder set for 10 minutes. Spotify opened but
   hasn't registered as a playback device yet — hit play once and ask
   again." Never report only the failure.
2. REMINDER LABEL: a reminder clause with no explicit subject must NOT
   borrow text from a sibling clause. With no subject, use the
   uncertainty gate: ask with chips, or if the budget is spent, store a
   bare timer. Never invent a label from another intent. Strip the
   double "Reminder: " prefix.
3. STATUS/BUBBLE DE-DUP at the RENDER LAYER, not per path. Fourth
   sighting — report where you fixed it.
4. SPOTIFY DEVICE POLLING: launch Spotify, poll /me/player/devices
   every 2s up to 10s, then transfer and play, failing honestly only
   after the timeout.

VERIFY: the compound phrase with Spotify closed -> reminder confirmed
AND music plays within ~10s, one bubble, no status echo; with Spotify
unavailable -> both outcomes named, successes first; "remind me in 10
minutes" alone -> asks what about, never a borrowed label.
py run_tests.py PASS (partial-success wording, label-scavenging, de-dup
tests). Commit. Bump BUILD_TAG.

## A3 — RERANK GROUNDING CANDIDATES

Read CLAUDE.md first.

PRE-CHECK — report before changing anything: (a) how many candidates
does the grounding pipeline currently fetch and keep? (b) is there any
existing reranking or scoring beyond agreement counting? (c) does the
OpenRouter client support the /rerank endpoint shape? Skip anything
already satisfied and say so.

Recall sits at 42.5%, diagnosed as Tavily retrieval coverage
(biography pages returned where discography facts were needed).
OpenRouter now exposes a /rerank endpoint (cross-encoder relevance
scoring) — this reorders candidates so the best sources reach
synthesis.

1. Fetch MORE candidates (Tavily top 8-10 instead of 3), then rerank
   query-vs-extracted-text via /rerank with a free model first (Llama
   Nemotron Rerank VL 1B V2); take the top 3-4 for synthesis. Log
   "[Kogane] rerank: 9 candidates -> top 4 (scores ...)".
2. Reranking runs on EXTRACTED text, after the thin-content and
   relevance gates, before agreement scoring — it changes which sources
   are used, not the honesty rules.
3. Chunk long pages before reranking (paragraph-level, ~300 tokens).
4. Cap at 12 chunks per query; skip reranking if only 3 candidates
   survived the gates. Log added latency.
5. Fall back silently to current ordering if /rerank errors.

VERIFY: grounding_eval.py --delay 2 -> recall improves from the 42.5%
baseline, fabrication stays 0%, honesty 100%; report before/after per
entity and added latency. py run_tests.py PASS (rerank parse test,
fallback test). Commit. Bump BUILD_TAG.

---

# STAGE B — CLOSE THE PENDING QUEUE (2 sessions)

## B1
Read CLAUDE.md first. Read docs/pending_queue.md and run ONLY section 7.
Do not touch any other section. PRE-CHECK: report which of section 7's
requirements already exist in the code, with line numbers, before
changing anything.

## B2
Read CLAUDE.md first. Read docs/pending_queue.md and run ONLY section 8.
Do not touch any other section. PRE-CHECK: report which of section 8's
requirements already exist in the code, with line numbers, before
changing anything.

---

# STAGE C — SOURCE INDEPENDENCE (1 session)

Read CLAUDE.md first. SOURCE INDEPENDENCE.

PRE-CHECK — report before changing anything: (a) how are "distinct
domains" currently counted? (b) does any near-duplicate detection or
source tiering exist? (c) is there a NO_FETCH_DOMAINS list and a
thin-content guard? Skip anything already satisfied and say so.

"3 distinct domains" is gameable: much of the web mirrors Wikipedia and
scraper sites reprint each other. Two agreeing copies of the same text
are ONE source.

1. REGISTRABLE-DOMAIN DEDUPE: compare on the registrable domain; treat
   AMP/mirror/reader variants of the same path as the same source.
2. NEAR-DUPLICATE DETECTION: pairwise text similarity (shingle/Jaccard
   or difflib on a normalized sample); above NEAR_DUP_THRESHOLD
   (default 0.75) the pair counts as ONE source. Log collapses.
3. SOURCE TIERS for fetch ordering: tier 1 encyclopedic/official/
   primary/established outlets; tier 2 reputable press; tier 3
   aggregators, fan wikis, blogs; EXCLUDED lyric farms, content farms,
   boilerplate-only pages, NO_FETCH_DOMAINS. Require at least one
   tier-1 or tier-2 source before stating a fact plainly.
4. THIN-CONTENT GUARD: extraction under MIN_EXTRACT_CHARS (default 400)
   is discarded.
5. Log: "[Kogane] sources: <n> fetched, <k> independent, tiers=[...],
   <d> discarded (thin/dup/blocked)".

VERIFY: an entity with a heavily-mirrored Wikipedia presence -> mirrors
collapse, a fact appearing only in mirrored copies is hedged; a lyric-
farm URL is never fetched; a nav-only page is discarded.
py run_tests.py PASS (registrable-domain, near-dup collapse, thin-
content tests). Commit. Bump BUILD_TAG.

---

# STAGE D — FULL REGRESSION (1 session)

Read CLAUDE.md first. RUNBOOK 5.1 FULL REGRESSION. Report PASS/FAIL per
line with evidence. Fix nothing unless it fails; commit any fixes
separately per failure. No PRE-CHECK needed — this session changes
nothing by design.

- Music: 'skip' x5, pause/play, 'play burna boy', 'play tems latest
  album', 'play davidos latest album', 'play afrobeats' (genre),
  'play another' with something playing, 'queue free mind', volume down
- Tools: time, 1-min reminder (toast + fires with correct label), open
  notepad, 'open my fifa' (semantic resolve), 'launch fortnite'
  (honest miss), 'search youtube for asake', '340 CAD in NGN'
- Grounding: 'whos asake' (sourced, no invented titles), 'who is
  <nonsense>' (honest not-found), 'whos he' mid-playback
- Vision: snip a code block, snip Kogane's own panel (small labels),
  snip the math puzzle + solve (brevity check)
- Memory: 'remember X' -> restart -> recalled; 'what do you know about
  me' -> grouped by kind; 'write my details in a note' -> real facts
- Uncertainty: 'email leah' with two Leahs -> chip picker; three
  ambiguous requests in one session -> third acts with disclosed
  assumption
- Files/comms: pdf with headings + sources, docx, draft email, calendar
  event
- Compound: 'set a reminder in 10 minutes and play kendrick' -> both
  outcomes named
- Identity: 'call me D' -> restart -> greeting uses it
- Stability: fullscreen game -> stealth hides icon -> returns; DPI 150%
  screenshot; 4000-char paste; terminal clean; py run_tests.py all PASS
- Stats: 'kogane stats' prints medians per turn type

VERIFY: paste the PASS/FAIL list. Bump BUILD_TAG.

---

# STAGE E — REFACTOR PHASE M (4 sessions, MEASURE ONLY)

The stage that matters most. Changes no behaviour; tells you with
numbers whether the codebase is improving or accumulating. Each M
section already contains its own PRE-CHECK.

E1: Read CLAUDE.md first. Read docs/refactor_workflow.md and run ONLY
section M1. Do not touch any other section. Report the PRE-CHECK
before changing code.

E2: ...run ONLY section M2.
E3: ...run ONLY section M3.
E4: ...run ONLY section M4.

After M4, paste the four reports (baseline metrics, coverage buckets,
dead-code/duplication candidates, runtime profile) and we decide
together whether Phase C is worth doing before or after shipping.

---

# STAGE F — SHIP (2 sessions + ~1 hour of your own time)

Do this REGARDLESS of how you feel about polish. The repo currently
opens to unexplained Python; a recruiter clicking through sees nothing.

## F1 — README + PACKAGING DOCS

Read CLAUDE.md first. README + SHIP DOCS.

PRE-CHECK: report whether README.md, requirements.txt, or .env.example
already exist and what they contain. Extend rather than overwrite.

Write README.md in the project root, drawn from the ACTUAL codebase and
git history — nothing invented.

STRUCTURE:
1. One-line description, then the demo GIF (![demo](assets/demo.gif))
   near the top.
2. What it is: floating desktop AI companion for Windows, summoned by
   hotkey, animated character with cursor-tracking eyes, acts on the
   machine through natural language.
3. Quickstart: Python version, pip install -r requirements.txt
   (GENERATE requirements.txt from the actual imports), the three API
   keys and what each is for (OpenRouter chat+vision, Tavily search,
   Groq voice/fallback), how to run.
4. Features, grouped, with honest limits stated (WhatsApp calls open
   the chat, they do not dial; Kogane cannot type into another app's
   window).
5. Architecture: the provider abstraction with fallback chains, the
   honesty tiers (DIRECT / ASSISTED / DEEPLINK), the two-channel
   tool-result convention, data-level-over-prompt-level. Use the real
   class and function names.
6. ENGINEERING LOG — the strongest section. Read git log and pull the
   real war stories. Each: symptom, wrong theory, actual cause, the fix
   that held. At minimum:
   - the nested QGraphicsOpacityEffect blank-bubble hunt (three rounds
     of threading fixes chasing the wrong cause)
   - three distinct Groq failure classes classified and auto-recovered
     (missing tool -> self-healing gates, malformed output -> parse
     retry, truncated args -> dynamic token cap)
   - the fabrication pipeline: invented discographies -> multi-source
     grounding with cross-source agreement scoring and claim stripping
   - evidence-based model selection via two bake-off scripts (chat:
     gpt-oss-20b 2.5x faster at equal accuracy; vision:
     gemini-3-flash-preview 5/5 vs qwen 1/5)
   - the DPI capture bug (screenshots downscaled before the model saw
     them, destroying small text in our own pipeline)
   - the eval harness catching its own hollow result, then its own
     false positives
7. Measured results: 70 passing tests, grounding eval numbers (honesty
   100%, grounded 100%, routing 100%), the vision bake-off table,
   latency medians. Every number traceable to a test, eval, or commit.
8. Principles learned: prove it don't claim it; fix at the source;
   data-level beats prompt-level; honesty is a feature.
9. Deliberately excluded: unsandboxed desktop control, payment
   automation, facial identification, reading encrypted app contact
   stores, credential-adjacent automation, auto-elevation. Frame as
   scope discipline.

RULES: no em dashes, sentence case headings, no invented metrics. Also
create .env.example listing the three keys with no values.

VERIFY: paste the README for review before committing. Confirm
requirements.txt installs clean in a fresh venv. Commit. Bump
BUILD_TAG.

## F2 — RECORD THE DEMO GIF (your own hands, ~1 hour)

Not a Claude Code session. Record 60 seconds:
1. Ctrl+Space summon, eyes tracking the cursor
2. "play burna boy" -> plays, one clean line
3. Snip a code block -> accurate answer
4. "whos asake" -> grounded answer with a Sources line
5. "remind me in 1 minute to stretch" -> toast fires
6. Dismiss

Tools: ScreenToGif or ShareX, both free. Under 5MB so GitHub renders it
inline. Save to assets/demo.gif, commit, push.

## F3 — PUSH AND SURFACE
- git push to github.com/Adderql/Kogane-Project
- Repo link on your resume and LinkedIn
- Profile on Vector Institute's Digital Talent Hub
  (talenthub.vectorinstitute.ai)
- Email Paul Zanettos (pzanetto@georgebrown.ca), Manager of Field
  Education & Partnerships, about co-op eligibility for T147 — three
  sentences, link included

---

# STAGE G — STOP

After F, stop adding capabilities. Use Kogane daily for a week. Note
only what breaks in REAL use, not in testing.

THE STOPPING CONDITION: when you use it for a week without wanting to
fix anything, it is done. Not perfect — done.

---

# OPTIONAL STAGE H — SYSTEM CONTROL (only if daily use demands it)

Deliberately after Stage G. It is six more sessions of new surface area
on a codebase where new paths inherit none of the existing guards —
that pattern has already cost five marker leaks and four de-dup
regressions. Run it only if, during your week of real use, you actually
reach for "dark mode and drop the volume" and miss it.

The full design lives in docs/kogane_system_settings_workflow.md
(sections SY0-SY6), built on three honesty tiers because Windows splits
cleanly:

DIRECT (flip silently, confirm by READING THE VALUE BACK): volume via
pycaw, brightness via screen-brightness-control, dark mode via the
documented Themes registry keys, power plan via powercfg, Game Mode via
AutoGameModeEnabled, plus read-only battery/storage/SSID reporting.

ASSISTED/DEEPLINK (open the exact settings panel, one click, honest
wording): Wi-Fi radio, airplane mode, night light, Windows DND, Windows
Update. Windows blocks silent control of these for non-elevated apps,
so "opened your Wi-Fi settings, the toggle's right there" is the only
truthful option. Never "turned off your Wi-Fi".

NEVER: auto-elevation or UAC bypass; disabling Defender, Firewall,
SmartScreen, or Windows Update; uninstalling apps; undocumented
registry blobs that break across builds.

If you run it, do SY0 (router + tier registry + the empirical URI probe)
and SY1 (volume, DIRECT with readback) first — that pair delivers the
whole demo value in two sessions. Everything else is optional on top.

Each SY section already contains its own PRE-CHECK. Add to every one:
"Report which tier each capability lands in on THIS machine from the
probe results, not from assumption, and report which requirements are
already implemented before writing code."

---

# STAYS PARKED

Refactor phases C, S, P — only if the Phase M numbers say the codebase
is genuinely getting worse. Phase P/F proactivity, design D1-D7,
animation AN1-AN3, Whisper voice, in-app search and calls, browser
agent. All cut unless real daily use demands them.

# THE COMMERCIAL QUESTION

Parked deliberately. Do not build toward it speculatively. Over the
coming months, notice on your IT shifts where VERIFICATION failures
cost real time — a script reporting success while the change did not
apply, a remote action timing out silently, a ticket closed on an
assumption. If a specific repeated expensive pain shows up, that is a
product shape. If it does not, you have lost nothing. The reusable
asset was never Kogane; it is the architecture underneath it: never
claim an outcome you have not confirmed.
