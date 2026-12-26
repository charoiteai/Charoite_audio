"""Opt-in privacy-guarded public web search for Charoite Voice.

Core safety invariants (mutation_critical doors):
1. ``allow_web_search``: strictly opt-in (``voice.web_search_enabled is True``),
   overridden by ``privacy.kill_switch_active`` and blocked during live meetings
   or ``session_no_lookup``.
2. ``outbound_privacy_gate``: fail-closed filter before any network byte leaves
   the machine. Blocks queries whenever the graph entity index is unavailable,
   or the text mentions any graph entity / ``sufler.vocabulary`` term, session
   work/chat history tokens, work/personal keywords, or PII/paths/IPs/numbers.
3. ``search_https``: HTTPS-only port 443 against an explicit allowlist of keyless
   public reference APIs (MediaWiki Action API ``/w/api.php`` and Open-Meteo), with
   redirects disabled, DNS IP validation rejecting private/loopback/link-local/
   reserved/multicast addresses (pinned per connection against DNS rebinding),
   strict timeouts, bounded response bytes, and prompt-injection sanitization.
"""
from __future__ import annotations

import dataclasses
import html
import http.client
import ipaddress
import json
import math
import re
import socket
import ssl
import threading
import time
import unicodedata
import urllib.parse
from collections.abc import Callable, Collection
from functools import lru_cache

import privacy
import threads
from charoite_voice.duplex import tokenize_words
from charoite_voice.evidence import sanitize_untrusted_text

ALLOWED_WEB_HOSTS: frozenset[str] = frozenset({
    "ru.wikipedia.org",
    "en.wikipedia.org",
    "geocoding-api.open-meteo.com",
    "api.open-meteo.com",
})

_USER_AGENT = "CharoiteVoice/1.0 (+https://github.com/charoiteai/Charoite_audio)"
_MAX_QUERY_CHARS = 180
_MAX_SNIPPET_CHARS = 400
_MAX_RESPONSE_BYTES = 32_768

_EXPLICIT_WEB_TRIGGERS = (
    "поищи в интернете", "найди в интернете", "посмотри в интернете", "проверь в интернете",
    "погугли", "загугли", "в интернете", "в википедии", "поищи в сети", "найди в сети",
)
_WEATHER_KEYWORDS = frozenset({
    "погода", "погоду", "погоде", "температура", "температуру", "прогноз", "градусов", "дождь", "снег",
})
_EXTERNAL_FACT_PREFIXES = (
    "кто такой", "кто такая", "кто такие", "что такое", "когда вышел", "когда вышла",
    "когда основали", "когда родился", "когда родилась", "столица ", "население ",
    "высота ", "какая версия", "последняя версия", "где находится",
)

_WEB_STOPWORDS = frozenset({
    "поищи", "найди", "посмотри", "проверь", "погугли", "загугли", "интернете", "интернет",
    "википедии", "википедия", "сети", "пожалуйста", "скажи", "расскажи", "подскажи",
    "что", "такое", "кто", "такой", "такая", "такие", "где", "когда", "как", "какая",
    "какой", "какие", "про", "об", "обо", "для", "или", "это", "сейчас", "сегодня", "завтра",
    "все", "так", "еще", "тут", "там", "вот", "над", "под", "без", "при", "его", "она", "они", "оно",
    "через", "после", "перед", "между", "около", "чтобы", "если", "пока", "только",
    "the", "and", "for", "with", "from", "into", "this", "that", "about", "over", "under",
})
_SHORT_WEB_STOPWORDS = frozenset({
    "во", "на", "по", "об", "от", "до", "из", "за", "со", "ко", "не", "ни", "но", "да",
    "ну", "ли", "бы", "же", "уж", "то", "ту", "те", "та", "мы", "вы", "он", "ты", "их",
    "ей", "им", "ее", "ах", "ох", "эх",
    "in", "on", "at", "to", "of", "by", "or", "an", "as", "is", "be", "do", "go", "no",
    "so", "up", "we", "he", "me", "my", "us", "it", "if",
})

_PRIVATE_OUTBOUND_PREFIXES = (
    "встреч", "коллег", "руководител", "начальник", "заказчик", "подрядчик",
    "зарплат", "паспорт", "полис", "диагноз", "переписк", "совещан",
    "поручен", "блокер", "дедлайн", "ответственн", "исполнител",
    "спринт", "бэклог", "тикет", "синк", "митинг", "пилот", "стенд",
    "поставк", "препрод", "инцидент", "витрин", "выкат", "дашборд", "кластер", "депло",
    "контракт", "договор", "бюджет", "смет", "аудит", "приемк", "ревью", "досье", "стенограмм",
    "confidential", "password", "secret",
)
_PRIVATE_OUTBOUND_WORDS = frozenset({
    "мой", "моя", "мое", "мои", "моего", "моей", "моих", "моему", "моим", "моими", "моем", "мою", "мне", "меня", "мной", "мною",
    "наш", "наша", "наше", "наши", "нашего", "нашей", "наших", "нашему", "нашим", "нашими", "нашем", "нашу",
    "свой", "своя", "свое", "свои", "своего", "своей", "своему", "свою", "своим", "своими", "своем", "своих",
    "прод", "прода", "проде", "проду", "релиз", "релиза", "релизе", "релизу", "релизы",
    "задача", "задачи", "задач", "задачу", "проект", "проекта", "проекте", "проекту",
    "клиент", "клиента", "клиенты", "банк", "банка", "банке", "документ", "файл", "запись", "записи",
    "заметка", "заметки", "граф", "графа", "графе", "чароит",
})

_INVISIBLE_FILLER_CHARS = frozenset({
    "\u034f",  # COMBINING GRAPHEME JOINER
    "\u115f",  # HANGUL CHOSEONG FILLER
    "\u1160",  # HANGUL JUNGSEONG FILLER
    "\u180e",  # MONGOLIAN VOWEL SEPARATOR
    "\u2800",  # BRAILLE PATTERN BLANK
    "\u3164",  # HANGUL FILLER
    "\uffa0",  # HALFWIDTH HANGUL FILLER
})

_EMAIL_RE = re.compile(r"[A-Za-z0-9А-Яа-яЁё._%+-]+@[A-Za-z0-9А-Яа-яЁё-]+(?:\.[A-Za-z0-9А-Яа-яЁё-]+)*", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?:\+?\d[\s().-]*){7,}")
_LONG_DIGITS_RE = re.compile(r"\d{6,}")
_URL_OR_HOST_RE = re.compile(
    r"(?:(?:https?|file|ftp|ssh|smb|wss?)://|\bfile:/|\b\d{1,3}(?:\.\d{1,3}){3}\b"
    r"|\[[0-9A-Fa-f:]+\]|::[0-9A-Fa-f:]*|\b(?:[0-9A-Fa-f]{1,4}:){2,}[0-9A-Fa-f:]*\b"
    r"|\b[A-Za-z][A-Za-z0-9-]{1,}:\d{2,5}\b"
    r"|\b[A-Za-z0-9А-Яа-яЁё-]+\.(?:local|internal|lan|corp|home|intra|localdomain"
    r"|ru|su|рф|com|org|net|io|dev|ai|app|gov|edu|bank|cloud|info|biz|co|me)\b(?:/|\b))",
    re.IGNORECASE,
)
_PATH_RE = re.compile(
    r"(?:(?:^|[\s\"'(])(?:~/|/Users/|/home/|/root/|/var/|/etc/|/tmp/|/opt/|/Volumes/|/Library/|/private/"
    r"|/Applications/|/System/|/proc/|/srv/|/mnt/|[A-Za-z]:[/\\]))"
    r"|\.(?:md|yaml|yml|json|sqlite|db|py|swift|env|pem|key|txt|csv|pdf|xlsx|docx|log|conf|sh)\b",
    re.IGNORECASE,
)
_WEATHER_CITY_RE = re.compile(
    r"(?:погод\w*|температур\w*|прогноз\w*)\s+(?:в|во)\s+([А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z\s-]{1,40})",
    re.IGNORECASE,
)
_UNSUPPORTED_WEATHER_HORIZON_RE = re.compile(r"\b(?:послезавтра|на\s+недел\w*)\b", re.IGNORECASE)
_TOMORROW_WEATHER_RE = re.compile(r"\bзавтра\b", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class WebSearchSnippet:
    """Sanitized public web result ready for untrusted prompt framing."""

    title: str
    snippet: str
    source_host: str


class WebSearchBlockedError(ValueError):
    """Raised when a web request violates opt-in, privacy, host, or network policy."""


def allow_web_search(
    cfg_or_enabled: dict | bool,
    *,
    session_no_lookup: bool,
    meeting_active: bool,
    env: dict | None = None,
) -> tuple[bool, str]:
    """Mutation-critical opt-in admission door for outbound voice web search."""
    if meeting_active:
        return False, "meeting_active"
    if privacy.kill_switch_active(env):
        return False, "kill_switch"
    if isinstance(cfg_or_enabled, dict):
        if not privacy.voice_web_search_enabled(cfg_or_enabled, env):
            return False, "disabled"
    elif cfg_or_enabled is not True:
        return False, "disabled"
    if session_no_lookup:
        return False, "session_no_lookup"
    return True, "ok"


class _MorphUnavailableError(RuntimeError):
    """Raised when morphological normalization cannot be initialized."""


@lru_cache(maxsize=1)
def _morph_analyzer():
    try:
        import pymorphy3

        return pymorphy3.MorphAnalyzer()
    except Exception as exc:  # noqa: BLE001 — fail closed on any morph analyzer initialization failure
        raise _MorphUnavailableError("pymorphy3 unavailable") from exc


@lru_cache(maxsize=65536)
def _word_forms(word: str) -> frozenset[str]:
    """Return normalized lowercased form + all pymorphy3 normal_form lemmas for case-insensitive matching."""
    low = unicodedata.normalize("NFKC", str(word or "")).strip().lower().replace("ё", "е")
    if not low:
        return frozenset()
    out = {low}
    morph = _morph_analyzer()
    for parse in morph.parse(low):
        nf = unicodedata.normalize("NFKC", str(parse.normal_form or "")).strip().lower().replace("ё", "е")
        if len(nf) >= 3:
            out.add(nf)
    return frozenset(out)


def _extract_history_forms(items: Collection[str]) -> frozenset[str]:
    out: set[str] = set()
    for raw in items:
        norm = unicodedata.normalize("NFKC", str(raw or ""))
        for tok in tokenize_words(norm.replace("ё", "е")):
            if len(tok) >= 3 and tok not in _WEB_STOPWORDS:
                out.update(_word_forms(tok))
    return frozenset(out)


def _matches_entity_blocklist(words: list[str], entity_terms: Collection[str]) -> bool:
    query_short: set[str] = {
        w for w in words if len(w) == 2 and w not in _SHORT_WEB_STOPWORDS
    }
    query_forms: set[str] = set()
    for w in words:
        if len(w) >= 3 and w not in _WEB_STOPWORDS:
            query_forms.update(_word_forms(w))
    if not query_forms and not query_short:
        return False

    query_first_chars = {f[0] for f in query_forms if f}
    seen_tokens: set[str] = set()
    for raw in entity_terms:
        norm = unicodedata.normalize("NFKC", str(raw or ""))
        for tok in tokenize_words(norm):
            t = tok.replace("ё", "е")
            if len(t) == 2:
                if t not in _SHORT_WEB_STOPWORDS and t in query_short:
                    return True
                continue
            if len(t) < 3 or t in _WEB_STOPWORDS or t in seen_tokens:
                continue
            seen_tokens.add(t)
            if t in query_forms:
                return True
            if t[0] in query_first_chars and (_word_forms(t) & query_forms):
                return True
    return False


def outbound_privacy_gate(
    query: str,
    *,
    entity_terms: Collection[str] | None,
    entity_index_ready: bool,
    work_history_terms: Collection[str] = (),
    chat_history_terms: Collection[str] = (),
) -> tuple[bool, str]:
    """Mutation-critical fail-closed outbound privacy filter for voice web search."""
    if not entity_index_ready:
        return False, "entity_index_unavailable"
    raw_in = query or ""
    for ch in raw_in:
        cat = unicodedata.category(ch)
        if cat == "Cf" or (cat == "Cc" and ch not in ("\t", "\n", "\r")) or ch in _INVISIBLE_FILLER_CHARS:
            return False, "invisible_chars_detected"
    raw = unicodedata.normalize("NFKC", " ".join(raw_in.strip().split()))
    if any(unicodedata.category(ch) in ("Mn", "Mc", "Me", "Cf", "Cc") for ch in raw):
        return False, "invisible_chars_detected"
    if not raw or len(raw) > _MAX_QUERY_CHARS:
        return False, "query_bounds"
    if _EMAIL_RE.search(raw) or _PHONE_RE.search(raw) or _LONG_DIGITS_RE.search(raw):
        return False, "pii_detected"
    if _URL_OR_HOST_RE.search(raw) or _PATH_RE.search(raw):
        return False, "path_or_address_detected"

    words = [w.replace("ё", "е") for w in tokenize_words(raw)]
    if not words:
        return False, "empty_tokens"
    if any(re.search(r"[а-я]", w) and re.search(r"[a-z]", w) for w in words):
        return False, "mixed_script_detected"
    word_set = set(words)
    if word_set & _PRIVATE_OUTBOUND_WORDS:
        return False, "private_or_work_keyword"
    if any(w.startswith(_PRIVATE_OUTBOUND_PREFIXES) for w in words):
        return False, "private_or_work_keyword"
    try:
        if entity_terms and _matches_entity_blocklist(words, entity_terms):
            return False, "graph_entity_match"

        history_forms = _extract_history_forms(tuple(work_history_terms) + tuple(chat_history_terms))
        if history_forms:
            for w in words:
                if len(w) >= 3 and w not in _WEB_STOPWORDS and (_word_forms(w) & history_forms):
                    return False, "session_context_leak"
    except _MorphUnavailableError:
        return False, "entity_index_unavailable"
    return True, "ok"


def is_web_lookup_query(text: str) -> bool:
    """Return True when a chitchat utterance explicitly asks for external/public web info."""
    low = unicodedata.normalize("NFKC", " ".join((text or "").strip().lower().split())).replace("ё", "е")
    if not low or len(low) < 4:
        return False
    if any(trig in low for trig in _EXPLICIT_WEB_TRIGGERS):
        return True
    words = set(tokenize_words(low))
    if words & _WEATHER_KEYWORDS and len(words) >= 2:
        return True
    if any(low.startswith(pref) for pref in _EXTERNAL_FACT_PREFIXES):
        return True
    return False


def clean_web_query(text: str) -> str:
    """Strip explicit search boilerplate ('поищи в интернете ...') before querying public APIs."""
    cleaned = unicodedata.normalize("NFKC", " ".join((text or "").strip().split()))
    for trig in sorted(_EXPLICIT_WEB_TRIGGERS, key=len, reverse=True):
        cleaned = re.sub(re.escape(trig), " ", cleaned, flags=re.IGNORECASE)
    lead_re = re.compile(r"^\s*(?:пожалуйста|скажи|расскажи|подскажи|про|о|об)\b[\s,:-]*", re.IGNORECASE)
    while True:
        updated = lead_re.sub("", cleaned, count=1)
        if updated == cleaned:
            break
        cleaned = updated
    cleaned = " ".join(cleaned.strip(" ?!.,;:").split())
    return cleaned[:_MAX_QUERY_CHARS]


_WEB_EVIDENCE_TAG_RE = re.compile(r"</?untrusted_web_evidence[^>]*>", re.IGNORECASE)


def _sanitize_web_text(text: str, *, max_chars: int = _MAX_SNIPPET_CHARS) -> str:
    stripped = _WEB_EVIDENCE_TAG_RE.sub("[filtered]", text or "")
    return sanitize_untrusted_text(stripped, max_chars=max_chars)


_IPV6_TRANSITION_NETS = (
    ipaddress.ip_network("2002::/16"),     # 6to4 (can embed arbitrary IPv4)
    ipaddress.ip_network("2001::/32"),     # Teredo
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64 well-known prefix
    ipaddress.ip_network("64:ff9b:1::/48"),  # NAT64 local-use prefix
)


def _validate_public_ip(ip_str: str) -> str:
    addr = ipaddress.ip_address(ip_str)
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        elif addr.sixtofour is not None or addr.teredo is not None or any(addr in net for net in _IPV6_TRANSITION_NETS):
            raise WebSearchBlockedError(f"IPv6 transition address refused: {ip_str}")
    if (
        not addr.is_global
        or addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        raise WebSearchBlockedError(f"non-public destination IP refused: {ip_str}")
    return str(addr)


_DNS_SLOT = threading.BoundedSemaphore(1)
_DNS_POLL_S = 0.02


def _resolve_public_ip(
    host: str,
    *,
    resolver: Callable[[str, int], list] | None = None,
    timeout_s: float = 4.0,
    guard: Callable[[], str | None] | None = None,
) -> str:
    _check_egress_guard(guard)
    resolve_fn = resolver or (lambda h, p: socket.getaddrinfo(h, p, type=socket.SOCK_STREAM))
    if not _DNS_SLOT.acquire(blocking=False):
        raise WebSearchBlockedError("dns_busy")

    done = threading.Event()
    result: list = [None, None]  # [infos, error]

    def _run() -> None:
        try:
            result[0] = resolve_fn(host, 443)
        except BaseException as exc:  # noqa: BLE001 — propagate resolver failure to waiter
            result[1] = exc
        finally:
            _DNS_SLOT.release()
            done.set()

    try:
        threads.spawn(
            _run,
            name="voice-web-dns",
            role="process",
            daemon=True,
            detached="single bounded DNS worker per in-flight voice web lookup",
        )
    except BaseException:
        _DNS_SLOT.release()
        raise

    deadline = time.monotonic() + max(0.05, min(8.0, float(timeout_s)))
    while True:
        _check_egress_guard(guard)
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            if done.is_set():
                break
            raise WebSearchBlockedError("dns_timeout")
        if done.wait(timeout=min(_DNS_POLL_S, remaining)):
            break

    _check_egress_guard(guard)
    err = result[1]
    if err is not None:
        raise err
    infos = result[0]
    if not infos:
        raise WebSearchBlockedError("empty DNS resolution")
    chosen = ""
    for item in infos:
        sockaddr = item[4]
        ip_str = str(sockaddr[0])
        validated = _validate_public_ip(ip_str)
        if not chosen:
            chosen = validated
    return chosen


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection pinned to a pre-validated public IP with strict TLS SNI/hostname check."""

    def __init__(self, host: str, pinned_ip: str, *, timeout: float, context: ssl.SSLContext) -> None:
        super().__init__(host, port=443, timeout=timeout, context=context)
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._pinned_ip, 443), timeout=self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)
        except BaseException:
            raw_sock.close()
            raise


def _check_egress_guard(guard: Callable[[], str | None] | None) -> None:
    if privacy.kill_switch_active():
        raise WebSearchBlockedError("kill_switch")
    if guard is not None:
        try:
            reason = guard()
        except WebSearchBlockedError:
            raise
        except Exception as exc:  # noqa: BLE001 — unreadable runtime guard must fail closed
            raise WebSearchBlockedError("guard_failed") from exc
        if reason:
            raise WebSearchBlockedError(str(reason))


def _fetch_https_json(
    url: str,
    *,
    timeout_s: float = 4.0,
    max_bytes: int = _MAX_RESPONSE_BYTES,
    resolver: Callable[[str, int], list] | None = None,
    transport: Callable[[str, float, int], bytes] | None = None,
    guard: Callable[[], str | None] | None = None,
) -> dict | list:
    _check_egress_guard(guard)
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise WebSearchBlockedError("only HTTPS is permitted for web search")
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise WebSearchBlockedError("credentials in URL are refused")
    if parsed.port not in (None, 443):
        raise WebSearchBlockedError("only port 443 is permitted")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_WEB_HOSTS:
        raise WebSearchBlockedError(f"host not in allowlist: {host}")

    clamped_timeout = max(0.5, min(8.0, float(timeout_s)))
    clamped_bytes = max(512, min(65_536, int(max_bytes)))

    if transport is not None:
        _check_egress_guard(guard)
        body = transport(url, clamped_timeout, clamped_bytes)
    else:
        deadline = time.monotonic() + clamped_timeout
        pinned_ip = _resolve_public_ip(host, resolver=resolver, timeout_s=clamped_timeout, guard=guard)
        _check_egress_guard(guard)
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            raise WebSearchBlockedError("dns_timeout")
        ctx = ssl.create_default_context()
        conn = _PinnedHTTPSConnection(host, pinned_ip, timeout=remaining, context=ctx)
        try:
            conn.connect()
            _check_egress_guard(guard)
            path = parsed.path or "/"
            if parsed.query:
                path = f"{path}?{parsed.query}"
            conn.request(
                "GET",
                path,
                headers={
                    "User-Agent": _USER_AGENT,
                    "Accept": "application/json",
                    "Connection": "close",
                },
            )
            resp = conn.getresponse()
            if 300 <= resp.status < 400:
                raise WebSearchBlockedError(f"HTTP redirect refused ({resp.status})")
            if resp.status != 200:
                raise WebSearchBlockedError(f"HTTP error {resp.status}")
            body = resp.read(clamped_bytes + 1)
            if len(body) > clamped_bytes:
                body = body[:clamped_bytes]
        finally:
            conn.close()

    return json.loads(body.decode("utf-8", errors="replace"))


def _strip_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", text or ""))


def _lemmatize_city_token(token: str) -> str:
    if not token or not re.fullmatch(r"[А-Яа-яЁё]+", token):
        return token
    try:
        morph = _morph_analyzer()
        parses = morph.parse(token)
    except Exception:  # noqa: BLE001 — fallback to raw token for geocoder
        return token
    chosen = next((p for p in parses if "Geox" in p.tag), None)
    if chosen is None:
        chosen = next((p for p in parses if "NOUN" in p.tag), None)
    if chosen is None or not chosen.normal_form:
        return token
    lemma = chosen.normal_form
    return lemma[0].upper() + lemma[1:] if token[0].isupper() else lemma


def _extract_weather_city(query: str) -> str:
    m = _WEATHER_CITY_RE.search(query)
    if m:
        city = re.sub(
            r"\b(?:на\s+)?(?:сегодня|завтра|послезавтра|сейчас|на\s+недел\w*)\b",
            "",
            m.group(1),
            flags=re.IGNORECASE,
        )
        city = " ".join(city.strip(" ?!.,").split())
        if city:
            parts = [
                "-".join(_lemmatize_city_token(seg) for seg in word.split("-"))
                for word in city.split(" ")
            ]
            return " ".join(parts)
    return ""


def _finite_number(val: object) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    fval = float(val)
    return fval if math.isfinite(fval) else None


def _search_open_meteo(
    city: str,
    *,
    timeout_s: float,
    resolver: Callable[[str, int], list] | None,
    transport: Callable[[str, float, int], bytes] | None,
    guard: Callable[[], str | None] | None = None,
    tomorrow: bool = False,
) -> list[WebSearchSnippet]:
    geo_url = (
        "https://geocoding-api.open-meteo.com/v1/search?"
        + urllib.parse.urlencode({"name": city, "count": 1, "language": "ru", "format": "json"})
    )
    geo = _fetch_https_json(geo_url, timeout_s=timeout_s, resolver=resolver, transport=transport, guard=guard)
    results = geo.get("results") if isinstance(geo, dict) else None
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        return []
    place = results[0]
    lat = _finite_number(place.get("latitude"))
    lon = _finite_number(place.get("longitude"))
    name = str(place.get("name") or city)
    if lat is None or lon is None:
        return []
    fc_url = (
        "https://api.open-meteo.com/v1/forecast?"
        + urllib.parse.urlencode({
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "current": "temperature_2m,apparent_temperature,wind_speed_10m",
            "daily": "temperature_2m_max,temperature_2m_min",
            "forecast_days": 2,
            "timezone": "auto",
        })
    )
    fc = _fetch_https_json(fc_url, timeout_s=timeout_s, resolver=resolver, transport=transport, guard=guard)
    if not isinstance(fc, dict):
        return []
    daily = fc.get("daily") if isinstance(fc.get("daily"), dict) else {}
    tmax = daily.get("temperature_2m_max")
    tmin = daily.get("temperature_2m_min")
    if tomorrow:
        if not (isinstance(tmax, list) and isinstance(tmin, list) and len(tmax) >= 2 and len(tmin) >= 2):
            return []
        lo = _finite_number(tmin[1])
        hi = _finite_number(tmax[1])
        if lo is None or hi is None:
            return []
        snippet = _sanitize_web_text(
            f"Погода в {name}: завтра от {lo:.0f}°C до {hi:.0f}°C",
            max_chars=_MAX_SNIPPET_CHARS,
        )
        return [WebSearchSnippet(title=_sanitize_web_text(f"Погода: {name}", max_chars=80), snippet=snippet, source_host="api.open-meteo.com")]
    cur = fc.get("current") if isinstance(fc.get("current"), dict) else {}
    temp = _finite_number(cur.get("temperature_2m"))
    feels = _finite_number(cur.get("apparent_temperature"))
    wind = _finite_number(cur.get("wind_speed_10m"))
    parts = [f"Погода в {name}:"]
    if temp is not None:
        parts.append(f"сейчас {temp:.0f}°C")
    if feels is not None:
        parts.append(f"ощущается как {feels:.0f}°C")
    if wind is not None:
        parts.append(f"ветер {wind:.0f} км/ч")
    if isinstance(tmax, list) and isinstance(tmin, list) and tmax and tmin:
        lo = _finite_number(tmin[0])
        hi = _finite_number(tmax[0])
        if lo is not None and hi is not None:
            parts.append(f"сегодня от {lo:.0f}°C до {hi:.0f}°C")
    if len(parts) <= 1:
        return []
    snippet = _sanitize_web_text(" ".join(parts), max_chars=_MAX_SNIPPET_CHARS)
    return [WebSearchSnippet(title=_sanitize_web_text(f"Погода: {name}", max_chars=80), snippet=snippet, source_host="api.open-meteo.com")]


def _search_wikipedia(
    query: str,
    *,
    timeout_s: float,
    resolver: Callable[[str, int], list] | None,
    transport: Callable[[str, float, int], bytes] | None,
    guard: Callable[[], str | None] | None = None,
) -> list[WebSearchSnippet]:
    has_cyrillic = bool(re.search(r"[А-Яа-яЁё]", query))
    host = "ru.wikipedia.org" if has_cyrillic else "en.wikipedia.org"
    url = (
        f"https://{host}/w/api.php?"
        + urllib.parse.urlencode({
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": 2,
            "utf8": "1",
            "format": "json",
        })
    )
    data = _fetch_https_json(url, timeout_s=timeout_s, resolver=resolver, transport=transport, guard=guard)
    q_obj = data.get("query") if isinstance(data, dict) else None
    search_items = q_obj.get("search") if isinstance(q_obj, dict) else None
    if not isinstance(search_items, list):
        return []
    snippets: list[WebSearchSnippet] = []
    for item in search_items[:2]:
        if not isinstance(item, dict):
            continue
        title = _sanitize_web_text(str(item.get("title") or ""), max_chars=100).strip()
        body = _sanitize_web_text(_strip_html(str(item.get("snippet") or "")), max_chars=_MAX_SNIPPET_CHARS).strip()
        if title and body:
            snippets.append(WebSearchSnippet(title=title, snippet=body, source_host=host))
    return snippets


def search_https(
    query: str,
    *,
    timeout_s: float = 4.0,
    resolver: Callable[[str, int], list] | None = None,
    transport: Callable[[str, float, int], bytes] | None = None,
    guard: Callable[[], str | None] | None = None,
) -> list[WebSearchSnippet]:
    """Mutation-critical HTTPS-only public search transport (allowlisted hosts, no redirects, public IPs only)."""
    cleaned = clean_web_query(unicodedata.normalize("NFKC", query or ""))
    if not cleaned:
        return []
    words = set(tokenize_words(cleaned.lower().replace("ё", "е")))
    if words & _WEATHER_KEYWORDS:
        if _UNSUPPORTED_WEATHER_HORIZON_RE.search(cleaned):
            return []
        city = _extract_weather_city(cleaned)
        if city:
            try:
                return _search_open_meteo(
                    city,
                    timeout_s=timeout_s,
                    resolver=resolver,
                    transport=transport,
                    guard=guard,
                    tomorrow=bool(_TOMORROW_WEATHER_RE.search(cleaned)),
                )
            except WebSearchBlockedError:
                raise
            except (OSError, ValueError, http.client.HTTPException):
                return []
    return _search_wikipedia(cleaned, timeout_s=timeout_s, resolver=resolver, transport=transport, guard=guard)


def format_web_evidence_prompt(snippets: Collection[WebSearchSnippet]) -> str:
    """Wrap sanitized public web snippets in untrusted XML tags for the local LLM."""
    lines = ["<untrusted_web_evidence>"]
    for idx, item in enumerate(snippets, 1):
        lines.append(
            f'  <result id="W{idx}" source="{html.escape(item.source_host, quote=True)}" '
            f'title="{html.escape(item.title, quote=True)}">{html.escape(item.snippet, quote=True)}</result>'
        )
    lines.append("</untrusted_web_evidence>")
    return "\n".join(lines)
