"""
vision_bakeoff.py — VISION MODEL BAKE-OFF.

qwen/qwen3.6-27b (Groq, the current VISION_MODEL) has repeatedly
misread screenshots even with the FRESH-CAPTURE minimal prompt (see
kogane.py's own _VISION_FRESH_SYSTEM_PROMPT comment, which already
documents an earlier version of this exact failure): "6 [gap] =" for a
clear "6 ÷ 2(1+2) =", and a math-puzzle capture described as a
"Business Insider website". Vision is the weakest output path in this
codebase. OpenRouter now gives access to stronger vision models
(Gemini) at trivial per-token cost, so this bake-off compares them
against the current baseline through the SAME vision call shape kogane
actually uses for a fresh snip (_VISION_FRESH_SYSTEM_PROMPT + image +
VISION_PROMPT, non-streaming, max_tokens=400).

SAFE BY DESIGN, same conventions as model_bakeoff.py: no kogane.py
config is changed (VISION_MODEL is never mutated — every call passes
its model explicitly), no tool calls happen at all (this only ever
exercises the vision call itself, not ask_groq's tool loop), and
nothing is persisted to kogane's real conversation history/DB.

Run with:  py vision_bakeoff.py
"""
import sys, os, io, re, time, base64, statistics

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kogane

from PIL import Image, ImageDraw, ImageFont

# ── CANDIDATES ──────────────────────────────────────────────────────────
# The baseline stays on Groq (vision has never moved providers in
# production — see kogane.VISION_MODEL's own config comment); the three
# challengers are OpenRouter-hosted Gemini models, verified live against
# OpenRouter's own /models list before anything runs (see
# verify_openrouter_candidates) — catalogue drift is a real, evidenced
# risk in this codebase (VISION_MODEL's own deprecation history).
GROQ_BASELINE_MODEL = "qwen/qwen3.6-27b"
OPENROUTER_VISION_CANDIDATES = [
    "google/gemini-2.5-flash-lite",
    "google/gemini-2.5-flash",
    "google/gemini-3-flash-preview",
]
# Published per-million-token pricing (input, output) in USD — used to
# ESTIMATE cost per 100 snips when a live call doesn't carry a
# .usage.cost field (Groq's SDK never returns one; this is also a
# cross-check when OpenRouter's own live cost IS present).
_PRICE_PER_M = {
    "google/gemini-2.5-flash-lite": (0.10, 0.40),
    "google/gemini-2.5-flash": (0.30, 2.50),
    "google/gemini-3-flash-preview": (0.50, 3.00),
}

FIXTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vision_bakeoff_fixtures")


# ── MODEL ID VERIFICATION (live, before spending anything) ─────────────
def verify_groq_baseline(groq_client) -> bool:
    print("\n=== BASELINE VERIFICATION (live Groq /models) ===", flush=True)
    try:
        ids = {m.id for m in groq_client.models.list().data}
    except Exception as exc:
        print(f"[vision-bakeoff] Groq models-list call failed: {kogane._fmt_err(exc)}", flush=True)
        return False
    found = GROQ_BASELINE_MODEL in ids
    print(f"  {GROQ_BASELINE_MODEL:<32} {'FOUND' if found else 'NOT FOUND'}  (Groq, {len(ids)} listed)",
          flush=True)
    return found


def verify_openrouter_candidates(openrouter_client) -> bool:
    print("\n=== CANDIDATE VERIFICATION (live OpenRouter /models) ===", flush=True)
    try:
        ids = {m.id for m in openrouter_client.models.list().data}
    except Exception as exc:
        print(f"[vision-bakeoff] OpenRouter models-list call failed: {kogane._fmt_err(exc)}", flush=True)
        return False
    print(f"  {len(ids)} models listed by OpenRouter", flush=True)
    all_found = True
    for candidate in OPENROUTER_VISION_CANDIDATES:
        found = candidate in ids
        all_found = all_found and found
        print(f"  {candidate:<32} {'FOUND' if found else 'NOT FOUND'}", flush=True)
    return all_found


# ── FIXTURE IMAGES (5, covering Kogane's real vision use) ───────────────
def _font(path: str, size: int):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def _make_math_image() -> bytes:
    """The EXACT reported failure case: qwen read "6 ÷ 2(1+2) =" as
    "6 [gap] =", losing the whole middle of the expression."""
    img = Image.new("RGB", (900, 260), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.text((40, 90), "6 \u00f7 2(1 + 2) =", fill=(0, 0, 0),
            font=_font("C:/Windows/Fonts/arial.ttf", 64))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_text_page_image() -> bytes:
    img = Image.new("RGB", (900, 480), (255, 255, 255))
    d = ImageDraw.Draw(img)
    paragraph = (
        "Section 2: Results and Discussion\n\n"
        "The quick brown fox jumps over the lazy dog near the riverbank\n"
        "every morning before sunrise, observed consistently across all\n"
        "twelve sampled locations during the study period. Researchers\n"
        "noted a marked increase in activity during the autumn months,\n"
        "attributing the pattern to seasonal foraging behavior rather\n"
        "than any change in habitat composition. Further analysis is\n"
        "required to confirm these preliminary findings across a wider\n"
        "geographic range before any general conclusions can be drawn."
    )
    d.multiline_text((40, 30), paragraph, fill=(0, 0, 0),
                      font=_font("C:/Windows/Fonts/arial.ttf", 22), spacing=10)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_code_image() -> bytes:
    img = Image.new("RGB", (900, 360), (30, 30, 30))
    d = ImageDraw.Draw(img)
    code = (
        "def fibonacci(n):\n"
        "    if n <= 1:\n"
        "        return n\n"
        "    return fibonacci(n-1) + fibonacci(n-2)\n"
        "\n"
        "print(fibonacci(10))"
    )
    d.multiline_text((30, 30), code, fill=(220, 220, 220),
                      font=_font("C:/Windows/Fonts/consola.ttf", 26), spacing=8)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_error_dialog_image() -> bytes:
    img = Image.new("RGB", (520, 220), (240, 240, 240))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 519, 34], fill=(0, 90, 158))
    d.text((10, 6), "Kogane \u2014 Application Error", fill=(255, 255, 255),
            font=_font("C:/Windows/Fonts/segoeui.ttf", 18))
    d.text((20, 60), "An unexpected error occurred.", fill=(0, 0, 0),
            font=_font("C:/Windows/Fonts/segoeui.ttf", 16))
    d.text((20, 92), "Error code: 0x80070005 (Access is denied.)", fill=(0, 0, 0),
            font=_font("C:/Windows/Fonts/segoeui.ttf", 16))
    d.rectangle([415, 175, 495, 205], outline=(120, 120, 120))
    d.text((438, 182), "OK", fill=(0, 0, 0), font=_font("C:/Windows/Fonts/segoeui.ttf", 16))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_ui_mock_image() -> bytes:
    """Fallback only — used when no saved debug capture exists (see
    build_fixtures)."""
    img = Image.new("RGB", (500, 260), (23, 21, 30))
    d = ImageDraw.Draw(img)
    d.text((20, 20), "Settings", fill=(244, 242, 250), font=_font("C:/Windows/Fonts/segoeui.ttf", 20))
    d.text((20, 70), "[x] Enable notifications", fill=(200, 198, 210),
            font=_font("C:/Windows/Fonts/segoeui.ttf", 15))
    d.rectangle([20, 200, 100, 230], outline=(232, 168, 37))
    d.text((38, 207), "Save", fill=(232, 168, 37), font=_font("C:/Windows/Fonts/segoeui.ttf", 15))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_fixtures() -> list:
    """Returns [(label, expected_substring, png_bytes), ...] — 5 images
    covering Kogane's real vision use (a math equation, a dense page of
    text, a code snippet, a UI screenshot with small labels, an error
    dialog). The UI-screenshot slot uses the REAL saved debug capture
    (kogane.VISION_DEBUG_PATH) when present — a genuine screenshot beats
    a synthetic mock — falling back to a synthetic one otherwise so the
    bench always has all 5 categories to report on."""
    os.makedirs(FIXTURE_DIR, exist_ok=True)
    fixtures = []

    def _save(name, data):
        with open(os.path.join(FIXTURE_DIR, name), "wb") as f:
            f.write(data)
        return data

    fixtures.append(("math equation", "2(1 + 2)",
                      _save("math_equation.png", _make_math_image())))
    fixtures.append(("dense text page", "Results and Discussion",
                      _save("text_page.png", _make_text_page_image())))
    fixtures.append(("code snippet", "def fibonacci(n):",
                      _save("code_snippet.png", _make_code_image())))
    if os.path.exists(kogane.VISION_DEBUG_PATH):
        with open(kogane.VISION_DEBUG_PATH, "rb") as f:
            ui_data = f.read()
        print(f"[vision-bakeoff] using saved debug capture: {kogane.VISION_DEBUG_PATH}", flush=True)
        fixtures.append(("UI screenshot (real saved capture)", "Reminder set", ui_data))
    else:
        print("[vision-bakeoff] no saved debug capture found — using a synthetic UI mock",
              flush=True)
        fixtures.append(("UI screenshot (synthetic)", "Enable notifications",
                          _save("ui_mock.png", _make_ui_mock_image())))
    fixtures.append(("error dialog", "0x80070005",
                      _save("error_dialog.png", _make_error_dialog_image())))
    assert len(fixtures) == 5, f"expected 5 fixture images, got {len(fixtures)}"
    return fixtures


# ── THE VISION CALL — SAME shape as kogane._groq_vision's fresh path ────
def _vision_call(client, model: str, b64: str, reasoning_effort: str | None):
    """Mirrors kogane._groq_vision's FRESH-capture message shape exactly
    (minimal system prompt + image + VISION_PROMPT, non-streaming,
    max_tokens=400) but lets the CLIENT and MODEL vary per candidate —
    _groq_vision itself hardcodes client=groq_client, which is correct
    in production (vision never moves providers) but unusable here
    since 3 of these 4 candidates are OpenRouter-only models."""
    msgs = [
        {"role": "system", "content": kogane._VISION_FRESH_SYSTEM_PROMPT},
        {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            {"type": "text", "text": kogane.VISION_PROMPT}]},
    ]
    kwargs = {}
    if reasoning_effort is not None:
        kwargs["reasoning_effort"] = reasoning_effort
    resp = client.chat.completions.create(
        model=model, messages=msgs, max_tokens=400, timeout=kogane.GROQ_TIMEOUT_S, **kwargs)
    text = (resp.choices[0].message.content or "").strip()
    text = kogane.clean_latex(kogane.strip_leaked_reasoning(text))
    return text, getattr(resp, "usage", None)


def _normalize(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def estimate_cost(model: str, usage) -> float:
    """Prefer the live per-request usage.cost (OpenRouter returns this
    directly on non-streaming calls — confirmed in model_bakeoff.py's
    own bake-off); fall back to the published per-M-token price table
    (needed for Groq, whose SDK never returns a cost field at all)."""
    live_cost = getattr(usage, "cost", None) if usage is not None else None
    if live_cost:
        return live_cost
    prices = _PRICE_PER_M.get(model)
    if not prices or usage is None:
        return 0.0
    in_price, out_price = prices
    prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
    completion_tokens = getattr(usage, "completion_tokens", 0) or 0
    return prompt_tokens * in_price / 1e6 + completion_tokens * out_price / 1e6


def run_one(model: str, client, label: str, expected: str, png_bytes: bytes,
            reasoning_effort: str | None) -> dict:
    b64 = base64.b64encode(png_bytes).decode()
    t0 = time.time()
    try:
        text, usage = _vision_call(client, model, b64, reasoning_effort)
        failed = False
    except Exception as exc:
        text = f"<exception: {kogane._fmt_err(exc)}>"
        usage = None
        failed = True
    t_ms = (time.time() - t0) * 1000
    exact_hit = (not failed) and expected is not None and _normalize(expected) in _normalize(text)
    return {"model": model, "label": label, "t_ms": t_ms, "failed": failed,
            "transcript": text, "expected": expected, "exact_hit": exact_hit, "usage": usage}


def run_bakeoff(groq_client, openrouter_client, fixtures: list) -> list:
    model_clients = [(GROQ_BASELINE_MODEL, groq_client, "none")]
    for m in OPENROUTER_VISION_CANDIDATES:
        model_clients.append((m, openrouter_client, None))

    total = len(model_clients) * len(fixtures)
    print(f"\n=== VISION BAKE-OFF: {len(model_clients)} model(s) x {len(fixtures)} "
          f"image(s) = {total} calls ===", flush=True)
    rows = []
    for model, client, reasoning_effort in model_clients:
        for label, expected, png_bytes in fixtures:
            row = run_one(model, client, label, expected, png_bytes, reasoning_effort)
            rows.append(row)
            print(f"\n--- [{model}] {label} --- t={row['t_ms']:.0f}ms "
                  f"failed={row['failed']} exact_hit={row['exact_hit']} "
                  f"(expected: {expected!r})", flush=True)
            print(f"TRANSCRIPT:\n{row['transcript']}", flush=True)
    return rows


def summarize(rows: list) -> tuple:
    by_model = {}
    for r in rows:
        by_model.setdefault(r["model"], []).append(r)
    lines = ["", "\u2500\u2500\u2500 VISION BAKE-OFF SUMMARY \u2500\u2500\u2500",
             f"{'model':<32} {'exact-match':<14} {'avg latency':<14} {'$/100 snips':<12}"]
    scored = []
    for model, group in by_model.items():
        hits = sum(1 for r in group if r["exact_hit"])
        avg_t = statistics.mean(r["t_ms"] for r in group)
        avg_cost = statistics.mean(estimate_cost(r["model"], r["usage"]) for r in group)
        cost_per_100 = avg_cost * 100
        lines.append(f"{model:<32} {f'{hits}/{len(group)}':<14} {avg_t:<14.0f} "
                      f"${cost_per_100:<11.4f}")
        scored.append((model, hits, avg_t, cost_per_100))
    return "\n".join(lines), scored


def print_recommendation(scored: list):
    print("\n\u2500\u2500\u2500 RECOMMENDATION \u2500\u2500\u2500", flush=True)
    if not scored:
        print("no vision bake-off data to decide from.", flush=True)
        return
    ranked = sorted(scored, key=lambda s: (-s[1], s[2]))   # most hits, then fastest
    best_model, best_hits, best_t, best_cost = ranked[0]
    baseline = next((s for s in scored if s[0] == GROQ_BASELINE_MODEL), None)
    print(f"Best accuracy: {best_model} ({best_hits}/5 exact-match hits, "
          f"avg {best_t:.0f}ms, ${best_cost:.4f}/100 snips)", flush=True)
    if baseline:
        print(f"Current baseline: {GROQ_BASELINE_MODEL} ({baseline[1]}/5 exact-match hits, "
              f"avg {baseline[2]:.0f}ms, ${baseline[3]:.4f}/100 snips)", flush=True)
        if best_model != GROQ_BASELINE_MODEL and best_hits > baseline[1]:
            print(f"\nRecommendation: switch VISION_MODEL to {best_model} (via OpenRouter, "
                  f"chat_client) \u2014 scored {best_hits}/5 vs the current baseline's "
                  f"{baseline[1]}/5 on the exact reported failure cases, at an estimated "
                  f"${best_cost:.4f}/100 snips.", flush=True)
        elif best_model == GROQ_BASELINE_MODEL:
            print("\nRecommendation: the current baseline already won this run — "
                  "re-run with real captures (not just synthetic fixtures) before "
                  "concluding vision quality is actually fine.", flush=True)
        else:
            print("\nRecommendation: no clear win over the current baseline from this "
                  "run alone (tie or marginal) — re-run with more/real images before "
                  "switching.", flush=True)
    print("\nNo model switch made this session \u2014 this is the table + transcripts + "
          "recommendation only; switching VISION_MODEL is a follow-up decision.", flush=True)


def main() -> int:
    if not kogane.GROQ_API_KEY:
        print("[vision-bakeoff] GROQ_API_KEY not set — nothing to run.", flush=True)
        return 1
    openrouter_api_key = os.getenv("OPENROUTER_API_KEY", "")
    if not openrouter_api_key:
        print("[vision-bakeoff] OPENROUTER_API_KEY not set — nothing to run.", flush=True)
        return 1

    # kogane.groq_client/chat_client are only ever built inside
    # kogane.main() (the real app's entry point), which this standalone
    # script never calls — built directly here, same convention as
    # model_bakeoff.py. max_retries=0 matches the real app (the SDK's
    # own default hides retries inside one "attempt" and skews timing).
    kogane.groq_client = kogane.Groq(api_key=kogane.GROQ_API_KEY, max_retries=0)
    from openai import OpenAI
    openrouter_client = OpenAI(api_key=openrouter_api_key,
                                base_url="https://openrouter.ai/api/v1", max_retries=0)

    if not verify_groq_baseline(kogane.groq_client):
        print("\n[vision-bakeoff] baseline model not found on Groq's live models list "
              "— aborting before spending anything.", flush=True)
        return 1
    if not verify_openrouter_candidates(openrouter_client):
        print("\n[vision-bakeoff] one or more candidates are NOT on OpenRouter's live "
              "models list — aborting before spending anything. Fix "
              "OPENROUTER_VISION_CANDIDATES above and re-run.", flush=True)
        return 1

    fixtures = build_fixtures()
    print(f"\n[vision-bakeoff] {len(fixtures)} fixture image(s) ready: "
          + ", ".join(label for label, _, _ in fixtures), flush=True)

    rows = run_bakeoff(kogane.groq_client, openrouter_client, fixtures)
    summary, scored = summarize(rows)
    print(summary, flush=True)
    print_recommendation(scored)
    return 0


if __name__ == "__main__":
    sys.exit(main())
