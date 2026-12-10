"""Тесты scripts/rename_speaker.py (№1209): инвентаризация, план, замки, применение, архив."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "rename_speaker.py"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import live_sidecar  # noqa: E402
import meeting_archive  # noqa: E402
from meeting_processing import MeetingStatusStore  # noqa: E402
import name_fixes  # noqa: E402
import rebuild_transcript  # noqa: E402
import rename_speaker  # noqa: E402
import transcript  # noqa: E402


def _setup_env(tmp_path: pathlib.Path, *, with_archive: bool = True, with_debrief: bool = True):
    data_root = tmp_path / "data_root"
    tdir = data_root / "transcripts"
    rdir = data_root / "recordings"
    graph = tmp_path / "graph"
    tdir.mkdir(parents=True)
    rdir.mkdir(parents=True)
    (graph / "Встречи").mkdir(parents=True)
    (graph / "Документация" / "Стенограммы встреч").mkdir(parents=True)
    (data_root / "config").mkdir(parents=True)
    (data_root / "config" / "config.yaml").write_text(
        f"sufler:\n  user_name: Владелец Тестов\n  graph_dir: {graph}\n"
        "log:\n  transcripts_dir: transcripts\n  recordings_dir: recordings\n",
        encoding="utf-8",
    )

    live = tdir / "2026-08-03_1130_Планёрка.md"
    raw = (
        "# Встреча 2026-08-03_1130 — Планёрка\n"
        "Участники (звучали в разговоре): Владелец Тестов, Собеседник 1, Собеседник 2\n"
        f"{transcript.names_pending_line(transcript.NAMES_PENDING_NOTE, ['Собеседник 1', 'Собеседник 2'])}\n\n"
        "**Владелец Тестов** [11:30]:\nНачинаем.\n\n"
        "**Собеседник 1** [11:31]:\nПервая реплика.\n\n"
        "**Собеседник 2** [11:32]:\nВторая реплика.\n\n"
        "**Собеседник 1** [11:33]:\nТретья реплика.\n"
    )
    live.write_text(raw, encoding="utf-8")
    live_sidecar.remember(live, "transcript_sha256", live_sidecar.sha(raw))

    mpath = tdir / "2026-08-03_1130_Планёрка_minutes.md"
    mraw = (
        "# Минутки\n"
        "**Участники:** Владелец Тестов, Собеседник 1, Собеседник 2\n\n"
        "## Решения\n- Приняли план.\n"
    )
    mpath.write_text(mraw, encoding="utf-8")
    live_sidecar.remember(live, "minutes_sha256", live_sidecar.sha(mraw))

    note = graph / "Встречи" / "2026-08-03_1130.md"
    note.write_text("# Встреча 2026-08-03_1130 — Планёрка\n", encoding="utf-8")

    docs_copy = graph / "Документация" / "Стенограммы встреч" / live.name
    docs_copy.write_text(raw, encoding="utf-8")
    docs_minutes = graph / "Документация" / "Стенограммы встреч" / mpath.name
    docs_minutes.write_text(mraw, encoding="utf-8")

    if with_debrief:
        (tdir / f"{live.name}.debrief-binding.json").write_text(
            json.dumps({"owner": live.name, "full_sha256": live_sidecar.sha(raw)}),
            encoding="utf-8",
        )

    store = MeetingStatusStore(data_root)
    store.ready(live, str(note))

    if with_archive:
        folder = graph / meeting_archive.ARCHIVE_DIR / "2026-08-03 11-30 — Планёрка"
        folder.mkdir(parents=True)
        (folder / "Стенограмма.md").write_text(raw, encoding="utf-8")
        (folder / "Минутки.md").write_text(mraw, encoding="utf-8")
        (folder / "Саммари.md").write_text("**Суть одной строкой:** Тест.\n", encoding="utf-8")
        live_sidecar.remember(live, "canon_minutes_sha256", live_sidecar.sha(mraw))
        meeting_archive._write_manifest(folder, "2026-08-03_1130", "Планёрка")

    env = {"CHAROITE_ROOT": str(data_root), "PATH": "/usr/bin:/bin"}
    return data_root, graph, live, mpath, note, docs_copy, env


def _run(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_list_json_and_plan_apply_flow_updates_all_synced_targets(tmp_path):
    data_root, graph, live, mpath, _note, docs_copy, env = _setup_env(tmp_path)
    orig_tr_sha = live_sidecar.read(live)["transcript_sha256"]

    # 1. Инвентаризация спикеров
    listed = _run([str(live), "--graph", str(graph), "--list-json"], env)
    assert listed.returncode == 0, listed.stderr
    inv = json.loads(listed.stdout)
    assert inv["speakers"] == [
        {"name": "Владелец Тестов", "utterances": 1, "is_neutral": False},
        {"name": "Собеседник 1", "utterances": 2, "is_neutral": True},
        {"name": "Собеседник 2", "utterances": 1, "is_neutral": True},
    ]
    assert inv["busy_reason"] is None
    assert inv["has_debrief_binding"] is True

    # 2. План со слиянием: Собеседник 1 и Собеседник 2 → Участник А
    planned = _run(
        [
            str(live),
            "--graph", str(graph),
            "--map", "Собеседник 1=Участник А",
            "--map", "Собеседник 2=Участник А",
            "--plan-json",
        ],
        env,
    )
    assert planned.returncode == 0, planned.stderr
    plan_data = json.loads(planned.stdout)
    assert len(plan_data["token"]) == 64
    assert plan_data["counts"] == {"Собеседник 1": 2, "Собеседник 2": 1}
    assert len(plan_data["merges"]) == 2
    assert sorted(plan_data["stale_artifacts"]) == ["debrief", "graph_note", "summary"]
    assert any("слияние" in w for w in plan_data["warnings"])

    # 3. Применение с --expected-plan
    applied = _run(
        [
            str(live),
            "--graph", str(graph),
            "--map", "Собеседник 1=Участник А",
            "--map", "Собеседник 2=Участник А",
            "--expected-plan", plan_data["token"],
            "--yes",
            "--json",
        ],
        env,
    )
    assert applied.returncode == 0, applied.stderr
    res = json.loads(applied.stdout)
    assert res["utterances_updated"] == 3
    assert res["minutes_updated"] is True
    assert res["archive_updated"] is True
    assert sorted(res["stale_artifacts"]) == ["debrief", "graph_note", "summary"]

    # Стенограмма обновлена, дубль в Участники схлопнут, плашка снята, .prev создан, transcript_sha256 сохранён старым.
    after_tr = live.read_text(encoding="utf-8")
    assert after_tr.count("**Участник А**") == 3
    assert "Участники (звучали в разговоре): Владелец Тестов, Участник А\n" in after_tr
    assert transcript.NAMES_PENDING_PREFIX not in after_tr
    assert (live.parent / ".prev" / live.name).is_file()
    meta = live_sidecar.read(live)
    assert meta["transcript_sha256"] == orig_tr_sha

    # Минутки обновлены и minutes_sha256 обновлён.
    after_min = mpath.read_text(encoding="utf-8")
    assert "**Участники:** Владелец Тестов, Участник А" in after_min
    assert meta["minutes_sha256"] == live_sidecar.sha(after_min)

    # Архив и Документация синхронизированы, Саммари не перегенерировалось.
    folder = graph / meeting_archive.ARCHIVE_DIR / "2026-08-03 11-30 — Планёрка"
    assert (folder / "Стенограмма.md").read_text(encoding="utf-8") == after_tr
    assert "**Участники:** Владелец Тестов, Участник А" in (folder / "Минутки.md").read_text(encoding="utf-8")
    assert (folder / "Саммари.md").read_text(encoding="utf-8") == "**Суть одной строкой:** Тест.\n"
    manifest = json.loads((folder / "meeting.meta.json").read_text(encoding="utf-8"))
    assert manifest["participants"] == ["Владелец Тестов", "Участник А"]
    assert docs_copy.read_text(encoding="utf-8") == after_tr
    docs_minutes = graph / "Документация" / "Стенограммы встреч" / mpath.name
    assert "**Участники:** Владелец Тестов, Участник А" in docs_minutes.read_text(encoding="utf-8")

    # Статус снял names_pending.
    status = MeetingStatusStore(data_root).read_status(live)
    assert "names_pending" not in status


def test_expected_plan_mismatch_refuses_without_modifying_files(tmp_path):
    _data_root, graph, live, _mpath, _note, _docs, env = _setup_env(tmp_path)
    planned = _run(
        ["2026-08-03_1130", "--graph", str(graph), "--map", "Собеседник 1=Участник А", "--plan-json"],
        env,
    )
    token = json.loads(planned.stdout)["token"]

    # Изменяем стенограмму после построения плана.
    mutated = live.read_text(encoding="utf-8") + "\nДобавка.\n"
    live.write_text(mutated, encoding="utf-8")

    applied = _run(
        [
            "2026-08-03_1130",
            "--graph", str(graph),
            "--map", "Собеседник 1=Участник А",
            "--expected-plan", token,
            "--yes",
        ],
        env,
    )
    assert applied.returncode != 0
    assert "изменились после построения плана" in applied.stderr
    assert live.read_text(encoding="utf-8") == mutated


def test_refuses_when_processing_or_recording_or_locked(tmp_path, monkeypatch):
    data_root, graph, live, _mpath, _note, _docs, env = _setup_env(tmp_path, with_archive=False)

    # 1. Статус processing
    store = MeetingStatusStore(data_root)
    store.processing(live, "rebuilding_transcript")
    r_proc = _run([str(live), "--map", "Собеседник 1=Участник А", "--plan-json"], env)
    assert r_proc.returncode != 0
    assert "обрабатывается" in r_proc.stderr
    store.ready(live, None)

    # 2. Незавершённая запись .pcm
    pcm = data_root / "recordings" / "2026-08-03_1130_mic.pcm"
    pcm.write_bytes(b"\x00\x00")
    r_rec = _run([str(live), "--map", "Собеседник 1=Участник А", "--plan-json"], env)
    assert r_rec.returncode != 0
    assert "идёт запись" in r_rec.stderr
    pcm.unlink()

    # 3. Замок пересборки держит другой процесс
    monkeypatch.setattr(rebuild_transcript, "_root", lambda: data_root)
    with rebuild_transcript.hold_meeting_lock(live):
        r_lock = _run([str(live), "--map", "Собеседник 1=Участник А", "--yes"], env)
        assert r_lock.returncode != 0
        assert "замок пересборки" in r_lock.stderr

    # 4. Без существующей папки архива переименование не создаёт новую папку архива.
    r_ok = _run([str(live), "--graph", str(graph), "--map", "Собеседник 1=Участник А", "--yes", "--json"], env)
    assert r_ok.returncode == 0, r_ok.stderr
    assert json.loads(r_ok.stdout)["archive_updated"] is False
    assert not (graph / meeting_archive.ARCHIVE_DIR).exists()


def test_rejects_path_traversal_and_symlink(tmp_path):
    data_root, graph, live, _mpath, _note, _docs, env = _setup_env(tmp_path, with_archive=False)
    outside = tmp_path / "2026-08-03_1130_outside.md"
    outside.write_text(live.read_text(encoding="utf-8"), encoding="utf-8")
    r_out = _run([str(outside), "--list-json"], env)
    assert r_out.returncode != 0
    assert "каталоге transcripts/" in r_out.stderr

    link = data_root / "transcripts" / "2026-08-03_1131_link.md"
    link.symlink_to(outside)
    r_link = _run([str(link), "--list-json"], env)
    assert r_link.returncode != 0
    assert "симлинк" in r_link.stderr


def test_simultaneous_swap_a_and_b_preserves_both_tracks(tmp_path):
    _data_root, graph, live, mpath, _note, _docs, env = _setup_env(tmp_path)
    # Сначала даём реальные имена, затем меняем местами.
    first = _run(
        [
            str(live),
            "--graph", str(graph),
            "--map", "Собеседник 1=Участник А",
            "--map", "Собеседник 2=Участник Б",
            "--yes",
        ],
        env,
    )
    assert first.returncode == 0, first.stderr

    swap = _run(
        [
            str(live),
            "--graph", str(graph),
            "--map", "Участник А=Участник Б",
            "--map", "Участник Б=Участник А",
            "--yes",
            "--json",
        ],
        env,
    )
    assert swap.returncode == 0, swap.stderr
    res = json.loads(swap.stdout)
    assert res["utterances_updated"] == 3
    text = live.read_text(encoding="utf-8")
    # Участник А имел 2 реплики (Первая, Третья), Участник Б — 1 (Вторая); после обмена наоборот.
    assert "**Участник Б** [11:31]:\nПервая реплика." in text
    assert "**Участник А** [11:32]:\nВторая реплика." in text
    assert "**Участник Б** [11:33]:\nТретья реплика." in text
    assert "Участник Б" in mpath.read_text(encoding="utf-8")
    assert "Участник А" in mpath.read_text(encoding="utf-8")


def test_resolve_transcript_seconds_sidecar_ambiguity_and_config_graph(tmp_path):
    data_root, graph, live, mpath, _note, _docs, env = _setup_env(tmp_path)
    # 1. После ретитла посекундный штамп живёт в .live.json (`stamp`) — resolve_transcript находит его.
    live_sidecar.remember(live, "stamp", "2026-08-03_113012")
    listed_sec = _run(["2026-08-03_113012", "--list-json"], env)
    assert listed_sec.returncode == 0, listed_sec.stderr
    assert json.loads(listed_sec.stdout)["transcript"] == live.name

    # 2. Незавершённая запись по посекундному ключу из сайдкара блокирует правку.
    pcm_sec = data_root / "recordings" / "2026-08-03_113012_mic.pcm"
    pcm_sec.write_bytes(b"\x00")
    busy_sec = _run(["2026-08-03_113012", "--map", "Собеседник 1=Участник А", "--plan-json"], env)
    assert busy_sec.returncode != 0
    assert "идёт запись" in busy_sec.stderr
    pcm_sec.unlink()

    # 3. Отклонение производной (_minutes.md) как цели.
    bad_deriv = _run([str(mpath), "--list-json"], env)
    assert bad_deriv.returncode != 0
    assert "главную стенограмму" in bad_deriv.stderr

    # 4. Несколько встреч в одной минуте без владельца минуты → просьба указать секунды.
    second = data_root / "transcripts" / "2026-08-03_120015.md"
    third = data_root / "transcripts" / "2026-08-03_120045.md"
    second.write_text("# Встреча\n**Собеседник 1** [12:00]:\nРаз.\n", encoding="utf-8")
    third.write_text("# Встреча\n**Собеседник 1** [12:00]:\nДва.\n", encoding="utf-8")
    ambig = _run(["2026-08-03_1200", "--list-json"], env)
    assert ambig.returncode != 0
    assert "несколько встреч" in ambig.stderr

    # 5. Без --graph скрипт берёт graph_dir из config.yaml и синхронизирует архив.
    ok_cfg = _run(["2026-08-03_113012", "--map", "Собеседник 1=Участник А", "--yes", "--json"], env)
    assert ok_cfg.returncode == 0, ok_cfg.stderr
    assert json.loads(ok_cfg.stdout)["archive_updated"] is True


def test_minutes_change_invalidates_expected_plan_and_graph_lock_refuses(tmp_path):
    data_root, graph, live, mpath, _note, docs_copy, env = _setup_env(tmp_path)
    planned = _run(
        [str(live), "--graph", str(graph), "--map", "Собеседник 1=Участник А", "--plan-json"],
        env,
    )
    token = json.loads(planned.stdout)["token"]

    # Изменение _minutes.md после построения плана обязано отвергнуть --expected-plan.
    mpath.write_text(mpath.read_text(encoding="utf-8") + "\nПравка.\n", encoding="utf-8")
    refused = _run(
        [
            str(live), "--graph", str(graph),
            "--map", "Собеседник 1=Участник А",
            "--expected-plan", token, "--yes",
        ],
        env,
    )
    assert refused.returncode != 0
    assert "изменились после построения плана" in refused.stderr

    # Симлинки в Документации не разыменовываются и не портят внешние цели.
    ext = tmp_path / "external_secret.md"
    ext.write_text("не трогать", encoding="utf-8")
    docs_copy.unlink()
    docs_copy.symlink_to(ext)
    docs_min = graph / "Документация" / "Стенограммы встреч" / mpath.name
    docs_min.unlink()
    docs_min.symlink_to(ext)

    # Битые (не UTF-8) минутки дают предупреждение, но уже записанную стенограмму не откатывают.
    mpath.write_bytes(b"\xff\xfe")
    partial = _run(
        [str(live), "--graph", str(graph), "--map", "Собеседник 1=Участник А", "--yes", "--json"],
        env,
    )
    assert partial.returncode == 0, partial.stderr
    res = json.loads(partial.stdout)
    assert res["utterances_updated"] == 2
    assert res["minutes_updated"] is False
    assert any("не в UTF-8" in w for w in res["warnings"])
    assert ext.read_text(encoding="utf-8") == "не трогать"


def test_graph_lock_contention_refuses_cleanly(tmp_path):
    import file_locks

    _data_root, graph, live, _mpath, _note, _docs, env = _setup_env(tmp_path)
    # Удерживаем замок графа и проверяем, что rename_speaker.py отказывает без изменения стенограммы.
    with file_locks.graph_locks([graph], 1.0) as taken:
        assert taken is True
        # Запускаем в текущем процессе через subprocess с коротким таймаутом ожидания (переопределим LOCK_WAIT через скрипт-обёртку).
        code = (
            "import importlib.util, pathlib, sys; "
            f"spec = importlib.util.spec_from_file_location('rs', {str(SCRIPT)!r}); "
            "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
            "mod.LOCK_WAIT = 0.05; "
            f"mod.main([{str(live)!r}, '--graph', {str(graph)!r}, '--map', 'Собеседник 1=Участник А', '--yes'])"
        )
        r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False)
        assert r.returncode != 0
        assert "граф занят" in r.stderr


def test_rename_speaker_excludes_unaccepted_debrief_candidate_from_archive(tmp_path):
    """Регрессия Minor #1 (выходной круг 2): `rename_speaker.py` передаёт
    `exclude_debrief=True` и не переносит неподтверждённый кандидат разбора в архив."""
    _data_root, graph, live, _mpath, _note, _docs, env = _setup_env(tmp_path, with_archive=True)
    folder = graph / meeting_archive.ARCHIVE_DIR / "2026-08-03 11-30 — Планёрка"
    archived_debrief = folder / "Разбор.md"
    archived_debrief.write_text("# Принятый разбор\n", encoding="utf-8")

    candidate = live.with_name(live.stem + "_разбор.md")
    candidate.write_text("# Неподтверждённый кандидат\n", encoding="utf-8")
    (live.parent / f"{live.name}.debrief-publication.json").write_text(
        json.dumps({"owner": live.name, "publication_id": "pending"}),
        encoding="utf-8",
    )

    res = _run(
        [str(live), "--graph", str(graph), "--map", "Собеседник 1=Участник А", "--yes", "--json"],
        env,
    )
    assert res.returncode == 0, res.stderr
    assert archived_debrief.read_text(encoding="utf-8") == "# Принятый разбор\n"


def test_rebuild_after_manual_speaker_rename_runs_real_graph_updater_end_to_end(tmp_path, monkeypatch):
    """Регрессия Critical #1 (выходные круги 1–2 №1209): пересборка правленной
    вручную стенограммы при наличии `.debrief-binding.json` прогоняет реальный
    `graph_updater.main()` с `--debrief-human-skip`, завершается `ready`,
    обновляет архив и не перезаписывает архивный `Разбор.md`."""
    import graph_updater
    import graphs
    import privacy

    data_root, graph, live, _mpath, note, _docs, env = _setup_env(tmp_path, with_debrief=True)
    # Добиваем речь > 300 символов для полного пути graph_updater.
    long_speech = live.read_text(encoding="utf-8") + "\n" + ("Подробное обсуждение сроков и задач. " * 15) + "\n"
    live.write_text(long_speech, encoding="utf-8")
    live_sidecar.remember(live, "transcript_sha256", live_sidecar.sha(long_speech))

    folder = graph / meeting_archive.ARCHIVE_DIR / "2026-08-03 11-30 — Планёрка"
    archived_debrief = folder / "Разбор.md"
    archived_debrief.write_text("# Старый принятый разбор\n", encoding="utf-8")
    candidate = live.with_name(live.stem + "_разбор.md")
    candidate.write_text("# Кандидат разбора\n", encoding="utf-8")

    renamed = _run(
        [str(live), "--graph", str(graph), "--map", "Собеседник 1=Участник А", "--yes", "--json"],
        env,
    )
    assert renamed.returncode == 0, renamed.stderr

    monkeypatch.setattr(rebuild_transcript, "_root", lambda: data_root)
    monkeypatch.setattr(graph_updater, "_root", lambda: data_root)
    monkeypatch.setattr(graphs, "graph_dir", lambda _cfg: graph)
    monkeypatch.setattr(rebuild_transcript, "rebuild", lambda path, cfg: path)
    monkeypatch.setattr(rebuild_transcript, "_yield_to_live", lambda *_a, **_k: None)
    monkeypatch.setattr(rebuild_transcript, "_take_rebuild_queue", lambda: None)
    monkeypatch.setattr(
        graph_updater,
        "extract",
        lambda *_a, **_k: {
            "проект": graph.name,
            "название": "Планёрка",
            "люди": [],
            "системы": [],
            "ядра": [],
            "решения": [],
            "задачи": [],
            "открытые_вопросы": [],
            "блокеры": [],
            "резюме": "Обсудили сроки и задачи.",
        },
    )
    monkeypatch.setattr(graph_updater, "run_post_hook", lambda *_a, **_k: None)
    monkeypatch.setattr(graph_updater, "reindex_memory", lambda *_a, **_k: None)
    monkeypatch.setattr(
        meeting_archive,
        "summary_pass",
        lambda *_a, **_k: meeting_archive.SummaryOutcome(meeting_archive.SummaryOutcome.KEPT, "test"),
    )
    monkeypatch.setattr(privacy, "cloud_enrich_enabled", lambda *_a, **_k: False)
    seen_args: list[list[str]] = []

    def run_real_graph_updater(cmd, **_kwargs):
        seen_args.append(list(cmd))
        old_argv = sys.argv
        sys.argv = ["graph_updater.py", *cmd[2:]]
        rc = 0
        try:
            graph_updater.main()
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 1
        except Exception:  # noqa: BLE001 — реальное падение дочернего процесса
            rc = 1
        finally:
            sys.argv = old_argv
        return subprocess.CompletedProcess(cmd, rc)

    monkeypatch.setattr(rebuild_transcript.subprocess, "run", run_real_graph_updater)
    monkeypatch.setattr(sys, "argv", ["rebuild_transcript.py", str(live)])

    try:
        rebuild_transcript.main()
    finally:
        for fh in rebuild_transcript._RUNNING_LOCKS:
            fh.close()
        rebuild_transcript._RUNNING_LOCKS.clear()

    status = MeetingStatusStore(data_root).read_status(live)
    assert status["state"] == "ready"
    assert seen_args
    assert "--debrief-human-skip" in seen_args[0]
    assert "--refinement-refused" not in seen_args[0]
    assert archived_debrief.read_text(encoding="utf-8") == "# Старый принятый разбор\n"

    # Неозаглавленная стенограмма (already_titled=False) с .debrief-binding.json под
    # --debrief-human-skip не падает на отказе can_retitle и сохраняет архив.
    untitled = data_root / "transcripts" / "2026-08-03_1230.md"
    untitled_text = (
        "# Встреча 2026-08-03_1230\n\n"
        "**Участник А** [12:30]:\n"
        + ("Детальное обсуждение плана и сроков релиза. " * 12)
        + "\n"
    )
    untitled.write_text(untitled_text, encoding="utf-8")
    (untitled.parent / f"{untitled.name}.debrief-binding.json").write_text(
        json.dumps({"owner": untitled.name, "full_sha256": "0" * 64}),
        encoding="utf-8",
    )
    old_argv = sys.argv
    try:
        sys.argv = ["graph_updater.py", str(untitled), "--skip-legacy-debrief", "--debrief-human-skip"]
        graph_updater.main()
    finally:
        sys.argv = old_argv
    assert untitled.is_file()
    assert (graph / meeting_archive.ARCHIVE_DIR / "2026-08-03 12-30 — встреча" / "Стенограмма.md").is_file()

    # Короткая встреча с речью (< 300 символов) с --debrief-human-skip выходит EXIT_SHORT_REFINED,
    # а не no_speech и не error.
    short_live = data_root / "transcripts" / "2026-08-03_1215_Короткая.md"
    short_text = "# Встреча 2026-08-03_1215 — Короткая\n\n**Участник А** [12:15]:\nКороткая реплика.\n"
    short_live.write_text(short_text, encoding="utf-8")
    old_argv = sys.argv
    try:
        sys.argv = ["graph_updater.py", str(short_live), "--skip-legacy-debrief", "--debrief-human-skip"]
        try:
            graph_updater.main()
            raise AssertionError("expected EXIT_SHORT_REFINED")
        except SystemExit as exc:
            assert exc.code == graph_updater.EXIT_SHORT_REFINED
    finally:
        sys.argv = old_argv

    # Путь без настроенного graph_dir с --debrief-human-skip завершается без RuntimeError и без _finish_refinement.
    monkeypatch.setattr(graphs, "graph_dir", lambda _cfg: None)
    (data_root / "config" / "config.yaml").write_text(
        "sufler:\n  user_name: Владелец Тестов\n  graph_dir: ''\n"
        "log:\n  transcripts_dir: transcripts\n",
        encoding="utf-8",
    )
    called_finish = False

    def fail_if_finish(*_a, **_k):
        nonlocal called_finish
        called_finish = True
        raise AssertionError("_finish_refinement must not run under --debrief-human-skip")

    monkeypatch.setattr(graph_updater, "_finish_refinement", fail_if_finish)
    old_argv = sys.argv
    try:
        sys.argv = ["graph_updater.py", str(live), "--skip-legacy-debrief", "--debrief-human-skip"]
        graph_updater.main()
    finally:
        sys.argv = old_argv
    assert called_finish is False


def test_human_skip_never_bypasses_unbound_pending_handoff_or_write_final_race(tmp_path, monkeypatch):
    """Регрессия Important #1 (выходной круг 2 №1209): предикат пропуска Stop-разбора
    НЕ срабатывает на `--refinement-unbound`, неснятом `.debrief-handoff.json` и
    гонке модификации стенограммы во время `rebuild()`."""
    data_root, graph, live, _mpath, note, _docs, env = _setup_env(tmp_path, with_debrief=True)
    monkeypatch.setattr(rebuild_transcript, "_root", lambda: data_root)
    monkeypatch.setattr(rebuild_transcript, "_yield_to_live", lambda *_a, **_k: None)
    monkeypatch.setattr(rebuild_transcript, "_take_rebuild_queue", lambda: None)
    monkeypatch.setattr(rebuild_transcript, "find_meeting_note", lambda *_a, **_k: note)

    def _run_expecting_error(argv: list[str]) -> None:
        monkeypatch.setattr(sys, "argv", argv)
        try:
            rebuild_transcript.main()
            raise AssertionError("expected RuntimeError on refused refinement")
        except RuntimeError:
            pass
        finally:
            for fh in rebuild_transcript._RUNNING_LOCKS:
                fh.close()
            rebuild_transcript._RUNNING_LOCKS.clear()
        assert MeetingStatusStore(data_root).read_status(live)["state"] == "error"

    # 1. Гонка: до rebuild() стенограмма машинная (edited_before is None),
    # внутри rebuild() кто-то меняет файл, но final_proof["sha256"] остаётся None.
    def racy_rebuild(path, _cfg):
        path.write_text(path.read_text(encoding="utf-8") + "\nВнешняя правка.\n", encoding="utf-8")
        return path

    monkeypatch.setattr(rebuild_transcript, "rebuild", racy_rebuild)
    monkeypatch.setattr(
        rebuild_transcript.subprocess,
        "run",
        lambda cmd, **_k: subprocess.CompletedProcess(cmd, 0),
    )
    _run_expecting_error(["rebuild_transcript.py", str(live)])

    # 2. --refinement-unbound на уже правленной стенограмме всё равно обязан отказать.
    monkeypatch.setattr(rebuild_transcript, "rebuild", lambda path, _cfg: path)
    _run_expecting_error(["rebuild_transcript.py", str(live), "--refinement-unbound"])

    # 3. Неснятый .debrief-handoff.json рядом с .debrief-binding.json обязан отказать.
    (live.parent / f"{live.name}.debrief-handoff.json").write_text(
        json.dumps({"stamp": "2026-08-03_1130"}),
        encoding="utf-8",
    )
    _run_expecting_error(["rebuild_transcript.py", str(live)])


def test_rejects_symlink_minutes_before_writing_transcript(tmp_path):
    """Симлинк минуток отклоняется ДО записи стенограммы и до archive_meeting."""
    _data_root, graph, live, mpath, _note, _docs, env = _setup_env(tmp_path)
    secret = tmp_path / "outside.md"
    secret.write_text("# Секрет\n", encoding="utf-8")
    mpath.unlink()
    mpath.symlink_to(secret)
    before = live.read_text(encoding="utf-8")

    res = _run(
        [str(live), "--graph", str(graph), "--map", "Собеседник 1=Участник А", "--yes", "--json"],
        env,
    )
    assert res.returncode != 0
    assert live.read_text(encoding="utf-8") == before
    folder = graph / meeting_archive.ARCHIVE_DIR / "2026-08-03 11-30 — Планёрка"
    assert "Секрет" not in (folder / "Минутки.md").read_text(encoding="utf-8")


def test_legacy_transcript_without_sidecar_gets_manual_edit_protection(tmp_path):
    """Встреча без .live.json после переименования получает transcript_sha256 версии до правки."""
    _data_root, graph, live, _mpath, _note, _docs, env = _setup_env(tmp_path, with_archive=False, with_debrief=False)
    sidecar = live_sidecar.sidecar_for(live)
    assert sidecar is not None and sidecar.exists()
    sidecar.unlink()
    before_sha = live_sidecar.sha(live.read_text(encoding="utf-8"))

    res = _run(
        [str(live), "--graph", str(graph), "--map", "Собеседник 1=Участник А", "--yes", "--json"],
        env,
    )
    assert res.returncode == 0, res.stderr
    meta = live_sidecar.read(live) or {}
    assert meta.get("transcript_sha256") == before_sha
    assert rebuild_transcript.human_edited_transcript(live, meta) is not None


def test_human_edited_archived_minutes_updates_participants_preserving_edits(tmp_path):
    """Правки человека в архивных Минутки.md (чекбоксы) сохраняются, но шапка участников обновляется."""
    _data_root, graph, live, mpath, _note, _docs, env = _setup_env(tmp_path, with_archive=True)
    folder = graph / meeting_archive.ARCHIVE_DIR / "2026-08-03 11-30 — Планёрка"
    canon = folder / "Минутки.md"
    edited_canon = (
        "# Минутки\n"
        "**Участники:** Владелец Тестов, Собеседник 1, Собеседник 2\n\n"
        "## Задачи\n- [x] Проверенная вручную задача\n"
    )
    canon.write_text(edited_canon, encoding="utf-8")

    res = _run(
        [str(live), "--graph", str(graph), "--map", "Собеседник 1=Участник А", "--yes", "--json"],
        env,
    )
    assert res.returncode == 0, res.stderr
    final_canon = canon.read_text(encoding="utf-8")
    assert "Участник А" in final_canon
    assert "Собеседник 1" not in final_canon
    assert "- [x] Проверенная вручную задача" in final_canon
    docs_minutes = graph / "Документация" / "Стенограммы встреч" / mpath.name
    assert "Участник А" in docs_minutes.read_text(encoding="utf-8")
    assert "- [x] Проверенная вручную задача" in docs_minutes.read_text(encoding="utf-8")


def test_recordings_dir_reads_log_section_and_direct_restamp_helpers(tmp_path, monkeypatch):
    """Прямая проверка _recordings_dir/_transcripts_dir и прямого вызова name_fixes.restamp_transcript_manual."""
    monkeypatch.delenv("SUFLER_RECORDINGS_DIR", raising=False)
    monkeypatch.delenv("SUFLER_TRANSCRIPTS_DIR", raising=False)
    monkeypatch.setattr(rename_speaker, "_root", lambda: tmp_path)
    assert rename_speaker._recordings_dir({"log": {"recordings_dir": "custom_rec"}}) == tmp_path / "custom_rec"
    assert rename_speaker._recordings_dir({}) == tmp_path / "recordings"

    monkeypatch.setenv("SUFLER_TRANSCRIPTS_DIR", str(tmp_path / "env_tr"))
    monkeypatch.setenv("SUFLER_RECORDINGS_DIR", str(tmp_path / "env_rec"))
    assert rename_speaker._transcripts_dir({"log": {"transcripts_dir": "x"}}) == tmp_path / "env_tr"
    assert rename_speaker._recordings_dir({"log": {"recordings_dir": "x"}}) == tmp_path / "env_rec"

    tr = tmp_path / "2026-08-03_1130.md"
    tr.write_text("**Собеседник 1** [11:30]:\nПривет.\n", encoding="utf-8")
    assert name_fixes.restamp_transcript_manual(tr, {"Собеседник 1": "Участник А"}) == 1
    assert "**Участник А** [11:30]:" in tr.read_text(encoding="utf-8")


def test_resolve_transcript_exact_second_stamp_and_utf8_json_output(tmp_path):
    """Посекундный штамп выбирает точный файл из двух в одной минуте; JSON печатает UTF-8 без \\uXXXX."""
    data_root, graph, live, _mpath, _note, _docs, env = _setup_env(tmp_path)
    tdir = live.parent
    s1 = tdir / "2026-08-03_120010.md"
    s2 = tdir / "2026-08-03_120025.md"
    s1.write_text("**Собеседник 1** [12:00]:\nОдин.\n", encoding="utf-8")
    s2.write_text("**Собеседник 1** [12:00]:\nДва.\n", encoding="utf-8")

    found, _ = rename_speaker.resolve_transcript("2026-08-03_120025", tdir, graph)
    assert found == s2

    # Путь без .md (но с разделителем) распознаётся как путь, а не как штамп.
    non_md = tdir / "notes.txt"
    non_md.write_text("x", encoding="utf-8")
    try:
        rename_speaker.resolve_transcript(str(non_md), tdir, graph)
        raise AssertionError("non-.md path must be rejected")
    except SystemExit as exc:
        assert "не похож на главную стенограмму" in str(exc)

    listed = _run([str(live), "--graph", str(graph), "--list-json"], env)
    assert listed.returncode == 0, listed.stderr
    assert "Собеседник 1" in listed.stdout
    assert json.loads(listed.stdout)["owner_name"] == "Владелец Тестов"

    planned = _run([str(live), "--graph", str(graph), "--map", "Собеседник 1=Участник А", "--plan-json"], env)
    assert planned.returncode == 0, planned.stderr
    assert "Участник А" in planned.stdout
    plan_obj = json.loads(planned.stdout)
    assert "архив встречи" in plan_obj["text"]
    assert "Разбор относится к версии стенограммы до правки имён." in plan_obj["text"]

    # Отклонённый --map формирует читаемый список с "- "
    bad = _run([str(live), "--graph", str(graph), "--map", "НетТакого=Икс", "--plan-json"], env)
    assert bad.returncode != 0
    assert "отклонено:\n- " in bad.stderr

    applied = _run(
        [str(live), "--graph", str(graph), "--map", "Собеседник 1=Участник А", "--yes", "--json"],
        env,
    )
    assert applied.returncode == 0, applied.stderr
    assert "Участник А" in applied.stdout


def test_busy_lock_stale_artifacts_plan_token_and_no_graph_paths(tmp_path, monkeypatch):
    """Покрытие веток _busy_reason, _plan_token, _existing_archive_folder, _stale_artifacts и apply_plan."""
    import contextlib

    data_root, graph, live, mpath, note, _docs, _env = _setup_env(tmp_path, with_archive=True, with_debrief=False)
    monkeypatch.setattr(rename_speaker, "_root", lambda: data_root)
    cfg = {"sufler": {"user_name": "Владелец Тестов"}, "log": {"transcripts_dir": "transcripts", "recordings_dir": "recordings"}}

    # running_elsewhere(live, quiet=True) проверяется при check_lock=True и пропускается при check_lock=False
    seen_quiet: list[bool] = []

    def fake_running(path, *, quiet=False):
        seen_quiet.append(quiet)
        return 4242

    monkeypatch.setattr(rebuild_transcript, "running_elsewhere", fake_running)
    reason = rename_speaker._busy_reason(live, cfg)
    assert reason is not None and "4242" in reason
    assert seen_quiet == [True]
    assert rename_speaker._busy_reason(live, cfg, check_lock=False) is None

    # build_plan по умолчанию тоже держит check_lock=True
    try:
        rename_speaker.build_plan(live, "2026-08-03_1130", graph, [("Собеседник 1", "Участник А")], cfg)
        raise AssertionError("build_plan must refuse when running_elsewhere returns PID")
    except SystemExit as exc:
        assert "4242" in str(exc)

    monkeypatch.setattr(rebuild_transcript, "running_elsewhere", lambda *_a, **_k: None)

    # _plan_token различает graph=None и конкретный graph, и устойчив к порядку ключей
    tok_with_graph = rename_speaker._plan_token(data_root, graph, live, {"Собеседник 1": "А", "Собеседник 2": "Б"}, mpath)
    tok_reordered = rename_speaker._plan_token(data_root, graph, live, {"Собеседник 2": "Б", "Собеседник 1": "А"}, mpath)
    tok_no_graph = rename_speaker._plan_token(data_root, None, live, {"Собеседник 1": "А", "Собеседник 2": "Б"}, mpath)
    assert tok_with_graph == tok_reordered
    assert tok_with_graph != tok_no_graph

    # _existing_archive_folder с graph=None и несуществующим каталогом
    missing_graph = tmp_path / "no_such_graph"
    assert rename_speaker._existing_archive_folder(None, "2026-08-03_1130") is None
    assert rename_speaker._existing_archive_folder(missing_graph, "2026-08-03_1130") is None

    # _stale_artifacts: Разбор.md в архиве (без .debrief-binding.json), и отсутствие графа/заметки
    folder = graph / meeting_archive.ARCHIVE_DIR / "2026-08-03 11-30 — Планёрка"
    (folder / "Разбор.md").write_text("# Разбор\n", encoding="utf-8")
    stale_full = rename_speaker._stale_artifacts(live, graph, "2026-08-03_1130", folder=folder)
    assert "debrief" in stale_full and "summary" in stale_full and "graph_note" in stale_full
    stale_no_graph = rename_speaker._stale_artifacts(live, None, "2026-08-03_1130", folder=None)
    assert stale_no_graph == []
    note.unlink()
    stale_no_note = rename_speaker._stale_artifacts(live, graph, "2026-08-03_1130", folder=None)
    assert "graph_note" not in stale_no_note

    # build_plan без архива не упоминает «архив встречи»
    plan_no_arch = rename_speaker.build_plan(live, "2026-08-03_1130", None, [("Собеседник 1", "Участник А")], cfg)
    assert "архив встречи" not in plan_no_arch["text"]
    assert "Разбор относится" not in plan_no_arch["text"]

    # apply_plan: strict=True на hold_meeting_lock, graph=None не трогает graph_locks
    strict_flags: list[bool] = []
    real_hold = rebuild_transcript.hold_meeting_lock

    @contextlib.contextmanager
    def spy_hold(path, *, strict=False):
        strict_flags.append(strict)
        with real_hold(path, strict=strict):
            yield

    monkeypatch.setattr(rebuild_transcript, "hold_meeting_lock", spy_hold)
    res_no_graph = rename_speaker.apply_plan(live, "2026-08-03_1130", None, [("Собеседник 1", "Участник А")], cfg)
    assert strict_flags == [True]
    assert res_no_graph["archive_updated"] is False


def test_apply_plan_archive_unhide_exact_items_and_symlink_guards(tmp_path, monkeypatch):
    """Проверка unhide=False, exact_items=True в архивных минутках, shifted archived.folder и симлинков."""
    data_root, graph, live, mpath, _note, _docs, _env = _setup_env(tmp_path, with_archive=True, with_debrief=False)
    monkeypatch.setattr(rename_speaker, "_root", lambda: data_root)
    cfg = {"sufler": {"user_name": "Владелец Тестов"}, "log": {"transcripts_dir": "transcripts", "recordings_dir": "recordings"}}

    # Заменяем «Собеседник 1» на составном списке в архивных минутках: «Собеседник 1 Петров» не должен пострадать.
    folder = graph / meeting_archive.ARCHIVE_DIR / "2026-08-03 11-30 — Планёрка"
    alt_folder = graph / meeting_archive.ARCHIVE_DIR / "2026-08-03 11-30 — Другая"
    alt_folder.mkdir(parents=True)
    canon_alt = alt_folder / meeting_archive.CANON_NAME
    canon_alt.write_text("# Минутки\n**Участники:** Собеседник 1 Петров, Собеседник 1\n", encoding="utf-8")

    archive_calls: list[dict] = []

    class FakeArchived:
        folder = alt_folder

    def fake_archive(*args, **kwargs):
        archive_calls.append(kwargs)
        return FakeArchived()

    monkeypatch.setattr(meeting_archive, "archive_meeting", fake_archive)
    res = rename_speaker.apply_plan(live, "2026-08-03_1130", graph, [("Собеседник 1", "Участник А")], cfg)
    assert archive_calls and archive_calls[0]["unhide"] is False
    assert res["archive_updated"] is True
    assert "**Участники:** Собеседник 1 Петров, Участник А\n" in canon_alt.read_text(encoding="utf-8")

    # Если archive_meeting вернул None, но canon_path в folder обновился, archive_updated всё равно True,
    # а симлинк canon_path пропускается без чтения внешней цели.
    import shutil

    shutil.rmtree(alt_folder)
    monkeypatch.setattr(meeting_archive, "archive_meeting", lambda *_a, **_k: None)
    canon_orig = folder / meeting_archive.CANON_NAME
    canon_orig.write_text("# Минутки\n**Участники:** Собеседник 2\n", encoding="utf-8")
    res2 = rename_speaker.apply_plan(live, "2026-08-03_1130", graph, [("Собеседник 2", "Участник Б")], cfg)
    assert res2["archive_updated"] is True
    assert "**Участники:** Участник Б\n" in canon_orig.read_text(encoding="utf-8")

    # Симлинк на внешний файл вместо canon_path и отсутствие mpath при docs_minutes
    outside = tmp_path / "ext_canon.md"
    outside.write_text("**Участники:** Участник Б\n", encoding="utf-8")
    canon_orig.unlink()
    canon_orig.symlink_to(outside)
    mpath.unlink()
    docs_minutes = graph / "Документация" / "Стенограммы встреч" / mpath.name
    docs_before = docs_minutes.read_text(encoding="utf-8")
    res3 = rename_speaker.apply_plan(live, "2026-08-03_1130", graph, [("Участник Б", "Участник В")], cfg)
    assert res3["archive_updated"] is False
    assert res3["warnings"] == []
    assert outside.read_text(encoding="utf-8") == "**Участники:** Участник Б\n"
    assert docs_minutes.read_text(encoding="utf-8") == docs_before
