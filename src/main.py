"""Суфлёр v1: слушает встречу, транскрибирует, подсказывает по Enter. Всё локально.

Запуск:  .venv/bin/python src/main.py   (из корня репозитория)
Клавиши: Enter — подсказка · s — саммари · d — устройства · q — выход
"""
from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import shlex
import sys
import threading

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import deps  # noqa: E402

deps.explain_missing()      # запущено не из .venv — скажем рецепт, а не трейсбек

import yaml  # noqa: E402
from rich.console import Console  # noqa: E402
from rich.panel import Panel  # noqa: E402

import fact_check  # noqa: E402
import file_locks  # noqa: E402
import live_gate  # noqa: E402
import threads  # noqa: E402
from audio import AudioHub, list_devices  # noqa: E402
from llm import LIVE_KEEP_ALIVE, LLM  # noqa: E402
from stt import STT  # noqa: E402
from transcript import Transcript, is_noise  # noqa: E402

from charoite_paths import harden_umask, resolve_root


def _root() -> pathlib.Path:
    """Resolve the data root at call time: configuration may change after import."""
    return resolve_root(__file__)
console = Console()


def load_cfg() -> dict:
    cfg_path = _root() / "config" / "config.yaml"
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise yaml.YAMLError("config.yaml должен содержать YAML-словарь")
    return data


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description=(__doc__ or "Charoite CLI").strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    return ap.parse_args(argv)


def stt_loop(hub: AudioHub, stt: STT, tr: Transcript, stop: threading.Event):
    import time

    while not stop.is_set():
        chunk = hub.pull()
        if chunk is None:
            time.sleep(0.1)
            continue
        if not hub.is_speech(chunk):
            continue
        try:
            text = stt.transcribe(chunk, hub.sr)
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]STT: {e}[/red]")
            continue
        if not text or is_noise(text):
            continue
        tr.add(text)
        console.print(f"[dim]{dt.datetime.now():%H:%M:%S}[/dim] {text}")


def main():
    harden_umask()  # данные встреч — только владельцу (аудит 16.08)
    try:
        cfg = load_cfg()
    except FileNotFoundError:
        cfg_path = _root() / "config" / "config.yaml"
        example = pathlib.Path(__file__).resolve().parent.parent / "config" / "config.example.yaml"
        cmd = (
            f"mkdir -p {shlex.quote(str(cfg_path.parent))} && "
            f"cp {shlex.quote(str(example))} {shlex.quote(str(cfg_path))}"
        )
        console.print(
            f"[red]Не найден {cfg_path}[/red]\n"
            f"Скопируйте пример: {cmd}\n"
            "и заполните sufler.user_name.",
            soft_wrap=True,
        )
        sys.exit(2)
    except yaml.YAMLError as e:
        console.print(f"[red]Ошибка в config/config.yaml: {e}[/red]")
        sys.exit(2)
    # Лок встречи — как у демона: фон видит запись и не выгружает модель
    # посреди неё (№725). Описатель живёт до выхода процесса.
    meeting_lock, outcome = live_gate.hold_meeting(_root())
    if outcome == file_locks.BUSY:
        console.print("[red]Встреча уже записывается (демон или другое окно v1) — второй запуск отменён[/red]")
        return
    if meeting_lock is None:
        console.print("[yellow]Лок встречи не взят (нет flock или прав на logs/): фоновые задачи запись не увидят[/yellow]")
    console.print(Panel.fit("[bold]Суфлёр v1[/bold] — локально, ничего не покидает машину", style="cyan"))

    console.print("[dim]Загружаю STT…[/dim]")
    stt = STT(cfg)
    llm = LLM(cfg, keep_alive=LIVE_KEEP_ALIVE)   # свои запросы v1 — срок встречи (№725)
    model = llm.resolve_model()
    # Один штамп на запись и стенограмму — как в демоне (daemon.py): иначе на
    # границе секунды файлы каналов и .md расходятся именами, и пересборка
    # запись не находит (контракт meeting_stamp; аудит DeepSeek 16.08).
    tr = Transcript(_root() / cfg["log"]["transcripts_dir"])
    hub = AudioHub.for_meeting(cfg, stamp=tr.stamp)

    console.print(f"Аудио: [green]{' + '.join(hub.sources)}[/green] · STT: [green]{cfg['stt']['backend']}[/green] · LLM: [green]{model}[/green]")
    console.print("[dim]Прогреваю LLM (первая подсказка будет быстрой)…[/dim]")
    threads.spawn(llm.warmup, name="console-warmup", role="console",
                  detached="прогрев модели в консоли живёт до выхода процесса")
    console.print(f"[dim]{cfg['sufler']['hotkey_hint']} · стенограмма: {tr.path}[/dim]\n")

    stop = threading.Event()
    threads.spawn(llm.hold_meeting_model, args=(stop,), name="console-hold", role="console",
                  detached="срок модели переутверждается до выхода консоли")
    # Статусы хаба — в консоль: предупреждение «собеседников не будет» уходит
    # через on_status в момент start(), и без потребителя CLI его молча терял
    # (демон вешает on_status на emit, здесь до 11.09 не вешал никто).
    hub.on_status = lambda text: console.print(f"[yellow]{text}[/yellow]")
    hub.start()
    threads.spawn(stt_loop, args=(hub, stt, tr, stop), name="console-stt", role="console",
                  detached="цикл расшифровки консоли живёт до выхода процесса")

    max_ctx = int(cfg["llm"]["max_context_chars"])
    try:
        while True:
            cmd = input().strip().lower()
            if cmd == "q":
                break
            if cmd == "d":
                for d in list_devices():
                    console.print(f"  [{d['index']}] {d['name']} (in:{d['in']})")
                continue
            if cmd == "s":
                console.print(Panel.fit("Саммари", style="yellow"))
                full = tr.full() or "(пусто)"
                parts: list[str] = []
                for tok in llm.summary(full):
                    parts.append(tok)
                    console.print(tok, end="")
                console.print("\n")
                bad = fact_check.unanchored("".join(parts), full)
                if bad:
                    console.print(f"[red]⚠️ Нет в стенограмме: {', '.join(bad)}[/red]\n")
                continue
            # Enter (или любой другой ввод) — подсказка
            tail = tr.tail(max_ctx)
            if not tail:
                console.print("[yellow]Стенограмма пока пуста.[/yellow]")
                continue
            console.print(Panel.fit("Подсказка", style="green"))
            for tok in llm.hint(tail):
                console.print(tok, end="")
            console.print("\n")
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        stop.set()
        hub.stop()
        console.print(f"\n[dim]Стенограмма сохранена: {tr.path}[/dim]")


if __name__ == "__main__":
    harden_umask()  # данные встреч — только владельцу (аудит 16.08)
    _parse_args()
    # корень данных называет тот, кто запускает: приложение и демон передают
    # CHAROITE_ROOT, ручной запуск без него получает рецепт и код 5 (№340)
    from charoite_paths import name_data_root_or_exit
    name_data_root_or_exit(__file__)
    main()
