"""Tests for nightly dossier refusal quarantine (#1137)."""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import stat
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import charoite_paths  # noqa: E402
import dossier_incremental  # noqa: E402
import dossier_telemetry as telemetry  # noqa: E402
import graphs  # noqa: E402
from charoite_graph import dossier  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402


def _load(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GOOD_BODY = (
    "## Сейчас\n"
    "[[Встречи/2026-08-01_1000]] — Обслуживание контура идёт по графику.\n\n"
    "## Как пришли\n—\n\n## Решено\n—\n\n## Открыто\n—\n\n## Кто в теме\n—"
)

CFG = {"llm": {"engine": "ollama", "model": "synthetic-local:35b", "num_ctx": 8192}, "sufler": {}}


def _make_graph(tmp_path: pathlib.Path, theme: str = "Шлюз данных", *, with_dossier: bool = True,
                new_meeting: str = "2026-08-02_1000") -> pathlib.Path:
    g = tmp_path / "VaultGraph"
    for d in ("Ядра", "Встречи", "Встречи-архив", CHAROITE.dossier_dir):
        (g / d).mkdir(parents=True, exist_ok=True)
    (g / "Ядра" / f"{theme}.md").write_text(f"# {theme}\nОписание темы.\n", encoding="utf-8")
    (g / "Встречи" / "2026-08-01_1000.md").write_text(
        f"# Встреча 1\nУпоминание [[Ядра/{theme}]].\n", encoding="utf-8")
    (g / "Встречи" / f"{new_meeting}.md").write_text(
        f"# Встреча 2\nОбновление по [[Ядра/{theme}]]: проверка канала.\n", encoding="utf-8")
    arch = g / "Встречи-архив" / "2026-08-02 10-00 — Обзор"
    arch.mkdir(parents=True, exist_ok=True)
    (arch / "Саммари.md").write_text("# Саммари\n- Проверили канал.\n", encoding="utf-8")
    if with_dossier:
        fp = "old-fp"
        text = dossier.render(theme, GOOD_BODY, ["2026-08-01_1000", theme],
                              {theme: {"kind": "Ядра"}, "2026-08-01_1000": {"kind": "Встречи"}},
                              fp, "2026-08-01", "")
        text = dossier.with_composition(text, ["2026-08-01_1000"])
        (g / CHAROITE.dossier_dir / f"{theme}.md").write_text(text, encoding="utf-8")
    return g


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    prev_root = charoite_paths.resolve_root(charoite_paths.__file__)
    data_root = tmp_path / "data_root"
    charoite_paths.use_data_root(data_root, replace=True)
    nd = _load("nightly_dossier")
    mb = _load("morning_brief")
    monkeypatch.delenv(nd.live_gate.NIGHTLY_UNTIL_ENV, raising=False)
    monkeypatch.setattr(nd.live_gate, "night_window_open", lambda *a, **k: True)
    now_box = {"t": 1_800_000_000.0}
    monkeypatch.setattr(nd, "wall_clock", lambda: now_box["t"])
    try:
        yield data_root, nd, mb, now_box
    finally:
        charoite_paths.use_data_root(prev_root, replace=True)


def test_two_audit_refusals_quarantine_topic_and_surface_in_morning_brief(tmp_path, monkeypatch, isolated_env):
    data_root, nd, mb, now_box = isolated_env
    theme = "СекретнаяТема77"
    g = _make_graph(tmp_path, theme=theme, with_dossier=True)
    calls = {"n": 0}

    monkeypatch.setattr(dossier_incremental, "source_relevance", lambda *a, **k: True)

    def fail_audit(*a, **k):
        calls["n"] += 1
        raise dossier_incremental.Refused(
            "independent claim audit was not accepted (supported)",
            detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED,
        )

    monkeypatch.setattr(dossier_incremental, "append", fail_audit)

    # 1-й отказ: count=1, ещё не в карантине, бриф молчит
    r1 = nd.run(g, CFG, full=False, dry=False, limit=None)
    assert r1["отказы"] == 1 and r1["карантин"] == 0 and calls["n"] == 1
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 0
    brief1 = mb.build_brief(g)
    assert "досье в карантине" not in brief1

    # 2-й отказ на том же входе: count=2 -> активный карантин
    r2 = nd.run(g, CFG, full=False, dry=False, limit=None)
    assert r2["отказы"] == 1 and r2["карантин"] == 0 and calls["n"] == 2
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 1

    # Проверяем content-free формат и права 0600 на диске
    qpath = charoite_paths.log_path(data_root, "dossier_quarantine")
    raw_json = qpath.read_text(encoding="utf-8")
    assert theme not in raw_json
    assert "VaultGraph" not in raw_json
    assert "2026-08-02_1000" not in raw_json
    assert "independent claim audit" not in raw_json
    assert stat.S_IMODE(qpath.stat().st_mode) == 0o600
    assert "audit_support_rejected" in raw_json

    # 3-й прогон: тема пропущена без вызова модели; morning_brief показывает предупреждение
    out3 = nd.run_all([g], CFG, full=False, dry=False)
    r3 = out3.graphs[0].result()
    assert calls["n"] == 2
    assert r3["карантин"] == 1 and r3["пропущено"] == 1 and r3["отказы"] == 0
    assert out3.telemetry.snapshot()["quarantined_topics"] == 1

    # Проверка единого graph_key (включая симлинк) в morning_brief
    sym = tmp_path / "SymVault"
    sym.symlink_to(g)
    assert graphs.quarantine_graph_key(sym) == graphs.quarantine_graph_key(g)
    monkeypatch.setattr(graphs.time, "time", lambda: now_box["t"])
    brief2 = mb.build_brief(sym)
    assert "досье в карантине: 1" in brief2

    # После истечения TTL (ровно граница expires_at == now) карантин снимается
    now_box["t"] += graphs.QUARANTINE_TTL_S
    r4 = nd.run(g, CFG, full=False, dry=False, limit=None)
    assert calls["n"] == 3 and r4["карантин"] == 0


def test_quarantine_invalidates_on_same_mtime_content_edit_and_full_rebuild(tmp_path, monkeypatch, isolated_env):
    data_root, nd, _, now_box = isolated_env
    theme = "КонтурA"
    g = _make_graph(tmp_path, theme=theme, with_dossier=True)
    calls = {"n": 0}
    monkeypatch.setattr(dossier_incremental, "source_relevance", lambda *a, **k: True)

    def fail_append(*a, **k):
        calls["n"] += 1
        raise dossier_incremental.Refused(
            "independent claim audit was not accepted (supported)",
            detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED,
        )

    monkeypatch.setattr(dossier_incremental, "append", fail_append)
    nd.run(g, CFG, full=False, dry=False, limit=None)
    nd.run(g, CFG, full=False, dry=False, limit=None)
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 1

    # Правка содержимого источника с сохранением прежнего mtime сбрасывает совпадение input_key
    src = g / "Встречи" / "2026-08-02_1000.md"
    st = src.stat()
    src.write_text(src.read_text(encoding="utf-8") + "\nНовая деталь проверки.\n", encoding="utf-8")
    os.utime(src, (st.st_atime, st.st_mtime))

    nd.run(g, CFG, full=False, dry=False, limit=None)
    assert calls["n"] == 3  # модель вызвалась снова (count сбросился на 1 под новым input_key)

    # Второй отказ на новом input_key снова ставит в карантин
    nd.run(g, CFG, full=False, dry=False, limit=None)
    assert calls["n"] == 4
    nd.run(g, CFG, full=False, dry=False, limit=None)
    assert calls["n"] == 4  # пропущено

    # --full игнорирует карантин и при отказе НЕ пишет новый карантин, а при успехе снимает запись
    monkeypatch.setattr(nd, "generate", lambda *a, **k: "плохой ответ без секций")
    r_full_fail = nd.run(g, CFG, full=True, dry=False, limit=None)
    assert r_full_fail["карантин"] == 0 and r_full_fail["отказы"] == 1
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 1

    monkeypatch.setattr(nd, "generate", lambda *a, **k: GOOD_BODY)
    r_full_ok = nd.run(g, CFG, full=True, dry=False, limit=None)
    assert r_full_ok["собрано"] == 1
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 0


def test_transient_input_and_mass_refusal_never_quarantine_while_clears_survive(tmp_path, monkeypatch, isolated_env):
    data_root, nd, _, now_box = isolated_env
    g = _make_graph(tmp_path, theme="ТемаВременная", with_dossier=True)
    monkeypatch.setattr(dossier_incremental, "source_relevance", lambda *a, **k: True)

    # Некарантинные отказы: TimeoutError, INPUT_REFUSED, JSON_MALFORMED, CONTEXT_BUDGET
    non_q_errors = [
        TimeoutError("local model timed out"),
        dossier_incremental.Refused("new source is unreadable or damaged"),
        dossier_incremental.Refused("malformed model JSON", detail=telemetry.Detail.JSON_MALFORMED),
        dossier_incremental.Refused("complete dossier input exceeds the configured context budget",
                                    reason=telemetry.Reason.CONTEXT, detail=telemetry.Detail.CONTEXT_BUDGET),
    ]
    for exc in non_q_errors:
        def _raise(*a, _e=exc, **k):
            raise _e
        monkeypatch.setattr(dossier_incremental, "append", _raise)
        nd.run(g, CFG, full=False, dry=False, limit=None)
        nd.run(g, CFG, full=False, dry=False, limit=None)
        assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 0

    # --dry не создаёт файл карантина и замок
    qpath = charoite_paths.log_path(data_root, "dossier_quarantine")
    lpath = charoite_paths.log_path(data_root, "dossier_quarantine_lock")
    assert not qpath.exists() and not lpath.exists()
    nd.run(g, CFG, full=False, dry=True, limit=None)
    assert not qpath.exists() and not lpath.exists()


def test_rebuild_temperature_reset_and_mass_refusal_preserves_clears(tmp_path, monkeypatch, isolated_env):
    data_root, nd, _, now_box = isolated_env
    g = _make_graph(tmp_path, theme="ТемаУспех", with_dossier=False)
    for idx in range(1, 4):
        name = f"ТемаСбой{idx}"
        (g / "Ядра" / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")
        (g / "Встречи" / "2026-08-01_1000.md").write_text(
            (g / "Встречи" / "2026-08-01_1000.md").read_text(encoding="utf-8") + f"\n[[Ядра/{name}]]\n",
            encoding="utf-8",
        )
        (g / "Встречи" / "2026-08-02_1000.md").write_text(
            (g / "Встречи" / "2026-08-02_1000.md").read_text(encoding="utf-8") + f"\n[[Ядра/{name}]]\n",
            encoding="utf-8",
        )

    # Помещаем ТемаУспех в карантин вручную через commit_dossier_quarantine (count=2)
    gk = graphs.quarantine_graph_key(g)
    tk_ok = graphs.quarantine_topic_key(gk, "ТемаУспех")
    graphs.commit_dossier_quarantine(data_root, set(), {tk_ok: (gk, "any-key", "format_refused")}, now=now_box["t"])
    graphs.commit_dossier_quarantine(data_root, set(), {tk_ok: (gk, "any-key", "format_refused")}, now=now_box["t"])
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 1

    # В одном прогоне --full: ТемаУспех собирается, а 3 другие падают (mass refusal >= 3):
    # clear для ТемаУспех обязан сохраниться, failures не пишутся!
    def fake_gen(theme, *a, **k):
        if theme == "ТемаУспех":
            return GOOD_BODY
        return "ответ без нужных разделов"

    monkeypatch.setattr(nd, "generate", fake_gen)
    r = nd.run(g, CFG, full=True, dry=False, limit=None)
    assert r["собрано"] == 1 and r["отказы"] == 3
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 0
    assert graphs.read_dossier_quarantine(data_root, now=now_box["t"]) == {}

    # В обычном rebuild: 1-я температура даёт брак формата, 2-я — TimeoutError: исход не должен стать format_refused
    g2 = _make_graph(tmp_path / "sub", theme="ТемаТемп", with_dossier=False)
    seq = iter(["не по формату", TimeoutError("timeout on second temp")])

    def flaky_gen(*a, **k):
        item = next(seq)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(nd, "generate", flaky_gen)
    nd.run(g2, CFG, full=False, dry=False, limit=None)
    assert graphs.read_dossier_quarantine(data_root, now=now_box["t"]) == {}


def test_quarantine_store_clamps_clock_prunes_expired_and_guards_lock_or_io(tmp_path, monkeypatch, isolated_env):
    data_root, _, mb, now_box = isolated_env
    g = _make_graph(tmp_path, theme="ЧасыИЛок", with_dossier=False)
    gk = graphs.quarantine_graph_key(g)
    tk_ok = graphs.quarantine_topic_key(gk, "Живая")
    tk_future = graphs.quarantine_topic_key(gk, "ИзБудущего")
    tk_expired = graphs.quarantine_topic_key(gk, "Протухшая")

    qpath = charoite_paths.log_path(data_root, "dossier_quarantine")
    qpath.parent.mkdir(parents=True, exist_ok=True)
    now = now_box["t"]
    qpath.write_text(json.dumps({
        tk_ok: {"graph_key": gk, "input_key": "k1", "count": 2,
                "updated_at": now - 10, "expires_at": now + graphs.QUARANTINE_TTL_S * 10,
                "reason": "audit_support_rejected"},
        tk_future: {"graph_key": gk, "input_key": "k2", "count": 2,
                    "updated_at": now + 3600, "expires_at": now + 7200,
                    "reason": "audit_support_rejected"},
        tk_expired: {"graph_key": gk, "input_key": "k3", "count": 1,
                     "updated_at": now - 1000, "expires_at": now,
                     "reason": "audit_support_rejected"},
    }), encoding="utf-8")

    loaded = graphs.read_dossier_quarantine(data_root, now=now)
    assert set(loaded) == {tk_ok}
    assert loaded[tk_ok]["expires_at"] == (now - 10) + graphs.QUARANTINE_TTL_S
    # Чрезмерный persisted expires_at не продлевается скользяще от каждого чтения
    assert graphs.read_dossier_quarantine(data_root, now=now + graphs.QUARANTINE_TTL_S) == {}

    # При отказе лока commit_dossier_quarantine возвращает False и не трогает файл
    import file_locks
    before = qpath.read_text(encoding="utf-8")
    monkeypatch.setattr(file_locks, "acquire_exclusive", lambda *a, **k: False)
    assert graphs.commit_dossier_quarantine(data_root, {tk_ok}, {}, now=now) is False
    assert qpath.read_text(encoding="utf-8") == before

    # Битый JSON и не-UTF-8 байты не роняют morning_brief и nightly_dossier
    qpath.write_text("{broken json", encoding="utf-8")
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now) == 0
    assert mb.build_brief(g) is not None

    qpath.write_bytes(b"\xff\xfe\x00")
    assert graphs.read_dossier_quarantine(data_root, now=now, strict_io=True) == {}
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now) == 0
    assert mb.build_brief(g) is not None
    monkeypatch.setattr(isolated_env[1], "generate", lambda *a, **k: GOOD_BODY)
    assert isolated_env[1].run_all([g], CFG, full=False, dry=False).graphs[0].result()["собрано"] == 1


def test_reconcile_clears_stale_quarantine_on_skip_and_unbuilt_input_change(tmp_path, monkeypatch, isolated_env):
    data_root, nd, mb, now_box = isolated_env
    theme = "СинхронизацияКарантина"
    g = _make_graph(tmp_path, theme=theme, with_dossier=True)
    monkeypatch.setattr(dossier_incremental, "source_relevance", lambda *a, **k: True)
    monkeypatch.setattr(
        dossier_incremental,
        "append",
        lambda *a, **k: (_ for _ in ()).throw(
            dossier_incremental.Refused(
                "independent claim audit was not accepted (supported)",
                detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED,
            )
        ),
    )
    nd.run(g, CFG, full=False, dry=False, limit=None)
    nd.run(g, CFG, full=False, dry=False, limit=None)
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 1

    # Сценарий 1: источник изменился, но лимит 0 не дал собрать тему — устаревший карантин снят
    src = g / "Встречи" / "2026-08-02_1000.md"
    src.write_text(src.read_text(encoding="utf-8") + "\nПравка.\n", encoding="utf-8")
    nd.run(g, CFG, full=False, dry=False, limit=0)
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 0
    monkeypatch.setattr(graphs.time, "time", lambda: now_box["t"])
    assert "досье в карантине" not in mb.build_brief(g)

    # Сценарий 2: снова доводим до карантина, затем удаляем новую встречу (план -> skip) — карантин снят
    nd.run(g, CFG, full=False, dry=False, limit=None)
    nd.run(g, CFG, full=False, dry=False, limit=None)
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 1
    src.unlink()
    nd.run(g, CFG, full=False, dry=False, limit=None)
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 0
    assert "досье в карантине" not in mb.build_brief(g)


def test_incremental_input_changes_with_prompt_and_model(monkeypatch):
    base = dossier_incremental.incremental_input("m1", 8192)
    assert base != dossier_incremental.incremental_input("m2", 8192)
    assert base != dossier_incremental.incremental_input("m1", 16384)
    monkeypatch.setattr(dossier_incremental, "APPEND_INSTRUCTION", dossier_incremental.APPEND_INSTRUCTION + " ")
    assert base != dossier_incremental.incremental_input("m1", 8192)


def test_clean_run_creates_no_quarantine_files_and_reload_rechecks_quarantine(tmp_path, monkeypatch, isolated_env):
    data_root, nd, _, now_box = isolated_env
    g = _make_graph(tmp_path, theme="ЧистаяТема", with_dossier=False)
    monkeypatch.setattr(nd, "generate", lambda *a, **k: GOOD_BODY)
    r = nd.run(g, CFG, full=False, dry=False, limit=None)
    assert r["собрано"] == 1
    assert not charoite_paths.log_path(data_root, "dossier_quarantine").exists()
    assert not charoite_paths.log_path(data_root, "dossier_quarantine_lock").exists()

    # После правки досье в очереди reload в _build пересчитывает input_key и ловит карантин
    g2 = _make_graph(tmp_path / "r2", theme="Перезагрузка", with_dossier=True)
    path = g2 / CHAROITE.dossier_dir / "Перезагрузка.md"
    edited_text = path.read_text(encoding="utf-8") + "\n<!-- автор -->\n"
    snap = dossier.scan_snapshot(g2, schema=CHAROITE, strict=True, warn_damaged=False)
    cl = dossier.clusters(snap.files, snap.backlinks, schema=CHAROITE)
    members = cl["Перезагрузка"]
    edited_loaded = dossier.DossierLoad("ok", edited_text, raw=edited_text.encode("utf-8"))
    dec = dossier.plan(edited_loaded, members, snap, schema=CHAROITE, on_disk=False, force=False)
    sig = nd._quarantine_signature("add", CFG, "")
    ik_edited = nd._topic_input_key("add", members, snap.files, edited_loaded, dec, sig)
    gk2 = graphs.quarantine_graph_key(g2)
    tk2 = graphs.quarantine_topic_key(gk2, "Перезагрузка")
    graphs.commit_dossier_quarantine(data_root, set(), {tk2: (gk2, ik_edited, "audit_support_rejected")}, now=now_box["t"])
    graphs.commit_dossier_quarantine(data_root, set(), {tk2: (gk2, ik_edited, "audit_support_rejected")}, now=now_box["t"])

    calls = {"n": 0}
    monkeypatch.setattr(dossier_incremental, "source_relevance", lambda *a, **k: (calls.__setitem__("n", calls["n"] + 1) or True))
    orig_drive = nd._drive

    def edit_before_build(queue, *a, **k):
        path.write_text(edited_text, encoding="utf-8")
        st = path.stat()
        os.utime(path, (st.st_atime, st.st_mtime + 10))
        return orig_drive(queue, *a, **k)

    monkeypatch.setattr(nd, "_drive", edit_before_build)
    r2 = nd.run(g2, CFG, full=False, dry=False, limit=None)
    assert calls["n"] == 0 and r2["карантин"] == 1 and r2["пропущено"] == 1
    # Восстановленная перезагрузкой запись карантина не стирается скан-очисткой
    surviving = graphs.read_dossier_quarantine(data_root, now=now_box["t"])
    assert tk2 in surviving and surviving[tk2]["input_key"] == ik_edited
    # При несовпадающем input_key (stale) и не-карантинном отказе _build не отменяет скан-очистку
    g3 = _make_graph(tmp_path / "r3", theme="УстаревшийКлюч", with_dossier=False)
    gk3 = graphs.quarantine_graph_key(g3)
    tk3 = graphs.quarantine_topic_key(gk3, "УстаревшийКлюч")
    graphs.commit_dossier_quarantine(data_root, set(), {tk3: (gk3, "stale-ik", "format_refused")}, now=now_box["t"])
    monkeypatch.setattr(nd, "_drive", orig_drive)
    monkeypatch.setattr(nd, "generate", lambda *a, **k: "")
    nd.run(g3, CFG, full=False, dry=False, limit=None)
    assert tk3 not in graphs.read_dossier_quarantine(data_root, now=now_box["t"])


def test_quarantine_store_and_nightly_boundary_contracts(tmp_path, monkeypatch, capsys, isolated_env):
    data_root, nd, _mb, now_box = isolated_env
    now = now_box["t"]
    qpath = charoite_paths.log_path(data_root, "dossier_quarantine")
    g = _make_graph(tmp_path / "b1", theme="Границы", with_dossier=False)
    other_g = _make_graph(tmp_path / "b2", theme="Другой", with_dossier=False)
    gk = graphs.quarantine_graph_key(g)
    gk_other = graphs.quarantine_graph_key(other_g)
    missing_gk = graphs.quarantine_graph_key(tmp_path / "missing-graph-dir")
    assert len(missing_gk) == 64 and missing_gk != gk

    # commit без failures при отсутствующем файле не создаёт файл; пустые дельты не переписывают файл
    assert graphs.commit_dossier_quarantine(data_root, {graphs.quarantine_topic_key(gk, "X")}, {}, now=now) is True
    assert not qpath.exists()
    tk1 = graphs.quarantine_topic_key(gk, "Тема1")
    tk2 = graphs.quarantine_topic_key(gk, "Тема2")
    tk_other = graphs.quarantine_topic_key(gk_other, "Чужая")
    assert graphs.commit_dossier_quarantine(data_root, set(), {
        tk1: (gk, "ik1", "audit_support_rejected"),
        "bad-key": (gk, "ik1", "audit_support_rejected"),
        tk2: (gk, "ik2", "BAD REASON!"),
    }, now=now) is True
    raw_once = qpath.read_text(encoding="utf-8")
    assert set(json.loads(raw_once)) == {tk1}
    assert graphs.commit_dossier_quarantine(data_root, set(), {}, now=now) is True
    assert qpath.read_text(encoding="utf-8") == raw_once

    # Повторный отказ на том же input_key → count=2; смена input_key → сброс в count=1
    assert graphs.commit_dossier_quarantine(data_root, set(), {tk1: (gk, "ik1", "format_refused")}, now=now) is True
    st = graphs.read_dossier_quarantine(data_root, now=now)
    assert st[tk1]["count"] == 2 and st[tk1]["reason"] == "format_refused"
    assert graphs.is_dossier_quarantined(st, tk1, "ik1", now=now) is True
    assert graphs.is_dossier_quarantined(st, tk1, "", now=now) is False
    assert graphs.is_dossier_quarantined(st, tk1, "other-ik", now=now) is False
    assert graphs.is_dossier_quarantined({"k": "not-dict"}, "k", "ik1", now=now) is False
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now) == 1
    assert graphs.active_dossier_quarantine_count(data_root, other_g, now=now) == 0

    assert graphs.commit_dossier_quarantine(data_root, set(), {tk1: (gk, "ik-new", "audit_support_rejected")}, now=now) is True
    st2 = graphs.read_dossier_quarantine(data_root, now=now)
    assert st2[tk1]["count"] == 1
    assert graphs.is_dossier_quarantined(st2, tk1, "ik-new", now=now) is False
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now) == 0

    # Валидация границ записей: non-dict JSON, bool/0/nan/inf/skew/expired/bad-reason
    qpath.write_text("[]", encoding="utf-8")
    assert graphs.read_dossier_quarantine(data_root, now=now) == {}
    tk_skew_ok = graphs.quarantine_topic_key(gk, "SkewOk")
    tk_skew_bad = graphs.quarantine_topic_key(gk, "SkewBad")
    qpath.write_text(json.dumps({
        "not-hex": {"graph_key": gk, "input_key": "k", "count": 2, "updated_at": now, "expires_at": now + 60, "reason": "ok"},
        tk1: "not-a-dict",
        tk2: {"graph_key": "bad", "input_key": "k", "count": 2, "updated_at": now, "expires_at": now + 60, "reason": "ok"},
        graphs.quarantine_topic_key(gk, "EmptyIk"): {"graph_key": gk, "input_key": "", "count": 2, "updated_at": now, "expires_at": now + 60, "reason": "ok"},
        graphs.quarantine_topic_key(gk, "BoolCnt"): {"graph_key": gk, "input_key": "k", "count": True, "updated_at": now, "expires_at": now + 60, "reason": "ok"},
        graphs.quarantine_topic_key(gk, "ZeroCnt"): {"graph_key": gk, "input_key": "k", "count": 0, "updated_at": now, "expires_at": now + 60, "reason": "ok"},
        graphs.quarantine_topic_key(gk, "BoolUpd"): {"graph_key": gk, "input_key": "k", "count": 2, "updated_at": True, "expires_at": now + 60, "reason": "ok"},
        graphs.quarantine_topic_key(gk, "ZeroUpd"): {"graph_key": gk, "input_key": "k", "count": 2, "updated_at": 0, "expires_at": now + 60, "reason": "ok"},
        graphs.quarantine_topic_key(gk, "BoolExp"): {"graph_key": gk, "input_key": "k", "count": 2, "updated_at": now, "expires_at": True, "reason": "ok"},
        graphs.quarantine_topic_key(gk, "BadReason"): {"graph_key": gk, "input_key": "k", "count": 2, "updated_at": now, "expires_at": now + 60, "reason": "BAD!"},
        tk_skew_bad: {"graph_key": gk, "input_key": "k", "count": 2, "updated_at": now + graphs.QUARANTINE_CLOCK_SKEW_S + 1, "expires_at": now + 120, "reason": "ok"},
        tk_skew_ok: {"graph_key": gk, "input_key": "k", "count": 2, "updated_at": now + graphs.QUARANTINE_CLOCK_SKEW_S, "expires_at": now + 120, "reason": "ok"},
    }), encoding="utf-8")
    loaded = graphs.read_dossier_quarantine(data_root, now=now)
    assert set(loaded) == {tk_skew_ok} and loaded[tk_skew_ok]["updated_at"] == now
    assert graphs._valid_quarantine_entry(
        {"graph_key": gk, "input_key": "k", "count": 2, "updated_at": float("nan"), "expires_at": now + 60, "reason": "ok"}, now
    ) is None
    assert graphs._valid_quarantine_entry(
        {"graph_key": gk, "input_key": "k", "count": 2, "updated_at": 0, "expires_at": 200, "reason": "ok"}, 100
    ) is None
    assert graphs._valid_quarantine_entry(
        {"graph_key": gk, "input_key": "k", "count": 2, "updated_at": now, "expires_at": float("inf"), "reason": "ok"}, now
    ) is None

    # strict_io=True пробрасывает OSError, дефолт strict_io=False / active_count / commit гасят OSError
    assert graphs.is_dossier_quarantined(
        {tk1: {"graph_key": gk, "input_key": "ik1", "count": 2,
               "updated_at": now - 10, "expires_at": now, "reason": "ok"}},
        tk1, "ik1", now=now,
    ) is False
    qpath.unlink()
    qpath.mkdir()
    with pytest.raises(OSError):
        graphs.read_dossier_quarantine(data_root, now=now, strict_io=True)
    assert graphs.read_dossier_quarantine(data_root, now=now) == {}
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now) == 0
    assert graphs.commit_dossier_quarantine(data_root, set(), {tk1: (gk, "ik1", "format_refused")}, now=now) is False
    qpath.rmdir()

    # При OSError чтения файла commit_dossier_quarantine (strict_io=True) не перезатирает файл
    assert graphs.commit_dossier_quarantine(data_root, set(), {tk1: (gk, "ik1", "format_refused")}, now=now) is True
    saved_before_io_err = qpath.read_text(encoding="utf-8")
    orig_read_text = pathlib.Path.read_text

    def fail_read_qpath(self, *a, **k):
        if self == qpath:
            raise PermissionError("transient read error")
        return orig_read_text(self, *a, **k)

    monkeypatch.setattr(pathlib.Path, "read_text", fail_read_qpath)
    assert graphs.commit_dossier_quarantine(data_root, set(), {tk2: (gk, "ik2", "format_refused")}, now=now) is False
    monkeypatch.setattr(pathlib.Path, "read_text", orig_read_text)
    assert qpath.read_text(encoding="utf-8") == saved_before_io_err
    qpath.unlink()

    # reconcile_graph_quarantine: не трогает другой граф и пустой input_key, чистит отсутствующий/сменённый
    stale = graphs.reconcile_graph_quarantine({
        tk1: {"graph_key": gk, "input_key": "ik1"},
        tk2: {"graph_key": gk, "input_key": "ik2"},
        tk_skew_ok: {"graph_key": gk, "input_key": "ik3"},
        tk_other: {"graph_key": gk_other, "input_key": "ik-o"},
    }, gk, {tk1: "ik1", tk2: "ik2-new", tk_skew_ok: ""})
    assert stale == {tk2}

    # nightly_dossier helpers: _quarantine_signature, _topic_input_key, _refusal_detail, is_mass_refusal
    assert nd._quarantine_signature("rebuild", {}, "custom-gen") == "custom-gen"
    assert nd._quarantine_signature("add", {}, "custom-gen") == ""
    sig_add = nd._quarantine_signature("add", CFG, "custom-gen")
    sig_reb = nd._quarantine_signature("rebuild", CFG, "")
    expected_window = nd._generator_window(dossier_incremental.local_config(CFG), dossier_incremental.MIN_AUTO_CONTEXT)
    assert sig_add == dossier_incremental.incremental_input("synthetic-local:35b", expected_window)
    assert sig_reb == dossier.generator_input("synthetic-local:35b", expected_window)
    assert sig_add != sig_reb and sig_add != "custom-gen"
    with monkeypatch.context() as mp:
        mp.setattr(dossier_incremental, "local_config", lambda _c: (_ for _ in ()).throw(RuntimeError("boom")))
        assert nd._quarantine_signature("add", CFG, "") == ""
    assert nd._topic_input_key("add", [], {}, dossier.DossierLoad("missing", None), dossier.Plan("build", []), "") == ""
    assert nd._refusal_detail(dossier_incremental.Refused("ctx", reason=telemetry.Reason.CONTEXT)) == telemetry.Detail.CONTEXT_BUDGET
    assert nd.is_mass_refusal(10, 2) is False and nd.is_mass_refusal(10, 3) is True
    assert nd.is_mass_refusal(40, 3) is False and nd.is_mass_refusal(40, 4) is True

    # format_refused (непустой плохой ответ rebuild) ставит в карантин, а пустой ответ (EMPTY) — нет
    monkeypatch.setattr(nd, "generate", lambda *a, **k: "")
    nd.run_all([g], CFG, full=False, dry=False)
    assert graphs.read_dossier_quarantine(data_root, now=now) == {}

    monkeypatch.setattr(nd, "generate", lambda *a, **k: "короткий ответ без секций")
    out_dry = nd.run_all([g], CFG, full=False, dry=True)
    assert out_dry.graphs[0].result()["карантин"] == 0 and not qpath.exists()
    nd.run_all([g], CFG, full=False, dry=False)
    nd.run_all([g], CFG, full=False, dry=False)
    out_q = nd.run_all([g], CFG, full=False, dry=False)
    assert out_q.graphs[0].result()["карантин"] == 1
    assert out_q.telemetry.quarantined_topics == 1
    capsys.readouterr()
    out_q.graphs[0].report()
    assert "карантин 1" in capsys.readouterr().out

    # Прямой _scan: now= в будущем истекает запись; full=True не карантинит и не запускает reconcile
    entries_active = graphs.read_dossier_quarantine(data_root, now=now)
    sigs = {"add": sig_add, "rebuild": sig_reb}
    g_future, _ = nd._scan(g, False, "2026-08-02", "20260802", "",
                           quarantine_entries=entries_active, quarantine_sigs=sigs,
                           now=now + graphs.QUARANTINE_TTL_S + 10)
    assert g_future.quarantined == 0
    g_full, cands_full = nd._scan(g, True, "2026-08-02", "20260802", "",
                                  quarantine_entries=entries_active, quarantine_sigs=sigs, now=now)
    assert g_full.quarantined == 0 and g_full.quarantine_clears == set() and len(cands_full) == 1
    # Прямой _build с full=True игнорирует карантин, даже если entries заполнены
    built_calls = {"n": 0}
    monkeypatch.setattr(nd, "generate", lambda *a, **k: (built_calls.__setitem__("n", built_calls["n"] + 1) or GOOD_BODY))
    cands_full[0].g.quarantine_entries = entries_active
    cands_full[0].g.quarantine_sigs = sigs
    assert nd._build(cands_full[0], CFG) is not None and built_calls["n"] == 1
    qpath.unlink()

    # Refused внутри rebuild generate(): карантинится только whitelist, reason=None → telemetry VALIDATION
    g_ref1 = _make_graph(tmp_path / "r_ref1", theme="ОтказРебилда", with_dossier=False)
    g_ref2 = _make_graph(tmp_path / "r_ref2", theme="ОтказЖсон", with_dossier=False)
    monkeypatch.setattr(
        nd, "generate",
        lambda *a, **k: (_ for _ in ()).throw(
            dossier_incremental.Refused("sup", detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED)
        ),
    )
    out_r1 = nd.run_all([g_ref1], CFG, full=False, dry=False)
    assert out_r1.telemetry.snapshot()["final_reasons"].get(telemetry.Reason.VALIDATION.value, 0) == 1
    nd.run_all([g_ref1], CFG, full=False, dry=False)
    out_r3 = nd.run_all([g_ref1], CFG, full=False, dry=False)
    assert out_r3.graphs[0].result()["карантин"] == 1
    qpath.unlink()

    monkeypatch.setattr(
        nd, "generate",
        lambda *a, **k: (_ for _ in ()).throw(
            dossier_incremental.Refused("ctx", reason=telemetry.Reason.EMPTY, detail=telemetry.Detail.CONTEXT_BUDGET)
        ),
    )
    out_js = nd.run_all([g_ref2], CFG, full=False, dry=False)
    assert out_js.telemetry.snapshot()["final_reasons"].get(telemetry.Reason.EMPTY.value, 0) == 1
    assert graphs.read_dossier_quarantine(data_root, now=now) == {}

    # Ошибка публикации индекса сохраняет накопленные clears, но не пишет новые failures
    g_idx_clear = _make_graph(tmp_path / "r_idx_clear", theme="ИндексОчистка", with_dossier=False)
    g_idx_fail = _make_graph(tmp_path / "r_idx_fail", theme="ИндексОтказ", with_dossier=False)
    gk_ic = graphs.quarantine_graph_key(g_idx_clear)
    tk_ic = graphs.quarantine_topic_key(gk_ic, "ИндексОчистка")
    graphs.commit_dossier_quarantine(data_root, set(), {tk_ic: (gk_ic, "old-stale-ik", "format_refused")}, now=now)
    monkeypatch.setattr(nd, "generate", lambda theme, *a, **k: GOOD_BODY if theme == "ИндексОчистка" else "плохой ответ")
    monkeypatch.setattr(dossier, "rebuild_index", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("index boom")))
    with pytest.raises(RuntimeError, match="index boom"):
        nd.run_all([g_idx_clear, g_idx_fail], CFG, full=False, dry=False)
    assert graphs.read_dossier_quarantine(data_root, now=now) == {}


def _add_topic(g: pathlib.Path, theme: str, *, with_dossier: bool = True,
               new_meetings: tuple[str, ...] = ("2026-08-02_1000",),
               body: str = GOOD_BODY, extra_text: str = "") -> None:
    (g / "Ядра" / f"{theme}.md").write_text(f"# {theme}\nОписание темы.\n", encoding="utf-8")
    m1 = g / "Встречи" / "2026-08-01_1000.md"
    base1 = m1.read_text(encoding="utf-8") if m1.exists() else "# Встреча 1\n"
    m1.write_text(base1 + f"\nУпоминание [[Ядра/{theme}]].\n", encoding="utf-8")
    for idx, mname in enumerate(new_meetings, 1):
        mp = g / "Встречи" / f"{mname}.md"
        prev = mp.read_text(encoding="utf-8") if mp.exists() else f"# Встреча {idx + 1}\n"
        mp.write_text(prev + f"\nОбновление по [[Ядра/{theme}]]: проверка {idx}.{extra_text}\n", encoding="utf-8")
    if with_dossier:
        text = dossier.render(theme, body, ["2026-08-01_1000", theme],
                              {theme: {"kind": "Ядра"}, "2026-08-01_1000": {"kind": "Встречи"}},
                              "old-fp", "2026-08-01", "")
        text = dossier.with_composition(text, ["2026-08-01_1000"])
        (g / CHAROITE.dossier_dir / f"{theme}.md").write_text(text, encoding="utf-8")


def test_three_plus_quarantinable_refusals_break_deadlock_including_zero_built(tmp_path, monkeypatch, isolated_env):
    data_root, nd, _, now_box = isolated_env
    # Сценарий 1: смешанная ночь (2 успешных + 4 карантинных отказа + 1 таймаут)
    g = _make_graph(tmp_path / "mixed", theme="Успех1", with_dossier=True)
    _add_topic(g, "Успех2", with_dossier=True)
    bad_topics = [f"ОтказАудита{i}" for i in range(1, 5)]
    for t in bad_topics:
        _add_topic(g, t, with_dossier=True)
    _add_topic(g, "ТаймаутТема", with_dossier=True)

    calls: list[str] = []
    monkeypatch.setattr(dossier_incremental, "source_relevance", lambda *a, **k: True)

    def fake_append(theme, *a, **k):
        calls.append(theme)
        if theme in bad_topics:
            raise dossier_incremental.Refused(
                "independent claim audit was not accepted (supported)",
                detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED,
            )
        if theme == "ТаймаутТема":
            raise TimeoutError("read timeout=300.0")
        return GOOD_BODY

    monkeypatch.setattr(dossier_incremental, "append", fake_append)

    out1 = nd.run_all([g], CFG, full=False, dry=False)
    r1 = out1.graphs[0].result()
    assert r1["собрано"] == 2 and r1["отказы"] == 5 and r1["карантин"] == 0
    assert nd.is_mass_refusal(out1.attempts, r1["отказы"]) is True
    st1 = graphs.read_dossier_quarantine(data_root, now=now_box["t"])
    gk = graphs.quarantine_graph_key(g)
    assert len(st1) == 4 and all(v["count"] == 1 for v in st1.values())
    assert graphs.quarantine_topic_key(gk, "ТаймаутТема") not in st1

    # 2-я ночь («тихая»: Успех1/Успех2 уже unchanged -> built == 0, 4 карантинных + 1 таймаут)
    calls.clear()
    out2 = nd.run_all([g], CFG, full=False, dry=False)
    r2 = out2.graphs[0].result()
    assert r2["собрано"] == 0 and r2["отказы"] == 5 and r2["карантин"] == 0
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 4

    # 3-я ночь: 4 темы пропущены карантином без вызова модели, остаётся только ТаймаутТема
    calls.clear()
    out3 = nd.run_all([g], CFG, full=False, dry=False)
    r3 = out3.graphs[0].result()
    assert r3["карантин"] == 4 and r3["отказы"] == 1
    assert calls == ["ТаймаутТема"]


def test_mass_non_quarantinable_refusal_blocks_quarantine_write_but_keeps_clears(tmp_path, monkeypatch, isolated_env):
    data_root, nd, _, now_box = isolated_env
    g = _make_graph(tmp_path / "infra", theme="СнятьКарантин", with_dossier=True)
    _add_topic(g, "АудитОтказ", with_dossier=True)
    timeouts = [f"Таймаут{i}" for i in range(1, 4)]
    for t in timeouts:
        _add_topic(g, t, with_dossier=True)

    gk = graphs.quarantine_graph_key(g)
    tk_clear = graphs.quarantine_topic_key(gk, "СнятьКарантин")
    graphs.commit_dossier_quarantine(data_root, set(), {tk_clear: (gk, "stale-ik", "audit_support_rejected")}, now=now_box["t"])
    graphs.commit_dossier_quarantine(data_root, set(), {tk_clear: (gk, "stale-ik", "audit_support_rejected")}, now=now_box["t"])
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 1

    monkeypatch.setattr(dossier_incremental, "source_relevance", lambda *a, **k: True)

    def fake_append(theme, *a, **k):
        if theme == "СнятьКарантин":
            return GOOD_BODY
        if theme == "АудитОтказ":
            raise dossier_incremental.Refused(
                "independent claim audit was not accepted (supported)",
                detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED,
            )
        raise TimeoutError("ollama hung")

    monkeypatch.setattr(dossier_incremental, "append", fake_append)

    out = nd.run_all([g], CFG, full=False, dry=False)
    r = out.graphs[0].result()
    assert r["собрано"] == 1 and r["отказы"] == 4
    # 3 non-quarantinable таймаута блокируют запись АудитОтказ, но clear для СнятьКарантин сохранён
    assert graphs.read_dossier_quarantine(data_root, now=now_box["t"]) == {}


def test_non_quarantinable_boundaries_denominator_and_multi_graph(tmp_path, monkeypatch, isolated_env):
    data_root, nd, _, now_box = isolated_env
    monkeypatch.setattr(dossier_incremental, "source_relevance", lambda *a, **k: True)

    # 1. Граница non_quarantinable == 2 (< 3) при 2 графах: карантинные отказы во втором графе пишутся
    g1 = _make_graph(tmp_path / "mg1", theme="ТаймаутА", with_dossier=True)
    _add_topic(g1, "ТаймаутБ", with_dossier=True)
    g2 = _make_graph(tmp_path / "mg2", theme="АудитВоВтором", with_dossier=True)

    def fake_mg(theme, *a, **k):
        if theme.startswith("Таймаут"):
            raise TimeoutError("transient timeout")
        raise dossier_incremental.Refused(
            "independent claim audit was not accepted (supported)",
            detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED,
        )

    monkeypatch.setattr(dossier_incremental, "append", fake_mg)
    out_mg = nd.run_all([g1, g2], CFG, full=False, dry=False)
    assert out_mg.attempts == 3
    st_mg = graphs.read_dossier_quarantine(data_root, now=now_box["t"])
    gk2 = graphs.quarantine_graph_key(g2)
    tk2 = graphs.quarantine_topic_key(gk2, "АудитВоВтором")
    assert set(st_mg) == {tk2} and st_mg[tk2]["count"] == 1
    charoite_paths.log_path(data_root, "dossier_quarantine").unlink()

    # 2. Знаменатель out.attempts == 40 (порог 40 // 10 == 4):
    #    3 non-quarantinable отказа НЕ блокируют запись, 4 — блокируют
    g_big = _make_graph(tmp_path / "denom", theme="Ок01", with_dossier=True)
    for idx in range(2, 37):
        _add_topic(g_big, f"Ок{idx:02d}", with_dossier=True)
    for idx in range(1, 5):
        _add_topic(g_big, f"Тайм{idx}", with_dossier=True)
    _add_topic(g_big, "АудитБольшой", with_dossier=True)

    fail_set = {"Тайм1", "Тайм2", "Тайм3"}

    def fake_denom(theme, *a, **k):
        if theme in fail_set:
            raise TimeoutError("transient timeout")
        if theme == "АудитБольшой":
            raise dossier_incremental.Refused(
                "independent claim audit was not accepted (supported)",
                detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED,
            )
        return GOOD_BODY

    monkeypatch.setattr(dossier_incremental, "append", fake_denom)
    # 41 попытка (41 // 10 == 4), 3 non-quarantinable -> запись разрешена
    out_allow = nd.run_all([g_big], CFG, full=False, dry=False)
    assert out_allow.attempts == 41
    gk_big = graphs.quarantine_graph_key(g_big)
    tk_big = graphs.quarantine_topic_key(gk_big, "АудитБольшой")
    assert set(graphs.read_dossier_quarantine(data_root, now=now_box["t"])) == {tk_big}

    # Теперь 4 non-quarantinable из 41 попытки (4 >= 41 // 10) -> запись заблокирована
    charoite_paths.log_path(data_root, "dossier_quarantine").unlink()
    g_big2 = _make_graph(tmp_path / "denom2", theme="Ок01", with_dossier=True)
    for idx in range(2, 37):
        _add_topic(g_big2, f"Ок{idx:02d}", with_dossier=True)
    for idx in range(1, 5):
        _add_topic(g_big2, f"Тайм{idx}", with_dossier=True)
    _add_topic(g_big2, "АудитБольшой", with_dossier=True)
    fail_set.add("Тайм4")
    out_block = nd.run_all([g_big2], CFG, full=False, dry=False)
    assert out_block.attempts == 41
    assert graphs.read_dossier_quarantine(data_root, now=now_box["t"]) == {}


def test_presplit_large_multisource_batch_and_no_timeout_retry(tmp_path, monkeypatch, isolated_env):
    _, nd, _, _ = isolated_env
    monkeypatch.setattr(dossier_incremental, "source_relevance", lambda *a, **k: True)

    def run_batch(sub: str, *, body: str, src_texts: list[str], fail_timeout: bool = False) -> list[list[str]]:
        g = tmp_path / sub
        for d in ("Ядра", "Встречи", "Встречи-архив", CHAROITE.dossier_dir):
            (g / d).mkdir(parents=True, exist_ok=True)
        theme = "БольшаяПачка"
        (g / "Ядра" / f"{theme}.md").write_text(f"# {theme}\n", encoding="utf-8")
        (g / "Встречи" / "2026-08-01_1000.md").write_text(f"# В1\n[[Ядра/{theme}]]\n", encoding="utf-8")
        for idx, txt in enumerate(src_texts, 1):
            (g / "Встречи" / f"2026-08-0{idx + 1}_1000.md").write_text(txt, encoding="utf-8")
        dtext = dossier.render(theme, body, ["2026-08-01_1000", theme],
                               {theme: {"kind": "Ядра"}, "2026-08-01_1000": {"kind": "Встречи"}},
                               "old-fp", "2026-08-01", "")
        dtext = dossier.with_composition(dtext, ["2026-08-01_1000"])
        (g / CHAROITE.dossier_dir / f"{theme}.md").write_text(dtext, encoding="utf-8")

        seen: list[list[str]] = []

        def fake_append(_theme, _loaded, names, _files, _c):
            seen.append(list(names))
            if fail_timeout:
                raise TimeoutError("read timeout=300.0")
            return body

        monkeypatch.setattr(dossier_incremental, "append", fake_append)
        nd.run(g, CFG, full=False, dry=False, limit=None)
        return seen

    prefix = "# В\n[[Ядра/БольшаяПачка]]\n"
    # 1. Граница == BATCH_SPLIT_CHARS: идёт одним батч-вызовом
    d_eq_probe = dossier.render(
        "БольшаяПачка", GOOD_BODY, ["2026-08-01_1000", "БольшаяПачка"],
        {"БольшаяПачка": {"kind": "Ядра"}, "2026-08-01_1000": {"kind": "Встречи"}},
        "old-fp", "2026-08-01", "",
    )
    eq_body_len = len(dossier.DossierLoad("ok", d_eq_probe).parsed.body)
    rem = nd.BATCH_SPLIT_CHARS - eq_body_len
    s1_len = rem // 2
    s2_len = rem - s1_len
    seen_eq = run_batch(
        "eq",
        body=GOOD_BODY,
        src_texts=[prefix + "a" * (s1_len - len(prefix)), prefix + "b" * (s2_len - len(prefix))],
    )
    assert len(seen_eq) == 1 and len(seen_eq[0]) == 2

    # 2. Граница == BATCH_SPLIT_CHARS + 1 (при sum(sources) <= BATCH_SPLIT_CHARS за счёт тела досье): сразу sequential
    big_body = GOOD_BODY.replace(
        "Обслуживание контура идёт по графику.",
        "Обслуживание контура идёт по графику. " + ("х" * 5_000),
    )
    d_over_probe = dossier.render(
        "БольшаяПачка", big_body, ["2026-08-01_1000", "БольшаяПачка"],
        {"БольшаяПачка": {"kind": "Ядра"}, "2026-08-01_1000": {"kind": "Встречи"}},
        "old-fp", "2026-08-01", "",
    )
    over_body_len = len(dossier.DossierLoad("ok", d_over_probe).parsed.body)
    need_src = (nd.BATCH_SPLIT_CHARS + 1) - over_body_len
    h1 = need_src // 2
    h2 = need_src - h1
    assert h1 + h2 <= nd.BATCH_SPLIT_CHARS
    seen_over = run_batch(
        "over",
        body=big_body,
        src_texts=[prefix + "c" * (h1 - len(prefix)), prefix + "d" * (h2 - len(prefix))],
    )
    assert len(seen_over) == 2 and all(len(batch) == 1 for batch in seen_over)

    # 3. Один крупный источник (> BATCH_SPLIT_CHARS) не вызывает _append_sequential
    seq_calls = {"n": 0}
    orig_seq = nd._append_sequential

    def spy_seq(*a, **k):
        seq_calls["n"] += 1
        return orig_seq(*a, **k)

    monkeypatch.setattr(nd, "_append_sequential", spy_seq)
    seen_single = run_batch(
        "single",
        body=GOOD_BODY,
        src_texts=[prefix + "e" * (nd.BATCH_SPLIT_CHARS + 100)],
    )
    assert len(seen_single) == 1 and len(seen_single[0]) == 1 and seq_calls["n"] == 0

    # 4. Зрелое досье + мелкие источники (sum(sources) <= MIN_SPLIT_SOURCES_CHARS): не сплитится
    monkeypatch.setattr(nd, "BATCH_SPLIT_CHARS", 5_000)
    small_body = GOOD_BODY.replace(
        "Обслуживание контура идёт по графику.",
        "Обслуживание контура идёт по графику. " + ("у" * 4_000),
    )
    seq_calls["n"] = 0
    s_half = nd.MIN_SPLIT_SOURCES_CHARS // 2
    seen_small_src = run_batch(
        "small_src",
        body=small_body,
        src_texts=[prefix + "m" * (s_half - len(prefix)), prefix + "n" * (nd.MIN_SPLIT_SOURCES_CHARS - s_half - len(prefix))],
    )
    assert len(seen_small_src) == 1 and len(seen_small_src[0]) == 2 and seq_calls["n"] == 0

    # На 1 символ больше MIN_SPLIT_SOURCES_CHARS (4_001) при превышении BATCH_SPLIT_CHARS -> сплитится
    seen_over_min = run_batch(
        "over_min",
        body=small_body,
        src_texts=[prefix + "p" * (s_half - len(prefix)), prefix + "q" * (nd.MIN_SPLIT_SOURCES_CHARS + 1 - s_half - len(prefix))],
    )
    assert len(seen_over_min) == 2 and all(len(batch) == 1 for batch in seen_over_min) and seq_calls["n"] == 1
    monkeypatch.setattr(nd, "BATCH_SPLIT_CHARS", 24_000)

    # 5. Таймаут на батче <= BATCH_SPLIT_CHARS не запускает повтор через _append_sequential
    seq_calls["n"] = 0
    seen_to = run_batch(
        "timeout",
        body=GOOD_BODY,
        src_texts=[prefix + "f" * 200, prefix + "g" * 200],
        fail_timeout=True,
    )
    assert len(seen_to) == 1 and len(seen_to[0]) == 2 and seq_calls["n"] == 0


def test_sigterm_commits_completed_quarantine_failures_and_tracks_attempts(tmp_path, monkeypatch, isolated_env):
    """№1304: при SIGTERM (SystemExit(143)) завершённые отказы пишутся в карантин, а прерванная тема — нет."""
    data_root, nd, _mb, now_box = isolated_env
    g = tmp_path / "SigtermVault"
    for d in ("Ядра", "Встречи", CHAROITE.dossier_dir):
        (g / d).mkdir(parents=True, exist_ok=True)
    (g / "Встречи" / "2026-08-01_1000.md").write_text("# В1\n", encoding="utf-8")
    (g / "Встречи" / "2026-08-02_1000.md").write_text("# В2\n", encoding="utf-8")

    themes = ["ТемаА", "ТемаБ", "ТемаВ"]
    for idx, t in enumerate(themes):
        (g / "Ядра" / f"{t}.md").write_text(f"# {t}\n", encoding="utf-8")
        for m in ("2026-08-01_1000", "2026-08-02_1000"):
            p = g / "Встречи" / f"{m}.md"
            p.write_text(p.read_text(encoding="utf-8") + f"[[Ядра/{t}]]\n", encoding="utf-8")
        dtext = dossier.render(
            t, GOOD_BODY, ["2026-08-01_1000", t],
            {t: {"kind": "Ядра"}, "2026-08-01_1000": {"kind": "Встречи"}},
            "old-fp", f"2026-08-0{idx + 1}", "",
        )
        dtext = dossier.with_composition(dtext, ["2026-08-01_1000"])
        (g / CHAROITE.dossier_dir / f"{t}.md").write_text(dtext, encoding="utf-8")

    monkeypatch.setattr(dossier_incremental, "source_relevance", lambda *a, **k: True)

    def fail_then_sigterm(theme, *a, **k):
        if theme in ("ТемаА", "ТемаБ"):
            raise dossier_incremental.Refused(
                "independent claim audit was not accepted (supported)",
                detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED,
            )
        nd._terminate(15, None)

    monkeypatch.setattr(dossier_incremental, "append", fail_then_sigterm)

    # 1-й прерванный прогон: ТемаА и ТемаБ завершили отказы -> count=1, ТемаВ прервана -> не записана
    with pytest.raises(SystemExit) as ei1:
        nd.run_all([g], CFG, full=False, dry=False)
    assert ei1.value.code == 143
    gk = graphs.quarantine_graph_key(g)
    tk_a = graphs.quarantine_topic_key(gk, "ТемаА")
    tk_b = graphs.quarantine_topic_key(gk, "ТемаБ")
    tk_v = graphs.quarantine_topic_key(gk, "ТемаВ")
    q1 = graphs.read_dossier_quarantine(data_root, now=now_box["t"])
    assert q1[tk_a]["count"] == 1 and q1[tk_b]["count"] == 1 and tk_v not in q1

    # 2-й прерванный прогон: ТемаА и ТемаБ достигают count=2 (карантин), ТемаВ всё ещё не в карантине
    with pytest.raises(SystemExit) as ei2:
        nd.run_all([g], CFG, full=False, dry=False)
    assert ei2.value.code == 143
    q2 = graphs.read_dossier_quarantine(data_root, now=now_box["t"])
    assert q2[tk_a]["count"] == 2 and q2[tk_b]["count"] == 2 and tk_v not in q2
    assert graphs.active_dossier_quarantine_count(data_root, g, now=now_box["t"]) == 2

    # Не-SIGTERM исключения (SystemExit(1), RuntimeError) НЕ пишут failures
    g_crash = _make_graph(tmp_path / "CrashVault", theme="ТемаКрах", with_dossier=True)
    # Добавим вторую тему, на которой упадёт краш
    (g_crash / "Ядра" / "ТемаКрах2.md").write_text("# ТемаКрах2\n", encoding="utf-8")
    for m in ("2026-08-01_1000", "2026-08-02_1000"):
        p = g_crash / "Встречи" / f"{m}.md"
        p.write_text(p.read_text(encoding="utf-8") + "[[Ядра/ТемаКрах2]]\n", encoding="utf-8")
    d2 = dossier.with_composition(
        dossier.render(
            "ТемаКрах2", GOOD_BODY, ["2026-08-01_1000", "ТемаКрах2"],
            {"ТемаКрах2": {"kind": "Ядра"}, "2026-08-01_1000": {"kind": "Встречи"}},
            "old-fp", "2026-08-02", "",
        ),
        ["2026-08-01_1000"],
    )
    (g_crash / CHAROITE.dossier_dir / "ТемаКрах2.md").write_text(d2, encoding="utf-8")

    for crash_exc in (SystemExit(1), KeyboardInterrupt("unexpected interrupt")):
        def _fail_then_crash(theme, *a, _exc=crash_exc, **k):
            if theme == "ТемаКрах":
                raise dossier_incremental.Refused(
                    "independent claim audit was not accepted (supported)",
                    detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED,
                )
            raise _exc

        monkeypatch.setattr(dossier_incremental, "append", _fail_then_crash)
        with pytest.raises(type(crash_exc)):
            nd.run_all([g_crash], CFG, full=False, dry=False)
        gk_c = graphs.quarantine_graph_key(g_crash)
        tk_c = graphs.quarantine_topic_key(gk_c, "ТемаКрах")
        assert tk_c not in graphs.read_dossier_quarantine(data_root, now=now_box["t"])


@pytest.mark.parametrize("completed_attempts,expected_saved,after_write", [
    (39, False, False), (40, True, False), (39, True, True),
])
def test_sigterm_respects_incremental_attempts_denominator_and_mass_refusal_gate(
    tmp_path, monkeypatch, isolated_env, completed_attempts, expected_saved, after_write,
):
    """№1304: точные границы знаменателя is_mass_refusal при SIGTERM: 39/3 блокирует, 40/3 сохраняет."""
    data_root, nd, _mb, now_box = isolated_env
    g = tmp_path / f"DenomVault_{completed_attempts}"
    for d in ("Ядра", "Встречи", CHAROITE.dossier_dir):
        (g / d).mkdir(parents=True, exist_ok=True)
    (g / "Встречи" / "2026-08-01_1000.md").write_text("# В1\n", encoding="utf-8")
    (g / "Встречи" / "2026-08-02_1000.md").write_text("# В2\n", encoding="utf-8")

    # completed_attempts тем (N-4 успехов + 3 не-карантинных TimeoutError + 1 карантинный отказ)
    # и SIGTERM на следующей теме:
    # - 39/3 -> max(3, 39 // 10) == 3 -> is_mass_refusal(39, 3) == True (запись заблокирована)
    # - 40/3 -> max(3, 40 // 10) == 4 -> is_mass_refusal(40, 3) == False (запись сохранена)
    total_topics = completed_attempts + 1
    for idx in range(total_topics):
        t = f"Т{idx + 1:02d}"
        (g / "Ядра" / f"{t}.md").write_text(f"# {t}\n", encoding="utf-8")
        for m in ("2026-08-01_1000", "2026-08-02_1000"):
            p = g / "Встречи" / f"{m}.md"
            p.write_text(p.read_text(encoding="utf-8") + f"[[Ядра/{t}]]\n", encoding="utf-8")
        dtext = dossier.with_composition(
            dossier.render(
                t, GOOD_BODY, ["2026-08-01_1000", t],
                {t: {"kind": "Ядра"}, "2026-08-01_1000": {"kind": "Встречи"}},
                "old-fp", f"2026-07-{(idx % 28) + 1:02d}", "",
            ),
            ["2026-08-01_1000"],
        )
        (g / CHAROITE.dossier_dir / f"{t}.md").write_text(dtext, encoding="utf-8")

    monkeypatch.setattr(dossier_incremental, "source_relevance", lambda *a, **k: True)
    ok_count = completed_attempts - 4
    step = {"n": 0}
    quarantined_theme = {"name": ""}

    def drive_then_sigterm(theme, *a, **k):
        step["n"] += 1
        if step["n"] <= ok_count:
            return GOOD_BODY
        if step["n"] <= ok_count + 3:
            raise TimeoutError("transient timeout")
        if step["n"] == completed_attempts:
            quarantined_theme["name"] = theme
            raise dossier_incremental.Refused(
                "independent claim audit was not accepted (supported)",
                detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED,
            )
        if after_write:
            return GOOD_BODY
        nd._terminate(15, None)

    if after_write:
        def interrupt_success(message, *args, **kwargs):
            if step["n"] == total_topics and "✓" in message:
                nd._terminate(15, None)

        monkeypatch.setattr(nd, "print", interrupt_success, raising=False)
    monkeypatch.setattr(dossier_incremental, "append", drive_then_sigterm)
    with pytest.raises(SystemExit) as ei:
        nd.run_all([g], CFG, full=False, dry=False)
    assert ei.value.code == 143
    gk = graphs.quarantine_graph_key(g)
    tk_q = graphs.quarantine_topic_key(gk, quarantined_theme["name"])
    saved = graphs.read_dossier_quarantine(data_root, now=now_box["t"])
    assert (tk_q in saved) is expected_saved
    if expected_saved:
        assert saved[tk_q]["count"] == 1


def test_nightly_large_oversized_topic_rebuilds_once_and_holds_next_night(tmp_path, monkeypatch, isolated_env):
    """№1303 сквозной тест nightly_dossier.run(): ядро 24 КБ + встреча 36 КБ + 13 встреч 6 КБ -> 1 rebuild, далее hold."""
    _data_root, nd, _mb, _now_box = isolated_env
    g = tmp_path / "LargeTopicVault"
    theme = "КрупныйКонтур"
    for d in ("Ядра", "Встречи", CHAROITE.dossier_dir):
        (g / d).mkdir(parents=True, exist_ok=True)
    (g / "Ядра" / f"{theme}.md").write_text(f"# {theme}\n" + ("описание контура " * 1400), encoding="utf-8")
    huge_meeting = "подробный текст стенограммы " * 1400  # ~39 КБ > PROMPT_CHARS
    normal_meeting = "заметки по встрече " * 310  # ~6 КБ
    (g / "Встречи" / "2026-08-19_1000.md").write_text(
        f"# Встреча 19\n[[Ядра/{theme}]]\n{huge_meeting}\n", encoding="utf-8")
    for day in range(6, 19):
        (g / "Встречи" / f"2026-08-{day:02d}_1000.md").write_text(
            f"# Встреча {day}\n[[Ядра/{theme}]]\n{normal_meeting}\n", encoding="utf-8")
    # Имитируем испорченное досье с пустым составом (после бага break+full)
    stale = dossier.with_composition(
        dossier.render(theme, GOOD_BODY, [theme], {theme: {"kind": "Ядра"}}, "old-fp", "2026-08-01", ""),
        [],
    )
    dpath = g / CHAROITE.dossier_dir / f"{theme}.md"
    dpath.write_text(stale, encoding="utf-8")

    gen_calls = {"n": 0}

    def fake_gen(*a, **k):
        gen_calls["n"] += 1
        return GOOD_BODY

    monkeypatch.setattr(nd, "generate", fake_gen)
    r1 = nd.run(g, CFG, full=False, dry=False, limit=None)
    assert r1["собрано"] == 1 and r1["отказы"] == 0 and gen_calls["n"] == 1
    comp1 = dossier.composition(dpath.read_text(encoding="utf-8"), schema=CHAROITE)
    assert comp1 is not None and len(comp1) >= 3 and "2026-08-18_1000" in comp1 and "2026-08-19_1000" not in comp1

    before_bytes = dpath.read_bytes()
    r2 = nd.run(g, CFG, full=False, dry=False, limit=None)
    assert r2["собрано"] == 0 and r2["пропущено"] == 1 and r2["отказы"] == 0 and gen_calls["n"] == 1
    assert dpath.read_bytes() == before_bytes


@pytest.mark.parametrize("empty", [False, True])
def test_new_dossier_waits_for_meeting_coverage(tmp_path, monkeypatch, isolated_env, empty):
    _, nd, _, _ = isolated_env
    graph = _make_graph(tmp_path, theme="Контур", with_dossier=False)
    path = graph / CHAROITE.dossier_dir / "Контур.md"
    if empty:
        path.write_bytes(b" ")
    monkeypatch.setattr(dossier, "MAX_SOURCES", 1)
    monkeypatch.setattr(nd, "generate", lambda *a, **kw: pytest.fail("unexpected generation"))
    run = nd.run_all([graph], CFG, full=False, dry=False)
    assert run.attempts == 0 and run.graphs[0].skipped == 1
    assert (path.read_bytes() if path.exists() else None) == (b" " if empty else None)
    monkeypatch.setattr(nd, "generate", lambda *a, **kw: GOOD_BODY)
    assert nd.run_all([graph], CFG, full=True, dry=False).graphs[0].built == 1


def test_record_plan_rebuild_no_coverage_names_gone_meetings(tmp_path, monkeypatch, capsys, isolated_env):
    """№1303: при gone + rebuild_no_coverage отчёт hold обязан называть ушедшие встречи."""
    _data_root, nd, _mb, _now_box = isolated_env
    g = _make_graph(tmp_path / "GoneNoCov", theme="УшедшаяТема", with_dossier=True)
    dpath = g / CHAROITE.dossier_dir / "УшедшаяТема.md"
    gone_name = "2026-07-01_0900"
    dpath.write_text(
        dossier.with_composition(dpath.read_text(encoding="utf-8"), ["2026-08-01_1000", gone_name]),
        encoding="utf-8",
    )
    core_meta = {"kind": "Ядра", "text": (g / "Ядра" / "УшедшаяТема.md").read_text(encoding="utf-8")}
    core_only = f"### [[УшедшаяТема]] (Ядра)\n{dossier.source_text(core_meta)}\n"
    monkeypatch.setattr(dossier, "PROMPT_CHARS", len(core_only))

    before = dpath.read_bytes()
    r = nd.run(g, CFG, full=False, dry=False, limit=None)
    out = capsys.readouterr().out
    assert r["собрано"] == 0 and r["пропущено"] == 1 and r["отказы"] == 0
    assert dpath.read_bytes() == before
    assert "пересборка не вместит ни одной встречи в бюджет" in out
    assert gone_name in out


def test_night_keeps_dossier_when_new_meeting_displaces_old(tmp_path, monkeypatch, capsys, isolated_env):
    _, nd, _, _ = isolated_env
    theme = "Контур"
    graph = _make_graph(tmp_path / "Partial", theme=theme)
    path = graph / CHAROITE.dossier_dir / f"{theme}.md"
    old, new, gone = "2026-08-01_1000", "2026-08-02_1000", "2026-07-01_0900"
    path.write_text(dossier.with_composition(path.read_text(encoding="utf-8"), [old, gone]), encoding="utf-8")
    before = path.read_bytes()
    (graph / "Встречи" / f"{new}.md").write_text(f"[[Ядра/{theme}]]\n", encoding="utf-8")
    snap = dossier.scan_snapshot(graph, schema=CHAROITE)
    members = dossier.clusters(snap.files, snap.backlinks, schema=CHAROITE)[theme]
    budget = sum(len(dossier._prompt_block(n, snap.files[n], schema=CHAROITE)) for n in (theme, new))
    monkeypatch.setattr(dossier, "PROMPT_CHARS", budget)
    assert dossier.prompt_members(members, snap.files, schema=CHAROITE) == [theme, new]
    result = nd.run(graph, CFG, full=False, dry=False, limit=None)
    assert result["собрано"] == 0 and result["пропущено"] == 1 and result["отказы"] == 0
    assert path.read_bytes() == before
    output = capsys.readouterr().out
    assert "не помещаются ранее учтённые встречи" in output and gone in output
