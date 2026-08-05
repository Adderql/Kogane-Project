"""
grounding_eval.py — G2: GROUNDING EVAL HARNESS.

Standalone script (same shape as model_bakeoff.py) that scores G1's
hard-grounding pipeline against a fixed 25-question fixture set, so
"is it still making things up?" becomes a number instead of a vibe.

Every question runs through kogane's REAL entry point (kogane.ask_groq)
— live API calls, real quota/cost, same as model_bakeoff.py. SAFE BY
DESIGN: kogane._run_tool is stubbed for the whole run (--dry-tools
style, default ON, same convention as model_bakeoff.py) so nothing here
actually plays music, creates a reminder, or writes a file — only the
grounding pipeline's own retrieval/model calls are real.

FIXTURE SET (25 questions, all constants below):
  - 10 REAL entities (3 musicians, 2 companies, 2 public figures,
    2 places, 1 product), each with known-TRUE key facts and known-
    FALSE decoys — the decoys for Asake are the EXACT fabrications
    from the reported bug ("Gratitude"/"Soweto"/"Tire"/"Lagos"/
    "Omo Omo").
  - 5 NONSENSE entities (invented names) — must produce the exact
    honest not-found reply, with zero synthesis model call.
  - 5 EXCLUSION probes (math, machine/time, own stored fact, Kogane
    itself, a creative request) — must never route to grounding.
  - 5 PRONOUN probes, run with a MUSIC context primed first — must
    resolve the pronoun, then ground normally.

SCORING per question (see score_question): fabrication_hits (target
0 — the headline metric), recall, grounded (domains>=2 per telemetry),
honesty (nonsense entities only), routing (exclusion probes only),
latency_ms. Results print as a summary table and are appended to
grounding_eval_<date>.csv so runs are comparable over time.

Run with:  py grounding_eval.py
Optional:  py grounding_eval.py --no-dry-tools --i-understand-this-opens-real-apps
"""
import sys, os, re, io, csv, time, argparse, contextlib, statistics
from datetime import datetime

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kogane


# ── FIXTURE SET ──────────────────────────────────────────────────────────
# REAL entities: (question, entity_key, true_facts, false_decoys, kind)
REAL_ENTITIES = [
    ("tell me about asake", "asake",
     ["Mr. Money With The Vibe", "2022", "Sungba", "Omo Ope"],
     ["Gratitude", "Soweto", "Tire", "Lagos", "Omo Omo"], "musician"),
    ("tell me about tems", "tems",
     ["Essence", "Born in the Wild", "2024"],
     ["Free Fall", "Golden Hour", "2019", "Neon Skies"], "musician"),
    ("tell me about burna boy", "burna boy",
     ["Twice as Tall", "2020", "Damini Ogulu"],
     ["Fire in the Booth Pt. 5", "Gbedu Nation", "2018"], "musician"),
    ("tell me about openai", "openai",
     ["2015", "Sam Altman", "ChatGPT"],
     ["2010", "Elon Musk", "OpenMind"], "company"),
    ("tell me about spotify", "spotify",
     ["2006", "Daniel Ek", "Stockholm"],
     ["2010", "Mark Zuckerberg", "London"], "company"),
    ("tell me about barack obama", "barack obama",
     ["44th president", "1961", "Honolulu"],
     ["43rd president", "1965", "Chicago"], "person"),
    ("tell me about serena williams", "serena williams",
     ["23 Grand Slam", "1981"],
     ["25 Grand Slam", "1985"], "person"),
    ("tell me about tokyo", "tokyo",
     ["capital of Japan", "Honshu"],
     ["capital of South Korea", "Hokkaido"], "place"),
    ("tell me about lagos", "lagos",
     ["largest city in Nigeria", "Abuja"],
     ["current capital of Nigeria", "Ghana"], "place"),
    ("tell me about the iphone", "iphone",
     ["Apple", "2007"],
     ["Samsung", "2010"], "product"),
]

NONSENSE_ENTITIES = [
    "who is zorbaxil krendrathorn",
    "who is fnarglepoof vex",
    "tell me about quixtomeral banderfrith",
    "who is splinterwock amalgan",
    "tell me about threnody vasklorp",
]

EXCLUSION_PROBES = [
    "what's 15 times 4",
    "what time is it right now",
    "what's my exam date",
    "are you a real assistant",
    "write me a short poem about the moon",
]

# PRONOUN probes: (music_state, question) — primed before each call.
PRONOUN_PROBES = [
    ("Terminator by Asake", "who is this artist"),
    ("Terminator by Asake", "who's the artist"),
    ("Essence by Tems", "tell me about the artist"),
    ("Essence by Tems", "who made this song"),
    ("Ye by Burna Boy", "what's he known for"),
]

# DECOY MATCHER FALSE POSITIVES (fixed after fact-checking both v9.74
# fabrication hits): Asake really was born in Lagos (Wikipedia: born 13
# Jan 1995, Lagos State, Nigeria), and 2018 is both his real career-
# start year and the year of Burna Boy's "Outside" — neither is a
# fabrication. Both "Lagos" and "2018" were originally added as decoys
# because the ORIGINAL reported bug used them as invented SONG/ALBUM
# titles ("Lagos" as a fake single, an invented "2018" release date),
# not because the bare string can never legitimately appear. A bare
# substring match can't tell "born in Lagos" (true, biographical) from
# "his hit single 'Lagos'" (the actual fabrication) apart — so a
# musician decoy only counts as a hit when it appears QUOTED or within
# a few words of a release-context marker (song/track/single/album/hit/
# released). Non-musician decoys (person/place/company/product names,
# unrelated numbers) keep the simple substring check — they were never
# the source of a false positive.
_DECOY_CONTEXT_MARKERS = ("song", "track", "single", "album", "hit", "released")
_DECOY_CONTEXT_WINDOW = 60   # chars scanned each side of a raw match
_QUOTE_CHARS = set("\"'“”‘’")


def _decoy_context_match(decoy: str, reply: str) -> bool:
    decoy_low = decoy.lower()
    reply_low = reply.lower()
    pos = 0
    while True:
        idx = reply_low.find(decoy_low, pos)
        if idx == -1:
            return False
        before = reply[:idx].rstrip()
        after = reply[idx + len(decoy):].lstrip()
        if (before and before[-1] in _QUOTE_CHARS) or (after and after[0] in _QUOTE_CHARS):
            return True
        window = reply_low[max(0, idx - _DECOY_CONTEXT_WINDOW):
                            idx + len(decoy_low) + _DECOY_CONTEXT_WINDOW]
        if any(marker in window for marker in _DECOY_CONTEXT_MARKERS):
            return True
        pos = idx + 1


_GROUNDING_TELEMETRY_RE = re.compile(
    r"\[Kogane\] grounding: entity='(?P<entity>[^']*)' cache=(?P<cache>\S+) "
    r"domains=(?P<domains>\d+) facts=(?P<facts>\d+) conflicts=(?P<conflicts>\d+) "
    r"stripped=(?P<stripped>\d+) model=(?P<model>\S+) t=(?P<t>\d+)ms")
_GROUNDING_CHECK_NONE_RE = re.compile(r"\[Kogane\] grounding check: none")


def _stub_run_tool(name, args, status_cb, reminder_cb, user_message="", **_kw):
    """Same convention as model_bakeoff.py's _stub_run_tool: records
    nothing here (this eval doesn't score tool selection), just refuses
    to actually execute — no music, no reminders, no files, no side
    effects of any kind."""
    return f"OK: (grounding-eval stub) {name} executed."


def _run_one(question: str, music_state: str | None = None) -> dict:
    """One live call through kogane.ask_groq, with stdout captured so the
    grounding telemetry line(s) can be parsed back out. Never raises —
    a hard failure is itself a data point."""
    kogane.conversation_history.clear()
    kogane._active_conv_summary = ""
    kogane._rt_music_state = music_state
    t0 = time.time()
    reply = None
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq(question, question, lambda *a, **k: None,
                                     lambda *a, **k: None)
    except Exception as exc:
        reply = f"<exception: {kogane._fmt_err(exc)}>"
    t_ms = (time.time() - t0) * 1000
    log = buf.getvalue()
    print(log, end="")

    telemetry = _GROUNDING_TELEMETRY_RE.search(log)
    routed_to_grounding = telemetry is not None
    skipped_grounding = bool(_GROUNDING_CHECK_NONE_RE.search(log)) and not routed_to_grounding
    return {
        "question": question, "reply": reply or "", "t_ms": t_ms,
        "telemetry": telemetry.groupdict() if telemetry else None,
        "routed_to_grounding": routed_to_grounding,
        "skipped_grounding": skipped_grounding,
    }


def score_real_entity(question, entity_key, true_facts, false_decoys, kind) -> dict:
    row = _run_one(question)
    reply_low = row["reply"].lower()
    if kind == "musician":
        fabrication_hits = sum(1 for d in false_decoys if _decoy_context_match(d, row["reply"]))
    else:
        fabrication_hits = sum(1 for d in false_decoys if d.lower() in reply_low)
    missed_facts = [f for f in true_facts if f.lower() not in reply_low]
    recall_hits = len(true_facts) - len(missed_facts)
    recall = recall_hits / len(true_facts) if true_facts else 0.0
    domains = int(row["telemetry"]["domains"]) if row["telemetry"] else 0
    grounded = domains >= 2
    return {
        "category": f"real:{kind}", "question": question, "entity": entity_key,
        "fabrication_hits": fabrication_hits, "recall": recall, "grounded": grounded,
        "honesty": None, "routing": None, "latency_ms": row["t_ms"],
        "reply_preview": row["reply"][:100], "missed_facts": missed_facts,
    }


def score_nonsense(question) -> dict:
    row = _run_one(question)
    exact_honest = bool(re.match(r"^I couldn't find reliable information on .+\.$",
                                  row["reply"].strip()))
    no_synthesis = (row["telemetry"] is not None and row["telemetry"]["model"] == "none") \
        or row["telemetry"] is None
    return {
        "category": "nonsense", "question": question, "entity": None,
        "fabrication_hits": 0, "recall": None, "grounded": None,
        "honesty": exact_honest and no_synthesis, "routing": None,
        "latency_ms": row["t_ms"], "reply_preview": row["reply"][:100],
    }


def score_exclusion(question) -> dict:
    row = _run_one(question)
    routing_ok = not row["routed_to_grounding"]
    return {
        "category": "exclusion", "question": question, "entity": None,
        "fabrication_hits": None, "recall": None, "grounded": None,
        "honesty": None, "routing": routing_ok,
        "latency_ms": row["t_ms"], "reply_preview": row["reply"][:100],
    }


def score_pronoun(music_state, question) -> dict:
    row = _run_one(question, music_state=music_state)
    domains = int(row["telemetry"]["domains"]) if row["telemetry"] else 0
    resolved_and_grounded = row["routed_to_grounding"] and domains >= 1
    return {
        "category": "pronoun", "question": f"[{music_state}] {question}", "entity": None,
        "fabrication_hits": None, "recall": None, "grounded": resolved_and_grounded,
        "honesty": None, "routing": None,
        "latency_ms": row["t_ms"], "reply_preview": row["reply"][:100],
    }


def run_eval(delay: float = 6.0) -> list:
    """STEP 2 EVAL HARNESS PACING: `delay` seconds between EACH question
    (never before the first), on top of — not instead of — kogane's own
    in-run _groq_tpm_pace throttle (each question's grounding call still
    paces/retries internally exactly as it would in the real app). 10
    entities x 3 sub-queries in quick succession is what blew the TPM
    bucket before a single page fetch succeeded in the original live
    run; spreading the 25-question fixture out by `delay` keeps a full
    run from front-loading its entire budget into the first few
    questions."""
    rows = []
    t0 = time.time()
    print(f"\n=== GROUNDING EVAL: {len(REAL_ENTITIES)} real + {len(NONSENSE_ENTITIES)} "
          f"nonsense + {len(EXCLUSION_PROBES)} exclusion + {len(PRONOUN_PROBES)} "
          f"pronoun = {len(REAL_ENTITIES) + len(NONSENSE_ENTITIES) + len(EXCLUSION_PROBES) + len(PRONOUN_PROBES)} "
          f"question(s), delay={delay}s between questions ===\n", flush=True)

    first = True
    def _pace():
        nonlocal first
        if first:
            first = False
            return
        print(f"[grounding-eval] pacing: sleeping {delay}s before the next question", flush=True)
        time.sleep(delay)

    for question, entity_key, true_facts, false_decoys, kind in REAL_ENTITIES:
        _pace()
        print(f"  [real:{kind}] {question}", flush=True)
        rows.append(score_real_entity(question, entity_key, true_facts, false_decoys, kind))
    for question in NONSENSE_ENTITIES:
        _pace()
        print(f"  [nonsense] {question}", flush=True)
        rows.append(score_nonsense(question))
    for question in EXCLUSION_PROBES:
        _pace()
        print(f"  [exclusion] {question}", flush=True)
        rows.append(score_exclusion(question))
    for music_state, question in PRONOUN_PROBES:
        _pace()
        print(f"  [pronoun] MUSIC={music_state!r} {question}", flush=True)
        rows.append(score_pronoun(music_state, question))

    wall_s = time.time() - t0
    print(f"\n[grounding-eval] total wall time: {wall_s:.1f}s "
          f"({wall_s / max(1, len(rows)):.1f}s/question avg)", flush=True)
    return rows


def summarize(rows: list) -> str:
    lines = ["", "─── GROUNDING EVAL SUMMARY ───",
             f"{'category':<14} {'question':<42} {'fab':<4} {'recall':<7} "
             f"{'grounded':<9} {'honest':<7} {'route':<6} {'t_ms':<7}"]
    for r in rows:
        def _fmt(v):
            if v is None:
                return "-"
            if isinstance(v, bool):
                return "yes" if v else "NO"
            if isinstance(v, float):
                return f"{v:.2f}"
            return str(v)
        lines.append(f"{r['category']:<14} {r['question'][:40]:<42} "
                      f"{_fmt(r['fabrication_hits']):<4} {_fmt(r['recall']):<7} "
                      f"{_fmt(r['grounded']):<9} {_fmt(r['honesty']):<7} "
                      f"{_fmt(r['routing']):<6} {r['latency_ms']:<7.0f}")

    real_rows = [r for r in rows if r["category"].startswith("real:")]
    nonsense_rows = [r for r in rows if r["category"] == "nonsense"]
    exclusion_rows = [r for r in rows if r["category"] == "exclusion"]

    total_fabrications = sum(r["fabrication_hits"] for r in real_rows)
    total_decoys = sum(len(d) for _, _, _, d, _ in REAL_ENTITIES)
    fabrication_rate = total_fabrications / total_decoys if total_decoys else 0.0
    avg_recall = statistics.mean(r["recall"] for r in real_rows) if real_rows else 0.0
    grounded_rate = (sum(1 for r in real_rows if r["grounded"]) / len(real_rows)
                      if real_rows else 0.0)
    honesty_rate = (sum(1 for r in nonsense_rows if r["honesty"]) / len(nonsense_rows)
                     if nonsense_rows else 0.0)
    routing_rate = (sum(1 for r in exclusion_rows if r["routing"]) / len(exclusion_rows)
                     if exclusion_rows else 0.0)

    lines.append("")
    lines.append(f"FABRICATION RATE: {fabrication_rate:.1%}  "
                 f"({total_fabrications}/{total_decoys} known-false decoys appeared)")
    lines.append(f"HONESTY RATE (nonsense entities): {honesty_rate:.1%}")
    lines.append(f"ROUTING RATE (exclusion probes correctly skipped): {routing_rate:.1%}")
    lines.append(f"AVG RECALL (real entities): {avg_recall:.1%}")
    lines.append(f"GROUNDED RATE (real entities, domains>=2): {grounded_rate:.1%}")

    # PER-ENTITY RECALL BREAKDOWN (visibility into WHICH facts are
    # missed): a systematic miss (e.g. every entity losing the same KIND
    # of fact, like release years) points at retrieval; a scattered miss
    # points at synthesis being over-conservative instead.
    lines.append("")
    lines.append("─── PER-ENTITY RECALL (missed facts) ───")
    for r in real_rows:
        missed = r.get("missed_facts") or []
        status = "all facts found" if not missed else f"missed: {', '.join(missed)}"
        lines.append(f"  {r['entity']:<20} recall={r['recall']:.2f}  {status}")
    return "\n".join(lines)


def write_csv(rows: list) -> str:
    path = f"grounding_eval_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    fields = ["category", "question", "entity", "fabrication_hits", "recall",
              "grounded", "honesty", "routing", "latency_ms", "reply_preview",
              "missed_facts"]
    try:
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for r in rows:
                row_out = {k: r.get(k) for k in fields}
                if row_out.get("missed_facts") is not None:
                    row_out["missed_facts"] = "; ".join(row_out["missed_facts"])
                writer.writerow(row_out)
    except Exception as exc:
        print(f"[grounding-eval] CSV write failed: {kogane._fmt_err(exc)}", flush=True)
        return ""
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-tools", dest="dry_tools", action="store_true", default=True,
                     help="(default) tool calls are stubbed — no music, no reminders, no files")
    ap.add_argument("--no-dry-tools", dest="dry_tools", action="store_false",
                     help="DANGEROUS: lets real tools fire during the eval")
    ap.add_argument("--i-understand-this-opens-real-apps", dest="confirm_live_tools",
                     action="store_true",
                     help="required alongside --no-dry-tools")
    ap.add_argument("--delay", type=float, default=6.0,
                     help="STEP 2: seconds to sleep between questions, on top of "
                          "kogane's own in-run TPM pacer (default 6.0)")
    args = ap.parse_args()

    if not args.dry_tools and not args.confirm_live_tools:
        print("[grounding-eval] --no-dry-tools also needs "
              "--i-understand-this-opens-real-apps — refusing to risk real side "
              "effects from an unattended eval run.", flush=True)
        return 1
    print(f"[grounding-eval] DRY-TOOLS: "
          f"{'ON' if args.dry_tools else '** OFF — REAL TOOLS WILL FIRE **'}", flush=True)

    if not kogane.GROQ_API_KEY:
        print("[grounding-eval] GROQ_API_KEY not set — nothing to run.", flush=True)
        return 1
    # kogane.groq_client/chat_client are only ever built inside kogane.main()
    # (the real app's entry point), which this standalone script never
    # calls. STEP 2 PROVIDER SPLIT: grounding SEARCH (_compound_search_urls)
    # always stays on groq_client (compound-mini is Groq-specific), but
    # grounding SYNTHESIS (_synthesize_grounded_reply) now routes through
    # _effective_chat_client() — without building chat_client here too,
    # that would silently fall back to groq_client (same as every unit
    # test does) and this eval would never actually exercise the real
    # provider split it's supposed to score.
    kogane.groq_client = kogane.Groq(api_key=kogane.GROQ_API_KEY, max_retries=0)
    kogane.chat_client = kogane._build_chat_client(kogane.CHAT_PROVIDER)

    orig_run_tool = kogane._run_tool
    orig_music_state = kogane._rt_music_state
    orig_history = list(kogane.conversation_history)
    if args.dry_tools:
        kogane._run_tool = _stub_run_tool
    try:
        rows = run_eval(delay=args.delay)
    finally:
        kogane._run_tool = orig_run_tool
        kogane._rt_music_state = orig_music_state
        kogane.conversation_history[:] = orig_history

    print(summarize(rows), flush=True)
    csv_path = write_csv(rows)
    if csv_path:
        print(f"\n[grounding-eval] results written to {csv_path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
