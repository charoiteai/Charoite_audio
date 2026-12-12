---
layout: post
title: "Streaming VAD, GigaAM v4 int8, and a Windows pilot"
date: 2026-12-12 07:35:00 +0300
---

Fixed three-second audio windows were easy to reason about, but they cut
phrases mid-word and fed quiet room noise straight into speech recognition.
When we first tested `gigaam-v4-e2e-rnnt` (`int8`) on fixed chunks, offline
rebuild sped up immediately ([PR994](https://github.com/charoiteai/Charoite_audio/pull/994),
~2.6x faster than `v3 fp32`), while live streaming suffered edge cutoffs and
spurious short utterances on noisy microphones.

[PR997](https://github.com/charoiteai/Charoite_audio/pull/997) fixes the
chunker rather than patching around its output. Under `audio.chunk_mode: auto`,
a streaming Silero VAD phrase cutter (`VadPhraseCutter`) cuts utterances on
0.40 s pauses up to a 6 s ceiling and trims interval echo spans before
recognition. Both live streaming (`load_live_stt`) and post-meeting rebuild
now default to `gigaam-v4-e2e-rnnt` (`int8`). On our control recording, live
STT ran roughly 3.5x faster than `v3 fp32` and live WER dropped by half
compared to fixed 3 s windows. The fallback is explicit: if Silero VAD is
unavailable or `v4` weights are missing offline (for example under
`CHAROITE_NO_CLOUD`), the live stream logs the reason and falls back to
`gigaam-v3-e2e-rnnt`.

On the desktop side, Charoite now has a pilot Windows x86_64 client in `main`
([PR981](https://github.com/charoiteai/Charoite_audio/pull/981),
[PR984](https://github.com/charoiteai/Charoite_audio/pull/984),
[PR988](https://github.com/charoiteai/Charoite_audio/pull/988)). Rather than
rewriting the Python pipeline, the client runs the same daemon over NDJSON
under a thin Tauri v2 shell with native WASAPI loopback capture (system audio
and microphone, no virtual audio drivers) and a four-tab zero-npm UI. CI on
`windows-latest` builds and verifies a self-contained portable pilot archive
(`Charoite-Windows-Pilot-x86_64.zip`) from a hash-locked Windows dependency
file. This is a pilot MVP, not a signed Windows installer and not yet full
feature parity with the macOS app.

Five smaller changes landed alongside these to make daily meeting work less
manual:

- **Mid-meeting bookmarks** ([PR996](https://github.com/charoiteai/Charoite_audio/pull/996)):
  click the bookmark button or press `⌘⇧M` (or send `mark [note]` to the
  daemon) to pin a decision, figure or risk without waking the LLM. Bookmarks
  survive transcript rebuilds and pass into minutes and debrief.
- **Read-only MCP memory tools** ([PR995](https://github.com/charoiteai/Charoite_audio/pull/995)):
  `src/mcp_server.py` adds `sufler_search_memory`, `sufler_dossier`,
  `sufler_meetings` and `sufler_tasks`, scoped strictly to `CHAROITE_ROOT`.
- **Meeting card playback and speaker editing**
  ([PR992](https://github.com/charoiteai/Charoite_audio/pull/992),
  [PR990](https://github.com/charoiteai/Charoite_audio/pull/990)): jump to any
  utterance timestamp in the retained audio (±10 s seek, channel switch) and
  rename or merge speakers in one pass via `scripts/rename_speaker.py` without
  overwriting manual transcript edits on rebuild.
- **Replacement dictionary in Settings**
  ([PR991](https://github.com/charoiteai/Charoite_audio/pull/991)): edit
  `sufler.vocabulary` directly in the macOS app with config validation before
  write.

All of these changes are on `main`; the next tagged macOS release will pick
them up once cut and signed.

## По-русски

Фиксированные трёхсекундные окна просты в отладке, но режут слова на стыках и
подают тихий шум микрофона прямо в распознавание. Когда мы впервые прогнали
`gigaam-v4-e2e-rnnt` (`int8`) на таких окнах, офлайн-пересборка сразу
ускорилась примерно в 2,6 раза против `v3 fp32` (PR994), а в живом потоке
вылезли обрывы краёв и фантомные короткие вставки на шумном микрофоне.

В PR997 мы починили саму нарезку, а не стали маскировать её последствия. В
режиме `audio.chunk_mode: auto` потоковый Silero VAD (`VadPhraseCutter`) режет
фразы по паузе 0,40 с с потолком 6 с и вырезает интервалы эха до подачи в STT.
Теперь и живой поток (`load_live_stt`), и поствстречная пересборка по
умолчанию используют `gigaam-v4-e2e-rnnt` (`int8`): на контрольной записи
живое распознавание ускорилось примерно в 3,5 раза против `v3 fp32`, а WER
живой ленты снизился вдвое по сравнению с жёсткими 3-секундными окнами. Откат
явный: без Silero VAD или без локальных весов `v4` в офлайне (например под
`CHAROITE_NO_CLOUD`) живой поток пишет причину в лог и возвращается к
`gigaam-v3-e2e-rnnt`.

В `main` также появился пилотный клиент для Windows x86_64 (PR981, PR984,
PR988). Вместо переписывания логики он запускает тот же Python-демон по NDJSON
под тонкой оболочкой Tauri v2 с нативным захватом системного звука через
WASAPI loopback (без виртуальных драйверов) и четырёхвкладочным интерфейсом
без npm. CI на `windows-latest` собирает и проверяет переносимый пилотный
архив `Charoite-Windows-Pilot-x86_64.zip` из закреплённого по хешам Windows
lock-файла. Это пилотный MVP — не подписанный инсталлятор и пока не полный
паритет с macOS-приложением.

Рядом вышли пять ежедневных улучшений для работы со встречами и памятью:
ручные закладки во время звонка по кнопке или `⌘⇧M` без вызова LLM с пробросом
в минутки и Разбор (PR996), четыре read-only MCP-инструмента памяти
(`sufler_search_memory`, `sufler_dossier`, `sufler_meetings`, `sufler_tasks` —
PR995), встроенный аудиоплеер по таймкоду реплики с перемоткой ±10 с и
переключением дорожек (PR992), переименование и слияние спикеров прямо из
карточки встречи через `scripts/rename_speaker.py` с защитой ручных правок
(PR990) и редактор словаря замен `sufler.vocabulary` в Настройках (PR991).
Все изменения уже в `main` и войдут в следующий подписанный релиз.
