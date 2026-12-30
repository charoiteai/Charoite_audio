"""Regression tests for Long-Term Memory P0 fixes (CM-01 .. CM-04).

Covers:
- CM-01: Lock-coordinated SQLite projection cache synchronization (`sync_graph_caches`)
  across `data/graph_projection` and `data/voice_cache` in `forget_meeting.py` and
  `rename_speaker.py` without unlinking live `.sqlite` / `-wal` / `-shm` files;
  concurrent reader/writer contention, error + retry, foreign graph isolation,
  deletion & re-appearance, and constant-literal `PRAGMA user_version == SCHEMA_VERSION`.
- CM-02: Strictly structural supersession detection in `GraphProjection` (no prose false positives).
- CM-03: Metadata-clean `_stems()` and entity-bucketed conflict pair prioritization in
  `temporal_ledger.find_decision_conflicts`, plus `proactive_shadow.py` passing NLI conflicts.
- CM-04: Line-level `current_docs_fts` for `search_fts(require_current_primary=True)`
  (including owner reject/confirm/revoke and NLI conflict dispute toggles) and
  Russian morphology stem fallback in `GraphProjection.search_fts`.
"""
from __future__ import annotations

import pathlib
import sqlite3
import sys
import threading
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from charoite_schema import CHAROITE  # noqa: E402
from charoite_graph import (  # noqa: E402
    graph_projection as gp,
    owner_ledger,
    temporal_ledger,
)
import forget_meeting  # noqa: E402
import live_sidecar  # noqa: E402
import meeting_archive  # noqa: E402
from meeting_processing import MeetingStatusStore  # noqa: E402
import rename_speaker  # noqa: E402
import transcript  # noqa: E402


def _write(path: pathlib.Path, content: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _enable_wal(db_path: pathlib.Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Schema literal & PRAGMA user_version check
# ---------------------------------------------------------------------------
def test_schema_version_matches_constant_sql_literal(tmp_path: pathlib.Path) -> None:
    assert gp._SET_USER_VERSION_SQL == f"PRAGMA user_version = {gp.SCHEMA_VERSION}"
    g = tmp_path / "vault"
    _write(g / "Встречи" / "2026-01-05_1000_Старт.md", "# Старт\n\n- [fact] Инициализация.\n")
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)
    conn = sqlite3.connect(proj.db_path)
    try:
        ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()
    assert ver == gp.SCHEMA_VERSION


# ---------------------------------------------------------------------------
# CM-02: Structural-only supersession (no prose regex false positives)
# ---------------------------------------------------------------------------
def test_prose_superseded_words_keep_active_decisions_active(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    _write(
        g / "Встречи" / "2026-03-09_1100_Совместимость.md",
        "---\ndate: 2026-03-09\n---\n# Совместимость\n\n## Решено\n"
        "- [decision] Поддержка старого формата сохраняется: автоматическое удаление устаревших полей отменено до версии 2.0. (valid_from: 2026-03-09)\n"
        "- [decision] Устаревшее API v1 заменено на v2 с обратной совместимостью. (valid_from: 2026-03-09)\n"
        "- [decision] Автосписание отменено для бесплатных пользователей. (valid_from: 2026-03-09)\n"
        "- [decision] ~~Полностью зачёркнутое старое решение~~ (valid_from: 2026-01-10)\n"
        "- [decision] Прежний лимит (valid_from: 2026-01-10, superseded_by: [[Встречи/2026-03-09_1100_Совместимость]])\n"
        "- [decision] Прежний регламент (valid_from: 2026-01-10, invalid_at: 2026-02-01)\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)
    decs = proj.decisions(status="all", include_archive=False, limit=20)
    by_prefix = {d["text"][:25]: d["status"] for d in decs}

    assert by_prefix["Поддержка старого формата"] == "active"
    assert by_prefix["Устаревшее API v1 заменен"] == "active"
    assert by_prefix["Автосписание отменено для"] == "active"
    assert by_prefix["~~Полностью зачёркнутое с"] == "superseded"
    assert by_prefix["Прежний лимит (valid_from"] == "superseded"
    assert by_prefix["Прежний регламент (valid_"] == "superseded"


# ---------------------------------------------------------------------------
# CM-04: Line-level require_current_primary + owner reject/revoke + stem fallback
# ---------------------------------------------------------------------------
def test_require_current_primary_handles_closed_tasks_reject_and_revoke(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    _write(
        g / "Встречи" / "2026-01-06_1100_Индекс.md",
        "---\ndate: 2026-01-06\n---\n# Архитектура индекса\n\n"
        "## Факты и наблюдения\n"
        "- [fact] Участник А предложил гибрид BM25 и триграммы. (valid_from: 2026-01-06)\n\n"
        "## Решено\n"
        "- [decision] Выбран движок КварцДБ для хранения. (valid_from: 2026-01-06)\n\n"
        "## Поручения\n"
        "- [x] Подготовить эталонный корпус документов.\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)

    # Closed checkbox [x] must NOT hide active facts/decisions in the same meeting
    hits_active = proj.search_fts("гибрид триграммы", require_current_primary=True)
    assert len(hits_active) == 1
    assert "Индекс.md" in hits_active[0]["rel"]
    # Closed checkbox line itself is excluded from current_docs_fts
    assert proj.search_fts("эталонный корпус", require_current_primary=True) == []
    assert len(proj.search_fts("эталонный корпус", require_current_primary=False)) == 1

    # Owner rejecting one decision hides ONLY that decision, NOT the active fact in the same meeting
    dec = next(d for d in proj.decisions() if "КварцДБ" in d["text"])
    proj.apply_owner_act(owner_ledger.OwnerAct(
        acted_at="2026-01-08T10:00:00Z",
        action="reject",
        target_fact_id=dec["fact_id"],
        reason="Отклонено",
    ))
    assert proj.search_fts("КварцДБ", require_current_primary=True) == []
    assert len(proj.search_fts("КварцДБ", require_current_primary=False)) == 1
    assert len(proj.search_fts("гибрид триграммы", require_current_primary=True)) == 1

    # Revoking the reject restores the decision to active AND back into current_docs_fts
    proj.apply_owner_act(owner_ledger.OwnerAct(
        acted_at="2026-01-09T10:00:00Z",
        action="revoke",
        target_fact_id=dec["fact_id"],
        reason="Отзыв отклонения",
    ))
    assert len(proj.search_fts("КварцДБ", require_current_primary=True)) == 1
    assert any(d["fact_id"] == dec["fact_id"] and d["status"] == "active" for d in proj.decisions())


def test_search_fts_russian_morphology_stem_fallback_and_long_note_snippet(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    padding = " ".join(f"вводный абзац номер {i} с обычным описанием хода обсуждения." for i in range(1, 20))
    _write(
        g / "Встречи" / "2026-02-22_1400_Оценка.md",
        f"---\ndate: 2026-02-22\n---\n# Оценка архива\n\n{padding}\n\n"
        "- [fact] Отказ от переезда экономит 420 тысяч рублей.\n"
        "- [fact] На пилотной когорте конверсия триала достигла 7.8 процента.\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)

    # Inflected Russian queries fail under raw unicode61 exact match, must succeed via stem fallback
    # AND snippet must center on the matched tail fact (not the first 240 chars of padding!).
    hits_econ = proj.search_fts("экономию переезда")
    assert len(hits_econ) == 1
    assert "420 тысяч" in hits_econ[0]["snippet"]
    hits_conv = proj.search_fts("конверсию триала", require_current_primary=True)
    assert len(hits_conv) == 1
    assert "7.8" in hits_conv[0]["snippet"]


def test_record_nli_conflict_syncs_current_docs_fts_on_dispute_toggle(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    _write(
        g / "Встречи" / "2026-02-01_1000_Протокол1.md",
        "---\ndate: 2026-02-01\n---\n# Протокол 1\n\n"
        "## Решено\n- [decision] Используем протокол КварцREST для обмена.\n"
        "## Факты и наблюдения\n- [fact] Измеренная задержка составила 12 мс.\n",
    )
    _write(
        g / "Встречи" / "2026-02-10_1000_Протокол2.md",
        "---\ndate: 2026-02-10\n---\n# Протокол 2\n\n"
        "## Решено\n- [decision] Отказываемся от КварцREST в пользу gRPC.\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)
    decs = proj.decisions(status="active", include_archive=False, limit=10)
    old_dec = next(d for d in decs if "Используем протокол КварцREST" in d["text"])
    new_dec = next(d for d in decs if "Отказываемся от КварцREST" in d["text"])

    assert any("Протокол1.md" in r["rel"] for r in proj.search_fts("КварцREST", require_current_primary=True))

    # mark_disputed=True must immediately remove old_dec line from current_docs_fts while keeping active facts
    assert proj.record_nli_conflict(old_dec["fact_id"], new_dec["fact_id"], 0.92, mark_disputed=True) is True
    assert not any("Протокол1.md" in r["rel"] for r in proj.search_fts("КварцREST", require_current_primary=True))
    assert any("Протокол1.md" in r["rel"] for r in proj.search_fts("задержка 12 мс", require_current_primary=True))

    # mark_disputed=False must restore old_dec line back into current_docs_fts
    assert proj.record_nli_conflict(old_dec["fact_id"], new_dec["fact_id"], 0.92, mark_disputed=False) is True
    assert any("Протокол1.md" in r["rel"] for r in proj.search_fts("КварцREST", require_current_primary=True))


# ---------------------------------------------------------------------------
# CM-03: Metadata-clean _stems() and entity-bucketed conflict prioritization
# ---------------------------------------------------------------------------
def test_stems_strip_metadata_and_find_conflicts_without_max_pairs_starvation(tmp_path: pathlib.Path) -> None:
    stems = temporal_ledger._stems(
        "Используем Redis Streams. (valid_from: 2026-01-07, recorded_at: 2026-01-08) [[Системы/Очередь]]"
    )
    assert "2026" not in stems
    assert "valid" not in stems
    assert "from" not in stems
    assert "систем" not in stems
    assert "redi" in stems and "stream" in stems

    g = tmp_path / "vault"
    for i in range(1, 13):
        _write(
            g / "Встречи" / f"2026-01-{i+10:02d}_1000_Тема{i}.md",
            f"---\ndate: 2026-01-{i+10:02d}\nсистема: \"[[Системы/Модуль{i}]]\"\n---\n# Тема {i}\n\n"
            f"## Решено\n- [decision] Утвердили параметр индекс{i} для модуля{i}. (valid_from: 2026-01-{i+10:02d}) [[Системы/Модуль{i}]]\n",
        )
    _write(
        g / "Встречи" / "2026-01-06_1100_Индекс1.md",
        "---\ndate: 2026-01-06\nсистема: \"[[Системы/Индекс Поиска]]\"\n---\n# Индекс 1\n\n"
        "## Решено\n- [decision] Выбираем SQLite FTS5 для хранения. (valid_from: 2026-01-06) [[Системы/Индекс Поиска]]\n",
    )
    _write(
        g / "Встречи" / "2026-01-25_1100_Индекс2.md",
        "---\ndate: 2026-01-25\nсистема: \"[[Системы/Индекс Поиска]]\"\n---\n# Индекс 2\n\n"
        "## Решено\n- [decision] Внедряем сегментированный Tantivy-движок вместо встроенной таблицы. (valid_from: 2026-01-25) [[Системы/Индекс Поиска]]\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)

    def _scorer(a: str, b: str) -> float:
        lo = (a + " " + b).lower()
        return 0.92 if ("sqlite" in lo and "tantivy" in lo) else 0.05

    conflicts = temporal_ledger.find_decision_conflicts(
        proj, contradict_scorer=_scorer, max_pairs=5, scan_limit=30,
    )
    assert len(conflicts) == 1
    pair_txt = (conflicts[0].old_entry.text + " " + conflicts[0].new_entry.text).lower()
    assert "sqlite" in pair_txt and "tantivy" in pair_txt


# ---------------------------------------------------------------------------
# CM-01: Lock-coordinated sync without unlinking live DB/WAL/SHM
# ---------------------------------------------------------------------------
def test_sync_graph_caches_preserves_wal_inodes_deletion_reappearance_and_foreign_isolation(
    tmp_path: pathlib.Path,
) -> None:
    g = tmp_path / "vault"
    other = tmp_path / "other_vault"
    secret = _write(g / "Встречи" / "2026-01-10_1000_Секрет.md", "# Секрет\n\nСекретный маркер токен_один.\n")
    _write(other / "Встречи" / "2026-01-10_1000_Другое.md", "# Другое\n\nЧужой граф токен_два.\n")

    cache = tmp_path / "cache"
    cache.mkdir()
    foreign = cache / "unrelated.sqlite"
    fconn = sqlite3.connect(foreign)
    fconn.execute("CREATE TABLE keep_me (x INT)")
    fconn.execute("INSERT INTO keep_me VALUES (42)")
    fconn.commit()
    fconn.close()

    # Legacy v2 cache for `g` in WAL mode with data that must be cleared in-place without unlink
    old_sig = gp._schema_signature(g, CHAROITE, True, version=2)
    old_db = cache / f"graph-{old_sig}.sqlite"
    lconn = sqlite3.connect(old_db)
    lconn.execute("PRAGMA journal_mode=WAL")
    lconn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    lconn.execute("INSERT INTO meta VALUES ('schema_sig', ?)", (old_sig,))
    lconn.execute("CREATE TABLE files (rel TEXT PRIMARY KEY)")
    lconn.execute("INSERT INTO files VALUES ('Встречи/2026-01-10_1000_Секрет.md')")
    lconn.execute("PRAGMA user_version = 2")
    lconn.commit()
    lconn.close()

    # open_projection must NOT unlink older-version caches
    proj_g = gp.open_projection(g, cache, schema=CHAROITE)
    proj_other = gp.open_projection(other, cache, schema=CHAROITE)
    _enable_wal(proj_g.db_path)
    _enable_wal(proj_other.db_path)
    assert old_db.exists()
    assert proj_g.search_fts("токен_один")

    ino_g = (proj_g.db_path.lstat().st_dev, proj_g.db_path.lstat().st_ino)
    ino_old = (old_db.lstat().st_dev, old_db.lstat().st_ino)
    ino_other = (proj_other.db_path.lstat().st_dev, proj_other.db_path.lstat().st_ino)

    # Hold an active read-only reader open while sync_graph_caches runs
    live_reader = sqlite3.connect(proj_g.db_path.absolute().as_uri() + "?mode=ro", uri=True)
    try:
        assert live_reader.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1

        # Delete source file on disk and synchronize caches in place
        secret.unlink()
        synced = gp.sync_graph_caches(cache, g, schemas=(CHAROITE, gp.PLAIN), busy_timeout_s=2.0)
        assert synced == 2

        # Live files were NEVER unlinked (same inodes) and active reader sees clean updated state
        assert (proj_g.db_path.lstat().st_dev, proj_g.db_path.lstat().st_ino) == ino_g
        assert (old_db.lstat().st_dev, old_db.lstat().st_ino) == ino_old
        assert (proj_other.db_path.lstat().st_dev, proj_other.db_path.lstat().st_ino) == ino_other
        assert live_reader.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0
        assert proj_g.search_fts("токен_один") == []

        # Legacy v2 cache cleared in-place, preserving `meta` so future retries still identify it
        lcheck = sqlite3.connect(old_db)
        try:
            assert lcheck.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0
            assert lcheck.execute("SELECT value FROM meta WHERE key = 'schema_sig'").fetchone()[0] == old_sig
        finally:
            lcheck.close()

        # Foreign graph and unrelated DB completely untouched
        assert proj_other.search_fts("токен_два")
        fcheck = sqlite3.connect(foreign)
        try:
            assert fcheck.execute("SELECT x FROM keep_me").fetchone()[0] == 42
        finally:
            fcheck.close()

        # Data re-appearance: writing a new meeting and re-syncing surfaces it cleanly
        _write(g / "Встречи" / "2026-01-12_1000_Возврат.md", "# Возврат\n\nПовторный маркер токен_три.\n")
        gp.sync_graph_caches(cache, g, schemas=(CHAROITE, gp.PLAIN), busy_timeout_s=2.0)
        assert proj_g.search_fts("токен_три")
        assert live_reader.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1
    finally:
        live_reader.close()


def test_sync_graph_caches_concurrent_reader_writer_lock_error_and_retry(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    note = _write(g / "Встречи" / "2026-01-15_1000_Гонка.md", "# Гонка\n\n- [fact] Скрытая строка токен_четыре.\n")
    cache = tmp_path / "cache"

    # Two distinct current-version caches for the same graph (CHAROITE include_archive=True and PLAIN False)
    proj_a = gp.open_projection(g, cache, schema=CHAROITE, include_archive=True)
    proj_b = gp.open_projection(g, cache, schema=gp.PLAIN, include_archive=False)
    _enable_wal(proj_a.db_path)
    _enable_wal(proj_b.db_path)
    assert proj_a.search_fts("токен_четыре")
    assert proj_b.search_fts("токен_четыре")

    # Part 1: Concurrent reader thread runs continuously across deletion -> sync -> re-appearance -> sync
    stop = threading.Event()
    reader_errors: list[Exception] = []
    reads_done = 0

    def _reader() -> None:
        nonlocal reads_done
        while not stop.is_set():
            try:
                proj_a.search_fts("токен_четыре")
                proj_a.stats()
                reads_done += 1
            except Exception as exc:  # noqa: BLE001
                reader_errors.append(exc)
                return

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    try:
        note.unlink()
        gp.sync_graph_caches(cache, g, schemas=(CHAROITE, gp.PLAIN), busy_timeout_s=2.0)
        _write(note, "# Гонка\n\n- [fact] Повторная строка токен_четыре.\n")
        gp.sync_graph_caches(cache, g, schemas=(CHAROITE, gp.PLAIN), busy_timeout_s=2.0)
        time.sleep(0.05)
    finally:
        stop.set()
        t.join(timeout=5.0)

    assert not reader_errors
    assert reads_done > 0
    assert proj_a.search_fts("Повторная")
    assert proj_b.search_fts("Повторная")

    # Part 2: Concurrent writer holds BEGIN IMMEDIATE on first cache in sorted order.
    # First sync fails visibly with OSError, leaves first cache intact (not unlinked),
    # STILL synchronizes the second cache, and retry after writer releases succeeds on BOTH.
    ordered = sorted([proj_a, proj_b], key=lambda p: p.db_path.name)
    first_proj, second_proj = ordered[0], ordered[1]
    ino_first = (first_proj.db_path.lstat().st_dev, first_proj.db_path.lstat().st_ino)

    note.unlink()
    writer_conn = sqlite3.connect(first_proj.db_path, isolation_level=None)
    try:
        writer_conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(OSError, match="locked|sync failed"):
            gp.sync_graph_caches(cache, g, schemas=(CHAROITE, gp.PLAIN), busy_timeout_s=0.15)
        # First DB was never unlinked, still holds stale row until unlocked; second DB is already clean!
        assert (first_proj.db_path.lstat().st_dev, first_proj.db_path.lstat().st_ino) == ino_first
        assert first_proj.search_fts("Повторная")
        assert second_proj.search_fts("Повторная") == []
    finally:
        writer_conn.execute("ROLLBACK")
        writer_conn.close()

    # Retry now succeeds cleanly and removes stale row from the first cache too
    synced_retry = gp.sync_graph_caches(cache, g, schemas=(CHAROITE, gp.PLAIN), busy_timeout_s=2.0)
    assert synced_retry == 2
    assert (first_proj.db_path.lstat().st_dev, first_proj.db_path.lstat().st_ino) == ino_first
    assert first_proj.search_fts("Повторная") == []
    assert second_proj.search_fts("Повторная") == []


def test_forget_meeting_apply_syncs_both_caches_and_reports_busy_writer_failure(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_root = tmp_path / "charoite_data"
    graph = tmp_path / "vault_no_dossier"
    other = tmp_path / "other_vault"
    note = _write(graph / "Встречи" / "2026-07-15_1400_Секрет.md", "# Секрет\n\nОчень приватный маркер.\n")
    _write(other / "Встречи" / "2026-07-15_1400_Чужой.md", "# Чужой\n\nЧужой факт сохранён.\n")
    lock_dir = tmp_path / "locks" / "g1"
    lock_dir.mkdir(parents=True)

    shared_cache = data_root / "data" / "graph_projection"
    voice_cache = data_root / "data" / "voice_cache"
    p_shared = gp.open_projection(graph, shared_cache, schema=CHAROITE)
    p_voice = gp.open_projection(graph, voice_cache, schema=CHAROITE)
    p_other = gp.open_projection(other, shared_cache, schema=CHAROITE)
    _enable_wal(p_shared.db_path)
    _enable_wal(p_voice.db_path)
    ino_shared = (p_shared.db_path.lstat().st_dev, p_shared.db_path.lstat().st_ino)
    ino_voice = (p_voice.db_path.lstat().st_dev, p_voice.db_path.lstat().st_ino)

    assert p_shared.search_fts("приватный")
    assert p_voice.search_fts("приватный")
    assert not (graph / CHAROITE.dossier_dir).exists()

    # Case 1: Hold a live writer lock on voice_cache to verify fail-visible refusal + retry
    orig_sync = gp.sync_graph_caches
    monkeypatch.setattr(
        gp,
        "sync_graph_caches",
        lambda cdir, gdir, **kw: orig_sync(cdir, gdir, busy_timeout_s=0.15, **kw),
    )
    blocker = sqlite3.connect(p_voice.db_path, isolation_level=None)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        plan = forget_meeting.Plan(
            stamp="2026-07-15_1400",
            delete=[note],
            lock_dirs={lock_dir: graph},
            graph_scope=(graph,),
            data_root=data_root,
        )
        ok = forget_meeting.apply(plan, yes=True)
        assert ok is True
        assert not note.exists()
        # Shared cache synced cleanly in place without unlink; voice_cache lock surfaced visibly
        assert p_shared.search_fts("приватный") == []
        assert (p_shared.db_path.lstat().st_dev, p_shared.db_path.lstat().st_ino) == ino_shared
        assert (p_voice.db_path.lstat().st_dev, p_voice.db_path.lstat().st_ino) == ino_voice
        assert plan.refused is True
        assert any("voice_cache" in line and "не синхронизирован" in line for line in plan.check)
        assert p_other.search_fts("Чужой факт")
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()

    # Retry clears voice_cache too without unlinking live files
    assert orig_sync(voice_cache, graph, schemas=(CHAROITE, gp.PLAIN), busy_timeout_s=2.0) == 1
    assert p_voice.search_fts("приватный") == []
    assert (p_voice.db_path.lstat().st_dev, p_voice.db_path.lstat().st_ino) == ino_voice

    # Re-appearing meeting after forget is indexed cleanly on next sync
    _write(graph / "Встречи" / "2026-07-16_1000_Новая.md", "# Новая\n\nНовый маркер после очистки.\n")
    assert orig_sync(shared_cache, graph, schemas=(CHAROITE, gp.PLAIN), busy_timeout_s=2.0) == 1
    assert orig_sync(voice_cache, graph, schemas=(CHAROITE, gp.PLAIN), busy_timeout_s=2.0) == 1
    assert p_shared.search_fts("после очистки")
    assert p_voice.search_fts("после очистки")


def test_rename_speaker_apply_plan_syncs_both_caches_and_warns_on_error(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_root = tmp_path / "data_root"
    speech_dir = data_root / "speech_logs"
    audio_dir = data_root / "audio_logs"
    graph = tmp_path / "graph"
    speech_dir.mkdir(parents=True)
    audio_dir.mkdir(parents=True)
    (graph / "Встречи").mkdir(parents=True)
    (graph / "Документация" / "Стенограммы встреч").mkdir(parents=True)
    (data_root / "config").mkdir(parents=True)
    cfg = {
        "sufler": {"user_name": "Владелец Тестов", "graph_dir": str(graph)},
        "log": {"transcripts_dir": "speech_logs", "recordings_dir": "audio_logs"},
    }
    (data_root / "config" / "config.yaml").write_text(
        f"sufler:\n  user_name: Владелец Тестов\n  graph_dir: {graph}\n"
        "log:\n  transcripts_dir: speech_logs\n  recordings_dir: audio_logs\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(rename_speaker, "_root", lambda: data_root)
    monkeypatch.setenv("CHAROITE_ROOT", str(data_root))
    monkeypatch.delenv("SUFLER_TRANSCRIPTS_DIR", raising=False)
    monkeypatch.delenv("SUFLER_RECORDINGS_DIR", raising=False)

    live = speech_dir / "2026-08-03_1130_Планёрка.md"
    raw = (
        "# Встреча 2026-08-03_1130 — Планёрка\n"
        "Участники (звучали в разговоре): Владелец Тестов, Собеседник 1\n"
        f"{transcript.names_pending_line(transcript.NAMES_PENDING_NOTE, ['Собеседник 1'])}\n\n"
        "**Владелец Тестов** [11:30]:\nНачинаем.\n\n"
        "**Собеседник 1** [11:31]:\nУникальная реплика спикера.\n"
    )
    live.write_text(raw, encoding="utf-8")
    live_sidecar.remember(live, "transcript_sha256", live_sidecar.sha(raw))

    mpath = speech_dir / "2026-08-03_1130_Планёрка_minutes.md"
    mraw = "# Минутки\n**Участники:** Владелец Тестов, Собеседник 1\n\n## Решения\n- Приняли план.\n"
    mpath.write_text(mraw, encoding="utf-8")
    live_sidecar.remember(live, "minutes_sha256", live_sidecar.sha(mraw))

    note = graph / "Встречи" / "2026-08-03_1130.md"
    note.write_text("# Встреча 2026-08-03_1130 — Планёрка\n", encoding="utf-8")
    docs_copy = graph / "Документация" / "Стенограммы встреч" / live.name
    docs_copy.write_text(raw, encoding="utf-8")
    docs_minutes = graph / "Документация" / "Стенограммы встреч" / mpath.name
    docs_minutes.write_text(mraw, encoding="utf-8")

    folder = graph / meeting_archive.ARCHIVE_DIR / "2026-08-03 11-30 — Планёрка"
    folder.mkdir(parents=True)
    (folder / "Стенограмма.md").write_text(raw, encoding="utf-8")
    (folder / "Минутки.md").write_text(mraw, encoding="utf-8")
    live_sidecar.remember(live, "canon_minutes_sha256", live_sidecar.sha(mraw))
    meeting_archive._write_manifest(folder, "2026-08-03_1130", "Планёрка")
    MeetingStatusStore(data_root).ready(live, str(note))

    # Warm BOTH projection caches in WAL mode before speaker rename
    shared_cache = data_root / "data" / "graph_projection"
    voice_cache = data_root / "data" / "voice_cache"
    p_shared = gp.open_projection(graph, shared_cache, schema=CHAROITE, include_archive=True)
    p_voice = gp.open_projection(graph, voice_cache, schema=CHAROITE, include_archive=True)
    _enable_wal(p_shared.db_path)
    _enable_wal(p_voice.db_path)
    ino_shared = (p_shared.db_path.lstat().st_dev, p_shared.db_path.lstat().st_ino)
    ino_voice = (p_voice.db_path.lstat().st_dev, p_voice.db_path.lstat().st_ino)
    assert p_shared.search_fts("Собеседник", include_archive=True)
    assert p_voice.search_fts("Собеседник", include_archive=True)

    # Apply rename_speaker -> BOTH projection caches sync in-place without unlink
    res = rename_speaker.apply_plan(
        live,
        "2026-08-03_1130",
        graph,
        [("Собеседник 1", "Участник А")],
        cfg,
    )
    assert res["utterances_updated"] == 1
    assert not res["warnings"]
    assert (p_shared.db_path.lstat().st_dev, p_shared.db_path.lstat().st_ino) == ino_shared
    assert (p_voice.db_path.lstat().st_dev, p_voice.db_path.lstat().st_ino) == ino_voice
    assert p_shared.search_fts("Участник А", include_archive=True)
    assert p_voice.search_fts("Участник А", include_archive=True)
    assert p_shared.search_fts("Собеседник", include_archive=True) == []
    assert p_voice.search_fts("Собеседник", include_archive=True) == []

    # Error path: if cache sync fails, rename_speaker surfaces visible warnings for both caches
    def _fail_sync(*_a, **_kw):
        raise OSError("busy lock")

    monkeypatch.setattr(gp, "sync_graph_caches", _fail_sync)
    res_err = rename_speaker.apply_plan(
        live,
        "2026-08-03_1130",
        graph,
        [("Участник А", "Участник Б")],
        cfg,
    )
    assert any("graph_projection" in w and "не синхронизирован" in w for w in res_err["warnings"])
    assert any("voice_cache" in w and "не синхронизирован" in w for w in res_err["warnings"])


def test_proactive_shadow_curiosity_forwards_nli_conflicts(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import proactive_shadow

    data_root = tmp_path / "data_root"
    graph = tmp_path / "vault"
    _write(
        graph / "Встречи" / "2026-01-06_1100_Индекс1.md",
        "---\ndate: 2026-01-06\nсистема: \"[[Системы/Индекс]]\"\n---\n# Индекс 1\n\n"
        "## Решено\n- [decision] Используем SQLite FTS5. (valid_from: 2026-01-06) [[Системы/Индекс]]\n",
    )
    _write(
        graph / "Встречи" / "2026-01-25_1100_Индекс2.md",
        "---\ndate: 2026-01-25\nсистема: \"[[Системы/Индекс]]\"\n---\n# Индекс 2\n\n"
        "## Решено\n- [decision] Переходим на Tantivy вместо встроенной таблицы. (valid_from: 2026-01-25) [[Системы/Индекс]]\n",
    )

    monkeypatch.setattr(proactive_shadow, "name_data_root_or_exit", lambda *_a, **_kw: data_root)
    monkeypatch.setattr(proactive_shadow.graphs, "data_root", lambda: data_root)
    monkeypatch.setattr(proactive_shadow.nli, "is_available", lambda: True)
    monkeypatch.setattr(proactive_shadow.nli, "contradict_prob", lambda a, b: 0.92)

    captured: dict[str, object] = {}
    orig_curiosity = proactive_shadow.proactive.curiosity_questions

    def _spy(*args, **kwargs):
        captured["conflicts"] = list(kwargs.get("conflicts", ()))
        return orig_curiosity(*args, **kwargs)

    monkeypatch.setattr(proactive_shadow.proactive, "curiosity_questions", _spy)
    rc = proactive_shadow.main(["curiosity", "--graph", str(graph), "--json"])
    assert rc == 0
    assert len(captured.get("conflicts", [])) == 1
