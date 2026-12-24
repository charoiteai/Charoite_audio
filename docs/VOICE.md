# Voice questions in local chat

**English** · [Русский](ru/VOICE.md)

Click **Talk** on the **Today** screen (or **Voice** in local chat) on your Mac. Grant microphone access on first use. Wait for the animated audio-reactive orb to start listening and speak naturally — the app automatically detects the pause at the end of your phrase and sends it without needing a second click (and caps a single phrase at 30 seconds). You can still click **Send** to send immediately, **Pause** to hold listening, or click the orb while the assistant is answering to **Interrupt** and ask a follow-up right away. The dictation button in local chat still inserts text into your draft.

After the reply finishes, Charoite automatically returns to listening after a short anti-echo pause so you can keep talking across multiple turns, and keeps the dialog open while you switch tabs or open source links. Say “пока” / “стоп” or click **Pause** to stop auto-listening, or click **Close** to end the voice process and clear the last exchange from the screen. The microphone is off during playback. Starting a meeting stops voice mode. It stays off until you start it again. Both speech players hold a shared lock on the empty `logs/voice-output.lock` file. Meeting capture must obtain exclusive access before startup and keeps it through shutdown. After an app restart, an old reply cannot start playing during capture. If playback is still ending, the app waits briefly or asks you to try again.

## Requirements

- A microphone on macOS. Charoite prefers system echo cancellation through VoiceProcessingIO and falls back cleanly to standard capture if a device does not support VoiceProcessingIO (keeping the microphone closed during playback with a longer anti-echo pause).
- A speech recognition model installed in advance. GigaAM works for Russian. Voice mode supports configured GigaAM, SenseVoice, MLX Whisper and Whisper adapters that accept audio in memory. It will not create a temporary WAV for Parakeet.
- Local Ollama 0.34.4 or later with the models installed. Check your tags with `ollama list`. The `voice.fast_model` and `voice.deep_model` settings override `llm.small_model` and `llm.model`. Voice mode rejects cloud tags, non-loopback destinations and redirects.
- For meeting answers, configure the primary graph in the app. Graph documents stay unchanged. The local search index in `data/voice_cache` can contain graph text. Protect it like the source documents.

This example for `config/config.yaml` uses the built-in Russian macOS voice. To read replies silently, set `tts_backend: "null"` as a quoted string.

```yaml
voice:
  fast_model: qwen3.5:4b
  deep_model: qwen4:35b-a3b
  tts_backend: macos_say
  tts_voice: Milena
```

Try asking “Что решили по релизу Альфа?” Charoite searches the graph and asks the model to pick one excerpt with the current decision. For the original plan, ask “Когда первоначально планировали релиз Альфа?” To compare dates, ask “Сравни первоначальный и новый сроки релиза Альфа.” The model can select two excerpts for a comparison or for two separate questions in one request.

You hear the source name and an excerpt. Charoite uses the dossier index for topic aliases and skips dossier summaries that could repeat an outdated decision. If there is no supporting evidence, Charoite says so. If the selection is invalid or the connection breaks, Charoite asks you to clarify the question. Source selection can be wrong. Check important decisions against the originals.

Greetings go to the small model. Voice questions and replies stay out of chat history. The last exchange remains on screen. You can read the reply during playback and open matching notes using the links below it. Separately operated Ollama and speech services have their own retention and access settings. Cancel stops playback and closes the connection. A separate local server may finish an ongoing computation later. When running the worker from a terminal, an ongoing speech recognition call can also finish after cancellation.

## Neural speech on Apple Silicon

You can use your own local MLX Audio server for speech. Installing packages and fetching weights require internet access. Use a separate environment on the same Mac. Keep downloads disabled while handling questions.

```sh
python3.12 -m venv .venv-voice-tts
.venv-voice-tts/bin/python -m pip install 'mlx-audio[server,tts]==0.6.13'
.venv-voice-tts/bin/hf download mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-bf16
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 .venv-voice-tts/bin/python -m mlx_audio.server --host 127.0.0.1 --port 8880
```

Replace the speech settings within the same `voice` section. Leave the server terminal open and press Ctrl+C when you are done. Switch back to `macos_say` and `Milena` if the service is unavailable.

```yaml
voice:
  tts_backend: local_http
  tts_url: http://127.0.0.1:8880
  tts_model: mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-bf16
  tts_voice: Vivian
```

The server must accept `POST /v1/audio/speech` and return raw 16-bit mono PCM at 24 kHz. Use a trusted local service because it receives spoken text including source excerpts.

## Checking a source installation

The commands below assume the code and data are in the same checkout. For split installations point `CHAROITE_ROOT` at the actual data directory. Without an explicit click or `--force`, starting the process requires `voice.enabled: true`. The interactive CLI accepts typed input.

```sh
.venv/bin/python scripts/voice_bench.py --mock
export CHAROITE_ROOT="$PWD"
.venv/bin/python src/voice.py --force --tts null --ask "Что решили по релизу?" --json
.venv/bin/python src/voice.py --force --mode cli
.venv/bin/python scripts/voice_bench.py --live --rounds 3
```

Both benchmarks use a synthetic graph and simulated playback. Only `--live` calls Ollama. `memory_llm_ttft_ms` measures time to the first model token. `grounded_model_turns` counts correct answers backed by model-selected sources. Fallbacks are counted separately. Playback timings do not measure speaker latency.

The app runs `src/voice.py --mode ndjson --force`. The initial `ready` event includes `meeting_active`. The `audio` command carries Base64-encoded mono 16 kHz audio in `pcm_s16le`. Before playback, `answer_ready` provides the text and relative paths in `source_rels`. For audible backends, `speech_state` and `speech_level` drive the live audio orb. A turn ends with `turn_done` (including recoverable `empty_utterance` outcomes) or `error`. Use `cancel` to interrupt a turn and `stop` or EOF to end the process. Wait for a reply before sending `stop` if you need the result.
