"""Тесты ручных меток момента во время встречи (№1244)."""
from __future__ import annotations

import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import llm as llm_mod  # noqa: E402
import meeting_source  # noqa: E402
import transcript as tr_mod  # noqa: E402


def test_format_bookmark_handles_note_context_newlines_and_empty():
    assert meeting_source.format_bookmark("риск по срокам\nвторая строка\0") == "🔖 риск по срокам вторая строка"
    assert meeting_source.format_bookmark("", context="Согласовали перенос на пятницу") == (
        "🔖 Отмеченный момент: «Согласовали перенос на пятницу»"
    )
    long_ctx = "слово " * 40
    formatted = meeting_source.format_bookmark("", context=long_ctx)
    assert formatted.startswith("🔖 Отмеченный момент: «…") and len(formatted) < 160
    assert meeting_source.format_bookmark("", context="") == "🔖 Отмеченный момент"


def test_meeting_source_extracts_bookmarks_without_changing_speech_hash(tmp_path):
    live = tmp_path / "2026-12-11_1200.md"
    base_text = "# Встреча\n**Анна** [12:01]:\nОбсудили релиз.\n"
    with_mark = tr_mod.append_note(base_text, "12:02 🔖 Зафиксировать бюджет 500к")
    s1 = meeting_source.of(live, base_text)
    s2 = meeting_source.of(live, with_mark)

    assert s1.bookmarks == ()
    assert s2.bookmarks == ("12:02 🔖 Зафиксировать бюджет 500к",)
    assert s1.sha() == s2.sha(), "ручная метка не меняет хеш речи источника"


def test_debrief_parts_and_llm_minutes_include_manual_bookmarks(tmp_path):
    mpath = tmp_path / "2026-12-11_1200_minutes.md"
    parts = meeting_source.debrief_parts(
        mpath, ["12:02 🔖 Важное решение по тарифу"],
        total=4000, speech_min=1000, minutes_cap=1000, cothinking_cap=1000,
    )
    assert "ручные метки владельца" in parts.cothinking_block
    assert "Важное решение по тарифу" in parts.cothinking_block

    parts_plain = meeting_source.debrief_parts(
        mpath, ["12:02 📌 Обычный тезис"],
        total=4000, speech_min=1000, minutes_cap=1000, cothinking_cap=1000,
    )
    assert "ручные метки владельца" not in parts_plain.cothinking_block

    # LLM.minutes передаёт блок <ручные_метки> в промпт после _fit
    seen: dict[str, str] = {}
    client = llm_mod.LLM.__new__(llm_mod.LLM)
    client.lang = "ru"
    client.minutes_template = ""
    client._fit = lambda text, cache=False: text

    def fake_doc_stream(prompt, **kw):
        seen["prompt"] = prompt
        yield "# Минутки"

    client._doc_stream = fake_doc_stream
    out = "".join(client.minutes("речь встречи", bookmarks=("12:05 🔖 Спорная цифра 42%",)))
    assert out == "# Минутки"
    assert "<ручные_метки>" in seen["prompt"] and "Спорная цифра 42%" in seen["prompt"]


def test_daemon_stdin_loop_wires_mark_command():
    src = (REPO / "src" / "daemon.py").read_text(encoding="utf-8")
    assert 'elif cmd == "mark" or cmd.startswith("mark "):' in src
    assert "meeting_source.format_bookmark(" in src
    assert "live_marks = meeting_source.bookmarks_of_notes(tr.notes())" in src
