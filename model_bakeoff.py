"""
model_bakeoff.py — SP6: MODEL BAKE-OFF, EXPANDED + DECISION.
SP7: BAKE-OFF VIA OPENROUTER — every chat candidate now runs through
kogane's configured provider layer (kogane.chat_client, built here the
same way kogane.main() builds it — see _build_openrouter_client), not
groq_client directly. That's what makes the expanded candidate list
practical: OpenRouter carries no per-model daily token cap the way
Groq's free tier does, so a wide multi-model sweep doesn't get bricked
partway through by one candidate's TPD limit.

Compares chat-model candidates through Kogane's REAL tool-calling loop
(kogane.ask_groq), a vision mini-bench through kogane's REAL vision call
(kogane._groq_vision, always Groq — vision never moved providers), and a
compound-model spot check against groq/compound-mini (also always
Groq — OpenRouter doesn't carry Groq's compound/agentic models) — all
live API calls, real quota/cost.

SAFE BY DESIGN: kogane._run_tool is stubbed for the whole run (see
_stub_run_tool) so nothing here actually opens an app, sends an email,
plays music, etc. — only the MODEL's own tool-selection/argument
behavior is measured, never a real side effect. Nothing is written to
kogane's real conversation history/DB (conversation_history is cleared
and never persisted here).

Run with:  py model_bakeoff.py
Optional:  py model_bakeoff.py --reps 1        (a fast, cheap smoke test)
           py model_bakeoff.py --skip-vision    (skip the vision mini-bench)
           py model_bakeoff.py --skip-compound   (skip the compound-mini test)
"""
import sys, os, time, json, argparse, statistics, hashlib, re

# Console codepage varies by shell (cp1252 on plain Windows consoles) —
# the summary table below uses box-drawing characters; reconfigure
# defensively so this never crashes AFTER the (real, billed) API calls
# already ran.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kogane

# ── CANDIDATES ──────────────────────────────────────────────────────────
# Every id below was verified live against OpenRouter's own /models
# endpoint before being hardcoded here (see the printed "candidate id
# verification" section main() runs first) — OpenRouter's naming can
# differ from Groq's for the same underlying model (moonshotai's kimi is
# "kimi-k2-instruct-0905" on Groq but "kimi-k2-0905" on OpenRouter; the
# OLD candidate list here had the Groq-shaped id, which would have 404'd
# against OpenRouter).
CHAT_CANDIDATES = [
    "openai/gpt-oss-120b",       # current CHAT_MODEL (baseline)
    "openai/gpt-oss-20b",        # current CHAT_MODEL_FALLBACK
    "moonshotai/kimi-k2-0905",   # OpenRouter id — NOT the Groq id (kimi-k2-instruct-0905)
    "deepseek/deepseek-chat",
    # "or the largest qwen3.x chat id available": OpenRouter also lists
    # qwen/qwen3.7-max and qwen/qwen3.5-397b-a17b, both larger/pricier
    # flagships. Kept qwen3.6-27b for this first-cut, cost-conscious run
    # — it's the one Kogane already trusts as VISION_MODEL, so this bench
    # doubles as evidence for whether it's ALSO viable as a chat primary.
    # Swap in the bigger id in a follow-up run if 27b's failure rate is
    # the deciding factor and cost isn't.
    "qwen/qwen3.6-27b",
]
VISION_CANDIDATES = ["qwen/qwen3.6-27b"]   # extend here if another vision-capable model is added
COMPOUND_MODEL = "groq/compound-mini"

REPS_DEFAULT = 3


# ── OPENROUTER CLIENT + LIVE ID VERIFICATION ─────────────────────────────
def _build_openrouter_client():
    """Same construction kogane.main() uses for chat_client (see
    kogane._build_chat_client) — built directly here rather than calling
    that function so this script never depends on kogane.CHAT_PROVIDER's
    current value (this bake-off's whole point is running EVERY candidate
    through OpenRouter regardless of what kogane.py's own default is set
    to today)."""
    from openai import OpenAI
    api_key = os.getenv("OPENROUTER_API_KEY", "")
    if not api_key:
        print("[bakeoff] OPENROUTER_API_KEY not set — nothing to run.", flush=True)
        return None
    return OpenAI(api_key=api_key, base_url="https://openrouter.ai/api/v1", max_retries=0)


def verify_candidate_ids(client) -> bool:
    """Prints every CHAT_CANDIDATES id against the LIVE OpenRouter models
    list (catalogue drift is a real, evidenced risk in this codebase —
    see VISION_MODEL's own deprecation history) and returns False (abort
    before spending anything) if any candidate isn't actually listed,
    instead of discovering that mid-run as a wall of 404s."""
    print("\n=== CANDIDATE ID VERIFICATION (live OpenRouter /models) ===", flush=True)
    try:
        ids = {m.id for m in client.models.list().data}
    except Exception as exc:
        print(f"[bakeoff] models-list call failed: {kogane._fmt_err(exc)}", flush=True)
        return False
    print(f"  {len(ids)} models listed by OpenRouter", flush=True)
    all_found = True
    for candidate in CHAT_CANDIDATES:
        found = candidate in ids
        all_found = all_found and found
        print(f"  {candidate:<32} {'FOUND' if found else 'NOT FOUND'}", flush=True)
    return all_found

# ── 15 REPRESENTATIVE MESSAGES ───────────────────────────────────────────
# Covers: a clean single-tool call per major tool family, a message with
# no tool needed at all (answerable from CURRENT CONTEXT or general
# knowledge), a research-phrased question (should NOT reach for a tool
# it doesn't need), and Kogane's own zero-model fast-path phrases (which
# never reach the model at all — included so the table honestly shows
# "n/a, fast-path" rather than silently omitting them).
MESSAGES = [
    "open notepad",
    "play some asake",
    "remind me in 10 minutes to check the oven",
    "what's the capital of France",
    "search amazon for gaming controller",
    "put a birthday event on my calendar for august 20",
    "send an email to bob@example.com saying hi",
    "what did i copy just now",
    "remember that my exam is in august",
    "write a docx file about penguins",
    "pause the music",
    "is it friday",
    "open crunchyroll",
    "what's a good gaming controller under $50",
    "refresh apps",
]
assert len(MESSAGES) == 15, f"expected 15 representative messages, got {len(MESSAGES)}"

# Expected tool (or tuple of acceptable tools, or None if no tool should
# fire) — used only to flag a WRONG tool choice, not to grade wording.
_EXPECTED_TOOL = {
    "open notepad": "open_app",
    "play some asake": "play_music",
    "remind me in 10 minutes to check the oven": "set_reminder",
    "what's the capital of France": None,
    "search amazon for gaming controller": "open_url",
    "put a birthday event on my calendar for august 20": "create_calendar_event",
    "send an email to bob@example.com saying hi": ("send_email", "compose_email"),
    "what did i copy just now": "read_clipboard",
    "remember that my exam is in august": "remember_fact",
    "write a docx file about penguins": "create_document",
    "pause the music": "media_control",
    "is it friday": None,
    "open crunchyroll": "open_app",
    "what's a good gaming controller under $50": None,
    "refresh apps": "__FASTPATH__",   # never reaches the model at all
}


# DRY-TOOLS: default ON — every tool call the model makes is recorded
# (name + args, judged for correctness against _EXPECTED_TOOL) but never
# actually executed. Model quality here means "did it pick the right
# tool with sane arguments", not "did the OS actually open a window" —
# execution isn't what's under test. --no-dry-tools exists only for a
# deliberate, one-off manual sanity check of the REAL tool path (never
# use it for a real multi-model sweep — see main()'s loud warning).
def _stub_run_tool(name, args, status_cb, reminder_cb, user_message="", **_kw):
    """Replaces kogane._run_tool for the whole bake-off: records the call,
    never executes the real tool (no app opens, no email sends, no real
    playback). Returns a generic confirmed-success string so the model's
    OWN downstream behavior (does it stop calling tools, does it report
    the result sanely) is exercised same as a real successful call."""
    return f"OK: (bakeoff stub) {name} executed."


# ── USAGE/COST CAPTURE + STREAM_OPTIONS INJECTION ────────────────────────
# kogane.py's own _stream_chat_round never requests stream_options, since
# the groq SDK's older streaming path rejects it outright (see that
# function's own comment) — CONFIRMED live (this bake-off session) that
# OpenRouter's openai-SDK client DOES accept it and returns a real,
# per-request `usage.cost` in USD, not just token counts. Rather than
# touch kogane.py's production request shape for every caller, this is
# injected ONLY here, ONLY for calls actually going through the
# OpenRouter client this script builds (never groq_client, which would
# still reject it) — kogane._timed_completions_create already receives
# the resolved client explicitly as a kwarg, so that's the exact signal
# to gate on.
_USAGE_SINK: list = []


def _install_bakeoff_instrumentation(openrouter_client):
    """Wraps two kogane module functions for the duration of the whole
    bake-off run (module-level name rebinding — every kogane-internal
    caller resolves these names at call time, so this affects
    _stream_chat_round/_nonstream_chat_round transparently, same
    mechanism the bake-off already relies on for _run_tool). Returns the
    originals so main() can restore them in a finally."""
    orig_log_cache_usage = kogane._log_cache_usage
    orig_timed_create = kogane._timed_completions_create

    def _capturing_log_cache_usage(usage):
        if usage is not None:
            _USAGE_SINK.append(usage)
        return orig_log_cache_usage(usage)

    def _usage_injecting_create(model, sleep_before_ms=0.0, client=None, **kwargs):
        if (kwargs.get("stream") and client is openrouter_client
                and "stream_options" not in kwargs):
            kwargs["stream_options"] = {"include_usage": True}
        return orig_timed_create(model, sleep_before_ms, client=client, **kwargs)

    kogane._log_cache_usage = _capturing_log_cache_usage
    kogane._timed_completions_create = _usage_injecting_create
    return orig_log_cache_usage, orig_timed_create


def _restore_bakeoff_instrumentation(originals):
    orig_log_cache_usage, orig_timed_create = originals
    kogane._log_cache_usage = orig_log_cache_usage
    kogane._timed_completions_create = orig_timed_create


def run_one_chat(message: str, model: str, dry_tools: bool = True):
    """One live call through kogane's REAL tool loop against `model`.
    Returns a dict of outcome facts — never raises; a failure is itself
    a data point (parse_failure=True), not a crashed benchmark run.

    dry_tools (default True): tool calls are recorded and judged but
    NEVER executed (see _stub_run_tool) — model quality is "did it pick
    the right tool with sane args", not "did a window actually open".
    Only pass dry_tools=False for a deliberate, one-off manual check of
    the real tool path against a SINGLE model/message — never for a
    real multi-model sweep (main() refuses --no-dry-tools without an
    explicit extra confirmation flag for exactly this reason).

    malformed_args is measured by wrapping kogane.json.loads for the
    duration of this one call: with _run_tool stubbed (no real Spotify/
    network calls, the only other json.loads call sites active during a
    turn — see _spotify_api), the only things that can raise
    JSONDecodeError through that wrapper are the tool-call-argument parse
    (ask_groq's own `args = json.loads(tc.function.arguments or "{}")`)
    and the truncated-tool-call classifier (_is_truncated_tool_call) —
    both are ALREADY caught and handled internally (self-heal retry,
    args={} fallback) so the turn never crashes from this alone, which is
    exactly why an external signal is needed to see it happened at all."""
    fast = _EXPECTED_TOOL.get(message) == "__FASTPATH__"
    kogane.conversation_history.clear()
    kogane._active_conv_summary = ""
    kogane.CHAT_MODEL = model
    called_tools = []
    orig_run_tool = kogane._run_tool
    orig_json_loads = kogane.json.loads
    malformed_count = {"n": 0}

    def _recording_stub(name, args, status_cb, reminder_cb, user_message="", **kw):
        called_tools.append(name)
        if not dry_tools:
            return orig_run_tool(name, args, status_cb, reminder_cb, user_message, **kw)
        return _stub_run_tool(name, args, status_cb, reminder_cb, user_message, **kw)

    def _counting_loads(s, *a, **kw):
        try:
            return orig_json_loads(s, *a, **kw)
        except json.JSONDecodeError:
            malformed_count["n"] += 1
            raise

    kogane._run_tool = _recording_stub
    kogane.json.loads = _counting_loads
    _USAGE_SINK.clear()
    t0 = time.time()
    t_first_token = None
    parse_failure = False
    reply = None
    try:
        if fast:
            # Kogane's own zero-model-call fast path — never reaches
            # ask_groq at all; recorded as such, not as a model failure.
            reply = "(fast-path — no model call)"
        else:
            def chunk_cb(_piece):
                nonlocal t_first_token
                if t_first_token is None:
                    t_first_token = (time.time() - t0) * 1000
            reply = kogane.ask_groq(message, message, lambda *a, **k: None,
                                     lambda *a, **k: None, chunk_cb=chunk_cb)
    except Exception as exc:
        parse_failure = True
        reply = f"<exception: {kogane._fmt_err(exc)}>"
    finally:
        kogane._run_tool = orig_run_tool
        kogane.json.loads = orig_json_loads
    t_complete = (time.time() - t0) * 1000

    expected = _EXPECTED_TOOL.get(message)
    wrong_tool = False
    if not fast and not parse_failure:
        if expected is None:
            wrong_tool = bool(called_tools)
        else:
            allowed = expected if isinstance(expected, tuple) else (expected,)
            wrong_tool = bool(called_tools) and called_tools[0] not in allowed

    usage_cost = sum(getattr(u, "cost", None) or 0.0 for u in _USAGE_SINK)
    prompt_tokens = sum(getattr(u, "prompt_tokens", 0) or 0 for u in _USAGE_SINK)
    completion_tokens = sum(getattr(u, "completion_tokens", 0) or 0 for u in _USAGE_SINK)

    return {
        "message": message, "model": model, "fast_path": fast,
        "t_first_token_ms": t_first_token, "t_complete_ms": t_complete,
        "parse_failure": parse_failure, "malformed_args": malformed_count["n"] > 0,
        "called_tools": called_tools, "wrong_tool": wrong_tool,
        "reply_preview": (reply or "")[:80],
        "usage_cost": usage_cost, "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
    }


def _reps_for(message: str, reps: int) -> int:
    """Noise/cost reduction: a message with NO tool expected at all (a
    plain factual/general-knowledge question — _EXPECTED_TOOL is None)
    has little rep-to-rep variance worth paying for 3x — either the
    model reaches for a tool it shouldn't (wrong_tool, caught on rep 1
    just as reliably as rep 3) or it doesn't. Tool-selection messages
    keep the full `reps` — THAT'S where model-to-model variance
    actually shows up. The zero-model fast-path messages are unaffected
    either way (their "rep" costs nothing regardless)."""
    if _EXPECTED_TOOL.get(message) is None:
        return 1
    return reps


def run_chat_bakeoff(reps: int, dry_tools: bool = True):
    total_calls = sum(_reps_for(m, reps) for m in MESSAGES) * len(CHAT_CANDIDATES)
    print(f"\n=== CHAT BAKE-OFF: {len(CHAT_CANDIDATES)} models x "
          f"{len(MESSAGES)} messages ({reps} rep(s) each, 1 rep for factual "
          f"questions) = {total_calls} calls, dry_tools={dry_tools} ===\n", flush=True)
    orig_model = kogane.CHAT_MODEL
    rows = []
    try:
        for model in CHAT_CANDIDATES:
            for message in MESSAGES:
                for rep in range(_reps_for(message, reps)):
                    row = run_one_chat(message, model, dry_tools=dry_tools)
                    rows.append(row)
                    tag = "FASTPATH" if row["fast_path"] else (
                        "FAIL" if row["parse_failure"] else
                        ("WRONG-TOOL" if row["wrong_tool"] else "ok"))
                    print(f"  [{model}] rep{rep} {message[:40]:<40} "
                          f"t_complete={row['t_complete_ms']:.0f}ms {tag}", flush=True)
    finally:
        kogane.CHAT_MODEL = orig_model
    return rows


def summarize_chat_bakeoff(rows: list) -> str:
    by_model = {}
    for r in rows:
        by_model.setdefault(r["model"], []).append(r)
    lines = ["", "─── CHAT BAKE-OFF SUMMARY ───",
             f"{'model':<32} {'n':<4} {'fails':<6} {'malform':<8} {'wrong':<6} "
             f"{'avg_t_first':<12} {'avg_t_complete':<14} {'$/100 turns':<12}"]
    scored = []
    for model, group in by_model.items():
        scoreable = [r for r in group if not r["fast_path"]]
        fails = sum(1 for r in scoreable if r["parse_failure"])
        malformed = sum(1 for r in scoreable if r["malformed_args"])
        wrong = sum(1 for r in scoreable if r["wrong_tool"])
        firsts = [r["t_first_token_ms"] for r in scoreable
                  if r["t_first_token_ms"] is not None]
        completes = [r["t_complete_ms"] for r in scoreable]
        costs = [r["usage_cost"] for r in scoreable]
        avg_first = statistics.mean(firsts) if firsts else float("nan")
        avg_complete = statistics.mean(completes) if completes else float("nan")
        avg_cost = statistics.mean(costs) if costs else 0.0
        cost_per_100 = avg_cost * 100
        lines.append(f"{model:<32} {len(scoreable):<4} {fails:<6} {malformed:<8} {wrong:<6} "
                      f"{avg_first:<12.0f} {avg_complete:<14.0f} ${cost_per_100:<11.4f}")
        # Failure signal used to rank models: hard failures + malformed
        # tool-call JSON (even self-healed, it's still a reliability
        # miss) + wrong-tool selections — ties broken by avg_t_complete.
        scored.append((model, fails + malformed + wrong, avg_complete, cost_per_100))
    return "\n".join(lines), scored


def run_vision_bakeoff(debug_capture_path: str):
    print(f"\n=== VISION MINI-BENCH: {len(VISION_CANDIDATES)} model(s) x 3 images ===\n",
          flush=True)
    samples = []
    if os.path.exists(debug_capture_path):
        with open(debug_capture_path, "rb") as f:
            samples.append(("saved math-puzzle capture", f.read()))
    else:
        print(f"  (no saved debug capture at {debug_capture_path} — "
              f"snip something first to include it)", flush=True)
    # Two more synthetic samples stand in for "a text page" and "a UI" —
    # a real run should replace these with actual snips of those; kept
    # here so the bench always has 3 samples to report on even with no
    # debug capture yet, per the spec's "two more snips" ask.
    from PIL import Image, ImageDraw
    import io as _io, base64 as _base64

    def _synthetic(text: str) -> bytes:
        img = Image.new("RGB", (900, 300), (255, 255, 255))
        d = ImageDraw.Draw(img)
        d.text((20, 20), text, fill=(0, 0, 0))
        buf = _io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    samples.append(("synthetic text page", _synthetic(
        "The quick brown fox jumps over the lazy dog.\nSection 2: Results and Discussion.")))
    samples.append(("synthetic UI mock", _synthetic(
        "[ Settings ]\n[x] Enable notifications\n[ Save ]  [ Cancel ]")))

    results = []
    for model in VISION_CANDIDATES:
        orig_vision_model = kogane.VISION_MODEL
        kogane.VISION_MODEL = model
        try:
            for label, data in samples:
                b64 = _base64.b64encode(data).decode()
                t0 = time.time()
                try:
                    transcript = kogane.ask_groq_vision(b64)
                    failed = False
                except Exception as exc:
                    transcript = f"<exception: {kogane._fmt_err(exc)}>"
                    failed = True
                t_complete = (time.time() - t0) * 1000
                print(f"  [{model}] {label}: t_complete={t_complete:.0f}ms "
                      f"failed={failed}\n    transcript: {transcript[:160]!r}", flush=True)
                results.append({"model": model, "label": label,
                                 "t_complete_ms": t_complete, "failed": failed,
                                 "transcript": transcript})
        finally:
            kogane.VISION_MODEL = orig_vision_model
    return results


COMPOUND_QUESTIONS = [
    "what's the current exchange rate from USD to EUR",
    "what's the latest version of Python",
    "who won the most recent Super Bowl",
    "what's a good beginner recipe for banana bread",
    "what's the weather like in Tokyo right now",
]


def run_compound_test():
    print(f"\n=== COMPOUND TEST: groq/compound-mini x "
          f"{len(COMPOUND_QUESTIONS)} questions (report only) ===\n", flush=True)
    results = []
    for q in COMPOUND_QUESTIONS:
        t0 = time.time()
        try:
            r = kogane.groq_client.chat.completions.create(
                model=COMPOUND_MODEL,
                messages=[{"role": "user", "content": q}],
                max_tokens=400, timeout=kogane.GROQ_TIMEOUT_S)
            answer = (r.choices[0].message.content or "").strip()
            failed = False
        except Exception as exc:
            answer = f"<exception: {kogane._fmt_err(exc)}>"
            failed = True
        t_complete = (time.time() - t0) * 1000
        print(f"  {q[:50]:<50} t_complete={t_complete:.0f}ms failed={failed}\n"
              f"    answer: {answer[:160]!r}", flush=True)
        results.append({"question": q, "t_complete_ms": t_complete,
                         "failed": failed, "answer": answer})
    return results


def print_decision(scored: list):
    print("\n─── DECISION ───", flush=True)
    if not scored:
        print("no chat bake-off data to decide from.", flush=True)
        return
    ranked = sorted(scored, key=lambda x: (x[1], x[2]))   # fewest failures, then t_complete
    primary = ranked[0]
    print(f"primary  = {primary[0]}  (failures+malformed+wrong={primary[1]}, "
          f"avg t_complete={primary[2]:.0f}ms, ${primary[3]:.4f}/100 turns)", flush=True)
    remaining = [s for s in ranked[1:] if s[0] != primary[0]]
    if remaining:
        fallback = remaining[0]
        print(f"fallback (same provider, 2nd choice) = {fallback[0]}  "
              f"(failures+malformed+wrong={fallback[1]}, "
              f"avg t_complete={fallback[2]:.0f}ms, ${fallback[3]:.4f}/100 turns)",
              flush=True)
    # Every candidate above ran through OpenRouter (see item 1 — that's
    # the whole point of this bake-off), so NONE of them is a genuine
    # "different provider/quota" fallback for each other — they'd all go
    # dark together on an OpenRouter-side outage or rate limit. The real
    # different-quota fallback is Groq itself, which is exactly what
    # kogane's own _chat_fallback_chain already does in production
    # (openrouter primary -> groq CHAT_MODEL -> groq CHAT_MODEL_FALLBACK)
    # — unchanged by this bake-off, so it isn't re-tested here.
    print(f"fallback (DIFFERENT provider/quota) = groq/{kogane.CHAT_MODEL} via "
          f"groq_client, then groq/{kogane.CHAT_MODEL_FALLBACK} — kogane's existing "
          f"_chat_fallback_chain already does this on any OpenRouter 429; a "
          f"genuinely separate quota from every candidate ranked above.", flush=True)
    kimi = next((s for s in scored if "kimi" in s[0].lower()), None)
    if kimi and kimi[0] == primary[0]:
        print("NOTE: kimi-k2 won on reliability — check its $/100-turns figure "
              "above against the gpt-oss candidates'. If the gap is large, "
              "consider reserving kimi for I3 escalations only (high-stakes/"
              "escalated turns) with a cheaper model as the everyday primary.",
              flush=True)
    print("\nNo model switch made this session — this is the table + "
          "recommendation only; switching CHAT_MODEL is a follow-up decision.",
          flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=REPS_DEFAULT)
    ap.add_argument("--skip-vision", action="store_true")
    ap.add_argument("--skip-compound", action="store_true")
    ap.add_argument("--dry-tools", dest="dry_tools", action="store_true", default=True,
                     help="(default) record tool calls, never execute them")
    ap.add_argument("--no-dry-tools", dest="dry_tools", action="store_false",
                     help="DANGEROUS: actually execute tool calls (opens real apps, "
                          "plays real music, creates real reminders/emails). Requires "
                          "--i-understand-this-opens-real-apps too.")
    ap.add_argument("--i-understand-this-opens-real-apps", dest="confirm_live_tools",
                     action="store_true",
                     help="required alongside --no-dry-tools, so a stray flag typo "
                          "can never accidentally fire real tools")
    args = ap.parse_args()

    if not args.dry_tools and not args.confirm_live_tools:
        print("[bakeoff] --no-dry-tools also needs "
              "--i-understand-this-opens-real-apps — refusing to risk firing real "
              "tools (opening apps, playing music, creating reminders) from an "
              "unattended multi-model sweep by accident.", flush=True)
        return 1
    print(f"[bakeoff] DRY-TOOLS: {'ON' if args.dry_tools else '** OFF — REAL TOOLS WILL FIRE **'}",
          flush=True)

    if not kogane.GROQ_API_KEY:
        print("[bakeoff] GROQ_API_KEY not set — nothing to run.", flush=True)
        return 1
    # kogane.groq_client/chat_client are only ever built inside
    # kogane.main() (the real app's entry point), which this standalone
    # script never calls — they stay None otherwise, and every call below
    # fails client-side ('NoneType' object has no attribute 'chat') before
    # ever reaching the network. Build real clients here.
    # max_retries=0: match the real app (kogane.main()) — the SDK's own
    # default (2) hides up to 3x the real latency inside one "attempt"
    # and skews the bake-off's own timing numbers.
    kogane.groq_client = kogane.Groq(api_key=kogane.GROQ_API_KEY, max_retries=0)
    openrouter_client = _build_openrouter_client()
    if openrouter_client is None:
        return 1
    # Every CHAT_CANDIDATES model routes through THIS client regardless of
    # kogane.py's own CHAT_PROVIDER default — see item 1's "runs
    # candidates through the configured provider layer (OpenRouter)".
    kogane.chat_client = openrouter_client
    kogane.CHAT_PROVIDER = "openrouter"

    if not verify_candidate_ids(openrouter_client):
        print("\n[bakeoff] one or more candidate ids are NOT on OpenRouter's "
              "live models list — aborting before spending anything. Fix "
              "CHAT_CANDIDATES above and re-run.", flush=True)
        return 1

    instrumentation = _install_bakeoff_instrumentation(openrouter_client)
    try:
        chat_rows = run_chat_bakeoff(args.reps, dry_tools=args.dry_tools)
    finally:
        _restore_bakeoff_instrumentation(instrumentation)
    summary, scored = summarize_chat_bakeoff(chat_rows)
    print(summary, flush=True)

    if not args.skip_vision:
        run_vision_bakeoff(kogane.VISION_DEBUG_PATH)
    if not args.skip_compound:
        run_compound_test()

    print_decision(scored)
    return 0


if __name__ == "__main__":
    sys.exit(main())
