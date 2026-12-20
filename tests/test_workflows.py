"""Контур обратной связи живёт в триггерах workflow — значит, они тоже код.

Диагноз всего захода: пилот чинит только те дефекты, которые дают
механический, немедленный сигнал в его собственном цикле. Коммит, который
включил pytest в CI, расширил контур на пул-реквесты. Но пуш в ветку без
PR по-прежнему не запускает ничего:

    ci.yml           on.push.branches: [main]
    swift-tests.yml  on.push.branches: [main] (+ paths: app/**)

То есть запушенная ветка — 27 коммитов, любых — не производит ни одной
галочки, пока кто-то не откроет PR. Для автономного пилота это дыра в
контуре: сигнал появляется только на последнем шаге, а не в момент пуша.

Тесты структурные, по YAML самих workflow: прогнать GitHub Actions здесь
нельзя, а инвариант всё равно текстовый — «какие события запускают прогон».
"""
import pathlib
import re
import os
import subprocess
import time

import pytest
import yaml

WF = pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows"
APP = WF.parent.parent / "app"


def _load(name: str) -> dict:
    return yaml.safe_load((WF / name).read_text(encoding="utf-8"))


def _on(wf: dict) -> dict:
    # PyYAML читает голый ключ `on:` как булево True (YAML 1.1)
    return wf.get("on") or wf.get(True) or {}


def test_ci_runs_on_every_push():
    """Пуш в ветку обязан гонять pytest, не дожидаясь PR."""
    on = _on(_load("ci.yml"))
    # `push:` без значения парсится в None — поэтому сначала «ключ есть»,
    # иначе тест зелёный и при полностью удалённом push-триггере
    assert "push" in on, "ci.yml: push-триггер удалён — пуш не гоняет ничего"
    assert not (on["push"] or {}).get("branches"), (
        "ci.yml: push отфильтрован до main — ветка без PR не даёт сигнала, "
        "и красный тест виден только после того, как работа уже оформлена")


def test_swift_tests_run_on_every_push_touching_app():
    """То же для Swift: пуш ветки, трогающей Swift-код, собирает и гоняет тесты.

    Фильтр paths остаётся (незачем гонять macos-раннер на пуш, не трогающий
    приложение), но он обязан покрывать ОБА Swift-таргета. Пока в нём стоял
    один app/**, iPhone-компаньон не собирался в CI ни разу: правка в app-ios/
    уезжала в main непроверенной.
    """
    wf = _load("swift-tests.yml")
    push = _on(wf).get("push") or {}
    assert not push.get("branches"), (
        "swift-tests.yml: push отфильтрован до main — Swift-правка в ветке "
        "не компилируется, пока нет PR")
    paths = set(push.get("paths") or [])
    assert {"app/**", "app-ios/**"} <= paths, (
        f"paths={sorted(paths)} — не покрыт один из Swift-таргетов, "
        f"его правки поедут в main без единой проверки")
    assert any("app-ios" in str(job) for job in wf["jobs"].values()), \
        "нет джобы, собирающей app-ios — фильтр paths его пускает, а собирать некому"


def test_swift_live_probes_compile_but_do_not_run_in_gates():
    """Пробы с реальным графом/Ollama не являются зелёными CI-тестами.

    Они живут в отдельном target и обязаны компилироваться. PR и nightly
    исполняют только deterministic suite: иначе отсутствие приватных данных
    снова превратится в пять успешных skip и создаст ложную галочку.
    """
    package = (APP / "Package.swift").read_text(encoding="utf-8")
    assert 'name: "CharoiteAppLiveProbes"' in package
    assert 'path: "Probes"' in package

    probes = {
        "AnswerQualityProbe.swift",
        "BuildRealIndex.swift",
        "DictationPreviewProbe.swift",
        "LiveAnswerProbe.swift",
        "MemoryBench.swift",
        "ProbeTurn.swift",  # общий ход проб (№632), сам не проба
        "SearchPerfProbe.swift",
    }
    actual = {path.name for path in (APP / "Probes").glob("*.swift")}
    assert actual == probes, (
        "набор файлов в Probes/ разошёлся со списком стража: "
        f"лишние {sorted(actual - probes)}, пропавшие {sorted(probes - actual)} — "
        "новую пробу добавь и сюда, и в doc-команды запуска")
    assert not any((APP / "Tests" / name).exists() for name in probes)
    deterministic_sources = "\n".join(
        path.read_text(encoding="utf-8") for path in (APP / "Tests").rglob("*.swift"))
    # Живая проба под любым именем гейтится приватным окружением — сам
    # env-гейт и запрещён в детерминированных исходниках (круг-1: DS и GLM
    # сошлись: реестр имён обходится переименованием). Сегодня в Tests/
    # таких чтений ноль, ложных срабатываний нет.
    assert 'environment["CHAROITE_' not in deterministic_sources, \
        "env-гейченая живая проба вернулась в детерминированный target"
    for live_case in (
        "AnswerQualityProbe", "BuildRealIndex", "DictationPreviewProbe",
        "LiveAnswerProbe", "MemoryBench", "SearchPerfProbe",
    ):
        assert f"class {live_case}" not in deterministic_sources, \
            f"{live_case}: живая проба вернулась в основной test target"

    workflows = {
        "swift-tests.yml": _load("swift-tests.yml")["jobs"]["test"],
        "nightly.yml": _load("nightly.yml")["jobs"]["swift"],
    }
    for name, job in workflows.items():
        commands = [str(step.get("run", "")) for step in job["steps"]]
        assert any("--build-tests" in command for command in commands), \
            f"{name}: живые пробы больше не компилируются"
        test_commands = [command for command in commands if "swift test" in command]
        assert len(test_commands) == 1
        assert "--filter" in test_commands[0] and "CharoiteAppTests" in test_commands[0], \
            f"{name}: CI снова запускает живые пробы как обычные тесты"
        assert "CharoiteAppLiveProbes" not in test_commands[0]
        # Сцепка фильтра с манифестом: фильтр, чей префикс не совпадает с
        # именем существующего testTarget, отбирает ноль тестов и выходит
        # нулём — «зелёный без прогона» (круг-1: DS+GLM). Grep по Executed
        # в самих workflow — второй слой той же защиты.
        m = re.search(r"--filter '\^([A-Za-z0-9_]+)\\\.'", test_commands[0])
        assert m, f"{name}: фильтр не в каноничной форме ^Таргет\\."
        assert f'name: "{m.group(1)}"' in (APP / "Package.swift").read_text(encoding="utf-8"), \
            f"{name}: фильтр указывает на несуществующий testTarget {m.group(1)}"


def test_twin_runs_do_not_cancel_each_other():
    """Пуш в ветку с открытым PR порождает ДВА события: push и pull_request.

    Оба запускают workflow. Если concurrency-группа не различает событие,
    второй прогон отменяет первый — а отменённый обязательный чек приходит
    в PR как красный. Группа обязана включать event_name.
    """
    for name in ("ci.yml", "swift-tests.yml"):
        group = str((_load(name).get("concurrency") or {}).get("group", ""))
        assert "event_name" in group, (
            f"{name}: в concurrency.group нет github.event_name — push- и "
            "pull_request-прогоны одного коммита будут отменять друг друга")


def test_concurrency_key_separates_pull_requests_from_different_forks():
    """head_ref — только ИМЯ ветки, без владельца форка.

    Два PR из разных форков с веткой main (типовой drive-by) дают одну
    группу; cancel-in-progress: true — пуш во второй PR отменяет идущий
    чек первого, и обязательная проверка виснет красной. Ключом события
    pull_request обязан быть номер PR — он уникален в репозитории.
    """
    for name in ("ci.yml", "swift-tests.yml"):
        group = str((_load(name).get("concurrency") or {}).get("group", ""))
        assert "pull_request.number" in group, (
            f"{name}: группа ключуется по head_ref — PR из разных форков "
            "с одинаковым именем ветки отменяют чеки друг друга")


def test_android_changes_run_the_full_gradle_gate():
    """Android-код нельзя мёрджить, ни разу не собрав Kotlin."""
    wf = _load("android-tests.yml")
    on = _on(wf)
    for event in ("push", "pull_request"):
        paths = set((on.get(event) or {}).get("paths") or [])
        assert "app-android/**" in paths, (
            f"android-tests.yml: {event} не покрывает app-android/**")

    job = wf["jobs"]["test"]
    assert job.get("timeout-minutes"), "Android-сборка может зависнуть без таймаута"
    steps = job["steps"]
    uses = {str(step.get("uses", "")) for step in steps}
    assert any(use.startswith("actions/setup-java@") for use in uses)
    assert any(use.startswith("android-actions/setup-android@") for use in uses)
    assert any(use.startswith("gradle/actions/setup-gradle@") for use in uses)

    java = next(step for step in steps if "actions/setup-java@" in str(step.get("uses")))
    assert str((java.get("with") or {}).get("java-version")) == "17"
    commands = "\n".join(str(step.get("run", "")) for step in steps)
    for task in ("testDebugUnitTest", "lintDebug", "assembleDebug"):
        assert task in commands, f"Android CI не запускает {task}"


def test_android_workflow_has_safe_concurrency_key():
    """Push и PR одного Android-коммита не должны отменять друг друга."""
    group = str((_load("android-tests.yml").get("concurrency") or {}).get("group", ""))
    assert "event_name" in group
    assert "pull_request.number" in group


def test_docs_guard_treats_android_as_code():
    """Изменение Android-поведения требует документации или skip-docs."""
    source = (WF / "docs-guard.yml").read_text(encoding="utf-8")
    assert "app-android/" in source
    assert r"(app|app-ios|app-android|scripts)/README\.md" in source


def test_docs_guard_lets_a_release_only_diff_through_by_content():
    """Релизный PR release-please (версия, манифест, CHANGELOG, бамп
    MARKETING_VERSION в app-ios/project.yml) проходит стража по СОСТАВУ
    диффа, а не по имени ветки: новый extra-file покраснеет и заставит
    вписать его осознанно (GLM r1 по PR #503, после красного #501)."""
    source = (WF / "docs-guard.yml").read_text(encoding="utf-8")
    assert "release-please--" not in str(_load("docs-guard.yml")["jobs"]["docs-updated"].get("if", ""))
    for name in (r"CHANGELOG\.md", r"\.release-please-manifest\.json", r"app-ios/project\.yml"):
        assert name in source, name
    assert 'release_only' in source and '[ -z "$release_only" ]' in source


def test_docs_guard_release_list_matches_release_please_extra_files():
    """Каждый extra-file release-please — в списке релизных файлов стража:
    файл вне кодовых путей страж не покрасит сам, расхождение ловит этот тест
    (Haiku I1 по #813)."""
    import json
    cfg = json.loads((REPO / ".github" / "release-please-config.json").read_text(encoding="utf-8"))
    line = next(l for l in (WF / "docs-guard.yml").read_text(encoding="utf-8").splitlines()
                if l.strip().startswith('release_only="'))
    for pkg in cfg["packages"].values():
        for extra in pkg.get("extra-files", []):
            path = extra if isinstance(extra, str) else extra["path"]
            assert path.replace(".", r"\.") in line, path


@pytest.mark.parametrize("files,labels,expected", [
    (["src/example.py"], "", 1),
    (["src/example.py", "docs/ru/README.md"], "", 1),
    (["src/example.py", "docs/zh/README.md"], "", 1),
    (["src/example.py", "docs/USER_GUIDE.md"], "", 0),
    (["packages/charoite-graph/pyproject.toml"], "", 0),
    (["packages/charoite-graph/pyproject.toml", "packages/charoite-graph/README.md"], "", 0),
    (["packages/a/x.py"], "", 1),
    (["packages/a/x.py", "packages/a/README.md"], "", 0),
    (["packages/a/x.py", "packages/b/README.md"], "", 1),
    (["src/example.py", "packages/a/README.md"], "", 1),
    (["packages/README.md"], "", 0),
    (["packages/README.md", "packages/charoite-graph/README.md"], "", 0),
    (["packages/README.md", "src/example.py"], "", 1),
    (["packages/charoite-graph/LICENSE"], "", 0),
    (["packages/a/README.md"], "", 0),
    (["packages/a/README.md", "app/x.swift"], "", 1),
    (["packages/a/pyproject.toml", "packages/a/x.py"], "", 1),
    (["packages/a/sub/pyproject.toml"], "", 1),
    (["src/example.py", "MAINTENANCE.md"], "", 1),
    (["src/example.py", "MANIFESTO.md"], "", 1),
    (["docs/ru/README.md"], "", 0),
    (["src/example.py"], "skip-docs", 0),
    (["src/example.py"], "do-not-skip-docs", 1),
    (["app-android/gradlew"], "", 0),
    (["app-windows/src-tauri/Cargo.lock", "app-windows/src-tauri/Cargo.toml"], "", 0),
    (["app-windows/src-tauri/src/lib.rs"], "", 1),
    (["app-windows/src-tauri/src/lib.rs", "app-windows/README.md"], "", 0),
    (["CHANGELOG.md", ".github/.release-please-manifest.json", "app-ios/project.yml"], "", 0),
    (["CHANGELOG.md", ".github/.release-please-manifest.json", "app-ios/project.yml", "pyproject.toml"], "", 0),
])
def test_docs_guard_executes_its_actual_policy(tmp_path, files, labels, expected):
    """Run the workflow's shell in a disposable repo, not a copied regex."""
    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
            cwd=tmp_path, text=True, stderr=subprocess.STDOUT).strip()

    git("init", "-q")
    git("commit", "--allow-empty", "-qm", "base")
    base = git("rev-parse", "HEAD")
    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("example\n", encoding="utf-8")
    git("add", "--all")
    git("commit", "-qm", "change")
    step = _load("docs-guard.yml")["jobs"]["docs-updated"]["steps"][-1]
    result = subprocess.run(
        ["bash", "-c", step["run"]], cwd=tmp_path, text=True, capture_output=True,
        env={**os.environ, "BASE_SHA": base, "HEAD_SHA": git("rev-parse", "HEAD"),
             "PR_LABELS": labels}, timeout=10)
    # код возврата не отличает «правило сказало 1» от ошибки разбора шелла (на macOS
    # `bash` из PATH — 3.2): разбор судится отдельно (№832, Sonnet M1)
    assert "syntax error" not in result.stderr, result.stderr
    assert result.returncode == expected, result.stdout + result.stderr


def test_swift_gate_runs_when_its_own_configuration_changes():
    for event in ("push", "pull_request"):
        paths = set(_on(_load("swift-tests.yml"))[event]["paths"])
        assert {".swiftlint.yml", ".github/workflows/swift-tests.yml"} <= paths


def test_dependabot_covers_each_declared_dependency_manifest():
    config = yaml.safe_load((WF.parent / "dependabot.yml").read_text(encoding="utf-8"))
    covered = {(entry["package-ecosystem"], entry["directory"]) for entry in config["updates"]}
    assert {("pip", "/packages/charoite-graph"), ("bundler", "/devlog")} <= covered


def test_dependabot_tracks_android_gradle_dependencies():
    """Новые Kotlin/Android-зависимости не должны стареть молча."""
    config = yaml.safe_load(
        (WF.parent / "dependabot.yml").read_text(encoding="utf-8"))
    assert any(
        update.get("package-ecosystem") == "gradle"
        and update.get("directory") == "/app-android"
        for update in config["updates"]
    )


# ─── release-app: сборка обязана собирать ТЕГ и не собирать зря ──────────────
#
# Это не гипотеза, а случившийся сценарий: v0.19.0 вышел без бандла, а после
# мёрджа фикса сборка СВЕЖЕГО main прикрепилась к СТАРОМУ тегу v0.19.0 —
# пользователь скачивает «0.19.0», получая код новее релиза. Плюс полная
# macOS-сборка запускалась цепочкой workflow_run после КАЖДОГО пуша в main,
# потому что проверка «ассет уже есть» стояла последним шагом, после сборки.


def _release_steps() -> list[dict]:
    return _load("release-app.yml")["jobs"]["build-app"]["steps"]


def _step_index(steps: list[dict], needle: str) -> int | None:
    """Первый шаг, в run/uses которого встречается подстрока."""
    for i, step in enumerate(steps):
        hay = str(step.get("run", "")) + " " + str(step.get("uses", ""))
        if needle in hay:
            return i
    return None


def test_release_build_waits_for_successful_release_please():
    """workflow_run: types: [completed] приходит и после УПАВШЕГО release-please."""
    cond = str(_load("release-app.yml")["jobs"]["build-app"].get("if", ""))
    assert "conclusion" in cond and "success" in cond, (
        "джоба build-app не смотрит на conclusion запустившего workflow — "
        "сборка стартует даже после упавшего release-please")


def test_tag_is_resolved_before_anything_is_built():
    """Сначала «какому релизу и надо ли», потом сборка — не наоборот."""
    steps = _release_steps()
    resolve = _step_index(steps, "gh release list")
    build = _step_index(steps, "make_app.sh")
    assert resolve is not None and build is not None, "шаги переименованы?"
    assert resolve < build, (
        "тег и наличие ассета выясняются ПОСЛЕ сборки: macOS-раннер собирает "
        "приложение на каждый пуш в main, чтобы в конце сказать «уже есть»")


def test_build_is_skipped_when_release_already_has_asset():
    """Сборка условна: нет релиза без ассета — нет и сборки."""
    steps = _release_steps()
    build = steps[_step_index(steps, "make_app.sh")]
    cond = str(build.get("if", ""))
    assert "steps." in cond and "outputs" in cond, (
        "шаг сборки безусловный — он не спрашивает решение шага-резолвера")


def test_checkout_builds_the_release_tag_not_main():
    """Ассет релиза собирается из кода этого релиза.

    Ровно здесь родился двойник v0.19.0: checkout без ref берёт main,
    make_app.sh штампует версию из git describe, и к тегу приклеивается
    бандл из будущего.
    """
    steps = _release_steps()
    checkouts = [s for s in steps if "actions/checkout" in str(s.get("uses", ""))]
    assert checkouts, "нет шага checkout"
    refs = [str((s.get("with") or {}).get("ref", "")) for s in checkouts]
    assert any("tags/" in r for r in refs), (
        "checkout без ref собирает вершину main — к тегу прикрепится не тот код")


def test_tag_resolver_skips_draft_releases():
    """gh release list показывает и драфты — а у драфта git-тега ещё НЕТ.

    Мейнтейнер держит черновик релиз-нот → каждый пуш в main дотягивается
    до resolve, тот берёт драфт-тег, ассета нет → build=true → checkout
    refs/tags/<драфт> падает «couldn't find remote ref» — красный
    release-app на каждом пуше, пока жив черновик.
    """
    steps = _release_steps()
    resolve = steps[_step_index(steps, "gh release list")]
    assert "--exclude-drafts" in str(resolve.get("run", "")), (
        "резолв свежайшего релиза не исключает драфты — черновик релиз-нот "
        "уронит сборку: у драфта есть tagName, но нет git-тега")


def test_release_app_can_be_pointed_at_a_tag_by_hand():
    """Дозаливка руками: v0.19.0 надо перезалить с его собственного тега."""
    dispatch = _on(_load("release-app.yml")).get("workflow_dispatch") or {}
    tag = (dispatch.get("inputs") or {}).get("tag") or {}
    assert tag.get("required") is True, (
        "нет workflow_dispatch с обязательным inputs.tag — кривой ассет "
        "старого релиза нечем перезалить, кроме как со своей машины")


#: Jobs, у которых потолок job — сумма потолков шагов, а повторы PortAudio — свой
#: худший случай. `tests` и `mutation` гоняют один и тот же цикл apt: правило,
#: применённое к одной копии цикла, другую оставляло обрываться посреди второй
#: попытки (DeepSeek по PR #637). `mutation-verdict` цикла не имеет, но его потолок —
#: тоже сумма шагов: без неё обрыв job прятал бы вердикт шардов (№441).
#: `tests-macos` — тот же полный набор на macOS со своим циклом brew (№832).
CEILED_JOBS = ("tests", "tests-macos", "tests-windows", "mutation", "mutation-verdict")


def _retry_worst_s(run: str) -> int:
    """Худший случай цикла повторов шага: попытки × (все `timeout N` + `sleep N`)."""
    tries = re.search(r"for \w+ in (\d+(?: \d+)*);", run)    # без вложенного квантификатора (CodeQL)
    assert tries, "у шага с повторами нет цикла `for … in 1 2 3;`"
    per_try = sum(int(n) for n in re.findall(r"\btimeout (\d+)", run)) + \
        sum(int(n) for n in re.findall(r"\bsleep (\d+)", run))
    return len(tries.group(1).split()) * per_try


#: Потолок job меряется по стенным часам самой job: post-шаги `uses:` и старт раннера
#: в сумму потолков шагов не входят. Без запаса последний шаг снимался бы потолком
#: job, а не своим, — «exceeded the maximum execution time» вместо вердикта
#: (выходной круг 3 по №424, DS I2).
CEILING_MARGIN = 1


def test_ceiled_jobs_fit_their_step_ceilings():
    """Потолки job сходятся (№395). У каждого шага свой потолок, их сумма не больше
    потолка job: иначе GitHub обрывает job раньше шага — вместе с отчётом (#625:
    34 из 40 минут). Потолок шага с повторами не меньше худшего случая его цикла:
    число выводится из тела шага, а не пишется второй раз. Суммируются шаги по
    списку, а не по именам: два `uses: actions/checkout` схлопнулись бы в один
    ключ (Minor DeepSeek по PR #637)."""
    jobs = _load("ci.yml")["jobs"]
    jobs["nightly-mutation"] = _load("nightly.yml")["jobs"]["mutation"]
    for name in (*CEILED_JOBS, "nightly-mutation"):
        job = jobs[name]
        ceilings = [step.get("timeout-minutes") for step in job["steps"]]
        without = [str(step.get("name") or step.get("uses")) for step, minutes
                   in zip(job["steps"], ceilings) if not isinstance(minutes, int)]
        assert not without, f"{name}: шаги без своего потолка: {without}"
        assert sum(ceilings) + CEILING_MARGIN <= job["timeout-minutes"], (
            f"{name}: сумма потолков шагов {sum(ceilings)} плюс запас {CEILING_MARGIN} мин "
            f"больше потолка job {job['timeout-minutes']}")
        for step in job["steps"]:
            run = str(step.get("run", ""))
            if step.get("name") == "PortAudio" and job["runs-on"] == "ubuntu-24.04":
                assert run == "bash .github/scripts/install-portaudio.sh"
                run = (REPO / ".github/scripts/install-portaudio.sh").read_text(encoding="utf-8")
            if re.search(r"for \w+ in ", run):
                assert step["timeout-minutes"] * 60 >= _retry_worst_s(run), (
                    f"{name}/{step.get('name')}: потолок {step['timeout-minutes']} мин меньше "
                    f"худшего случая цикла повторов {_retry_worst_s(run)} с")


def test_mutation_step_budget_fits_its_ceiling_and_the_report_reaches_the_summary():
    """Бюджет мутатора плюс предел перебега (`overrun_s` — `WORST_RUN_FACTOR` ×
    `--timeout`; допуск `admits` не пускает прогон, чей потолок выйдет за остаток
    бюджета больше чем на него) — не больше потолка его шага: бюджет проверяется
    ДО прогона набора, и последний допущенный набор ещё должен успеть (№661). Отчёт, который пишет мутатор (`--report`), читает шаг сводки — по тому
    же имени: разошедшиеся литералы вернули бы «отчёт не доехал» зелёным (Important
    DeepSeek по PR #637). Множитель закреплён значением: его снижение делает часть
    наборов «убитыми» по потолку подпроцесса, а сторож читал бы его как вход."""
    import sys
    sys.path.insert(0, str(WF.parent.parent / "scripts"))
    import mutate_check

    assert mutate_check.WORST_RUN_FACTOR == 4, (
        "множитель худшего прогона меняется вместе с замером наборов и потолком шага")
    job = _load("ci.yml")["jobs"]["mutation"]
    step = next(s for s in job["steps"] if "mutate_check.py" in str(s.get("run", "")))
    run = str(step["run"])
    budget = re.search(r"--budget-s\s+(\d+(?:\.\d+)?)", run)
    timeout = re.search(r"--timeout\s+(\d+)", run)
    report = re.search(r"--report\s+(\S+)", run)
    assert budget and timeout and report, "шаг мутатора обязан назвать --budget-s, --timeout и --report"
    worst = mutate_check.overrun_s(int(timeout.group(1)))
    assert float(budget.group(1)) + worst <= step["timeout-minutes"] * 60, (
        "бюджет плюс худший прогон набора не укладываются в потолок шага мутатора")
    summary = [s for s in job["steps"] if s.get("if") == "always()" and "GITHUB_STEP_SUMMARY" in str(s.get("run", ""))]
    assert len(summary) == 1, "у job mutation один шаг сводки с if: always()"
    assert str(summary[0]["run"]).count(report.group(1)) >= 2, (
        f"шаг сводки не читает {report.group(1)} — отчёт мутатора не доедет до сводки")



def test_mutation_runs_the_critical_plan_in_shards_and_one_job_judges_them():
    """Выборка шардами (№441, №469): число шардов матрицы равно N в `--shard …/N`,
    `--max` — выборка мутатора, до отбора критичных, артефакт шарда уезжает и при оборванном шаге (`if:
    always()`), а вердикт — один job после всех шардов, тоже при их провале, и
    судит его `mutate_check --merge-shards`, а не разбор текста в yaml. Разошедшееся
    N дало бы «все отчёты зелёные» при непокрытой части плана."""
    jobs = _load("ci.yml")["jobs"]
    job = jobs["mutation"]
    shards = job["strategy"]["matrix"]["shard"]
    assert job["strategy"].get("fail-fast") is False, "упавший шард не должен отменять соседей"
    step = next(s for s in job["steps"] if "mutate_check.py" in str(s.get("run", "")))
    run = str(step["run"])
    command, = (line for line in run.splitlines() if "python scripts/mutate_check.py" in line)
    assert "--only-critical" in command.split()
    n = re.search(r'--shard\s+"?\$SHARD/(\d+)"?', run)
    assert n, "шаг мутатора обязан называть --shard $SHARD/N"
    assert int(n.group(1)) == len(shards) and sorted(shards) == list(range(1, len(shards) + 1)), (
        f"шардов в матрице {shards}, а мутатор делит на {n.group(1)}")
    assert step.get("env", {}).get("SHARD") == "${{ matrix.shard }}", "номер шарда — из матрицы, через env"
    # Выборка — это план (№469): каждый шард строит ту же выборку и берёт свои
    # индексы; её размер — умолчание мутатора, одно число на CI и локальный прогон
    import mutate_check as mc
    m = re.search(r"--max\s+(\S+)", run)
    assert m and m.group(1) == str(mc.SAMPLE_MAX), (
        f"шаг мутатора обязан судить выборку --max {mc.SAMPLE_MAX}, а не {m and m.group(1)}")
    # Параллельность CI — шарды на отдельных раннерах. `--jobs` внутри шарда дал бы
    # долю доли, которую `--shard K/N` не выражает, и мутатор отказал бы разбором
    # (№444 B; больше шардов — №452).
    assert not any("--jobs" in str(s.get("run", "")) for s in job["steps"]), (
        "--jobs в шаге мутаций CI: доли — это шарды матрицы")
    uploads = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact")]
    assert len(uploads) == 1 and uploads[0].get("if") == "always()", (
        "артефакт шарда обязан уехать и после оборванного шага: иначе вердикт видит «нет отчёта»")
    assert "${{ matrix.shard }}" in str(uploads[0]["with"]["name"]), "одинаковые имена в матрице затирают друг друга"
    verdict = jobs["mutation-verdict"]
    assert verdict["needs"] == "mutation"
    assert "always()" in verdict["if"] and "pull_request" in verdict["if"], (
        "вердикт обязан идти и при провале шардов, и только на PR, как сами шарды")
    judge = [s for s in verdict["steps"] if "--merge-shards" in str(s.get("run", ""))]
    assert len(judge) == 1, "судья шардов — один шаг `mutate_check.py --merge-shards`"
    # имя отчёта вердикта — одно на job: судья пишет, сводка читает (выходной круг 3 по №441, DS M2)
    assert verdict.get("env", {}).get("VERDICT"), "имя отчёта вердикта — env.VERDICT job"
    assert re.search(r'--report\s+"\$VERDICT"', str(judge[0]["run"])), "судья пишет отчёт в env.VERDICT"
    summary = [s for s in verdict["steps"] if "GITHUB_STEP_SUMMARY" in str(s.get("run", ""))]
    assert len(summary) == 1 and str(summary[0]["run"]).count('"$VERDICT"') >= 2, (
        "сводка вердикта читает env.VERDICT")


@pytest.mark.parametrize("ages,base_index", [
    ([72, 50, 20, 2], 1),  # overlap two nights
    ([72, 50], 1),         # no recent changes
    ([10, 2], 0),          # branch younger than the window
    ([2], 0),              # initial commit
])
def test_nightly_mutation_range_and_verdict(tmp_path, ages, base_index, monkeypatch):
    """Run the actual shell on dated commits. Preserve a failed mutation verdict."""
    monkeypatch.syspath_prepend(str(REPO / "scripts"))
    import mutate_check as mc

    def git(*args, env=None):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
            cwd=tmp_path, text=True, env=env).strip()

    git("init", "-q")
    commits = []
    for age in ages:
        stamp = f"@{int(time.time()) - age * 3600} +0000"
        git("commit", "--allow-empty", "-qm", str(age), env={**os.environ, "GIT_COMMITTER_DATE": stamp})
        commits.append(git("rev-parse", "HEAD"))

    job = _load("nightly.yml")["jobs"]["mutation"]
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"]["persist-credentials"] is False
    step = next(s for s in job["steps"] if "mutate_check.py" in s.get("run", ""))
    assert step["env"]["CHAROITE_ROOT"] == "${{ github.workspace }}"
    probe = 'python() { printf "%s\\n" "$@"; return 13; }\n'
    result = subprocess.run(["bash", "-e", "-c", probe + step["run"]], cwd=tmp_path,
                            env={**os.environ, "REPORT": job["env"]["REPORT"]},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 13, result.stderr
    script, *args = result.stdout.splitlines()
    assert script == "scripts/mutate_check.py"
    parser = mc.build_parser()
    parsed = parser.parse_args(args)
    mc.check_pair(parser, parsed)
    assert parsed.range == f"{commits[base_index]}..HEAD"
    assert not parsed.only_critical and parsed.max == mc.SAMPLE_MAX
    assert parsed.jobs == 4 and parsed.shard is None and not parsed.force
    assert parsed.budget_s + mc.overrun_s(parsed.timeout) <= 60 * step["timeout-minutes"]
    assert parsed.report == pathlib.Path(job["env"]["REPORT"])
    artifact = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert artifact["if"] == "always()" and artifact["with"]["path"] == "${{ env.REPORT }}"


def test_every_artifact_upload_overwrites():
    """Перезапуск упавшего job грузит артефакт с тем же именем: без `overwrite: true`
    upload-artifact падает «уже есть», и перезапуск красит прогон сам (№683)."""
    found = 0
    for wf in sorted(WF.glob("*.y*ml")):
        for name, job in (_load(wf.name).get("jobs") or {}).items():
            for s in job.get("steps", []):
                if str(s.get("uses", "")).startswith("actions/upload-artifact"):
                    found += 1
                    assert (s.get("with") or {}).get("overwrite") is True, (
                        f"{wf.name}: job {name}, шаг {s.get('name')!r} — upload-artifact без overwrite: true")
    assert found, "ни одного upload-artifact — сторож смотрит не туда"


def test_mutation_verdict_is_an_artifact():
    """Вердикт мутаций выкладывается артефактом `mutation-verdict` и при красном
    судье: его читает ds_ci_status.sh исполнителя DeepSeek (№683)."""
    verdict = _load("ci.yml")["jobs"]["mutation-verdict"]
    ups = [s for s in verdict["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact")]
    assert len(ups) == 1, "вердикт выкладывается одним шагом"
    assert ups[0].get("if") == "always()", "красный вердикт тоже выкладывается"
    assert ups[0]["with"]["name"] == "mutation-verdict"
    assert ups[0]["with"]["path"] == "${{ env.VERDICT }}", "выкладывается файл, который пишет судья"


def test_mutation_artifact_carries_the_line_the_verdict_reads():
    """Имя отчёта шарда объявлено один раз — `env.REPORT` job: мутатор пишет в
    него (`--report "$REPORT"`), сводка читает его, артефакт забирает
    `${{ env.REPORT }}*`. Машинная строка обязана лечь под этот глоб: в том же
    каталоге и с именем-продолжением отчёта (`shard_line_path`), без `/` в
    хвосте — глоб выгрузки через `/` не ходит. Прежний сторож сверял базовые
    имена через `fnmatch` и пропускал отчёт в подкаталоге (выходной круг 2 по
    №441, DS M1); до него переименование суффикса красило вердикт на каждом PR
    (круг 1, DS I3)."""
    import sys
    sys.path.insert(0, str(WF.parent.parent / "scripts"))
    import mutate_check

    job = _load("ci.yml")["jobs"]["mutation"]
    report = str(job.get("env", {}).get("REPORT", ""))
    assert "${{ matrix.shard }}" in report, "имя отчёта — одно на job, с номером шарда"
    step = next(s for s in job["steps"] if "mutate_check.py" in str(s.get("run", "")))
    assert re.search(r'--report\s+"\$REPORT"', str(step["run"])), "мутатор пишет отчёт в env.REPORT"
    summary = [s for s in job["steps"] if "GITHUB_STEP_SUMMARY" in str(s.get("run", ""))]
    assert summary and all('"$REPORT"' in str(s["run"]) for s in summary), "сводка читает env.REPORT"
    upload = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact"))
    assert upload["with"]["path"] == "${{ env.REPORT }}*", "артефакт забирает отчёт и его машинную строку"
    for shard in job["strategy"]["matrix"]["shard"]:
        имя = report.replace("${{ matrix.shard }}", str(shard))
        строка = str(mutate_check.shard_line_path(pathlib.PurePosixPath(имя)))
        assert строка.startswith(имя) and "/" not in строка[len(имя):], (
            f"машинная строка {строка!r} не ложится под глоб {имя + '*'!r}")

# ── Набор правил ruff: одно место, три потребителя (№405) ──────────────────────
#
# CI, pre-commit и preflight зовут `ruff check <пути>`; правила — только в
# `[tool.ruff.lint]` корневого pyproject.toml. Круг 2 по №405 нашёл третью копию
# `--select` в preflight: локальный итог «ok» расходился бы с CI. Флаги, которыми
# вызов перекрывает конфиг, — замкнутый список (DS I3 круга 3).
RUFF_OVERRIDES = ("--select", "--extend-select", "--ignore", "--extend-ignore",
                  "--per-file-ignores", "--extend-per-file-ignores", "--config", "--isolated")
REPO = WF.parent.parent


def _ruff_calls() -> dict[str, list[str]]:
    """Строки вызова ruff у каждого из трёх потребителей."""
    ci = [str(s.get("run", "")) for job in _load("ci.yml")["jobs"].values()
          for s in job.get("steps", []) if "ruff" in str(s.get("run", ""))]
    hooks = yaml.safe_load((REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    pre = [" ".join(map(str, h.get("args", []))) for r in hooks["repos"] for h in r["hooks"]
           if h["id"].startswith("ruff")]
    text = (REPO / "scripts" / "preflight.sh").read_text(encoding="utf-8").replace("\\\n", " ")
    pf = [ln for ln in text.splitlines()
          if re.search(r"\bruff(_run)?\b", ln) and not ln.lstrip().startswith("#")]
    return {"ci": ci, "pre-commit": pre, "preflight": pf}


def test_ruff_rules_live_in_one_place_and_no_caller_overrides_them():
    import tomllib
    lint = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["ruff"]["lint"]
    assert set(lint["select"]) == {"E9", "F", "BLE001", "E722"}, lint
    loosen = {"ignore", "extend-ignore", "per-file-ignores", "extend-per-file-ignores"} & set(lint)
    assert not loosen, f"правила ослаблены в конфиге: {loosen}"
    calls = _ruff_calls()
    assert all(calls.values()), f"потребитель без вызова ruff: {calls}"
    for who, lines in calls.items():
        for ln in lines:
            # по префиксу: «--select=E9» и «--select E9» одинаково перекрывают конфиг
            bad = [f for f in RUFF_OVERRIDES if re.search(re.escape(f) + r"(=|\s|$)", ln)]
            assert not bad, f"{who} перекрывает правила флагом {bad}: {ln}"
    # пути: локальный гейт судит то же, что CI; у pre-commit путей нет — он получает
    # стейджнутые файлы (DS M3 выходного круга 1 по №405)
    def paths(ln: str) -> set[str]:
        tail = re.split(r"[;#|&\n]", re.split(r"\bcheck\b", ln, maxsplit=1)[1], maxsplit=1)[0]
        return {t for t in tail.split() if not t.startswith("-")}
    judged = {who: [paths(ln) for ln in calls[who] if re.search(r"\bcheck\b", ln)]
              for who in ("ci", "preflight")}
    assert all(judged.values()) and all(p == {"src/", "tests/", "scripts/"}
                                        for ps in judged.values() for p in ps), judged
    skip = (".git", ".venv", "node_modules")
    other = [p for p in REPO.rglob("*") if not set(skip) & set(p.parts)
             and (p.name in ("ruff.toml", ".ruff.toml")
                  or (p.name == "pyproject.toml" and p.parent != REPO
                      and "[tool.ruff" in p.read_text(encoding="utf-8", errors="replace")))]
    assert not other, f"второй конфиг ruff: {other}"


def test_ruff_engine_version_is_the_same_in_ci_and_pre_commit():
    # В зеркале pre-commit версия — имя тега с «v» впереди, в CI — голый номер
    # (DS C1 круга 3 по №405): сравниваются номера.
    ci = _load("ci.yml")["env"]["RUFF_VERSION"]
    hooks = yaml.safe_load((REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    rev = next(r["rev"] for r in hooks["repos"] if "ruff-pre-commit" in r["repo"])
    assert rev.removeprefix("v") == str(ci), (rev, ci)


def test_nightly_installs_by_the_ci_pins():
    # Ночь ставит pytest, pytest-timeout и setuptools по своим копиям пинов, а тест
    # колеса пакета графа сверяет setuptools с ci.yml (№427): разъехавшиеся копии
    # дали бы красную ночь со ссылкой не на тот файл (DS I2 выхода по части 0 №427).
    ci, night = _load("ci.yml")["env"], _load("nightly.yml")["env"]
    used = set(re.findall(r"\$\{(\w+_VERSION)\}", (WF / "nightly.yml").read_text(encoding="utf-8")))
    assert used, "ночь ставит пакеты без пинов"
    assert used <= night.keys(), f"пин без объявления в env nightly.yml: {sorted(used - night.keys())}"
    assert {k: night[k] for k in used} == {k: ci.get(k) for k in used}


def test_mutation_range_starts_at_the_current_base_branch():
    """База диапазона мутаций — голова ветки назначения (`origin/<base_ref>`), а не
    `pull_request.base.sha`: тот — голова на момент открытия PR, и против
    merge-коммита он тянул в план правки, влитые в main позже (#649: 357 мутантов
    вместо 96). Сторож держит источник базы в шаге мутаций."""
    job = _load("ci.yml")["jobs"]["mutation"]
    step = next(s for s in job["steps"] if "mutate_check.py" in str(s.get("run", "")) and "--shard" in str(s.get("run", "")))
    assert step.get("env", {}).get("BASE_REF") == "${{ github.base_ref }}", step.get("env")
    assert '--range "origin/$BASE_REF...HEAD"' in step["run"], step["run"]
    assert "base.sha" not in str(job)


#: Кто гоняет весь набор `tests/` в workflow и сколькими процессами (№453). Реестр
#: сверяется с тем, что написано в `run:`, в обе стороны: новый job с полным
#: прогоном без записи здесь краснеет, а не остаётся тихо последовательным.
#: Числа — по ядрам раннера (ci.yml/tests: ubuntu-24.04 — 4 vCPU, macos-15 — 3), приёмка —
#: первые прогоны; вне сторожа по замыслу — preflight (bash) и полный набор внутри
#: `run_tests` мутатора (там xdist снят `-p no:xdist`).
FULL_SUITE_JOBS = {("ci.yml", "tests"): 4, ("ci.yml", "tests-macos"): 3, ("nightly.yml", "pytest"): 3}
#: Флаги параллельного режима xdist: вне реестра их нет ни в одном job.
XDIST_FLAGS = ("-n", "--numprocesses", "--dist")


def _pytest_calls(run: str) -> list[list[str]]:
    """Аргументы каждого `-m pytest …` в тексте шага: строки продолжения склеены."""
    calls = []
    for line in run.replace("\\\n", " ").splitlines():
        m = re.search(r"-m pytest\b(.*)$", line)
        if m:
            calls.append(m.group(1).split())
    return calls


def _full_suite(args: list[str]) -> bool:
    """Полный набор: первый аргумент — каталог `tests`, и ни одного пути внутри него."""
    return bool(args) and args[0].rstrip("/") == "tests" and not any(
        a.startswith("tests/") and a.rstrip("/") != "tests" for a in args[1:])


def _pair(args: list[str], flag: str, value: str) -> bool:
    return any(a == flag and args[i + 1:i + 2] == [value] for i, a in enumerate(args))


def _jobs() -> dict[tuple[str, str], tuple[list[list[str]], str]]:
    out = {}
    for path in sorted(WF.glob("*.yml")):
        for name, job in (_load(path.name).get("jobs") or {}).items():
            runs = "\n".join(str(step.get("run", "")) for step in job.get("steps", []))
            out[(path.name, name)] = ([c for c in _pytest_calls(runs)], runs)
    return out


def test_linux_pytest_uses_explicit_runner_and_complete_command():
    """The native-audio CI baseline is explicit and still runs the whole suite."""
    job = _load("ci.yml")["jobs"]["tests"]
    assert job["runs-on"] == "ubuntu-24.04", "Linux pytest must use the explicit ubuntu-24.04 runner"
    steps = [step for step in job["steps"] if step.get("name") == "pytest"]
    assert len(steps) == 1, "Linux pytest must have exactly one pytest step"
    assert steps[0]["run"] == "python -m pytest tests/ -q -n 4 --dist loadgroup", (
        "Linux pytest must run the complete unchanged command")


def test_linux_mutation_uses_explicit_runner():
    """Шарды мутаций ставят libportaudio2 и гоняют native-audio подмножества pytest (№974, №1016)."""
    job = _load("ci.yml")["jobs"]["mutation"]
    assert job["runs-on"] == "ubuntu-24.04", "Linux mutation shards must use the explicit ubuntu-24.04 runner"


def test_full_suite_runs_in_parallel_by_the_registry():
    jobs = _jobs()
    found = {key for key, (calls, _) in jobs.items() if any(_full_suite(c) for c in calls)}
    assert found == set(FULL_SUITE_JOBS), (
        f"полный набор гоняют {sorted(found)}, реестр FULL_SUITE_JOBS — {sorted(FULL_SUITE_JOBS)}")
    for key, n in FULL_SUITE_JOBS.items():
        calls, runs = jobs[key]
        for call in (c for c in calls if _full_suite(c)):
            assert _pair(call, "-n", str(n)) and _pair(call, "--dist", "loadgroup"), (key, call)
        assert "pytest-xdist==${PYTEST_XDIST_VERSION}" in runs, f"{key}: xdist не ставится по пину"
    for key, (calls, _) in jobs.items():
        if key in FULL_SUITE_JOBS:
            continue
        for call in calls:
            assert not [a for a in call if a.split("=", 1)[0] in XDIST_FLAGS], (key, call)


def test_full_suite_helpers_read_the_run_lines():
    """Разбор строки `run:` — на синтетике: сторож без этого проверял бы пустоту."""
    assert _pytest_calls("python -m pytest tests/ -q -n 4 --dist loadgroup") == [
        ["tests/", "-q", "-n", "4", "--dist", "loadgroup"]]
    assert _pytest_calls("pip install . \\\n  && python -m pytest tests -q") == [["tests", "-q"]]
    assert _full_suite(["tests/", "-q"]) and _full_suite(["tests"])
    assert not _full_suite(["tests/test_a.py", "-q"]) and not _full_suite(["tests/", "tests/test_a.py"])
    assert not _full_suite([]) and not _full_suite(["-q", "tests/"])
    assert _pair(["-n", "4"], "-n", "4") and not _pair(["-n"], "-n", "4") and not _pair(["-n", "3"], "-n", "4")


def test_macos_suite_runs_on_macos_and_its_retry_limit_works():
    """Mac-набор на PR (№832) держит то, ради чего заведён: раннер — macOS, а лимит
    попытки `timeout N`, который читает сторож потолков, определён в самом шаге до
    первого вызова и обрывает команду — GNU `timeout` на macOS нет, и без функции
    цикл падал бы `command not found` под видом «portaudio не поставился»
    (выходные круги n832-out1, Haiku M1, M3; n832-out2, Sonnet M1: судить поведение,
    а не текст)."""
    job = _load("ci.yml")["jobs"]["tests-macos"]
    assert str(job["runs-on"]).startswith("macos-"), job["runs-on"]
    step = next((s for s in job["steps"] if s.get("name") == "PortAudio"), None)
    assert step, "в tests-macos нет шага PortAudio"
    lines = step["run"].splitlines()
    first_call = next(i for i, line in enumerate(lines) if re.search(r"\btimeout \d+", line))
    defs = [line for line in lines[:first_call] if re.match(r"\s*timeout\s*\(\)\s*\{", line)]
    assert len(defs) == 1, f"лимит попытки `timeout N` без своего определения выше вызова: {lines}"
    started = time.monotonic()
    out = subprocess.run(["bash", "-c", defs[0] + "\ntimeout 1 sleep 5"], capture_output=True, text=True,
                         timeout=10)
    assert out.returncode != 0 and time.monotonic() - started < 4, (out.returncode, out.stderr)
