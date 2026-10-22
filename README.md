# 🍌 AstrBot Plugin Bananic Ninjutsu | 香蕉忍法帖

<div align="center">

[![AstrBot](https://img.shields.io/badge/AstrBot-Plugin-purple?style=flat-square)](https://github.com/Soulter/AstrBot)
[![Python](https://img.shields.io/badge/Python-3.12+-blue?style=flat-square)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green?style=flat-square)](./LICENSE)
[![Version](https://img.shields.io/badge/Version-0.5.0-orange?style=flat-square)]()

**专为 AstrBot 设计的新一代 AI 绘图工具**
<br>
*极客  优雅  更多🍌。*

[功能预览](#-功能预览) • [指令大全](#-指令大全) • [配置详解](#-配置详解) • [核心优势](#-核心优势) • [计划清单](#-计划清单) • [常见问题](#-常见问题) • [友情鸣谢](#-友情鸣谢)

</div>

---

## 📖 简介

**香蕉忍法帖 (Bananic Ninjutsu)** 是一个适配于 [AstrBot](https://github.com/Soulter/AstrBot) 和 aiocqhttp 的高级绘图插件。
<br>**设计理念** 
* 统一高效的指令逻辑
* 简洁友好的UI
* 代码&性能优化
* 自定义&扩展性<br>

⚠小心刷屏：√生成后撤回等待词 √定时撤回生成结果 √已内置合并转发 ~~建议配合AstrBot **长文本转发功能** 使用~~
<br>感谢还在默默支持我的朋友，偷偷把zai适配器修好了（请看常见问题），低调享受就好了
~~<br>0.4.0更新实现了全自动获取和更新zai凭证，回归了原有逻辑（zai适配器的连接配置的key项里请填入你的discord token）~~
~~<br>注意，凭证维护依然需要playwright依赖，请确保你的astrbot环境执行成功过playwright install~~
<br>zai.is又更新了，方法又失效了QwQ暂时移除该适配器和相关依赖，因为每次维护的可用周期太短了


## v0.5.0 配置与协议更新

运行要求：**Python 3.12+、AstrBot 4.10.4+**。插件标识和数据目录保留原名，仓库迁至 [cosmic_ninjutsu](https://github.com/bylkuse/astrbot_plugin_cosmic_ninjutsu)。

连接列表采用 AstrBot `template_list`，可在 WebUI 选择 Google Gemini、OpenAI Chat 或 OpenAI Images 模板。旧 JSON 字符串列表会在首次插件指令初始化时迁移；已有用户配置不会自动插入新的示例连接。默认列表包含七个图像模型的无密钥示例，网关地址需要自行填写。

余额、签到和每日统计使用插件独立的 KV。首次初始化仅在 KV 尚无记录时导入旧 JSON；旧文件保留，读取失败会阻止迁移。并发生成、签到和管理员改余额共享账户锁，成功生图的余额与统计一次保存。KV 临时失败时仍发送已生成的图片，并保留待重试数据。

```text
/lmc add Images openai_images https://your-gateway.example/v1 gpt-image-2.5 off
/lmk Images add <你的密钥>
/lmc Images extra_body {"quality":"low"}
/lmc Images param seed 42
/lmc Images param seed --del
/lmc to Images
/lmt 一只纸雕猫 --params {"quality":"low","n":1}
```

连接的 `extra_body` 是 JSON 对象，请求级 `--params` 深度合并并覆盖它；`null` 删除对应参数。禁止覆盖模型、提示词、图片和认证字段。配置可使用 `{{prompt}}`、`{{negative_prompt}}`、`{{steps}}`、`{{image_size}}`、`{{aspect_ratio}}` 模板变量；完整变量保留数值类型。`--negative` 与 `--steps` 仅提供变量值，需在 `extra_body` 中映射到供应商实际字段。

实测七个模型中五个文生图返回图片；`z-image-turbo` 网关未启用可用通道，`imagen-4` 单次 150 秒超时。GPT Image 图生图还通过了完整上传和图片解码。详细参数、官方协议边界和验证记录见 [兼容性说明](docs/compatibility.md)。

## 🖼️ 功能预览
**不想看长篇大论？几张图带你速览插件特色**
| `签到看板` | `密钥管理捷径` |
| :---: | :---: |
| <img src="./preview/lm.jpg" width="400"> | <img src="./preview/lmk.jpg" width="400"> |
| [📋️聚合·经济系统](#cmd-data) | [🔐敏感操作·独立的密钥管理](#cmd-keys) |

### 像预设一样管理&切换供应商
| `供应商面板` | `对话中完成管理` |
| :---: | :---: |
| <img src="./preview/lmc1.jpg" width="400"> | <img src="./preview/lmc3.jpg" width="400"> |
| [🔌成熟&人性化的连接管理](#cmd-supplier) | [📢格式&当心密钥泄漏](#supplier-format) |

连接可通过 WebUI 的供应商模板编辑，也可使用 [#lmc 指令组](#cmd-supplier)管理。历史截图保留供指令参考，当前界面以模板配置为准。

| `失效？灵活切换` | `填错？便捷修改` |
| :---: | :---: |
| <img src="./preview/lmc2.jpg" width="400"> | <img src="./preview/lmc4.jpg" width="400"> |
| `#lmc to gb2`<br>#替换你的AstrBot唤醒词<br>lmc是连接管理指令组<br>to是切换子指令<br>gb2替换一个存在的<连接名> | 🔍️你可以先使用`#lmc <连接名>`查看详情 |

| `能改什么模型？从接入点获取` | `密钥有效性检查` |
| :---: | :---: |
| <img src="./preview/lmc5.jpg" width="400"> | <img src="./preview/lmc6.jpg" width="400"> |
| 🛑规则过滤生图模型<br>bb替换一个存在的<连接名> | 🪧基于模型获取实现，简易但无成本 |

### 精心打磨的提示词管理系统
| `带排序&预览的详细列表` | `太长不看？来个省流版` |
| :---: | :---: |
| <img src="./preview/lmp1.jpg" width="400"> | <img src="./preview/lmp2.jpg" width="400"> |
| 🦒分段逻辑，应对消息长度限制 | [🧀对小仓鼠友好](#cmd-prompt) |

| `搜索功能，大量预设不再头痛` | `智能查重，守护你的预设数据` |
| :---: | :---: |
| <img src="./preview/lmp4.jpg" width="400"> | <img src="./preview/lmp3.jpg" width="400"> |
| 贯彻始终の逻辑如一<br>查`#lmc <名>`<br>增`#lmc <名>:[词]`<br>搜`#lmc :[词]` | 🙅拦截重名、重复内容 |

### 先进的变量&参数系统
| `配套的调试模式` | `在预设里使用聊天环境的变量` |
| :---: | :---: |
| <img src="./preview/p1.jpg" width="400"> | <img src="./preview/p2.jpg" width="400"> |
| `#lmc d`<br>🧐观察被发送给供应商的最终提示词 | [✍ 还在手动修改？](#-动态变量) |

| `参数开关的高灵活性` | `说明书` |
| :---: | :---: |
| <img src="./preview/p3.jpg" width="400"> | <img src="./preview/p4.jpg" width="400"> |
| [📏由用户选择生成效果](#-参数详解) | [🛟面向用户的帮助](#help-menu) |

### 提示词修改苦手？
| `调用LLM润色提示词` | `预设/参数值选择你的优化策略` |
| :---: | :---: |
| <img src="./preview/lmo1.jpg" width="400"> | <img src="./preview/lmo2.jpg" width="400"> |
| [🔗 跳转指令](#cmd-optimize) | 🌟统一CRUD使你也能享受<br>`#lmp` 下的便捷子指令 |

## 🎮 指令大全

插件默认自定提示词图生图前缀为 `lmi`（可在配置中修改）
<br>'#'指代你实际的AstrBot唤醒词，在插件提示信息中已作自动获取处理<span id="help-menu"></span>

| 指令 | 描述 |
| :--- | :--- |
| `#lmh` | 基本帮助菜单 |
| `#lmh 参数` | 参数使用帮助 |
| `#lmh 变量` | 变量使用帮助 |

### 🖼️ 基础绘图

| 指令 | 描述 | 示例 |
| :--- | :--- | :--- |
| `#lmt <生图预设名>/[描述]` | **文生图**  | `#lmt 一个在雨中哭泣的少女 --ar 16:9` |
| `#lmi <生图预设名>/[描述]` | **图生图** <br>若未 带图/引图/@ 则默认使用用户头像 | (图) `#lmi 把头发变成银色 --up` |
| `#<生图预设名>` | 使用预设快速图生图 | `#生日` |

### ⚙️ 管理&配置

*   **供应商**:<span id="cmd-supplier"></span>

| 指令 | 描述 |
| :--- | :--- |
| `#lmc` | 查看当前模型连接状态 |
| `#lmc to <连接预设名>` | 切换后端连接预设 |
| `#lmc ren <旧名> <新名>` | 重命名连接预设（仅管理） |
| `#lmc add <连接预设格式>` | 添加新的连接预设（仅管理） |
| `#lmc del <连接预设格式>` | 删除连接预设（仅管理） |
| `#lmc <连接预设名> <可配置项> <值>` | 修改连接预设配置（仅管理） |

`<连接预设格式>:`<连接预设名> <供应商类型(google/openai)> <接入点> <模型名> [密钥1],[密钥2]<span id="supplier-format"></span>
<br>`<可配置项>`:api_type(供应商类型)、api_url(接入点)、model(模型名)
<br>⚠修改<连接预设名>请使用 #lmc ren ；管理[密钥]请使用 [#lmk 指令组](#cmd-keys)

*   **提示词**:<span id="cmd-prompt"></span>

| 指令 | 描述 |
| :--- | :--- |
| `#lmp` | 带预览的详情列表 |
| `#lmp l` | 紧凑视图的列表 |
| `#lmp <生图预设名>` | 查看提示词详情 |
| `#lmp <生图预设名>:[提示词]` | 添加/覆盖生图预设 |
| `#lmp :[关键词]` | 在预设中搜索 |
| `#lmp ren <旧名> <新名>` | 重命名生图预设（仅管理） |
| `#lmp del <生图预设名>` | 删除生图预设（仅管理） |

*   **提示词优化**:<span id="cmd-optimize"></span>

| 指令 | 描述 |
| :--- | :--- |
| `#lmo` | 带预览的优化预设列表 |
| `#lmo l` | 紧凑视图的列表 |
| `#lmo <优化预设名>` | 查看提示词详情 |
| `#lmo <优化预设名>:[提示词]` | 添加/覆盖优化预设 |
| `#lmo :[关键词]` | 在预设中搜索 |
| `#lmo ren <旧名> <新名>` | 重命名优化预设（仅管理） |
| `#lmo del <优化预设名>` | 删除优化预设（仅管理） |

*   **数据**:<span id="cmd-data"></span>

| 指令 | 描述 |
| :--- | :--- |
| `#lm` | 聚合面板（签到&查次&排行） |
| `#lm @` | 查询指定用户次数（仅管理） |
| `#lm [次数] ` | 为当前群组增加次数（仅管理） |
| `#lm @ [次数]` | 为指定用户增加次数（仅管理） |

*   **密钥管理捷径（仅管理）**:<span id="cmd-keys"></span>

| 指令 | 描述 |
| :--- | :--- |
| `#lmk` | 查询当前预设key列表 |
| `#lmk <连接预设名>` | 查询指令预设key列表 |
| `#lmk [key1] [key2]...` | 为当前预设增加key |
| `#lmk <连接预设名> [key1] [key2]...` | 为指令预设增加key |
| `#lmk del [序号n]...` | 删除当前预设的第n个key |
| `#lmk del <连接预设名> [序号n]...` | 删除指令预设的第n个key |

### 🛠️ 参数详解

在生图指令后追加以下参数，精确控制生成效果
格式：<基础绘图指令> --参数A 参数A的值 --参数B 参数B的值 ...
部分参数存在缺省值，可省略参数值

| 参数名 | 可用参数值 | 描述 |
| :--- | :--- | :--- |
| `--a [提示词]` | 文字，变量 | 在生图提示词末尾追加提示词，智能处理符号 |
| `--ar [比例]` | 1:1, 2:3, 3:2, 4:3, 3:4, <br>5:4, 4:5, 16:9, 9:16, 21:9 | 设置画面比例，默认自动 |
| `--r [尺寸]` | 1K, 2K, 4K；Images 还支持 auto、1024x1536 等 | 设置分辨率质量（耗次↑耗时↑），默认1K |
| `--s [布尔值]` | true, false | **联网搜索** (Google Grounding)，让 AI 搜索最新信息辅助绘图，默认false |
| `--t [布尔值]` | true, false | **思维链** (Thinking)，展示模型的思考过程（若兼容），默认false |
| `--up [策略]` | <优化预设名>, "你的修改意见" | **提示词优化**，默认使用default优化 |
| `--to [秒]` | 正整数 | 设置超时；缺省使用连接设置中的 timeout |
| `--params <JSON>` | JSON 对象 | 请求级扩展参数，如 `{"quality":"low","seed":42}` |
| `--negative <文字>` | 负面提示词 | 提供 `{{negative_prompt}}` 模板值，不自动向所有模型发送 |
| `--steps <整数>` | 正整数 | 提供 `{{steps}}` 模板值，默认20 |
| `--q <用户>` | @用户, QQ号 | 指定用户信息变量获取的目标对象，默认自己 |

### 🥷 动态变量

在 提示词/参数 `--a` /预设 中使用以下变量，进行生成前会自动解析和替换

### 聊天

在不使用--q进行指令时，默认使用发送者的用户信息

| 变量 | 描述 |
| :--- | :--- |
| `%un%` | 昵称 |
| `%run%` | 当前群聊内随机一名幸运群友的昵称 |
| `%uid%` | QQ 号 |
| `%age%` | 年龄 |
| `%bd%` | 生日 |
| `%g%` | 当前群聊名称 |

### 随机

| 变量 | 描述 |
| :--- | :--- |
| `%r:A\|B\|C%` | 从 A、B、C 中随机选择一个 |
| `%rn:整数下限-整数上限%` | 指定范围内的随机整数 |
| `%rl:[长度n]%` | n位随机大小写字母 |
| `%rc%` | 随机颜色 (Red/Blue/Green...) |

### 日期

| 变量 | 描述 |
| :--- | :--- |
| `%d%` | 当前日期，MM月DD日 |
| `%t%` | 当前时间，hh:mm:ss |
| `%wd%` | 星期x |

### 预设填空(%p%)

在预设中写入 `画一个%p%的猫` -> 
调用时使用指令：`#猫预设 --p 飞翔` -> 
最终解析为 `画一个飞翔的猫`
（支持 `%p2%`, `%p3%` 等多个槽位）

## 🔧 配置详解

### 基础设置 (Basic Config)
插件的基础触发方式与调试选项。

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `prefix` | boolean | `true` | **指令前缀校验**。<br>开启后，指令必须以 `#` 或 `@机器人` 开头才能触发，有效防止日常聊天误触。 |
| `extra_prefix` | string | `"lmi"` | **自定义生图前缀**。<br>用于触发自定义 Prompt 模式。例如设置为 `lmi`，则用户发送 `lmi <描述>` 即可直接调用。 |
| `debug_prompt` | boolean | `false` | **调试模式**。<br>开启后仅输出构建好的最终提示词，**不进行**实际生图请求，用于排查提示词构建问题。 |

### 连接&网络 (Connection Config)
配置绘图 API 的连接方式、代理及超时设置。

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `current_preset_name` | string | `"GoogleDefault"` | **当前使用的连接预设**。<br>需填写下方 `connection_presets` 中已存在的 `name` 字段值。 |
| `connection_presets` | template_list | `[...]` | **供应商连接预设**。选择协议模板，填写地址、模型、密钥及 JSON 扩展参数。兼容旧 JSON 字符串列表，切换与修改需要管理员权限。 |
| `timeout` | number | `300` | **请求超时时间(秒)**。<br>API 请求的最大等待时间。复杂生图模型建议设置在 120 秒以上。 |
| `use_proxy` | boolean | `false` | **启用网络代理**。<br>如果服务器无法直接访问国外 API，请开启此项。 |
| `proxy_url` | string | `""` | **代理服务器地址**。<br>格式示例: `http://127.0.0.1:7890` 或 `http://user:pass@host:port`。 |

### 生图&优化 (Generation Config)
管理生图触发词、提示词优化模型及预设。

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `prompt_list` | list | `["生日..."]` | **触发词映射列表**。<br>格式为 `触发词:提示词`。建议使用 `#lm添加` 指令动态管理。 |
| `prompt_enhance_provider_id` | string | `""` | **提示词优化模型供应商**。<br>选择一个 LLM 用于扩写和优化用户的简单提示词。留空则使用当前会话默认模型。 |
| `prompt_enhanced_model` | string | `""` | **指定优化模型名称**。<br>可选。强制指定上述供应商的具体模型名（不填则使用该供应商的默认模型）。 |
| `optimizer_presets` | list | `[...]` | **优化系统预设**。<br>用于 `--up` 参数。格式为 `预设名:SystemPrompt`。建议使用 `#lm优化` 指令管理。 |

### 权限&限额 (Permission Config)
设置黑白名单及使用频率限制。

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `enable_rate_limit` | boolean | `true` | **启用限流窗口**。<br>开启后，将限制单会话在周期内的最多请求数（默认 3次/min）。 |
| `rate_limit_period` | number | `60` | **限流窗口期**。<br>计算限流次数的每个周期的时长（秒）。 |
| `max_requests_per_group` | number | `3` | **窗口期请求上限**。<br>每个周期内允许的最大请求数。 |
| `enable_user_limit` | boolean | `false` | **启用个人次数限制**。<br>开启后，将独立计算每个 QQ 号的使用次数。 |
| `enable_group_limit` | boolean | `false` | **启用群组次数限制**。<br>开启后，将计算群内所有成员的总使用次数。 |
| `user_whitelist` | list | `[]` | **用户白名单**。<br>【只允许】列表内的 QQ 号使用。留空则对所有人开放（黑名单优先级更高）。 |
| `user_blacklist` | list | `[]` | **用户黑名单**。<br>【禁止】列表内的 QQ 号使用。优先级最高。 |
| `group_whitelist` | list | `[]` | **群聊白名单**。<br>【只允许】列表内的群号使用。留空则所有群可用。 |
| `group_blacklist` | list | `[]` | **群聊黑名单**。<br>【禁止】列表内的群号使用。 |

### 签到&次数 (Checkin Config)
配置每日签到奖励机制。

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `enable_checkin` | boolean | `false` | **开启每日签到**。<br>开启后，用户可使用 `#lm签到` 获取生图次数。 |
| `enable_random_checkin` | boolean | `false` | **开启随机奖励**。<br>开启：奖励为 `1` ~ `最大值` 的随机数；关闭：使用下方固定奖励。 |
| `checkin_fixed_reward` | number | `3` | **固定奖励次数**。<br>关闭随机奖励时的固定赠送次数。 |
| `checkin_random_reward_max` | number | `5` | **随机奖励最大值**。<br>开启随机奖励时，用户可能获得的最高次数。 |

## 🔥 核心优势

在众多绘图插件中，为什么选择“香蕉忍法帖”？基于源码实现的硬核特性：

### 🛡️ 企业级连接管理与密钥轮询 (`Connection Manager`)
告别单纯的 Key 报错。内置智能 `APIClient`，支持**多 Key 自动负载均衡**：
- **智能重试&熔断&冷却**：自动识别 429 (Rate Limit)、402 (额度耗尽) 和 401 (鉴权失败)。
- **按错误切换**：明确的认证、限流等拒绝响应可切换 Key；超时、成功但无图、结果下载失败不会自动重新生成，以降低重复计费风险。
- **多后端预设**：支持通过指令 `#lmc` 热切换不同的后端模型配置（如从 Google 切换至 OpenAI 兼容接口），无需重启 Bot。

### ⚡ 统一且极简的指令风格 (`Unified & Minimalist`)
不仅功能强大，交互设计更追求直觉与效率，大幅降低记忆成本：
- **一致的交互逻辑**：所有管理系统均以 `#lm` 为前缀（如 `#lmc` 连接、`#lmp` 预设、`#lmk` 密钥），且全部遵循统一的 `list` / `add` / `del` / `ren` 标准化 CRUD 操作范式。学会管理预设，就等于学会了管理连接与密钥。
- **极速短参数**：精心设计的参数缩写（如 `--s` 搜索、`--ar` 比例、`--up` 优化、`--q` 指定对象），让复杂的专业生图参数输入变得如聊天般自然流畅。

### 🧬 动态提示词变量引擎 (`Variable Engine`)
支持在提示词中使用动态逻辑，让每一次生成都独一无二：
- **随机化**：`%r:白丝|黑丝%`（随机选项）、`%rn:1-100%`（随机数）、`%rl%`（随机字母）。
- **用户信息注入**：`%un%`（用户昵称）、`%age%`（年龄）、`%bd%`（生日），实现对象信息感知的指令。
- **自定义填空**：支持预设参数化（如预设中有 `%p1%`，用户调用时可用 `--p1 值` 动态填入）。

### 🧠 LLM 提示词润色 (`Prompt Enhancer`)
不仅仅是拼接字符串。插件利用 AstrBot 的上下文 LLM 能力：
- 支持使用指令 `--up` 调用大模型对用户的简单描述进行扩写、优化和润色。
- 支持自定义优化策略（Prompt Engineering 预设）。

### 💰 完善的经济与风控系统 (`Economy & Quota`)
内置 `StatsManager`，提供精细化的权限管理：
- **混合配额**：支持“个人每日配额”与“群组共享配额”双轨制。
- **防刷屏风控**：基于滑动窗口的群组速率限制（Rate Limiting），防止高频请求导致的风控。
- **签到与排行**：自带签到系统与每日活跃排行榜（个人榜/群组榜）。

## ✔ 计划清单

**欢迎 ISSUES/PR 功能建议可能会看喜好加 初心是自用**

### 第一序列
* ~~撤回功能（生成后撤回等待词，定时撤回图片）~~
* ~~关键词搜索预设~~
* ~~获取接入点模型列表~~
* ~~简易的key有效性检查（无成本，基于/models）~~
* ~~更新README~~
* 临时调试参数
* 批量重命名/删除
* ~~改进掩码机制~~
* 反推提示词
* 会话式采集，作为移动端多图的一种fallback
* ~~#lmc修改后像#lmk一样展示修改效果~~
### 第二序列
* 映射词
* 透明处理（参考 bvzrays/astrbot_plugin_qqgal）
参考 piexian/astrbot_plugin_gemini_image_generation 引入先进处理：
* 添加gemini的openai方式作为fallback
* ~~OpenAI 兼容接口下的传参（extra_body / --params）~~
* ~~为头像获取引入备用方法~~
* 视觉裁切
### 第三序列（瞎想！不一定能做也不一定会做）
* 引入api支持，作为变量或输入图
* 占位符-上下文总结
* 占位符-预设的图片模板

🫸🏻 暂不考虑做工具调用支持，本身该插件的灵活&强大在使用自然语言时几无发挥余地
<br>🔧 且过多画图插件都喜欢塞个工具调用，这在使用同类插件时引入了【冗余&冲突】，和我的插件宗旨相悖

## ❓ 常见问题

### 关于zAI
zai.is又更新了，方法又失效了QwQ
~~感谢项目 WangYiHeng-47/zai.is- ,我参考之后悄咪咪的把2api和图生图接口搓了出来~~
~~<br>你需要在zai适配器的连接配置里填入你的discord token作为key~~
~~<br>0.3.8更新-gif模式也支持了（使用参数--g）~~
~~<br>0.4.0更新-全自动获取和更新zai凭证~~
~~<br>有个小毛病，刚获取凭证的一分钟似乎必定触发空回，暂时没有头绪~~

### 关于discord token
~~Discord Token 在 Discord 登录后，携带 /api 请求的 Authorization 字段中找到~~
~~<br>用以discord自动化登录，仅保存在本地，请自己做好服务器的安全防护~~

```
.../data/plugin_data/astrbot_plugin_bananic_ninjutsu/
.../data/plugins/astrbot_plugin_bananic_ninjutsu/providers/
```

## 🤝 友情鸣谢

Gemini Image https://github.com/railgun19457/astrbot_plugin_gemini_image/
<br>Gemini Image Generation https://github.com/piexian/astrbot_plugin_gemini_image_generation
<br>zai.is2api https://github.com/Futureppo/zai.is2api
<br>他们的项目给予了我很多灵感和先进实现作为参考

<br>AstrBot https://github.com/AstrBotDevs/AstrBot 我的Bot启蒙导师
<br>Gemini(cli) https://github.com/google-gemini/gemini-cli 赛博大善人，代码审阅极大降低了我的工作量

## 🌳 目录结构
```
astrbot_plugin_bananic_ninjutsu/
├── handlers/                 # [接口层] 控制器
│   ├── __init__.py
│   ├── workflow.py               # 处理 /文生图 等生图指令，调用Service，发送结果
│   ├── management.py             # 处理 /lm次数 /lm连接 等管理指令
│   └── platform.py               # 封装 AstrBot，aiocqhttp，OneBot的特有方法
│
├── services/                 # [应用层] 编排业务流程
│   ├── __init__.py
│   ├── generation.py             # 生图：检查配额->选Key->调API
│   ├── config.py                 # 配置：增删改查预设
│   ├── stats.py                  # 配额：签到、统计、限额、限流
│   └── resource.py               # 资源调度&缓存清理
│
├── domain/                   # [领域层] 业务规则 & 数据模型
│   ├── __init__.py
│   ├── model.py                  # 定义 dataclass
│   ├── prompt.py                 # 提示词解析、变量替换
│   └── quota.py                  # 使用权限
│
├── providers/                # [通信层] API 适配
│   ├── __init__.py
│   ├── base.py                   # API 基类
│   ├── manager.py                # 密钥 & Client 管理
│   ├── openai.py                 # Chat、Images 与原生 xAI/Seedream 编辑
│   └── google.py                 # google
│
├── utils/                    # [工具层] 辅助方法
│   ├── __init__.py
│   ├── parser.py                 # 参数解析
│   ├── image.py                  # 图像处理
│   ├── storage.py                # KV 协议与旧 JSON 只读迁移
│   └── result.py                 # 封装 Result 对象
│
├──_conf_schema.json          # 插件配置模板
├── views.py                  # [视图层] 将 Result 对象转换为用户可读的字符串
└── main.py                   # →→→插件入口←←← 负责指令路由、依赖注入 (DI)

```

---

<div align="center">
Made with 🍌 by LilDawn
</div>