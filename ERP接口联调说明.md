# 环保系统 ERP 接口联调说明

环保系统提供接口，ERP 作为调用方。ERP 推送基础数据和采购订单行，查询处理回执与认证状态，并在采购下单和供应商交期回复提交前调用卡控接口。

服务地址为 `https://gas.megmeet.com`，业务接口版本为 `/api/erp/v1`。ERP 从能访问 GAS 的实际运行环境直接调用，无需登记固定出口 IP。文中示例用 `QA-` 区分联调数据，请在双方确认联调窗口和测试数据后执行写入请求。

## 直接调用

- ERP 调用无需账号、密码、Cookie 或访问令牌。在 Postman 中将认证方式设为 `No Auth`。GET 的参数放在 URL 中，POST 的请求体使用 JSON 对象，带 `Content-Type: application/json` 即可。
- 采用令牌流程时，通过 `POST /Authentication/GetToken` 取令牌，随后携带 `Authorization: Bearer <token>`。新版和旧版业务接口都会校验主动提交的令牌，失效时返回 HTTP 401。重新取令牌后可继续按原批次编号或消息编号查询和重发。
- 从 ERP 实际运行环境请求 `GET /health`，HTTP 200 与 `{"status":"ok"}` 表示网络和 HTTPS 可用。再查询一个已存在的联调批次，确认可直接收到 ERP 业务回执。从 ERP 后台或 Postman 桌面端发起请求。收到 403「ERP 接口仅接受服务端调用」时，检查是否由浏览器页面发起请求。
- 客户端验证公司 HTTPS 证书链。联调对账提供 `X-Request-ID`、批次编号和失败行。
- 日期使用 `YYYY-MM-DD`，以北京时间计算业务日。审核通过时间返回带时区的 ISO 8601 时间。料号、厂商代码、订单号和订单行使用字符串，保留原始前导零。布尔字段使用 JSON `true` 或 `false`。供货来源和订单中的厂家型号及品牌均为非空字符串，使用双方确认的稳定业务值。

## 首笔供应商推送

直接 `POST /api/erp/v1/batches/suppliers`，携带 `Content-Type: application/json`。

```json
{"batch_id":"QA-SUP-001","records":[{"code":"QA-V001","name":"联调供应商","active":true,"address":""}]}
```

成功后使用 `GET /api/erp/v1/batches/suppliers?batch_id=QA-SUP-001` 回查，GET 无需请求体。POST 返回 400 时核对 JSON 结构及返回的错误说明。旧报文中的 `MESSAGE_HEADER.MESSAGE_ID` 可作为新批次编号的来源，`REQUESTS` 中的字段需要映射到本版的 `records`。

在 Oracle EBS 测试库只读验证了 `APPS.AP_SUPPLIERS.SEGMENT1` 对应 `code`，`VENDOR_NAME` 对应 `name`。隔离验证用 `ENABLED_FLAG`、`START_DATE_ACTIVE` 和 `END_DATE_ACTIVE` 形成布尔值 `active`，正式启停口径由 ERP 负责人确认。采购地址可从 `APPS.AP_SUPPLIER_SITES_ALL` 取得。同一供应商可能有多个组织或采购地点，先确定取值规则，再同步已选地址。`address` 省略或为空会清空此前值。

## 旧报文对应的新字段

| 旧系统示范 | 新版推送要点 |
| --- | --- |
| `VENDOR` | `CODE`、`NAME`、`ADDRESS` 分别映射到 `code`、`name`、`address`。`active` 用 JSON 布尔值，启停规则以 ERP 确认结果为准。 |
| `ITEM` | `CODE` 对应 `item`，`NAME` 可用于 `description`。业务编码保留前导零。 |
| `ITEM_VENDOR` | 使用 `sources`。四个来源键为料号、供应商代码、厂家型号和品牌。型号和品牌均使用双方确认的稳定值，ERP 原编码可保存在 `details`。 |
| `MANUFACTURERS` | 使用 `manufacturers`，按料号、制造商编码和型号编码保存资料，可保留厂家及型号名称、编码、ERP 原 ID、组织和状态。 |
| `PROCESS` | 使用 `processes` 接收加工关系。厂家或型号空缺时仍可接收，补齐键值后可查询型号匹配。采购有效来源继续通过 `sources` 明确同步。 |
| `BOM` | 传 `project`、`bom`、`version` 和递增的 `source_version`。已有 ERP 调用仍可传 `items`，明细接口还接收每条 `components` 的用量、工艺／接触标记和替代料。 |
| `FLOW` | 使用 `orders`，流程编号保存在 `details.flow_id`。订单事件必填稳定 `event_id`、实际采购 `order_no` 和 `line`。 |

员工可在工作台的「ERP 联调」查看演示批次、五类已接收数据和逐行回执。演示供应商编号为 `QA-WORKBENCH-PREVIEW`，其待办可在供应商端查看。接口测试工具可导入联调包中的 Postman v2.1 请求集合，按编号执行。

## 批量推送与回执

批次按「供应商和物料 → 供货来源 → BOM 及订单」顺序发送。记录之间的引用必须已同步。收到回执后先检查前置批次的失败行，再发送依赖它的数据。

| 类型 `kind` | 推送及回查路径 | 一条记录的字段 |
| --- | --- | --- |
| `suppliers` | `/api/erp/v1/batches/suppliers` | `code` 供应商编码、`name` 供应商名称、`active` 是否有效。可选 `address` 地址（省略时清空）、`source_version` 非负整数源版本。 |
| `items` | `/api/erp/v1/batches/items` | `item` 料号、`description` 物料描述。 |
| `sources` | `/api/erp/v1/batches/sources` | `item` 料号、`supplier` 厂商代码、`mpn` 厂家型号、`brand` 品牌、`active` 是否有效。可选 `exempt` 免触发原因，省略或传空字符串表示无免触发原因。 |
| `bom` | `/api/erp/v1/batches/bom` | `project` 项目、`bom` BOM 编号、`version` ERP 业务版号、`source_version` 递增的整数源版本、`items` 本版 BOM 的完整料号字符串列表。 |
| `orders` | `/api/erp/v1/batches/orders` | `event_id` ERP 订单事件唯一编号、`order_no` 真实采购订单号、`line` 订单行号、`item`、`supplier`、`mpn`、`brand`。后四项共同确定供货来源。 |
| `manufacturers` | `/api/erp/v1/batches/manufacturers` | 必填 `item`、`manufacturer_code`、`manufacturer_name`、`active`。可选 `model_code`、`model_name`、`brand`、`organization`、`external_id`、`part_id`、`manufacturer_id`、`model_id`、`updated_at`、`remarks`、`source_version`。 |
| `processes` | `/api/erp/v1/batches/processes` | 必填 `item`、`supplier`。可选 `manufacturer_code`、`model_code`、`organization`、`external_id`、`part_id`、`active`、`is_default`、`updated_at`、`remarks`、`source_version`。 |

`manufacturers` 和 `processes` 的 `remarks` 是对象，允许 `remark`、`remark1`、`remark2`、`remark3`。`updated_at` 用 ISO 8601。制造商和加工关系可以分别同步。它们用于资料核对，实际订单仍以 `sources` 的有效关系为准。

## 查询已接收的资料

`GET /api/erp/v1/reference/{kind}` 返回 `{kind, record, updated_at}`。`record` 是新版 ERP 推送成功保存的资料，和 `GET /api/erp/v1/certifications` 返回的实时认证状态各有用途。未收到该主键时返回 404。表中括号表示可选键，省略时匹配空值。

| `kind` | 查询参数 |
| --- | --- |
| `suppliers` | `code` |
| `items` | `item` |
| `sources` | `item`、`supplier`、`mpn`、`brand` |
| `bom` | `project`、`bom` |
| `orders` | `order_no`、`line` |
| `manufacturers` | `item`、`manufacturer_code`、`(model_code)` |
| `processes` | `item`、`supplier`、`(manufacturer_code)`、`(model_code)`、`(organization)` |

供应商、物料、供货关系、订单和 BOM 可带可选 `details` 对象。通用字符串字段为 `erp_id`、`organization`、`updated_at`、`remark` 至 `remark3`。物料支持 `english_name`、`category_code`、`category_name`、`status_code`、`revision`。制造商、型号原编号和名称可用于供货关系及订单资料核对。订单还可携带 `flow_id`、`owner`、`ce`、`flow_type`。

每条 BOM `components` 必填 `item` 和 `quantity`，小数建议按精确十进制字符串传送。可选 `line_id`、`unit`、`item_id`、`is_pro`、`is_touch`、`replacement_list`、`updated_at`、`remark1` 至 `remark3`。同一子件重复出现时以不同 `line_id` 区分。`replacement_list` 保存替代料编码数组。有 `components` 时可省略 `items`，两者同时发送时要求料号集合一致。新源版本只提供 `items` 时，资料按本版成员保存，旧版本用量和替代料不会被沿用。

## 批次重试与逐行回执

推送使用 `POST`，请求体为 `{"batch_id":"唯一批次编号","records":[...]}`，每批 1 至 1,000 条，批次编号最长 120 字。必要业务字符串去掉首尾空格后为 1 至 1,000 字。`source_version` 是 0 至 2⁶³−1 的整数。供货来源变化逐条同步，停用请明确发送 `active:false`。供应商启用源版本后，落后版本或未带版本的更新会跳过。同版本同内容也会跳过，同版本不同内容会报行错误。

同项目及同 BOM 使用递增的 `source_version`。`items` 是完整料号快照，每条包含 1 至 3,000 个不重复且已同步的料号。更早的源版本会跳过。同一源版本对应同一业务版号和料号集合时会跳过，内容不一致时会报行错误。新版本会保留仍在清单中的料号选源，移除的料号再次加入后需重新选源。BOM 快照用于更新料号清单，触发重认证的变更事件另行联调。

以同一类型和同一 `batch_id` 重发相同 `records` 时，服务返回第一次保存的回执。修改记录值、增删记录或改变记录顺序时使用新批次编号。订单事件还按 `event_id` 和 `order_no` 加 `line` 去重，请在 ERP 持久保存映射。同一 `event_id` 改变内容，或者尝试用订单接口替换原订单行的供货来源，均会导致该行报错。

推送后按 `GET /api/erp/v1/batches/{kind}?batch_id=...` 查询保存的原回执。若发送超时或断线，先按该编号查询。查到回执即按回执处理，回查返回 `404` 时可重发同编号、同内容。封套无效或同批次编号对应不同内容时返回 `400`。业务行出错后，应修复该行或相关前置数据，再以新批次推送待修正行。

```json
{
  "batch_id": "QA-ORD-001",
  "kind": "orders",
  "status": "PARTIAL",
  "rows": [
    {"row": 1, "status": "OPEN", "task": 101},
    {"row": 2, "status": "ERROR", "reason": "订单行上下文冲突"}
  ]
}
```

回执中的 `row` 为从 1 开始的请求行号。`PROCESSED` 表示各行均已处理且没有 `ERROR`。`PARTIAL` 表示部分失败，`ERROR` 表示所有行均失败。HTTP 200 时仍需核对批次和逐行状态。

| 行状态 | 含义 |
| --- | --- |
| `APPLIED` | 本行主数据、供货来源或 BOM 已应用。 |
| `SKIPPED` | 本行未产生新业务动作。查看返回的业务编码及 `reason`（如有）。 |
| `OPEN` | 该订单行已下发认证任务，或沿用同来源的在途任务。`task` 为任务编号。 |
| `REUSED` | 该订单行可复用同供货来源已审核且仍有效的认证。`task` 为原任务编号。 |
| `ERROR` | 单行没有应用。根据 `reason` 修正并重发待修复行。 |

ERP 使用真实采购订单行触发认证。相同料号与供应商存在多个厂家型号或品牌时，分别按供货来源同步和对账。首次推送订单行时，料号、供应商或对应供货关系尚未同步会返回行级 `ERROR`。补齐引用后，保留原订单行和 `event_id`，使用新的 `batch_id` 补投失败行。供货关系或供应商已停用、供货关系符合免触发条件时返回 `SKIPPED`。认证任务的办理期限从下发当日开始计算，默认 15 天。收到 `OPEN` 后可用认证查询跟踪后续状态。已保存的订单行回执在重发时保留原结果，重评历史订单行的业务规则需单独确认。

## 认证状态查询

使用 `GET /api/erp/v1/certifications?item=...&supplier=...`。`item`、`supplier` 必填，可再按 `mpn`、`brand` 精确筛选。服务按符合的供货来源返回 `sources`，可以出现多条。无匹配来源时按空列表处理。

| 每个来源的字段 | 用途 |
| --- | --- |
| `mpn`、`brand`、`active` | 厂家型号、品牌及来源是否有效。`active` 综合供货关系和供应商的启停状态。 |
| `task_id`、`workflow_state` | 优先返回同来源的在途任务，否则返回最近一次关联任务。已审核的重认任务按审批记录中确认的供货来源查询。`NOT_STARTED` 未下发，`AWAITING_RECEIPT` 待签收，`IN_PROGRESS` 已签收办理中，`UNDER_REVIEW` 待审核，`COMPLETED` 已完成，`CANCELED` 已终止，`UNKNOWN` 待核实。 |
| `issued_on`、`received_on`、`due_on` | 任务下发、供应商签收及办理截止日期。 |
| `certification_state`、`approved_at`、`report_valid_until` | `CURRENT` 为可沿用的当前认证，`NEEDS_REVIEW` 为需要审核或重新核对，`NONE` 为未找到任务或认证。后两字段分别是采用的批准记录时间及其证据中最早的有效期截止日。没有当前认证时可以返回历史批准时间及已过期的截止日。无对应数据时返回 `null`。 |

展示页可分别使用办理状态和认证状态。业务提交使用下一节的动作卡控回执。认证查询返回的是当前状态，批次回查返回的是该批受理处理时的原始结果。

```json
{
  "item": "QA-T001", "supplier": "QA-V001",
  "sources": [{
    "mpn": "QA-M01", "brand": "QA-BRAND", "active": true,
    "task_id": 101, "workflow_state": "AWAITING_RECEIPT",
    "issued_on": "2026-11-18", "received_on": null,
    "due_on": "2026-12-03", "certification_state": "NEEDS_REVIEW",
    "approved_at": null, "report_valid_until": null
  }]
}
```

## 采购与交期提交卡控

ERP 在「采购下单」和「供应商交期回复」各自的最终提交动作前调用以下接口，请求体为 `{"supplier":"厂商代码"}`。

| 动作 | HTTPS 路径 |
| --- | --- |
| 采购下单 | `POST /api/erp/v1/control/purchase` |
| 供应商交期回复 | `POST /api/erp/v1/control/promise` |

- ERP 只有收到 HTTP 200 且 JSON `allowed:true` 才放行。HTTP 409 且 `allowed:false` 时阻止当前动作并展示原因。`overdue` 提供逾期任务，`unknown_due` 提供截止日待核实任务，`freeze` 提供手工冻结信息，`exception` 提供对应动作的限期放行信息。没有冻结或例外时，相应字段为 `null`。
- 当前按整个厂商代码卡控。办理中和审核中的认证任务，如过了截止日或没有可核实的截止日，会参与卡控。环保调查不计入该规则。截止当天尚未逾期，手工冻结另行判断。有效例外仅适用于对应动作，可用到所列日期当天。
- 供应商尚未同步时返回 HTTP 404 和 `allowed:false`。供应商停用时返回 HTTP 409、`allowed:false` 和 `supplier_inactive:true`。例外放行仅适用于已同步且启用的供应商。
- 收到超时、连接失败、HTTP 403、HTTP 5xx 或响应无效时，建议挂起提交并提示人工核实。ERP 管理员与环保负责人应在上线前确认超时和重试策略，验收时实际模拟接口不可达。
- ERP 侧记录动作类型、供应商、订单或回复编号、调用时间、HTTP 状态、放行结果和 `X-Request-ID`。环保系统侧可据问题编号、批次编号、订单事件号或任务编号查监控及处理记录。对同一个 409，只有业务原因解除或有效例外放行后再提交。

下面是认证逾期时的 HTTP 409 回执示例。

```json
{
  "allowed": false,
  "overdue": [{"id": 101, "due": "2026-12-03"}],
  "unknown_due": [], "freeze": null, "exception": null
}
```

## 双方验收

| 场景 | ERP 侧验收结果 |
| --- | --- |
| 主数据及引用 | 同步供应商、料号、供货关系和 BOM。故意提供一个无效引用时，失败行与成功行能分别对账。 |
| 重放与修复 | 原批次重发得到原回执，同批次改内容被拒绝。修正行以新批次补发。重复订单行不重复创建任务。 |
| 正常认证 | 推送一条获准的测试订单行。初始查询显示待办理；在环保系统签收、提交、审核后再次查询并核对流程和认证状态。 |
| 分来源与变更 | 同一料号和厂商使用不同品牌/型号时能分别查到相应记录。BOM 版本与停用事件经同步后可核查。 |
| 两处提交卡控 | 用联调数据分别核对正常放行、业务阻断、期限内例外及接口不可达。采购下单和交期回复均须在最终提交前实际验证。 |

环保系统方提供接口。ERP 方确认对接人、实际调用环境、测试窗口和两处最终提交点，并准备一条获准的测试订单行及对应供应商、物料、型号和品牌。双方用业务回执、认证状态和卡控结果验收后，再开始正式数据推送。

## 联调请求示例

以下为 Bash/cURL 示例，从能够访问 GAS 的 ERP 联调环境执行。

```bash
set -e
BASE='https://gas.megmeet.com'
curl -sS --fail-with-body "$BASE/health"

push() {
  curl -sS --fail-with-body -w '\nHTTP %{http_code}\n' \
    -H 'Content-Type: application/json' \
    --data-binary "$2" "$BASE/api/erp/v1/batches/$1"
}

push suppliers '{"batch_id":"QA-SUP-001","records":[
  {"code":"QA-V001","name":"QA Supplier","active":true,"source_version":1}
]}'
push items '{"batch_id":"QA-ITEM-001","records":[
  {"item":"QA-T001","description":"QA Item"}
]}'
push sources '{"batch_id":"QA-SRC-001","records":[
  {"item":"QA-T001","supplier":"QA-V001","mpn":"QA-M01",
   "brand":"QA-BRAND","active":true}
]}'
push bom '{"batch_id":"QA-BOM-001","records":[
  {"project":"QA-P001","bom":"QA-B001","version":"V1",
   "source_version":1,"items":["QA-T001"]}
]}'
push orders '{"batch_id":"QA-ORD-001","records":[
  {"event_id":"QA-EV-001","order_no":"QA-PO001","line":"001",
   "item":"QA-T001","supplier":"QA-V001","mpn":"QA-M01","brand":"QA-BRAND"}
]}'

curl -sS --fail-with-body -w '\nHTTP %{http_code}\n' -G \
  --data-urlencode 'batch_id=QA-ORD-001' "$BASE/api/erp/v1/batches/orders"
curl -sS --fail-with-body -w '\nHTTP %{http_code}\n' -G \
  --data-urlencode 'item=QA-T001' --data-urlencode 'supplier=QA-V001' \
  --data-urlencode 'mpn=QA-M01' --data-urlencode 'brand=QA-BRAND' \
  "$BASE/api/erp/v1/certifications"
for action in purchase promise; do
  curl -sS -w '\nHTTP %{http_code}\n' \
    -H 'Content-Type: application/json' \
    --data-binary '{"supplier":"QA-V001"}' "$BASE/api/erp/v1/control/$action"
done
```

联调脚本每一步应在检查回执后再执行下一步。

