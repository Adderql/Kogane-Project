# KOGANE — MASTER RUN ORDER
## One command per line. Paste one, wait for verify, paste the next.
## Assumes docs/pending_queue.md, docs/parity_workflow.md, and
## docs/refactor_workflow.md are saved in the project's docs/ folder,
## and CLAUDE.md has the "workflow documents live in docs/" line.

Do not skip ahead. Do not paste two commands in one message. After each
one, check the VERIFY block actually passed before moving to the next
line — that discipline is what has kept the test count from ever
dropping.

---

## STAGE 1 — CLEAR THE PENDING QUEUE (9 sessions)

1.
Read CLAUDE.md first. Read docs/pending_queue.md and run ONLY section 1.
Do not touch any other section. Report the PRE-CHECK before changing code.

2.
Read CLAUDE.md first. Read docs/pending_queue.md and run ONLY section 2.
Do not touch any other section. Report the PRE-CHECK before changing code.

3.
Read CLAUDE.md first. Read docs/pending_queue.md and run ONLY section 3.
Do not touch any other section. Report the PRE-CHECK before changing code.

4.
Read CLAUDE.md first. Read docs/pending_queue.md and run ONLY section 4.
Do not touch any other section. Report the PRE-CHECK before changing code.

5.
Read CLAUDE.md first. Read docs/pending_queue.md and run ONLY section 5.
Do not touch any other section. Report the PRE-CHECK before changing code.

6.
Read CLAUDE.md first. Read docs/pending_queue.md and run ONLY section 6.
Do not touch any other section. Report the PRE-CHECK before changing code.

7.
Read CLAUDE.md first. Read docs/pending_queue.md and run ONLY section 7.
Do not touch any other section. Report the PRE-CHECK before changing code.

8.
Read CLAUDE.md first. Read docs/pending_queue.md and run ONLY section 8.
Do not touch any other section. Report the PRE-CHECK before changing code.

9.
Read CLAUDE.md first. Read docs/pending_queue.md and run ONLY section 9.
Do not touch any other section. Report the PRE-CHECK before changing code.

---

## STAGE 2 — INTELLIGENCE (1 session, highest value in the project)

10.
Read CLAUDE.md first. Read docs/parity_workflow.md and run ONLY
section X1. Do not touch any other section. Report the PRE-CHECK
before changing code.

---

## STAGE 3 — REGRESSION CHECK (not a docs section — the runbook 5.1
## checklist; given inline since it isn't stored in docs/)

11.
Read CLAUDE.md first. RUNBOOK 5.1 FULL REGRESSION. Report PASS/FAIL per
line with evidence, fix nothing unless it fails.
- Music: 'skip' x5, pause/play, 'play burna boy', 'play tems latest
  album', 'play afrobeats' (genre), 'queue free mind', volume down
- Tools: time, 1-min reminder (toast + fires), open notepad, 'open
  crunchyroll' (app index), 'search youtube for asake', '340 CAD in NGN'
- Grounding: 'whos asake' (sourced, no invented titles), 'who is
  <nonsense>' (honest not-found)
- Vision: snip a code block, snip Kogane's own panel (small labels),
  snip the math puzzle + solve (brevity check)
- Memory: 'remember X' -> restart -> recalled; 'what do you know about
  me' -> grouped by kind
- Files/comms: pdf with headings + sources, docx, draft email
  (pending-intent flow if address is missing), calendar event
- Identity: 'call me D' -> restart -> greeting uses it
- Stability: fullscreen game -> stealth hides icon -> returns; DPI 150%
  screenshot; 4000-char paste; terminal clean; py run_tests.py all PASS
- Stats: 'kogane stats' prints medians per turn type
VERIFY: paste the PASS/FAIL list. Commit any fixes separately per
failure. Bump BUILD_TAG.

---

## STAGE 4 — SCREEN READING (1 session, the real vision gap)

12.
Read CLAUDE.md first. Read docs/parity_workflow.md and run ONLY
section V1. Do not touch any other section. Report the PRE-CHECK
before changing code.

---

## STAGE 5 — AS APPETITE ALLOWS (any order from here, one at a time)

13. X2 — deep memory / history retrieval
Read CLAUDE.md first. Read docs/parity_workflow.md and run ONLY
section X2. Do not touch any other section. Report the PRE-CHECK
before changing code.

14. X5 — tool-failure self-correction
Read CLAUDE.md first. Read docs/parity_workflow.md and run ONLY
section X5. Do not touch any other section. Report the PRE-CHECK
before changing code.

15. X4 — grounded verifier pass
Read CLAUDE.md first. Read docs/parity_workflow.md and run ONLY
section X4. Do not touch any other section. Report the PRE-CHECK
before changing code.

16. V2 — whole-screen reading
Read CLAUDE.md first. Read docs/parity_workflow.md and run ONLY
section V2. Do not touch any other section. Report the PRE-CHECK
before changing code.

17. V3 — multi-capture memory
Read CLAUDE.md first. Read docs/parity_workflow.md and run ONLY
section V3. Do not touch any other section. Report the PRE-CHECK
before changing code.

18. V4 — structured extraction from screen
Read CLAUDE.md first. Read docs/parity_workflow.md and run ONLY
section V4. Do not touch any other section. Report the PRE-CHECK
before changing code.

19. X3 — plan-then-execute for multi-step tasks
Read CLAUDE.md first. Read docs/parity_workflow.md and run ONLY
section X3. Do not touch any other section. Report the PRE-CHECK
before changing code.

---

## STAGE 6 — REFACTOR (only once Stage 1-4 are clear; measure-only
## first, four sessions, change nothing until M is fully done)

20. M1 — baseline metrics + tooling setup
Read CLAUDE.md first. Read docs/refactor_workflow.md and run ONLY
section M1. Do not touch any other section. Report the PRE-CHECK
before changing code.

21. M2 — coverage map
Read CLAUDE.md first. Read docs/refactor_workflow.md and run ONLY
section M2. Do not touch any other section. Report the PRE-CHECK
before changing code.

22. M3 — dead code + duplication candidates
Read CLAUDE.md first. Read docs/refactor_workflow.md and run ONLY
section M3. Do not touch any other section. Report the PRE-CHECK
before changing code.

23. M4 — runtime profile
Read CLAUDE.md first. Read docs/refactor_workflow.md and run ONLY
section M4. Do not touch any other section. Report the PRE-CHECK
before changing code.

24. C1 — one sanitizer pipeline
Read CLAUDE.md first. Read docs/refactor_workflow.md and run ONLY
section C1. Do not touch any other section. Report the PRE-CHECK
before changing code.

25. C2 — one retry/fallback layer
Read CLAUDE.md first. Read docs/refactor_workflow.md and run ONLY
section C2. Do not touch any other section. Report the PRE-CHECK
before changing code.

26. C3 — one provider/client selection + one failure-wording source
Read CLAUDE.md first. Read docs/refactor_workflow.md and run ONLY
section C3. Do not touch any other section. Report the PRE-CHECK
before changing code.

27. C4 — delete confirmed dead code
Read CLAUDE.md first. Read docs/refactor_workflow.md and run ONLY
section C4. Do not touch any other section. Report the PRE-CHECK
before changing code.

28+. S1...S11 — module extraction, one per session, in the order
listed inside docs/refactor_workflow.md's Phase S (config, palette,
db, sanitize, providers, tools, grounding, workers, widgets, window,
entry point). Use the same "run ONLY section S<n>" phrasing.

Then P1, P2, P3 — performance, same phrasing, driven by M4's numbers.

---

## AFTER ALL OF THIS

README + demo GIF. Not before. You said you want Kogane's performance
settled first — this run order is the path to that being true.

## REMINDER — CUT PERMANENTLY, DO NOT BUILD

Phase SY (system settings), Phase AS (in-app search and calls), the
browser agent, animation AN1-AN3, Whisper voice. If a session ever
suggests one of these, decline it and stay on this list.
