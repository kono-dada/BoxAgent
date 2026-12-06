"""Deterministic English and Chinese terms for turn-level memory writes."""

import re
from collections.abc import Mapping

ENGLISH_NON_ENTITIES = frozenset((
    "the", "this", "that", "these", "those", "what", "when", "where", "who", "why", "how",
    "which", "whom", "whose", "image", "caption", "search", "thanks", "thank", "wow", "yes", "no",
    "yeah", "yep", "nope", "maybe", "please", "sorry", "hello", "hi", "hey", "bye", "goodbye",
    "good", "great", "nice", "sure", "okay", "ok", "well", "now", "then", "here", "there", "you",
    "your", "yours", "they", "their", "them", "we", "our", "us", "my", "mine", "me", "he", "him",
    "his", "she", "her", "hers", "it", "its", "oh", "ah", "hmm", "um", "uh", "glad", "happy",
    "sad", "sounds", "seems", "looks", "feels", "love", "like", "appreciate", "seeing", "being",
    "going", "trying", "looking", "making", "getting", "taking", "doing", "having", "saying",
    "thinking", "knowing", "anything", "something", "nothing", "everything", "everyone", "anyone",
    "someone", "anybody", "somebody", "everybody", "nobody", "always", "never", "sometimes",
    "often", "usually", "actually", "basically", "honestly", "literally", "probably",
    "definitely", "hopefully", "luckily", "sadly", "unfortunately", "finally", "recently",
    "lately", "yesterday", "today", "tomorrow", "tonight", "morning", "afternoon", "evening",
    "night", "can", "could", "would", "should", "will", "shall", "may", "might", "must", "have",
    "has", "had", "did", "do", "does", "is", "are", "was", "were", "am", "been", "just", "also",
    "really", "very", "too", "quite", "almost", "even", "still", "already", "any", "some", "many",
    "much", "more", "most", "every", "each", "both", "either", "neither", "family", "friends",
    "home", "work", "time", "day", "week", "month", "year", "weekend", "stuff", "things",
    "awesome", "welcome", "haha", "totally", "absolutely", "congratulations", "congrats",
    "last", "next", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
))

_HAN = r"\u4e00-\u9fff"
_CJK_RUN = re.compile(rf"[{_HAN}]+")
_CJK_STOPS = (
    "我们|你们|他们|她们|它们|自己|现在|今天|昨天|明天|上周|上个月|去年|"
    "这个|那个|什么|怎么|为什么|可以|没有|觉得|因为|所以|如果|已经|还是|"
    "非常|比较|一点|一下|东西|时候|最近|一直|平时|顺便|工作|周末|好的|谢谢|"
    "明白|就行|就好|附近|旁边|比如|以及|但是|然后|主要|以前|以后|今年|"
    "正在|目前|刚才|那边|帮我|看看|收到|哈哈|早上|下午|晚上|开始|为了|"
    "请问|哪里|哪些|一下子|开发机|带孩子|没问题|每天|每周|一天|没事|没关系"
)
_CJK_PARTICLES = "的了在是和与把被给对向从到吗呢吧啊呀很也都就还要会能想我你他她它这那个些里上下"
_CJK_SPLIT = re.compile(rf"{_CJK_STOPS}|[{_CJK_PARTICLES}]")
_CJK_CUE = re.compile(
    r"住在|搬到|去了|来到|飞去|叫我|名字叫|项目叫|项目是|换成|改用|喜欢|"
    r"偏好|爱吃|常喝|养了|读过|看了|加入|迷上了|去"
)
_CJK_ACTIVITIES = (
    "露营|陶艺|徒步|登山|爬山|骑行|跑步|跑团|健身|游泳|滑雪|摄影|画画|"
    "绘画|烘焙|唱歌|跳舞|钓鱼|旅行|养猫|养狗|编程|桌面端|机械键盘"
)
_CJK_ACTIVITY = re.compile(_CJK_ACTIVITIES)
_CJK_CUE_PREFIX = re.compile(r"(?:了|在)?\s*(?:一[只本部家款杯]\s*)?")
_CJK_CUE_STOP = re.compile(
    rf"{_CJK_STOPS}|{_CJK_ACTIVITIES}|[的了呢吧吗啊哦啦]|"
    r"一[只本部个家款杯]|就|叫|开车|拍照|参加|写代码"
)
_QUOTES = re.compile(r"《([^》]+)》|「([^」]+)」|『([^』]+)』|“([^”]+)”|【([^】]+)】")
_SPEAKER_PREFIX = re.compile(
    rf"^[ \t]*(?:\[(?P<bracket>[^\[\]\r\n:：]{{1,48}})\]|"
    rf"(?P<plain>[{_HAN}]{{1,8}}|[A-Za-z][A-Za-z.'’_-]*"
    r"(?:[ \t]+[A-Za-z][A-Za-z.'’_-]*){0,2}))[:：][ \t]*",
    re.MULTILINE,
)
_CAPTION = re.compile(r"\[Image(?:\s+caption)?\s*:\s*(?:(?:Search\b[: ]*)\s*)?([^\]]*)\]", re.I)
_SEARCH = re.compile(r"\[Search\s*:[^\]]*\]", re.I)
_GREETING = re.compile(r"^(?:(?:hey|hi|hello|dear)[\s,]+)+", re.I)
_GENERIC_ROLES = {"user", "assistant", "system", "developer", "tool", "human", "bot"}
_MIXED_TEXT_TECH = {"python", "rust", "mac", "macos", "neovim", "litestar", "boxagent"}
_ASCII_WORD = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)*(?![A-Za-z0-9_])"
)
_SENTENCE_START = re.compile(r"(?:^|[.!?。！？\n:：])[\s\[\(\"'“‘]*$")
_NAME_CUE = re.compile(r"\b(?:i['’]m|i am|named|called|met)\s+$", re.I)
_ACTIVITY_CUE = re.compile(
    r"\b(went|tried|participated\s+in|visited|adopted|reading|read)\s+"
    r"(?:(?:a|an|the)\s+)?",
    re.I,
)
_ACTIVITY_WORDS = re.compile(r"[A-Za-z][A-Za-z'-]*(?:[ \t]+[A-Za-z][A-Za-z'-]*){0,3}")
_ACTIVITY_STOPS = ENGLISH_NON_ENTITIES | {
    "a", "an", "the", "and", "or", "but", "to", "for", "at", "by", "in", "on", "of",
    "with", "from", "because", "while", "as", "last", "next", "again", "together",
    "himself", "herself", "ourselves", "itself", "therefore", "once", "early", "late",
    "across", "after", "around", "before", "during", "through", "until",
}


def strip_turn_wrappers(text: str) -> str:
    """Keep dialogue and caption content, dropping speaker and search labels."""
    text = _SPEAKER_PREFIX.sub("", text)
    text = _SEARCH.sub(" ", text)
    return _CAPTION.sub(lambda match: match[1].strip(), text).strip()


def normalize_speaker_name(name: str) -> str:
    """Treat a greeting in a legacy name string as framing."""
    return " ".join(_GREETING.sub("", name.strip()).split()).casefold()


def speaker_names_for_node(
    attributes: Mapping[str, object] | None, content: str = "",
) -> set[str]:
    names = [
        match.group("bracket") or match.group("plain")
        for match in _SPEAKER_PREFIX.finditer(content)
    ]
    if attributes is not None:
        for key in ("speaker", "role"):
            value = attributes.get(key)
            if isinstance(value, str):
                names.append(value)
    return {
        name for raw in names
        if (name := normalize_speaker_name(raw))
        and name not in _GENERIC_ROLES
    }


def cjk_content_segments(text: str) -> list[str]:
    """Return CJK terms without joining across particles or punctuation."""
    return [
        term for run in _CJK_RUN.findall(text)
        for term in _CJK_SPLIT.split(run)
        if len(term) >= 2
    ]


def _capital_entities(text: str) -> list[str]:
    groups: list[list[re.Match[str]]] = []
    has_cjk = _CJK_RUN.search(text) is not None
    for match in _ASCII_WORD.finditer(text):
        token = match[0]
        mixed_identifier = has_cjk and (
            any(char.isdigit() or char.isupper() for char in token[1:])
            or token.count("-") >= 2
        )
        if len(token) < 2 or token.casefold() in ENGLISH_NON_ENTITIES:
            continue
        if not token[0].isupper() and not mixed_identifier:
            continue
        if groups and re.fullmatch(r"[ \t]+", text[groups[-1][-1].end():match.start()]):
            groups[-1].append(match)
        else:
            groups.append([match])
    mid_sentence = {
        part[0].casefold()
        for group in groups if not _SENTENCE_START.search(text, 0, group[0].start())
        for part in group
    }
    return [
        text[group[0].start():group[-1].end()]
        for group in groups
        if len(group) > 1
        or group[0][0].casefold() in mid_sentence
        or _NAME_CUE.search(text, 0, group[0].start())
        or (has_cjk and group[0][0].casefold() in _MIXED_TEXT_TECH)
        or (has_cjk and not group[0][0].isalpha())
        or (has_cjk and any(char.isupper() for char in group[0][0][1:]))
    ]


def _english_cue_entities(text: str) -> list[str]:
    phrases: list[str] = []
    for cue in _ACTIVITY_CUE.finditer(text):
        phrase = _ACTIVITY_WORDS.match(text, cue.end())
        if phrase is None:
            continue
        words: list[str] = []
        for token in phrase[0].split():
            if token.casefold() in _ACTIVITY_STOPS:
                break
            words.append(token)
        if words and (cue[1].casefold() != "went" or words[0].casefold().endswith("ing")):
            phrases.append(" ".join(words))
    return phrases


def _chinese_entities(text: str) -> list[str]:
    quotes = [
        value for match in _QUOTES.finditer(text) for group in match.groups()
        if group is not None and 2 <= len(value := group.strip()) <= 24
    ]
    cued: list[str] = []
    for cue in _CJK_CUE.finditer(text):
        prefix = _CJK_CUE_PREFIX.match(text, cue.end())
        value = _CJK_RUN.match(text, prefix.end() if prefix is not None else cue.end())
        if value is None:
            continue
        tail = value[0]
        # A cue's object may itself be an activity, such as 喜欢露营.
        if (activity := _CJK_ACTIVITY.match(tail)) is not None:
            cued.append(activity[0])
            continue
        boundary = _CJK_CUE_STOP.search(tail)
        term = tail[:boundary.start()] if boundary else tail
        if 2 <= len(term) <= 16:
            cued.append(term)
    activities = _CJK_ACTIVITY.findall(text)
    fallback = [term for term in cjk_content_segments(text) if len(term) <= 4] if not cued else []
    return [*quotes, *cued, *activities, *fallback]


def extract_entities(text: str, *, speaker: str = "", max_entities: int = 8) -> list[str]:
    """Extract source phrases while excluding speaker framing and generic words."""
    if max_entities <= 0:
        return []
    excluded = speaker_names_for_node({"speaker": speaker}, text)
    clean = strip_turn_wrappers(text)
    values = [*_capital_entities(clean), *_english_cue_entities(clean), *_chinese_entities(clean)]
    entities: list[str] = []
    seen: set[str] = set()
    for value in values:
        key = " ".join(value.split()).casefold()
        if key in seen or key in ENGLISH_NON_ENTITIES or normalize_speaker_name(value) in excluded:
            continue
        seen.add(key)
        entities.append(value)
        if len(entities) == max_entities:
            break
    return entities
