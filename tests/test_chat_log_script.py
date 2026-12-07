"""scripts/chat_log.py, the debug log reader."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "chat_log.py"


@pytest.fixture(scope="module")
def chat_log() -> ModuleType:
    spec = importlib.util.spec_from_file_location("chat_log", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def entry(cid: str, message: str, **fields) -> dict:
    base = {
        "ts": "2026-12-06T21:00:00-06:00",
        "conversation_id": cid,
        "message": message,
        "model": "m",
        "think": False,
        "outcome": "completed",
        "prompt": [{"role": "system", "content": "SYS"}, {"role": "user", "content": message}],
        "reply": f"reply to {message}",
        "thinking": "",
        "truncated": False,
        "prompt_tokens": 10,
        "estimated_prompt_tokens": 12,
        "output_tokens": 3,
        "latency_ms": 1500,
        "history_turns": 0,
        "history_dropped": 0,
    }
    return base | fields


@pytest.fixture
def log_dir(tmp_path: Path) -> Path:
    older = [entry("chat_old", "yesterday")]
    newer = [
        entry("chat_aaa", "first", thinking="pondering"),
        entry("chat_bbb", "other"),
        entry("chat_aaa", "second", outcome="truncated", truncated=True),
        entry("chat_aaa", "third", outcome="failed", reply="", error="OllamaError: boom"),
    ]
    for name, records in [("chat-2026-12-05.jsonl", older), ("chat-2026-12-06.jsonl", newer)]:
        lines = [json.dumps(r) for r in records]
        (tmp_path / name).write_text("\n".join(lines) + "\nnot json\n", encoding="utf-8")
    return tmp_path


def run(chat_log: ModuleType, capsys: pytest.CaptureFixture[str], *args: str) -> str:
    assert chat_log.main([*args, "--no-color"]) == 0
    return capsys.readouterr().out


def test_defaults_to_newest_file_grouped_by_conversation(chat_log, log_dir, capsys) -> None:
    assert chat_log.main(["--dir", str(log_dir), "--no-color"]) == 0
    captured = capsys.readouterr()
    out = captured.out
    assert "skipping malformed line chat-2026-12-06.jsonl:5" in captured.err

    assert "yesterday" not in out
    assert out.index("=== chat_aaa") < out.index("=== chat_bbb")
    # chat_aaa's requests stay together even though chat_bbb's came between them.
    aaa = out[out.index("=== chat_aaa") : out.index("=== chat_bbb")]
    assert "You: first" in aaa and "You: third" in aaa
    assert "  | pondering" in aaa
    assert "[cut off at max tokens]" in aaa
    assert "Error: OllamaError: boom" in aaa
    assert "prompt 10 (est 12)" in out and "1.5s" in out


def test_list_conversation_filter_and_failures(chat_log, log_dir, capsys) -> None:
    listing = run(chat_log, capsys, "--dir", str(log_dir), "--list")
    assert "chat_aaa" in listing and "3 request(s)" in listing and "2 not completed" in listing

    one = run(chat_log, capsys, "--dir", str(log_dir), "-c", "chat_b")
    assert "You: other" in one and "chat_aaa" not in one

    failures = run(chat_log, capsys, "--dir", str(log_dir), "--failures")
    assert "You: second" in failures and "You: third" in failures
    assert "You: first" not in failures


def test_prompt_and_thinking_toggles(chat_log, log_dir, capsys) -> None:
    out = run(chat_log, capsys, "--dir", str(log_dir), "--prompt", "--no-thinking", "-c", "chat_aaa")
    assert "  system> SYS" in out
    assert "pondering" not in out


def test_date_and_all(chat_log, log_dir, capsys) -> None:
    assert "yesterday" in run(chat_log, capsys, "--dir", str(log_dir), "--date", "2026-12-05")
    every = run(chat_log, capsys, "--dir", str(log_dir), "--all")
    assert "yesterday" in every and "You: first" in every


def test_missing_logs_exit_nonzero(chat_log, tmp_path, capsys) -> None:
    assert chat_log.main(["--dir", str(tmp_path)]) == 1
    assert "No chat logs found" in capsys.readouterr().err


def test_fields_a_request_never_reached_show_as_dashes(chat_log) -> None:
    too_long = {"ts": "t", "outcome": "too_long", "latency_ms": 0}
    header = chat_log.format_header(too_long, chat_log.Style(enabled=False))
    assert "prompt - (est -)" in header
    assert "out -" in header
    assert "history - sent, - dropped" in header
    assert "None" not in header
