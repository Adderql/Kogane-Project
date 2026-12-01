Before proposing or implementing any work, read docs/CHANGELOG.md and
docs/pending_queue.md. Never re-implement something already listed there.

## Token discipline
- Never read kogane.py whole. Search for the function first, then read
  only that section.
- Read only the top 30 lines of docs/CHANGELOG.md.
- During work, run only the tests for what you changed. Run the full
  suite once at the end. Report failures only, not passing output.
- New features go in their own module, not kogane.py. kogane.py only
  gets the wiring.
- Tickets live in docs/tickets/. When told "run docs/tickets/X.md",
  read that file and do only that ticket.

# KOGANE — PROJECT BRIEF (auto-loaded)

kogane.py is a working, tested build; see docs/CHANGELOG.md for the
current version. kogane_animation.py is a library — NEVER modify it
unless explicitly told.

Architecture rules (violating these reintroduces solved bugs):

1. NEVER attach QGraphicsOpacityEffect to the panel or any widget
   with a custom paintEvent. Panel fades via setWindowOpacity only.
2. All colors via the P palette class; all buttons via
   make_icon_button / pill_metrics / SendButton / IconButton. Radius
   always derives from height.
3. All control heights derive from QFontMetrics — never hardcoded.
4. Workers never touch widgets — signals only. QTimers only on the
   GUI thread.
5. Tool functions are pure (no widgets); UI side effects go through
   signals or result-string markers (e.g. [FILE:...]).
6. Hotkeys via native RegisterHotKey — never keyboard.add_hotkey
   hooks (game input lag). keyboard.send for fallback media keys ok.
7. Tool results state outcomes honestly; success wording only on
   confirmed success (e.g. Spotify 204). The model never claims an
   action without a confirming tool result.
8. Model-behavior bugs get DATA-LEVEL fixes (per-turn caps, dedupe,
   gates in code), never prompt-only fixes.
9. Every Spotify/network call checks HTTP status and logs failures
   loudly with status + body.
10. Secrets live in .env / *token.json — all gitignored, never
    hardcoded, never printed.
11. NO KEYWORD WHITELISTS ON CORRECTNESS PATHS. A list of recognized
    verbs, phrases, or aliases is always incomplete. Anything that
    decides whether work happens must be derived structurally
    (segmentation, counts, state) — never from matching a curated list.
    Extending the list is not a fix.
12. HEURISTICS FAIL SAFE. When a heuristic is wrong, the cost must be
    an extra round of work, never dropped work. Optimizations that end
    a turn early must be gated on the conservative signal, not the
    optimistic one.
13. CODE BUILDS THE URL. Search URLs, query strings, and API parameters
    for known destinations are constructed in code. Never accept a
    model-assembled URL for a site we know how to address. A system
    prompt instruction is not an implementation (see rule 8).
14. VERIFY THE RESULT AGAINST THE REQUEST. Extends rule 7 beyond
    actions: before reporting a match — a track, a video, a file, a
    search hit — compare it against what was asked for. A partial match
    is not a match. On no confident match, name the candidates and stop.
15. NO STRUCTURED OUTPUT ON TOOL CALLS. Never enable JSON-schema or
    grammar-constrained output on a request that also passes tools:
    schema constraints compile to token masks that make tool-call
    tokens unreachable, and the model silently stops calling tools.
    Validate parameters with Pydantic and retry with error feedback
    instead. Constrained decoding is permitted only on calls with no
    tools attached.
16. NO SCRAPING THIRD-PARTY CONTENT LIBRARIES. Templates, assets and
    media come from a local folder the user populated. Slidesgo,
    SlidesCarnival and similar have no API and their terms don't permit
    automated retrieval. Preserve any attribution a template carries.
17. PREFER NATIVE APIS OVER VISION. If UI Automation, a registry key, a
    manifest, or a COM interface can supply the information, use it. A
    model call to read what the OS already knows structurally is a
    latency and cost bug, not a feature.

Verification discipline: after ANY change run `py run_tests.py` AND
manually exercise the changed feature; report terminal evidence, not
claims. Bump BUILD_TAG (date suffix) on every change. Commit after
every verified change.

Workflow documents live in docs/. When told to run a section, read that
file and run ONLY the named section.