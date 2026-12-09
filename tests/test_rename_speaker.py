"""Тесты scripts/rename_speaker.py (№1209): инвентаризация, план, замки, применение, архив."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "rename_speaker.py"
sys.path.insert(0, str(ROOT / "src"))

import live_sidecar  # noqa: E402
import meeting_archive  # noqa: E402
from meeting_processing import MeetingStatusStore  # noqa: E402
import rebuild_transcript  # noqa: E402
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
        "log:\n  transcripts_dir: transcripts\n"
        "audio:\n  recordings_dir: recordings\n",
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
