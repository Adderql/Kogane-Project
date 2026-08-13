# KOGANE — PENDING QUEUE (see docs/CHANGELOG.md for what has already shipped)

## Found in real use (Stage G) — takes priority

Surfaced by actually using Kogane, not by re-reading old tickets. Newest
first.

-2. SPOTIFY AUTO-RESUME IS INDISTINGUISHABLE FROM KOGANE'S OWN PLAYBACK
    (found while reconciling v10.10's own PRE-CHECK against a live
    report: the player heard a Burna Boy track play right after being
    told nothing started). When _spotify_ensure_active_device times out
    (no device registers within the 10s launch+poll budget), Kogane
    correctly reports that IT played nothing — _finish_play_item returns
    the honest no-device message before ever constructing a play call.
    But Spotify's own desktop client can resume the last track on
    launch independently of anything Kogane did, so the player hears
    music starting right after reading a failure, with no way to tell
    which of the two actually caused it. Consider wording that names the
    possibility ("Spotify opened but had no active device, so I didn't
    start anything — it may resume playback on its own"), and consider
    whether the post-launch verifier should report what IS playing (via
    GET /me/player) when it confirms it wasn't triggered by us — turning
    an ambiguous silence into an honest "that's not something I started"
    instead of leaving the player to guess.
-1. _clause_expected_tools SAME-VERB COARSENESS (found while reviewing
    v10.06.1's satisfaction rescue): two clauses sharing a verb ("open X
    and open Y") are conflated before the satisfaction rescue is even
    reached — both map to the same tool set, so if the FIRST clause's
    tool ran, the SECOND clause's primary expected-tool check already
    sees a non-empty intersection and calls it satisfied, regardless of
    whether it's actually a distinct, unattempted action. Worked around
    in test_clause_satisfied_by_result_rejects_partial_overlap by giving
    the second clause a different verb specifically so the primary
    check wouldn't mask what was being tested — the REAL same-verb case
    is still untested and probably still broken. Verify with "open
    spotify and open my spotify playlist doc".
0. UNBUDGETED CLARIFY ASKS — CLOSED v10.07 for both remaining callers:
   start_call's "which app" ask now routes through _uncertainty_gate
   (ClarifyChoice + budget) instead of an unconditional _request_clarify;
   site_search's "search for what?" ask (both call sites) stays free-text
   (no candidate list to offer) but now checks _clarify_budget_exhausted
   too, degrading to opening the site's homepage instead of asking a
   third time.
1. ClarifyChoice: wire the remaining ambiguous-result tools. The widget
   + structural trigger (ToolAmbiguous type, round-loop isinstance()
   check, ClarifyChoice picker, resolved-alias cache written only by a
   real pick) shipped with open_app's own _resolve_app_index tie as the
   one reference wiring; v10.07 generalized the resume beyond open_app
   and moved _uncertainty_gate itself onto ToolAmbiguous, so every
   caller of the shared gate (compose_email's contact ambiguity,
   start_call's contact AND app ambiguity, open_app's semantic second
   pass) now gets a real picker for free. play_music, play_video, and
   any other tool that currently GUESSES among multiple candidates
   (rather than asking via the shared gate) still need their own
   confidence rule + ToolAmbiguous return wired in from scratch.
2. CONFIRM/CLARIFY TAG-RELAY SUPPRESSION RISK (found while building
   ClarifyChoice): _pending_confirm and _pending_clarify's widgets
   ([CONFIRM:tool]/[NEED_PARAM:tool:param]) only render if the model
   echoes that literal bracket tag into its own final reply text — there
   is no code-level guarantee it does. A model paraphrase that drops the
   tag silently drops the widget with it. Worst case: send_email and
   delete_calendar_event, where the ConfirmBar is the ONLY safety gate on
   an irreversible action — if the tag doesn't survive, nothing ever
   prompts for confirmation and the tool's own "ask the player to
   confirm via on-screen buttons" text is all that's left standing
   between the model and an unconfirmed send/delete. Needs the same
   structural trigger ClarifyChoice now has (arm the pending state in
   code, render off that flag directly, never off a tag popped from
   model text) — see ToolAmbiguous's own note in kogane.py for the
   pattern to follow. More serious than the ambiguous-result gap this
   session actually fixed; not fixed here on purpose (kept the two
   changes separate) but should be picked up soon.
3. Spotify match verification ("play lala with ckay" played BODY (danz);
   needs field-scoped query, syllable normalisation, match verification).
4. YouTube livestream + "latest" resolution (/live redirect, RSS
   fallback, Data API only for unknown channels).
5. M365 recent-file access via Office registry MRU, plus xlsx creation.
6. Template-driven document/deck generation (docx/pdf/xlsx/pptx; local
   templates only, no scraping; render-verify deferred).

---

## Planned (1 remaining item)

Items 1-6 and 9 from the old nine-item list shipped between v9.81 and
v9.88 and are gone from this file — see docs/CHANGELOG.md for what each
one actually did. Items 7 and 8 were both VISION_PROMPT wording changes
in the same file, so they're merged below into one session instead of
two near-identical prompt-editing passes.

---

## VISION PROMPT: TRANSCRIBE-ON-REQUEST + PEOPLE POLICY EXCLUSIONS

Read CLAUDE.md first.

Evidence (transcribe-on-request): snipping a block of text produced the
text read back plus "The provided screenshot contains a text-based
recommendation..." — the player wanted a response ABOUT the content,
not a description of it.

Evidence (people policy): a snip of a Google results page produced
"This image is a head-and-shoulders portrait of a Black man with a
distinctive wide neck, wearing a dark blazer and a silver chain" — race
plus a personal physical judgment, neither requested. The follow-up
"who is he" is a facial-identification request.

1. TRANSCRIBE INTERNALLY, DON'T DISPLAY: "Read all text in the image
   silently and use it to answer. Do not transcribe it back, do not
   describe the image, do not say what the screenshot contains. Respond
   to the CONTENT as if the player had typed it." Verbatim transcription
   only on explicit request (transcribe|what does this say|read this|
   copy this text|ocr). A bare snip with no question gets one short
   line of what it is plus the useful response — never a scene
   description; a snipped article gets its point, not a summary of what
   it's a screenshot of. Math/code keep working — the deterministic
   math path still needs the expression, extracted internally.
2. PEOPLE POLICY: append to VISION_PROMPT — "When an image contains
   people, do not describe race, ethnicity, body shape, attractiveness,
   or other personal physical characteristics unless the player
   explicitly asks about appearance for a stated practical reason.
   Describe what is on screen: the application, the page, the text, the
   layout. Clothing and setting are fine when relevant to identifying
   the context." The existing no-facial-identification rule (already in
   VISION_PROMPT, see identify_capture) stays as-is; ADD: if a NAME is
   readable in the captured text (page titles, captions, search
   results, sidebars), use that name and route it to the normal
   grounding path — log "[Kogane] vision: name from on-screen text
   ='<name>'". No name readable -> the existing honest decline, never a
   guess from appearance.
3. Brevity budgets and the filler strip (already shipped, v9.86) apply
   to both.
4. Add both rules to the README's deliberately-excluded section
   alongside unsandboxed control and payment automation.

VERIFY: snip a block of advice -> a direct response to the advice, no
transcription, no description; "transcribe this" on a text snip ->
verbatim text; snip "6 / 2(1+2) =" -> the answer with the ambiguity
note, no read-back; snip a search page with a person -> description
names the page/search term/visible text, no racial or body description;
"who is he" -> resolves the name from on-screen text and returns a
grounded sourced answer; snip a photo with no name visible -> the
honest decline, no guess. py run_tests.py PASS (display-vs-internal
transcription test, racial-descriptor-flagged mock test, name-
extraction test). Commit. Bump BUILD_TAG.

---

# AFTER THIS

1. X1 from docs/parity_workflow.md — frontier model on escalated turns.
   Highest single intelligence gain in the project, roughly $4/month.
   EVIDENCE (v10.08 live pass, not fixed there — logged for X1's own
   item 4 CACHING to pick up): t_first_token=1864ms with cache 32/2967
   input tokens on a single request — near-zero prompt-cache hits.
2. Runbook 5.1 full regression.
3. V1 from docs/parity_workflow.md — native-resolution tiling. The real
   screen-reading gap.
4. Then X2, X5, X4 as appetite allows.
5. docs/refactor_workflow.md Phase M when the queue is clear.

# CUT PERMANENTLY
Phase SY (system settings), Phase AS (in-app search and calls), the
browser agent, animation AN1-AN3, Whisper voice. Each adds surface area
that generates bugs without making Kogane excellent at what it is for.
