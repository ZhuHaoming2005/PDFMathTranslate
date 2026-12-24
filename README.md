# pdfTrans

pdfTrans 是面向个人和受信小团队的 PDF 翻译工具。它在本机用 BabelDOC 0.8.2 解析版面、恢复公式和生成 PDF，可输出译文、左右对照和交替对照。浏览器、命令行和 Python SDK 使用同一套配置与核验规则。

**文档会发往哪里**　原始 PDF 留在运行引擎的机器上。翻译器把段落、上下文和相关术语发给你选定的服务，可能产生费用。使用远程队列时，客户端还会把原始文件和术语表上传到该队列。首次使用需要明确选择服务。使用本机 Ollama 等自托管模型可让文本留在本机。

3.0 是独立发行线。包名、导入名和命令都为 `pdftrans`。旧版命令参数、配置文件和 Python 接口已移除。可以保留旧环境，用不同的虚拟环境试用新版。历史 PDF 样本位于 [tests/fixtures](tests/fixtures/)。

## 开始使用

使用 CPython 3.12～3.14，推荐 3.14.11。已构建的 Wheel 包含完整界面，运行时无需 Node.js。可以在下载 Wheel 的目录执行下列命令。

```sh
uv tool install --python 3.14.11 ./pdftrans-3.0.0-py3-none-any.whl
pdftrans --version
pdftrans assets warmup
pdftrans doctor
pdftrans serve
```

打开 [本机工作台](http://127.0.0.1:7860/)，点击“添加服务”，确认目标端点和模型，选择 PDF 并提交。列表会显示进度、警告、每份文档的用量和下载链接。阅读器可在原文、同步双栏和成品之间切换。多个文件分别排队，并可按批次下载 ZIP。

首次预热会下载模型和字体。如机器不能联网，在联网机器上执行 `pdftrans assets export ./assets`，复制整个目录后在目标机执行 `pdftrans assets import ./assets`，再运行 `pdftrans doctor`。离线包对应精确的引擎资产版本。使用远程翻译服务仍然需要连接相应端点。

**扫描件**　纯图片页需要本机 Tesseract 语言数据。例如英文本可安装 `tesseract-ocr-eng` 或让 `TESSDATA_PREFIX` 指向含 `eng.traineddata` 的目录。`--ocr auto` 为默认值。`on` 会关闭富文本翻译，`off` 遇到纯扫描文档会报告缺少文字层。

**保留富文本**　有文字层的论文建议保留默认 `--ocr auto`。程序会逐段核对粗体、斜体和文字颜色。目标字体缺少对应字形时，可能使用同系列字体子集、描边或倾斜。无法可靠定位的段落会在任务详情中列出。修复前生成的文件需要重新翻译，旧缓存不会用于新请求。

**减少重复翻译**　同一进程会合并同时到达的相同单条请求。批次里只有个别行丢失标记时，程序会在编号和结构可靠的情况下只重译受损行。后续卷可以复用逐段验收通过的结果，跨任务复用还要等整份 PDF 核验通过。每次都要求上下文、段落及标记一致。启用自动术语提取时，还会复用经提取记录和术语表核对的结果。处理敏感文档可用 `--no-cache` 跳过这些缓存。

默认保留原有提示词。首次翻译也想节省输入时，可在服务设置中去掉批量 JSON 的缩进和多余空格。提示词的格式变化可能影响实际模型的措辞。详见[用量对照和适用边界](docs/tokens.md)。

## 命令行

例如本机 Ollama 已提供 `qwen3:8b` 时可以使用下面的配置。示例不会安装或下载该语言模型。

```sh
pdftrans profile set local --preset ollama --model qwen3:8b --default
pdftrans profile list
pdftrans run paper.pdf -o ./translated --lang-in en --lang-out zh-CN --strict
pdftrans run a.pdf b.pdf -o ./translated --pages 1,3-5 --only-selected --mode dual --dual-layout alternating
```

使用云端服务前，先在运行 pdfTrans 的进程环境中设置供应商密钥。命令里只填写变量名。显式测试会发送一句短文本。

```sh
pdftrans profile set research --preset deepseek --api-key-env DEEPSEEK_API_KEY
pdftrans profile test research
pdftrans run paper.pdf -p research --extract-terms --glossary terms.csv --no-cache -o ./out
pdftrans run --help
```

- `--mode both` 为默认值。`mono` 仅生成译文，`dual` 仅生成双语版。默认保留未选页面，页码从 1 开始。
- 输出文件采用 `paper.mono.pdf`、`paper.dual.pdf` 等名称。同一篇的任一文件重名时，整组使用同一个 `-1`、`-2` 等后缀，保留先前的输出。
- 普通模式会列出未译段落及其编号。`--strict` 在出现失败段落、公式或样式丢失、服务全部原样返回或缺少核验证据时阻止发布。术语提取失败单独警告。CLI 会继续处理后续文件，有失败或部分失败时返回非零退出码。
- 本地 CLI 和 SDK 直接执行，输出不受服务端清理策略影响，各自单独限流。使用 `pdftrans run paper.pdf --server http://127.0.0.1:7860 -o ./out` 可共享队列和配额。鉴权令牌由客户端环境变量 `PDFTRANS_TOKEN` 提供。

## Python SDK

在应用的 Python 环境中安装同一个 Wheel。下面的例子使用已保存的默认服务。

```python
from pdftrans import translate

if __name__ == "__main__":
    result = translate("paper.pdf", output_dir="out", options={"strict": True})
    print(result.status, result.error, result.summary, result.warnings)
    for item in result.manifest:
        print(item.filename)
```

多文件可从 `pdftrans` 导入 `DirectRunner`，用 `with DirectRunner() as runner` 复用版面模型，逐次调用 `runner.run(...)`。如果当前进程只用于翻译，可传入 `release_memory=True`，逐篇释放进程内的 PDF 图像缓存。多文件 CLI 默认启用此选项。

在异步程序中使用 `translate_stream`。提前退出时用 `aclosing` 触发协作取消并等待资源释放。

```python
from contextlib import aclosing
from pdftrans import translate_stream


async def run():
    async with aclosing(translate_stream("paper.pdf", output_dir="out")) as events:
        async for event in events:
            if event.type == "result":
                return event.result
            print(event.stage, event.progress)
```

引擎保存文档时可能派生子进程，请保护脚本主入口。SDK 尊重宿主程序的多进程设置。Linux 上使用 Python 3.12 或 3.13 的多线程应用，建议在程序入口及创建线程之前调用 `multiprocessing.set_start_method("forkserver")`。

## 部署和开发

| 目的 | 指南 |
| --- | --- |
| 配置、环境变量、服务端点、缓存与 OCR | [配置与翻译服务](docs/configuration.md) · [示例 TOML](docs/config.example.toml) |
| 团队权限、Docker、Windows 绿色包 | [部署指南](docs/deployment.md) |
| HTTP 提交、幂等、事件、Range、重试 | [服务 API](docs/api.md) |
| 代码结构、结果裁决、故障恢复 | [架构与维护](docs/architecture.md) |
| 减少重复请求、用量与缓存范围 | [LLM Token 用量](docs/tokens.md) |
| 实测平台、样本、性能、测试与发布 | [验收记录](docs/validation.md) |
| 设计逐项复查、富文本修复及已知边界 | [重构复查](docs/refactoring-audit.md) |

从源码开发需要 [uv](https://docs.astral.sh/uv/) 0.14.0、Node.js 26.15.1 和 npm 12.2.3。仓库根目录下运行如下命令。

```sh
uv sync --locked
cd web
npm ci
npm run build
cd ..
uv run --locked pdftrans serve
```

生成可分发文件前先完成前端构建，然后执行 `uv run --locked python scripts/check_dist.py`。更多测试命令参见[验收记录](docs/validation.md)。

本项目按 [GNU AGPL v3](LICENSE) 分发。PDF 内核来自 [BabelDOC](https://github.com/funstory-ai/BabelDOC)，阅读器使用 [PDF.js](https://mozilla.github.io/pdf.js/)。第三方组件和资产遵循各自许可。
