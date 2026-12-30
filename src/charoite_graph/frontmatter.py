"""Шапка заметки Obsidian (YAML между `---`) — один разбор на весь конвейер.

До 29.08 у конвейера и у поиска узлов было два самописных регекс-парсера
`aliases:` — один видел блок-списки и не видел кавычки с запятыми, второй
наоборот; `aliases: ["Иванов, Иван"]` рождал фантомный псевдоним «Иван» и
уводил чужие записи в узел (Critical всех трёх голов, круг-1 по #451).
Здесь YAML читает `yaml.safe_load`; шапка обязана закрываться `---`.
"""
from __future__ import annotations

import dataclasses
import functools
import json
import re
import sys

import yaml

_MAX_HEAD = 20_000   # шапка длиннее — не шапка

# Поля-списки узла, которые едут с ним при любом переносе (слияние графов,
# дубль tier3): `aliases:` — псевдонимы, `auto_aliases:` — след склейки машины
# (№286: имя в следе без псевдонима = человек снял, машина не переклеивает).
# Переносчик, взявший одно поле и забывший другое, молча снимал вето (DS I2,
# круг 1 по #576) — поэтому перечень один, и переносит его carry_list_fields.
AUTO_ALIASES = "auto_aliases"
NODE_LIST_FIELDS = ("aliases", AUTO_ALIASES)
_CLOSER_RE = re.compile(r"\r?\n---[ \t]*(?:\r?\n|$)")   # ровно `---` (и CRLF), не `----`


def split(text: str) -> tuple[str | None, str]:
    """(YAML шапки без разделителей, тело) либо (None, text) — без закрывающего
    `---` шапки нет: иначе `aliases:` из тела читались бы как поле."""
    if not text.startswith("---"):
        return None, text
    m = _CLOSER_RE.search(text, 3, _MAX_HEAD)
    if m is None:
        return None, text
    return text[3:m.start()], text[m.end():]


def parse(text: str, where: str = "") -> dict:
    """Шапка как dict; YAML-ошибка — {} и строка в stderr (не молча: DS r2 #451)."""
    fm, _ = split(text)
    if fm is None:
        return {}
    try:
        data = yaml.safe_load(fm)
    except yaml.YAMLError as e:
        print(f"frontmatter: шапка не разобрана{f' ({where})' if where else ''}: "
              f"{str(e).splitlines()[0][:120]}", file=sys.stderr, flush=True)
        return {}
    return data if isinstance(data, dict) else {}


@functools.lru_cache(maxsize=None)
def _list_res(key: str) -> tuple[re.Pattern, re.Pattern, re.Pattern]:
    """Три формы поля-списка `key:` для шапки, которую YAML не разобрал: поток
    `[...]` (до последней `]` строки: `]` в кавычках не рвёт), блок «- имя» с
    отступом и без, одиночная строка (не пробел после двоеточия: иначе `[ \\t]*`
    отступал и ловил поток). Ключ — параметр: тем же разбором читается след
    машины `auto_aliases:` (№286), не второй копией регэкспов."""
    k = re.escape(key)
    return (re.compile(rf"^{k}:[ \t]*\[(.*)\][ \t]*$", re.M),
            re.compile(rf"^{k}:[ \t]*\r?\n((?:[ \t]*-[^\n]*\n?)+)", re.M),
            re.compile(rf"^{k}:[ \t]*([^\[\s][^\n]*)$", re.M))


def _is_literal(x) -> bool:
    """Число, булево, дата — то, что YAML «понимает» вместо строки."""
    return isinstance(x, (int, float, bool)) or type(x).__name__ in ("date", "datetime")


def yaml_str(value: str) -> str:
    """Строка для шапки: JSON-кавычки (= YAML-поток) плюс экранирование
    U+0085/U+2028/U+2029, которые JSON не трогает, а YAML читает как перевод
    строки (GLM r2, luna r3)."""
    return re.sub(r"[\x85\u2028\u2029]", lambda m: "\\u%04x" % ord(m.group()),
                  json.dumps(value, ensure_ascii=False))


def _list_fallback(fm: str, key: str) -> list:
    """Поле-список `key:` из шапки, которую YAML не разобрал (незакавыченное
    двоеточие в соседнем поле и т. п.): узел не должен терять псевдонимы
    из-за чужой строки (DS r2 #451). Запятая в кавычках — часть имени."""
    inline_re, block_re, scalar_re = _list_res(key)
    m = inline_re.search(fm)
    if m:
        return [x.strip().strip("\"'") for x in re.findall(r'"[^"]*"|\'[^\']*\'|[^,]+', m.group(1))]
    m = block_re.search(fm)
    if m:
        return [ln.strip().lstrip("-").strip().strip("\"'") for ln in m.group(1).splitlines()]
    m = scalar_re.search(fm)
    return [m.group(1).strip().strip("\"'")] if m else []


def _unwrap_wikilink(item) -> str | None:
    """Unwrap PyYAML's nested-list representation `[['Target']]` of unquoted `[[Target]]`."""
    if (isinstance(item, list) and len(item) == 1
            and isinstance(item[0], list) and len(item[0]) == 1
            and isinstance(item[0][0], str)):
        target = item[0][0].strip()
        if target:
            return f"[[{target}]]"
    return None


def _coerce_list_items(fm: str, key: str, data: dict) -> list[str]:
    """Normalize a YAML field into a deduplicated list of strings, unwrapping `[[wikilink]]`."""
    raw = data.get(key) if data else _list_fallback(fm, key)
    unwrapped_scalar = _unwrap_wikilink(raw)
    if unwrapped_scalar is not None:
        raw = [unwrapped_scalar]
    elif isinstance(raw, str):
        raw = [raw]
    if raw is None or isinstance(raw, dict):
        return []
    if not isinstance(raw, list):
        raw = [raw]
    if any(_is_literal(x) for x in raw):
        fb = [a for a in _list_fallback(fm, key) if a not in ("null", "~")]
        raw = fb if fb else [str(x) for x in raw if isinstance(x, str) or _is_literal(x)]
    else:
        coerced: list[str] = []
        for x in raw:
            if isinstance(x, str):
                coerced.append(x)
            else:
                wl = _unwrap_wikilink(x)
                if wl is not None:
                    coerced.append(wl)
        raw = coerced
    out: list[str] = []
    for item in raw:
        if item is None or isinstance(item, (dict, list)):
            continue
        s = str(item).strip()
        if s and s not in out:
            out.append(s)
    return out


@dataclasses.dataclass(frozen=True)
class ParsedFrontmatter:
    """Single-pass parsed frontmatter to avoid repeated YAML parsing per document."""
    raw_fm: str | None
    body: str
    data: dict
    _text: str = ""

    def list_field(self, key: str) -> list[str]:
        if self.raw_fm is None:
            return []
        return _coerce_list_items(self.raw_fm, key, self.data)

    def scalar_field(self, key: str) -> str:
        if self.raw_fm is None:
            return ""
        if self.data:
            if key not in self.data:
                return ""
            val = self.data.get(key)
            if val is None or isinstance(val, dict):
                return ""
            wl = _unwrap_wikilink(val)
            if wl is not None:
                return wl
            if isinstance(val, list):
                return ""
            if isinstance(val, str):
                return val.strip()
            if hasattr(val, "isoformat"):
                return str(val.isoformat())
            return str(val).strip()
        return scalar_field(self._text, key)


def parse_once(text: str, where: str = "") -> ParsedFrontmatter:
    """Split and parse YAML frontmatter exactly once per document (BOM-safe)."""
    clean = (text or "").removeprefix(_BOM)
    fm, body = split(clean)
    if fm is None:
        return ParsedFrontmatter(raw_fm=None, body=body, data={}, _text=clean)
    try:
        loaded = yaml.safe_load(fm)
    except yaml.YAMLError as e:
        print(f"frontmatter: шапка не разобрана{f' ({where})' if where else ''}: "
              f"{str(e).splitlines()[0][:120]}", file=sys.stderr, flush=True)
        loaded = {}
    data = loaded if isinstance(loaded, dict) else {}
    return ParsedFrontmatter(raw_fm=fm, body=body, data=data, _text=clean)


def list_field(text: str, key: str, where: str = "") -> list[str]:
    """Поле-список шапки (`aliases:`, `auto_aliases:`): список, блок или
    одиночная строка; пустые и дубли — вон. BOM перед шапкой не прячет поле: его
    видит `has_field`, и состав досье выходил бы пустым (n843-out1 Sonnet I1)."""
    text = (text or "").removeprefix(_BOM)
    fm, _ = split(text)
    if fm is None:
        return []
    data = parse(text, where)
    return _coerce_list_items(fm, key, data)


def aliases(text: str, where: str = "") -> list[str]:
    """Псевдонимы узла — поле `aliases:`."""
    return list_field(text, "aliases", where)


def _node_end(node) -> int:
    """Конец ПОСЛЕДНЕГО скаляра узла: у блочного списка end_mark стоит уже на
    следующем ключе, и по нему срезалось бы соседнее поле."""
    if isinstance(node, (yaml.SequenceNode, yaml.MappingNode)) and node.value \
            and not getattr(node, "flow_style", False):     # поток `[...]` кончается на `]`
        last = node.value[-1]
        if isinstance(node, yaml.MappingNode):
            last = last[1]
        return _node_end(last)
    return node.end_mark.index


def _field_span(fm: str, key: str) -> tuple[int, int] | None:
    """Границы поля `key:` в шапке вместе со значением — по позициям узлов
    самого YAML (`yaml.compose`, start/end_mark), а не рукописным сканером:
    три заплатки на сканер за два круга #451 (кавычки в элементе, апостроф,
    экранирование) закрывали по одному расхождению с грамматикой (GLM r3).
    Шапка не разобралась — поле считается своей строкой плюс строками
    блока «- имя» под ней."""
    try:
        node = yaml.compose(fm)
    except yaml.YAMLError:
        node = None
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            if getattr(k, "value", None) == key:
                end = max(_node_end(v), k.end_mark.index)
                nl = fm.find("\n", end)
                return k.start_mark.index, (len(fm) if nl == -1 else nl + 1)
        return None
    m = re.search(rf"(?m)^{re.escape(key)}:[^\n]*\n?(?:[ \t]*-[^\n]*\n?)*", fm)
    return (m.start(), m.end()) if m else None


def with_list_field(text: str, key: str, names: list[str]) -> str:
    """Дописать имена в поле-список `key:` шапки (шапки нет — завести); порядок
    прежних сохраняется, дубли не плодятся. Список пишется YAML-потоком в
    кавычках — запятая внутри имени остаётся именем."""
    current = list_field(text, key)
    merged = current + [n.strip() for n in names
                        if n and n.strip() and n.strip() not in current]
    merged = list(dict.fromkeys(merged))
    if merged == current:
        return text
    return _put_line(text, key, f"{key}: [" + ", ".join(yaml_str(m) for m in merged) + "]")


def has_field(text: str, key: str) -> bool:
    """Поле `key:` в шапке есть (пустое `[]` — тоже есть): отличает «состав не
    записан» от «состав пуст» (n843-in3 I3)."""
    fm, _ = split((text or "").removeprefix(_BOM))
    return fm is not None and _field_span(fm, key) is not None


def set_list_field(text: str, key: str, names: list[str]) -> str:
    """Поле-список `key:` заменить ровно этими именами (порядок и дубли — как
    у `with_list_field`); `with_list_field` только дописывает (n843-in3 M2)."""
    clean = list(dict.fromkeys(n.strip() for n in names if n and n.strip()))
    return _put_line(text, key, f"{key}: [" + ", ".join(yaml_str(m) for m in clean) + "]")


_BOM = "\ufeff"


def _put_line(text: str, key: str, line: str) -> str:
    """Поле `key:` шапки заменить строкой `line` (нет поля — дописать, нет
    шапки — завести): замена по позициям YAML, без второго экземпляра поля.
    BOM перед шапкой остаётся на месте, второй шапки над ним не будет (выход
    n841-out1 DS I1)."""
    if text.startswith(_BOM):
        return _BOM + _put_line(text[1:], key, line)
    fm, body = split(text)
    if fm is None:
        if text.startswith("---"):
            return text     # незакрытая шапка: новую поверх не заводим (DS r2)
        return f"---\n{line}\n---\n{text}"
    nl = "\r\n" if "\r\n" in fm else "\n"          # окончания строк — как в файле (DS r3)
    span = _field_span(fm, key)
    if span:
        fm2 = fm[:span[0]] + line + nl + fm[span[1]:]
    else:
        fm2 = fm.rstrip("\r\n") + nl + line + nl
    if not fm2.startswith(nl):
        fm2 = nl + fm2.lstrip("\r\n")
    if not fm2.endswith(nl):
        fm2 = fm2.rstrip("\r\n") + nl
    return "---" + fm2 + "---" + nl + body


def scalar_field(text: str, key: str) -> str:
    """Скалярное поле шапки как записано (`""` — поля нет). Значение берётся
    из текста строки, а не из YAML: `2026-10-18` YAML прочёл бы датой, а
    шапка с чужим незакавыченным двоеточием не разобралась бы вовсе (вход
    n841-in1 DS C1). Значение строкой ниже ключа тоже читается (выход out1
    Haiku M1), BOM перед шапкой не мешает (DS I1)."""
    fm, _ = split((text or "").removeprefix(_BOM))
    span = _field_span(fm, key) if fm is not None else None
    if not span:
        return ""
    raw = fm[span[0]:span[1]].split(":", 1)[1].strip().split("\n", 1)[0].strip()
    # A trailing comment is outside the scalar. Use the existing YAML marks,
    # without constructing values (dates must retain their literal spelling).
    scalar_head = fm
    try:
        node = yaml.compose(scalar_head)
    except yaml.YAMLError:
        # A malformed neighboring field must not turn a revision comment into
        # part of its value. Reuse YAML marks on this field and its indented
        # continuation; an invalid scalar still retains the old raw fallback.
        scalar_head = re.match(r"[^\n]*(?:\n[ \t]+[^\n]*)*", fm[span[0]:])[0]
        try:
            node = yaml.compose(scalar_head)
        except yaml.YAMLError:
            node = None
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            if getattr(k, "value", None) == key and isinstance(v, yaml.ScalarNode):
                if v.style not in ("|", ">"):
                    raw = scalar_head[v.start_mark.index:v.end_mark.index].strip()
                break
    if raw.startswith('"'):
        try:
            return str(json.loads(raw))
        except ValueError:
            pass
    return raw.strip("\"'")


def with_field(text: str, key: str, value: str) -> str:
    """Скалярное поле шапки: заменить или дописать одной строкой."""
    return _put_line(text, key, f"{key}: {yaml_str(value)}")


def with_scalar_preserving(text: str, key: str, value: str) -> str:
    """Replace only a scalar (or insert one field), preserving every other byte."""
    bom = _BOM if text.startswith(_BOM) else ""
    fm, _ = split(text[len(bom):])
    if fm is None:
        raise ValueError("шапка не закрыта")
    try:
        node = yaml.compose(fm)
    except yaml.YAMLError as e:
        raise ValueError("шапка не поддерживает точную замену поля") from e
    if not isinstance(node, yaml.MappingNode):
        raise ValueError("шапка не является отображением")
    matches = [v for k, v in node.value if getattr(k, "value", None) == key]
    if len(matches) > 1 or (matches and (not isinstance(matches[0], yaml.ScalarNode)
                                       or matches[0].style in ("|", ">"))):
        raise ValueError("поле не является единственным скаляром")
    base = len(bom) + 3
    if matches:
        scalar = matches[0]
        start, end = base + scalar.start_mark.index, base + scalar.end_mark.index
        gap = " " if start == end and text[start - 1:start] == ":" else ""
        return text[:start] + gap + yaml_str(value) + text[end:]
    nl = "\r\n" if "\r\n" in fm else "\n"
    at = base + len(fm)
    return text[:at] + nl + f"{key}: {yaml_str(value)}" + text[at:]


def without_field(text: str, key: str) -> str:
    """Убрать поле `key:` из шапки вместе со значением (границы — `_field_span`);
    поля или шапки нет — текст как был. BOM остаётся на месте."""
    bom = _BOM if text.startswith(_BOM) else ""
    fm, body = split(text[len(bom):])
    span = _field_span(fm, key) if fm is not None else None
    if not span:
        return text
    nl = "\r\n" if "\r\n" in fm else "\n"
    fm2 = fm
    while span:     # каждое вхождение: второе `ревизия:` держало бы тему (out4 DS M1)
        fm2 = fm2[:span[0]] + fm2[span[1]:]
        span = _field_span(fm2, key)
    if not fm2.startswith(nl):
        fm2 = nl + fm2.lstrip("\r\n")
    if not fm2.endswith(nl):
        fm2 = fm2.rstrip("\r\n") + nl
    return bom + "---" + fm2 + "---" + nl + body


def with_aliases(text: str, names: list[str]) -> str:
    """Дописать псевдонимы (`aliases:`) в шапку."""
    return with_list_field(text, "aliases", names)


def carry_list_fields(src_text: str, dst_text: str, extra_aliases: list[str] | tuple[str, ...] = ()) -> str:
    """Перенести поля-списки узла (NODE_LIST_FIELDS) из шапки `src_text` в шапку
    `dst_text`; `extra_aliases` — имена, которые едут в `aliases:` сверх шапки
    источника (имя самого дубля). Единственный переносчик: инструмент, который
    решает сам, какие поля брать, теряет след машины (№286, DS I2 по #576)."""
    for key in NODE_LIST_FIELDS:
        names = list(extra_aliases) if key == "aliases" else []
        names += [n for n in list_field(src_text, key) if n not in names]
        if names:
            dst_text = with_list_field(dst_text, key, names)
    return dst_text
