# GAS

麦格米特绿色产品GPM管理平台 · Megmeet Green Product (GPM) Management Platform

供应商从认证任务进入，同屏填写均质材料、成分和重量，上传成分报告与测试报告。内部审核员发布材料后，可以按料号判定、按 CAS 追溯及按客户模板导出。

前端构建使用 Node.js 20.19+ 或 22.12+，采用 React 19 和 Vite，构建产物由同一台 Ubuntu 服务器的 Nginx 与 Flask 提供。服务器运行应用时使用已构建的静态文件。本地修改前端后，在 `frontend` 目录执行 `npm ci` 和 `npm run build`，产物写入 `static`。

主机为 `10.4.56.62`，新版 ERP 正式地址为 `https://gpm.megmeet.com/api/erp/v2`。生产配置 `ENV_AUTH_MODE=iam_supplier`。获授权且已启用的 IAM 员工默认可查询、审核本人或公共待办、导出和补发。管理员另可维护账号、公告及系统设置。供应商和系统接口账号沿用各自的权限。

`deploy/employee_administrators.sql` 将符合条件的旧 IAM 只读账号迁为业务审核员（`reviewer`）并同步姓名，不授予管理员权限。发布前后均须核对 `employee_administrator` 中的授权和 `ENV_IAM_ADMIN_NAMES` 保护名单。管理员在「系统设置 → 员工权限」调整其他非保护员工的权限或状态后，该员工的原会话立即失效。

会话有效期自登录起为 8 小时，退出后立即失效。ERP 服务端的两类令牌新签发后均有效 12 小时（43,200 秒）。由 `/Authentication/GetToken` 签发的令牌用于 `/SyncService/…` 和 `/api/erp/v1/…`，由 `/api/erp/v2/token` 签发的令牌用于 `/api/erp/v2/…`。已有令牌按其中的 `exp` 到期。MCP 只读账号使用按料号、材料、CAS 和判定的查询接口。现有对接账号的工作台概览仅返回自身账号和业务日期。

供应商使用 ERP 厂商代码登录。主档同步后，管理员在「供应商管理」开通账号并发送激活邀请，供应商自行设置密码。供应商可查看本厂资料、任务和报告，停用主数据或重置密码后原会话失效。普通员工也可按活跃状态、最近登录和供应商状态组合筛选。最近登录支持从未登录及北京时间日期区间，统计、翻页和 Excel 导出使用同一筛选范围。

报告复核和客户交付补件通过麦米模型网关 `https://tokenkey.megmeet.com/v1/chat/completions` 调用 `deepseek-v4.1-flash-1214`。网关接收固定的通用复核或补件问题。报告原件、供应商申报值、实际差异和补件清单都在工作台本地处理。审核员可在待审核材料中编辑意见草稿，确认后才执行退回。

运维人员将公司签发的 `tk-` 开头密钥保存到 62 的 `/etc/env-workbench-secrets/company-gateway.key`，授予应用账号读取权限。如需使用其他文件位置，可将 `ENV_COMPANY_MODEL_KEY_FILE` 设为该文件的绝对路径。可选的离线复核建议文件默认为 `/etc/env-workbench-secrets/company-gateway-guide.json`，由 `ENV_COMPANY_MODEL_GUIDE_FILE` 指定替代路径。公司标准、豁免和正式认证结论仍由工作台规则和审核流程处理。

员工可在「监控日志 → AI 模型调用监控」查看当前网关密钥状态、最近成功时间、各环节的请求次数、流量和网关返回的 token 用量。切换前的模型调用保留在对应时段的历史用量中，本地复用与回退另行统计。

供应商的 RoHS 和 MSDS 先在服务器读取 PDF 的文字层，配置 DeepSeek 连接后可在原件填报草稿里用模型补读。供应商选页并点击补读后，系统向模型服务发送该页渲染图。模型结果带原件页码，供核对后用于草稿。限制文字提取的 PDF 由人工核对。监控记录调用状态、耗时、流量和 token 用量。关闭该入口可设置 `ENV_REPORT_VISION_ENABLED=0`。

登录后点「操作手册」即可按章节阅读、搜索并下载 PDF。员工只可查阅员工手册，供应商根据当前界面语言查看中文或英文供应商手册。

通过 IAM 登录的员工可在「MCP 插件平台」生成有效期 30 天的个人凭据，复制该页的配置，加入公司 DSH 对应的 profile patch。服务地址为 `https://gpm.megmeet.com/mcp`，通过 Streamable HTTP 提供按订单或料号查任务、查任务节点、查认证状态和查材料版本四个工具。换发或撤销后旧凭据失效。DSH 使用单独的个人凭据，服务端按当前员工权限返回流程摘要，调用记录可按员工和请求编号追溯。

报告预览沿用原件访问权限，按页在本机生成，支持跳页、放大和下载原件。超过预览上限或渲染失败时可下载 PDF 核对。MSDS 核对会在质量基准明确时将同一 CAS 的申报含量与原件区间比较。

RoHS 上传后自动识别二维码，仅访问受支持的机构入口，不外发供应商 PDF。自动验真必须取得机构 PDF 原档并完成比对。遇到验证码、登录要求或仅有在线阅览页，须人工核验。无可用二维码时提示「无二维码，需人工核验」，其他检查继续。完整比对且报告编号、签发日和红章差异均满足条件时可自动确认仅加盖章，保留原始差异及单独的确认记录。其余差异由员工核对。结果绑定对应版本与文件指纹。依赖 PyMuPDF、zxing-cpp 和 Pillow。

启用 `deploy/env-workbench-issuer.timer` 前，在同名 service 的本机 drop-in 中将 `ENV_ISSUER_AFTER_ID` 设为启用前的最大 evidence.id。仅处理新送审的非测试 RoHS 报告，每次最多 3 份。用 `report_issuer_worker.py --after-id 编号 --preview` 检查范围，保留首次配置的编号。

冲突矿产中的 IQC 候选独立于 ERP 和 BOM。启用 `ENV_MES_IQC_ENABLED=1` 后，使用已授权的 GPM MES 查询身份及相同查询标识调用 `query_iqc`，按送检日完整分页。只在 ERP 供应商编码与名称均匹配时记录厂家。通过 `env-workbench-iqc.timer` 每轮最多补 3 个完整日，回补进度保存在服务状态目录。未启用该直连方式时可使用 MCP。将只读凭据保存为 `/etc/env-workbench-secrets/iqc-mcp-key`，仅允许管理员和服务账号读取。使用服务环境执行 `mineral_iqc.py --date YYYY-MM-DD --inspect` 核实返回字段，再用 `--preview` 核对计数，确认后用 `--apply` 导入单日候选。来料检验只提供候选原厂。员工勾选后才用于调查。

当前正式环境的员工和供应商都从 `https://gpm.megmeet.com:7443/` 进入。IAM 只登记一个回调地址 `https://gpm.megmeet.com:7443/api/iam/callback`。员工登录请求如从 443 发起，会先切换到 7443 再申请授权。

配置 `ENV_IAM_BASE_URL`、`ENV_IAM_PUBLIC_ORIGIN=https://gpm.megmeet.com`、`ENV_IAM_CLIENT_ID` 和 `ENV_IAM_CLIENT_SECRET_FILE`。密钥保存在服务器私密目录，仅授权服务账号读取。如公司使用自建 CA，可配置 `ENV_IAM_CA_FILE`。保留原有的基础地址，使用单回调设置覆盖登录入口。部署时由 root 将 `single:https://gpm.megmeet.com:7443` 独占一行写入 `/etc/env-workbench-iam-origin`。若设置了 `ENV_IAM_EXTERNAL_ORIGIN`，该变量优先，须使用相同的单回调设置。由反向代理在 IAM 登录和回调请求中保留端口。ERP 和 MCP 对接地址保持不变。

验收时从内网和外网点击「IAM 登录」，确认授权请求中 `redirect_uri` 使用同一 7443 回调，认证后返回平台。切勿记录或转发完整授权链接、回调参数、会话或令牌。若 IAM 仅允许内网接入，请通过公司批准的远程办公网络访问。

## 按 11 项清单试用

下表对应《11项功能一致性核对表_清晰版.xlsx》中的 R1–R11。

| 项目 | 工作台操作与验收结果 | 接入现场需要的条件 |
| --- | --- | --- |
| R1 订单触发 | 在「认证任务」接收订单事件。系统按料号、供应商、厂家型号和品牌核对交易关系，记录订单行与过滤原因，重复事件返回原结果。同一来源未结案时沿用原 OPEN 任务及时限；有效且未变化的认证可复用并记录原任务与认证依据。 | ERP/SCM 提供有效交易关系、免触发原因和稳定的订单事件编号。复用需核对当前材料、关联、证据及标准，失效或变更后重新认证。 |
| R2 超期卡控 | 系统下发当天开始计时，默认 15 天，晚签收不延长期限，未签收也会逾期。可查看冻结状态和有责任人及有效期的例外放行。 | 采购下单和交期回复两个提交入口均需调用卡控接口，并在返回阻断时停止提交。历史任务下发日无法核实会显示缺口。 |
| R3 材料建档 | 在已签收任务点「填写资料」，录入材料类别、型号、自身供应商、CAS 成分与检测值，一次提交 MSDS 和测试报告。内部可审核发布或退回。 | 每份原件为 PDF，最大 20 MB。需先登记成分所用 CAS。 |
| R4 反查与报告对比 | 打开材料档案查看关联料号及历次报告原件。原件长期保留，报告有效期只影响判定；新版上传不会覆盖旧版原件。RoHS 与 MSDS 独立计版。RoHS 新旧版按报告所列供应商、样品、原材料和型号比较，MSDS 按成分比较。已删除草稿不参与计版。 | Ubuntu 定时任务生成到期提醒。通知记录可在工作台内查看；邮件投递依赖公司 SMTP 配置和有效收件人。 |
| R5 材料关联与重量 | 均质材料可直接挂料号，或经多层子部件关联。填写部件倍数、材料数量、单重和单位，按克汇总并显示占比。编辑既有关联保持原编号，已发布关联变更需内部复核。交付页可按项目、BOM、料号选定供货供应商，交付只计算选中来源的材料、重量及报告。 | 未选源的多供应商物料、失效或已删除的选定交易来源会阻断交付；同一供应商多个有效 MPN/品牌的精确绑定仍待扩展，当前维持待定。BOM 更新会保留仍在清单中的料号选源，移除的料号再次加入后需重新选源。 |
| R6 CAS 反查 | 在「CAS 影响范围」输入 CAS 号、物质名称或已登记别名的部分内容，查结构化成分记录涉及的材料、料号、BOM 及项目，可导出 Excel。 | 先维护 CAS 字典、成分、物料关联及项目 BOM。PDF 原文的全文检索需另行建设。 |
| R7 变更重认 | 接收物料或 BOM 变更，保留差异，重开认证任务。供应商也可从已发布材料发起修订，关联料号回到待重认状态，旧原件仍可查阅。 | 接入 PLM/TC、ERP 等变更源，提供准确的前后值及唯一事件编号。 |
| R8 客户交付 | 在产品管理按客户和版本下载空白模板。选定项目 BOM 后可下载资料工作稿和待补清单。正式资料包按客户要求检查来源、标准、报告和材料用量。 | 客户模板注明来源。已上传的空白原件按原文件提供；预设版式及仅保存列名的旧版本按页面标识下载。 |
| R9 逐料判定 | 审核员发布注明文件与条款的公司或客户标准。按材质分别比对检测值与成分，记录版本、报告和 PASS / FAIL / 待定。 | 环保负责人确认正式版本、材质适用范围和限值。缺标准、缺报告或需申报时可查看依据。 |
| R10 供应商资料 | 在「供应商资料」查看编码、名称、地址，维护姓名、职位、邮箱和电话。下发和提醒按所属供应商选取收件人。 | 源系统使用稳定的供应商编码同步主数据；供应商账号绑定同一编码。 |
| R11 调查与即时预判 | 供应商从环保调查任务查看主题和需求附件，填写反馈并回传文件。均质材料填报中可根据 RoHS 检测值查看超限提示并选择适用的豁免条款。 | 员工配置适用规则、维护豁免条款并审核供应商提交的资料。 |

## 2026-12-14 版本恢复要点

- 恢复旧版配置时核对入口。当前分端口部署使用员工端 `https://gpm.megmeet.com:7443/` 和供应商端 `https://gpm.megmeet.com:7442/`。ERP 仍使用原来约定的 API 地址。
- 这次新增的均质编号计数保存在 `material_daily_counter`，建表语句见两份 schema。恢复已有库时保留计数与材料数据，避免已删除草稿的编号被复用。每日按北京时间分配，首次保存时取号，修改和升级沿用原编码。
- 供应商管理导出、材料行审核和 ERP 待匹配复核均要求相应员工权限。操作步骤见 [员工手册](help_guides/employee.pdf)、[供应商手册](help_guides/supplier.pdf) 和 [Supplier manual](help_guides/supplier.en.pdf)。
- 仓库保存程序、当前网页构建产物和测试。还原正式环境还需使用受控备份，恢复数据库、报告原件、配置和密钥。MES 查询标识随备份单独保存，路径及权限见下文。旧版代码回退时也需核对与该版本对应的数据库和配置。
- 离线浏览器测试需要可用的 Playwright 和浏览器。前端依赖不包含 Playwright。单独安装时，设置 NODE_PATH 指向包含 Playwright 的 node_modules，供 tests/browser 和 deploy 下的工具使用。Windows 可设置 `GPM_BROWSER_CHANNEL=msedge` 后运行 `node tests/browser/draft_table_scope.cjs` 等用例。测试使用临时数据。

## 从 Git 仓库部署

以下相对路径均以本 README 所在的应用目录为准。Python 服务入口为 `wsgi.py`，物料认证、供应商填报和审核流程由 Flask 应用提供。新版 ERP 接入见 [v2 调用说明](references/erp_v2/对接说明.md)、[字段映射](references/erp_v2/字段对照.md) 和 [Postman 样例](references/erp_v2/ERP-v2.postman_collection.json)，v1 说明见 [旧版联调文档](ERP接口联调说明.md)，员工的 DSH 工具通过该应用的 `/mcp` 提供。要重建网页，在 `frontend/` 执行 `npm ci` 和 `npm run build`，确认生成 `static/index.html` 后，按下文 Ubuntu 部署步骤安装。

下列文件与数据通过公司内部渠道单独交付。克隆仓库后按表内路径配置或恢复。

| 项目 | 配置位置和用途 |
| --- | --- |
| 公司 A18 正式 Word 原件 | 恢复服务时将 2026-11-16 发行的受控文件放到 `references/standard-a18.docx`。新库或从 A17 升级时执行 `sudo bash /opt/env-workbench/deploy/manage.sh publish-a18`。命令核对原件 SHA-256 和第 4.1 节目录，再启用新版。数据库备份已含 A18 时，同一命令可复核当前内容。 |
| 公司 A17 历史 PDF 原件 | 放到 `references/standard-a17.pdf`，或通过 `ENV_A17_REFERENCE` 指向受控副本，供历史流程查看。 |
| 「老板」客户的 Word 空白声明模板 | 将客户批准的模板放到 `references/customer-boss-blank.docx`。缺少模板会影响该客户的 Word 声明试生成和包含声明的交付包。 |
| 华为 MCD V3.9 预设空白工作簿 | 从内部备份恢复核对过的 `references/customer-huawei-mcd-v3.9-blank.xls`，供员工下载原版式空白表。本版 SHA-256 为 `a7bc40c5c5dc5625a43e8aa0d90227f3087947f5f3c20f69917a599e5c1adf56`。 |
| 生产配置和 HTTPS 证书 | 使用服务器上的 `/etc/env-workbench.env` 配置环境，按其中的路径供应 IAM、ERP、模型和会话凭据。HTTPS 使用公司签发的证书链和配套私钥，按下文的 `deploy/enable-https.sh` 步骤配置。 |
| 历史业务与上传原件 | 从同一批内部备份恢复 `ENV_DATABASE_URL` 对应的 PostgreSQL 库及 `ENV_ATTACHMENT_DIR` 对应的附件目录。默认附件目录为 `/data/env-workbench/attachments`（独立数据盘）或 `/var/lib/env-workbench/attachments`。恢复后抽查同一报告能否按历史版本下载并核对摘要。 |

## Windows 本机试用

在本 README 所在目录打开 PowerShell，使用已安装的 Python 3.11 或 3.12 执行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py --local
```

程序在本机 8765 端口启动，并打开带一次性登录票据的页面。未带 `--seed` 时从空库开始，SQLite 数据与附件保存在项目的 `data` 目录。首次创建的“本机试用”账号具有内部审核权限。

可另开终端创建供应商账号，再用浏览器无痕窗口访问 `http://127.0.0.1:8765/`。将示例编码 S001 换成实际试点供应商编码。

```powershell
.\.venv\Scripts\python.exe manage.py add-user supplier01 --role supplier --supplier S001
```

若需试读既有项目拆分，可在停服后用**独立试验库**运行以下命令。包中的 170 个料号和 905 行均质材料按草稿导入，原型限值和示例结论不会成为正式标准。

```powershell
.\.venv\Scripts\python.exe app.py --local --db data\prototype.sqlite --seed '..\EW环保接入_MCP验证_交付包_20261103.zip'
```

## Ubuntu 内网试点部署

以下步骤针对专门分配给本项目的新 Ubuntu 主机。将本目录复制到该机，在含 `app.py` 的源码目录执行。安装脚本需要能访问 Ubuntu 软件仓库和所配置的 Python 包源。

```bash
sudo bash deploy/install.sh
sudo systemctl status env-workbench.service --no-pager
sudo bash /opt/env-workbench/deploy/manage.sh add-user env-reviewer --role reviewer
sudo bash /opt/env-workbench/deploy/manage.sh add-user supplier01 --role supplier --supplier S001
```

脚本安装 PostgreSQL、Gunicorn、Nginx 和 systemd 服务。浏览器通过已配置的域名访问。正式入口为 [GPM](https://gpm.megmeet.com:7443/)，IAM 回调为 https://gpm.megmeet.com:7443/api/iam/callback 。上述账号名为示例，首次创建时在终端输入并确认至少 12 位的密码。另有 `reader` 只读账号及 `integration` 系统对接账号。正式开放访问前，配置公司内网 HTTPS 入口，启用 `ENV_HTTPS=1` 并重启工作台服务。

数据库连接配置位于 `/etc/env-workbench.env`。安装时若检测到独立挂载的 `/data` 数据盘，报告原件保存在 `/data/env-workbench/attachments`，其余环境使用 `/var/lib/env-workbench/attachments`。备份 PostgreSQL、实际附件目录、部署配置及会话密钥，恢复演练应核对历史报告可下载、文件摘要一致，以及客户资料包可重新生成。

员工审核员和只读员工可进入「监控日志」，按访问请求或业务操作、异常状态及关键词查询，并翻页查看时间、操作人、供应商、状态、耗时和问题编号。详情以可读字段展示脱敏后的业务内容，页面还显示近 24 小时请求与错误、原件数量、存储盘余量及最近备份状态；空间偏低或备份失败时显示相应提示。供应商和接口账号无此入口或读取权限。页面请求失败时显示的问题编号可用于定位对应日志。

日常备份超过 36 小时没有成功记录时，监控显示备份逾期。备份恢复演练应使用隔离数据库和独立附件目录。

供应商在同一材料表单上传测试报告与成分报告 / MSDS；各版原件作为长期档案保留，报告到期、材料修订及新版上传均不删除历史原件。材料档案提供历次报告下载与版本比较。永久保留仍需管理员持续维护存储空间、独立备份和恢复演练；客户交付 ZIP 是临时生成文件，不等同于报告原件档案。

手工备份可运行 `sudo bash /opt/env-workbench/deploy/backup.sh`。备份包含数据库、报告原件、源代码、配置和会话密钥，并生成 SHA-256 校验清单，目录仅限服务器管理员访问。已配置的 IAM 密钥和本站 HTTPS 证书、私钥也会单独备份。恢复时按备份环境文件指定的路径还原这些文件及所属权限。客户 ZIP 导出在数据盘临时目录构建并随下载结束清理，避免整包占用应用内存。

`env-workbench-backup.timer` 按北京时间每天 03:30 执行备份，附加不超过 5 分钟随机延迟。备份对照同一数据库快照检查所有报告引用，并验证原件内容与 SHA-256 摘要；缺失或损坏会标记失败。相邻快照复用未变化原件，保留旧快照，避免每天重复占用相同文件的空间。员工监控页只读取安全的备份状态，不提供密钥和备份目录下载。原件及其历史版本不设自动删除日期，空间不足需扩容；同机备份仍需由公司备份平台提供异机保护。

MES 的 PCN 变更数据使用 `query_pcn_env_impact` 接口读取。将接口分配的查询身份配置在 `/etc/env-workbench.env` 的 `ENV_MES_PCN_USER_CODE`，将公司提供的查询标识单独放入 `/etc/env-workbench-secrets/mes-pcn-sql-id`（单行 UUID，root 所有，envworkbench 组可读，权限 0640，恢复时取同名备份文件）。启用 `env-workbench-mes-pcn.timer` 后每天北京时间 06:00 同步。查询范围从 2026-10-01 到运行时刻，按创建时间筛选，覆盖期间原单的后续更正。运维可用 `systemctl start env-workbench-mes-pcn.service` 立即刷新，员工可在「认证流程 → 变更」按 PCN 编码或料号查看变更前后差异和潜在影响。

由 62 本机提供 HTTPS 时，使用公司签发的完整证书链及配套 PEM 私钥执行 `sudo bash /opt/env-workbench/deploy/enable-https.sh /证书路径/fullchain.pem /私钥路径/private-key.pem`。脚本先验证域名、公有 CA 链、有效期和密钥匹配，再启用 443、HTTP 跳转和 Secure 会话 Cookie；配置或实际 TLS 健康检查失败会恢复之前的入口配置。私钥不写入源码目录。公司统一网关终结 HTTPS 时由网关配置证书，仍需启用应用的 `ENV_HTTPS=1`。

62 的正式站点是 `https://gpm.megmeet.com`。ERP、IAM 回调、MCP 和供应商密码设置链接都使用该域名。核对 HTTPS 健康状态时访问 `https://gpm.megmeet.com/health`。

默认 PostgreSQL 连接为 `postgresql:///envworkbench`。服务通过本机 Unix 套接字及 peer 认证，使用系统账号 `envworkbench` 访问同名数据库。维护时使用上面的 `sudo bash /opt/env-workbench/deploy/manage.sh ...`，脚本会切换到该系统账号，再创建工作台登录账号。

### MES 分销商自动同步

分销商名单取自 MES 合格供应商列表（`query_item` 的 `vendor` 查询）。沿用 `ENV_MES_PCN_USER_CODE` 查询身份。以供应商代码 CODE、企业名称、料号、制造商和型号核对。地点有启用记录就保留，只有全部明确停用才会停用仍由 MES 维护的供货关系。空结果、缺页和身份冲突都不会撤销供货。ERP 或人工维护过的记录优先。同步本身不会创建认证任务或发送邮件。

新环境在 `/etc/env-workbench.env` 中配置 `ENV_MES_VENDOR_ENABLED=1` 后执行安装，可自动启用定时器。已安装服务可直接执行 `systemctl enable --now env-workbench-mes-vendor.timer`。每轮结束 15 分钟后检查队列，成功后满 24 小时、失败后满 1 小时的厂商进入队列。每轮最多在 40 分钟内启动新的厂商查询，已开始的查询会继续到该厂商完成。连续 5 家失败时提前结束本轮。

管理员从「运营看板 → 系统巡检 → MES 分销商同步」查看最近结果。读取行数包含不同业务实体及地点，待复核条数按料号、厂商、制造商和型号汇总。排查单家时，在应用目录以服务账户加载同一环境，执行 `.venv/bin/python -B mes_vendor_sync.py --supplier 厂商代码` 预览。需要立即写入时附加 `--apply`。同一时间只允许一轮执行。需要暂停时先停用定时器，再等待本轮结束。

### 产品基础资料与补发

确认产品 BOM 唯一有效且编码与名称可核实后，`backfill_bom_basics.py --db 数据库地址` 可预览补齐范围。检查结果后加 `--apply --expect-sha256 预览指纹` 分批补齐，再用 `--verify` 核对。仅建立基础信息，正式物料资料到达后自动更新。未收到的环保要求或认证结果保持空白。

「产品管理」可按料号或 BOM 展开成员并导出各级子件。按直接母件核对单级数量，同一序号的多家候选来源或多个型号只计一次。待核对 BOM 的参考清单与型号相似的候选料号不计入正式产品结构、合规判定或正式导出。

「补发物料环保认证」支持一个料号勾选最多 100 家厂商，每家选一个来源。点「其他」按号码或名称搜索正式厂商。有效 BOM 可用于核实缺主档的产品。多家或未登记供货关系须明确确认，未登记关系仅供本次补发。系统在下发前复核来源、账号、业务邮箱、冻结、停用、免认证和在办情况。

### 到期提醒与邮件

Ubuntu 安装脚本启用 `env-workbench-notifications.timer`，每 15 分钟检查一次。管理员在「系统设置」维护任务和报告各自的提前天数、重复间隔和启用状态。默认提前 15 天、每隔 1 天提醒一次。

业务通知按供应商与收件邮箱分别汇总，发送前复核任务状态。邮件列出统计时间、未处理数、其中逾期数、本次通知数和办理路径。报告更新按均质材料去重，公告只计本次通知。管理员可在「系统设置 → 业务邮件台账」查收件人、投递状态及留存原文。已投递仅表示邮件服务器已接收。

```bash
systemctl list-timers env-workbench-notifications.timer --all
sudo journalctl -u env-workbench-notifications.service -n 30 --no-pager
```

默认只生成提醒，邮件保留为待投递。需要实际发送时，由管理员在 `/etc/env-workbench.env` 配置公司批准的 `ENV_SMTP_HOST`、`ENV_SMTP_FROM`；默认 STARTTLS、587 端口。按邮件服务器要求设置 `ENV_SMTP_SECURITY` 和 `ENV_SMTP_PORT`；需要认证时同时设置 `ENV_SMTP_USER` 和 `ENV_SMTP_PASSWORD`。配置生效后，定时任务将处理队列中的有效收件人。先用指定测试收件地址验证邮件送达，再接入正式联系人。

## 接口与首轮验收

- 登录使用 `POST /api/login` 与会话 Cookie。业务 POST 使用 JSON，携带 `Content-Type: application/json` 和 `X-Workbench: 1`。
- 新接入的六种 ERP 写入、批次回执与认证状态查询统一使用 v2 服务令牌。v2 独立于 `ENV_ERP_V1_AUTH`，未配置凭据时拒绝调用。默认使用已配置的环保系统 ERP 凭据，也可通过 `ENV_ERP_V2_TOKEN_CONFIG_FILE` 指定独立的受限配置文件。启用该选项时需将此文件纳入公司受控备份，勿将其加入仓库或联调包。
- ERP/SCM 的采购下单和交期回复提交点分别调用 `/api/erp/v1/control/purchase` 与 `/api/erp/v1/control/promise`。已同步且符合条件的供应商返回 HTTP 200，业务阻断返回 HTTP 409，未同步返回 HTTP 404。超时处理由双方联调确认。
- ERP 使用新的版本化 JSON 接口同步主数据、供货关系及订单，分别查询批次处理与认证状态。联调说明、合成样例及回执详见《ERP接口联调说明.md》。
- 在服务器 `/etc/env-workbench.env` 中设置 `ENV_ERP_V1_AUTH=direct` 并重启工作台服务。开启后，能够访问 GAS 的服务端均可直接调用已发布的 ERP v1 业务接口。Nginx 将实际来源地址交给应用，用于记录调用日志。
- 供应商确认收到需求后，可下载并填报。认证在补齐材料和使用重量后单独提交审核，调查由供应商回复后单独审核，调查逾期不参与采购冻结。
- 均质库保留历版原件。RoHS 录入固定十项，允许 ND、NA 和数值，ND/NA 按适用规则留待确认。RoHS 和 MSDS 分别按生效日起最多一年和五年计算有效期。原件在工作台内按 PDF 文字层和表格读取，纯扫描件由经办人查看原件填写。审核依据以确认的样品、正式适用标准和发布版本为准。
- 「麦米环保标准」提供现行 A18 原文和历史 A17 原文。物料认证第一阶段仅按 A18 分析本轮关联材料的用途、报告和适用条款。负责该任务的审核员可在待办列表查看摘要后直接通过或驳回。已通过全部关联均质材料校验后，审核员可就其他判断项进行人工复核，系统保留原判定和审核记录。均质材料入库审核检查材料资料、成分和报告，后续查询和交付引用有效的认证结果。CAS 字典可按 CAS 号和物质名称查询。公司员工通过 IAM 登录后可新增条目。系统检查 CAS 校验位和重复名称，保留来源和操作日志。审核员可导入小批量 CSV，必填 `cas,name`，可选 `source,source_ref`。公共名录可用 `import_cas_labels.py --missing-chinese-only` 预检中文名增量，通过后加 `--apply` 导入。
- 批量 CAS 源为 [PubChem Compound Extras](https://ftp.ncbi.nlm.nih.gov/pubchem/Compound/Extras/)。`prepare_cas_pubchem.py` 根据官方校验文件准备批量 CSV。`import_cas_pubchem.py` 通过 PostgreSQL COPY 载入包含来源的快照，保留已有条目。同一 CAS 对应多个 CID 时保留备选映射并提示核对。`deploy/cas-search-postgres.sql` 用于安装批量查询索引。可分别导入明确 CAS 标注和提交方同义词中校验通过的 CAS，快照编号应包括来源、日期和校验值。
- CAS 字典显示全库总数并逐页读取。`prepare_cas_titles.py` 从通过官方 MD5 校验的 `CID-Title.gz` 取出字典对应的 CID 标题。`import_cas_names.py --origin titles` 按原 CAS 对应的 CID 回填名称并保存来源。跨快照的多 CID 记录保留待核对状态，已有人工名称及别名保留。若已导入提交方同义名称，官方标题会优先用于没有冲突的条目。
- PLM/TC 或其他变更源向 `/api/action/change` 提交事件。EW/DSH 可通过 `mcp_adapter.py` 的四个只读工具查询料号、材料、CAS 影响范围和判定。部署时配置 `ENV_WORKBENCH_URL`、`ENV_WORKBENCH_USER`、`ENV_WORKBENCH_PASSWORD`；账号宜用 `reader`，远程地址使用 HTTPS。
- 在本目录运行 `python -m unittest discover -s tests -p test_mcp.py -v` 可复验 MCP。默认使用独立临时 SQLite 库，在本机启动 HTTP 服务，通过 stdio 验证四项查询、调用失败及只读账号的写入权限。
- 提供一张已签收订单、两份报告、一版签批规则和一个真实客户模板，从供应商填报一直走到资料包下载。随后修订报告，核查旧版本可追溯、原交付被阻断、关联料号重开任务。采购人员同时在 ERP/SCM 验证逾期供应商的下单和交期回复两个入口。


### 冲突矿产文件上传与安全网关

浏览器通过原生 `multipart/form-data` 上传文件，每份文件只发一次。请求地址包含 `filename` 和 `size`，由浏览器生成表单边界。员工上传名单或发布资料时，表单只含 `file`，资料类型 `kind` 和版本 `version` 随发布地址传入。供应商填报仍在表单中提交原厂、报告类型和替换信息。

上传使用当前页面的域名和端口。IAM 登录继续使用 `https://gpm.megmeet.com:7443`。若公司网关仅授权 443，员工可在公司内网点「内网文件上传 · 443」，在 `https://gpm.megmeet.com/` 新标签页重新选择文件。只带入菜单名称，未保存的表单及文件不转移。原页面仍走 7443，不跨端口提交或自动重传。

网关是否提供可读内容取决于终端及公司安全策略。服务端按实际收到的字节数校验大小，仍为公司加密格式时返回 HTTP 422 并停止处理。员工导入名单也可选「手动输入编码」，每行一家，最多 2000 行，预览后再加入待发名单。

本地执行 `node tests/browser/mineral_gateway.cjs` 可检查请求格式及失败后是否重复传输。执行 `node tests/browser/mineral_survey.cjs` 可在离线浏览器中检查员工发布和供应商填报提示。两项测试都使用模拟数据，实际解密效果需在授权设备上用无敏感内容的测试文件验证。

### ERP 待处理资料自动补齐

`auto_retry_erp.py` 沿用应用数据库连接。省略 `--apply` 时仅复核，打印汇总数量。带 `--apply --limit 400` 时，每轮最多写入 400 个缺失的 BOM 或供货来源。每个母件或供货来源单独提交。相同来源只有备注不同时沿用最后一份备注，原始报文均保留。已有版本、冲突记录、停用来源和资料不全的行保留给员工核对。历史认证申请只统计条件是否齐备，不调用认证下发或邮件发送。

- 正式环境使用本机 PostgreSQL 和服务账号，通过 Unix 套接字连接。先在事务外运行 `deploy/erp_retry_index.sql`，再安装同目录下的 `env-workbench-erp-retry.service` 和 `env-workbench-erp-retry.timer`，由 systemd 每小时第 17 分钟启动。
- 在「供应与接入 → ERP 联调」按批次查看逐行回执。运维可查看 `journalctl -u env-workbench-erp-retry.service`。applied 为实际写入数，skipped 为归并的重复行，held 含未满足条件的资料和未下发的流程。errors 大于零时检查失败行，保留原报文。
- 暂停后续自动补齐可停用该 timer。禁止用全量重放命令代替此任务，以免对外发送历史认证。

### ERP 自动认证申请的延迟处理

如果主档晚于 `SyncFlow` 到达，`erp_flow_retry.py` 会重新核对启用后首次收到、最新版本仍为待处理的 `TYPE=1` 行。启用前的消息及其修订、人工申请、演练来源、停用和免认证来源均不自动补发。每 5 分钟启动一轮，每轮最多处理 50 行候选。大批量时分轮处理。回执、流程、通知和审计在同一个事务中提交，通知由原邮件服务按现有设置投递。

- 先为现有数据库执行 `deploy/erp_flow_retry.sql`，新库随 schema 初始化。以应用服务账号、同一 `ENV_DATABASE_URL` 运行 `erp_flow_retry.py --enable` 固定起始归档号，已启用时再次执行不会移动起点。将 `deploy/env-workbench-flow-retry.service` 和同名 timer 安装到 systemd，重载单元并开启 timer。保留原有每小时补齐主档的任务。
- 直接运行脚本只读预览。使用 `journalctl -u env-workbench-flow-retry.service` 检查结果。checked 为本轮检查行数，ready 为候选，applied 为实际新建，skipped 为复用或跳过，changed 为写入前状态变化，errors 表示未完成的处理。员工可在「ERP 联调 → 旧接口收件箱」查看逐行原因、流程与通知条件。供应商账号和邮件推送需独立管理。
- 临时维护时停止 timer，等本轮服务结束，恢复后会继续处理停机期间收到的申请。需要重新划分范围时才使用 `--pause`，再次 `--enable` 将排除此前全部收件。回退代码前先停止该 timer 和服务，并备份策略表、回执、任务、通知和认证请求。停用服务不会撤销已有流程。
- ERP 端先发物料、分销商和制造商型号主档。`SyncFlow` 中的 `SUPPLIER` 按分销商 `CODE` 识别。对应料号、制造商及型号唯一匹配且启用时，申请可直接建立供货关系，无需另发 `SyncPartSupplierRel`。同一型号的每家分销商分别登记。已有停用和免认证设置保留，待核对的停用通知也会阻止新增。
- 建立关系时核对 `PART_ID`、`MPN_ID` 和完整型号，登记制造商档案中的型号 ID，另存申请的 `MPN_MODEL_ID` 供追溯。双方都未填型号名称时，仅在该料号和制造商下只有一个无名型号且申请带型号 ID 时建立关系。缺主档、型号冲突或匹配不唯一时保留待核对。
- 同一申请重试保持消息编号稳定。若作业 ID 等于物料 ID，独立申请应提供新的 `MESSAGE_ID`，无稳定消息编号时按原作业键去重。同来源在办流程与有效认证仍按业务规则复用。

## 审核与入口运维

- 同一供应商的待审物料与本轮关联的待审均质版本尽量由同一人办理。多单共用同一版均质时只审核一次。已开始的审核优先，未开始的关联审核随物料负责人分派，已开始或已结案的记录不改派。
- 「均质材料合计重量」按位置用量、层级倍数和单位换算后用十进制汇总。供应商新增、编辑或批量关联时可预览当前物料合计。实称读数以该轮称重照片为准，偏差要求仍为不超过 5%。
- A18 按报告所属的同版均质分类核对检出限。分类缺失、无法识别或版本不一致时保留严格复核。AI 提示列出待核对项与处理建议，最终审批以审核记录为准。
- `env-workbench-certification.timer` 每轮先查最多 12 项待审均质，再查最多 25 项物料。验真、成分和 A18 等任一证据不足就留给人工。使用服务环境运行 `certification_auto.py` 可只读预览，加 `--apply` 由独立服务在写锁下复核，保留审核身份和归档。停用计时器可暂停自动审核。
- 物料流程使用 PN-加北京时间日期和每日流水号。保留原 task.id 和 ERP 回执字段。备份要包含 task_flow_number、task_flow_counter、rd_review_rotation、supplier_suggestion 及 evidence_reach_use。
- 员工用 7443 和现有 IAM 回调。供应商专用入口需将 HTTPS 7442 转到 62 的 7442 监听，并在各代理位置覆盖 X-GPM-Entry-Port 为实际监听端口。应用只绑定回环地址。供应商入口使用独立签名和 Cookie，禁止 IAM、ERP 及非供应商账号。
- 外网映射验收前保持兼容，旧入口与邮件继续可用。外网验收完成后将服务环境 ENV_GPM_SPLIT_PORTS 设为 1 并重新加载服务环境，通知和激活邮件切换 7442，旧入口仅留员工及既有集成接口。已发出的旧激活邮件如已过期，供应商可到 7442 自助申请新验证码。重新打开兼容模式可恢复原入口。
