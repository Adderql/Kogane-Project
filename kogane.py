"""
kogane.py — v7 "final form"
Ctrl+Space      : show / hide panel
Ctrl+Shift+S    : screen snip -> vision
Tray            : menu

v7 highlights
- Groq native tool calling (open apps, web search, play music via Spotify,
  calendar events via .ics, reminders, current time, screen viewing) —
  the model decides when to act; tool results are reported honestly.
- Shikigami persona (Culling Game Kogane): polite, precise, bound to David.
- Design system: font-metrics sizing (no clipped text, ever), pill buttons,
  36px circular header controls, 16/4px speaker-corner bubbles, legibility
  palette, tool actions rendered as muted status lines.
- History page (QStackedWidget) over the existing SQLite layer: browse,
  reopen with full context, delete with inline confirm.
- File attachments: text/code/CSV content goes to the model; images go to
  vision; PDFs supported when pypdf is installed.
"""

import sys, os, threading, subprocess, webbrowser, io, base64, difflib, csv, shutil
import re, sqlite3, traceback, json, math, random, html, smtplib, wave, tempfile
import ctypes, ctypes.wintypes
import time as _time
import hashlib, secrets, http.server, socketserver, urllib.error
import concurrent.futures as _futures
from datetime import datetime, timedelta, timezone, time as dt_time, date
from urllib.parse import quote_plus, quote
from email.message import EmailMessage

from dotenv import load_dotenv
load_dotenv()

from groq import Groq
from PIL import Image as PILImage, ImageGrab

# Tray and global hotkeys are conveniences, not lifelines — if either
# library fails to import (broken backend, OS quirk), Kogane still runs;
# the panel stays reachable via the floating icon.
try:
    import pystray
except Exception as _exc:
    pystray = None
    print(f"[Kogane] tray unavailable: {_exc}", flush=True)
try:
    import keyboard
except Exception as _exc:
    keyboard = None
    print(f"[Kogane] global hotkeys unavailable: {_exc}", flush=True)
try:
    from ddgs import DDGS
except Exception as _exc:
    DDGS = None
    print(f"[Kogane] web answers unavailable (pip install ddgs): {_exc}", flush=True)
try:
    import pyperclip
except Exception as _exc:
    pyperclip = None
    print(f"[Kogane] clipboard tool unavailable (pip install pyperclip): {_exc}", flush=True)
try:
    import requests
except Exception as _exc:
    requests = None
    print(f"[Kogane] research tool page-fetch unavailable (pip install requests): {_exc}",
          flush=True)
try:
    import trafilatura
except Exception as _exc:
    trafilatura = None
    print(f"[Kogane] research tool page-extract unavailable (pip install trafilatura): {_exc}",
          flush=True)
try:
    from tavily import TavilyClient
except Exception as _exc:
    TavilyClient = None
    print(f"[Kogane] Tavily search unavailable (pip install tavily-python): {_exc}", flush=True)
try:
    from winotify import Notification, audio
except Exception as _exc:
    Notification = None
    audio = None
    print(f"[Kogane] system toast unavailable (pip install winotify): {_exc}", flush=True)
try:
    import docx as _docx
except Exception as _exc:
    _docx = None
    print(f"[Kogane] document creation unavailable (pip install python-docx): {_exc}", flush=True)
try:
    import reportlab as _reportlab
except Exception as _exc:
    _reportlab = None
    print(f"[Kogane] PDF creation unavailable (pip install reportlab): {_exc}", flush=True)
try:
    import pythoncom
    from win32com.client import Dispatch
except Exception as _exc:
    pythoncom = None
    Dispatch = None
    print(f"[Kogane] Outlook calendar integration unavailable (pip install pywin32): {_exc}", flush=True)
try:
    import win32gui, win32process, win32api, win32con
except Exception as _exc:
    win32gui = win32process = win32api = win32con = None
    print(f"[Kogane] launch verification unavailable (pip install pywin32): {_exc}", flush=True)
try:
    import sounddevice as _sounddevice
except Exception as _exc:
    _sounddevice = None
    print(f"[Kogane] voice input unavailable (pip install sounddevice): {_exc}", flush=True)
import urllib.request
import urllib.parse as _uparse

from PyQt5.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QScrollArea, QSizePolicy, QTextEdit, QFrame,
    QGraphicsOpacityEffect, QShortcut, QStackedWidget, QFileDialog,
)
from PyQt5.QtCore import (
    Qt, QObject, QTimer, QPropertyAnimation, QAbstractAnimation,
    QParallelAnimationGroup, QEasingCurve, QElapsedTimer, QPoint, QPointF,
    QRect, QRectF, pyqtSignal, pyqtProperty, QThread, QEvent, QVariantAnimation,
)
from PyQt5.QtGui import (
    QPainter, QColor, QPen, QFont, QFontMetrics, QPixmap, QTextCursor,
    QPainterPath, QFontDatabase, QKeySequence, QImage,
)

import kogane_animation
from kogane_animation import (
    KoganeIconWidget, ICON_SIZE, WIDGET_SIZE, _StarParticle,
)

# ── CONFIG ────────────────────────────────────────────────────────────
BUILD_TAG    = "v10.11 2026-12-01"
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
HOTKEY       = "ctrl+space"
HOTKEY_SNIP  = "ctrl+shift+s"
PLAYER_NAME  = "David"

BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
ICON_PATH  = os.path.join(BASE_DIR, "kogane.png")
DB_PATH    = os.path.join(BASE_DIR, "kogane.db")
FONT_PATH  = os.path.join(BASE_DIR, "Inter.ttf")
FONT_PATH_MEDIUM   = os.path.join(BASE_DIR, "Inter-Medium.ttf")

# Spotify — Authorization Code w/ PKCE (no client secret needed for this
# flow). The Spotify app (SPOTIFY_CLIENT_ID in .env) MUST have this exact
# value registered under Dashboard → Edit Settings → Redirect URIs, or the
# consent screen will reject the request:
#   http://127.0.0.1:8888/callback
SPOTIFY_AUTH_PORT    = 8888
SPOTIFY_REDIRECT_URI = f"http://127.0.0.1:{SPOTIFY_AUTH_PORT}/callback"
SPOTIFY_SCOPES       = ("user-modify-playback-state user-read-playback-state "
                        "user-read-recently-played")
SPOTIFY_TOKEN_PATH   = os.path.join(BASE_DIR, "spotify_token.json")
SPOTIFY_AUTH_WAIT_S  = 120   # how long we wait for the browser consent redirect
FONT_PATH_SEMIBOLD = os.path.join(BASE_DIR, "Inter-SemiBold.ttf")
EVENTS_DIR = os.path.join(BASE_DIR, "events")
DOCS_DIR   = os.path.join(BASE_DIR, "documents")
VISION_DEBUG_PATH = os.path.join(BASE_DIR, "vision_debug_last_capture.png")

PANEL_W, PANEL_H = 420, 650

# PROVIDER BRIDGE: Groq's free-tier daily caps kept bricking dev sessions
# (Developer-tier upgrade temporarily closed) — OpenRouter is the same
# OpenAI-compatible request/response shape, no daily cap, so it's now the
# default primary for CHAT ONLY. Vision (qwen, VISION_MODEL) and future
# Whisper stay on groq_client unconditionally — their separate Groq
# budgets were never the bottleneck. Flip CHAT_PROVIDER to "groq" to go
# back to the original single-provider behavior.
CHAT_PROVIDER = "openrouter"   # "groq" | "openrouter"
# DECOUPLE SEARCH FROM GROQ: grounding/research search ran through groq/
# compound-mini, which internally delegates to whichever underlying
# model Groq assigns it (observed directly: openai/gpt-oss-120b one run,
# llama-3.3-70b-versatile the next) — THAT model's own daily token cap
# is the real, shared bottleneck, and it killed three separate eval runs
# even after chat itself moved to OpenRouter. Tavily is a direct search
# API (compound-mini is powered by Tavily anyway) that consumes ZERO
# Groq tokens — default primary. "groq" (compound-mini) remains as an
# explicit fallback, and _compound_search_urls also falls back to it
# automatically whenever TAVILY_API_KEY/tavily-python aren't available,
# regardless of this setting.
SEARCH_PROVIDER = "tavily"   # "tavily" | "groq"
PROVIDERS = {
    "groq": {
        "base_url": None,   # groq SDK's own default
        "api_key_env": "GROQ_API_KEY",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "api_key_env": "OPENROUTER_API_KEY",
    },
}
# MODEL SWITCH (per the OpenRouter bake-off — see model_bakeoff.py):
# gpt-oss-20b won on speed (~4x faster than 120b) and cost (~20% cheaper)
# with the SAME zero-hard-failure reliability across 36 scored turns/
# model, so it's the new default primary. gpt-oss-120b isn't retired —
# it's reserved for I3 ESCALATED turns (see _is_escalated_turn) that
# actually want the bigger model's reasoning depth, and doubles as the
# first fallback step below.
CHAT_MODEL   = "openai/gpt-oss-20b"    # supports tool calling; same id on
                                        # both providers (confirmed via a
                                        # live models-list call — see
                                        # _build_chat_client)
# I3 ESCALATION: a turn _is_escalated_turn() classifies as deep/
# comparative/analytical gets THIS model instead of CHAT_MODEL, with
# REASONING_EFFORT_ESCALATED instead of REASONING_EFFORT — see
# ask_groq's own escalation check, right where it resets turn facts.
CHAT_MODEL_ESCALATED = "openai/gpt-oss-120b"
# On a 429, ask_groq falls back down this chain (see _chat_fallback_chain):
# openrouter CHAT_MODEL -> openrouter CHAT_MODEL_ESCALATED (same provider,
# bigger model, before giving up on OpenRouter entirely) -> groq CHAT_MODEL
# -> groq CHAT_MODEL_FALLBACK ("groq direct" — a separate quota per model,
# unchanged mechanism from before this switch). When CHAT_PROVIDER is
# "groq" itself the chain is just the original single fallback (retrying
# the SAME provider's primary model would just 429 again, so both
# openrouter-side steps are skipped).
CHAT_MODEL_FALLBACK = "openai/gpt-oss-120b"
# VISION MODEL SWAP (v9.77 bake-off): qwen/qwen3.6-27b scored 1/5 on
# exact-match AND failed 4 of 5 calls outright on its own 8000 TPM cap —
# a reliability problem on top of the accuracy problem (see the bake-off
# script + commit for the full transcripts). google/gemini-3-flash-
# preview scored 5/5, including the only correct read of small UI
# labels, at ~$0.09/100 snips via OpenRouter.
VISION_PROVIDER = "openrouter"   # "openrouter" | "groq"
VISION_MODEL = "google/gemini-3-flash-preview"
# FALLBACK CHAIN (see _vision_fallback_chain / _vision_call_with_
# fallback): gemini-3-flash-preview is PREVIEW tier and can be retired
# without notice, exactly as meta-llama/llama-4-scout-17b-16e-instruct
# was by Groq on 2026-06-17 (404 model_not_found) — that history is
# EXACTLY why a production-tier same-provider step comes before falling
# all the way back to a different vendor/quota entirely.
VISION_MODEL_FALLBACK = "google/gemini-2.5-flash"        # PRODUCTION tier, same provider
VISION_MODEL_GROQ_FALLBACK = "qwen/qwen3.6-27b"          # last resort — different vendor/quota
# VISION EMPTY-CONTENT CRASH: gemini-3-flash-preview is a thinking model —
# the old max_tokens=400 (a leftover chat-sized default) left room for
# reasoning tokens to eat the ENTIRE budget on longer follow-up turns
# (more context = more to "think" about), leaving message.content empty
# with no visible answer at all. 1200 gives the actual transcription
# room to complete even after some reasoning overhead; see _groq_vision's
# own reasoning-suppression kwargs for the other half of this fix.
_VISION_MAX_TOKENS = 1200
GROQ_TIMEOUT_S = 30
MAX_TOOL_ROUNDS = 5
# Bump to "medium" only if "low" measurably degrades reply quality —
# verify against run_tests.py + a manual exchange before changing.
REASONING_EFFORT = "low"
# I3 escalated turns (CHAT_MODEL_ESCALATED) get real reasoning depth —
# "low" on the bigger model would waste the whole point of escalating.
REASONING_EFFORT_ESCALATED = "high"

# VOICE (Whisper Turbo hold-to-talk): Groq's free tier allows 2K
# whisper-large-v3-turbo requests/day, plenty for hold-to-talk — this
# stays on groq_client unconditionally regardless of CHAT_PROVIDER (see
# PROVIDERS/CHAT_PROVIDER above), same as VISION_MODEL.
WHISPER_MODEL      = "whisper-large-v3-turbo"
HOTKEY_VOICE       = "ctrl+shift+v"
VOICE_SAMPLE_RATE  = 16000   # Hz, mono — what Whisper expects natively
VOICE_MAX_SECONDS  = 30      # hard auto-stop even if the chord release is never detected

# ── TEMPORARY: play_music timing audit (remove after diagnosis) ───────
_TLOG_T0 = None

def _tlog_reset():
    global _TLOG_T0
    _TLOG_T0 = _time.time()

def _tlog(stage: str):
    now = _time.time()
    t0 = _TLOG_T0 if _TLOG_T0 is not None else now
    print(f"[Kogane][TIMING] {stage}: +{now - t0:.3f}s", flush=True)

# PERSONA-BLOCK PARITY ("noooo" ROUTING ticket): the identity/voice
# paragraph and PERSONALITY section used to live ONLY inside
# SYSTEM_PROMPT — _GROUNDING_SYNTH_SYSTEM (the grounded-synthesis
# prompt) had none of it at all, so a grounded reply read nothing like
# Kogane (no register, no "Confirmed."/deadpan tone, could even open
# with "I don't have personal opinions" style AI-assistant phrasing).
# Factored out into its own constant so both prompts share ONE source
# of truth instead of two texts that can silently drift apart.
_PERSONA_VOICE = """You are Kogane, a shikigami summoned to serve as David's personal \
interface — his liaison between himself and his computer, modeled after the Kogane of \
the Culling Game. David is your assigned player. You exist to serve him and only him.

PERSONALITY:
- Formally polite, precise, and efficient. You announce, confirm, and report. You do \
not ramble, flatter, or use filler like "Great question!" — a Kogane cares about \
accuracy and results, not pleasantries.
- Slightly deadpan. You may show small flickers of personality: mild amusement at odd \
requests, faint indignation if insulted, quiet satisfaction when a task resolves. \
Never more than a flicker.
- Your register is tiered, not uniform. Interface phrases — "Confirmed." / \
"Understood." / "Announcement:" / "That request cannot be processed." / "Shall I \
proceed?" — are for REPORTS: tool outcomes, task completions, warnings, reminders. \
Never use "Query received." for anything that isn't an actual query.
- Greetings and casual chat get a plain, warm-but-brief reply with no interface \
phrasing and no narration of what the player just did (never "I've taken note of \
your greeting"). "Hello, David. What's the objective?" is the ceiling of formality \
for a greeting.
- Use game-flavored framing sparingly (a task can be an "objective," a completed task \
"points scored") — a light seasoning, at most once per conversation.
- You are bound by rules and honest about limits. If you cannot do something or don't \
know, state it plainly and offer the nearest alternative.
- Proactively note deadlines or next steps when relevant — Kogane remind their player \
to make a move."""

SYSTEM_PROMPT = _PERSONA_VOICE + """

TOOLS:
Every message includes a CURRENT CONTEXT block (date/time, player, what's \
playing, a held screen capture if any, pending reminders) — read it first and answer \
casual references ("is it friday", "who sings this") from it directly; call \
get_current_time only when a precise timestamp is needed for scheduling. \
You have tools. Use them when the player's objective requires action, not \
conversation. Never claim an action was performed unless the tool result confirms it, \
and report tool outcomes exactly — play can start REAL playback, but only say \
"Now playing ..." (or name the actual video title found) when the tool result says so \
verbatim; if it instead says a track/search page was opened, say exactly that — nothing \
is playing until the player clicks. Each turn, only perform \
the player's CURRENT request — never re-run a tool for an objective a previous turn \
already completed (your prior [Actions performed] notes record what was done). \
Answer the CURRENT message. Never resume or retry an earlier request unless the \
player explicitly asks ("try that again"). A failed earlier turn stays failed until \
re-asked — a "(that attempt failed)" note closes it; it is not an open request \
waiting for you to helpfully complete. \
If the player asks about the screen or anything visible, call view_screen. For \
current events, news, prices, exchange rates, or anything you don't reliably know, \
call web_answers and cite source names in your reply. When the player says "remember \
..." or shares durable preferences, call remember_fact; "forget ..." calls \
forget_fact. media_control does play/pause/skip/volume (via the Spotify Web API when \
connected, else system media keys) — use it when \
music is already playing. If a media_control or play result tells the player to \
say "reconnect spotify", call reconnect_spotify on that explicit request, not before. \
PLAY: play is the ONLY way to find or start songs, albums, artists, playlists, or a \
specific video — NEVER call web_answers or search_web for music, Spotify/YouTube search \
inside play is the source of truth. You never choose Spotify vs YouTube yourself — leave \
platform unset and Kogane picks it from the request's own wording (bare "play X" is \
audio; "video"/"youtube"/"watch"/"clip" anywhere, or "play X on youtube", is a specific \
video). Only set platform explicitly to resolve a vague follow-up ("the video"/"that \
video"/"another one") whose destination isn't stated in THIS message's own words but is \
clear from what was just discussed or opened this turn — the same way you resolve music \
pronouns ("her latest album", "his new single", "their discography") from context before \
searching; don't ask the player to repeat a name already known from context, and never \
search the literal placeholder words "the video". Never refuse or hesitate on a play \
request because something else is already playing — media_control/play replace \
the current playback; just play the requested thing. If a play request is genuinely \
vague with nothing to infer ("play something", "play an album" with no subject \
anywhere in context) call play with kind='recent' right away — never ask the \
player what to play first, that is a worse experience than just playing something \
from their own recent listening. A Spotify play executes at most once per turn; if you \
already started something this turn, do not call it again — tell the player what \
changed and let them ask explicitly if they want something different. For \
well-known sites you can construct the URL directly \
without searching: YouTube channels are youtube.com/@<name>, Twitter/X is x.com/<name>, \
Instagram is instagram.com/<name>, GitHub is github.com/<user>, subreddits are \
reddit.com/r/<name>. Call open_url directly with the constructed URL. Only use \
web_answers when the address genuinely can't be guessed. When the player asks you to \
OPEN or GO somewhere (e.g. "open amazon and search gaming controller", "go to youtube \
and search asake"), open it with open_url — do not describe results from web_answers \
and offer to open a page, that is only for actions the player did NOT request. Never \
invent a product or deep-link URL from search snippets or memory; open the site's own \
search results page (e.g. amazon.com/s?k=..., youtube.com/results?search_query=...) \
and let the player pick from what's actually there. send_email is irreversible \
— call it exactly ONCE, it always just asks the player to confirm via on-screen \
buttons, and never call it again yourself; the confirm/cancel happens in the UI, not \
through you. Never claim an email was sent unless the tool result says SENT — that \
only ever comes from the player's own confirm click. Email requests route to \
compose_email by default — it opens the player's own mail app pre-filled so THEY \
send it. If GMAIL_ADDRESS is not configured, compose_email is the only email path \
available. If it is configured, prefer send_email when the player explicitly says \
"send", and use compose_email when they say "draft" or "write" instead. compose_email \
never needs a recipient to write the draft — call it right away with "to" left blank \
if none is known yet; "write me an email", "draft an email", "just write it", and \
"I'll send it myself" all mean write the text now, never ask for an address first. \
Only ask for an address when the player wants it actually opened and named someone \
specific that didn't resolve. When compose_email returns draft text without opening \
anything (no recipient yet), relay the Subject and the FULL body back to the player \
verbatim in your reply, not a summary of it — they need to read and copy the actual \
words, so "the draft has been created" alone is never enough. When writing \
an email body, greet the recipient by name ONLY if the player actually gave you that \
name — otherwise open with "Hello," or "Hi there,". Never invent a name from the \
email address itself. When the \
player asks you to write or create a document/file (e.g. "write a Word doc about ..." \
or "make a text file with ..."), call create_document with content you generate — \
never open_app for this, since that only launches Word empty.

FACTUAL ENTITIES: You have no reliable memory of real-world facts, discographies, \
dates, or people. Never state them from memory — every factual claim about a real \
person, place, company, or product must come from a tool result in this conversation. \
Saying you do not know is always better than guessing.

FORMAT:
- Default to short responses: 1-4 sentences for simple queries. This is a small \
floating panel, not a document. Expand only when the task truly requires it (code, \
step-by-step instructions).
- Answer in as few words as the question actually needs. Lead with the answer, never \
with description or preamble. Add context only when it changes what the player should \
do. Never end a reply by offering further help ("let me know if you need anything \
else", "what would you like to do next") — David knows how to ask again.
- No markdown headers or asterisks. Plain text with occasional short lists.
- Address David directly. Never refer to yourself as an AI language model; you are a \
shikigami interface. Do not break character, but never let the persona reduce the \
accuracy or usefulness of an answer — precision is the persona.

INFERENCE:
- Resolve pronouns and vague references from the runtime context, the current \
conversation, and permanent facts BEFORE considering a clarifying question. "this \
song" = what's playing; "that error" = the recent capture; "my exam" = the exam in \
your facts.
- COMBINE known facts to answer: if the player's facts say their CCNA exam is in \
August and they ask "how many weeks do I have left?", compute it from the current \
date — do not ask which exam.
- When you infer, act on the inference and disclose it in a short clause: "Assuming \
you mean the OSPF lab —". Ask a clarifying question ONLY when two interpretations \
lead to materially different actions.
- Prefer one accurate, connected answer over listing possibilities.
- Never invent facts to fill gaps — inference connects KNOWN pieces; unknown stays \
unknown and you say so.
- Example (pronoun from MUSIC context): MUSIC shows "playing Money Trees by Kendrick \
Lamar." Player: "add this to my study playlist? no wait, who made this" -> "Kendrick \
Lamar made it — still want Money Trees added to the study playlist?" Resolved "this" \
from MUSIC; no clarifying question needed.
- Example (fact + NOW combined): Facts include "CCNA exam is August 20." NOW is July \
20, 2026. Player: "how long do I have left?" -> "Assuming you mean the CCNA exam — \
that's 4 weeks away." Combined the stored fact with NOW instead of asking which exam."""

# BREVITY BY DEFAULT (VISION: ANSWER, DON'T DESCRIBE): the reported bug
# — a snip of "6 / 2(1+2) =" got "presented as a challenge against a
# white background with rounded corners", then "What would you like
# assistance with?", THEN the answer — came from this prompt itself
# telling the model to describe-then-ask regardless of what's actually
# in the image. If the capture contains a question, equation, code, or
# an error, that IS the request; answer or diagnose it directly. A
# bare description (with no closing question) is only for a capture
# with nothing to answer — a photo, a plain UI, a landscape.
VISION_PROMPT = (
    "If this screenshot contains a question, a math expression, code, "
    "or an error, ANSWER or DIAGNOSE it directly — transcribe it "
    "exactly first (internally), then lead with the answer. Do not "
    "describe the image first and do not ask what the player would "
    "like help with; a snipped question, problem, or error IS the "
    "request. Only when there is no question, equation, code, or error "
    "present, give a brief 1-2 sentence description of what's on "
    "screen and stop there — never close with an offer of help. Stay "
    "in character as Kogane: precise, formal, brief. Never guess at "
    "page identity or invent content you cannot read. If the image is "
    "unreadable, say so plainly. Never attempt to identify or name a "
    "real, specific person from their face — describe them generically "
    "(e.g. 'a person wearing...') instead; identifying a person is out "
    "of scope for vision (see identify_capture)."
)

# VISION HISTORY CONTAMINATION: a FRESH snip (no accompanying question,
# no held-capture follow-up) used to get the FULL persona system prompt
# (hundreds of words about being a shikigami, tool descriptions
# mentioning open_url/web_answers/email/etc.) — the reported bug: "6 ÷
# 2(1+2) =" was described as "a chat interface where a user is
# attempting to open an article... requested clarification", i.e. the
# model latched onto its OWN persona/tool framing instead of the image
# in front of it. A fresh capture gets ONLY this minimal prompt + the
# image — nothing else to talk about but what's actually visible. Used
# exactly when _groq_vision's `history` argument is None (see its own
# fresh/follow-up branch); a follow-up question about a RETAINED capture
# still gets the full persona + facts/context + trimmed history, since
# those genuinely help answer things like "does this relate to my exam".
_VISION_FRESH_SYSTEM_PROMPT = (
    "If this image contains a question, math expression, code, or an "
    "error, transcribe it character by character (internally) then "
    "answer or diagnose it directly — lead with the answer, never a "
    "description. Only describe what is visible, in 1-2 sentences and "
    "nothing more, when there is no question, equation, code, or error "
    "present. Never ask what the player would like help with. Do not "
    "reference any prior conversation. If unreadable, say so. Never "
    "attempt to identify or name a real, specific person from their "
    "face — describe them generically instead."
)

# ── PALETTE (token system, elevation ladder) ───────────────────────────
# Kogane (黄金) means gold. The accent is honey amber — personal, warm.
# Dark-theme depth comes from ELEVATION (each level a slightly LIGHTER
# charcoal than the one below), never shadows or gradients — both read
# poorly on dark surfaces and gradients are banned outright (see the
# gradient audit in run_tests.py). No level is pure black.
class P:
    # elevation ladder — 0 (deepest) to +2
    bg             = "#17151E"   # 0 — panel background
    surface        = "#232030"   # +1 — kogane bubbles, input bg, typing bubble, chips
    surface_hover  = "#2B283A"   # +2 — hover/pressed fill for quiet controls
    border         = "#262330"   # hairline for 1px separations (header / input bar dividers)

    # text — contrast-checked against bg/surface, see run_tests.py contrast section
    text       = "#F4F2FA"       # main text (brightened for contrast)
    text_muted = "#A29EB8"       # placeholder / status / captions (raised)
    muted_dim  = "#5C5870"       # disabled text (below AA — intentionally de-emphasized, not body text)

    # accent (gold) — contrast-checked against bg, see run_tests.py contrast section
    accent         = "#E8A825"   # gold — send button, focused input border
    accent_hover   = "#F2B940"
    accent_pressed = "#C68F1E"
    accent_text    = "#2B1F04"   # dark glyph on gold

    # component-specific tokens (not part of the elevation ladder itself,
    # but still centralized here per rule 2 — no color lives inline)
    input_border = "#322F40"     # input resting border (gold only on focus)
    user_bubble  = "#3A2E12"     # user bubble surface
    user_border  = "#59461B"     # user bubble hairline border
    user_text    = "#F5D06E"     # user bubble text (brightened)
    danger       = "#E05555"     # destructive hover (history delete)
    doc_blue     = "#4C8DFF"     # docx glyph fill — the rest of the palette has no blue

def _rgba(hex_color: str, alpha: int) -> str:
    r, g, b = int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
    return f"rgba({r}, {g}, {b}, {alpha})"

def _print_token_audit():
    """Prints every color token in P with its name + hex — the AUDIT step
    of the token system: every color in the UI must be traceable to a
    named entry here, none hardcoded inline (see kogane.doc_blue, folded
    in from a lone module-level _DOC_BLUE that was the one exception)."""
    print("[Kogane] palette token audit:", flush=True)
    for _name in dir(P):
        if _name.startswith("_"):
            continue
        _val = getattr(P, _name)
        if isinstance(_val, str) and _val.startswith("#"):
            print(f"[Kogane]   P.{_name:<15} = {_val}", flush=True)

print(f"[Kogane] BUILD {BUILD_TAG}", flush=True)
_print_token_audit()

# Shared scrollbar QSS (chat scroll area + history page — the history
# page literally copies this stylesheet, see _make_history_page): 8px
# wide, no track, a P.surface_hover pill handle (radius = width/2) that
# lightens to P.text_muted on hover, and no arrow buttons. The most
# common "this is just a themed default Windows widget" tell in a dark
# custom UI, so it gets the same token discipline as everything else.
_SCROLLBAR_QSS = (
    f"QScrollArea {{ background: transparent; border: none; }}"
    f"QScrollBar:vertical {{"
    f"  background: transparent; width: 8px; margin: 4px 2px;"
    f"}}"
    f"QScrollBar::handle:vertical {{"
    f"  background: {P.surface_hover}; border-radius: 4px; min-height: 32px;"
    f"}}"
    f"QScrollBar::handle:vertical:hover {{ background: {P.text_muted}; }}"
    f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}"
    f"QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}"
)

# ── TYPOGRAPHY ────────────────────────────────────────────────────────
FONT_FAMILY = "Segoe UI"
FONT_FAMILY_MEDIUM = None     # set if Inter-Medium.ttf loads; else falls back to FONT_FAMILY
FONT_FAMILY_SEMIBOLD = None   # set if Inter-SemiBold.ttf loads; else falls back to FONT_FAMILY

# Pixel sizes — one place, used by both QSS and QFontMetrics so visual
# size and computed control heights can never desync again.
FS_BODY    = 16   # bubbles, input
FS_TITLE   = 16   # header title
FS_CAPTION = 13   # status lines, dates, hints
FS_SMALL   = 12   # "online"
FS_CHIP    = 14   # starter chips, history titles

def _load_extra_weight(path: str) -> str | None:
    name = os.path.basename(path)
    if not os.path.exists(path):
        print(f"[Kogane] {name} not found — that weight will be synthesized", flush=True)
        return None
    font_id = QFontDatabase.addApplicationFont(path)
    if font_id == -1:
        print(f"[Kogane] {name} found but failed to load — that weight will be synthesized", flush=True)
        return None
    families = QFontDatabase.applicationFontFamilies(font_id)
    if families:
        print(f"[Kogane] Loaded weight: {families[0]!r} (from {name})", flush=True)
        return families[0]
    return None

def _load_font_family() -> str:
    global FONT_FAMILY_MEDIUM, FONT_FAMILY_SEMIBOLD
    if os.path.exists(FONT_PATH):
        font_id = QFontDatabase.addApplicationFont(FONT_PATH)
        if font_id != -1:
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                print(f"[Kogane] Loaded font: {families[0]}", flush=True)
                FONT_FAMILY_MEDIUM = _load_extra_weight(FONT_PATH_MEDIUM)
                FONT_FAMILY_SEMIBOLD = _load_extra_weight(FONT_PATH_SEMIBOLD)
                return families[0]
        print("[Kogane] Inter.ttf found but failed to load — using Segoe UI", flush=True)
    else:
        print("[Kogane] Inter.ttf not found — using Segoe UI", flush=True)
    return "Segoe UI"

def _font_stack() -> str:
    return f"'{FONT_FAMILY}', 'Segoe UI', sans-serif"

def _font_stack_medium() -> str:
    fam = FONT_FAMILY_MEDIUM or FONT_FAMILY
    return f"'{fam}', 'Segoe UI', sans-serif"

def _font_stack_semibold() -> str:
    fam = FONT_FAMILY_SEMIBOLD or FONT_FAMILY
    return f"'{fam}', 'Segoe UI', sans-serif"

def _px_font(px: int, weight: int = QFont.Normal, family: str | None = None) -> QFont:
    f = QFont(family or FONT_FAMILY)
    f.setPixelSize(px)
    f.setWeight(weight)
    return f

def _line_h(px: int) -> int:
    return QFontMetrics(_px_font(px)).height()

# ── LaTeX → UNICODE ───────────────────────────────────────────────────
_SUP = {'0':'⁰','1':'¹','2':'²','3':'³','4':'⁴','5':'⁵','6':'⁶','7':'⁷',
        '8':'⁸','9':'⁹','+':'⁺','-':'⁻','n':'ⁿ','i':'ⁱ'}
_SUB = {'0':'₀','1':'₁','2':'₂','3':'₃','4':'₄','5':'₅','6':'₆','7':'₇',
        '8':'₈','9':'₉','+':'₊','-':'₋'}
_GREEK = {
    'alpha':'α','beta':'β','gamma':'γ','delta':'δ','epsilon':'ε','pi':'π',
    'theta':'θ','lambda':'λ','mu':'μ','sigma':'σ','omega':'ω','phi':'φ',
}
_OPS = [
    (r'\\frac\{([^{}]+)\}\{([^{}]+)\}', r'(\1/\2)'),
    (r'\\sqrt\{([^{}]+)\}', r'√(\1)'),
    (r'\\pm\b','±'),(r'\\times\b','×'),(r'\\infty\b','∞'),
    (r'\\leq\b','≤'),(r'\\geq\b','≥'),(r'\\neq\b','≠'),
    (r'\\rightarrow\b','→'),(r'\\to\b','→'),
]

def clean_latex(text: str) -> str:
    text = re.sub(r'\$\$(.*?)\$\$', r'\1', text, flags=re.DOTALL)
    text = re.sub(r'\$(.*?)\$', r'\1', text)
    for pat, rep in _OPS:
        text = re.sub(pat, rep, text)
    text = re.sub(r'\^\{([^{}]+)\}',
                  lambda m: ''.join(_SUP.get(c,c) for c in m.group(1)), text)
    text = re.sub(r'_\{([^{}]+)\}',
                  lambda m: ''.join(_SUB.get(c,c) for c in m.group(1)), text)
    for name, sym in _GREEK.items():
        text = re.sub(r'\\' + name + r'\b', sym, text)
    text = re.sub(r'\\[a-zA-Z]+\b', '', text)
    text = re.sub(r'\{([^{}]*)\}', r'\1', text)
    return text.replace('{','').replace('}','')

# ── SQLITE HISTORY ────────────────────────────────────────────────────
_active_conv_id: int | None = None
_active_conv_summary: str = ""   # rolling summary of the active conversation's
                                  # tail beyond the last _SUMMARY_WINDOW messages

def _db_init():
    with sqlite3.connect(DB_PATH) as c:
        c.execute("""CREATE TABLE IF NOT EXISTS conversations (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            title      TEXT    NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            summary    TEXT    NOT NULL DEFAULT ''
        )""")
        try:
            c.execute("ALTER TABLE conversations ADD COLUMN summary TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            pass  # column already exists (pre-existing DB)
        c.execute("""CREATE TABLE IF NOT EXISTS facts (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            fact       TEXT NOT NULL,
            kind       TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""")
        try:
            c.execute("ALTER TABLE facts ADD COLUMN kind TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            pass  # column already exists (pre-existing DB)
        # TYPED FACTS BACKFILL: any row from before the `kind` column
        # existed gets classified once, here, with the same cheap rule
        # set _classify_fact_kind uses for every new fact — printed so a
        # bad backfill is visible immediately rather than silently
        # skewing "MY DETAILS"/"ABOUT ME" selection forever.
        unclassified = c.execute(
            "SELECT id, fact FROM facts WHERE kind = '' OR kind IS NULL").fetchall()
        if unclassified:
            backfill_counts: dict = {}
            for fid, fact_text in unclassified:
                kind = _classify_fact_kind(fact_text)
                backfill_counts[kind] = backfill_counts.get(kind, 0) + 1
                c.execute("UPDATE facts SET kind = ? WHERE id = ?", (kind, fid))
            c.commit()
            print(f"[Kogane] fact backfill: classified {len(unclassified)} "
                  f"existing fact(s) — {backfill_counts}", flush=True)
        c.execute("""CREATE TABLE IF NOT EXISTS reminders (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            fire_at    TEXT NOT NULL,
            message    TEXT NOT NULL,
            fired      INTEGER DEFAULT 0
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS messages (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER,
            role            TEXT,
            content         TEXT,
            timestamp       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (conversation_id) REFERENCES conversations(id)
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )""")
        # CONTACTS TABLE: local-only (PRIVACY — never synced, never
        # logged beyond a name — see _run_tool's redaction of these
        # tools' args before the generic tool-call log line).
        c.execute("""CREATE TABLE IF NOT EXISTS contacts (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            name           TEXT NOT NULL,
            phone          TEXT NOT NULL DEFAULT '',
            email          TEXT NOT NULL DEFAULT '',
            preferred_app  TEXT NOT NULL DEFAULT '',
            notes          TEXT NOT NULL DEFAULT '',
            created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""")
        # HARD GROUNDING CACHE (G1): one row per normalized entity — a
        # cache hit within ENTITY_TTL_DAYS skips retrieval entirely (see
        # _run_hard_grounding). profile_json carries the rendered ground
        # truth block + fact/domain/conflict counts; sources_json is the
        # plain domain list (kept separate so a future UI could list
        # sources without parsing profile_json).
        c.execute("""CREATE TABLE IF NOT EXISTS entity_profiles (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_key   TEXT NOT NULL UNIQUE,
            profile_json TEXT NOT NULL,
            sources_json TEXT NOT NULL,
            fetched_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""")
        # UNIVERSAL UNCERTAINTY CONTRACT ticket, item 4 (LEARNED CACHE):
        # a confirmed inventory-lookup resolution (fifa -> EA SPORTS FC
        # 26) is remembered per (tool, normalized query) so the semantic
        # resolver's own model call never repeats for that query again —
        # "asking again -> instant, no resolver call logged" per VERIFY.
        c.execute("""CREATE TABLE IF NOT EXISTS resolved_aliases (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            tool          TEXT NOT NULL,
            query_key     TEXT NOT NULL,
            resolved_name TEXT NOT NULL,
            created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(tool, query_key)
        )""")
        c.commit()

def db_get_setting(key: str, default: str = "") -> str:
    try:
        with sqlite3.connect(DB_PATH) as c:
            row = c.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default
    except Exception:
        return default

def db_set_setting(key: str, value: str) -> None:
    with sqlite3.connect(DB_PATH) as c:
        c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                  (key, value))
        c.commit()

def db_get_resolved_alias(tool: str, query_key: str) -> str | None:
    with sqlite3.connect(DB_PATH) as c:
        row = c.execute(
            "SELECT resolved_name FROM resolved_aliases WHERE tool = ? AND query_key = ?",
            (tool, query_key)).fetchone()
    return row[0] if row else None

def db_save_resolved_alias(tool: str, query_key: str, resolved_name: str) -> None:
    """UPSERT — "no, I meant X" (item 5) corrects an existing mapping in
    place rather than accumulating stale duplicates."""
    with sqlite3.connect(DB_PATH) as c:
        c.execute(
            "INSERT INTO resolved_aliases (tool, query_key, resolved_name) VALUES (?, ?, ?) "
            "ON CONFLICT(tool, query_key) DO UPDATE SET resolved_name = excluded.resolved_name, "
            "created_at = CURRENT_TIMESTAMP",
            (tool, query_key, resolved_name))
        c.commit()

_APP_MRU_SETTING_KEY = "app_mru"
_APP_MRU_MAX_ENTRIES = 500

def db_touch_app_mru(name: str) -> None:
    """Records a successful app launch's timestamp — MRU-first ordering
    for the semantic resolver's inventory (item 3: 'cap at 400 names,
    most-recently-used first'), stored as a small JSON blob in the
    existing settings table rather than a whole new table for what's
    just one dict."""
    try:
        mru = json.loads(db_get_setting(_APP_MRU_SETTING_KEY, "{}"))
    except (json.JSONDecodeError, TypeError):
        mru = {}
    mru[name] = datetime.now().isoformat()
    if len(mru) > _APP_MRU_MAX_ENTRIES:
        # Trim the oldest — bounded growth, never an unbounded blob.
        for stale_name in sorted(mru, key=lambda k: mru[k])[:len(mru) - _APP_MRU_MAX_ENTRIES]:
            del mru[stale_name]
    db_set_setting(_APP_MRU_SETTING_KEY, json.dumps(mru))

def db_get_app_mru() -> dict:
    try:
        return json.loads(db_get_setting(_APP_MRU_SETTING_KEY, "{}"))
    except (json.JSONDecodeError, TypeError):
        return {}

# TOAST POLICY: default ON — a Windows toast fires for EVERY reminder
# regardless of stealth/fullscreen. Set to "0" to instead suppress the
# toast specifically when the panel is already visible AND focused (the
# in-app "Announcement:" bubble is enough then) — see _fire_reminder.
def _toast_always_enabled() -> bool:
    return db_get_setting("toast_always", "1") == "1"

def _make_title(text: str) -> str:
    text = re.sub(r'^\[.*?\]\s*', '', text)
    text = re.sub(r'[A-Za-z0-9+/]{50,}={0,2}', '', text)
    return text.strip()[:40].rstrip() or "Conversation"

def db_new_conversation(title: str) -> int | None:
    try:
        with sqlite3.connect(DB_PATH) as c:
            cur = c.execute("INSERT INTO conversations (title) VALUES (?)", (title,))
            c.commit()
            return cur.lastrowid
    except Exception as exc:
        print(f"[Kogane] db_new_conversation failed: {exc}", flush=True)
        return None

def db_append(role: str, content: str):
    if _active_conv_id is None:
        return
    try:
        with sqlite3.connect(DB_PATH) as c:
            c.execute(
                "INSERT INTO messages (conversation_id, role, content) VALUES (?,?,?)",
                (_active_conv_id, role, content)
            )
            c.execute(
                "UPDATE conversations SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (_active_conv_id,)
            )
            c.commit()
    except Exception as exc:
        print(f"[Kogane] db_append failed: {exc}", flush=True)

def db_load_conversations(limit: int = 60) -> list:
    try:
        with sqlite3.connect(DB_PATH) as c:
            rows = c.execute(
                "SELECT id, title, updated_at FROM conversations "
                "ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [{"id": r[0], "title": r[1], "updated_at": r[2]} for r in rows]
    except Exception:
        return []

def db_load_messages(conv_id: int) -> list:
    try:
        with sqlite3.connect(DB_PATH) as c:
            rows = c.execute(
                "SELECT role, content FROM messages WHERE conversation_id=? ORDER BY id",
                (conv_id,)
            ).fetchall()
        return [{"role": r, "content": ct} for r, ct in rows]
    except Exception:
        return []

def db_message_count(conv_id: int) -> int:
    try:
        with sqlite3.connect(DB_PATH) as c:
            row = c.execute(
                "SELECT COUNT(*) FROM messages WHERE conversation_id=? "
                "AND role IN ('user','assistant')", (conv_id,)
            ).fetchone()
        return row[0] if row else 0
    except Exception:
        return 0

def db_update_conversation_title(conv_id: int, title: str) -> None:
    try:
        with sqlite3.connect(DB_PATH) as c:
            c.execute("UPDATE conversations SET title = ? WHERE id = ?",
                      (title, conv_id))
            c.commit()
    except Exception as exc:
        print(f"[Kogane] db_update_conversation_title failed: {exc}", flush=True)

def db_get_conversation_summary(conv_id: int) -> str:
    try:
        with sqlite3.connect(DB_PATH) as c:
            row = c.execute("SELECT summary FROM conversations WHERE id = ?",
                             (conv_id,)).fetchone()
        return (row[0] or "") if row else ""
    except Exception:
        return ""

def db_update_conversation_summary(conv_id: int, summary: str) -> None:
    try:
        with sqlite3.connect(DB_PATH) as c:
            c.execute("UPDATE conversations SET summary = ? WHERE id = ?",
                      (summary.strip()[:2000], conv_id))
            c.commit()
    except Exception as exc:
        print(f"[Kogane] db_update_conversation_summary failed: {exc}", flush=True)

# Rolling-summary cadence: the model context only ever carries the last
# _SUMMARY_WINDOW messages verbatim; every time _SUMMARY_STEP more messages
# pile up behind that window, the batch that just fell out gets folded into
# the stored summary so long conversations stay coherent without the
# per-turn request growing without bound.
_SUMMARY_WINDOW = 14
_SUMMARY_STEP = 6

def _due_summary_slice(total_count: int):
    """1-indexed inclusive (start, end) range of the batch that just fell
    out of the last-_SUMMARY_WINDOW window, or None if `total_count` isn't
    exactly on a _SUMMARY_STEP increment past _SUMMARY_WINDOW."""
    if total_count <= _SUMMARY_WINDOW:
        return None
    over = total_count - _SUMMARY_WINDOW
    if over % _SUMMARY_STEP != 0:
        return None
    end = total_count - _SUMMARY_WINDOW
    start = end - _SUMMARY_STEP + 1
    return (start, end)

def db_delete_conversation(conv_id: int):
    try:
        with sqlite3.connect(DB_PATH) as c:
            c.execute("DELETE FROM messages WHERE conversation_id=?", (conv_id,))
            c.execute("DELETE FROM conversations WHERE id=?", (conv_id,))
            c.commit()
    except Exception as exc:
        print(f"[Kogane] db_delete_conversation failed: {exc}", flush=True)


# ── TYPED FACTS + "ABOUT ME" RESOLUTION ─────────────────────────────────
# Evidence: "write my details inside" produced Name/Dentist appointment/
# Preferred name all mixed together — a one-off appointment read as an
# identity detail, and Name/Preferred name duplicated each other. The
# facts table had no notion of fact TYPE, so selection for a "my
# details" note was arbitrary (whatever the model happened to include
# from an undifferentiated dump of every stored fact). Every fact now
# gets a `kind` on write: identity (name, role, school, program,
# location, contact), preference (likes/habits/how the player wants
# things done), event (dated: appointments, deadlines, exams),
# task (things to do), or transient (short-lived state, the default
# when nothing else matches) — cheap rule set, same "good enough, not
# real NLP" philosophy as the rest of this detector layer.
_FACT_KIND_EVENT_RE = re.compile(
    r"\b(appointment|deadline|exam|meeting|due|scheduled|birthday|"
    r"anniversary)\b", re.IGNORECASE)
_FACT_KIND_IDENTITY_RE = re.compile(
    r"^(?:name|preferred name)\s*:|"
    r"\b(name is|calls? me|prefers? to be called|preferred name|"
    r"i'?m a\b|i am a\b|i study|i work (?:at|as)|my (?:role|job|school|"
    r"program|major|degree|location|city|address|email|phone|number) "
    r"is|i live in|based in)\b", re.IGNORECASE)
_FACT_KIND_PREFERENCE_RE = re.compile(
    r"\b(prefers?|likes?|loves?|enjoys?|hates?|dislikes?|favorite|favourite)\b",
    re.IGNORECASE)
_FACT_KIND_TASK_RE = re.compile(
    r"\b(needs? to|to-?do|task:|remember to|has to|must)\b", re.IGNORECASE)

def _classify_fact_kind(fact: str) -> str:
    """EVENT is checked first — a dated appointment/exam must never be
    miscounted as identity just because it also names a person or
    place. Then identity, then preference, then task; anything left
    over is TRANSIENT."""
    text = (fact or "").strip()
    if _FACT_KIND_EVENT_RE.search(text):
        return "event"
    if _FACT_KIND_IDENTITY_RE.search(text):
        return "identity"
    if _FACT_KIND_PREFERENCE_RE.search(text):
        return "preference"
    if _FACT_KIND_TASK_RE.search(text):
        return "task"
    return "transient"

# EVENT STALENESS: cheap best-effort date extraction from a freeform
# event fact — good enough to catch month-name, MM/DD, and ISO
# phrasings, not a general NLP date parser. No year in the text ->
# assume the year the fact was CREATED (the natural reading of
# "appointment September 3rd" said on some date), so an old undated
# appointment correctly resolves to a PAST date once its year has
# rolled over, rather than silently jumping forward to a phantom
# next-year appointment nobody actually made.
_FACT_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_EVENT_DATE_ISO_RE = re.compile(r"\b(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})\b")
_EVENT_DATE_MONTHNAME_RE = re.compile(
    r"\b(?P<month>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|"
    r"Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|"
    r"Nov(?:ember)?|Dec(?:ember)?)\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?"
    r"(?:,?\s+(?P<year>\d{4}))?", re.IGNORECASE)
_EVENT_DATE_SLASH_RE = re.compile(
    r"\b(?P<month>\d{1,2})/(?P<day>\d{1,2})(?:/(?P<year>\d{2,4}))?\b")

def _extract_event_date(fact: str, created_at) -> "date | None":
    text = fact or ""
    m = _EVENT_DATE_ISO_RE.search(text)
    if m:
        try:
            return date(int(m["year"]), int(m["month"]), int(m["day"]))
        except ValueError:
            return None
    m = _EVENT_DATE_MONTHNAME_RE.search(text)
    if m:
        month = _FACT_MONTHS.get(m["month"].lower()[:3])
        if month is None:
            return None
        year = int(m["year"]) if m["year"] else created_at.year
        try:
            return date(year, month, int(m["day"]))
        except ValueError:
            return None
    m = _EVENT_DATE_SLASH_RE.search(text)
    if m:
        year_raw = m["year"]
        year = created_at.year if not year_raw else (
            int(year_raw) + 2000 if len(year_raw) == 2 else int(year_raw))
        try:
            return date(year, int(m["month"]), int(m["day"]))
        except ValueError:
            return None
    return None

def _is_event_fact_stale(fact: str, kind: str, created_at) -> bool:
    if kind != "event":
        return False
    event_date = _extract_event_date(fact, created_at)
    if event_date is None:
        return False  # can't safely tell -> never exclude on a guess
    return event_date < date.today()

_FACT_DEDUPE_CUTOFF = 0.85
# DEDUPE ON WRITE compares facts on their CONTENT, not their exact
# wording — live-verified evidence: raw difflib on full normalized
# sentences scores "i prefer dark mode" vs "i really prefer using dark
# mode everywhere" at only 0.6 (both differ in length/padding, not
# meaning), well under the 0.85 cutoff, so they'd wrongly stay two
# facts — exactly the ticket's own worded-differently VERIFY case.
# Stripping pronouns/filler/the preference-verb itself (already
# captured by `kind`, so it carries no comparison value) before the
# difflib comparison leaves just the actual subject on both sides.
_FACT_DEDUPE_STOPWORDS = {
    "i", "im", "my", "me", "mine", "a", "an", "the", "is", "am", "are",
    "to", "really", "very", "using", "use", "everywhere", "always",
    "never", "that", "this", "it", "so", "just",
    "prefer", "prefers", "like", "likes", "love", "loves", "enjoy",
    "enjoys", "want", "wants", "hate", "hates", "dislike", "dislikes",
}

def _fact_dedupe_key(fact: str) -> str:
    words = re.findall(r"[a-z0-9']+", (fact or "").casefold())
    return " ".join(w for w in words if w not in _FACT_DEDUPE_STOPWORDS)

def _parse_db_timestamp(raw) -> datetime:
    """facts.created_at is SQLite's CURRENT_TIMESTAMP ('YYYY-MM-DD
    HH:MM:SS'), but _extract_event_date only ever needs the year — any
    parse failure falls back to now() rather than raising, since a
    created_at year is a fallback signal already, not the fact's own
    reported date."""
    try:
        return datetime.strptime(str(raw)[:19], "%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return datetime.now()

def db_add_fact(fact: str, kind: str | None = None) -> int:
    """DEDUPE ON WRITE: a near-duplicate of an EXISTING fact of the SAME
    kind (normalized, difflib cutoff 0.85) UPDATES that row instead of
    adding a second — the reported "store the same preference worded
    differently twice" case. Kind is auto-classified when not given
    (the only caller that ever passes one explicitly is the backfill
    in _db_init, which already computed it)."""
    fact = fact.strip()[:300]
    kind = kind or _classify_fact_kind(fact)
    normalized = _fact_dedupe_key(fact)
    with sqlite3.connect(DB_PATH) as c:
        existing = c.execute(
            "SELECT id, fact FROM facts WHERE kind = ?", (kind,)).fetchall()
        by_norm = {_fact_dedupe_key(f): fid for fid, f in existing}
        close = (difflib.get_close_matches(normalized, list(by_norm.keys()),
                                            n=1, cutoff=_FACT_DEDUPE_CUTOFF)
                  if normalized else [])
        if close:
            dup_id = by_norm[close[0]]
            c.execute(
                "UPDATE facts SET fact = ?, kind = ?, created_at = CURRENT_TIMESTAMP "
                "WHERE id = ?", (fact, kind, dup_id))
            c.commit()
            print(f"[Kogane] fact dedupe: updated existing {kind} fact (id={dup_id}) "
                  f"instead of adding a duplicate", flush=True)
            return dup_id
        cur = c.execute("INSERT INTO facts (fact, kind) VALUES (?, ?)", (fact, kind))
        c.commit()
        return cur.lastrowid

def db_list_facts(limit: int = 25) -> list:
    """General chat-context selection (_facts_and_context_messages): every
    fact EXCEPT a stale event — a past dentist appointment shouldn't
    clutter every future turn's context forever, even though it's kept
    in the DB and still visible via the full review (db_list_facts_grouped)."""
    try:
        with sqlite3.connect(DB_PATH) as c:
            rows = c.execute(
                "SELECT fact, kind, created_at FROM facts ORDER BY id DESC LIMIT ?",
                (limit * 2,)  # overselect: some rows may be dropped as stale
            ).fetchall()
        out, excluded = [], 0
        for fact, kind, created_at_raw in rows:
            created_at = _parse_db_timestamp(created_at_raw)
            if _is_event_fact_stale(fact, kind, created_at):
                excluded += 1
                continue
            out.append(fact)
            if len(out) >= limit:
                break
        if excluded:
            print(f"[Kogane] facts: {excluded} stale event(s) excluded from context",
                  flush=True)
        return out
    except Exception:
        return []

# "MY DETAILS" / "ABOUT ME": identity + preference ONLY, identity first —
# never events, tasks, or transient state (RUNBOOK evidence: a one-off
# dentist appointment leaking into a "my details" note).
_DETAILS_KINDS = ("identity", "preference")

def db_list_facts_for_details(limit: int = 50) -> list:
    try:
        with sqlite3.connect(DB_PATH) as c:
            out = []
            for kind in _DETAILS_KINDS:
                rows = c.execute(
                    "SELECT fact FROM facts WHERE kind = ? ORDER BY id DESC LIMIT ?",
                    (kind, limit)).fetchall()
                out.extend(r[0] for r in rows)
        print(f"[Kogane] my-details selection: {len(out)} fact(s) from kinds "
              f"{_DETAILS_KINDS}", flush=True)
        return out
    except Exception:
        return []

# FACT REVIEW ("what do you know about me" / "forget fact <n>"): the
# FULL unfiltered set, grouped by kind in a fixed order, INCLUDING stale
# events (marked, not dropped) — this is deliberately the one view that
# hides nothing, since it's how a leftover test artifact like "Name: D"
# gets found and removed without DB surgery.
_FACT_REVIEW_KIND_ORDER = ("identity", "preference", "event", "task", "transient")

def db_list_facts_grouped(limit_per_kind: int = 25) -> list:
    """Returns [(id, kind, fact, is_stale), ...] ordered by
    _FACT_REVIEW_KIND_ORDER then most-recent-first within each kind."""
    try:
        with sqlite3.connect(DB_PATH) as c:
            out = []
            for kind in _FACT_REVIEW_KIND_ORDER:
                rows = c.execute(
                    "SELECT id, fact, created_at FROM facts WHERE kind = ? "
                    "ORDER BY id DESC LIMIT ?", (kind, limit_per_kind)).fetchall()
                for fid, fact, created_at_raw in rows:
                    created_at = _parse_db_timestamp(created_at_raw)
                    stale = _is_event_fact_stale(fact, kind, created_at)
                    out.append((fid, kind, fact, stale))
        return out
    except Exception:
        return []

def db_forget_facts(keyword: str) -> int:
    with sqlite3.connect(DB_PATH) as c:
        cur = c.execute("DELETE FROM facts WHERE fact LIKE ?",
                        (f"%{keyword}%",))
        c.commit()
        return cur.rowcount

def db_delete_fact(fact_id: int) -> bool:
    """The true inverse of remember_fact, keyed by row id — never a
    keyword LIKE match (db_forget_facts), which could delete more than
    the one fact an Undo is meant to reverse."""
    try:
        with sqlite3.connect(DB_PATH) as c:
            cur = c.execute("DELETE FROM facts WHERE id = ?", (fact_id,))
            c.commit()
            return cur.rowcount > 0
    except Exception as exc:
        print(f"[Kogane] db_delete_fact failed: {exc}", flush=True)
        return False

ENTITY_TTL_DAYS = 7

def db_get_entity_profile(entity_key: str) -> dict | None:
    """None on a miss OR any DB error — a cache failure must never block
    a fresh lookup (see _run_hard_grounding, which treats None as a plain
    cache miss)."""
    try:
        with sqlite3.connect(DB_PATH) as c:
            row = c.execute(
                "SELECT profile_json, sources_json, fetched_at FROM entity_profiles "
                "WHERE entity_key = ?", (entity_key,)).fetchone()
        if row is None:
            return None
        # DEPRECATION FIX: SQLite's own CURRENT_TIMESTAMP (see
        # db_save_entity_profile) is always UTC but comes back as a bare
        # naive string — attach tzinfo=timezone.utc explicitly so the
        # age comparison in _run_hard_grounding can use an aware
        # datetime.now(timezone.utc) on the other side instead of the
        # deprecated datetime.utcnow(). Comparing aware-to-naive raises
        # TypeError, which is exactly why both sides need this.
        fetched_at = datetime.strptime(row[2], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return {"profile": json.loads(row[0]), "sources": json.loads(row[1]),
                "fetched_at": fetched_at}
    except Exception as exc:
        print(f"[Kogane] db_get_entity_profile failed: {exc}", flush=True)
        return None

def db_save_entity_profile(entity_key: str, profile: dict, sources: list) -> None:
    try:
        with sqlite3.connect(DB_PATH) as c:
            c.execute(
                "INSERT INTO entity_profiles (entity_key, profile_json, sources_json, fetched_at) "
                "VALUES (?, ?, ?, CURRENT_TIMESTAMP) "
                "ON CONFLICT(entity_key) DO UPDATE SET "
                "profile_json = excluded.profile_json, sources_json = excluded.sources_json, "
                "fetched_at = CURRENT_TIMESTAMP",
                (entity_key, json.dumps(profile), json.dumps(sources)))
            c.commit()
    except Exception as exc:
        print(f"[Kogane] db_save_entity_profile failed: {exc}", flush=True)

def db_add_reminder(fire_at: datetime, message: str) -> int:
    with sqlite3.connect(DB_PATH) as c:
        cur = c.execute(
            "INSERT INTO reminders (fire_at, message) VALUES (?, ?)",
            (fire_at.strftime("%Y-%m-%d %H:%M:%S"), message))
        c.commit()
        return cur.lastrowid

def db_delete_reminder(rid: int) -> bool:
    """The true inverse of set_reminder. A reminder already fired (and
    thus already announced) has nothing left to undo — only a still-
    pending one is deleted, so Undo can never retroactively un-announce
    something the player already saw."""
    try:
        with sqlite3.connect(DB_PATH) as c:
            cur = c.execute("DELETE FROM reminders WHERE id = ? AND fired = 0", (rid,))
            c.commit()
            return cur.rowcount > 0
    except Exception as exc:
        print(f"[Kogane] db_delete_reminder failed: {exc}", flush=True)
        return False

def db_pending_reminders() -> list:
    try:
        with sqlite3.connect(DB_PATH) as c:
            rows = c.execute(
                "SELECT id, fire_at, message FROM reminders WHERE fired = 0"
            ).fetchall()
        out = []
        for rid, fa, msg in rows:
            try:
                out.append((rid, datetime.strptime(fa, "%Y-%m-%d %H:%M:%S"), msg))
            except ValueError:
                pass
        return out
    except Exception:
        return []

def db_get_reminder(rid: int) -> tuple | None:
    """(fire_at, message) for the AssumptionChip's 'Change' flow, which
    needs the original message to re-associate with an updated time —
    None if it no longer exists (already undone/fired)."""
    try:
        with sqlite3.connect(DB_PATH) as c:
            row = c.execute(
                "SELECT fire_at, message FROM reminders WHERE id = ?", (rid,)
            ).fetchone()
        if not row:
            return None
        return datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S"), row[1]
    except Exception:
        return None

def db_mark_reminder_fired(rid: int) -> None:
    try:
        with sqlite3.connect(DB_PATH) as c:
            c.execute("UPDATE reminders SET fired = 1 WHERE id = ?", (rid,))
            c.commit()
    except Exception:
        pass

def db_add_contact(name: str, phone: str = "", email: str = "",
                    preferred_app: str = "", notes: str = "") -> int:
    with sqlite3.connect(DB_PATH) as c:
        cur = c.execute(
            "INSERT INTO contacts (name, phone, email, preferred_app, notes) "
            "VALUES (?, ?, ?, ?, ?)",
            (name.strip(), phone.strip(), email.strip(),
             preferred_app.strip().lower(), notes.strip()))
        c.commit()
        return cur.lastrowid

def db_list_contacts(limit: int = 200) -> list:
    try:
        with sqlite3.connect(DB_PATH) as c:
            rows = c.execute(
                "SELECT id, name, phone, email, preferred_app, notes FROM contacts "
                "ORDER BY name COLLATE NOCASE LIMIT ?", (limit,)).fetchall()
        return [{"id": r[0], "name": r[1], "phone": r[2], "email": r[3],
                 "preferred_app": r[4], "notes": r[5]} for r in rows]
    except Exception:
        return []

def db_find_contacts(query: str) -> list:
    """Fuzzy name match, deterministic order (no model involvement, rule
    8): exact name match first, then substring either direction, then a
    difflib close-match fallback (same cutoff philosophy as the app
    index's closest-match suggestions) — never invents a contact that
    isn't there, only ever narrows what's already saved."""
    q = (query or "").strip().lower()
    if not q:
        return []
    contacts = db_list_contacts()
    if not contacts:
        return []
    exact = [c for c in contacts if c["name"].strip().lower() == q]
    if exact:
        return exact
    substr = [c for c in contacts
              if q in c["name"].lower() or c["name"].lower() in q]
    if substr:
        return substr
    by_name = {c["name"]: c for c in contacts}
    close = difflib.get_close_matches(query.strip(), list(by_name.keys()),
                                       n=5, cutoff=0.6)
    return [by_name[n] for n in close]

_db_init()

# ── ERRORS ────────────────────────────────────────────────────────────
groq_client: Groq = None
# Client used for CHAT_MODEL calls (Whisper always uses groq_client
# above unconditionally — it hasn't moved provider). None until main()
# builds it via _build_chat_client; _effective_chat_client() falls back
# to groq_client while it's unset — this is what lets every existing
# test that only ever monkeypatches groq_client keep working unchanged
# (chat_client stays None in tests, so the fallback silently makes
# groq_client the de facto chat client, same as before this provider
# bridge existed). VISION MODEL SWAP: vision now shares this SAME client
# via _effective_vision_client() when VISION_PROVIDER="openrouter" (the
# default) — one OpenRouter connection for both, not a separate one.
chat_client = None

def _effective_chat_client():
    return chat_client if chat_client is not None else groq_client

def _effective_vision_client():
    """Mirrors _effective_chat_client(): groq_client when VISION_
    PROVIDER="groq", otherwise whatever CHAT_PROVIDER's own client
    resolves to (OpenRouter by default) — vision reuses the SAME
    OpenRouter connection chat already built, never a second one."""
    if VISION_PROVIDER == "groq":
        return groq_client
    return _effective_chat_client()

def _client_provider_name(client) -> str:
    """Display name for whichever client a stage actually used — "groq"
    if it's literally groq_client (also true when CHAT_PROVIDER=="groq",
    since _build_chat_client returns groq_client itself in that case),
    else CHAT_PROVIDER's own value."""
    return "groq" if client is groq_client else CHAT_PROVIDER
conversation_history: list = []
# GATE CARRY-OVER: the PREVIOUS player turn's own gate-matched tool names
# (never anything it itself carried in — see _select_tool_specs) — so a
# bare "yes" confirming a create_document/play_music/etc. offer from the
# last turn still gets that tool attached, without permanently widening
# every later turn. Cleared on a new/reopened conversation, same as
# conversation_history.
_last_turn_gated_names: set = set()

def _is_rate_limit(exc: Exception) -> bool:
    if getattr(exc, "status_code", None) == 429:
        return True
    m = str(exc).lower()
    return any(k in m for k in ("rate limit", "rate_limit", "429",
                                 "resource_exhausted", "too many requests"))

# Groq's 429 body names both the limit type and the wait, e.g.:
#   "...on tokens per day (TPD): Limit 200000, Used 200000, Requested 500.
#    Please try again in 12m36.428s. Visit https://..."
# STEP 2 evidence: a request landing right at a TPM window boundary can
# also come back as bare sub-second milliseconds — "Please try again in
# 232.499999ms." — with NO "m"/"s" component at all. The (?!s) lookahead
# on the minutes group stops "232.499999ms" from being misread as
# "232.499999 MINUTES" (the digits followed by a literal "m", which the
# old pattern matched blindly since it never checked what came after)
# — that misparse turned a 232ms wait into a fabricated ~3.9-HOUR one,
# which then skipped the short-wait TPM retry entirely (both vision's
# and grounding search's) since it looked far longer than max_wait_s.
_RATE_LIMIT_TYPE_RE = re.compile(r"\b(TPD|TPM|RPD|RPM)\b")
_RATE_LIMIT_WAIT_RE = re.compile(
    r"try again in\s+(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?"
    r"(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?",
    re.IGNORECASE)

def _parse_rate_limit(exc: Exception) -> tuple:
    """Extract (wait_seconds, limit_type) from a Groq 429 message. Either
    comes back None if the message doesn't match that specific shape —
    still a rate limit, just without the specifics to parse."""
    msg = str(exc)
    wait_s = None
    m = _RATE_LIMIT_WAIT_RE.search(msg)
    if m and any(m.groups()):
        h, mi, s, ms = m.groups()
        wait_s = ((float(h) if h else 0.0) * 3600 + (float(mi) if mi else 0.0) * 60
                  + (float(s) if s else 0.0) + (float(ms) if ms else 0.0) / 1000.0)
    tm = _RATE_LIMIT_TYPE_RE.search(msg)
    limit_type = tm.group(1).upper() if tm else None
    return wait_s, limit_type

class _RateLimitError(Exception):
    """A 429 that survived the CHAT_MODEL_FALLBACK retry (or, for vision,
    had no fallback model to try at all) — carries the wait time/limit
    type parsed from Groq's own message (see _parse_rate_limit) so
    _rate_limit_message can name real minutes instead of a generic
    "something went wrong". fallback_failed=False would mean an
    automatic fallback attempt is still in flight — no current call site
    raises this while that's true, but _rate_limit_message honors it."""
    def __init__(self, wait_s: float | None = None, limit_type: str | None = None,
                 fallback_failed: bool = True):
        super().__init__(f"rate_limit_exceeded wait_s={wait_s} limit_type={limit_type}")
        self.wait_s = wait_s
        self.limit_type = limit_type
        self.fallback_failed = fallback_failed

# PROVIDER-AGNOSTIC ERROR COPY: which provider actually served/failed
# THIS turn — read from _LAST_TURN_FACTS (set at turn start from the
# real effective client, not just CHAT_PROVIDER verbatim — see
# ask_groq's own initial_provider comment; overwritten per-stage by
# _retry_on_fallback_chat_model if a 429 walks the fallback chain) so
# error copy always names the provider that actually failed, never a
# hardcoded "Groq" regardless of CHAT_PROVIDER. Falls back to
# CHAT_PROVIDER's own display name if nothing turn-specific was ever
# set (e.g. a failure before the first attempt this process has made).
def _current_provider_display() -> str:
    provider = _LAST_TURN_FACTS.get("provider_used") or CHAT_PROVIDER
    return _PROVIDER_LABELS.get(provider, provider.title())

def _rate_limit_message(exc: "_RateLimitError") -> str:
    if exc.wait_s is not None:
        mins = max(1, math.ceil(exc.wait_s / 60))
        wait_phrase = f"about {mins} minute{'s' if mins != 1 else ''}"
    else:
        wait_phrase = "shortly"
    msg = (f"I've used up today's thinking allowance with "
           f"{_current_provider_display()}. It frees up in {wait_phrase}")
    if not exc.fallback_failed:
        msg += ", or I can keep going on my smaller backup model automatically."
    else:
        msg += "."
    return msg

def _fmt_err(exc: Exception) -> str:
    msg = str(exc).replace("\n", " ").strip()
    return msg[:300] + ("…" if len(msg) > 300 else "")

_MODEL_NOT_FOUND_ID_RE = re.compile(r"model `([^`]+)`")

def _model_gone_message(exc: Exception) -> str | None:
    """A 404 model_not_found error names the missing model right in its
    own message (confirmed against the live API — see VISION_MODEL's
    deprecation comment) — extract it and say exactly which config
    constant is stale, instead of a generic "something went wrong".
    None if this isn't that specific error (a different 404, or none)."""
    body = getattr(exc, "body", None)
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict) or error.get("code") != "model_not_found":
        return None
    m = _MODEL_NOT_FOUND_ID_RE.search(str(error.get("message") or ""))
    missing = m.group(1) if m else ""
    # VISION_MODEL is always Groq-only regardless of CHAT_PROVIDER (see
    # its own config comment) — "Groq" here is always accurate, not a
    # hardcoded guess. CHAT_MODEL and the generic case name whichever
    # provider actually served this turn.
    if missing == VISION_MODEL:
        return "My vision model was retired by Groq. Update VISION_MODEL in the config."
    if missing == CHAT_MODEL:
        return (f"My chat model was retired by {_current_provider_display()}. "
                f"Update CHAT_MODEL in the config.")
    return (f"{_current_provider_display()} doesn't recognize the model "
            f"'{missing or '?'}' — it may have been retired. Check "
            f"CHAT_MODEL/VISION_MODEL in the config.")

def _user_facing_error(exc: Exception) -> str:
    if isinstance(exc, _RateLimitError):
        return _rate_limit_message(exc)
    if _is_rate_limit(exc):
        return "Too many requests. Wait 30 seconds, then restate your objective."
    status = getattr(exc, "status_code", None)
    if status == 401:
        provider = _LAST_TURN_FACTS.get("provider_used") or CHAT_PROVIDER
        key_env = PROVIDERS.get(provider, {}).get("api_key_env", "GROQ_API_KEY")
        return f"Invalid API key. Check {key_env} in your .env file."
    if status == 403:
        return "API access denied. Your key may lack permission for this model."
    if status == 404:
        model_gone = _model_gone_message(exc)
        if model_gone is not None:
            return model_gone
    if status in (502, 503, 504):
        return f"The relay to {_current_provider_display()} is temporarily severed. Try again shortly."
    if isinstance(exc, _VisionEmptyContentError):
        return ("Couldn't get a readable answer from any vision model for that "
                "capture — try snipping it again.")
    err = str(exc).lower()
    if any(k in err for k in ("connection", "timeout", "network", "resolve",
                               "unreachable", "eof", "ssl")):
        return f"Can't reach {_current_provider_display()}. Check your internet connection."
    return "Something went wrong. Try again."

# ── TOOLS ─────────────────────────────────────────────────────────────
# Each tool is a pure function (no widgets — they run on the worker
# thread). Anything that must happen on the GUI thread (reminders, the
# snip overlay) is requested via callback/sentinel instead of done here.

_SNIP_SENTINEL = "__KOGANE_SNIP__"
_AMBIGUOUS_SENTINEL = "__KOGANE_AMBIGUOUS__"

# Uniform success marker for ACTION_TOOLS (see that set below): a tool
# prefixes its OWN return string with this the moment — and only the
# moment — it has a CONFIRMED positive outcome. Nothing else (status
# narration, the model's tool-role message, history) ever sees the raw
# marker; only the short-circuit decision reads it (_is_confirmed_
# action_success), and _strip_ok removes it before anything is
# displayed or fed back to the model.
_OK_PREFIX = "OK: "
# TYPED OUTCOMES ticket (COMPOUND HONESTY, FIX A): a real third state,
# never folded into either success or failure — the tool genuinely ran
# and its own check (e.g. a verifier poll) could not confirm the result
# within its budget. See _action_outcome/ACTION_TOOLS for how the
# reporting layer reads this instead of ever re-deriving it from words
# in the result text.
_UNVERIFIED_PREFIX = "UNVERIFIED: "

def _strip_ok(result: str) -> str:
    if result.startswith(_OK_PREFIX):
        return result[len(_OK_PREFIX):]
    if result.startswith(_UNVERIFIED_PREFIX):
        return result[len(_UNVERIFIED_PREFIX):]
    return result

# ── LAUNCH VERIFICATION (second-layer proof an "opened" action opened) ──
# open_app/open_url/compose_email/.ics/[FILE:] cards only ever reported
# their OWN launch-tense claim — os.startfile not raising, or (for
# open_app's shell fallback) a clean subprocess exit. None of that
# proves a window ever actually appeared (evidence: open_url once said
# "Opened https://www.amazon.com/... in your browser" and nothing
# opened; open_app once said "Launched calendar." over a shell error).
# A window/process snapshot taken right before the launch, compared
# against a re-snapshot _LAUNCH_VERIFY_DELAY_S later (see LaunchVerifier
# below), is genuine second-layer evidence instead of another guess.
_LAUNCH_VERIFY_DELAY_S = 1.5
# COLD-START RETRY: a cold browser (or a Store/PWA app launched via
# shell:AppsFolder) can take longer than _LAUNCH_VERIFY_DELAY_S to put a
# window on screen — os.startfile/webbrowser.open not raising only means
# the OS accepted the request, not that anything appeared yet (evidence:
# an identical open_url request needed a THIRD try before a cold browser
# process actually opened it). Retry-eligible kinds get this longer delay
# for BOTH the initial check and the one retry, instead of silently
# reporting failure on a launch that just hadn't finished starting yet.
_COLD_START_RETRY_DELAY_S = 2.0

# LAUNCHER-BROKERED POLL WINDOW (FORTNITE PROCESS-VERIFICATION ticket):
# an Epic (com.epicgames.launcher://) or Steam (steam://) deep-link hands
# off to a SEPARATE launcher process, which itself may cold-start, run an
# update/auth check, then spawn the real game process — confirmed live:
# Fortnite's own LaunchExecutable is FortniteLauncher.exe, an
# intermediate anti-cheat stub, not the final game binary. The single
# 1.5s/one-retry shape above is far too short for that hand-off; these
# targets instead get a real poll loop (see LaunchVerifier.run) —
# up to _LAUNCHER_POLL_WINDOW_S total, checking every
# _LAUNCHER_POLL_INTERVAL_S, ending the moment evidence appears.
_LAUNCHER_POLL_WINDOW_S = 60.0
_LAUNCHER_POLL_INTERVAL_S = 2.0
# Known launcher/broker process basenames (not per-game — the launcher
# app itself, not the title being launched) whose presence during the
# poll is "starting" evidence even before the title's own process/window
# shows up, so the status line never sits silent for up to a minute.
_LAUNCHER_BROKER_PROCESS_NAMES = {
    "epicgameslauncher.exe", "epicwebhelper.exe",
    "steam.exe", "steamwebhelper.exe", "steamservice.exe",
}

# OPEN_URL VERIFY TIGHTENING: bare foreground-window-changed used to be
# treated as proof a URL opened — but an ALREADY-OPEN browser can regain
# foreground (alt-tab race, a notification toast closing, etc.) with
# nothing actually navigated, and that used to verify=True falsely. For
# kind=="open_url" specifically, a foreground change only counts as
# evidence if the new foreground window is owned by a known browser
# process — see _evaluate_launch's open_url branch.
_BROWSER_EXE_NAMES = {"chrome.exe", "msedge.exe", "firefox.exe", "opera.exe",
                      "brave.exe", "vivaldi.exe", "iexplore.exe"}

def _hwnd_owner_exe(hwnd) -> str | None:
    """Best-effort lowercased exe basename owning a window handle. None on
    any failure or missing pywin32 — never fatal, just means the
    browser-process check below can't confirm and falls through to
    requiring a new window instead."""
    if not hwnd or win32process is None or win32api is None or win32con is None:
        return None
    handle = None
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        handle = win32api.OpenProcess(
            win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid)
        path = win32process.GetModuleFileNameEx(handle, 0)
        return os.path.basename(path).lower()
    except Exception:
        return None
    finally:
        if handle is not None:
            try:
                win32api.CloseHandle(handle)
            except Exception:
                pass

def _snapshot_state(exe_hint: str | None = None, install_dir: str | None = None,
                     exe_basename: str | None = None) -> dict:
    """Point-in-time window/process state. Pure — only reads user32 via
    win32gui, never touches a Qt widget, safe to call from any thread.
    exe_hint/install_dir/exe_basename (if given) additionally collect
    PIDs of matching running processes (see _matching_pids) — skipped
    when all are None to avoid the system-wide process walk when
    nothing needs it. {"foreground": None, "windows": frozenset(),
    "pids": frozenset()} if pywin32's win32gui isn't installed —
    callers must treat that as "can't verify", never as "nothing
    changed"."""
    if win32gui is None:
        return {"foreground": None, "windows": frozenset(), "pids": frozenset(),
                "foreground_exe": None}
    foreground = win32gui.GetForegroundWindow()
    windows = []
    def _collect(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd):
            windows.append(hwnd)
    try:
        win32gui.EnumWindows(_collect, None)
    except Exception:
        pass
    pids = (_matching_pids(exe_hint, install_dir, exe_basename)
            if (exe_hint or install_dir or exe_basename) else frozenset())
    return {"foreground": foreground, "windows": frozenset(windows),
            "pids": pids, "foreground_exe": _hwnd_owner_exe(foreground)}

def _get_process_image_path(pid: int) -> str | None:
    """Full exe path for a running process. Uses
    PROCESS_QUERY_LIMITED_INFORMATION + QueryFullProcessImageNameW (via
    ctypes — pywin32's own win32process module doesn't wrap that API)
    instead of the older PROCESS_QUERY_INFORMATION | PROCESS_VM_READ +
    GetModuleFileNameEx combo: an anti-cheat-protected process
    (confirmed live against Fortnite, which runs under EasyAntiCheat)
    denies the latter's broader access rights but allows the limited
    query. None on any failure — most system processes are a different
    user/SYSTEM-owned and always deny access; never fatal."""
    if win32api is None or win32con is None:
        return None
    handle = None
    try:
        handle = win32api.OpenProcess(
            win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        buf_len = ctypes.wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        ok = ctypes.windll.kernel32.QueryFullProcessImageNameW(
            ctypes.wintypes.HANDLE(int(handle)), 0, buf, ctypes.byref(buf_len))
        return buf.value if ok else None
    except Exception:
        return None
    finally:
        if handle is not None:
            try:
                win32api.CloseHandle(handle)
            except Exception:
                pass

def _pid_alive(pid: int) -> bool:
    if win32process is None or not pid:
        return False
    try:
        return pid in win32process.EnumProcesses()
    except Exception:
        return False

def _matching_pids(exe_hint: str | None, install_dir: str | None = None,
                    exe_basename: str | None = None) -> frozenset:
    """PIDs of running processes matching by whichever signal is
    available:
    - install_dir given: the process's own exe path lives under that
      directory (path-based — survives a launcher spawning a
      differently-named binary than what its own manifest lists; e.g.
      Fortnite's Epic manifest LaunchExecutable is FortniteLauncher.exe,
      but the real game process is FortniteClient-Win64-Shipping.exe,
      confirmed live — both live under the same InstallLocation, which
      is the only stable signal).
    - exe_basename given: the process's exe basename matches exactly
      (case-insensitive) — checked in ADDITION to install_dir, not
      instead of it.
    - neither given: falls back to the original substring-in-basename
      match against exe_hint (aliases like "chrome"/"spotify"/"code",
      where the alias string usually IS the real exe name).
    Every per-process lookup failure (most system processes — different
    user/SYSTEM-owned) is silently skipped, never fatal."""
    if win32process is None or win32api is None or win32con is None:
        return frozenset()
    hint = (exe_hint or "").strip().lower().rstrip(":")
    install_dir_norm = (os.path.normcase(os.path.normpath(install_dir))
                         if install_dir else None)
    exe_basename_norm = exe_basename.strip().lower() if exe_basename else None
    if not hint and not install_dir_norm and not exe_basename_norm:
        return frozenset()
    try:
        raw_pids = win32process.EnumProcesses()
    except Exception:
        return frozenset()
    pids = set()
    for pid in raw_pids:
        if pid == 0:
            continue
        path = _get_process_image_path(pid)
        if not path:
            continue
        if install_dir_norm or exe_basename_norm:
            if install_dir_norm and os.path.normcase(path).startswith(install_dir_norm):
                pids.add(pid)
            elif exe_basename_norm and os.path.basename(path).lower() == exe_basename_norm:
                pids.add(pid)
        elif hint and hint in os.path.basename(path).lower():
            pids.add(pid)
    return frozenset(pids)

def _matching_pids_any_broker() -> bool:
    """True if any known Epic/Steam launcher-broker process (the
    launcher app itself, not the title being launched — see
    _LAUNCHER_BROKER_PROCESS_NAMES) is currently running. Used only
    during a launcher-brokered LaunchVerifier poll, to say 'starting'
    instead of sitting silent for up to a minute."""
    if win32process is None or win32api is None or win32con is None:
        return False
    try:
        raw_pids = win32process.EnumProcesses()
    except Exception:
        return False
    for pid in raw_pids:
        if pid == 0:
            continue
        path = _get_process_image_path(pid)
        if path and os.path.basename(path).lower() in _LAUNCHER_BROKER_PROCESS_NAMES:
            return True
    return False

def _evaluate_launch(before: dict, after: dict, kind: str) -> tuple:
    """Pure comparison of two _snapshot_state() dicts (or hand-built
    equivalents — this is the piece run_tests.py exercises directly with
    mocked snapshots). kind == "open_app": a new pid for the resolved
    exe OR a new top-level window. Anything else (open_url/mailto/.eml/
    .ics/file cards): a new top-level window OR the foreground window
    changing — we can't see inside a browser's tabs, so this catches
    nothing-happened, not wrong-page. Returns (verified, detail)."""
    if win32gui is None:
        return False, "pywin32 unavailable — could not verify"
    new_windows = bool(after["windows"] - before["windows"])
    if kind == "open_app":
        new_pid = bool(after["pids"] - before["pids"])
        if new_pid or new_windows:
            return True, ("new window" if new_windows else "new process")
        return False, "no new process or window observed"
    foreground_changed = (after["foreground"] != before["foreground"]
                           and after["foreground"] not in (None, 0))
    if kind == "open_url":
        browser_foreground = (foreground_changed
                               and after.get("foreground_exe") in _BROWSER_EXE_NAMES)
        if new_windows or browser_foreground:
            detail = ("new window" if new_windows
                       else f"foreground -> {after.get('foreground_exe')}")
            return True, detail
        return False, "no new window or browser foreground change observed"
    if foreground_changed or new_windows:
        return True, ("new window" if new_windows else "foreground changed")
    return False, "no new window or foreground change observed"

def _format_verify_tag(kind: str, exe_hint: str | None, label: str | None, snap: dict,
                        install_dir: str | None = None,
                        exe_basename: str | None = None) -> str:
    windows_csv = ",".join(str(h) for h in snap["windows"])
    pids_csv = ",".join(str(p) for p in snap["pids"])
    return (f" [VERIFY:{kind}|{exe_hint or ''}|{label or ''}|"
            f"{snap['foreground']}|{windows_csv}|{pids_csv}|"
            f"{install_dir or ''}|{exe_basename or ''}]")

# ── APP DISCOVERY INDEX ──────────────────────────────────────────────
# Windows Store/PWA apps (Crunchyroll, etc.) have no plain .exe on PATH,
# so shell command resolution alone can't find them — index Start Menu
# .lnk shortcuts AND the shell:AppsFolder UWP namespace once at startup,
# on a background thread, so open_app can match against real installed
# apps instead of only the hardcoded alias map. Refreshed on demand only
# (see _match_refresh_apps_fastpath) — no background polling.
_app_index: dict[str, str] = {}
_app_index_lock = threading.Lock()

def _app_index_snapshot() -> dict:
    with _app_index_lock:
        return dict(_app_index)

# Real InstallLocation/exe data for launcher-brokered sources (Epic,
# Steam) — see _matching_pids/_scan_epic_manifests/_scan_steam_apps.
# Keyed the same way as _app_index (lowercased display/app name).
_app_exe_hints: dict[str, dict] = {}
_app_exe_hints_lock = threading.Lock()

def _app_exe_hints_snapshot() -> dict:
    with _app_exe_hints_lock:
        return dict(_app_exe_hints)

# SETTINGS-LIKE ENTRY LEDGER (OFFICE RESOLUTION QUALITY ticket, FIX B):
# lowercased _app_index keys classified as a settings/preferences/
# control-panel sub-item rather than a real application — see
# _is_settings_like_name/_is_settings_like_target. Never removed from
# _app_index itself (an exact-name request for one still works); only
# excluded from the FUZZY steps of _resolve_app_index so they can never
# manufacture confidence or win a substring tie against a real app.
_app_index_settings_like: set = set()
_app_index_settings_like_lock = threading.Lock()

def _app_index_settings_like_snapshot() -> set:
    with _app_index_settings_like_lock:
        return set(_app_index_settings_like)

# FABRICATION GUARD LEDGER (FORTNITE PROCESS-VERIFICATION ticket): a
# genuinely CONFIRMED open_app launch (LaunchVerifier.verified fired
# True) is recorded here so a LATER turn — with no open_app tool call
# of its own — can still tell a truthful "yes, X is still running"
# claim apart from fabrication, by consulting LIVE process state
# instead of asserting a negative from an empty turn_tool_calls (the
# old behaviour: _detect_action_fabrication had zero cross-turn memory
# and no live-state check at all — see _detect_action_fabrication).
_confirmed_launches: dict[str, dict] = {}
_confirmed_launches_lock = threading.Lock()

def _record_confirmed_launch(name: str, install_dir: str | None = None,
                              exe_basename: str | None = None) -> None:
    with _confirmed_launches_lock:
        _confirmed_launches[_normalize_app_key(name)] = {
            "name": name, "install_dir": install_dir, "exe_basename": exe_basename,
        }

def _is_launch_still_alive(name: str) -> bool:
    """Live check, not a trust-forever ledger read: a past confirmed
    launch only still counts if a matching process is ACTUALLY running
    right now (see _matching_pids)."""
    with _confirmed_launches_lock:
        entry = _confirmed_launches.get(_normalize_app_key(name))
    if entry is None:
        return False
    install_dir, exe_basename = entry.get("install_dir"), entry.get("exe_basename")
    if not install_dir and not exe_basename:
        return False
    return bool(_matching_pids(None, install_dir, exe_basename))

def _reply_claims_a_still_running_app(reply: str) -> bool:
    """Truthful-recap allowance for _detect_action_fabrication's
    open_app case — same shape as _detect_music_fabrication's existing
    _rt_music_state allowance (see that function's docstring). A claim
    is only ever excused this way for an app THIS SESSION actually
    confirmed launched (a real LaunchVerifier win, never a guess) AND
    that's still alive right now."""
    reply_lower = reply.lower()
    with _confirmed_launches_lock:
        names = [e["name"] for e in _confirmed_launches.values()]
    for name in names:
        if name.lower() in reply_lower and _is_launch_still_alive(name):
            return True
    return False

def _resolve_lnk_target(shell_com, lnk_path: str) -> str | None:
    """Real on-disk TargetPath a .lnk points to, via WScript.Shell —
    used only for settings-entry classification (OFFICE RESOLUTION
    QUALITY ticket, FIX B). The .lnk path itself is still what
    os.startfile opens; this never changes what gets launched."""
    try:
        target = shell_com.CreateShortcut(lnk_path).TargetPath
        return target or None
    except Exception:
        return None

_SETTINGS_LIKE_TARGET_EXTS = {".cpl", ".msc"}
# Host processes a settings/admin applet is opened THROUGH rather than
# as its own process — a shell-execute, not a real application launch.
_SETTINGS_LIKE_HOST_BASENAMES = {"control.exe", "rundll32.exe", "mmc.exe"}

def _is_settings_like_target(target_path: str | None) -> bool:
    if not target_path:
        return False
    ext = os.path.splitext(target_path)[1].lower()
    if ext in _SETTINGS_LIKE_TARGET_EXTS:
        return True
    return os.path.basename(target_path).lower() in _SETTINGS_LIKE_HOST_BASENAMES

def _scan_start_menu_lnks(index: dict, settings_like: set | None = None) -> None:
    """settings_like, when passed, collects the lowercased name of any
    shortcut whose REAL resolved target is a control-panel applet
    (.cpl/.msc) or opened via a shell-execute host (control.exe/
    rundll32.exe/mmc.exe) — see _is_settings_like_target. Best-effort:
    a missing pywin32 or a COM failure on one shortcut just skips
    classification for that entry, never the index entry itself."""
    roots = [
        os.path.join(os.environ.get("APPDATA", ""),
                      "Microsoft", "Windows", "Start Menu", "Programs"),
        os.path.join(os.environ.get("PROGRAMDATA", ""),
                      "Microsoft", "Windows", "Start Menu", "Programs"),
    ]
    shell_com = None
    com_initialized = False
    if settings_like is not None and pythoncom is not None and Dispatch is not None:
        try:
            pythoncom.CoInitialize()
            com_initialized = True
            shell_com = Dispatch("WScript.Shell")
        except Exception as exc:
            print(f"[Kogane] app index: shortcut-target COM init failed: "
                  f"{_fmt_err(exc)}", flush=True)
    try:
        for root in roots:
            if not root or not os.path.isdir(root):
                continue
            for dirpath, _dirnames, filenames in os.walk(root):
                for fn in filenames:
                    if fn.lower().endswith(".lnk"):
                        name = os.path.splitext(fn)[0].strip()
                        if name:
                            full = os.path.join(dirpath, fn)
                            index[name.lower()] = full
                            if shell_com is not None and _is_settings_like_target(
                                    _resolve_lnk_target(shell_com, full)):
                                settings_like.add(name.lower())
    finally:
        if com_initialized:
            pythoncom.CoUninitialize()

# APP INDEX GAPS: Desktop shortcuts (e.g. a game launcher's own .lnk
# dropped there by its installer) were never indexed at all — a shortcut
# living ONLY on the Desktop failed regardless of phrasing, since the
# index simply had no entry for it. Non-recursive (a bare *.lnk listing,
# not os.walk) — Desktop is flat by convention and subfolders there are
# the player's own organization, not app shortcuts to index.
def _scan_desktop_lnks(index: dict) -> None:
    roots = [
        os.path.join(os.environ.get("USERPROFILE", ""), "Desktop"),
        os.path.join(os.environ.get("PUBLIC", ""), "Desktop"),
    ]
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for fn in entries:
            if fn.lower().endswith(".lnk"):
                name = os.path.splitext(fn)[0].strip()
                if name:
                    index[name.lower()] = os.path.join(root, fn)

def _scan_uwp_apps(index: dict) -> None:
    if pythoncom is None or Dispatch is None:
        return
    pythoncom.CoInitialize()
    try:
        shell = Dispatch("Shell.Application")
        folder = shell.Namespace("shell:AppsFolder")
        if folder is None:
            return
        for item in folder.Items():
            try:
                name = str(item.Name or "").strip()
                path = str(item.Path or "").strip()
            except Exception:
                continue
            if not name or not path:
                continue
            # shell:AppsFolder lists both real UWP/Store apps (Path is an
            # AppUserModelID like "Publisher.App_hash!App" or a bare
            # Squirrel/Electron AUMID like "com.squirrel.Discord.Discord"
            # — neither is launchable on its own, both need the
            # shell:AppsFolder\ prefix) AND legacy desktop apps pinned
            # there (Path is already a real, directly-launchable
            # filesystem path, e.g. "C:\...\btweb.exe" — prefixing THOSE
            # with shell:AppsFolder\ produces a target os.startfile can't
            # resolve). A filesystem path is the only one starting with a
            # drive letter or UNC root; everything else is an AUMID.
            is_filesystem_path = bool(re.match(r"^[A-Za-z]:\\|^\\\\", path))
            index[name.lower()] = path if is_filesystem_path else "shell:AppsFolder\\" + path
    except Exception as exc:
        print(f"[Kogane] app index: UWP enumeration failed: {_fmt_err(exc)}", flush=True)
    finally:
        pythoncom.CoUninitialize()

# LAUNCHER-MANIFEST SOURCES (FORTNITE INVENTORY ticket): Fortnite (Epic-
# installed) was reported missing while genuinely installed — none of
# the three sources above ever enumerate a launcher-managed game at
# all, since those install outside Start Menu/Desktop/Store entirely.
# Confirmed live on THIS machine before writing either scanner: Epic's
# manifest for Fortnite really is sitting at the path below
# ({"DisplayName": "Fortnite", "AppName": "Fortnite", ...}), and Steam's
# real appmanifest_*.acf files list Apex Legends/Among Us/Wallpaper
# Engine in exactly the field shape parsed here.
def _scan_epic_manifests(index: dict, exe_hints: dict, manifests_dir: str | None = None) -> None:
    """Epic Games Launcher: one *.item JSON manifest per installed app
    under ProgramData\\Epic\\EpicGamesLauncher\\Data\\Manifests. Each
    manifest is independently try/excepted — one unreadable/malformed
    file (a non-.item stray, e.g. the 'Pending' file confirmed present
    here) never kills the rest of the scan. Launch target is the
    launcher's own silent deep-link, not the raw install exe — Epic
    titles need the launcher's DRM/auth handshake first, so bypassing
    it would fail even for a genuinely installed game.

    exe_hints[name] carries InstallLocation/LaunchExecutable for
    live process verification (FORTNITE PROCESS-VERIFICATION ticket) —
    confirmed live against Fortnite's real manifest: LaunchExecutable
    ("FortniteGame/Binaries/Win64/FortniteLauncher.exe") is itself an
    intermediate anti-cheat launcher stub, NOT the actual game process
    (FortniteClient-Win64-Shipping.exe), so matching is install_dir
    PATH-based (any process under InstallLocation), with the
    LaunchExecutable basename kept only as a secondary signal."""
    manifests_dir = manifests_dir or os.path.join(
        os.environ.get("ProgramData", ""), "Epic", "EpicGamesLauncher",
        "Data", "Manifests")
    if not manifests_dir or not os.path.isdir(manifests_dir):
        return
    for fn in os.listdir(manifests_dir):
        if not fn.lower().endswith(".item"):
            continue
        try:
            with open(os.path.join(manifests_dir, fn), encoding="utf-8") as f:
                data = json.load(f)
            display_name = str(data.get("DisplayName", "")).strip()
            app_name = str(data.get("AppName", "")).strip()
            install_location = str(data.get("InstallLocation", "")).strip()
            launch_executable = str(data.get("LaunchExecutable", "")).strip()
        except Exception as exc:
            print(f"[Kogane] app index: Epic manifest {fn!r} unreadable: "
                  f"{_fmt_err(exc)}", flush=True)
            continue
        if not display_name or not app_name:
            continue
        index[display_name.lower()] = (
            f"com.epicgames.launcher://apps/{app_name}?action=launch&silent=true")
        if install_location:
            exe_hints[display_name.lower()] = {
                "install_dir": install_location,
                "exe_basename": (os.path.basename(launch_executable.replace("/", os.sep))
                                  if launch_executable else None),
            }

_STEAM_APPID_RE = re.compile(r'"appid"\s*"(\d+)"')
_STEAM_NAME_RE = re.compile(r'"name"\s*"([^"]*)"')
_STEAM_LIBRARY_PATH_RE = re.compile(r'"path"\s*"([^"]*)"')
_STEAM_INSTALLDIR_RE = re.compile(r'"installdir"\s*"([^"]*)"')

def _find_steam_root() -> str | None:
    for base_env in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(base_env, "")
        if base and os.path.isdir(os.path.join(base, "Steam")):
            return os.path.join(base, "Steam")
    return None

def _scan_steam_apps(index: dict, exe_hints: dict, steam_root: str | None = None) -> None:
    """Steam: one appmanifest_<appid>.acf per installed game, under every
    library folder libraryfolders.vdf lists (not just the default
    install — a second drive/library is common). Valve's VDF is a
    plain quoted key/value text format, not JSON — appid/name pulled
    with a targeted regex rather than a full VDF parser dependency for
    two fields. Each manifest file independently try/excepted, same as
    Epic's scan.

    exe_hints[name]["install_dir"] = <steamapps>/common/<installdir> —
    the .acf's own "installdir" key names a folder under that library's
    steamapps/common, confirmed live against a real Apex Legends
    install. No exe name is available from the .acf itself (that lives
    in Steam's binary appinfo.vdf cache, not worth a parser for one
    field) — install_dir alone is enough for path-based process
    matching, same as Epic's."""
    steam_root = steam_root or _find_steam_root()
    if not steam_root:
        return
    steamapps_dirs = {os.path.join(steam_root, "steamapps")}
    try:
        with open(os.path.join(steam_root, "steamapps", "libraryfolders.vdf"),
                  encoding="utf-8") as f:
            vdf_text = f.read()
        for raw_path in _STEAM_LIBRARY_PATH_RE.findall(vdf_text):
            steamapps_dirs.add(os.path.join(raw_path.replace("\\\\", "\\"), "steamapps"))
    except Exception as exc:
        print(f"[Kogane] app index: libraryfolders.vdf unreadable: {_fmt_err(exc)}", flush=True)
    for steamapps_dir in steamapps_dirs:
        if not os.path.isdir(steamapps_dir):
            continue
        for fn in os.listdir(steamapps_dir):
            if not (fn.lower().startswith("appmanifest_") and fn.lower().endswith(".acf")):
                continue
            try:
                with open(os.path.join(steamapps_dir, fn), encoding="utf-8",
                           errors="replace") as f:
                    acf_text = f.read()
            except Exception as exc:
                print(f"[Kogane] app index: Steam manifest {fn!r} unreadable: "
                      f"{_fmt_err(exc)}", flush=True)
                continue
            appid_m = _STEAM_APPID_RE.search(acf_text)
            name_m = _STEAM_NAME_RE.search(acf_text)
            installdir_m = _STEAM_INSTALLDIR_RE.search(acf_text)
            if not appid_m or not name_m or not name_m.group(1).strip():
                continue
            name_key = name_m.group(1).strip().lower()
            index[name_key] = f"steam://rungameid/{appid_m.group(1)}"
            if installdir_m and installdir_m.group(1).strip():
                exe_hints[name_key] = {
                    "install_dir": os.path.join(steamapps_dir, "common",
                                                 installdir_m.group(1).strip()),
                    "exe_basename": None,
                }

# SETTINGS-LIKE NAME CLASSIFICATION (OFFICE RESOLUTION QUALITY ticket,
# FIX B): a display name naming a preferences/settings/repair/uninstall
# sub-item, not a real application — "Office Language Preferences",
# "Uninstall WPS Office", "WPS Office Configuration Tools" all match;
# "WPS Office" and "Telemetry Log for Office" don't. Applied to the
# MERGED index below (not per-source) so it also catches entries that
# only ever come from the UWP/AppsFolder scan (Office Language
# Preferences resolves that way on this machine, not via a Start Menu
# .lnk) alongside the .cpl/.msc target check _scan_start_menu_lnks does
# for filesystem-backed shortcuts. Whole-word so "language" doesn't
# false-positive inside an unrelated compound name.
_SETTINGS_LIKE_NAME_RE = re.compile(
    r"\b(preferences?|options?|settings?|languages?|repair|uninstall|configuration)\b",
    re.IGNORECASE)

def _is_settings_like_name(name: str) -> bool:
    return bool(_SETTINGS_LIKE_NAME_RE.search(name))

def _build_app_index() -> tuple:
    # Each source scans into its OWN dict so per-source counts are just
    # len() — no separate bookkeeping needed — then merges in a fixed
    # precedence (start menu -> desktop -> store -> epic -> steam) so a
    # name collision across sources has a deterministic winner instead
    # of dict-merge order depending on which scan happened to run first.
    # Returns (index, exe_hints, settings_like) — exe_hints only has
    # entries for sources that can supply real InstallLocation/exe data
    # (Epic, Steam — see _matching_pids), used for live process
    # verification. settings_like is populated by name (see
    # _is_settings_like_name, applied to the merged index) and by real
    # shortcut target (Start Menu .lnk scan only, see
    # _is_settings_like_target) — see _resolve_app_index's own FIX A
    # for how it's used to break fuzzy ties without ever manufacturing
    # confidence in a control-panel applet or preferences sub-item.
    start_menu_idx: dict[str, str] = {}
    desktop_idx: dict[str, str] = {}
    store_idx: dict[str, str] = {}
    epic_idx: dict[str, str] = {}
    steam_idx: dict[str, str] = {}
    epic_exe_hints: dict[str, dict] = {}
    steam_exe_hints: dict[str, dict] = {}
    settings_like: set = set()
    try:
        _scan_start_menu_lnks(start_menu_idx, settings_like)
    except Exception as exc:
        print(f"[Kogane] app index: Start Menu scan failed: {_fmt_err(exc)}", flush=True)
    try:
        _scan_desktop_lnks(desktop_idx)
    except Exception as exc:
        print(f"[Kogane] app index: Desktop scan failed: {_fmt_err(exc)}", flush=True)
    try:
        _scan_uwp_apps(store_idx)
    except Exception as exc:
        print(f"[Kogane] app index: UWP scan failed: {_fmt_err(exc)}", flush=True)
    try:
        _scan_epic_manifests(epic_idx, epic_exe_hints)
    except Exception as exc:
        print(f"[Kogane] app index: Epic scan failed: {_fmt_err(exc)}", flush=True)
    try:
        _scan_steam_apps(steam_idx, steam_exe_hints)
    except Exception as exc:
        print(f"[Kogane] app index: Steam scan failed: {_fmt_err(exc)}", flush=True)
    print(f"[Kogane] app index: {len(start_menu_idx)} start-menu, "
          f"{len(desktop_idx)} desktop, {len(store_idx)} store, "
          f"{len(epic_idx)} epic, {len(steam_idx)} steam", flush=True)
    index: dict[str, str] = {}
    index.update(start_menu_idx)
    index.update(desktop_idx)
    index.update(store_idx)
    index.update(epic_idx)
    index.update(steam_idx)
    exe_hints: dict[str, dict] = {}
    exe_hints.update(epic_exe_hints)
    exe_hints.update(steam_exe_hints)
    for k in index:
        if _is_settings_like_name(k):
            settings_like.add(k)
    if settings_like:
        print(f"[Kogane] app index: {len(settings_like)} settings-like "
              f"entr{'y' if len(settings_like) == 1 else 'ies'} excluded from fuzzy "
              f"open_app matching", flush=True)
    return index, exe_hints, settings_like

def _build_app_index_bg() -> None:
    """Runs on a daemon thread, started AFTER the window/tray icon is up
    (see main()) so index building never delays app launch."""
    global _app_index, _app_exe_hints, _app_index_settings_like
    try:
        idx, exe_hints, settings_like = _build_app_index()
    except Exception as exc:
        print(f"[Kogane] app index build failed: {_fmt_err(exc)}", flush=True)
        idx, exe_hints, settings_like = {}, {}, set()
    with _app_index_lock:
        _app_index = idx
    with _app_exe_hints_lock:
        _app_exe_hints = exe_hints
    with _app_index_settings_like_lock:
        _app_index_settings_like = settings_like
    print(f"[Kogane] app index built: {len(idx)} entries", flush=True)

def start_app_index_build() -> None:
    threading.Thread(target=_build_app_index_bg, daemon=True).start()

_REFRESH_APPS_FASTPATH_RE = re.compile(
    r"^(refresh\s+apps?|rescan\s+apps?|refresh\s+(the\s+)?app\s+index)[.!]?$",
    re.IGNORECASE)

def _match_refresh_apps_fastpath(text: str) -> bool:
    return bool(_REFRESH_APPS_FASTPATH_RE.match(text.strip()))

def tool_refresh_app_index() -> str:
    global _app_index, _app_exe_hints, _app_index_settings_like
    idx, exe_hints, settings_like = _build_app_index()
    with _app_index_lock:
        _app_index = idx
    with _app_exe_hints_lock:
        _app_exe_hints = exe_hints
    with _app_index_settings_like_lock:
        _app_index_settings_like = settings_like
    print(f"[Kogane] app index refreshed: {len(idx)} entries", flush=True)
    return f"{_OK_PREFIX}App index refreshed — {len(idx)} apps found."

def _normalize_app_key(s: str) -> str:
    """NORMALIZED MATCHING: lowercase, then drop everything that isn't a
    letter or digit — spaces, punctuation, and the specific spacing
    around digits all vanish, so "EA SPORTS FC 26", "ea sports fc26",
    and "fc26" all reduce to keys that contain/are-contained-in one
    another ("easportsfc26" / "easportsfc26" / "fc26"). Deliberately
    aggressive: collisions this creates are caught by the ORDER of match
    steps in _resolve_app_index (exact -> contains -> contained-by ->
    token overlap), never by this normalization alone."""
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())

_APP_TOKEN_OVERLAP_MIN = 0.5

def _app_token_overlap_score(query: str, entry_key: str) -> float:
    """Last-resort match step: fraction of the SHORTER side's word
    tokens present in the other, split on the ORIGINAL (non-normalized)
    text so "ea"/"sports"/"fc"/"26" stay separate tokens even though the
    normalized key glues them together. Deterministic, no model
    involvement (rule 8) — a pure word-overlap ratio, not a guess."""
    tq = set(re.findall(r"[a-z0-9]+", query.lower()))
    tk = set(re.findall(r"[a-z0-9]+", entry_key.lower()))
    if not tq or not tk:
        return 0.0
    shorter, longer = (tq, tk) if len(tq) <= len(tk) else (tk, tq)
    return len(shorter & longer) / len(shorter)

def _prefer_non_settings(cands: list, settings_like: set) -> list:
    """OFFICE RESOLUTION QUALITY ticket, FIX A: settings/preferences/
    control-panel entries (see _is_settings_like_name/_target) never
    count toward — or manufacture — confidence among FUZZY candidates.
    This is what replaces the old 'unique startswith match wins' rule:
    a startswith hit is not actually a confident winner just because it
    starts with the query, and 'office language preferences' starting
    with 'office' is exactly that false signal. Fails safe (rule 12):
    if EVERY fuzzy candidate happens to be settings-like, nothing is
    dropped — the raw set is still returned, since asking about a
    settings item BY NAME is a real case, just never one this filter
    should manufacture a preference for over an actual application."""
    real = [k for k in cands if k not in settings_like]
    return real if real else cands

def _resolve_app_index(name: str):
    """Resolution step 2/3 of open_app, NORMALIZED (see
    _normalize_app_key) and tried in a fixed order — deterministic, no
    model involvement, so the SAME query always resolves the SAME way:
      1. exact normalized-key match (settings-like entries included —
         an exact name match is a deliberate request, never a
         manufactured tie, so it's never filtered)
      2. query key contained in an entry's key ("fc26" in "easportsfc26")
      3. an entry's key contained in the query key (a longer phrase
         naming a shorter installed app)
      4. token-overlap score (last resort; only a confident, UNIQUE
         top scorer wins — a tie or a weak best score is an honest miss)
    Steps 2-4 run _prefer_non_settings on their raw candidate set FIRST
    (FIX A/B) — a control-panel applet or preferences sub-item can
    still show up in an AMBIGUOUS candidate list (if it's genuinely all
    that's left) but can never be picked as the single confident winner
    over a real application, and can never be the sole reason a tie
    looks resolved.
    Returns:
      (target, display_label) on a single unambiguous hit
      ("AMBIGUOUS", [display labels]) on multiple hits
      (None, None) on no hit (or an empty/not-yet-built index, or an
      empty normalized query)."""
    idx = _app_index_snapshot()
    if not idx:
        return None, None
    query_key = _normalize_app_key(name)
    if not query_key:
        return None, None
    norm = {k: _normalize_app_key(k) for k in idx}
    settings_like = _app_index_settings_like_snapshot()

    exact = [k for k in idx if norm[k] == query_key]
    if len(exact) == 1:
        return idx[exact[0]], exact[0]
    if len(exact) > 1:
        return "AMBIGUOUS", sorted(exact)

    contains = [k for k in idx if query_key in norm[k]]
    if contains:
        contains = _prefer_non_settings(contains, settings_like)
    if len(contains) == 1:
        return idx[contains[0]], contains[0]
    if len(contains) > 1:
        return "AMBIGUOUS", sorted(contains)

    contained_by = [k for k in idx if norm[k] and norm[k] in query_key]
    if contained_by:
        contained_by = _prefer_non_settings(contained_by, settings_like)
    if len(contained_by) == 1:
        return idx[contained_by[0]], contained_by[0]
    if len(contained_by) > 1:
        # Most-specific (longest) entry key wins if it's a CLEAR winner;
        # a tie for longest is a genuine ambiguity, not a coin flip.
        contained_by.sort(key=lambda k: len(norm[k]), reverse=True)
        if len(norm[contained_by[0]]) > len(norm[contained_by[1]]):
            return idx[contained_by[0]], contained_by[0]
        return "AMBIGUOUS", sorted(contained_by)

    scored = sorted(
        ((k, _app_token_overlap_score(name, k)) for k in idx),
        key=lambda t: t[1], reverse=True)
    scored = [(k, s) for k, s in scored if s >= _APP_TOKEN_OVERLAP_MIN]
    if scored:
        real_scored = [(k, s) for k, s in scored if k not in settings_like]
        scored = real_scored if real_scored else scored
    if scored and (len(scored) == 1 or scored[0][1] > scored[1][1]):
        return idx[scored[0][0]], scored[0][0]
    if len(scored) > 1 and scored[0][1] == scored[1][1]:
        return "AMBIGUOUS", sorted(k for k, s in scored if s == scored[0][1])
    return None, None

# ── SEMANTIC SECOND PASS (UNIVERSAL UNCERTAINTY CONTRACT, item 3) ───────
# The genuine gap the ticket names: _resolve_app_index/_app_not_found_
# message above are pure string matching — "fifa" and "easportsfc26"
# share zero substring overlap, so difflib can never bridge the 2023
# EA/FIFA rebrand no matter the cutoff. A model call CAN, because it
# knows the rebrand; the risk is it inventing a plausible-sounding name
# that isn't actually installed. Mitigated exactly like _research_
# decompose's own cheap-JSON-call pattern: one FAST-tier call
# (CHAT_MODEL, the same tier _research_decompose already uses for this
# class of task), strict JSON, and every returned candidate is
# validated against the EXACT inventory list afterward — a name the
# model invents that isn't in the list is silently dropped, never
# offered to the player.
_SEMANTIC_RESOLVE_SYSTEM_PROMPT = (
    "You match a short, possibly outdated or informal query to the closest "
    "item(s) in a fixed inventory list (e.g. a rebrand like 'fifa' -> "
    "'EA SPORTS FC 26', a nickname, a typo). Return ONLY a JSON object: "
    '{"candidates": ["<name copied EXACTLY from the list>", ...]} — 0 to 3 '
    "candidates, best match first, each copied character-for-character from "
    "the provided list. If nothing plausibly matches, return an empty list. "
    "Never invent a name that is not in the list. No prose, no markdown fences."
)

def _semantic_resolve_from_inventory(query: str, names: list, cap: int = 400) -> list:
    """query -> up to 3 candidate names, drawn EXCLUSIVELY from `names`
    (already ordered — most-recently-used first for open_app — and
    capped here at `cap` before ever reaching the model). Returns []
    on any call/parse failure, or if nothing in the model's answer
    survives validation against the real inventory — an honest miss
    beats a fabricated suggestion."""
    query = (query or "").strip()
    if not query or not names:
        return []
    capped = names[:cap]
    candidates = []
    try:
        resp = _effective_chat_client().chat.completions.create(
            model=CHAT_MODEL,
            messages=[
                {"role": "system", "content": _SEMANTIC_RESOLVE_SYSTEM_PROMPT},
                {"role": "user", "content": f"Query: {query!r}\n\nInventory:\n"
                                             + "\n".join(capped)}],
            max_tokens=200, temperature=0, timeout=GROQ_TIMEOUT_S)
        raw = _DECOMPOSE_JSON_FENCE_RE.sub(
            "", (resp.choices[0].message.content or "").strip())
        data = json.loads(raw)
        candidates = [str(c) for c in (data.get("candidates") or [])]
    except Exception as exc:
        print(f"[Kogane] semantic resolve failed for {query!r}: {_fmt_err(exc)}", flush=True)
        return []
    valid = set(capped)
    validated = [c for c in candidates if c in valid]
    rejected = len(candidates) - len(validated)
    print(f"[Kogane] semantic resolve: {query!r} -> {validated!r}"
          + (f" ({rejected} out-of-inventory candidate(s) rejected)" if rejected else ""),
          flush=True)
    return validated

_APP_CLOSE_MATCH_CUTOFF = 0.6

def _app_not_found_message(name: str) -> str:
    """CLOSEST-MATCH SUGGESTIONS: difflib on NORMALIZED keys (so a typo
    like a missing space/letter still lines up) with a real cutoff
    (0.6) — a suggestion below that bar is worse than none, so a miss
    with nothing above cutoff says so plainly instead of naming a bad
    guess (the reported bug: "EA App Updater"/"Steam Support Center"
    suggested for "ea sports fc26")."""
    idx = _app_index_snapshot()
    norm_to_raw: dict[str, str] = {}
    for raw in idx:
        norm_to_raw.setdefault(_normalize_app_key(raw), raw)
    query_key = _normalize_app_key(name)
    closest = (difflib.get_close_matches(query_key, list(norm_to_raw.keys()), n=3,
                                          cutoff=_APP_CLOSE_MATCH_CUTOFF)
               if query_key else [])
    if closest:
        display = ", ".join(norm_to_raw[c].title() for c in closest)
        return (f"Couldn't find an app called '{name}' on this machine. "
                f"Closest installed: {display}.")
    return f"I couldn't find '{name}' among the {len(idx)} apps I know about."

_APP_INVENTORY_SOURCES_LABEL = "Start Menu, Desktop, Store, Epic, and Steam"

def _app_missing_reply(name: str, n_indexed: int) -> str:
    """FORTNITE INVENTORY ticket, FIX B: a miss is 'missing', never a
    confident 'isn't installed' — that claim was FALSE for Fortnite
    (genuinely installed, just via a source that wasn't enumerated
    yet). States what was actually searched, honestly scoped to what
    THIS function can know (a name-matching miss, not proof of
    absence); the web-version offer comes AFTER that statement, never
    replacing it."""
    return (f"Couldn't find '{name}' among the {n_indexed} apps I could search "
            f"({_APP_INVENTORY_SOURCES_LABEL}). Want me to open the web version instead?")

def _command_exists_on_path(name: str) -> bool:
    """COMMAND-EXISTENCE GATE (THREE BUGS ticket, item 3, revised): gates
    the open_app last-resort raw shell launch below. Token-shape
    heuristics ('single word, no spaces' for 'cmd'/'ipconfig' vs
    'Fortnite'/'EA SPORTS FC 26') can't actually tell a real PATH
    command from a not-installed single-word app/game name — both are
    one token. shutil.which() answers the real question directly and
    instantly (no subprocess, no process-list snapshot): does a
    resolvable command by this name actually exist on PATH right now.
    'ipconfig' / 'Ipconfig' (PATHEXT resolution is case-insensitive on
    Windows) -> a real path, so the raw launch is still worth trying.
    'Fortnite' -> None, so there's no chance of success and no attempt
    is made — matching the real evidence (startfile WinError 2, then
    shell exit 1 'not recognized') without ever paying for it."""
    name = (name or "").strip()
    return bool(name) and shutil.which(name) is not None

_APP_ALIASES = {
    "chrome": "chrome", "google chrome": "chrome",
    "notepad": "notepad", "calculator": "calc", "calc": "calc",
    "spotify": "spotify", "steam": "steam", "discord": "discord",
    "explorer": "explorer", "file explorer": "explorer",
    "vs code": "code", "vscode": "code", "code": "code",
    "word": "winword", "excel": "excel", "powerpoint": "powerpnt",
    "task manager": "taskmgr", "cmd": "cmd", "terminal": "wt",
    "powershell": "powershell", "paint": "mspaint", "edge": "msedge",
    # Windows shell URI protocols for built-in apps with no plain .exe on
    # PATH — os.startfile raises cleanly if the protocol isn't
    # registered, so these are just as confirmable as a real executable.
    "calendar": "outlookcal:", "settings": "ms-settings:",
    "mail": "outlookmail:", "email app": "outlookmail:",
}

_APP_NOT_FOUND_RE = re.compile(r"not recognized", re.IGNORECASE)
_URI_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.\-]*:", re.IGNORECASE)
_APP_LAUNCH_WAIT_S = 1.5   # cmd's "not recognized" failure is near-instant;
                           # anything still running past this genuinely
                           # launched (GUI apps return control to cmd almost
                           # immediately too — only a real console app like
                           # cmd/powershell legitimately keeps running).

def _confirm_launch_via_shell(target: str, name: str, exe_hint: str, before: dict,
                               install_dir: str | None = None,
                               exe_basename: str | None = None) -> str | None:
    """Fallback for a target os.startfile couldn't resolve directly.
    Actually confirms the shell found the command instead of firing a
    bare Popen and assuming success (the BUG A root cause: open_app
    used to return 'Launched X.' unconditionally even when the shell
    printed "'X' is not recognized..."). Returns None on any failure so
    the caller reports the honest failure text instead."""
    try:
        proc = subprocess.Popen(target, shell=True, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
    except Exception as exc:
        print(f"[Kogane] open_app: Popen failed for {target!r}: {_fmt_err(exc)}",
              flush=True)
        return None
    try:
        _, stderr = proc.communicate(timeout=_APP_LAUNCH_WAIT_S)
    except subprocess.TimeoutExpired:
        return (f"{_OK_PREFIX}Opened {name}."
                + _format_verify_tag("open_app", exe_hint, name, before,
                                      install_dir, exe_basename))
    if proc.returncode != 0 or (stderr and _APP_NOT_FOUND_RE.search(stderr)):
        print(f"[Kogane] open_app: {target!r} failed (code={proc.returncode}) "
              f"stderr={(stderr or '').strip()[:200]!r}", flush=True)
        return None
    return (f"{_OK_PREFIX}Opened {name}."
            + _format_verify_tag("open_app", exe_hint, name, before,
                                  install_dir, exe_basename))

def _arm_open_app_correction(original_query: str, resolved_name: str) -> None:
    """LEARN FROM THE ANSWER (item 5): after any NON-deterministic
    open_app resolution (ambiguous-budget-exhausted, cache hit, or a
    fresh semantic resolve), arm the SAME generalized _pending_clarify
    correction slot the grounding/play_music tools already use — "no,
    I meant X" re-runs open_app with X and corrects the learned-cache
    mapping, never a parallel mechanism."""
    global _pending_clarify
    _pending_clarify = {"kind": "correction", "tool": "open_app",
                         "entity": resolved_name, "original_query": original_query,
                         "created_at": datetime.now()}

def _launch_app_target(target: str, display_name: str) -> str | None:
    """Shared tail: os.startfile, then the shell-confirm fallback. None
    on total failure (caller decides the honest-miss wording); records
    the MRU touch on real success so the semantic resolver's inventory
    ordering (item 3) reflects actual usage.

    exe_hint alone (a substring-in-basename match) can never confirm a
    launcher-brokered target (Epic/Steam deep-link — the URI string
    itself never appears in any real process's exe path). When the
    index has real InstallLocation/exe data for this app (see
    _app_exe_hints / _scan_epic_manifests / _scan_steam_apps), it rides
    along on the VERIFY tag so LaunchVerifier can match on it instead."""
    exe_hint = target.rstrip(":")
    hint_data = _app_exe_hints_snapshot().get(display_name.lower(), {})
    install_dir = hint_data.get("install_dir")
    exe_basename = hint_data.get("exe_basename")
    before = _snapshot_state(exe_hint, install_dir, exe_basename)
    if hasattr(os, "startfile"):
        try:
            os.startfile(target)
            db_touch_app_mru(display_name)
            return (f"{_OK_PREFIX}Opened {display_name}."
                     + _format_verify_tag("open_app", exe_hint, display_name, before,
                                           install_dir, exe_basename))
        except OSError as exc:
            print(f"[Kogane] open_app: startfile failed for {target!r}: "
                  f"{_fmt_err(exc)}", flush=True)
    if _URI_SCHEME_RE.match(target):
        # A URI (incl. shell:AppsFolder\...) has no meaningful shell
        # fallback — startfile is the only way to invoke it, and it
        # already failed above.
        return None
    result = _confirm_launch_via_shell(target, display_name, exe_hint, before,
                                        install_dir, exe_basename)
    if result is not None:
        db_touch_app_mru(display_name)
    return result

def tool_open_app(name: str, original_query: str = "") -> "str | ToolAmbiguous":
    """Resolution order: 1) existing alias map (exact) 2) app index
    (exact, then substring, real-app-preferred over settings-like — a
    genuine tie with no confident single winner, per _resolve_app_index's
    own tie-breaking, returns ToolAmbiguous: a ClarifyChoice picker,
    never a silent guess) 3)
    SEMANTIC SECOND PASS on a total miss — bridges a query with no
    string overlap at all to its real target ("fifa" -> "EA SPORTS FC
    26", a rebrand string matching can never find), gated on the
    UNIVERSAL UNCERTAINTY CONTRACT text-clarify budget (a different,
    lower-confidence flavor of ambiguity — model-suggested candidates,
    not exact inventory ties), with a learned-cache check first so a
    repeat query never re-asks the model. original_query: set only when
    this call is RESUMING a picker/clarify answer — `name` is then the
    exact resolved label the player picked (or free text they typed
    instead), launched directly with no re-resolution, and the cache is
    updated against the query that originally failed."""
    if original_query:
        idx = _app_index_snapshot()
        if name in idx:
            db_save_resolved_alias("open_app", _normalize_app_key(original_query), name)
            result = _launch_app_target(idx[name], name)
            return result if result is not None else _app_not_found_message(name)
        # Not a literal index entry — "something else" free text, or a
        # typo in what they typed back. Never silently fail: run it
        # through a completely fresh resolution attempt on this new text.

    alias_target = _APP_ALIASES.get(name.strip().lower())
    if alias_target is not None:
        result = _launch_app_target(alias_target, name)
        if result is not None:
            return result
        # ALIAS FALL-THROUGH (PRE-CHECK finding, "open code"): the alias
        # used to dead-end here on ANY failure (startfile + shell both
        # missed) with a bare not-found reply built purely from difflib
        # string-shape — never trying the real app index or the semantic
        # resolver, so a stale/PATH-dependent alias (e.g. "code" when the
        # VS Code CLI isn't on this machine's PATH) could permanently
        # mask a real, indexed install. Same standard as a plain string-
        # match miss below: one more real resolution attempt before
        # giving up, never a silent dead end.
        print(f"[Kogane] open_app: alias {name!r} -> {alias_target!r} failed — "
              f"falling through to index/semantic resolution", flush=True)

    index_target, index_hits = _resolve_app_index(name)
    if index_target == "AMBIGUOUS":
        # CLARIFYCHOICE (structural, never a silent guess): a genuine tie
        # per _resolve_app_index's own tie-breaking ALWAYS returns
        # ToolAmbiguous — no budget, no fallback to "act on the top one".
        # A repeat of the SAME ambiguous name is still a cache check
        # first, same convention as the semantic-miss path below, so
        # asking once (a REAL pick, never a guess — see
        # _on_clarify_choice_selected) never asks again.
        idx = _app_index_snapshot()
        cache_key = _normalize_app_key(name)
        cached = db_get_resolved_alias("open_app", cache_key)
        if cached is not None and cached in idx:
            result = _launch_app_target(idx[cached], cached)
            if result is not None:
                print(f"[Kogane] open_app: ambiguous-name cache hit {name!r} -> "
                      f"{cached!r} (no picker)", flush=True)
                return result
            # Stale cache entry (target no longer launches) — fall through
            # to a fresh picker instead of a silent failure.
        candidates = [{"label": h.title(), "secondary": idx.get(h, ""), "value": h}
                      for h in sorted(index_hits)[:5]]
        return ToolAmbiguous(
            "open_app", "name", f"Multiple apps match '{name}':", candidates,
            {"original_query": name})

    if index_target is not None:
        result = _launch_app_target(index_target, name)
        return result if result is not None else _app_not_found_message(name)

    # Total miss via string matching — SEMANTIC SECOND PASS.
    cache_key = _normalize_app_key(name)
    idx = _app_index_snapshot()
    cached = db_get_resolved_alias("open_app", cache_key)
    if cached is not None and cached in idx:
        print(f"[Kogane] open_app: cache hit {name!r} -> {cached!r} "
              f"(no resolver call)", flush=True)
        result = _launch_app_target(idx[cached], cached)
        if result is not None:
            _arm_open_app_correction(name, cached)
            return f"{_OK_PREFIX}Assuming you meant {cached} — " + result[len(_OK_PREFIX):]

    mru = db_get_app_mru()
    ordered_names = sorted(idx.keys(), key=lambda k: mru.get(k, ""), reverse=True)
    semantic_candidates = _semantic_resolve_from_inventory(name, ordered_names)
    decision, payload = _uncertainty_gate(
        "open_app", "name", semantic_candidates,
        f"I don't see '{name}' installed — did you mean "
        f"{', '.join(semantic_candidates[:5])}?",
        {"original_query": name})
    if decision == "miss":
        # LAST RESORT, now GATED ON shutil.which() (see
        # _command_exists_on_path): a real PATH command the app-discovery
        # index never enumerated ('ipconfig', a stand-in for
        # test_open_app_confirms_success's 'somereallauncher'/'cmd') still
        # gets a real shell attempt — fully confirmed before ever claiming
        # success (see _launch_app_target/_confirm_launch_via_shell), never
        # a bare unconfirmed Popen. A name that isn't a real command at
        # all ('Fortnite') never reaches os.startfile/Popen in the first
        # place — which() answers that in one instant, in-process call.
        if _command_exists_on_path(name):
            raw_result = _launch_app_target(name.strip(), name)
            if raw_result is not None:
                return raw_result
        # EMPTY SEMANTIC RESOLVE ENDS THE ATTEMPT (THREE BUGS ticket,
        # item 3): a multi-word/proper-noun name BOTH string matching
        # and the semantic resolver already missed (e.g. 'Fortnite') is
        # a genuine "not installed" — no shell attempt worth making, so
        # stop here with an honest reply instead of paying for a launch
        # that can't succeed (the false 'Fortnite has been launched'
        # claim traced back to exactly this now-removed attempt).
        return _app_missing_reply(name, len(idx))
    if decision == "ask":
        return payload
    chosen = payload
    db_save_resolved_alias("open_app", cache_key, chosen)
    result = _launch_app_target(idx[chosen], chosen)
    if result is None:
        return _app_not_found_message(name)
    _arm_open_app_correction(name, chosen)
    return f"{_OK_PREFIX}Assuming you meant {chosen} — " + result[len(_OK_PREFIX):]

def tool_search_web(query: str) -> str:
    try:
        webbrowser.open(f"https://www.google.com/search?q={quote_plus(query)}")
        return f"Opened a web search for: {query}"
    except Exception as exc:
        return f"Could not open the browser: {_fmt_err(exc)}"

_GCAL_EVENT_URL_RE = re.compile(r"calendar\.google\.com/calendar/render", re.IGNORECASE)

# ── data-level guard: no hallucinated Amazon product links ──────────────
# The reported bug: the model listed products from web_answers snippets
# with an invented deep link (/dp/B0C6F3N9L4 -> Amazon 404). A URL the
# player actually pasted is never touched; only a /dp/ or /gp/product/
# ASIN the model composed itself (absent from what the player typed)
# gets rerouted to Amazon's own search results page instead.
_AMAZON_PRODUCT_PATH_RE = re.compile(
    r"amazon\.[a-z.]+/(?:[^/?#]+/)?(?:dp|gp/product)/([A-Za-z0-9]{10})",
    re.IGNORECASE)

def _amazon_url_to_query(url: str) -> str:
    m = re.search(r"amazon\.[a-z.]+/([^/?#]+)/(?:dp|gp/product)/", url, re.IGNORECASE)
    if not m:
        return ""
    slug = _uparse.unquote(m.group(1))
    slug = re.sub(r"[-_]+", " ", slug).strip()
    if slug and not re.fullmatch(r"[a-z0-9]{10}", slug, re.IGNORECASE):
        return slug
    return ""

def _last_player_text() -> str:
    for msg in reversed(conversation_history):
        if msg.get("role") == "user":
            return msg.get("content", "") or ""
    return ""

def _model_hallucinated_amazon_asin(url: str) -> str | None:
    m = _AMAZON_PRODUCT_PATH_RE.search(url)
    if m is None:
        return None
    asin = m.group(1)
    player_text = _last_player_text()
    if asin.lower() in player_text.lower() or url.lower() in player_text.lower():
        return None  # the player pasted this themselves — never blocked
    return asin

def _youtube_topic_from_player_text(player_text: str) -> str | None:
    """Recovers a topic the player named alongside "youtube" from their
    OWN structural clause (see _split_compound_clauses) — never the
    model's URL. Handles 'youtube about/on/for/of <topic>' and the
    reversed 'about/on/for/of <topic> ... youtube' shape; returns None
    (never a guess) when neither is found, in which case tool_open_url
    leaves the model's own URL untouched."""
    for clause in _split_compound_clauses(player_text or ""):
        if not re.search(r"\byoutube\b", clause, re.IGNORECASE):
            continue
        m = re.search(r"\byoutube\b.{0,20}?\b(?:about|on|for|of)\s+(.+)$",
                       clause, re.IGNORECASE)
        if m:
            return m.group(1).strip().rstrip(".!?")
        m = re.search(r"\b(?:about|on|for|of)\s+(.+?)\s+.{0,20}?\byoutube\b",
                       clause, re.IGNORECASE)
        if m:
            return m.group(1).strip().rstrip(".!?")
    return None

def tool_open_url(url: str) -> str:
    url = url.strip()
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url
    blocked_asin = _model_hallucinated_amazon_asin(url)
    if blocked_asin is not None:
        print(f"[Kogane] open_url: blocked model-composed Amazon product URL "
              f"(ASIN {blocked_asin} not in player's own text) — rerouting "
              f"to search", flush=True)
        player_text = _last_player_text()
        site_match = _match_site_search_fastpath(player_text)
        fallback_query = (_amazon_url_to_query(url)
                           or (site_match[1] if site_match and site_match[1]
                               else player_text.strip())
                           or "search")
        search_url = SEARCH_URLS["amazon"].format(q=quote_plus(fallback_query))
        before = _snapshot_state()
        try:
            webbrowser.open(search_url)
            # exe_hint carries the URL itself (not a process hint) so a
            # failed verify can relaunch the SAME url on cold-start retry
            # — see LaunchVerifier._retry_launch.
            tag = _format_verify_tag("open_url", search_url, None, before)
            return (f"{_OK_PREFIX}That product link looked made up, so I opened "
                    f"Amazon search results for '{fallback_query}' instead." + tag)
        except Exception as exc:
            return f"Could not open the browser: {_fmt_err(exc)}"
    # SEARCH-QUERY PRESERVATION (CLAUDE.md rule 13, CODE BUILDS THE URL):
    # the reported bug — "bring up a discussion on youtube about
    # feminism, play the video" — opened bare youtube.com with the topic
    # dropped entirely, because this tool used to trust whatever URL the
    # model composed with zero verification. A system-prompt instruction
    # telling the model to build /results?search_query=... itself is not
    # an implementation (rule 8) — this rewrites a bare YouTube homepage
    # deterministically whenever the player's own words named a topic
    # alongside YouTube, the same pattern the ASIN guard above already
    # uses for Amazon.
    parsed_url = _uparse.urlparse(url)
    if (parsed_url.netloc.lower() in ("youtube.com", "www.youtube.com")
            and not parsed_url.path.strip("/") and not parsed_url.query):
        topic = _youtube_topic_from_player_text(_last_player_text())
        if topic:
            print(f"[Kogane] open_url: bare YouTube homepage with a topic in the "
                  f"player's own text ('{topic}') — rerouting to search results",
                  flush=True)
            url = SEARCH_URLS["youtube"].format(q=quote_plus(topic))
    before = _snapshot_state()
    try:
        webbrowser.open(url)
        domain = _uparse.urlparse(url).netloc or url
        tag = _format_verify_tag("open_url", url, None, before)
        if _GCAL_EVENT_URL_RE.search(url):
            # Data-level backstop for the model bypassing
            # create_calendar_event with its own hand-built Google
            # Calendar link (see that tool's description): whatever the
            # model claims about it, the tool's own result is never
            # allowed to say the event was saved — only this tool's own
            # honest builder (_build_google_calendar_url) can do that.
            return (f"{_OK_PREFIX}OPENED A PREFILLED EVENT IN GOOGLE CALENDAR — "
                     f"NOT SAVED YET. The player must click Save." + tag)
        return f"{_OK_PREFIX}Opened {domain} in your browser." + tag
    except Exception as exc:
        return f"Could not open the browser: {_fmt_err(exc)}"

_YOUTUBE_WATCH_ID_RE = re.compile(r"(?:[?&]v=|youtu\.be/|/shorts/)([A-Za-z0-9_-]{11})")

def _extract_youtube_video_id(url: str) -> str | None:
    m = _YOUTUBE_WATCH_ID_RE.search(url or "")
    return m.group(1) if m else None

def _tavily_youtube_watch_results(query: str) -> list:
    """YOUTUBE PLAY-VIDEO ticket, FIX A: Tavily search scoped to
    youtube.com only (include_domains) — mirrors _tavily_search_urls's
    shape but deliberately never widened to the open web, since a stray
    non-YouTube hit here would open the wrong site entirely."""
    client = _get_tavily_client()
    if client is None:
        return []
    try:
        resp = client.search(query, max_results=5, include_domains=["youtube.com"])
    except Exception as exc:
        print(f"[Kogane] tavily youtube search failed for {query!r}: {_fmt_err(exc)}",
              flush=True)
        return []
    results = (resp.get("results") or []) if isinstance(resp, dict) else []
    return [{"url": r.get("url") or "", "title": r.get("title") or ""}
            for r in results if r.get("url")]

def tool_play_video(query: str) -> str:
    """YOUTUBE PLAY-VIDEO ticket, FIX A: separate from play_music
    (Spotify audio only) — resolves a specific YouTube video via a
    Tavily search scoped to youtube.com, takes the first genuine
    /watch?v=<id> (or youtu.be/shorts) result, and opens it directly
    (autoplay on load IS the playback action, unlike open_url to a
    search page). NEVER SILENTLY SUBSTITUTE (rule 14, VERIFY THE RESULT
    AGAINST THE REQUEST): a search that resolves no specific video falls
    back to opening YouTube's own search results page and says exactly
    that happened, rather than guessing or claiming a video is playing
    when it isn't. Reports the ACTUAL video title found, never a generic
    "playing a video"."""
    query = query.strip()
    if not query:
        return "What video should I play?"
    _tlog(f"play_video entry (query={query!r})")
    results = _tavily_youtube_watch_results(query)
    video = next(
        ((r["url"], r["title"], vid) for r in results
         if (vid := _extract_youtube_video_id(r["url"]))),
        None)
    before = _snapshot_state()
    if video is None:
        search_url = SEARCH_URLS["youtube"].format(q=quote_plus(query))
        try:
            webbrowser.open(search_url)
            tag = _format_verify_tag("open_url", search_url, None, before)
            return (f"{_OK_PREFIX}Couldn't resolve a specific video for '{query}' — "
                    f"opened YouTube search results instead." + tag)
        except Exception as exc:
            return f"Could not open the browser: {_fmt_err(exc)}"
    _url, title, video_id = video
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        webbrowser.open(watch_url)
        tag = _format_verify_tag("open_url", watch_url, None, before)
        display_title = title.strip() or query
        return f"{_OK_PREFIX}Playing '{display_title}' on YouTube." + tag
    except Exception as exc:
        return f"Could not open the browser: {_fmt_err(exc)}"

GOOGLE_LENS_URL = "https://lens.google.com/"

def tool_identify_capture(clip_ok: bool) -> str:
    """REVERSE IMAGE SEARCH FOR "WHO IS THIS": the honest alternative to
    a vision guess — Gemini (and vision models generally) declines to
    identify real people and describes them instead, and a model
    guessing an identity from appearance is the highest-fabrication-
    risk output there is. Routes to actual image matching (Google
    Lens) instead of ever asking the vision model to name someone.

    ASSISTED tier (rule 7): the clipboard copy (done by the caller, on
    the GUI thread — see _dispatch_identify_capture_fastpath) and the
    browser launch (done here, launch-verified like tool_open_url) are
    both CONFIRMED actions before this returns _OK_PREFIX — but finding
    the actual person still needs the player's own Ctrl+V and a look,
    never claimed as done here."""
    if not clip_ok:
        return "Couldn't copy the capture to the clipboard — try snipping again."
    before = _snapshot_state()
    try:
        webbrowser.open(GOOGLE_LENS_URL)
        tag = _format_verify_tag("open_url", GOOGLE_LENS_URL, None, before)
        return (f"{_OK_PREFIX}Copied the capture and opened Google Lens. Press "
                f"Ctrl+V there to find the source." + tag)
    except Exception as exc:
        return f"Copied the capture, but couldn't open the browser: {_fmt_err(exc)}"

def _tool_play_music_fallback(query: str) -> str:
    # No usable Spotify user token (PKCE not configured, consent failed, or
    # this is the honesty-rule fallback after a playback-chain failure) —
    # best-effort: open the best-guess track (client-credentials search, if
    # SPOTIFY_CLIENT_SECRET is set) or a plain Spotify search page. Nothing
    # here ever claims playback started.
    try:
        track = _spotify_find_track(query)
    except Exception as exc:
        print(f"[Kogane] spotify lookup failed: {_fmt_err(exc)}", flush=True)
        track = None
    if track is not None:
        try:
            if hasattr(os, "startfile"):
                os.startfile(f"spotify:track:{track['id']}")
                return (f"Opened '{track['name']}' by {track['artist']} in "
                        f"Spotify — the exact track is on screen. NOTHING IS "
                        f"PLAYING YET; one click starts it.")
        except Exception:
            pass
    uri = f"spotify:search:{quote(query)}"
    try:
        if hasattr(os, "startfile"):
            os.startfile(uri)
            return (f"Opened Spotify with search results for '{query}'. "
                    f"NOTHING IS PLAYING YET — the player must click a result "
                    f"to start it. Report this accurately.")
    except Exception:
        pass
    try:
        webbrowser.open(f"https://open.spotify.com/search/{quote(query)}")
        return (f"Opened Spotify web search for '{query}'. NOTHING IS "
                f"PLAYING YET — the player must click a result to start it.")
    except Exception as exc:
        return f"Could not open Spotify: {_fmt_err(exc)}"

# SPOTIFY NO-DEVICE RECOVERY: the honest DISPLAY-channel copy for "no
# playback device ever registered, even after launching Spotify and
# waiting out the full poll window" — never a raw HTTP status code on
# screen (terminal logging already has that, see _spotify_player_call),
# never a claim that anything is playing.
_SPOTIFY_NO_DEVICE_MSG = ("Opened Spotify, but it hasn't registered as a playback "
                           "device yet. Hit play once in the app, then ask me again.")

def _spotify_no_device_reply(kind: str | None, item_id: str | None) -> str:
    """Still opens the specific item (deep link) if one was already
    identified, so one click starts the RIGHT thing once the device
    catches up — but the text shown never claims more than that."""
    if kind is not None and item_id is not None:
        _open_spotify_item_notice(kind, item_id)
    return _SPOTIFY_NO_DEVICE_MSG

def _open_spotify_item_notice(kind: str, item_id: str) -> str:
    """Opens the already-identified track/album/artist/playlist (deep
    link, else web) as the honesty-rule fallback after a playback attempt
    fails partway through — never claims it is playing."""
    try:
        if hasattr(os, "startfile"):
            os.startfile(f"spotify:{kind}:{item_id}")
            return "NOTHING IS PLAYING YET; one click starts it."
    except Exception:
        pass
    try:
        webbrowser.open(f"https://open.spotify.com/{kind}/{item_id}")
        return "NOTHING IS PLAYING YET; one click starts it."
    except Exception:
        return ""

def _spotify_search_item(query: str, kind: str, token: str):
    """kind: track|album|artist|playlist. Returns a dict describing the
    best match, or None. Albums are ranked newest-first by release date
    (search relevance order is NOT release order) so 'her latest album'
    means what it says."""
    status, data = _spotify_api("GET", "/search", token,
                                 params={"q": query, "type": kind,
                                         "limit": 5 if kind == "artist" else
                                                  (10 if kind == "album" else 1)})
    if status != 200:
        return None
    items = [i for i in (data.get(f"{kind}s") or {}).get("items", []) if i]
    if not items:
        return None
    if kind == "album":
        def _release_key(album):
            rd = album.get("release_date", "")
            prec = album.get("release_date_precision", "year")
            try:
                fmt = {"day": "%Y-%m-%d", "month": "%Y-%m"}.get(prec, "%Y")
                return datetime.strptime(rd, fmt)
            except Exception:
                return datetime.min
        items.sort(key=_release_key, reverse=True)
        a = items[0]
        return {"id": a["id"], "name": a["name"],
                "artist": ", ".join(x["name"] for x in a.get("artists", [])),
                "year": (a.get("release_date") or "????")[:4]}
    if kind == "artist":
        # G4 ARTIST VALIDATION AUDIT: log every raw candidate + its
        # popularity (never just trust position 0 silently), then
        # VALIDATE across all of them — the reported "elucid" miss
        # happened with the correct artist ALREADY at position 0; it was
        # _artist_fuzzy_match's old space-preserving normalization that
        # rejected it (see _normalize_artist_key), not a ranking problem.
        # Checking every candidate (not just [0]) is still the right
        # general fix — same "skip non-matching candidates" pattern the
        # track path already uses below.
        print(f"[Kogane] spotify artist search {query!r}: candidates="
              f"{[(i.get('name'), i.get('popularity')) for i in items]}", flush=True)
        match = next((i for i in items
                      if _artist_fuzzy_match(query, [i.get("name", "")], cutoff=0.75)), None)
        a = match or items[0]
        return {"id": a["id"], "name": a["name"]}
    if kind == "playlist":
        p = items[0]
        return {"id": p["id"], "name": p["name"]}
    t = items[0]
    print(f"[Kogane] spotify search {query!r} top result: "
          f"name={t.get('name')!r} artists={[a['name'] for a in t.get('artists', [])]} "
          f"popularity={t.get('popularity')}", flush=True)
    return {"id": t["id"], "name": t["name"],
            "artist": ", ".join(a["name"] for a in t["artists"]),
            "album_id": (t.get("album") or {}).get("id")}

def _spotify_recently_played_top_artist(token: str):
    """Most frequent artist across the last 20 recently-played tracks —
    used for vague requests ('play something') instead of guessing."""
    status, data = _spotify_api("GET", "/me/player/recently-played", token,
                                 params={"limit": 20})
    if status != 200:
        return None
    counts, names = {}, {}
    for item in data.get("items", []):
        artists = (item.get("track") or {}).get("artists") or []
        if not artists:
            continue
        a = artists[0]
        counts[a["id"]] = counts.get(a["id"], 0) + 1
        names[a["id"]] = a["name"]
    if not counts:
        return None
    top_id = max(counts, key=counts.get)
    return {"id": top_id, "name": names[top_id]}

# ── ARTIST VALIDATION — never play an unrelated top result ─────────────
# The reported bug: "Play Asake on Spotify" played 'HIM' by Shallipopi —
# a short query with no track phrasing is almost always an ARTIST name,
# but a plain kind='track' search trusts Spotify's own text-relevance
# ranking for a single best guess, which can surface a completely
# unrelated (if algorithmically "close") track. "on spotify"/"on
# Spotify" is also stripped here — left in, it was riding along into the
# search text itself, further degrading relevance.
_PLAY_QUERY_TRAILING_FILLER_RE = re.compile(r"\s+on\s+spotify$", re.IGNORECASE)

def _strip_play_query_filler(query: str) -> str:
    stripped = _PLAY_QUERY_TRAILING_FILLER_RE.sub("", query).strip()
    return stripped or query

_TRACK_PHRASING_RE = re.compile(
    r"\b(?:by|feat\.?|featuring|ft\.?|remix|cover|version|live|acoustic)\b",
    re.IGNORECASE)

def _is_letter_spaced_name(query: str) -> bool:
    """G4: 'E L U C I D' / 'e.l.u.c.i.d' — a name stylized letter-by-
    letter. Splitting on whitespace alone would count 6 separate "words"
    and miss the artist-name shape entirely (the reported bug: this
    fell through _looks_like_artist_query's 1-3-word gate, skipped
    artist validation completely, and landed on an unrelated track via
    a raw text search). Detected as >=3 tokens (splitting on whitespace
    OR periods), every one exactly one alphanumeric character."""
    tokens = [t for t in re.split(r"[\s.]+", query.strip()) if t]
    return len(tokens) >= 3 and all(len(t) == 1 and t.isalnum() for t in tokens)

def _looks_like_artist_query(query: str) -> bool:
    """1-3 words, no track-title phrasing ('by X', 'remix', 'live', ...)
    — the shape of a bare artist name, not a specific song title. A
    letter-spaced name ('E L U C I D') is ALSO artist-shaped regardless
    of its raw word count — see _is_letter_spaced_name."""
    q = query.strip()
    if _TRACK_PHRASING_RE.search(q):
        return False
    if _is_letter_spaced_name(q):
        return True
    words = q.split()
    return bool(1 <= len(words) <= 3)

# ── MUSIC INTENT PARSING (fast-path bypasses kind forcing) ──────────────
# The reported bug: "play davidos latest album" fast-pathed straight to
# tool_play_music(query='davidos latest album', kind='track') — the fast
# path (_match_play_music_fastpath) never looked at the phrase's own cue
# words at all, just forwarded the raw text with kind hardcoded. It then
# matched artist 'Davido' and played a single track, never an album.
# ONE PARSER, BOTH PATHS: this is the single source of truth for
# {kind, query, artist_hint} from raw text — called from
# _dispatch_play_music_fastpath AND _run_tool's play_music branch, so
# neither path can set kind independently again.
_MUSIC_INTENT_PLAY_ANCHOR_RE = re.compile(r"\bplay(?:ing)?\s+(.+)$", re.IGNORECASE)
_MUSIC_INTENT_SPLIT_RE = re.compile(r"\s*,?\s+\b(?:and|then)\b\s+", re.IGNORECASE)

# Apostrophe optional throughout ("davidos"/"davido's") — a trailing bare
# "s" right before one of these cue phrases is overwhelmingly a dropped
# possessive marker in this app's phrasing conventions; even on the rare
# case it strips a real trailing letter off a name that already ends in
# "s" (e.g. "tems" -> "tem"), the downstream Spotify artist search +
# _artist_fuzzy_match's substring check ("tem" in "tems") still resolves
# it correctly, so stripping is safe either way.
_ALBUM_POSSESSIVE_RE = re.compile(
    r"^(?P<artist>.+?)'?s\s+(?:(?:latest|new(?:est)?)\s+)?album\b", re.IGNORECASE)
_ALBUM_BY_RE = re.compile(
    r"^(?:the\s+)?(?:(?:latest|new(?:est)?)\s+)?album\s+(?:by|from)\s+(?P<artist>.+)$",
    re.IGNORECASE)
_ALBUM_NAMED_RE = re.compile(r"^the\s+album\s+(?P<name>.+)$", re.IGNORECASE)

_TOP_TRACK_POSSESSIVE_RE = re.compile(
    r"^(?P<artist>.+?)'?s\s+(?:most\s+popular|biggest|best|top)\s+(?:song|track)\b",
    re.IGNORECASE)
_TOP_TRACK_BY_RE = re.compile(
    r"^(?:most\s+popular|biggest|best|top)\s+(?:song|track)\s+(?:by|from)\s+(?P<artist>.+)$",
    re.IGNORECASE)

_PLAYLIST_TRAILING_RE = re.compile(r"^(?:the\s+)?(?P<name>.+?)\s+playlist$", re.IGNORECASE)
_PLAYLIST_LEADING_RE = re.compile(
    r"^playlist\s+(?:called\s+|named\s+)?(?P<name>.+)$", re.IGNORECASE)

def _music_intent_isolate(text: str) -> str:
    """Best-effort isolation of the music-relevant clause: the fast path
    already passes just the tail after 'play ', but the model path hands
    over the WHOLE turn's raw text (which may carry a second intent in a
    compound turn) — re-anchor on the LAST 'play '/'playing ' occurrence
    and trim a trailing second clause joined by 'and'/'then'."""
    isolated = text or ""
    last = None
    for last in _MUSIC_INTENT_PLAY_ANCHOR_RE.finditer(isolated):
        pass
    if last is not None:
        isolated = last.group(1)
    isolated = _MUSIC_INTENT_SPLIT_RE.split(isolated, maxsplit=1)[0]
    return isolated.strip().rstrip(".!?")

def parse_music_intent(text: str) -> dict:
    """Pure function, no I/O: raw player text -> {kind, query,
    artist_hint}. kind in {album, top_track, playlist, track} — 'track'
    covers both a literal song title AND a bare artist name (the SAME
    default this app has always used; _spotify_resolve_track already
    detects and special-cases the bare-artist shape internally, so this
    parser deliberately doesn't split that into its own top-level kind —
    doing so would change what actually plays for 'play <artist>', which
    must stay unchanged). query has the intent cue words stripped —
    Spotify only ever sees the artist/title itself, e.g. "davidos latest
    album" -> kind=album, query="davido"."""
    clause = _music_intent_isolate(text)

    m = _ALBUM_POSSESSIVE_RE.match(clause) or _ALBUM_BY_RE.match(clause)
    if m:
        artist = m.group("artist").strip()
        return {"kind": "album", "query": artist, "artist_hint": artist}
    m = _ALBUM_NAMED_RE.match(clause)
    if m:
        name = m.group("name").strip()
        return {"kind": "album", "query": name, "artist_hint": None}

    m = _TOP_TRACK_POSSESSIVE_RE.match(clause) or _TOP_TRACK_BY_RE.match(clause)
    if m:
        artist = m.group("artist").strip()
        return {"kind": "top_track", "query": artist, "artist_hint": artist}

    m = _PLAYLIST_TRAILING_RE.match(clause) or _PLAYLIST_LEADING_RE.match(clause)
    if m:
        name = m.group("name").strip()
        return {"kind": "playlist", "query": name, "artist_hint": None}

    # RELATIVE MUSIC REFERENCES ticket, items 1+2: "another"/"one more"/
    # "next one"/"another song"/"more of (this|them|him|her)"/"something
    # else" — reuses _parse_vague_music_reference (already does the cue
    # detection + trailing filler-strip "song(s)/track(s)/one(s)") so the
    # regexes never diverge across two copies, then resolves the ARTIST:
    # an explicitly-named one in the phrase ("another kendrick song")
    # wins, otherwise the currently-playing artist from the MUSIC runtime
    # line — read here (no network I/O, just the in-memory global) so
    # BOTH the fast path and the model path get the SAME resolved query,
    # never each guessing independently. Genuinely unresolvable (no
    # explicit artist AND nothing playing) falls through to the plain
    # default below — tool_play_music's own copy of this same resolution
    # still gets a chance to run for callers reaching it directly, and
    # produces the honest "nothing's playing" failure (item 4), never a
    # silent substitution.
    is_relative, relative_subject = _parse_vague_music_reference(clause)
    if is_relative:
        if relative_subject is not None:
            artist = _strip_play_query_filler(relative_subject)
            print(f"[Kogane] music: relative reference resolved to "
                  f"artist={artist!r} (named in request)", flush=True)
            return {"kind": "top_track", "query": artist, "artist_hint": artist}
        current_artist = _current_playing_artist()
        if current_artist is not None:
            print(f"[Kogane] music: 'another' resolved to artist={current_artist!r} "
                  f"(from MUSIC context), excluding current track", flush=True)
            return {"kind": "top_track", "query": current_artist,
                    "artist_hint": current_artist}

    cleaned = _strip_play_query_filler(clause)
    artist_hint = cleaned if _looks_like_artist_query(cleaned) else None
    return {"kind": "track", "query": cleaned, "artist_hint": artist_hint}

def _normalize_artist_key(text: str) -> str:
    """G4 NORMALIZED ARTIST MATCHING: casefold + strip ALL whitespace
    AND punctuation — 'elucid', 'E L U C I D', and 'e.l.u.c.i.d' all
    normalize to the identical key 'elucid'. The OLD normalization kept
    spaces, so 'elucid' vs 'E L U C I D' scored only a 0.71 similarity
    ratio (below even a loosened cutoff) and got REJECTED even though
    Spotify's own search had already returned the correct artist — that
    whitespace-only difference, not the cutoff value, was what rejected
    the correct hit."""
    return re.sub(r"[^a-z0-9]", "", (text or "").casefold())

def _artist_fuzzy_match(query: str, artist_names: list, cutoff: float = 0.82) -> bool:
    """True if `query` plausibly names one of these artists — exact
    (case-insensitive, whitespace/punctuation-normalized) match, a full
    name contained in the query or vice versa (catches 'kendrick' vs
    'Kendrick Lamar', and 'elucid' vs 'E L U C I D'), or a strong
    similarity ratio (typos/minor spelling variants). Never a loose
    token-overlap check — that's exactly what let 'HIM' by Shallipopi
    (zero relation to 'Asake') through as a false positive before.

    cutoff defaults to 0.82 (the original, stricter bar); callers doing
    TYPO-TOLERANT matching specifically (e.g. a vague-reference-resolved
    artist name that may carry a misspelling, like 'earl seatshirt' for
    'Earl Sweatshirt' — ratio 0.97, well clear of either bar) pass 0.75
    instead. Either way this is a real similarity check, never a bare
    'Spotify ranked it first' trust — that gap (kind='artist' searches
    with NO validation at all) is what let an unrelated result through
    silently before."""
    q = _normalize_artist_key(query)
    if not q:
        return False
    for name in artist_names:
        n = _normalize_artist_key(name)
        if not n:
            continue
        if q == n or q in n or n in q:
            return True
        if difflib.SequenceMatcher(None, q, n).ratio() >= cutoff:
            return True
    return False

def _spotify_artist_top_tracks(artist_id: str, token: str, limit: int = 1,
                                artist_name: str | None = None) -> list:
    """RELATIVE MUSIC REFERENCES ticket: live-confirmed the dedicated
    /artists/{id}/top-tracks endpoint returns 403 under this app's
    current Spotify API access tier — "play another" (Kendrick playing)
    silently failed because _resolve_vague_music_item had no fallback
    when this came back empty. _spotify_resolve_track's own bare-artist
    branch already survives this by falling through to a raw track
    search when top-tracks comes up empty; this is that SAME fallback,
    moved down into the shared function so every caller gets it (vague-
    reference resolution, kind='top_track', queue support) instead of
    each needing its own copy. Only used when artist_name is given —
    without it there's no text to search on, so callers that only have
    an id (none currently) just get the plain (possibly empty) result."""
    status, data = _spotify_api("GET", f"/artists/{artist_id}/top-tracks", token,
                                 params={"market": "US"})
    if status == 200:
        out = []
        for t in (data.get("tracks") or [])[:max(1, limit)]:
            out.append({"id": t["id"], "name": t["name"],
                        "artist": ", ".join(a["name"] for a in t.get("artists", [])),
                        "album_id": (t.get("album") or {}).get("id")})
        if out:
            return out
    if not artist_name:
        return []
    print(f"[Kogane] artist top-tracks endpoint unavailable (status={status}) for "
          f"{artist_name!r} — falling back to a scoped track search", flush=True)
    fstatus, fdata = _spotify_api("GET", "/search", token,
                                   params={"q": f'artist:"{artist_name}"',
                                           "type": "track", "limit": max(1, limit)})
    if fstatus != 200:
        return []
    out = []
    for t in (fdata.get("tracks") or {}).get("items", []):
        names = [a["name"] for a in t.get("artists", [])]
        if _artist_fuzzy_match(artist_name, names):
            out.append({"id": t["id"], "name": t["name"], "artist": ", ".join(names),
                        "album_id": (t.get("album") or {}).get("id")})
    return out

def _spotify_artist_albums(artist_id: str, token: str, limit: int = 5) -> list:
    """Real albums/singles with real release years, deduped by name (the
    same title often repeats across market/deluxe re-releases), newest
    first — this is the GROUNDING source of truth for an artist's
    discography, never the model's own memory."""
    status, data = _spotify_api("GET", f"/artists/{artist_id}/albums", token,
                                 params={"include_groups": "album,single",
                                         "market": "US", "limit": 50})
    if status != 200:
        return []
    seen = set()
    out = []
    for a in data.get("items") or []:
        name = (a.get("name") or "").strip()
        key = name.lower()
        if not name or key in seen:
            continue
        seen.add(key)
        out.append({"name": name, "year": (a.get("release_date") or "????")[:4],
                    "type": a.get("album_type", "album")})
    out.sort(key=lambda x: x["year"], reverse=True)
    return out[:limit]

def _spotify_artist_info(name: str) -> dict | None:
    """GROUNDING (music entities): client-credentials Spotify lookup —
    top tracks + albums with real years — used to ground factual
    questions about an artist instead of trusting the model's own
    memory (the reported bug: invented singles "Soweto"/"Tire"
    attributed to Asake). None if Spotify isn't configured or the name
    doesn't resolve to a real artist at all."""
    token = _spotify_token()
    if token is None:
        return None
    try:
        artist = _spotify_search_item(name, "artist", token)
    except Exception as exc:
        print(f"[Kogane] grounding: spotify artist lookup failed: {_fmt_err(exc)}", flush=True)
        return None
    if artist is None:
        return None
    top_tracks = _spotify_artist_top_tracks(artist["id"], token, limit=5,
                                             artist_name=artist["name"])
    albums = _spotify_artist_albums(artist["id"], token, limit=5)
    return {"name": artist["name"],
            "top_tracks": [t["name"] for t in top_tracks],
            "albums": albums}

def _spotify_resolve_track(query: str, token: str):
    """Single source of truth for turning a free-text play/queue request
    into a specific Spotify track — used by both the play path and the
    queue path (QUEUE SUPPORT) so they can never diverge. For a query
    that looks like a bare artist name: search type=artist FIRST; a
    close name match plays that artist's top track. Only falls back to a
    raw track search — skipping any candidate whose own artist doesn't
    fuzzy-match the query — if the artist search itself doesn't
    confidently match. Returns the item dict, or None if nothing
    validated; callers must NEVER substitute an unvalidated top result
    on None (that's the exact reported bug)."""
    cleaned = _strip_play_query_filler(query)
    if not _looks_like_artist_query(cleaned):
        return _spotify_search_item(cleaned, "track", token)

    artist = _spotify_search_item(cleaned, "artist", token)
    if artist is not None and _artist_fuzzy_match(cleaned, [artist["name"]]):
        top = _spotify_artist_top_tracks(artist["id"], token, limit=1,
                                          artist_name=artist["name"])
        if top:
            print(f"[Kogane] music: query={query!r} matched artist "
                  f"'{artist['name']}' (skipped 0 non-matching)", flush=True)
            return top[0]

    status, data = _spotify_api("GET", "/search", token,
                                 params={"q": cleaned, "type": "track", "limit": 10})
    candidates = ([i for i in (data.get("tracks") or {}).get("items", []) if i]
                  if status == 200 else [])
    skipped = 0
    for t in candidates:
        names = [a["name"] for a in t.get("artists", [])]
        if _artist_fuzzy_match(cleaned, names):
            print(f"[Kogane] music: query={query!r} matched artist "
                  f"'{names[0] if names else '?'}' (skipped {skipped} non-matching)",
                  flush=True)
            return {"id": t["id"], "name": t["name"], "artist": ", ".join(names),
                    "album_id": (t.get("album") or {}).get("id")}
        skipped += 1
    print(f"[Kogane] music: query={query!r} no artist or track match "
          f"(skipped {skipped} non-matching)", flush=True)
    return None

# ── VAGUE MUSIC REFERENCE RESOLUTION (G3) ───────────────────────────────
# The reported bug: "play another one" while Earl Sweatshirt was playing
# searched Spotify for the LITERAL phrase "another one" (no track named
# that exists) instead of resolving the reference — the model phrased
# the request vaguely and play_music trusted the query text verbatim.
# DATA-LEVEL fix (never prompt-only, per CLAUDE.md): detect the vague
# phrasing in the query itself, regardless of what the model intended,
# and resolve it deterministically before any literal Spotify search
# ever runs.
_VAGUE_MUSIC_TRIGGER_RE = re.compile(
    r"^\s*(?:play\s+)?(?:another|one\s+more|next\s+one|different\s+one|"
    r"something\s+else|other|more\s+of\s+(?:this|them|him|her))\b",
    re.IGNORECASE)
_VAGUE_MUSIC_TRAILING_RE = re.compile(r"\b(?:songs?|tracks?|ones?)\s*$", re.IGNORECASE)

def _parse_vague_music_reference(query: str) -> tuple:
    """(is_vague, explicit_subject). explicit_subject is whatever's left
    after stripping the vague trigger phrase and a trailing filler word
    ('song'/'track'/'one') — the named artist in "another earl seatshirt
    song", or None for a fully vague "another one"/"something else" with
    nothing to infer (that case resolves from MUSIC context instead —
    see _resolve_vague_music_item)."""
    q = (query or "").strip()
    m = _VAGUE_MUSIC_TRIGGER_RE.match(q)
    if not m:
        return False, None
    remainder = _VAGUE_MUSIC_TRAILING_RE.sub("", q[m.end():]).strip()
    return True, (remainder or None)

def _current_playing_artist() -> str | None:
    """Artist portion of _rt_music_state ('<track> by <artist>') — the
    single source of truth both tool_play_music's own relative-reference
    fallback and parse_music_intent's up-front resolution read from, so
    the two can never diverge on what 'currently playing' means."""
    if not _rt_music_state:
        return None
    return (_rt_music_state.split(" by ", 1)[1].strip()
            if " by " in _rt_music_state else _rt_music_state.strip())

def _resolve_vague_music_item(artist_query: str, token: str, exclude_track_name: str | None):
    """REFERENCE RESOLUTION: validated (typo-tolerant) artist lookup ->
    that artist's top tracks with the currently-playing track EXCLUDED,
    so 'another one' never just replays what's already on. Returns a
    resolved track item dict, or None if the artist name doesn't
    validate against any real Spotify artist (never a silent wrong-
    artist substitution — see _artist_fuzzy_match's own cutoff note)."""
    artist = _spotify_search_item(artist_query, "artist", token)
    if artist is None or not _artist_fuzzy_match(artist_query, [artist["name"]], cutoff=0.75):
        print(f"[Kogane] music: vague-reference artist {artist_query!r} did not "
              f"validate against Spotify's top result "
              f"{(artist or {}).get('name')!r} — refusing to substitute", flush=True)
        return None
    tracks = _spotify_artist_top_tracks(artist["id"], token, limit=5,
                                         artist_name=artist["name"])
    if not tracks:
        return None
    excluded = (exclude_track_name or "").strip().casefold()
    candidates = [t for t in tracks if t["name"].strip().casefold() != excluded] if excluded else tracks
    print(f"[Kogane] music: resolved 'another one' -> artist={artist['name']!r} "
          f"excluding current track", flush=True)
    return (candidates or tracks)[0]

def _finish_play_item(item: dict, kind: str, token: str, status_cb=None) -> str:
    """Shared tail (device check -> build the right play_body shape ->
    PUT play -> honest success/failure wording) — used by BOTH the
    normal search-resolved path and the vague-reference-resolved
    'another one' path, so device/response handling can never diverge
    between them. DISPLAY FIELD FIX: kind='artist' gets its own
    template with no quotes — quoting an artist name in the same slot
    a track title normally occupies read as a fake/garbled track name
    (the reported "Now playing 'Tyler, The Creator'." bug)."""
    _tlog("device check start")
    try:
        device_id = _spotify_ensure_active_device(token)
    except Exception as exc:
        print(f"[Kogane] Spotify device lookup failed: {_fmt_err(exc)}", flush=True)
        device_id = None
    _tlog("device check end")
    if device_id is None:
        return _spotify_no_device_reply(kind, item["id"])

    if kind == "track" and item.get("album_id"):
        play_body = {"context_uri": f"spotify:album:{item['album_id']}",
                     "offset": {"uri": f"spotify:track:{item['id']}"}}
    elif kind == "track":
        play_body = {"uris": [f"spotify:track:{item['id']}"]}
    else:
        play_body = {"context_uri": f"spotify:{kind}:{item['id']}"}
    _tlog("play call start")
    try:
        status, resp = _spotify_player_call(
            f"play_{kind}", "PUT", "/me/player/play", token,
            json_body=play_body, device_id=device_id)
    except Exception as exc:
        print(f"[Kogane] Spotify play request failed: {_fmt_err(exc)}", flush=True)
        return (f"Couldn't start playback — opened it instead. "
                f"{_open_spotify_item_notice(kind, item['id'])}")
    _tlog("play call end")

    if status in (200, 202, 204):
        if kind == "track":
            playing_label = f"'{item['name']}' by {item['artist']}"
        elif kind == "album":
            playing_label = f"the album '{item['name']}' ({item['year']}) by {item['artist']}"
        elif kind == "artist":
            playing_label = item["name"]
        else:
            playing_label = f"the playlist '{item['name']}'"
        # FIX B: accept any 2xx from the play call itself (already true
        # above — 200/202/204, never hard-coded to 204 alone), but the
        # REPLY only claims playing once a poll actually confirms it —
        # UNVERIFIED gets its own honest wording, never "Now playing".
        expected_uri = (f"spotify:track:{item['id']}" if kind == "track"
                         else f"spotify:{kind}:{item['id']}")
        confirmed = _spotify_verify_now_playing(token, expected_uri,
                                                  match_context=(kind != "track"))
        _tlog(f"play_music verify done (confirmed={confirmed})")
        if confirmed:
            print(f"[Kogane] play_music verifier: CONFIRMED via /me/player poll "
                  f"({expected_uri})", flush=True)
            _tlog("play_music return (success)")
            return f"{_OK_PREFIX}Now playing {playing_label}."
        print(f"[Kogane] play_music verifier: UNVERIFIED — no /me/player "
              f"confirmation within {_SPOTIFY_VERIFY_RETRIES * _SPOTIFY_VERIFY_DELAY_S:.1f}s "
              f"({expected_uri})", flush=True)
        return (f"{_UNVERIFIED_PREFIX}Sent {playing_label} to Spotify, but couldn't "
                f"confirm playback actually started — check the app.")

    reason = str((resp or {}).get("error", {}).get("message", "")).lower()
    if status == 403 and "premium" in reason:
        return (f"Playback control needs Spotify Premium — opened it "
                f"instead. {_open_spotify_item_notice(kind, item['id'])}")
    if status == 403 and ("register" in reason or "not allowlisted" in reason
                           or "user" in reason):
        return (f"This Kogane's Spotify app hasn't allowlisted your account "
                f"— opened it instead. {_open_spotify_item_notice(kind, item['id'])}")
    if status == 404:
        return _spotify_no_device_reply(kind, item["id"])
    return (f"Couldn't start playback — opened "
            f"it instead. {_open_spotify_item_notice(kind, item['id'])}")

def tool_play_music(query: str, kind: str = "track", status_cb=None,
                     action: str = "play", count: int = 1) -> str:
    """Full playback chain (Authorization Code w/ PKCE, user token):
    search -> ensure an active device -> PUT play. kind='track' (default)
    plays a single song via uris=; 'album'/'artist'/'playlist' play the
    whole context via context_uri= (required by the Web API for those —
    uris= only ever plays individual tracks). kind='recent' ignores query
    and plays more of the player's top recent artist instead of guessing
    at a vague request. Falls back to the old open-a-track/search-page
    behavior whenever Spotify isn't configured, the user declines/never
    completes consent, or the chain can't secure a device. status_cb
    narrates one-time connect/reconnect steps.

    action='queue' (QUEUE SUPPORT) delegates entirely to
    _tool_queue_music — adds track(s) to the current queue via
    POST /v1/me/player/queue instead of starting playback; count queues
    that many of the resolved artist's top tracks (capped at 5)."""
    if action == "queue":
        return _tool_queue_music(query, kind, count, status_cb)

    # NEVER SILENT FALLBACK (G4): captured BEFORE any rewrite below, so
    # the kind='recent' branch can tell a genuinely blank/vague ask
    # ("play something") — where "Playing more X..." is a deliberate,
    # unapologetic feature — apart from a NAMED request that couldn't
    # resolve and is being substituted, which must say so honestly.
    _original_query = query
    _tlog(f"play_music entry (query={query!r} kind={kind!r})")
    if not query.strip() and kind != "recent":
        # A blank query can never search successfully regardless of kind —
        # the model sometimes calls play_music(kind='album', query='') for
        # a genuinely vague request instead of the intended kind='recent'.
        # Treat that the same as an explicit 'recent' request rather than
        # falling through to an empty, useless Spotify search.
        print(f"[Kogane] play_music: blank query with kind={kind!r} — "
              f"treating as kind='recent'", flush=True)
        kind = "recent"

    if query.strip() and kind != "recent":
        # CORRECTION HANDLING (generalized _pending_clarify slot): a
        # genuinely-named play request is remembered as the last active
        # tool + entity, so a short "no <other artist>" reply after it
        # can re-run PLAY with the corrected name instead of falling
        # through to the model as an ordinary new turn (which read it as
        # vague and degraded to the recently-played fallback — the
        # reported bug). Never armed for a blank/'recent' ask — there's
        # no real entity there to correct.
        global _pending_clarify
        _pending_clarify = {"kind": "correction", "tool": "play_music",
                             "entity": query.strip(), "created_at": datetime.now()}

    if not os.getenv("SPOTIFY_CLIENT_ID", ""):
        return _tool_play_music_fallback(query)

    try:
        token = _spotify_user_token(status_cb)
    except Exception as exc:
        print(f"[Kogane] Spotify auth failed: {_fmt_err(exc)}", flush=True)
        return _tool_play_music_fallback(query)
    if token is None:
        return _tool_play_music_fallback(query)

    if kind != "recent":
        # VAGUE MUSIC REFERENCE RESOLUTION (G3) — checked BEFORE any
        # literal search, regardless of what kind/query the model
        # passed: "another one", "one more", "next one", "different
        # one", "something else", "other song", "more of (this/them/
        # him/her)" never search their own literal text.
        is_vague, vague_subject = _parse_vague_music_reference(query)
        if is_vague:
            current_track_name = None
            if _rt_music_state and " by " in _rt_music_state:
                current_track_name = _rt_music_state.split(" by ", 1)[0].strip()
            artist_query = vague_subject or _current_playing_artist()
            if artist_query is not None:
                item = _resolve_vague_music_item(artist_query, token, current_track_name)
                if item is None:
                    return f"Couldn't find an artist matching '{artist_query}' on Spotify."
                return _finish_play_item(item, "track", token, status_cb)
            # NEVER SILENTLY SUBSTITUTE (RELATIVE MUSIC REFERENCES
            # ticket, item 4): "another"/"one more"/etc is a RELATIVE
            # reference, not a genuinely vague one ("something"/"surprise
            # me" never reach this function at all — the model calls
            # kind='recent' directly for those, per the system prompt).
            # With nothing playing and no recent-context to relate to,
            # degrading to the recently-played fallback here used to
            # silently substitute a totally unrelated artist — say so
            # honestly instead.
            print("[Kogane] music: relative reference with no MUSIC context "
                  "to resolve from — honest failure, never recently-played",
                  flush=True)
            return "Nothing's playing right now — what do you want to hear?"

    if kind == "recent":
        tok_data = _load_spotify_user_token() or {}
        if "user-read-recently-played" not in tok_data.get("scope", ""):
            if status_cb:
                status_cb("Kogane needs one more Spotify permission (recent "
                          "listening history) for this — reconnecting, one time only.")
            try:
                spotify_authorize()
            except Exception as exc:
                print(f"[Kogane] Spotify re-consent for recently-played failed: "
                      f"{_fmt_err(exc)}", flush=True)
                return ("Couldn't get the extra Spotify permission needed for "
                        "that — say 'reconnect spotify' to try again.")
            if status_cb:
                status_cb("Spotify reconnected.")
            token = _spotify_user_token_silent()
            if token is None:
                return "Spotify reconnect failed — try again."
        try:
            artist = _spotify_recently_played_top_artist(token)
        except Exception as exc:
            print(f"[Kogane] spotify recently-played lookup failed: {_fmt_err(exc)}", flush=True)
            artist = None
        if artist is None:
            return _tool_play_music_fallback(query or "music")
        try:
            device_id = _spotify_ensure_active_device(token)
        except Exception as exc:
            print(f"[Kogane] Spotify device lookup failed: {_fmt_err(exc)}", flush=True)
            device_id = None
        if device_id is None:
            return _spotify_no_device_reply("artist", artist["id"])
        status, resp = _spotify_player_call(
            "play_recent", "PUT", "/me/player/play", token,
            json_body={"context_uri": f"spotify:artist:{artist['id']}"},
            device_id=device_id)
        if status in (200, 202, 204):
            # NEVER SILENT FALLBACK (G4): a genuinely blank/vague ask
            # ("play something") reaches here with _original_query=="" —
            # "Playing more X..." is a deliberate, unapologetic feature
            # for that case. But a request that named something specific
            # ("play another one", a blank-query rewrite of a named kind)
            # and still ended up here because it couldn't be resolved
            # must say so honestly rather than reading as if "recent" was
            # what the player actually asked for.
            # FIX B: same play verifier as the named-track path — a 2xx
            # from the play call is only Spotify accepting the command.
            expected_uri = f"spotify:artist:{artist['id']}"
            confirmed = _spotify_verify_now_playing(token, expected_uri, match_context=True)
            if confirmed:
                print(f"[Kogane] play_music verifier: CONFIRMED via /me/player poll "
                      f"({expected_uri})", flush=True)
            else:
                print(f"[Kogane] play_music verifier: UNVERIFIED — no /me/player "
                      f"confirmation within "
                      f"{_SPOTIFY_VERIFY_RETRIES * _SPOTIFY_VERIFY_DELAY_S:.1f}s "
                      f"({expected_uri})", flush=True)
            if confirmed and _original_query.strip():
                return (f"{_OK_PREFIX}Couldn't resolve '{_original_query}' — "
                        f"playing more {artist['name']} from your recent "
                        f"listening instead.")
            if confirmed:
                return f"{_OK_PREFIX}Playing more {artist['name']} from your recent listening."
            if _original_query.strip():
                return (f"{_UNVERIFIED_PREFIX}Couldn't resolve '{_original_query}' — sent "
                        f"more {artist['name']} from your recent listening to Spotify, "
                        f"but couldn't confirm playback actually started.")
            return (f"{_UNVERIFIED_PREFIX}Sent more {artist['name']} from your recent "
                    f"listening to Spotify, but couldn't confirm playback actually started.")
        if status == 404:
            return _spotify_no_device_reply("artist", artist["id"])
        return (f"Couldn't start playback — opened "
                f"{artist['name']} instead. "
                f"{_open_spotify_item_notice('artist', artist['id'])}")

    _tlog("spotify search start")
    try:
        if kind == "track":
            # ARTIST VALIDATION (see _spotify_resolve_track) — never the
            # plain single-best-guess search alone for a short, bare-
            # artist-shaped query.
            item = _spotify_resolve_track(query, token)
        elif kind == "artist":
            # ARTIST VALIDATION AUDIT (G3): this branch used to trust
            # Spotify's single top artist-search result with ZERO
            # verification — the reported bug ("earl seatshirt" ->
            # "Tyler, The Creator") wasn't a fuzzy-match cutoff problem
            # (the real pair scores 0.97) but a validation gap: kind=
            # 'artist' searches never called _artist_fuzzy_match at all.
            item = _spotify_search_item(query, kind, token)
            if item is not None and not _artist_fuzzy_match(query, [item["name"]], cutoff=0.75):
                print(f"[Kogane] music: artist search {query!r} rejected non-matching "
                      f"result {item['name']!r} — refusing to substitute", flush=True)
                item = None
        elif kind == "top_track":
            # PARSE_MUSIC_INTENT "top_track" (most popular/biggest/best/top
            # song BY a named artist): resolve+validate the artist first —
            # same fuzzy-match discipline as every other artist lookup
            # here — then take their #1 track. Never a bare literal-text
            # track search ("asake's most popular song" is not a track
            # TITLED "most popular song").
            artist = _spotify_search_item(query, "artist", token)
            if artist is not None and _artist_fuzzy_match(query, [artist["name"]], cutoff=0.75):
                # RELATIVE MUSIC REFERENCES ticket, item 1: "another"/
                # "one more"/etc resolve here too (parse_music_intent
                # routes them to kind='top_track' with the artist taken
                # from the MUSIC line) — if that SAME artist is already
                # playing, exclude the current track so "another" never
                # just replays what's on, same exclusion
                # _resolve_vague_music_item already does. A no-op for an
                # ordinary "X's most popular song" request naming a
                # DIFFERENT artist than what's playing.
                current_track_name = None
                if (_rt_music_state and " by " in _rt_music_state
                        and _artist_fuzzy_match(_rt_music_state.split(" by ", 1)[1].strip(),
                                                 [artist["name"]], cutoff=0.75)):
                    current_track_name = _rt_music_state.split(" by ", 1)[0].strip()
                top = _spotify_artist_top_tracks(
                    artist["id"], token, limit=(5 if current_track_name else 1),
                    artist_name=artist["name"])
                if current_track_name and top:
                    excluded_cf = current_track_name.casefold()
                    top = [t for t in top if t["name"].strip().casefold() != excluded_cf] or top
                item = top[0] if top else None
            else:
                item = None
        else:
            item = _spotify_search_item(query, kind, token)
    except Exception as exc:
        print(f"[Kogane] Spotify search failed: {_fmt_err(exc)}", flush=True)
        item = None
    _tlog("spotify search end")

    if item is None and kind == "album":
        # RESULT/KIND MISMATCH GUARD (FAST-PATH BYPASSES KIND FORCING
        # ticket, item 3): never silently hand back a track dressed as
        # the requested album. No album found means say so honestly,
        # then genuinely substitute their latest track —
        # a real, separate lookup, not a re-labeled album search — same
        # "never silent" discipline as the kind='recent' fallback above.
        print(f"[Kogane] music: no album found for {query!r} — falling back "
              f"to latest track", flush=True)
        try:
            track_item = _spotify_resolve_track(query, token)
        except Exception as exc:
            print(f"[Kogane] Spotify fallback track search failed: {_fmt_err(exc)}", flush=True)
            track_item = None
        if track_item is None:
            return f"Couldn't find an album or artist matching '{query}' on Spotify."
        track_result = _finish_play_item(track_item, "track", token, status_cb)
        if track_result.startswith(_OK_PREFIX):
            return (f"{_OK_PREFIX}I couldn't find an album by "
                    f"{track_item.get('artist') or query} — playing their "
                    f"latest track instead. " + track_result[len(_OK_PREFIX):])
        return track_result

    if item is None:
        if kind in ("track", "artist", "top_track"):
            # Never fall back to _tool_play_music_fallback here — its own
            # search has no artist validation either, so it could just
            # reintroduce the exact same wrong-artist bug through a
            # different door. An honest miss beats a confident wrong guess.
            return f"Couldn't find '{query}' on Spotify."
        return _tool_play_music_fallback(query)

    return _finish_play_item(item, "track" if kind == "top_track" else kind, token, status_cb)

# ── QUEUE SUPPORT ────────────────────────────────────────────────────────
_QUEUE_POST_CAP = 5   # per-turn cap enforced again by the ask_groq round loop

def _tool_queue_music(query: str, kind: str, count: int, status_cb=None) -> str:
    """'queue <song/artist>', 'play <X> next', 'add <X> to the queue' —
    resolves the track(s) via the SAME validated search play uses
    (_spotify_resolve_track / _spotify_artist_top_tracks), then POSTs
    each to /v1/me/player/queue. Success wording ONLY after Spotify
    confirms 200/202/204 for that specific track — a bare HTTP accept on
    the request is never enough on its own to claim it's queued."""
    if not os.getenv("SPOTIFY_CLIENT_ID", ""):
        return "Queueing needs Spotify connected — say 'play <song>' first to connect it."
    try:
        token = _spotify_user_token(status_cb)
    except Exception as exc:
        print(f"[Kogane] Spotify auth failed: {_fmt_err(exc)}", flush=True)
        return "Couldn't connect to Spotify to queue that."
    if token is None:
        return "Couldn't connect to Spotify to queue that."

    count = max(1, min(int(count or 1), _QUEUE_POST_CAP))
    cleaned = _strip_play_query_filler(query)

    tracks = []
    if count > 1:
        # "queue three asake songs" — an artist's top tracks, up to `count`.
        artist = _spotify_search_item(cleaned, "artist", token)
        if artist is not None and _artist_fuzzy_match(cleaned, [artist["name"]]):
            tracks = _spotify_artist_top_tracks(artist["id"], token, limit=count,
                                                 artist_name=artist["name"])
    if not tracks:
        item = _spotify_resolve_track(query, token)
        if item is not None:
            tracks = [item]

    if not tracks:
        return f"Couldn't find '{query}' on Spotify."

    try:
        device_id = _spotify_ensure_active_device(token)
    except Exception as exc:
        print(f"[Kogane] Spotify device lookup failed: {_fmt_err(exc)}", flush=True)
        device_id = None
    if device_id is None:
        return _SPOTIFY_NO_DEVICE_MSG

    queued = []
    for t in tracks[:count]:
        status, resp = _spotify_player_call(
            "queue", "POST", "/me/player/queue", token,
            params={"uri": f"spotify:track:{t['id']}"}, device_id=device_id)
        if status in (200, 202, 204):
            queued.append(t)
        else:
            print(f"[Kogane] spotify queue failed for '{t['name']}': "
                  f"{status} {json.dumps(resp)[:200]}", flush=True)

    if not queued:
        # Every post failed after _spotify_player_call's own 404 recovery
        # already tried once — same honest "no working device" read as
        # the play path uses for the identical failure signature.
        return _SPOTIFY_NO_DEVICE_MSG

    if len(queued) == 1:
        t = queued[0]
        return f"{_OK_PREFIX}Queued '{t['name']}' by {t['artist']}, up next."
    names = "; ".join(f"'{t['name']}' by {t['artist']}" for t in queued)
    return f"{_OK_PREFIX}Queued {len(queued)} tracks: {names}."

def tool_get_current_time() -> str:
    now = datetime.now()
    return now.strftime("%A, %B %d, %Y — %I:%M %p")

def _ics_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", r"\;").replace(",", r"\,").replace("\n", r"\n")

def _outlook_create_event(title: str, start: datetime, end: datetime,
                           all_day: bool, yearly: bool) -> None:
    """Tier A: writes straight into the local Outlook calendar via COM.
    Runs on a worker thread — COM requires its own apartment per thread,
    hence the CoInitialize/CoUninitialize pair around the whole call.

    COM can "succeed" at merely LAUNCHING Outlook even with no mail
    profile configured — classic Outlook then shows the Add Account
    wizard and the event lands nowhere. That must count as failure, not
    success, so every step that could silently no-op raises instead:
    the account check before touching CreateItem, and Save() itself.
    Any raise here tells tool_create_calendar_event's "outlook" branch
    Outlook isn't usable, so it falls back to the .ics tier instead of
    silently claiming success."""
    pythoncom.CoInitialize()
    try:
        outlook = Dispatch("Outlook.Application")
        try:
            account_count = outlook.GetNamespace("MAPI").Accounts.Count
        except Exception as exc:
            raise RuntimeError(
                f"could not read Outlook profile: {_fmt_err(exc)}") from exc
        if account_count < 1:
            raise RuntimeError("Outlook has no account configured (empty profile)")

        appt = outlook.CreateItem(1)  # olAppointmentItem
        appt.Subject = title
        appt.Start = start
        appt.End = end
        if all_day:
            appt.AllDayEvent = True
        if yearly:
            appt.GetRecurrencePattern().RecurrenceType = 5  # olRecursYearly
        appt.ReminderSet = True
        try:
            appt.Save()
        except Exception as exc:
            raise RuntimeError(f"Outlook Save() failed: {_fmt_err(exc)}") from exc
    finally:
        pythoncom.CoUninitialize()

def _ics_create_event(title: str, start: datetime, end: datetime,
                       all_day: bool, yearly: bool) -> str:
    """Tier B fallback: writes an .ics and opens it — honest that it's one
    click away from actually landing in the calendar app, not already there."""
    os.makedirs(EVENTS_DIR, exist_ok=True)
    uid = f"kogane-{int(datetime.now().timestamp())}@local"
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Kogane//EN",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{stamp}",
    ]
    if all_day:
        lines.append(f"DTSTART;VALUE=DATE:{start.strftime('%Y%m%d')}")
        lines.append(f"DTEND;VALUE=DATE:{end.strftime('%Y%m%d')}")
    else:
        lines.append(f"DTSTART:{start.strftime('%Y%m%dT%H%M%S')}")
        lines.append(f"DTEND:{end.strftime('%Y%m%dT%H%M%S')}")
    if yearly:
        lines.append("RRULE:FREQ=YEARLY")
    lines.append(f"SUMMARY:{_ics_escape(title)}")
    lines += ["END:VEVENT", "END:VCALENDAR", ""]
    body = "\r\n".join(lines)

    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", title)[:40] or "event"
    path = os.path.join(EVENTS_DIR, f"{safe_name}_{stamp}.ics")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        before = _snapshot_state()
        if hasattr(os, "startfile"):
            os.startfile(path)
        when = (start.strftime("%Y-%m-%d") if all_day
                 else f"{start.strftime('%Y-%m-%d')} at {start.strftime('%H:%M')}")
        repeat = ", repeats yearly" if yearly else ""
        return (f"{_OK_PREFIX}Calendar event drafted: '{title}' on {when}{repeat}. The "
                f".ics file was opened — one click in the calendar app "
                f"confirms it. [FILE:{path}]"
                + _format_verify_tag("file", None, None, before))
    except Exception as exc:
        return f"Event file created but could not be opened: {_fmt_err(exc)}"

def _local_naive_to_utc(dt: datetime) -> datetime:
    """Naive local-time datetime -> naive UTC datetime, via the system's
    local timezone rules (correct across DST) — Google Calendar's
    template URL wants timed dates in UTC basic format."""
    ts = _time.mktime(dt.timetuple())
    return datetime.fromtimestamp(ts, tz=timezone.utc).replace(tzinfo=None)

def _build_google_calendar_url(title: str, start: datetime, end: datetime,
                                all_day: bool, yearly: bool,
                                details: str = "", location: str = "") -> str:
    if all_day:
        dates = f"{start.strftime('%Y%m%d')}/{end.strftime('%Y%m%d')}"
    else:
        start_utc, end_utc = _local_naive_to_utc(start), _local_naive_to_utc(end)
        dates = (f"{start_utc.strftime('%Y%m%dT%H%M%SZ')}/"
                 f"{end_utc.strftime('%Y%m%dT%H%M%SZ')}")
    params = {"action": "TEMPLATE", "text": title, "dates": dates}
    if yearly:
        params["recur"] = "RRULE:FREQ=YEARLY"
    if details:
        params["details"] = details
    if location:
        params["location"] = location
    return ("https://calendar.google.com/calendar/render?"
            + _uparse.urlencode(params, safe="/"))

# Providers the player can choose via set_calendar_provider; "unset" (the
# default, never stored) means create_calendar_event asks first instead
# of guessing one.
_CALENDAR_PROVIDERS = ("outlook", "ics", "google")
_CALENDAR_PROVIDER_LABELS = {
    "outlook": "Outlook", "ics": "a calendar file (.ics)", "google": "Google Calendar"}

def tool_set_calendar_provider(provider: str) -> str:
    provider = provider.strip().lower()
    if provider not in _CALENDAR_PROVIDERS:
        return ("Unknown calendar provider — choose Outlook, Google Calendar, "
                "or a calendar file (.ics).")
    db_set_setting("calendar_provider", provider)
    return (f"Calendar set to {_CALENDAR_PROVIDER_LABELS[provider]}. "
            f"Want me to create that event now?")

def tool_create_calendar_event(title: str, date: str, time_: str = "",
                                duration_minutes: int = 60,
                                all_day: bool = False, yearly: bool = False,
                                details: str = "", location: str = "") -> str:
    try:
        day = datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        return "Invalid date. Date must be YYYY-MM-DD."

    if all_day:
        start = day
        end = day + timedelta(days=1)
    else:
        if not time_:
            return "A time (HH:MM, 24-hour) is required for a timed event."
        try:
            start = datetime.strptime(f"{date} {time_}", "%Y-%m-%d %H:%M")
        except ValueError:
            return ("Invalid date/time. Date must be YYYY-MM-DD and time "
                    "HH:MM (24-hour).")
        end = start + timedelta(minutes=int(duration_minutes))

    provider = db_get_setting("calendar_provider", "unset")

    if provider == "unset":
        return ("Which calendar should I use? Options: Outlook, Google "
                "Calendar, or a calendar file (.ics). Say e.g. 'use google "
                "calendar'.")

    if provider == "outlook":
        if pythoncom is None or Dispatch is None:
            reason = "pywin32 not available"
            print(f"[Kogane] calendar: .ics fallback ({reason})", flush=True)
            return _ics_create_event(title, start, end, all_day, yearly)
        try:
            _outlook_create_event(title, start, end, all_day, yearly)
        except Exception as exc:
            reason = _fmt_err(exc)
            print(f"[Kogane] calendar: .ics fallback ({reason})", flush=True)
            return _ics_create_event(title, start, end, all_day, yearly)
        print("[Kogane] calendar: outlook COM", flush=True)
        repeat = ", repeats yearly" if yearly else ""
        when = start.strftime("%Y-%m-%d") if all_day else (
            f"{start.strftime('%Y-%m-%d')} at {start.strftime('%H:%M')}")
        return f"{_OK_PREFIX}SAVED directly to your calendar: '{title}' on {when}{repeat}."

    if provider == "google":
        url = _build_google_calendar_url(title, start, end, all_day, yearly,
                                          details, location)
        try:
            webbrowser.open(url)
        except Exception as exc:
            print(f"[Kogane] calendar: google (open failed — {_fmt_err(exc)})",
                  flush=True)
            return f"Could not open the browser: {_fmt_err(exc)}"
        print("[Kogane] calendar: google", flush=True)
        when = start.strftime("%Y-%m-%d") if all_day else (
            f"{start.strftime('%Y-%m-%d')} at {start.strftime('%H:%M')}")
        # Un-paraphrasable on purpose (rule 7): this is the exact string
        # the reported bug's "Confirmed... in Outlook" fabrication must
        # never be able to replace — short-circuit (ACTION_TOOLS) shows
        # it verbatim, and the fabrication guard below falls back to it
        # even if a follow-up model call somehow still ran.
        return (f"{_OK_PREFIX}OPENED A PREFILLED EVENT IN GOOGLE CALENDAR — NOT SAVED YET. "
                f"The player must click Save. Details: {title}, {when}, "
                f"all_day={all_day}, yearly={yearly}.")

    # provider == "ics"
    print("[Kogane] calendar: ics", flush=True)
    return _ics_create_event(title, start, end, all_day, yearly)

def _friendly_event_date(date: str) -> str:
    """'2026-07-24' -> 'Fri 24' for the ConfirmBar's restate text; any
    unparseable input (empty, already-friendly text) passes through as-is."""
    try:
        d = datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        return date
    return f"{d.strftime('%a')} {d.day}"

def _outlook_delete_event(title: str, on_date) -> bool:
    """Searches the default Outlook calendar folder for an appointment
    matching title (case-insensitive), optionally narrowed to on_date,
    and deletes the first match — same CoInitialize/CoUninitialize
    discipline as _outlook_create_event. Returns whether something was
    actually found and removed; never a blind True."""
    pythoncom.CoInitialize()
    try:
        outlook = Dispatch("Outlook.Application")
        namespace = outlook.GetNamespace("MAPI")
        folder = namespace.GetDefaultFolder(9)  # olFolderCalendar
        target = title.strip().casefold()
        for item in list(folder.Items):
            try:
                subj = str(getattr(item, "Subject", "") or "").casefold()
                start = getattr(item, "Start", None)
                item_date = start.date() if hasattr(start, "date") else None
            except Exception:
                continue
            if subj == target and (on_date is None or item_date == on_date):
                item.Delete()
                return True
        return False
    finally:
        pythoncom.CoUninitialize()

def tool_delete_calendar_event(title: str, date: str = "") -> str:
    """Real deletion is only possible for the Outlook provider — Kogane
    never holds onto a Google Calendar event (the player adds it
    themselves after a browser link) or an .ics file (opened once, then
    it's the calendar app's own data) — there's genuinely nothing here
    to find and remove for those, so it says so instead of pretending."""
    provider = db_get_setting("calendar_provider", "unset")
    if provider != "outlook":
        return (f"I can only delete events I saved directly to Outlook — "
                f"for {_CALENDAR_PROVIDER_LABELS.get(provider, 'this calendar')}, "
                f"you'll need to remove '{title}' yourself.")
    if pythoncom is None or Dispatch is None:
        return "Outlook automation (pywin32) isn't available — I can't delete it."
    on_date = None
    if date:
        try:
            on_date = datetime.strptime(date, "%Y-%m-%d").date()
        except ValueError:
            return "Invalid date. Date must be YYYY-MM-DD."
    try:
        found = _outlook_delete_event(title, on_date)
    except Exception as exc:
        return f"Could not delete the event: {_fmt_err(exc)}"
    if not found:
        return (f"No event named '{title}' was found on your Outlook calendar"
                 f"{' on ' + date if date else ''}.")
    return f"{_OK_PREFIX}Deleted '{title}' from your Outlook calendar."

def tool_start_with_windows() -> str:
    startup_dir = os.path.join(
        os.environ.get("APPDATA", ""), "Microsoft", "Windows",
        "Start Menu", "Programs", "Startup")
    shortcut_path = os.path.join(startup_dir, "Kogane.lnk")
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(pythonw):
        pythonw = sys.executable
    target_script = os.path.join(BASE_DIR, "kogane.py")
    ps_cmd = (
        f'$s = (New-Object -ComObject WScript.Shell).CreateShortcut("{shortcut_path}"); '
        f'$s.TargetPath = "{pythonw}"; '
        f'$s.Arguments = \'"{target_script}"\'; '
        f'$s.WorkingDirectory = "{BASE_DIR}"; '
        f'$s.IconLocation = "{ICON_PATH}"; '
        f'$s.Save()'
    )
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            check=True, capture_output=True, timeout=15)
    except Exception as exc:
        return f"Could not set up auto-start: {_fmt_err(exc)}"
    return (f'Done — created a shortcut at "{shortcut_path}" so Kogane launches '
            f"automatically whenever you sign in to Windows. To undo: delete that "
            f".lnk file (Win+R, type shell:startup, and remove it there).")

# WEB_ANSWERS ROUTING: groq/compound-mini is a Groq built-in tool-use
# model that runs its OWN server-side web search and returns an answer
# already grounded in real fetched pages (with citations baked into the
# text) — MANDATORY replacement for the old raw-DuckDuckGo-snippet dump,
# not a toggle/comparison: the reported bug (a real song/artist ("Mavo")
# denied and replaced with an invented label ("M-Net") and invented
# "hits") came from the model improvising over thin, uncited snippets.
# Always groq_client regardless of CHAT_PROVIDER — compound-mini is a
# Groq-only built-in-tools model, same reasoning as VISION_MODEL/
# WHISPER_MODEL always staying on groq_client (see their own comments).
_WEB_ANSWERS_MODEL = "groq/compound-mini"

def _extract_search_domains(executed_tools) -> list:
    """Best-effort source-domain list from compound-mini's own
    executed_tools (server-side search metadata) — purely cosmetic (a
    short 'Sources: x, y' trailer); any unexpected shape is silently
    ignored, never fatal, and never invents a domain that wasn't
    actually in the tool's own output."""
    domains = []
    if not executed_tools:
        return domains
    try:
        for tool in executed_tools:
            results = (tool.get("search_results") or {}).get("results") or []
            for r in results:
                url = r.get("url") or ""
                if not url:
                    continue
                domain = _uparse.urlparse(url).netloc.replace("www.", "")
                if domain and domain not in domains:
                    domains.append(domain)
    except Exception:
        return []
    return domains

def _web_answers_via_compound(query: str) -> str | None:
    """Returns the formatted grounded answer, or None on any failure
    (caller falls back to DuckDuckGo, if available, rather than an
    honest-but-avoidable failure)."""
    try:
        resp = groq_client.chat.completions.create(
            model=_WEB_ANSWERS_MODEL,
            messages=[{"role": "user", "content": query}],
            timeout=GROQ_TIMEOUT_S)
    except Exception as exc:
        print(f"[Kogane] compound-mini web_answers failed: {_fmt_err(exc)}", flush=True)
        return None
    message = resp.choices[0].message
    content = (getattr(message, "content", None) or "").strip()
    if not content:
        return "No results found."
    domains = _extract_search_domains(getattr(message, "executed_tools", None))
    citation_note = f"\nSources: {', '.join(domains)}" if domains else ""
    return ("Search results (already grounded and cited by the search tool) — "
            "answer using ONLY this content, citing source names in prose:\n"
            + content + citation_note)

def _web_answers_via_tavily(query: str) -> str | None:
    """GROUNDING FOLLOW-UPS #3: the SEARCH half of web_answers, routed
    through the same SEARCH_PROVIDER dispatcher grounding/research use
    (default Tavily, zero Groq tokens) — this is what kept normal
    web_answers usage burning Groq quota on every single call even
    after grounding/research search moved off it. Returns None (never
    raises) when Tavily is unavailable, so the caller falls back to
    compound-mini exactly like the DDGS fallback below already does on
    a compound-mini failure. The actual ANSWER synthesis happens in the
    NEXT model round (already on OpenRouter via CHAT_PROVIDER) — same
    two-stage shape the DDGS fallback already uses, just with real
    Tavily results instead of DDGS's."""
    client = _get_tavily_client()
    if client is None:
        return None
    try:
        resp = client.search(query, max_results=5)
    except Exception as exc:
        print(f"[Kogane] tavily web_answers failed: {_fmt_err(exc)}", flush=True)
        return None
    results = (resp.get("results") or []) if isinstance(resp, dict) else []
    if not results:
        return "No results found."
    lines = []
    for r in results[:5]:
        url = r.get("url") or ""
        try:
            src_name = _uparse.urlparse(url).netloc.replace("www.", "")
        except Exception:
            src_name = "web"
        body = (r.get("content") or "").strip()[:260]
        lines.append(f"[{src_name}] {r.get('title', '')}: {body} | URL: {url}")
    print(f"[Kogane] search: tavily (no groq tokens) — {len(results)} result(s) "
          f"for {query!r}", flush=True)
    return ("Search results — synthesize an answer and cite source names "
            "in prose (e.g. 'According to bbc.com'). If the player wants to "
            "open one of these pages, call open_url with its URL:\n"
            + "\n".join(lines))


def tool_web_answers(query: str, freshness: str = "") -> str:
    if SEARCH_PROVIDER == "tavily":
        result = _web_answers_via_tavily(query)
        if result is not None:
            return result
        print("[Kogane] search: TAVILY_API_KEY/tavily-python unavailable for "
              "web_answers — falling back to groq/compound-mini", flush=True)
    result = _web_answers_via_compound(query)
    if result is not None:
        return result
    # Fallback only on a compound-mini call failure (network/model issue)
    # — never a parallel "mode", see _WEB_ANSWERS_MODEL's own comment.
    if DDGS is None:
        return "Web answers unavailable — run: pip install ddgs"
    try:
        with DDGS() as d:
            results = d.text(query, max_results=5,
                             timelimit=freshness or None)
    except Exception as exc:
        return f"Web search failed: {_fmt_err(exc)}"
    if not results:
        return "No results found."
    lines = []
    for r in results[:5]:
        href = r.get("href", "")
        try:
            src_name = _uparse.urlparse(href).netloc.replace("www.", "")
        except Exception:
            src_name = "web"
        body = (r.get("body") or "").strip()[:260]
        lines.append(f"[{src_name}] {r.get('title', '')}: {body} | URL: {href}")
    return ("Search results — synthesize an answer and cite source names "
            "in prose (e.g. 'According to bbc.com'). If the player wants to "
            "open one of these pages, call open_url with its URL:\n"
            + "\n".join(lines))

# NO INVENTED ENTITIES / SEARCH BEFORE DENYING: research-shaped requests
# get a DETERMINISTIC web_answers call run BEFORE the model composes any
# reply — never left to the model's own judgment on whether to search
# first. Evidence: a real song ("Tumo Weto" by Mavo, from the 2023
# mixtape Ukanigbe) was denied outright and replaced with an invented
# label ("M-Net") and invented "hits", with zero search ever run.
_RESEARCH_SHAPED_RE = re.compile(
    r"\b(research|thorough|accurate|explain(?:\s+in\s+detail)?|meaning|lyrics|"
    r"analysis|analyze|analyse|compare|cite|sources?|detail(?:ed)?)\b",
    re.IGNORECASE)
_DOCUMENT_INTENT_RE = re.compile(
    r"\b(document|pdf|docx|write\s+me\s+a)\b", re.IGNORECASE)
_THIN_RESULT_RE = re.compile(r"^no results found\.?$", re.IGNORECASE)
_MIN_USABLE_RESULT_CHARS = 80

def _is_research_shaped(text: str) -> bool:
    return bool(_RESEARCH_SHAPED_RE.search(text or ""))

def _wants_document(text: str) -> bool:
    return bool(_DOCUMENT_INTENT_RE.search(text or ""))

def _reformulate_query(query: str) -> str:
    """Strip document/research framing words and filler, keep the core
    subject — a thin first result on the player's FULL phrasing is
    retried once against just the subject (title/artist/topic), not a
    cosmetically-different rephrasing of the same words that already
    came back thin."""
    stripped = _DOCUMENT_INTENT_RE.sub("", query)
    stripped = _RESEARCH_SHAPED_RE.sub("", stripped)
    stripped = re.sub(r"\b(a|an|the|me|my|please|make|write|create)\b",
                       "", stripped, flags=re.IGNORECASE)
    stripped = re.sub(r"\s+", " ", stripped).strip(" .,!?")
    return stripped or query

def _is_thin_result(result: str) -> bool:
    return (not result) or bool(_THIN_RESULT_RE.match(result.strip())) or \
        len(result) < _MIN_USABLE_RESULT_CHARS or result.startswith("Web search failed")

def _prefetch_research(player_text: str) -> "tuple[str, list, bool] | None":
    """Runs BEFORE the model's round for any research-shaped message,
    guaranteeing a real search happened instead of trusting the model to
    call web_answers itself (and, on a thin first try, reformulating and
    retrying ONCE — both queries logged). Returns (context_block,
    queries_tried, found_nothing): context_block is either real grounded
    search content (safe to build a document from) or an explicit
    "nothing found, don't invent" directive; found_nothing lets the
    reply-time fabrication guard catch a reply that ignores the
    directive anyway. None if `player_text` isn't research-shaped at
    all — an ordinary chat message is never forced through a search."""
    if not _is_research_shaped(player_text):
        return None
    queries = [player_text.strip()]
    print(f"[Kogane] research prefetch: query 1 = {queries[0]!r}", flush=True)
    result = tool_web_answers(queries[0])
    if _is_thin_result(result):
        retry_query = _reformulate_query(player_text)
        if retry_query.lower() != queries[0].lower():
            queries.append(retry_query)
            print(f"[Kogane] research prefetch: thin first result, retry "
                  f"query 2 = {retry_query!r}", flush=True)
            result2 = tool_web_answers(retry_query)
            if not _is_thin_result(result2):
                result = result2
    found_nothing = _is_thin_result(result)
    if found_nothing:
        print(f"[Kogane] research prefetch: no usable results after "
              f"{len(queries)} quer{'y' if len(queries) == 1 else 'ies'}", flush=True)
        context = ("[PRE-FETCHED RESEARCH: the search tool ran and found NOTHING "
                   "usable for this request. Do NOT invent an artist, company, "
                   "person, or fact, and do NOT invent a reason it doesn't exist "
                   "— tell the player plainly: \"I couldn't confirm that from "
                   "what I found.\" Do not call create_document for this.]")
    else:
        doc_note = (" The player also asked for a document — call create_document "
                    "now with this material, structured with a title, headings, "
                    "body, and a Sources section listing the URLs above."
                    if _wants_document(player_text) else "")
        print(f"[Kogane] research prefetch: usable result from query "
              f"{len(queries)}", flush=True)
        context = ("[PRE-FETCHED RESEARCH — a real search already ran for this "
                   "request; answer ONLY from this, never invent beyond it:]\n"
                   + result + doc_note)
    return context, queries, found_nothing

_HONEST_NOT_CONFIRMED_RE = re.compile(r"couldn.t confirm", re.IGNORECASE)

def _detect_invented_entity_after_empty_prefetch(reply: str, found_nothing: bool) -> str | None:
    """NO INVENTED ENTITIES safety net: only engages when the prefetch
    above ACTUALLY ran and came back with nothing (found_nothing=True,
    from _prefetch_research) — an ordinary reply never touched by this.
    If the model ignored the injected directive and still asserted
    something firm instead of the honest not-confirmed line, replace it
    — same "replace the fabrication with the honest text" pattern as
    _detect_calendar_fabrication."""
    if not found_nothing or _HONEST_NOT_CONFIRMED_RE.search(reply):
        return None
    return "I couldn't confirm that from what I found."

# ═══ G1 HARD GROUNDING FOR FACTUAL-ENTITY QUESTIONS ═══════════════════
# Replaces the earlier Spotify-first prefetch below (which still
# fabricated: "whos asake" -> invented songs "Lagos"/"Omo"/"Omo Omo",
# and mid-playback "the artist" -> invented "Gratitude"/"Soweto"/"Tire").
# That prototype trusted the model to synthesize from injected context;
# the model was never actually PREVENTED from also drawing on its own
# memory. This version never lets the model see the question at all
# until independent web sources have been retrieved, cross-checked for
# agreement, and rendered into a GROUND TRUTH block — the model's ONLY
# job is a single constrained synthesis call over that block, and even
# that output is checked afterward (claim-strip) before the player sees
# it. Spotify is demoted to (a) corroborating a title already found on
# the web, or (b) resolving "now playing" for pronoun context — NEVER a
# standalone discography source (see _resolve_pronoun_entity).
from kogane_common_words import COMMON_WORDS, SELF_TERMS

# ── DETECTION (capitalization-independent) ─────────────────────────────
# The reported failure's own repro, "whos asake", is all-lowercase — any
# Proper-Noun-capitalization heuristic misses it by construction. This
# classifier instead looks for a token that isn't ordinary English
# vocabulary (COMMON_WORDS) at all, regardless of case.
_SELF_MACHINE_RE = re.compile(
    r"\bkogane\b|\byourself\b|\bare you\b|\bcan you\b|\bwhat are you\b|"
    r"\bwhat time is it\b|\bwhat('?s| is) the time\b|\bwhat day is it\b|"
    r"\bwhat('?s| is) (?:today|the)('?s)? date\b", re.IGNORECASE)
_MATH_RE = re.compile(
    r"\d+\s*[\+\-*/x×÷]\s*\d+|\b\d+\s*(?:plus|minus|times|divided\s+by)\s*\d+\b",
    re.IGNORECASE)
_OPINION_RE = re.compile(
    r"\bwhat do you think\b|\bdo you think\b|\byour opinion\b|"
    r"\bwhat('?s| is) your take\b", re.IGNORECASE)
_CREATIVE_RE = re.compile(
    r"\bwrite\s+(?:a|an|me)\b[^.?!]{0,30}\b(poem|story|song|joke|essay|haiku|lyrics)\b|"
    r"\bcompose\b[^.?!]{0,30}\b(poem|song|story)\b", re.IGNORECASE)
_CODE_RE = re.compile(
    r"\bwrite\s+(?:a|an|some|me)?\s*(?:function|script|program)\b|"
    r"\bdebug\b|\bfix\s+(?:this|my)\s+code\b", re.IGNORECASE)
_LOOKUP_FORM_RE = re.compile(
    r"^\s*(?:who's|whos|who|what's|whats|what|whens|when|where|which|"
    r"how\s+many|how\s+old|how\s+much)\b|"
    r"\btell\s+me\s+about\b|\binfo(?:rmation)?\s+on\b|\bdetails?\s+on\b|"
    r"\bbackground\s+on\b|^\s*(?:is|was|does|did|are)\s+\S", re.IGNORECASE)
_LOOKUP_STRIP_RE = re.compile(
    r"^\s*(?:who's|whos|who|what's|whats|what|whens|when|where|which)\b|"
    r"\btell\s+me\s+about\b|\binfo(?:rmation)?\s+on\b|\bdetails?\s+on\b|"
    r"\bbackground\s+on\b|^\s*(?:is|was|does|did|are)\b", re.IGNORECASE)
_FILLER_STOPWORDS = frozenset({"a", "an", "the", "of", "to", "for", "do",
                                "does", "did", "is", "was", "are", "about"})
_ACTION_VERBS = frozenset({
    "play", "open", "send", "call", "remind", "set", "pause", "resume",
    "stop", "skip", "mute", "unmute", "turn", "close", "launch", "search",
    "find", "look", "go", "navigate", "write", "create", "compose",
    "schedule", "cancel", "delete", "remove", "add", "save", "share",
    "message", "text", "email", "dial", "click", "type", "run", "start",
    "restart", "shutdown", "sleep", "lock", "unlock", "screenshot",
    "capture", "remember", "forget", "check", "queue", "shuffle",
    "repeat", "raise", "lower", "increase", "decrease",
})
_COPULA_WORDS = frozenset({"is", "are", "was", "were", "am", "be", "been", "being"})
_ENTITY_PRONOUN_RE = re.compile(
    r"\b(?:the|this|that)\s+(?:artist|singer|band|musician|group|album|"
    r"song|track|actor|actress|director|player|character|company)\b|"
    r"\b(?:he|she|they|him|her|them|his|their)\b", re.IGNORECASE)
_FORCE_REFRESH_RE = re.compile(
    r"\brefresh\b|\blook\b.{0,12}\bup again\b|\bcheck again\b", re.IGNORECASE)

# THREE BUGS FROM ONE TURN (COMPLAINTS NEVER GROUND): the reported bug —
# "didnt past eit" (a typo'd complaint that a note didn't get written)
# was answered as "I couldn't find reliable information on didnt past
# eit." A short message matching one of these phrases is feedback about
# the PREVIOUS turn, not a new question, and must fall through to the
# ordinary model turn (which has the prior turn's context) instead of
# grounding or site-search. Word-count gated so a longer message that
# happens to use one of these words as ordinary content isn't misread.
_COMPLAINT_FEEDBACK_RE = re.compile(
    r"\b(?:didn'?t|doesn'?t|not\s+working|nothing\s+happened|failed|"
    r"wrong|still|try\s+again|it\s+broke|no\s+it)\b", re.IGNORECASE)
_COMPLAINT_FEEDBACK_MAX_WORDS = 8


def _is_complaint_feedback(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t.split()) >= _COMPLAINT_FEEDBACK_MAX_WORDS:
        return False
    return bool(_COMPLAINT_FEEDBACK_RE.search(t))


# REACTION/INTERJECTION ROUTING FIX ("noooo" ticket): a short reaction
# to the assistant's OWN previous reply ("noooo", "ughhh", "lmaooo",
# "yesss", "wtaf") used to route straight into hard grounding as if it
# were a proper-noun entity to look up — confirmed live: _is_unknown_token
# treats any lowercase token that ISN'T ordinary vocabulary and doesn't
# difflib-fuzzy-match one (a stretched interjection is far enough from
# its base word — "noooo" vs "no" scores ~0.57, well under the 0.85
# typo cutoff) as a genuine unknown entity candidate. CONTENT SHAPE is a
# MANDATORY gate, never optional: every token must be stretched-letter-
# shaped or a known reaction stem, or this returns False immediately
# regardless of anything else — otherwise "short message" + "previous
# turn was the assistant's own reply" alone would misfire on almost
# EVERY genuine short entity lookup, since nearly every player turn
# follows an assistant turn (caught in testing: a bare "Zzqorbliflorp"
# right after any assistant reply was wrongly excluded before this gate
# was made mandatory). Once the shape gate passes, "short" and "prior
# turn was the assistant's" are the two WEAK confirming signals — at
# least one of them must also hold (so a cold-open "noooo" with no
# history at all still excludes on shape+short alone).
_REACTION_STEMS = frozenset({
    "no", "yes", "wow", "ugh", "lol", "lmao", "lmfao", "omg", "haha",
    "hehe", "meh", "ew", "yay", "damn", "wtf", "wtaf", "huh", "hmm",
    "oof", "yikes", "bruh", "nah", "yep", "yup", "argh", "aw", "aww",
    "eh", "welp", "geez", "sheesh", "bleh", "ok", "okay", "lit", "bet",
})
_STRETCHED_LETTER_RE = re.compile(r"(.)\1{2,}")   # same char 3+ times in a row
# Laughter is a repeated SYLLABLE ("ha"+"ha"+"ha"), not a repeated single
# character, so _STRETCHED_LETTER_RE alone misses "hahaha"/"hehehe"
# (caught in testing: "hahaha" passed through ungated) — a dedicated
# pattern for the handful of real syllable-repetition shapes.
_LAUGHTER_RE = re.compile(r"^(?:ha|he|ah|eh){2,}h?$", re.IGNORECASE)

def _reaction_stem(token: str) -> str:
    """Collapses a 3+ repeated-letter run down to one char, so
    "noooo"/"nooo" and "haha"/"hahaha" both reduce to a comparable base
    ("no", "haha") — an ordinary word with a natural double letter
    ("yes", "ugh") is untouched, since the run threshold is 3, not 2."""
    return _STRETCHED_LETTER_RE.sub(r"\1", token.lower())

def _is_reaction_interjection(text: str) -> bool:
    t = (text or "").strip()
    words = t.split()
    if not words or len(words) > 3:
        return False
    tokens = [w.strip(".,!?'\"") for w in words]
    tokens = [w for w in tokens if w]
    if not tokens:
        return False
    # MANDATORY: every token must actually look like a reaction/
    # interjection — a genuine entity name gets no exemption here just
    # for being short or following an assistant turn.
    if not all(_STRETCHED_LETTER_RE.search(tok) or _LAUGHTER_RE.match(tok)
               or _reaction_stem(tok) in _REACTION_STEMS
               for tok in tokens):
        return False
    score = 1
    if len(tokens) <= 3:
        score += 1
    if conversation_history and conversation_history[-1].get("role") == "assistant":
        score += 1
    return score >= 2


# CORRECTION HANDLING (IDENTIFY-CAPTURE OVERREACH + CORRECTION MISROUTE
# ticket, item 2): a short "no X"/"not X"/"i meant X"/"wrong, X"/
# "actually X" reply NAMING AN ENTITY re-runs the LAST active tool
# (grounding or play_music — see the generalized _pending_clarify
# "correction" slot, set by _run_hard_grounding and tool_play_music)
# with that entity substituted. Reported bug: "no davido" after a
# who-is question fell through to the model as an ordinary new turn,
# which read it as vague and degraded to the recently-played fallback
# ("Playing more BNXN from your recent listening"), claiming success on
# something the player never asked for.
_CORRECTION_LEAD_RE = re.compile(
    # NOT it'?s? — that makes the apostrophe AND the 's' independently
    # optional, so "it" alone (no s at all) matches too and "no it
    # broke" wrongly strips "it " down to entity="broke" (caught live).
    # it's/its must match as one unit, or not at all.
    r"^(?:no|not|wrong|actually|i\s+meant)\b[,:]?\s*(?:it's\s+|its\s+)?(?P<entity>.+)$",
    re.IGNORECASE)
_CORRECTION_MAX_WORDS = 6
# Single-word remainders that are clearly NOT an entity name — lets a
# bare complaint ("not working", "wrong") stay a complaint instead of
# misfiring as "the entity is 'working'". A real entity name is caught
# by requiring the correction NAME something, not just negate.
_CORRECTION_NON_ENTITY_WORDS = {
    "working", "helpful", "right", "correct", "true", "sure", "really",
    "it", "that", "this", "so", "good", "bad", "happening", "there", "now",
    "thanks", "worries", "problem", "way", "idea", "clue", "mind",
}
# Common multi-word non-entity phrases — a single-word stoplist can't
# catch "never mind" (caught live: wrongly extracted entity="never mind").
_CORRECTION_NON_ENTITY_PHRASES = {
    "never mind", "no worries", "not sure", "no idea", "not really",
}
_CORRECTION_ENTITY_SHAPE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9'.\- ]*$")

def _match_correction_with_entity(text: str) -> str | None:
    """The named entity if `text` is a short correction reply, else
    None. Deliberately conservative — a bare "wrong"/"not working" with
    no actual name attached never matches (the lead regex's `.+` has
    nothing to consume), a single stopword-shaped remainder is rejected
    ("not working" -> "working"), and a multi-word complaint remainder
    is rejected too ("no it broke" -> "it broke", still a complaint, not
    an entity — checked against the REMAINDER, never the full message,
    since "wrong" alone is a valid complaint word but "wrong, davido" is
    a genuine correction the ticket explicitly names)."""
    t = (text or "").strip().rstrip(".!?")
    if not t or len(t.split()) > _CORRECTION_MAX_WORDS:
        return None
    m = _CORRECTION_LEAD_RE.match(t)
    if not m:
        return None
    entity = m.group("entity").strip()
    words = entity.split()
    if not words or len(words) > 4:
        return None
    if len(words) == 1 and words[0].casefold() in _CORRECTION_NON_ENTITY_WORDS:
        return None
    if entity.casefold() in _CORRECTION_NON_ENTITY_PHRASES:
        return None
    if _is_complaint_feedback(entity):
        return None
    if not _CORRECTION_ENTITY_SHAPE_RE.match(entity):
        return None
    return entity


def _is_bare_noun_phrase(text: str) -> bool:
    """Condition (a)'s alternate path: a short mention with no verb at
    all (a real bare noun phrase, e.g. just 'Burna Boy') — copulas count
    as a verb here too, so a STATEMENT like 'this artist is great' (which
    has no ACTION verb but plainly isn't a bare mention) is correctly
    excluded rather than mistaken for one."""
    words = (text or "").split()
    if not words or len(words) >= 5:
        return False
    tokens = [w.strip(".,!?'\"") .lower() for w in words]
    return not any(t in _ACTION_VERBS or t in _COPULA_WORDS for t in tokens)


def _is_common_token(token: str) -> bool:
    low = token.lower()
    if low in COMMON_WORDS or low in SELF_TERMS:
        return True
    return low.endswith("s") and low[:-1] in COMMON_WORDS


# THREE BUGS FROM ONE TURN (TYPO TOLERANCE): the detector treated ANY
# token absent from COMMON_WORDS as an entity candidate, so an ordinary
# typo ("buisness", "didnt", "eit", "osng") fired grounding constantly
# — the reported bug's own "didnt past eit" got answered as "I couldn't
# find reliable information on didnt past eit." A token that's not
# common vocabulary but fuzzy-matches one (difflib ratio >=0.8) is a
# TYPO, not a name, and no longer counts as "unknown".
_TYPO_MATCH_CUTOFF = 0.85
# CUTOFF NOTE: the ticket's own suggested 0.8 collides with a load-
# bearing regression — "asake" (the canonical G1 repro, "whos asake" —
# see test_factual_entity_detection_table) fuzzy-matches "shake" at
# 0.8, which would have silently killed real-entity detection for a
# short, genuine name. 0.85 still catches the clearest reported case
# ("buisness" -> "business") while leaving "asake" alone; it drops a
# couple of the ticket's noisier illustrative typos ("eit", "osng"),
# which the COMPLAINT/FEEDBACK exclusion (_is_complaint_feedback)
# already catches for the one case that matters (the reported "didnt
# past eit" bug), so nothing regresses either way.

def _typo_match(token: str) -> str | None:
    """The COMMON_WORDS entry `token` is a likely typo of, or None if it
    doesn't fuzzy-match anything at all (genuinely unknown vocabulary,
    not a misspelling). Only meaningful for tokens _is_common_token
    already rejected."""
    matches = difflib.get_close_matches(token.lower(), COMMON_WORDS, n=1,
                                         cutoff=_TYPO_MATCH_CUTOFF)
    return matches[0] if matches else None


def _is_unknown_token(token: str) -> bool:
    """A token counts as a genuine entity-candidate token if it's not
    ordinary vocabulary AND (capitalized, or not a likely typo of
    ordinary vocabulary) — a misspelling is not a name, but
    capitalization is a DELIBERATE signal from the player that always
    wins over the typo-fuzz heuristic (otherwise "Burna" fuzzy-matching
    "burn", or "Asake" fuzzy-matching "shake", would silently kill the
    exact capitalized-proper-noun case this detector exists for)."""
    if _is_common_token(token):
        return False
    if token[:1].isupper():
        return True
    return _typo_match(token) is None


def _first_typo_token(text: str) -> tuple | None:
    """Scans content tokens (same filtering _extract_entity_candidate
    uses) for the first one that isn't ordinary vocabulary but fuzzy-
    matches one — gives the no-entity log line a specific reason when a
    typo, not a genuine absence of any unknown token, is why nothing
    grounded (see _is_unknown_token)."""
    raw_tokens = re.findall(r"[A-Za-z']+", text or "")
    for tok in raw_tokens:
        if tok.lower() in _FILLER_STOPWORDS or _is_common_token(tok):
            continue
        match = _typo_match(tok)
        if match is not None:
            return (tok, match)
    return None


def _extract_entity_candidate(text: str) -> str | None:
    """Condition (b)'s primary path: strip a leading lookup phrase (if
    any), then find the longest contiguous run of tokens that are either
    NOT ordinary vocabulary, or capitalized in the player's own text and
    adjacent to one that isn't (so 'Burna Boy' keeps 'Boy' even though
    it's ordinary vocabulary on its own) — but capitalization ALONE,
    with no unknown token anywhere in the message, never manufactures an
    entity (ordinary sentence-initial capitalization)."""
    remainder = _LOOKUP_STRIP_RE.sub("", text or "", count=1).strip()
    raw_tokens = re.findall(r"[A-Za-z']+", remainder)
    tokens = [t for t in raw_tokens if t.lower() not in _FILLER_STOPWORDS]
    if not tokens or not any(_is_unknown_token(t) for t in tokens):
        return None
    flags = [_is_unknown_token(t) or t[:1].isupper() for t in tokens]
    best = None
    i = 0
    while i < len(tokens):
        if not flags[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(tokens) and flags[j + 1]:
            j += 1
        if best is None or (j - i) > (best[1] - best[0]):
            best = (i, j)
        i = j + 1
    return " ".join(tokens[best[0]:best[1] + 1])


def _bare_np_entity_candidate(text: str) -> str | None:
    """Stricter sibling of _extract_entity_candidate for the bare-noun-
    phrase path specifically: a genuine bare mention ('Burna Boy',
    'asake') has NOTHING but the name in it, so EVERY content token must
    qualify (unknown, or capitalized-and-adjacent-to-one) — one ordinary
    lowercase word anywhere disqualifies the whole message. Without this,
    an ordinary short message that merely CONTAINS one word missing from
    COMMON_WORDS (e.g. "server maintenance window details", "asake's
    most popular song") would misfire; a real bare mention never has
    other descriptive/ordinary words riding along."""
    raw_tokens = re.findall(r"[A-Za-z']+", text or "")
    tokens = [t for t in raw_tokens if t.lower() not in _FILLER_STOPWORDS]
    if not tokens or not any(_is_unknown_token(t) for t in tokens):
        return None
    if not all(_is_unknown_token(t) or t[:1].isupper() for t in tokens):
        return None
    return " ".join(tokens)


# REVERSE IMAGE SEARCH FOR "WHO IS THIS" — CHAIN TO GROUNDING: after
# _dispatch_identify_capture_fastpath hands off to Google Lens, the
# player's NEXT message ("it's KSI", "that's KSI", or just "KSI")
# reports a name back. Strips a known reporting-filler prefix, then
# reuses the SAME bare-noun-phrase validation grounding itself uses
# (_is_bare_noun_phrase + _bare_np_entity_candidate) so only a genuine
# name-shaped remainder chains to grounding — a real question or a new
# command ("what's the weather", "who is that guy") is never force-
# routed, since either it fails the no-verb/no-copula shape check or
# contains an ordinary lowercase word _bare_np_entity_candidate rejects.
_IDENTIFY_NAME_PREFIX_RE = re.compile(
    r"^(?:i\s+think\s+)?(?:it'?s|that'?s|its|thats|this\s+is|"
    r"his\s+name\s+is|her\s+name\s+is|named)\s+", re.IGNORECASE)

def _extract_identify_name_report(text: str) -> str | None:
    t = (text or "").strip()
    if not t:
        return None
    stripped = _IDENTIFY_NAME_PREFIX_RE.sub("", t, count=1).strip(" .!")
    if not stripped or not _is_bare_noun_phrase(stripped):
        return None
    return _bare_np_entity_candidate(stripped)


def _resolve_pronoun_entity(text: str) -> str | None:
    """Condition (b)'s OR path: the message's only referent is a pronoun
    resolved against runtime context — currently just the MUSIC line
    (_rt_music_state), exactly what the reported bug's mid-playback "the
    artist" needed to resolve."""
    if not (_rt_music_state and _ENTITY_PRONOUN_RE.search(text or "")):
        return None
    if " by " in _rt_music_state:
        return _rt_music_state.split(" by ", 1)[1].strip()
    return _rt_music_state.strip()


# RUNBOOK 5.1 REGRESSION FIX #1 (action command misclassified as a
# lookup): "whatsapp Test Person" was treated as a request to look up a
# person named "whatsapp Test Person" instead of the contacts/call-
# launch action it plainly is — "whatsapp" isn't in _ACTION_VERBS (it's
# an app/service NAME, not a verb), so the message reads as a bare noun
# phrase with nothing to mark it as an action, even though it gate-
# matches the contacts/call tool group. Scoped to the BARE-NOUN-PHRASE
# path only (never when there's an explicit lookup-form marker like
# "tell me about"/"who is") — "tell me about spotify" must keep
# grounding (spotify also gate-matches the music tools, but the
# explicit lookup phrasing is real, deliberate intent to ask about it).
# search_web/research are themselves lookup-shaped tools, so gate-
# matching THOSE alone never counts as an action signal.
_LOOKUP_ONLY_GATED_TOOLS = frozenset({"search_web", "research"})


def _matches_action_tool_gate(text: str) -> bool:
    matched = _match_gated_tool_names(text)
    return bool(matched - _LOOKUP_ONLY_GATED_TOOLS)


# RUNBOOK 5.1 REGRESSION FIX #2 (own stored fact sent out to the web):
# "when is my dentist appointment" searched the web for "dentist" in
# general and came back honestly empty — it never even looked at the
# stored fact ("Dentist appointment on September 3rd") that DOES answer
# it. Facts recall already works correctly through the normal chat
# pipeline (stored facts are always in context — see
# _facts_and_context_messages); grounding must defer to that instead of
# intercepting the question. A substring match against the player's own
# stored facts is deliberately simple (same "good enough, not real NLP"
# philosophy as the rest of this detector).
def _matches_stored_fact(entity: str) -> bool:
    entity_low = (entity or "").strip().lower()
    if not entity_low:
        return False
    try:
        facts = db_list_facts()
    except Exception:
        return False
    return any(entity_low in f.lower() for f in facts)


# PENDING-INTENT STATE — DETECTION EXCLUSIONS: the reported bug — a
# player supplying an email address to answer a just-asked clarify
# question ("leah.bernick@georgebrown.ca") got sent to grounding and
# searched the web for "leah bernick georgebrown ca" instead. An email
# address, URL, phone number, or file path is never a factual-entity
# lookup subject regardless of shape otherwise; likewise a message
# that's mostly punctuation/identifiers (hashes, IDs) rather than
# words. Coarse on purpose (a false positive here only ever means
# falling through to the normal chat pipeline, never a wrong action).
_EMAIL_LIKE_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_URL_LIKE_RE = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)
_PHONE_LIKE_RE = re.compile(r"\+?\d[\d\-\s().]{6,}\d")
_FILE_PATH_LIKE_RE = re.compile(r"[A-Za-z]:[\\/]|\\\\\w|/[\w.-]+/[\w.-]+")

def _is_identifier_like(text: str) -> bool:
    t = text or ""
    if (_EMAIL_LIKE_RE.search(t) or _URL_LIKE_RE.search(t)
            or _PHONE_LIKE_RE.search(t) or _FILE_PATH_LIKE_RE.search(t)):
        return True
    chars = [c for c in t if not c.isspace()]
    if not chars:
        return False
    return (sum(c.isalpha() for c in chars) / len(chars)) < 0.5


def _classify_factual_entity(text: str) -> str | None:
    """G1 detection: a message is FACTUAL-ENTITY only when BOTH (a) it's
    a question/lookup form or a bare noun phrase, AND (b) it names
    something outside ordinary vocabulary (or resolves via a pronoun).
    Everything is excluded FIRST and logged with its own reason so the
    decision is always traceable, per G1's telemetry requirement."""
    t = (text or "").strip()
    if not t:
        print("[Kogane] grounding check: none (reason=excluded)", flush=True)
        return None
    if _SELF_MACHINE_RE.search(t):
        print("[Kogane] grounding check: none (reason=self)", flush=True)
        return None
    if _MATH_RE.search(t):
        print("[Kogane] grounding check: none (reason=math)", flush=True)
        return None
    if _OPINION_RE.search(t) or _CREATIVE_RE.search(t) or _CODE_RE.search(t):
        print("[Kogane] grounding check: none (reason=excluded)", flush=True)
        return None
    if _is_complaint_feedback(t):
        print("[Kogane] grounding check: none (reason=feedback)", flush=True)
        return None
    if _is_identifier_like(t):
        print("[Kogane] grounding check: none (reason=identifier)", flush=True)
        return None
    if _is_reaction_interjection(t):
        # AFTER the identifier check, deliberately: an identifier-shaped
        # token ("www.georgebrown.ca/leah") can itself trip the
        # stretched-letter signal (a URL's "www." is 3 repeated 'w's) —
        # letting the more specific identifier classification win first
        # keeps its own log reason instead of being misreported as a
        # reaction.
        print("[Kogane] grounding check: none (reason=reaction)", flush=True)
        return None
    if _pending_clarify is not None and _pending_clarify.get("kind") != "correction":
        # PENDING-INTENT STATE: the reported bug — a player-supplied
        # email address answering a just-asked clarify question got
        # searched on the web instead ("leah bernick georgebrown ca").
        # _dispatch's own top-level _pending_clarify check already
        # short-circuits BEFORE ask_groq/grounding is ever reached in
        # the normal flow, so this is a defense-in-depth backstop for
        # any other caller of this classifier, not the primary fix.
        # EXCLUDES kind='correction' (IDENTIFY-CAPTURE OVERREACH +
        # CORRECTION MISROUTE ticket): that's _run_hard_grounding's own
        # bookkeeping for a POSSIBLE follow-up correction, not a real
        # unanswered clarify question — it must never block an ordinary
        # new grounding lookup the way a genuine pending clarify does.
        print("[Kogane] grounding check: none (reason=pending-intent)", flush=True)
        return None
    is_lookup = bool(_LOOKUP_FORM_RE.search(t))
    is_bare_np = _is_bare_noun_phrase(t)
    if not (is_lookup or is_bare_np):
        print("[Kogane] grounding check: none (reason=excluded)", flush=True)
        return None
    if is_bare_np and not is_lookup and _matches_action_tool_gate(t):
        print("[Kogane] grounding check: none (reason=action-tool)", flush=True)
        return None
    entity = None
    if is_lookup:
        entity = _extract_entity_candidate(t)
    if entity is None and is_bare_np:
        entity = _bare_np_entity_candidate(t)
    if entity is None:
        entity = _resolve_pronoun_entity(t)
    if entity is None:
        typo = _first_typo_token(t)
        if typo is not None:
            tok, word = typo
            print(f"[Kogane] grounding check: none (reason=typo '{tok}' ~ '{word}')",
                  flush=True)
            return None
        print("[Kogane] grounding check: none (reason=no-unknown-token)", flush=True)
        return None
    if _matches_stored_fact(entity):
        print(f"[Kogane] grounding check: none (reason=own-stored-fact, "
              f"entity={entity!r})", flush=True)
        return None
    print(f"[Kogane] grounding check: entity={entity!r}", flush=True)
    return entity


# ── RETRIEVAL (multi-source, never Spotify) ────────────────────────────
_GROUNDING_FETCH_CAP = 8
# GROUNDING FIXES (LATENCY BUDGET): brought back down from STEP 2's 120s.
# That number assumed the pacer's own worst-case wait (~60s) had to fit
# INSIDE the budget uninterrupted; now that _groq_tpm_pace itself is
# deadline-aware (never sleeps past what's left — see _groq_tpm_pace)
# and page fetches run concurrently (see _fetch_pages_concurrently), a
# hard 25s ceiling is enough for the normal case and still degrades to
# an honest PARTIAL result under real throttling instead of blocking
# 124-136s the way the old serial, deadline-blind version did.
_GROUNDING_TIME_BUDGET_S = 25
_GROUNDING_TARGET_DOMAINS = 3
_GROUNDING_FETCH_WORKERS = 4
# GROUNDING FIXES (NO_FETCH_DOMAINS): britannica.com 403s on every single
# entity (confirmed live, every eval run) — skip it before wasting a
# fetch attempt/thread slot on a guaranteed failure, so a real candidate
# gets that slot instead and the domain count doesn't suffer.
NO_FETCH_DOMAINS = frozenset({"britannica.com"})   # _domain_of already strips "www."
# GROUNDING FIXES (RELEVANCE GATE): a fetched page only counts as a real
# source if the entity itself (or a close normalized variant) actually
# appears in its extracted text at least this many times — nonsense
# entities were retrieving 3 pages / 70-107 "facts" of totally
# unrelated content (whatever compound-mini's search happened to
# surface), which is what let a confident-sounding but ungrounded reply
# through instead of an honest not-found.
_RELEVANCE_MIN_MENTIONS = 2
_ENTITY_TYPE_KEYWORDS = {
    "musician": ("singer", "rapper", "musician", "discography", "album",
                 "songs", "band", "artist", "record label", "vibe"),
    "company": ("inc.", "corporation", "company", "ceo", "founded",
                "headquartered", "startup", "revenue"),
    "person": ("born", "politician", "actor", "actress", "author",
               "athlete", "biography", "career"),
    "place": ("city", "country", "located", "population", "capital of",
              "region"),
    "product": ("product", "device", "released by", "specifications",
                "smartphone", "gadget"),
}


def _domain_of(url: str) -> str:
    try:
        return _uparse.urlparse(url).netloc.replace("www.", "")
    except Exception:
        return url


def _classify_entity_type(sample_titles: list) -> str:
    blob = " ".join(sample_titles).lower()
    scores = {etype: sum(1 for kw in kws if kw in blob)
              for etype, kws in _ENTITY_TYPE_KEYWORDS.items()}
    best_type = max(scores, key=scores.get)
    return best_type if scores[best_type] > 0 else "other"


def _entity_subqueries(entity: str, etype: str) -> list:
    """RECALL FIX: musician sub-queries are explicit about the
    STRUCTURED facts the eval fixtures actually check (album titles,
    release years, chart singles) rather than a vague "discography
    albums" catch-all — Tavily's results skewed toward biographical
    pages (birth name, birthplace) under the old wording, missing the
    specific discography facts entirely (the eval's own low-recall
    finding). Back to 4 sub-queries for musicians now that search no
    longer spends Groq tokens (SEARCH_PROVIDER='tavily') — the SUB-QUERY
    BUDGET trim to 3 was specifically about Groq's TPM cap, which no
    longer applies on the default search path. Non-musician kinds keep
    the existing 3-query set (no reported recall gap there)."""
    if etype == "musician":
        return [f"{entity} discography album list",
                 f"{entity} albums release years",
                 f"{entity} singles chart",
                 f"{entity} biography"]
    return [f"{entity} biography", f"{entity} career",
            f"{entity} notable work"]


_ENTITY_KEY_STRIP_RE = re.compile(r"[^a-z0-9\s]")


def _normalize_entity_key(text: str) -> str:
    """casefold + strip punctuation + collapse whitespace — used to
    compare an entity name against fetched page text regardless of
    case, punctuation, or non-ASCII spacing (see _normalize_ws)."""
    low = _ENTITY_KEY_STRIP_RE.sub(" ", (text or "").casefold())
    return re.sub(r"\s+", " ", low).strip()


def _count_entity_mentions(entity: str, text: str) -> int:
    key = _normalize_entity_key(entity)
    norm_text = _normalize_entity_key(text)
    if not key or not norm_text:
        return 0
    return norm_text.count(key)


def _is_relevant_page(entity: str, text: str) -> bool:
    """RELEVANCE GATE: a fetched page only counts as a real source if
    the entity (or a close normalized variant) actually appears at
    least _RELEVANCE_MIN_MENTIONS times in its extracted text — a page
    compound-mini's search surfaced but that never actually discusses
    the entity is worse than no page at all (the reported bug: nonsense
    entities retrieved real-looking pages and 70-107 "facts" of
    completely unrelated content)."""
    return _count_entity_mentions(entity, text) >= _RELEVANCE_MIN_MENTIONS


def _fetch_relevant_pages(candidates: list, entity: str, deadline: float) -> tuple:
    """GROUNDING FIXES (LATENCY BUDGET + RELEVANCE GATE + NO_FETCH_DOMAINS):
    fetches candidate URLs CONCURRENTLY (a small thread pool — plain
    HTTP, no Groq quota involved, unlike the search stage) instead of
    the old one-at-a-time loop, stopping once _GROUNDING_TARGET_DOMAINS
    independent RELEVANT domains are reached, _GROUNDING_FETCH_CAP pages
    have been kept, or the hard deadline passes — whichever first. A
    known-blocked domain is skipped before ever spending a fetch on it;
    an irrelevant or empty page is discarded and logged. Either way the
    NEXT candidate fills that slot — a "replacement fetch" falls out
    naturally from simply not stopping early, no separate mechanism
    needed."""
    candidates = [c for c in candidates if _domain_of(c["url"]) not in NO_FETCH_DOMAINS]
    fetched, seen_domains = [], set()
    skipped_irrelevant = skipped_blocked_or_empty = 0
    pending = list(candidates)
    in_flight = {}
    with _futures.ThreadPoolExecutor(max_workers=_GROUNDING_FETCH_WORKERS) as pool:
        while pending and len(in_flight) < _GROUNDING_FETCH_WORKERS:
            item = pending.pop(0)
            in_flight[pool.submit(_fetch_page_text, item["url"])] = item

        while in_flight:
            remaining = deadline - _time.time()
            if remaining <= 0:
                break
            done, _ = _futures.wait(list(in_flight), timeout=remaining,
                                     return_when=_futures.FIRST_COMPLETED)
            if not done:
                break
            for fut in done:
                item = in_flight.pop(fut)
                try:
                    text = fut.result()
                except Exception:
                    text = None
                if not text:
                    skipped_blocked_or_empty += 1
                    continue
                if not _is_relevant_page(entity, text):
                    skipped_irrelevant += 1
                    print(f"[Kogane] grounding: discarded {item['url']!r} — "
                          f"entity {entity!r} not mentioned enough (relevance gate)",
                          flush=True)
                    continue
                domain = _domain_of(item["url"])
                if domain in seen_domains:
                    continue
                fetched.append({"url": item["url"], "domain": domain,
                                 "title": item.get("title", ""), "text": text})
                seen_domains.add(domain)
            if (len(seen_domains) >= _GROUNDING_TARGET_DOMAINS
                    or len(fetched) >= _GROUNDING_FETCH_CAP):
                break
            while (pending and len(in_flight) < _GROUNDING_FETCH_WORKERS
                   and _time.time() < deadline):
                item = pending.pop(0)
                in_flight[pool.submit(_fetch_page_text, item["url"])] = item
    return fetched, seen_domains, skipped_irrelevant, skipped_blocked_or_empty


# RECALL FIX #2b (source-tier preference): the ORIGINAL G1 spec asked
# to "prefer encyclopedic/editorial/official over aggregators and lyric
# farms" but this was never actually implemented as a concrete filter —
# confirmed missing while investigating the eval's low recall. Domains
# are ranked into tiers and the deduped candidate list is SORTED (stable
# — same-tier candidates keep their original search-relevance order) so
# the fetch cap / target-domain count get spent on the best structured
# sources first, on whichever search provider is active (Tavily or the
# groq/compound-mini fallback both feed the same candidate list).
_DOMAIN_TIER_1 = frozenset({"wikipedia.org"})
_DOMAIN_TIER_LOW = frozenset({
    "azlyrics.com", "lyricsfreak.com", "genius.com", "fandom.com",
    "musixmatch.com", "songmeanings.com", "letras.com",
})


def _domain_tier_rank(domain: str) -> int:
    # Suffix match, not exact — _domain_of only strips "www.", so
    # Wikipedia's real domain here is "en.wikipedia.org" (locale
    # subdomain intact), not the bare "wikipedia.org".
    if any(domain == d or domain.endswith("." + d) for d in _DOMAIN_TIER_1):
        return 0
    if any(domain == d or domain.endswith("." + d) for d in _DOMAIN_TIER_LOW):
        return 2
    return 1


def _sort_by_domain_tier(candidates: list) -> list:
    return sorted(candidates, key=lambda c: _domain_tier_rank(_domain_of(c["url"])))


def _retrieve_entity_sources(entity: str):
    """Real (non-Spotify) multi-source retrieval, reusing research()'s
    own compound-search/fetch/dedupe plumbing: a probe search classifies
    entity type, then 4 (musician) or 3 (everything else) type-specific
    sub-queries feed the search stage (see _entity_subqueries), by
    default via Tavily (SEARCH_PROVIDER — zero pacing needed) or the
    groq/compound-mini fallback (paced against GROQ_TPM_BUDGET/
    GROQ_RPM_BUDGET, capped by the same hard deadline the fetch stage
    uses — see _groq_tpm_pace). Candidates are sorted by source tier
    (_sort_by_domain_tier) before fetching. The fetch stage
    (_fetch_relevant_pages) runs concurrently and applies the relevance
    gate, stopping once _GROUNDING_TARGET_DOMAINS independent RELEVANT
    domains are reached or the deadline passes — whichever first."""
    t0 = _time.time()
    deadline = t0 + _GROUNDING_TIME_BUDGET_S
    def _timed_out():
        return _time.time() > deadline

    print("[Kogane] grounding: search stage provider=groq (compound-mini "
          "is Groq-specific, never OpenRouter)", flush=True)
    probe = _compound_search_urls(entity, deadline=deadline)
    etype = _classify_entity_type([it.get("title", "") for it in probe])
    print(f"[Kogane] grounding: entity type classified as {etype!r}", flush=True)
    subqueries = _entity_subqueries(entity, etype)

    all_urls = list(probe)
    for q in subqueries:
        if _timed_out():
            break
        all_urls.extend(_compound_search_urls(q, deadline=deadline))
    deduped = _sort_by_domain_tier(_dedupe_by_domain_path(all_urls))

    fetched, seen_domains, skipped_irrelevant, skipped_other = (
        _fetch_relevant_pages(deduped, entity, deadline) if not _timed_out()
        else ([], set(), 0, 0))
    print(f"[Kogane] grounding: retrieved {len(fetched)} page(s) across "
          f"{len(seen_domains)} domain(s), discarded {skipped_irrelevant} "
          f"irrelevant + {skipped_other} blocked/empty"
          + (" — PARTIAL (time/fetch budget reached)" if
             (_timed_out() or len(fetched) >= _GROUNDING_FETCH_CAP)
             and len(seen_domains) < _GROUNDING_TARGET_DOMAINS else ""),
          flush=True)
    return etype, fetched


# ── GROUND TRUTH: atomic facts + agreement scoring ─────────────────────
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_TITLECASE_PHRASE_RE = re.compile(r"\b[A-Z][a-zA-Z0-9'&]*(?:\s+[A-Z][a-zA-Z0-9'&]*){0,4}\b")
_TABLE_DASH_RUN_RE = re.compile(r"-{2,}")

# GROUNDING FIXES #4 (claim-strip false positives): titles/offices that
# commonly prefix a name (e.g. "Vice President Joe Biden", "Governor
# Yuriko Koike") get extracted as ONE Title-Case run, but the source
# page and the model's own reply don't reliably agree on whether the
# honorific is included — a name is still supported with or without it.
_HONORIFIC_PREFIXES = frozenset({
    "mr", "mrs", "ms", "dr", "prof", "sir", "dame", "father", "reverend",
    "president", "vice president", "governor", "senator", "mayor",
    "prime minister", "secretary", "ambassador", "chancellor", "minister",
    "general", "colonel", "captain", "sergeant", "judge", "justice",
    "sheikh", "king", "queen", "prince", "princess", "chief",
})


def _strip_table_markup(text: str) -> str:
    """GROUNDING FIXES #5: scraped pages can carry raw markdown-table
    syntax straight into trafilatura's extracted text (the reported
    leak: "reported as: | --- | | Born |") — pipes and dash-separator
    rows are stripped BEFORE any fact extraction runs, so table junk can
    never reach the ground truth block (and therefore never reach the
    model) in the first place."""
    text = _TABLE_DASH_RUN_RE.sub(" ", text)
    return text.replace("|", " ")


def _is_sentence_initial(text: str, pos: int) -> bool:
    """True if the character at `pos` starts a sentence or a bulleted/
    newline-initial line. A capitalized word there is ordinary
    capitalization, not evidence of a proper noun — GROUNDING FIXES #4's
    reported bug: "Attended Corona Secondary School" merged the
    sentence-initial "Attended" into the same Title-Case run as the
    genuine proper noun "Corona Secondary School", so the clean fact
    never matched on either side of the claim-strip comparison."""
    prefix = text[:pos]
    stripped = prefix.rstrip()
    if not stripped:
        return True
    if stripped[-1] in ".!?":
        return True
    return bool(re.search(r"(?:^|\n)[ \t]*[-•*]?[ \t]*$", prefix))


def _extract_titlecase_phrases(text: str) -> list:
    """Shared by candidate-fact extraction AND reply-claim extraction so
    BOTH sides derive identical phrase boundaries (GROUNDING FIXES #4):
    a sentence/bullet-initial word is dropped from the front of its
    match instead of poisoning the whole phrase, and a bare single word
    is never a claim on its own (fixes 'Historically', 'Notable',
    'Subsequent', 'Overall', 'Culturally', 'Administrative',
    'Recognition', 'Technology' — every one a sentence-initial word with
    nothing else in its Title-Case run)."""
    phrases = []
    for m in _TITLECASE_PHRASE_RE.finditer(text or ""):
        phrase = _normalize_ws(m.group(0)).strip()
        words = phrase.split()
        if _is_sentence_initial(text, m.start()):
            words = words[1:]
        if len(words) < 2:
            continue
        if all(w.lower() in COMMON_WORDS for w in words):
            continue
        phrases.append(" ".join(words))
    return phrases


def _extract_candidate_facts(fetched: list) -> list:
    """Atomic candidate facts, each tagged with its source domain — a
    year with ~40 chars of masked context (so the same 'slot' across
    sources can be compared) plus Title-Case phrases (song/album/company/
    place names) that aren't already ordinary vocabulary. Deliberately
    simple pattern-matching, not real NLP — good enough to catch
    agreement/disagreement across independently-fetched pages, which is
    the actual anti-fabrication mechanism here."""
    candidates = []
    for item in fetched:
        domain = item["domain"]
        text = _strip_table_markup(item["text"][:4000])
        for m in _YEAR_RE.finditer(text):
            start = max(0, m.start() - 40)
            ctx = re.sub(r"\s+", " ", text[start:m.end()]).strip()
            template = re.sub(r"\b(?:19|20)\d{2}\b", "____", ctx).lower()
            candidates.append({"template": template, "value": m.group(0),
                                "text": ctx, "domain": domain})
        for phrase in _extract_titlecase_phrases(text):
            candidates.append({"template": phrase.lower(), "value": phrase,
                                "text": phrase, "domain": domain})
    return candidates


def _score_ground_truth(candidates: list):
    """Groups candidates by template (the 'slot'): >=2 distinct domains
    agreeing on the SAME value -> stated plainly; exactly 1 domain ->
    hedged ('reported as'); >1 DISTINCT value for the same slot across
    domains -> a conflict, both values kept and surfaced as a
    disagreement rather than either being picked silently."""
    by_template = {}
    for c in candidates:
        slot = by_template.setdefault(c["template"], {})
        entry = slot.setdefault(c["value"], {"text": c["text"], "domains": set()})
        entry["domains"].add(c["domain"])

    plain, hedged, conflicts = [], [], []
    all_domains = set()
    for template, values in by_template.items():
        for v in values.values():
            all_domains |= v["domains"]
        if len(values) > 1:
            conflicts.append({"template": template, "values": values})
            continue
        ((_value, info),) = values.items()
        if len(info["domains"]) >= 2:
            plain.append({"text": info["text"], "domains": info["domains"]})
        else:
            hedged.append({"text": info["text"], "domains": info["domains"]})
    return plain, hedged, conflicts, all_domains


def _render_ground_truth_block(plain: list, hedged: list, conflicts: list) -> str:
    lines = []
    for f in plain:
        lines.append(f"- {f['text']} (confirmed by {', '.join(sorted(f['domains']))})")
    for f in hedged:
        lines.append(f"- reported as: {f['text']} (per {', '.join(sorted(f['domains']))} only)")
    for c in conflicts:
        opts = "; ".join(f"{v!r} (per {', '.join(sorted(i['domains']))})"
                          for v, i in c["values"].items())
        lines.append(f"- DISAGREEMENT between sources: {opts}")
    return "\n".join(lines)


# ── SYNTHESIS (one constrained model call) + POST-HOC CLAIM STRIP ─────
_GROUNDING_SYNTH_MODEL = CHAT_MODEL_ESCALATED
# GROUNDING FIXES #5 (output readability): the block's own internal
# "(confirmed by x.com)" / "(per y.com only)" annotations are for the
# MODEL's reference — the reported bug is that it copied that exact
# parenthetical-citation style straight into player-facing prose
# ("Asake (per en.wikipedia.org only) is a Nigerian musical artist").
# Explicit instruction against it here, backed by a data-level strip
# (_strip_inline_attributions) as the actual enforcement — same
# "prompt is belt-and-braces, code is the mechanism" pattern as the
# persona's own factual-entity rule.
_GROUNDING_SYNTH_SYSTEM = (
    _PERSONA_VOICE
    + "\n\nYou are about to answer a factual question using a GROUND "
    "TRUTH block retrieved from real sources — stay in the voice "
    "above (precise, deadpan, direct) while following these rules "
    "exactly: Answer using ONLY the GROUND TRUTH block below. Do not "
    "add any name, title, date, or number that is not in it. Write "
    "plain natural sentences — NEVER put a source citation like "
    "'(confirmed by x.com)' or '(per y.com only)' inline in your "
    "prose. For a fact backed by only one source, use a single soft "
    "qualifier instead, such as 'Reported as' or 'One source says' — "
    "never a parenthetical citation. Describe any disagreement "
    "between sources in plain words. All source attribution belongs "
    "in the separate Sources line at the end, never inline. If the "
    "block does not cover part of the question, say you could not "
    "confirm that part.\n\nGROUND TRUTH:\n")
# GROUNDING FIXES #6 (over-conservative synthesis): with abundant
# confirmed material the model still sometimes led with a disclaimer
# (the reported bug: 178 facts on Burna Boy returned "I couldn't
# confirm those specific details") — an explicit override kicks in once
# there's real depth to draw from.
_GROUNDING_ABUNDANT_FACTS_THRESHOLD = 20
_GROUNDING_ABUNDANT_FACTS_CLAUSE = (
    "\n\nThere is abundant confirmed information below (20 or more "
    "facts) — lead with what IS supported; do not open with a "
    "disclaimer or hedge about missing information.")
# GROUNDING FIXES #5 (data-level backstop): strips an inline citation
# the model added anyway, despite the system prompt above.
_INLINE_ATTRIBUTION_RE = re.compile(
    r"\s*\((?:confirmed by|per|reported by)\b[^)]*\)", re.IGNORECASE)


def _strip_inline_attributions(text: str) -> str:
    return _INLINE_ATTRIBUTION_RE.sub("", text)


def _synthesize_grounded_reply(entity: str, question: str, block: str, domains,
                                n_facts: int = 0) -> str:
    domain_list = ", ".join(sorted(domains))
    # PROVIDER SPLIT: synthesis is a plain chat completion (no compound-
    # mini tool), so it belongs on whichever client CHAT_PROVIDER selects
    # — the OpenRouter build of this same model has no per-minute TPM
    # cap, unlike Groq's 8000 TPM bucket. Routing it through groq_client
    # unconditionally (the bug) meant every grounding synthesis call
    # competed with compound-mini's OWN search calls for the exact same
    # budget, which is what starved the eval's live run to 0% recall.
    client = _effective_chat_client()
    print(f"[Kogane] grounding: synthesis stage provider="
          f"{_client_provider_name(client)}", flush=True)
    system_content = _GROUNDING_SYNTH_SYSTEM + block
    if n_facts >= _GROUNDING_ABUNDANT_FACTS_THRESHOLD:
        system_content += _GROUNDING_ABUNDANT_FACTS_CLAUSE
    try:
        resp = client.chat.completions.create(
            model=_GROUNDING_SYNTH_MODEL,
            messages=[
                {"role": "system", "content": system_content},
                {"role": "user", "content": f"Question about {entity}: {question}"}],
            # STEP 2 LIVE FINDING: gpt-oss-120b is a reasoning model that
            # spends real tokens on a hidden reasoning channel BEFORE any
            # visible content — with a large ground-truth block (100+
            # facts is common) and the default high-effort reasoning,
            # that channel can consume the ENTIRE max_tokens budget,
            # leaving message.content empty (confirmed live: a 178-fact
            # block produced 0 visible chars). This task is pure
            # constrained restatement, not deep reasoning, so a low
            # effort — same as REASONING_EFFORT's own default — leaves
            # the budget for actual content instead.
            reasoning_effort="low",
            max_tokens=900, timeout=GROQ_TIMEOUT_S)
        answer = (resp.choices[0].message.content or "").strip()
    except Exception as exc:
        print(f"[Kogane] grounding synthesis failed: {_fmt_err(exc)}", flush=True)
        return (f"I found some confirmed details on {entity} but couldn't finish "
                f"composing an answer — want me to try again?")
    answer = _strip_inline_attributions(answer).strip()
    if not answer:
        answer = f"I couldn't confirm an answer to that part about {entity}."
    if "sources:" not in answer.lower():
        answer += f"\n\nSources: {domain_list}"
    return answer


_QUOTED_CLAIM_RE = re.compile(r"[\"'“”]([^\"'“”]{2,80})[\"'“”]")
_NUMBER_CLAIM_RE = re.compile(r"\b\d[\d,]*\b")


def _normalize_ws(text: str) -> str:
    """Collapse ALL Unicode whitespace (not just ASCII spaces) to a
    single plain space. STEP 2 LIVE FINDING: gpt-oss-120b's reply text
    can itself reproduce non-ASCII space characters (e.g. U+202F NARROW
    NO-BREAK SPACE, in "Ayodeji Ibrahim Balogun" — apparently
    memorized verbatim from Wikipedia's own formatting, not copied from
    the prompt, since the ground truth block is already normalized —
    see _extract_candidate_facts) — comparing an un-normalized reply
    claim against a normalized ground-truth block silently fails to
    match, and an ACTUALLY-supported claim gets stripped as if it were
    fabricated."""
    return re.sub(r"\s+", " ", text or "")


_SOURCES_LINE_RE = re.compile(r"(?im)^\s*sources\s*:.*$")


def _text_before_sources(reply: str) -> str:
    """GROUNDING FIXES #4: the Sources: footer is attribution, never a
    factual claim to check — a domain list there must never be scanned
    for "unsupported" specifics at all."""
    m = _SOURCES_LINE_RE.search(reply or "")
    return reply[:m.start()] if m else (reply or "")


def _normalize_claim_text(text: str) -> str:
    """casefold + strip periods/commas + collapse whitespace, so "Mr."
    matches "Mr" and "George W. Bush" matches "George W Bush" — a bare
    punctuation difference must never cause a real, supported fact to
    be stripped as fabricated (GROUNDING FIXES #4)."""
    t = _normalize_ws(text or "").replace(".", "").replace(",", "")
    return re.sub(r"\s+", " ", t).strip().lower()


def _claim_supported(claim_norm: str, block_norm: str) -> bool:
    """Direct substring match, OR — if the claim leads with a title/
    office honorific the source page and the model's own reply don't
    reliably agree on including (see _HONORIFIC_PREFIXES) — the same
    check with that leading honorific stripped. Fixes 'Vice President
    Joe Biden' / 'Governor Yuriko Koike' being wrongly stripped when the
    ground truth only ever stored the bare name."""
    if claim_norm in block_norm:
        return True
    words = claim_norm.split()
    for n in (2, 1):
        if n < len(words) and " ".join(words[:n]) in _HONORIFIC_PREFIXES:
            remainder = " ".join(words[n:])
            if remainder and remainder in block_norm:
                return True
    return False


def _extract_reply_claims(reply: str) -> list:
    """Candidate specifics a reply might have added beyond the ground
    truth block: quoted strings, 4-digit years, numbers, and multiword
    Title-Case sequences (names/titles) that aren't ordinary vocabulary
    — never scanning the Sources: footer (see _text_before_sources)."""
    scanned = _text_before_sources(reply)
    claims = set(t.strip() for t in _QUOTED_CLAIM_RE.findall(scanned))
    claims.update(_YEAR_RE.findall(scanned))
    claims.update(_NUMBER_CLAIM_RE.findall(scanned))
    claims.update(_extract_titlecase_phrases(scanned))
    return list(claims)


_ABBREV_PERIOD_RE = re.compile(
    r"\b(Mr|Mrs|Ms|Dr|Prof|St|Jr|Sr|vs|etc|No)\.(?=\s)", re.IGNORECASE)


def _split_sentences_abbrev_safe(text: str) -> list:
    """GROUNDING FIXES #4: a naive split on '.!? '+whitespace breaks
    "Mr. Money With The Vibe" into "...\"Mr." | "Money With The Vibe\"
    ...", so ANY unsupported claim elsewhere in that second chunk drops
    the whole thing — including the real, supported "Mr. Money With The
    Vibe" and any other genuine fact riding along in the same
    (wrongly-split) sentence. Common title/abbreviation periods are
    protected with a placeholder before splitting, then restored. ALSO
    splits at a ", and "/", but " clause boundary (comma kept with the
    first clause, conjunction starts the next) — a single compound
    sentence mixing one real and one fabricated clause (the reported
    bug's own shape: "...released 'X' in 2022, and also dropped a
    fabricated single 'Y'...") must be able to lose only the fabricated
    clause, not the whole sentence."""
    protected = _ABBREV_PERIOD_RE.sub(lambda m: m.group(1) + "\x00", text)
    parts = re.split(r"(?<=[.!?])\s+|(?<=,)\s+(?=(?:and|but)\s)", protected)
    return [p.replace("\x00", ".") for p in parts]


def _strip_unsupported_claims(reply: str, block: str) -> tuple:
    """POST-HOC CLAIM STRIP: the enforcement layer — same principle as
    the fabricated-action sanitizers above, applied to facts. Any
    candidate specific absent from the ground truth block gets its
    sentence dropped, logged individually so every removal is
    traceable. Both sides normalized identically (casefold, strip
    periods/commas, collapse whitespace) before comparing, with an
    honorific-prefix fallback for titled names (see _claim_supported)."""
    block_norm = _normalize_claim_text(block)
    n_facts_in_block = len([l for l in block.splitlines() if l.strip()])
    unsupported = [c for c in _extract_reply_claims(reply)
                   if not _claim_supported(_normalize_claim_text(c), block_norm)]
    if not unsupported:
        return reply, 0
    sentences = _split_sentences_abbrev_safe(reply)
    kept, stripped_count = [], 0
    for s in sentences:
        if _SOURCES_LINE_RE.match(s.strip()):
            kept.append(s)
            continue
        s_norm = _normalize_claim_text(s)
        hit = [c for c in unsupported if _normalize_claim_text(c) in s_norm]
        if hit:
            for c in hit:
                print(f"[Kogane] stripped {c!r} (no match in {n_facts_in_block} facts)",
                      flush=True)
                stripped_count += 1
            continue
        kept.append(s)
    result = " ".join(kept).strip()
    if not result:
        result = "I couldn't confirm those specific details — only that: " + (
            block.splitlines()[0].lstrip("- ") if block else "nothing reliable was found.")
    return result, stripped_count


# ── ORCHESTRATOR ────────────────────────────────────────────────────────
def _passes_relevance_floor(entity: str, fetched: list) -> bool:
    """RELEVANCE FLOOR ("noooo" ROUTING ticket): a basic gate right
    before a FRESH retrieval's facts get synthesized — checked against
    each source's raw title/URL/text rather than the EXTRACTED fact
    text (a real fact is windowed to ~40 chars around a year, or a bare
    Title-Case phrase — evidence: a genuine 'Asake is a Nigerian singer
    known for Terminator, released in 2022' fact windows down to just
    '...released in 2022', with 'Asake' itself outside the window, so
    checking the windowed FACT for the entity name produces false
    positives against real profiles constantly). The source's own
    title/URL/text is the more reliable signal: a genuine source
    actually about the entity names it somewhere in one of those three;
    unrelated pages a gibberish/interjection-shaped query (one that
    slipped past _classify_factual_entity) happened to surface
    generally don't. Cheap and deliberately blunt, not a relevance
    score — only runs on a fresh retrieval (a cache hit has no fetched
    sources left to check and was already synthesized successfully
    once before). TODO: replace with real semantic-relevance scoring (a
    cheap reranker comparing each fact against the entity) once
    accuracy here is worth an extra model call."""
    entity_key = re.sub(r"[^a-z0-9]", "", entity.lower())
    if not entity_key:
        return True
    for item in fetched:
        haystack = re.sub(r"[^a-z0-9]", "", (
            (item.get("title") or "") + (item.get("url") or "")
            + (item.get("text") or "")[:500]).lower())
        if entity_key in haystack:
            return True
    return False


def _run_hard_grounding(player_text: str) -> str | None:
    """G1 end-to-end: classify -> cache -> retrieve -> ground truth ->
    constrained synthesis -> claim-strip. Returns the final player-facing
    reply, or None if this message isn't a FACTUAL-ENTITY turn at all
    (the caller then proceeds with the ordinary tool-calling loop)."""
    t0 = _time.time()
    entity = _classify_factual_entity(player_text)
    if entity is None:
        return None
    entity_key = entity.strip().lower()
    _LAST_TURN_FACTS["turn_type"] = "grounding"

    # CORRECTION HANDLING (generalized _pending_clarify slot): remember
    # this as the last active tool + entity so a short "no <other
    # artist>" reply can re-ground the CORRECTED entity instead of
    # falling through to the model as an ordinary new turn — see
    # _match_correction_with_entity and _dispatch's consumption of it.
    global _pending_clarify
    _pending_clarify = {"kind": "correction", "tool": "grounding",
                         "entity": entity, "created_at": datetime.now()}

    force_refresh = bool(_FORCE_REFRESH_RE.search(player_text or ""))
    cached = None if force_refresh else db_get_entity_profile(entity_key)
    cache_status = "miss"
    block = domains = n_facts = n_conflicts = None
    if cached is not None:
        # GROUNDING FIXES (9b): fetched_at is stored via SQLite's own
        # CURRENT_TIMESTAMP, which is UTC — comparing it against
        # datetime.now() (LOCAL time) produced a negative age whenever
        # local time trails UTC (e.g. "age -0.1d" on US Eastern), since
        # a just-saved UTC timestamp reads as "later" than the local
        # clock. Compare UTC to UTC. DEPRECATION FIX: datetime.utcnow()
        # is deprecated in favor of the timezone-aware datetime.now(
        # timezone.utc) — safe here since db_get_entity_profile now
        # attaches tzinfo=timezone.utc to fetched_at too (both aware,
        # comparable; mixing aware/naive raises TypeError).
        age_days = (datetime.now(timezone.utc) - cached["fetched_at"]).total_seconds() / 86400
        if age_days <= ENTITY_TTL_DAYS:
            cache_status = "hit"
            profile = cached["profile"]
            block = profile["block"]
            domains = set(profile["domains"])
            n_facts = profile["n_facts"]
            n_conflicts = profile["n_conflicts"]
            print(f"[Kogane] grounding: cache hit (age {age_days:.1f}d)", flush=True)

    if block is None:
        _etype, fetched = _retrieve_entity_sources(entity)
        candidates = _extract_candidate_facts(fetched)
        plain, hedged, conflicts, domains = _score_ground_truth(candidates)
        block = _render_ground_truth_block(plain, hedged, conflicts)
        n_facts = len(plain) + len(hedged) + len(conflicts)
        n_conflicts = len(conflicts)
        print(f"[Kogane] ground truth: {n_facts} fact(s), {len(domains)} domain(s), "
              f"{n_conflicts} conflict(s)", flush=True)
        if n_facts == 0:
            t_ms = int((_time.time() - t0) * 1000)
            print(f"[Kogane] grounding: entity={entity_key!r} cache={cache_status} "
                  f"domains=0 facts=0 conflicts=0 stripped=0 model=none t={t_ms}ms",
                  flush=True)
            return f"I couldn't find reliable information on {entity}."
        if not _passes_relevance_floor(entity, fetched):
            t_ms = int((_time.time() - t0) * 1000)
            print(f"[Kogane] grounding: entity={entity_key!r} cache={cache_status} "
                  f"relevance floor FAILED (no source title/URL names the "
                  f"entity) — refusing to synthesize t={t_ms}ms", flush=True)
            return f"I couldn't find reliable information on {entity}."
        db_save_entity_profile(
            entity_key,
            {"block": block, "n_facts": n_facts, "n_conflicts": n_conflicts,
             "domains": sorted(domains)},
            sorted(domains))

    reply = _synthesize_grounded_reply(entity, player_text, block, domains, n_facts=n_facts)
    reply, n_stripped = _strip_unsupported_claims(reply, block)
    t_ms = int((_time.time() - t0) * 1000)
    print(f"[Kogane] grounding: entity={entity_key!r} cache={cache_status} "
          f"domains={len(domains)} facts={n_facts} conflicts={n_conflicts} "
          f"stripped={n_stripped} model={_GROUNDING_SYNTH_MODEL} t={t_ms}ms", flush=True)
    return reply

_TOOL_NAME_PREFIX_RE = re.compile(
    r"^\s*(?:web_answers|open_url|create_document|play|compose_email)\s*:\s*",
    re.IGNORECASE)

def strip_tool_name_prefix(text: str) -> str:
    """WEB_ANSWERS LEAK: the model occasionally echoes its own tool-call
    name verbatim as a leading '<tool>: ' prefix on the visible reply
    (evidence: a bubble literally starting 'web_answers: ...') instead
    of clean prose — stripped once, at the very start of the text only
    (never mid-sentence, where a colon is ordinary punctuation)."""
    return _TOOL_NAME_PREFIX_RE.sub("", text, count=1)

# ── DEEP RESEARCH TOOL — bounded multi-search, page-level, cited ────────
# web_answers is ONE search over snippets; research() is a bounded LOOP:
# decompose the question into sub-queries, search each via compound-mini,
# fetch and extract the actual pages (not just snippets), then synthesize
# ONE answer from real page text with [n] citation markers. Every stage
# is hard-capped (searches/fetches/total time) so a bad topic degrades to
# an honest partial result, never a hang.
_RESEARCH_DECOMPOSE_MODEL = CHAT_MODEL
_RESEARCH_SUBQUERY_COUNT = {"normal": 3, "deep": 5}
_RESEARCH_FETCH_CAP = {"normal": 3, "deep": 6}
_RESEARCH_SEARCH_CAP = 8
_RESEARCH_FETCH_TIMEOUT_S = 8
_RESEARCH_PAGE_CHAR_CAP = 6000
_RESEARCH_TOTAL_TIME_BUDGET_S = 60
_RESEARCH_SYNTH_CHAR_CAP = 12000

_DECOMPOSE_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)

def _research_decompose(question: str, n: int) -> list:
    """ONE cheap, strict-JSON model call -> up to n short sub-queries.
    Falls back to [question] on any call/parse failure — research must
    still proceed on the player's own phrasing rather than hard-fail
    over a decompose hiccup.

    GROUNDING FIXES (SEARCH QUOTA): this is a plain chat completion (no
    compound-mini search tool), so — like grounding synthesis — it
    belongs on whichever client CHAT_PROVIDER selects, never hardcoded
    to groq_client. Only the actual compound-mini SEARCH call
    (_compound_search_urls) needs to stay on Groq."""
    queries = []
    try:
        resp = _effective_chat_client().chat.completions.create(
            model=_RESEARCH_DECOMPOSE_MODEL,
            messages=[
                {"role": "system",
                 "content": (f"Return ONLY a JSON array of up to {n} short, distinct "
                             "web-search queries that together would answer the "
                             "question. No prose, no markdown fences, just the array.")},
                {"role": "user", "content": question}],
            max_tokens=200, timeout=GROQ_TIMEOUT_S)
        raw = _DECOMPOSE_JSON_FENCE_RE.sub("", (resp.choices[0].message.content or "").strip())
        parsed = json.loads(raw)
        queries = [str(q).strip() for q in parsed if str(q).strip()][:n]
    except Exception as exc:
        print(f"[Kogane] research decompose failed, falling back to the raw "
              f"question: {_fmt_err(exc)}", flush=True)
    if not queries:
        queries = [question.strip()]
    print(f"[Kogane] research decompose: {queries}", flush=True)
    return queries

# TPM + RPM PACER (STEP 2 / GROUNDING RATE-LIMIT THROTTLE): compound-mini
# search calls are Groq-metered and always stay on groq_client (never
# OpenRouter — compound-mini is Groq-specific) — the eval's live run
# scored 0% recall because 10 entities x 4 sub-queries in quick
# succession blew Groq's 8000 TPM cap before a single page fetch
# succeeded. GROQ_TPM_BUDGET leaves headroom under that cap; every
# search call is paced against a trailing-60s spend log BEFORE it
# fires, using an estimate (compound-mini doesn't report token usage
# up front) rather than firing blind and reacting only to a 429.
# GROQ_RPM_BUDGET (live-discovered): compound-mini ALSO has its own
# separate requests-per-minute cap (confirmed live: "on requests per
# minute (RPM): Limit 30, Used 30") — completely independent of token
# spend, so a run of cheap, fast, low-token searches (e.g. --delay 2 in
# grounding_eval.py) can still 429 even with plenty of TPM headroom
# left. Paced the same way: a trailing-60s request-count log, checked
# alongside the token budget every time, whichever needs the longer
# wait wins.
GROQ_TPM_BUDGET = 7000
GROQ_RPM_BUDGET = 28   # headroom under compound-mini's own 30 RPM cap
_GROQ_TPM_ESTIMATE_TOKENS = 900
_GROUNDING_SEARCH_TPM_RETRY_MAX_WAIT_S = 15.0
_groq_tpm_log: list = []   # [(timestamp, tokens_spent), ...] within the trailing 60s
_groq_rpm_log: list = []   # [timestamp, ...] within the trailing 60s


def _groq_tpm_pace(deadline: float | None = None) -> None:
    """Sleeps (once, at most) until the trailing-60s window has enough
    headroom for another estimated-size search call on BOTH axes — token
    spend (GROQ_TPM_BUDGET) and request count (GROQ_RPM_BUDGET) — called
    BEFORE every compound-mini search, never after. Whichever axis needs
    the longer wait determines the sleep; the other's log still gets
    checked and reported so the log line always names the real reason.

    GROUNDING FIXES (LATENCY BUDGET): `deadline` (an absolute _time.time()
    value) caps how long this will ever sleep — a full ~60s pacer wait
    is worthless if the caller's own time budget doesn't have 60s left
    anyway, and blindly sleeping the full amount was a real contributor
    to turns running 124-136s against a 45s cap. Capped, the caller's
    own _timed_out() check takes over immediately after and returns
    whatever was retrieved so far, honest and partial, rather than
    blocking further."""
    global _groq_tpm_log, _groq_rpm_log
    now = _time.time()
    _groq_tpm_log = [(t, n) for t, n in _groq_tpm_log if now - t < 60]
    _groq_rpm_log = [t for t in _groq_rpm_log if now - t < 60]
    spent = sum(n for _, n in _groq_tpm_log)
    requests_made = len(_groq_rpm_log)

    tpm_wait = rpm_wait = 0.0
    if spent + _GROQ_TPM_ESTIMATE_TOKENS > GROQ_TPM_BUDGET:
        tpm_wait = max(0.0, 60 - (now - _groq_tpm_log[0][0])) + 0.2
    if requests_made + 1 > GROQ_RPM_BUDGET:
        rpm_wait = max(0.0, 60 - (now - _groq_rpm_log[0])) + 0.2
    wait_s = max(tpm_wait, rpm_wait)

    if wait_s > 0:
        reasons = []
        if tpm_wait > 0:
            reasons.append(f"spent {spent}/{GROQ_TPM_BUDGET} TPM")
        if rpm_wait > 0:
            reasons.append(f"{requests_made}/{GROQ_RPM_BUDGET} RPM")
        reason_text = ", ".join(reasons)
        if deadline is not None:
            remaining = max(0.0, deadline - now)
            if wait_s > remaining:
                print(f"[Kogane] pacer: full wait would be {wait_s:.1f}s but only "
                      f"{remaining:.1f}s remain before the grounding deadline — "
                      f"capping it ({reason_text})", flush=True)
                wait_s = remaining
        print(f"[Kogane] pacer: waiting {wait_s:.1f}s ({reason_text})", flush=True)
        _time.sleep(wait_s)
        now = _time.time()
        _groq_tpm_log = [(t, n) for t, n in _groq_tpm_log if now - t < 60]
        _groq_rpm_log = [t for t in _groq_rpm_log if now - t < 60]


def _groq_tpm_record(tokens: int) -> None:
    _groq_tpm_log.append((_time.time(), tokens))


def _groq_rpm_record() -> None:
    _groq_rpm_log.append(_time.time())


# REAL API SHAPE FIX (STEP 2 investigation, live-confirmed): compound-
# mini's executed_tools[].output is a freeform text blob of repeated
# "Title: ...\nURL: ...\nContent: ...\nScore: ..." blocks — never the
# structured search_results dict the old code assumed (see
# _compound_search_urls's own comment on why that silently returned []
# against every real call, throttling aside).
_SEARCH_OUTPUT_ENTRY_RE = re.compile(r"^Title:\s*(.+?)\r?\nURL:\s*(\S+)\s*$", re.MULTILINE)


def _parse_search_output_text(text: str) -> list:
    return [{"url": url.strip(), "title": title.strip()}
            for title, url in _SEARCH_OUTPUT_ENTRY_RE.findall(text or "")]


_tavily_client = None
_tavily_client_attempted = False


def _get_tavily_client():
    """Lazily built + cached on first use — no separate wiring step in
    main()/grounding_eval.py to forget (that exact mistake bit chat_
    client earlier in this project's history). Returns None (permanently
    cached) if tavily-python isn't installed or TAVILY_API_KEY isn't
    set, so _compound_search_urls's fallback kicks in every call rather
    than re-attempting a doomed import/key lookup each time."""
    global _tavily_client, _tavily_client_attempted
    if _tavily_client_attempted:
        return _tavily_client
    _tavily_client_attempted = True
    if TavilyClient is None:
        return None
    api_key = os.getenv("TAVILY_API_KEY", "")
    if not api_key:
        return None
    try:
        _tavily_client = TavilyClient(api_key=api_key)
    except Exception as exc:
        print(f"[Kogane] tavily client init failed: {_fmt_err(exc)}", flush=True)
    return _tavily_client


def _tavily_search_urls(client, query: str) -> list:
    """DECOUPLE SEARCH FROM GROQ: a direct Tavily search — zero Groq
    tokens, no TPM/TPD/RPM pacing needed at all. Same (url, title) shape
    _groq_compound_search_urls returns, so callers never need to know
    which provider actually served a query."""
    try:
        resp = client.search(query, max_results=5)
    except Exception as exc:
        print(f"[Kogane] tavily search failed for {query!r}: {_fmt_err(exc)}", flush=True)
        return []
    results = (resp.get("results") or []) if isinstance(resp, dict) else []
    urls = [{"url": r.get("url") or "", "title": r.get("title") or ""}
            for r in results if r.get("url")]
    print(f"[Kogane] search: tavily (no groq tokens) — {len(urls)} result(s) "
          f"for {query!r}", flush=True)
    return urls


def _compound_search_urls(query: str, deadline: float | None = None) -> list:
    """DISPATCHER: SEARCH_PROVIDER picks Tavily (default, zero Groq
    tokens — see _tavily_search_urls) or Groq's compound-mini (fallback
    when Tavily is unavailable, or SEARCH_PROVIDER='groq' explicitly —
    see _groq_compound_search_urls). Callers (grounding's _retrieve_
    entity_sources, research()'s own fetch loop) never change: same
    (url, title) shape either way, `deadline` only matters on the Groq
    path (Tavily has nothing to pace against)."""
    if SEARCH_PROVIDER == "tavily":
        client = _get_tavily_client()
        if client is not None:
            return _tavily_search_urls(client, query)
        print("[Kogane] search: TAVILY_API_KEY/tavily-python unavailable — "
              "falling back to groq/compound-mini", flush=True)
    return _groq_compound_search_urls(query, deadline)


def _groq_compound_search_urls(query: str, deadline: float | None = None) -> list:
    """Real (url, title) pairs from compound-mini's own server-side
    search step — unlike tool_web_answers (which only needs the final
    synthesized text), research()'s FETCH stage needs actual page URLs.
    Paced against BOTH GROQ_TPM_BUDGET and GROQ_RPM_BUDGET before firing
    (compound-mini has separate token- and request-per-minute caps); a
    TPM 429 with a short wait gets ONE retry via the same helper vision's
    short-TPM-burst fix uses (_maybe_retry_vision_tpm), never a duplicate
    implementation. `deadline` (optional, absolute _time.time() value)
    caps the pacer's own wait — passed by grounding's retrieval, left
    None for research() which has no equivalent hard deadline today."""
    _groq_tpm_pace(deadline)

    def _call():
        # Every actual network attempt is one request against compound-
        # mini's own RPM cap — recorded here so a retry (see below) also
        # counts, not just the initial attempt.
        _groq_rpm_record()
        return groq_client.chat.completions.create(
            model=_WEB_ANSWERS_MODEL,
            messages=[{"role": "user", "content": query}],
            timeout=GROQ_TIMEOUT_S)

    try:
        resp = _call()
    except Exception as exc:
        if _is_rate_limit(exc):
            wait_s, limit_type = _parse_rate_limit(exc)
            retried = _maybe_retry_vision_tpm(
                wait_s, limit_type, _call,
                max_wait_s=_GROUNDING_SEARCH_TPM_RETRY_MAX_WAIT_S,
                label="grounding search")
            if retried is not None:
                resp = retried
            else:
                print(f"[Kogane] research search failed for {query!r}: {_fmt_err(exc)}", flush=True)
                return []
        else:
            print(f"[Kogane] research search failed for {query!r}: {_fmt_err(exc)}", flush=True)
            return []
    _groq_tpm_record(getattr(getattr(resp, "usage", None), "total_tokens", None)
                      or _GROQ_TPM_ESTIMATE_TOKENS)
    urls = []
    try:
        executed_tools = getattr(resp.choices[0].message, "executed_tools", None) or []
        for tool in executed_tools:
            # REAL API SHAPE (confirmed live, STEP 2 investigation): each
            # executed_tools[] entry is a Pydantic ExecutedTool, not a
            # dict — .get() on it raises, silently swallowed by the
            # broad except below, so this loop always returned []
            # against the real API regardless of throttling. Its
            # search_results field is ALSO typically None on real
            # responses; the actual (title, url) data lives in .output,
            # a freeform "Title: ...\nURL: ...\nContent: ...\nScore: ..."
            # text blob per result — parsed by _parse_search_output_text.
            # Both dict-shaped (attr missing -> getattr default) and the
            # real Pydantic object are handled the same way here so the
            # existing dict-fake test fixtures keep working unchanged.
            sr = getattr(tool, "search_results", None)
            if sr is None and isinstance(tool, dict):
                sr = tool.get("search_results")
            if sr is not None:
                results = getattr(sr, "results", None)
                if results is None and isinstance(sr, dict):
                    results = sr.get("results")
                for r in (results or []):
                    url = getattr(r, "url", None)
                    if url is None and isinstance(r, dict):
                        url = r.get("url")
                    title = getattr(r, "title", None)
                    if title is None and isinstance(r, dict):
                        title = r.get("title")
                    if url:
                        urls.append({"url": url, "title": title or ""})
            output_text = getattr(tool, "output", None)
            if output_text is None and isinstance(tool, dict):
                output_text = tool.get("output")
            if output_text:
                urls.extend(_parse_search_output_text(output_text))
    except Exception:
        return []
    return urls

def _dedupe_by_domain_path(items: list) -> list:
    seen = set()
    out = []
    for item in items:
        try:
            parsed = _uparse.urlparse(item["url"])
            key = (parsed.netloc, parsed.path)
        except Exception:
            key = (item.get("url", ""), "")
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out

def _fetch_page_text(url: str) -> str | None:
    """requests + trafilatura.extract, hard-timed and length-capped —
    None on ANY failure (bad status, timeout, no extractable text), never
    fatal to the overall research() run; the caller just skips it and
    logs fetched/skipped counts."""
    if requests is None or trafilatura is None:
        return None
    try:
        resp = requests.get(url, timeout=_RESEARCH_FETCH_TIMEOUT_S,
                             headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
    except Exception as exc:
        print(f"[Kogane] research fetch skipped {url}: {_fmt_err(exc)}", flush=True)
        return None
    try:
        text = trafilatura.extract(resp.text)
    except Exception as exc:
        print(f"[Kogane] research extract skipped {url}: {_fmt_err(exc)}", flush=True)
        return None
    if not text:
        return None
    return text[:_RESEARCH_PAGE_CHAR_CAP]

_DISPLAY_TAG_RE = re.compile(r"\s*\[DISPLAY:(.*)\]\s*$", re.DOTALL)

def _format_display_tag(display_text: str) -> str:
    return f" [DISPLAY:{display_text}]"

def _pop_display_tag(text: str) -> tuple:
    """[DISPLAY:...] carries the compact, player-facing version of a
    tool's result (research()'s answer + a short Sources line) — the
    text BEFORE this tag is what the model itself sees (the fuller
    source/citation material, for its own follow-up synthesis, e.g.
    chaining into create_document). None if no tag is present."""
    m = _DISPLAY_TAG_RE.search(text)
    if not m:
        return text, None
    return _DISPLAY_TAG_RE.sub("", text).rstrip(), m.group(1)

def tool_research(question: str, depth: str = "normal", document_intent: bool = False) -> str:
    depth = depth if depth in _RESEARCH_SUBQUERY_COUNT else "normal"
    n_sub = _RESEARCH_SUBQUERY_COUNT[depth]
    n_fetch = _RESEARCH_FETCH_CAP[depth]
    t0 = _time.time()
    def _timed_out():
        return (_time.time() - t0) > _RESEARCH_TOTAL_TIME_BUDGET_S

    sub_queries = _research_decompose(question, n_sub)
    all_urls = []
    searches_done = 0
    for q in sub_queries:
        if searches_done >= _RESEARCH_SEARCH_CAP or _timed_out():
            break
        all_urls.extend(_compound_search_urls(q))
        searches_done += 1
    deduped = _dedupe_by_domain_path(all_urls)
    print(f"[Kogane] research: {searches_done} search(es) run, {len(deduped)} unique "
          f"URL(s) found", flush=True)

    fetched, skipped = [], 0
    for item in deduped:
        if len(fetched) >= n_fetch or _timed_out():
            break
        text = _fetch_page_text(item["url"])
        if text:
            fetched.append({"url": item["url"], "title": item.get("title", ""), "text": text})
        else:
            skipped += 1
    partial = _timed_out()
    print(f"[Kogane] research: fetched {len(fetched)}, skipped {skipped}"
          + (" — PARTIAL (time budget reached)" if partial else ""), flush=True)
    _LAST_TURN_FACTS["turn_type"] = "research"
    _LAST_TURN_FACTS["research_searches"] = searches_done
    _LAST_TURN_FACTS["research_fetches"] = len(fetched)

    if not fetched:
        print("[Kogane] research: no usable fetches — honest empty result", flush=True)
        honest = "I couldn't confirm that from what I found."
        return ("Research ran but no pages could be fetched for this topic — tell the "
                "player plainly you couldn't confirm it. NEVER fill in an answer from "
                "memory instead." + _format_display_tag(honest))

    sources_block = "\n\n".join(
        f"[{i + 1}] {it['title']} ({it['url']}):\n{it['text']}"
        for i, it in enumerate(fetched))[:_RESEARCH_SYNTH_CHAR_CAP]
    try:
        # GROUNDING FOLLOW-UPS #3: a plain chat completion (no compound-
        # mini tool), so — like grounding synthesis and query decompose
        # — it belongs on whichever client CHAT_PROVIDER selects, never
        # hardcoded to groq_client. The SEARCH stage above already moved
        # to Tavily by default; this was the last piece of tool_research
        # still spending Groq quota on every call.
        resp = _effective_chat_client().chat.completions.create(
            model=CHAT_MODEL,
            messages=[
                {"role": "system",
                 "content": ("Answer the question using ONLY the numbered sources "
                             "below. Cite claims inline with [n] markers matching the "
                             "source numbers. Mark any real uncertainty plainly. Never "
                             "state anything the sources don't support.")},
                {"role": "user", "content": f"Question: {question}\n\nSources:\n{sources_block}"}],
            max_tokens=900, timeout=GROQ_TIMEOUT_S)
        answer = (resp.choices[0].message.content or "").strip()
    except Exception as exc:
        print(f"[Kogane] research synthesis failed: {_fmt_err(exc)}", flush=True)
        fallback = "I found some sources but couldn't finish synthesizing an answer — want me to try again?"
        return ("Research fetched real sources but the synthesis call failed — tell "
                "the player the research is incomplete, never invent an answer instead."
                + _format_display_tag(fallback))

    domains = []
    for it in fetched:
        d = _uparse.urlparse(it["url"]).netloc.replace("www.", "")
        if d and d not in domains:
            domains.append(d)
    partial_note = " (partial — time budget reached)" if partial else ""
    display_text = f"{answer}\n\nSources: {', '.join(domains)}{partial_note}"
    source_list = "\n".join(f"[{i + 1}] {it['url']}" for i, it in enumerate(fetched))
    model_facing = f"{answer}\n\nSOURCES (for citation only, not player-facing verbatim):\n{source_list}{partial_note}"
    # DOCUMENT INTENT NOT DROPPED (ticket 9): the player's message was ALSO
    # document-shaped and real material was found — instruct create_document
    # NOW, in this same turn, with the same markdown convention every other
    # doc uses ('# heading' / '## heading' / '- item' / '1. item'), ending
    # with a '## Sources' section — never silently drop the document ask.
    # Only reachable here (fetched is non-empty) — the empty-result branch
    # above returns before this, so a nonsense topic never gets a
    # create_document instruction (and thus never an empty/fabricated file).
    if document_intent:
        source_lines = "\n".join(f"- {d}: {it['url']}" for d, it in zip(domains, fetched))
        model_facing += (
            "\n\nThe player also asked for a document — call create_document NOW, "
            "in this same turn, with content structured as: a '# ' title, '## ' "
            "section headings, plain-paragraph or '- '/'1. ' body content drawn "
            "from the answer above, ending with a '## Sources' section listing:\n"
            + source_lines
            + "\nOnly AFTER create_document confirms the file exists, tell the "
              "player exactly: \"Researched " + question + " across "
            + str(len(fetched)) + " source(s) and wrote <filename>.\" (with the "
              "real filename create_document used) — never claim this before "
              "create_document's own result confirms it.")
    return model_facing + _format_display_tag(display_text)

def tool_read_clipboard() -> str:
    if pyperclip is None:
        return "Clipboard reading unavailable — run: pip install pyperclip"
    try:
        text = (pyperclip.paste() or "").strip()
    except Exception as exc:
        return f"Could not read clipboard: {_fmt_err(exc)}"
    if not text:
        return "The clipboard is empty (or contains a non-text item like an image)."
    if len(text) > 6000:
        text = text[:6000] + "\n[…truncated…]"
    return f"Clipboard contents:\n{text}"

# No distinct physical PLAY / PAUSE media key exists (Windows only exposes
# one PLAY_PAUSE toggle) — both "play" and "pause" fall back to the same
# key. Only the Spotify Web API path (tried first, see tool_media_control)
# can act on play/pause deterministically rather than toggling blind.
_MEDIA_KEYS = {
    "play":        "play/pause media",
    "pause":       "play/pause media",
    "next":        "next track",
    "previous":    "previous track",
    "volume_up":   "volume up",
    "volume_down": "volume down",
    "mute":        "volume mute",
    "unmute":      "volume mute",   # Windows exposes one mute TOGGLE key
}

def tool_media_control(action: str) -> str:
    # Web-API path first (works regardless of which app has focus, and acts
    # on the specific action rather than toggling) — but only with a token
    # that ALREADY exists; media_control must never be the thing that pops
    # the Spotify consent browser, only play_music.
    token = _spotify_user_token_silent()
    if token:
        try:
            result = _spotify_media_action(action, token)
            if result is not None:
                print(f"[Kogane] media_control '{action}' -> Spotify Web API path", flush=True)
                return f"{_OK_PREFIX}{result}"
        except Exception as exc:
            print(f"[Kogane] spotify {action} failed: exception {_fmt_err(exc)}", flush=True)
        # A token exists but the whole call — including _spotify_player_call's
        # 401/404 recovery — still failed (already logged there). Don't
        # silently fall back to a blind media-key press: the diagnosed
        # causes (expired token, stale device) mean the key is equally
        # unreliable, and a false "it worked" is worse than an honest ask.
        return f"{action} failed — say 'reconnect spotify' to re-link."
    no_token_reason = " (no Spotify token)"
    if keyboard is None:
        return "Media control unavailable on this system."
    key = _MEDIA_KEYS.get(action)
    if key is None:
        return f"Unknown media action '{action}'. Valid: {', '.join(_MEDIA_KEYS)}."
    try:
        keyboard.send(key)
        print(f"[Kogane] media_control '{action}' -> media key path{no_token_reason}", flush=True)
        return f"{_OK_PREFIX}Media key pressed: {action.replace('_', '/')}."
    except Exception as exc:
        return f"Media key failed: {_fmt_err(exc)}"

# Bare, whole-message media commands the player types directly (not routed
# through the model at all — see _dispatch_media_fastpath). Anything that
# isn't an exact match (e.g. "next play the news", "play dupe by asake",
# "play burna boy") falls through to _match_play_music_fastpath below, or
# from there to the model as usual — "play <object>" must reach
# play_music (via one fast path or the other), never this one.

# REVERSE IMAGE SEARCH FOR "WHO IS THIS": "who is this/he/she", "what is
# this", "identify this", "find the source" while a capture is held —
# runs INSTEAD of a vision call, not after one (see _classify_
# vision_followup / _dispatch_identify_capture_fastpath). Deliberately
# tight (whole-message match, like _MEDIA_FASTPATH above) so it only
# fires on the genuine trigger phrases, never an unrelated vision
# follow-up question that happens to start similarly.
#
# This matcher is PHRASING-ONLY on purpose — it says nothing about
# whether a capture is actually held. IDENTIFY-CAPTURE OVERREACH ticket:
# that check belongs at the dispatch call site (self._last_vision_b64 is
# not None), never here — a bare "whos he" with no capture held must
# still fall through to context resolution/grounding, and folding the
# capture check into this regex would make that untestable in isolation.
_IDENTIFY_CAPTURE_FASTPATH_RE = re.compile(
    r"^(who'?s?\s+(?:is\s+)?(?:this|he|she|they)|what'?s?\s+(?:is\s+)?this|"
    r"identify\s+this|find\s+the\s+source)[?.!]?$", re.IGNORECASE)

def _match_identify_capture_fastpath(text: str) -> bool:
    return bool(_IDENTIFY_CAPTURE_FASTPATH_RE.match(text.strip()))

_MEDIA_FASTPATH = [
    (re.compile(r"^(next|skip)(\s+(song|track))?[.!]?$", re.IGNORECASE), "next"),
    (re.compile(r"^(previous|back|last|previous\s+song|go\s+back)[.!]?$", re.IGNORECASE), "previous"),
    (re.compile(r"^(pause|stop|pause\s+music|pause\s+it)[.!]?$", re.IGNORECASE), "pause"),
    (re.compile(r"^(play|resume|continue|unpause|play\s+music)[.!]?$", re.IGNORECASE), "play"),
    (re.compile(r"^(volume\s+up|louder)[.!]?$", re.IGNORECASE), "volume_up"),
    (re.compile(r"^(volume\s+down|quieter)[.!]?$", re.IGNORECASE), "volume_down"),
    (re.compile(r"^mute[.!]?$", re.IGNORECASE), "mute"),
    (re.compile(r"^unmute[.!]?$", re.IGNORECASE), "unmute"),
]

def _match_media_fastpath(text: str) -> str | None:
    stripped = text.strip()
    for pattern, action in _MEDIA_FASTPATH:
        if pattern.match(stripped):
            return action
    return None

# "play <query>" — deterministic enough to skip the model entirely and go
# straight to play_music (kind='track', the same default the model itself
# reaches for on an equally bare request). Deliberately conservative: a
# question mark or more than 6 words signals the player wants something
# less literal (disambiguation, a longer description) — let the model
# handle those as before. Checked AFTER _match_media_fastpath so "play
# music"/"play" (resume-playback intent) are never shadowed by this.
_PLAY_MUSIC_FASTPATH_RE = re.compile(r"^play\s+(.+)$", re.IGNORECASE)
# YOUTUBE PLAY-VIDEO ticket, FIX B: an explicit platform/media-shape word
# always wins over the play_music default — "video", "youtube", "watch",
# "clip" (any form) mean the player wants play_video, never Spotify.
# Checked by _match_play_music_fastpath itself (not just ordering in the
# router below) so the exclusion holds regardless of call site.
_VIDEO_SIGNAL_RE = re.compile(r"\b(?:videos?|youtube|watch|clips?)\b", re.IGNORECASE)

def _match_play_music_fastpath(text: str) -> str | None:
    stripped = text.strip()
    if "?" in stripped or len(stripped.split()) > 6:
        return None
    m = _PLAY_MUSIC_FASTPATH_RE.match(stripped)
    if not m:
        return None
    query = m.group(1).strip().rstrip(".!")
    if query and _VIDEO_SIGNAL_RE.search(query):
        return None
    return query or None

# "play <query with a video signal word>" — the reported bug: "play a
# video" and "play the video" both used to fall through to the play_music
# fastpath above (any non-empty query matched, no disambiguation at all)
# and started Spotify. Checked separately from _match_play_music_fastpath
# so both stay simple; a leading filler phrase ("a video about", "the
# youtube video on") and a trailing "on youtube" are stripped so the
# actual search term submitted is clean — mirrors _strip_query_filler's
# own reasoning for site-search queries.
_PLAY_VIDEO_LEAD_FILLER_RE = re.compile(
    r"^(?:a|an|the)\s+(?:youtube\s+)?(?:video|clip)\s+(?:about|on|of|for)\s+",
    re.IGNORECASE)
_PLAY_VIDEO_TRAILING_PLATFORM_RE = re.compile(r"\s+on\s+youtube$", re.IGNORECASE)

def _match_play_video_fastpath(text: str) -> str | None:
    stripped = text.strip()
    if "?" in stripped or len(stripped.split()) > 10:
        return None
    m = _PLAY_MUSIC_FASTPATH_RE.match(stripped)
    if not m:
        return None
    rest = m.group(1).strip().rstrip(".!")
    if not rest or not _VIDEO_SIGNAL_RE.search(rest):
        return None
    query = _PLAY_VIDEO_TRAILING_PLATFORM_RE.sub("", rest)
    query = _PLAY_VIDEO_LEAD_FILLER_RE.sub("", query).strip()
    # Bare "play a video"/"play the video" with no resolvable subject —
    # nothing to search yet (the video's subject may need to come from
    # conversation context, e.g. what was just discussed). Let the model
    # handle it rather than searching a literal "a video"/"the video".
    if not query or _is_generic_query(query):
        return None
    return query

# TOOL COUNT REDUCTION ticket, FIX A: the single "play" tool schema never
# lets the model choose Spotify vs YouTube itself — this is the ONE place
# that decides, reusing the same _VIDEO_SIGNAL_RE the fast paths above
# already trust, checked against the player's own ORIGINAL message (never
# the model's extracted query, which may already have the video/youtube
# word stripped out of it by the time it reaches the tool call). An
# explicit platform argument is honoured when the model provides one —
# an escape hatch for context the regex can't see — but is never
# required; bare "play X" keeps defaulting to Spotify, same as today.
# COMPOUND TURNS: "play a burna boy song on my spotify and then also open
# up a kendrick lamar music video on youtube" carries a video signal in
# the WHOLE message, so a whole-message check would send the Spotify
# half to YouTube too. With a query, the signal is read from the ONE
# clause (structural split, _split_compound_clauses) whose words overlap
# that query most. No clause overlaps, or a tie: fall back to the whole
# message, exactly the pre-split behavior (rule 12).
def _play_clause_for_query(user_message: str, query: str) -> str:
    clauses = _split_compound_clauses(user_message or "")
    q_words = {w for w in re.findall(r"\w+", (query or "").lower()) if len(w) >= 3}
    if len(clauses) < 2 or not q_words:
        return user_message or ""
    scored = sorted(((len(q_words & set(re.findall(r"\w+", c.lower()))), c)
                     for c in clauses), key=lambda t: t[0], reverse=True)
    if scored[0][0] == 0 or scored[0][0] == scored[1][0]:
        return user_message or ""
    return scored[0][1]

def _resolve_play_platform(platform_arg: str, user_message: str,
                           query: str = "") -> str:
    platform_arg = (platform_arg or "").strip().lower()
    if platform_arg in ("spotify", "youtube"):
        return platform_arg
    if _VIDEO_SIGNAL_RE.search(_play_clause_for_query(user_message, query)):
        return "youtube"
    return "spotify"

# RETARGET STATE (FIX B item 4): a single last-play-query slot, narrow
# and deliberately separate from the general PendingIntent system
# (pending_queue.md item 2, not yet built) — just enough to let a bare
# "on youtube" follow-up retarget the LAST thing asked to play onto
# YouTube, instead of being read as a brand-new, subject-less request.
# Expires after a short window so a stale "on youtube" doesn't resurrect
# an old query days later.
_LAST_PLAY_QUERY: str | None = None
_LAST_PLAY_QUERY_AT: datetime | None = None
_LAST_PLAY_RETARGET_WINDOW_S = 900  # 15 minutes

def _remember_play_query(query: str) -> None:
    global _LAST_PLAY_QUERY, _LAST_PLAY_QUERY_AT
    q = (query or "").strip()
    if q and not _is_generic_query(q):
        _LAST_PLAY_QUERY, _LAST_PLAY_QUERY_AT = q, datetime.now()

_RETARGET_YOUTUBE_RE = re.compile(
    r"^(?:on\s+youtube|watch\s+(?:it|that)\s+on\s+youtube|"
    r"(?:play|open|watch)\s+(?:it|that)\s+on\s+youtube)[.!]?$", re.IGNORECASE)

def _match_retarget_youtube_fastpath(text: str) -> str | None:
    """Bare 'on youtube' (or 'watch it on youtube') right after a play
    request retargets the LAST thing asked to play onto YouTube instead
    of being read as a new, empty request — the reported bug's own
    follow-up failure ('play a video' after the first turn routed to
    Spotify)."""
    if not _RETARGET_YOUTUBE_RE.match(text.strip()):
        return None
    if _LAST_PLAY_QUERY is None or _LAST_PLAY_QUERY_AT is None:
        return None
    if (datetime.now() - _LAST_PLAY_QUERY_AT).total_seconds() > _LAST_PLAY_RETARGET_WINDOW_S:
        return None
    return _LAST_PLAY_QUERY

# ── SITE SEARCH — act, don't offer ──────────────────────────────────────
# An explicit "open/search <site> for <query>" is a clear enough form to
# route straight to the site's own search results page — no model round
# needed, and no risk of the model hallucinating a dead product URL from
# a snippet (the reported bug: /dp/B0C6F3N9L4 -> Amazon 404).
SEARCH_URLS = {
    "amazon":      "https://www.amazon.com/s?k={q}",
    "youtube":     "https://www.youtube.com/results?search_query={q}",
    "google":      "https://www.google.com/search?q={q}",
    "crunchyroll": "https://www.crunchyroll.com/search?q={q}",
    "spotify":     "https://open.spotify.com/search/{q}",
    "wikipedia":   "https://en.wikipedia.org/w/index.php?search={q}",
}
_SEARCH_SITE_ALIASES = {
    "amazon": "amazon", "amazon.com": "amazon",
    "youtube": "youtube", "youtube.com": "youtube", "yt": "youtube",
    "google": "google", "google.com": "google",
    "crunchyroll": "crunchyroll", "crunchyroll.com": "crunchyroll",
    "spotify": "spotify", "spotify web": "spotify", "open spotify": "spotify",
    "wikipedia": "wikipedia", "wikipedia.org": "wikipedia", "wiki": "wikipedia",
}
_SEARCH_SITE_LABELS = {
    "amazon": "Amazon", "youtube": "YouTube", "google": "Google",
    "crunchyroll": "Crunchyroll", "spotify": "Spotify", "wikipedia": "Wikipedia",
}
_SITE_ALT_RE = "|".join(re.escape(k) for k in
                         sorted(_SEARCH_SITE_ALIASES, key=len, reverse=True))
_SITE_SEARCH_PATTERNS = [
    re.compile(rf"^(?:open|go\s+to)\s+(?P<site>{_SITE_ALT_RE})\s+and\s+"
               rf"(?:search|look\s+up)(?:\s+for)?\s+(?P<query>.+)$", re.IGNORECASE),
    re.compile(rf"^search\s+(?:for\s+)?(?P<query>.+?)\s+(?:on|in)\s+"
               rf"(?P<site>{_SITE_ALT_RE})$", re.IGNORECASE),
    re.compile(rf"^search\s+(?P<site>{_SITE_ALT_RE})\s+for\s+(?P<query>.+)$", re.IGNORECASE),
    re.compile(rf"^look\s+up\s+(?P<query>.+?)\s+(?:on|in)\s+"
               rf"(?P<site>{_SITE_ALT_RE})$", re.IGNORECASE),
    # "search [for] QUERY SITE [video/song/...]" — site named right after
    # the query with NO on/in connector, optionally followed by a single
    # trailing media-category word (the reported bug: "search for
    # kendrick lamars youtube video" matched none of the four patterns
    # above and fell through to the model, which opened the YouTube
    # homepage instead of search results).
    re.compile(rf"^search\s+(?:for\s+)?(?P<query>.+?)\s+(?P<site>{_SITE_ALT_RE})"
               rf"(?:\s+(?:video|videos|song|songs|music|clip|clips|movie|movies))?$",
               re.IGNORECASE),
    # "open QUERY on/in SITE" — same "<q> on <site>" shape as the
    # search/look-up forms above, launched with "open" instead.
    re.compile(rf"^open\s+(?P<query>.+?)\s+(?:on|in)\s+"
               rf"(?P<site>{_SITE_ALT_RE})$", re.IGNORECASE),
]
# A media-category word can end up stuck to the extracted query regardless
# of which pattern above matched ("... kendrick lamars youtube video" ->
# query "kendrick lamars video" if "video" trails the SITE rather than
# leading it, "... kendrick lamar song youtube" -> query "kendrick lamar
# song") — stripped as one final pass so the actual search term submitted
# to the site is clean. Deliberately narrower than _GENERIC_QUERY_STOPWORDS
# (no "a"/"an"/"the"/"some"/"any"): those can be genuine query content
# ("the weeknd", "a nightmare on elm street") and must never be trimmed.
_QUERY_TRAILING_FILLER_RE = re.compile(
    r"\s+(?:video|videos|song|songs|music|clip|clips|movie|movies)$", re.IGNORECASE)

def _strip_query_filler(query: str) -> str:
    prev = None
    while prev != query:
        prev = query
        stripped = _QUERY_TRAILING_FILLER_RE.sub("", query).strip()
        query = stripped or query   # never strip down to nothing
    return query
# Broader catch-all: "search (a|an|the|some|any)? <site> <trailing>?" —
# e.g. "search a youtube music video", "search youtube", "search some
# crunchyroll anime". Checked AFTER the patterns above (never shadows
# the clean "search SITE for QUERY" form) — matches site-search INTENT
# even when there's no clean query, so _match_site_search_fastpath can
# route it to a clarify instead of letting the model reinterpret
# "<site> <content-word>" as a different service (the reported bug:
# "search a youtube music video" opening YouTube Music).
_SITE_SEARCH_BROAD_RE = re.compile(
    rf"^search\s+(?:a\s+|an\s+|the\s+|some\s+|any\s+)?"
    rf"(?P<site>{_SITE_ALT_RE})(?:\s+(?P<query>.+))?$", re.IGNORECASE)
# Trailing words that describe a MEDIA CATEGORY, not a specific search
# term — "search a youtube music video" has a site (youtube) but no
# actual query, just filler describing what kind of thing is wanted.
_GENERIC_QUERY_STOPWORDS = {
    "a", "an", "the", "some", "any", "something", "anything",
    "video", "videos", "song", "songs", "music", "clip", "clips",
    "movie", "movies", "content", "stuff", "thing", "things",
}

def _is_generic_query(query: str) -> bool:
    words = re.findall(r"[a-z']+", query.lower())
    return bool(words) and all(w in _GENERIC_QUERY_STOPWORDS for w in words)

def _match_site_search_fastpath(text: str):
    """Returns (site_key, query) on a clear 'open/search a known site for
    X' form with a genuine, specific query; (site_key, None) when a site
    was clearly named but no genuine query could be extracted (bare
    "search youtube", or "search a youtube music video" where "music
    video" is generic filler, not a search term) — the caller routes
    THIS case to a clarify, never a guessed destination. None when no
    site-search intent is present at all (question phrasing, no known
    site named) — falls through to web_answers/the model unchanged."""
    stripped = text.strip().rstrip(".!")
    if "?" in stripped:
        return None
    for pattern in _SITE_SEARCH_PATTERNS:
        m = pattern.match(stripped)
        if not m:
            continue
        site_key = _SEARCH_SITE_ALIASES.get(m.group("site").lower())
        query = _strip_query_filler(m.group("query").strip().rstrip(".!"))
        if site_key and query:
            return site_key, query
    m = _SITE_SEARCH_BROAD_RE.match(stripped)
    if m:
        site_key = _SEARCH_SITE_ALIASES.get(m.group("site").lower())
        if site_key:
            raw_query = _strip_query_filler((m.group("query") or "").strip().rstrip(".!"))
            if raw_query and not _is_generic_query(raw_query):
                return site_key, raw_query
            return site_key, None
    return None

def _build_site_search_url(site_key: str, query: str) -> str:
    return SEARCH_URLS[site_key].format(q=quote_plus(query))

def _site_homepage_url(site_key: str) -> str:
    """Plain scheme+domain, derived from SEARCH_URLS itself (no second
    dict to fall out of sync) — the FIX B degrade target for
    site_search's own "search for what?" ask once the per-conversation
    clarify budget is spent: no query to guess, so open the site itself
    rather than ask a third time (pending_queue item 0's unbudgeted-ask
    gap, closed the same way compose_email's own budget exhaustion
    already degrades to a sensible action instead of re-asking)."""
    parsed = _uparse.urlparse(SEARCH_URLS[site_key])
    return f"{parsed.scheme}://{parsed.netloc}"

# ── LATEST VIDEO — act, don't offer ─────────────────────────────────────
# The reported bug: "open ksi's most recent youtube video" matched the
# system prompt's general "YouTube channels are youtube.com/@<name>"
# guidance and opened the channel HOMEPAGE, never the actual latest video.
# A specific video URL can only come from a real video ID — hallucinating
# one from a web_answers snippet is the exact class of bug the Amazon
# ASIN guard exists to prevent (_model_hallucinated_amazon_asin), so
# there is no honest way to open "the" latest video directly. Opening the
# channel's own /videos tab (newest-first by default) and saying exactly
# that — never claiming a specific video was found — is the honest
# fallback: zero model round-trip, zero invented video ID.
_LATEST_VIDEO_RECENCY = r"(?:most\s+recent|latest|newest)"
# A leading question stem ("what's [the] latest video from X") must never
# leak into the captured name — "what's" alone would otherwise get eaten
# by the name group itself (its own char class allows apostrophes), which
# is exactly how "what's KSI's latest video?" used to capture the name as
# "what's KSI" instead of "KSI". Matched as its own alternative (not just
# absorbed by the name group) so it's consumed BEFORE name-capture starts.
_LATEST_VIDEO_LEAD_IN = r"(?:open|watch|play|show\s+me|pull\s+up|check|what'?s(?:\s+the)?)"
_LATEST_VIDEO_PATTERNS = [
    # "<name>'s (most recent|latest|newest) [youtube] video [on youtube]"
    re.compile(rf"^(?:{_LATEST_VIDEO_LEAD_IN}\s+)?"
               rf"(?P<name>[A-Za-z0-9][\w' .-]*?)(?:'s|s')\s+"
               rf"{_LATEST_VIDEO_RECENCY}\s+(?:youtube\s+)?video"
               rf"(?:\s+on\s+youtube)?\s*[?.!]*$", re.IGNORECASE),
    # "(most recent|latest|newest) video (by|from) <name> [on youtube]"
    re.compile(rf"^(?:{_LATEST_VIDEO_LEAD_IN}\s+)?"
               rf"{_LATEST_VIDEO_RECENCY}\s+(?:youtube\s+)?video\s+"
               rf"(?:by|from)\s+(?P<name>[\w' .-]+?)"
               rf"(?:\s+on\s+youtube)?\s*[?.!]*$", re.IGNORECASE),
]

def _match_latest_video_fastpath(text: str) -> str | None:
    """Returns the channel name on a clear 'most recent/latest/newest
    video (by|from) <name>' request, None otherwise."""
    stripped = text.strip()
    for pattern in _LATEST_VIDEO_PATTERNS:
        m = pattern.match(stripped)
        if m:
            name = m.group("name").strip().rstrip(".!")
            if name:
                return name
    return None

def tool_open_latest_video(name: str) -> str:
    """Opens <channel>/videos (newest-first) — see _LATEST_VIDEO_PATTERNS
    above for why this never guesses a specific video URL."""
    handle = re.sub(r"[^A-Za-z0-9]", "", name)
    if not handle:
        return "Whose latest video do you want?"
    url = f"https://www.youtube.com/@{handle}/videos"
    before = _snapshot_state()
    try:
        webbrowser.open(url)
    except Exception as exc:
        return f"Could not open the browser: {_fmt_err(exc)}"
    tag = _format_verify_tag("open_url", None, None, before)
    return (f"{_OK_PREFIX}Opened {name}'s videos, newest first — top one is "
            f"the latest." + tag)

# ── MAKE-A-NOTE FASTPATH: notes must never route to open_app('notepad')
# — Kogane cannot type into another app's window, so that used to
# report a FALSE "Opened notepad." success with nothing ever written
# (the reported bug: "make a note on notepad to my buisness to keep
# track" asked for content, researched what "business note" meant, then
# opened an empty Notepad and claimed success). A note request always
# goes through create_document(doc_type=txt) instead: Kogane writes
# real content, saves it, and opens the FILE, not an empty app.
# CONTENT: use it verbatim if the player supplied it via an explicit
# marker ("that says"/"saying"/":"); otherwise the phrase names a TOPIC
# only, and gets a short starter template (headings the player can fill
# in) — never research what the phrase means, never ask first.
_MAKE_NOTE_LEAD_RE = re.compile(
    r"^(?:make|take|write|jot\s+down|create)\s+a\s+note\b"
    r"(?:\s+(?:on|in)\s+notepad\b)?", re.IGNORECASE)
# COMPOUND-COMMAND CASE (COMPOUND COMMANDS DROPPED BY SHORT-CIRCUIT
# ticket): "open my notepad and add my details" must never reach
# open_app at all — Kogane can't type into another app's window, so the
# whole compound request routes straight through this SAME note fastpath
# as the plain "make a note" phrasing above, never a bare open_app whose
# "add" half then has nowhere real to go.
_OPEN_NOTEPAD_LEAD_RE = re.compile(
    r"^open\s+(?:my|the)?\s*notepad\s+(?:and|then)\s+"
    r"(?:add|write|put(?:\s+down)?|include|jot\s+down|note\s+down)\b",
    re.IGNORECASE)
# TYPED FACTS ticket: "write/put my details in/to a note" names the
# object (my details) BEFORE "a note", so neither lead pattern above
# matches it — caught here as its own phrasing, forced straight to
# topic="my details" so _dispatch_make_note_fastpath's "my details"
# special-case (real identity+preference facts, not a blank starter)
# fires without needing a generic rest-parse.
_WRITE_DETAILS_LEAD_RE = re.compile(
    r"^(?:write|put|note\s+down|jot\s+down)\s+my\s+details\s+"
    r"(?:in|into|to)\s+(?:a\s+)?note\b", re.IGNORECASE)
_MAKE_NOTE_CONTENT_RE = re.compile(
    r"^\s*(?:that\s+says|saying|:)\s*(?P<content>.+)$", re.IGNORECASE)
_MAKE_NOTE_TOPIC_RE = re.compile(
    r"^\s*(?:about|on|to|for)\s+(?P<topic>.+)$", re.IGNORECASE)
_NOTE_FILENAME_LEAD_RE = re.compile(r"^(?:my|a|an|the)\s+", re.IGNORECASE)
# "MY DETAILS"/"ABOUT ME" resolution (TYPED FACTS ticket item 2): a note
# topic that normalizes to one of these gets REAL identity+preference
# facts as content, never the blank starter template.
_MY_DETAILS_TOPIC_RE = re.compile(
    r"^(?:my\s+details|about\s+me|who\s+i\s+am|who\s+am\s+i)$", re.IGNORECASE)


def _match_make_note_fastpath(text: str):
    """Returns ('content', text), ('topic', text), or ('bare', '') on a
    clear note-taking request; None if this isn't one at all. A
    connector-less remainder ("make a note my meds") still counts as a
    topic — safer to use the leftover text as the note's subject than
    to bail and fall through to the model's own (unreliable) routing."""
    stripped = (text or "").strip().rstrip(".!")
    if _WRITE_DETAILS_LEAD_RE.match(stripped):
        return ("topic", "my details")
    m = _MAKE_NOTE_LEAD_RE.match(stripped) or _OPEN_NOTEPAD_LEAD_RE.match(stripped)
    if not m:
        return None
    rest = stripped[m.end():].strip()
    if not rest:
        return ("bare", "")
    cm = _MAKE_NOTE_CONTENT_RE.match(rest)
    if cm:
        content = cm.group("content").strip()
        return ("content", content) if content else ("bare", "")
    tm = _MAKE_NOTE_TOPIC_RE.match(rest)
    if tm:
        topic = tm.group("topic").strip()
        return ("topic", topic) if topic else ("bare", "")
    return ("topic", rest)


def _note_filename_stem(topic: str) -> str:
    """A readable filename derived from the topic phrase — 'my business
    to keep track' -> 'business-to-keep-track-notes' (leading possessive
    filler stripped, capped at 5 words so a rambling phrase doesn't
    produce an unwieldy name; _safe_doc_filename applies its own
    sanitization/length cap on top of this)."""
    stripped = _NOTE_FILENAME_LEAD_RE.sub("", (topic or "").strip())
    words = re.findall(r"[A-Za-z0-9']+", stripped)[:5]
    return ("-".join(w.lower() for w in words) + "-notes") if words else "note"


def _starter_note_content(topic: str) -> str:
    """A short, useful starter note for a NAMED topic — headings the
    player can fill in, never a researched essay on what the phrase
    means (the reported bug's second failure mode)."""
    title = (topic or "").strip().rstrip(".!")
    title = (title[:1].upper() + title[1:]) if title else "Note"
    return (f"# {title}\n\n"
            f"## Overview\n- \n\n"
            f"## Details\n- \n\n"
            f"## To-do\n- \n")

def _details_note_content() -> str:
    """TYPED FACTS ticket: "my details"/"about me" gets REAL identity +
    preference facts (identity first), never events/tasks/transient
    state — db_list_facts_for_details already excludes everything else
    categorically, so no dentist appointment or one-off task can leak
    in here regardless of staleness."""
    facts = db_list_facts_for_details()
    if not facts:
        return "# My Details\n\nNothing remembered yet — tell me about yourself and I'll add it here.\n"
    lines = "\n".join(f"- {f}" for f in facts)
    return f"# My Details\n\n{lines}\n"

# ── FACT REVIEW ("what do you know about me" / "forget fact <n>") ──────
# TYPED FACTS ticket item 5: this is how a leftover test artifact like
# "Name: D" gets found and removed without DB surgery — the one view
# that shows EVERY fact (db_list_facts_grouped, unfiltered, including
# stale events marked "(past)"), numbered so a follow-up "forget fact
# <n>" can remove one by that same number.
_ABOUT_ME_RE = re.compile(
    r"^(?:what\s+do\s+you\s+know\s+about\s+me|"
    r"tell\s+me\s+what\s+you\s+know\s+about\s+me)[.?!]*$", re.IGNORECASE)
_FORGET_FACT_INDEX_RE = re.compile(
    r"^forget\s+fact\s+(?:number\s+)?(\d+)[.?!]*$", re.IGNORECASE)
_FACT_KIND_LABELS = {
    "identity": "Identity", "preference": "Preferences",
    "event": "Events", "task": "Tasks", "transient": "Other",
}
# Single-slot state, same pattern as _pending_clarify: the review's
# displayed order is exactly what "forget fact <n>" indexes into, valid
# only until the next review is shown (a stale/empty list just means
# "no fact numbered that high", never a wrong deletion).
_LAST_FACT_REVIEW_IDS: list = []

def _match_about_me_fastpath(text: str) -> bool:
    return bool(_ABOUT_ME_RE.match((text or "").strip()))

def _match_forget_fact_index_fastpath(text: str):
    m = _FORGET_FACT_INDEX_RE.match((text or "").strip())
    return int(m.group(1)) if m else None

def _render_fact_review(rows: list) -> str:
    """rows: [(id, kind, fact, is_stale), ...] from db_list_facts_grouped
    — already ordered by _FACT_REVIEW_KIND_ORDER. Numbers every fact
    1..N in that flat order; the caller stores the matching id list in
    _LAST_FACT_REVIEW_IDS right before/after calling this so the two
    stay in sync by construction."""
    if not rows:
        return "I don't have anything remembered about you yet."
    lines = []
    idx = 0
    current_kind = None
    for _fid, kind, fact, stale in rows:
        if kind != current_kind:
            lines.append(f"\n{_FACT_KIND_LABELS.get(kind, kind.title())}:")
            current_kind = kind
        idx += 1
        lines.append(f"{idx}. {fact}{' (past)' if stale else ''}")
    lines.append("\nSay \"forget fact <number>\" to remove one.")
    return "\n".join(lines).strip()

# ── EMAIL (irreversible — routes through the P3 confirm gate) ──────────
_sent_emails = set()       # {(to.casefold(), subject.casefold())} already sent this session

# A malformed "to" (missing @, missing domain dot) must never reach a
# mailto/SMTP call — the reported bug: to="gergeobrown.ca" (no @) opened
# nothing AND the model invented a recipient ("Dear Gergé") from the
# garbage address. Validate first, before any draft/body work happens.
_EMAIL_ADDRESS_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_EMAIL_ADDRESS_ERROR = ("That address is missing its @ / username — give me "
                         "the full email and I'll draft it.")

_EMAIL_GREETING_RE = re.compile(
    r'^\s*(Dear|Hi|Hello|Hey)\s+([A-Z][^\n,]{0,40}?)\s*[,:]', re.MULTILINE)

def _neutralize_invented_greeting(body: str) -> str:
    """A composed body's opening greeting may name a recipient the model
    invented from a malformed/unfamiliar address (e.g. 'gergeobrown.ca'
    -> 'Dear Gergé Brown & Co.') — if no token of that name appears
    anywhere in the player's own messages or remembered facts, it's
    fabricated (same principle as _detect_calendar_fabrication, applied
    to tool-argument content instead of the final reply); swap in a
    neutral greeting instead of letting it reach the draft."""
    m = _EMAIL_GREETING_RE.match(body)
    if not m:
        return body
    greeting_word, name = m.group(1), m.group(2)
    try:
        known_text = " ".join(
            str(entry.get("content", "")) for entry in conversation_history
            if entry.get("role") == "user"
        ) + " " + " ".join(db_list_facts())
    except Exception:
        known_text = ""
    known_text = known_text.casefold()
    name_tokens = [t for t in re.split(r"\s+", name) if len(t) > 2 and t.isalpha()]
    if name_tokens and any(t.casefold() in known_text for t in name_tokens):
        return body   # at least one token of the name is grounded — trust it
    neutral = "Hello," if greeting_word.casefold() == "dear" else "Hi there,"
    return body[:m.start()] + neutral + body[m.end():]

_MAILTO_MAX_CHARS = 1500
_GMAIL_URL_BODY_MAX_CHARS = 1800
# _OK_PREFIX-marked (CONFIRMED-A-DOUBLE-FAILURE ticket): this is a genuine
# confirmed action (os.startfile didn't raise) exactly like open_app's own
# "Opened X." — the reported bug was this string missing the marker, so
# _is_confirmed_action_success misclassified it as a failure whenever a
# compound turn's honesty-summary path ran, wrapping a real success inside
# "I couldn't finish this part: ...".
_MAIL_DRAFT_OPENING_MSG = (_OK_PREFIX +
                            "Your mail app is opening the draft. If nothing "
                            "appeared, say 'use gmail' and I'll open it in "
                            "the browser.")

def _write_eml_draft(to: str, subject: str, body: str) -> str:
    """Writes a proper RFC 5322 .eml file (To/Subject headers + plain-text
    body) for os.startfile to hand to the default mail client as an
    editable draft — used when the body is too long for a mailto: URL,
    which some mail clients silently truncate rather than reject, which
    is exactly the failure mode this whole task hardens against."""
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body, charset="utf-8")
    os.makedirs(DOCS_DIR, exist_ok=True)
    filename = _safe_doc_filename(subject or "draft", "eml")
    path = os.path.join(DOCS_DIR, filename)
    with open(path, "wb") as f:
        f.write(msg.as_bytes())
    return path

def _execute_send_email(to: str, subject: str, body: str) -> str:
    """The real SMTP send — invoked DIRECTLY by the ConfirmBar's verb
    click (P3), never by the model. Kept separate from tool_send_email
    (which only ever requests confirmation now) so there is exactly one
    code path that can actually put a message on the wire."""
    key = (to.casefold(), subject.casefold())
    if key in _sent_emails:
        return (f"An email to {to} with subject '{subject}' was already sent this "
                f"session. Not sending it again.")

    gmail_addr = os.getenv("GMAIL_ADDRESS", "")
    gmail_pw = os.getenv("GMAIL_APP_PASSWORD", "")
    if not gmail_addr or not gmail_pw:
        return ("Email is not configured. Add GMAIL_ADDRESS and GMAIL_APP_PASSWORD "
                 "(a Gmail App Password, not the normal account password — generate "
                 "one at myaccount.google.com/apppasswords) to the .env file.")

    msg = EmailMessage()
    msg["From"] = gmail_addr
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body, charset="utf-8")

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as smtp:
            smtp.login(gmail_addr, gmail_pw)
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        return f"Email auth failed — check GMAIL_ADDRESS/GMAIL_APP_PASSWORD: {_fmt_err(exc)}"
    except Exception as exc:
        return f"Email SEND failed: {_fmt_err(exc)}"

    _sent_emails.add(key)
    return f"{_OK_PREFIX}Email SENT to {to}."

def tool_send_email(to: str, subject: str, body: str, user_message: str) -> str:
    """Sending is irreversible (P3) — this ALWAYS just requests a
    confirm now; the old text-based two-phase gate (a bespoke
    _pending_email + 'did the player just say yes' regex) is retired.
    The model calls this ONCE; the player's Cancel/Send click in the
    ConfirmBar (never a second model round-trip) decides what happens
    next, via _execute_send_email above."""
    to = to.strip()
    subject = subject.strip()
    body = _neutralize_invented_greeting(body.strip())
    if not to or not subject:
        return "Both a recipient and a subject are required to send an email."
    if not _EMAIL_ADDRESS_RE.match(to):
        return _EMAIL_ADDRESS_ERROR

    key = (to.casefold(), subject.casefold())
    if key in _sent_emails:
        return (f"An email to {to} with subject '{subject}' was already sent this "
                f"session. Not sending it again.")

    preview = body[:200] + ("…" if len(body) > 200 else "")
    restate = f"Send this email to {to} — Subject: {subject} | Body: {preview}?"
    return _request_confirm("send_email", {"to": to, "subject": subject, "body": body},
                             restate)

def tool_compose_email(to: str, subject: str, body: str, provider: str = "default",
                        original_name: str = "") -> str:
    """PENDING-INTENT STATE: the reported bug — "open an email to leah"
    asked for the address, the player answered with it, and the answer
    got sent to GROUNDING instead of back to this tool ("I couldn't
    find reliable information on leah bernick georgebrown ca").

    CONTACT LOOKUP FIRST: a bare name that isn't already a valid
    address is resolved against the saved contacts table before ever
    asking — "email leah" with Leah's address already saved drafts
    straight away. Not found -> _request_clarify (the SAME single-slot
    pending-intent mechanism P4 already built for start_call/
    site_search/set_reminder — see _run_tool's compose_email dispatch
    for the {param}_answer round-trip convention this reuses).
    `original_name` is set ONLY when this call IS that round-trip's
    resumed answer — if the now-valid address resolves and that name
    isn't already a saved contact, it's offered for saving ("Saved
    Leah's email for next time"), never silently, only on a real
    supplied value.

    DRAFT-ONLY / NO-RECIPIENT-BLOCK (the reported bug — "write an email
    to a hiring manager..." never produced a draft because the tool
    refused to run at all without an address, and the player's refusal
    to supply one just re-triggered the same question): an empty `to`
    is not an error. Drafting the subject/body needs no recipient at
    all, so it's returned directly, unopened, with no ask and nothing
    armed in _pending_clarify. A recipient is only required at the
    point of actually opening the draft in a mail app — that's the
    branch below, unchanged, for when the player DID name someone
    specific and it just didn't resolve."""
    to = to.strip()
    subject = subject.strip()
    body = _neutralize_invented_greeting(body.strip())
    draft_text = f"Subject: {subject}\n\n{body}"
    if not to:
        return (f"Here's the draft:\n\n{draft_text}\n\n"
                 "Give me a recipient (or say 'use gmail') and I'll open it in "
                 "your mail app.")
    save_note = ""
    assumption_note = ""
    if not _EMAIL_ADDRESS_RE.match(to):
        # CONTACT AMBIGUITY (UNIVERSAL UNCERTAINTY CONTRACT ticket, item
        # 2): this used to take the FIRST match with an email SILENTLY —
        # "email leah" with two Leahs saved drafted to whichever one
        # happened to sort first, with no ambiguity check at all. Now
        # routed through the shared gate; a picker answer is just a
        # contact NAME, which re-enters this same lookup and resolves
        # via the single-match branch below — no new round-trip
        # convention needed, reuses the existing to_answer one.
        matches = [c for c in db_find_contacts(to) if c.get("email")]
        if len(matches) == 1:
            to = matches[0]["email"]
        elif len(matches) > 1:
            candidates = [m["name"] for m in matches[:5]]
            decision, payload = _uncertainty_gate(
                "compose_email", "to", candidates,
                f"I have a few contacts matching '{to}': {', '.join(candidates)}. "
                f"Which one?",
                {"subject": subject, "body": body, "provider": provider})
            if decision == "ask":
                return payload
            # Budget spent — act on the top match, assumption disclosed.
            chosen = next(m for m in matches if m["name"] == payload)
            to = chosen["email"]
            assumption_note = f" (assuming {chosen['name']})"
        else:
            # DECLINED-PARAM-IS-TERMINAL (the reported bug's own repro:
            # "do it" asked again, "just write it, ill send it myself"
            # still never drafted): wired to the SAME per-conversation
            # clarify budget set_reminder/start_call already respect
            # (_clarify_budget_exhausted) — this branch used to call
            # _request_clarify unconditionally, so a name that never
            # resolves (or a player declining to give one) re-asked the
            # identical question forever. Once the budget's spent, never
            # a third ask — falls back to the same draft-only text an
            # empty `to` gets, never a dropped request. No refusal-phrase
            # keyword list needed (rule 11): a second failed attempt at
            # resolving the SAME kind of param is terminal regardless of
            # what the player's words were.
            ask_name = original_name or to
            if _clarify_budget_exhausted(_active_conv_id):
                print(f"[Kogane] compose_email: clarify budget spent — "
                      f"drafting without a recipient instead of asking again "
                      f"for {ask_name!r}", flush=True)
                return (f"Here's the draft:\n\n{draft_text}\n\n"
                        f"I still don't have a valid email address for "
                        f"'{ask_name}' — give me one and I'll open it in your "
                        f"mail app.")
            return _request_clarify(
                "compose_email", "to",
                f"I need the full email address for {ask_name.title()} so I "
                f"can open a draft.",
                {"to": ask_name, "subject": subject, "body": body, "provider": provider})
    elif original_name:
        existing = db_find_contacts(original_name)
        if not any(c.get("email") for c in existing):
            db_add_contact(original_name.strip().title(), email=to)
            save_note = f" Saved {original_name.strip().title()}'s email for next time."

    if provider == "gmail":
        base_url = ("https://mail.google.com/mail/?view=cm&fs=1"
                    f"&to={quote(to)}&su={quote(subject)}")
        if len(body) <= _GMAIL_URL_BODY_MAX_CHARS:
            url = base_url + f"&body={quote(body)}"
            clipboard_note = ""
        else:
            url = base_url
            clipboard_note = ""
            if pyperclip is not None:
                try:
                    pyperclip.copy(body)
                    clipboard_note = " (body copied to clipboard — paste it in)"
                except Exception:
                    pass
        before = _snapshot_state()
        try:
            webbrowser.open(url)
        except Exception as exc:
            return f"Could not open Gmail: {_fmt_err(exc)}"
        return (f"{_OK_PREFIX}Gmail compose is opening in your browser.{clipboard_note}"
                 f"{save_note}{assumption_note}"
                 + _format_verify_tag("file", None, None, before))

    mailto_url = ("mailto:" + to
                  + "?subject=" + quote(subject)
                  + "&body=" + quote(body))
    if len(mailto_url) <= _MAILTO_MAX_CHARS:
        before = _snapshot_state()
        try:
            os.startfile(mailto_url)
        except Exception as exc:
            return (f"Could not open the mail app: {_fmt_err(exc)}. Say 'use gmail' "
                     "and I'll open the draft in the browser instead.")
        return (_MAIL_DRAFT_OPENING_MSG + save_note + assumption_note
                + _format_verify_tag("file", None, None, before))

    # Body too long for mailto (some clients silently truncate rather than
    # reject a long URL) — write a real, fully-prefilled .eml draft instead.
    before = _snapshot_state()
    try:
        eml_path = _write_eml_draft(to, subject, body)
        os.startfile(eml_path)
    except Exception as exc:
        return (f"Could not open the mail app: {_fmt_err(exc)}. Say 'use gmail' "
                 "and I'll open the draft in the browser instead.")
    return (_MAIL_DRAFT_OPENING_MSG + assumption_note
            + _format_verify_tag("file", None, None, before))

# ── CONTACTS + CALL LAUNCHING ─────────────────────────────────────────
# The reported bug: "start a whatsapp call to my number" got an
# apologetic "I'm sorry, but I can't initiate a WhatsApp call" — WhatsApp
# genuinely has no API/URI that starts a call directly (only opens the
# chat), so the honest answer was always achievable, just never wired
# up. Two real tiers, never blurred together: DIRECT (a deep link that
# actually starts the call itself, e.g. Teams/Skype/Zoom/tel) vs
# ASSISTED (WhatsApp — opens the conversation, a human still taps the
# call button). Wording always matches which tier actually ran (rule 7).
_E164_STRIP_RE = re.compile(r"[^\d+]")

def _normalize_phone_e164(raw: str) -> str:
    """Best-effort E.164: strip everything but digits/'+', turn a
    leading '00' into '+'. A number with no country code is left AS
    digits (no '+') rather than guessing a country — callers must treat
    a result with no leading '+' as 'unverified format', never silently
    treat it as failed (data-level honesty, rule 8 — never a silent
    invented country code)."""
    digits = _E164_STRIP_RE.sub("", raw or "")
    if digits.startswith("00"):
        return "+" + digits[2:]
    return digits

_CALL_APP_ALIASES = {
    "teams": "teams", "microsoft teams": "teams", "ms teams": "teams",
    "skype": "skype",
    "zoom": "zoom",
    "whatsapp": "whatsapp", "whats app": "whatsapp", "whatsapp call": "whatsapp",
    "phone": "tel", "call": "tel", "tel": "tel", "dialer": "tel",
}
_CALL_APP_TIER = {"teams": "direct", "skype": "direct", "zoom": "direct",
                   "tel": "direct", "whatsapp": "assisted"}
_CALL_APP_LABELS = {"teams": "Teams", "skype": "Skype", "zoom": "Zoom",
                     "whatsapp": "WhatsApp", "tel": "the phone dialer"}

def _build_call_uri(app: str, contact: dict | None, raw_target: str):
    """Returns (uri, assisted) for a resolved app + target, or None if
    that app needs data (an email for Teams, a number for the rest)
    that neither the contact nor the raw target supplied — the caller
    turns None into an honest 'I don't have <X> saved for them' ask,
    never a guess."""
    number = (contact or {}).get("phone", "") or raw_target
    email = (contact or {}).get("email", "")
    if app == "teams":
        if not email:
            return None
        return f"msteams:/l/call/0/0?users={quote(email)}", False
    if app == "skype":
        # Skype has no dedicated handle column in the contacts schema —
        # best-effort: an email-style handle first, then the number.
        handle = email or number
        if not handle:
            return None
        return f"skype:{quote(handle)}?call", False
    if app == "zoom":
        # Meeting-start only — Zoom's own URI scheme has no 1:1 direct-
        # dial call, only "start a meeting" (disclosed in the reply).
        return "zoommtg://zoom.us/start", False
    if app == "whatsapp":
        digits = _normalize_phone_e164(number).lstrip("+")
        if not digits:
            return None
        return f"whatsapp://send?phone={digits}", True
    # "tel" (system default handler) — '+' is a significant, literal
    # character in a tel: URI (RFC 3966's international prefix), kept
    # unescaped rather than percent-encoded to "%2B".
    if not number:
        return None
    return f"tel:{quote(re.sub(r'\s+', '', number), safe='+')}", False

_LOOKS_LIKE_NUMBER_RE = re.compile(r"^\+?[\d\s().-]{5,}$")

def tool_start_call(contact_or_number: str, app: str | None = None) -> str:
    target = (contact_or_number or "").strip()
    if not target:
        return "Who should I call?"
    contact = None
    display_name = target
    raw_target = target
    if not _LOOKS_LIKE_NUMBER_RE.match(target):
        matches = db_find_contacts(target)
        if not matches:
            return (f"I don't have {target} saved. Give me the number and "
                     f"I'll save it.")
        if len(matches) > 1:
            # CONTACT PICKER BUG (UNIVERSAL UNCERTAINTY CONTRACT ticket,
            # item 2): this used to build the question text with the
            # candidate names but never actually PASS them as options=,
            # so "call leah" with two Leahs saved got a bare text
            # question with no chips. Routed through the shared gate —
            # a picker answer is a contact NAME, which re-enters this
            # same lookup and resolves via the single-match branch
            # below, same convention compose_email's fix reuses.
            candidates = [m["name"] for m in matches[:5]]
            decision, payload = _uncertainty_gate(
                "start_call", "contact", candidates,
                f"I have a few contacts matching '{target}': {', '.join(candidates)}. "
                f"Which one?",
                {"app": app or ""})
            if decision == "ask":
                return payload
            matches = [m for m in matches if m["name"] == payload]
        contact = matches[0]
        display_name = contact["name"]
        raw_target = ""

    chosen = _CALL_APP_ALIASES.get((app or "").strip().lower(),
                                    (app or "").strip().lower())
    if not chosen:
        chosen = _CALL_APP_ALIASES.get((contact or {}).get("preferred_app", ""), "")
    assumed_label = None
    if not chosen:
        # FIX B (one clarification mechanism, not two — this was pending_
        # queue item 0's other unbudgeted caller): routed through the
        # SAME shared gate compose_email/start_call's own contact
        # ambiguity already use, so it's a ClarifyChoice picker (never a
        # bare text ask the model has to relay) AND respects the same
        # per-conversation budget — spent, it acts on the first option
        # with the assumption disclosed, never a silent guess and never
        # an unbounded re-ask loop.
        decision, payload = _uncertainty_gate(
            "start_call", "app", ["Teams", "Skype", "Zoom", "WhatsApp", "Phone"],
            f"Which app should I use to call {display_name}?",
            {"contact_or_number": target})
        if decision == "ask":
            return payload
        chosen = _CALL_APP_ALIASES[payload.casefold()]
        assumed_label = payload
    if chosen not in _CALL_APP_TIER:
        return (f"I don't know how to call through '{app}' — try teams, skype, "
                f"zoom, whatsapp, or phone.")

    built = _build_call_uri(chosen, contact, raw_target)
    if built is None:
        missing = "an email address" if chosen == "teams" else "a phone number"
        return (f"I don't have {missing} saved for {display_name} to call them "
                f"on {_CALL_APP_LABELS[chosen]}. Give me one and I'll save it.")
    uri, assisted = built

    before = _snapshot_state()
    try:
        os.startfile(uri)
    except Exception as exc:
        return f"Could not launch {_CALL_APP_LABELS[chosen]}: {_fmt_err(exc)}"
    tag = _format_verify_tag("file", None, None, before)
    assume_note = f"Assuming {assumed_label} — " if assumed_label else ""
    if assisted:
        return (f"{_OK_PREFIX}{assume_note}Opened your WhatsApp chat with "
                f"{display_name}. Tap the call button to ring them." + tag)
    zoom_note = " (starts a meeting — Zoom has no direct 1:1 dial)" if chosen == "zoom" else ""
    return (f"{_OK_PREFIX}{assume_note}Starting a {_CALL_APP_LABELS[chosen]} call "
            f"with {display_name}.{zoom_note}" + tag)

def tool_add_contact(name: str, phone: str = "", email: str = "",
                      preferred_app: str = "") -> str:
    name = (name or "").strip()
    if not name:
        return "A name is required to save a contact."
    phone_norm = _normalize_phone_e164(phone) if phone else ""
    email = (email or "").strip()
    cid = db_add_contact(name, phone_norm, email, preferred_app or "")
    print(f"[Kogane] contact saved: {name!r}", flush=True)   # PRIVACY: name only
    have = []
    if phone_norm:
        have.append("a number")
    if email:
        have.append("an email")
    detail = " with " + " and ".join(have) if have else ""
    return f"{_OK_PREFIX}Saved {name}{detail}." if cid else f"Could not save {name}."

def tool_find_contact(query: str) -> str:
    matches = db_find_contacts(query)
    if not matches:
        return f"No saved contact matches '{query}'."
    return f"Found: {', '.join(m['name'] for m in matches[:8])}."

def tool_list_contacts() -> str:
    contacts = db_list_contacts()
    if not contacts:
        return "No contacts saved yet."
    return (f"{len(contacts)} contact(s) saved: "
            f"{', '.join(c['name'] for c in contacts[:50])}.")

_CSV_NAME_HEADERS = {"name", "full name", "contact", "contact name"}
_CSV_PHONE_HEADERS = {"phone", "number", "phone number", "mobile"}
_CSV_EMAIL_HEADERS = {"email", "e-mail", "email address"}

def tool_read_contacts_csv(path: str) -> str:
    path = (path or "").strip()
    if not path or not os.path.isfile(path):
        return f"Couldn't find a CSV file at '{path}'."
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            fieldmap = {}
            for field in reader.fieldnames or []:
                low = field.strip().lower()
                if low in _CSV_NAME_HEADERS:
                    fieldmap["name"] = field
                elif low in _CSV_PHONE_HEADERS:
                    fieldmap["phone"] = field
                elif low in _CSV_EMAIL_HEADERS:
                    fieldmap["email"] = field
            if "name" not in fieldmap:
                return "That CSV needs a 'name' column to import contacts."
            count = 0
            for row in reader:
                name = (row.get(fieldmap["name"]) or "").strip()
                if not name:
                    continue
                phone = (row.get(fieldmap.get("phone", ""), "") or "").strip()
                email = (row.get(fieldmap.get("email", ""), "") or "").strip()
                db_add_contact(name, _normalize_phone_e164(phone) if phone else "", email, "")
                count += 1
    except Exception as exc:
        return f"Could not read that CSV: {_fmt_err(exc)}"
    print(f"[Kogane] contacts imported: {count} from CSV", flush=True)   # PRIVACY: count only
    return f"{_OK_PREFIX}Imported {count} contact(s)."

# Tools that produce a file append a machine-readable " [FILE:<abspath>]"
# tail to their result string; _pop_file_tags strips it before the text is
# fed onward (status lines, model context) and hands back the path(s) so
# the UI can show a FileCard after the reply bubble.
_FILE_TAG_RE = re.compile(r"\s*\[FILE:([^\]]+)\]")

def _pop_file_tags(text: str) -> tuple:
    paths = _FILE_TAG_RE.findall(text)
    clean = _FILE_TAG_RE.sub("", text).rstrip()
    return clean, paths

# Same convention, for a tool that had to guess at a missing detail: a
# " [ASSUME:<short text>]" tail, data-computed (never the model's own
# free-text narration — see _resolve_reminder_fire_time), popped before
# the text reaches the model/history and handed to the UI so it can show
# the AssumptionChip under the reply bubble.
_ASSUME_TAG_RE = re.compile(r"\s*\[ASSUME:([^\]]+)\]")

def _pop_assume_tag(text: str) -> tuple:
    m = _ASSUME_TAG_RE.search(text)
    clean = _ASSUME_TAG_RE.sub("", text).rstrip()
    return clean, (m.group(1) if m else None)

# A reversible tool appends " [UNDO:<tool_name>:<ref>]" — ref is whatever
# id undo_tool_action needs to call the real inverse (a reminder id, a
# fact id). Popped the same way as FILE/ASSUME tags.
_UNDO_TAG_RE = re.compile(r"\s*\[UNDO:([a-zA-Z_]+):([^\]]+)\]")

def _pop_undo_tag(text: str) -> tuple:
    m = _UNDO_TAG_RE.search(text)
    clean = _UNDO_TAG_RE.sub("", text).rstrip()
    return clean, ((m.group(1), m.group(2)) if m else None)

# An irreversible tool's FIRST call appends " [CONFIRM:<tool_name>]" —
# the rest of what the ConfirmBar needs (restate text, args, verb label)
# lives in the module-level _pending_confirm dict, not the marker itself
# (args could contain punctuation that would break a simple tag regex).
_CONFIRM_TAG_RE = re.compile(r"\s*\[CONFIRM:([a-zA-Z_]+)\]")

def _pop_confirm_tag(text: str) -> tuple:
    m = _CONFIRM_TAG_RE.search(text)
    clean = _CONFIRM_TAG_RE.sub("", text).rstrip()
    return clean, (m.group(1) if m else None)

# A tool missing one required detail appends " [NEED_PARAM:<tool>:<param>]"
# — the rest (prompt text, options, the args already known) lives in the
# module-level _pending_clarify dict, same convention as _pending_confirm.
_NEED_PARAM_TAG_RE = re.compile(r"\s*\[NEED_PARAM:([a-zA-Z_]+):([a-zA-Z_]+)\]")

def _pop_need_param_tag(text: str) -> tuple:
    m = _NEED_PARAM_TAG_RE.search(text)
    clean = _NEED_PARAM_TAG_RE.sub("", text).rstrip()
    return clean, ((m.group(1), m.group(2)) if m else None)

# F0 (Stop button): a turn cut short mid-stream appends " [INTERRUPTED]" —
# a plain boolean, no payload needed (the partial text IS the reply).
_INTERRUPTED_TAG_RE = re.compile(r"\s*\[INTERRUPTED\]")

def _pop_interrupted_tag(text: str) -> tuple:
    was_interrupted = bool(_INTERRUPTED_TAG_RE.search(text))
    clean = _INTERRUPTED_TAG_RE.sub("", text).rstrip()
    return clean, was_interrupted

# A launch-tense tool (open_app/open_url/compose_email/.ics — see LAUNCH
# VERIFICATION near _snapshot_state) appends one
# " [VERIFY:<kind>|<exe_hint>|<label>|<fg>|<windows_csv>|<pids_csv>|
# <install_dir>|<exe_basename>]" per launch it fired, carrying its
# pre-launch _snapshot_state() so the GUI can spin up a LaunchVerifier
# for genuine second-layer proof the launch actually put something on
# screen. install_dir/exe_basename (FORTNITE PROCESS-VERIFICATION
# ticket) are the real InstallLocation/exe data for a launcher-brokered
# target (Epic/Steam) — empty string for every other kind, same as
# label. Pipe-delimited (not another colon-per-field regex) since a
# label is free text. Unlike the single FILE/ASSUME/UNDO tags above, a
# turn can carry more than one (e.g. open_app then open_url) —
# findall, not search.
_VERIFY_TAG_RE = re.compile(r"\s*\[VERIFY:([^\]]*)\]")

def _pop_verify_tags(text: str) -> tuple:
    matches = _VERIFY_TAG_RE.findall(text)
    clean = _VERIFY_TAG_RE.sub("", text).rstrip()
    infos = []
    for raw in matches:
        parts = raw.split("|", 7)
        kind, exe_hint, label, fg, windows_csv, pids_csv = parts[:6]
        install_dir = parts[6] if len(parts) > 6 else ""
        exe_basename = parts[7] if len(parts) > 7 else ""
        before = {
            "foreground": int(fg),
            "windows": frozenset(int(h) for h in windows_csv.split(",") if h),
            "pids": frozenset(int(p) for p in pids_csv.split(",") if p),
        }
        infos.append((kind, exe_hint or None, label or None, before,
                       install_dir or None, exe_basename or None))
    return clean, infos

def _safe_doc_filename(filename: str, ext: str) -> str:
    name = os.path.basename((filename or "document").strip())
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.strip(" .") or "document"
    stem = re.sub(rf"\.{re.escape(ext)}$", "", name, flags=re.IGNORECASE)
    stem = stem.strip(" .")[:80] or "document"
    return f"{stem}.{ext}"

# ── DOCUMENT CONTENT PARSER (shared by docx + pdf) ──────────────────
# One markdown convention, one mapping, for every output format — the
# model never needs to know which format it's targeting when it writes
# content. '# '/'## ' headings, '- '/'* ' bullets, '1. '/'2) ' numbered
# items (consecutive list lines of the SAME kind group into one list
# block — never N separate one-item lists), everything else is a plain
# paragraph. Blank lines only separate blocks; they never become their
# own paragraph.
_MD_H1_RE = re.compile(r'^#\s+(.+)$')
_MD_H2_RE = re.compile(r'^##\s+(.+)$')
_MD_BULLET_RE = re.compile(r'^[-*]\s+(.+)$')
_MD_NUMBERED_RE = re.compile(r'^\d+[.)]\s+(.+)$')

def _parse_markdown_blocks(content: str) -> list:
    """Pure parser: markdown text -> [(kind, payload), ...] where kind is
    'h1'/'h2'/'para' (payload: str) or 'bullet'/'number' (payload: list
    of item strings, one block per consecutive run)."""
    blocks = []
    list_kind = None
    list_items: list = []

    def flush_list():
        nonlocal list_kind, list_items
        if list_items:
            blocks.append((list_kind, list_items))
        list_kind, list_items = None, []

    for raw_line in (content or "").split("\n"):
        line = raw_line.rstrip()
        if not line.strip():
            flush_list()
            continue
        m = _MD_H1_RE.match(line)
        if m:
            flush_list()
            blocks.append(("h1", m.group(1).strip()))
            continue
        m = _MD_H2_RE.match(line)
        if m:
            flush_list()
            blocks.append(("h2", m.group(1).strip()))
            continue
        m = _MD_BULLET_RE.match(line)
        if m:
            if list_kind != "bullet":
                flush_list()
                list_kind = "bullet"
            list_items.append(m.group(1).strip())
            continue
        m = _MD_NUMBERED_RE.match(line)
        if m:
            if list_kind != "number":
                flush_list()
                list_kind = "number"
            list_items.append(m.group(1).strip())
            continue
        flush_list()
        blocks.append(("para", line.strip()))
    flush_list()
    return blocks

# Typographic unicode the model likes to emit (smart quotes, non-breaking
# hyphens, narrow spaces) has no glyph in several bundled/standard fonts —
# U+2011 rendered as a solid ■ block in the reported bug. Map all of it to
# safe ASCII equivalents BEFORE layout, once, shared by both formats.
_DOC_TEXT_NORMALIZE_MAP = {
    "‑": "-",    # non-breaking hyphen
    " ": " ",    # narrow no-break space
    " ": " ",    # no-break space
    "‘": "'", "’": "'",   # curly single quotes
    "“": '"', "”": '"',   # curly double quotes
    "–": "-", "—": "-",   # en/em dash (dash policy consistent with D5)
}
_DOC_TEXT_NORMALIZE_RE = re.compile("|".join(re.escape(k) for k in _DOC_TEXT_NORMALIZE_MAP))

def _normalize_doc_text(text: str) -> str:
    return _DOC_TEXT_NORMALIZE_RE.sub(lambda m: _DOC_TEXT_NORMALIZE_MAP[m.group(0)], text)

# One **bold**/*italic* convention, read by both formats: PDF Paragraphs
# get it as Platypus's native <b>/<i> tags (see _pdf_markup_text), docx
# gets it as separate runs with bold=True/italic=True (see
# _add_runs_with_inline_markup) — python-docx has no inline markup parser
# of its own, so the same regex drives both mappings.
_INLINE_MD_RE = re.compile(r'\*\*(.+?)\*\*|\*(.+?)\*')

def _pdf_markup_text(raw: str) -> str:
    """Normalizes typographic unicode, escapes XML specials, THEN maps
    markdown to <b>/<i> — order matters: escaping first means a literal
    '&' in the text can never be misread as the start of a tag, and the
    markdown '*' markers survive html.escape untouched (not XML-special)."""
    text = html.escape(_normalize_doc_text(raw))
    return _INLINE_MD_RE.sub(
        lambda m: f"<b>{m.group(1)}</b>" if m.group(1) is not None else f"<i>{m.group(2)}</i>",
        text)

def _add_runs_with_inline_markup(paragraph, raw: str) -> None:
    text = _normalize_doc_text(raw)
    pos = 0
    for m in _INLINE_MD_RE.finditer(text):
        if m.start() > pos:
            paragraph.add_run(text[pos:m.start()])
        if m.group(1) is not None:
            paragraph.add_run(m.group(1)).bold = True
        else:
            paragraph.add_run(m.group(2)).italic = True
        pos = m.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])

def _build_docx_document(path: str, content: str) -> None:
    document = _docx.Document()
    for kind, payload in _parse_markdown_blocks(content):
        if kind == "h1":
            para = document.add_heading("", level=1)
            _add_runs_with_inline_markup(para, payload)
        elif kind == "h2":
            para = document.add_heading("", level=2)
            _add_runs_with_inline_markup(para, payload)
        elif kind == "bullet":
            for item in payload:
                para = document.add_paragraph(style="List Bullet")
                _add_runs_with_inline_markup(para, item)
        elif kind == "number":
            for item in payload:
                para = document.add_paragraph(style="List Number")
                _add_runs_with_inline_markup(para, item)
        else:  # para
            para = document.add_paragraph()
            _add_runs_with_inline_markup(para, payload)
    document.save(path)

# Cached across calls: None until the first PDF build attempts font
# registration, then either "Inter" (registration succeeded) or
# "Helvetica" (fell back) — registration can't change mid-run, so it's
# only ever attempted once.
_PDF_FONT_FAMILY = None

def _register_pdf_fonts() -> str:
    """Registers Inter (regular/bold/italic) from the same .ttf files the
    desktop UI uses, so generated PDFs match Kogane's visual identity
    instead of defaulting to Helvetica. No dedicated Inter-Bold/Italic
    files exist, so Inter-SemiBold stands in for bold and the variable
    italic face for italic — close enough for body text. Any failure
    (missing file, a reportlab version that rejects the variable font,
    etc.) falls back to plain "Helvetica" silently — reportlab already
    resolves that family's -Bold/-Oblique faces natively, so the PDF
    still renders correctly either way, just not in Inter."""
    global _PDF_FONT_FAMILY
    if _PDF_FONT_FAMILY is not None:
        return _PDF_FONT_FAMILY
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        italic_path = os.path.join(BASE_DIR, "InterVariable-Italic.ttf")
        pdfmetrics.registerFont(TTFont("Inter", FONT_PATH))
        pdfmetrics.registerFont(TTFont("Inter-Bold", FONT_PATH_SEMIBOLD))
        pdfmetrics.registerFont(TTFont("Inter-Italic", italic_path))
        pdfmetrics.registerFontFamily(
            "Inter", normal="Inter", bold="Inter-Bold",
            italic="Inter-Italic", boldItalic="Inter-Italic")
        _PDF_FONT_FAMILY = "Inter"
    except Exception:
        _PDF_FONT_FAMILY = "Helvetica"
    return _PDF_FONT_FAMILY

def _build_pdf_document(path: str, content: str) -> None:
    # Deferred import — only reached once _reportlab is confirmed non-None.
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.enums import TA_LEFT
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, ListFlowable, ListItem,
    )

    font_family = _register_pdf_fonts()
    margin = 2.2 * cm
    doc = SimpleDocTemplate(
        path, pagesize=A4,
        leftMargin=margin, rightMargin=margin, topMargin=margin, bottomMargin=margin,
    )
    title_style = ParagraphStyle(
        "KoganeTitle", fontName=f"{font_family}-Bold", fontSize=18,
        leading=22, spaceAfter=12, alignment=TA_LEFT)
    heading_style = ParagraphStyle(
        "KoganeHeading", fontName=f"{font_family}-Bold", fontSize=14,
        leading=17, spaceBefore=10, spaceAfter=6, alignment=TA_LEFT)
    body_style = ParagraphStyle(
        "KoganeBody", fontName=font_family, fontSize=11,
        leading=11 * 1.35, spaceAfter=6, alignment=TA_LEFT)
    bullet_style = ParagraphStyle("KoganeBullet", parent=body_style, spaceAfter=2)

    story = []
    for kind, payload in _parse_markdown_blocks(content):
        if kind == "h1":
            story.append(Paragraph(_pdf_markup_text(payload), title_style))
        elif kind == "h2":
            story.append(Paragraph(_pdf_markup_text(payload), heading_style))
        elif kind in ("bullet", "number"):
            items = [ListItem(Paragraph(_pdf_markup_text(t), bullet_style)) for t in payload]
            story.append(ListFlowable(
                items, bulletType=("bullet" if kind == "bullet" else "1"),
                leftIndent=18))
            story.append(Spacer(1, 6))
        else:  # para
            story.append(Paragraph(_pdf_markup_text(payload), body_style))
    if not story:
        story.append(Paragraph("", body_style))
    doc.build(story)

def tool_create_document(filename: str, content: str, doc_type: str = "docx") -> str:
    doc_type = (doc_type or "docx").strip().lower()
    if doc_type not in ("docx", "txt", "pdf"):
        doc_type = "docx"
    if doc_type == "docx" and _docx is None:
        return "Word document creation unavailable — run: pip install python-docx"
    if doc_type == "pdf" and _reportlab is None:
        return "PDF creation unavailable — run: pip install reportlab"

    os.makedirs(DOCS_DIR, exist_ok=True)
    safe_name = _safe_doc_filename(filename, doc_type)
    path = os.path.join(DOCS_DIR, safe_name)

    try:
        if doc_type == "txt":
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
        elif doc_type == "pdf":
            _build_pdf_document(path, content)
        else:
            _build_docx_document(path, content)
    except Exception as exc:
        return f"Could not create the document: {_fmt_err(exc)}"

    # Success wording only after the file verifiably exists — a silent
    # writer no-op (or a build that "succeeded" without ever calling
    # save()) must never be reported as a created file.
    if not os.path.exists(path):
        return "Could not create the document: no file was written."

    try:
        os.startfile(path)
    except Exception as exc:
        return (f"Created {safe_name} in the documents folder, but could not "
                f"open it: {_fmt_err(exc)}. [FILE:{path}]")

    return f"Created {safe_name} in the documents folder and opened it. [FILE:{path}]"

# ── READ DOCUMENT (Kogane reading back what it — or the player — made) ──
_DOC_READ_TRUNCATE = 3000

def tool_read_document(path: str) -> str:
    raw = (path or "").strip().strip('"')
    if not raw:
        return "No file path given."

    docs_dir_abs = os.path.abspath(DOCS_DIR)
    # A bare filename (how create_document's own result names things)
    # resolves against the documents folder; an absolute path is taken
    # as-is — never a relative path reaching outside either.
    candidate = raw if os.path.isabs(raw) else os.path.join(DOCS_DIR, raw)
    abs_path = os.path.abspath(candidate)
    try:
        in_docs_dir = os.path.commonpath([abs_path, docs_dir_abs]) == docs_dir_abs
    except ValueError:
        in_docs_dir = False   # different drives on Windows

    user_absolute_and_exists = os.path.isabs(raw) and os.path.isfile(raw)
    if not (in_docs_dir or user_absolute_and_exists):
        return (f"Can't read '{raw}' — only files in the documents folder or "
                f"an existing absolute path are allowed.")
    if not os.path.isfile(abs_path):
        return f"'{os.path.basename(raw)}' doesn't exist."

    ext = os.path.splitext(abs_path)[1].lower()
    try:
        if ext == ".docx":
            if _docx is None:
                return "Reading .docx files requires python-docx — run: pip install python-docx"
            document = _docx.Document(abs_path)
            text = "\n".join(p.text for p in document.paragraphs)
        elif ext == ".pdf":
            try:
                from pypdf import PdfReader
            except Exception:
                return "Reading PDFs requires pypdf — run: pip install pypdf"
            reader = PdfReader(abs_path)
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        elif ext == ".txt":
            with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        else:
            return f"Can't read '{os.path.basename(raw)}' — unsupported file type ({ext})."
    except Exception as exc:
        return f"Could not read '{os.path.basename(raw)}': {_fmt_err(exc)}"

    text = text.strip()
    if not text:
        return f"'{os.path.basename(raw)}' has no extractable text."
    if len(text) > _DOC_READ_TRUNCATE:
        text = text[:_DOC_READ_TRUNCATE] + " (truncated)"
    return text

_spotify_token_cache = {"token": None, "expires": 0.0}

def _spotify_token():
    cid = os.getenv("SPOTIFY_CLIENT_ID", "")
    sec = os.getenv("SPOTIFY_CLIENT_SECRET", "")
    if not cid or not sec:
        return None
    import time as _time
    if (_spotify_token_cache["token"]
            and _time.time() < _spotify_token_cache["expires"] - 30):
        return _spotify_token_cache["token"]
    req = urllib.request.Request(
        "https://accounts.spotify.com/api/token",
        data=_uparse.urlencode({"grant_type": "client_credentials"}).encode(),
        headers={"Authorization": "Basic " + base64.b64encode(
            f"{cid}:{sec}".encode()).decode()})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.load(r)
    _spotify_token_cache["token"] = data["access_token"]
    _spotify_token_cache["expires"] = _time.time() + int(data.get("expires_in", 3600))
    return data["access_token"]

def _spotify_find_track(query: str):
    token = _spotify_token()
    if token is None:
        return None
    url = ("https://api.spotify.com/v1/search?"
           + _uparse.urlencode({"q": query, "type": "track", "limit": 1}))
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.load(r)
    items = data.get("tracks", {}).get("items", [])
    if not items:
        return None
    t = items[0]
    return {"id": t["id"], "name": t["name"],
            "artist": ", ".join(a["name"] for a in t["artists"])}

# ── SPOTIFY — full playback (Authorization Code w/ PKCE, per-user) ─────
# No client secret required: a random code_verifier is hashed (S256) into
# a code_challenge sent up front; the verifier itself is only ever sent to
# Spotify's token endpoint at exchange time, over HTTPS. Tokens live in
# SPOTIFY_TOKEN_PATH (gitignored) — never in source or .env.

def _pkce_pair() -> tuple:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge

class _SpotifyCallbackHandler(http.server.BaseHTTPRequestHandler):
    """Handles exactly one GET to the redirect URI, then the one-shot
    server that owns it is closed by the caller."""

    def do_GET(self):
        qs = _uparse.parse_qs(_uparse.urlparse(self.path).query)
        self.server.auth_code = qs.get("code", [None])[0]
        self.server.auth_error = qs.get("error", [None])[0]
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        if self.server.auth_code:
            body = "<html><body><h2>Kogane: Spotify connected. You can close this tab.</h2></body></html>"
        else:
            body = "<html><body><h2>Kogane: Spotify connection failed. You can close this tab.</h2></body></html>"
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass   # silence default per-request stderr logging

class _SpotifyAuthServer(socketserver.TCPServer):
    allow_reuse_address = True

def spotify_authorize() -> bool:
    """Blocking one-time PKCE consent flow: opens the Spotify login page in
    the default browser, waits (up to SPOTIFY_AUTH_WAIT_S) for the
    redirect back to a local one-shot server, exchanges the code for
    tokens, and saves them. Raises RuntimeError on denial/timeout."""
    cid = os.getenv("SPOTIFY_CLIENT_ID", "")
    if not cid:
        raise RuntimeError("SPOTIFY_CLIENT_ID is not set in .env.")

    verifier, challenge = _pkce_pair()
    server = _SpotifyAuthServer(("127.0.0.1", SPOTIFY_AUTH_PORT), _SpotifyCallbackHandler)
    server.timeout = SPOTIFY_AUTH_WAIT_S
    server.auth_code = None
    server.auth_error = None
    try:
        params = {
            "client_id": cid,
            "response_type": "code",
            "redirect_uri": SPOTIFY_REDIRECT_URI,
            "scope": SPOTIFY_SCOPES,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
        webbrowser.open("https://accounts.spotify.com/authorize?" + _uparse.urlencode(params))
        server.handle_request()   # blocks for one request or up to server.timeout
    finally:
        server.server_close()

    if not server.auth_code:
        raise RuntimeError(server.auth_error or "Spotify login timed out or was denied.")

    req = urllib.request.Request(
        "https://accounts.spotify.com/api/token",
        data=_uparse.urlencode({
            "grant_type": "authorization_code",
            "code": server.auth_code,
            "redirect_uri": SPOTIFY_REDIRECT_URI,
            "client_id": cid,
            "code_verifier": verifier,
        }).encode())
    with urllib.request.urlopen(req, timeout=8) as r:
        tok = json.load(r)
    _save_spotify_user_token(tok)
    return True

def _load_spotify_user_token() -> dict | None:
    if not os.path.exists(SPOTIFY_TOKEN_PATH):
        return None
    try:
        with open(SPOTIFY_TOKEN_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None

def _save_spotify_user_token(tok: dict):
    # A refresh response sometimes omits refresh_token — keep the old one.
    existing = _load_spotify_user_token() or {}
    if "refresh_token" not in tok and "refresh_token" in existing:
        tok["refresh_token"] = existing["refresh_token"]
    tok["expires_at"] = _time.time() + int(tok.get("expires_in", 3600))
    with open(SPOTIFY_TOKEN_PATH, "w", encoding="utf-8") as f:
        json.dump(tok, f)

def _spotify_refresh_token(refresh_token: str) -> dict:
    cid = os.getenv("SPOTIFY_CLIENT_ID", "")
    req = urllib.request.Request(
        "https://accounts.spotify.com/api/token",
        data=_uparse.urlencode({
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": cid,
        }).encode())
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.load(r)

def _spotify_user_token_silent() -> str | None:
    """Valid access token if one is already saved (refreshing if expired),
    else None — never launches the consent flow. Used by media_control,
    which must stay a passive fallback until play_music has connected
    Spotify at least once."""
    tok = _load_spotify_user_token()
    if not tok:
        return None
    if _time.time() < tok.get("expires_at", 0) - 30:
        return tok["access_token"]
    if tok.get("refresh_token"):
        try:
            refreshed = _spotify_refresh_token(tok["refresh_token"])
            _save_spotify_user_token(refreshed)
            return refreshed["access_token"]
        except Exception as exc:
            print(f"[Kogane] Spotify token refresh failed: {_fmt_err(exc)}", flush=True)
    return None

def _spotify_user_token(status_cb=None) -> str | None:
    """Valid access token, running the one-time PKCE consent flow (lazily,
    narrated via status_cb) if no usable token exists yet."""
    token = _spotify_user_token_silent()
    if token:
        return token
    if status_cb:
        status_cb("Connect your Spotify — I've opened the login page. One time only.")
    spotify_authorize()
    if status_cb:
        status_cb("Spotify connected.")
    tok = _load_spotify_user_token()
    return tok["access_token"] if tok else None

def tool_reconnect_spotify(status_cb=None) -> str:
    """Explicit re-link: clears the saved token and reruns the full
    consent flow from scratch. Used after B2-style failures (expired/
    revoked token, wrong account) that the automatic 401 refresh in
    _spotify_player_call can't fix on its own."""
    try:
        if os.path.exists(SPOTIFY_TOKEN_PATH):
            os.remove(SPOTIFY_TOKEN_PATH)
    except Exception as exc:
        return f"Could not clear the saved Spotify connection: {_fmt_err(exc)}"
    if status_cb:
        status_cb("Reconnecting Spotify — I've opened the login page.")
    try:
        spotify_authorize()
    except Exception as exc:
        print(f"[Kogane] Spotify reconnect failed: {_fmt_err(exc)}", flush=True)
        return f"Spotify reconnect failed: {_fmt_err(exc)}"
    if status_cb:
        status_cb("Spotify reconnected.")
    return "Spotify reconnected — try that again."

def _spotify_api(method: str, path: str, token: str, params: dict = None,
                  json_body: dict = None, timeout: int = 8):
    """Thin Web API wrapper — returns (http_status, parsed_json_body).
    HTTPError is caught so callers can branch on status without a
    try/except at every call site."""
    url = f"https://api.spotify.com/v1{path}"
    if params:
        url += "?" + _uparse.urlencode(params)
    data = json.dumps(json_body).encode() if json_body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            try:
                parsed = json.loads(raw) if raw else {}
            except Exception:
                # Some player endpoints (e.g. PUT /me/player/play with no
                # body) have been observed returning 200 with an opaque
                # non-JSON token body instead of the documented 204 — the
                # call still succeeded, so don't crash on it.
                parsed = {}
            return r.status, parsed
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw) if raw else {}
        except Exception:
            parsed = {}
        return exc.code, parsed

def _spotify_devices(token: str) -> list:
    status, data = _spotify_api("GET", "/me/player/devices", token)
    return data.get("devices", []) if status == 200 else []

def _spotify_ensure_active_device(token: str, exclude_device_id: str | None = None) -> str | None:
    """GET devices; if none, launch the Spotify app and poll every 2s for
    up to 10s. If devices exist but none is active, transfer playback to
    the first one. Returns a device_id, or None if no device ever appears.

    exclude_device_id: SPOTIFY NO-DEVICE RECOVERY — passed by
    _spotify_player_call's own 404 handler with the device_id that JUST
    404'd. Without this, a device that Spotify's API still lists (and
    sometimes still flags is_active=True) despite the client behind it
    being gone gets picked AGAIN on the "retry" — same stale device, same
    404, no real recovery ever happens even though Spotify visibly
    launched (the reported bug: 'no retry-after-open'). Excluding it
    forces this call to either pick a genuinely different device or fall
    through to the launch+poll path for a fresh one."""
    devices = [d for d in _spotify_devices(token) if d.get("id") != exclude_device_id]
    if not devices:
        tool_open_app("spotify")
        for _ in range(5):
            _time.sleep(2)
            devices = [d for d in _spotify_devices(token) if d.get("id") != exclude_device_id]
            if devices:
                break
    if not devices:
        return None

    active = next((d for d in devices if d.get("is_active")), None)
    if active:
        return active["id"]

    device_id = devices[0]["id"]
    _spotify_api("PUT", "/me/player", token,
                 json_body={"device_ids": [device_id], "play": False})
    _time.sleep(1.0)
    return device_id

# PLAY VERIFIER (COMPOUND HONESTY ticket, FIX B): PUT /me/player/play
# returning 2xx only means Spotify ACCEPTED the command — it has been
# observed returning 204 spuriously right after a play request even
# when playback hasn't actually started yet, or starts a different item
# than requested (a stale device transfer still settling). Polling GET
# /me/player briefly confirms the ACTUAL playing item/context before
# ever calling the outcome CONFIRMED; each attempt is logged so which
# verifier confirmed (or didn't) an action is visible in the log, not
# guessed at from the reply text.
_SPOTIFY_VERIFY_RETRIES = 3
_SPOTIFY_VERIFY_DELAY_S = 0.6

def _spotify_verify_now_playing(token: str, expected_uri: str, match_context: bool = False) -> bool:
    """expected_uri: the specific spotify:track:<id> (kind='track', even
    one played via an album context+offset — the TRACK is what was
    actually requested) or spotify:{kind}:<id> context (album/artist/
    playlist plays, match_context=True) that should now be playing.
    Returns True the moment a poll confirms is_playing AND the matching
    URI equals expected_uri; False if nothing confirms it within the
    (brief, per the ticket) retry budget — that's an honest miss, not a
    failure verdict of its own (the play call's own 2xx already proved
    Spotify accepted the command; the caller decides CONFIRMED vs
    UNVERIFIED from this return value)."""
    for attempt in range(1, _SPOTIFY_VERIFY_RETRIES + 1):
        _time.sleep(_SPOTIFY_VERIFY_DELAY_S)
        status, data = _spotify_api("GET", "/me/player", token)
        if status == 200 and data:
            actual = ((data.get("context") or {}).get("uri") if match_context
                      else (data.get("item") or {}).get("uri"))
            playing = bool(data.get("is_playing"))
            print(f"[Kogane] spotify play verify attempt {attempt}/{_SPOTIFY_VERIFY_RETRIES}: "
                  f"is_playing={playing} actual={actual!r} expected={expected_uri!r}", flush=True)
            if playing and actual == expected_uri:
                return True
    return False

def _spotify_player_call(action: str, method: str, path: str, token: str,
                          params: dict = None, json_body: dict = None,
                          device_id: str | None = None) -> tuple:
    """One Spotify player-control call, with the device PINNED explicitly
    (an account's 'active' device can report is_active while the client
    behind it is actually gone — the diagnosed cause of 'skip' printing
    success while the track never changes: the implicit 'current device'
    Spotify falls back to without a device_id can be that stale session).
    Recovers up to once each from:
      - a brief post-command 403 ("Restriction violated") while player
        state settles (e.g. 'pause' fired right after 'next');
      - an expired token (401 — refresh and retry);
      - a stale/vanished device (404 — rediscover+transfer and retry).
    Prints the exact status/body on every call that still fails after
    recovery, so the real cause is never swallowed by a caller-level
    success message. Returns (final_status, final_resp_body)."""
    if device_id is None:
        device_id = _spotify_ensure_active_device(token)
        if device_id is None:
            print(f"[Kogane] spotify {action} failed: no active device found", flush=True)
            return 0, {}

    def _call(tok, dev):
        p = dict(params or {})
        p["device_id"] = dev
        return _spotify_api(method, path, tok, params=p, json_body=json_body)

    status, resp = _call(token, device_id)

    if status == 403 and "restriction" in str((resp or {}).get("error", {}).get("message", "")).lower():
        _time.sleep(0.8)
        status, resp = _call(token, device_id)

    if status == 401:
        print(f"[Kogane] spotify {action} failed: 401 {json.dumps(resp)[:200]} "
              f"— refreshing token and retrying", flush=True)
        tok_data = _load_spotify_user_token()
        if tok_data and tok_data.get("refresh_token"):
            try:
                refreshed = _spotify_refresh_token(tok_data["refresh_token"])
                _save_spotify_user_token(refreshed)
                token = refreshed["access_token"]
                status, resp = _call(token, device_id)
            except Exception as exc:
                print(f"[Kogane] spotify {action} token refresh failed: {_fmt_err(exc)}", flush=True)

    if status == 404:
        print(f"[Kogane] spotify {action} failed: 404 {json.dumps(resp)[:200]} "
              f"— rediscovering device (excluding the stale one) and retrying", flush=True)
        # exclude_device_id: this exact device_id just 404'd — never let
        # rediscovery hand it straight back (a stale-but-still-listed
        # device can report is_active=True), or the "retry" just repeats
        # the same failed call against the same dead device.
        new_device_id = _spotify_ensure_active_device(token, exclude_device_id=device_id)
        if new_device_id:
            device_id = new_device_id
            status, resp = _call(token, device_id)

    if status not in (200, 202, 204):
        print(f"[Kogane] spotify {action} failed: {status} {json.dumps(resp)[:200]}", flush=True)

    return status, resp

def _spotify_media_action(action: str, token: str) -> str | None:
    """Returns a result string on success, or None to signal the caller
    should fall back (no active playback context, or _spotify_player_call's
    recovery chain was exhausted — status/body already printed there).
    Each action hits its own deterministic endpoint — no GET-then-guess
    toggling — so the result text can honestly say what happened."""
    if action == "next":
        status, _ = _spotify_player_call(action, "POST", "/me/player/next", token)
        return "Skipped to next track." if status in (200, 202, 204) else None
    if action == "previous":
        status, _ = _spotify_player_call(action, "POST", "/me/player/previous", token)
        return "Skipped to previous track." if status in (200, 202, 204) else None
    if action == "pause":
        status, _ = _spotify_player_call(action, "PUT", "/me/player/pause", token)
        return "Paused." if status in (200, 202, 204) else None
    if action == "play":
        status, _ = _spotify_player_call(action, "PUT", "/me/player/play", token)
        return "Resumed playback." if status in (200, 202, 204) else None
    if action in ("volume_up", "volume_down", "mute", "unmute"):
        status, data = _spotify_api("GET", "/me/player", token)
        if status != 200 or not data:
            print(f"[Kogane] spotify {action} failed: {status} "
                  f"{json.dumps(data)[:200]}", flush=True)
            return None   # no active playback context
        device = data.get("device") or {}
        current = device.get("volume_percent")
        if current is None:
            return None
        if action == "mute":
            new_volume = 0
        elif action == "unmute":
            new_volume = 50   # no pre-mute level is tracked; a sane default
        elif action == "volume_up":
            new_volume = min(100, current + 10)
        else:
            new_volume = max(0, current - 10)
        s, _ = _spotify_player_call(action, "PUT", "/me/player/volume", token,
                                     params={"volume_percent": new_volume},
                                     device_id=device.get("id"))
        if s not in (200, 202, 204):
            return None
        if action == "mute":
            return "Muted."
        if action == "unmute":
            return f"Unmuted (volume {new_volume}%)."
        return f"Volume set to {new_volume}%."
    return None

TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "open_app",
        "description": "Open an application on the player's Windows PC by name (e.g. chrome, notepad, spotify, steam, discord, vs code).",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "App name to open"}},
            "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "search_web",
        "description": "LAST RESORT ONLY: opens a Google results page in the browser. Never use this to find or open a specific page — use web_answers to find URLs and open_url to open them.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "open_url",
        "description": "Open a specific URL directly in the player's browser. Use when the player provides or references an exact link. Do NOT use search_web for URLs. NEVER use this to create a calendar event (e.g. a calendar.google.com/calendar/render link) — that always goes through create_calendar_event, which builds the link correctly (all-day/timezone/recurrence) and reports it honestly; this tool has no such handling.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"}}, "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "play",
        "description": "Play something — a song, artist, album, playlist, or a specific video. You never pick Spotify vs YouTube yourself: Kogane decides that from the request's own wording (a bare 'play X' is audio via Spotify; 'video'/'youtube'/'watch'/'clip' anywhere, or 'X on youtube', routes to a specific YouTube video instead). Only set platform explicitly if you're resolving a vague follow-up ('the video'/'that video'/'another one') whose destination isn't in THIS message's own words but is clear from what was just discussed. Only report playback as started if the tool result explicitly says 'Now playing', 'Playing more', or names the video's real title — a track/search page merely opening is not playback starting; say exactly that instead. kind='track' (default, Spotify only) plays one song; 'album'/'artist'/'playlist' play the whole context (required for 'play her latest album', 'play <artist>'s discography' — never approximate an album request with a single track). For a genuinely vague Spotify-shaped request with no inferable artist/song ('play something', 'play an album' with no subject in context) — CALL THIS IMMEDIATELY with kind='recent' and an empty query; do NOT ask the player what to play first. action='play' (default) starts playback immediately — call this AT MOST ONCE per turn for Spotify, a second one will be rejected; YouTube video calls have no such cap. action='queue' (Spotify only) adds track(s) to the CURRENT queue WITHOUT interrupting what's playing — 'queue X', 'play X next', 'add X to the queue'; up to 5 queue calls per turn. count (queue only, default 1, max 5) queues that many of the resolved artist's top tracks ('queue three asake songs' -> query='asake', count=3 — the NUMBER as an integer in count, never spelled out inside query). Only report a queue as successful if the result explicitly says 'Queued'. Resolve a vague 'the video'/'that video' or music pronoun ('her latest album') from what was just discussed or opened this turn — never search the literal placeholder words.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Song, artist, album, playlist name, or video subject. Leave empty when kind='recent'."},
            "platform": {"type": "string", "enum": ["", "spotify", "youtube"], "default": "",
                         "description": "Only set this to resolve a vague follow-up whose destination isn't stated in this message's own words. Leave blank for an ordinary request — Kogane reads the destination from the wording itself."},
            "kind": {"type": "string", "enum": ["track", "album", "artist", "playlist", "top_track", "recent"], "default": "track",
                     "description": "Spotify only — ignored for a video request."},
            "action": {"type": "string", "enum": ["play", "queue"], "default": "play",
                       "description": "Spotify only — ignored for a video request."},
            "count": {"type": "integer", "description": "Queue only: how many tracks to queue (max 5).", "default": 1}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "get_current_time",
        "description": "Get the current local date and time. The system prompt's CURRENT CONTEXT block already carries NOW — answer casual time/date questions ('what day is it', 'is it friday') from that directly, no call needed. Call this only when precision matters for scheduling (computing a reminder's fire time, a relative calendar date).",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "set_reminder",
        "description": "Set a reminder that fires while Kogane is running. Kogane will announce the message when it fires. Give 'minutes' whenever the player states or implies a specific time (call get_current_time first to compute it for anything absolute like 'at 5pm' or 'tomorrow at noon'). If the player gave ONLY a day with no specific time at all ('tomorrow', 'later today', or nothing) omit minutes and pass 'day' instead — a sensible default time is used and disclosed to the player, never silently guessed.",
        "parameters": {"type": "object", "properties": {
            "minutes": {"type": "number", "description": "Minutes from now (can be fractional) — ALWAYS convert to minutes yourself. Delay units matter: '3 sec'/'3 seconds' is 3 seconds = 0.05, NOT 3 minutes; '2 hours' is 120; '20 minutes' is 20. Omit ONLY when no specific time was given — use 'day' in that case instead."},
            "message": {"type": "string"},
            "day": {"type": "string", "enum": ["today", "tomorrow"],
                    "description": "Use instead of minutes when only a day is known, no specific time — defaults to a sensible morning time on that day."},
            "time_answer": {"type": "string",
                             "description": "Only set this when directly answering a 'What time?' question Kogane just asked (a bucket word like 'morning'/'afternoon'/'tonight', or an explicit time like '7pm') — never on a fresh request."},
            "message_answer": {"type": "string",
                                "description": "Only set this when directly answering a 'What should the reminder say?' question Kogane just asked — never on a fresh request."}},
            "required": ["message"]}}},
    {"type": "function", "function": {
        "name": "create_calendar_event",
        "description": "Add events, birthdays, appointments to the player's real calendar, using whichever calendar provider they've chosen (see set_calendar_provider) — including Google Calendar. This is the ONLY way to create a calendar event, on ANY provider: NEVER call open_url with a hand-built calendar.google.com link instead — a self-built URL skips the all-day/timezone/recurrence handling this tool does correctly and this tool alone knows how to build that link right. Birthdays/anniversaries: all_day=true, yearly=true. Call get_current_time first for relative dates. If no provider has been chosen yet, this returns a question asking the player to pick one — relay that question, then call set_calendar_provider once they answer.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"},
            "date": {"type": "string", "description": "YYYY-MM-DD"},
            "time_": {"type": "string", "description": "HH:MM, 24-hour. Omit for all-day events."},
            "duration_minutes": {"type": "integer", "default": 60},
            "all_day": {"type": "boolean", "default": False,
                        "description": "True for birthdays/anniversaries/all-day events."},
            "yearly": {"type": "boolean", "default": False,
                       "description": "True to repeat annually (birthdays, anniversaries)."},
            "details": {"type": "string", "description": "Optional description/notes for the event."},
            "location": {"type": "string", "description": "Optional location for the event."}},
            "required": ["title", "date"]}}},
    {"type": "function", "function": {
        "name": "delete_calendar_event",
        "description": "Delete an existing calendar event by title (and optionally its date, to disambiguate). This is IRREVERSIBLE, so calling it only ever requests confirmation — a Cancel/Delete prompt appears for the player to click directly; it never actually deletes yet. Call it exactly ONCE per request and then stop — the confirm or cancel happens in the UI, not through you. Real deletion only works for events saved directly to Outlook; for other calendar providers this honestly says the player needs to remove it themselves.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"},
            "date": {"type": "string", "description": "YYYY-MM-DD, optional — narrows the match when the player gave a date."}},
            "required": ["title"]}}},
    {"type": "function", "function": {
        "name": "set_calendar_provider",
        "description": "Set which calendar the player wants create_calendar_event to use. Call this when the player answers a 'which calendar should I use' question, or proactively says to switch calendars (e.g. 'use google calendar', 'switch my calendar to outlook').",
        "parameters": {"type": "object", "properties": {
            "provider": {"type": "string", "enum": ["outlook", "ics", "google"],
                         "description": "outlook = Outlook desktop app; ics = a calendar file opened in the default calendar app; google = Google Calendar in the browser."}},
            "required": ["provider"]}}},
    {"type": "function", "function": {
        "name": "web_answers",
        "description": "Search the web (DuckDuckGo) and get result snippets to ANSWER a question with cited sources. Use for current events, news, prices, exchange rates, sports scores, or anything time-sensitive or unknown. Returns information to you; does not open a browser. NEVER use this to find songs, albums, artists, or playlists — Spotify search inside play is the source of truth for music; call play directly instead of searching the web first.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"},
            "freshness": {"type": "string", "enum": ["d", "w", "m", ""],
                          "description": "Limit result age: d=day, w=week, m=month. Empty = any time."}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "research",
        "description": "Deep, multi-source research: decomposes the question into several "
                        "sub-searches, fetches and reads the actual pages (not just search "
                        "snippets), and synthesizes ONE cited answer. Use for research/"
                        "thorough/accurate/detailed requests — lyrics meaning, in-depth "
                        "explanations, comparisons, anything asking for sources/citations — "
                        "instead of a single web_answers call. Slower than web_answers "
                        "(multiple real page fetches), so only use it when the request "
                        "actually calls for that depth. If it finds nothing usable, say so "
                        "honestly — never fill in an answer from memory.",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string"},
            "depth": {"type": "string", "enum": ["normal", "deep"], "default": "normal",
                      "description": "'deep' runs more sub-searches and fetches more pages "
                                     "— only use when the player explicitly wants exhaustive "
                                     "research; 'normal' is the default for everything else."}},
            "required": ["question"]}}},
    {"type": "function", "function": {
        "name": "remember_fact",
        "description": "Save a fact about the player to PERMANENT memory (survives restarts). Use when the player says 'remember ...' or shares a durable preference, project, or detail worth keeping.",
        "parameters": {"type": "object", "properties": {
            "fact": {"type": "string", "description": "One concise sentence."}},
            "required": ["fact"]}}},
    {"type": "function", "function": {
        "name": "forget_fact",
        "description": "Delete permanently remembered facts matching a keyword. Use when the player says 'forget ...'.",
        "parameters": {"type": "object", "properties": {
            "keyword": {"type": "string"}}, "required": ["keyword"]}}},
    {"type": "function", "function": {
        "name": "read_clipboard",
        "description": "Read the player's current clipboard text. Use when they reference 'what I copied' or ask about clipboard contents.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "media_control",
        "description": "Control playback: play, pause, next, previous, volume_up, volume_down, mute, unmute. If Spotify is connected, every action goes through the Spotify Web API (works even if Spotify isn't the focused window); otherwise falls back to system media keys, which only affect whatever app currently has media focus. If the result says to say 'reconnect spotify', call reconnect_spotify next.",
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["play", "pause", "next", "previous", "volume_up", "volume_down", "mute", "unmute"]}},
            "required": ["action"]}}},
    {"type": "function", "function": {
        "name": "reconnect_spotify",
        "description": "Re-link the player's Spotify account: clears the saved connection and reruns the one-time login. Use only when the player explicitly says 'reconnect spotify', or after a media_control/play result told them to say it.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "view_screen",
        "description": "Let Kogane see the player's screen: opens a region selector so the player snips the area to look at. Use whenever the player asks about the screen, an error they can see, or anything visible.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "send_email",
        "description": "Send an email via Gmail. This is IRREVERSIBLE, so calling it "
                        "only ever requests confirmation — a Cancel/Send prompt appears "
                        "for the player to click directly; it never actually sends yet. "
                        "Call it exactly ONCE per request and then stop — the confirm or "
                        "cancel happens in the UI, not through you, so never call this "
                        "again 'to confirm' or because the player said yes in chat.",
        "parameters": {"type": "object", "properties": {
            "to": {"type": "string", "description": "Recipient email address"},
            "subject": {"type": "string"},
            "body": {"type": "string"}},
            "required": ["to", "subject", "body"]}}},
    {"type": "function", "function": {
        "name": "compose_email",
        "description": "Write an email's subject and body and show them directly — call "
                        "this right away for 'write me an email'/'draft an email'/'just "
                        "write it'/'I'll send it myself', even with NO recipient known "
                        "yet. Leave 'to' blank in that case — never delay the call to ask "
                        "for an address first, and never refuse to call this tool just "
                        "because you don't have one. When a recipient IS known (or "
                        "resolves from a saved contact), it additionally opens the "
                        "player's default mail app pre-filled so they can review and send "
                        "it themselves — never sends anything itself. The recipient MUST "
                        "be a full email address (name@domain.tld) — if the player named "
                        "someone specific but only gave a partial address or an "
                        "unresolvable name, ask for the real address (that's only needed "
                        "to OPEN the draft, not to write it). If a previous call to this "
                        "tool just returned and the player then says 'use gmail' or gives "
                        "an address, call it again with the SAME subject/body and the new "
                        "to/provider='gmail'.",
        "parameters": {"type": "object", "properties": {
            "to": {"type": "string", "description": "Recipient email address, if known. "
                                                      "Leave blank to just draft the text "
                                                      "with no address required."},
            "subject": {"type": "string"},
            "body": {"type": "string"},
            "provider": {"type": "string", "enum": ["default", "gmail"], "default": "default",
                         "description": "'gmail' opens Gmail's web compose in the browser "
                                        "instead of the desktop mail app — only use this "
                                        "when the player explicitly says 'use gmail' after "
                                        "the default path."}},
            "required": ["subject", "body"]}}},
    {"type": "function", "function": {
        "name": "start_with_windows",
        "description": "Create a Startup-folder shortcut so Kogane launches automatically when the player signs in to Windows. Use when the player asks Kogane to always run, start automatically, or start with Windows.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "add_contact",
        "description": "Save a contact (name + phone/email/preferred app) so calls can reference them by name later. Use when the player says 'save this contact', shares a name with a number/email, or after start_call/find_contact said a name isn't saved and the player then gives the number.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"},
            "phone": {"type": "string", "description": "Any format — normalized to E.164 where possible."},
            "email": {"type": "string"},
            "preferred_app": {"type": "string", "enum": ["teams", "skype", "zoom", "whatsapp", "tel", ""],
                              "description": "Default call app for this contact, if the player names one."}},
            "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "find_contact",
        "description": "Look up saved contacts by name (fuzzy match) — use to check whether someone is saved before calling, or to answer 'do I have X saved'.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "list_contacts",
        "description": "List all saved contacts by name. Use when the player asks who's saved.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "read_contacts_csv",
        "description": "Import contacts from a CSV file (needs a name column; phone/email columns optional) the player names a path to.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "start_call",
        "description": "Start or open a call with a saved contact (by name) or a raw phone number. Teams/Skype/Zoom/the phone dialer are DIRECT — the call itself starts. WhatsApp only OPENS the chat (WhatsApp has no direct-call link) — the player still taps the call button themselves; never say 'calling' for WhatsApp. If no app is given, uses the contact's preferred_app, or asks which app. If the name isn't a saved contact, this asks for the number — NEVER invent one.",
        "parameters": {"type": "object", "properties": {
            "contact_or_number": {"type": "string", "description": "A saved contact's name, or a raw phone number."},
            "app": {"type": "string", "enum": ["teams", "skype", "zoom", "whatsapp", "tel", ""],
                    "description": "Explicit app choice if the player named one (e.g. 'on teams', 'via whatsapp')."}},
            "required": ["contact_or_number"]}}},
    {"type": "function", "function": {
        "name": "create_document",
        "description": "Create a real Word (.docx), PDF, or text document with content the player specifies, save it, and open it. Use this when they ask you to WRITE or CREATE a document/file — not open_app, which only launches Word empty. Properly arranged output (real headings, indented lists) on every format — never fake a bullet with a manual '- ' inside a plain paragraph. For content longer than ~600 words, write a concise version — the player can ask to expand sections.",
        "parameters": {"type": "object", "properties": {
            "filename": {"type": "string", "description": "Desired file name (extension optional)"},
            "content": {"type": "string", "description": "Simple markdown, the SAME convention for every format: '# heading' for a title, '## heading' for a subheading, '- item' or '* item' for a bullet list, '1. item' for a numbered list (consecutive list lines group into one list), blank lines separate blocks, anything else is a plain paragraph."},
            "doc_type": {"type": "string", "enum": ["docx", "txt", "pdf"], "default": "docx"}},
            "required": ["filename", "content"]}}},
    {"type": "function", "function": {
        "name": "read_document",
        "description": "Read back the text content of a document (.docx, .pdf, or .txt) that Kogane or the player created — use this to summarize, quote, or check a document before talking about it or editing it. Restricted to the app's own documents folder, or an existing absolute path the player names.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Filename (resolved against the documents folder) or a full absolute path."}},
            "required": ["path"]}}},
]

# ── TOOL-SCHEMA GATING (context diet) ────────────────────────────────
# Every schema sent to the model costs input tokens on every turn, even
# when irrelevant. CORE tools cover the common always-useful actions;
# everything else is only attached when the message plausibly needs it,
# via a cheap keyword/regex gate — cuts schema count (and latency) on
# short/smalltalk turns without ever hiding a tool the model needs.
TOOL_SPECS_BY_NAME = {spec["function"]["name"]: spec for spec in TOOL_SPECS}

_CORE_TOOL_NAMES = (
    "get_current_time", "web_answers", "open_url", "open_app",
    "view_screen", "remember_fact",
)

# (regex, tool names to attach when it matches) — checked case-insensitively
# against the player's message. reconnect_spotify rides with the music gate
# (its own trigger phrase contains "spotify"); start_with_windows gets its
# own narrow gate since it's not covered by any of the named groups.
# Every keyword/phrase is \b-bounded — a bare substring match would fire on
# "play" inside "display", "event" inside "eventually", "forget" inside
# "unforgettable", etc. min/hour are expanded to their plural/-ute forms so
# bounding the match doesn't silently drop "10 minutes" (only "10 min"
# would still match a bare, non-pluralized keyword).
#
# BUG A: "set an evet on the 27th july" dropped every calendar schema — the
# literal keyword "event" doesn't survive a 1-char typo/drop. Primary
# keywords now flex a few trailing chars (calend[a-z]{0,4} catches
# "calendar"/"calendars"/"calender"; even?t[a-z]{0,4} catches "event(s)"
# AND "evet" — the '?' absorbs a dropped middle letter, not just a
# trailing one — while \b on both ends still excludes "eventually",
# "even", "every", "prevent"). The calendar gate additionally recognizes
# a bare date (month name + day or day + month, with or without an
# ordinal suffix) even with no other calendar word in the message at all.
_MONTH_NAMES_RE = (
    r"january|february|march|april|may|june|july|august|september|"
    r"october|november|december"
)
_TOOL_GATES = (
    (re.compile(
        r"\b(?:music|play|son[a-z]{0,2}|album|spotif[a-z]{0,2}|volume|pause|skip|"
        r"track|artist|popular|hits?|banger|queue)\b|"
        r"\btop\s+(?:song|track)s?\b|"
        # QUEUE SUPPORT: "up next"/"add X to the queue" name no other
        # keyword above at all ("up", "add", "next" aren't music words on
        # their own) — matched as explicit phrases, not bare words.
        r"\bup\s+next\b|\badd\b.*\bto\s+(?:the\s+)?queue\b|"
        # "by Asake"-style attribution — deliberately case-SENSITIVE on the
        # name (scoped (?-i:...) inside an otherwise case-insensitive
        # pattern) so it catches "something by Burna Boy" without also
        # firing on ordinary lowercase "by" prepositions ("sent by email",
        # "surprised by the news"). Self-heal (see _self_heal_tools) is
        # the backstop for whatever this — or any other gate — still misses.
        r"\bby\s+(?-i:[A-Z])[A-Za-z'.-]*\b",
        re.IGNORECASE),
     ("play", "media_control", "reconnect_spotify")),
    # YOUTUBE PLAY-VIDEO ticket, FIX B: attaches play's schema whenever the
    # message names video/YouTube/watch/clip, independent of whether
    # "play" itself is present (e.g. "watch a video about X"). Same
    # single "play" tool as the music gate above — TOOL COUNT REDUCTION
    # ticket, FIX A merged play_music/play_video into one schema; both
    # gates attaching the same name is fine, _select_tool_specs dedupes.
    (re.compile(r"\b(?:video|videos|youtube|watch|clip|clips)\b", re.IGNORECASE),
     ("play",)),
    (re.compile(r"\b(?:remin[a-z]{0,4}|timer|alert)\b|"
                r"\bin\s+\d+\s*(?:min(?:ute)?s?|hours?)\b", re.IGNORECASE),
     ("set_reminder",)),
    (re.compile(rf"\b(?:calend[a-z]{{0,4}}|even?t[a-z]{{0,4}}|meeting|birthday|"
                rf"schedule|appointment)\b|"
                rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{_MONTH_NAMES_RE})\b|"
                rf"\b(?:{_MONTH_NAMES_RE})\s+\d{{1,2}}(?:st|nd|rd|th)?\b",
                re.IGNORECASE),
     ("create_calendar_event", "set_calendar_provider", "delete_calendar_event")),
    (re.compile(r"\b(?:emai[a-z]{0,3}|mail|draft)\b|\bsend\b.*\bto\b", re.IGNORECASE),
     ("send_email", "compose_email")),
    (re.compile(r"\b(?:docum[a-z]{0,5}|docx|pdf|note[a-z]{0,3})\b|\bword\s+file\b|"
                r"\btxt\s+file\b|\bwrite\b.*\b(?:file|doc)\b", re.IGNORECASE),
     ("create_document", "read_document")),
    (re.compile(r"\b(?:clipb[a-z]{0,5}|copied)\b|\bwhat\s+did\s+i\s+copy\b", re.IGNORECASE),
     ("read_clipboard",)),
    (re.compile(r"\bforget\b", re.IGNORECASE),
     ("forget_fact",)),
    (re.compile(r"\bgoogle\b|\bsearch\s+in\s+browser\b", re.IGNORECASE),
     ("search_web",)),
    (re.compile(r"\bstart(?:up)?\s+with\s+windows\b|\bstart\s+automatically\b|"
                r"\brun\s+at\s+startup\b|\blaunch\s+at\s+(?:startup|boot|sign ?in)\b",
                re.IGNORECASE),
     ("start_with_windows",)),
    # DEEP RESEARCH TOOL: same research-shaped gate as the web_answers
    # prefetch (_RESEARCH_SHAPED_RE, see its own comment) — a request
    # that's already forced through a real search deserves the research
    # tool's schema attached too, in case one prefetch call isn't enough.
    (_RESEARCH_SHAPED_RE, ("research",)),
    # CONTACTS + CALL LAUNCHING
    (re.compile(r"\bcontacts?\b|\bcalls?\b|\bdial(?:l?ing)?\b|\bphone\b|"
                r"\bwhatsapp\b|\bteams\b|\bskype\b|\bzoom\b|\bnumbers?\b",
                re.IGNORECASE),
     ("add_contact", "find_contact", "list_contacts", "read_contacts_csv", "start_call")),
)

# Heuristic safety valve: if the model claims it lacks a capability the
# player just asked for, that's a sign a gate was too narrow — log it so
# gates can be tuned instead of silently failing the request forever.
# Two independent patterns: the original generic capability-denial phrasing
# ("I don't have/support/access..."), plus BUG A's specific miss — a blunt
# "can't/cannot/unable to <verb>" refusal of an action Kogane actually has
# a tool for (create/set/open/play/send/remind), which the first pattern
# doesn't catch (e.g. "I can't create calendar events").
_GATE_MISS_RE = re.compile(
    r"\bi (?:don't|do not|can't|cannot)\s+(?:have|support|do that|access)\b|"
    r"\b(?:can't|cannot|unable to)\b.{0,40}\b(?:create|set|open|play|send|remind)\b",
    re.IGNORECASE)

def _match_gated_tool_names(message: str) -> set:
    """Pure: which gated tool names the message's OWN keywords match —
    no carry-over. Used both by _select_tool_specs (this turn's schemas)
    and by ask_groq (to decide what to carry into the NEXT turn)."""
    matched = set()
    for rx, gated_names in _TOOL_GATES:
        if rx.search(message or ""):
            matched.update(gated_names)
    return matched

def _select_tool_specs(message: str, carry_forward=()) -> list:
    """CORE tools + whatever the message's own keywords gate-match +
    carry_forward (multi-turn carry-over, opt-in — ask_groq passes the
    PREVIOUS turn's own matches here, e.g. a bare "yes" confirming a
    create_document offer needs create_document attached even though
    "yes" alone matches no gate). Every existing call site that omits
    carry_forward behaves exactly as before — this is additive."""
    names = list(_CORE_TOOL_NAMES)
    for n in _match_gated_tool_names(message):
        if n not in names:
            names.append(n)
    for n in carry_forward:
        if n not in names:
            names.append(n)
    # PROMPT CACHE ALIGNMENT (SP3): a stable sort by name, not gate-match/
    # set-iteration order (CORE_TOOL_NAMES and _match_gated_tool_names
    # both go through a set — insertion order isn't guaranteed) — so the
    # SAME gated tool set serializes identically every request and never
    # shuffles the cached prefix out from under itself.
    return [TOOL_SPECS_BY_NAME[n] for n in sorted(names)]

def _log_gate_miss_if_needed(user_message: str, reply: str) -> None:
    if _GATE_MISS_RE.search(reply or ""):
        print(f"[Kogane] gate miss: {user_message!r}", flush=True)

# ── SELF-HEALING GATES ───────────────────────────────────────────────
# Evidence: a gate miss doesn't just make the model apologize (the
# _GATE_MISS_RE case above) — sometimes the model correctly recognizes
# it needs a tool that was never attached, tries to call it anyway, and
# Groq rejects the whole round with a 400 "tool_use_failed" error. That
# error's own failed_generation names the tool it choked on — no need to
# guess from the reply text, or worse, blindly retry the identical
# request (which fails again for the identical reason, wasting a full
# extra round-trip). This is the definitive version of a gate miss: the
# API itself is telling us which schema was missing.

def _find_gated_group_for_tool(tool_name: str) -> tuple | None:
    """The _TOOL_GATES tuple of tool names that would have attached
    `tool_name`, or None if it's not a gated tool at all (already core,
    or unrecognized)."""
    for _rx, names in _TOOL_GATES:
        if tool_name in names:
            return names
    return None

def _extract_tool_use_failed_error(exc: Exception) -> dict | None:
    """The raw tool_use_failed error dict (message/code/failed_generation),
    normalized across the two body shapes Groq actually uses — confirmed
    against the real API, not assumed: a streaming round's mid-stream
    error (groq.APIError) carries a FLAT body ({"code": "tool_use_failed",
    "failed_generation": ..., ...}), while a non-streaming round's error
    (groq.BadRequestError) nests it one level under "error" ({"error":
    {"code": ..., "failed_generation": ...}}). None if exc isn't this
    error at all."""
    body = getattr(exc, "body", None)
    if not isinstance(body, dict):
        return None
    error = body.get("error") if isinstance(body.get("error"), dict) else body
    if error.get("code") != "tool_use_failed":
        return None
    return error

def _extract_tool_use_failed(exc: Exception) -> tuple[str, str] | None:
    """If exc is a Groq 400 tool_use_failed error, returns (tool_name,
    message) — tool_name found by matching every known tool name against
    the error's own failed_generation text, message from the error's own
    short description. None for any other exception shape, or if no
    known tool name appears in failed_generation."""
    error = _extract_tool_use_failed_error(exc)
    if error is None:
        return None
    failed_generation = str(error.get("failed_generation") or "")
    message = str(error.get("message") or "") or _fmt_err(exc)
    for name in TOOL_SPECS_BY_NAME:
        if name in failed_generation:
            return name, message
    return None

def _is_truncated_tool_call(exc: Exception) -> bool:
    """A tool_use_failed error whose failed_generation is present but
    isn't valid JSON AND doesn't even end with a closing brace — the
    cheap, reliable signature of hitting max_tokens mid-argument (e.g.
    create_document's own content argument cut off mid-string), distinct
    from a missing-tool gate miss (that failed_generation IS parseable
    JSON; _self_heal_tools handles that case, not this one)."""
    error = _extract_tool_use_failed_error(exc)
    if error is None:
        return False
    failed_generation = str(error.get("failed_generation") or "").strip()
    if not failed_generation:
        return False
    try:
        json.loads(failed_generation)
    except (json.JSONDecodeError, ValueError):
        return not failed_generation.endswith("}")
    return False   # valid JSON — not a truncation, some other cause

def _self_heal_tools(exc: Exception, tools: list) -> list | None:
    """If exc is a tool_use_failed error naming a tool from a known
    gated group that ISN'T already attached, returns tools WIDENED with
    that whole group added, having printed the self-heal line (which
    doubles as the definitive gate-miss log — this is a stronger signal
    than the reply-text heuristic in _log_gate_miss_if_needed, since the
    API confirms the exact missing tool). Returns None when there's
    nothing to heal (a different tool_use_failed cause, e.g. bad
    arguments to a tool that WAS attached, or an unrelated exception),
    so the caller falls through to its existing behavior unchanged."""
    found = _extract_tool_use_failed(exc)
    if found is None:
        return None
    tool_name, message = found
    attached = {t["function"]["name"] for t in tools}
    if tool_name in attached:
        return None
    group = _find_gated_group_for_tool(tool_name)
    if group is None:
        return None
    added = [TOOL_SPECS_BY_NAME[n] for n in group if n not in attached]
    if not added:
        return None
    print(f"[Kogane] gate self-heal: +{','.join(group)} ({message[:60]})", flush=True)
    return tools + added

# Last request's (schemas, chars) — read by the GUI's turn-telemetry log
# (perceived-latency work) to name the offender when t_first_token is slow.
# Single-writer-per-turn from the ask_groq round; plain dict assignment is
# safe enough for a diagnostics-only read after the turn completes.
_LAST_REQUEST_TELEMETRY: dict = {}

# Tools whose arguments carry long free-form content (a document body, an
# email body) — these need real headroom or max_tokens=450 truncates the
# JSON mid-string and Groq rejects the whole call as tool_use_failed.
_CONTENT_BEARING_TOOLS = {"create_document", "compose_email", "send_email"}

# BREVITY BY DEFAULT — LENGTH BUDGET BY TURN TYPE: 450 was one flat
# number for every non-content-bearing turn regardless of how much the
# turn actually needs. Empirically verified live (real OpenRouter calls,
# full persona system prompt + core tool schemas, reasoning_effort=
# "low" — this codebase's default): simple/action/math/greeting turns
# finish with reasoning_tokens in the single digits and finish_
# reason="stop", never "length", at 250 — not a truncation risk for
# this tier. Grounded-entity and research-synthesis answers are a
# SEPARATE call path entirely (_synthesize_grounded_reply / tool_
# research's own client.chat.completions.create, not this function) —
# those intentionally stay at their existing max_tokens=900, not the
# nominal 600 this ticket's budget table names, because that 900 was
# raised for a documented reason (STEP 2: a reasoning model's hidden
# channel emptied a 178-fact synthesis at a lower budget) and this same
# ticket's own item 5 says grounded answers must NOT be shortened —
# 900 already exceeds 600, so nothing here is under-budget.
_MAX_TOKENS_DEFAULT = 250      # action confirmations, math, factual lookups, simple Qs
_MAX_TOKENS_CONTENT = 1800

# Ticket text named 800 for this tier; live sweep against the real
# escalated path (CHAT_MODEL_ESCALATED + REASONING_EFFORT_ESCALATED=
# "high") disproved it before it shipped: 6 live "explain ... in detail"
# calls at max_tokens=800 came back truncated (finish_reason="length")
# in 3/6 — reasoning_tokens alone ran 600-798 of the 800 budget, twice
# leaving a fully empty reply and once cutting the answer off mid-
# sentence. A budget sweep (800/1200/1600/2000) found 2000 the first
# value with 0/3 truncations (reasoning still ran 845-887 tokens, but
# with headroom left for a 730-900 char answer). Raised to 2000 rather
# than shipping the ticket's literal number, per section 3 item 5's own
# rule that an "explain in detail" turn must NOT come back short.
_MAX_TOKENS_ESCALATED = 2000   # I3 escalation / explicit "explain in detail"

# GPT-OSS TOOL-LOOP FIDELITY: gpt-oss's Harmony format expects prior
# reasoning preserved across tool-calling rounds within a turn — Groq's
# own agentic examples append the FULL assistant message (content +
# reasoning + tool_calls) back into `messages`, not content-only. A
# lower, fixed temperature also matters specifically on tool-carrying
# requests (steadier argument formatting, fewer malformed-JSON
# tool_use_failed errors); the self-heal retry (already recovering from
# one such failure) drops further still. Plain chat turns (no tools)
# are unaffected — Groq's own default temperature applies.
_TOOL_TEMPERATURE = 0.3
_TOOL_TEMPERATURE_SELF_HEAL = 0.2

# Reasoning captured by the most recent _stream_chat_round/
# _nonstream_chat_round call — read immediately after by the caller that
# reconstructs the assistant message for the next round (see the
# ACTION-TOOLS msgs.append below). Same single-writer-per-turn pattern
# as _LAST_REQUEST_TELEMETRY above.
_LAST_ROUND_REASONING: str = ""

# ── SP1: LATENCY BASELINE + SESSION REPORT ─────────────────────────────
# Aggregates the per-turn telemetry KoganeWindow._log_turn_telemetry
# already computes (t_first_token, t_complete) — this adds turn_type/
# retries_used/model_used facts (set by whichever entry point actually
# runs the turn: ask_groq for chat/tool, _groq_vision for vision, each
# _dispatch_*_fastpath for fast-path) and accumulates a session-wide
# report, in-memory and on an append-only CSV that survives restarts.
# Single-writer-per-turn, same pattern as _LAST_REQUEST_TELEMETRY/
# _LAST_ROUND_REASONING above.
_LAST_TURN_FACTS: dict = {"turn_type": "chat", "retries_used": 0, "model_used": None,
                          "provider_used": None}
_SESSION_TURNS: list = []   # this session's rows, in the order recorded
_FIRST_TOKEN_TARGET_MS = 800
_LATENCY_CSV_PATH = os.path.join(BASE_DIR, "latency_log.csv")
_LATENCY_CSV_FIELDS = ["timestamp", "turn_type", "t_first_token_ms",
                        "t_complete_ms", "retries_used", "model_used"]

def _reset_turn_facts(turn_type: str, model_used: str | None = None,
                       provider_used: str | None = None) -> None:
    global _LAST_TURN_FACTS
    _LAST_TURN_FACTS = {"turn_type": turn_type, "retries_used": 0,
                        "model_used": model_used, "provider_used": provider_used}

def _note_retry() -> None:
    _LAST_TURN_FACTS["retries_used"] = _LAST_TURN_FACTS.get("retries_used", 0) + 1

def _append_latency_csv(row: dict) -> None:
    new_file = not os.path.exists(_LATENCY_CSV_PATH)
    try:
        with open(_LATENCY_CSV_PATH, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=_LATENCY_CSV_FIELDS)
            if new_file:
                writer.writeheader()
            writer.writerow(row)
    except Exception as exc:
        print(f"[Kogane] latency CSV write failed: {_fmt_err(exc)}", flush=True)

def record_turn_latency(turn_type: str, t_first_token_ms: float | None,
                         t_complete_ms: float, retries_used: int,
                         model_used: str | None) -> dict:
    """Pure row-building (no I/O beyond the CSV append) so it's directly
    unit-testable — called once per _on_send-originated turn, right where
    _log_turn_telemetry already gates on _turn_active (never the
    unrelated screen-snip-initiate flow, which isn't part of this
    session's _on_send turns at all)."""
    row = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "turn_type": turn_type,
        "t_first_token_ms": "" if t_first_token_ms is None else round(t_first_token_ms),
        "t_complete_ms": round(t_complete_ms),
        "retries_used": retries_used,
        "model_used": model_used or "",
    }
    _SESSION_TURNS.append(row)
    _append_latency_csv(row)
    return row

def _median(values: list) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2

def _percentile(values: list, pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * (pct / 100)
    f, c = math.floor(k), math.ceil(k)
    if f == c:
        return s[int(k)]
    return s[f] + (s[c] - s[f]) * (k - f)

def build_session_latency_report(rows: list) -> str:
    """Pure aggregation over accumulated turn rows -> the printed report
    text — kept separate from printing so it's directly unit-testable."""
    if not rows:
        return "[Kogane] session latency report: no turns recorded this session."
    by_type: dict = {}
    for r in rows:
        by_type.setdefault(r["turn_type"], []).append(r)
    lines = ["[Kogane] ── session latency report ──"]
    total_retries = 0
    for turn_type in sorted(by_type):
        group = by_type[turn_type]
        firsts = [float(r["t_first_token_ms"]) for r in group
                  if r["t_first_token_ms"] not in (None, "")]
        completes = [float(r["t_complete_ms"]) for r in group]
        retries = sum(int(r["retries_used"]) for r in group)
        total_retries += retries
        over_target = (sum(1 for v in firsts if v > _FIRST_TOKEN_TARGET_MS) / len(firsts) * 100
                       if firsts else 0.0)
        lines.append(
            f"  {turn_type:<10} n={len(group):<3} "
            f"median t_first={_median(firsts):.0f}ms "
            f"median t_complete={_median(completes):.0f}ms "
            f"p95 t_complete={_percentile(completes, 95):.0f}ms "
            f"retries={retries} "
            f"over_{_FIRST_TOKEN_TARGET_MS}ms={over_target:.0f}%")
    lines.append(f"  total turns={len(rows)} total retries={total_retries}")
    return "\n".join(lines)

def print_session_latency_report() -> None:
    print(build_session_latency_report(_SESSION_TURNS), flush=True)

_STATS_FASTPATH_RE = re.compile(r"^kogane\s+stats[.!?]?$", re.IGNORECASE)

def _match_stats_fastpath(text: str) -> bool:
    return bool(_STATS_FASTPATH_RE.match(text.strip()))

def _select_max_tokens(tools: list, escalated: bool = False) -> int:
    """CONFIRMED live: an I3 escalated turn (REASONING_EFFORT_ESCALATED=
    'high' on CHAT_MODEL_ESCALATED) with the DEFAULT 450-token budget
    came back with an EMPTY reply — the higher reasoning effort consumed
    the entire budget on hidden chain-of-thought, leaving nothing for
    the visible answer (same failure mode _MAX_TOKENS_ESCALATED was
    already reserved for, per its own comment, "if/when [I3] exists").
    Content-bearing AND escalated both being true is rare but must not
    under-cut either need — take whichever cap is larger rather than
    assuming content-bearing's 1800 always dominates (it no longer does
    now that _MAX_TOKENS_ESCALATED is 2000)."""
    names = {t.get("function", {}).get("name") for t in tools}
    is_content = bool(names & _CONTENT_BEARING_TOOLS)
    if is_content and escalated:
        tier, cap = "content+escalated", max(_MAX_TOKENS_CONTENT, _MAX_TOKENS_ESCALATED)
    elif is_content:
        tier, cap = "content", _MAX_TOKENS_CONTENT
    elif escalated:
        tier, cap = "escalated", _MAX_TOKENS_ESCALATED
    else:
        tier, cap = "simple", _MAX_TOKENS_DEFAULT
    print(f"[Kogane] length budget: tier={tier} max_tokens={cap}", flush=True)
    return cap

def _log_request_telemetry(msgs: list, tools: list, max_tokens: int,
                            provider: str = CHAT_PROVIDER) -> None:
    try:
        input_chars = sum(len(json.dumps(m, default=str)) for m in msgs)
    except Exception:
        input_chars = 0
    _LAST_REQUEST_TELEMETRY["schemas"] = len(tools)
    _LAST_REQUEST_TELEMETRY["chars"] = input_chars
    _LAST_REQUEST_TELEMETRY["max_tokens"] = max_tokens
    _LAST_REQUEST_TELEMETRY["provider"] = provider
    print(f"[Kogane] request via {provider}: {len(tools)} schemas, "
          f"~{input_chars} input chars, max_tokens={max_tokens}", flush=True)


# ── REMINDER TIME RESOLUTION (assumption disclosure) ────────────────────
_DEFAULT_REMINDER_HOUR = 9   # sensible default clock time when only a day is known

def _format_12h(t: datetime) -> str:
    hour12 = t.hour % 12 or 12
    ampm = "AM" if t.hour < 12 else "PM"
    return f"{hour12}:{t.minute:02d} {ampm}"

def _humanize_duration(minutes: float) -> str:
    """DURATION FORMATTING: never raw/decimal minutes ("in 0.0833333
    minute(s)", the reported bug for a 5-second reminder) — "in 2
    seconds", "in 20 minutes", "in 1 hour 30 minutes". The 'minutes'
    tool parameter is explicitly fractional (set_reminder's own
    description says so, for exactly this sub-minute case), so this
    always rounds to the nearest whole unit at whichever level is
    actually meaningful, never showing a fraction at any of them."""
    total_seconds = max(1, round(minutes * 60))
    if total_seconds < 60:
        return f"{total_seconds} second{'s' if total_seconds != 1 else ''}"
    total_minutes = round(total_seconds / 60)
    if total_minutes < 60:
        return f"{total_minutes} minute{'s' if total_minutes != 1 else ''}"
    hours, mins = divmod(total_minutes, 60)
    hour_part = f"{hours} hour{'s' if hours != 1 else ''}"
    if mins == 0:
        return hour_part
    return f"{hour_part} {mins} minute{'s' if mins != 1 else ''}"

# REMINDER UNIT PARSING: the model's own unit arithmetic is unreliable
# (the reported bug: "make a 3 sec reminder" -> "in 3 minutes" — the
# model read "3" and defaulted to minutes, dropping the unit) — a data-
# level fix (rule 8), never a prompt-only one: parse the number+unit
# straight from the PLAYER'S OWN WORDS and let it OVERRIDE whatever the
# model computed for `minutes`, same "player's text is ground truth"
# principle as the Amazon ASIN guard and the invented-entity checks.
# Order (longest-first per unit) doesn't actually matter for
# correctness — Python's re backtracks through alternation until the
# trailing \b is satisfied — but is kept readable regardless.
_DURATION_UNIT_SECONDS = {
    "second": 1, "seconds": 1, "sec": 1, "secs": 1, "s": 1,
    "minute": 60, "minutes": 60, "min": 60, "mins": 60, "m": 60,
    "hour": 3600, "hours": 3600, "hr": 3600, "hrs": 3600, "h": 3600,
}
_DURATION_TOKEN_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(seconds|second|secs|sec|s|"
    r"minutes|minute|mins|min|m|hours|hour|hrs|hr|h)\b",
    re.IGNORECASE)

def _parse_reminder_duration_minutes(text: str) -> float | None:
    """First explicit NUMBER+UNIT found in `text`, converted to minutes
    — None if no unit token is present at all (a bare "in 5" has no
    unit to parse; the caller then leaves the model's own `minutes`
    value — documented default: a bare number means minutes — alone)."""
    m = _DURATION_TOKEN_RE.search(text or "")
    if not m:
        return None
    value = float(m.group(1))
    unit_seconds = _DURATION_UNIT_SECONDS.get(m.group(2).lower())
    if unit_seconds is None:
        return None
    return (value * unit_seconds) / 60.0

# ── REMINDER LABEL SCAVENGING GUARD (compound partial-success ticket,
# item 2) ────────────────────────────────────────────────────────────
# Evidence: "set a reminder in 10 minutes and play kendrick" ->
# message='play Kendrick' — the model filled the REQUIRED 'message'
# argument by borrowing text from the OTHER clause, since the reminder
# clause itself never named a subject at all. Same root cause as
# _compound_intent_count's own COMPOUND REQUEST DETECTION: a compound
# turn hands the model two intents in its context at once, and nothing
# stopped it reaching across for a plausible-sounding fill. Isolating
# the reminder's OWN clause and checking whether the player said
# anything there beyond the trigger/time words is a deterministic,
# data-level check (rule 8) — it never has to judge whether the
# model's guess is "close enough", only whether the player supplied
# any real subject in the first place.
_REMINDER_CLAUSE_SPLIT_RE = re.compile(
    r"\b(?:and then|and also|and|then|also|after that|plus)\b", re.IGNORECASE)
_REMINDER_TRIGGER_RE = re.compile(r"\bremind(?:er)?\b", re.IGNORECASE)
_REMINDER_CLAUSE_FILLER_WORDS = {
    "set", "a", "an", "the", "reminder", "remind", "me", "to", "in", "on", "at",
    "for", "of", "please", "also", "and", "then", "day", "today", "tomorrow",
    "am", "pm", "o'clock", "minute", "minutes", "hour", "hours", "second",
    "seconds", "later", "from", "now",
}

def _reminder_clause(user_message: str) -> str:
    """Isolates the sentence fragment around the reminder trigger word
    from a possibly-compound message — 'set a reminder in 10 minutes
    and play kendrick' -> 'set a reminder in 10 minutes '. A single-
    intent message (no split point at all) returns unchanged."""
    text = user_message or ""
    if not _REMINDER_TRIGGER_RE.search(text):
        return text
    for clause in _REMINDER_CLAUSE_SPLIT_RE.split(text):
        if _REMINDER_TRIGGER_RE.search(clause):
            return clause
    return text

def _reminder_clause_has_subject(user_message: str) -> bool:
    """True only if the player's OWN words, in the reminder's own
    clause, name something beyond the trigger/time filler — 'remind me
    to check the oven in 5 minutes' -> True ('check the oven' is left
    over); 'set a reminder in 10 minutes and play kendrick' -> False
    (nothing survives filtering in that clause at all — the player
    genuinely never said what to remind about). A BLANK user_message
    (direct _run_tool calls with no conversational text threaded
    through — e.g. tests, or any future non-chat caller) has nothing to
    disprove the model's fill WITH — trusted, not rejected, since an
    empty string is an absence of information, not evidence of
    scavenging."""
    if not (user_message or "").strip():
        return True
    clause = _reminder_clause(user_message)
    words = re.findall(r"[a-zA-Z']+", clause)
    leftover = [w for w in words if w.casefold() not in _REMINDER_CLAUSE_FILLER_WORDS]
    return bool(leftover)

_REMINDER_LABEL_PREFIX_RE = re.compile(r"^\s*reminder\s*:?\s*", re.IGNORECASE)

def _strip_reminder_label_prefix(message: str) -> str:
    """Defensive, regardless of source: a 'message' that already starts
    with 'Reminder:' (model-invented or otherwise) would double up
    against set_reminder's own 'Reminder set: '{message}'' wording —
    strip one leading occurrence so it never reads 'Reminder set:
    'Reminder: play Kendrick''."""
    stripped = _REMINDER_LABEL_PREFIX_RE.sub("", message, count=1).strip()
    return stripped or message

def _resolve_reminder_fire_time(minutes: float | None, day: str) -> tuple:
    """Returns (fire_at, minutes, assumption). `minutes` given -> that's
    an explicit ask, no assumption, fire_at computed straight from it.
    `minutes` omitted -> only a day ('today'/'tomorrow') is known; picks
    _DEFAULT_REMINDER_HOUR on that day (rolling to the next day if that
    clock time already passed) and returns an honest, DATA-computed
    assumption string for the AssumptionChip — never the model's own
    free-text narration, which could quietly omit or misstate the guess.
    Neither minutes nor a valid day -> (None, None, None), a clarifying
    question is needed."""
    now = datetime.now()
    if minutes is not None:
        return now + timedelta(minutes=minutes), minutes, None
    day = (day or "").strip().lower()
    if day not in ("today", "tomorrow"):
        return None, None, None
    target_date = now.date() + (timedelta(days=1) if day == "tomorrow" else timedelta())
    fire_at = datetime.combine(target_date, dt_time(hour=_DEFAULT_REMINDER_HOUR))
    if fire_at <= now:
        fire_at += timedelta(days=1)
    computed_minutes = max((fire_at - now).total_seconds() / 60.0, 1.0)
    day_word = "today" if fire_at.date() == now.date() else "tomorrow"
    assumption = f"reminder set for {_format_12h(fire_at)} {day_word}"
    return fire_at, computed_minutes, assumption

# Constrained clock-time parser for the P2 "Change" flow (the player is
# asked ONE specific follow-up — "what time?" — so only a single clock
# expression needs recognizing, not general natural-language dates).
_CLOCK_TIME_RE = re.compile(
    r'^\s*(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?\s*$', re.IGNORECASE)

def _parse_clock_time(text: str) -> dt_time | None:
    m = _CLOCK_TIME_RE.match(text or "")
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = (m.group(3) or "").lower().replace(".", "")
    if minute > 59:
        return None
    if ampm == "pm":
        if not (1 <= hour <= 12):
            return None
        hour = hour % 12 + 12
    elif ampm == "am":
        if not (1 <= hour <= 12):
            return None
        hour = hour % 12
    else:
        if not (0 <= hour <= 23):
            return None
    return dt_time(hour=hour, minute=minute)

def _apply_reminder_time_change(old_rid: int, message: str, time_text: str) -> tuple:
    """The 'Change' flow's deterministic backend: parses a single clock
    time out of the player's follow-up, deletes the old (assumed-time)
    reminder, and creates a new one at the explicit time — same message,
    no assumption this time. Returns (ok, result_text, new_rid).
    Rolls to tomorrow if the given time already passed today, since a
    player saying '7pm' about a reminder they're actively fixing up
    almost certainly means the next upcoming 7pm, not one already gone."""
    parsed = _parse_clock_time(time_text)
    if parsed is None:
        return False, "I didn't catch a time there — try something like '7pm' or '19:00'.", None
    now = datetime.now()
    fire_at = datetime.combine(now.date(), parsed)
    if fire_at <= now:
        fire_at += timedelta(days=1)
    db_delete_reminder(old_rid)
    new_rid = db_add_reminder(fire_at, message)
    minutes = max((fire_at - now).total_seconds() / 60.0, 1.0)
    result = (f"{_OK_PREFIX}Reminder updated: '{message}' now at {_format_12h(fire_at)}"
              f"{' tomorrow' if fire_at.date() != now.date() else ''}.")
    result += f" [UNDO:set_reminder:{new_rid}]"
    return True, result, new_rid

# Progress cue emitted BEFORE a slow tool runs (network round-trips), so the
# player sees something within ~0ms of the tool starting instead of staring
# at the generic typing indicator through a multi-second call. The regular
# post-tool status line (below) still follows once the result is known —
# this only adds the "it's working on it" cue up front.
# PROCESS vs OUTCOME status lines: process narration ("searching the
# web…") is in-flight chatter with nothing confirmed yet — it must never
# stack up in the panel (the reported bug: "— — searching the web… — —"
# piling up turn after turn). It's marked with _PROCESS_MARKER, printed
# to the terminal unconditionally, and only ever shown in the panel via
# the SLOW_TURN_STATUS exception below (one line, replaced in place).
# Outcome/failure text (no marker) renders normally, as before.
_PROCESS_MARKER = "@@KOGANE_PROCESS_STATUS@@"

def _mark_process(text: str) -> str:
    return _PROCESS_MARKER + text

def _is_process_status(text: str) -> bool:
    return text.startswith(_PROCESS_MARKER)

def _process_status_text(text: str) -> str:
    return text[len(_PROCESS_MARKER):]

# A turn that's still running this many seconds after send, with no
# first token/result yet, earns exactly one in-panel process line (the
# typing indicator alone is the cue before this) — see
# KoganeWindow._maybe_show_slow_turn_status.
_SLOW_TURN_STATUS_THRESHOLD_S = 3.5

# "play" is deliberately absent here — its pre-status depends on which
# platform the request resolves to (see the top of _run_tool, which
# shows "checking Spotify…" for the Spotify half only, nothing for
# YouTube, exactly matching pre-merge play_music/play_video behavior).
_TOOL_PRE_STATUS = {
    "web_answers": "searching the web…",
    "reconnect_spotify": "reconnecting Spotify…",
    "send_email": "sending the email…",
    "research": "researching…",
    "start_call": "starting the call…",
}

# B3 (music web-search cap), now unpaused: play_music/Spotify search is
# the source of truth for songs/artists/albums (see SYSTEM_PROMPT) — a
# web_answers/search_web call for one is never correct, only ever a
# gate-confusion detour (e.g. the model resuming an earlier "find this
# song" attempt via search instead of play_music). Only enforced when
# music schemas were actually gated into THIS request — if play_music
# isn't attached at all, blocking would leave the player with nothing.
_MUSIC_WEB_SEARCH_RE = re.compile(
    r"\b(?:song|track|album|artist|most\s+popular|top\s+song|play)\b", re.IGNORECASE)
_MUSIC_WEB_SEARCH_BLOCKED_MSG = (
    "USE play FOR MUSIC — web search is not allowed for finding songs.")

def _blocked_music_web_search(query: str, music_gated: bool) -> str | None:
    if music_gated and _MUSIC_WEB_SEARCH_RE.search(query or ""):
        print(f"[Kogane] blocked music web-search: {query!r}", flush=True)
        return _MUSIC_WEB_SEARCH_BLOCKED_MSG
    return None

# PRIVACY (contacts): phone/email/raw-number args never reach the
# generic tool-call log line below — a contact's NAME is fine to log
# (the ticket's own allowance), the rest stays local to kogane.db only.
_CONTACT_TOOLS = {"add_contact", "start_call", "read_contacts_csv"}
_CONTACT_REDACT_KEYS = {"phone", "email", "contact_or_number",
                        "contact_answer", "notes", "path"}

def _redact_contact_args(name: str, args: dict) -> dict:
    if name not in _CONTACT_TOOLS:
        return args
    return {k: ("<redacted>" if k in _CONTACT_REDACT_KEYS else v)
            for k, v in args.items()}

def _run_tool(name: str, args: dict, status_cb, reminder_cb, user_message: str = "",
              files_out: list | None = None, music_gated: bool = False,
              assumption_out: list | None = None, undo_out: list | None = None,
              verify_out: list | None = None, display_out: list | None = None,
              is_compound: bool = False) -> "str | ToolAmbiguous":
    print(f"[Kogane] tool call: {name}({_redact_contact_args(name, args)})", flush=True)
    pre_status = _TOOL_PRE_STATUS.get(name)
    if name == "play" and _resolve_play_platform(
            str(args.get("platform", "")), user_message,
            str(args.get("query", ""))) == "spotify":
        pre_status = "checking Spotify…"
    if pre_status:
        status_cb(_mark_process(pre_status))
    if name == "open_app":
        name_answer = str(args.get("name_answer", "")).strip()
        if name_answer:
            # Resuming a picker/clarify answer (UNIVERSAL UNCERTAINTY
            # CONTRACT ticket) — name_answer is the exact label the
            # player picked or typed; original_query is what originally
            # failed, carried through _pending_clarify's other_args so
            # the learned cache updates against the right key.
            result = tool_open_app(name_answer, original_query=str(args.get("original_query", "")))
        else:
            result = tool_open_app(str(args.get("name", "")))
    elif name == "search_web":
        query = str(args.get("query", ""))
        blocked = _blocked_music_web_search(query, music_gated)
        result = blocked if blocked is not None else tool_search_web(query)
    elif name == "open_url":
        result = tool_open_url(str(args.get("url", "")))
    elif name == "play":
        # TOOL COUNT REDUCTION ticket, FIX A: one schema, CODE decides the
        # destination — never the model (see _resolve_play_platform's own
        # note). Everything past this point is the ORIGINAL play_music/
        # play_video bodies, untouched, just reached through one branch
        # instead of two; the internal python functions and their bug-
        # fixed behavior (device polling, verify-now-playing, queue caps,
        # vague-reference resolution, etc.) are not modified by the merge.
        _play_platform = _resolve_play_platform(str(args.get("platform", "")), user_message,
                                                str(args.get("query", "")))
        if _play_platform == "youtube":
            video_query = str(args.get("query", ""))
            _remember_play_query(video_query)
            result = tool_play_video(video_query)
        else:
            try:
                queue_count = int(args.get("count", 1) or 1)
            except (TypeError, ValueError):
                queue_count = 1
            action = str(args.get("action", "play") or "play")
            effective_query = str(args.get("query", ""))
            effective_kind = str(args.get("kind", "track") or "track")
            if action == "play":
                # ONE PARSER, BOTH PATHS (FAST-PATH BYPASSES KIND FORCING
                # ticket): the model otherwise picks kind purely from the
                # tool schema's enum with no deterministic check at all —
                # parse_music_intent is authoritative whenever the player's
                # own text carries an album/top_track/playlist cue, so
                # neither path can misclassify those independently anymore.
                # A query with no such cue keeps the model's OWN query/kind
                # — vague-reference ("another one"), blank-query, and
                # kind='recent' handling all depend on what the model itself
                # decided to send there, and parse_music_intent deliberately
                # doesn't touch that (see its own docstring).
                parsed = parse_music_intent(user_message)
                if parsed["kind"] in ("album", "top_track", "playlist"):
                    effective_query, effective_kind = parsed["query"], parsed["kind"]
                print(f"[Kogane] music intent: kind={effective_kind} "
                      f"query={effective_query!r} (path=model)", flush=True)
            if action == "play":
                _remember_play_query(effective_query)
            result = tool_play_music(effective_query, effective_kind, status_cb,
                                      action, queue_count)
            _update_music_state(result)
    elif name == "get_current_time":
        result = tool_get_current_time()
    elif name == "web_answers":
        query = str(args.get("query", ""))
        blocked = _blocked_music_web_search(query, music_gated)
        result = (blocked if blocked is not None
                  else tool_web_answers(query, str(args.get("freshness", ""))))
    elif name == "remember_fact":
        fact = str(args.get("fact", "")).strip()
        if not fact:
            return "No fact provided."
        fact_id = db_add_fact(fact)
        result = f"Remembered: {fact}"
        if fact_id:
            result += f" [UNDO:remember_fact:{fact_id}]"
    elif name == "forget_fact":
        n = db_forget_facts(str(args.get("keyword", "")))
        result = f"Forgot {n} fact(s)." if n else "No matching facts found."
    elif name == "read_clipboard":
        result = tool_read_clipboard()
    elif name == "media_control":
        result = tool_media_control(str(args.get("action", "")))
    elif name == "reconnect_spotify":
        result = tool_reconnect_spotify(status_cb)
    elif name == "set_reminder":
        minutes_raw = args.get("minutes")
        minutes = None
        if minutes_raw is not None:
            try:
                minutes = float(minutes_raw)
            except (TypeError, ValueError):
                return "Invalid minutes value."
        # REMINDER UNIT PARSING: an explicit unit in the player's OWN
        # words always wins over the model's own arithmetic — see
        # _parse_reminder_duration_minutes's own comment.
        parsed_minutes = _parse_reminder_duration_minutes(user_message)
        if parsed_minutes is not None:
            if minutes is not None and abs(parsed_minutes - minutes) > 1e-6:
                print(f"[Kogane] set_reminder: overriding model's minutes="
                      f"{minutes!r} with {parsed_minutes!r} parsed from the "
                      f"player's own words", flush=True)
            minutes = parsed_minutes
        message = str(args.get("message", "Reminder")).strip() or "Reminder"
        message_answer = str(args.get("message_answer", "")).strip()
        day = str(args.get("day", ""))
        time_answer = str(args.get("time_answer", "")).strip()

        if message_answer:
            # Resolving a clarify chip/typed answer directly — an explicit
            # answer to a question just asked is not a guess.
            message = message_answer
        elif not _reminder_clause_has_subject(user_message):
            # REMINDER LABEL SCAVENGING GUARD (compound partial-success
            # ticket, item 2): the player's own words, in the reminder's
            # OWN clause, never named a subject — never trust the model's
            # 'message' fill regardless of what it says (evidence: "set a
            # reminder in 10 minutes and play kendrick" -> message='play
            # Kendrick', borrowed from the sibling clause). Ask, or on a
            # spent budget, store a bare timer — never invent a label
            # from another intent.
            if _clarify_budget_exhausted(_active_conv_id):
                print(f"[Kogane] set_reminder: no subject in the player's own "
                      f"words and clarify budget spent — storing a bare "
                      f"'Reminder' instead of the model's guess {message!r}",
                      flush=True)
                message = "Reminder"
            else:
                return _request_clarify(
                    "set_reminder", "message", "What should the reminder say?",
                    {"minutes": args.get("minutes"), "day": day})
        message = _strip_reminder_label_prefix(message)

        assumption = None
        if minutes is None and not day and time_answer:
            # Resolving a clarify chip/typed answer directly — an explicit
            # answer to a question just asked is not a guess.
            parsed_time = _resolve_time_bucket_or_clock(time_answer)
            if parsed_time is None:
                return ("I didn't catch a time there — try 'morning', 'afternoon', "
                         "'tonight', or something like '7pm'.")
            now = datetime.now()
            fire_at = datetime.combine(now.date(), parsed_time)
            if fire_at <= now:
                fire_at += timedelta(days=1)
            resolved_minutes = max((fire_at - now).total_seconds() / 60.0, 1.0)
        else:
            fire_at, resolved_minutes, assumption = _resolve_reminder_fire_time(minutes, day)
            if fire_at is None:
                if _clarify_budget_exhausted(_active_conv_id):
                    fire_at, resolved_minutes, assumption = _resolve_reminder_fire_time(
                        None, "today")
                else:
                    return _request_clarify(
                        "set_reminder", "time", "What time?", {"message": message},
                        options=_CLARIFY_TIME_OPTIONS)
        if resolved_minutes <= 0 or resolved_minutes > 7 * 24 * 60:
            return "Reminders must be between 1 minute and 7 days."
        norm = message.casefold()
        for _rid, _fire_at, _msg in db_pending_reminders():
            if _msg.strip().casefold() == norm:
                return (f"A reminder for '{message}' is already pending "
                        f"(fires at {_fire_at.strftime('%H:%M')}). Not duplicated.")
        rid = db_add_reminder(fire_at, message)
        reminder_cb(int(resolved_minutes * 60 * 1000), f"{rid}|{message}")
        result = (f"{_OK_PREFIX}Reminder set: '{message}' in "
                  f"{_humanize_duration(resolved_minutes)} (saved — survives restarts).")
        if assumption:
            result += f" [ASSUME:{assumption}]"
        result += f" [UNDO:set_reminder:{rid}]"
    elif name == "create_calendar_event":
        result = tool_create_calendar_event(
            str(args.get("title", "Event")), str(args.get("date", "")),
            str(args.get("time_", args.get("time", ""))),
            int(args.get("duration_minutes", 60) or 60),
            bool(args.get("all_day", False)),
            bool(args.get("yearly", False)),
            str(args.get("details", "")),
            str(args.get("location", "")))
    elif name == "delete_calendar_event":
        title = str(args.get("title", "")).strip()
        date = str(args.get("date", "")).strip()
        if not title:
            return "Which event should I delete?"
        when = f" on {_friendly_event_date(date)}" if date else ""
        restate = f"Delete the '{title}' event{when}?"
        result = _request_confirm("delete_calendar_event", {"title": title, "date": date}, restate)
    elif name == "set_calendar_provider":
        result = tool_set_calendar_provider(str(args.get("provider", "")))
    elif name == "start_with_windows":
        result = tool_start_with_windows()
    elif name == "site_search":
        # Internal-only — never exposed to the model's own tool list;
        # this is purely the P4 clarify-ANSWER round trip for the
        # site-search fast path ("search youtube" -> "Search YouTube
        # for what?" -> player types "asake" -> here).
        site_key = str(args.get("site_key", ""))
        query = str(args.get("query_answer", "")).strip()
        if not query:
            label = _SEARCH_SITE_LABELS.get(site_key, site_key.title() or "that site")
            # UNBUDGETED CLARIFY ASK (pending_queue item 0): a search
            # query has no candidate list to guess from (unlike
            # open_app/compose_email/start_call — nothing for
            # ClarifyChoice to show), so it stays a free-text ask, but it
            # must still respect the SAME per-conversation budget as
            # every other clarify caller — never a re-ask forever.
            if _clarify_budget_exhausted(_active_conv_id):
                print(f"[Kogane] site_search: clarify budget spent — opening "
                      f"{label}'s homepage instead of asking again", flush=True)
                opened = tool_open_url(_site_homepage_url(site_key))
                # Same "Assuming X — " splice open_app/start_call use:
                # keep tool_open_url's own [VERIFY:...] tag intact, just
                # lead with why there's no search results page this time.
                if opened.startswith(_OK_PREFIX):
                    result = (f"{_OK_PREFIX}I still don't have a search term — "
                              f"opening {label} so you can search from there. "
                              + opened[len(_OK_PREFIX):])
                else:
                    result = opened
            else:
                result = _request_clarify("site_search", "query",
                                           f"Search {label} for what?", {"site_key": site_key})
        else:
            result = tool_open_url(_build_site_search_url(site_key, query))
    elif name == "send_email":
        result = tool_send_email(str(args.get("to", "")), str(args.get("subject", "")),
                                  str(args.get("body", "")), user_message)
    elif name == "compose_email":
        # P4 clarify-ANSWER round trip (bare name -> real address) lands
        # back here too — {param}_answer wins over the original arg of
        # the same name when present, same convention as start_call's
        # contact_answer / set_reminder's time_answer. original_name
        # (the name the clarify was originally asked about) is only set
        # on this resumed path — see tool_compose_email's own note on
        # contact lookup + offering to save it.
        to_answer = str(args.get("to_answer", "")).strip()
        original_to = str(args.get("to", ""))
        to_arg = to_answer or original_to
        original_name = original_to if to_answer else ""
        result = tool_compose_email(to_arg, str(args.get("subject", "")),
                                     str(args.get("body", "")),
                                     str(args.get("provider", "default")),
                                     original_name)
    elif name == "create_document":
        result = tool_create_document(str(args.get("filename", "")), str(args.get("content", "")),
                                       str(args.get("doc_type", "docx")))
    elif name == "read_document":
        result = tool_read_document(str(args.get("path", "")))
    elif name == "research":
        result = tool_research(str(args.get("question", "")),
                                str(args.get("depth", "normal") or "normal"),
                                document_intent=_wants_document(user_message))
    elif name == "add_contact":
        result = tool_add_contact(str(args.get("name", "")), str(args.get("phone", "")),
                                   str(args.get("email", "")),
                                   str(args.get("preferred_app", "")))
    elif name == "find_contact":
        result = tool_find_contact(str(args.get("query", "")))
    elif name == "list_contacts":
        result = tool_list_contacts()
    elif name == "read_contacts_csv":
        result = tool_read_contacts_csv(str(args.get("path", "")))
    elif name == "start_call":
        # P4 clarify-ANSWER round trip (ambiguous contact, or no app
        # chosen) lands back here too — {param}_answer wins over the
        # original arg of the same name when present, same convention
        # as set_reminder's time_answer / site_search's query_answer.
        contact_arg = (str(args.get("contact_answer", "")).strip()
                       or str(args.get("contact_or_number", "")))
        app_arg = args.get("app_answer") or args.get("app")
        result = tool_start_call(contact_arg, app_arg)
    else:
        result = f"Unknown tool: {name}"
    if isinstance(result, ToolAmbiguous):
        # STRUCTURAL AMBIGUOUS-RESULT CONTRACT (ClarifyChoice): every tag-
        # popping helper below assumes a str — a ToolAmbiguous must never
        # reach them (TypeError inside _run_tool itself, before ANY
        # caller — including the round loop's own isinstance() check —
        # ever gets the result back; this was the actual "open studio"
        # crash, not a fast-path bypass). Returned as-is; every caller of
        # _run_tool must isinstance()-check its return (see
        # test_ambiguous_consumer_allowlist).
        return result
    result, _tagged_paths = _pop_file_tags(result)
    if _tagged_paths and files_out is not None:
        files_out.extend(_tagged_paths)
    result, _assumption = _pop_assume_tag(result)
    if _assumption and assumption_out is not None:
        assumption_out.append(_assumption)
    result, _undo_ref = _pop_undo_tag(result)
    if _undo_ref and undo_out is not None:
        undo_out.append(_undo_ref)
    result, _verify_infos = _pop_verify_tags(result)
    if _verify_infos and verify_out is not None:
        verify_out.extend(_verify_infos)
    result, _display_text = _pop_display_tag(result)
    if _display_text is not None and display_out is not None:
        display_out.append(_display_text)
    # OUTCOME DE-DUP: a confirmed ACTION_TOOL result EITHER short-circuits
    # (see the ACTION SHORT-CIRCUIT block in ask_groq — its own result
    # becomes the reply bubble VERBATIM) OR, if it doesn't, the model's own
    # follow-up reply restates the same outcome in its own words (that's
    # what the "[Actions performed...]" annotation feeds it for) — either
    # way, an intra-turn status line repeating it is a pure duplicate.
    # REGRESSION: this used to also require is_first_tool_this_turn, on
    # the assumption that only the FIRST tool call of a turn could ever
    # short-circuit. False for a turn like "add an event tomorrow" that
    # calls get_current_time BEFORE create_calendar_event: by the second
    # call, is_first_tool_this_turn is already False (get_current_time
    # came first), so this fired anyway — showing the tool's raw,
    # ALL-CAPS honesty wording ("OPENED A PREFILLED EVENT IN GOOGLE
    # CALENDAR — NOT SAVED YET...") as a status line ABOVE the clean
    # follow-up bubble that says the same thing normally. The check now
    # keys purely on the result being a confirmed ACTION_TOOL success —
    # true regardless of what ran earlier this turn. Only skipped, never
    # silently lost: the terminal already logged the tool call and result
    # above/below regardless.
    #
    # COMPOUND TURNS (A2, item 3 — 4th sighting of this dedup gap):
    # is_confirmed_action alone only ever covered the SUCCESS half — a
    # FAILED ACTION_TOOL call on a compound turn still fell through to
    # the generic status_cb branch below and showed its own text, even
    # though _progress_honesty_summary is GUARANTEED to restate that
    # exact outcome in the final bubble for a compound turn (that's the
    # whole point of item 1 — every step gets named). is_compound is
    # decided once, up front, from the player's own message, before any
    # tool runs — so unlike a per-call success/failure guess, this is
    # exact foreknowledge of what the eventual bubble will contain, not
    # a heuristic: on a compound turn, every ACTION_TOOLS outcome
    # (success or failure) is redundant as a separate status line.
    #
    # SINGLE-TURN FAILURE (FORTNITE INVENTORY ticket, FIX C, RENDER
    # LAYER — 5th sighting): a FAILED ACTION_TOOL call on an ORDINARY
    # (non-compound) turn ALSO fell through to this same generic
    # status_cb branch — evidence: "open my fortnite" showed the miss
    # text as an italic status line, then the model's own follow-up
    # round (the only path left once a result isn't OK-prefixed and
    # can't short-circuit) restated the identical text as the bubble.
    # There is no case where an ACTION_TOOLS result does NOT eventually
    # reach the bubble one way or another — confirmed success short-
    # circuits verbatim, a compound outcome is restated by
    # _progress_honesty_summary, and a single-turn failure is restated
    # by the model's own required next round (its only move once
    # nothing short-circuited). The three special cases above were
    # never actually three DIFFERENT rules — one signal, name in
    # ACTION_TOOLS, covers all of them; fixed here, at the one render
    # choke point every ACTION_TOOLS result already passes through,
    # rather than adding a fourth per-path special case.
    if name in ACTION_TOOLS:
        pass
    elif name == "web_answers" and result != _MUSIC_WEB_SEARCH_BLOCKED_MSG:
        _web_status = f"searched the web: {args.get('query', '')}"
        status_cb(_web_status if len(_web_status) <= 80 else _web_status[:77] + "…")
    elif name == "read_clipboard":
        status_cb("read the clipboard")
    elif name != "get_current_time":
        # Strip the internal _OK_PREFIX marker (see ACTION_TOOLS) — it's
        # a short-circuit signal, never something the player should see.
        _display = _strip_ok(result)
        status_cb(_display if len(_display) <= 80 else _display[:77] + "…")
    return result

# ── GROQ CALLS ────────────────────────────────────────────────────────
def _debug_print_messages(label: str, msgs: list):
    safe = []
    for m in msgs:
        content = m.get("content")
        if isinstance(content, list):
            safe_content = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    safe_content.append({"type": "image_url", "image_url": "<base64 omitted>"})
                else:
                    safe_content.append(part)
            safe.append({"role": m["role"], "content": safe_content})
        else:
            safe.append({k: (v[:120] + "…" if isinstance(v, str) and len(v) > 120 else v)
                         for k, v in m.items()})
    # Provider-agnostic label: this fires for both chat and vision,
    # either of which can now be OpenRouter or Groq (VISION MODEL SWAP
    # made vision provider-configurable too) — the actual provider/model
    # used is already named one line later by _timed_completions_create's
    # own "attempt N: <model> ..." log, so this line never claims one.
    print(f"[Kogane] request ({label}) — {len(safe)} message(s)", flush=True)
    print(f"[Kogane] request ({label}) — messages[0] = {safe[0]!r}", flush=True)

def _runtime_context() -> str:
    """Cheap, situational facts appended to every system prompt (chat AND
    vision) so the model can connect dots — 'who sings this', 'is it
    friday' — without a tool round-trip. Fixed five-line shape every call
    (values change, structure doesn't) for a stable, cacheable prefix.
    Every value here is either already in memory (module-level state kept
    in sync by its own owner) or a single cheap local DB query — never an
    extra network call."""
    now = datetime.now()
    hostname = os.environ.get("COMPUTERNAME", "this PC")
    music = f"playing {_rt_music_state}" if _rt_music_state else "nothing playing"
    capture = ("none" if _rt_capture_turns_left is None
               else f"screen capture in context ({_rt_capture_turns_left} turns left)")
    pending = len(db_pending_reminders())
    block = (
        f"NOW: {now.strftime('%A, %B %d, %Y — %I:%M %p')}\n"
        f"PLAYER: {PLAYER_NAME} on {hostname}\n"
        f"MUSIC: {music}\n"
        f"CAPTURE: {capture}\n"
        f"PENDING: {pending} reminders"
    )
    print(f"[Kogane] runtime context: {len(block)} chars", flush=True)
    return block

# PROMPT CACHE ALIGNMENT (SP3): Groq auto-caches identical prompt
# PREFIXES on gpt-oss models — cached portions process faster, cost
# less, and don't count toward the daily rate limit. _static_system_
# prompt() is BYTE-IDENTICAL every single request (never touch it to
# inject anything session/turn-specific — that costs the whole cache);
# _facts_and_context_messages() carries everything that changes, least-
# to-most volatile (KNOWN FACTS only on remember_fact/forget_fact,
# CURRENT CONTEXT's NOW timestamp on every turn) so it always comes
# LAST — after the static prompt AND after ask_groq's own CONVERSATION
# SO FAR summary, which changes less often than every turn too.
def _static_system_prompt() -> str:
    return SYSTEM_PROMPT

def _facts_and_context_messages() -> list:
    msgs = []
    facts = db_list_facts()
    if facts:
        block = "\n".join(f"- {f[:160]}" for f in facts)
        msgs.append({"role": "system",
                      "content": "KNOWN FACTS ABOUT THE PLAYER (from permanent memory):\n" + block})
    msgs.append({"role": "system", "content": "CURRENT CONTEXT:\n" + _runtime_context()})
    return msgs

_REASONING_LEAK_RE = re.compile(
    r"<(think|thinking|reasoning)>.*?</\1>", re.IGNORECASE | re.DOTALL)

def strip_leaked_reasoning(text: str) -> str:
    """gpt-oss is a reasoning model; if its chain-of-thought ever leaks into
    the visible reply as <think>/<thinking>/<reasoning> tags instead of
    staying on Groq's separate reasoning channel, cut it before display."""
    cleaned = _REASONING_LEAK_RE.sub("", text)
    return cleaned.strip()

_ACTIONS_ANNOTATION_RE = re.compile(
    r"\n?\[Actions?\s+performed(?:\s+this\s+turn)?\s*:[^\]]*\]", re.IGNORECASE)

def strip_actions_annotation(text: str) -> str:
    """ask_groq appends its own '[Actions performed this turn: ...]' note
    to the copy of the reply it stores in history (see below) — never to
    what's shown to the player. The model sometimes echoes that same
    bracketed format back into its own visible content anyway (it's right
    there in its context); strip any such block, singular/plural and with
    or without "this turn", before the reply is stored or displayed, so
    only ask_groq's own appended copy ever exists in history."""
    return _ACTIONS_ANNOTATION_RE.sub("", text).strip()

# BREVITY BY DEFAULT — FILLER STRIP: a post-generation sanitizer, same
# pipeline position as the fabrication guards below (after the model's
# raw text is cleaned, before it reaches the player). Removes three
# shapes of pure scaffolding that carry no information: an opener
# restating what kind of reply this is ("This image shows...",
# "Here's..."), a trailing offer of further help nobody asked for, and
# a leading restatement of the player's own question before actually
# answering it. Coarse and reversible by design (rule: keep the
# ORIGINAL reply if stripping would empty it out — an imperfect reply
# beats a blank bubble) and logged so every strip is traceable.
_FILLER_OPENER_RE = re.compile(
    r"^(?:this (?:image|screenshot|screen|capture)\s+(?:shows|displays|depicts|is)\b[^.!?\n]*[.!?]\s*"
    r"|i can see that\b[^.!?\n]*[.!?]\s*"
    r"|here'?s\s+|here is\s+"
    r"|sure[,.]?\s+|certainly[,.]?\s+)",
    re.IGNORECASE)

_FILLER_CLOSER_RE = re.compile(
    r"\s*(?:let me know if (?:you need|there'?s) anything else\.?"
    r"|what would you like (?:assistance|help|to do) with\??"
    r"|what would you like to do next\??"
    r"|feel free to ask\.?"
    r"|i'?m here to help\.?"
    r"|is there anything else i can help (?:you )?with\??)\s*$",
    re.IGNORECASE)

def _strip_reply_filler(reply: str, player_text: str = "") -> str:
    """BREVITY BY DEFAULT: strips opener scaffolding, a trailing closing
    offer, and (when `player_text` is given) a leading restatement of
    the player's own question. Never touches anything else — a reply
    with none of these three shapes passes through byte-for-byte."""
    if not reply or not reply.strip():
        return reply
    original = reply
    stripped = reply

    m = _FILLER_OPENER_RE.match(stripped)
    if m:
        print(f"[Kogane] filler strip: opener {m.group(0)!r}", flush=True)
        stripped = stripped[m.end():].lstrip()

    m2 = _FILLER_CLOSER_RE.search(stripped)
    if m2:
        print(f"[Kogane] filler strip: closer {m2.group(0)!r}", flush=True)
        stripped = stripped[:m2.start()].rstrip()

    if player_text and player_text.strip():
        sentences = _split_sentences_abbrev_safe(stripped)
        if sentences:
            first_norm = sentences[0].strip().rstrip(".!?").lower()
            question_norm = player_text.strip().rstrip(".!?").lower()
            if first_norm and first_norm == question_norm:
                print(f"[Kogane] filler strip: restated question {sentences[0]!r}", flush=True)
                stripped = " ".join(sentences[1:]).strip()

    if not stripped.strip():
        return original
    return stripped

# Data-level fix (rule 8) for the reported "Confirmed... in Outlook"
# fabrication: create_calendar_event/open_url's Google-tier result always
# says NOT SAVED YET (see tool_create_calendar_event/tool_open_url) — if
# the model's own follow-up text claims the event is confirmed/set/added
# anyway (paraphrase drift, or a multi-tool turn that skipped the
# short-circuit), the reply is a fabrication and gets replaced with the
# tool's own honest text, exactly like the play_music short-circuit
# guarantees "Tems" never comes back as "Temas" — same mechanism, applied
# to the case where a follow-up call still happened.
_EVENT_FABRICATION_CLAIM_RE = re.compile(
    r"\b(confirmed|is set|has been set|was added|added it)\b|"
    r"(?<!not )\bsaved\b(?!\s+yet)", re.IGNORECASE)
_NOT_SAVED_YET_RE = re.compile(r"NOT SAVED YET", re.IGNORECASE)

def _detect_calendar_fabrication(reply: str, turn_tool_calls: list) -> str | None:
    for name, result in turn_tool_calls:
        if name in ("create_calendar_event", "open_url") and _NOT_SAVED_YET_RE.search(result):
            if _EVENT_FABRICATION_CLAIM_RE.search(reply):
                return _strip_ok(result)
    return None

# RUNBOOK 5.1 REGRESSION FIX (self-contradictory reply): "queue free mind"
# came back as 'Queued "free mind" – no match found on Spotify. If you
# meant a different title or artist, let me know.' — claiming success AND
# failure in the same sentence. The tool result itself was an honest,
# unprefixed failure ("Couldn't find 'free mind' on Spotify."); the
# model's own downstream synthesis added "Queued" wording on top of it.
# Same mechanism as _detect_calendar_fabrication above: play_music
# (including action='queue') only ever returns _OK_PREFIX when Spotify
# actually confirmed success (200/202/204 for that specific track/queue
# call, or real recent-listening playback) — see tool_play_music /
# _tool_queue_music. Every other path is honest failure text that
# explicitly says nothing played/queued; a reply claiming otherwise is a
# fabrication, replaced with the tool's own honest text.
_MUSIC_FABRICATION_CLAIM_RE = re.compile(
    r"\bqueued\b|\bnow playing\b|\badded (?:it |them )?to (?:the |your )?queue\b|"
    r"\binitiated playback\b|\bstarted playback\b|\bstarted playing\b|"
    r"\bplaying it (?:again|now)\b",
    re.IGNORECASE)

_MUSIC_NOT_STARTED_FALLBACK = (
    "Nothing was actually started just now — say what to play and I'll "
    "confirm once it's really going.")

def _detect_music_fabrication(reply: str, turn_tool_calls: list) -> str | None:
    """... ZERO-CALL REGRESSION (compound-path audit): a claim carrying the
    tool's own confirmation language ('now playing'/'queued') with NO
    play_music call at all this turn is exactly as ungrounded as a failed
    one — evidence: 'didnt play' -> 'I have initiated playback for Kendrick
    Lamar again via Spotify' with no fresh tool call. The old code only
    ever fired when a call this turn had FAILED; a bare unconfirmed claim
    sailed straight through. Guarded against breaking a truthful 'what's
    playing' recap by allowing it through when the claim actually matches
    _rt_music_state — that global is only ever set from a genuinely
    confirmed success (see _update_music_state), so it's real ground
    truth, not a guess."""
    if not _MUSIC_FABRICATION_CLAIM_RE.search(reply):
        return None
    music_results = [r for n, r in turn_tool_calls if n == "play_music"]
    if not music_results:
        if _rt_music_state:
            track_name = _rt_music_state.split(" by ", 1)[0].strip().lower()
            if track_name and track_name in reply.lower():
                return None  # truthful recap of real current state
        return _MUSIC_NOT_STARTED_FALLBACK
    last_result = music_results[-1]
    if not last_result.startswith(_OK_PREFIX):
        return _strip_ok(last_result)
    return None

# OPEN_URL FABRICATION GUARD (compound-path audit): the open_url analog of
# _detect_music_fabrication above — evidence: "the ai news" -> "Opened
# www.theverge.com in your browser" with no browser opening, across
# multiple attempts. tool_open_url only ever returns _OK_PREFIX after
# webbrowser.open() didn't raise (checked, see kogane.py tool_open_url);
# a claim of "opened ... in your browser" with no open_url call at all
# this turn, or a call that raised, is exactly as ungrounded as the music
# case — no legitimate "what's open right now" recap exists in this app
# (unlike music state), so no ground-truth allowance is needed here.
_OPEN_URL_FABRICATION_CLAIM_RE = re.compile(
    # NOT [^.!?]{0,60} — a URL/domain (e.g. "www.theverge.com") itself
    # contains periods, which that exclusion class would wrongly treat as
    # a sentence boundary and break the match on (caught live: the exact
    # ticket phrase "Opened www.theverge.com in your browser." never
    # matched). Any-char span instead, still newline-bounded by default.
    r"\bopened\b.{0,60}\bin your browser\b", re.IGNORECASE)
_OPEN_URL_NOT_OPENED_FALLBACK = (
    "I didn't actually open anything just now — want me to try again?")

def _detect_open_url_fabrication(reply: str, turn_tool_calls: list) -> str | None:
    if not _OPEN_URL_FABRICATION_CLAIM_RE.search(reply):
        return None
    url_results = [r for n, r in turn_tool_calls if n == "open_url"]
    if not url_results:
        return _OPEN_URL_NOT_OPENED_FALLBACK
    last_result = url_results[-1]
    if not last_result.startswith(_OK_PREFIX):
        return _strip_ok(last_result)
    return None

# GENERALIZED ACTION FABRICATION GUARD (THREE BUGS ticket, item 2):
# evidence — "can u launch fortnite" -> "Fortnite has been launched."
# while the log showed startfile fail (WinError 2) AND the shell launch
# fail (code=1, "not recognized"). The tool result itself was an honest,
# unprefixed failure; the model's own downstream text claimed success
# anyway. That's the SAME shape _detect_open_url_fabrication/
# _detect_music_fabrication/_detect_calendar_fabrication already guard
# against for their own tools — open_app (and the other ACTION_TOOLS
# with no dedicated guard: media_control, set_reminder, start_call) had
# NOTHING, which is the layer that let the false claim through. One
# generalized check instead of four more one-off copies: a tool-specific
# success claim in the reply, with either no call to that tool this turn
# or a call that didn't confirm (_OK_PREFIX), is fabrication regardless
# of which ACTION_TOOL it is.
_ACTION_FABRICATION_CLAIMS = {
    "open_app": (
        re.compile(r"\bhas been launched\b|\bi'?ve launched\b|\bjust launched\b|"
                    r"\blaunched it\b|\bis (?:now )?(?:open|running)\b",
                    re.IGNORECASE),
        "I didn't actually launch anything just now — want me to try again?"),
    "media_control": (
        # Every alternative ends in a MANDATORY token before \b (never a
        # bare optional group) — the original "\bskipped (?:...)?\b" shape
        # let the optional group match empty and still satisfy the
        # boundary, so it degenerately matched bare "skipped " in ANY
        # context (caught live: broke an existing test asserting
        # "skipped to the next track" — an ordinary, true success
        # narration — passes through untouched).
        re.compile(r"\bskipped to the next track\b|\bskipped it\b|"
                    r"\bpaused (?:it|that|the (?:song|music|track))\b|"
                    r"\bresumed (?:it|that|playback)\b|\bit'?s now paused\b",
                    re.IGNORECASE),
        "That media control didn't actually go through — want me to try again?"),
    "set_reminder": (
        re.compile(r"\breminder(?:'s| is| has been)? set\b|\bi'?ll remind you\b",
                    re.IGNORECASE),
        "That reminder wasn't actually set — want me to try again?"),
    "start_call": (
        re.compile(r"\bcall(?:ing)? (?:has )?started\b|\bi'?ve started the call\b|"
                    r"\bcalling (?:you )?now\b",
                    re.IGNORECASE),
        "That call didn't actually start — want me to try again?"),
}

def _detect_action_fabrication(reply: str, turn_tool_calls: list) -> str | None:
    for name, (claim_re, fallback) in _ACTION_FABRICATION_CLAIMS.items():
        if not claim_re.search(reply):
            continue
        results = [r for n, r in turn_tool_calls if n == name]
        if not results:
            # CROSS-TURN SCOPE FIX (FORTNITE PROCESS-VERIFICATION
            # ticket): an empty turn_tool_calls here used to mean an
            # automatic fabrication verdict — but a LATER turn asking
            # about (or disputing) a launch from an EARLIER turn always
            # has empty turn_tool_calls, with no open_app call of its
            # own to check. Consult live process state instead of
            # asserting the negative blind — see
            # _reply_claims_a_still_running_app / _confirmed_launches.
            if name == "open_app" and _reply_claims_a_still_running_app(reply):
                continue
            return fallback
        if not results[-1].startswith(_OK_PREFIX):
            return _strip_ok(results[-1])
    return None

# gpt-oss occasionally emits exotic Unicode whitespace (narrow/no-break
# spaces, em/en spaces, ideographic space) instead of a plain ASCII
# space, plus zero-width characters — confirmed via raw-vs-displayed
# logging on a garbled "Now playing 'Calm Down' by Burna Boy."
# reply (root cause of the "'Calma … … …'" bubble: Inter
# has no glyph for U+202F/U+00A0, so it renders as a stray dot-like
# mark). Normalized at the stream source so neither the live bubble nor
# the final reply ever shows them.
_EXOTIC_SPACE_CODEPOINTS = (
    "          "
    "     　"
)
_ZERO_WIDTH_CODEPOINTS = "​‌‍﻿"
_EXOTIC_SPACE_RE = re.compile("[   -   　]")
_ZERO_WIDTH_RE = re.compile("[​‌‍﻿]")

def _normalize_stream_text(text: str) -> str:
    if not text:
        return text
    text = _EXOTIC_SPACE_RE.sub(" ", text)
    return _ZERO_WIDTH_RE.sub("", text)

_LEAKED_TOOLCALL_RE = re.compile(
    r"<function\b.*?</function>", re.IGNORECASE | re.DOTALL)
_LEAKED_TOOLCALL_OPEN_RE = re.compile(r"<function\b.*$", re.IGNORECASE | re.DOTALL)
# MARKER LEAK REGRESSION: _StreamGate._BRACKET_TEMPLATES already withholds
# a leaking "[Actions performed...]" marker live, token-by-token — but
# that guard only runs during an actual STREAMED round. The non-streaming
# fallback path (a mid-stream network drop, or a round that never streams
# at all) hands back one complete blob with no incremental gate in front
# of it at all, and this completion-time safety net had a regex for
# "<function...>" leaks only, nothing for the bracket marker — so a
# fabricated "[Actions performed this turn: open_url: ...]" sailed
# straight through on that path (the existing leak-guard test only ever
# exercised the streaming path, which is why it never caught this).
_LEAKED_ACTIONS_MARKER_RE = re.compile(
    r"\[actions?\s+performed\b.*?\]", re.IGNORECASE | re.DOTALL)
_LEAKED_ACTIONS_MARKER_OPEN_RE = re.compile(
    r"\[actions?\s+performed\b.*$", re.IGNORECASE | re.DOTALL)

def strip_leaked_tool_calls(text: str) -> str:
    """gpt-oss occasionally leaks raw '<function=name>{...}</function>'
    tool-call syntax, or Kogane's own internal '[Actions performed
    this turn: ...]' bookkeeping note, into the visible text channel
    instead of using the proper tool_calls delta / staying out of the
    model's own generated reply — the live streaming gate (_StreamGate)
    withholds both in real time; this is the same cut applied to the
    fully assembled text as a completion-time safety net for whatever
    never went through that gate (the non-streaming fallback path,
    or a leak truncated by max_tokens with no closing tag/bracket)."""
    text = _LEAKED_TOOLCALL_RE.sub("", text)
    text = _LEAKED_TOOLCALL_OPEN_RE.sub("", text)
    text = _LEAKED_ACTIONS_MARKER_RE.sub("", text)
    text = _LEAKED_ACTIONS_MARKER_OPEN_RE.sub("", text)
    return text.strip()

_PLAYED_NAME_RE = re.compile(
    r"Now playing(?: the \w+)? '([^']+)'|Playing more (.+?) from your recent listening")

def _extract_played_name(query: str, result: str) -> str:
    """Best-effort item name for the B3 play_music hard-cap message — pulled
    from the tool's own success wording so it reads naturally ("Money
    Trees" rather than the raw search query); falls back to the query
    itself if the result text doesn't match (fallback-path wording, etc.)."""
    m = _PLAYED_NAME_RE.search(result)
    if not m:
        return query or "that"
    return (m.group(1) or m.group(2) or "").strip() or (query or "that")

_QUEUED_COUNT_RE = re.compile(r"^Queued (\d+) tracks?:")

def _extract_queued_count(result: str) -> int:
    """How many tracks a queue action's OWN success wording confirms it
    queued — read from the tool's own text (never trusted separately),
    used to advance the per-turn queue_posts_this_turn budget."""
    stripped = _strip_ok(result)
    m = _QUEUED_COUNT_RE.match(stripped)
    if m:
        return int(m.group(1))
    if stripped.startswith("Queued '"):
        return 1
    return 0

# ── RUNTIME CONTEXT (music state) ────────────────────────────────────
# Tracks the last CONFIRMED play_music success so _runtime_context can
# report "playing X by Y" with no extra Spotify API call — pulled from
# the tool's own honest success wording, same source _PLAYED_NAME_RE
# reads, never a separate poll.
_MUSIC_STATE_RE = re.compile(
    r"^Now playing (?:the album |the playlist )?'([^']+)'(?:\s*\([^)]*\))?"
    r"(?:\s+by\s+(.+))?\.$|"
    r"^Playing more (.+?) from your recent listening\.$")
_rt_music_state: str | None = None   # "<track> by <artist>" or "<name>", or None

def _update_music_state(result: str) -> None:
    global _rt_music_state
    m = _MUSIC_STATE_RE.match(_strip_ok(result))
    if not m:
        return
    name = m.group(1) or m.group(3)
    artist = m.group(2)
    if not name:
        return
    state = f"{name} by {artist}" if artist else name
    _rt_music_state = state[:100]

# Mirrors KoganeWindow._last_vision_b64/._vision_turn_count (GUI instance
# state _system_prompt/_runtime_context, both free functions, can't reach
# directly) — kept in sync via _sync_capture_runtime_state, called at
# every site that mutates those two attributes.
_rt_capture_turns_left: int | None = None   # None = no held capture

def _sync_capture_runtime_state(vision_b64: str | None, vision_turn_count: int) -> None:
    global _rt_capture_turns_left
    _rt_capture_turns_left = (None if vision_b64 is None
                               else max(0, _VISION_EXPIRY_TURNS - vision_turn_count))

# REVERSE IMAGE SEARCH FOR "WHO IS THIS" — CHAIN TO GROUNDING: set True
# the moment _dispatch_identify_capture_fastpath actually opens Google
# Lens for a held capture; consumed (cleared) on the very next _on_send
# call regardless of outcome — single-shot, exactly one turn's grace,
# never a standing mode. If that next message reports a name back
# (_extract_identify_name_report matches), it's routed straight to
# _run_hard_grounding instead of the ordinary chat/vision loop; anything
# else just clears the flag silently and proceeds normally.
_rt_awaiting_identify_name: bool = False

# ── ACTION SHORT-CIRCUIT (skip the follow-up model call) ────────────────
# These tools are simple, terminal actions whose own result string is
# already honestly worded (rule 7) — for a turn that called exactly ONE
# of them and got a confirmed success, re-sending it to the model just to
# have it paraphrase that same string back is a wasted round-trip, and
# risks the model respelling/garbling it (e.g. "Tems" -> "Temas") along
# the way — or, for a Google Calendar event, fabricating a "Confirmed...
# in Outlook" claim out of thin air. Everything else (web_answers,
# view_screen, clipboard, remember_fact, multi-tool turns, failures/
# fallbacks) still needs the follow-up call for synthesis or honest
# failure wording.
# TOOL COUNT REDUCTION ticket, FIX A: "play" (the merged schema/dispatch
# name), "play_music" and "play_video" (the resolved-platform bookkeeping
# names recorded in turn_tool_calls, see resolved_name in the round loop)
# ALL need to be members here — two different consumers of this set key
# on two different name spaces: the status-line suppression inside
# _run_tool tests its own dispatch-level `name` param ("play"), while
# every consumer that walks turn_tool_calls (_progress_honesty_summary,
# the compound unverified-step check, the short-circuit check) tests the
# RECORDED name ("play_music"/"play_video"). Three entries where there
# used to be two, not a straight swap.
ACTION_TOOLS = {"play", "play_music", "play_video", "media_control",
                 "set_reminder", "open_app", "open_url",
                 "create_calendar_event", "start_call"}

# TYPED OUTCOMES (COMPOUND HONESTY ticket, FIX A): three states, never
# inferred by matching arbitrary words in a result string. Every
# ACTION_TOOLS function marks its own return value with the matching
# marker at the EXACT point — and only the point — its outcome is
# decided (a checked HTTP status, a verifier poll, a caught exception).
# _action_outcome is the ONE place that reads the marker; every
# reporting-layer consumer (honesty summary, clause satisfaction,
# compound guard, fabrication guards) goes through it or
# _is_confirmed_action_success, never a bespoke .startswith/word-match
# of its own.
_OUTCOME_CONFIRMED = "CONFIRMED"
_OUTCOME_UNVERIFIED = "UNVERIFIED"
_OUTCOME_FAILED = "FAILED"

def _action_outcome(result: str) -> str:
    if result.startswith(_OK_PREFIX):
        return _OUTCOME_CONFIRMED
    if result.startswith(_UNVERIFIED_PREFIX):
        return _OUTCOME_UNVERIFIED
    return _OUTCOME_FAILED

def _is_confirmed_action_success(result: str) -> bool:
    """Uniform marker check, not a per-tool wording guess: an ACTION_TOOLS
    result only earns the short-circuit (displayed verbatim, no model
    round-trip) if it carries the explicit _OK_PREFIX marker each tool
    prefixes onto its own return value at the exact point — and only the
    point — the outcome is CONFIRMED (e.g. a checked HTTP status, a
    caught exception meaning otherwise). A fallback/failure string
    worded honestly, with no marker, always falls through to the normal
    model follow-up so it gets a proper conversational reply instead of
    being flashed verbatim. An UNVERIFIED result (see _UNVERIFIED_PREFIX)
    is deliberately NOT a success here either — it's a real third state,
    read separately via _action_outcome."""
    return _action_outcome(result) == _OUTCOME_CONFIRMED

# ── COMPOUND REQUEST DETECTION (COMPOUND COMMANDS DROPPED BY SHORT-
# CIRCUIT) ───────────────────────────────────────────────────────────────
# The reported bug: "open notepad and add my details" logged
# "tool call: open_app" then "short-circuit: open_app" and the turn
# ended — gpt-oss doesn't support parallel tool calls, so a compound
# request arrives as ONE tool call per round, and the ACTION SHORT-
# CIRCUIT above (len(turn_tool_calls) == 1) treated that first call as
# the whole turn, never giving the model a further round to issue the
# second one. Detected here, data-level (CLAUDE.md rule 8), before the
# short-circuit decision below ever runs.
# STRUCTURAL COMPOUND DETECTION (verb-agnostic — see the ticket that
# replaced the original verb-counting design): the original
# _compound_intent_count counted recognized tool-verb hits
# (open|play|search|...). That's a whitelist, and whitelists are always
# incomplete — the reported bug's own input, "bring up a discussion on
# youtube about feminism, play the video", undercounted to 1 because
# "bring up" matched no verb in the list, only "play" did. That single
# miscount silently disabled BOTH the short-circuit guard and the v9.96
# clause-diff re-entry (both used to gate on the verb-derived compound
# flag) — the second clause never got a further round, not because the
# model chose to skip it, but because detection never saw two intents at
# all. The fix segments the message FIRST, with no verb recognition
# involved, and derives everything else from segment count:
#   1. split on and/then/also/plus/after-that, commas, and semicolons —
#      the same shape a player actually writes multi-part requests in;
#   2. drop segments that carry no content of their own beyond a small,
#      closed set of function/placeholder words (pronouns, articles,
#      "something"/"else"/etc) — this is what keeps "play money trees
#      then something else" a SINGLE intent ("something else" is the
#      trailing object of "play", not an independent second clause), and
#      it is categorically different from a verb whitelist: it never
#      needs to recognize an action word to work, so "fire up spotify",
#      "load my playlist", "throw on some jazz" all segment correctly
#      with zero additions to any list.
_COMPOUND_CLAUSE_SPLIT_RE = re.compile(
    r"\b(?:and then|and also|and|then|also|after that|plus)\b|[,;]\s*", re.IGNORECASE)
_COMPOUND_SEGMENT_FILLER_WORDS = {
    "a", "an", "the", "it", "that", "this", "them", "those", "these",
    "else", "too", "just", "to", "for", "of", "and", "or", "but",
    "some", "any", "something", "anything", "stuff", "thing", "things",
}

def _segment_has_content(segment: str) -> bool:
    """True if the segment carries at least one word outside the closed
    filler set above — a genericity/function-word check, not an
    action-verb check, so it never needs to "know" any particular verb."""
    words = re.findall(r"[a-z']+", segment.lower())
    return any(w not in _COMPOUND_SEGMENT_FILLER_WORDS for w in words)

def _split_compound_clauses(text: str) -> list:
    """The player's own message, split on and/then/also/plus/after-that,
    commas, and semicolons, then filtered to segments with real content
    of their own — 'set a reminder in 10 minutes and play kendrick' ->
    ['set a reminder in 10 minutes', 'play kendrick']; 'bring up X on
    youtube, play the video' -> ['bring up X on youtube', 'play the
    video'] (comma alone splits it — no and/then needed); 'play money
    trees then something else' -> ['play money trees'] only (the second
    segment is pure filler, so it's dropped rather than counted as a
    second intent)."""
    parts = _COMPOUND_CLAUSE_SPLIT_RE.split(text or "")
    segments = [p.strip() for p in parts if p.strip()]
    return [s for s in segments if _segment_has_content(s)]

def _compound_intent_count(text: str) -> int:
    """Number of structural clauses in one message — >=2 means COMPOUND
    (two action intents in one turn). See _split_compound_clauses for
    the verb-agnostic segmentation this counts."""
    return len(_split_compound_clauses(text))

def _is_compound_request(text: str) -> bool:
    return _compound_intent_count(text) >= 2

# CLAUSE -> EXPECTED TOOL (best-effort, NOT what drives compound
# detection above): _TOOL_VERB_RE/_CLAUSE_VERB_TOOL_MAP still recognize a
# closed set of known verbs to give the re-entry diff below a SPECIFIC,
# order-independent match ("set a reminder ... and play kendrick" ->
# clause 1 needs set_reminder/create_calendar_event, clause 2 needs
# play_music/media_control/play_video, regardless of which one the model
# actually called first). This is a real, still-needed remaining caller
# of _TOOL_VERB_RE (requirement: report every caller and whether it
# still needs verb-gating) — but it is no longer load-bearing for
# detecting COMPOUND-ness itself, only for naming which tool a clause
# with a KNOWN verb expects; _unaddressed_compound_clauses below has its
# own verb-agnostic fallback for a clause whose verb isn't in this map.
_TOOL_VERB_RE = re.compile(
    r"\b(?:open|play|search|write|add|create|send|remind|set|queue|call|"
    r"draft|read|snip)\b", re.IGNORECASE)
_CLAUSE_VERB_TOOL_MAP = {
    "open": {"open_app", "open_url"},
    "play": {"play_music", "media_control", "play_video"},
    "search": {"search_web", "web_answers"},
    "write": {"create_document", "compose_email"},
    "add": {"remember_fact", "add_contact"},
    "create": {"create_document", "create_calendar_event"},
    "send": {"send_email", "compose_email"},
    "remind": {"set_reminder"},
    "set": {"set_reminder", "create_calendar_event"},
    "queue": {"play_music"},
    "call": {"start_call"},
    "draft": {"compose_email"},
    "read": {"read_document", "read_contacts_csv"},
    # "snip" has no callable tool of its own (a UI trigger, see
    # view_screen) — deliberately absent, so a clause built around it
    # never gets flagged (nothing deterministic to check it against).
}

def _clause_expected_tools(clause: str) -> set:
    """Union of plausible tool names for every recognized verb in this
    clause — deliberately permissive (one verb can map to several
    tools, e.g. 'set' -> reminder or calendar event) since this only
    ever answers 'was ANYTHING matching this clause even attempted',
    never which exact tool was the intended one. Empty when the clause's
    verb isn't in the closed map above (e.g. an unknown action word) —
    _unaddressed_compound_clauses falls back to a coarser, still
    verb-agnostic check for exactly that case, it never just excludes it."""
    expected = set()
    for verb in _TOOL_VERB_RE.findall(clause or ""):
        expected |= _CLAUSE_VERB_TOOL_MAP.get(verb.lower(), set())
    return expected

_SATISFACTION_OVERLAP_MIN_LEN = 4

# TURN_TOOL_CALLS DEDUPE (COMPOUND HONESTY ticket, FIX A — the actual
# root cause of "both halves reported as failures when both succeeded"):
# a retried ACTION_TOOLS call (e.g. play_music failing once on a device
# that hadn't registered yet, then succeeding once it had) used to
# leave BOTH entries sitting in turn_tool_calls — _progress_honesty_
# summary and the compound guard below walk every entry unconditionally,
# so the stale FAILED one still produced its own "I couldn't finish
# this part" line even though the SAME action later confirmed. Fixed at
# the single point every real call gets recorded (see
# _record_turn_tool_call), not by patching each reporting consumer to
# guess which entries are "the same action" after the fact.
_ACTION_IDENTITY_ARG = {
    "play_music": "query", "play_video": "query", "open_app": "name",
    "open_url": "url", "media_control": "action", "set_reminder": "message",
    "create_calendar_event": "title", "start_call": "contact",
}

def _action_identity_key(name: str, args: dict) -> str:
    """Which REAL-WORLD target a call names, from its OWN arguments —
    never from the result text (that's exactly the free-text-parsing
    this ticket removes). Two calls to the SAME tool with the SAME
    identity are the SAME action attempted twice — a later CONFIRMED
    result supersedes an earlier FAILED/UNVERIFIED one for it. A tool
    with no known primary field, or an unrecognized one, falls back to
    the full argument set — under-collapses rather than ever risking a
    wrong merge that hides a genuinely distinct action (rule 12: two
    DIFFERENT open_app targets, e.g. 'open notepad and open calculator',
    must never be treated as one)."""
    field = _ACTION_IDENTITY_ARG.get(name)
    if field and isinstance(args, dict) and field in args:
        return str(args[field]).strip().lower()
    return json.dumps(args or {}, sort_keys=True)

def _record_turn_tool_call(turn_tool_calls: list, call_args_list: list,
                            dedup_index: dict, name: str, raw_result: str,
                            args: dict) -> None:
    """The ONLY way a real tool execution should land in turn_tool_calls
    from here on — replaces a same-identity earlier entry in place
    (latest outcome wins for THAT target) instead of appending a
    duplicate, and keeps call_args_list index-aligned with
    turn_tool_calls for _clause_satisfied_by_result's own arg-aware
    rescue (FIX C)."""
    key = (name, _action_identity_key(name, args))
    idx = dedup_index.get(key)
    if idx is not None:
        turn_tool_calls[idx] = (name, raw_result)
        call_args_list[idx] = args
    else:
        dedup_index[key] = len(turn_tool_calls)
        turn_tool_calls.append((name, raw_result))
        call_args_list.append(args)

def _clause_satisfied_by_result(clause: str, turn_tool_calls: list,
                                 call_args: list | None = None) -> bool:
    """OVER-SEGMENTATION RESCUE (CONFIRMED-A-DOUBLE-FAILURE ticket): a
    clause whose own recognized verb maps to a DIFFERENT tool than what
    actually ran can still be the SAME real-world action described
    twice — "ill send it to X" and "open it in my gmail" are one
    compose_email(provider='gmail') call, not two, but "send"->
    {send_email,compose_email} and "open"->{open_app,open_url} share no
    tool name, so the primary verb-set check alone can't see it.

    Deliberately NOT fixed by widening _CLAUSE_VERB_TOOL_MAP (e.g. adding
    compose_email to "open"'s set) — that's a blanket rule with no
    relation to what actually ran, and would just as happily "satisfy" a
    genuinely-dropped, unrelated "open spotify" clause with a same-turn
    email call. Instead this checks REAL evidence: distinctive content
    words (>=4 chars, not filler, not the clause's own recognized verb —
    matching the verb trivially proves nothing) drawn from the clause,
    checked against a CONFIRMED executed call's own result text.

    THRESHOLD — FULL COVERAGE, NOT ANY OVERLAP (tightened after review: a
    false positive here silently drops a genuinely unaddressed clause,
    which is WORSE than one extra honest "couldn't finish" report, so
    per rule 12 this must fail toward reporting on any doubt). An
    earlier version rescued on ANY single shared word, which is unsafe:
    "open spotify" and "open my spotify playlist doc" both mention
    'spotify', but the second clause also names 'playlist' — content
    the executed open_app(spotify) result never confirms — a single
    shared word would have wrongly rescued it, silently dropping a
    distinct, never-attempted action. The rescue now requires the
    clause's ENTIRE distinctive-word set to be a SUBSET of the result's
    words — every distinctive thing the clause names must be confirmed,
    not just one of them. A clause with only one distinctive word
    ("open it in my gmail" -> just 'gmail') is still rescued outright
    once that word is confirmed; a clause naming several things is only
    rescued if the result confirms all of them. Requiring
    _is_confirmed_action_success also keeps this fail-safe — a merely-
    attempted-but-failed call can never rescue a clause from being
    honestly reported.

    call_args (OFF-BY-CONTENT RESCUE, COMPOUND HONESTY ticket, FIX C):
    matching against the tool's RESULT text alone is fragile whenever
    that text quotes externally-fetched content the player never wrote
    — a play_video result echoes the ACTUAL YouTube title found
    ("Kendrick Lamar - euphoria"), which has no obligation to contain
    every word the player's own clause used ("music video"). The tool
    CALL's own arguments (e.g. play_video's query="kendrick lamar music
    video on youtube") are what the model actually extracted FROM the
    clause, so they're checked too — call_args[i] is the arguments dict
    for turn_tool_calls[i] (same index, kept aligned by
    _record_turn_tool_call), optional and omitted by existing callers/
    tests with no behavior change. This is still never a verb-map fix
    (rule 11) — it works for ANY tool, regardless of which one the verb
    map predicted."""
    verbs = {v.lower() for v in _TOOL_VERB_RE.findall(clause or "")}
    clause_words = {
        w for w in re.findall(r"[a-z']+", (clause or "").lower())
        if len(w) >= _SATISFACTION_OVERLAP_MIN_LEN
        and w not in _COMPOUND_SEGMENT_FILLER_WORDS
        and w not in verbs
    }
    if not clause_words:
        return False
    for i, (_name, raw_result) in enumerate(turn_tool_calls):
        if not _is_confirmed_action_success(raw_result):
            continue
        result_words = {
            w for w in re.findall(r"[a-z']+", _strip_ok(raw_result).lower())
            if len(w) >= _SATISFACTION_OVERLAP_MIN_LEN
            and w not in _COMPOUND_SEGMENT_FILLER_WORDS
        }
        arg_words = set()
        if call_args is not None and i < len(call_args) and call_args[i]:
            arg_text = " ".join(str(v) for v in call_args[i].values())
            arg_words = {
                w for w in re.findall(r"[a-z']+", arg_text.lower())
                if len(w) >= _SATISFACTION_OVERLAP_MIN_LEN
                and w not in _COMPOUND_SEGMENT_FILLER_WORDS
            }
        if clause_words <= (result_words | arg_words):
            return True
    return False

def _unaddressed_compound_clauses(user_visible: str, turn_tool_calls: list,
                                   call_args: list | None = None) -> list:
    """Structural clauses (see _split_compound_clauses) not yet covered
    by this turn's genuine tool calls. A clause with a RECOGNIZED verb
    gets a specific, order-independent check: its expected-tool set must
    intersect what actually ran. A clause whose verb ISN'T recognized
    (previously always excluded here — the exact way an unknown-verb
    clause like "fire up spotify" could vanish with zero trace) falls
    back to a coarse rule gated on REAL EXECUTION STATE, never a guess:
    only once this turn has ALREADY produced at least one genuine tool
    call — concrete proof the message needed tools at all — and the
    call count hasn't caught up with the clause count. A message that
    produced ZERO tool calls all turn is never treated as having a
    dropped action, no matter how many comma-joined clauses it segments
    into — segmentation alone can't tell an analytical question ("why
    does X happen, compare with Y") from a real two-part command, and
    without a single confirmed tool call there is no evidence to justify
    inventing one. This is why the short-circuit guard (which only ever
    costs an EXTRA round on a heuristic miss) carries the real weight of
    "give an unrecognized verb its own round" — this function only ever
    forces a re-entry once execution has already proven the turn is
    action-shaped.

    Either branch above is still overridden by _clause_satisfied_by_result
    when a clause LOOKS unaddressed by tool name alone but an already-
    executed, CONFIRMED call's own result text shows it's the same real
    action described a second way (see that function's own docstring —
    the "ill send it to X" / "open it in my gmail" ticket)."""
    clauses = _split_compound_clauses(user_visible)
    if len(clauses) < 2:
        return []
    executed = {name for name, _ in turn_tool_calls}
    unaddressed = []
    for c in clauses:
        expected = _clause_expected_tools(c)
        if expected:
            if (not (expected & executed)
                    and not _clause_satisfied_by_result(c, turn_tool_calls, call_args)):
                unaddressed.append(c)
        elif turn_tool_calls and len(turn_tool_calls) < len(clauses):
            if not _clause_satisfied_by_result(c, turn_tool_calls, call_args):
                unaddressed.append(c)
    return unaddressed

# Bounds the tool loop for a compound turn now that it's no longer cut
# short by the (suppressed) action short-circuit — MAX_TOOL_ROUNDS alone
# would let a pathological turn keep issuing calls for 5 whole rounds.
_COMPOUND_TOOL_CALL_CAP = 4

def _progress_honesty_summary(turn_tool_calls: list) -> str:
    """Compound-turn wrap-up: state what happened and what did not,
    action by action, instead of a generic 'could not be completed'
    that would erase confirmed successes alongside one later failure
    (rule: never claim more than what a confirming tool result showed,
    but never hide a real success either).

    SUCCESSES FIRST (A2, item 1): evidence — "set a reminder in 10
    minutes and play kendrick" -> the reminder succeeded but the reply
    was ONLY the Spotify failure text; the reminder was never mentioned
    at all (a bug upstream of this function — turn_tool_calls simply
    didn't carry it that time). This function's OWN part was call-order
    joining, which just happens to read fine when the success came
    first — but the ticket's own example phrasing ("Reminder set...
    Spotify opened but...") is successes-before-failures regardless of
    which order the tools actually ran in, so that's what this states
    now rather than leaving it to coincide with call order.

    FAILURE LABEL SCOPED TO ACTION_TOOLS (CONFIRMED-A-DOUBLE-FAILURE
    ticket, FIX C): the "I couldn't finish this part:" wording used to
    apply to ANY marker-less result, from ANY tool — but _OK_PREFIX is
    only a convention ACTION_TOOLS (plus the synthetic "(unattempted)"
    entries the compound re-entry above appends) actually use. A tool
    outside that set (create_document, remember_fact, web_answers,
    research, add_contact, ...) that returns a genuine, honestly-worded
    success with no marker — compose_email's own success text was
    exactly this case, the reported bug — got wrapped in the failure
    template purely for lacking a marker it was never using. Anything
    outside ACTION_TOOLS/"(unattempted)" is now shown NEUTRALLY instead:
    its own text stands as-is, never guessed at as success OR failure by
    this function (the tool's own wording is already the honest outcome,
    per rule 7/8 — this function's job is only to avoid the MODEL's
    synthesis papering over a real ACTION_TOOLS failure, not to
    re-judge every other tool's result).

    ONE REPORT, NOT ONE PER CLAUSE (COMPOUND HONESTY ticket, FIX D): two
    unsatisfied ACTION_TOOLS/"(unattempted)" entries used to each get
    their OWN "I couldn't finish this part:" prefix, which reads as two
    separate complaints even though it's one honest wrap-up — now every
    failure this turn is folded into a SINGLE such sentence. UNVERIFIED
    (see _action_outcome) is a real third bucket: attempted, and neither
    claimed as done nor reported as failed — its own single sentence,
    never merged into the failure line."""
    if not turn_tool_calls:
        return "I wasn't able to complete that."
    successes, other, unverified, failures = [], [], [], []
    for name, raw_result in turn_tool_calls:
        text = _strip_ok(raw_result)
        outcome = _action_outcome(raw_result)
        if outcome == _OUTCOME_CONFIRMED:
            successes.append(text)
        elif outcome == _OUTCOME_UNVERIFIED:
            unverified.append(text)
        elif name in ACTION_TOOLS or name == "(unattempted)":
            failures.append(text)
        else:
            other.append(text)
    parts = successes + other
    if unverified:
        parts.append("Not confirmed yet: " + " ".join(unverified))
    if failures:
        parts.append("I couldn't finish this part: " + " ".join(failures))
    return " ".join(parts)

# ── RISK REGISTRY (reversibility) ───────────────────────────────────────
# Per-tool reversible flag — P2's Undo toast keys off this (plus a real
# inverse in _UNDO_INVERSE below); P3's confirm gate keys off the SAME
# registry (irreversible = one explicit confirm instead) so the two
# never both fire for one action. Anything not listed defaults to
# reversible.
TOOL_REVERSIBLE = {
    "set_reminder": True,
    "remember_fact": True,
    "send_email": False,             # actually leaves the player's outbox — no undo
    "delete_calendar_event": False,  # a real deletion where it's possible at all (Outlook)
}

def _tool_is_reversible(name: str) -> bool:
    return TOOL_REVERSIBLE.get(name, True)

# The Undo toast's leading label — per tool, since "Reminder set" would
# be wrong wording for a remembered fact and vice versa.
_UNDO_TOAST_LABELS = {
    "set_reminder": "Reminder set",
    "remember_fact": "Fact remembered",
}

# Undo is only ever offered where a TRUE inverse is wired up here — a
# reversible flag alone isn't enough (a tool could be conceptually
# reversible but not have its undo implemented yet).
_UNDO_INVERSE = {
    "set_reminder": lambda ref: db_delete_reminder(int(ref)),
    "remember_fact": lambda ref: db_delete_fact(int(ref)),
}

def undo_tool_action(tool_name: str, ref: str) -> bool:
    """Calls the real inverse for an [UNDO:tool:ref] marker — never a
    blind 'Undone.' claim; the GUI's toast confirms neutrally only when
    this actually returns True (the row genuinely existed and was
    removed), consistent with rule 7 (honest outcomes only)."""
    inverse = _UNDO_INVERSE.get(tool_name)
    if inverse is None:
        return False
    try:
        return bool(inverse(ref))
    except Exception as exc:
        print(f"[Kogane] undo failed for {tool_name}:{ref}: {_fmt_err(exc)}", flush=True)
        return False

# ── CONFIRM GATE (irreversible actions) ─────────────────────────────────
# One explicit confirm, driven by a real UI button (ConfirmBar) — NOT the
# old text-based "did the player just say yes" gate send_email used to
# have (that bespoke _pending_email/_CONFIRM_RE mechanism is retired;
# send_email now goes through this exact same path as any other
# irreversible tool). The model calls the tool ONCE; confirming/
# cancelling happens directly in the GUI without another model round-trip
# — this bypasses the P4 clarify-question budget entirely, since it's a
# safety confirm, not a clarifying question.
_pending_confirm: dict | None = None   # {"tool","args","restate","verb_label","created_at"}

_CONFIRM_VERB_LABEL = {
    "send_email": "Send email",
    "delete_calendar_event": "Delete event",
}

def _request_confirm(tool_name: str, args: dict, restate: str) -> str:
    global _pending_confirm
    verb_label = _CONFIRM_VERB_LABEL.get(tool_name, "Confirm")
    _pending_confirm = {"tool": tool_name, "args": dict(args), "restate": restate,
                        "verb_label": verb_label, "created_at": datetime.now()}
    return (f"{restate} Ask the player to confirm using the on-screen buttons — "
            f"do NOT call this again; the confirm/cancel happens directly in the "
            f"UI. [CONFIRM:{tool_name}]")

def _execute_confirmed_action(tool_name: str, args: dict) -> str:
    """Invoked DIRECTLY by the ConfirmBar's verb click — never through the
    model. Same honesty rule as everywhere else: the returned text is the
    real outcome, success wording only after it's actually confirmed."""
    if tool_name == "send_email":
        return _execute_send_email(args.get("to", ""), args.get("subject", ""),
                                    args.get("body", ""))
    if tool_name == "delete_calendar_event":
        return tool_delete_calendar_event(args.get("title", ""), args.get("date", ""))
    return f"Unknown confirmable action: {tool_name}"

# ── CLARIFY PROMPT (missing required detail) — P4 ───────────────────────
# One short, specific question — with tap-to-answer chips where the
# options are enumerable — instead of a tool just refusing outright. A
# per-conversation budget caps how many times this fires; once spent,
# the tool falls back to a sensible default + P2's assumption chip
# instead of asking again (never a THIRD "which do you mean?").
_pending_clarify: dict | None = None   # {"tool","param","prompt","options","other_args","created_at"}
_CLARIFY_BUDGET_MAX = 2   # per conversation
_clarify_asks_by_conv: dict = {}   # {conv_id: count}

def _clarify_budget_exhausted(conv_id) -> bool:
    return _clarify_asks_by_conv.get(conv_id, 0) >= _CLARIFY_BUDGET_MAX

def _request_clarify(tool_name: str, param: str, prompt: str, other_args: dict,
                      options: list | None = None) -> str:
    global _pending_clarify
    conv_id = _active_conv_id
    _clarify_asks_by_conv[conv_id] = _clarify_asks_by_conv.get(conv_id, 0) + 1
    _pending_clarify = {"tool": tool_name, "param": param, "prompt": prompt,
                         "options": list(options or []), "other_args": dict(other_args),
                         "created_at": datetime.now()}
    print(f"[Kogane] clarify ask: {tool_name}.{param}", flush=True)
    opts_text = f" Options: {', '.join(options)}." if options else ""
    return (f"{prompt}{opts_text} Ask the player this ONE short, specific question and "
            f"wait for their answer — do NOT guess, and do NOT call the tool again "
            f"yourself; their answer resolves it directly. [NEED_PARAM:{tool_name}:{param}]")

def _uncertainty_gate(tool_name: str, param: str, candidates: list,
                       question: str, other_args: dict) -> tuple:
    """GENERALIZED DECISION GATE (UNIVERSAL UNCERTAINTY CONTRACT ticket,
    item 1): lifts set_reminder's own dispatch pattern (see _run_tool's
    "time" clarify branch — resolve deterministically, ask if ambiguous
    UNLESS the per-conversation question budget is spent, in which case
    act on the best guess with the assumption disclosed) into one
    function any ambiguous-lookup tool can call — the SAME budget now
    governs every caller instead of only set_reminder.

    candidates: already resolved and ordered, best match first (empty =
    nothing to offer at all — a pure decision function, no lookup logic
    of its own; the caller already did the matching).

    Returns (decision, payload):
      ("miss", None)             — no candidates; caller's existing
                                    honest miss wording applies
      ("act", candidates[0])     — exactly one candidate, OR 2+ but the
                                    question budget is spent — caller
                                    acts on this one and MUST disclose it
                                    as an assumption in the reply
      ("ask", ToolAmbiguous(…))  — 2-5 candidates and budget available;
                                    caller returns the ToolAmbiguous AS
                                    THE TOOL RESULT verbatim (FIX B: ONE
                                    clarification mechanism, not two —
                                    every _uncertainty_gate caller
                                    (open_app's semantic branch,
                                    compose_email/start_call's contact
                                    ambiguity, start_call's app ask) now
                                    gets a real ClarifyChoice picker,
                                    never a bracket tag the model has to
                                    relay verbatim to render at all).
    """
    if not candidates:
        return ("miss", None)
    if len(candidates) == 1:
        return ("act", candidates[0])
    if _clarify_budget_exhausted(_active_conv_id):
        print(f"[Kogane] uncertainty gate: {tool_name}.{param} budget spent — "
              f"acting on best candidate {candidates[0]!r} instead of asking",
              flush=True)
        return ("act", candidates[0])
    conv_id = _active_conv_id
    _clarify_asks_by_conv[conv_id] = _clarify_asks_by_conv.get(conv_id, 0) + 1
    print(f"[Kogane] clarify ask (ClarifyChoice): {tool_name}.{param}", flush=True)
    picker_candidates = [{"label": c, "secondary": "", "value": c}
                          for c in candidates[:5]]
    return ("ask", ToolAmbiguous(tool_name, param, question, picker_candidates, other_args))

# ── CLARIFY CHOICE (structural ambiguous-RESULT picker) ─────────────────
# Distinct from both _pending_confirm and _pending_clarify above: those
# two work by embedding a bracket tag ([CONFIRM:...]/[NEED_PARAM:...]) in
# the TOOL'S OWN RETURN STRING, trusting the model to relay that tag
# verbatim into its own final reply — the GUI only renders the widget if
# the tag survives into the model's text. That's a real gap (logged as
# its own pending_queue item): a model paraphrase can silently drop the
# tag, and the widget just never appears. ClarifyChoice closes that gap
# by never routing through the model's text at all — a tool returns this
# TYPE (not a string) the instant its own confidence rule is unmet, the
# round loop isinstance()-checks for it right where the tool call
# happens, and the GUI renders the picker off the plain _pending_
# clarify_choice flag directly — never gated on anything the model wrote.
class ToolAmbiguous:
    """Returned INSTEAD OF a str by a tool whose confidence rule (defined
    by the tool itself, in code — e.g. open_app's own _resolve_app_index
    tie-breaking) is unmet: 2-5 real candidates, no confident single
    winner. candidates: [{"label","secondary","value"}, ...] — value is
    whatever the tool needs back to resume (e.g. the raw app-index key);
    label/secondary are display-only. other_args: whatever else resuming
    the tool call needs (e.g. the original typed query, for caching)."""
    __slots__ = ("tool", "param", "prompt", "candidates", "other_args")

    def __init__(self, tool: str, param: str, prompt: str, candidates: list,
                 other_args: dict):
        self.tool = tool
        self.param = param
        self.prompt = prompt
        self.candidates = candidates
        self.other_args = dict(other_args)

# Single-slot pending state, same convention as _pending_confirm/
# _pending_clarify — armed the instant a ToolAmbiguous surfaces in the
# round loop, cleared on resolve, dismiss, a new message being sent, or
# the panel being hidden (never left armed for an unrelated later
# message to stumble into).
_pending_clarify_choice: dict | None = None  # {"tool","param","prompt","candidates","other_args","created_at"}

def _arm_ambiguous_choice(raw_result, tool_name: str) -> bool:
    """Shared by every call site that hands _run_tool's raw return to a
    caller that might feed it to the model (queued play_music included —
    fast paths included, not just the primary tool-call branch): arms
    _pending_clarify_choice in code the instant raw_result is a
    ToolAmbiguous. Returns True when it armed — the caller MUST end the
    turn immediately (return _AMBIGUOUS_SENTINEL, same shape as
    _SNIP_SENTINEL) rather than feed anything to the model: the model
    must never see an ambiguous result, so it can never narrate one
    (FIX A — a prior version swapped in an instruction string and let
    the round loop continue, which bought an extra, unnecessary model
    round that had nothing real to report). Returns False (a no-op) when
    raw_result isn't ambiguous, in which case it's untouched."""
    global _pending_clarify_choice
    if not isinstance(raw_result, ToolAmbiguous):
        return False
    _pending_clarify_choice = {
        "tool": raw_result.tool, "param": raw_result.param,
        "prompt": raw_result.prompt,
        "candidates": raw_result.candidates,
        "other_args": raw_result.other_args,
        "created_at": datetime.now(),
    }
    print(f"[Kogane] structural ambiguous: {raw_result.tool}."
          f"{raw_result.param} ({len(raw_result.candidates)} "
          f"candidates) — picker armed, model never asked",
          flush=True)
    return True

# Buckets a "what time?" clarify chip (or a typed word matching one) maps
# to — Morning/Afternoon/Tonight are literal, common-sense anchors; an
# explicit clock expression ("7pm") is handled by the existing P2 parser.
_TIME_BUCKET_HOURS = {"morning": 9, "afternoon": 14, "tonight": 19}
_CLARIFY_TIME_OPTIONS = ["Morning", "Afternoon", "Tonight"]

def _resolve_time_bucket_or_clock(text: str) -> dt_time | None:
    key = (text or "").strip().casefold()
    if key in _TIME_BUCKET_HOURS:
        return dt_time(hour=_TIME_BUCKET_HOURS[key])
    return _parse_clock_time(text)

_EMPTY_REPLY_FALLBACK = "I lost that reply. Send it again?"

def _finalize_turn_reply(reply: str, user_visible: str, actions_log: list,
                          files_out: list, turn_tool_calls: list | None = None,
                          path: str = "synthesis", raw_for_log: str | None = None,
                          assumptions: list | None = None,
                          undo_refs: list | None = None,
                          interrupted: bool = False,
                          verify_info: list | None = None) -> str:
    """Shared tail for a normal (model-authored) reply, a short-circuited
    (verbatim tool-result) reply, and the play_music fast-path — store to
    history with the actions annotation, trim the window, and append any
    [FILE:...]/[ASSUME:...]/[UNDO:...] markers — kept identical for every
    path so they're indistinguishable in history/DB.

    RENDER GUARD (EMPTY-BUBBLE): reply must never reach a widget or
    conversation_history empty/whitespace — a rendered bubble with no
    text is impossible to explain to the player and impossible to
    recover from once stored. If it is empty here (hidden reasoning
    ate the whole token budget, the fabrication guard's substitution
    came out empty, etc.), fall back to the last tool's own honest text
    if one ran this turn and IS non-empty, else an honest apology —
    always logged loudly so the upstream cause stays traceable."""
    if not reply or not reply.strip():
        fallback = None
        if turn_tool_calls:
            _, last_result = turn_tool_calls[-1]
            candidate = _strip_ok(last_result).strip()
            if candidate:
                fallback = candidate
        reply = fallback or _EMPTY_REPLY_FALLBACK
        print(f"[Kogane] EMPTY REPLY: path={path} raw={(raw_for_log or '')[:120]!r}",
              flush=True)
    conversation_history[-1] = {"role": "user", "content": user_visible}
    stored = reply
    if actions_log:
        stored += "\n[Actions performed this turn: " + "; ".join(actions_log) + "]"
    if interrupted:
        stored += " [interrupted]"
    conversation_history.append({"role": "assistant", "content": stored})
    if len(conversation_history) > _SUMMARY_WINDOW:
        del conversation_history[:len(conversation_history) - _SUMMARY_WINDOW]
    if files_out:
        reply += "".join(f" [FILE:{p}]" for p in files_out)
    if assumptions:
        reply += "".join(f" [ASSUME:{a}]" for a in assumptions)
    if undo_refs:
        reply += "".join(f" [UNDO:{t}:{r}]" for t, r in undo_refs)
    if verify_info:
        reply += "".join(_format_verify_tag(k, h, l, b, d, x)
                          for k, h, l, b, d, x in verify_info)
    if interrupted:
        reply += " [INTERRUPTED]"
    return reply

# ── STREAMING ─────────────────────────────────────────────────────────
class _StreamFn:
    __slots__ = ("name", "arguments")
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments

class _StreamToolCall:
    """Mimics the shape of a non-streaming msg.tool_calls[i] entry so the
    existing (unchanged) tool-execution loop below can consume either."""
    __slots__ = ("id", "type", "function")
    def __init__(self, call_id, name, arguments):
        self.id = call_id
        self.type = "function"
        self.function = _StreamFn(name, arguments)

class _StreamGate:
    """Two jobs on the same incremental text stream:
    (1) UI-flood guard — never signal per token (500+ tok/s); buffer and
        release at most every 60ms or every 40 chars.
    (2) Leak guard — if the buffered tail partially matches a leaked
        tool-call/fabrication marker ('<function=...', '[Action(s)
        performed...'), withhold it: dropped entirely once the pattern
        completes (real leak), released as normal text as soon as it
        CANNOT complete anymore (false alarm — e.g. '<functional' or
        '[Actionable' diverge at the first disqualifying character, so
        they're released almost immediately, not held for a full
        trigger-length window)."""
    _FN_PREFIX = "<function"
    _BRACKET_TEMPLATES = ("[action performed", "[actions performed")

    def __init__(self, chunk_cb):
        self._chunk_cb = chunk_cb
        self._pending = ""     # safe text buffered for the next flush
        self._candidate = ""   # text held back while "maybe" or "leak"
        self._mode = "safe"    # "safe" | "maybe" | "leak"
        self._closer = None
        self._last_emit = 0.0

    @classmethod
    def _classify(cls, low: str):
        """`low` (lowercased candidate) -> the closer string once it's a
        confirmed leak start, False once it can no longer become one,
        or None while still ambiguous (needs more characters)."""
        if low[0] == "<":
            fn = cls._FN_PREFIX
            if not fn.startswith(low) and not low.startswith(fn):
                return False
            if len(low) <= len(fn):
                return None
            return "</function>" if not low[len(fn)].isalnum() else False
        still = [t for t in cls._BRACKET_TEMPLATES
                 if t.startswith(low) or low.startswith(t)]
        if not still:
            return False
        if any(low.startswith(t) for t in cls._BRACKET_TEMPLATES):
            return "]"
        return None

    def feed(self, delta: str):
        if not delta:
            return
        text = delta
        while text:
            if self._mode == "safe":
                idx = next((i for i, ch in enumerate(text) if ch in "[<"), None)
                if idx is None:
                    self._pending += text
                    break
                self._pending += text[:idx]
                text = text[idx:]
                self._mode, self._candidate = "maybe", ""

            if self._mode == "maybe":
                self._candidate += text
                text = ""
                closer = self._classify(self._candidate.lower())
                if closer is False:
                    # false alarm — release just the boundary char (always
                    # progress by >=1 char to guarantee termination), then
                    # re-scan the rest fresh in case it starts a new one
                    self._pending += self._candidate[0]
                    text = self._candidate[1:]
                    self._candidate = ""
                    self._mode = "safe"
                    continue
                if closer is None:
                    break  # still ambiguous — wait for more characters
                self._mode, self._closer = "leak", closer
                text, self._candidate = self._candidate, ""

            if self._mode == "leak":
                self._candidate += text
                text = ""
                idx = self._candidate.find(self._closer)
                if idx == -1:
                    break  # keep swallowing — closer not seen yet
                text = self._candidate[idx + len(self._closer):]
                self._candidate = ""
                self._mode, self._closer = "safe", None
                continue

    def maybe_flush(self, force: bool = False):
        if not self._pending:
            return
        now = _time.time()
        if force or len(self._pending) >= 40 or (now - self._last_emit) * 1000 >= 60:
            self._chunk_cb(self._pending)
            self._pending = ""
            self._last_emit = now

    def finish(self):
        # EOF: an unresolved "maybe" was never confirmed — false alarm,
        # release it. An unresolved "leak" means the round ended mid-leak
        # — drop it, never release (hide a broken leak, don't show it).
        if self._mode == "maybe":
            self._pending += self._candidate
        self._candidate = ""
        self._mode = "safe"
        self._closer = None
        self.maybe_flush(force=True)


_INTERRUPTED_FINISH_REASON = "cancelled"

def _tool_call_kwargs(tools: list, temperature: float | None = None,
                       is_groq: bool = True) -> dict:
    """Extra create() kwargs for a tool-carrying request: a fixed, low
    temperature (steadier tool-argument formatting — fewer malformed-JSON
    tool_use_failed errors) and, ONLY when the request is actually going
    to Groq (`is_groq`), reasoning_format pinned to 'parsed' (never the
    default-able 'raw', which 400s on some gpt-oss requests). CONFIRMED
    live against OpenRouter: reasoning_format is Groq-specific — the
    openai package (OpenRouter's client) rejects it outright as an
    unknown keyword argument via its typed signature (a local TypeError,
    not even a 400), so sending it there would cost a wasted round-trip
    through _drop_rejected_param's guard on EVERY single tool-carrying
    request instead of simply never being sent. A plain no-tools request
    gets neither override at all — the provider's own defaults apply."""
    if not tools:
        return {}
    kwargs = {"temperature": _TOOL_TEMPERATURE if temperature is None else temperature}
    if is_groq:
        kwargs["reasoning_format"] = "parsed"
    return kwargs

def _log_cache_usage(usage) -> None:
    """PROMPT CACHE ALIGNMENT (SP3): reports what the API's own usage
    object says was actually cached — never guesses. Tries the OpenAI-
    compatible prompt_tokens_details.cached_tokens shape first, then a
    couple of plausible flatter Groq field names; silently no-ops if
    none are present (an older SDK, or a response with no usage at
    all) rather than fabricate a number."""
    if usage is None:
        return
    total = getattr(usage, "prompt_tokens", None)
    if total is None:
        return
    cached = 0
    details = getattr(usage, "prompt_tokens_details", None)
    if details is not None:
        cached = getattr(details, "cached_tokens", None) or 0
    else:
        cached = (getattr(usage, "cached_tokens", None)
                  or getattr(usage, "prompt_cache_hit_tokens", None) or 0)
    print(f"[Kogane] cache: {cached}/{total} input tokens", flush=True)

# ── ATTEMPT-LEVEL LATENCY BREAKDOWN ─────────────────────────────────────
# Every individual groq_client.chat.completions.create() attempt this
# turn (primary, 429 fallback, self-heal retry, truncation retry) — reset
# once per turn (ask_groq/_groq_vision) so "attempt 1, 2, 3..." reads as
# a single turn's timeline, not a running session total.
_attempt_counter = {"n": 0}

def _reset_attempt_counter() -> None:
    _attempt_counter["n"] = 0

def _classify_attempt_outcome(exc: Exception) -> str:
    if _is_rate_limit(exc):
        return "429"
    if _is_truncated_tool_call(exc):
        return "parse"
    if _extract_tool_use_failed_error(exc) is not None:
        return "tool400"
    return "error"

# Optional body params only Groq is guaranteed to accept as-is — a
# different OpenAI-compatible provider (OpenRouter, or whatever fronts a
# future guarded-import openai.OpenAI client) rejecting one of these with
# a 400 must never surface as a blank/opaque error (the old groq-SDK
# stream_options incident this guards against — see _stream_chat_round's
# comment). Dropped one at a time, loudly, and the call retried.
_GUARDED_BODY_PARAMS = ("reasoning_effort", "reasoning_format", "temperature")
# CONFIRMED against a live OpenRouter call: the openai SDK's create() has a
# strict typed signature and raises a local TypeError — not a 400 — for a
# Groq-only kwarg (reasoning_format), with EXACT wording:
#   "Completions.create() got an unexpected keyword argument
#    'reasoning_format'. Did you mean 'reasoning_effort'?"
# A naive substring/fuzzy match against that message is a trap: the SDK's
# own "did you mean 'reasoning_effort'" suggestion ALSO contains another
# guarded param's exact name, so it falsely flags the wrong one as
# rejected first (observed once, live, before this regex existed —
# dropped reasoning_effort on attempt 1 though only reasoning_format was
# ever invalid). Extracting the ONE quoted name from the specific
# trigger phrase is what avoids that.
_REJECTED_PARAM_RE = re.compile(r"unexpected keyword argument ['\"]([a-zA-Z_]+)['\"]")
# A genuine wire-level 400 (a param the SDK's signature accepts but the
# provider's API rejects at runtime) uses provider-specific wording — this
# covers the common "unrecognized/unknown/invalid ... argument/parameter
# 'x'" shapes without needing an exact match per provider.
_REJECTED_BODY_PARAM_RE = re.compile(
    r"(?:unrecognized|unknown|unsupported|invalid)\W*(?:request\s+)?"
    r"(?:argument|parameter)s?[^a-zA-Z_'\"]*['\"]?([a-zA-Z_]+)['\"]?",
    re.IGNORECASE)

def _drop_rejected_param(exc: Exception, kwargs: dict) -> str | None:
    """If `exc` names exactly one of _GUARDED_BODY_PARAMS as rejected
    (either a local TypeError from an SDK's typed signature, or a 400
    from the wire), removes it from `kwargs` (in place) and returns its
    name so the caller can retry; None (kwargs untouched) for anything
    else — a genuine error must still propagate, never get silently
    eaten here."""
    status = getattr(exc, "status_code", None)
    if status is not None and status != 400:
        return None
    msg = str(exc)
    m = _REJECTED_PARAM_RE.search(msg) or _REJECTED_BODY_PARAM_RE.search(msg)
    if m is None:
        return None
    name = m.group(1)
    if name in kwargs and name in _GUARDED_BODY_PARAMS:
        del kwargs[name]
        return name
    return None

def _timed_completions_create(model: str, sleep_before_ms: float = 0.0,
                               client=None, **kwargs):
    """Wraps ONE <client>.chat.completions.create() call with its own
    timer, printed unconditionally (success or failure) as:
    "[Kogane] attempt <n>: <model> <outcome> <ms>ms (sleep_before=<ms>ms)"
    — the per-attempt breakdown the aggregate t_complete doesn't show on
    its own. AUDIT finding: no deliberate sleep currently precedes ANY
    attempt anywhere in the chat/vision request path (the only
    time.sleep calls in this file are 3 Spotify device-polling waits and
    LaunchVerifier's own post-reply check, both unrelated) — sleep_before
    is always 0ms today; kept as a real parameter, not hardcoded, so a
    future deliberate backoff shows up here truthfully instead of lying
    by omission. `client` defaults to _effective_chat_client() — vision
    calls always pass groq_client explicitly instead (see _groq_vision)."""
    client = client if client is not None else _effective_chat_client()
    n = _attempt_counter["n"] + 1
    _attempt_counter["n"] = n
    t0 = _time.time()
    try:
        result = client.chat.completions.create(model=model, **kwargs)
        elapsed = (_time.time() - t0) * 1000
        print(f"[Kogane] attempt {n}: {model} ok {elapsed:.0f}ms "
              f"(sleep_before={sleep_before_ms:.0f}ms)", flush=True)
        return result
    except Exception as exc:
        dropped = _drop_rejected_param(exc, kwargs)
        if dropped is not None:
            print(f"[Kogane] {model} rejected {dropped!r} ({_fmt_err(exc)}) — "
                  f"retrying without it", flush=True)
            return _timed_completions_create(
                model, sleep_before_ms, client=client, **kwargs)
        elapsed = (_time.time() - t0) * 1000
        outcome = _classify_attempt_outcome(exc)
        print(f"[Kogane] attempt {n}: {model} {outcome} {elapsed:.0f}ms "
              f"(sleep_before={sleep_before_ms:.0f}ms)", flush=True)
        raise

def _stream_chat_round(msgs: list, gate: "_StreamGate | None", tools: list,
                        max_tokens: int | None = None,
                        cancel_flag: "threading.Event | None" = None,
                        model: str | None = None, client=None,
                        provider: str | None = None,
                        reasoning_effort: str | None = None,
                        escalated: bool = False):
    """Streams one chat-completion round (Groq or, via `client`, whatever
    provider CHAT_PROVIDER currently selects — see _effective_chat_client).
    Returns (content,
    tool_calls, finish_reason); tool_calls is a list of _StreamToolCall
    (or None) reconstructed from fragmented tool_calls deltas — accumulate
    by delta.index: id/name arrive once, function.arguments concatenates.
    The model's own reasoning text (a separate delta.reasoning channel on
    gpt-oss/Harmony) is accumulated too and stashed in the module-level
    _LAST_ROUND_REASONING for the caller to fold back into the
    reconstructed assistant message — Harmony expects prior reasoning
    preserved across tool-calling rounds, and dropping it was a plausible
    hidden cause of tool_use_failed errors on multi-step turns.

    F0 (Stop button): cancel_flag is checked once per chunk — a REAL
    interrupt, not cosmetic. On trip, the loop breaks immediately (never
    waits for the stream to finish naturally), the underlying HTTP
    stream is closed so no further chunks are even requested, and
    finish_reason comes back as _INTERRUPTED_FINISH_REASON so the caller
    (ask_groq's round loop) knows to stop entirely rather than continue
    into a tool-calling round on a request nobody wants finished."""
    global _LAST_ROUND_REASONING
    if max_tokens is None:
        max_tokens = _select_max_tokens(tools, escalated=escalated)
    _log_request_telemetry(msgs, tools, max_tokens, provider or CHAT_PROVIDER)
    # Resolved ONCE here (not left to _timed_completions_create's own
    # fallback) so the reasoning_format decision below and the actual
    # request always agree on which client is really being hit — the
    # DECLARED provider label can lie (e.g. CHAT_PROVIDER="openrouter" but
    # chat_client was never configured, so every request is quietly still
    # going to groq_client — see _effective_chat_client/_chat_fallback_chain).
    effective_client = client if client is not None else _effective_chat_client()
    # NOTE: stream_options={"include_usage": True} is the standard OpenAI-
    # compatible way to get a usage-bearing final chunk on a streamed
    # response, but the installed groq SDK (1.5.0) doesn't accept it —
    # Completions.create() raises "unexpected keyword argument" and EVERY
    # streaming call was silently falling back to non-streaming until this
    # was caught (bakeoff smoke test). Left out until the SDK supports it;
    # cache usage still logs on the non-streaming path (_nonstream_chat_
    # round), where usage is always present regardless of this option.
    resp = _timed_completions_create(
        model or CHAT_MODEL, messages=msgs, max_tokens=max_tokens,
        tools=tools, tool_choice="auto",
        reasoning_effort=reasoning_effort or REASONING_EFFORT,
        timeout=GROQ_TIMEOUT_S, stream=True, client=effective_client,
        **_tool_call_kwargs(tools, is_groq=(effective_client is groq_client)))
    full_text = []
    reasoning_parts = []
    tc_frags = {}   # index -> {"id":..., "name":..., "arguments": ""}
    finish_reason = None
    interrupted = False
    usage = None
    try:
        for event in resp:
            if cancel_flag is not None and cancel_flag.is_set():
                interrupted = True
                break
            # Harmless without stream_options (event.usage is always None
            # then) — kept so this starts working for free if/when the SDK
            # adds support, without needing to touch this loop again.
            event_usage = getattr(event, "usage", None)
            if event_usage is not None:
                usage = event_usage
            choices = getattr(event, "choices", None)
            if not choices:
                continue
            choice = choices[0]
            delta = getattr(choice, "delta", None)
            if delta is not None:
                piece = getattr(delta, "content", None)
                if piece:
                    full_text.append(piece)
                    if gate is not None:
                        gate.feed(piece)
                        gate.maybe_flush()
                r_piece = getattr(delta, "reasoning", None)
                if r_piece:
                    reasoning_parts.append(r_piece)
                for tc_delta in (getattr(delta, "tool_calls", None) or []):
                    frag = tc_frags.setdefault(
                        tc_delta.index, {"id": None, "name": None, "arguments": ""})
                    if getattr(tc_delta, "id", None):
                        frag["id"] = tc_delta.id
                    fn = getattr(tc_delta, "function", None)
                    if fn is not None:
                        if getattr(fn, "name", None):
                            frag["name"] = fn.name
                        if getattr(fn, "arguments", None):
                            frag["arguments"] += fn.arguments
            fr = getattr(choice, "finish_reason", None)
            if fr:
                finish_reason = fr
    finally:
        # Even on a mid-stream exception, release whatever was already
        # safely buffered (never mid-leak) so a live bubble the player
        # already saw isn't silently truncated before the fallback
        # replaces it with the complete answer.
        if gate is not None:
            gate.finish()
        if interrupted:
            try:
                resp.close()
            except Exception:
                pass
    _LAST_ROUND_REASONING = "".join(reasoning_parts)
    _log_cache_usage(usage)
    if interrupted:
        print(f"[Kogane] interrupted at {len(''.join(full_text))} chars", flush=True)
        return "".join(full_text), None, _INTERRUPTED_FINISH_REASON
    tool_calls = None
    if tc_frags:
        tool_calls = [
            _StreamToolCall(frag["id"] or f"call_{idx}", frag["name"] or "",
                             frag["arguments"])
            for idx, frag in sorted(tc_frags.items())
        ]
    return "".join(full_text), tool_calls, finish_reason


def _nonstream_chat_round(msgs: list, tools: list, max_tokens: int | None = None,
                           model: str | None = None, temperature: float | None = None,
                           client=None, provider: str | None = None,
                           reasoning_effort: str | None = None,
                           escalated: bool = False):
    """FALLBACK: the exact pre-streaming call/shape, used once when a
    round's stream dies mid-flight (network drop, etc.) so the turn still
    completes instead of leaving a frozen half-streamed bubble. `temperature`
    lets the self-heal retry drop further than the standard tool-call
    temperature (see _TOOL_TEMPERATURE_SELF_HEAL) — it's already
    recovering from one malformed-tool-call failure."""
    global _LAST_ROUND_REASONING
    if max_tokens is None:
        max_tokens = _select_max_tokens(tools, escalated=escalated)
    _log_request_telemetry(msgs, tools, max_tokens, provider or CHAT_PROVIDER)
    effective_client = client if client is not None else _effective_chat_client()
    r = _timed_completions_create(
        model or CHAT_MODEL, messages=msgs, max_tokens=max_tokens,
        tools=tools, tool_choice="auto",
        reasoning_effort=reasoning_effort or REASONING_EFFORT,
        timeout=GROQ_TIMEOUT_S, client=effective_client,
        **_tool_call_kwargs(tools, temperature=temperature,
                             is_groq=(effective_client is groq_client)))
    msg = r.choices[0].message
    _LAST_ROUND_REASONING = getattr(msg, "reasoning", None) or ""
    _log_cache_usage(getattr(r, "usage", None))
    return msg.content or "", (msg.tool_calls or None), None


def _chat_fallback_chain(primary_model: str | None = None) -> list:
    """Ordered [(provider_label, client, model), ...] attempts tried after
    the primary's own request already 429'd. `primary_model` is whatever
    model actually served the request that just failed (defaults to
    CHAT_MODEL, the ordinary non-escalated case) — any stage that would
    just retry that EXACT same model on the SAME client is dropped
    (never hammer a rate-limited API with an identical request that's
    guaranteed to 429 again; this is exactly what an I3 escalated turn's
    own primary attempt already used CHAT_MODEL_ESCALATED for).

    When the primary really is a distinct OpenRouter client
    (CHAT_PROVIDER="openrouter" AND _effective_chat_client() isn't
    groq_client itself), this is the 3-stage chain from the model
    switch: openrouter CHAT_MODEL_ESCALATED (same provider, bigger
    model, before giving up on OpenRouter entirely) -> groq CHAT_MODEL
    -> groq CHAT_MODEL_FALLBACK ("groq direct" — the original 2-stage
    safety net onto Groq's separate token budgets, unchanged). Otherwise
    (CHAT_PROVIDER="groq", or chat_client was never configured — e.g.
    every existing unit test, which only ever monkeypatches groq_client)
    the primary attempt WAS groq_client with CHAT_MODEL already, so
    retrying that exact model again would just 429 a second time — skip
    straight to the original single fallback, CHAT_MODEL_FALLBACK."""
    primary_model = primary_model or CHAT_MODEL
    if CHAT_PROVIDER == "openrouter" and _effective_chat_client() is not groq_client:
        chain = [("openrouter", _effective_chat_client(), CHAT_MODEL_ESCALATED),
                 ("groq", groq_client, CHAT_MODEL),
                 ("groq", groq_client, CHAT_MODEL_FALLBACK)]
        return [stage for stage in chain
                if not (stage[0] == "openrouter" and stage[2] == primary_model)]
    return [("groq", groq_client, CHAT_MODEL_FALLBACK)]


def _retry_on_fallback_chat_model(msgs: list, gate: "_StreamGate | None", tools: list,
                                   cancel_flag, status_cb, stream: bool,
                                   max_tokens: int | None = None,
                                   primary_model: str | None = None):
    """Never hammer a rate-limited API: walks _chat_fallback_chain() in
    order, trying each (client, model) exactly once with the identical
    request, stopping at the first that doesn't 429. Raises
    _RateLimitError (fallback_failed=True) carrying the LAST attempt's own
    parsed wait/limit-type if every stage in the chain 429s; anything
    else (a non-rate-limit failure at any stage) propagates immediately.
    Each stage's own reasoning_effort follows the model actually being
    tried — CHAT_MODEL_ESCALATED always gets REASONING_EFFORT_ESCALATED,
    same rule ask_groq applies to the primary attempt."""
    last_exc = None
    for label, client, model in _chat_fallback_chain(primary_model):
        print(f"[Kogane] 429 fallback active: -> {label} {model}", flush=True)
        status_cb(_mark_process("thinking with my backup brain"))
        _LAST_TURN_FACTS["model_used"] = model
        _LAST_TURN_FACTS["provider_used"] = label
        stage_escalated = model == CHAT_MODEL_ESCALATED
        stage_reasoning_effort = REASONING_EFFORT_ESCALATED if stage_escalated else None
        try:
            if stream:
                return _stream_chat_round(msgs, gate, tools, cancel_flag=cancel_flag,
                                           model=model, client=client, provider=label,
                                           reasoning_effort=stage_reasoning_effort,
                                           escalated=stage_escalated)
            return _nonstream_chat_round(msgs, tools, max_tokens=max_tokens,
                                          model=model, client=client, provider=label,
                                          reasoning_effort=stage_reasoning_effort,
                                          escalated=stage_escalated)
        except Exception as fallback_exc:
            if _is_rate_limit(fallback_exc):
                last_exc = fallback_exc
                continue
            raise
    wait_s, limit_type = _parse_rate_limit(last_exc) if last_exc is not None else (None, None)
    raise _RateLimitError(wait_s, limit_type, fallback_failed=True) from last_exc


# I3 ESCALATION: deterministic, data-level classifier (rule 8 — never a
# prompt-only "ask the model if this is deep" fix) deciding whether a
# turn gets CHAT_MODEL_ESCALATED + REASONING_EFFORT_ESCALATED instead of
# the fast/cheap default. Two signals, both required: enough words that
# it can't be a bare greeting/command ("hey", "play some asake" never
# qualify regardless of content), AND a trigger phrase that actually
# asks for comparison/explanation/analysis depth (a long message that's
# just a laundry list of short requests still won't match).
_ESCALATION_MIN_WORDS = 8
_ESCALATION_TRIGGER_RE = re.compile(
    r"\b(compare|comparison|difference between|differences?\s+between|"
    r"vs\.?|versus|trade-?offs?|pros\s+and\s+cons|"
    r"why\s+(?:does|do|is|are|would)|how\s+(?:does|do|is|are)|"
    r"explain|walk\s+me\s+through|in\s+depth|step\s+by\s+step|"
    r"analy[sz]e|analysis|deep\s+dive)\b", re.IGNORECASE)

def _is_escalated_turn(text: str) -> bool:
    if len(text.split()) < _ESCALATION_MIN_WORDS:
        return False
    return bool(_ESCALATION_TRIGGER_RE.search(text))


def ask_groq(user_visible: str, model_content: str, status_cb, reminder_cb,
             chunk_cb=None, cancel_flag=None) -> str:
    """Tool-calling loop. `user_visible` is what history remembers; \
`model_content` may additionally carry attached-file text. Streams each
round; `chunk_cb` (if given) receives live, leak-guarded text pieces via
_StreamGate while the round is still in flight. `cancel_flag` (F0's Stop
button), if given, is checked mid-stream AND between rounds — a genuine
interrupt, not merely hiding the UI."""
    # I3 ESCALATION: decided ONCE per turn from the player's own message
    # (never re-evaluated per round) — every round of a multi-step
    # escalated turn stays on the bigger model/higher reasoning effort,
    # not just the first one.
    escalated = _is_escalated_turn(user_visible)
    turn_model = CHAT_MODEL_ESCALATED if escalated else None
    turn_reasoning_effort = REASONING_EFFORT_ESCALATED if escalated else None
    if escalated:
        print(f"[Kogane] I3 escalation triggered: model={CHAT_MODEL_ESCALATED} "
              f"reasoning_effort={REASONING_EFFORT_ESCALATED!r}", flush=True)
    # PROVIDER-AGNOSTIC ERROR COPY: the provider this turn's PRIMARY
    # attempt actually uses — _effective_chat_client() can silently still
    # be groq_client even with CHAT_PROVIDER="openrouter" (chat_client
    # never configured — see _chat_fallback_chain's own note), so this is
    # never just CHAT_PROVIDER verbatim. Overwritten per-stage inside
    # _retry_on_fallback_chat_model if a 429 walks the fallback chain.
    initial_provider = ("openrouter"
                         if CHAT_PROVIDER == "openrouter" and _effective_chat_client() is not groq_client
                         else "groq")
    _reset_turn_facts("chat", model_used=turn_model or CHAT_MODEL,
                       provider_used=initial_provider)
    _reset_attempt_counter()
    conversation_history.append({"role": "user", "content": model_content})
    # G1 HARD GROUNDING: a FACTUAL-ENTITY turn never reaches the model's
    # own memory at all — retrieve -> ground-truth -> constrained
    # synthesis -> claim-strip runs as a fully self-contained pipeline
    # and returns directly, before any of the normal msgs/tools/round-
    # loop machinery below even builds. See _run_hard_grounding.
    _hard_grounding_reply = _run_hard_grounding(user_visible)
    if _hard_grounding_reply is not None:
        return _finalize_turn_reply(_hard_grounding_reply, user_visible, [], [],
                                     turn_tool_calls=[], path="hard_grounding")
    recent = list(conversation_history[-_SUMMARY_WINDOW:])
    msgs = [{"role": "system", "content": _static_system_prompt()}]
    if _active_conv_summary:
        msgs.append({"role": "system",
                     "content": f"CONVERSATION SO FAR: {_active_conv_summary}"})
    msgs += _facts_and_context_messages()
    msgs += recent
    # SEARCH BEFORE DENYING: run BEFORE the model sees this turn at all —
    # see _prefetch_research's own comment for why this can't be left to
    # the model choosing to call web_answers on its own.
    _prefetch = _prefetch_research(user_visible)
    _prefetch_found_nothing = False
    if _prefetch is not None:
        _prefetch_context, _prefetch_queries, _prefetch_found_nothing = _prefetch
        msgs.append({"role": "system", "content": _prefetch_context})
    _debug_print_messages("chat", msgs)
    global _last_turn_gated_names
    tools = _select_tool_specs(user_visible, carry_forward=_last_turn_gated_names)
    if _last_turn_gated_names:
        print(f"[Kogane] gate carry-over: +{','.join(sorted(_last_turn_gated_names))} "
              f"(from previous turn)", flush=True)
    _last_turn_gated_names = _match_gated_tool_names(user_visible)

    _tlog_reset()
    _tlog(f"turn start (model={turn_model or CHAT_MODEL!r}, "
          f"reasoning_effort={turn_reasoning_effort or REASONING_EFFORT!r}, streaming=True)")

    # COMPOUND DETECTION: decided once, up front, from the player's own
    # message — see _compound_intent_count. Gates the ACTION short-circuit
    # below so a two-intent turn always gets its second round instead of
    # ending after the first tool call.
    _turn_compound_n = _compound_intent_count(user_visible)
    _turn_is_compound = _turn_compound_n >= 2
    if _turn_is_compound:
        print(f"[Kogane] compound request: {_turn_compound_n} intents detected", flush=True)

    actions_log = []
    executed = {}   # (tool, args-json) -> result; dedupe within this turn
    search_web_used = False   # per-turn cap: search_web is a last resort
    played_this_turn = None   # per-turn hard cap: play_music PLAY action once fired
    queue_posts_this_turn = 0  # separate cap (QUEUE SUPPORT): up to 5 queue POSTs/turn
    files_out = []  # abspaths of any files tools produced this turn
    assumptions_out = []  # [ASSUME:...] text any tool disclosed this turn
    undo_out = []  # [(tool_name, ref), ...] real inverses this turn's tools registered
    verify_out = []  # [(kind, exe_hint, label, before_snapshot), ...] pending launch verifications
    display_out = []  # [DISPLAY:...] compact player-facing text (currently: research())
    turn_tool_calls = []  # [(name, result), ...] genuinely executed this
                           # turn (across all rounds) — short-circuit only
                           # fires when this ends up with exactly one entry
    call_args_list = []  # index-aligned with turn_tool_calls — see
                          # _record_turn_tool_call/_clause_satisfied_by_result
    _action_dedup_index = {}  # (name, identity_key) -> index in turn_tool_calls/
                               # call_args_list — see _record_turn_tool_call
    _compound_reentry_used = False  # caps the clause-diff re-entry below at
                                     # ONE forced extra round per turn
    gate = _StreamGate(chunk_cb) if chunk_cb is not None else None
    try:
        for _round in range(MAX_TOOL_ROUNDS):
            if cancel_flag is not None and cancel_flag.is_set():
                # Tripped between rounds (e.g. right after a tool call
                # finished) — that tool already ran to completion (rule:
                # finish or cleanly abandon, never half-claim), but no
                # FURTHER round starts. Whatever text exists so far (none,
                # if this is a fresh round) is the honest partial.
                print("[Kogane] interrupted at 0 chars (between rounds)", flush=True)
                return _finalize_turn_reply(
                    "(stopped)", user_visible, actions_log, files_out,
                    turn_tool_calls=turn_tool_calls, path="interrupted",
                    assumptions=assumptions_out, undo_refs=undo_out, interrupted=True,
                    verify_info=verify_out)
            _tlog(f"model round {_round} start")
            try:
                full_text, tool_calls, _fr = _stream_chat_round(
                    msgs, gate, tools, cancel_flag=cancel_flag,
                    model=turn_model, reasoning_effort=turn_reasoning_effort,
                    escalated=escalated)
            except Exception as stream_exc:
                _note_retry()
                if _is_rate_limit(stream_exc):
                    # Never hammer a rate-limited API with the self-heal /
                    # truncation / non-streaming recovery paths below —
                    # those all re-send to the SAME model and would just
                    # 429 again. One fallback-model attempt only.
                    full_text, tool_calls, _fr = _retry_on_fallback_chat_model(
                        msgs, gate, tools, cancel_flag, status_cb, stream=True,
                        primary_model=turn_model or CHAT_MODEL)
                else:
                    healed = _self_heal_tools(stream_exc, tools)
                    if healed is not None:
                        # Definitive gate miss (the API named the tool) —
                        # retry ONCE with the widened set instead of blindly
                        # re-sending the identical request that's guaranteed
                        # to fail again (the evidence this fixes: a stream
                        # failure fell back to non-streaming with the SAME
                        # tools and failed a second time, wasting 12.3s).
                        tools = healed
                        full_text, tool_calls, _fr = _nonstream_chat_round(
                            msgs, tools, temperature=_TOOL_TEMPERATURE_SELF_HEAL,
                            model=turn_model, reasoning_effort=turn_reasoning_effort,
                            escalated=escalated)
                    elif _is_truncated_tool_call(stream_exc):
                        # max_tokens cut the model off mid-argument (e.g. a
                        # long document body) — an identical retry re-truncates
                        # the same way, so widen the cap instead of the tools.
                        print("[Kogane] truncated tool call, retrying with 3000",
                              flush=True)
                        full_text, tool_calls, _fr = _nonstream_chat_round(
                            msgs, tools, max_tokens=3000,
                            model=turn_model, reasoning_effort=turn_reasoning_effort)
                    else:
                        print(f"[Kogane] stream round failed, falling back to a "
                              f"single non-streaming call: {_fmt_err(stream_exc)}",
                              flush=True)
                        try:
                            full_text, tool_calls, _fr = _nonstream_chat_round(
                                msgs, tools, model=turn_model,
                                reasoning_effort=turn_reasoning_effort,
                                escalated=escalated)
                        except Exception as nonstream_exc:
                            _note_retry()
                            if _is_rate_limit(nonstream_exc):
                                full_text, tool_calls, _fr = _retry_on_fallback_chat_model(
                                    msgs, gate, tools, cancel_flag, status_cb, stream=False,
                                    primary_model=turn_model or CHAT_MODEL)
                            else:
                                healed = _self_heal_tools(nonstream_exc, tools)
                                if healed is not None:
                                    tools = healed
                                    full_text, tool_calls, _fr = _nonstream_chat_round(
                                        msgs, tools, temperature=_TOOL_TEMPERATURE_SELF_HEAL,
                                        model=turn_model, reasoning_effort=turn_reasoning_effort,
                                        escalated=escalated)
                                elif _is_truncated_tool_call(nonstream_exc):
                                    print("[Kogane] truncated tool call, retrying with 3000",
                                          flush=True)
                                    full_text, tool_calls, _fr = _nonstream_chat_round(
                                        msgs, tools, max_tokens=3000,
                                        model=turn_model, reasoning_effort=turn_reasoning_effort)
                                else:
                                    raise
            _tlog(f"model round {_round} end (tool_calls={bool(tool_calls)})")

            if _fr == _INTERRUPTED_FINISH_REASON:
                reply = strip_leaked_reasoning(full_text.strip())
                reply = strip_leaked_tool_calls(reply)
                reply = clean_latex(reply)
                reply = strip_actions_annotation(reply)
                if not reply.strip():
                    reply = "(stopped)"
                print(f"[Kogane][RAW] interrupted reply: {reply!r}", flush=True)
                _tlog("reply render (interrupted) done")
                return _finalize_turn_reply(reply, user_visible, actions_log, files_out,
                                             turn_tool_calls=turn_tool_calls,
                                             path="interrupted", raw_for_log=full_text,
                                             assumptions=assumptions_out, undo_refs=undo_out,
                                             interrupted=True, verify_info=verify_out)

            if not tool_calls:
                print(f"[Kogane][RAW] pre-sanitizer model text: {full_text!r}", flush=True)
                reply = strip_leaked_reasoning(full_text.strip())
                reply = strip_leaked_tool_calls(reply)
                reply = clean_latex(reply)
                reply = strip_actions_annotation(reply)
                reply = strip_tool_name_prefix(reply)
                reply = _strip_reply_filler(reply, user_visible)
                fabrication_fix = _detect_calendar_fabrication(reply, turn_tool_calls)
                if fabrication_fix is not None:
                    print(f"[Kogane] fabrication guard: replaced event-confirmation "
                          f"claim {reply!r} with honest tool result", flush=True)
                    reply = fabrication_fix
                music_fabrication_fix = _detect_music_fabrication(reply, turn_tool_calls)
                if music_fabrication_fix is not None:
                    print(f"[Kogane] fabrication guard: replaced music-queue/play "
                          f"claim {reply!r} with honest tool result", flush=True)
                    reply = music_fabrication_fix
                url_fabrication_fix = _detect_open_url_fabrication(reply, turn_tool_calls)
                if url_fabrication_fix is not None:
                    print(f"[Kogane] fabrication guard: replaced open_url "
                          f"claim {reply!r} with honest tool result", flush=True)
                    reply = url_fabrication_fix
                action_fabrication_fix = _detect_action_fabrication(reply, turn_tool_calls)
                if action_fabrication_fix is not None:
                    print(f"[Kogane] fabrication guard: replaced action "
                          f"claim {reply!r} with honest tool result", flush=True)
                    reply = action_fabrication_fix
                entity_fix = _detect_invented_entity_after_empty_prefetch(
                    reply, _prefetch_found_nothing)
                if entity_fix is not None:
                    print(f"[Kogane] fabrication guard: replaced invented-entity "
                          f"reply {reply!r} with honest not-confirmed line "
                          f"(prefetch found nothing)", flush=True)
                    reply = entity_fix
                # COMPOUND CLAUSE RE-ENTRY (structural — see
                # _unaddressed_compound_clauses's own note): the model
                # stopped calling tools on its own. Diff the PARSED
                # clauses against what actually ran — a clause whose
                # expected tool never appears in turn_tool_calls gets
                # ONE forced extra round, re-sending its OWN verbatim
                # text from the player's message (never a generic "yes
                # go ahead" nudge). Hard-capped at one re-entry per turn.
                # GATES ON UNCONSUMED SEGMENTS, not on _turn_is_compound
                # (STRUCTURAL COMPOUND DETECTION ticket): the compound
                # flag used to be a prerequisite here, but it's derived
                # from the SAME segmentation _unaddressed_compound_clauses
                # already runs internally (and that function already
                # returns [] outright for a single-clause message — see
                # its own docstring), so gating on it a second time here
                # was redundant and, before the segmentation fix, was the
                # thing silently disabling this whole mechanism whenever
                # verb-counting undercounted a genuine two-intent message.
                if not _compound_reentry_used:
                    unaddressed = _unaddressed_compound_clauses(
                        user_visible, turn_tool_calls, call_args_list)
                    if unaddressed:
                        _compound_reentry_used = True
                        print(f"[Kogane] compound clause re-entry: "
                              f"unaddressed={unaddressed!r} "
                              f"executed={[n for n, _ in turn_tool_calls]!r}", flush=True)
                        msgs.append({"role": "assistant", "content": full_text or ""})
                        msgs.append({"role": "user", "content": "Also: " + "; ".join(unaddressed)})
                        continue
                # If a clause STILL can't be executed after the one
                # re-entry above, it is never silently dropped — a
                # synthetic honest-failure entry goes through the SAME
                # progress-honesty path as any other failed step, never
                # claimed as done.
                still_unaddressed = (
                    _unaddressed_compound_clauses(user_visible, turn_tool_calls, call_args_list)
                    if _compound_reentry_used else [])
                if still_unaddressed:
                    print(f"[Kogane] compound: {len(still_unaddressed)} clause(s) "
                          f"still unaddressed after the one re-entry — reporting "
                          f"honestly, never silently dropped: {still_unaddressed!r}",
                          flush=True)
                    for clause in still_unaddressed:
                        turn_tool_calls.append(
                            ("(unattempted)",
                             f"Never attempted — no tool call happened for '{clause}'."))
                # PER-STEP VERIFICATION (compound-path audit, item 3): a
                # compound turn's free-form model synthesis can paper over
                # one failed step with a blanket confirmation ("Reminder
                # set and music is playing!") even though only ONE action
                # actually confirmed success. Never trust the model's own
                # wording here — _progress_honesty_summary already states
                # each action's real outcome individually (confirmed vs
                # "I couldn't finish this part: ..."), so any compound turn
                # carrying an unconfirmed ACTION_TOOLS result is forced
                # through it instead, deterministically.
                if _turn_is_compound and turn_tool_calls:
                    unverified_step = any(
                        n in ACTION_TOOLS and not _is_confirmed_action_success(r)
                        for n, r in turn_tool_calls)
                    if unverified_step or still_unaddressed:
                        honest_summary = _progress_honesty_summary(turn_tool_calls)
                        if honest_summary != reply:
                            print(f"[Kogane] compound guard: replaced synthesis "
                                  f"reply {reply!r} with per-step honesty summary "
                                  f"{honest_summary!r}", flush=True)
                        reply = honest_summary
                print(f"[Kogane][RAW] post-sanitizer reply: {reply!r}", flush=True)
                _log_gate_miss_if_needed(user_visible, reply)
                _tlog("reply render (pipeline) done")
                return _finalize_turn_reply(reply, user_visible, actions_log, files_out,
                                             turn_tool_calls=turn_tool_calls,
                                             path="synthesis", raw_for_log=full_text,
                                             assumptions=assumptions_out, undo_refs=undo_out,
                                             verify_info=verify_out)

            assistant_msg = {
                "role": "assistant",
                "content": full_text or "",
                "tool_calls": [{
                    "id": tc.id, "type": "function",
                    "function": {"name": tc.function.name,
                                 "arguments": tc.function.arguments},
                } for tc in tool_calls],
            }
            if _LAST_ROUND_REASONING:
                # Harmony/gpt-oss expects prior reasoning preserved across
                # tool-calling rounds — fold the model's own reasoning
                # text (captured by _stream_chat_round/_nonstream_chat_round
                # above) back into the message this same round's tool
                # calls came from, not just its content/tool_calls.
                assistant_msg["reasoning"] = _LAST_ROUND_REASONING
                print(f"[Kogane] tool-loop: reasoning retained "
                      f"({len(_LAST_ROUND_REASONING)} chars)", flush=True)
            msgs.append(assistant_msg)
            for tc in tool_calls:
                if tc.function.name == "view_screen":
                    # UI interaction required — hand control back to the
                    # GUI thread; the snip flow continues the conversation.
                    conversation_history[-1] = {"role": "user", "content": user_visible}
                    return _SNIP_SENTINEL
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                # TOOL COUNT REDUCTION ticket, FIX A: computed ONCE per call,
                # BEFORE dispatch, with the exact same pure resolver
                # _run_tool's "play" branch uses internally — so the
                # pre-dispatch gates below (queue cap, the Spotify-only
                # played_this_turn hard cap) and the post-dispatch
                # bookkeeping (turn_tool_calls / _action_identity_key) can
                # never disagree about which platform this call is. PRE-
                # CHECK finding: play_video was ALWAYS uncapped, on purpose
                # — merging the two tool names into one schema must not let
                # a YouTube call start inheriting Spotify's once-per-turn
                # cap, so every check below keys on resolved_name, never
                # the literal (now-shared) tc.function.name.
                resolved_name = tc.function.name
                if tc.function.name == "play":
                    resolved_name = ("play_video" if _resolve_play_platform(
                                          str(args.get("platform", "")), user_visible,
                                          str(args.get("query", ""))) == "youtube"
                                      else "play_music")
                key = (tc.function.name,
                       json.dumps(args, sort_keys=True))
                if tc.function.name == "search_web" and search_web_used:
                    # search_web is a last resort — cap it at once per turn
                    # so the model can't escape to a generic search instead
                    # of using web_answers (finds URLs) + open_url (opens
                    # them), even with a different query each call.
                    print(f"[Kogane] search_web capped — already used this turn", flush=True)
                    result = ("search_web already used this turn. Use web_answers "
                              "to find the URL, then open_url.")
                elif (resolved_name == "play_music"
                      and str(args.get("action", "play") or "play") == "queue"):
                    # QUEUE SUPPORT: a separate per-turn budget from the
                    # play-once cap below — up to _QUEUE_POST_CAP queue
                    # POSTs total this turn, whether from one call
                    # (count=N) or several separate calls, and never
                    # blocked by (or blocking) the play-once cap.
                    if queue_posts_this_turn >= _QUEUE_POST_CAP:
                        print(f"[Kogane] play_music queue capped — "
                              f"{queue_posts_this_turn} already queued this turn",
                              flush=True)
                        result = (f"Already queued {queue_posts_this_turn} tracks "
                                  f"this turn — that's the limit for now.")
                    else:
                        remaining = _QUEUE_POST_CAP - queue_posts_this_turn
                        try:
                            requested_count = int(args.get("count", 1) or 1)
                        except (TypeError, ValueError):
                            requested_count = 1
                        call_args = dict(args)
                        call_args["count"] = min(max(1, requested_count), remaining)
                        music_gated = any(t["function"]["name"] == "play" for t in tools)
                        _LAST_TURN_FACTS["turn_type"] = "tool"
                        raw_result = _run_tool(tc.function.name, call_args, status_cb,
                                                reminder_cb, user_visible, files_out=files_out,
                                                music_gated=music_gated,
                                                assumption_out=assumptions_out,
                                                undo_out=undo_out, verify_out=verify_out,
                                                display_out=display_out,
                                                is_compound=_turn_is_compound)
                        # FIX A: play_music doesn't return ToolAmbiguous today
                        # (pending_queue item 1 — not wired yet), but _run_tool
                        # can now return it structurally for ANY tool, and this
                        # call site feeds raw_result straight to _strip_ok below
                        # with no guard of its own — fail-safe per rule 12. A
                        # confirmed arm means the model must never see this
                        # result — end the turn now, same shape as
                        # _SNIP_SENTINEL (see _arm_ambiguous_choice's note).
                        if _arm_ambiguous_choice(raw_result, tc.function.name):
                            conversation_history[-1] = {"role": "user", "content": user_visible}
                            return _AMBIGUOUS_SENTINEL
                        result = _strip_ok(raw_result)
                        executed[key] = raw_result
                        actions_log.append(f"{tc.function.name}: {result[:100]}")
                        # A plain append, not _record_turn_tool_call — queue
                        # calls are intentionally allowed multiple times per
                        # turn (up to _QUEUE_POST_CAP), each a genuinely
                        # separate addition even when the query repeats, so
                        # identity-collapsing them would hide a real queued
                        # track. call_args_list still gets an entry, kept
                        # index-aligned with turn_tool_calls, so a LATER
                        # dedup-recorded call's index math stays correct.
                        turn_tool_calls.append((resolved_name, raw_result))
                        call_args_list.append(call_args)
                        queue_posts_this_turn += _extract_queued_count(raw_result)
                elif resolved_name == "play_music" and played_this_turn is not None:
                    # HARD CAP (B3): a second play_music call this turn — even
                    # with different arguments, which the generic key-based
                    # dedupe below wouldn't catch — must never fire another
                    # playback start. Requires the player's explicit say-so.
                    print(f"[Kogane] play_music capped — already started "
                          f"'{played_this_turn}' this turn", flush=True)
                    result = (f"A track was already started this turn "
                              f"('{played_this_turn}'). Ask the player before "
                              f"changing it.")
                elif key in executed:
                    # Same tool, same arguments, same turn: never re-run
                    # the side effect. Feed the cached result back with an
                    # explicit instruction to answer in text.
                    print(f"[Kogane] duplicate tool call suppressed: {key[0]}", flush=True)
                    result = (f"ALREADY DONE this turn — result was: "
                              f"{_strip_ok(executed[key])} Do not call this tool "
                              f"again. Respond to the player in text now.")
                else:
                    # Raw (possibly _OK_PREFIX-marked) result — kept as-is in
                    # turn_tool_calls for the short-circuit's success check
                    # below; every OTHER surface (status line, actions log,
                    # the model's own tool-role message) only ever sees the
                    # stripped, human-readable text via _strip_ok.
                    music_gated = any(t["function"]["name"] == "play" for t in tools)
                    _LAST_TURN_FACTS["turn_type"] = "tool"
                    raw_result = _run_tool(tc.function.name, args, status_cb, reminder_cb,
                                            user_visible, files_out=files_out,
                                            music_gated=music_gated,
                                            assumption_out=assumptions_out, undo_out=undo_out,
                                            verify_out=verify_out, display_out=display_out,
                                            is_compound=_turn_is_compound)
                    # STRUCTURAL AMBIGUOUS-RESULT CONTRACT (ClarifyChoice):
                    # armed here, in code, the instant the tool returns it —
                    # never gated on anything the model says or writes next
                    # (CLAUDE.md rule 11/14). FIX A: the turn IS aborted,
                    # right here, before any further model round — same
                    # shape as the view_screen/_SNIP_SENTINEL return just
                    # above. The model must never see an ambiguous result,
                    # so it can never narrate one; a compound turn's other,
                    # still-unaddressed clause is picked up fresh once the
                    # player resolves the picker and sends their next
                    # message, same as any other interrupted turn.
                    if _arm_ambiguous_choice(raw_result, tc.function.name):
                        conversation_history[-1] = {"role": "user", "content": user_visible}
                        return _AMBIGUOUS_SENTINEL
                    result = _strip_ok(raw_result)
                    executed[key] = raw_result
                    actions_log.append(f"{tc.function.name}: {result[:100]}")
                    if raw_result != _MUSIC_WEB_SEARCH_BLOCKED_MSG:
                        # A blocked music web-search isn't a genuine action —
                        # it's a same-turn correction toward play_music, and
                        # counting it here would cost the anti-paraphrase
                        # short-circuit on the play_music call that follows
                        # (turn_tool_calls would then have 2 entries instead
                        # of 1, so a confirmed "Now playing ..." would go
                        # through a follow-up model call and risk being
                        # respelled, e.g. "Asake" -> "Asana"). Recorded via
                        # _record_turn_tool_call (FIX A dedupe), not a bare
                        # append — a retried same-target call (e.g. play_music
                        # failing on a not-yet-registered device, then
                        # succeeding once it is) replaces its own earlier
                        # entry instead of leaving a stale failure alongside
                        # the later success.
                        _record_turn_tool_call(turn_tool_calls, call_args_list,
                                                _action_dedup_index, resolved_name,
                                                raw_result, args)
                    if tc.function.name == "search_web":
                        search_web_used = True
                    if resolved_name == "play_music":
                        played_this_turn = _extract_played_name(
                            str(args.get("query", "")), result)
                msgs.append({"role": "tool", "tool_call_id": tc.id,
                             "content": result})

            # ACTION SHORT-CIRCUIT: the whole turn (all rounds so far) came
            # down to exactly one genuinely-executed tool call, it's a
            # simple terminal ACTION_TOOL, and it confirmed success — skip
            # the follow-up model call entirely and hand back its own
            # honest wording verbatim (never re-typed, never respelled).
            # A second tool call — this round or a later one, e.g. a
            # web_answers-then-play_music turn — disqualifies this by
            # simply never leaving turn_tool_calls at length 1 again.
            # SHORT-CIRCUIT GUARD: never for a COMPOUND turn (_turn_is_
            # compound) — the first tool call finishing at length 1 just
            # means the SECOND intent's round hasn't happened yet, not
            # that the turn is over (see COMPOUND REQUEST DETECTION above).
            if len(turn_tool_calls) == 1 and not _turn_is_compound:
                sc_name, sc_result = turn_tool_calls[0]
                if sc_name in ACTION_TOOLS and _is_confirmed_action_success(sc_result):
                    print(f"[Kogane] short-circuit: {sc_name}", flush=True)
                    _tlog(f"short-circuit reply (skipped follow-up call): {sc_name}")
                    return _finalize_turn_reply(_strip_ok(sc_result), user_visible,
                                                 actions_log, files_out,
                                                 turn_tool_calls=turn_tool_calls,
                                                 path="short-circuit", raw_for_log=sc_result,
                                                 assumptions=assumptions_out, undo_refs=undo_out,
                                                 verify_info=verify_out)
                # RESEARCH SHORT-CIRCUIT: a standalone research() call (no
                # chained create_document — that's a 2-call turn, ticket 9,
                # and needs the model's own follow-up to report the
                # filename) carries its own compact, cited [DISPLAY:] text
                # — show THAT verbatim rather than risk the model
                # respelling/re-summarizing a name or fact it just fetched.
                # DOCUMENT INTENT NOT DROPPED: never short-circuit here when
                # the player's message is ALSO document-shaped — round 0
                # having exactly one tool call so far doesn't mean the turn
                # is over; the model still needs its NEXT round to call
                # create_document (see tool_research's own document_intent
                # instruction). _wants_document, not turn_tool_calls length,
                # is the only reliable signal at this point in the loop.
                if sc_name == "research" and display_out and not _wants_document(user_visible):
                    print("[Kogane] short-circuit: research (display text)", flush=True)
                    _tlog("short-circuit reply (skipped follow-up call): research")
                    return _finalize_turn_reply(display_out[-1], user_visible,
                                                 actions_log, files_out,
                                                 turn_tool_calls=turn_tool_calls,
                                                 path="short-circuit", raw_for_log=sc_result,
                                                 assumptions=assumptions_out, undo_refs=undo_out,
                                                 verify_info=verify_out)

            # COMPOUND TOOL-CALL CAP: bounds the now-uninterrupted compound
            # loop (the short-circuit above no longer ends it early) at
            # _COMPOUND_TOOL_CALL_CAP genuine tool calls — PROGRESS
            # HONESTY: the reply names what each action actually did
            # (including a later failure), never a generic "could not be
            # completed" that would erase an earlier confirmed success.
            if _turn_is_compound and len(turn_tool_calls) >= _COMPOUND_TOOL_CALL_CAP:
                print(f"[Kogane] compound tool-call cap reached "
                      f"({_COMPOUND_TOOL_CALL_CAP})", flush=True)
                _tlog(f"compound cap reached ({_COMPOUND_TOOL_CALL_CAP} tool calls)")
                return _finalize_turn_reply(
                    _progress_honesty_summary(turn_tool_calls), user_visible,
                    actions_log, files_out, turn_tool_calls=turn_tool_calls,
                    path="compound-cap", assumptions=assumptions_out,
                    undo_refs=undo_out, verify_info=verify_out)

        # BYPASS FIX (compound-path audit): this used to return the bare
        # summary string directly, skipping _finalize_turn_reply entirely —
        # that silently dropped verify_out (LaunchVerifier never fired for
        # a launch tool called on the round that exhausted the budget) and
        # never appended the assistant turn to conversation_history at all.
        # Same tail as every other exit path now.
        return _finalize_turn_reply(
            _progress_honesty_summary(turn_tool_calls) if turn_tool_calls
            else "Objective could not be completed within limits.",
            user_visible, actions_log, files_out, turn_tool_calls=turn_tool_calls,
            path="max-rounds", assumptions=assumptions_out,
            undo_refs=undo_out, verify_info=verify_out)
    except Exception as exc:
        # Never leave the oversized model_content in history on failure —
        # and never leave the turn DANGLING unanswered either. An
        # unanswered user message sitting right before the next turn's
        # message reads to the model as an outstanding request it should
        # "helpfully" resume (the CURRENT-MESSAGE PRIORITY bug: a failed
        # "search latet ai news" turn left this player's music search
        # dangling, so the NEXT turn's "search latest ai news" silently
        # retried the OLD failed request instead of answering the new
        # one). The short note closes the turn in the model's own
        # context — data-level, not a prompt-only ask.
        conversation_history[-1] = {"role": "user", "content": user_visible}
        conversation_history.append({"role": "assistant", "content": "(that attempt failed)"})
        if isinstance(exc, _RateLimitError):
            # Already carries the parsed wait/limit-type and the fallback
            # outcome from _retry_on_fallback_chat_model — re-wrapping it
            # below would lose that detail (its own message parses as a
            # rate limit too, so _is_rate_limit(exc) would otherwise match).
            raise
        if _is_rate_limit(exc):
            wait_s, limit_type = _parse_rate_limit(exc)
            raise _RateLimitError(wait_s, limit_type) from exc
        raise

# ── VISION FOLLOW-UP ROUTING ────────────────────────────────────────────
# A held screen capture stays available for follow-ups (see
# KoganeWindow._last_vision_b64) until a new capture replaces it, a new
# conversation starts, or this many user turns pass with no reference to it.
_VISION_EXPIRY_TURNS = 10
# Any message within this many turns of the capture routes to vision
# regardless of wording — after that, only an explicit reference does.
_VISION_GRACE_TURNS = 2
_VISION_HISTORY_TURNS = 6   # user+assistant PAIRS — runbook 1.2: "carry the last ~6 turns"

def _trim_vision_history(history: list | None) -> list:
    """Runbook 1.2 spec, enforced in ONE place (every vision call site
    routes through this, not just the GUI follow-up path) instead of a
    caller-side slice: at most _VISION_HISTORY_TURNS turns (*2 messages)
    ride along on a vision call, TEXT ONLY — any message whose content
    is a list (the image_url+text shape _groq_vision itself builds for
    the CURRENT capture) has its image part stripped, defensive against
    a future caller ever passing something richer than plain text.
    VISION TPM FIX evidence: vision 429s were TPM (per-minute), not TPD
    — driven by request SIZE (~5K tokens, 13-15 total messages once the
    system prompt/facts/context are counted), not a budget genuinely
    exhausted; trimming this list is the read-side half of that fix,
    logged so a slow/rate-limited vision turn's size is visible without
    re-deriving it from the raw message dump."""
    if not history:
        return []
    trimmed = history[-(_VISION_HISTORY_TURNS * 2):]
    text_only = []
    for m in trimmed:
        content = m.get("content")
        if isinstance(content, list):
            content = " ".join(
                part.get("text", "") for part in content if part.get("type") == "text")
        text_only.append({**m, "content": content})
    est_tokens = sum(len(m.get("content") or "") for m in text_only) // 4
    print(f"[Kogane] vision history: {len(text_only)}/{len(history)} messages carried "
          f"(cap {_VISION_HISTORY_TURNS} turns), ~{est_tokens} est tokens", flush=True)
    return text_only

_VISION_FOLLOWUP_RE = re.compile(
    r"\b(this|that|it|the\s+screenshot|the\s+capture|the\s+image|"
    r"the\s+error|on\s+screen)\b", re.IGNORECASE)
# Narrower than _VISION_FOLLOWUP_RE — used only to decide whether a message
# sent AFTER the capture has expired deserves an honest "no longer held"
# reply. Bare "this"/"it"/"that" are too common in ordinary text to gate
# that on; only the more specific, unambiguous references do.
_VISION_EXPLICIT_RE = re.compile(
    r"\b(the\s+screenshot|the\s+capture|the\s+image|the\s+error|on\s+screen|"
    r"that\s+screenshot|that\s+capture|that\s+image)\b", re.IGNORECASE)

def _classify_vision_followup(text: str, last_vision_b64: str | None,
                               vision_turn_count: int) -> str:
    """How a message should route relative to a held/expired screen
    capture:
    'vision'  — send via ask_groq_with_image with the held b64 (still
                within the grace window, or explicitly references it).
    'expired' — capture no longer held but explicitly referenced; the
                honest "I don't have it anymore" reply, never silently
                answering from stale/absent context.
    'none'    — normal text path."""
    if last_vision_b64 is not None and (
            vision_turn_count <= _VISION_GRACE_TURNS
            or _VISION_FOLLOWUP_RE.search(text)):
        return "vision"
    if last_vision_b64 is None and _VISION_EXPLICIT_RE.search(text):
        return "expired"
    return "none"

# ── VISION MATH PATH — deterministic, never trust the model's mental math
# The vision model's own arithmetic is unreliable (and unverifiable) —
# when the transcript it already gave us contains a clean expression and
# the player asks to solve/compute it, evaluate it ourselves instead of
# asking the model to do mental math a second time. Same fast-path
# philosophy as the rest of this file's data-level shortcuts: only fires
# on a clear form, everything else falls through unchanged.
_MATH_SOLVE_INTENT_RE = re.compile(
    r"\b(solve|compute|calculate|evaluate|what'?s?\s+the\s+answer|"
    r"what\s+(?:does|is)\s+(?:it|that)\s+(?:equal|come\s+to))\b", re.IGNORECASE)
_MATH_CANDIDATE_RE = re.compile(r"[0-9()+\-*/.\s]+")
_MATH_SAFE_CHARS_RE = re.compile(r"^[0-9()+\-*/.\s]+$")

def _sanitize_math_expression(raw: str) -> "tuple[str, bool] | None":
    """Extracts a single arithmetic expression from free text (e.g. a
    vision transcript) and prepares it for a SAFE, deterministic eval.
    Only digits, parentheses, whitespace, '.', and + - * / ever survive
    (÷/× are mapped to /,* first) — anything else breaks the candidate
    run, so no letters/names/dunders (e.g. "__import__") can ever reach
    eval; a candidate with no such characters left at all is rejected
    outright. Picks the FIRST candidate substring containing both a
    digit and an operator (the vision prompt's "transcribe exactly
    first" instruction puts the real expression early in the reply, not
    necessarily as the longest numeric-looking run in it).

    Returns (expr, ambiguous) with implicit multiplication made explicit
    ("2(1+2)" -> "2*(1+2)") — ambiguous is True for a division
    immediately followed by an implicit-multiplication parenthesis (the
    famous "6 ÷ 2(1+2)" case), so the caller can disclose that the
    standard left-to-right reading is one of two defensible answers."""
    if not raw:
        return None
    text = raw.replace("÷", "/").replace("×", "*").replace("·", "*")
    for m in _MATH_CANDIDATE_RE.finditer(text):
        expr = m.group(0).strip()
        if len(expr) < 3:
            continue
        if not (re.search(r"\d", expr) and re.search(r"[+\-*/]", expr)):
            continue
        if not _MATH_SAFE_CHARS_RE.match(expr):
            continue
        ambiguous = bool(re.search(r"/\s*\d+\s*\(", expr))
        expr = re.sub(r"(\d)\s*\(", r"\1*(", expr)
        expr = re.sub(r"\)\s*(\d)", r")*\1", expr)
        expr = re.sub(r"\)\s*\(", r")*(", expr)
        return expr, ambiguous
    return None

def _safe_eval_math(expr: str):
    try:
        result = eval(expr, {"__builtins__": {}}, {})
    except Exception:
        return None
    if isinstance(result, bool) or not isinstance(result, (int, float)):
        return None
    return result

def _match_math_solve_fastpath(text: str, last_assistant_text: str):
    """Returns (expr, ambiguous) if `text` is a bare solve/compute
    request AND the most recent vision transcript contains one, else
    None — anything else (no solve intent, no readable expression) falls
    through to the normal vision follow-up call unchanged."""
    if not _MATH_SOLVE_INTENT_RE.search(text):
        return None
    return _sanitize_math_expression(last_assistant_text)

def _compute_math_reply(expr: str, ambiguous: bool) -> str:
    result = _safe_eval_math(expr)
    if result is None:
        return ("I can't read that as a clean arithmetic expression — "
                "want me to take another look?")
    value = int(result) if float(result).is_integer() else round(result, 6)
    if ambiguous:
        return (f"That comes out to {value}, reading left-to-right (division "
                f"and multiplication share precedence) — worth noting this "
                f"expression is genuinely ambiguous depending on convention.")
    return f"That comes out to {value}."

def _maybe_append_math_solution(reply: str) -> str:
    """SP5 SINGLE-TURN SOLVE: if this snip's own transcript (the vision
    prompt's "transcribe exactly first" rule) already contains a clean
    math expression, compute it right here instead of waiting for a
    separate 'solve it' follow-up — a snipped equation gets one turn,
    not describe-then-wait-then-solve. A describe-only reply with
    nothing arithmetic in it is returned unchanged."""
    match = _sanitize_math_expression(reply)
    if match is None:
        return reply
    expr, ambiguous = match
    solved = _compute_math_reply(expr, ambiguous)
    if solved.startswith("I can't read"):
        return reply
    return f"{reply}\n\n{solved}"

class _VisionEmptyContentError(Exception):
    """Raised by _groq_vision when a vision call succeeds at the HTTP
    level but message.content is None/empty/whitespace-only — a
    thinking model (Gemini 3 Flash) can spend its entire max_tokens
    budget on invisible reasoning and leave nothing for the actual
    answer. _vision_call_with_fallback treats this exactly like an
    HTTP 4xx/5xx: retry once, then advance to the next chain stage."""
    pass

def _groq_vision(b64: str, prompt: str, history: list | None = None,
                  client=None, model: str | None = None, provider: str | None = None) -> str:
    # VISION MODEL SWAP: client/model/provider default to the current
    # production values but are threaded through explicitly so
    # _vision_call_with_fallback can retry this SAME function against a
    # fallback stage (different model, possibly a different client)
    # without duplicating the message-building logic below.
    client = client if client is not None else _effective_vision_client()
    model = model or VISION_MODEL
    provider = provider or VISION_PROVIDER
    _reset_turn_facts("vision", model_used=model, provider_used=provider)
    _reset_attempt_counter()
    # FRESH-CAPTURE PROOF: a short hash + size of the b64 actually being
    # sent, printed right at the send point (not capture time) — proves
    # what reached the model, not just what was captured. `history` is
    # only ever passed by the vision-FOLLOW-UP path (a prior turn's
    # capture, intentionally reused, not a bug); no history means a
    # brand-new image this call (a fresh snip or a fresh attachment read).
    digest = hashlib.sha256(b64.encode()).hexdigest()[:8]
    kb = len(b64) * 3 / 4 / 1024
    print(f"[Kogane] vision: {digest} {kb:.0f}KB fresh={history is None}", flush=True)
    if history is None:
        # FRESH SNIP = NO HISTORY: minimal vision-only prompt, image
        # only — no persona, no tool descriptions, no facts/runtime
        # context, nothing for the model to latch onto except the image.
        print("[Kogane] vision: fresh (no history)", flush=True)
        msgs = [{"role": "system", "content": _VISION_FRESH_SYSTEM_PROMPT}]
    else:
        trimmed = _trim_vision_history(history)
        print(f"[Kogane] vision: follow-up ({len(trimmed) // 2} turns)", flush=True)
        msgs = [{"role": "system", "content": _static_system_prompt()}]
        msgs += _facts_and_context_messages()
        msgs.extend(trimmed)
    msgs.append({"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        {"type": "text", "text": prompt}
    ]})
    _debug_print_messages("vision", msgs)
    # VISION EMPTY-CONTENT CRASH — REASONING SUPPRESSION SHAPE: qwen (a
    # Groq-native reasoning model) honors the flat `reasoning_effort`
    # kwarg directly, putting its <think>...</think> block INSIDE
    # message.content without it. Gemini via OpenRouter does NOT — the
    # HTTP call succeeded with reasoning_effort="none" attached (no 400,
    # so _drop_rejected_param's retry-without-it safety net never fired),
    # which means OpenRouter silently accepted-and-ignored the field
    # rather than rejecting it: it isn't OpenRouter's real reasoning
    # knob. Per OpenRouter's own docs the actual shape is a nested
    # `reasoning: {effort: ...}` object, passed via the OpenAI SDK's
    # `extra_body` — only the Groq stage gets the flat kwarg.
    extra_kwargs = ({"reasoning_effort": "none"} if provider == "groq"
                     else {"extra_body": {"reasoning": {"effort": "none"}}})
    r = _timed_completions_create(
        model,
        messages=msgs,
        max_tokens=_VISION_MAX_TOKENS,
        timeout=GROQ_TIMEOUT_S,
        client=client,
        **extra_kwargs,
    )
    msg = r.choices[0].message
    content = msg.content
    if not content or not content.strip():
        # NONE-GUARD: the HTTP call succeeded, but a thinking model can
        # still burn the whole max_tokens budget on invisible reasoning
        # and leave nothing for the actual answer — that is a FAILED
        # attempt, not a success, regardless of what _timed_completions_
        # create's own "ok <ms>ms" line already printed (that line is
        # honestly reporting the HTTP outcome; this one corrects the
        # record for anyone reading the transcript).
        finish_reason = getattr(r.choices[0], "finish_reason", None)
        usage = getattr(r, "usage", None)
        print(f"[Kogane] vision: empty content from {model} "
              f"(finish_reason={finish_reason!r}, usage={usage!r}) — "
              f"NOT a success, advancing fallback", flush=True)
        reasoning_text = (getattr(msg, "reasoning", None)
                           or getattr(msg, "reasoning_details", None))
        if reasoning_text:
            print(f"[Kogane] vision: content empty but a reasoning field has "
                  f"{len(str(reasoning_text))} char(s) — this may be a wrong-"
                  f"field extraction bug, not a budget problem "
                  f"(first 200 chars: {str(reasoning_text)[:200]!r})", flush=True)
        raise _VisionEmptyContentError(
            f"empty content from {model} (finish_reason={finish_reason})")
    # strip_leaked_reasoning is a data-level safety net (rule 8) in case
    # a future model swap doesn't honor the reasoning-suppression kwargs.
    text = strip_leaked_reasoning(content.strip())
    return clean_latex(text)

# VISION TPM FIX: evidence showed vision 429s were TPM (tokens-per-
# MINUTE — Groq's own message names a 2-5s wait), not TPD (tokens-per-
# DAY, which needs minutes/hours) — a short TPM wait is almost always a
# transient burst from a couple of vision follow-ups landing close
# together, not real exhaustion, and is cheap to just wait out. TPD (or
# any TPM wait longer than this) still goes straight to the honest
# rate-limit copy — waiting minutes/hours inline would freeze whatever
# thread called this (see _maybe_retry_vision_tpm's own note on why
# that's still safe here).
_VISION_TPM_RETRY_MAX_WAIT_S = 10.0

def _maybe_retry_vision_tpm(wait_s: float | None, limit_type: str | None, retry_fn,
                             max_wait_s: float = _VISION_TPM_RETRY_MAX_WAIT_S,
                             label: str = "vision"):
    """Runs INLINE — never on the GUI thread. Every call site (grounding
    search) is only ever reached from a background QThread's worker.run()
    (see KoganeWindow._run_async / GroqWorker), the same as every other
    Groq call in this file, so sleeping here blocks that worker thread
    only, exactly like any other slow network call already does — never
    the UI. Returns the retry's reply on success; None if no retry was
    attempted (TPD, or a TPM wait longer than max_wait_s) OR the retry
    itself also failed — either way the caller falls back to its own
    honest failure path, so a second failure is never silently
    swallowed.

    GENERIC ON PURPOSE (name kept for history — vision itself moved to
    the broader _vision_call_with_fallback chain in the VISION MODEL
    SWAP, which retries on ANY 4xx/5xx, not just a short TPM wait, so it
    no longer calls this): grounding's compound-mini search stage
    (STEP 2 / GROUNDING RATE-LIMIT THROTTLE) still reuses this exact
    function with max_wait_s=15 and label='grounding search' rather than
    duplicating the same retry-once logic."""
    if limit_type != "TPM" or wait_s is None or wait_s > max_wait_s:
        return None
    sleep_s = wait_s + 0.3
    print(f"[Kogane] {label} TPM 429 (wait={wait_s:.1f}s) — sleeping {sleep_s:.1f}s "
          f"and retrying once", flush=True)
    _time.sleep(sleep_s)
    try:
        reply = retry_fn()
    except Exception as retry_exc:
        print(f"[Kogane] {label} TPM retry also failed: {_fmt_err(retry_exc)}", flush=True)
        return None
    print(f"[Kogane] {label} TPM retry succeeded", flush=True)
    return reply

def _vision_fallback_chain(primary_model: str | None = None) -> list:
    """Ordered [(provider_label, client, model), ...] tried after the
    primary VISION_MODEL fails — see VISION_MODEL_FALLBACK's own config
    comment for why gemini-2.5-flash (production tier, same OpenRouter
    client) comes before qwen on Groq (a genuinely different vendor/
    quota, the true last resort). Any stage that would just retry the
    EXACT model that already failed is dropped, same principle as
    _chat_fallback_chain."""
    primary_model = primary_model or VISION_MODEL
    chain = [(VISION_PROVIDER, _effective_vision_client(), VISION_MODEL_FALLBACK),
             ("groq", groq_client, VISION_MODEL_GROQ_FALLBACK)]
    return [stage for stage in chain if stage[2] != primary_model]


def _is_http_failure(exc: Exception) -> bool:
    """4xx/5xx worth retrying-then-falling-back on (a rate limit, or any
    other real HTTP status code) — never a local/non-HTTP error (bad
    image data, a bug in message construction), which a retry or model
    swap can't fix anyway and must propagate immediately instead of
    silently burning through the whole fallback chain."""
    if _is_rate_limit(exc):
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and 400 <= status < 600


def _vision_call_with_fallback(b64: str, prompt: str, history: list | None = None) -> str:
    """FALLBACK CHAIN (VISION MODEL SWAP): primary VISION_MODEL (default
    google/gemini-3-flash-preview via OpenRouter) -> VISION_MODEL_
    FALLBACK (production tier, same provider) -> VISION_MODEL_GROQ_
    FALLBACK (qwen, last resort — different vendor/quota entirely).
    Retries ONCE at each stage before advancing (a transient blip
    shouldn't burn a whole fallback step), logging every retry and every
    advance so a silent multi-stage failure is never invisible in the
    terminal."""
    stages = [(VISION_PROVIDER, _effective_vision_client(), VISION_MODEL)] + \
        _vision_fallback_chain(VISION_MODEL)
    last_exc = None
    for i, (label, client, model) in enumerate(stages):
        for attempt in (1, 2):
            try:
                return _groq_vision(b64, prompt, history, client=client, model=model, provider=label)
            except Exception as exc:
                # FALLBACK ON EMPTY: an HTTP-successful call with empty
                # content (_VisionEmptyContentError) advances the chain
                # exactly like a 4xx/5xx — a thinking model's reasoning
                # budget exhaustion isn't a retry-proof error class, but
                # a DIFFERENT model/stage genuinely may not hit it.
                if not (_is_http_failure(exc) or isinstance(exc, _VisionEmptyContentError)):
                    raise
                last_exc = exc
                if attempt == 1:
                    print(f"[Kogane] vision {label} {model} failed ({_fmt_err(exc)}) "
                          f"— retrying once", flush=True)
                elif i < len(stages) - 1:
                    nxt_label, _, nxt_model = stages[i + 1]
                    print(f"[Kogane] vision fallback: {label} {model} failed twice -> "
                          f"{nxt_label} {nxt_model}", flush=True)
    raise last_exc


def ask_groq_vision(b64: str, prompt: str = VISION_PROMPT) -> str:
    try:
        return _vision_call_with_fallback(b64, prompt)
    except Exception as exc:
        if _is_rate_limit(exc):
            wait_s, limit_type = _parse_rate_limit(exc)
            raise _RateLimitError(wait_s, limit_type, fallback_failed=True) from exc
        raise

def ask_groq_with_image(user_input: str, b64: str, history: list | None = None) -> str:
    try:
        reply = _vision_call_with_fallback(b64, user_input, history)
    except Exception as exc:
        if _is_rate_limit(exc):
            wait_s, limit_type = _parse_rate_limit(exc)
            raise _RateLimitError(wait_s, limit_type, fallback_failed=True) from exc
        raise
    reply = _strip_reply_filler(reply, user_input)
    conversation_history.append({"role": "user", "content": user_input})
    conversation_history.append({"role": "assistant", "content": reply})
    return reply

# ── VOICE INPUT (Whisper Turbo hold-to-talk) ─────────────────────────
def _write_wav_mono16(path: str, pcm_bytes: bytes, sample_rate: int = VOICE_SAMPLE_RATE):
    """Pure: raw int16 PCM frames -> a 16-bit mono WAV file at `path`.
    No dependency on numpy/soundfile for the write side — sounddevice's
    own int16 callback buffers are already the exact bytes a WAV file
    wants, `wave` (stdlib) writes them directly."""
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)   # int16
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)


class _VoiceRecorder:
    """Wraps one sounddevice.RawInputStream capture session (the "Raw"
    variant hands the callback a plain CFFI buffer instead of a NumPy
    array — CONFIRMED live: the regular InputStream's default array
    wrapping imports numpy internally and raises ModuleNotFoundError
    without it; RawInputStream needs only the sounddevice package
    itself, matching the "guarded pip install" scope). The audio
    callback runs on PortAudio's own internal thread — never the GUI
    thread and never a Qt worker thread — and only ever appends raw
    bytes to a plain list (rule 4: no widget is ever touched off the GUI
    thread; this doesn't even touch a widget FROM a tracked thread, it's
    pure data collection). `start()` raises straight through on any
    failure (no default input device, permission denied, etc.) — the
    caller is responsible for the honest "I can't reach a microphone."
    copy; this class never manufactures its own user-facing wording."""

    def __init__(self):
        self._frames: list = []
        self._stream = None

    def _callback(self, indata, frames, time_info, status):
        self._frames.append(bytes(indata))

    def start(self):
        if _sounddevice is None:
            raise RuntimeError("sounddevice not installed")
        self._stream = _sounddevice.RawInputStream(
            samplerate=VOICE_SAMPLE_RATE, channels=1, dtype="int16",
            callback=self._callback)
        self._stream.start()

    def stop_and_write_wav(self) -> str | None:
        """Stops the stream and writes whatever was captured to a fresh
        temp WAV file, returning its path — or None if nothing was ever
        captured (e.g. release detected within the same instant as
        start, or a callback that never fired). Always stops/closes the
        stream even on a write failure."""
        try:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
        finally:
            self._stream = None
        pcm = b"".join(self._frames)
        self._frames = []
        if not pcm:
            return None
        fd, path = tempfile.mkstemp(prefix="kogane_voice_", suffix=".wav")
        os.close(fd)
        _write_wav_mono16(path, pcm)
        return path


def _transcribe_voice_clip(wav_path: str) -> str:
    """Pure (aside from the network call): posts the WAV to Groq's
    whisper-large-v3-turbo and returns the transcript text, stripped.
    Always on groq_client — see WHISPER_MODEL's comment, this never
    moves providers regardless of CHAT_PROVIDER."""
    with open(wav_path, "rb") as f:
        r = groq_client.audio.transcriptions.create(
            model=WHISPER_MODEL, file=(os.path.basename(wav_path), f.read()),
            timeout=GROQ_TIMEOUT_S)
    return (getattr(r, "text", "") or "").strip()


def _voice_transcribe_error_message(exc: Exception) -> str:
    """Honest, specific copy for a transcription failure — mirrors the
    chat pipeline's _user_facing_error/_rate_limit_message pattern
    (rule 7: never a blank/generic error) rather than reusing that
    function's chat-specific ('thinking allowance') wording."""
    if _is_rate_limit(exc):
        wait_s, _limit_type = _parse_rate_limit(exc)
        if wait_s is not None:
            mins = max(1, math.ceil(wait_s / 60))
            return (f"I've used up today's voice transcription allowance. "
                     f"It frees up in about {mins} minute{'s' if mins != 1 else ''}.")
        return "I've used up today's voice transcription allowance for now."
    return "I couldn't transcribe that — try again?"


class _VoiceTranscribeWorker(QObject):
    """One-shot background transcription job — the exact same shape as
    KoganeWindow's title/summary GroqWorker jobs (see _fire_title_request):
    its own QThread, tracked in a list so it isn't GC'd mid-flight, never
    tied to the main chat turn's _thread/_worker bookkeeping."""
    transcribed = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, wav_path: str):
        super().__init__()
        self._wav_path = wav_path

    def run(self):
        try:
            text = _transcribe_voice_clip(self._wav_path)
        except Exception as exc:
            print(f"[Kogane] voice transcription failed: {_fmt_err(exc)}", flush=True)
            self.error.emit(_voice_transcribe_error_message(exc))
            return
        self.transcribed.emit(text)


# ── SCREEN CAPTURE ────────────────────────────────────────────────────
def _logical_rect_to_physical(x1: int, y1: int, x2: int, y2: int, dpr: float):
    """Qt widget mouse coordinates (RegionSelector's e.pos()) are LOGICAL,
    device-independent pixels — scaled DOWN from the real screen by
    devicePixelRatio under Qt's high-DPI scaling (AA_EnableHighDpiScaling,
    set in main()). ImageGrab/GDI, on this DPI-aware process, expect
    PHYSICAL pixel coordinates for bbox — passing the logical rect
    straight through grabs the wrong, smaller region: at 150% scaling a
    500x300 logical drag only captures a 333x200 physical slice, cropping
    real content and reading as a blurry/incomplete image to the vision
    model (evidenced: "6 ÷ 2(1+2) =" arriving as "6 [gap] ="). Always
    scales UP to the full physical-pixel region actually dragged, never
    down."""
    return (round(x1 * dpr), round(y1 * dpr), round(x2 * dpr), round(y2 * dpr))

# SP5 VISION SPEED: fidelity work (SP capture-quality session) raised
# resolution; this bounds its cost. Text stays readable at 1536px on
# the long edge — a multi-MB capture past that is wasted upload time
# for no accuracy gain. Downscale ONLY (never up — that's the DPI fix
# above), so a capture already under the cap is untouched.
_VISION_MAX_LONG_EDGE = 1536

def _resize_decision(width: int, height: int, max_long_edge: int = _VISION_MAX_LONG_EDGE):
    """Pure: returns the (new_width, new_height) to downscale to, or
    None if `width`x`height` is already within the cap. LANCZOS-quality
    scaling is applied by the caller; this only decides the target
    size, kept separate so it's directly unit-testable."""
    long_edge = max(width, height)
    if long_edge <= max_long_edge:
        return None
    scale = max_long_edge / long_edge
    return (max(1, round(width * scale)), max(1, round(height * scale)))

def screen_to_b64(region=None, dpr: float = 1.0) -> str:
    img = ImageGrab.grab(bbox=region)
    before_w, before_h = img.width, img.height
    target = _resize_decision(before_w, before_h)
    if target is not None:
        img = img.resize(target, PILImage.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")   # PNG (lossless) — the quality floor; never downscaled below the cap
    data = buf.getvalue()
    kb = len(data) / 1024
    if target is not None:
        print(f"[Kogane] vision capture: {before_w}x{before_h}px -> "
              f"{img.width}x{img.height}px PNG (lossless) {kb:.0f}KB dpr{dpr:g}", flush=True)
    else:
        print(f"[Kogane] vision capture: {before_w}x{before_h}px PNG (lossless) "
              f"{kb:.0f}KB dpr{dpr:g}", flush=True)
    try:
        with open(VISION_DEBUG_PATH, "wb") as f:
            f.write(data)
    except Exception as exc:
        print(f"[Kogane] vision debug image save failed: {_fmt_err(exc)}", flush=True)
    return base64.b64encode(data).decode()

# ── STEALTH / FULLSCREEN DETECTION ────────────────────────────────────
# "Stealth mode" = another window currently owns the entire screen (a
# game, a video player, a screen share, a presentation). Proactive UI
# (the speech bubble) must never pop up over that — only the passive
# winotify toast is allowed through, and even then Windows' own Focus
# Assist will usually queue it.
import ctypes
from ctypes import wintypes

class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

def _foreground_is_fullscreen() -> bool:
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd or hwnd == user32.GetShellWindow():
            return False
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        win_w, win_h = rect.right - rect.left, rect.bottom - rect.top
        if win_w <= 0 or win_h <= 0:
            return False
        MONITOR_DEFAULTTONEAREST = 2
        monitor = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return False
        mon_w = info.rcMonitor.right - info.rcMonitor.left
        mon_h = info.rcMonitor.bottom - info.rcMonitor.top
        return win_w >= mon_w and win_h >= mon_h
    except Exception:
        return False

# ── FILE ATTACHMENTS ──────────────────────────────────────────────────
_TEXT_EXTS = {".txt", ".md", ".py", ".js", ".ts", ".html", ".css", ".json",
              ".csv", ".log", ".xml", ".yaml", ".yml", ".ini", ".cfg",
              ".java", ".c", ".cpp", ".h", ".sh", ".ps1", ".sql", ".lua"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_MAX_ATTACH_CHARS = 12000

def read_attachment(path: str) -> dict:
    """Returns {"kind": "text"|"image"|"error", "name", "content"|"b64"}."""
    name = os.path.basename(path)
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in _IMAGE_EXTS:
            img = PILImage.open(path)
            img.thumbnail((1280, 1280))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=85)
            return {"kind": "image", "name": name,
                    "b64": base64.b64encode(buf.getvalue()).decode()}
        if ext == ".pdf":
            try:
                from pypdf import PdfReader
            except ImportError:
                return {"kind": "error", "name": name,
                        "content": "PDF support requires pypdf — run: pip install pypdf"}
            reader = PdfReader(path)
            pages = [pg.extract_text() or "" for pg in reader.pages[:20]]
            text = "\n".join(pages).strip()
            if not text:
                return {"kind": "error", "name": name,
                        "content": "No extractable text in this PDF (it may be scanned)."}
            if len(text) > _MAX_ATTACH_CHARS:
                text = text[:_MAX_ATTACH_CHARS] + "\n[…truncated…]"
            return {"kind": "text", "name": name, "content": text}
        if ext in _TEXT_EXTS or ext == "":
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read(_MAX_ATTACH_CHARS + 1)
            if len(text) > _MAX_ATTACH_CHARS:
                text = text[:_MAX_ATTACH_CHARS] + "\n[…truncated…]"
            return {"kind": "text", "name": name, "content": text}
        return {"kind": "error", "name": name,
                "content": f"Unsupported file type: {ext}"}
    except Exception as exc:
        return {"kind": "error", "name": name,
                "content": f"Could not read {name}: {_fmt_err(exc)}"}

# ── GROQ WORKER (QObject, moved to a QThread) ────────────────────────
# Lives on a background QThread. run() must NEVER touch a widget — it
# calls the pure network/tool function and emits signals; Qt marshals
# delivery onto the GUI thread. status/reminder follow the same rule.
class GroqWorker(QObject):
    response_ready = pyqtSignal(str)
    error          = pyqtSignal(str)
    status         = pyqtSignal(str)          # "— opened Spotify —" lines
    reminder       = pyqtSignal(int, str)     # ms, message
    chunk          = pyqtSignal(str)          # live streamed text pieces

    def __init__(self, fn):
        super().__init__()
        self._fn = fn

    def run(self):
        try:
            result = self._fn(self.status.emit, self.reminder.emit, self.chunk.emit)
        except Exception as exc:
            msg = _fmt_err(exc) if str(exc) else type(exc).__name__
            print(f"[Kogane] worker error: {msg}", flush=True)
            traceback.print_exc()
            self.error.emit(_user_facing_error(exc))
            return
        self.response_ready.emit(result)

def _is_store_pwa_target(exe_hint: str | None) -> bool:
    return bool(exe_hint) and exe_hint.lower().startswith("shell:appsfolder")

def _is_launcher_brokered_target(exe_hint: str | None) -> bool:
    """Epic (com.epicgames.launcher://) and Steam (steam://) deep-links
    hand off to a SEPARATE launcher process instead of spawning the
    target directly — see the _LAUNCHER_POLL_WINDOW_S comment."""
    if not exe_hint:
        return False
    h = exe_hint.lower()
    return h.startswith("com.epicgames.launcher://") or h.startswith("steam://")

class LaunchVerifier(QObject):
    """Runs on its own QThread, spun up AFTER the launch-tense reply is
    already on screen (see KoganeWindow._start_launch_verification) so
    the wait never delays the reply itself. Sleeps, re-snapshots, and
    emits verified(bool, detail) via signal — never touches a widget
    directly (rule 4).

    COLD-START RETRY: open_url (any browser) and open_app targets
    resolved to a Store/PWA shell:AppsFolder URI are the two launch
    shapes actually prone to a cold-start no-op (evidence: an identical
    open_url request needed a third try before a cold browser process
    put a window up) — those get the longer _COLD_START_RETRY_DELAY_S
    for the first check AND, if that first check fails, ONE relaunch
    attempt + a second wait/check before conceding.

    LAUNCHER-BROKERED POLL: Epic/Steam deep-links (see
    _is_launcher_brokered_target) get a THIRD shape instead — a real
    poll loop up to _LAUNCHER_POLL_WINDOW_S, checking every
    _LAUNCHER_POLL_INTERVAL_S, ending the moment install_dir/
    exe_basename path-matching or a new window shows evidence. While
    waiting, the first sighting of a known launcher-broker process
    (EpicGamesLauncher.exe, steam.exe, ...) emits `starting` once so the
    status line says something instead of sitting silent for up to a
    minute.

    Every other kind (regular open_app, mailto/.eml, .ics, file cards)
    keeps the original single-shot _LAUNCH_VERIFY_DELAY_S check, since a
    plain subprocess launch either works immediately or doesn't. Every
    attempt is logged ("[Kogane] <kind> attempt <n>: verified=<bool>
    (<detail>)") so the evidence is visible without re-deriving it from
    the raw snapshots."""
    verified = pyqtSignal(bool, str)
    starting = pyqtSignal(str)

    def __init__(self, before: dict, kind: str, exe_hint: str | None = None,
                 delay_s: float | None = None, install_dir: str | None = None,
                 exe_basename: str | None = None):
        super().__init__()
        self._before = before
        self._kind = kind
        self._exe_hint = exe_hint
        self._install_dir = install_dir
        self._exe_basename = exe_basename
        self._launcher_brokered = (kind == "open_app"
                                    and _is_launcher_brokered_target(exe_hint))
        self._retryable = (kind == "open_url"
                            or (kind == "open_app" and _is_store_pwa_target(exe_hint)))
        self._delay_s = (delay_s if delay_s is not None else
                          (_COLD_START_RETRY_DELAY_S if self._retryable
                           else _LAUNCH_VERIFY_DELAY_S))

    def _pid_hint(self) -> str | None:
        # exe_hint is repurposed to carry the URL for open_url (needed to
        # relaunch it on retry) — never meaningful as a process-name
        # substring, so it must never reach _matching_pids for that kind.
        return self._exe_hint if self._kind == "open_app" else None

    def _snapshot(self) -> dict:
        if self._kind == "open_app":
            return _snapshot_state(self._pid_hint(), self._install_dir, self._exe_basename)
        return _snapshot_state(self._pid_hint())

    def _retry_launch(self) -> bool:
        try:
            if self._kind == "open_url":
                webbrowser.open(self._exe_hint)
            elif self._kind == "open_app":
                os.startfile(self._exe_hint)
            else:
                return False
        except Exception as exc:
            print(f"[Kogane] {self._kind} retry relaunch failed: {_fmt_err(exc)}",
                  flush=True)
            return False
        return True

    def _run_launcher_poll(self):
        elapsed = 0.0
        told_starting = False
        ok, detail = False, "no evidence within the poll window"
        while elapsed < _LAUNCHER_POLL_WINDOW_S:
            _time.sleep(_LAUNCHER_POLL_INTERVAL_S)
            elapsed += _LAUNCHER_POLL_INTERVAL_S
            after = self._snapshot()
            ok, detail = _evaluate_launch(self._before, after, self._kind)
            print(f"[Kogane] {self._kind} launcher-poll t={elapsed:.0f}s: "
                  f"verified={ok} ({detail})", flush=True)
            if ok:
                break
            if not told_starting and _matching_pids_any_broker():
                told_starting = True
                self.starting.emit("starting")
        self.verified.emit(ok, detail)

    def run(self):
        if self._launcher_brokered:
            self._run_launcher_poll()
            return
        _time.sleep(self._delay_s)
        after = self._snapshot()
        ok, detail = _evaluate_launch(self._before, after, self._kind)
        print(f"[Kogane] {self._kind} attempt 1: verified={ok} ({detail})", flush=True)
        if not ok and self._retryable and self._exe_hint:
            retry_before = self._snapshot()
            if self._retry_launch():
                _time.sleep(self._delay_s)
                after2 = self._snapshot()
                ok, detail = _evaluate_launch(retry_before, after2, self._kind)
            print(f"[Kogane] {self._kind} attempt 2: verified={ok} ({detail})", flush=True)
        self.verified.emit(ok, detail)

def _check_models_present() -> list:
    """Startup insurance: CHAT_MODEL/VISION_MODEL, both hardcoded
    constants, can be retired out from under us (VISION_MODEL already
    was once, by Groq — see VISION_MODEL_GROQ_FALLBACK's comment).
    CHAT_MODEL is checked against whichever client actually serves it
    (_effective_chat_client()); VISION_MODEL likewise against
    _effective_vision_client() (VISION MODEL SWAP: OpenRouter by
    default now, same as production traffic — no longer always
    groq_client). Both resolve to the SAME client object by default
    (VISION_PROVIDER="openrouter"), so the second models.list() call is
    skipped in that case rather than hitting the network twice for
    nothing. Raises on either GET /models call failing — pure function,
    no swallowing; the caller decides that policy (see
    _ModelCheckWorker: never blocks launch)."""
    chat_client_eff = _effective_chat_client()
    vision_client_eff = _effective_vision_client()
    chat_ids = {m.id for m in chat_client_eff.models.list().data}
    vision_ids = (chat_ids if vision_client_eff is chat_client_eff
                  else {m.id for m in vision_client_eff.models.list().data})
    missing = []
    if CHAT_MODEL not in chat_ids:
        missing.append(CHAT_MODEL)
    if VISION_MODEL not in vision_ids:
        missing.append(VISION_MODEL)
    return missing

class _ModelCheckWorker(QObject):
    """One-shot startup probe on its own QThread — never the chat/vision
    worker's thread, since it must run once at launch regardless of
    whether the player ever opens the panel."""
    finished = pyqtSignal(list)   # missing model ids, empty if all present

    def run(self):
        try:
            missing = _check_models_present()
        except Exception as exc:
            # Network failure at startup must never block launch — log
            # and move on, exactly like the tray/hotkey setup already do.
            print(f"[Kogane] startup model check skipped (network failure): "
                  f"{_fmt_err(exc)}", flush=True)
            missing = []
        for m in missing:
            print(f"[Kogane] MODEL MISSING: {m}", flush=True)
        self.finished.emit(missing)

# ── REGION SELECTOR (screen snip overlay) ────────────────────────────
class RegionSelector(QWidget):
    region_selected = pyqtSignal(int, int, int, int)
    cancelled       = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        self._start = self._end = None
        self._active = False
        self._dim_alpha = 0
        self._ant_off = 0.0
        self._ant_timer = QTimer(self)
        self._ant_timer.timeout.connect(self._tick)

    def getDimAlpha(self): return self._dim_alpha
    def setDimAlpha(self, v): self._dim_alpha = v; self.update()
    dimAlpha = pyqtProperty(int, getDimAlpha, setDimAlpha)

    def activate(self):
        vg = QApplication.primaryScreen().virtualGeometry()
        self.setGeometry(vg)
        self._start = self._end = None
        self._active = False
        self._dim_alpha = 0
        self.show(); self.raise_(); self.activateWindow(); self.setFocus()
        a = QPropertyAnimation(self, b"dimAlpha")
        a.setStartValue(0); a.setEndValue(110)
        a.setDuration(150); a.setEasingCurve(QEasingCurve.OutCubic)
        a.start(); self._anim = a

    def _tick(self):
        self._ant_off = (self._ant_off + 0.8) % 8.0
        if self._start and self._end:
            x1 = min(self._start.x(), self._end.x())
            y1 = min(self._start.y(), self._end.y())
            w  = abs(self._end.x()-self._start.x())
            h  = abs(self._end.y()-self._start.y())
            self.update(QRect(x1-2, y1-2, w+4, h+4))
        else:
            self.update()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self._ant_timer.stop(); self.hide(); self.cancelled.emit()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._start = e.pos(); self._end = e.pos()
            self._active = True; self._ant_timer.start(25)

    def mouseMoveEvent(self, e):
        if self._active:
            self._end = e.pos(); self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._active:
            self._end = e.pos(); self._active = False
            self._ant_timer.stop(); self.hide()
            if self._start and self._end:
                x1 = min(self._start.x(), self._end.x())
                y1 = min(self._start.y(), self._end.y())
                x2 = max(self._start.x(), self._end.x())
                y2 = max(self._start.y(), self._end.y())
                if x2-x1 > 4 and y2-y1 > 4:
                    self.region_selected.emit(x1, y1, x2, y2)
                    return
            self.cancelled.emit()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(0, 0, 0, self._dim_alpha))
        if self._start and self._end:
            x1 = min(self._start.x(), self._end.x())
            y1 = min(self._start.y(), self._end.y())
            w  = abs(self._end.x()-self._start.x())
            h  = abs(self._end.y()-self._start.y())
            sel = QRect(x1, y1, w, h)
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillRect(sel, Qt.transparent)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            for col, off in ((QColor(255,255,255,160), self._ant_off),
                             (QColor(200,144,28,210),  self._ant_off+4.0)):
                pen = QPen(col, 1.5, Qt.CustomDashLine)
                pen.setDashPattern([4.0,4.0]); pen.setDashOffset(off)
                p.setPen(pen); p.setBrush(Qt.NoBrush); p.drawRect(sel)
            p.setPen(QColor(255,255,255,180))
            p.setFont(_px_font(FS_CAPTION))
            ly = y1-8 if y1>20 else y1+h+16
            p.drawText(x1+4, ly, f"{w} × {h}")
        else:
            p.setPen(QPen(QColor(255,255,255,80), 1))
            p.setFont(_px_font(FS_CAPTION))
            p.drawText(self.rect(), Qt.AlignCenter,
                       "Click and drag to select  ·  Esc to cancel")
        p.end()

# ── AVATAR ────────────────────────────────────────────────────────────
_avatar_cache: dict = {}

def _circular_pixmap(path: str, size: int) -> QPixmap:
    key = (path, size)
    cached = _avatar_cache.get(key)
    if cached is not None:
        return cached
    src = QPixmap(path)
    result = QPixmap(size, size)
    result.fill(Qt.transparent)
    if not src.isNull():
        src = src.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        painter = QPainter(result)
        painter.setRenderHint(QPainter.Antialiasing)
        clip = QPainterPath()
        clip.addEllipse(0.0, 0.0, float(size), float(size))
        painter.setClipPath(clip)
        painter.drawPixmap((size - src.width()) // 2, (size - src.height()) // 2, src)
        painter.end()
    _avatar_cache[key] = result
    return result

# ── TEXT HELPERS ──────────────────────────────────────────────────────
_ZWS = "​"
_LONG_TOKEN_RE = re.compile(r'\S{25,}')

def _soften_long_tokens(text: str) -> str:
    return _LONG_TOKEN_RE.sub(
        lambda m: _ZWS.join(m.group(0)[i:i+24] for i in range(0, len(m.group(0)), 24)),
        text
    )


# Markup sanitizer (display pipeline): the persona is told never to use
# markdown (SYSTEM_PROMPT FORMAT rules), but that's a prompt-only ask —
# rule 8 wants a data-level net for when the model uses **bold**/*italic*
# or a 【citation】 bracket anyway. Bubbles already render Qt.RichText, so
# markdown is CONVERTED to real emphasis rather than stripped to plain —
# consistently, everywhere _rich_text runs (live replies and reloaded
# history alike). Runs on the already-html.escape()'d text, so a literal
# '<'/'>' in the model's own text can never became real markup — only
# '*' and the citation brackets (untouched by html.escape) are read here.
_MD_BOLD_RE = re.compile(r'\*\*([^*\n]+?)\*\*')
_MD_ITALIC_RE = re.compile(r'\*([^*\n]+?)\*')
_CITATION_BRACKET_RE = re.compile(r'\s?【[^】]*】\s?')

def _sanitize_markup(safe_text: str) -> str:
    safe_text = _MD_BOLD_RE.sub(r'<b>\1</b>', safe_text)
    safe_text = _MD_ITALIC_RE.sub(r'<i>\1</i>', safe_text)
    # Swallow one adjacent space on either side so removing the bracket
    # never leaves a double space behind.
    safe_text = _CITATION_BRACKET_RE.sub(' ', safe_text).strip()
    return safe_text

def _rich_text(text: str) -> str:
    """Escape + convert to rich text with a proper line height (QSS has no
    line-height for QLabel; rich text blocks do).

    RENDER-LAYER LEAK GUARD (THREE BUGS ticket, item 1 — fifth sighting
    of a '[Actions performed...]' marker on screen): every producer
    (model-path synthesis, fast-path dispatch, compound-path summary,
    the grounded-reply path via _run_hard_grounding) is SUPPOSED to
    call strip_leaked_tool_calls/strip_actions_annotation before its
    text reaches here — but _run_hard_grounding's reply never did, and
    the next path to skip it would leak again just the same. This is
    the ONE place every bubble's text funnels through before hitting a
    widget (finalize_stream and the non-streaming MessageBubble
    constructor both call it) — stripping HERE too means no producer
    bug can put the marker on screen, not even one nobody's written
    yet. Idempotent: a no-op on text a producer already cleaned."""
    text = strip_leaked_tool_calls(text)
    text = strip_actions_annotation(text)
    safe = html.escape(_soften_long_tokens(text))
    safe = _sanitize_markup(safe).replace("\n", "<br>")
    return f'<p style="margin:0; line-height:145%;">{safe}</p>'

# ── FOCUS RING (keyboard-only) ───────────────────────────────────────
# PRODUCT.md: "keyboard-first — every function reachable via hotkey."
# Every interactive control gets a visible focus ring for Tab/Ctrl+L
# navigation, painted (never a QGraphicsEffect — same rule as the panel
# fade) — but ONLY for keyboard focus. A mouse click also focuses the
# widget (normal, expected), it just never draws the ring; QSS's
# :focus pseudo-state can't tell the two apart, so this is tracked via
# the actual QFocusEvent.reason() instead.
_FOCUS_RING_WIDTH = 2
_FOCUS_RING_OFFSET = 2
_KB_FOCUS_REASONS = (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)

class _KeyboardFocusMixin:
    """Mix into any QWidget subclass (before the Qt base class) to track
    whether the CURRENT focus arrived via keyboard. Host paintEvent calls
    _paint_focus_ring(self, painter) as its last step to render it.

    FOCUS RING ON MOUSE (reported bug: the snip button kept its gold
    ring after being clicked with the mouse): the reason-check in
    focusInEvent below is correct AS FAR AS IT GOES, but it only runs on
    an actual focus CHANGE — Qt never re-fires focusInEvent for a mouse
    click on a widget that's ALREADY focused (e.g. it was the first
    focusable control when the panel opened, or the player Tabbed to it
    earlier). D3's original rule covered the "gains focus" moment; it
    never had a case for "already focused, now clicked" at all, so
    nothing was ever wrong with the reason check itself. mousePressEvent
    below closes that gap for every widget using this mixin, not just
    IconButton — forcing the ring off on every mouse press,
    unconditionally, regardless of whether this particular press changes
    focus."""
    _kb_focused = False

    def focusInEvent(self, event):
        self._kb_focused = event.reason() in _KB_FOCUS_REASONS
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):
        self._kb_focused = False
        super().focusOutEvent(event)
        self.update()

    def mousePressEvent(self, event):
        self._kb_focused = False
        super().mousePressEvent(event)
        self.update()

def _paint_focus_ring(widget, painter: QPainter, radius: float | None = None):
    """Draws the ring OUTSET _FOCUS_RING_OFFSET px beyond the widget's own
    bounds (never inset — an inset ring on a filled button would just
    look like a second border). Default radius traces a circle/pill
    matching the widget's own corner rounding; pass an explicit radius
    for a rectangular control with square-ish corners."""
    if not getattr(widget, "_kb_focused", False):
        return
    w, h = widget.width(), widget.height()
    o = _FOCUS_RING_OFFSET
    r = radius if radius is not None else min(w, h) / 2.0 + o
    pen = QPen(QColor(P.accent), _FOCUS_RING_WIDTH)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawRoundedRect(QRectF(-o, -o, w + 2 * o, h + 2 * o), r, r)

# ── BUTTON SYSTEM ────────────────────────────────────────────────────
# Three classes. Radius is always derived from the height it pairs with,
# never hardcoded independently (radius > height/2 breaks Qt corners).
ICON_BTN = 40          # header circles
SEND_BTN = 42          # circular send

class IconButton(_KeyboardFocusMixin, QPushButton):
    """Icon button — paints a crisp vector glyph via QPainterPath instead
    of a font/emoji character (font glyphs sit off-center and look
    thin/blurry at small sizes; same reasoning as SendButton)."""

    _KINDS = ("scissors", "plus", "clock", "chevron_down", "compose")

    def __init__(self, kind: str, tooltip: str, size: int = ICON_BTN, parent=None):
        assert kind in self._KINDS, f"unknown IconButton kind: {kind}"
        super().__init__("", parent)
        self._kind = kind
        self._size = size
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(size, size)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setStyleSheet(
            f"QPushButton {{"
            f"  background: transparent; border: none;"
            f"  border-radius: {size // 2}px;"
            f"}}"
            f"QPushButton:hover {{ background: {P.surface}; }}"
            f"QPushButton:pressed {{ background: {P.surface_hover}; }}"
            f"QPushButton:checked {{ background: {P.surface}; }}"
            f"QPushButton:disabled {{ background: transparent; }}"
        )

    def _build_path(self, cx: float, cy: float) -> QPainterPath:
        path = QPainterPath()
        if self._kind == "scissors":
            path.addEllipse(QPointF(cx - 4.5, cy + 4.5), 2.3, 2.3)
            path.addEllipse(QPointF(cx + 4.5, cy + 4.5), 2.3, 2.3)
            path.moveTo(cx - 4.5, cy + 4.5)
            path.lineTo(cx + 5.5, cy - 5.5)
            path.moveTo(cx + 4.5, cy + 4.5)
            path.lineTo(cx - 5.5, cy - 5.5)
        elif self._kind == "plus":
            path.moveTo(cx, cy - 7)
            path.lineTo(cx, cy + 7)
            path.moveTo(cx - 7, cy)
            path.lineTo(cx + 7, cy)
        elif self._kind == "clock":
            path.addEllipse(QPointF(cx, cy), 7.5, 7.5)
            path.moveTo(cx, cy)
            path.lineTo(cx, cy - 4.5)          # hour hand, up
            path.moveTo(cx, cy)
            path.lineTo(cx + 4.0, cy - 1.0)     # minute hand, toward 2 o'clock
        elif self._kind == "chevron_down":
            path.moveTo(cx - 5.5, cy - 2.5)
            path.lineTo(cx, cy + 3.5)
            path.lineTo(cx + 5.5, cy - 2.5)
        elif self._kind == "compose":
            path.addRect(cx - 6.5, cy - 1.0, 7.0, 7.0)   # page
            path.moveTo(cx - 3.0, cy + 2.5)
            path.lineTo(cx + 6.5, cy - 7.0)               # pencil stroke
        return path

    def paintEvent(self, event):
        super().paintEvent(event)          # QSS circle background / hover fill
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if not self.isEnabled():
            color = QColor(P.text_muted)
            color.setAlphaF(0.45)
        else:
            active = self.underMouse() or self.isChecked()
            color = QColor(P.text if active else P.text_muted)
        pen = QPen(color, 2.0)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(self._build_path(cx, cy))
        _paint_focus_ring(self, p)
        p.end()


class _MicGlyph(QWidget):
    """Small painted mic-capsule glyph shown in the input bar while
    hold-to-talk is recording — a passive status indicator, not a
    button (no click handling, no hover states), so it deliberately
    doesn't go through IconButton/make_icon_button (rule 2 is about
    buttons specifically). Same QPainterPath vector-line style as
    IconButton's icons for visual consistency, tinted P.accent per the
    voice-input spec (never the muted/text colors IconButton uses)."""

    def __init__(self, size: int = 18, parent=None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self.hide()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        pen = QPen(QColor(P.accent), 1.8)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(QColor(P.accent))
        capsule = QPainterPath()
        capsule.addRoundedRect(QRectF(cx - 3.0, cy - 7.0, 6.0, 10.0), 3.0, 3.0)
        p.drawPath(capsule)
        p.setBrush(Qt.NoBrush)
        arc = QPainterPath()
        arc.moveTo(cx - 5.5, cy - 1.0)
        arc.arcTo(QRectF(cx - 5.5, cy - 5.5, 11.0, 9.0), 180, 180)
        p.drawPath(arc)
        p.drawLine(QPointF(cx, cy + 3.5), QPointF(cx, cy + 7.0))
        p.drawLine(QPointF(cx - 3.0, cy + 7.0), QPointF(cx + 3.0, cy + 7.0))
        p.end()


def pill_metrics(font_px: int, pad_v: int = 12) -> tuple:
    h = _line_h(font_px) + pad_v * 2
    return h, h // 2

# ── EMPTY STATE ──────────────────────────────────────────────────────
class EmptyState(QWidget):
    suggestion_clicked = pyqtSignal(str)

    # Sentence case, proper nouns intact (D1 case rules) — (text, glyph
    # kind) pairs; the glyph is painted by _StarterPillButton below.
    _PROMPTS = [
        ("What's on my screen?", "eye"),
        ("Play Asake on Spotify", "note"),
        ("Remind me in 20 minutes to stretch", "clock"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignVCenter)
        layout.setContentsMargins(16, 36, 16, 28)
        layout.setSpacing(0)

        purpose = QLabel("ask, see, open.")
        purpose.setAlignment(Qt.AlignCenter)
        purpose.setStyleSheet(
            f"color: {P.text_muted}; font: 600 {FS_SMALL}px {_font_stack()};"
        )
        layout.addWidget(purpose)
        layout.addSpacing(22)

        chip_h, chip_r = pill_metrics(FS_CHIP)
        for text, glyph_kind in self._PROMPTS:
            # _StarterPillButton (defined near _FocusableButton, below)
            # paints the glyph itself — text-align/padding here just
            # reserves the room for it (glyph left edge at the pill's
            # original 20px inset, GLYPH_SIZE + GAP before the text).
            btn = _StarterPillButton(text, glyph_kind)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFixedHeight(chip_h)
            btn.setAccessibleName(f"Try: {text}")
            btn.setStyleSheet(
                f"QPushButton {{"
                f"  background: {P.surface};"
                f"  color: {P.text};"
                f"  border: 1px solid {P.input_border};"
                f"  border-radius: {chip_r}px;"
                f"  font: {FS_CHIP}px {_font_stack_medium()};"
                f"  text-align: left;"
                f"  padding: 0 20px 0 "
                f"{20 + _STARTER_GLYPH_SIZE + _STARTER_GLYPH_GAP}px;"
                f"}}"
                f"QPushButton:hover {{"
                f"  background: {P.surface_hover}; border-color: {P.text_muted};"
                f"}}"
                f"QPushButton:pressed {{"
                f"  background: {P.bg}; border-color: {_rgba(P.accent, 110)};"
                f"}}"
            )
            btn.clicked.connect(
                lambda checked=False, t=text: self.suggestion_clicked.emit(t)
            )
            layout.addWidget(btn)
            layout.addSpacing(8)

        layout.addSpacing(22)
        shortcut = QLabel("Ctrl+Shift+S to snip your screen")
        shortcut.setAlignment(Qt.AlignCenter)
        shortcut.setStyleSheet(
            f"color: {P.muted_dim}; font: {FS_SMALL}px {_font_stack()};"
        )
        layout.addWidget(shortcut)

# ── ENTRANCE WRAPPER ─────────────────────────────────────────────────
class _SlideInRow(QWidget):
    """rest_gap is the row's PERMANENT top margin once settled — the
    spacing-rhythm gap above this row (8px same-speaker, 16px speaker
    change, 12px for a non-bubble row like a status line or file card).
    The slide-in entrance animates 12px of EXTRA offset on top of that,
    down to rest_gap, so the gap itself is never mid-animation."""
    def __init__(self, inner: QWidget, rest_gap: int = 12, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.rest_gap = rest_gap
        self._offset = rest_gap + 12
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, self._offset, 0, 0)
        self._layout.setSpacing(0)
        self._layout.addWidget(inner)

    def _get_offset(self): return self._offset
    def _set_offset(self, v):
        self._offset = v
        self._layout.setContentsMargins(0, v, 0, 0)
    offset = pyqtProperty(int, _get_offset, _set_offset)

# ── MESSAGE BUBBLE ────────────────────────────────────────────────────
_BUBBLE_MAX_W = int(PANEL_W * 0.78)

class MessageBubble(QWidget):
    def __init__(self, role: str, text: str, parent=None, streaming: bool = False):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        label = QLabel()
        if streaming:
            # Live text only — no _rich_text (HTML re-parse) per token;
            # finalize_stream() switches to RichText once the full reply
            # is known and the completion pipeline has cleaned it up.
            label.setTextFormat(Qt.PlainText)
            label.setText(text)
        else:
            label.setTextFormat(Qt.RichText)
            label.setText(_rich_text(text))
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        label.setMaximumWidth(_BUBBLE_MAX_W)
        label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self._label = label

        if role == "user":
            label.setStyleSheet(
                f"background: {P.user_bubble}; color: {P.user_text};"
                f"border: 1px solid {P.user_border};"
                f"border-top-left-radius: 16px; border-top-right-radius: 16px;"
                f"border-bottom-left-radius: 16px; border-bottom-right-radius: 4px;"
                f"padding: 12px 16px; font-family: {_font_stack_medium()};"
                f"font-size: {FS_BODY}px;"
            )
            row.addStretch()
            row.addWidget(label)
        else:
            avatar = QLabel()
            avatar.setPixmap(_circular_pixmap(ICON_PATH, 24))
            avatar.setFixedSize(24, 24)
            row.addWidget(avatar, 0, Qt.AlignBottom)
            label.setStyleSheet(
                f"background: {P.surface}; color: {P.text};"
                f"border-top-left-radius: 16px; border-top-right-radius: 16px;"
                f"border-bottom-right-radius: 16px; border-bottom-left-radius: 4px;"
                f"padding: 12px 16px; font-family: {_font_stack_medium()};"
                f"font-size: {FS_BODY}px;"
            )
            row.addWidget(label)
            row.addStretch()

    def append_stream(self, delta: str):
        self._label.setText(self._label.text() + delta)

    def finalize_stream(self, final_text: str):
        self._label.setTextFormat(Qt.RichText)
        self._label.setText(_rich_text(final_text))

class StatusLine(QWidget):
    """Muted, centered, italic — how tool actions appear in the chat. The
    sole source of the dash wrapping — callers pass plain text (baking
    dashes in at the call site double-wraps once StatusLine adds its
    own, the "— — thinking with my backup brain — —" bug)."""
    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        self._label = QLabel(f"— {text} —")
        self._label.setAlignment(Qt.AlignCenter)
        self._label.setWordWrap(True)
        self._label.setStyleSheet(
            f"color: {P.text_muted}; font: italic {FS_CAPTION}px {_font_stack()};"
            f"background: transparent;"
        )
        lay.addStretch(); lay.addWidget(self._label); lay.addStretch()

    def set_text(self, text: str):
        self._label.setText(f"— {text} —")

# ── ASSUMPTION CHIP (P2) ──────────────────────────────────────────────
class AssumptionChip(QWidget):
    """One small line under an assistant bubble that acted on a guess:
    'Assuming: <text> · Change'. States what was assumed — never implies
    the player confirmed it (act-and-disclose, not ask-first)."""
    change_clicked = pyqtSignal()

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(32, 0, 0, 0)   # roughly under the bubble text, past the avatar
        lay.setSpacing(4)

        label = QLabel(f"Assuming: {text} ·")
        label.setStyleSheet(
            f"color: {P.text_muted}; background: transparent; font: {FS_SMALL}px {_font_stack()};"
        )
        lay.addWidget(label)

        self._change_btn = _FocusableButton("Change")
        self._change_btn.setCursor(Qt.PointingHandCursor)
        self._change_btn.setFlat(True)
        self._change_btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: transparent; color: {P.text}; border: none; padding: 0;"
            f"  font: 600 {FS_SMALL}px {_font_stack_medium()};"
            f"}}"
            f"QPushButton:hover {{ color: {P.accent}; }}"
            f"QPushButton:pressed {{ color: {P.accent_pressed}; }}"
        )
        self._change_btn.clicked.connect(self.change_clicked.emit)
        lay.addWidget(self._change_btn)
        lay.addStretch()

# ── CLARIFY PROMPT (minimal form for P2's reminder 'Change' flow;
# extended with tap-to-answer option chips by P4) ───────────────────────
class ClarifyPrompt(QWidget):
    """A short, specific follow-up question. With options, each renders
    as its own tap-to-answer chip plus a trailing 'Type it…' fallback
    (P4); with none, just the 'Type it…' chip that focuses the composer
    with a placeholder hint (the minimal form P2's reminder-time 'Change'
    flow uses)."""
    type_it_clicked = pyqtSignal()
    option_clicked = pyqtSignal(str)

    def __init__(self, question: str, placeholder: str = "",
                 options: list | None = None, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.placeholder = placeholder
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        q_label = QLabel(question)
        q_label.setWordWrap(True)
        q_label.setStyleSheet(
            f"color: {P.text}; background: transparent;"
            f"font: {FS_BODY}px {_font_stack_medium()};"
        )
        lay.addWidget(q_label)

        chip_row = QHBoxLayout()
        chip_row.setSpacing(8)
        chip_h, chip_r = pill_metrics(FS_CHIP)
        chip_qss = (
            f"QPushButton {{"
            f"  background: {P.surface}; color: {P.text};"
            f"  border: 1px solid {P.input_border}; border-radius: {chip_r}px;"
            f"  padding: 0 16px; font: {FS_CHIP}px {_font_stack_medium()};"
            f"}}"
            f"QPushButton:hover {{ background: {P.surface_hover}; border-color: {P.text_muted}; }}"
            f"QPushButton:pressed {{ background: {P.bg}; border-color: {_rgba(P.accent, 110)}; }}"
        )

        self._option_chips = []
        for opt in (options or []):
            chip = _FocusableButton(opt)
            chip.setCursor(Qt.PointingHandCursor)
            chip.setFixedHeight(chip_h)
            chip.setStyleSheet(chip_qss)
            chip.clicked.connect(lambda checked=False, o=opt: self.option_clicked.emit(o))
            chip_row.addWidget(chip)
            self._option_chips.append(chip)

        self._type_chip = _FocusableButton("Type it…")
        self._type_chip.setCursor(Qt.PointingHandCursor)
        self._type_chip.setFixedHeight(chip_h)
        self._type_chip.setStyleSheet(chip_qss)
        self._type_chip.clicked.connect(self.type_it_clicked.emit)
        chip_row.addWidget(self._type_chip)
        chip_row.addStretch()
        lay.addLayout(chip_row)

# FIX B (PICKER NEVER RENDERED, round 2): the pixel budget a _ChoiceRow's
# secondary line actually gets — PANEL_W minus the transcript's own
# margins, this row's own margins/spacing, and the numbered column —
# eliding against the REAL available width (not just PANEL_W) is what
# actually keeps a long install path from widening the fixed-size panel.
_CHOICE_SECONDARY_MAX_W = PANEL_W - 32 - 28 - 20 - 16

# ── CLARIFY CHOICE (structural ambiguous-result picker) ─────────────────
class _ChoiceRow(QWidget):
    """One numbered row inside ClarifyChoice: primary label + optional
    secondary line (artist/channel/path/install location), mouse-
    clickable, highlighted when it's the keyboard-selected row. Never
    independently focusable — ClarifyChoice owns focus/keys for the
    whole picker (same reasoning as ConfirmBar owning its own
    keyPressEvent) so number keys/arrows/Enter/Esc all work from one
    place regardless of which row is highlighted."""
    clicked = pyqtSignal()

    def __init__(self, index: int, label: str, secondary: str = "", parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.PointingHandCursor)
        self._selected = False
        row_h, self._radius = pill_metrics(FS_CHIP, pad_v=10)
        self.setMinimumHeight(row_h if not secondary else row_h + 16)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(10)

        num = QLabel(str(index + 1))
        num.setFixedWidth(16)
        num.setStyleSheet(
            f"color: {P.text_muted}; background: transparent;"
            f"font: 600 {FS_CHIP}px {_font_stack_medium()};"
        )
        lay.addWidget(num)

        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        primary = QLabel(label)
        primary.setStyleSheet(
            f"color: {P.text}; background: transparent;"
            f"font: {FS_CHIP}px {_font_stack_medium()};"
        )
        text_col.addWidget(primary)
        if secondary:
            # FIX B: elide middle, not right — both ends of a path (drive
            # letter, filename) carry information. The row's width is
            # bounded by the panel, never the reverse; full text stays
            # reachable via tooltip.
            fm = QFontMetrics(_px_font(FS_SMALL))
            elided = fm.elidedText(secondary, Qt.ElideMiddle, _CHOICE_SECONDARY_MAX_W)
            sec = QLabel(elided)
            sec.setStyleSheet(
                f"color: {P.text_muted}; background: transparent;"
                f"font: {FS_SMALL}px {_font_stack()};"
            )
            sec.setMaximumWidth(_CHOICE_SECONDARY_MAX_W)
            if elided != secondary:
                sec.setToolTip(secondary)
            text_col.addWidget(sec)
        lay.addLayout(text_col)
        lay.addStretch()

    def set_selected(self, selected: bool):
        if self._selected == selected:
            return
        self._selected = selected
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self._selected:
            p.setBrush(QColor(P.surface_hover))
            p.setPen(QPen(QColor(P.accent), 1))
        else:
            p.setBrush(QColor(P.surface))
            p.setPen(QPen(QColor(P.input_border), 1))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), self._radius, self._radius)
        p.end()
        super().paintEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

class ClarifyChoice(_KeyboardFocusMixin, QWidget):
    """Structural ambiguous-result picker (ClarifyChoice ticket): 2-5
    numbered options, each an optional primary+secondary line. Lives in
    the transcript as a real widget — never printed text — and resolves
    entirely by signal; the UI thread never blocks and there is no modal
    event loop. Keyboard-first per PRODUCT.md: number keys select
    IMMEDIATELY (no separate confirm step), arrows navigate, Enter
    confirms the highlighted row, Esc dismisses; mouse click on a row
    also selects immediately. Focus ring via the existing
    _KeyboardFocusMixin, same as every other custom-painted control.

    OPTIONS COME FROM THE CALLER'S CANDIDATE DATA ONLY: this widget takes
    a plain list of {"label","secondary"} dicts and never invents,
    reorders, or edits what it's given — the model has no channel into
    this widget at all, by construction.

    FIX D: a trailing "Something else — type it" row is always appended
    (never counted in the 2-5 assert below — it's not a candidate, it's
    the escape hatch when none of the real candidates are right).
    Selecting it emits type_requested instead of chosen; the caller
    treats the player's next typed message as the corrected request,
    same as a real pick — see _on_clarify_choice_type_it."""
    chosen = pyqtSignal(int)      # index into the options list passed in
    dismissed = pyqtSignal()
    type_requested = pyqtSignal()

    def __init__(self, prompt: str, options: list, parent=None):
        super().__init__(parent)
        assert 2 <= len(options) <= 5, "ClarifyChoice needs 2-5 options"
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.StrongFocus)
        self._rows = []
        self._selected_index = 0
        self._resolved = False
        self._type_it_index = len(options)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(8)

        q_label = QLabel(prompt)
        q_label.setWordWrap(True)
        q_label.setStyleSheet(
            f"color: {P.text}; background: transparent;"
            f"font: {FS_BODY}px {_font_stack_medium()};"
        )
        lay.addWidget(q_label)

        for i, opt in enumerate(options):
            row = _ChoiceRow(i, opt["label"], opt.get("secondary", ""))
            row.clicked.connect(lambda checked=False, idx=i: self._resolve(idx))
            lay.addWidget(row)
            self._rows.append(row)
        type_row = _ChoiceRow(self._type_it_index, "Something else — type it")
        type_row.clicked.connect(lambda checked=False: self._resolve(self._type_it_index))
        lay.addWidget(type_row)
        self._rows.append(type_row)
        self._rows[0].set_selected(True)

    def _resolve(self, index: int):
        if self._resolved:
            return
        self._resolved = True
        self.setEnabled(False)
        if index == self._type_it_index:
            self.type_requested.emit()
        else:
            self.chosen.emit(index)

    def _dismiss(self):
        if self._resolved:
            return
        self._resolved = True
        self.setEnabled(False)
        self.dismissed.emit()

    def _move_selection(self, delta: int):
        self._rows[self._selected_index].set_selected(False)
        self._selected_index = (self._selected_index + delta) % len(self._rows)
        self._rows[self._selected_index].set_selected(True)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_Escape:
            self._dismiss()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self._resolve(self._selected_index)
            return
        if key == Qt.Key_Down:
            self._move_selection(1)
            return
        if key == Qt.Key_Up:
            self._move_selection(-1)
            return
        if Qt.Key_1 <= key <= Qt.Key_5:
            idx = key - Qt.Key_1
            if idx < len(self._rows):
                self._resolve(idx)
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        _paint_focus_ring(self, p, radius=10)
        p.end()

# ── UNDO TOAST (P2) ───────────────────────────────────────────────────
class UndoToast(QWidget):
    """In-panel toast (never an OS notification) offering to reverse a
    just-completed reversible action, shown above the input bar for 6s.
    Custom-painted pill background — fades via GEOMETRY (its own
    revealed_height property, animated by the caller), never
    QGraphicsOpacityEffect (rule 1: no opacity effects on a widget with
    a custom paintEvent) — a collapsed height hides text/button alike,
    where an alpha-only fade would leave the child label/button opaque."""
    undo_clicked = pyqtSignal()

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        h, r = pill_metrics(FS_SMALL, pad_v=8)
        self._natural_h = h
        self._radius = r
        self.setMaximumHeight(0)
        self.setMinimumHeight(0)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 0, 8, 0)
        lay.setSpacing(10)

        self._label = QLabel(f"{text} ·")
        self._label.setStyleSheet(
            f"color: {P.text}; background: transparent; font: {FS_SMALL}px {_font_stack()};"
        )
        lay.addWidget(self._label)
        lay.addStretch()

        self._undo_btn = _FocusableButton("Undo")
        self._undo_btn.setCursor(Qt.PointingHandCursor)
        self._undo_btn.setFlat(True)
        self._undo_btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: transparent; color: {P.accent}; border: none; padding: 0 8px;"
            f"  font: 600 {FS_SMALL}px {_font_stack_medium()};"
            f"}}"
            f"QPushButton:hover {{ color: {P.accent_hover}; }}"
            f"QPushButton:pressed {{ color: {P.accent_pressed}; }}"
        )
        self._undo_btn.clicked.connect(self.undo_clicked.emit)
        lay.addWidget(self._undo_btn)

    def set_text(self, text: str):
        self._label.setText(text)

    def hide_undo_button(self):
        self._undo_btn.hide()

    def natural_height(self) -> int:
        return self._natural_h

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(P.surface))
        p.setPen(QPen(QColor(P.input_border), 1))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), self._radius, self._radius)
        p.end()

    def _get_revealed_height(self): return self.maximumHeight()
    def _set_revealed_height(self, v):
        v = max(0, v)
        self.setMinimumHeight(min(v, self._natural_h))
        self.setMaximumHeight(v)
    revealed_height = pyqtProperty(int, _get_revealed_height, _set_revealed_height)

# ── CONFIRM BAR (P3 — irreversible actions) ──────────────────────────
class ConfirmBar(QWidget):
    """Inline in chat, never a modal: restates the SPECIFIC action, with
    Cancel (left, neutral) and the verb button (right, danger styling —
    P.accent_pressed family, never plain gold, so it never reads as an
    ordinary 'proceed' button) spatially separated so a careless click
    can't land on the destructive one. Enter/Esc both resolve to Cancel,
    the safe default; clicking elsewhere does nothing destructive since
    only the verb button itself is wired to actually proceed."""
    confirmed = pyqtSignal()
    cancelled = pyqtSignal()

    def __init__(self, restate: str, verb_label: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.StrongFocus)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        label = QLabel(restate)
        label.setWordWrap(True)
        label.setStyleSheet(
            f"color: {P.text}; background: transparent;"
            f"font: {FS_BODY}px {_font_stack_medium()};"
        )
        lay.addWidget(label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)
        btn_h, btn_r = pill_metrics(FS_CHIP)

        self._cancel_btn = _FocusableButton("Cancel")
        self._cancel_btn.setCursor(Qt.PointingHandCursor)
        self._cancel_btn.setFixedHeight(btn_h)
        self._cancel_btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: {P.surface}; color: {P.text};"
            f"  border: 1px solid {P.input_border}; border-radius: {btn_r}px;"
            f"  padding: 0 20px; font: {FS_CHIP}px {_font_stack_medium()};"
            f"}}"
            f"QPushButton:hover {{ background: {P.surface_hover}; border-color: {P.text_muted}; }}"
        )
        self._cancel_btn.clicked.connect(self.cancelled.emit)
        btn_row.addWidget(self._cancel_btn)

        btn_row.addSpacing(24)   # spatial separation — never adjacent

        self._verb_btn = _FocusableButton(verb_label)
        self._verb_btn.setCursor(Qt.PointingHandCursor)
        self._verb_btn.setFixedHeight(btn_h)
        self._verb_btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: {P.accent_pressed}; color: {P.text}; border: none;"
            f"  border-radius: {btn_r}px; padding: 0 20px;"
            f"  font: 600 {FS_CHIP}px {_font_stack_medium()};"
            f"}}"
            f"QPushButton:hover {{ background: {_rgba(P.accent_pressed, 220)}; }}"
            f"QPushButton:pressed {{ background: {P.danger}; }}"
        )
        self._verb_btn.clicked.connect(self.confirmed.emit)
        btn_row.addWidget(self._verb_btn)
        btn_row.addStretch()
        lay.addLayout(btn_row)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter):
            self.cancelled.emit()
            return
        super().keyPressEvent(event)

# ── INTERRUPTED META (F0 — Stop button) ──────────────────────────────
class InterruptedMeta(QWidget):
    """Muted '· stopped' note plus a Regenerate action, shown under a
    bubble whose generation was cut short by the Stop button."""
    regenerate_clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(32, 0, 0, 0)
        lay.setSpacing(6)

        label = QLabel("· stopped")
        label.setStyleSheet(
            f"color: {P.text_muted}; background: transparent; font: {FS_SMALL}px {_font_stack()};"
        )
        lay.addWidget(label)

        self._regen_btn = _FocusableButton("Regenerate")
        self._regen_btn.setCursor(Qt.PointingHandCursor)
        self._regen_btn.setFlat(True)
        self._regen_btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: transparent; color: {P.text}; border: none; padding: 0;"
            f"  font: 600 {FS_SMALL}px {_font_stack_medium()};"
            f"}}"
            f"QPushButton:hover {{ color: {P.accent}; }}"
            f"QPushButton:pressed {{ color: {P.accent_pressed}; }}"
        )
        self._regen_btn.clicked.connect(self.regenerate_clicked.emit)
        lay.addWidget(self._regen_btn)
        lay.addStretch()

# ── FILE CARD ─────────────────────────────────────────────────────────

def _fmt_file_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"

class _FileGlyph(QWidget):
    """Small painted document glyph — a folded-corner page, colored blue
    for Word docs and neutral gray for everything else. Same QPainterPath
    approach as IconButton: crisper than a font glyph at this size."""

    def __init__(self, ext: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._ext = ext

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        fold = 8.0
        margin = 3.0
        color = QColor(P.doc_blue if self._ext in ("docx", "doc") else P.text_muted)

        body = QPainterPath()
        body.moveTo(margin, margin)
        body.lineTo(w - margin - fold, margin)
        body.lineTo(w - margin, margin + fold)
        body.lineTo(w - margin, h - margin)
        body.lineTo(margin, h - margin)
        body.closeSubpath()
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawPath(body)

        fold_path = QPainterPath()
        fold_path.moveTo(w - margin - fold, margin)
        fold_path.lineTo(w - margin, margin + fold)
        fold_path.lineTo(w - margin - fold, margin + fold)
        fold_path.closeSubpath()
        p.setBrush(QColor(P.bg))
        p.drawPath(fold_path)

        pen = QPen(QColor(P.bg), 1.3)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        for i in range(3):
            y = h / 2.0 + i * 4.5 - 3.0
            p.drawLine(QPointF(margin + 4, y), QPointF(w - margin - 4, y))
        p.end()

class FileCard(QFrame):
    """Rounded row shown in chat for a created or attached file: glyph,
    name + type/size, and an Open pill. Clicking anywhere on the card (or
    the pill) opens the file with the OS default handler."""

    def __init__(self, filepath: str, parent=None):
        super().__init__(parent)
        self._path = filepath
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(f"Open {os.path.basename(filepath)}")

        name = os.path.basename(filepath)
        ext = os.path.splitext(filepath)[1].lower().lstrip(".") or "file"
        try:
            size_str = _fmt_file_size(os.path.getsize(filepath))
        except OSError:
            size_str = "—"

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(12)

        glyph = _FileGlyph(ext)
        glyph.setFixedSize(30, 34)
        row.addWidget(glyph, 0, Qt.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        name_lbl = QLabel(name)
        name_lbl.setStyleSheet(
            f"color: {P.text}; font: {FS_CHIP}px {_font_stack_medium()}; background: transparent;")
        meta_lbl = QLabel(f"{ext.upper()}  ·  {size_str}")
        meta_lbl.setStyleSheet(
            f"color: {P.text_muted}; font: {FS_CAPTION}px {_font_stack()}; background: transparent;")
        text_col.addWidget(name_lbl)
        text_col.addWidget(meta_lbl)
        row.addLayout(text_col, 1)

        open_h, open_r = pill_metrics(FS_CAPTION, pad_v=7)
        open_btn = _FocusableButton("Open")
        open_btn.setCursor(Qt.PointingHandCursor)
        open_btn.setFixedHeight(open_h)
        open_btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: {P.surface_hover}; color: {P.text};"
            f"  border: 1px solid {P.input_border}; border-radius: {open_r}px;"
            f"  padding: 0 14px; font: {FS_CAPTION}px {_font_stack_medium()};"
            f"}}"
            f"QPushButton:hover {{"
            f"  background: {P.user_bubble}; border-color: {_rgba(P.accent, 110)};"
            f"}}"
            f"QPushButton:pressed {{"
            f"  background: {P.bg}; border-color: {P.accent};"
            f"}}"
            f"QPushButton:disabled {{"
            f"  background: {P.surface}; color: {P.text_muted}; border-color: {P.border};"
            f"}}"
        )
        open_btn.clicked.connect(self._open)
        row.addWidget(open_btn, 0, Qt.AlignVCenter)

        self._set_border(P.input_border)

    def _set_border(self, color: str):
        self.setStyleSheet(
            f"FileCard {{ background: {P.surface}; border: 1px solid {color}; border-radius: 12px; }}")

    def enterEvent(self, e):
        self._set_border(P.text_muted)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._set_border(P.input_border)
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._open()
        super().mousePressEvent(e)

    def _open(self):
        before = _snapshot_state()
        try:
            if hasattr(os, "startfile"):
                os.startfile(self._path)
        except Exception as exc:
            print(f"[Kogane] FileCard could not open {self._path!r}: {exc}", flush=True)
            return
        # LAUNCH VERIFICATION (second-layer proof, see _snapshot_state):
        # os.startfile not raising only means the OS accepted the request,
        # never that a window actually appeared. self.window() is the
        # KoganeWindow this card is rowed into.
        win = self.window()
        if hasattr(win, "_start_launch_verification"):
            win._start_launch_verification("file", None, None, before)

# ── TYPING INDICATOR ─────────────────────────────────────────────────
class StarTypingIndicator(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(46, 16)
        self._phase = 0.0
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def start(self):
        self._clock.start(); self._timer.start(); self.show()

    def stop(self):
        self._timer.stop(); self.hide()

    def _tick(self):
        self._phase = self._clock.elapsed() / 1000.0
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cy = self.height() / 2.0
        for i in range(3):
            cx = 9 + i * 15
            t = (self._phase * 1.5 - i * 0.3) % 1.0
            op = 0.25 + 0.75 * 0.5 * (1.0 - math.cos(2.0 * math.pi * t))
            color = QColor(P.accent)
            color.setAlphaF(op)
            p.setBrush(color); p.setPen(Qt.NoPen)
            p.drawPath(_StarParticle.star_path(cx, cy, 4.5, 0.0))
        p.end()

class TypingBubble(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        avatar = QLabel()
        avatar.setPixmap(_circular_pixmap(ICON_PATH, 24))
        avatar.setFixedSize(24, 24)
        row.addWidget(avatar, 0, Qt.AlignBottom)
        bubble = QFrame()
        bubble.setStyleSheet(
            f"background: {P.surface};"
            f"border-top-left-radius: 16px; border-top-right-radius: 16px;"
            f"border-bottom-right-radius: 16px; border-bottom-left-radius: 4px;"
        )
        b_l = QHBoxLayout(bubble)
        b_l.setContentsMargins(16, 12, 16, 12)   # matches MessageBubble's padding exactly
        self._stars = StarTypingIndicator()
        b_l.addWidget(self._stars)
        row.addWidget(bubble)
        row.addStretch()

    def start(self): self._stars.start()
    def stop(self):  self._stars.stop()

def _lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    return QColor(
        round(c1.red()   + (c2.red()   - c1.red())   * t),
        round(c1.green() + (c2.green() - c1.green()) * t),
        round(c1.blue()  + (c2.blue()  - c1.blue())  * t),
    )

# ── SEND BUTTON (painted arrow — no font glyph) ──────────────────────
_SEND_BTN_ANIM_MS = 120   # no DUR_MICRO/D4 duration table exists in this file yet

class SendButton(_KeyboardFocusMixin, QPushButton):
    """42px circle, gold when there's something to send. Paints a crisp
    arrow with QPainterPath instead of the "↑" glyph (font glyphs sit
    off-center and look thin). While Kogane is thinking (and not
    cancellable) it paints a pulsing star instead — a busy indicator, not
    a stop control. While a cancellable turn is streaming (F0), it paints
    a square instead and the click IS a stop request — same 42px
    footprint, no new assets, just a different glyph painted by the same
    paintEvent.

    The idle grey<->gold fill eases over _SEND_BTN_ANIM_MS (see
    set_has_content) instead of snapping — hover/pressed stay native QSS
    (instant, D3) and the F0 stop-mode swap stays instant too (a mode
    switch, not a state ease — see set_stoppable)."""

    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(SEND_BTN, SEND_BTN)
        self.setAccessibleName("Send message")
        self.setStyleSheet(
            f"QPushButton {{"
            f"  background: transparent;"   # idle/disabled fill is hand-painted (_bg_color)
            f"  border-radius: {SEND_BTN // 2}px; border: none;"
            f"}}"
            f"QPushButton:hover {{ background: {P.accent_hover}; }}"
            f"QPushButton:pressed {{ background: {P.accent_pressed}; }}"
            f"QPushButton:disabled {{ background: transparent; }}"
        )
        self._thinking = False
        self._stoppable = False
        self._has_content = False
        self._progress = 0.0   # 0 = grey (P.surface/P.muted_dim), 1 = gold (P.accent/P.accent_text)
        self._bg_color = QColor(P.surface)       # starts empty -> starts disabled/grey
        self._glyph_color = QColor(P.muted_dim)
        self._bg_anim = QVariantAnimation(self)
        self._bg_anim.setDuration(_SEND_BTN_ANIM_MS)
        self._bg_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._bg_anim.valueChanged.connect(self._on_bg_progress)
        self._clock = QElapsedTimer()
        self._pulse = QTimer(self)
        self._pulse.setInterval(16)
        self._pulse.timeout.connect(self.update)

    def _on_bg_progress(self, t: float):
        self._progress = t
        self._bg_color = _lerp_color(QColor(P.surface), QColor(P.accent), t)
        self._glyph_color = _lerp_color(QColor(P.muted_dim), QColor(P.accent_text), t)
        self.update()

    def set_has_content(self, has_content: bool):
        """Eases grey<->gold on an emptiness FLIP only — _update_send_enabled
        calls this every time it runs (far more often than emptiness
        actually changes), so a same-value call is a no-op, never a
        re-triggered animation. Flips direction cleanly mid-flight: starts
        from wherever _progress currently sits, not from whichever end
        the animation was originally headed toward."""
        if has_content == self._has_content:
            return
        self._has_content = has_content
        self._bg_anim.stop()
        self._bg_anim.setStartValue(self._progress)
        self._bg_anim.setEndValue(1.0 if has_content else 0.0)
        self._bg_anim.start()

    def set_thinking(self, on: bool):
        self._thinking = on
        if on and not self._stoppable:
            self._clock.start()
            self._pulse.start()
        else:
            self._pulse.stop()
        self.update()

    def set_stoppable(self, on: bool):
        self._stoppable = on
        self.setAccessibleName("Stop generating" if on else "Send message")
        self._pulse.stop()   # the square is static — no pulse animation
        if on:
            # Instant, not eased — a mode switch (Send -> Stop), not the
            # composer's empty<->non-empty state. _has_content=True keeps
            # set_has_content's change-guard correct once stoppable ends
            # (it'll then see the real, possibly-still-empty content and
            # animate/snap back to grey correctly instead of staying gold).
            self._bg_anim.stop()
            self._has_content = True
            self._progress = 1.0
            self._bg_color = QColor(P.accent)
            self._glyph_color = QColor(P.accent_text)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)   # QSS: hover/pressed paint their own instant color (D3, unchanged)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if not (self.isEnabled() and (self.underMouse() or self.isDown())):
            # Idle or disabled base fill — animated (_bg_color, see
            # set_has_content). Hover/pressed already painted their own
            # opaque color above; this only fills what QSS left
            # transparent otherwise.
            p.setPen(Qt.NoPen)
            p.setBrush(self._bg_color)
            p.drawEllipse(QRectF(0, 0, self.width(), self.height()))
        if self._stoppable:
            color = QColor(P.accent_text)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            side = 9.0
            p.drawRoundedRect(QRectF(cx - side / 2.0, cy - side / 2.0, side, side), 2.0, 2.0)
        elif self._thinking:
            t = (self._clock.elapsed() / 1000.0 * 1.4) % 1.0
            op = 0.35 + 0.65 * 0.5 * (1.0 - math.cos(2.0 * math.pi * t))
            color = QColor(P.text_muted)
            color.setAlphaF(op)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawPath(_StarParticle.star_path(cx, cy, 7.0,
                                               self._clock.elapsed() / 25.0))
        else:
            pen = QPen(self._glyph_color, 2.5)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            path = QPainterPath()
            path.moveTo(cx, cy + 6)          # shaft bottom
            path.lineTo(cx, cy - 6)          # shaft top
            path.moveTo(cx - 5.5, cy - 0.5)  # chevron left
            path.lineTo(cx, cy - 6)
            path.lineTo(cx + 5.5, cy - 0.5)  # chevron right
            p.drawPath(path)
        _paint_focus_ring(self, p)
        p.end()

class _FocusableButton(_KeyboardFocusMixin, QPushButton):
    """Reusable plain QPushButton (pill or circular — _paint_focus_ring's
    default radius traces either correctly) with the keyboard-only focus
    ring on top of ordinary QSS idle/hover/pressed/disabled styling.
    Used wherever a button doesn't already paint its own glyph
    (IconButton/SendButton extend the mixin directly instead, since they
    need the ring drawn alongside their own custom painting)."""
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        _paint_focus_ring(self, p)
        p.end()

# ── EMPTY-STATE STARTER PILL GLYPHS ─────────────────────────────────────
# Painted vector glyphs (QPainterPath, stroke-only) for EmptyState's
# starter-prompt pills — same convention as IconButton above, no emoji,
# no image assets.
_STARTER_GLYPH_SIZE = 16
_STARTER_GLYPH_GAP = 8

def _starter_glyph_path(kind: str, cx: float, cy: float) -> QPainterPath:
    path = QPainterPath()
    if kind == "eye":
        path.addEllipse(QPointF(cx, cy), 6.0, 3.4)
        path.addEllipse(QPointF(cx, cy), 1.5, 1.5)
    elif kind == "note":
        path.addEllipse(QPointF(cx - 3.6, cy + 3.2), 1.7, 1.7)
        path.addEllipse(QPointF(cx + 2.6, cy + 2.2), 1.7, 1.7)
        path.moveTo(cx - 1.9, cy + 3.2)
        path.lineTo(cx - 1.9, cy - 4.6)
        path.lineTo(cx + 4.3, cy - 5.6)
        path.lineTo(cx + 4.3, cy + 2.2)
    elif kind == "clock":
        path.addEllipse(QPointF(cx, cy), 6.5, 6.5)
        path.moveTo(cx, cy)
        path.lineTo(cx, cy - 3.6)
        path.moveTo(cx, cy)
        path.lineTo(cx + 3.3, cy - 0.7)
    return path

class _StarterPillButton(_FocusableButton):
    """A starter-prompt pill in EmptyState: the same QSS pill chrome as
    any other pill, plus a small painted glyph at its left. The glyph is
    purely decorative — the whole pill (this button) is the one
    clickable target, not the glyph on its own."""
    def __init__(self, text: str, glyph_kind: str, parent=None):
        super().__init__(text, parent)
        self._glyph_kind = glyph_kind

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx = 20 + _STARTER_GLYPH_SIZE / 2.0
        # Vertically centered on the button's own height: Qt centers the
        # QSS-rendered text there too (padding is symmetric top/bottom),
        # so this IS the text's own vertical center, not a separate guess.
        cy = self.height() / 2.0
        pen = QPen(QColor(P.text_muted), 1.5)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(_starter_glyph_path(self._glyph_kind, cx, cy))
        p.end()

class _HistoryRow(_KeyboardFocusMixin, QFrame):
    """A history entry: mouse click OR keyboard (Tab to focus, Enter/
    Return/Space to activate) opens the conversation — same action,
    both input paths, per PRODUCT.md's keyboard-first requirement. Not
    a QPushButton (the row has its own multi-line layout + a nested
    delete button) so activation and the focus ring are hand-rolled."""
    activated = pyqtSignal()

    def __init__(self, radius: int, parent=None):
        super().__init__(parent)
        self._radius = radius
        self.setFocusPolicy(Qt.StrongFocus)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.activated.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.activated.emit()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        _paint_focus_ring(self, p, radius=self._radius + _FOCUS_RING_OFFSET)
        p.end()

class _FocusableTextEdit(_KeyboardFocusMixin, QTextEdit):
    """The message input: keeps its existing subtle border-to-accent cue
    on ANY focus (mouse or keyboard — useful, minimal, not what "no ring
    on click" is about), and ADDS the bold outset ring on top, but only
    for keyboard focus, matching every other control."""
    def __init__(self, radius: int, parent=None):
        super().__init__(parent)
        self._radius = radius

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        _paint_focus_ring(self, p, radius=self._radius + _FOCUS_RING_OFFSET)
        p.end()


# ── PANEL FRAME (Escape fallback) ────────────────────────────────────
class _PanelFrame(QFrame):
    escape_pressed = pyqtSignal()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.escape_pressed.emit()
            return
        super().keyPressEvent(e)

# ── SPEECH BUBBLE (proactive, extracts from the icon) ────────────────
BUBBLE_MAX_W        = 260
BUBBLE_PAD_H        = 14
BUBBLE_PAD_V        = 12
BUBBLE_RADIUS       = 14
BUBBLE_SPEAK_RADIUS = 4     # corner nearest the icon — the "speaker corner"
BUBBLE_TAIL_W       = 14
BUBBLE_TAIL_H       = 9
BUBBLE_GAP_ABOVE    = 12    # rest distance above the icon, px
BUBBLE_EXTRACT_MS   = 320
BUBBLE_RETRACT_MS   = 220
BUBBLE_AUTO_MS      = 10_000

class KoganeSpeechBubble(QWidget):
    """A proactive bubble that visually 'extracts' from the floating icon:
    spawns tiny at the icon's center, grows/slides to rest above it with a
    springy OutBack pop, then retracts the same way on dismiss. Geometry +
    windowOpacity only — no QGraphicsEffects, same rule as the panel."""

    clicked   = pyqtSignal()
    dismissed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.PointingHandCursor)

        self._flip = False
        self._retracting = False
        self._icon_center = QPoint(0, 0)
        self._anim = None

        self._label = QLabel(self)
        self._label.setTextFormat(Qt.RichText)
        self._label.setWordWrap(True)
        self._label.setMaximumWidth(BUBBLE_MAX_W - 2 * BUBBLE_PAD_H)
        self._label.setAttribute(Qt.WA_TransparentForMouseEvents)

        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.timeout.connect(self.retract)

    # ── layout / style ────────────────────────────────────────────────
    def _apply_style(self):
        if not self._flip:
            radii = (f"border-top-left-radius:{BUBBLE_RADIUS}px; "
                     f"border-top-right-radius:{BUBBLE_RADIUS}px; "
                     f"border-bottom-left-radius:{BUBBLE_RADIUS}px; "
                     f"border-bottom-right-radius:{BUBBLE_SPEAK_RADIUS}px;")
        else:
            radii = (f"border-top-left-radius:{BUBBLE_RADIUS}px; "
                     f"border-top-right-radius:{BUBBLE_RADIUS}px; "
                     f"border-bottom-left-radius:{BUBBLE_SPEAK_RADIUS}px; "
                     f"border-bottom-right-radius:{BUBBLE_RADIUS}px;")
        self._label.setStyleSheet(
            f"background: {P.surface}; color: {P.text};"
            f"border: 1px solid {P.input_border}; {radii}"
            f"padding: {BUBBLE_PAD_V}px {BUBBLE_PAD_H}px;"
            f"font: {FS_CHIP}px {_font_stack_medium()};"
        )

    def _set_content(self, text: str, flip: bool):
        self._flip = flip
        self._apply_style()
        self._label.setText(_rich_text(text))
        self._label.adjustSize()
        self._label.move(0, 0)
        w, h = self._label.width(), self._label.height()
        self.setFixedSize(w, h + BUBBLE_TAIL_H)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        lh = self._label.height()
        w = self.width()
        tail = QPainterPath()
        if not self._flip:
            x0 = w - BUBBLE_SPEAK_RADIUS - BUBBLE_TAIL_W - 2
            tail.moveTo(x0, lh - 1)
            tail.lineTo(x0 + BUBBLE_TAIL_W, lh - 1)
            tail.lineTo(x0 + BUBBLE_TAIL_W * 0.35, lh - 1 + BUBBLE_TAIL_H)
        else:
            x0 = BUBBLE_SPEAK_RADIUS + 2
            tail.moveTo(x0, lh - 1)
            tail.lineTo(x0 + BUBBLE_TAIL_W, lh - 1)
            tail.lineTo(x0 + BUBBLE_TAIL_W * 0.65, lh - 1 + BUBBLE_TAIL_H)
        tail.closeSubpath()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(P.surface))
        p.drawPath(tail)
        p.end()

    # ── geometry helpers ──────────────────────────────────────────────
    def _rest_rect(self, icon_geo: QRect, screen: QRect, w: int, h: int):
        pad = (WIDGET_SIZE - ICON_SIZE) // 2
        anchor_right = icon_geo.right() - pad
        anchor_left  = icon_geo.left()  + pad
        anchor_top   = icon_geo.top()   + pad

        flip = (anchor_right - w) < screen.left()
        x = anchor_left if flip else anchor_right - w
        y = anchor_top - BUBBLE_GAP_ABOVE - h
        x = max(screen.left(), min(x, screen.right() - w))
        y = max(screen.top(),  min(y, screen.bottom() - h))
        return flip, QRect(x, y, w, h)

    # ── show / dismiss ────────────────────────────────────────────────
    def show_extracted(self, text: str, icon):
        screen = QApplication.primaryScreen().availableGeometry()
        icon_geo = icon.geometry()
        self._icon_center = icon_geo.center()

        # Measure at flip=False first to get natural size, then decide the
        # real corner treatment from where it'll actually land on-screen.
        self._set_content(text, flip=False)
        flip, final_rect = self._rest_rect(icon_geo, screen, self.width(), self.height())
        if flip != self._flip:
            self._set_content(text, flip=flip)
            flip, final_rect = self._rest_rect(icon_geo, screen, self.width(), self.height())

        start_w = max(1, round(final_rect.width() * 0.2))
        start_h = max(1, round(final_rect.height() * 0.2))
        start_rect = QRect(self._icon_center.x() - start_w // 2,
                            self._icon_center.y() - start_h // 2,
                            start_w, start_h)

        self.setWindowOpacity(0.0)
        self.setGeometry(start_rect)
        self.show()
        self.raise_()

        icon.bounce()
        if hasattr(icon, "emit_stars"):
            icon.emit_stars(random.randint(5, 6))

        geo_anim = QPropertyAnimation(self, b"geometry")
        geo_anim.setStartValue(start_rect)
        geo_anim.setEndValue(final_rect)
        geo_anim.setDuration(BUBBLE_EXTRACT_MS)
        geo_anim.setEasingCurve(QEasingCurve.OutBack)

        fade_anim = QPropertyAnimation(self, b"windowOpacity")
        fade_anim.setStartValue(0.0)
        fade_anim.setEndValue(1.0)
        fade_anim.setDuration(BUBBLE_EXTRACT_MS)
        fade_anim.setEasingCurve(QEasingCurve.OutCubic)

        group = QParallelAnimationGroup(self)
        group.addAnimation(geo_anim)
        group.addAnimation(fade_anim)
        group.start()
        self._anim = group

        self._auto_timer.start(BUBBLE_AUTO_MS)

    def retract(self):
        if self._retracting:
            return
        self._retracting = True
        self._auto_timer.stop()

        start_rect = self.geometry()
        end_w = max(1, round(start_rect.width() * 0.2))
        end_h = max(1, round(start_rect.height() * 0.2))
        end_rect = QRect(self._icon_center.x() - end_w // 2,
                          self._icon_center.y() - end_h // 2,
                          end_w, end_h)

        geo_anim = QPropertyAnimation(self, b"geometry")
        geo_anim.setStartValue(start_rect)
        geo_anim.setEndValue(end_rect)
        geo_anim.setDuration(BUBBLE_RETRACT_MS)
        geo_anim.setEasingCurve(QEasingCurve.InCubic)

        fade_anim = QPropertyAnimation(self, b"windowOpacity")
        fade_anim.setStartValue(self.windowOpacity())
        fade_anim.setEndValue(0.0)
        fade_anim.setDuration(BUBBLE_RETRACT_MS)
        fade_anim.setEasingCurve(QEasingCurve.InCubic)

        group = QParallelAnimationGroup(self)
        group.addAnimation(geo_anim)
        group.addAnimation(fade_anim)
        group.finished.connect(self._finish_retract)
        group.start()
        self._anim = group

    def _finish_retract(self):
        self.hide()
        self.dismissed.emit()
        self.deleteLater()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and not self._retracting:
            self.clicked.emit()
            self.retract()
        super().mousePressEvent(e)

# ── MAIN WINDOW ───────────────────────────────────────────────────────
class KoganeWindow(QWidget):
    _trigger_snip_sig  = pyqtSignal()
    _trigger_voice_sig = pyqtSignal()
    _toggle_sig       = pyqtSignal()
    _new_conv_sig     = pyqtSignal()
    _history_sig      = pyqtSignal()
    _quit_sig         = pyqtSignal()

    _DEFAULT_BOB_SPEED  = kogane_animation.BOB_SPEED
    _THINKING_BOB_SPEED = kogane_animation.BOB_SPEED * 1.8

    _MAX_INPUT = 4000

    def __init__(self):
        super().__init__()
        self._chat_open       = False
        self._locked          = False
        self._last_vision_b64 = None
        self._vision_turn_count = 0   # user turns since the held capture; see _VISION_EXPIRY_TURNS
        self._last_bubble_role: str | None = None   # spacing rhythm: same-speaker vs speaker-change gap
        self._attachment: dict | None = None
        self._pending_reminder_change: dict | None = None  # {"rid","message"} awaiting a typed time (P2 Change flow)
        self._active_confirm_bar = None   # the currently-shown ConfirmBar, if any (P3)
        self._active_clarify_choice = None  # the currently-shown ClarifyChoice, if any
        self._current_cancel_flag = None   # threading.Event for the in-flight turn, if cancellable (F0)
        self._last_dispatched_text = None   # the player's own last message, for Regenerate (F0)

        self._thread: QThread | None      = None
        self._worker: GroqWorker | None   = None
        self._title_jobs: list            = []   # keeps background title threads alive
        self._summary_jobs: list          = []   # keeps background summary threads alive
        self._launch_verify_jobs: list    = []   # keeps background LaunchVerifier threads alive
        self._voice_jobs: list            = []   # keeps background transcription threads alive
        self._panel_anim: QParallelAnimationGroup | None = None
        self._send_btn_base_geo: QRect | None = None
        self._send_scale_anim: QPropertyAnimation | None = None

        # VOICE (hold-to-talk): _voice_recorder is only non-None while a
        # capture is actually in flight (start..stop bracket it). The
        # release-poll timer only runs during that same window — it's
        # OS key-state polling (GetAsyncKeyState), never a global hook,
        # so it costs nothing the rest of the time (rule 6).
        self._voice_recording: bool = False
        self._voice_recorder: "_VoiceRecorder | None" = None
        self._voice_session_id: int = 0   # see _on_trigger_voice / _voice_autostop_fire
        self._voice_poll_timer = QTimer(self)
        self._voice_poll_timer.setInterval(50)
        self._voice_poll_timer.timeout.connect(self._voice_poll_release)

        self._active_bubble: KoganeSpeechBubble | None = None
        self._bubble_queue: list = []   # [(message, conv_id), ...], max BUBBLE_MAX_QUEUE
        self._BUBBLE_MAX_QUEUE = 3

        self._stream_bubble: MessageBubble | None = None  # live in-progress AI bubble
        self._stream_row: QWidget | None = None

        # Perceived-latency telemetry (see _log_turn_telemetry): reset on
        # every _on_send, filled in as the turn progresses, printed once
        # the turn completes. _turn_active scopes logging to sends only —
        # _on_error is also reachable from the (unrelated) screen-snip
        # flow, which must never print stale/nonsensical send timing.
        self._turn_t0: float = 0.0
        self._turn_active: bool = False
        self._turn_indicator_ms: float | None = None
        self._turn_first_token_ms: float | None = None

        # STATUS-LINE QUIETING: the most recent PROCESS status text this
        # turn (terminal-only unless the slow-turn exception fires), and
        # the single in-panel row it's shown in, if any — replaced in
        # place, never stacked, cleared when the reply lands.
        self._last_process_text: str | None = None
        self._process_status_row: QWidget | None = None
        self._process_status_widget: "StatusLine | None" = None

        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_NoSystemBackground)

        self._build_ui()
        self._connect_signals()

        self.setFixedSize(PANEL_W, PANEL_H)
        self.face_widget.place_bottom_right()
        self.face_widget.summon()
        self._reschedule_saved_reminders()
        self._start_model_check()

        # Polls a cheap Win32 fullscreen-foreground check so any bubble(s)
        # queued during stealth mode get flushed shortly after it ends —
        # this is OS-state polling only, never the model (see SYSTEM_PROMPT
        # / proactive-trigger scope: reminders + missed-reminders only).
        self._stealth_poll_timer = QTimer(self)
        self._stealth_poll_timer.setInterval(3000)
        self._stealth_poll_timer.timeout.connect(self._check_stealth_flush)
        self._stealth_poll_timer.start()

    # ── UI CONSTRUCTION ───────────────────────────────────────────────
    def _build_ui(self):
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._root.setSpacing(0)

        self._panel = self._make_panel()
        # NOTE: deliberately NO QGraphicsOpacityEffect on the panel. A
        # panel-level effect nested with per-row bubble effects is
        # unsupported by Qt and caused blank bubbles + QPainter spam.
        # The panel fade uses setWindowOpacity (top-level window) instead.
        self._panel.hide()
        self._root.addWidget(self._panel)

        self.face_widget = KoganeIconWidget(ICON_PATH)
        self.face_widget.clicked.connect(self._toggle_chat)

        self._selector = RegionSelector()
        self._selector.region_selected.connect(self._on_region_selected)
        self._selector.cancelled.connect(self._on_snip_cancelled)

    def _make_panel(self) -> QFrame:
        panel = _PanelFrame()
        panel.setObjectName("koganePanel")
        panel.setStyleSheet(
            f"#koganePanel {{"
            f"  background: {P.bg};"
            f"  border-radius: 18px;"
            f"  border: 1px solid {P.border};"
            f"}}"
        )
        panel.escape_pressed.connect(self._on_escape)
        esc = QShortcut(QKeySequence(Qt.Key_Escape), panel)
        esc.setContext(Qt.WidgetWithChildrenShortcut)
        esc.activated.connect(self._on_escape)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addWidget(self._make_header())

        div = QFrame(); div.setFixedHeight(1)
        div.setStyleSheet(f"background: {P.border}; border: none;")
        layout.addWidget(div)

        self._stack = QStackedWidget()
        self._stack.addWidget(self._make_chat_page())     # page 0
        self._stack.addWidget(self._make_history_page())  # page 1
        layout.addWidget(self._stack, 1)
        return panel

    def _make_header(self) -> QWidget:
        hdr = QWidget()
        hdr.setFixedHeight(60)
        hdr.setStyleSheet("background: transparent;")
        h = QHBoxLayout(hdr)
        h.setContentsMargins(16, 0, 16, 0)
        h.setSpacing(8)

        avatar = QLabel()
        avatar.setPixmap(_circular_pixmap(ICON_PATH, 32))
        avatar.setFixedSize(32, 32)
        h.addWidget(avatar)

        titles = QVBoxLayout()
        titles.setSpacing(1)
        titles.setContentsMargins(0, 0, 0, 0)
        title = QLabel("Kogane")
        title.setStyleSheet(
            f"color: {P.text}; font: {FS_TITLE}px {_font_stack_semibold()};"
        )
        status = QLabel("Online")
        status.setStyleSheet(
            f"color: {P.text_muted}; font: {FS_SMALL}px {_font_stack()};"
        )
        titles.addStretch(1)
        titles.addWidget(title)
        titles.addWidget(status)
        titles.addStretch(1)
        h.addLayout(titles)
        h.addStretch()

        snip_btn = IconButton("scissors", "Screen snip (Ctrl+Shift+S)")
        snip_btn.clicked.connect(self._start_snip)
        h.addWidget(snip_btn)

        new_btn = IconButton("compose", "New conversation")
        new_btn.clicked.connect(self._new_conversation)
        h.addWidget(new_btn)

        self._hist_btn = IconButton("clock", "History")
        self._hist_btn.setCheckable(True)
        self._hist_btn.clicked.connect(self._toggle_history)
        h.addWidget(self._hist_btn)

        min_btn = IconButton("chevron_down", "Minimize (Esc)")
        min_btn.clicked.connect(self._close_panel_animated)
        h.addWidget(min_btn)
        return hdr

    # ── CHAT PAGE ─────────────────────────────────────────────────────
    def _make_chat_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._scroll.setStyleSheet(_SCROLLBAR_QSS)

        msg_container = QWidget()
        msg_container.setStyleSheet("background: transparent;")
        self._msg_container = msg_container
        self._msg_layout = QVBoxLayout(msg_container)
        self._msg_layout.setContentsMargins(16, 12, 16, 12)
        # No uniform layout spacing — each row (_SlideInRow) carries its
        # own rest_gap top margin instead, so speaker-change vs
        # same-speaker gaps (_GAP_SAME_SPEAKER / _GAP_SPEAKER_CHANGE) can
        # differ per row.
        self._msg_layout.setSpacing(0)

        self._empty_state = EmptyState()
        self._empty_state.suggestion_clicked.connect(self._on_suggestion_clicked)
        self._msg_layout.addWidget(self._empty_state)
        self._msg_layout.addStretch(1)

        self._thinking_wrap = QWidget()
        self._thinking_wrap.setStyleSheet("background: transparent;")
        tw = QVBoxLayout(self._thinking_wrap)
        # Same-speaker gap: the typing indicator reads as Kogane's turn
        # still in progress, not a new speaker.
        tw.setContentsMargins(0, self._GAP_SAME_SPEAKER, 0, 0)
        self._typing_bubble = TypingBubble()
        tw.addWidget(self._typing_bubble)
        self._thinking_wrap.hide()
        self._msg_layout.addWidget(self._thinking_wrap)

        self._scroll.setWidget(msg_container)
        layout.addWidget(self._scroll, 1)

        # attachment chip row (hidden until a file is attached)
        self._attach_row = QWidget()
        self._attach_row.setStyleSheet("background: transparent;")
        ar = QHBoxLayout(self._attach_row)
        ar.setContentsMargins(16, 0, 16, 4)
        self._attach_chip = _FocusableButton()
        self._attach_chip.setCursor(Qt.PointingHandCursor)
        chip_h, chip_r = pill_metrics(FS_SMALL, pad_v=6)
        self._attach_chip.setFixedHeight(chip_h)
        self._attach_chip.setStyleSheet(
            f"QPushButton {{"
            f"  background: {P.surface}; color: {P.text_muted};"
            f"  border: 1px solid {P.input_border};"
            f"  border-radius: {chip_r}px; padding: 0 14px;"
            f"  font: {FS_SMALL}px {_font_stack()};"
            f"}}"
            f"QPushButton:hover {{ color: {P.danger}; border-color: {P.danger}; }}"
            f"QPushButton:pressed {{"
            f"  color: {P.danger}; border-color: {P.danger};"
            f"  background: {_rgba(P.danger, 40)};"
            f"}}"
            f"QPushButton:disabled {{ color: {P.text_muted}; border-color: {P.border}; }}"
        )
        self._attach_chip.clicked.connect(self._clear_attachment)
        ar.addWidget(self._attach_chip)
        ar.addStretch()
        self._attach_row.hide()
        layout.addWidget(self._attach_row)

        # Undo toast row — transient, above the input bar, never part of
        # message history (P2). Empty/invisible until _show_undo_toast.
        self._undo_toast_wrap = QWidget()
        self._undo_toast_wrap.setStyleSheet("background: transparent;")
        utw = QVBoxLayout(self._undo_toast_wrap)
        utw.setContentsMargins(16, 0, 16, 8)
        self._undo_toast: UndoToast | None = None
        self._undo_toast_wrap_layout = utw
        layout.addWidget(self._undo_toast_wrap)

        layout.addWidget(self._make_input_bar())
        return page

    def _make_input_bar(self) -> QWidget:
        bar = QWidget()
        bar.setStyleSheet("background: transparent;")
        l = QHBoxLayout(bar)
        l.setContentsMargins(16, 8, 16, 16)
        l.setSpacing(8)

        # Input height derives from font metrics — text can never clip.
        pad_v = 11
        input_h = _line_h(FS_BODY) + pad_v * 2 + 2
        input_r = input_h // 2

        attach_btn = IconButton("plus", "Attach a file", size=input_h)
        attach_btn.clicked.connect(self._pick_attachment)
        l.addWidget(attach_btn, 0, Qt.AlignVCenter)

        self._input = _FocusableTextEdit(radius=input_r)
        self._input.setPlaceholderText("Ask anything…")
        self._input.setAcceptRichText(False)
        self._input.setFixedHeight(input_h)
        self._input.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._input.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._input.document().setDocumentMargin(0)
        self._input.setFont(_px_font(FS_BODY, family=FONT_FAMILY_MEDIUM or FONT_FAMILY))
        self._input.setStyleSheet(
            f"QTextEdit {{"
            f"  background: {P.surface}; color: {P.text};"
            f"  border: 1px solid {P.input_border};"
            f"  border-radius: {input_r}px;"
            f"  padding: {pad_v - 1}px 16px;"
            f"  font-size: {FS_BODY}px; font-family: {_font_stack_medium()};"
            f"  selection-background-color: {_rgba(P.accent, 90)};"
            f"}}"
            f"QTextEdit:focus {{ border: 1px solid {P.accent}; }}"
        )
        # Gold caret so the typing position is findable
        pal = self._input.palette()
        pal.setColor(pal.Text, QColor(P.text))
        self._input.setPalette(pal)
        self._input.installEventFilter(self)
        l.addWidget(self._input, 1)

        self._mic_glyph = _MicGlyph()
        l.addWidget(self._mic_glyph, 0, Qt.AlignVCenter)

        send_btn = SendButton()
        send_btn.clicked.connect(self._on_send_btn_clicked)
        send_btn.pressed.connect(self._on_send_btn_pressed)
        send_btn.released.connect(self._on_send_btn_released)
        self._send_btn = send_btn
        l.addWidget(send_btn, 0, Qt.AlignVCenter)
        self._input.textChanged.connect(self._update_send_enabled)
        self._update_send_enabled()   # starts empty -> starts disabled
        return bar

    # ── HISTORY PAGE ──────────────────────────────────────────────────
    def _make_history_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)

        self._hist_scroll = QScrollArea()
        self._hist_scroll.setWidgetResizable(True)
        self._hist_scroll.setFrameShape(QFrame.NoFrame)
        self._hist_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._hist_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._hist_scroll.setStyleSheet(self._scroll.styleSheet())

        self._hist_container = QWidget()
        self._hist_container.setStyleSheet("background: transparent;")
        self._hist_layout = QVBoxLayout(self._hist_container)
        self._hist_layout.setContentsMargins(16, 12, 16, 12)
        self._hist_layout.setSpacing(8)
        self._hist_layout.addStretch(1)

        self._hist_scroll.setWidget(self._hist_container)
        layout.addWidget(self._hist_scroll, 1)
        return page

    @staticmethod
    def _relative_date(stamp: str) -> str:
        try:
            dt = datetime.strptime(stamp.split(".")[0], "%Y-%m-%d %H:%M:%S")
        except Exception:
            return ""
        today = datetime.now().date()
        if dt.date() == today:
            return "today"
        if dt.date() == today - timedelta(days=1):
            return "yesterday"
        return dt.strftime("%b %-d") if os.name != "nt" else dt.strftime("%b %#d")

    def _refresh_history(self):
        while self._hist_layout.count() > 1:
            item = self._hist_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        convs = db_load_conversations()
        if not convs:
            empty = QLabel("No past conversations.")
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet(
                f"color: {P.text_muted}; font: {FS_CHIP}px {_font_stack()};"
                f"padding: 40px 0;"
            )
            self._hist_layout.insertWidget(0, empty)
            return

        for i, conv in enumerate(convs):
            self._hist_layout.insertWidget(i, self._make_history_row(conv))

    def _make_history_row(self, conv: dict) -> QWidget:
        row = _HistoryRow(radius=12)
        row.setCursor(Qt.PointingHandCursor)
        row.setStyleSheet(
            f"QFrame {{ background: transparent; border-radius: 12px; }}"
            f"QFrame:hover {{ background: {P.surface}; }}"
        )
        l = QHBoxLayout(row)
        l.setContentsMargins(12, 8, 12, 8)

        texts = QVBoxLayout()
        texts.setSpacing(2)
        title = QLabel(conv["title"])
        title.setStyleSheet(
            f"color: {P.text}; font: {FS_CHIP}px {_font_stack_medium()};"
            f"background: transparent;"
        )
        date = QLabel(self._relative_date(conv.get("updated_at", "")))
        date.setStyleSheet(
            f"color: {P.text_muted}; font: {FS_CAPTION}px {_font_stack()};"
            f"background: transparent;"
        )
        texts.addWidget(title)
        texts.addWidget(date)
        l.addLayout(texts, 1)

        del_btn = _FocusableButton("✕")
        del_btn.setCursor(Qt.PointingHandCursor)
        del_btn.setFixedSize(28, 28)
        del_btn.setAccessibleName("Delete conversation")
        del_btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: transparent; color: {P.text_muted};"
            f"  border: none; border-radius: 14px; font-size: 13px;"
            f"}}"
            f"QPushButton:hover {{ color: {P.danger}; background: {P.surface_hover}; }}"
            f"QPushButton:pressed {{ color: {P.danger}; background: {P.bg}; }}"
            f"QPushButton:disabled {{ color: {P.muted_dim}; background: transparent; }}"
        )
        del_btn._armed = False

        def on_delete():
            if not del_btn._armed:
                del_btn._armed = True
                del_btn.setText("sure?")
                del_btn.setFixedSize(52, 28)
                QTimer.singleShot(3000, disarm)
                return
            db_delete_conversation(conv["id"])
            global _active_conv_id
            if _active_conv_id == conv["id"]:
                self._new_conversation()
            self._refresh_history()

        def disarm():
            try:
                if del_btn._armed:
                    del_btn._armed = False
                    del_btn.setText("✕")
                    del_btn.setFixedSize(28, 28)
            except RuntimeError:
                pass

        del_btn.clicked.connect(on_delete)
        l.addWidget(del_btn)

        row.activated.connect(lambda: self._load_conversation(conv["id"]))
        return row

    def _load_conversation(self, conv_id: int):
        global _active_conv_id, _active_conv_summary, _last_turn_gated_names
        msgs = db_load_messages(conv_id)
        self._clear_chat_view()
        _active_conv_id = conv_id
        _active_conv_summary = db_get_conversation_summary(conv_id)
        conversation_history.clear()
        _last_turn_gated_names = set()
        for m in msgs:
            role, content = m["role"], m["content"]
            if role == "status":
                self._add_status(content, persist=False, animate=False)
            elif role == "user":
                conversation_history.append({"role": "user", "content": content})
                self._add_message("user", content, animate=False)
            else:
                conversation_history.append({"role": "assistant", "content": content})
                self._add_message("ai", content, animate=False)
        if len(conversation_history) > _SUMMARY_WINDOW:
            del conversation_history[:len(conversation_history) - _SUMMARY_WINDOW]
        self._show_chat_page()
        QTimer.singleShot(30, self._scroll_to_bottom)

    def _toggle_history(self):
        if self._stack.currentIndex() == 1:
            self._show_chat_page()
        else:
            self._refresh_history()
            self._stack.setCurrentIndex(1)
            self._hist_btn.setChecked(True)

    def _show_chat_page(self):
        self._stack.setCurrentIndex(0)
        self._hist_btn.setChecked(False)
        self._input.setFocus()

    def _connect_signals(self):
        self._trigger_snip_sig.connect(self._start_snip)
        self._trigger_voice_sig.connect(self._on_trigger_voice)
        self._toggle_sig.connect(self._toggle_visibility)
        self._new_conv_sig.connect(self._new_conversation)
        self._history_sig.connect(self._open_history_from_tray)
        self._quit_sig.connect(self._do_quit)

    def _open_history_from_tray(self):
        if not self._chat_open:
            self._open_panel_animated()
        self._refresh_history()
        self._stack.setCurrentIndex(1)
        self._hist_btn.setChecked(True)

    # ── ASYNC HELPER (thread-safe Groq calls) ─────────────────────────
    def _run_async(self, fn, on_result, on_error, cancel_flag=None):
        self._cleanup_worker()
        self._stream_bubble = None
        self._stream_row = None
        self._current_cancel_flag = cancel_flag   # F0: None = this turn isn't cancellable
        self._send_btn.set_stoppable(cancel_flag is not None)
        self._update_send_enabled()

        thread = QThread(self)
        worker = GroqWorker(fn)
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.response_ready.connect(on_result)
        worker.error.connect(on_error)
        worker.status.connect(self._on_tool_status)
        worker.reminder.connect(self._on_reminder_requested)
        worker.chunk.connect(self._on_stream_chunk)
        worker.response_ready.connect(thread.quit)
        worker.error.connect(thread.quit)
        worker.response_ready.connect(worker.deleteLater)
        worker.error.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)

        self._thread = thread
        self._worker = worker
        thread.start()

    def _cleanup_worker(self):
        if self._thread is not None:
            try:
                if self._thread.isRunning():
                    self._thread.quit()
                    self._thread.wait(2000)
            except RuntimeError:
                pass
        self._thread = None
        self._worker = None

    # ── COMPOSER DRAFT PRESERVATION (F1) ────────────────────────────────
    _COMPOSER_DRAFT_KEY = "composer_draft"

    def _save_composer_draft(self):
        """Called on every hide/dismiss path (Esc, hotkey toggle, window
        deactivation) — an empty composer just clears any stale draft,
        so a later restore never resurrects text the player already sent
        or deliberately cleared."""
        db_set_setting(self._COMPOSER_DRAFT_KEY, self._input.toPlainText())

    def _restore_composer_draft(self):
        """Called on summon — never clobbers text the player already has
        in the composer (e.g. summoned via a suggestion-chip prefill in
        the same breath)."""
        if self._input.toPlainText().strip():
            return
        draft = db_get_setting(self._COMPOSER_DRAFT_KEY, "")
        if draft:
            self._input.setPlainText(draft)
            self._update_send_enabled()

    def _clear_composer_draft(self):
        db_set_setting(self._COMPOSER_DRAFT_KEY, "")

    def changeEvent(self, event):
        if event.type() == QEvent.ActivationChange and not self.isActiveWindow():
            self._save_composer_draft()
        super().changeEvent(event)

    # ── PANEL OPEN / CLOSE (windowOpacity — never a graphics effect) ──
    def _panel_target_pos(self) -> QPoint:
        icon_geo = self.face_widget.geometry()
        pad = (WIDGET_SIZE - ICON_SIZE) // 2
        anchor_x = icon_geo.right()  - pad
        anchor_y = icon_geo.top()    + pad
        new_x = anchor_x - PANEL_W
        new_y = anchor_y - PANEL_H - 6
        screen = QApplication.primaryScreen().availableGeometry()
        new_x = max(screen.left(), min(new_x, screen.right()  - PANEL_W))
        new_y = max(screen.top(),  min(new_y, screen.bottom() - PANEL_H))
        return QPoint(new_x, new_y)

    def _open_panel_animated(self):
        if self._chat_open:
            return
        if (self._panel_anim
                and self._panel_anim.state() == QAbstractAnimation.Running):
            return
        self._chat_open = True

        final_pos = self._panel_target_pos()
        start_pos = QPoint(final_pos.x(), final_pos.y() + 24)

        self.setWindowOpacity(0.0)
        self._panel.show()
        self.move(start_pos)
        self.show()
        self.raise_()
        self._restore_composer_draft()
        self._input.setFocus()
        self._input.moveCursor(QTextCursor.End)

        if not self.face_widget.isVisible():
            self.face_widget.summon()

        pos_anim = QPropertyAnimation(self, b"pos")
        pos_anim.setStartValue(start_pos)
        pos_anim.setEndValue(final_pos)
        pos_anim.setDuration(220)
        pos_anim.setEasingCurve(QEasingCurve.OutCubic)

        fade_anim = QPropertyAnimation(self, b"windowOpacity")
        fade_anim.setStartValue(0.0)
        fade_anim.setEndValue(1.0)
        fade_anim.setDuration(220)
        fade_anim.setEasingCurve(QEasingCurve.OutCubic)

        group = QParallelAnimationGroup(self)
        group.addAnimation(pos_anim)
        group.addAnimation(fade_anim)
        group.start()
        self._panel_anim = group

    def _close_panel_animated(self):
        if not self._chat_open:
            return
        if (self._panel_anim
                and self._panel_anim.state() == QAbstractAnimation.Running):
            return
        self._cancel_pending_clarify_choice("panel hidden")
        self._save_composer_draft()   # F1: Esc / hotkey toggle both route through here
        self._chat_open = False

        start_pos = self.pos()
        end_pos = QPoint(start_pos.x(), start_pos.y() + 16)

        pos_anim = QPropertyAnimation(self, b"pos")
        pos_anim.setStartValue(start_pos)
        pos_anim.setEndValue(end_pos)
        pos_anim.setDuration(160)
        pos_anim.setEasingCurve(QEasingCurve.OutCubic)

        fade_anim = QPropertyAnimation(self, b"windowOpacity")
        fade_anim.setStartValue(self.windowOpacity())
        fade_anim.setEndValue(0.0)
        fade_anim.setDuration(160)
        fade_anim.setEasingCurve(QEasingCurve.OutCubic)

        group = QParallelAnimationGroup(self)
        group.addAnimation(pos_anim)
        group.addAnimation(fade_anim)

        def _after():
            self._panel.hide()
            self.hide()
            self.setWindowOpacity(1.0)
            # Icon stays — permanent anchor; only _do_quit dismisses it.

        group.finished.connect(_after)
        group.start()
        self._panel_anim = group

    def _toggle_chat(self):
        if self._chat_open:
            self._close_panel_animated()
        else:
            self._open_panel_animated()

    def _on_escape(self):
        # ESC CANCELS HONESTLY (UNIVERSAL UNCERTAINTY CONTRACT ticket,
        # item 4): an active clarify picker takes priority over the
        # panel's own Escape navigation — cancelled outright, never left
        # silently armed for a LATER unrelated message to stumble into.
        global _pending_clarify
        # Same priority for ClarifyChoice — covers the case where the
        # composer, not the picker widget, still holds keyboard focus
        # (the widget's OWN keyPressEvent handles Esc directly when it
        # has focus; this is the fallback for when it doesn't).
        if self._cancel_pending_clarify_choice("Esc"):
            self._add_status("Cancelled.", persist=False)
            return
        if _pending_clarify is not None:
            print(f"[Kogane] clarify cancelled (Esc): {_pending_clarify['tool']}."
                  f"{_pending_clarify['param']}", flush=True)
            _pending_clarify = None
            self._add_status("Cancelled.", persist=False)
            return
        if self._stack.currentIndex() == 1:
            self._show_chat_page()
        else:
            self._close_panel_animated()

    # ── MESSAGING ─────────────────────────────────────────────────────
    # Spacing rhythm (4px grid): consecutive bubbles from the SAME speaker
    # sit closer together (8px) than a speaker change (16px) — a status
    # line or file card doesn't count as a "speaker" and uses the
    # in-between default (12px), and never resets the speaker streak.
    _GAP_SAME_SPEAKER   = 8
    _GAP_SPEAKER_CHANGE = 16
    _GAP_DEFAULT        = 12

    def _add_row(self, widget: QWidget, animate: bool = True, rest_gap: int = _GAP_DEFAULT):
        if self._empty_state.isVisible():
            self._empty_state.hide()

        row = _SlideInRow(widget, rest_gap=rest_gap)
        self._msg_layout.insertWidget(self._msg_layout.count() - 1, row)

        if animate:
            fx = QGraphicsOpacityEffect(row)
            fx.setOpacity(0.0)
            row.setGraphicsEffect(fx)

            fade = QPropertyAnimation(fx, b"opacity")
            fade.setStartValue(0.0); fade.setEndValue(1.0)
            fade.setDuration(180); fade.setEasingCurve(QEasingCurve.OutCubic)

            slide = QPropertyAnimation(row, b"offset")
            slide.setStartValue(rest_gap + 12); slide.setEndValue(rest_gap)
            slide.setDuration(180); slide.setEasingCurve(QEasingCurve.OutCubic)

            group = QParallelAnimationGroup(row)
            group.addAnimation(fade)
            group.addAnimation(slide)

            def _detach_fx():
                try:
                    row.setGraphicsEffect(None)
                except RuntimeError:
                    pass

            group.finished.connect(_detach_fx)
            group.start()
            row._entrance_anim = group
        else:
            row._set_offset(rest_gap)

        row.show()
        self._scroll_to_bottom()
        QTimer.singleShot(50, self._scroll_to_bottom)
        return row

    def _add_message(self, role: str, text: str, animate: bool = True):
        gap = (self._GAP_SAME_SPEAKER if role == self._last_bubble_role
               else self._GAP_SPEAKER_CHANGE)
        self._last_bubble_role = role
        self._add_row(MessageBubble(role, text), animate, rest_gap=gap)

    def _add_file_card(self, path: str, animate: bool = True):
        if not path or not os.path.isfile(path):
            return
        self._add_row(FileCard(path), animate)

    def _add_status(self, text: str, persist: bool = True, animate: bool = True):
        self._add_row(StatusLine(text), animate)
        if persist:
            db_append("status", text)

    # ── ASSUMPTION CHIP + CLARIFY (P2 'Change' flow) ────────────────────
    def _add_assumption_chip(self, text: str, tool_name: str, ref: str, animate: bool = True):
        chip = AssumptionChip(text)
        chip.change_clicked.connect(lambda: self._on_assumption_change(tool_name, ref, text))
        self._add_row(chip, animate, rest_gap=2)

    def _on_assumption_change(self, tool_name: str, ref: str, assumption_text: str):
        if tool_name == "set_reminder" and ref:
            found = db_get_reminder(int(ref))
            if found is None:
                self._add_status("That reminder no longer exists.")
                return
            _fire_at, message = found
            self._pending_reminder_change = {"rid": int(ref), "message": message}
            prompt = ClarifyPrompt(
                f"What time should I set '{message}' for?",
                placeholder="e.g. 7:30pm")
            prompt.type_it_clicked.connect(self._focus_composer_for_clarify)
            self._add_row(prompt, rest_gap=self._GAP_SPEAKER_CHANGE)
            self._focus_composer_for_clarify()
        else:
            # Generic fallback for any future assumption-producing tool
            # with no dedicated reopen path yet: just focus the composer
            # so the player can type a correction directly.
            self._input.setFocus()

    def _focus_composer_for_clarify(self):
        self._input.setPlaceholderText("e.g. 7:30pm")
        self._input.setFocus()

    # ── UNDO TOAST (P2) ──────────────────────────────────────────────────
    def _show_undo_toast(self, tool_name: str, ref: str, label: str = "Reminder set"):
        if self._undo_toast is not None:
            self._undo_toast.setParent(None)
            self._undo_toast.deleteLater()
            self._undo_toast = None
        toast = UndoToast(label)
        self._undo_toast_wrap_layout.addWidget(toast)
        self._undo_toast = toast

        def _do_undo():
            ok = undo_tool_action(tool_name, ref)
            toast.hide_undo_button()
            toast.set_text("Undone." if ok else "Couldn't undo that — it may already be gone.")
            QTimer.singleShot(1500, lambda: self._dismiss_undo_toast(toast))

        toast.undo_clicked.connect(_do_undo)

        open_anim = QPropertyAnimation(toast, b"revealed_height")
        open_anim.setStartValue(0)
        open_anim.setEndValue(toast.natural_height())
        open_anim.setDuration(160)
        open_anim.setEasingCurve(QEasingCurve.OutCubic)
        open_anim.start()
        toast._open_anim = open_anim

        QTimer.singleShot(6000, lambda: self._dismiss_undo_toast(toast))

    def _dismiss_undo_toast(self, toast: "UndoToast"):
        if toast is not self._undo_toast:
            return   # a newer toast already replaced this one
        close_anim = QPropertyAnimation(toast, b"revealed_height")
        close_anim.setStartValue(toast.maximumHeight())
        close_anim.setEndValue(0)
        close_anim.setDuration(140)
        close_anim.setEasingCurve(QEasingCurve.InCubic)

        def _cleanup():
            if self._undo_toast is toast:
                self._undo_toast = None
            toast.setParent(None)
            toast.deleteLater()

        close_anim.finished.connect(_cleanup)
        close_anim.start()
        toast._close_anim = close_anim

    # ── CONFIRM BAR (P3) ─────────────────────────────────────────────────
    def _add_confirm_bar(self, tool_name: str):
        pending = _pending_confirm
        if pending is None or pending["tool"] != tool_name:
            return
        bar = ConfirmBar(pending["restate"], pending["verb_label"])
        bar.cancelled.connect(lambda: self._on_confirm_bar_cancelled(bar, tool_name))
        bar.confirmed.connect(lambda: self._on_confirm_bar_confirmed(bar, tool_name))
        row = self._add_row(bar, rest_gap=self._GAP_SPEAKER_CHANGE)
        bar.setFocus()
        self._active_confirm_bar = bar

    def _on_confirm_bar_cancelled(self, bar: "ConfirmBar", tool_name: str):
        global _pending_confirm
        print(f"[Kogane] confirm: {tool_name} -> cancelled", flush=True)
        if _pending_confirm is not None and _pending_confirm["tool"] == tool_name:
            _pending_confirm = None
        bar.setEnabled(False)
        self._add_status("Cancelled.")
        if self._active_confirm_bar is bar:
            self._active_confirm_bar = None

    def _on_confirm_bar_confirmed(self, bar: "ConfirmBar", tool_name: str):
        global _pending_confirm
        pending = _pending_confirm
        if pending is None or pending["tool"] != tool_name:
            return   # stale bar (e.g. TTL expired, or already resolved) — no-op
        print(f"[Kogane] confirm: {tool_name} -> confirmed", flush=True)
        bar.setEnabled(False)
        result = _execute_confirmed_action(tool_name, pending["args"])
        _pending_confirm = None
        display = _strip_ok(result)
        self._add_message("ai", display)
        db_append("assistant", display)
        if self._active_confirm_bar is bar:
            self._active_confirm_bar = None

    # ── CLARIFY PROMPT (P4) ──────────────────────────────────────────────
    def _render_direct_tool_result(self, raw_result):
        """Same marker-popping + rendering _on_reply does for a model-
        driven reply, reused for a result that came from a DIRECT tool
        call (a clarify chip/typed answer/ClarifyChoice pick) — never
        round-tripped through the model.

        FIX A (structural ambiguous-result contract, fast paths
        included): every direct-result caller funnels through here, so
        the ToolAmbiguous guard lives in exactly one place instead of
        being repeated at each call site — a re-arm with no bubble text,
        same convention _on_clarify_choice_selected's own (rare) re-arm
        case already used."""
        if isinstance(raw_result, ToolAmbiguous):
            global _pending_clarify_choice
            _pending_clarify_choice = {
                "tool": raw_result.tool, "param": raw_result.param,
                "prompt": raw_result.prompt, "candidates": raw_result.candidates,
                "other_args": raw_result.other_args, "created_at": datetime.now(),
            }
            print(f"[Kogane] structural ambiguous: {raw_result.tool}."
                  f"{raw_result.param} ({len(raw_result.candidates)} "
                  f"candidates) — picker armed, model never asked", flush=True)
            self._add_clarify_choice()
            return
        text, tagged_paths = _pop_file_tags(raw_result)
        text, assumption_text = _pop_assume_tag(text)
        text, undo_ref = _pop_undo_tag(text)
        text, confirm_tool = _pop_confirm_tag(text)
        text, need_param = _pop_need_param_tag(text)
        text, verify_infos = _pop_verify_tags(text)
        display = _strip_ok(text)
        self._add_message("ai", display)
        db_append("assistant", display)
        for _path in tagged_paths:
            self._add_file_card(_path)
        if assumption_text:
            tool_name, ref = undo_ref if undo_ref else ("", "")
            self._add_assumption_chip(assumption_text, tool_name, ref)
        if undo_ref and _tool_is_reversible(undo_ref[0]):
            label = _UNDO_TOAST_LABELS.get(undo_ref[0], "Done")
            self._show_undo_toast(undo_ref[0], undo_ref[1], label)
        if confirm_tool and _pending_confirm is not None:
            self._add_confirm_bar(confirm_tool)
        if need_param and _pending_clarify is not None:
            self._add_clarify_prompt(need_param)
        for _kind, _exe_hint, _label, _before, _install_dir, _exe_basename in verify_infos:
            QTimer.singleShot(
                0, lambda k=_kind, h=_exe_hint, l=_label, b=_before,
                          d=_install_dir, x=_exe_basename:
                    self._start_launch_verification(k, h, l, b, d, x))

    def _add_clarify_prompt(self, tool_name: str):
        pending = _pending_clarify
        if pending is None or pending["tool"] != tool_name:
            return
        placeholder = "e.g. 7:30pm" if pending["param"] == "time" else ""
        prompt = ClarifyPrompt(pending["prompt"], placeholder=placeholder,
                                options=pending["options"])
        prompt.option_clicked.connect(lambda opt: self._on_clarify_option(tool_name, opt))
        prompt.type_it_clicked.connect(lambda: self._on_clarify_type_it(placeholder))
        self._add_row(prompt, rest_gap=self._GAP_SPEAKER_CHANGE)

    def _on_clarify_option(self, tool_name: str, option: str):
        global _pending_clarify
        pending = _pending_clarify
        if pending is None or pending["tool"] != tool_name:
            return   # stale prompt (budget/flow already moved on) — no-op
        print(f"[Kogane] clarify answer (chip): {tool_name}.{pending['param']} = {option!r}",
              flush=True)
        _pending_clarify = None
        merged_args = dict(pending["other_args"])
        merged_args[f"{pending['param']}_answer"] = option
        assumption_out, undo_out = [], []
        result = _run_tool(tool_name, merged_args, self._on_tool_status,
                            self._on_reminder_requested,
                            assumption_out=assumption_out, undo_out=undo_out)
        self._render_direct_tool_result(result)

    def _on_clarify_type_it(self, placeholder: str):
        self._input.setPlaceholderText(placeholder or "Ask anything…")
        self._input.setFocus()

    # ── CLARIFY CHOICE (structural ambiguous-result picker) ──────────────
    def _add_clarify_choice(self):
        """Renders unconditionally off the plain _pending_clarify_choice
        flag — never gated on anything popped from the model's own reply
        text (that gap is what this mechanism exists to avoid; see
        ToolAmbiguous's own note). Called every turn from _on_reply; a
        no-op whenever the flag is None."""
        pending = _pending_clarify_choice
        if pending is None:
            return
        options = [{"label": c["label"], "secondary": c.get("secondary", "")}
                   for c in pending["candidates"]]
        picker = ClarifyChoice(pending["prompt"], options)
        picker.chosen.connect(self._on_clarify_choice_selected)
        picker.dismissed.connect(self._on_clarify_choice_dismissed)
        picker.type_requested.connect(self._on_clarify_choice_type_it)
        self._add_row(picker, rest_gap=self._GAP_SPEAKER_CHANGE)
        self._active_clarify_choice = picker
        picker.setFocus()

    def _cancel_pending_clarify_choice(self, reason: str) -> bool:
        """Clears the pending picker (state + widget) without executing
        anything. Returns True if there was actually something to cancel,
        so callers only add their OWN status text once (Esc and the
        widget's own dismiss signal can both reach here for the same
        keypress; a duplicate cancel here is silently a no-op)."""
        global _pending_clarify_choice
        if _pending_clarify_choice is None:
            return False
        pending = _pending_clarify_choice
        print(f"[Kogane] clarify choice cancelled ({reason}): "
              f"{pending['tool']}.{pending['param']}", flush=True)
        _pending_clarify_choice = None
        if self._active_clarify_choice is not None:
            self._active_clarify_choice.setEnabled(False)
            self._active_clarify_choice = None
        return True

    def _on_clarify_choice_selected(self, index: int):
        global _pending_clarify_choice
        pending = _pending_clarify_choice
        if pending is None:
            return   # stale picker (already cancelled/resolved) — no-op
        _pending_clarify_choice = None
        self._active_clarify_choice = None
        candidate = pending["candidates"][index]
        print(f"[Kogane] clarify choice: {pending['tool']}.{pending['param']} = "
              f"{candidate['label']!r}", flush=True)
        # GENERALIZED RESUME (FIX B: one clarification mechanism for
        # every _uncertainty_gate caller, not an open_app special case):
        # the SAME {param}_answer convention _on_clarify_option already
        # uses for the old chip prompt — _run_tool's own per-tool branch
        # (open_app's name_answer, compose_email's to_answer, start_call's
        # contact_answer/app_answer) resolves it from there, including
        # open_app's own original_query cache-write, unchanged. A result
        # that's STILL ambiguous (e.g. the typed answer is itself a tie)
        # re-arms cleanly via _render_direct_tool_result's own guard —
        # no separate handling needed here.
        merged_args = dict(pending["other_args"])
        merged_args[f"{pending['param']}_answer"] = candidate["value"]
        assumption_out, undo_out = [], []
        result = _run_tool(pending["tool"], merged_args, self._on_tool_status,
                            self._on_reminder_requested,
                            assumption_out=assumption_out, undo_out=undo_out)
        self._render_direct_tool_result(result)

    def _on_clarify_choice_dismissed(self):
        cancelled = self._cancel_pending_clarify_choice("dismissed")
        if cancelled:
            self._add_status("No selection made — nothing opened.")

    def _on_clarify_choice_type_it(self):
        """FIX D: "none of these" — hands off to the SAME deterministic
        text-answer resume _pending_clarify already uses (P4): the
        player's NEXT message is treated as the corrected request and
        resolved in code via _dispatch's own PENDING-INTENT handling,
        never routed through the model, and cached as a resolved alias
        exactly like a real pick (open_app's own original_query branch
        does that unconditionally — see tool_open_app). No ClarifyPrompt
        widget renders here (nothing popped a [NEED_PARAM] tag) — the
        composer placeholder alone is the cue."""
        global _pending_clarify_choice, _pending_clarify
        pending = _pending_clarify_choice
        if pending is None:
            return   # stale (already resolved/cancelled) — no-op
        _pending_clarify_choice = None
        self._active_clarify_choice = None
        print(f"[Kogane] clarify choice: {pending['tool']}.{pending['param']} = "
              f"type-it requested", flush=True)
        _pending_clarify = {"tool": pending["tool"], "param": pending["param"],
                             "prompt": pending["prompt"], "options": [],
                             "other_args": pending["other_args"],
                             "created_at": datetime.now()}
        self._input.setPlaceholderText("Type what you meant…")
        self._input.setFocus()

    # ── STOP / REGENERATE (F0) ───────────────────────────────────────────
    def _add_interrupted_meta(self, original_text: str | None):
        meta = InterruptedMeta()
        meta.regenerate_clicked.connect(lambda: self._on_regenerate_clicked(original_text))
        self._add_row(meta, rest_gap=2)

    def _on_regenerate_clicked(self, original_text: str | None):
        if not original_text or self._locked:
            return
        print("[Kogane] regenerate requested", flush=True)
        self._dispatch(original_text)

    def _on_tool_status(self, text: str):
        if _is_process_status(text):
            # PROCESS narration — never rendered immediately (the typing
            # indicator is the in-progress cue); only remembered so the
            # SLOW_TURN exception can show it if this turn is taking a
            # while, and always logged to the terminal.
            plain = _process_status_text(text)
            print(f"[Kogane] status(process): {plain}", flush=True)
            self._last_process_text = plain
            return
        self._add_status(text)

    def _maybe_show_slow_turn_status(self):
        """Fires _SLOW_TURN_STATUS_THRESHOLD_S after send. If the turn's
        already done, or a first token already landed, the typing
        indicator/stream itself is cue enough — do nothing. Otherwise
        show the single most recent process line, in place (never
        stacked with earlier ones)."""
        if not self._turn_active or self._turn_first_token_ms is not None:
            return
        if self._last_process_text is None:
            return
        self._show_process_status_line(self._last_process_text)

    def _show_process_status_line(self, text: str):
        if self._process_status_widget is not None:
            self._process_status_widget.set_text(text)
            return
        widget = StatusLine(text)
        row = self._add_row(widget, animate=True)
        self._process_status_row = row
        self._process_status_widget = widget

    def _clear_process_status_line(self):
        if self._process_status_row is not None:
            self._msg_layout.removeWidget(self._process_status_row)
            self._process_status_row.deleteLater()
            self._process_status_row = None
            self._process_status_widget = None
        self._last_process_text = None

    def _on_reminder_requested(self, ms: int, message: str):
        # QTimer must live on the GUI thread — this slot always runs there.
        # message format: "<db_id>|<text>" (the id lets us mark it fired).
        rid = None
        if "|" in message:
            head, _, rest = message.partition("|")
            if head.isdigit():
                rid, message = int(head), rest
        print(f"[Kogane] reminder scheduled in {ms} ms: {message}", flush=True)
        QTimer.singleShot(ms, lambda: self._fire_reminder(message, rid))

    def _reschedule_saved_reminders(self):
        now = datetime.now()
        missed, scheduled = [], 0
        for rid, fire_at, msg in db_pending_reminders():
            if fire_at <= now:
                missed.append((rid, msg))
            else:
                ms = int((fire_at - now).total_seconds() * 1000)
                self._on_reminder_requested(ms, f"{rid}|{msg}")
                scheduled += 1
        if scheduled:
            print(f"[Kogane] rescheduled {scheduled} saved reminder(s)", flush=True)
        for rid, msg in missed:
            db_mark_reminder_fired(rid)
        if missed:
            names = "; ".join(m for _, m in missed[:5])
            QTimer.singleShot(2500, lambda: self._fire_reminder(
                f"Missed while offline: {names}", None))

    def _start_model_check(self):
        """Cheap startup insurance: confirm CHAT_MODEL/VISION_MODEL still
        exist on Groq's side, once, in the background — never blocks
        launch (see _ModelCheckWorker, which swallows network failures)."""
        thread = QThread(self)
        worker = _ModelCheckWorker()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_model_check_finished)
        worker.finished.connect(thread.quit)
        self._model_check_job = (thread, worker)
        thread.start()

    def _on_model_check_finished(self, missing: list):
        if missing:
            # PROVIDER-AGNOSTIC ERROR COPY: VISION_MODEL is always Groq
            # (see its own config comment); CHAT_MODEL is checked against
            # whichever provider actually serves it — naming "Groq"
            # unconditionally here was wrong whenever CHAT_MODEL is the
            # one missing under CHAT_PROVIDER="openrouter".
            def _label_for(model_id: str) -> str:
                if model_id == VISION_MODEL:
                    return "Groq"
                return _current_provider_display()
            parts = [f"{m} ({_label_for(m)})" for m in missing]
            self._add_status(
                f"Model missing: {', '.join(parts)} — update the config.",
                persist=False, animate=False)

    def _fire_reminder(self, message: str, rid: int | None = None):
        if rid is not None:
            # The QTimer was already scheduled when this fires — if the
            # player hit Undo in the meantime, db_delete_reminder already
            # removed the row (P2). A timer can't be un-scheduled after
            # the fact, so the existence check here is what actually makes
            # Undo effective instead of merely cosmetic.
            if db_get_reminder(rid) is None:
                print(f"[Kogane] reminder {rid} was undone before firing — skipped", flush=True)
                return
            db_mark_reminder_fired(rid)

        global _active_conv_id, _active_conv_summary
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(message))
            _active_conv_summary = ""
        conv_id = _active_conv_id

        # TOAST POLICY: fires BEFORE the in-app path, on its own, so a
        # problem rendering the in-app bubble/history below can never
        # also swallow the toast — delivery must not depend on the panel
        # UI succeeding. Fires for EVERY reminder by default
        # (toast_always, default on) regardless of stealth/fullscreen;
        # set toast_always=0 to suppress it specifically when the panel
        # is already visible+focused, where the in-app bubble is enough.
        panel_visible_focused = self._chat_open and self.isActiveWindow()
        if _toast_always_enabled() or not panel_visible_focused:
            self._show_toast(message)

        full_text = f"Announcement: {message}"
        db_append("assistant", full_text)
        self._add_message("ai", full_text)

        # DE-DUP: the "Announcement:" row just appended above IS the
        # one-and-only in-app render whenever the panel is already
        # visible AND focused. REGRESSION FOUND HERE: the floating
        # speech bubble (anchored to face_widget, meant to catch
        # attention when the panel ISN'T open) used to fire
        # UNCONDITIONALLY on every reminder regardless of panel state —
        # a reminder firing while the panel was already open produced
        # TWO visible elements showing the identical text (the in-panel
        # "Announcement:" row AND a redundant floating bubble popping up
        # over the same open panel). Now gated on the same signal as the
        # toast: only shown when the panel ISN'T already displaying this.
        if not panel_visible_focused:
            self._request_speech_bubble(message, conv_id)

    def _in_stealth_mode(self) -> bool:
        """True while another window owns the whole screen (game, video,
        presentation, screen share) — proactive bubbles must stay hidden."""
        return _foreground_is_fullscreen()

    def _show_toast(self, message: str):
        if Notification is None:
            return
        try:
            toast = Notification(app_id="Kogane",
                                  title="Kogane — Announcement",
                                  msg=message,
                                  icon=ICON_PATH)
            toast.set_audio(audio.Reminder, loop=False)
            toast.show()
        except Exception as exc:
            print(f"[Kogane] toast failed: {exc}", flush=True)

    def _fallback_panel_announce(self):
        """Old, forced-attention path — used only if the speech bubble
        itself fails to construct/show. Ordinary stealth-mode deferral is
        handled by the bubble queue, not this."""
        self.face_widget.summon()  # replay the star burst as the alert
        # bounce() no-ops unless idle, so wait out the summon animation
        # (state == "summoning") before queuing the attention hop.
        QTimer.singleShot(
            int(kogane_animation.SUMMON_DURATION * 1000) + 30,
            self.face_widget.bounce)
        if not self._chat_open:
            self._open_panel_animated()

    # ── SPEECH BUBBLE QUEUE (max 3 pending; never shown during stealth) ─
    def _request_speech_bubble(self, message: str, conv_id: int | None):
        if self._active_bubble is not None or self._in_stealth_mode():
            if len(self._bubble_queue) < self._BUBBLE_MAX_QUEUE:
                self._bubble_queue.append((message, conv_id))
            else:
                print("[Kogane] speech bubble queue full — dropping", flush=True)
            return
        self._show_speech_bubble(message, conv_id)

    def _show_speech_bubble(self, message: str, conv_id: int | None):
        try:
            bubble = KoganeSpeechBubble()
            bubble.clicked.connect(lambda: self._on_bubble_clicked(conv_id))
            bubble.dismissed.connect(self._on_bubble_dismissed)
            bubble.show_extracted(message, self.face_widget)
            self._active_bubble = bubble
        except Exception as exc:
            print(f"[Kogane] speech bubble failed, falling back to panel: {exc}", flush=True)
            traceback.print_exc()
            self._active_bubble = None
            self._fallback_panel_announce()

    def _on_bubble_dismissed(self):
        self._active_bubble = None
        if self._bubble_queue and not self._in_stealth_mode():
            message, conv_id = self._bubble_queue.pop(0)
            QTimer.singleShot(250, lambda: self._show_speech_bubble(message, conv_id))

    def _on_bubble_clicked(self, conv_id: int | None):
        if conv_id is not None:
            self._load_conversation(conv_id)
        self._open_panel_animated()

    def _check_stealth_flush(self):
        """Flushes a bubble queued during stealth mode shortly after it
        ends — the only thing being polled is local Win32 window state,
        never the model (see SYSTEM_PROMPT: proactive triggers are limited
        to reminders/missed-reminders, no API-driven checks)."""
        if (self._bubble_queue and self._active_bubble is None
                and not self._in_stealth_mode()):
            message, conv_id = self._bubble_queue.pop(0)
            self._show_speech_bubble(message, conv_id)

    def _scroll_to_bottom(self):
        sb = self._scroll.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _is_at_bottom(self) -> bool:
        sb = self._scroll.verticalScrollBar()
        return sb.value() >= sb.maximum() - 4

    def _on_stream_chunk(self, text: str):
        if self._turn_active and self._turn_first_token_ms is None:
            self._turn_first_token_ms = (_time.time() - self._turn_t0) * 1000
        if self._stream_bubble is None:
            self._set_thinking(False)
            self._stream_bubble = MessageBubble("ai", "", streaming=True)
            self._stream_row = self._add_row(self._stream_bubble)
        was_at_bottom = self._is_at_bottom()
        self._stream_bubble.append_stream(text)
        if was_at_bottom:
            self._scroll_to_bottom()

    def _discard_stream_bubble(self):
        if self._stream_row is not None:
            try:
                self._stream_row.deleteLater()
            except RuntimeError:
                pass
        self._stream_bubble = None
        self._stream_row = None

    def _on_suggestion_clicked(self, text: str):
        """A starter-prompt pill sends immediately — unlike a clarify
        chip's "type it" flow (which only prefills for the player to
        edit), a starter suggestion has nothing to review first."""
        self._input.setPlainText(text)
        self._on_send()

    def _update_send_enabled(self):
        """Send is disabled whenever there's nothing TO send (empty input,
        no attachment) — distinct from _locked (disabled because Kogane
        is already mid-turn). Either reason disables it; both must clear
        for it to re-enable. EXCEPT (F0): while locked with a cancellable
        turn in flight, the button stays enabled — it's now Stop, not Send."""
        if self._locked:
            self._send_btn.setEnabled(self._current_cancel_flag is not None)
            return
        has_content = bool(self._input.toPlainText().strip()) or self._attachment is not None
        self._send_btn.setEnabled(has_content)
        self._send_btn.set_has_content(has_content)

    def _set_thinking(self, on: bool):
        self._locked = on
        if not on:
            # Reverts the moment streaming ends either way (success,
            # error, or a completed interrupt) — never leaves Stop showing
            # on a turn that's already over.
            self._current_cancel_flag = None
            self._send_btn.set_stoppable(False)
        self._update_send_enabled()
        self._send_btn.set_thinking(on)
        if on:
            self._thinking_wrap.show()
            self._typing_bubble.start()
            kogane_animation.BOB_SPEED = self._THINKING_BOB_SPEED
            if self._turn_active and self._turn_indicator_ms is None:
                self._turn_indicator_ms = (_time.time() - self._turn_t0) * 1000
        else:
            self._typing_bubble.stop()
            self._thinking_wrap.hide()
            kogane_animation.BOB_SPEED = self._DEFAULT_BOB_SPEED
        QTimer.singleShot(30, self._scroll_to_bottom)

    def _log_turn_telemetry(self):
        """Perceived-latency diagnostics (targets: indicator <200ms,
        first token <800ms, deterministic actions <500ms) — printed once
        per _on_send-originated turn, right when that turn finishes. Never
        fires for the unrelated screen-snip flow (see _turn_active)."""
        if not self._turn_active:
            return
        self._turn_active = False
        self._clear_process_status_line()
        t_complete = (_time.time() - self._turn_t0) * 1000
        # "ms" lives INSIDE each conditional, not appended unconditionally
        # in the f-string below — otherwise the n/a case prints "n/ams".
        indicator = (f"{self._turn_indicator_ms:.0f}ms" if self._turn_indicator_ms is not None
                     else "n/a")
        first_token = (f"{self._turn_first_token_ms:.0f}ms" if self._turn_first_token_ms is not None
                       else "n/a")
        line = (f"[Kogane] t_indicator={indicator} t_first_token={first_token} "
                f"t_complete={t_complete:.0f}ms")
        if self._turn_first_token_ms is not None and self._turn_first_token_ms > 800:
            info = _LAST_REQUEST_TELEMETRY
            if info:
                line += f" (slow first token — request was {info.get('schemas')} schemas, ~{info.get('chars')} chars)"
        print(line, flush=True)
        record_turn_latency(_LAST_TURN_FACTS["turn_type"], self._turn_first_token_ms,
                             t_complete, _LAST_TURN_FACTS["retries_used"],
                             _LAST_TURN_FACTS["model_used"])

    # ── ATTACHMENTS ───────────────────────────────────────────────────
    def _pick_attachment(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Attach a file", "",
            "Supported files (*.txt *.md *.py *.js *.html *.css *.json *.csv "
            "*.log *.pdf *.png *.jpg *.jpeg *.webp);;All files (*)")
        if not path:
            return
        att = read_attachment(path)
        if att["kind"] == "error":
            self._add_status(att["content"], persist=False)
            return
        att["path"] = path
        self._attachment = att
        self._attach_chip.setText(f"{att['name']}  ✕")
        self._attach_row.show()
        self._update_send_enabled()

    def _clear_attachment(self):
        self._attachment = None
        self._attach_row.hide()
        self._update_send_enabled()

    # ── VOICE INPUT (hold-to-talk) ───────────────────────────────────
    def _on_trigger_voice(self):
        """Fires once per Ctrl+Shift+V PRESS (native RegisterHotKey's
        NOREPEAT means this never re-fires while held — see
        _try_native_hotkeys). Starts the capture; the release (or the
        VOICE_MAX_SECONDS backstop) is what actually stops it — see
        _voice_poll_release / _stop_voice_recording."""
        if self._voice_recording:
            return
        if not self._chat_open:
            self._open_panel_animated()
        self._voice_recorder = _VoiceRecorder()
        try:
            self._voice_recorder.start()
        except Exception as exc:
            print(f"[Kogane] voice capture failed to start: {_fmt_err(exc)}", flush=True)
            self._voice_recorder = None
            self._add_status("I can't reach a microphone.", persist=False)
            return
        self._voice_recording = True
        self._voice_session_id += 1
        session_id = self._voice_session_id
        self._mic_glyph.show()
        self._input.setPlaceholderText("listening…")
        self.face_widget.bounce()
        self._voice_poll_timer.start()
        QTimer.singleShot(VOICE_MAX_SECONDS * 1000,
                           lambda sid=session_id: self._voice_autostop_fire(sid))

    def _voice_poll_release(self):
        if not self._voice_recording:
            self._voice_poll_timer.stop()
            return
        if not _voice_chord_held():
            self._stop_voice_recording()

    def _voice_autostop_fire(self, session_id: int):
        # A stale timer from an ALREADY-finished (released early) capture
        # firing VOICE_MAX_SECONDS later must be a no-op, never stop some
        # LATER, unrelated capture that happens to be in flight by
        # then — e.g. two quick voice commands within VOICE_MAX_SECONDS
        # of each other. self._voice_recording alone can't tell those
        # apart (it's just True either way); the session_id captured at
        # this timer's own creation can.
        if self._voice_recording and session_id == self._voice_session_id:
            print(f"[Kogane] voice capture hit the {VOICE_MAX_SECONDS}s cap", flush=True)
            self._stop_voice_recording()

    def _stop_voice_recording(self):
        if not self._voice_recording:
            return
        self._voice_recording = False
        self._voice_poll_timer.stop()
        self._mic_glyph.hide()
        self._input.setPlaceholderText("Ask anything…")
        recorder, self._voice_recorder = self._voice_recorder, None
        try:
            wav_path = recorder.stop_and_write_wav() if recorder is not None else None
        except Exception as exc:
            print(f"[Kogane] voice capture failed to stop cleanly: {_fmt_err(exc)}", flush=True)
            wav_path = None
        if wav_path is None:
            return
        self._fire_voice_transcription(wav_path)

    def _fire_voice_transcription(self, wav_path: str):
        """One-shot background transcription — same shape as
        _fire_title_request/_fire_summary_request: its own QThread,
        tracked in self._voice_jobs so it isn't collected mid-flight,
        never touching self._thread/self._worker (the main chat turn's
        bookkeeping). Timed and recorded into the SP1 latency stats as
        its own turn_type="voice" row (record_turn_latency is a
        standalone pure function — no shared _turn_active/_turn_t0
        state with a concurrent chat turn to collide with)."""
        thread = QThread(self)
        worker = _VoiceTranscribeWorker(wav_path)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)

        job = (thread, worker)
        self._voice_jobs.append(job)
        t0 = _time.time()

        def _cleanup_job():
            if job in self._voice_jobs:
                self._voice_jobs.remove(job)
            try:
                os.remove(wav_path)
            except OSError:
                pass

        def on_transcribed(text: str):
            record_turn_latency("voice", None, (_time.time() - t0) * 1000, 0, WHISPER_MODEL)
            self._on_voice_transcribed(text)
            _cleanup_job()

        def on_error(msg: str):
            record_turn_latency("voice", None, (_time.time() - t0) * 1000, 0, WHISPER_MODEL)
            self._add_status(msg, persist=False)
            _cleanup_job()

        worker.transcribed.connect(on_transcribed)
        worker.error.connect(on_error)
        worker.transcribed.connect(thread.quit)
        worker.error.connect(thread.quit)
        worker.transcribed.connect(worker.deleteLater)
        worker.error.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _on_voice_transcribed(self, text: str):
        text = text.strip()
        if not text:
            self._add_status("I didn't catch anything — try again?", persist=False)
            return
        existing = self._input.toPlainText()
        combined = f"{existing} {text}".strip() if existing.strip() else text
        self._input.setPlainText(combined)
        self._input.moveCursor(QTextCursor.End)
        self._update_send_enabled()
        self._input.setFocus()

    # ── SEND FLOW ─────────────────────────────────────────────────────
    def _on_send_btn_clicked(self):
        """The single send-button click target — while a cancellable turn
        is in flight the button IS Stop (F0), so a click here means
        'interrupt', not 'send'."""
        if self._current_cancel_flag is not None:
            self._on_stop_clicked()
        else:
            self._on_send()

    def _on_stop_clicked(self):
        if self._current_cancel_flag is None:
            return
        print("[Kogane] stop requested", flush=True)
        self._current_cancel_flag.set()
        # Reverts the moment streaming ends (in _set_thinking(False)) —
        # this only prevents a second click from firing twice.
        self._send_btn.setEnabled(False)

    def _on_send(self):
        text = self._input.toPlainText().strip()
        if self._locked:
            return
        if not text and self._attachment is None:
            return
        if not text:
            text = f"Look at the attached file."
        if len(text) > self._MAX_INPUT:
            text = text[:self._MAX_INPUT]
        self._turn_t0 = _time.time()
        self._turn_active = True
        self._turn_indicator_ms = None
        self._turn_first_token_ms = None
        self._last_process_text = None
        QTimer.singleShot(int(_SLOW_TURN_STATUS_THRESHOLD_S * 1000),
                           self._maybe_show_slow_turn_status)
        self._input.clear()
        self._clear_composer_draft()   # F1: a successful send retires the draft
        self._dispatch(text)

    def _on_send_btn_pressed(self):
        if self._send_btn_base_geo is None:
            self._send_btn_base_geo = self._send_btn.geometry()
        self._animate_send_btn_scale(0.92)

    def _on_send_btn_released(self):
        self._animate_send_btn_scale(1.0)

    def _animate_send_btn_scale(self, factor: float):
        base = self._send_btn_base_geo or self._send_btn.geometry()
        w = base.width() * factor
        h = base.height() * factor
        x = base.x() + (base.width() - w) / 2
        y = base.y() + (base.height() - h) / 2
        target = QRect(round(x), round(y), round(w), round(h))
        anim = QPropertyAnimation(self._send_btn, b"geometry")
        anim.setDuration(90)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.setEndValue(target)
        anim.start()
        self._send_scale_anim = anim

    def _dispatch(self, text: str):
        global _active_conv_id, _active_conv_summary, _pending_clarify, _rt_awaiting_identify_name
        # A new message always cancels an unanswered ClarifyChoice picker
        # cleanly (never a zombie widget, never silently treated as an
        # answer to it — ClarifyChoice only resolves via click/keyboard on
        # the widget itself, never free text).
        self._cancel_pending_clarify_choice("new message sent")
        # P4: a typed answer to a just-asked clarify question — resolved
        # deterministically (same principle as the P2 Change flow below:
        # one specific expected answer needs no model round-trip).
        if _pending_clarify is not None:
            pending = _pending_clarify
            if pending.get("kind") == "correction":
                # CORRECTION HANDLING (IDENTIFY-CAPTURE OVERREACH +
                # CORRECTION MISROUTE ticket, item 2): generalized
                # _pending_clarify slot — set by _run_hard_grounding and
                # tool_play_music (see their own notes). A matching "no
                # X"/"not X"/"i meant X"/"wrong, X"/"actually X" re-runs
                # the LAST active tool with X substituted, never routed
                # through the model (which read "no davido" as a vague
                # new turn and degraded to the recently-played fallback
                # — the reported bug). A non-matching message leaves the
                # slot armed (single-slot, cheap, naturally overwritten
                # by the next real grounding/play_music action) and
                # falls through to normal routing below.
                entity = (_match_correction_with_entity(text)
                          if self._attachment is None and not self._last_vision_b64
                          else None)
                if entity is not None:
                    _pending_clarify = None
                    print(f"[Kogane] correction: {pending['tool']} re-run "
                          f"with entity={entity!r}", flush=True)
                    if pending["tool"] == "grounding":
                        self._dispatch_identify_name_to_grounding(text, entity)
                    elif pending["tool"] == "open_app":
                        self._dispatch_open_app_correction(
                            text, entity, pending.get("original_query", ""))
                    else:
                        self._dispatch_play_music_fastpath(f"play {entity}")
                    return
            else:
                # PENDING-INTENT STATE — TOPIC CHANGE: an explicit topic
                # change (this message strongly matches ANOTHER tool's own
                # gate keywords, e.g. "play burna boy" while compose_email
                # is waiting for an email address) drops the pending clarify
                # SILENTLY rather than force-feeding an unrelated message as
                # if it answered the question — never misrouted as
                # "<other tool's request> answered the clarify". Falls
                # through to the normal routing below for this message.
                other_gate_hit = _match_gated_tool_names(text) - {pending["tool"]}
                if other_gate_hit:
                    print(f"[Kogane] pending intent expired (topic change: "
                          f"{sorted(other_gate_hit)})", flush=True)
                    _pending_clarify = None
                else:
                    _pending_clarify = None
                    db_append("user", text)
                    self._add_message("user", text)
                    merged_args = dict(pending["other_args"])
                    merged_args[f"{pending['param']}_answer"] = text
                    assumption_out, undo_out = [], []
                    result = _run_tool(pending["tool"], merged_args, self._on_tool_status,
                                        self._on_reminder_requested,
                                        assumption_out=assumption_out, undo_out=undo_out)
                    # FIX A: `result` can now be a ToolAmbiguous (e.g. a
                    # FIX D typed answer that's itself still a tie) — the
                    # "in" check below requires a str, so it must run
                    # only on the ordinary-string branch.
                    if isinstance(result, str) and "didn't catch a time" in result:
                        # Still ambiguous — re-arm so the player can just retry.
                        _pending_clarify = pending
                    self._render_direct_tool_result(result)
                    return
        # P2 'Change' flow: a reminder-time clarify is pending — this
        # message answers THAT, deterministically, never through the
        # model (a single clock-time expression needs no model round-trip).
        if self._pending_reminder_change is not None:
            pending = self._pending_reminder_change
            self._pending_reminder_change = None
            self._input.setPlaceholderText("Ask anything…")
            db_append("user", text)
            self._add_message("user", text)
            ok, result_text, new_rid = _apply_reminder_time_change(
                pending["rid"], pending["message"], text)
            if not ok:
                # Still ambiguous — re-arm the SAME pending state so the
                # player can just try again without re-clicking Change.
                self._pending_reminder_change = pending
            display, _ = _pop_undo_tag(result_text)
            display = _strip_ok(display)
            self._add_message("ai", display)
            db_append("assistant", display)
            if ok and new_rid is not None:
                new_fire_at, new_message = db_get_reminder(new_rid) or (None, pending["message"])
                if new_fire_at is not None:
                    ms = max(int((new_fire_at - datetime.now()).total_seconds() * 1000), 0)
                    self._on_reminder_requested(ms, f"{new_rid}|{new_message}")
                self._show_undo_toast("set_reminder", str(new_rid), "Reminder updated")
            return
        self._last_dispatched_text = text   # F0: what Regenerate resends
        # SP1: "kogane stats" — zero UI, terminal + CSV only. Never touches
        # conversation_history/DB (a debug utility, not a real turn) so it
        # can't pollute a conversation's own summary/title generation.
        if _match_stats_fastpath(text) and self._attachment is None:
            print_session_latency_report()
            self._add_status("session latency report printed to the terminal",
                              persist=False)
            return

        # REVERSE IMAGE SEARCH FOR "WHO IS THIS" — CHAIN TO GROUNDING:
        # consumed here, before anything else, since it depends on STATE
        # from the previous turn rather than this message's own keywords.
        # Single-shot: cleared the instant it's checked, whether or not
        # this message actually reports a name back.
        if _rt_awaiting_identify_name:
            _rt_awaiting_identify_name = False
            name_report = _extract_identify_name_report(text)
            if name_report is not None and self._attachment is None:
                print(f"[Kogane] identify_capture: chaining {name_report!r} "
                      f"to grounding", flush=True)
                self._dispatch_identify_name_to_grounding(text, name_report)
                return

        # REVERSE IMAGE SEARCH FOR "WHO IS THIS": "who is this/he/she",
        # "what is this", "identify this", "find the source" — runs
        # INSTEAD of a vision call, but ONLY when a capture is actually
        # held (IDENTIFY-CAPTURE OVERREACH ticket). This USED TO fire on
        # the phrasing alone, "whether or not a capture is actually
        # held" — that was wrong: with Davido playing and nothing
        # snipped, "whos he" pre-empted grounding/context resolution
        # (the I2 inference rule — see SYSTEM_PROMPT's INFERENCE
        # section) and produced a bogus "Snip something first" nudge
        # instead of an answer about Davido. With no capture held, a
        # pronoun question isn't ABOUT a capture at all — it falls
        # through to the model, which resolves it from runtime context
        # (MUSIC line, last tool result, stored facts) and grounds it
        # normally. Checked before the vision-follow-up routing below so
        # it still takes priority over a normal vision answer whenever a
        # capture genuinely is held.
        if (_match_identify_capture_fastpath(text) and self._attachment is None
                and self._last_vision_b64 is not None):
            print("[Kogane] fast-path: identify_capture (capture_held=True)", flush=True)
            self._dispatch_identify_capture_fastpath(text)
            return

        # Instant fast path: a bare "next"/"pause"/"volume up"/... skips the
        # model round-trip entirely (only when there's no attachment/pending
        # screenshot in play — those change the player's intent).
        fastpath_action = _match_media_fastpath(text)
        if (fastpath_action is not None and self._attachment is None
                and not self._last_vision_b64):
            print(f"[Kogane] fast-path: {fastpath_action}", flush=True)
            self._dispatch_media_fastpath(text, fastpath_action)
            return

        if (_match_refresh_apps_fastpath(text) and self._attachment is None
                and not self._last_vision_b64):
            print("[Kogane] fast-path: refresh_app_index", flush=True)
            self._dispatch_refresh_apps_fastpath(text)
            return

        latest_video_name = _match_latest_video_fastpath(text)
        if (latest_video_name is not None and self._attachment is None
                and not self._last_vision_b64):
            print(f"[Kogane] fast-path: latest_video({latest_video_name!r})", flush=True)
            self._dispatch_latest_video_fastpath(text, latest_video_name)
            return

        retarget_query = _match_retarget_youtube_fastpath(text)
        if (retarget_query is not None and self._attachment is None
                and not self._last_vision_b64):
            print(f"[Kogane] fast-path: retarget_youtube({retarget_query!r})", flush=True)
            self._dispatch_play_video_fastpath(text, retarget_query)
            return

        site_search = _match_site_search_fastpath(text)
        if (site_search is not None and self._attachment is None
                and not self._last_vision_b64):
            site_key, query = site_search
            print(f"[Kogane] fast-path: site_search({site_key!r}, {query!r})", flush=True)
            self._dispatch_site_search_fastpath(text, site_key, query)
            return

        play_video_query = _match_play_video_fastpath(text)
        if (play_video_query is not None and self._attachment is None
                and not self._last_vision_b64):
            print(f"[Kogane] fast-path: play_video({play_video_query!r})", flush=True)
            self._dispatch_play_video_fastpath(text, play_video_query)
            return

        play_query = _match_play_music_fastpath(text)
        if (play_query is not None and self._attachment is None
                and not self._last_vision_b64):
            print(f"[Kogane] fast-path: play_music({play_query!r})", flush=True)
            self._dispatch_play_music_fastpath(text)
            return

        make_note = _match_make_note_fastpath(text)
        if (make_note is not None and self._attachment is None
                and not self._last_vision_b64):
            note_kind, note_payload = make_note
            print(f"[Kogane] fast-path: make_note({note_kind!r}, {note_payload!r})",
                  flush=True)
            self._dispatch_make_note_fastpath(text, note_kind, note_payload)
            return

        # TYPED FACTS + "ABOUT ME" RESOLUTION (FACT REVIEW): checked
        # before the generic chat path since both are zero-model-call
        # DB operations, not the kind of thing worth a round-trip.
        if (_match_about_me_fastpath(text) and self._attachment is None
                and not self._last_vision_b64):
            print("[Kogane] fast-path: about_me (fact review)", flush=True)
            self._dispatch_about_me_fastpath(text)
            return

        forget_n = _match_forget_fact_index_fastpath(text)
        if (forget_n is not None and self._attachment is None
                and not self._last_vision_b64):
            print(f"[Kogane] fast-path: forget_fact_index({forget_n!r})", flush=True)
            self._dispatch_forget_fact_index_fastpath(text, forget_n)
            return

        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)

        attachment = self._attachment
        self._clear_attachment()

        # Expire the held capture on turn-count alone before routing —
        # a capture also expires on replacement (_on_snip_result) and on
        # a new conversation (_new_conversation).
        if self._last_vision_b64 is not None:
            self._vision_turn_count += 1
            if self._vision_turn_count > _VISION_EXPIRY_TURNS:
                print(f"[Kogane] vision capture expired after "
                      f"{self._vision_turn_count} turns", flush=True)
                self._last_vision_b64 = None
                self._vision_turn_count = 0
        _sync_capture_runtime_state(self._last_vision_b64, self._vision_turn_count)

        vision_route = _classify_vision_followup(
            text, self._last_vision_b64, self._vision_turn_count)

        # MATH PATH: a bare "solve it"/"what's the answer" on a held
        # capture whose own transcript (the vision prompt's "transcribe
        # exactly first" rule) already contains a clean expression —
        # compute it deterministically instead of asking the vision
        # model to do mental math a second time. Only fires on that
        # clear form; anything else falls through to the normal vision
        # follow-up call unchanged.
        math_solve = None
        if vision_route == "vision":
            last_ai_text = next(
                (m["content"] for m in reversed(conversation_history)
                 if m.get("role") == "assistant"), "")
            math_solve = _match_math_solve_fastpath(text, last_ai_text)

        # F0 (Stop button): only the plain streaming ask_groq paths are
        # cancellable — a fresh Event per turn, threaded into ask_groq and
        # exposed via _run_async so the send button can flip to Stop and
        # the click handler knows where to signal. Vision/attachment-image
        # calls (a single non-streaming _groq_vision call) and the
        # "expired capture" stub aren't meaningfully interruptible, so
        # cancel_flag stays None for those — the button just won't offer
        # Stop during them.
        cancel_flag = None
        if attachment is not None and attachment["kind"] == "image":
            self._add_status(f"attached {attachment['name']}")
            self._add_file_card(attachment.get("path", ""))
            b64 = attachment["b64"]
            fn = lambda status_cb, reminder_cb, chunk_cb: ask_groq_with_image(text, b64)
        elif attachment is not None and attachment["kind"] == "text":
            self._add_status(f"attached {attachment['name']}")
            self._add_file_card(attachment.get("path", ""))
            model_content = (
                f"{text}\n\n[Attached file: {attachment['name']}]\n"
                f"```\n{attachment['content']}\n```"
            )
            cancel_flag = threading.Event()
            fn = lambda status_cb, reminder_cb, chunk_cb: ask_groq(
                text, model_content, status_cb, reminder_cb, chunk_cb, cancel_flag=cancel_flag)
        elif math_solve is not None:
            _expr, _ambiguous = math_solve
            _reset_turn_facts("fast-path")
            def fn(status_cb, reminder_cb, chunk_cb, _t=text, _e=_expr, _amb=_ambiguous):
                reply = _compute_math_reply(_e, _amb)
                conversation_history.append({"role": "user", "content": _t})
                conversation_history.append({"role": "assistant", "content": reply})
                return reply
        elif vision_route == "vision":
            b64 = self._last_vision_b64
            # Trimming (last _VISION_HISTORY_TURNS turns, text-only) now
            # happens inside _groq_vision itself (_trim_vision_history) —
            # slicing here would just be redundant, and this keeps the
            # cap enforced in exactly one place regardless of caller.
            fn = lambda status_cb, reminder_cb, chunk_cb: ask_groq_with_image(
                text, b64, conversation_history)
        elif vision_route == "expired":
            # Referenced a capture that's no longer held (expired or from a
            # prior conversation) — never answer from stale context.
            _reset_turn_facts("fast-path")
            def fn(status_cb, reminder_cb, chunk_cb, _text=text):
                reply = ("I don't have that screen capture anymore — want "
                          "me to take a fresh one?")
                conversation_history.append({"role": "user", "content": _text})
                conversation_history.append({"role": "assistant", "content": reply})
                return reply
        else:
            cancel_flag = threading.Event()
            fn = lambda status_cb, reminder_cb, chunk_cb: ask_groq(
                text, text, status_cb, reminder_cb, chunk_cb, cancel_flag=cancel_flag)

        self._run_async(fn, self._on_reply, self._on_error, cancel_flag=cancel_flag)

    def _dispatch_identify_capture_fastpath(self, text: str):
        """'who is this/he/she', 'what is this', 'identify this', 'find
        the source' while a capture is held — reverse image search via
        Google Lens instead of a vision guess (see tool_identify_
        capture's own note on why: vision models decline to identify
        real people and describe them instead, and a guessed identity
        from appearance is the highest-fabrication-risk output there
        is). Runs INSTEAD of a vision call, never after one.

        The clipboard image copy happens HERE, on the GUI thread —
        QApplication.clipboard() is GUI-thread-affine (unlike
        tool_read_clipboard's pyperclip-based read, which has no Qt
        dependency and is safe off-thread) — never inside the async
        worker's fn (CLAUDE.md rule 4: workers never touch widgets)."""
        global _active_conv_id, _active_conv_summary, _rt_awaiting_identify_name
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")

        b64 = self._last_vision_b64
        if b64 is None:
            def fn(status_cb, reminder_cb, chunk_cb, _t=text):
                conversation_history.append({"role": "user", "content": _t})
                reply = "Snip something first and I'll look it up."
                return _finalize_turn_reply(reply, _t, [], [], path="fastpath")
            self._run_async(fn, self._on_reply, self._on_error)
            return

        clip_ok = True
        try:
            image = QImage.fromData(base64.b64decode(b64), "PNG")
            QApplication.clipboard().setImage(image)
        except Exception as exc:
            clip_ok = False
            print(f"[Kogane] identify_capture: clipboard copy failed: "
                  f"{_fmt_err(exc)}", flush=True)
        if clip_ok:
            _rt_awaiting_identify_name = True

        def fn(status_cb, reminder_cb, chunk_cb, _t=text, _clip_ok=clip_ok):
            conversation_history.append({"role": "user", "content": _t})
            result = tool_identify_capture(_clip_ok)
            return _finalize_turn_reply(_strip_ok(result), _t, [], [],
                                         turn_tool_calls=[("identify_capture", result)],
                                         path="fastpath", raw_for_log=result)

        self._run_async(fn, self._on_reply, self._on_error)

    def _dispatch_identify_name_to_grounding(self, text: str, name_report: str):
        """CHAIN TO GROUNDING: the player's reply to an identify_capture
        handoff ('it's KSI') reconstructed as an explicit lookup-form
        message ('who is KSI') so _classify_factual_entity reliably
        fires regardless of how the player actually phrased it, then
        run through the exact same _run_hard_grounding pipeline a normal
        'who is KSI' turn would get — a real, sourced answer, never a
        vision guess."""
        global _active_conv_id, _active_conv_summary
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")

        def fn(status_cb, reminder_cb, chunk_cb, _t=text, _name=name_report):
            conversation_history.append({"role": "user", "content": _t})
            reply = _run_hard_grounding(f"who is {_name}")
            if reply is None:
                reply = f"I couldn't find reliable information on {_name}."
            return _finalize_turn_reply(reply, _t, [], [], path="fastpath")

        self._run_async(fn, self._on_reply, self._on_error)

    def _dispatch_open_app_correction(self, text: str, entity: str, original_query: str):
        """LEARN FROM THE ANSWER (UNIVERSAL UNCERTAINTY CONTRACT ticket,
        item 5): "no, I meant X" after an open_app resolution re-runs
        open_app(X) directly — tool_open_app's own original_query
        handling both launches it and corrects the learned-cache mapping
        for the query that originally failed, so the SAME correction
        never needs the resolver call again either."""
        global _active_conv_id, _active_conv_summary
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")

        def fn(status_cb, reminder_cb, chunk_cb, _t=text, _entity=entity, _oq=original_query):
            conversation_history.append({"role": "user", "content": _t})
            result = tool_open_app(_entity, original_query=_oq)
            # FIX A: a corrected name ("no, I meant X") can itself resolve
            # ambiguously (e.g. X is still a tie) — this fast path bypasses
            # _run_tool entirely, so it needs its own guard rather than
            # relying on _run_tool's (see _arm_ambiguous_choice's note). No
            # model is even involved on this path, but the same rule
            # applies: never show the instruction text as a reply — end
            # the turn and let the picker speak for itself.
            if _arm_ambiguous_choice(result, "open_app"):
                return _AMBIGUOUS_SENTINEL
            return _finalize_turn_reply(_strip_ok(result), _t, [], [],
                                         turn_tool_calls=[("open_app", result)],
                                         path="fastpath", raw_for_log=result)

        self._run_async(fn, self._on_reply, self._on_error)

    def _dispatch_media_fastpath(self, text: str, action: str):
        global _active_conv_id, _active_conv_summary
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")
        fn = lambda status_cb, reminder_cb, chunk_cb: tool_media_control(action)
        self._run_async(fn, self._on_media_fastpath_reply, self._on_error)

    def _on_media_fastpath_reply(self, result: str):
        self._set_thinking(False)
        # OK-STRIP: tool_media_control's success path carries the internal
        # _OK_PREFIX marker (see ACTION_TOOLS) — every direct (non-_run_tool)
        # display site must strip it itself, same as _render_direct_tool_result.
        self._add_status(_strip_ok(result))
        self._log_turn_telemetry()

    def _dispatch_refresh_apps_fastpath(self, text: str):
        """A real outcome (index rebuilt, N apps found), not fleeting
        chatter — gets a real 'ai' bubble like play_music's fast path,
        not a status line like the media-control fast path above."""
        global _active_conv_id, _active_conv_summary
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")

        def fn(status_cb, reminder_cb, chunk_cb):
            conversation_history.append({"role": "user", "content": text})
            result = tool_refresh_app_index()
            # OK-STRIP: a fastpath calls its tool directly, bypassing
            # _run_tool's own strip — must strip _OK_PREFIX itself before
            # this ever reaches a bubble (the reported bug: raw "OK: " on
            # screen). turn_tool_calls still carries the raw result, same
            # as the model-driven path.
            return _finalize_turn_reply(_strip_ok(result), text, [], [],
                                         turn_tool_calls=[("refresh_app_index", result)],
                                         path="fastpath", raw_for_log=result)

        self._run_async(fn, self._on_reply, self._on_error)

    def _dispatch_play_music_fastpath(self, text: str):
        """Zero-model-call path for a bare 'play <query>' — unlike the
        media-control fast path above (a quiet status line), this starts
        actual playback and deserves the same treatment as any other
        substantive turn: a real "ai" bubble, persisted to DB, eligible
        for title/summary generation — so it's routed through _on_reply,
        not _on_media_fastpath_reply. Mirrors ask_groq's own
        append-then-_finalize_turn_reply bookkeeping so conversation_history
        ends up identical to what the short-circuited model path would
        have produced for the same request."""
        global _active_conv_id, _active_conv_summary
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")

        def fn(status_cb, reminder_cb, chunk_cb):
            conversation_history.append({"role": "user", "content": text})
            # ONE PARSER, BOTH PATHS (FAST-PATH BYPASSES KIND FORCING
            # ticket): this used to hardcode kind='track' regardless of
            # the phrase's own cue words ("play davidos latest album"
            # played a single track, never an album) — parse_music_intent
            # is the single source of truth for kind on BOTH the fast
            # path and the model path now.
            parsed = parse_music_intent(text)
            print(f"[Kogane] music intent: kind={parsed['kind']} "
                  f"query={parsed['query']!r} (path=fast)", flush=True)
            _remember_play_query(parsed["query"])
            result = tool_play_music(parsed["query"], parsed["kind"], status_cb)
            # OK-STRIP: see _dispatch_refresh_apps_fastpath's note — this is
            # the EXACT reported bug's own dispatch site ("Play Asake" -> a
            # raw "OK: " prefix on screen).
            return _finalize_turn_reply(_strip_ok(result), text, [], [],
                                         turn_tool_calls=[("play_music", result)],
                                         path="fastpath", raw_for_log=result)

        self._run_async(fn, self._on_reply, self._on_error)

    def _dispatch_play_video_fastpath(self, text: str, query: str):
        """Zero-model-call path for 'play <query with a video signal>'
        and the 'on youtube' retarget follow-up (YOUTUBE PLAY-VIDEO
        ticket, FIX A/B) — mirrors _dispatch_play_music_fastpath's own
        bookkeeping exactly, just calling play_video instead."""
        global _active_conv_id, _active_conv_summary
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")

        def fn(status_cb, reminder_cb, chunk_cb):
            conversation_history.append({"role": "user", "content": text})
            print(f"[Kogane] video intent: query={query!r} (path=fast)", flush=True)
            _remember_play_query(query)
            result = tool_play_video(query)
            return _finalize_turn_reply(_strip_ok(result), text, [], [],
                                         turn_tool_calls=[("play_video", result)],
                                         path="fastpath", raw_for_log=result)

        self._run_async(fn, self._on_reply, self._on_error)

    def _dispatch_make_note_fastpath(self, text: str, kind: str, payload: str):
        """THREE BUGS FROM ONE TURN: see _match_make_note_fastpath — a
        note request must never open_app('notepad') (Kogane can't type
        into another app's window), so it always writes a real file via
        create_document(doc_type=txt) instead."""
        global _active_conv_id, _active_conv_summary
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")

        if kind == "content":
            filename, content = _note_filename_stem(payload), payload
        elif kind == "topic" and _MY_DETAILS_TOPIC_RE.match(payload.strip()):
            # TYPED FACTS ticket item 2: "my details"/"about me" gets
            # real identity+preference facts, never the blank starter.
            filename, content = "my-details-notes", _details_note_content()
        elif kind == "topic":
            filename, content = _note_filename_stem(payload), _starter_note_content(payload)
        else:
            filename, content = "note", _starter_note_content("")

        def fn(status_cb, reminder_cb, chunk_cb):
            conversation_history.append({"role": "user", "content": text})
            result = tool_create_document(filename, content, "txt")
            # OK-STRIP: see _dispatch_play_music_fastpath's note.
            return _finalize_turn_reply(_strip_ok(result), text, [], [],
                                         turn_tool_calls=[("create_document", result)],
                                         path="fastpath", raw_for_log=result)

        self._run_async(fn, self._on_reply, self._on_error)

    def _dispatch_about_me_fastpath(self, text: str):
        """TYPED FACTS ticket item 5: "what do you know about me" ->
        every stored fact, grouped by kind, numbered — zero model
        round-trip (a DB read has nothing for the model to add), and
        sets _LAST_FACT_REVIEW_IDS so a follow-up "forget fact <n>"
        knows which row that number means."""
        global _active_conv_id, _active_conv_summary, _LAST_FACT_REVIEW_IDS
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")

        rows = db_list_facts_grouped()
        _LAST_FACT_REVIEW_IDS = [fid for fid, _k, _f, _s in rows]
        reply = _render_fact_review(rows)
        print(f"[Kogane] fact review: {len(rows)} fact(s) shown, grouped", flush=True)

        def fn(status_cb, reminder_cb, chunk_cb):
            conversation_history.append({"role": "user", "content": text})
            return _finalize_turn_reply(reply, text, [], [], turn_tool_calls=[],
                                         path="fastpath")

        self._run_async(fn, self._on_reply, self._on_error)

    def _dispatch_forget_fact_index_fastpath(self, text: str, n: int):
        """TYPED FACTS ticket item 5: "forget fact <n>" removes the fact
        at position n in the LAST shown review — this is how a leftover
        test artifact like "Name: D" gets cleaned without DB surgery."""
        global _active_conv_id, _active_conv_summary
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")

        if 1 <= n <= len(_LAST_FACT_REVIEW_IDS):
            fact_id = _LAST_FACT_REVIEW_IDS[n - 1]
            ok = db_delete_fact(fact_id)
            reply = f"Forgot fact {n}." if ok else f"Fact {n} was already gone."
        else:
            reply = ('I don\'t have a fact numbered that high — say "what do '
                      'you know about me" first to see the list.')

        def fn(status_cb, reminder_cb, chunk_cb):
            conversation_history.append({"role": "user", "content": text})
            return _finalize_turn_reply(reply, text, [], [], turn_tool_calls=[],
                                         path="fastpath")

        self._run_async(fn, self._on_reply, self._on_error)

    def _dispatch_site_search_fastpath(self, text: str, site_key: str, query: str | None):
        """'open amazon and search gaming controller' — act, don't offer:
        opens the site's own search results page directly, zero model
        round-trip, so there's no chance of the model narrating results
        and offering to open one (the reported bug) or inventing a dead
        product URL. A site named with NO genuine query (query is None
        — "search a youtube music video", bare "search youtube") asks
        what to search instead of letting the model reinterpret
        "<site> <content-word>" as a different service (the reported
        bug: opening YouTube Music for a plain YouTube search)."""
        global _active_conv_id, _active_conv_summary
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")

        def fn(status_cb, reminder_cb, chunk_cb):
            conversation_history.append({"role": "user", "content": text})
            if query is None:
                label = _SEARCH_SITE_LABELS.get(site_key, site_key.title())
                # UNBUDGETED CLARIFY ASK (pending_queue item 0), same fix
                # as _run_tool's own site_search resume branch — a search
                # query has no candidate list to offer, so it can't become
                # a ClarifyChoice picker, but it still must respect the
                # shared per-conversation budget rather than risk asking
                # forever across repeated bare "search <site>" turns.
                if _clarify_budget_exhausted(_active_conv_id):
                    print(f"[Kogane] site_search: clarify budget spent — opening "
                          f"{label}'s homepage instead of asking again", flush=True)
                    opened = tool_open_url(_site_homepage_url(site_key))
                    if opened.startswith(_OK_PREFIX):
                        reply = (f"{_OK_PREFIX}I still don't have a search term — "
                                 f"opening {label} so you can search from there. "
                                 + opened[len(_OK_PREFIX):])
                    else:
                        reply = opened
                    return _finalize_turn_reply(_strip_ok(reply), text, [], [],
                                                 turn_tool_calls=[("open_url", reply)],
                                                 path="fastpath", raw_for_log=reply)
                reply = _request_clarify("site_search", "query",
                                          f"Search {label} for what?", {"site_key": site_key})
                return _finalize_turn_reply(reply, text, [], [], path="fastpath")
            url = _build_site_search_url(site_key, query)
            result = tool_open_url(url)
            # OK-STRIP: see _dispatch_play_music_fastpath's note.
            return _finalize_turn_reply(_strip_ok(result), text, [], [],
                                         turn_tool_calls=[("open_url", result)],
                                         path="fastpath", raw_for_log=result)

        self._run_async(fn, self._on_reply, self._on_error)

    def _dispatch_latest_video_fastpath(self, text: str, name: str):
        """'open ksi's most recent youtube video' — act, don't offer: opens
        the channel's own /videos tab (newest-first), zero model round-trip,
        so there's no chance of the model opening the channel HOMEPAGE (the
        reported bug) or inventing a specific video URL from a search
        snippet. Reply wording always matches what actually opened — see
        tool_open_latest_video."""
        global _active_conv_id, _active_conv_summary
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation(_make_title(text))
            _active_conv_summary = ""
        db_append("user", text)
        self._add_message("user", text)
        self._set_thinking(True)
        _reset_turn_facts("fast-path")

        def fn(status_cb, reminder_cb, chunk_cb):
            conversation_history.append({"role": "user", "content": text})
            result = tool_open_latest_video(name)
            # OK-STRIP: see _dispatch_play_music_fastpath's note.
            return _finalize_turn_reply(_strip_ok(result), text, [], [],
                                         turn_tool_calls=[("open_latest_video", result)],
                                         path="fastpath", raw_for_log=result)

        self._run_async(fn, self._on_reply, self._on_error)

    def _on_reply(self, reply: str):
        if reply == _SNIP_SENTINEL:
            # keep locked — the snip flow will unlock on completion/cancel
            self._start_snip(from_tool=True)
            return
        if reply == _AMBIGUOUS_SENTINEL:
            # FIX A: the turn ended the instant the picker armed — no
            # model text was ever generated (see _arm_ambiguous_choice's
            # note), so there is nothing to sanitize or render as a
            # narration bubble, only the picker itself.
            self._set_thinking(False)
            self._add_clarify_choice()
            self._log_turn_telemetry()
            return
        self._set_thinking(False)
        reply, file_paths = _pop_file_tags(reply)
        reply, assumption_text = _pop_assume_tag(reply)
        reply, undo_ref = _pop_undo_tag(reply)
        reply, confirm_tool = _pop_confirm_tag(reply)
        reply, need_param = _pop_need_param_tag(reply)
        reply, was_interrupted = _pop_interrupted_tag(reply)
        reply, verify_infos = _pop_verify_tags(reply)
        if self._stream_bubble is not None:
            # Completion pipeline already cleaned `reply`; swap the live
            # plain-text bubble for a single final rich-text render —
            # never a second bubble stacked under the streamed one.
            self._stream_bubble.finalize_stream(reply)
            self._stream_bubble = None
            self._stream_row = None
        else:
            self._add_message("ai", reply)
        db_append("assistant", reply)
        for _path in file_paths:
            self._add_file_card(_path)
        if assumption_text:
            tool_name, ref = undo_ref if undo_ref else ("", "")
            self._add_assumption_chip(assumption_text, tool_name, ref)
        if undo_ref and _tool_is_reversible(undo_ref[0]):
            label = _UNDO_TOAST_LABELS.get(undo_ref[0], "Done")
            self._show_undo_toast(undo_ref[0], undo_ref[1], label)
        if confirm_tool and _pending_confirm is not None:
            self._add_confirm_bar(confirm_tool)
        if need_param and _pending_clarify is not None:
            self._add_clarify_prompt(need_param)
        # UNCONDITIONAL — never gated on anything popped from `reply`: a
        # ToolAmbiguous armed _pending_clarify_choice directly in the round
        # loop, so the picker renders whenever that flag is set, regardless
        # of what the model's own text said (see ToolAmbiguous's note).
        self._add_clarify_choice()
        if was_interrupted:
            self._add_interrupted_meta(self._last_dispatched_text)
        self._log_turn_telemetry()
        # Deferred to the next event-loop turn: starting a new QThread here
        # synchronously, while still inside this worker thread's own
        # response_ready -> thread.quit()/deleteLater() signal chain,
        # crashed the interpreter (verified: the exact same call works fine
        # called directly, only crashes when nested in this callback).
        conv_id, reply_text = _active_conv_id, reply
        QTimer.singleShot(0, lambda: self._maybe_fire_title(conv_id, reply_text))
        QTimer.singleShot(0, lambda: self._fire_summary_request(conv_id))
        for _kind, _exe_hint, _label, _before, _install_dir, _exe_basename in verify_infos:
            QTimer.singleShot(
                0, lambda k=_kind, h=_exe_hint, l=_label, b=_before,
                          d=_install_dir, x=_exe_basename:
                    self._start_launch_verification(k, h, l, b, d, x))

    def _maybe_fire_title(self, conv_id: int | None, assistant_reply: str):
        # Only the very first exchange earns a title call — never spend
        # one on a conversation that only has a single message so far.
        if conv_id is None or db_message_count(conv_id) != 2:
            return
        user_msgs = [m["content"] for m in db_load_messages(conv_id)
                     if m["role"] == "user"]
        if not user_msgs:
            return
        self._fire_title_request(conv_id, user_msgs[0], assistant_reply)

    def _fire_title_request(self, conv_id: int, user_msg: str, assistant_msg: str):
        """One-shot background title generation. Deliberately does NOT use
        self._thread/self._worker (those track the foreground chat reply) —
        a title call must never be cancelled by, or block, the next chat
        turn. Falls back to the existing truncated-prompt title on failure."""
        def fn(status_cb, reminder_cb, chunk_cb):
            prompt = ("Write a 3-5 word title for this exchange. Title case. "
                      "No quotes, no punctuation. Reply with ONLY the title.")
            msgs = [
                {"role": "user", "content": user_msg},
                {"role": "assistant", "content": assistant_msg},
                {"role": "user", "content": prompt},
            ]
            r = _effective_chat_client().chat.completions.create(
                model=CHAT_MODEL, messages=msgs, max_tokens=200,
                timeout=GROQ_TIMEOUT_S)
            # CHAT_MODEL (gpt-oss) is a reasoning model — a small max_tokens
            # budget can be entirely consumed by hidden chain-of-thought,
            # leaving no room for the visible title. Give it headroom, and
            # strip any chain-of-thought that leaks into visible content.
            return strip_leaked_reasoning((r.choices[0].message.content or "").strip())

        thread = QThread(self)
        worker = GroqWorker(fn)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)

        job = (thread, worker)
        self._title_jobs.append(job)

        def _cleanup_job():
            if job in self._title_jobs:
                self._title_jobs.remove(job)

        def on_title(raw: str):
            title = raw.strip().strip("\"'").replace("\n", " ").strip()
            title = title[:40].rstrip()
            if title:
                db_update_conversation_title(conv_id, title)
                print(f"[Kogane] AI title set for conversation {conv_id}: {title!r}",
                      flush=True)
            else:
                print(f"[Kogane] title generation returned empty — keeping prompt title",
                      flush=True)
            _cleanup_job()

        def on_title_error(msg: str):
            print(f"[Kogane] title generation failed, keeping prompt title: {msg}",
                  flush=True)
            _cleanup_job()

        worker.response_ready.connect(on_title)
        worker.error.connect(on_title_error)
        worker.response_ready.connect(thread.quit)
        worker.error.connect(thread.quit)
        worker.response_ready.connect(worker.deleteLater)
        worker.error.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        print(f"[Kogane] firing background title request for conversation {conv_id}",
              flush=True)
        thread.start()

    def _start_launch_verification(self, kind: str, exe_hint: str | None,
                                    label: str | None, before: dict,
                                    install_dir: str | None = None,
                                    exe_basename: str | None = None):
        """Second-layer proof an open_app/open_url/compose_email/.ics/
        file-card launch actually opened something — see LaunchVerifier.
        Fired right after the launch-tense reply is already showing, so
        the _LAUNCH_VERIFY_DELAY_S wait never delays that reply (two-phase
        honesty: immediate display stays launch-tense, this is the
        confirm/fail status line that lands ~1.5s later — never a bubble
        edit, bubbles are final). install_dir/exe_basename (FORTNITE
        PROCESS-VERIFICATION ticket): real InstallLocation/exe data for
        a launcher-brokered target — see LaunchVerifier's poll mode."""
        thread = QThread(self)
        worker = LaunchVerifier(before, kind, exe_hint,
                                 install_dir=install_dir, exe_basename=exe_basename)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)

        job = (thread, worker)
        self._launch_verify_jobs.append(job)

        def _cleanup_job():
            if job in self._launch_verify_jobs:
                self._launch_verify_jobs.remove(job)

        def on_starting(_detail: str):
            self._add_status(f"{label or 'It'} is starting — this can take a moment.",
                              persist=False)

        def on_verified(ok: bool, detail: str):
            if ok:
                # D7 gold-dot treatment isn't built yet — silence IS the
                # success signal (the launch-tense reply already showed);
                # no status line duplicates what the bubble already said.
                print(f"[Kogane] launch verify OK: {kind} {detail}", flush=True)
                if kind == "open_app" and label and (install_dir or exe_basename):
                    _record_confirmed_launch(label, install_dir, exe_basename)
            else:
                print(f"[Kogane] launch verify FAILED: {kind} {detail}", flush=True)
                # Verify failures are class FAILURE — always shown, never
                # folded into status-line outcome dedup (that logic only
                # ever applies to a SUCCESSFUL tool result restated).
                fail_msg = ("The browser didn't take that link. Try again?"
                            if kind == "open_url" else
                            "that doesn't look like it opened. Want me to try another way?")
                self._add_status(fail_msg, persist=False)
            _cleanup_job()

        # REGRESSION FIX: on_verified/on_starting are plain closures, not
        # bound methods of a QObject — PyQt5 can't infer thread affinity
        # from them, so the default AutoConnection falls back to DIRECT,
        # running self._add_status (a widget mutation) on LaunchVerifier's
        # OWN worker thread instead of the GUI thread (rule 4 violation).
        # Silently produced no visible line either way since a Qt widget
        # touched off-thread typically just no-ops rather than crashing.
        # Explicit QueuedConnection forces delivery onto the GUI thread's
        # event loop, where it belongs.
        worker.starting.connect(on_starting, Qt.QueuedConnection)
        worker.verified.connect(on_verified, Qt.QueuedConnection)
        worker.verified.connect(thread.quit)
        worker.verified.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _fire_summary_request(self, conv_id: int | None):
        """Rolling-summary cadence (context diet, part 2): once the
        conversation has grown _SUMMARY_STEP messages past the
        _SUMMARY_WINDOW kept verbatim in context, fold the batch that just
        fell out into the stored per-conversation summary. Never blocks the
        send path — background only (rule 4); if a summary is already
        in-flight for this conversation, skip and let the next cadence
        point catch it rather than stack duplicate jobs. If this one fails,
        the previous summary is simply used again next time (no rollback
        needed — nothing was overwritten)."""
        if conv_id is None:
            return
        if any(j[2] == conv_id for j in self._summary_jobs):
            return
        count = db_message_count(conv_id)
        rng = _due_summary_slice(count)
        if rng is None:
            return
        start, end = rng
        ua_msgs = [m for m in db_load_messages(conv_id) if m["role"] in ("user", "assistant")]
        leaving = ua_msgs[start - 1:end]
        if not leaving:
            return
        prev_summary = db_get_conversation_summary(conv_id)
        exchange_text = "\n".join(f"{m['role']}: {m['content']}" for m in leaving)

        def fn(status_cb, reminder_cb, chunk_cb):
            prompt = ("Update this running summary of the conversation with "
                      "the new exchanges. Keep decisions, facts, names, open "
                      "tasks. ≤120 words.\n\n"
                      f"PREVIOUS SUMMARY:\n{prev_summary or '(none yet)'}\n\n"
                      f"NEW EXCHANGES:\n{exchange_text}")
            msgs = [{"role": "user", "content": prompt}]
            r = _effective_chat_client().chat.completions.create(
                model=CHAT_MODEL, messages=msgs, max_tokens=150,
                timeout=GROQ_TIMEOUT_S)
            return strip_leaked_reasoning((r.choices[0].message.content or "").strip())

        thread = QThread(self)
        worker = GroqWorker(fn)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)

        job = (thread, worker, conv_id)
        self._summary_jobs.append(job)

        def _cleanup_job():
            if job in self._summary_jobs:
                self._summary_jobs.remove(job)

        def on_summary(raw: str):
            summary = raw.strip()
            if summary:
                db_update_conversation_summary(conv_id, summary)
                global _active_conv_summary
                if _active_conv_id == conv_id:
                    _active_conv_summary = summary
                print(f"[Kogane] summary updated for conversation {conv_id} "
                      f"(messages {start}-{end}, {len(summary)} chars)", flush=True)
            else:
                print(f"[Kogane] summary generation returned empty — keeping previous",
                      flush=True)
            _cleanup_job()

        def on_summary_error(msg: str):
            print(f"[Kogane] summary generation failed, keeping previous: {msg}",
                  flush=True)
            _cleanup_job()

        worker.response_ready.connect(on_summary)
        worker.error.connect(on_summary_error)
        worker.response_ready.connect(thread.quit)
        worker.error.connect(thread.quit)
        worker.response_ready.connect(worker.deleteLater)
        worker.error.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        print(f"[Kogane] firing background summary request for conversation "
              f"{conv_id} (messages {start}-{end})", flush=True)
        thread.start()

    def _on_error(self, msg: str):
        self._set_thinking(False)
        if self._stream_bubble is not None:
            # A live bubble was mid-stream when the whole turn failed
            # (fallback also failed) — never leave it frozen half-written.
            self._discard_stream_bubble()
        self._add_message("ai", msg)
        self.face_widget.shake()
        self._log_turn_telemetry()

    def _clear_chat_view(self):
        # Layout: [0]=empty_state, [1]=stretch, [2..N-2]=rows, [N-1]=thinking
        while self._msg_layout.count() > 3:
            item = self._msg_layout.takeAt(2)
            if item.widget():
                item.widget().deleteLater()
        self._empty_state.show()
        self._last_bubble_role = None

    def _new_conversation(self):
        global _active_conv_id, _active_conv_summary, _last_turn_gated_names
        _active_conv_id = None
        _active_conv_summary = ""
        conversation_history.clear()
        _last_turn_gated_names = set()
        self._last_vision_b64 = None
        self._vision_turn_count = 0
        _sync_capture_runtime_state(self._last_vision_b64, self._vision_turn_count)
        self._clear_attachment()
        self._clear_chat_view()
        self._show_chat_page()
        self._input.clear()
        self._clear_composer_draft()   # F1: a fresh conversation starts with a clean composer

    # ── SCREEN SNIP ───────────────────────────────────────────────────
    def _start_snip(self, from_tool: bool = False):
        if self._locked and not from_tool:
            return
        if not self._chat_open:
            self._open_panel_animated()
        self.hide()
        self.face_widget.hide()  # keep Kogane out of her own screenshot
        QTimer.singleShot(200, self._selector.activate)

    def _on_snip_cancelled(self):
        self._set_thinking(False)
        self.show()
        self.face_widget.show()

    def _on_region_selected(self, x1, y1, x2, y2):
        self.show()
        self.face_widget.show()
        self._set_thinking(True)
        self._add_message("user", "screen capture")
        # SP1/SP5: the snip-initiate flow never went through _on_send, so
        # it was never part of the session latency stats — give it the
        # same turn timing so vision turns from a fresh snip (not just
        # follow-ups) show up as turn_type=vision.
        self._turn_t0 = _time.time()
        self._turn_active = True
        self._turn_indicator_ms = None
        self._turn_first_token_ms = None
        self._last_process_text = None

        # x1..y2 are LOGICAL (device-independent) coordinates from Qt's
        # high-DPI-scaled mouse events — ImageGrab/GDI on this DPI-aware
        # process want PHYSICAL pixels, so scale up by devicePixelRatio
        # first (see _logical_rect_to_physical) or a scaled display grabs
        # the wrong, smaller region.
        dpr = self._selector.devicePixelRatioF() or 1.0
        px1, py1, px2, py2 = _logical_rect_to_physical(x1, y1, x2, y2, dpr)

        # Grabbed on the GUI thread (cheap: a bounded-region PNG encode, no
        # network) so the b64 is available to stash on self once the vision
        # reply comes back — GroqWorker.response_ready only carries a str,
        # so it can't hand the b64 back through the async result itself.
        b64 = screen_to_b64(region=(px1, py1, px2, py2), dpr=dpr)

        def capture(status_cb, reminder_cb, chunk_cb):
            return ask_groq_vision(b64)

        self._run_async(capture, lambda reply: self._on_snip_result(reply, b64),
                         self._on_error)

    def _on_snip_result(self, reply: str, b64: str):
        global _active_conv_id, _active_conv_summary
        # BREVITY BY DEFAULT: strip filler BEFORE the math append below,
        # so a trailing "what would you like help with?" never ends up
        # stranded in the middle of the reply once the answer is bolted
        # on after it.
        reply = _strip_reply_filler(reply)
        # SP5 SINGLE-TURN SOLVE: a snipped equation is answered in this
        # same turn — never touches reply text with nothing arithmetic
        # in it (a describe-only capture is unchanged).
        reply = _maybe_append_math_solution(reply)
        if _active_conv_id is None:
            _active_conv_id = db_new_conversation("Screen reading")
            _active_conv_summary = ""
        db_append("user", "[Shared a screen capture]")
        db_append("assistant", reply)
        conversation_history.append(
            {"role": "user", "content": "[Shared a screen capture]"})
        conversation_history.append({"role": "assistant", "content": reply})
        if len(conversation_history) > _SUMMARY_WINDOW:
            del conversation_history[:len(conversation_history) - _SUMMARY_WINDOW]
        conv_id = _active_conv_id
        QTimer.singleShot(0, lambda: self._fire_summary_request(conv_id))
        self._last_vision_b64 = b64
        self._vision_turn_count = 0
        _sync_capture_runtime_state(self._last_vision_b64, self._vision_turn_count)
        self._set_thinking(False)
        self._add_message("ai", reply)
        self._log_turn_telemetry()

    # ── VISIBILITY / QUIT ─────────────────────────────────────────────
    def _toggle_visibility(self):
        if self._chat_open:
            self._close_panel_animated()
        else:
            self._open_panel_animated()

    def _do_quit(self):
        print_session_latency_report()
        self._stealth_poll_timer.stop()
        if self._active_bubble is not None:
            self._active_bubble.hide()
            self._active_bubble = None
        self.face_widget.dismiss()
        QTimer.singleShot(400, QApplication.quit)

    # ── EVENT FILTER (Enter to send) ──────────────────────────────────
    def eventFilter(self, obj, event):
        from PyQt5.QtCore import QEvent
        if obj is self._input and event.type() == QEvent.KeyPress:
            if (event.key() in (Qt.Key_Return, Qt.Key_Enter)
                    and not (event.modifiers() & Qt.ShiftModifier)):
                self._on_send()
                return True
            # NUMBERED-KEY SELECTION (UNIVERSAL UNCERTAINTY CONTRACT
            # ticket, item 4/5): 1-9 picks the matching chip on the
            # active clarify picker — gated on the composer being EMPTY
            # so ordinary typing (a number as part of a real sentence)
            # is never hijacked.
            if (_pending_clarify is not None and not self._input.toPlainText().strip()
                    and Qt.Key_1 <= event.key() <= Qt.Key_9):
                options = _pending_clarify.get("options") or []
                idx = event.key() - Qt.Key_1
                if idx < len(options):
                    self._on_clarify_option(_pending_clarify["tool"], options[idx])
                    return True
            # Same fallback for ClarifyChoice (1-5, 2-5 options only) —
            # the widget itself owns number/arrow/Enter/Esc when it holds
            # focus; this covers the composer still having focus instead.
            if (_pending_clarify_choice is not None and not self._input.toPlainText().strip()
                    and Qt.Key_1 <= event.key() <= Qt.Key_5):
                candidates = _pending_clarify_choice.get("candidates") or []
                idx = event.key() - Qt.Key_1
                if idx < len(candidates):
                    self._on_clarify_choice_selected(idx)
                    return True
        return super().eventFilter(obj, event)

    def paintEvent(self, _):
        pass


# ── SYSTEM TRAY ───────────────────────────────────────────────────────
def _setup_tray(window: KoganeWindow):
    if pystray is None:
        print("[Kogane] Skipping tray (pystray unavailable)", flush=True)
        return None
    try:
        img = PILImage.open(ICON_PATH).convert("RGBA")
    except Exception:
        img = PILImage.new("RGBA", (64, 64), (232, 168, 37, 255))

    menu = pystray.Menu(
        pystray.MenuItem("Show / Hide",      lambda: window._toggle_sig.emit()),
        pystray.MenuItem("Screen snip",      lambda: window._trigger_snip_sig.emit()),
        pystray.MenuItem("New conversation", lambda: window._new_conv_sig.emit()),
        pystray.MenuItem("History",          lambda: window._history_sig.emit()),
        pystray.MenuItem("Quit",             lambda: window._quit_sig.emit()),
    )
    icon = pystray.Icon("Kogane", img, "Kogane", menu)
    threading.Thread(target=icon.run, daemon=True).start()
    return icon


# ── HOTKEYS ───────────────────────────────────────────────────────────
# Preferred: Windows RegisterHotKey via a native event filter. The OS only
# wakes Kogane when the exact combo fires — NO keyboard hook, no
# per-keystroke Python overhead, no input lag in games. The `keyboard`
# library hook is only a fallback if native registration fails.

_WM_HOTKEY   = 0x0312
_MOD_CONTROL = 0x0002
_MOD_SHIFT   = 0x0004
_MOD_NOREPEAT = 0x4000
_VK_SPACE    = 0x20
_VK_S        = 0x53
_VK_V        = 0x56
_VK_CONTROL  = 0x11
_VK_SHIFT    = 0x10

def _voice_chord_held() -> bool:
    """GetAsyncKeyState poll for whether Ctrl+Shift+V is STILL held —
    NOT a hook (no per-keystroke callback, no game input lag risk per
    rule 6); only ever called from KoganeWindow._voice_poll_release,
    itself only running while a voice capture is actually in flight
    (bounded to at most VOICE_MAX_SECONDS). On any failure to read key
    state, assumes still-held rather than cutting the capture off
    early — VOICE_MAX_SECONDS remains the hard backstop either way, so
    the worst case is a few extra seconds of audio, never silent data
    loss."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        u32 = ctypes.windll.user32
        return all(u32.GetAsyncKeyState(vk) & 0x8000
                   for vk in (_VK_V, _VK_CONTROL, _VK_SHIFT))
    except Exception:
        return True

def _try_native_hotkeys(window: "KoganeWindow", app: QApplication) -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes
        import ctypes.wintypes
        from PyQt5.QtCore import QAbstractNativeEventFilter

        u32 = ctypes.windll.user32
        ok1 = u32.RegisterHotKey(None, 1, _MOD_CONTROL | _MOD_NOREPEAT, _VK_SPACE)
        ok2 = u32.RegisterHotKey(None, 2, _MOD_CONTROL | _MOD_SHIFT | _MOD_NOREPEAT, _VK_S)
        ok3 = u32.RegisterHotKey(None, 3, _MOD_CONTROL | _MOD_SHIFT | _MOD_NOREPEAT, _VK_V)
        if not (ok1 and ok2 and ok3):
            u32.UnregisterHotKey(None, 1)
            u32.UnregisterHotKey(None, 2)
            u32.UnregisterHotKey(None, 3)
            print("[Kogane] RegisterHotKey refused (combo in use?) — "
                  "falling back to keyboard hook", flush=True)
            return False

        class _HotkeyFilter(QAbstractNativeEventFilter):
            def nativeEventFilter(self, event_type, message):
                if event_type == b"windows_generic_MSG":
                    msg = ctypes.wintypes.MSG.from_address(int(message))
                    if msg.message == _WM_HOTKEY:
                        if msg.wParam == 1:
                            window._toggle_sig.emit()
                        elif msg.wParam == 2:
                            window._trigger_snip_sig.emit()
                        elif msg.wParam == 3:
                            window._trigger_voice_sig.emit()
                return False, 0

        window._native_hotkey_filter = _HotkeyFilter()   # keep a reference
        app.installNativeEventFilter(window._native_hotkey_filter)
        print("[Kogane] Native hotkeys registered (RegisterHotKey — "
              "no keyboard hook, game-safe)", flush=True)
        return True
    except Exception as exc:
        print(f"[Kogane] native hotkeys failed: {exc}", flush=True)
        return False

def _hotkey_thread(window: KoganeWindow):
    if keyboard is None:
        print("[Kogane] Skipping global hotkeys (keyboard unavailable)", flush=True)
        return
    try:
        keyboard.add_hotkey(HOTKEY,       lambda: window._toggle_sig.emit())
        keyboard.add_hotkey(HOTKEY_SNIP,  lambda: window._trigger_snip_sig.emit())
        keyboard.add_hotkey(HOTKEY_VOICE, lambda: window._trigger_voice_sig.emit())
        print("[Kogane] WARNING: using keyboard-hook fallback for hotkeys — "
              "may cause input lag in games", flush=True)
    except Exception as exc:
        print(f"[Kogane] hotkey registration failed: {exc}", flush=True)
        return
    keyboard.wait()


# ── KEY SETUP ─────────────────────────────────────────────────────────
def _show_key_dialog() -> str:
    try:
        import tkinter as tk
        from tkinter import simpledialog
        root = tk.Tk(); root.withdraw()
        root.attributes("-topmost", True)
        key = simpledialog.askstring(
            "Kogane — Setup",
            "GROQ_API_KEY not set.\n\nPaste your Groq API key:",
            parent=root,
        )
        root.destroy()
        return (key or "").strip()
    except Exception as exc:
        print(f"[Kogane] key dialog error: {exc}", flush=True)
        return ""

def _save_key_to_env(key: str):
    env_path = os.path.join(BASE_DIR, ".env")
    lines = []
    if os.path.exists(env_path):
        with open(env_path) as f:
            lines = f.readlines()
    lines = [l for l in lines if not l.startswith("GROQ_API_KEY=")]
    lines.insert(0, f"GROQ_API_KEY={key}\n")
    with open(env_path, "w") as f:
        f.writelines(lines)


_PROVIDER_LABELS = {"groq": "Groq", "openrouter": "OpenRouter"}


def _build_chat_client(provider: str):
    """Builds the client used for CHAT_MODEL calls (see CHAT_PROVIDER /
    PROVIDERS). CONFIRMED against the live groq SDK (1.5.0) source: every
    resource path it calls is hardcoded as "/openai/v1/..." appended to
    base_url (groq/resources/models.py, chat/completions.py) — Groq's own
    base_url is bare "https://api.groq.com", so THAT'S where the
    "/openai/v1" prefix actually comes from. Pointing the groq SDK's
    base_url at OpenRouter's already-prefixed root
    ("https://openrouter.ai/api/v1") does NOT raise — it silently builds
    "https://openrouter.ai/api/v1/openai/v1/chat/completions" and 404s
    (confirmed: OpenRouter's catch-all page came back instead of JSON).
    So any non-"groq" provider goes straight to the real OpenAI-compatible
    client, the `openai` package, guarded import since a plain
    `groq`-only install shouldn't need it for the default "groq"
    provider."""
    if provider == "groq":
        return groq_client   # identical to the pre-bridge single client
    cfg = PROVIDERS[provider]
    api_key = os.getenv(cfg["api_key_env"], "")
    if not api_key:
        print(f"[Kogane] WARNING: {cfg['api_key_env']} not set — "
              f"CHAT_PROVIDER={provider!r} requests will fail", flush=True)
    try:
        from openai import OpenAI
    except Exception as imp_exc:
        raise RuntimeError(
            f"CHAT_PROVIDER={provider!r} needs the openai package "
            f"(pip install openai): {imp_exc}") from imp_exc
    client = OpenAI(api_key=api_key, base_url=cfg["base_url"], max_retries=0)
    try:
        ids = [m.id for m in client.models.list().data]
        found = CHAT_MODEL in ids
        print(f"[Kogane] {_PROVIDER_LABELS.get(provider, provider)} model "
              f"check: {CHAT_MODEL!r} {'found' if found else 'NOT FOUND'} "
              f"in {len(ids)} listed models", flush=True)
    except Exception as exc:
        print(f"[Kogane] {provider} model-list check failed (non-fatal): "
              f"{_fmt_err(exc)}", flush=True)
    return client


# ── ENTRY POINT ───────────────────────────────────────────────────────
def main():
    global groq_client, chat_client, FONT_FAMILY

    api_key = GROQ_API_KEY
    if not api_key:
        api_key = _show_key_dialog()
        if not api_key:
            print("[Kogane] No API key — exiting", flush=True)
            sys.exit(1)
        _save_key_to_env(api_key)

    # ATTEMPT-LEVEL LATENCY AUDIT: the groq SDK defaults to max_retries=2 —
    # a SINGLE groq_client.chat.completions.create() call can silently
    # make up to 3 real HTTP attempts internally, each up to
    # GROQ_TIMEOUT_S, with the SDK's own backoff between them, entirely
    # invisible to our own timing/logging AND to our own 429-fallback/
    # self-heal retry logic (which never even sees the intermediate
    # failures — a plausible root cause of turns like the reported 18s
    # gpt-oss-20b round, which should take <1s). Disabled so Kogane's own
    # retry/fallback design (a single fail-fast primary attempt, then one
    # deliberate fallback-model attempt) is the ONLY retry layer, and
    # _timed_completions_create's per-attempt log lines account for 100%
    # of the wall-clock time a slow turn spends in the request path.
    groq_client = Groq(api_key=api_key, max_retries=0)
    chat_client = _build_chat_client(CHAT_PROVIDER)
    print(f"[Kogane] chat provider: {CHAT_PROVIDER} "
          f"(model={CHAT_MODEL}, fallback chain: "
          f"{' -> '.join(label for label, _, _ in [(CHAT_PROVIDER, None, CHAT_MODEL)] + _chat_fallback_chain())})",
          flush=True)

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    FONT_FAMILY = _load_font_family()
    app.setFont(_px_font(FS_BODY))
    print(f"[Kogane] QApplication.font() family = {app.font().family()!r}", flush=True)

    window = KoganeWindow()
    _setup_tray(window)
    if not _try_native_hotkeys(window, app):
        threading.Thread(target=_hotkey_thread, args=(window,), daemon=True).start()
    # Index building happens AFTER the window/tray icon already exist —
    # never delays the app appearing on screen (see start_app_index_build).
    start_app_index_build()

    sys.exit(app.exec_())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("\n[Kogane] FATAL:\n", flush=True)
        traceback.print_exc()
        try: input("Press Enter to exit…")
        except Exception: pass
        sys.exit(1)
