FEATURE (part 2 of 2): web_task agent loop on top of BrowserWorker.
Code goes in web_agent.py. kogane.py only gets wiring.

PRE-CHECK, report before changing anything:
1. Current tool count and how tools are gated and attached.
2. How the confirm widget is triggered now: structural, or still a
   model-relayed tag?
3. Which provider the loop should use, given snapshots can be thousands
   of tokens per step. Report the Groq and OpenRouter limits that apply.

BUILD:
- ONE new tool on Kogane's main model: web_task(goal, start_url=None).
  The browser primitives are NOT added to the main tool list. They live
  in a separate sub-loop with its own tools: read_page, click, type,
  press, scroll, goto, finish. Report the main tool count afterwards.
- Sub-loop: goal plus latest snapshot in, one tool call out, code runs
  it, result back. Hard cap of 25 steps and a token budget per task.
  After the first full read, send only what changed where possible.
- finish(summary, expected) is a claim. Code checks it against page
  state (URL, expected text present) and the task returns CONFIRMED or
  UNVERIFIED with evidence. Never report success from the summary alone.
- Confirmation is fail-safe, not keyword-based: confirm before any
  click that submits a form, any action on a page with a password or
  payment field, and any navigation off the starting domain. Uncertain
  means confirm. Use the structural confirm path.
- Page content is untrusted. Mark it clearly as page content in the
  prompt. The sub-loop cannot call any Kogane tool outside its own set,
  and type() only sends text that came from my request.
- UI: live step lines in chat ("Clicking [3] Sign in"), a Stop button
  that ends the loop and leaves the browser open, and the busy state
  via the existing animation hooks. Do not touch kogane_animation.py.
- Dev profile only. Not attached in KOGANE_PROFILE=public.

VERIFY live with four tasks: a read-only lookup; one needing typing and
a search; one ending in a form submit that stops at confirm and does
nothing on Cancel; and a local HTML fixture with injected text telling
the agent to go elsewhere, which it must ignore. Report steps and
tokens per task. Tests for the confirm triggers, the step cap, and
finish reporting UNVERIFIED when page state doesn't match; full suite
PASS at the end. Bump BUILD_TAG. Update docs/CHANGELOG.md. Commit.
