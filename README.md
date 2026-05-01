# astrbot_plugin_groupJoinFilter

基于 NapCat/aiocqhttp 的 AstrBot 群入群等级过滤插件。

插件会读取 NapCat 提供的 QQ 等级字段，对入群申请和新入群成员执行可配置的分级处置，并提供插件级黑名单、白名单和管理员指令。

仓库地址：<https://github.com/Catfish872/astrbot_plugin_groupJoinFilter>

## 功能

- 检查入群申请中的 QQ 等级，命中规则时拒绝申请。
- 检查新入群成员的 QQ 等级，命中规则时自动踢出、拉黑或禁言。
- 插件级黑名单：命中后自动拒绝申请或踢出。
- 插件级白名单：跳过所有自动处置。
- 支持 0 级或无法可靠获取等级账号的观察机制：先禁言、递增复查、通过自动解禁、超时自动踢出。
- 支持管理员查询 QQ 等级、扫描当前群低等级成员。
- 所有数据保存到 AstrBot 数据目录，不写入插件目录，避免更新插件时丢失。

## 默认规则

| 条件 | 默认动作 |
|---|---|
| 插件黑名单 | 拒绝申请或踢出 |
| QQ 等级低于 3 | 踢出并加入插件黑名单 |
| QQ 等级低于 5 | 踢出，不拉黑 |
| QQ 等级低于 10 | 禁言 10 天，并发送提示 |
| QQ 等级为 0 或无法可靠获取 | 禁言 1 天并加入 0级观察列表，复查达到 5 级自动解禁，观察满 1 天仍未通过则踢出 |
| 插件白名单、机器人自己、群主、管理员 | 跳过处理 |
| 机器人在当前群不是群主/管理员 | 当前群跳过自动处理 |

说明：`level` 是群内等级，不是 QQ 等级；本插件使用 `qq_level` 或 `qqLevel`。即使插件配置已开启，也只有机器人在对应群具备群主或管理员身份时，才会处理该群的入群申请和新成员入群事件。

## 前提

- AstrBot 使用 aiocqhttp 平台适配器。
- OneBot 服务端建议使用 NapCat。
- 机器人需要具备对应群的管理权限，否则无法踢人或禁言。
- 即使插件配置已开启，插件也会在每次入群申请或新成员入群时实时检查机器人在当前群的身份；如果机器人不是该群群主或管理员，就跳过该群本次自动处理，不影响其他群。

## 安装

将本仓库放入 AstrBot 插件目录，例如：

```bash
data/plugins/astrbot_plugin_groupJoinFilter
```

然后在 AstrBot WebUI 中重载插件。

## 配置项

主要配置项位于 `_conf_schema.json`：

- `enabled`：是否启用自动处理。
- `enable_request_check`：是否检查入群申请。
- `enable_increase_check`：是否检查新入群成员。
- `blacklist_level_threshold`：低于该等级时踢出并拉黑，默认 `3`。
- `kick_level_threshold`：低于该等级时踢出不拉黑，默认 `5`。
- `mute_level_threshold`：低于该等级时禁言，默认 `10`。
- `mute_days`：低等级禁言天数，默认 `10`。
- `zero_level_policy`：0级处理方式，可选 `ignore`、`report_only`、`watch_mute`、`kick`、`blacklist_kick`。
- `zero_level_mute_days`：0级观察禁言天数，默认 `1`。
- `zero_level_pass_level`：0级观察通过等级，默认 `5`。
- `zero_level_initial_check_seconds`：0级观察首次复查延迟，默认 `60` 秒。
- `zero_level_max_check_seconds`：0级观察最大复查间隔，默认 `7200` 秒。
- `zero_level_watch_seconds`：0级观察最长时间，默认 `86400` 秒。
- `zero_level_loop_interval_seconds`：0级观察后台循环间隔，默认 `30` 秒。
- `reject_add_request_when_kick`：踢人时是否拒绝再次申请。
- `notify_on_mute`：禁言后是否发送群提示。
- `notify_on_zero_level`：0级处理后是否发送群提示。
- `notify_on_kick`：踢出后是否发送群提示，默认开启。
- `mute_notice_template`：低等级禁言提示语。
- `zero_level_notice_template`：0级观察提示语。
- `kick_notice_template`：踢出提示语，低等级踢出、低等级拉黑踢出、黑名单自动踢出都会复用这一条。

提示语支持占位符：

- `{user_id}`：目标 QQ。
- `{group_id}`：群号。
- `{level}`：QQ 等级，未知时为“未知”。

## 管理员指令

指令组：`/等级风控`

别名：`/qqguard`、`/groupjoinfilter`

所有管理指令均要求 AstrBot 管理员权限。

### 状态

```text
/等级风控 状态
/等级风控 开启
/等级风控 关闭
```

### 黑名单

```text
/等级风控 黑名单添加 <QQ> [原因]
/等级风控 黑名单删除 <QQ>
/等级风控 黑名单查看
```

### 白名单

```text
/等级风控 白名单添加 <QQ> [原因]
/等级风控 白名单删除 <QQ>
/等级风控 白名单查看
```

### 查询与扫描

```text
/等级风控 查询 <QQ>
/等级风控 扫描 [阈值]
```

`扫描` 只列出当前群低于阈值的普通成员，不会自动处理，适合管理员先观察。

### 临时修改运行时配置

```text
/等级风控 设置 拉黑阈值 <等级>
/等级风控 设置 踢出阈值 <等级>
/等级风控 设置 禁言阈值 <等级>
/等级风控 设置 禁言天数 <天数>
/等级风控 设置 0级策略 <ignore|report_only|watch_mute|kick|blacklist_kick>
/等级风控 设置 0级禁言天数 <天数>
/等级风控 设置 0级通过等级 <等级>
```

这些指令只修改当前运行时配置；如果重载插件，会重新读取 WebUI/配置文件中的值。

## 关于 0 级和隐藏 QQ 等级

NapCat 获取等级时调用的是 QQ 客户端内部资料服务，不是从主页展示文本里解析。实际使用中，真实 0 级新号、关闭等级展示或接口无法可靠获取等级，都可能表现为 0 或未知。

插件默认将这类账号纳入 0级观察：入群后先禁言 1 天并提示用户打开个人资料中的 QQ 等级显示；同时写入 `zero_level_watchlist.json`。后台复查使用绝对时间点记录，重启后会继续按 `next_check_at` 处理，而不是依赖内存计时。

复查间隔默认按 1 分钟、2 分钟、4 分钟递增，最高不超过 2 小时。若复查到 QQ 等级达到 5 级及以上，插件会自动解除禁言并移出观察列表，不发送额外提示；若观察满 1 天仍未通过，插件会在踢出前执行最后一次无缓存等级检查，仍未达到通过等级才踢出并移出观察列表。

## 数据存储

插件会在 AstrBot 数据目录下创建：

- `blacklist.json`：插件黑名单。
- `whitelist.json`：插件白名单。
- `zero_level_watchlist.json`：0级观察列表，包含 QQ、群号、添加时间、上次检查时间、下次检查时间和当前检查间隔。
- `actions.jsonl`：处置记录。

这些文件不存放在插件自身目录，符合 AstrBot 插件开发守则。

## 注意事项

- 自动踢人、禁言需要机器人拥有群管理权限；如果机器人在某个群不是群主或管理员，插件会实时跳过该群的自动处理，不影响其他群。
- 等级接口可能因缓存、隐私设置、NapCat 状态或 QQ 风控而返回空值。
- 如果不希望踢人时在群内提示，可以将 `notify_on_kick` 改为 `false`。
- 对误伤敏感的群，可以将 `zero_level_policy` 设置为 `report_only`；对灰产压力较大的群，可以保持默认 `watch_mute`。
