# Hand-edited whitelist for `vulture kogane.py vulture_whitelist.py`.
#
# Generated from `vulture kogane.py --make-whitelist` (M3, 2026-07-28),
# then trimmed by hand: every line below was individually read in
# context and confirmed a genuine false positive — dynamic dispatch
# vulture's import-graph analysis can't see (a third-party library
# reading an object attribute it owns, a Qt property referenced only
# by name-string, a fixed callback signature a library calls into) or
# a PyQt reference-holding pattern (kept alive to block premature GC,
# never meant to be read back).
#
# Deliberately NOT included here — these were the same raw vulture
# output but read as REAL findings, not false positives; whitelisting
# them would hide the finding instead of just quieting the noise:
#   _spotify_artist_info, _spotify_artist_albums  (dead — superseded by
#       _retrieve_entity_sources, see docs/refactor_baseline.md M2)
#   _normalize_stream_text  (dead — specced but never wired in; a real
#       bug fix is pending, not a delete — see M2)
#   IconButton._size, _MicGlyph._size  (dead attribute — paintEvent
#       uses self.width()/height() instead, confirmed by reading both)
#   KoganeWindow._msg_container  (dead attribute — kogane_backup.py
#       shows a since-removed .adjustSize() was its only reader)
# See docs/refactor_baseline.md's M3 section for the full triage.

# ── Outlook COM object properties (win32com appointment item) ─────────
# Set on a live COM object; Outlook itself reads them on .Save() — no
# Python code ever reads these back, by design.
_.AllDayEvent        # kogane.py:2518
_.RecurrenceType      # kogane.py:2520
_.ReminderSet         # kogane.py:2521

# ── python-docx Run object properties ─────────────────────────────────
# Same shape: set on a library-owned object, read internally by
# python-docx's own save/render logic, never by our code.
_.bold                # kogane.py:5334
_.italic               # kogane.py:5336

# ── ctypes.Structure field ─────────────────────────────────────────────
# _MONITORINFO.cbSize is read by the Win32 GetMonitorInfoW C call, not
# by any Python statement.
_.cbSize              # kogane.py:8970

# ── Fixed third-party callback signatures ─────────────────────────────
# sounddevice's InputStream calls this callback with exactly this
# 4-arg shape; frames/time_info are part of the required signature,
# unused by our own logic.
frames                # kogane.py:8804 (sounddevice InputStream callback)
time_info             # kogane.py:8804 (sounddevice InputStream callback)

# Qt's clicked/toggled signal passes a bool "checked" state by
# convention; these lambdas only need the closed-over loop variable.
checked               # kogane.py:9574 (QPushButton.clicked lambda)
checked               # kogane.py:9774 (QPushButton.clicked lambda)

# ── Qt properties referenced only by b"name" string ───────────────────
# QPropertyAnimation targets a pyqtProperty by name-string
# (QPropertyAnimation(obj, b"dimAlpha")), which vulture's static
# analysis can't connect back to the property descriptor.
dimAlpha              # kogane.py:9186 (RegionSelector, animated via b"dimAlpha")
offset                # kogane.py:9608 (_SlideInRow, animated via b"offset")
revealed_height       # kogane.py:9854 (UndoToast, animated via b"revealed_height")

# ── PyQt GC-anchor attributes ──────────────────────────────────────────
# PyQt does not keep its own Python reference to a running
# QPropertyAnimation/QAnimationGroup/QThread once .start() returns —
# without an instance attribute holding it, Python's GC can (and does,
# intermittently) collect it mid-flight and silently kill the
# animation/thread. These are assigned and deliberately never read
# back; that's the whole point of the pattern.
_._anim                 # kogane.py:9198  (RegionSelector._anim)
_._anim                 # kogane.py:10475 (KoganeSpeechBubble._anim, init to None)
_._anim                 # kogane.py:10596 (KoganeSpeechBubble._anim, show_extracted)
_._anim                 # kogane.py:10630 (KoganeSpeechBubble._anim, retract)
_._send_scale_anim      # kogane.py:10678 (KoganeWindow._send_scale_anim, init)
_._send_scale_anim      # kogane.py:12110 (KoganeWindow._send_scale_anim, set)
_._entrance_anim        # kogane.py:11376 (KoganeWindow._entrance_anim)
_._open_anim            # kogane.py:11455 (KoganeWindow._open_anim)
_._close_anim           # kogane.py:11476 (KoganeWindow._close_anim)
_._worker               # kogane.py:10671 (KoganeWindow._worker, init to None)
_._worker               # kogane.py:11188 (KoganeWindow._worker, set)
_._worker               # kogane.py:11200 (KoganeWindow._worker, cleared)
_._model_check_job      # kogane.py:11666 (KoganeWindow._model_check_job, (thread, worker) tuple)

# ── http.server.BaseHTTPRequestHandler framework overrides ────────────
# Called by the stdlib HTTP server dispatch on a real request to the
# one-shot local Spotify OAuth redirect listener, never by our code.
_.do_GET              # kogane.py:5589 (_SpotifyCallbackHandler)
_.log_message          # kogane.py:5602 (_SpotifyCallbackHandler)

# ── Qt event overrides not already covered by pyproject.toml's
# [tool.vulture] ignore_names (that list is by NAME across the whole
# file; mouseMoveEvent needed an explicit whitelist entry too because
# a bare name in ignore_names still requires this file to exist for
# `vulture kogane.py vulture_whitelist.py` to pick it up as a second
# positional argument in CI, per vulture's own docs) ──────────────────
_.mouseMoveEvent       # kogane.py:9220 (RegionSelector — Qt calls this on drag)

# ── QAbstractNativeEventFilter override ───────────────────────────────
# Installed via app.installNativeEventFilter(...) (kogane.py:13049);
# Qt's native event loop calls this on every native Windows message,
# not our own code. CLAUDE.md rule 6's native-hotkey mechanism.
_.nativeEventFilter    # kogane.py:13036 (_HotkeyFilter)
