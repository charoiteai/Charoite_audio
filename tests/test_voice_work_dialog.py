"""Tests for #1606 PR1: entity-aware routing, shared projection TTL/busy fallback,
structured fact length retention, isolated work history, followup carryover,
and verified natural synthesis with automatic fallback.
"""
from __future__ import annotations

import pathlib
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from charoite_voice.config import VoiceConfig, load_voice_config  # noqa: E402
from charoite_voice.engine import VoiceEngine  # noqa: E402
from charoite_voice.evidence import (  # noqa: E402
    EvidenceItem,
    EvidenceVerdict,
    IntentKind,
    MemoryEvidence,
    ReadOnlyMemoryBridge,
    extract_vocabulary_terms,
    format_evidence_prompt,
    route_utterance,
    verify_grounded_response,
    verify_synthesized_response,
)


class _ScriptedLLM:
    def __init__(self, *, deep_replies: list[str], fast_replies: list[str] | None = None):
        self.fast_model = "fast-test"
        self.deep_model = "deep-test"
        self._deep = list(deep_replies)
        self._fast = list(fast_replies or ["Хорошо, давай поболтаем."])
        self.calls: list[dict] = []
        self.evicted_count = 0

    def stream_chat(self, *, tier, messages, epoch, cancel_event=None, think=False, num_predict=None, metrics_out=None):
        self.calls.append({"tier": tier, "messages": list(messages), "think": think})
        pool = self._deep if tier == "deep" else self._fast
        reply = pool.pop(0) if len(pool) > 1 else pool[0]
        yield reply

    def cancel_all(self, *, wait_s: float = 0.0) -> None:
        pass

    def close(self) -> None:
        pass


def test_load_voice_config_parses_work_dialog_flags_fail_closed():
    default_cfg = load_voice_config({})
    assert default_cfg.grounded_synthesis is False
    assert default_cfg.work_followup_carryover is False
    assert default_cfg.projection_sync_interval_s is None

    # Explicit 0.0 disables the automatic shared-projection TTL instead of falling back to 120s.
    zero_cfg = load_voice_config({"voice": {"projection_sync_interval_s": 0}})
    assert zero_cfg.projection_sync_interval_s == 0.0

    # Non-boolean truthy values must stay False (strict opt-in).
    bad_cfg = load_voice_config({
        "voice": {
            "grounded_synthesis": "true",
            "work_followup_carryover": 1,
            "projection_sync_interval_s": 120,
        }
    })
    assert bad_cfg.grounded_synthesis is False
    assert bad_cfg.work_followup_carryover is False
    assert bad_cfg.projection_sync_interval_s == 120.0

    enabled_cfg = load_voice_config({
        "voice": {
            "grounded_synthesis": True,
            "work_followup_carryover": True,
            "projection_sync_interval_s": 300.0,
        }
    })
    assert enabled_cfg.grounded_synthesis is True
    assert enabled_cfg.work_followup_carryover is True
    assert enabled_cfg.projection_sync_interval_s == 300.0


def test_entity_terms_and_vocabulary_route_work_questions_without_breaking_chitchat():
    vocab_terms = extract_vocabulary_terms({
        "sufler": {
            "vocabulary": {
                "небула хаб": "Nebula Hub",
                "супер сет": "Superset",
                "квантум": "QuantumCore",
                "о": "и",  # too short / stopword -> ignored
            }
        }
    })
    assert "superset" in vocab_terms
    assert "quantumcore" in vocab_terms
    assert "nebula hub" in vocab_terms

    # Without entity terms, generic phrasing falls into chitchat.
    assert route_utterance("Что там по QuantumCore?").intent is IntentKind.CHITCHAT

    # With entity terms from graph/vocabulary, domain queries route to MEMORY_LOOKUP.
    for q in (
        "Что там по QuantumCore?",
        "Какие новости по Nebula Hub?",
        "Как дела с Superset?",
        "Что с поставкой 01 и 04?",
        "Что там с продом?",
    ):
        assert route_utterance(q, entity_terms=vocab_terms).intent is IntentKind.MEMORY_LOOKUP, q

    # Explicit greetings, general explanations, and opt-outs still respect chitchat / no-lookup.
    assert route_utterance("Привет", entity_terms=vocab_terms).intent is IntentKind.CHITCHAT
    assert route_utterance("Что такое Superset?", entity_terms=vocab_terms).intent is IntentKind.CHITCHAT
    no_lookup = route_utterance("Без записей, что там по QuantumCore?", entity_terms=vocab_terms)
    assert no_lookup.intent is IntentKind.MEMORY_LOOKUP and "Без обращения к записям" in no_lookup.direct_reply


def test_bridge_reads_graph_entities_uses_ttl_and_falls_back_on_busy_projection(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    (vault / "Системы").mkdir(parents=True)
    (vault / "Встречи").mkdir(parents=True)
    (vault / "Системы" / "QuantumCore.md").write_text("# QuantumCore\nОсновной контур.\n", encoding="utf-8")
    (vault / "ЛичныйЧерновик.md").write_text("# ЛичныйЧерновик\nБытовая заметка вне папок узлов.\n", encoding="utf-8")
    long_fact = (
        "Решили перенести запуск QuantumCore на 2026-12-22 после завершения "
        + "проверки интеграционных сценариев и миграции данных " * 6
        + "в тестовом контуре."
    )
    assert 380 < len(long_fact) < 580
    (vault / "Встречи" / "2026-12-20 Синк.md").write_text(
        f"---\ndate: 2026-12-20\ntype: meeting\n---\n# Синк\n\n## Решения\n- {long_fact}\n",
        encoding="utf-8",
    )

    bridge = ReadOnlyMemoryBridge(
        graph_dir=vault,
        cache_dir=tmp_path / "proj",
        min_sync_interval_s=120.0,
        allow_stale_on_busy=True,
        extra_entity_terms=("CustomAlias",),
    )
    try:
        # known_entity_terms must not create a SQLite file on a cold cache directory,
        # and must ignore a foreign graph's SQLite file inside a shared projection directory.
        foreign_vault = tmp_path / "foreign_vault"
        (foreign_vault / "Системы").mkdir(parents=True)
        (foreign_vault / "Системы" / "ForeignSecretSystem.md").write_text("# ForeignSecretSystem\n", encoding="utf-8")
        foreign_bridge = ReadOnlyMemoryBridge(graph_dir=foreign_vault, cache_dir=tmp_path / "proj")
        try:
            foreign_bridge.query("ForeignSecretSystem")
        finally:
            foreign_bridge.close()
        cold_terms = bridge.known_entity_terms(ttl_s=0.0)
        assert "QuantumCore" in cold_terms and "CustomAlias" in cold_terms
        assert "ForeignSecretSystem" not in cold_terms
        assert len(list((tmp_path / "proj").glob("graph-*.sqlite"))) == 1

        ev = bridge.query("Что решили по QuantumCore?")
        assert not ev.is_empty
        assert any("2026-12-22" in it.snippet and "тестовом контуре" in it.snippet for it in ev.items)
        # Long structured facts (361-600 chars) must survive prompt formatting & rendering unclipped.
        prompt_block = format_evidence_prompt(ev)
        assert "тестовом контуре" in prompt_block
        rendered = verify_grounded_response("[E1]", ev)
        assert rendered.grounded is True and "тестовом контуре" in rendered.spoken_text

        # Entity terms come from graph node files + extra vocabulary terms (generic root notes excluded).
        terms = bridge.known_entity_terms(ttl_s=0.0)
        assert "QuantumCore" in terms and "CustomAlias" in terms
        assert "ЛичныйЧерновик" not in terms

        # TTL throttle (min_sync_interval_s=120.0): newly added file is skipped within TTL.
        (vault / "Встречи" / "2026-12-21 ВнеTTL.md").write_text(
            "---\ndate: 2026-12-21\ntype: meeting\n---\n# ВнеTTL\n\n## Решения\n"
            "- Решили добавить модуль HyperNova в QuantumCore.\n",
            encoding="utf-8",
        )
        ev_throttled = bridge.query("Что решили по HyperNova?")
        assert not any("HyperNova" in it.snippet for it in ev_throttled.items)

        # Zero TTL bridge immediately picks up the newly added file on the same projection.
        fresh_bridge = ReadOnlyMemoryBridge(graph_dir=vault, cache_dir=tmp_path / "proj", min_sync_interval_s=0.0)
        try:
            ev_fresh = fresh_bridge.query("Что решили по HyperNova?")
            assert any("HyperNova" in it.snippet for it in ev_fresh.items)
        finally:
            fresh_bridge.close()

        # Simulate SQLITE_BUSY during sync: bridge must serve existing read-only snapshot.
        proj = bridge._ensure_projection()
        assert proj is not None
        monkeypatch.setattr(proj, "sync", lambda **kw: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
        ev_busy = bridge.query("Что решили по QuantumCore?")
        assert not ev_busy.is_empty
        assert any("2026-12-22" in it.snippet for it in ev_busy.items)
        assert "сохранённый снимок" in ev_busy.scope_note

        # Non-busy OperationalError must NOT return stale snapshot with misleading busy note.
        monkeypatch.setattr(proj, "sync", lambda **kw: (_ for _ in ()).throw(sqlite3.OperationalError("no such table: files")))
        ev_err = bridge.query("Что решили по QuantumCore?")
        assert ev_err.verdict is EvidenceVerdict.UNAVAILABLE
        assert "сохранённый снимок" not in ev_err.scope_note
    finally:
        bridge.close()


def test_verify_synthesized_response_accepts_grounded_and_rejects_hallucinations_or_dropped_caveats():
    item_ok = EvidenceItem(
        evidence_id="E1",
        source_rel="Встречи/2026-12-20.md",
        title="2026-12-20 Релиз",
        kind="decision",
        valid_from="2026-12-20",
        status="active",
        snippet="Решили перенести релиз Альфа на 2026-12-24 и выделить 3 инженера.",
    )
    ev_ok = MemoryEvidence(query="релиз Альфа", verdict=EvidenceVerdict.CONFIDENT, items=(item_ok,))

    good = verify_synthesized_response(
        "Релиз Альфа перенесли на 24 декабря, на задачу выделили 3 инженера.",
        ev_ok,
        (item_ok,),
    )
    assert good.grounded is True and good.used_fallback is False
    assert "24 декабря" in good.spoken_text and good.selected_ids == ("E1",)

    # Fabricated date -> safe fallback to exact verified source text.
    bad_date = verify_synthesized_response("Релиз Альфа перенесли на 31 декабря.", ev_ok, (item_ok,))
    assert bad_date.used_fallback is True and "unverified_date:12-31" in bad_date.violations
    assert "2026-12-24" in bad_date.spoken_text

    # Fabricated number -> safe fallback.
    bad_num = verify_synthesized_response("На релиз Альфа выделили 5 инженеров.", ev_ok, (item_ok,))
    assert bad_num.used_fallback is True and "unverified_number:5" in bad_num.violations

    # Dropped caveat / negation -> safe fallback.
    item_caveat = EvidenceItem(
        evidence_id="E1",
        source_rel="Встречи/2026-12-20_99.md",
        title="2026-12-20 Релиз 99",
        kind="decision",
        valid_from="2026-12-20",
        status="active",
        snippet="Запуск Альфа запрещён до завершения аудита 2026-12-24.",
    )
    ev_caveat = MemoryEvidence(query="запуск Альфа", verdict=EvidenceVerdict.CONFIDENT, items=(item_caveat,))
    dropped = verify_synthesized_response("Запуск Альфа запланирован на 24 декабря.", ev_caveat, (item_caveat,))
    assert dropped.used_fallback is True and "missing_caveat:forbidden" in dropped.violations
    assert "запрещён" in dropped.spoken_text

    # Casual "без спешки" or polarity reversal "не откладывается" must NOT satisfy a forbidden caveat.
    sneaky_bez = verify_synthesized_response("Запуск Альфа запланирован на 24 декабря, но без спешки.", ev_caveat, (item_caveat,))
    assert sneaky_bez.used_fallback is True and "missing_caveat:forbidden" in sneaky_bez.violations
    reversed_pol = verify_synthesized_response("Запуск Альфа не запрещён, старт 24 декабря.", ev_caveat, (item_caveat,))
    assert reversed_pol.used_fallback is True and "caveat_polarity_reversed" in reversed_pol.violations

    # Spurious negation / cancellation injected into a positive source -> safe fallback.
    spurious_neg = verify_synthesized_response("Релиз Альфа отменён на 24 декабря.", ev_ok, (item_ok,))
    assert spurious_neg.used_fallback is True and "spurious_negation_or_caveat" in spurious_neg.violations
    spurious_not = verify_synthesized_response("Релиз Альфа не состоится 24 декабря.", ev_ok, (item_ok,))
    assert spurious_not.used_fallback is True and "spurious_negation_or_caveat" in spurious_not.violations

    # Sentence-initial unverified proper name ("Борис ...") must be caught,
    # while verified sentence-initial proper names & CamelCase entities must pass.
    lead_ent = verify_synthesized_response("Борис перенёс релиз Альфа на 24 декабря.", ev_ok, (item_ok,))
    assert lead_ent.used_fallback is True and "unverified_entity:борис" in lead_ent.violations

    item_boris = EvidenceItem(
        evidence_id="E1",
        source_rel="Встречи/2026-12-20.md",
        title="2026-12-20 Синк",
        kind="decision",
        valid_from="2026-12-20",
        status="active",
        snippet="Борис перенёс релиз QuantumCore на 2026-12-24.",
    )
    ev_boris = MemoryEvidence(query="релиз QuantumCore", verdict=EvidenceVerdict.CONFIDENT, items=(item_boris,))
    ok_boris = verify_synthesized_response("Борис перенёс релиз QuantumCore на 24 декабря.", ev_boris, (item_boris,))
    assert ok_boris.used_fallback is False
    ok_camel = verify_synthesized_response("QuantumCore перенёс Борис на 24 декабря.", ev_boris, (item_boris,))
    assert ok_camel.used_fallback is False

    # Restricted / postponed / disputed / superseded polarity & caveat bypass regressions.
    item_restr = EvidenceItem(
        evidence_id="E1",
        source_rel="Встречи/2026-12-20.md",
        title="2026-12-20 Релиз",
        kind="decision",
        valid_from="2026-12-20",
        status="active",
        snippet="Запуск Альфа разрешён только после аудита 2026-12-24.",
    )
    ev_restr = MemoryEvidence(query="запуск Альфа", verdict=EvidenceVerdict.CONFIDENT, items=(item_restr,))
    assert verify_synthesized_response("Запуск Альфа запланирован после 24 декабря.", ev_restr, (item_restr,)).used_fallback is True
    assert verify_synthesized_response("Запуск Альфа не ограничен, старт 24 декабря.", ev_restr, (item_restr,)).used_fallback is True
    assert verify_synthesized_response("Ограничений на запуск Альфа нет, старт 24 декабря.", ev_restr, (item_restr,)).used_fallback is True

    item_postp = EvidenceItem(
        evidence_id="E1", source_rel="Встречи/2026-12-20.md", title="2026-12-20",
        kind="decision", valid_from="2026-12-20", status="active",
        snippet="Запуск Альфа отложен до 2026-12-24.",
    )
    assert verify_synthesized_response(
        "Запуск Альфа не перенесён на 24 декабря.",
        MemoryEvidence(query="запуск Альфа", verdict=EvidenceVerdict.CONFIDENT, items=(item_postp,)),
        (item_postp,),
    ).used_fallback is True

    item_disp = EvidenceItem(
        evidence_id="E1", source_rel="Встречи/2026-12-20.md", title="2026-12-20",
        kind="decision", valid_from="2026-12-20", status="disputed",
        snippet="Статус Альфа спорный, запуск 2026-12-24.",
    )
    assert verify_synthesized_response(
        "Статус Альфа не спорный, запуск 24 декабря.",
        MemoryEvidence(query="статус Альфа", verdict=EvidenceVerdict.CONFIDENT, items=(item_disp,)),
        (item_disp,),
    ).used_fallback is True

    item_sup = EvidenceItem(
        evidence_id="E1", source_rel="Встречи/2026-12-20.md", title="2026-12-20",
        kind="decision", valid_from="2026-12-20", status="superseded",
        snippet="Запуск Альфа планировали на 2026-12-24.",
    )
    assert verify_synthesized_response(
        "Решение по запуску Альфа не устарело, старт 24 декабря.",
        MemoryEvidence(query="запуск Альфа", verdict=EvidenceVerdict.CONFIDENT, items=(item_sup,)),
        (item_sup,),
    ).used_fallback is True

    # Noun forms ("Запрет...", "Отмена...") must trigger caveat preservation.
    item_ban_noun = EvidenceItem(
        evidence_id="E1", source_rel="Встречи/2026-12-20.md", title="2026-12-20",
        kind="decision", valid_from="2026-12-20", status="active",
        snippet="Запрет на запуск Альфа до 2026-12-24.",
    )
    ban_drop = verify_synthesized_response(
        "Запуск Альфа 24 декабря.",
        MemoryEvidence(query="запуск Альфа", verdict=EvidenceVerdict.CONFIDENT, items=(item_ban_noun,)),
        (item_ban_noun,),
    )
    assert ban_drop.used_fallback is True and "missing_caveat:forbidden" in ban_drop.violations

    item_cancel_noun = EvidenceItem(
        evidence_id="E1", source_rel="Встречи/2026-12-20.md", title="2026-12-20",
        kind="decision", valid_from="2026-12-20", status="active",
        snippet="Отмена запуска Альфа 2026-12-24.",
    )
    cancel_drop = verify_synthesized_response(
        "Запуск Альфа 24 декабря.",
        MemoryEvidence(query="запуск Альфа", verdict=EvidenceVerdict.CONFIDENT, items=(item_cancel_noun,)),
        (item_cancel_noun,),
    )
    assert cancel_drop.used_fallback is True and "missing_caveat:cancelled" in cancel_drop.violations

    # Gap after "сняты" ("Сняты все ограничения...") and "не только" reversal must be caught.
    item_restr = EvidenceItem(
        evidence_id="E1", source_rel="Встречи/2026-12-20.md", title="2026-12-20",
        kind="decision", valid_from="2026-12-20", status="active",
        snippet="Запуск Альфа разрешён только после аудита.",
    )
    ev_restr = MemoryEvidence(query="запуск Альфа", verdict=EvidenceVerdict.CONFIDENT, items=(item_restr,))
    for bad_restr in (
        "Сняты все ограничения на запуск Альфа.",
        "Запуск Альфа разрешён не только после аудита.",
    ):
        res_restr = verify_synthesized_response(bad_restr, ev_restr, (item_restr,))
        assert res_restr.used_fallback is True and "caveat_polarity_reversed" in res_restr.violations

    # Multi-card spurious caveat injection: E1 postponed, E2 positive -> injecting "запрещён" must fail.
    item_postponed = EvidenceItem(
        evidence_id="E1", source_rel="Встречи/2026-12-20.md", title="2026-12-20",
        kind="decision", valid_from="2026-12-20", status="active",
        snippet="Релиз Альфа отложен до 2026-12-24.",
    )
    item_pos_e2 = EvidenceItem(
        evidence_id="E2", source_rel="Встречи/2026-12-21.md", title="2026-12-21",
        kind="decision", valid_from="2026-12-21", status="active",
        snippet="Запуск Бета согласован на 2026-12-25.",
    )
    spurious_multi = verify_synthesized_response(
        "Релиз Альфа отложен, а запуск Бета запрещён.",
        MemoryEvidence(query="релизы", verdict=EvidenceVerdict.CONFIDENT, items=(item_postponed, item_pos_e2)),
        (item_postponed, item_pos_e2),
    )
    assert spurious_multi.used_fallback is True and "spurious_negation_or_caveat" in spurious_multi.violations

    # Path/title digits ("99" in source_rel/title) must NOT authorize unverified numbers in synthesis.
    path_num = verify_synthesized_response("Запуск Альфа запрещён до 24 декабря, 99 проверок.", ev_caveat, (item_caveat,))
    assert path_num.used_fallback is True and "unverified_number:99" in path_num.violations

    # Strict verify_grounded_response on a single-card paraphrase must NOT report false cross_fragment_fact_mismatch.
    single_item = EvidenceItem(
        evidence_id="E1",
        source_rel="Встречи/2026-12-12.md",
        title="2026-12-12 Синк",
        kind="decision",
        valid_from="2026-12-12",
        status="active",
        snippet="12 декабря прошла встреча с Иваном.",
    )
    single_ev = MemoryEvidence(query="встреча с Иваном", verdict=EvidenceVerdict.CONFIDENT, items=(single_item,))
    rejected = verify_grounded_response("Встреча с Иваном была 12 декабря.", single_ev)
    assert rejected.grounded is False and rejected.violations == ("invalid_selection",)

    # Cross-fragment stitching (date from E1 + person from E2 in one sentence) -> safe fallback.
    item_e2 = EvidenceItem(
        evidence_id="E2",
        source_rel="Встречи/2026-12-21.md",
        title="2026-12-21 Синк",
        kind="decision",
        valid_from="2026-12-21",
        status="active",
        snippet="Борис отвечает за деплой Бета.",
    )
    ev_two = MemoryEvidence(query="релиз", verdict=EvidenceVerdict.CONFIDENT, items=(item_ok, item_e2))
    stitched = verify_synthesized_response(
        "Релиз Альфа перенёс Борис на 24 декабря.",
        ev_two,
        (item_ok, item_e2),
    )
    assert stitched.used_fallback is True and "cross_fragment_fact_mismatch" in stitched.violations


def test_engine_grounded_synthesis_and_work_followup_never_leak_to_chat_history(tmp_path):
    vault = tmp_path / "vault"
    (vault / "Системы").mkdir(parents=True)
    (vault / "Встречи").mkdir(parents=True)
    (vault / "Системы" / "QuantumCore.md").write_text(
        "# QuantumCore\nРелиз QuantumCore перенесли на 2026-12-24. Ответственный за QuantumCore — Борис.\n",
        encoding="utf-8",
    )
    (vault / "Встречи" / "2026-12-20.md").write_text(
        "---\ndate: 2026-12-20\ntype: meeting\n---\n# Синк QuantumCore\n\n"
        "## Решения\n- Решили перенести релиз QuantumCore на 2026-12-24.\n"
        "- Ответственный за релиз QuantumCore — Борис.\n",
        encoding="utf-8",
    )
    bridge = ReadOnlyMemoryBridge(graph_dir=vault, cache_dir=tmp_path / "proj")
    llm = _ScriptedLLM(
        deep_replies=[
            "[E1]",
            "Релиз QuantumCore перенесли на 24 декабря.",
            "[E1]",
            "За QuantumCore отвечает Борис.",
        ],
        fast_replies=["Конечно, давай отвлечёмся."],
    )
    cfg = VoiceConfig(
        enabled=True,
        tts_backend="null",
        grounded_synthesis=True,
        work_followup_carryover=True,
    )
    engine = VoiceEngine(cfg, memory_bridge=bridge, llm_client=llm, meeting_probe=lambda: False)
    try:
        # 1. Domain entity question triggers MEMORY_LOOKUP and returns natural verified synthesis.
        t1 = engine.handle_utterance("Что там по QuantumCore?")
        assert t1.intent == IntentKind.MEMORY_LOOKUP.value
        assert t1.grounded is True and t1.used_fallback is False
        assert "24 декабря" in t1.answer_text

        # 2. Follow-up carries topic into lookup instead of generic clarification prompt.
        t2 = engine.handle_utterance("хорошо а кто")
        assert t2.intent == IntentKind.MEMORY_LOOKUP.value
        assert t2.grounded is True and "Борис" in t2.answer_text

        # 3. Third-person / personal ambiguous question right after a work turn MUST ask for clarification,
        # NOT inherit the work topic into a graph lookup.
        deep_before = len([c for c in llm.calls if c["tier"] == "deep"])
        t_personal = engine.handle_utterance("сколько ей лет")
        assert t_personal.answer_text == "Уточни, пожалуйста, о чём именно речь."
        assert len([c for c in llm.calls if c["tier"] == "deep"]) == deep_before

        # 4. Subsequent chitchat MUST NOT see work facts in fast LLM history and clears work carryover.
        t3 = engine.handle_utterance("я устал от встреч давай поболтаем")
        assert t3.intent == IntentKind.CHITCHAT.value
        fast_calls = [c for c in llm.calls if c["tier"] == "fast"]
        assert len(fast_calls) == 1
        fast_dump = " ".join(m["content"] for m in fast_calls[0]["messages"])
        assert "QuantumCore" not in fast_dump and "Борис" not in fast_dump and "24 декабря" not in fast_dump
        assert engine._work_history == []
    finally:
        engine.close()
        bridge.close()


def test_work_followup_carryover_expires_after_90s_and_clears_on_chitchat_and_no_lookup(tmp_path):
    vault = tmp_path / "vault"
    (vault / "Системы").mkdir(parents=True)
    (vault / "Встречи").mkdir(parents=True)
    (vault / "Системы" / "QuantumCore.md").write_text(
        "# QuantumCore\nОтветственный за QuantumCore — Борис.\n",
        encoding="utf-8",
    )
    (vault / "Встречи" / "2026-12-20.md").write_text(
        "---\ndate: 2026-12-20\ntype: meeting\n---\n# Синк QuantumCore\n\n"
        "## Решения\n- Ответственный за QuantumCore — Борис.\n",
        encoding="utf-8",
    )
    now = [1000.0]
    bridge = ReadOnlyMemoryBridge(graph_dir=vault, cache_dir=tmp_path / "proj")
    llm = _ScriptedLLM(
        deep_replies=[
            "[E1]",
            "За QuantumCore отвечает Борис.",
            "[E1]",
            "За QuantumCore отвечает Борис.",
        ],
        fast_replies=["Понял, давай поговорим о другом."],
    )
    cfg = VoiceConfig(
        enabled=True,
        tts_backend="null",
        grounded_synthesis=True,
        work_followup_carryover=True,
    )
    engine = VoiceEngine(
        cfg,
        memory_bridge=bridge,
        llm_client=llm,
        meeting_probe=lambda: False,
        clock=lambda: now[0],
    )
    try:
        t1 = engine.handle_utterance("Что там по QuantumCore?")
        assert t1.intent == IntentKind.MEMORY_LOOKUP.value and t1.grounded is True

        # Advance past 90 s window: follow-up must NOT reuse stale topic.
        now[0] += 95.0
        deep_before = len([c for c in llm.calls if c["tier"] == "deep"])
        t_expired = engine.handle_utterance("хорошо а кто")
        assert t_expired.answer_text == "Уточни, пожалуйста, о чём именно речь."
        assert len([c for c in llm.calls if c["tier"] == "deep"]) == deep_before

        # Fresh work turn, then NDJSON set_session_no_lookup clears work_history immediately.
        t2 = engine.handle_utterance("Что там по QuantumCore?")
        assert t2.intent == IntentKind.MEMORY_LOOKUP.value and len(engine._work_history) == 1
        out_events: list[dict] = []
        import io
        import json as _json
        stdin = io.StringIO(_json.dumps({"cmd": "set_session_no_lookup", "enabled": True}) + "\n")
        stdout = io.StringIO()
        engine.run_ndjson_stdio(stdin, stdout)
        for line in stdout.getvalue().splitlines():
            out_events.append(_json.loads(line))
        assert any(ev.get("type") == "session_no_lookup" and ev.get("enabled") is True for ev in out_events)
        assert engine._work_history == []
    finally:
        engine.close()
        bridge.close()
