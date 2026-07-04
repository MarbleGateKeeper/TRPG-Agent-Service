import json
import re

from trpg_service.runners.tokenizer import HeuristicTokenizer, Tokenizer
from trpg_service.storage.audit_sanitize import (
    _looks_like_local_path,
    _safe_private_log_seat_id,
)


_RUN_HISTORY_KEEP_WINDOW = 40


_RUN_STATE_APPEND_KEEP_WINDOW = 8


_RUN_STATE_COMPACTED_ROOTS = (
    "pending",
    "focusMemory",
    "foreshadowState",
)


_RUN_STATE_FOLDED_HIGHLIGHT_ROOTS = frozenset(
    {"pending", "focusMemory", "foreshadowState"}
)


_RUN_STATE_RECURSIVE_COMPACT_PREFIXES = (
    ("worldState", "overlay"),
    ("campaignProgress",),
    ("position",),
)


_RUN_HISTORY_TOKENIZER = HeuristicTokenizer()


_HISTORY_RECAP_LIMIT = 10


_HISTORY_RECAP_EXCERPT_CHARS = 180


_HISTORY_HIGHLIGHT_LIMIT = 8


_HISTORY_HIGHLIGHT_EXCERPT_CHARS = 160


def _roll_history_summary(
    run_state: dict,
    *,
    keep_window: int,
    tokenizer: Tokenizer,
    previous_summary: dict | None = None,
    private_logs: dict[str, list[dict]] | None = None,
) -> dict | None:
    keep_window = max(1, int(keep_window))
    private_logs = private_logs if private_logs is not None else {}
    session_overflow, kept_session_log = _split_history_log(
        run_state.get("sessionLog"),
        keep_window,
    )
    run_state["sessionLog"] = kept_session_log

    rule_overflow, kept_rule_trace = _split_history_log(
        run_state.get("ruleTraceLog"),
        keep_window,
    )
    if "ruleTraceLog" in run_state or kept_rule_trace:
        run_state["ruleTraceLog"] = kept_rule_trace

    private_overflows: dict[str, list[dict]] = {}
    for seat_id, log_entries in list(private_logs.items()):
        overflow, kept = _split_history_log(log_entries, keep_window)
        private_logs[seat_id] = kept
        safe_seat_id = _safe_private_log_seat_id(seat_id)
        if overflow and safe_seat_id is not None:
            private_overflows[safe_seat_id] = overflow

    if (
        not session_overflow
        and not rule_overflow
        and not private_overflows
        and not isinstance(previous_summary, dict)
    ):
        return None

    previous = previous_summary if isinstance(previous_summary, dict) else {}
    ranges = _history_summary_ranges(
        previous,
        session_overflow,
        rule_overflow,
        private_overflows,
    )
    if ranges is None:
        return None
    covers_from, covers_to = ranges
    raw_kept_from = _raw_kept_from(
        kept_session_log,
        kept_rule_trace,
        private_logs,
    )
    kept_raw_from = raw_kept_from.get("sessionLog") or (covers_to + 1)
    previous_folded_logs = previous.get("foldedLogs")
    folded_logs = previous_folded_logs if isinstance(previous_folded_logs, dict) else {}
    summary_folded_logs = {
        "sessionLog": _folded_log_summary(
            folded_logs.get("sessionLog"),
            session_overflow,
        ),
        "ruleTraceLog": _folded_log_summary(
            folded_logs.get("ruleTraceLog"),
            rule_overflow,
        ),
        "privateLogs": _private_folded_log_summary(
            folded_logs.get("privateLogs"),
            private_overflows,
        ),
    }
    previous_recap = [
        _history_excerpt(item, limit=_HISTORY_RECAP_EXCERPT_CHARS)
        for item in previous.get("recap", [])
        if isinstance(item, str) and item.strip()
    ]
    recap = _bounded_history_recaps(
        [
            *previous_recap,
            *_history_recap_lines(session_overflow),
        ],
        covers_from=covers_from,
        covers_to=covers_to,
    )
    if not recap:
        recap = [
            f"Turns {covers_from}-{covers_to}: folded raw run logs into summary."
        ]
    state_highlights = _history_state_highlights(run_state)
    if not state_highlights:
        state_highlights = _safe_history_highlights(previous.get("stateHighlights"))
    payload = {
        "memberId": "run.history-summary",
        "coversTurns": {"from": covers_from, "to": covers_to},
        "keptRawFrom": kept_raw_from,
        "rawKeptFrom": raw_kept_from,
        "summaryTokens": 0,
        "recap": recap,
        "stateHighlights": state_highlights,
        "foldedLogs": summary_folded_logs,
        "method": "extractive",
    }
    measured_payload = {key: value for key, value in payload.items() if key != "summaryTokens"}
    payload["summaryTokens"] = tokenizer.count(measured_payload).tokens
    return payload


def _raw_kept_from(
    kept_session_log: list[dict],
    kept_rule_trace: list[dict],
    private_logs: dict[str, list[dict]],
) -> dict:
    result: dict[str, object] = {}
    session_start = _first_history_seq(kept_session_log)
    if session_start is not None:
        result["sessionLog"] = session_start
    rule_start = _first_history_seq(kept_rule_trace)
    if rule_start is not None:
        result["ruleTraceLog"] = rule_start
    private_starts = {
        safe_seat_id: start
        for safe_seat_id, start in (
            (
                _safe_private_log_seat_id(seat_id),
                _first_history_seq(log_entries),
            )
            for seat_id, log_entries in sorted(private_logs.items())
        )
        if safe_seat_id is not None and start is not None
    }
    if private_starts:
        result["privateLogs"] = private_starts
    return result


def _split_history_log(value, keep_window: int) -> tuple[list[dict], list[dict]]:
    if not isinstance(value, list):
        return [], []
    entries = [entry for entry in value if isinstance(entry, dict)]
    if len(entries) <= keep_window:
        return [], list(entries)
    return entries[:-keep_window], entries[-keep_window:]


def _history_summary_ranges(
    previous: dict,
    session_overflow: list[dict],
    rule_overflow: list[dict],
    private_overflows: dict[str, list[dict]],
) -> tuple[int, int] | None:
    ranges: list[tuple[int, int]] = []
    previous_covers = previous.get("coversTurns")
    if isinstance(previous_covers, dict):
        previous_from = _positive_history_int(previous_covers.get("from"))
        previous_to = _positive_history_int(previous_covers.get("to"))
        if previous_from is not None and previous_to is not None:
            ranges.append((previous_from, previous_to))
    for entries in (session_overflow, rule_overflow, *private_overflows.values()):
        entry_range = _history_seq_range(entries)
        if entry_range is not None:
            ranges.append(entry_range)
    if not ranges:
        return None
    return min(start for start, _end in ranges), max(end for _start, end in ranges)


def _history_seq_range(entries: list[dict]) -> tuple[int, int] | None:
    seqs = [_history_seq(entry) for entry in entries]
    seqs = [seq for seq in seqs if seq is not None]
    if not seqs:
        return None
    return min(seqs), max(seqs)


def _first_history_seq(entries: list[dict]) -> int | None:
    seq_range = _history_seq_range(entries)
    if seq_range is None:
        return None
    return seq_range[0]


def _history_seq(entry: dict) -> int | None:
    for key in ("seq", "turn"):
        value = entry.get(key)
        if isinstance(value, int) and value > 0:
            return value
    return None


def _positive_history_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def _folded_log_summary(previous, overflow: list[dict]) -> dict:
    result = _safe_folded_log_summary(previous)
    if not overflow:
        return result
    overflow_range = _history_seq_range(overflow)
    result["count"] = result.get("count", 0) + len(overflow)
    if overflow_range is not None:
        start, end = overflow_range
        result["from"] = min(result["from"], start) if "from" in result else start
        result["to"] = max(result["to"], end) if "to" in result else end
    return result


def _safe_folded_log_summary(value) -> dict:
    if not isinstance(value, dict):
        return {"count": 0}
    result = {"count": _positive_history_int(value.get("count")) or 0}
    start = _positive_history_int(value.get("from"))
    end = _positive_history_int(value.get("to"))
    if start is not None:
        result["from"] = start
    if end is not None:
        result["to"] = end
    return result


def _private_folded_log_summary(previous, private_overflows: dict[str, list[dict]]) -> dict:
    previous_logs = previous if isinstance(previous, dict) else {}
    result = {
        seat_id: _safe_folded_log_summary(summary)
        for seat_id, summary in previous_logs.items()
        if _safe_private_log_seat_id(str(seat_id)) is not None
    }
    for seat_id, overflow in sorted(private_overflows.items()):
        result[seat_id] = _folded_log_summary(result.get(seat_id), overflow)
    return result


def _history_recap_lines(entries: list[dict]) -> list[str]:
    lines = []
    for entry in entries:
        seq = _history_seq(entry)
        recap = entry.get("recap")
        if not isinstance(recap, str) or not recap.strip():
            outputs = entry.get("outputs")
            if isinstance(outputs, list):
                recap = " ".join(
                    output.get("text", "")
                    for output in outputs
                    if isinstance(output, dict) and output.get("kind") == "public"
                )
        excerpt = _history_excerpt(recap, limit=_HISTORY_RECAP_EXCERPT_CHARS)
        if not excerpt:
            continue
        if seq is None:
            lines.append(f"Folded turn: {excerpt}")
        else:
            lines.append(f"Turn {seq}: {excerpt}")
    return lines


def _bounded_history_recaps(
    lines: list[str],
    *,
    covers_from: int,
    covers_to: int,
) -> list[str]:
    clean_lines = [
        _history_excerpt(line, limit=_HISTORY_RECAP_EXCERPT_CHARS)
        for line in lines
        if isinstance(line, str) and line.strip()
    ]
    if len(clean_lines) <= _HISTORY_RECAP_LIMIT:
        return clean_lines
    first_count = 3
    last_count = _HISTORY_RECAP_LIMIT - first_count - 1
    omitted = len(clean_lines) - first_count - last_count
    return [
        *clean_lines[:first_count],
        f"Turns {covers_from}-{covers_to}: {omitted} folded recap line(s) omitted.",
        *clean_lines[-last_count:],
    ]


def _history_state_highlights(run_state: dict) -> list[str]:
    highlights: list[str] = []
    progress = run_state.get("campaignProgress")
    if isinstance(progress, dict):
        campaign_progress = _campaign_progress_highlight(progress)
        if campaign_progress:
            highlights.append(f"Campaign progress: {campaign_progress}")
        open_threads = _open_thread_highlights(progress)
        if open_threads:
            highlights.extend(f"Open thread: {thread}" for thread in open_threads)
    pending = run_state.get("pending")
    if not any(line.startswith("Open thread:") for line in highlights) and isinstance(
        pending,
        list,
    ):
        pending_threads = _compact_highlight_list(pending)
        if pending_threads:
            highlights.extend(f"Open thread: {thread}" for thread in pending_threads)
    return _bounded_history_highlight_lines(highlights)


def _campaign_progress_highlight(progress: dict) -> str | None:
    for key in ("phase", "act", "stage", "status"):
        value = progress.get(key)
        if isinstance(value, str) and value.strip():
            return _history_excerpt(value, limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS)
    if progress:
        return _history_excerpt(
            json.dumps(progress, ensure_ascii=False, sort_keys=True),
            limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS,
        )
    return None


def _open_thread_highlights(progress: dict) -> list[str]:
    threads: list[object] = []
    for key in ("openThreads", "open_threads", "threads", "pendingThreads"):
        value = progress.get(key)
        if isinstance(value, list):
            threads.extend(value)
    return _compact_highlight_list(threads)


def _compact_highlight_list(values: list) -> list[str]:
    result: list[str] = []
    for item in values:
        if isinstance(item, str):
            text = item
        elif isinstance(item, dict):
            text = (
                item.get("title")
                or item.get("name")
                or item.get("id")
                or item.get("summary")
                or json.dumps(item, ensure_ascii=False, sort_keys=True)
            )
        else:
            text = str(item)
        excerpt = _history_excerpt(text, limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS)
        if excerpt:
            result.append(excerpt)
        if len(result) >= _HISTORY_HIGHLIGHT_LIMIT:
            break
    return result


def _safe_history_highlights(value) -> list[str]:
    if isinstance(value, list):
        return _bounded_history_highlight_lines(
            item for item in value if isinstance(item, str)
        )
    if not isinstance(value, dict):
        return []
    result: list[str] = []
    campaign_progress = value.get("campaignProgress")
    if isinstance(campaign_progress, str):
        excerpt = _history_excerpt(
            campaign_progress,
            limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS,
        )
        if excerpt:
            result.append(f"Campaign progress: {excerpt}")
    open_threads = value.get("openThreads")
    if isinstance(open_threads, list):
        result.extend(f"Open thread: {thread}" for thread in _compact_highlight_list(open_threads))
    return _bounded_history_highlight_lines(result)


def _bounded_history_highlight_lines(values) -> list[str]:
    result: list[str] = []
    for value in values:
        excerpt = _history_excerpt(value, limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS)
        if not excerpt:
            continue
        result.append(excerpt)
        if len(result) >= _HISTORY_HIGHLIGHT_LIMIT:
            break
    return result


def _history_excerpt(value, *, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = _sanitize_history_summary_string(value)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return f"{text[: max(0, limit - 3)].rstrip()}..."


def _sanitize_history_summary_string(value: str) -> str:
    text = value.strip()
    if not text:
        return ""
    if _contains_local_path_marker(text):
        return "[redacted-path]"
    text = re.sub(
        r"(?i)[A-Z]:[\\/][^\s\"',}\]]+",
        "[redacted-path]",
        text,
    )
    text = re.sub(
        (
            r"(?:(?:/tmp|/var/tmp|/private/tmp|/home|/Users|/mnt|"
            r"/workspace|/workspaces)/[^\s\"',}\]]*)"
        ),
        "[redacted-path]",
        text,
    )
    if _looks_like_local_path(text):
        return "[redacted-path]"
    return text


def _contains_local_path_marker(value: str) -> bool:
    if re.search(r"(?i)(?:^|[^A-Z0-9])[A-Z]:[\\/]", value):
        return True
    return bool(
        re.search(
            (
                r"(?:^|[^A-Za-z0-9_./~-])(?:/tmp|/var/tmp|/private/tmp|/home|"
                r"/Users|/mnt|/workspace|/workspaces)/"
            ),
            value,
        )
    )


def _compact_run_state_append_roots(
    run_state: dict,
    *,
    keep_window: int = _RUN_STATE_APPEND_KEEP_WINDOW,
) -> tuple[dict | None, list[str]]:
    keep_window = max(1, int(keep_window))
    compacted_roots: list[dict] = []
    folded_highlights: list[str] = []
    for root in _RUN_STATE_COMPACTED_ROOTS:
        value = run_state.get(root)
        if not isinstance(value, list):
            continue
        _compact_run_state_list_at_path(
            run_state,
            root,
            (root,),
            keep_window,
            compacted_roots,
            folded_highlights,
        )
        value = run_state.get(root)
        if isinstance(value, list):
            _compact_run_state_descendant_lists(
                value,
                (root,),
                keep_window,
                compacted_roots,
            )
    for prefix in _RUN_STATE_RECURSIVE_COMPACT_PREFIXES:
        value = _value_at_run_state_path(run_state, prefix)
        if isinstance(value, dict | list):
            _compact_run_state_descendant_lists(
                value,
                prefix,
                keep_window,
                compacted_roots,
            )
    party = run_state.get("party")
    if isinstance(party, list):
        for index, member in enumerate(party):
            if isinstance(member, dict | list):
                _compact_run_state_descendant_lists(
                    member,
                    ("party", index),
                    keep_window,
                    compacted_roots,
                )
    if not compacted_roots:
        return None, folded_highlights
    return (
        {
            "memberId": "audit.run-state-compaction",
            "method": "keep-last-window",
            "keepWindow": keep_window,
            "compactedRoots": compacted_roots,
        },
        folded_highlights,
    )


def _value_at_run_state_path(value: dict, path: tuple[str | int, ...]):
    current = value
    for part in path:
        if isinstance(current, dict) and isinstance(part, str):
            current = current.get(part)
            continue
        if isinstance(current, list) and isinstance(part, int) and 0 <= part < len(current):
            current = current[part]
            continue
        return None
    return current


def _compact_run_state_descendant_lists(
    value,
    path: tuple[str | int, ...],
    keep_window: int,
    compacted_roots: list[dict],
    folded_highlights: list[str] | None = None,
) -> None:
    if isinstance(value, dict):
        for key in list(value.keys()):
            child = value.get(key)
            child_path = (*path, key)
            if isinstance(child, list):
                _compact_run_state_list_at_path(
                    value,
                    key,
                    child_path,
                    keep_window,
                    compacted_roots,
                    folded_highlights,
                )
                child = value.get(key)
            if isinstance(child, dict | list):
                _compact_run_state_descendant_lists(
                    child,
                    child_path,
                    keep_window,
                    compacted_roots,
                    folded_highlights,
                )
        return
    if isinstance(value, list):
        for index, child in enumerate(value):
            if isinstance(child, dict | list):
                _compact_run_state_descendant_lists(
                    child,
                    (*path, index),
                    keep_window,
                    compacted_roots,
                    folded_highlights,
                )


def _compact_run_state_list_at_path(
    parent: dict,
    key: str,
    path: tuple[str | int, ...],
    keep_window: int,
    compacted_roots: list[dict],
    folded_highlights: list[str] | None = None,
) -> None:
    value = parent.get(key)
    if not isinstance(value, list):
        return
    original_count = len(value)
    if original_count <= keep_window:
        return
    dropped = value[:-keep_window]
    kept = value[-keep_window:]
    parent[key] = kept
    if (
        folded_highlights is not None
        and len(path) == 1
        and str(path[0]) in _RUN_STATE_FOLDED_HIGHLIGHT_ROOTS
    ):
        folded_highlights.extend(
            _folded_append_root_highlight(str(path[0]), entry)
            for entry in dropped
        )
    compacted_roots.append(
        {
            "root": str(path[0]),
            "path": _run_state_audit_path(path),
            "originalCount": original_count,
            "droppedCount": original_count - len(kept),
            "keptCount": len(kept),
        }
    )


def _run_state_audit_path(path: tuple[str | int, ...]) -> str:
    return ".".join(str(part) for part in path)


def _folded_append_root_highlight(root: str, entry) -> str:
    if isinstance(entry, dict):
        for key in ("text", "summary", "recap", "title", "name", "id"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                return (
                    f"Folded {root}: "
                    f"{_history_excerpt(value, limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS)}"
                )
        text = json.dumps(entry, ensure_ascii=False, sort_keys=True)
    else:
        text = str(entry)
    return (
        f"Folded {root}: "
        f"{_history_excerpt(text, limit=_HISTORY_HIGHLIGHT_EXCERPT_CHARS)}"
    )


def _history_summary_with_folded_highlights(
    history_summary: dict | None,
    folded_highlights: list[str],
    *,
    public_session_log: list[dict],
    rule_trace: list,
    private_logs: dict[str, list[dict]],
) -> dict | None:
    clean_folded = _bounded_history_highlight_lines(folded_highlights)
    if not clean_folded:
        return history_summary
    summary = dict(history_summary) if isinstance(history_summary, dict) else {}
    if not summary:
        covers_from, covers_to = _history_summary_member_range(
            public_session_log,
            rule_trace,
            private_logs,
        )
        summary = {
            "memberId": "run.history-summary",
            "coversTurns": {"from": covers_from, "to": covers_to},
            "keptRawFrom": covers_to + 1,
            "rawKeptFrom": _raw_kept_from(
                public_session_log,
                [entry for entry in rule_trace if isinstance(entry, dict)],
                private_logs,
            ),
            "summaryTokens": 0,
            "recap": [],
            "stateHighlights": [],
            "foldedLogs": {
                "sessionLog": None,
                "ruleTraceLog": None,
                "privateLogs": {},
            },
            "method": "extractive",
        }
    existing = _safe_history_highlights(summary.get("stateHighlights"))
    keep_existing = max(0, _HISTORY_HIGHLIGHT_LIMIT - len(clean_folded))
    summary["stateHighlights"] = [
        *existing[:keep_existing],
        *clean_folded[:_HISTORY_HIGHLIGHT_LIMIT],
    ][-_HISTORY_HIGHLIGHT_LIMIT:]
    measured = {key: value for key, value in summary.items() if key != "summaryTokens"}
    summary["summaryTokens"] = _RUN_HISTORY_TOKENIZER.count(measured).tokens
    return summary


def _history_summary_member_range(
    public_session_log: list[dict],
    rule_trace: list,
    private_logs: dict[str, list[dict]],
) -> tuple[int, int]:
    ranges = [
        entry_range
        for entry_range in (
            _history_seq_range([entry for entry in public_session_log if isinstance(entry, dict)]),
            _history_seq_range([entry for entry in rule_trace if isinstance(entry, dict)]),
            *(
                _history_seq_range(entries)
                for entries in private_logs.values()
            ),
        )
        if entry_range is not None
    ]
    if not ranges:
        return 1, 1
    return min(start for start, _end in ranges), max(end for _start, end in ranges)
