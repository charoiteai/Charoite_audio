"""Targeted synthetic tests for Charoite Voice conversational routing."""
from __future__ import annotations

import contextlib
import pathlib
import threading

import pytest

import charoite_schema
from charoite_voice.config import VoiceConfig
from charoite_voice.duplex import VoiceState
from charoite_voice.engine import FAST_SYSTEM_PROMPT, VoiceEngine
from charoite_voice.evidence import (
    NO_LOOKUP_REPLY,
    PERSONAL_CLARIFICATION_PROMPT,
    IntentKind,
    ReadOnlyMemoryBridge,
    classify_intent,
    is_control_utterance,
    route_utterance,
)
from charoite_voice.tts import NullTTSBackend


class _RecordingLLMClient:
    fast_model = "mock-4b"
    deep_model = "mock-35b"

    def __init__(self, replies: dict[str, str]):
        self.replies = replies
        self.calls: list[dict] = []
        self.cancel_all_calls = 0

    def cancel_all(self, *, wait_s: float = 0.0) -> None:
        self.cancel_all_calls += 1

    def stream_chat(self, *, tier, messages, think, cancel_event, **kwargs):
        self.calls.append({"tier": tier, "think": think, "messages": messages.copy()})
        if tier == "deep":
            yield "[E1]"
            return
        reply = self.replies.get(messages[-1]["content"], "Можем поговорить о космосе.")
        for piece in reply.split():
            if cancel_event.is_set():
                return
            yield piece + " "


class _SpyMemoryBridge:
    """Wraps ReadOnlyMemoryBridge to observe every memory query call."""

    def __init__(self, inner: ReadOnlyMemoryBridge) -> None:
        self._inner = inner
        self.queries: list[tuple[str, IntentKind]] = []

    def query(self, text: str, *, intent: IntentKind = IntentKind.MEMORY_LOOKUP, cancel_event=None):
        self.queries.append((text, intent))
        return self._inner.query(text, intent=intent, cancel_event=cancel_event)


@contextlib.contextmanager
def _conversation(
    tmp_path, *, release=False, noise=False, replies=None, meeting_probe=lambda: False, event_sink=None
):
    vault = tmp_path / "vault"
    cache = tmp_path / "cache"
    (vault / "Встречи").mkdir(parents=True)
    if release:
        (vault / "Встречи" / "2026-12-12 Релиз.md").write_text(
            "---\ndate: 2026-12-12\ntype: meeting\n---\n# Релиз\n\n"
            "## Решения\n- Решили перенести релиз Альфа на 2026-12-18.\n",
            encoding="utf-8",
        )
    if noise:
        (vault / "Встречи" / "2026-12-11 Заметка.md").write_text(
            "---\ndate: 2026-12-11\ntype: meeting\n---\n# Заметка\n\n"
            "Как там моё старое предложение по дизайну. Причина задержки не указана.\n",
            encoding="utf-8",
        )
    inner = ReadOnlyMemoryBridge(graph_dir=vault, cache_dir=cache, schema=charoite_schema.CHAROITE)
    memory = _SpyMemoryBridge(inner)
    llm = _RecordingLLMClient(replies or {})
    tts = NullTTSBackend()
    engine = VoiceEngine(
        VoiceConfig(enabled=True, tts_backend="null"),
        memory_bridge=memory,
        llm_client=llm,
        tts_backend=tts,
        meeting_probe=meeting_probe,
        event_sink=event_sink,
    )
    try:
        engine.start()
        yield engine, memory, llm, tts
    finally:
        engine.close()
        inner.close()


@pytest.mark.parametrize("utterance", [
    "как дела",
    "о чем поговорим",
    "давай поболтаем",
    "предложи тему",
    "да да",
    "а зачем ты проверяешь записи",
    "что такое запись звука",
    "давай сегодня без записей",
    "не ищи в моих заметках как приготовить суп",
    "не ищи в истории встреч как приготовить суп",
    "не ищи пожалуйста как приготовить суп",
    "не ищи в базе знаний как приготовить суп",
    "не используй мои личные записи давай обсудим звезды",
    "почему люди откладывают задачи и как с этим справиться",
    "как мне выучить английский",
    "что мне делать если я устал",
    "какой сериал мне посмотреть",
    "дай пример задачи на проценты",
    "дай совет как готовиться к встрече",
    "давай не будем искать в моей почте и поговорим о кино",
    "как написать деловое письмо",
    "что такое электронная почта",
    "объясни простыми словами инфляцию",
    "давай без поиска по встречам",
    "как научиться делать записи на лекции",
    "что такое заметка",
    "напомни что такое фотосинтез",
    "когда лучше начинать проект",
    "предложи пару идей для проекта",
    "как прошел день",
    "давай",
    "расскажи еще",
    "следующий",
    "еще",
    "кто написал войну и мир",
    "что такое анализ проекта",
    "как подготовить запуск продукта",
    "я вчера смотрел отличный сериал",
    "какие у нас есть темы для разговора",
    "давай без поиска по моим записям поговорим о кино",
    "давай представим что мы встретились у моря",
    "как вежливо перенести встречу",
    "почему проекты проваливаются",
    "помоги придумать название для проекта",
    "что такое дедлайн",
    "зачем нужна смета",
    "как составить смету",
    "как поставить срок по задаче",
    "чем занимается руководитель проекта",
    "зачем вести записи",
    "зачем нужно планировать день",
    "расскажи шутку про начальника",
    "давай пример расчета сметы",
    "почему небо голубое",
    "почему люди откладывают задачи",
    "зачем люди проводят встречи",
    "сравни чай и кофе",
    "придумай короткую историю",
    "как приготовить омлет",
    "мне грустно",
    "давай выберем фильм для меня",
    "что такое оперативная память",
    "как составить бюджет на отпуск",
    "какая твоя любимая книга",
    "представь что ты на марсе",
    "почему у меня не поднимается тесто",
    "какие у тебя хобби",
    "ты можешь просто со мной поболтать",
    "что скажешь о космосе",
    "привет мне нужен совет",
    "про космос",
    "хм а что еще",
    # General questions containing ambiguous domain words
    "что такое граф",
    "почему птицы встречают весну песней",
    "объясни задачу по математике",
    "придумай сказку о встрече двух друзей",
    "как рассказать о проекте уверенно",
    "чем отличается аудит от ревью",
    "я устал от встреч давай поболтаем",
    "как принимать решения быстрее",
    "какой срок годности у мёда",
    "проверь сколько будет дважды два",
    "у меня сегодня отличный день",
    "научи меня решать задачи",
    # World knowledge, fiction, and abstract domain questions stay conversational
    "где живут пингвины",
    "где живет белый медведь",
    "сколько лет земле",
    "сколько лет марсу",
    "где живет кенгуру",
    "подскажи как оформить договор",
    "подскажи что такое дедлайн",
    "что написать в письме",
    "сколько лет вселенной",
    "что такое диагноз",
    "что такое аудит и ревью кода",
    "как работает электронная почта",
    "как составить смету по договору вообще",
    "в записях ничего не ищи как приготовить суп",
    "где он живет в сказке",
    "про что разговаривать на первой встрече",
    "что говорить на встрече с работодателем",
    "о чем говорить на первой встрече",
    "расскажи про созвоны вообще",
    "поболтаем про созвон",
    "поговорим про планирование",
    "давай обсудим проектирование домов",
    "о чём ещё мы могли бы поговорить",
    "какую книгу ты бы мне посоветовал",
    "устал от последних встреч давай поболтаем",
    "как подготовиться к завтрашней встрече",
    "подскажи что говорить на завтрашней встрече",
    "дай совет как провести завтрашнюю встречу",
    "как написать письмо",
    "про что поговорить на первой встрече",
    "давай поговорим про проекты вообще",
    "где сейчас живут пингвины",
    "сколько лет сейчас Земле",
    "что такое календарь",
    "придумай рассказ про семью",
    "придумай письмо от деда мороза",
    "напиши письмо от имени кота",
    "как искать письма на телефоне",
    "придумай сказку о встрече белки и ежика",
    "не используй данные из прошлых встреч давай поболтаем",
    "не используй сведения из прошлых встреч давай поболтаем",
    "не используй информацию из истории встреч давай поговорим",
    "где люди празднуют день рождения",
    "посоветуй как закончить проект вовремя",
    "подскажи как объяснить дедлайн ребёнку",
    "сегодня мой день рождения поздравь меня",
    "как тебе такое имя для кота",
    "как составлять план задач",
    "как составить расписание занятий",
    "как поздравить друга с днем рождения",
    "сколько уже лет нашей планете",
    "как зовут кота в мультике",
    "как зовут главного героя в книге",
    "как настроить телефон",
    "какой телефон выбрать",
    "сколько лет динозаврам",
    "где работает двигатель",
    "почему он ушел в фильме",
    "я не хочу смотреть письма давай поболтаем",
    "помоги составить расписание на неделю",
    "составь пример расписания на неделю",
    "составь расписание занятий на неделю",
    "помоги составить новое расписание занятий",
    "как отправить письмо другу",
    "какое имя дать коту",
    "кто такой герой сказки",
    "как пройти ревью быстрее",
    "придумай историю про отпуск на море",
    "не ищи в письмах как вести беседу",
    "не ищи в письмах о чем поговорим",
    "что бы ты сделал на моем месте",
    "что ты бы сказал на моём месте",
    "что бы ты мне ответил",
    "не проверяй почту пожалуйста о чем поговорим",
    "какой номер выбрать",
    "что такое отпуск",
    "куда поехать в отпуск",
    "не ищи легких путей",
    "не надо легких путей искать",
    "почему он ушел в фильме и где живет белый медведь",
    "без моих записей давай поболтаем",
    "какое имя выбрать для кота",
    "придумай имя для его кота",
    "какое его имя в книге",
    "в книге он был злым",
    "в мультике как его звали",
    "придумай сказку про кота и собаку",
    "придумай историю про смелого кота и его приключения",
    "какую книгу посоветуешь",
    "какую зарплату просить на собеседовании",
    "какую должность указать в резюме",
    "какую фамилию придумать персонажу",
    "как придумать фамилию персонажу",
    "какое имя подойдет мальчику",
    "зачем ты проверяешь мои записи",
    "как называется фильм где он работает в магазине",
    "как зовут героя романа",
    "в романе где он живет",
    "в каком году придумали радио",
    "как он работает",
    "как она решила задачу в книге",
    "в каком городе он живет в книге",
    "в каком режиме работает двигатель",
    "придумай сказку про кота и как он работает",
    "не ищи в письмах какую книгу посоветуешь",
    "как с ним подружиться",
    "как позвонить ему без телефона",
    "как написать им письмо",
    "как написать ей письмо",
    "зачем ты читаешь мои записи",
    "зачем ты лезешь в мои записи",
    "почему ты заглядываешь в мои записи",
    "зачем ты полез в мои записи",
    "мне не нужна проверка записей давай просто поговорим",
    "не нужен поиск по записям о чем поговорим",
    "а что с ним делать",
    "как ей написать письмо",
    "где сейчас можно погулять",
    "придумай сказку о добром волке",
    "что с ним случилось в книге",
    "почему ты проверяешь мои записи",
    "не проверяй мои записи",
    "не ищи в моих записях давай поболтаем",
    "в фильме была погоня",
    "в романе описан сюжет",
    "где он живет в сказке про золушку",
    "где он живет в книге гарри поттер",
    "где он живет в фильме звездные войны",
    "в фильме погоня",
    "в фильме герой хороший",
    "как зовут кота в мультике простоквашино",
    "что сказал герой в книге",
    "как его зовут в фильме начало",
    "каким способом сделать запись голоса",
    "кто сказал в книге",
    "без записей",
    "не ищи в записях",
    "не ищи в заметках не ищи в записях",
    "придумай сказку где живет кот",
    "сочини стих про весну",
    "почему ты открыл мои записи",
    "зачем проверяешь мои записи",
])
def test_free_conversation_and_general_questions_route_to_chitchat(utterance: str):
    route = route_utterance(utterance)
    assert route.intent is IntentKind.CHITCHAT and route.direct_reply == ""
    assert classify_intent(utterance) is IntentKind.CHITCHAT


@pytest.mark.parametrize("utterance,expected,clarify", [
    # Personal facts, retrospective, and mixed queries (lowercase, no punctuation)
    ("как прошел аудит", IntentKind.MEMORY_LOOKUP, False),
    ("привет где смета", IntentKind.MEMORY_LOOKUP, False),
    ("до какого числа сдаем", IntentKind.MEMORY_LOOKUP, False),
    ("я что то обещал коллеге", IntentKind.MEMORY_LOOKUP, False),
    ("о чем поговорим и что решили по срокам", IntentKind.MEMORY_LOOKUP, False),
    ("придумай историю и назови мои реальные задачи", IntentKind.MEMORY_LOOKUP, False),
    ("помнишь я говорил про встречу завтра", IntentKind.MEMORY_LOOKUP, False),
    ("как меня зовут", IntentKind.MEMORY_LOOKUP, False),
    ("мой график на завтра", IntentKind.MEMORY_LOOKUP, False),
    ("предложи тему по моим записям", IntentKind.MEMORY_LOOKUP, False),
    ("кто такой алексей", IntentKind.MEMORY_LOOKUP, False),
    ("а кто такой алексей вообще", IntentKind.MEMORY_LOOKUP, False),
    ("кто такой алексей из нашей команды", IntentKind.MEMORY_LOOKUP, False),
    ("что решил иван", IntentKind.MEMORY_LOOKUP, False),
    ("не используй сложные слова и скажи что решили на встрече", IntentKind.MEMORY_LOOKUP, False),
    ("что написано в моем письме", IntentKind.MEMORY_LOOKUP, False),
    ("что у нас сегодня", IntentKind.MEMORY_LOOKUP, False),
    ("где я был вчера", IntentKind.MEMORY_LOOKUP, False),
    ("что сказал алексей", IntentKind.MEMORY_LOOKUP, False),
    ("с кем я встречался", IntentKind.MEMORY_LOOKUP, False),
    ("не мог бы ты проверить мои записи", IntentKind.MEMORY_LOOKUP, False),
    ("когда я последний раз был в отпуске", IntentKind.MEMORY_LOOKUP, False),
    ("когда отправил письмо", IntentKind.MEMORY_LOOKUP, False),
    ("итог альфа", IntentKind.MEMORY_LOOKUP, False),
    ("откуда ты знаешь о моих делах", IntentKind.MEMORY_LOOKUP, False),
    ("давай поболтаем и скажи где смета", IntentKind.MEMORY_LOOKUP, False),
    ("давай поболтаем и скажи какой дедлайн по контракту", IntentKind.MEMORY_LOOKUP, False),
    ("давай поболтаем и дай список задач", IntentKind.MEMORY_LOOKUP, False),
    ("что такое дедлайн и дай статус по контракту", IntentKind.MEMORY_LOOKUP, False),
    ("придумай название для проекта и в каком состоянии контракт", IntentKind.MEMORY_LOOKUP, False),
    ("объясни задачу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("поясни срок по договору", IntentKind.MEMORY_LOOKUP, False),
    ("придумай шутку и дай статус по договору альфа", IntentKind.MEMORY_LOOKUP, False),
    ("придумай историю и скажи какие открытые задачи", IntentKind.MEMORY_LOOKUP, False),
    ("когда лучше начинать проект и покажи сроки по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("мне грустно скажи срок релиза альфа", IntentKind.MEMORY_LOOKUP, False),
    ("что такое граф и что по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    # False-positive traps for lookup opt-outs must still search the graph
    ("не обращай внимания что решили по релизу", IntentKind.MEMORY_LOOKUP, False),
    ("не смотри на погоду что решили по релизу", IntentKind.MEMORY_LOOKUP, False),
    ("не открывай окна что решили по релизу", IntentKind.MEMORY_LOOKUP, False),
    ("не читай лекцию что на встрече", IntentKind.MEMORY_LOOKUP, False),
    ("не ходи на встречу что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("на встречу не ходи что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("я не читал письмо что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("я не открывал письмо что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("я не смотрел переписку что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("не проверял почту что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("без разговоров что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("не делай ничего что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("ничего не бери из офиса что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("где письмо от алексея не смотри на погоду", IntentKind.MEMORY_LOOKUP, False),
    # Personal, retrospective, and subject lookups
    ("кто мне звонил", IntentKind.MEMORY_LOOKUP, False),
    ("кто мне писал", IntentKind.MEMORY_LOOKUP, False),
    ("что мне написали", IntentKind.MEMORY_LOOKUP, False),
    ("кто прислал письмо", IntentKind.MEMORY_LOOKUP, False),
    ("что написано в письме", IntentKind.MEMORY_LOOKUP, False),
    ("что прислали в письме", IntentKind.MEMORY_LOOKUP, False),
    ("кто написал письмо", IntentKind.MEMORY_LOOKUP, False),
    ("что в письме", IntentKind.MEMORY_LOOKUP, False),
    ("объясни как писать письмо а что в последнем письме", IntentKind.MEMORY_LOOKUP, False),
    ("что такое почта и что в последнем письме", IntentKind.MEMORY_LOOKUP, False),
    ("я не хочу читать письма что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("я не хочу сейчас читать письма что решили по релизу", IntentKind.MEMORY_LOOKUP, False),
    ("я сейчас не хочу читать письма что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("я не буду сейчас просматривать документы что решили по релизу", IntentKind.MEMORY_LOOKUP, False),
    ("чем занимается наш директор", IntentKind.MEMORY_LOOKUP, False),
    ("кто отвечал за прошлую поставку", IntentKind.MEMORY_LOOKUP, False),
    ("что такое календарь пожалуйста проверь что в календаре", IntentKind.MEMORY_LOOKUP, False),
    ("я вообще не хочу читать письма что решили по релизу", IntentKind.MEMORY_LOOKUP, False),
    ("не хочу читать письма что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("я не хочу смотреть письма что решили по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("что в последнем письме", IntentKind.MEMORY_LOOKUP, False),
    ("что там в письме", IntentKind.MEMORY_LOOKUP, False),
    ("что в почте", IntentKind.MEMORY_LOOKUP, False),
    ("что в документе", IntentKind.MEMORY_LOOKUP, False),
    ("где письмо от алексея", IntentKind.MEMORY_LOOKUP, False),
    ("где документ", IntentKind.MEMORY_LOOKUP, False),
    ("о чем письмо", IntentKind.MEMORY_LOOKUP, False),
    ("привет что в последнем письме", IntentKind.MEMORY_LOOKUP, False),
    ("когда пришло письмо", IntentKind.MEMORY_LOOKUP, False),
    ("что мне пришло", IntentKind.MEMORY_LOOKUP, False),
    ("что мне принес курьер", IntentKind.MEMORY_LOOKUP, False),
    ("что сделал алексей", IntentKind.MEMORY_LOOKUP, False),
    ("что бы ты сделал и что сказал алексей", IntentKind.MEMORY_LOOKUP, False),
    ("что сказал иван ты бы мог повторить", IntentKind.MEMORY_LOOKUP, False),
    ("что бы ты ответил на мое письмо", IntentKind.MEMORY_LOOKUP, False),
    ("что ты сделал на моем месте", IntentKind.MEMORY_LOOKUP, False),
    ("где сейчас живет иван", IntentKind.MEMORY_LOOKUP, False),
    ("где работает михаил", IntentKind.MEMORY_LOOKUP, False),
    ("какая почта у алексея", IntentKind.MEMORY_LOOKUP, False),
    ("прочитай последнее письмо", IntentKind.MEMORY_LOOKUP, False),
    ("от кого последнее письмо", IntentKind.MEMORY_LOOKUP, False),
    ("мне пришло письмо", IntentKind.MEMORY_LOOKUP, False),
    ("покажи последнее сообщение", IntentKind.MEMORY_LOOKUP, False),
    ("найди письмо от алексея", IntentKind.MEMORY_LOOKUP, False),
    ("проверь почту", IntentKind.MEMORY_LOOKUP, False),
    ("найди документ", IntentKind.MEMORY_LOOKUP, False),
    ("найди файл", IntentKind.MEMORY_LOOKUP, False),
    ("посмотри переписку", IntentKind.MEMORY_LOOKUP, False),
    ("письмо от алексея", IntentKind.MEMORY_LOOKUP, False),
    ("письма за вчера", IntentKind.MEMORY_LOOKUP, False),
    ("прочти последнее письмо", IntentKind.MEMORY_LOOKUP, False),
    ("расписание на завтра", IntentKind.MEMORY_LOOKUP, False),
    ("календарь на понедельник", IntentKind.MEMORY_LOOKUP, False),
    ("как поработали вчера", IntentKind.MEMORY_LOOKUP, False),
    ("ее номер телефона", IntentKind.MEMORY_LOOKUP, True),
    ("переписка с иваном", IntentKind.MEMORY_LOOKUP, False),
    ("письма алексея", IntentKind.MEMORY_LOOKUP, False),
    ("сообщения марии", IntentKind.MEMORY_LOOKUP, False),
    ("когда у ивана отпуск", IntentKind.MEMORY_LOOKUP, False),
    ("какой у ивана номер", IntentKind.MEMORY_LOOKUP, False),
    ("какое у ивана отчество", IntentKind.MEMORY_LOOKUP, False),
    ("какое у ивана имя", IntentKind.MEMORY_LOOKUP, False),
    ("как пройти ревью ивану", IntentKind.MEMORY_LOOKUP, False),
    ("как зовут кота в мультике и телефон ивана", IntentKind.MEMORY_LOOKUP, False),
    ("как зовут кота в мультике телефон ивана", IntentKind.MEMORY_LOOKUP, False),
    ("как зовут кота в мультике и пожалуйста телефон ивана", IntentKind.MEMORY_LOOKUP, False),
    ("телефон ивана придумай сказку про кота", IntentKind.MEMORY_LOOKUP, False),
    ("придумай сказку про кота и зарплату олега", IntentKind.MEMORY_LOOKUP, False),
    ("придумай сказку про кота зарплату олега", IntentKind.MEMORY_LOOKUP, False),
    ("в книге он был злым и у ивана телефон", IntentKind.MEMORY_LOOKUP, False),
    ("телефон ивана и в книге он был злым", IntentKind.MEMORY_LOOKUP, False),
    ("телефон ивана и кстати в книге он был злым", IntentKind.MEMORY_LOOKUP, False),
    ("в книге он был злым а сколько ей лет", IntentKind.MEMORY_LOOKUP, True),
    ("в книге он был злым у ивана телефон", IntentKind.MEMORY_LOOKUP, False),
    ("как зовут кота в мультике и имя сестры", IntentKind.MEMORY_LOOKUP, False),
    ("придумай сказку про кота и имя жены", IntentKind.MEMORY_LOOKUP, False),
    ("придумай сказку про кота имя сестры", IntentKind.MEMORY_LOOKUP, False),
    ("придумай сказку про кота пожалуйста имя сестры", IntentKind.MEMORY_LOOKUP, False),
    ("имя сестры как зовут кота в мультике", IntentKind.MEMORY_LOOKUP, False),
    ("имя сестры где он живет в сказке", IntentKind.MEMORY_LOOKUP, False),
    ("телефон ивана и кстати в фильме была погоня", IntentKind.MEMORY_LOOKUP, False),
    ("телефон ивана в фильме была погоня", IntentKind.MEMORY_LOOKUP, False),
    ("в фильме была погоня телефон ивана", IntentKind.MEMORY_LOOKUP, False),
    ("телефон ивана в романе описан сюжет", IntentKind.MEMORY_LOOKUP, False),
    ("телефон ивана в романе описан пожар", IntentKind.MEMORY_LOOKUP, False),
    ("в романе описан сюжет телефон ивана", IntentKind.MEMORY_LOOKUP, False),
    ("телефон ивана в романе написан", IntentKind.MEMORY_LOOKUP, False),
    ("телефон ивана в фильме погоня", IntentKind.MEMORY_LOOKUP, False),
    ("в фильме погоня телефон ивана", IntentKind.MEMORY_LOOKUP, False),
    ("расскажи сказку телефон ивана", IntentKind.MEMORY_LOOKUP, False),
    ("в каком городе живет иван и напиши стихотворение", IntentKind.MEMORY_LOOKUP, False),
    ("номер телефона сестры напиши стихотворение", IntentKind.MEMORY_LOOKUP, False),
    ("зачем я открыл записи", IntentKind.MEMORY_LOOKUP, False),
    ("почему ты думаешь он прочитал мои записи", IntentKind.DEEP_ANALYSIS, True),
    ("зачем ты ему открыл мои записи", IntentKind.MEMORY_LOOKUP, False),
    ("придумай сказку как зовут маму", IntentKind.MEMORY_LOOKUP, False),
    ("придумай сказку какой телефон ивана", IntentKind.MEMORY_LOOKUP, False),
    ("придумай сказку какая зарплата у олега", IntentKind.MEMORY_LOOKUP, False),
    ("расскажи сказку где живет иван", IntentKind.MEMORY_LOOKUP, False),
    ("придумай сказку что в письме от олега", IntentKind.MEMORY_LOOKUP, False),
    ("сочини стих какой телефон ивана", IntentKind.MEMORY_LOOKUP, False),
    ("расскажи анекдот какая зарплата у олега", IntentKind.MEMORY_LOOKUP, False),
    ("сочини песню как у него с деньгами", IntentKind.MEMORY_LOOKUP, True),
    ("придумай сказку ее номер телефона", IntentKind.MEMORY_LOOKUP, True),
    ("какая зарплата у олега в фильме герой хороший", IntentKind.MEMORY_LOOKUP, False),
    ("давай поболтаем и пожалуйста задачи на день", IntentKind.MEMORY_LOOKUP, False),
    ("мои записи не проверены", IntentKind.MEMORY_LOOKUP, False),
    ("мои записи не проверены когда это было", IntentKind.MEMORY_LOOKUP, False),
    ("почему мои записи не проверены", IntentKind.DEEP_ANALYSIS, False),
    ("почему мои записи не использованы", IntentKind.DEEP_ANALYSIS, False),
    ("почему в записях ошибка проверки", IntentKind.DEEP_ANALYSIS, False),
    ("почему запись не прошла проверку", IntentKind.DEEP_ANALYSIS, False),
    ("почему иван открыл мои записи", IntentKind.DEEP_ANALYSIS, False),
    ("почему олег проверил записи", IntentKind.DEEP_ANALYSIS, False),
    ("зачем анна прочитала мои записи", IntentKind.MEMORY_LOOKUP, False),
    ("зачем он открыл записи", IntentKind.MEMORY_LOOKUP, False),
    ("почему ты думаешь иван открыл мои записи", IntentKind.DEEP_ANALYSIS, False),
    ("когда родилась мария", IntentKind.MEMORY_LOOKUP, False),
    ("где работает роман", IntentKind.MEMORY_LOOKUP, False),
    ("телефон романа", IntentKind.MEMORY_LOOKUP, False),
    ("открой мои записи", IntentKind.MEMORY_LOOKUP, False),
    ("зачем ты проверяешь мои записи и открой мои записи", IntentKind.MEMORY_LOOKUP, False),
    ("зачем ты проверяешь мои записи открой мои записи", IntentKind.MEMORY_LOOKUP, False),
    ("открой мои записи и зачем ты проверяешь мои записи", IntentKind.MEMORY_LOOKUP, False),
    ("открой мои записи зачем ты проверяешь мои записи", IntentKind.MEMORY_LOOKUP, False),
    ("зачем ты проверяешь мои записи и покажи мои записи", IntentKind.MEMORY_LOOKUP, False),
    ("зачем ты проверяешь мои записи покажи мои записи", IntentKind.MEMORY_LOOKUP, False),
    ("зачем ты проверяешь мои записи и что в моих записях", IntentKind.MEMORY_LOOKUP, False),
    ("зачем ты проверяешь записи какая запись последняя", IntentKind.MEMORY_LOOKUP, False),
    ("какая запись последняя зачем ты проверяешь записи", IntentKind.MEMORY_LOOKUP, False),
    ("почему ты проверяешь мои записи и открой мои записи", IntentKind.DEEP_ANALYSIS, False),
    ("почему ты проверяешь мои записи покажи мои записи", IntentKind.DEEP_ANALYSIS, False),
    ("покажи мои записи почему ты проверяешь мои записи", IntentKind.DEEP_ANALYSIS, False),
    ("сколько зарабатывает мария", IntentKind.MEMORY_LOOKUP, False),
    ("кто он такой", IntentKind.MEMORY_LOOKUP, True),
    ("где ее дом", IntentKind.MEMORY_LOOKUP, True),
    ("сколько ей платят", IntentKind.MEMORY_LOOKUP, True),
    ("почта ивана в книге он был злым", IntentKind.MEMORY_LOOKUP, False),
    ("в книге он был злым и пожалуйста в каком городе он живет", IntentKind.MEMORY_LOOKUP, True),
    ("имя у нее", IntentKind.MEMORY_LOOKUP, True),
    ("телефон у него", IntentKind.MEMORY_LOOKUP, True),
    ("зарплата у них", IntentKind.MEMORY_LOOKUP, True),
    ("имя сестры придумай сказку про кота", IntentKind.MEMORY_LOOKUP, False),
    ("у ивана телефон как зовут кота в мультике", IntentKind.MEMORY_LOOKUP, False),
    ("придумай сказку про кота и где живет иван", IntentKind.MEMORY_LOOKUP, False),
    ("придумай сказку про кота где живет иван", IntentKind.MEMORY_LOOKUP, False),
    ("где живет иван придумай сказку про кота", IntentKind.MEMORY_LOOKUP, False),
    ("в каком городе живет иван", IntentKind.MEMORY_LOOKUP, False),
    ("в каком году родился иван", IntentKind.MEMORY_LOOKUP, False),
    ("в какой компании работает иван", IntentKind.MEMORY_LOOKUP, False),
    ("какую должность занимает иван", IntentKind.MEMORY_LOOKUP, False),
    ("в каком банке деньги у ивана", IntentKind.MEMORY_LOOKUP, False),
    ("как зовут кота в мультике в каком городе живет иван", IntentKind.MEMORY_LOOKUP, False),
    ("чьи эти сообщения", IntentKind.MEMORY_LOOKUP, False),
    ("какое письмо было вчера", IntentKind.MEMORY_LOOKUP, False),
    ("сколько сейчас лет Ивану", IntentKind.MEMORY_LOOKUP, False),
    ("чей это номер телефона", IntentKind.MEMORY_LOOKUP, False),
    ("поговорим про релизы альфа и бета", IntentKind.MEMORY_LOOKUP, False),
    ("поболтаем об отчёте бета", IntentKind.MEMORY_LOOKUP, False),
    ("что такое календарь проверь почту", IntentKind.MEMORY_LOOKUP, False),
    ("что такое календарь посмотри что в календаре", IntentKind.MEMORY_LOOKUP, False),
    ("что такое почта проверь что в почте", IntentKind.MEMORY_LOOKUP, False),
    ("как написать письмо что в письме от алексея", IntentKind.MEMORY_LOOKUP, False),
    ("где иван живет", IntentKind.MEMORY_LOOKUP, False),
    ("где алексей работает", IntentKind.MEMORY_LOOKUP, False),
    ("где мария родилась", IntentKind.MEMORY_LOOKUP, False),
    ("как зовут ивана", IntentKind.MEMORY_LOOKUP, False),
    ("как зовут директора", IntentKind.MEMORY_LOOKUP, False),
    ("как зовут жену", IntentKind.MEMORY_LOOKUP, False),
    ("какой телефон ивана", IntentKind.MEMORY_LOOKUP, False),
    ("имя сестры", IntentKind.MEMORY_LOOKUP, False),
    ("контакты коллеги", IntentKind.MEMORY_LOOKUP, False),
    ("номер телефона учителя", IntentKind.MEMORY_LOOKUP, False),
    ("возраст учителя", IntentKind.MEMORY_LOOKUP, False),
    ("давай поговорим про бюджет альфа", IntentKind.MEMORY_LOOKUP, False),
    ("обсудим документы альфа", IntentKind.MEMORY_LOOKUP, False),
    ("поговорим про расписание альфа", IntentKind.MEMORY_LOOKUP, False),
    ("давай поговорим про планы альфа", IntentKind.MEMORY_LOOKUP, False),
    ("какой адрес алексея", IntentKind.MEMORY_LOOKUP, False),
    ("какой возраст ивана", IntentKind.MEMORY_LOOKUP, False),
    ("какая почта алексея", IntentKind.MEMORY_LOOKUP, False),
    ("зарплата олега", IntentKind.MEMORY_LOOKUP, False),
    ("телефон ивана", IntentKind.MEMORY_LOOKUP, False),
    ("адрес алексея", IntentKind.MEMORY_LOOKUP, False),
    ("день рождения ивана", IntentKind.MEMORY_LOOKUP, False),
    ("фамилия директора", IntentKind.MEMORY_LOOKUP, False),
    ("сколько лет уже ивану", IntentKind.MEMORY_LOOKUP, False),
    ("сколько лет исполнилось ивану", IntentKind.MEMORY_LOOKUP, False),
    ("как узнать статус вчерашнего созвона", IntentKind.MEMORY_LOOKUP, False),
    ("как открыть файл с прошлой встречи", IntentKind.MEMORY_LOOKUP, False),
    ("посмотри календарь", IntentKind.MEMORY_LOOKUP, False),
    ("сколько лет сейчас ивану", IntentKind.MEMORY_LOOKUP, False),
    ("где живет сейчас иван", IntentKind.MEMORY_LOOKUP, False),
    ("где живет жена", IntentKind.MEMORY_LOOKUP, False),
    ("сколько лет мужу", IntentKind.MEMORY_LOOKUP, False),
    ("сколько лет сыну", IntentKind.MEMORY_LOOKUP, False),
    ("сколько лет дочери", IntentKind.MEMORY_LOOKUP, False),
    ("сколько лет бабушке", IntentKind.MEMORY_LOOKUP, False),
    ("сколько лет дедушке", IntentKind.MEMORY_LOOKUP, False),
    ("когда день рождения у ивана", IntentKind.MEMORY_LOOKUP, False),
    ("какая фамилия у директора", IntentKind.MEMORY_LOOKUP, False),
    ("какой телефон у ивана", IntentKind.MEMORY_LOOKUP, False),
    ("какая должность у марии", IntentKind.MEMORY_LOOKUP, False),
    ("какая зарплата у олега", IntentKind.MEMORY_LOOKUP, False),
    ("какой диагноз у петра", IntentKind.MEMORY_LOOKUP, False),
    ("где живет алексей", IntentKind.MEMORY_LOOKUP, False),
    ("сколько лет ивану", IntentKind.MEMORY_LOOKUP, False),
    ("сколько лет моему брату", IntentKind.MEMORY_LOOKUP, False),
    ("когда я был в отпуске", IntentKind.MEMORY_LOOKUP, False),
    ("где мы были в июне", IntentKind.MEMORY_LOOKUP, False),
    ("что у меня в пятницу", IntentKind.MEMORY_LOOKUP, False),
    ("что у меня на неделе", IntentKind.MEMORY_LOOKUP, False),
    ("что у меня утром", IntentKind.MEMORY_LOOKUP, False),
    ("что я делал вчера", IntentKind.MEMORY_LOOKUP, False),
    ("какая у меня должность", IntentKind.MEMORY_LOOKUP, False),
    ("сколько у меня денег", IntentKind.MEMORY_LOOKUP, False),
    ("какая у меня компания", IntentKind.MEMORY_LOOKUP, False),
    ("когда запуск альфа", IntentKind.MEMORY_LOOKUP, False),
    ("что по выпуску альфа", IntentKind.MEMORY_LOOKUP, False),
    ("что ответили клиенты", IntentKind.MEMORY_LOOKUP, False),
    ("что сказали в бухгалтерии", IntentKind.MEMORY_LOOKUP, False),
    ("мои договоренности", IntentKind.MEMORY_LOOKUP, False),
    ("когда я отдыхал", IntentKind.MEMORY_LOOKUP, False),
    ("с кем мы созванивались", IntentKind.MEMORY_LOOKUP, False),
    ("в чем разница между планом и фактом по релизу альфа", IntentKind.MEMORY_LOOKUP, False),
    ("как составить смету и какая смета по проекту альфа", IntentKind.MEMORY_LOOKUP, False),
    ("расскажи шутку про начальника и про проект альфа", IntentKind.MEMORY_LOOKUP, False),
    ("придумай название для проекта и статус договора альфа", IntentKind.MEMORY_LOOKUP, False),
    ("придумай шутку о начальнике а статус договора альфа", IntentKind.MEMORY_LOOKUP, False),
    ("что такое дедлайн и срок договора альфа", IntentKind.MEMORY_LOOKUP, False),
    ("что такое дедлайн подскажи статус договора альфа", IntentKind.MEMORY_LOOKUP, False),
    ("придумай шутку подскажи статус договора альфа", IntentKind.MEMORY_LOOKUP, False),
    ("как составить смету по договору альфа", IntentKind.MEMORY_LOOKUP, False),
    ("поговорим про последний созвон", IntentKind.MEMORY_LOOKUP, False),
    ("поговорим о последней встрече", IntentKind.MEMORY_LOOKUP, False),
    ("давай поговорим про вчерашнее совещание", IntentKind.MEMORY_LOOKUP, False),
    ("хочу поговорить про прошлый созвон", IntentKind.MEMORY_LOOKUP, False),
    ("расскажи про последний созвон вообще", IntentKind.MEMORY_LOOKUP, False),
    ("что проверить на встрече", IntentKind.MEMORY_LOOKUP, False),
    ("что сдать к пятнице", IntentKind.MEMORY_LOOKUP, False),
    ("что подписать по договору", IntentKind.MEMORY_LOOKUP, False),
    ("что принести на встречу", IntentKind.MEMORY_LOOKUP, False),
    ("устал но поговорим о последнем созвоне", IntentKind.MEMORY_LOOKUP, False),
    ("поговорим о релизе альфа", IntentKind.MEMORY_LOOKUP, False),
    ("давай поговорим про проект альфа", IntentKind.MEMORY_LOOKUP, False),
    ("давай поболтаем о договоре альфа", IntentKind.MEMORY_LOOKUP, False),
    ("мне грустно поговорим о релизе альфа", IntentKind.MEMORY_LOOKUP, False),
    ("расскажи про проект альфа вообще", IntentKind.MEMORY_LOOKUP, False),
    ("придумай шутку расскажи про релиз альфа", IntentKind.MEMORY_LOOKUP, False),
    ("как составить смету для договора альфа", IntentKind.MEMORY_LOOKUP, False),
    ("объясни простыми словами релиз альфа", IntentKind.MEMORY_LOOKUP, False),
    ("поговорим про задачи альфа", IntentKind.MEMORY_LOOKUP, False),
    ("поговорим о встречах альфа", IntentKind.MEMORY_LOOKUP, False),
    ("давай поболтаем про сметы альфа", IntentKind.MEMORY_LOOKUP, False),
    ("поговорим про созвон альфа", IntentKind.MEMORY_LOOKUP, False),
    ("поговорим о презентации альфа", IntentKind.MEMORY_LOOKUP, False),
    ("поговорим про тикет альфа", IntentKind.MEMORY_LOOKUP, False),
    ("давай поболтаем про спринт альфа", IntentKind.MEMORY_LOOKUP, False),
    # Vague personal/retrospective and cold unresolved questions -> clarify safely
    ("как там мое", IntentKind.MEMORY_LOOKUP, True),
    ("о чем была речь", IntentKind.MEMORY_LOOKUP, True),
    ("а когда", IntentKind.MEMORY_LOOKUP, True),
    ("а кто", IntentKind.MEMORY_LOOKUP, True),
    ("а где", IntentKind.MEMORY_LOOKUP, True),
    ("а сколько", IntentKind.MEMORY_LOOKUP, True),
    ("а с кем", IntentKind.MEMORY_LOOKUP, True),
    ("а на когда", IntentKind.MEMORY_LOOKUP, True),
    ("а он что ответил", IntentKind.MEMORY_LOOKUP, True),
    ("что он решил", IntentKind.MEMORY_LOOKUP, True),
    ("какая у нее фамилия", IntentKind.MEMORY_LOOKUP, True),
    ("где он работает", IntentKind.MEMORY_LOOKUP, True),
    ("что он вчера делал", IntentKind.MEMORY_LOOKUP, True),
    ("куда она ушла", IntentKind.MEMORY_LOOKUP, True),
    ("когда он придёт", IntentKind.MEMORY_LOOKUP, True),
    ("когда у него отпуск", IntentKind.MEMORY_LOOKUP, True),
    ("что он вчера делал в офисе", IntentKind.MEMORY_LOOKUP, True),
    ("почему она вчера не пришла на работу", IntentKind.DEEP_ANALYSIS, True),
    ("что такое граф а как там мое", IntentKind.MEMORY_LOOKUP, True),
    ("где он живет в сказке а где он работает", IntentKind.MEMORY_LOOKUP, True),
    ("где он живет в сказке а куда она ушла", IntentKind.MEMORY_LOOKUP, True),
    ("как зовут кота в мультике и когда у него отпуск", IntentKind.MEMORY_LOOKUP, True),
    ("почему он ушел в фильме и когда он придет", IntentKind.DEEP_ANALYSIS, True),
    ("какое ее имя", IntentKind.MEMORY_LOOKUP, True),
    ("ее имя", IntentKind.MEMORY_LOOKUP, True),
    ("какое его имя", IntentKind.MEMORY_LOOKUP, True),
    ("его имя", IntentKind.MEMORY_LOOKUP, True),
    ("как у него с деньгами", IntentKind.MEMORY_LOOKUP, True),
    ("что у него нового", IntentKind.MEMORY_LOOKUP, True),
    ("что у них там", IntentKind.MEMORY_LOOKUP, True),
    ("как зовут кота в мультике и ее номер телефона", IntentKind.MEMORY_LOOKUP, True),
    ("как зовут кота в мультике ее номер телефона", IntentKind.MEMORY_LOOKUP, True),
    ("ее номер телефона как зовут кота в мультике", IntentKind.MEMORY_LOOKUP, True),
    ("как зовут кота в мультике как у него с деньгами", IntentKind.MEMORY_LOOKUP, True),
    ("в книге он был злым как у него с деньгами", IntentKind.MEMORY_LOOKUP, True),
    ("придумай сказку про кота и как у него с деньгами", IntentKind.MEMORY_LOOKUP, True),
    ("придумай сказку про кота как у него с деньгами", IntentKind.MEMORY_LOOKUP, True),
    ("придумай сказку про кота пожалуйста как у него с деньгами", IntentKind.MEMORY_LOOKUP, True),
    ("как у него с деньгами как зовут кота в мультике", IntentKind.MEMORY_LOOKUP, True),
    ("как зовут кота в мультике как его имя", IntentKind.MEMORY_LOOKUP, True),
    ("придумай сказку про кота и как он ответил", IntentKind.MEMORY_LOOKUP, True),
    ("придумай сказку про кота как он ответил", IntentKind.MEMORY_LOOKUP, True),
    ("как он ответил придумай сказку про кота", IntentKind.MEMORY_LOOKUP, True),
    ("какую должность она занимает", IntentKind.MEMORY_LOOKUP, True),
    ("какую зарплату он получает", IntentKind.MEMORY_LOOKUP, True),
    ("в каком городе он живет", IntentKind.MEMORY_LOOKUP, True),
    ("в каком году она родилась", IntentKind.MEMORY_LOOKUP, True),
    ("в какой компании он работает", IntentKind.MEMORY_LOOKUP, True),
    ("в каком банке у него деньги", IntentKind.MEMORY_LOOKUP, True),
    ("как зовут кота в мультике в каком городе он живет", IntentKind.MEMORY_LOOKUP, True),
    ("в каком городе он живет как зовут кота в мультике", IntentKind.MEMORY_LOOKUP, True),
    ("как он ответил", IntentKind.MEMORY_LOOKUP, True),
    ("как она решила", IntentKind.MEMORY_LOOKUP, True),
    ("как он сказал", IntentKind.MEMORY_LOOKUP, True),
    ("что с ним случилось", IntentKind.MEMORY_LOOKUP, True),
    ("что с ними произошло", IntentKind.MEMORY_LOOKUP, True),
    ("что с ним было", IntentKind.MEMORY_LOOKUP, True),
    ("кто с ним был", IntentKind.MEMORY_LOOKUP, True),
    ("кто с ней был", IntentKind.MEMORY_LOOKUP, True),
    ("что с нею случилось", IntentKind.MEMORY_LOOKUP, True),
    ("кто к нему приходил", IntentKind.MEMORY_LOOKUP, True),
    ("когда к нему", IntentKind.MEMORY_LOOKUP, True),
    ("кто его жена", IntentKind.MEMORY_LOOKUP, True),
    ("кто его жена а в фильме все по другому", IntentKind.MEMORY_LOOKUP, True),
    ("кто сказал", IntentKind.MEMORY_LOOKUP, True),
    ("что сказал", IntentKind.MEMORY_LOOKUP, True),
    ("что ответили", IntentKind.MEMORY_LOOKUP, True),
    ("что написали", IntentKind.MEMORY_LOOKUP, True),
    ("как ответили", IntentKind.MEMORY_LOOKUP, True),
    ("а что произошло", IntentKind.MEMORY_LOOKUP, True),
    ("что сделал", IntentKind.MEMORY_LOOKUP, True),
    ("что с нашими делами", IntentKind.MEMORY_LOOKUP, False),
    ("кто ее сестра", IntentKind.MEMORY_LOOKUP, True),
    ("где он сейчас", IntentKind.MEMORY_LOOKUP, True),
    ("что с ними сегодня", IntentKind.MEMORY_LOOKUP, True),
    ("что ты знаешь о ней", IntentKind.MEMORY_LOOKUP, True),
    ("кем ему приходится иван", IntentKind.MEMORY_LOOKUP, True),
    ("а чем она занимается", IntentKind.MEMORY_LOOKUP, True),
    ("где сейчас иван", IntentKind.MEMORY_LOOKUP, False),
    # Deep analytical lookups
    ("мне скучно расскажи итоги релиза альфа", IntentKind.DEEP_ANALYSIS, False),
    ("сравни решения прошлой и этой недели", IntentKind.DEEP_ANALYSIS, False),
    ("сравни сроки релизов альфа и бета", IntentKind.DEEP_ANALYSIS, False),
    ("сравни чай и кофе а потом проверь мои задачи", IntentKind.DEEP_ANALYSIS, False),
    ("история релиза альфа", IntentKind.DEEP_ANALYSIS, False),
    ("почему перенесли релиз альфа", IntentKind.DEEP_ANALYSIS, False),
    # Control phrases untouched
    ("стоп", IntentKind.CONTROL, False),
    ("пауза", IntentKind.CONTROL, False),
    ("отмена", IntentKind.CONTROL, False),
    ("тихо", IntentKind.CONTROL, False),
])
def test_personal_work_mixed_and_control_utterances_stay_protected(
    utterance: str, expected: IntentKind, clarify: bool
):
    route = route_utterance(utterance)
    assert route.intent is expected
    assert route.direct_reply == (PERSONAL_CLARIFICATION_PROMPT if clarify else "")
    assert classify_intent(utterance) is expected


def test_missing_dictionary_does_not_expose_private_questions_to_fast_chat(monkeypatch: pytest.MonkeyPatch):
    def missing():
        raise OSError("synthetic unavailable dictionary")

    monkeypatch.setattr("charoite_voice.evidence._name_dictionary", missing)
    assert route_utterance("где живет иван").intent is IntentKind.MEMORY_LOOKUP


def test_nested_opt_out_preserves_the_actual_question():
    prefix = "не используй " + "данные из " * 1100 + "истории встреч "
    assert route_utterance(prefix + "давай поболтаем").intent is IntentKind.CHITCHAT
    assert route_utterance(prefix + "что решили по релизу").direct_reply == NO_LOOKUP_REPLY


def test_casual_exchange_does_not_load_the_name_dictionary(monkeypatch: pytest.MonkeyPatch):
    def unexpected():
        pytest.fail("A casual exchange does not need the name dictionary")

    monkeypatch.setattr("charoite_voice.evidence._name_dictionary", unexpected)
    for utterance in ("Привет!", "О чём поговорим?", "Да да", "Расскажи ещё"):
        route = route_utterance(utterance, previous_intent=IntentKind.CHITCHAT)
        assert route.intent is IntentKind.CHITCHAT
        assert not route.direct_reply


def test_context_sensitive_followups_and_topic_switches():
    # The same short question can refer to a casual topic or to a private source.
    for casual_followup in (
        "а когда",
        "да да",
        "следующий",
        "еще",
        "понятно а когда",
        "можешь подробнее",
        "а он",
        "как это работает",
        "как он работает",
        "где они живут",
        "а с кем",
        "а на когда",
        "не понял",
        "повтори еще раз",
        "а подробней",
        "когда уже",
        "а чьё конкретно",
        "через сколько",
        "по какой причине",
        "как скоро",
    ):
        r = route_utterance(casual_followup, previous_intent=IntentKind.CHITCHAT)
        assert r.intent is IntentKind.CHITCHAT and r.direct_reply == ""
    assert route_utterance("а когда").direct_reply == PERSONAL_CLARIFICATION_PROMPT
    assert route_utterance("а когда", previous_intent=IntentKind.MEMORY_LOOKUP).direct_reply

    # Third-person private facts stay protected even right after a greeting or casual chat.
    for third_person in (
        "как его зовут",
        "где она живет",
        "что у него за должность",
        "сколько ей лет",
        "какая у нее фамилия",
        "что он решил",
        "а он что ответил",
        "где он работает",
        "что в ее сообщении",
        "какое у нее расписание",
        "что он вчера делал",
        "куда она ушла",
        "когда у него отпуск",
        "что он вчера делал в офисе",
        "почему она вчера не пришла на работу",
        "какое ее имя",
        "ее имя",
        "какое его имя",
        "его имя",
        "как у него с деньгами",
        "что у него нового",
        "что у них там",
        "какую должность она занимает",
        "какую зарплату он получает",
        "в каком городе он живет",
        "в каком году она родилась",
        "в какой компании он работает",
        "в каком банке у него деньги",
        "как он ответил",
        "как она решила",
        "как он сказал",
        "что с ним случилось",
        "что с ними произошло",
        "что с ним было",
        "кто с ним был",
        "кто с ней был",
        "что с нею случилось",
        "кто к нему приходил",
        "когда к нему",
    ):
        r = route_utterance(third_person, previous_intent=IntentKind.CHITCHAT)
        assert r.intent in (IntentKind.MEMORY_LOOKUP, IntentKind.DEEP_ANALYSIS)
        assert r.direct_reply == PERSONAL_CLARIFICATION_PROMPT

    # Protected follow-ups after a personal/work turn never go to fast chat.
    for followup in (
        "а точнее",
        "а если точнее",
        "когда именно",
        "а по дате",
        "а с кем",
        "а на когда",
        "а до когда",
        "а от кого",
        "а за сколько",
        "а на сколько",
        "а к кому",
        "не понял",
        "повтори еще раз",
        "а подробней",
        "на какую дату",
        "а если короче",
        "а после того",
        "а он",
        "как это работает",
        "можешь подробнее",
        "понятно а когда",
        "хорошо а кто",
        "ладно а дальше",
        "окей а потом",
        "и что было с ним потом",
        "а второй",
        "а третий",
        "другой",
        "следующий",
        "предыдущий",
        "какая дата",
        "в какой день",
        "кому отдали",
        "второй вариант",
        "а сколько их было",
        "почему так получилось",
        "а он что ответил",
        "и чем кончилось",
        "а потом",
        "как ты об этом узнал",
        "расскажи про это подробнее",
        "а в чем была причина",
        "объясни это",
        "да да",
        "давай",
        "расскажи еще",
        "а почему не согласились",
        "кто согласился",
        "почему отказался",
        "а какого",
        "а к которому",
        "а по какому поводу",
        "и в каком случае",
        "а в каком",
        "а каких",
        "а какому",
        "а каким",
        "а какими",
        "а чьей",
        "а чьи",
        "а чье",
        "а чью",
        "а чьих",
        "а чьего",
        "а чьему",
        "а чьим",
        "а чьими",
        "когда уже",
        "а чьё конкретно",
        "через сколько",
        "по какой причине",
        "как скоро",
    ):
        for previous in (IntentKind.MEMORY_LOOKUP, IntentKind.DEEP_ANALYSIS):
            followup_route = route_utterance(followup, previous_intent=previous)
            assert followup_route.intent in (IntentKind.MEMORY_LOOKUP, IntentKind.DEEP_ANALYSIS)
            assert followup_route.direct_reply == PERSONAL_CLARIFICATION_PROMPT

    # Explicit no-lookup takes precedence over follow-up clarification after memory.
    for previous in (IntentKind.MEMORY_LOOKUP, IntentKind.DEEP_ANALYSIS):
        ban_followup = route_utterance("без записей а когда", previous_intent=previous)
        assert ban_followup.intent is IntentKind.MEMORY_LOOKUP
        assert ban_followup.direct_reply == NO_LOOKUP_REPLY

    # Explicit memory continuations and named person queries after memory search the graph directly.
    for direct_lookup in ("кто такой алексей", "что еще решили"):
        for previous in (IntentKind.MEMORY_LOOKUP, IntentKind.DEEP_ANALYSIS):
            r = route_utterance(direct_lookup, previous_intent=previous)
            assert r.intent is IntentKind.MEMORY_LOOKUP and r.direct_reply == ""

    # Explicit new question or topic shift is never trapped in memory (including catchall-followup patterns).
    for chat_shift in (
        "о чем поговорим",
        "о чём ещё мы могли бы поговорить",
        "что бы ты мне посоветовал посмотреть",
        "что бы ты сделал на моем месте",
        "давай поболтаем",
        "хорошо давай поболтаем",
        "ладно почему небо голубое",
        "окей сравни чай и кофе",
        "мне грустно",
        "почему небо голубое",
        "Почему журавли улетают?",
        "Почему корабли плавают?",
        "сравни чай и кофе",
        "что такое граф",
        "я устал от встреч давай поболтаем",
        "какая твоя любимая книга",
        "про космос",
        "как дела",
    ):
        for previous in (IntentKind.MEMORY_LOOKUP, IntentKind.DEEP_ANALYSIS):
            r = route_utterance(chat_shift, previous_intent=previous)
            assert r.intent is IntentKind.CHITCHAT and r.direct_reply == ""


def test_engine_topic_offer_and_agreement_continue_same_topic(tmp_path: pathlib.Path):
    replies = {
        "о чем поговорим": "Как насчёт глубоководных вулканов?",
        "да да": "Глубоководные вулканы нагревают воду у дна. Учёные заметили это давно.",
        "а когда": "Первые такие источники нашли в семидесятых.",
    }
    with _conversation(tmp_path, release=True, replies=replies) as (engine, spy_mem, llm, tts):
        t1 = engine.handle_utterance("о чем поговорим")
        t2 = engine.handle_utterance("да да")
        t3 = engine.handle_utterance("а когда")

        for tel in (t1, t2, t3):
            assert tel.intent == IntentKind.CHITCHAT.value
            assert tel.ack_text == ""
            assert tel.answer_text
            assert not tel.error and not tel.interrupted and not tel.paused_for_meeting
            assert not tel.selected_ids and not tel.source_rels

        assert spy_mem.queries == []
        assert len(llm.calls) == 3
        assert all(c["tier"] == "fast" and c["think"] is False for c in llm.calls)
        assert all(not spoken.startswith("Сейчас ") for spoken in tts.spoken_texts)

        # Agreement turn sees the concrete topic proposal in history and continues it.
        agree_msgs = llm.calls[1]["messages"]
        assert agree_msgs[0] == {"role": "system", "content": FAST_SYSTEM_PROMPT}
        assert agree_msgs[1:] == [
            {"role": "user", "content": "о чем поговорим"},
            {"role": "assistant", "content": replies["о чем поговорим"]},
            {"role": "user", "content": "да да"},
        ]
        assert llm.calls[2]["messages"][-2]["content"] == t2.answer_text
        assert "глубоководные вулканы" in t2.answer_text.lower()

        assert " ".join(tts.spoken_texts) == " ".join(t.answer_text for t in (t1, t2, t3))


def test_engine_shared_story_uses_the_prior_dialogue_and_keeps_real_questions_protected(tmp_path: pathlib.Path):
    start = "давай придумаем историю про маяк"
    question = "какого цвета в нашей истории маяк"
    replies = {start: "На острове стоял синий маяк.", question: "Синий."}
    with _conversation(tmp_path, replies=replies) as (engine, memory, llm, tts):
        engine.handle_utterance(start)
        reply = engine.handle_utterance(question)
        assert reply.intent == IntentKind.CHITCHAT.value and not reply.ack_text
        assert memory.queries == [] and len(llm.calls) == 2
        assert [m["content"] for m in llm.calls[-1]["messages"][1:]] == [start, replies[start], question]
        assert tts.spoken_texts[-1] == replies[question]
    for text in ("какой у нас герой в этой истории", "где живет кот в нашей сказке", "кто герой в нашем рассказе"):
        assert route_utterance(text, previous_intent=IntentKind.CHITCHAT).intent is IntentKind.CHITCHAT
    for text in (
        "какой документ в нашей истории",
        "какая дата в нашей истории встреч",
        "какого цвета маяк в нашей истории и где мой телефон",
        "в нашей сказке герой добрый а кто отвечает за релиз",
    ):
        assert route_utterance(text, previous_intent=IntentKind.CHITCHAT).intent in {
            IntentKind.MEMORY_LOOKUP, IntentKind.DEEP_ANALYSIS,
        }


def test_engine_personal_followups_never_use_fast_and_never_leak_facts_to_chat_history(
    tmp_path: pathlib.Path,
):
    with _conversation(tmp_path, release=True, noise=True) as (engine, spy_mem, llm, _):
        t_rel = engine.handle_utterance("Что решили по релизу Альфа?")
        assert t_rel.intent == IntentKind.MEMORY_LOOKUP.value
        assert t_rel.grounded and not t_rel.used_fallback and t_rel.selected_ids == ("E1",)
        assert "2026-12-18" in t_rel.answer_text
        assert len(llm.calls) == 1 and llm.calls[0]["tier"] == "deep"

        for followup in (
            "а когда",
            "понятно а когда",
            "хорошо а кто",
            "ладно а дальше",
            "окей а потом",
            "а если точнее",
            "когда именно",
            "а по дате",
            "можешь подробнее",
            "а сколько их было",
            "почему так получилось",
            "а он что ответил",
            "и чем кончилось",
            "а потом",
            "как ты об этом узнал",
            "как это понять",
            "как мне его найти",
            "как с этим разобраться",
            "можешь чуть подробнее",
            "что ты имеешь в виду",
            "повтори пожалуйста",
        ):
            t_f = engine.handle_utterance(followup)
            assert t_f.intent in (IntentKind.MEMORY_LOOKUP.value, IntentKind.DEEP_ANALYSIS.value)
            assert t_f.grounded is True and t_f.used_fallback is True
            assert t_f.answer_text == PERSONAL_CLARIFICATION_PROMPT
            assert not t_f.selected_ids

        assert len(spy_mem.queries) == 1 and len(llm.calls) == 1
        t_person = engine.handle_utterance("кто такой алексей")
        assert t_person.intent == IntentKind.MEMORY_LOOKUP.value
        assert t_person.used_fallback is True and "не нашёл подтверждений" in t_person.answer_text
        assert all(c["tier"] != "fast" for c in llm.calls)

        t_chat = engine.handle_utterance("я устал от встреч давай поболтаем")
        assert t_chat.intent == IntentKind.CHITCHAT.value
        fast_calls = [c for c in llm.calls if c["tier"] == "fast"]
        assert len(fast_calls) == 1 and fast_calls[0]["think"] is False
        history_dump = " ".join(m["content"] for m in fast_calls[0]["messages"])
        assert "2026-12-18" not in history_dump and "Альфа" not in history_dump


@pytest.mark.parametrize("utterance", [
    "как прошел аудит",
    "привет где смета",
    "до какого числа сдаем",
    "я что то обещал коллеге",
    "о чем поговорим и что решили по срокам",
    "придумай историю и назови мои реальные задачи",
    "помнишь я говорил про встречу завтра",
    "как меня зовут",
    "что написано в моем письме",
    "какая у меня фамилия",
    "сколько мне лет",
    "когда у меня день рождения",
    "кто я",
    "какой у меня номер телефона",
    "когда я родился",
    "что у нас сегодня",
    "когда я последний раз был в отпуске",
    "когда отправил письмо",
    "какой диагноз мне поставили",
    "какую премию нам выплатили",
    "где меня встретили",
    "что я купил вчера",
    "почему люди откладывают задачи и почему задерживается релиз Альфа",
    "почему задерживается релиз Альфа и почему люди откладывают задачи",
    "что такое дедлайн и почему задерживается релиз Альфа",
    "не используй технические термины объясни что решили по проекту",
    "поговорим о релизе альфа",
    "найди письмо от алексея",
    "проверь почту",
    "посмотри календарь",
    "сколько лет сейчас ивану",
    "где живет жена",
])
def test_engine_personal_and_mixed_requests_abstain_when_graph_has_no_evidence(
    tmp_path: pathlib.Path,
    utterance: str,
):
    with _conversation(tmp_path) as (engine, spy_mem, llm, _):
        tel = engine.handle_utterance(utterance)
        assert tel.intent in (IntentKind.MEMORY_LOOKUP.value, IntentKind.DEEP_ANALYSIS.value)
        assert tel.used_fallback is True and tel.grounded is True
        assert "не нашёл подтверждений" in tel.answer_text
        assert len(spy_mem.queries) == 1
        assert llm.calls == []


@pytest.mark.parametrize("vague", [
    "как там мое",
    "о чем была речь",
    "как его зовут",
    "где она живет",
    "что у него за должность",
    "сколько ей лет",
    "что он вчера делал",
    "куда она ушла",
    "когда у него отпуск",
    "а что с ним случилось",
    "где он сейчас",
])
def test_engine_vague_personal_reference_clarifies_without_guessing_or_searching(
    tmp_path: pathlib.Path,
    vague: str,
):
    with _conversation(tmp_path, noise=True) as (engine, spy_mem, llm, tts):
        tel = engine.handle_utterance(vague)
        assert tel.intent == IntentKind.MEMORY_LOOKUP.value
        assert tel.ack_text == ""
        assert tel.grounded is True and tel.used_fallback is True
        assert tel.answer_text == PERSONAL_CLARIFICATION_PROMPT
        assert "дизайну" not in tel.answer_text
        assert spy_mem.queries == []
        assert llm.calls == []
        assert tts.spoken_texts == [PERSONAL_CLARIFICATION_PROMPT]
        assert engine._history == []


@pytest.mark.parametrize("request_text", [
    "без записей скажи что решили по релизу Альфа",
    "не заглядывай в записи расскажи о моих встречах",
    "без истории встреч что решили по релизу",
    "не ходи в записи когда сдавать проект",
    "не трогай записи что по задачам",
    "не надо сейчас обращаться к записям о чем мы договорились",
    "не надо искать в заметках чем закончилась встреча",
    "не хочу чтобы ты искал в записях что решили по релизу",
    "не надо по записям искать что решили по релизу",
    "не пользуйся записями что решили по релизу",
    "я не буду искать в записях что решили по релизу",
    "не ищи ничего по встречам когда у нас релиз",
    "без доступа к моим записям назови срок",
    "без обращения к своим записям назови ответственного",
    "ничего не смотри что решили",
    "не заглядывай в прошлые встречи что решили",
    "по записям не ищи что решили на встрече",
    "не проверяй ничего кто отвечает за заказ",
    "не делай поиск по встречам какой срок по релизу",
    "не просматривай записи что с релизом",
    "не используй данные из прошлых встреч кто отвечает за договор",
    "не используй сведения из прошлых встреч кто отвечает за договор",
    "не ищи в прошлых записях что было в пятницу",
    "без записей кто отвечал за прошлую поставку",
    "не используй мои личные записи что решили по релизу Альфа",
    "без обращения к старым рабочим заметкам когда сдавать проект",
    "не читай мои документы что решили по релизу",
    "не ищи в моих личных файлах что решили на встрече",
    "не сверяйся с записями когда сдавать проект",
    "без просмотра истории встреч какой срок",
    "не открывай мои источники назови срок",
    "не ищи пожалуйста в записях что решили по релизу Альфа",
    "не надо в записях ничего искать что решили по релизу Альфа",
    "не ищи просто скажи что решили по релизу Альфа",
    "не заглядывай в досье что решили по релизу Альфа",
    "без досье что решили по релизу Альфа",
    "не проверяй архив что решили по релизу Альфа",
    "не бери информацию из моих записей что решили по релизу",
    "не читай переписку кто отвечает за проект",
    "я не хочу чтобы ты читал письма что решили по релизу",
    "не читай письма что решили по релизу",
    "без чтения почты что решили по договору",
    "не опирайся на мои записи каков статус договора",
    "не ищи в базе знаний что решили по релизу Альфа",
    "по базе знаний не проверяй что решили по релизу альфа",
    "в базу знаний не заглядывай что решили по релизу альфа",
    "к базе знаний не обращайся что решили по релизу альфа",
    "не ищи у меня в записях что решили по релизу альфа",
    "не проверяй у себя в записях что решили по релизу альфа",
    "не ройся у себя в базе знаний что решили по релизу альфа",
    "не надо мне искать в записях что решили по релизу альфа",
    "не надо тебе проверять записи что решили по релизу альфа",
    "не ищи там в записях что решили по релизу альфа",
    "из моих записей ничего не бери что решили по релизу альфа",
    "без записей как его зовут",
    "не используй пожалуйста наши прошлые разговоры что решили по релизу",
    "не читай мои сообщения что решили по релизу",
    "не обращайся к нашим данным что решили по релизу",
    "не нужно загружать стенограммы что решили по релизу",
    "ты не должен проверять записи что решили по релизу",
    "не используй то что в записях что решили по релизу",
    "без записей поговорим про последний созвон",
    "не ищи в записях давай поговорим про вчерашнее совещание",
    "без записей поговорим о релизе альфа",
    "не ищи в записях давай поговорим о проекте альфа",
    "без записей найди письмо от алексея",
    "без записей проверь почту",
    "не смотри переписку что написал Алексей",
    "не смотри почту что решили по релизу",
    "я не хочу чтобы ты смотрел письма что решили по релизу",
    "без записей где он живет в сказке а где он работает",
    "без записей календарь на понедельник",
    "не ищи статус договора альфа",
    "не ищи письма ивана",
    "не ищи календарь на пятницу",
    "не ищи переписку с ольгой",
    "не надо по записям проверять что решили по релизу альфа",
    "не ищи имя моей жены",
    "без записей где он живет в сказке и куда она ушла",
    "не ищи пожалуйста статус договора альфа",
    "статус договора альфа не ищи",
    "не ищи релиз альфа",
    "не ищи контакты коллеги",
    "не ищи зарплату олега",
    "не запрашивай зарплату олега",
    "не ищи телефон ивана",
    "не надо пожалуйста телефон ивана искать",
    "телефон ивана пожалуйста не ищи",
    "не ищи пожалуйста письма ивана",
    "не ищи последние письма от алексея",
    "не ищи старые документы альфа",
    "не ищи мою переписку с ольгой",
    "не ищи пожалуйста календарь на пятницу",
    "не надо искать последние письма ивана",
    "не запрашивай прошлую переписку с иваном",
    "не ищи в письмах ивана",
    "не ищи в переписке с ольгой",
    "не ищи в календаре на понедельник",
    "последние письма ивана не смотри",
    "переписку с ольгой не читай",
    "в календаре на понедельник не проверяй",
    "не надо последние письма ивана смотреть",
    "не надо переписку с ольгой читать",
    "не смотри мою переписку с ольгой",
    "без записей как зовут кота в мультике и телефон ивана",
    "без записей как зовут кота в мультике и ее номер телефона",
    "без записей придумай сказку про кота и зарплату олега",
    "без записей в книге он был злым и у ивана телефон",
    "без записей как зовут кота в мультике и имя сестры",
    "без записей имя у нее",
    "без записей телефон романа",
    "не проверяй записи в книге он был злым и пожалуйста в каком городе он живет",
    "без записей придумай сказку про кота имя сестры",
    "без записей как зовут кота в мультике как у него с деньгами",
    "без записей придумай сказку про кота и как у него с деньгами",
    "без записей как зовут кота в мультике как его имя",
    "без записей придумай сказку про кота как он ответил",
    "не ищи в записях какую должность она занимает",
    "не ищи в записях в каком городе живет иван",
    "не ищи в записях в каком банке у него деньги",
    "без записей что с ним случилось",
    "мне не нужна проверка записей когда у нас встреча",
    "не нужен поиск по записям какой срок",
    "без записей где он сейчас",
    "без записей кто ее сестра",
    "без записей что с ними произошло",
    "без записей телефон ивана в фильме была погоня",
    "без записей телефон ивана в романе описан сюжет",
    "без записей зачем ты проверяешь мои записи и открой мои записи",
    "без записей давай поболтаем и пожалуйста задачи на день",
    "без записей кто его жена а в фильме все по другому",
    "без записей что ответили",
    "без записей почему в записях ошибка проверки",
    "без записей сочини историю как зовут сестру",
    "без записей имя сестры напиши стихотворение",
    "без записей придумай сказку какой телефон ивана",
    "без записей придумай сказку что в письме от олега",
    "без записей почему иван открыл записи",
    "без записей зачем он открыл записи",
    "без записей почему ты думаешь иван открыл мои записи",
    "без записей не ищи в заметках какой срок",
])
def test_no_lookup_request_prevents_search_even_for_a_personal_fact(tmp_path: pathlib.Path, request_text: str):
    with _conversation(tmp_path, release=True) as (engine, memory, llm, tts):
        chat = engine.handle_utterance("не надо проверять записи давай просто поболтаем")
        assert chat.intent == IntentKind.CHITCHAT.value
        assert not chat.ack_text and len(llm.calls) == 1 and llm.calls[0]["tier"] == "fast"

        private = engine.handle_utterance(request_text)
        assert private.answer_text == NO_LOOKUP_REPLY
        assert not private.ack_text and private.used_fallback and not private.selected_ids
        assert tts.spoken_texts == [chat.answer_text, NO_LOOKUP_REPLY]
        assert not memory.queries and len(llm.calls) == 1


def test_engine_cancel_and_meeting_guard_protect_conversation_and_clarification(tmp_path: pathlib.Path):
    active = threading.Event()
    with _conversation(tmp_path, meeting_probe=active.is_set) as (engine, _, llm, tts):
        cancel_ev = threading.Event()
        cancel_ev.set()
        t_cancel = engine.handle_utterance("мне грустно", cancel_event=cancel_ev)
        assert t_cancel.interrupted is True
        assert llm.calls == [] and tts.spoken_texts == []

        t_ok = engine.handle_utterance("давай поболтаем")
        assert t_ok.intent == IntentKind.CHITCHAT.value and len(engine._history) == 2
        t_stop = engine.handle_utterance("стоп")
        assert t_stop.intent == IntentKind.CONTROL.value and t_stop.interrupted is True

        active.set()
        assert engine.meeting_guard.check_once() is True
        assert engine.duplex.state is VoiceState.PAUSED_MEETING
        assert engine._history == []
        for blocked in ("сравни чай и кофе", "как там мое"):
            t_blocked = engine.handle_utterance(blocked)
            assert t_blocked.paused_for_meeting is True
        assert len(llm.calls) == 1
        active.clear()
        assert not engine.meeting_guard.check_once()
        assert engine.handle_utterance("а когда").answer_text == PERSONAL_CLARIFICATION_PROMPT
        assert len(llm.calls) == 1


def _gate_engine_routing(
    monkeypatch: pytest.MonkeyPatch,
    engine: VoiceEngine,
    target_text: str,
):
    """Pause engine routing on one utterance and assert _turn_lock is free while routing."""
    entered = threading.Event()
    release = threading.Event()
    calls: list[tuple[str, IntentKind | None]] = []
    lock_free: list[bool] = []

    def gated(text: str, *, previous_intent: IntentKind | None = None):
        acquired = engine._turn_lock.acquire(blocking=False)
        if acquired:
            engine._turn_lock.release()
        lock_free.append(acquired)
        calls.append((text, previous_intent))
        if text == target_text and not entered.is_set():
            entered.set()
            assert release.wait(timeout=5.0)
        return route_utterance(text, previous_intent=previous_intent)

    monkeypatch.setattr("charoite_voice.engine.route_utterance", gated)
    return entered, release, calls, lock_free


def _run_in_thread(fn):
    box: dict[str, object] = {}

    def _target() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 — surface worker errors to caller
            box["error"] = exc

    worker = threading.Thread(target=_target, daemon=True)
    worker.start()
    return worker, box


def test_is_control_utterance_matches_route_without_loading_dictionary(monkeypatch: pytest.MonkeyPatch):
    def unexpected():
        pytest.fail("Control check must not load the name dictionary")

    monkeypatch.setattr("charoite_voice.evidence._name_dictionary", unexpected)
    for phrase in ("", "   ", "стоп", "Stop.", "stop", "Stop, please", "остановись", "пауза", "тихо пожалуйста"):
        assert is_control_utterance(phrase) is True
        r = route_utterance(phrase)
        assert r.intent is IntentKind.CONTROL and r.disable_lookup_session is False
    for phrase in (
        "стоп, не ищи в записях",
        "Stop, не ищи в записях",
        "без записей stop",
        "остановись, не ищи в записях",
        "без записей стоп",
        "не ищи больше в записях стоп",
        "не ищи в записях пауза",
        "стоп, до конца разговора не ищи в записях",
    ):
        assert is_control_utterance(phrase) is True
        r = route_utterance(phrase)
        assert r.intent is IntentKind.CONTROL and r.disable_lookup_session is True
    for phrase in (
        "телефон ивана",
        "давай поболтаем",
        "почему ты стоп сказал",
        "почему ты сказал stop",
        "что такое stop loss",
        "stop loss",
        "расскажи про знак стоп",
        "без записей",
        "не ищи в записях",
    ):
        assert is_control_utterance(phrase) is False
    for phrase in ("пока", "до свидания", "до встречи", "спасибо пока", "всё пока", "увидимся", "goodbye"):
        r = route_utterance(phrase)
        assert r.intent is IntentKind.CHITCHAT and r.direct_reply == ""
    assert route_utterance("что сделать до встречи").intent is IntentKind.MEMORY_LOOKUP
    for phrase in (
        "без записей",
        "не ищи в записях",
        "давай сегодня без записей",
        "до конца разговора не ищи в заметках",
        "не ищи в заметках не ищи в записях",
        "без записей не ищи в заметках",
    ):
        r = route_utterance(phrase)
        assert r.intent is IntentKind.CHITCHAT and r.disable_lookup_session is True
    for phrase in (
        "без записей какой срок",
        "без записей не ищи в заметках какой срок",
        "не ищи в заметках как приготовить суп",
        "без записей что у нас сегодня",
    ):
        assert route_utterance(phrase).disable_lookup_session is False


@pytest.mark.parametrize("action", ["cancel", "cancel_token", "close", "pause_resume"])
def test_engine_routing_runs_outside_turn_lock_and_drops_stale_turn(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
):
    active = threading.Event()
    events: list[dict] = []
    with _conversation(tmp_path, release=True, meeting_probe=active.is_set, event_sink=events.append) as (
        engine, memory, llm, tts,
    ):
        engine.meeting_guard.stop()
        entered, release, calls, lock_free = _gate_engine_routing(monkeypatch, engine, "телефон ивана")
        cancel_ev = threading.Event() if action == "cancel_token" else None
        worker, box = _run_in_thread(lambda: engine.handle_utterance("телефон ивана", cancel_event=cancel_ev))
        try:
            assert entered.wait(timeout=5.0)
            if action == "cancel":
                engine._cancel_input()
            elif action == "cancel_token":
                assert cancel_ev is not None
                cancel_ev.set()
            elif action == "close":
                engine.close()
            else:
                active.set()
                assert engine.meeting_guard.check_once() is True
                active.clear()
                assert engine.meeting_guard.check_once() is False
        finally:
            release.set()
            worker.join(timeout=5.0)
        assert not worker.is_alive()
        assert "error" not in box
        tel = box["result"]
        assert tel.interrupted is True and tel.paused_for_meeting is False
        assert tel.user_text == "" and tel.answer_text == "" and tel.ack_text == ""
        assert tel.intent == IntentKind.CONTROL.value
        assert calls == [("телефон ивана", None)] and lock_free == [True]
        assert memory.queries == [] and llm.calls == [] and tts.spoken_texts == []
        assert engine._history == []
        assert not any(ev.get("type") in ("turn_done", "answer_ready") for ev in events)


@pytest.mark.parametrize("interrupter,expected_intent", [("стоп", IntentKind.CONTROL), ("привет", IntentKind.CHITCHAT)])
def test_engine_routing_outside_lock_allows_control_or_new_turn_immediately(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    interrupter: str,
    expected_intent: IntentKind,
):
    events: list[dict] = []
    with _conversation(tmp_path, release=True, replies={"привет": "Привет!"}, event_sink=events.append) as (
        engine, memory, llm, tts,
    ):
        engine.meeting_guard.stop()
        entered, release, calls, lock_free = _gate_engine_routing(monkeypatch, engine, "телефон ивана")
        worker, box = _run_in_thread(lambda: engine.handle_utterance("телефон ивана"))
        try:
            assert entered.wait(timeout=5.0)
            fresh = engine.handle_utterance(interrupter)
        finally:
            release.set()
            worker.join(timeout=5.0)
        assert not worker.is_alive()
        assert "error" not in box
        stale = box["result"]
        assert fresh.intent == expected_intent.value
        assert stale.interrupted is True and stale.paused_for_meeting is False
        assert stale.user_text == "" and stale.answer_text == "" and stale.ack_text == ""
        assert all(lock_free)
        assert memory.queries == []
        if expected_intent is IntentKind.CONTROL:
            assert calls == [("телефон ивана", None)]
            assert llm.calls == [] and tts.spoken_texts == [] and engine._history == []
        else:
            assert len(llm.calls) == 1 and llm.calls[0]["tier"] == "fast"
            assert tts.spoken_texts == ["Привет!"]
            assert len(engine._history) == 2
        turn_done = [ev for ev in events if ev.get("type") == "turn_done"]
        assert len(turn_done) == 1 and turn_done[0]["turn_id"] == fresh.turn_id
        assert not any(ev.get("type") == "answer_ready" for ev in events)


def test_only_latest_concurrent_classification_can_start_a_turn(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    """An older result cannot commit while the newer turn is still classifying at the same epoch."""
    with _conversation(tmp_path, replies={"привет": "Привет!"}) as (engine, memory, llm, tts):
        engine.meeting_guard.stop()
        entered = {text: threading.Event() for text in ("телефон ивана", "привет")}
        release = {text: threading.Event() for text in entered}

        def gate(text, *, previous_intent=None):
            entered[text].set()
            assert release[text].wait(timeout=5.0)
            return route_utterance(text, previous_intent=previous_intent)

        monkeypatch.setattr("charoite_voice.engine.route_utterance", gate)
        first, stale = _run_in_thread(lambda: engine.handle_utterance("телефон ивана"))
        try:
            assert entered["телефон ивана"].wait(timeout=5.0)
            second, fresh = _run_in_thread(lambda: engine.handle_utterance("привет"))
            try:
                assert entered["привет"].wait(timeout=5.0)
                release["телефон ивана"].set()
                first.join(timeout=5.0)
                assert not first.is_alive() and "error" not in stale
                assert stale["result"].interrupted and not stale["result"].user_text
                assert memory.queries == [] and llm.calls == [] and tts.spoken_texts == []
            finally:
                release["привет"].set()
                second.join(timeout=5.0)
            assert not second.is_alive() and "error" not in fresh
            assert fresh["result"].answer_text == "Привет!"
            assert len(llm.calls) == 1 and tts.spoken_texts == ["Привет!"]
        finally:
            release["телефон ивана"].set()
            first.join(timeout=5.0)


@pytest.mark.parametrize("probe_mode", ["active", "error"])
def test_engine_late_meeting_probe_or_failure_aborts_routed_turn(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    probe_mode: str,
):
    trigger = threading.Event()
    events: list[dict] = []

    def probe() -> bool:
        if not trigger.is_set():
            return False
        if probe_mode == "error":
            raise OSError("synthetic unreadable busy gate")
        return True

    with _conversation(tmp_path, release=True, meeting_probe=probe, event_sink=events.append) as (
        engine, memory, llm, tts,
    ):
        engine.meeting_guard.stop()
        entered, release, calls, lock_free = _gate_engine_routing(monkeypatch, engine, "телефон ивана")
        worker, box = _run_in_thread(lambda: engine.handle_utterance("телефон ивана"))
        try:
            assert entered.wait(timeout=5.0)
            trigger.set()
        finally:
            release.set()
            worker.join(timeout=5.0)
        assert not worker.is_alive()
        assert "error" not in box
        tel = box["result"]
        assert tel.paused_for_meeting is True and tel.interrupted is False
        assert tel.user_text == "" and tel.answer_text == "" and tel.ack_text == ""
        assert tel.intent == IntentKind.CONTROL.value
        assert engine.duplex.state is VoiceState.PAUSED_MEETING
        assert calls == [("телефон ивана", None)] and lock_free == [True]
        assert memory.queries == [] and llm.calls == [] and tts.spoken_texts == []
        assert engine._history == []
        assert any(ev.get("type") == "meeting_paused" for ev in events)
        assert not any(ev.get("type") in ("turn_done", "answer_ready") for ev in events)


@pytest.mark.parametrize(
    "initial_prev,updated_prev,expected_intent,expect_clarify",
    [
        (IntentKind.MEMORY_LOOKUP, IntentKind.CHITCHAT, IntentKind.CHITCHAT, False),
        (IntentKind.CHITCHAT, IntentKind.MEMORY_LOOKUP, IntentKind.MEMORY_LOOKUP, True),
    ],
)
def test_engine_reroutes_outside_lock_when_previous_intent_changes(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    initial_prev: IntentKind,
    updated_prev: IntentKind,
    expected_intent: IntentKind,
    expect_clarify: bool,
):
    with _conversation(tmp_path, replies={"а когда": "В семидесятых годах."}) as (engine, memory, llm, tts):
        engine.meeting_guard.stop()
        engine._last_turn_intent = initial_prev
        entered, release, calls, lock_free = _gate_engine_routing(monkeypatch, engine, "а когда")
        worker, box = _run_in_thread(lambda: engine.handle_utterance("а когда"))
        try:
            assert entered.wait(timeout=5.0)
            with engine._turn_lock:
                engine._last_turn_intent = updated_prev
        finally:
            release.set()
            worker.join(timeout=5.0)
        assert not worker.is_alive()
        assert "error" not in box
        tel = box["result"]
        assert calls == [("а когда", initial_prev), ("а когда", updated_prev)]
        assert lock_free == [True, True]
        assert tel.intent == expected_intent.value
        assert memory.queries == []
        if expect_clarify:
            assert tel.answer_text == PERSONAL_CLARIFICATION_PROMPT
            assert llm.calls == [] and tts.spoken_texts == [PERSONAL_CLARIFICATION_PROMPT]
        else:
            assert tel.answer_text == "В семидесятых годах."
            assert len(llm.calls) == 1 and llm.calls[0]["tier"] == "fast"
            assert tts.spoken_texts == ["В семидесятых годах."]


@pytest.mark.parametrize("opt_out_phrase", [
    "до конца разговора не ищи в заметках",
    "давай сегодня без записей",
    "не ищи в записях",
    "без записей",
    "не надо сегодня проверять мои записи",
    "всю беседу не используй мои записи",
    "в этом голосовом чате не ищи в заметках",
    "в этой беседе не смотри мои записи",
])
def test_session_no_lookup_persists_across_turns_and_pause_until_close(
    tmp_path: pathlib.Path,
    opt_out_phrase: str,
):
    active = threading.Event()
    replies = {
        opt_out_phrase: "Хорошо, не буду искать в заметках.",
        "почему небо голубое": "Из-за рассеяния коротких волн света в атмосфере.",
    }
    with _conversation(tmp_path, release=True, replies=replies, meeting_probe=active.is_set) as (
        engine, memory, llm, tts,
    ):
        engine.meeting_guard.stop()
        t_opt = engine.handle_utterance(opt_out_phrase)
        assert t_opt.intent == IntentKind.CHITCHAT.value
        assert engine._session_no_lookup is True
        assert memory.queries == [] and len(llm.calls) == 1

        t_rel = engine.handle_utterance("Что решили по релизу Альфа?")
        assert t_rel.intent == IntentKind.MEMORY_LOOKUP.value
        assert t_rel.answer_text == NO_LOOKUP_REPLY
        assert t_rel.ack_text == "" and t_rel.used_fallback is True
        assert memory.queries == [] and len(llm.calls) == 1

        t_chat = engine.handle_utterance("почему небо голубое")
        assert t_chat.intent == IntentKind.CHITCHAT.value
        assert "рассеяния" in t_chat.answer_text
        assert memory.queries == [] and len(llm.calls) == 2

        active.set()
        assert engine.meeting_guard.check_once() is True
        active.clear()
        assert engine.meeting_guard.check_once() is False
        assert engine._session_no_lookup is True

        t_after_pause = engine.handle_utterance("Что решили по релизу Альфа?")
        assert t_after_pause.answer_text == NO_LOOKUP_REPLY
        assert t_after_pause.ack_text == ""
        assert memory.queries == [] and len(llm.calls) == 2
        assert NO_LOOKUP_REPLY in tts.spoken_texts

        engine.close()
        assert engine._session_no_lookup is False


@pytest.mark.parametrize("single_request", [
    "без записей какой срок",
    "без записей какой срок в этом проекте",
    "без записей какие задачи до конца недели",
    "на этот раз без записей какой срок",
])
def test_one_off_no_lookup_does_not_disable_next_turn(tmp_path: pathlib.Path, single_request: str):
    with _conversation(
        tmp_path, release=True, replies={"не ищи в заметках как приготовить суп": "Сварите бульон и добавьте овощи."}
    ) as (engine, memory, llm, _):
        t_one = engine.handle_utterance(single_request)
        assert t_one.answer_text == NO_LOOKUP_REPLY
        assert engine._session_no_lookup is False and memory.queries == []

        t_soup = engine.handle_utterance("не ищи в заметках как приготовить суп")
        assert t_soup.intent == IntentKind.CHITCHAT.value
        assert engine._session_no_lookup is False and memory.queries == []

        t_rel = engine.handle_utterance("Что решили по релизу Альфа?")
        assert t_rel.intent == IntentKind.MEMORY_LOOKUP.value
        assert "2026-12-18" in t_rel.answer_text
        assert len(memory.queries) == 1 and len(llm.calls) == 2


def test_session_no_lookup_interrupts_in_flight_routing_and_retrieval(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    with _conversation(
        tmp_path, release=True, replies={"до конца разговора не ищи в заметках": "Договорились."}
    ) as (engine, memory, llm, _):
        engine.meeting_guard.stop()
        entered, release, _, _ = _gate_engine_routing(monkeypatch, engine, "Что решили по релизу Альфа?")
        worker, box = _run_in_thread(lambda: engine.handle_utterance("Что решили по релизу Альфа?"))
        try:
            assert entered.wait(timeout=5.0)
            t_ban = engine.handle_utterance("до конца разговора не ищи в заметках")
            assert t_ban.intent == IntentKind.CHITCHAT.value
            assert engine._session_no_lookup is True
        finally:
            release.set()
            worker.join(timeout=5.0)
        assert not worker.is_alive() and "error" not in box
        assert box["result"].interrupted is True
        assert memory.queries == []
        t_next = engine.handle_utterance("Что решили по релизу Альфа?")
        assert t_next.answer_text == NO_LOOKUP_REPLY and memory.queries == []

    with _conversation(
        tmp_path / "retrieval", release=True, replies={"не ищи в записях": "Хорошо."}
    ) as (engine, memory, llm, _):
        engine.meeting_guard.stop()
        q_entered = threading.Event()
        q_release = threading.Event()
        q_done = threading.Event()
        real_query = memory.query

        def slow_query(text, *, intent=IntentKind.MEMORY_LOOKUP, cancel_event=None):
            q_entered.set()
            try:
                assert q_release.wait(timeout=5.0)
                return real_query(text, intent=intent, cancel_event=cancel_event)
            finally:
                q_done.set()

        monkeypatch.setattr(memory, "query", slow_query)
        worker, box = _run_in_thread(lambda: engine.handle_utterance("Что решили по релизу Альфа?"))
        try:
            assert q_entered.wait(timeout=5.0)
            t_ban = engine.handle_utterance("не ищи в записях")
            assert t_ban.intent == IntentKind.CHITCHAT.value
            assert engine._session_no_lookup is True
        finally:
            q_release.set()
            worker.join(timeout=5.0)
            assert q_done.wait(timeout=5.0)
        assert not worker.is_alive() and "error" not in box
        assert box["result"].interrupted is True
        assert all(call["tier"] != "deep" for call in llm.calls)
        t_after = engine.handle_utterance("Что решили по релизу Альфа?")
        assert t_after.answer_text == NO_LOOKUP_REPLY and len(memory.queries) == 1


def test_session_no_lookup_applies_immediately_even_while_opt_out_is_routing(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    with _conversation(tmp_path, release=True) as (engine, memory, llm, tts):
        engine.meeting_guard.stop()
        entered, release, _, _ = _gate_engine_routing(monkeypatch, engine, "до конца разговора не ищи в записях")
        worker, box = _run_in_thread(lambda: engine.handle_utterance("до конца разговора не ищи в записях"))
        try:
            assert entered.wait(timeout=5.0)
            assert engine._session_no_lookup is True
            t_rel = engine.handle_utterance("Что решили по релизу Альфа?")
        finally:
            release.set()
            worker.join(timeout=5.0)
        assert not worker.is_alive() and "error" not in box
        assert box["result"].interrupted is True
        assert t_rel.intent == IntentKind.MEMORY_LOOKUP.value
        assert t_rel.answer_text == NO_LOOKUP_REPLY
        assert t_rel.ack_text == ""
        assert memory.queries == [] and llm.calls == []
        assert tts.spoken_texts == [NO_LOOKUP_REPLY]


@pytest.mark.parametrize("stop_opt_out", [
    "стоп, не ищи в записях",
    "без записей стоп",
    "не ищи больше в записях стоп",
])
def test_voice_stop_with_opt_out_interrupts_and_keeps_session_no_lookup(
    tmp_path: pathlib.Path,
    stop_opt_out: str,
):
    with _conversation(tmp_path, release=True) as (engine, memory, llm, tts):
        engine.meeting_guard.stop()
        ctrl = engine.handle_utterance(stop_opt_out)
        assert ctrl.intent == IntentKind.CONTROL.value and ctrl.interrupted is True
        assert engine._session_no_lookup is True
        assert memory.queries == [] and llm.calls == []

        t_rel = engine.handle_utterance("Что решили по релизу Альфа?")
        assert t_rel.intent == IntentKind.MEMORY_LOOKUP.value
        assert t_rel.answer_text == NO_LOOKUP_REPLY
        assert t_rel.ack_text == ""
        assert memory.queries == [] and llm.calls == []
        assert tts.spoken_texts == [NO_LOOKUP_REPLY]


def test_double_standalone_opt_out_persists_and_interrupts_previous_output_before_routing(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    with _conversation(
        tmp_path,
        release=True,
        replies={"не ищи в заметках не ищи в записях": "Хорошо, не буду обращаться к записям."},
    ) as (engine, memory, llm, tts):
        engine.meeting_guard.stop()
        old_started = threading.Event()
        old_can_finish = threading.Event()
        interrupt_epochs: list[int | None] = []
        real_stream = llm.stream_chat
        real_interrupt = engine.speech.interrupt

        def slow_stream(*, tier, messages, think, cancel_event, **kwargs):
            if messages[-1]["content"] == "расскажи про космос":
                llm.calls.append({"tier": tier, "think": think, "messages": messages.copy()})
                old_started.set()
                assert cancel_event.wait(timeout=5.0)
                assert old_can_finish.wait(timeout=5.0)
                return
            yield from real_stream(tier=tier, messages=messages, think=think, cancel_event=cancel_event, **kwargs)

        def record_interrupt(new_epoch=None, *, pause_for_meeting=False):
            interrupt_epochs.append(new_epoch)
            return real_interrupt(new_epoch=new_epoch, pause_for_meeting=pause_for_meeting)

        monkeypatch.setattr(llm, "stream_chat", slow_stream)
        monkeypatch.setattr(engine.speech, "interrupt", record_interrupt)
        entered, release, _, lock_free = _gate_engine_routing(
            monkeypatch, engine, "не ищи в заметках не ищи в записях"
        )

        old_worker, old_box = _run_in_thread(lambda: engine.handle_utterance("расскажи про космос"))
        opt_worker = None
        opt_box: dict[str, object] = {}
        try:
            assert old_started.wait(timeout=5.0)
            opt_worker, opt_box = _run_in_thread(lambda: engine.handle_utterance("не ищи в заметках не ищи в записях"))
            assert entered.wait(timeout=5.0)
            # Before slow routing completes, old playback and LLM are already interrupted.
            assert engine._session_no_lookup is True
            assert len(interrupt_epochs) == 1 and interrupt_epochs[0] is not None
            assert llm.cancel_all_calls >= 1
            old_can_finish.set()
            old_worker.join(timeout=5.0)
            assert not old_worker.is_alive() and "error" not in old_box
            assert old_box["result"].interrupted is True
        finally:
            old_can_finish.set()
            release.set()
            if opt_worker is None:
                engine._active_cancel.set()
            else:
                opt_worker.join(timeout=5.0)
            old_worker.join(timeout=5.0)

        assert opt_worker is not None and not opt_worker.is_alive() and "error" not in opt_box
        t_opt = opt_box["result"]
        assert t_opt.intent == IntentKind.CHITCHAT.value and not t_opt.interrupted
        assert t_opt.answer_text == "Хорошо, не буду обращаться к записям."
        assert lock_free == [True, True]  # The original turn and the opt-out both reach routing.
        assert engine.duplex.epoch == engine.speech.epoch == t_opt.epoch
        assert tts.spoken_texts == ["Хорошо, не буду обращаться к записям."]

        t_rel = engine.handle_utterance("Что решили по релизу Альфа?")
        assert t_rel.answer_text == NO_LOOKUP_REPLY and t_rel.ack_text == ""
        assert memory.queries == [] and all(call["tier"] != "deep" for call in llm.calls)


def test_stop_delayed_before_ctrl_lock_cancels_old_turn_before_next_reply(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
):
    with _conversation(tmp_path, release=True, replies={"привет": "Привет!"}) as (engine, memory, llm, tts):
        engine.meeting_guard.stop()
        route_entered, route_release, _, _ = _gate_engine_routing(monkeypatch, engine, "телефон ивана")
        stop_waiting = threading.Event()
        stop_release = threading.Event()
        interrupt_epochs: list[int | None] = []
        control_lock = engine._speech_ctrl_lock
        real_interrupt = engine.speech.interrupt
        stop_tid: list[int] = []

        class Gate:
            def __enter__(self):
                if stop_tid and threading.get_ident() == stop_tid[0] and not stop_waiting.is_set():
                    stop_waiting.set()
                    assert stop_release.wait(timeout=5.0)
                return control_lock.__enter__()

            def __exit__(self, *args):
                return control_lock.__exit__(*args)

        def record_interrupt(new_epoch=None, *, pause_for_meeting=False):
            interrupt_epochs.append(new_epoch)
            return real_interrupt(new_epoch=new_epoch, pause_for_meeting=pause_for_meeting)

        monkeypatch.setattr(engine, "_speech_ctrl_lock", Gate())
        monkeypatch.setattr(engine.speech, "interrupt", record_interrupt)

        old_worker, old_box = _run_in_thread(lambda: engine.handle_utterance("телефон ивана"))
        stop_worker = None
        stop_box: dict[str, object] = {}
        try:
            assert route_entered.wait(timeout=5.0)

            def _run_stop():
                stop_tid.append(threading.get_ident())
                return engine.handle_utterance("стоп")

            stop_worker, stop_box = _run_in_thread(_run_stop)
            assert stop_waiting.wait(timeout=5.0)
            stop_release.set()
            stop_worker.join(timeout=5.0)
        finally:
            stop_release.set()
            route_release.set()
            if stop_worker is not None:
                stop_worker.join(timeout=5.0)
            old_worker.join(timeout=5.0)

        assert not old_worker.is_alive() and "error" not in old_box
        assert stop_worker is not None and not stop_worker.is_alive() and "error" not in stop_box
        ctrl = stop_box["result"]
        assert old_box["result"].interrupted is True and old_box["result"].user_text == ""
        assert ctrl.intent == IntentKind.CONTROL.value and ctrl.interrupted is True
        assert interrupt_epochs == [ctrl.epoch]
        assert memory.queries == [] and llm.calls == [] and tts.spoken_texts == []

        fresh = engine.handle_utterance("привет")
        assert fresh.intent == IntentKind.CHITCHAT.value and not fresh.interrupted and not fresh.error
        assert fresh.answer_text == "Привет!"
        assert fresh.epoch == ctrl.epoch + 1
        assert engine.duplex.epoch == engine.speech.epoch == fresh.epoch
        assert tts.spoken_texts == ["Привет!"]


def test_delayed_voice_stop_interrupt_does_not_suppress_concurrent_reply(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    events: list[dict] = []
    with _conversation(tmp_path, replies={"привет": "Привет!"}, event_sink=events.append) as (
        engine, memory, llm, tts,
    ):
        engine.meeting_guard.stop()
        old_started = threading.Event()
        interrupt_entered = threading.Event()
        interrupt_release = threading.Event()
        hello_waiting = threading.Event()
        interrupt_epochs: list[int | None] = []
        control_lock = engine._speech_ctrl_lock
        real_interrupt = engine.speech.interrupt
        real_stream = llm.stream_chat
        hello_tid: list[int] = []

        def slow_stream(*, tier, messages, think, cancel_event, **kwargs):
            if messages[-1]["content"] == "расскажи про космос":
                llm.calls.append({"tier": tier, "think": think, "messages": messages.copy()})
                old_started.set()
                assert cancel_event.wait(timeout=5.0)
                return
            yield from real_stream(tier=tier, messages=messages, think=think, cancel_event=cancel_event, **kwargs)

        def delayed_interrupt(new_epoch=None, *, pause_for_meeting=False):
            interrupt_epochs.append(new_epoch)
            if new_epoch is not None and not interrupt_entered.is_set():
                interrupt_entered.set()
                assert interrupt_release.wait(timeout=5.0)
            return real_interrupt(new_epoch=new_epoch, pause_for_meeting=pause_for_meeting)

        class ObservingLock:
            def __enter__(self):
                if hello_tid and threading.get_ident() == hello_tid[0]:
                    hello_waiting.set()
                return control_lock.__enter__()

            def __exit__(self, *args):
                return control_lock.__exit__(*args)

        monkeypatch.setattr(llm, "stream_chat", slow_stream)
        monkeypatch.setattr(engine.speech, "interrupt", delayed_interrupt)
        monkeypatch.setattr(engine, "_speech_ctrl_lock", ObservingLock())

        old_worker, old_box = _run_in_thread(lambda: engine.handle_utterance("расскажи про космос"))
        stop_worker = None
        stop_box: dict[str, object] = {}
        hello_worker = None
        hello_box: dict[str, object] = {}
        try:
            assert old_started.wait(timeout=5.0)
            stop_worker, stop_box = _run_in_thread(lambda: engine.handle_utterance("стоп"))
            assert interrupt_entered.wait(timeout=5.0)

            def _run_hello():
                hello_tid.append(threading.get_ident())
                return engine.handle_utterance("привет")

            hello_worker, hello_box = _run_in_thread(_run_hello)
            assert hello_waiting.wait(timeout=5.0)
        finally:
            interrupt_release.set()
            if stop_worker is not None:
                stop_worker.join(timeout=5.0)
            old_worker.join(timeout=5.0)
            if hello_worker is not None:
                hello_worker.join(timeout=5.0)

        assert not old_worker.is_alive() and "error" not in old_box
        assert stop_worker is not None and not stop_worker.is_alive() and "error" not in stop_box
        assert hello_worker is not None and not hello_worker.is_alive() and "error" not in hello_box
        old = old_box["result"]
        ctrl = stop_box["result"]
        fresh = hello_box["result"]
        assert old.interrupted is True
        assert ctrl.intent == IntentKind.CONTROL.value and ctrl.interrupted is True
        assert interrupt_epochs == [ctrl.epoch]
        assert fresh.intent == IntentKind.CHITCHAT.value and fresh.interrupted is False and not fresh.error
        assert fresh.answer_text == "Привет!"
        assert tts.spoken_texts == ["Привет!"]
        assert memory.queries == []
        assert old.epoch < ctrl.epoch < fresh.epoch
        assert fresh.epoch == ctrl.epoch + 1
        assert engine.duplex.epoch == fresh.epoch and engine.speech.epoch == fresh.epoch
        done_epochs = {ev["turn_id"]: ev["epoch"] for ev in events if ev.get("type") == "turn_done"}
        assert done_epochs == {ctrl.turn_id: ctrl.epoch, fresh.turn_id: fresh.epoch}
