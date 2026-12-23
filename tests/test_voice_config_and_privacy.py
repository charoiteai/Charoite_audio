"""Strict privacy, loopback admission, and mutation-critical door tests for Charoite Voice."""
from __future__ import annotations

import json
import threading
import pytest

from charoite_voice.config import (
    VoiceConfig,
    VoiceConfigError,
    load_voice_config,
    validate_local_model_tag,
    validate_loopback_url,
)
from charoite_voice.llm_client import SentenceChunker, StreamMetrics, VoiceLLMClient
from charoite_voice.tts import LocalHttpTTSBackend


class _FakeResp:
    def __init__(
        self,
        status_code: int = 200,
        *,
        lines: list[bytes] | None = None,
        content: bytes = b"",
        text: str = "",
        json_body: dict | None = None,
    ):
        self.status_code = status_code
        self._lines = lines or []
        self.content = content
        self.text = text
        self._json_body = json_body
        self.closed = False

    def iter_lines(self):
        yield from self._lines

    def iter_content(self, chunk_size):
        assert chunk_size == 16384
        yield self.content

    def json(self):
        if self._json_body is None:
            raise ValueError("not json")
        return self._json_body

    def close(self) -> None:
        self.closed = True


class _CaptureSession:
    def __init__(self, resp: _FakeResp, *, version_resp: _FakeResp | None = None):
        self.resp = resp
        self.version_resp = version_resp or _FakeResp(200, json_body={"version": "0.40.21"})
        self.calls: list[dict] = []
        self.get_calls: list[dict] = []

    def get(self, url, **kwargs):
        self.get_calls.append({"url": url, "kwargs": kwargs})
        return self.version_resp

    def post(self, url, **kwargs):
        self.calls.append({"url": url, "kwargs": kwargs})
        return self.resp

    def close(self) -> None:
        pass


# --- validate_loopback_url (mutation_critical) ------------------------------

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("http://127.0.0.1:11434", "http://127.0.0.1:11434"),
        ("http://localhost:11434/", "http://localhost:11434"),
        ("https://[::1]:8443/", "https://[::1]:8443"),
    ],
)
def test_validate_loopback_url_accepts_loopback(raw: str, expected: str):
    assert validate_loopback_url(raw, field_name="voice.ollama_url") == expected


def test_validate_loopback_url_accepts_ws_when_allowed():
    assert (
        validate_loopback_url("ws://127.0.0.1:9000/", field_name="rt", allowed_schemes=("ws", "wss"))
        == "ws://127.0.0.1:9000"
    )
    assert (
        validate_loopback_url("wss://[::1]:9443/", field_name="rt", allowed_schemes=("ws", "wss"))
        == "wss://[::1]:9443"
    )
    with pytest.raises(VoiceConfigError, match="loopback"):
        validate_loopback_url("ws://192.168.1.10:9000", field_name="rt", allowed_schemes=("ws", "wss"))


@pytest.mark.parametrize(
    "bad,reason",
    [
        ("", "non-empty URL"),
        ("   ", "non-empty URL"),
        (True, "non-empty URL"),
        (123, "non-empty URL"),
        ("http://192.168.1.10:11434", "loopback"),
        ("https://api.openai.com/v1", "loopback"),
        ("http://10.0.0.5:11434", "loopback"),
        ("http://user:pass@127.0.0.1:11434", "credentials"),
        ("http://user@127.0.0.1:11434", "credentials"),
        ("http://:pass@127.0.0.1:11434", "credentials"),
        ("ftp://127.0.0.1:11434", "unsupported scheme"),
        ("http://[fe80::1%25en0]:11434", "percent-encoded"),
        ("http://:11434", "missing a hostname"),
        ("http://[::1", "malformed"),
        ("http://127.0.0.1:70000", "malformed"),
        ("http://localhost:0", "base URL"),
        ("http://localhost?a=b", "base URL"),
        ("http://localhost#frag", "base URL"),
        ("ws://127.0.0.1:11434", "unsupported scheme"),
    ],
)
def test_validate_loopback_url_rejects_remote_and_malformed(bad, reason):
    with pytest.raises(VoiceConfigError, match=reason):
        validate_loopback_url(bad, field_name="voice.ollama_url")


# --- validate_local_model_tag (mutation_critical) ---------------------------

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("qwen3.5:4b", "qwen3.5:4b"),
        ("  qwen4:35b-a3b  ", "qwen4:35b-a3b"),
        ("gemma4:12b", "gemma4:12b"),
    ],
)
def test_validate_local_model_tag_accepts_local(raw: str, expected: str):
    assert validate_local_model_tag(raw, field_name="voice.fast_model") == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        None,
        False,
        42,
        ["qwen4:35b-a3b"],
        "qwen4:cloud",
        "qwen4:35b-cloud",
        "qwen4:local:cloud",
        "qwen4 35b",
    ],
)
def test_validate_local_model_tag_rejects_cloud_and_invalid(bad):
    with pytest.raises(VoiceConfigError):
        validate_local_model_tag(bad, field_name="voice.deep_model")


# --- load_voice_config opt-in & validation ----------------------------------

def test_load_voice_config_strict_opt_in_and_loopback_enforcement():
    # Missing or non-bool enabled stays False.
    cfg_default = load_voice_config({})
    assert cfg_default.enabled is False
    assert cfg_default.ollama_url == "http://127.0.0.1:11434"

    cfg_str = load_voice_config({"voice": {"enabled": "true"}})
    assert cfg_str.enabled is False

    cfg_on = load_voice_config({"voice": {"enabled": True, "tts_backend": "null"}})
    assert cfg_on.enabled is True
    assert cfg_on.tts_backend == "null"

    # Even if llm.allow_remote=True, voice mode refuses remote base_url!
    with pytest.raises(VoiceConfigError):
        load_voice_config({
            "llm": {"base_url": "http://192.168.1.50:11434", "allow_remote": True},
            "voice": {"enabled": True},
        })
    # Without allow_remote, privacy.llm_base_url refusal is surfaced as VoiceConfigError.
    with pytest.raises(VoiceConfigError):
        load_voice_config({
            "llm": {"base_url": "http://192.168.1.50:11434"},
            "voice": {"enabled": True},
        })
    # Loopback llm.base_url is inherited cleanly through privacy.llm_base_url.
    cfg_inherited = load_voice_config({"llm": {"base_url": "http://localhost:11434/"}})
    assert cfg_inherited.ollama_url == "http://localhost:11434"
    # Explicit loopback voice.ollama_url overrides a remote llm.base_url.
    cfg_override = load_voice_config({
        "llm": {"base_url": "http://192.168.1.50:11434"},
        "voice": {"ollama_url": "http://127.0.0.1:11434/"},
    })
    assert cfg_override.ollama_url == "http://127.0.0.1:11434"
    # Excessive HTTP timeout or TTS rate rejected.
    with pytest.raises(VoiceConfigError):
        load_voice_config({"voice": {"llm_timeout_s": 999.0}})
    with pytest.raises(VoiceConfigError):
        load_voice_config({"voice": {"tts_rate": 900}})

    # Invalid backend / aec_mode / tts_url / empty ollama_url / negative temperature / leading '-' voice rejected.
    with pytest.raises(VoiceConfigError):
        load_voice_config({"voice": {"tts_backend": "cloud_eleven"}})
    with pytest.raises(VoiceConfigError):
        load_voice_config({"voice": {"aec_mode": "magic"}})
    with pytest.raises(VoiceConfigError):
        load_voice_config({"voice": {"tts_backend": "local_http", "tts_url": "https://tts.example.com"}})
    with pytest.raises(VoiceConfigError):
        load_voice_config({"voice": {"ollama_url": ""}})
    with pytest.raises(VoiceConfigError):
        load_voice_config({"voice": {"temperature": -0.0005}})
    with pytest.raises(VoiceConfigError):
        load_voice_config({"voice": {"tts_voice": "-f"}})
    with pytest.raises(VoiceConfigError):
        load_voice_config({"voice": "not-a-dict"})


# --- VoiceLLMClient.stream_chat (mutation_critical) -------------------------

def test_llm_stream_chat_enforces_no_proxy_no_redirects_and_revalidates():
    lines = [
        json.dumps({"message": {"content": "Привет, "}, "done": False}).encode(),
        json.dumps({"message": {"content": "мир!"}, "done": True}).encode(),
    ]
    resp = _FakeResp(200, lines=lines)
    sess = _CaptureSession(resp)
    cfg = VoiceConfig(enabled=True, ollama_url="http://127.0.0.1:11434", fast_model="qwen3.5:4b")
    client = VoiceLLMClient(cfg, session=sess)

    metrics = StreamMetrics(model="qwen3.5:4b", tier="fast", epoch=1)
    chunks = list(
        client.stream_chat(
            tier="fast",
            messages=[{"role": "user", "content": "hi"}],
            epoch=1,
            metrics_out=metrics,
        )
    )
    assert "".join(chunks) == "Привет, мир!"
    assert resp.closed is True
    assert metrics.ttft_ms is not None
    assert len(sess.calls) == 1
    call = sess.calls[0]
    assert call["url"] == "http://127.0.0.1:11434/api/chat"
    assert call["kwargs"]["allow_redirects"] is False
    assert call["kwargs"]["proxies"] == {"http": None, "https": None, "all": None}
    assert call["kwargs"]["stream"] is True
    assert call["kwargs"]["timeout"] == (5.0, 45.0)
    assert call["kwargs"]["json"]["model"] == "qwen3.5:4b:local"
    assert call["kwargs"]["json"]["stream"] is True
    assert call["kwargs"]["json"]["think"] is False
    assert call["kwargs"]["json"]["truncate"] is False
    assert call["kwargs"]["json"]["shift"] is False
    assert call["kwargs"]["json"]["options"]["num_predict"] == cfg.fast_num_predict
    assert client.evicted_count == 0
    assert metrics.chars == len("Привет, мир!")
    assert len(sess.get_calls) == 1
    assert sess.get_calls[0]["url"] == "http://127.0.0.1:11434/api/version"
    assert sess.get_calls[0]["kwargs"]["allow_redirects"] is False
    assert sess.get_calls[0]["kwargs"]["proxies"] == {"http": None, "https": None, "all": None}
    assert sess.get_calls[0]["kwargs"]["timeout"] == (3.0, 5.0)

    # Mutating URL or model tag after construction is STILL blocked at call boundary.
    client.ollama_url = "https://evil.example.com"
    with pytest.raises(VoiceConfigError):
        list(client.stream_chat(tier="fast", messages=[], epoch=2))
    client.ollama_url = "http://127.0.0.1:11434"
    client.deep_model = "qwen4:cloud"
    with pytest.raises(VoiceConfigError):
        list(client.stream_chat(tier="deep", messages=[], epoch=2))


def test_llm_stream_chat_requires_ollama_0344_and_rejects_truncated_stream():
    cfg = VoiceConfig(enabled=True)
    # Old Ollama version refused.
    old_sess = _CaptureSession(_FakeResp(200), version_resp=_FakeResp(200, json_body={"version": "0.34.3"}))
    c_old = VoiceLLMClient(cfg, session=old_sess)
    with pytest.raises(RuntimeError, match="0.34.4"):
        list(c_old.stream_chat(tier="fast", messages=[], epoch=1))

    # /api/version redirect refused.
    redir_ver = _CaptureSession(_FakeResp(200), version_resp=_FakeResp(302))
    c_redir = VoiceLLMClient(cfg, session=redir_ver)
    with pytest.raises(RuntimeError, match="redirect"):
        list(c_redir.stream_chat(tier="fast", messages=[], epoch=1))

    # Truncated stream without done=true raises instead of returning partial output.
    trunc = _CaptureSession(
        _FakeResp(200, lines=[json.dumps({"message": {"content": "обрезано"}, "done": False}).encode()])
    )
    c_trunc = VoiceLLMClient(cfg, session=trunc)
    with pytest.raises(RuntimeError, match="truncated"):
        list(c_trunc.stream_chat(tier="fast", messages=[], epoch=1))


def test_llm_stream_chat_refuses_redirects_http_errors_and_stream_errors():
    cfg = VoiceConfig(enabled=True)
    # 302 redirect must raise and close socket.
    r_redir = _FakeResp(302)
    c_redir = VoiceLLMClient(cfg, session=_CaptureSession(r_redir))
    with pytest.raises(RuntimeError, match="redirect"):
        list(c_redir.stream_chat(tier="fast", messages=[], epoch=1))
    assert r_redir.closed is True

    # 503 busy error raises.
    r_503 = _FakeResp(503, text="model busy")
    c_503 = VoiceLLMClient(cfg, session=_CaptureSession(r_503))
    with pytest.raises(RuntimeError, match="503"):
        list(c_503.stream_chat(tier="fast", messages=[], epoch=1))

    # In-stream JSON error frame raises.
    r_err = _FakeResp(200, lines=[json.dumps({"error": "runner crashed"}).encode()])
    c_err = VoiceLLMClient(cfg, session=_CaptureSession(r_err))
    with pytest.raises(RuntimeError, match="stream error"):
        list(c_err.stream_chat(tier="fast", messages=[], epoch=1))

    # Pre-cancelled event yields nothing and makes zero HTTP calls.
    sess_unused = _CaptureSession(_FakeResp(200))
    c_cancel = VoiceLLMClient(cfg, session=sess_unused)
    ev = threading.Event()
    ev.set()
    m = StreamMetrics(model="qwen3.5:4b", tier="fast", epoch=1)
    assert list(c_cancel.stream_chat(tier="fast", messages=[], epoch=1, cancel_event=ev, metrics_out=m)) == []
    assert m.cancelled is True
    assert sess_unused.calls == [] and sess_unused.get_calls == []


# --- LocalHttpTTSBackend.synthesize_pcm (mutation_critical) -----------------

def test_local_http_tts_enforces_loopback_no_proxy_no_redirects():
    resp = _FakeResp(200, content=b"\x00\x01\x02\x03")
    sess = _CaptureSession(resp)
    tts = LocalHttpTTSBackend(base_url="http://127.0.0.1:8880", session=sess)
    pcm = tts.synthesize_pcm("Привет")
    assert pcm == b"\x00\x01\x02\x03"
    assert resp.closed is True
    call = sess.calls[0]
    assert call["url"] == "http://127.0.0.1:8880/v1/audio/speech"
    assert call["kwargs"]["allow_redirects"] is False
    assert call["kwargs"]["proxies"] == {"http": None, "https": None, "all": None}
    assert call["kwargs"]["timeout"] == (5.0, 20.0)
    assert call["kwargs"]["json"] == {
        "model": "qwen3-tts",
        "voice": "ru",
        "input": "Привет",
        "response_format": "pcm",
    }

    # Short timeout caps connect timeout too.
    resp_short = _FakeResp(200, content=b"\x01\x02")
    sess_short = _CaptureSession(resp_short)
    tts_short = LocalHttpTTSBackend(base_url="http://127.0.0.1:8880", timeout_s=2.0, session=sess_short)
    assert tts_short.synthesize_pcm("Ок") == b"\x01\x02"
    assert sess_short.calls[0]["kwargs"]["timeout"] == (2.0, 2.0)

    # Redirects (including exact lower boundary 300) refused and closed.
    for code in (300, 301):
        r_redir = _FakeResp(code)
        tts_redir = LocalHttpTTSBackend(base_url="http://127.0.0.1:8880", session=_CaptureSession(r_redir))
        with pytest.raises(RuntimeError, match="redirect"):
            tts_redir.synthesize_pcm("Привет")
        assert r_redir.closed is True

    # HTTP errors may include private text. Never propagate the response body.
    long_body = "tts overloaded " + ("z" * 200)
    r_503 = _FakeResp(503, text=long_body)
    tts_503 = LocalHttpTTSBackend(base_url="http://127.0.0.1:8880", session=_CaptureSession(r_503))
    with pytest.raises(RuntimeError, match="503") as exc_info:
        tts_503.synthesize_pcm("Привет")
    assert "tts overloaded" not in str(exc_info.value)
    assert r_503.closed is True

    # Post-init mutation to remote host refused.
    tts.base_url = "https://remote-tts.example.com"
    with pytest.raises(VoiceConfigError):
        tts.synthesize_pcm("Привет")


def test_macos_say_backend_passes_text_via_stdin_never_cli_args(monkeypatch):
    from charoite_voice.tts import MacOSSayBackend

    with pytest.raises(ValueError):
        MacOSSayBackend(voice="-f")

    captured: dict = {}

    class _FakeStdin:
        def __init__(self):
            self.buf = bytearray()
            self.closed = False

        def write(self, data: bytes):
            self.buf.extend(data)

        def close(self):
            self.closed = True

    class _FakeProc:
        def __init__(self, cmd, **kwargs):
            captured["cmd"] = list(cmd)
            captured["kwargs"] = kwargs
            self.stdin = _FakeStdin()

        def poll(self):
            return 0

        def wait(self, timeout=None):
            _ = timeout
            return 0

    monkeypatch.setattr("charoite_voice.tts.subprocess.Popen", _FakeProc)
    backend = MacOSSayBackend(voice="Milena", rate=190)
    handle = backend.start_prepared("-f /etc/hosts -o /tmp/pwn.aiff")
    assert handle.wait() is True
    assert "-f" in captured["cmd"] and captured["cmd"][-2:] == ["-f", "-"]
    assert "/etc/hosts" not in " ".join(captured["cmd"])
    assert "/tmp/pwn.aiff" not in " ".join(captured["cmd"])
    assert b"-f /etc/hosts -o /tmp/pwn.aiff" in bytes(handle._proc.stdin.buf)
    assert handle._proc.stdin.closed is True


# --- SentenceChunker Russian abbreviations & dates --------------------------

def test_sentence_chunker_preserves_russian_abbreviations_and_dates():
    chunker = SentenceChunker(min_chars=10)
    text = "Встреча 12.12.2026 прошла с А. С. Ивановым и т.д. по плану. Итоги готовы! "
    out = []
    for ch in text:
        out.extend(chunker.feed(ch))
    tail = chunker.flush()
    if tail:
        out.append(tail)
    assert len(out) == 2
    assert out[0] == "Встреча 12.12.2026 прошла с А. С. Ивановым и т.д. по плану."
    assert out[1] == "Итоги готовы!"
