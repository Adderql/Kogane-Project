FEATURE (part 1 of 2): browser worker and page reader for a web agent.
No LLM loop yet. Dev profile only, hidden in KOGANE_PROFILE=public.
Put all of it in a new module, web_agent.py. kogane.py only gets wiring.

SETUP: if playwright isn't installed in the Kogane venv, install it
(pip install playwright, then python -m playwright install chromium)
using the venv's Python, and confirm it imports before building.

PRE-CHECK, report before changing anything:
1. How open_url works today, and whether anything already drives a
   browser.
2. The existing worker/QThread pattern and how workers signal the UI.

BUILD:
- A BrowserWorker on its own QThread that owns ONE Playwright sync
  instance for its whole life. Every page operation runs on that
  thread. The Qt thread never touches the page; it sends commands and
  receives results by signal.
- launch_persistent_context with headless=False and user_data_dir under
  %LOCALAPPDATA%\Kogane\browser. Never my real Chrome profile.
- read_page(): collect visible interactive elements (links, buttons,
  inputs, selects, textareas, role=button) via page.evaluate. Give each
  a numeric id for this snapshot and return compact text like
  [3] button "Sign in". Include input type and flag password fields.
  Cap at 150 elements, truncate labels to 80 chars, report how many
  were dropped. Also return page title and URL.
- Map each id to a handle or selector so click(3) and type(3, text)
  hit the right element. Ids from an old snapshot are REJECTED after
  the page changes.
- Primitives: goto(url), click(id), type(id, text), press(key),
  scroll(direction). Each returns a typed outcome (CONFIRMED / FAILED)
  with evidence: resulting URL, whether the page changed.
- type() refuses password fields in code, always.
- Report the token size of read_page() output for three real sites.

VERIFY live on a simple search site: read_page lists the search box
and button, type plus Enter performs the search, a stale id is
rejected, typing into a password field is refused, closing Kogane
closes the browser cleanly. Tests for the stale-id and password guards
against a local HTML fixture; full suite PASS at the end. Bump
BUILD_TAG. Update docs/CHANGELOG.md. Commit.
