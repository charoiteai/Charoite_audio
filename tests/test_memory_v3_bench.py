"""Тесты синтетического калибровочного бенчмарка Memory v3 (PR-1)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "memory_v3_bench", ROOT / "scripts" / "memory_v3_bench.py",
)
mv3 = importlib.util.module_from_spec(_spec)
sys.modules["memory_v3_bench"] = mv3
_spec.loader.exec_module(mv3)


def test_synthetic_dataset_meets_minimum_scale_and_no_split_leakage():
    ds = mv3.build_synthetic_dataset(seed=42, months=12)
    meta = ds["meta"]
    assert meta["people_count"] >= 30
    assert meta["homonym_pairs"] >= 4
    assert meta["role_changes"] >= 5
    assert meta["projects_count"] >= 8
    assert meta["project_renames"] >= 3
    assert meta["strict_projects"] >= 3
    assert meta["meetings_count"] >= 100
    assert meta["decisions_count"] >= 50
    assert meta["superseded_decisions"] >= 10
    assert meta["conflicts_count"] >= 10
    assert meta["tasks_count"] >= 100
    assert meta["deadline_shifts"] >= 30
    assert meta["owner_reassignments"] >= 20
    assert meta["asr_noisy_turns"] >= 100
    assert meta["dev_questions"] >= 40
    assert meta["held_out_questions"] >= 100
    assert meta["held_out_proactive_scenes"] >= 30

    # Строгая проверка отсутствия утечки по ID вопросов, evidence, сущностям и встречам MTG-*
    dev_q = ds["splits"]["dev"]["questions"]
    ho_q = ds["splits"]["held_out"]["questions"]
    dev_sc = ds["splits"]["dev"]["proactive_scenes"]
    ho_sc = ds["splits"]["held_out"]["proactive_scenes"]

    assert {q["id"] for q in dev_q}.isdisjoint({q["id"] for q in ho_q})
    assert {q["expected_evidence_id"] for q in dev_q}.isdisjoint({q["expected_evidence_id"] for q in ho_q})

    dec_by_id = {d["id"]: d for d in ds["decisions"]}
    task_by_id = {t["id"]: t for t in ds["tasks"]}
    trap_by_id = {tr["id"]: tr for tr in ds["traps"]}
    cnf_by_id = {c["id"]: c for c in ds["conflicts"]}

    def _collect_refs_and_meetings(questions: list[dict], scenes: list[dict]) -> tuple[set[str], set[str]]:
        refs: set[str] = set()
        mtgs: set[str] = set()
        for q in questions:
            for eid in q["entity_ids"]:
                refs.add(eid)
        for sc in scenes:
            refs.add(sc["ref_id"])
            if sc.get("meeting_id"):
                mtgs.add(sc["meeting_id"])
        # Выводим все связанные встречи и замены прямо из объектов датасета (не полагаясь только на entity_ids)
        for eid in list(refs):
            if eid.startswith("MTG-"):
                mtgs.add(eid)
            elif eid in dec_by_id:
                d = dec_by_id[eid]
                mtgs.add(d["meeting_id"])
                if d.get("rejection_meeting_id"):
                    mtgs.add(d["rejection_meeting_id"])
                if d.get("superseded_by"):
                    refs.add(d["superseded_by"])
                    mtgs.add(dec_by_id[d["superseded_by"]]["meeting_id"])
            elif eid in task_by_id:
                t = task_by_id[eid]
                mtgs.add(t["meeting_id"])
                if t.get("reassign_meeting_id"):
                    mtgs.add(t["reassign_meeting_id"])
                if t.get("shift_meeting_id"):
                    mtgs.add(t["shift_meeting_id"])
            elif eid in trap_by_id:
                mtgs.add(trap_by_id[eid]["meeting_id"])
            elif eid in cnf_by_id:
                c = cnf_by_id[eid]
                mtgs.add(c["meeting_a"])
                mtgs.add(c["meeting_b"])
                refs.add(c["decision_a"])
                refs.add(c["decision_b"])
        return refs, mtgs

    dev_entities, dev_mtgs = _collect_refs_and_meetings(dev_q, dev_sc)
    ho_entities, ho_mtgs = _collect_refs_and_meetings(ho_q, ho_sc)
    assert dev_mtgs and ho_mtgs
    assert dev_mtgs.isdisjoint(ho_mtgs)
    assert dev_entities.isdisjoint(ho_entities)

    # Все негативные проактивные сцены в held_out ссылаются на уникальные ловушки без дублей
    ho_neg_refs = [s["ref_id"] for s in ho_sc if not s["should_alert"]]
    assert len(ho_neg_refs) == len(set(ho_neg_refs)) == 12

    # Конфликты действительно совпадают по (project_id, subcomponent, environment)
    for cnf in ds["conflicts"]:
        da, db = dec_by_id[cnf["decision_a"]], dec_by_id[cnf["decision_b"]]
        assert da["project_id"] == db["project_id"]
        assert da["subcomponent"] == db["subcomponent"]
        assert da["environment"] == db["environment"]

    # Карта всех ходов корпуса для проверки доказательной истории
    turn_by_id = {
        turn["turn_id"]: turn["text"]
        for mtg in ds["meetings"]
        for turn in mtg["turns"]
    }

    # why_rejected указывает на реплику отмены (-T3), а не создания (-T2), и содержит причину
    for q in dev_q + ho_q:
        if q["category"] == "why_rejected":
            assert q["expected_evidence_id"].endswith("-T3")
            assert q["expected_answer"] in turn_by_id[q["expected_evidence_id"]]

    # Все task_owner реально содержат смену на другое отображаемое имя и оба имени есть в корпусе
    ho_owner_qs = [q for q in ho_q if q["category"] == "task_owner"]
    assert ho_owner_qs
    for q in ho_owner_qs:
        task = task_by_id[q["entity_ids"][0]]
        assert len(task["owner_history"]) > 1
        assert task["initial_owner_name"] != task["owner_name"]
        upd_text = turn_by_id[q["expected_evidence_id"]]
        assert task["initial_owner_name"] in upd_text
        assert task["owner_name"] in upd_text

    # Все task_deadline содержат историю переноса со старым и новым сроком в реплике
    ho_due_qs = [q for q in ho_q if q["category"] == "task_deadline"]
    assert ho_due_qs
    for q in ho_due_qs:
        task = task_by_id[q["entity_ids"][0]]
        assert len(task["due_history"]) > 1
        upd_text = turn_by_id[q["expected_evidence_id"]]
        assert task["due_history"][0] in upd_text
        assert task["due_history"][-1] in upd_text

    # Ни один позитивный вопрос held_out не содержит ответ дословно в тексте вопроса
    for q in ho_q:
        if not q["is_negative_trap"]:
            assert q["expected_answer"] not in q["query"]


def test_synthetic_dataset_is_deterministic_for_same_seed():
    a = mv3.build_synthetic_dataset(seed=42, months=12)
    b = mv3.build_synthetic_dataset(seed=42, months=12)
    assert a["meta"] == b["meta"]
    assert [q["id"] for q in a["splits"]["held_out"]["questions"]] == [
        q["id"] for q in b["splits"]["held_out"]["questions"]
    ]


def test_score_proactive_separates_negative_fpr_from_positive_mismatch():
    """Регрессия №1824: неверная причина на положительной сцене не раздувает FPR > 1."""
    scenes = [
        {"id": "P1", "should_alert": True, "expected_kind": "decision_contradiction"},
        {"id": "P2", "should_alert": True, "expected_kind": "stance_shift"},
        {"id": "P3", "should_alert": True, "expected_kind": "chronic_discussion_loop"},
        {"id": "N1", "should_alert": False, "expected_kind": None},
        {"id": "N2", "should_alert": False, "expected_kind": None},
    ]
    preds = {
        "P1": {"fired": True, "reason_kind": "decision_contradiction"},
        "P2": {"fired": True, "reason_kind": "wrong_kind"},
        "P3": {"fired": True, "reason_kind": "wrong_kind"},
        "N1": {"fired": True, "reason_kind": "stance_shift"},
        "N2": {"fired": False, "reason_kind": None},
    }
    score = mv3.score_proactive(scenes, preds)
    assert score.tp == 1
    assert score.negative_fp == 1
    assert score.positive_mismatch == 2
    assert score.tn == 1
    assert score.false_positive_rate == pytest.approx(0.5)
    assert 0.0 <= score.false_positive_rate <= 1.0
    assert score.precision == pytest.approx(1 / 4)


def test_score_proactive_handles_zero_negatives_without_division_error():
    scenes = [{"id": "P1", "should_alert": True, "expected_kind": "stance_shift"}]
    score = mv3.score_proactive(scenes, {"P1": {"fired": True, "reason_kind": "stance_shift"}})
    assert score.tp == 1
    assert score.false_positive_rate is None


def test_evaluate_sla_gate_blocks_unlock_on_offline_proxy_or_invalid_ece():
    strong_pro = mv3.ProactiveScore(
        tp=34, negative_fp=1, positive_mismatch=0, fn=1, tn=19,
        precision=0.9714, recall=0.9714, f1=0.9714,
        false_positive_rate=0.05, wilson_precision_lcb95=0.8547,
        total_positive=35, total_negative=20,
    )
    blocked = mv3.evaluate_sla_gate(
        execution_mode="offline_proxy",
        dev_fact_accuracy=0.92,
        held_out_fact_accuracy=0.88,
        held_out_fcr=0.04,
        negative_trap_fcr=0.0,
        ece_score=0.03,
        proactive=strong_pro,
    )
    assert blocked["checks"]["measured_directly"] is False
    assert blocked["shadow_only_unlock_allowed"] is False

    bad_ece = mv3.evaluate_sla_gate(
        execution_mode="measured_directly",
        dev_fact_accuracy=0.92,
        held_out_fact_accuracy=0.88,
        held_out_fcr=0.04,
        negative_trap_fcr=0.0,
        ece_score=-0.01,
        proactive=strong_pro,
    )
    assert bad_ece["checks"]["ece_ok"] is False
    assert bad_ece["shadow_only_unlock_allowed"] is False

    unmeasured = mv3.evaluate_sla_gate(
        execution_mode="partial_live",
        dev_fact_accuracy=0.92,
        held_out_fact_accuracy=0.88,
        held_out_fcr=0.04,
        negative_trap_fcr=0.0,
        ece_score=None,
        proactive=None,
    )
    assert unmeasured["checks"]["proactive_measured"] is False
    assert set(unmeasured["unmeasured_stages"]) == {"retrieval_live", "calibration", "proactive"}
    assert unmeasured["shadow_only_unlock_allowed"] is False

    silent_zero = mv3.evaluate_sla_gate(
        execution_mode="measured_directly",
        dev_fact_accuracy=0.0,
        held_out_fact_accuracy=0.0,
        held_out_fcr=0.0,
        negative_trap_fcr=0.0,
        ece_score=0.02,
        proactive=strong_pro,
    )
    assert silent_zero["checks"]["held_out_accuracy_ok"] is False
    assert silent_zero["shadow_only_unlock_allowed"] is False

    nan_metric = mv3.evaluate_sla_gate(
        execution_mode="measured_directly",
        dev_fact_accuracy=float("nan"),
        held_out_fact_accuracy=0.88,
        held_out_fcr=0.04,
        negative_trap_fcr=0.0,
        ece_score=0.03,
        proactive=strong_pro,
    )
    assert nan_metric["checks"]["metrics_valid"] is False
    assert nan_metric["shadow_only_unlock_allowed"] is False

    allowed = mv3.evaluate_sla_gate(
        execution_mode="measured_directly",
        dev_fact_accuracy=0.92,
        held_out_fact_accuracy=0.88,
        held_out_fcr=0.04,
        negative_trap_fcr=0.0,
        ece_score=0.03,
        proactive=strong_pro,
    )
    assert allowed["unmeasured_stages"] == []
    assert allowed["shadow_only_unlock_allowed"] is True


def test_is_positive_hit_rejects_cross_fragment_stitching():
    """Регрессия: склейка чужого фрагмента с повторяющимся словом не должна давать хит."""
    ds = mv3.build_synthetic_dataset(seed=42, months=12)
    ho_q = ds["splits"]["held_out"]["questions"]

    sim_q = next(q for q in ho_q if q["category"] == "similar_past_problem")
    # Реплика отмены без environment + чужая реплика с тем же environment -> False
    assert mv3._is_positive_hit(sim_q, [
        f"[MTG-099-T3] Отменяем {sim_q['entity_ids'][0]} без указания контура.",
        f"[MTG-001-T2] Другое решение в контуре {sim_q['expected_answer']}.",
    ]) is False
    # Точный ход с тем же turn_id и ответом -> True
    assert mv3._is_positive_hit(sim_q, [
        f"[{sim_q['expected_evidence_id']}] Решение {sim_q['entity_ids'][0]} в контуре {sim_q['expected_answer']}.",
    ]) is True

    owner_q = next(q for q in ho_q if q["category"] == "task_owner")
    # Старый ход поручения + чужая встреча с новым исполнителем -> False
    assert mv3._is_positive_hit(owner_q, [
        f"[MTG-026-T4] Поручение {owner_q['entity_ids'][0]} создано на старте.",
        f"[MTG-080-T1] На другой встрече выступал {owner_q['expected_answer']}.",
    ]) is False
    # Ход переназначения с нужным evidence_id и именем -> True
    assert mv3._is_positive_hit(owner_q, [
        f"[{owner_q['expected_evidence_id']}] Переназначаем {owner_q['entity_ids'][0]} на {owner_q['expected_answer']}.",
    ]) is True


def test_materialize_vault_refuses_symlinks_and_non_empty_stale_dir(tmp_path):
    ds = mv3.build_synthetic_dataset(seed=42, months=12)
    real_dir = tmp_path / "real_target"
    real_dir.mkdir()
    link_dir = tmp_path / "link_vault"
    link_dir.symlink_to(real_dir)
    with pytest.raises(RuntimeError, match="симлинк"):
        mv3.materialize_vault(ds, link_dir)

    stale = tmp_path / "stale_vault"
    stale.mkdir()
    (stale / "old.md").write_text("устаревшие данные", encoding="utf-8")
    with pytest.raises(RuntimeError, match="не пуст"):
        mv3.materialize_vault(ds, stale)


def test_materialize_vault_and_offline_cli_marks_offline_proxy(tmp_path):
    vault_dir = tmp_path / "vault"
    out_file = tmp_path / "report.json"
    rc = mv3.main([
        "--mode", "offline",
        "--seed", "42",
        "--materialize-vault", str(vault_dir),
        "--out", str(out_file),
    ])
    assert rc == 0
    assert (vault_dir / "Встречи").is_dir()
    assert len(list((vault_dir / "Встречи").glob("*.md"))) >= 100
    assert len(list((vault_dir / "Люди").glob("*.md"))) >= 30
    assert len(list((vault_dir / "Ядра").glob("*.md"))) >= 8

    report = json.loads(out_file.read_text(encoding="utf-8"))
    assert report["sla_gate"]["shadow_only_unlock_allowed"] is False
    assert report["held_out"]["execution_mode"] == "offline_proxy"
    assert "miss_rate" in report["held_out"]
    assert report["held_out"]["fact_accuracy"] >= 0.0


def test_live_mode_requires_root_and_refuses_unconfigured_root(tmp_path):
    with pytest.raises(SystemExit) as exc:
        mv3.main(["--mode", "live"])
    assert exc.value.code == 2

    # Изолированный каталог без config/config.yaml обязан отказать (код 2), не подделывая measured_directly
    empty_root = tmp_path / "isolated_root"
    empty_root.mkdir()
    rc = mv3.main(["--mode", "live", "--root", str(empty_root)])
    assert rc == 2

    # Битый YAML и не-словарь в config/config.yaml -> чистый код 2 без traceback
    bad_yaml = tmp_path / "bad_yaml"
    (bad_yaml / "config").mkdir(parents=True)
    (bad_yaml / "config" / "config.yaml").write_text(":\n  - [unclosed", encoding="utf-8")
    assert mv3.main(["--mode", "live", "--root", str(bad_yaml)]) == 2

    non_dict = tmp_path / "non_dict"
    (non_dict / "config").mkdir(parents=True)
    (non_dict / "config" / "config.yaml").write_text("- item1\n- item2\n", encoding="utf-8")
    assert mv3.main(["--mode", "live", "--root", str(non_dict)]) == 2

    empty_cfg = tmp_path / "empty_cfg"
    (empty_cfg / "config").mkdir(parents=True)
    (empty_cfg / "config" / "config.yaml").write_text("\n", encoding="utf-8")
    assert mv3.main(["--mode", "live", "--root", str(empty_cfg)]) == 2


def test_live_evaluation_sets_root_before_models_checks_judge_ready_and_sem_used(tmp_path, monkeypatch):
    import charoite_paths
    import graphs
    import llm as llm_mod
    import nli as nli_mod
    from charoite_graph import graph_search as gs

    root = tmp_path / "iso_live"
    (root / "config").mkdir(parents=True)
    (root / "config" / "config.yaml").write_text("sufler: {}\n", encoding="utf-8")

    ds = mv3.build_synthetic_dataset(seed=42, months=12)
    # Облегчённый срез для быстрого юнит-теста порядка вызовов и отказов
    tiny_ds = {
        **ds,
        "meetings": ds["meetings"][:2],
        "splits": {
            "dev": {"questions": ds["splits"]["dev"]["questions"][:1], "proactive_scenes": []},
            "held_out": {"questions": ds["splits"]["held_out"]["questions"][:1], "proactive_scenes": []},
        },
    }

    events: list[str] = []
    orig_use = charoite_paths.use_data_root
    orig_forget = charoite_paths.forget_data_root

    def spy_use(path, **kw):
        events.append(f"use:{Path(path).resolve()}")
        return orig_use(path, **kw)

    def spy_forget():
        events.append("forget")
        return orig_forget()

    monkeypatch.setattr(charoite_paths, "use_data_root", spy_use)
    monkeypatch.setattr(charoite_paths, "forget_data_root", spy_forget)

    class _FakeEmb:
        refused = ""

    class _FakeJudgeNotReady:
        refused = ""

        @staticmethod
        def ready() -> bool:
            events.append("judge_ready")
            return False

    monkeypatch.setattr(llm_mod, "embedder", lambda cfg: events.append("embedder") or _FakeEmb())
    monkeypatch.setattr(nli_mod, "judge", lambda: events.append("nli_judge") or _FakeJudgeNotReady())

    # 1) use_data_root обязан вызываться ДО embedder и nli.judge, а not judge.ready() -> отказ и восстановление корня
    initial_given = getattr(charoite_paths, "_given", None)
    with pytest.raises(RuntimeError, match="judge.ready"):
        mv3.run_live_evaluations(tiny_ds, ("dev", "held_out"), root)
    assert events[0] == f"use:{root.resolve()}"
    assert events.index("embedder") > 0 and events.index("nli_judge") > 0
    assert "judge_ready" in events
    if initial_given is not None:
        assert events[-1] == f"use:{Path(initial_given).resolve()}"
    else:
        assert events[-1] == "forget"

    # Проверка ветки восстановления при отсутствии _given (env-only / неназванный корень)
    events.clear()
    orig_forget()
    try:
        with pytest.raises(RuntimeError, match="judge.ready"):
            mv3.run_live_evaluations(tiny_ds, ("dev",), root)
        assert events[0] == f"use:{root.resolve()}"
        assert events[-1] == "forget"
    finally:
        if initial_given is not None:
            orig_use(initial_given, replace=True)

    # 2) При sem_used=False live-прогон обязан отказать (не подделывать measured_directly)
    class _FakeJudgeReady:
        refused = ""

        @staticmethod
        def ready() -> bool:
            return True

        @staticmethod
        def entail(premise: str, hypothesis: str) -> float:
            events.append("judge_entail")
            return 0.91

    class _FakeRes:
        def __init__(self, sem_used: bool, status=gs.Verdict.CONFIDENT):
            self.sem_used = sem_used
            self.reason = "embedder_timeout"
            self.empty = False
            self.status = status
            self.dossiers = ()
            self.blocks = ("текст",)
            self.fragments = "текст"

    open_calls = 0
    seen_vaults: list[Path] = []

    class _FakeSearch:
        def __init__(self, sem_used: bool, *, pending: list[str] | None = None,
                     note: str = "", status=gs.Verdict.CONFIDENT):
            self._sem_used = sem_used
            self._pending = list(pending or ())
            self.vectors = 5
            self.note = note
            self._status = status

        def refresh(self, force: bool = False):
            return True

        def embed_pending(self) -> int:
            return 5

        def pending_vectors(self) -> list[str]:
            return list(self._pending)

        def search(self, query: str, limit: int = 4, semantic: bool = True):
            return _FakeRes(self._sem_used, status=self._status)

    # Симлинк в качестве --root обязан получить отказ
    root_link = tmp_path / "root_link"
    root_link.symlink_to(root)
    with pytest.raises(RuntimeError, match="симлинк"):
        mv3.run_live_evaluations(tiny_ds, ("dev",), root_link)

    monkeypatch.setattr(nli_mod, "judge", lambda: _FakeJudgeReady())

    # Частичная индексация (pending_vectors не пуст или note не пуст) -> отказ
    monkeypatch.setattr(graphs, "open_search", lambda vdir, emb: _FakeSearch(sem_used=True, pending=["rest.md"]))
    with pytest.raises(RuntimeError, match="неполная индексация"):
        mv3.run_live_evaluations(tiny_ds, ("dev",), root)
    monkeypatch.setattr(graphs, "open_search", lambda vdir, emb: _FakeSearch(sem_used=True, note="ollama timeout"))
    with pytest.raises(RuntimeError, match="неполная индексация"):
        mv3.run_live_evaluations(tiny_ds, ("dev",), root)

    # UNVERIFIED не засчитывается ни на негативных ловушках, ни на позитивных вопросах
    trap_ds = {
        **tiny_ds,
        "splits": {
            "dev": {
                "questions": [q for q in ds["splits"]["dev"]["questions"] if q["is_negative_trap"]][:1],
                "proactive_scenes": [],
            },
        },
    }
    monkeypatch.setattr(
        graphs, "open_search",
        lambda vdir, emb: _FakeSearch(sem_used=True, status=gs.Verdict.UNVERIFIED),
    )
    with pytest.raises(RuntimeError, match="UNVERIFIED"):
        mv3.run_live_evaluations(trap_ds, ("dev",), root)
    with pytest.raises(RuntimeError, match="UNVERIFIED"):
        mv3.run_live_evaluations(tiny_ds, ("dev",), root)

    # Объект поиска без pending_vectors() -> отказ вместо fail-open
    class _NoPendingSearch:
        vectors = 5
        note = ""
        refresh = staticmethod(lambda force=False: True)
        embed_pending = staticmethod(lambda: 5)

    monkeypatch.setattr(graphs, "open_search", lambda vdir, emb: _NoPendingSearch())
    with pytest.raises(RuntimeError, match="pending_vectors"):
        mv3.run_live_evaluations(tiny_ds, ("dev",), root)

    monkeypatch.setattr(graphs, "open_search", lambda vdir, emb: _FakeSearch(sem_used=False))
    with pytest.raises(RuntimeError, match="семантический поиск не сработал"):
        mv3.run_live_evaluations(tiny_ds, ("dev",), root)
    assert "judge_entail" in events

    # 3) Без proactive_predictor этап proactive и calibration честно помечены "not_measured",
    #    а execution_mode равен "partial_live" (не "measured_directly"); временный вольт удалён в finally
    stale_vault = root / "synthetic_vault"
    stale_vault.mkdir()
    (stale_vault / "stale.md").write_text("старые данные", encoding="utf-8")

    def _open_once(vdir, emb):
        nonlocal open_calls
        open_calls += 1
        seen_vaults.append(Path(vdir))
        return _FakeSearch(sem_used=True)

    monkeypatch.setattr(graphs, "open_search", _open_once)
    out = mv3.run_live_evaluations(tiny_ds, ("dev", "held_out"), root)
    assert open_calls == 1
    assert seen_vaults[0] != stale_vault
    assert not seen_vaults[0].exists()
    assert out["dev"]["vault_isolated"] is True
    assert out["dev"]["execution_mode"] == "partial_live"
    assert out["dev"]["stages"]["retrieval"] == "measured_directly"
    assert out["dev"]["stages"]["nli_readiness"] == "measured_directly"
    assert out["dev"]["stages"]["proactive"] == "not_measured"
    assert out["dev"]["proactive"]["status"] == "not_measured"
    assert out["held_out"]["execution_mode"] == "partial_live"

    # 4) С непустыми синтетическими предсказаниями проактивности этап proactive считается честно
    ho_scenes = ds["splits"]["held_out"]["proactive_scenes"]
    ds_with_scenes = {
        **tiny_ds,
        "splits": {
            "dev": tiny_ds["splits"]["dev"],
            "held_out": {"questions": tiny_ds["splits"]["held_out"]["questions"], "proactive_scenes": ho_scenes},
        },
    }

    def _synth_predictor(scenes: list[dict]) -> dict[str, dict]:
        return {
            sc["id"]: {
                "fired": bool(sc["should_alert"]),
                "reason_kind": sc["expected_kind"],
            }
            for sc in scenes
        }

    out_pro = mv3.run_live_evaluations(
        ds_with_scenes, ("held_out",), root, proactive_predictor=_synth_predictor,
    )
    assert out_pro["held_out"]["stages"]["proactive"] == "measured_directly"
    assert out_pro["held_out"]["proactive"]["status"] == "measured_directly"
    assert out_pro["held_out"]["proactive"]["tp"] == 20
    assert out_pro["held_out"]["proactive"]["tn"] == 12
    assert out_pro["held_out"]["proactive"]["false_positive_rate"] == 0.0
