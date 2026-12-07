#!/usr/bin/env python3
"""Read recent coding-agent session transcripts (compacted summaries + tail turns)
for a workspace, across Claude Code, Antigravity, Codex, OpenCode, and Gemini CLI.

Zero external dependencies (Python 3.9+ stdlib only). Strict read-only access.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import sys
from typing import Any, Callable, Iterable, Optional

DEFAULT_COMPACTS = 2
DEFAULT_TURNS = 30
DEFAULT_MAX_CHARS = 3500
DEFAULT_SUMMARY_CHARS = 12000

AGENTS = ("claude", "antigravity", "codex", "opencode", "gemini")

_SYSTEM_REMINDER_RE = re.compile(
    r"<system-reminder>.*?</system-reminder>", re.DOTALL | re.IGNORECASE
)
_ARTIFACT_NOTICE_RE = re.compile(
    r"<artifact-content-authored-by-others\s*/>\s*"
    r"(?:The summarized conversation included Artifact content[^\n]*\n)?",
    re.IGNORECASE,
)
_USER_REQUEST_RE = re.compile(
    r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL
)
_ENV_CTX_RE = re.compile(
    r"<(?:environment_context|ADDITIONAL_METADATA|CONTEXT_SUMMARY)>.*?"
    r"</(?:environment_context|ADDITIONAL_METADATA|CONTEXT_SUMMARY)>",
    re.DOTALL,
)


@dataclasses.dataclass
class Turn:
    role: str  # "user" | "assistant" | "compact" | "note"
    text: str
    timestamp: Optional[str] = None
    index: Optional[int] = None


@dataclasses.dataclass
class MemoryNote:
    name: str
    path: str
    mtime: str
    excerpt: str = ""


@dataclasses.dataclass
class SessionDigest:
    agent: str
    session_id: str
    path: str
    updated_at: str
    title: str = ""
    compacts: list[Turn] = dataclasses.field(default_factory=list)
    turns: list[Turn] = dataclasses.field(default_factory=list)
    memory_notes: list[MemoryNote] = dataclasses.field(default_factory=list)
    warnings: list[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class SessionInfo:
    agent: str
    session_id: str
    path: str
    mtime: float
    updated_at: str
    title: str = ""
    cwd_match: str = "exact"  # "exact" | "related"


def norm_path(p: str | pathlib.Path) -> str:
    try:
        return str(pathlib.Path(p).expanduser().resolve())
    except OSError:
        return os.path.normpath(os.path.expanduser(str(p)))


def fmt_mtime(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).astimezone().isoformat(
        timespec="seconds"
    )


def fmt_ms(ms: Optional[int | float]) -> Optional[str]:
    if not ms:
        return None
    sec = float(ms) / 1000.0 if float(ms) > 1e11 else float(ms)
    try:
        return fmt_mtime(sec)
    except (OverflowError, OSError, ValueError):
        return None


def truncate(text: str, limit: int) -> str:
    text = text.strip()
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n... [truncated {len(text) - limit} chars]"


def clean_boilerplate(text: str) -> str:
    text = _SYSTEM_REMINDER_RE.sub("", text)
    text = _ARTIFACT_NOTICE_RE.sub("", text)
    return text.strip()


def extract_text_blocks(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                t = item.get("type")
                if t in ("text", "input_text", "output_text", None) and isinstance(
                    item.get("text"), str
                ):
                    parts.append(item["text"])
        return "\n".join(p for p in parts if p)
    if isinstance(content, dict) and isinstance(content.get("text"), str):
        return content["text"]
    return ""


def paths_related(target_cwd: str, candidate_cwd: Optional[str]) -> Optional[str]:
    if not candidate_cwd:
        return None
    a = norm_path(target_cwd)
    b = norm_path(candidate_cwd)
    if a == b:
        return "exact"
    if b.startswith(a + os.sep) or a.startswith(b + os.sep):
        return "related"
    return None


def first_line(text: str, limit: int = 90) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s:
            return s[:limit] + ("..." if len(s) > limit else "")
    return ""


# ---------------------------------------------------------------------------
# Claude Code adapter
# ---------------------------------------------------------------------------


def _claude_home() -> pathlib.Path:
    return pathlib.Path(os.environ.get("CLAUDE_HOME", pathlib.Path.home() / ".claude"))


def _claude_encode_cwd(cwd: str) -> str:
    # Claude Code replaces path separators (and spaces/underscores/dots in some versions) with '-'.
    return re.sub(r"[^A-Za-z0-9-]", "-", norm_path(cwd))


def _claude_project_dirs(cwd: str) -> list[pathlib.Path]:
    projects = _claude_home() / "projects"
    if not projects.is_dir():
        return []
    encoded_exact = norm_path(cwd).replace("/", "-")
    encoded_loose = _claude_encode_cwd(cwd)
    matches: list[pathlib.Path] = []
    for cand in (projects / encoded_exact, projects / encoded_loose):
        if cand.is_dir() and cand not in matches:
            matches.append(cand)
    if not matches:
        # Fallback: normalized slug comparison
        want = re.sub(r"[^a-z0-9]", "", norm_path(cwd).lower())
        for d in sorted(projects.iterdir()):
            if d.is_dir() and re.sub(r"[^a-z0-9]", "", d.name.lower()) == want:
                matches.append(d)
    return matches


def list_claude(cwd: str, limit: int = 10) -> list[SessionInfo]:
    out: list[SessionInfo] = []
    for pdir in _claude_project_dirs(cwd):
        for f in pdir.glob("*.jsonl"):
            try:
                st = f.stat()
            except OSError:
                continue
            if st.st_size == 0:
                continue
            out.append(
                SessionInfo(
                    agent="claude",
                    session_id=f.stem,
                    path=str(f),
                    mtime=st.st_mtime,
                    updated_at=fmt_mtime(st.st_mtime),
                )
            )
    out.sort(key=lambda s: s.mtime, reverse=True)
    return out[:limit]


def read_claude(
    info: SessionInfo,
    compacts: int = DEFAULT_COMPACTS,
    turns: int = DEFAULT_TURNS,
    max_chars: int = DEFAULT_MAX_CHARS,
    summary_chars: int = DEFAULT_SUMMARY_CHARS,
) -> SessionDigest:
    path = pathlib.Path(info.path)
    digest = SessionDigest(
        agent="claude",
        session_id=info.session_id,
        path=str(path),
        updated_at=info.updated_at,
    )

    compact_indices: list[int] = []
    parsed_lines: list[tuple[int, dict[str, Any]]] = []

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for i, raw in enumerate(fh):
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if obj.get("isCompactSummary") or obj.get("type") == "summary":
                compact_indices.append(i)
            parsed_lines.append((i, obj))

    line_map = dict(parsed_lines)

    # Extract up to `compacts` most recent compact summaries.
    if compacts > 0 and compact_indices:
        for idx in compact_indices[-compacts:]:
            obj = line_map.get(idx, {})
            msg = obj.get("message") or {}
            text = extract_text_blocks(msg.get("content")) or str(
                obj.get("summary") or ""
            )
            text = clean_boilerplate(text)
            if text:
                digest.compacts.append(
                    Turn(
                        role="compact",
                        text=truncate(text, summary_chars),
                        timestamp=obj.get("timestamp"),
                        index=idx,
                    )
                )

    start_after = compact_indices[-1] if compact_indices else -1
    tail_turns: list[Turn] = []
    for i, obj in parsed_lines:
        if i <= start_after:
            continue
        if obj.get("isMeta") or obj.get("isCompactSummary"):
            continue
        msg = obj.get("message") or {}
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        text = clean_boilerplate(extract_text_blocks(msg.get("content")))
        if not text:
            continue
        if text.startswith("<local-command-caveat>") or text.startswith(
            "<command-name>"
        ):
            continue
        tail_turns.append(
            Turn(
                role=role,
                text=truncate(text, max_chars),
                timestamp=obj.get("timestamp"),
                index=i,
            )
        )

    if turns > 0 and len(tail_turns) > turns:
        tail_turns = tail_turns[-turns:]
    digest.turns = tail_turns

    if digest.turns:
        first_user = next((t.text for t in digest.turns if t.role == "user"), "")
        digest.title = first_line(first_user)

    # Recent memory notes in <project>/memory/
    mem_dir = path.parent / "memory"
    if mem_dir.is_dir():
        mem_files = sorted(
            (f for f in mem_dir.glob("*.md") if f.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        cutoff = info.mtime - 48 * 3600
        for mf in mem_files[:10]:
            try:
                mst = mf.stat()
            except OSError:
                continue
            excerpt = ""
            if mst.st_mtime >= cutoff or mf.name == "MEMORY.md":
                try:
                    excerpt = truncate(mf.read_text(encoding="utf-8", errors="replace"), 1200)
                except OSError:
                    excerpt = ""
            digest.memory_notes.append(
                MemoryNote(
                    name=mf.name,
                    path=str(mf),
                    mtime=fmt_mtime(mst.st_mtime),
                    excerpt=excerpt,
                )
            )

    return digest


# ---------------------------------------------------------------------------
# Antigravity adapter
# ---------------------------------------------------------------------------


def _antigravity_home() -> pathlib.Path:
    return pathlib.Path(
        os.environ.get("ANTIGRAVITY_HOME", pathlib.Path.home() / ".gemini" / "antigravity")
    )


def _file_mentions_cwd(path: pathlib.Path, cwd: str) -> bool:
    needle = norm_path(cwd).encode("utf-8")
    # Fast streaming scan in chunks so large transcripts don't load into RAM.
    overlap = len(needle) + 16
    prev = b""
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(256 * 1024)
                if not chunk:
                    return False
                if needle in (prev + chunk):
                    return True
                prev = chunk[-overlap:]
    except OSError:
        return False


def list_antigravity(
    cwd: str, limit: int = 10, exclude_session: Optional[str] = None
) -> list[SessionInfo]:
    brain = _antigravity_home() / "brain"
    if not brain.is_dir():
        return []
    candidates: list[tuple[float, pathlib.Path, pathlib.Path]] = []
    for conv_dir in brain.iterdir():
        if not conv_dir.is_dir():
            continue
        if exclude_session and conv_dir.name == exclude_session:
            continue
        log = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
        if not log.is_file():
            continue
        try:
            st = log.stat()
        except OSError:
            continue
        if st.st_size == 0:
            continue
        candidates.append((st.st_mtime, conv_dir, log))

    candidates.sort(key=lambda x: x[0], reverse=True)
    out: list[SessionInfo] = []
    # Inspect the 40 most recent conversations for workspace membership.
    for mtime, conv_dir, log in candidates[:40]:
        if _file_mentions_cwd(log, cwd):
            out.append(
                SessionInfo(
                    agent="antigravity",
                    session_id=conv_dir.name,
                    path=str(log),
                    mtime=mtime,
                    updated_at=fmt_mtime(mtime),
                )
            )
            if len(out) >= limit:
                break
    return out


def _read_jsonl_line(path: pathlib.Path, target_line: int) -> Optional[dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i == target_line:
                    return json.loads(line)
    except (OSError, json.JSONDecodeError):
        return None
    return None


def _clean_agy_user(text: str) -> str:
    m = _USER_REQUEST_RE.search(text)
    if m:
        return m.group(1).strip()
    return _ENV_CTX_RE.sub("", text).strip()


def read_antigravity(
    info: SessionInfo,
    compacts: int = DEFAULT_COMPACTS,
    turns: int = DEFAULT_TURNS,
    max_chars: int = DEFAULT_MAX_CHARS,
    summary_chars: int = DEFAULT_SUMMARY_CHARS,
) -> SessionDigest:
    log_path = pathlib.Path(info.path)
    full_path = log_path.with_name("transcript_full.jsonl")
    digest = SessionDigest(
        agent="antigravity",
        session_id=info.session_id,
        path=str(log_path),
        updated_at=info.updated_at,
    )

    checkpoints: list[tuple[int, dict[str, Any]]] = []
    entries: list[tuple[int, dict[str, Any]]] = []
    with log_path.open("r", encoding="utf-8", errors="replace") as fh:
        for i, raw in enumerate(fh):
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            t = obj.get("type")
            if t == "CHECKPOINT":
                checkpoints.append((i, obj))
            elif t in ("USER_INPUT", "PLANNER_RESPONSE"):
                entries.append((i, obj))

    if compacts > 0 and checkpoints:
        for idx, obj in checkpoints[-compacts:]:
            content = obj.get("content") or ""
            if obj.get("truncated_fields") and full_path.is_file():
                full_obj = _read_jsonl_line(full_path, idx)
                if full_obj and isinstance(full_obj.get("content"), str):
                    content = full_obj["content"]
            content = content.strip()
            if content:
                digest.compacts.append(
                    Turn(
                        role="compact",
                        text=truncate(content, summary_chars),
                        timestamp=obj.get("created_at"),
                        index=idx,
                    )
                )

    start_after = checkpoints[-1][0] if checkpoints else -1
    tail_turns: list[Turn] = []
    for idx, obj in entries:
        if idx <= start_after:
            continue
        t = obj.get("type")
        if t == "USER_INPUT":
            raw_content = obj.get("content") or ""
            if obj.get("truncated_fields") and full_path.is_file():
                full_obj = _read_jsonl_line(full_path, idx)
                if full_obj and isinstance(full_obj.get("content"), str):
                    raw_content = full_obj["content"]
            text = _clean_agy_user(raw_content)
            if text:
                tail_turns.append(
                    Turn(
                        role="user",
                        text=truncate(text, max_chars),
                        timestamp=obj.get("created_at"),
                        index=idx,
                    )
                )
        elif t == "PLANNER_RESPONSE":
            text = (obj.get("content") or "").strip()
            if text:
                tail_turns.append(
                    Turn(
                        role="assistant",
                        text=truncate(text, max_chars),
                        timestamp=obj.get("created_at"),
                        index=idx,
                    )
                )

    if turns > 0 and len(tail_turns) > turns:
        tail_turns = tail_turns[-turns:]
    digest.turns = tail_turns
    if digest.turns:
        first_user = next((t.text for t in digest.turns if t.role == "user"), "")
        digest.title = first_line(first_user)
    return digest


# ---------------------------------------------------------------------------
# Codex adapter
# ---------------------------------------------------------------------------


def _codex_home() -> pathlib.Path:
    return pathlib.Path(os.environ.get("CODEX_HOME", pathlib.Path.home() / ".codex"))


def _codex_session_meta(path: pathlib.Path) -> Optional[dict[str, Any]]:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for _ in range(10):
                line = fh.readline()
                if not line:
                    break
                obj = json.loads(line)
                if obj.get("type") == "session_meta" and isinstance(
                    obj.get("payload"), dict
                ):
                    return obj["payload"]
    except (OSError, json.JSONDecodeError):
        return None
    return None


def list_codex(cwd: str, limit: int = 10) -> list[SessionInfo]:
    sessions_dir = _codex_home() / "sessions"
    if not sessions_dir.is_dir():
        return []
    files: list[tuple[float, pathlib.Path]] = []
    for p in sessions_dir.rglob("rollout-*.jsonl"):
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_size > 0:
            files.append((st.st_mtime, p))
    files.sort(key=lambda x: x[0], reverse=True)

    exact: list[SessionInfo] = []
    related: list[SessionInfo] = []
    for mtime, p in files[:150]:
        meta = _codex_session_meta(p)
        if not meta:
            continue
        candidates = [meta.get("cwd")]
        roots = meta.get("runtime_workspace_roots")
        if isinstance(roots, list):
            candidates.extend(roots)
        best: Optional[str] = None
        for cand in candidates:
            rel = paths_related(cwd, cand)
            if rel == "exact":
                best = "exact"
                break
            if rel == "related" and best is None:
                best = "related"
        if not best:
            continue
        sid = str(meta.get("session_id") or meta.get("id") or p.stem)
        info = SessionInfo(
            agent="codex",
            session_id=sid,
            path=str(p),
            mtime=mtime,
            updated_at=fmt_mtime(mtime),
            cwd_match=best,
        )
        (exact if best == "exact" else related).append(info)
        if len(exact) >= limit:
            break
    return (exact + related)[:limit]


def read_codex(
    info: SessionInfo,
    compacts: int = DEFAULT_COMPACTS,
    turns: int = DEFAULT_TURNS,
    max_chars: int = DEFAULT_MAX_CHARS,
    summary_chars: int = DEFAULT_SUMMARY_CHARS,
) -> SessionDigest:
    path = pathlib.Path(info.path)
    digest = SessionDigest(
        agent="codex",
        session_id=info.session_id,
        path=str(path),
        updated_at=info.updated_at,
    )
    if info.cwd_match != "exact":
        digest.warnings.append(
            "Matched a parent/child directory rollout (no exact cwd match found)."
        )

    encrypted_compactions = 0
    all_turns: list[Turn] = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for i, raw in enumerate(fh):
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            otype = obj.get("type")
            pl = obj.get("payload")
            if not isinstance(pl, dict):
                continue
            if otype == "response_item":
                ptype = pl.get("type")
                if ptype == "compaction":
                    summary = pl.get("summary") or pl.get("content")
                    if isinstance(summary, str) and summary.strip():
                        digest.compacts.append(
                            Turn(
                                role="compact",
                                text=truncate(summary, summary_chars),
                                timestamp=obj.get("timestamp"),
                                index=i,
                            )
                        )
                    else:
                        encrypted_compactions += 1
                elif ptype == "message":
                    role = pl.get("role")
                    if role not in ("user", "assistant"):
                        continue
                    text = _ENV_CTX_RE.sub(
                        "", extract_text_blocks(pl.get("content"))
                    ).strip()
                    if not text or text.startswith("# AGENTS.md instructions"):
                        continue
                    all_turns.append(
                        Turn(
                            role=role,
                            text=truncate(text, max_chars),
                            timestamp=obj.get("timestamp"),
                            index=i,
                        )
                    )

    if compacts > 0 and len(digest.compacts) > compacts:
        digest.compacts = digest.compacts[-compacts:]
    elif compacts == 0:
        digest.compacts = []

    if encrypted_compactions:
        digest.warnings.append(
            f"Rollout contains {encrypted_compactions} encrypted Codex compaction item(s); showing readable turns."
        )

    if turns > 0 and len(all_turns) > turns:
        all_turns = all_turns[-turns:]
    digest.turns = all_turns
    if digest.turns:
        first_user = next((t.text for t in digest.turns if t.role == "user"), "")
        digest.title = first_line(first_user)
    return digest


# ---------------------------------------------------------------------------
# OpenCode adapter
# ---------------------------------------------------------------------------


def _opencode_home() -> pathlib.Path:
    return pathlib.Path(
        os.environ.get(
            "OPENCODE_HOME", pathlib.Path.home() / ".local" / "share" / "opencode"
        )
    )


def _opencode_connect(db_path: pathlib.Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
    conn.row_factory = sqlite3.Row
    return conn


def _opencode_schema(conn: sqlite3.Connection) -> Optional[str]:
    tables = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if {"session_v2", "session_message", "session_part"} <= tables:
        return "v2"
    if {"session", "message", "part"} <= tables:
        return "v1"
    return None


def list_opencode(cwd: str, limit: int = 10) -> list[SessionInfo]:
    db_path = _opencode_home() / "opencode.db"
    if not db_path.is_file():
        return []
    try:
        conn = _opencode_connect(db_path)
    except sqlite3.Error:
        return []
    try:
        schema = _opencode_schema(conn)
        if not schema:
            return []
        table = "session_v2" if schema == "v2" else "session"
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        dir_col = "directory" if "directory" in cols else None
        if not dir_col:
            return []
        title_col = "title" if "title" in cols else "''"
        upd_col = "time_updated" if "time_updated" in cols else "time_created"
        rows = conn.execute(
            f"SELECT id, {dir_col} AS directory, {title_col} AS title, {upd_col} AS updated "
            f"FROM {table} ORDER BY {upd_col} DESC LIMIT 200"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()

    exact: list[SessionInfo] = []
    related: list[SessionInfo] = []
    for r in rows:
        rel = paths_related(cwd, r["directory"])
        if not rel:
            continue
        upd = r["updated"] or 0
        sec = float(upd) / 1000.0 if float(upd) > 1e11 else float(upd)
        info = SessionInfo(
            agent="opencode",
            session_id=str(r["id"]),
            path=str(db_path),
            mtime=sec,
            updated_at=fmt_ms(upd) or "",
            title=str(r["title"] or ""),
            cwd_match=rel,
        )
        (exact if rel == "exact" else related).append(info)
        if len(exact) >= limit:
            break
    return (exact + related)[:limit]


def read_opencode(
    info: SessionInfo,
    compacts: int = DEFAULT_COMPACTS,
    turns: int = DEFAULT_TURNS,
    max_chars: int = DEFAULT_MAX_CHARS,
    summary_chars: int = DEFAULT_SUMMARY_CHARS,
) -> SessionDigest:
    db_path = pathlib.Path(info.path)
    digest = SessionDigest(
        agent="opencode",
        session_id=info.session_id,
        path=str(db_path),
        updated_at=info.updated_at,
        title=info.title,
    )
    try:
        conn = _opencode_connect(db_path)
    except sqlite3.Error as exc:
        digest.warnings.append(f"Could not open OpenCode DB: {exc}")
        return digest

    try:
        schema = _opencode_schema(conn)
        if schema == "v2":
            msgs = conn.execute(
                "SELECT id, type, seq, time_created, data FROM session_message "
                "WHERE session_id = ? AND type IN ('user', 'assistant', 'compaction') "
                "ORDER BY seq ASC",
                (info.session_id,),
            ).fetchall()
            parts_rows = conn.execute(
                "SELECT message_id, ordinal, type, data FROM session_part "
                "WHERE session_id = ? AND type = 'text' ORDER BY message_id, ordinal ASC",
                (info.session_id,),
            ).fetchall()
        elif schema == "v1":
            msgs = conn.execute(
                "SELECT id, NULL AS type, rowid AS seq, time_created, data FROM message "
                "WHERE session_id = ? ORDER BY rowid ASC",
                (info.session_id,),
            ).fetchall()
            parts_rows = conn.execute(
                "SELECT message_id, rowid AS ordinal, NULL AS type, data FROM part "
                "WHERE session_id = ? ORDER BY rowid ASC",
                (info.session_id,),
            ).fetchall()
        else:
            digest.warnings.append("Unsupported OpenCode DB schema.")
            return digest
    except sqlite3.Error as exc:
        digest.warnings.append(f"SQLite query error: {exc}")
        return digest
    finally:
        conn.close()

    parts_by_msg: dict[str, list[str]] = {}
    for pr in parts_rows:
        try:
            pdata = json.loads(pr["data"]) if pr["data"] else {}
        except json.JSONDecodeError:
            continue
        if pdata.get("type", "text") == "text" and isinstance(pdata.get("text"), str):
            parts_by_msg.setdefault(str(pr["message_id"]), []).append(pdata["text"])

    compact_turns: list[tuple[int, Turn]] = []
    chat_turns: list[tuple[int, Turn]] = []

    for m in msgs:
        mid = str(m["id"])
        seq = int(m["seq"])
        ts = fmt_ms(m["time_created"])
        try:
            mdata = json.loads(m["data"]) if m["data"] else {}
        except json.JSONDecodeError:
            mdata = {}
        mtype = m["type"] or mdata.get("role")

        if mtype == "compaction":
            summary = mdata.get("summary") or "\n".join(parts_by_msg.get(mid, []))
            if isinstance(summary, str) and summary.strip():
                compact_turns.append(
                    (
                        seq,
                        Turn(
                            role="compact",
                            text=truncate(summary, summary_chars),
                            timestamp=ts,
                            index=seq,
                        ),
                    )
                )
        elif mtype == "user":
            meta = mdata.get("metadata") if isinstance(mdata.get("metadata"), dict) else {}
            text = (
                meta.get("displayText")
                or "\n".join(parts_by_msg.get(mid, []))
                or extract_text_blocks(mdata.get("content"))
            )
            if isinstance(text, str) and text.strip():
                chat_turns.append(
                    (
                        seq,
                        Turn(
                            role="user",
                            text=truncate(text, max_chars),
                            timestamp=ts,
                            index=seq,
                        ),
                    )
                )
        elif mtype == "assistant":
            text = "\n".join(parts_by_msg.get(mid, [])) or extract_text_blocks(
                mdata.get("content")
            )
            if isinstance(text, str) and text.strip():
                chat_turns.append(
                    (
                        seq,
                        Turn(
                            role="assistant",
                            text=truncate(text, max_chars),
                            timestamp=ts,
                            index=seq,
                        ),
                    )
                )

    if compacts > 0 and compact_turns:
        digest.compacts = [t for _, t in compact_turns[-compacts:]]
    last_compact_seq = compact_turns[-1][0] if compact_turns else -1
    after = [t for seq, t in chat_turns if seq > last_compact_seq]
    if not after:
        after = [t for _, t in chat_turns]
    if turns > 0 and len(after) > turns:
        after = after[-turns:]
    digest.turns = after
    return digest


# ---------------------------------------------------------------------------
# Gemini CLI adapter (best-effort)
# ---------------------------------------------------------------------------


def _gemini_home() -> pathlib.Path:
    return pathlib.Path(os.environ.get("GEMINI_HOME", pathlib.Path.home() / ".gemini"))


def _gemini_project_dirs(cwd: str) -> list[pathlib.Path]:
    tmp = _gemini_home() / "tmp"
    if not tmp.is_dir():
        return []
    cwd_norm = norm_path(cwd)
    cwd_hash = hashlib.sha256(cwd_norm.encode("utf-8")).hexdigest()
    out: list[pathlib.Path] = []
    hashed = tmp / cwd_hash
    if hashed.is_dir():
        out.append(hashed)
    for d in sorted(tmp.iterdir()):
        if not d.is_dir() or d in out:
            continue
        marker = d / ".project_root"
        if marker.is_file():
            try:
                if paths_related(cwd_norm, marker.read_text().strip()) == "exact":
                    out.append(d)
            except OSError:
                continue
    return out


def list_gemini(cwd: str, limit: int = 10) -> list[SessionInfo]:
    out: list[SessionInfo] = []
    for pdir in _gemini_project_dirs(cwd):
        chats = pdir / "chats"
        if not chats.is_dir():
            continue
        for f in list(chats.glob("*.json")) + list(chats.glob("*.jsonl")):
            try:
                st = f.stat()
            except OSError:
                continue
            if st.st_size == 0:
                continue
            out.append(
                SessionInfo(
                    agent="gemini",
                    session_id=f.stem,
                    path=str(f),
                    mtime=st.st_mtime,
                    updated_at=fmt_mtime(st.st_mtime),
                )
            )
    out.sort(key=lambda s: s.mtime, reverse=True)
    return out[:limit]


def read_gemini(
    info: SessionInfo,
    compacts: int = DEFAULT_COMPACTS,
    turns: int = DEFAULT_TURNS,
    max_chars: int = DEFAULT_MAX_CHARS,
    summary_chars: int = DEFAULT_SUMMARY_CHARS,
) -> SessionDigest:
    path = pathlib.Path(info.path)
    digest = SessionDigest(
        agent="gemini",
        session_id=info.session_id,
        path=str(path),
        updated_at=info.updated_at,
    )
    raw_messages: list[dict[str, Any]] = []
    try:
        if path.suffix == ".jsonl":
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip():
                    raw_messages.append(json.loads(line))
        else:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict):
                raw_messages = data.get("messages") or data.get("history") or []
            elif isinstance(data, list):
                raw_messages = data
    except (OSError, json.JSONDecodeError) as exc:
        digest.warnings.append(f"Could not parse Gemini CLI chat: {exc}")
        return digest

    all_turns: list[Turn] = []
    for i, m in enumerate(raw_messages):
        if not isinstance(m, dict):
            continue
        raw_role = str(m.get("type") or m.get("role") or "").lower()
        if raw_role in ("user", "human"):
            role = "user"
        elif raw_role in ("gemini", "model", "assistant"):
            role = "assistant"
        elif raw_role in ("summary", "compaction"):
            role = "compact"
        else:
            continue
        text = extract_text_blocks(m.get("content") or m.get("parts") or m.get("text"))
        text = text.strip()
        if not text:
            continue
        if role == "compact":
            digest.compacts.append(
                Turn(
                    role="compact",
                    text=truncate(text, summary_chars),
                    timestamp=m.get("timestamp"),
                    index=i,
                )
            )
        else:
            all_turns.append(
                Turn(
                    role=role,
                    text=truncate(text, max_chars),
                    timestamp=m.get("timestamp"),
                    index=i,
                )
            )

    if compacts > 0 and len(digest.compacts) > compacts:
        digest.compacts = digest.compacts[-compacts:]
    elif compacts == 0:
        digest.compacts = []
    if turns > 0 and len(all_turns) > turns:
        all_turns = all_turns[-turns:]
    digest.turns = all_turns
    if digest.turns:
        first_user = next((t.text for t in digest.turns if t.role == "user"), "")
        digest.title = first_line(first_user)
    return digest


# ---------------------------------------------------------------------------
# Registry & formatting
# ---------------------------------------------------------------------------


def list_for_agent(
    agent: str, cwd: str, limit: int = 10, exclude_session: Optional[str] = None
) -> list[SessionInfo]:
    if agent == "claude":
        return list_claude(cwd, limit=limit)
    if agent == "antigravity":
        return list_antigravity(cwd, limit=limit, exclude_session=exclude_session)
    if agent == "codex":
        return list_codex(cwd, limit=limit)
    if agent == "opencode":
        return list_opencode(cwd, limit=limit)
    if agent == "gemini":
        return list_gemini(cwd, limit=limit)
    raise ValueError(f"Unknown agent: {agent}")


READERS: dict[str, Callable[..., SessionDigest]] = {
    "claude": read_claude,
    "antigravity": read_antigravity,
    "codex": read_codex,
    "opencode": read_opencode,
    "gemini": read_gemini,
}


def resolve_agents(raw: str) -> list[str]:
    aliases = {
        "all": list(AGENTS),
        "claude": ["claude"],
        "claude-code": ["claude"],
        "claudecode": ["claude"],
        "antigravity": ["antigravity"],
        "agy": ["antigravity"],
        "codex": ["codex"],
        "opencode": ["opencode"],
        "gemini": ["gemini"],
        "gemini-cli": ["gemini"],
    }
    key = raw.strip().lower()
    if key not in aliases:
        raise ValueError(
            f"Unknown agent '{raw}'. Choose from: all, {', '.join(AGENTS)}."
        )
    return aliases[key]


def render_markdown(digests: list[SessionDigest], cwd: str) -> str:
    if not digests:
        return f"No matching agent sessions found for workspace: {norm_path(cwd)}"

    blocks: list[str] = []
    for d in digests:
        lines: list[str] = [
            f"## {d.agent} — session `{d.session_id}`",
            f"- **Updated:** {d.updated_at}",
            f"- **Source:** `{d.path}`",
        ]
        if d.title:
            lines.append(f"- **Topic:** {d.title}")
        for w in d.warnings:
            lines.append(f"- **Note:** {w}")

        if d.compacts:
            lines.append(f"\n### Compacted Summaries ({len(d.compacts)})")
            for idx, c in enumerate(d.compacts, 1):
                header = f"#### Compact #{idx}"
                if c.index is not None:
                    header += f" (line/seq {c.index})"
                if c.timestamp:
                    header += f" [{c.timestamp}]"
                lines.append(header)
                lines.append(c.text)

        if d.turns:
            lines.append(f"\n### Recent Turns ({len(d.turns)})")
            for t in d.turns:
                label = t.role.upper()
                meta = f" #{t.index}" if t.index is not None else ""
                lines.append(f"\n**[{label}{meta}]**\n{t.text}")

        if d.memory_notes:
            lines.append(f"\n### Memory Notes ({len(d.memory_notes)})")
            for m in d.memory_notes:
                lines.append(f"- `{m.name}` (updated {m.mtime}) — `{m.path}`")
                if m.excerpt:
                    lines.append(f"  > {m.excerpt.replace(chr(10), chr(10) + '  > ')}")

        blocks.append("\n".join(lines))
    return "\n\n---\n\n".join(blocks)


def render_list(sessions: list[SessionInfo], cwd: str) -> str:
    if not sessions:
        return f"No matching agent sessions found for workspace: {norm_path(cwd)}"
    lines = [f"Matching sessions for `{norm_path(cwd)}`:"]
    for s in sessions:
        title = f" — {s.title}" if s.title else ""
        match_tag = "" if s.cwd_match == "exact" else f" [{s.cwd_match}]"
        lines.append(
            f"- **{s.agent}** `{s.session_id}` ({s.updated_at}){match_tag}{title}\n  `{s.path}`"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Inspect recent coding-agent session transcripts for a workspace."
    )
    p.add_argument(
        "--agent",
        default="all",
        help="Agent to inspect: all, claude, antigravity (agy), codex, opencode, gemini",
    )
    p.add_argument(
        "--cwd",
        default=os.getcwd(),
        help="Workspace directory to match sessions against (defaults to current directory).",
    )
    p.add_argument(
        "--list",
        action="store_true",
        help="List matching sessions instead of dumping transcript contents.",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=5,
        help="Max sessions per agent when using --list (default: 5).",
    )
    p.add_argument(
        "--session",
        help="Specific session ID (prefix match allowed) to inspect instead of the newest.",
    )
    p.add_argument(
        "--exclude-session",
        default=os.environ.get("ANTIGRAVITY_CONVERSATION_ID"),
        help="Session ID to skip (useful to avoid reading your own active Antigravity conversation).",
    )
    p.add_argument(
        "--compacts",
        type=int,
        default=DEFAULT_COMPACTS,
        help=f"Number of most recent compact summaries to include (default: {DEFAULT_COMPACTS}).",
    )
    p.add_argument(
        "--turns",
        type=int,
        default=DEFAULT_TURNS,
        help=f"Max trailing user/assistant turns to include (default: {DEFAULT_TURNS}).",
    )
    p.add_argument(
        "--max-chars",
        type=int,
        default=DEFAULT_MAX_CHARS,
        help=f"Max characters per turn (default: {DEFAULT_MAX_CHARS}).",
    )
    p.add_argument(
        "--summary-chars",
        type=int,
        default=DEFAULT_SUMMARY_CHARS,
        help=f"Max characters per compacted summary (default: {DEFAULT_SUMMARY_CHARS}).",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="Output structured JSON instead of Markdown.",
    )
    return p


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        agents = resolve_agents(args.agent)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.list:
        found: list[SessionInfo] = []
        for agent in agents:
            found.extend(
                list_for_agent(
                    agent,
                    args.cwd,
                    limit=args.limit,
                    exclude_session=args.exclude_session,
                )
            )
        found.sort(key=lambda s: s.mtime, reverse=True)
        if args.json:
            print(json.dumps([dataclasses.asdict(s) for s in found], indent=2))
        else:
            print(render_list(found, args.cwd))
        return 0

    digests: list[SessionDigest] = []
    for agent in agents:
        sessions = list_for_agent(
            agent,
            args.cwd,
            limit=max(args.limit, 20) if args.session else 1,
            exclude_session=args.exclude_session,
        )
        if args.session:
            sessions = [
                s for s in sessions if s.session_id.startswith(args.session)
            ]
        if not sessions:
            continue
        target = sessions[0]
        digests.append(
            READERS[agent](
                target,
                compacts=args.compacts,
                turns=args.turns,
                max_chars=args.max_chars,
                summary_chars=args.summary_chars,
            )
        )

    if args.json:
        print(json.dumps([dataclasses.asdict(d) for d in digests], indent=2))
    else:
        print(render_markdown(digests, args.cwd))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
