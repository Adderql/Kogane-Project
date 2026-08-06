# KOGANE — PENDING QUEUE (see docs/CHANGELOG.md for what has already shipped)

## Found in real use (Stage G) — takes priority

Surfaced by actually using Kogane, not by re-reading old tickets. Newest
first.

1. ClarifyChoice picker widget + structural ambiguous-result trigger.
2. Spotify match verification ("play lala with ckay" played BODY (danz);
   needs field-scoped query, syllable normalisation, match verification).
3. YouTube livestream + "latest" resolution (/live redirect, RSS
   fallback, Data API only for unknown channels).
4. M365 recent-file access via Office registry MRU, plus xlsx creation.
5. Template-driven document/deck generation (docx/pdf/xlsx/pptx; local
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
2. Runbook 5.1 full regression.
3. V1 from docs/parity_workflow.md — native-resolution tiling. The real
   screen-reading gap.
4. Then X2, X5, X4 as appetite allows.
5. docs/refactor_workflow.md Phase M when the queue is clear.

# CUT PERMANENTLY
Phase SY (system settings), Phase AS (in-app search and calls), the
browser agent, animation AN1-AN3, Whisper voice. Each adds surface area
that generates bugs without making Kogane excellent at what it is for.
