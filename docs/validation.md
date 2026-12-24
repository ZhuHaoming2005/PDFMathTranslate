# 实测结果与复现方法

[返回首页](../README.md) · [逐项复查](refactoring-audit.md) · [架构](architecture.md) · [原始记录](measurements/)

本页记录 2026-12-23 至 24 日 UTC 在 Linux x86-64 上的本地验证。主机为 Debian 13，glibc 2.41，AMD EPYC 9V74，共享计算环境，CPU 配额相当于 4 核，内存上限 16 GiB。主组合是 CPython 3.14.11、BabelDOC 0.8.2、PyMuPDF 1.28.2 和 ONNX Runtime 1.32.0。

**验证边界**　原生测试实际执行了版面检测、段落翻译回调、排版、字体处理和 PDF 保存。翻译服务为确定性的本地 HTTP 模拟端点。一般用例保留原文和占位符并添加译文标记。富文本样例使用固定中文译文替换实际短语，另外模拟改写引号、删除样式、计费、异常及延时。用量与该模拟服务的记录逐次核对。未向商业服务发送文档，未评估机器翻译的语义质量、真实费用或远程服务的可用性。

## 回归结果

[本轮回归记录](measurements/review.json)对应 Wheel 的 SHA-256 `d3c8d6d7bb0fa7e83ba6acdf806fb98ced972b8785cf4237564a1c59c2d4dcca`。下表启用 `--engine --soak`，并把 `DeprecationWarning` 当作错误处理。[上轮记录](measurements/regression.json)保留当时的 421 项结果和各自的构建信息。下文历史性能实验的版本以链接记录为准。

| Python | 默认用例 | 原生引擎 | 连续运行与恢复 | 通过 | 失败或跳过 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 3.12.14 | 426 | 70 | 8 | 504 | 0 |
| 3.13.18 | 426 | 70 | 8 | 504 | 0 |
| 3.14.11 | 426 | 70 | 8 | 504 | 0 |

相对上轮增加了 83 项，重点覆盖[富文本与空白译文、缓存一致性、重试去重、任务隔离、计量及交付](refactoring-audit.md#本轮代码审查)。3.13 已经开始执行时又加强了两个既有用例，因此在同一解释器单独复跑，均通过且未重复计入表格。两例分别验证在收紧本地发送上限后，完整批次和带单段回退的批次仍能复用。

三次连续执行测试各包含 3 份历史文档和 7 份合成短文档。每轮仅加载一次版面模型，发出 44 次模拟请求，译出 60 段，正常跳过 11 段，失败 0 段，无告警。测试在共享机器上交错运行，耗时仅用于记录，性能对照另见下文。

另在每个解释器用 12 个线程、4 个 SQLite 连接交错执行 3,120 次缓存操作，核对数据库完整性、缓存代次、内存值与容量统计。让 32 个请求同时向同一目录写入同名长文件，每组都能取回自己的单语 PDF、双语 PDF 和词表。这些补充检查不计入 pytest 总数。

Ruff、Pyright、前端 TypeScript 构建、Prettier 和 6 项 Vitest 检查通过。按相同的 Ruff `C901` 规则检查上轮 Wheel 与本轮的运行代码，超出默认复杂度阈值的函数由 18 个降至 0 个。在仓库外分别使用两份安装后的 Wheel，Pyright 都能识别 `translate`、`DirectRunner.run` 和 `translate_stream` 的返回类型。

将未被 Git 忽略的项目文件复制到独立空目录，排除本地虚拟环境、构建产物和前端依赖目录。复建使用已预热的包缓存。执行 `uv sync --offline --locked` 后，未构建网页时版本命令可用，发布构建提示缺少静态资源。此时在 CPython 3.14.11 上运行默认测试，426 项通过，按配置跳过 78 项原生及长任务测试。执行 `npm ci --offline`、格式检查、前端测试和构建后，直接构建和从源码包重建的 Wheel 都与工作区构建逐字节相同。

## 平台与交付范围

| 平台 | 验证边界 |
| --- | --- |
| Linux x86-64 | 主机实跑 Python 3.12、3.13 和 3.14。发行组合在主机上运行原生引擎与浏览器，Docker 使用 Debian 12、glibc 2.36。实际布局会话使用 `CPUExecutionProvider` |
| Windows x64 | 在 Linux 上解析二进制依赖、组装嵌入式运行时和校验 ZIP。原生启动、无弹窗、进程树与实际 ONNX providers 需要 Windows CI 确认 |
| Linux ARM64 | 对 glibc 2.36 目标做二进制依赖解析。原生执行由 ARM64 CI 覆盖 |
| macOS ARM64 | 区分 macOS 14 和 15 的 Wheel 解析。尚未在本机实装，不预设 CoreML 的启用情况。CI 包含 macOS 15，14 仍需要单独的原生 runner |
| 其他平台 | 不承诺 macOS Intel、原生 Windows ARM64、Python 3.11 及 3.15 的运行支持 |

[二进制解析矩阵](measurements/platforms.json) 覆盖 3 个 Python 版本和 5 个系统目标。`scripts/check_platforms.py` 用 Wheel 的公开元数据和 `--only-binary=:all:` 独立解析，与 `uv.lock` 对比。macOS 14 ARM64 锁定 OpenCV headless 5.0.0.93，因为 5.1.0.95 的该架构 Wheel 最低要求 macOS 15。新版本提供兼容 Wheel 且原生回归通过后，再移除 Darwin 23 约束。

BabelDOC 固定为 0.8.2，升级需重跑引擎和阶段格式契约。ONNX Runtime、PyMuPDF 和 Starlette 在项目中直接使用，均列为直接依赖。Python 3.12、3.13 额外依赖 `backports.zstd`。不安装 DirectML。`pdftrans doctor` 分开报告运行库可提供的 providers 与模型会话实际使用的 providers。

## 安装与磁盘占用

| 指标 | 统计口径 |
| --- | --- |
| 运行依赖 | 14 个直接声明，其中 3.14 实际启用 13 个。开发工具另列。旧版基线为 26 个直接声明 |
| 旧版原生环境 | 128 个安装包，逻辑大小 1,104,161,578 字节，不含 `__pycache__` |
| 新版洁净环境 | 79 个安装包，直装 772,378,288 字节，重建 772,378,331 字节，约 736.6 MiB。[实际版本、导入位置与大小](measurements/installed.json) 包括项目自身和运行时传递依赖，不含开发组和 `__pycache__` |
| 离线模型与字体 | 恢复 182 个文件，352,451,566 字节，约 336.1 MiB。与虚拟环境分开计算，Tesseract 语言包由系统提供 |

测量逻辑文件大小时，对每个文件求长度之和。共享缓存、硬链接和压缩文件系统会改变实际磁盘增量。下文 RSS 是按进程相加的常驻内存，多个进程共享的物理页可能重复计数。1 MiB 等于 1,048,576 字节。

洁净安装仅解析 Wheel 自身的依赖声明。两条路径分别执行 `uv pip check`，并在空用户目录检查导入、帮助和首次配置提示。独立安装发现上游新发布了 `regex 2026.12.23`、`httpcore2 2.18.2` 和 `httpx2 2.18.2`。本次复查另更新了传递依赖 `chardet 7.8.0`。两份独立安装与锁文件差异均为空，15 组二进制解析结果也与锁定版本一致。两份 Wheel 逐字节相同，含 211 个静态资源及清单文件。没有构建网页资源的源码副本仍可开发安装，正式构建会报告缺失资源。

另按首页说明，在空的工具目录执行 `uv tool install --python 3.14.11`。检查版本、帮助、首次配置提示、Ollama 和 DeepSeek 配置写入以及已预热模型的 `doctor`。在独立安装中将 [API 文档](api.md) 与生成的 OpenAPI 对照，22 个操作均匹配。在暂停调度的临时工作区保存文档中的配置，用同一个幂等键两次提交 6 页测试文件。两次得到相同的任务编号，批次内只有一项任务，取消后事件流返回正确终态。

## 冷启动与端到端对照

A 组对照原生 v2.10.2（仓库原基线 `07022b4`，Python 3.13.18、BabelDOC 0.7.1）和 3.0.0。这个对照同时改变了内核和解释器版本。B 组用同一套 Python 3.14.11、BabelDOC 0.8.2 环境比较[最小直接入口](../src/pdftrans/engine/babeldoc/_baseline.py)和 v3，涵盖 CLI、回调、计量、核验和输出管理开销。

本节和下节列出富文本与翻译缓存修正后的复测结果。多版本回归结束后单独运行，按服务驻留、论文连跑、缓存和冷启动的顺序测量。此前重构阶段的[冷启动基线](measurements/cold.json)、[驻留记录](measurements/residency.json)、[最小入口连跑](measurements/minimal-warm.json)、[服务连跑](measurements/service-warm.json)和[缓存结果](measurements/cache.json)仍保留备查。

每组启动 30 个新进程，轮换顺序，在已预热模型文件的机器上处理同一份历史纯文字 PDF。语言为英文到简体中文，生成单语及双语两个文件，关闭翻译缓存和术语提取，目标 QPS 为 10，本地模拟延迟为 25 毫秒。每次检查双文件和实际请求。每 50 毫秒采样一次进程树 RSS。P95 使用升序第 29 个值。运行环境存在调度抖动，数据不代表其他机器或在线提供商的时延。

[冷启动原始记录](measurements/cold-current.json) 还分别记录 30 个新进程的模块导入时间。计时从进程内执行 import 之前开始。最小入口与新版都延迟加载原生引擎，真正加载模型的时间计入端到端耗时。

| 入口 | 导入中位数 | 端到端中位数 | P95 | 进程树峰值 RSS 中位数 | RSS 最大值 | 每轮请求数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| v2 | 1,668.26 ms | 14.9142 s | 17.9051 s | 2,506.3 MiB | 2,514.3 MiB | 4 |
| 最小入口 | 12.81 ms | 12.1775 s | 15.7031 s | 1,130.2 MiB | 1,143.4 MiB | 2 |
| v3 | 5.30 ms | 13.2713 s | 15.9631 s | 1,270.0 MiB | 1,276.7 MiB | 2 |

v3 的根包、CLI 模块和 SDK 模块分别计时。上表为根包，后两者的导入中位数为 92.53 ms 和 345.01 ms。与 v2 相比，v3 的端到端中位数低 11.0%，峰值 RSS 中位数低 49.3%，P95 低 1,942 毫秒。与最小入口相比，v3 的端到端中位数高 1,094 毫秒，峰值 RSS 中位数高 139.9 MiB。单轮 30 次实验只反映该样本在本机的表现，未做统计显著性推断。

[服务驻留实验](measurements/residency-current.json) 分别启动暂停调度和预热一个 Worker 的 Uvicorn 服务。空闲进程树 RSS 为 70.1 MiB 和 571.3 MiB，差值 501.3 MiB。后者的 Worker 本身占 487.3 MiB，用 2.482 秒就绪。这里尚未翻译文档，与下表连续执行后的空闲状态分开测量。

## 同一常驻进程连续处理 10 篇论文

使用 [JMLR 的十篇公开论文](measurements/papers.json)，共 48 页。清单记录 URL、长度和原始 SHA-256，未把第三方论文放进发行包。两轮使用相同顺序、同一组已预热资产、每次 25 毫秒的本地响应、QPS 100、并发上限 3、双输出和禁用缓存。每轮只加载一次版面模型。以下时间从单篇派发至恢复空闲，包含该篇清理，启动另计。

| 入口 | 就绪耗时 | 十篇合计 | 单篇中位数 | 初始空闲 RSS | 峰值 RSS | 末篇后空闲 RSS | 临时空间峰值 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [最小入口](measurements/minimal-current.json) | 2.250 s | 157.395 s | 15.677 s | 460.4 MiB | 1,664.6 MiB | 1,404.0 MiB | 82.6 MiB |
| [v3 Worker](measurements/verified-papers.json) | 2.916 s | 203.356 s | 19.727 s | 472.7 MiB | 1,663.2 MiB | 1,167.4 MiB | 115.9 MiB |

最小入口发出 489 次模拟请求，v3 发出 487 次。逐篇核对，v3 的请求数与[绕过缓存的用量复测](measurements/tokens-papers.json)一致。与最小入口相比，`desmedt12a.pdf` 少 1 次，`fortin12a.pdf` 少 2 次，`pedregosa11a.pdf` 多 1 次，其余论文相同。最小入口只检查双文件可打开、页数和译文标记。v3 使用严格核验，累计 671 个译出段落、363 个合法跳过段落、0 个失败段落、0 次告警。与[此前的结果](measurements/service-warm.json)逐篇对照，九篇的段落计数完全相同。`desmedt12a.pdf` 首页的 `Keywords:` 过往会拆出一条单独跳过的 `Ke`。修正后该篇合法跳过从 6 段降至 5 段。重新核对输入文件的 SHA-256、页数和长度，并在每次返回空闲后检查模型加载次数与工作区。10 篇任务均使用同一进程，临时目录全部回收。

v3 处理十篇合计比最小入口多用 45.961 秒，约 29.2%，末篇后空闲 RSS 低约 236.5 MiB。两轮分别采样执行进程及其子进程，未计测量程序和模拟服务器。最小入口的临时目录包括输出，v3 包括 `work`、`captures` 和 `staging`，不包含原件与已发布文件。单次样本不能证明长期内存无增长。

[缓存对照](measurements/cache-current.json) 使用历史图文 PDF、同一预热版面模型、每请求 250 毫秒的本地 DeepL 协议模拟端点，串行执行。空缓存 13.287 秒，16 次请求。再次执行 9.364 秒，16 条全命中，0 次请求。显式绕过缓存 14.283 秒，16 次请求。该实验只覆盖机器翻译的单条结果。LLM 批量验收、分卷复用和逐段回退另见[用量对照](tokens.md)。

## 正确性、取消及崩溃恢复

最近一次优化的输入、输出、逐段回退和重复请求对照见 [LLM Token 用量](tokens.md)。计量使用安装版 SDK、真实 PDF 排版和本地模拟响应。每轮分别核对服务端实收请求、任务用量及成品页面。

- [原生测试](../tests/babeldoc_bridge/test_engine.py) 覆盖正文 401、批量非法 JSON、错误结构、短译文、部分和全部失败、术语 401、畸形内容、合法空数组、有效术语、合法跳过。分别检查默认和严格裁决、产物、段落标识与模拟账单。
- [核验器测试](../tests/unit/test_verifier.py) 注入重复页、额外页、布尔值页码、分卷越界、重复或缺失段落编号、互斥结果和互斥跳过原因。八种异常在修复前均会通过结构核验。修复后普通模式提示核验不完整，严格模式返回 `verification_unavailable`，失败数均保持为 `null`。
- [独立安装的 SDK 故障实验](measurements/evidence.json) 使用同一个 `DirectRunner` 连续处理五次历史纯文字样本。在收到 `Verifying translation` 进度时确认引擎已生成暂存 PDF，随后复制一条页面记录或将同一段同时标为译出和失败。两次严格模式均未发布文件，两次普通模式均告警并保留可重新打开、包含译文标记的成品。第五次不改动记录，严格模式正常完成。五次仅构造一次模型，均无临时目录残留。
- [3 份历史 PDF](measurements/historical.json) 与 Git 原件逐字节一致。另有[固定样本生成器](../tests/fixtures/generate.py)生成的公式、彩色样式、扫描页、混合页、书签和词表。检查文本、页数、选页位置和公式区域的灰度像素。此前 `academic.pdf` 中的黑色粗斜体 `energy` 会失去加粗。现在三页都核对标题、该词的字形及前后空格。强制 OCR 按设计关闭富文本。
- 扫描件同时检查画面和可提取文字。`scan.pdf` 的四处“译文”在页面上正常成对出现，但按 PDF 内部绘制顺序提取时，会先读到四个“译”再读到四个“文”。回归检查使用 PyMuPDF 的 `get_text(sort=True)` 按位置重排并去除空白，再查找完整标记。OCR 对字符的识别仍可能有误，复制出来的阅读顺序也取决于阅读器。
- [请求测试](../tests/contract/) 校验两类翻译路径、各服务的字段、认证、语言映射、上下文、重试、用量及 401 的并发准入。服务商的线上权限和各模型的 JSON 策略仍需使用方通过显式测试确认。
- [429 退避对照](measurements/quota.json) 使用同一配额组，设置每秒 15 次、并发 1、首个响应要求等待 320 毫秒。每轮记录三次放行、发送和模拟服务接收时刻之间的两个间隔。共 30 轮，后两次放行间隔最短为 66.686 毫秒，没有早于退避期限的放行。其中 15 轮在第二次请求进入模拟传输后额外等待 50 毫秒，接收间隔均低于 50 毫秒。线程调度和传输延迟会改变接收间隔。回归检查改为直接核对退避期限、每次实际取得的许可和完整的 `1 / qps` 间隔，三个 Python 版本各重复 30 次均通过。
- [故障测试](../tests/integration/test_worker.py) 在排队、等待配额、429 退避、HTTP 阻塞和写 PDF 时注入取消或终止。独立故障轮次中，等待配额和 429 时分别用 0.411 秒和 0.760 秒取消并恢复空闲。阻塞请求的取消终态耗时 3.088 秒，替补 Worker 再用 2.407 秒就绪。在 `Subset font` 阶段终止 Worker 时检查了两个后代进程，并验证下一篇可以完成。3 秒是协作宽限期，替补启动耗时另计。
- [恢复测试](../tests/integration/test_recovery.py) 覆盖改名后事务失败回删、已提交但未发事件、状态库迁移、晚到消息、重启核对和过期清理。[缓存测试](../tests/unit/test_cache.py) 覆盖旧代次写入、命中统计和容量。[HTTP 测试](../tests/integration/test_api.py) 覆盖共享权限、幂等冲突、SSE 补发与超时、Range 续租和超过 100 项的整批汇总。

### 富文本核验与内存

使用 `mixed.pdf` 的自动 OCR 模式复现了同一句话出现在扫描页与原生文字页时，粗斜体 `energy` 前的空格消失。两页原有分词证据一致，但扫描页已经包含了这处空格。原先对“待补空格”取交集会把这条证据丢掉。修复后先合并各页已有空格和字距证据，再对相同原文取交集。[单元测试](../tests/unit/test_styles.py)覆盖出现顺序颠倒、不同页证据冲突以及无需修复的普通段落。

[复查记录](refactoring-audit.md)给出触发条件和[译文截图](measurements/rich-text.png)。在一个段落里放入 48 个彩色片段，再用相反的颜色排列重复同一行文字。逐个核对 96 个译文片段，覆盖上游超过 40 个占位符时停止生成标记的情况。另对单语、双语、仅双语、交替页、译文前置、批量标签损坏后的单段回退进行原生回归。下载样例中的五处中文短语都可精确检索，原文半页的像素与输入一致。

[逐字比对记录](measurements/rich-comparison.json)包含修复前后两份安装包的摘要。另用 Poppler 25.03.0 的 `pdftotext -layout` 和 `pdftotext -raw` 独立提取浏览器下载的 PDF，两次都读到 5 个完整句子，均包含“本次实验中的能量”。Ghostscript 10.05.1 启用 `-dPDFSTOPONERROR` 解析整份文件时未报告错误。

[适配器成品检查](../scripts/check_rich_text.py)从独立安装的 Wheel 导入程序，使用同一个 `DirectRunner` 逐个切换全部 [9 个协议适配器](measurements/style-adapters.json)。服务只监听回环地址，使用虚拟凭证。每份任务均关闭缓存，启用严格模式，生成单语 PDF。共计 48 次 HTTP 请求、63 个译出段落、45 处短语，逐份检查搜索、颜色、粗体、斜体及调用计数。此项检查在 CI 从源码包重建并安装 Wheel 后运行。

[字宽对照](measurements/font-metrics.json)检查 Times、Helvetica、Courier 各自的粗体、斜体和粗斜体。每种字体分别使用标准编码、WinAnsi、MacRoman 和带 `fi`、`fl` 连字的自定义编码。各页把 0 至 255 的每个字符码与字母 `A` 配对，以后一个字母的起点检查前一个字形的宽度。早先按 Python 编码表推算字宽时，部分项目符号、扩展字符及未定义位置会导致后面的文字移动。改为读取 MuPDF 对原字体解析出的字宽后，9,216 对中没有超过 0.02 磅的位置偏差，36 页的文本和渲染像素均与嵌入字体前一致。这里包含未分配的编码位置，不能按自然语言字符出现频率解读。

另将样例的目标语言换成[繁体中文、日文、韩文、法文、德文及俄文](measurements/style-languages.json)。六份译本与上轮安装生成的文本和 144 dpi 像素分别一致。每种语言由本地模拟端点返回固定短语，逐字检查 30 处短语共 340 个非空白字符的颜色、字重与倾斜，核对相邻文字未受影响。韩文的两处斜体在词间空格切换字体。PyMuPDF 对五处短语返回九个高亮框，按行读取仍为五个完整匹配。检查时按句子和字符对齐，不能把框数直接当成短语数。

双页[重复短语样例](../tests/fixtures/rich_text.py)每行包含两个短语，两页顺序相反，每页单独分卷。原先单行检测框从 `first` 中间开始，导致翻译端分别收到 `firs` 和 `t sample`。修正后，DeepL 和 OpenAI 兼容协议的模拟服务各自得到 18 行完整译文和两个标题。用原文和成品的字符框比对 36 处短语，包括灰度、RGB、CMYK、粗体段落中的常规字和复合样式。[版面回放](measurements/layout.json)中，样例 20 个检测框有 2 个需要补齐。10 篇论文的 647 个检测框中，只有 `desmedt12a.pdf` 首页切进 `Keywords:` 的一个框被调整。将同一批论文的段落分别用有、无原文字层间距的信息回放，58 段补入 62 个空格，其余字符和补充标签位置保持一致。

另取[这篇论文的首页](measurements/real-phrases.json)，由本地 DeepL 和 OpenAI 兼容模拟端点分别替换 15 处短语。此前关键词的粗体标签被切成 `Ke` 和 `ywords:`，`University of` 和 `natural language` 各有一处漏空格。修复后每份均译出 17 段，零跳过、零失败、零告警。检查 85 个非空白字符的颜色、字重和倾斜，包含 30 个粗体、21 个斜体和 34 个常规字。作者单位、粗体关键词标签和后续常规正文分别核对。双语文件的左右两半分别与输入和单语成品逐像素匹配。

在[富文本缓存复测](measurements/style-cache.json)中，用从源码包重建的 Wheel 执行三次独立任务，复用同一个 `DirectRunner` 和缓存库。第一次 20 段只发出 2 次请求，篇内命中 18 次。第二次把输入的两页互换，20 段全部命中，没有发出请求。第三次恢复原页序并绕过缓存，发出 20 次请求。每轮均检查 18 个完整中文句子和 36 处短语，颜色、字重和倾斜随原文页序变化。缓存复用的是带标记的文本，每次排版仍取当前原件的样式。

[阶段数据回放](measurements/style-replay.json)在两个独立进程中依次处理同一批 10 篇论文的样式、翻译和排版数据，按原始请求重放补充标记。将读取整个 JSON 对象改为只保留核验需要的字段，按样式片段提前释放源字形树。逐篇对段落统计、样式索引、丢失列表及待处理字形计算的 SHA-256 均相同。共检查 671 个译出段落、316 条索引、97 条补充标记记录和 7,302 个待处理字形。Linux `ru_maxrss` 从 283.1 MiB 降至 232.5 MiB，下降约 17.9%。这两轮只测样式处理和核验，不含模型推理、外部翻译和写 PDF，机器负载不同，不据此推断端到端加速比。

用上轮安装包对相同的归档数据[再次回放](measurements/style-replay-reuse.json)，两种读法逐篇核对摘要和字形，全部一致。修正索引提取后，共计 222 条样式索引、97 条补充标记记录、671 个译出段落及 7,302 个待处理字形，没有丢失记录。两个独立进程的峰值内存分别为 285.5 MiB 和 227.9 MiB，按需读取节省约 20.2%。这些数字只比较同一版程序两种读取方式的差异。

### 重复翻译与 Token 用量

[用量对照](tokens.md#实测能省多少)分开统计首次翻译、缓存复用、绕过缓存和压缩批量 JSON 的实际调用。另对并发请求的首个响应损坏、富文本标记部分丢失、回退行缓存被淘汰和重复页面逐项复测。所有用量均由回环服务或进程内 HTTP 模拟器按 `o200k_base` 对消息正文和回复分词，未计入聊天协议封装和模型内部推理。

另测[局部改稿](measurements/tokens-revisions.json)、[术语提取](measurements/tokens-terms.json)、[切换紧凑格式](measurements/tokens-toggle.json)和[服务端重启](measurements/tokens-service.json)。三页样例仅改第三页一个词，复用原稿后请求从 8 次降至 1 次，启用术语提取时从 11 次降至 2 次。两种设置下均核对完整请求体的摘要，确认只重发有变化的请求。不同文件不保证同样的节省比例。

[手动词表对照](tokens.md#编辑手动词表)用两版安装包各生成 12 份译文。新增无关词后无需重发请求。修改实际用到的译词时，模拟服务返回新译法，成品与禁用缓存重译的文字和像素一致。重启后又用 [REST 接口](measurements/tokens-glossary-service.json)验证了文件变更、任务幂等与译文复用。执行 `uv run --locked pytest --engine tests/babeldoc_bridge/test_engine.py -k manual_glossar` 可单独验证 LLM 和普通机器翻译的词表隔离行为。

[十篇论文的术语对照](measurements/tokens-terms-papers.json)开启自动术语提取。模拟服务根据固定的 16 个候选词逐次返回在输入中出现的词对。每次提取都走原生流程，合计 91 次提取、107 条导出记录。所有论文的四轮输出都按页比较文字和像素，逐篇比较段落统计和排好序的词对。第二轮 578 次调用全部在本地完成。

### 大量历史记录下的启动核对

[恢复查询实验](measurements/recovery.json) 用同一个 SQLite 数据库保存 10,000 条已过期与 20 条未过期任务。两个独立进程分别执行全量反序列化和按未过期索引分批读取，两者均找到 20 条有效任务。以下单轮数据只计读取和筛选，不含建库、首次迁移、文件核验或 Worker 启动。测量期间另有测试在运行。

| 读取方式 | 耗时 | 查询前后 RSS 差值 |
| --- | ---: | ---: |
| 全量读取再筛选 | 935.0 ms | 131.77 MiB |
| 按未过期任务索引读取 | 1.3 ms | 0.39 MiB |

两个进程独立记录 `ru_maxrss` 高水位变化。索引组没有超过查询前的历史峰值。额外的 140 条任务恢复用例覆盖跨三个分页写回状态，检查每条任务只中断一次。已过期任务仍可从历史列表、事件流和幂等键查询。

另用本次重构中采用第 3 版数据库的安装包写入 212 条不同状态的模拟任务。用第 4 版数据库代码打开后，159 条仍需保留文件，53 条已过期。全部任务的事件序号、末条事件快照和幂等键都能还原，SQLite 的完整性和外键检查通过。前一版拒绝写入升级后的文件。这里的版本号仅指 `state.db` 格式。

## 阅读器与离线安装

两种独立安装的服务进程都从对应虚拟环境导入 `pdftrans`，运行时 PATH 中没有 Node.js。[打包检查](../scripts/check_dist.py)逐文件核对源码、两种 Wheel 和两个独立安装目录。283 个包内文件完全一致，包含 211 个静态文件。两套安装各通过 [9 个浏览器用例](../web/e2e/workspace.spec.ts)，覆盖首次配置、共享登录、真实任务和下载、手机双栏与交替页、[富文本预览和双语下载](measurements/rich-reader.png)、批次中断重提、服务参数修改及 100 条以外的历史翻页。客户端使用 Chromium，自动化工具在服务进程之外运行。

新增的重试用例先修改服务配置，再确认变更。服务端已创建任务，但浏览器收到 503。切换标签页后再次重试，前端复用原键，返回同一个任务编号，确认框只出现一次。另对照两套安装实际下载的 `styles.pdf` 双语译本，均可搜索五处中文强调。颜色、字重和倾斜符合预期，原文半页在 144 dpi 下与输入逐像素相同。

### 40 页 PDF 的双栏阅读与滚动

[大文件实验](../web/e2e/reader.spec.ts) 使用[固定种子样本](../tests/fixtures/large.py)，40 页，每页一张 768 × 640 RGB 图，嵌入字体，原件 59,072,114 字节。仅翻译首页并保留所有页面。Chromium 在禁用浏览器缓存后通过子路径打开两个文档。计时从点击阅读到两个首页绘制后经过两次动画帧。首屏传输量来自 CDP 的响应正文计数，包含中止请求已收到的部分，未计 TLS 与 HTTP 头。逐页滚动时统计所有渲染进程的 RSS 总和、当前页 JS 堆和 canvas 数量。

各轮都使用 Chromium 156.0.8078.79 和同一份输入样本。每轮重新生成译件，实测为 59,354,999 或 59,355,000 字节。下表的 Range 数包括首屏和滚动至末页的全部 206 响应。渲染进程的 RSS 包含共享页，不能视作浏览器独占内存。

| 读取方式 | 双栏首屏 | 首屏 PDF 正文 | 首屏全部正文 | Range 数 | 渲染进程峰值 RSS |
| --- | ---: | ---: | ---: | ---: | ---: |
| [初始实现，单次](measurements/reader-initial.json) | 1.299 s | 15.44 MiB | 15.87 MiB | 164 | 816.80 MiB |
| [按清单长度分段，三次中位数](measurements/reader.json) | 1.944 s | 5.69 MiB | 6.12 MiB | 172 | 833.54 MiB |
| [收紧核验后的 Wheel，三次中位数](measurements/reader-wheel.json) | 1.582 s | 5.69 MiB | 6.12 MiB | 172 | 827.13 MiB |
| [富文本与缓存修正后的 Wheel，三次中位数](measurements/reader-rich.json) | 1.891 s | 5.69 MiB | 6.12 MiB | 172 | 826.68 MiB |
| [按实际词条复用的 Wheel，三次中位数](measurements/reader-scope.json) | 2.173 s | 5.69 MiB | 6.12 MiB | 172 | 818.50 MiB |

[阅读器](../web/src/Reader.tsx) 对超过 2 MiB 且长度已知的文件直接按 32 KiB 分块请求，校验返回区间与长度。表中采用分段读取的十二次首屏各传输 5,967,337 或 5,967,338 字节 PDF 数据，比初始的 16,190,954 字节少 63.1%。完整滚动增加了 8 次分段请求。首屏耗时为 1.081 至 2.236 秒，四组中位数均高于初始单次值。这组滚动实验未显示内存下降。首屏时间另用下文的交替实验比较。

十二轮正常读取均未收到整份 PDF 的 HTTP 200 响应。渲染进程峰值 RSS 最高为 854.05 MiB，页面 JS 堆最高为 10.31 MiB。双栏同时最多保留 6 个画布，关闭后为 0。每轮测量结束后再模拟代理忽略首个 Range 头，确认自动切回 PDF.js 的 URL 加载器，能够重新显示和关闭文档。

倒数第二组首次尝试时，测试服务被强制停止后留下临时样本，第三轮在生成译件时耗尽磁盘空间。该组未计入表格。调整 [Playwright 退出配置](../web/playwright.config.ts)后，使用从源码包重建的 Wheel 和独立的内存临时目录完整重跑三轮。最后一组使用按实际词条复用的安装包，回到磁盘临时目录再跑三轮。两组共六轮，每轮服务器退出后都检查了样本和工作区，未发现残留。不同临时介质也可能影响读取时间。

### 本轮阅读器复测

[本轮三次独立测量](measurements/reader-review.json)使用从源码包重建的 Wheel，无其他引擎测试并行。双栏首屏耗时分别为 2.261、1.884 和 2.610 秒，中位数为 2.261 秒。首屏 PDF 数据中位数为 5.69 MiB。每轮滚动共收到 172 个分段响应，完整文件响应为零，双栏最多保留 6 个画布。渲染进程峰值 RSS 中位数为 823.40 MiB。另一次与多版本回归并行的[功能测试](measurements/review.json)耗时 6.273 秒，未计入上述中位数。

再用同一浏览器、脚本和输入，对上轮及本轮 Wheel 的两套独立安装交替测试。四组各跑两次，先后顺序为旧新、新旧、新旧、旧新。旧版首屏中位数为 2,671.5 毫秒，新版为 2,116.5 毫秒。各组新版减旧版分别为 −468、−21、−1,474、−642 毫秒。八轮都收到 172 个分段响应，最多 6 个画布。仅凭独立三轮与历史记录的差值无法确认变慢，这四组也不足以预测其他环境的提速幅度。[原始记录](measurements/reader-review.json)保留每轮的顺序、时间、传输量、内存及版本摘要。

### 两种网络条件下的首屏对照

[首屏对照实验](measurements/reader-pairs.json) 比较了审查前后两份 v3 前端构建。两份构建使用同一个从源码包重建的服务，读取同一个已完成任务。原实现使用 PDF.js 默认 URL 加载器和 128 KiB 分块。新实现按清单长度直接发出 Range 请求。记录中包含阅读器脚本的 SHA-256。计时范围与滚动实验一致，不含翻译及生成文件的时间。

完整回归结束后，每次打开新的 Chromium 进程，使用 1420 × 960 窗口并禁用浏览器缓存。两种网络条件各测六组，交替调整网络条件顺序和前端先后顺序，共 24 次。限速组在打开阅读器之前用 CDP 将下载和上传速率各设为每秒 2,500,000 字节，延迟设为 40 毫秒。下表给出中位数和范围。

| 网络 | 原实现 | 新实现 | 新实现更快的组数 |
| --- | ---: | ---: | ---: |
| 本机回环 | 1,619 ms（1,433～1,815） | 1,550.5 ms（1,268～2,141） | 4 / 6 |
| 模拟 20 Mbps、40 ms | 9,185 ms（8,892～9,636） | 5,399 ms（5,207～5,826） | 6 / 6 |

本机回环的中位数相差 68.5 毫秒，各组快慢不一。限速组的中位数缩短 3.786 秒，约 41.2%。两种网络下，首屏 PDF 正文均从 15.44 MiB 减到 5.69 MiB。首屏分段响应从 88 次增至 94 次，整份文件请求的 200 响应从 2 次降至 0 次。200 仅表示收到响应头，原实现可能已中止正文传输。这些结果适用于此样本和浏览器配置，其他 PDF 的排版、图像压缩和网络延迟都会影响等待时间。

### 容器和离线资产

[此前的离线资产核验](measurements/offline.json)从独立安装的 Wheel 导出原生 `offline_assets_*.zip`，在新的用户目录禁用 Python 的网络请求后导入并运行 `doctor`。压缩包为 223,571,497 字节，恢复 182 个文件共 352,451,566 字节。两次独立导出的压缩包整体摘要不同。两个归档均通过 CRC 检查，按文件名逐项解压比对，182 个文件的内容逐字节相同。[本轮复测](measurements/review.json)重新导出、离线恢复并检查全部 182 个文件，与已有离线包的各项内容一致。纯扫描 OCR 所需的系统语言数据仍需单独准备。

[断网容器实测](measurements/container.json) 使用 Linux amd64 的非 root 运行镜像，Docker 报告大小为 836,918,706 字节。构建时为本机代理额外挂载了临时 CA 证书，证书通过 BuildKit secret 提供，未复制到运行镜像。运行阶段使用 `--network none --read-only`，只为 `/data` 和 `/tmp` 挂载可写的临时文件系统，提供容器内部翻译端点和预先导出的离线资产 ZIP。容器内没有 Node.js，UID、GID 均为 10001。模型实际使用 `CPUExecutionProvider`。

首次构建的完整镜像跑完三类文档后，又在同一镜像的 `/data/checked` 目录复验了字体和断词修正。上述记录中的镜像 ID、体积与应用摘要对应当时的版本。

[本轮容器复验](measurements/container-current.json)单独构建了 Dockerfile 的系统运行环境。Python 基础层、运行配置和四个系统包版本与完整镜像一致，重建的系统包层字节有差异。容器断网且根文件系统只读，在 `/data` 临时文件系统内准备已验证的依赖，核对 Wheel 与批量验收模块的 SHA-256，移除安装目录写权限，并确认实际从 `/data/lib/python3.14/site-packages` 导入应用。此次未重建包含新 Wheel 的完整发布镜像，记录中的 131,996,944 字节仅为运行环境大小。

本次云工作区的 1 号进程是 `tail`，在父进程先退出时，已终止的子进程会留下僵尸记录。交付镜像改用 `tini` 作为 1 号进程。测试先通过默认入口执行 `--version`，再在镜像内让短生命周期的父进程提前退出，确认被接管的子进程结束后从 `/proc` 消失。

[容器检查脚本](../scripts/check_container.py) 验证了共享模式下的 401 和 403、SSE 事件递增、HTTP 206 分段读取、PDF 可读性和工作目录回收。历史纯文字样本和纯图扫描样本分别译出 2 段和 4 段，按页面位置提取到的完整标记数与统计一致。富文本样本译出 7 段，5 处中文短语的搜索、颜色、字重和斜体检查通过。三份 PDF 同属一个批次，ZIP 包含六个完整文件。

### Windows 绿色包

在 Linux 上用[打包脚本](../scripts/windows_portable.py)组装 `pdftrans-3.0.0-win-x64.zip`。检查压缩包的 CRC、顶层目录名、启动和停止脚本，核对 80 个 Python 包的元数据与锁文件，逐字节比较 Wheel 内的全部文件及官方嵌入式发行包的 `python.exe`、`pythonw.exe`、`python314.dll` 和 `python314.zip`。加入示例词表后，打包脚本曾覆盖输出文件名，现已从顶层目录派生 ZIP 名称，并加入[回归测试](../tests/unit/test_build.py)。

在完成前端构建和 `scripts/check_dist.py` 后，可用 `uv run --locked python scripts/windows_portable.py` 复现。Windows x64 原生运行还需预热资产，执行 [`uv run --locked python scripts/check_windows.py`](../scripts/check_windows.py) 检查隐藏进程的启动、实际翻译、富文本样例与退出。

## 在本机复现

本地测试均使用回环地址的模拟翻译服务。需要预热的引擎资产和英语 OCR 数据。基础检查和原生引擎检查可以分开执行。

```sh
uv sync --locked
uv run --locked pdftrans assets warmup
uv run --locked pdftrans doctor
uv run --locked ruff check .
uv run --locked ruff check src --select C901
uv run --locked ruff format --check .
uv run --locked pyright
uv run --locked pytest -q -W error::DeprecationWarning
uv run --locked pytest -q --engine --soak -W error::DeprecationWarning
uv run --locked python scripts/check_offline.py ./dist/offline
uv run --locked python scripts/check_rich_text.py ./dist/rich-text.json
```

未指定 `PDFTRANS_PAPERS` 时，连续运行测试使用 3 个历史样本与 7 个独立生成的短样本。复现论文结果时准备清单中的 10 份 PDF，按文件名保存到同一目录。以下命令适用于 Linux，输出位置可自行更改。

```sh
uv run --locked python scripts/benchmark.py dist/cold.json
uv run --locked python scripts/benchmark_residency.py dist/residency.json
uv run --locked python scripts/benchmark_recovery.py dist/recovery.json
uv run --locked python scripts/benchmark_cache.py dist/cache.json
uv run --locked python scripts/benchmark_tokens.py dist/tokens.json
uv run --locked python scripts/benchmark_tokens.py dist/tokens-repeated.json --repeated
uv run --locked python scripts/benchmark_tokens.py dist/tokens-missing.json --missing-tag
uv run --locked python scripts/benchmark_tokens.py dist/tokens-combined.json --repeated --missing-tag
uv run --locked python scripts/benchmark_tokens.py dist/tokens-papers.json --directory /path/to/papers
uv run --locked python scripts/benchmark_warm.py /path/to/papers dist/minimal-warm.json
PDFTRANS_PAPERS=/path/to/papers PDFTRANS_SOAK_REPORT=dist/service-warm.json \
  uv run --locked pytest -qs --soak tests/integration/test_worker.py -k ten_documents
```

冷启动脚本默认运行 B 组。如有独立的 v2 环境，给脚本加 `--legacy-python /path/to/v2/bin/python --legacy-command /path/to/argv.json`。参数文件是旧程序的命令行参数数组，首项为旧环境可执行文件的绝对路径，`{source}`、`{url}` 和 `{output}` 由测量程序替换。使用模拟模型 `test`、虚拟密钥，关闭自动术语提取和缓存，明确指定语言和 QPS。无需向新环境安装任何 v2 模块。

首次构建界面需要 Node.js 26.15.1 和 npm 12.2.3。洁净安装测试使用不存在的目标目录。测试脚本在构建发行包和安装期间移除 PATH 中的 Node，浏览器自动化工具在单独的客户端运行。

```sh
cd web
npm ci
npm run format:check
npm test
npm run build
npx --no-install playwright install chromium
cd ..
uv run --locked python scripts/check_dist.py --install /tmp/pdftrans-clean --doctor --report dist/installed.json
uv run --locked python scripts/check_platforms.py dist/*.whl --report dist/platforms.json
cd web
export PDFTRANS_NODE_FREE=1
for kind in direct rebuilt; do
  export PDFTRANS_PYTHON="/tmp/pdftrans-clean/$kind/bin/python"
  npm run e2e
done
PDFTRANS_LARGE=1 npm run e2e
```

## 构建入口迁移与发布

| 历史入口 | 3.0 的处理 |
| --- | --- |
| `release.yml` | [发布工作流](../.github/workflows/release.yml) 复用测试和 Windows 构建。手工运行只构建与验证，匹配工程版本的标签才进入发布步骤 |
| `rebuild.yml` | 合并到同一工作流的手工入口，使用相同锁文件 |
| `fork-build.yml` | 合并到只读验证入口和手工构建，fork 不触发上游发布 |
| `exe-build.yml` | [Windows 原生工作流](../.github/workflows/exe-build.yml) 使用已验证摘要的 CPython 3.14.11 嵌入式包及带哈希的锁定 Wheel，执行主模块、隐藏窗口、启动与关闭测试 |
| `Dockerfile` | [三阶段构建](../Dockerfile)，基础镜像固定到摘要，运行时使用 UID 10001 |
| `python-test.yml` | [测试工作流](../.github/workflows/python-test.yml) 按系统及 Python 版本重建，另跑 OCR、故障恢复、两条打包路径、浏览器与禁网容器测试 |

项目与命令统一为 `pdftrans`。核对时公开 PyPI 项目查询返回 404，这不能保证名称可用。本次没有注册名称或进行外部发布。实际发布前仍需核实名称、包权限、受信任发布配置及各平台原生测试结果。
