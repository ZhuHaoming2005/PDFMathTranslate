# 配置与翻译服务

[返回首页](../README.md) · [示例 TOML](config.example.toml) · [服务 API](api.md)

## 路径与优先级

`pdftrans profile list` 在空配置下会打印配置文件路径。默认路径由 platformdirs 决定，首次保存服务时创建。CLI 可用 `-c 文件路径` 或 `PDFTRANS_CONFIG` 指定配置文件，显式命令行路径优先。Python SDK 接受 `AppConfig` 实例。服务在启动时加载配置，运行中应通过本机管理界面或管理 API 修改服务。手工改 TOML 后请重启。

| 数据 | Linux 默认位置 | 使用方 |
| --- | --- | --- |
| 配置 | `~/.config/pdftrans/config.toml` | CLI、SDK、服务 |
| 任务与原件 | `~/.local/share/pdftrans/workspace/` | 仅服务，可用 `--workspace` 覆盖 |
| 译文缓存 | `~/.cache/pdftrans/translations.db` | CLI、SDK、服务各自的进程缓存共用这个文件 |
| 模型与字体 | `~/.cache/babeldoc/` | BabelDOC 原生缓存 |

macOS 和 Linux 的配置都默认为 `~/.config/pdftrans/config.toml`，可通过 `XDG_CONFIG_HOME` 更改。Windows 配置在 `%APPDATA%\pdftrans\config.toml`。Linux 的 XDG 变量也可更改工作区和译文缓存的默认位置。模型与字体始终使用引擎自身路径，可从 `pdftrans doctor` 查看。

## 保存服务

TOML 版本为 `schema_version = 1`。未知字段和不受支持的版本会报错。`[defaults]` 提供 `lang_in`、`lang_out`、`profile` 和 `term_profile`。首次添加的服务成为默认服务，也可以显式指定 `--default`。

```sh
pdftrans profile set cloud --preset deepseek --api-key-env DEEPSEEK_API_KEY \
  --qps 8 --concurrency 16 --timeout-sec 60 \
  --quota-group research --retry-limit 2 --retry-budget-sec 180 \
  --options '{"json_mode":true,"thinking_mode":"disabled"}'
pdftrans profile set mt --provider deepl --api-key-env DEEPL_API_KEY
pdftrans profile set compat --provider openai_compatible \
  --endpoint http://127.0.0.1:8080/v1 --model my-local-model
pdftrans profile test compat
pdftrans profile delete compat
```

`profile set` 保存一份完整配置。再次使用同名服务时，省略 `--api-key-env` 会保留旧引用，提供该选项会替换引用，`--clear-key` 会移除它。其余未给出的字段恢复默认值。变更端点时要同步核对密钥引用。配置和管理 API 使用环境变量名，不能填写密钥值。凭证由实际执行翻译的进程读取。修改系统环境变量后应重启服务。程序不会通过一次隐藏请求探测服务是否可用。

## 翻译服务与验证范围

下表记录已实现并通过本地协议测试的入口。真实引擎联调用本机的 OpenAI 兼容与 DeepL 模拟端点。没有使用付费账号做在线验证。模型可用性、区域权限、计费与上下文限制以供应商实际规则为准。

| `provider` | 配置要点 |
| --- | --- |
| `openai_compatible` | 设置 `preset` 或显式指定 `endpoint` 和 `model`。端点为基础 URL，适配器追加 `/chat/completions`。 |
| `deepl` | 默认 `https://api.deepl.com/v2`。Free 账号可显式用 `https://api-free.deepl.com/v2`。可选 `model` 映射到 `model_type`。 |
| `azure_openai` | 端点填资源根地址，`model` 填部署名，`options.api_version` 默认为 `2024-10-21`。 |
| `anthropic` | 原生 Messages API。指定模型，默认输出上限为 4096 tokens。 |
| `qwen_mt` | 指定专用翻译模型。发送原文和 `translation_options`。 |
| `azure_mt` | Translator Text 3.0，按资源类型提供 `options.region`。 |
| `tencent_mt` | 配置一个环境变量，其值按 `SecretId:SecretKey` 组成。请求使用 TC3 标准签名。默认区域 `ap-guangzhou`。 |
| `google` | Google Cloud Translation v2，使用云项目 API 密钥。 |
| `bing` | Microsoft Translator 的 Bearer 接口，需要使用方提供可用的访问令牌。没有自动取令牌或续期功能。 |

可用兼容预设为 `openai`、`deepseek`、`dashscope`、`gemini`、`siliconflow`、`zhipu`、`modelscope`、`grok`、`groq`、`ollama`。各预设的默认地址、模型和建议的变量名可从 [presets.py](../src/pdftrans/translators/presets.py) 或 `GET /api/v1/providers` 查看。请确认模型已在当前账号或本地推理服务中启用。

- DeepSeek 的 `thinking_mode` 有三种状态。省略时跟随服务，`enabled` 和 `disabled` 分别显式开启和关闭。只有开启时才发送 `reasoning_effort`。
- `json_mode = true` 允许适配器在引擎请求 JSON 且预设支持时发送格式参数。普通单段请求不强制 JSON。ModelScope 预设默认禁用此参数。
- `compact_json = true` 只删除 LLM 批量输入数组和固定 JSON 示例中字符串外的空白。保留原文内的空格、换行、转义、术语、示例内容、行号、版面类别、公式和样式。此选项默认关闭，网页中位于“重试、配额与模型参数”。它与 `json_mode` 分开设置。详见[输入量和复用条件](tokens.md)。
- `model_revision` 可标注同名模型的实际修订版。变更后会使用新的缓存键。
- `qps`、`concurrency`、`timeout_sec` 默认分别为 4、4、60。`retry_limit = 2` 表示至多额外重试两次，`retry_budget_sec = 180` 控制整体重试窗口。`options.http2` 默认为真，同时支持 HTTP/1.1。
- `options.context_tokens` 只限制实际发往翻译服务的请求。发送前检查引擎上报的段落 Token 数和提示词的 UTF-8 字节数。字节数保护无法替代供应商的精确分词计数。只调低这个上限，已验收的相同请求仍可命中缓存。
- 用同一账号的多个配置可以显式设置相同的 `quota_group`。默认分组使用基础地址和凭证变量名。并发时采用当前申请与组内在途请求中更低的 QPS 和并发上限。前一次请求保留的最短间隔、429 退避对全组生效，也适用于测试连接。独立启动的 CLI 不会与服务共享进程内配额。
- 术语提取需要兼容 OpenAI、Azure OpenAI 或 Anthropic 的服务。可由 `--term-profile` 单独选择。手动词表采用 UTF-8 CSV，表头和示例见 [terms.csv](../tests/fixtures/terms.csv)。

## 结果、隐私与磁盘

`--no-cache` 绕过该任务的译文和自动术语缓存读写、并发合并及卷间复用。默认缓存单条校验通过的译文。整批译文和自动提取的术语通过对应的原生检查后可供后续卷复用，整份 PDF 核验通过且没有告警后才写入跨任务缓存。非空词对还需与导出的术语表一致。具体条件见[用量说明](tokens.md)。

模型、字体、源文件和输出 PDF 有各自的生命周期。服务默认保留任务文件 7 天，终态、事件与非敏感统计保存在 `state.db`。如果文档敏感，应同时确认工作区访问权限、保留时间、翻译端点和服务方的数据政策。

```sh
pdftrans cache stats
pdftrans cache clear
pdftrans cache vacuum
pdftrans cache clear --server http://127.0.0.1:7860
```

512 MiB 是逻辑数据的默认目标容量。数据库索引、空闲页和 WAL 会占用额外空间。超过高水位时淘汰到约 85%，单条记录上限为 256 KiB，剩余空间过低时停止新写入。清空缓存会推进代次。服务 API 等待 Worker 清除内存副本后才返回。需要回收数据库文件空间时可在空闲期执行 `vacuum`。

## OCR

`off` 保留已有文字层，遇到未处理的扫描页时给出警告。`auto` 在入选的无文字页上检查是否存在覆盖页面至少 70% 的图像。`on` 还会启用引擎的强制 OCR 排版模式，关闭富文本翻译。纯图片页先使用 PyMuPDF 自带的 Tesseract 接口生成隐形文字层，再交给引擎处理。源文件保持不变。多块小图拼成的扫描页、倾斜页面或已有少量文字的图片页可能需要预先做 OCR。

语言数据需由部署者提供。英语、简体中文、繁体中文、日语分别对应 `eng`、`chi_sim`、`chi_tra`、`jpn`。其他语言见 [ocr.py](../src/pdftrans/engine/babeldoc/ocr.py)。本机数据缺失时会返回 `ocr_data_unavailable`，不会自动把页面发往其他 OCR 服务。
