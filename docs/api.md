# 服务 API

[返回首页](../README.md) · [部署与权限](deployment.md) · [配置](configuration.md)

默认服务根地址为 `http://127.0.0.1:7860`。下表路径均相对于 `/api/v1`。运行时可在 `/docs` 查看 OpenAPI。服务身份由网络连接、配置的令牌和浏览器会话共同决定。

## 提交与跟踪

以下请求使用脚本 Bearer 认证。先配置好服务端的 `research` 服务，并在客户端设置 `PDFTRANS_TOKEN`。免登录的本机脚本可省略 Authorization 头。

```sh
base=http://127.0.0.1:7860/api/v1
curl --fail-with-body "$base/jobs" \
  -H "Authorization: Bearer $PDFTRANS_TOKEN" \
  -H 'Idempotency-Key: example-paper-1' \
  -F 'file=@paper.pdf;type=application/pdf' \
  -F 'batch_id=examples' \
  -F 'options={"profile":"research","lang_in":"en","lang_out":"zh-CN","pages":"1,3-5","output":"both","strict":true}'
```

提交成功返回 HTTP 202 和任务完整快照，包括 `id`、`seq`、`status`、`options`、`profiles`、`input_manifest`、`usage`、`warnings`、`summary`、`manifest` 和 `page_map`。将返回的 `id` 保存到 shell 变量 `job` 后即可订阅进度和下载。

```sh
curl -N -H "Authorization: Bearer $PDFTRANS_TOKEN" "$base/jobs/$job/events"
curl -H "Authorization: Bearer $PDFTRANS_TOKEN" -H 'Last-Event-ID: 2' \
  -N "$base/jobs/$job/events"
curl --fail-with-body -H "Authorization: Bearer $PDFTRANS_TOKEN" \
  "$base/jobs/$job/artifacts/mono" -o translated.pdf
```

- 每次 multipart 请求包含一个 `file`。可附加一个 `glossary` CSV、一个 JSON 字符串 `options` 和一个 `batch_id`。默认文件限制为 256 MiB 和 4 MiB。批次标识允许英文字母、数字、下划线和连字符，长度不超过 100。
- 可选 `Idempotency-Key` 最多 200 个字符。在相同角色的共享范围内，用相同键重复提交相同 PDF、词表及规范化选项会得到原任务。改变文档或选项会得到 409。客户端为每份新文档生成独立随机键，网络重试复用原键。
- `options` 支持 `profile`、`lang_in`、`lang_out`、`pages`、`only_selected`、`output`、`dual_layout`、`translation_first`、`ocr`、`strict`、`no_cache`、`extract_terms`、`term_profile`、`pages_per_part`、`min_text_length`。省略语言和服务时继承服务端默认设置。只允许引用已配置的服务名。
- `output` 可取 `mono`、`dual`、`both`，`dual_layout` 可取 `side_by_side`、`alternating`，`ocr` 可取 `off`、`auto`、`on`。页码范围支持 `1,3-5,8-` 或 `-3`。`only_selected` 为假时保留未选页。
- 有结束页的区间按页码排序并合并重复、重叠和相邻区间。`3,1-2,3` 与 `1-3` 具有相同的请求摘要。`8-` 这样的范围保留起点，打开文件后再检查边界。
- SSE 每帧 `data` 是完整任务快照，`id` 为该任务的递增事件序号。从最新快照开始或通过 `Last-Event-ID` 请求后续记录。若客户端写入阻塞超过 10 秒，服务断开流，客户端可重连。关闭页面不会取消任务。
- `queued → running → completed / failed` 为常见路径。排队任务可直接取消，运行中的任务经 `cancelling` 进入终态。`interrupted` 表示执行环境意外中断。系统不会自动重跑已执行的任务。

## 路由

| HTTP 方法与路径 | 行为 |
| --- | --- |
| `GET /system` | 版本、默认选项、上传限制、Worker 就绪状态、代次和实际执行提供程序 |
| `GET /providers` | 适配器、预设和配置 JSON Schema |
| `GET /profiles` | 已批准的服务及 `has_api_key`，不会返回密钥或已配置的变量名 |
| `GET /jobs?limit=100` | 按创建时间及任务 ID 倒序，单次最多 500 条，可按 `batch_id` 过滤。下一页传 `before_id=<上页最后一个任务 ID>`，翻页期间新增任务不会挤占旧记录 |
| `POST /jobs` | 单 PDF 提交 |
| `GET /jobs/{id}` | 任务详情、段落核验、逐项账单 |
| `GET /jobs/{id}/events` | 原生 SSE 事件流 |
| `POST /jobs/{id}/cancel` | 本机管理员请求取消，已终结时返回当前快照 |
| `POST /jobs/{id}/retry` | 本机管理员复制原件、重新解析凭证并创建带 `retry_of` 的新任务。支持 `Idempotency-Key` |
| `GET` 或 `HEAD /jobs/{id}/artifacts/{kind}` | `source`、`mono`、`dual` 或 `glossary`，仅限已提交且有效的清单。PDF 支持 `?inline=true` 和 Range |
| `GET /batches/{batch_id}` | 整批任务数、各状态的数量、可下载数量、有告警的任务数和分项用量。包括同批次的重试记录，无列表条数限制 |
| `GET /batches/{batch_id}/archive` | 按任务编号分目录打包已完成的有效产物 |
| `PUT /profiles/{name}` | 本机管理员新增或完整替换服务 |
| `DELETE /profiles/{name}` | 本机管理员删除服务 |
| `POST /profiles/{name}/test` | 本机管理员显式发送短句，共用 Worker 配额，可能计费 |
| `GET /cache` | 本机管理员查看缓存统计 |
| `POST /cache/clear` | 本机管理员清空缓存并等待内存失效确认 |
| `POST /cache/vacuum` | 本机管理员在 Worker 空闲时回收数据库空间 |

`summary.failed` 为 `null` 表示无法完整核验。使用 `summary.failed_ids` 和 `warnings` 查看具体失败段落或缺失证据。`usage` 按 `main`、`term`、`fallback` 和 `retry` 统计实际请求与用量，另含 `unknown_usage` 和 `cache_hits`。供应商未提供的 token 或字符用量无法据此估算费用。

`cache_hits` 统计本地复用的回调次数，包含单段、整批和自动术语提取。整批命中只计一次，不能按段数推算命中率。服务端报告的 `cached_tokens` 与本地命中分别统计。提交 `no_cache=true` 时，正文与术语都会绕过本地复用，仍可收到供应商报告的缓存输入量。详见[用量说明](tokens.md#如何读用量)。

`summary.style_issues`、`summary.formula_issues` 和 `summary.unchanged_ids` 分别记录样式核对失败、公式丢失和服务原样返回的段落。`0:3:8` 表示第一个分卷、原文第 3 页、段落编号 8。单个专名原样返回计入 `skipped`。若有原样返回且没有任何译出段落，核验器会报告 `translation_unchanged`。普通模式可同时返回产物与 `style_lost`、`formula_lost` 等告警。严格模式遇到这些问题会返回 `failed` 和空产物清单。强制 `ocr=on` 会关闭引擎的富文本翻译及对应核验。

产物清单给出 `kind`、`filename`、`size` 和 `pages`。页码映射示例为 `{"source_page":3,"artifact_kind":"dual","artifact_page":2,"side":"right"}`，表示原文第 3 页的译文在双语文件第 2 页右侧。没有可靠映射时只提供独立阅读。下载使用 `Range: bytes=0-131071` 可获得 206，超出文件范围为 416。下载期间及释放后的短时间内保留文件，便于连续分段读取。

### 安全地重试任务

每次主动重译应生成新的 `Idempotency-Key`。如果网络中断或未收到确认，请使用相同原任务 ID 和相同键再次发起请求。已提交的重试会返回先前创建的任务，即使原件随后已经过期。新建重试仍需要有效的原件。复用上传请求的键，或将同一个键用于另一个原任务，会返回 409。省略键时，每次成功请求都会新建一个任务。

如果服务端点或模型改变，响应为 409，正文含 `previous` 与 `current`。核对差异并同意后，沿用这次重试的键，添加 `?confirm_change=true` 再次提交。网页会在当前工作区内保留尚未收到确认的键，刷新页面会丢失该临时状态。遇到这种情况，请先查看任务历史。

不存在的资源返回 404，过期任务返回 410，超限返回 413，无效参数返回 422。

## 登录与配置写入

浏览器向 `POST /session` 提交 `{"token":"…"}`，必须携带和页面同源的 Origin。免登录的本机界面提交空字符串即可。服务设置 HttpOnly Cookie，返回 `role`、`csrf` 和 `shared`。后续写请求携带 Origin、Cookie 和 `X-CSRF-Token`。`GET /session` 查看当前会话，`DELETE /session` 注销。SSE、下载与 API 使用同一鉴权规则。脚本使用 `Authorization: Bearer …`，不要将令牌写入查询字符串。

管理员可通过 `PUT /profiles/research` 发送下列 JSON。替换引用使用 `replace` 与变量名。保留引用使用 `{"action":"keep"}`，清除使用 `{"action":"clear"}`。请勿在 `profile` 中提交凭证字段。

```json
{
  "default": true,
  "profile": {
    "provider": "openai_compatible",
    "preset": "deepseek",
    "options": {"thinking_mode": "disabled"}
  },
  "key": {"action": "replace", "api_key_env": "DEEPSEEK_API_KEY"}
}
```
