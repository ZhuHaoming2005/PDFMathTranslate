# Deployment guide

[Home](../README.md) · [Configuration](configuration.md) · [HTTP API](api.md)

## Personal use

`pdftrans serve` listens on `127.0.0.1:7860` by default. Any local user who can reach the loopback service has administrator access. On a shared computer, set `PDFTRANS_ADMIN_TOKEN` in the server environment and pass `--admin-token-env PDFTRANS_ADMIN_TOKEN` to require login. On first launch, add a profile and check which endpoint will receive your text.

Run one server process per workspace. Give each additional instance a distinct `--workspace`. Multiple Uvicorn workers cannot share a workspace. Use a local disk that supports SQLite locking and same-filesystem directory renames. See [paths and precedence](configuration.md#paths-and-precedence) for the separate configuration, asset and cache directories.

## One trusted team

All members can submit documents through approved profiles, inspect the same queue and usage, and download originals and results. Only a local administrator can cancel, retry or delete jobs, test or edit profiles, and manage the cache. Use separate deployments and workspaces for users who need isolation. The server has no per-member billing.

Set distinct, strong member and administrator tokens in the server environment, along with any provider credentials. Pass the variable names to the server.

```sh
pdftrans serve --host 0.0.0.0 --port 7860 --shared \
  --member-token-env PDFTRANS_MEMBER_TOKEN \
  --admin-token-env PDFTRANS_ADMIN_TOKEN
```

- Binding to a non-loopback address requires `--shared` and a valid member token.
- The admin token is optional in shared mode. Without one, configure profiles in TOML or with the CLI before startup. Only a local connection can use an administrator token.
- Restrict access with a firewall or trusted network. Plain HTTP offers no transport encryption. Use a protected tunnel or same-origin TLS on untrusted links. Never proxy a login-free loopback instance to other users.
- The built-in command ignores forwarded headers. For TLS termination in shared mode, pass `--public-origin https://pdf.example.org` and configure the proxy to set the matching public `Host`, including any nonstandard port. Restrict backend access and reject unexpected hosts at the proxy. Requests for this host use secure cookies and cannot act as local administrators, even through a loopback proxy. To serve a path prefix, use an ASGI mount with the correct `root_path`, browser-visible scheme and host. Include the trailing slash on the prefix.
- The browser uses a same-origin `HttpOnly`, `SameSite=Strict` cookie. Sessions last 12 hours and end on restart. A new login evicts the oldest session at 1,024 sessions. Browser login and Bearer requests share a limit of ten authentication failures per minute. Further attempts return HTTP 429 with `Retry-After` until the window ends. Existing browser sessions remain usable. The server counts failures by direct peer and separates the configured public host from direct local access. Users behind the same proxy still share a public limit. Configure per-client limits at the proxy if needed. Scripts can use bearer authentication. Keep tokens out of URLs. Set `PDFTRANS_TOKEN` on remote CLI clients.

## Docker

The build compiles the UI with Node.js and installs locked Python dependencies. The runtime image includes Python, system libraries, English OCR data and `tini`. It runs as UID and GID 10001 with `/data` as its home. Port forwarding to the host requires shared mode inside the container.

If the build needs an enterprise HTTPS proxy, use `docker build --secret id=ca,src=/path/to/ca-bundle.crt -t pdftrans:local .`. Supply a PEM bundle with the required public and organization roots. Exclude private keys. BuildKit mounts the file during the build, including for the APT download user. Configure runtime trust separately.

Keep the default `tini -- pdftrans` entry point to forward stop signals and reap children after a worker crash. If you replace it, use an init process such as Docker's `--init`. On a regular Linux host, the system init process normally handles this.

This example exposes the port only on the host's loopback interface. Export `PDFTRANS_MEMBER_TOKEN` and `DEEPSEEK_API_KEY` on the host first. The profile stores the variable name.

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

Log in with the member token from the host browser. To edit the profile, stop the server, run `profile set` against the same volume and restart. If using a bind mount, grant UID 10001 write access to `/data`. Inside the container, `127.0.0.1` points to the container. For a model on the host, choose an address reachable from the container.

For offline deployment, replace warmup with the following import. Make the asset directory readable by UID 10001. The second command checks the available execution providers with networking disabled.

```sh
docker run --rm --network none -v pdftrans-data:/data -v "$PWD/assets:/assets:ro" \
  pdftrans:local assets import /assets
docker run --rm --network none -v pdftrans-data:/data pdftrans:local doctor
```

## Windows x64 portable package

`pdftrans-3.0.0-win-x64.zip` bundles the official embedded CPython 3.14.11 runtime, locked dependencies and the web interface. Prepare models, fonts and OCR data separately. Extract the archive into a writable directory and open PowerShell there.

```powershell
.\pdftrans.cmd --version
.\pdftrans.cmd assets warmup
.\pdftrans.cmd doctor
.\pdftrans.cmd serve
```

For a windowless launch, double-click `Start pdfTrans.exe`. Use `Stop pdfTrans.exe` for a graceful shutdown. Both launchers call the bundled `runtime\pythonw.exe` and `runtime\launcher.pyw` directly. No Windows Script Host installation is required. Only the parent process starts Uvicorn. The launcher opens the browser when the server is listening. Use `pdftrans.cmd serve` for foreground logs.

Configuration and jobs live in your Windows user profile and survive removal of the extracted package. If runtime libraries are missing, follow Microsoft's [x64 Visual C++ Redistributable instructions](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist). See [validation](validation.md#windows-portable-package) for native Windows test coverage.
