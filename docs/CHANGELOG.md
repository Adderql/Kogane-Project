# KOGANE — CHANGELOG

One line per commit, newest first: `BUILD_TAG` · short hash · what shipped.
Prepend new entries here on every commit going forward — don't wait for a
backfill session to catch up again.

- **v10.11** · (this commit) · TOOL COUNT REDUCTION, FIX A: play_music and
  play_video merged into ONE "play" tool schema. The model never picks
  Spotify vs YouTube: `_resolve_play_platform` decides in code from the
  player's own message (`_VIDEO_SIGNAL_RE`), with an optional explicit
  `platform` arg only for vague follow-ups. Recorded turn names stay
  play_music/play_video (resolved before dispatch), so the Spotify
  once-per-turn cap and queue budget still apply to Spotify only and
  YouTube stays uncapped. "checking Spotify…" pre-status now resolved
  at the existing single pre-status site (no new emit call). run_tests:
  fake model calls and gate expectations moved to "play"; new
  `test_play_merge_routing` covers resolver, dispatch, status and caps.
  Compound fix: the video signal is read from the clause whose words
  match the call's query (`_play_clause_for_query`, structural split),
  so "burna boy on my spotify and a kendrick video on youtube" no
  longer sends the Spotify half to YouTube; no match or a tie falls back
  to the whole message. Music + video calls for one subject stay two
  turn_tool_calls entries (identity keyed on resolved name, tested).
  G1 RUNBOOK 5.1 test fixture used a hardcoded "September 3rd" that went
  stale (also failed on 189bccf); now dated today + 30 days.
  Suite: PASS 73/73.

- **v10.10** · `935b423` · COMPOUND HONESTY — BOTH HALVES REPORTED AS
  FAILURES WHEN BOTH SUCCEEDED (repro: "play a burna boy song on my
  spotify and then also open up a kendrick lamar music video on
  youtube" — the song and the video both genuinely played; the reply
  said "Opened Spotify, but it hasn't registered as a playback device
  yet" AND "Never attempted — no tool call happened for 'open up a
  kendrick lamar music video on youtube'" even though its own first
  sentence already confirmed the video played; "I couldn't finish this
  part:" printed twice).
  PRE-CHECK: (1) `_finish_play_item` already accepted any of
  (200, 202, 204) from the play call, never hard-coded to 204 — not the
  bug. (2) `_spotify_ensure_active_device` runs BEFORE the play call and
  returns None (no play attempt ever made) after a 10s launch+poll
  budget — confirmed live-reproducible: `_SPOTIFY_NO_DEVICE_MSG` is
  returned with ZERO HTTP play call in that invocation. play_music is
  ALSO hard-capped to one attempt per turn regardless of outcome (a
  pre-existing B3 rule) — so the Spotify half's failure was genuinely
  final within the turn, not a stale duplicate of a later success. (3)
  Traced the kendrick clause: verb "open" → {open_app, open_url}
  (`_CLAUSE_VERB_TOOL_MAP`) but play_video serviced it; the existing
  `_clause_satisfied_by_result` rescue DID run but failed — it requires
  every distinctive clause word as a literal SUBSET of the tool's own
  RESULT text, and play_video's result quotes the actual fetched
  YouTube title ("Kendrick Lamar - euphoria"), which has no obligation
  to contain "music"/"video" just because the player's phrasing did.
  Reproduced end-to-end against the real functions: exactly this
  fixture produces `_progress_honesty_summary` output with "I couldn't
  finish this part:" printed twice. (4) String-based inference audited:
  `_is_confirmed_action_success`/`_clause_satisfied_by_result`/
  `_progress_honesty_summary` all keyed off `_OK_PREFIX` (a structural
  marker, not content-guessing) EXCEPT the rescue's own free-text word
  overlap against fetched external content — the one genuine
  content-parsing gap.
  FIX A — typed outcomes: `_UNVERIFIED_PREFIX` joins `_OK_PREFIX` as a
  real third marker; `_action_outcome` is now the ONE place that reads
  either into CONFIRMED/UNVERIFIED/FAILED, used by
  `_is_confirmed_action_success` and `_progress_honesty_summary` instead
  of ad hoc checks. Root cause of the DEDUPE half of the bug class (not
  this exact repro, since play_music's hard cap already prevented a
  same-turn retry, but a real gap for every OTHER ACTION_TOOLS call —
  e.g. a genuinely retried open_app): `turn_tool_calls` used to just
  accumulate every call; `_record_turn_tool_call` (new) now REPLACES a
  same-identity earlier entry — same tool, same real-world target, from
  `_action_identity_key` on the call's own ARGUMENTS (query/name/url/
  etc., never the result text) — instead of appending a duplicate, while
  two DIFFERENT targets under the same tool name ("open notepad and
  open calculator") still get two independent entries, per rule 12.
  FIX B — Spotify play verifier: `_spotify_verify_now_playing` polls
  GET /me/player up to 3x (0.6s apart, ~1.8s worst case) after a 2xx
  play response and confirms the ACTUAL playing item/context URI
  matches what was requested before the outcome is ever CONFIRMED;
  otherwise UNVERIFIED, with its own honest wording ("Sent 'X' to
  Spotify, but couldn't confirm playback actually started"), never
  claimed as playing. Wired into both `_finish_play_item` and the
  kind='recent' branch. play_video/open_url already reuse the existing
  async LaunchVerifier — no change needed there, confirmed by reading,
  not re-implemented.
  FIX C — `_clause_satisfied_by_result`/`_unaddressed_compound_clauses`
  take an optional `call_args` (index-aligned with `turn_tool_calls`,
  populated by `_record_turn_tool_call`) and check the clause's words
  against the tool CALL's own arguments too, not just its result text —
  what the model actually extracted FROM the clause, immune to
  unpredictable fetched content. Never fixed by widening
  `_CLAUSE_VERB_TOOL_MAP` (rule 11) — works for any tool regardless of
  which one the verb map predicted, and existing callers/tests omitting
  the new argument are unaffected (backward compatible default `None`).
  FIX D — `_progress_honesty_summary` now folds every ACTION_TOOLS/
  "(unattempted)" failure into ONE "I couldn't finish this part:"
  sentence (was one full sentence per failed entry) and gives UNVERIFIED
  its own single "Not confirmed yet:" sentence, never merged into either
  bucket.
  VERIFY (live, through the real `ask_groq` pipeline with a scripted
  fake model client, not just isolated function calls): the exact
  repro — Spotify no-device failure + YouTube success — now returns
  "Playing 'Kendrick Lamar - euphoria' on YouTube. I couldn't finish
  this part: Opened Spotify, but it hasn't registered as a playback
  device yet..." — ONE failure line, ZERO "Never attempted" text. Both
  genuinely succeeding passes the model's own natural reply through
  untouched, zero failure text. An UNVERIFIED play_music result renders
  as "Not confirmed yet: ..." — never "Now playing", never wrapped in
  the failure template. Existing `_FakeSpotifyAPI`/`_FakeSpotifyMusicAPI`
  test fixtures updated to serve GET /me/player with the same body the
  last successful play PUT sent, so every pre-existing play_music test
  confirms exactly like the real API would. New tests:
  `test_typed_action_outcome_states`,
  `test_turn_tool_call_dedupe_retry_replaces_stale_failure`,
  `test_clause_satisfied_by_result_call_args_wrong_verb_map`,
  `test_play_music_202_response_confirmed` (both the confirmable and
  never-confirmable 202 cases). py run_tests.py PASS (73/73 sections).
  Commit.
- **v10.09** · `9da46e5` · OFFICE RESOLUTION QUALITY — SETTINGS ENTRIES
  NEVER WIN A FUZZY TIE (v10.07's PRE-CHECK first flagged this, logged as
  pending_queue item 0b and deliberately left unfixed at the time; live
  evidence this session: "open office" launched "Microsoft Office
  Language Preferences" and reported "Opened office." as a confirmed
  success — LaunchVerifier genuinely passed, a window really did open,
  so the bug is entirely in RESOLUTION, not verification).
  PRE-CHECK: (1) `_resolve_app_index("office")` on this machine's real
  314-entry index finds 5 substring candidates (`office language
  preferences`, `telemetry log for office`, `uninstall wps office`,
  `wps office`, `wps office configuration tools`); the old tie-break's
  `starts = [k for k in contains if norm[k].startswith(query_key)]`
  sub-rule found exactly one — `office language preferences` — and
  returned it as a confident single winner purely because its
  normalized key happens to start with "office", never comparing it
  against the other 4 on any other basis. (2) The applet is real and
  legitimate — a genuine Start Menu shortcut Office itself installs —
  but it's sourced from the UWP/AppsFolder scan (`shell:AppsFolder\
  Microsoft.Office.SETLANG.EXE.15`), not a `.lnk`; the SAME startswith
  flaw also affects Start Menu-sourced admin applets — live-confirmed 7
  `.msc`-target shortcuts (Component Services, Computer Management,
  Event Viewer, Performance Monitor, Services, Task Scheduler, Windows
  Defender Firewall) and 2 shell-execute-host shortcuts (Administrative
  Tools via `control.exe`, a Lenovo User Guide via `rundll32.exe`) sit
  in the same inventory with no source-side filtering at all. (3)
  "Opened office." legitimately passed LaunchVerifier (`window did
  open`) — confirmed honest per rule 7, the defect is purely which
  target got resolved, matching rule 14 (verify the RESULT against the
  REQUEST, not just that something launched).
  FIX A — the `starts`-is-a-unique-winner branch is deleted outright,
  replaced by `_prefer_non_settings`: every fuzzy step (contains,
  contained-by, token-overlap) filters its raw candidate set against a
  new settings-like classification FIRST, and only falls back to the
  unfiltered set if that leaves nothing (rule 12 — a misclassification
  costs an extra ClarifyChoice round, never a dropped candidate). Exact
  match is intentionally NOT filtered — typing a settings item's real
  name in full is a deliberate ask, not a manufactured tie. "office" now
  returns `AMBIGUOUS(['telemetry log for office', 'wps office'])` — the
  Language Preferences applet is gone from the candidate list entirely.
  FIX B — settings-like classification (chose EXCLUDE from fuzzy
  matching, not demote-and-still-show) combines two structural signals,
  neither a "does this look plausible" guess: (1) `_is_settings_like_
  name` — a whole-word regex over `preferences?|options?|settings?|
  languages?|repair|uninstall|configuration`, applied to the MERGED
  index so it also catches UWP/AppsFolder-sourced entries like Office's
  own applet that never touch a `.lnk` at all; (2) `_is_settings_like_
  target` — `_scan_start_menu_lnks` now resolves each shortcut's REAL
  on-disk `TargetPath` via `WScript.Shell` (186 shortcuts, 0.22s) and
  flags a `.cpl`/`.msc` extension or a `control.exe`/`rundll32.exe`/
  `mmc.exe` host basename — a shell-execute, not the app's own process.
  32 entries excluded on this machine, logged at build time.
  FIX C: n/a — rule 14 already covers it; no separate change needed
  beyond FIX A/B.
  VERIFY live (real 314-entry index, `os.startfile` intercepted so
  nothing actually launched during verification): `tool_open_app
  ("office")` → `ToolAmbiguous`, candidates = Telemetry Log For Office +
  Wps Office, zero settings/control-panel entries, nothing opened.
  `tool_open_app("notepad")` (genuinely unique) → still launches
  directly, no picker. `_resolve_app_index("office language
  preferences")` (exact name) → still resolves directly. New
  `test_app_index_settings_like_tie_break` reproduces the exact bug
  fixture (5 candidates, same shape as the live index), asserts
  AMBIGUOUS-not-a-launch, asserts the settings entry never appears in
  the candidate list, asserts a unique real app is untouched, asserts
  an exact settings-name request still works, and spot-checks both
  classifiers directly. `_build_app_index`/`_scan_start_menu_lnks`
  signature changes (3-tuple return, optional `settings_like` out-set)
  required updating `test_app_index_source_counts_logged`'s mocks to
  match. py run_tests.py PASS (73/73 sections). Commit.
- **v10.08** · `1fa0d40` · CLARIFYCHOICE PICKER, ROUND 2 — THREE LIVE-USE
  GAPS (v10.07 got the picker rendering and the selection round-trip
  working — log confirmed "clarify choice: open_app.name = 'Roblox
  Studio'" with a correct name_answer re-run — but three problems
  survived the live pass).
  PRE-CHECK found: (1) `_arm_ambiguous_choice` armed the picker but then
  — by explicit prior design — swapped the ToolAmbiguous for a plain
  instruction string and let the round loop continue "normally," buying
  an unnecessary extra model round (~1.4s) with nothing real to report.
  (2) `_ChoiceRow`'s secondary line was a bare QLabel with no elide/max-
  width, so a long install path could widen the row past the fixed
  420px panel. (3) "Need to report.Confirmed." in a pre-sanitizer reply
  was NOT a tag-based reasoning leak (`strip_leaked_reasoning` only
  matches `<think>/<thinking>/<reasoning>` tag pairs) — it was the
  model's own stub output from PRE-CHECK item 1's spurious extra round,
  which FIX A removes at the root; no sanitizer change made.
  FIX A — `_arm_ambiguous_choice` now returns bool instead of swapping in
  text; every caller (both round-loop call sites in `ask_groq`, plus the
  `_dispatch_open_app_correction` fast path) ends the turn immediately on
  a confirmed arm, returning a new `_AMBIGUOUS_SENTINEL` — same shape as
  the existing `_SNIP_SENTINEL` hand-off. `_on_reply` treats it the same
  way: no `_add_message` (no narration bubble), just `_add_clarify_
  choice()`. A compound turn's other, still-unaddressed clause is no
  longer forced through in the same round — it's picked up fresh from the
  player's next message once they resolve the picker, never silently
  dropped (rule 12). Two existing tests
  (`test_round_loop_structural_ambiguous_cannot_be_suppressed`,
  renamed `test_round_loop_compound_ambiguous_ends_turn_immediately`)
  updated to assert the new behavior — each now queues only ONE round on
  the fake client, so a second round being requested at all fails the
  test. New `test_on_reply_ambiguous_sentinel_no_narration` proves no
  bubble renders; new `test_choice_row_secondary_elided_middle` is a
  source-level guard on FIX B below.
  FIX B — `_ChoiceRow`'s secondary label now elides via `QFontMetrics.
  elidedText(..., Qt.ElideMiddle, _CHOICE_SECONDARY_MAX_W)` — middle, not
  right, since both ends of a path carry information — against a real
  pixel budget derived from `PANEL_W` minus the transcript's own margins,
  the row's margins/spacing, and the numbered column (not a guessed
  constant). Full text stays reachable via `setToolTip` when truncation
  actually happened. Verified live: an 84-char Roblox Studio install path
  elides to "C:\Program F…udioBeta.exe" (real U+2026 mid-string,
  confirmed by codepoint), the picker's rendered width stays at 398px —
  under the 420px panel — and a short path that already fits gets no
  elision and no pointless tooltip.
  Logged, not fixed (prompt-cache alignment is X1's own ticket in
  docs/parity_workflow.md): t_first_token=1864ms with cache 32/2967 input
  tokens on this session's live pass — near-zero prompt-cache hits.
  py run_tests.py PASS (73/73 sections). Commit.
- **v10.07** · `ba30e49` · CLARIFYCHOICE PICKER NEVER RENDERED IN LIVE USE
  (reported bug: "open office" claimed success with no detail, "open
  studio" crashed to "Something went wrong. Try again.", "open code"
  fell back to the pre-ClarifyChoice text path suggesting "Node.Js and
  Claude" — three attempts, zero pickers). PRE-CHECK found the root
  cause was NOT the suspected fast-path bypass: `_run_tool` itself —
  the ONE function every dispatch path funnels through — piped its
  result through 5 string-only tag-popping helpers with no
  isinstance(ToolAmbiguous) guard, so it crashed internally (TypeError
  in `_pop_file_tags`) before EVER returning to any caller, including
  the round loop's own correct isinstance() check. "open office"
  wasn't ambiguous at all — `_resolve_app_index`'s own startswith tie-
  break confidently (and wrongly) resolved it to "Office language
  preferences" over the real WPS Office install, a verified-but-wrong
  launch, separate from this ticket's scope. "open code" hit a THIRD,
  unrelated bug: `_APP_ALIASES["code"]` dead-ended on launch failure
  with a difflib not-found reply, never falling through to real
  resolution at all.
  FIX A — `_run_tool` now short-circuits a ToolAmbiguous result before
  the tag-popping tail; every consumer (the round loop's two tool-call
  branches — queue play_music included — `_render_direct_tool_result`
  shared by every direct/fast-path consumer, `_dispatch_open_app_
  correction`'s worker-thread fast path, and a latent `"in result"`
  check on a still-ambiguous typed answer) now guards explicitly. New
  `test_ambiguous_consumer_allowlist` fingerprints every `_run_tool(`/
  `tool_open_app(` call site (same discipline as
  `test_status_bubble_emit_allowlist`) so a future unguarded consumer
  fails the suite instead of hiding. Also fixed: `_APP_ALIASES`'s
  dead-end on launch failure now falls through to real index/semantic
  resolution instead of a bare difflib guess (the actual "open code"
  cause).
  FIX B — `_uncertainty_gate`'s "ask" decision now returns a real
  ToolAmbiguous instead of a `[NEED_PARAM]` marker the model had to
  relay verbatim — ONE clarification mechanism, not two, for every
  caller: open_app's semantic second-pass, compose_email's contact
  ambiguity, start_call's contact ambiguity, AND (newly wired this
  session, per the ticket) start_call's own "which app" ask. site_
  search's free-text query ask has no candidate list to offer (nothing
  for ClarifyChoice to show) so it stays text-based, but now respects
  the same per-conversation clarify budget every other caller does —
  closing pending_queue item 0's other unbudgeted gap — degrading to
  opening the site's homepage (assumption disclosed) instead of asking
  a third time. `_on_clarify_choice_selected`'s resume generalized from
  an open_app special case to the same `{param}_answer` convention
  every tool's `_run_tool` branch already supports.
  FIX C — confirmed, no change needed: every `tool_open_app` success
  path already carries a `[VERIFY:...]` tag consumed by the existing
  LaunchVerifier.
  FIX D — ClarifyChoice gained a trailing "Something else — type it"
  row; picking it hands the pending ambiguity off to the SAME
  deterministic `_pending_clarify` text-answer resume P4 already uses,
  so the player's next message resolves it in code (never through the
  model) and caches a hit exactly like a real pick.
  pending_queue item -1 (same-verb coarseness) and item 2 (confirm/
  clarify tag-relay suppression) remain open, out of scope here.
- **v10.06.1** · `b7af428` · FIX B THRESHOLD HARDENED (review finding on
  v10.06's own _clause_satisfied_by_result: the ANY-shared-word rescue
  was itself a false-positive risk — "open spotify" and "open my
  spotify playlist doc" share 'spotify', but the second clause also
  names 'playlist', content the executed open_app(spotify) result never
  confirms, so a single shared word would have silently rescued a
  genuinely distinct, dropped action — worse than the extra honest
  report rule 12 requires on doubt). Threshold changed from "any
  overlap" to FULL COVERAGE: the clause's entire distinctive-word set
  must be a subset of the confirmed result's words, not just intersect
  it. A single-distinctive-word clause ("open it in my gmail" -> just
  'gmail') is still rescued outright once that word is confirmed —
  v10.06's own repro case is unaffected — but a clause naming multiple
  things is only rescued if the result confirms all of them. New test
  (`test_clause_satisfied_by_result_rejects_partial_overlap`) proves
  both directions live: the partial-overlap false positive is gone, and
  the original full-coverage rescue still fires.
- **v10.06** · `f1cd987` · CONFIRMED-A-DOUBLE-FAILURE (reported bug: right
  after a draft, "ok ill send t to aweegbuna@gmail.com, open it in my
  gmail" opened Gmail compose fully populated — a genuine SUCCESS — but
  replied "I couldn't finish this part: Gmail compose is opening in
  your browser. I couldn't finish this part: Never attempted — no tool
  call happened for 'open it in my gmail'."). Two compounding bugs, both
  fixed:
  FIX A — compose_email's own confirmed-success returns (the gmail-
  browser branch, and _MAIL_DRAFT_OPENING_MSG shared by the mailto/.eml
  branches) never carried the _OK_PREFIX marker every other confirmed
  action (open_app, play_music, ...) uses, so `_progress_honesty_summary`
  (which loops over ALL of turn_tool_calls, not just ACTION_TOOLS)
  misclassified a real success as unconfirmed and wrapped it in the
  "I couldn't finish this part:" template. Both success paths now
  carry _OK_PREFIX like every other confirmed action.
  FIX B — over-segmentation: "ill send it to X" and "open it in my
  gmail" are one action described twice ("send"->{send_email,
  compose_email}, "open"->{open_app,open_url} in _CLAUSE_VERB_TOOL_MAP
  share no tool name), so the second clause looked unaddressed despite
  being satisfied by the SAME compose_email(provider='gmail') call.
  New `_clause_satisfied_by_result` rescue: a clause otherwise deemed
  unaddressed is satisfied when a CONFIRMED executed call's own result
  text shares a distinctive content word (>=4 chars, not filler, not
  the clause's own verb) with it — real evidence, never a blanket verb-
  map addition (which would let one email call silently swallow an
  unrelated "open spotify" clause too); a merely-attempted-but-failed
  call can never rescue a clause, kept fail-safe per rule 12. v10.02's
  comma segmentation itself is untouched, exactly as instructed.
  FIX C — audited every place a tool result gets folded into a summary
  template: `_progress_honesty_summary` (all 3 call sites — the still-
  unaddressed/unverified-step path, the compound tool-call cap, and
  max-rounds exhaustion) was the only offender, and the SAME confusion
  was possible for ANY non-ACTION_TOOLS tool with no marker convention
  of its own (create_document, remember_fact, web_answers, research,
  add_contact, ...) — its genuine result would ALSO get guessed as a
  failure. The "I couldn't finish this part:" label is now scoped to
  ACTION_TOOLS + the synthetic "(unattempted)" entries only; anything
  else is shown neutrally, its own honest text standing as-is, never
  guessed at as success or failure. The 4 fabrication-detector functions
  and the duplicate-call relay message were audited too — safe, neither
  pattern wraps a result in a verdict template. Confirmed live: the
  exact reproduction now opens Gmail (recipient/subject/body correct)
  and reports success cleanly with zero couldn't-finish text; "open
  notepad and set a reminder for 6" with the reminder genuinely never
  attempted still reports honestly, exactly once, naming the clause in
  the player's own words, alongside the real "Opened Notepad." success.
- **v10.05** · `5b34227` · EMAIL DRAFT WITHOUT A RECIPIENT (reported bug:
  compose_email couldn't write a draft at all without an address — "write
  an email to a hiring manager..." got "Never attempted", "do it" asked
  for the address again, "just write it, ill send it myself" still
  produced nothing). Root causes: compose_email's schema required `to`
  and its own description told the model to ask instead of guess, so the
  model never called the tool at all when no address was known; separately,
  `_CLAUSE_VERB_TOOL_MAP["write"]` only mapped to create_document, never
  compose_email, so even a genuine compose_email call on a "write an
  email..." clause could be falsely flagged unaddressed by the compound
  clause-diff and turned into a synthetic "Never attempted" entry. FIX:
  `to` is no longer required — an empty/unresolved recipient now always
  returns the drafted Subject+body directly (shown in the transcript,
  ready to copy), never blocks, never opens anything; a recipient is
  required only at the point of actually opening the mail app. The
  existing ask-for-address flow for a NAMED-but-unresolvable recipient
  (a real name/address the player gave that just doesn't resolve) is
  unchanged for its first ask, but is now wired to the SAME per-
  conversation clarify budget set_reminder/start_call already respect —
  previously that branch called _request_clarify unconditionally with no
  budget check, so it could ask the identical question forever; once the
  budget's spent it falls back to the draft-only text instead of
  re-asking, no refusal-keyword detection needed (rule 11) since a second
  failed resolution is terminal regardless of what the player said. Added
  "write" to `_CLAUSE_VERB_TOOL_MAP`'s compose_email set. SYSTEM_PROMPT
  and the tool's own schema description updated so the model calls
  compose_email immediately with a blank `to` for write/draft/"just
  write it" phrasing, and relays the actual Subject+body back verbatim
  instead of a "draft created" summary — confirmed live: the model now
  calls compose_email(to="") on the first round and echoes the full
  drafted text, zero questions asked; a genuine send_email request still
  requires a recipient and still routes through the P3 confirm gate,
  unaffected. Other `_request_clarify` callers with the same missing-
  budget-check gap, reported but NOT fixed this session (kept scoped to
  email): start_call's app-picker ask, site_search's query ask.
- **v10.04** · `63e66f7` · ClarifyChoice: a structural, type-level
  ambiguous-result contract (ToolAmbiguous) distinct from the existing
  text-tag CONFIRM/NEED_PARAM mechanism — a tool whose confidence rule
  is unmet returns this real type, never a string; the round loop
  isinstance()-checks for it the instant the tool call returns and arms
  _pending_clarify_choice in code, before the model produces a single
  token of reply, so it cannot author, suppress, or reword the candidate
  list. New ClarifyChoice widget: numbered 2-5 option list with an
  optional secondary line, keyboard-first (number keys/arrows/Enter/Esc)
  via the existing _KeyboardFocusMixin, mouse click too, resolves by
  signal with no modal loop; dismiss is a first-class outcome, never a
  silent default to the top candidate; cancels cleanly on a new message,
  Esc, or the panel hiding. The round loop does NOT abandon the turn on
  ambiguity the way view_screen's _SNIP_SENTINEL does — it swaps in a
  plain instruction string and continues normally, so a compound turn's
  other segment still runs via the existing, untouched compound-clause
  machinery, and the ambiguous call itself is never retried for having
  been ambiguous. Reference wiring: open_app's own _resolve_app_index
  tie-breaking (no budget, no "act on the top guess" — a genuine tie
  ALWAYS shows the picker now); a resolved-alias cache check ahead of
  that branch means a repeat of the identical ambiguous name resolves
  instantly, written only by a real pick, never a guess or a dismiss.
  play_music/play_video and the rest of the ambiguous-guessing tools are
  explicitly out of scope this session (pending_queue.md item 1); a
  second finding logged there too — the PRE-EXISTING confirm/clarify
  text-tag mechanism has the same model-suppression gap this ticket
  closed for ambiguous results, and send_email/delete_calendar_event are
  its highest-stakes callers.
- **v10.03** · `033b753` · Housekeeping: pending_queue.md pruned of 7
  items (1-6, 9) that had already shipped between v9.81 and v9.88 —
  a prior audit found this, and the changelog gap that let them sit
  in the queue unnoticed (they were never individually logged here)
  is the same gap that caused v9.95's "COMPOUND PARTIAL-SUCCESS
  REPORTING" to partially rediscover v9.87's already-shipped compound-
  command fix. Each of the 7 backfilled below with its real landing
  version and commit hash, recovered from this repo's full object
  history (git log --all) even though none of them are ancestors of
  the current squashed main tip. Items 7 and 8 (both VISION_PROMPT
  wording, same file) merged into one surviving item instead of two
  near-identical sessions. Queue header no longer names a stale
  version — points at this changelog instead.
- **v10.02** · `03b6057` · YouTube play-video ticket: new play_video(query)
  tool resolves a specific video via a Tavily search scoped to
  youtube.com (never the open web), opens it directly (autoplay), and
  reports the REAL title found — never "playing a video", never a
  silent substitution (a search that resolves nothing opens YouTube's
  own results page and says so). Routing split from play_music:
  video/youtube/watch/clip anywhere in a play request goes to
  play_video; an explicit platform name always wins over the bare-play
  default ("play X on youtube"); a bare "play a/the video" with no
  resolvable subject falls to the model for context resolution rather
  than searching the literal words. A narrow "on youtube" retarget
  follow-up reuses the last play query instead of starting an empty new
  one (deliberately separate from the still-unbuilt general
  PendingIntent system, pending_queue.md item 2). open_url now rewrites
  a bare YouTube-homepage URL to a real /results?search_query=<topic>
  page whenever the player's own words named a topic — code builds the
  URL, never trusted from the model's own composed link. STRUCTURAL
  COMPOUND DETECTION rewrite (root cause of the reported dropped second
  clause): compound-turn segmentation is now purely structural
  (and/then/also/plus/comma/semicolon split, filtered to segments
  carrying real content beyond a small closed filler-word set) instead
  of counting recognized tool verbs, which silently undercounted any
  message using a lead-in the verb list didn't know ("bring up a
  discussion..., play the video" -> 1, not 2 — disabling both the
  short-circuit guard and the v9.96 re-entry for that whole class of
  message). The short-circuit guard and re-entry now gate on
  segment/execution state, never a verb list; the re-entry's fallback
  for an unrecognized-verb clause only fires once the turn has already
  produced a genuine tool call, so an ordinary comma-joined question
  ("why does X, compare Y") is never mistaken for a dropped action.
  _TOOL_VERB_RE's only remaining caller is the specific,
  order-independent clause -> tool match.
- **v10.01** · `09b22fd` · F1 — README + packaging docs: extended the
  existing README.md (not overwritten) with a real, git-verified
  engineering log (fabrication-guard origin, three Groq failure classes,
  the DPI capture bug, both model bake-offs, the eval harness catching
  its own hollow result then its own false positives, the opacity-effect
  rule), a deliberately-excluded scope section, a principles-learned
  section, a vision bake-off table, and honest-limits callouts; fixed
  the demo GIF path and a stale build number; swept all em dashes,
  including 5 pre-existing ones, per the no-em-dash rule. requirements.txt
  corrected against actual imports: removed unused mss, added missing
  ddgs; verified installing clean in a fresh venv.
- **v10.00** · `110a9bb` · "noooo" conversational-reaction routing: a
  short reaction to the assistant's own previous reply ("noooo", "ughhh",
  "lmaooo", "hahaha") no longer routes into hard grounding as if it were
  an unknown proper-noun entity — confirmed live before this fix, 8 of 9
  sampled reactions misrouted; a weak-signal classifier (content shape
  mandatory, short-message + prior-assistant-turn as confirming signals)
  now excludes them while leaving genuine unknown entities untouched.
  SYSTEM_PROMPT and the grounded-synthesis prompt now share one
  _PERSONA_VOICE constant instead of the synthesis path carrying zero
  persona voice at all. A basic relevance floor (source title/URL/text
  must actually name the entity) refuses to synthesize from retrieval
  results that never mention what was asked about, with a TODO for real
  reranker-based scoring later.
- **v9.99** · `f626874` · Fortnite process-verification: process matching
  is now install_dir/exe_basename PATH-based (Epic's own LaunchExecutable
  is an intermediate anti-cheat stub, not the real game process) via
  PROCESS_QUERY_LIMITED_INFORMATION + QueryFullProcessImageNameW
  (ctypes) instead of the older GetModuleFileNameEx combo, which
  EasyAntiCheat-protected processes deny; Epic/Steam deep-links now poll
  up to 60s (was a single 1.5s check) and say "starting" once a
  launcher-broker process appears instead of sitting silent; the
  fabrication guard now consults a live, still-alive-checked ledger of
  confirmed launches instead of asserting fabrication from an empty
  turn_tool_calls on every later turn.
- **v9.98** · `02921c4` · Housekeeping: backfilled this changelog (v9.93-
  v9.97) and added the rule to read it and docs/pending_queue.md before
  any new work; added a status/bubble emit-call allowlist test that
  fails on any new status_cb(/self._add_status( call site not already
  reviewed; added regression tests for the dedup rule's first two
  historical sightings (v9.38, v9.57).
- **v9.97** · `3bf556b` · Added Epic and Steam launcher-manifest inventory
  sources (Fortnite now resolves and launches — previously invisible to
  every enumeration source); honest "missing, here's what I searched"
  wording replaces the false "isn't installed" claim; widened the status/
  bubble de-dup to also cover a failed ACTION_TOOL on an ordinary
  single-intent turn, not just confirmed successes and compound outcomes.
- **v9.96** · `0562271` · Replaced a prompt-nudge (regex-matching the
  model's own deferral phrasing) with a structural fix: a compound turn's
  parsed clauses are diffed against what actually executed; an unaddressed
  clause gets exactly one forced re-entry with its own verbatim text; a
  clause that still can't run after that reports as an honest failure
  through the existing progress-honesty path, never silently dropped.
- **v9.95** · `59dd48f` · Compound-turn replies now name every step's
  outcome with successes stated before failures; a reminder clause with no
  explicit subject no longer borrows text from a sibling clause (asks, or
  falls back to a bare "Reminder" once the clarify budget is spent);
  status/bubble de-dup extended to a failed ACTION_TOOL on a compound turn.
- **v9.94** · `262d8dc` · Render-layer guard so a leaked
  "[Actions performed...]" marker can never reach the screen from any
  producer path; generalized the action-fabrication guard across the
  remaining ACTION_TOOLS (open_app, media_control, set_reminder,
  start_call); open_app's raw-launch last resort gated on `shutil.which()`
  instead of a token-shape guess, closing a false "Fortnite has been
  launched" claim and a ~103s doomed-launch latency hole.
- **v9.88** · `19c3e0f` · TYPED FACTS + ABOUT ME RESOLUTION (backfilled —
  pending_queue item 6): facts gain a `kind` column (identity/
  preference/event/task/transient), classified on write with existing
  rows backfilled; "what do you know about me"/"my details" resolves to
  identity+preference only, identity first, never events/tasks/
  transient state; dedupe-on-write updates a near-duplicate fact of the
  same kind instead of adding a second; a past-dated event is excluded
  from selection but kept and shown "(past)" in the full review; new
  "what do you know about me" (grouped, numbered) and "forget fact <n>"
  fastpaths — how a stray "Name: D" test artifact gets cleaned without
  DB surgery.
- **v9.87** · `952e577` · COMPOUND COMMANDS DROPPED BY SHORT-CIRCUIT,
  tests + verify (backfilled — pending_queue item 5; the detection/
  guard/cap code itself had already landed incidentally in v9.86's
  commit). Confirmed and tested the short-circuit guard, the 4-call
  compound cap, and the progress-honesty summary against the actual
  reported bug ("open notepad and add my details" no longer drops the
  second clause). Further hardened by v9.95/v9.96's clause re-entry and
  rebuilt as verb-agnostic structural segmentation in v10.02.
- **v9.86** · `53d5164` · BREVITY BY DEFAULT (backfilled — pending_queue
  item 3): vision answers lead with the answer instead of describing
  the capture, scene description only for a bare snip with nothing to
  solve; length budgets by turn type enforced via max_tokens (250
  simple/action/math — down from a flat 450; 2000 for escalated turns,
  not the ticket's nominal 800, which live-truncated 3/6 real replies);
  new filler-strip sanitizer removes opener scaffolding, trailing
  closing offers, and a restated question from replies.
- **v9.84** · `9fb1760` · THREE BUGS FROM ONE TURN — typo tolerance,
  complaints, notes (backfilled — pending_queue item 1): a token absent
  from COMMON_WORDS but difflib-close to one (cutoff 0.85, not the
  ticket's 0.80 — that cutoff broke short real names fuzzy-matching a
  common word) is a typo, not a grounding-entity candidate; a short
  complaint/feedback message falls through to a normal reply instead of
  grounding or site-search; a note request routes to create_document
  instead of a blank open_app('notepad').
- **v9.83** · `565c257` · PENDING-INTENT STATE + DETECTION EXCLUSIONS,
  tests + verify (backfilled — pending_queue item 2; the pending-intent
  generalization itself — reusing the v9.29 P4 clarify slot — predates
  this commit and wasn't independently versioned). Closed out its owed
  test coverage: identifier-like exclusions (email/URL/phone/path never
  reads as a grounding entity), the compose_email contact-lookup round
  trip, and the topic-change expiry predicate.
- **v9.82** · `58d5b4b` · REVERSE IMAGE SEARCH FOR "WHO IS THIS"
  (backfilled — pending_queue item 9): new identify_capture tool copies
  the held capture to the clipboard and opens Google Lens instead of
  ever asking vision to guess a face from appearance; triggers on "who
  is this/he/she" etc. while a capture is held; a name reported back
  afterward chains into the normal grounding pipeline for a sourced
  answer.
- **v9.81** · `9fa51d4` · VISION EMPTY-CONTENT CRASH (backfilled —
  pending_queue item 4): root cause was gemini-3-flash-preview burning
  its entire 400-token budget on invisible reasoning (a Groq-native
  reasoning_effort kwarg that OpenRouter silently ignored instead of
  rejecting); max_tokens raised to 1200 for vision and reasoning
  suppressed via OpenRouter's real nested `reasoning: {effort: "none"}`
  shape; None/empty content is now a failed attempt that advances the
  fallback chain, never an AttributeError crash.
- **v9.93** · `8ad3678` · Generalized decision gate (`_uncertainty_gate`,
  lifted from `set_reminder`'s own pattern) reused by `open_app`,
  `start_call`, and `compose_email`; a semantic resolver bridges a renamed/
  rebranded query to its real target (`fifa` -> `EA SPORTS FC 26`) with
  output validated against the real inventory list; a learned-alias cache
  so a confirmed resolution is never re-asked; numbered-key picker
  selection on the existing clarify-chip widget.
