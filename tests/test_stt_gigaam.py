"""Контракт GigaAM v4 (int8) в STT и контуре пересборки (№1142).

Живой поток остаётся на `stt.gigaam_model` (по умолчанию `gigaam-v3-e2e-rnnt`),
а пересборка (`src/rebuild_transcript.py`, длинные реплики Nemotron без обрывов
краёв) для `backend: gigaam` по умолчанию поднимает `gigaam-v4-e2e-rnnt` с
`quantization="int8"` и откатывается на базовый STT при отсутствии кэша/сети
или битом кэше ONNX/HF.
"""
from __future__ import annotations

import pathlib
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import stt as stt_mod  # noqa: E402


def _install_fake_onnx_asr(monkeypatch, calls: list[tuple[tuple, dict]], *, fail=None):
    fake = types.ModuleType("onnx_asr")

    def load_model(*args, **kwargs):
        calls.append((args, kwargs))
        if fail is not None:
            exc = fail(args, kwargs)
            if exc is not None:
                raise exc
        return types.SimpleNamespace(recognize=lambda audio, sample_rate=16000: "текст")

    fake.load_model = load_model
    monkeypatch.setitem(sys.modules, "onnx_asr", fake)


def _make_exc_class(name: str, module: str, base: type[Exception] = Exception) -> type[Exception]:
    return type(name, (base,), {"__module__": module})


def test_stt_passes_gigaam_quantization_only_when_set(monkeypatch):
    calls: list[tuple[tuple, dict]] = []
    _install_fake_onnx_asr(monkeypatch, calls)

    s_default = stt_mod.STT({"stt": {"backend": "gigaam", "gigaam_model": "gigaam-v3-e2e-rnnt"}, "sufler": {}})
    assert calls[-1] == (("gigaam-v3-e2e-rnnt",), {"providers": ["CPUExecutionProvider"]})
    assert s_default.gigaam_quantization is None
    assert s_default.model_label == "gigaam-v3-e2e-rnnt"

    s_int8 = stt_mod.STT({
        "stt": {"backend": "gigaam", "gigaam_model": "gigaam-v4-e2e-rnnt", "gigaam_quantization": " INT8 "},
        "sufler": {},
    })
    assert calls[-1] == (
        ("gigaam-v4-e2e-rnnt",),
        {"providers": ["CPUExecutionProvider"], "quantization": "int8"},
    )
    assert s_int8.gigaam_quantization == "int8"
    assert s_int8.model_label == "gigaam-v4-e2e-rnnt (int8)"

    s_empty = stt_mod.STT({
        "stt": {"backend": "gigaam", "gigaam_model": "gigaam-v4-e2e-rnnt", "gigaam_quantization": "  "},
        "sufler": {},
    })
    assert calls[-1] == (("gigaam-v4-e2e-rnnt",), {"providers": ["CPUExecutionProvider"]})
    assert s_empty.gigaam_quantization is None


@pytest.mark.parametrize("bad", [True, False, 8, ["int8"]])
def test_stt_rejects_non_string_quantization(monkeypatch, bad):
    calls: list[tuple[tuple, dict]] = []
    _install_fake_onnx_asr(monkeypatch, calls)
    with pytest.raises(ValueError, match="gigaam_quantization"):
        stt_mod.STT({"stt": {"backend": "gigaam", "gigaam_quantization": bad}, "sufler": {}})
    assert calls == []


@pytest.mark.parametrize("bad", [True, 4, ["gigaam-v4-e2e-rnnt"]])
def test_stt_rejects_non_string_gigaam_model(monkeypatch, bad):
    calls: list[tuple[tuple, dict]] = []
    _install_fake_onnx_asr(monkeypatch, calls)
    with pytest.raises(ValueError, match="gigaam_model"):
        stt_mod.STT({"stt": {"backend": "gigaam", "gigaam_model": bad}, "sufler": {}})
    assert calls == []


def test_rebuild_stt_config_defaults_to_v4_int8_without_mutating_source():
    cfg = {"stt": {"backend": "gigaam", "gigaam_model": "gigaam-v3-e2e-rnnt"}, "sufler": {}}
    rcfg, explicit = stt_mod.rebuild_stt_config(cfg)
    assert explicit is False
    assert rcfg["stt"]["gigaam_model"] == "gigaam-v4-e2e-rnnt"
    assert rcfg["stt"]["gigaam_quantization"] == "int8"
    assert cfg["stt"] == {"backend": "gigaam", "gigaam_model": "gigaam-v3-e2e-rnnt"}


def test_rebuild_stt_config_leaves_non_gigaam_and_missing_stt_untouched():
    for cfg in (
        {"audio": {"samplerate": 16000}},
        {"stt": {"backend": "parakeet", "parakeet_model": "mlx-community/parakeet-tdt-0.6b-v3"}},
        {"stt": {"backend": "whisper", "whisper_model": "mlx-community/whisper-large-v3-turbo"}},
        {"stt": {"backend": "sensevoice", "sensevoice_model": "models/stt/sensevoice.onnx"}},
    ):
        rcfg, explicit = stt_mod.rebuild_stt_config(cfg)
        assert rcfg is cfg
        assert explicit is False


def test_rebuild_stt_config_respects_explicit_overrides():
    cfg_v3 = {
        "stt": {
            "backend": "gigaam",
            "gigaam_model": "gigaam-v3-e2e-rnnt",
            "rebuild_gigaam_model": "gigaam-v3-e2e-rnnt",
        }
    }
    rcfg, explicit = stt_mod.rebuild_stt_config(cfg_v3)
    assert explicit is True
    assert rcfg["stt"]["gigaam_model"] == "gigaam-v3-e2e-rnnt"
    assert rcfg["stt"]["gigaam_quantization"] is None

    cfg_fp32 = {
        "stt": {
            "backend": "gigaam",
            "gigaam_model": "gigaam-v3-e2e-rnnt",
            "rebuild_gigaam_quantization": None,
        }
    }
    rcfg2, explicit2 = stt_mod.rebuild_stt_config(cfg_fp32)
    assert explicit2 is True
    assert rcfg2["stt"]["gigaam_model"] == "gigaam-v4-e2e-rnnt"
    assert rcfg2["stt"]["gigaam_quantization"] is None


def test_rebuild_stt_config_validates_both_base_and_rebuild_keys_upfront():
    with pytest.raises(ValueError, match="rebuild_gigaam_model"):
        stt_mod.rebuild_stt_config({"stt": {"backend": "gigaam", "rebuild_gigaam_model": 123}})
    with pytest.raises(ValueError, match="rebuild_gigaam_quantization"):
        stt_mod.rebuild_stt_config({"stt": {"backend": "gigaam", "rebuild_gigaam_quantization": True}})
    with pytest.raises(ValueError, match="gigaam_quantization"):
        stt_mod.rebuild_stt_config({"stt": {"backend": "gigaam", "gigaam_quantization": 123}})
    with pytest.raises(ValueError, match="gigaam_model"):
        stt_mod.rebuild_stt_config({"stt": {"backend": "gigaam", "gigaam_model": True}})


def test_load_rebuild_stt_falls_back_on_offline_and_corrupted_backend_cache(monkeypatch):
    ort_invalid = _make_exc_class("InvalidProtobuf", "onnxruntime.capi.onnxruntime_pybind11_state")
    hf_corrupt = _make_exc_class("CorruptedCacheException", "huggingface_hub.errors")
    asr_loading = _make_exc_class("ModelLoadingError", "onnx_asr.utils")

    for err in (
        FileNotFoundError("missing files in local snapshot"),
        ort_invalid("truncated onnx"),
        hf_corrupt("corrupted snapshot"),
        asr_loading("generic load failure"),
        ValueError("Model 'gigaam-v4-e2e-rnnt' is not supported"),
    ):
        calls: list[tuple[tuple, dict]] = []
        logs: list[str] = []

        def fail_v4(args, kwargs, _err=err):
            return _err if args[0] == "gigaam-v4-e2e-rnnt" else None

        _install_fake_onnx_asr(monkeypatch, calls, fail=fail_v4)
        cfg = {"stt": {"backend": "gigaam", "gigaam_model": "gigaam-v3-e2e-rnnt"}, "sufler": {}}
        engine = stt_mod.load_rebuild_stt(cfg, log=logs.append)
        assert engine.gigaam_model == "gigaam-v3-e2e-rnnt"
        assert engine.gigaam_quantization is None
        assert [c[0][0] for c in calls] == ["gigaam-v4-e2e-rnnt", "gigaam-v3-e2e-rnnt"]
        assert any("откат на gigaam-v3-e2e-rnnt" in m for m in logs)


def test_load_rebuild_stt_falls_back_on_real_onnxruntime_exception(monkeypatch):
    """Реальный pybind11-класс onnxruntime (прямой наследник Exception) даёт откат."""
    ort_state = pytest.importorskip("onnxruntime.capi.onnxruntime_pybind11_state")
    calls: list[tuple[tuple, dict]] = []

    def fail_v4(args, kwargs):
        if args[0] == "gigaam-v4-e2e-rnnt":
            return ort_state.InvalidProtobuf("broken onnx")
        return None

    _install_fake_onnx_asr(monkeypatch, calls, fail=fail_v4)
    cfg = {"stt": {"backend": "gigaam", "gigaam_model": "gigaam-v3-e2e-rnnt"}, "sufler": {}}
    engine = stt_mod.load_rebuild_stt(cfg)
    assert engine.gigaam_model == "gigaam-v3-e2e-rnnt"
    assert len(calls) == 2


def test_load_rebuild_stt_does_not_swallow_explicit_typos(monkeypatch):
    model_file_missing = _make_exc_class("ModelFileNotFoundError", "onnx_asr.utils", FileNotFoundError)
    repo_not_found = _make_exc_class("RepositoryNotFoundError", "huggingface_hub.errors", OSError)

    cases = [
        (
            {"rebuild_gigaam_model": "gigaam-v99-typo"},
            ValueError("unknown model"),
        ),
        (
            {"rebuild_gigaam_quantization": "int4"},
            model_file_missing("File 'v?_rnnt_encoder?int4.onnx' not found in path '/cache/v4'"),
        ),
        (
            {"rebuild_gigaam_model": "org/nonexistent-repo"},
            repo_not_found("404 Repository Not Found"),
        ),
    ]
    for extra, err in cases:
        calls: list[tuple[tuple, dict]] = []
        _install_fake_onnx_asr(monkeypatch, calls, fail=lambda _a, _kw, _e=err: _e)
        cfg = {"stt": {"backend": "gigaam", "gigaam_model": "gigaam-v3-e2e-rnnt", **extra}, "sufler": {}}
        with pytest.raises(type(err)):
            stt_mod.load_rebuild_stt(cfg)
        assert len(calls) == 1

    # Но явный валидный rebuild при пустом ИЛИ частичном офлайн-кэше откатывается на базовый STT
    for missing_msg in (
        "File '<missing files in local snapshot>' not found in path 'istupakov/gigaam-v4-onnx'.",
        "File 'v?_rnnt_encoder?int8.onnx' not found in path '/cache/models--istupakov--gigaam-v4-onnx/snapshots/abc'",
    ):
        calls_off: list[tuple[tuple, dict]] = []
        offline_missing = model_file_missing(missing_msg)
        _install_fake_onnx_asr(
            monkeypatch, calls_off,
            fail=lambda args, _kw, _err=offline_missing: _err if args[0] == "gigaam-v4-e2e-rnnt" else None,
        )
        engine = stt_mod.load_rebuild_stt({
            "stt": {
                "backend": "gigaam",
                "gigaam_model": "gigaam-v3-e2e-rnnt",
                "rebuild_gigaam_model": "gigaam-v4-e2e-rnnt",
                "rebuild_gigaam_quantization": "int8",
            },
            "sufler": {},
        })
        assert engine.gigaam_model == "gigaam-v3-e2e-rnnt"
        assert len(calls_off) == 2


@pytest.mark.parametrize("err", [AssertionError("boom"), TypeError("bad sig"), AttributeError("missing")])
def test_load_rebuild_stt_never_swallows_programming_errors(err):
    def broken(_cfg):
        raise err

    cfg = {"stt": {"backend": "gigaam", "gigaam_model": "gigaam-v3-e2e-rnnt"}}
    with pytest.raises(type(err)):
        stt_mod.load_rebuild_stt(cfg, factory=broken)


def test_load_rebuild_stt_does_not_retry_when_base_matches_rebuild(monkeypatch):
    calls: list[tuple[tuple, dict]] = []
    _install_fake_onnx_asr(
        monkeypatch, calls,
        fail=lambda _args, _kwargs: FileNotFoundError("no cache"),
    )
    cfg = {
        "stt": {
            "backend": "gigaam",
            "gigaam_model": "gigaam-v4-e2e-rnnt",
            "gigaam_quantization": "int8",
        },
        "sufler": {},
    }
    with pytest.raises(FileNotFoundError, match="no cache"):
        stt_mod.load_rebuild_stt(cfg)
    assert len(calls) == 1
