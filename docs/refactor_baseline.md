# kogane.py refactor baseline — M1 (Measure)

Captured 2026-07-28, BUILD v9.82 2026-07-27 (pre-refactor, no functional
changes made in this pass — measurement only, `kogane.py` untouched).

Tooling versions (installed via `requirements-dev.txt`):
ruff 0.16.0 · vulture 2.16 · deadcode 2.4.1 · radon 6.0.1 ·
coverage 7.15.2 · py-spy 0.4.2 · pydeps 3.0.6.

## Size

- **13,207** total lines in `kogane.py`.
- **332** top-level functions, **39** top-level classes.
- **581** functions/methods total (including class methods and nested
  closures) — 582 blocks per radon (radon also counts the module
  itself as one unit).

## 20 longest functions (by line count)

| Lines | Function | Location |
|---:|---|---|
| 407 | `ask_groq` | 7976–8382 |
| 239 | `_run_tool` | 6750–6988 |
| 230 | `_dispatch` | 12112–12341 |
| 167 | `tool_play_music` | 2245–2411 |
| 123 | `_stream_chat_round` | 7728–7850 |
| 102 | `tool_research` | 4324–4425 |
| 88 | `tool_compose_email` | 4853–4940 |
| 87 | `_groq_vision` | 8555–8641 |
| 85 | `_make_chat_page` | 10843–10927 |
| 83 | `__init__` (KoganeWindow) | 10657–10739 |
| 82 | `_groq_compound_search_urls` | 4187–4268 |
| 79 | `_fire_summary_request` | 12738–12816 |
| 70 | `tool_create_calendar_event` | 2614–2683 |
| 68 | `_make_history_row` | 11042–11109 |
| 65 | `_run_hard_grounding` | 3898–3962 |
| 64 | `_tool_queue_music` | 2416–2479 |
| 62 | `_spotify_player_call` | 5808–5869 |
| 62 | `_db_init` | 604–665 |
| 61 | `_fire_title_request` | 12622–12682 |
| 60 | `_finish_play_item` | 2184–2243 |

`ask_groq`, `_run_tool`, and `_dispatch` dominate — all three are the
central dispatch points the "fixed per-call-site" pattern keeps
re-entering (RUNBOOK 5.1's own history bears this out: grounding
exclusions, pending-intent state, and topic-change guards all landed
inside `_dispatch`/`_run_tool`/`_classify_factual_entity` this cycle).

## Complexity (`radon cc kogane.py -s -a`)

**Average complexity: A (4.38)** across 582 blocks — the mean is low
because the file is mostly small A-rank helpers; the outliers below
carry the real risk.

Every function rated **D or worse**:

| Rank | Score | Function | Location |
|---|---:|---|---|
| F | 84 | `_run_tool` | 6750 |
| F | 65 | `ask_groq` | 7976 |
| F | 45 | `KoganeWindow._dispatch` | 12112 |
| E | 38 | `tool_play_music` | 2245 |
| E | 31 | `_resolve_app_index` | 1527 |
| D | 30 | `_stream_chat_round` | 7728 |
| D | 24 | `_groq_compound_search_urls` | 4187 |
| D | 21 | `_classify_factual_entity` | 3244 |
| D | 21 | `tool_research` | 4324 |

`_run_tool` at F(84) is the single highest-risk function in the file —
it is the per-tool dispatch `elif` chain that every new tool (and
every clarify-answer round trip, per Ticket F this cycle) gets a
branch added to. `_classify_factual_entity` D(21) is exactly the
function this session's two RUNBOOK 5.1 regressions and the Ticket F
exclusions all landed in — consistent complexity growth at a single
choke point rather than isolated one-offs.

## Maintainability Index (`radon mi kogane.py`)

**C (0.00)** — expected at this file size; radon's MI formula scales
with total Halstead volume and falls to the floor well before 13k
lines regardless of per-function quality. Not itself actionable — the
per-function CC table above is the actionable half of this metric.

## `ruff check --select F401,F811,F841,ARG,ERA --statistics`

```
38  ARG001  unused-function-argument
11  ARG005  unused-lambda-argument
 5  ARG002  unused-method-argument
 5  ERA001  commented-out-code
 2  F841    unused-variable
Found 61 errors.
```

No F401/F811 hits — imports are already clean.

**Read before acting — confirmed false-positive rate is high here:**
- Of the 5 `ERA001` hits, manual inspection found **4 are real prose
  comments** that merely start with a `#` followed by code-shaped text
  (regex-pattern documentation, an `# provider == "ics"` branch label,
  a PRODUCT.md quote) — not actual dead code. Only worth a second look
  case-by-case in C-phase, not a batch delete.
- The 54 `ARG00x` hits are very likely dominated by Qt slot signatures
  (signals pass fixed argument shapes the handler doesn't always need)
  and the tool-dispatch calling convention (`_run_tool`'s uniform
  per-tool signature) — needs per-hit triage against the vulture
  false-positive classes below before any is touched, never bulk-fixed.
- The 2 real `F841` hits are genuine: `minutes` (kogane.py:6675, dead
  local in a reminder-update path) and `row` (kogane.py:11486, dead
  local in a confirm-bar dispatch path) — both safe, isolated deletes.

## Telemetry & duplication surface

- **246** `print(...)` calls containing `"[Kogane]"` — the telemetry
  surface. No shared logging helper; every call site formats its own
  string. A candidate for one `_log(...)` wrapper in C-phase, but only
  after confirming no call site depends on print's exact stdout timing
  (the streaming/flush-sensitive paths noted in earlier tickets).
- **178** `except` blocks; distinct patterns:

  | Count | Pattern |
  |---:|---|
  | 89 | `except Exception as exc` |
  | 47 | `except Exception` (bare, no binding) |
  | 13 | `except Exception as _exc` |
  | 6 | `except ValueError` |
  | 4 | `except RuntimeError` |
  | 3 | `except OSError` |
  | 3 | `except (TypeError, ValueError)` |
  | 1 each | `HTTPError`, `TimeoutExpired`, `sqlite*`, `SMTPAuthenticationError`, `JSONDecodeError`, `ImportError`, plus 5 more one-off named bindings (`stream_exc`, `retry_exc`, `nonstream_exc`, `imp_exc`, `fallback_exc`) |

  136 of 178 (76%) catch bare `Exception` under one of three
  near-identical spellings — the naming split (`exc` vs `_exc` vs
  named-per-site) is itself evidence of copy-paste rather than a
  shared helper.
- **87** case-insensitive `retry` occurrences; **4 distinct
  retry-named functions** already exist independently: `_note_retry`
  (6424), `_retry_on_fallback_chat_model` (7914),
  `_maybe_retry_vision_tpm` (8654), `_retry_launch` (9093) — four
  separate retry implementations for four separate subsystems (fallback
  chat model, vision TPM, launch verification, plus whatever
  `_note_retry` tracks), none sharing a common backoff/attempt-budget
  primitive. Matches the ticket's predicted "duplicated retry logic
  per call site" exactly.
- **8** sanitizer/strip helper functions already exist as separate,
  non-shared functions: `_strip_ok`, `_strip_play_query_filler`,
  `_strip_table_markup`, `_strip_inline_attributions`,
  `_strip_unsupported_claims`, `_strip_query_filler`,
  `_sanitize_math_expression`, `_sanitize_markup` — matches the
  ticket's predicted "overlapping sanitizers that should be one
  pipeline."
- **9** error/failure-wording helpers exist (`_fmt_err`,
  `_user_facing_error`, `_extract_tool_use_failed_error`,
  `_extract_tool_use_failed`, `_is_http_failure`,
  `_voice_transcribe_error_message`, `_pop_interrupted_tag`,
  `_add_interrupted_meta`, `_on_error`) — some is-a-different-tool
  logic, but at least the two `_extract_tool_use_failed*` and the
  `_fmt_err`/`_user_facing_error` pair look like fusion candidates;
  needs a real read in C-phase before merging, not a name-match guess.
- **3** client/provider-selection helpers: `_effective_chat_client`
  (1010), `_effective_vision_client` (1013), `_build_chat_client`
  (13106) — small in count but worth checking for the "dead Groq-only
  branches left from the OpenRouter migration" pattern specifically,
  since these are exactly where such a branch would live.
- Streaming: `_stream_chat_round` (7728, also the D-30 complexity
  outlier above) and `_nonstream_chat_round` (7853) are separate,
  parallel implementations of the same chat-round concept — the
  "orphaned non-streaming path" the ticket predicted. Needs a coverage
  check (see below) to confirm whether `_nonstream_chat_round` is
  still reachable from any live code path or is a leftover.
- `groq/compound-mini` appears 6 times as a literal model string across
  6 different call sites (no shared constant) plus `groq/grounding`
  once — a candidate for a single named constant in C-phase.

## Bonus: dynamic coverage (`coverage run --branch run_tests.py`)

**55% line coverage, 7,196 statements, 2,044 branches.** This number
is expected to look low and is **not** itself a dead-code signal: this
test suite deliberately never instantiates `QApplication` (established
convention, confirmed multiple times this project), so the entire
`KoganeWindow` class body (`__init__`, every `_make_*_page`, every Qt
event override, everything from ~line 10650 to EOF) shows as
0%-covered by construction, not by neglect. The coverage report is
still useful later (S-phase) to help separate "pure logic reachable
from tests" from "GUI wiring only exercisable by hand," but reading
it as a dead-code list in isolation would be a false-positive trap on
its own, on top of the vulture/deadcode traps already flagged below.

## Config added this pass

`pyproject.toml`:
- `[tool.vulture]` — `min_confidence = 80`, excludes
  `kogane_animation.py`, and pre-seeds `ignore_names` with the
  `tool_*` naming convention plus every Qt override name confirmed
  present in the file via `grep` (`paintEvent`, `closeEvent`,
  `eventFilter`, `keyPressEvent`, `resizeEvent`, `enterEvent`,
  `leaveEvent`, `mousePressEvent`, `mouseMoveEvent`,
  `mouseReleaseEvent`, `wheelEvent`, `focusInEvent`, `focusOutEvent`,
  `dragEnterEvent`, `dropEvent`, `showEvent`, `hideEvent`) — the four
  false-positive classes called out for this codebase (tool-registry
  lookups, Qt slots, Qt overrides, getattr/dispatch-dict access) are
  the reason vulture/deadcode output must be read as a question in
  every later phase, never applied as a batch delete.
- `[tool.ruff]` — `target-version = "py313"`, selecting
  `F401, F811, F841, ARG, ERA` only (the exact rule set requested for
  this baseline; not a general lint-everything config).

## Net read for C-phase (Consolidate)

Confirmed, concrete consolidation targets, ranked by evidence strength:
1. **Retry logic** — 4 independent implementations, no shared primitive.
2. **Sanitizer/strip pipeline** — 8 independent functions, likely
   sequential concerns (filler, markup, claims, query) that could be
   one ordered pipeline per the RUNBOOK precedent (fabrication-strip
   already established this shape for calendar/music).
3. **Exception handling** — 178 blocks, 76% bare `Exception` under 3
   spellings; not a single fix, but the naming split alone is a tell.
4. **`_run_tool` (F-84) and `ask_groq` (F-65)** — the two highest-risk
   functions, both growing by accretion (new tool branch / new
   fallback stage per ticket) — top candidates for the "fixed
   per-call-site instead of at a shared layer" pattern once read in
   full during C-phase.
5. **`_nonstream_chat_round`** — needs a reachability check; may be
   the orphaned path the ticket predicted.
6. **`groq/compound-mini` literal** — trivial, low-risk constant
   extraction.

None of these are touched in this pass — M1 is measurement only.

---

# M2 — coverage-based dead-code triage

Captured 2026-07-28. `coverage run run_tests.py` (branch coverage) →
`coverage report -m` → `coverage html`. **Nothing deleted this
session** — classification only, to make later deletion (in a
dedicated S/C ticket) evidence-backed instead of guesswork.

**Overall: 55% line coverage** (7,196 statements, 3,244 missed, 2,044
branches, 248 partial). Unchanged from M1's bonus measurement — same
run, now analyzed at function granularity instead of just the file
total.

## Method

Zero-coverage lines alone are a bad unit (a function with 1 covered
line but a 200-line untested body still "shows up covered"). Instead:
for every named function/method in `kogane.py` (via `ast`), the BODY
statement lines (excluding the `def` line itself — a class method's
`def` line executes merely from the class body running at import
time, regardless of whether the method is ever *called*) were
cross-referenced against coverage's executed-line set. **236 of 549
functions/methods have a body with at least one statement and ZERO
executed lines** — i.e. never called even once by `run_tests.py`,
not just partially exercised.

Each of the 236 was then read (not just name-pattern-matched) and
placed in one of three buckets. Bucket boundaries used:
- **(a) genuinely dead**: the function has no live caller anywhere in
  `kogane.py` and reading it shows why — a git-log-confirmed
  supersession, not a guess.
- **(b) alive but untested**: has a real, current caller (a tool
  dispatch branch, another live function) and could in principle be
  unit-tested the same way this suite already tests comparable code
  (mocking the network/file boundary, per this project's own
  established `FakeGroqClient`-style convention) — nobody has written
  that test yet.
- **(c) untestable-by-design**: reachable only through Qt
  (`QApplication`/`QWidget`/`QThread`) machinery this headless suite
  never starts, OS-native APIs needing a real screen/Start-Menu/COM
  shell, or a native hotkey/tray/HTTP-callback registration — matches
  the same four false-positive classes flagged for vulture in M1,
  extended here to real screen capture (`ImageGrab.grab`), real
  window-state queries (`ctypes.windll.user32`), and the one-shot
  local OAuth HTTP callback handler, which are structurally the same
  kind of "framework/OS calls this, not our code" as a Qt override.

## Bucket (a) — genuinely dead: 3

| Lines | Function | Superseded by | Commit |
|---|---|---|---|
| 2069–2090 | `_spotify_artist_info` | `_retrieve_entity_sources` (generic multi-source web grounding) | `6f359f8` — "v9.68: G1 hard grounding for factual-entity questions" |
| 2046–2067 | `_spotify_artist_albums` | same — its only caller was `_spotify_artist_info` | same commit (orphaned transitively, not itself touched) |
| 7145–7149 | `_normalize_stream_text` | **not superseded — never wired in at all.** See note below. | introduced in "Persist screen captures for vision follow-ups"; never called from day one |

Evidence for the Spotify pair, read directly off the commit: `git show
6f359f8 -- kogane.py` shows the old call site
`info = _spotify_artist_info(entity)` deleted and replaced with
`_etype, fetched = _retrieve_entity_sources(entity)` in the same diff.
`_spotify_artist_info` was v9.67's Spotify-first grounding approach
("v9.67: grounding for factual entity questions (Spotify-first,
invented-title guard)", commit `b6ac11e`); v9.68 replaced the whole
approach with generic web-source retrieval one commit later and never
called the old function again. `_spotify_artist_albums` has no other
caller in the file, so it died in the same cut, just not literally
deleted.

**`_normalize_stream_text` is a different, more important case — flag
before anyone deletes it.** Its own preceding comment block (kogane.py
line 7129) documents a real, confirmed bug: gpt-oss occasionally
emits exotic Unicode whitespace / zero-width characters mid-stream,
reproduced live as a garbled `'Calma … … …'` bubble (Inter has no
glyph for U+202F/U+00A0). The comment says the fix is "normalized at
the stream source so neither the live bubble nor the final reply ever
shows them" — a function implementing exactly that normalization was
written directly below it, but **nothing calls it**. This is the
"specced but never implemented" pattern named at the top of this
initiative, not dead cruft: the underlying bug this function was
written to fix is presumably still live. This is a candidate to WIRE
IN (in `_stream_chat_round`, at the point streamed deltas are
appended to the bubble) during C-phase, not to delete. Not fixed in
this pass — measurement only.

## Bucket (b) — alive but untested: 26

All have a confirmed live caller (checked via grep, not assumed) —
mostly the Spotify OAuth/playback-control chain and a handful of
tool-registry entries that have never gotten their own dedicated test:

```
1691-1696   tool_search_web                 (called from _run_tool)
1808-1842   _tool_play_music_fallback
2481-2483   tool_get_current_time           (called from _run_tool)
2748-2773   tool_start_with_windows         (called from _run_tool)
4285-4306   _fetch_page_text
4455-4486   tool_media_control              (called from _run_tool + media fastpath)
5070-5085   tool_add_contact                (called from _run_tool)
5087-5091   tool_find_contact               (called from _run_tool)
5093-5098   tool_list_contacts              (called from _run_tool)
5537-5555   _spotify_token
5557-5571   _spotify_find_track
5579-5583   _pkce_pair                      (pure — trivially testable)
5608-5651   spotify_authorize
5653-5660   _load_spotify_user_token
5662-5669   _save_spotify_user_token
5671-5681   _spotify_refresh_token
5683-5700   _spotify_user_token_silent
5702-5714   _spotify_user_token
5716-5735   tool_reconnect_spotify          (called from _run_tool)
5737-5767   _spotify_api
5871-5917   _spotify_media_action
6505-6506   print_session_latency_report    (called from _dispatch + _do_quit)
8759-8769   ask_groq_with_image             (mockable via existing FakeGroqClient harness)
8986-9023   read_attachment                 (pure file I/O — trivially testable with a temp file)
9051-9052   _is_store_pwa_target            (pure string check — trivially testable)
13106-13144 _build_chat_client
```

The Spotify OAuth/API chain (18 of the 26) is the single biggest
coherent test-coverage gap in the file — none of it is reached by
`run_tests.py` today, and unlike the GUI class it is NOT
untestable-by-design: the network boundary (`urllib`/`requests`)
could be mocked the same way `FakeGroqClient` already mocks the
chat/vision boundary. Flagging as a real gap, not proposing to write
those tests in this measurement-only session.

## Bucket (c) — untestable-by-design: 207

Grouped by owner, with per-class method counts (full method names
included so nothing is hidden behind a bare count):

```
102  KoganeWindow (GUI class — every method needs a live QApplication):
     __init__, _build_ui, _make_panel, _make_header, _make_chat_page,
     _make_input_bar, _make_history_page, _relative_date,
     _refresh_history, _make_history_row, _load_conversation,
     _toggle_history, _show_chat_page, _connect_signals,
     _open_history_from_tray, _run_async, _cleanup_worker,
     _save_composer_draft, _restore_composer_draft,
     _clear_composer_draft, changeEvent, _panel_target_pos,
     _open_panel_animated, _close_panel_animated, _toggle_chat,
     _on_escape, _add_row, _add_message, _add_file_card, _add_status,
     _add_assumption_chip, _on_assumption_change,
     _focus_composer_for_clarify, _show_undo_toast,
     _dismiss_undo_toast, _add_confirm_bar, _on_confirm_bar_cancelled,
     _on_confirm_bar_confirmed, _render_direct_tool_result,
     _add_clarify_prompt, _on_clarify_option, _on_clarify_type_it,
     _add_interrupted_meta, _on_regenerate_clicked, _on_tool_status,
     _maybe_show_slow_turn_status, _show_process_status_line,
     _clear_process_status_line, _on_reminder_requested,
     _reschedule_saved_reminders, _start_model_check,
     _on_model_check_finished, _fire_reminder, _in_stealth_mode,
     _show_toast, _fallback_panel_announce, _request_speech_bubble,
     _show_speech_bubble, _on_bubble_dismissed, _on_bubble_clicked,
     _check_stealth_flush, _scroll_to_bottom, _is_at_bottom,
     _on_stream_chunk, _discard_stream_bubble, _on_suggestion_clicked,
     _update_send_enabled, _pick_attachment, _clear_attachment,
     _on_trigger_voice, _voice_poll_release,
     _fire_voice_transcription, _on_send_btn_clicked,
     _on_stop_clicked, _on_send, _on_send_btn_pressed,
     _on_send_btn_released, _animate_send_btn_scale, _dispatch,
     _dispatch_identify_capture_fastpath,
     _dispatch_identify_name_to_grounding, _dispatch_media_fastpath,
     _on_media_fastpath_reply, _dispatch_refresh_apps_fastpath,
     _dispatch_play_music_fastpath, _dispatch_site_search_fastpath,
     _dispatch_latest_video_fastpath, _maybe_fire_title,
     _fire_title_request, _start_launch_verification,
     _fire_summary_request, _on_error, _clear_chat_view,
     _new_conversation, _start_snip, _on_snip_cancelled,
     _on_region_selected, _on_snip_result, _toggle_visibility,
     _do_quit, eventFilter, paintEvent
  9  KoganeSpeechBubble: __init__, _apply_style, _set_content,
     paintEvent, _rest_rect, show_extracted, retract,
     _finish_retract, mousePressEvent
  8  RegionSelector: __init__, activate, _tick, keyPressEvent,
     mousePressEvent, mouseMoveEvent, mouseReleaseEvent, paintEvent
  6  UndoToast, 6 FileCard, 6 SendButton  (Qt widgets — __init__ +
     paintEvent + interaction overrides each)
  5  StarTypingIndicator
  4  _HistoryRow
  3  _KeyboardFocusMixin, 3 IconButton, 3 MessageBubble
  2  _SpotifyCallbackHandler: do_GET, log_message  (http.server
     framework callback — fires only on a real local OAuth redirect)
  2  GroqWorker: __init__, run  (QThread worker body — CLAUDE.md rule
     4's "workers never touch widgets," but run() itself still needs
     a live QThread to ever execute)
  2 each: _MicGlyph, _SlideInRow, StatusLine, ConfirmBar, _FileGlyph,
     _StarterPillButton, _FocusableTextEdit
  1 each: EmptyState, AssumptionChip, ClarifyPrompt, InterruptedMeta,
     TypingBubble, _FocusableButton, _PanelFrame
 27  module-level GUI/hotkey/OS-environment helpers:
     _rgba, _load_extra_weight, _load_font_family, _font_stack,
     _font_stack_medium, _font_stack_semibold, _px_font, _line_h,
     _make_title, _circular_pixmap, _paint_focus_ring, pill_metrics,
     _fmt_file_size  (P-palette/QFontMetrics paint helpers, CLAUDE.md
     rules 2–3 — used exclusively by paintEvent bodies above);
     _setup_tray, _voice_chord_held, _try_native_hotkeys,
     _hotkey_thread, _show_key_dialog, _save_key_to_env, main
     (native hotkey/tray/entrypoint — CLAUDE.md rule 6);
     _scan_start_menu_lnks, _scan_uwp_apps, _build_app_index_bg,
     start_app_index_build, tool_refresh_app_index (real Start-Menu
     filesystem walk + real COM Shell.Application enumeration — no
     display/COM shell in this test environment);
     screen_to_b64 (real `ImageGrab.grab` screen capture),
     _foreground_is_fullscreen (real `ctypes.windll.user32` window
     query) — same "needs real OS/display state" class as the app-
     index scanners just above.
```

207 = 102 + 27 + 9 + 8 + 6+6+6 + 5 + 4 + 3+3+3 + 2+2 + 2×7 + 1×7.

## Net read for later phases

- Bucket (a)'s Spotify pair is a safe, evidence-backed delete once a
  dedicated ticket gets to it — cite commit `6f359f8` as the
  supersession record. **Do not delete `_normalize_stream_text`** —
  wire it into `_stream_chat_round` instead; treat the underlying
  garbled-text bug as still open.
- Bucket (b)'s Spotify OAuth/API chain (18 functions) is the
  best-value target if a future ticket wants to raise coverage
  meaningfully — one shared mocking harness for the token/API layer
  (parallel to `FakeGroqClient`) would light up most of it at once
  rather than needing 18 separate tests.
- Bucket (c) is the expected, by-design shape of this codebase's
  coverage ceiling — confirms M1's caveat that 55% is a floor set by
  the GUI class, not a quality signal. No action implied.

---

# M3 — vulture/deadcode triage, whitelist, and duplication pass

Captured 2026-07-28. Static-analysis dead-code candidates cross-
referenced against git history, an AST-based duplicate-logic scan
written from scratch (`tools/find_dupes.py`), and a full census of the
four named duplication-prone categories. **Nothing deleted — this is
a candidate list and a worklist for C-phase.**

Aside: `.claude/worktrees/research-tool/` is a leftover git worktree
from an earlier, apparently-unfinished task (`git worktree list`
confirms it's still registered, on branch `worktree-research-tool`).
It has its own divergent copy of `kogane.py` and surfaced once in the
cross-repo dead-code grep below as a false hit. Not touched, not
folded into this analysis — flagging its existence since it's easy to
mistake for a stray/dead file if nobody remembers it's there.

## Tool versions and invocation

`vulture kogane.py --min-confidence 60 --sort-by-size` (34 hits) and
`deadcode kogane.py` — **note**: the requested `--show-unreachable`
flag does not exist on the installed `deadcode` 2.4.1 (`deadcode
--help` confirms; ran without it instead, 32 hits). Both tools were
run from the repo root, so vulture's `[tool.vulture]` pyproject.toml
config (from M1) was active; deadcode has no equivalent config and
was unaffected by it — this is why deadcode independently surfaced
`RegionSelector.mouseMoveEvent` and `allow_reuse_address`, which
vulture's own config already suppresses (confirmed by re-running
vulture against a copy of the file in a directory with no
`pyproject.toml`: `mouseMoveEvent` reappears, nothing else changes —
i.e. `mouseMoveEvent` is the one entry the M1 config is actually doing
suppression work for; every other Qt-override name in `ignore_names`
turned out to already sit under vulture's own confidence floor without
any config at all).

## Merged triage — every hit, one by one

36 unique (line, name) findings across both tools, read individually
(not name-pattern-matched) and placed in one of three bins. **Zero
landed in UNSURE** — every hit resolved to a definite answer once read
in context.

### CONFIRMED DEAD — 5

| Lines | Name | Evidence nothing references it |
|---|---|---|
| 2069–2090 | `_spotify_artist_info` | Repo-wide grep (`kogane.py`, `run_tests.py`, `ai.py`, `capture.py`, `config.py`, `grounding_eval.py`, `kogane_backup.py`, `kogane_common_words.py`, `main.py`, `model_bakeoff.py`, `selector.py`, `test 1.py`, `vision_bakeoff.py`) finds only the M2-documented supersession: commit `6f359f8` deleted its call site and replaced it with `_retrieve_entity_sources`. |
| 2046–2067 | `_spotify_artist_albums` | Its only caller was `_spotify_artist_info` — dead transitively in the same commit, never itself called anywhere else. |
| 7145–7149 | `_normalize_stream_text` | **Do not delete — wire in instead.** See M2: the comment directly above it documents a real, presumably still-open garbled-text bug; this function was the fix, just never connected to `_stream_chat_round`. Repo-wide grep found zero real callers (the only other hit, in the leftover worktree above, is a parallel copy of the same unwired function, not a caller). |
| 9409 | `IconButton._size = size` | Confirmed by reading `IconButton.paintEvent` (kogane.py:9455): it computes `cx, cy` from `self.width()/height()`, never `self._size`. Grep for `self._size` in kogane.py finds only its own two assignment sites (9409, 9487), no reads anywhere. |
| 9487 | `_MicGlyph._size = size` | Same pattern, same file, confirmed by reading `_MicGlyph.paintEvent` (kogane.py:9491): also uses `self.width()/height()`. |
| 10859 | `KoganeWindow._msg_container = msg_container` | Confirmed dead two ways: (1) grep finds no read anywhere in the current `kogane.py`; (2) `kogane_backup.py:1239` (an old, unimported snapshot — confirmed via `grep -rn "import kogane_backup"` finding nothing) shows the ancestor of this exact line USED to be followed by `self._msg_container.adjustSize()` — that read was removed at some point, the assignment was left behind. |

(Table has 6 rows for "5" because the Spotify pair is one finding —
`_spotify_artist_info` was vulture/deadcode's actual hit;
`_spotify_artist_albums` is included for completeness since it dies
in the same cut, per M2.)

### REGISTRY-OR-SIGNAL (false positive) — 29

Every one read in context and confirmed to fall into one of five
false-positive classes — full reasoning and line numbers are in
`vulture_whitelist.py` (built this session, see below); summary:

| Class | Count | Examples |
|---|---:|---|
| Third-party library object property (COM/docx) | 5 | `AllDayEvent`/`RecurrenceType`/`ReminderSet` (Outlook COM appointment, kogane.py:2518-2521), `bold`/`italic` (python-docx `Run`, kogane.py:5334/5336) |
| Fixed third-party callback signature | 4 | `frames`/`time_info` (sounddevice `InputStream` callback, kogane.py:8804), `checked`×2 (Qt `clicked` signal lambda, kogane.py:9574/9774) |
| ctypes.Structure field | 1 | `cbSize` (`_MONITORINFO`, read by `GetMonitorInfoW`, kogane.py:8970) |
| Qt property referenced only by `b"name"` string | 3 | `dimAlpha`/`offset`/`revealed_height` — each is a `pyqtProperty` whose only "user" is a `QPropertyAnimation(obj, b"...")` call vulture can't trace |
| PyQt GC-anchor attribute | 13 | `_anim`×4, `_send_scale_anim`×2, `_entrance_anim`, `_open_anim`, `_close_anim`, `_worker`×3, `_model_check_job` — held on `self` purely to stop Python GC from collecting a running `QPropertyAnimation`/`QThread` mid-flight; never meant to be read back |
| `http.server` framework override | 2 | `do_GET`/`log_message` (`_SpotifyCallbackHandler`, called by the stdlib HTTP server dispatch on the one-shot local OAuth redirect) |
| Qt event override | 1 | `mouseMoveEvent` (`RegionSelector`) — the one case the M1 pyproject.toml config is actually suppressing |
| `QAbstractNativeEventFilter` override | 1 | `nativeEventFilter` (`_HotkeyFilter`) — installed via `app.installNativeEventFilter`, called by Qt's native event loop on every Windows message; CLAUDE.md rule 6's native-hotkey mechanism |

## `vulture_whitelist.py`

Built via `vulture kogane.py --make-whitelist`, then hand-edited down:
kept all 29 REGISTRY-OR-SIGNAL entries (each with an inline comment
explaining *why*), deliberately excluded the 5 CONFIRMED DEAD entries
so they stay visible as real findings in every future run. Verified:

```
py -m vulture kogane.py vulture_whitelist.py --min-confidence 60
```

now reports exactly the 5 CONFIRMED DEAD lines and nothing else — the
whitelist quiets 100% of the false positives without hiding a single
real one.

## Duplication pass — `tools/find_dupes.py`

New throwaway script (committed this session): parses `kogane.py`
with `ast`, normalises each function/method body (blanks out variable
names, parameter names, and literal values via a `NodeTransformer`;
deliberately keeps attribute names and call targets, so "same shape,
calls something different" and "true copy-paste" stay distinguishable
instead of collapsing into one bucket), then reports exact-hash groups
and difflib-ratio near-duplicates (≥0.85) for everything else. Trivial
bodies (<8 AST nodes — pyqtProperty getters, etc.) are filtered out so
boilerplate doesn't drown the report.

Run: `py tools/find_dupes.py kogane.py --min-nodes 8 --ratio 0.85` —
571 of 581 functions/methods passed the size filter (8 nodes turned
out to be a low bar; the 10 excluded are truly trivial one-liners).

**1 exact-match group** (identical logic, different names/literals):
- `_HistoryRow.paintEvent` (kogane.py:10410) ↔ `_FocusableTextEdit.paintEvent`
  (kogane.py:10426) — both bodies reduce to the same shape once names/
  literals are blanked. Real candidate for a shared mixin method.

**44 near-duplicate pairs** (ratio ≥ 0.85). Grouped by what they
actually mean, most to least actionable:

1. **Parallel fabrication guards** (matches the exact pattern named at
   the top of this initiative) — ratio 0.903:
   `_detect_calendar_fabrication` (kogane.py:~) ↔
   `_detect_music_fabrication` — two independently-written guards for
   the same "tool failed but the model's reply claims success" shape,
   one per tool. Confirmed C-phase target: one parametrized guard.

2. **Fastpath trigger matchers**, ratio 0.96–0.97:
   `_match_refresh_apps_fastpath` ↔ `_match_stats_fastpath` ↔
   `_match_identify_capture_fastpath` — three regex-match wrapper
   functions with the same one-line shape, one per fastpath feature.

3. **Fastpath GUI dispatch methods**, ratio 0.92–0.98, the single
   largest duplicate cluster: `KoganeWindow._dispatch_refresh_apps_
   fastpath` ↔ `_dispatch_latest_video_fastpath` ↔ `_dispatch_play_
   music_fastpath` ↔ `_dispatch_identify_capture_fastpath` (both the
   outer methods AND their nested `.fn` closures pairwise match) — the
   textbook "fixed per-call-site instead of at a shared layer" pattern
   from this initiative's own brief: every new fastpath tool got a
   fresh copy-pasted dispatch method instead of one parametrized
   dispatcher.

4. **`_pop_*_tag` family**, ratio 0.87–0.99, six functions:
   `_pop_undo_tag` ↔ `_pop_need_param_tag` ↔ `_pop_assume_tag` ↔
   `_pop_confirm_tag` ↔ `_pop_file_tags` ↔ `_pop_interrupted_tag` — six
   near-identical "strip a `[MARKER:...]` bracket tag out of a reply
   string" implementations, one per marker type. Strong single-helper
   candidate: `_pop_tag(marker, text)`.

5. **Background-job `_cleanup_job`/`on_*_error` closures**, ratio
   0.94–0.98: `KoganeWindow._fire_title_request._cleanup_job` ↔
   `_fire_summary_request._cleanup_job` ↔ `_start_launch_verification.
   _cleanup_job`, and separately `_fire_title_request.on_title_error`
   ↔ `_fire_summary_request.on_summary_error` — three/two near-
   identical nested closures for "clean up after a background Qt job
   finishes/errors," one pair per background-request method.

6. **DB single-purpose CRUD helpers**, ratio 0.86–0.99:
   `db_delete_fact` ↔ `db_delete_reminder` (0.993),
   `db_update_conversation_title` ↔ `db_update_conversation_summary`
   (0.921), `db_load_conversations` ↔ `db_list_facts` ↔
   `db_list_contacts` (0.86), `db_message_count` ↔
   `db_get_conversation_summary` (0.881), `db_append` ↔
   `db_delete_conversation` (0.864) — one hand-written function per
   table for what is structurally the same query/update shape.

7. **Low-priority / expected-similar, no action implied**: GUI widget
   `__init__` boilerplate pairs (`AssumptionChip`↔`InterruptedMeta`,
   `_VoiceTranscribeWorker`↔`GroqWorker`, `_StarterPillButton`↔
   `_FocusableTextEdit`), `pyqtProperty` getter one-liners
   (`RegionSelector.getDimAlpha`↔`_SlideInRow._get_offset`↔
   `UndoToast._get_revealed_height`), `_font_stack_medium`↔
   `_font_stack_semibold`, `TypingBubble.start`/`.stop`, `_Keyboard
   FocusMixin.focusOutEvent`↔`.mousePressEvent`, `_scan_start_menu_
   lnks`↔`_scan_desktop_lnks` (already justified as intentionally
   different — recursive vs flat — by its own comment), and the
   `_HistoryRow`/`_FocusableTextEdit`/`_FocusableButton.paintEvent`
   trio. These are Qt boilerplate that's *supposed* to look similar;
   consolidating them would fight the framework, not simplify anything.

Full 44-pair list with exact ratios is in the script's raw output;
this doc keeps the categorized read, not the raw dump.

## Category census — sanitize/strip/clean, retry, client/provider, failure/honest

Walked every function/method (not just top-level, includes nested
closures) and matched both NAME and BODY text against each category —
this is materially larger than M1's quick top-level-only pass.

**sanitize/strip/clean — 18 distinct implementations by name:**
`clean_latex` (584), `_strip_ok` (1193), `_strip_play_query_filler`
(1961), `_strip_table_markup` (3564), `_strip_inline_attributions`
(3718), `_strip_unsupported_claims` (3861), `strip_tool_name_prefix`
(3968), `_strip_query_filler` (4606), `strip_leaked_reasoning` (7064),
`strip_actions_annotation` (7074), `strip_leaked_tool_calls` (7169),
`_sanitize_math_expression` (8465), `_sanitize_markup` (9314), plus
5 more nested `_cleanup_job`/`_cleanup` closures scattered across
`KoganeWindow` methods (11191, 11468, 12011, 12652, 12701, 12784 —
one per background-job method, same shape as duplication group 5
above).

**retry — 4 named + 20 more with retry-shaped bodies but no "retry" in
the name** (the gap M1 could only guess at from the name count is now
measured): named — `_note_retry` (6424), `_retry_on_fallback_chat_
model` (7914), `_maybe_retry_vision_tpm` (8654), `LaunchVerifier.
_retry_launch` (9093). Unnamed but retry-shaped: `tool_open_url`
(1736), `_prefetch_research` (2946), `_groq_compound_search_urls`
(4187) + its nested `._call` (4200), `_spotify_ensure_active_device`
(5773), `_spotify_player_call` (5808), `_drop_rejected_param` (7671),
`_timed_completions_create` (7691), `_nonstream_chat_round` (7853),
`_chat_fallback_chain` (7882), `ask_groq` (7976), `_groq_vision`
(8555), `_vision_fallback_chain` (8689), `_is_http_failure` (8703),
`_vision_call_with_fallback` (8715), `LaunchVerifier.__init__`/
`._pid_hint`/`.run` (9075/9087/9107), `KoganeWindow._dispatch`
(12112), `main` (13148). 24 total — the single largest duplication
surface found this session, spread across the chat-fallback, vision-
fallback, Spotify-playback, and launch-verification subsystems, each
with its own hand-written attempt/backoff logic.

**client/provider selection — 7 named + 12 more with matching body
text:** named — `_effective_chat_client` (1010), `_effective_vision_
client` (1013), `_client_provider_name` (1022), `_current_provider_
display` (1101), `tool_set_calendar_provider` (2605), `_get_tavily_
client` (4129), `_build_chat_client` (13106). Body-only: `_web_
answers_via_compound` (2810), `_synthesize_grounded_reply` (3722),
`_research_decompose` (3994), `_groq_compound_search_urls._call`
(4200), `tool_research` (4324), `_timed_completions_create` (7691),
`_vision_fallback_chain` (8689), `_vision_call_with_fallback` (8715),
`_transcribe_voice_clip` (8837), `_check_models_present` (9121),
`KoganeWindow._fire_title_request`/`.fn` (12622/12627), `_fire_
summary_request`/`.fn` (12738/12764), `main` (13148).

**failure/honest wording — 12 distinct implementations by name:**
`_fmt_err` (1119), `_user_facing_error` (1150), `_pop_interrupted_tag`
(5194), `_extract_tool_use_failed_error` (6289), `_extract_tool_use_
failed` (6306), `_is_http_failure` (8703), `_voice_transcribe_error_
message` (8849), plus 5 nested closures: `KoganeWindow._add_
interrupted_meta` (11574), `_fire_voice_transcription.on_error`
(12024), `_fire_title_request.on_title_error` (12668), `_fire_summary_
request.on_summary_error` (12802), `_on_error` (12818) — the last
three are the same "background job failed, show an honest message"
shape duplicated per job type, same cluster as duplication group 5.

## Phase C worklist (ranked by evidence strength + blast radius)

1. Delete `_spotify_artist_info` + `_spotify_artist_albums` (cite
   commit `6f359f8`), `IconButton._size`/`_MicGlyph._size` (dead
   attribute lines), `KoganeWindow._msg_container` (dead attribute
   line) — all confirmed, all trivial, lowest risk.
2. Wire `_normalize_stream_text` into `_stream_chat_round` — fixes a
   real, still-open bug; not a deletion.
3. One `_pop_tag(marker, text)` helper replacing all 6 `_pop_*_tag`
   functions.
4. One parametrized fabrication guard replacing `_detect_calendar_
   fabrication` / `_detect_music_fabrication`.
5. One parametrized fastpath dispatcher replacing the 4-5 near-
   identical `KoganeWindow._dispatch_*_fastpath` methods — highest
   line-count payoff, also the highest risk (touches the GUI dispatch
   surface directly) — do this one with the most test coverage around
   it.
6. One shared retry/backoff primitive for the 24-function retry
   surface — biggest count, but spans 4 different subsystems
   (chat-fallback, vision-fallback, Spotify, launch-verification) with
   real behavioral differences (different backoff schedules/timeouts
   per subsystem, confirmed by reading, not assumed) — needs a
   careful read of all 24 before designing one shared shape, likely
   the largest single C-phase ticket.
7. Small DB CRUD helper consolidation (`db_delete_*`, `db_update_
   conversation_*`, `db_list_*`) — mechanical, low risk.
8. Background-job `_cleanup_job`/`on_*_error` closure consolidation —
   tied to #5's dispatcher work; likely falls out naturally once that
   lands rather than needing its own separate pass.

Nothing above was changed this session — measurement and a worklist
only. `py run_tests.py`: 66/66, unchanged.
