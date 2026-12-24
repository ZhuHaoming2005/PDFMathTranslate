# pdfTrans 3.0 重构复查

核对依据为《最终重构设计方案》Final Rev 3。本文记录这次复查发现的问题、改动和复验方法。环境、安装与性能数据见[验收记录](validation.md)。

## 本轮代码审查

将[翻译管线](../src/pdftrans/translators/pipeline.py)的缓存读取、发送条件、请求构造和响应核验拆开。[Worker](../src/pdftrans/runtime/worker_pool.py)按每次执行保存进度、用量和终态，[任务管理器](../src/pdftrans/runtime/job_manager.py)分别处理控制回复、文档事件和发布。批量译文与术语复用相同的记录读取规则，CLI 和服务共用用量汇总与输出命名规则。

| 检查项 | 处理与复验 |
| --- | --- |
| 同段多次强调与空白译文 | [样式测试](../tests/unit/test_styles.py)覆盖保留原词、分开的粗体、相同文字不同原生标签和冲突边界。[成品测试](../tests/unit/test_verifier.py)单独检查可定位的译文页或译文半页，覆盖并排、交替、单语以及旋转 90° 和 270° 的页面 |
| 缓存有效性 | [跨连接检查](../tests/unit/test_cache.py)覆盖同代次替换、淘汰和统计写回。[批量](../tests/unit/test_accepted.py)和[术语](../tests/unit/test_terms.py)共用有大小限制的跟踪文件读取器，拒绝有歧义的字段 |
| 上下文上限 | [前后对照](measurements/tokens-context.json)中，仅下调本地发送上限后，旧版对同一富文本样例重发了 4 次单段请求。调整检查顺序后直接复用已验收的两批译文，文字与渲染逐像素核对通过 |
| 重复请求 | [接口](../tests/integration/test_api.py)与[并发重试](../tests/integration/test_recovery.py)验证重复请求只提交一次。[浏览器验收](../web/e2e/workspace.spec.ts)模拟确认模型变更、服务端已提交、前端收到 503 后再次重试 |
| 任务隔离 | [控制通道](../tests/unit/test_worker_pool.py)验证慢速连接测试不占用文档执行线程，终态先于清理确认，进程启动失败后关闭管道。事件通知失败由日志回放恢复 |
| 计量与交付 | [协议测试](../tests/contract/test_adapters.py)核对不完整响应与异常用量字段。[本地输出](../tests/unit/test_sdk.py)核对长中文文件名和整组同名避让。批次归档在响应头发送失败时也释放临时文件 |

## 富文本丢失

用 [styles.pdf](../tests/fixtures/styles.pdf) 的五处同文短语复现。四处有颜色，一处为黑色粗斜体。只在译文前加固定前缀会触发引擎复用原文字形，可能掩盖问题。新的[固定译文](../tests/fixtures/rich_text.py)将短语替换为“本次实验中的能量”，检查渲染、复制和搜索。

[修复前的译文](measurements/rich-before.png)中，五处短语都变成了黑色常规字，严格模式仍报告译出 7 段、零失败、零告警。[修复前后对照](measurements/rich-comparison.json)使用两份 v3 安装包、同一份输入和本地 DeepL 模拟端点，均关闭缓存并通过 SDK 生成译文在前的双语 PDF。两版都能精确搜索到五处短语。逐字检查 40 个汉字后，只有修复版的五处字重、倾斜与颜色全部符合原文，前后正文都保持常规字。在 144 dpi 下，两版的原文半页与输入逐像素相同，修复版的 SDK 输出与浏览器下载件整页渲染也一致。

下图来自浏览器下载的双语文件，使用 Poppler 渲染。左侧是中文译文，右侧是英文原文。五处依次为红色粗体、蓝色斜体、紫色粗体、红色常规字和黑色粗斜体。

![同一段文字的五种强调样式与行内公式](measurements/rich-text.png)

在网页的[双栏同步视图](measurements/rich-reader.png)中，左栏固定显示上传的原文。右栏根据页码映射裁出译文，即使下载的双语文件设置了译文在前，两个栏位也不会对调。

| 触发条件 | 本次处理 | 复验 |
| --- | --- | --- |
| PDF 内置粗体、斜体没有嵌入字体程序 | 在工作副本补充对应的标准字体，读取直接或 CID 子字体的描述符。缺少字宽表时，从原字体读取每个字符码的实际字宽 | [字体测试](../tests/unit/test_styles.py)覆盖标准编码、WinAnsi、MacRoman 和自定义连字编码。[36 页复测](measurements/font-metrics.json)的提取文本、后续字符位置及像素均与输入一致 |
| 版面框从富文本单词中间开始，导致一次翻译拆成多次 | 依据 PDF 文字层修正明确切进单词的独立单行正文框，允许冒号后的标签间距。相邻框、分栏和表格不合并 | [版面测试](../tests/unit/test_layout.py)覆盖左右两端和反例。[版面记录](measurements/layout.json)中复现样例修正 2 个框，10 篇论文的 647 个检测框仅调整切进 `Keywords:` 的 1 个 |
| 段落在样式边界或连续斜体内丢空格，或上游把不同字形合并 | 依据源字符、唯一匹配的整段和同一行的实际字距补齐，保留引擎已有占位符 | [原生引擎测试](../tests/babeldoc_bridge/test_engine.py)检查 `academic.pdf` 三页的标题和黑色 `energy`。[论文首页复测](measurements/real-phrases.json)核对作者单位的斜体及关键词标签与后续正文的字重差异 |
| 机器翻译路径没有富文本标记，或单段超过 40 个占位符 | 按卷只补缺失区间。相同文本各自按原段落取色，避免共用第一次的样式 | 同页两行各 48 个片段，内容相同、颜色相反。逐个检查译文颜色、粗体和倾斜方向。另将两页倒序，验证[全部命中缓存](measurements/style-cache.json)的 36 处样式 |
| 服务把 `style` 当作网页样式表，或改写标记格式 | DeepL 使用 XML，Google、Azure MT、Bing 使用 HTML。还原后检查编号、顺序、空内容、公式和批次 ID | [协议测试](../tests/contract/test_adapters.py)和[管线测试](../tests/contract/test_pipeline.py)覆盖引号、空格、标签损坏、缓存及计费 |
| CJK 回退字体没有粗斜体，或常规字误用了段落粗体 | 按实际字形和坐标匹配译文。优先使用离线同系列字形，缺少对应字形时采用倾斜或同色描边。通过 `ToUnicode` 保留实际字符 | 核对 5 处精确搜索、颜色、可提取文本、字重、字框和像素，避免把“量”复制为“量”。另按卷逐字核对两页 36 处短语，常规字只有空格也会判定样式缺失 |
| 译文方向互换、交替页或只生成双语版 | 按 `page_map` 选择译文页或译文所在表单，验证原文半页未变 | [浏览器用例](../web/e2e/workspace.spec.ts)通过 PDF.js 检查译文画布和下载。原生测试另比较原文像素 |
| 标记不可恢复或成品绘制指令不匹配 | 拒收损坏的响应。单段回退也失败时记入 `failed_ids`。可定位的样式核对失败写入 `style_issues`，告警为 `style_lost` | 普通模式列出受影响段落。严格模式失败且没有产物清单 |

已生成的文件保留原状。修复前的文件需重新翻译。新的缓存键版本隔离了旧译文。`ocr=on` 按设计关闭富文本翻译，带文字层的文件优先用 `auto`。扫描图片本身通常没有字重或颜色语义。字体系列、复杂竖排、装饰线、任意变换或每个字距的完全复刻不在本次验证范围内。

[两种翻译路径的对照](measurements/rich-routes.json)还发现，批量 LLM 回调和逐段机器翻译在公式前分别保留了两个和一个空格。原件的公式另起文字片段，片段自身以空格开头。两条路径选用的倾斜字体也不同。绕过缓存仍能复现这两处差异。两份 PDF 都有五处正确强调和上标 2，合并连续空白后文字相同。按同一协议比较，[9 个适配器](measurements/protocol-cache.json)各自首次和再次翻译的文字及渲染像素均相同。

## 逐项核对

| 设计项 | 核对结果 | 代码或验证入口 |
| --- | --- | --- |
| 1.1 依赖规则 | 按锁文件复建，另用 Wheel 元数据独立解析。核对 15 组平台和版本，记录 macOS 14 的 OpenCV 例外及解除条件。本次将间接依赖 chardet 更新至 7.8.0 | [二进制矩阵](measurements/platforms.json)、[锁文件](../uv.lock) |
| 1.2 锁定组合 | 固定 BabelDOC 0.8.2，声明直接使用的 PyMuPDF、ONNX Runtime 和 Starlette。按平台实装记录版本、导入位置和实际执行后端 | [项目配置](../pyproject.toml)、[安装记录](measurements/installed.json)、[前端锁文件](../web/package-lock.json) |
| 1.3 支持范围与资源 | Linux x86-64 原生执行，分列安装、资产、常驻及峰值内存。平台解析和原生运行分别记录。导入与帮助命令检查网络、数据库、用户目录和引擎导入 | [隔离测试](../tests/unit/test_imports.py)、[平台矩阵](validation.md#平台与交付范围) |
| 2.1 成功裁决 | 正文 401、批量回退、部分失败、术语 401、畸形响应、空数组及合法跳过均有独立用例。补齐不可见元数据、纯非文本和原样返回三种枚举 | [裁决实现](../src/pdftrans/engine/babeldoc/verifier.py)、[结果矩阵](architecture.md#判断一份-pdf-是否成功) |
| 2.2 段落与分卷 | 逐卷读取压缩记录，核对覆盖页、段落和公式。未知枚举、冲突、缺失或损坏记录无法证明成功。普通模式失败数为未知，严格模式拒发 | [阶段解析](../src/pdftrans/engine/babeldoc/captures.py)、[异常记录测试](../tests/unit/test_verifier.py) |
| 2.2 目录与页码 | 工作、捕获、暂存、已发布目录分离。选页、保留全文、双语顺序、跨空分卷和仅双语分别核对。已修复省略父章节后的书签误归属 | [选页实现](../src/pdftrans/engine/babeldoc/selection.py)、[工作目录](../src/pdftrans/storage/workspace.py) |
| 3.1 分层 | 仅引擎适配层引用 BabelDOC。CLI、SDK 和服务共用配置、翻译管线和结果模型。服务独占工作区和状态库 | [隔离测试](../tests/unit/test_imports.py)、[架构](architecture.md) |
| 3.2 状态与发布 | Worker 只写暂存区。JobManager 核对任务、尝试及代次后独占发布，按提交结果清理，等待空闲确认再调度。新增执行前 PDF 和词表分块哈希核对 | [任务管理](../src/pdftrans/runtime/job_manager.py)、[恢复测试](../tests/integration/test_recovery.py) |
| 4.1 标识 | 包、导入和命令统一为 `pdftrans`，展示名为 pdfTrans。移除 v2 参数、配置和 API 垫片。本次未注册或发布 | [入口](../src/pdftrans/__main__.py)、[使用说明](../README.md) |
| 4.2 构建入口 | 原有 6 个入口已迁移或合并，移除 DirectML。手工工作流只验证和构建，正式发布需要匹配的标签 | [逐项迁移表](validation.md#构建入口迁移与发布) |
| 4.3 仓库布局 | Python 源码、前端、脚本和测试分开，保留 3 份历史 PDF。构建检查逐文件核对源码、Wheel 和安装后的包 | [打包验证](../scripts/check_dist.py)、[历史样本](measurements/historical.json) |
| 5.1 配置与服务 | TOML 原子写入，密钥只保存环境变量引用。保留、替换、清空分开处理。9 个协议适配器及 10 个预设通过本地 HTTP 契约检查。各协议另跑严格模式富文本翻译 | [配置](configuration.md)、[适配器测试](../tests/contract/test_adapters.py)、[九份成品检查](measurements/style-adapters.json) |
| 5.2 双桥接与 OCR | 正文与术语分别计量，能力探测零请求。检查普通及 LLM 回调、公式和成对样式标签、三种 OCR、原生离线 ZIP | [桥接](../src/pdftrans/engine/babeldoc/bridge.py)、[离线验证](../scripts/check_offline.py) |
| 5.3 并发与故障 | 单个常驻模型。每次重试重新领取许可，退避期释放并发位。首个致命错误优先，在途未确认用量另计。取消宽限与替补启动分开测量 | [配额](../src/pdftrans/translators/quota.py)、[进程测试](../tests/integration/test_worker.py) |
| 5.4 接口与恢复 | 单文件任务、批次汇总及 ZIP、幂等冲突、事件补发、写超时、Range 续租、过期回收和重试快照均有检查。等价有限页码区间合并后参与幂等摘要 | [API](api.md)、[接口测试](../tests/integration/test_api.py) |
| 5.4 本地调用 | 本地直跑独立于服务任务库，文件整组避让同名。SDK 提前关闭会协作取消。进度有界合并，终态独立传递 | [SDK 测试](../tests/unit/test_sdk.py)、[CLI](../src/pdftrans/cli/main.py) |
| 5.5 共享模式 | 非回环要求显式共享与鉴权。浏览器校验会话、Origin 和 CSRF，脚本使用 Bearer。成员与本机管理员权限分开 | [鉴权守卫](../src/pdftrans/server/auth.py)、[部署指南](deployment.md) |
| 5.6 缓存与磁盘 | 按有效请求计算 SHA-256。合并并发的相同单条请求。原始批量响应不入库，回退行引用独立验收过的单段译文。卷间复用要求引擎逐段验收，跨任务复用还须整份成品核验通过。LLM 按提示词中实际生效的手动词条复用。自动术语按本卷提取记录和最终词表核对。禁用缓存时全程绕过。检查跨进程代次、延迟写入、容量水位及空闲维护 | [两级缓存](../src/pdftrans/storage/cache.py)、[验收反例](../tests/unit/test_accepted.py)、[回退行核验](../tests/unit/test_recovered.py)、[术语核验](../tests/unit/test_terms.py)、[Token 用量](tokens.md) |
| 5.7 阅读器与分发 | 按需加载 PDF.js，释放文档、渲染任务和画布。双栏使用页码映射，无法确认时禁用联动。静态清单涵盖 Worker 和四类离线资源 | [阅读器](../web/src/Reader.tsx)、[打包钩子](../scripts/build_hook.py)、[大文件测试](../web/e2e/reader.spec.ts) |

## 阶段与实证边界

| 阶段 | 实际核对范围 | 对应实验与证据 |
| --- | --- | --- |
| Phase 0 固定基线 | 6 个构建入口、依赖矩阵、零副作用检查、安装和资产大小、空闲与峰值内存。记录旧版、最小入口和新版各 30 轮 | 实验二 [冷启动](measurements/cold-current.json)、[服务驻留](measurements/residency-current.json) |
| Phase 1 原生翻译 | 使用真实版面模型、排版器和 PDF 写入器。按场景核对终态、产物、公式、文字样式、书签、选页、OCR、术语和计量 | 实验一 [原生用例](../tests/babeldoc_bridge/test_engine.py)、[核验异常](measurements/evidence.json) |
| Phase 2 连续执行 | 同一 Worker 连跑 10 篇论文，另测 5 个取消和故障时点。检查模型加载、请求次数、进程树、缓存命中与临时目录 | 实验二、三 [论文结果](measurements/verified-papers.json)、[缓存](measurements/cache-current.json)、[配额](measurements/quota.json) |
| Phase 3 恢复与打包 | 验证状态提交、事件补发、幂等、原子发布和故障清理。直装与重建两条路径都用安装后的服务测试浏览器下载 | 实验三、四 [故障用例](../tests/integration/test_recovery.py)、[回归结果](measurements/review.json) |
| Phase 4 多端交付 | 本地协议模拟、40 页双栏滚动、离线恢复、Linux x86-64 容器及 Windows 交叉打包已纳入验收。其他原生平台见下文 | 实验四 [阅读器](measurements/reader-review.json)、[容器](measurements/container-current.json)、[离线资产](measurements/offline.json)、[平台边界](validation.md#平台与交付范围) |

- Linux x86-64 的原生引擎、浏览器、离线恢复与非 root 镜像可在当前环境运行。Windows x64 能交叉打包和检查归档，原生无弹窗启动依赖 [Windows 验收](../scripts/check_windows.py)。Linux ARM64 和 macOS ARM64 仍需目标机证据。不能用依赖解析代替这些结果。
- 翻译响应均来自回环模拟服务。线上模型可用性、账户权限、实际费用和翻译质量未验证。严格核验不判断译文语义。
- 按第 5.1 节后置外部 CLI 翻译器、Workflow、第三方插件、URL 导入与多 Worker 池。旧免费端点、ClaudeCode 和 Xinference 专用适配器按设计移除。
