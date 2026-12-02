"""Диаризация из README не работает из коробки — модели просто нет.

`README` называет «Собеседник 1/2/…» второй фичей продукта, а `src/daemon.py`
включает трекер голосов только при наличии `models/diar/embedding.onnx`. Этот
файл не входит в поставку и до сих пор нигде не скачивался: STT-модель тянется
сама при первом запуске, а эмбеддер предлагалось найти в проекте 3D-Speaker и
«экспортировать/скачать как ONNX» — то есть человеку, который хочет метки по
голосам, выдавали ссылку на исследовательский репозиторий.

Отсюда `scripts/get_models.py`. Требования, которые держит этот файл:

    1. Скачивание — только по явной команде и с показанным URL. Это
       единственный сетевой вызов в продукте, кроме опционального облака, и
       он не смеет случиться сам по себе.
    2. Проверка модели работает БЕЗ сети: «этот файл подойдёт» — вопрос,
       который должен отвечаться на месте.
    3. Мусор вместо модели опознаётся до того, как демон встретит его на
       живой встрече.
    4. Ответ «чего не хватает» всегда содержит команду, которой это чинится.
"""
import os
import pathlib
import subprocess
import sys
import textwrap

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import get_models  # noqa: E402
import charoite_paths  # noqa: E402 — src уже в пути: его вставил get_models


def test_every_known_model_is_described_and_https():
    """Список моделей — часть документации: откуда, сколько весит, для чего."""
    assert get_models.MODELS, "список моделей пуст"
    for key, m in get_models.MODELS.items():
        assert m.url.startswith("https://"), f"{key}: не https"
        assert m.size_mb > 0, f"{key}: не указан размер"
        assert m.note, f"{key}: не сказано, чем эта модель отличается"
        assert m.source.startswith("https://"), f"{key}: не указан upstream-источник"
    assert get_models.DEFAULT in get_models.MODELS


def test_target_path_is_the_one_the_daemon_looks_at():
    """Путь должен совпадать с тем, что читает демон, иначе скачали в пустоту."""
    assert get_models.diar_target(REPO) == REPO / "models" / "diar" / "embedding.onnx"
    daemon = (REPO / "src" / "daemon.py").read_text(encoding="utf-8")
    assert '"diar" / "embedding.onnx"' in daemon, \
        "демон ищет модель по другому пути — сверьте diar_target()"


def test_missing_model_is_explained_with_a_command(tmp_path):
    problem = get_models.check(tmp_path / "нет.onnx")
    assert problem, "отсутствующая модель должна быть проблемой"
    assert "get_models.py" in problem, "в ответе нет команды, которой это чинится"


def test_garbage_is_not_accepted_as_a_model(tmp_path):
    """Скачали HTML страницы логина вместо модели — это должно быть видно."""
    fake = tmp_path / "embedding.onnx"
    fake.write_text("<!DOCTYPE html><html>login</html>", encoding="utf-8")
    problem = get_models.check(fake)
    assert problem and "onnx" in problem.lower(), problem


def test_truncated_download_is_not_accepted(tmp_path):
    """Обрыв связи на середине не должен оставить «модель», которую примут."""
    stub = tmp_path / "embedding.onnx"
    stub.write_bytes(b"\x08\x07")     # ONNX-магия и больше ничего
    problem = get_models.check(stub)
    assert problem, "двухбайтовый файл принят за модель эмбеддингов"


def test_check_mode_does_not_touch_the_network(monkeypatch, tmp_path):
    """`--check` отвечает на месте: ни одного обращения к сети."""
    def explode(*a, **kw):      # noqa: ANN002, ANN003
        raise AssertionError("проверка полезла в сеть")

    monkeypatch.setattr(get_models.urllib.request, "urlopen", explode)
    get_models.check(tmp_path / "нет.onnx")


def test_a_directory_where_the_model_should_be_is_a_reason_not_a_trace(tmp_path):
    """Каталог на месте `embedding.onnx`: `check` отдаёт строку и не бросает
    `IsADirectoryError` — «модели нет в рабочем виде», а не исключение. `--plan`
    зовёт `check` для набора голосов и обязан выдать одну строку JSON
    (№622 B2, часть 1)."""
    fake = tmp_path / "embedding.onnx"
    fake.mkdir()
    problem = get_models.check(fake)
    assert problem and str(fake) in problem and "get_models.py" in problem


def test_an_unreadable_model_file_is_a_reason_not_a_trace(tmp_path):
    """Нечитаемый файл на месте модели — тоже причина, а не `PermissionError`."""
    if os.geteuid() == 0:
        pytest.skip("root читает любой файл")
    fake = tmp_path / "embedding.onnx"
    fake.write_bytes(get_models.ONNX_MAGIC + b"\0" * get_models.MIN_BYTES)
    fake.chmod(0)
    try:
        problem = get_models.check(fake)
        assert problem and str(fake) in problem, problem
    finally:
        fake.chmod(0o600)


def test_cli_check_exits_nonzero_and_prints_the_recipe():
    """Запуск как пользователь: без модели — код 1 и внятный рецепт."""
    r = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "get_models.py"), "--diar", "--check",
         "--dest", "/nonexistent/embedding.onnx"],
        capture_output=True, text=True, timeout=60)
    assert r.returncode == 1, r.stdout + r.stderr
    out = r.stdout + r.stderr
    assert "get_models.py" in out and "--diar" in out


def test_cli_lists_models_without_downloading_anything():
    r = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "get_models.py"), "--list"],
        capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    for key in get_models.MODELS:
        assert key in r.stdout, f"{key} не показан в списке"
    assert "3D-Speaker" in r.stdout, "не сказано, чей это upstream"


def test_doctor_points_at_the_command():
    """Диагностика обязана предлагать команду, а не ссылку на документацию."""
    doctor = (REPO / "scripts" / "doctor.py").read_text(encoding="utf-8")
    assert "get_models.py" in doctor, \
        "doctor всё ещё отправляет читать docs вместо одной команды"


def test_resume_restarts_when_the_server_ignores_range(monkeypatch, tmp_path):
    """Докачка законна только на 206. Сервер, не знающий Range, отдаёт 200 и
    файл целиком — дописанный к хвосту .part он удваивал файл; по размеру
    тот проходил, а при своём зеркале (--url, без суммы) битым и оставался
    (аудит DeepSeek 16.08)."""
    import io

    import hashlib

    body = b"x" * 3000
    sha = hashlib.sha256(body).hexdigest()   # докачка — только с суммой (№643)
    dest = tmp_path / "tokens.txt"
    part = dest.with_suffix(dest.suffix + ".part")
    part.write_bytes(body[:1000])         # оборванная прошлая закачка
    # с этого же адреса — иначе `.part` чужой и качается с нуля (№643)
    part.with_name(part.name + ".src").write_text(f"https://example.invalid/tokens.txt\n{sha}\n",
                                                  encoding="utf-8")

    class FakeResponse(io.BytesIO):
        status = 200                       # Range проигнорирован
        headers = {"Content-Length": str(len(body))}

        def __enter__(self):
            return self

        def __exit__(self, *a):            # noqa: ANN002
            self.close()

    seen: list[str | None] = []

    def fake_urlopen(req, timeout=0):      # noqa: ANN001, ARG001
        seen.append(req.get_header("Range"))
        return FakeResponse(body)

    monkeypatch.setattr(get_models.urllib.request, "urlopen", fake_urlopen)
    get_models.download("https://example.invalid/tokens.txt", dest, expect_mb=1, onnx=False,
                        sha256=sha)

    assert seen and seen[0] == "bytes=1000-", "докачка не запросила Range"
    assert dest.read_bytes() == body, "файл удвоен или не докачан"


def test_nemotron_weights_come_from_a_pinned_revision_with_sums(monkeypatch, tmp_path):
    """Два файла, каждый со своей суммой и из закреплённой ревизии (№474): `resolve/main`
    — подвижная цель, сумма поймала бы законное обновление как подмену."""
    calls = []
    monkeypatch.setattr(get_models, "download",
                        lambda url, dest, size, onnx=True, sha256="": calls.append((url, dest, size, onnx, sha256)))
    get_models.fetch_nemotron(tmp_path)
    base = f"https://huggingface.co/mlx-community/Nemotron-3-Diarization/resolve/{get_models.NEMOTRON_REVISION}"
    assert calls == [  # размер — строка «качаю N МБ» перед загрузкой
        (f"{base}/config.json", tmp_path / "config.json", 1, False, get_models.NEMOTRON_CONFIG_SHA256),
        (f"{base}/model.safetensors", tmp_path / "model.safetensors", 190, False, get_models.NEMOTRON.sha256)]
    assert len(get_models.NEMOTRON_REVISION) == 40 and "/main/" not in base


def test_nemotron_weights_on_disk_with_the_right_sum_are_not_fetched_again(monkeypatch, tmp_path):
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    (tmp_path / "model.safetensors").write_bytes(b"w")
    sums = {"config.json": get_models.NEMOTRON_CONFIG_SHA256, "model.safetensors": "не та"}
    monkeypatch.setattr(get_models, "_digest", lambda path: sums[path.name])
    calls = []
    monkeypatch.setattr(get_models, "download", lambda url, dest, *a, **k: calls.append(dest.name))
    get_models.fetch_nemotron(tmp_path)
    assert calls == ["model.safetensors"]


def test_the_url_reaches_a_pipe_before_the_connection(tmp_path):
    """В канале (`| tee`, лог) адрес доходит до читателя раньше соединения: сеть здесь — urlopen
    в своём процессе, его подмена пишет отметку мимо буфера Python и обрывает загрузку (№481)."""
    driver = textwrap.dedent(f"""
        import os, sys, urllib.error
        sys.path[:0] = [{str(REPO / "scripts")!r}, {str(REPO / "src")!r}]
        import get_models

        def urlopen(*a, **k):
            os.write(1, b"CONNECT\\n")
            raise urllib.error.URLError("соединение подменено тестом")

        get_models.urllib.request.urlopen = urlopen
        sys.argv = ["get_models.py", "--diar"]
        sys.exit(get_models.main())
    """)
    # Окружение задаёт тест белым списком: переменные раннера (у долей мутатора — PYTHONUNBUFFERED=1)
    # не просачиваются и не делают вывод небуферизованным с правкой и без неё.
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "CHAROITE_ROOT": str(tmp_path)}
    out = subprocess.run([sys.executable, "-c", driver], capture_output=True, text=True, timeout=120, env=env)
    lines = out.stdout.splitlines()
    url = next(i for i, line in enumerate(lines) if line.strip().startswith("https://"))
    assert url < lines.index("CONNECT"), lines
    # Отказ эмбеддингов набора ловится (№625): причина — в последней строке stdout, не в stderr.
    assert "не скачалось: <urlopen error соединение подменено тестом>" in lines[-1], lines
    assert lines[-1].startswith("эмбеддинги не поставлены: "), lines
    assert out.returncode == 1


# Набор `--diar` без своего адреса и пути: два файла, точный текст, один выход.
# Суммы и адреса зашиты здесь, а не читаются из констант скрипта: смена пина
# обязана покраснеть, а не переехать вместе с ожиданием.

_EMB_URL = ("https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/main/"
            "3dspeaker_speech_eres2net_base_200k_sv_zh-cn_16k-common.onnx")
_EMB_SHA = "e2d2048292e055f7b61cdec3db010503f35369b245bf0b3bbad021c9a91e4053"
_EN_URL = ("https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/main/"
           "3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx")
_EN_SHA = "c59158379255ad66e161679cca6af8d52d51e389e3224ab7d7a7baae295c2db5"
_SEG_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
            "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2")
_SEG_SHA = "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488"
_LIVE = ("живая диаризация включится при следующем старте встречи "
         "(sufler.live_diarize уже true по умолчанию)")
_SEG_SKIPPED = "сегментация не ставилась — --segmentation"
_SEG_UNCHECKED = "сегментация не проверялась — --check --segmentation"
_RETRY = ".venv/bin/python scripts/get_models.py --diar"
_REFUSAL = ("get_models.py: error: один --url или --dest нельзя делить между "
            "несколькими моделями (--stt, --segmentation, --diar, --vad): "
            "один файл лёг бы во все места")
_EMB_BYTES = 5 * 1024 * 1024
_SEG_BYTES = 1024 * 1024


@pytest.fixture
def data_root(tmp_path):
    """Корень данных этого теста. Обвязка уже назвала свой — меняем его."""
    return charoite_paths.use_data_root(tmp_path, replace=True)


def _place_onnx(path: pathlib.Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as out:
        out.write(b"\x08")
        out.truncate(size)


def _missing(path: pathlib.Path) -> str:
    return (f"модели диаризации нет ({path}) — поставить: {_RETRY} "
            "(модели: --list)")


def _record(monkeypatch, fail=None):
    """Сеть подменена: загрузки записываются, соединение не открывается.

    `fail` — адрес, на котором загрузка бросает SystemExit, как настоящий download.
    """
    calls = []

    def fake(url, dest, expect_mb, onnx=True, sha256="", **_kw):  # noqa: ANN001, ARG001
        calls.append((url, pathlib.Path(dest), expect_mb, sha256))
        if fail is not None and url == fail:
            raise SystemExit("не скачалось: обрыв\nили укажите своё зеркало через --url")

    def explode(*_a, **_k):
        pytest.fail("проверка или отказ открыли соединение")

    monkeypatch.setattr(get_models, "download", fake)
    monkeypatch.setattr(get_models.urllib.request, "urlopen", explode)
    return calls


def _run(monkeypatch, capsys, argv: list[str]):
    monkeypatch.setattr(sys, "argv", ["get_models.py", *argv])
    try:
        code = get_models.main()
    except SystemExit as exc:
        code = exc.code
    captured = capsys.readouterr()
    if code is None:
        code = 0
    return code, captured.out, captured.err


def _targets(root: pathlib.Path):
    emb = root / "models" / "diar" / "embedding.onnx"
    seg = root / "models" / "diar" / "segmentation.onnx"
    assert get_models.diar_target() == emb
    assert get_models.seg_target() == seg
    return emb, seg


def test_diar_with_embeddings_already_there_fetches_only_segmentation(data_root, monkeypatch, capsys):
    """Стоят эмбеддинги, сегментации нет: качается только она, код 0."""
    emb, seg = _targets(data_root)
    _place_onnx(emb, _EMB_BYTES)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--diar"])
    assert code == 0
    assert err == ""
    assert calls == [(_SEG_URL, seg, 7, _SEG_SHA)]
    assert out == f"модели диаризации нет ({seg})\n"
    assert "нечего делать" not in out


def test_diar_installs_embeddings_before_segmentation(data_root, monkeypatch, capsys):
    """Оба файла отсутствуют: сначала эмбеддинги, затем сегментация, по одному разу."""
    emb, seg = _targets(data_root)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--diar"])
    assert code == 0
    assert err == ""
    assert calls == [(_EMB_URL, emb, 40, _EMB_SHA), (_SEG_URL, seg, 7, _SEG_SHA)]
    assert out == (f"модели диаризации нет ({emb})\n{_LIVE}\n"
                   f"модели диаризации нет ({seg})\n")


def test_diar_with_segmentation_flag_still_fetches_segmentation_once(data_root, monkeypatch, capsys):
    """`--segmentation --diar` без своего пути ставит сегментацию один раз, не два."""
    emb, seg = _targets(data_root)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--segmentation", "--diar"])
    assert code == 0
    assert err == ""
    assert calls == [(_EMB_URL, emb, 40, _EMB_SHA), (_SEG_URL, seg, 7, _SEG_SHA)]
    assert out == (f"модели диаризации нет ({emb})\n{_LIVE}\n"
                   f"модели диаризации нет ({seg})\n")


def test_diar_keeps_a_segmentation_file_that_is_already_in_place(data_root, monkeypatch, capsys):
    """Сегментация уже стоит: ставится только эмбеддинг, второй загрузки нет."""
    emb, seg = _targets(data_root)
    _place_onnx(seg, _SEG_BYTES)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--segmentation", "--diar"])
    assert code == 0
    assert err == ""
    assert calls == [(_EMB_URL, emb, 40, _EMB_SHA)]
    assert out == (f"модели диаризации нет ({emb})\n{_LIVE}\n"
                   f"модель сегментации уже стоит: {seg}\n")


def test_diar_model_flag_picks_that_embedding(data_root, monkeypatch, capsys):
    """`--model` выбирает эмбеддинги, сегментация остаётся той же."""
    emb, seg = _targets(data_root)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--diar", "--model", "eres2net-en"])
    assert code == 0
    assert err == ""
    assert calls == [(_EN_URL, emb, 27, _EN_SHA), (_SEG_URL, seg, 7, _SEG_SHA)]
    assert out == (f"модели диаризации нет ({emb})\n{_LIVE}\n"
                   f"модели диаризации нет ({seg})\n")


def test_a_short_segmentation_file_is_fetched_again(data_root, monkeypatch, capsys):
    """Файл сегментации меньше порога — это не «уже стоит»."""
    emb, seg = _targets(data_root)
    _place_onnx(emb, _EMB_BYTES)
    _place_onnx(seg, 100)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--diar"])
    assert code == 0
    assert err == ""
    assert calls == [(_SEG_URL, seg, 7, _SEG_SHA)]
    assert out == "файл .onnx слишком мал: 100 байт (ждём хотя бы 1 МБ)\n"
    assert "нечего делать" not in out


def test_segmentation_download_failure_keeps_embeddings(data_root, monkeypatch, capsys):
    """Отказ сегментации не откатывает эмбеддинги: код 1, последняя строка — состояние."""
    emb, seg = _targets(data_root)
    calls = _record(monkeypatch, fail=_SEG_URL)

    def writing(url, dest, expect_mb, onnx=True, sha256=""):  # noqa: ANN001, ARG001
        calls.append((url, pathlib.Path(dest), expect_mb, sha256))
        if url == _SEG_URL:
            raise SystemExit("не скачалось: обрыв\nили укажите своё зеркало через --url")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as out:
            out.write(b"\x08")
            out.truncate(_EMB_BYTES)

    monkeypatch.setattr(get_models, "download", writing)
    code, out, err = _run(monkeypatch, capsys, ["--diar"])
    status = ("эмбеддинги стоят, сегментации нет: не скачалось: обрыв "
              f"или укажите своё зеркало через --url — повторить: {_RETRY}")
    assert code == 1
    assert err == ""
    assert emb.is_file()
    assert calls == [(_EMB_URL, emb, 40, _EMB_SHA), (_SEG_URL, seg, 7, _SEG_SHA)]
    assert out == (f"модели диаризации нет ({emb})\n{_LIVE}\n"
                   f"модели диаризации нет ({seg})\n{status}\n")
    assert out.splitlines()[-1] == status
    assert "сегментации нет" in out.splitlines()[-1]
    assert _RETRY in out.splitlines()[-1]


_EMB_FAILED = ("эмбеддинги не поставлены: не скачалось: обрыв "
               f"или укажите своё зеркало через --url — повторить: {_RETRY}")


def test_embeddings_download_failure_stops_before_segmentation(data_root, monkeypatch, capsys):
    """Отказ эмбеддингов: код 1, сегментацию не качаем, последняя строка — состояние."""
    emb, seg = _targets(data_root)
    calls = _record(monkeypatch, fail=_EMB_URL)
    code, out, err = _run(monkeypatch, capsys, ["--diar"])
    assert code == 1
    assert err == ""
    assert calls == [(_EMB_URL, emb, 40, _EMB_SHA)]
    assert _LIVE not in out
    assert out == f"модели диаризации нет ({emb})\n{_EMB_FAILED}\n"
    assert out.splitlines()[-1] == _EMB_FAILED


def test_embeddings_download_failure_with_segmentation_present(data_root, monkeypatch, capsys):
    """Сегментация уже стоит, эмбеддинги не скачались: та же последняя строка, одна загрузка."""
    emb, seg = _targets(data_root)
    _place_onnx(seg, _SEG_BYTES)
    calls = _record(monkeypatch, fail=_EMB_URL)
    code, out, err = _run(monkeypatch, capsys, ["--diar"])
    assert code == 1
    assert err == ""
    assert calls == [(_EMB_URL, emb, 40, _EMB_SHA)]
    assert _LIVE not in out
    assert out.splitlines()[-1] == _EMB_FAILED


def test_diar_with_both_files_present_has_nothing_to_do(data_root, monkeypatch, capsys):
    """Оба файла на месте: «нечего делать», загрузок нет, код 0."""
    emb, seg = _targets(data_root)
    _place_onnx(emb, _EMB_BYTES)
    _place_onnx(seg, _SEG_BYTES)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--diar"])
    assert code == 0
    assert err == ""
    assert calls == []
    assert out == f"модель уже стоит: {emb} и {seg} — нечего делать\n"


def test_check_diar_needs_both_files(data_root, monkeypatch, capsys):
    """`--check --diar`: 1 при одном файле, 0 только при обоих. Сети нет."""
    emb, seg = _targets(data_root)
    calls = _record(monkeypatch)

    _place_onnx(emb, _EMB_BYTES)
    code, out, err = _run(monkeypatch, capsys, ["--diar", "--check"])
    assert code == 1
    assert err == ""
    assert calls == []
    assert out == f"модель на месте: {emb}\n{_missing(seg)}\n"

    seg.unlink(missing_ok=True)
    emb.unlink()
    _place_onnx(seg, _SEG_BYTES)
    code, out, err = _run(monkeypatch, capsys, ["--check", "--diar"])
    assert code == 1
    assert err == ""
    assert out == f"{_missing(emb)}\nмодель сегментации на месте: {seg}\n"

    _place_onnx(emb, _EMB_BYTES)
    code, out, err = _run(monkeypatch, capsys, ["--check", "--diar"])
    assert code == 0
    assert err == ""
    assert out == f"модель на месте: {emb}\nмодель сегментации на месте: {seg}\n"

    emb.unlink()
    seg.unlink()
    code, out, err = _run(monkeypatch, capsys, ["--check", "--diar"])
    assert code == 1
    assert err == ""
    assert out == f"{_missing(emb)}\n{_missing(seg)}\n"
    assert calls == []


def test_check_segmentation_and_diar_fails_without_embeddings(data_root, monkeypatch, capsys):
    """`--check --segmentation --diar` при одной сегментации: код 1, сегментация один раз."""
    emb, seg = _targets(data_root)
    _place_onnx(seg, _SEG_BYTES)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--check", "--segmentation", "--diar"])
    assert code == 1
    assert err == ""
    assert calls == []
    assert out == f"{_missing(emb)}\nмодель сегментации на месте: {seg}\n"


def test_check_stt_and_diar_fails_without_the_voice_set(data_root, monkeypatch, capsys):
    """`--check --stt --diar`: распознавание на месте не отменяет нехватку голосов."""
    emb, seg = _targets(data_root)
    stt = data_root / "models" / "stt" / "sensevoice.onnx"
    assert get_models.stt_target() == stt
    _place_onnx(stt, 100 * 1024 * 1024)
    stt.with_name("tokens.txt").write_text("токены", encoding="utf-8")
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--check", "--stt", "--diar"])
    assert code == 1
    assert err == ""
    assert calls == []
    assert out == (f"модель распознавания на месте: {stt}\n"
                   f"{_missing(emb)}\n{_missing(seg)}\n")


def test_diar_with_dest_is_embeddings_only(data_root, monkeypatch, capsys):
    """`--diar --dest` — одна цель и строка, что сегментация не ставилась."""
    dest = data_root / "свои" / "embedding.onnx"
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--diar", "--dest", str(dest)])
    assert code == 0
    assert err == ""
    assert calls == [(_EMB_URL, dest, 40, _EMB_SHA)]
    assert out == (f"модели диаризации нет ({dest})\n{_LIVE}\n{_SEG_SKIPPED}\n")


def test_check_diar_with_dest_does_not_look_at_segmentation(data_root, monkeypatch, capsys):
    """`--check --diar --dest`: эмбеддинги по указанному пути, сегментация не проверялась."""
    dest = data_root / "свои" / "embedding.onnx"
    _place_onnx(dest, _EMB_BYTES)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--diar", "--check", "--dest", str(dest)])
    assert code == 0
    assert err == ""
    assert calls == []
    assert out == f"модель на месте: {dest}\n{_SEG_UNCHECKED}\n"


def test_diar_with_url_is_embeddings_only_and_skips_the_pin(data_root, monkeypatch, capsys):
    """Свой `--url` у `--diar` — одна цель, без контрольной суммы и без сегментации."""
    emb, _seg = _targets(data_root)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--diar", "--url", "https://example.invalid/mine.onnx"])
    assert code == 0
    assert err == ""
    assert calls == [("https://example.invalid/mine.onnx", emb, 40, "")]
    assert out == (f"модели диаризации нет ({emb})\n{_LIVE}\n{_SEG_SKIPPED}\n")


def test_custom_diar_already_present_still_names_the_skipped_segmentation(data_root, monkeypatch, capsys):
    """Свой путь, файл уже стоит: «нечего делать» про этот файл и строка про сегментацию."""
    dest = data_root / "свои" / "embedding.onnx"
    _place_onnx(dest, _EMB_BYTES)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--diar", "--dest", str(dest)])
    assert code == 0
    assert err == ""
    assert calls == []
    assert out == f"модель уже стоит: {dest} — нечего делать\n{_SEG_SKIPPED}\n"


def test_several_targets_with_one_url_are_refused_before_any_download(data_root, monkeypatch, capsys):
    """`--stt --diar --url` — отказ до сети, код 2."""
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--stt", "--diar", "--url", "https://example.invalid/x.onnx"])
    assert code == 2
    assert calls == []
    assert out == ""
    assert err.splitlines()[-1] == _REFUSAL


def test_several_targets_with_one_dest_are_refused_before_any_download(data_root, monkeypatch, capsys):
    """`--segmentation --diar --dest` — отказ до сети, код 2."""
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--segmentation", "--diar", "--dest", str(data_root / "один.onnx")])
    assert code == 2
    assert calls == []
    assert out == ""
    assert err.splitlines()[-1] == _REFUSAL


def test_segmentation_alone_does_not_fetch_embeddings(data_root, monkeypatch, capsys):
    """`--segmentation` без `--diar` ставит только сегментацию."""
    _emb, seg = _targets(data_root)
    calls = _record(monkeypatch)
    code, out, err = _run(monkeypatch, capsys, ["--segmentation"])
    assert code == 0
    assert err == ""
    assert calls == [(_SEG_URL, seg, 7, _SEG_SHA)]
    assert out == f"модели диаризации нет ({seg})\n"


# --- одна загрузка в одну цель (№643) ---------------------------------------

def _serve(monkeypatch, body: bytes, short_first: int = 0, length: bool = True) -> list:
    """Подменённая сеть: отдаёт `body` (на Range — хвост с 206), пишет заголовок Range.
    `short_first` — первый ответ тихо обрывается после стольких байт (зеркало рвёт
    длинные закачки без ошибки). `length=False` — ответ без Content-Length."""
    import io

    seen: list = []

    def fake_urlopen(req, timeout=0):      # noqa: ANN001, ARG001
        rng = req.get_header("Range")
        seen.append(rng)
        start = int(rng.split("=")[1].rstrip("-")) if rng else 0
        payload = body[start:]
        if short_first and len(seen) == 1:
            payload = payload[:short_first]

        class Response(io.BytesIO):
            status = 206 if rng else 200
            headers = {"Content-Length": str(len(body) - start)} if length else {}

            def __enter__(self):
                return self

            def __exit__(self, *a):        # noqa: ANN002
                self.close()

        return Response(payload)

    monkeypatch.setattr(get_models.urllib.request, "urlopen", fake_urlopen)
    return seen


def _hold_lock(dest: pathlib.Path):
    """Замок цели держит «сосед»: другое открытие того же файла — тот же отказ flock,
    что у второго процесса."""
    import fcntl

    f = open(dest.with_name(f".{dest.name}.download.lock"), "a+b")  # noqa: SIM115
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return f


def test_a_second_download_of_a_busy_target_is_refused_and_the_part_stays(monkeypatch, tmp_path, capsys):
    """Отрицательный: замок цели держит сосед, его `.part` не растёт — вторая загрузка
    получает «занято», в сеть не идёт, `.part` соседа и цель не тронуты. Без замка она
    приняла бы живой `.part` за свой обрыв и дописала в него (опыт 19.10: битая
    модель на месте с кодом 0)."""
    dest = tmp_path / "tokens.txt"
    part = dest.with_suffix(dest.suffix + ".part")
    part.write_bytes(b"n" * 5000)
    seen = _serve(monkeypatch, b"x" * 3000)
    monkeypatch.setattr(get_models, "LOCK_POLL_S", 0)
    monkeypatch.setattr(get_models, "NEIGHBOUR_STALL_S", 0)
    monkeypatch.setattr(get_models.time, "sleep", lambda s: None)
    holder = _hold_lock(dest)
    try:
        with pytest.raises(get_models.DownloadBusy) as exc:
            get_models.download("https://example.invalid/tokens.txt", dest, expect_mb=1, onnx=False)
    finally:
        holder.close()
    assert "идёт другая загрузка tokens.txt" in str(exc.value)
    assert seen == [], "занятая цель всё равно пошла в сеть"
    assert part.read_bytes() == b"n" * 5000 and not dest.exists()
    assert capsys.readouterr().out.count("жду: идёт другая загрузка") == 1


def test_a_target_finished_by_the_neighbour_is_not_fetched_again(monkeypatch, tmp_path, capsys):
    """Сосед поставил цель, пока мы ждали замка: повторная проверка под замком — и в
    сеть не идём (вход №643, S I1)."""
    import hashlib

    body = b"y" * 3000
    dest = tmp_path / "tokens.txt"
    seen = _serve(monkeypatch, body)
    holder = _hold_lock(dest)
    calls = []

    def neighbour_finishes(s):             # noqa: ANN001, ARG001
        calls.append(s)
        if len(calls) == 3:
            dest.write_bytes(body)
            holder.close()

    monkeypatch.setattr(get_models, "LOCK_POLL_S", 0)
    monkeypatch.setattr(get_models.time, "sleep", neighbour_finishes)
    get_models.download("https://example.invalid/tokens.txt", dest, expect_mb=1, onnx=False,
                        sha256=hashlib.sha256(body).hexdigest())
    assert seen == [] and dest.read_bytes() == body
    assert "уже на месте" in capsys.readouterr().out


def test_waiting_follows_the_neighbours_progress_not_the_clock(tmp_path):
    """Потолок ожидания — по прогрессу: пока `.part` соседа растёт, ждём сколько угодно
    (40 МБ на 53 КБ/с — 13 минут); стоит дольше потолка — «занято»."""
    dest = tmp_path / "m.onnx"
    part = dest.with_suffix(".onnx.part")
    clock = [0.0]
    holder = _hold_lock(dest)
    polls = []

    def growing(s):                        # noqa: ANN001
        clock[0] += 100
        if s == get_models.LOCK_POLL_S:    # опрос соседа, не пауза flock
            polls.append(s)
            part.write_bytes(b"p" * len(polls))
            if len(polls) == 10:           # 1000 с при потолке 300 с
                holder.close()

    with get_models._download_lock(dest, part, sleep=growing, now=lambda: clock[0]):
        pass
    assert len(polls) == 10

    holder = _hold_lock(dest)
    try:
        with pytest.raises(get_models.DownloadBusy):
            with get_models._download_lock(dest, part, sleep=lambda s: clock.__setitem__(0, clock[0] + 100),
                                           now=lambda: clock[0]):
                pass
    finally:
        holder.close()


def test_a_volume_without_flock_downloads_with_a_warning(monkeypatch, tmp_path, capsys):
    """Том без flock: загрузка как до замка, с предупреждением — она повторяема и
    сверяется суммой (вход №643, S I3)."""
    body = b"z" * 3000
    dest = tmp_path / "tokens.txt"
    _serve(monkeypatch, body)
    monkeypatch.setattr(get_models.file_locks, "acquire_outcome",
                        lambda f, **k: get_models.file_locks.NO_FLOCK)
    get_models.download("https://example.invalid/tokens.txt", dest, expect_mb=1, onnx=False)
    assert dest.read_bytes() == body
    assert "том без flock" in capsys.readouterr().out


def test_a_lock_that_cannot_be_opened_downloads_with_a_warning(monkeypatch, tmp_path, capsys):
    body = b"z" * 3000
    dest = tmp_path / "tokens.txt"
    _serve(monkeypatch, body)
    real_open = get_models.os.open

    def no_lock(path, *a, **k):            # noqa: ANN001, ANN002
        if str(path).endswith(".download.lock"):
            raise PermissionError("нет прав")
        return real_open(path, *a, **k)

    monkeypatch.setattr(get_models.os, "open", no_lock)
    get_models.download("https://example.invalid/tokens.txt", dest, expect_mb=1, onnx=False)
    assert dest.read_bytes() == body
    assert "замок загрузки не взять" in capsys.readouterr().out


@pytest.mark.parametrize("src", [None, "https://example.invalid/other.txt\n\n",
                                 "https://example.invalid/tokens.txt\nдругая\n"])
def test_a_part_from_another_source_restarts_from_zero(monkeypatch, tmp_path, src):
    """`.part` продолжаем только с того же адреса и суммы: обрыв одной модели и
    загрузка другой в ту же цель склеивали два файла (вход №643, DS C1, опыт:
    «докачиваю с 1 МБ», код 0, чужая модель)."""
    body = b"s" * 3000
    dest = tmp_path / "tokens.txt"
    part = dest.with_suffix(".txt.part")
    part.write_bytes(b"F" * 1000)
    if src is not None:
        part.with_name(part.name + ".src").write_text(src, encoding="utf-8")
    seen = _serve(monkeypatch, body)
    get_models.download("https://example.invalid/tokens.txt", dest, expect_mb=1, onnx=False)
    assert seen == [None], "чужой .part докачан по Range"
    assert dest.read_bytes() == body
    assert not part.with_name(part.name + ".src").exists(), "источник пережил публикацию"


def test_a_failed_replace_is_a_reason_not_a_trace(monkeypatch, tmp_path):
    """Отказ публикации — строкой причины, как отказ сети: кнопка показывает последнюю
    строку вывода (вход №643, DS I4; опыт 19.10: `FileNotFoundError` трассой)."""
    dest = tmp_path / "tokens.txt"
    _serve(monkeypatch, b"r" * 3000)

    def no_space(self, target):            # noqa: ANN001, ARG001
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(get_models.pathlib.Path, "replace", no_space)
    with pytest.raises(SystemExit) as exc:
        get_models.download("https://example.invalid/tokens.txt", dest, expect_mb=1, onnx=False)
    assert "не удалось сохранить модель tokens.txt" in str(exc.value)
    assert not isinstance(exc.value, get_models.DownloadBusy)
    # Снос при любом сбое публикации: класс исключения вину среды от вины файла не
    # отличает — битый bz2 тоже `OSError` (выход №643, out3).
    assert not dest.with_suffix(".txt.part").exists()


def test_two_processes_on_one_target_leave_one_good_file(tmp_path):
    """Боевой путь: два процесса `download` в одну цель. Второй ждёт замка и находит
    цель на месте — файл цел, оба кода 0, в сеть сходили один раз (опыт 19.10 до
    правки: битый файл с кодом 0 в 1 из 13 прогонов). Пересечение не по часам:
    сервер держит последний кусок, пока второй не скажет «жду» (выход №643, все
    три головы: на занятом раннере окно 0,3 с не держится)."""
    import hashlib
    import http.server
    import threading
    import time as _time

    body = bytes([8]) + b"m" * (2 * 1024 * 1024)
    gets: list = []
    second_waits = threading.Event()

    class Held(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                  # noqa: N802
            gets.append(self.headers.get("Range"))
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body[:-1024])
            self.wfile.flush()
            second_waits.wait(30)
            self.wfile.write(body[-1024:])

        def log_message(self, *a):         # noqa: ANN002
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Held)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    # Прокси окружения мимо локального сервера (выход №643, Haiku M3).
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
    dest = tmp_path / "model.bin"
    url = f"http://127.0.0.1:{srv.server_address[1]}/model.bin"
    code = ("import pathlib, sys; sys.path.insert(0, sys.argv[1]); import get_models; "
            "get_models.download(sys.argv[2], pathlib.Path(sys.argv[3]), 2, onnx=False, "
            "sha256=sys.argv[4])")
    argv = [sys.executable, "-u", "-c", code, str(REPO / "scripts"), url, str(dest),
            hashlib.sha256(body).hexdigest()]
    try:
        first = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, env=env)
        part = dest.with_suffix(".bin.part")
        for _ in range(400):               # первый держит замок, пока сервер держит хвост
            if part.exists() and part.stat().st_size:
                break
            first.poll()
            assert first.returncode is None, first.communicate()[0]
            _time.sleep(0.05)
        else:
            pytest.fail("первый процесс не начал загрузку за 20 с")
        second = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, env=env)
        lines: list = []

        def read_second():
            for line in second.stdout:
                lines.append(line)
                if "жду" in line:
                    second_waits.set()

        reader = threading.Thread(target=read_second, daemon=True)
        reader.start()
        second.wait(timeout=60)
        reader.join(10)
        outs = [first.communicate(timeout=60)[0], "".join(lines)]
    finally:
        second_waits.set()
        srv.shutdown()
    assert [first.returncode, second.returncode] == [0, 0], outs
    assert hashlib.sha256(dest.read_bytes()).digest() == hashlib.sha256(body).digest()
    assert gets == [None], f"цель скачана не один раз: {gets}\n{outs}"
    assert "жду" in outs[1] and "уже на месте" in outs[1], outs


def test_a_complete_part_is_published_not_refused_by_416(monkeypatch, tmp_path):
    """Сосед убит между последним куском и `replace`: `.part` полон. Зеркала (GitHub,
    HF) на `Range: bytes=<длина>-` отвечают 416 — это `HTTPError`, и до правки каждый
    повтор давал «не скачалось: HTTP Error 416 … докачается с этого места» (выход
    №643, Haiku C1 = Sonnet I2 = DS M4). Полный `.part` идёт в сверку и публикацию."""
    import hashlib
    import urllib.error

    body = b"q" * 3000
    dest = tmp_path / "tokens.txt"
    part = dest.with_suffix(".txt.part")
    url = "https://example.invalid/tokens.txt"
    sha = hashlib.sha256(body).hexdigest()
    part.write_bytes(body)
    part.with_name(part.name + ".src").write_text(f"{url}\n{sha}\n", encoding="utf-8")
    seen = []

    def range_not_satisfiable(req, timeout=0):  # noqa: ANN001, ARG001
        seen.append(req.get_header("Range"))
        raise urllib.error.HTTPError(url, 416, "Range Not Satisfiable", {}, None)

    monkeypatch.setattr(get_models.urllib.request, "urlopen", range_not_satisfiable)
    get_models.download(url, dest, expect_mb=1, onnx=False, sha256=sha)
    assert seen == ["bytes=3000-"] and dest.read_bytes() == body


def test_a_failed_publication_leaves_no_part_behind(monkeypatch, tmp_path):
    """Публикация упала (архив без .onnx, место на диске): `.part` и его источник
    уходят — иначе следующий запуск докачивал бы тот же негодный файл по Range
    (выход №643, Haiku C1)."""
    dest = tmp_path / "seg.onnx"
    part = dest.with_suffix(".onnx.part")
    _serve(monkeypatch, b"not a tar" * 400)
    with pytest.raises(SystemExit):
        get_models.download("https://example.invalid/seg.tar.bz2", dest, expect_mb=1)
    assert not part.exists() and not part.with_name(part.name + ".src").exists()


@pytest.mark.parametrize("sha", [False, True])
def test_a_torn_download_resumes_only_with_a_sum(monkeypatch, tmp_path, sha):
    """Зеркало тихо оборвало первый ответ. С суммой хвост дотягиваем по Range — сумма
    сверит склейку; без суммы каждая попытка с нуля: сменённый между попытками файл
    склеился бы с кодом 0 (выход №643, Haiku C1 out2, DS C1 out3)."""
    import hashlib

    body = b"t" * 3000
    dest = tmp_path / "tokens.txt"
    seen = _serve(monkeypatch, body, short_first=1000)
    get_models.download("https://example.invalid/tokens.txt", dest, expect_mb=1, onnx=False,
                        sha256=hashlib.sha256(body).hexdigest() if sha else "")
    assert seen == ([None, "bytes=1000-"] if sha else [None, None])
    assert dest.read_bytes() == body


def test_a_part_without_a_sum_is_not_resumed_across_runs(monkeypatch, tmp_path):
    """Остаток прошлого запуска без суммы — с нуля, без Range: 416 «полон» без
    проверки или склейка со сменённым файлом невозможны (выход №643, DS C1 out2)."""
    body = b"n" * 3000
    dest = tmp_path / "tokens.txt"
    part = dest.with_suffix(".txt.part")
    part.write_bytes(b"o" * 3500)          # остаток старой, более длинной версии
    url = "https://example.invalid/tokens.txt"
    part.with_name(part.name + ".src").write_text(f"{url}\n\n", encoding="utf-8")
    seen = _serve(monkeypatch, body)
    get_models.download(url, dest, expect_mb=1, onnx=False)
    assert seen == [None] and dest.read_bytes() == body


def test_a_truncated_archive_is_a_reason_and_leaves_no_part(monkeypatch, tmp_path):
    """Обрезанный bz2 отдаёт `EOFError` или `OSError`: строка причины, `.part` снесён —
    иначе каждый повтор публиковал бы тот же битый архив (выход №643, out3)."""
    dest = tmp_path / "seg.onnx"
    _serve(monkeypatch, b"BZh" + b"0" * 3000)

    def truncated(archive, target):        # noqa: ARG001
        raise EOFError("Compressed file ended before the end-of-stream marker was reached")

    monkeypatch.setattr(get_models, "_extract_onnx", truncated)
    with pytest.raises(SystemExit, match="не удалось сохранить модель seg.onnx") as exc:
        get_models.download("https://example.invalid/seg.tar.bz2", dest, expect_mb=1)
    assert "Compressed file ended" in str(exc.value)
    assert not dest.with_suffix(".onnx.part").exists()


@pytest.mark.parametrize("with_sum", [False, True])
def test_a_torn_answer_without_length_is_not_published(monkeypatch, tmp_path, with_sum):
    """Сервер без Content-Length рвёт ответ молча: без суммы обрыв не отличить от конца
    файла — отказ, а не обрезанная модель с кодом 0; с суммой отказ даёт сверка
    (шаг Haiku №643 out4)."""
    import hashlib

    body = b"\x08" + b"x" * 3_000_000
    dest = tmp_path / "m.onnx"
    _serve(monkeypatch, body, short_first=1_500_000, length=False)
    sha = hashlib.sha256(body).hexdigest() if with_sum else ""
    with pytest.raises(SystemExit):
        get_models.download("https://mirror.invalid/m.onnx", dest, expect_mb=2, onnx=True, sha256=sha)
    assert not dest.exists()
    assert not dest.with_suffix(".onnx.part").exists()
    assert not dest.with_suffix(".onnx.part.src").exists()


def test_a_whole_answer_without_length_is_published_by_the_sum(monkeypatch, tmp_path):
    """Без Content-Length, но с суммой — полноту решает она: целый файл ложится на место."""
    import hashlib

    body = b"\x08" + b"x" * 3_000_000
    dest = tmp_path / "m.onnx"
    _serve(monkeypatch, body, length=False)
    get_models.download("https://mirror.invalid/m.onnx", dest, expect_mb=2, onnx=True,
                        sha256=hashlib.sha256(body).hexdigest())
    assert dest.read_bytes() == body


@pytest.mark.parametrize("with_sum", [False, True])
def test_a_network_break_keeps_the_part_only_with_a_sum(monkeypatch, tmp_path, with_sum):
    """Сеть оборвалась посреди ответа. С суммой `.part` ждёт докачки следующим запуском;
    без суммы его не продолжить — убран сразу, вместе с источником (финальный Opus №643, M2)."""
    import hashlib
    import io

    body = b"r" * 3000

    class Torn(io.BytesIO):
        status = 200
        headers = {"Content-Length": str(len(body))}

        def __enter__(self):
            return self

        def __exit__(self, *a):            # noqa: ANN002
            self.close()

        def read(self, n=-1):              # noqa: ANN001
            if self.tell() >= 1000:
                raise ConnectionResetError("сеть оборвалась")
            return super().read(min(n, 1000 - self.tell()) if n and n > 0 else 1000 - self.tell())

    monkeypatch.setattr(get_models.urllib.request, "urlopen", lambda req, timeout=0: Torn(body))
    dest = tmp_path / "tokens.txt"
    part = dest.with_suffix(".txt.part")
    with pytest.raises(SystemExit, match="не скачалось: сеть оборвалась"):
        get_models.download("https://example.invalid/tokens.txt", dest, expect_mb=1, onnx=False,
                            sha256=hashlib.sha256(body).hexdigest() if with_sum else "")
    assert part.exists() is with_sum
    assert part.with_name(part.name + ".src").exists() is with_sum


@pytest.mark.parametrize("with_sum", [False, True])
def test_short_answers_exhaust_the_attempts_and_keep_the_part_only_with_a_sum(
        monkeypatch, tmp_path, with_sum):
    """Зеркало каждый раз отдаёт кусок и молча рвёт: после `DOWNLOAD_ATTEMPTS` попыток —
    «не докачалось». С суммой `.part` и источник ждут докачки следующим запуском, без
    суммы убраны (круги по правкам №643: Sonnet M1, Haiku I1, DS I1)."""
    import hashlib
    import io

    body = b"s" * 10_000
    seen: list = []

    def short(req, timeout=0):             # noqa: ANN001, ARG001
        rng = req.get_header("Range")
        seen.append(rng)
        start = int(rng.split("=")[1].rstrip("-")) if rng else 0

        class Response(io.BytesIO):
            status = 206 if rng else 200
            headers = {"Content-Length": str(len(body) - start)}

            def __enter__(self):
                return self

            def __exit__(self, *a):        # noqa: ANN002
                self.close()

        return Response(body[start:start + 1000])

    monkeypatch.setattr(get_models.urllib.request, "urlopen", short)
    dest = tmp_path / "tokens.txt"
    part = dest.with_suffix(".txt.part")
    with pytest.raises(SystemExit, match="не докачалось") as exc:
        get_models.download("https://example.invalid/tokens.txt", dest, expect_mb=1, onnx=False,
                            sha256=hashlib.sha256(body).hexdigest() if with_sum else "")
    n = get_models.DOWNLOAD_ATTEMPTS
    assert seen == ([None] + [f"bytes={k * 1000}-" for k in range(1, n)] if with_sum else [None] * n)
    assert f"за {n} попыток" in str(exc.value)
    assert ("докачается" in str(exc.value)) is with_sum
    assert part.exists() is with_sum
    assert part.with_name(part.name + ".src").exists() is with_sum


# --- детектор речи Silero VAD (--vad, №1141) ---------------------------------

def test_cli_vad_downloads_with_sha256_and_custom_url_drops_sha256(data_root, monkeypatch, capsys):
    calls = _record(monkeypatch)
    vad = get_models.VAD_MODELS[get_models.VAD_DEFAULT]
    dest = get_models.vad_target(data_root)

    code, out, err = _run(monkeypatch, capsys, ["--vad"])
    assert code == 0 and err == ""
    assert calls == [(vad.url, dest, vad.size_mb, vad.sha256)]
    assert "Silero VAD включится" in out

    # Повтор при уже стоящем файле 2.1 МБ ничего не качает
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"\x08" + b"\x00" * (2_100_000 - 1))
    calls.clear()
    code, out, err = _run(monkeypatch, capsys, ["--vad"])
    assert code == 0 and err == "" and calls == []
    assert "уже стоит" in out

    # Своя ссылка `--url` сбрасывает sha256 и идёт на указанный адрес
    custom_dest = data_root / "custom_vad.onnx"
    code, out, err = _run(monkeypatch, capsys, [
        "--vad", "--url", "https://example.invalid/vad.onnx", "--dest", str(custom_dest)])
    assert code == 0 and err == ""
    assert calls == [("https://example.invalid/vad.onnx", custom_dest, vad.size_mb, "")]


def test_cli_vad_check_list_and_publish_recipe(data_root, monkeypatch, capsys, tmp_path):
    code, out, err = _run(monkeypatch, capsys, ["--vad", "--check"])
    assert code == 1 and err == ""
    assert "--vad" in out and "--diar" not in out

    code, out, err = _run(monkeypatch, capsys, ["--list"])
    assert code == 0 and err == ""
    assert f"{get_models.VAD_DEFAULT} (по умолчанию)" in out
    assert "--vad" in out

    # Отказ публикации битого .part для VAD печатает рецепт --vad, а не --diar
    part = tmp_path / "vad.onnx.part"
    part.write_text("<html>error</html>", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        get_models._publish("https://example.invalid/vad.onnx", tmp_path / "vad.onnx",
                            part, expect_mb=2, onnx=True, sha256="",
                            what="модели VAD",
                            fix="поставить: .venv/bin/python scripts/get_models.py --vad")
    assert "--vad" in str(exc.value) and "--diar" not in str(exc.value)

