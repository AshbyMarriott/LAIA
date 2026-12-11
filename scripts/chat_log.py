#!/usr/bin/env python3
"""Read the chat debug log (CHAT_DEBUG_LOG=true) as conversations.

Standard library only, so plain python3 works. Examples:

    python3 scripts/chat_log.py --list            # conversations in the newest file
    python3 scripts/chat_log.py                   # every request in the newest file
    python3 scripts/chat_log.py -c chat_4a37      # one conversation (id prefix is enough)
    python3 scripts/chat_log.py -c chat_4a37 --prompt   # plus the exact prompt each time
    python3 scripts/chat_log.py --date 2026-12-06 --no-thinking
    python3 scripts/chat_log.py --all --failures  # only requests that didn't complete
"""

from __future__ import annotations

import argparse
import json
import sys
import textwrap
from collections.abc import Iterable
from pathlib import Path
from typing import Any

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "local" / "logs" / "chat"
OK_OUTCOMES = {"completed"}


class Style:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def warn(self, text: str) -> str:
        return self._wrap("33", text)

    def error(self, text: str) -> str:
        return self._wrap("31", text)


def select_files(directory: Path, date: str | None, all_files: bool) -> list[Path]:
    files = sorted(directory.glob("chat-*.jsonl"))
    if date:
        files = [f for f in files if f.name == f"chat-{date}.jsonl"]
    elif not all_files:
        files = files[-1:]
    return files


def read_records(files: Iterable[Path]) -> list[dict[str, Any]]:
    records = []
    for path in files:
        with path.open(encoding="utf-8") as fh:
            for number, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    print(f"skipping malformed line {path.name}:{number}", file=sys.stderr)
    return records


def group_by_conversation(records: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        groups.setdefault(record.get("conversation_id", "?"), []).append(record)
    return groups


def one_line(text: str, width: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= width else flat[: width - 1] + "…"


def indent(text: str, prefix: str) -> str:
    return textwrap.indent(text.rstrip(), prefix, lambda _: True)


def format_list(groups: dict[str, list[dict[str, Any]]], style: Style) -> str:
    lines = []
    for cid, records in groups.items():
        problems = sum(1 for r in records if r.get("outcome") not in OK_OUTCOMES)
        flag = style.warn(f"  {problems} not completed") if problems else ""
        first = records[0]
        lines.append(
            f"{style.bold(cid)}  {first.get('ts', '?')}  {len(records)} request(s){flag}\n"
            f"    {one_line(first.get('message', ''), 90)}"
        )
    return "\n".join(lines)


def value(record: dict[str, Any], key: str) -> str:
    """A field for display; "-" when the request never got that far."""
    found = record.get(key)
    return "-" if found is None else str(found)


def format_header(record: dict[str, Any], style: Style) -> str:
    outcome = record.get("outcome", "?")
    shown = outcome
    if outcome == "truncated":
        shown = style.warn(outcome)
    elif outcome not in OK_OUTCOMES:
        shown = style.error(outcome)
    estimated = value(record, "estimated_prompt_tokens")
    tokens = f"prompt {value(record, 'prompt_tokens')} (est {estimated})"
    latency = record.get("latency_ms")
    seconds = f"{latency / 1000:.1f}s" if isinstance(latency, int) else "?"
    parts = [
        str(record.get("ts", "?")),
        shown,
        f"think={'on' if record.get('think') else 'off'}",
        tokens,
        f"out {value(record, 'output_tokens')}",
        seconds,
        f"history {value(record, 'history_turns')} sent, "
        f"{value(record, 'history_dropped')} dropped",
    ]
    return style.dim("── ") + style.dim("  ").join(parts)


def format_record(
    record: dict[str, Any], style: Style, *, show_prompt: bool, show_thinking: bool
) -> str:
    out = [format_header(record, style)]
    if show_prompt and record.get("prompt"):
        out.append(style.dim(f"Prompt sent ({record.get('model')}):"))
        for message in record["prompt"]:
            out.append(style.dim(indent(message.get("content", ""), f"  {message.get('role')}> ")))
    out.append(style.bold("You: ") + record.get("message", ""))
    if show_thinking and record.get("thinking"):
        out.append(style.dim("Reasoning:"))
        out.append(style.dim(indent(record["thinking"], "  | ")))
    if record.get("reply"):
        suffix = style.warn("  [cut off at max tokens]") if record.get("truncated") else ""
        out.append(style.bold("LAIA: ") + record["reply"] + suffix)
    if record.get("error"):
        out.append(style.error(f"Error: {record['error']}"))
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="log directory")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--date", help="read chat-DATE.jsonl (YYYY-MM-DD); default newest")
    which.add_argument("--all", action="store_true", help="read every log file")
    parser.add_argument("-c", "--conversation", help="only this conversation (id prefix)")
    parser.add_argument("--list", action="store_true", help="list conversations only")
    parser.add_argument("--failures", action="store_true", help="only requests not completed")
    parser.add_argument("--prompt", action="store_true", help="show the exact prompt sent")
    parser.add_argument("--no-thinking", action="store_true", help="hide reasoning")
    parser.add_argument("--no-color", action="store_true", help="plain output")
    args = parser.parse_args(argv)

    style = Style(sys.stdout.isatty() and not args.no_color)
    files = select_files(args.dir, args.date, args.all)
    if not files:
        print(f"No chat logs found in {args.dir}", file=sys.stderr)
        return 1

    records = read_records(files)
    if args.conversation:
        records = [r for r in records if r.get("conversation_id", "").startswith(args.conversation)]
    if args.failures:
        records = [r for r in records if r.get("outcome") not in OK_OUTCOMES]
    if not records:
        print("No matching requests", file=sys.stderr)
        return 1

    groups = group_by_conversation(records)
    if args.list:
        print(format_list(groups, style))
        return 0

    blocks = []
    for cid, group in groups.items():
        body = "\n\n".join(
            format_record(r, style, show_prompt=args.prompt, show_thinking=not args.no_thinking)
            for r in group
        )
        blocks.append(f"{style.bold('=== ' + cid)}\n{body}")
    print("\n\n".join(blocks))
    return 0


if __name__ == "__main__":
    sys.exit(main())
