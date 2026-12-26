# Voice conversations on Mac

**English** · [Русский](ru/VOICE.md)

Click **Talk** on **Today**, or **Voice** in local chat. Grant microphone access on first use. Wait for **Listening** and say “О чём поговорим?” (What shall we talk about?). Charoite sends the turn when you pause. You can also click **Send** to finish sooner.

When hardware echo cancellation (VoiceProcessingIO) is active on your microphone, you can interrupt the assistant naturally with your voice: speaking briefly ducks playback, and sustained speech cuts the reply short and opens the microphone for your next question. When VoiceProcessingIO is unavailable, the microphone stays off during playback and you can still click the orb or **Interrupt** to cut the reply short. Before listening, the app checks that all speech players have released the output lock (holding a shared lock only during AEC barge-in monitoring, which still yields to an exclusive meeting recording lock). If the output is still busy, resume manually when playback ends. After a short pause, Charoite listens again. You can switch sections while keeping the conversation open.

Click **Pause** while listening, or say “Стоп” (Stop) or “Пока” (Bye). Use the button if your words are misheard. Click **Listen** to resume. **Close** ends the session and clears the last exchange from the screen. Hiding or closing the last window with voice controls stops capture. Opening the window again does not start the microphone. Starting a meeting recording stops voice mode. Reopen it manually to continue.

## Requirements

- A microphone on macOS. Charoite prefers system echo cancellation through VoiceProcessingIO and falls back cleanly to standard capture if a device does not support VoiceProcessingIO (keeping the microphone closed during playback with a longer anti-echo pause).
- A speech recognition model installed in advance. GigaAM works for Russian. Voice mode supports configured GigaAM, SenseVoice, MLX Whisper and Whisper adapters that accept audio in memory. It will not create a temporary WAV for Parakeet.
- Local Ollama 0.34.4 or later with the models installed. Check your tags with `ollama list`. The `voice.fast_model` and `voice.deep_model` settings override `llm.small_model` and `llm.model`. Voice mode rejects cloud tags, non-loopback destinations and redirects.
- For meeting answers, configure the primary graph in the app. Graph documents stay unchanged. Voice mode reuses the shared local search index in `data/graph_projection` when present (throttled by `voice.projection_sync_interval_s`, falling back to the latest snapshot while another process syncs) or keeps a separate index in `data/voice_cache`. Protect these indexes like the source documents.

This example for `config/config.yaml` uses the built-in Russian macOS voice. To read replies silently, set `tts_backend: "null"` as a quoted string.

```yaml
voice:
  fast_model: qwen3.5:4b
  deep_model: qwen4:35b-a3b
  tts_backend: macos_say
  tts_voice: Milena
```

## Having a conversation

Once Charoite suggests a topic and starts listening again, reply “Да, давай” (Yes, let's) or “Расскажи ещё” (Tell me more) in the same voice session. For casual conversation and general questions, the small local model answers directly without searching your notes. It can use up to eight recent exchanges by default. If you explicitly set `voice.web_search_enabled: true` (and do not set `privacy.no_cloud: true`), general public lookups (such as encyclopedia queries or weather) can query four allowlisted HTTPS-only public hosts (`ru.wikipedia.org`, `en.wikipedia.org`, `geocoding-api.open-meteo.com`, `api.open-meteo.com`) after passing a fail-closed outbound privacy filter that merges a fresh full vault filename scan with the SQLite projection and `sufler.vocabulary` before each lookup and blocks graph names, vocabulary terms, non-web session history tokens, work/personal keywords, and PII (always off under `CHAROITE_NO_CLOUD=1` / `SUFLER_NO_CLOUD=1`, `privacy.no_cloud: true` or invalid `privacy` config, live meetings, cancellation, and `session_no_lookup`, re-checked before every request in multi-step lookups; the local filter is heuristic and is not an absolute guarantee against arbitrary private phrasing). To disable note lookups for the rest of the voice session, say “Не ищи в записях” or “Давай сегодня без записей”. The restriction stays active across meeting pauses until you close the voice session, while a one-off opt-out attached to a question only affects that turn. Close the session to clear this context.

## Asking about a meeting

Try asking “Что решили по релизу Альфа?” Charoite searches the graph and asks the model to pick one excerpt with the current decision. For the original plan, ask “Когда первоначально планировали релиз Альфа?” To compare dates, ask “Сравни первоначальный и новый сроки релиза Альфа.” The model can select two excerpts for a comparison or for two separate questions in one request.

You hear the source name and an excerpt. Charoite uses the dossier index for topic aliases and skips dossier summaries that could repeat an outdated decision. If there is no supporting evidence, Charoite says so. If the selection is invalid or the connection breaks, Charoite asks you to clarify the question. Source selection can be wrong. Check important decisions against the originals.

Charoite uses the wording, graph entity titles, `sufler.vocabulary` terms, and the previous turn to choose whether to search. It can misinterpret an ambiguous question. Mention the meeting or project by name if it asks for clarification. Meeting excerpts stay out of the small model's conversation history. Optional `voice.grounded_synthesis: true` enables a short spoken summary over verified excerpts with heuristic checks (dates, numbers, named entities, citations, and caveat/polarity preservation, falling back to verbatim excerpts on mismatch; still verify critical decisions against the originals), and `voice.work_followup_carryover: true` keeps an isolated topic hint for adjacent work follow-ups within 90 s without leaking it into casual chat history. Setting `voice.projection_sync_interval_s: 0` disables the automatic 120 s sync throttle on the shared projection.

## Privacy and playback

Voice questions and replies stay out of chat history. The last exchange remains on screen. For meeting questions you can read the answer during playback and open the linked notes. In casual conversation, the text appears when playback ends. Separately operated Ollama and speech services have their own retention and access settings. Cancel stops playback and closes the connection. A separate local server may finish an ongoing computation later. When running the worker from a terminal, an ongoing speech recognition call can also finish after cancellation.

## During a meeting recording

Both voice backends and full-duplex AEC barge-in monitoring hold only a shared lock (`O_SHLOCK`) on the empty `logs/voice-output.lock` file during playback. A meeting recording requires an exclusive lock (`O_EXLOCK`) for its entire duration, so barge-in monitoring always yields to meetings. If a reply is still playing after a restart, the app waits for silence or asks you to try starting the recording again.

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

The app runs `src/voice.py --mode ndjson --force`. The initial `ready` event includes `meeting_active`. The `audio` command carries Base64-encoded mono 16 kHz audio in `pcm_s16le`. For meeting answers, `answer_ready` provides the text and relative paths in `source_rels`. For audible backends, `speech_state` and `speech_level` drive the live audio orb. A turn ends with `turn_done` (including recoverable `empty_utterance` outcomes) or `error`. Use `stop` or EOF to end the process. Wait for the answer first if you need it.

Send `cancel` with a unique `cancel_id` to interrupt a turn. Reopen the microphone only after a matching `cancelled` event with `audio_stopped` set to true. A timeout or unconfirmed stop requires a manual restart. A meeting pause or an interruption can carry `session_no_lookup`. To keep a conversation private when the worker restarts, send `set_session_no_lookup` with `enabled` set to true and wait for confirmation before capturing audio. If the worker disappears during a turn, the app keeps meeting search off until you close the conversation.
