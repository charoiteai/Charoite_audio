"""STT-абстракция: mlx-whisper (дефолт) или parakeet-mlx — оба локальные, Apple Silicon."""
from __future__ import annotations

import numpy as np


#: afconvert без потолка вешал импорт на битом или сетевом входе навсегда (аудит
#: 13.09, DS M4); трёхчасовая запись сводится за минуты. Одна константа на
#: transcribe_file и diarize — два дословных дубля разъезжались бы (GLM r1 по #555).
AFCONVERT_TIMEOUT = 900

DEFAULT_GIGAAM_MODEL = "gigaam-v3-e2e-rnnt"
#: Пересборка (src/rebuild_transcript.py) распознаёт длинные реплики Nemotron без
#: обрывов краёв жёстких 3-секундных чанков; int8 ускоряет CPU-инференс в ~2.5x.
REBUILD_GIGAAM_MODEL = "gigaam-v4-e2e-rnnt"
REBUILD_GIGAAM_QUANTIZATION = "int8"
#: Известные варианты квантизации экспортов onnx-asr (None — базовый fp32).
KNOWN_GIGAAM_QUANTIZATIONS = ("int8", "fp16")


#: Пакеты бэкенда GigaAM, чьи исключения (включая C++ pybind11 в onnxruntime
#: и ошибки кэша huggingface_hub) наследуются напрямую от Exception.
_GIGAAM_ERROR_MODULES = ("onnx_asr", "onnxruntime", "huggingface_hub")
_NEVER_FALLBACK_ERRORS = (
    AssertionError,
    TypeError,
    LookupError,
    AttributeError,
    NameError,
    SyntaxError,
    MemoryError,
)


def _normalize_model_name(raw: object, *, default: str, key: str) -> str:
    """Нормализовать имя модели GigaAM: непустая строка или `default`."""
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, str):
        raise ValueError(f"{key} должен быть строкой или null, получено {raw!r}")
    return raw.strip() or default


def normalize_quantization(raw: object, *, key: str = "stt.gigaam_quantization") -> str | None:
    """Нормализовать имя квантизации onnx-asr: строка в нижнем регистре или None."""
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, str):
        raise ValueError(f"{key} должен быть строкой или null, получено {raw!r}")
    val = raw.strip().lower()
    return val or None


def _resolve_rebuild_spec(cfg: dict) -> tuple[dict, bool, bool, str]:
    """Внутренний разбор профиля пересборки: `(rcfg, explicit, same_as_base, base_model)`.

    Оба профиля (`base` и `rebuild`) валидируются за один проход до загрузки
    модели, чтобы битый тип в базовом конфиге не маскировал сбой загрузки v4.
    """
    s = cfg.get("stt")
    if not isinstance(s, dict) or s.get("backend") != "gigaam":
        return cfg, False, True, ""

    base_model = _normalize_model_name(
        s.get("gigaam_model"), default=DEFAULT_GIGAAM_MODEL, key="stt.gigaam_model"
    )
    base_quant = normalize_quantization(s.get("gigaam_quantization"))

    raw_model = s.get("rebuild_gigaam_model")
    if raw_model is not None and (isinstance(raw_model, bool) or not isinstance(raw_model, str)):
        raise ValueError(
            f"stt.rebuild_gigaam_model должен быть строкой или null, получено {raw_model!r}"
        )
    explicit_model = bool(raw_model and raw_model.strip())
    explicit_quant = "rebuild_gigaam_quantization" in s

    target_model = _normalize_model_name(
        raw_model, default=REBUILD_GIGAAM_MODEL, key="stt.rebuild_gigaam_model"
    )
    if explicit_quant:
        target_quant = normalize_quantization(
            s.get("rebuild_gigaam_quantization"), key="stt.rebuild_gigaam_quantization"
        )
    elif target_model == REBUILD_GIGAAM_MODEL:
        target_quant = REBUILD_GIGAAM_QUANTIZATION
    else:
        target_quant = base_quant

    out_stt = {
        **s,
        "gigaam_model": target_model,
        "gigaam_quantization": target_quant,
    }
    same_as_base = target_model == base_model and target_quant == base_quant
    return {**cfg, "stt": out_stt}, (explicit_model or explicit_quant), same_as_base, base_model


def rebuild_stt_config(cfg: dict) -> tuple[dict, bool]:
    """Вернуть `(cfg_для_пересборки, задано_явно)` без мутации исходного `cfg`.

    Для `stt.backend == "gigaam"` пересборка по умолчанию использует
    `REBUILD_GIGAAM_MODEL` (`gigaam-v4-e2e-rnnt`) с `quantization="int8"`.
    Пользовательские `stt.rebuild_gigaam_model` и `stt.rebuild_gigaam_quantization`
    перекрывают этот выбор; не-gigaam бэкенды возвращаются без изменений.
    """
    rcfg, explicit, _, _ = _resolve_rebuild_spec(cfg)
    return rcfg, explicit


def _can_fallback_rebuild_error(
    exc: Exception, *, explicit: bool, quantization: str | None = None
) -> bool:
    """Допустим ли откат пересборки на базовый STT при этом исключении."""
    if isinstance(exc, _NEVER_FALLBACK_ERRORS):
        return False
    cls_name = type(exc).__name__
    if explicit:
        if isinstance(exc, ValueError):
            return False
        if cls_name == "RepositoryNotFoundError":
            return False
        if cls_name == "ModelFileNotFoundError" and quantization not in (None, *KNOWN_GIGAAM_QUANTIZATIONS):
            return False
    if isinstance(exc, (OSError, RuntimeError)):
        return True
    if not explicit and isinstance(exc, ValueError):
        return True
    top_mod = type(exc).__module__.split(".", 1)[0]
    return top_mod in _GIGAAM_ERROR_MODULES


def load_rebuild_stt(cfg: dict, *, factory=None, log=None) -> "STT":
    """Поднять STT для пересборки: для gigaam по умолчанию gigaam-v4-e2e-rnnt (int8).

    Длинные реплики Nemotron/диаризации не режутся жёсткими 3-секундными чанками
    и ускоряются до 50–70x. При недоступности v4 (офлайн без кэша весов, битый
    кэш ONNX/HF, старый onnx-asr в окружении) откатывается на базовый `factory(cfg)`
    с записью в `log`, не проглатывая явные опечатки пользователя и ошибки кода.
    """
    build = STT if factory is None else factory
    rcfg, explicit, same_as_base, base_model = _resolve_rebuild_spec(cfg)
    if rcfg is cfg or same_as_base:
        return build(rcfg)
    try:
        return build(rcfg)
    except Exception as exc:  # noqa: BLE001 — класс ошибки сужается _can_fallback_rebuild_error
        s_reb = rcfg["stt"]
        if not _can_fallback_rebuild_error(
            exc, explicit=explicit, quantization=s_reb.get("gigaam_quantization")
        ):
            raise
        if log is not None:
            log(f"STT пересборки {s_reb['gigaam_model']} "
                f"({s_reb.get('gigaam_quantization') or 'fp32'}) недоступна "
                f"({type(exc).__name__}: {exc}) — откат на {base_model}")
        return build(cfg)


def _v3_fallback_cfg(cfg: dict) -> dict:
    s = cfg.get("stt")
    if not isinstance(s, dict):
        return cfg
    out_stt = {**s, "gigaam_model": DEFAULT_GIGAAM_MODEL, "gigaam_quantization": None}
    return {**cfg, "stt": out_stt}


def load_live_stt(cfg: dict, *, allow_v4: bool = True, factory=None, log=None) -> "STT":
    """Поднять STT для живого потока (№1234): безопасная работа с gigaam-v4 (int8).

    - Если `stt.backend != "gigaam"` — без изменений.
    - Если `gigaam_model` не задан (None/пусто): при `allow_v4=True` пробует
      `gigaam-v4-e2e-rnnt (int8)` с откатом на `gigaam-v3-e2e-rnnt` при недоступном кэше;
      при `allow_v4=False` (нет Silero VAD, RMS-фолбэк) сразу берёт `gigaam-v3-e2e-rnnt`.
    - Если `gigaam_model == gigaam-v4-e2e-rnnt`: при `allow_v4=False` откатывается на
      `gigaam-v3-e2e-rnnt` с предупреждением (без Silero VAD v4 галлюцинирует на фоне);
      при `allow_v4=True` пробует v4 и откатывается на v3 только при офлайн/битом кэше.
    - Любая другая явно заданная модель (например, `gigaam-v3-e2e-rnnt`) уважается как есть.
    """
    build = STT if factory is None else factory
    s = cfg.get("stt")
    if not isinstance(s, dict) or s.get("backend") != "gigaam":
        return build(cfg)

    raw_live = s.get("live_gigaam_model")
    if raw_live is not None and (isinstance(raw_live, bool) or not isinstance(raw_live, str)):
        raise ValueError(f"stt.live_gigaam_model должен быть строкой или null, получено {raw_live!r}")
    live_str = raw_live.strip() if isinstance(raw_live, str) else ""

    raw_model = s.get("gigaam_model")
    if raw_model is not None and (isinstance(raw_model, bool) or not isinstance(raw_model, str)):
        raise ValueError(f"stt.gigaam_model должен быть строкой или null, получено {raw_model!r}")
    model_str = raw_model.strip() if isinstance(raw_model, str) else ""

    explicit_quant = "live_gigaam_quantization" in s or "gigaam_quantization" in s
    raw_quant = s.get("live_gigaam_quantization") if "live_gigaam_quantization" in s else s.get("gigaam_quantization")
    quant = normalize_quantization(raw_quant)

    # Явное переопределение live_gigaam_model (не v4) или нестандартный gigaam_model уважается как есть.
    if live_str and live_str != REBUILD_GIGAAM_MODEL:
        live_cfg = {**cfg, "stt": {**s, "gigaam_model": live_str, "gigaam_quantization": quant}}
        return build(live_cfg)
    if not live_str and model_str and model_str not in (DEFAULT_GIGAAM_MODEL, REBUILD_GIGAAM_MODEL):
        return build(cfg)

    v3_cfg = _v3_fallback_cfg(cfg)
    if not allow_v4:
        if log is not None and (live_str == REBUILD_GIGAAM_MODEL or model_str == REBUILD_GIGAAM_MODEL):
            log(f"живой STT: без Silero VAD модель {REBUILD_GIGAAM_MODEL} отключена — "
                f"используется {DEFAULT_GIGAAM_MODEL}")
        return build(v3_cfg)

    target_quant = quant if explicit_quant else REBUILD_GIGAAM_QUANTIZATION
    v4_cfg = {
        **cfg,
        "stt": {
            **s,
            "gigaam_model": REBUILD_GIGAAM_MODEL,
            "gigaam_quantization": target_quant,
        },
    }
    try:
        return build(v4_cfg)
    except Exception as exc:  # noqa: BLE001 — класс ошибки сужается _can_fallback_rebuild_error
        if not _can_fallback_rebuild_error(
            exc, explicit=bool(live_str or explicit_quant), quantization=target_quant
        ):
            raise
        if log is not None:
            log(f"живой STT {REBUILD_GIGAAM_MODEL} ({target_quant or 'fp32'}) недоступен "
                f"({type(exc).__name__}: {exc}) — откат на {DEFAULT_GIGAAM_MODEL}")
        return build(v3_cfg)


class STT:
    def __init__(self, cfg: dict):
        import privacy

        # Веса STT качаются лениво, при первом распознавании — то есть
        # посреди встречи. Рубильник «ничего не покидает машину» этого не
        # видел: с пустым кэшем демон уходил на huggingface.co, несмотря на
        # CHAROITE_NO_CLOUD (аудит 16.08). Теперь библиотека знает про
        # офлайн и падает внятно, вместо тихого выхода в сеть.
        privacy.enforce_offline_downloads()

        from vocabulary import compile_rules
        self._vocab_rules = compile_rules(cfg)  # словарь замен на все распознавания
        s = cfg["stt"]
        self.backend = s["backend"]
        self.language = s.get("language", "ru")
        self.model_label: str = self.backend
        if self.backend == "gigaam":
            import onnx_asr  # русский SOTA (Сбер, MIT)

            self.gigaam_model = _normalize_model_name(
                s.get("gigaam_model"), default=DEFAULT_GIGAAM_MODEL, key="stt.gigaam_model"
            )
            self.gigaam_quantization = normalize_quantization(s.get("gigaam_quantization"))
            self.model_label = (
                f"{self.gigaam_model} ({self.gigaam_quantization})"
                if self.gigaam_quantization
                else self.gigaam_model
            )
            # CPU EP принудительно: CoreML-провайдер на GigaAM падает в рантайме,
            # а CPU на M1 Max даёт RTF ~28x (v3 fp32) и ~50–70x (v4 int8)
            load_kw: dict = {"providers": ["CPUExecutionProvider"]}
            if self.gigaam_quantization is not None:
                load_kw["quantization"] = self.gigaam_quantization
            self._model = onnx_asr.load_model(self.gigaam_model, **load_kw)
        elif self.backend == "parakeet":
            from parakeet_mlx import from_pretrained

            self._model = from_pretrained(s["parakeet_model"])
        elif self.backend == "sensevoice":
            # Китайский путь. Whisper тянет мультиязычность и на китайском
            # уступает специализированным моделям; SenseVoice Small — 234 МБ
            # ONNX, работает через тот же sherpa-onnx, что уже стоит ради
            # диаризации, то есть новой зависимости не появляется.
            #
            # `use_itn=True` — обратная нормализация текста: числа и даты
            # приходят цифрами («3点15分» → «3:15»), а не прописью. Для
            # минуток и поручений это разница между «пригодно» и «переписать
            # руками».
            import pathlib

            import sherpa_onnx

            model = pathlib.Path(s.get("sensevoice_model", "models/stt/sensevoice.onnx"))
            if not model.is_absolute():
                # корень спрашиваем на использовании: запомненный при импорте
                # не знал бы корня, названного точкой входа позже (№327)
                from charoite_paths import resolve_root
                model = resolve_root(__file__) / model
            tokens = model.with_name("tokens.txt")
            if not model.exists() or not tokens.exists():
                raise FileNotFoundError(
                    f"модель SenseVoice не найдена: {model}\n"
                    "поставьте её одной командой: "
                    ".venv/bin/python scripts/get_models.py --stt sensevoice")
            self._model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(model),
                tokens=str(tokens),
                # Язык задаётся конфигом: SenseVoice знает пять языков,
                # пустая строка — автоопределение по аудио.
                language="" if self.language in ("auto", "") else self.language,
                use_itn=True,
                num_threads=2,
            )
        elif self.backend in ("mlx_whisper", "whisper"):
            # Оба имени: движок — mlx_whisper, но и комментарий в
            # config.example.yaml, и китайский пресет пишут просто «whisper».
            # Принимать одно из двух значило отдавать пользователю пресет,
            # который падает на первой же строке ValueError.
            import mlx_whisper  # ленивый импорт: тяжёлый

            self._mod = mlx_whisper
            self.model = s["whisper_model"]
        else:
            raise ValueError(
                f"неизвестный stt.backend: {self.backend} "
                f"(ожидается gigaam | parakeet | sensevoice | whisper)")

    @staticmethod
    def to_int16(audio: np.ndarray) -> np.ndarray:
        """float32 [-1, 1] → int16 с клипом: громкий всплеск или NaN без клипа
        переворачивал знак (обёртка int16) и давал треск в распознавании
        (хвост аудита 20.08, DS)."""
        clean = np.nan_to_num(np.asarray(audio, dtype=np.float32), nan=0.0, posinf=1.0, neginf=-1.0)
        return (np.clip(clean, -1.0, 1.0) * 32767).astype("int16")

    def transcribe(self, audio: np.ndarray, samplerate: int) -> str:
        """float32 mono 16kHz → текст. Пустую/шумовую отдачу чистим снаружи."""
        out = self._transcribe_raw(audio, samplerate)
        if self._vocab_rules:
            from vocabulary import apply as _vapply
            out = _vapply(out, self._vocab_rules)
        return out

    def _transcribe_raw(self, audio: np.ndarray, samplerate: int) -> str:
        if self.backend == "gigaam":
            return (self._model.recognize(audio, sample_rate=samplerate) or "").strip()
        if self.backend == "sensevoice":
            # sherpa-onnx работает через поток: создать → накормить → декодировать.
            # Поток одноразовый, поэтому новый на каждый вызов; модель общая.
            stream = self._model.create_stream()
            stream.accept_waveform(samplerate, audio)
            self._model.decode_stream(stream)
            return (stream.result.text or "").strip()
        if self.backend == "parakeet":
            # parakeet_mlx.transcribe принимает только путь к файлу → временный wav
            import tempfile
            import wave as _wave

            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                tmp = f.name
            try:  # finally с самого начала: сбой записи wav не должен копить tmp-файлы
                with _wave.open(tmp, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(samplerate)
                    w.writeframes(self.to_int16(audio).tobytes())
                res = self._model.transcribe(tmp)
                return (getattr(res, "text", None) or str(res)).strip()
            finally:
                import os

                os.unlink(tmp)
        out = self._mod.transcribe(
            audio,
            path_or_hf_repo=self.model,
            language=self.language,
            fp16=True,
            condition_on_previous_text=False,
            no_speech_threshold=0.5,
        )
        return (out.get("text") or "").strip()
