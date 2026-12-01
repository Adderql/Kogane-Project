"""
run_tests.py — non-interactive test suite for kogane.py.

Mocks the Groq client entirely (no network, no API key needed) and
exercises: module import + BUILD_TAG, the media fast-path matcher,
the streaming tool-calling loop (single call, same-turn dedupe cap,
fabrication stripping, live leak guard, mid-stream fallback), the
SQLite round-trip, and the play_music per-turn hard cap. Prints
PASS/FAIL per section and exits nonzero on any FAIL.

Run with:  py run_tests.py
"""
import sys, os, json, re, tempfile, shutil, traceback
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

RESULTS = []  # (name, ok, detail)

# HOUSEKEEPING ticket, item 3: every CURRENT status_cb(/self._add_status(
# call site in kogane.py, fingerprinted by _EMIT_CALL_RE + 80 raw chars
# (whitespace-collapsed) — see test_status_bubble_emit_allowlist. This is
# the historical baseline; a legitimate NEW call site must be added here
# deliberately, never silently.
_EMIT_CALL_ALLOWLIST = {
    'self._add_status( f"Model missing: {\', \'.join(parts)} — update t',
    'self._add_status("Cancelled.") if self._active_confirm_bar is bar:',
    'self._add_status("Cancelled.", persist=False) return if _pen',
    'self._add_status("Cancelled.", persist=False) return if self',
    'self._add_status("No selection made — nothing opened.") def _on_clarify_cho',
    'self._add_status("I can\'t reach a microphone.", persist=False) retur',
    'self._add_status("I didn\'t catch anything — try again?", persist=False)',
    'self._add_status("That reminder no longer exists.") return',
    'self._add_status("session latency report printed to the terminal",',
    'self._add_status(_strip_ok(result)) self._log_turn_telemetry() def',
    'self._add_status(att["content"], persist=False) return att["',
    'self._add_status(content, persist=False, animate=False) elif role ==',
    'self._add_status(f"attached {attachment[\'name\']}") self._add_file_ca',
    'self._add_status(f"{label or \'It\'} is starting — this can take a moment.",',
    'self._add_status(fail_msg, persist=False) _cleanup_job() #',
    'self._add_status(msg, persist=False) _cleanup_job() worker.',
    'self._add_status(text) def _maybe_show_slow_turn_status(self): """F',
    'status_cb("Connect your Spotify — I\'ve opened the login page. One time only.")',
    'status_cb("Kogane needs one more Spotify permission (recent "',
    'status_cb("Reconnecting Spotify — I\'ve opened the login page.") try:',
    'status_cb("Spotify connected.") tok = _load_spotify_user_token() return',
    'status_cb("Spotify reconnected.") return "Spotify reconnected — try that aga',
    'status_cb("Spotify reconnected.") token = _spotify_user_token_silent',
    'status_cb("read the clipboard") elif name != "get_current_time": # S',
    'status_cb(_display if len(_display) <= 80 else _display[:77] + "…") return r',
    'status_cb(_mark_process("thinking with my backup brain")) _LAST_TURN_FAC',
    'status_cb(_mark_process(pre_status)) if name == "open_app": name_ans',
    'status_cb(_web_status if len(_web_status) <= 80 else _web_status[:77] + "…")',
}


def record(name: str, ok: bool, detail: str = ""):
    RESULTS.append((name, ok, detail))
    tag = "PASS" if ok else "FAIL"
    line = f"[{tag}] {name}"
    if detail and not ok:
        line += f" — {detail}"
    print(line, flush=True)


# ── fake Groq streaming-response plumbing ────────────────────────────
# Mirrors groq.types.chat.chat_completion_chunk: Choice.delta.content,
# Choice.delta.tool_calls[i].index/.id/.function.name/.function.arguments,
# Choice.finish_reason. A "round" is the list of chunks one
# chat.completions.create(..., stream=True) call yields.
class _FakeToolCallFn:
    def __init__(self, name=None, arguments=None):
        self.name = name
        self.arguments = arguments


class _FakeToolCallDelta:
    def __init__(self, index, id=None, name=None, arguments=None):
        self.index = index
        self.id = id
        self.function = _FakeToolCallFn(name, arguments)


class _FakeDelta:
    def __init__(self, content=None, tool_calls=None, reasoning=None):
        self.content = content
        self.tool_calls = tool_calls
        self.reasoning = reasoning  # gpt-oss/Harmony's separate reasoning channel


class _FakeStreamChoice:
    def __init__(self, delta, finish_reason=None):
        self.delta = delta
        self.finish_reason = finish_reason


class _FakeChunk:
    def __init__(self, delta=None, finish_reason=None):
        self.choices = [_FakeStreamChoice(delta or _FakeDelta(), finish_reason)]


def text_chunk(piece):
    return _FakeChunk(_FakeDelta(content=piece))


def reasoning_chunk(piece):
    return _FakeChunk(_FakeDelta(reasoning=piece))


def toolcall_chunk(*deltas):
    return _FakeChunk(_FakeDelta(tool_calls=list(deltas)))


def finish_chunk(reason):
    return _FakeChunk(_FakeDelta(), finish_reason=reason)


class _MidStreamError:
    """A round that yields `chunks` first, then raises `exc` mid-iteration
    — simulates a network drop partway through a stream (e.g. wifi loss)."""
    def __init__(self, chunks, exc):
        self.chunks = chunks
        self.exc = exc

    def __iter__(self):
        yield from self.chunks
        raise self.exc


class _FakeMessage:
    """Non-streaming shape (msg.content / msg.tool_calls) — used for the
    fallback call FakeCompletions.create() makes without stream=True."""
    def __init__(self, content=None, tool_calls=None, reasoning=None):
        self.content = content
        self.tool_calls = tool_calls
        self.reasoning = reasoning


class _FakeChoiceNonStream:
    def __init__(self, message):
        self.message = message


class _FakeCompletionNonStream:
    def __init__(self, message):
        self.choices = [_FakeChoiceNonStream(message)]


class _FakeCompletions:
    def __init__(self, rounds):
        self._rounds = list(rounds)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._rounds:
            raise AssertionError("FakeGroqClient ran out of queued rounds")
        item = self._rounds.pop(0)
        if isinstance(item, Exception):
            raise item
        if not kwargs.get("stream"):
            # non-streaming fallback call: item must be a _FakeMessage
            return _FakeCompletionNonStream(item)
        return iter(item)


class _FakeChat:
    def __init__(self, rounds):
        self.completions = _FakeCompletions(rounds)


class FakeGroqClient:
    def __init__(self, rounds):
        self.chat = _FakeChat(rounds)


def _noop(*_a, **_k):
    return None


def _toolcall_args(name, args_dict):
    return json.dumps(args_dict)


# ── section 1: import + BUILD_TAG ────────────────────────────────────
def test_import_and_build_tag():
    import kogane
    # TEST-SUITE-WIDE DEFAULT: every existing test that exercises search
    # (grounding retrieval, tool_web_answers, tool_research) was written
    # assuming groq/compound-mini and monkeypatches kogane.groq_client
    # with a FakeGroqClient's queued rounds. TAVILY_API_KEY is genuinely
    # set in this dev environment, so leaving SEARCH_PROVIDER at its
    # real default ("tavily") would make _get_tavily_client() succeed
    # and fire LIVE network calls during a supposedly-offline test run —
    # each one also silently skipping a queued FakeGroqClient round,
    # throwing every later round in that test off by one (the exact
    # "FakeGroqClient round collision" pattern that has bitten this
    # suite before). Individual Tavily-specific tests (see
    # test_decouple_search_from_groq) explicitly set SEARCH_PROVIDER
    # back to "tavily" themselves, with proper save/restore.
    kogane.SEARCH_PROVIDER = "groq"
    ok = isinstance(kogane.BUILD_TAG, str) and bool(kogane.BUILD_TAG.strip())
    detail = "" if ok else f"BUILD_TAG={getattr(kogane, 'BUILD_TAG', None)!r}"
    return kogane, ok, detail


# ── section 2: media fast-path matcher (29 positive / 8 negative) ───
_FASTPATH_POSITIVE = [
    ("next", "next"),
    ("skip", "next"),
    ("next song", "next"),
    ("next track", "next"),
    ("skip track", "next"),
    ("Next!", "next"),
    ("previous", "previous"),
    ("back", "previous"),
    ("last", "previous"),
    ("previous song", "previous"),
    ("go back", "previous"),
    ("Go Back.", "previous"),
    ("pause", "pause"),
    ("stop", "pause"),
    ("pause music", "pause"),
    ("pause it", "pause"),
    ("PAUSE", "pause"),
    ("play", "play"),
    ("resume", "play"),
    ("continue", "play"),
    ("unpause", "play"),
    ("play music", "play"),
    ("  play  ", "play"),
    ("volume up", "volume_up"),
    ("louder", "volume_up"),
    ("volume down", "volume_down"),
    ("quieter", "volume_down"),
    ("mute", "mute"),
    ("unmute", "unmute"),
]
assert len(_FASTPATH_POSITIVE) == 29

_FASTPATH_NEGATIVE = [
    "play dupe by asake",
    "play burna boy",
    "next play the news",
    "pause the video",
    "skip to the next chapter",
    "turn the volume up please",
    "mute the game",
    "hello kogane",
]
assert len(_FASTPATH_NEGATIVE) == 8

# "play dupe by asake" / "play burna boy" above correctly miss
# _match_media_fastpath (bare-command matcher) — they're exactly the
# queries _match_play_music_fastpath (zero-model-call play_music route)
# exists to catch instead. Kept as a separate matcher/test: different
# tool, different (looser) grammar.
_PLAY_MUSIC_FASTPATH_POSITIVE = [
    ("play dupe by asake", "dupe by asake"),
    ("play burna boy", "burna boy"),
    ("play tems", "tems"),
    ("Play Rihanna", "Rihanna"),
    ("play some jazz", "some jazz"),
    ("play the strokes.", "the strokes"),
    ("play drake!", "drake"),
]
_PLAY_MUSIC_FASTPATH_NEGATIVE = [
    "play",                                          # no query at all
    "play something, what do you think?",             # has a "?"
    "what should I play?",                            # doesn't start with "play "
    "play the full discography of a very obscure act", # > 6 words
    "pause",                                          # not a play_music request
]


def test_play_music_fastpath_matcher(kogane):
    failures = []
    for text, expected in _PLAY_MUSIC_FASTPATH_POSITIVE:
        got = kogane._match_play_music_fastpath(text)
        if got != expected:
            failures.append(f"{text!r} expected {expected!r} got {got!r}")
    for text in _PLAY_MUSIC_FASTPATH_NEGATIVE:
        got = kogane._match_play_music_fastpath(text)
        if got is not None:
            failures.append(f"{text!r} expected None got {got!r}")
    return (not failures, "; ".join(failures))


def test_fastpath_matcher(kogane):
    failures = []
    for text, expected in _FASTPATH_POSITIVE:
        got = kogane._match_media_fastpath(text)
        if got != expected:
            failures.append(f"{text!r} expected {expected!r} got {got!r}")
    for text in _FASTPATH_NEGATIVE:
        got = kogane._match_media_fastpath(text)
        if got is not None:
            failures.append(f"{text!r} expected None got {got!r}")
    return (not failures, "; ".join(failures))


# ── section 3: streaming tool loop — single-call, dedupe, fabrication, ──
# ── leak guard, mid-stream fallback ──────────────────────────────────
def test_tool_loop_single_call(kogane):
    kogane.conversation_history.clear()
    calls = []

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        calls.append((name, json.dumps(args, sort_keys=True)))
        return "Notepad opened."

    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    kogane._run_tool = fake_run_tool
    # Round 1: tool-call deltas fragmented across chunks (id/name in the
    # first fragment, arguments split across two more) — exercises the
    # by-index reconstruction, not just a single complete delta.
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="open_app", arguments='{"na')),
        toolcall_chunk(_FakeToolCallDelta(0, arguments='me": "')),
        toolcall_chunk(_FakeToolCallDelta(0, arguments='notepad"}')),
        finish_chunk("tool_calls"),
    ]
    round2 = [
        text_chunk("Opened "),
        text_chunk("Notepad for you."),
        finish_chunk("stop"),
    ]
    kogane.groq_client = FakeGroqClient([round1, round2])
    try:
        reply = kogane.ask_groq("open notepad", "open notepad", _noop, _noop)
        ok = reply == "Opened Notepad for you." and calls == [("open_app", json.dumps({"name": "notepad"}, sort_keys=True))]
        return ok, "" if ok else f"reply={reply!r} calls={calls}"
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_tool_loop_dedupe_cap(kogane):
    kogane.conversation_history.clear()
    calls = []

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        calls.append(name)
        return "Notepad opened."

    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    kogane._run_tool = fake_run_tool
    args_json = json.dumps({"name": "notepad"})
    round1 = [
        toolcall_chunk(
            _FakeToolCallDelta(0, id="call_1", name="open_app", arguments=args_json),
            _FakeToolCallDelta(1, id="call_2", name="open_app", arguments=args_json),
        ),
        finish_chunk("tool_calls"),
    ]
    round2 = [text_chunk("Done."), finish_chunk("stop")]
    client = FakeGroqClient([round1, round2])
    kogane.groq_client = client
    try:
        reply = kogane.ask_groq("open notepad twice", "open notepad twice", _noop, _noop)
        second_round = client.chat.completions.calls[1]["messages"]
        tool_msgs = [m for m in second_round if m.get("role") == "tool"]
        deduped = (len(tool_msgs) == 2
                   and "ALREADY DONE" in tool_msgs[1]["content"])
        ok = len(calls) == 1 and deduped and reply == "Done."
        return ok, "" if ok else f"calls={calls} tool_msgs={tool_msgs} reply={reply!r}"
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_tool_loop_fabrication_stripper(kogane):
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    round1 = [
        text_chunk("Done! "),
        text_chunk("[Actions performed this turn: open_app: opened notepad]"),
        finish_chunk("stop"),
    ]
    kogane.groq_client = FakeGroqClient([round1])
    try:
        reply = kogane.ask_groq("open notepad", "open notepad", _noop, _noop)
        ok = reply == "Done!" and "[Actions performed" not in reply
        return ok, "" if ok else f"reply={reply!r}"
    finally:
        kogane.groq_client = orig_client
        kogane.conversation_history.clear()


def test_tool_loop_leak_guard(kogane):
    """Live chunk_cb must never show a leaked tool-call/fabrication
    marker (dropped once confirmed), but must still show ordinary text
    that merely starts like one and diverges (false alarm, released)."""
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    round1 = [
        text_chunk("Let's talk about "),
        text_chunk("<functional-style code. "),   # false alarm — must be released
        text_chunk("Also here is a leak: "),
        text_chunk("<function=play_music>"),        # real leak, fragmented...
        text_chunk('{"query": "x"}</function>'),    # ...across chunks — must be dropped
        text_chunk(" and that's it."),
        finish_chunk("stop"),
    ]
    kogane.groq_client = FakeGroqClient([round1])
    received = []
    try:
        reply = kogane.ask_groq("tell me something", "tell me something", _noop, _noop,
                                 chunk_cb=received.append)
        live = "".join(received)
        ok = ("<functional-style code." in live
              and "<function=play_music" not in live
              and "<function=play_music" not in reply
              and "Let's talk about" in reply
              and "<functional-style code." in reply
              and "and that's it." in reply)
        return ok, "" if ok else f"live={live!r} reply={reply!r}"
    finally:
        kogane.groq_client = orig_client
        kogane.conversation_history.clear()


def test_tool_loop_mid_stream_fallback(kogane):
    """A stream that dies partway through must fall back to ONE
    non-streaming call and still complete the turn — never raise past
    ask_groq and never hang, even though a live chunk was already sent."""
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    round1_dies = _MidStreamError(
        [text_chunk("Partial answer that never fin")],
        ConnectionError("simulated wifi drop"))
    fallback_message = _FakeMessage(content="Full answer from the fallback call.",
                                     tool_calls=None)
    client = FakeGroqClient([round1_dies, fallback_message])
    kogane.groq_client = client
    received = []
    try:
        reply = kogane.ask_groq("server maintenance window details",
                                 "server maintenance window details", _noop, _noop,
                                 chunk_cb=received.append)
        fallback_call = client.chat.completions.calls[-1]
        ok = (reply == "Full answer from the fallback call."
              and fallback_call.get("stream") is not True
              and "".join(received) == "Partial answer that never fin")
        return ok, "" if ok else f"reply={reply!r} calls={client.chat.completions.calls}"
    finally:
        kogane.groq_client = orig_client
        kogane.conversation_history.clear()


def test_nonstream_fallback_strips_actions_marker(kogane):
    """MARKER LEAK REGRESSION: the live _StreamGate already withholds a
    leaking '[Actions performed...]' marker in real time DURING an
    actual streamed round (see test_tool_loop_leak_guard) — but the
    non-streaming FALLBACK path (a mid-stream drop, or any round that
    never streams at all) hands back one complete blob with NO
    incremental gate in front of it at all. strip_leaked_tool_calls is
    the completion-time safety net for exactly that path, and until this
    fix it only had a regex for '<function...>' leaks — a fabricated
    '[Actions performed this turn: open_url: ...]' sailed straight
    through untouched. This is exactly why test_tool_loop_leak_guard
    (streaming-only) never caught it: nothing in the locked suite ever
    exercised a fabricated bracket marker on the NON-streaming path."""
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    round1_dies = _MidStreamError(
        [text_chunk("Here you go. ")],
        ConnectionError("simulated wifi drop"))
    fallback_message = _FakeMessage(
        content=("Here you go. [Actions performed this turn: open_url: "
                 "Opened www.amazon.com in your browser.]"),
        tool_calls=None)
    client = FakeGroqClient([round1_dies, fallback_message])
    kogane.groq_client = client
    try:
        reply = kogane.ask_groq("search amazon for e bikes",
                                 "search amazon for e bikes", _noop, _noop)
        ok = "[Actions performed" not in reply and "Here you go." in reply
        return ok, "" if ok else f"reply={reply!r}"
    finally:
        kogane.groq_client = orig_client
        kogane.conversation_history.clear()


def test_tool_loop(kogane):
    checks = [
        ("single-call", test_tool_loop_single_call(kogane)),
        ("dedupe-cap", test_tool_loop_dedupe_cap(kogane)),
        ("fabrication-stripper", test_tool_loop_fabrication_stripper(kogane)),
        ("leak-guard", test_tool_loop_leak_guard(kogane)),
        ("mid-stream-fallback", test_tool_loop_mid_stream_fallback(kogane)),
        ("non-streaming fallback strips a leaked [Actions performed...] marker",
         test_nonstream_fallback_strips_actions_marker(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 4: DB round-trip (conversations, facts, reminders) ──────
def test_db_roundtrip(kogane):
    orig_db_path = kogane.DB_PATH
    orig_active = kogane._active_conv_id
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test_kogane.db")
    failures = []
    try:
        kogane._db_init()

        conv_id = kogane.db_new_conversation("Test conversation")
        if conv_id is None:
            failures.append("db_new_conversation returned None")
        kogane._active_conv_id = conv_id

        kogane.db_append("user", "hello")
        kogane.db_append("assistant", "hi there")
        msgs = kogane.db_load_messages(conv_id)
        if msgs != [{"role": "user", "content": "hello"},
                    {"role": "assistant", "content": "hi there"}]:
            failures.append(f"db_load_messages mismatch: {msgs}")
        if kogane.db_message_count(conv_id) != 2:
            failures.append(f"db_message_count={kogane.db_message_count(conv_id)}")

        convs = kogane.db_load_conversations()
        if not any(c["id"] == conv_id for c in convs):
            failures.append("new conversation missing from db_load_conversations")

        kogane.db_update_conversation_title(conv_id, "Renamed")
        convs2 = kogane.db_load_conversations()
        if not any(c["id"] == conv_id and c["title"] == "Renamed" for c in convs2):
            failures.append("title update did not persist")

        if kogane.db_get_conversation_summary(conv_id) != "":
            failures.append("new conversation should start with an empty summary")
        kogane.db_update_conversation_summary(conv_id, "Player asked about the weather.")
        if kogane.db_get_conversation_summary(conv_id) != "Player asked about the weather.":
            failures.append("summary update did not persist")

        kogane.db_add_fact("likes coffee")
        facts = kogane.db_list_facts()
        if "likes coffee" not in facts:
            failures.append(f"fact missing after db_add_fact: {facts}")
        forgotten = kogane.db_forget_facts("coffee")
        facts_after = kogane.db_list_facts()
        if forgotten != 1 or "likes coffee" in facts_after:
            failures.append(f"db_forget_facts={forgotten} facts_after={facts_after}")

        fire_at = datetime.now() + timedelta(minutes=5)
        rid = kogane.db_add_reminder(fire_at, "check oven")
        pending = kogane.db_pending_reminders()
        if not any(r[0] == rid for r in pending):
            failures.append("reminder missing from db_pending_reminders")
        kogane.db_mark_reminder_fired(rid)
        pending_after = kogane.db_pending_reminders()
        if any(r[0] == rid for r in pending_after):
            failures.append("reminder still pending after db_mark_reminder_fired")

        kogane.db_delete_conversation(conv_id)
        convs3 = kogane.db_load_conversations()
        if any(c["id"] == conv_id for c in convs3):
            failures.append("conversation still present after db_delete_conversation")
    except Exception:
        failures.append(traceback.format_exc())
    finally:
        kogane.DB_PATH = orig_db_path
        kogane._active_conv_id = orig_active
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


# ── TYPED FACTS + "ABOUT ME" RESOLUTION ─────────────────────────────────
# Evidence: "write my details inside" produced Name/Dentist appointment/
# Preferred name mixed together with no way to tell which mattered —
# the facts table had no notion of fact TYPE.
def test_fact_kind_classification_table(kogane):
    cases = [
        ("Name: D", "identity"),
        ("Preferred name: D", "identity"),
        ("My name is David", "identity"),
        ("call me D", "identity"),
        ("I study computer science", "identity"),
        ("I work at a bank", "identity"),
        ("I live in Toronto", "identity"),
        ("My email is d@example.com", "identity"),
        ("I prefer dark mode", "preference"),
        ("I really prefer using dark mode everywhere", "preference"),
        ("likes coffee", "preference"),
        ("favorite color is blue", "preference"),
        ("Dentist appointment: September 3rd", "event"),
        ("Exam on 2026-09-03", "event"),
        ("Meeting scheduled for Monday", "event"),
        ("need to submit the report", "task"),
        ("remember to call the bank", "task"),
        ("currently working on a side project", "transient"),
    ]
    failures = []
    for fact, expected in cases:
        got = kogane._classify_fact_kind(fact)
        if got != expected:
            failures.append(f"{fact!r}: expected {expected!r}, got {got!r}")
    if len(cases) < 12:
        failures.append("expected >=12 classification cases")
    return (not failures, "; ".join(failures))


def test_fact_dedupe_on_write(kogane):
    """DEDUPE ON WRITE: storing 'I prefer dark mode' then the SAME
    preference worded differently must update the existing row, not add
    a second — the exact VERIFY case from the ticket. A genuinely
    DIFFERENT fact of the same kind must NOT be merged."""
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_facts_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    failures = []
    try:
        kogane._db_init()
        id1 = kogane.db_add_fact("I prefer dark mode")
        id2 = kogane.db_add_fact("I really prefer using dark mode everywhere")
        if id1 != id2:
            failures.append(f"expected the reworded preference to UPDATE the "
                             f"same row: id1={id1} id2={id2}")
        prefs = [f for _fid, kind, f, _s in kogane.db_list_facts_grouped()
                 if kind == "preference"]
        if len(prefs) != 1:
            failures.append(f"expected exactly 1 preference fact after dedupe, "
                             f"got {prefs}")
        # A genuinely different preference must stay a separate fact.
        id3 = kogane.db_add_fact("I prefer tea over coffee")
        prefs2 = [f for _fid, kind, f, _s in kogane.db_list_facts_grouped()
                  if kind == "preference"]
        if len(prefs2) != 2:
            failures.append(f"expected a genuinely different preference to stay "
                             f"separate, got {prefs2}")
        if id3 == id2:
            failures.append("a genuinely different preference must not dedupe "
                             "into the existing row")
    except Exception:
        failures.append(traceback.format_exc())
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_event_staleness(kogane):
    """A past-dated event is marked stale (db_list_facts_grouped) and
    excluded from the general chat-context selection (db_list_facts),
    but still returned by the full review — 'kept, marked past', never
    silently dropped from the DB."""
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_stale_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    failures = []
    try:
        kogane._db_init()
        kogane.db_add_fact("Meeting on January 5 2020")   # clearly past
        future_year = kogane.date.today().year + 1
        kogane.db_add_fact(f"Exam on January 5 {future_year}")  # clearly future
        grouped = kogane.db_list_facts_grouped()
        events = {f: stale for _fid, kind, f, stale in grouped if kind == "event"}
        if events.get("Meeting on January 5 2020") is not True:
            failures.append(f"expected the 2020 meeting marked stale: {events}")
        if events.get(f"Exam on January 5 {future_year}") is not False:
            failures.append(f"expected the future exam NOT stale: {events}")
        context_facts = kogane.db_list_facts()
        if "Meeting on January 5 2020" in context_facts:
            failures.append("stale event must be excluded from chat-context "
                             "selection (db_list_facts)")
        if f"Exam on January 5 {future_year}" not in context_facts:
            failures.append("a still-upcoming event must remain in chat context")
    except Exception:
        failures.append(traceback.format_exc())
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_details_selection_by_kind(kogane):
    """"MY DETAILS"/"ABOUT ME" (db_list_facts_for_details): identity +
    preference ONLY, identity first — never events/tasks/transient
    state, regardless of insertion order."""
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_details_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    failures = []
    try:
        kogane._db_init()
        kogane.db_add_fact("Dentist appointment: September 3rd")  # event
        kogane.db_add_fact("need to submit the report")           # task
        kogane.db_add_fact("Preferred name: D")                   # identity
        kogane.db_add_fact("I prefer dark mode")                  # preference
        kogane.db_add_fact("Name: D")                              # identity
        details = kogane.db_list_facts_for_details()
        if any("dentist" in d.lower() for d in details):
            failures.append(f"event leaked into details: {details}")
        if any("submit the report" in d.lower() for d in details):
            failures.append(f"task leaked into details: {details}")
        if "Preferred name: D" not in details or "Name: D" not in details:
            failures.append(f"expected both identity facts present: {details}")
        if "I prefer dark mode" not in details:
            failures.append(f"expected the preference fact present: {details}")
        pref_idx = details.index("I prefer dark mode")
        identity_idx = [details.index(f) for f in ("Preferred name: D", "Name: D")
                         if f in details]
        if identity_idx and pref_idx < max(identity_idx):
            failures.append(f"expected identity facts ordered before preference "
                             f"(identity first): {details}")
    except Exception:
        failures.append(traceback.format_exc())
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_fact_review_and_forget_index(kogane):
    """"what do you know about me" -> grouped/numbered listing showing
    EVERY fact including stale events (marked, not hidden) — this is how
    a leftover test artifact like 'Name: D' gets found; "forget fact <n>"
    then removes exactly that one, by the number just shown."""
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_review_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    failures = []
    try:
        kogane._db_init()
        kogane.db_add_fact("Name: D")
        kogane.db_add_fact("I prefer dark mode")
        kogane.db_add_fact("Meeting on January 5 2020")
        rows = kogane.db_list_facts_grouped()
        review = kogane._render_fact_review(rows)
        if "Name: D" not in review:
            failures.append(f"expected 'Name: D' visible in the review: {review!r}")
        if "(past)" not in review:
            failures.append(f"expected the stale event marked '(past)': {review!r}")
        # Simulate the fastpath's own bookkeeping: the ids list built in
        # the exact order _render_fact_review numbered them.
        ids = [fid for fid, _k, _f, _s in rows]
        name_d_idx = next(i for i, (_fid, _k, f, _s) in enumerate(rows) if f == "Name: D")
        target_id = ids[name_d_idx]
        ok = kogane.db_delete_fact(target_id)
        if not ok:
            failures.append("expected db_delete_fact to succeed for 'Name: D'")
        remaining = [f for _fid, _k, f, _s in kogane.db_list_facts_grouped()]
        if "Name: D" in remaining:
            failures.append(f"'Name: D' should be gone after forgetting it: {remaining}")
        if "I prefer dark mode" not in remaining:
            failures.append("forgetting one fact must not remove others")
    except Exception:
        failures.append(traceback.format_exc())
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_fact_backfill_on_db_init(kogane):
    """Pre-typing rows (kind='' — simulating a DB from before this
    feature existed) get classified once at _db_init, not left blank
    forever."""
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_backfill_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    failures = []
    try:
        kogane._db_init()
        import sqlite3
        with sqlite3.connect(kogane.DB_PATH) as c:
            c.execute("INSERT INTO facts (fact, kind) VALUES (?, '')",
                      ("Name: D",))
            c.execute("INSERT INTO facts (fact, kind) VALUES (?, '')",
                      ("I prefer dark mode",))
            c.commit()
        kogane._db_init()   # re-run: this is where the backfill happens
        with sqlite3.connect(kogane.DB_PATH) as c:
            rows = c.execute("SELECT fact, kind FROM facts").fetchall()
        by_fact = dict(rows)
        if by_fact.get("Name: D") != "identity":
            failures.append(f"expected 'Name: D' backfilled to identity, got {rows}")
        if by_fact.get("I prefer dark mode") != "preference":
            failures.append(f"expected 'I prefer dark mode' backfilled to "
                             f"preference, got {rows}")
    except Exception:
        failures.append(traceback.format_exc())
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_about_me_fastpath_matchers(kogane):
    positive_about = ["what do you know about me", "What do you know about me?",
                       "tell me what you know about me"]
    negative_about = ["what do you know about asake", "forget fact 2", "hello"]
    failures = []
    for text in positive_about:
        if not kogane._match_about_me_fastpath(text):
            failures.append(f"expected about_me match: {text!r}")
    for text in negative_about:
        if kogane._match_about_me_fastpath(text):
            failures.append(f"expected NO about_me match: {text!r}")

    forget_cases = [("forget fact 2", 2), ("forget fact number 3", 3),
                    ("forget fact", None), ("forget my last message", None),
                    ("forget fact 12", 12)]
    for text, expected in forget_cases:
        got = kogane._match_forget_fact_index_fastpath(text)
        if got != expected:
            failures.append(f"{text!r}: expected {expected!r}, got {got!r}")

    # "write my details in a note" / "put my details into a note" must
    # route to the SAME note fastpath as topic='my details' — the
    # phrasing the object comes BEFORE "a note", which the generic lead
    # regex alone doesn't cover.
    for text in ("write my details in a note", "put my details into a note"):
        got = kogane._match_make_note_fastpath(text)
        if got != ("topic", "my details"):
            failures.append(f"{text!r}: expected ('topic', 'my details'), got {got!r}")

    return (not failures, "; ".join(failures))


def test_write_my_details_note_end_to_end(kogane):
    """"write my details in a note" -> a real .txt file containing
    identity+preference facts only, via the SAME create_document path
    as the ordinary make-a-note fastpath (never a blank starter
    template for this specific phrasing)."""
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_details_note_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    orig_docs_dir = kogane.DOCS_DIR
    orig_startfile = kogane.os.startfile
    docs_tmp = tempfile.mkdtemp(prefix="kogane_test_details_docs_")
    kogane.DOCS_DIR = docs_tmp
    opened = []
    kogane.os.startfile = lambda target: opened.append(target)
    failures = []
    try:
        kogane._db_init()
        kogane.db_add_fact("Dentist appointment: September 3rd")
        kogane.db_add_fact("Preferred name: D")
        kind, payload = kogane._match_make_note_fastpath("write my details in a note")
        if (kind, payload) != ("topic", "my details"):
            failures.append(f"unexpected match: {(kind, payload)!r}")
        content = kogane._details_note_content()
        if "dentist" in content.lower():
            failures.append(f"event fact leaked into the details note: {content!r}")
        if "Preferred name: D" not in content:
            failures.append(f"expected the identity fact in the note: {content!r}")
        result = kogane.tool_create_document("my-details-notes", content, "txt")
        if "[FILE:" not in result:
            failures.append(f"expected a real file to be created: {result!r}")
        if not opened:
            failures.append("expected the saved file to open")
        written = os.path.join(docs_tmp, "my-details-notes.txt")
        if not os.path.isfile(written):
            failures.append(f"expected {written!r} to exist on disk")
    except Exception:
        failures.append(traceback.format_exc())
    finally:
        kogane.DB_PATH = orig_db_path
        kogane.DOCS_DIR = orig_docs_dir
        kogane.os.startfile = orig_startfile
        shutil.rmtree(tmp_dir, ignore_errors=True)
        shutil.rmtree(docs_tmp, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_typed_facts(kogane):
    checks = [
        ("fact-kind classification table", test_fact_kind_classification_table(kogane)),
        ("dedupe on write", test_fact_dedupe_on_write(kogane)),
        ("event staleness", test_event_staleness(kogane)),
        ("details selection by kind (identity+preference, identity first)",
         test_details_selection_by_kind(kogane)),
        ("fact review + forget-by-index", test_fact_review_and_forget_index(kogane)),
        ("backfill on _db_init", test_fact_backfill_on_db_init(kogane)),
        ("about-me/forget-index/write-details fastpath matchers",
         test_about_me_fastpath_matchers(kogane)),
        ("'write my details in a note' end-to-end", test_write_my_details_note_end_to_end(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 5: play_music per-turn hard cap ──────────────────────────
def test_play_music_per_turn_cap(kogane):
    """Two play_music calls in the SAME round: the second is capped (never
    executed) by the per-turn hard cap, so exactly one genuine tool call
    happened this turn — which now also makes it short-circuit-eligible
    (ACTION_TOOLS, confirmed success). Only ONE round should ever fire:
    round2 is deliberately left unqueued so an accidental follow-up call
    raises loudly instead of silently passing."""
    kogane.conversation_history.clear()
    calls = []

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        calls.append(name)
        if name == "play":
            return "OK: Now playing 'Money Trees'."
        return "ok"

    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(
            _FakeToolCallDelta(0, id="call_1", name="play",
                                arguments=json.dumps({"query": "money trees", "kind": "track"})),
            _FakeToolCallDelta(1, id="call_2", name="play",
                                arguments=json.dumps({"query": "a different song", "kind": "track"})),
        ),
        finish_chunk("tool_calls"),
    ]
    client = FakeGroqClient([round1])
    kogane.groq_client = client
    try:
        reply = kogane.ask_groq("play money trees then something else",
                                 "play money trees then something else", _noop, _noop)
        play_calls = [c for c in calls if c == "play"]
        ok = (len(play_calls) == 1
              and len(client.chat.completions.calls) == 1
              and reply == "Now playing 'Money Trees'.")
        return ok, "" if ok else (f"calls={calls} "
                                   f"api_calls={len(client.chat.completions.calls)} "
                                   f"reply={reply!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


# ── section 6: rolling conversation summary ───────────────────────────
def test_due_summary_slice(kogane):
    failures = []
    cases = [
        (0, None), (13, None), (14, None), (15, None), (19, None),
        (20, (1, 6)), (21, None), (25, None),
        (26, (7, 12)), (32, (13, 18)),
    ]
    for count, expected in cases:
        got = kogane._due_summary_slice(count)
        if got != expected:
            failures.append(f"count={count}: expected {expected} got {got}")
    return (not failures, "; ".join(failures))


def test_summary_injection_and_window(kogane):
    """The model context window is now _SUMMARY_WINDOW (14) messages, and
    when a summary exists for the active conversation it must be injected
    as its own system-adjacent message right after the system prompt —
    this is the mechanism that lets a 30-message conversation still recall
    something from message 2 without re-sending the whole history."""
    kogane.conversation_history.clear()
    orig_summary, orig_active = kogane._active_conv_summary, kogane._active_conv_id
    kogane._active_conv_summary = "Player's name is Dave; asked about rain earlier."
    kogane._active_conv_id = None
    # Seed a window larger than _SUMMARY_WINDOW so trimming is exercised too.
    for i in range(20):
        kogane.conversation_history.append({"role": "user", "content": f"msg {i}"})

    orig_client = kogane.groq_client
    round1 = [text_chunk("Dave, it's Tuesday."), finish_chunk("stop")]
    kogane.groq_client = FakeGroqClient([round1])
    try:
        kogane.ask_groq("what day is it", "what day is it", _noop, _noop)
        sent = kogane.groq_client.chat.completions.calls[0]["messages"]
        failures = []
        if sent[0]["role"] != "system":
            failures.append(f"messages[0] should be the system prompt, got {sent[0]}")
        if not (sent[1]["role"] == "system"
                and sent[1]["content"] == f"CONVERSATION SO FAR: {kogane._active_conv_summary}"):
            failures.append(f"messages[1] should be the summary system message, got {sent[1]}")
        # window: system prompt + summary + (facts, if any) + current
        # context + at most _SUMMARY_WINDOW history messages. Facts is
        # conditional on whatever's in the DB this test run — cap at 4
        # fixed system-level messages rather than guess its exact state.
        if len(sent) > 4 + kogane._SUMMARY_WINDOW:
            failures.append(f"request carried {len(sent)} messages, "
                             f"expected <= {4 + kogane._SUMMARY_WINDOW}")
        if len(kogane.conversation_history) > kogane._SUMMARY_WINDOW:
            failures.append(f"conversation_history not trimmed to _SUMMARY_WINDOW: {len(kogane.conversation_history)}")
        return (not failures, "; ".join(failures))
    finally:
        kogane.groq_client = orig_client
        kogane._active_conv_summary, kogane._active_conv_id = orig_summary, orig_active
        kogane.conversation_history.clear()


def test_no_summary_no_injection(kogane):
    """When no summary exists yet (fresh conversation), no CONVERSATION
    SO FAR message should be sent — the static system prompt is still
    followed by the unconditional facts/context messages (SP3: those
    are ALWAYS present, just never a summary with nothing to summarize)."""
    kogane.conversation_history.clear()
    orig_summary = kogane._active_conv_summary
    kogane._active_conv_summary = ""
    orig_client = kogane.groq_client
    round1 = [text_chunk("Hi!"), finish_chunk("stop")]
    kogane.groq_client = FakeGroqClient([round1])
    try:
        kogane.ask_groq("hey", "hey", _noop, _noop)
        sent = kogane.groq_client.chat.completions.calls[0]["messages"]
        ok = (sent[0]["role"] == "system" and sent[-1]["role"] == "user"
              and not any(m.get("content", "").startswith("CONVERSATION SO FAR")
                          for m in sent))
        return ok, "" if ok else f"messages={sent}"
    finally:
        kogane.groq_client = orig_client
        kogane._active_conv_summary = orig_summary
        kogane.conversation_history.clear()


def test_rolling_summary(kogane):
    checks = [
        ("due-slice-cadence", test_due_summary_slice(kogane)),
        ("summary-injection-and-window", test_summary_injection_and_window(kogane)),
        ("no-summary-no-injection", test_no_summary_no_injection(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 7: tool-schema gating (context diet) ─────────────────────
def test_tool_schema_gating(kogane):
    failures = []
    cases = [
        ("hey", set()),
        ("play some asake", {"play", "media_control", "reconnect_spotify"}),
        ("remind me in 10 minutes to check the oven", {"set_reminder"}),
        ("put a birthday event on my calendar",
         {"create_calendar_event", "set_calendar_provider", "delete_calendar_event"}),
        ("send an email to bob@example.com", {"send_email", "compose_email"}),
        ("write a docx file about penguins", {"create_document", "read_document"}),
        ("what did i copy just now", {"read_clipboard"}),
        ("forget that I like coffee", {"forget_fact"}),
        ("google the weather", {"search_web"}),
        ("make Kogane start with windows", {"start_with_windows"}),
    ]
    for msg, expected_gated in cases:
        specs = kogane._select_tool_specs(msg)
        names = {s["function"]["name"] for s in specs}
        core_missing = set(kogane._CORE_TOOL_NAMES) - names
        if core_missing:
            failures.append(f"{msg!r}: missing core tools {core_missing}")
        gated_present = names - set(kogane._CORE_TOOL_NAMES)
        if gated_present != expected_gated:
            failures.append(f"{msg!r}: expected gated {expected_gated} got {gated_present}")
    if kogane._select_tool_specs("hey") and len(kogane._select_tool_specs("hey")) != len(kogane._CORE_TOOL_NAMES):
        failures.append("smalltalk message pulled in extra schemas")
    return (not failures, "; ".join(failures))


def test_tool_gate_word_boundaries(kogane):
    """Gate keywords must match on \\b...\\b word boundaries, not as a bare
    substring — "play" must not fire on "display", "forget" must not fire
    on "unforgettable", "event" must not fire on "eventually". Paired with
    positive cases using the same words as genuine whole words, so this
    also catches an over-eager fix that breaks real matches."""
    failures = []
    negative_cases = [
        "let's display the results on screen",   # "play" inside "display"
        "that concert was truly unforgettable",  # "forget" inside "unforgettable"
        "we'll figure it out eventually",         # "event" inside "eventually"
        "the airplane just landed",               # illustrative: no "plan" keyword gate exists,
                                                    # but confirms substrings generally don't leak
        "open vscode please",                      # illustrative: no "vs" keyword gate exists
    ]
    for msg in negative_cases:
        specs = kogane._select_tool_specs(msg)
        gated = {s["function"]["name"] for s in specs} - set(kogane._CORE_TOOL_NAMES)
        if gated:
            failures.append(f"{msg!r}: expected no gated tools, got {gated}")

    positive_cases = [
        ("let's play some music", {"play", "media_control", "reconnect_spotify"}),
        ("forget my last message", {"forget_fact"}),
        ("add a calendar event for tomorrow",
         {"create_calendar_event", "set_calendar_provider", "delete_calendar_event"}),
        ("remind me in 2 hours", {"set_reminder"}),
        ("remind me in 90 mins", {"set_reminder"}),
    ]
    for msg, expected_gated in positive_cases:
        specs = kogane._select_tool_specs(msg)
        gated = {s["function"]["name"] for s in specs} - set(kogane._CORE_TOOL_NAMES)
        if gated != expected_gated:
            failures.append(f"{msg!r}: expected gated {expected_gated} got {gated}")
    return (not failures, "; ".join(failures))


# ── section 8: perceived latency (pre-tool status + turn telemetry) ───
def test_pre_tool_status(kogane):
    """A slow tool (web_answers) must emit its progress cue BEFORE running,
    not just report the result after — that's the within-300ms cue for
    tool chains. Mocks tool_web_answers so no network call happens."""
    orig_web_answers = kogane.tool_web_answers
    kogane.tool_web_answers = lambda query, freshness="": "Paris is the capital of France."
    statuses = []
    try:
        result = kogane._run_tool("web_answers", {"query": "capital of France"},
                                   statuses.append, _noop, "capital of France")
        ok = (len(statuses) == 2
              and statuses[0] == kogane._mark_process("searching the web…")
              and "searched the web" in statuses[1]
              and result == "Paris is the capital of France.")
        return ok, "" if ok else f"statuses={statuses} result={result!r}"
    finally:
        kogane.tool_web_answers = orig_web_answers


def test_turn_telemetry_format(kogane):
    """_log_turn_telemetry must (a) only fire for turns _on_send actually
    started (never for the unrelated screen-snip flow's shared _on_error),
    and (b) print all three timing fields plus a request-size hint once
    t_first_token crosses 800ms."""
    import io, contextlib
    failures = []

    class _FakeSendBtn:
        def setEnabled(self, *a): pass
        def set_thinking(self, *a): pass

    class _FakeWrap:
        def show(self): pass
        def hide(self): pass

    class _FakeBubble:
        def start(self): pass
        def stop(self): pass

    class _Harness:
        _turn_t0 = 0.0
        _turn_active = False
        _turn_indicator_ms = None
        _turn_first_token_ms = None
        _locked = False
        _send_btn = _FakeSendBtn()
        _thinking_wrap = _FakeWrap()
        _typing_bubble = _FakeBubble()
        _THINKING_BOB_SPEED = 1.0
        _DEFAULT_BOB_SPEED = 1.0
        _set_thinking = kogane.KoganeWindow._set_thinking
        _log_turn_telemetry = kogane.KoganeWindow._log_turn_telemetry
        def _scroll_to_bottom(self): pass
        def _update_send_enabled(self): pass
        def _clear_process_status_line(self): pass

    h = _Harness()
    orig_singleshot = kogane.QTimer.singleShot
    kogane.QTimer.singleShot = staticmethod(lambda *a, **k: None)
    # This test exercises the PRINTED line only — SP1's aggregation has
    # its own dedicated test with its own CSV isolation; stub it here so
    # fabricated timing values never touch the real session list or the
    # real latency_log.csv on disk.
    orig_record = kogane.record_turn_latency
    kogane.record_turn_latency = lambda *a, **k: None
    try:
        # Turn never actually sent (_turn_active stays False) — must be silent.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            h._log_turn_telemetry()
        if buf.getvalue():
            failures.append(f"logged telemetry for an inactive turn: {buf.getvalue()!r}")

        # A real send: indicator + first token + completion, all fast.
        h._turn_t0 = kogane._time.time()
        h._turn_active = True
        h._turn_indicator_ms = None
        h._turn_first_token_ms = None
        h._set_thinking(True)
        h._turn_first_token_ms = 42.0
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            h._log_turn_telemetry()
        out = buf.getvalue()
        if not re.search(r"t_indicator=\d+ms t_first_token=42ms t_complete=\d+ms", out):
            failures.append(f"unexpected fast-turn telemetry line: {out!r}")
        if "schemas" in out:
            failures.append(f"fast turn should not carry a request-size hint: {out!r}")
        if h._turn_active:
            failures.append("_turn_active should reset to False after logging")

        # No indicator ever shown (instant reply, _turn_indicator_ms stays
        # None) — must print "t_indicator=n/a", never the "n/ams" bug
        # (the "ms" suffix used to be appended unconditionally outside the
        # None-check in the f-string).
        h._turn_t0 = kogane._time.time()
        h._turn_active = True
        h._turn_indicator_ms = None
        h._turn_first_token_ms = 30.0
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            h._log_turn_telemetry()
        out = buf.getvalue()
        if "n/ams" in out:
            failures.append(f"n/a case must not print 'n/ams': {out!r}")
        if "t_indicator=n/a " not in out:
            failures.append(f"expected 't_indicator=n/a' (bare, no 'ms' suffix): {out!r}")

        # A slow first token: request-size hint must be appended.
        kogane._LAST_REQUEST_TELEMETRY["schemas"] = 9
        kogane._LAST_REQUEST_TELEMETRY["chars"] = 12345
        h._turn_t0 = kogane._time.time()
        h._turn_active = True
        h._turn_indicator_ms = 50.0
        h._turn_first_token_ms = 950.0
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            h._log_turn_telemetry()
        out = buf.getvalue()
        if not ("9 schemas" in out and "12345 chars" in out):
            failures.append(f"slow first-token line missing request-size hint: {out!r}")
    finally:
        kogane.QTimer.singleShot = orig_singleshot
        kogane.record_turn_latency = orig_record
    return (not failures, "; ".join(failures))


def test_perceived_latency(kogane):
    checks = [
        ("pre-tool-status", test_pre_tool_status(kogane)),
        ("turn-telemetry-format", test_turn_telemetry_format(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 8c: SP1 — LATENCY BASELINE + SESSION REPORT ────────────────
def test_median_percentile(kogane):
    failures = []
    if kogane._median([]) != 0.0:
        failures.append("median of empty list should be 0.0")
    if kogane._median([5]) != 5:
        failures.append("median of single value wrong")
    if kogane._median([1, 2, 3, 4]) != 2.5:
        failures.append(f"median of [1,2,3,4] should be 2.5, got {kogane._median([1, 2, 3, 4])}")
    if kogane._percentile([], 95) != 0.0:
        failures.append("percentile of empty list should be 0.0")
    p95 = kogane._percentile(list(range(1, 101)), 95)
    if not (94 <= p95 <= 96):
        failures.append(f"p95 of 1..100 should be ~95, got {p95}")
    return (not failures, "; ".join(failures))


def test_build_session_latency_report(kogane):
    failures = []
    empty = kogane.build_session_latency_report([])
    if "no turns recorded" not in empty:
        failures.append(f"empty report should say so plainly: {empty!r}")

    rows = [
        {"turn_type": "chat", "t_first_token_ms": 300, "t_complete_ms": 900,
         "retries_used": 0, "model_used": "m"},
        {"turn_type": "chat", "t_first_token_ms": 1200, "t_complete_ms": 2000,
         "retries_used": 1, "model_used": "m"},
        {"turn_type": "tool", "t_first_token_ms": 400, "t_complete_ms": 1500,
         "retries_used": 0, "model_used": "m"},
        {"turn_type": "fast-path", "t_first_token_ms": "", "t_complete_ms": 50,
         "retries_used": 0, "model_used": ""},
        {"turn_type": "vision", "t_first_token_ms": 600, "t_complete_ms": 3000,
         "retries_used": 0, "model_used": "v"},
    ]
    report = kogane.build_session_latency_report(rows)
    for kind in ("chat", "tool", "fast-path", "vision"):
        if kind not in report:
            failures.append(f"report missing the {kind!r} bucket: {report!r}")
    if "n=2" not in report:
        failures.append(f"expected chat n=2 in report: {report!r}")
    if "total turns=5" not in report:
        failures.append(f"expected total turns=5: {report!r}")
    if "total retries=1" not in report:
        failures.append(f"expected total retries=1: {report!r}")
    # chat: one turn over 800ms (1200), one under (300) -> 50%
    if "over_800ms=50%" not in report:
        failures.append(f"expected chat over_800ms=50%: {report!r}")
    return (not failures, "; ".join(failures))


def test_record_turn_latency_and_csv(kogane):
    """Append-only CSV survives restarts (a real temp file, isolated from
    the project's real latency_log.csv) — a header written once, each
    call appends one row, and a None t_first_token (a fast-path turn
    with no model round-trip) writes as an empty CSV field, not the
    string 'None'."""
    import tempfile
    failures = []
    orig_path = kogane._LATENCY_CSV_PATH
    orig_rows = list(kogane._SESSION_TURNS)
    tmp_csv = kogane.os.path.join(tempfile.mkdtemp(), "latency_test.csv")
    kogane._LATENCY_CSV_PATH = tmp_csv
    kogane._SESSION_TURNS.clear()
    try:
        kogane.record_turn_latency("chat", 300.0, 900.0, 0, "model-a")
        kogane.record_turn_latency("tool", None, 1200.0, 1, "model-a")
        if len(kogane._SESSION_TURNS) != 2:
            failures.append(f"expected 2 in-memory rows, got {len(kogane._SESSION_TURNS)}")
        if not kogane.os.path.exists(tmp_csv):
            failures.append("CSV file was never created")
        else:
            with open(tmp_csv, encoding="utf-8") as f:
                lines = f.read().strip().splitlines()
            if len(lines) != 3:   # header + 2 rows
                failures.append(f"expected header + 2 CSV rows, got {len(lines)}: {lines}")
            elif not lines[0].startswith("timestamp,turn_type"):
                failures.append(f"missing/wrong CSV header: {lines[0]!r}")
            elif "" not in lines[2].split(","):
                failures.append(f"a None t_first_token should write as an "
                                 f"empty CSV field: {lines[2]!r}")
    finally:
        kogane._LATENCY_CSV_PATH = orig_path
        kogane._SESSION_TURNS.clear()
        kogane._SESSION_TURNS.extend(orig_rows)
    return (not failures, "; ".join(failures))


def test_stats_fastpath_matcher(kogane):
    failures = []
    positive = ["kogane stats", "Kogane Stats.", "kogane stats!", "kogane stats?"]
    negative = ["kogane stats please", "stats", "kogane statistics"]
    for t in positive:
        if not kogane._match_stats_fastpath(t):
            failures.append(f"expected match for {t!r}")
    for t in negative:
        if kogane._match_stats_fastpath(t):
            failures.append(f"expected no match for {t!r}")
    return (not failures, "; ".join(failures))


def test_latency_baseline_session_report(kogane):
    checks = [
        ("median/percentile helpers", test_median_percentile(kogane)),
        ("session report aggregation", test_build_session_latency_report(kogane)),
        ("record_turn_latency + CSV append", test_record_turn_latency_and_csv(kogane)),
        ("'kogane stats' fast-path matcher", test_stats_fastpath_matcher(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 8b: STATUS-LINE QUIETING (process vs outcome classification) ─
def test_status_classification_roundtrip(kogane):
    failures = []
    marked = kogane._mark_process("searching the web…")
    if not kogane._is_process_status(marked):
        failures.append(f"a marked string must classify as process: {marked!r}")
    if kogane._process_status_text(marked) != "searching the web…":
        failures.append(f"unmarking should return the original plain text, "
                         f"got {kogane._process_status_text(marked)!r}")
    if kogane._is_process_status("Spotify reconnected."):
        failures.append("a plain outcome string must never classify as process")
    return (not failures, "; ".join(failures))


def test_outcome_dedup_on_confirmed_action(kogane):
    """A confirmed ACTION_TOOL result (OK_PREFIX-marked) EITHER short-
    circuits into becoming the reply bubble verbatim OR gets restated by
    the model's own follow-up reply — either way its status_cb outcome
    call must be suppressed (else the panel shows the same text twice:
    once as a status line, once as the bubble).

    REGRESSION (STATUS LINE USES DISPLAY TEXT ticket): this used to also
    require is_first_tool_this_turn=True — wrong for a turn like "add an
    event tomorrow" that calls get_current_time BEFORE
    create_calendar_event: by the second call is_first_tool_this_turn was
    already False, so the raw ALL-CAPS outcome text ("OPENED A PREFILLED
    EVENT IN GOOGLE CALENDAR — NOT SAVED YET...") showed as a status line
    above the clean follow-up bubble saying the same thing normally.
    Suppression must fire purely from 'is this a confirmed ACTION_TOOL
    result', regardless of what ran earlier in the turn — modeled here by
    calling the SAME confirmed ACTION_TOOL twice and requiring BOTH calls
    to suppress. A non-ACTION_TOOL result must still show its own status
    line (unaffected by this fix)."""
    failures = []
    orig_startfile = kogane.os.startfile
    try:
        kogane.os.startfile = lambda target: None
        statuses = []
        kogane._run_tool("open_app", {"name": "notepad"}, statuses.append, _noop)
        if statuses:
            failures.append(f"a confirmed ACTION_TOOL call should suppress its "
                             f"outcome status line, got {statuses}")

        # Same confirmed ACTION_TOOL, standing in for "this is the turn's
        # SECOND tool call (e.g. after get_current_time)" — must ALSO be
        # suppressed, unlike the old is_first_tool_this_turn-gated bug.
        statuses2 = []
        kogane._run_tool("open_app", {"name": "notepad"}, statuses2.append, _noop)
        if statuses2:
            failures.append(f"a confirmed ACTION_TOOL call later in the turn must "
                             f"ALSO suppress its outcome status line, got {statuses2}")

        orig_pyperclip = kogane.pyperclip
        kogane.pyperclip = type("P", (), {"paste": staticmethod(lambda: "clip text")})()
        statuses3 = []
        try:
            kogane._run_tool("read_clipboard", {}, statuses3.append, _noop)
        finally:
            kogane.pyperclip = orig_pyperclip
        if not statuses3:
            failures.append("a non-ACTION_TOOL result must still show a status line")
    finally:
        kogane.os.startfile = orig_startfile
    return (not failures, "; ".join(failures))


def test_backup_brain_status_is_process(kogane):
    """The 429-fallback narration must be process-marked (terminal-only,
    never stacked in the panel) — the exact evidenced bug was this text
    baking its own dashes in, double-wrapped by StatusLine on render."""
    failures = []
    orig_stream = kogane._stream_chat_round
    try:
        kogane._stream_chat_round = lambda msgs, gate, tools, cancel_flag=None, model=None, \
            client=None, provider=None, reasoning_effort=None, escalated=False: \
            ("ok", None, None)
        statuses = []
        kogane._retry_on_fallback_chat_model(
            [], None, [], None, statuses.append, stream=True)
        if not statuses or not kogane._is_process_status(statuses[0]):
            failures.append(f"expected a process-marked backup-brain status, got {statuses}")
        elif "—" in kogane._process_status_text(statuses[0]):
            failures.append(f"plain process text must not bake in its own dashes: "
                             f"{kogane._process_status_text(statuses[0])!r}")
    finally:
        kogane._stream_chat_round = orig_stream
    return (not failures, "; ".join(failures))


def test_status_line_no_baked_dashes(kogane):
    """Source-level guard for the reported '— — thinking with my backup
    brain — —' bug: no status_cb call site may bake '—' into its own
    text — StatusLine (see its class docstring) is the sole place that
    wraps status text in dashes; a caller doing it too double-wraps.
    Reads kogane.py's own source rather than instantiating real Qt
    widgets (this suite never spins up a QApplication)."""
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    import re as _re
    failures = []
    # The bug is specifically WRAPPING (leading AND trailing dash, which
    # StatusLine's own "— ... —" wrap then doubles) — a single mid-
    # sentence em-dash used as ordinary punctuation ("Connect your
    # Spotify — I've opened the login page.") is fine and must not
    # false-positive here.
    wrap_re = _re.compile(r"^—.*—$")
    for call_re, label in ((r'status_cb\(\s*(?:_mark_process\()?\s*f?"([^"]*)"', "status_cb"),
                            (r'_add_status\(\s*f?"([^"]*)"', "_add_status")):
        for m in _re.finditer(call_re, src):
            text = m.group(1).strip()
            if wrap_re.match(text):
                line_no = src.count("\n", 0, m.start()) + 1
                failures.append(f"line {line_no}: {label} text double-wraps its "
                                 f"own dashes: {text!r}")
    return (not failures, "; ".join(failures))


def test_status_line_quieting(kogane):
    checks = [
        ("process/outcome classification round-trip", test_status_classification_roundtrip(kogane)),
        ("outcome de-dup on confirmed action (regardless of turn position)",
         test_outcome_dedup_on_confirmed_action(kogane)),
        ("backup-brain status is process-marked, plain text", test_backup_brain_status_is_process(kogane)),
        ("no status_cb/_add_status call site bakes in its own dashes",
         test_status_line_no_baked_dashes(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 9: action short-circuit ───────────────────────────────────
def test_short_circuit_single_action(kogane):
    """A turn with exactly one ACTION_TOOLS call that confirms success
    must skip the follow-up model call and hand back the tool's own
    string verbatim — the core anti-paraphrase guarantee ("Tems" must
    never come back as "Temas")."""
    import io, contextlib
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    kogane._run_tool = (lambda name, args, status_cb, reminder_cb, user_message="",
                         files_out=None, **_kw: "OK: Now playing 'Free Mind' by Tems.")
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="play",
                        arguments=json.dumps({"query": "tems", "kind": "track"}))),
        finish_chunk("tool_calls"),
    ]
    client = FakeGroqClient([round1])
    kogane.groq_client = client
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq("play tems", "play tems", _noop, _noop)
        ok = (reply == "Now playing 'Free Mind' by Tems."
              and len(client.chat.completions.calls) == 1
              and "[Kogane] short-circuit: play_music" in buf.getvalue())
        return ok, "" if ok else (f"reply={reply!r} "
                                   f"api_calls={len(client.chat.completions.calls)} "
                                   f"stdout={buf.getvalue()!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_short_circuit_skips_non_action_tools(kogane):
    """web_answers isn't in ACTION_TOOLS — it needs synthesis, so the
    follow-up call must still happen even for a single-tool turn.
    (G1 NOTE: a NAMED-ENTITY question like the old "what's the capital
    of Mongolia" fixture is now correctly intercepted by hard grounding
    before this loop even runs — see test_hard_grounding_g1 — so this
    uses an ordinary non-entity info request instead, to keep testing
    THIS mechanism in isolation.)"""
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    kogane._run_tool = (lambda name, args, status_cb, reminder_cb, user_message="",
                         files_out=None, **_kw: "some search snippet")
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="web_answers",
                        arguments=json.dumps({"query": "current exchange rate usd to eur"}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [text_chunk("The current rate is about 0.92 euros per dollar."), finish_chunk("stop")]
    client = FakeGroqClient([round1, round2])
    kogane.groq_client = client
    try:
        reply = kogane.ask_groq("check the current exchange rate please",
                                 "check the current exchange rate please", _noop, _noop)
        ok = (reply == "The current rate is about 0.92 euros per dollar."
              and len(client.chat.completions.calls) == 2)
        return ok, "" if ok else f"reply={reply!r} api_calls={len(client.chat.completions.calls)}"
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_short_circuit_skips_multi_tool_rounds(kogane):
    """Two tool calls in one round (a multi-tool turn) must still get the
    follow-up call, even though both happen to be ACTION_TOOLS."""
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        # OK-PREFIXED (matches the real tool_open_app/tool_media_control
        # convention — a confirmed success always carries it): the new
        # generalized action-fabrication guard treats an unprefixed result
        # as unconfirmed and would otherwise replace round 2's honest
        # "skipped to the next track" claim, which is exactly what a real,
        # confirmed tool_media_control success looks like.
        return (f"{kogane._OK_PREFIX}Opened notepad." if name == "open_app"
                else f"{kogane._OK_PREFIX}Media key pressed: next.")

    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(
            _FakeToolCallDelta(0, id="call_1", name="open_app",
                                arguments=json.dumps({"name": "notepad"})),
            _FakeToolCallDelta(1, id="call_2", name="media_control",
                                arguments=json.dumps({"action": "next"})),
        ),
        finish_chunk("tool_calls"),
    ]
    round2 = [text_chunk("Opened Notepad and skipped to the next track."), finish_chunk("stop")]
    client = FakeGroqClient([round1, round2])
    kogane.groq_client = client
    try:
        reply = kogane.ask_groq("open notepad and skip the song",
                                 "open notepad and skip the song", _noop, _noop)
        ok = (reply == "Opened Notepad and skipped to the next track."
              and len(client.chat.completions.calls) == 2)
        return ok, "" if ok else f"reply={reply!r} api_calls={len(client.chat.completions.calls)}"
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_short_circuit_skips_on_failure(kogane):
    """A failed/fallback action-tool result must never be short-circuited
    — only a CONFIRMED success skips the follow-up call."""
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    kogane._run_tool = (lambda name, args, status_cb, reminder_cb, user_message="",
                         files_out=None, **_kw: "Could not open notepad: file not found")
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="open_app",
                        arguments=json.dumps({"name": "notepad"}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [text_chunk("I couldn't open Notepad — the file wasn't found."), finish_chunk("stop")]
    client = FakeGroqClient([round1, round2])
    kogane.groq_client = client
    try:
        reply = kogane.ask_groq("open notepad", "open notepad", _noop, _noop)
        ok = (reply == "I couldn't open Notepad — the file wasn't found."
              and len(client.chat.completions.calls) == 2)
        return ok, "" if ok else f"reply={reply!r} api_calls={len(client.chat.completions.calls)}"
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_is_confirmed_action_success(kogane):
    """The success check is now a pure _OK_PREFIX marker lookup, not
    per-tool wording heuristics — cases mirror the ACTUAL strings the
    real tool functions return today (each tool prefixes 'OK: ' itself,
    only at a confirmed-success return point; failures/fallbacks never
    carry it)."""
    cases = [
        ("OK: Now playing 'Money Trees' by Kendrick Lamar.", True),
        ("OK: Playing more Burna Boy from your recent listening.", True),
        ("Couldn't start playback (Spotify returned 404) — opened it instead.", False),
        ("OK: Paused.", True),
        ("OK: Skipped to next track.", True),
        ("OK: Media key pressed: next.", True),
        ("next failed — say 'reconnect spotify' to re-link.", False),
        ("Media control unavailable on this system.", False),
        ("OK: Reminder set: 'check oven' in 10 minutes (saved — survives restarts).", True),
        ("Invalid minutes value.", False),
        ("A reminder for 'check oven' is already pending (fires at 10:00). Not duplicated.", False),
        ("OK: Opened notepad.", True),
        ("Couldn't find an app called 'calendar' on this machine.", False),
        ("OK: Opened example.com in your browser.", True),
        ("Could not open the browser: no handler", False),
        ("Ulaanbaatar is the capital of Mongolia.", False),
    ]
    failures = []
    for result, expected in cases:
        got = kogane._is_confirmed_action_success(result)
        if got != expected:
            failures.append(f"{result!r}: expected {expected} got {got}")
    return (not failures, "; ".join(failures))


def test_action_short_circuit(kogane):
    checks = [
        ("single-action-short-circuits", test_short_circuit_single_action(kogane)),
        ("non-action-tool-keeps-followup", test_short_circuit_skips_non_action_tools(kogane)),
        ("multi-tool-round-keeps-followup", test_short_circuit_skips_multi_tool_rounds(kogane)),
        ("failure-keeps-followup", test_short_circuit_skips_on_failure(kogane)),
        ("confirmed-success-classifier", test_is_confirmed_action_success(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── COMPOUND COMMANDS DROPPED BY SHORT-CIRCUIT (pending_queue section 5) ──
def test_compound_intent_detection_table(kogane):
    """_compound_intent_count/_is_compound_request (STRUCTURAL COMPOUND
    DETECTION ticket, verb-agnostic): >=2 structural clauses — split on
    and/then/also/plus/after-that, commas, and semicolons, then filtered
    to clauses carrying real content beyond a small closed filler-word
    set — means COMPOUND; 0 or 1 clauses does not. No tool-verb list is
    involved in this decision at all (see test_compound_unrecognized_
    verb_still_executes for the proof). Includes: the "then" regression
    guard ("play money trees then something else" must stay single —
    "something else" is pure filler, the trailing object of "play", not
    an independent clause); the reported bug's own bare-comma case
    ("bring up X on youtube, play the video" — no and/then at all); and
    two adjective-list false-positive guards (a comma/and joining two
    adjectives of the SAME noun, not two clauses) that a naive comma/and
    split would wrongly flag — these stay non-compound because nothing
    downstream (the short-circuit guard, the re-entry) needs perfect
    precision here per CLAUDE.md rule 12, but the table still documents
    which shapes segmentation gets right vs merely tolerates."""
    positive = [
        "open notepad and add my details",
        "open spotify and play burna boy",
        "search for asake then open the article",
        "write a note and send it to leah",
        "set a reminder and queue some jazz",
        "create a document and read it back to me",
        "snip this and search for the answer",
        "call mom and draft an email to her",
        "bring up a discussion on youtube about feminism, play the video",
        "fire up spotify and set a reminder in 10 minutes",
    ]
    negative = [
        "play burna boy",
        "open notepad",
        "what's the capital of Mongolia",
        "search for asake",
        "play money trees then something else",
        "give me a detailed explanation of the lyrics of tumo weto by mavo",
    ]
    failures = []
    for text in positive:
        if not kogane._is_compound_request(text):
            failures.append(f"expected compound: {text!r} "
                             f"(count={kogane._compound_intent_count(text)})")
    for text in negative:
        if kogane._is_compound_request(text):
            failures.append(f"expected NOT compound: {text!r} "
                             f"(count={kogane._compound_intent_count(text)})")
    if len(positive) + len(negative) < 10:
        failures.append("expected >=10 total cases")
    return (not failures, "; ".join(failures))


def test_compound_reentry_never_fires_on_pure_question(kogane):
    """STATE-GATED FALLBACK: a message that segments into >=2 structural
    clauses purely from an ordinary comma inside a single analytical
    question ("why does X happen, compare with Y") must never be
    treated as having a dropped action when the turn produced ZERO tool
    calls — there is no execution evidence to justify inventing one.
    _unaddressed_compound_clauses's unknown-verb fallback only applies
    once the turn has ALREADY produced at least one genuine tool call
    (see its own docstring)."""
    text = "why does OSPF elect a DR, compare with point-to-point"
    failures = []
    segs = kogane._split_compound_clauses(text)
    if len(segs) < 2:
        failures.append(f"test assumption broken: expected >=2 segments, got {segs!r}")
    unaddressed = kogane._unaddressed_compound_clauses(text, [])
    if unaddressed:
        failures.append(f"zero tool calls this turn must never yield unaddressed "
                         f"clauses, got {unaddressed!r}")
    return (not failures, "; ".join(failures))


def test_compound_segmentation_end_to_end(kogane):
    """STRUCTURAL COMPOUND DETECTION, end-to-end: the reported bug's own
    input — 'bring up a discussion on youtube about feminism, play the
    video' — segments into 2 structural clauses (a bare comma, no and/
    then at all) and, run for real through the round loop, BOTH clauses
    execute. Verb-counting used to undercount this to 1 ("bring up"
    matched no verb in the old list, only "play" did), which silently
    disabled the short-circuit guard's compound suppression AND the
    re-entry mechanism — the second clause was dropped, not skipped by
    the model. Mocked at the _run_tool boundary so this proves the ROUND
    LOOP's own gating, not just the segmentation function in isolation."""
    import io, contextlib
    text = "bring up a discussion on youtube about feminism, play the video"
    failures = []
    segs = kogane._split_compound_clauses(text)
    if len(segs) != 2:
        failures.append(f"expected 2 structural segments, got {segs!r}")

    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    calls = []

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        calls.append(name)
        if name == "open_url":
            return "OK: Opened youtube.com in your browser."
        if name == "play":
            return "OK: Playing 'Feminism Explained' on YouTube."
        return "ok"

    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="open_url",
                        arguments=json.dumps({"url": "https://youtube.com"}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_2", name="play",
                        arguments=json.dumps({"query": "feminism discussion"}))),
        finish_chunk("tool_calls"),
    ]
    round3 = [text_chunk("Feminism discussion pulled up and the video's playing."),
              finish_chunk("stop")]
    client = FakeGroqClient([round1, round2, round3])
    kogane.groq_client = client
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            kogane.ask_groq(text, text, _noop, _noop)
        out = buf.getvalue()
        if calls != ["open_url", "play"]:
            failures.append(f"expected both clauses to execute in order, got {calls!r}")
        if "short-circuit: open_url" in out:
            failures.append("open_url must NOT short-circuit on a compound turn — "
                             "that's exactly how the second clause got dropped")
        if len(client.chat.completions.calls) != 3:
            failures.append(f"expected exactly 3 model rounds, got "
                             f"{len(client.chat.completions.calls)}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_compound_single_intent_no_regression(kogane):
    """FAIL-SAFE, NOT EAGER (CLAUDE.md rule 12): a genuinely single-
    intent turn (one structural clause) must still short-circuit in
    exactly ONE model round — the segmentation-based compound guard
    must never cost an ordinary single-action turn an extra round-trip.
    round2 is deliberately left unqueued, so an accidental extra round
    raises loudly instead of silently passing; the elapsed time is
    printed as timing evidence."""
    import io, contextlib, time
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        if name == "open_app":
            return "OK: Opened Notepad."
        return "ok"

    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="open_app",
                        arguments=json.dumps({"name": "notepad"}))),
        finish_chunk("tool_calls"),
    ]
    client = FakeGroqClient([round1])   # round2 deliberately unqueued
    kogane.groq_client = client
    failures = []
    try:
        buf = io.StringIO()
        t0 = time.perf_counter()
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq("open notepad", "open notepad", _noop, _noop)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        out = buf.getvalue()
        if len(client.chat.completions.calls) != 1:
            failures.append(f"expected exactly 1 model round, got "
                             f"{len(client.chat.completions.calls)}")
        if "short-circuit: open_app" not in out:
            failures.append(f"expected the short-circuit to fire, got {out!r}")
        if reply != "Opened Notepad.":
            failures.append(f"expected the short-circuited tool text verbatim, got {reply!r}")
        print(f"[test] single-intent short-circuit timing: {elapsed_ms:.2f}ms, "
              f"{len(client.chat.completions.calls)} model round(s)")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_compound_unrecognized_verb_still_executes(kogane):
    """VERB-AGNOSTIC BY DESIGN: 'fire up spotify' uses a lead-in verb
    _TOOL_VERB_RE has never heard of — only the closed, deliberately
    small verb->tool map is used for SPECIFIC re-entry matching (see
    _clause_expected_tools's own docstring), and the compound path no
    longer depends on it at all. Segmentation alone (2 structural
    clauses joined by "and") is what keeps the short-circuit from
    ending the turn after the first tool call, giving the model room to
    execute BOTH clauses — proving the mechanism doesn't need to
    recognize "fire up" as anything in particular."""
    import io, contextlib
    text = "fire up spotify and set a reminder in 10 minutes"
    failures = []
    if kogane._TOOL_VERB_RE.search("fire up"):
        failures.append("test assumption broken: 'fire up' must NOT be a "
                         "recognized tool verb, or this test proves nothing")
    segs = kogane._split_compound_clauses(text)
    if len(segs) != 2:
        failures.append(f"expected 2 structural segments, got {segs!r}")

    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    calls = []

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        calls.append(name)
        if name == "open_app":
            return "OK: Opened Spotify."
        if name == "set_reminder":
            return "OK: Reminder set: 'Reminder' in 10 minutes (saved — survives restarts)."
        return "ok"

    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="open_app",
                        arguments=json.dumps({"name": "spotify"}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_2", name="set_reminder",
                        arguments=json.dumps({"minutes": 10, "message": "Reminder"}))),
        finish_chunk("tool_calls"),
    ]
    round3 = [text_chunk("Spotify's open and the reminder's set."), finish_chunk("stop")]
    client = FakeGroqClient([round1, round2, round3])
    kogane.groq_client = client
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            kogane.ask_groq(text, text, _noop, _noop)
        out = buf.getvalue()
        if calls != ["open_app", "set_reminder"]:
            failures.append(f"expected BOTH clauses to execute despite the "
                             f"unrecognized 'fire up' verb, got {calls!r}")
        if "short-circuit: open_app" in out:
            failures.append("open_app must not short-circuit away the second "
                             "clause on a compound turn")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_compound_short_circuit_guard(kogane):
    """SHORT-CIRCUIT GUARD: a compound turn's first tool call finishing
    at turn_tool_calls length 1 must NOT short-circuit the turn — the
    reported bug ("open notepad and add my details" -> only open_app ran)
    — the loop must keep going so the model's second intent gets its own
    round. Three API calls expected: two single-tool-call rounds plus the
    model's own final summary round (no cap hit, only 2 actions)."""
    import io, contextlib
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        if name == "open_app":
            return "OK: Opened notepad."
        if name == "set_reminder":
            return "OK: Reminder set: 'check details' in 10 minutes (saved — survives restarts)."
        return "ok"

    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="open_app",
                        arguments=json.dumps({"name": "notepad"}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_2", name="set_reminder",
                        arguments=json.dumps({"message": "check details", "minutes": 10}))),
        finish_chunk("tool_calls"),
    ]
    round3 = [text_chunk("Opened Notepad and set a reminder for 10 minutes."),
              finish_chunk("stop")]
    client = FakeGroqClient([round1, round2, round3])
    kogane.groq_client = client
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq("open notepad and set a reminder in 10 minutes",
                                     "open notepad and set a reminder in 10 minutes",
                                     _noop, _noop)
        out = buf.getvalue()
        ok = (reply == "Opened Notepad and set a reminder for 10 minutes."
              and len(client.chat.completions.calls) == 3
              and "[Kogane] short-circuit:" not in out
              and "[Kogane] compound request: 2 intents detected" in out)
        return ok, "" if ok else (f"reply={reply!r} "
                                   f"api_calls={len(client.chat.completions.calls)} "
                                   f"stdout={out!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_compound_tool_call_cap(kogane):
    """COMPOUND TOOL-CALL CAP: bounds an uninterrupted compound loop at
    _COMPOUND_TOOL_CALL_CAP (4) genuine tool calls — the 4th call's round
    ends the turn immediately (no 5th API call for a model summary),
    replying with PROGRESS HONESTY (_progress_honesty_summary): what each
    action actually did, not a generic 'could not be completed'."""
    import io, contextlib
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    raw_results = {
        "open_app": "OK: Opened notepad.",
        "media_control": "OK: Media key pressed: next.",
        "set_reminder": "OK: Reminder set: 'check oven' in 5 minutes (saved — survives restarts).",
        "open_url": "OK: Opened example.com in your browser.",
    }

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        return raw_results[name]

    kogane._run_tool = fake_run_tool
    calls_seq = [
        ("open_app", {"name": "notepad"}),
        ("media_control", {"action": "next"}),
        ("set_reminder", {"message": "check oven", "minutes": 5}),
        ("open_url", {"url": "http://example.com"}),
    ]
    rounds = []
    for i, (name, args) in enumerate(calls_seq):
        rounds.append([
            toolcall_chunk(_FakeToolCallDelta(0, id=f"call_{i}", name=name,
                            arguments=json.dumps(args))),
            finish_chunk("tool_calls"),
        ])
    client = FakeGroqClient(rounds)
    kogane.groq_client = client
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq(
                "open notepad and play the next song and set a reminder and open a link",
                "open notepad and play the next song and set a reminder and open a link",
                _noop, _noop)
        expected = kogane._progress_honesty_summary(
            [(name, raw_results[name]) for name, _ in calls_seq])
        out = buf.getvalue()
        ok = (reply == expected
              and len(client.chat.completions.calls) == 4
              and "[Kogane] compound tool-call cap reached (4)" in out)
        return ok, "" if ok else (f"reply={reply!r} expected={expected!r} "
                                   f"api_calls={len(client.chat.completions.calls)} "
                                   f"stdout={out!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_compound_marker_never_survives(kogane):
    """COMPOUND PATH BYPASSES SANITIZER regression test (item 2): the
    existing leak-guard tests only ever exercised a SINGLE-tool-call turn
    — never a COMPOUND turn where the model's final synthesis round (after
    2+ tool calls already ran across 2 API rounds) parrots the internal
    '[Actions performed this turn: ...]' bookkeeping note back from its
    own context, as reported live: "set a reminder for 10 minutes to
    drink water, and also play some kendrick" -> bubble showed the raw
    marker block. Reproduces that exact 3-round shape (2 tool calls, then
    a final round whose text literally contains the marker) and asserts
    it never reaches the returned reply."""
    import io, contextlib
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        if name == "set_reminder":
            return "OK: Reminder set: 'drink water' in 10 minutes (saved — survives restarts)."
        if name == "play":
            return "OK: Now playing 'HUMBLE.' by Kendrick Lamar."
        return "ok"

    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="set_reminder",
                        arguments=json.dumps({"message": "drink water", "minutes": 10}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_2", name="play",
                        arguments=json.dumps({"query": "kendrick lamar"}))),
        finish_chunk("tool_calls"),
    ]
    leaked = ("Done! [Actions performed this turn: set_reminder: Reminder set: "
              "'drink water'...; play_music: Now playing 'HUMBLE.'...]")
    round3 = [text_chunk(leaked), finish_chunk("stop")]
    client = FakeGroqClient([round1, round2, round3])
    kogane.groq_client = client
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq(
                "set a reminder for 10 minutes to drink water, and also play some kendrick",
                "set a reminder for 10 minutes to drink water, and also play some kendrick",
                _noop, _noop)
        ok = "Actions performed this turn" not in reply and "[" not in reply
        return ok, "" if ok else f"reply={reply!r}"
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_compound_unverified_step_wording(kogane):
    """PER-STEP VERIFICATION (compound-path audit, items 3+4): "set a
    reminder for 10 minutes to drink water, and also play some kendrick"
    -> the reminder confirmed, Spotify never confirmed a device/playback
    — but the model's own follow-up round claimed a blanket "Now playing
    Kendrick Lamar from your recent listening" anyway (exact reported
    regression). A compound turn must never let a blanket model claim
    paper over an unconfirmed ACTION_TOOLS step — the per-step honesty
    summary replaces it and names the failure."""
    import io, contextlib
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    reminder_result = "OK: Reminder set: 'drink water' in 10 minutes (saved — survives restarts)."
    music_fail_result = "Couldn't start playback — no active Spotify device found."

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        if name == "set_reminder":
            return reminder_result
        if name == "play":
            return music_fail_result
        return "ok"

    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="set_reminder",
                        arguments=json.dumps({"message": "drink water", "minutes": 10}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_2", name="play",
                        arguments=json.dumps({"query": "kendrick lamar"}))),
        finish_chunk("tool_calls"),
    ]
    round3 = [text_chunk("Reminder set and Now playing Kendrick Lamar from your "
                          "recent listening!"),
              finish_chunk("stop")]
    client = FakeGroqClient([round1, round2, round3])
    kogane.groq_client = client
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq(
                "set a reminder for 10 minutes to drink water, and also play some kendrick",
                "set a reminder for 10 minutes to drink water, and also play some kendrick",
                _noop, _noop)
        expected = kogane._progress_honesty_summary(
            [("set_reminder", reminder_result), ("play_music", music_fail_result)])
        out = buf.getvalue()
        ok = (reply == expected
              and "Now playing Kendrick Lamar" not in reply
              and "couldn't finish this part" in reply.lower()
              and "[Kogane] compound guard: replaced synthesis reply" in out)
        return ok, "" if ok else f"reply={reply!r} expected={expected!r}"
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_max_rounds_fallback_routes_through_finalize(kogane):
    """BYPASS FIX (compound-path audit, item 1): the MAX_TOOL_ROUNDS-
    exhausted fallback used to 'return _progress_honesty_summary(...)'
    directly, skipping _finalize_turn_reply entirely — conversation_
    history never got the assistant turn appended, and any pending
    verify_out tags were silently dropped. Forces 5 rounds of the same
    deduped failing tool call (never short-circuits — the result never
    confirms success; never hits the compound cap — single-intent turn)
    and confirms both the reply and conversation_history are correct."""
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    fail_result = "Couldn't find that on Spotify."

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        return fail_result

    kogane._run_tool = fake_run_tool
    same_args = json.dumps({"query": "some obscure track"})
    one_round = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_x", name="play",
                        arguments=same_args)),
        finish_chunk("tool_calls"),
    ]
    client = FakeGroqClient([one_round] * kogane.MAX_TOOL_ROUNDS)
    kogane.groq_client = client
    try:
        reply = kogane.ask_groq("play some obscure track", "play some obscure track",
                                 _noop, _noop)
        expected = kogane._progress_honesty_summary([("play_music", fail_result)])
        history_ok = bool(
            kogane.conversation_history
            and kogane.conversation_history[-1]["role"] == "assistant"
            and kogane.conversation_history[-1]["content"].startswith(expected))
        ok = reply == expected and history_ok
        return ok, "" if ok else (f"reply={reply!r} expected={expected!r} "
                                   f"history_tail={kogane.conversation_history[-2:]!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_compound_clause_reentry_completes_skipped_intent(kogane):
    """COMPOUND PARTIAL-SUCCESS REPORTING (structural fix, not a prompt
    nudge): the model can stop calling tools after ONE clause without
    ever attempting the other — live-reproduced: "set a reminder in 10
    minutes and play kendrick" -> play_music fails, then the model's
    next round has NO tool_calls at all (a permission-seeking reply
    instead of calling set_reminder). The fix is a DETERMINISTIC diff of
    parsed clauses against turn_tool_calls, never a regex on the
    model's own wording — this script deliberately uses generic
    deferral text to prove the re-entry doesn't depend on any specific
    phrasing. Re-enters ONCE with the player's own verbatim unaddressed
    clause; the model then completes it."""
    import io, contextlib
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    music_fail = "Opened Spotify, but it hasn't registered as a playback device yet."
    reminder_ok = "OK: Reminder set: 'Reminder' in 10 minutes (saved — survives restarts)."

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        if name == "play":
            return music_fail
        if name == "set_reminder":
            return reminder_ok
        return "ok"

    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="play",
                        arguments=json.dumps({"query": "kendrick"}))),
        finish_chunk("tool_calls"),
    ]
    # The model stops calling tools here — no set_reminder call at all,
    # just a generic synthesis reply. The fix must never depend on this
    # wording, only on the clause diff.
    round2 = [text_chunk("Not sure — should I still set that reminder?"), finish_chunk("stop")]
    round3 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_2", name="set_reminder",
                        arguments=json.dumps({"minutes": 10, "message": "Reminder"}))),
        finish_chunk("tool_calls"),
    ]
    round4 = [text_chunk("Reminder set. Music failed to play."), finish_chunk("stop")]
    client = FakeGroqClient([round1, round2, round3, round4])
    kogane.groq_client = client
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq(
                "set a reminder in 10 minutes and play kendrick",
                "set a reminder in 10 minutes and play kendrick", _noop, _noop)
        out = buf.getvalue()
        expected = kogane._progress_honesty_summary(
            [("play_music", music_fail), ("set_reminder", reminder_ok)])
        ok = (reply == expected
              and "compound clause re-entry" in out
              and "unaddressed=['set a reminder in 10 minutes']" in out
              and "Reminder set" in reply)
        return ok, "" if ok else f"reply={reply!r} expected={expected!r} out={out!r}"
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_compound_clause_reentry_hard_cap_reports_honest_failure(kogane):
    """Same setup, but the model STILL doesn't call set_reminder even
    after the one forced re-entry — the clause must report as an
    honest failure through the EXISTING progress-honesty path, never
    silently dropped and never claimed as done. The hard cap (never a
    second re-entry) is confirmed by exactly 3 API calls total — round
    1, the skip, and the one re-entry — never a 4th."""
    import io, contextlib
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    music_fail = "Opened Spotify, but it hasn't registered as a playback device yet."

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        if name == "play":
            return music_fail
        return "ok"

    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="play",
                        arguments=json.dumps({"query": "kendrick"}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [text_chunk("Not sure — should I still set that reminder?"), finish_chunk("stop")]
    # Re-entry round: the model STILL never calls set_reminder.
    round3 = [text_chunk("Sorry, I'm not sure what to remind you about."),
              finish_chunk("stop")]
    client = FakeGroqClient([round1, round2, round3])
    kogane.groq_client = client
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq(
                "set a reminder in 10 minutes and play kendrick",
                "set a reminder in 10 minutes and play kendrick", _noop, _noop)
        out = buf.getvalue()
        ok = (len(client.chat.completions.calls) == 3
              and "compound clause re-entry" in out
              and "still unaddressed after the one re-entry" in out
              and "Never attempted" in reply
              and "set a reminder in 10 minutes" in reply
              and "Reminder set" not in reply
              and not reply.startswith(kogane._OK_PREFIX))
        return ok, "" if ok else (f"reply={reply!r} "
                                   f"api_calls={len(client.chat.completions.calls)} out={out!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_double_failure_report_gmail_clause_end_to_end(kogane):
    """CONFIRMED-A-DOUBLE-FAILURE ticket, live repro: "ok ill send t to
    aweegbuna@gmail.com, open it in my gmail" — ONE real compose_email
    call (provider='gmail') satisfies BOTH structural clauses ("send t
    to X" and "open it in my gmail" describe the same action), but the
    "open" verb maps to {open_app, open_url} in _CLAUSE_VERB_TOOL_MAP,
    not compose_email, so clause 2 used to look unaddressed. Combined
    with compose_email's success text never carrying _OK_PREFIX, the
    reported bug wrapped that real success AND a synthetic "never
    attempted" entry both in "I couldn't finish this part:" — a
    SUCCESSFUL Gmail compose reported as a double failure. Must now
    resolve in exactly 2 model rounds (no wasted re-entry) with the
    model's own natural reply intact, zero "I couldn't finish"/"Never
    attempted" wording anywhere."""
    import io, contextlib
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    gmail_ok = f"{kogane._OK_PREFIX}Gmail compose is opening in your browser."

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        if name == "compose_email":
            return gmail_ok
        return "ok"

    kogane._run_tool = fake_run_tool
    text = "ok ill send t to aweegbuna@gmail.com, open it in my gmail"
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="compose_email",
                        arguments=json.dumps({"to": "aweegbuna@gmail.com",
                                               "subject": "Following up",
                                               "body": "...", "provider": "gmail"}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [text_chunk("Done — Gmail's open with your draft ready to send."),
              finish_chunk("stop")]
    client = FakeGroqClient([round1, round2])
    kogane.groq_client = client
    failures = []
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq(text, text, _noop, _noop)
        out = buf.getvalue()
        if len(client.chat.completions.calls) != 2:
            failures.append(f"expected exactly 2 model rounds (no wasted re-entry), "
                             f"got {len(client.chat.completions.calls)}")
        if "compound clause re-entry" in out:
            failures.append("the satisfied 'open it in my gmail' clause must never "
                             "trigger a re-entry round")
        if "I couldn't finish this part" in reply:
            failures.append(f"a real success must never be reported as a failure: {reply!r}")
        if "Never attempted" in reply:
            failures.append(f"a satisfied clause must never be marked unattempted: {reply!r}")
        if reply != "Done — Gmail's open with your draft ready to send.":
            failures.append(f"expected the model's own natural reply untouched, got {reply!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_clause_satisfied_by_result_rescue(kogane):
    """FIX B unit coverage: a clause whose verb-derived expected-tool set
    doesn't intersect what ran can still be rescued by a CONFIRMED
    executed call's own result text sharing a distinctive word with it
    — but only when that evidence is real. A merely-attempted, FAILED
    call must never rescue anything (fail-safe, rule 12), and an
    unrelated clause with no shared distinctive word must stay
    unaddressed (guards against the rescue over-satisfying and silently
    dropping a genuinely separate action)."""
    failures = []
    gmail_ok = f"{kogane._OK_PREFIX}Gmail compose is opening in your browser."
    gmail_fail = "Could not open Gmail: some error"

    if not kogane._clause_satisfied_by_result("open it in my gmail",
                                                [("compose_email", gmail_ok)]):
        failures.append("a confirmed compose_email(gmail) call must satisfy "
                         "'open it in my gmail'")
    if kogane._clause_satisfied_by_result("open it in my gmail",
                                            [("compose_email", gmail_fail)]):
        failures.append("a FAILED (unconfirmed) call must never rescue a clause")
    if kogane._clause_satisfied_by_result("open spotify",
                                            [("compose_email", gmail_ok)]):
        failures.append("an unrelated clause must not be satisfied by a "
                         "same-turn but unrelated confirmed call")

    unaddressed = kogane._unaddressed_compound_clauses(
        "ok ill send t to aweegbuna@gmail.com, open it in my gmail",
        [("compose_email", gmail_ok)])
    if unaddressed:
        failures.append(f"the full repro message must have zero unaddressed "
                         f"clauses once compose_email confirmed success, got {unaddressed!r}")

    still_dropped = kogane._unaddressed_compound_clauses(
        "email dave, then open spotify",
        [("compose_email", gmail_ok)])
    if not any("spotify" in c for c in still_dropped):
        failures.append(f"a genuinely distinct, unattempted 'open spotify' clause "
                         f"must still be reported, got {still_dropped!r}")
    return (not failures, "; ".join(failures))


def test_clause_satisfied_by_result_rejects_partial_overlap(kogane):
    """RULE 12 FAIL-SAFE, tightened threshold: a false positive here
    silently drops a genuinely unaddressed clause — strictly worse than
    one extra honest "couldn't finish" report — so the rescue must fail
    toward REPORTING whenever a clause names anything the executed
    result doesn't actually confirm. "open spotify" and "open my
    spotify playlist doc" share the surface word 'spotify', but the
    second clause ALSO names 'playlist' — content open_app(spotify)'s
    own result never confirms — so it must still be reported as
    unattempted; a single shared word is not enough evidence. Contrast
    with a clause whose ONLY distinctive word IS fully confirmed
    ('gmail'), which is still rescued outright — the bar is full
    coverage of the clause's own content, not zero tolerance for
    matching at all."""
    failures = []
    spotify_ok = f"{kogane._OK_PREFIX}Opened Spotify."
    gmail_ok = f"{kogane._OK_PREFIX}Gmail compose is opening in your browser."

    if kogane._clause_satisfied_by_result(
            "open my spotify playlist doc", [("open_app", spotify_ok)]):
        failures.append("a clause naming MORE than what the result confirms "
                         "('playlist', on top of the shared 'spotify') must "
                         "never be rescued by a partial word overlap alone")

    if not kogane._clause_satisfied_by_result("open it in my gmail",
                                                [("compose_email", gmail_ok)]):
        failures.append("a clause whose ONE distinctive word is fully "
                         "confirmed must still be rescued (the fix must not "
                         "over-correct into never rescuing anything)")

    # Full pipeline, not just the rescue in isolation: clause 2 uses a
    # DIFFERENT verb ("read") than clause 1 ("open") so the PRIMARY
    # expected-tool check — same verb, same tool set, a separate and
    # pre-existing coarseness in _clause_expected_tools itself, out of
    # scope here — doesn't mask what's actually being tested; only the
    # rescue's own word-overlap decision determines the outcome.
    unaddressed = kogane._unaddressed_compound_clauses(
        "open spotify and read my spotify playlist doc",
        [("open_app", spotify_ok)])
    if not any("playlist doc" in c for c in unaddressed):
        failures.append(f"a distinct, never-attempted second action sharing "
                         f"only a surface word with the executed result must "
                         f"still be reported as unattempted, got {unaddressed!r}")
    return (not failures, "; ".join(failures))


def test_progress_honesty_summary_never_wraps_ok_marker_in_failure(kogane):
    """FIX A's own required test: no string carrying the _OK_PREFIX
    marker may ever end up inside the "I couldn't finish this part:"
    template — regardless of which tool produced it, ACTION_TOOLS or
    not. Exercises the exact reported shape (a confirmed compose_email
    success alongside a synthetic unattempted entry) plus a mixed
    ACTION_TOOLS success/failure pair."""
    failures = []

    def _assert_no_ok_in_failures(turn_tool_calls, label):
        summary = kogane._progress_honesty_summary(turn_tool_calls)
        for name, raw_result in turn_tool_calls:
            if raw_result.startswith(kogane._OK_PREFIX):
                stripped = kogane._strip_ok(raw_result)
                wrapped = f"I couldn't finish this part: {stripped}"
                if wrapped in summary:
                    failures.append(f"[{label}] OK-marked result for {name!r} ended up "
                                     f"inside the failure template: {summary!r}")

    gmail_ok = f"{kogane._OK_PREFIX}Gmail compose is opening in your browser."
    _assert_no_ok_in_failures(
        [("compose_email", gmail_ok),
         ("(unattempted)", "Never attempted — no tool call happened for 'x'.")],
        "reported bug shape")

    _assert_no_ok_in_failures(
        [("open_app", f"{kogane._OK_PREFIX}Opened Notepad."),
         ("play_music", "Couldn't start playback — no active Spotify device found.")],
        "mixed ACTION_TOOLS success/failure")

    # And the inverse direction (FIX C): a genuine ACTION_TOOLS failure
    # must still be labeled, never silently dropped into the neutral bucket.
    mixed = kogane._progress_honesty_summary(
        [("open_app", f"{kogane._OK_PREFIX}Opened Notepad."),
         ("play_music", "Couldn't start playback — no active Spotify device found.")])
    if "I couldn't finish this part: Couldn't start playback" not in mixed:
        failures.append(f"a genuine ACTION_TOOLS failure must still be labeled, "
                         f"got {mixed!r}")
    return (not failures, "; ".join(failures))


def test_progress_honesty_summary_non_action_tool_shown_neutrally(kogane):
    """FIX C: a tool outside ACTION_TOOLS that returns a genuine,
    honestly-worded result with no _OK_PREFIX marker (create_document,
    web_answers, research, ... — most tools never use that marker at
    all) must never be guessed at as a failure just for lacking a
    convention it was never using. Shown plainly instead, no verdict."""
    failures = []
    summary = kogane._progress_honesty_summary(
        [("create_document", "Created 'notes.docx' with 3 paragraphs.")])
    if "I couldn't finish this part:" in summary:
        failures.append(f"a non-ACTION_TOOLS result must never be wrapped in the "
                         f"failure template just for lacking _OK_PREFIX: {summary!r}")
    if "Created 'notes.docx' with 3 paragraphs." not in summary:
        failures.append(f"the tool's own honest text must still appear: {summary!r}")
    return (not failures, "; ".join(failures))


def test_compound_dropped_reminder_reports_once_honestly(kogane):
    """VERIFY case from the ticket, verbatim: "open notepad and set a
    reminder for 6" with the reminder never actually attempted (model
    defers, even after the one re-entry) — must still report honestly,
    in the player's own words, EXACTLY ONCE. Also guards against FIX B's
    rescue over-satisfying: open_app's unrelated "Opened Notepad." must
    share no distinctive word with the reminder clause, so it must NOT
    rescue it into looking satisfied."""
    import io, contextlib
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    notepad_ok = f"{kogane._OK_PREFIX}Opened Notepad."

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        if name == "open_app":
            return notepad_ok
        return "ok"

    kogane._run_tool = fake_run_tool
    text = "open notepad and set a reminder for 6"
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="open_app",
                        arguments=json.dumps({"name": "notepad"}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [text_chunk("What should the reminder say?"), finish_chunk("stop")]
    round3 = [text_chunk("Sorry, still not sure what to remind you about."),
              finish_chunk("stop")]
    client = FakeGroqClient([round1, round2, round3])
    kogane.groq_client = client
    failures = []
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq(text, text, _noop, _noop)
        count = reply.count("I couldn't finish this part:")
        if count != 1:
            failures.append(f"expected exactly ONE failure report, got {count} in {reply!r}")
        if "set a reminder for 6" not in reply:
            failures.append(f"the report must name the clause in the player's own "
                             f"words: {reply!r}")
        if "Never attempted" not in reply:
            failures.append(f"expected the honest never-attempted wording: {reply!r}")
        if "Opened Notepad." not in reply:
            failures.append(f"the real success must still be named: {reply!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_progress_honesty_successes_first(kogane):
    """A2 item 1: _progress_honesty_summary states successes before
    failures regardless of call order — the ticket's own example
    ('Reminder set... Spotify opened but...') is success-then-failure
    even though a compound turn's tool calls could run in either order."""
    failures = []
    # Failure called FIRST, success SECOND — output must still be
    # success-first (the interesting case call-order-preserving used to
    # get right by coincidence).
    out = kogane._progress_honesty_summary([
        ("play_music", "Couldn't start playback — no active Spotify device found."),
        ("set_reminder", f"{kogane._OK_PREFIX}Reminder set: 'drink water' in 10 minutes."),
    ])
    if not out.startswith("Reminder set:"):
        failures.append(f"success must come first regardless of call order: {out!r}")
    if "I couldn't finish this part:" not in out:
        failures.append(f"the failure must still be named: {out!r}")
    if out.index("Reminder set:") > out.index("I couldn't finish this part:"):
        failures.append(f"success text must precede the failure text: {out!r}")
    return (not failures, "; ".join(failures))


def test_reminder_label_scavenging_guard(kogane):
    """A2 item 2: a reminder clause with no explicit subject must not
    borrow text from a sibling clause — exact repro: 'set a reminder in
    10 minutes and play kendrick' -> the model fills message='play
    Kendrick' (borrowed from the OTHER clause). Within the clarify
    budget, this must ask what the reminder should say rather than
    trust it; once the budget is spent, a bare 'Reminder' — never the
    scavenged guess. A genuine subject in the reminder's own clause
    ('remind me to check the oven...') must still pass straight
    through, and a leading 'Reminder:' the model tacks on must never
    double up against the tool's own 'Reminder set: ' prefix."""
    failures = []
    orig_db_path = kogane.DB_PATH
    orig_budget = dict(kogane._clarify_asks_by_conv)
    orig_active = kogane._active_conv_id
    # ISOLATION: _request_clarify (fired by check (a) below) arms the
    # REAL global _pending_clarify — never cleaned up, it sits armed for
    # the rest of the whole suite and silently blocks grounding
    # classification in unrelated LATER sections (same regression shape
    # already caught once for _uncertainty_gate, see
    # test_app_index_resolution's own comment on this exact failure
    # mode: test_identify_capture_chains_to_grounding starts failing
    # several sections downstream).
    orig_pending_clarify = kogane._pending_clarify
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_reminder_scavenge_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    kogane._active_conv_id = 9002
    kogane._clarify_asks_by_conv = {}
    user_msg = "set a reminder in 10 minutes and play kendrick"
    try:
        # (a) within budget: scavenged label must be REJECTED, asks instead.
        asked = kogane._run_tool(
            "set_reminder", {"message": "play Kendrick", "minutes": 10},
            _noop, lambda ms, msg: None, user_message=user_msg)
        if "[NEED_PARAM:set_reminder:message]" not in asked:
            failures.append(f"a subjectless reminder clause should ask, got {asked!r}")
        if "play Kendrick" in asked:
            failures.append(f"the scavenged guess must never appear in the ask: {asked!r}")

        # (b) budget spent: falls back to a bare 'Reminder', never the guess.
        scheduled = []
        kogane._clarify_asks_by_conv[9002] = kogane._CLARIFY_BUDGET_MAX
        fallback = kogane._run_tool(
            "set_reminder", {"message": "play Kendrick", "minutes": 10},
            _noop, lambda ms, msg: scheduled.append(msg), user_message=user_msg)
        if "play Kendrick" in fallback:
            failures.append(f"budget-exhausted fallback must never use the "
                             f"scavenged guess: {fallback!r}")
        if not fallback.startswith(f"{kogane._OK_PREFIX}Reminder set: 'Reminder'"):
            failures.append(f"budget-exhausted fallback should store a bare "
                             f"'Reminder': {fallback!r}")

        # (c) a genuine subject in the reminder's OWN clause passes straight
        # through, untouched, even mid-compound-budget-exhaustion.
        real = kogane._run_tool(
            "set_reminder", {"message": "check the oven", "minutes": 5},
            _noop, lambda ms, msg: None,
            user_message="remind me to check the oven in 5 minutes")
        if "check the oven" not in real or not real.startswith(kogane._OK_PREFIX):
            failures.append(f"a real subject must pass through untouched: {real!r}")

        # (d) a leading 'Reminder:' the model tacks on never double-prefixes.
        double = kogane._run_tool(
            "set_reminder", {"message": "Reminder: drink water", "minutes": 7},
            _noop, lambda ms, msg: None,
            user_message="remind me to drink water in 7 minutes")
        if "Reminder: Reminder:" in double or "'Reminder: drink water'" in double:
            failures.append(f"a model-supplied 'Reminder:' prefix must be "
                             f"stripped, not doubled: {double!r}")
    finally:
        kogane.DB_PATH = orig_db_path
        kogane._clarify_asks_by_conv = orig_budget
        kogane._active_conv_id = orig_active
        kogane._pending_clarify = orig_pending_clarify
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_compound_status_dedup(kogane):
    """A2 item 3 (4th sighting), WIDENED by the FORTNITE INVENTORY
    ticket's FIX C (5th sighting, fixed at the render layer this time):
    a FAILED ACTION_TOOL call never gets its own status line, compound
    OR single-intent — every ACTION_TOOLS outcome eventually reaches
    the bubble one way or another (short-circuit verbatim for a
    confirmed success, _progress_honesty_summary for a compound
    outcome, the model's own required next round for a single-turn
    failure), so a status line repeating any of them is always a pure
    duplicate (the reported bug, TWICE now: 'the status line repeated
    the bubble verbatim'). open_app against a name confirmed absent
    from an empty index AND PATH is a deterministic, network-free
    ACTION_TOOL failure — no real dispatch (Spotify, email, etc.) needs
    mocking to exercise the gate honestly."""
    failures = []
    orig_index = dict(kogane._app_index)
    orig_which = kogane.shutil.which
    kogane._app_index = {}
    kogane.shutil.which = lambda name: None
    try:
        compound_statuses = []
        kogane._run_tool("open_app", {"name": "DefinitelyNotInstalledXYZ123"},
                          compound_statuses.append, lambda ms, msg: None,
                          is_compound=True)
        if compound_statuses:
            failures.append(f"a failed ACTION_TOOL on a compound turn must not "
                             f"get its own status line: {compound_statuses}")

        single_statuses = []
        kogane._run_tool("open_app", {"name": "DefinitelyNotInstalledXYZ123"},
                          single_statuses.append, lambda ms, msg: None,
                          is_compound=False)
        if single_statuses:
            failures.append(f"a single-intent turn's failure must ALSO not get "
                             f"its own status line — the model's follow-up round "
                             f"restates it in the bubble regardless, got "
                             f"{single_statuses}")
    finally:
        kogane._app_index = orig_index
        kogane.shutil.which = orig_which
    return (not failures, "; ".join(failures))


def test_compound_reminder_and_music_end_to_end(kogane):
    """The full A2 evidence, end to end: 'set a reminder in 10 minutes
    and play kendrick' — reminder succeeds, Spotify never registers a
    device. The final reply must name BOTH outcomes, success first,
    with no status line duplicating the Spotify failure the bubble
    already states."""
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    reminder_result = f"{kogane._OK_PREFIX}Reminder set: 'drink water' in 10 minutes (saved — survives restarts)."
    music_fail_result = "Opened Spotify, but it hasn't registered as a playback device yet. Hit play once in the app, then ask me again."
    statuses = []

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="",
                       files_out=None, **_kw):
        if name == "set_reminder":
            return reminder_result
        if name == "play":
            return music_fail_result
        return "ok"

    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="set_reminder",
                        arguments=json.dumps({"message": "drink water", "minutes": 10}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_2", name="play",
                        arguments=json.dumps({"query": "kendrick lamar"}))),
        finish_chunk("tool_calls"),
    ]
    round3 = [text_chunk(music_fail_result), finish_chunk("stop")]
    client = FakeGroqClient([round1, round2, round3])
    kogane.groq_client = client
    try:
        reply = kogane.ask_groq(
            "set a reminder in 10 minutes and play kendrick",
            "set a reminder in 10 minutes and play kendrick",
            statuses.append, _noop)
        ok = (reply.startswith("Reminder set:")
              and "I couldn't finish this part:" in reply
              and "playback device" in reply)
        return ok, "" if ok else f"reply={reply!r}"
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_status_bubble_emit_allowlist(kogane):
    """HOUSEKEEPING ticket, item 3: status/bubble duplication has been
    sighted 5 times across this project's history (v9.38 introduced the
    dedup rule; v9.57's is_first_tool_this_turn regression; v9.95's
    compound-turn gap; v9.97's single-turn-failure gap — each one a NEW
    code path adding its OWN status_cb/self._add_status call for a
    tool's own outcome text instead of going through the single
    OUTCOME DE-DUP gate in _run_tool). This locks in EVERY current
    status_cb(/self._add_status( call site in the module by a stable
    content fingerprint (80 raw characters from the call, whitespace-
    collapsed so a multi-line call fingerprints the same regardless of
    wrapping) — a NEW call site added anywhere that isn't already on
    this list fails the test, forcing a deliberate, reviewed addition
    instead of a silent duplicate slipping back in."""
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    emit_re = re.compile(r"(?:\bstatus_cb\(|self\._add_status\()")
    found = set()
    for m in emit_re.finditer(src):
        snippet = src[m.start():m.start() + 80]
        found.add(" ".join(snippet.split()))
    unexpected = found - _EMIT_CALL_ALLOWLIST
    failures = []
    if unexpected:
        failures.append(f"new status_cb/self._add_status call site(s) not on the "
                         f"allowlist — review for a status/bubble duplicate, then "
                         f"add to _EMIT_CALL_ALLOWLIST if legitimate: {unexpected!r}")
    return (not failures, "; ".join(failures))


def test_status_dedup_sighting1_confirmed_short_circuit(kogane):
    """SIGHTING 1 (v9.38 — the ORIGINAL dedup rule, 'outcomes, not
    process'): a single confirmed ACTION_TOOL result that's about to
    short-circuit into the reply bubble VERBATIM must never also print
    an identical status line underneath it first. Isolated DB — other
    sections in this same suite run legitimately set a same-named
    reminder, and the dedupe-honesty check ("already pending") would
    otherwise make this test's own setup non-deterministic."""
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_dedup_sighting1_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    try:
        statuses = []
        result = kogane._run_tool(
            "set_reminder", {"minutes": 5, "message": "water plants"},
            statuses.append, lambda ms, msg: None)
        if not result.startswith(kogane._OK_PREFIX):
            return False, f"setup: expected a confirmed reminder, got {result!r}"
        if statuses:
            return False, f"a confirmed ACTION_TOOL result must not also get a status line: {statuses}"
        return True, ""
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_status_dedup_sighting2_is_first_tool_regression(kogane):
    """SIGHTING 2 (v9.57's is_first_tool_this_turn regression): the dedup
    gate used to ALSO require being the first tool call of the turn —
    "add an event tomorrow" calls get_current_time BEFORE
    create_calendar_event, so by the SECOND call is_first_tool_this_turn
    was already False, and the event's own raw ALL-CAPS honesty wording
    ("OPENED A PREFILLED EVENT IN GOOGLE CALENDAR — NOT SAVED YET...")
    showed as a status line above the clean follow-up bubble saying the
    same thing normally. The gate must key purely on the result being a
    confirmed ACTION_TOOL success, regardless of call order this turn.
    get_current_time itself is silent by design (see _run_tool's own
    "elif name != 'get_current_time'" carve-out) — it's here only to
    occupy the FIRST-call slot, proving order doesn't matter for the
    SECOND call's dedup."""
    statuses = []
    kogane._run_tool("get_current_time", {}, statuses.append, lambda ms, msg: None)
    statuses.clear()

    orig_provider = kogane.db_get_setting("calendar_provider", "unset")
    kogane.db_set_setting("calendar_provider", "google")
    orig_open = kogane.webbrowser.open
    try:
        kogane.webbrowser.open = lambda url: True
        result = kogane._run_tool(
            "create_calendar_event",
            {"title": "Dad's Birthday", "date": "2026-08-15", "all_day": True},
            statuses.append, lambda ms, msg: None)
        if not result.startswith(kogane._OK_PREFIX):
            return False, f"setup: expected a confirmed (NOT SAVED YET) open, got {result!r}"
        if statuses:
            return False, (f"a confirmed ACTION_TOOL result must not get a status "
                            f"line even as the SECOND tool call this turn: {statuses}")
        return True, ""
    finally:
        kogane.webbrowser.open = orig_open
        kogane.db_set_setting("calendar_provider", orig_provider)


def test_typed_action_outcome_states(kogane):
    """COMPOUND HONESTY ticket, FIX A: _action_outcome/_is_confirmed_
    action_success/_strip_ok recognize all THREE states from their
    marker alone — CONFIRMED (_OK_PREFIX), UNVERIFIED (_UNVERIFIED_
    PREFIX, a real third state, never folded into success or failure),
    FAILED (no marker) — never by matching arbitrary words in the
    result text."""
    failures = []
    ok = f"{kogane._OK_PREFIX}Now playing 'Wait For U' by Tems."
    unverified = f"{kogane._UNVERIFIED_PREFIX}Sent 'Wait For U' by Tems to Spotify, but couldn't confirm playback actually started — check the app."
    failed = "Opened Spotify, but it hasn't registered as a playback device yet."

    cases = [(ok, kogane._OUTCOME_CONFIRMED), (unverified, kogane._OUTCOME_UNVERIFIED),
              (failed, kogane._OUTCOME_FAILED)]
    for text, expected in cases:
        got = kogane._action_outcome(text)
        if got != expected:
            failures.append(f"_action_outcome({text!r}): expected {expected}, got {got}")

    if not kogane._is_confirmed_action_success(ok):
        failures.append("CONFIRMED must read as a success")
    if kogane._is_confirmed_action_success(unverified):
        failures.append("UNVERIFIED must NEVER read as a success")
    if kogane._is_confirmed_action_success(failed):
        failures.append("FAILED must never read as a success")

    if kogane._strip_ok(ok) != "Now playing 'Wait For U' by Tems.":
        failures.append(f"_strip_ok must strip _OK_PREFIX, got {kogane._strip_ok(ok)!r}")
    if kogane._strip_ok(unverified) != ("Sent 'Wait For U' by Tems to Spotify, but "
                                          "couldn't confirm playback actually started "
                                          "— check the app."):
        failures.append(f"_strip_ok must also strip _UNVERIFIED_PREFIX, "
                         f"got {kogane._strip_ok(unverified)!r}")

    summary = kogane._progress_honesty_summary([("play_music", unverified)])
    if "I couldn't finish this part:" in summary:
        failures.append(f"UNVERIFIED must never be reported as a failure: {summary!r}")
    if "Not confirmed yet:" not in summary:
        failures.append(f"UNVERIFIED needs its own honest wording, got {summary!r}")
    return (not failures, "; ".join(failures))


def test_turn_tool_call_dedupe_retry_replaces_stale_failure(kogane):
    """COMPOUND HONESTY ticket, live repro: "play a burna boy song on my
    spotify and then also open up a kendrick lamar music video on
    youtube" — play_music failed once (device not yet registered), then
    the SAME query succeeded on a later attempt; play_video ran too.
    Root cause: turn_tool_calls used to just accumulate every call, so
    the stale FAILED play_music entry sat right alongside its own later
    CONFIRMED retry and still produced its own "I couldn't finish this
    part" line even though BOTH actions actually succeeded (reported bug:
    the phrase printed twice — once for the stale retry, once for a
    play_video clause the OLD word-overlap rescue also missed). FIX A's
    _record_turn_tool_call replaces the stale entry (same tool, same
    'query' identity) instead of appending a duplicate; a DIFFERENT
    target under the SAME tool name (open notepad / open calculator)
    must stay two separate entries — never collapsed, per rule 12."""
    failures = []
    turn_tool_calls, call_args_list, dedup_index = [], [], {}

    kogane._record_turn_tool_call(
        turn_tool_calls, call_args_list, dedup_index, "play_music",
        "Opened Spotify, but it hasn't registered as a playback device yet. "
        "Hit play once in the app, then ask me again.",
        {"query": "burna boy", "kind": "track"})
    kogane._record_turn_tool_call(
        turn_tool_calls, call_args_list, dedup_index, "play_video",
        f"{kogane._OK_PREFIX}Playing 'Kendrick Lamar - euphoria' on YouTube.",
        {"query": "kendrick lamar music video on youtube"})
    kogane._record_turn_tool_call(
        turn_tool_calls, call_args_list, dedup_index, "play_music",
        f"{kogane._OK_PREFIX}Now playing 'euphoria' by Kendrick Lamar.",
        {"query": "burna boy", "kind": "track"})

    if len(turn_tool_calls) != 2:
        failures.append(f"the retry must REPLACE the stale entry, not sit "
                         f"alongside it — expected 2 entries, got {turn_tool_calls}")
    names = [n for n, _ in turn_tool_calls]
    if names.count("play_music") != 1:
        failures.append(f"expected exactly one play_music entry after the retry "
                         f"replaced the stale one, got {turn_tool_calls}")

    summary = kogane._progress_honesty_summary(turn_tool_calls)
    if "I couldn't finish this part" in summary:
        failures.append(f"both actions actually succeeded — no failure line "
                         f"should remain: {summary!r}")
    if summary.count("I couldn't finish this part") > 1:
        failures.append(f"must never print the failure line twice: {summary!r}")

    user_visible = ("play a burna boy song on my spotify and then also open up "
                     "a kendrick lamar music video on youtube")
    unaddressed = kogane._unaddressed_compound_clauses(
        user_visible, turn_tool_calls, call_args_list)
    if unaddressed:
        failures.append(f"both clauses were genuinely serviced — expected zero "
                         f"unaddressed, got {unaddressed!r}")

    # DIFFERENT targets under the SAME tool must never collapse.
    turn2, args2, idx2 = [], [], {}
    kogane._record_turn_tool_call(turn2, args2, idx2, "open_app",
                                    "Couldn't find 'notepad'.", {"name": "notepad"})
    kogane._record_turn_tool_call(turn2, args2, idx2, "open_app",
                                    f"{kogane._OK_PREFIX}Opened calculator.",
                                    {"name": "calculator"})
    if len(turn2) != 2:
        failures.append(f"two DIFFERENT open_app targets must stay two separate "
                         f"entries, got {turn2}")
    summary2 = kogane._progress_honesty_summary(turn2)
    if "I couldn't finish this part: Couldn't find 'notepad'." not in summary2:
        failures.append(f"a genuinely distinct failure under the same tool name "
                         f"must never be hidden by a later, different success: "
                         f"{summary2!r}")
    return (not failures, "; ".join(failures))


def test_clause_satisfied_by_result_call_args_wrong_verb_map(kogane):
    """COMPOUND HONESTY ticket, FIX C: "open up a kendrick lamar music
    video on youtube" recognizes verb 'open' -> {open_app, open_url}
    (_CLAUSE_VERB_TOOL_MAP) — but play_video actually serviced it, and
    play_video's result text quotes the ACTUAL fetched YouTube title
    ('Kendrick Lamar - euphoria'), which has no obligation to contain
    every word of the player's own phrasing ('music video'). The old
    text-only rescue missed this (reported bug: falsely marked "Never
    attempted"). The rescue must also check the tool CALL's own
    arguments — what the model actually extracted FROM the clause —
    never fixed by adding play_video to 'open''s map entry (rule 11:
    that's a blanket rule unrelated to what really ran)."""
    failures = []
    clause = "open up a kendrick lamar music video on youtube"
    result_text = f"{kogane._OK_PREFIX}Playing 'Kendrick Lamar - euphoria' on YouTube."
    call_args = {"query": "kendrick lamar music video on youtube"}

    if "play_video" in kogane._clause_expected_tools(clause):
        failures.append("setup invariant broken: 'open' must map to "
                         "{open_app, open_url}, not play_video")

    if kogane._clause_satisfied_by_result(clause, [("play_video", result_text)]):
        failures.append("without call_args, the result text alone should NOT "
                         "cover every distinctive word in this clause — if it "
                         "does, the fixture no longer exercises FIX C")

    if not kogane._clause_satisfied_by_result(
            clause, [("play_video", result_text)], [call_args]):
        failures.append("the tool call's OWN arguments (which the model derived "
                         "from this exact clause) must rescue it even though "
                         "play_video isn't in 'open''s expected-tool set")

    unaddressed = kogane._unaddressed_compound_clauses(
        "play a burna boy song on my spotify and then also " + clause,
        [("play_music", f"{kogane._OK_PREFIX}Now playing 'Chosen' by Burna Boy."),
         ("play_video", result_text)],
        [{"query": "burna boy"}, call_args])
    if unaddressed:
        failures.append(f"expected zero unaddressed clauses once call_args "
                         f"rescues the wrong-verb-map clause, got {unaddressed!r}")

    # Fail-safe check still holds with call_args present: a genuinely
    # unrelated clause must not be swept in just because SOME call this
    # turn has args.
    unrelated_unaddressed = kogane._unaddressed_compound_clauses(
        "open spotify and read my spotify playlist doc",
        [("open_app", f"{kogane._OK_PREFIX}Opened Spotify.")],
        [{"name": "spotify"}])
    if not any("playlist doc" in c for c in unrelated_unaddressed):
        failures.append(f"a distinct, unattempted clause must still be reported "
                         f"even with call_args present, got {unrelated_unaddressed!r}")
    return (not failures, "; ".join(failures))


def test_play_music_202_response_confirmed(kogane):
    """RULE 7 / FIX B: Spotify's play endpoint has been observed
    returning 202 where its own docs say 204 — _finish_play_item already
    accepted any of (200, 202, 204) from the play call itself (never
    hard-coded to 204 alone); this proves the FULL chain still reaches a
    genuinely CONFIRMED (_OK_PREFIX) result when the play call answers
    202 AND the post-play GET /me/player verifier confirms the matching
    track. A second case proves the inverse: a 202 that the verifier can
    NEVER confirm (no matching /me/player state within the poll budget)
    must come back UNVERIFIED — attempted, never claimed as playing,
    never reported as an outright failure either."""
    failures = []

    class _Fake202API:
        def __init__(self, confirm_after_play):
            self.confirm_after_play = confirm_after_play
            self.played = False

        def __call__(self, method, path, token, params=None, json_body=None, timeout=8):
            if path == "/search":
                return 200, {"tracks": {"items": [{
                    "id": "track1", "name": "Wait For U",
                    "artists": [{"name": "Tems"}], "album": {"id": "album1"},
                    "popularity": 90}]}}
            if path == "/me/player/devices":
                return 200, {"devices": [{"id": "dev1", "is_active": True}]}
            if path == "/me/player/play" and method == "PUT":
                self.played = True
                return 202, {}
            if path == "/me/player" and method == "GET":
                if self.confirm_after_play and self.played:
                    return 200, {"is_playing": True, "item": {"uri": "spotify:track:track1"}}
                return 200, {"is_playing": False}
            return 200, {}

    orig_getenv, orig_token, orig_api, orig_sleep = (
        kogane.os.getenv, kogane._spotify_user_token, kogane._spotify_api, kogane._time.sleep)
    kogane.os.getenv = (lambda k, d="":
                         "fake-client-id" if k == "SPOTIFY_CLIENT_ID" else orig_getenv(k, d))
    kogane._spotify_user_token = lambda status_cb=None: "fake-token"
    kogane._time.sleep = lambda s: None
    try:
        kogane._spotify_api = _Fake202API(confirm_after_play=True)
        result = kogane.tool_play_music("tems", "track")
        expected = f"{kogane._OK_PREFIX}Now playing 'Wait For U' by Tems."
        if result != expected:
            failures.append(f"a 202 play response the verifier CAN confirm must "
                             f"still read as CONFIRMED, got {result!r}")

        kogane._spotify_api = _Fake202API(confirm_after_play=False)
        result2 = kogane.tool_play_music("tems", "track")
        if not result2.startswith(kogane._UNVERIFIED_PREFIX):
            failures.append(f"a 202 the verifier can never confirm must be "
                             f"UNVERIFIED, got {result2!r}")
        if result2.startswith(kogane._OK_PREFIX):
            failures.append(f"must never claim success without verifier confirmation: {result2!r}")
        if "couldn't finish" in result2.lower() or "couldn't start" in result2.lower():
            failures.append(f"UNVERIFIED is a real third state, not a failure "
                             f"verdict: {result2!r}")
    finally:
        kogane.os.getenv = orig_getenv
        kogane._spotify_user_token = orig_token
        kogane._spotify_api = orig_api
        kogane._time.sleep = orig_sleep
    return (not failures, "; ".join(failures))


def test_compound_commands(kogane):
    checks = [
        ("status/bubble emit allowlist (locks in every emit call site)",
         test_status_bubble_emit_allowlist(kogane)),
        ("status dedup sighting 1 (v9.38: confirmed short-circuit)",
         test_status_dedup_sighting1_confirmed_short_circuit(kogane)),
        ("status dedup sighting 2 (v9.57: is_first_tool_this_turn regression)",
         test_status_dedup_sighting2_is_first_tool_regression(kogane)),
        ("compound-intent-detection-table", test_compound_intent_detection_table(kogane)),
        ("STRUCTURAL COMPOUND DETECTION: re-entry never fires on a pure question",
         test_compound_reentry_never_fires_on_pure_question(kogane)),
        ("STRUCTURAL COMPOUND DETECTION: reported bug segments + both clauses run end-to-end",
         test_compound_segmentation_end_to_end(kogane)),
        ("STRUCTURAL COMPOUND DETECTION: single-intent turn still short-circuits, no regression",
         test_compound_single_intent_no_regression(kogane)),
        ("STRUCTURAL COMPOUND DETECTION: unrecognized verb clause still executes",
         test_compound_unrecognized_verb_still_executes(kogane)),
        ("short-circuit-guard (2-intent turn keeps going)",
         test_compound_short_circuit_guard(kogane)),
        ("tool-call-cap (4 actions, progress-honesty reply)",
         test_compound_tool_call_cap(kogane)),
        ("compound-path audit: marker never survives 3-round compound turn",
         test_compound_marker_never_survives(kogane)),
        ("compound-path audit: unverified step wording overrides blanket claim",
         test_compound_unverified_step_wording(kogane)),
        ("compound-path audit: MAX_TOOL_ROUNDS fallback routes through finalize",
         test_max_rounds_fallback_routes_through_finalize(kogane)),
        ("structural clause re-entry: skipped intent gets completed",
         test_compound_clause_reentry_completes_skipped_intent(kogane)),
        ("structural clause re-entry: hard cap, honest failure never claimed as done",
         test_compound_clause_reentry_hard_cap_reports_honest_failure(kogane)),
        ("CONFIRMED-A-DOUBLE-FAILURE: gmail clause described twice resolves as one "
         "success, end-to-end", test_double_failure_report_gmail_clause_end_to_end(kogane)),
        ("FIX B: satisfaction-matching rescue for over-segmented clauses",
         test_clause_satisfied_by_result_rescue(kogane)),
        ("FIX B fail-safe: partial word overlap never rescues a clause with "
         "distinct unconfirmed content", test_clause_satisfied_by_result_rejects_partial_overlap(kogane)),
        ("FIX A: no OK-marked result ever ends up inside the couldn't-finish template",
         test_progress_honesty_summary_never_wraps_ok_marker_in_failure(kogane)),
        ("FIX C: a non-ACTION_TOOLS result is shown neutrally, never guessed as failure",
         test_progress_honesty_summary_non_action_tool_shown_neutrally(kogane)),
        ("VERIFY: a genuinely dropped clause still reports honestly, exactly once",
         test_compound_dropped_reminder_reports_once_honestly(kogane)),
        ("A2 item 1: progress-honesty summary states successes first",
         test_progress_honesty_successes_first(kogane)),
        ("A2 item 2: reminder label scavenging guard",
         test_reminder_label_scavenging_guard(kogane)),
        ("A2 item 3: compound status/bubble de-dup gate",
         test_compound_status_dedup(kogane)),
        ("A2 end-to-end: reminder + Spotify device-miss, both outcomes named",
         test_compound_reminder_and_music_end_to_end(kogane)),
        ("COMPOUND HONESTY FIX A: typed outcome states (CONFIRMED/UNVERIFIED/FAILED)",
         test_typed_action_outcome_states(kogane)),
        ("COMPOUND HONESTY FIX A: turn_tool_calls dedupe replaces a stale "
         "same-target retry, never collapses distinct targets",
         test_turn_tool_call_dedupe_retry_replaces_stale_failure(kogane)),
        ("COMPOUND HONESTY FIX C: satisfaction rescue via call_args when the "
         "verb map points at the wrong tool", test_clause_satisfied_by_result_call_args_wrong_verb_map(kogane)),
        ("COMPOUND HONESTY FIX B: a 202 play response still reaches a "
         "verifier-confirmed CONFIRMED result, or an honest UNVERIFIED",
         test_play_music_202_response_confirmed(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 10: screen-capture memory (vision follow-up routing) ──────
def test_vision_followup_regex(kogane):
    positive = [
        "more info on this",
        "more info on that",
        "what does it say",
        "tell me about the screenshot",
        "look at the capture again",
        "explain the image",
        "what's the error",
        "read what's on screen",
    ]
    negative = [
        "what's the capital of Mongolia",
        "play some jazz",
        "remind me to call mom",
    ]
    failures = []
    for text in positive:
        if not kogane._VISION_FOLLOWUP_RE.search(text):
            failures.append(f"expected match: {text!r}")
    for text in negative:
        if kogane._VISION_FOLLOWUP_RE.search(text):
            failures.append(f"expected no match: {text!r}")
    return (not failures, "; ".join(failures))


def test_vision_explicit_regex(kogane):
    """Narrower than the follow-up regex: explicit multi-word references
    trigger the post-expiry honesty reply, but bare this/it/that must
    NOT — those are too common in ordinary text to gate an "I don't have
    that anymore" reply on."""
    positive = ["the screenshot", "that screenshot", "the capture",
                "the image", "the error", "on screen"]
    negative = ["this", "that", "it", "what's the weather"]
    failures = []
    for text in positive:
        if not kogane._VISION_EXPLICIT_RE.search(text):
            failures.append(f"expected match: {text!r}")
    for text in negative:
        if kogane._VISION_EXPLICIT_RE.search(text):
            failures.append(f"expected no match: {text!r}")
    return (not failures, "; ".join(failures))


def test_classify_vision_followup(kogane):
    cases = [
        # (text, last_vision_b64, vision_turn_count, expected)
        ("what's the capital of Peru", "b64data", 1, "vision"),   # grace window
        ("what's the capital of Peru", "b64data", 2, "vision"),   # grace window edge
        ("more info on that", "b64data", 5, "vision"),            # past grace, matches
        ("read the error", "b64data", 9, "vision"),                # past grace, matches
        ("what's the capital of Peru", "b64data", 5, "none"),      # past grace, no match
        ("the screenshot please", None, 0, "expired"),
        ("what's the capital of Peru", None, 0, "none"),
        ("that", None, 0, "none"),   # bare pronoun after expiry — no false honesty reply
    ]
    failures = []
    for text, b64, count, expected in cases:
        got = kogane._classify_vision_followup(text, b64, count)
        if got != expected:
            failures.append(f"{text!r} b64={'set' if b64 else None} count={count}: "
                             f"expected {expected!r} got {got!r}")
    return (not failures, "; ".join(failures))


def test_vision_followup_memory(kogane):
    checks = [
        ("followup-regex", test_vision_followup_regex(kogane)),
        ("explicit-regex", test_vision_explicit_regex(kogane)),
        ("classifier", test_classify_vision_followup(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 11: calendar provider choice (outlook/ics/google/unset) ───
class _FakeAccounts:
    def __init__(self, count):
        self.Count = count


class _FakeCalendarItem:
    """Stand-in for an existing Outlook appointment item found via
    folder.Items — Subject/Start match what _outlook_delete_event reads,
    Delete() records itself on the shared `deleted` list instead of
    actually doing anything."""
    def __init__(self, subject, start, deleted_log):
        self.Subject = subject
        self.Start = start
        self._deleted_log = deleted_log

    def Delete(self):
        self._deleted_log.append(self.Subject)


class _FakeCalendarFolder:
    def __init__(self, items):
        self.Items = items


class _FakeNamespace:
    def __init__(self, count, calendar_items=None):
        self.Accounts = _FakeAccounts(count)
        self._calendar_items = calendar_items or []

    def GetDefaultFolder(self, kind):
        return _FakeCalendarFolder(self._calendar_items)


class _FakeRecurrencePattern:
    def __init__(self):
        self.RecurrenceType = None


class _FakeAppointment:
    def __init__(self, app):
        self._app = app
        self.Subject = None
        self.Start = None
        self.End = None
        self.AllDayEvent = False
        self.ReminderSet = False
        self._recurrence = _FakeRecurrencePattern()

    def GetRecurrencePattern(self):
        return self._recurrence

    def Save(self):
        if self._app.save_exc is not None:
            raise self._app.save_exc
        self._app.saved.append(self)


class _FakeOutlookApp:
    """Stand-in for Dispatch("Outlook.Application") — account_count=0
    reproduces "COM launches Outlook but there's no configured profile",
    save_exc reproduces a Save() that raises (e.g. a MAPI error).
    calendar_items backs GetDefaultFolder(9).Items for delete-event tests."""
    def __init__(self, account_count, save_exc=None, calendar_items=None):
        self.account_count = account_count
        self.save_exc = save_exc
        self.saved = []
        self.calendar_items = calendar_items or []

    def GetNamespace(self, kind):
        return _FakeNamespace(self.account_count, self.calendar_items)

    def CreateItem(self, kind):
        return _FakeAppointment(self)


class _FakePythoncom:
    def CoInitialize(self):
        pass

    def CoUninitialize(self):
        pass


def _with_calendar_env(kogane, fn, provider=None, outlook_app=None, no_pywin32=False):
    """Runs fn() with: a scratch DB_PATH (so calendar_provider never
    touches the real settings table), calendar_provider pre-set if given,
    EVENTS_DIR pointed at a scratch dir, os.startfile neutered (never
    actually launch a calendar app), webbrowser.open captured instead of
    opened, and kogane.pythoncom/Dispatch swapped for fakes handing back
    `outlook_app` (or set to None/None if no_pywin32). Returns
    (fn()'s return value, captured stdout, list of opened URLs)."""
    import io, contextlib
    orig_db_path, orig_active = kogane.DB_PATH, kogane._active_conv_id
    orig_pythoncom, orig_dispatch = kogane.pythoncom, kogane.Dispatch
    orig_events_dir = kogane.EVENTS_DIR
    orig_startfile = getattr(kogane.os, "startfile", None)
    orig_webbrowser_open = kogane.webbrowser.open
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_events_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test_kogane.db")
    kogane._db_init()
    if provider is not None:
        kogane.db_set_setting("calendar_provider", provider)
    if no_pywin32:
        kogane.pythoncom, kogane.Dispatch = None, None
    else:
        kogane.pythoncom = _FakePythoncom()
        kogane.Dispatch = lambda name: outlook_app
    kogane.EVENTS_DIR = tmp_dir
    kogane.os.startfile = lambda path: None
    opened_urls = []
    kogane.webbrowser.open = lambda url: opened_urls.append(url) or True
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            result = fn()
        return result, buf.getvalue(), opened_urls
    finally:
        kogane.DB_PATH, kogane._active_conv_id = orig_db_path, orig_active
        kogane.pythoncom, kogane.Dispatch = orig_pythoncom, orig_dispatch
        kogane.EVENTS_DIR = orig_events_dir
        if orig_startfile is not None:
            kogane.os.startfile = orig_startfile
        kogane.webbrowser.open = orig_webbrowser_open
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_calendar_provider_unset_asks_first(kogane):
    """First use, no provider chosen yet: must not create anything on
    any tier — just ask which calendar to use."""
    result, out, urls = _with_calendar_env(kogane, lambda: kogane.tool_create_calendar_event(
        "Dad's Birthday", "2026-08-15", all_day=True, yearly=True))
    ok = ("Which calendar should I use?" in result
          and "Outlook" in result and "Google Calendar" in result and ".ics" in result
          and not urls and "[Kogane] calendar:" not in out)
    return ok, "" if ok else f"result={result!r} out={out!r} urls={urls}"


def test_set_calendar_provider(kogane):
    failures = []
    result, out, _ = _with_calendar_env(
        kogane, lambda: kogane.tool_set_calendar_provider("google calendar"))
    if "Unknown calendar provider" not in result:
        failures.append(f"garbage provider should be rejected: {result!r}")

    def fn():
        r = kogane.tool_set_calendar_provider("google")
        return r, kogane.db_get_setting("calendar_provider")
    (result2, stored), out2, _ = _with_calendar_env(kogane, fn)
    if not (stored == "google" and "Calendar set to Google Calendar" in result2
            and "Want me to create that event now?" in result2):
        failures.append(f"valid provider not stored/confirmed correctly: "
                         f"result={result2!r} stored={stored!r}")
    return (not failures, "; ".join(failures))


def test_calendar_no_outlook_account_falls_back_to_ics(kogane):
    """The core symptom this fix addresses: COM launches fine but the
    profile has zero accounts — must never claim SAVED, and must fall
    back to the .ics tier automatically instead of leaving the event
    stranded in an empty-profile Outlook."""
    app = _FakeOutlookApp(account_count=0)
    result, out, _ = _with_calendar_env(
        kogane, lambda: kogane.tool_create_calendar_event(
            "Dad's Birthday", "2026-08-15", all_day=True, yearly=True),
        provider="outlook", outlook_app=app)
    ok = ("Calendar event drafted" in result and "[FILE:" in result
          and not app.saved
          and "[Kogane] calendar: .ics fallback (" in out
          and "no account" in out.lower())
    return ok, "" if ok else f"result={result!r} out={out!r}"


def test_calendar_save_failure_falls_back_to_ics(kogane):
    app = _FakeOutlookApp(account_count=1, save_exc=RuntimeError("mapi error -2147221233"))
    result, out, _ = _with_calendar_env(
        kogane, lambda: kogane.tool_create_calendar_event("Team Sync", "2026-08-15", "14:00"),
        provider="outlook", outlook_app=app)
    ok = ("Calendar event drafted" in result and "[FILE:" in result
          and not app.saved
          and "[Kogane] calendar: .ics fallback (" in out
          and "save" in out.lower())
    return ok, "" if ok else f"result={result!r} out={out!r}"


def test_calendar_outlook_success(kogane):
    app = _FakeOutlookApp(account_count=1)
    result, out, _ = _with_calendar_env(
        kogane, lambda: kogane.tool_create_calendar_event(
            "Dad's Birthday", "2026-08-15", all_day=True, yearly=True),
        provider="outlook", outlook_app=app)
    ok = result.startswith(f"{kogane._OK_PREFIX}SAVED directly to your calendar")
    if ok:
        appt = app.saved[0] if app.saved else None
        ok = (appt is not None and appt.Subject == "Dad's Birthday"
              and appt.AllDayEvent is True
              and appt._recurrence.RecurrenceType == 5
              and "[Kogane] calendar: outlook" in out
              and "not usable" not in out)
    return ok, "" if ok else f"result={result!r} out={out!r} saved={app.saved}"


def test_calendar_outlook_no_pywin32_falls_back_to_ics(kogane):
    result, out, _ = _with_calendar_env(
        kogane, lambda: kogane.tool_create_calendar_event("Standup", "2026-08-15", "09:00"),
        provider="outlook", no_pywin32=True)
    ok = ("Calendar event drafted" in result and "[FILE:" in result
          and "[Kogane] calendar: .ics fallback (pywin32 not available)" in out)
    return ok, "" if ok else f"result={result!r} out={out!r}"


def test_calendar_ics_provider(kogane):
    result, out, _ = _with_calendar_env(
        kogane, lambda: kogane.tool_create_calendar_event(
            "Dad's Birthday", "2026-08-15", all_day=True, yearly=True),
        provider="ics")
    ok = ("Calendar event drafted" in result and "[FILE:" in result
          and "[Kogane] calendar: ics" in out)
    return ok, "" if ok else f"result={result!r} out={out!r}"


def test_calendar_google_provider(kogane):
    result, out, urls = _with_calendar_env(
        kogane, lambda: kogane.tool_create_calendar_event(
            "Dad's Birthday", "2026-08-15", all_day=True, yearly=True,
            details="Bring a cake", location="Home"),
        provider="google")
    failures = []
    expected = (f"{kogane._OK_PREFIX}OPENED A PREFILLED EVENT IN GOOGLE CALENDAR — "
                f"NOT SAVED YET. The player must click Save. Details: Dad's Birthday, "
                f"2026-08-15, all_day=True, yearly=True.")
    if result != expected:
        failures.append(f"unexpected result: {result!r} (expected {expected!r})")
    if "confirmed" in result.lower() or re.search(r"\bsaved\b(?!\s+yet)", result, re.IGNORECASE):
        failures.append(f"must never claim saved/confirmed: {result!r}")
    if "[Kogane] calendar: google" not in out:
        failures.append(f"missing telemetry line: {out!r}")
    if len(urls) != 1:
        failures.append(f"expected exactly one opened URL, got {urls}")
    else:
        url = urls[0]
        if not url.startswith("https://calendar.google.com/calendar/render?"):
            failures.append(f"wrong base URL: {url}")
        if "action=TEMPLATE" not in url:
            failures.append(f"missing action=TEMPLATE: {url}")
        if "dates=20260815%2F20260816" not in url and "dates=20260815/20260816" not in url:
            failures.append(f"all-day dates should be YYYYMMDD/day-after, got: {url}")
        if "RRULE" not in url or "YEARLY" not in url:
            failures.append(f"missing yearly recur rule: {url}")
        if "Bring" not in url:
            failures.append(f"missing details param: {url}")
        if "Home" not in url:
            failures.append(f"missing location param: {url}")
    return (not failures, "; ".join(failures))


def test_calendar_google_timed_event_uses_utc(kogane):
    """A timed (non-all-day) event must convert local time to UTC basic
    format (...Z) for the dates param, not just echo local time."""
    _, _, urls = _with_calendar_env(
        kogane, lambda: kogane.tool_create_calendar_event(
            "Team Sync", "2026-08-15", "14:00", duration_minutes=30),
        provider="google")
    ok = False
    detail = f"urls={urls}"
    if urls:
        m = re.search(r"dates=(\d{8}T\d{6}Z)(?:%2F|/)(\d{8}T\d{6}Z)", urls[0])
        ok = bool(m)
        detail = f"url={urls[0]}"
    return ok, "" if ok else detail


def test_ics_fallback_all_day_yearly_fields(kogane):
    """Directly checks the .ics body itself carries DTSTART;VALUE=DATE
    and RRULE:FREQ=YEARLY for an all-day yearly event (spec point 4)."""
    orig_events_dir = kogane.EVENTS_DIR
    orig_startfile = getattr(kogane.os, "startfile", None)
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_events_")
    kogane.EVENTS_DIR = tmp_dir
    kogane.os.startfile = lambda path: None
    try:
        start = datetime(2026, 8, 15)
        end = datetime(2026, 8, 16)
        result = kogane._ics_create_event("Dad's Birthday", start, end, True, True)
        m = re.search(r"\[FILE:(.+?)\]", result)
        failures = []
        if not m:
            failures.append(f"no [FILE:] marker in result: {result!r}")
        else:
            with open(m.group(1), encoding="utf-8") as f:
                body = f.read()
            if "DTSTART;VALUE=DATE:20260815" not in body:
                failures.append(f"missing all-day DTSTART: {body!r}")
            if "RRULE:FREQ=YEARLY" not in body:
                failures.append(f"missing yearly RRULE: {body!r}")
        return (not failures, "; ".join(failures))
    finally:
        kogane.EVENTS_DIR = orig_events_dir
        if orig_startfile is not None:
            kogane.os.startfile = orig_startfile
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_google_calendar_url_builder_exact(kogane):
    """Spec point 5: the URL builder's output for (title, 2026-08-15,
    all_day=True, yearly=True) is asserted against the EXACT expected
    string — no time component, no Z, YYYYMMDD/YYYYMMDD with end =
    start + 1 day, and a URL-encoded RRULE:FREQ=YEARLY recur param. This
    is the concrete lock-in for the reported bug (an 8pm-14th-to-
    7:59pm-15th timed, non-repeating prefill for what should have been
    an all-day yearly birthday)."""
    start = datetime(2026, 8, 15)
    end = datetime(2026, 8, 16)
    url = kogane._build_google_calendar_url("Dad's Birthday", start, end, True, True)
    expected = ("https://calendar.google.com/calendar/render?"
                "action=TEMPLATE&text=Dad%27s+Birthday&dates=20260815/20260816&"
                "recur=RRULE%3AFREQ%3DYEARLY")
    ok = url == expected
    return ok, "" if ok else f"url={url!r} expected={expected!r}"


def test_calendar_profile_detection(kogane):
    checks = [
        ("provider-unset-asks-first", test_calendar_provider_unset_asks_first(kogane)),
        ("set-calendar-provider", test_set_calendar_provider(kogane)),
        ("no-outlook-account-falls-back-to-ics", test_calendar_no_outlook_account_falls_back_to_ics(kogane)),
        ("save-failure-falls-back-to-ics", test_calendar_save_failure_falls_back_to_ics(kogane)),
        ("outlook-success", test_calendar_outlook_success(kogane)),
        ("outlook-no-pywin32-falls-back-to-ics", test_calendar_outlook_no_pywin32_falls_back_to_ics(kogane)),
        ("ics-provider", test_calendar_ics_provider(kogane)),
        ("google-provider", test_calendar_google_provider(kogane)),
        ("google-timed-event-utc", test_calendar_google_timed_event_uses_utc(kogane)),
        ("ics-all-day-yearly-fields", test_ics_fallback_all_day_yearly_fields(kogane)),
        ("google-url-builder-exact", test_google_calendar_url_builder_exact(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 12: runtime context block ──────────────────────────────────
def test_runtime_context(kogane):
    """_runtime_context() is a cheap, fixed-shape 5-line block appended to
    every system prompt (chat + vision) so the model can answer 'who
    sings this' / 'is it friday' without a tool call. Checks: default
    shape and labels, PENDING tracks real reminder count, MUSIC updates
    from a play_music success string (track/album/artist/recent
    wordings) with no network call, CAPTURE mirrors the GUI's held-
    capture turn count, the block stays under the 400-char budget, and
    _system_prompt() actually includes it."""
    orig_db_path = kogane.DB_PATH
    orig_music = kogane._rt_music_state
    orig_capture = kogane._rt_capture_turns_left
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_rtctx_")
    failures = []
    try:
        kogane.DB_PATH = os.path.join(tmp_dir, "test_kogane.db")
        kogane._db_init()
        kogane._rt_music_state = None
        kogane._rt_capture_turns_left = None

        block = kogane._runtime_context()
        lines = block.split("\n")
        if len(lines) != 5:
            failures.append(f"expected 5 lines, got {len(lines)}: {block!r}")
        prefixes = ["NOW:", "PLAYER:", "MUSIC:", "CAPTURE:", "PENDING:"]
        for line, prefix in zip(lines, prefixes):
            if not line.startswith(prefix):
                failures.append(f"line {line!r} missing prefix {prefix!r}")
        if "MUSIC: nothing playing" not in block:
            failures.append(f"default MUSIC should be 'nothing playing': {block!r}")
        if "CAPTURE: none" not in block:
            failures.append(f"default CAPTURE should be 'none': {block!r}")
        if "PENDING: 0 reminders" not in block:
            failures.append(f"default PENDING should be 0: {block!r}")
        if f"PLAYER: {kogane.PLAYER_NAME} on" not in block:
            failures.append(f"PLAYER line malformed: {block!r}")
        if len(block) > 400:
            failures.append(f"block exceeds 400 chars ({len(block)}): {block!r}")

        kogane.db_add_reminder(datetime.now() + timedelta(minutes=5), "test A")
        kogane.db_add_reminder(datetime.now() + timedelta(minutes=10), "test B")
        block = kogane._runtime_context()
        if "PENDING: 2 reminders" not in block:
            failures.append(f"PENDING should reflect 2 pending reminders: {block!r}")

        kogane._update_music_state("Now playing 'Money Trees' by Kendrick Lamar.")
        if kogane._rt_music_state != "Money Trees by Kendrick Lamar":
            failures.append(f"track parse failed: {kogane._rt_music_state!r}")
        if "MUSIC: playing Money Trees by Kendrick Lamar" not in kogane._runtime_context():
            failures.append("MUSIC line didn't pick up track state")

        kogane._update_music_state("Now playing the album 'DAMN.' (2017) by Kendrick Lamar.")
        if kogane._rt_music_state != "DAMN. by Kendrick Lamar":
            failures.append(f"album parse failed: {kogane._rt_music_state!r}")

        kogane._update_music_state("Now playing 'Kendrick Lamar'.")
        if kogane._rt_music_state != "Kendrick Lamar":
            failures.append(f"artist parse failed: {kogane._rt_music_state!r}")

        kogane._update_music_state("Playing more Burna Boy from your recent listening.")
        if kogane._rt_music_state != "Burna Boy":
            failures.append(f"recent parse failed: {kogane._rt_music_state!r}")

        kogane._update_music_state("Opened Money Trees in the browser instead.")
        if kogane._rt_music_state != "Burna Boy":
            failures.append("non-success wording must not overwrite music state")

        kogane._sync_capture_runtime_state(None, 0)
        if kogane._rt_capture_turns_left is not None:
            failures.append("no held capture should leave turns_left None")
        if "CAPTURE: none" not in kogane._runtime_context():
            failures.append("CAPTURE line should read 'none' with no held capture")

        kogane._sync_capture_runtime_state("fakeb64", 3)
        expected_left = kogane._VISION_EXPIRY_TURNS - 3
        if kogane._rt_capture_turns_left != expected_left:
            failures.append(f"turns_left mismatch: {kogane._rt_capture_turns_left} "
                             f"!= {expected_left}")
        if f"CAPTURE: screen capture in context ({expected_left} turns left)" \
                not in kogane._runtime_context():
            failures.append("CAPTURE line didn't reflect held capture")

        # SP3 PROMPT CACHE ALIGNMENT: the static prompt must be BYTE-
        # IDENTICAL every request (never carry CURRENT CONTEXT); the
        # volatile facts/context messages carry it instead, with CURRENT
        # CONTEXT always last (most volatile — changes every turn).
        static = kogane._static_system_prompt()
        if "CURRENT CONTEXT:" in static:
            failures.append("the static system prompt must never carry volatile context")
        if static != kogane.SYSTEM_PROMPT:
            failures.append("_static_system_prompt() must be exactly SYSTEM_PROMPT, "
                             "byte-identical every request")

        vol_msgs = kogane._facts_and_context_messages()
        combined = "\n".join(m["content"] for m in vol_msgs)
        if "CURRENT CONTEXT:\n" not in combined:
            failures.append("_facts_and_context_messages() must include the CURRENT CONTEXT block")
        if kogane._runtime_context().split("\n")[0] not in combined:
            failures.append("_facts_and_context_messages() doesn't carry the NOW line")
        if not vol_msgs[-1]["content"].startswith("CURRENT CONTEXT:"):
            failures.append("CURRENT CONTEXT must be the LAST (most volatile) message")
    finally:
        kogane.DB_PATH = orig_db_path
        kogane._rt_music_state = orig_music
        kogane._rt_capture_turns_left = orig_capture
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


# ── section 12b: SP3 — PROMPT CACHE ALIGNMENT ──────────────────────────
def test_message_order_static_prefix_first(kogane):
    """ask_groq's own message order: static prompt (byte-identical) ->
    CONVERSATION SO FAR (if any) -> facts/context (volatile-last) ->
    recent history. Two consecutive turns in the SAME conversation must
    produce an IDENTICAL prefix up to (not including) the volatile
    context message — that's the actual cacheable span."""
    kogane.conversation_history.clear()
    orig_summary, orig_active = kogane._active_conv_summary, kogane._active_conv_id
    orig_client = kogane.groq_client
    kogane._active_conv_summary = ""
    kogane._active_conv_id = None
    failures = []
    try:
        kogane.groq_client = FakeGroqClient(
            [[text_chunk("First reply."), finish_chunk("stop")]])
        kogane.ask_groq("first message", "first message", _noop, _noop)
        sent1 = kogane.groq_client.chat.completions.calls[0]["messages"]

        kogane.groq_client = FakeGroqClient(
            [[text_chunk("Second reply."), finish_chunk("stop")]])
        kogane.ask_groq("second message", "second message", _noop, _noop)
        sent2 = kogane.groq_client.chat.completions.calls[0]["messages"]

        if sent1[0] != sent2[0]:
            failures.append("messages[0] (the static prompt) must be "
                             "byte-identical across consecutive turns")
        if sent1[0]["content"] != kogane.SYSTEM_PROMPT:
            failures.append("messages[0] must be exactly the static SYSTEM_PROMPT")
    finally:
        kogane.groq_client = orig_client
        kogane._active_conv_summary, kogane._active_conv_id = orig_summary, orig_active
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_tool_schema_deterministic_order(kogane):
    """Tool schemas serialize in a stable sort-by-name order, not
    gate-match/set-iteration order — the SAME gated tool set must
    produce an identically-ordered schema list every call, or the
    request's cacheable prefix shuffles for no reason."""
    failures = []
    for _ in range(5):
        specs = kogane._select_tool_specs("play some asake and remind me in 10 minutes")
        names = [s["function"]["name"] for s in specs]
        if names != sorted(names):
            failures.append(f"tool schemas not in sorted order: {names}")
    # same gated set from a differently-worded message -> identical order
    specs_a = kogane._select_tool_specs("play some asake")
    specs_b = kogane._select_tool_specs("play something by Burna Boy")
    names_a = [s["function"]["name"] for s in specs_a]
    names_b = [s["function"]["name"] for s in specs_b]
    if set(names_a) == set(names_b) and names_a != names_b:
        failures.append(f"same gated set produced different orders: {names_a} vs {names_b}")
    return (not failures, "; ".join(failures))


class _FakeUsageDetails:
    def __init__(self, cached_tokens):
        self.cached_tokens = cached_tokens


class _FakeUsage:
    def __init__(self, prompt_tokens, cached_tokens=None, flat_cached=None):
        self.prompt_tokens = prompt_tokens
        self.prompt_tokens_details = (
            _FakeUsageDetails(cached_tokens) if cached_tokens is not None else None)
        if flat_cached is not None:
            self.cached_tokens = flat_cached


def test_log_cache_usage(kogane):
    """Reports exactly what the API's own usage object says — the
    OpenAI-compatible nested shape, a flatter fallback shape, and a
    missing/None usage (never fabricates a number, never crashes)."""
    import io as _io, contextlib
    failures = []

    buf = _io.StringIO()
    with contextlib.redirect_stdout(buf):
        kogane._log_cache_usage(_FakeUsage(1000, cached_tokens=640))
    if "[Kogane] cache: 640/1000 input tokens" not in buf.getvalue():
        failures.append(f"nested prompt_tokens_details shape not logged correctly: {buf.getvalue()!r}")

    buf2 = _io.StringIO()
    with contextlib.redirect_stdout(buf2):
        kogane._log_cache_usage(_FakeUsage(500, flat_cached=200))
    if "[Kogane] cache: 200/500 input tokens" not in buf2.getvalue():
        failures.append(f"flat cached_tokens shape not logged correctly: {buf2.getvalue()!r}")

    buf3 = _io.StringIO()
    with contextlib.redirect_stdout(buf3):
        kogane._log_cache_usage(None)   # must never raise
    if buf3.getvalue():
        failures.append(f"a None usage must be silent, got {buf3.getvalue()!r}")
    return (not failures, "; ".join(failures))


def test_i1_unaffected_by_reorder(kogane):
    """I1: casual date/time questions still answer from CURRENT CONTEXT
    without a get_current_time call — untouched by the reorder, since
    the model still receives the exact same NOW line, just in its own
    message instead of concatenated into the system prompt string."""
    time_spec = kogane.TOOL_SPECS_BY_NAME.get("get_current_time", {})
    desc = time_spec.get("function", {}).get("description", "")
    if "CURRENT CONTEXT" not in desc:
        return False, ("get_current_time's own description must still point back "
                        "at CURRENT CONTEXT for casual questions")
    vol_msgs = kogane._facts_and_context_messages()
    if not any(m["content"].split("\n")[1].startswith("NOW:") for m in vol_msgs
               if m["content"].startswith("CURRENT CONTEXT:")):
        return False, "CURRENT CONTEXT message must still carry the NOW line"
    return True, ""


def test_prompt_cache_alignment(kogane):
    checks = [
        ("static prefix identical across consecutive turns",
         test_message_order_static_prefix_first(kogane)),
        ("tool schemas in deterministic sorted order",
         test_tool_schema_deterministic_order(kogane)),
        ("cache-usage logging (nested/flat/missing shapes)", test_log_cache_usage(kogane)),
        ("I1 (casual NOW questions) unaffected by the reorder",
         test_i1_unaffected_by_reorder(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 13: palette token contrast (WCAG) + gradient ban ──────────
def _srgb_linear(c: int) -> float:
    c = c / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _relative_luminance(hex_color: str) -> float:
    hex_color = hex_color.lstrip("#")
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _srgb_linear(r) + 0.7152 * _srgb_linear(g) + 0.0722 * _srgb_linear(b)


def contrast_ratio(hex1: str, hex2: str) -> float:
    """Pure WCAG 2.x contrast ratio between two hex colors, order-independent.
    (L_lighter + 0.05) / (L_darker + 0.05), each L a relative luminance in
    [0, 1]. Result ranges 1.0 (identical) to 21.0 (black vs white)."""
    l1, l2 = _relative_luminance(hex1), _relative_luminance(hex2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


_GRADIENT_RE = re.compile(
    r"QLinearGradient|QRadialGradient|QConicalGradient|"
    r"qlineargradient|qradialgradient|qconicalgradient", re.IGNORECASE)


def test_palette_contrast(kogane):
    """Data-level enforcement of the token-system audit: body text and the
    gold accent must clear WCAG AA/interactive minimums against every
    surface they actually sit on, and no gradient — banned in this dark
    elevation-ladder palette (depth comes from lighter charcoal per level,
    not shadows/gradients) — has crept into kogane.py's QSS."""
    checks = [
        ("P.text on P.bg", kogane.P.text, kogane.P.bg, 4.5),
        ("P.text on P.surface", kogane.P.text, kogane.P.surface, 4.5),
        ("P.text_muted on P.surface", kogane.P.text_muted, kogane.P.surface, 3.0),
        ("P.accent on P.bg", kogane.P.accent, kogane.P.bg, 3.0),
    ]
    print("[Kogane] contrast token table (WCAG 2.x):", flush=True)
    failures = []
    for name, fg, bg, minimum in checks:
        ratio = contrast_ratio(fg, bg)
        ok = ratio >= minimum
        print(f"[Kogane]   {name:<26} {fg} on {bg}  ratio={ratio:.2f}  "
              f"(need >= {minimum})  {'PASS' if ok else 'FAIL'}", flush=True)
        if not ok:
            failures.append(f"{name}: ratio {ratio:.2f} < required {minimum}")

    kogane_path = kogane.__file__
    with open(kogane_path, encoding="utf-8") as f:
        src = f.read()
    grad_hits = _GRADIENT_RE.findall(src)
    if grad_hits:
        failures.append(f"gradient usage found in kogane.py: {grad_hits}")

    return (not failures, "; ".join(failures))


# ── section 14: BUG A — typo-resilient gates + gate-miss safety valve ──
def test_calendar_gate_typo_resilience(kogane):
    """The reported symptom: 'can you set an evet on the 27th july' (a
    dropped-letter typo of 'event') must still pull in the calendar
    schemas — a literal 'event' keyword match doesn't survive that typo.
    Paired negative cases guard against the stem swallowing unrelated
    words (the exact failure mode word-boundary matching was added to
    prevent in v9.9)."""
    failures = []
    positive = [
        "can you set an evet on the 27th july",
        "set an event on the 27th july",
        "july 27th works for me",
        "let's meet on 3rd of august",
        "add a calender entry for mom's birthday",
    ]
    for msg in positive:
        gated = {s["function"]["name"] for s in kogane._select_tool_specs(msg)}
        if "create_calendar_event" not in gated:
            failures.append(f"{msg!r}: expected create_calendar_event gated in, "
                             f"got {gated - set(kogane._CORE_TOOL_NAMES)}")
    negative = [
        "we'll figure it out eventually",
        "even so, I disagree",
        "she will prevent this somehow",
        "every day I run three miles",
        "good evening, how are you",
    ]
    for msg in negative:
        gated = {s["function"]["name"] for s in kogane._select_tool_specs(msg)}
        if "create_calendar_event" in gated:
            failures.append(f"{msg!r}: calendar gate should NOT fire, but did")
    return (not failures, "; ".join(failures))


def test_gate_miss_safety_valve(kogane):
    """After a NO-TOOL reply, a blunt 'can't/cannot/unable to <action
    verb>' refusal must print a '[Kogane] gate miss: ...' line — BUG A's
    second half: the original valve only caught 'I don't have/support/
    access...' phrasing, not 'I can't create calendar events', so the
    exact miss from the bug report never got logged."""
    import io, contextlib
    failures = []
    cases = [
        ("can you set an event", "I can't create calendar events for you.", True),
        ("play some music", "I'm unable to play that right now.", True),
        ("open notepad", "I don't have access to that application.", True),
        ("send an email", "I cannot send emails without an address.", True),
        ("hello", "Hello! How can I help you today?", False),
        ("what's 2+2", "That's 4.", False),
    ]
    for user_msg, reply, expect_miss in cases:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            kogane._log_gate_miss_if_needed(user_msg, reply)
        got_miss = "[Kogane] gate miss:" in buf.getvalue()
        if got_miss != expect_miss:
            failures.append(f"{reply!r}: expected gate-miss-logged={expect_miss} "
                             f"got {got_miss}")
    return (not failures, "; ".join(failures))


def test_gate_carry_over_unit(kogane):
    """_select_tool_specs(message, carry_forward=...) is additive and
    opt-in — every existing call site that omits carry_forward is
    untouched — and _match_gated_tool_names is the pure per-message
    match used both for this turn's schemas and for what the NEXT turn
    should carry. Message-pair -> expected schema set, per spec."""
    failures = []
    core = set(kogane._CORE_TOOL_NAMES)

    # Pure matching, no carry-over requested: identical to pre-carry-over
    # behavior (regression guard for every existing caller).
    plain = {s["function"]["name"] for s in kogane._select_tool_specs("play some asake")}
    if plain - core != {"play", "media_control", "reconnect_spotify"}:
        failures.append(f"carry_forward-less call regressed: {plain}")

    # Turn A: "can you write me a document about llamas" -> matches document.
    turn_a_matched = kogane._match_gated_tool_names(
        "can you write me a document about llamas")
    if "create_document" not in turn_a_matched:
        failures.append(f"turn A should match create_document: {turn_a_matched}")

    # Turn B: bare "yes" — matches nothing on its own, but carrying turn
    # A's set forward must still attach create_document.
    turn_b_own = kogane._match_gated_tool_names("yes")
    if turn_b_own:
        failures.append(f"'yes' alone should match no gate: {turn_b_own}")
    turn_b_schemas = {s["function"]["name"] for s in
                       kogane._select_tool_specs("yes", carry_forward=turn_a_matched)}
    if "create_document" not in turn_b_schemas:
        failures.append(f"carried create_document missing from turn B: {turn_b_schemas}")
    if not (core <= turn_b_schemas):
        failures.append(f"carry-over must not drop core tools: {turn_b_schemas}")

    # Turn C: an unrelated message with EMPTY carry_forward (simulating
    # the one-turn-grace clearing — turn B's own matches were empty, so
    # nothing should propagate to turn C) — create_document must be gone.
    turn_c_schemas = {s["function"]["name"] for s in
                       kogane._select_tool_specs("what's the weather", carry_forward=set())}
    if "create_document" in turn_c_schemas:
        failures.append(f"stale carry-over leaked past one turn: {turn_c_schemas}")

    return (not failures, "; ".join(failures))


def test_gate_carry_over_end_to_end(kogane):
    """Full ask_groq repro of the reported bug: a document offer, then a
    bare 'yes' — create_document must be attached on the confirmation
    turn even though 'yes' alone matches no gate keyword, and the module-
    level carry state must reset cleanly on a fresh conversation."""
    kogane.conversation_history.clear()
    kogane._last_turn_gated_names = set()
    orig_client = kogane.groq_client
    orig_run_tool = kogane._run_tool
    failures = []
    try:
        round1 = [text_chunk("Want me to write that up as a document?"), finish_chunk("stop")]
        client1 = FakeGroqClient([round1])
        kogane.groq_client = client1
        kogane.ask_groq("can you write me a document about llamas",
                         "can you write me a document about llamas", _noop, _noop)
        if "create_document" not in kogane._last_turn_gated_names:
            failures.append(f"turn A didn't record create_document as carry-able: "
                             f"{kogane._last_turn_gated_names}")

        round2 = [
            toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="create_document",
                            arguments=json.dumps({"filename": "llamas", "content": "# Llamas"}))),
            finish_chunk("tool_calls"),
        ]
        # create_document isn't in ACTION_TOOLS, so it never short-circuits
        # — a follow-up synthesis round always follows the tool call.
        round3 = [text_chunk("Done — llamas.docx is ready."), finish_chunk("stop")]
        client2 = FakeGroqClient([round2, round3])
        kogane.groq_client = client2
        kogane._run_tool = (lambda name, args, status_cb, reminder_cb, user_message="",
                             files_out=None, **_kw: "OK: Created llamas.docx.")
        kogane.ask_groq("yes", "yes", _noop, _noop)
        sent_tools = {t["function"]["name"] for t in client2.chat.completions.calls[0]["tools"]}
        if "create_document" not in sent_tools:
            failures.append(f"'yes' turn didn't carry create_document into the "
                             f"request: {sent_tools}")
    finally:
        kogane.groq_client = orig_client
        kogane._run_tool = orig_run_tool
        kogane.conversation_history.clear()
        kogane._last_turn_gated_names = set()
    return (not failures, "; ".join(failures))


def test_gate_resilience(kogane):
    checks = [
        ("calendar typo/date-pattern resilience", test_calendar_gate_typo_resilience(kogane)),
        ("gate-miss safety valve", test_gate_miss_safety_valve(kogane)),
        ("carry-over unit", test_gate_carry_over_unit(kogane)),
        ("carry-over end-to-end", test_gate_carry_over_end_to_end(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 15: BUG B — open_app confirms before claiming success ──────
class _FakePopenResult:
    def __init__(self, returncode, stderr="", stdout="", hang=False):
        self.returncode = returncode
        self._stderr = stderr
        self._stdout = stdout
        self._hang = hang

    def communicate(self, timeout=None):
        if self._hang:
            import subprocess as _sp
            raise _sp.TimeoutExpired(cmd="x", timeout=timeout)
        return (self._stdout, self._stderr)


def test_open_app_confirms_success(kogane):
    """The exact BUG B repro: open_app('calendar') must never say
    'Launched calendar.' when the shell actually printed "'calendar' is
    not recognized..." — os.startfile is forced to fail (no plain
    'calendar' exe/alias in this scenario) so the old code path would
    have fallen through to a blind, unconfirmed subprocess.Popen call."""
    orig_startfile = kogane.os.startfile
    orig_popen = kogane.subprocess.Popen
    orig_which = kogane.shutil.which
    failures = []
    try:
        kogane.os.startfile = lambda target: (_ for _ in ()).throw(
            OSError("no application is associated"))
        # shutil.which gates the raw-launch last resort now (item 3
        # revision: which() answers "is this a real command" directly
        # instead of a token-shape guess) — 'calendar' never reaches that
        # gate at all (aliased), but 'somereallauncher'/'cmd' below both
        # need which() to resolve them to exercise the shell-confirm path
        # this test is actually about, deterministically (not dependent
        # on what's really on the test machine's PATH).
        kogane.shutil.which = lambda name: f"C:\\fake\\path\\{name}.exe"

        # (a) the shell genuinely can't find it — nonzero exit + stderr.
        kogane.subprocess.Popen = lambda *a, **kw: _FakePopenResult(
            1, stderr="'calendar' is not recognized as an internal or "
                      "external command, operable program or batch file.")
        result = kogane.tool_open_app("calendar")
        # ALIAS FALL-THROUGH FIX (PRE-CHECK finding, "open code"): an
        # alias whose launch fails no longer dead-ends on the spot — it
        # falls through to a real index/semantic resolution attempt, same
        # as any other miss, landing on _app_missing_reply's wording
        # (with the "web version" offer) instead of _app_not_found_
        # message's older, offer-less text.
        if not result.startswith("Couldn't find 'calendar'") or "web version" not in result:
            failures.append(f"unrecognized command must be honest failure, got {result!r}")
        if result.startswith(kogane._OK_PREFIX) or "Launched" in result:
            failures.append(f"must never claim success on a shell failure: {result!r}")

        # (b) the shell finds and runs it fine (exit 0, no error text).
        kogane.subprocess.Popen = lambda *a, **kw: _FakePopenResult(0)
        result2 = kogane.tool_open_app("somereallauncher")
        if not (result2.startswith(kogane._OK_PREFIX) and "Opened" in result2):
            failures.append(f"a genuinely confirmed shell launch should be OK: {result2!r}")

        # (c) a console app (e.g. cmd/powershell) that legitimately keeps
        # running past the confirm window still counts as launched.
        kogane.subprocess.Popen = lambda *a, **kw: _FakePopenResult(0, hang=True)
        result3 = kogane.tool_open_app("cmd")
        if not result3.startswith(kogane._OK_PREFIX):
            failures.append(f"a still-running console app should count as launched: {result3!r}")
    finally:
        kogane.os.startfile = orig_startfile
        kogane.subprocess.Popen = orig_popen
        kogane.shutil.which = orig_which
    return (not failures, "; ".join(failures))


def test_open_app_uri_alias(kogane):
    """calendar/settings/mail route through Windows shell URI protocols
    (os.startfile only — no meaningful shell fallback for a URI), and are
    just as honestly confirmable: a registered handler succeeds, an
    unregistered one fails without ever claiming success."""
    orig_startfile = kogane.os.startfile
    failures = []
    try:
        if kogane._APP_ALIASES.get("calendar") != "outlookcal:":
            failures.append(f"calendar alias should be outlookcal:, "
                             f"got {kogane._APP_ALIASES.get('calendar')!r}")
        if kogane._APP_ALIASES.get("settings") != "ms-settings:":
            failures.append(f"settings alias should be ms-settings:, "
                             f"got {kogane._APP_ALIASES.get('settings')!r}")

        opened = []
        kogane.os.startfile = lambda target: opened.append(target)
        result = kogane.tool_open_app("calendar")
        if opened != ["outlookcal:"] or not result.startswith(kogane._OK_PREFIX):
            failures.append(f"calendar should launch via outlookcal: URI, "
                             f"opened={opened} result={result!r}")

        kogane.os.startfile = lambda target: (_ for _ in ()).throw(
            OSError("no handler registered for outlookcal"))
        result2 = kogane.tool_open_app("calendar")
        # ALIAS FALL-THROUGH FIX: see test_open_app_confirms_success's
        # own note — a failed alias now falls through to a real miss
        # resolution instead of dead-ending immediately.
        if not result2.startswith("Couldn't find 'calendar'"):
            failures.append(f"unregistered URI protocol must be an honest "
                             f"failure, got {result2!r}")
    finally:
        kogane.os.startfile = orig_startfile
    return (not failures, "; ".join(failures))


def test_open_app_honesty(kogane):
    checks = [
        ("confirms via shell before claiming success", test_open_app_confirms_success(kogane)),
        ("URI alias (calendar/settings/mail)", test_open_app_uri_alias(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 15c: THREE BUGS FROM ONE TURN (Fortnite repro) ────────────
# "can u launch fortnite" -> a leaked '[Actions performed...]' marker on
# the MODEL path PLUS a false "Fortnite has been launched" claim over a
# genuinely failed launch (startfile WinError 2, shell exit 1 "not
# recognized"); separately, "open my fortnite" -> semantic resolve
# correctly returned [] but the code still attempted a doomed raw shell
# launch instead of stopping at the honest miss. Three fixes, tested
# together: (1) _rich_text is now the render-layer choke point every
# bubble's text funnels through, so a leaked marker can't survive
# regardless of producer; (2) _detect_action_fabrication generalizes the
# open_url/music/calendar success-claim guard to open_app (and the other
# ACTION_TOOLS that had none); (3) the open_app last-resort raw launch
# is now gated on _command_exists_on_path (shutil.which) — a name with
# no real PATH entry, like 'Fortnite', never reaches os.startfile/Popen
# at all.

def test_command_exists_on_path(kogane):
    """item 3 revision: shutil.which() answers "is this a real command"
    directly instead of guessing from token shape (a token-count rule
    can't tell 'ipconfig' from 'Fortnite' — both are one word)."""
    failures = []
    orig_which = kogane.shutil.which
    try:
        kogane.shutil.which = lambda name: (
            f"C:\\Windows\\System32\\{name}.exe" if name.lower() == "ipconfig" else None)
        if kogane._command_exists_on_path("ipconfig") is not True:
            failures.append("'ipconfig' resolves on PATH — should count as a real command")
        if kogane._command_exists_on_path("Fortnite") is not False:
            failures.append("'Fortnite' has no PATH entry — should not count as a real command")
        if kogane._command_exists_on_path("") is not False:
            failures.append("an empty name should never count as a real command")
    finally:
        kogane.shutil.which = orig_which
    return (not failures, "; ".join(failures))


def test_open_app_multiword_miss_never_raw_launches(kogane):
    """item 3: a name shutil.which() can't resolve on PATH, and that
    string matching AND the semantic resolver both missed, must end the
    attempt honestly — os.startfile and subprocess.Popen must never even
    be called (the exact repro: 'Fortnite' -> WinError 2 -> shell exit 1
    'not recognized', both wasted against a name confirmed absent three
    ways over: index, semantic resolve, and now which()). A real PATH
    command ('ipconfig'/'cmd'/'somereallauncher' in
    test_open_app_confirms_success) still works — deliberately untouched
    here, see test_command_exists_on_path for that half of the gate."""
    failures = []
    orig_startfile = kogane.os.startfile
    orig_popen = kogane.subprocess.Popen
    orig_which = kogane.shutil.which
    orig_index = dict(kogane._app_index)
    calls = {"startfile": [], "popen": []}
    try:
        kogane._app_index = {}
        kogane.shutil.which = lambda name: None  # nothing resolves on PATH
        kogane.os.startfile = lambda target: calls["startfile"].append(target)
        kogane.subprocess.Popen = lambda *a, **kw: calls["popen"].append(a)
        result = kogane.tool_open_app("Fortnite")
        if calls["startfile"] or calls["popen"]:
            failures.append(f"raw launch must never fire for a which()-less miss: {calls}")
        if "Couldn't find" not in result or "web version" not in result:
            failures.append(f"expected honest missing + web-version offer, got {result!r}")
        if "isn't installed" in result:
            failures.append(f"FORTNITE INVENTORY ticket, FIX B: a miss must never "
                             f"claim confident non-installation, got {result!r}")
        if result.startswith(kogane._OK_PREFIX):
            failures.append(f"must never claim success for a genuine miss: {result!r}")
    finally:
        kogane.shutil.which = orig_which
        kogane.os.startfile = orig_startfile
        kogane.subprocess.Popen = orig_popen
        kogane._app_index = orig_index
    return (not failures, "; ".join(failures))


def test_action_fabrication_guard(kogane):
    """item 2: _detect_action_fabrication generalizes the open_url/music/
    calendar success-claim guards to the remaining ACTION_TOOLS
    (open_app, media_control, set_reminder, start_call) that had none —
    a claim in the model's own reply with no confirmed call to that
    tool this turn is fabrication, exactly like the other three."""
    failures = []
    fallback = kogane._ACTION_FABRICATION_CLAIMS["open_app"][1]
    fix = kogane._detect_action_fabrication("Fortnite has been launched.", [])
    if fix != fallback:
        failures.append(f"zero-call claim should get the honest fallback, got {fix!r}")
    honest_failure = "I couldn't find 'Fortnite' among the 309 apps I know about."
    fix2 = kogane._detect_action_fabrication(
        "Fortnite has been launched.", [("open_app", honest_failure)])
    if fix2 != honest_failure:
        failures.append(f"failed-call claim should surface the tool's own honest "
                         f"text, got {fix2!r}")
    fix3 = kogane._detect_action_fabrication(
        "Notepad is now open.", [("open_app", kogane._OK_PREFIX + "Opened Notepad.")])
    if fix3 is not None:
        failures.append(f"a confirmed success must pass through untouched, got {fix3!r}")
    return (not failures, "; ".join(failures))


def test_fabrication_guard_consults_live_process_state(kogane):
    """FORTNITE PROCESS-VERIFICATION ticket, fabrication-guard scope fix:
    _detect_action_fabrication used to assert fabrication purely from an
    empty turn_tool_calls — but a LATER turn asking about/disputing an
    EARLIER turn's genuine launch always has empty turn_tool_calls (no
    open_app call of its own), with no way to tell a truthful recap
    apart from an actual hallucination. The fix consults
    _confirmed_launches (populated only from a real LaunchVerifier win,
    never a guess) cross-checked against LIVE process state — this test
    uses THIS test process itself (sys.executable) as the 'still
    running' ground truth, no mocked process list."""
    failures = []
    if kogane.win32process is None:
        return True, "pywin32 unavailable on this machine — skipped"
    orig_ledger = dict(kogane._confirmed_launches)
    kogane._confirmed_launches.clear()
    try:
        # No ledger entry at all for this app — the ORIGINAL guard
        # behaviour (assert fabrication from an empty turn_tool_calls)
        # must still hold; this fix must never make the guard MORE
        # permissive than before for a genuinely never-launched app.
        fix_no_ledger = kogane._detect_action_fabrication(
            "Fortnite has been launched.", [])
        if fix_no_ledger != kogane._ACTION_FABRICATION_CLAIMS["open_app"][1]:
            failures.append(f"with no ledger entry at all, a zero-call claim "
                             f"must still be flagged as fabrication, got "
                             f"{fix_no_ledger!r}")

        # A genuinely confirmed, STILL-ALIVE launch (this test process
        # itself) — a later turn's truthful "it's still running" recap,
        # with no open_app call this turn, must NOT be flagged.
        own_dir = os.path.dirname(sys.executable)
        kogane._record_confirmed_launch("Fortnite", install_dir=own_dir)
        fix_alive = kogane._detect_action_fabrication(
            "Fortnite is now open.", [])
        if fix_alive is not None:
            failures.append(f"a confirmed, still-alive launch must NOT be "
                             f"flagged as fabrication on a later turn with no "
                             f"tool call, got {fix_alive!r}")

        # The SAME ledger entry, but pointed at a directory nothing is
        # actually running under — the live check must catch a STALE
        # ledger entry (app was closed since) rather than trusting the
        # record forever.
        kogane._record_confirmed_launch(
            "Fortnite", install_dir=r"Z:\NoSuchGame\NotRunningAnymore")
        fix_stale = kogane._detect_action_fabrication(
            "Fortnite is now open.", [])
        if fix_stale != kogane._ACTION_FABRICATION_CLAIMS["open_app"][1]:
            failures.append(f"a stale ledger entry (nothing actually running "
                             f"under that install_dir) must still be flagged "
                             f"as fabrication, not trusted forever, got "
                             f"{fix_stale!r}")
    finally:
        kogane._confirmed_launches.clear()
        kogane._confirmed_launches.update(orig_ledger)
    return (not failures, "; ".join(failures))


def test_rich_text_render_layer_strips_marker(kogane):
    """item 1: _rich_text is the ONE choke point every bubble's text
    funnels through (finalize_stream + the non-streaming MessageBubble
    constructor both call it) — a leaked '[Actions performed...]'
    marker must never survive it regardless of which producer handed it
    a dirty string. This is exactly the backstop the grounded path
    needs: _run_hard_grounding's own reply never calls
    strip_leaked_tool_calls/strip_actions_annotation itself."""
    dirty = ("Understood. [Actions performed: open_app(app_name='Fortnite')] "
             "Fortnite has been launched.")
    html_out = kogane._rich_text(dirty)
    ok = ("Actions performed" not in html_out and "Understood." in html_out
          and "Fortnite has been launched." in html_out)
    return ok, "" if ok else f"html_out={html_out!r}"


def test_open_app_false_launch_claim_end_to_end(kogane):
    """The exact repro, end to end through ask_groq: round 1 calls
    open_app('Fortnite') and genuinely fails; round 2 is the model
    hallucinating success wrapped in its own imitation of the internal
    actions-annotation bracket format. Both the leaked marker and the
    false claim must be gone from the final reply AND from every live
    chunk the player actually saw while it streamed."""
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    orig_run_tool = kogane._run_tool
    honest_failure = "I couldn't find 'Fortnite' among the 309 apps I know about."

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="",
                       files_out=None, **_kw):
        return honest_failure

    kogane._run_tool = fake_run_tool
    args_json = json.dumps({"name": "Fortnite"})
    round1 = [
        text_chunk("Understood. "),
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="open_app",
                                           arguments=args_json)),
        finish_chunk("tool_calls"),
    ]
    round2 = [
        text_chunk("Understood. [Actions performed: "),
        text_chunk("open_app(app_name='Fortnite')] "),
        text_chunk("Fortnite has been launched."),
        finish_chunk("stop"),
    ]
    kogane.groq_client = FakeGroqClient([round1, round2])
    received = []
    try:
        reply = kogane.ask_groq("can u launch fortnite", "can u launch fortnite",
                                 _noop, _noop, chunk_cb=received.append)
        live = "".join(received)
        ok = ("Actions performed" not in reply and "Actions performed" not in live
              and "has been launched" not in reply and reply == honest_failure)
        return ok, "" if ok else f"reply={reply!r} live={live!r}"
    finally:
        kogane.groq_client = orig_client
        kogane._run_tool = orig_run_tool
        kogane.conversation_history.clear()


def test_open_app_fortnite_repro(kogane):
    checks = [
        ("command-existence gate (_command_exists_on_path)", test_command_exists_on_path(kogane)),
        ("multi-word miss never raw-launches", test_open_app_multiword_miss_never_raw_launches(kogane)),
        ("generalized action-fabrication guard", test_action_fabrication_guard(kogane)),
        ("fabrication guard consults live process state (cross-turn ledger)",
         test_fabrication_guard_consults_live_process_state(kogane)),
        ("render-layer marker guard (_rich_text)", test_rich_text_render_layer_strips_marker(kogane)),
        ("end-to-end: no marker, no false claim", test_open_app_false_launch_claim_end_to_end(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 15b: APP DISCOVERY INDEX — resolution order + honesty ─────
def test_epic_manifest_scan(kogane):
    """FORTNITE INVENTORY ticket, FIX A: a fixture .item manifest, in the
    EXACT field shape confirmed on a real machine (DisplayName/AppName/
    InstallLocation), must resolve to the launcher's silent deep-link —
    never the raw install exe (Epic titles need the launcher's own DRM/
    auth handshake). A non-.item stray file in the same directory (the
    real 'Pending' file confirmed sitting alongside real manifests) and
    a manifest missing a required field must both be skipped, never
    crash the scan."""
    failures = []
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_epic_")
    try:
        with open(os.path.join(tmp_dir, "A1B2.item"), "w", encoding="utf-8") as f:
            json.dump({"DisplayName": "Fortnite", "AppName": "Fortnite",
                       "InstallLocation": r"C:\Program Files\Epic Games\Fortnite"}, f)
        with open(os.path.join(tmp_dir, "C3D4.item"), "w", encoding="utf-8") as f:
            json.dump({"DisplayName": "No App Name Here"}, f)   # missing AppName
        with open(os.path.join(tmp_dir, "Pending"), "w", encoding="utf-8") as f:
            f.write("not a manifest at all")   # the real stray file, no .item ext
        with open(os.path.join(tmp_dir, "E5F6.item"), "w", encoding="utf-8") as f:
            f.write("{not valid json")   # malformed — must not crash the scan

        index: dict = {}
        exe_hints: dict = {}
        kogane._scan_epic_manifests(index, exe_hints, manifests_dir=tmp_dir)
        if index.get("fortnite") != "com.epicgames.launcher://apps/Fortnite?action=launch&silent=true":
            failures.append(f"expected Fortnite's silent deep-link, got {index}")
        if len(index) != 1:
            failures.append(f"expected exactly 1 entry (bad/stray files skipped), got {index}")
        if exe_hints.get("fortnite", {}).get("install_dir") != r"C:\Program Files\Epic Games\Fortnite":
            failures.append(f"expected InstallLocation captured for process "
                             f"verification, got {exe_hints}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_steam_manifest_scan(kogane):
    """FORTNITE INVENTORY ticket, FIX A: fixture appmanifest_*.acf files
    (Valve's real VDF text shape, not JSON — confirmed on a real Steam
    install: Apex Legends/Among Us/Wallpaper Engine) plus a
    libraryfolders.vdf pointing at a SECOND library folder, proving both
    the default install's own steamapps AND every extra library get
    scanned. A malformed .acf is skipped, never crashes the scan."""
    failures = []
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_steam_")
    try:
        steam_root = os.path.join(tmp_dir, "Steam")
        steamapps = os.path.join(steam_root, "steamapps")
        os.makedirs(steamapps)
        with open(os.path.join(steamapps, "appmanifest_1172470.acf"), "w", encoding="utf-8") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"1172470"\n\t"name"\t\t"Apex Legends"\n'
                    '\t"installdir"\t\t"Apex Legends"\n}\n')
        with open(os.path.join(steamapps, "appmanifest_bad.acf"), "w", encoding="utf-8") as f:
            f.write("not a real manifest")

        second_lib = os.path.join(tmp_dir, "SecondLibrary")
        second_steamapps = os.path.join(second_lib, "steamapps")
        os.makedirs(second_steamapps)
        with open(os.path.join(second_steamapps, "appmanifest_945360.acf"), "w",
                   encoding="utf-8") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"945360"\n\t"name"\t\t"Among Us"\n}\n')
        escaped_second_lib = second_lib.replace("\\", "\\\\")
        with open(os.path.join(steamapps, "libraryfolders.vdf"), "w", encoding="utf-8") as f:
            f.write('"libraryfolders"\n{\n\t"1"\n\t{\n\t\t"path"\t\t'
                    f'"{escaped_second_lib}"\n\t}}\n}}\n')

        index: dict = {}
        exe_hints: dict = {}
        kogane._scan_steam_apps(index, exe_hints, steam_root=steam_root)
        if index.get("apex legends") != "steam://rungameid/1172470":
            failures.append(f"expected Apex Legends from the default library, got {index}")
        if index.get("among us") != "steam://rungameid/945360":
            failures.append(f"expected Among Us from the SECOND library "
                             f"(libraryfolders.vdf), got {index}")
        if len(index) != 2:
            failures.append(f"expected exactly 2 entries (malformed .acf skipped), "
                             f"got {index}")
        expected_install_dir = os.path.join(steamapps, "common", "Apex Legends")
        if exe_hints.get("apex legends", {}).get("install_dir") != expected_install_dir:
            failures.append(f"expected Apex Legends' install_dir captured for "
                             f"process verification, got {exe_hints}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_open_app_resolved_alias_cache_for_launcher_apps(kogane):
    """VERIFY: 'fortnite' caches into resolved_aliases once resolved via
    the app index (Epic scan), same learned-cache mechanism the
    semantic resolver already uses — a repeat lookup is then an
    instant index hit, no re-scan, no resolver call."""
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_launcher_cache_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    orig_index = dict(kogane._app_index)
    orig_startfile = kogane.os.startfile
    try:
        kogane._app_index = {
            "fortnite": "com.epicgames.launcher://apps/Fortnite?action=launch&silent=true"}
        opened = []
        kogane.os.startfile = lambda target: opened.append(target)
        result = kogane.tool_open_app("fortnite")
        if "com.epicgames.launcher://apps/Fortnite?action=launch&silent=true" not in opened:
            failures.append(f"expected the Epic deep-link to actually launch, "
                             f"opened={opened}")
        if not result.startswith(kogane._OK_PREFIX):
            failures.append(f"expected a confirmed launch, got {result!r}")
    finally:
        kogane._app_index = orig_index
        kogane.os.startfile = orig_startfile
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_app_missing_reply_states_sources_never_claims_not_installed(kogane):
    """FORTNITE INVENTORY ticket, FIX B: a miss is 'missing', never a
    confident 'isn't installed' claim (which was FALSE for the actual
    reported case — Fortnite was genuinely installed, just via a source
    that wasn't enumerated yet). States what was searched; the web-
    version offer comes AFTER that honest statement, never instead."""
    failures = []
    msg = kogane._app_missing_reply("fortnite", 42)
    if "isn't installed" in msg:
        failures.append(f"must never claim confident non-installation: {msg!r}")
    if "Couldn't find 'fortnite'" not in msg:
        failures.append(f"must name the query honestly: {msg!r}")
    if "42" not in msg:
        failures.append(f"must state how many apps were actually searched: {msg!r}")
    if "Epic" not in msg or "Steam" not in msg:
        failures.append(f"must state what was searched, incl. the new sources: {msg!r}")
    web_idx = msg.find("web version")
    found_idx = msg.find("Couldn't find")
    if web_idx == -1 or found_idx == -1 or web_idx < found_idx:
        failures.append(f"the web-version offer must come AFTER the honest "
                         f"statement, never instead of it: {msg!r}")
    return (not failures, "; ".join(failures))


def test_matching_pids_path_based_live(kogane):
    """FORTNITE PROCESS-VERIFICATION ticket, FIX 1: a launcher-brokered
    target's exe_hint (the URI string itself) can never substring-match
    any real process's exe basename — confirmed live on this machine
    against Fortnite's real Epic manifest (InstallLocation=
    'D:\\Fortnite\\Fortnite', LaunchExecutable=
    'FortniteGame/Binaries/Win64/FortniteLauncher.exe', itself an
    intermediate anti-cheat stub, NOT the real game process — so
    matching has to be install_dir PATH-based, not name-based). This
    proves _matching_pids' new install_dir/exe_basename branch against
    a REAL running process on this machine (THIS test process itself,
    sys.executable) rather than a mock — the same
    PROCESS_QUERY_LIMITED_INFORMATION + QueryFullProcessImageNameW path
    Fortnite (EasyAntiCheat-protected) needs, since the older
    PROCESS_QUERY_INFORMATION | PROCESS_VM_READ + GetModuleFileNameEx
    combo is denied by anti-cheat-protected processes."""
    if kogane.win32process is None:
        return True, "pywin32 unavailable on this machine — skipped"
    failures = []
    own_dir = os.path.dirname(sys.executable)
    own_basename = os.path.basename(sys.executable)
    own_pid = os.getpid()

    by_dir = kogane._matching_pids(None, install_dir=own_dir)
    if own_pid not in by_dir:
        failures.append(f"expected this test's own live pid {own_pid} to match "
                         f"by install_dir={own_dir!r}, got {by_dir!r}")

    by_basename = kogane._matching_pids(None, exe_basename=own_basename)
    if own_pid not in by_basename:
        failures.append(f"expected this test's own live pid {own_pid} to match "
                         f"by exe_basename={own_basename!r}, got {by_basename!r}")

    # A launcher-URI exe_hint substring can never match a real basename —
    # the exact gap that broke Fortnite before this fix.
    fake_uri = "com.epicgames.launcher://apps/Fortnite?action=launch&silent=true"
    by_uri_substring = kogane._matching_pids(fake_uri)
    if own_pid in by_uri_substring:
        failures.append("a URI substring must never accidentally match a real "
                         "process basename")

    no_match_dir = kogane._matching_pids(None, install_dir=r"Z:\NoSuchGame\Anywhere")
    if own_pid in no_match_dir:
        failures.append("a non-matching install_dir must not match this process")
    return (not failures, "; ".join(failures))


def test_is_launcher_brokered_target(kogane):
    """FORTNITE PROCESS-VERIFICATION ticket, FIX 3: Epic/Steam deep-links
    classify as launcher-brokered (get the long poll window) — a plain
    exe alias or a Store/PWA shell:AppsFolder target does not (those
    already have their own correct, shorter shapes)."""
    failures = []
    brokered = [
        "com.epicgames.launcher://apps/Fortnite?action=launch&silent=true",
        "steam://rungameid/1172470",
    ]
    not_brokered = [
        "chrome", "notepad", "shell:AppsFolder\\Crunchyroll!App", None, "",
    ]
    for target in brokered:
        if not kogane._is_launcher_brokered_target(target):
            failures.append(f"expected {target!r} to classify as launcher-brokered")
    for target in not_brokered:
        if kogane._is_launcher_brokered_target(target):
            failures.append(f"expected {target!r} to NOT classify as launcher-brokered")
    return (not failures, "; ".join(failures))


def test_app_index_resolution(kogane):
    """Reproduces the Crunchyroll repro directly: a Store/PWA app with no
    plain .exe has to resolve through the background-built index, alias
    map still wins when both exist, multiple substring hits return a
    ToolAmbiguous (CLARIFYCHOICE ticket — never a string, never a guess),
    and a genuine miss names its closest index neighbors instead of a
    bare 'not found'."""
    failures = []
    orig_index = dict(kogane._app_index)
    orig_startfile = kogane.os.startfile
    orig_pending_clarify = kogane._pending_clarify
    orig_clarify_budget = dict(kogane._clarify_asks_by_conv)
    try:
        kogane._app_index = {
            "crunchyroll": "shell:AppsFolder\\Crunchyroll_abc!App",
            "capcut": "shell:AppsFolder\\CapCut_xyz!App",
            "discord": r"C:\Start Menu\Programs\Discord.lnk",
        }
        opened = []
        kogane.os.startfile = lambda target: opened.append(target)

        result = kogane.tool_open_app("Crunchyroll")
        if (opened != ["shell:AppsFolder\\Crunchyroll_abc!App"]
                or not result.startswith(kogane._OK_PREFIX)):
            failures.append(f"exact index match failed: opened={opened} result={result!r}")

        opened.clear()
        result2 = kogane.tool_open_app("disc")
        if opened != [r"C:\Start Menu\Programs\Discord.lnk"]:
            failures.append(f"substring single-hit match failed: opened={opened} result2={result2!r}")

        opened.clear()
        result3 = kogane.tool_open_app("c")
        if not isinstance(result3, kogane.ToolAmbiguous):
            failures.append(f"ambiguous case should return ToolAmbiguous, got "
                             f"{type(result3).__name__}: {result3!r}")
        elif len(result3.candidates) < 2:
            failures.append(f"ambiguous case should list real candidates, "
                             f"got {result3.candidates}")
        if opened:
            failures.append(f"ambiguous case must never launch anything, opened={opened}")

        kogane._app_index["notepad"] = "shell:AppsFolder\\WrongNotepad!App"
        opened.clear()
        result4 = kogane.tool_open_app("notepad")
        if opened != ["notepad"]:
            failures.append(f"alias map should win over an index match, opened={opened}")
    finally:
        kogane._app_index = orig_index
        kogane.os.startfile = orig_startfile
        kogane._pending_clarify = orig_pending_clarify
        kogane._clarify_asks_by_conv = orig_clarify_budget
    return (not failures, "; ".join(failures))


def test_app_not_found_closest_matches(kogane):
    orig_index = dict(kogane._app_index)
    orig_startfile = kogane.os.startfile
    orig_popen = kogane.subprocess.Popen
    failures = []
    try:
        kogane._app_index = {"crunchyroll": "shell:AppsFolder\\Crunchyroll_abc!App"}
        kogane.os.startfile = lambda target: (_ for _ in ()).throw(
            OSError("no application is associated"))
        kogane.subprocess.Popen = lambda *a, **kw: _FakePopenResult(
            1, stderr="'crunchyrol' is not recognized as an internal or "
                      "external command, operable program or batch file.")
        result = kogane.tool_open_app("crunchyrol")
        if "Couldn't find" not in result or "Crunchyroll" not in result:
            failures.append(f"expected honest failure naming Crunchyroll as "
                             f"closest match, got {result!r}")
    finally:
        kogane._app_index = orig_index
        kogane.os.startfile = orig_startfile
        kogane.subprocess.Popen = orig_popen
    return (not failures, "; ".join(failures))


def test_refresh_apps_fastpath_matcher(kogane):
    failures = []
    positive = ["refresh apps", "Refresh Apps.", "refresh app",
                "rescan apps", "refresh the app index"]
    negative = ["refresh apps please open notepad", "apps refresh", "refresh"]
    for t in positive:
        if not kogane._match_refresh_apps_fastpath(t):
            failures.append(f"expected match for {t!r}")
    for t in negative:
        if kogane._match_refresh_apps_fastpath(t):
            failures.append(f"expected NO match for {t!r}")
    return (not failures, "; ".join(failures))


def test_app_normalize_key(kogane):
    """NORMALIZED MATCHING: lowercase, digits/spaces/punctuation all
    collapse away, so 'EA SPORTS FC 26' / 'ea sports fc26' / 'fc26' all
    reduce to keys that contain/are-contained-in one another."""
    failures = []
    cases = [
        ("EA SPORTS FC 26", "easportsfc26"),
        ("ea sports fc26", "easportsfc26"),
        ("fc26", "fc26"),
        ("Crunchyroll", "crunchyroll"),
        ("", ""),
    ]
    for raw, expected in cases:
        got = kogane._normalize_app_key(raw)
        if got != expected:
            failures.append(f"{raw!r}: expected {expected!r}, got {got!r}")
    return (not failures, "; ".join(failures))


def test_app_index_match_order_table(kogane):
    """APP INDEX GAPS: the exact reported bug — 'ea sports fc26' and
    'EA Sports FC 26' both failed against an 'EA SPORTS FC 26.lnk' entry
    (indexed as 'ea sports fc 26'). Table covers all 4 ordered match
    steps (exact -> query-in-entry -> entry-in-query -> token overlap)
    plus the determinism requirement: every phrasing of the SAME app
    resolves to the SAME target, no model involved."""
    failures = []
    orig_index = dict(kogane._app_index)
    try:
        kogane._app_index = {
            "ea sports fc 26": r"C:\Users\p\Desktop\EA SPORTS FC 26.lnk",
            "discord": r"C:\Start Menu\Programs\Discord.lnk",
            "capcut": "shell:AppsFolder\\CapCut_xyz!App",
        }
        fc26_target = r"C:\Users\p\Desktop\EA SPORTS FC 26.lnk"
        # DETERMINISM: every phrasing of the same game resolves to the
        # exact same target — no phrasing-dependent variance.
        for query in ("fc26", "ea sports fc26", "EA Sports FC 26",
                      "EA SPORTS FC 26", "ea  sports  fc  26"):
            target, _label = kogane._resolve_app_index(query)
            if target != fc26_target:
                failures.append(f"{query!r}: expected {fc26_target!r}, got {target!r}")

        # Step 3 (entry key contained in query key): a longer phrase
        # naming a shorter installed app.
        target2, _ = kogane._resolve_app_index("please launch discord for me")
        if target2 != r"C:\Start Menu\Programs\Discord.lnk":
            failures.append(f"entry-in-query step failed, got {target2!r}")

        # No match at all -> honest (None, None), never a guess.
        target3, label3 = kogane._resolve_app_index("totallyunrelatedxyz123")
        if target3 is not None:
            failures.append(f"expected no match, got {(target3, label3)!r}")
    finally:
        kogane._app_index = orig_index
    return (not failures, "; ".join(failures))


def test_app_index_settings_like_tie_break(kogane):
    """OFFICE RESOLUTION QUALITY ticket, FIX A/B: reproduces the exact
    live bug — 'open office' on a machine with WPS Office (no real MS
    Office) confidently resolved to 'Office Language Preferences' (a
    settings/AppsFolder sub-item whose normalized key happens to start
    with 'office', while the real WPS Office install doesn't) because
    the old tie-break treated a unique startswith hit as a confident
    winner. That branch is gone; settings-like entries (see
    _is_settings_like_name/_is_settings_like_target) are excluded from
    the FUZZY candidate pool before any winner is picked, so 'office'
    must now come back AMBIGUOUS over the real apps only — never a
    single confident (and wrong) launch target."""
    failures = []
    orig_index = dict(kogane._app_index)
    orig_settings_like = set(kogane._app_index_settings_like)
    try:
        kogane._app_index = {
            "office language preferences": "shell:AppsFolder\\Microsoft.Office.SETLANG.EXE.15",
            "telemetry log for office": "shell:AppsFolder\\Microsoft.Office.msoev.exe.15",
            "uninstall wps office": r"C:\Kingsoft\WPS Office\utility\uninst.exe",
            "wps office": "shell:AppsFolder\\Kingsoft.Office.KPrometheus",
            "wps office configuration tools": r"C:\Kingsoft\WPS Office\office6\ksomisc.exe",
        }
        kogane._app_index_settings_like = {
            k for k in kogane._app_index if kogane._is_settings_like_name(k)
        }
        expected_settings = {"office language preferences", "uninstall wps office",
                              "wps office configuration tools"}
        if kogane._app_index_settings_like != expected_settings:
            failures.append(f"name classifier: expected {expected_settings}, "
                             f"got {kogane._app_index_settings_like}")

        target, hits = kogane._resolve_app_index("office")
        if target != "AMBIGUOUS":
            failures.append(f"expected AMBIGUOUS for 'office', got {(target, hits)!r} — "
                             f"a settings/AppsFolder sub-item must never win a fuzzy tie")
        elif "office language preferences" in hits:
            failures.append(f"settings-like entry must not be offered as a candidate, "
                             f"got {hits}")
        elif set(hits) != {"telemetry log for office", "wps office"}:
            failures.append(f"expected exactly the two real Office candidates, got {hits}")

        # A genuinely unique real app must still resolve directly, no
        # picker — the settings filter must never manufacture ambiguity
        # out of a clean single hit.
        kogane._app_index["obsidian"] = r"C:\Obsidian\Obsidian.exe"
        target2, label2 = kogane._resolve_app_index("obsidian")
        if target2 != r"C:\Obsidian\Obsidian.exe" or label2 != "obsidian":
            failures.append(f"unique real app must still resolve directly, "
                             f"got {(target2, label2)!r}")

        # An EXACT request for a settings item by its own full name is a
        # deliberate ask, not a manufactured tie — still honored.
        target3, label3 = kogane._resolve_app_index("office language preferences")
        if target3 != "shell:AppsFolder\\Microsoft.Office.SETLANG.EXE.15":
            failures.append(f"exact settings-like name must still resolve, "
                             f"got {(target3, label3)!r}")

        # Name classifier word list, spot-checked individually.
        name_cases = [
            ("Office Language Preferences", True), ("Display Settings", True),
            ("Sound Options", True), ("Network Repair Tool", True),
            ("Uninstall Zoom", True), ("System Configuration", True),
            ("WPS Office", False), ("Discord", False), ("Notepad", False),
        ]
        for nm, expected in name_cases:
            got = kogane._is_settings_like_name(nm)
            if got != expected:
                failures.append(f"_is_settings_like_name({nm!r}): expected {expected}, got {got}")

        # Target-type classifier: .cpl/.msc and shell-execute host exes.
        target_cases = [
            (r"C:\WINDOWS\system32\services.msc", True),
            (r"C:\WINDOWS\system32\Sound.cpl", True),
            (r"C:\WINDOWS\system32\control.exe", True),
            (r"C:\WINDOWS\system32\rundll32.exe", True),
            (r"C:\Program Files\Discord\Discord.exe", False),
            (None, False),
        ]
        for tp, expected in target_cases:
            got = kogane._is_settings_like_target(tp)
            if got != expected:
                failures.append(f"_is_settings_like_target({tp!r}): expected {expected}, got {got}")
    finally:
        kogane._app_index = orig_index
        kogane._app_index_settings_like = orig_settings_like
    return (not failures, "; ".join(failures))


def test_app_close_match_cutoff(kogane):
    """CLOSEST-MATCH SUGGESTIONS: cutoff=0.6 on NORMALIZED keys — the
    reported bug offered nonsense ('EA App Updater', 'Steam Support
    Center') for 'ea sports fc26'; those must NOT clear the cutoff, and
    a miss with nothing above it says so plainly instead of naming a bad
    guess. A genuine near-typo (a dropped space/letter) still surfaces."""
    failures = []
    orig_index = dict(kogane._app_index)
    try:
        kogane._app_index = {
            "ea app updater": r"C:\EA\EAAppUpdater.exe",
            "steam support center": r"C:\Steam\SupportCenter.exe",
        }
        msg = kogane._app_not_found_message("ea sports fc26")
        if "EA App Updater" in msg or "Steam Support Center" in msg:
            failures.append(f"expected no nonsense suggestion for 'ea sports fc26', "
                             f"got {msg!r}")
        if not msg.startswith("I couldn't find 'ea sports fc26'"):
            failures.append(f"expected the honest-miss wording, got {msg!r}")

        kogane._app_index = {"crunchyroll": "shell:AppsFolder\\Crunchyroll_abc!App"}
        msg2 = kogane._app_not_found_message("crunchyrol")
        if "Crunchyroll" not in msg2:
            failures.append(f"expected a genuine near-typo match surfaced, got {msg2!r}")
    finally:
        kogane._app_index = orig_index
    return (not failures, "; ".join(failures))


def test_app_desktop_scan(kogane):
    """INDEX SOURCES: %USERPROFILE%\\Desktop and %PUBLIC%\\Desktop are
    scanned for *.lnk, non-recursive — a shortcut in a Desktop subfolder
    (the player's own organization, not an app to index) must NOT be
    picked up."""
    failures = []
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_desktop_")
    try:
        desktop = os.path.join(tmp_dir, "Desktop")
        os.makedirs(desktop, exist_ok=True)
        with open(os.path.join(desktop, "EA SPORTS FC 26.lnk"), "wb") as f:
            f.write(b"")
        subfolder = os.path.join(desktop, "Games")
        os.makedirs(subfolder, exist_ok=True)
        with open(os.path.join(subfolder, "Nested.lnk"), "wb") as f:
            f.write(b"")
        with open(os.path.join(desktop, "not_a_shortcut.txt"), "wb") as f:
            f.write(b"")

        orig_userprofile = kogane.os.environ.get("USERPROFILE")
        orig_public = kogane.os.environ.get("PUBLIC")
        kogane.os.environ["USERPROFILE"] = tmp_dir
        kogane.os.environ["PUBLIC"] = os.path.join(tmp_dir, "nonexistent_public")
        try:
            index: dict = {}
            kogane._scan_desktop_lnks(index)
        finally:
            if orig_userprofile is not None:
                kogane.os.environ["USERPROFILE"] = orig_userprofile
            if orig_public is not None:
                kogane.os.environ["PUBLIC"] = orig_public

        if "ea sports fc 26" not in index:
            failures.append(f"expected the Desktop .lnk indexed, got {list(index)}")
        if "nested" in index:
            failures.append(f"a subfolder .lnk must NOT be indexed (non-recursive), "
                             f"got {list(index)}")
        if len(index) != 1:
            failures.append(f"expected exactly one indexed entry, got {index}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_app_index_source_counts_logged(kogane):
    """Startup logs per-source counts: 'app index: N start-menu, M
    desktop, K store, ... epic, ... steam' — proves each source
    actually contributed rather than silently merging into one opaque
    total. Epic/Steam mocked too (FORTNITE INVENTORY ticket) — this
    machine's own REAL manifests would otherwise leak into what's
    supposed to be a deterministic, machine-independent fixture."""
    import io as _io, contextlib
    failures = []
    orig_start_menu = kogane._scan_start_menu_lnks
    orig_desktop = kogane._scan_desktop_lnks
    orig_uwp = kogane._scan_uwp_apps
    orig_epic = kogane._scan_epic_manifests
    orig_steam = kogane._scan_steam_apps
    try:
        kogane._scan_start_menu_lnks = lambda index, settings_like=None: index.update(
            {"discord": "d.lnk"})
        kogane._scan_desktop_lnks = lambda index: index.update(
            {"ea sports fc 26": "fc26.lnk", "valorant": "valorant.lnk"})
        kogane._scan_uwp_apps = lambda index: index.update(
            {"crunchyroll": "shell:AppsFolder\\Crunchyroll!App"})
        kogane._scan_epic_manifests = lambda index, exe_hints: index.update(
            {"fortnite": "com.epicgames.launcher://apps/Fortnite?action=launch&silent=true"})
        kogane._scan_steam_apps = lambda index, exe_hints: index.update(
            {"apex legends": "steam://rungameid/1172470"})
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            idx, _exe_hints, _settings_like = kogane._build_app_index()
        out = buf.getvalue()
        if ("1 start-menu" not in out or "2 desktop" not in out or "1 store" not in out
                or "1 epic" not in out or "1 steam" not in out):
            failures.append(f"expected the per-source count line, got: {out!r}")
        if len(idx) != 6:
            failures.append(f"expected all 6 entries merged, got {idx}")
    finally:
        kogane._scan_start_menu_lnks = orig_start_menu
        kogane._scan_desktop_lnks = orig_desktop
        kogane._scan_uwp_apps = orig_uwp
        kogane._scan_epic_manifests = orig_epic
        kogane._scan_steam_apps = orig_steam
    return (not failures, "; ".join(failures))


def test_uncertainty_gate_branch_table(kogane):
    """UNIVERSAL UNCERTAINTY CONTRACT ticket, item 1: _uncertainty_gate
    generalizes set_reminder's own dispatch pattern — pure decision from
    a candidate count plus the shared per-conversation question budget,
    reusable by any tool.

    FIX B (ClarifyChoice ticket, "one clarification mechanism, not
    two"): the 'ask' payload is now a real ToolAmbiguous, never a
    [NEED_PARAM] marker string the model has to relay — and the gate
    itself arms nothing at all (pure decision function; the CALLER's own
    consumer — _run_tool's guard, the round loop, _render_direct_tool_
    result — is what arms _pending_clarify_choice, exactly like
    open_app's own genuine-tie branch already worked)."""
    failures = []
    orig_budget = dict(kogane._clarify_asks_by_conv)
    orig_pending = kogane._pending_clarify
    orig_pending_choice = kogane._pending_clarify_choice
    orig_conv = kogane._active_conv_id
    try:
        kogane._active_conv_id = "gate-table-test"
        kogane._clarify_asks_by_conv = {}
        kogane._pending_clarify = None
        kogane._pending_clarify_choice = None

        decision, payload = kogane._uncertainty_gate("t", "p", [], "q?", {})
        if (decision, payload) != ("miss", None):
            failures.append(f"0 candidates: expected ('miss', None), got {(decision, payload)}")

        decision, payload = kogane._uncertainty_gate("t", "p", ["Only"], "q?", {})
        if (decision, payload) != ("act", "Only"):
            failures.append(f"1 candidate: expected ('act', 'Only'), got {(decision, payload)}")

        # 2-5 candidates, budget available -> ask, returning a real
        # ToolAmbiguous — the gate itself never touches any global state.
        decision, payload = kogane._uncertainty_gate(
            "t", "p", ["A", "B", "C"], "Which one?", {"x": 1})
        if decision != "ask":
            failures.append(f"2-5 candidates, budget available: expected 'ask', "
                             f"got {(decision, payload)}")
        if not isinstance(payload, kogane.ToolAmbiguous):
            failures.append(f"'ask' payload must be a real ToolAmbiguous, "
                             f"never a string: {payload!r}")
        else:
            if (payload.tool, payload.param, payload.prompt) != ("t", "p", "Which one?"):
                failures.append(f"ToolAmbiguous fields don't match the call: "
                                 f"{(payload.tool, payload.param, payload.prompt)}")
            if [c["label"] for c in payload.candidates] != ["A", "B", "C"]:
                failures.append(f"candidates must match verbatim, got {payload.candidates}")
            if payload.other_args != {"x": 1}:
                failures.append(f"other_args must round-trip, got {payload.other_args}")
        if kogane._pending_clarify is not None or kogane._pending_clarify_choice is not None:
            failures.append("the gate itself must never arm any global pending state "
                             "(pure decision function — the caller arms it)")

        # More than 5 candidates -> capped at 5 on the ToolAmbiguous.
        kogane._clarify_asks_by_conv = {}
        many = [f"App{i}" for i in range(8)]
        decision, payload = kogane._uncertainty_gate("t", "p", many, "Which?", {})
        if len(payload.candidates) != 5:
            failures.append(f"expected candidates capped at 5, got {payload.candidates}")

        # BUDGET EXHAUSTION: once _CLARIFY_BUDGET_MAX asks have fired for
        # this conversation, a NEW ambiguous case acts on the top
        # candidate instead of asking a third time — never a hang, never
        # a silent pick with no way to know it happened (logged).
        kogane._clarify_asks_by_conv = {"gate-table-test": kogane._CLARIFY_BUDGET_MAX}
        decision, payload = kogane._uncertainty_gate("t", "p", ["X", "Y"], "Which?", {})
        if (decision, payload) != ("act", "X"):
            failures.append(f"budget exhausted: expected ('act', 'X') on the top "
                             f"candidate, got {(decision, payload)}")
    finally:
        kogane._clarify_asks_by_conv = orig_budget
        kogane._pending_clarify = orig_pending
        kogane._pending_clarify_choice = orig_pending_choice
        kogane._active_conv_id = orig_conv
    return (not failures, "; ".join(failures))


def test_semantic_resolve_inventory_constrained(kogane):
    """UNIVERSAL UNCERTAINTY CONTRACT ticket, item 3: candidates are
    validated against the EXACT inventory list afterward — a name the
    model invents that isn't actually installed must never reach the
    player, even if it sounds plausible."""
    failures = []
    orig_client = kogane.groq_client
    try:
        names = ["EA SPORTS FC 26", "Notepad", "Discord"]
        # The model returns one REAL inventory name plus one it invented
        # (not in the list at all) — only the real one may survive.
        fake_json = '{"candidates": ["EA SPORTS FC 26", "FIFA 26 Ultimate"]}'
        kogane.groq_client = FakeGroqClient([_FakeMessage(content=fake_json)])
        result = kogane._semantic_resolve_from_inventory("fifa", names)
        if result != ["EA SPORTS FC 26"]:
            failures.append(f"expected only the real inventory name to survive, "
                             f"got {result}")

        # Every candidate invented -> empty list, never a fabricated one.
        kogane.groq_client = FakeGroqClient(
            [_FakeMessage(content='{"candidates": ["Totally Made Up Game"]}')])
        result2 = kogane._semantic_resolve_from_inventory("fifa", names)
        if result2 != []:
            failures.append(f"an entirely invented candidate must be rejected, "
                             f"got {result2}")

        # Malformed JSON / call failure -> honest empty list, never a crash.
        kogane.groq_client = FakeGroqClient([_FakeMessage(content="not json")])
        result3 = kogane._semantic_resolve_from_inventory("fifa", names)
        if result3 != []:
            failures.append(f"malformed JSON must fail honestly to [], got {result3}")

        # No inventory / no query -> never even calls the model.
        class _MustNotBeCalled:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kwargs):
                        raise AssertionError("must not call the model with no "
                                              "query or no inventory")
        kogane.groq_client = _MustNotBeCalled()
        if kogane._semantic_resolve_from_inventory("", names) != []:
            failures.append("a blank query must never reach the model")
        if kogane._semantic_resolve_from_inventory("fifa", []) != []:
            failures.append("an empty inventory must never reach the model")
    finally:
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


def test_resolved_alias_cache_roundtrip(kogane):
    """UNIVERSAL UNCERTAINTY CONTRACT ticket, item 4 (LEARNED CACHE): a
    confirmed resolution (fifa -> EA SPORTS FC 26) is remembered per
    (tool, normalized query) — a repeat lookup must be an instant DB hit
    with NO resolver (model) call at all, and a later correction
    ("no, I meant X") must overwrite the mapping, not duplicate it."""
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_alias_cache_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    try:
        kogane._db_init()
        if kogane.db_get_resolved_alias("open_app", "fifa") is not None:
            failures.append("a fresh DB must have no cached alias yet")

        kogane.db_save_resolved_alias("open_app", "fifa", "EA SPORTS FC 26")
        got = kogane.db_get_resolved_alias("open_app", "fifa")
        if got != "EA SPORTS FC 26":
            failures.append(f"expected the cached mapping back, got {got!r}")

        # Correction overwrites in place — never a duplicate row.
        kogane.db_save_resolved_alias("open_app", "fifa", "FIFA Mobile")
        got2 = kogane.db_get_resolved_alias("open_app", "fifa")
        if got2 != "FIFA Mobile":
            failures.append(f"a correction must overwrite the mapping, got {got2!r}")
        import sqlite3
        with sqlite3.connect(kogane.DB_PATH) as c:
            n = c.execute(
                "SELECT COUNT(*) FROM resolved_aliases WHERE tool='open_app' "
                "AND query_key='fifa'").fetchone()[0]
        if n != 1:
            failures.append(f"expected exactly one row after the correction, got {n}")

        # A DIFFERENT tool with the SAME query key is a separate mapping.
        if kogane.db_get_resolved_alias("start_call", "fifa") is not None:
            failures.append("a mapping under a different tool must not leak across tools")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_open_app_semantic_resolve_end_to_end(kogane):
    """UNIVERSAL UNCERTAINTY CONTRACT ticket VERIFY: 'open my fifa' ->
    the semantic resolver bridges it to the real installed app, a
    confirmed single high-confidence candidate acts directly (with the
    assumption disclosed) and arms the correction slot, and asking again
    hits the learned cache — genuinely no resolver call the second time."""
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_semantic_openapp_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    orig_index = dict(kogane._app_index)
    orig_startfile = kogane.os.startfile
    orig_client = kogane.groq_client
    orig_pending = kogane._pending_clarify
    try:
        kogane._app_index = {"EA SPORTS FC 26": r"C:\Games\FC26.exe"}
        opened = []
        kogane.os.startfile = lambda target: opened.append(target)
        kogane.groq_client = FakeGroqClient(
            [_FakeMessage(content='{"candidates": ["EA SPORTS FC 26"]}')])

        result = kogane.tool_open_app("fifa")
        if r"C:\Games\FC26.exe" not in opened:
            failures.append(f"expected the resolved app to actually launch, "
                             f"opened={opened}")
        if "EA SPORTS FC 26" not in result or not result.startswith(kogane._OK_PREFIX):
            failures.append(f"expected a confirmed, disclosed-assumption launch, "
                             f"got {result!r}")
        if (kogane._pending_clarify is None
                or kogane._pending_clarify.get("kind") != "correction"
                or kogane._pending_clarify.get("tool") != "open_app"):
            failures.append(f"a semantic-resolved launch must arm the correction "
                             f"slot, got {kogane._pending_clarify}")
        if kogane.db_get_resolved_alias("open_app", "fifa") != "EA SPORTS FC 26":
            failures.append("expected the resolution to be cached")

        # Asking again: instant cache hit, NO resolver call logged.
        opened.clear()
        class _MustNotBeCalled:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kwargs):
                        raise AssertionError("a cached alias must never re-call "
                                              "the semantic resolver")
        kogane.groq_client = _MustNotBeCalled()
        result2 = kogane.tool_open_app("fifa")
        if r"C:\Games\FC26.exe" not in opened:
            failures.append(f"expected the cache-hit launch too, opened={opened}")
        if not result2.startswith(kogane._OK_PREFIX):
            failures.append(f"expected a confirmed cache-hit launch, got {result2!r}")
    finally:
        kogane._app_index = orig_index
        kogane.os.startfile = orig_startfile
        kogane.groq_client = orig_client
        kogane._pending_clarify = orig_pending
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_app_discovery_index(kogane):
    checks = [
        ("resolution order (alias > exact index > substring > ambiguous)",
         test_app_index_resolution(kogane)),
        ("honest failure names closest index misses",
         test_app_not_found_closest_matches(kogane)),
        ("refresh-apps fast-path matcher", test_refresh_apps_fastpath_matcher(kogane)),
        ("normalize key (case/space/punctuation)", test_app_normalize_key(kogane)),
        ("match-order table incl. fc26 determinism", test_app_index_match_order_table(kogane)),
        ("settings-like entries never win a fuzzy tie (office bug repro)",
         test_app_index_settings_like_tie_break(kogane)),
        ("close-match cutoff (no nonsense suggestions)", test_app_close_match_cutoff(kogane)),
        ("Desktop scan (non-recursive)", test_app_desktop_scan(kogane)),
        ("per-source counts logged at build time", test_app_index_source_counts_logged(kogane)),
        ("uncertainty gate branch table (miss/act/ask/budget-exhausted)",
         test_uncertainty_gate_branch_table(kogane)),
        ("semantic resolver: inventory-constrained output rejects invented names",
         test_semantic_resolve_inventory_constrained(kogane)),
        ("resolved-alias learned cache round trip", test_resolved_alias_cache_roundtrip(kogane)),
        ("open_app semantic resolve end-to-end (fifa -> EA SPORTS FC 26, cache hit)",
         test_open_app_semantic_resolve_end_to_end(kogane)),
        ("Epic manifest scan (fixture .item, stray/malformed files skipped)",
         test_epic_manifest_scan(kogane)),
        ("Steam manifest scan (fixture .acf across two libraries, malformed skipped)",
         test_steam_manifest_scan(kogane)),
        ("open_app launches a launcher-managed app (Fortnite via Epic deep-link)",
         test_open_app_resolved_alias_cache_for_launcher_apps(kogane)),
        ("app-missing reply states sources searched, never claims not-installed",
         test_app_missing_reply_states_sources_never_claims_not_installed(kogane)),
        ("_matching_pids path/basename-based matching (live process, anti-cheat-safe API)",
         test_matching_pids_path_based_live(kogane)),
        ("launcher-brokered target classification (Epic/Steam get the long poll)",
         test_is_launcher_brokered_target(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 15c: SITE SEARCH — act, don't offer ────────────────────────
def test_site_search_fastpath_matcher(kogane):
    failures = []
    positive = [
        ("open amazon and search gaming controller", ("amazon", "gaming controller")),
        ("open youtube and search asake", ("youtube", "asake")),
        ("go to amazon and search for wireless mouse", ("amazon", "wireless mouse")),
        ("search gaming controller on amazon", ("amazon", "gaming controller")),
        ("search for asake on youtube", ("youtube", "asake")),
        ("search amazon for gaming controller", ("amazon", "gaming controller")),
        ("look up python on wikipedia", ("wikipedia", "python")),
        ("Search Crunchyroll for one piece.", ("crunchyroll", "one piece")),
    ]
    negative = [
        "what's the best gaming controller",
        "search for a good gaming controller",   # no known site named
        "is amazon down right now",
        "open notepad",
    ]
    for text, expected in positive:
        got = kogane._match_site_search_fastpath(text)
        if got != expected:
            failures.append(f"{text!r}: expected {expected}, got {got}")
    for text in negative:
        got = kogane._match_site_search_fastpath(text)
        if got is not None:
            failures.append(f"{text!r}: expected no match, got {got}")
    return (not failures, "; ".join(failures))


def test_site_search_no_extractable_query(kogane):
    """REGRESSION (TWO REGRESSIONS ticket): 'search a youtube music
    video' has a named site but no genuine search term ("music video"
    is a media-category description, not a query) — must return
    (site_key, None) so the caller clarifies, NEVER silently
    reinterpreted as a different service (the reported bug: opening
    YouTube Music instead). A genuine query alongside a site (even one
    naming a media category as part of a real title, e.g. "one piece")
    must still work normally."""
    failures = []
    got = kogane._match_site_search_fastpath("search a youtube music video")
    if got != ("youtube", None):
        failures.append(f"expected ('youtube', None) for a generic-only query, got {got}")

    got2 = kogane._match_site_search_fastpath("search youtube")
    if got2 != ("youtube", None):
        failures.append(f"bare 'search youtube' should also clarify, got {got2}")

    # "anime" is a real, specific-enough term — NOT in the generic
    # stopword list — so this one keeps working as a normal search.
    got3 = kogane._match_site_search_fastpath("search some crunchyroll anime")
    if got3 != ("crunchyroll", "anime"):
        failures.append(f"a real trailing term should still search normally, got {got3}")

    # the clean 'for'-form must be completely unaffected by the new
    # broader pattern (checked first, still wins).
    got4 = kogane._match_site_search_fastpath("search youtube for asake")
    if got4 != ("youtube", "asake"):
        failures.append(f"'search X for Y' must still extract cleanly, got {got4}")

    if not kogane._is_generic_query("music video"):
        failures.append("'music video' should be classified as a generic (non-)query")
    if kogane._is_generic_query("asake"):
        failures.append("'asake' must never be classified as generic")
    return (not failures, "; ".join(failures))


def test_site_search_query_extraction_shapes(kogane):
    """REGRESSION: 'search for kendrick lamars youtube video' matched none
    of the site-search patterns (no 'on'/'in' connector, site named mid-
    sentence with a trailing media word) and fell through to the model,
    which opened the YouTube homepage instead of search results. Covers
    every (site, query) extraction shape the fast-path matcher supports,
    plus the trailing filler-word strip (video/song/...) that keeps the
    submitted query clean regardless of where that filler word lands."""
    failures = []
    cases = [
        # "search for QUERY SITE [trailing word]" — no on/in connector.
        ("search for kendrick lamars youtube video", ("youtube", "kendrick lamars")),
        # "search for QUERY on SITE"
        ("search for asake on youtube", ("youtube", "asake")),
        # "search SITE for QUERY"
        ("search youtube for asake", ("youtube", "asake")),
        # trailing filler word before "on SITE" gets stripped too.
        ("search for one piece video on crunchyroll", ("crunchyroll", "one piece")),
        # trailing filler word landing BEFORE the site name (no "on").
        ("search for kendrick lamar song youtube", ("youtube", "kendrick lamar")),
        # "open SITE and search QUERY"
        ("open amazon and search gaming controller", ("amazon", "gaming controller")),
        # "open QUERY on SITE"
        ("open kendrick lamar's new video on youtube",
         ("youtube", "kendrick lamar's new")),
        # leading "the"/"a" inside genuine query content must survive —
        # only the fixed filler word list is stripped, never articles.
        ("search for the weeknd on youtube", ("youtube", "the weeknd")),
        # bare "open SITE" (no search verb) is not a site-search at all —
        # falls through unchanged, homepage stays the caller's job.
        ("open youtube", None),
    ]
    for text, expected in cases:
        got = kogane._match_site_search_fastpath(text)
        if got != expected:
            failures.append(f"{text!r}: expected {expected}, got {got}")
    return (not failures, "; ".join(failures))


def test_site_search_clarify_flow(kogane):
    """The GUI-level dispatch issues a P4 clarify (never opens anything)
    when query is None; the clarify-ANSWER round trip (_run_tool's
    internal-only 'site_search' handler) then opens the REAL requested
    site with the player's actual answer — never guesses, never
    silently opens the wrong destination."""
    failures = []
    orig_open = kogane.webbrowser.open
    orig_pending = kogane._pending_clarify
    try:
        opened = []
        kogane.webbrowser.open = lambda u: opened.append(u) or True

        reply = kogane._request_clarify(
            "site_search", "query", "Search YouTube for what?", {"site_key": "youtube"})
        if "[NEED_PARAM:site_search:query]" not in reply:
            failures.append(f"expected a NEED_PARAM marker for site_search, got {reply!r}")
        if opened:
            failures.append(f"a clarify ask must never open anything, opened={opened}")

        result = kogane._run_tool("site_search", {"site_key": "youtube", "query_answer": "asake"},
                                   _noop, _noop)
        if not opened or "youtube.com" not in opened[-1] or "asake" not in opened[-1]:
            failures.append(f"the clarify answer should open a real YouTube search "
                             f"for 'asake', opened={opened}")
        if not result.startswith(kogane._OK_PREFIX):
            failures.append(f"a confirmed search-page open should be OK-marked: {result!r}")
    finally:
        kogane.webbrowser.open = orig_open
        kogane._pending_clarify = orig_pending
    return (not failures, "; ".join(failures))


def test_site_search_url_templates(kogane):
    failures = []
    url = kogane._build_site_search_url("amazon", "gaming controller")
    if url != "https://www.amazon.com/s?k=gaming+controller":
        failures.append(f"amazon template wrong: {url!r}")
    url2 = kogane._build_site_search_url("youtube", "asake")
    if url2 != "https://www.youtube.com/results?search_query=asake":
        failures.append(f"youtube template wrong: {url2!r}")
    return (not failures, "; ".join(failures))


def test_amazon_url_guard(kogane):
    """The exact repro: a model-composed /dp/ link the player never typed
    must be rejected and rerouted to Amazon search, never opened as-is;
    a URL the player genuinely pasted must pass through untouched."""
    failures = []
    orig_history = list(kogane.conversation_history)
    orig_open = kogane.webbrowser.open
    try:
        opened = []
        kogane.webbrowser.open = lambda u: opened.append(u) or True

        kogane.conversation_history[:] = [
            {"role": "user", "content": "open amazon and search gaming controller"}]
        result = kogane.tool_open_url("https://www.amazon.com/Some-Gaming-Controller/dp/B0C6F3N9L4")
        if opened and "amazon.com/s?" not in opened[-1]:
            failures.append(f"hallucinated product URL should reroute to Amazon "
                             f"search, opened={opened}")
        if not result.startswith(kogane._OK_PREFIX) or "made up" not in result:
            failures.append(f"expected an honest reroute message, got {result!r}")

        opened.clear()
        pasted = "https://www.amazon.com/Real-Product/dp/B0AAAAAAAA"
        kogane.conversation_history[:] = [
            {"role": "user", "content": f"open {pasted}"}]
        result2 = kogane.tool_open_url(pasted)
        if opened != [pasted]:
            failures.append(f"a URL the player pasted must pass through "
                             f"untouched, opened={opened}")
        if "made up" in result2:
            failures.append(f"pasted URL must never be flagged as hallucinated: {result2!r}")

        # a non-Amazon or non-product URL is never touched by the guard
        opened.clear()
        kogane.conversation_history[:] = [{"role": "user", "content": "open reddit.com"}]
        kogane.tool_open_url("https://reddit.com")
        if opened != ["https://reddit.com"]:
            failures.append(f"non-Amazon URL should pass through untouched, opened={opened}")
    finally:
        kogane.conversation_history[:] = orig_history
        kogane.webbrowser.open = orig_open
    return (not failures, "; ".join(failures))


def test_site_search(kogane):
    checks = [
        ("fast-path matcher (site + query extraction)", test_site_search_fastpath_matcher(kogane)),
        ("no-extractable-query -> clarify, not a reinterpreted service",
         test_site_search_no_extractable_query(kogane)),
        ("query extraction shapes (search-for-X-site, open-X-on-site, filler strip)",
         test_site_search_query_extraction_shapes(kogane)),
        ("clarify ask -> answer round trip opens the real site",
         test_site_search_clarify_flow(kogane)),
        ("search URL templates", test_site_search_url_templates(kogane)),
        ("Amazon hallucinated-product-link guard", test_amazon_url_guard(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 15d: LATEST VIDEO — act, don't offer ───────────────────────
def test_latest_video_fastpath_matcher(kogane):
    """REGRESSION: 'open ksi's most recent youtube video' matched the
    system prompt's general channel-URL guidance and opened the
    HOMEPAGE, never the actual latest video. Covers every phrasing shape
    the matcher supports, plus the 'what's ... name' leak where the
    question stem's own apostrophe used to get swallowed into the name."""
    failures = []
    positive = [
        ("open ksi's most recent youtube video", "ksi"),
        ("latest video by KSI", "KSI"),
        ("newest video from MrBeast", "MrBeast"),
        ("what's KSI's latest video?", "KSI"),
        ("what's the latest video from mrbeast", "mrbeast"),
        ("watch Kendrick Lamar's newest video", "Kendrick Lamar"),
        ("show me asake's latest video", "asake"),
        ("pull up mrbeast's most recent video on youtube", "mrbeast"),
    ]
    negative = [
        "open notepad",
        "search youtube for asake",
        "ksi's channel",
        "most recent video",
        "open amazon and search gaming controller",
        "what's the weather like",
    ]
    for text, expected in positive:
        got = kogane._match_latest_video_fastpath(text)
        if got != expected:
            failures.append(f"{text!r}: expected {expected!r}, got {got!r}")
    for text in negative:
        got = kogane._match_latest_video_fastpath(text)
        if got is not None:
            failures.append(f"{text!r}: expected no match, got {got!r}")
    return (not failures, "; ".join(failures))


def test_latest_video_opens_videos_tab_not_homepage(kogane):
    """The tool must open <channel>/videos (newest-first), NEVER the bare
    channel homepage, and the reply wording must say exactly that — never
    claim a specific video was found (no invented video ID, same honesty
    principle as the Amazon ASIN guard)."""
    failures = []
    orig_open = kogane.webbrowser.open
    try:
        opened = []
        kogane.webbrowser.open = lambda u: opened.append(u) or True

        result = kogane.tool_open_latest_video("ksi")
        if opened != ["https://www.youtube.com/@ksi/videos"]:
            failures.append(f"expected the /videos tab, not the homepage, opened={opened}")
        clean, infos = kogane._pop_verify_tags(result)
        if not clean.startswith(kogane._OK_PREFIX):
            failures.append(f"expected an OK-marked reply, got {clean!r}")
        if "newest first" not in clean or "ksi's videos" not in clean:
            failures.append(f"wording must match what actually opened: {clean!r}")
        if not infos or infos[0][0] != "open_url":
            failures.append(f"expected a launch-verify tag, got {infos}")

        opened.clear()
        result2 = kogane.tool_open_latest_video("Kendrick Lamar")
        if opened != ["https://www.youtube.com/@KendrickLamar/videos"]:
            failures.append(f"multi-word name should collapse to a handle guess, "
                             f"opened={opened}")

        result3 = kogane.tool_open_latest_video("")
        if "[VERIFY:" in result3 or opened != ["https://www.youtube.com/@KendrickLamar/videos"]:
            failures.append(f"an empty name must not attempt any launch: {result3!r}")
    finally:
        kogane.webbrowser.open = orig_open
    return (not failures, "; ".join(failures))


def test_latest_video(kogane):
    checks = [
        ("fast-path matcher (name extraction, incl. 'what's' leak)",
         test_latest_video_fastpath_matcher(kogane)),
        ("opens /videos tab (never homepage), honest wording",
         test_latest_video_opens_videos_tab_not_homepage(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── YOUTUBE PLAY-VIDEO ticket: play_video tool, music/video routing
# split, open_url search-query preservation, "on youtube" retarget ─────
def test_play_video_fastpath_matcher(kogane):
    """FIX B: video-signal words ('video'/'youtube'/'watch'/'clip') route
    to play_video, not play_music; an explicit platform name always wins
    over the bare-play default; a bare 'play a/the video' with no
    resolvable subject matches NEITHER fast path (falls to the model for
    context resolution, e.g. what was just discussed)."""
    failures = []
    if kogane._match_play_video_fastpath("play a video about OSPF") != "OSPF":
        failures.append("expected 'OSPF' from 'play a video about OSPF'")
    if kogane._match_play_video_fastpath("play the youtube video on network security") \
            != "network security":
        failures.append("expected 'network security' from the youtube-video phrasing")
    if kogane._match_play_video_fastpath("play kendrick on youtube") != "kendrick":
        failures.append("expected 'kendrick' from 'play kendrick on youtube'")
    if kogane._match_play_music_fastpath("play kendrick on youtube") is not None:
        failures.append("explicit 'on youtube' must never fastpath to play_music")
    for text in ("play a video", "play the video", "play a video."):
        if kogane._match_play_video_fastpath(text) is not None:
            failures.append(f"{text!r} has no resolvable subject yet, expected None, "
                             f"got {kogane._match_play_video_fastpath(text)!r}")
        if kogane._match_play_music_fastpath(text) is not None:
            failures.append(f"{text!r} names video — must never fastpath to "
                             f"play_music either")
    if kogane._match_play_music_fastpath("play burna boy") != "burna boy":
        failures.append("'play burna boy' must still fastpath to play_music")
    if kogane._match_play_video_fastpath("play burna boy") is not None:
        failures.append("'play burna boy' must never match the video fastpath")
    return (not failures, "; ".join(failures))


def test_play_video_tool_resolution(kogane):
    """FIX A: resolves the top youtube.com-scoped Tavily /watch?v= result
    and reports its REAL title (rule 14: verify the result against the
    request); a query with no resolvable video falls back to opening
    YouTube's own search results and says so honestly — never a silent
    substitution or a fabricated 'now playing'."""
    failures = []
    orig_client_getter = kogane._get_tavily_client
    orig_open = kogane.webbrowser.open
    opened = []
    kogane.webbrowser.open = lambda u: (opened.append(u), True)[1]

    class _FakeTavily:
        def __init__(self, results):
            self._results = results
        def search(self, query, max_results=5, include_domains=None):
            if include_domains != ["youtube.com"]:
                raise AssertionError(f"expected a youtube.com-scoped search, "
                                      f"got include_domains={include_domains!r}")
            return {"results": self._results}

    try:
        kogane._get_tavily_client = lambda: _FakeTavily([
            {"url": "https://www.youtube.com/watch?v=abc12345678",
             "title": "Feminism Explained - A Discussion"}])
        result = kogane.tool_play_video("feminism discussion")
        if "Feminism Explained - A Discussion" not in result:
            failures.append(f"expected the REAL video title in the result, got {result!r}")
        if not opened or "watch?v=abc12345678" not in opened[-1]:
            failures.append(f"expected the specific video URL to open, got {opened!r}")
        if not result.startswith(kogane._OK_PREFIX):
            failures.append(f"a resolved video is a confirmed success, expected the "
                             f"_OK_PREFIX marker, got {result!r}")

        opened.clear()
        kogane._get_tavily_client = lambda: _FakeTavily([])   # nothing resolves
        result2 = kogane.tool_play_video("totally unresolvable obscure query")
        if "search results instead" not in result2.lower():
            failures.append(f"expected the honest search-results fallback wording, "
                             f"got {result2!r}")
        if not opened or "results?search_query=" not in opened[-1]:
            failures.append(f"expected the fallback to open YouTube search results, "
                             f"got {opened!r}")
    finally:
        kogane._get_tavily_client = orig_client_getter
        kogane.webbrowser.open = orig_open
    return (not failures, "; ".join(failures))


def test_open_url_youtube_topic_preservation(kogane):
    """FIX C (CLAUDE.md rule 13, CODE BUILDS THE URL): open_url given a
    bare YouTube homepage never opens it literally when the player's OWN
    words named a topic alongside 'youtube' — the topic is recovered
    from their text and a real /results?search_query=<topic> URL is
    built in code, never trusting the model's own bare link. A URL that
    already carries a real path (a video link, a channel) is left
    untouched — this guard only rewrites the bare-homepage case."""
    failures = []
    orig_open = kogane.webbrowser.open
    opened = []
    kogane.webbrowser.open = lambda u: (opened.append(u), True)[1]
    kogane.conversation_history.clear()
    try:
        text = "bring up a discussion on youtube about feminism, play the video"
        kogane.conversation_history.append({"role": "user", "content": text})
        result = kogane.tool_open_url("youtube.com")
        if not opened or "results?search_query=feminism" not in opened[-1]:
            failures.append(f"expected the topic-preserving search URL, got {opened!r}")
        if not result.startswith(kogane._OK_PREFIX):
            failures.append(f"expected a confirmed success, got {result!r}")

        opened.clear()
        kogane.conversation_history.clear()
        kogane.conversation_history.append(
            {"role": "user", "content": "open my youtube channel"})
        kogane.tool_open_url("https://www.youtube.com/@somechannel")
        if opened != ["https://www.youtube.com/@somechannel"]:
            failures.append(f"a URL with a real path must never be rewritten, "
                             f"got {opened!r}")
    finally:
        kogane.webbrowser.open = orig_open
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_retarget_youtube_fastpath(kogane):
    """FIX B item 4: 'on youtube' as a bare follow-up retargets the LAST
    thing asked to play, instead of starting a new, empty request — the
    reported bug's own follow-up failure ('play a video' after the first
    turn routed to Spotify). Expires after the retarget window so a
    stale 'on youtube' days later doesn't resurrect an old query. This
    is a deliberately narrow, single-slot mechanism — NOT the general
    PendingIntent system (pending_queue.md item 2, not yet built)."""
    failures = []
    orig_query, orig_at = kogane._LAST_PLAY_QUERY, kogane._LAST_PLAY_QUERY_AT
    try:
        kogane._remember_play_query("feminism discussion")
        if kogane._match_retarget_youtube_fastpath("on youtube") != "feminism discussion":
            failures.append("expected 'on youtube' to retarget the last play query")
        if kogane._match_retarget_youtube_fastpath("watch it on youtube") \
                != "feminism discussion":
            failures.append("expected 'watch it on youtube' to retarget too")
        if kogane._match_retarget_youtube_fastpath("open notepad") is not None:
            failures.append("an unrelated message must never be treated as a retarget")

        kogane._LAST_PLAY_QUERY_AT = kogane.datetime.now() - kogane.timedelta(
            seconds=kogane._LAST_PLAY_RETARGET_WINDOW_S + 1)
        if kogane._match_retarget_youtube_fastpath("on youtube") is not None:
            failures.append("a stale retarget past the window must expire")
    finally:
        kogane._LAST_PLAY_QUERY, kogane._LAST_PLAY_QUERY_AT = orig_query, orig_at
    return (not failures, "; ".join(failures))


def test_play_merge_routing(kogane):
    """TOOL COUNT REDUCTION ticket, FIX A: one "play" schema, CODE picks
    the platform from the player's own message (never the model), an
    explicit platform arg wins, and a YouTube play never inherits
    Spotify's once-per-turn cap."""
    failures = []
    r = kogane._resolve_play_platform
    for plat, msg, want in (("", "play burna boy", "spotify"),
                            ("", "play kendrick on youtube", "youtube"),
                            ("", "watch a clip about OSPF", "youtube"),
                            ("youtube", "play that one", "youtube"),
                            ("spotify", "play the video song", "spotify"),
                            ("bogus", "play asake", "spotify")):
        if r(plat, msg) != want:
            failures.append(f"_resolve_play_platform({plat!r}, {msg!r}) != {want!r}")
    # Compound turn: the video signal belongs to ONE clause only.
    compound = ("play a burna boy song on my spotify and then also open up "
                "a kendrick lamar music video on youtube")
    if r("", compound, "burna boy") != "spotify":
        failures.append("compound: the Spotify clause must not inherit the video signal")
    if r("", compound, "kendrick lamar") != "youtube":
        failures.append("compound: the video clause must resolve to youtube")
    # A music call and a video call for the same subject in one turn stay
    # two separate turn_tool_calls entries (identity keyed on resolved name).
    ttc, cal, idx = [], [], {}
    kogane._record_turn_tool_call(ttc, cal, idx, "play_music",
                                  f"{kogane._OK_PREFIX}Now playing 'x'.", {"query": "kendrick"})
    kogane._record_turn_tool_call(ttc, cal, idx, "play_video",
                                  f"{kogane._OK_PREFIX}Playing 'x' on YouTube.", {"query": "kendrick"})
    if [n for n, _ in ttc] != ["play_music", "play_video"]:
        failures.append(f"music+video same query must stay two entries, got {ttc}")
    for gone in ("play_music", "play_video"):
        if gone in kogane.TOOL_SPECS_BY_NAME:
            failures.append(f"{gone} schema must be gone after the merge")

    # _run_tool dispatch: same "play" name, different real backend.
    hits = []
    orig_m, orig_v = kogane.tool_play_music, kogane.tool_play_video
    kogane.tool_play_music = (lambda q, kind="track", status_cb=None, action="play", count=1:
                              hits.append(("music", q)) or f"{kogane._OK_PREFIX}Now playing x.")
    kogane.tool_play_video = (lambda q: hits.append(("video", q))
                              or f"{kogane._OK_PREFIX}Playing 'x' on YouTube.")
    statuses = []
    try:
        kogane._run_tool("play", {"query": "burna boy"}, statuses.append, _noop,
                         user_message="play burna boy")
        spotify_status = list(statuses)
        statuses.clear()
        kogane._run_tool("play", {"query": "kendrick"}, statuses.append, _noop,
                         user_message="play kendrick on youtube")
    finally:
        kogane.tool_play_music, kogane.tool_play_video = orig_m, orig_v
    if hits != [("music", "burna boy"), ("video", "kendrick")]:
        failures.append(f"play dispatch routed wrong: {hits}")
    if not any("checking Spotify" in s for s in spotify_status):
        failures.append(f"Spotify play must show 'checking Spotify…': {spotify_status}")
    if any("checking Spotify" in s for s in statuses):
        failures.append(f"YouTube play must not show 'checking Spotify…': {statuses}")

    # Round loop: two YouTube "play" calls in one turn both execute
    # (play_video was always uncapped); two Spotify ones get capped.
    def run_two(message):
        calls = []

        def fake_run_tool(name, args, status_cb, reminder_cb, user_message="",
                           files_out=None, **_kw):
            calls.append(name)
            return "OK: Playing 'Clip' on YouTube."

        orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
        kogane._run_tool = fake_run_tool
        kogane.groq_client = FakeGroqClient([[
            toolcall_chunk(
                _FakeToolCallDelta(0, id="c1", name="play",
                                    arguments=json.dumps({"query": "one"})),
                _FakeToolCallDelta(1, id="c2", name="play",
                                    arguments=json.dumps({"query": "two"}))),
            finish_chunk("tool_calls")],
            [text_chunk("done"), finish_chunk("stop")]])
        kogane.conversation_history.clear()
        try:
            kogane.ask_groq(message, message, _noop, _noop)
        finally:
            kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
            kogane.conversation_history.clear()
        return calls
    yt = run_two("play two youtube videos about cats")
    if yt != ["play", "play"]:
        failures.append(f"YouTube play must stay uncapped, got {yt}")
    sp = run_two("play money trees then something else")
    if sp != ["play"]:
        failures.append(f"Spotify play must keep its once-per-turn cap, got {sp}")
    return (not failures, "; ".join(failures))


def test_youtube_play_video_ticket(kogane):
    checks = [
        ("play merge routing (one schema, code picks platform, caps per platform)",
         test_play_merge_routing(kogane)),
        ("play_video fast-path matcher (video signal, explicit platform wins, "
         "bare-video falls to model)", test_play_video_fastpath_matcher(kogane)),
        ("play_video tool resolution (real title, honest search-results fallback)",
         test_play_video_tool_resolution(kogane)),
        ("open_url YouTube search-query preservation (CODE BUILDS THE URL)",
         test_open_url_youtube_topic_preservation(kogane)),
        ("'on youtube' retarget follow-up (+ expiry)",
         test_retarget_youtube_fastpath(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 16: short-circuit requires the explicit OK marker ─────────
def test_short_circuit_requires_ok_marker(kogane):
    """BUG B's second half: a tool result that merely LOOKS like success
    wording (no confirming status/exception behind it) must never be
    short-circuited and displayed verbatim — only the _OK_PREFIX marker,
    set at the exact point a tool confirmed its outcome, earns that. This
    reproduces the reported failure shape directly: open_app returning
    unconfirmed 'Launched calendar.'-style text must fall through to the
    model's own honest follow-up instead of being flashed to the player."""
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    # Old, unmarked wording that LOOKS like a success — exactly what the
    # pre-fix open_app fallback used to return unconditionally.
    kogane._run_tool = (lambda name, args, status_cb, reminder_cb, user_message="",
                         files_out=None, **_kw: "Launched calendar.")
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="open_app",
                        arguments=json.dumps({"name": "calendar"}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [text_chunk("I couldn't confirm calendar actually opened."), finish_chunk("stop")]
    client = FakeGroqClient([round1, round2])
    kogane.groq_client = client
    try:
        reply = kogane.ask_groq("open calendar", "open calendar", _noop, _noop)
        ok = (reply == "I couldn't confirm calendar actually opened."
              and len(client.chat.completions.calls) == 2)
        return ok, "" if ok else (f"reply={reply!r} "
                                   f"api_calls={len(client.chat.completions.calls)}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


# ── section 17: Google Calendar honesty (the reported "Confirmed... in
# Outlook" fabrication for a Google-tier event) ─────────────────────────
def test_calendar_google_short_circuits_verbatim(kogane):
    """End-to-end repro of the fix: a single create_calendar_event call
    on the google provider must short-circuit and hand back the exact
    un-paraphrasable NOT-SAVED-YET wording — the model never gets a
    chance to turn it into 'Confirmed... in Outlook'."""
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    ok_result = (f"{kogane._OK_PREFIX}OPENED A PREFILLED EVENT IN GOOGLE CALENDAR — "
                 f"NOT SAVED YET. The player must click Save. Details: Dad's Birthday, "
                 f"2026-08-15, all_day=True, yearly=True.")
    kogane._run_tool = (lambda name, args, status_cb, reminder_cb, user_message="",
                         files_out=None, **_kw: ok_result)
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="create_calendar_event",
                        arguments=json.dumps({"title": "Dad's Birthday", "date": "2026-08-15",
                                               "all_day": True, "yearly": True}))),
        finish_chunk("tool_calls"),
    ]
    client = FakeGroqClient([round1])
    kogane.groq_client = client
    try:
        reply = kogane.ask_groq("set an event for dad's birthday on august 15",
                                 "set an event for dad's birthday on august 15", _noop, _noop)
        expected = ok_result[len(kogane._OK_PREFIX):]
        ok = (reply == expected
              and len(client.chat.completions.calls) == 1
              and "Outlook" not in reply
              and "onfirmed" not in reply)
        return ok, "" if ok else (f"reply={reply!r} "
                                   f"api_calls={len(client.chat.completions.calls)}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_calendar_fabrication_guard_replaces_reply(kogane):
    """If a follow-up model call still happens (e.g. a multi-tool turn)
    and the model claims the event is 'confirmed'/'saved'/'added' anyway,
    the data-level guard must overwrite that reply with the tool's own
    honest text — this is the exact shape of the reported bug reproduced
    directly against _detect_calendar_fabrication."""
    failures = []
    not_saved_result = (f"{kogane._OK_PREFIX}OPENED A PREFILLED EVENT IN GOOGLE CALENDAR — "
                         f"NOT SAVED YET. The player must click Save. Details: "
                         f"Dad's Birthday, 2026-08-15, all_day=True, yearly=True.")
    turn_tool_calls = [("create_calendar_event", not_saved_result)]

    fabricated = "Confirmed. Dad's Birthday (all-day, repeats yearly) is set in Outlook."
    fix = kogane._detect_calendar_fabrication(fabricated, turn_tool_calls)
    if fix != kogane._strip_ok(not_saved_result):
        failures.append(f"fabricated reply should be replaced: got {fix!r}")

    honest_reply = "Opened it — click Save to add it, since it's not saved yet."
    fix2 = kogane._detect_calendar_fabrication(honest_reply, turn_tool_calls)
    if fix2 is not None:
        failures.append(f"an honest reply must not be touched: got {fix2!r}")

    unrelated_calls = [("web_answers", "Ulaanbaatar is the capital of Mongolia.")]
    fix3 = kogane._detect_calendar_fabrication(fabricated, unrelated_calls)
    if fix3 is not None:
        failures.append(f"no NOT SAVED YET result this turn — guard must not fire: {fix3!r}")
    return (not failures, "; ".join(failures))


def test_music_fabrication_guard_replaces_reply(kogane):
    """RUNBOOK 5.1 REGRESSION: 'queue free mind' came back self-
    contradictory — 'Queued \"free mind\" – no match found on Spotify...'
    — claiming success and failure at once. play_music (incl.
    action='queue') only ever returns _OK_PREFIX on a Spotify-confirmed
    success; any other result is honest failure text, and a reply
    claiming 'Queued'/'Now playing' on top of it must be replaced with
    the tool's own honest text — same mechanism as the calendar
    fabrication guard, reproduced directly against
    _detect_music_fabrication."""
    failures = []
    fail_result = "Couldn't find 'free mind' on Spotify."
    turn_tool_calls = [("play_music", fail_result)]

    fabricated = ('Queued "free mind" – no match found on Spotify. If you meant '
                  'a different title or artist, let me know.')
    fix = kogane._detect_music_fabrication(fabricated, turn_tool_calls)
    if fix != fail_result:
        failures.append(f"fabricated reply should be replaced: got {fix!r}")

    honest_reply = "Couldn't find that on Spotify — want to try a different title?"
    fix2 = kogane._detect_music_fabrication(honest_reply, turn_tool_calls)
    if fix2 is not None:
        failures.append(f"an honest reply must not be touched: got {fix2!r}")

    ok_result = f"{kogane._OK_PREFIX}Queued 'Money Trees' by Kendrick Lamar, up next."
    ok_calls = [("play_music", ok_result)]
    fix3 = kogane._detect_music_fabrication('Queued "Money Trees" — up next!', ok_calls)
    if fix3 is not None:
        failures.append(f"a confirmed success must not be touched: got {fix3!r}")

    # ZERO-CALL REGRESSION (compound-path audit): "didnt play" -> "I have
    # initiated playback for Kendrick Lamar again via Spotify" with NO
    # play_music call that turn — this used to sail through untouched;
    # now it must be replaced with an honest "nothing started" fallback.
    orig_rt_state = kogane._rt_music_state
    try:
        kogane._rt_music_state = None
        fix4 = kogane._detect_music_fabrication("Now playing something great!", [])
        if fix4 != kogane._MUSIC_NOT_STARTED_FALLBACK:
            failures.append(f"zero calls, no real state — must fall back honestly: {fix4!r}")

        fix5 = kogane._detect_music_fabrication(
            "I have initiated playback for Kendrick Lamar again via Spotify.", [])
        if fix5 != kogane._MUSIC_NOT_STARTED_FALLBACK:
            failures.append(f"zero-call fresh-action claim must be replaced: {fix5!r}")

        # Truthful recap allowance: a real confirmed _rt_music_state must
        # still let a "what's playing" style answer through untouched.
        kogane._rt_music_state = "Money Trees by Kendrick Lamar"
        fix6 = kogane._detect_music_fabrication(
            "Now playing Money Trees by Kendrick Lamar.", [])
        if fix6 is not None:
            failures.append(f"truthful recap of real state must not be touched: {fix6!r}")
    finally:
        kogane._rt_music_state = orig_rt_state
    return (not failures, "; ".join(failures))


def test_open_url_fabrication_guard_replaces_reply(kogane):
    """OPEN_URL FABRICATION GUARD (compound-path audit): "the ai news" ->
    "Opened www.theverge.com in your browser" with no browser opening,
    across multiple attempts — the same ungrounded-claim shape as the
    music case, reproduced directly against _detect_open_url_fabrication."""
    failures = []
    fix1 = kogane._detect_open_url_fabrication(
        "Opened www.theverge.com in your browser.", [])
    if fix1 != kogane._OPEN_URL_NOT_OPENED_FALLBACK:
        failures.append(f"zero open_url calls — must fall back honestly: {fix1!r}")

    fail_result = "Could not open the browser: [WinError 2] file not found"
    fix2 = kogane._detect_open_url_fabrication(
        "Opened theverge.com in your browser.", [("open_url", fail_result)])
    if fix2 != fail_result:
        failures.append(f"a failed open_url call — must use its honest text: {fix2!r}")

    ok_result = f"{kogane._OK_PREFIX}Opened theverge.com in your browser."
    fix3 = kogane._detect_open_url_fabrication(
        "Opened theverge.com in your browser.", [("open_url", ok_result)])
    if fix3 is not None:
        failures.append(f"a confirmed open must not be touched: {fix3!r}")

    honest_reply = "I couldn't get the browser to open — try again?"
    fix4 = kogane._detect_open_url_fabrication(honest_reply, [])
    if fix4 is not None:
        failures.append(f"an honest reply must not be touched: {fix4!r}")
    return (not failures, "; ".join(failures))


def test_open_url_gcal_backstop(kogane):
    """If the model bypasses create_calendar_event and calls open_url
    with its own hand-built Google Calendar link, the tool's own result
    must still be the honest NOT-SAVED-YET wording — closing the routing
    loophole regardless of which tool path the model takes."""
    orig_open = kogane.webbrowser.open
    failures = []
    try:
        kogane.webbrowser.open = lambda url: True
        result = kogane.tool_open_url(
            "https://calendar.google.com/calendar/render?action=TEMPLATE&text=Birthday")
        if "NOT SAVED YET" not in result:
            failures.append(f"gcal event URL must get the honest wording: {result!r}")
        if not result.startswith(kogane._OK_PREFIX):
            failures.append(f"a successfully opened URL is still a confirmed open: {result!r}")

        result2 = kogane.tool_open_url("https://example.com")
        if "NOT SAVED YET" in result2:
            failures.append(f"a normal URL must not get calendar wording: {result2!r}")
    finally:
        kogane.webbrowser.open = orig_open
    return (not failures, "; ".join(failures))


def test_google_calendar_honesty(kogane):
    checks = [
        ("google-calendar-short-circuits-verbatim",
         test_calendar_google_short_circuits_verbatim(kogane)),
        ("fabrication-guard-replaces-reply", test_calendar_fabrication_guard_replaces_reply(kogane)),
        ("open-url-gcal-backstop", test_open_url_gcal_backstop(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 18: scrollbar polish (data-level, no QApplication needed) ──
def test_scrollbar_qss_spec(kogane):
    """Pure string check on the shared scrollbar stylesheet (chat +
    history page both use _SCROLLBAR_QSS) — the "default Windows widget"
    tell this task targets: 8px wide, no track, a P.surface_hover pill
    handle (radius = width/2 = 4px, min-height 32px) that lightens to
    P.text_muted on hover, and no arrow buttons (add-line/sub-line
    height 0). Intentionally no QApplication/widget instantiation — this
    suite stays GUI-free by design; the actual rendered result is
    verified visually (see the task's before/after screenshot)."""
    qss = kogane._SCROLLBAR_QSS
    failures = []
    checks = [
        ("width: 8px" in qss, "scrollbar must be 8px wide"),
        ("border-radius: 4px" in qss, "handle radius must be 4px (= width/2)"),
        ("min-height: 32px" in qss, "handle min-height must be 32px"),
        (f"background: {kogane.P.surface_hover}" in qss, "handle color must be P.surface_hover"),
        (f"background: {kogane.P.text_muted}" in qss and ":hover" in qss,
         "hover color must be P.text_muted"),
        ("height: 0px" in qss or "height: 0;" in qss, "arrow buttons must be zero-height"),
        ("background: transparent" in qss, "track must be transparent (no track slab)"),
    ]
    for ok, msg in checks:
        if not ok:
            failures.append(msg)
    return (not failures, "; ".join(failures))


# ── section 18b: empty-state polish (case + glyphs, data-level) ────────
def test_empty_state_polish(kogane):
    """Sentence case with proper nouns intact (D1), a (text, glyph_kind)
    pair per starter prompt, and a non-empty painted path for every
    glyph kind used — intentionally no QApplication/widget instantiation
    (see the scrollbar section above for why); the actual rendered
    result (alignment, DPI) is verified visually per the task."""
    failures = []
    expected = [
        ("What's on my screen?", "eye"),
        ("Play Asake on Spotify", "note"),
        ("Remind me in 20 minutes to stretch", "clock"),
    ]
    if kogane.EmptyState._PROMPTS != expected:
        failures.append(f"starter prompts must be sentence case with a glyph kind each: "
                         f"{kogane.EmptyState._PROMPTS!r}")
    for kind in ("eye", "note", "clock"):
        path = kogane._starter_glyph_path(kind, 8.0, 8.0)
        if path.elementCount() == 0:
            failures.append(f"glyph kind {kind!r} produced an empty path")
    unknown_path = kogane._starter_glyph_path("nonexistent", 8.0, 8.0)
    if unknown_path.elementCount() != 0:
        failures.append("an unrecognized glyph kind should build an empty path, not guess one")
    return (not failures, "; ".join(failures))


# ── section 18c: send-button color easing (data-level, no QApplication) ──
def test_send_button_color_lerp(kogane):
    """_lerp_color is the pure piece behind SendButton's grey<->gold ease
    — a QColor value type needs no QApplication, so this is testable at
    the data level even though the button widget itself isn't
    instantiated here (see the scrollbar section above for why this
    suite stays GUI-free)."""
    from kogane import QColor
    failures = []
    grey = QColor(kogane.P.surface)
    gold = QColor(kogane.P.accent)

    at0 = kogane._lerp_color(grey, gold, 0.0)
    if (at0.red(), at0.green(), at0.blue()) != (grey.red(), grey.green(), grey.blue()):
        failures.append(f"t=0.0 must equal the start color exactly, got {at0.name()}")

    at1 = kogane._lerp_color(grey, gold, 1.0)
    if (at1.red(), at1.green(), at1.blue()) != (gold.red(), gold.green(), gold.blue()):
        failures.append(f"t=1.0 must equal the end color exactly, got {at1.name()}")

    at_half = kogane._lerp_color(grey, gold, 0.5)
    lo = (min(grey.red(), gold.red()), min(grey.green(), gold.green()), min(grey.blue(), gold.blue()))
    hi = (max(grey.red(), gold.red()), max(grey.green(), gold.green()), max(grey.blue(), gold.blue()))
    mid = (at_half.red(), at_half.green(), at_half.blue())
    if not all(lo[i] <= mid[i] <= hi[i] for i in range(3)):
        failures.append(f"t=0.5 must land strictly between the two colors, got {at_half.name()}")

    return (not failures, "; ".join(failures))


# ── section 19: self-healing gates ─────────────────────────────────────
class _FakeToolUseFailedError(Exception):
    """Mimics a STREAMING round's real tool_use_failed error shape
    (groq.APIError) — confirmed against the live API directly, not
    assumed: the body is FLAT, no nested "error" key: {"code":
    "tool_use_failed", "failed_generation": ..., "message": ..., ...}.
    See _FakeToolUseFailedErrorNested for the non-streaming
    (groq.BadRequestError) shape, which DOES nest under "error" — the
    two genuinely differ and _extract_tool_use_failed must handle both."""
    def __init__(self, tool_name: str,
                 message: str = "Tool call validation failed: attempted to call "
                                 "tool which was not in request.tools"):
        super().__init__(message)
        self.body = {
            "message": message,
            "type": "invalid_request_error",
            "code": "tool_use_failed",
            "failed_generation": f'{{"name": "{tool_name}", "arguments": {{}}}}',
            "status_code": 400,
        }


class _FakeToolUseFailedErrorNested(Exception):
    """Mimics a NON-STREAMING round's real tool_use_failed error shape
    (groq.BadRequestError) — confirmed against the live API: the body
    nests everything under "error": {"error": {"code": "tool_use_failed",
    "failed_generation": ..., ...}}."""
    def __init__(self, tool_name: str,
                 message: str = "Tool call validation failed: attempted to call "
                                 "tool which was not in request.tools"):
        super().__init__(message)
        self.body = {
            "error": {
                "message": message,
                "type": "invalid_request_error",
                "code": "tool_use_failed",
                "failed_generation": f'{{"name": "{tool_name}", "arguments": {{}}}}',
            }
        }


class _FakeToolCallNonStream:
    def __init__(self, id, name, arguments):
        self.id = id
        self.function = _FakeToolCallFn(name, arguments)


def test_self_heal_tools_unit(kogane):
    """Direct unit test of _self_heal_tools: widens with the tool's
    whole gated group on a genuine miss, and returns None (no healing)
    when the tool is already attached or the exception isn't a
    tool_use_failed at all — those must fall through to the caller's
    existing behavior unchanged."""
    import io, contextlib
    failures = []
    core_tools = [kogane.TOOL_SPECS_BY_NAME[n] for n in kogane._CORE_TOOL_NAMES]

    # Both real error shapes must heal identically — a streaming round's
    # FLAT body (groq.APIError) and a non-streaming round's NESTED body
    # (groq.BadRequestError). Confirmed as genuinely different shapes
    # against the live API; only handling one was the actual root cause
    # of the self-heal missing on the first (streaming) failure.
    for exc_cls in (_FakeToolUseFailedError, _FakeToolUseFailedErrorNested):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            widened = kogane._self_heal_tools(exc_cls("play"), core_tools)
        if widened is None:
            failures.append(f"{exc_cls.__name__}: expected a widened tools list")
        else:
            names = {t["function"]["name"] for t in widened}
            expected_group = {"play", "media_control", "reconnect_spotify"}
            if not expected_group <= names:
                failures.append(f"{exc_cls.__name__}: widened set missing members: {names}")
            if not (set(kogane._CORE_TOOL_NAMES) <= names):
                failures.append(f"{exc_cls.__name__}: widening must not drop core tools")
        if "gate self-heal: +play," not in buf.getvalue():
            failures.append(f"{exc_cls.__name__}: missing self-heal log line: {buf.getvalue()!r}")

    # Already attached — nothing to heal.
    already_widened = kogane._self_heal_tools(
        _FakeToolUseFailedError("play"),
        [kogane.TOOL_SPECS_BY_NAME[n] for n in
         ("play", "media_control", "reconnect_spotify")])
    if already_widened is not None:
        failures.append("must not re-widen when the tool is already attached")

    # Unrelated exception — never mistaken for a self-healable miss.
    not_healed = kogane._self_heal_tools(RuntimeError("network blip"), core_tools)
    if not_healed is not None:
        failures.append("a non-tool_use_failed exception must not trigger healing")

    return (not failures, "; ".join(failures))


def test_self_heal_end_to_end(kogane):
    """Full repro of the reported bug's MECHANISM, isolated from the gate
    wording improvements (section 14/here): a message with NO music
    keywords at all (core-only tools attached) whose model attempt
    nonetheless reaches for play_music — Groq rejects the streaming
    round with 400 tool_use_failed. The self-heal must widen tools and
    retry ONCE (via the non-streaming path, same as the existing
    fallback convention) instead of blindly re-sending the identical
    failing request — landing the tool call on that very next attempt,
    not a second doomed round."""
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    kogane._run_tool = (lambda name, args, status_cb, reminder_cb, user_message="",
                         files_out=None, **_kw: "OK: Now playing 'Terminator' by Asake.")

    retry_message = _FakeMessage(content="", tool_calls=[
        _FakeToolCallNonStream("call_1", "play",
                                json.dumps({"query": "asake", "kind": "track"})),
    ])
    # Each queued item IS one API call's outcome directly — an Exception
    # instance raises, anything else is returned as-is (see
    # _FakeCompletions.create). No wrapping list per call.
    client = FakeGroqClient([_FakeToolUseFailedError("play"), retry_message])
    kogane.groq_client = client
    import io, contextlib
    buf = io.StringIO()
    try:
        message = "get me the thing we talked about before"
        gated = {s["function"]["name"] for s in kogane._select_tool_specs(message)}
        if "play" in gated:
            return False, f"test message unexpectedly matched the music gate: {gated}"
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq(message, message, _noop, _noop)
        out = buf.getvalue()
        ok = (reply == "Now playing 'Terminator' by Asake."
              and len(client.chat.completions.calls) == 2
              and "gate self-heal: +play," in out
              # the OLD "falling back to a single non-streaming call" log
              # must NOT appear — this is a self-heal retry, not the
              # generic network-failure fallback path.
              and "falling back to a single non-streaming call" not in out)
        return ok, "" if ok else (f"reply={reply!r} "
                                   f"api_calls={len(client.chat.completions.calls)} out={out!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_self_healing_gates(kogane):
    checks = [
        ("self-heal-tools-unit", test_self_heal_tools_unit(kogane)),
        ("self-heal-end-to-end", test_self_heal_end_to_end(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 19b: GPT-OSS TOOL-LOOP FIDELITY — reasoning passthrough +
# ── temperature discipline ─────────────────────────────────────────────
def test_reasoning_retained_across_tool_round(kogane):
    """gpt-oss/Harmony expects prior reasoning preserved across tool-
    calling rounds within a turn — round 1's reasoning deltas must be
    folded back into the assistant message reconstructed for round 2's
    request (content + reasoning + tool_calls), not dropped on the
    floor as an 'unrelated delta field'."""
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    kogane._run_tool = (lambda name, args, status_cb, reminder_cb, user_message="",
                         files_out=None, **_kw: "Notepad opened.")
    round1 = [
        reasoning_chunk("Let me "),
        reasoning_chunk("open notepad for the player."),
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="open_app",
                                           arguments='{"name": "notepad"}')),
        finish_chunk("tool_calls"),
    ]
    round2 = [text_chunk("Opened Notepad for you."), finish_chunk("stop")]
    fake_client = FakeGroqClient([round1, round2])
    kogane.groq_client = fake_client
    try:
        reply = kogane.ask_groq("open notepad", "open notepad", _noop, _noop)
        round2_msgs = fake_client.chat.completions.calls[1]["messages"]
        assistant_msgs = [m for m in round2_msgs
                           if m.get("role") == "assistant" and "tool_calls" in m]
        ok = (reply == "Opened Notepad for you."
              and len(assistant_msgs) == 1
              and assistant_msgs[0].get("reasoning") == "Let me open notepad for the player.")
        return ok, "" if ok else f"reply={reply!r} assistant_msgs={assistant_msgs}"
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_tool_call_temperature_and_reasoning_format(kogane):
    """Any request carrying tool schemas pins a low, fixed temperature
    (steadier tool-argument formatting) and reasoning_format='parsed'
    (never the default-able 'raw', which 400s on some gpt-oss requests)."""
    failures = []
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    kogane._run_tool = (lambda name, args, status_cb, reminder_cb, user_message="",
                         files_out=None, **_kw: "Notepad opened.")
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="open_app",
                                           arguments='{"name": "notepad"}')),
        finish_chunk("tool_calls"),
    ]
    round2 = [text_chunk("Opened Notepad for you."), finish_chunk("stop")]
    fake_client = FakeGroqClient([round1, round2])
    kogane.groq_client = fake_client
    try:
        kogane.ask_groq("open notepad", "open notepad", _noop, _noop)
        call0 = fake_client.chat.completions.calls[0]
        if call0.get("temperature") != kogane._TOOL_TEMPERATURE:
            failures.append(f"tool-carrying request should use "
                             f"temperature={kogane._TOOL_TEMPERATURE}, "
                             f"got {call0.get('temperature')!r}")
        if call0.get("reasoning_format") != "parsed":
            failures.append(f"tool-carrying request should pin "
                             f"reasoning_format='parsed', got {call0.get('reasoning_format')!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_no_tools_request_keeps_default_temperature(kogane):
    """A plain call with an empty tools list must NOT get the tool-call
    temperature/reasoning_format overrides — those are Groq's own
    defaults' territory, unrelated to this fix."""
    kwargs = kogane._tool_call_kwargs([])
    ok = kwargs == {}
    return ok, "" if ok else f"expected no overrides for an empty tools list, got {kwargs}"


def test_self_heal_retry_lower_temperature(kogane):
    """The self-heal retry is already recovering from one malformed-tool-
    call failure — it drops to _TOOL_TEMPERATURE_SELF_HEAL (lower still
    than the standard tool-call temperature), not just re-using 0.3."""
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    kogane._run_tool = (lambda name, args, status_cb, reminder_cb, user_message="",
                         files_out=None, **_kw: "OK: Now playing 'Terminator' by Asake.")
    retry_message = _FakeMessage(content="", tool_calls=[
        _FakeToolCallNonStream("call_1", "play",
                                json.dumps({"query": "asake", "kind": "track"})),
    ])
    client = FakeGroqClient([_FakeToolUseFailedError("play"), retry_message])
    kogane.groq_client = client
    try:
        message = "get me the thing we talked about before"
        kogane.ask_groq(message, message, _noop, _noop)
        retry_call = client.chat.completions.calls[1]
        ok = retry_call.get("temperature") == kogane._TOOL_TEMPERATURE_SELF_HEAL
        return ok, "" if ok else f"expected temperature={kogane._TOOL_TEMPERATURE_SELF_HEAL} " \
                                  f"on the self-heal retry, got {retry_call.get('temperature')!r}"
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_gpt_oss_tool_loop_fidelity(kogane):
    checks = [
        ("reasoning retained across a tool-calling round",
         test_reasoning_retained_across_tool_round(kogane)),
        ("tool-carrying request pins temperature + reasoning_format",
         test_tool_call_temperature_and_reasoning_format(kogane)),
        ("no-tools request keeps Groq's own default temperature",
         test_no_tools_request_keeps_default_temperature(kogane)),
        ("self-heal retry drops to the lower temperature",
         test_self_heal_retry_lower_temperature(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 19c: ATTEMPT-LEVEL LATENCY BREAKDOWN ────────────────────────
class _FakeCompletionsAttempt:
    """A .create() stand-in with a queue of outcomes — a return value
    returns normally, an Exception instance raises — used to drive
    _timed_completions_create directly without a real network call."""
    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self._outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_timed_completions_create_success(kogane):
    import io as _io, contextlib
    failures = []
    orig_client = kogane.groq_client
    kogane._reset_attempt_counter()
    fake = type("C", (), {})()
    fake.chat = type("Ch", (), {})()
    fake.chat.completions = _FakeCompletionsAttempt(["response-object"])
    kogane.groq_client = fake
    try:
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = kogane._timed_completions_create("openai/gpt-oss-120b", messages=[])
        if result != "response-object":
            failures.append(f"expected the raw create() return value passed through, got {result!r}")
        out = buf.getvalue()
        if not re.search(r"\[Kogane\] attempt 1: openai/gpt-oss-120b ok \d+ms \(sleep_before=0ms\)", out):
            failures.append(f"unexpected attempt log line: {out!r}")
    finally:
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


def test_timed_completions_create_outcome_classification(kogane):
    import io as _io, contextlib
    failures = []
    orig_client = kogane.groq_client

    def _fake_client_raising(exc):
        fake = type("C", (), {})()
        fake.chat = type("Ch", (), {})()
        fake.chat.completions = _FakeCompletionsAttempt([exc])
        return fake

    try:
        kogane._reset_attempt_counter()
        kogane.groq_client = _fake_client_raising(_FakeRateLimitError())
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                kogane._timed_completions_create("openai/gpt-oss-120b", messages=[])
            except Exception:
                pass
        if not re.search(r"attempt 1: openai/gpt-oss-120b 429", buf.getvalue()):
            failures.append(f"429 exception should classify as outcome=429: {buf.getvalue()!r}")

        kogane._reset_attempt_counter()
        kogane.groq_client = _fake_client_raising(ValueError("some unrelated network error"))
        buf2 = _io.StringIO()
        with contextlib.redirect_stdout(buf2):
            try:
                kogane._timed_completions_create("openai/gpt-oss-120b", messages=[])
            except Exception:
                pass
        if not re.search(r"attempt 1: openai/gpt-oss-120b error", buf2.getvalue()):
            failures.append(f"an unrelated exception should classify as outcome=error: {buf2.getvalue()!r}")
    finally:
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


def test_attempt_counter_per_turn(kogane):
    kogane._reset_attempt_counter()
    if kogane._attempt_counter["n"] != 0:
        return False, "counter should start at 0 after reset"
    orig_client = kogane.groq_client
    fake = type("C", (), {})()
    fake.chat = type("Ch", (), {})()
    fake.chat.completions = _FakeCompletionsAttempt(["r1", "r2"])
    kogane.groq_client = fake
    try:
        kogane._timed_completions_create("m", messages=[])
        kogane._timed_completions_create("m", messages=[])
        if kogane._attempt_counter["n"] != 2:
            return False, f"expected counter=2 after two attempts, got {kogane._attempt_counter['n']}"
    finally:
        kogane.groq_client = orig_client
    kogane._reset_attempt_counter()
    if kogane._attempt_counter["n"] != 0:
        return False, "counter should reset to 0 for the next turn"
    return True, ""


def test_no_hidden_sleeps_in_request_path(kogane):
    """AUDIT: every time.sleep/_time.sleep in kogane.py, checked against
    the known-legitimate set — 3 Spotify device-polling waits
    (_spotify_ensure_active_device, _spotify_player_call's 403-
    restriction retry), LaunchVerifier's own post-reply
    _LAUNCH_VERIFY_DELAY_S/_COLD_START_RETRY_DELAY_S checks (TWO sites:
    the initial wait and, since the COLD-START RETRY ticket, the one
    extra wait before the single relaunch re-verify — evidence: an
    identical open_url request needed a third try before a cold browser
    actually opened it, so a second bounded wait here is deliberate, not
    an accidental loop), (VISION TPM FIX, reused by grounding search —
    see _maybe_retry_vision_tpm's label param) ONE deliberate, bounded
    sleep in _maybe_retry_vision_tpm — evidence showed vision 429s were
    TPM (a few-second per-minute burst), not TPD, so waiting out a short
    TPM wait and retrying ONCE is the fix, not an accidental backoff
    loop; TPD and any longer TPM wait still skip straight to the honest
    rate-limit copy, no sleep at all — and (STEP 2 / GROUNDING RATE-
    LIMIT THROTTLE) ONE deliberate, bounded sleep in _groq_tpm_pace,
    which waits out the trailing-60s TPM window BEFORE a search call
    would blow GROQ_TPM_BUDGET, rather than firing blind and reacting
    only to the 429 the old code hit every time — and (FORTNITE PROCESS-
    VERIFICATION ticket) ONE deliberate, bounded sleep in
    LaunchVerifier._run_launcher_poll: an Epic/Steam deep-link hands off
    to a separate launcher process that can take far longer than the
    single-shot check above to spawn the real game, so this one polls
    every _LAUNCHER_POLL_INTERVAL_S up to a hard _LAUNCHER_POLL_WINDOW_S
    cap (60s) — bounded, logged every iteration, never an unbounded
    loop — and (COMPOUND HONESTY ticket, FIX B) ONE deliberate, bounded
    sleep in _spotify_verify_now_playing: a play PUT's own 2xx has been
    observed returning spuriously right before playback actually starts,
    so this polls GET /me/player up to _SPOTIFY_VERIFY_RETRIES times
    (3 x _SPOTIFY_VERIFY_DELAY_S, ~1.8s worst case) before the outcome is
    ever called CONFIRMED. The chat path itself (_stream_chat_round,
    _nonstream_chat_round, _retry_on_fallback_chat_model, _self_heal_
    tools, ask_groq's round loop) still has NO deliberate sleep — self-
    heal/truncation retries there fire immediately. A NEW match here
    beyond this named set is exactly the kind of accidental backoff loop
    the ticket asked to find and remove."""
    with open(kogane.__file__, encoding="utf-8") as f:
        lines = f.readlines()
    sleep_lines = [i + 1 for i, line in enumerate(lines)
                   if re.search(r"\b_time\.sleep\(|(?<!_)\btime\.sleep\(", line)]
    if len(sleep_lines) != 9:
        return False, (f"expected exactly 9 known time.sleep call sites "
                        f"(3 Spotify device-poll/settle + 2x LaunchVerifier "
                        f"initial/cold-start-retry + 1x LaunchVerifier launcher-poll "
                        f"+ 1x Spotify play verifier + vision/grounding-search TPM "
                        f"retry + grounding TPM pacer), found "
                        f"{len(sleep_lines)} at lines {sleep_lines} — audit each new one")
    return True, ""


def test_max_retries_disabled(kogane):
    """The groq SDK defaults to max_retries=2 — a single 'attempt' from
    our own code's perspective could silently be up to 3 real HTTP
    calls with the SDK's own backoff between them, invisible to
    _timed_completions_create's per-attempt accounting and defeating
    Kogane's own fail-fast-then-fallback design. main() must disable it."""
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    if "Groq(api_key=api_key, max_retries=0)" not in src:
        return False, "main()'s Groq(...) construction must pass max_retries=0"
    return True, ""


def test_attempt_level_latency_breakdown(kogane):
    checks = [
        ("per-attempt success log line", test_timed_completions_create_success(kogane)),
        ("outcome classification (429 vs generic error)",
         test_timed_completions_create_outcome_classification(kogane)),
        ("attempt counter resets per turn", test_attempt_counter_per_turn(kogane)),
        ("no hidden sleeps in the chat/vision request path",
         test_no_hidden_sleeps_in_request_path(kogane)),
        ("SDK internal retries disabled (max_retries=0)", test_max_retries_disabled(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 20: THREE FIXES — current-message priority, music web-
# search cap, markup sanitizer ──────────────────────────────────────────
def test_markup_sanitizer(kogane):
    """_rich_text (the display pipeline) is a data-level net for when the
    model uses markdown despite SYSTEM_PROMPT saying not to: **bold** and
    *italic* render as real emphasis (bubbles already support rich text),
    a 【citation】 bracket is stripped cleanly (no leftover double space),
    URLs survive untouched, and escaping still wins over a literal
    '<script>' — the sanitizer runs on already-escaped text, so it can
    never turn player-or-model-supplied '<'/'>' into real markup."""
    failures = []

    r1 = kogane._rich_text("This is **bold** and *italic* text.")
    if "<b>bold</b>" not in r1:
        failures.append(f"bold not converted: {r1!r}")
    if "<i>italic</i>" not in r1:
        failures.append(f"italic not converted: {r1!r}")

    r2 = kogane._rich_text("Citation 【genius.com】 here.")
    if "【" in r2 or "】" in r2 or "genius.com" in r2:
        failures.append(f"citation bracket not stripped: {r2!r}")
    if "  " in r2:
        failures.append(f"citation removal left a double space: {r2!r}")

    r3 = kogane._rich_text("Visit https://example.com/a?b=1&c=2 for more.")
    if "https://example.com/a?b=1&amp;c=2" not in r3.replace("​", ""):
        failures.append(f"URL was mangled: {r3!r}")

    r4 = kogane._rich_text("<script>alert(1)</script> and **bold**")
    if "<script>" in r4.replace("​", ""):
        failures.append(f"raw HTML must stay escaped, never become real markup: {r4!r}")
    if "<b>bold</b>" not in r4:
        failures.append(f"bold must still convert alongside escaped HTML: {r4!r}")

    r5 = kogane._rich_text("* item one\n* item two")
    if "<i>" in r5:
        failures.append(f"bullet-style single asterisks must not become italic: {r5!r}")

    return (not failures, "; ".join(failures))


def test_music_web_search_cap(kogane):
    """B3, now unpaused: a web_answers/search_web query for a song/track/
    artist is blocked ONLY when music schemas were actually gated into
    this request (play_music attached) — never when music tools aren't
    even available, and never for an ordinary non-music query."""
    orig_web, orig_search = kogane.tool_web_answers, kogane.tool_search_web
    called = []
    kogane.tool_web_answers = (
        lambda query, freshness="": called.append(("web_answers", query)) or "unreached")
    kogane.tool_search_web = lambda query: called.append(("search_web", query)) or "unreached"
    failures = []
    try:
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = kogane._run_tool("web_answers", {"query": "asake's most popular song"},
                                       _noop, _noop, music_gated=True)
        if result != kogane._MUSIC_WEB_SEARCH_BLOCKED_MSG:
            failures.append(f"expected the blocked message, got {result!r}")
        if called:
            failures.append(f"the real tool must never run when blocked: {called}")
        if "blocked music web-search:" not in buf.getvalue() or "most popular song" not in buf.getvalue():
            failures.append(f"missing blocked-search log line: {buf.getvalue()!r}")

        called.clear()
        kogane._run_tool("web_answers", {"query": "asake's most popular song"},
                          _noop, _noop, music_gated=False)
        if not called or called[0] != ("web_answers", "asake's most popular song"):
            failures.append("music_gated=False must let the real tool run unblocked")

        called.clear()
        kogane._run_tool("web_answers", {"query": "capital of France"},
                          _noop, _noop, music_gated=True)
        if not called:
            failures.append("a non-music query must never be blocked, even when music_gated")

        called.clear()
        result2 = kogane._run_tool("search_web", {"query": "top song this week"},
                                    _noop, _noop, music_gated=True)
        if result2 != kogane._MUSIC_WEB_SEARCH_BLOCKED_MSG or called:
            failures.append(f"search_web must get the same cap: result={result2!r} called={called}")

        # The status line must be honest about what happened — a blocked
        # attempt must never claim "searched the web", which never
        # actually ran (a direct fix regression check: this exact gap
        # showed up live when verifying the cap end-to-end).
        statuses = []
        kogane._run_tool("web_answers", {"query": "asake's most popular song"},
                          statuses.append, _noop, music_gated=True)
        if any(s.startswith("searched the web") for s in statuses):
            failures.append(f"blocked web_answers must not claim it searched: {statuses}")
        if not any(kogane._MUSIC_WEB_SEARCH_BLOCKED_MSG in s for s in statuses):
            failures.append(f"blocked status should surface the redirect: {statuses}")
    finally:
        kogane.tool_web_answers, kogane.tool_search_web = orig_web, orig_search
    return (not failures, "; ".join(failures))


def test_blocked_music_search_preserves_short_circuit(kogane):
    """A turn where the model tries web_answers for a song (blocked),
    self-corrects, and calls play_music must still short-circuit on the
    play_music success — otherwise the blocked attempt silently costs the
    anti-paraphrase guarantee and the model's own follow-up synthesis can
    garble the artist name (confirmed live: 'Asake' -> 'Asana') even
    though the tool's own honest string was correct."""
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="",
                       files_out=None, music_gated=False, **_kw):
        if name == "web_answers":
            return kogane._MUSIC_WEB_SEARCH_BLOCKED_MSG
        return "OK: Now playing 'Remember' by Asake."

    kogane._run_tool = fake_run_tool
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="web_answers",
                        arguments=json.dumps({"query": "asake's most popular song"}))),
        finish_chunk("tool_calls"),
    ]
    round2 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_2", name="play",
                        arguments=json.dumps({"query": "asake", "kind": "track"}))),
        finish_chunk("tool_calls"),
    ]
    client = FakeGroqClient([round1, round2])
    kogane.groq_client = client
    try:
        reply = kogane.ask_groq("asake's most popular song", "asake's most popular song",
                                 _noop, _noop)
        ok = (reply == "Now playing 'Remember' by Asake."
              and len(client.chat.completions.calls) == 2)
        return ok, "" if ok else (f"reply={reply!r} "
                                   f"api_calls={len(client.chat.completions.calls)}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_failed_turn_leaves_history_note(kogane):
    """CURRENT-MESSAGE PRIORITY, data-level half: when a turn errors out
    completely, conversation_history must end with a short assistant note
    closing it — never a dangling unanswered user message, which the next
    turn's model call would otherwise read as an open request to
    'helpfully' resume (the reported bug: a failed "asake's most popular
    song" search got silently retried instead of answering "search
    latest ai news"). Also confirms the note actually reaches the next
    turn's message list, not just conversation_history in isolation."""
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    failures = []
    try:
        client = FakeGroqClient([RuntimeError("simulated network failure"),
                                  RuntimeError("simulated network failure")])
        kogane.groq_client = client
        try:
            kogane.ask_groq("search latet ai news", "search latet ai news", _noop, _noop)
            failures.append("expected ask_groq to raise when the whole turn fails")
        except Exception:
            pass

        hist = kogane.conversation_history
        if len(hist) < 2:
            failures.append(f"expected at least 2 history entries after a failed turn: {hist}")
        else:
            if hist[-1] != {"role": "assistant", "content": "(that attempt failed)"}:
                failures.append(f"missing/incorrect failure note: {hist[-1]!r}")
            if hist[-2] != {"role": "user", "content": "search latet ai news"}:
                failures.append(f"failed user message wasn't left clean: {hist[-2]!r}")

        round2 = [text_chunk("The latest AI news is here."), finish_chunk("stop")]
        client2 = FakeGroqClient([round2])
        kogane.groq_client = client2
        reply = kogane.ask_groq("search latest ai news", "search latest ai news", _noop, _noop)
        sent_contents = [m.get("content") for m in client2.chat.completions.calls[0]["messages"]]
        if "(that attempt failed)" not in sent_contents:
            failures.append(f"failure note wasn't carried into the next turn's "
                             f"context: {sent_contents}")
        if reply != "The latest AI news is here.":
            failures.append(f"unexpected reply: {reply!r}")
    finally:
        kogane.groq_client = orig_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_three_fixes(kogane):
    checks = [
        ("markup-sanitizer", test_markup_sanitizer(kogane)),
        ("music-web-search-cap", test_music_web_search_cap(kogane)),
        ("failed-turn-leaves-history-note", test_failed_turn_leaves_history_note(kogane)),
        ("blocked-music-search-preserves-short-circuit",
         test_blocked_music_search_preserves_short_circuit(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 21: vision model swap + deprecation handling ──────────────
class _FakeModelNotFoundError(Exception):
    """Mimics a real Groq 404 model_not_found error's shape — confirmed
    against the live API directly: status_code=404, body nested under
    "error" with code == "model_not_found" and the missing model id
    embedded in the message as `model_id` (backtick-quoted)."""
    def __init__(self, model_id: str, message: str | None = None):
        message = message or (f"The model `{model_id}` does not exist or "
                               f"you do not have access to it.")
        super().__init__(message)
        self.status_code = 404
        self.body = {"error": {"message": message, "type": "invalid_request_error",
                                "code": "model_not_found"}}


def test_model_gone_message(kogane):
    """_user_facing_error must name the SPECIFIC retired model and which
    config constant to update — extracted from the error's own message,
    not guessed from call-site context. A non-model 404 and other error
    shapes must still fall through to their existing honest wording."""
    failures = []
    msg = kogane._user_facing_error(_FakeModelNotFoundError(kogane.VISION_MODEL))
    if msg != "My vision model was retired by Groq. Update VISION_MODEL in the config.":
        failures.append(f"unexpected vision-model-gone message: {msg!r}")

    msg2 = kogane._user_facing_error(_FakeModelNotFoundError(kogane.CHAT_MODEL))
    if msg2 != "My chat model was retired by Groq. Update CHAT_MODEL in the config.":
        failures.append(f"unexpected chat-model-gone message: {msg2!r}")

    msg3 = kogane._user_facing_error(_FakeModelNotFoundError("some/other-model"))
    if "some/other-model" not in msg3:
        failures.append(f"an unrecognized missing model should still be named: {msg3!r}")

    other_404 = Exception("no route")
    other_404.status_code = 404
    other_404.body = {"error": {"message": "no route", "code": "not_found"}}
    msg4 = kogane._user_facing_error(other_404)
    if msg4 != "Something went wrong. Try again.":
        failures.append(f"a non-model 404 must fall through cleanly: {msg4!r}")

    return (not failures, "; ".join(failures))


class _FakeModel:
    def __init__(self, id): self.id = id


class _FakeModelsList:
    def __init__(self, ids): self.data = [_FakeModel(i) for i in ids]


class _FakeModelsAPI:
    def __init__(self, ids): self._ids = ids
    def list(self): return _FakeModelsList(self._ids)


class _FakeGroqClientForModels:
    def __init__(self, ids): self.models = _FakeModelsAPI(ids)


class _BoomModelsAPI:
    def list(self): raise RuntimeError("network down")


class _BoomGroqClient:
    def __init__(self): self.models = _BoomModelsAPI()


def test_check_models_present(kogane):
    orig_client = kogane.groq_client
    failures = []
    try:
        kogane.groq_client = _FakeGroqClientForModels(
            [kogane.CHAT_MODEL, kogane.VISION_MODEL, "other/model"])
        if kogane._check_models_present() != []:
            failures.append("both present should return an empty list")

        kogane.groq_client = _FakeGroqClientForModels([kogane.CHAT_MODEL])
        missing = kogane._check_models_present()
        if missing != [kogane.VISION_MODEL]:
            failures.append(f"expected only VISION_MODEL missing, got {missing}")

        kogane.groq_client = _FakeGroqClientForModels([])
        missing2 = kogane._check_models_present()
        if set(missing2) != {kogane.CHAT_MODEL, kogane.VISION_MODEL}:
            failures.append(f"expected both missing, got {missing2}")
    finally:
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


def test_model_check_worker(kogane):
    """The startup probe must never block/crash on a network failure —
    _ModelCheckWorker.run() always emits (empty list on failure) and
    prints a loud MODEL MISSING line for each genuinely absent model."""
    import io, contextlib
    orig_client = kogane.groq_client
    failures = []
    try:
        kogane.groq_client = _FakeGroqClientForModels([kogane.CHAT_MODEL])
        worker = kogane._ModelCheckWorker()
        received = []
        worker.finished.connect(received.append)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            worker.run()
        if received != [[kogane.VISION_MODEL]]:
            failures.append(f"expected [[VISION_MODEL]], got {received}")
        if f"MODEL MISSING: {kogane.VISION_MODEL}" not in buf.getvalue():
            failures.append(f"missing loud MODEL MISSING log: {buf.getvalue()!r}")

        kogane.groq_client = _BoomGroqClient()
        received.clear()
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            worker.run()   # must not raise
        if received != [[]]:
            failures.append(f"a network failure must yield an empty list, not raise: {received}")
        if "startup model check skipped" not in buf2.getvalue():
            failures.append(f"missing skip log line: {buf2.getvalue()!r}")
    finally:
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


_IDENTIFY_CAPTURE_TRIGGER_POSITIVE = [
    "who is this", "Who is this?", "who is he", "who is she",
    "who's this", "who's he?", "who's she", "what is this", "what's this?",
    "identify this", "identify this.", "find the source", "find the source!",
]
_IDENTIFY_CAPTURE_TRIGGER_NEGATIVE = [
    "who is this artist",            # a real vision follow-up, not a bare trigger
    "what is this a picture of",      # longer phrasing, not the bare trigger
    "solve it",
    "what does this code do",
    "who is asake",                   # a normal grounding lookup, no capture context implied
]

def test_identify_capture_trigger_matcher(kogane):
    """REVERSE IMAGE SEARCH FOR "WHO IS THIS": the trigger matcher must
    fire on the exact bare phrases (whole-message match, like
    _MEDIA_FASTPATH) and never on a longer/different phrasing — those
    still get a normal vision follow-up or grounding lookup."""
    failures = []
    for text in _IDENTIFY_CAPTURE_TRIGGER_POSITIVE:
        if not kogane._match_identify_capture_fastpath(text):
            failures.append(f"{text!r}: expected to match, didn't")
    for text in _IDENTIFY_CAPTURE_TRIGGER_NEGATIVE:
        if kogane._match_identify_capture_fastpath(text):
            failures.append(f"{text!r}: expected NOT to match, did")
    return (not failures, "; ".join(failures))


def test_identify_capture_tool(kogane):
    """tool_identify_capture: ASSISTED tier (rule 7) — _OK_PREFIX only
    once the browser launch is confirmed (launch-verified, same as
    tool_open_url), honest failure wording if the clipboard copy itself
    (done by the caller, on the GUI thread) failed."""
    failures = []
    orig_open = kogane.webbrowser.open
    opened = []
    kogane.webbrowser.open = lambda url: (opened.append(url) or True)
    try:
        result = kogane.tool_identify_capture(True)
        if not result.startswith(kogane._OK_PREFIX):
            failures.append(f"expected _OK_PREFIX on a confirmed launch, got {result!r}")
        if "Google Lens" not in result or "Ctrl+V" not in result:
            failures.append(f"expected the honest Lens/Ctrl+V wording, got {result!r}")
        if opened != [kogane.GOOGLE_LENS_URL]:
            failures.append(f"expected Google Lens opened, got {opened}")

        result2 = kogane.tool_identify_capture(False)
        if result2.startswith(kogane._OK_PREFIX):
            failures.append(f"a failed clipboard copy must never claim success: {result2!r}")
        if "clipboard" not in result2.lower():
            failures.append(f"expected an honest clipboard-failure message, got {result2!r}")
    finally:
        kogane.webbrowser.open = orig_open
    return (not failures, "; ".join(failures))


_IDENTIFY_NAME_REPORT_POSITIVE = [
    ("it's KSI", "KSI"),
    ("It's KSI", "KSI"),
    ("that's KSI", "KSI"),
    ("its KSI", "KSI"),
    ("i think it's KSI", "KSI"),
    ("this is KSI", "KSI"),
    ("named KSI", "KSI"),
    ("KSI", "KSI"),
    ("Burna Boy", "Burna Boy"),
    # "the" is a filler stopword grounding always strips, and "youtuber"
    # isn't in the grounding module's own COMMON_WORDS — same tightness
    # _bare_np_entity_candidate already applies to a normal "Burna Boy"-
    # style bare mention, reused here unchanged, not a new relaxation.
    ("that's KSI the youtuber", "KSI youtuber"),
]
_IDENTIFY_NAME_REPORT_NEGATIVE = [
    "what's the weather",             # unrelated question, no reporting prefix
    "who is that guy",                # a question (copula "is"), not a report
    "not sure, maybe a streamer",      # not name-shaped at all — "sure"/"maybe"/
                                       # "streamer" are ordinary lowercase words
]

def test_identify_name_report_extraction(kogane):
    """CHAIN TO GROUNDING: only a genuine name-shaped reply ('it's KSI',
    'that's KSI', or a bare 'KSI') chains to grounding — reuses the SAME
    bare-noun-phrase validation grounding itself uses, so a real
    question or an unrelated message is never force-routed."""
    failures = []
    for text, expected in _IDENTIFY_NAME_REPORT_POSITIVE:
        got = kogane._extract_identify_name_report(text)
        if got != expected:
            failures.append(f"{text!r}: expected {expected!r}, got {got!r}")
    for text in _IDENTIFY_NAME_REPORT_NEGATIVE:
        got = kogane._extract_identify_name_report(text)
        if got is not None:
            failures.append(f"{text!r}: expected None, got {got!r}")
    return (not failures, "; ".join(failures))


def test_identify_capture_chains_to_grounding(kogane):
    """The reconstructed 'who is <name>' message (built from a name
    report like 'it's KSI') must reliably classify as a FACTUAL-ENTITY
    lookup via _classify_factual_entity — the exact mechanism
    _dispatch_identify_name_to_grounding depends on to hand off to
    _run_hard_grounding for a real, sourced answer instead of a vision
    guess."""
    failures = []
    for name_report, expected_entity in (("KSI", "KSI"), ("Burna Boy", "Burna Boy")):
        reconstructed = f"who is {name_report}"
        entity = kogane._classify_factual_entity(reconstructed)
        if entity != expected_entity:
            failures.append(f"{reconstructed!r}: expected entity {expected_entity!r}, "
                             f"got {entity!r}")
    return (not failures, "; ".join(failures))


_IDENTIFY_CAPTURE_PRECEDENCE_TABLE = [
    # (text, capture_held, expected: identify_capture actually fires)
    ("who is this", True, True),
    ("who is this", False, False),
    ("who is he", True, True),
    ("who is he", False, False),
    ("whos he", True, True),
    ("whos he", False, False),
    ("who is she", True, True),
    ("who is she", False, False),
    ("what is this", True, True),
    ("what is this", False, False),
    ("identify this", True, True),
    ("identify this", False, False),
    ("find the source", True, True),
    ("find the source", False, False),
    ("who is asake", True, False),    # not a trigger phrase regardless of capture
    ("who is asake", False, False),
]

def test_identify_capture_precedence_table(kogane):
    """IDENTIFY-CAPTURE OVERREACH ticket, item 1: the fastpath must fire
    ONLY when BOTH the phrase matches AND a capture is currently held —
    reproduces the reported bug ("whos he" with Davido playing, no
    capture, wrongly pre-empted grounding) as a logic table. The actual
    dispatch gate lives in a KoganeWindow method with heavy GUI-thread
    side effects (self._add_message, self._run_async, ...) that can't be
    instantiated headless, so — same convention as
    test_ok_strip_fastpath_source_guard — the AND condition itself is
    verified at the source level."""
    failures = []
    for text, capture_held, expected in _IDENTIFY_CAPTURE_PRECEDENCE_TABLE:
        phrase_matches = kogane._match_identify_capture_fastpath(text)
        actual = phrase_matches and capture_held
        if actual != expected:
            failures.append(f"{text!r} capture_held={capture_held}: "
                             f"expected fires={expected}, got {actual}")

    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    m = re.search(r"_match_identify_capture_fastpath\(text\).*?return", src, re.DOTALL)
    if m is None or "self._last_vision_b64 is not None" not in m.group(0):
        failures.append("the identify_capture dispatch gate must require "
                         "self._last_vision_b64 is not None")
    return (not failures, "; ".join(failures))


_CORRECTION_POSITIVE = [
    ("no davido", "davido"),
    ("not davido", "davido"),
    ("i meant davido", "davido"),
    ("wrong, davido", "davido"),
    ("wrong davido", "davido"),
    ("actually davido", "davido"),
    ("no it's davido", "davido"),
    ("no, Burna Boy", "Burna Boy"),
    ("actually tems", "tems"),
]
_CORRECTION_NEGATIVE = [
    "wrong",                              # bare complaint, no entity at all
    "not working",                        # complaint stopword remainder
    "no it broke",                        # complaint phrase remainder
    "no thanks",                          # rejection, not a correction
    "actually never mind",
    "what is the capital of france",      # not correction-shaped at all
    "no, that's not what I meant at all and also something else",   # too long
]

def test_correction_with_entity_matcher(kogane):
    """IDENTIFY-CAPTURE OVERREACH + CORRECTION MISROUTE ticket, item 2:
    a short 'no X'/'not X'/'i meant X'/'wrong, X'/'actually X' reply
    naming an entity must extract that entity; a bare complaint or an
    unrelated short reply must never misfire as a correction."""
    failures = []
    for text, expected in _CORRECTION_POSITIVE:
        got = kogane._match_correction_with_entity(text)
        if got != expected:
            failures.append(f"{text!r}: expected entity={expected!r}, got {got!r}")
    for text in _CORRECTION_NEGATIVE:
        got = kogane._match_correction_with_entity(text)
        if got is not None:
            failures.append(f"{text!r}: expected no match, got entity={got!r}")
    return (not failures, "; ".join(failures))


def test_correction_slot_set_by_grounding_and_play_music(kogane):
    """IDENTIFY-CAPTURE OVERREACH + CORRECTION MISROUTE ticket, item 2:
    the GENERALIZED _pending_clarify slot (do not add a parallel
    mechanism — the ticket's own item 3 confirmed there is no separate
    'section 9 correction rule') must be armed by BOTH tools a
    correction can target: a grounding lookup and a play request."""
    failures = []
    orig_pending = kogane._pending_clarify
    try:
        kogane._pending_clarify = None
        fake = _FakeSpotifyMusicAPI(
            track_results=[{"id": "t1", "name": "Assurance", "artists": [{"name": "Davido"}],
                            "album": {"id": "a1"}}])
        open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
        try:
            kogane.tool_play_music("davido", "track")
        finally:
            restore()
        pending = kogane._pending_clarify
        if not (pending and pending.get("kind") == "correction"
                and pending.get("tool") == "play_music" and pending.get("entity") == "davido"):
            failures.append(f"tool_play_music must arm a correction slot, got {pending}")

        kogane._pending_clarify = None
        orig_classify = kogane._classify_factual_entity
        kogane._classify_factual_entity = lambda t: "Asake" if "asake" in t.lower() else None
        orig_retrieve = kogane._retrieve_entity_sources
        kogane._retrieve_entity_sources = lambda entity: ("person", [])
        try:
            kogane._run_hard_grounding("who is asake")
        finally:
            kogane._classify_factual_entity = orig_classify
            kogane._retrieve_entity_sources = orig_retrieve
        pending2 = kogane._pending_clarify
        if not (pending2 and pending2.get("kind") == "correction"
                and pending2.get("tool") == "grounding" and pending2.get("entity") == "Asake"):
            failures.append(f"_run_hard_grounding must arm a correction slot, got {pending2}")
    finally:
        kogane._pending_clarify = orig_pending
    return (not failures, "; ".join(failures))


def test_correction_dispatch_source_guard(kogane):
    """The consumption side of the correction slot lives in _dispatch, a
    KoganeWindow method with heavy GUI-thread side effects — verified at
    the source level (same convention as the precedence table above):
    a matched correction must re-run grounding via
    _dispatch_identify_name_to_grounding or play_music via
    _dispatch_play_music_fastpath, keyed off pending['tool'], never a
    parallel mechanism."""
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    m = re.search(r'if pending\.get\("kind"\) == "correction":.*?\n(?=            else:)',
                   src, re.DOTALL)
    failures = []
    if m is None:
        failures.append("could not locate the correction branch in _dispatch")
    else:
        body = m.group(0)
        if "_match_correction_with_entity(text)" not in body:
            failures.append("correction branch must call _match_correction_with_entity")
        if "_dispatch_identify_name_to_grounding(text, entity)" not in body:
            failures.append("correction branch must re-run grounding via "
                             "_dispatch_identify_name_to_grounding")
        if '_dispatch_play_music_fastpath(f"play {entity}")' not in body:
            failures.append("correction branch must re-run play_music via "
                             "_dispatch_play_music_fastpath")
    return (not failures, "; ".join(failures))


def test_vague_music_reference_excludes_corrections(kogane):
    """FAST-PATH BYPASSES KIND FORCING's own vague-reference mechanism
    must not swallow a correction or a bare entity name (item 3): the
    recently-played fallback only fires on genuine vague phrasing
    (another/one more/something else/...), never on 'no davido' or a
    bare artist name — those are handled entirely by the correction slot
    before the model (or _parse_vague_music_reference) ever sees them."""
    failures = []
    for text in ("no davido", "not davido", "davido", "actually tems",
                 "wrong, burna boy"):
        is_vague, _ = kogane._parse_vague_music_reference(text)
        if is_vague:
            failures.append(f"{text!r}: a correction/bare entity name must "
                             f"never be treated as a vague reference")
    return (not failures, "; ".join(failures))


def test_grounding_classifier_ignores_correction_pending_state(kogane):
    """REGRESSION GUARD: _run_hard_grounding now arms a 'correction'
    _pending_clarify slot on every successful grounding lookup — the
    PRE-EXISTING pending-intent exclusion in _classify_factual_entity
    (built for a genuine unanswered clarify question) must not read that
    bookkeeping as 'still waiting for an answer' and block the NEXT
    ordinary grounding lookup (self-inflicted regression caught live:
    every grounding test after the first one started failing)."""
    failures = []
    orig_pending = kogane._pending_clarify
    try:
        kogane._pending_clarify = {"kind": "correction", "tool": "grounding",
                                    "entity": "Asake", "created_at": kogane.datetime.now()}
        entity = kogane._classify_factual_entity("who is KSI")
        if entity != "KSI":
            failures.append(f"a correction-kind pending slot must never block an "
                             f"ordinary new grounding lookup, got entity={entity!r}")

        kogane._pending_clarify = {"tool": "start_call", "param": "contact",
                                    "prompt": "Who?", "options": [], "other_args": {},
                                    "created_at": kogane.datetime.now()}
        entity2 = kogane._classify_factual_entity("who is KSI")
        if entity2 is not None:
            failures.append(f"a GENUINE pending clarify (no 'kind') must still "
                             f"block grounding as before, got entity={entity2!r}")
    finally:
        kogane._pending_clarify = orig_pending
    return (not failures, "; ".join(failures))


def test_reverse_image_search_identify_capture(kogane):
    checks = [
        ("trigger matcher (bare phrases only)",
         test_identify_capture_trigger_matcher(kogane)),
        ("tool_identify_capture (ASSISTED tier, honest clipboard-failure wording)",
         test_identify_capture_tool(kogane)),
        ("name-report extraction (reuses grounding's bare-noun-phrase check)",
         test_identify_name_report_extraction(kogane)),
        ("reconstructed 'who is <name>' reliably classifies for grounding hand-off",
         test_identify_capture_chains_to_grounding(kogane)),
        ("identify-capture precedence table (capture held AND phrase match)",
         test_identify_capture_precedence_table(kogane)),
        ("correction-with-entity matcher table",
         test_correction_with_entity_matcher(kogane)),
        ("correction slot armed by grounding and play_music (generalized "
         "_pending_clarify, not a parallel mechanism)",
         test_correction_slot_set_by_grounding_and_play_music(kogane)),
        ("correction dispatch source guard (re-runs the right tool)",
         test_correction_dispatch_source_guard(kogane)),
        ("vague-vs-correction: recently-played fallback never swallows a correction",
         test_vague_music_reference_excludes_corrections(kogane)),
        ("regression guard: correction-kind pending state never blocks grounding",
         test_grounding_classifier_ignores_correction_pending_state(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def test_vision_call_params(kogane):
    """_groq_vision's Groq stage (qwen, the VISION EMPTY-CONTENT CRASH
    fix's own last resort) must call with the flat reasoning_effort=
    'none' kwarg it actually honors (qwen3.6-27b leaks <think> into
    content otherwise — confirmed against the live API), and strip any
    leaked reasoning that slips through anyway (the same safety net the
    chat pipeline already has). The default OpenRouter/Gemini path's own
    reasoning-suppression shape (extra_body, not this flat kwarg — see
    the VISION EMPTY-CONTENT CRASH fix) is covered separately by
    test_vision_reasoning_suppression_shape."""
    orig_client = kogane.groq_client
    failures = []
    try:
        fake_message = _FakeMessage(
            content="<think>reasoning about the image...</think>A cat sits on a chair.")
        client = FakeGroqClient([fake_message])
        kogane.groq_client = client
        result = kogane._groq_vision("fakeb64", "describe this", client=client,
                                      model=kogane.VISION_MODEL_GROQ_FALLBACK, provider="groq")
        if result != "A cat sits on a chair.":
            failures.append(f"leaked <think> block wasn't stripped: {result!r}")
        call = client.chat.completions.calls[0]
        if call.get("model") != kogane.VISION_MODEL_GROQ_FALLBACK:
            failures.append(f"wrong model in vision call: {call.get('model')!r}")
        if call.get("reasoning_effort") != "none":
            failures.append(f"reasoning_effort must be 'none': {call.get('reasoning_effort')!r}")
    finally:
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


def test_vision_model_swap(kogane):
    checks = [
        ("model-gone-message", test_model_gone_message(kogane)),
        ("check-models-present", test_check_models_present(kogane)),
        ("model-check-worker", test_model_check_worker(kogane)),
        ("vision-call-params", test_vision_call_params(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 20b: VISION ACCURACY + CAPTURE QUALITY ─────────────────────
def test_vision_fresh_capture_hash_log(kogane):
    """FRESH-CAPTURE PROOF: a hash+size of the b64 actually sent, logged
    right at the send point — fresh=True for a no-history (brand new
    image) call, fresh=False for a vision-follow-up call reusing a
    prior turn's capture (expected reuse, not staleness)."""
    import io as _io, contextlib
    orig_client = kogane.groq_client
    failures = []
    try:
        kogane.groq_client = FakeGroqClient([_FakeMessage(content="A cat sits on a chair.")])
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            kogane._groq_vision("ZmFrZWI2NA==", "describe this")
        out = buf.getvalue()
        if "[Kogane] vision:" not in out or "fresh=True" not in out:
            failures.append(f"expected a fresh=True vision hash log line, got {out!r}")

        kogane.groq_client = FakeGroqClient([_FakeMessage(content="Still a cat.")])
        buf2 = _io.StringIO()
        with contextlib.redirect_stdout(buf2):
            kogane._groq_vision("ZmFrZWI2NA==", "solve it",
                                 history=[{"role": "user", "content": "x"}])
        out2 = buf2.getvalue()
        if "fresh=False" not in out2:
            failures.append(f"expected fresh=False when history is reused, got {out2!r}")
    finally:
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


def test_vision_fresh_snip_no_history_no_persona(kogane):
    """VISION HISTORY CONTAMINATION REGRESSION: a fresh snip (bare
    "screen capture", no accompanying question, history=None) was
    getting the FULL persona system prompt (shikigami framing, tool
    descriptions mentioning open_url/email/etc.) — the reported bug: a
    screenshot of "6 ÷ 2(1+2) =" was described as "a chat interface
    where a user is attempting to open an article... requested
    clarification", the model latching onto ITS OWN persona/tool
    framing instead of the actual image. A fresh call must carry ONLY
    the minimal vision-only system prompt + the image message — no
    persona, no facts, no runtime context, no conversation history at
    all. A follow-up question about a RETAINED capture must still get
    the full persona + facts/context + trimmed history, and the
    '[Kogane] vision: follow-up (N turns)' log line names the count."""
    import io as _io, contextlib
    failures = []
    orig_client = kogane.groq_client
    try:
        fake_fresh = FakeGroqClient([_FakeMessage(content="A math expression: 6 / 2(1+2) =")])
        kogane.groq_client = fake_fresh
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            kogane._groq_vision("ZmFrZWI2NA==", "describe this")
        out = buf.getvalue()
        if "[Kogane] vision: fresh (no history)" not in out:
            failures.append(f"expected the fresh-mode log line, got {out!r}")

        fresh_msgs = fake_fresh.chat.completions.calls[-1]["messages"]
        if len(fresh_msgs) != 2:
            failures.append(f"a fresh snip must carry ONLY system+image messages, "
                             f"got {len(fresh_msgs)} messages: {fresh_msgs}")
        else:
            system_text = fresh_msgs[0]["content"]
            if system_text != kogane._VISION_FRESH_SYSTEM_PROMPT:
                failures.append(f"fresh snip must use the minimal vision-only system "
                                 f"prompt, got {system_text!r}")
            if "shikigami" in system_text.lower() or "kogane" in system_text.lower():
                failures.append("fresh snip system prompt must not carry persona framing")

        fake_followup = FakeGroqClient([_FakeMessage(content="It equals 9.")])
        kogane.groq_client = fake_followup
        buf2 = _io.StringIO()
        with contextlib.redirect_stdout(buf2):
            kogane._groq_vision(
                "ZmFrZWI2NA==", "what does it equal",
                history=[{"role": "user", "content": "earlier turn"},
                         {"role": "assistant", "content": "earlier reply"}])
        out2 = buf2.getvalue()
        if "[Kogane] vision: follow-up (1 turns)" not in out2:
            failures.append(f"expected the follow-up-mode log line with turn count, "
                             f"got {out2!r}")
        followup_msgs = fake_followup.chat.completions.calls[-1]["messages"]
        if not followup_msgs or followup_msgs[0]["content"] != kogane._static_system_prompt():
            failures.append("a follow-up question must keep the full persona system prompt")
    finally:
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


def test_logical_rect_to_physical(kogane):
    """Coordinate-scaling unit test: Qt's LOGICAL snip-selection rect,
    scaled up by devicePixelRatio, must equal the PHYSICAL rect ImageGrab
    needs — the root cause of a scaled-display capture reading as a
    cropped/blurry image to the vision model."""
    failures = []
    cases = [
        ((100, 50, 300, 200), 1.0, (100, 50, 300, 200)),
        ((100, 50, 300, 200), 1.5, (150, 75, 450, 300)),
        ((0, 0, 500, 300), 2.0, (0, 0, 1000, 600)),
    ]
    for (x1, y1, x2, y2), dpr, expected in cases:
        got = kogane._logical_rect_to_physical(x1, y1, x2, y2, dpr)
        if got != expected:
            failures.append(f"rect={(x1, y1, x2, y2)} dpr={dpr}: "
                             f"expected {expected}, got {got}")
    return (not failures, "; ".join(failures))


def test_math_expression_sanitizer(kogane):
    """MATH PATH: deterministic, sanitized arithmetic — never trusts the
    vision model's own mental math. Covers the famous ambiguous case
    from the report, a plain sum, an injection attempt, and prose with
    no expression at all."""
    failures = []
    r = kogane._sanitize_math_expression(
        "The image shows a math expression: 6 ÷ 2(1+2) =\n\nWant me to solve it?")
    if r is None:
        failures.append("expected a sanitized expression for the classic ambiguous case")
    else:
        expr, ambiguous = r
        result = kogane._safe_eval_math(expr)
        if result != 9:
            failures.append(f"6 / 2 * (1+2) should evaluate to 9 left-to-right, "
                             f"got {result!r} (expr={expr!r})")
        if not ambiguous:
            failures.append("6 ÷ 2(1+2) should be flagged ambiguous")

    r2 = kogane._sanitize_math_expression("The equation reads: 12 + 8 =")
    if r2 is None:
        failures.append("expected a sanitized expression for a plain sum")
    else:
        expr2, ambiguous2 = r2
        if kogane._safe_eval_math(expr2) != 20 or ambiguous2:
            failures.append(f"12 + 8 should evaluate to 20, non-ambiguous: {r2}")

    injection = kogane._sanitize_math_expression("__import__('os').system('rm -rf /')")
    if injection is not None:
        failures.append(f"an injection attempt must never survive sanitization: {injection}")

    unreadable = kogane._sanitize_math_expression("The image is too blurry to read clearly.")
    if unreadable is not None:
        failures.append(f"prose with no expression must return None, got {unreadable}")
    return (not failures, "; ".join(failures))


def test_math_solve_fastpath_integration(kogane):
    failures = []
    transcript = "The image shows: 6 ÷ 2(1+2) =\n\nWant me to solve it?"
    match = kogane._match_math_solve_fastpath("solve it", transcript)
    if match is None:
        failures.append("'solve it' with a math transcript should match")
    else:
        reply = kogane._compute_math_reply(*match)
        if "9" not in reply or "ambiguous" not in reply.lower():
            failures.append(f"expected a computed answer noting the ambiguity, got {reply!r}")

    no_intent = kogane._match_math_solve_fastpath("what is this a screenshot of", transcript)
    if no_intent is not None:
        failures.append(f"non-solve phrasing should not match: {no_intent}")

    no_expr = kogane._match_math_solve_fastpath("solve it", "This is a screenshot of a cat.")
    if no_expr is not None:
        failures.append(f"no expression in the transcript should not match: {no_expr}")
    return (not failures, "; ".join(failures))


def test_vision_accuracy_and_capture_quality(kogane):
    checks = [
        ("fresh-capture hash log (fresh=True/False)", test_vision_fresh_capture_hash_log(kogane)),
        ("fresh snip: minimal prompt + no history vs. follow-up: full persona",
         test_vision_fresh_snip_no_history_no_persona(kogane)),
        ("logical->physical DPI rect scaling", test_logical_rect_to_physical(kogane)),
        ("math expression sanitizer (incl. injection rejection)",
         test_math_expression_sanitizer(kogane)),
        ("math-solve fast-path integration", test_math_solve_fastpath_integration(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 20b-2: VISION TPM FIX (history trim + short-wait retry) ────
def test_trim_vision_history(kogane):
    failures = []
    if kogane._trim_vision_history(None) != []:
        failures.append("None history should trim to an empty list")
    if kogane._trim_vision_history([]) != []:
        failures.append("empty history should stay empty")

    small = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    if kogane._trim_vision_history(small) != small:
        failures.append(f"a history already under the cap should pass through "
                         f"unchanged, got {kogane._trim_vision_history(small)!r}")

    long_history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"}
                     for i in range(20)]
    trimmed = kogane._trim_vision_history(long_history)
    cap = kogane._VISION_HISTORY_TURNS * 2
    if len(trimmed) != cap:
        failures.append(f"expected the cap ({cap}) messages, got {len(trimmed)}")
    if trimmed != long_history[-cap:]:
        failures.append("trim should keep the MOST RECENT messages, not the oldest")

    with_image = [
        {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,xyz"}},
            {"type": "text", "text": "what is this"},
        ]},
        {"role": "assistant", "content": "a cat"},
    ]
    stripped = kogane._trim_vision_history(with_image)
    if stripped[0]["content"] != "what is this":
        failures.append(f"a prior image_url part should be stripped, text kept: "
                         f"got {stripped[0]['content']!r}")
    if any("image_url" in str(m) for m in stripped):
        failures.append(f"no trace of image_url should survive the trim: {stripped!r}")

    import io as _io, contextlib
    buf = _io.StringIO()
    with contextlib.redirect_stdout(buf):
        kogane._trim_vision_history(long_history)
    out = buf.getvalue()
    if f"{cap}/{len(long_history)} messages carried" not in out:
        failures.append(f"expected a trimmed-count log line, got {out!r}")
    if "est tokens" not in out:
        failures.append(f"expected an estimated-token-count log line, got {out!r}")

    return (not failures, "; ".join(failures))


def test_maybe_retry_vision_tpm(kogane):
    failures = []
    orig_sleep = kogane._time.sleep
    sleeps = []
    kogane._time.sleep = lambda s: sleeps.append(s)
    try:
        # TPD never retries, regardless of wait — no sleep, no retry call.
        sleeps.clear()
        called = []
        result = kogane._maybe_retry_vision_tpm(
            3.0, "TPD", lambda: called.append(1) or "should not run")
        if result is not None or called or sleeps:
            failures.append(f"TPD must never retry: result={result!r} called={called} "
                             f"sleeps={sleeps}")

        # TPM but wait > _VISION_TPM_RETRY_MAX_WAIT_S -> no retry either.
        sleeps.clear()
        called.clear()
        result2 = kogane._maybe_retry_vision_tpm(
            15.0, "TPM", lambda: called.append(1) or "should not run")
        if result2 is not None or called or sleeps:
            failures.append(f"a long TPM wait must never retry: result={result2!r} "
                             f"called={called} sleeps={sleeps}")

        # TPM, short wait -> sleeps wait_s+0.3 and retries once, returning
        # the retry's own reply.
        sleeps.clear()
        called.clear()
        result3 = kogane._maybe_retry_vision_tpm(
            2.0, "TPM", lambda: called.append(1) or "second attempt succeeded")
        if result3 != "second attempt succeeded":
            failures.append(f"a short TPM wait should retry and return its reply, "
                             f"got {result3!r}")
        if called != [1]:
            failures.append(f"retry_fn should run exactly once, got {called}")
        if sleeps != [2.3]:
            failures.append(f"expected a single sleep of wait_s+0.3=2.3, got {sleeps}")

        # TPM, short wait, but the retry ALSO fails -> None, never raises.
        sleeps.clear()

        def _boom():
            raise RuntimeError("still rate limited")
        result4 = kogane._maybe_retry_vision_tpm(1.0, "TPM", _boom)
        if result4 is not None:
            failures.append(f"a failed retry should return None, not raise, got {result4!r}")
    finally:
        kogane._time.sleep = orig_sleep
    return (not failures, "; ".join(failures))


def test_vision_tpm_end_to_end(kogane):
    """VISION MODEL SWAP: a short TPM-style failure retries once at the
    SAME stage and succeeds (never advancing) — same VERIFY scenario as
    before (two snip follow-ups within a minute must still end in an
    honest, successful reply). A TPD-style failure ALSO retries once at
    the primary stage (the ticket's own "retry once per step on ANY
    4xx/5xx" policy makes no TPM/TPD distinction — unlike the OLD
    vision-has-no-fallback design, which gave up on TPD immediately),
    but then ADVANCES to VISION_MODEL_FALLBACK rather than surfacing an
    honest failure right away — vision now has real fallback models."""
    failures = []
    orig_client = kogane.groq_client
    orig_chat_client = kogane.chat_client
    orig_sleep = kogane._time.sleep
    kogane._time.sleep = lambda s: None   # never actually wait in a unit test
    try:
        kogane.chat_client = None   # openrouter stages fall back to groq_client too, in-test
        client = FakeGroqClient([
            _FakeRateLimitError(model=kogane.VISION_MODEL, wait="3s", limit_type="TPM"),
            _FakeMessage(content="It's a math worksheet."),
        ])
        kogane.groq_client = client
        reply = kogane.ask_groq_vision("fakeb64", "describe this")
        if reply != "It's a math worksheet.":
            failures.append(f"expected the retry's reply to win, got {reply!r}")
        if len(client.chat.completions.calls) != 2:
            failures.append(f"expected exactly 2 attempts (429 + retry), "
                             f"got {len(client.chat.completions.calls)}")
        if client.chat.completions.calls[0].get("model") != kogane.VISION_MODEL:
            failures.append("expected the primary VISION_MODEL on the first attempt")

        # A TPD-style failure retries once at the primary stage, THEN
        # advances to VISION_MODEL_FALLBACK, which succeeds.
        client2 = FakeGroqClient([
            _FakeRateLimitError(model=kogane.VISION_MODEL, wait="12m0s", limit_type="TPD"),
            _FakeRateLimitError(model=kogane.VISION_MODEL, wait="12m0s", limit_type="TPD"),
            _FakeMessage(content="Fallback model answered."),
        ])
        kogane.groq_client = client2
        reply2 = kogane.ask_groq_vision("fakeb64", "describe this")
        if reply2 != "Fallback model answered.":
            failures.append(f"expected the fallback stage's reply to win, got {reply2!r}")
        if len(client2.chat.completions.calls) != 3:
            failures.append(f"expected 3 attempts (2 primary + 1 fallback success), "
                             f"got {len(client2.chat.completions.calls)}")
        elif client2.chat.completions.calls[2].get("model") != kogane.VISION_MODEL_FALLBACK:
            failures.append(f"expected the 3rd attempt to use VISION_MODEL_FALLBACK, "
                             f"got {client2.chat.completions.calls[2].get('model')!r}")
    finally:
        kogane.groq_client = orig_client
        kogane.chat_client = orig_chat_client
        kogane._time.sleep = orig_sleep
    return (not failures, "; ".join(failures))


def test_vision_tpm_fix(kogane):
    checks = [
        ("history trim (cap, text-only, logging)", test_trim_vision_history(kogane)),
        ("short-TPM-wait retry helper", test_maybe_retry_vision_tpm(kogane)),
        ("end-to-end (TPM retries through, TPD stays honest)",
         test_vision_tpm_end_to_end(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── VISION MODEL SWAP (qwen -> gemini-3-flash-preview via OpenRouter) ──
def test_vision_provider_client_selection(kogane):
    """_effective_vision_client() mirrors _effective_chat_client(): with
    the default VISION_PROVIDER='openrouter', vision shares whatever
    client CHAT_PROVIDER resolves to (a DISTINCT object from groq_client
    when chat_client is actually built, proving vision doesn't just
    coincidentally fall back to groq_client) — VISION_PROVIDER='groq'
    always returns groq_client regardless of chat_client."""
    failures = []
    orig_provider = kogane.VISION_PROVIDER
    orig_chat_client = kogane.chat_client
    orig_groq_client = kogane.groq_client
    try:
        distinct_openrouter_client = FakeGroqClient([])
        distinct_groq_client = FakeGroqClient([])
        kogane.chat_client = distinct_openrouter_client
        kogane.groq_client = distinct_groq_client

        kogane.VISION_PROVIDER = "openrouter"
        if kogane._effective_vision_client() is not distinct_openrouter_client:
            failures.append("VISION_PROVIDER='openrouter' must use chat_client "
                             "(_effective_chat_client()), not groq_client")

        kogane.VISION_PROVIDER = "groq"
        if kogane._effective_vision_client() is not distinct_groq_client:
            failures.append("VISION_PROVIDER='groq' must always return groq_client, "
                             "even with a chat_client configured")
    finally:
        kogane.VISION_PROVIDER = orig_provider
        kogane.chat_client = orig_chat_client
        kogane.groq_client = orig_groq_client
    return (not failures, "; ".join(failures))


def test_vision_fallback_chain_order_and_dedup(kogane):
    """_vision_fallback_chain returns [VISION_MODEL_FALLBACK (same
    provider, production tier), VISION_MODEL_GROQ_FALLBACK (Groq, last
    resort)] in that order; a stage matching the primary model already
    tried is dropped (never retry the exact same model twice across
    stages)."""
    failures = []
    chain = kogane._vision_fallback_chain(kogane.VISION_MODEL)
    models = [m for _, _, m in chain]
    if models != [kogane.VISION_MODEL_FALLBACK, kogane.VISION_MODEL_GROQ_FALLBACK]:
        failures.append(f"expected [{kogane.VISION_MODEL_FALLBACK!r}, "
                         f"{kogane.VISION_MODEL_GROQ_FALLBACK!r}], got {models}")
    if chain[1][0] != "groq" or chain[1][1] is not kogane.groq_client:
        failures.append(f"expected the last-resort stage to be groq_client explicitly, "
                         f"got {chain[1][:2]}")

    deduped = kogane._vision_fallback_chain(kogane.VISION_MODEL_FALLBACK)
    if kogane.VISION_MODEL_FALLBACK in [m for _, _, m in deduped]:
        failures.append(f"a stage matching the already-tried primary model must be "
                         f"dropped, got {deduped}")
    return (not failures, "; ".join(failures))


def test_check_models_present_covers_vision(kogane):
    """_check_models_present checks VISION_MODEL against _effective_
    vision_client() (OpenRouter by default now, not always groq_client),
    and skips a redundant second models.list() call when vision and
    chat share the same client object."""
    failures = []
    orig_chat_model = kogane.CHAT_MODEL
    orig_vision_model = kogane.VISION_MODEL
    orig_chat_client = kogane.chat_client
    orig_groq_client = kogane.groq_client
    orig_provider = kogane.VISION_PROVIDER
    try:
        kogane.VISION_PROVIDER = "openrouter"
        shared = FakeGroqClient([])
        shared.models = type("M", (), {"list": staticmethod(
            lambda: type("R", (), {"data": [type("Mdl", (), {"id": "present-model"})()]})())})()
        kogane.chat_client = shared
        kogane.groq_client = FakeGroqClient([])   # must NOT be queried (same client reused)
        kogane.CHAT_MODEL = "present-model"
        kogane.VISION_MODEL = "present-model"
        missing = kogane._check_models_present()
        if missing:
            failures.append(f"expected both models present via the shared client, got {missing}")

        kogane.VISION_MODEL = "missing-vision-model"
        missing2 = kogane._check_models_present()
        if missing2 != ["missing-vision-model"]:
            failures.append(f"expected VISION_MODEL alone reported missing, got {missing2}")
    finally:
        kogane.CHAT_MODEL = orig_chat_model
        kogane.VISION_MODEL = orig_vision_model
        kogane.chat_client = orig_chat_client
        kogane.groq_client = orig_groq_client
        kogane.VISION_PROVIDER = orig_provider
    return (not failures, "; ".join(failures))


def test_vision_bogus_primary_falls_back_and_answers(kogane):
    """VERIFY scenario: set the primary to a bogus id -> the fallback
    chain advances to VISION_MODEL_FALLBACK (gemini-2.5-flash) and still
    answers, logging the switch — a model_not_found/400-shaped failure
    is exactly as fallback-worthy as a rate limit (_is_http_failure
    covers both)."""
    failures = []
    import io, contextlib
    orig_vision_model = kogane.VISION_MODEL
    orig_client = kogane.groq_client
    orig_chat_client = kogane.chat_client
    orig_sleep = kogane._time.sleep
    kogane._time.sleep = lambda s: None
    try:
        kogane.chat_client = None
        kogane.VISION_MODEL = "totally/bogus-vision-model-id"

        class _BogusModelError(Exception):
            def __init__(self):
                super().__init__(
                    "Error code: 400 - {'error': {'message': \"The model "
                    "`totally/bogus-vision-model-id` does not exist\", "
                    "'code': 'model_not_found'}}")
                self.status_code = 400

        kogane.groq_client = FakeGroqClient([
            _BogusModelError(), _BogusModelError(),
            _FakeMessage(content="6 ÷ 2(1 + 2) = 9"),
        ])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq_vision("fakeb64", "describe this")
        if "9" not in reply:
            failures.append(f"expected the fallback stage's real answer, got {reply!r}")
        if f"-> openrouter {kogane.VISION_MODEL_FALLBACK}" not in buf.getvalue():
            failures.append(f"expected a logged fallback switch to "
                             f"{kogane.VISION_MODEL_FALLBACK!r}, got {buf.getvalue()!r}")
    finally:
        kogane.VISION_MODEL = orig_vision_model
        kogane.groq_client = orig_client
        kogane.chat_client = orig_chat_client
        kogane._time.sleep = orig_sleep
    return (not failures, "; ".join(failures))


def test_vision_empty_content_none_guard(kogane):
    """VISION EMPTY-CONTENT CRASH: an HTTP-successful vision call whose
    message.content is None/empty/whitespace-only must be treated as a
    FAILED attempt (raising _VisionEmptyContentError) — never crash with
    the reported AttributeError 'NoneType' object has no attribute
    'strip'. Every case logs finish_reason and usage so the terminal
    shows whether a reasoning budget was exhausted."""
    failures = []
    import io, contextlib
    orig_client = kogane.groq_client
    orig_chat_client = kogane.chat_client
    try:
        kogane.chat_client = None
        for bad_content in (None, "", "   "):
            kogane.groq_client = FakeGroqClient([_FakeMessage(content=bad_content)])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                try:
                    kogane._groq_vision("fakeb64", "describe this")
                    failures.append(f"content={bad_content!r}: expected "
                                     f"_VisionEmptyContentError, none raised")
                except kogane._VisionEmptyContentError:
                    pass
                except Exception as exc:
                    failures.append(f"content={bad_content!r}: expected "
                                     f"_VisionEmptyContentError, got "
                                     f"{type(exc).__name__}: {exc}")
            log = buf.getvalue()
            if "empty content from" not in log:
                failures.append(f"content={bad_content!r}: expected 'empty content "
                                 f"from' logged, got {log!r}")
            if "finish_reason=" not in log or "usage=" not in log:
                failures.append(f"content={bad_content!r}: expected finish_reason "
                                 f"and usage logged, got {log!r}")
    finally:
        kogane.groq_client = orig_client
        kogane.chat_client = orig_chat_client
    return (not failures, "; ".join(failures))


def test_vision_empty_content_advances_fallback(kogane):
    """VERIFY scenario: force empty content from the primary stage (an
    HTTP-successful call with nothing usable) — the fallback chain must
    advance exactly like a 4xx/5xx and still answer from the next
    stage, logging both the non-success and the advance."""
    failures = []
    import io, contextlib
    orig_vision_model = kogane.VISION_MODEL
    orig_client = kogane.groq_client
    orig_chat_client = kogane.chat_client
    orig_sleep = kogane._time.sleep
    kogane._time.sleep = lambda s: None
    try:
        kogane.chat_client = None
        kogane.groq_client = FakeGroqClient([
            _FakeMessage(content=""), _FakeMessage(content=None),
            _FakeMessage(content="6 ÷ 2(1 + 2) = 9"),
        ])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq_vision("fakeb64", "describe this")
        if "9" not in reply:
            failures.append(f"expected the fallback stage's real answer, got {reply!r}")
        log = buf.getvalue()
        if f"-> openrouter {kogane.VISION_MODEL_FALLBACK}" not in log:
            failures.append(f"expected a logged fallback switch to "
                             f"{kogane.VISION_MODEL_FALLBACK!r}, got {log!r}")
        if log.count("NOT a success") < 2:
            failures.append(f"expected both empty attempts logged as non-success, "
                             f"got {log!r}")
    finally:
        kogane.VISION_MODEL = orig_vision_model
        kogane.groq_client = orig_client
        kogane.chat_client = orig_chat_client
        kogane._time.sleep = orig_sleep
    return (not failures, "; ".join(failures))


def test_vision_reasoning_suppression_shape(kogane):
    """ROOT CAUSE: OpenRouter silently ignores the flat Groq-native
    `reasoning_effort` kwarg instead of rejecting it (no 400, so
    _drop_rejected_param's retry-without-it safety net never fires) —
    it isn't OpenRouter's real reasoning knob. The openrouter/Gemini
    stage must send the documented nested `reasoning: {effort: 'none'}`
    shape via extra_body instead; the groq/qwen stage keeps the flat
    kwarg it actually honors. max_tokens raised from the old 400 (a
    chat-sized leftover) to 1200 for every stage."""
    failures = []
    orig_client = kogane.groq_client
    orig_chat_client = kogane.chat_client
    try:
        kogane.chat_client = None
        client = FakeGroqClient([_FakeMessage(content="ok")])
        kogane.groq_client = client
        kogane._groq_vision("fakeb64", "describe this", client=client,
                             model="google/gemini-3-flash-preview", provider="openrouter")
        sent = client.chat.completions.calls[0]
        if sent.get("max_tokens") != 1200:
            failures.append(f"expected max_tokens=1200, got {sent.get('max_tokens')}")
        if "reasoning_effort" in sent:
            failures.append("openrouter stage must not send the flat reasoning_effort kwarg")
        if sent.get("extra_body") != {"reasoning": {"effort": "none"}}:
            failures.append(f"expected extra_body reasoning.effort=none, "
                             f"got {sent.get('extra_body')}")

        client2 = FakeGroqClient([_FakeMessage(content="ok")])
        kogane._groq_vision("fakeb64", "describe this", client=client2,
                             model="qwen/qwen3.6-27b", provider="groq")
        sent2 = client2.chat.completions.calls[0]
        if sent2.get("reasoning_effort") != "none":
            failures.append(f"groq stage must send the flat reasoning_effort='none' "
                             f"kwarg, got {sent2.get('reasoning_effort')}")
        if "extra_body" in sent2:
            failures.append("groq stage must not send extra_body")
        if sent2.get("max_tokens") != 1200:
            failures.append(f"expected max_tokens=1200, got {sent2.get('max_tokens')}")
    finally:
        kogane.groq_client = orig_client
        kogane.chat_client = orig_chat_client
    return (not failures, "; ".join(failures))


def test_vision_openrouter_swap(kogane):
    checks = [
        ("provider/client selection (openrouter default, groq override)",
         test_vision_provider_client_selection(kogane)),
        ("fallback chain order + dedup", test_vision_fallback_chain_order_and_dedup(kogane)),
        ("startup model-check covers VISION_MODEL against the right client",
         test_check_models_present_covers_vision(kogane)),
        ("bogus primary id falls back to gemini-2.5-flash and still answers",
         test_vision_bogus_primary_falls_back_and_answers(kogane)),
        ("VISION EMPTY-CONTENT CRASH: None/empty content guard (no AttributeError)",
         test_vision_empty_content_none_guard(kogane)),
        ("VISION EMPTY-CONTENT CRASH: empty content advances the fallback chain",
         test_vision_empty_content_advances_fallback(kogane)),
        ("VISION EMPTY-CONTENT CRASH: reasoning-suppression shape per provider + max_tokens",
         test_vision_reasoning_suppression_shape(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 20c: SP5 — VISION SPEED (size cap + single-turn solve) ─────
def test_resize_decision(kogane):
    """Downscale ONLY past the 1536px long-edge cap, LANCZOS-quality,
    never upscale, never touch an already-small capture."""
    failures = []
    cases = [
        (800, 600, None),                    # well under the cap -> untouched
        (1536, 1200, None),                  # exactly at the cap -> untouched
        (3072, 2304, (1536, 1152)),          # 2x over, 4:3 -> halved cleanly
    ]
    for w, h, expected in cases:
        got = kogane._resize_decision(w, h)
        if got != expected:
            failures.append(f"{w}x{h}: expected {expected}, got {got}")
    # portrait over the cap
    got = kogane._resize_decision(1200, 3200)
    if got is None or max(got) != 1536:
        failures.append(f"portrait 1200x3200 should downscale to long edge 1536, got {got}")
    if got is not None and got[1] != 1536:
        failures.append(f"portrait long edge should be height: {got}")
    return (not failures, "; ".join(failures))


def test_single_turn_math_solve(kogane):
    """SP5: a snipped equation is answered in the SAME vision turn — the
    describe-only reply gets the computed answer appended, never a
    separate 'solve it' round-trip. A describe-only capture with nothing
    arithmetic in it passes through completely unchanged."""
    failures = []
    described = "The image shows a math expression: 6 ÷ 2(1+2) =\n\nWant me to solve it?"
    combined = kogane._maybe_append_math_solution(described)
    if combined == described:
        failures.append("expected the computed answer appended, reply was unchanged")
    if "9" not in combined or "ambiguous" not in combined.lower():
        failures.append(f"expected a computed answer noting the ambiguity: {combined!r}")
    if not combined.startswith(described):
        failures.append(f"original transcript must be preserved, not replaced: {combined!r}")

    no_math = "A cat is sitting on a keyboard."
    unchanged = kogane._maybe_append_math_solution(no_math)
    if unchanged != no_math:
        failures.append(f"a describe-only reply with no expression must pass through "
                         f"unchanged, got {unchanged!r}")
    return (not failures, "; ".join(failures))


def test_vision_speed(kogane):
    checks = [
        ("resize-decision (1536px long-edge cap)", test_resize_decision(kogane)),
        ("single-turn math solve on the snip's own transcript",
         test_single_turn_math_solve(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 21b: 429 rate-limit handling (parse + fallback + honest copy) ──
class _FakeRateLimitError(Exception):
    """Mimics a real Groq 429 — status_code=429 plus the exact wording
    Groq uses in the body (limit type + "try again in ..."), so
    _parse_rate_limit has real text to work against. Evidence quoted in
    CLAUDE.md: "Groq 429 rate_limit_exceeded, TPD 200000 exhausted for
    openai/gpt-oss-120b"."""
    def __init__(self, model="openai/gpt-oss-120b", wait="12m36.428s", limit_type="TPD"):
        message = (
            f"Error code: 429 - {{'error': {{'message': \"Rate limit reached for "
            f"model `{model}` in organization `org_abc` service tier `on_demand` "
            f"on tokens per day ({limit_type}): Limit 200000, Used 200000, "
            f"Requested 500. Please try again in {wait}. Visit "
            f"https://console.groq.com/docs/rate-limits for more information.\", "
            f"'type': 'tokens', 'code': 'rate_limit_exceeded'}}}}"
        )
        super().__init__(message)
        self.status_code = 429


def test_rate_limit_parsing(kogane):
    failures = []
    wait_s, limit_type = kogane._parse_rate_limit(
        _FakeRateLimitError(wait="12m36.428s", limit_type="TPD"))
    if limit_type != "TPD":
        failures.append(f"expected TPD, got {limit_type!r}")
    if wait_s is None or abs(wait_s - (12 * 60 + 36.428)) > 0.01:
        failures.append(f"expected ~756.428s, got {wait_s!r}")

    wait_s2, limit_type2 = kogane._parse_rate_limit(
        _FakeRateLimitError(wait="45s", limit_type="TPM"))
    if limit_type2 != "TPM" or wait_s2 is None or abs(wait_s2 - 45) > 0.01:
        failures.append(f"expected TPM/45s, got {(wait_s2, limit_type2)!r}")

    wait_s3, limit_type3 = kogane._parse_rate_limit(
        Exception("rate_limit_exceeded, no timing info given"))
    if wait_s3 is not None or limit_type3 is not None:
        failures.append(f"unparseable wait/type should both be None, got "
                         f"{(wait_s3, limit_type3)!r}")

    # STEP 2 bug fix: a bare sub-second wait ("232.499999ms", real Groq
    # wording seen right at a TPM window boundary) must parse as ~0.23s,
    # never get misread as "232.499999 MINUTES" (the old pattern matched
    # digits+"m" with no check for what followed, so "ms" silently
    # became minutes — a ~3.9-hour wait that then skipped the short-TPM
    # retry entirely).
    wait_s4, limit_type4 = kogane._parse_rate_limit(
        _FakeRateLimitError(wait="232.499999ms", limit_type="TPM"))
    if limit_type4 != "TPM" or wait_s4 is None or abs(wait_s4 - 0.232499999) > 0.001:
        failures.append(f"expected TPM/~0.23s from a bare-ms wait, got "
                         f"{(wait_s4, limit_type4)!r}")

    return (not failures, "; ".join(failures))


def test_rate_limit_fallback_success(kogane):
    """A 429 on CHAT_MODEL retries the SAME request once, automatically,
    on CHAT_MODEL_FALLBACK — with a status line, and the turn completes
    normally using the fallback's reply (never surfaces an error at
    all when the fallback succeeds)."""
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    fallback_round = [text_chunk("Answer from the backup model."), finish_chunk("stop")]
    client = FakeGroqClient([_FakeRateLimitError(), fallback_round])
    kogane.groq_client = client
    statuses = []
    try:
        reply = kogane.ask_groq("what's the weather", "what's the weather",
                                 statuses.append, _noop)
        calls = client.chat.completions.calls
        ok = (reply == "Answer from the backup model."
              and len(calls) == 2
              and calls[0].get("model") == kogane.CHAT_MODEL
              and calls[1].get("model") == kogane.CHAT_MODEL_FALLBACK
              and any("backup brain" in s for s in statuses))
        return ok, "" if ok else (f"reply={reply!r} models={[c.get('model') for c in calls]} "
                                   f"statuses={statuses}")
    finally:
        kogane.groq_client = orig_client
        kogane.conversation_history.clear()


def test_rate_limit_double_429_honest_message(kogane):
    """If the CHAT_MODEL_FALLBACK retry ALSO 429s, ask_groq must raise
    _RateLimitError carrying the parsed wait/limit type from the
    fallback's own 429 — never leave the generic "Something went wrong"
    bubble (the bug this feature fixes: the old _RateLimitError carried
    no message, so _user_facing_error's own _is_rate_limit(exc) check on
    it missed and fell through to the generic copy)."""
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    client = FakeGroqClient([
        _FakeRateLimitError(model=kogane.CHAT_MODEL, wait="12m0s", limit_type="TPD"),
        _FakeRateLimitError(model=kogane.CHAT_MODEL_FALLBACK, wait="2m0s", limit_type="TPM"),
    ])
    kogane.groq_client = client
    failures = []
    try:
        try:
            kogane.ask_groq("what's the weather", "what's the weather", _noop, _noop)
            failures.append("expected _RateLimitError to propagate")
        except kogane._RateLimitError as exc:
            if exc.wait_s is None or abs(exc.wait_s - 120) > 0.01:
                failures.append(f"expected ~120s wait_s (from the fallback's own 429), "
                                 f"got {exc.wait_s!r}")
            if exc.limit_type != "TPM":
                failures.append(f"expected TPM (from the fallback's own 429), "
                                 f"got {exc.limit_type!r}")
            if not exc.fallback_failed:
                failures.append("fallback_failed should be True once the fallback also 429s")
            msg = kogane._user_facing_error(exc)
            expected = ("I've used up today's thinking allowance with Groq. "
                        "It frees up in about 2 minutes.")
            if msg != expected:
                failures.append(f"unexpected honest copy: {msg!r} (expected {expected!r})")
        except Exception as exc:
            failures.append(f"wrong exception type raised: {type(exc).__name__}: {exc}")
    finally:
        kogane.groq_client = orig_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_vision_rate_limit_honest_message(kogane):
    """VISION MODEL SWAP: vision now has a real 3-stage fallback chain
    (gemini-3-flash-preview -> gemini-2.5-flash -> qwen on Groq, 2
    attempts each = 6 total) — a 429 that survives ALL of it must still
    produce the honest copy naming the wait, reported for whichever
    provider served the LAST attempted stage (Groq, the true last
    resort qwen stage)."""
    orig_client = kogane.groq_client
    orig_chat_client = kogane.chat_client
    failures = []
    try:
        kogane.chat_client = None
        kogane.groq_client = FakeGroqClient(
            [_FakeRateLimitError(model=kogane.VISION_MODEL, wait="5m0s", limit_type="TPD")
             for _ in range(6)])
        try:
            kogane.ask_groq_vision("fakeb64", "describe this")
            failures.append("expected _RateLimitError to propagate after exhausting "
                             "the whole fallback chain")
        except kogane._RateLimitError as exc:
            if not exc.fallback_failed:
                failures.append("exhausting the whole chain must report fallback_failed=True")
            msg = kogane._user_facing_error(exc)
            expected = ("I've used up today's thinking allowance with Groq. "
                        "It frees up in about 5 minutes.")
            if msg != expected:
                failures.append(f"unexpected vision honest copy: {msg!r} (expected {expected!r})")
    finally:
        kogane.groq_client = orig_client
        kogane.chat_client = orig_chat_client
    return (not failures, "; ".join(failures))


def test_rate_limit_handling(kogane):
    checks = [
        ("parsing", test_rate_limit_parsing(kogane)),
        ("chat-fallback-success", test_rate_limit_fallback_success(kogane)),
        ("chat-double-429-honest-message", test_rate_limit_double_429_honest_message(kogane)),
        ("vision-honest-message", test_vision_rate_limit_honest_message(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 21c: OpenRouter provider bridge ──────────────────────────────
def test_provider_config_and_fallback_chain(kogane):
    """PROVIDERS/CHAT_PROVIDER shape, _effective_chat_client()'s fallback
    to groq_client while chat_client is unset (the thing that keeps every
    OTHER test in this file — which only ever monkeypatches groq_client —
    working unchanged), and _chat_fallback_chain()'s cases: "groq"
    provider (single fallback, same as before this bridge existed),
    "openrouter" provider with no distinct chat_client configured (still
    single fallback — retrying the exact same client/model that just
    429'd would just 429 again), "openrouter" with a real distinct
    client for an ORDINARY (non-escalated) primary — the 3-stage
    openrouter CHAT_MODEL_ESCALATED -> groq CHAT_MODEL -> groq
    CHAT_MODEL_FALLBACK chain from the model switch — and the same but
    for an ESCALATED primary, where the openrouter-escalated stage must
    be dropped (it would just retry the identical model/client that
    already 429'd)."""
    failures = []
    orig_provider = kogane.CHAT_PROVIDER
    orig_chat_client = kogane.chat_client
    orig_groq_client = kogane.groq_client
    try:
        for key in ("groq", "openrouter"):
            cfg = kogane.PROVIDERS.get(key)
            if cfg is None:
                failures.append(f"PROVIDERS missing {key!r}")
                continue
            if "api_key_env" not in cfg:
                failures.append(f"PROVIDERS[{key!r}] missing api_key_env")
        if kogane.CHAT_PROVIDER not in kogane.PROVIDERS:
            failures.append(f"CHAT_PROVIDER {kogane.CHAT_PROVIDER!r} isn't a configured provider")

        sentinel_groq, sentinel_chat = object(), object()
        kogane.groq_client = sentinel_groq
        kogane.chat_client = None
        if kogane._effective_chat_client() is not sentinel_groq:
            failures.append("_effective_chat_client should fall back to groq_client when chat_client is unset")
        kogane.chat_client = sentinel_chat
        if kogane._effective_chat_client() is not sentinel_chat:
            failures.append("_effective_chat_client should prefer chat_client once it's configured")

        kogane.CHAT_PROVIDER = "groq"
        kogane.chat_client = None
        models = [m for _, _, m in kogane._chat_fallback_chain()]
        if models != [kogane.CHAT_MODEL_FALLBACK]:
            failures.append(f"groq provider: expected a single-stage fallback chain, got {models}")

        kogane.CHAT_PROVIDER = "openrouter"
        kogane.chat_client = None   # falls back to groq_client => not a distinct primary
        models2 = [m for _, _, m in kogane._chat_fallback_chain()]
        if models2 != [kogane.CHAT_MODEL_FALLBACK]:
            failures.append("openrouter with no distinct chat_client should still be "
                             f"single-stage, got {models2}")

        distinct_chat_client = object()   # a real, distinct primary client
        kogane.chat_client = distinct_chat_client
        chain3 = kogane._chat_fallback_chain()   # primary_model defaults to CHAT_MODEL
        expected3 = [kogane.CHAT_MODEL_ESCALATED, kogane.CHAT_MODEL, kogane.CHAT_MODEL_FALLBACK]
        if [m for _, _, m in chain3] != expected3:
            failures.append(f"openrouter with a distinct chat_client (ordinary primary) should "
                             f"be the 3-stage chain {expected3}, got {[m for _, _, m in chain3]}")
        if chain3[0][1] is not distinct_chat_client:
            failures.append("the first fallback stage (same-provider escalation) must use "
                             "chat_client, not groq_client")
        if any(c is not sentinel_groq for _, c, _ in chain3[1:]):
            failures.append("every stage AFTER the first must use groq_client")

        chain4 = kogane._chat_fallback_chain(primary_model=kogane.CHAT_MODEL_ESCALATED)
        expected4 = [kogane.CHAT_MODEL, kogane.CHAT_MODEL_FALLBACK]
        if [m for _, _, m in chain4] != expected4:
            failures.append(f"an ESCALATED primary must drop the openrouter-escalated stage "
                             f"(it would just retry the identical failed request), expected "
                             f"{expected4}, got {[m for _, _, m in chain4]}")
    finally:
        kogane.CHAT_PROVIDER = orig_provider
        kogane.chat_client = orig_chat_client
        kogane.groq_client = orig_groq_client
    return (not failures, "; ".join(failures))


def test_chat_provider_routing(kogane):
    """End-to-end through ask_groq: the primary attempt must actually hit
    chat_client (never groq_client) when one is configured, the telemetry
    line/dict must name the provider, and a chat_client 429 (for an
    ordinary, non-escalated turn) must walk the FULL 4-attempt chain —
    chat_client/CHAT_MODEL (primary) -> chat_client/CHAT_MODEL_ESCALATED
    (same-provider escalation) -> groq/CHAT_MODEL -> groq/
    CHAT_MODEL_FALLBACK — not stop after one hop."""
    import io, contextlib
    failures = []
    kogane.conversation_history.clear()
    orig_provider = kogane.CHAT_PROVIDER
    orig_chat_client = kogane.chat_client
    orig_groq_client = kogane.groq_client
    try:
        kogane.CHAT_PROVIDER = "openrouter"

        primary_client = FakeGroqClient(
            [[text_chunk("Hello from OpenRouter."), finish_chunk("stop")]])
        unused_groq = FakeGroqClient([])
        kogane.chat_client = primary_client
        kogane.groq_client = unused_groq
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            reply = kogane.ask_groq("hi", "hi", _noop, _noop)
        if reply != "Hello from OpenRouter.":
            failures.append(f"unexpected reply: {reply!r}")
        if len(primary_client.chat.completions.calls) != 1:
            failures.append("the primary attempt should hit chat_client exactly once")
        if len(unused_groq.chat.completions.calls) != 0:
            failures.append("groq_client must not be touched at all when the primary succeeds")
        if "request via openrouter" not in buf.getvalue():
            failures.append(f"telemetry line should name the provider: {buf.getvalue()!r}")
        if kogane._LAST_REQUEST_TELEMETRY.get("provider") != "openrouter":
            failures.append("_LAST_REQUEST_TELEMETRY should record provider=openrouter, got "
                             f"{kogane._LAST_REQUEST_TELEMETRY!r}")

        kogane.conversation_history.clear()
        failing_primary = FakeGroqClient([
            _FakeRateLimitError(model=kogane.CHAT_MODEL),             # primary 429s
            _FakeRateLimitError(model=kogane.CHAT_MODEL_ESCALATED),   # same-provider escalation ALSO 429s
        ])
        two_stage_groq = FakeGroqClient([
            _FakeRateLimitError(model=kogane.CHAT_MODEL),
            [text_chunk("Answer from groq's own backup model."), finish_chunk("stop")],
        ])
        kogane.chat_client = failing_primary
        kogane.groq_client = two_stage_groq
        statuses = []
        reply2 = kogane.ask_groq("hi again", "hi again", statuses.append, _noop)
        if reply2 != "Answer from groq's own backup model.":
            failures.append(f"unexpected chained-fallback reply: {reply2!r}")

        primary_calls = failing_primary.chat.completions.calls
        if len(primary_calls) != 2:
            failures.append(f"expected 2 openrouter-side attempts (CHAT_MODEL + "
                             f"CHAT_MODEL_ESCALATED), got {len(primary_calls)}")
        elif not (primary_calls[0].get("model") == kogane.CHAT_MODEL
                  and primary_calls[1].get("model") == kogane.CHAT_MODEL_ESCALATED):
            failures.append(f"unexpected openrouter-side model order: "
                             f"{[c.get('model') for c in primary_calls]}")

        calls = two_stage_groq.chat.completions.calls
        if len(calls) != 2:
            failures.append(f"expected 2 groq-side attempts (CHAT_MODEL retry + "
                             f"CHAT_MODEL_FALLBACK), got {len(calls)}")
        elif not (calls[0].get("model") == kogane.CHAT_MODEL
                  and calls[1].get("model") == kogane.CHAT_MODEL_FALLBACK):
            failures.append(f"unexpected groq-side model order: {[c.get('model') for c in calls]}")
        if not any("backup brain" in s for s in statuses):
            failures.append("expected the backup-brain status line during the chain")
    finally:
        kogane.CHAT_PROVIDER = orig_provider
        kogane.chat_client = orig_chat_client
        kogane.groq_client = orig_groq_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_provider_bridge(kogane):
    checks = [
        ("config + fallback-chain selection", test_provider_config_and_fallback_chain(kogane)),
        ("end-to-end routing + telemetry + chained 429 fallback",
         test_chat_provider_routing(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 21d: MODEL SELECTION (bake-off switch: 20b primary, ──────────
#    120b I3-escalated) ──────────────────────────────────────────────────
def test_is_escalated_turn_classifier(kogane):
    """VERIFY's own two anchor cases, plus a few more of each kind — a
    bare greeting/command never escalates regardless of how it's
    phrased; a genuinely comparative/analytical, multi-word question
    always does."""
    failures = []
    positive = [
        "why does OSPF elect a DR, compare with point-to-point",
        "can you explain the difference between TCP and UDP in depth",
        "walk me through how does garbage collection work in Python",
        "what are the trade-offs between REST and GraphQL for this API",
    ]
    negative = [
        "hey",
        "hi",
        "play some asake",
        "what's the capital of France",
        "open notepad",
        "remind me in 10 minutes to check the oven",
        "why",   # trigger word present but far too short to be a real question
    ]
    for text in positive:
        if not kogane._is_escalated_turn(text):
            failures.append(f"expected escalation for {text!r}")
    for text in negative:
        if kogane._is_escalated_turn(text):
            failures.append(f"did not expect escalation for {text!r}")
    return (not failures, "; ".join(failures))


def test_model_selection_end_to_end(kogane):
    """VERIFY scenario, run for real through ask_groq: 'hey' stays on
    CHAT_MODEL (fast/cheap default, standard reasoning_effort, no
    escalation log line); the OSPF comparison question escalates to
    CHAT_MODEL_ESCALATED with REASONING_EFFORT_ESCALATED, and the
    escalation trigger gets logged naming the model. Telemetry
    (_LAST_TURN_FACTS['model_used']) reflects whichever model actually
    served the turn in both cases."""
    import io, contextlib
    failures = []
    orig_client = kogane.groq_client
    kogane.conversation_history.clear()
    try:
        client = FakeGroqClient([[text_chunk("hi there!"), finish_chunk("stop")]])
        kogane.groq_client = client
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            kogane.ask_groq("hey", "hey", _noop, _noop)
        call = client.chat.completions.calls[0]
        if call.get("model") != kogane.CHAT_MODEL:
            failures.append(f"'hey' should use CHAT_MODEL, got {call.get('model')!r}")
        if call.get("reasoning_effort") != kogane.REASONING_EFFORT:
            failures.append(f"'hey' should use the default reasoning_effort, got "
                             f"{call.get('reasoning_effort')!r}")
        if kogane._LAST_TURN_FACTS.get("model_used") != kogane.CHAT_MODEL:
            failures.append(f"telemetry model_used should be CHAT_MODEL, got "
                             f"{kogane._LAST_TURN_FACTS.get('model_used')!r}")
        if "I3 escalation triggered" in buf.getvalue():
            failures.append("a plain 'hey' must never trigger escalation")

        kogane.conversation_history.clear()
        # SEARCH BEFORE DENYING: "compare" makes this message research-
        # shaped too, so a compound-mini prefetch call (non-streaming)
        # now runs BEFORE the actual escalated chat round — queue a fake
        # response for it first, and read the escalated round from
        # calls[1] instead of calls[0].
        client2 = FakeGroqClient([
            _FakeMessage(content="OSPF background from compound-mini."),
            [text_chunk("OSPF elects a DR to reduce adjacency count..."),
             finish_chunk("stop")]])
        kogane.groq_client = client2
        deep_q = "why does OSPF elect a DR, compare with point-to-point"
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            kogane.ask_groq(deep_q, deep_q, _noop, _noop)
        call2 = client2.chat.completions.calls[1]
        if call2.get("model") != kogane.CHAT_MODEL_ESCALATED:
            failures.append(f"the deep question should use CHAT_MODEL_ESCALATED, got "
                             f"{call2.get('model')!r}")
        if call2.get("reasoning_effort") != kogane.REASONING_EFFORT_ESCALATED:
            failures.append(f"the deep question should use REASONING_EFFORT_ESCALATED, "
                             f"got {call2.get('reasoning_effort')!r}")
        if kogane._LAST_TURN_FACTS.get("model_used") != kogane.CHAT_MODEL_ESCALATED:
            failures.append(f"telemetry model_used should be CHAT_MODEL_ESCALATED, got "
                             f"{kogane._LAST_TURN_FACTS.get('model_used')!r}")
        out2 = buf2.getvalue()
        if "I3 escalation triggered" not in out2:
            failures.append(f"expected the escalation trigger to be logged, got {out2!r}")
        if kogane.CHAT_MODEL_ESCALATED not in out2:
            failures.append("escalation log line should name the escalated model")
    finally:
        kogane.groq_client = orig_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_fallback_chain_escalated_reasoning_effort(kogane):
    """Whichever fallback stage happens to use CHAT_MODEL_ESCALATED must
    get REASONING_EFFORT_ESCALATED, the same rule the primary attempt
    follows — a request that lands on the bigger model should never
    silently stay at 'low' effort just because it arrived via the
    fallback chain rather than as a deliberate escalation."""
    failures = []
    orig_provider = kogane.CHAT_PROVIDER
    orig_chat_client = kogane.chat_client
    orig_groq_client = kogane.groq_client
    kogane.conversation_history.clear()
    try:
        kogane.CHAT_PROVIDER = "openrouter"
        client = FakeGroqClient([
            _FakeRateLimitError(model=kogane.CHAT_MODEL),
            [text_chunk("Answer from the bigger model."), finish_chunk("stop")],
        ])
        kogane.chat_client = client
        kogane.groq_client = FakeGroqClient([])   # should never be reached
        reply = kogane.ask_groq("hi", "hi", _noop, _noop)
        if reply != "Answer from the bigger model.":
            failures.append(f"unexpected reply: {reply!r}")
        calls = client.chat.completions.calls
        if len(calls) != 2:
            failures.append(f"expected 2 attempts (primary + same-provider "
                             f"escalation), got {len(calls)}")
        elif calls[1].get("model") != kogane.CHAT_MODEL_ESCALATED:
            failures.append(f"expected the 2nd attempt to use CHAT_MODEL_ESCALATED, "
                             f"got {calls[1].get('model')!r}")
        elif calls[1].get("reasoning_effort") != kogane.REASONING_EFFORT_ESCALATED:
            failures.append(f"the escalated-model fallback stage should use "
                             f"REASONING_EFFORT_ESCALATED, got "
                             f"{calls[1].get('reasoning_effort')!r}")
    finally:
        kogane.CHAT_PROVIDER = orig_provider
        kogane.chat_client = orig_chat_client
        kogane.groq_client = orig_groq_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_model_selection(kogane):
    checks = [
        ("escalation classifier (VERIFY cases + more)",
         test_is_escalated_turn_classifier(kogane)),
        ("end-to-end model/reasoning_effort/telemetry + trigger log",
         test_model_selection_end_to_end(kogane)),
        ("fallback chain's escalated stage keeps high reasoning_effort",
         test_fallback_chain_escalated_reasoning_effort(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 22: empty-bubble guard ─────────────────────────────────────
def test_empty_reply_render_guard(kogane):
    """_finalize_turn_reply must never let an empty/whitespace reply
    through — a rendered bubble with no text is otherwise unrecoverable
    once stored. Prefers the last tool's own honest text over the
    generic apology; cascades to the apology if that's ALSO empty; and
    always logs the pre-sanitizer raw text so the cause is traceable."""
    import io, contextlib
    failures = []

    def run(reply, turn_tool_calls=None, raw_for_log=None):
        kogane.conversation_history.clear()
        kogane.conversation_history.append({"role": "user", "content": "placeholder"})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = kogane._finalize_turn_reply(
                reply, "the real user message", [], [],
                turn_tool_calls=turn_tool_calls, path="test", raw_for_log=raw_for_log)
        kogane.conversation_history.clear()
        return result, buf.getvalue()

    # Empty, no tool ran this turn -> the honest apology, logged.
    result, out = run("   ", raw_for_log="<think>only reasoning, no answer</think>")
    if result != kogane._EMPTY_REPLY_FALLBACK:
        failures.append(f"expected the fallback apology, got {result!r}")
    if "EMPTY REPLY: path=test" not in out or "only reasoning" not in out:
        failures.append(f"missing/incomplete EMPTY REPLY log line: {out!r}")

    # Empty, but a tool DID run and its own text is non-empty -> use that.
    result2, out2 = run("", turn_tool_calls=[("create_document", "OK: Created llamas.docx.")])
    if result2 != "Created llamas.docx.":
        failures.append(f"expected the tool's own (unmarked) text, got {result2!r}")
    if "EMPTY REPLY" not in out2:
        failures.append(f"missing EMPTY REPLY log line for the tool-fallback case: {out2!r}")

    # Empty, and the "tool result" is ALSO empty -> cascades to the apology.
    result3, _ = run("", turn_tool_calls=[("web_answers", "   ")])
    if result3 != kogane._EMPTY_REPLY_FALLBACK:
        failures.append(f"an empty tool result must still cascade to the apology: {result3!r}")

    # A genuinely non-empty reply is untouched, no log line at all.
    result4, out4 = run("Here's your answer.")
    if result4 != "Here's your answer.":
        failures.append(f"a non-empty reply must pass through unchanged: {result4!r}")
    if "EMPTY REPLY" in out4:
        failures.append(f"must not log for a healthy non-empty reply: {out4!r}")

    return (not failures, "; ".join(failures))


class _FakeStreamBubble:
    def __init__(self):
        self.finalized_with = None
    def finalize_stream(self, text):
        self.finalized_with = text


def test_stream_death_single_bubble(kogane):
    """STREAM-DEATH CLEANUP: if the streaming round dies after the live
    bubble was already created (at least one chunk arrived) and the
    fallback produces the final reply, _on_reply must REUSE that same
    bubble (finalize_stream) — never add a second bubble via
    _add_message, and (combined with the render guard above) never
    leave it empty."""
    added_messages = []
    fake_bubble = _FakeStreamBubble()

    class _Harness:
        _stream_bubble = fake_bubble
        _stream_row = object()
        def _set_thinking(self, on): pass
        def _add_message(self, role, text, animate=True):
            added_messages.append((role, text))
        def _add_file_card(self, path): pass
        def _log_turn_telemetry(self): pass
        def _add_clarify_choice(self): pass

    h = _Harness()
    orig_db_path = kogane.DB_PATH
    orig_singleshot = kogane.QTimer.singleShot
    kogane.QTimer.singleShot = staticmethod(lambda *a, **k: None)
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_streamdeath_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    try:
        # The reply reaching _on_reply is already guaranteed non-empty —
        # _finalize_turn_reply's guard ran upstream inside ask_groq.
        kogane.KoganeWindow._on_reply(h, kogane._EMPTY_REPLY_FALLBACK)
        ok = (fake_bubble.finalized_with == kogane._EMPTY_REPLY_FALLBACK
              and added_messages == [])
        return ok, "" if ok else (f"finalized_with={fake_bubble.finalized_with!r} "
                                   f"added_messages={added_messages}")
    finally:
        kogane.DB_PATH = orig_db_path
        kogane.QTimer.singleShot = orig_singleshot
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_empty_bubble_guard(kogane):
    checks = [
        ("empty-reply-render-guard", test_empty_reply_render_guard(kogane)),
        ("stream-death-single-bubble", test_stream_death_single_bubble(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 23: documents II — PDF, docx parity, read_document ─────────
def test_markdown_parser(kogane):
    """Pure unit test of _parse_markdown_blocks — the shared content
    convention both the docx and pdf builders map to the same styles
    from. Consecutive list lines of the SAME kind must group into one
    block (never N separate one-item lists); blank lines only separate
    blocks, never becoming their own paragraph."""
    failures = []

    def check(content, expected, label):
        got = kogane._parse_markdown_blocks(content)
        if got != expected:
            failures.append(f"{label}: expected {expected!r} got {got!r}")

    check("# Title\n\nSome text.\n",
          [("h1", "Title"), ("para", "Some text.")], "h1 + para")

    check("## Sub\n- one\n- two\n- three\n",
          [("h2", "Sub"), ("bullet", ["one", "two", "three"])],
          "h2 + grouped bullets")

    check("1. first\n2. second\n",
          [("number", ["first", "second"])], "grouped numbered list")

    check("- bullet\n\n1. number\n",
          [("bullet", ["bullet"]), ("number", ["number"])],
          "a blank line still splits two DIFFERENT list kinds")

    check("- a\n1. b\n",
          [("bullet", ["a"]), ("number", ["b"])],
          "a kind change splits lists with no blank line needed")

    check("\n\nplain line\n\n\n", [("para", "plain line")],
          "blank lines never become their own paragraph")

    check("", [], "empty content -> no blocks")

    return (not failures, "; ".join(failures))


def test_document_creation_and_read_round_trip(kogane):
    """End-to-end: create a document in each format from the SAME
    markdown content, confirm honest success wording (file verifiably
    exists), then read it back and confirm the extracted text carries
    the title/heading/bullet/numbered content through."""
    orig_docs_dir = kogane.DOCS_DIR
    orig_startfile = kogane.os.startfile
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_docs_")
    kogane.DOCS_DIR = tmp_dir
    kogane.os.startfile = lambda path: None
    failures = []
    content = (
        "# Dangers Of Fast Food\n\n"
        "Fast food is convenient but has real health costs.\n\n"
        "## Health Risks\n\n"
        "- High in saturated fat\n"
        "- Linked to heart disease\n\n"
        "## Recommendations\n\n"
        "1. Limit fast food weekly\n"
        "2. Choose grilled options\n"
    )
    try:
        for fmt in ("docx", "pdf", "txt"):
            result = kogane.tool_create_document("Fast Food Dangers", content, fmt)
            expected_name = f"Fast Food Dangers.{fmt}"
            if f"Created {expected_name}" not in result or "[FILE:" not in result:
                failures.append(f"{fmt}: unexpected create result: {result!r}")
                continue
            path = os.path.join(tmp_dir, expected_name)
            if not os.path.exists(path):
                failures.append(f"{fmt}: file wasn't actually written: {path}")
                continue

            read_back = kogane.tool_read_document(expected_name)
            for expected_fragment in ("Dangers Of Fast Food", "Health Risks",
                                       "saturated fat", "Limit fast food weekly"):
                if expected_fragment not in read_back:
                    failures.append(f"{fmt}: read-back missing {expected_fragment!r}: "
                                     f"{read_back[:200]!r}")
    finally:
        kogane.DOCS_DIR = orig_docs_dir
        kogane.os.startfile = orig_startfile
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_create_document_honesty_gate(kogane):
    """Success wording only after os.path.exists confirms the file —
    a builder that raises, or one that silently no-ops without writing
    anything, must never be reported as created."""
    orig_docs_dir = kogane.DOCS_DIR
    orig_build_pdf = kogane._build_pdf_document
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_doc_honesty_")
    kogane.DOCS_DIR = tmp_dir
    failures = []
    try:
        # A builder that raises -> honest failure, no [FILE:] marker.
        def boom(path, content):
            raise RuntimeError("reportlab exploded")
        kogane._build_pdf_document = boom
        result = kogane.tool_create_document("test", "# hi", "pdf")
        if "Could not create the document" not in result or "[FILE:" in result:
            failures.append(f"a raising builder must fail honestly: {result!r}")

        # A builder that silently no-ops (never writes the file) ->
        # still an honest failure, not "Created ... and opened it."
        kogane._build_pdf_document = lambda path, content: None
        result2 = kogane.tool_create_document("test2", "# hi", "pdf")
        if "Created" in result2 or "no file was written" not in result2:
            failures.append(f"a no-op builder must not claim success: {result2!r}")
    finally:
        kogane.DOCS_DIR = orig_docs_dir
        kogane._build_pdf_document = orig_build_pdf
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_read_document_security(kogane):
    """Restricted to the documents folder (bare filenames resolve there)
    or an existing user-provided absolute path — a path-traversal
    attempt, a nonexistent absolute path, and an unsupported extension
    must all fail honestly, never silently read something they
    shouldn't or crash."""
    orig_docs_dir = kogane.DOCS_DIR
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_doc_security_")
    kogane.DOCS_DIR = tmp_dir
    failures = []
    try:
        if "doesn't exist" not in kogane.tool_read_document("nope.docx"):
            failures.append("a nonexistent bare filename should say so")

        traversal = kogane.tool_read_document(
            "../../../../windows/system32/drivers/etc/hosts")
        if "only files in the documents folder" not in traversal:
            failures.append(f"path traversal must be rejected: {traversal!r}")

        if "No file path given" not in kogane.tool_read_document(""):
            failures.append("an empty path should say so")

        with open(os.path.join(tmp_dir, "readme.md"), "w") as f:
            f.write("# hi")
        unsupported = kogane.tool_read_document("readme.md")
        if "unsupported file type" not in unsupported:
            failures.append(f"an unsupported extension must be named honestly: {unsupported!r}")

        # Truncation marker at ~3000 chars.
        with open(os.path.join(tmp_dir, "long.txt"), "w") as f:
            f.write("x" * 5000)
        long_result = kogane.tool_read_document("long.txt")
        if not long_result.endswith("(truncated)"):
            failures.append(f"long content must carry the truncation marker: "
                             f"{long_result[-40:]!r}")
    finally:
        kogane.DOCS_DIR = orig_docs_dir
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_documents_ii(kogane):
    checks = [
        ("markdown-parser", test_markdown_parser(kogane)),
        ("document-creation-and-read-round-trip",
         test_document_creation_and_read_round_trip(kogane)),
        ("create-document-honesty-gate", test_create_document_honesty_gate(kogane)),
        ("read-document-security", test_read_document_security(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── runner ────────────────────────────────────────────────────────────
# ── section 24: dynamic token cap (cap selection + truncation retry) ───
def test_select_max_tokens(kogane):
    """_select_max_tokens: BREVITY BY DEFAULT budget-by-turn-type — 250 for
    a plain simple/action/math turn, 2000 once `escalated=True` (I3 /
    explicit "explain in detail" — raised from the ticket's nominal 800
    after a live sweep showed 800 truncating 3/6 real escalated calls),
    and 1800 the moment ANY content-bearing tool (create_document,
    compose_email, send_email) is in the request's schemas UNLESS the
    turn is also escalated, in which case the larger of the two wins
    (never let either need under-cut the other)."""
    failures = []
    core_tools = [kogane.TOOL_SPECS_BY_NAME[n] for n in kogane._CORE_TOOL_NAMES]

    cap = kogane._select_max_tokens(core_tools)
    if cap != 250:
        failures.append(f"core-only tools (simple tier): expected 250, got {cap}")

    cap = kogane._select_max_tokens(core_tools, escalated=True)
    if cap != 2000:
        failures.append(f"core-only tools, escalated=True: expected 2000, got {cap}")

    for name in ("create_document", "compose_email", "send_email"):
        tools = core_tools + [kogane.TOOL_SPECS_BY_NAME[name]]
        cap = kogane._select_max_tokens(tools)
        if cap != 1800:
            failures.append(f"{name} present: expected 1800, got {cap}")

        cap = kogane._select_max_tokens(tools, escalated=True)
        if cap != 2000:
            failures.append(f"{name} present + escalated=True: expected 2000 "
                             f"(max of content/escalated caps), got {cap}")

    cap = kogane._select_max_tokens([])
    if cap != 250:
        failures.append(f"no tools at all: expected 250, got {cap}")

    cap = kogane._select_max_tokens([], escalated=True)
    if cap != 2000:
        failures.append(f"no tools at all, escalated=True: expected 2000, got {cap}")

    return (not failures, "; ".join(failures))


# ── section 26: BREVITY BY DEFAULT filler strip ─────────────────────────
def test_strip_reply_filler(kogane):
    """_strip_reply_filler: opener scaffolding, trailing closing offers,
    and a leading restatement of the player's own question all get
    removed; a reply with none of these shapes passes through byte-for-
    byte; a reply that would be emptied out by stripping keeps the
    original instead."""
    failures = []
    f = kogane._strip_reply_filler

    openers = [
        ("This image shows a math puzzle on a white background. 6 / 2(1+2) = 9.",
         "6 / 2(1+2) = 9."),
        ("This screenshot displays a Python traceback. The fix is to check for None.",
         "The fix is to check for None."),
        ("I can see that the code has a null pointer bug. Add a guard clause.",
         "Add a guard clause."),
        ("Here's the answer: 42.", "the answer: 42."),
        ("Here is 42.", "42."),
        ("Sure, it's 42.", "it's 42."),
        ("Certainly, the volume is now at 40%.", "the volume is now at 40%."),
    ]
    for raw, want_prefix in openers:
        got = f(raw)
        if not got.lower().startswith(want_prefix.lower()[:10]):
            failures.append(f"opener not stripped: {raw!r} -> {got!r}")

    closers = [
        "It's 42. Let me know if you need anything else.",
        "It's 42. What would you like assistance with?",
        "It's 42. What would you like to do next?",
        "It's 42. Feel free to ask.",
        "It's 42. I'm here to help.",
        "It's 42. Is there anything else I can help with?",
    ]
    for raw in closers:
        got = f(raw)
        if "let me know" in got.lower() or "anything else" in got.lower() \
           or "feel free" in got.lower() or "here to help" in got.lower() \
           or "would you like" in got.lower():
            failures.append(f"closer not stripped: {raw!r} -> {got!r}")
        if not got.strip():
            failures.append(f"closer strip emptied the reply: {raw!r}")

    # leading restatement of the player's own question, only stripped when
    # player_text is supplied and matches the first sentence
    restated = "What's 2+2? It's 4."
    got = f(restated, player_text="what's 2+2?")
    if "what's 2+2" in got.lower():
        failures.append(f"restated question not stripped: {restated!r} -> {got!r}")
    if "4" not in got:
        failures.append(f"restated-question strip lost the answer: {got!r}")

    # no filler shape present -> byte-for-byte passthrough
    plain = "It's 42."
    got = f(plain)
    if got != plain:
        failures.append(f"plain reply changed with no filler present: {plain!r} -> {got!r}")

    # stripping-would-empty-it-out -> keep the original
    only_closer = "Let me know if you need anything else."
    got = f(only_closer)
    if got != only_closer:
        failures.append(f"emptied-out strip should keep original: {only_closer!r} -> {got!r}")

    # empty / whitespace input -> passthrough, no crash
    if f("") != "":
        failures.append("empty string input should pass through unchanged")
    if f("   ") != "   ":
        failures.append("whitespace-only input should pass through unchanged")

    return (not failures, "; ".join(failures))


def test_is_truncated_tool_call(kogane):
    """_is_truncated_tool_call: True only for a tool_use_failed error whose
    failed_generation is present, unparseable AND doesn't end with '}' —
    the max_tokens-cutoff signature. A genuine gate-miss (valid JSON
    naming an unattached tool — the _self_heal_tools case) must read
    False here so the two retry paths never both fire for one error."""
    failures = []

    truncated_flat = _FakeToolUseFailedError("create_document")
    truncated_flat.body["failed_generation"] = (
        '{"name": "create_document", "arguments": {"filename": "x.pdf", '
        '"content": "# Title\\n\\nSome unterminated content that never...')
    if not kogane._is_truncated_tool_call(truncated_flat):
        failures.append("flat-body truncated call: expected True")

    truncated_nested = _FakeToolUseFailedErrorNested("create_document")
    truncated_nested.body["error"]["failed_generation"] = (
        '{"name": "create_document", "arguments": {"content": "cut off mid')
    if not kogane._is_truncated_tool_call(truncated_nested):
        failures.append("nested-body truncated call: expected True")

    # Valid JSON gate-miss — a real _self_heal_tools case, must NOT also
    # read as truncated (the two retry paths are mutually exclusive).
    gate_miss = _FakeToolUseFailedError("play")
    if kogane._is_truncated_tool_call(gate_miss):
        failures.append("valid-JSON gate-miss must not read as truncated")

    if kogane._is_truncated_tool_call(RuntimeError("network blip")):
        failures.append("a non-tool_use_failed exception must not read as truncated")

    return (not failures, "; ".join(failures))


def test_dynamic_token_cap(kogane):
    checks = [
        ("select-max-tokens", test_select_max_tokens(kogane)),
        ("is-truncated-tool-call", test_is_truncated_tool_call(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 25: compose_email hardening (address validation, long-body
# .eml draft, gmail-web fallback, no invented recipients) ──────────────
class _FakePyperclip:
    def __init__(self):
        self.copied = None
    def copy(self, text):
        self.copied = text
    def paste(self):
        return self.copied or ""


def test_compose_email_address_validation(kogane):
    """The exact reported bug: to='gergeobrown.ca' (no @) must be refused
    BEFORE any mailto/startfile/body work happens — never a silent
    no-op that claims a draft opened. PENDING-INTENT STATE: an invalid,
    unresolvable (not a saved contact) address now gets the deterministic
    NEED_PARAM clarify (_request_clarify) instead of the old plain
    _EMAIL_ADDRESS_ERROR string — the SAME single-slot mechanism P4
    already built for start_call/site_search/set_reminder, so the
    player's next answer is caught by _dispatch's own _pending_clarify
    check instead of falling through to grounding (the reported bug)."""
    failures = []
    orig_startfile = kogane.os.startfile
    orig_db_path = kogane.DB_PATH
    orig_clarify_budget = dict(kogane._clarify_asks_by_conv)
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_compose_email_")
    kogane.DB_PATH = kogane.os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    opened = []
    kogane.os.startfile = lambda target: opened.append(target)
    try:
        # Each probe below is an INDEPENDENT address, not a repeated ask
        # within one player conversation, so the clarify budget (DECLINED-
        # PARAM-IS-TERMINAL) is reset between them — a real conversation
        # would only ever see one bad address at a time.
        kogane._clarify_asks_by_conv = {}
        result = kogane.tool_compose_email("gergeobrown.ca", "Hi", "Dear Gergé, ...")
        if "[NEED_PARAM:compose_email:to]" not in result:
            failures.append(f"invalid address should get the honest need-param "
                             f"reply, got {result!r}")
        if opened:
            failures.append(f"must never call os.startfile for an invalid address, "
                             f"opened={opened}")
        kogane._pending_clarify = None   # each probe below is independent

        for bad in ("noatsign.com", "missing@domain", "@nodotafter.com", "spaces in@it.com"):
            kogane._clarify_asks_by_conv = {}
            r = kogane.tool_compose_email(bad, "Hi", "body")
            if "[NEED_PARAM:compose_email:to]" not in r:
                failures.append(f"{bad!r} should be rejected, got {r!r}")
            kogane._pending_clarify = None

        r_valid = kogane.tool_compose_email("real@example.com", "Hi", "hello")
        if "[NEED_PARAM" in r_valid:
            failures.append("a genuinely valid address must not be rejected")
    finally:
        kogane.os.startfile = orig_startfile
        kogane.DB_PATH = orig_db_path
        kogane._pending_clarify = None
        kogane._clarify_asks_by_conv = orig_clarify_budget
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_compose_email_contact_lookup_round_trip(kogane):
    """PENDING-INTENT STATE (Ticket F, own owed test): the full round
    trip for the reported bug — "open an email to leah" -> no saved
    contact named Leah -> _request_clarify asks for the address ->
    player answers with the address -> _dispatch's merge (to_answer +
    original_name) resolves it via _run_tool, drafts the email, AND
    offers to save the address ("Saved Leah's email for next time")
    since it wasn't already a saved contact. A SECOND "email leah"
    afterward must resolve straight from the now-saved contact with NO
    clarify and NO duplicate save-note."""
    failures = []
    orig_startfile = kogane.os.startfile
    orig_db_path = kogane.DB_PATH
    orig_clarify_budget = dict(kogane._clarify_asks_by_conv)
    kogane._clarify_asks_by_conv = {}
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_compose_email_rt_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    opened = []
    kogane.os.startfile = lambda target: opened.append(target)
    try:
        # 1) A bare name with no saved contact -> clarify, never a guess.
        first = kogane.tool_compose_email("leah", "Hi", "Following up")
        if "[NEED_PARAM:compose_email:to]" not in first:
            failures.append(f"unresolved name should clarify, got {first!r}")
        if opened:
            failures.append(f"a clarify must never open anything, opened={opened}")

        # 2) Player answers with the real address — same merge _dispatch's
        # P4 flow performs: {param}_answer wins, other_args carry the
        # ORIGINAL name through as original_name for the save-note.
        result = kogane._run_tool(
            "compose_email",
            {"to": "leah", "subject": "Hi", "body": "Following up", "provider": "default",
             "to_answer": "leah.bernick@georgebrown.ca"},
            _noop, _noop)
        if "[NEED_PARAM" in result:
            failures.append(f"a real address must resolve, not clarify again: {result!r}")
        if "Saved" not in result or "next time" not in result:
            failures.append(f"expected a save-note for a newly-resolved contact, got {result!r}")
        if not opened:
            failures.append("expected a draft to actually open after resolving the address")

        saved = kogane.db_find_contacts("leah")
        if not saved or saved[0].get("email") != "leah.bernick@georgebrown.ca":
            failures.append(f"expected the address saved against 'leah', got {saved!r}")

        # 3) Asking again resolves straight from the saved contact — no
        # clarify, and no repeated save-note (not a NEW resolution).
        opened.clear()
        second = kogane.tool_compose_email("leah", "Re: Hi", "Second message")
        if "[NEED_PARAM" in second:
            failures.append(f"a now-saved contact must resolve directly, got {second!r}")
        if "Saved" in second:
            failures.append(f"an already-saved contact must not re-trigger the save-note, "
                             f"got {second!r}")
        if not opened:
            failures.append("expected the second message to open a draft too")
    finally:
        kogane.os.startfile = orig_startfile
        kogane.DB_PATH = orig_db_path
        kogane._pending_clarify = None
        kogane._clarify_asks_by_conv = orig_clarify_budget
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_compose_email_no_invented_recipient(kogane):
    """A body whose greeting names someone absent from the player's own
    messages/facts (the model inventing 'Gergé Brown & Co.' out of a
    malformed address) gets neutralized to a plain greeting; a greeting
    naming someone the player actually mentioned survives untouched."""
    failures = []
    kogane.conversation_history.clear()
    kogane.conversation_history.append(
        {"role": "user", "content": "email David about the meeting"})
    orig_startfile = kogane.os.startfile
    kogane.os.startfile = lambda target: None
    try:
        invented = kogane._neutralize_invented_greeting(
            "Dear Gergé Brown & Co.,\n\nFollowing up on our chat.")
        if invented.startswith("Dear Gergé"):
            failures.append(f"invented name must be neutralized, got {invented[:40]!r}")
        if not invented.startswith("Hello,"):
            failures.append(f"expected neutral 'Hello,' opener, got {invented[:20]!r}")

        grounded = kogane._neutralize_invented_greeting(
            "Dear David,\n\nFollowing up on our chat.")
        if not grounded.startswith("Dear David"):
            failures.append(f"a name the player actually used must survive, "
                             f"got {grounded[:20]!r}")

        no_greeting = kogane._neutralize_invented_greeting("Following up on our chat.")
        if no_greeting != "Following up on our chat.":
            failures.append("a body with no greeting line must pass through unchanged")
    finally:
        kogane.os.startfile = orig_startfile
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_compose_email_long_body_eml(kogane):
    """A body long enough to push the mailto: URL past 1,500 chars must
    skip mailto entirely and write a real .eml draft (To/Subject headers
    + the full plain-text body) instead of letting a client silently
    truncate a long mailto link — the actual root cause of the reported
    'said opening, nothing opened' bug on a merely-long body."""
    failures = []
    orig_docs_dir = kogane.DOCS_DIR
    orig_startfile = kogane.os.startfile
    tmpdir = tempfile.mkdtemp()
    kogane.DOCS_DIR = tmpdir
    opened = []
    kogane.os.startfile = lambda target: opened.append(target)
    try:
        long_body = "This is a long email body. " * 100   # well over 1500 chars once quoted
        result, _ = kogane._pop_verify_tags(
            kogane.tool_compose_email("real@example.com", "Quarterly Update", long_body))
        if result != kogane._MAIL_DRAFT_OPENING_MSG:
            failures.append(f"expected the honest draft-opening message, got {result!r}")
        if len(opened) != 1 or not opened[0].endswith(".eml"):
            failures.append(f"expected a single .eml file opened, got {opened}")
        else:
            with open(opened[0], "rb") as f:
                raw = f.read().decode("utf-8", errors="replace")
            if "To: real@example.com" not in raw:
                failures.append(f".eml missing To header: {raw[:200]!r}")
            if "Subject: Quarterly Update" not in raw:
                failures.append(f".eml missing Subject header: {raw[:200]!r}")
            if "This is a long email body." not in raw:
                failures.append(".eml body content missing")

        short_body = "Short note."
        opened.clear()
        result2, _ = kogane._pop_verify_tags(
            kogane.tool_compose_email("real@example.com", "Hi", short_body))
        if len(opened) != 1 or opened[0].startswith("mailto:") is False:
            failures.append(f"a short body should still use mailto:, opened={opened}")
        if result2 != kogane._MAIL_DRAFT_OPENING_MSG:
            failures.append(f"short-body result should match the same honest "
                             f"wording, got {result2!r}")
    finally:
        kogane.DOCS_DIR = orig_docs_dir
        kogane.os.startfile = orig_startfile
        shutil.rmtree(tmpdir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_compose_email_gmail_fallback(kogane):
    """provider='gmail' opens Gmail's web compose via the browser; a body
    over the URL-safe threshold skips embedding it in the URL and instead
    puts it on the clipboard, per the existing clipboard machinery — the
    URL itself must never balloon past what Gmail's compose link tolerates."""
    failures = []
    orig_open = kogane.webbrowser.open
    orig_pyperclip = kogane.pyperclip
    fake_clip = _FakePyperclip()
    kogane.pyperclip = fake_clip
    opened_urls = []
    kogane.webbrowser.open = lambda url: opened_urls.append(url) or True
    try:
        short_body = "Quick note."
        result = kogane.tool_compose_email("real@example.com", "Hi", short_body,
                                            provider="gmail")
        if not opened_urls or "mail.google.com" not in opened_urls[-1]:
            failures.append(f"expected a Gmail compose URL, got {opened_urls}")
        if "body=" not in opened_urls[-1]:
            failures.append("a short body should be embedded directly in the URL")
        if "copied to clipboard" in result:
            failures.append(f"a short body should not trigger the clipboard note: {result!r}")

        opened_urls.clear()
        fake_clip.copied = None
        long_body = "word " * 500   # well over the 1800-char threshold
        result2 = kogane.tool_compose_email("real@example.com", "Hi", long_body,
                                             provider="gmail")
        if not opened_urls or "body=" in opened_urls[-1]:
            failures.append(f"an oversized body must NOT be embedded in the URL, "
                             f"got {opened_urls}")
        if fake_clip.copied != long_body.strip():
            failures.append("the oversized body should be copied to the clipboard")
        if "copied to clipboard" not in result2:
            failures.append(f"result should mention the clipboard fallback, got {result2!r}")
    finally:
        kogane.webbrowser.open = orig_open
        kogane.pyperclip = orig_pyperclip
    return (not failures, "; ".join(failures))


def test_compose_email_draft_only_no_recipient(kogane):
    """DRAFT-ONLY / NO-RECIPIENT-BLOCK ticket — the reported bug: "write
    an email to a hiring manager saying you will be available next
    wednesday aug 12" never produced a draft because the tool refused to
    run at all without an address, and a subsequent refusal to supply
    one ("just write it, ill send it myself") just re-triggered the same
    clarify question forever. An empty `to` must now always draft
    directly — subject/body shown in the result, nothing opened, nothing
    armed in _pending_clarify, no [NEED_PARAM] tag, ever. The OTHER
    branch — the player DID name someone specific and it just didn't
    resolve — still asks ONCE, same as before; DECLINED-PARAM-IS-TERMINAL
    covers what happens on a second failed attempt (see below)."""
    failures = []
    orig_startfile = kogane.os.startfile
    orig_db_path = kogane.DB_PATH
    orig_clarify_budget = dict(kogane._clarify_asks_by_conv)
    orig_active = kogane._active_conv_id
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_compose_email_draft_")
    kogane.DB_PATH = kogane.os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    kogane._active_conv_id = "compose-email-draft-only-test"
    kogane._clarify_asks_by_conv = {}
    opened = []
    kogane.os.startfile = lambda target: opened.append(target)
    try:
        result = kogane.tool_compose_email(
            "", "Availability", "I'll be available next Wednesday, Aug 12.")
        if "[NEED_PARAM" in result:
            failures.append(f"an empty recipient must never trigger a clarify ask, "
                             f"got {result!r}")
        if opened:
            failures.append(f"a draft-only call must never open anything, opened={opened}")
        if "Subject: Availability" not in result:
            failures.append(f"expected the subject in the draft text, got {result!r}")
        if "I'll be available next Wednesday, Aug 12." not in result:
            failures.append(f"expected the body in the draft text, got {result!r}")
        if kogane._pending_clarify is not None:
            failures.append("draft-only must never arm _pending_clarify")

        # A recipient the player DID name that's unresolvable still asks
        # ONCE — this first ask is deliberately unchanged by this ticket.
        kogane._pending_clarify = None
        asked = kogane.tool_compose_email("nobody-saved-by-this-name", "Hi", "body")
        if "[NEED_PARAM:compose_email:to]" not in asked:
            failures.append(f"an unresolvable NAMED recipient should still clarify "
                             f"on the first attempt, got {asked!r}")

        # DECLINED-PARAM-IS-TERMINAL: once the per-conversation clarify
        # budget is spent (same budget set_reminder/start_call already
        # respect) — whether the player explicitly declined ("just write
        # it, I'll send it myself") or just said something that still
        # doesn't resolve ("do it") is indistinguishable, and doesn't
        # need to be — a further unresolved attempt must never ask
        # again. It drafts instead, never a silent no-op.
        kogane._pending_clarify = None
        kogane._clarify_asks_by_conv = {"compose-email-draft-only-test": kogane._CLARIFY_BUDGET_MAX}
        declined = kogane.tool_compose_email("still-not-a-contact", "Hi", "body two")
        if "[NEED_PARAM" in declined:
            failures.append(f"a second unresolved attempt must not re-ask, "
                             f"got {declined!r}")
        if "Subject: Hi" not in declined or "body two" not in declined:
            failures.append(f"expected the draft text once the budget is spent, "
                             f"got {declined!r}")
        if opened:
            failures.append(f"a budget-exhausted fallback must never open anything, "
                             f"opened={opened}")

        # The compound clause-diff must recognize "write" as a compose_email
        # verb too, not just create_document — otherwise a genuine
        # compose_email call still gets falsely flagged unaddressed.
        expected = kogane._CLAUSE_VERB_TOOL_MAP.get("write", set())
        if "compose_email" not in expected:
            failures.append(f'"write" must map to compose_email too, got {expected!r}')
        unaddressed = kogane._unaddressed_compound_clauses(
            "hey, write an email to a hiring manager saying I'm available",
            [("compose_email", "Here's the draft: ...")])
        email_clause_flagged = any("write an email" in c for c in unaddressed)
        if email_clause_flagged:
            failures.append(f"a real compose_email call must not be flagged "
                             f"unaddressed for a 'write' clause, got {unaddressed!r}")
    finally:
        kogane.os.startfile = orig_startfile
        kogane.DB_PATH = orig_db_path
        kogane._pending_clarify = None
        kogane._clarify_asks_by_conv = orig_clarify_budget
        kogane._active_conv_id = orig_active
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_compose_email_hardening(kogane):
    checks = [
        ("address-validation", test_compose_email_address_validation(kogane)),
        ("no-invented-recipient", test_compose_email_no_invented_recipient(kogane)),
        ("long-body-eml", test_compose_email_long_body_eml(kogane)),
        ("gmail-fallback", test_compose_email_gmail_fallback(kogane)),
        ("contact-lookup round trip (clarify -> answer -> save-note -> "
         "re-resolve)", test_compose_email_contact_lookup_round_trip(kogane)),
        ("draft-only, no recipient required", test_compose_email_draft_only_no_recipient(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 26: PDF rendering fixes (unicode normalization, inline
# **bold**/*italic* markup for both pdf and docx) ───────────────────────
def test_doc_text_normalization(kogane):
    """_normalize_doc_text: the model's typographic characters map to
    safe ASCII BEFORE layout — U+2011/U+202F are the exact reported bug
    (rendered as a solid ■ block, no glyph in Helvetica); curly quotes
    and en/em dashes are covered too since they hit the same font gap."""
    failures = []
    cases = [
        ("Data‑center", "Data-center"),                # non-breaking hyphen
        ("high‑frame‑rate", "high-frame-rate"),   # multiple in one string
        ("10 PM", "10 PM"),                            # narrow no-break space
        ("a b", "a b"),                                # no-break space
        ("‘quoted’", "'quoted'"),                 # curly single quotes
        ("“quoted”", '"quoted"'),                 # curly double quotes
        ("2024–2026", "2024-2026"),                    # en dash
        ("wait—what", "wait-what"),                    # em dash
        ("plain ascii, nothing to change.", "plain ascii, nothing to change."),
    ]
    for raw, expected in cases:
        got = kogane._normalize_doc_text(raw)
        if got != expected:
            failures.append(f"{raw!r} -> {got!r}, expected {expected!r}")
    return (not failures, "; ".join(failures))


def test_pdf_inline_markup(kogane):
    """_pdf_markup_text: **bold**/*italic* become Platypus's native
    <b>/<i> tags, XML specials are escaped FIRST so a literal '&' can
    never be misread as a tag start, and unicode normalization runs in
    the same pass so a bold segment with a bad hyphen comes out clean."""
    failures = []

    r1 = kogane._pdf_markup_text("**GeForce**: Consumer GPUs")
    if r1 != "<b>GeForce</b>: Consumer GPUs":
        failures.append(f"basic bold: got {r1!r}")

    r2 = kogane._pdf_markup_text("*lightly emphasized*")
    if r2 != "<i>lightly emphasized</i>":
        failures.append(f"basic italic: got {r2!r}")

    r3 = kogane._pdf_markup_text("**Q&A**: frequently asked")
    if r3 != "<b>Q&amp;A</b>: frequently asked":
        failures.append(f"XML-special inside bold must be escaped first: got {r3!r}")

    r4 = kogane._pdf_markup_text("Terms <required> & conditions")
    if "<b>" in r4 or "<i>" in r4:
        failures.append(f"no markdown present — must not fabricate tags: {r4!r}")
    if "&lt;required&gt;" not in r4 or "&amp;" not in r4:
        failures.append(f"raw XML specials must be escaped: {r4!r}")

    r5 = kogane._pdf_markup_text("**Data‑center** GPUs")
    if r5 != "<b>Data-center</b> GPUs":
        failures.append(f"normalization must run before/with markup: got {r5!r}")

    return (not failures, "; ".join(failures))


def test_docx_inline_markup(kogane):
    """_add_runs_with_inline_markup: same **bold**/*italic* convention as
    the PDF path, but as separate python-docx runs with bold=True/
    italic=True instead of tags — real formatting, not printed asterisks."""
    failures = []
    document = kogane._docx.Document()

    p1 = document.add_paragraph()
    kogane._add_runs_with_inline_markup(p1, "**GeForce**: Consumer GPUs")
    texts = [(r.text, bool(r.bold), bool(r.italic)) for r in p1.runs]
    if texts != [("GeForce", True, False), (": Consumer GPUs", False, False)]:
        failures.append(f"basic bold split: got {texts}")

    p2 = document.add_paragraph()
    kogane._add_runs_with_inline_markup(p2, "plain, *emphasized*, and plain again")
    texts2 = [(r.text, bool(r.bold), bool(r.italic)) for r in p2.runs]
    if ("emphasized", False, True) not in texts2:
        failures.append(f"italic run missing/wrong: got {texts2}")
    if any("*" in t for t, _, _ in texts2):
        failures.append(f"literal asterisks must never survive into a run: {texts2}")

    p3 = document.add_paragraph()
    kogane._add_runs_with_inline_markup(p3, "Data‑center demand")
    joined = "".join(r.text for r in p3.runs)
    if joined != "Data-center demand":
        failures.append(f"docx path must normalize unicode too: got {joined!r}")

    return (not failures, "; ".join(failures))


def test_pdf_font_registration_fallback(kogane):
    """_register_pdf_fonts must never raise regardless of outcome, and
    must resolve to exactly one of the two font families it promises —
    a registration failure (simulated here) has to fall back to plain
    Helvetica silently rather than leaving PDF generation broken."""
    failures = []
    orig_cache = kogane._PDF_FONT_FAMILY
    orig_register = None
    try:
        import reportlab.pdfbase.pdfmetrics as _pdfmetrics
        orig_register = _pdfmetrics.registerFont
        kogane._PDF_FONT_FAMILY = None
        _pdfmetrics.registerFont = lambda *a, **kw: (_ for _ in ()).throw(
            RuntimeError("simulated font registration failure"))
        family = kogane._register_pdf_fonts()
        if family != "Helvetica":
            failures.append(f"a registration failure must fall back to Helvetica, "
                             f"got {family!r}")
    finally:
        if orig_register is not None:
            _pdfmetrics.registerFont = orig_register
        kogane._PDF_FONT_FAMILY = orig_cache
    return (not failures, "; ".join(failures))


def test_pdf_rendering_fixes(kogane):
    checks = [
        ("doc-text-normalization", test_doc_text_normalization(kogane)),
        ("pdf-inline-markup", test_pdf_inline_markup(kogane)),
        ("docx-inline-markup", test_docx_inline_markup(kogane)),
        ("pdf-font-registration-fallback", test_pdf_font_registration_fallback(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 27: assumption disclosure + undo toast (P2) ─────────────────
def test_assumption_tag_parsing(kogane):
    """_pop_assume_tag/_pop_undo_tag mirror _pop_file_tags exactly: strip
    the marker, hand back the payload, leave ordinary text untouched."""
    failures = []

    clean, assumption = kogane._pop_assume_tag(
        "Reminder set: 'call mom' in 13 hours. [ASSUME:reminder set for 9:00 AM tomorrow]")
    if assumption != "reminder set for 9:00 AM tomorrow":
        failures.append(f"assumption text wrong: {assumption!r}")
    if "[ASSUME:" in clean:
        failures.append(f"marker must be stripped: {clean!r}")

    clean2, undo = kogane._pop_undo_tag("Reminder set: 'call mom'. [UNDO:set_reminder:42]")
    if undo != ("set_reminder", "42"):
        failures.append(f"undo tuple wrong: {undo!r}")
    if "[UNDO:" in clean2:
        failures.append(f"marker must be stripped: {clean2!r}")

    clean3, no_assumption = kogane._pop_assume_tag("Plain text, no marker.")
    if no_assumption is not None or clean3 != "Plain text, no marker.":
        failures.append(f"text with no marker must pass through unchanged: {clean3!r}")

    return (not failures, "; ".join(failures))


def test_resolve_reminder_fire_time(kogane):
    """_resolve_reminder_fire_time: explicit minutes -> no assumption;
    day-only ('tomorrow', no clock time) -> a sensible default (9:00 AM)
    and an honest, DATA-computed assumption string — the exact reported
    need: 'remind me to call mom tomorrow' with no time given."""
    failures = []

    fire_at, minutes, assumption = kogane._resolve_reminder_fire_time(30, "")
    if assumption is not None:
        failures.append(f"explicit minutes must never produce an assumption: {assumption!r}")
    if minutes != 30:
        failures.append(f"explicit minutes must pass through unchanged: {minutes!r}")

    fire_at2, minutes2, assumption2 = kogane._resolve_reminder_fire_time(None, "tomorrow")
    if assumption2 is None or "9:00 AM tomorrow" not in assumption2:
        failures.append(f"day-only 'tomorrow' should assume 9:00 AM tomorrow, got {assumption2!r}")
    if fire_at2 is None or fire_at2.hour != 9 or fire_at2.minute != 0:
        failures.append(f"fire_at should land at 09:00, got {fire_at2}")
    if fire_at2.date() != (datetime.now() + timedelta(days=1)).date():
        failures.append(f"fire_at should be tomorrow's date, got {fire_at2}")

    fire_at3, minutes3, assumption3 = kogane._resolve_reminder_fire_time(None, "")
    if fire_at3 is not None or minutes3 is not None:
        failures.append("neither minutes nor a valid day must return (None, None, None)")

    return (not failures, "; ".join(failures))


def test_set_reminder_tool_assumption(kogane):
    """End-to-end through _run_tool: a day-only request gets an [ASSUME:]
    + [UNDO:] marked reminder; an explicit-minutes request gets only
    [UNDO:], never a fabricated assumption."""
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_assume_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    reminders_scheduled = []
    try:
        assumption_out, undo_out = [], []
        result = kogane._run_tool(
            "set_reminder", {"message": "call mom", "day": "tomorrow"},
            _noop, lambda ms, msg: reminders_scheduled.append((ms, msg)),
            assumption_out=assumption_out, undo_out=undo_out)
        if not assumption_out or "9:00 AM tomorrow" not in assumption_out[0]:
            failures.append(f"day-only call should disclose an assumption: {assumption_out}")
        if not undo_out or undo_out[0][0] != "set_reminder":
            failures.append(f"day-only call should register an undo ref: {undo_out}")
        if "[ASSUME:" in result or "[UNDO:" in result:
            failures.append(f"_run_tool must pop markers before returning: {result!r}")
        if not reminders_scheduled:
            failures.append("day-only call should still schedule via reminder_cb")

        assumption_out2, undo_out2 = [], []
        result2 = kogane._run_tool(
            "set_reminder", {"message": "stretch", "minutes": 15},
            _noop, lambda ms, msg: None,
            assumption_out=assumption_out2, undo_out=undo_out2)
        if assumption_out2:
            failures.append(f"explicit minutes must never disclose an assumption: {assumption_out2}")
        if not undo_out2 or undo_out2[0][0] != "set_reminder":
            failures.append(f"explicit-time reminder should still register an undo ref: {undo_out2}")

        orig_clarify_budget = dict(kogane._clarify_asks_by_conv)
        kogane._clarify_asks_by_conv = {}
        no_time = kogane._run_tool(
            "set_reminder", {"message": "water plants"},
            _noop, lambda ms, msg: None)
        kogane._clarify_asks_by_conv = orig_clarify_budget
        if "[NEED_PARAM:set_reminder:time]" not in no_time:
            failures.append(f"neither minutes nor day should trigger a P4 clarify ask, "
                             f"got {no_time!r}")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_undo_inverse_roundtrip(kogane):
    """undo_tool_action calls the REAL inverse for each undoable tool —
    a reminder/fact genuinely disappears from the DB, and a second call
    (already gone) is an honest False, never a repeated 'success'."""
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_undo_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    try:
        rid = kogane.db_add_reminder(datetime.now() + timedelta(hours=2), "call mom")
        if not any(r[0] == rid for r in kogane.db_pending_reminders()):
            failures.append("reminder wasn't actually inserted")
        ok = kogane.undo_tool_action("set_reminder", str(rid))
        if not ok:
            failures.append("undo_tool_action should report True for a genuine reminder")
        if any(r[0] == rid for r in kogane.db_pending_reminders()):
            failures.append("reminder still present after undo_tool_action")
        ok_again = kogane.undo_tool_action("set_reminder", str(rid))
        if ok_again:
            failures.append("undoing an already-gone reminder must report False, not True")

        fact_id = kogane.db_add_fact("likes coffee")
        if "likes coffee" not in kogane.db_list_facts():
            failures.append("fact wasn't actually inserted")
        ok_fact = kogane.undo_tool_action("remember_fact", str(fact_id))
        if not ok_fact:
            failures.append("undo_tool_action should report True for a genuine fact")
        if "likes coffee" in kogane.db_list_facts():
            failures.append("fact still present after undo_tool_action")

        if kogane.undo_tool_action("open_app", "whatever"):
            failures.append("a tool with no registered inverse must report False")

        if not kogane._tool_is_reversible("set_reminder"):
            failures.append("set_reminder must be registered reversible")
        if not kogane._tool_is_reversible("some_unregistered_tool"):
            failures.append("an unregistered tool must default to reversible")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_reminder_change_flow(kogane):
    """_parse_clock_time + _apply_reminder_time_change: the 'Change'
    backend — a typed time deletes the old (assumed-time) reminder and
    creates a new one at the explicit time, same message, no assumption."""
    failures = []
    cases = [
        ("7pm", 19, 0), ("7:30pm", 19, 30), ("7am", 7, 0),
        ("19:00", 19, 0), ("12am", 0, 0), ("12pm", 12, 0),
        ("not a time", None, None), ("", None, None), ("25:00", None, None),
    ]
    for text, exp_h, exp_m in cases:
        parsed = kogane._parse_clock_time(text)
        if exp_h is None:
            if parsed is not None:
                failures.append(f"{text!r} should not parse, got {parsed}")
        else:
            if parsed is None or parsed.hour != exp_h or parsed.minute != exp_m:
                failures.append(f"{text!r} -> expected {exp_h}:{exp_m}, got {parsed}")

    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_change_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    try:
        old_rid = kogane.db_add_reminder(
            datetime.now().replace(hour=9, minute=0) + timedelta(days=1), "call mom")
        ok, result, new_rid = kogane._apply_reminder_time_change(old_rid, "call mom", "7pm")
        if not ok or new_rid is None:
            failures.append(f"a valid time change should succeed: ok={ok} result={result!r}")
        if any(r[0] == old_rid for r in kogane.db_pending_reminders()):
            failures.append("the old assumed-time reminder must be gone after Change")
        new_row = kogane.db_get_reminder(new_rid) if new_rid else None
        if new_row is None or new_row[0].hour != 19 or new_row[1] != "call mom":
            failures.append(f"new reminder should be at 19:00 with the same message: {new_row}")

        ok2, result2, new_rid2 = kogane._apply_reminder_time_change(
            new_rid, "call mom", "not a time")
        if ok2 or new_rid2 is not None:
            failures.append("an unparseable time must fail, not silently apply something")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_assumption_undo_toast(kogane):
    checks = [
        ("assumption-tag-parsing", test_assumption_tag_parsing(kogane)),
        ("resolve-reminder-fire-time", test_resolve_reminder_fire_time(kogane)),
        ("set-reminder-tool-assumption", test_set_reminder_tool_assumption(kogane)),
        ("undo-inverse-roundtrip", test_undo_inverse_roundtrip(kogane)),
        ("reminder-change-flow", test_reminder_change_flow(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 27b: reminder delivery + formatting (toast policy, de-dup) ──
def test_humanize_duration_table(kogane):
    """DURATION FORMATTING: never raw/decimal minutes — the reported bug
    was 'in 0.0833333 minute(s)' for a 5-second reminder."""
    failures = []
    cases = [
        (5 / 60, "5 seconds"),
        (1 / 60, "1 second"),
        (59 / 60, "59 seconds"),
        (1, "1 minute"),
        (20, "20 minutes"),
        (90, "1 hour 30 minutes"),
        (60, "1 hour"),
        (120, "2 hours"),
        (61, "1 hour 1 minute"),
    ]
    for minutes, expected in cases:
        got = kogane._humanize_duration(minutes)
        if got != expected:
            failures.append(f"{minutes!r} minutes: expected {expected!r}, got {got!r}")
        if "." in got:
            failures.append(f"{minutes!r} minutes: must never contain a decimal, got {got!r}")
    return (not failures, "; ".join(failures))


def test_set_reminder_humanized_wording(kogane):
    """End-to-end through _run_tool: the confirmation text uses the
    humanized duration, never raw decimal minutes, for a sub-minute
    (seconds-level) explicit reminder."""
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_reminder_fmt_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    try:
        result = kogane._run_tool(
            "set_reminder", {"message": "check the oven", "minutes": 5 / 60},
            _noop, lambda ms, msg: None)
        if "in 5 seconds" not in result:
            failures.append(f"expected humanized 'in 5 seconds', got {result!r}")
        if re.search(r"\d+\.\d+", result):
            failures.append(f"confirmation must never contain a decimal number, "
                             f"got {result!r}")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_toast_always_setting(kogane):
    """toast_always defaults ON (toasts fire regardless of stealth/
    fullscreen) and round-trips through the same settings table every
    other persisted preference uses."""
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_toast_setting_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    try:
        if not kogane._toast_always_enabled():
            failures.append("toast_always must default to enabled")
        kogane.db_set_setting("toast_always", "0")
        if kogane._toast_always_enabled():
            failures.append("toast_always=0 should disable the always-toast override")
        kogane.db_set_setting("toast_always", "1")
        if not kogane._toast_always_enabled():
            failures.append("toast_always=1 should re-enable it")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_fire_reminder_toast_and_dedup_wiring(kogane):
    """DE-DUP AUDIT: a real QApplication can't be instantiated in this
    headless harness (see test_launch_verify_queued_connection's own
    note), so this is a source-level guard — like that same test — that
    _fire_reminder's toast/speech-bubble calls are gated on whether the
    panel is already visible+focused, not fired unconditionally. The
    REGRESSION this guards: _request_speech_bubble used to run
    unconditionally on every reminder fire, producing a SECOND visible
    element (a floating bubble over the face widget) duplicating the
    'Announcement:' row _add_message had just rendered into the already-
    open panel — this is the second element the DE-DUP ticket asked to
    find and report."""
    failures = []
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    m = re.search(r"def _fire_reminder\(self.*?\n(?:.*\n)*?    def _in_stealth_mode", src)
    if m is None:
        return False, "could not find _fire_reminder's source body"
    body = m.group(0)
    if "panel_visible_focused" not in body:
        failures.append("_fire_reminder must compute a panel-visible+focused signal")
    if not re.search(r"if not panel_visible_focused:\s*\n\s*self\._request_speech_bubble",
                      body):
        failures.append("_request_speech_bubble must be gated by NOT panel_visible_focused "
                         "(else it duplicates the in-app 'Announcement:' row)")
    if "_toast_always_enabled()" not in body:
        failures.append("_fire_reminder must consult _toast_always_enabled() for the toast policy")
    if not re.search(r"if _toast_always_enabled\(\) or not panel_visible_focused:\s*\n\s*"
                      r"self\._show_toast", body):
        failures.append("the toast must fire when toast_always is on OR the panel isn't "
                         "visible+focused — never gated on stealth/fullscreen alone")
    return (not failures, "; ".join(failures))


def test_reminder_delivery_and_formatting(kogane):
    checks = [
        ("duration formatter table (never decimal minutes)",
         test_humanize_duration_table(kogane)),
        ("set_reminder confirmation uses humanized wording",
         test_set_reminder_humanized_wording(kogane)),
        ("toast_always setting (default on, round-trips)",
         test_toast_always_setting(kogane)),
        ("_fire_reminder toast policy + de-dup wiring (source-level)",
         test_fire_reminder_toast_and_dedup_wiring(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 28: confirm gate for irreversible actions (P3) ──────────────
class _FakeSMTPSSL:
    """Stand-in for smtplib.SMTP_SSL — a class-level log since
    _execute_send_email constructs a fresh instance per call."""
    login_calls = []
    sent_messages = []
    raise_auth_error = False
    raise_generic_error = False

    def __init__(self, host, port, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, addr, pw):
        if _FakeSMTPSSL.raise_auth_error:
            raise __import__("smtplib").SMTPAuthenticationError(535, b"bad credentials")
        _FakeSMTPSSL.login_calls.append((addr, pw))

    def send_message(self, msg):
        if _FakeSMTPSSL.raise_generic_error:
            raise RuntimeError("network blip")
        _FakeSMTPSSL.sent_messages.append(msg)

    @classmethod
    def reset(cls):
        cls.login_calls = []
        cls.sent_messages = []
        cls.raise_auth_error = False
        cls.raise_generic_error = False


def test_risk_registry(kogane):
    """TOOL_REVERSIBLE: irreversible tools explicitly tagged False,
    P2's undoable tools stay True, anything unregistered defaults True —
    the two systems (Undo vs Confirm) key off the same flag and must
    never both fire for one action."""
    failures = []
    if kogane._tool_is_reversible("send_email"):
        failures.append("send_email must be tagged irreversible")
    if kogane._tool_is_reversible("delete_calendar_event"):
        failures.append("delete_calendar_event must be tagged irreversible")
    if not kogane._tool_is_reversible("set_reminder"):
        failures.append("set_reminder must remain reversible")
    if not kogane._tool_is_reversible("remember_fact"):
        failures.append("remember_fact must remain reversible")
    if not kogane._tool_is_reversible("some_future_tool"):
        failures.append("an unregistered tool must default to reversible")
    return (not failures, "; ".join(failures))


def test_confirm_gate_routing(kogane):
    """_run_tool for an irreversible tool always requests a confirm
    (never performs the action itself), sets _pending_confirm with
    everything the ConfirmBar needs, and a REVERSIBLE tool call must
    never produce a [CONFIRM:...] marker at all — the two paths (P2
    undo vs P3 confirm) are mutually exclusive per call."""
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_confirm_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    orig_pending = kogane._pending_confirm
    try:
        kogane._pending_confirm = None
        result = kogane._run_tool(
            "send_email", {"to": "bob@example.com", "subject": "Hi", "body": "test body"},
            _noop, _noop, "send an email to bob")
        if "[CONFIRM:" not in result:
            failures.append(f"send_email's first call must request a confirm: {result!r}")
        if kogane._pending_confirm is None or kogane._pending_confirm["tool"] != "send_email":
            failures.append(f"_pending_confirm not set correctly: {kogane._pending_confirm}")
        elif kogane._pending_confirm["verb_label"] != "Send email":
            failures.append(f"wrong verb label: {kogane._pending_confirm['verb_label']!r}")
        if kogane._is_confirmed_action_success(result):
            failures.append("a confirm-request must never read as a confirmed success")

        kogane._pending_confirm = None
        result2 = kogane._run_tool(
            "delete_calendar_event", {"title": "Dentist", "date": "2026-07-24"},
            _noop, _noop)
        if "[CONFIRM:" not in result2:
            failures.append(f"delete_calendar_event must request a confirm: {result2!r}")
        pending2 = kogane._pending_confirm
        if pending2 is None or "Dentist" not in pending2["restate"]:
            failures.append(f"restate text must name the specific event: {pending2}")
        if pending2 is not None and "Fri 24" not in pending2["restate"]:
            failures.append(f"restate text should show a friendly date: {pending2['restate']!r}")

        # A reversible tool must never carry a CONFIRM marker.
        assumption_out, undo_out = [], []
        result3 = kogane._run_tool(
            "set_reminder", {"message": "stretch", "minutes": 10}, _noop, _noop,
            assumption_out=assumption_out, undo_out=undo_out)
        if "[CONFIRM:" in result3:
            failures.append("a reversible tool call must never produce a CONFIRM marker")
    finally:
        kogane.DB_PATH = orig_db_path
        kogane._pending_confirm = orig_pending
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_execute_confirmed_send_email(kogane):
    """_execute_confirmed_action for send_email actually sends (via the
    real SMTP path, mocked) only when called directly — never as a side
    effect of the model's own tool call, which only ever gets a confirm
    request (test_confirm_gate_routing covers that half)."""
    failures = []
    orig_smtp = kogane.smtplib.SMTP_SSL
    orig_env_addr = os.environ.get("GMAIL_ADDRESS")
    orig_env_pw = os.environ.get("GMAIL_APP_PASSWORD")
    kogane.smtplib.SMTP_SSL = _FakeSMTPSSL
    os.environ["GMAIL_ADDRESS"] = "kogane@example.com"
    os.environ["GMAIL_APP_PASSWORD"] = "app-password"
    _FakeSMTPSSL.reset()
    try:
        result = kogane._execute_confirmed_action(
            "send_email", {"to": "bob@example.com", "subject": "Hi", "body": "test body"})
        if not result.startswith(kogane._OK_PREFIX) or "SENT" not in result:
            failures.append(f"a genuine send must confirm success honestly: {result!r}")
        if len(_FakeSMTPSSL.sent_messages) != 1:
            failures.append(f"expected exactly one SMTP send, got {len(_FakeSMTPSSL.sent_messages)}")

        # Auth failure -> honest failure, never a claimed send.
        _FakeSMTPSSL.reset()
        _FakeSMTPSSL.raise_auth_error = True
        result2 = kogane._execute_confirmed_action(
            "send_email", {"to": "carol@example.com", "subject": "Hi", "body": "x"})
        if result2.startswith(kogane._OK_PREFIX) or "auth" not in result2.lower():
            failures.append(f"an SMTP auth failure must be honest, not claim success: {result2!r}")

        unknown = kogane._execute_confirmed_action("not_a_real_tool", {})
        if "Unknown" not in unknown:
            failures.append(f"an unrecognized tool must fail honestly: {unknown!r}")
    finally:
        kogane.smtplib.SMTP_SSL = orig_smtp
        if orig_env_addr is None:
            os.environ.pop("GMAIL_ADDRESS", None)
        else:
            os.environ["GMAIL_ADDRESS"] = orig_env_addr
        if orig_env_pw is None:
            os.environ.pop("GMAIL_APP_PASSWORD", None)
        else:
            os.environ["GMAIL_APP_PASSWORD"] = orig_env_pw
        _FakeSMTPSSL.reset()
    return (not failures, "; ".join(failures))


def test_delete_calendar_event_outlook(kogane):
    """tool_delete_calendar_event (the real action _execute_confirmed_action
    calls after a confirm) actually finds and deletes the matching Outlook
    item — a genuine COM search+delete, not a blind claim — and is
    honestly declined for the ics/google providers, which never held
    onto a real event Kogane could find again."""
    failures = []
    deleted_log = []
    matching_date = (datetime.now() + timedelta(days=3))
    items = [
        _FakeCalendarItem("Dentist", matching_date, deleted_log),
        _FakeCalendarItem("Standup", datetime.now() + timedelta(days=1), deleted_log),
    ]
    outlook_app = _FakeOutlookApp(1, calendar_items=items)

    result, _out, _urls = _with_calendar_env(
        kogane,
        lambda: kogane.tool_delete_calendar_event(
            "Dentist", matching_date.strftime("%Y-%m-%d")),
        provider="outlook", outlook_app=outlook_app)
    if not result.startswith(kogane._OK_PREFIX) or "Dentist" not in result:
        failures.append(f"a genuine match should delete and confirm honestly: {result!r}")
    if deleted_log != ["Dentist"]:
        failures.append(f"expected exactly the Dentist item deleted, got {deleted_log}")

    result2, _out2, _urls2 = _with_calendar_env(
        kogane,
        lambda: kogane.tool_delete_calendar_event("Nonexistent Event", ""),
        provider="outlook", outlook_app=_FakeOutlookApp(1, calendar_items=[]))
    if "No event" not in result2:
        failures.append(f"no match should be an honest 'not found', got {result2!r}")
    if result2.startswith(kogane._OK_PREFIX):
        failures.append("a non-match must never claim success")

    result3, _out3, _urls3 = _with_calendar_env(
        kogane,
        lambda: kogane.tool_delete_calendar_event("Dentist", ""),
        provider="ics")
    if "yourself" not in result3.lower() and "outlook" not in result3.lower():
        failures.append(f"non-Outlook providers must honestly decline: {result3!r}")
    if result3.startswith(kogane._OK_PREFIX):
        failures.append("a provider Kogane can't actually delete from must never claim success")

    return (not failures, "; ".join(failures))


def test_confirm_gate(kogane):
    checks = [
        ("risk-registry", test_risk_registry(kogane)),
        ("confirm-gate-routing", test_confirm_gate_routing(kogane)),
        ("execute-confirmed-send-email", test_execute_confirmed_send_email(kogane)),
        ("delete-calendar-event-outlook", test_delete_calendar_event_outlook(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 29: missing-parameter clarify prompt (P4) ────────────────────
def test_need_param_tag_parsing(kogane):
    """_pop_need_param_tag mirrors the other marker helpers exactly."""
    failures = []
    clean, need = kogane._pop_need_param_tag(
        "What time? Options: Morning, Afternoon, Tonight. [NEED_PARAM:set_reminder:time]")
    if need != ("set_reminder", "time"):
        failures.append(f"need_param tuple wrong: {need!r}")
    if "[NEED_PARAM:" in clean:
        failures.append(f"marker must be stripped: {clean!r}")
    clean2, need2 = kogane._pop_need_param_tag("No marker here.")
    if need2 is not None or clean2 != "No marker here.":
        failures.append(f"text with no marker must pass through unchanged: {clean2!r}")
    return (not failures, "; ".join(failures))


def test_resolve_time_bucket_or_clock(kogane):
    """_resolve_time_bucket_or_clock: the P4 chip words (case-insensitive)
    plus every clock form the P2 Change flow already parses."""
    failures = []
    cases = [
        ("morning", 9, 0), ("Morning", 9, 0), ("AFTERNOON", 14, 0), ("tonight", 19, 0),
        ("7pm", 19, 0), ("19:00", 19, 0),
        ("nonsense", None, None), ("", None, None),
    ]
    for text, exp_h, exp_m in cases:
        parsed = kogane._resolve_time_bucket_or_clock(text)
        if exp_h is None:
            if parsed is not None:
                failures.append(f"{text!r} should not resolve, got {parsed}")
        elif parsed is None or parsed.hour != exp_h or parsed.minute != exp_m:
            failures.append(f"{text!r} -> expected {exp_h}:{exp_m}, got {parsed}")
    return (not failures, "; ".join(failures))


def test_clarify_budget_and_fallback(kogane):
    """End-to-end through _run_tool: a request missing BOTH day and time
    asks a short, specific question with time chips (up to the budget);
    once the budget for that conversation is spent, it falls back to a
    sensible default + P2's assumption chip instead of asking again —
    never a third clarifying question."""
    failures = []
    orig_db_path = kogane.DB_PATH
    orig_active = kogane._active_conv_id
    orig_budget = dict(kogane._clarify_asks_by_conv)
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_clarify_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    kogane._active_conv_id = 9001   # an isolated, dedicated conv id for this test
    kogane._clarify_asks_by_conv = {}
    try:
        for i in range(kogane._CLARIFY_BUDGET_MAX):
            result = kogane._run_tool(
                "set_reminder", {"message": f"errand {i}"}, _noop, _noop)
            if "[NEED_PARAM:set_reminder:time]" not in result:
                failures.append(f"ask #{i+1} (within budget) should clarify, got {result!r}")
            if "What time?" not in result:
                failures.append(f"the question must be short and specific: {result!r}")
            if "Options: Morning, Afternoon, Tonight" not in result:
                failures.append(f"time options must be offered as chips: {result!r}")

        # Budget now spent — the SAME kind of request must get a default
        # + assumption instead of a third question.
        assumption_out, undo_out = [], []
        fallback_result = kogane._run_tool(
            "set_reminder", {"message": "water plants"}, _noop, lambda ms, msg: None,
            assumption_out=assumption_out, undo_out=undo_out)
        if "[NEED_PARAM:" in fallback_result:
            failures.append(f"budget-exhausted call must not ask again: {fallback_result!r}")
        if not assumption_out:
            failures.append("budget-exhausted call should disclose a P2 assumption instead")
        if not undo_out:
            failures.append("budget-exhausted call should still register an undo ref")

        # The chip-payload path: answering with a bucket word resolves
        # directly, with NO assumption (an explicit answer, not a guess).
        assumption_out2, undo_out2 = [], []
        answered = kogane._run_tool(
            "set_reminder", {"message": "call mom", "time_answer": "tonight"},
            _noop, lambda ms, msg: None,
            assumption_out=assumption_out2, undo_out=undo_out2)
        if assumption_out2:
            failures.append(f"an explicit chip answer must never read as a guess: {assumption_out2}")
        if not undo_out2:
            failures.append("the resolved reminder should still register an undo ref")
    finally:
        kogane.DB_PATH = orig_db_path
        kogane._active_conv_id = orig_active
        kogane._clarify_asks_by_conv = orig_budget
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_missing_param_clarify(kogane):
    checks = [
        ("need-param-tag-parsing", test_need_param_tag_parsing(kogane)),
        ("resolve-time-bucket-or-clock", test_resolve_time_bucket_or_clock(kogane)),
        ("clarify-budget-and-fallback", test_clarify_budget_and_fallback(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 29b: CLARIFYCHOICE — structural ambiguous-result picker ──────
def test_open_app_returns_tool_ambiguous(kogane):
    """CLARIFYCHOICE ticket, BUILD 1: a genuine inventory tie (per
    _resolve_app_index's own tie-breaking) returns a ToolAmbiguous
    object — never a string, never routed through _uncertainty_gate's
    text-clarify/budget machinery at all."""
    failures = []
    orig_index = dict(kogane._app_index)
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_clarifychoice_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    try:
        # "adobe" matches neither entry EXACTLY (both normalize to
        # something longer) but is a substring of both, with both tied
        # for the startswith step too — a genuine confidence-rule tie,
        # not a resolvable single winner.
        kogane._app_index = {
            "Adobe Reader": r"C:\Apps\AdobeReader.exe",
            "Adobe Acrobat": r"C:\Apps\AdobeAcrobat.exe",
        }
        result = kogane.tool_open_app("adobe")
        if not isinstance(result, kogane.ToolAmbiguous):
            failures.append(f"expected ToolAmbiguous, got "
                             f"{type(result).__name__}: {result!r}")
        else:
            if result.tool != "open_app" or result.param != "name":
                failures.append(f"wrong tool/param: {result.tool}/{result.param}")
            labels = sorted(c["label"] for c in result.candidates)
            if labels != ["Adobe Acrobat", "Adobe Reader"]:
                failures.append(f"expected both real candidates, got {labels}")
            values = {c["value"] for c in result.candidates}
            if values != {"Adobe Reader", "Adobe Acrobat"}:
                failures.append(f"candidate 'value' must be the raw index key "
                                 f"needed to resume the launch, got {values}")
            secondaries = {c["label"]: c["secondary"] for c in result.candidates}
            if secondaries.get("Adobe Reader") != r"C:\Apps\AdobeReader.exe":
                failures.append(f"secondary line should be the install path, "
                                 f"got {secondaries}")
            if result.other_args != {"original_query": "adobe"}:
                failures.append(f"other_args must carry the original typed query "
                                 f"for resumption/caching: {result.other_args}")
    finally:
        kogane._app_index = orig_index
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_open_app_ambiguous_cache_only_written_by_real_pick(kogane):
    """BUILD 3: merely SHOWING the picker must never write the resolved-
    alias cache — only an actual pick (tool_open_app resumed with
    original_query set, exactly what _on_clarify_choice_selected does)
    may. Once written, the identical ambiguous name resolves instantly
    next time — no second picker, no second ask."""
    failures = []
    orig_index = dict(kogane._app_index)
    orig_startfile = kogane.os.startfile
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_clarifychoice_cache_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    try:
        kogane._app_index = {
            "Adobe Reader": r"C:\Apps\AdobeReader.exe",
            "Adobe Acrobat": r"C:\Apps\AdobeAcrobat.exe",
        }
        opened = []
        kogane.os.startfile = lambda target: opened.append(target)

        first = kogane.tool_open_app("adobe")
        if not isinstance(first, kogane.ToolAmbiguous):
            failures.append(f"expected the first ask to be ambiguous, got {first!r}")
        if kogane.db_get_resolved_alias("open_app", "adobe") is not None:
            failures.append("merely showing the picker must never write the cache")

        # The real pick: resume with original_query set, exactly the
        # candidate's own value — what _on_clarify_choice_selected does.
        picked = kogane.tool_open_app("Adobe Reader", original_query="adobe")
        if not picked.startswith(kogane._OK_PREFIX):
            failures.append(f"a genuine pick must launch and confirm: {picked!r}")
        if kogane.db_get_resolved_alias("open_app", "adobe") != "Adobe Reader":
            failures.append("a real pick must write the resolved-alias cache")

        # Same ambiguous name again -> cache hit, no picker, no ask.
        opened.clear()
        second = kogane.tool_open_app("adobe")
        if isinstance(second, kogane.ToolAmbiguous):
            failures.append("a repeat of the SAME ambiguous name must hit the "
                             "cache instead of asking again")
        if r"C:\Apps\AdobeReader.exe" not in opened:
            failures.append(f"cache hit should still actually launch, opened={opened}")
    finally:
        kogane._app_index = orig_index
        kogane.os.startfile = orig_startfile
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_round_loop_structural_ambiguous_cannot_be_suppressed(kogane):
    """CLARIFYCHOICE ticket: the round loop arms _pending_clarify_choice
    the INSTANT a tool call returns ToolAmbiguous — never gated on what
    the model says next. FIX A (PICKER NEVER RENDERED, round 2): arming
    also ENDS THE TURN immediately, same shape as _SNIP_SENTINEL — the
    model must never see an ambiguous result, so it can never narrate
    one. Proven here by queuing only ONE round on the fake client; if
    ask_groq asked for a second round anyway (the old, buggy behavior),
    FakeGroqClient would raise on the exhausted queue. Also proves the
    candidate list is exactly what the TOOL decided — the model's
    tool-call arguments can't add, remove, or reorder a single option."""
    failures = []
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    orig_pending = kogane._pending_clarify_choice
    kogane._pending_clarify_choice = None

    candidates = [
        {"label": "Discord", "secondary": r"C:\Apps\Discord.exe", "value": "Discord"},
        {"label": "Discord PTB", "secondary": r"C:\Apps\DiscordPTB.exe", "value": "Discord PTB"},
    ]
    ambiguous = kogane.ToolAmbiguous(
        "open_app", "name", "Multiple apps match 'discord':", candidates,
        {"original_query": "discord"})

    run_tool_calls = []

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="",
                       files_out=None, **_kw):
        run_tool_calls.append((name, dict(args)))
        return ambiguous
    kogane._run_tool = fake_run_tool

    round1 = [
        toolcall_chunk(_FakeToolCallDelta(
            0, id="call_1", name="open_app", arguments=json.dumps({"name": "discord"}))),
        finish_chunk("tool_calls"),
    ]
    # Only one round queued, deliberately: a second round being requested
    # at all (even with harmless text) is exactly the bug FIX A closes.
    kogane.groq_client = FakeGroqClient([round1])
    try:
        reply = kogane.ask_groq("open discord", "open discord", _noop, _noop)
        if run_tool_calls != [("open_app", {"name": "discord"})]:
            failures.append(f"expected exactly one open_app call, got {run_tool_calls}")
        if kogane._pending_clarify_choice is None:
            failures.append("structural ambiguous must arm _pending_clarify_choice "
                             "regardless of the model's own follow-up text")
        else:
            pending = kogane._pending_clarify_choice
            if pending["tool"] != "open_app" or pending["candidates"] != candidates:
                failures.append(f"pending state doesn't match the tool's own "
                                 f"candidates verbatim: {pending}")
            if pending["other_args"] != {"original_query": "discord"}:
                failures.append(f"other_args lost in transit: {pending['other_args']}")
        if reply != kogane._AMBIGUOUS_SENTINEL:
            failures.append(f"ask_groq must return _AMBIGUOUS_SENTINEL and end the "
                             f"turn — no model round should ever narrate an "
                             f"ambiguous result, got {reply!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane._pending_clarify_choice = orig_pending
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_round_loop_compound_ambiguous_ends_turn_immediately(kogane):
    """'open discord and open notepad' — discord is ambiguous (mocked).
    FIX A (PICKER NEVER RENDERED, round 2): the turn ends the INSTANT the
    ambiguous result comes back, before the model ever gets a further
    round — so notepad, the compound turn's OTHER segment, must NOT
    execute this turn (it was never even requested; queuing only one
    round on the fake client proves it). The player picks a candidate,
    the picker's own resume runs discord for real, and notepad is picked
    up fresh from their next message — same as any other interrupted
    turn, never silently dropped (CLAUDE.md rule 12). discord's own tool
    call must still happen EXACTLY ONCE (idempotency: nothing about
    seeing ToolAmbiguous triggers a retry)."""
    failures = []
    kogane.conversation_history.clear()
    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    orig_pending = kogane._pending_clarify_choice
    kogane._pending_clarify_choice = None

    candidates = [
        {"label": "Discord", "secondary": "", "value": "Discord"},
        {"label": "Discord PTB", "secondary": "", "value": "Discord PTB"},
    ]
    ambiguous = kogane.ToolAmbiguous(
        "open_app", "name", "Multiple apps match 'discord':", candidates,
        {"original_query": "discord"})

    run_tool_calls = []

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="",
                       files_out=None, **_kw):
        run_tool_calls.append((name, dict(args)))
        if args.get("name") == "discord":
            return ambiguous
        return f"{kogane._OK_PREFIX}Opened Notepad."
    kogane._run_tool = fake_run_tool

    round1 = [
        toolcall_chunk(_FakeToolCallDelta(
            0, id="call_1", name="open_app", arguments=json.dumps({"name": "discord"}))),
        finish_chunk("tool_calls"),
    ]
    # Only one round queued: notepad's tool call and any further model
    # round must never be requested once discord comes back ambiguous.
    kogane.groq_client = FakeGroqClient([round1])
    try:
        reply = kogane.ask_groq("open discord and open notepad", "open discord and open notepad",
                                 _noop, _noop)
        discord_calls = [c for c in run_tool_calls if c[1].get("name") == "discord"]
        notepad_calls = [c for c in run_tool_calls if c[1].get("name") == "notepad"]
        if len(discord_calls) != 1:
            failures.append(f"discord must be attempted exactly once this turn "
                             f"(never retried just for being ambiguous), "
                             f"got {len(discord_calls)}: {run_tool_calls}")
        if notepad_calls:
            failures.append(f"notepad must NOT run this turn — the ambiguous "
                             f"discord call must end the turn before the model "
                             f"ever gets another round, got {run_tool_calls}")
        if kogane._pending_clarify_choice is None:
            failures.append("discord's ambiguity must still arm the picker even "
                             "inside a compound turn")
        if reply != kogane._AMBIGUOUS_SENTINEL:
            failures.append(f"ask_groq must return _AMBIGUOUS_SENTINEL, got {reply!r}")
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane._pending_clarify_choice = orig_pending
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


# FIX A (CLARIFYCHOICE PICKER NEVER RENDERED ticket): every _run_tool(/
# tool_open_app( call site in kogane.py, fingerprinted the SAME way
# test_status_bubble_emit_allowlist locks in status_cb/_add_status call
# sites — a NEW call site that consumes a raw tool result must be
# reviewed for its own ToolAmbiguous guard before being added here
# deliberately, never silently. def lines are excluded (not consumers).
_AMBIGUOUS_CONSUMER_ALLOWLIST = {
    'tool_open_app("spotify") for _ in range(5): _time.sleep(2)',
    'tool_open_app(name_answer, original_query=str(args.get("original_query", "")))',
    'tool_open_app(str(args.get("name", ""))) elif name == "search_web":',
    '_run_tool(tc.function.name, call_args, status_cb,',
    '_run_tool(tc.function.name, args, status_cb, reminder_cb,',
    '_run_tool(tool_name, merged_args, self._on_tool_status,',
    '_run_tool(pending["tool"], merged_args, self._on_tool_status,',
    'tool_open_app(_entity, original_query=_oq) # FIX A: a corrected name',
}


def test_ambiguous_consumer_allowlist(kogane):
    """FIX A: the ACTUAL "open studio" crash traced back to _run_tool
    itself piping its result through 5 string-only tag-popping helpers
    with no isinstance(ToolAmbiguous) guard — a bug that could hide in
    ANY new call site the same way. Same allowlist discipline as
    test_status_bubble_emit_allowlist locks in for status_cb/_add_status:
    a new _run_tool(/tool_open_app( call site not on the list fails this
    test, forcing a deliberate review (and its own guard) instead of a
    silent gap."""
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    call_re = re.compile(r'(?<!def )(?:\b_run_tool\(|\btool_open_app\()')
    found = set()
    for m in call_re.finditer(src):
        snippet = src[m.start():m.start() + 80]
        found.add(" ".join(snippet.split()))
    unexpected = found - _AMBIGUOUS_CONSUMER_ALLOWLIST
    failures = []
    if unexpected:
        failures.append(f"new _run_tool(/tool_open_app( call site(s) not on the "
                         f"allowlist — review for a ToolAmbiguous guard, then add "
                         f"to _AMBIGUOUS_CONSUMER_ALLOWLIST if handled: {unexpected!r}")
    return (not failures, "; ".join(failures))


def test_run_tool_never_crashes_on_ambiguous_result(kogane):
    """THE ACTUAL REPORTED BUG, reproduced directly: "open studio"
    (a genuine OBS Studio / Roblox Studio tie) crashed with
    'Something went wrong. Try again.' — not because any fast path
    bypassed the round loop's own isinstance() check, but because
    _run_tool crashed internally, before EVER returning to any caller
    (TypeError inside _pop_file_tags: 'expected string or bytes-like
    object, got ToolAmbiguous'). This calls _run_tool exactly like the
    round loop does and proves it now returns the ToolAmbiguous cleanly
    instead of raising."""
    failures = []
    orig_index = dict(kogane._app_index)
    kogane._app_index = {
        "OBS Studio": r"C:\Apps\obs64.exe",
        "Roblox Studio": r"C:\Apps\RobloxStudioBeta.exe",
    }
    try:
        raw_result = kogane._run_tool(
            "open_app", {"name": "studio"}, _noop, _noop, "open studio")
        if not isinstance(raw_result, kogane.ToolAmbiguous):
            failures.append(f"expected _run_tool to return ToolAmbiguous cleanly, "
                             f"got {type(raw_result).__name__}: {raw_result!r}")
    except Exception:
        failures.append(f"_run_tool must never raise on an ambiguous tool result: "
                         f"{traceback.format_exc()}")
    finally:
        kogane._app_index = orig_index
    return (not failures, "; ".join(failures))


def test_open_app_alias_falls_through_on_failure(kogane):
    """PRE-CHECK finding ("open code"): a name that resolves through
    _APP_ALIASES used to dead-end the instant that alias target failed
    to launch (os.startfile + shell both missed) — a bare not-found
    reply built from difflib string-shape alone, NEVER reaching the real
    app index or the semantic resolver, so a stale/PATH-dependent alias
    (VS Code's "code" CLI not on this machine's PATH) permanently masked
    a real, indexed install. Now it falls through to a normal miss
    resolution attempt, same as any other total miss."""
    failures = []
    orig_index = dict(kogane._app_index)
    orig_startfile = kogane.os.startfile
    orig_popen = kogane.subprocess.Popen
    orig_which = kogane.shutil.which
    orig_client = kogane.groq_client
    try:
        # "code" aliases to the literal command "code" — force BOTH the
        # startfile AND shell fallback to fail, exactly like a machine
        # with no VS Code CLI on PATH.
        kogane._app_index = {"Visual Studio Code": r"C:\Apps\Code.exe"}
        kogane.os.startfile = lambda target: (_ for _ in ()).throw(
            OSError("file not found"))
        kogane.shutil.which = lambda name: None
        kogane.subprocess.Popen = lambda *a, **kw: (_ for _ in ()).throw(
            OSError("not recognized"))
        kogane.groq_client = None   # semantic resolve must fail safe, not crash
        result = kogane.tool_open_app("code")
        if isinstance(result, str) and "Node.Js" in result:
            failures.append(f"must never fall back to difflib string-shape "
                             f"nonsense from a dead-ended alias: {result!r}")
        if not isinstance(result, str) or "0 apps" in result:
            failures.append(f"expected a real fall-through attempt against the "
                             f"mocked 1-app index, got {result!r}")
    finally:
        kogane._app_index = orig_index
        kogane.os.startfile = orig_startfile
        kogane.subprocess.Popen = orig_popen
        kogane.shutil.which = orig_which
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


def test_site_search_ask_respects_budget(kogane):
    """pending_queue item 0 (UNBUDGETED CLARIFY ASKS): site_search's own
    "search for what?" ask has no candidate list (a free-text query),
    so it can never become a ClarifyChoice picker — but it must still
    respect the SAME per-conversation budget every other clarify caller
    does, degrading to opening the site's homepage (assumption
    disclosed) instead of asking a third time."""
    failures = []
    orig_budget = dict(kogane._clarify_asks_by_conv)
    orig_conv = kogane._active_conv_id
    orig_open = kogane.webbrowser.open
    opened = []
    kogane.webbrowser.open = lambda url: opened.append(url)
    try:
        kogane._active_conv_id = "site-search-budget-test"
        kogane._clarify_asks_by_conv = {"site-search-budget-test": kogane._CLARIFY_BUDGET_MAX}
        result = kogane._run_tool(
            "site_search", {"site_key": "youtube", "query_answer": ""}, _noop, _noop)
        if "[NEED_PARAM:" in result:
            failures.append(f"budget exhausted must never ask a third time: {result!r}")
        if not result.startswith(kogane._OK_PREFIX):
            failures.append(f"expected a confirmed homepage open, got {result!r}")
        if not opened or "youtube.com" not in opened[-1]:
            failures.append(f"expected YouTube's homepage to open, opened={opened}")
    finally:
        kogane._clarify_asks_by_conv = orig_budget
        kogane._active_conv_id = orig_conv
        kogane.webbrowser.open = orig_open
    return (not failures, "; ".join(failures))


class _ClarifyChoiceHarness:
    """Minimal KoganeWindow stand-in — this suite never instantiates a
    real QApplication/widget (see test_stream_death_single_bubble's own
    _Harness), so GUI-layer methods are exercised as real BOUND methods
    called against a plain object exposing only what they touch."""
    def __init__(self):
        self.messages = []
        self.clarify_choice_calls = 0
        self._active_clarify_choice = object()   # simulates a live picker widget
        self._input = self

    def _add_message(self, role, text, animate=True):
        self.messages.append((role, text))
    def _add_file_card(self, path): pass
    def _add_assumption_chip(self, text, tool_name, ref): pass
    def _show_undo_toast(self, tool_name, ref, label): pass
    def _add_confirm_bar(self, tool_name): pass
    def _add_clarify_prompt(self, tool_name): pass
    def _add_clarify_choice(self):
        self.clarify_choice_calls += 1
    def _set_thinking(self, on): pass
    def _log_turn_telemetry(self): pass
    def _on_tool_status(self, text): pass
    def _on_reminder_requested(self, ms, payload): pass
    def setPlaceholderText(self, text):
        self.placeholder = text
    def setFocus(self):
        self.focused = True


def test_render_direct_tool_result_guards_ambiguous(kogane):
    """FIX A: _render_direct_tool_result is the funnel every DIRECT
    (non-round-loop) tool-result consumer shares (_on_clarify_option, the
    P4 pending-clarify text-answer resume, the generalized
    _on_clarify_choice_selected below) — proving the guard here proves it
    for all of them at once, same as fixing it once inside _run_tool
    covers every _run_tool caller."""
    failures = []
    orig_pending = kogane._pending_clarify_choice
    kogane._pending_clarify_choice = None
    h = _ClarifyChoiceHarness()
    candidates = [{"label": "Teams", "secondary": "", "value": "Teams"},
                  {"label": "Skype", "secondary": "", "value": "Skype"}]
    ambiguous = kogane.ToolAmbiguous(
        "start_call", "app", "Which app?", candidates, {"contact_or_number": "David"})
    try:
        kogane.KoganeWindow._render_direct_tool_result(h, ambiguous)
        if kogane._pending_clarify_choice is None:
            failures.append("a ToolAmbiguous result must arm _pending_clarify_choice")
        elif kogane._pending_clarify_choice["tool"] != "start_call":
            failures.append(f"wrong tool armed: {kogane._pending_clarify_choice}")
        if h.clarify_choice_calls != 1:
            failures.append(f"expected exactly one _add_clarify_choice() call, "
                             f"got {h.clarify_choice_calls}")
        if h.messages:
            failures.append(f"an ambiguous re-arm must never add a text bubble, "
                             f"got {h.messages}")
    finally:
        kogane._pending_clarify_choice = orig_pending
    return (not failures, "; ".join(failures))


def test_clarify_choice_selected_generalizes_beyond_open_app(kogane):
    """FIX B (ONE clarification mechanism, not two): the resume convention
    (merged_args[f"{param}_answer"] = candidate value, then _run_tool)
    that used to be special-cased to open_app now works for ANY
    _uncertainty_gate caller — proven here with start_call's contact
    ambiguity, never touching open_app at all."""
    failures = []
    orig_pending = kogane._pending_clarify_choice
    orig_run_tool = kogane._run_tool
    calls = []

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", **_kw):
        calls.append((name, dict(args)))
        return f"{kogane._OK_PREFIX}Starting a Teams call with David Okafor."
    kogane._run_tool = fake_run_tool

    kogane._pending_clarify_choice = {
        "tool": "start_call", "param": "contact",
        "prompt": "Which one?",
        "candidates": [{"label": "David Okafor", "secondary": "", "value": "David Okafor"},
                        {"label": "David Smith", "secondary": "", "value": "David Smith"}],
        "other_args": {"app": ""}, "created_at": kogane.datetime.now(),
    }
    h = _ClarifyChoiceHarness()
    # Bind the REAL _render_direct_tool_result so this test proves the
    # full chain (generalized resume -> real rendering), not just the
    # resume half.
    h._render_direct_tool_result = (
        lambda raw_result: kogane.KoganeWindow._render_direct_tool_result(h, raw_result))
    try:
        kogane.KoganeWindow._on_clarify_choice_selected(h, 0)
        if calls != [("start_call", {"app": "", "contact_answer": "David Okafor"})]:
            failures.append(f"expected the generic {{param}}_answer resume convention, "
                             f"got {calls}")
        if kogane._pending_clarify_choice is not None:
            failures.append("a resolved pick must clear _pending_clarify_choice")
        if h.messages != [("ai", "Starting a Teams call with David Okafor.")]:
            failures.append(f"expected the tool's own result rendered, got {h.messages}")
    finally:
        kogane._run_tool = orig_run_tool
        kogane._pending_clarify_choice = orig_pending
    return (not failures, "; ".join(failures))


def test_clarify_choice_type_it_handoff(kogane):
    """FIX D: "none of these" hands the pending ambiguity off to the SAME
    deterministic _pending_clarify text-answer resume P4 already uses —
    the player's next message resolves it in code, never through the
    model, and (via tool_open_app's own original_query branch, unchanged)
    caches a hit exactly like a real pick."""
    failures = []
    orig_choice = kogane._pending_clarify_choice
    orig_clarify = kogane._pending_clarify
    kogane._pending_clarify = None
    candidates = [{"label": "Adobe Reader", "secondary": "", "value": "Adobe Reader"},
                  {"label": "Adobe Acrobat", "secondary": "", "value": "Adobe Acrobat"}]
    kogane._pending_clarify_choice = {
        "tool": "open_app", "param": "name", "prompt": "Multiple apps match 'adobe':",
        "candidates": candidates, "other_args": {"original_query": "adobe"},
        "created_at": kogane.datetime.now(),
    }
    h = _ClarifyChoiceHarness()
    try:
        kogane.KoganeWindow._on_clarify_choice_type_it(h)
        if kogane._pending_clarify_choice is not None:
            failures.append("type-it must clear the ClarifyChoice picker state")
        pending = kogane._pending_clarify
        if pending is None:
            failures.append("type-it must arm the deterministic _pending_clarify "
                             "text-answer resume slot")
        else:
            if (pending["tool"], pending["param"]) != ("open_app", "name"):
                failures.append(f"wrong tool/param handed off: "
                                 f"{(pending['tool'], pending['param'])}")
            if pending["other_args"] != {"original_query": "adobe"}:
                failures.append(f"other_args (needed for the cache write) lost in "
                                 f"handoff: {pending['other_args']}")
            if pending.get("kind") == "correction":
                failures.append("type-it's handoff must use the plain resume path, "
                                 "not the 'no I meant X' correction path")
        if not getattr(h, "focused", False):
            failures.append("the composer must receive focus so the player can type")
    finally:
        kogane._pending_clarify_choice = orig_choice
        kogane._pending_clarify = orig_clarify
    return (not failures, "; ".join(failures))


def test_on_reply_ambiguous_sentinel_no_narration(kogane):
    """FIX A (PICKER NEVER RENDERED, round 2): _on_reply must treat
    _AMBIGUOUS_SENTINEL exactly like _SNIP_SENTINEL — a hand-off, not a
    reply to render. No model text ever existed for this turn (the round
    loop returned before any further round), so _add_message must never
    fire (no narration bubble above the picker) while _add_clarify_choice
    still renders the picker itself."""
    failures = []
    h = _ClarifyChoiceHarness()
    try:
        kogane.KoganeWindow._on_reply(h, kogane._AMBIGUOUS_SENTINEL)
    except Exception as exc:
        return False, f"_on_reply raised on the ambiguous sentinel: {exc!r}"
    if h.messages:
        failures.append(f"no narration bubble should render for an ambiguous "
                         f"turn — got {h.messages}")
    if h.clarify_choice_calls != 1:
        failures.append(f"the picker must still render exactly once, got "
                         f"{h.clarify_choice_calls} calls")
    return (not failures, "; ".join(failures))


def test_choice_row_secondary_elided_middle(kogane):
    """FIX B (PICKER NEVER RENDERED, round 2): a ClarifyChoice row's
    secondary line (install path/channel/artist) must never be able to
    widen the fixed-size panel. This suite never instantiates a real
    QApplication/QWidget (see _ClarifyChoiceHarness's own note), so this
    is a source-level guard: the secondary label must be built via
    QFontMetrics.elidedText with Qt.ElideMiddle (both ends of a path
    carry information — middle elide, not right) against a width
    genuinely derived from PANEL_W (not an arbitrary inline number), and
    the untruncated text must stay reachable via setToolTip."""
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    failures = []
    start = src.index("class _ChoiceRow")
    end = src.index("class ClarifyChoice", start)
    body = src[start:end]
    if "Qt.ElideMiddle" not in body:
        failures.append("secondary line must elide with Qt.ElideMiddle, not right/none")
    if "elidedText" not in body:
        failures.append("secondary line must be elided via QFontMetrics.elidedText")
    if "setToolTip" not in body:
        failures.append("elided secondary text must stay reachable via a tooltip")
    if "_CHOICE_SECONDARY_MAX_W" not in body:
        failures.append("elide width must be a real derived budget, not an inline magic number")
    const_lines = [l for l in src.splitlines()
                   if l.strip().startswith("_CHOICE_SECONDARY_MAX_W =")]
    if not const_lines or "PANEL_W" not in const_lines[0]:
        failures.append("_CHOICE_SECONDARY_MAX_W must be derived from PANEL_W, "
                         "not a bare magic number that can drift out of sync "
                         f"with the panel's real size: {const_lines!r}")
    return (not failures, "; ".join(failures))


def test_clarify_choice_ticket(kogane):
    checks = [
        ("open_app returns ToolAmbiguous on a genuine inventory tie",
         test_open_app_returns_tool_ambiguous(kogane)),
        ("resolved-alias cache written only by a real pick, never a guess",
         test_open_app_ambiguous_cache_only_written_by_real_pick(kogane)),
        ("round loop arms the picker structurally and ends the turn — model text "
         "can't suppress or narrate it",
         test_round_loop_structural_ambiguous_cannot_be_suppressed(kogane)),
        ("compound turn: ambiguous call ends the turn immediately, other segment "
         "deferred (never dropped), ambiguous call never retried",
         test_round_loop_compound_ambiguous_ends_turn_immediately(kogane)),
        ("FIX A allowlist: every _run_tool(/tool_open_app( call site guarded",
         test_ambiguous_consumer_allowlist(kogane)),
        ("FIX A regression: _run_tool never crashes on a genuine ambiguous result "
         "(the actual 'open studio' repro)",
         test_run_tool_never_crashes_on_ambiguous_result(kogane)),
        ("FIX A: a failed alias falls through to real resolution instead of "
         "dead-ending ('open code' repro)",
         test_open_app_alias_falls_through_on_failure(kogane)),
        ("FIX B: site_search's free-text ask respects the shared clarify budget",
         test_site_search_ask_respects_budget(kogane)),
        ("FIX A: _render_direct_tool_result guards every direct-result consumer",
         test_render_direct_tool_result_guards_ambiguous(kogane)),
        ("FIX B: ClarifyChoice resume generalizes beyond open_app",
         test_clarify_choice_selected_generalizes_beyond_open_app(kogane)),
        ("FIX D: ClarifyChoice 'type it' hands off to the deterministic resume",
         test_clarify_choice_type_it_handoff(kogane)),
        ("FIX A (round 2): _on_reply renders no narration bubble for the "
         "ambiguous sentinel, only the picker",
         test_on_reply_ambiguous_sentinel_no_narration(kogane)),
        ("FIX B (round 2): secondary line elides middle against a "
         "panel-derived width, full text via tooltip",
         test_choice_row_secondary_elided_middle(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 30: stop-generation button (F0) ──────────────────────────────
import threading as _threading


class _CancellableFakeStream:
    """A fake streaming response whose iteration itself trips the cancel
    flag at a chosen chunk index — simulates the player clicking Stop
    mid-stream. Tracks the highest chunk index ever pulled, so a test can
    prove chunks AFTER the cancel point were never even fetched (a real
    interrupt, not a cosmetic one that just stops displaying)."""
    def __init__(self, chunks, cancel_flag, cancel_at_index):
        self._chunks = chunks
        self._cancel_flag = cancel_flag
        self._cancel_at_index = cancel_at_index
        self.max_index_reached = -1
        self.closed = False

    def __iter__(self):
        for i, chunk in enumerate(self._chunks):
            self.max_index_reached = i
            if i == self._cancel_at_index:
                self._cancel_flag.set()
            yield chunk

    def close(self):
        self.closed = True


class _FakeCompletionsForCancel:
    def __init__(self, stream_obj):
        self._stream_obj = stream_obj

    def create(self, **kwargs):
        return self._stream_obj


class _FakeChatForCancel:
    def __init__(self, stream_obj):
        self.completions = _FakeCompletionsForCancel(stream_obj)


class _FakeClientForCancel:
    def __init__(self, stream_obj):
        self.chat = _FakeChatForCancel(stream_obj)


def test_stream_cancel_flag(kogane):
    """A real interrupt, not cosmetic: the cancel_flag is checked once per
    chunk, and the moment it's set, _stream_chat_round stops immediately
    — chunks queued AFTER the cancel point are never even pulled from the
    stream, the stream is closed, and finish_reason comes back as the
    interrupted sentinel with exactly the partial text collected so far."""
    failures = []
    chunks = [
        text_chunk("Hello "), text_chunk("there, "), text_chunk("this "),
        text_chunk("should "), text_chunk("never arrive."),
    ]
    cancel_flag = _threading.Event()
    stream_obj = _CancellableFakeStream(chunks, cancel_flag, cancel_at_index=2)

    orig_client = kogane.groq_client
    kogane.groq_client = _FakeClientForCancel(stream_obj)
    try:
        text, tool_calls, fr = kogane._stream_chat_round(
            [{"role": "user", "content": "hi"}], None, [], cancel_flag=cancel_flag)
        if fr != kogane._INTERRUPTED_FINISH_REASON:
            failures.append(f"finish_reason should signal interruption, got {fr!r}")
        if text != "Hello there, ":
            failures.append(f"expected only the pre-cancel chunks' text, got {text!r}")
        if stream_obj.max_index_reached != 2:
            failures.append(f"chunks after the cancel point must never be pulled, "
                             f"max_index_reached={stream_obj.max_index_reached}")
        if not stream_obj.closed:
            failures.append("the underlying stream must be closed on cancel")
        if tool_calls is not None:
            failures.append("an interrupted round must not report tool_calls")

        # A round with no cancel_flag at all (the vision/fastpath paths)
        # must behave exactly as before — no accidental interruption.
        cancel_flag.clear()
        stream_obj2 = _CancellableFakeStream(chunks, _threading.Event(), cancel_at_index=99)
        kogane.groq_client = _FakeClientForCancel(stream_obj2)
        text2, _tc2, fr2 = kogane._stream_chat_round(
            [{"role": "user", "content": "hi"}], None, [], cancel_flag=None)
        if fr2 == kogane._INTERRUPTED_FINISH_REASON:
            failures.append("a round with cancel_flag=None must never report interrupted")
        if text2 != "Hello there, this should never arrive.":
            failures.append(f"a round with no cancel flag should stream to completion: {text2!r}")
    finally:
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


def test_finalize_interrupted_reply(kogane):
    """_finalize_turn_reply(interrupted=True): the [INTERRUPTED] marker
    is appended to the RETURNED reply (for the GUI to pop and show
    '· stopped' + Regenerate) and history gets its own '[interrupted]'
    annotation — both distinguishable from a normal completed turn."""
    failures = []
    kogane.conversation_history.clear()
    kogane.conversation_history.append({"role": "user", "content": "tell me a long story"})
    reply = kogane._finalize_turn_reply(
        "Once upon a", "tell me a long story", [], [],
        turn_tool_calls=[], path="interrupted", interrupted=True)
    if "[INTERRUPTED]" not in reply:
        failures.append(f"the returned reply must carry the INTERRUPTED marker: {reply!r}")
    clean, was_interrupted = kogane._pop_interrupted_tag(reply)
    if not was_interrupted or clean != "Once upon a":
        failures.append(f"_pop_interrupted_tag mismatch: was_interrupted={was_interrupted} clean={clean!r}")
    stored = kogane.conversation_history[-1]["content"]
    if "[interrupted]" not in stored:
        failures.append(f"history must be annotated as interrupted too: {stored!r}")

    # A normal (non-interrupted) finalize must never carry the marker.
    normal = kogane._finalize_turn_reply(
        "All done.", "hi", [], [], turn_tool_calls=[], path="synthesis")
    if "[INTERRUPTED]" in normal:
        failures.append("a normal completion must never carry the INTERRUPTED marker")
    kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


# ── section: LAUNCH VERIFICATION (second-layer proof an open action opened) ──
def test_evaluate_launch_decision(kogane):
    """Pure decision logic, mocked snapshots — no live win32gui needed.
    Covers the three cases the feature spec calls out explicitly: a new
    window appearing, a bare foreground-window change, and no change at
    all — plus open_app's narrower rule (pid-or-window ONLY, no
    foreground fallback, since a window merely stealing focus doesn't
    mean an app actually opened)."""
    failures = []
    base = {"foreground": 100, "windows": frozenset({100, 200}), "pids": frozenset({1})}

    after_new_window = {"foreground": 100, "windows": frozenset({100, 200, 300}),
                         "pids": frozenset({1})}
    ok, detail = kogane._evaluate_launch(base, after_new_window, "open_url")
    if not ok or "window" not in detail:
        failures.append(f"new-window case should verify True, got {(ok, detail)!r}")

    after_fg = {"foreground": 200, "windows": frozenset({100, 200}), "pids": frozenset({1})}
    ok2, detail2 = kogane._evaluate_launch(base, after_fg, "file")
    if not ok2 or "foreground" not in detail2:
        failures.append(f"foreground-change case should verify True, got {(ok2, detail2)!r}")

    ok3, detail3 = kogane._evaluate_launch(base, dict(base), "open_url")
    if ok3:
        failures.append(f"no-change case must verify False, got {(ok3, detail3)!r}")

    after_pid = {"foreground": 100, "windows": frozenset({100, 200}), "pids": frozenset({1, 2})}
    ok4, detail4 = kogane._evaluate_launch(base, after_pid, "open_app")
    if not ok4 or "process" not in detail4:
        failures.append(f"open_app new-pid case should verify True, got {(ok4, detail4)!r}")

    ok5, detail5 = kogane._evaluate_launch(base, after_fg, "open_app")
    if ok5:
        failures.append(f"open_app must ignore a bare foreground change (no new pid/window), "
                         f"got {(ok5, detail5)!r}")

    return (not failures, "; ".join(failures))


def test_verify_tag_roundtrip(kogane):
    failures = []
    snap = {"foreground": 100, "windows": frozenset({100, 200}), "pids": frozenset({5, 6})}
    tag = kogane._format_verify_tag("open_app", "notepad", "Notepad", snap)
    clean, infos = kogane._pop_verify_tags(f"Opened Notepad.{tag}")
    if clean != "Opened Notepad.":
        failures.append(f"tag must be fully stripped from the text: {clean!r}")
    if len(infos) != 1:
        failures.append(f"expected exactly one parsed VERIFY entry, got {infos}")
    else:
        kind, exe_hint, label, before, install_dir, exe_basename = infos[0]
        if (kind, exe_hint, label) != ("open_app", "notepad", "Notepad"):
            failures.append(f"unexpected parsed fields: {(kind, exe_hint, label)!r}")
        if before != snap:
            failures.append(f"snapshot did not round-trip: {before!r} != {snap!r}")
        if install_dir is not None or exe_basename is not None:
            failures.append(f"expected no install_dir/exe_basename for a plain "
                             f"alias launch, got {(install_dir, exe_basename)!r}")

    tag2 = kogane._format_verify_tag("open_url", None, None, snap)
    clean2, infos2 = kogane._pop_verify_tags(f"Did two things.{tag}{tag2}")
    if len(infos2) != 2:
        failures.append(f"a turn with two launches should parse two entries, got {infos2}")

    return (not failures, "; ".join(failures))


def test_launch_verifier_worker(kogane):
    """LaunchVerifier.run() re-snapshots and emits verified(bool, detail)
    — mocked here (no real sleep, no real win32gui) to check the wiring
    between _snapshot_state/_evaluate_launch and the emitted signal."""
    before = {"foreground": 100, "windows": frozenset({100, 200}), "pids": frozenset()}
    after = {"foreground": 100, "windows": frozenset({100, 200, 300}), "pids": frozenset()}
    orig_snapshot = kogane._snapshot_state
    kogane._snapshot_state = lambda exe_hint=None: after
    failures = []
    try:
        worker = kogane.LaunchVerifier(before, "open_url", None, delay_s=0)
        results = []
        worker.verified.connect(lambda ok, detail: results.append((ok, detail)))
        worker.run()
        if results != [(True, "new window")]:
            failures.append(f"expected a single confirmed emission, got {results}")
    finally:
        kogane._snapshot_state = orig_snapshot
    return (not failures, "; ".join(failures))


def test_launch_verification_run_tool_wiring(kogane):
    """open_app/open_url's success text carries a VERIFY tag that
    _run_tool pops into verify_out (and strips from the player-visible
    result) — the plumbing ask_groq's round loop relies on to eventually
    spin up a LaunchVerifier via KoganeWindow._start_launch_verification."""
    failures = []
    orig_startfile = kogane.os.startfile
    orig_webbrowser_open = kogane.webbrowser.open
    kogane.os.startfile = lambda target: None
    kogane.webbrowser.open = lambda url: True
    try:
        verify_out = []
        result = kogane._run_tool("open_app", {"name": "notepad"}, _noop, _noop,
                                   verify_out=verify_out)
        if "[VERIFY:" in result:
            failures.append(f"_run_tool must strip the VERIFY tag: {result!r}")
        if len(verify_out) != 1 or verify_out[0][0] != "open_app":
            failures.append(f"expected one open_app verify entry, got {verify_out}")

        verify_out2 = []
        result2 = kogane._run_tool("open_url", {"url": "https://example.com"}, _noop, _noop,
                                    verify_out=verify_out2)
        if "[VERIFY:" in result2:
            failures.append(f"_run_tool must strip the VERIFY tag: {result2!r}")
        if len(verify_out2) != 1 or verify_out2[0][0] != "open_url":
            failures.append(f"expected one open_url verify entry, got {verify_out2}")
    finally:
        kogane.os.startfile = orig_startfile
        kogane.webbrowser.open = orig_webbrowser_open
    return (not failures, "; ".join(failures))


def test_launch_verification_compose_email_wiring(kogane):
    """AUDIT (email launch): tool_compose_email's success path tags a
    VERIFY marker exactly like open_app/open_url, but nothing previously
    exercised that path end to end for email specifically — the reported
    bug ('compose_email claimed a draft but no app opened') is precisely
    the failure mode this wiring exists to catch, so it must be proven
    reachable for THIS tool, not just inferred from the shared code path.
    Confirms: (1) _run_tool("compose_email", ...) round-trips a "file"-
    kind verify entry the same as open_app/open_url; (2) when the OS
    launch call raises, the result is an honest failure with NO verify
    tag (nothing to verify — already known to have failed); (3) when
    os.startfile succeeds but no window/foreground change is later
    observed (the actual silent-failure repro — a broken mail handler
    that no-ops), _evaluate_launch on that snapshot pair correctly comes
    back False, which is what drives the corrective 'that doesn't look
    like it opened' status line."""
    failures = []
    orig_startfile = kogane.os.startfile
    try:
        kogane.os.startfile = lambda target: None
        verify_out = []
        result = kogane._run_tool(
            "compose_email",
            {"to": "real@example.com", "subject": "Hi", "body": "hello"},
            _noop, _noop, verify_out=verify_out)
        if "[VERIFY:" in result:
            failures.append(f"_run_tool must strip the VERIFY tag: {result!r}")
        if len(verify_out) != 1 or verify_out[0][0] != "file":
            failures.append(f"expected one 'file'-kind verify entry, got {verify_out}")
        elif result != kogane._MAIL_DRAFT_OPENING_MSG:
            failures.append(f"unexpected success wording: {result!r}")
        else:
            before = verify_out[0][3]
            no_change_after = dict(before)
            ok, detail = kogane._evaluate_launch(before, no_change_after, "file")
            if ok:
                failures.append("a silent no-op launch (identical before/after "
                                 f"snapshot) must verify False, got {(ok, detail)!r}")

        def _raise(target):
            raise OSError("no mail app associated with mailto:")
        kogane.os.startfile = _raise
        verify_out2 = []
        result2 = kogane._run_tool(
            "compose_email",
            {"to": "real@example.com", "subject": "Hi", "body": "hello"},
            _noop, _noop, verify_out=verify_out2)
        if verify_out2:
            failures.append(f"a raised launch exception must carry no VERIFY "
                             f"tag (already a known failure), got {verify_out2}")
        if "could not open" not in result2.lower():
            failures.append(f"expected an honest failure message, got {result2!r}")
    finally:
        kogane.os.startfile = orig_startfile
    return (not failures, "; ".join(failures))


def test_launch_verify_queued_connection(kogane):
    """REGRESSION (TWO REGRESSIONS ticket): on_verified is a plain
    closure, not a bound QObject method — PyQt5 can't infer its thread
    affinity, so without an explicit Qt.QueuedConnection the default
    AutoConnection falls back to DIRECT, running on_verified (including
    self._add_status, a widget mutation) on LaunchVerifier's own WORKER
    thread instead of the GUI thread (rule 4 violation) — silently
    producing no visible line at all, success OR failure, rather than
    crashing. A real QThread/QApplication event loop isn't available in
    this headless test harness (instantiating QApplication hangs here),
    so this is a source-level guard against the connection regressing."""
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    m = re.search(r"worker\.verified\.connect\(on_verified(.*?)\)", src)
    if m is None:
        return False, "could not find the worker.verified.connect(on_verified...) call"
    if "Qt.QueuedConnection" not in m.group(1):
        return False, ("worker.verified.connect(on_verified) must pass "
                        "Qt.QueuedConnection explicitly, or verify lines "
                        "(success AND failure) silently never render")
    return True, ""


def test_open_url_verify_tightening(kogane):
    """OPEN_URL VERIFY TIGHTENING: a bare foreground change no longer
    counts as verified for open_url unless the new foreground window is
    owned by a known browser process — evidence: an already-open browser
    (or any other window) regaining/stealing foreground without an actual
    navigation used to falsely verify=True."""
    failures = []
    base = {"foreground": 100, "windows": frozenset({100, 200}), "pids": frozenset(),
            "foreground_exe": "kogane.exe"}
    after_non_browser = {"foreground": 200, "windows": frozenset({100, 200}),
                          "pids": frozenset(), "foreground_exe": "explorer.exe"}
    ok, detail = kogane._evaluate_launch(base, after_non_browser, "open_url")
    if ok:
        failures.append(f"foreground change to a non-browser process must not "
                         f"verify, got {(ok, detail)!r}")

    after_browser = {"foreground": 200, "windows": frozenset({100, 200}),
                      "pids": frozenset(), "foreground_exe": "chrome.exe"}
    ok2, detail2 = kogane._evaluate_launch(base, after_browser, "open_url")
    if not ok2 or "chrome.exe" not in detail2:
        failures.append(f"foreground change to a browser process should verify "
                         f"with evidence in the detail, got {(ok2, detail2)!r}")

    return (not failures, "; ".join(failures))


def test_open_url_cold_start_retry(kogane):
    """COLD-START RETRY: the first check finding nothing must trigger
    exactly one relaunch of the SAME url + a second wait/check before
    conceding (evidence: an identical open_url request needed a THIRD
    try before a cold browser actually opened it) — proven with
    delay_s=0 and _snapshot_state faked to return 'nothing yet' twice,
    then 'browser opened' after the mocked relaunch."""
    failures = []
    before = {"foreground": 100, "windows": frozenset({100}), "pids": frozenset(),
              "foreground_exe": None}
    no_change = dict(before)
    opened = {"foreground": 100, "windows": frozenset({100, 300}), "pids": frozenset(),
              "foreground_exe": None}
    snapshot_calls = []
    def fake_snapshot(exe_hint=None):
        snapshot_calls.append(exe_hint)
        return no_change if len(snapshot_calls) <= 2 else opened
    orig_snapshot = kogane._snapshot_state
    orig_open = kogane.webbrowser.open
    opened_urls = []
    kogane.webbrowser.open = lambda url: opened_urls.append(url)
    kogane._snapshot_state = fake_snapshot
    try:
        worker = kogane.LaunchVerifier(before, "open_url", "https://example.com", delay_s=0)
        results = []
        worker.verified.connect(lambda ok, detail: results.append((ok, detail)))
        worker.run()
        if opened_urls != ["https://example.com"]:
            failures.append(f"expected exactly one relaunch of the same url, "
                             f"got {opened_urls}")
        if results != [(True, "new window")]:
            failures.append(f"expected the retry to eventually verify True, "
                             f"got {results}")
    finally:
        kogane._snapshot_state = orig_snapshot
        kogane.webbrowser.open = orig_open
    return (not failures, "; ".join(failures))


def test_provider_agnostic_error_copy(kogane):
    """PROVIDER-AGNOSTIC ERROR COPY: error strings must name whichever
    provider actually served/failed the turn, from config — never a
    hardcoded 'Groq' (the reported bug: rate-limit copy said 'Groq'
    while CHAT_PROVIDER was 'openrouter'). Exercises _rate_limit_message
    and _user_facing_error's 401/404/5xx branches directly against a
    forced 'openrouter' turn, then confirms a 'groq' turn still says
    Groq (vision always does, per VISION_MODEL's own comment)."""
    failures = []
    orig_facts = dict(kogane._LAST_TURN_FACTS)
    try:
        kogane._LAST_TURN_FACTS["provider_used"] = "openrouter"

        exc = kogane._RateLimitError(wait_s=90, limit_type="TPM", fallback_failed=True)
        msg = kogane._rate_limit_message(exc)
        if "OpenRouter" not in msg or "Groq" in msg:
            failures.append(f"rate-limit copy should name OpenRouter, not Groq: {msg!r}")

        class _Fake404(Exception):
            pass
        e404 = _Fake404()
        e404.status_code = 404
        e404.body = {"error": {"code": "model_not_found",
                                "message": f"model `{kogane.CHAT_MODEL}` does not exist"}}
        msg2 = kogane._user_facing_error(e404)
        if "OpenRouter" not in msg2 or "Groq" in msg2:
            failures.append(f"model-gone copy for CHAT_MODEL should name OpenRouter: {msg2!r}")

        class _Fake401(Exception):
            pass
        e401 = _Fake401()
        e401.status_code = 401
        msg3 = kogane._user_facing_error(e401)
        if "OPENROUTER_API_KEY" not in msg3:
            failures.append(f"401 copy should name OPENROUTER_API_KEY, got {msg3!r}")

        class _Fake503(Exception):
            pass
        e503 = _Fake503()
        e503.status_code = 503
        msg4 = kogane._user_facing_error(e503)
        if "OpenRouter" not in msg4:
            failures.append(f"5xx copy should name OpenRouter, got {msg4!r}")

        kogane._LAST_TURN_FACTS["provider_used"] = "groq"
        msg5 = kogane._rate_limit_message(exc)
        if "Groq" not in msg5:
            failures.append(f"a groq-served turn should still say Groq, got {msg5!r}")
    finally:
        kogane._LAST_TURN_FACTS.clear()
        kogane._LAST_TURN_FACTS.update(orig_facts)
    return (not failures, "; ".join(failures))


def test_launch_verifier_launcher_poll(kogane):
    """FORTNITE PROCESS-VERIFICATION ticket, FIX 3: a launcher-brokered
    target (Epic/Steam) polls repeatedly instead of the single 1.5s/
    one-retry check every other kind uses, ending the moment
    install_dir/exe_basename evidence appears, and emits `starting`
    exactly once (not re-fired every iteration) the first time a
    launcher-broker process (EpicGamesLauncher.exe et al.) is seen."""
    failures = []
    before = {"foreground": 100, "windows": frozenset({100}), "pids": frozenset()}
    no_change = dict(before)
    matched = {"foreground": 100, "windows": frozenset({100}), "pids": frozenset({999})}

    snapshot_calls = []
    def fake_snapshot(exe_hint=None, install_dir=None, exe_basename=None):
        snapshot_calls.append((exe_hint, install_dir, exe_basename))
        # First 2 checks: nothing yet. 3rd check: the real game process
        # shows up under InstallLocation.
        return no_change if len(snapshot_calls) < 3 else matched

    broker_calls = []
    def fake_broker_running():
        broker_calls.append(True)
        # EpicGamesLauncher.exe is "running" for the first poll only.
        return len(broker_calls) == 1

    orig_snapshot = kogane._snapshot_state
    orig_broker = kogane._matching_pids_any_broker
    orig_interval = kogane._LAUNCHER_POLL_INTERVAL_S
    orig_window = kogane._LAUNCHER_POLL_WINDOW_S
    kogane._snapshot_state = fake_snapshot
    kogane._matching_pids_any_broker = fake_broker_running
    kogane._LAUNCHER_POLL_INTERVAL_S = 0.001
    kogane._LAUNCHER_POLL_WINDOW_S = 0.05
    try:
        worker = kogane.LaunchVerifier(
            before, "open_app",
            "com.epicgames.launcher://apps/Fortnite?action=launch&silent=true",
            install_dir=r"D:\Fortnite\Fortnite",
            exe_basename="FortniteLauncher.exe")
        if not worker._launcher_brokered:
            failures.append("expected an Epic deep-link target to classify as "
                             "launcher-brokered")

        starting_events = []
        verified_events = []
        worker.starting.connect(lambda detail: starting_events.append(detail))
        worker.verified.connect(lambda ok, detail: verified_events.append((ok, detail)))
        worker.run()

        if verified_events != [(True, "new process")]:
            failures.append(f"expected the poll to eventually verify True once the "
                             f"game process appears, got {verified_events}")
        if len(starting_events) != 1:
            failures.append(f"expected exactly one 'starting' signal (deduped, "
                             f"not re-fired every iteration), got {starting_events}")
        if len(snapshot_calls) != 3:
            failures.append(f"expected the loop to stop polling the moment "
                             f"evidence appeared (3 checks), got "
                             f"{len(snapshot_calls)}: {snapshot_calls}")
        elif snapshot_calls[0] != (
                "com.epicgames.launcher://apps/Fortnite?action=launch&silent=true",
                r"D:\Fortnite\Fortnite", "FortniteLauncher.exe"):
            failures.append(f"expected install_dir/exe_basename threaded through "
                             f"to every snapshot call, got {snapshot_calls[0]}")
    finally:
        kogane._snapshot_state = orig_snapshot
        kogane._matching_pids_any_broker = orig_broker
        kogane._LAUNCHER_POLL_INTERVAL_S = orig_interval
        kogane._LAUNCHER_POLL_WINDOW_S = orig_window
    return (not failures, "; ".join(failures))


def test_launch_verification(kogane):
    checks = [
        ("evaluate-launch-decision", test_evaluate_launch_decision(kogane)),
        ("verify-tag-roundtrip", test_verify_tag_roundtrip(kogane)),
        ("launch-verifier-worker", test_launch_verifier_worker(kogane)),
        ("run-tool-wiring", test_launch_verification_run_tool_wiring(kogane)),
        ("compose-email-wiring", test_launch_verification_compose_email_wiring(kogane)),
        ("verified-signal-uses-queued-connection", test_launch_verify_queued_connection(kogane)),
        ("open-url-verify-tightening (browser-process foreground)",
         test_open_url_verify_tightening(kogane)),
        ("open-url-cold-start-retry", test_open_url_cold_start_retry(kogane)),
        ("launcher-brokered poll (Epic/Steam long window, starting signal)",
         test_launch_verifier_launcher_poll(kogane)),
        ("provider-agnostic-error-copy", test_provider_agnostic_error_copy(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def test_stop_generation(kogane):
    checks = [
        ("stream-cancel-flag", test_stream_cancel_flag(kogane)),
        ("finalize-interrupted-reply", test_finalize_interrupted_reply(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 31: composer draft preservation (F1) ─────────────────────────
def test_composer_draft_persistence(kogane):
    """F1's actual persistence mechanism: composer_draft is a plain
    db_get_setting/db_set_setting round-trip, the same one every other
    durable setting (calendar_provider, etc.) already relies on — 'still
    restored after a restart' is exactly this: a fresh read of the same
    DB file, nothing carried over in memory. GUI-level interaction
    (typing, the actual Ctrl+Space keypress, restore-on-summon) isn't
    exercised here — this suite never instantiates QApplication."""
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_draft_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    try:
        key = kogane.KoganeWindow._COMPOSER_DRAFT_KEY
        if key != "composer_draft":
            failures.append(f"draft setting key should be 'composer_draft', got {key!r}")

        if kogane.db_get_setting(key, "") != "":
            failures.append("a fresh DB should have no draft yet")

        kogane.db_set_setting(key, "half a mess")
        restored = kogane.db_get_setting(key, "")
        if restored != "half a mess":
            failures.append(f"draft should survive a fresh read (simulated restart): "
                             f"{restored!r}")

        kogane.db_set_setting(key, "")
        if kogane.db_get_setting(key, "") != "":
            failures.append("clearing the draft (send/new conversation) should leave it empty")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


# ── section 32: voice input (Whisper Turbo hold-to-talk) ─────────────────
class _FakeInputStream:
    """Mocks sounddevice.InputStream: records start/stop/close calls and
    exposes the callback it was constructed with so a test can feed it
    fake audio frames directly, exactly like PortAudio's own internal
    thread would."""
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.callback = kwargs.get("callback")
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class _FakeSoundDeviceModule:
    def __init__(self, stream_cls=_FakeInputStream):
        self.RawInputStream = stream_cls


def test_voice_recorder(kogane):
    failures = []
    orig_sd = kogane._sounddevice
    try:
        kogane._sounddevice = _FakeSoundDeviceModule()
        rec = kogane._VoiceRecorder()
        rec.start()
        if not rec._stream.started:
            failures.append("start() should start the underlying InputStream")
        if rec._stream.kwargs.get("samplerate") != kogane.VOICE_SAMPLE_RATE:
            failures.append(f"expected samplerate={kogane.VOICE_SAMPLE_RATE}, "
                             f"got {rec._stream.kwargs.get('samplerate')!r}")
        if rec._stream.kwargs.get("channels") != 1:
            failures.append("expected mono (channels=1)")

        stream_ref = rec._stream   # stop_and_write_wav clears rec._stream to None
        stream_ref.callback(b"\x01\x02\x03\x04", 2, None, None)
        stream_ref.callback(b"\x05\x06", 1, None, None)
        path = rec.stop_and_write_wav()
        if not stream_ref.stopped or not stream_ref.closed:
            failures.append("stop_and_write_wav should stop AND close the stream")
        if path is None or not os.path.exists(path):
            failures.append(f"expected a written wav path, got {path!r}")
        else:
            with kogane.wave.open(path, "rb") as wf:
                data = wf.readframes(wf.getnframes())
                params_ok = (wf.getnchannels() == 1 and wf.getsampwidth() == 2
                             and wf.getframerate() == kogane.VOICE_SAMPLE_RATE)
            if data != b"\x01\x02\x03\x04\x05\x06":
                failures.append(f"wav contents mismatch: {data!r}")
            if not params_ok:
                failures.append("wav should be 16-bit mono at VOICE_SAMPLE_RATE")
            os.remove(path)

        rec2 = kogane._VoiceRecorder()
        rec2.start()
        path2 = rec2.stop_and_write_wav()
        if path2 is not None:
            failures.append(f"no frames captured should return None, got {path2!r}")

        kogane._sounddevice = None
        rec3 = kogane._VoiceRecorder()
        try:
            rec3.start()
            failures.append("start() should raise when sounddevice is unavailable")
        except RuntimeError:
            pass
    finally:
        kogane._sounddevice = orig_sd
    return (not failures, "; ".join(failures))


class _FakeTranscription:
    def __init__(self, text):
        self.text = text


class _FakeAudioTranscriptions:
    def __init__(self, result):
        self._result = result   # a str, or an Exception to raise
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self._result, Exception):
            raise self._result
        return _FakeTranscription(self._result)


class _FakeGroqClientForVoice:
    def __init__(self, result):
        self.audio = type("A", (), {})()
        self.audio.transcriptions = _FakeAudioTranscriptions(result)


def test_transcribe_voice_clip(kogane):
    failures = []
    orig_client = kogane.groq_client
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_voice_")
    wav_path = os.path.join(tmp_dir, "clip.wav")
    kogane._write_wav_mono16(wav_path, b"\x00\x01" * 100)
    try:
        fake = _FakeGroqClientForVoice("  remind me to stretch  ")
        kogane.groq_client = fake
        text = kogane._transcribe_voice_clip(wav_path)
        if text != "remind me to stretch":
            failures.append(f"expected a stripped transcript, got {text!r}")
        call = fake.audio.transcriptions.calls[0]
        if call.get("model") != kogane.WHISPER_MODEL:
            failures.append(f"expected model={kogane.WHISPER_MODEL!r}, got {call.get('model')!r}")
    finally:
        kogane.groq_client = orig_client
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_voice_transcribe_error_message(kogane):
    failures = []
    msg = kogane._voice_transcribe_error_message(
        _FakeRateLimitError(wait="3m0s", limit_type="TPD"))
    expected = ("I've used up today's voice transcription allowance. "
                "It frees up in about 3 minutes.")
    if msg != expected:
        failures.append(f"unexpected rate-limit copy: {msg!r}")
    msg2 = kogane._voice_transcribe_error_message(ValueError("network blip"))
    if msg2 != "I couldn't transcribe that — try again?":
        failures.append(f"unexpected generic-failure copy: {msg2!r}")
    return (not failures, "; ".join(failures))


def test_voice_transcribe_worker(kogane):
    failures = []
    orig_client = kogane.groq_client
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_voice_worker_")
    wav_path = os.path.join(tmp_dir, "clip.wav")
    kogane._write_wav_mono16(wav_path, b"\x00\x01" * 50)
    try:
        kogane.groq_client = _FakeGroqClientForVoice("play burna boy")
        worker = kogane._VoiceTranscribeWorker(wav_path)
        results, errors = [], []
        worker.transcribed.connect(results.append)
        worker.error.connect(errors.append)
        worker.run()
        if results != ["play burna boy"] or errors:
            failures.append(f"expected a clean transcribed signal, "
                             f"got results={results} errors={errors}")

        kogane.groq_client = _FakeGroqClientForVoice(_FakeRateLimitError())
        worker2 = kogane._VoiceTranscribeWorker(wav_path)
        results2, errors2 = [], []
        worker2.transcribed.connect(results2.append)
        worker2.error.connect(errors2.append)
        worker2.run()
        if results2 or len(errors2) != 1 or "voice transcription allowance" not in errors2[0]:
            failures.append(f"expected an honest rate-limit error signal, "
                             f"got results={results2} errors={errors2}")
    finally:
        kogane.groq_client = orig_client
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


class _FakeVoiceInput:
    def __init__(self, initial=""):
        self._text = initial
        self.focused = False

    def toPlainText(self):
        return self._text

    def setPlainText(self, t):
        self._text = t

    def moveCursor(self, *_a):
        pass

    def setFocus(self):
        self.focused = True

    def setPlaceholderText(self, _t):
        pass


def test_on_voice_transcribed(kogane):
    failures = []

    class _Harness:
        def __init__(self, initial_text=""):
            self._input = _FakeVoiceInput(initial_text)
            self.statuses = []

        def _update_send_enabled(self):
            pass

        def _add_status(self, text, persist=True, animate=True):
            self.statuses.append(text)

        _on_voice_transcribed = kogane.KoganeWindow._on_voice_transcribed

    h = _Harness()
    h._on_voice_transcribed("play burna boy")
    if h._input.toPlainText() != "play burna boy":
        failures.append(f"expected the transcript in an empty composer, "
                         f"got {h._input.toPlainText()!r}")
    if not h._input.focused:
        failures.append("composer should be refocused after a transcript lands")

    h2 = _Harness("remind me to")
    h2._on_voice_transcribed("call mom")
    if h2._input.toPlainText() != "remind me to call mom":
        failures.append(f"expected the transcript appended to an existing draft, "
                         f"got {h2._input.toPlainText()!r}")

    h3 = _Harness()
    h3._on_voice_transcribed("   ")
    if h3._input.toPlainText() != "":
        failures.append("a blank transcript must never touch the composer")
    if not h3.statuses or "didn't catch anything" not in h3.statuses[0]:
        failures.append(f"expected an honest empty-transcript status, got {h3.statuses}")

    return (not failures, "; ".join(failures))


def test_voice_hotkey_wiring(kogane):
    """Source-level guard (this suite never instantiates QApplication, so
    the actual RegisterHotKey/WM_HOTKEY path can't run live here — see
    test_launch_verify_queued_connection for the same pattern): the
    native hotkey registers Ctrl+Shift+V as id 3 and routes it to
    _trigger_voice_sig, and the keyboard-hook fallback wires the same
    signal to HOTKEY_VOICE."""
    failures = []
    if kogane.HOTKEY_VOICE != "ctrl+shift+v":
        failures.append(f"expected HOTKEY_VOICE='ctrl+shift+v', got {kogane.HOTKEY_VOICE!r}")
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    if "RegisterHotKey(None, 3, _MOD_CONTROL | _MOD_SHIFT | _MOD_NOREPEAT, _VK_V)" not in src:
        failures.append("expected a native RegisterHotKey registration for "
                         "Ctrl+Shift+V as id 3")
    if not re.search(r"elif msg\.wParam == 3:\s*\n\s*window\._trigger_voice_sig\.emit\(\)", src):
        failures.append("expected wParam==3 to route to _trigger_voice_sig.emit()")
    if ("keyboard.add_hotkey(HOTKEY_VOICE, lambda: window._trigger_voice_sig.emit())"
            not in src):
        failures.append("expected the keyboard-hook fallback to also wire HOTKEY_VOICE")
    return (not failures, "; ".join(failures))


def test_voice_autostop_session_guard(kogane):
    """REGRESSION: two quick voice commands within VOICE_MAX_SECONDS of
    each other used to be able to cross-contaminate — session 1's
    QTimer.singleShot 30s auto-stop is still pending when session 1
    ends early (chord released), and if session 2 starts before that
    stale timer fires, it used to see self._voice_recording==True (now
    describing session 2) and cut session 2 off early, silently losing
    audio. _voice_autostop_fire must ignore a session_id that doesn't
    match the CURRENT session."""
    failures = []

    class _FakeGlyph:
        def show(self): pass
        def hide(self): pass

    class _StubRecorder:
        def __init__(self):
            self.stopped = False

        def stop_and_write_wav(self):
            self.stopped = True
            return None   # no wav -> _stop_voice_recording returns before transcribing

    class _StubTimer:
        def stop(self): pass

    class _Harness:
        def __init__(self):
            self._voice_recording = False
            self._voice_recorder = None
            self._voice_session_id = 0
            self._voice_poll_timer = _StubTimer()
            self._mic_glyph = _FakeGlyph()
            self._input = _FakeVoiceInput()
            self.fired_transcriptions = []

        def _fire_voice_transcription(self, wav_path):
            self.fired_transcriptions.append(wav_path)

        _voice_autostop_fire = kogane.KoganeWindow._voice_autostop_fire
        _stop_voice_recording = kogane.KoganeWindow._stop_voice_recording

    h = _Harness()
    h._voice_session_id = 1
    h._voice_recording = True
    h._voice_recorder = _StubRecorder()
    h._stop_voice_recording()   # session 1 ends early (chord released)
    if h._voice_recording:
        failures.append("stop_voice_recording should clear _voice_recording")

    h._voice_session_id = 2   # session 2 starts (as _on_trigger_voice would do)
    h._voice_recording = True
    rec2 = _StubRecorder()
    h._voice_recorder = rec2
    h._voice_autostop_fire(1)   # session 1's STALE timer fires late
    if not h._voice_recording:
        failures.append("a stale autostop timer from a finished session must not "
                         "stop a LATER, unrelated session")
    if rec2.stopped:
        failures.append("session 2's recorder must never be touched by "
                         "session 1's stale timer")

    h._voice_autostop_fire(2)   # session 2's OWN timer fires
    if h._voice_recording:
        failures.append("the CURRENT session's own autostop timer should stop it")
    if not rec2.stopped:
        failures.append("the current session's recorder should actually be stopped")

    return (not failures, "; ".join(failures))


def test_voice_input(kogane):
    checks = [
        ("wav writer round-trip", test_write_wav_mono16(kogane)),
        ("recorder (start/callback/stop, no-frames, no-sounddevice)", test_voice_recorder(kogane)),
        ("transcription call shape", test_transcribe_voice_clip(kogane)),
        ("honest error copy", test_voice_transcribe_error_message(kogane)),
        ("background worker signals", test_voice_transcribe_worker(kogane)),
        ("composer landing (append/replace/blank)", test_on_voice_transcribed(kogane)),
        ("hotkey wiring (native + fallback)", test_voice_hotkey_wiring(kogane)),
        ("autostop session guard (no cross-session cutoff)",
         test_voice_autostop_session_guard(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 33: SPOTIFY NO-DEVICE RECOVERY ──────────────────────────────
class _FakeSpotifyAPI:
    """Scripted stand-in for kogane._spotify_api. `devices` is the device
    list GET /me/player/devices returns; `dead_device_ids` makes a play
    call against that specific device_id 404 (simulating a device Spotify
    still LISTS — sometimes even flagged is_active — but that's actually
    gone), so a test can prove recovery picks a DIFFERENT device rather
    than retrying the same dead one. `devices_after_gets`/`real_devices`
    simulate a device appearing partway through (or never, within) the
    launch+poll window: the Nth-and-later GET /devices call returns
    real_devices instead of the (empty) `devices` list."""
    def __init__(self, devices=None, dead_device_ids=None,
                 devices_after_gets=None, real_devices=None):
        self.calls = []
        self.devices = devices if devices is not None else []
        self.dead_device_ids = dead_device_ids or set()
        self.devices_after_gets = devices_after_gets
        self.real_devices = real_devices or []
        self.get_device_count = 0
        self.play_calls = []
        self.transfer_calls = []
        # PLAY VERIFIER (COMPOUND HONESTY ticket, FIX B): tool_play_music
        # now polls GET /me/player after a successful play PUT before
        # ever calling the outcome CONFIRMED — this fake mirrors a real
        # Spotify account by echoing back whatever the last successful
        # play call actually requested, so every existing play_music
        # fixture confirms exactly like the real API would, with no
        # per-test wiring of its own.
        self._last_play_body = None

    def __call__(self, method, path, token, params=None, json_body=None, timeout=8):
        self.calls.append((method, path, json_body))
        if path == "/search":
            return 200, {"tracks": {"items": [{
                "id": "track1", "name": "Wait For U",
                "artists": [{"name": "Tems"}], "album": {"id": "album1"},
                "popularity": 90,
            }]}}
        if path == "/me/player/devices":
            self.get_device_count += 1
            if (self.devices_after_gets is not None
                    and self.get_device_count >= self.devices_after_gets):
                return 200, {"devices": list(self.real_devices)}
            return 200, {"devices": list(self.devices)}
        if path == "/me/player" and method == "GET":
            body = self._last_play_body
            if not body:
                return 200, {"is_playing": False}
            if "uris" in body:
                return 200, {"is_playing": True, "item": {"uri": body["uris"][0]}}
            if "offset" in body:
                return 200, {"is_playing": True, "item": {"uri": body["offset"]["uri"]}}
            if "context_uri" in body:
                return 200, {"is_playing": True, "context": {"uri": body["context_uri"]}}
            return 200, {"is_playing": False}
        if path == "/me/player" and method == "PUT":
            self.transfer_calls.append((json_body or {}).get("device_ids"))
            return 204, {}
        if path == "/me/player/play" and method == "PUT":
            device_id = (params or {}).get("device_id")
            self.play_calls.append(device_id)
            if device_id in self.dead_device_ids:
                return 404, {"error": {"message": "Device not found"}}
            self._last_play_body = json_body
            return 204, {}
        return 200, {}


def _patch_spotify_env(kogane, fake_api):
    """Common patch set for every play_music test below: a fake client
    id (so tool_play_music doesn't short-circuit to the unconfigured
    fallback), a fake user token (skip real PKCE/OAuth), the scripted
    API, no real sleeping, and open_app calls recorded instead of
    actually launching anything. Returns a restore() callable."""
    orig_getenv = kogane.os.getenv
    orig_token = kogane._spotify_user_token
    orig_api = kogane._spotify_api
    orig_sleep = kogane._time.sleep
    orig_open_app = kogane.tool_open_app
    open_calls = []
    sleep_calls = []
    kogane.os.getenv = (lambda k, d="":
                         "fake-client-id" if k == "SPOTIFY_CLIENT_ID" else orig_getenv(k, d))
    kogane._spotify_user_token = lambda status_cb=None: "fake-token"
    kogane._spotify_api = fake_api
    kogane._time.sleep = lambda s: sleep_calls.append(s)
    kogane.tool_open_app = lambda name: open_calls.append(name) or f"{kogane._OK_PREFIX}Opened."

    def restore():
        kogane.os.getenv = orig_getenv
        kogane._spotify_user_token = orig_token
        kogane._spotify_api = orig_api
        kogane._time.sleep = orig_sleep
        kogane.tool_open_app = orig_open_app

    return open_calls, sleep_calls, restore


def test_spotify_404_excludes_stale_device(kogane):
    """AUDIT B2 finding: on a 404, the old recovery re-ran
    _spotify_ensure_active_device with no exclusion — a device Spotify's
    API still lists as is_active (but whose client is actually gone) got
    picked AGAIN, so the 'retry' just repeated the same failing call
    against the same dead device (the reported bug: 'no retry-after-
    open'). Two devices are listed here: 'stale1' (is_active, always
    404s) and 'fresh2' (not active, works). The fix must exclude stale1
    on the retry and land on fresh2."""
    failures = []
    fake = _FakeSpotifyAPI(
        devices=[{"id": "stale1", "is_active": True, "name": "Old Session"},
                 {"id": "fresh2", "is_active": False, "name": "Desktop"}],
        dead_device_ids={"stale1"})
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("tems", "track")
        expected = f"{kogane._OK_PREFIX}Now playing 'Wait For U' by Tems."
        if result != expected:
            failures.append(f"expected a confirmed play after excluding the stale "
                             f"device, got {result!r}")
        if fake.play_calls != ["stale1", "fresh2"]:
            failures.append(f"expected exactly two play attempts (stale then the "
                             f"excluded-aware retry landing on fresh2), got {fake.play_calls}")
        if open_calls:
            failures.append(f"a device was already listed — Spotify must not be "
                             f"relaunched, got {open_calls}")
        if fake.transfer_calls != [["fresh2"]]:
            failures.append(f"expected exactly one transfer, to fresh2, got {fake.transfer_calls}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_spotify_device_appears_during_launch_poll(kogane):
    """VERIFY scenario: Spotify fully quit -> 'play tems' -> no device at
    all -> launch Spotify -> poll every 2s -> a device appears partway
    through (well within the 10s/5-poll budget) -> transfer + play
    succeeds. Must launch Spotify exactly once and never exceed 5 polls
    (5 x 2s = 10s, the ticket's explicit budget)."""
    failures = []
    fake = _FakeSpotifyAPI(devices=[], devices_after_gets=3,
                            real_devices=[{"id": "d1", "is_active": False}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("tems", "track")
        expected = f"{kogane._OK_PREFIX}Now playing 'Wait For U' by Tems."
        if result != expected:
            failures.append(f"expected a clean confirmed-play bubble, got {result!r}")
        if open_calls != ["spotify"]:
            failures.append(f"expected exactly one Spotify launch, got {open_calls}")
        poll_sleeps = [s for s in sleep_calls if s == 2]
        if len(poll_sleeps) > 5 or any(
                s not in (2, 1.0, kogane._SPOTIFY_VERIFY_DELAY_S) for s in sleep_calls):
            failures.append(f"expected only 2s polling sleeps (at most 5, a 10s "
                             f"budget) plus the post-transfer settle sleep and the "
                             f"play verifier's own brief poll, got {sleep_calls}")
        if fake.transfer_calls != [["d1"]]:
            failures.append(f"expected a transfer to the newly-appeared device, "
                             f"got {fake.transfer_calls}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_spotify_no_device_ever_honest_timeout(kogane):
    """No device ever appears, even after the full launch+10s-poll
    budget — the DISPLAY-channel copy must be the exact honest sentence
    (never a raw HTTP status code, never a claim that anything is
    playing), and the poll must stop at 5 attempts, not spin forever."""
    failures = []
    fake = _FakeSpotifyAPI(devices=[])   # never populated
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("tems", "track")
        if result != kogane._SPOTIFY_NO_DEVICE_MSG:
            failures.append(f"expected the exact honest timeout copy, got {result!r}")
        if result.startswith(kogane._OK_PREFIX):
            failures.append("a timeout must never be OK-marked")
        if re.search(r"\breturned \d{3}\b", result):
            failures.append(f"a raw HTTP status code must never reach the bubble: {result!r}")
        if open_calls != ["spotify"]:
            failures.append(f"expected exactly one Spotify launch attempt, got {open_calls}")
        if sleep_calls != [2, 2, 2, 2, 2]:
            failures.append(f"expected exactly 5 x 2s polls (10s budget), got {sleep_calls}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_spotify_play_it_retry_after_spotify_now_running(kogane):
    """Ticket item 4: 'play it' after the first attempt already launched
    Spotify (first turn timed out honestly, no device registered in
    time) — by the SECOND tool_play_music call Spotify is genuinely
    running, so the device shows up on the very FIRST devices GET, no
    launch/poll needed at all. Modeled as two independent calls (a fresh
    fake API for the second, since it's really a distinct HTTP session)
    rather than turn-history special-casing — the general fix already
    makes the retry itself cheap and correct."""
    failures = []
    fake1 = _FakeSpotifyAPI(devices=[])   # first attempt: nothing ever appears
    open_calls1, sleep_calls1, restore1 = _patch_spotify_env(kogane, fake1)
    try:
        first = kogane.tool_play_music("tems", "track")
        if first != kogane._SPOTIFY_NO_DEVICE_MSG:
            failures.append(f"expected the first attempt's honest timeout, got {first!r}")
    finally:
        restore1()

    fake2 = _FakeSpotifyAPI(devices=[{"id": "d1", "is_active": False}])
    open_calls2, sleep_calls2, restore2 = _patch_spotify_env(kogane, fake2)
    try:
        second = kogane.tool_play_music("tems", "track")
        expected = f"{kogane._OK_PREFIX}Now playing 'Wait For U' by Tems."
        if second != expected:
            failures.append(f"expected the retry to succeed now that Spotify is "
                             f"running, got {second!r}")
        if open_calls2:
            failures.append(f"Spotify is already running — must not be relaunched, "
                             f"got {open_calls2}")
        if any(s == 2 for s in sleep_calls2):
            failures.append(f"a device present on the first GET needs no polling, "
                             f"got sleeps {sleep_calls2}")
    finally:
        restore2()
    return (not failures, "; ".join(failures))


def test_spotify_ensure_active_device_exclusion(kogane):
    """Focused unit check on _spotify_ensure_active_device itself: passing
    exclude_device_id filters that device out of consideration even when
    it's the only one Spotify's API lists (falls through to the launch
    path instead of just handing it straight back)."""
    failures = []
    fake = _FakeSpotifyAPI(devices=[{"id": "only1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        got = kogane._spotify_ensure_active_device("fake-token", exclude_device_id="only1")
        if got is not None:
            failures.append(f"the excluded device must never be returned, got {got!r}")
        if open_calls != ["spotify"]:
            failures.append(f"exclusion leaving zero devices should fall through to "
                             f"the launch path, got {open_calls}")

        got2 = kogane._spotify_ensure_active_device("fake-token")
        if got2 != "only1":
            failures.append(f"without exclusion the same device should resolve normally, "
                             f"got {got2!r}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_spotify_no_device_recovery(kogane):
    checks = [
        ("404 excludes the stale device on retry", test_spotify_404_excludes_stale_device(kogane)),
        ("device appears mid-poll after launch (VERIFY scenario)",
         test_spotify_device_appears_during_launch_poll(kogane)),
        ("no device ever -> honest timeout, never raw/shouty text",
         test_spotify_no_device_ever_honest_timeout(kogane)),
        ("'play it' retry succeeds once Spotify is actually running",
         test_spotify_play_it_retry_after_spotify_now_running(kogane)),
        ("_spotify_ensure_active_device exclusion", test_spotify_ensure_active_device_exclusion(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── section 34: MUSIC — result validation, OK-strip, queue support ─────
class _FakeSpotifyMusicAPI:
    """Scripted stand-in for kogane._spotify_api, tailored for ARTIST
    VALIDATION + QUEUE SUPPORT tests. track_results/artist_results are
    what a plain /search returns for type=track/type=artist (Spotify's
    own relevance order — track_results[0] can be a WRONG-artist result,
    exactly like the reported bug); top_tracks maps artist_id -> its
    top-tracks list; queue_fail_ids makes a queue POST for that track id
    404. Distinguishes track vs artist search by the `type` param,
    unlike the simpler _FakeSpotifyAPI used by the no-device tests."""
    def __init__(self, track_results=None, artist_results=None,
                 top_tracks=None, queue_fail_ids=None, devices=None,
                 recently_played=None, album_results=None):
        self.calls = []
        self.track_results = track_results or []
        self.artist_results = artist_results or []
        self.album_results = album_results or []
        self.top_tracks = top_tracks or {}
        self.queue_fail_ids = queue_fail_ids or set()
        self.devices = devices if devices is not None else [{"id": "dev1", "is_active": True}]
        self.recently_played = recently_played or []
        self.queue_posts = []
        self.transfer_calls = []
        # PLAY VERIFIER (COMPOUND HONESTY ticket, FIX B) — see the
        # identical note on _FakeSpotifyAPI above.
        self._last_play_body = None

    def __call__(self, method, path, token, params=None, json_body=None, timeout=8):
        self.calls.append((method, path, params, json_body))
        if path == "/search":
            ptype = (params or {}).get("type")
            if ptype == "artist":
                return 200, {"artists": {"items": list(self.artist_results)}}
            if ptype == "album":
                return 200, {"albums": {"items": list(self.album_results)}}
            return 200, {"tracks": {"items": list(self.track_results)}}
        if path.startswith("/artists/") and path.endswith("/top-tracks"):
            artist_id = path.split("/")[2]
            return 200, {"tracks": list(self.top_tracks.get(artist_id, []))}
        if path == "/me/player/recently-played":
            return 200, {"items": list(self.recently_played)}
        if path == "/me/player/devices":
            return 200, {"devices": list(self.devices)}
        if path == "/me/player" and method == "GET":
            body = self._last_play_body
            if not body:
                return 200, {"is_playing": False}
            if "uris" in body:
                return 200, {"is_playing": True, "item": {"uri": body["uris"][0]}}
            if "offset" in body:
                return 200, {"is_playing": True, "item": {"uri": body["offset"]["uri"]}}
            if "context_uri" in body:
                return 200, {"is_playing": True, "context": {"uri": body["context_uri"]}}
            return 200, {"is_playing": False}
        if path == "/me/player" and method == "PUT":
            self.transfer_calls.append((json_body or {}).get("device_ids"))
            return 204, {}
        if path == "/me/player/play" and method == "PUT":
            self._last_play_body = json_body
            return 204, {}
        if path == "/me/player/queue" and method == "POST":
            track_id = (params or {}).get("uri", "").replace("spotify:track:", "")
            self.queue_posts.append(track_id)
            if track_id in self.queue_fail_ids:
                return 404, {"error": {"message": "Device not found"}}
            return 204, {}
        return 200, {}


def test_ok_strip_fastpath_source_guard(kogane):
    """OK-STRIP REGRESSION: every fastpath dispatcher that calls a tool
    directly (bypassing _run_tool's own strip) must strip _OK_PREFIX
    itself before the result reaches a bubble/status line — the reported
    bug: 'Play Asake on Spotify' displayed a raw 'OK: ' prefix, because
    _dispatch_play_music_fastpath passed tool_play_music's raw result
    straight into _finalize_turn_reply. Audited across every other
    fastpath dispatcher sharing the identical bypass-_run_tool shape. A
    real QThread/QApplication event loop isn't available in this
    headless harness (see test_launch_verify_queued_connection's own
    note), so this is a source-level guard, like that test."""
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    failures = []

    def _method_body(name):
        m = re.search(rf"    def {name}\(self.*?\n(?=    def |\Z)", src, re.DOTALL)
        if m is None:
            failures.append(f"could not locate {name} in kogane.py")
            return ""
        return m.group(0)

    for name in ("_dispatch_play_music_fastpath", "_dispatch_site_search_fastpath",
                 "_dispatch_latest_video_fastpath", "_dispatch_refresh_apps_fastpath"):
        body = _method_body(name)
        if body and "_finalize_turn_reply(_strip_ok(result)" not in body:
            failures.append(f"{name} must strip _OK_PREFIX before _finalize_turn_reply")

    media_body = _method_body("_on_media_fastpath_reply")
    if media_body and "_add_status(_strip_ok(result))" not in media_body:
        failures.append("_on_media_fastpath_reply must strip _OK_PREFIX before _add_status")

    return (not failures, "; ".join(failures))


def test_artist_validation_prefers_artist_search(kogane):
    """The exact reported bug: 'Play Asake' must never play 'HIM' by
    Shallipopi. track_results[0] IS that exact wrong result — a short,
    bare query must resolve via the artist search first and never even
    need to fall back to the (wrong) track candidate."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        track_results=[{"id": "wrong1", "name": "HIM", "artists": [{"name": "Shallipopi"}],
                        "album": {"id": "wrongalbum"}, "popularity": 95}],
        artist_results=[{"id": "artist_asake", "name": "Asake"}],
        top_tracks={"artist_asake": [{"id": "realtrack1", "name": "Lonely At The Top",
                                       "artists": [{"name": "Asake"}], "album": {"id": "albX"}}]})
    orig_api = kogane._spotify_api
    kogane._spotify_api = fake
    try:
        item = kogane._spotify_resolve_track("Asake", "tok")
        if item is None or item["name"] != "Lonely At The Top" or item["artist"] != "Asake":
            failures.append(f"expected the validated Asake top track, got {item}")
    finally:
        kogane._spotify_api = orig_api
    return (not failures, "; ".join(failures))


def test_artist_validation_skips_nonmatching_track_candidates(kogane):
    """No artist-search hit at all — falls back to the track candidate
    list, but must SKIP every non-matching entry (wrong1, wrong2) for
    the first one whose artist actually fuzzy-matches the query, never
    just taking Spotify's own #1 relevance result blind."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        track_results=[
            {"id": "wrong1", "name": "HIM", "artists": [{"name": "Shallipopi"}],
             "album": {"id": "a1"}, "popularity": 95},
            {"id": "wrong2", "name": "Unrelated", "artists": [{"name": "Random Artist"}],
             "album": {"id": "a2"}, "popularity": 80},
            {"id": "right1", "name": "Terminator", "artists": [{"name": "Asake"}],
             "album": {"id": "a3"}, "popularity": 70},
        ],
        artist_results=[])
    orig_api = kogane._spotify_api
    kogane._spotify_api = fake
    try:
        item = kogane._spotify_resolve_track("Asake", "tok")
        if item is None or item["name"] != "Terminator" or item["artist"] != "Asake":
            failures.append(f"expected the skip-to-match track, got {item}")
    finally:
        kogane._spotify_api = orig_api
    return (not failures, "; ".join(failures))


def test_artist_validation_honest_miss(kogane):
    """Nothing matches via artist OR track search — an honest miss, NEVER
    a silent fallback to whatever Spotify's relevance ranking guessed."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        track_results=[{"id": "wrong1", "name": "HIM", "artists": [{"name": "Shallipopi"}],
                        "album": {"id": "a1"}, "popularity": 95}],
        artist_results=[])
    orig_api = kogane._spotify_api
    kogane._spotify_api = fake
    try:
        item = kogane._spotify_resolve_track("Nonexistentxyz", "tok")
        if item is not None:
            failures.append(f"expected None (honest miss), got {item}")
    finally:
        kogane._spotify_api = orig_api
    return (not failures, "; ".join(failures))


def test_artist_validation_preserves_genuine_song_titles(kogane):
    """A query WITH explicit track phrasing ('by <name>', 'cover', ...)
    must NEVER be routed through the artist-first gate, regardless of
    word count — and a long, clearly-not-an-artist-name query is also
    excluded by word count alone. (A short 1-3 word song title with no
    such marker, e.g. 'blinding lights', IS indistinguishable from a
    short artist name by this heuristic and DOES take the artist-first
    path — a known, accepted trade-off: _spotify_resolve_track's own
    fallback chain still reaches a normal validated track search when
    the artist search doesn't confidently match, so this never breaks a
    real song lookup, just costs one extra search call.)"""
    failures = []
    if kogane._looks_like_artist_query("location by khalid"):
        failures.append("'by <name>' phrasing must disqualify the artist-first gate")
    if kogane._looks_like_artist_query("cover of yesterday"):
        failures.append("'cover' phrasing must disqualify the artist-first gate")
    if kogane._looks_like_artist_query("a whole entire long song title here"):
        failures.append("a long, clearly-not-an-artist-name query must not gate")
    return (not failures, "; ".join(failures))


def test_play_music_artist_validation_end_to_end(kogane):
    """End-to-end through tool_play_music itself, with the EXACT reported
    phrasing ('Asake on Spotify' — the trailing filler that was ALSO
    corrupting search relevance) — must resolve to the real, validated
    Asake track, and the display text (after _strip_ok, same as every
    fastpath dispatcher now does) must carry no OK-marker."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        track_results=[{"id": "wrong1", "name": "HIM", "artists": [{"name": "Shallipopi"}],
                        "album": {"id": "wrongalbum"}, "popularity": 95}],
        artist_results=[{"id": "artist_asake", "name": "Asake"}],
        top_tracks={"artist_asake": [{"id": "realtrack1", "name": "Lonely At The Top",
                                       "artists": [{"name": "Asake"}], "album": {"id": "albX"}}]},
        devices=[{"id": "dev1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("Asake on Spotify", "track")
        expected = f"{kogane._OK_PREFIX}Now playing 'Lonely At The Top' by Asake."
        if result != expected:
            failures.append(f"expected the validated Asake track to play, got {result!r}")
        clean = kogane._strip_ok(result)
        if clean.startswith("OK:") or clean.startswith(kogane._OK_PREFIX):
            failures.append(f"stripped display text must not carry the marker: {clean!r}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_queue_single_track(kogane):
    """'queue free mind by tems' — a genuine song+artist phrase resolves
    via the SAME validated search play uses (no artist-first gate needed,
    4 words + 'by'), one queue POST, exact confirmed-success wording."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        track_results=[{"id": "fm1", "name": "Free Mind", "artists": [{"name": "Tems"}],
                        "album": {"id": "a1"}, "popularity": 90}],
        artist_results=[],
        devices=[{"id": "dev1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("free mind by tems", "track", action="queue")
        expected = f"{kogane._OK_PREFIX}Queued 'Free Mind' by Tems, up next."
        if result != expected:
            failures.append(f"expected a confirmed single queue, got {result!r}")
        if fake.queue_posts != ["fm1"]:
            failures.append(f"expected exactly one queue POST for fm1, got {fake.queue_posts}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_queue_multiple_artist_top_tracks(kogane):
    """'queue three asake songs' -> query='asake', count=3 — an artist's
    top 3 tracks, one POST each, all three listed in the reply."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        artist_results=[{"id": "artist_asake", "name": "Asake"}],
        top_tracks={"artist_asake": [
            {"id": "t1", "name": "Organise", "artists": [{"name": "Asake"}], "album": {"id": "a1"}},
            {"id": "t2", "name": "Terminator", "artists": [{"name": "Asake"}], "album": {"id": "a2"}},
            {"id": "t3", "name": "Sungba", "artists": [{"name": "Asake"}], "album": {"id": "a3"}},
        ]},
        devices=[{"id": "dev1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("asake", "track", action="queue", count=3)
        if not result.startswith(kogane._OK_PREFIX) or "Queued 3 tracks" not in result:
            failures.append(f"expected 3 tracks queued and listed, got {result!r}")
        for name in ("Organise", "Terminator", "Sungba"):
            if name not in result:
                failures.append(f"expected {name!r} listed in the queue result: {result!r}")
        if fake.queue_posts != ["t1", "t2", "t3"]:
            failures.append(f"expected exactly 3 queue POSTs in order, got {fake.queue_posts}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_queue_count_capped_at_five(kogane):
    """A single call must never queue more than 5, even if more are
    available and a larger count was requested/passed through."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        artist_results=[{"id": "artist_asake", "name": "Asake"}],
        top_tracks={"artist_asake": [
            {"id": f"t{i}", "name": f"Song {i}", "artists": [{"name": "Asake"}],
             "album": {"id": f"a{i}"}} for i in range(1, 8)]},
        devices=[{"id": "dev1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        kogane.tool_play_music("asake", "track", action="queue", count=10)
        if len(fake.queue_posts) != 5:
            failures.append(f"a single call must never queue more than 5, "
                             f"got {len(fake.queue_posts)}: {fake.queue_posts}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_queue_404_honest_failure(kogane):
    """Every queue POST 404s (no working device) — honest failure text,
    never OK-marked, matching the play path's own no-device wording."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        track_results=[{"id": "fm1", "name": "Free Mind", "artists": [{"name": "Tems"}],
                        "album": {"id": "a1"}, "popularity": 90}],
        artist_results=[],
        queue_fail_ids={"fm1"},
        devices=[{"id": "dev1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("free mind by tems", "track", action="queue")
        if result != kogane._SPOTIFY_NO_DEVICE_MSG:
            failures.append(f"expected the honest no-device failure text, got {result!r}")
        if result.startswith(kogane._OK_PREFIX):
            failures.append("a failed queue post must never be OK-marked")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_queue_honest_miss_no_match(kogane):
    failures = []
    fake = _FakeSpotifyMusicAPI(track_results=[], artist_results=[])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("totallynotarealartistxyz", "track", action="queue")
        expected = "Couldn't find 'totallynotarealartistxyz' on Spotify."
        if result != expected:
            failures.append(f"expected honest miss, got {result!r}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_queue_per_turn_cap_across_calls(kogane):
    """Per-turn cap extends beyond a single call: separate play_music
    (action='queue') tool calls in the SAME turn share ONE budget of 5
    total queue posts — a second call's count is clamped to whatever's
    left, and a third call once the budget is exhausted is rejected
    outright without even reaching _run_tool. play_music's own once-
    per-turn PLAY cap must never block or be blocked by any of this."""
    kogane.conversation_history.clear()
    calls = []

    def fake_run_tool(name, args, status_cb, reminder_cb, user_message="", files_out=None, **_kw):
        calls.append(dict(args))
        n = int(args.get("count", 1))
        if n == 1:
            return f"{kogane._OK_PREFIX}Queued 'Song 1' by Asake, up next."
        names = "; ".join(f"'Song {i}' by Asake" for i in range(1, n + 1))
        return f"{kogane._OK_PREFIX}Queued {n} tracks: {names}."

    orig_run_tool, orig_client = kogane._run_tool, kogane.groq_client
    kogane._run_tool = fake_run_tool
    args1_json = json.dumps({"query": "asake", "action": "queue", "count": 3})
    args2_json = json.dumps({"query": "burna boy", "action": "queue", "count": 4})
    args3_json = json.dumps({"query": "wizkid", "action": "queue", "count": 1})
    round1 = [
        toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="play", arguments=args1_json)),
        toolcall_chunk(_FakeToolCallDelta(1, id="call_2", name="play", arguments=args2_json)),
        toolcall_chunk(_FakeToolCallDelta(2, id="call_3", name="play", arguments=args3_json)),
        finish_chunk("tool_calls"),
    ]
    round2 = [text_chunk("Queued them up."), finish_chunk("stop")]
    kogane.groq_client = FakeGroqClient([round1, round2])
    try:
        kogane.ask_groq("queue a bunch of stuff", "queue a bunch of stuff", _noop, _noop)
        if len(calls) != 2:
            return False, f"expected exactly 2 _run_tool calls (third rejected pre-dispatch), got {calls}"
        if calls[0]["count"] != 3:
            return False, f"first call should queue its full requested 3, got {calls[0]}"
        if calls[1]["count"] != 2:
            return False, (f"second call must be clamped to the 2 remaining in the "
                            f"5-per-turn budget (3 already used), got {calls[1]}")
        return True, ""
    finally:
        kogane._run_tool, kogane.groq_client = orig_run_tool, orig_client
        kogane.conversation_history.clear()


def test_music_gate_keywords(kogane):
    """Gate keywords for QUEUE SUPPORT phrasing that no prior keyword in
    the music group would have caught on their own."""
    failures = []
    for text in ("queue some asake", "play it next", "up next: burna boy",
                 "add this to the queue"):
        names = kogane._match_gated_tool_names(text)
        if "play" not in names:
            failures.append(f"{text!r} should gate in play, got {names}")
    return (not failures, "; ".join(failures))


def test_vague_music_reference_parsing_table(kogane):
    """G3 VAGUE-PHRASE LIST: routes to reference resolution, never a
    literal Spotify query. Each positive case's explicit subject (if
    any) is what's left after stripping the trigger phrase; a fully
    vague case (no subject) resolves from MUSIC context instead."""
    failures = []
    positive = [
        ("another one", None),
        ("play another one", None),
        ("one more", None),
        ("next one", None),
        ("different one", None),
        ("something else", None),
        ("other song", None),
        ("more of this", None),
        ("more of them", None),
        ("more of him", None),
        ("more of her", None),
        ("another earl seatshirt song", "earl seatshirt"),
        ("another Asake track", "Asake"),
    ]
    for text, expected_subject in positive:
        is_vague, subject = kogane._parse_vague_music_reference(text)
        if not is_vague:
            failures.append(f"{text!r}: expected this to be detected as vague")
        if subject != expected_subject:
            failures.append(f"{text!r}: expected subject={expected_subject!r}, got {subject!r}")

    negative = ["play asake", "terminator by asake", "play something", "queue burna boy"]
    for text in negative:
        is_vague, _ = kogane._parse_vague_music_reference(text)
        if is_vague:
            failures.append(f"{text!r}: must NOT be treated as a vague reference")
    return (not failures, "; ".join(failures))


def test_vague_music_reference_resolves_and_excludes_current_track(kogane):
    """REFERENCE RESOLUTION (data-level): 'another one' while 'Terminator
    by Asake' is playing must resolve to Asake via MUSIC context, fetch
    Asake's top tracks, and EXCLUDE Terminator (the currently-playing
    track) from the candidates — a DIFFERENT Asake track plays, never a
    replay of what's already on."""
    import io, contextlib
    failures = []
    orig_music_state = kogane._rt_music_state
    fake = _FakeSpotifyMusicAPI(
        artist_results=[{"id": "artist_asake", "name": "Asake"}],
        top_tracks={"artist_asake": [
            {"id": "t_term", "name": "Terminator", "artists": [{"name": "Asake"}], "album": {"id": "a1"}},
            {"id": "t_sungba", "name": "Sungba", "artists": [{"name": "Asake"}], "album": {"id": "a2"}},
        ]},
        devices=[{"id": "dev1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        kogane._rt_music_state = "Terminator by Asake"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = kogane.tool_play_music("another one", "track")
        expected = f"{kogane._OK_PREFIX}Now playing 'Sungba' by Asake."
        if result != expected:
            failures.append(f"expected the OTHER Asake track (Sungba), got {result!r}")
        if "resolved 'another one' -> artist='Asake' excluding current track" not in buf.getvalue():
            failures.append(f"expected the reference-resolution log line, got {buf.getvalue()!r}")
    finally:
        kogane._rt_music_state = orig_music_state
        restore()
    return (not failures, "; ".join(failures))


def test_vague_music_reference_with_named_artist_typo(kogane):
    """'another earl seatshirt song' (typo intact) must resolve to the
    REAL artist via typo-tolerant matching (ratio ~0.97, well clear of
    the 0.75 cutoff), never search the literal misspelled phrase."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        artist_results=[{"id": "artist_earl", "name": "Earl Sweatshirt"}],
        top_tracks={"artist_earl": [
            {"id": "t1", "name": "Chum", "artists": [{"name": "Earl Sweatshirt"}], "album": {"id": "a1"}}]},
        devices=[{"id": "dev1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("another earl seatshirt song", "track")
        expected = f"{kogane._OK_PREFIX}Now playing 'Chum' by Earl Sweatshirt."
        if result != expected:
            failures.append(f"expected the typo-tolerant Earl Sweatshirt match, got {result!r}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_vague_music_reference_rejects_unrelated_artist(kogane):
    """ARTIST VALIDATION (again): if the resolved artist name doesn't
    validate against ANY real Spotify artist search result, this must
    be an honest miss — never a silent substitution (the reported 'Earl
    Sweatshirt' -> 'Tyler, The Creator' bug, reproduced here directly)."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        artist_results=[{"id": "artist_tyler", "name": "Tyler, The Creator"}],
        devices=[{"id": "dev1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("another earl seatshirt song", "track")
        if "Tyler" in result:
            failures.append(f"an unrelated artist must never be substituted, got {result!r}")
        expected = "Couldn't find an artist matching 'earl seatshirt' on Spotify."
        if result != expected:
            failures.append(f"expected an honest miss, got {result!r}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_artist_kind_validation_rejects_nonmatching_result(kogane):
    """G3 ARTIST VALIDATION AUDIT: a direct kind='artist' play request
    used to trust Spotify's single top result with ZERO verification —
    the root cause of 'earl seatshirt' -> 'Tyler, The Creator'. A
    non-matching result must now be rejected even for a plain artist
    play, not just the vague-reference path."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        artist_results=[{"id": "artist_tyler", "name": "Tyler, The Creator"}],
        devices=[{"id": "dev1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("earl seatshirt", "artist")
        if "Tyler" in result:
            failures.append(f"an unrelated artist must never be substituted, got {result!r}")
        if result != "Couldn't find 'earl seatshirt' on Spotify.":
            failures.append(f"expected an honest miss, got {result!r}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_artist_kind_display_no_quoted_track_slot(kogane):
    """DISPLAY FIELD FIX: kind='artist' must read 'Now playing <artist>.'
    with NO quotes — a quoted artist name in the track-name slot is
    exactly the reported 'Now playing 'Tyler, The Creator'.' confusion."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        artist_results=[{"id": "artist_asake", "name": "Asake"}],
        devices=[{"id": "dev1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("asake", "artist")
        expected = f"{kogane._OK_PREFIX}Now playing Asake."
        if result != expected:
            failures.append(f"expected the unquoted artist template, got {result!r}")
        if "'Asake'" in result:
            failures.append(f"an artist name must never be quoted like a track title: {result!r}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_letter_spaced_artist_name_shape(kogane):
    """G4: 'E L U C I D' / 'e.l.u.c.i.d' is a name stylized letter-by-
    letter — splitting on whitespace alone counts 6 separate "words" and
    misses the artist-name shape entirely, which is the reported bug
    ('E L U C I D' fell through the 1-3-word gate and searched as a raw
    track query instead of resolving as an artist)."""
    failures = []
    for text in ("E L U C I D", "e l u c i d", "e.l.u.c.i.d"):
        if not kogane._is_letter_spaced_name(text):
            failures.append(f"{text!r}: expected to be detected as letter-spaced")
        if not kogane._looks_like_artist_query(text):
            failures.append(f"{text!r}: expected to look like an artist query")
    for text in ("Asake", "Earl Sweatshirt", "terminator by asake"):
        if kogane._is_letter_spaced_name(text):
            failures.append(f"{text!r}: must NOT be detected as letter-spaced")
    return (not failures, "; ".join(failures))


def test_normalized_artist_matching(kogane):
    """G4 NORMALIZED ARTIST MATCHING: 'elucid', 'E L U C I D', and
    'e.l.u.c.i.d' must all normalize to the same key and fuzzy-match each
    other — the OLD space-preserving normalization scored 'elucid' vs
    'E L U C I D' at only ~0.71 similarity (below cutoff) and rejected
    the correct hit even though Spotify's own search had already
    returned it (a whitespace-only difference, not a cutoff problem)."""
    failures = []
    keys = [kogane._normalize_artist_key(s) for s in
            ("elucid", "E L U C I D", "e.l.u.c.i.d", "ELUCID")]
    if len(set(keys)) != 1:
        failures.append(f"expected identical normalized keys, got {keys}")
    if not kogane._artist_fuzzy_match("E L U C I D", ["elucid"]):
        failures.append("'E L U C I D' must fuzzy-match artist name 'elucid'")
    if not kogane._artist_fuzzy_match("elucid", ["E L U C I D"]):
        failures.append("'elucid' must fuzzy-match artist name 'E L U C I D'")
    return (not failures, "; ".join(failures))


def test_letter_spaced_artist_end_to_end(kogane):
    """G4 END-TO-END: 'E L U C I D' typed as a play request must resolve
    via the artist search path (validated, not a blind top-1 track
    guess) and play the real artist's top track — never fall through to
    a raw text track search for the literal spaced-out string."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        artist_results=[{"id": "artist_elucid", "name": "Elucid"}],
        top_tracks={"artist_elucid": [
            {"id": "t1", "name": "Betting Underdogs", "artists": [{"name": "Elucid"}],
             "album": {"id": "a1"}}]},
        devices=[{"id": "dev1", "is_active": True}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("E L U C I D", "track")
        expected = f"{kogane._OK_PREFIX}Now playing 'Betting Underdogs' by Elucid."
        if result != expected:
            failures.append(f"expected the validated Elucid top track, got {result!r}")
    finally:
        restore()
    return (not failures, "; ".join(failures))


def test_play_music_recent_downgrade_honest_wording(kogane):
    """NEVER SILENT FALLBACK (G4, superseded by the RELATIVE MUSIC
    REFERENCES ticket's item 4): a RELATIVE reference ("play another
    one") with NO MUSIC context to resolve against used to degrade to
    kind='recent' and silently substitute an unrelated recently-played
    artist — that's exactly what item 4 forbids now: an honest "nothing
    is playing" beats a labeled-but-still-unrelated substitution. A
    genuinely blank query (the model itself passing kind='album',
    query='') is a DIFFERENT, unapologetic case — 'Playing more X...'
    with no caveat, untouched by this ticket."""
    failures = []
    fake = _FakeSpotifyMusicAPI(
        recently_played=[{"track": {"artists": [{"id": "art1", "name": "Burna Boy"}]}}] * 3,
        devices=[{"id": "dev1", "is_active": True}])
    orig_load_token = kogane._load_spotify_user_token
    kogane._load_spotify_user_token = lambda: {"scope": "user-read-recently-played"}
    orig_music_state = kogane._rt_music_state
    kogane._rt_music_state = None
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake)
    try:
        result = kogane.tool_play_music("play another one", "track")
        expected = "Nothing's playing right now — what do you want to hear?"
        if result != expected:
            failures.append(f"expected the honest no-context failure, got {result!r}")
        if result.startswith(kogane._OK_PREFIX):
            failures.append(f"an unresolvable relative reference must never be "
                             f"OK-marked: {result!r}")
        if "Burna Boy" in result:
            failures.append(f"must never silently substitute an unrelated "
                             f"recently-played artist: {result!r}")

        result2 = kogane.tool_play_music("", "album")
        expected2 = f"{kogane._OK_PREFIX}Playing more Burna Boy from your recent listening."
        if result2 != expected2:
            failures.append(f"expected the plain, unapologetic wording for a "
                             f"genuinely blank ask, got {result2!r}")
    finally:
        kogane._load_spotify_user_token = orig_load_token
        kogane._rt_music_state = orig_music_state
        restore()
    return (not failures, "; ".join(failures))


def test_parse_music_intent_table(kogane):
    """FAST-PATH BYPASSES KIND FORCING ticket, item 2: ONE PARSER, BOTH
    PATHS. parse_music_intent(text) -> {kind, query, artist_hint} is the
    single source of truth for kind detection — the reported bug was the
    fast path hardcoding kind='track' regardless of cue words ("play
    davidos latest album" played a single track, never an album)."""
    failures = []
    cases = [
        ("play davidos latest album", "album", "davido"),
        ("play davido's latest album", "album", "davido"),
        ("play davido's new album", "album", "davido"),
        ("play davido's newest album", "album", "davido"),
        ("play album by davido", "album", "davido"),
        ("play the latest album by davido", "album", "davido"),
        ("play the album Timeless", "album", "Timeless"),
        ("play asakes most popular song", "top_track", "asake"),
        ("play most popular song by asake", "top_track", "asake"),
        ("play biggest song by tems", "top_track", "tems"),
        ("play top track by burna boy", "top_track", "burna boy"),
        ("play davido", "track", "davido"),
        ("play wait for u by tems", "track", None),
        ("play chill vibes playlist", "playlist", "chill vibes"),
        ("play playlist called workout mix", "playlist", "workout mix"),
    ]
    for text, expected_kind, expected_query in cases:
        parsed = kogane.parse_music_intent(text)
        if parsed["kind"] != expected_kind:
            failures.append(f"{text!r}: expected kind={expected_kind!r}, "
                             f"got {parsed['kind']!r}")
        if expected_query is not None and parsed["query"] != expected_query:
            failures.append(f"{text!r}: expected query={expected_query!r}, "
                             f"got {parsed['query']!r}")

    # COMPOUND ISOLATION: the model path hands the WHOLE turn's raw text
    # (which may carry a second intent) — the music clause must still be
    # isolated correctly, re-anchoring on the LAST 'play '.
    compound = kogane.parse_music_intent(
        "set a reminder for 10 minutes to drink water, and also play davidos latest album")
    if compound["kind"] != "album" or compound["query"] != "davido":
        failures.append(f"compound isolation failed: {compound}")

    if len(cases) < 14:
        failures.append("expected >=14 phrasings in the table")
    return (not failures, "; ".join(failures))


def test_relative_music_reference_table(kogane):
    """RELATIVE MUSIC REFERENCES ticket, items 1+2: "another"/"one more"/
    "next one"/"another song"/"more of (this|them|him|her)"/"something
    else" resolve from the MUSIC runtime line (or an explicitly-named
    artist in the phrase) to kind='top_track' — reported bug: "play
    another" with Kendrick Lamar playing degraded to the recently-played
    fallback instead of resolving another Kendrick track."""
    failures = []
    orig_state = kogane._rt_music_state
    try:
        kogane._rt_music_state = "HUMBLE. by Kendrick Lamar"
        with_context = [
            ("play another", "top_track", "Kendrick Lamar"),
            ("another", "top_track", "Kendrick Lamar"),
            ("play one more", "top_track", "Kendrick Lamar"),
            ("play next one", "top_track", "Kendrick Lamar"),
            ("play different one", "top_track", "Kendrick Lamar"),
            ("play something else", "top_track", "Kendrick Lamar"),
            ("play more of this", "top_track", "Kendrick Lamar"),
            ("play more of them", "top_track", "Kendrick Lamar"),
            ("play more of him", "top_track", "Kendrick Lamar"),
            ("play another song", "top_track", "Kendrick Lamar"),
            ("play another kendrick song", "top_track", "kendrick"),
        ]
        for text, expected_kind, expected_query in with_context:
            parsed = kogane.parse_music_intent(text)
            if parsed["kind"] != expected_kind or parsed["query"] != expected_query:
                failures.append(f"{text!r}: expected kind={expected_kind!r} "
                                 f"query={expected_query!r}, got {parsed}")
        if len(with_context) < 10:
            failures.append("expected >=10 relative-reference phrasings")

        # NEVER SILENTLY SUBSTITUTE (item 4): with nothing playing, a
        # relative reference must NOT resolve to a fabricated artist —
        # parse_music_intent falls through to the plain default (no
        # network access to check anyway), leaving tool_play_music's own
        # honest-failure path (already tested directly) as the backstop.
        kogane._rt_music_state = None
        parsed_no_context = kogane.parse_music_intent("play another")
        if parsed_no_context["kind"] == "top_track":
            failures.append(f"no MUSIC context — must never fabricate an artist: "
                             f"{parsed_no_context}")
    finally:
        kogane._rt_music_state = orig_state
    return (not failures, "; ".join(failures))


def test_relative_music_reference_filler_stripping(kogane):
    """RELATIVE MUSIC REFERENCES ticket, item 2: filler words (another|
    more|some|any|song|songs|track|tracks|the|a|please|play) never reach
    the Spotify query — "another kendrick song" -> artist query
    "kendrick", never the full phrase."""
    failures = []
    orig_state = kogane._rt_music_state
    try:
        kogane._rt_music_state = None   # force the "named in request" path
        cases = [
            ("play another kendrick song", "kendrick"),
            ("play one more burna track", "burna"),
            ("play another tems song", "tems"),
        ]
        for text, expected in cases:
            parsed = kogane.parse_music_intent(text)
            if parsed["query"] != expected:
                failures.append(f"{text!r}: expected filler-stripped query "
                                 f"{expected!r}, got {parsed['query']!r}")
            for filler in ("another", "song", "track", "please", "play"):
                if filler in parsed["query"].split():
                    failures.append(f"{text!r}: filler word {filler!r} leaked "
                                     f"into query {parsed['query']!r}")
    finally:
        kogane._rt_music_state = orig_state
    return (not failures, "; ".join(failures))


def test_partial_artist_name_matching_table(kogane):
    """RELATIVE MUSIC REFERENCES ticket, item 3: a bare first name/
    partial artist name must resolve via the SAME normalized-key
    matching already built for the app index / E L U C I D — "kendrick"
    -> Kendrick Lamar, "burna" -> Burna Boy, "tems" -> Tems. Spotify's
    raw search relevance already ranks the famous match first in every
    live-checked case; this locks that in against a scripted API where
    other same-prefix candidates are ALSO present, so a regression in
    the selection logic (not just the network response) would be caught."""
    failures = []
    cases = [
        ("kendrick", "Kendrick Lamar",
         [{"id": "a1", "name": "Kendrick Lamar"}, {"id": "a2", "name": "Drake"},
          {"id": "a3", "name": "Kendrick P."}, {"id": "a4", "name": "Anna Kendrick"}]),
        ("burna", "Burna Boy",
         [{"id": "b1", "name": "Burna Boy"}, {"id": "b2", "name": "Davido"},
          {"id": "b3", "name": "Burna Bandz & Tallup Twinz"}]),
        ("tems", "Tems",
         [{"id": "c1", "name": "Tems"}, {"id": "c2", "name": "Wizkid"},
          {"id": "c3", "name": "Temper City"}]),
    ]
    orig_api = kogane._spotify_api
    try:
        for query, expected_name, artist_results in cases:
            kogane._spotify_api = _FakeSpotifyMusicAPI(artist_results=artist_results)
            item = kogane._spotify_search_item(query, "artist", "tok")
            if item is None or item["name"] != expected_name:
                failures.append(f"{query!r}: expected artist search to resolve "
                                 f"{expected_name!r}, got {item}")
            if not kogane._artist_fuzzy_match(query, [expected_name], cutoff=0.75):
                failures.append(f"{query!r} must fuzzy-match {expected_name!r} "
                                 f"(prefix/contained-in check)")
    finally:
        kogane._spotify_api = orig_api
    return (not failures, "; ".join(failures))


def test_music_intent_called_from_both_paths(kogane):
    """FAST-PATH BYPASSES KIND FORCING ticket, item 2: neither path may
    set kind independently — both the fast-path dispatcher and the model
    tool path (_run_tool) must go through parse_music_intent. The fast
    path is a KoganeWindow method with heavy GUI-thread side effects, so
    (like the existing OK-strip source guard) its body is checked at the
    source level; the model path is exercised for real via _run_tool."""
    failures = []
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()

    m = re.search(r"    def _dispatch_play_music_fastpath\(self.*?\n(?=    def |\Z)",
                   src, re.DOTALL)
    if m is None or "parse_music_intent(text)" not in m.group(0):
        failures.append("_dispatch_play_music_fastpath must call parse_music_intent(text)")

    m2 = re.search(r"    elif name == \"play\":.*?\n(?=    elif name ==|\Z)",
                    src, re.DOTALL)
    if m2 is None or "parse_music_intent(user_message)" not in m2.group(0):
        failures.append("_run_tool's play branch must call "
                         "parse_music_intent(user_message)")

    # Behavioral check on the model path: the model itself picks
    # kind='track' (its own, wrong, guess) but the player's own text
    # carries an unambiguous album cue — parse_music_intent must win.
    captured = []
    orig_play = kogane.tool_play_music
    kogane.tool_play_music = (
        lambda query, kind="track", status_cb=None, action="play", count=1:
            captured.append((query, kind)) or f"{kogane._OK_PREFIX}Now playing the album."
    )
    try:
        kogane._run_tool(
            "play", {"query": "davidos latest album", "kind": "track"},
            _noop, _noop, user_message="play davidos latest album")
    finally:
        kogane.tool_play_music = orig_play
    if captured != [("davido", "album")]:
        failures.append(f"model path must be overridden by parse_music_intent for an "
                         f"unambiguous album cue, got {captured}")

    # A query with NO cue at all keeps the model's own kind/query — this
    # is what preserves vague-reference/blank-query/'recent' handling,
    # which depends on what the model itself decided to send.
    captured2 = []
    kogane.tool_play_music = (
        lambda query, kind="track", status_cb=None, action="play", count=1:
            captured2.append((query, kind)) or f"{kogane._OK_PREFIX}ok"
    )
    try:
        kogane._run_tool(
            "play", {"query": "", "kind": "recent"},
            _noop, _noop, user_message="play something")
    finally:
        kogane.tool_play_music = orig_play
    if captured2 != [("", "recent")]:
        failures.append(f"a query with no album/top_track/playlist cue must keep the "
                         f"model's own kind/query untouched, got {captured2}")
    return (not failures, "; ".join(failures))


def test_music_kind_result_mismatch_guard(kogane):
    """FAST-PATH BYPASSES KIND FORCING ticket, item 3: kind=album but no
    album exists must never silently hand back a track dressed as the
    requested album — it must say so honestly, then genuinely substitute
    the artist's latest track (a real, separate lookup)."""
    failures = []
    fake_no_album = _FakeSpotifyMusicAPI(
        album_results=[],   # no album at all
        track_results=[{"id": "t1", "name": "Terminator", "artists": [{"name": "Asake"}],
                        "album": {"id": "a1"}}])
    open_calls, sleep_calls, restore = _patch_spotify_env(kogane, fake_no_album)
    try:
        result = kogane.tool_play_music("asake", "album")
        expected = (f"{kogane._OK_PREFIX}I couldn't find an album by Asake — playing "
                    f"their latest track instead. Now playing 'Terminator' by Asake.")
        if result != expected:
            failures.append(f"expected the honest album-miss fallback wording, "
                             f"got {result!r}")
    finally:
        restore()

    fake_no_album_no_track = _FakeSpotifyMusicAPI(album_results=[], track_results=[])
    open_calls2, sleep_calls2, restore2 = _patch_spotify_env(kogane, fake_no_album_no_track)
    try:
        result2 = kogane.tool_play_music("zzqorbliflorp", "album")
        if result2.startswith(kogane._OK_PREFIX):
            failures.append(f"neither an album nor a track exists — must be an honest "
                             f"miss, not OK-marked: {result2!r}")
        if "album or artist matching" not in result2:
            failures.append(f"expected the honest no-album-no-track wording, got {result2!r}")
    finally:
        restore2()

    fake_album_found = _FakeSpotifyMusicAPI(
        album_results=[{"id": "alb1", "name": "Timeless", "artists": [{"name": "Davido"}],
                        "release_date": "2023-11-17", "release_date_precision": "day"}])
    open_calls3, sleep_calls3, restore3 = _patch_spotify_env(kogane, fake_album_found)
    try:
        result3 = kogane.tool_play_music("davido", "album")
        expected3 = (f"{kogane._OK_PREFIX}Now playing the album 'Timeless' (2023) "
                     f"by Davido.")
        if result3 != expected3:
            failures.append(f"an album that DOES exist must play normally with no "
                             f"fallback wording, got {result3!r}")
    finally:
        restore3()
    return (not failures, "; ".join(failures))


def test_music_result_validation(kogane):
    checks = [
        ("parse_music_intent table (>=14 phrasings)", test_parse_music_intent_table(kogane)),
        ("relative music reference table (>=10 phrasings)",
         test_relative_music_reference_table(kogane)),
        ("relative music reference filler stripping",
         test_relative_music_reference_filler_stripping(kogane)),
        ("partial artist name matching table (kendrick/burna/tems)",
         test_partial_artist_name_matching_table(kogane)),
        ("music intent called from both paths (fast + model)",
         test_music_intent_called_from_both_paths(kogane)),
        ("kind/result mismatch guard (album miss -> honest track fallback)",
         test_music_kind_result_mismatch_guard(kogane)),
        ("OK-strip fastpath source guard", test_ok_strip_fastpath_source_guard(kogane)),
        ("artist validation prefers artist search (the exact reported bug)",
         test_artist_validation_prefers_artist_search(kogane)),
        ("artist validation skips non-matching track candidates",
         test_artist_validation_skips_nonmatching_track_candidates(kogane)),
        ("artist validation honest miss", test_artist_validation_honest_miss(kogane)),
        ("artist-query heuristic preserves genuine song-title phrasing",
         test_artist_validation_preserves_genuine_song_titles(kogane)),
        ("play_music end-to-end (validated artist + clean display text)",
         test_play_music_artist_validation_end_to_end(kogane)),
        ("queue: single track", test_queue_single_track(kogane)),
        ("queue: multiple artist top-tracks", test_queue_multiple_artist_top_tracks(kogane)),
        ("queue: per-call count capped at 5", test_queue_count_capped_at_five(kogane)),
        ("queue: honest 404 failure", test_queue_404_honest_failure(kogane)),
        ("queue: honest miss (no match at all)", test_queue_honest_miss_no_match(kogane)),
        ("queue: per-turn cap shared across calls", test_queue_per_turn_cap_across_calls(kogane)),
        ("RUNBOOK 5.1: music fabrication guard replaces self-contradictory reply",
         test_music_fabrication_guard_replaces_reply(kogane)),
        ("compound-path audit: open_url fabrication guard replaces unverified claim",
         test_open_url_fabrication_guard_replaces_reply(kogane)),
        ("music gate keywords (queue phrasing)", test_music_gate_keywords(kogane)),
        ("G3 vague-phrase reference parsing table",
         test_vague_music_reference_parsing_table(kogane)),
        ("G3 vague reference resolves via MUSIC context, excludes current track",
         test_vague_music_reference_resolves_and_excludes_current_track(kogane)),
        ("G3 vague reference with named artist (typo-tolerant)",
         test_vague_music_reference_with_named_artist_typo(kogane)),
        ("G3 vague reference rejects an unrelated artist (Tyler/Earl repro)",
         test_vague_music_reference_rejects_unrelated_artist(kogane)),
        ("G3 kind='artist' rejects a non-matching search result",
         test_artist_kind_validation_rejects_nonmatching_result(kogane)),
        ("G3 kind='artist' display has no quoted track slot",
         test_artist_kind_display_no_quoted_track_slot(kogane)),
        ("G4 letter-spaced artist name shape detection",
         test_letter_spaced_artist_name_shape(kogane)),
        ("G4 normalized artist matching (elucid / E L U C I D)",
         test_normalized_artist_matching(kogane)),
        ("G4 letter-spaced artist name end-to-end play",
         test_letter_spaced_artist_end_to_end(kogane)),
        ("G4 never-silent-fallback honest 'recent' downgrade wording",
         test_play_music_recent_downgrade_honest_wording(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def test_write_wav_mono16(kogane):
    failures = []
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_wav_")
    path = os.path.join(tmp_dir, "clip.wav")
    try:
        pcm = bytes(range(0, 200, 5))   # arbitrary even-length byte string
        kogane._write_wav_mono16(path, pcm)
        with kogane.wave.open(path, "rb") as wf:
            if wf.getnchannels() != 1:
                failures.append(f"expected mono, got {wf.getnchannels()} channels")
            if wf.getsampwidth() != 2:
                failures.append(f"expected 16-bit samples, got {wf.getsampwidth() * 8}-bit")
            if wf.getframerate() != kogane.VOICE_SAMPLE_RATE:
                failures.append(f"expected {kogane.VOICE_SAMPLE_RATE}Hz, got {wf.getframerate()}")
            data = wf.readframes(wf.getnframes())
            if data != pcm:
                failures.append("PCM bytes did not round-trip through the WAV file")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_web_answers_compound_mini_routing(kogane):
    """WEB_ANSWERS ROUTING: tool_web_answers must call groq/compound-mini
    on groq_client (not raw DuckDuckGo) and return content already
    grounded/cited — DDGS is only reached if the compound-mini call
    itself raises (resilience fallback, never a parallel mode)."""
    failures = []
    orig_client = kogane.groq_client
    try:
        message = _FakeMessage(content="Mavo's 'Tumo Weto' is from the 2023 "
                                        "mixtape Ukanigbe.")
        message.executed_tools = [
            {"search_results": {"results": [{"url": "https://en.wikipedia.org/wiki/Mavo"},
                                             {"url": "https://www.google.com/search?q=x"}]}}]
        client = FakeGroqClient([message])
        kogane.groq_client = client
        result = kogane.tool_web_answers("tumo weto mavo lyrics meaning")
        call = client.chat.completions.calls[0]
        if call.get("model") != "groq/compound-mini":
            failures.append(f"expected model=groq/compound-mini, got {call.get('model')!r}")
        if "Mavo" not in result:
            failures.append(f"expected the grounded content in the result, got {result!r}")
        if "wikipedia.org" not in result:
            failures.append(f"expected a source domain trailer, got {result!r}")

        # Resilience fallback: a compound-mini failure falls back to DDGS
        # (if available) rather than an honest-but-avoidable failure.
        client2 = FakeGroqClient([RuntimeError("simulated API outage")])
        kogane.groq_client = client2
        result2 = kogane.tool_web_answers("anything")
        if kogane.DDGS is None:
            if "Web answers unavailable" not in result2:
                failures.append(f"expected the DDGS-unavailable message, got {result2!r}")
        elif "failed" in result2.lower() and "ddgs" not in result2.lower():
            failures.append(f"a compound-mini failure should fall back to DDGS, "
                             f"not surface raw: {result2!r}")
    finally:
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


def test_search_before_denying_prefetch(kogane):
    """SEARCH BEFORE DENYING: a research-shaped message must run a real
    search (full query terms) BEFORE the model ever composes a reply,
    with a reformulated retry (logged) on a thin first result — an
    ordinary (non-research-shaped) message must never trigger this."""
    failures = []
    if kogane._prefetch_research("what time is it") is not None:
        failures.append("a plain, non-research-shaped message must not prefetch")

    orig_web_answers = kogane.tool_web_answers
    calls = []
    try:
        # Thin first result -> exactly one reformulated retry, second
        # query succeeds.
        def fake_thin_then_good(query, freshness=""):
            calls.append(query)
            if len(calls) == 1:
                return "No results found."
            return ("Real grounded content about the topic, comfortably well over "
                    "eighty characters long so it clears the thin-result threshold.")
        kogane.tool_web_answers = fake_thin_then_good
        result = kogane._prefetch_research(
            "give me a thorough, accurate explanation of the lyrics of tumo weto by mavo")
        if result is None:
            failures.append("a research-shaped message must prefetch")
        else:
            context, queries, found_nothing = result
            if len(queries) != 2:
                failures.append(f"expected exactly one reformulated retry (2 queries "
                                 f"total), got {queries}")
            if found_nothing:
                failures.append("the second, usable result must mark found_nothing=False")
            if "Real grounded content" not in context:
                failures.append(f"context should carry the usable result, got {context!r}")

        # Both queries thin -> found_nothing=True, honest directive, no
        # create_document instruction even if the player also asked for one.
        calls.clear()
        kogane.tool_web_answers = lambda query, freshness="": "No results found."
        result2 = kogane._prefetch_research(
            "write me a thorough document explaining totallyfakesongxyz123")
        context2, queries2, found_nothing2 = result2
        if not found_nothing2:
            failures.append("two thin results in a row must mark found_nothing=True")
        if "do not invent" not in context2.lower() and "not invent" not in context2.lower():
            failures.append(f"expected the no-invention directive, got {context2!r}")
        if "call create_document now" in context2.lower():
            failures.append("must not instruct create_document when nothing was found")
    finally:
        kogane.tool_web_answers = orig_web_answers
    return (not failures, "; ".join(failures))


def test_document_intent_chaining_directive(kogane):
    """DOCUMENT INTENT NOT DROPPED: when the player's message is BOTH
    research-shaped and document-shaped and the prefetch found usable
    material, the injected context must explicitly instruct
    create_document in the same turn — never silently dropped."""
    orig_web_answers = kogane.tool_web_answers
    try:
        kogane.tool_web_answers = lambda query, freshness="": (
            "Real grounded content about the topic, comfortably well over eighty "
            "characters long so it clears the thin-result threshold.")
        result = kogane._prefetch_research(
            "make me a thorough document explaining the lyrics of tumo weto by mavo")
        context, _queries, found_nothing = result
        ok = (not found_nothing) and "call create_document" in context.lower()
        return ok, "" if ok else f"context={context!r}"
    finally:
        kogane.tool_web_answers = orig_web_answers


def test_invented_entity_guard(kogane):
    """NO INVENTED ENTITIES: once a research-shaped prefetch actually ran
    and found nothing (found_nothing=True), a reply that ignores the
    injected honest-not-confirmed directive and asserts something firm
    anyway must be replaced — the reported bug: a real song was denied
    and re-attributed to an invented label ('M-Net') with invented
    'hits'. A reply that already says the honest line is left alone, and
    an ordinary (found_nothing=False, or prefetch never ran) reply is
    never touched by this guard at all."""
    failures = []
    fabricated = ("Tumo Weto isn't a real song. If you meant an artist called "
                  "Mavo signed to M-Net, their hits include Song A, Song B, "
                  "and Song C.")
    fix = kogane._detect_invented_entity_after_empty_prefetch(fabricated, True)
    if fix is None or "couldn't confirm" not in fix.lower():
        failures.append(f"a fabricated reply after an empty prefetch must be replaced "
                         f"with the honest line, got {fix!r}")

    honest = "I couldn't confirm that from what I found."
    fix2 = kogane._detect_invented_entity_after_empty_prefetch(honest, True)
    if fix2 is not None:
        failures.append(f"an already-honest reply must not be touched, got {fix2!r}")

    fix3 = kogane._detect_invented_entity_after_empty_prefetch(fabricated, False)
    if fix3 is not None:
        failures.append(f"the guard must never engage when the prefetch wasn't empty "
                         f"(or never ran), got {fix3!r}")

    # End-to-end through ask_groq: the model hallucinates anyway; the
    # turn-level guard must still win.
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    orig_web_answers = kogane.tool_web_answers
    try:
        kogane.tool_web_answers = lambda query, freshness="": "No results found."
        client = FakeGroqClient([[text_chunk(fabricated), finish_chunk("stop")]])
        kogane.groq_client = client
        reply = kogane.ask_groq(
            "give me a thorough, accurate explanation of totallyfakesongxyz123",
            "give me a thorough, accurate explanation of totallyfakesongxyz123",
            _noop, _noop)
        if "couldn't confirm" not in reply.lower():
            failures.append(f"end-to-end reply should be overridden to the honest "
                             f"line, got {reply!r}")
        if "M-Net" in reply or "Song A" in reply:
            failures.append(f"the invented entity/facts must not survive in the "
                             f"final reply, got {reply!r}")
    finally:
        kogane.groq_client = orig_client
        kogane.tool_web_answers = orig_web_answers
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_web_answers_prefix_strip(kogane):
    """WEB_ANSWERS LEAK: a reply that echoes the tool's own name as a
    leading 'web_answers: ' prefix must have it stripped — once, only at
    the very start of the text (a colon appearing mid-sentence is
    ordinary punctuation and must survive)."""
    failures = []
    leaked = "web_answers: According to a source, the answer is 42."
    clean = kogane.strip_tool_name_prefix(leaked)
    if clean != "According to a source, the answer is 42.":
        failures.append(f"expected the prefix stripped, got {clean!r}")

    mid_sentence = "The tool used was web_answers: it searches the web."
    clean2 = kogane.strip_tool_name_prefix(mid_sentence)
    if clean2 != mid_sentence:
        failures.append(f"a mid-sentence 'web_answers:' must survive untouched, "
                         f"got {clean2!r}")

    # End-to-end through ask_groq's sanitizer pipeline.
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    try:
        client = FakeGroqClient([[
            text_chunk("web_answers: Kogane means gold."), finish_chunk("stop")]])
        kogane.groq_client = client
        reply = kogane.ask_groq("what does kogane mean", "what does kogane mean",
                                  _noop, _noop)
        if reply.lower().startswith("web_answers"):
            failures.append(f"end-to-end reply must not leak the tool-name prefix, "
                             f"got {reply!r}")
        if "Kogane means gold." not in reply:
            failures.append(f"expected the real content to survive, got {reply!r}")
    finally:
        kogane.groq_client = orig_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_web_answers_ticket4(kogane):
    checks = [
        ("compound-mini routing (model + citations + DDGS fallback)",
         test_web_answers_compound_mini_routing(kogane)),
        ("search-before-denying prefetch (full query + reformulated retry)",
         test_search_before_denying_prefetch(kogane)),
        ("document-intent-not-dropped directive", test_document_intent_chaining_directive(kogane)),
        ("no-invented-entities guard", test_invented_entity_guard(kogane)),
        ("web_answers: prefix strip", test_web_answers_prefix_strip(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def test_research_decompose_parse(kogane):
    """DECOMPOSE: one strict-JSON model call -> up to n sub-queries, both
    logged. A malformed/non-JSON reply (or the call itself failing) must
    fall back to [question] rather than crash the whole research() run."""
    failures = []
    orig_client = kogane.groq_client
    try:
        fake_msg = _FakeMessage(content='["mavo tumo weto lyrics", '
                                         '"mavo artist background", "ukanigbe mixtape 2023"]')
        client = FakeGroqClient([fake_msg])
        kogane.groq_client = client
        queries = kogane._research_decompose("tumo weto by mavo lyrics meaning", 3)
        if queries != ["mavo tumo weto lyrics", "mavo artist background",
                        "ukanigbe mixtape 2023"]:
            failures.append(f"expected the parsed JSON array, got {queries}")
        call = client.chat.completions.calls[0]
        if call.get("model") != kogane.CHAT_MODEL:
            failures.append(f"decompose should use the cheap CHAT_MODEL, got "
                             f"{call.get('model')!r}")

        # A cap of n=2 must truncate even a longer valid array.
        client2 = FakeGroqClient([_FakeMessage(content='["a", "b", "c", "d"]')])
        kogane.groq_client = client2
        queries2 = kogane._research_decompose("some question", 2)
        if queries2 != ["a", "b"]:
            failures.append(f"expected the array capped to n=2, got {queries2}")

        # Malformed JSON -> fall back to the raw question, never crash.
        client3 = FakeGroqClient([_FakeMessage(content="not json at all")])
        kogane.groq_client = client3
        queries3 = kogane._research_decompose("what is the meaning of life", 3)
        if queries3 != ["what is the meaning of life"]:
            failures.append(f"malformed JSON should fall back to [question], got {queries3}")

        # A raised exception (network failure) -> same honest fallback.
        client4 = FakeGroqClient([RuntimeError("simulated outage")])
        kogane.groq_client = client4
        queries4 = kogane._research_decompose("another question", 3)
        if queries4 != ["another question"]:
            failures.append(f"a decompose call failure should fall back to "
                             f"[question], got {queries4}")
    finally:
        kogane.groq_client = orig_client
    return (not failures, "; ".join(failures))


def test_research_cap_enforcement(kogane):
    """CAPS: max searches/fetches enforced regardless of how many
    sub-queries/URLs are available — a bad topic (or a decompose call
    that returns more sub-queries than the cap) must never balloon into
    unbounded network calls."""
    failures = []
    orig_decompose = kogane._research_decompose
    orig_search = kogane._compound_search_urls
    orig_fetch = kogane._fetch_page_text
    try:
        # 10 sub-queries requested, but _RESEARCH_SEARCH_CAP (8) must win.
        kogane._research_decompose = lambda question, n: [f"q{i}" for i in range(10)]
        search_calls = []
        def fake_search(query):
            search_calls.append(query)
            return [{"url": f"https://example.com/{query}/{j}", "title": "t"}
                    for j in range(3)]
        kogane._compound_search_urls = fake_search
        fetch_calls = []
        def fake_fetch(url):
            fetch_calls.append(url)
            return "Real page text, comfortably over eighty characters long for the cap check."
        kogane._fetch_page_text = fake_fetch

        result = kogane.tool_research("some broad topic", "normal")
        if len(search_calls) > kogane._RESEARCH_SEARCH_CAP:
            failures.append(f"expected at most {kogane._RESEARCH_SEARCH_CAP} searches, "
                             f"got {len(search_calls)}")
        if len(fetch_calls) > kogane._RESEARCH_FETCH_CAP["normal"]:
            failures.append(f"expected at most {kogane._RESEARCH_FETCH_CAP['normal']} "
                             f"fetches for depth=normal, got {len(fetch_calls)}")

        # depth='deep' raises the fetch cap.
        fetch_calls.clear()
        search_calls.clear()
        result2 = kogane.tool_research("some broad topic", "deep")
        if len(fetch_calls) > kogane._RESEARCH_FETCH_CAP["deep"]:
            failures.append(f"expected at most {kogane._RESEARCH_FETCH_CAP['deep']} "
                             f"fetches for depth=deep, got {len(fetch_calls)}")
        if kogane._RESEARCH_FETCH_CAP["deep"] <= kogane._RESEARCH_FETCH_CAP["normal"]:
            failures.append("deep should fetch strictly more pages than normal")
    finally:
        kogane._research_decompose = orig_decompose
        kogane._compound_search_urls = orig_search
        kogane._fetch_page_text = orig_fetch
    return (not failures, "; ".join(failures))


def test_research_empty_result_honesty(kogane):
    """NO FABRICATION: if nothing could be fetched, research() must say
    so plainly (both in the model-facing text AND the compact [DISPLAY:]
    text) and never fill in an answer from its own memory — the guard
    this rides on is the same NO INVENTED ENTITIES machinery from ticket 4."""
    failures = []
    orig_decompose = kogane._research_decompose
    orig_search = kogane._compound_search_urls
    try:
        kogane._research_decompose = lambda question, n: [question]
        kogane._compound_search_urls = lambda query: []   # nothing found at all
        result = kogane.tool_research("totallyfakeresearchtopic123", "normal")
        clean, display_text = kogane._pop_display_tag(result)
        if display_text is None or "couldn't confirm" not in display_text.lower():
            failures.append(f"expected an honest [DISPLAY:] not-confirmed line, "
                             f"got {result!r}")
        if "never fill in" not in clean.lower() and "never invent" not in clean.lower():
            failures.append(f"model-facing text should instruct against fabrication, "
                             f"got {clean!r}")
        if kogane._LAST_TURN_FACTS.get("turn_type") != "research":
            failures.append(f"telemetry turn_type should be 'research', got "
                             f"{kogane._LAST_TURN_FACTS.get('turn_type')!r}")
        if kogane._LAST_TURN_FACTS.get("research_fetches") != 0:
            failures.append(f"telemetry research_fetches should be 0, got "
                             f"{kogane._LAST_TURN_FACTS.get('research_fetches')!r}")
    finally:
        kogane._research_decompose = orig_decompose
        kogane._compound_search_urls = orig_search
    return (not failures, "; ".join(failures))


def test_research_short_circuit_end_to_end(kogane):
    """A standalone research() call (the model's only tool call this
    turn) must short-circuit on its own compact [DISPLAY:] text, not a
    follow-up model paraphrase that risks respelling a name/fact."""
    failures = []
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    orig_decompose = kogane._research_decompose
    orig_search = kogane._compound_search_urls
    orig_fetch = kogane._fetch_page_text
    orig_prefetch = kogane._prefetch_research
    try:
        # This message is ALSO research-shaped for the ticket-4 pre-round
        # prefetch gate — irrelevant to what THIS test exercises (the
        # research TOOL call + short-circuit), so disable it here rather
        # than compete for the same FakeGroqClient queue.
        kogane._prefetch_research = lambda player_text: None
        kogane._research_decompose = lambda question, n: [question]
        kogane._compound_search_urls = lambda query: [
            {"url": "https://en.wikipedia.org/wiki/Mavo", "title": "Mavo"}]
        kogane._fetch_page_text = lambda url: (
            "Mavo is a Nigerian singer. Tumo Weto is from the 2023 mixtape "
            "Ukanigbe, comfortably over eighty characters of real page text.")
        synth_message = _FakeMessage(content="Mavo's 'Tumo Weto' is from Ukanigbe (2023) [1].")
        toolcall_round = [
            toolcall_chunk(_FakeToolCallDelta(
                0, id="call_1", name="research",
                arguments=json.dumps({"question": "tumo weto by mavo lyrics meaning"}))),
            finish_chunk("tool_calls"),
        ]
        # tool_research's OWN synthesis call also goes through groq_client
        # — queue it as the round right after the tool-calling round.
        # research() then short-circuits (single call, its own [DISPLAY:]
        # text), so no further chat-completion round is ever consumed.
        client = FakeGroqClient([toolcall_round, synth_message])
        kogane.groq_client = client
        # NOTE: deliberately no comma/and here — this exercises research()'s
        # own short-circuit specifically, and a comma-joined adjective pair
        # ("thorough, accurate explanation") is exactly the kind of ordinary
        # prose the STRUCTURAL COMPOUND DETECTION ticket's segmentation
        # legitimately (and, per CLAUDE.md rule 12, acceptably) treats as 2
        # segments — which would suppress the short-circuit this test is
        # actually about. See test_compound_single_intent_no_regression for
        # the fail-safe/no-regression guarantee itself.
        reply = kogane.ask_groq("give me a detailed explanation of the "
                                 "lyrics of tumo weto by mavo",
                                 "give me a detailed explanation of the "
                                 "lyrics of tumo weto by mavo", _noop, _noop)
        if "Mavo" not in reply or "Sources:" not in reply:
            failures.append(f"expected the research display text short-circuited "
                             f"verbatim, got {reply!r}")
        if "SOURCES (for citation only" in reply:
            failures.append(f"the model-facing raw source block must not leak into "
                             f"the player-visible reply, got {reply!r}")
    finally:
        kogane.groq_client = orig_client
        kogane._research_decompose = orig_decompose
        kogane._compound_search_urls = orig_search
        kogane._fetch_page_text = orig_fetch
        kogane._prefetch_research = orig_prefetch
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_research_tool_ticket8(kogane):
    checks = [
        ("decompose (strict JSON parse + cap + fallback)", test_research_decompose_parse(kogane)),
        ("cap enforcement (searches/fetches, normal vs deep)",
         test_research_cap_enforcement(kogane)),
        ("empty-result honesty (no fabrication, telemetry)",
         test_research_empty_result_honesty(kogane)),
        ("standalone short-circuit (DISPLAY text, no leak)",
         test_research_short_circuit_end_to_end(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def test_research_document_chaining_directive(kogane):
    """DOCUMENT INTENT NOT DROPPED (ticket 9): research() must instruct
    create_document (with the markdown convention + a Sources section)
    when document_intent=True AND real material was found — and must
    NEVER do so when nothing was found, even with document_intent=True
    (no empty/fabricated document)."""
    failures = []
    orig_decompose = kogane._research_decompose
    orig_search = kogane._compound_search_urls
    orig_fetch = kogane._fetch_page_text
    try:
        kogane._research_decompose = lambda question, n: [question]
        kogane._compound_search_urls = lambda query: [
            {"url": "https://en.wikipedia.org/wiki/Mavo", "title": "Mavo"}]
        kogane._fetch_page_text = lambda url: (
            "Mavo is a Nigerian singer. Tumo Weto is from the 2023 mixtape "
            "Ukanigbe, comfortably over eighty characters of real page text.")
        orig_client = kogane.groq_client
        try:
            kogane.groq_client = FakeGroqClient([
                _FakeMessage(content="Mavo's 'Tumo Weto' is from Ukanigbe (2023) [1].")])
            result = kogane.tool_research("tumo weto by mavo lyrics meaning",
                                           "normal", document_intent=True)
        finally:
            kogane.groq_client = orig_client
        clean, _display = kogane._pop_display_tag(result)
        if "call create_document now" not in clean.lower():
            failures.append(f"expected the create_document chaining instruction, "
                             f"got {clean!r}")
        if "## sources" not in clean.lower() and "sources" not in clean.lower():
            failures.append(f"expected a Sources section instruction, got {clean!r}")
        if "wikipedia.org" not in clean and "en.wikipedia.org/wiki/Mavo" not in clean:
            failures.append(f"expected the real source URL listed, got {clean!r}")

        # Nothing found -> even with document_intent=True, no instruction.
        kogane._compound_search_urls = lambda query: []
        result2 = kogane.tool_research("totallyfakeresearchtopic123", "normal",
                                        document_intent=True)
        clean2, display2 = kogane._pop_display_tag(result2)
        if "call create_document" in clean2.lower():
            failures.append(f"must never instruct create_document on an empty "
                             f"result, got {clean2!r}")
        if display2 is None or "couldn't confirm" not in display2.lower():
            failures.append(f"expected the honest not-confirmed DISPLAY text, "
                             f"got {result2!r}")
    finally:
        kogane._research_decompose = orig_decompose
        kogane._compound_search_urls = orig_search
        kogane._fetch_page_text = orig_fetch
    return (not failures, "; ".join(failures))


def test_research_document_chaining_end_to_end(kogane):
    """A message that's BOTH research-shaped and document-shaped must
    let the model chain research() -> create_document() in the SAME
    turn — the research-only short-circuit must NOT fire and swallow
    the create_document round; the final reply is whatever the model's
    own follow-up says using both real tool results."""
    failures = []
    kogane.conversation_history.clear()
    orig_client = kogane.groq_client
    orig_decompose = kogane._research_decompose
    orig_search = kogane._compound_search_urls
    orig_fetch = kogane._fetch_page_text
    orig_prefetch = kogane._prefetch_research
    orig_run_tool = kogane._run_tool
    try:
        kogane._prefetch_research = lambda player_text: None
        kogane._research_decompose = lambda question, n: [question]
        kogane._compound_search_urls = lambda query: [
            {"url": "https://en.wikipedia.org/wiki/Mavo", "title": "Mavo"}]
        kogane._fetch_page_text = lambda url: (
            "Mavo is a Nigerian singer. Tumo Weto is from the 2023 mixtape "
            "Ukanigbe, comfortably over eighty characters of real page text.")

        orig_create_document = kogane.tool_create_document
        def fake_create_document(filename, content, doc_type="docx"):
            if "Sources" not in content and "sources" not in content.lower():
                failures.append(f"create_document content should include a Sources "
                                 f"section, got {content!r}")
            return kogane._OK_PREFIX + "Created and opened tumo_weto_research.docx. [FILE:/tmp/tumo_weto_research.docx]"
        kogane.tool_create_document = fake_create_document

        research_call = json.dumps({"question": "tumo weto by mavo lyrics meaning"})
        research_round = [
            toolcall_chunk(_FakeToolCallDelta(0, id="call_1", name="research",
                                               arguments=research_call)),
            finish_chunk("tool_calls"),
        ]
        synth_message = _FakeMessage(content="Mavo's 'Tumo Weto' is from Ukanigbe (2023) [1].")
        create_doc_call = json.dumps({"filename": "tumo_weto_research",
                                       "content": "# Tumo Weto\n\nMavo...\n\n## Sources\n- wikipedia"})
        create_doc_round = [
            toolcall_chunk(_FakeToolCallDelta(0, id="call_2", name="create_document",
                                               arguments=create_doc_call)),
            finish_chunk("tool_calls"),
        ]
        final_round = [
            text_chunk("Researched tumo weto by mavo across 1 source and wrote "
                       "tumo_weto_research.docx."),
            finish_chunk("stop"),
        ]
        client = FakeGroqClient([research_round, synth_message, create_doc_round, final_round])
        kogane.groq_client = client
        reply = kogane.ask_groq(
            "make me a thorough document explaining the lyrics of tumo weto by mavo",
            "make me a thorough document explaining the lyrics of tumo weto by mavo",
            _noop, _noop)
        if len(client.chat.completions.calls) < 3:
            failures.append(f"expected at least 3 groq calls (research tool round, "
                             f"research synthesis, create_document round), got "
                             f"{len(client.chat.completions.calls)}")
        if "tumo_weto_research.docx" not in reply:
            failures.append(f"expected the model's own chained reply naming the real "
                             f"filename, got {reply!r}")
        if "SOURCES (for citation only" in reply:
            failures.append(f"raw model-facing research text must not leak into the "
                             f"final reply, got {reply!r}")
    finally:
        kogane.groq_client = orig_client
        kogane._research_decompose = orig_decompose
        kogane._compound_search_urls = orig_search
        kogane._fetch_page_text = orig_fetch
        kogane._prefetch_research = orig_prefetch
        kogane.tool_create_document = orig_create_document
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


def test_research_document_chaining_ticket9(kogane):
    checks = [
        ("chaining directive (instruct create_document only on real material)",
         test_research_document_chaining_directive(kogane)),
        ("end-to-end chaining (research -> create_document, no premature "
         "short-circuit)", test_research_document_chaining_end_to_end(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def test_phone_e164_normalization(kogane):
    """E.164 NORMALIZATION: strip everything but digits/'+', turn a
    leading '00' into '+'; a number with no country code is left as
    bare digits (no invented '+'/country code — data-level honesty)."""
    failures = []
    cases = [
        ("+234 803 123 4567", "+2348031234567"),
        ("(234) 803-123-4567", "2348031234567"),
        ("+1 (555) 123-4567", "+15551234567"),
        ("00234 803 123 4567", "+2348031234567"),
        ("08031234567", "08031234567"),
        ("", ""),
    ]
    for raw, expected in cases:
        got = kogane._normalize_phone_e164(raw)
        if got != expected:
            failures.append(f"{raw!r}: expected {expected!r}, got {got!r}")
    return (not failures, "; ".join(failures))


def test_contact_fuzzy_match(kogane):
    """CONTACTS TABLE: fuzzy find_contact order — exact name match wins,
    then substring either direction, then a difflib close-match
    fallback (cutoff 0.6) — deterministic, never invents a contact."""
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_contacts_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test_kogane.db")
    failures = []
    try:
        kogane._db_init()
        kogane.db_add_contact("David Okafor", "+2348031234567", "david@example.com", "teams")
        kogane.db_add_contact("Dave", "+15551234567", "", "whatsapp")
        kogane.db_add_contact("Chidinma", "", "chi@example.com", "")

        exact = kogane.db_find_contacts("Dave")
        if [c["name"] for c in exact] != ["Dave"]:
            failures.append(f"exact match should return only 'Dave', got {exact}")

        substr = kogane.db_find_contacts("David")
        if [c["name"] for c in substr] != ["David Okafor"]:
            failures.append(f"substring match failed, got {substr}")

        close = kogane.db_find_contacts("Chidnma")   # dropped an 'i'
        if "Chidinma" not in [c["name"] for c in close]:
            failures.append(f"close-match fallback should surface Chidinma, got {close}")

        none_found = kogane.db_find_contacts("totallyunrelatedxyz")
        if none_found:
            failures.append(f"expected no match, got {none_found}")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_call_tier_routing(kogane):
    """CALL TOOL tiers: Teams/Skype/Zoom/tel are DIRECT (URI starts the
    call itself); WhatsApp is ASSISTED (opens the chat only). Missing
    data (no email for Teams, no number for the rest) returns None —
    the caller turns that into an honest ask, never a guess."""
    failures = []
    contact = {"name": "David", "phone": "+2348031234567", "email": "david@x.com"}

    built = kogane._build_call_uri("teams", contact, "")
    if built != (f"msteams:/l/call/0/0?users=david%40x.com", False):
        failures.append(f"teams URI/tier wrong: {built}")

    built2 = kogane._build_call_uri("teams", {"name": "NoEmail"}, "")
    if built2 is not None:
        failures.append(f"teams with no email should return None, got {built2}")

    built3 = kogane._build_call_uri("whatsapp", contact, "")
    if built3 != ("whatsapp://send?phone=2348031234567", True):
        failures.append(f"whatsapp URI/tier wrong: {built3}")

    built4 = kogane._build_call_uri("zoom", contact, "")
    if built4 != ("zoommtg://zoom.us/start", False):
        failures.append(f"zoom URI/tier wrong: {built4}")

    built5 = kogane._build_call_uri("tel", contact, "")
    if built5 != ("tel:+2348031234567", False):
        failures.append(f"tel URI/tier wrong: {built5}")

    built6 = kogane._build_call_uri("tel", None, "")
    if built6 is not None:
        failures.append(f"tel with no number at all should return None, got {built6}")

    built7 = kogane._build_call_uri("skype", contact, "")
    if built7 != (f"skype:david%40x.com?call", False):
        failures.append(f"skype URI/tier wrong (should prefer email as handle): {built7}")

    if kogane._CALL_APP_TIER["teams"] != "direct" or kogane._CALL_APP_TIER["whatsapp"] != "assisted":
        failures.append("tier map wrong: teams must be direct, whatsapp must be assisted")
    return (not failures, "; ".join(failures))


def test_start_call_end_to_end(kogane):
    """VERIFY: a saved contact + explicit app launches (launch-verified
    via the VERIFY tag), WhatsApp gets the honest tap-to-call wording
    (never 'calling'), an unknown name asks for the number and invents
    nothing, and no reply anywhere says 'sorry' (D5 apologetic-copy ban)."""
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_startcall_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test_kogane.db")
    orig_startfile = kogane.os.startfile
    failures = []
    try:
        kogane._db_init()
        kogane.db_add_contact("David Okafor", "+2348031234567", "david@example.com", "")

        opened = []
        kogane.os.startfile = lambda target: opened.append(target)

        result = kogane.tool_start_call("David Okafor", "teams")
        clean, infos = kogane._pop_verify_tags(result)
        if not clean.startswith(kogane._OK_PREFIX):
            failures.append(f"confirmed teams call should be OK-marked: {clean!r}")
        if "msteams:" not in (opened[-1] if opened else ""):
            failures.append(f"expected a msteams: launch, opened={opened}")
        if not infos or infos[0][0] != "file":
            failures.append(f"expected a launch-verify tag, got {infos}")
        if "calling" in clean.lower():
            failures.append(f"must not say 'calling' for a direct launch either "
                             f"(wording is 'Starting a ... call'): {clean!r}")

        opened.clear()
        result2 = kogane.tool_start_call("David Okafor", "whatsapp")
        clean2, _ = kogane._pop_verify_tags(result2)
        if "whatsapp:" not in (opened[-1] if opened else "").lower():
            failures.append(f"expected a whatsapp: launch, opened={opened}")
        if "calling David" in clean2 or "Calling David" in clean2:
            failures.append(f"WhatsApp must NEVER say 'calling <name>', got {clean2!r}")
        if "tap the call button" not in clean2.lower():
            failures.append(f"expected the honest tap-to-call wording, got {clean2!r}")

        result3 = kogane.tool_start_call("Totally Unknown Person", "teams")
        if "don't have" not in result3.lower() or "totally unknown person" not in result3.lower():
            failures.append(f"unknown name should ask for the number, got {result3!r}")
        if any(ch.isdigit() for ch in result3):
            failures.append(f"unknown-contact reply must never contain an invented "
                             f"number, got {result3!r}")

        for text in (result, result2, result3):
            if "sorry" in text.lower():
                failures.append(f"D5: no apologetic copy allowed, got {text!r}")
    finally:
        kogane.os.startfile = orig_startfile
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_start_call_clarify_and_preferred_app(kogane):
    """App choice order: explicit app > contact's preferred_app > ask.
    An ambiguous name (multiple matches) clarifies instead of guessing."""
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_startcall2_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test_kogane.db")
    orig_startfile = kogane.os.startfile
    # UNCERTAINTY GATE ISOLATION: _uncertainty_gate consults the SAME
    # per-conversation question budget set_reminder's clarify already
    # used — a shared, module-global counter that accumulates across
    # this whole test file's run. Isolate it (same convention already
    # used elsewhere in this file) so an unrelated earlier test's
    # clarify calls can never exhaust the budget here and silently flip
    # this "should ask" case into "act on the first candidate" instead.
    orig_clarify_budget = dict(kogane._clarify_asks_by_conv)
    kogane._clarify_asks_by_conv = {}
    failures = []
    try:
        kogane._db_init()
        kogane.db_add_contact("David Okafor", "+2348031234567", "d@x.com", "whatsapp")
        kogane.db_add_contact("David Smith", "+15551234567", "", "")

        opened = []
        kogane.os.startfile = lambda target: opened.append(target)

        # No explicit app -> falls back to the UNIQUE contact's preferred_app.
        result = kogane.tool_start_call("David Okafor")
        if "[NEED_PARAM:" in result:
            failures.append(f"a contact with a preferred_app must never ask which "
                             f"app to use: {result!r}")
        if not opened or "whatsapp:" not in opened[-1]:
            failures.append(f"expected the preferred_app (whatsapp) to be used, "
                             f"opened={opened}")

        # Ambiguous name ("david") -> clarify, never a guess. FIX B (one
        # clarification mechanism, not two): _uncertainty_gate's own
        # contact-ambiguity ask is now a real ToolAmbiguous/ClarifyChoice
        # picker, same as open_app's genuine tie, never a [NEED_PARAM]
        # marker string.
        opened.clear()
        result2 = kogane.tool_start_call("david")
        if not isinstance(result2, kogane.ToolAmbiguous):
            failures.append(f"ambiguous contact name should clarify via "
                             f"ToolAmbiguous, got {result2!r}")
        else:
            if (result2.tool, result2.param) != ("start_call", "contact"):
                failures.append(f"wrong tool/param on the contact ambiguity: "
                                 f"{(result2.tool, result2.param)}")
            labels = {c["label"] for c in result2.candidates}
            if labels != {"David Okafor", "David Smith"}:
                failures.append(f"expected both Davids as candidates, got {labels}")
        if opened:
            failures.append(f"a clarify must never launch anything, opened={opened}")

        # Resolve the clarify — reply carries contact_answer, same
        # convention as set_reminder's time_answer. "David Okafor" has a
        # preferred_app (whatsapp), so this round trip needs no SECOND
        # clarify — "David Smith" (no preferred_app, no app given
        # either) would correctly ask again, which is a different
        # behavior covered by its own assertion below.
        result3 = kogane._run_tool(
            "start_call", {"app": "", "contact_answer": "David Okafor"}, _noop, _noop)
        if not result3.startswith(kogane._OK_PREFIX):
            failures.append(f"expected a confirmed call after resolving the "
                             f"ambiguity to a contact with a preferred_app, "
                             f"got {result3!r}")

        # Resolving to a contact with NEITHER an explicit app NOR a
        # preferred_app correctly asks a SECOND clarify (never a guess) —
        # also now a ToolAmbiguous/ClarifyChoice picker (FIX B: start_call's
        # own "which app" ask, explicitly named in the ticket).
        result4 = kogane._run_tool(
            "start_call", {"app": "", "contact_answer": "David Smith"}, _noop, _noop)
        if not isinstance(result4, kogane.ToolAmbiguous):
            failures.append(f"expected a second clarify (which app) when neither "
                             f"is known, got {result4!r}")
        elif (result4.tool, result4.param) != ("start_call", "app"):
            failures.append(f"wrong tool/param on the app ambiguity: "
                             f"{(result4.tool, result4.param)}")
    finally:
        kogane.os.startfile = orig_startfile
        kogane.DB_PATH = orig_db_path
        kogane._pending_clarify = None
        kogane._clarify_asks_by_conv = orig_clarify_budget
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_contacts_privacy_redaction(kogane):
    """PRIVACY: phone/email/raw-number args never reach the generic
    tool-call log line — only a contact's NAME does."""
    failures = []
    redacted = kogane._redact_contact_args(
        "add_contact", {"name": "David", "phone": "+2348031234567",
                         "email": "david@example.com", "preferred_app": "teams"})
    if redacted["name"] != "David":
        failures.append(f"name must survive redaction, got {redacted}")
    if redacted["phone"] == "+2348031234567" or redacted["email"] == "david@example.com":
        failures.append(f"phone/email must be redacted, got {redacted}")

    redacted2 = kogane._redact_contact_args(
        "start_call", {"contact_or_number": "+2348031234567", "app": "teams"})
    if redacted2["contact_or_number"] == "+2348031234567":
        failures.append(f"contact_or_number must be redacted for start_call, "
                         f"got {redacted2}")
    if redacted2["app"] != "teams":
        failures.append(f"non-sensitive fields must survive, got {redacted2}")

    # A tool NOT in the sensitive set must be left completely untouched.
    untouched = kogane._redact_contact_args("open_url", {"url": "https://example.com"})
    if untouched != {"url": "https://example.com"}:
        failures.append(f"an unrelated tool's args must never be touched, got {untouched}")
    return (not failures, "; ".join(failures))


def test_contacts_csv_import(kogane):
    """Import: read_contacts_csv maps name/phone/email columns, skips
    blank names, and normalizes phone numbers on import."""
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_contacts_csv_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test_kogane.db")
    failures = []
    try:
        kogane._db_init()
        csv_path = os.path.join(tmp_dir, "contacts.csv")
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            f.write("Name,Phone,Email\n")
            f.write("David Okafor,+234 803 123 4567,david@example.com\n")
            f.write(",1234567,blank@example.com\n")   # blank name -> skipped
            f.write("Chidinma,,chi@example.com\n")

        result = kogane.tool_read_contacts_csv(csv_path)
        if not result.startswith(kogane._OK_PREFIX) or "2" not in result:
            failures.append(f"expected 2 imported (blank name skipped), got {result!r}")
        contacts = kogane.db_list_contacts()
        names = [c["name"] for c in contacts]
        if "David Okafor" not in names or "Chidinma" not in names:
            failures.append(f"expected both real contacts imported, got {names}")
        david = next(c for c in contacts if c["name"] == "David Okafor")
        if david["phone"] != "+2348031234567":
            failures.append(f"phone should be E.164-normalized on import, got {david}")

        missing = kogane.tool_read_contacts_csv(os.path.join(tmp_dir, "nope.csv"))
        if "Couldn't find" not in missing:
            failures.append(f"a missing CSV path should be an honest miss, got {missing!r}")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_contacts_and_calls(kogane):
    checks = [
        ("E.164 phone normalization", test_phone_e164_normalization(kogane)),
        ("fuzzy contact match (exact > substring > close-match)",
         test_contact_fuzzy_match(kogane)),
        ("call tier routing (direct vs assisted, missing-data honesty)",
         test_call_tier_routing(kogane)),
        ("start_call end-to-end (launch-verified, WhatsApp wording, "
         "no invented numbers, no apologetic copy)", test_start_call_end_to_end(kogane)),
        ("app choice order + ambiguous-contact clarify",
         test_start_call_clarify_and_preferred_app(kogane)),
        ("privacy redaction (phone/email never logged)",
         test_contacts_privacy_redaction(kogane)),
        ("CSV import (name/phone/email mapping)", test_contacts_csv_import(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def test_reminder_duration_parse_table(kogane):
    """REMINDER UNIT PARSING: the reported bug — "make a 3 sec reminder"
    -> "in 3 minutes" (the model read '3' and defaulted to minutes,
    dropping the unit). _parse_reminder_duration_minutes is the data-
    level fix: parse the number+unit straight from the player's own
    words, in minutes, regardless of what the model computed."""
    failures = []
    cases = [
        ("make a 3 sec reminder to drink water", 3 / 60),
        ("remind me in 3 secs to check the oven", 3 / 60),
        ("remind me in 3 seconds", 3 / 60),
        ("set a reminder for 3 min from now", 3),
        ("remind me in 3 minutes", 3),
        ("remind me in 2 hours to leave", 120),
        ("remind me in 20 minutes", 20),
        ("remind me in 1 hr", 60),
        ("remind me in 5", None),   # bare number, no unit -> caller's default stands
        ("remind me tomorrow morning", None),   # no duration at all
    ]
    for text, expected in cases:
        got = kogane._parse_reminder_duration_minutes(text)
        if expected is None:
            if got is not None:
                failures.append(f"{text!r}: expected no unit parsed, got {got!r}")
        else:
            if got is None or abs(got - expected) > 1e-9:
                failures.append(f"{text!r}: expected {expected!r} minutes, got {got!r}")

    # Seconds/minutes/hours all convert to the exact same seconds count
    # the ticket's own regression table names.
    checks_seconds = [
        ("3 sec", 3),
        ("3 min", 180),
        ("in 2 hours", 7200),
        ("20 minutes", 1200),
    ]
    for text, expected_seconds in checks_seconds:
        minutes = kogane._parse_reminder_duration_minutes(text)
        if minutes is None:
            failures.append(f"{text!r}: expected a parsed duration")
            continue
        got_seconds = round(minutes * 60)
        if got_seconds != expected_seconds:
            failures.append(f"{text!r}: expected {expected_seconds}s, got {got_seconds}s")
    return (not failures, "; ".join(failures))


def test_set_reminder_unit_override_end_to_end(kogane):
    """End-to-end through _run_tool: the player's own '3 sec' wins over
    whatever (wrong) minutes value the model passed, and the
    confirmation echoes the CORRECT humanized duration — a mis-parse
    would be visible immediately as "in 3 minutes" instead of "in 3
    seconds", exactly the reported bug."""
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_reminder_unit_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    try:
        # The model incorrectly passed minutes=3 (as if "3 sec" meant
        # "3 minutes") -- the text-parse must override it back to 3s.
        result = kogane._run_tool(
            "set_reminder",
            {"message": "drink water", "minutes": 3},
            _noop, lambda ms, msg: None,
            user_message="make a 3 sec reminder to drink water")
        if "in 3 seconds" not in result:
            failures.append(f"expected the player's '3 sec' to override the model's "
                             f"minutes=3, got {result!r}")
        if "in 3 minutes" in result:
            failures.append(f"the reported bug reproduced: {result!r}")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_reminder_unit_parsing(kogane):
    checks = [
        ("duration-parse table (seconds/minutes/hours, bare-number default)",
         test_reminder_duration_parse_table(kogane)),
        ("end-to-end override (player's unit wins over the model's minutes)",
         test_set_reminder_unit_override_end_to_end(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def test_focus_reason_classification(kogane):
    """The keyboard-only focus reasons never include a mouse reason."""
    failures = []
    if kogane.Qt.MouseFocusReason in kogane._KB_FOCUS_REASONS:
        failures.append("_KB_FOCUS_REASONS must never include MouseFocusReason")
    expected = {kogane.Qt.TabFocusReason, kogane.Qt.BacktabFocusReason,
                kogane.Qt.ShortcutFocusReason}
    if set(kogane._KB_FOCUS_REASONS) != expected:
        failures.append(f"_KB_FOCUS_REASONS should be exactly Tab/Backtab/Shortcut, "
                         f"got {kogane._KB_FOCUS_REASONS}")
    return (not failures, "; ".join(failures))


def test_focus_ring_mouse_click_source(kogane):
    """FOCUS RING ON MOUSE: source-level guard (this suite never
    instantiates QApplication/real widgets — see test_launch_verify_
    queued_connection's own note) that _KeyboardFocusMixin forces the
    ring off on every mouse press, not just via the focusInEvent reason
    check. The reported bug: a widget that's ALREADY keyboard-focused
    (e.g. the first focusable control when the panel opens, or Tab'd to
    earlier) never gets a NEW focusInEvent on a mouse click at all — Qt
    only fires that on an actual focus CHANGE — so the reason check
    alone never re-ran and the ring from that earlier focus just kept
    showing after the click."""
    failures = []
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    m = re.search(r"class _KeyboardFocusMixin:.*?(?=\nclass )", src, re.DOTALL)
    if m is None:
        return False, "could not find _KeyboardFocusMixin's source body"
    body = m.group(0)
    if not re.search(r"def mousePressEvent\(self, event\):\s*\n\s*self\._kb_focused = False",
                      body):
        failures.append("mousePressEvent must unconditionally force _kb_focused = False "
                         "(the reason-check alone misses the already-focused case)")
    if "self.update()" not in body.split("def mousePressEvent")[-1]:
        failures.append("mousePressEvent must repaint after clearing _kb_focused")
    return (not failures, "; ".join(failures))


def test_focus_ring_audit_all_widgets(kogane):
    """AUDIT: every class that paints the shared focus ring goes through
    _KeyboardFocusMixin — never a per-widget reimplementation, which is
    exactly how a rule like D3's could silently miss one. Confirms the
    current audit result: IconButton, SendButton, _FocusableButton,
    _HistoryRow, and _FocusableTextEdit (covering every icon button,
    the send button, plain pill/circular buttons, history-list chips,
    and the composer) all mix it in."""
    failures = []
    with open(kogane.__file__, encoding="utf-8") as f:
        src = f.read()
    ring_painting_classes = ["IconButton", "SendButton", "_FocusableButton",
                              "_HistoryRow", "_FocusableTextEdit"]
    for name in ring_painting_classes:
        m = re.search(rf"class {name}\(([^)]*)\):", src)
        if m is None:
            failures.append(f"could not find class {name}")
            continue
        if "_KeyboardFocusMixin" not in m.group(1):
            failures.append(f"{name} must mix in _KeyboardFocusMixin, got "
                             f"bases={m.group(1)!r}")
    return (not failures, "; ".join(failures))


def test_focus_ring_on_mouse(kogane):
    checks = [
        ("focus-reason classification (keyboard-only, never mouse)",
         test_focus_reason_classification(kogane)),
        ("mousePressEvent forces the ring off (source-level)",
         test_focus_ring_mouse_click_source(kogane)),
        ("audit: all ring-painting classes use the shared mixin",
         test_focus_ring_audit_all_widgets(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def test_factual_entity_detection_table(kogane):
    """G1 DETECTION: capitalization-independent — 'whos asake' has zero
    capital letters and must still fire (the reported failure's own
    repro). Covers every required category: lowercase entity, pronoun-
    with-context, self/machine question, math, stored-fact, bare-noun-
    phrase, and a common-words-only sentence, plus extra negative
    controls, for >=14 total cases."""
    import io, contextlib
    failures = []
    orig_music_state = kogane._rt_music_state
    try:
        kogane._rt_music_state = "Terminator by Asake"
        positive = [
            ("whos asake", "asake"),                       # lowercase entity
            ("who's asake", "asake"),                       # lowercase entity
            ("tell me about tems", "tems"),                 # lowercase entity
            ("who is this artist", "Asake"),                # pronoun-with-context
            ("who is the artist", "Asake"),                 # pronoun-with-context
            ("Burna Boy", "Burna Boy"),                     # bare-noun-phrase
            ("what's the capital of Mongolia", "Mongolia"),  # ordinary lookup form
        ]
        for text, expected in positive:
            got = kogane._classify_factual_entity(text)
            if got != expected:
                failures.append(f"{text!r}: expected {expected!r}, got {got!r}")

        negative_reasons = [
            ("what time is it", "self"),                    # self/machine question
            ("are you kogane", "self"),                     # self/machine question
            ("what's 2+2", "math"),                         # math
            ("what is 15 times 3", "math"),                 # math
            ("what's my exam date", "no-unknown-token"),     # stored-fact (all common words)
            ("what is love", "no-unknown-token"),            # common-words-only sentence
            ("what do you think about pineapple pizza", "excluded"),  # opinion
            ("write a poem about the ocean", "excluded"),    # creative writing
            ("play something else", "excluded"),             # no lookup form, has action verb
            ("this artist is great", "excluded"),            # statement (copula), not a question
            ("add this to my playlist", "excluded"),         # 5+ words, no lookup form
        ]
        for text, reason in negative_reasons:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                got = kogane._classify_factual_entity(text)
            if got is not None:
                failures.append(f"{text!r}: expected no grounding trigger, got {got!r}")
            log = buf.getvalue()
            if f"reason={reason}" not in log:
                failures.append(f"{text!r}: expected reason={reason!r} logged, got {log!r}")

        total = len(positive) + len(negative_reasons)
        if total < 14:
            failures.append(f"expected >=14 total cases, got {total}")

        # No MUSIC context at all -> a pronoun has nothing to resolve to.
        kogane._rt_music_state = None
        no_context = kogane._classify_factual_entity("who is this artist")
        if no_context is not None:
            failures.append(f"expected no resolution without MUSIC context, got {no_context!r}")
    finally:
        kogane._rt_music_state = orig_music_state
    return (not failures, "; ".join(failures))


def test_reaction_interjection_routing(kogane):
    """"noooo" ROUTING ticket: a short reaction/interjection to the
    assistant's OWN previous reply must never route into hard grounding
    as if it were a proper-noun entity to look up — confirmed live
    before this fix: 'noooo'/'nooo'/'ughhh'/'lmaooo'/'omggg'/'yesss'/
    'wtaf'/'hahaha'/'wow' were ALL misclassified as unknown-entity
    tokens (only 'wow' since fixed to fall under COMMON_WORDS is a false
    negative worth noting, not asserted on here). The classifier
    combines 3 weak signals (short, stretched-letter-or-known-stem,
    previous turn was the assistant's own reply) and requires >=2 — a
    genuine unknown entity ('Zzqorbliflorp') must still ground
    regardless of conversation state, and an identifier-shaped string
    ('www.georgebrown.ca/leah', which itself trips the stretched-letter
    signal via 'www.') must still report as reason=identifier, not
    reason=reaction."""
    import io, contextlib
    failures = []
    orig_history = list(kogane.conversation_history)
    try:
        kogane.conversation_history.clear()
        kogane.conversation_history.append({"role": "assistant", "content": "Done."})

        reactions = ["noooo", "nooo", "ughhh", "lmaooo", "omggg", "yesss",
                     "wtaf", "hahaha", "yesss!", "nooo.", "ok", "okay"]
        for text in reactions:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                got = kogane._classify_factual_entity(text)
            if got is not None:
                failures.append(f"{text!r}: expected a reaction to never ground, got {got!r}")
            elif "reason=reaction" not in buf.getvalue():
                failures.append(f"{text!r}: expected reason=reaction logged, got "
                                 f"{buf.getvalue()!r}")

        # A genuine unknown entity must still ground regardless of
        # conversation state (never over-broadened into a blanket
        # short-message suppressor).
        got_real = kogane._classify_factual_entity("Zzqorbliflorp")
        if got_real != "Zzqorbliflorp":
            failures.append(f"a genuine unknown entity must still ground, got {got_real!r}")

        # No prior assistant turn at all: only 2 of 3 signals still
        # possible (short + stretched/stem) — still enough to exclude,
        # since a bare interjection is never a real lookup regardless of
        # what came before.
        kogane.conversation_history.clear()
        got_cold = kogane._classify_factual_entity("noooo")
        if got_cold is not None:
            failures.append(f"a bare interjection with no prior turn at all must "
                             f"still be excluded, got {got_cold!r}")

        # Identifier-shaped text ('www.') trips the stretched-letter
        # signal too — the identifier classification must win first.
        kogane.conversation_history.append({"role": "assistant", "content": "Done."})
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            got_id = kogane._classify_factual_entity("www.georgebrown.ca/leah")
        if got_id is not None:
            failures.append(f"identifier-shaped text must never ground, got {got_id!r}")
        if "reason=identifier" not in buf2.getvalue():
            failures.append(f"expected reason=identifier (not reason=reaction) for "
                             f"identifier-shaped text, got {buf2.getvalue()!r}")
    finally:
        kogane.conversation_history.clear()
        kogane.conversation_history.extend(orig_history)
    return (not failures, "; ".join(failures))


def test_persona_voice_shared_by_grounding_synthesis(kogane):
    """"noooo" ROUTING ticket: persona-block parity — _GROUNDING_SYNTH_
    SYSTEM (the grounded-synthesis prompt) used to carry ZERO persona
    voice at all, reading nothing like Kogane. Both SYSTEM_PROMPT and
    _GROUNDING_SYNTH_SYSTEM must derive from the SAME _PERSONA_VOICE
    constant (single source of truth) rather than two independently-
    maintained texts that can silently drift apart."""
    failures = []
    if not kogane.SYSTEM_PROMPT.startswith(kogane._PERSONA_VOICE):
        failures.append("SYSTEM_PROMPT must start with the shared _PERSONA_VOICE")
    if kogane._PERSONA_VOICE not in kogane._GROUNDING_SYNTH_SYSTEM:
        failures.append("_GROUNDING_SYNTH_SYSTEM must include the shared "
                         "_PERSONA_VOICE, not a separately-written voice text")
    if "GROUND TRUTH:" not in kogane._GROUNDING_SYNTH_SYSTEM:
        failures.append("_GROUNDING_SYNTH_SYSTEM must still carry its own "
                         "constrained-restatement rules alongside the persona voice")
    return (not failures, "; ".join(failures))


def test_grounding_relevance_floor(kogane):
    """"noooo" ROUTING ticket: a basic relevance floor gates synthesis
    on a FRESH retrieval — a source whose title/URL/text never mentions
    the queried entity anywhere is refused (the not-found string, no
    model call), while a genuine profile passes even when the entity's
    own name falls OUTSIDE the extracted fact's ~40-char year-context
    window (the false-positive this floor's first design hit against a
    real 'Asake' fixture — checking the RAW source text, not just the
    windowed fact, fixes it)."""
    failures = []
    # Passes: entity named in the raw source text, even though the
    # windowed year-fact excerpt itself would NOT contain it.
    relevant_fetched = [
        {"url": "https://en.wikipedia.org/wiki/Asake", "domain": "en.wikipedia.org",
         "title": "Asake",
         "text": "Asake is a Nigerian singer known for Terminator, released in 2022."},
    ]
    if not kogane._passes_relevance_floor("Asake", relevant_fetched):
        failures.append("a source whose raw text names the entity must pass the floor")

    # Passes: entity named only in the raw text, generic title/URL
    # (the real wobblefrax test fixture's exact shape).
    generic_title_fetched = [
        {"url": "https://en.wikipedia.org/wiki/X", "domain": "en.wikipedia.org",
         "title": "X", "text": "Wobblefrax released Something in 2022 and 2023."},
    ]
    if not kogane._passes_relevance_floor("wobblefrax", generic_title_fetched):
        failures.append("a source whose raw TEXT names the entity must pass even "
                         "with a generic title/URL")

    # Fails: nothing about the entity anywhere in title/URL/text.
    irrelevant_fetched = [
        {"url": "https://example.com/unrelated-page", "domain": "example.com",
         "title": "Completely Unrelated Topic",
         "text": "This page discusses something entirely different."},
    ]
    if kogane._passes_relevance_floor("noooo", irrelevant_fetched):
        failures.append("a source that never mentions the entity anywhere must "
                         "fail the floor")

    # Wired into _run_hard_grounding: an irrelevant fresh retrieval
    # gets refused BEFORE any synthesis model call. The fetched text
    # must produce a NON-ZERO fact (a Title-Case phrase, here) so this
    # actually exercises the relevance floor, not the earlier
    # zero-facts guard — a fact about something else entirely is
    # exactly the shape a gibberish query's stray search hit would have.
    unrelated_but_nonzero_facts = [
        {"url": "https://example.com/unrelated-page", "domain": "example.com",
         "title": "Completely Unrelated Topic",
         "text": "This page discusses the Completely Unrelated Topic, "
                 "published in 2019."},
        {"url": "https://example.org/also-unrelated", "domain": "example.org",
         "title": "Completely Unrelated Topic",
         "text": "This page discusses the Completely Unrelated Topic, "
                 "published in 2019."},
    ]
    orig_db_path = kogane.DB_PATH
    orig_retrieve = kogane._retrieve_entity_sources
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_relevance_floor_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    try:
        kogane._db_init()
        kogane._retrieve_entity_sources = (
            lambda entity: ("other", unrelated_but_nonzero_facts))
        reply = kogane._run_hard_grounding("tell me about Zzqorbliflorptwo")
        if reply != "I couldn't find reliable information on Zzqorbliflorptwo.":
            failures.append(f"expected the honest not-found reply when the "
                             f"relevance floor fails, got {reply!r}")
    finally:
        kogane.DB_PATH = orig_db_path
        kogane._retrieve_entity_sources = orig_retrieve
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_grounding_excludes_own_facts_and_actions(kogane):
    """RUNBOOK 5.1 REGRESSION FIX: two confirmed live failures where G1
    grounding intercepted messages it should never have touched.
    (1) 'when is my dentist appointment' searched the web instead of
    recalling the stored fact 'Dentist appointment on September 3rd' —
    own-stored-fact exclusion must fire, but ONLY while the fact is
    actually present (removing it must restore normal lookup behavior,
    proving this isn't a blanket 'dentist' ban).
    (2) 'whatsapp Test Person' searched the web for a person to look up
    instead of routing to the contacts/call-launch action, because
    'whatsapp' is a service name, not a verb in _ACTION_VERBS, so the
    message reads as a bare noun phrase — must be excluded via its own
    gate match on the contacts/call tool group. Scoped to the bare-noun
    path only: 'tell me about spotify' has an explicit lookup-form
    marker and must keep grounding even though 'spotify' also gate-
    matches the music tools (regression guard for the earlier
    GROUNDING FIXES #9a fix)."""
    import io, contextlib
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_grounding_excl_")
    kogane.DB_PATH = os.path.join(tmp_dir, "test.db")
    kogane._db_init()
    try:
        # (2) action-tool-gate exclusion — no stored fact needed for this one.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            got = kogane._classify_factual_entity("whatsapp Test Person")
        if got is not None:
            failures.append(f"whatsapp action command: expected no grounding, got {got!r}")
        if "reason=action-tool" not in buf.getvalue():
            failures.append(f"whatsapp action command: expected reason=action-tool, got {buf.getvalue()!r}")

        # Regression guard: explicit lookup-form beats the action-tool gate.
        spotify_entity = kogane._classify_factual_entity("tell me about spotify")
        if spotify_entity != "spotify":
            failures.append(f"'tell me about spotify' must still ground, got {spotify_entity!r}")

        # (1) own-stored-fact exclusion — absent first (normal lookup should proceed).
        absent = kogane._classify_factual_entity("when is my dentist appointment")
        if absent != "dentist":
            failures.append(f"with no stored fact, expected normal grounding on 'dentist', got {absent!r}")

        # Now add the fact and confirm the exclusion fires.
        # Date derived from today: a hardcoded "September 3rd" went stale
        # after that date and got excluded as a past event, failing this
        # check for reasons unrelated to the exclusion under test.
        _future = datetime.now() + timedelta(days=30)
        kogane.db_add_fact(f"Dentist appointment on {_future:%B} {_future.day}")
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            present = kogane._classify_factual_entity("when is my dentist appointment")
        if present is not None:
            failures.append(f"with stored fact present, expected no grounding, got {present!r}")
        if "reason=own-stored-fact" not in buf2.getvalue():
            failures.append(f"expected reason=own-stored-fact logged, got {buf2.getvalue()!r}")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_pending_intent_detection_exclusions_table(kogane):
    """PENDING-INTENT STATE — DETECTION EXCLUSIONS (Ticket F, own owed
    test): the reported bug's own repro — a player-supplied email
    address answering a just-asked clarify question got sent to
    grounding and searched the web for "leah bernick georgebrown ca"
    instead of resolving the clarify. _is_identifier_like is the
    backstop that keeps an email/URL/phone-number/file-path/mostly-
    punctuation message from EVER reading as a factual-entity lookup,
    independent of the primary _pending_clarify short-circuit. Table
    covers all four identifier shapes plus a mostly-punctuation control,
    and confirms a genuine lookup right next to each shape still grounds
    normally (this isn't a blanket ban on messages containing an @ or a
    digit)."""
    import io, contextlib
    failures = []
    identifier_like = [
        "leah.bernick@georgebrown.ca",
        "contact me at leah.bernick@georgebrown.ca please",
        "https://georgebrown.ca/leah",
        "www.georgebrown.ca/leah",
        "+1 (416) 555 0192",   # no hyphen — a "555-0192" shape reads as
                                # subtraction to _MATH_RE, checked first
        "call 4165550192 now",
        "C:\\Users\\leah\\Documents\\file.txt",
        "\\\\server\\share\\file.txt",
        "/home/leah/notes.txt",
        "##!! -- ?? ::",       # mostly-punctuation, no words at all
    ]
    for text in identifier_like:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            got = kogane._classify_factual_entity(text)
        if got is not None:
            failures.append(f"{text!r}: expected no grounding (identifier-like), got {got!r}")
        if "reason=identifier" not in buf.getvalue():
            failures.append(f"{text!r}: expected reason=identifier logged, got {buf.getvalue()!r}")

    # Regression guard: a genuine lookup is unaffected by the new gate.
    still_grounds = kogane._classify_factual_entity("whos asake")
    if still_grounds != "asake":
        failures.append(f"identifier gate must not affect normal lookups, got {still_grounds!r}")

    if len(identifier_like) < 5:
        failures.append("expected >=5 identifier-shape cases")
    return (not failures, "; ".join(failures))


def test_pending_intent_topic_change_expiry(kogane):
    """PENDING-INTENT STATE — TOPIC CHANGE (Ticket F, own owed test):
    _dispatch's guard (other_gate_hit = _match_gated_tool_names(text) -
    {pending['tool']}) must drop a pending clarify SILENTLY when the
    next message clearly starts a DIFFERENT tool's request ("play burna
    boy" while compose_email is waiting for an address), but must NOT
    treat a message that answers the SAME pending tool's own gate (or
    matches no gate at all, e.g. a typed email address) as a topic
    change. Tests the exact pure predicate _dispatch uses, since
    KoganeWindow._dispatch itself isn't unit-testable (QWidget, no
    QApplication in this suite). NOTE: most _TOOL_GATES entries group
    SEVERAL tool names under one regex (e.g. compose_email shares its
    entry with send_email), so other_gate_hit stays non-empty even when
    the message matches the pending tool's OWN gate — set_reminder is
    the one SINGLETON-gated tool in the table, which is what lets case
    4 below genuinely prove "matched only my own gate -> no topic
    change" rather than just "matched nothing at all"."""
    failures = []
    cases = [
        # (pending_tool, next_message, expect_topic_change)
        ("compose_email", "play burna boy", True),           # different tool's gate
        ("compose_email", "remind me in 20 minutes", True),  # different tool's gate
        ("compose_email", "leah.bernick@georgebrown.ca", False),  # matches NO gate at all
        ("set_reminder", "remind me again in 20 minutes", False),  # matches ONLY its own (singleton) gate
        ("set_reminder", "play burna boy", True),             # different tool's gate
    ]
    for pending_tool, text, expect_change in cases:
        other_gate_hit = kogane._match_gated_tool_names(text) - {pending_tool}
        got_change = bool(other_gate_hit)
        if got_change != expect_change:
            failures.append(f"pending={pending_tool!r}, text={text!r}: "
                             f"expected topic_change={expect_change}, got {got_change} "
                             f"(other_gate_hit={other_gate_hit})")
    return (not failures, "; ".join(failures))


def test_typo_tolerance_grounding(kogane):
    """THREE BUGS FROM ONE TURN (TYPO TOLERANCE): a token absent from
    COMMON_WORDS but a close (>=0.85) difflib match to one is a TYPO,
    not an entity — "buisness" must never ground, whether alone (bare
    noun phrase) or inside a longer lookup ("what is my buisness
    plan"). REGRESSION GUARD: this must never suppress a genuine short
    entity name that happens to fuzzy-match a common word by
    coincidence — "asake" (~"shake") and capitalized "Burna" (~"burn")
    both still ground normally, since capitalization is a deliberate
    signal that always wins over the typo heuristic (see
    _is_unknown_token)."""
    import io, contextlib
    failures = []
    typo_cases = [
        ("buisness", "buisness", "business"),
        ("what is my buisness plan", "buisness", "business"),
    ]
    for text, tok, word in typo_cases:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            got = kogane._classify_factual_entity(text)
        if got is not None:
            failures.append(f"{text!r}: expected no grounding (typo), got {got!r}")
        expected_log = f"reason=typo '{tok}' ~ '{word}'"
        if expected_log not in buf.getvalue():
            failures.append(f"{text!r}: expected {expected_log!r} logged, got {buf.getvalue()!r}")

    still_asake = kogane._classify_factual_entity("whos asake")
    if still_asake != "asake":
        failures.append(f"typo tolerance must not suppress real entity 'asake', got {still_asake!r}")
    still_burna = kogane._classify_factual_entity("Burna Boy")
    if still_burna != "Burna Boy":
        failures.append(f"typo tolerance must not suppress 'Burna Boy', got {still_burna!r}")

    if kogane._typo_match("buisness") != "business":
        failures.append("expected _typo_match('buisness') == 'business'")
    if kogane._typo_match("asake") is not None:
        failures.append(f"expected no typo match for 'asake', got {kogane._typo_match('asake')!r}")
    if not kogane._is_unknown_token("Burna"):
        failures.append("a capitalized token fuzzy-matching a common word must still "
                         "count as unknown")
    return (not failures, "; ".join(failures))


def test_complaint_feedback_never_grounds(kogane):
    """THREE BUGS FROM ONE TURN (COMPLAINTS NEVER GROUND): the exact
    reported bug — "didnt past eit" (a typo'd complaint that a note
    never got written) was answered "I couldn't find reliable
    information on didnt past eit." A short message (<8 words) matching
    a complaint/feedback pattern must never ground, regardless of any
    typo inside it. A LONGER message using the same word as ordinary
    content, or one with no complaint pattern at all, is unaffected."""
    import io, contextlib
    failures = []
    complaints = [
        "didnt past eit", "doesnt work", "not working", "nothing happened",
        "it failed", "that's wrong", "still nothing", "try again",
        "it broke", "no it didn't",
    ]
    for text in complaints:
        if not kogane._is_complaint_feedback(text):
            failures.append(f"{text!r}: expected _is_complaint_feedback True")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            got = kogane._classify_factual_entity(text)
        if got is not None:
            failures.append(f"{text!r}: expected no grounding (feedback), got {got!r}")
        if "reason=feedback" not in buf.getvalue():
            failures.append(f"{text!r}: expected reason=feedback logged, got {buf.getvalue()!r}")

    # Word-count gate: the same word as ordinary content in a LONGER
    # message must not be misread as feedback about the previous turn.
    long_msg = "tell me why the plan for the new product launch still needs more work"
    if kogane._is_complaint_feedback(long_msg):
        failures.append(f"a long message must not trigger the feedback gate: {long_msg!r}")

    # A normal short lookup with none of the complaint words is unaffected.
    still_grounds = kogane._classify_factual_entity("whos asake")
    if still_grounds != "asake":
        failures.append(f"the feedback gate must not affect normal lookups, got {still_grounds!r}")

    if len(complaints) < 8:
        failures.append("expected >=8 complaint-phrase cases")
    return (not failures, "; ".join(failures))


def test_make_note_fastpath(kogane):
    """THREE BUGS FROM ONE TURN (NOTES GO IN A FILE, NOT A BLANK APP):
    the reported bug — "make a note on notepad to my buisness to keep
    track" asked for content, researched what "business note" meant,
    then opened an empty Notepad and claimed success. A note request
    must be matched deterministically and routed to create_document
    (doc_type=txt), NEVER open_app — with supplied content used
    verbatim, or a short starter template for a topic-only request."""
    failures = []

    match_cases = [
        ("make a note on notepad to my buisness to keep track",
         ("topic", "my buisness to keep track")),
        ("make a note that says buy milk and eggs",
         ("content", "buy milk and eggs")),
        ("take a note about my workout routine",
         ("topic", "my workout routine")),
        ("write a note: call the dentist", ("content", "call the dentist")),
        ("make a note", ("bare", "")),
        ("make a note in notepad", ("bare", "")),
        # COMPOUND-COMMAND CASE (COMPOUND COMMANDS DROPPED BY SHORT-CIRCUIT,
        # section 5 item 4): "open notepad and add X" must route here too,
        # never to a bare open_app with nowhere for "add" to go.
        ("open my notepad and add my details", ("topic", "my details")),
        ("open the notepad and write my grocery list",
         ("topic", "my grocery list")),
    ]
    for text, expected in match_cases:
        got = kogane._match_make_note_fastpath(text)
        if got != expected:
            failures.append(f"{text!r}: expected {expected!r}, got {got!r}")

    negative_cases = ["open notepad", "play burna boy", "what's a note"]
    for text in negative_cases:
        got = kogane._match_make_note_fastpath(text)
        if got is not None:
            failures.append(f"{text!r}: expected no note-fastpath match, got {got!r}")

    if kogane._note_filename_stem("my buisness to keep track") != "buisness-to-keep-track-notes":
        failures.append("unexpected filename stem for a topic phrase")
    if kogane._note_filename_stem("") != "note":
        failures.append("expected 'note' as the fallback stem for an empty topic")

    starter = kogane._starter_note_content("my workout routine")
    if not starter.startswith("# My workout routine"):
        failures.append(f"expected a titled starter note, got {starter[:40]!r}")
    for heading in ("## Overview", "## Details", "## To-do"):
        if heading not in starter:
            failures.append(f"expected {heading!r} in the starter template")

    # End-to-end: the fastpath's own filename/content choice actually
    # produces a real file via create_document — never a blank app.
    orig_docs_dir = kogane.DOCS_DIR
    orig_startfile = kogane.os.startfile
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_make_note_")
    kogane.DOCS_DIR = tmp_dir
    opened = []
    kogane.os.startfile = lambda target: opened.append(target)
    try:
        kind, payload = kogane._match_make_note_fastpath(
            "make a note on notepad to my buisness to keep track")
        content = kogane._starter_note_content(payload)
        filename = kogane._note_filename_stem(payload)
        result = kogane.tool_create_document(filename, content, "txt")
        if "Could not create" in result or "[FILE:" not in result:
            failures.append(f"expected a real file to be created, got {result!r}")
        if not opened or not opened[-1].endswith(".txt"):
            failures.append(f"expected the saved .txt file to open, opened={opened}")
        written = os.path.join(tmp_dir, "buisness-to-keep-track-notes.txt")
        if not os.path.isfile(written):
            failures.append(f"expected {written!r} to exist on disk")
    finally:
        kogane.DOCS_DIR = orig_docs_dir
        kogane.os.startfile = orig_startfile
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_three_bugs_one_turn(kogane):
    checks = [
        ("typo tolerance in grounding detection", test_typo_tolerance_grounding(kogane)),
        ("complaints/feedback never ground", test_complaint_feedback_never_grounds(kogane)),
        ("make-a-note fastpath (never open_app)", test_make_note_fastpath(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def test_agreement_scoring(kogane):
    """G1 AGREEMENT SCORING: >=2 independent domains on the same value ->
    stated plainly; exactly 1 -> hedged; >1 DISTINCT value for the same
    slot across domains -> a conflict (never picked silently); zero
    candidates -> everything empty."""
    failures = []

    two_source = [
        {"template": "released in ____", "value": "2022", "text": "released in 2022", "domain": "a.com"},
        {"template": "released in ____", "value": "2022", "text": "released in 2022", "domain": "b.com"},
    ]
    plain, hedged, conflicts, domains = kogane._score_ground_truth(two_source)
    if len(plain) != 1 or len(hedged) != 0 or len(conflicts) != 0:
        failures.append(f"2-source agreement: expected 1 plain fact, got "
                         f"plain={plain} hedged={hedged} conflicts={conflicts}")
    if domains != {"a.com", "b.com"}:
        failures.append(f"2-source agreement: unexpected domains {domains}")

    one_source = [
        {"template": "released in ____", "value": "2022", "text": "released in 2022", "domain": "a.com"},
    ]
    plain2, hedged2, conflicts2, _ = kogane._score_ground_truth(one_source)
    if len(hedged2) != 1 or plain2 or conflicts2:
        failures.append(f"1-source: expected 1 hedged fact only, got "
                         f"plain={plain2} hedged={hedged2} conflicts={conflicts2}")

    conflicting = [
        {"template": "founded in ____", "value": "2001", "text": "founded in 2001", "domain": "a.com"},
        {"template": "founded in ____", "value": "2004", "text": "founded in 2004", "domain": "b.com"},
    ]
    plain3, hedged3, conflicts3, _ = kogane._score_ground_truth(conflicting)
    if len(conflicts3) != 1 or plain3 or hedged3:
        failures.append(f"conflict: expected 1 conflict entry only, got "
                         f"plain={plain3} hedged={hedged3} conflicts={conflicts3}")
    block = kogane._render_ground_truth_block(plain3, hedged3, conflicts3)
    if "DISAGREEMENT" not in block or "2001" not in block or "2004" not in block:
        failures.append(f"conflict block must surface BOTH values, got {block!r}")

    plain4, hedged4, conflicts4, domains4 = kogane._score_ground_truth([])
    if plain4 or hedged4 or conflicts4 or domains4:
        failures.append(f"zero candidates: expected everything empty, got "
                         f"{plain4} {hedged4} {conflicts4} {domains4}")

    render_check = kogane._render_ground_truth_block(
        [{"text": "released in 2022", "domains": {"a.com", "b.com"}}],
        [{"text": "founded by Jane Doe", "domains": {"c.com"}}], [])
    if "confirmed by" not in render_check or "reported as" not in render_check:
        failures.append(f"plain/hedged rendering missing expected phrasing: {render_check!r}")
    return (not failures, "; ".join(failures))


def test_claim_strip(kogane):
    """G1 POST-HOC CLAIM STRIP: a title/number the model adds beyond the
    ground truth block gets its sentence dropped and logged; supported
    content survives untouched."""
    import io, contextlib
    failures = []
    block = "- Sungba (confirmed by en.wikipedia.org, rollingstone.com)\n- reported as: Mr. Money With The Vibe released in 2022 (per en.wikipedia.org only)"

    fabricated = 'His hits include "Sungba" and "Soweto", released in 2019.'
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fixed, n = kogane._strip_unsupported_claims(fabricated, block)
    if n == 0:
        failures.append("expected at least one unsupported claim stripped")
    if "Soweto" in fixed or "2019" in fixed:
        failures.append(f"invented claims must not survive, got {fixed!r}")
    if "stripped 'Soweto'" not in buf.getvalue() or "no match in" not in buf.getvalue():
        failures.append(f"expected a claim-strip log line naming the claim and fact "
                         f"count, got {buf.getvalue()!r}")

    honest = "His hit Sungba was released as part of Mr. Money With The Vibe in 2022."
    fixed2, n2 = kogane._strip_unsupported_claims(honest, block)
    if n2 != 0 or fixed2 != honest:
        failures.append(f"a reply fully supported by the block must be untouched, "
                         f"got n={n2} fixed={fixed2!r}")
    return (not failures, "; ".join(failures))


def test_entity_type_and_subqueries(kogane):
    """Entity type drives which sub-queries get run — musician gets
    explicit discography-structured queries (RECALL FIX #2a: album list,
    release years, singles chart, biography — back to 4 now that search
    no longer spends Groq tokens by default), everything else gets the
    generic 3-query set (unchanged, no reported recall gap there)."""
    failures = []
    musician_type = kogane._classify_entity_type(
        ["Asake - Wikipedia, the free encyclopedia (singer, discography)",
         "Asake albums and songs | Rapper biography"])
    if musician_type != "musician":
        failures.append(f"expected 'musician', got {musician_type!r}")
    other_type = kogane._classify_entity_type(["Some completely unrelated page title"])
    if other_type != "other":
        failures.append(f"expected 'other' with no keyword hits, got {other_type!r}")

    musician_qs = kogane._entity_subqueries("Asake", "musician")
    if (len(musician_qs) != 4 or not any("discography" in q for q in musician_qs)
            or not any("release years" in q for q in musician_qs)
            or not any("singles chart" in q for q in musician_qs)):
        failures.append(f"unexpected musician sub-queries: {musician_qs}")
    other_qs = kogane._entity_subqueries("Acme Corp", "company")
    if len(other_qs) != 3 or not any("biography" in q for q in other_qs):
        failures.append(f"unexpected generic sub-queries: {other_qs}")
    return (not failures, "; ".join(failures))


def test_entity_cache_roundtrip(kogane):
    """CACHE FIRST: a cache hit within ENTITY_TTL_DAYS skips retrieval
    entirely; "refresh" forces a re-fetch even on a fresh cache row."""
    import tempfile
    failures = []
    orig_db_path = kogane.DB_PATH
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_entitycache_")
    kogane.DB_PATH = kogane.os.path.join(tmp_dir, "test_kogane.db")
    try:
        kogane._db_init()
        kogane.db_save_entity_profile(
            "asake", {"block": "- Sungba (confirmed by a.com, b.com)",
                      "n_facts": 1, "n_conflicts": 0, "domains": ["a.com", "b.com"]},
            ["a.com", "b.com"])
        cached = kogane.db_get_entity_profile("asake")
        if cached is None or cached["profile"]["n_facts"] != 1:
            failures.append(f"expected a cached profile round-trip, got {cached}")
        missing = kogane.db_get_entity_profile("no-such-entity")
        if missing is not None:
            failures.append(f"expected None for an uncached entity, got {missing}")

        orig_retrieve = kogane._retrieve_entity_sources
        orig_client = kogane.groq_client
        called = []
        kogane._retrieve_entity_sources = lambda entity: (called.append(entity) or ("other", []))
        try:
            import io, contextlib
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                reply = kogane._run_hard_grounding("tell me about asake")
            if called:
                failures.append("cache hit must skip _retrieve_entity_sources entirely")
            if "cache hit" not in buf.getvalue():
                failures.append(f"expected a cache-hit log line, got {buf.getvalue()!r}")
            if reply is None or "Sungba" not in reply and "sungba" not in reply.lower():
                # synthesis is mocked out below in the end-to-end test; here we
                # only care that retrieval was skipped, so accept any non-crash
                pass

            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                kogane._run_hard_grounding("info on asake, refresh")
            if "asake" not in called:
                failures.append("'refresh' must force a fresh retrieval even with a cache hit")
        finally:
            kogane._retrieve_entity_sources = orig_retrieve
            kogane.groq_client = orig_client
    finally:
        kogane.DB_PATH = orig_db_path
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_hard_grounding_nothing_usable(kogane):
    """NOTHING USABLE -> NO MODEL CALL AT ALL: retrieval finding zero
    facts must return the exact honest line, with the synthesis model
    never invoked."""
    import tempfile, shutil
    failures = []
    orig_db_path = kogane.DB_PATH
    orig_retrieve = kogane._retrieve_entity_sources
    orig_client = kogane.groq_client
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_nothingusable_")
    kogane.DB_PATH = kogane.os.path.join(tmp_dir, "test_kogane.db")
    try:
        kogane._db_init()
        kogane._retrieve_entity_sources = lambda entity: ("other", [])
        kogane.groq_client = FakeGroqClient([])  # any call here raises immediately
        reply = kogane._run_hard_grounding("who is zzqorbliflorp")
        if reply != "I couldn't find reliable information on zzqorbliflorp.":
            failures.append(f"unexpected honest reply: {reply!r}")
        if kogane.groq_client.chat.completions.calls:
            failures.append("the synthesis model must never be called when nothing was found")
    finally:
        kogane.DB_PATH = orig_db_path
        kogane._retrieve_entity_sources = orig_retrieve
        kogane.groq_client = orig_client
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_hard_grounding_synthesis_and_strip(kogane):
    """SYNTHESIZE UNDER CONSTRAINT + POST-HOC CLAIM STRIP, wired together:
    real (fake) sources with agreeing facts feed a mocked synthesis call
    that also tries to sneak in a fabricated title — the final reply
    must have the fabrication stripped and the confirmed fact intact."""
    import tempfile, shutil, io, contextlib
    failures = []
    orig_db_path = kogane.DB_PATH
    orig_retrieve = kogane._retrieve_entity_sources
    orig_client = kogane.groq_client
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_synthstrip_")
    kogane.DB_PATH = kogane.os.path.join(tmp_dir, "test_kogane.db")
    try:
        kogane._db_init()
        fetched = [
            {"url": "https://en.wikipedia.org/wiki/Asake", "domain": "en.wikipedia.org",
             "title": "Asake", "text": "Mr. Money With The Vibe was released in 2022 to acclaim."},
            {"url": "https://www.rollingstone.com/asake", "domain": "rollingstone.com",
             "title": "Asake profile", "text": "Mr. Money With The Vibe was released in 2022 to acclaim."},
        ]
        kogane._retrieve_entity_sources = lambda entity: ("musician", fetched)
        fabricated_answer = ('Asake released "Mr. Money With The Vibe" in 2022, and also '
                              'dropped a surprise single called "Soweto" the same year.')
        kogane.groq_client = FakeGroqClient([_FakeMessage(content=fabricated_answer)])

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            reply = kogane._run_hard_grounding("tell me about asake")
        log = buf.getvalue()

        if "Soweto" in reply:
            failures.append(f"fabricated title must be stripped from the final reply: {reply!r}")
        if "2022" not in reply:
            failures.append(f"the confirmed, agreeing fact must survive: {reply!r}")
        if "ground truth:" not in log:
            failures.append(f"expected a ground-truth telemetry line, got {log!r}")
        if "domains=2" not in log:
            failures.append(f"expected domains=2 in the grounding telemetry, got {log!r}")
        if f"model={kogane.CHAT_MODEL_ESCALATED}" not in log:
            failures.append(f"expected the escalated model named in telemetry, got {log!r}")
        cached = kogane.db_get_entity_profile("asake")
        if cached is None:
            failures.append("a successful lookup must be cached for next time")
    finally:
        kogane.DB_PATH = orig_db_path
        kogane._retrieve_entity_sources = orig_retrieve
        kogane.groq_client = orig_client
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_hard_grounding_via_ask_groq(kogane):
    """END-TO-END: a FACTUAL-ENTITY turn short-circuits ask_groq entirely
    — the normal tool-calling loop's queued model round is never
    consumed, proving the pipeline returns BEFORE the model ever sees
    the question unconstrained. Also covers mid-playback pronoun
    resolution (MUSIC context, never Spotify-as-discography-source)."""
    import tempfile, shutil, io, contextlib
    failures = []
    orig_db_path = kogane.DB_PATH
    orig_retrieve = kogane._retrieve_entity_sources
    orig_client = kogane.groq_client
    orig_music_state = kogane._rt_music_state
    kogane.conversation_history.clear()
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_hg_askgroq_")
    kogane.DB_PATH = kogane.os.path.join(tmp_dir, "test_kogane.db")
    try:
        kogane._db_init()
        kogane._rt_music_state = "Terminator by Asake"
        fetched = [
            {"url": "https://en.wikipedia.org/wiki/Asake", "domain": "en.wikipedia.org",
             "title": "Asake", "text": "Asake is a Nigerian singer known for Terminator, released in 2022."},
            {"url": "https://www.bbc.com/asake", "domain": "bbc.com",
             "title": "Asake", "text": "Asake is a Nigerian singer known for Terminator, released in 2022."},
        ]
        retrieved_for = []
        kogane._retrieve_entity_sources = (
            lambda entity: (retrieved_for.append(entity) or ("musician", fetched)))
        # Only ONE queued round: if the normal tool-loop ran at all, it
        # would try to pop a SECOND round and the fake client would raise.
        client = FakeGroqClient([_FakeMessage(content="Asake is known for Terminator, released in 2022.")])
        kogane.groq_client = client
        reply = kogane.ask_groq("who is this artist", "who is this artist", _noop, _noop)
        if "Terminator" not in reply or "2022" not in reply:
            failures.append(f"expected the grounded facts in the reply, got {reply!r}")
        if len(client.chat.completions.calls) != 1:
            failures.append(f"expected exactly 1 model call (the constrained synthesis "
                             f"only), got {len(client.chat.completions.calls)}")
        if client.chat.completions.calls[0].get("model") != kogane.CHAT_MODEL_ESCALATED:
            failures.append("the synthesis call must use CHAT_MODEL_ESCALATED regardless "
                             "of I3 escalation")
        if not retrieved_for or retrieved_for[0].lower() != "asake":
            failures.append(f"pronoun must resolve to 'Asake' via MUSIC context, "
                             f"got {retrieved_for}")
        if kogane.conversation_history[-1]["role"] != "assistant":
            failures.append("the grounded reply must still be recorded in history")
    finally:
        kogane.DB_PATH = orig_db_path
        kogane._retrieve_entity_sources = orig_retrieve
        kogane.groq_client = orig_client
        kogane._rt_music_state = orig_music_state
        kogane.conversation_history.clear()
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_hard_grounding_exclusions_pass_through(kogane):
    """Exclusion probes (math, time, own stored fact) must NOT short-
    circuit ask_groq — the normal tool-calling loop still runs and its
    queued round gets consumed normally."""
    failures = []
    orig_client = kogane.groq_client
    kogane.conversation_history.clear()
    try:
        for text in ("what's 2+2", "what time is it", "what's my exam date"):
            round1 = [text_chunk(f"(answered normally: {text})"), finish_chunk("stop")]
            client = FakeGroqClient([round1])
            kogane.groq_client = client
            reply = kogane.ask_groq(text, text, _noop, _noop)
            if len(client.chat.completions.calls) != 1:
                failures.append(f"{text!r}: expected the normal loop to run "
                                 f"(1 model call), got {len(client.chat.completions.calls)}")
            if reply != f"(answered normally: {text})":
                failures.append(f"{text!r}: unexpected reply {reply!r}")
    finally:
        kogane.groq_client = orig_client
        kogane.conversation_history.clear()
    return (not failures, "; ".join(failures))


# ── STEP 2: GROUNDING RATE-LIMIT THROTTLE + PROVIDER SPLIT ──────────────
def test_grounding_synthesis_provider_selection(kogane):
    """PROVIDER BUG FIX: grounding synthesis must go through whichever
    client _effective_chat_client() resolves to (OpenRouter when
    CHAT_PROVIDER='openrouter'), never groq_client unconditionally — the
    old hardcoded groq_client call meant synthesis competed with
    compound-mini's OWN search calls for the identical Groq TPM budget,
    which is what starved the eval's live run to 0% recall/0% grounded.
    Only compound-mini SEARCH stays on groq_client (it's Groq-specific);
    this test proves synthesis does NOT."""
    import io, contextlib
    failures = []
    orig_provider = kogane.CHAT_PROVIDER
    orig_chat_client = kogane.chat_client
    orig_groq_client = kogane.groq_client
    try:
        kogane.CHAT_PROVIDER = "openrouter"
        openrouter_fake = FakeGroqClient([_FakeMessage(content="Asake is a Nigerian singer.")])
        kogane.chat_client = openrouter_fake

        class _MustNotBeCalled:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kwargs):
                        raise AssertionError("synthesis must not call groq_client "
                                              "when CHAT_PROVIDER='openrouter'")
        kogane.groq_client = _MustNotBeCalled()

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            reply = kogane._synthesize_grounded_reply(
                "Asake", "who is asake",
                "- Nigerian singer (confirmed by a.com, b.com)", {"a.com", "b.com"})
        if len(openrouter_fake.chat.completions.calls) != 1:
            failures.append(f"expected exactly 1 call on the OpenRouter-standin client, "
                             f"got {len(openrouter_fake.chat.completions.calls)}")
        if "Asake is a Nigerian singer" not in reply:
            failures.append(f"expected the OpenRouter reply content, got {reply!r}")
        if "synthesis stage provider=openrouter" not in buf.getvalue():
            failures.append(f"expected a synthesis-stage provider log line, got {buf.getvalue()!r}")

        # CHAT_PROVIDER='groq' (chat_client never built, same as every
        # existing test) -> falls back to groq_client, logged as 'groq'.
        kogane.CHAT_PROVIDER = "groq"
        kogane.chat_client = None
        kogane.groq_client = FakeGroqClient([_FakeMessage(content="Grounded via groq.")])
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            reply2 = kogane._synthesize_grounded_reply(
                "Asake", "who is asake",
                "- Nigerian singer (confirmed by a.com, b.com)", {"a.com", "b.com"})
        if "synthesis stage provider=groq" not in buf2.getvalue():
            failures.append(f"expected provider=groq when CHAT_PROVIDER='groq', "
                             f"got {buf2.getvalue()!r}")
        if "Grounded via groq" not in reply2:
            failures.append(f"expected the groq-path reply content, got {reply2!r}")
    finally:
        kogane.CHAT_PROVIDER = orig_provider
        kogane.chat_client = orig_chat_client
        kogane.groq_client = orig_groq_client
    return (not failures, "; ".join(failures))


def test_groq_tpm_pacer_budget(kogane):
    """TPM PACER: before every compound-mini search, project spend
    against the trailing-60s GROQ_TPM_BUDGET and sleep until the window
    clears rather than firing straight into a 429 — this is what the
    eval's live run needed (10 entities x 4 sub-queries in quick
    succession blew the 8000 TPM cap before a single page fetch
    succeeded)."""
    import io, contextlib
    failures = []
    orig_log = list(kogane._groq_tpm_log)
    orig_sleep = kogane._time.sleep
    sleeps = []
    kogane._time.sleep = lambda s: sleeps.append(s)
    try:
        now = kogane._time.time()

        # Near-budget spend well within the trailing 60s -> must pace.
        kogane._groq_tpm_log[:] = [(now - 10, 6500)]
        sleeps.clear()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            kogane._groq_tpm_pace()
        if len(sleeps) != 1:
            failures.append(f"expected exactly one paced sleep, got {sleeps}")
        elif not (49.0 <= sleeps[0] <= 51.0):
            failures.append(f"expected a ~50.2s wait (60 - 10 elapsed + 0.2), got {sleeps[0]}")
        if "pacer: waiting" not in buf.getvalue() or "6500/7000 TPM" not in buf.getvalue():
            failures.append(f"expected a pacer log line naming spend/budget, got {buf.getvalue()!r}")

        # Comfortably under budget -> no pacing at all.
        kogane._groq_tpm_log[:] = [(now - 5, 1000)]
        sleeps.clear()
        kogane._groq_tpm_pace()
        if sleeps:
            failures.append(f"must not pace when well under budget, got sleeps={sleeps}")

        # An entry OUTSIDE the trailing 60s window must be purged and
        # never count toward spend, even though it would blow budget if it did.
        kogane._groq_tpm_log[:] = [(now - 90, 6900)]
        sleeps.clear()
        kogane._groq_tpm_pace()
        if sleeps:
            failures.append(f"a >60s-old entry must be purged, not paced against, got {sleeps}")
        if kogane._groq_tpm_log:
            failures.append(f"expired entries must be purged from the log, got {kogane._groq_tpm_log}")

        # _groq_tpm_record appends a fresh (timestamp, tokens) entry.
        kogane._groq_tpm_log[:] = []
        kogane._groq_tpm_record(1234)
        if len(kogane._groq_tpm_log) != 1 or kogane._groq_tpm_log[0][1] != 1234:
            failures.append(f"expected one recorded entry of 1234 tokens, "
                             f"got {kogane._groq_tpm_log}")
    finally:
        kogane._groq_tpm_log[:] = orig_log
        kogane._time.sleep = orig_sleep
    return (not failures, "; ".join(failures))


def test_compound_search_urls_paces_records_and_retries_tpm(kogane):
    """END-TO-END: _compound_search_urls paces before firing, records
    the (estimated, since compound-mini doesn't report usage up front)
    token spend after, and retries ONCE on a short TPM 429 via the
    SAME helper vision's short-TPM-burst fix uses — never a duplicate
    retry implementation."""
    import io, contextlib
    failures = []
    orig_client = kogane.groq_client
    orig_log = list(kogane._groq_tpm_log)
    orig_sleep = kogane._time.sleep
    try:
        kogane._groq_tpm_log[:] = []
        kogane._time.sleep = lambda s: None

        message = _FakeMessage(content="")
        message.executed_tools = [
            {"search_results": {"results": [{"url": "https://en.wikipedia.org/wiki/Asake",
                                              "title": "Asake"}]}}]
        kogane.groq_client = FakeGroqClient([message])
        urls = kogane._groq_compound_search_urls("asake discography albums")
        if not urls or urls[0]["url"] != "https://en.wikipedia.org/wiki/Asake":
            failures.append(f"expected the fake search result to come through, got {urls}")
        if len(kogane._groq_tpm_log) != 1 or kogane._groq_tpm_log[0][1] != kogane._GROQ_TPM_ESTIMATE_TOKENS:
            failures.append(f"expected one recorded entry at the estimate "
                             f"({kogane._GROQ_TPM_ESTIMATE_TOKENS} tokens, no real usage on "
                             f"the fake response), got {kogane._groq_tpm_log}")

        # A short TPM 429 retries once and succeeds.
        kogane._groq_tpm_log[:] = []
        retry_message = _FakeMessage(content="")
        retry_message.executed_tools = [
            {"search_results": {"results": [{"url": "https://www.rollingstone.com/asake",
                                              "title": "Asake profile"}]}}]
        kogane.groq_client = FakeGroqClient(
            [_FakeRateLimitError(wait="8s", limit_type="TPM"), retry_message])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            urls2 = kogane._groq_compound_search_urls("asake biography")
        if not urls2 or urls2[0]["url"] != "https://www.rollingstone.com/asake":
            failures.append(f"expected the retry's result after a short TPM 429, got {urls2}")
        if "grounding search TPM 429" not in buf.getvalue():
            failures.append(f"expected the shared TPM-retry log line, got {buf.getvalue()!r}")
    finally:
        kogane.groq_client = orig_client
        kogane._groq_tpm_log[:] = orig_log
        kogane._time.sleep = orig_sleep
    return (not failures, "; ".join(failures))


class _FakeExecutedTool:
    """Mimics the REAL groq SDK's Pydantic ExecutedTool shape (confirmed
    live against the actual API — see _parse_search_output_text): NO
    .get() method (unlike the plain-dict fakes elsewhere in this file),
    search_results is normally None, and the real (title, url) data
    lives in .output as a freeform text blob. The old code's
    tool.get("search_results") would AttributeError on an object shaped
    like this, silently caught by _compound_search_urls's broad except
    and returning [] — exactly what made the eval's live run never see
    a single real page fetch, independent of any throttling."""
    def __init__(self, output=None, search_results=None):
        self.output = output
        self.search_results = search_results


def test_parse_search_output_text(kogane):
    """_parse_search_output_text against the REAL output shape (live-
    captured, trimmed): repeated Title:/URL:/Content:/Score: blocks with
    no structured JSON at all."""
    failures = []
    sample = (
        "Title: Tems' biography: age, height, real name, boyfriend, state of ...\n"
        "URL: https://www.legit.ng/ask-legit/biographies/1513606-tems-biography\n"
        "Content: Tems is a Nigerian singer, songwriter, and record producer.\n\n"
        "Title: Tems\n"
        "URL: https://en.wikipedia.org/wiki/Tems\n"
        "Content: Temilade Anna Openiyi, known professionally as Tems...\n"
        "Score: 0.8650\n\n"
        "Title: Tems - Biography\n"
        "URL: https://www.imdb.com/name/nm12478182/bio\n"
        "Content: well known as Tems, is a Nigerian singer...\n"
        "Score: 0.8591\n"
    )
    parsed = kogane._parse_search_output_text(sample)
    urls = [p["url"] for p in parsed]
    if urls != ["https://www.legit.ng/ask-legit/biographies/1513606-tems-biography",
                "https://en.wikipedia.org/wiki/Tems",
                "https://www.imdb.com/name/nm12478182/bio"]:
        failures.append(f"expected all 3 (title,url) pairs in order, got {parsed}")
    if parsed and parsed[1]["title"] != "Tems":
        failures.append(f"expected title 'Tems' for the second entry, got {parsed[1]!r}")
    if kogane._parse_search_output_text("") != []:
        failures.append("empty text must parse to an empty list, not raise")
    if kogane._parse_search_output_text(None) != []:
        failures.append("None text must parse to an empty list, not raise")
    return (not failures, "; ".join(failures))


def test_compound_search_urls_real_pydantic_shape(kogane):
    """END-TO-END against the REAL executed_tools shape (_FakeExecutedTool,
    not a dict): _compound_search_urls must extract URLs from .output's
    text blob, since real responses populate that and leave
    search_results None. This is the actual root cause the eval's 0%
    recall traced back to, independent of the TPM throttle fix."""
    failures = []
    orig_client = kogane.groq_client
    orig_log = list(kogane._groq_tpm_log)
    try:
        kogane._groq_tpm_log[:] = []
        message = _FakeMessage(content="")
        message.executed_tools = [_FakeExecutedTool(
            output=("Title: Tems\nURL: https://en.wikipedia.org/wiki/Tems\n"
                     "Content: Nigerian singer...\nScore: 0.9\n\n"
                     "Title: Tems - Biography\nURL: https://www.imdb.com/name/nm12478182/bio\n"
                     "Content: more bio text\n"))]
        kogane.groq_client = FakeGroqClient([message])
        urls = kogane._groq_compound_search_urls("tems biography")
        got = [u["url"] for u in urls]
        if got != ["https://en.wikipedia.org/wiki/Tems", "https://www.imdb.com/name/nm12478182/bio"]:
            failures.append(f"expected both real-shape URLs extracted, got {urls}")
    finally:
        kogane.groq_client = orig_client
        kogane._groq_tpm_log[:] = orig_log
    return (not failures, "; ".join(failures))


def test_extract_candidate_facts_normalizes_unicode_whitespace(kogane):
    """STEP 2 LIVE FINDING: trafilatura extraction from real pages can
    keep non-ASCII space characters (e.g. Wikipedia's U+202F NARROW
    NO-BREAK SPACE between initials — confirmed live on Tems' own
    Wikipedia page: "Temilade Anna Openiyi"). Left un-
    normalized, that name lands in the ground truth block with those
    exact bytes while the model's synthesis re-emits it with ordinary
    ASCII spaces — the post-hoc claim-strip's substring check then never
    finds a match and strips an ACTUALLY-supported claim as if
    fabricated. _extract_candidate_facts must normalize to plain spaces,
    same as its year-context path already does."""
    failures = []
    fetched = [{"domain": "en.wikipedia.org", "url": "https://en.wikipedia.org/wiki/Tems",
                "title": "Tems",
                "text": "Born Temilade Anna Openiyi, known professionally as Tems."}]
    candidates = kogane._extract_candidate_facts(fetched)
    values = [c["value"] for c in candidates]
    if not any("Temilade Anna Openiyi" in v for v in values):
        failures.append(f"expected the name normalized to plain ASCII spaces, got {values}")
    if any(" " in v for v in values):
        failures.append(f"a non-ASCII space character leaked into a candidate value: {values}")

    # End-to-end: the ground truth block built from this candidate must
    # match a plain-ASCII-space reply, so claim-strip does NOT remove it.
    plain, hedged, conflicts, domains = kogane._score_ground_truth(candidates * 2)
    block = kogane._render_ground_truth_block(plain, hedged, conflicts)
    reply, n_stripped = kogane._strip_unsupported_claims(
        "Her real name is Temilade Anna Openiyi.", block)
    if "Temilade Anna Openiyi" not in reply:
        failures.append(f"a name that IS in the ground truth (once normalized) must "
                         f"survive claim-strip, got reply={reply!r} block={block!r}")
    return (not failures, "; ".join(failures))


def test_claim_strip_normalizes_unicode_whitespace_in_reply(kogane):
    """STEP 2 LIVE FINDING (reply side, distinct from the block-side fix
    above): gpt-oss-120b's OWN generated text can contain a non-ASCII
    space character (confirmed live: "Ayodeji Ibrahim Balogun",
    apparently memorized verbatim from Wikipedia's formatting, not
    copied from the prompt — the ground truth block was already plain-
    ASCII by that point). A claim extracted from the reply must be
    whitespace-normalized before the substring check against the block,
    or an actually-supported name gets stripped as fabricated."""
    failures = []
    nbsp = " "   # NARROW NO-BREAK SPACE, matching the live-observed reply text
    block = "- Ayodeji Ibrahim Balogun is Wizkid's real name (confirmed by a.com, b.com)"
    reply = f"His real name is Ayodeji{nbsp}Ibrahim{nbsp}Balogun."
    fixed_reply, n_stripped = kogane._strip_unsupported_claims(reply, block)
    if n_stripped != 0:
        failures.append(f"expected 0 stripped (the name IS supported, once "
                         f"whitespace-normalized), got {n_stripped}: {fixed_reply!r}")
    if "Balogun" not in fixed_reply:
        failures.append(f"the supported name must survive claim-strip, got {fixed_reply!r}")
    return (not failures, "; ".join(failures))


def test_grounding_throttle_and_provider_split(kogane):
    checks = [
        ("candidate-fact extraction normalizes unicode whitespace (NBSP "
         "in real Wikipedia text) before claim-strip comparison",
         test_extract_candidate_facts_normalizes_unicode_whitespace(kogane)),
        ("claim-strip normalizes unicode whitespace in the MODEL'S OWN "
         "reply text before comparing against the block",
         test_claim_strip_normalizes_unicode_whitespace_in_reply(kogane)),
        ("synthesis stage uses OpenRouter (never groq_client unconditionally), "
         "search stage stays on groq_client", test_grounding_synthesis_provider_selection(kogane)),
        ("TPM pacer (budget projection, purge, sleep math)",
         test_groq_tpm_pacer_budget(kogane)),
        ("compound-mini search: pace + record + short-TPM-429 retry",
         test_compound_search_urls_paces_records_and_retries_tpm(kogane)),
        ("parse real compound-mini output-text shape (Title:/URL:/Content:)",
         test_parse_search_output_text(kogane)),
        ("compound-mini search against the REAL Pydantic-object shape "
         "(not a dict)", test_compound_search_urls_real_pydantic_shape(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── DECOUPLE SEARCH FROM GROQ (Tavily default + RPM pacer) ──────────────
class _FakeTavilyClient:
    """Mimics the real tavily-python client's .search() return shape
    (confirmed live: {"query":..., "results": [{"url":..., "title":...,
    "content":..., "score":...}, ...]})."""
    def __init__(self, results=None, raise_exc=None):
        self.results = results if results is not None else []
        self.raise_exc = raise_exc
        self.calls = []

    def search(self, query, **kwargs):
        self.calls.append((query, kwargs))
        if self.raise_exc is not None:
            raise self.raise_exc
        return {"query": query, "results": list(self.results)}


def test_tavily_search_urls_parse(kogane):
    """DECOUPLE SEARCH FROM GROQ: _tavily_search_urls extracts (url,
    title) pairs from the real Tavily response shape and logs the
    "no groq tokens" line — zero pacing needed on this path at all."""
    import io, contextlib
    failures = []
    client = _FakeTavilyClient(results=[
        {"url": "https://en.wikipedia.org/wiki/Asake", "title": "Asake",
         "content": "...", "score": 0.91},
        {"url": "https://genius.com/artists/Asake/albums", "title": "Asake Albums",
         "content": "...", "score": 0.85},
    ])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        urls = kogane._tavily_search_urls(client, "asake discography albums")
    if [u["url"] for u in urls] != ["https://en.wikipedia.org/wiki/Asake",
                                     "https://genius.com/artists/Asake/albums"]:
        failures.append(f"expected both (url, title) pairs in order, got {urls}")
    if urls and urls[0]["title"] != "Asake":
        failures.append(f"expected the title carried through, got {urls}")
    if "tavily (no groq tokens)" not in buf.getvalue():
        failures.append(f"expected the no-groq-tokens log line, got {buf.getvalue()!r}")

    # A raising client must return [] honestly, never propagate.
    broken = _FakeTavilyClient(raise_exc=RuntimeError("network down"))
    if kogane._tavily_search_urls(broken, "x") != []:
        failures.append("a failed Tavily call must return [], not raise")

    # A result missing a url must be skipped, not crash.
    partial = _FakeTavilyClient(results=[{"title": "No URL here"}])
    if kogane._tavily_search_urls(partial, "x") != []:
        failures.append("a result with no url must be skipped")
    return (not failures, "; ".join(failures))


def test_search_provider_dispatcher(kogane):
    """DECOUPLE SEARCH FROM GROQ: SEARCH_PROVIDER='tavily' (the default)
    routes through Tavily and never touches groq_client at all; when
    Tavily is unavailable (no client), it falls back to groq/compound-
    mini automatically regardless of SEARCH_PROVIDER; SEARCH_PROVIDER=
    'groq' routes straight to groq and never even checks for a Tavily
    client."""
    failures = []
    orig_provider = kogane.SEARCH_PROVIDER
    orig_get_tavily = kogane._get_tavily_client
    orig_groq_search = kogane._groq_compound_search_urls
    try:
        # Tavily available -> used, groq path never called.
        kogane.SEARCH_PROVIDER = "tavily"
        fake_tavily = _FakeTavilyClient(results=[{"url": "https://a.com/x", "title": "A"}])
        kogane._get_tavily_client = lambda: fake_tavily
        kogane._groq_compound_search_urls = lambda *a, **k: (
            (_ for _ in ()).throw(AssertionError("must not fall back to groq "
                                                  "when Tavily is available")))
        urls = kogane._compound_search_urls("some query")
        if [u["url"] for u in urls] != ["https://a.com/x"]:
            failures.append(f"expected the Tavily result, got {urls}")

        # Tavily unavailable (client is None) -> falls back to groq automatically.
        kogane._get_tavily_client = lambda: None
        groq_calls = []
        kogane._groq_compound_search_urls = lambda q, deadline=None: (
            groq_calls.append(q) or [{"url": "https://groq-fallback.example/x", "title": "G"}])
        urls2 = kogane._compound_search_urls("some query")
        if groq_calls != ["some query"]:
            failures.append(f"expected the groq fallback to be called once, got {groq_calls}")
        if [u["url"] for u in urls2] != ["https://groq-fallback.example/x"]:
            failures.append(f"expected the groq fallback's result, got {urls2}")

        # SEARCH_PROVIDER='groq' explicitly -> straight to groq, Tavily
        # never even checked.
        kogane.SEARCH_PROVIDER = "groq"
        kogane._get_tavily_client = lambda: (
            (_ for _ in ()).throw(AssertionError("must not check Tavily at all "
                                                  "when SEARCH_PROVIDER='groq'")))
        groq_calls.clear()
        kogane._compound_search_urls("another query")
        if groq_calls != ["another query"]:
            failures.append(f"expected groq to be called directly, got {groq_calls}")
    finally:
        kogane.SEARCH_PROVIDER = orig_provider
        kogane._get_tavily_client = orig_get_tavily
        kogane._groq_compound_search_urls = orig_groq_search
    return (not failures, "; ".join(failures))


def test_get_tavily_client_caching(kogane):
    """_get_tavily_client is attempted once and cached — missing key or
    missing package both yield a permanently-cached None, never a
    repeated import/env lookup per call."""
    failures = []
    orig_attempted = kogane._tavily_client_attempted
    orig_client = kogane._tavily_client
    orig_getenv = kogane.os.getenv
    try:
        kogane._tavily_client_attempted = False
        kogane._tavily_client = None
        kogane.os.getenv = lambda k, d="": "" if k == "TAVILY_API_KEY" else orig_getenv(k, d)
        result = kogane._get_tavily_client()
        if result is not None:
            failures.append(f"expected None with no TAVILY_API_KEY, got {result}")
        if not kogane._tavily_client_attempted:
            failures.append("expected the attempt to be marked done (cached)")
    finally:
        kogane._tavily_client_attempted = orig_attempted
        kogane._tavily_client = orig_client
        kogane.os.getenv = orig_getenv
    return (not failures, "; ".join(failures))


def test_groq_rpm_pacer(kogane):
    """RPM PACER (live-discovered): compound-mini has its own separate
    requests-per-minute cap (confirmed live: "RPM: Limit 30, Used 30")
    independent of token spend — a fast run of cheap, low-token searches
    can 429 even with plenty of TPM headroom left, so request COUNT is
    paced against GROQ_RPM_BUDGET the same way token spend is."""
    import io, contextlib
    failures = []
    orig_tpm_log = list(kogane._groq_tpm_log)
    orig_rpm_log = list(kogane._groq_rpm_log)
    orig_sleep = kogane._time.sleep
    sleeps = []
    kogane._time.sleep = lambda s: sleeps.append(s)
    try:
        now = kogane._time.time()
        kogane._groq_tpm_log[:] = []   # comfortably under TPM budget throughout

        # At the RPM ceiling -> must pace, independent of token spend.
        kogane._groq_rpm_log[:] = [now - 5] * kogane.GROQ_RPM_BUDGET
        sleeps.clear()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            kogane._groq_tpm_pace()
        if len(sleeps) != 1:
            failures.append(f"expected exactly one paced sleep at the RPM ceiling, got {sleeps}")
        elif not (54.0 <= sleeps[0] <= 56.0):
            failures.append(f"expected a ~55.2s wait (60 - 5 elapsed + 0.2), got {sleeps[0]}")
        if f"{kogane.GROQ_RPM_BUDGET}/{kogane.GROQ_RPM_BUDGET} RPM" not in buf.getvalue():
            failures.append(f"expected the pacer log line to name the RPM reason, got {buf.getvalue()!r}")

        # Comfortably under the RPM budget -> no pacing.
        kogane._groq_rpm_log[:] = [now - 5] * 3
        sleeps.clear()
        kogane._groq_tpm_pace()
        if sleeps:
            failures.append(f"must not pace when well under the RPM budget, got sleeps={sleeps}")

        # A >60s-old request entry must be purged, never counted.
        kogane._groq_rpm_log[:] = [now - 90] * kogane.GROQ_RPM_BUDGET
        sleeps.clear()
        kogane._groq_tpm_pace()
        if sleeps:
            failures.append(f"expired request entries must be purged, not paced against, "
                             f"got {sleeps}")
        if kogane._groq_rpm_log:
            failures.append(f"expired request entries must be purged from the log, "
                             f"got {kogane._groq_rpm_log}")

        # _groq_rpm_record appends a fresh timestamp.
        kogane._groq_rpm_log[:] = []
        kogane._groq_rpm_record()
        if len(kogane._groq_rpm_log) != 1:
            failures.append(f"expected one recorded request timestamp, got {kogane._groq_rpm_log}")
    finally:
        kogane._groq_tpm_log[:] = orig_tpm_log
        kogane._groq_rpm_log[:] = orig_rpm_log
        kogane._time.sleep = orig_sleep
    return (not failures, "; ".join(failures))


def test_groq_compound_search_records_request_on_retry(kogane):
    """A retry after a short TPM 429 is a SECOND real network attempt —
    it must also count against GROQ_RPM_BUDGET, not just the initial
    attempt."""
    failures = []
    orig_client = kogane.groq_client
    orig_tpm_log = list(kogane._groq_tpm_log)
    orig_rpm_log = list(kogane._groq_rpm_log)
    orig_sleep = kogane._time.sleep
    try:
        kogane._groq_tpm_log[:] = []
        kogane._groq_rpm_log[:] = []
        kogane._time.sleep = lambda s: None
        retry_message = _FakeMessage(content="")
        retry_message.executed_tools = [
            {"search_results": {"results": [{"url": "https://example.com/x", "title": "X"}]}}]
        kogane.groq_client = FakeGroqClient(
            [_FakeRateLimitError(wait="2s", limit_type="TPM"), retry_message])
        kogane._groq_compound_search_urls("some query")
        if len(kogane._groq_rpm_log) != 2:
            failures.append(f"expected 2 recorded requests (initial + retry), "
                             f"got {kogane._groq_rpm_log}")
    finally:
        kogane.groq_client = orig_client
        kogane._groq_tpm_log[:] = orig_tpm_log
        kogane._groq_rpm_log[:] = orig_rpm_log
        kogane._time.sleep = orig_sleep
    return (not failures, "; ".join(failures))


def test_web_answers_tavily_routing(kogane):
    """GROUNDING FOLLOW-UPS #3: tool_web_answers must try Tavily FIRST
    (zero Groq tokens) when SEARCH_PROVIDER='tavily', falling back to
    groq/compound-mini only when Tavily is unavailable — this is what
    kept ordinary web_answers usage burning Groq quota even after
    grounding/research search moved off it."""
    failures = []
    orig_provider = kogane.SEARCH_PROVIDER
    orig_get_tavily = kogane._get_tavily_client
    orig_groq_client = kogane.groq_client
    try:
        kogane.SEARCH_PROVIDER = "tavily"
        fake_tavily = _FakeTavilyClient(results=[
            {"url": "https://en.wikipedia.org/wiki/Mavo", "title": "Mavo",
             "content": "Mavo's 'Tumo Weto' is from the 2023 mixtape Ukanigbe."}])
        kogane._get_tavily_client = lambda: fake_tavily

        class _MustNotBeCalled:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kwargs):
                        raise AssertionError("must not fall back to groq_client "
                                              "when Tavily is available")
        kogane.groq_client = _MustNotBeCalled()
        result = kogane.tool_web_answers("tumo weto mavo lyrics meaning")
        if "wikipedia.org" not in result or "Tumo Weto" not in result:
            failures.append(f"expected the Tavily result content, got {result!r}")

        # Tavily unavailable -> falls back to groq/compound-mini automatically.
        kogane._get_tavily_client = lambda: None
        message = _FakeMessage(content="Mavo's 'Tumo Weto' is from the 2023 mixtape.")
        message.executed_tools = [
            {"search_results": {"results": [{"url": "https://en.wikipedia.org/wiki/Mavo"}]}}]
        kogane.groq_client = FakeGroqClient([message])
        result2 = kogane.tool_web_answers("tumo weto mavo lyrics meaning")
        if "Mavo" not in result2:
            failures.append(f"expected the groq fallback's content, got {result2!r}")
    finally:
        kogane.SEARCH_PROVIDER = orig_provider
        kogane._get_tavily_client = orig_get_tavily
        kogane.groq_client = orig_groq_client
    return (not failures, "; ".join(failures))


def test_research_synthesis_uses_openrouter(kogane):
    """GROUNDING FOLLOW-UPS #3: tool_research's own answer-synthesis
    call is a plain chat completion (no compound-mini tool), so it
    belongs on whichever client CHAT_PROVIDER selects, never hardcoded
    to groq_client — the last piece of tool_research still spending
    Groq quota on every call after its SEARCH stage already moved to
    Tavily."""
    failures = []
    orig_provider = kogane.CHAT_PROVIDER
    orig_chat_client = kogane.chat_client
    orig_groq_client = kogane.groq_client
    orig_search = kogane._compound_search_urls
    try:
        kogane.CHAT_PROVIDER = "openrouter"
        # Two OpenRouter rounds: _research_decompose (already routed
        # there — STEP 2) runs first, THEN the answer-synthesis call
        # this test actually targets.
        openrouter_fake = FakeGroqClient([
            _FakeMessage(content='["tumo weto mavo lyrics meaning"]'),
            _FakeMessage(content="Mavo's 'Tumo Weto' is from Ukanigbe [1]."),
        ])
        kogane.chat_client = openrouter_fake

        class _MustNotBeCalled:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kwargs):
                        raise AssertionError("research synthesis must not call "
                                              "groq_client when CHAT_PROVIDER="
                                              "'openrouter'")
        kogane.groq_client = _MustNotBeCalled()
        kogane._compound_search_urls = lambda q, deadline=None: [
            {"url": "https://en.wikipedia.org/wiki/Mavo", "title": "Mavo"}]
        orig_fetch = kogane._fetch_page_text
        kogane._fetch_page_text = lambda url: "Mavo is a Nigerian artist. Tumo Weto is from Ukanigbe."
        try:
            result = kogane.tool_research("tumo weto mavo lyrics meaning", "normal")
        finally:
            kogane._fetch_page_text = orig_fetch
        if len(openrouter_fake.chat.completions.calls) != 2:
            failures.append(f"expected 2 OpenRouter-standin calls (decompose + "
                             f"synthesis), got "
                             f"{len(openrouter_fake.chat.completions.calls)}")
        if "Ukanigbe" not in result:
            failures.append(f"expected the OpenRouter synthesis content, got {result!r}")
    finally:
        kogane.CHAT_PROVIDER = orig_provider
        kogane.chat_client = orig_chat_client
        kogane.groq_client = orig_groq_client
        kogane._compound_search_urls = orig_search
    return (not failures, "; ".join(failures))


def test_decouple_search_from_groq(kogane):
    checks = [
        ("Tavily response parsing (url/title extraction, error/empty honesty)",
         test_tavily_search_urls_parse(kogane)),
        ("search provider dispatcher (tavily default, groq fallback when "
         "unavailable, explicit SEARCH_PROVIDER='groq')",
         test_search_provider_dispatcher(kogane)),
        ("Tavily client lazily built + cached", test_get_tavily_client_caching(kogane)),
        ("RPM pacer (request-count budget, independent of token spend)",
         test_groq_rpm_pacer(kogane)),
        ("a TPM-429 retry counts as a second request against RPM budget",
         test_groq_compound_search_records_request_on_retry(kogane)),
        ("tool_web_answers routes search through Tavily first, groq fallback",
         test_web_answers_tavily_routing(kogane)),
        ("tool_research's synthesis call routes through OpenRouter",
         test_research_synthesis_uses_openrouter(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


# ── GROUNDING FIXES (9-point eval-baseline pass) ────────────────────────
def test_titlecase_phrase_extraction_sentence_initial(kogane):
    """GROUNDING FIXES #4: sentence/bullet-initial words never poison a
    claim, and a bare single word is never a claim at all — this is
    shared by BOTH candidate-fact extraction and reply-claim extraction
    (_extract_titlecase_phrases), so both sides derive identical
    boundaries. Reproduces every reported false positive: 'Historically'/
    'Notable'/'Subsequent'/'Overall'/'Culturally'/'Administrative'/
    'Recognition'/'Technology' (lone sentence-initial words) and
    'Attended Corona Secondary School' (sentence-initial word merged
    into a genuine proper noun)."""
    failures = []
    lone_sentence_initial = (
        "Historically, the region grew. Notable events followed. "
        "Subsequent years brought change. Overall the trend held. "
        "Culturally the shift mattered. Administrative reform began. "
        "Recognition came slowly. Technology reshaped the industry.")
    phrases = kogane._extract_titlecase_phrases(lone_sentence_initial)
    for bad in ("Historically", "Notable", "Subsequent", "Overall",
                "Culturally", "Administrative", "Recognition", "Technology"):
        if bad in phrases:
            failures.append(f"{bad!r} must never be extracted as a lone claim, "
                             f"got {phrases}")

    merged = "Attended Corona Secondary School, she later moved abroad."
    phrases2 = kogane._extract_titlecase_phrases(merged)
    if "Attended Corona Secondary School" in phrases2:
        failures.append(f"the sentence-initial word must be dropped from the "
                         f"phrase, got {phrases2}")
    if "Corona Secondary School" not in phrases2:
        failures.append(f"the genuine proper noun must survive with the "
                         f"sentence-initial word trimmed, got {phrases2}")

    midsentence = "She succeeded Governor Yuriko Koike in the role."
    phrases3 = kogane._extract_titlecase_phrases(midsentence)
    if "Governor Yuriko Koike" not in phrases3:
        failures.append(f"a genuine mid-sentence multiword phrase must survive "
                         f"intact, got {phrases3}")

    bullet = "- George W Bush signed the act.\n- Nothing else here."
    phrases4 = kogane._extract_titlecase_phrases(bullet)
    if "George W Bush" in phrases4:
        failures.append(f"a bullet-initial word must also be trimmed, got {phrases4}")
    if "W Bush" not in phrases4:
        failures.append(f"the remainder after trimming the bullet-initial word "
                         f"must survive, got {phrases4}")
    return (not failures, "; ".join(failures))


def test_claim_supported_honorific_and_punctuation(kogane):
    """GROUNDING FIXES #4: normalize both sides (casefold, strip periods/
    commas, collapse whitespace) before comparing, with an honorific-
    prefix fallback for titled names. Reproduces 'George W Bush' (period
    mismatch) and 'Vice President Joe Biden' / 'Governor Yuriko Koike'
    (honorific prefix not present in the stored ground truth)."""
    failures = []
    block_norm = kogane._normalize_claim_text(
        "- George W. Bush signed the act (confirmed by a.com, b.com)\n"
        "- Joe Biden attended the summit (confirmed by a.com, b.com)\n"
        "- Yuriko Koike gave a speech (confirmed by a.com, b.com)")
    cases = [
        ("George W Bush", True),
        ("Vice President Joe Biden", True),
        ("Governor Yuriko Koike", True),
        ("President Nonexistent Person", False),
    ]
    for claim, expected in cases:
        got = kogane._claim_supported(kogane._normalize_claim_text(claim), block_norm)
        if got != expected:
            failures.append(f"{claim!r}: expected supported={expected}, got {got}")
    return (not failures, "; ".join(failures))


def test_strip_table_markup(kogane):
    """GROUNDING FIXES #5: raw markdown table syntax scraped from a page
    must never survive into a candidate fact (the reported leak:
    "reported as: | --- | | Born |")."""
    failures = []
    fetched = [{"domain": "example.com", "url": "https://example.com/bio",
                "title": "Bio",
                "text": "| --- |\n| Born | 1995 |\nAsake released Terminator in 2022."}]
    candidates = kogane._extract_candidate_facts(fetched)
    for c in candidates:
        if "|" in c["text"] or "---" in c["text"]:
            failures.append(f"table markup leaked into a candidate: {c}")
    if not any(c["value"] == "2022" for c in candidates):
        failures.append(f"the real year fact should still extract fine around "
                         f"the stripped table noise, got {candidates}")
    return (not failures, "; ".join(failures))


def test_inline_attribution_stripped_from_reply(kogane):
    """GROUNDING FIXES #5: the model sometimes copies the ground-truth
    block's own '(confirmed by x.com)' / '(per y.com only)' annotation
    style straight into player-facing prose (the reported bug: "Asake
    (per en.wikipedia.org only) is a Nigerian musical artist") — a
    data-level backstop strips it even if the system prompt is ignored."""
    failures = []
    cases = [
        ("Asake (per en.wikipedia.org only) is a Nigerian musical artist.",
         "Asake is a Nigerian musical artist."),
        ("He released it in 2022 (confirmed by a.com, b.com) to acclaim.",
         "He released it in 2022 to acclaim."),
    ]
    for raw, expected in cases:
        got = kogane._strip_inline_attributions(raw)
        if got != expected:
            failures.append(f"{raw!r}: expected {expected!r}, got {got!r}")
    return (not failures, "; ".join(failures))


def test_abundant_facts_clause_in_synthesis_prompt(kogane):
    """GROUNDING FIXES #6: with >=20 relevant facts, the synthesis system
    prompt must instruct the model to lead with what IS supported
    rather than a disclaimer (the reported bug: 178 facts on Burna Boy
    still returned "I couldn't confirm those specific details")."""
    failures = []
    orig_client = kogane.groq_client
    orig_provider = kogane.CHAT_PROVIDER
    orig_chat_client = kogane.chat_client
    try:
        kogane.CHAT_PROVIDER = "groq"
        kogane.chat_client = None
        client = FakeGroqClient([_FakeMessage(content="Plenty of confirmed detail here.")])
        kogane.groq_client = client
        block = "\n".join(f"- fact {i} (confirmed by a.com, b.com)" for i in range(25))
        kogane._synthesize_grounded_reply("Burna Boy", "tell me about burna boy",
                                           block, {"a.com", "b.com"}, n_facts=25)
        sent_system = client.chat.completions.calls[0]["messages"][0]["content"]
        if "abundant" not in sent_system.lower():
            failures.append(f"expected the abundant-facts override in the system "
                             f"prompt when n_facts>=20, got no mention: {sent_system[:200]!r}")

        client2 = FakeGroqClient([_FakeMessage(content="Sparse detail.")])
        kogane.groq_client = client2
        kogane._synthesize_grounded_reply("Obscure Entity", "tell me about it",
                                           "- one fact (confirmed by a.com, b.com)",
                                           {"a.com", "b.com"}, n_facts=1)
        sent_system2 = client2.chat.completions.calls[0]["messages"][0]["content"]
        if "abundant" in sent_system2.lower():
            failures.append(f"must NOT add the abundant-facts override for a sparse "
                             f"(1-fact) block, got {sent_system2[:200]!r}")
    finally:
        kogane.groq_client = orig_client
        kogane.CHAT_PROVIDER = orig_provider
        kogane.chat_client = orig_chat_client
    return (not failures, "; ".join(failures))


def test_relevance_gate_discards_irrelevant_pages(kogane):
    """GROUNDING FIXES #2: a fetched page only counts as a real source if
    the entity is actually mentioned >=2 times in its extracted text —
    the reported bug: nonsense entities retrieved 3 pages / 70-107
    "facts" of totally unrelated content. An irrelevant page must be
    discarded and logged; a relevant one must survive."""
    failures = []
    import io, contextlib
    if kogane._is_relevant_page("zzqorbliflorp", "This page is about something "
                                 "else entirely and never mentions the topic."):
        failures.append("an irrelevant page (0 mentions) must fail the relevance gate")
    if not kogane._is_relevant_page(
            "Asake", "Asake is a Nigerian singer. Asake released his debut in 2022."):
        failures.append("a page mentioning the entity twice must pass the relevance gate")
    if kogane._is_relevant_page("Asake", "Asake is a Nigerian singer."):
        failures.append("a page mentioning the entity only ONCE must fail "
                         "the relevance gate (_RELEVANCE_MIN_MENTIONS=2)")

    orig_search = kogane._compound_search_urls
    orig_fetch = kogane._fetch_page_text
    try:
        kogane._compound_search_urls = lambda q, deadline=None: [
            {"url": "https://irrelevant.example/page", "title": "Unrelated"},
            {"url": "https://relevant.example/page", "title": "Asake profile"},
        ]
        def fake_fetch(url):
            if "irrelevant" in url:
                return "This text never discusses the entity in question at all."
            return "Asake is a Nigerian singer. Asake's debut album released in 2022."
        kogane._fetch_page_text = fake_fetch
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            etype, fetched = kogane._retrieve_entity_sources("Asake")
        domains = [f["domain"] for f in fetched]
        if "irrelevant.example" in domains:
            failures.append(f"the irrelevant page must be discarded, got domains={domains}")
        if "relevant.example" not in domains:
            failures.append(f"the relevant page must survive, got domains={domains}")
        if "relevance gate" not in buf.getvalue():
            failures.append(f"expected a relevance-gate discard log line, got {buf.getvalue()!r}")
    finally:
        kogane._compound_search_urls = orig_search
        kogane._fetch_page_text = orig_fetch
    return (not failures, "; ".join(failures))


def test_no_fetch_domains_skipped(kogane):
    """GROUNDING FIXES #8: britannica.com 403s on every entity — it must
    be skipped before ever spending a fetch attempt on it, and a
    surviving candidate must fill the domain-count slot instead."""
    failures = []
    fetch_calls = []
    orig_fetch = kogane._fetch_page_text
    try:
        def fake_fetch(url):
            fetch_calls.append(url)
            return "Asake is a Nigerian singer. Asake's career took off in 2022."
        kogane._fetch_page_text = fake_fetch
        candidates = [
            {"url": "https://www.britannica.com/biography/Asake", "title": "Asake"},
            {"url": "https://en.wikipedia.org/wiki/Asake", "title": "Asake"},
        ]
        fetched, seen_domains, skipped_irrel, skipped_other = kogane._fetch_relevant_pages(
            candidates, "Asake", kogane._time.time() + 10)
        if any("britannica" in c for c in fetch_calls):
            failures.append(f"britannica.com must never be fetched, got calls={fetch_calls}")
        if "en.wikipedia.org" not in seen_domains:
            failures.append(f"the surviving real candidate must still be fetched, "
                             f"got domains={seen_domains}")
    finally:
        kogane._fetch_page_text = orig_fetch
    return (not failures, "; ".join(failures))


def test_domain_tier_preference(kogane):
    """RECALL FIX #2b: encyclopedic/structured sources (Wikipedia) sort
    ahead of ordinary domains, which sort ahead of low-quality
    aggregators/lyric farms — a stable sort, so same-tier candidates
    keep their original search-relevance order. The original G1 spec
    asked for this ("prefer encyclopedic/editorial/official over
    aggregators and lyric farms") but it was never actually
    implemented as a concrete filter until now."""
    failures = []
    candidates = [
        {"url": "https://genius.com/artists/Asake/albums", "title": "Genius"},
        {"url": "https://www.rollingstone.com/asake", "title": "Rolling Stone"},
        {"url": "https://en.wikipedia.org/wiki/Asake", "title": "Wikipedia"},
        {"url": "https://azlyrics.com/a/asake.html", "title": "AZLyrics"},
        {"url": "https://www.allmusic.com/artist/asake", "title": "AllMusic"},
    ]
    sorted_candidates = kogane._sort_by_domain_tier(candidates)
    domains = [kogane._domain_of(c["url"]) for c in sorted_candidates]
    if domains[0] != "en.wikipedia.org":
        failures.append(f"expected Wikipedia first, got order {domains}")
    if domains[-2:] != ["genius.com", "azlyrics.com"] and domains[-1] not in (
            "genius.com", "azlyrics.com"):
        failures.append(f"expected the lyric-farm domains last, got order {domains}")
    # Ordinary domains (rollingstone.com, allmusic.com) must keep their
    # original relative order (stable sort) between tier 1 and tier-low.
    mid = [d for d in domains if d in ("rollingstone.com", "allmusic.com")]
    if mid != ["rollingstone.com", "allmusic.com"]:
        failures.append(f"expected mid-tier domains to keep original order, got {mid}")
    return (not failures, "; ".join(failures))


def test_not_found_vs_partial_string_consistency(kogane):
    """GROUNDING FIXES #3: the not-found string is used whenever ZERO
    relevant sources survive (never a synthesis call); the softer
    "couldn't confirm that part" wording is reserved for partial
    coverage of a REAL entity that has some confirmed facts."""
    failures = []
    import tempfile, shutil
    orig_db_path = kogane.DB_PATH
    orig_retrieve = kogane._retrieve_entity_sources
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_notfound_")
    kogane.DB_PATH = kogane.os.path.join(tmp_dir, "test_kogane.db")
    try:
        kogane._db_init()
        # Zero relevant sources survive (relevance gate discarded everything).
        kogane._retrieve_entity_sources = lambda entity: ("other", [])
        reply = kogane._run_hard_grounding("tell me about zzqorbliflorp")
        expected_not_found = "I couldn't find reliable information on zzqorbliflorp."
        if reply != expected_not_found:
            failures.append(f"expected the exact not-found string with zero "
                             f"sources, got {reply!r}")

        # Partial coverage of a REAL entity: some facts exist, but the
        # model's own synthesis comes back empty (or exhausted by
        # strip) — a DIFFERENT wording, never the not-found string.
        empty_answer_client = FakeGroqClient([_FakeMessage(content="")])
        orig_client = kogane.groq_client
        orig_chat_client = kogane.chat_client
        orig_provider = kogane.CHAT_PROVIDER
        kogane.CHAT_PROVIDER = "groq"
        kogane.chat_client = None
        kogane.groq_client = empty_answer_client
        kogane._retrieve_entity_sources = lambda entity: (
            "musician", [{"url": "https://en.wikipedia.org/wiki/X", "domain": "en.wikipedia.org",
                          "title": "X", "text": "Wobblefrax released Something in 2022 and 2023."}])
        try:
            reply2 = kogane._run_hard_grounding("tell me about wobblefrax, refresh")
        finally:
            kogane.groq_client = orig_client
            kogane.chat_client = orig_chat_client
            kogane.CHAT_PROVIDER = orig_provider
        if reply2 == expected_not_found:
            failures.append(f"partial coverage of a real entity must NOT use the "
                             f"not-found string, got {reply2!r}")
        if "couldn't confirm" not in reply2.lower():
            failures.append(f"expected the softer partial-coverage wording, got {reply2!r}")
    finally:
        kogane.DB_PATH = orig_db_path
        kogane._retrieve_entity_sources = orig_retrieve
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_research_decompose_uses_openrouter(kogane):
    """GROUNDING FIXES #1: query decomposition is a plain chat completion
    (no compound-mini tool), so it belongs on whichever client
    CHAT_PROVIDER selects, never hardcoded to groq_client."""
    failures = []
    orig_provider = kogane.CHAT_PROVIDER
    orig_chat_client = kogane.chat_client
    orig_groq_client = kogane.groq_client
    try:
        kogane.CHAT_PROVIDER = "openrouter"
        openrouter_fake = FakeGroqClient([_FakeMessage(content='["query one", "query two"]')])
        kogane.chat_client = openrouter_fake

        class _MustNotBeCalled:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kwargs):
                        raise AssertionError("decompose must not call groq_client "
                                              "when CHAT_PROVIDER='openrouter'")
        kogane.groq_client = _MustNotBeCalled()
        queries = kogane._research_decompose("some question", 2)
        if queries != ["query one", "query two"]:
            failures.append(f"expected the OpenRouter-standin's parsed queries, got {queries}")
    finally:
        kogane.CHAT_PROVIDER = orig_provider
        kogane.chat_client = orig_chat_client
        kogane.groq_client = orig_groq_client
    return (not failures, "; ".join(failures))


def test_entity_cache_age_utc_not_negative(kogane):
    """GROUNDING FIXES #9b: fetched_at is stored via SQLite's UTC
    CURRENT_TIMESTAMP — comparing it against datetime.now() (LOCAL time)
    produced a negative age (e.g. "age -0.1d") whenever local time
    trails UTC. A profile saved "now" must show an age of ~0, never
    negative, regardless of local timezone."""
    failures = []
    import tempfile, shutil
    tmp_dir = tempfile.mkdtemp(prefix="kogane_test_cacheage_")
    orig_db_path = kogane.DB_PATH
    kogane.DB_PATH = kogane.os.path.join(tmp_dir, "test_kogane.db")
    try:
        kogane._db_init()
        kogane.db_save_entity_profile(
            "freshentity", {"block": "- fact (confirmed by a.com, b.com)",
                             "n_facts": 1, "n_conflicts": 0, "domains": ["a.com", "b.com"]},
            ["a.com", "b.com"])
        cached = kogane.db_get_entity_profile("freshentity")
        if cached["fetched_at"].tzinfo is None:
            failures.append("fetched_at must be timezone-aware (UTC), not naive")
        age_days = (kogane.datetime.now(kogane.timezone.utc)
                    - cached["fetched_at"]).total_seconds() / 86400
        if age_days < 0:
            failures.append(f"a just-saved profile must never show a negative age, "
                             f"got {age_days:.4f}d")
        if age_days > 0.01:
            failures.append(f"a just-saved profile's age should be ~0, got {age_days:.4f}d")
    finally:
        kogane.DB_PATH = orig_db_path
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return (not failures, "; ".join(failures))


def test_common_words_no_brand_names(kogane):
    """GROUNDING FIXES #9a: COMMON_WORDS should hold ordinary English
    only — brand/product names like 'spotify' were whitelisted as
    common vocabulary, so 'tell me about spotify' never even reached
    grounding (reason=no-unknown-token)."""
    failures = []
    for brand in ("spotify", "youtube", "discord", "twitch"):
        if brand in kogane.COMMON_WORDS:
            failures.append(f"{brand!r} must not be in COMMON_WORDS")
    entity = kogane._classify_factual_entity("tell me about spotify")
    if entity is None:
        failures.append("'tell me about spotify' should now fire grounding detection")
    return (not failures, "; ".join(failures))


def test_grounding_fixes_ninepoint(kogane):
    checks = [
        ("#4 Title-Case extraction rejects sentence/bullet-initial words "
         "and single words", test_titlecase_phrase_extraction_sentence_initial(kogane)),
        ("#4 claim-strip honorific fallback + punctuation normalization",
         test_claim_supported_honorific_and_punctuation(kogane)),
        ("#5 table markup stripped from candidate facts", test_strip_table_markup(kogane)),
        ("#5 inline source attribution stripped from reply prose",
         test_inline_attribution_stripped_from_reply(kogane)),
        ("#6 abundant-facts (>=20) synthesis override", test_abundant_facts_clause_in_synthesis_prompt(kogane)),
        ("#2 relevance gate discards irrelevant pages", test_relevance_gate_discards_irrelevant_pages(kogane)),
        ("#8 NO_FETCH_DOMAINS (britannica.com) skipped, replacement fetched",
         test_no_fetch_domains_skipped(kogane)),
        ("RECALL #2b domain-tier preference (encyclopedic first, lyric "
         "farms last, stable sort)", test_domain_tier_preference(kogane)),
        ("#3 not-found vs partial-coverage string consistency",
         test_not_found_vs_partial_string_consistency(kogane)),
        ("#1 query decomposition routes through OpenRouter",
         test_research_decompose_uses_openrouter(kogane)),
        ("#9b entity cache age uses UTC (never negative)",
         test_entity_cache_age_utc_not_negative(kogane)),
        ("#9a COMMON_WORDS has no brand names", test_common_words_no_brand_names(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def test_hard_grounding_for_factual_entities(kogane):
    checks = [
        ("detection table (>=14 cases: lowercase entity, pronoun-with-context, "
         "self/machine, math, stored-fact, bare-noun-phrase, common-words-only)",
         test_factual_entity_detection_table(kogane)),
        ("agreement scoring (2-source / 1-source / conflict / zero)",
         test_agreement_scoring(kogane)),
        ("post-hoc claim strip", test_claim_strip(kogane)),
        ("entity type classification + sub-queries", test_entity_type_and_subqueries(kogane)),
        ("cache round-trip + refresh forces re-fetch", test_entity_cache_roundtrip(kogane)),
        ("nothing usable -> honest reply, zero model calls",
         test_hard_grounding_nothing_usable(kogane)),
        ("constrained synthesis + claim-strip wired together",
         test_hard_grounding_synthesis_and_strip(kogane)),
        ("end-to-end via ask_groq (mid-playback pronoun, single model call)",
         test_hard_grounding_via_ask_groq(kogane)),
        ("exclusion probes pass through to the normal loop",
         test_hard_grounding_exclusions_pass_through(kogane)),
        ("RUNBOOK 5.1: own-stored-fact + action-tool-gate exclusions",
         test_grounding_excludes_own_facts_and_actions(kogane)),
        ("PENDING-INTENT STATE: identifier-like exclusions "
         "(email/URL/phone/path/punctuation)",
         test_pending_intent_detection_exclusions_table(kogane)),
        ("PENDING-INTENT STATE: topic-change expiry predicate",
         test_pending_intent_topic_change_expiry(kogane)),
        ("\"noooo\" ROUTING: reaction/interjection exclusion (weak-signal scoring)",
         test_reaction_interjection_routing(kogane)),
        ("\"noooo\" ROUTING: persona-block parity (shared _PERSONA_VOICE)",
         test_persona_voice_shared_by_grounding_synthesis(kogane)),
        ("\"noooo\" ROUTING: relevance floor before grounded synthesis",
         test_grounding_relevance_floor(kogane)),
    ]
    failures = [f"{name}: {detail}" for name, (ok, detail) in checks if not ok]
    return (not failures, "; ".join(failures))


def main() -> int:
    try:
        kogane, ok, detail = test_import_and_build_tag()
    except Exception:
        record("import + BUILD_TAG", False, traceback.format_exc())
        print("\nFatal: kogane.py failed to import — aborting remaining sections.", flush=True)
        return 1
    record("import + BUILD_TAG", ok, detail)
    print(f"    BUILD_TAG = {kogane.BUILD_TAG!r}", flush=True)

    sections = [
        ("fast-path matcher (29 positive / 8 negative)", test_fastpath_matcher),
        ("play-music fast-path matcher", test_play_music_fastpath_matcher),
        ("tool loop (single-call + dedupe cap + fabrication stripper + "
         "leak guard + mid-stream fallback)", test_tool_loop),
        ("DB round-trip (conversations, facts, reminders)", test_db_roundtrip),
        ("TYPED FACTS + ABOUT ME RESOLUTION (classification, dedupe, "
         "staleness, selection-by-kind, review/forget-index, backfill)",
         test_typed_facts),
        ("play_music per-turn cap", test_play_music_per_turn_cap),
        ("rolling conversation summary", test_rolling_summary),
        ("tool-schema gating (context diet)", test_tool_schema_gating),
        ("tool gate word-boundary matching", test_tool_gate_word_boundaries),
        ("perceived latency (pre-tool status + turn telemetry)", test_perceived_latency),
        ("SP1 latency baseline + session report (aggregation, CSV, 'kogane stats')",
         test_latency_baseline_session_report),
        ("status-line quieting (process vs outcome classification)",
         test_status_line_quieting),
        ("action short-circuit", test_action_short_circuit),
        ("COMPOUND COMMANDS DROPPED BY SHORT-CIRCUIT (detection table, "
         "short-circuit guard, tool-call cap)", test_compound_commands),
        ("screen-capture memory (vision follow-up routing)", test_vision_followup_memory),
        ("calendar provider choice (outlook/ics/google/unset)",
         test_calendar_profile_detection),
        ("runtime context block (NOW/PLAYER/MUSIC/CAPTURE/PENDING)",
         test_runtime_context),
        ("SP3 prompt cache alignment (static prefix, tool order, cache log)",
         test_prompt_cache_alignment),
        ("palette token contrast (WCAG) + gradient ban", test_palette_contrast),
        ("gate resilience (typo/date-pattern gates + gate-miss valve)",
         test_gate_resilience),
        ("open_app honesty (confirms before claiming success)", test_open_app_honesty),
        ("open_app Fortnite repro (which()-gated raw launch, action-fabrication "
         "guard, render-layer marker guard, end-to-end)", test_open_app_fortnite_repro),
        ("app discovery index (resolution order + honest misses)",
         test_app_discovery_index),
        ("site search — act don't offer (fast-path + URL guard)", test_site_search),
        ("latest video — act don't offer (fast-path, never the homepage)", test_latest_video),
        ("YOUTUBE PLAY-VIDEO: play_video tool, music/video routing split, "
         "open_url search-query preservation, 'on youtube' retarget",
         test_youtube_play_video_ticket),
        ("short-circuit requires OK marker", test_short_circuit_requires_ok_marker),
        ("Google Calendar honesty (URL + wording + fabrication guard)",
         test_google_calendar_honesty),
        ("scrollbar QSS spec (8px, trackless, arrow-free)", test_scrollbar_qss_spec),
        ("empty-state polish (sentence case + glyphs)", test_empty_state_polish),
        ("send-button color easing (lerp helper)", test_send_button_color_lerp),
        ("self-healing gates (tool_use_failed retry-with-tool)", test_self_healing_gates),
        ("gpt-oss tool-loop fidelity (reasoning passthrough + temperature)",
         test_gpt_oss_tool_loop_fidelity),
        ("attempt-level latency breakdown (per-attempt log, no hidden sleeps, "
         "max_retries=0)", test_attempt_level_latency_breakdown),
        ("three fixes (current-message priority, music web-search cap, "
         "markup sanitizer)", test_three_fixes),
        ("vision model swap + deprecation handling", test_vision_model_swap),
        ("vision accuracy + capture quality (DPI scaling, math path, "
         "fresh-capture proof)", test_vision_accuracy_and_capture_quality),
        ("vision TPM fix (history trim + short-wait retry)", test_vision_tpm_fix),
        ("VISION MODEL SWAP: openrouter provider/client selection, "
         "fallback chain, startup model-check", test_vision_openrouter_swap),
        ("REVERSE IMAGE SEARCH FOR \"WHO IS THIS\": identify_capture trigger, "
         "tool, name-report chain to grounding", test_reverse_image_search_identify_capture),
        ("SP5 vision speed (1536px cap + single-turn solve)", test_vision_speed),
        ("429 rate-limit handling (parse + fallback + honest copy)",
         test_rate_limit_handling),
        ("OpenRouter provider bridge (config, fallback chain, routing, telemetry)",
         test_provider_bridge),
        ("model selection (20b primary, 120b I3-escalated, telemetry)",
         test_model_selection),
        ("launch verification (decision logic + tag round-trip + wiring)",
         test_launch_verification),
        ("empty-bubble guard", test_empty_bubble_guard),
        ("documents II (PDF, docx parity, read_document)", test_documents_ii),
        ("dynamic token cap (cap selection + truncation retry)",
         test_dynamic_token_cap),
        ("BREVITY BY DEFAULT: filler-strip sanitizer (opener/closer/"
         "restated-question, keep-original-if-emptied)", test_strip_reply_filler),
        ("compose_email hardening (address validation, long-body .eml, "
         "gmail fallback, no invented recipients)", test_compose_email_hardening),
        ("PDF rendering fixes (unicode normalization, inline bold/italic "
         "markup, font registration fallback)", test_pdf_rendering_fixes),
        ("assumption disclosure + undo toast (P2)", test_assumption_undo_toast),
        ("confirm gate for irreversible actions (P3)", test_confirm_gate),
        ("missing-parameter clarify prompt (P4)", test_missing_param_clarify),
        ("CLARIFYCHOICE: structural ambiguous-result picker (ToolAmbiguous type, "
         "cache written only by a real pick, model can't suppress, compound turns)",
         test_clarify_choice_ticket),
        ("stop-generation button (F0)", test_stop_generation),
        ("composer draft persistence (F1)", test_composer_draft_persistence),
        ("voice input — Whisper Turbo hold-to-talk", test_voice_input),
        ("Spotify no-device recovery (404 exclusion, launch+poll, honest timeout)",
         test_spotify_no_device_recovery),
        ("music: result validation, OK-strip, queue support", test_music_result_validation),
        ("web_answers ticket 4 (compound-mini routing, search-before-denying, "
         "document-intent, no-invented-entities, prefix strip)", test_web_answers_ticket4),
        ("research() tool (decompose, caps, empty-result honesty, short-circuit)",
         test_research_tool_ticket8),
        ("research -> create_document chaining (document intent not dropped)",
         test_research_document_chaining_ticket9),
        ("contacts + call launching (E.164, tier routing, fuzzy match, "
         "privacy)", test_contacts_and_calls),
        ("reminder delivery + formatting (toast policy, de-dup, duration)",
         test_reminder_delivery_and_formatting),
        ("reminder unit parsing (seconds/minutes/hours override)",
         test_reminder_unit_parsing),
        ("focus ring on mouse (keyboard-only ring, audit)",
         test_focus_ring_on_mouse),
        ("G1 hard grounding for factual-entity questions (detection, cache, "
         "agreement scoring, constrained synthesis, claim-strip)",
         test_hard_grounding_for_factual_entities),
        ("STEP 2 grounding rate-limit throttle + provider split (TPM pacer, "
         "sub-query budget, synthesis on OpenRouter, search TPM retry)",
         test_grounding_throttle_and_provider_split),
        ("GROUNDING FIXES (9-point eval-baseline pass): relevance gate, "
         "claim-strip false positives, honesty consistency, readability, "
         "abundant-facts override, NO_FETCH_DOMAINS, decompose provider, "
         "cache age UTC, COMMON_WORDS brands",
         test_grounding_fixes_ninepoint),
        ("DECOUPLE SEARCH FROM GROQ: Tavily default search provider, groq "
         "fallback, RPM pacer", test_decouple_search_from_groq),
        ("THREE BUGS FROM ONE TURN: typo tolerance, complaints never ground, "
         "make-a-note fastpath (never open_app)", test_three_bugs_one_turn),
    ]
    for name, fn in sections:
        try:
            ok, detail = fn(kogane)
        except Exception:
            ok, detail = False, traceback.format_exc()
        record(name, ok, detail)

    failed = [name for name, ok, _ in RESULTS if not ok]
    print()
    if failed:
        print(f"RESULT: FAIL ({len(failed)}/{len(RESULTS)} section(s) failed)", flush=True)
        return 1
    print(f"RESULT: PASS ({len(RESULTS)}/{len(RESULTS)} section(s))", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
