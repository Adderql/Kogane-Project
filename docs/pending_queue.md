# KOGANE — PENDING QUEUE (as of v9.84)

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

## Planned (9 existing items)

### Nine prompts, in priority order. Run one per session.

Every prompt: report the PRE-CHECK before changing code, verify, commit,
bump BUILD_TAG, and never let the test count drop.

Priority reasoning: 1 and 2 are systematic (they misfire on ordinary
typing), 3 is the standing design priority, 4 crashes rather than
degrades, 5-9 are contained.

---

## 1 — TYPO TOLERANCE, COMPLAINTS, AND NOTES

Read CLAUDE.md first. THREE BUGS FROM ONE TURN.
Evidence: "make a note on notepad to my buisness to keep track" ->
Kogane asked for content instead of writing it, then researched what a
"business note" IS (promissory contracts, study summaries), then said
"Opened notepad." with nothing written; the follow-up complaint "didnt
past eit" was routed to GROUNDING and answered "I couldn't find
reliable information on didnt past eit."

1. TYPO TOLERANCE IN GROUNDING DETECTION (the systematic fix). The
   detector treats any token absent from COMMON_WORDS as a candidate
   entity, so typos ("buisness", "didnt", "eit", "seatshirt", "osng")
   fire it constantly. Before a token counts as an entity candidate,
   check difflib.get_close_matches against COMMON_WORDS at cutoff 0.8 —
   a near-match is a TYPO, not an entity. Log
   "[Kogane] grounding check: none (reason=typo '<token>' ~ '<word>')".
2. COMPLAINTS AND FEEDBACK NEVER GROUND: a message under 8 words
   matching (didnt|didn't|doesnt|doesn't|not working|nothing happened|
   failed|wrong|still|try again|it broke|no it) is feedback about the
   PREVIOUS turn, not a question. Route it to the model with the last
   turn's context so it can respond to the actual complaint, and never
   to grounding or site-search.
3. NOTES GO IN A FILE, NOT A BLANK APP: "make a note (on notepad|in
   notepad)? (about|on|to|for) <topic>" routes to create_document with
   format=txt — Kogane WRITES the content, saves it, and opens it.
   Never open_app('notepad') for a note request, since Kogane cannot
   type into another app's window.
   - Content: if the player supplied it, use it. If the request names a
     topic only, write a short useful starter note for THAT topic
     (headings the player can fill in), do not research what the phrase
     means and do not ask first.
   - DISPLAY: "Wrote business-notes.txt and opened it." only after the
     file verifiably exists.
4. Do NOT claim an action is done when only its container opened —
   "Opened notepad." is never a valid completion for a note request.

VERIFY: "make a note on notepad about my business to keep track" -> a
.txt is written with usable starter content and opens with it visible,
one short bubble, no question first; "didnt past eit" -> responds to
the complaint, zero grounding attempt logged; "whos asake" -> still
grounds correctly (typo tolerance must not break real entity lookups);
"tell me about buisness" (typo'd real topic) -> still grounds.
py run_tests.py PASS (typo-vs-entity table >=12 cases incl. all the
real typos above, complaint-routing test, note-routing test).
Commit. Bump BUILD_TAG.

---

## 2 — PENDING-INTENT STATE + DETECTION EXCLUSIONS

Read CLAUDE.md first. Evidence: "open an email to leah" -> Kogane asked
"I need the full email address for Leah so I can open a draft." -> the
player replied "leah.bernick@georgebrown.ca" -> Kogane ran GROUNDING on
it and answered "I couldn't find reliable information on leah bernick
georgebrown ca." The email flow was abandoned entirely.

1. DETECTION EXCLUSIONS (immediate): the grounding classifier must
   NEVER fire when the message
   - contains an email address, URL, phone number, file path, or is
     mostly punctuation/identifiers
   - is answering a pending question (see 2)
   Log the skip reason as usual.
2. PENDING INTENT SLOT (the structural fix). Add a single-slot
   conversational state: PendingIntent {tool, args_so_far,
   awaiting_param, prompt_text, created_at}.
   - Set it whenever a tool returns the need_param contract OR the
     model's reply asks for one specific missing detail to complete an
     action it already started. Detect the latter data-level: the last
     turn called a tool that failed for a missing argument, or the
     reply matches (I need|what is|give me|which) .{0,40}
     (email|address|number|time|date|name|title) and ends in a question
     mark with a tool in flight.
   - The NEXT player message is treated as the answer: fill
     awaiting_param, re-invoke the tool with args_so_far, skip all
     other routing (grounding, site-search, music).
   - Expire after 3 turns or on an explicit topic change. On expiry,
     drop it silently.
   - Log "[Kogane] pending intent: <tool>.<param> filled with
     '<value>'" and "[Kogane] pending intent expired".
3. CONTACT LOOKUP FIRST (so the question is rarely needed at all):
   compose_email resolves a bare name against the contacts table before
   asking. "email leah" with Leah saved -> drafts straight away. Not
   found -> ask AND, once the player supplies the address, offer to
   save it. Only save a real supplied value, never invented.
4. This is the same failure family as the gate carry-over fix — a
   confirmation or answer inheriting the previous turn's context.
   Reuse that mechanism where it fits rather than building a parallel
   one; report which you used.

VERIFY: "open an email to leah" -> asks -> reply with the address ->
the draft opens with it filled, no grounding attempt logged; the
address is offered for saving; repeat "email leah" -> drafts with no
question; "remind me in 20" -> "minutes" fills the pending param;
send an unrelated message mid-pending -> pending expires cleanly, no
misrouting. py run_tests.py PASS (detection-exclusion table incl.
emails/URLs/paths, pending-fill test, expiry test). Commit. Bump
BUILD_TAG.

---

## 3 — BREVITY BY DEFAULT

Read CLAUDE.md first. Evidence: a snip of "6 / 2(1+2) =" with "solve"
produced a scene description ("presented as a challenge against a white
background with rounded corners"), then "What would you like assistance
with?", then the answer. The useful content was two lines.

1. VISION: ANSWER, DON'T DESCRIBE. When a capture contains a question,
   equation, code, or error AND the player asked something (or said
   solve/fix/explain), reply with the ANSWER only. No scene
   description, no "this image displays", no asking what they want.
   Scene description happens only for a bare snip with no question.
2. LENGTH BUDGET BY TURN TYPE (data-level, enforced via max_tokens at
   request build):
   - action confirmations, math, factual lookups, simple questions: 250
   - vision answers: 350
   - grounded entity answers: 600
   - explicit "explain in detail" / I3-escalated turns: 800
   Log the budget chosen alongside the existing telemetry.
3. FILLER STRIP (post-generation sanitizer, same pipeline as the
   fabrication strip). Remove:
   - opener scaffolding: "This image (shows|displays|depicts|is)...",
     "I can see that...", "Here is/Here's...", "Sure,", "Certainly,"
   - trailing offers: "Let me know if you need anything else.",
     "What would you like assistance with?", "Feel free to ask.",
     "I'm here to help."
   - restating the player's question before answering
   Log each strip. If stripping empties the reply, keep the original.
4. PERSONA: "Answer in as few words as the question needs. Lead with
   the answer, never with description or preamble. Add context only
   when it changes what the player should do. Never end by offering
   further help — they know how to ask."
5. DO NOT shorten: error messages (cause plus next step stays), honest
   not-found replies, or grounded answers with their Sources line.

VERIFY: snip the math puzzle + "solve" -> answer within two lines, no
description, no closing offer; "play burna boy" -> one line;
"whos asake" -> grounded answer still complete with sources;
"explain why OSPF elects a DR in detail" -> still full length.
py run_tests.py PASS (filler-strip table, budget-by-turn-type test).
Commit. Bump BUILD_TAG.

---

## 4 — VISION EMPTY-CONTENT CRASH

Read CLAUDE.md first. Evidence: AttributeError 'NoneType' has no
attribute 'strip' at _groq_vision -> r.choices[0].message.content.strip().
The call SUCCEEDED at HTTP level ("attempt 1:
google/gemini-3-flash-preview ok 2410ms"), so the fallback chain never
advanced. Occurs on the multi-turn FOLLOW-UP path (8 messages,
"vision: follow-up (2 turns)"), not the fresh-snip path.

1. NONE-GUARD (never crash): treat content that is None, empty, or
   whitespace as a FAILED attempt, not a success. Log
   "[Kogane] vision: empty content from <model> (finish_reason=<fr>,
   usage=<tokens>)" including finish_reason and the usage block.
2. FALLBACK ON EMPTY: an empty-content attempt advances the fallback
   chain exactly like a 4xx/5xx, and the "ok <ms>" log line must not
   claim success for it.
3. ROOT CAUSE — REASONING BUDGET: Gemini 3 Flash is a thinking model.
   Report what max_tokens vision calls currently use. If it is the chat
   default, raise it for vision (1200) and, via OpenRouter, either
   disable or cap reasoning for vision calls — transcription does not
   need thinking. Verify the exact parameter shape and log what was
   sent.
4. CONTENT IN THE WRONG FIELD: if content is None but a reasoning /
   reasoning_details field holds text, log that fact — it changes the
   fix from "budget" to "field extraction".
5. LAST-RESORT HONESTY: all three chain stages returning empty ->
   the honest error copy, never a crash and never a blank bubble.

VERIFY: reproduce the exact sequence (snip, then two follow-up
questions about the capture) -> answers correctly with no traceback;
terminal shows finish_reason and usage on any empty attempt; force
empty content from the primary (mock) -> chain advances to
gemini-2.5-flash and answers. py run_tests.py PASS (None-content
guard test, empty-advances-fallback test). Commit. Bump BUILD_TAG.

---

## 5 — COMPOUND COMMANDS DROPPED BY SHORT-CIRCUIT

Read CLAUDE.md first. Evidence: "open my notepad and add my details" ->
log shows "tool call: open_app" then "short-circuit: open_app" then the
turn ended. Only the first clause ran. gpt-oss does not support parallel
tool calls, so a single round can only perform one action, and the
short-circuit removes the round that would have performed the second.

1. COMPOUND DETECTION (data-level, before the short-circuit decision):
   a message is COMPOUND when it joins two action intents with
   and|then|also|after that|plus|& , or contains two or more imperative
   verbs from the tool-verb set (open|play|search|write|add|create|
   send|remind|set|queue|call|draft|read|snip). Log
   "[Kogane] compound request: <n> intents detected".
2. SHORT-CIRCUIT GUARD: never short-circuit a COMPOUND turn. Run the
   tool, append its result, and continue the tool loop so the model can
   issue the next call. Add a cap of 4 tool calls per turn.
3. PROGRESS HONESTY: the final reply states what was and was NOT done.
   If the loop hits the cap or a later step fails, say which part
   completed: "Opened Notepad. I couldn't add the details because I
   can't type into another app's window."
4. THE SPECIFIC CASE: Kogane cannot type into another application, so
   "open notepad and add X" must route to create_document (write the
   content, save, open it) rather than open_app plus nothing.
5. Single-action turns keep short-circuiting unchanged.

VERIFY: "open my notepad and add my details" -> ONE file written with
the details and opened, no bare open_app, one short bubble; "play
burna boy" -> still short-circuits (log proves it); "set a reminder in
10 minutes and open spotify" -> both happen; a compound where the
second step fails -> reply names what completed and what did not.
py run_tests.py PASS (compound-detection table >=10 cases, short-
circuit-guard test, cap test). Commit. Bump BUILD_TAG.

---

## 6 — TYPED FACTS + "ABOUT ME" RESOLUTION

Read CLAUDE.md first. Evidence: "write my details inside" produced:
  Name: D
  Dentist appointment: September 3rd
  Preferred name: D
Three problems: "Name: D" is a leftover from a 'call me D' regression
test, a one-off appointment was treated as an identity detail, and
Name/Preferred name duplicate each other. The facts table has no fact
types, so selection is arbitrary.

1. FACT TYPES: add a `kind` column to the facts table:
   identity   (name, role, school, program, location, contact)
   preference (likes, habits, how the player wants things done)
   event      (dated: appointments, deadlines, exams)
   task       (things to do)
   transient  (short-lived state)
   Classify on write with a cheap rule set. Backfill existing rows with
   the same rules and print the resulting counts for review.
2. "MY DETAILS" / "ABOUT ME" resolves to identity + preference facts
   ONLY, ordered identity first. Never events, tasks, or transient
   state. Log which kinds were selected and how many.
3. DEDUPE ON WRITE: before inserting, compare against existing facts of
   the same kind (normalised, difflib cutoff 0.85). A near-duplicate
   UPDATES the existing fact instead of adding a second.
4. EVENT STALENESS: an event fact whose date has passed is excluded
   from selection (kept, marked past). Log the exclusion count.
5. FACT REVIEW: new fast-path phrase "what do you know about me" lists
   stored facts grouped by kind with an index; "forget fact <n>"
   removes one. This is how test artifacts like 'Name: D' get cleaned
   without DB surgery.
6. Keep remember_fact/forget_fact working; this adds typing and
   selection, it does not replace them.

VERIFY: "what do you know about me" -> grouped list, and 'Name: D'
visible so it can be removed; remove it; "write my details in a note"
-> the file contains identity and preference facts only, no dentist
appointment, no duplicates; store "I prefer dark mode" then store it
again worded differently -> one fact, updated not duplicated; a past-
dated event -> excluded from details but still listed under events.
py run_tests.py PASS (classification table, dedupe test, staleness
test, selection-by-kind test). Commit. Bump BUILD_TAG.

---

## 7 — VISION: TRANSCRIBE INTERNALLY, DON'T DISPLAY IT

Read CLAUDE.md first. Evidence: snipping a block of text produced the
text read back plus "The provided screenshot contains a text-based
recommendation..." — the player wanted a response ABOUT the content,
not a description of it.

1. Transcription stays in the model's REASONING, not the reply. Change
   the vision prompt: "Read all text in the image silently and use it
   to answer. Do not transcribe it back, do not describe the image, do
   not say what the screenshot contains. Respond to the CONTENT as if
   the player had typed it."
2. TRANSCRIPTION ON REQUEST ONLY: show the text verbatim only when the
   player asks (transcribe|what does this say|read this|copy this text|
   ocr).
3. BARE SNIP, NO QUESTION: one short line of what it is plus the useful
   response, never a scene description. A snipped question gets
   answered. A snipped error gets diagnosed. A snipped article gets its
   point.
4. Math and code keep working: the deterministic math path still needs
   the expression, so extract it internally and show only the answer.
5. Brevity budgets and the filler strip apply.

VERIFY: snip a block of advice -> a direct response to the advice, no
transcription, no description; snip "6 / 2(1+2) =" -> the answer with
the ambiguity note, no read-back; snip an error dialog -> the cause and
fix; "transcribe this" on a text snip -> verbatim text.
py run_tests.py PASS (display-vs-internal transcription test).
Commit. Bump BUILD_TAG.

---

## 8 — VISION PEOPLE POLICY

Read CLAUDE.md first. Evidence: a snip of a Google results page
produced "This image is a head-and-shoulders portrait of a Black man
with a distinctive wide neck, wearing a dark blazer and a silver chain"
— race plus a personal physical judgment, neither requested. The
follow-up "who is he" is a facial-identification request.

1. VISION PROMPT — describe the SCREEN, not the person. Append: "When
   an image contains people, do not describe race, ethnicity, body
   shape, attractiveness, or other personal physical characteristics
   unless the player explicitly asks about appearance for a stated
   practical reason. Describe what is on screen: the application, the
   page, the text, the layout. Clothing and setting are fine when
   relevant to identifying the context."
2. NO FACIAL IDENTIFICATION (deliberate scope line): Kogane never
   attempts to identify a person from their face. If asked who someone
   in an image is:
   a. If a NAME is readable in the captured text (page titles,
      captions, search results, sidebars), use that name and route it
      to the normal grounding path. Log "[Kogane] vision: name from
      on-screen text ='<name>'".
   b. If no name is readable: "I don't identify people from photos. If
      you tell me who it is, I can look them up." Never guess from
      appearance.
3. Grounding remains the answer path — a name read off the screen goes
   through the same multi-source pipeline.
4. Add both rules to the README's deliberately-excluded section
   alongside unsandboxed control and payment automation.

VERIFY: snip a search page with a person -> description names the page,
the search term, and the visible result text, with no racial or body
description; "who is he" -> resolves the name from on-screen text and
returns a grounded sourced answer; snip a photo with NO name visible ->
the honest decline, no guess. py run_tests.py PASS (mocked reply
containing a racial descriptor -> flagged; name-extraction test).
Commit. Bump BUILD_TAG.

---

## 9 — REVERSE IMAGE SEARCH FOR "WHO IS THIS"

Read CLAUDE.md first. Evidence: a face-only snip plus "who is he"
cannot be answered by the vision model (Gemini declines to identify
people and describes them instead), and guessing from appearance is the
highest-fabrication-risk output there is. Route to actual image
matching instead.

1. NEW TOOL identify_capture(): available when a capture is retained.
   Copies the current capture image to the Windows clipboard
   (QApplication.clipboard().setImage) and opens
   https://lens.google.com/ in the browser, launch-verified.
   DISPLAY: "Copied the capture and opened Google Lens. Press Ctrl+V
   there to find the source." (ASSISTED tier.)
2. TRIGGER: "who is this/he/she", "what is this", "identify this",
   "find the source" while a capture is held. Runs INSTEAD of a vision
   call, not after one.
3. CHAIN TO GROUNDING: after the player reports a name back, that name
   goes through the normal grounding pipeline for a sourced answer.
4. If no capture is held: "Snip something first and I'll look it up."
5. Keep the no-facial-identification rule in the vision prompt — this
   tool is the honest alternative.

VERIFY: snip a face -> "who is he" -> Lens opens with the image on the
clipboard, pasting finds the person; no vision guess is made; naming
them afterward produces a grounded sourced answer; no capture held ->
honest prompt to snip. py run_tests.py PASS (clipboard-image test,
trigger-routing test). Commit. Bump BUILD_TAG.

---

# AFTER THESE NINE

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
