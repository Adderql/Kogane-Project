# KOGANE — CHANGELOG

One line per commit, newest first: `BUILD_TAG` · short hash · what shipped.
Prepend new entries here on every commit going forward — don't wait for a
backfill session to catch up again.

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
- **v9.93** · `8ad3678` · Generalized decision gate (`_uncertainty_gate`,
  lifted from `set_reminder`'s own pattern) reused by `open_app`,
  `start_call`, and `compose_email`; a semantic resolver bridges a renamed/
  rebranded query to its real target (`fifa` -> `EA SPORTS FC 26`) with
  output validated against the real inventory list; a learned-alias cache
  so a confirmed resolution is never re-asked; numbered-key picker
  selection on the existing clarify-chip widget.
