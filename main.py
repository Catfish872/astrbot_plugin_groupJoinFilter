# -*- coding: utf-8 -*-
"""AstrBot 群入群等级过滤插件。

基于 NapCat/aiocqhttp 的 OneBot 能力获取 QQ 等级，并按配置执行拉黑、踢出、禁言或上报。
"""

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools, register


PLUGIN_NAME = "astrbot_plugin_groupJoinFilter"
PLUGIN_DISPLAY_NAME = "群入群等级过滤"
DEFAULT_MUTE_SECONDS_MAX = 30 * 24 * 60 * 60
ZERO_LEVEL_POLICIES = {"ignore", "report_only", "watch_mute", "kick", "blacklist_kick"}


@dataclass
class LevelInfo:
    user_id: str
    level: Optional[int]
    source: str
    raw: Dict[str, Any]


@register(
    PLUGIN_NAME,
    "天各一方",
    "基于 NapCat/aiocqhttp 的 QQ 等级入群过滤、黑白名单与自动处置插件。",
    "1.0.0",
    "https://github.com/Catfish872/astrbot_plugin_groupJoinFilter",
)
class GroupJoinFilter(Star):
    def __init__(self, context: Context, config: AstrBotConfig = None):
        super().__init__(context)
        self.context = context
        self.config = config or {}
        self.settings = self._load_settings(self.config)

        self.data_dir = Path(StarTools.get_data_dir()) / PLUGIN_NAME
        self.blacklist_path = self.data_dir / "blacklist.json"
        self.whitelist_path = self.data_dir / "whitelist.json"
        self.zero_level_watchlist_path = self.data_dir / "zero_level_watchlist.json"
        self.actions_path = self.data_dir / "actions.jsonl"

        self.blacklist: Dict[str, Dict[str, Any]] = {}
        self.whitelist: Dict[str, Dict[str, Any]] = {}
        self.zero_level_watchlist: Dict[str, Dict[str, Any]] = {}
        self.level_cache: Dict[str, Tuple[float, LevelInfo]] = {}
        self.recent_events: Dict[str, float] = {}
        self.last_aiocqhttp_event: Optional[AstrMessageEvent] = None
        self.zero_level_watch_task: Optional[asyncio.Task] = None

    async def initialize(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.blacklist = self._load_json_map(self.blacklist_path)
        self.whitelist = self._load_json_map(self.whitelist_path)
        self.zero_level_watchlist = self._load_json_map(self.zero_level_watchlist_path)
        self.zero_level_watch_task = asyncio.create_task(self._zero_level_watch_loop())
        logger.info(
            f"[{PLUGIN_NAME}] 已启动：黑名单 {len(self.blacklist)} 人，白名单 {len(self.whitelist)} 人，0级观察 {len(self.zero_level_watchlist)} 人。"
        )

    async def terminate(self):
        if self.zero_level_watch_task:
            self.zero_level_watch_task.cancel()
            try:
                await self.zero_level_watch_task
            except asyncio.CancelledError:
                pass
        self._save_json_map(self.blacklist_path, self.blacklist)
        self._save_json_map(self.whitelist_path, self.whitelist)
        self._save_json_map(self.zero_level_watchlist_path, self.zero_level_watchlist)

    # ------------------------------------------------------------------
    # 配置与持久化
    # ------------------------------------------------------------------
    def _load_settings(self, config: Any) -> Dict[str, Any]:
        def get(key: str, default: Any) -> Any:
            try:
                return config.get(key, default)
            except Exception:
                return default

        zero_level_policy = str(
            get("zero_level_policy", get("unknown_level_policy", "watch_mute"))
        ).strip().lower()
        if zero_level_policy == "mute":
            zero_level_policy = "watch_mute"
        if zero_level_policy not in ZERO_LEVEL_POLICIES:
            zero_level_policy = "watch_mute"

        blacklist_threshold = self._safe_int(get("blacklist_level_threshold", 3), 3)
        kick_threshold = self._safe_int(get("kick_level_threshold", 5), 5)
        mute_threshold = self._safe_int(get("mute_level_threshold", 10), 10)

        return {
            "enabled": self._safe_bool(get("enabled", True), True),
            "enable_request_check": self._safe_bool(get("enable_request_check", True), True),
            "enable_increase_check": self._safe_bool(get("enable_increase_check", True), True),
            "blacklist_level_threshold": max(0, blacklist_threshold),
            "kick_level_threshold": max(0, kick_threshold),
            "mute_level_threshold": max(0, mute_threshold),
            "mute_days": max(1, self._safe_int(get("mute_days", 10), 10)),
            "zero_level_policy": zero_level_policy,
            "zero_level_mute_days": max(
                1,
                self._safe_int(
                    get("zero_level_mute_days", get("unknown_level_mute_days", 1)), 1
                ),
            ),
            "zero_level_pass_level": max(
                1, self._safe_int(get("zero_level_pass_level", 5), 5)
            ),
            "zero_level_initial_check_seconds": max(
                10, self._safe_int(get("zero_level_initial_check_seconds", 60), 60)
            ),
            "zero_level_max_check_seconds": max(
                60, self._safe_int(get("zero_level_max_check_seconds", 7200), 7200)
            ),
            "zero_level_watch_seconds": max(
                60, self._safe_int(get("zero_level_watch_seconds", 86400), 86400)
            ),
            "zero_level_loop_interval_seconds": max(
                5, self._safe_int(get("zero_level_loop_interval_seconds", 30), 30)
            ),
            "reject_add_request_when_kick": self._safe_bool(
                get("reject_add_request_when_kick", True), True
            ),
            "auto_blacklist_below_threshold": self._safe_bool(
                get("auto_blacklist_below_threshold", True), True
            ),
            "notify_on_mute": self._safe_bool(get("notify_on_mute", True), True),
            "notify_on_zero_level": self._safe_bool(
                get("notify_on_zero_level", get("notify_on_unknown_level", True)), True
            ),
            "notify_on_kick": self._safe_bool(get("notify_on_kick", True), True),
            "level_cache_seconds": max(
                0, self._safe_int(get("level_cache_seconds", 600), 600)
            ),
            "duplicate_event_seconds": max(
                1, self._safe_int(get("duplicate_event_seconds", 10), 10)
            ),
            "mute_notice_template": str(
                get(
                    "mute_notice_template",
                    "{user_id} 的 QQ 等级是 {level}，出于风控考虑禁言处理，如需解除，可以联系管理员处理。",
                )
            ),
            "zero_level_notice_template": str(
                get(
                    "zero_level_notice_template",
                    get(
                        "unknown_level_notice_template",
                        "{user_id} 的 QQ 等级是 {level}，出于风控考虑禁言处理，如需解除，请打开个人资料中的QQ等级显示，一段时间后将自动解禁。",
                    ),
                )
            ),
            "kick_notice_template": str(
                get(
                    "kick_notice_template",
                    "{user_id} 的 QQ 等级是 {level}，已按当前设置移出群聊。",
                )
            ),
        }

    def _load_json_map(self, path: Path) -> Dict[str, Dict[str, Any]]:
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    str(k): v if isinstance(v, dict) else {"value": v}
                    for k, v in data.items()
                }
        except Exception as e:
            logger.error(f"[{PLUGIN_NAME}] 读取 {path} 失败：{e}")
        return {}

    def _save_json_map(self, path: Path, data: Dict[str, Dict[str, Any]]) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as e:
            logger.error(f"[{PLUGIN_NAME}] 保存 {path} 失败：{e}")

    def _append_action_log(self, record: Dict[str, Any]) -> None:
        try:
            record = {"time": int(time.time()), **record}
            self.actions_path.parent.mkdir(parents=True, exist_ok=True)
            with self.actions_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.error(f"[{PLUGIN_NAME}] 写入处置记录失败：{e}")

    @staticmethod
    def _safe_bool(value: Any, default: bool = False) -> bool:
        if isinstance(value, bool):
            return value
        if value is None:
            return default
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value).strip().lower()
        if text in {"1", "true", "yes", "y", "on", "开启", "启用"}:
            return True
        if text in {"0", "false", "no", "n", "off", "关闭", "禁用"}:
            return False
        return default

    @staticmethod
    def _safe_int(value: Any, default: int = 0) -> int:
        try:
            return int(value)
        except Exception:
            return default

    @staticmethod
    def _now_text() -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())

    @staticmethod
    def _normalize_qq(value: Any) -> str:
        text = str(value or "").strip()
        if text.startswith("@"):
            text = text[1:]
        return "".join(ch for ch in text if ch.isdigit())

    # ------------------------------------------------------------------
    # 事件监听
    # ------------------------------------------------------------------
    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=1000)
    async def on_group_event(self, event: AstrMessageEvent):
        if not self.settings["enabled"]:
            return
        if event.get_platform_name() != "aiocqhttp":
            return

        self.last_aiocqhttp_event = event

        raw = self._get_raw_event(event)
        if not raw:
            return

        post_type = self._raw_get(raw, "post_type")
        if post_type == "request" and self.settings["enable_request_check"]:
            await self._handle_group_request(event, raw)
        elif post_type == "notice" and self.settings["enable_increase_check"]:
            await self._handle_group_notice(event, raw)

    async def _handle_group_request(self, event: AstrMessageEvent, raw: Any) -> None:
        if self._raw_get(raw, "request_type") != "group":
            return
        user_id = self._normalize_qq(self._raw_get(raw, "user_id"))
        group_id = str(self._raw_get(raw, "group_id") or event.get_group_id() or "")
        flag = self._raw_get(raw, "flag")
        sub_type = str(self._raw_get(raw, "sub_type") or "")
        if not user_id or not group_id:
            return
        if not self._mark_event_once(f"request:{group_id}:{user_id}:{flag}"):
            return

        if not await self._bot_can_manage_group(event, group_id):
            return

        if await self._is_user_protected(event, group_id, user_id):
            return

        if user_id in self.blacklist:
            await self._set_group_add_request(event, flag, approve=False, reason="暂不通过")
            self._append_action_log(
                {
                    "action": "reject_blacklist_request",
                    "group_id": group_id,
                    "user_id": user_id,
                    "flag": flag,
                    "sub_type": sub_type,
                }
            )
            return

        level_info = await self._get_level_info(event, group_id, user_id, prefer_group=False)
        await self._apply_level_policy(
            event,
            group_id,
            user_id,
            level_info,
            source_event="request",
            request_flag=flag,
        )

    async def _handle_group_notice(self, event: AstrMessageEvent, raw: Any) -> None:
        if self._raw_get(raw, "notice_type") != "group_increase":
            return
        user_id = self._normalize_qq(self._raw_get(raw, "user_id"))
        group_id = str(self._raw_get(raw, "group_id") or event.get_group_id() or "")
        sub_type = str(self._raw_get(raw, "sub_type") or "")
        if not user_id or not group_id:
            return
        # 入群成功事件不能按“群+用户”去重：同一个人被反复邀请时，每次重新入群都需要重新检查并处置。
        if not await self._bot_can_manage_group(event, group_id):
            return

        if await self._is_user_protected(event, group_id, user_id):
            return

        if user_id in self.blacklist:
            await self._kick_user(event, group_id, user_id, reject=True)
            if self.settings["notify_on_kick"]:
                await self._send_group_message(
                    event,
                    group_id,
                    self._format_template(
                        self.settings["kick_notice_template"],
                        user_id=user_id,
                        group_id=group_id,
                        level="未知",
                    ),
                )
            self._append_action_log(
                {
                    "action": "kick_blacklist_increase",
                    "group_id": group_id,
                    "user_id": user_id,
                    "sub_type": sub_type,
                }
            )
            return

        level_info = await self._get_level_info(event, group_id, user_id, prefer_group=True)
        await self._apply_level_policy(
            event,
            group_id,
            user_id,
            level_info,
            source_event="increase",
        )

    def _get_raw_event(self, event: AstrMessageEvent) -> Any:
        try:
            return getattr(event.message_obj, "raw_message", None)
        except Exception:
            return None

    @staticmethod
    def _raw_get(raw: Any, key: str, default: Any = None) -> Any:
        try:
            if isinstance(raw, dict):
                return raw.get(key, default)
            if hasattr(raw, "get"):
                return raw.get(key, default)
            return getattr(raw, key, default)
        except Exception:
            return default

    def _mark_event_once(self, key: str) -> bool:
        now = time.time()
        ttl = self.settings["duplicate_event_seconds"]
        expired = [k for k, t in self.recent_events.items() if now - t > ttl]
        for k in expired:
            self.recent_events.pop(k, None)
        if key in self.recent_events and now - self.recent_events[key] <= ttl:
            return False
        self.recent_events[key] = now
        return True

    # ------------------------------------------------------------------
    # 等级获取与处置
    # ------------------------------------------------------------------
    async def _get_level_info(
        self,
        event: AstrMessageEvent,
        group_id: str,
        user_id: str,
        prefer_group: bool = True,
        no_cache: bool = False,
    ) -> LevelInfo:
        cache_key = f"{group_id}:{user_id}:{prefer_group}"
        cache_seconds = self.settings["level_cache_seconds"]
        cached = self.level_cache.get(cache_key)
        if not no_cache and cached and cache_seconds > 0:
            cached_at, info = cached
            if time.time() - cached_at <= cache_seconds:
                return info

        errors: List[str] = []
        if prefer_group and group_id:
            try:
                data = await self._call_action(
                    event,
                    "get_group_member_info",
                    group_id=int(group_id),
                    user_id=int(user_id),
                    no_cache=True,
                )
                level = self._extract_level(data, "qq_level")
                if level is not None:
                    info = LevelInfo(user_id=user_id, level=level, source="group_member", raw=data)
                    self.level_cache[cache_key] = (time.time(), info)
                    return info
                errors.append("get_group_member_info 未返回 qq_level")
            except Exception as e:
                errors.append(f"get_group_member_info 失败：{e}")

        try:
            data = await self._call_action(
                event,
                "get_stranger_info",
                user_id=int(user_id),
                no_cache=True,
            )
            level = self._extract_level(data, "qqLevel")
            if level is None:
                level = self._extract_level(data, "qq_level")
            info = LevelInfo(
                user_id=user_id,
                level=level,
                source="stranger" if level is not None else "unknown",
                raw=data if isinstance(data, dict) else {"data": data},
            )
            self.level_cache[cache_key] = (time.time(), info)
            return info
        except Exception as e:
            errors.append(f"get_stranger_info 失败：{e}")

        logger.warning(f"[{PLUGIN_NAME}] 获取 {user_id} 等级失败：{'；'.join(errors)}")
        return LevelInfo(user_id=user_id, level=None, source="error", raw={"errors": errors})

    @staticmethod
    def _extract_level(data: Any, key: str) -> Optional[int]:
        if not isinstance(data, dict):
            return None
        value = data.get(key)
        if value is None or value == "":
            return None
        try:
            level = int(value)
        except Exception:
            return None
        if level < 0:
            return None
        return level

    async def _apply_level_policy(
        self,
        event: AstrMessageEvent,
        group_id: str,
        user_id: str,
        level_info: LevelInfo,
        source_event: str,
        request_flag: Any = None,
    ) -> None:
        level = level_info.level
        if level is None or level == 0:
            await self._apply_zero_level_policy(
                event, group_id, user_id, source_event, request_flag, level_info
            )
            return

        if level < self.settings["blacklist_level_threshold"]:
            if self.settings["auto_blacklist_below_threshold"]:
                self._add_to_blacklist(
                    user_id,
                    operator="auto",
                    reason=f"QQ等级 {level} 低于拉黑阈值 {self.settings['blacklist_level_threshold']}",
                    group_id=group_id,
                    level=level,
                )
            await self._deny_or_kick(
                event,
                group_id,
                user_id,
                source_event,
                request_flag,
                reason="等级较低",
            )
            if self.settings["notify_on_kick"] and source_event != "request":
                await self._send_group_message(
                    event,
                    group_id,
                    self._format_template(
                        self.settings["kick_notice_template"],
                        user_id=user_id,
                        group_id=group_id,
                        level=level,
                    ),
                )
            self._append_action_log(
                {
                    "action": "blacklist_kick_by_level",
                    "group_id": group_id,
                    "user_id": user_id,
                    "level": level,
                    "source_event": source_event,
                    "level_source": level_info.source,
                }
            )
            return

        if level < self.settings["kick_level_threshold"]:
            await self._deny_or_kick(
                event,
                group_id,
                user_id,
                source_event,
                request_flag,
                reason="等级较低",
            )
            if self.settings["notify_on_kick"] and source_event != "request":
                await self._send_group_message(
                    event,
                    group_id,
                    self._format_template(
                        self.settings["kick_notice_template"],
                        user_id=user_id,
                        group_id=group_id,
                        level=level,
                    ),
                )
            self._append_action_log(
                {
                    "action": "kick_by_level",
                    "group_id": group_id,
                    "user_id": user_id,
                    "level": level,
                    "source_event": source_event,
                    "level_source": level_info.source,
                }
            )
            return

        if level < self.settings["mute_level_threshold"]:
            if source_event == "request":
                self._append_action_log(
                    {
                        "action": "request_level_needs_mute_after_join",
                        "group_id": group_id,
                        "user_id": user_id,
                        "level": level,
                        "source_event": source_event,
                        "level_source": level_info.source,
                        "note": "入群申请阶段无法禁言，等待 group_increase 后处理。",
                    }
                )
                return

            await self._mute_user(event, group_id, user_id, self.settings["mute_days"])
            if self.settings["notify_on_mute"]:
                await self._send_group_message(
                    event,
                    group_id,
                    self._format_template(
                        self.settings["mute_notice_template"],
                        user_id=user_id,
                        group_id=group_id,
                        level=level,
                    ),
                )
            self._append_action_log(
                {
                    "action": "mute_by_level",
                    "group_id": group_id,
                    "user_id": user_id,
                    "level": level,
                    "mute_days": self.settings["mute_days"],
                    "source_event": source_event,
                    "level_source": level_info.source,
                }
            )

    async def _apply_zero_level_policy(
        self,
        event: AstrMessageEvent,
        group_id: str,
        user_id: str,
        source_event: str,
        request_flag: Any,
        level_info: LevelInfo,
    ) -> None:
        level_display = 0 if level_info.level == 0 else "未知"
        policy = self.settings["zero_level_policy"]
        action = "zero_level_ignored"
        if policy == "ignore":
            pass
        elif policy == "report_only":
            action = "zero_level_report"
            if self.settings["notify_on_zero_level"] and source_event != "request":
                await self._send_group_message(
                    event,
                    group_id,
                    self._format_template(
                        self.settings["zero_level_notice_template"],
                        user_id=user_id,
                        group_id=group_id,
                        level=level_display,
                    ),
                )
        elif policy == "watch_mute":
            if source_event == "request":
                action = "zero_level_needs_watch_after_join"
            else:
                action = "zero_level_watch_mute"
                await self._mute_user(
                    event, group_id, user_id, self.settings["zero_level_mute_days"]
                )
                self._add_zero_level_watch(user_id, group_id, level_info)
                if self.settings["notify_on_zero_level"]:
                    await self._send_group_message(
                        event,
                        group_id,
                        self._format_template(
                            self.settings["zero_level_notice_template"],
                            user_id=user_id,
                            group_id=group_id,
                            level=level_display,
                        ),
                    )
        elif policy == "kick":
            action = "zero_level_kick"
            await self._deny_or_kick(
                event,
                group_id,
                user_id,
                source_event,
                request_flag,
                reason="暂时无法确认等级",
            )
        elif policy == "blacklist_kick":
            action = "zero_level_blacklist_kick"
            self._add_to_blacklist(
                user_id,
                operator="auto",
                reason="QQ等级为0或无法确认，按0级策略加入黑名单",
                group_id=group_id,
                level=level_info.level,
            )
            await self._deny_or_kick(
                event,
                group_id,
                user_id,
                source_event,
                request_flag,
                reason="暂时无法确认等级",
            )

        self._append_action_log(
            {
                "action": action,
                "group_id": group_id,
                "user_id": user_id,
                "level": level_info.level,
                "source_event": source_event,
                "level_source": level_info.source,
                "raw": level_info.raw,
            }
        )

    def _zero_level_watch_key(self, group_id: str, user_id: str) -> str:
        return f"{group_id}:{user_id}"

    def _add_zero_level_watch(
        self, user_id: str, group_id: str, level_info: LevelInfo
    ) -> None:
        now = int(time.time())
        key = self._zero_level_watch_key(group_id, user_id)
        existed = self.zero_level_watchlist.get(key, {})
        added_at = self._safe_int(existed.get("added_at"), now) if existed else now
        interval = self.settings["zero_level_initial_check_seconds"]
        self.zero_level_watchlist[key] = {
            "group_id": group_id,
            "user_id": user_id,
            "added_at": added_at,
            "last_checked_at": self._safe_int(existed.get("last_checked_at"), 0),
            "next_check_at": now + interval,
            "check_interval_seconds": interval,
            "last_level": level_info.level,
            "level_source": level_info.source,
        }
        self._save_json_map(self.zero_level_watchlist_path, self.zero_level_watchlist)

    def _remove_zero_level_watch(self, group_id: str, user_id: str) -> None:
        key = self._zero_level_watch_key(group_id, user_id)
        if key in self.zero_level_watchlist:
            self.zero_level_watchlist.pop(key, None)
            self._save_json_map(self.zero_level_watchlist_path, self.zero_level_watchlist)

    async def _zero_level_watch_loop(self) -> None:
        while True:
            try:
                await self._process_zero_level_watchlist()
                await asyncio.sleep(self.settings["zero_level_loop_interval_seconds"])
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"[{PLUGIN_NAME}] 0级观察复查任务异常：{e}")

    async def _process_zero_level_watchlist(self) -> None:
        if not self.zero_level_watchlist or self.last_aiocqhttp_event is None:
            return
        now = int(time.time())
        for key, item in list(self.zero_level_watchlist.items()):
            group_id = str(item.get("group_id") or "")
            user_id = str(item.get("user_id") or "")
            if not group_id or not user_id:
                self.zero_level_watchlist.pop(key, None)
                continue

            added_at = self._safe_int(item.get("added_at"), now)
            next_check_at = self._safe_int(item.get("next_check_at"), now)
            expired = now - added_at >= self.settings["zero_level_watch_seconds"]
            if not expired and now < next_check_at:
                continue

            await self._check_zero_level_watch_item(group_id, user_id, item, expired)
        self._save_json_map(self.zero_level_watchlist_path, self.zero_level_watchlist)

    async def _check_zero_level_watch_item(
        self, group_id: str, user_id: str, item: Dict[str, Any], expired: bool
    ) -> None:
        event = self.last_aiocqhttp_event
        if event is None:
            return
        now = int(time.time())
        try:
            level_info = await self._get_level_info(
                event, group_id, user_id, prefer_group=True, no_cache=True
            )
        except Exception as e:
            level_info = LevelInfo(user_id=user_id, level=None, source="error", raw={"error": str(e)})

        level = level_info.level
        key = self._zero_level_watch_key(group_id, user_id)
        if level is not None and level >= self.settings["zero_level_pass_level"]:
            await self._unmute_user(event, group_id, user_id)
            self.zero_level_watchlist.pop(key, None)
            self._append_action_log(
                {
                    "action": "zero_level_watch_pass_unmute",
                    "group_id": group_id,
                    "user_id": user_id,
                    "level": level,
                    "level_source": level_info.source,
                }
            )
            return

        if expired:
            # 到期踢出前已经完成本次 no_cache 最终检查；仍未达到通过等级才移出群聊。
            await self._kick_user(event, group_id, user_id, reject=True)
            self.zero_level_watchlist.pop(key, None)
            self._append_action_log(
                {
                    "action": "zero_level_watch_expired_kick",
                    "group_id": group_id,
                    "user_id": user_id,
                    "level": level,
                    "level_source": level_info.source,
                }
            )
            return

        current_interval = self._safe_int(
            item.get("check_interval_seconds"),
            self.settings["zero_level_initial_check_seconds"],
        )
        next_interval = min(
            max(self.settings["zero_level_initial_check_seconds"], current_interval * 2),
            self.settings["zero_level_max_check_seconds"],
        )
        item.update(
            {
                "last_checked_at": now,
                "next_check_at": now + next_interval,
                "check_interval_seconds": next_interval,
                "last_level": level,
                "level_source": level_info.source,
            }
        )
        self.zero_level_watchlist[key] = item
        self._append_action_log(
            {
                "action": "zero_level_watch_continue",
                "group_id": group_id,
                "user_id": user_id,
                "level": level,
                "next_check_at": item["next_check_at"],
                "check_interval_seconds": next_interval,
                "level_source": level_info.source,
            }
        )

    async def _deny_or_kick(
        self,
        event: AstrMessageEvent,
        group_id: str,
        user_id: str,
        source_event: str,
        request_flag: Any,
        reason: str,
    ) -> None:
        if source_event == "request" and request_flag is not None:
            await self._set_group_add_request(
                event, request_flag, approve=False, reason=reason or "暂不通过"
            )
        else:
            await self._kick_user(
                event,
                group_id,
                user_id,
                reject=self.settings["reject_add_request_when_kick"],
            )

    # ------------------------------------------------------------------
    # OneBot API 调用
    # ------------------------------------------------------------------
    async def _call_action(self, event: AstrMessageEvent, action: str, **params) -> Any:
        bot = getattr(event, "bot", None)
        if bot is None:
            raise RuntimeError("当前事件没有 bot 实例")
        if hasattr(bot, "call_action"):
            return await bot.call_action(action, **params)
        api = getattr(bot, "api", None)
        if api and hasattr(api, "call_action"):
            return await api.call_action(action, **params)
        raise RuntimeError("当前 bot 不支持 call_action")

    async def _kick_user(
        self, event: AstrMessageEvent, group_id: str, user_id: str, reject: bool = True
    ) -> None:
        bot = getattr(event, "bot", None)
        if bot and hasattr(bot, "set_group_kick"):
            await bot.set_group_kick(
                group_id=int(group_id),
                user_id=int(user_id),
                reject_add_request=bool(reject),
                self_id=event.get_self_id(),
            )
            return
        await self._call_action(
            event,
            "set_group_kick",
            group_id=int(group_id),
            user_id=int(user_id),
            reject_add_request=bool(reject),
        )

    async def _mute_user(
        self, event: AstrMessageEvent, group_id: str, user_id: str, days: int
    ) -> None:
        duration = min(max(1, int(days)) * 24 * 60 * 60, DEFAULT_MUTE_SECONDS_MAX)
        await self._set_group_ban_seconds(event, group_id, user_id, duration)

    async def _unmute_user(
        self, event: AstrMessageEvent, group_id: str, user_id: str
    ) -> None:
        await self._set_group_ban_seconds(event, group_id, user_id, 0)

    async def _set_group_ban_seconds(
        self, event: AstrMessageEvent, group_id: str, user_id: str, duration: int
    ) -> None:
        bot = getattr(event, "bot", None)
        if bot and hasattr(bot, "set_group_ban"):
            await bot.set_group_ban(
                group_id=int(group_id),
                user_id=int(user_id),
                duration=duration,
                self_id=event.get_self_id(),
            )
            return
        await self._call_action(
            event,
            "set_group_ban",
            group_id=int(group_id),
            user_id=int(user_id),
            duration=duration,
        )

    async def _set_group_add_request(
        self, event: AstrMessageEvent, flag: Any, approve: bool, reason: str = ""
    ) -> None:
        if flag is None or flag == "":
            return
        await self._call_action(
            event,
            "set_group_add_request",
            flag=str(flag),
            approve=bool(approve),
            reason=reason or " ",
        )

    async def _send_group_message(
        self, event: AstrMessageEvent, group_id: str, message: str
    ) -> None:
        if not message:
            return
        await self._call_action(
            event, "send_group_msg", group_id=int(group_id), message=message
        )

    # ------------------------------------------------------------------
    # 保护、名单与格式化
    # ------------------------------------------------------------------
    async def _bot_can_manage_group(self, event: AstrMessageEvent, group_id: str) -> bool:
        """每次按当前群实时确认机器人是否具备管理权限。"""
        self_id = self._normalize_qq(event.get_self_id())
        if not self_id or not group_id:
            return False

        try:
            info = await self._call_action(
                event,
                "get_group_member_info",
                group_id=int(group_id),
                user_id=int(self_id),
                no_cache=True,
            )
            role = str(info.get("role", "member")) if isinstance(info, dict) else "member"
            if role in {"owner", "admin"}:
                return True
            logger.info(
                f"[{PLUGIN_NAME}] 跳过群 {group_id} 的自动入群过滤：机器人当前身份是 {role}，不是群主或管理员。"
            )
            return False
        except Exception as e:
            logger.warning(
                f"[{PLUGIN_NAME}] 无法确认机器人在群 {group_id} 的管理权限，已跳过自动处理：{e}"
            )
            return False

    async def _is_user_protected(
        self, event: AstrMessageEvent, group_id: str, user_id: str
    ) -> bool:
        if not user_id:
            return True
        if str(user_id) == str(event.get_self_id()):
            return True
        if user_id in self.whitelist:
            return True
        try:
            info = await self._call_action(
                event,
                "get_group_member_info",
                group_id=int(group_id),
                user_id=int(user_id),
                no_cache=False,
            )
            role = str(info.get("role", "member")) if isinstance(info, dict) else "member"
            if role in {"owner", "admin"}:
                return True
        except Exception:
            # 入群申请阶段用户可能还不是群成员，此处失败不代表应保护。
            return False
        return False

    def _add_to_blacklist(
        self,
        user_id: str,
        operator: str,
        reason: str,
        group_id: Optional[str] = None,
        level: Optional[int] = None,
    ) -> None:
        self.blacklist[user_id] = {
            "user_id": user_id,
            "group_id": group_id,
            "reason": reason,
            "level": level,
            "operator": operator,
            "created_at": self._now_text(),
        }
        self._save_json_map(self.blacklist_path, self.blacklist)

    def _remove_from_blacklist(self, user_id: str) -> bool:
        existed = user_id in self.blacklist
        self.blacklist.pop(user_id, None)
        if existed:
            self._save_json_map(self.blacklist_path, self.blacklist)
        return existed

    def _add_to_whitelist(self, user_id: str, operator: str, reason: str) -> None:
        self.whitelist[user_id] = {
            "user_id": user_id,
            "reason": reason,
            "operator": operator,
            "created_at": self._now_text(),
        }
        self._save_json_map(self.whitelist_path, self.whitelist)

    def _remove_from_whitelist(self, user_id: str) -> bool:
        existed = user_id in self.whitelist
        self.whitelist.pop(user_id, None)
        if existed:
            self._save_json_map(self.whitelist_path, self.whitelist)
        return existed

    @staticmethod
    def _format_template(template: str, **kwargs: Any) -> str:
        try:
            return template.format(**kwargs)
        except Exception:
            return template

    @staticmethod
    def _format_list(title: str, data: Dict[str, Dict[str, Any]], limit: int = 20) -> str:
        if not data:
            return f"{title} 为空。"
        lines = [f"{title}（共 {len(data)} 个，显示前 {limit} 个）："]
        for idx, (user_id, item) in enumerate(list(data.items())[:limit], start=1):
            reason = item.get("reason", "")
            created_at = item.get("created_at", "")
            lines.append(f"{idx}. {user_id} {reason} {created_at}".strip())
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # 管理员命令
    # ------------------------------------------------------------------
    @filter.command_group("等级风控", alias={"qqguard", "groupjoinfilter"})
    def level_guard(self):
        """QQ 等级入群过滤管理命令组。"""
        pass

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("状态")
    async def cmd_status(self, event: AstrMessageEvent):
        yield event.plain_result(
            "\n".join(
                [
                    f"{PLUGIN_DISPLAY_NAME}：{'已开启' if self.settings['enabled'] else '已关闭'}",
                    f"拉黑阈值：低于 {self.settings['blacklist_level_threshold']} 级",
                    f"踢出阈值：低于 {self.settings['kick_level_threshold']} 级",
                    f"禁言阈值：低于 {self.settings['mute_level_threshold']} 级",
                    f"禁言天数：{self.settings['mute_days']} 天",
                    f"0级策略：{self.settings['zero_level_policy']}",
                    f"0级观察：{len(self.zero_level_watchlist)} 人，通过等级：{self.settings['zero_level_pass_level']} 级",
                    f"黑名单：{len(self.blacklist)} 人，白名单：{len(self.whitelist)} 人",
                ]
            )
        )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("开启")
    async def cmd_enable(self, event: AstrMessageEvent):
        self.settings["enabled"] = True
        yield event.plain_result("已开启等级入群过滤。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("关闭")
    async def cmd_disable(self, event: AstrMessageEvent):
        self.settings["enabled"] = False
        yield event.plain_result("已关闭等级入群过滤。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("黑名单添加")
    async def cmd_blacklist_add(
        self, event: AstrMessageEvent, user_id: str, reason: str = "管理员添加"
    ):
        qq = self._normalize_qq(user_id)
        if not qq:
            yield event.plain_result("请输入有效 QQ 号。")
            return
        self._add_to_blacklist(
            qq, operator=event.get_sender_id(), reason=reason or "管理员添加"
        )
        yield event.plain_result(f"已将 {qq} 加入黑名单。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("黑名单删除")
    async def cmd_blacklist_remove(self, event: AstrMessageEvent, user_id: str):
        qq = self._normalize_qq(user_id)
        if self._remove_from_blacklist(qq):
            yield event.plain_result(f"已从黑名单移除 {qq}。")
        else:
            yield event.plain_result(f"{qq} 不在黑名单中。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("黑名单查看")
    async def cmd_blacklist_list(self, event: AstrMessageEvent):
        yield event.plain_result(self._format_list("黑名单", self.blacklist))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("白名单添加")
    async def cmd_whitelist_add(
        self, event: AstrMessageEvent, user_id: str, reason: str = "管理员添加"
    ):
        qq = self._normalize_qq(user_id)
        if not qq:
            yield event.plain_result("请输入有效 QQ 号。")
            return
        self._add_to_whitelist(qq, operator=event.get_sender_id(), reason=reason or "管理员添加")
        yield event.plain_result(f"已将 {qq} 加入白名单。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("白名单删除")
    async def cmd_whitelist_remove(self, event: AstrMessageEvent, user_id: str):
        qq = self._normalize_qq(user_id)
        if self._remove_from_whitelist(qq):
            yield event.plain_result(f"已从白名单移除 {qq}。")
        else:
            yield event.plain_result(f"{qq} 不在白名单中。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("白名单查看")
    async def cmd_whitelist_list(self, event: AstrMessageEvent):
        yield event.plain_result(self._format_list("白名单", self.whitelist))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("查询")
    async def cmd_query_level(self, event: AstrMessageEvent, user_id: str):
        if event.get_platform_name() != "aiocqhttp":
            yield event.plain_result("当前平台不是 aiocqhttp，无法查询 QQ 等级。")
            return
        qq = self._normalize_qq(user_id)
        if not qq:
            yield event.plain_result("请输入有效 QQ 号。")
            return
        group_id = event.get_group_id() or "0"
        info = await self._get_level_info(event, group_id, qq, prefer_group=bool(event.get_group_id()), no_cache=True)
        raw = info.raw if isinstance(info.raw, dict) else {}
        yield event.plain_result(
            "\n".join(
                [
                    f"QQ：{qq}",
                    f"QQ等级：{info.level if info.level is not None else '未知'}",
                    f"来源：{info.source}",
                    f"昵称：{raw.get('nickname') or raw.get('nick') or ''}",
                    f"年龄：{raw.get('age', '')}",
                    f"注册时间：{raw.get('reg_time', '')}",
                    f"会员等级：{raw.get('vip_level', '')}",
                ]
            )
        )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("扫描")
    async def cmd_scan_group(self, event: AstrMessageEvent, threshold: int = None):
        if event.get_platform_name() != "aiocqhttp":
            yield event.plain_result("当前平台不是 aiocqhttp，无法扫描。")
            return
        group_id = event.get_group_id()
        if not group_id:
            yield event.plain_result("请在群聊中使用扫描命令。")
            return
        limit_level = threshold if threshold is not None else self.settings["mute_level_threshold"]
        try:
            members = await self._call_action(
                event, "get_group_member_list", group_id=int(group_id), no_cache=False
            )
        except Exception as e:
            yield event.plain_result(f"扫描失败：{e}")
            return
        risky = []
        for member in members or []:
            if not isinstance(member, dict):
                continue
            qq = str(member.get("user_id") or "")
            if qq in self.whitelist:
                continue
            role = str(member.get("role", "member"))
            if role in {"owner", "admin"}:
                continue
            level = self._extract_level(member, "qq_level")
            if level is not None and level < int(limit_level):
                risky.append((qq, level, member.get("nickname") or member.get("card") or ""))
        if not risky:
            yield event.plain_result(f"没有发现 QQ 等级低于 {limit_level} 的普通成员。")
            return
        lines = [f"QQ 等级低于 {limit_level} 的普通成员（仅展示，不自动处理）："]
        for qq, level, name in risky[:50]:
            lines.append(f"- {qq}｜{level}级｜{name}")
        if len(risky) > 50:
            lines.append(f"还有 {len(risky) - 50} 人未显示。")
        yield event.plain_result("\n".join(lines))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @level_guard.command("设置")
    async def cmd_set_config(self, event: AstrMessageEvent, key: str, value: str):
        editable = {
            "拉黑阈值": ("blacklist_level_threshold", int),
            "踢出阈值": ("kick_level_threshold", int),
            "禁言阈值": ("mute_level_threshold", int),
            "禁言天数": ("mute_days", int),
            "0级策略": ("zero_level_policy", str),
            "0级禁言天数": ("zero_level_mute_days", int),
            "0级通过等级": ("zero_level_pass_level", int),
        }
        if key not in editable:
            yield event.plain_result(
                "可设置项：拉黑阈值、踢出阈值、禁言阈值、禁言天数、0级策略、0级禁言天数、0级通过等级。"
            )
            return
        setting_key, caster = editable[key]
        try:
            new_value = caster(value)
        except Exception:
            yield event.plain_result("设置失败：参数格式不正确。")
            return
        if setting_key == "zero_level_policy" and new_value not in ZERO_LEVEL_POLICIES:
            yield event.plain_result(
                "0级策略可选：ignore、report_only、watch_mute、kick、blacklist_kick。"
            )
            return
        self.settings[setting_key] = new_value
        yield event.plain_result(f"已更新 {key} 为 {new_value}。重载插件后会恢复配置文件中的值。")
