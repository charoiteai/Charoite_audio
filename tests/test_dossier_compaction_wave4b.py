"""Tests for Wave 4b threshold dossier tail compaction and opt-in nightly integration."""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import importlib.util
import os
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from charoite_graph import dossier  # noqa: E402
from charoite_graph import dossier_compaction as dc  # noqa: E402
from charoite_graph import safe_write  # noqa: E402
import dossier_compaction_runner as dcr  # noqa: E402
import dossier_incremental as di  # noqa: E402


def _load(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


nightly_dossier = _load("nightly_dossier")


def _sample_dossier(
    *,
    history_lines: list[str] | None = None,
    decisions_lines: list[str] | None = None,
    open_lines: list[str] | None = None,
    sources_lines: list[str] | None = None,
    manual_text: str = "- Ручная заметка владельца\n",
    extra_frontmatter: str = "",
) -> str:
    hist = history_lines if history_lines is not None else [
        "- 2026-06-01: стартовали пилот модуля кедр [[2026-06-01_старт]]",
        "- 2026-06-15: согласовали схему обмена [[2026-06-15_схема]]",
        "- 2026-07-01: выбрали базовый формат кэша [[2026-07-01_формат]]",
        "- 2026-07-10: проверили нагрузку на узле [[2026-07-10_нагрузка]]",
        "- 2026-07-20: закрыли первую итерацию [[2026-07-20_итерация1]]",
        "- 2026-08-01: уточнили лимит памяти [[2026-08-01_память]]",
        "- 2026-08-10: добавили контроль ошибок [[2026-08-10_контроль]]",
        "- 2026-08-20: завершили пилотную фазу [[2026-08-20_пилот]]",
        "- 2026-12-10: подготовили релизный прогон [[2026-12-10_релиз]]",
        "Примечание без даты: наблюдаем за задержкой",
    ]
    decs = decisions_lines if decisions_lines is not None else [
        "- Используем локальный кэш для модуля кедр [[2026-07-01_формат]]",
        "- ~~Старый протокол [[2026-06-01_старт]]~~",
        "- Временный шаг (superseded_by: 2026-07-01) [[2026-06-15_схема]]",
    ]
    opens = open_lines if open_lines is not None else [
        "- [ ] Проверить резервную копию узла [[2026-12-10_релиз]]",
        "- [x] Собрать базовый макет [[2026-06-01_старт]]",
        "- Согласовать окно миграции [[2026-12-10_релиз]]",
    ]
    srcs = sources_lines if sources_lines is not None else [
        "- **Встречи:** [[2026-06-01_старт]] · [[2026-12-10_релиз]]",
    ]
    fm_extra = f"{extra_frontmatter.rstrip()}\n" if extra_frontmatter else ""
    return (
        "---\n"
        "type: досье\n"
        "тема: кедр\n"
        "собрано: 2026-12-10\n"
        "источников: 2\n"
        "отпечаток: abc12345\n"
        f"{fm_extra}"
        "---\n\n"
        "# Досье: кедр\n\n"
        "> Собрано автоматически ночным проходом. Правки руками сохранятся:\n"
        "> при пересборке раздел «Правки автора» не трогается.\n\n"
        "## Сейчас\n\n"
        "- Модуль кедр готов к выпуску [[2026-12-10_релиз]]\n\n"
        "## Как пришли\n\n"
        + "\n".join(hist)
        + "\n\n"
        "## Решено\n\n"
        + "\n".join(decs)
        + "\n\n"
        "## Открыто\n\n"
        + "\n".join(opens)
        + "\n\n"
        "## Кто в теме\n\n"
        "- Анна — координатор [[2026-12-10_релиз]]\n\n"
        "## Источники\n"
        + "\n".join(srcs)
        + "\n\n"
        "## Правки автора\n\n"
        + manual_text
    )


def _archive_summary_for(links: list[str]) -> str:
    joined = ", ".join(f"[[{lnk}]]" for lnk in links)
    return f"- Архив пилота кедр: основные этапы и решения пройдены ({joined})."


# ──────────────────── Opt-in Gate & Thresholds ────────────────────


def test_compaction_enabled_strict_is_true_gate():
    assert dc.compaction_enabled(None) is False
    assert dc.compaction_enabled({}) is False
    assert dc.compaction_enabled({"sufler": None}) is False
    assert dc.compaction_enabled({"sufler": True}) is False
    assert dc.compaction_enabled({"sufler": "true"}) is False
    assert dc.compaction_enabled({"sufler": []}) is False
    assert dc.compaction_enabled({"sufler": {"dossier_compaction": False}}) is False
    assert dc.compaction_enabled({"sufler": {"dossier_compaction": 1}}) is False
    assert dc.compaction_enabled({"sufler": {"dossier_compaction": "true"}}) is False
    assert dc.compaction_enabled({"sufler": {"dossier_compaction": True}}) is True


def test_should_compact_thresholds_and_edge_cases():
    today = dt.date(2026, 12, 20)
    full_doc = _sample_dossier()

    # Trigger 1: >= 8 aged entries (> 90 days)
    dec_age = dc.should_compact(full_doc, today=today)
    assert dec_age.needed is True
    assert dec_age.reason.startswith("aged_entries:8>=8")
    assert dec_age.cutoff_date == "2026-09-21"
    assert len(dec_age.old_entries) == 8
    assert len(dec_age.recent_entries) == 2
    assert len(dec_age.required_links) == 8

    # Below thresholds: only 2 aged entries and small body
    small_doc = _sample_dossier(history_lines=[
        "- 2026-06-01: ранний этап [[2026-06-01_старт]]",
        "- 2026-06-15: второй этап [[2026-06-15_схема]]",
        "- 2026-12-15: свежий этап [[2026-12-15_свежее]]",
    ])
    dec_small = dc.should_compact(small_doc, today=today)
    assert dec_small.needed is False and dec_small.reason == "below_thresholds"

    # Trigger 2: budget ratio exceeded with >= 2 entries older than recent_window_days
    small_body_len = len(dossier._parse_dossier(small_doc).body)
    # Exact body_chars == int(budget_chars * trigger_ratio) triggers; budget_chars=0 does NOT
    dec_exact_budget = dc.should_compact(small_doc, budget_chars=small_body_len, trigger_ratio=1.0, today=today)
    assert dec_exact_budget.needed is True and dec_exact_budget.reason.startswith("budget_ratio:")
    dec_half_budget = dc.should_compact(small_doc, budget_chars=small_body_len + 200, trigger_ratio=0.5, today=today)
    assert dec_half_budget.needed is True and dec_half_budget.cutoff_date == "2026-11-20"
    assert dc.should_compact(small_doc, budget_chars=0, trigger_ratio=0.5, today=today).needed is False

    # Boundary clamps: age_days<=0 -> 1 day, recent_window_days<=0 -> 1 day, min_old_entries<=0 -> 1, budget requires >=2
    only_recent = _sample_dossier(history_lines=["- 2026-12-20: сегодня [[2026-12-20_сегодня]]"])
    dec_min0 = dc.should_compact(only_recent, min_old_entries=0, age_days=0, today=today)
    assert dec_min0.needed is False and dec_min0.cutoff_date == "2026-12-19"
    dec_win0 = dc.should_compact(small_doc, budget_chars=100, trigger_ratio=0.5, recent_window_days=0, today=today)
    assert dec_win0.needed is True and dec_win0.cutoff_date == "2026-12-19"
    one_old = _sample_dossier(history_lines=[
        "- 2026-06-01: единственный старый [[2026-06-01_старт]]",
        "- 2026-12-19: свежий [[2026-12-19_свежее]]",
    ])
    assert dc.should_compact(one_old, budget_chars=100, trigger_ratio=0.5, today=today).needed is False

    # Incomplete dossier or malformed compaction markers refuse cleanly
    assert dc.should_compact("# неполное досье\n").needed is False
    bad_markers = _sample_dossier(history_lines=[
        "<!-- compaction:start v1 cutoff:2026-09-01 -->",
        "- 2026-06-01: без закрытия [[2026-06-01_старт]]",
    ])
    dec_bad = dc.should_compact(bad_markers, today=today)
    assert dec_bad.needed is False and "malformed archive markers" in dec_bad.reason

    # Next version monotonic
    assert dc.next_compaction_version(full_doc) == 1
    assert dc.next_compaction_version(
        "<!-- compaction:start v2 cutoff:2026-09-01 -->\n<!-- compaction:end -->\n"
    ) == 3

    # Prompt builder includes theme, cutoff, previous archive body, and required links
    sys_p, user_p = dc.build_compaction_prompt(
        "кедр",
        dec_age.old_entries[:2],
        ("<!-- compaction:start v1 cutoff:2026-08-01 -->", "### Архивная сводка (до 2026-08-01)", "- Старый блок"),
        cutoff_date=dec_age.cutoff_date,
        required_links=("2026-06-01_старт", "2026-06-15_схема"),
    )
    assert "архивную сводку" in sys_p.lower()
    assert "[[2026-06-01_старт]]" in user_p and "Старый блок" in user_p
    assert "compaction:start" not in user_p


# ──────────────────── Apply & Conservation Invariants ────────────────────


def test_apply_compaction_invariants_and_refusals():
    doc = _sample_dossier()
    today = dt.date(2026, 12, 20)
    dec = dc.should_compact(doc, today=today)
    assert dec.needed is True
    summary = _archive_summary_for(list(dec.required_links))

    res = dc.apply_compaction(
        doc,
        summary,
        cutoff_date=dec.cutoff_date,
        version=1,
        old_entries=dec.old_entries,
    )
    assert res.version == 1
    assert res.compacted_count == 8
    assert res.chars_after < res.chars_before
    assert "<!-- compaction:start v1 cutoff:2026-09-21 -->" in res.text
    assert "### Архивная сводка (до 2026-09-21)" in res.text
    assert "<!-- compaction:end -->" in res.text
    assert "- 2026-12-10: подготовили релизный прогон [[2026-12-10_релиз]]" in res.text
    assert "Примечание без даты: наблюдаем за задержкой" in res.text
    assert "- Ручная заметка владельца\n" in res.text

    # Re-evaluating after compaction: archived lines are excluded from old_entries count
    dec_after = dc.should_compact(res.text, today=today)
    assert dec_after.needed is False and len(dec_after.old_entries) == 0

    # Auto-detected old_entries=None path works identically
    res_auto = dc.apply_compaction(doc, summary, cutoff_date=dec.cutoff_date, version=1)
    assert res_auto.text == res.text

    # Reject invalid cutoff, version < 1, empty summary, CRLF, reserved headings/markers, dropped link
    for bad_cut in ("", "2026-99-99", "not-a-date"):
        with pytest.raises(dc.CompactionRefused, match="invalid cutoff_date"):
            dc.apply_compaction(doc, summary, cutoff_date=bad_cut)
    with pytest.raises(dc.CompactionRefused, match="version"):
        dc.apply_compaction(doc, summary, cutoff_date=dec.cutoff_date, version=0)
    with pytest.raises(dc.CompactionRefused, match="empty"):
        dc.apply_compaction(doc, "   ", cutoff_date=dec.cutoff_date)
    with pytest.raises(dc.CompactionRefused, match="line separators"):
        dc.apply_compaction(doc, summary + "\r\n", cutoff_date=dec.cutoff_date)
    with pytest.raises(dc.CompactionRefused, match="reserved dossier section heading"):
        dc.apply_compaction(doc, "## Решено\n" + summary, cutoff_date=dec.cutoff_date)
    with pytest.raises(dc.CompactionRefused, match="reserved compaction"):
        dc.apply_compaction(doc, "### Архивная сводка\n" + summary, cutoff_date=dec.cutoff_date)
    with pytest.raises(dc.CompactionRefused, match="reserved compaction"):
        dc.apply_compaction(doc, "<!-- compaction:end -->\n" + summary, cutoff_date=dec.cutoff_date)
    with pytest.raises(dc.CompactionRefused, match="2026-06-15_схема"):
        dc.apply_compaction(doc, "- Сводка без ссылок [[2026-06-01_старт]]", cutoff_date=dec.cutoff_date)

    # Exact cutoff boundary stays in recent_entries (both auto-detect and explicit old_entries)
    dup_line = "- 2026-06-01: дубль этапа [[2026-06-01_старт]]"
    dup_doc = _sample_dossier(history_lines=[
        dup_line,
        dup_line,
        "- 2026-09-21: ровно на границе [[2026-09-21_граница]]",
    ])
    res_auto_cut = dc.apply_compaction(
        dup_doc,
        "- Архив этапа ([[2026-06-01_старт]]).",
        cutoff_date="2026-09-21",
    )
    assert res_auto_cut.compacted_count == 2
    assert "- 2026-09-21: ровно на границе [[2026-09-21_граница]]" in res_auto_cut.text
    res_dup = dc.apply_compaction(
        dup_doc,
        "- Архив этапа ([[2026-06-01_старт]]).",
        cutoff_date="2026-09-21",
        old_entries=(dup_line,),
    )
    assert res_dup.text.count(dup_line) == 1
    assert "- 2026-09-21: ровно на границе [[2026-09-21_граница]]" in res_dup.text

    # Reject bad old_entries: non-bullet, >= cutoff, missing from history, duplicate overcount, or empty
    with pytest.raises(dc.CompactionRefused, match="no aged chronology"):
        dc.apply_compaction(doc, summary, cutoff_date="2026-01-01")
    with pytest.raises(dc.CompactionRefused, match="dated chronology bullets"):
        dc.apply_compaction(doc, summary, cutoff_date=dec.cutoff_date, old_entries=("Не буллит",))
    with pytest.raises(dc.CompactionRefused, match="not older than cutoff"):
        dc.apply_compaction(
            doc, summary, cutoff_date=dec.cutoff_date,
            old_entries=("- 2026-12-10: подготовили релизный прогон [[2026-12-10_релиз]]",),
        )
    with pytest.raises(dc.CompactionRefused, match="not older than cutoff"):
        dc.apply_compaction(
            doc, summary, cutoff_date="2026-06-01",
            old_entries=("- 2026-06-01: стартовали пилот модуля кедр [[2026-06-01_старт]]",),
        )
    with pytest.raises(dc.CompactionRefused, match="absent from non-archived"):
        dc.apply_compaction(
            doc, summary, cutoff_date=dec.cutoff_date,
            old_entries=("- 2026-05-01: чужая строка [[2026-05-01_чужое]]",),
        )
    with pytest.raises(dc.CompactionRefused, match="absent from non-archived"):
        dc.apply_compaction(
            doc, summary, cutoff_date=dec.cutoff_date,
            old_entries=(dec.old_entries[0], dec.old_entries[0]),
        )

    # Reject CRLF dossier, incomplete dossier, nested/unexpected/unclosed markers
    with pytest.raises(dc.CompactionRefused, match="unsupported line endings"):
        dc.apply_compaction(doc.replace("\n", "\r\n"), summary, cutoff_date=dec.cutoff_date)
    with pytest.raises(dc.CompactionRefused, match="refusing to compact incomplete"):
        dc.apply_compaction("# битый файл\n", summary, cutoff_date=dec.cutoff_date)
    for broken_hist, msg in (
        (["<!-- compaction:start v1 cutoff:2026-08-01 -->", "<!-- compaction:start v2 cutoff:2026-09-01 -->"], "nested"),
        (["<!-- compaction:end -->"], "unexpected"),
        (["<!-- compaction:start v1 cutoff:2026-08-01 -->", "- текст"], "unclosed"),
    ):
        with pytest.raises(dc.CompactionRefused, match=msg):
            dc.apply_compaction(_sample_dossier(history_lines=broken_hist), summary, cutoff_date=dec.cutoff_date)

    # Direct verify_compaction_invariants catches every tampered invariant
    with pytest.raises(dc.CompactionRefused, match="Author edits"):
        dc.verify_compaction_invariants(doc, res.text.replace("Ручная заметка владельца", "Другая заметка"))
    with pytest.raises(dc.CompactionRefused, match="Sources section"):
        dc.verify_compaction_invariants(doc, res.text.replace("2026-06-01_старт]] ·", "2026-06-02_иное]] ·"))
    with pytest.raises(dc.CompactionRefused, match="before history"):
        dc.verify_compaction_invariants(doc, res.text.replace("готов к выпуску", "изменён статус"))
    with pytest.raises(dc.CompactionRefused, match="after history"):
        dc.verify_compaction_invariants(doc, res.text.replace("координатор", "наблюдатель"))
    with pytest.raises(dc.CompactionRefused, match="source citation link lost"):
        dc.verify_compaction_invariants(doc, res.text, required_link_keys={"missing_source_link"})
    with pytest.raises(dc.CompactionRefused, match="recent or undated"):
        dc.verify_compaction_invariants(
            doc, res.text, expected_kept_lines=("Примечание без даты: пропало",),
        )
    # Direct active claim conservation (test with controlled tampered candidate bypassing suffix check via unit state)
    state = dc.extract_protected_state(doc, compacted_entries=dec.old_entries)
    assert state.active_decisions == ("используем локальный кэш для модуля кедр [[2026-07-01_формат]]",)
    assert "проверить резервную копию узла [[2026-12-10_релиз]]" in state.active_open_items
    assert "собрать базовый макет [[2026-06-01_старт]]" not in state.active_open_items
    assert len(state.active_open_items) == 2
    assert len(state.compacted_links) == 8
    assert dc._norm_claim("  Кедр   план ") == "кедр план"
    assert dc._extract_links("[[2026-06-01_старт]] [[2026-06-01_старт|алиас]] [[   ]]") == ("2026-06-01_старт",)
    assert dc._extract_link_keys("текст [[2026-06-01_старт]] [[   ]]") == {"2026-06-01_старт"}
    assert dc._is_inactive_claim("") is True
    assert dc._is_inactive_claim("—") is True
    assert dc._is_inactive_claim("~~зачёркнуто~~") is True
    assert dc._is_inactive_claim("~~один~~ и ~~два~~") is False
    assert dc._is_inactive_claim("пункт superseded_by: 2026-08-01") is True
    assert dc._is_inactive_claim("обычное решение") is False
    assert dc._line_date("2026-02-30 невалидная дата") is None
    with pytest.raises(dc.CompactionRefused, match="missing required dossier section"):
        dc._require_section(dossier._parse_dossier("# пусто\n"), "Как пришли")


# ──────────────────── Full Lifecycle: compact → append → plan → compact v2 ────────────────────


def test_compact_append_plan_recompact_lifecycle(tmp_path: pathlib.Path):
    doc_v0 = _sample_dossier()
    today_1 = dt.date(2026, 12, 20)
    dec_1 = dc.should_compact(doc_v0, today=today_1)
    assert dec_1.needed is True

    # Step 1: Compact v1
    res_v1 = dc.apply_compaction(
        doc_v0,
        _archive_summary_for(list(dec_1.required_links)),
        cutoff_date=dec_1.cutoff_date,
        version=1,
        old_entries=dec_1.old_entries,
    )
    assert dc.next_compaction_version(res_v1.text) == 2

    # Step 2: Check dossier.plan & labeled_body remain completely stable after compaction
    loaded_v1 = dossier.DossierLoad("ok", res_v1.text)
    assert loaded_v1.parsed.complete is True
    assert dossier.labeled_body(res_v1.text) is False

    # Step 3: Verify dossier_incremental.validate_candidate accepts an incremental append
    # that preserves the compacted archive block verbatim and adds a new dated line after it
    new_src_name = "2026-12-22_релиз2"
    new_line = f"- 2026-12-22: выкатили обновление узла кедр [[{new_src_name}]]"
    new_body = loaded_v1.parsed.body.replace(
        "Примечание без даты: наблюдаем за задержкой",
        f"Примечание без даты: наблюдаем за задержкой\n{new_line}",
    )
    # Lexical completeness / opaque markup conservation gate must accept verbatim archive + new line
    di._new_content_positions(loaded_v1, new_body, [new_src_name], [])
    # Tampering with a single char inside the archive block MUST be refused by dossier_incremental!
    tampered_body = new_body.replace("Архив пилота кедр", "Архив пилота иной")
    with pytest.raises(di.Refused, match="opaque markup|lost a prior claim"):
        di._new_content_positions(loaded_v1, tampered_body, [new_src_name], [])

    # Step 4: Re-compact (v2) later in time: previous v1 archive is replaced by a single v2 block
    # and all links from BOTH v1 archive and newly aged lines are conserved!
    doc_v1_plus = res_v1.text.replace(
        "Примечание без даты: наблюдаем за задержкой",
        "\n".join([
            "Примечание без даты: наблюдаем за задержкой",
            new_line,
            "- 2026-12-23: шаг два [[2026-12-23_шаг2]]",
            "- 2026-12-24: шаг три [[2026-12-24_шаг3]]",
            "- 2026-12-25: шаг четыре [[2026-12-25_шаг4]]",
            "- 2026-12-26: шаг пять [[2026-12-26_шаг5]]",
            "- 2026-12-27: шаг шесть [[2026-12-27_шаг6]]",
            "- 2026-12-28: шаг семь [[2026-12-28_шаг7]]",
            "- 2027-06-01: свежая заметка [[2027-06-01_свежее]]",
        ]),
    )
    today_2 = dt.date(2027, 6, 15)
    dec_2 = dc.should_compact(doc_v1_plus, today=today_2)
    assert dec_2.needed is True
    assert dec_2.prev_archive
    assert "2026-06-01_старт" in dec_2.required_links
    assert new_src_name in dec_2.required_links

    # Dropping a link from the old v1 archive MUST be refused on v2 compaction!
    missing_old_link = [lnk for lnk in dec_2.required_links if lnk != "2026-06-01_старт"]
    with pytest.raises(dc.CompactionRefused, match="dropped required source links"):
        dc.apply_compaction(
            doc_v1_plus,
            _archive_summary_for(missing_old_link),
            cutoff_date=dec_2.cutoff_date,
            version=dc.next_compaction_version(doc_v1_plus),
            old_entries=dec_2.old_entries,
        )

    res_v2 = dc.apply_compaction(
        doc_v1_plus,
        _archive_summary_for(list(dec_2.required_links)),
        cutoff_date=dec_2.cutoff_date,
        version=dc.next_compaction_version(doc_v1_plus),
        old_entries=dec_2.old_entries,
    )
    assert res_v2.version == 2
    assert res_v2.text.count("<!-- compaction:start ") == 1
    assert res_v2.text.count("<!-- compaction:end -->") == 1
    assert "<!-- compaction:start v2 " in res_v2.text
    assert "- 2027-06-01: свежая заметка [[2027-06-01_свежее]]" in res_v2.text
    assert "2026-06-01_старт" in res_v2.text and new_src_name in res_v2.text


# ──────────────────── File CAS, Concurrency, Backup, and Symlink Guards ────────────────────


def test_compact_dossier_file_cas_concurrency_backup_and_security(tmp_path: pathlib.Path, monkeypatch):
    doc = _sample_dossier()
    today = dt.date(2026, 12, 20)
    dec = dc.should_compact(doc, today=today)
    summary = _archive_summary_for(list(dec.required_links))

    dpath = tmp_path / "Досье" / "кедр.md"
    dpath.parent.mkdir(parents=True)
    dpath.write_text(doc, encoding="utf-8")
    bdir = dpath.parent / ".backup" / "2026-12-20-compact"

    # Expected snapshot & sha256 mismatch (concurrent edit during LLM call) refuses without touching disk
    snap0 = safe_write.stat_snapshot(dpath)
    sha0 = hashlib.sha256(doc.encode("utf-8")).hexdigest()
    with pytest.raises(dc.CompactionRefused, match="changed before compaction"):
        dc.compact_dossier_file(
            dpath, summary, cutoff_date=dec.cutoff_date, old_entries=dec.old_entries,
            expected_snapshot=(*snap0[:-1], snap0[-1] + 1),
        )
    with pytest.raises(dc.CompactionRefused, match="content changed"):
        dc.compact_dossier_file(
            dpath, summary, cutoff_date=dec.cutoff_date, old_entries=dec.old_entries,
            expected_snapshot=snap0, expected_sha256="0" * 64,
        )
    assert dpath.read_text(encoding="utf-8") == doc

    # Successful compaction creates pre-replace backup (including existing backup_dir & 8-hex suffix) and writes atomically
    res = dc.compact_dossier_file(
        dpath, summary, cutoff_date=dec.cutoff_date, version=1,
        old_entries=dec.old_entries, backup_dir=bdir,
        expected_snapshot=snap0, expected_sha256=sha0,
    )
    assert dpath.read_text(encoding="utf-8") == res.text
    backups = list(bdir.glob("кедр.pre-compact-v1-*.md"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == doc
    assert len(backups[0].stem.rsplit("-", 1)[-1]) == 8

    # Reusing an existing backup_dir succeeds; colliding backup filename refuses via expect_absent=True
    dpath_reuse = tmp_path / "Досье" / "кедр_reuse.md"
    dpath_reuse.write_text(doc, encoding="utf-8")
    dc.compact_dossier_file(
        dpath_reuse, summary, cutoff_date=dec.cutoff_date, version=1,
        old_entries=dec.old_entries, backup_dir=bdir,
    )
    assert len(list(bdir.glob("кедр_reuse.pre-compact-v1-*.md"))) == 1

    dpath_col = tmp_path / "Досье" / "кедр_col.md"
    dpath_col.write_text(doc, encoding="utf-8")
    fixed_now = dt.datetime(2026, 12, 20, 10, 0, 0, tzinfo=dt.timezone.utc)
    class _FixedDT(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now
    monkeypatch.setattr(dc.dt, "datetime", _FixedDT)
    monkeypatch.setattr(dc.uuid, "uuid4", lambda: type("U", (), {"hex": "1234567890abcdef"})())
    existing_backup = bdir / "кедр_col.pre-compact-v1-20261220T100000000000Z-12345678.md"
    existing_backup.write_text("existing", encoding="utf-8")
    with pytest.raises(dc.CompactionRefused, match="backup file already exists"):
        dc.compact_dossier_file(
            dpath_col, summary, cutoff_date=dec.cutoff_date, version=1,
            old_entries=dec.old_entries, backup_dir=bdir,
        )
    assert existing_backup.read_text(encoding="utf-8") == "existing"
    monkeypatch.undo()

    # Exact MAX_DOSSIER_BYTES boundary allowed (both fstat and read loop)
    doc_len = len(doc.encode("utf-8"))
    dpath_exact = tmp_path / "Досье" / "кедр_exact.md"
    dpath_exact.write_text(doc, encoding="utf-8")
    txt_exact, _ = dc._read_regular_utf8_dossier(dpath_exact, max_bytes=doc_len)
    assert txt_exact == doc
    real_fstat_ex = dc.os.fstat
    monkeypatch.setattr(
        dc.os, "fstat",
        lambda fd: type("St", (), {"st_mode": real_fstat_ex(fd).st_mode, "st_nlink": 1, "st_size": 0, "st_mtime_ns": 1, "st_ino": 1})(),
    )
    txt_exact2, _ = dc._read_regular_utf8_dossier(dpath_exact, max_bytes=doc_len)
    assert txt_exact2 == doc
    monkeypatch.undo()

    # Concurrent change right before safe_write commit refuses cleanly
    dpath2 = tmp_path / "Досье" / "кедр2.md"
    dpath2.write_text(doc, encoding="utf-8")
    monkeypatch.setattr(dc.safe_write, "write_text", lambda *_a, **_k: False)
    with pytest.raises(dc.CompactionRefused, match="concurrently"):
        dc.compact_dossier_file(dpath2, summary, cutoff_date=dec.cutoff_date, old_entries=dec.old_entries)
    monkeypatch.undo()

    # Security checks: missing file, symlink target, symlink backup dir, hardlink, directory, bad UTF-8, size limit
    with pytest.raises(dc.CompactionRefused, match="missing"):
        dc.compact_dossier_file(tmp_path / "nope.md", summary, cutoff_date=dec.cutoff_date)

    sym_file = tmp_path / "sym_dossier.md"
    sym_file.symlink_to(dpath2)
    with pytest.raises(dc.CompactionRefused, match="symlink target"):
        dc.compact_dossier_file(sym_file, summary, cutoff_date=dec.cutoff_date)

    sym_bdir = tmp_path / "sym_backup"
    sym_bdir.symlink_to(bdir)
    with pytest.raises(dc.CompactionRefused, match="symlink backup_dir"):
        dc.compact_dossier_file(dpath2, summary, cutoff_date=dec.cutoff_date, backup_dir=sym_bdir)

    hardlink = tmp_path / "hardlink.md"
    os.link(dpath2, hardlink)
    try:
        with pytest.raises(dc.CompactionRefused, match="regular unique file"):
            dc.compact_dossier_file(hardlink, summary, cutoff_date=dec.cutoff_date)
    finally:
        hardlink.unlink()

    with pytest.raises(dc.CompactionRefused, match="regular unique file"):
        dc.compact_dossier_file(dpath.parent, summary, cutoff_date=dec.cutoff_date)

    bad_utf8 = tmp_path / "bad_utf8.md"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(dc.CompactionRefused, match="invalid UTF-8"):
        dc.compact_dossier_file(bad_utf8, summary, cutoff_date=dec.cutoff_date)

    monkeypatch.setattr(dc, "MAX_DOSSIER_BYTES", 32)
    with pytest.raises(dc.CompactionRefused, match="exceeds"):
        dc.compact_dossier_file(dpath2, summary, cutoff_date=dec.cutoff_date)
    monkeypatch.undo()

    # Read-loop size check (when fstat reports st_size=0 but file exceeds max_bytes)
    real_fstat = dc.os.fstat
    monkeypatch.setattr(
        dc.os, "fstat",
        lambda fd: type("St", (), {"st_mode": real_fstat(fd).st_mode, "st_nlink": 1, "st_size": 0})(),
    )
    with pytest.raises(dc.CompactionRefused, match="exceeds"):
        dc._read_regular_utf8_dossier(dpath2, max_bytes=16)
    monkeypatch.undo()


# ──────────────────── Nightly Opt-In Integration ────────────────────


def test_nightly_dossier_opt_in_compaction_and_isolation(tmp_path: pathlib.Path, monkeypatch):
    graph = tmp_path / "work_graph"
    (graph / "Ядра").mkdir(parents=True)
    (graph / "Встречи").mkdir(parents=True)
    dossier_dir = graph / "Досье"
    dossier_dir.mkdir(parents=True)

    # Create 3 source meetings referencing topic "кедр" so cluster exists
    for m_name in ("2026-06-01_старт", "2026-07-01_формат", "2026-12-10_релиз"):
        (graph / "Встречи" / f"{m_name}.md").write_text(
            f"# {m_name}\n\nОбсудили [[кедр]] подробно.\n", encoding="utf-8",
        )
    (graph / "Ядра" / "кедр.md").write_text("# кедр\n\nЯдро модуля кедр.\n", encoding="utf-8")

    # Compute real fingerprint so _scan skips rebuild/add and leaves dossier unchanged
    snap_scan = dossier.scan_snapshot(graph, schema=nightly_dossier.CHAROITE, strict=True)
    cl = dossier.clusters(snap_scan.files, snap_scan.backlinks, schema=nightly_dossier.CHAROITE)
    assert "кедр" in cl
    fp = dossier.fingerprint(cl["кедр"], snap_scan.files)

    # Dossier qualifying for compaction
    doc = _sample_dossier().replace("отпечаток: abc12345", f"отпечаток: {fp}")
    dpath = dossier_dir / "кедр.md"
    dpath.write_text(doc, encoding="utf-8")

    data_root = tmp_path / "root"
    (data_root / "logs").mkdir(parents=True)
    monkeypatch.setattr(nightly_dossier, "_root", lambda: data_root)
    monkeypatch.setattr(nightly_dossier.live_gate, "night_window_open", lambda *_a, **_k: True)
    monkeypatch.setattr(nightly_dossier.live_gate, "night_wait_cap", lambda w, **_k: w)
    monkeypatch.setattr(nightly_dossier, "generator_label", lambda _c: "")

    @contextlib.contextmanager
    def _fake_snapshot(g_path, _wait=0):
        yield type("Cap", (), {"graph": g_path})()

    monkeypatch.setattr(nightly_dossier, "_graph_snapshot", _fake_snapshot)
    monkeypatch.setattr(nightly_dossier.graphs, "read_dossier_quarantine", lambda *_a, **_k: {})
    monkeypatch.setattr(nightly_dossier.graphs, "commit_dossier_quarantine", lambda *_a, **_k: None)

    llm_calls: list[str] = []

    def _fake_compact_summary(theme, old_entries, prev_archive, *, cutoff_date, required_links, c):
        llm_calls.append(theme)
        return _archive_summary_for(list(required_links))

    monkeypatch.setattr(dcr, "compact_dossier_summary", _fake_compact_summary)

    # Mode 0: dry=True with opt-in ON -> never runs compaction
    nightly_dossier.run_all([graph], {"sufler": {"dossier_compaction": True}}, full=False, dry=True, budget_s=600)
    assert llm_calls == []
    assert dpath.read_text(encoding="utf-8") == doc

    # Mode 1: Default config (opt-in OFF) -> zero compaction calls, dossier byte-identical
    nightly_dossier.run_all([graph], {"sufler": {}}, full=False, dry=False, budget_s=600)
    assert llm_calls == []
    assert dpath.read_text(encoding="utf-8") == doc

    # Mode 2: Revised dossier (with `ревизия:` in frontmatter) and labeled_body dossier are skipped even when opt-in ON
    dpath.write_text(
        _sample_dossier(extra_frontmatter="ревизия: 2026-12-15").replace("отпечаток: abc12345", f"отпечаток: {fp}"),
        encoding="utf-8",
    )
    nightly_dossier.run_all([graph], {"sufler": {"dossier_compaction": True}}, full=False, dry=False, budget_s=600)
    assert llm_calls == []
    dpath.write_text(doc.replace("Анна — координатор", "Спикер 1 — координатор"), encoding="utf-8")
    nightly_dossier.run_all([graph], {"sufler": {"dossier_compaction": True}}, full=False, dry=False, budget_s=600)
    assert llm_calls == []

    # Mode 3: Opt-in ON with normal dossier -> compacts cleanly + writes pre-compact backup
    dpath.write_text(doc, encoding="utf-8")
    nightly_dossier.run_all([graph], {"sufler": {"dossier_compaction": True}}, full=False, dry=False, budget_s=600)
    assert llm_calls == ["кедр"]
    compacted_text = dpath.read_text(encoding="utf-8")
    assert "<!-- compaction:start v1 " in compacted_text
    assert list((dossier_dir / ".backup").rglob("кедр.pre-compact-v1-*.md"))

    # Mode 4: Refused summary (e.g. dropped link) leaves dossier untouched and does not crash run_all
    dpath.write_text(doc, encoding="utf-8")
    monkeypatch.setattr(dcr, "compact_dossier_summary", lambda *_a, **_k: "- битая сводка без ссылок")
    res_bad = nightly_dossier.run_all(
        [graph], {"sufler": {"dossier_compaction": True}}, full=False, dry=False, budget_s=600,
    )
    assert not res_bad.scan_failed
    assert dpath.read_text(encoding="utf-8") == doc

    # Direct compact_dossier_summary seam test (local_complete kwargs & budget_guard + runner budget/lock branches)
    calls: list[dict] = []
    monkeypatch.undo()
    monkeypatch.setattr(dcr.dossier_incremental, "_stage_config", lambda c, *_a: c)
    monkeypatch.setattr(
        dcr.dossier_incremental, "local_complete",
        lambda prompt, c, **kw: calls.append({"prompt": prompt, **kw}) or "  - Сводка ([[2026-06-01_старт]])  ",
    )
    out_sum = dcr.compact_dossier_summary(
        "кедр", ("- 2026-06-01: этап [[2026-06-01_старт]]",), (),
        cutoff_date="2026-09-21", required_links=("2026-06-01_старт",), c={"llm": {}},
    )
    assert out_sum == "- Сводка ([[2026-06-01_старт]])"
    assert calls and calls[0]["think"] is False and calls[0]["temperature"] == 0

    # Runner helper edge cases: budget exhausted, busy lock, exception handling, return counts
    assert dcr._remaining_budget(None, 0.0, 10.0) is None
    assert dcr._remaining_budget(10.0, 2.0, 5.0) == 7.0
    assert dcr._remaining_budget(10.0, 0.0, 15.0) == 0.0
    g_fake = type("G", (), {
        "graph": graph, "folder": dossier_dir, "cl": {"кедр": []}, "today": "2026-12-20",
        "stamp": "2026-12-20_010000", "reads": nightly_dossier._DossierReads(),
    })()
    nw_kwargs: list[dict] = []
    monkeypatch.setattr(dcr.live_gate, "night_window_open", lambda *_a, **kw: nw_kwargs.append(kw) or True)
    monkeypatch.setattr(dcr.live_gate, "night_wait_cap", lambda w, **_k: w)
    # Zero remaining budget immediately breaks without calling LLM
    assert dcr.compact_graph_dossiers(
        g_fake, {}, root=data_root, budget_s=5.0, started=0.0,
        graph_snapshot=_fake_snapshot, clock=lambda: 5.0, wall_clock=lambda: 100.0,
    ) == (0, 0)
    # Damaged dossier (non-empty text with state=="damaged") skipped cleanly
    dmg_path = dossier_dir / "кедр.md"
    dmg_path.write_bytes(b"\xff\xfe" + doc.encode("utf-8"))
    g_fake.reads = nightly_dossier._DossierReads()
    assert dcr.compact_graph_dossiers(
        g_fake, {}, root=data_root, budget_s=None, started=0.0,
        graph_snapshot=_fake_snapshot, clock=lambda: 1.0, wall_clock=lambda: 100.0,
    ) == (0, 0)
    assert nw_kwargs and "default" not in nw_kwargs[-1]
    dmg_path.write_text(doc, encoding="utf-8")
    g_fake.reads = nightly_dossier._DossierReads()

    # Busy lock returns (0, 1) and invokes budget_guard callback (budget_s=None passes)
    summary_ok = _archive_summary_for(list(dc.should_compact(doc, today=dt.date(2026, 12, 20)).required_links))

    def _checked_summary(*_a, **_k):
        di._check_budget()
        return summary_ok

    monkeypatch.setattr(dcr, "compact_dossier_summary", _checked_summary)
    @contextlib.contextmanager
    def _busy_snap(_g, _w=0):
        yield None
    assert dcr.compact_graph_dossiers(
        g_fake, {}, root=data_root, budget_s=None, started=0.0,
        graph_snapshot=_busy_snap, clock=lambda: 1.0, wall_clock=lambda: 100.0,
    ) == (0, 1)

    # Budget callback hits exact rem == 0.0 inside LLM call -> raises BudgetExhausted and breaks cleanly
    ticks = iter([1.0, 10.0, 10.0])
    assert dcr.compact_graph_dossiers(
        g_fake, {}, root=data_root, budget_s=10.0, started=0.0,
        graph_snapshot=_fake_snapshot, clock=lambda: next(ticks), wall_clock=lambda: 100.0,
    ) == (0, 0)
    assert nw_kwargs[-1].get("default") == 9.0

    # Exception during summary returns (0, 1); BudgetExhausted breaks cleanly (0, 0)
    monkeypatch.setattr(dcr, "compact_dossier_summary", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("err")))
    assert dcr.compact_graph_dossiers(
        g_fake, {}, root=data_root, budget_s=100.0, started=0.0,
        graph_snapshot=_fake_snapshot, clock=lambda: 1.0, wall_clock=lambda: 100.0,
    ) == (0, 1)
    monkeypatch.setattr(dcr, "compact_dossier_summary", lambda *_a, **_k: (_ for _ in ()).throw(di.BudgetExhausted("out")))
    assert dcr.compact_graph_dossiers(
        g_fake, {}, root=data_root, budget_s=100.0, started=0.0,
        graph_snapshot=_fake_snapshot, clock=lambda: 1.0, wall_clock=lambda: 100.0,
    ) == (0, 0)
    # Refused write returns (0, 1); successful compaction with active budget callback returns (1, 0)
    monkeypatch.setattr(dcr, "compact_dossier_summary", lambda *_a, **_k: "- без ссылок")
    assert dcr.compact_graph_dossiers(
        g_fake, {}, root=data_root, budget_s=100.0, started=0.0,
        graph_snapshot=_fake_snapshot, clock=lambda: 1.0, wall_clock=lambda: 100.0,
    ) == (0, 1)
    monkeypatch.setattr(dcr, "compact_dossier_summary", _checked_summary)
    assert dcr.compact_graph_dossiers(
        g_fake, {}, root=data_root, budget_s=100.0, started=0.0,
        graph_snapshot=_fake_snapshot, clock=lambda: 1.0, wall_clock=lambda: 100.0,
    ) == (1, 0)
