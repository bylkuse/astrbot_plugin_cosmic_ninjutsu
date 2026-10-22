# 供应商兼容性与 v0.5.0 验证记录

## 协议选择

| 类型 | 请求协议 | 范围 |
| --- | --- | --- |
| `google` | Gemini `generateContent` / `streamGenerateContent` | 保留 Gemini 多模态生图、搜索与思考参数；不是 Vertex Imagen |
| `openai` | `/chat/completions` | 保留 Chat 多模态网关；旧 `/images/*` URL 自动走 Images |
| `openai_images` | 文生图 `/images/generations`，编辑 `/images/edits` | OpenAI 与统一 Images 网关；支持基础地址或完整端点、自定义 `/api/v3` 前缀 |

Images 网关编辑默认采用 multipart，多图使用 `image[]`；原生 `api.x.ai` 编辑使用 JSON `image` 对象，原生 `*.volces.com` Seedream 使用 JSON `/images/generations` 加 `image` 数组。后两者已通过本地 HTTP 契约测试，未使用原生账户进行线上测试。其他域名的协议不能仅凭模型名推定。

OpenAI Images 返回的全部 `data` 项都会解析，兼容 URL、base64 和 Chat 多模态图片。供应商凭证不会随图片 URL 下载发送。成功后下载失败、网络超时和空图片响应不自动重新提交生成；明确的认证、余额、限流或服务拒绝响应允许在有限 Key 范围内切换。

## 七模型网关实测

2026-10-22 在用户指定网关每个模型仅发送一次最小文生图请求：`n=1`、`size=1024x1024`、相同简单绘图提示。此表记录单次结果，不代表长期可用性。

| 网关模型 ID | 文生图结果 | 耗时 | 返回图片项 |
| --- | --- | --- | --- |
| `grok-imagine-image-2.0` | HTTP 200，返回图片 URL | 58.04 秒 | 1 |
| `gpt-image-2.5` | HTTP 200，返回 base64/URL | 47.25 秒 | 1 |
| `z-image-turbo` | HTTP 503 `model_not_found`，网关 task 插件无启用通道 | 0.07 秒 | 0 |
| `imagen-4` | 单次等待 150 秒超时，未重复提交 | 150.03 秒 | 未确认 |
| `nai-diffusion-4-5-full` | HTTP 200，返回 base64/URL | 22.26 秒 | 1 |
| `FLUX.2-dev` | HTTP 200，返回 URL | 18.41 秒 | 2 |
| `seedream-5.0-lite` | HTTP 200，返回 URL | 23.58 秒 | 2 |

文生图记录确认响应含图片引用；未逐一下载所有 URL。改造后的 Provider 另用 `gpt-image-2.5` 进行一次真实图生图：本地参考图、multipart、`quality=low`，56.26 秒成功，完整解码 **1 张 944474 字节**图片。其余模型的编辑能力及专属扩展参数未逐项线上测试。

`z-image-turbo` 需要网关管理员启用通道。`imagen-4` 需要排查网关路由、上游执行时间和账户状态；超时不证明模型不支持，也不证明上游没有计费。

## 官方文档核对与参数边界

官方 API 与聚合网关的模型 ID、字段和响应可能不同。默认预设保留用户给出的七个 ID，不把未知字段强制添加到每个请求。

| 模型系列 | 官方核实内容 | 本插件用法 |
| --- | --- | --- |
| xAI Grok Imagine 2.0 | 官方确有 `grok-imagine-image-2.0`；支持 `aspect_ratio`、`resolution`、`quality`；原生编辑使用 JSON image 对象 | Images；`--ar` 映射 `aspect_ratio`，非默认 `--r` 映射 `resolution`；`quality` 用扩展参数 |
| GPT Image 2.5 | 官方文档列 `gpt-image-2.5-sunburst` 与 `gpt-image-2.5-flare`；网关 `gpt-image-2.5` 为其自定义 ID | Images，支持质量、尺寸、输出格式与压缩等扩展；不强塞 `response_format`。2.x 尺寸映射按 3840 边长/8.2944MP 上限和16像素对齐 |
| Z-Image-Turbo | 官方开源模型示例 `num_inference_steps=9`、`guidance_scale=0.0`；编辑是独立 Z-Image-Edit 模型 | 网关 Images；是否把 steps/scale 翻译为上游参数由网关决定 |
| Imagen 4 | Vertex 原生 ID 如 `imagen-4.0-generate-001`，使用 `:predict`、`instances`、`parameters`；Gemini API Imagen 页面已提示模型关闭并迁往 Nano Banana | `imagen-4` 仅网关 Images。Google 类型明确拒绝 Imagen，未实现 Vertex 项目/地区/IAM 认证流程 |
| NovelAI V4.5 Full | 官方产品文档确认 V4.5 Full/Curated、负面提示词、采样器、步数与 Guidance/Rescale | 网关 Images；未声称实现 NovelAI 原生 API 字段、ZIP 响应或原生认证 |
| FLUX.2 [dev] | 官方列出开发权重与多参考图能力；原生 BFL 接口和本地推理不同于 OpenAI Images | `FLUX.2-dev` 为网关 ID；未实现 BFL 原生异步轮询接口 |
| Seedream 5.0 Lite | 火山原生 ID 如 `doubao-seedream-5-0-lite-260128`；`size`、`output_format`、`watermark`、`response_format`、组图参数；图像单 URL 或 URL 数组 | 网关用给定 ID；原生火山域名使用 `/api/v3/images/generations` JSON，默认2K，不传 OpenAI `n`，组图通过 `sequential_image_generation_options.max_images` |

原生 GPT Image 的 `--r 4K --ar 16:9` 映射为 `3840x2160`，4K 正方形映射为 `2880x2880`；这是该模型限制下的映射。显式像素尺寸及其他模型的参数合法性仍由上游验证。

## 配置与请求参数

```json
{
  "__template_key": "openai_images",
  "name": "Images",
  "api_type": "openai_images",
  "api_url": "https://your-gateway.example/v1",
  "model": "gpt-image-2.5",
  "stream": "off",
  "api_keys": [],
  "extra_body": {"quality": "low"},
  "extra_headers": {}
}
```

`extra_body` 支持嵌套 JSON、数值、布尔值与列表。请求的 `--params` 深度合并并覆盖配置，`null` 删除最终字段。模板变量仅展开配置中的 `extra_body`；完整 `{{steps}}` 保留整数，`{{negative_prompt}}` 缺省为空值并移除。不要把模型不支持的字段一并发送。

```text
/lmc Images extra_body {"parameters":{"steps":"{{steps}}","negative_prompt":"{{negative_prompt}}"}}
/lmt 城堡 --negative 模糊 --steps 24 --params {"parameters":{"seed":42}}
```

以上 `parameters` 仅示范映射方式，需依网关文档替换。`--s`、`--t` 只映射 Gemini 原生能力，其他协议不会伪造同名支持。模型列表取消固定关键词过滤，避免隐藏 Imagen、NAI、Z-Image、Seedream。

`extra_headers` 不允许覆盖 Authorization、x-goog-api-key、Content-Type、Cookie、Host、Content-Length。连接详情仅展示扩展参数名称，密钥重复提示不回显原文。`api_keys` 标注 `secret`；支持该功能的较新 AstrBot WebUI 会遮罩，AstrBot 4.10.4 的旧界面不保证遮罩。

请求额度按**最终请求数量 × 尺寸系数**计算，覆盖 `n`、`sampleCount`、宽高、`imageSize`、`resolution` 与 Seedream 最大组图数量；默认系数1，2K为2，4K为4，像素最长边超过1536取2、超过2560取4。`--r` 的尺寸档位保留为逐张最低系数。上游额外赠送图片不追加扣款。这个次数系统与供应商实际货币账单独立。

## 迁移、存储与运行检查

- 最低 Python 3.12、AstrBot 4.10.4，后者引入 `template_list`。
- 官方 v4.10.4 配置完整性检查不遍历列表元素，所以旧 JSON 字符串连接能进入插件并迁移，模板内自由 `dict` 参数也会保留。
- 配置继续用 `AstrBotConfig.save_config()` 以同步 WebUI；运行数据用插件的 `get_kv_data` / `put_kv_data`，键为 `stats:v1`。
- KV 记录缺失时只读导入四份旧 JSON，保留原文件；已有空 KV 记录也优先于旧文件。坏数据阻止初始化，避免清零覆盖。
- 生图与账户管理按用户/群组共享锁，余额和成功统计一次快照写入；写失败保留待重试修订，后台重试，退出时等待在途写和已进入的生成。
- 图片文件继续存储在插件数据目录 `cache/`；Key 冷却和滑动窗口留在内存，过期清理，不将字节数据塞进 KV。
- 移除未使用的 curl_cffi、JSON 写入器、死代码与旧 typing 用法；补 Python 3.12/3.13 CI。

本地验证使用 Python 3.13、AstrBot API 测试替身和本地 aiohttp 服务。测试覆盖 schema/迁移、命令兼容、HTTP JSON/multipart、SSE、错误分类、参数合并、额度、KV 并发与取消。尚未启动完整 AstrBot WebUI/真实 OneBot 会话做端到端验收。

```powershell
python -m pip install -r requirements-dev.txt
ruff check .
ruff format --check .
python -m pytest -q
```

## 来源

- [AstrBot 配置文档](https://docs.astrbot.app/dev/star/guides/plugin-config.html)、[存储文档](https://docs.astrbot.app/dev/star/guides/storage.html)
- [AstrBot 配置源码 v4.10.4](https://github.com/AstrBotDevs/AstrBot/blob/v4.10.4/astrbot/core/config/astrbot_config.py)、[插件加载源码](https://github.com/AstrBotDevs/AstrBot/blob/master/astrbot/core/star/star_manager.py)
- [OpenAI 图像生成](https://developers.openai.com/api/docs/guides/image-generation)
- [xAI 生成](https://docs.x.ai/developers/model-capabilities/images/generation)、[编辑](https://docs.x.ai/developers/model-capabilities/images/editing)
- [Z-Image-Turbo 官方模型说明](https://huggingface.co/Tongyi-MAI/Z-Image-Turbo/blob/main/README.md)
- [Vertex Imagen 生成](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/image/generate-images)、[Gemini Imagen 迁移提示](https://ai.google.dev/gemini-api/docs/imagen)
- [NovelAI 负面提示词](https://docs.novelai.net/en/image/undesiredcontent)、[步数与 Guidance](https://docs.novelai.net/en/image/stepsguidance)、[采样器](https://docs.novelai.net/en/image/sampling)
- [BFL FLUX.2 概览](https://docs.bfl.ai/flux_2/flux2_overview.md)
- [火山 Seedream](https://docs.volcengine.com/docs/ark/seedream-4-0-5-0?lang=zh)
