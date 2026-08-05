Before proposing or implementing any work, read docs/CHANGELOG.md and
docs/pending_queue.md. Never re-implement something already listed there.

# KOGANE — PROJECT BRIEF (auto-loaded)
kogane.py is a working, tested build (v8.x). kogane_animation.py is a
library — NEVER modify it unless explicitly told.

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

Verification discipline: after ANY change run `py run_tests.py` AND
manually exercise the changed feature; report terminal evidence, not
claims. Bump BUILD_TAG (date suffix) on every change. Commit after
every verified change.
Workflow documents live in docs/. When told to run a section, read that
file and run ONLY the named section.