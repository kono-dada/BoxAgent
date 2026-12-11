"""Typed LOL observations and event policy, independent of HTTP and voice."""

import json
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class LolEvent:
    event_id: int
    name: str
    at: float
    killer: str = ""
    victim: str = ""
    result: str = ""
    raw_killer: str = ""
    raw_victim: str = ""
    multikill_count: int | None = None
    victim_champion: str = ""
    killer_team: str = ""
    objective: str = ""
    stolen: bool = False


@dataclass(frozen=True)
class LolSnapshot:
    game_time: float
    player: str
    champion: str
    health: float | None
    max_health: float | None
    gold: float | None
    kills: int | None
    deaths: int | None
    assists: int | None
    events: tuple[LolEvent, ...]
    team: str = ""

    def facts(self) -> dict[str, str | float | int | None]:
        return {"source": "LOL 本地公开接口", "time": round(self.game_time, 1),
            "champion": self.champion or None, "health": self.health,
            "max_health": self.max_health, "gold": self.gold,
            "kills": self.kills, "deaths": self.deaths, "assists": self.assists}

    def reference(self) -> str:
        """Compact selected facts, excluding account identities and event history."""
        return json.dumps(self.facts(), ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class LolRead:
    status: Literal["ready", "unavailable", "invalid"]
    snapshot: LolSnapshot | None = None


@dataclass(frozen=True)
class LolMoment:
    name: str
    priority: int
    line: str
    highlight: bool = False


_MULTIKILL_LABELS = {2: "双杀", 3: "三杀", 4: "四杀", 5: "五杀"}
_OBJECTIVES = {"DragonKill": "小龙", "HeraldKill": "峡谷先锋", "BaronKill": "大龙"}
_STRUCTURES = {"TurretKilled": "防御塔", "InhibKilled": "高地水晶"}
_TEAMS = {"ORDER", "CHAOS"}


class LolCompanionPolicy:
    """Consume observed events once; never queue stale commentary behind speech."""

    def __init__(self) -> None:
        self.previous: LolSnapshot | None = None
        self.cursor = -1
        self.last_spoken = float("-inf")
        self.spoken: dict[str, float] = {}
        self.last_lines: dict[str, str] = {}
        self.ended = False

    def _moment(self, name: str, priority: int, *lines: str,
                highlight: bool = False) -> LolMoment:
        previous = self.last_lines.get(name)
        if previous is not None and previous in lines:
            line = lines[(lines.index(previous) + 1) % len(lines)]
        else:
            line = lines[0]
        return LolMoment(name, priority, line, highlight)

    def _event_moment(self, event: LolEvent, snapshot: LolSnapshot) -> LolMoment | None:
        if event.name == "GameEnd":
            self.ended = True
            outcomes = {"Win": "赢啦！这局打完了，辛苦啦。", "Lose": "这局输了，先缓一下。"}
            return LolMoment("对局结束", 115, outcomes.get(event.result, "这局打完了，辛苦啦。"))
        if event.name == "ChampionKill" and snapshot.player:
            if event.victim == snapshot.player:
                return self._moment(
                    "本人阵亡", 90, "这次倒了，没事，等复活再来。", "先喘口气，复活再继续。"
                )
            if event.killer == snapshot.player:
                specific = (f"漂亮，{event.victim_champion}被你拿下了。"
                            if event.victim_champion else "漂亮，这个人头拿下了。")
                return self._moment(
                    "本人击杀", 80, specific, "这个收得利落！", "又拿下一个，打得好。"
                )
        if event.name == "Multikill" and snapshot.player and event.killer == snapshot.player:
            count = event.multikill_count or 0
            if label := _MULTIKILL_LABELS.get(count):
                return self._moment(label, {2: 85, 3: 102, 4: 110, 5: 120}[count],
                                    f"{label}！这波打得漂亮！", f"好一个{label}！",
                                    highlight=count >= 3)
        known_side = snapshot.team in _TEAMS and event.killer_team in _TEAMS
        same_team = snapshot.team == event.killer_team
        if event.name == "Ace" and known_side:
            if same_team:
                return LolMoment("团灭对手", 95, "对面团灭了，这波打得漂亮！")
            return LolMoment("我方被团灭", 95, "这波我们团灭了，先等队友复活。")
        if monster := _OBJECTIVES.get(event.name):
            if event.name == "DragonKill" and event.objective.casefold() == "elder":
                monster = "远古龙"
            if known_side:
                side = "我们" if same_team else "对面"
                verb = "抢到" if event.stolen else "拿下"
                line = f"{side}{verb}{monster}了。"
            else:
                line = f"{monster}被击杀了。"
            priority = 76 if monster in {"大龙", "远古龙"} else 45
            return LolMoment(f"{monster}被击杀", 92 if event.stolen else priority, line)
        if structure := _STRUCTURES.get(event.name):
            side = ("对面的" if same_team else "我方的") if known_side else ""
            return LolMoment(f"{structure}被摧毁", 40, f"{side}{structure}被摧毁了。")
        return None

    def observe(self, snapshot: LolSnapshot, now: float) -> LolMoment | None:
        previous = self.previous
        new_game = previous is None or snapshot.game_time < previous.game_time - 5
        if new_game:
            self.cursor = max((e.event_id for e in snapshot.events), default=-1)
            self.spoken.clear()
            self.last_lines.clear()
            self.last_spoken = float("-inf")
            self.ended = False
        self.previous = snapshot
        candidates: list[LolMoment] = []
        if new_game:
            candidates.append(LolMoment("进入对局", 20, "这局我陪你打，有事喊我。"))
        else:
            for event in snapshot.events:
                if event.event_id <= self.cursor:
                    continue
                self.cursor = max(self.cursor, event.event_id)
                if not 0 <= snapshot.game_time - event.at <= 10:
                    continue
                if moment := self._event_moment(event, snapshot):
                    candidates.append(moment)
        if not self.ended and snapshot.health is not None and snapshot.max_health:
            low = 0 < snapshot.health / snapshot.max_health <= .25
            was_low = bool(previous and previous.health is not None and previous.max_health
                           and 0 < previous.health / previous.max_health <= .25)
            if low and not was_low:
                candidates.append(LolMoment("低血量", 70, "血量有点低了，留意一下。"))
        eligible = [m for m in candidates if m.highlight or (
            now - self.spoken.get(m.name, float("-inf")) >= (90 if m.name == "低血量" else 45)
            and (now - self.last_spoken >= 20 or m.name in {"本人阵亡", "对局结束"})
        )]
        return max(eligible, key=lambda m: m.priority, default=None)

    def delivered(self, moment: LolMoment, now: float) -> None:
        self.last_spoken = now
        self.spoken[moment.name] = now
        self.last_lines[moment.name] = moment.line
