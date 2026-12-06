"""Claude Code adapter: ~/.claude/projects/<project>/<session>.jsonl -> Session and Stop records.

What the logs contain (worked out from real files, Claude Code 2.x, entrypoints cli and sdk-ts):
  - Usage limits and API failures are assistant entries with "isApiErrorMessage": true, model "<synthetic>",
    and "error": "rate_limit" (session/weekly/model limits, out of credits), "server_error" (can't reach the
    API, ECONNRESET, SSL), "authentication_failed" ("Not logged in") or "invalid_request" ("Prompt is too long").
  - Retries are {"type":"system","subtype":"api_error"} with retryAttempt/maxRetries; if the human speaks next,
    the retries never got through.
  - A human abort is a user text entry starting "[Request interrupted by user" (also "... for tool use]").
  - A turn that ended normally ends on an assistant entry with stop_reason "end_turn".
  - A turn that was cut off (process killed: lid closed, battery, network, app restart) leaves no marker: the
    last main-chain event before the next human prompt is a tool_use or a tool_result.
  - When a session is resumed, Claude Code may write a synthetic assistant "No response requested." (model
    "<synthetic>", not an error). It is skipped, so the event before it is the real turn ending.
  - Compactions are {"type":"system","subtype":"compact_boundary"} with compactMetadata.preTokens.
  - Usage is on assistant entries (message.usage), repeated across the entries of one streamed message, so it is
    de-duplicated by message.id. Subagent transcripts live in <session>/subagents/ and are not read here.
  - Not human: isMeta entries, compact summaries, tool results, task notifications ("origin"), slash-command
    echoes ("<command-name>", "<local-command-stdout>"). Conductor prepends "<system_instruction>...</...>"
    blocks to the user's first message; those blocks are stripped and the rest is the human text.
Claude Code keeps these logs for 30 days by default (cleanupPeriodDays), so the window is capped by retention.
"""
import glob
import json
import os
import re
from datetime import datetime, timezone

from honto.adapters.git_repo import identity
from honto.records import (API_ERROR, CONTEXT_FULL, CUT_OFF, ENDED, LIMIT, USER_ABORT, Session, Stop)

ROOT = os.path.expanduser("~/.claude/projects")
SYS_INSTR = re.compile(r"^\s*(?:<system_instruction>.*?</system_instruction>\s*)+", re.S)
ACTIVE_MIN = 30        # a session whose last event is this recent may still be running: its last turn is not judged


def parse_ts(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None
    except ValueError:
        return None


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _has_tool_result(content):
    return isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)


def human_text(e):
    """The human-typed text of a user entry, or None if the entry isn't a human prompt."""
    if e.get("type") != "user" or e.get("isMeta") or e.get("isCompactSummary") or e.get("origin") \
            or e.get("toolUseResult") is not None:
        return None
    content = (e.get("message") or {}).get("content")
    if _has_tool_result(content):
        return None
    t = SYS_INSTR.sub("", _text(content)).strip()
    if not t or t.startswith("<") or t.startswith("[Request interrupted") or t.startswith("Caveat:"):
        return None
    return t


def error_kind(e):
    text = _text((e.get("message") or {}).get("content"))
    if "Prompt is too long" in text:
        return CONTEXT_FULL, text
    if e.get("error") == "rate_limit" or re.search(r"\blimit\b.*resets|usage credits|hit your .*limit", text, re.I):
        return LIMIT, text
    return API_ERROR, text


def ctx_tokens(u):
    return u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)


def parse_session(path, now=None):
    """One main-transcript file -> (Session, [Stop]). Never returns message text beyond short fields in Stop."""
    now = now or datetime.now(timezone.utc)
    sid = os.path.splitext(os.path.basename(path))[0]
    s = Session(id=sid, source="claude-code", path=path, cwd=None)
    stops = []
    seen_ids = set()
    last = None          # (kind, ts, detail) of the last significant main-chain event
    last_text = None     # the agent's last prose since the human last spoke
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("isSidechain"):
                continue
            s.cwd = s.cwd or e.get("cwd")
            ts = parse_ts(e.get("timestamp"))
            if ts:
                s.start = s.start or ts
                s.end = ts
            t = e.get("type")
            if t == "assistant":
                m = e.get("message") or {}
                if e.get("isApiErrorMessage"):
                    kind, text = error_kind(e)
                    last = (kind, ts, text[:100])
                    continue
                if m.get("model") == "<synthetic>":
                    continue
                u, mid = m.get("usage"), m.get("id")
                if u and mid not in seen_ids:
                    seen_ids.add(mid)
                    c = ctx_tokens(u)
                    if c and not s.first_ctx:
                        s.first_ctx = c
                    s.peak_ctx = max(s.peak_ctx, c)
                txt = _text(m.get("content")).strip()
                if txt:
                    last_text = txt
                stop = m.get("stop_reason")
                last = (CUT_OFF if stop == "tool_use" else ENDED, ts, "")
            elif t == "system":
                st = e.get("subtype")
                if st == "compact_boundary":
                    s.compactions += 1
                elif st == "api_error":
                    err = e.get("error")
                    detail = err.get("formatted") or err.get("message") if isinstance(err, dict) else str(err or "")
                    last = (API_ERROR, ts, f"retries: {str(detail)[:80]}")
            elif t == "user":
                content = (e.get("message") or {}).get("content")
                if _has_tool_result(content):
                    last = (CUT_OFF, ts, "")
                    continue
                if _text(content).lstrip().startswith("[Request interrupted by user"):
                    last = (USER_ABORT, ts, "")
                    continue
                h = human_text(e)
                if h is None or not ts:
                    continue
                s.human_messages += 1
                if last and last[1]:
                    stops.append(Stop(session_id=sid, repo=None, ts=last[1], kind=last[0], detail=last[2],
                                      last_text=last_text, next_ts=ts, next_text=h))
                last, last_text = None, None
    # The session's final turn: only interruptions are recorded (nobody has spoken since), and only if the
    # session is clearly not still running.
    if last and last[1] and last[0] != ENDED and (now - last[1]).total_seconds() > ACTIVE_MIN * 60:
        stops.append(Stop(session_id=sid, repo=None, ts=last[1], kind=last[0], detail=last[2], last_text=last_text))
    return s, stops


def discover(root=ROOT, since=None):
    """Main transcripts (not subagent sidechains) modified since `since`."""
    out = []
    for f in glob.glob(os.path.join(root, "*", "*.jsonl")):
        try:
            if since and datetime.fromtimestamp(os.path.getmtime(f), timezone.utc) < since:
                continue
        except OSError:
            continue
        out.append(f)
    return sorted(out)


class Attributor:
    """Maps a session's working directory to a repo identity.

    1. the directory still exists: the identity of the git repo it is in;
    2. it was deleted (a removed worktree): the identity shared by ALL of its surviving sibling directories that are
       git repos (worktree managers such as Conductor keep a repo's worktrees side by side); a mixed parent like
       ~/src gives no answer;
    3. an audited repo's directory name is a component of the deleted path (weak; counted separately);
    4. otherwise unattributed.
    """

    def __init__(self, audited=None):
        self.audited = audited or {}     # identity -> main worktree path
        self.method = {}                 # cwd -> "exists" | "siblings" | "name" | None
        self.mains = dict(self.audited)  # identity -> a main worktree path that still exists
        self._parent = {}

    def _siblings(self, parent):
        if parent not in self._parent:
            ids = set()
            try:
                for d in os.listdir(parent)[:50]:
                    p = os.path.join(parent, d)
                    if os.path.exists(os.path.join(p, ".git")):
                        ident, main = identity(p)
                        if ident:
                            ids.add(ident)
                            self.mains.setdefault(ident, main)
            except OSError:
                pass
            ids.discard(None)
            self._parent[parent] = ids.pop() if len(ids) == 1 else None
        return self._parent[parent]

    def __call__(self, cwd):
        if not cwd:
            return None
        ident, main = identity(cwd)
        if ident:
            self.mains.setdefault(ident, main)
            self.method[cwd] = "exists"
            return ident
        ident = self._siblings(os.path.dirname(cwd.rstrip("/")))
        if ident:
            self.method[cwd] = "siblings"
            return ident
        parts = set(cwd.strip("/").split("/"))
        for ident, main in self.audited.items():
            if os.path.basename(main.rstrip("/")) in parts:
                self.method[cwd] = "name"
                return ident
        self.method[cwd] = None
        return None


def load(since, root=ROOT, audited=None, now=None):
    """All sessions active since `since`, attributed to repos.

    Returns (sessions, stops, info). info: "attribution" (sessions per method), "mains" ({identity: main worktree}),
    "coverage_start": the oldest log file's modification time. Logs older than retention are deleted, so weeks before
    coverage_start are incomplete and rates use only [max(since, coverage_start), now].
    """
    attr = Attributor(audited)
    sessions, stops = [], []
    oldest = None
    for f in discover(root):
        try:
            mt = datetime.fromtimestamp(os.path.getmtime(f), timezone.utc)
        except OSError:
            continue
        oldest = mt if oldest is None or mt < oldest else oldest
        if mt < since:
            continue
        s, st = parse_session(f, now=now)
        if not s.end or s.end < since:
            continue
        s.repo = attr(s.cwd)
        for x in st:
            x.repo = s.repo
        sessions.append(s)
        stops.extend(x for x in st if x.ts >= since)
    stats = {}
    for s in sessions:   # sessions per attribution method
        m = attr.method.get(s.cwd) or "unattributed"
        stats[m] = stats.get(m, 0) + 1
    return sessions, stops, {"attribution": stats, "mains": attr.mains,
                             "coverage_start": max(since, oldest) if oldest else since}
