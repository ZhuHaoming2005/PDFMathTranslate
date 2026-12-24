# 部署指南

[返回首页](../README.md) · [配置](configuration.md) · [服务 API](api.md)

## 个人使用

`pdftrans serve` 默认监听 `127.0.0.1:7860`。这个模式把可以从回环地址访问服务的本机用户视为管理员。多人共用的机器可设 `--admin-token-env PDFTRANS_ADMIN_TOKEN` 强制本机登录。首次打开页面时，如无服务配置，请添加一项并核对将要接收文档文本的端点。

同一工作区只能由一个服务进程持有。另一个实例需要独立的 `--workspace`，请勿以多个 Uvicorn worker 指向同一路径。工作目录应放在支持 SQLite 文件锁和同卷目录改名的本地磁盘，避免网络共享盘。配置、模型、翻译缓存与任务工作区的具体位置见[路径表](configuration.md#路径与优先级)。

## 单一受信团队

所有成员均可使用已批准的服务提交文档，查看同一队列、用量和结果，下载原文与已完成的译文。取消、重试、测试或编辑服务、管理缓存需要本机管理员权限。需要互相隔离的用户应使用不同服务与工作目录。这里没有多租户隔离，也没有按成员分账。

先在服务进程的环境中配置不同的高强度成员令牌和管理员令牌，配置好服务端所需的供应商密钥，再启动服务。

```sh
pdftrans serve --host 0.0.0.0 --port 7860 --shared \
  --member-token-env PDFTRANS_MEMBER_TOKEN \
  --admin-token-env PDFTRANS_ADMIN_TOKEN
```

- 非回环监听必须显式启用共享模式且提供有效成员令牌，否则启动失败。
- 共享模式下管理员令牌是可选的。未设置时，预先用 CLI 或 TOML 配置服务。本机浏览器使用管理员令牌可编辑配置和管理缓存。来自其他机器的管理员令牌会被拒绝。
- 用防火墙或受信网络限制可访问的客户端。默认 HTTP 不提供传输加密。在非可信链路上请使用受保护的隧道或同源 TLS 部署。切勿将免登录回环服务通过代理暴露给其他人。
- 内置命令关闭代理头推断，按直接连接的来源判断本机权限。反向代理若从回环访问后端，须在代理层阻止远程管理操作。不要把管理员令牌交给代理用户。使用外部前缀部署时应通过 ASGI `mount` 保留正确的 `root_path` 和浏览器可见的协议与主机。子路径末尾需要斜杠。
- 浏览器使用同源 HttpOnly、SameSite=Strict Cookie，会话有效期 12 小时，服务重启后需重新登录。脚本可用 Bearer，令牌不应放入 URL。跨设备使用 CLI 时设置客户端 `PDFTRANS_TOKEN`。

## Docker

构建过程用 Node 生成界面，以锁文件安装 Python 环境。运行镜像包含 Python、系统运行库、英文 OCR 语言数据和 `tini`。最终用户为 UID 和 GID 10001，家目录为 `/data`。默认命令仍遵循仅回环监听策略。从宿主机经端口映射访问时，需在容器内显式启用共享模式。

使用企业 HTTPS 代理且基础镜像尚未信任其签发机构时，可以运行 `docker build --secret id=ca,src=/path/to/ca-bundle.crt -t pdftrans:local .`。文件应为包含所需公共根证书和组织根证书的 PEM 证书包，不含私钥。BuildKit 仅在构建时挂载它，APT 的下载用户也可读取。运行时信任配置独立于这一选项。

保留默认的 `tini -- pdftrans` 入口。它向服务转发停止信号，并回收 Worker 异常退出后被容器的 1 号进程接管的子进程。自建镜像或覆盖入口时，请使用能回收子进程的初始化程序，例如 Docker 的 `--init`。普通 Linux 主机通常由系统的初始化程序负责此事。

示例在宿主机回环暴露端口。先让环境中已有 `PDFTRANS_MEMBER_TOKEN` 和 `DEEPSEEK_API_KEY`。配置命令只保存密钥的变量名。

```sh
docker build -t pdftrans:local .
docker volume create pdftrans-data
docker run --rm -v pdftrans-data:/data pdftrans:local \
  profile set main --preset deepseek --api-key-env DEEPSEEK_API_KEY --default
docker run --rm -v pdftrans-data:/data pdftrans:local assets warmup
docker run --rm --name pdftrans -v pdftrans-data:/data \
  -p 127.0.0.1:7860:7860 -e PDFTRANS_MEMBER_TOKEN -e DEEPSEEK_API_KEY \
  pdftrans:local serve --host 0.0.0.0 --shared --member-token-env PDFTRANS_MEMBER_TOKEN
```

宿主机浏览器是容器外的客户端，用成员令牌登录。如需调整服务，停止实例后使用相同的数据卷运行 `profile set`，再启动实例。使用绑定目录时，确保 UID 10001 对 `/data` 可写。容器中的 `127.0.0.1` 指向容器自身，宿主机模型需配置容器可以到达的服务地址。

离线时将预热命令替换为下列导入命令。请确保目录对 UID 10001 可读。可以在禁网状态下确认模型执行提供程序。

```sh
docker run --rm --network none -v pdftrans-data:/data -v "$PWD/assets:/assets:ro" \
  pdftrans:local assets import /assets
docker run --rm --network none -v pdftrans-data:/data pdftrans:local doctor
```

## Windows x64 绿色包

`pdftrans-3.0.0-win-x64.zip` 包含官方 CPython 3.14.11 嵌入式运行时、锁定依赖和完整界面。模型、字体及 OCR 语言数据单独准备。直接解压到可写目录后，在包内 PowerShell 运行下列命令。

```powershell
.\pdftrans.cmd --version
.\pdftrans.cmd assets warmup
.\pdftrans.cmd doctor
.\pdftrans.cmd serve
```

要隐藏控制台，可双击 `Start pdfTrans.vbs` 启动，再用 `Stop pdfTrans.vbs` 正常停止。系统禁用 Windows Script Host 时可直接运行 `.\runtime\pythonw.exe .\runtime\launcher.pyw`，停止时在命令末尾加 `stop`。启动器只在父进程启动 Uvicorn，并在监听就绪后打开浏览器。若需保留前台日志，请使用 `pdftrans.cmd serve`。

配置和任务保存在 Windows 用户目录中，移动或删除解压目录不会清空这些数据。缺少系统运行库时，请按微软的指引安装对应的 [x64 Visual C++ Redistributable](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist)。此版的 Windows 原生运行状态见[验收记录](validation.md)。
