"""`dossier.plan`: судьба тела досье по составу встреч, а не по отпечатку (№843)."""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
from charoite_graph import dossier, frontmatter  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402

THEME = "Настройка доступа"
OLD, NEW = "2026-07-22_1000", "2026-07-24_1100"
BODY = ("## Сейчас\n- токен получен\n## Как пришли\n- первая попытка\n## Решено\n—\n"
        "## Открыто\n- 403\n## Кто в теме\n- Пётр\n")


def _graph(tmp: pathlib.Path, *, new_meeting: bool = True) -> pathlib.Path:
    g = tmp / "Граф"
    for d in ("Ядра", "Встречи", "Люди"):
        (g / d).mkdir(parents=True)
    (g / "Ядра" / f"{THEME}.md").write_text(
        f"# {THEME}\n## Хроника\n- [[Встречи/{OLD}]]\n", encoding="utf-8")
    (g / "Встречи" / f"{OLD}.md").write_text(f"Обсуждали [[Ядра/{THEME}]], [[Люди/Пётр]].\n",
                                             encoding="utf-8")
    if new_meeting:
        (g / "Встречи" / f"{NEW}.md").write_text(f"Продолжение [[Ядра/{THEME}]].\n", encoding="utf-8")
    (g / "Люди" / "Пётр.md").write_text(f"Ведёт [[Ядра/{THEME}]].\n", encoding="utf-8")
    return g


def _dossier(snap: dossier.GraphSnapshot, members: list[str], body: str = BODY) -> str:
    return dossier.render(THEME, body, members, snap.files, "fp", "2026-07-23")


def _plan(text: str | None, members: list[str], snap: dossier.GraphSnapshot, **kw) -> dossier.Plan:
    loaded = dossier.DossierLoad("missing") if text is None else dossier.DossierLoad("ok", text)
    kw.setdefault("on_disk", False)
    return dossier.plan(loaded, members, snap, schema=CHAROITE, **kw)


@pytest.fixture
def world(tmp_path):
    snap = dossier.scan_snapshot(_graph(tmp_path), schema=CHAROITE)
    built = [THEME, OLD, "Пётр"]
    return snap, built, built + [NEW]


def test_scan_keeps_its_two_values(tmp_path):
    g = _graph(tmp_path)
    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    assert dossier.scan(g, schema=CHAROITE) == (snap.files, snap.backlinks)


def test_composition_reads_meetings_of_sources_without_the_field(world):
    snap, built, _ = world
    assert dossier.composition(_dossier(snap, built), schema=CHAROITE) == [OLD]


def test_composition_field_wins_over_sources(world):
    snap, built, _ = world
    text = dossier.with_composition(_dossier(snap, built), [NEW, OLD])
    assert dossier.composition(text, schema=CHAROITE) == [OLD, NEW]
    assert frontmatter.list_field(text, dossier.COMPOSITION_FIELD) == [OLD, NEW]
    # пустой состав — не «нет поля»: Источники его не подменяют
    empty = dossier.with_composition(text, [])
    assert dossier.composition(empty, schema=CHAROITE) == []


def test_manual_dossier_has_no_composition():
    assert dossier.composition("# Досье руками\n## Сейчас\n- факт\n", schema=CHAROITE) is None


def test_missing_file_is_rebuilt(world):
    snap, _, members = world
    assert _plan(None, members, snap) == dossier.Plan("rebuild", "new")


def test_unreadable_file_is_held(world):
    snap, _, members = world
    loaded = dossier.DossierLoad("unreadable")
    assert dossier.plan(loaded, members, snap, schema=CHAROITE, on_disk=False).action == "hold"


def test_same_meetings_skip_even_if_other_members_changed(world):
    """Общий узел переписал описание или в тему пришло ядро — встреч не прибавилось:
    тело не трогаем (отпечаток с mtime пересобирал 68 % тем, №842)."""
    snap, built, _ = world
    text = _dossier(snap, built)
    assert _plan(text, built + ["Ещё ядро"], snap) == dossier.Plan("skip", "same")


def test_new_meeting_is_added(world):
    snap, built, members = world
    assert _plan(_dossier(snap, built), members, snap) == dossier.Plan("add", "appendable", (NEW,))


def test_new_meeting_is_added_under_revision(world):
    snap, built, members = world
    text = dossier.with_revision(_dossier(snap, built), "2026-07-23")
    assert _plan(text, members, snap).action == "add"


def test_unversioned_rejection_is_reassessed(world):
    snap, built, members = world
    text = frontmatter.set_list_field(_dossier(snap, built), dossier.REJECTED_FIELD, [NEW])
    assert _plan(text, members, snap) == dossier.Plan("add", "appendable", (NEW,))


def test_unchanged_versioned_rejection_is_not_new_again(world):
    snap, built, members = world
    text = frontmatter.set_list_field(_dossier(snap, built), dossier.REJECTED_FIELD, [NEW])
    version = dossier.rejection_version(text, NEW, snap.files[NEW])
    text = frontmatter.set_list_field(text, dossier.REJECTION_VERSIONS_FIELD, [f"{version}:{NEW}"])
    assert _plan(text, members, snap) == dossier.Plan("skip", "same")


@pytest.mark.parametrize("held,action", [(False, "rebuild"), (True, "hold")])
def test_gone_meeting(world, held, action):
    snap, _, members = world
    text = _dossier(snap, members)
    if held:
        text = dossier.with_revision(text, "2026-07-23")
    snap.files[NEW]["path"].unlink()
    # снимок ещё помнит файл: уход видит только сверка по диску
    assert _plan(text, members, snap).action == "skip"
    p = _plan(text, members, snap, on_disk=True)
    assert (p.action, p.reason, p.gone) == (action, "gone", (NEW,))


def test_meeting_turned_redirect_is_not_gone(tmp_path):
    """Встреча, ставшая заглушкой слияния, живёт под каноном (n843-in3 I4)."""
    g = _graph(tmp_path)
    (g / "Встречи" / "Старое имя.md").write_text(f"# Старое имя → [[Встречи/{OLD}]]\n", encoding="utf-8")
    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    assert snap.redirects == {"Старое имя": OLD}
    text = dossier.with_composition(_dossier(snap, [THEME, OLD]), ["Старое имя"])
    assert _plan(text, [THEME, OLD], snap) == dossier.Plan("skip", "same")


def test_other_kinds_leaving_is_not_gone(world):
    snap, built, _ = world
    text = _dossier(snap, built)
    del snap.files["Пётр"]
    assert _plan(text, [THEME, OLD], snap).action == "skip"


@pytest.mark.parametrize("held,action", [(False, "rebuild"), (True, "skip")])
def test_force_rebuilds_only_unheld(world, held, action):
    snap, built, _ = world
    text = _dossier(snap, built)
    if held:
        text = dossier.with_revision(text, "2026-07-23")
    assert _plan(text, built, snap, force=True).action == action


def test_force_spares_labeled_body(world):
    snap, built, _ = world
    text = _dossier(snap, built, BODY.replace("- Пётр", "- Собеседник 3 предложил план"))
    assert dossier.labeled_body(text)
    assert _plan(text, built, snap, force=True).action == "skip"


@pytest.mark.parametrize("held,action", [(False, "rebuild"), (True, "hold")])
def test_labeled_body_with_new_meeting(world, held, action):
    """Метку дописыванием не снять: тело собирается заново (n843-in3 I1)."""
    snap, built, members = world
    text = _dossier(snap, built, BODY.replace("- Пётр", "- Собеседник 3 предложил план"))
    if held:
        text = dossier.with_revision(text, "2026-07-23")
    assert _plan(text, members, snap).action == action


@pytest.mark.parametrize("held,action", [(False, "rebuild"), (True, "hold")])
def test_grown_body(world, held, action):
    snap, built, members = world
    big = BODY.replace("- 403", "- 403 " + "х" * dossier.GROW_LIMIT)
    text = _dossier(snap, built, big)
    if held:
        text = dossier.with_revision(text, "2026-07-23")
    p = _plan(text, members, snap)
    assert (p.action, p.reason) == (action, "grown")


@pytest.mark.parametrize("held", [False, True])
def test_manual_dossier_without_sources_is_held(world, held):
    """Досье без «Источников» собрано руками: писать в него ночь не вправе."""
    snap, _, members = world
    text = "---\nтип: досье\n---\n## Сейчас\n- факт\n"
    if held:
        text = dossier.with_revision(text, "2026-07-23")
    assert _plan(text, members, snap) == dossier.Plan("hold", "no_composition")


def test_empty_file_is_rebuilt(world):
    snap, _, members = world
    assert _plan(" \n", members, snap) == dossier.Plan("rebuild", "new")


def test_body_without_now_heading_is_held(world):
    """Автор переименовал «## Сейчас» — тело не разобрано, дописывать некуда (out1 Sonnet I3)."""
    snap, built, members = world
    text = dossier.with_composition(_dossier(snap, built), [OLD]).replace("## Сейчас", "## Сегодня")
    assert _plan(text, members, snap) == dossier.Plan("hold", "unparsed", (NEW,))


def test_composition_survives_bom(world):
    """BOM перед шапкой: поле видно и читается — иначе все встречи «новые» (out1 Sonnet I1)."""
    snap, built, members = world
    text = dossier.with_composition("\ufeff" + _dossier(snap, built), [OLD])
    assert text.startswith("\ufeff---")
    assert dossier.composition(text, schema=CHAROITE) == [OLD]
    assert _plan(text, members, snap) == dossier.Plan("add", "appendable", (NEW,))


@pytest.mark.parametrize("value", ["", "~", "null"])
def test_composition_without_value_is_unreadable(world, value):
    snap, built, members = world
    text = _dossier(snap, built).replace("tags:", f"{dossier.COMPOSITION_FIELD}: {value}\ntags:", 1)
    assert frontmatter.has_field(text, dossier.COMPOSITION_FIELD)
    assert dossier.composition(text, schema=CHAROITE) is None
    assert _plan(text, members, snap) == dossier.Plan("hold", "no_composition")


def test_block_list_composition(world):
    snap, built, members = world
    text = _dossier(snap, built).replace("tags:", f"{dossier.COMPOSITION_FIELD}:\n  - {OLD}\ntags:", 1)
    assert dossier.composition(text, schema=CHAROITE) == [OLD]
    assert _plan(text, members, snap).action == "add"


@pytest.mark.parametrize("held,action", [(False, "rebuild"), (True, "hold")])
def test_damaged_file_is_never_appended(world, held, action):
    """Тело с U+FFFD: дописка вернула бы знаки замены в файл (out1 Haiku C1)."""
    snap, built, members = world
    text = _dossier(snap, built, BODY.replace("первая", "перв\ufffdя"))
    if held:
        text = dossier.with_revision(text, "2026-07-23")
    p = dossier.plan(dossier.DossierLoad("damaged", text), members, snap, schema=CHAROITE, on_disk=False)
    assert (p.action, p.reason) == (action, "damaged")
    same = dossier.plan(dossier.DossierLoad("damaged", text), built, snap, schema=CHAROITE, on_disk=False)
    assert same.action == "skip"


def test_meeting_missing_from_snapshot_is_gone(tmp_path):
    snap = dossier.scan_snapshot(_graph(tmp_path, new_meeting=False), schema=CHAROITE)
    text = dossier.with_composition(_dossier(snap, [THEME, OLD]), [OLD, NEW])
    p = _plan(text, [THEME, OLD], snap)
    assert (p.action, p.reason, p.gone) == ("rebuild", "gone", (NEW,))


@pytest.mark.parametrize("held,action", [(False, "rebuild"), (True, "hold")])
def test_meeting_that_left_the_theme_is_gone(tmp_path, held, action):
    """Встреча сама больше не ссылается на ядро — файл жив, но тело её пересказывать
    не вправе (out1 Haiku I2)."""
    g = _graph(tmp_path)
    (g / "Встречи" / f"{NEW}.md").write_text("Продолжение без ссылки.\n", encoding="utf-8")
    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    text = dossier.with_composition(_dossier(snap, [THEME, OLD, "Пётр"]), [OLD, NEW])
    if held:
        text = dossier.with_revision(text, "2026-07-23")
    p = _plan(text, [THEME, OLD, "Пётр"], snap)
    assert (p.action, p.gone) == (action, (NEW,))


def test_fork_stub_is_not_gone(tmp_path):
    """Заглушка-развилка без одной цели — не уход (out1 Haiku I1)."""
    g = _graph(tmp_path)
    (g / "Встречи" / "Старое имя.md").write_text(
        f"# Старое имя → [[Встречи/{OLD}]] · [[Встречи/{NEW}]]\n", encoding="utf-8")
    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    assert "Старое имя" in snap.stubs and "Старое имя" not in snap.redirects
    text = dossier.with_composition(_dossier(snap, [THEME, OLD]), [OLD, "Старое имя"])
    assert _plan(text, [THEME, OLD], snap) == dossier.Plan("skip", "same")


def test_stub_ring_does_not_hang(tmp_path):
    g = _graph(tmp_path)
    (g / "Встречи" / "A.md").write_text("# A → [[Встречи/B]]\n", encoding="utf-8")
    (g / "Встречи" / "B.md").write_text("# B → [[Встречи/A]]\n", encoding="utf-8")
    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    assert {"A", "B"} <= snap.stubs
    text = dossier.with_composition(_dossier(snap, [THEME, OLD]), [OLD, "A"])
    assert _plan(text, [THEME, OLD], snap) == dossier.Plan("skip", "same")


def test_rejected_through_stub_stays_rejected(tmp_path):
    g = _graph(tmp_path)
    (g / "Встречи" / "Старое имя.md").write_text(f"# Старое имя → [[Встречи/{NEW}]]\n", encoding="utf-8")
    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    text = frontmatter.set_list_field(_dossier(snap, [THEME, OLD]), dossier.REJECTED_FIELD, ["Старое имя"])
    version = dossier.rejection_version(text, NEW, snap.files[NEW])
    text = frontmatter.set_list_field(text, dossier.REJECTION_VERSIONS_FIELD, [f"{version}:{NEW}"])
    assert _plan(text, [THEME, OLD, NEW], snap) == dossier.Plan("skip", "same")


def test_gone_wins_over_force(tmp_path):
    snap = dossier.scan_snapshot(_graph(tmp_path, new_meeting=False), schema=CHAROITE)
    text = dossier.with_revision(dossier.with_composition(_dossier(snap, [THEME, OLD]), [OLD, NEW]), "2026-07-23")
    assert _plan(text, [THEME, OLD], snap, force=True).action == "hold"


def test_grow_limit_counts_each_new_meeting(tmp_path):
    g = _graph(tmp_path)
    third = "2026-07-25_0900"
    (g / "Встречи" / f"{third}.md").write_text(f"Третья [[Ядра/{THEME}]].\n", encoding="utf-8")
    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    built = [THEME, OLD, "Пётр"]
    base = len(dossier.split_dossier(_dossier(snap, built))[1])
    pad = dossier.GROW_LIMIT - dossier.ADD_CHARS - base
    text = _dossier(snap, built, BODY.replace("- 403", "- 403" + "х" * pad))
    assert len(dossier.split_dossier(text)[1]) + dossier.ADD_CHARS == dossier.GROW_LIMIT
    assert _plan(text, built + [NEW], snap).action == "add"
    assert _plan(text, built + [NEW, third], snap).reason == "grown"
    over = _dossier(snap, built, BODY.replace("- 403", "- 403" + "х" * (pad + 1)))
    assert _plan(over, built + [NEW], snap).reason == "grown"


def test_has_field_and_set_list_field_keep_crlf():
    text = "---\r\nтип: досье\r\n---\r\nтело\r\n"
    out = frontmatter.set_list_field(text, dossier.COMPOSITION_FIELD, ["a", "b"])
    assert "\r\nсостав: [\"a\", \"b\"]\r\n" in out
    assert frontmatter.has_field(out, dossier.COMPOSITION_FIELD)
    assert frontmatter.list_field(out, dossier.COMPOSITION_FIELD) == ["a", "b"]


@pytest.mark.parametrize("stub", [
    "# Старое имя\n\nДубль. Смерджен в канон.\n",                       # заглушка без цели
    f"# Старое имя → [[Встречи/{OLD}]] · [[Встречи/{NEW}]]\n",           # развилка, цели забыты
])
def test_stub_is_never_gone(tmp_path, stub):
    """Цели заглушки не судим: заглушка в составе — не уход (out3 C1)."""
    g = _graph(tmp_path)
    (g / "Встречи" / "Старое имя.md").write_text(stub, encoding="utf-8")
    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    assert "Старое имя" in snap.stubs and "Старое имя" not in snap.files
    text = dossier.with_composition(_dossier(snap, [THEME, OLD]), [OLD, "Старое имя"])
    snap.files[NEW]["path"].unlink()
    snap.files[OLD]["path"].unlink()        # обе цели развилки забыты
    p = _plan(text, [THEME, OLD], snap, on_disk=True)
    assert p.gone == (OLD,), p


def test_deleted_stub_leaves_with_the_next_snapshot(tmp_path):
    """Под замком удалённая заглушка — skip, следующий снимок видит уход (out5 Haiku C1)."""
    g = _graph(tmp_path)
    stub = g / "Встречи" / "Старое имя.md"
    stub.write_text("# Старое имя\n\nДубль. Смерджен в канон.\n", encoding="utf-8")
    before = dossier.scan_snapshot(g, schema=CHAROITE)
    assert "Старое имя" in before.stubs and "Старое имя" not in before.files
    text = dossier.with_composition(_dossier(before, [THEME, OLD]), [OLD, "Старое имя"])
    stub.unlink()
    assert _plan(text, [THEME, OLD], before, on_disk=True) == dossier.Plan("skip", "same")
    after = dossier.scan_snapshot(g, schema=CHAROITE)
    assert "Старое имя" not in after.stubs
    p = _plan(text, [THEME, OLD], after)
    assert (p.action, p.gone) == ("rebuild", ("Старое имя",))


def test_deleted_node_of_any_kind_in_composition_is_gone(world):
    """Имя без файла и без заглушки — уход любого вида (out5 Haiku M1)."""
    snap, built, members = world
    text = dossier.with_composition(_dossier(snap, built), [OLD, "Пётр"])
    del snap.files["Пётр"]
    assert _plan(text, members, snap).gone == ("Пётр",)


def test_revision_with_comment_holds(world):
    snap, _, members = world
    text = dossier.with_revision(_dossier(snap, members), "2026-07-23")
    text = text.replace('"2026-07-23"', '"2026-07-23" # проверил')
    snap.files[NEW]["path"].unlink()
    assert _plan(text, members, snap, on_disk=True).action == "hold"


def test_stub_pointing_to_a_fork_is_not_gone(tmp_path):
    """A → B, B — развилка: цепочка кончается на заглушке, не уход (out3 I1)."""
    g = _graph(tmp_path)
    (g / "Встречи" / "A.md").write_text("# A → [[Встречи/B]]\n", encoding="utf-8")
    (g / "Встречи" / "B.md").write_text(f"# B → [[Встречи/{OLD}]] · [[Встречи/{NEW}]]\n", encoding="utf-8")
    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    text = dossier.with_composition(_dossier(snap, [THEME, OLD, NEW]), [OLD, NEW, "A"])
    assert _plan(text, [THEME, OLD, NEW], snap) == dossier.Plan("skip", "same")


def test_live_file_named_like_a_stub_can_be_gone(tmp_path):
    """Имя занято и заглушкой, и живым файлом: судит живой файл (out2 Haiku I1)."""
    g = _graph(tmp_path)
    (g / "Люди" / f"{NEW}.md").write_text(f"# {NEW} → [[Встречи/{OLD}]]\n", encoding="utf-8")
    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    assert NEW in snap.stubs and NEW in snap.files
    text = _dossier(snap, [THEME, OLD, NEW])
    snap.files[NEW]["path"].unlink()
    p = _plan(text, [THEME, OLD, NEW], snap, on_disk=True)
    assert (p.action, p.gone) == ("rebuild", (NEW,))


@pytest.mark.parametrize("value", ["# потом", "Null", "NULL"])
def test_composition_comment_or_null_is_unreadable(world, value):
    snap, built, members = world
    text = dossier.with_revision(_dossier(snap, built), "2026-07-23")
    text = text.replace("tags:", f"{dossier.COMPOSITION_FIELD}: {value}\ntags:", 1)
    assert _plan(text, members, snap) == dossier.Plan("hold", "no_composition")


def test_unparsed_hold_names_the_gone_meeting(tmp_path):
    """hold тела без «## Сейчас» всё равно называет забытое (out2 Haiku C3)."""
    snap = dossier.scan_snapshot(_graph(tmp_path, new_meeting=False), schema=CHAROITE)
    text = dossier.with_composition(_dossier(snap, [THEME, OLD]), [OLD, NEW]).replace("## Сейчас", "## Сегодня")
    p = _plan(text, [THEME, OLD], snap)
    assert (p.action, p.reason, p.gone) == ("hold", "unparsed", (NEW,))


def test_bom_only_file_is_rebuilt(world):
    snap, _, members = world
    assert _plan("\ufeff\n", members, snap) == dossier.Plan("rebuild", "new")


def test_composition_of_other_kind_leaving_is_not_gone(world):
    """В составе узел не встреча, и его нет в теме — не уход."""
    snap, built, _ = world
    text = dossier.with_composition(_dossier(snap, built), [OLD, "Пётр"])
    assert _plan(text, [THEME, OLD], snap) == dossier.Plan("skip", "same")


@pytest.mark.parametrize("value", ["[ ]", "[] # потом"])
def test_empty_composition_with_spaces_or_comment_is_empty(world, value):
    snap, built, members = world
    text = _dossier(snap, built).replace("tags:", f"{dossier.COMPOSITION_FIELD}: {value}\ntags:", 1)
    assert dossier.composition(text, schema=CHAROITE) == []


def test_single_arrow_stub_is_judged_by_its_canon(tmp_path):
    """Одиночная стрелка: судится канон — забыт канон, ушла встреча (out4 Haiku I1)."""
    g = _graph(tmp_path)
    (g / "Встречи" / "Старое имя.md").write_text(f"# Старое имя → [[Встречи/{NEW}]]\n", encoding="utf-8")
    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    assert snap.redirects["Старое имя"] == NEW
    text = dossier.with_composition(_dossier(snap, [THEME, OLD, NEW]), [OLD, "Старое имя"])
    assert _plan(text, [THEME, OLD, NEW], snap, on_disk=True) == dossier.Plan("skip", "same")
    snap.files[NEW]["path"].unlink()
    p = _plan(text, [THEME, OLD, NEW], snap, on_disk=True)
    assert (p.action, p.gone) == ("rebuild", (NEW,))


def test_large_core_and_oversized_meeting_do_not_starve_or_loop_rebuild(tmp_path):
    """№1303: крупное ядро режется по SRC_CHARS, встречи идут целиком (PR #909),
    переполняющая встреча пропускается (continue), а повторный grown без прогресса уходит в hold."""
    g = tmp_path / "Граф"
    for d in ("Ядра", "Встречи"):
        (g / d).mkdir(parents=True)
    big_core = f"# {THEME}\n" + ("описание контура и регламента " * 800)  # ~24 КБ
    (g / "Ядра" / f"{THEME}.md").write_text(big_core, encoding="utf-8")
    # Новейшая встреча > PROMPT_CHARS (35 КБ) + 13 встреч по 6 КБ (вмещаются 3–4 полных встречи)
    huge_meeting = "длинная стенограмма встречи " * 1300  # ~36 КБ > PROMPT_CHARS
    normal_meeting = "заметки по встрече " * 310 + "TAIL_MARKER"  # ~6 КБ
    assert len(huge_meeting) > dossier.PROMPT_CHARS
    (g / "Встречи" / "2026-08-19_1000.md").write_text(
        f"# Встреча 19\n[[Ядра/{THEME}]]\n{huge_meeting}\n", encoding="utf-8")
    for day in range(6, 19):
        (g / "Встречи" / f"2026-08-{day:02d}_1000.md").write_text(
            f"# Встреча {day}\n[[Ядра/{THEME}]]\n{normal_meeting}\n", encoding="utf-8")

    snap = dossier.scan_snapshot(g, schema=CHAROITE)
    members = dossier.clusters(snap.files, snap.backlinks, schema=CHAROITE)[THEME]
    supplied = dossier.prompt_members(members, snap.files, schema=CHAROITE)
    supplied_meetings = [n for n in supplied if CHAROITE.is_meeting_folder(snap.files[n]["kind"])]
    assert THEME in supplied
    assert "2026-08-19_1000" not in supplied_meetings  # > PROMPT_CHARS не штампуется
    assert len(supplied_meetings) >= 3 and "2026-08-18_1000" in supplied_meetings
    prompt = dossier.build_prompt(THEME, supplied, snap.files, schema=CHAROITE)
    assert "TAIL_MARKER" in prompt  # встречи в rebuild идут целиком (PR #909)

    # 1. Испорченное досье с пустым составом (после бага break+full) пересобирается 1 раз
    stale = dossier.with_composition(_dossier(snap, [THEME]), [])
    p1 = _plan(stale, members, snap)
    assert p1.action == "rebuild" and p1.reason == "grown"

    # 2. После rebuild (10 неучтённых встреч -> 10*1300 > GROW_LIMIT): прогресса нет -> hold(rebuild_stalled)
    rebuilt = dossier.with_composition(_dossier(snap, supplied), supplied_meetings)
    p2 = _plan(rebuilt, members, snap)
    assert p2.action == "hold" and p2.reason == "rebuild_stalled" and len(p2.new) == 14 - len(supplied_meetings)

    # 2b. Отклонённая встреча внутри covered не считается прогрессом для grown
    rej_meeting = supplied_meetings[-1]
    rebuilt_minus = dossier.with_composition(_dossier(snap, supplied), supplied_meetings[:-1])
    rebuilt_rej = frontmatter.set_list_field(rebuilt_minus, dossier.REJECTED_FIELD, [rej_meeting])
    ver = dossier.rejection_version(rebuilt_rej, rej_meeting, snap.files[rej_meeting])
    rebuilt_rej = frontmatter.set_list_field(rebuilt_rej, dossier.REJECTION_VERSIONS_FIELD, [f"{ver}:{rej_meeting}"])
    p_rej = _plan(rebuilt_rej, members, snap)
    assert p_rej.action == "hold" and p_rej.reason == "rebuild_stalled"

    # Новая встреча помещается за счёт уже учтённой. Ночью сохраняем досье.
    (g / "Встречи" / "2026-08-20_1000.md").write_text(
        f"# Встреча 20\n[[Ядра/{THEME}]]\n{normal_meeting}\n", encoding="utf-8")
    snap3 = dossier.scan_snapshot(g, schema=CHAROITE)
    members3 = dossier.clusters(snap3.files, snap3.backlinks, schema=CHAROITE)[THEME]
    p3 = _plan(rebuilt, members3, snap3)
    assert p3.action == "hold" and p3.reason == "rebuild_loss" and "2026-08-20_1000" in p3.new
    assert _plan(rebuilt, members3, snap3, force=True) == dossier.Plan("rebuild", "forced", p3.new)

    supplied3 = dossier.prompt_members(members3, snap3.files, schema=CHAROITE)
    supplied3_meetings = [n for n in supplied3 if CHAROITE.is_meeting_folder(snap3.files[n]["kind"])]
    assert "2026-08-20_1000" in supplied3_meetings
    assert set(supplied_meetings) - set(supplied3_meetings)
    rebuilt3 = dossier.with_composition(_dossier(snap3, supplied3), supplied3_meetings)
    p4 = _plan(rebuilt3, members3, snap3)
    assert p4.action == "hold" and p4.reason == "rebuild_stalled"

    # 4. Если ВСЕ встречи в кластере > PROMPT_CHARS -> hold(rebuild_no_coverage), не обнуляем досье
    g_huge = tmp_path / "AllHuge"
    for d in ("Ядра", "Встречи"):
        (g_huge / d).mkdir(parents=True)
    (g_huge / "Ядра" / f"{THEME}.md").write_text(f"# {THEME}\n", encoding="utf-8")
    for day in range(1, 15):
        (g_huge / "Встречи" / f"2026-08-{day:02d}_1000.md").write_text(
            f"# Встреча {day}\n[[Ядра/{THEME}]]\n{huge_meeting}\n", encoding="utf-8")
    snap_h = dossier.scan_snapshot(g_huge, schema=CHAROITE)
    members_h = dossier.clusters(snap_h.files, snap_h.backlinks, schema=CHAROITE)[THEME]
    existing_h = dossier.with_composition(_dossier(snap_h, [THEME]), ["2026-08-01_1000"])
    assert _plan(existing_h, members_h, snap_h).reason == "rebuild_no_coverage"


@pytest.mark.parametrize("on_disk", [False, True])
def test_night_rebuild_checks_live_composition_after_redirect(world, monkeypatch, on_disk):
    snap, built, _ = world
    members = [THEME, NEW, OLD]
    previous = "2026-01-01_0100"
    gone = "2026-01-02_0100"
    snap.redirects[previous] = OLD
    text = dossier.with_composition(_dossier(snap, built), [previous, gone])
    budget = sum(len(dossier._prompt_block(n, snap.files[n], schema=CHAROITE)) for n in members[:2])
    monkeypatch.setattr(dossier, "PROMPT_CHARS", budget)
    assert dossier.prompt_members(members, snap.files, schema=CHAROITE) == members[:2]
    assert _plan(text, members, snap, on_disk=on_disk) == dossier.Plan("hold", "rebuild_loss", (NEW,), (gone,))
    assert _plan(text, members, snap, on_disk=on_disk, force=True) == dossier.Plan("rebuild", "gone", (NEW,), (gone,))
    # A meeting that has left the topic must not block removal from the dossier.
    monkeypatch.setattr(dossier, "PROMPT_CHARS", 100_000)
    assert _plan(text, members, snap, on_disk=on_disk) == dossier.Plan("rebuild", "gone", (NEW,), (gone,))


def test_zero_meeting_rebuild_is_held_for_existing_dossier(world, monkeypatch):
    """№1303: автоматический rebuild не обнуляет состав существующего досье; force=True сохраняет PR #909."""
    snap, built, members = world
    text = dossier.with_composition(_dossier(snap, built), [OLD])
    core_only = f"### [[{THEME}]] (Ядра)\n{dossier.source_text(snap.files[THEME])}\n"
    monkeypatch.setattr(dossier, "PROMPT_CHARS", len(core_only))
    assert dossier.prompt_members(members, snap.files, schema=CHAROITE) == [THEME]

    # grown, labeled, damaged, gone при not force защищены от обнуления состава
    big = dossier.with_composition(_dossier(snap, built, BODY.replace("- 403", "- 403 " + "х" * dossier.GROW_LIMIT)), [OLD])
    assert _plan(big, members, snap).reason == "rebuild_no_coverage"
    labeled = dossier.with_composition(_dossier(snap, built, BODY.replace("- Пётр", "- Собеседник 2")), [OLD])
    assert _plan(labeled, members, snap).reason == "rebuild_no_coverage"
    damaged_p = dossier.plan(dossier.DossierLoad("damaged", text), members, snap, schema=CHAROITE, on_disk=False)
    assert damaged_p.action == "hold" and damaged_p.reason == "rebuild_no_coverage"
    gone_text = dossier.with_composition(_dossier(snap, built), [OLD, "2026-07-01_0900"])
    gone_p = _plan(gone_text, members, snap)
    assert gone_p.action == "hold" and gone_p.reason == "rebuild_no_coverage"

    assert _plan(gone_text, members, snap, force=True) == dossier.Plan("rebuild", "gone", (NEW,), ("2026-07-01_0900",))
    assert _plan(labeled, members, snap, force=True) == dossier.Plan("rebuild", "labeled", (NEW,))
    assert _plan(dossier.with_revision(gone_text, "2026-07-23"), members, snap, force=True).action == "hold"

    # Явный --full (force=True) сохраняет контракт PR #909; ревизия сохраняет приоритет hold(grown)
    assert _plan(text, built, snap, force=True) == dossier.Plan("rebuild", "forced")
    assert _plan(dossier.with_revision(big, "2026-07-23"), members, snap) == dossier.Plan("hold", "grown", (NEW,))
    no_meetings_text = dossier.with_composition(_dossier(snap, [THEME, "Пётр"]), [])
    assert _plan(no_meetings_text, [THEME, "Пётр"], snap, force=True) == dossier.Plan("rebuild", "forced")

    # Без schema prompt_members сохраняет полнотекстовый контракт (full=True), не режет по SRC_CHARS
    long_files = {"LongMeeting": {"kind": "Встречи", "text": "x" * (dossier.SRC_CHARS + 200)}}
    monkeypatch.setattr(dossier, "PROMPT_CHARS", dossier.SRC_CHARS + 100)
    assert dossier.prompt_members(["LongMeeting"], long_files) == []
