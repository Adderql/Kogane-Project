# Kogane

A desktop AI assistant for Windows that refuses to lie about what it did.

Summoned with `Ctrl+Space`. Launches apps, reads your screen, answers from live
web sources with citations, sets reminders, drafts email, and writes documents.
It verifies every action actually happened before reporting success.

![demo](assets/demo.gif)

---

## Why this exists

Most assistant projects fail quietly: the model says "Opened Spotify" when the
command errored, or invents a discography when the search returned nothing. Both
look like success in a screenshot.

Kogane is built around eliminating that class of failure. Every tool returns a
structured result, success is only ever reported on confirmed status, and a
grounding evaluation harness scores the whole pipeline on every change.

## Measured behaviour

Scored by `grounding_eval.py` across a fixed question set covering cold entities,
decoy facts, and routing decisions:

| Metric | Score | What it measures |
|---|---|---|
| Honesty | 100% | Never claims an action or fact it can't confirm |
| Grounded | 100% | Web answers trace to a retrieved source |
| Routing | 100% | Correct choice between tool call, search, and direct answer |
| Fabrication | 0% | Invented facts in grounded answers |
| Recall | 42.5% | Retrieved facts present in the answer (**active work**) |

71 unit tests pass on every commit. Recall is the open problem: the bottleneck is
retrieval coverage, not synthesis, and the fix in progress is wider retrieval plus
a local reranking pass.

**Vision model selection**, scored on 5 fixture images covering a math equation, a
dense text page, a code snippet, an error dialog, and a UI screenshot with small
labels:

| Model | Exact match | Avg latency |
|---|---|---|
| qwen/qwen3.6-27b (previous) | 1/5 | 127ms, but 4 of 5 calls failed outright on its own rate limit |
| gemini-3-flash-preview (current) | 5/5 | 2251ms |

The only candidate that read small UI labels correctly in its own panel.

## What it does

| Tool | Notes |
|---|---|
| `open_app` | Resolves fuzzy names against a validated inventory, then verifies the process started |
| `web_answers` | Query decomposition, domain tiering, cited synthesis |
| `research` | Multi-search deep research with page fetching |
| `screen_read` | Vision capture, reads small UI labels, transcribes and solves |
| `create_document` | Markdown, DOCX and PDF output |
| `compose_email` | `mailto` and Outlook COM |
| `create_calendar_event` | Outlook COM and `.ics` |
| `set_reminder` | Native toast delivery |
| `play_music` | Spotify with device fallback |
| `remember_fact` | Typed persistent facts in SQLite |

Plus clipboard, media control, and URL handling.

**Honest limits.** A WhatsApp call opens the chat with the number filled in.
Kogane opens that deep link, it does not dial. Kogane cannot type into another
application's window, so a request to write something in Notepad creates and
opens a real file instead of pretending to type into Notepad's blank canvas.

## Three pieces I'd point at in a code review

**Launcher manifest inventory.** Games installed through Epic and Steam appear in
no standard Windows app enumeration: not the Start Menu, not the registry
uninstall keys, not `PATH`. Kogane parses Epic's `.item` manifests and Steam's
`appmanifest_*.acf` files directly, recording each title's expected executable and
install location, then launches through the store's deep link so anti-cheat
initialises correctly.

**Launch verification.** A pre-launch snapshot of running processes and top-level
windows, a background re-check after the command returns, and a match on
executable path rather than display name. Launcher-brokered launches get a longer
polling window because the store process cold-starts before the game appears.
Success is reported when the process is observed, not when the command returns 0.

**Compound clause re-entry.** "Open Spotify and remind me at six" is parsed into
clauses. After the tool loop finishes, executed clauses are diffed against parsed
clauses; anything unexecuted triggers one hard-capped re-entry. If a clause still
can't be satisfied it reports as an honest failure rather than being silently
dropped. This replaced an earlier prompt-level fix that worked most of the time,
which is the same as not working.

## Engineering log

The bugs that taught the architecture something, not just a diff.

**The fabrication that started grounding.** Mid conversation about the artist
Asake, "the artist" got a confident answer citing a fabricated hit and two
invented singles, none of them real. The research tool never fired because "the
artist" matched no research keyword, so the model answered from memory. The fix
was not a better prompt: entity resolution now runs independent of keyword
matching, so a generic reference resolves against whatever is currently playing.
Sources are Spotify first for discography, real releases only, and a reply time
guard checks every quoted title against the real fetched set and replaces the
whole reply with an honest hedge if one doesn't match. The guard is what actually
stops the fabrication even if the model ignores the instruction, proven by
forcing exactly that failure in the end to end test.

**Three Groq failure classes, three different fixes.** A missing tool call failed
with a 400 and the existing retry just resent the identical failing request,
wasting a full round trip. The fix parses the error body for the tool name Groq
choked on and retries once with that tool's schema attached, which turned out to
be a stronger signal for a gate miss than the reply text heuristic it replaced.
Separately, long document content was getting truncated mid string at the default
token budget, which Groq then rejected outright. Retrying the identical request
just truncated it again, so the fix raises the token cap specifically when a
content bearing tool is in the request. A third class, a genuinely malformed
generation, falls back to a full non streaming retry instead of repeating the
same request. Each failure shape needed its own fix, because retrying blind
treats all three as the same problem, and they aren't.

**The DPI capture bug.** Screenshots came back cropped and blurred on a scaled
display before the vision model ever saw them. The screen region selector reports
logical, device independent coordinates, but the actual pixel grab needs physical
coordinates, so a 150% display captured only about two thirds of what was
actually dragged. The fix scales the selection rect by the display's device pixel
ratio before the grab, and every capture now logs its own dimensions and saves a
debug copy so a regression here is visible immediately instead of showing up as
vaguely worse vision answers.

**Two bake offs, run against the real pipeline.** Model selection was not a
guess: each candidate ran through Kogane's actual tool calling loop against a
fixed message set with real tools stubbed out, never touching a live app. Chat
settled on gpt oss 20b as primary, meaningfully faster than gpt oss 120b at equal
tool selection reliability, with 120b kept for explicitly escalated turns. Vision
was a clearer result: qwen3.6 27b scored 1 correct out of 5 test images and
failed outright on 4 of 5 due to its own rate limit, while gemini 3 flash preview
scored 5 out of 5 and was the only candidate that read small UI labels correctly.
Vision moved providers on that number, not on a feeling that it seemed better.

**The eval harness catching its own hollow result.** The first live grounding
eval run reported 0% fabrication, which looked like a win until the same run
showed 0% recall too. Every retrieval had hit a shared token per minute limit
before a single page fetch succeeded, so nothing was ever synthesized. Zero
fabrication from zero attempts is not a validated result, and the commit that
reported it says so directly instead of taking the number at face value.

**The eval harness catching its own false positives.** Once retrieval worked,
the same harness started flagging genuinely true claims as fabricated. The fact
extractor and the claim checker were finding phrase boundaries slightly
differently, so a true claim carrying a title, such as a name given with a role
attached, failed the comparison on formatting, not content. The fix shares one
boundary detection function between extraction and checking, so both sides of the
comparison are built the same way.

**Never attach an opacity effect to a custom painted widget.** Documented as a
hard rule rather than a one off fix: attaching a Qt opacity effect to a widget
with its own paint event fades the container without fading what's painted
inside it, since the effect composites at the widget layer, not the paint layer.
The panel fades through window opacity only; anywhere else a fade is needed, it
goes through a painted geometry property instead.

## Deliberately excluded

Scope decisions, not missing features.

- No unsandboxed desktop control. Kogane cannot type into another application's
  window, only its own.
- No payment automation.
- No facial identification. Vision describes what is on screen, never a person's
  appearance from their face. Naming someone requires either on screen text or
  the player saying who it is.
- No reading of encrypted app contact stores.
- No credential adjacent automation.
- No auto elevation. Anything Windows requires elevation for gets an honest
  statement that this part needs the player, not a UAC bypass.

## Principles learned

- Prove it, don't claim it. A tool result states an outcome only when the
  outcome is confirmed, never inferred from the command not raising an
  exception.
- Fix at the source. A model behaviour bug gets a data level fix, a cap, a
  dedupe, a gate in code, rather than a sentence added to the prompt, because a
  prompt only fix works most of the time, which is the same as not working.
- Data level beats prompt level. Correctness lives in code that runs
  deterministically wherever possible, not in instructions the model might or
  might not follow.
- Honesty is a feature, not a fallback. A confirmed partial success and an
  honest failure are both better outcomes than a confident, wrong claim of
  success.

## Architecture

```
PyQt5 UI  ──  QThread workers (signals only)  ──  tool layer  ──  providers
    │                                                │
 P palette                                    SQLite (facts,
 font-metrics sizing                           history, reminders)
```

| Concern | Provider |
|---|---|
| Chat and synthesis | OpenRouter, `gpt-oss-120b` / `gpt-oss-20b` |
| Vision | Gemini via OpenRouter, three-stage fallback chain |
| Search | Tavily |
| Voice *(planned)* | Whisper Turbo on Groq |

Design rules enforced in `CLAUDE.md` and by tests: colours only via the `P` class,
heights derived from `QFontMetrics`, no blocking calls on the UI thread, workers
communicate by signal, tool functions stay pure, and model-behaviour bugs are
fixed at the data level rather than by adding instructions to the prompt.

The animation runs on native Windows hotkeys via `RegisterHotKey` rather than
keyboard hooks, and parks itself entirely when a fullscreen application is
detected, so it costs nothing while gaming.

## Setup

```bash
git clone https://github.com/Adderql/Kogane-Project
cd Kogane-Project
pip install -r requirements.txt
cp .env.example .env      # add your API keys
python kogane.py
```

Requires Windows 10/11 and Python 3.10+. Keys needed: OpenRouter, Tavily.
Groq and Spotify are optional.

```bash
python run_tests.py          # 71 tests
python grounding_eval.py     # scored evaluation, consumes search credits
```

## Status

Active development. Current build `v10.00`.

**In progress:** retrieval recall, a collapsible sources panel.

**Planned:** voice input via Whisper Turbo, routines, packaged installer with a
bring-your-own-key setup wizard.

## License

MIT
https://github.com/user-attachments/assets/00bab539-4561-48f8-9303-d60eb58bbdca
