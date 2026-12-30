# 检测机构在线预览

独立查看器只接收已确认的机构二维码地址。每次查询创建一个临时用户和独立的浏览器进程，关闭后丢弃会话。浏览器使用独立网络命名空间，由工作台对照二维码地址核准同一站点的 HTTPS 请求。工作台只在内存中比对在线页面，保留结果、页数和核验依据，不保存在线预览的文件副本。员工手工提交机构原件仍按原有方式归档。

## 安装与更新

当前验证环境为 Ubuntu 26.04 x86_64、systemd、AppArmor。依赖版本锁在 `deploy/issuer-runtime` 中。用独立的构建目录执行 `npm ci --ignore-scripts`。在构建目录使用 Node 的 `zlib.brotliDecompressSync` 解压 `@sparticuz/chromium/bin/chromium.br` 和 `swiftshader.tar.br`。将生成的 chromium、swiftshader 库和清单、node-linux-x64/bin/node、node_modules/playwright-core 分别安装到 `/opt/env-issuer-viewer`，保留 playwright-core 的 node_modules 目录层次。所有权为 root，程序可执行，服务用户只读。更新时先在隔离环境验证兼容性，定期更新浏览器及 Node 版本。

将本目录的 issuer_viewer.cjs 安装到同一目录。将 env-issuer-viewer.apparmor 安装为 /etc/apparmor.d/env-issuer-viewer 并用 apparmor_parser 加载。该配置仅针对上述固定路径的浏览器开放沙箱所需的用户命名空间，保留系统其他限制。将 socket 和对应 @.service 单元安装到 /etc/systemd/system。执行以下命令。

```sh
systemctl daemon-reload
systemctl enable --now env-issuer-viewer.socket
systemctl is-active env-issuer-viewer.socket
```

## 验收与降级

离线运行 tests/browser/issuer_preview.cjs 和 tests/test_issuer_preview.py。用模拟的双语报告页确认只点击预览且不会触发下载。机构要求登录、出现验证码、授权失败或无法完整核对时交给人工。不得在工单或日志里保存二维码地址、浏览器会话或机构响应。保留人工核验入口。

如需临时关闭，执行 `systemctl disable --now env-issuer-viewer.socket`。工作台回到只查询受支持的机构入口。关闭后不会重置既有审核结果。
