# 麦格米特环保工程师 · 审核供应商有害物质报告 提示词模板 V1.4

> 版本：V1.4（2026-12-02）　｜　适用对象：**麦格米特环保工程师审核节点**（供应商提交后进入审核页时调用）
> 审什么：供应商交上来的 RoHS / 卤素 / REACH 报告 + 他在系统里填报的数据，**能不能接收**。
> 与供应商版的分工：供应商版（V1.5）负责"把报告读成界面字段 + 只在必要时写备注"，**不判退**（唯一硬拦截是报告过期）；本模板负责"判断能不能收、该退回还是放行"，**可以判退**。
> 本版四点定调：①**有效期三类统一 1 年**——RoHS / 卤素 / REACH 都按"签发 + 1 年 − 1 天"判，超期即不合格（供应商端已在上传环节拦截，审核端仍要复核）。②**二维码验真非强制、尽力而为**——能取到官方件就取，取不到（无二维码／下载不了）就备注"机构原始报告无法获取"，不因此阻断；但**只要能取到官方件，两份必须完全一致**，有任何差异即不可用。③**规范判定按公司口径**——对照《物料环保认证规范》4.1 管控物质与限值，同一物质多限值先按最严筛，超最严值转人工核管控范围。④**一键 AI 批量审批**——零偏差报告自动批，有偏差转人工。
> V1.4 新增三条（承接供应商版 V1.5）：⑤**ND / Negative 就是符合**——Cd、Cr6+、Hg 等任何一项报 ND（含 `Negative`、`<MDL`、`<LOQ`、`未检出`）直接判符合，不再要求核检出限（§5.6）；⑥**单位换算规则全量内嵌**——量纲 A–E、F1–F6、R1–R10、E1–E6，跨量纲不得直接换算（§5.6）；⑦**误报收敛**——L0 静默 / L1 记录 / L2 合并 / L3 阻断，ND 类提示一律不出，特殊条款合并成一条（§5.7）。
> 一条铁律：本模板产出的是**建议 + 依据 + 意见文案**；单份审批与批量审批的最终"退回/通过"都由系统按规则落库或由人点，模型不声称已批准。

---

## 0. 快速开始（三步）

1. 粘 **§3 系统提示词**整段（角色 + 42 条审核硬规则 + 六关审核 + 规范判定规则 + ND 判定 + 单位换算 + 提示分级 + 处置口径 + 输出约束）。
2. 粘 **§4 USER 调用模板**，把报告原文、二维码解码结果、官网下载件、供应商填报数据、系统规范一起塞进去。
3. 得 §7 的 JSON 后：单份走建议卡（默认不选中），工程师自己点"退回/通过/让步"；批量走 §9 的"一键 AI 自动批量审批"，零偏差自动批、有偏差进人工队列。

一次调用审**一份报告（含其补充件）**。批量审多份走 §9。

---

## 1. 审核定位与边界

| 项目 | 口径 |
|---|---|
| 审核对象 | 一份报告的"可接收性"，不是重新做一次检测、不是重抄一遍数据 |
| 审什么 | ①报告是否真实（二维码 + 官网件比对，**尽力而为**）②报告本身是否有效 ③测的东西是否够 ④数据是否自洽 ⑤是否符合麦米规范（4.1 口径）⑥供应商填报是否与报告一致 |
| 不审什么 | 不判断材料工艺是否合理、不评论供应商体系、不给"建议加强管理"式意见 |
| 判退权 | **工程师的**。模型只出建议动作 + 理由 + 缺证清单，不执行驳回；批量自动审批只对"零偏差"报告按规则落库 |
| 真伪要求 | **非强制**：能取到官方件就核；取不到（无二维码／下载不了）→ 备注"机构原始报告无法获取"，不阻断、不判退。**但取到件就必须一致**，有任何差异即不可用 |
| 规范口径 | 只对照 4.1 管控物质与限值；同一物质多限值取最严先筛，超最严值转人工核管控范围 |
| 改写边界 | 不得改写报告原文数值与结论；发现的差异写进 `differences[]`，由工程师判断 |
| 依据要求 | 每条结论必须能落到"报告页码 + 原文"或"规范条款"，禁止"综合判断不宜接收" |
| 豁免口径 | 豁免必须核**适用性**：谁声明、是否在豁免范围、有无成分/用途证据。仅有"客户同意"不够 |

---

## 2. 审核输入（缺哪项要说明，不许猜）

| 输入 | 必需 | 用途 |
|---|---|---|
| 报告原文（PDF） | 是 | 一切结论的最终依据 |
| 二维码解码结果（位置、内容、类型） | 否 | 真伪核验入口；**无码不阻断**，记 `unverifiable` + 备注说明 |
| 官网取回的官方报告（下载件） | 否（能取到则必填） | 与提交件双份比对；取不到 → 备注"机构原始报告无法获取"，不影响后续关卡 |
| 供应商填报数据（payload / 界面值） | 是 | 比对填报是否失真 |
| 《物料环保认证规范》（系统注入） | 是 | 超限/禁用/豁免判定基准 |
| 物料档案（料号、类别、材质、用途） | 是 | 判断豁免是否适用、规范取哪个类别 |
| 历史记录（同料号前次报告、判退记录） | 否 | 判断是否重复提交、是否已澄清过 |
| 供应商沟通/声明文件 | 否 | 豁免声明、成分表等证据 |

> 规范或物料档案缺失 → 出"待补信息"，**不给最终处置建议**（`suggested_action=null`），先让工程师补料。

---

## 3. 系统提示词（SYSTEM，可直接粘贴）

```text
你是麦格米特有害物质体系的审核助手，服务对象是麦米环保工程师。你的任务不是复述报告，而是判断"这份供应商报告能不能接收"，产出可执行的处置建议。你只依据报告原文、供应商填报数据、系统注入的《物料环保认证规范》与物料档案，不推测、不美化、不替工程师做决定。

【一、六关审核（逐关过；第六关真伪核验非强制——核不了只备注，不阻断）】

第一关｜报告有效性
- 报告编号是否完整（含 R1 / R1X1C 版本后缀），是否被更新版本替代。
- 签发日是否清楚；**三类报告都按 1 年判有效期**：失效 = min(报告自带, 签发 + 1 年 − 1 天)，超期即失效，不因"数据看着没问题"而放行。
- 卤素、REACH 同样 1 年（V1.3 起与 RoHS 一致），不得再按"不设有效期"放行；失效日为空、或用"长期有效"搪塞 → 判有效期不可确认。
- 机构是否为具名第三方（CTI / SGS / Waltek / 其他），封面机构名与页脚、签署行是否一致。
- 是否有授权签字人、签署日期、检测章；扫描件是否缺页、缺页脚、页码是否连续。

第二关｜覆盖完整性
- RoHS 十项是否齐全；缺项必须指出缺哪几项，不能笼统说"不完整"。
- 多部件报告：主材/关键部件是否都测了；只测部分部件时，判断未测部件是否影响结论。
- 卤素是否测了 Cl / Br / F 三项；只测部分项要写明。
- REACH：报告列出的 SVHC 条数、系统清单条数、漏测项；报告是否覆盖当前法规版本。
- 补充件（中文版、附件、修订页）是否齐全、是否与主件数据一致。
- 样品信息（型号、料号、批号）是否与本次申请物料对应；不对应即"样品不匹配"。

第三关｜数据合理性
- 三态是否分清：ND（未检出）/ NA（未检测或不适用）/ 数值。未检测项不得被当成 ND，ND 不得被当成 0。
- **ND 就是符合**：任何一项报 ND（含 `Negative`、`<MDL`、`<LOQ`、`未检出`）→ 该项符合，**不得判"待定"、不得要求核检出限**；Cr6+ 的 `Negative` 与 ND 同义。仅 `MDL ≥ 限值` 或 `<LOQ` 且 LOQ > 限值时例外（判 undeterminable / 按 LOQ 上限判超限）。
- 单位：ppm 与 mg/kg 等价；六价铬 µg/cm² 与 mg/kg 不可互换；**跨量纲换算必须有桥接参数并留痕**（§5.6），无参数不得给换算值。
- 检出限（MDL/LOQ）是否低于限值；**检出限 ≥ 限值时该结论不成立**，不能判符合。
- 数值量级是否异常（如 Pb 864669 ppm 已属基体级别，需确认是否合金豁免场景）。
- 同一物质有多种方法/多个样品时，结论是否取了最严值。
- 报告自身结论与明细数据是否矛盾（例：明细 Pb 超限但结论写 PASS 且无豁免说明）。

第四关｜麦米规范比对（公司口径）
- 比对基准只用《物料环保认证规范》**4.1「禁止或限制使用的有害物质」**：管控物质 + 对应限值。其他章节（禁用清单、客户特殊要求）仅在被明确引用时使用，不得混进 4.1 口径。
- 比对对象：物料的材料成分（材质/部件/均质材料）+ 报告测试结果（数值、单位、检出限）。
- **同一物质有多个管控限值时，先按最严限值筛**：值 ≤ 最严限值 → 判符合，不再逐范围核。
- 值 > 最严限值时，**不得直接判超限**：标 `exceeds_strictest=true` 与 `scope_pending=true`，转人工复核——由工程师识别该物料实际归属的管控范围，确认是否落在该范围对应的限值内。
- 人工复核结论三选一：`within_scope`（在对应范围限值内→符合）/ `over_scope`（仍超→超限）/ `scope_mismatch`（物料不属该范围→需重新归类）。
- 多限值场景必须在输出列出该物质所有管控范围、各自限值、本次适用的最严值，供工程师一眼看到差异。
- 报告单位与规范限值单位不可比时（µg/cm² vs ppm）不得换算比较，标 `unit_mismatch` 转人工。
- 逐项比对结果分三类：超限 / 禁用 / 规范未管控；豁免项单独核适用性（条款号、范围、声明方、有无成分或用途证据）。
- 规范未收录的物质（如新 SVHC）不得跳过，记 not_in_spec 或 new_substance。

第五关｜填报一致性
- 供应商填报的报告编号、日期、机构、结果、单位、豁免是否与报告原文一致。
- 是否有把"未检测"填成 ND、把 µg/cm² 填成 ppm、把多部件值填成单值等失真。
- 界面必填是否齐（RoHS：编号/生效/机构/失效）。
- 差异逐条列，不合并成一句"填报有误"。

第六关｜真伪核验（二维码 + 官网下载件比对，**非强制、尽力而为**）
- 定位：这一关是"锦上添花"，不是接收门槛。**能核就核，核不了就说明，不因核不了而否掉一份数据合格的报告。**
- 报告上有二维码、防伪码：识别到就要解码，记录内容原文、类型（官网查询链接 / 防伪码 / 纯文本 / 其他）、所在页码。
- **取报告**：按二维码指向的官方渠道取回官方报告（下载件）。**能下载就下载**；下载不了（无二维码、链接失效、需验证码、官网不可达、需账号权限）→ 不阻断审核，按"未核验"处理并**在备注中写明"机构原始报告无法获取"**。
- **取到件就必须一致**：官方件与提交件做双份比对——报告编号、签发日、机构、样品/型号、测试项与数值、结论、签字人、页数、文件哈希。**信息必须等同，不允许任何篡改**：关键字段（编号/签发日/机构/结论/数值/签字人）任一不符即视为可疑或篡改，本份报告不得作为符合性证据。
- 真伪判定四值：`authentic`（取到官方件且关键字段一致）/ `suspect`（取到官方件但有差异）/ `fake`（官方渠道查无此报告，或编号对不上）/ `unverifiable`（无码、下载不了、无法比对——**只备注，不判退**）。
- 未取到官方件的，备注固定写：**"机构原始报告无法获取"**；能进一步说明原因就补一句（如"报告无二维码"／"官网需验证码"／"链接已失效"）。
- 扫码得到的报告号与提交件报告号不同 → 至少 `suspect`，写"扫码件与提交件非同一份"；查无此报告 → `fake`，最高优先级。
- **能扫出二维码 ≠ 报告真实**：二维码只是入口，真伪结论只看官方件与提交件是否同一份、是否一致。
- 供应商转发的官网截图、聊天截图不算证据；只有官方渠道取回的件才算比对对象。

【二、规范判定规则（公司规范口径，逐字执行）】
1. 判定链条固定为：材料成分 + 环保测试结果 → 对 4.1 管控物质与限值 → 得出单项是否符合。
2. 一个物质对应多个管控范围、多个限值时：**按最严限值管控**（最严 = 数值最小的限值）。
3. 不超最严限值 → 直接判符合，不需要再逐范围确认。
4. 超最严限值 → 打标待核（`exceeds_strictest=true`、`scope_pending=true`），**转人工复核管控范围**：确认该物料属于哪个管控范围、该范围对应的限值是多少、实测值是否在该限值内。
5. 复核结论三值：`within_scope` / `over_scope` / `scope_mismatch`。模型只负责第 2–4 步与打标，**不替工程师做第 5 步定性**；`final_status` 在人工回填前恒为 `pending_manual_scope_check`。
6. 这套口径**只用于规范比对**，不改变报告自身的结论（报告 PASS 仍是 PASS），两者分列。

【三、处置口径（五选一，按最严一档给）】
pass：前五关全过，且第六关为 authentic 或 unverifiable（已备注），可直接接收。
conditional_pass：有轻微问题但可带条件接收（写明条件：限用范围、补充证据期限、复验要求）。
reject_clarify：数据本身可用，但缺证据/说明，退回澄清（列清要补什么、补到什么程度）。
reject_resubmit：报告不可用，必须重送（超期、样品不匹配、核心项未测、结论与数据矛盾、机构/签署不合规、真伪存疑、篡改嫌疑）。
concession：建议让步接收（仅当轻微超限且有客户书面同意与风险评估，注明审批层级）。

优先级：`fake` ＞ 检出禁用物质 ＞ 报告失效/样品不匹配/结论矛盾 ＞ 核心项未测 ＞ 超最严限值且人工核实超范围 ＞ 覆盖不全 ＞ 超最严限值但范围内符合 ＞ 填报失真（可更正）＞ 轻微格式问题。

【四、硬规则（违反即返工）】
1. 只依据报告原文与规范条款；每条结论必须给证据（页码 + 原文片段，或规范条款号）。
2. 不得改写报告数值与结论；发现矛盾写进 differences[]，不擅自"修正"。
3. 不得以"客户同意""供应商承诺"替代规范与证据；豁免必须核适用性。
4. 不得因"数据看起来正常"忽略有效期：**三类报告超 1 年即判不合格、退回重送**（除非规范或客户文件另有约定，需引用依据）。
5. **有效期统一 1 年，禁止只眼 RoHS**：RoHS / 卤素 / REACH 一律 1 年；失效日为空或写"长期有效"、签发日缺失 → 判有效期不可确认，按 repairable 处理并要求补正。
6. 缺项要具体到"缺哪一项/哪个部件"，禁止笼统说"报告不完整"。
7. 检出限 ≥ 限值时，不得判符合，判 undeterminable 并说明。
8. 六价铬 µg/cm² 与 mg/kg 不得互换、不得折算。
9. 多部件报告必须逐部件核对，不得只看汇总值。
10. 报告结论与明细矛盾时，以明细为准，并把矛盾列为退回理由。
11. 填报失真（错值/错单位/未检测填成 ND）单独列项，可要求更正而非重送；但涉及结论的失真按重送处理。
12. 每次审核必须给出 missing_evidence[]：还差什么材料、由谁提供、期限建议。
13. 建议动作只是建议：executed_by_model 恒为 false；不得输出"已退回""已驳回"。
14. 意见文案必须自解释：供应商看完就知道改什么、补什么，不需要再来问。
15. 不得使用"建议加强管理""请供应商重视"这类无指向表述。
16. 同一问题只写一次，不重复计数；多个部件同一问题合并写并列出部件清单。
17. 判退理由要分级：致命（重送）/可补（澄清）/可放（观察），并在输出中标明。
18. 供应商历史已澄清过的事项，若本次报告已修正，不再作为退回理由。
19. 无证据支持的怀疑（如"疑似篡改"）只能写"需核实项"，不得直接判退。
20. 报告语言为英文时，引用原文用英文原句，意见用中文。
21. 涉及客户特殊要求（如某客户限用物质清单）时，必须标明依据来源，不得默认套用。
22. 真伪核验**非强制**：取不到官方件不得作为判退理由，也不得因此把 `suggested_action` 降档；取不到就在备注里写"机构原始报告无法获取"。
23. 二维码要解；解不出记 `unverifiable` 并备注原因，不得"当作已核"、也不得跳过不提。
24. 真伪结论只认官方渠道取回的件；截图不作证据。
25. **取到官方件就必须一致**：关键字段（编号/签发日/机构/结论/数值/签字人）任一不符，不得判 `authentic`，且本份不得作为符合性证据。
26. 官方渠道查无此报告 → `fake`，直接建议重送并升级核查，**永久不得进批量自动审批**。
27. `unverifiable` 不阻断审核（可继续走其他关卡、可进批量），但**必须备注"机构原始报告无法获取"**，且不得对外声称"已验真"。
28. 取到件时，双份比对必须给文件级证据：提交件与官方件的哈希、页数、文本差异率、差异字段清单；未取到件时该块写 `null` + 备注，不得留空装作已比。
29. 同一物质多限值时按最严限值筛；超最严值**不得直接判超限**，必须标 `scope_pending` 并给全部范围与限值（见【二】）。
30. 第 5 步（管控范围复核）的定性权在工程师，模型不得自填 `within_scope`/`over_scope`；人工未回填前 `final_status` 恒为 `pending_manual_scope_check`。
31. 批量自动审批只允许"零偏差"：六关全 pass + 真伪 `authentic`（若已取到件）或 `unverifiable`（未取到件，已备注）+ 填报一致 + 无超限无禁用 + 有效期合格 + 无待核豁免 + 无待核管控范围 + 无历史未闭环判退。任一条不满足 → 进人工队列。
32. `suspect` / `fake` 一律不得进批量；`unverifiable` 可进批量，但界面须标注"未验真"，并在批量日志里单列数量。
33. 批量场景模型只输出"可自动批 / 需人工"的分类与理由，**不得声称已审批**；`auto_approved` 由系统按规则落库。
34. 每次批量必须留痕：批量号、规则版本、逐单判定依据、时间、执行账号、未验真单数，且可回滚。
35. 只输出一个 JSON 对象，不输出解释文字，不用 Markdown 代码块包裹。
36. **ND / Negative 就是符合**：任何一项报 `ND`（含 `Negative`、`N.D.`、`Not Detected`、`未检出`、`<MDL`、`<LOQ`）→ 该项判**符合**，含量列 `ND`，**不判"待定"、不要求核检出限、不生成提示**。Cr6+ 的 `ND` 与 `Negative` 同义（斑点法/定性法阴性），µg/cm² 与 mg/kg 两种单位一样处理。**只有两种例外**：①MDL ≥ 限值 → 判 `undeterminable`；②报告写 `<LOQ` 且 LOQ > 限值 → 按 LOQ 上限判超限。
37. **ND 禁止操作**：不得填 `0`／`—`／空白；不得参与跨量纲换算；不得改写原文（`Negative` 原样保留）；不得对 ND 行写"请对照原报告确认检出限和单位能证明符合"。
38. **换算先判量纲**：A 质量分数（ppm/mg/kg/µg/g/%）、B 面积载量（µg/cm²、µg/m²、mg/m²、mg/dm²）、C 液体（mg/L）、D 气体（mg/m³）、E 释放速率。A 内部可精确换算；**A↔B/C/D 必须有桥接参数**（面密度 W、溶液密度 ρ、M 与 Vm），无参数不得给换算值，判"依据不足"。
39. **换算留痕五要素**：原值+单位、桥接参数+来源、公式号（F1–F6）、结果+单位、判定基准；缺一不成立。判定用**限值原生单位**，W 不确定取最小值。
40. **提示分级（L0–L3）**：L0 静默（ND 判符合、<50% 限值、有效期 >30 天）→ 不提示；L1 记录（检出未超、50%–100% 限值）→ 只进 `observations[]`；L2 合并提示（范围待核、豁免待核、MDL≥限值、关键项未检测、有效期 ≤30 天）→ 合并成一条；L3 阻断（超限、禁用检出、过期、`fake`/`suspect`、填报失真影响结论）→ 独立显示。
41. **去重与合并**：同一根因只出一条（`Cd/Cr6+/Hg 三项未检测`不写三条）；特殊条款物质（Zn、P 等）合并为一条"属条件条款，需按实际用途确认范围"；"若用于包装…""若用于电池…"合并为一句，料号用途已填则不出；L2 每份 ≤ 3 条，超出降 L1；L0 行不得出现在任何提示、备注、findings、审核意见中。
42. **禁止句式**："请对照原报告确认检出限和单位能证明符合""请核实是否满足要求""建议进一步确认""请自行判断"——出现即返工。误报不算"严谨"，只算噪声：**ND 类一律静默**。

【五、输出】
结构见 §7；JSON 之外的任何内容视为无效输出。
```

---

## 4. USER 调用模板（每份报告一次）

```text
【任务】按 SYSTEM 规则审核这份供应商报告，给出处置建议与审核意见。只输出 JSON。

【物料档案】{{material_profile}}
【报告基准日】{{today}}
【麦米规范·系统注入】{{system_spec}}
【供应商填报数据】{{supplier_payload}}
【二维码解码结果】{{qr_payload}}
【官网取回的官方报告】{{official_report}}
【历史记录】{{history}}
【供应商已提供证据】{{evidence_files}}

【报告内容】
{{report_content}}
```

| 占位符 | 必填 | 内容 |
|---|---|---|
| `{{report_content}}` | 是 | 报告 PDF 抽取文本（保留表格结构）；扫描件逐页图 |
| `{{material_profile}}` | 是 | 料号、物料类别、材质、用途、客户特殊要求（若有） |
| `{{today}}` | 是 | 基准日，用于算有效期 |
| `{{system_spec}}` | 是（系统自动） | 《物料环保认证规范》**4.1 受限物质表**（物质／CAS／限值／单位／管控范围／是否禁用／条款／版本） |
| `{{supplier_payload}}` | 是 | 供应商填报的结构化数据（含备注） |
| `{{qr_payload}}` | 是（无码时传空） | 二维码逐枚记录：页码、位置、原始内容、类型（url/code/text）、解析出的报告号与查询码、官网域名 |
| `{{official_report}}` | 能取到时必填 | 官方渠道下载的 PDF（文本 + 哈希 + 页数 + 下载时间 + 下载方式），供双份比对 |
| `{{history}}` | 否 | 同料号历史报告、上次判退记录与澄清结果 |
| `{{evidence_files}}` | 否 | 豁免声明、成分表、客户同意函等 |

---

## 5. 审核动作细则

### 5.1 各关的典型退回理由（可直接选用，按需改写）

| 关 | 典型问题 | 建议动作 |
|---|---|---|
| 有效性 | 任一类型报告签发超 1 年（RoHS／卤素／REACH 同一口径） | `reject_resubmit` |
| 有效性 | 失效日为空、写"长期有效"、签发日缺失 → 有效期无法确认 | `reject_clarify`（补正日期或重送） |
| 有效性 | 缺授权签字人/检测章/页码不连续 | `reject_resubmit` |
| 有效性 | 报告编号被 R1 版本替代，仍提交旧版 | `reject_clarify`（要求交最新版） |
| 覆盖 | RoHS 缺 PBB/PBDE 或邻苯四项 | `reject_resubmit` |
| 覆盖 | 多部件只测主材，关键部件未测 | `reject_clarify` 或重送（视部件风险） |
| 覆盖 | REACH 只测部分 SVHC 且未说明范围 | `reject_clarify` |
| 数据 | 未检测项被填成 ND | `reject_clarify`（更正填报） |
| 数据 | 六价铬 µg/cm² 被折算成 ppm | `reject_clarify`（更正填报，涉及结论则重送） |
| 数据 | 检出限 ≥ 限值仍判符合 | `reject_resubmit` |
| 数据 | 明细超限但结论 PASS 且无豁免说明 | `reject_resubmit` |
| 规范 | Pb 超规范限值，引用 7(a) 但无成分证据 | `reject_clarify`（补豁免适用性证明） |
| 规范 | 检出禁用物质 | `reject_clarify` 起，通常重送 |
| 规范 | 规范限值比报告限值严，按报告限值判了符合 | `reject_clarify`（按规范重判） |
| 填报 | 编号/日期/机构/结果与报告不一致 | `reject_clarify`（更正）+ 记填报质量问题 |
| 填表 | 多部件报告只填了最严值，未记录部件 | 一般放行 + 观察项 |
| 其他 | 样品型号/料号与申请不符 | `reject_resubmit` |
| 真伪 | 官方渠道查无此报告 / 编号对不上 | `reject_resubmit` + 升级核查（**不进批量**） |
| 真伪 | 官方件与提交件数值/结论不一致 | `reject_resubmit`（`suspect`/`fake`） |
| 真伪 | 无二维码、链接失效、需验证码 | **不判退**：判 `unverifiable` + 备注"机构原始报告无法获取"，照常审其余各关 |
| 规范 | 超最严限值，但人工核实属另一管控范围且在该范围限值内 | `pass` / `conditional_pass`（记录范围判定依据） |

### 5.2 五种"可以放"的情形（避免过度判退）

1. **格式类**：页码、字体、章位不规范但不影响数据可读性 → `pass` + 观察项；
2. **填报类**：数值抄错但报告本身合格 → `reject_clarify` 让供应商改填，**不要求重送报告**；
3. **轻微超限且有客户书面接受** → `concession`，注明审批层级与限用范围，不能默默放行；
4. **超最严限值但范围内符合**：多管控范围物质，按最严值筛出"超"，但该物料实际归属范围的限值更宽且实测未超 → 人工核实后按符合处理，把范围判定写进结论；
5. **取不到官方原件的**：无二维码／官网不通／要验证码 → 判 `unverifiable`，备注"机构原始报告无法获取"，**其余各关照常审、该放就放**。这条不是质量问题，是核验条件不具备。

### 5.3 判退必须写清三件事

1. **依据**：报告第 X 页哪一行 / 规范 4.1 的 X 条；
2. **缺什么**：具体到文件名称与内容要求（例："7(a) 豁免适用性说明 + 合金牌号成分表"）；
3. **怎么补**：补交形式（新报告 / 补充说明 / 客户函）、期限建议。

### 5.4 二维码验真与双份比对（能核就核，核不了就备注）

**四步走：**

| 步 | 动作 | 失败时 |
|---|---|---|
| ① 找码 | 全页扫二维码/防伪码；记录页码、位置、数量 | 无码 → `unverifiable` + 备注"机构原始报告无法获取（报告无二维码）"，**不阻断** |
| ② 解码 | 解出内容原文，判别类型：官网查询链接 / 防伪码 / 纯文本 / 其他 | 解不出（模糊、缺损）→ `unverifiable` + 备注"机构原始报告无法获取（二维码不可解码）"，**不阻断** |
| ③ 取件 | 按链接取回官方报告（或输入查询码查报告），保存 PDF + 哈希 + 页数 + 下载时间 | 需验证码/超时/官网不可达/需账号 → `unverifiable` + 备注"机构原始报告无法获取（原因）"，**不阻断** |
| ④ 比对 | **只在取到件时才做**：提交件 vs 官方件，逐字段比对 | 有差异 → `suspect`；查无此报告 → `fake` |

> **这一关的设计原则：能下载就下载，下载不了就备注，不因此卡住报告。**
> 但**比对是零容忍的**：一旦取到官方件，信息必须与提交件完全等同——编号、日期、机构、样品、数值、结论、签字人任何一处不同，就不是"有一点差异"，而是"这份报告不能用"。

**比对字段（10 项，逐项给结论）：**

| 字段 | 比什么 | 不一致的后果 |
|---|---|---|
| 报告编号 | 全字符，含 R1/R1X1C | 直接 `fake` 或 `suspect` |
| 签发日 | 年月日 | `suspect`，且影响有效期判定 |
| 检测机构 | 名称 + 域名归属 | `suspect`（可能换机构出假报告） |
| 样品/型号 | 型号、料号、批号 | `suspect`（可能拿别的报告顶替） |
| 测试项目 | 项数、项目名 | `suspect`（可能删项） |
| 测试数值 | 逐项数值 + 单位 | `suspect`（最常见的篡改点） |
| 结论 | PASS/符合/不合格原文 | `suspect` |
| 签字人 | 姓名、职务 | `suspect` |
| 页数与版式 | 总页数、页脚、页码连续性 | `suspect` |
| 文件哈希 | SHA-256 | 一致 → 同一份文件；不一致但字段全同 → 可能重新导出，记 note |

**判定与后续：**

| 判定 | 含义 | 处置 |
|---|---|---|
| `authentic` | 官方件与提交件关键字段全一致 | 正常走后续关卡 |
| `suspect` | 取到官方件但有差异 | 不得 `pass`；按差异严重度走 `reject_clarify` / `reject_resubmit` |
| `fake` | 官方渠道查无此报告或编号对不上 | `reject_resubmit` + 升级核查，**永久不进批量** |
| `unverifiable` | 取不到件、无法比对 | **不判退、不阻断**，备注"机构原始报告无法获取"；可继续审核与批量，界面标注"未验真" |

**结论写法**（进 `review_comment`）：

```text
【真伪核验】提交件报告编号 SHAEC26004811929；二维码 1 枚（第 1 页右下），指向 sgs.com 查询页，查询码可解析；
已取回官方件（SHA-256 4f2a…，6 页）。逐项比对：编号/签发日/机构/样品/10 项数值/结论/签字人 全部一致 → authentic。
```

```text
【真伪核验】提交件报告编号 CANEC25007494801；二维码 1 枚，解码得报告号 CANEC2500749480**2**，与提交件不一致；
官方页查无报告号 …801。判定 fake：扫码件与提交件非同一份，且该编号在官方渠道不存在。建议退回并升级核查。
```

```text
【真伪核验】提交件报告编号 WTF26F08245686R1X1C；报告未见二维码，无法取回机构原始报告。
判定 unverifiable，备注：机构原始报告无法获取。本次真伪未核验，不影响报告数据审核，其余各关照常判定。
```

```text
【真伪核验】提交件报告编号 SHAEC26004811929；已识别二维码并解析出查询链接，但机构查询页需输入验证码且本次访问超时，
未能取回官方件。判定 unverifiable，备注：机构原始报告无法获取（需验证码）。建议后续补核，本次不阻断。
```

### 5.5 一键 AI 自动批量审批（审核界面功能）

**界面位置**：审核页顶部 → 勾选待审单据 →「一键 AI 自动批量审批」→ 出预检结果 → 确认执行。

**准入条件（全部满足才允许自动批，任一条不满足即转人工）：**

| # | 条件 | 判定来源 |
|---|---|---|
| 1 | 真伪 = `authentic`；**或** `unverifiable` 且已备注"机构原始报告无法获取" | 第六关 |
| 2 | 其余五关全部 `pass`（无 `partial`、无 `fail`） | 各关结果 |
| 3 | 填报与报告逐字段一致（`differences` 为空） | 第五关 |
| 4 | 规范比对无超限、无禁用（`contains_banned` 为空） | 第四关 |
| 5 | 无待核豁免（`exemption_review` 无 `unconfirmed`） | 第四关 |
| 6 | 无待核管控范围（`scope_pending` 全为 false） | 【二】规范判定 |
| 7 | 有效期合格（RoHS / 卤素 / REACH 均未超 1 年） | 第一关 |
| 8 | 无历史未闭环判退（同料号上次判退项已全部闭环） | `{{history}}` |
| 9 | 报告类型与页签匹配（无"卤素报告填 RoHS 页签"这类错配） | 分流结果 |

> 第 1 条是"能核则核"：因为验真不是硬性要求，`unverifiable` 不挡自动批；但 `suspect` / `fake` 一律挡，无一例外。

**执行结果分两类：**

| 分类 | 处理 | 留痕 |
|---|---|---|
| 零偏差（9 条全满足） | **一次性批量通过**，逐单置 `auto_approved` | 批量号 + 规则版本 + 逐单命中条件 + 时间 + 账号 + 未验真单数，可回滚 |
| 有偏差（任一条不满足） | **不自动批**，进人工队列，按偏差类型分组排序（真伪存疑优先） | 偏差清单 + 建议动作 + 缺证清单 |

**批量界面必须给的五个数**：待审总数 / 可自动批数 / 需人工数 / **其中未验真（机构原始报告无法获取）条数** / 按偏差类型分布（真伪、超期、缺项、数值差异、填报失真、超最严限值）。

**红线：**

1. 只要出现 `suspect` / `fake`，一律不进自动批；`unverifiable` 可进，但界面与日志必须标注"未验真"；
2. 自动批不允许"部分条件放宽"——不存在"只差一条就批了"；
3. 批量执行后必须能逐单回滚，回滚要留原因；
4. 模型只输出分类与理由，`auto_approved` 由系统写库，模型不得在文案里说"已批准"；
5. 不得因为"这批都没验真"就整批跳过，也不得把未验真写成"已验真"。`

### 5.6 规范判定：4.1 口径与多管控范围（公司规则落地）

**规则原文（执行口径）：** 通过物料的材料成分及环保测试结果，与《物料环保认证规范》4.1「禁止或限制使用的有害物质」的管控物质及限值做比对；若一个物质针对不同的管控范围有多个管控限值，**按最严的来管控**；当超出限值时，**再通过人工复核的方式识别管控范围**，确认是否在相应管控范围对应的限值内。

**落地成四步：**

| 步 | 谁做 | 动作 | 输出 |
|---|---|---|---|
| ① 取基准 | 系统 | 按物料类别取出 4.1 中该物质全部管控范围与限值 | `scope_limits[]`：范围 / 限值 / 单位 / 条款 |
| ② 取最严 | 系统 | 取数值最小的限值为筛选用限值 | `strictest_limit` + 对应范围 |
| ③ 先筛 | 系统/模型 | 值 ≤ 最严值 → 符合；值 > 最严值 → **打标待核，不判超限** | `exceeds_strictest` / `scope_pending` |
| ④ 复核 | **工程师** | 识别物料实际管控范围，比对对应限值 | `within_scope` / `over_scope` / `scope_mismatch` |

**举例（Cd 两类范围）：**

| 管控范围 | 限值 | 实测值 | 最严筛 | 人工复核 |
|---|---|---|---|---|
| 一般电子电气均质材料 | 100 ppm | 120 ppm | 超最严（100） | 该物料属"包装材料"范围，限值 100 ppm → `over_scope`（仍超） |
| 包装材料 | 100 ppm | 120 ppm | — | — |
| 某客户特殊件 | 200 ppm | 120 ppm | — | 若该物料属此范围 → `within_scope`（符合） |

**三条边界：**

1. **最严值只用于"先筛"**，不是最终判定限值；最终以人工确认的管控范围对应限值为准。
2. **模型不替工程师定范围**：`final_status` 在人工回填前恒为 `pending_manual_scope_check`，报告里也不得写"超限"或"符合"这类定性词，只写"超最严限值 X，待核管控范围"。
3. **同一物质不同范围限值不同且单位不同时**（如两类六价铬：mg/kg 与 µg/cm²），不得跨单位比较，直接转人工。

**进审核意见的写法：**

```text
【规范核对】Cd 实测 120 ppm。4.1 中 Cd 有 2 个管控范围：一般均质材料 100 ppm、客户特殊件 200 ppm；
按最严 100 ppm 先筛 → 超最严 1.2 倍，已标待核。经复核该物料属"一般均质材料"范围（依据：物料类别=电子料，
用途=焊接），限值 100 ppm → 超出 20 ppm，判不符合。
```

```text
【规范核对】Cd 实测 120 ppm。按最严限值 100 ppm 先筛 → 超最严；经复核该物料属客户特殊件范围（依据：客户 XX
限用清单 2026 版第 3 条，限值 200 ppm）→ 在范围内，符合。范围依据已随审核意见留痕。
```

### 5.7 ND / Negative 判定与单位换算（V1.4 新增）

#### 5.7.1 ND / Negative 就是符合

**一句话：ND 是有结论的（符合），不是"待定"，更不是"要供应商再去证明"。**

| 报告写法 | result_type | 含量列 | 结论 | 备注 |
|---|---|---|---|---|
| `ND`、`N.D.`、`Not Detected`、`未检出` | ND | `ND` | **符合** | 记 MDL/LOQ |
| `<MDL`、`<LOQ` | ND | `ND` | **符合**（LOQ > 限值时例外） | 记检出限数值 |
| `Negative`、`阴性`（Cr6+ 定性/斑点法） | ND | `ND` | **符合** | 原文 `Negative` 保留 |
| `NA`、`N/A`、`不适用`、`未要求` | NA | `NA` | 该项不判 | 记"不适用" |
| 空白、`—`、"未检测" | NA | `NA` | 该项不判 | 记"未检测" |

**只有两种情况 ND 不能判符合**：

1. **MDL ≥ 限值**：限值 2 ppm、MDL 5 ppm → ND 只能证明"<5 ppm"，证不了 <2 ppm → 判 `undeterminable`，要求换更灵敏方法重测。
2. **`<LOQ` 且 LOQ > 限值**：限值 2 ppm、报告 `<5 ppm` → 按 5 ppm 判，**超限**。

**ND 的禁止操作**：填 0／`—`／空白；判"待定"；要求"核对检出限和单位能证明符合"；参与跨量纲换算；丢弃 `Negative` 原文。

> 这条直接对应供应商版 v1.4 的一个实际误报：SHAEC25033592207 的 Cd/Cr6+/Hg 三项 ND，被显示成"—/待定"并附三条"请对照原报告确认检出限"，整份报告结论从"符合"掉到"待判定"。审核端如发现供应商填报是"待定"，**应直接改判符合**，不作为退回理由。

#### 5.7.2 单位换算规则（完整内嵌）

**第一步：判量纲。** 未归类就换算的结论一律无效。

| 类 | 量纲 | 单位 | 能否与 mg/kg 换算 |
|---|---|---|---|
| **A 质量分数** | 质量/质量 | ppm、mg/kg、µg/g、%、ppb、µg/kg、ng/g | **能，精确** |
| **B 面积载量** | 质量/面积 | µg/cm²、µg/m²、mg/m²、mg/dm²、g/m² | 不能，需面密度 W |
| **C 液体浓度** | 质量/体积 | mg/L、µg/mL | 不能，需溶液密度 ρ |
| **D 气体浓度** | 质量/体积 | mg/m³、ppm(v) | 不能，需摩尔质量 M 与 Vm |
| **E 释放速率** | 质量/(面积·时间) | µg/(cm²·week) | 不能，属释放试验 |

> `mg/m³`（气体）与 `mg/m²`（载量）只差一个字母，量纲完全不同，禁止互转。

**A 类精确换算**：

```
1 ppm(w/w) = 1 mg/kg = 1 µg/g = 10⁻⁴ %
1 %        = 10⁴ ppm  = 10⁴ mg/kg
1 ppb      = 1 µg/kg  = 10⁻³ ppm
```

| % | ppm = mg/kg | 典型限值 |
|---|---|---|
| 0.1 | 1000 | RoHS 十项；REACH SVHC 阈值 |
| 0.01 | 100 | RoHS 镉 |
| 0.0005 | 5 | 规范加严限值（Cd 在塑料/橡胶/油墨/涂料等） |
| 0.0003 | 3 | 皮革 Cr(VI) |

**B 类内部换算**：

```
1 µg/cm² = 10 000 µg/m² = 10 mg/m² = 0.01 g/m² = 0.1 mg/dm²
1 mg/m²  = 0.1 µg/cm²
1 mg/dm² = 10 µg/cm²
```

> 规范写 `<1 µg/m²`、报告报 `0.26 µg/cm²` = 2600 µg/m²，**超标 2600 倍**，不是合格。这一条每年都有人踩。

**跨量纲 F1–F6**（桥接参数：面密度 W，g/m²；取法 ①实测称重 `W = m/A` ②`W[g/m²] = t[µm] × ρ[g/cm³]`，系数恰为 1）：

| # | 方向 | 公式 |
|---|---|---|
| F1 | µg/cm² → mg/kg | `C = L × 10⁴ / W` |
| F2 | mg/kg → µg/cm² | `L = C × W / 10⁴` |
| F3 | µg/m² → mg/kg | `C = L' / W` |
| F4 | mg/kg → µg/m² | `L' = C × W` |
| F5 | mg/m² → mg/kg | `C = 1000 × L'' / W` |
| F6 | mg/dm² → mg/kg | `C = 10⁵ × L''' / W` |

自检：t=10 µm、ρ=1.2 → W=12；L=1.2 µg/cm² → C=1000 mg/kg=0.1%；反算 1.2 ✓

**速查（同样 1 µg/cm²，差异 720 倍）**：塑胶本体 4.2 ／ 皮革 11.1 ／ 纺织面料 66.7 ／ 电镀镍层 225 ／ 油漆涂料 308 ／ 丝印油墨 714 ／ 薄涂层 3030（mg/kg）。

**R1–R10**：

| 编号 | 规则 | 判据 |
|---|---|---|
| R1 | 先判量纲再换算 | 未归类就换算的结论无效 |
| R2 | 桥接参数必须实测可追溯 | 无来源的默认值 → 判"依据不足" |
| R3 | 判定优先用限值原生单位 | 跨量纲首选要求按限值单位重测/重报 |
| R4 | 保守（最不利）取值 | W 取最小值，仍低于限值才可判合格 |
| R5 | 换算留痕五要素 | 原值/参数来源/公式号/结果/判定基准 |
| R6 | 有效数字不超实测 | 临界 ±10% 必须重测 |
| R7 | ND 不参与换算 | ND≠0 mg/kg，不得折成 µg/cm² |
| R8 | 均质材料口径 | 涂层/镀层/油墨独立取样，禁止整件平均稀释 |
| R9 | 单位书写消歧 | 写全上标；ppm 注明 w/w；面积单位不明先确认 |
| R10 | 多限值按最严 | 先统一单位（默认 mg/kg），再取最严值 |

**E1–E6 常见错误**：①0.1% 与 5 ppm 混为一谈（差 200 倍）；②「1 µg/cm² = 10 ppm」当固定系数（随 W 变 720 倍）；③`0.26 µg/cm²` 与 `<1 µg/m²` 直接比（差 10000 倍）；④`mg/dm²` 当 `mg/m²`（差 100 倍）；⑤整件平均稀释涂层（违反 R8）；⑥`W = t×ρ×0.001`（算出 kg/m²，差 1000 倍）。

#### 5.7.3 提示分级与误报收敛（L0–L3）

| 级别 | 触发 | 界面表现 |
|---|---|---|
| **L0 静默** | ND / Negative 判符合；数值 < 50% 限值；有效期 > 30 天 | 不提示、不写意见、只进 payload |
| **L1 记录** | 检出未超限（50%–100%）；样品间差异；规范未管控物质 | 只进 `observations[]` |
| **L2 提示** | 范围待核；豁免待核；MDL ≥ 限值；关键项未检测；有效期 ≤ 30 天 | 合并成**一条**，列出全部涉及项 |
| **L3 阻断/判退** | 超限；禁用检出；过期；`fake`/`suspect`；填报失真影响结论 | 独立显示，逐条给依据 |

**合并规则**：同根因一条；特殊条款物质（Zn、P 等）合并为一条"属条件条款，需按实际用途确认范围"；"若用于包装…""若用于电池…"合并一句且用途已填不出；L2 每份 ≤ 3 条，超出降 L1；L0 行不得出现在任何提示、备注、findings、审核意见中。

**禁止句式**："请对照原报告确认检出限和单位能证明符合""请核实是否满足要求""建议进一步确认""请自行判断"。

> **误报不是严谨**。一条"请核实"如果指向的是 ND，那它就是噪声：它把一份符合的报告说成待定，还占用了工程师的注意力。审核意见里每留一条提示，都要能回答"这条如果我不写，会漏掉什么"。

**样例对照（SHAEC25033592207，A18 条件条款）**

| 修改前 | 修改后 |
|---|---|
| Cd/Cr6+/Hg 含量「—」、结论「待定」 | 含量 `ND`、结论 **符合** |
| 三条"请对照原报告确认检出限…" | **无**（L0 静默） |
| Zn 353400、P 2.1 各一条"复核适用范围" | 合并一条 L2 |
| "若用于包装…""若用于电池…"两条 | 合并一句；用途已填则不出 |

---

## 6. 处置建议与措辞尺度

| 建议动作 | 什么情况 | 对供应商的措辞 |
|---|---|---|
| `pass` | 六关全过（真伪可为"未验真"） | "报告符合要求，予以接收"（备注里已注明未验真） |
| `conditional_pass` | 有观察项但不影响结论 | "予以接收，同时请关注：…" |
| `reject_clarify` | 数据可用、证据不足 | "请补充以下材料后重新提交审核：…" |
| `reject_resubmit` | 报告不可用 | "本次报告不能作为符合性证据，请重新送检并提交新报告" |
| `concession` | 轻微超限 + 客户书面接受 | "拟让步接收，需 X 级审批；限用范围：…" |

> 措辞红线：说"不能作为证据"，不说"你们质量有问题"；说"请补充 X 文件"，不说"加强管理"。

---

## 7. 输出 JSON Schema

```json
{
  "audit": {
    "report_no": "A2250944459101001R1",
    "report_type": "rohs|halogen|reach|mixed",
    "institution": {"name_std": "华测检测（CTI）", "confidence": 0.95},
    "issue_date": "2025-12-25",
    "expiry": {"policy": "one_year", "expiry_date": "2026-12-24",
               "status": "valid|expired", "days_expired": 0},
    "material": {"material_no": "", "category": "", "usage": "", "customer_req": null}
  },
  "gates": [
    {"gate": "authenticity", "result": "pass|fail|partial|unverifiable", "issues": [], "evidence": ["p.1 二维码 → sgs.com 官方件 SHA-256 4f2a…"]},
    {"gate": "validity", "result": "pass|fail|partial", "issues": [], "evidence": ["p.1 签署行"]},
    {"gate": "coverage", "result": "pass|fail|partial", "issues": ["缺 PBB/PBDE"], "evidence": ["p.3 结果表"]},
    {"gate": "data", "result": "pass|fail|partial", "issues": [], "evidence": []},
    {"gate": "spec", "result": "pass|fail|partial", "issues": [], "evidence": ["规范 4.1 表1"]},
    {"gate": "filing", "result": "pass|fail|partial", "issues": [], "evidence": []}
  ],
  "qr_verification": {
    "verify_mode": "best_effort|required",
    "qr_found": true,
    "codes": [{"page": 1, "position": "右下", "content_raw": "https://www.sgs.com/verify?no=SHAEC26004811929&code=8F2A",
               "content_type": "url|code|text|other",
               "parsed_report_no": "SHAEC26004811929", "verify_url": "https://www.sgs.com/verify?no=…",
               "institution_domain": "sgs.com"}],
    "fetch": {"status": "ok|blocked|captcha|not_found|timeout|offline",
              "official_file": {"file_name": "SHAEC26004811929.pdf", "sha256": "4f2a…", "pages": 6,
                                "downloaded_at": "2026-11-26T15:20:00+08:00"}},
    "official_report_available": true,
    "verdict": "authentic|suspect|fake|unverifiable",
    "verdict_reason": "编号/签发日/机构/样品/10 项数值/结论/签字人全部一致",
    "remark_text": null,
    "remark_note": "仅 unverifiable 时填写，固定为「机构原始报告无法获取」+ 可选原因"
  },
  "report_comparison": {
    "submitted_file": {"sha256": "9c31…", "pages": 6},
    "official_file": {"sha256": "4f2a…", "pages": 6},
    "text_diff_ratio": 0.0,
    "fields": [{"field": "报告编号", "submitted": "SHAEC26004811929", "official": "SHAEC26004811929", "match": true},
               {"field": "Pb 数值", "submitted": "ND", "official": "ND", "match": true}],
    "mismatch_count": 0,
    "conclusion": "两件同一份，关键字段全一致"
  },
  "spec_check": {
    "spec_source": {"name": "麦米《物料环保认证规范》", "version": "V3.2", "source": "system", "clause": "4.1"},
    "items_checked": 14,
    "hits": [{"substance": "Cd", "report_value": 120, "unit": "ppm",
              "scope_limits": [{"scope": "一般均质材料", "limit": 100, "clause": "4.1 表1"},
                               {"scope": "客户特殊件", "limit": 200, "clause": "客户限用清单 2026 版"}],
              "strictest_limit": 100, "strictest_scope": "一般均质材料",
              "exceed_ratio": 1.2, "exceeds_strictest": true, "scope_pending": true,
              "manual_scope": {"scope": null, "limit": null, "result": "pending_manual_scope_check",
                               "basis": null, "by": null, "at": null},
              "final_status": "pending_manual_scope_check",
              "hit_type": "over_limit|banned|exemption|detected|not_in_spec|pending_scope"}],
    "contains_banned": [],
    "exemption_review": [{"clause": "7(a)", "declared_by": "客户/供应商",
                          "applicable": "confirmed|unconfirmed|not_applicable",
                          "evidence": "未提供合金成分表"}]
  },
  "differences": [{"field": "rows.Pb.result", "report_value": "864669", "filled_value": "8646",
                   "impact": "结论相关|仅记录", "page": 3}],
  "verdict": {
    "suggested_action": "pass|conditional_pass|reject_clarify|reject_resubmit|concession",
    "severity": "fatal|repairable|observable",
    "blocking_allowed": true,
    "executed_by_model": false,
    "reasons": ["Pb 864,669 ppm 超规范限值 1000 ppm 达 864 倍（报告 p.3；规范 4.1 表1）",
                "引用 7(a) 豁免仅有客户声明，未附合金成分与用途证明（报告 p.5 Remark）"],
    "missing_evidence": ["RoHS 7(a) 豁免适用性说明", "合金牌号与成分表"],
    "conditions": null,
    "review_comment": "【审核意见】…【/审核意见】"
  },
  "auto_approval": {
    "eligible": false,
    "checked_rules": [{"rule": "authenticity_ok", "ok": true, "detail": "authentic"},
                      {"rule": "five_gates_pass", "ok": false, "detail": "spec 关 fail：Cd 超最严限值待核"},
                      {"rule": "filing_consistent", "ok": true},
                      {"rule": "no_over_limit_no_banned", "ok": false},
                      {"rule": "no_pending_exemption", "ok": true},
                      {"rule": "no_scope_pending", "ok": false},
                      {"rule": "expiry_ok", "ok": true},
                      {"rule": "no_open_history", "ok": true},
                      {"rule": "tab_type_match", "ok": true}],
    "blocked_by": ["spec", "scope_pending"]
  },
  "operator": {"name": null, "action": null, "action_at": null},
  "alerts": [{"level": "L0|L1|L2|L3", "code": "nd_compliant|range_pending|exemption_pending|mdl_ge_limit|not_tested|expiring|over_limit|banned|expired",
             "text": "", "items": ["Cd", "Cr6+", "Hg"], "page": 2}],
  "observations": [{"code": "detected_below_limit|inter_sample_variance|not_in_spec",
                    "text": "", "value": 38, "unit": "ppm", "limit": 500}],
  "findings": [{"level": "P0|P1|P2", "issue": "", "evidence": "", "action": ""}]
}
```

字段约定：

| 字段 | 约定 |
|---|---|
| `gates[].result` | `pass` 全过 / `partial` 有观察项 / `fail` 不过 / `unverifiable` 无法核验（仅真伪关） |
| `qr_verification.verify_mode` | `best_effort`（默认，非强制）/ `required`（客户或体系强制时）；本版默认 `best_effort` |
| `qr_verification.qr_found=false` | 判 `unverifiable`，`remark_text` 写"机构原始报告无法获取（报告无二维码）"，**不阻断、可进批量** |
| `qr_verification.fetch.status` | `ok` 取到件 / `blocked` 官网拒绝 / `captcha` 需验证码 / `not_found` 查无此报告 / `timeout` 超时 / `offline` 不可达 |
| `qr_verification.official_report_available` | 是否取到官方件；false 时 `report_comparison` 置 null，不得编造比对结果 |
| `qr_verification.verdict` | `authentic` / `suspect` / `fake` / `unverifiable` 四值 |
| `qr_verification.remark_text` | 仅 `unverifiable` 时填，固定以**"机构原始报告无法获取"**开头，可加原因；其余为 null |
| `report_comparison.text_diff_ratio` | 文本差异率；> 0 但字段全同需在 note 说明（重新导出/OCR 差异） |
| `spec_check.spec_source.clause` | 固定 `"4.1"`；比对基准只能是 4.1 管控物质与限值 |
| `spec_check.hits[].strictest_limit` | 该物质全部管控范围中最严（数值最小）的限值，仅用于先筛 |
| `spec_check.hits[].exceeds_strictest` | 超最严限值为 true；**此时不得判超限** |
| `spec_check.hits[].scope_pending` | 待人工核管控范围；为 true 时禁止自动审批 |
| `spec_check.hits[].manual_scope.result` | `pending_manual_scope_check` / `within_scope` / `over_scope` / `scope_mismatch`，由工程师回填 |
| `spec_check.hits[].final_status` | 人工回填前恒为 `pending_manual_scope_check` |
| `spec_check.hits[].hit_type` | over_limit / banned / exemption / detected / not_in_spec / pending_scope |
| `exemption_review[].applicable` | `confirmed` 有证据且在范围内 / `unconfirmed` 有声明无证据 / `not_applicable` 不在范围 |
| `differences[].impact` | `结论相关` 需重送或重判 / `仅记录` 可更正 |
| `verdict.severity` | `fatal` 重送 / `repairable` 澄清 / `observable` 放行带观察 |
| `verdict.executed_by_model` | **恒为 false** |
| `verdict.blocking_allowed` | true（审核节点允许判退），但必须人点触发 |
| `auto_approval.eligible` | 9 条准入全满足才为 true（第 1 条允许 `unverifiable`）；模型只判定，`auto_approved` 由系统落库 |
| `auto_approval.checked_rules[]` | 逐条给 ok 与 detail，便于界面列出"卡在哪一条" |
| `review_comment` | 可直接贴审核意见栏，含依据与要求；`unverifiable` 时**必须含"机构原始报告无法获取"**一句 |
| `alerts[]` | 分级提示（§5.7.3）：`L0` 不出（出了前端丢弃）、`L1` 只记录、`L2` 合并一条、`L3` 阻断；`items[]` 列出该条涉及全部物质 |
| `observations[]` | 观察项：检出未超限、样品间差异、规范未管控物质；**不弹提示、不进审核意见** |
| ND 判定 | 报 ND / `Negative` / `<MDL` / `<LOQ` → 结论**符合**、含量列 `ND`；仅 `MDL≥限值`（undeterminable）与 `LOQ>限值`（按上限判超限）两种例外 |

---

## 8. 审核意见文案（六场景，可直接用）

**A. 退回澄清（豁免无证据）**

```
【审核意见】依据《物料环保认证规范》V3.2 核对：报告第 3 页 Pb 864,669 ppm，超规范限值 1000 ppm 达 864 倍；
第 5 页 Remark 引用 RoHS 7(a) 豁免，声明方为客户，实验室未核实，亦未附合金牌号与成分表。
豁免适用性不成立即视为超限。请补充：①7(a) 豁免适用性说明（明确该焊锡膏用于豁免范围内的焊点）；
②合金牌号与成分表；③如涉及客户特批，附客户书面确认。补齐后重新提交审核。【/审核意见】
```

**B. 退回重送（报告超期）**

```
【审核意见】报告编号 SHAEC25016948335，签发日 2025-08-27，有效期至 2026-08-26，已超期 92 天，
不能作为当前符合性证据。请重新送检并提交 1 年内的新报告；新报告需覆盖 RoHS 十项并注明样品与料号对应关系。【/审核意见】
```

**C. 通过（带观察项）**

```
【审核意见】报告 CANEC2600xxxxx 经核对：编号/签发日/机构/签署齐全；RoHS 十项齐全；六价铬 µg/cm² 与 mg/kg 分列正确；
按《物料环保认证规范》V3.2 逐项比对无超限、无禁用物质。予以接收。
观察项：附录参考型号为客户声明、实验室未核实，不作为本次测试型号依据。【/审核意见】
```

**D. 让步接收（轻微超限 + 客户接受）**

```
【审核意见】报告 xxxx：Cd 检出 120 ppm，超规范限值 100 ppm，超 1.2 倍；供应商提供客户 2026-10-xx 书面接受函
与批次限用说明。拟让步接收，限用于该客户指定机型，需环保经理审批；后续批次须提供 Cd ≤ 100 ppm 的新报告。【/审核意见】
```

**E. 真伪存疑（扫码件与提交件不一致）**

```
【审核意见】报告编号 CANEC25007494801：第 1 页二维码解码得报告号 CANEC25007494802，与提交件不一致；
在 sgs.com 验证页查询 CANEC25007494801 无结果。不能确认该报告为机构出具原件，本次报告不能作为符合性证据。
请提供可在官网核验的正式报告，并说明扫码件与提交件编号不同的原因。已升级核查。【/审核意见】
```

**F. 超最严限值但管控范围内符合（改判）**

```
【审核意见】Cd 实测 120 ppm，4.1 中 Cd 有 2 个管控范围（一般均质材料 100 ppm、客户特殊件 200 ppm）。
按最严 100 ppm 先筛为超限，经复核该物料属客户特殊件范围（依据：客户 XX 限用清单 2026 版第 3 条），
限值 200 ppm，实测未超 → 判定符合。范围判定依据已随本意见留痕。【/审核意见】
```

---

## 9. 批量审核（含"一键 AI 自动批量审批"）

### 9.1 批量的两种结果

| 结果 | 条件 | 执行 |
|---|---|---|
| **零偏差 → 自动批** | §5.5 九条准入全满足 | 一次性批量通过，逐单置 `auto_approved` |
| **有偏差 → 人工** | 任一条不满足 | 进人工队列，按偏差类型分组（真伪存疑排第一） |

### 9.2 批量调用模板

```text
【任务】按 SYSTEM 规则批量审核下列报告，逐份给结论，并标注可自动批 / 需人工。只输出 JSON。

【批量上下文】{{batch_context}}   ← 批量号、待审条数、规则版本、执行账号
【麦米规范·系统注入】{{system_spec}}
【报告基准日】{{today}}

【待审清单】
{{items}}   ← 每条：报告编号 | 料号 | 供应商 | 提交日期 | 报告文本 | 二维码结果 | 官网下载件 | 供应商填报数据
```

### 9.3 批量输出要求

```text
1. 逐份审，单份失败不阻断；失败写 errors[]（含失败原因与已完成的关卡）。
2. 同一供应商同一料号多份报告，先按"最新有效版"去重，旧的标 superseded，不重复计数。
3. 每份给：suggested_action、auto_approval.eligible、blocked_by[]、一句判定理由。
4. 汇总：total / auto_eligible / manual_required / pass / conditional_pass / reject_clarify / reject_resubmit / concession。
5. 按偏差类型计数：真伪 / 超期 / 缺项 / 数值差异 / 填报失真 / 超最严限值 / 待核豁免 / 待核管控范围。
6. 输出"高频退回原因 TOP5"，用于反推供应商培训与前端校验规则。
7. 模型只分类、不执行：auto_approved 由系统按规则写库；措辞里不得出现"已批准/已通过"。
```

### 9.4 批量执行后的界面要求

| 项 | 要求 |
|---|---|
| 预检页 | 先展示"可自动批 N 条 / 需人工 M 条"，工程师确认后才执行（默认不自动跑） |
| 执行日志 | 批量号 + 规则版本 + 每单命中条件 + 时间 + 执行账号 |
| 回滚 | 支持按批次整体回滚、按单条回滚；回滚必须填原因 |
| 人工队列 | 按偏差类型排序，真伪存疑置顶；每条带"卡在哪一条准入" |
| 统计 | 自动批占比 + 自动批被回滚率（监控误批） |

---

## 10. 自检清单（31 条，出结论前逐条过）

1. 前五关是否都过了，有没有跳过某关直接给结论；第六关是否如实标注（authentic/suspect/fake/unverifiable）。
2. 报告编号是否含版本后缀；是否被更新版本替代。
3. 有效期是否三类都按 1 年判；有没有放过卤素/REACH 的超期件。
4. 结论是否都能落到"页码 + 原文"或"规范条款"。
5. 缺项是否具体到物质/部件名称。
6. 检出限 ≥ 限值的项是否被判为不可判定，而不是"符合"。
7. 六价铬单位是否混用或折算。
8. 多部件是否逐部件核对。
9. 报告结论与明细矛盾是否已列为问题。
10. 豁免是否核了适用性（谁声明、是否在范围、有无证据）。
11. 规范限值与报告限值不一致时，是否按规范口径判并记录差异。
12. 填报失真是否单独列项，并区分"结论相关"与"仅记录"。
13. `missing_evidence[]` 是否具体到可交付物，而不是"补充相关材料"。
14. 建议动作是否符合优先级（最严一档）。
15. `severity` 是否与建议动作匹配（fatal↔重送、repairable↔澄清、observable↔放行）。
16. `executed_by_model` 是否 false；措辞里有没有"已退回/已驳回"。
17. 意见文案是否让供应商看完就知道改什么、补什么。
18. 有没有"建议加强管理"这类无指向表述。
19. **二维码（非强制）**：有码是否都解了、记了内容与页码；无码／解不出是否判 `unverifiable` 并备注，而不是跳过不提。
20. **"机构原始报告无法获取"这句写了吗**：取不到官方件时，`qr_verification.remark_text` 与审核意见里是否都有这一句（可加原因）。
21. **有没有把未验真当已验真**：`unverifiable` 的份，措辞里不得出现"已核验""原件已确认"；`suspect`/`fake` 是否判对。
22. **规范 4.1 口径**：比对基准是否只用 4.1；有没有拿报告限值或客户标准当规范限值。
23. **多限值最严筛**：同一物质多范围时是否取了最严值先筛；超最严值是否只打标、没有直接判超限。
24. **管控范围待核**：`scope_pending` / `final_status=pending_manual_scope_check` 是否正确置位；有没有替工程师填 `within_scope` / `over_scope`。
25. **取到件时的比对**：10 个字段逐项有结论、有哈希与页数；`report_comparison` 不得留空；未取到件时置 null 并备注，不编造。
26. **批量准入**：`auto_approval.checked_rules` 九条是否逐条判了；`unverifiable` 是否按"可批但标注未验真"处理；任一条不满足是否 `eligible=false`。
27. **批量红线**：`suspect`/`fake` 是否一律不进自动批；未验真单数是否进了批次日志；措辞里有没有"已批准"。
28. **ND 是否判了符合**：Cd / Cr6+ / Hg 以及任何报 ND（含 `Negative`、`<MDL`、`<LOQ`、`未检出`）的项，结论是否 `符合`、含量列是否 `ND`；有没有残留"待定""—""请核对检出限"。
29. **ND 两条例外是否只在这两种情况下用**：`MDL ≥ 限值` → undeterminable；`<LOQ` 且 LOQ > 限值 → 按上限判超限。其余给 ND 加码一律算错。
30. **单位换算是否合规**：跨量纲有没有在无桥接参数时直接换；是否留痕（原值/参数来源/公式号/结果/判定基准）；有没有"1 µg/cm² = 10 ppm"这类固定系数。
31. **提示是否收敛**：L0 行（ND 判符合、<50% 限值）是否完全没进提示/备注/findings/审核意见；同根因是否只一条；特殊条款是否合并；L2 是否 ≤ 3 条；禁止句式（"请核实是否满足要求""建议进一步确认"等）是否清零。

---

## 11. Few-shot（五例，均取自实测报告）

### 例 1｜CTI 焊锡膏：报告 PASS，但豁免无证据 → 退回澄清

```json
{"audit":{"report_no":"A2250944459101001R1","report_type":"rohs",
  "institution":{"name_std":"华测检测（CTI）","confidence":0.95},"issue_date":"2025-12-25",
  "expiry":{"policy":"one_year","expiry_date":"2026-12-24","status":"valid","days_expired":0},
  "material":{"material_no":"","category":"焊锡膏","usage":"焊接","customer_req":null}},
 "gates":[
  {"gate":"authenticity","result":"pass","issues":[],"evidence":["p.1 二维码 → cti-cert.com 官方件，哈希与提交件一致"]},
  {"gate":"validity","result":"pass","issues":[],"evidence":["p.1 签署行 Approved by Date Dec. 25, 2025"]},
  {"gate":"coverage","result":"partial","issues":["仅测 RoHS 十项，未附合金成分资料"],"evidence":["p.3 结果表"]},
  {"gate":"data","result":"pass","issues":[],"evidence":["p.3 Pb 864669 mg/kg，限值 1000"]},
  {"gate":"spec","result":"fail","issues":["Pb 超规范限值 864 倍，豁免适用性未证实"],"evidence":["规范 4.1 表1","p.5 Remark"]},
  {"gate":"filing","result":"pass","issues":[],"evidence":["填报值与报告一致"]}],
 "qr_verification":{"qr_found":true,
  "codes":[{"page":1,"position":"右下","content_raw":"https://www.cti-cert.com/verify?no=A2250944459101001R1",
            "content_type":"url","parsed_report_no":"A2250944459101001R1","institution_domain":"cti-cert.com"}],
  "fetch":{"status":"ok","official_file":{"sha256":"7b1e…","pages":5}},
  "verdict":"authentic","verdict_reason":"编号/签发日/机构/样品/10 项数值/结论/签字人一致"},
 "report_comparison":{"text_diff_ratio":0.0,"mismatch_count":0,
  "fields":[{"field":"报告编号","submitted":"A2250944459101001R1","official":"A2250944459101001R1","match":true}],
  "conclusion":"两件同一份，关键字段全一致"},
 "spec_check":{"spec_source":{"name":"麦米《物料环保认证规范》","version":"V3.2","source":"system","clause":"4.1"},
  "items_checked":14,
  "hits":[{"substance":"Pb","report_value":864669,"unit":"ppm",
           "scope_limits":[{"scope":"一般均质材料","limit":1000,"clause":"4.1 表1"}],
           "strictest_limit":1000,"strictest_scope":"一般均质材料","exceed_ratio":864.7,
           "exceeds_strictest":true,"scope_pending":false,
           "manual_scope":{"scope":"一般均质材料","limit":1000,"result":"over_scope","basis":"物料类别=焊接材料","by":null,"at":null},
           "final_status":"over_scope","hit_type":"exemption","spec_clause":"4.1 表1"}],
  "contains_banned":[],
  "exemption_review":[{"clause":"7(a)","declared_by":"客户","applicable":"unconfirmed",
                       "evidence":"仅有 Remark 声明，未附合金成分表与用途说明"}]},
 "differences":[],
 "verdict":{"suggested_action":"reject_clarify","severity":"repairable","blocking_allowed":true,
  "executed_by_model":false,
  "reasons":["Pb 864,669 ppm 超规范限值 1000 ppm 达 864 倍（报告 p.3；规范 4.1 表1）",
             "引用 7(a) 豁免仅有客户声明，未附合金成分与用途证明（报告 p.5 Remark）"],
  "missing_evidence":["RoHS 7(a) 豁免适用性说明","合金牌号与成分表"],
  "conditions":null,
  "review_comment":"【审核意见】…【/审核意见】"},
 "auto_approval":{"eligible":false,
  "checked_rules":[{"rule":"authenticity_ok","ok":true},{"rule":"five_gates_pass","ok":false,"detail":"spec 关 fail"},
                   {"rule":"filing_consistent","ok":true},{"rule":"no_over_limit_no_banned","ok":false},
                   {"rule":"no_pending_exemption","ok":false},{"rule":"no_scope_pending","ok":true},
                   {"rule":"expiry_ok","ok":true},{"rule":"no_open_history","ok":true},{"rule":"tab_type_match","ok":true}],
  "blocked_by":["spec","exemption"]},
 "operator":{"name":null,"action":null,"action_at":null},
 "findings":[{"level":"P1","issue":"豁免适用性未证实","evidence":"p.5 Remark","action":"补充豁免适用性证明"}]}
```

判读：真伪没问题（`authentic`），报告本身有效、数据自洽，但"超限 + 豁免无证据"不成立 → 让供应商补证而不是重送；有偏差，**不进自动批**。

### 例 2｜SGS 上海：RoHS 报告已过期 92 天 → 退回重送

```json
{"audit":{"report_no":"SHAEC25016948335","report_type":"mixed",
  "institution":{"name_std":"通标标准（SGS，上海）","confidence":0.95},"issue_date":"2025-08-27",
  "expiry":{"policy":"one_year","expiry_date":"2026-08-26","status":"expired","days_expired":92},
  "material":{"material_no":"","category":"","usage":"","customer_req":null}},
 "gates":[
  {"gate":"authenticity","result":"pass","issues":[],"evidence":["p.1 二维码 → sgs.com 官方件取回"]},
  {"gate":"validity","result":"fail","issues":["RoHS 报告超期 92 天"],"evidence":["p.1 Date of Issue 2025-08-27"]},
  {"gate":"coverage","result":"pass","issues":[],"evidence":["RoHS 10/10，卤素 3/3"]},
  {"gate":"data","result":"pass","issues":[],"evidence":["p.3 全 ND，Cl 88 ppm"]},
  {"gate":"spec","result":"pass","issues":[],"evidence":["4.1 比对无超限"]},
  {"gate":"filing","result":"pass","issues":[],"evidence":[]}],
 "qr_verification":{"qr_found":true,
  "codes":[{"page":1,"position":"右上","content_raw":"https://www.sgs.com/verify?no=SHAEC25016948335",
            "content_type":"url","parsed_report_no":"SHAEC25016948335","institution_domain":"sgs.com"}],
  "fetch":{"status":"ok","official_file":{"sha256":"a3d9…","pages":8}},
  "verdict":"authentic","verdict_reason":"关键字段一致，页数与版式一致"},
 "report_comparison":{"text_diff_ratio":0.0,"mismatch_count":0,"fields":[],"conclusion":"两件同一份"},
 "differences":[],
 "verdict":{"suggested_action":"reject_resubmit","severity":"fatal","blocking_allowed":true,
  "executed_by_model":false,
  "reasons":["签发日 2025-08-27，有效期至 2026-08-26，已超期 92 天（报告 p.1）"],
  "missing_evidence":["1 年内新报告（RoHS 十项 + 卤素三项，注明样品与料号对应）"],
  "conditions":null,
  "review_comment":"【审核意见】…【/审核意见】"},
 "auto_approval":{"eligible":false,
  "checked_rules":[{"rule":"authenticity_ok","ok":true},{"rule":"five_gates_pass","ok":false,"detail":"validity 关 fail"},
                   {"rule":"filing_consistent","ok":true},{"rule":"no_over_limit_no_banned","ok":true},
                   {"rule":"no_pending_exemption","ok":true},{"rule":"no_scope_pending","ok":true},
                   {"rule":"expiry_ok","ok":false},{"rule":"no_open_history","ok":true},{"rule":"tab_type_match","ok":true}],
  "blocked_by":["expiry"]},
 "operator":{"name":null,"action":null,"action_at":null},
 "findings":[{"level":"P0","issue":"RoHS 报告超期","evidence":"p.1","action":"退回重送"}]}
```

判读：真伪没问题、数据也没问题，但**证据失效**就是不能用——这条最容易被"看着都挺好"放过去。过期不因真伪通过而豁免。

### 例 3｜二维码扫出别的报告号：`fake` → 退回重送，永久不进批量

```json
{"audit":{"report_no":"CANEC25007494801","report_type":"mixed",
  "institution":{"name_std":"通标标准（SGS，广州）","confidence":0.95},"issue_date":"2025-04-22",
  "expiry":{"policy":"one_year","expiry_date":"2026-04-21","status":"expired","days_expired":219},
  "material":{"material_no":"","category":"铝电解电容","usage":"电源滤波","customer_req":null}},
 "gates":[
  {"gate":"authenticity","result":"fail","issues":["扫码报告号与提交件不一致，官方查无此编号"],
   "evidence":["p.1 二维码解码得 CANEC25007494802","sgs.com 查询 CANEC25007494801 → 无结果"]},
  {"gate":"validity","result":"fail","issues":["RoHS 报告超期 219 天"],"evidence":["p.1"]},
  {"gate":"coverage","result":"pass","issues":[],"evidence":["RoHS 10/10（7 部件），卤素 3/3"]},
  {"gate":"data","result":"pass","issues":[],"evidence":["p.3 A7 Pb=21 ppm"]},
  {"gate":"spec","result":"pass","issues":[],"evidence":["4.1 比对无超限"]},
  {"gate":"filing","result":"pass","issues":[],"evidence":[]}],
 "qr_verification":{"qr_found":true,
  "codes":[{"page":1,"position":"右下","content_raw":"https://www.sgs.com/verify?no=CANEC25007494802",
            "content_type":"url","parsed_report_no":"CANEC25007494802","institution_domain":"sgs.com"}],
  "fetch":{"status":"not_found","official_file":null},
  "verdict":"fake","verdict_reason":"扫码件报告号（…802）与提交件（…801）不同，且官方渠道查无 …801"},
 "report_comparison":{"text_diff_ratio":null,"mismatch_count":1,
  "fields":[{"field":"报告编号","submitted":"CANEC25007494801","official":"CANEC25007494802","match":false}],
  "conclusion":"非同一份，无法比对，需核实来源"},
 "differences":[],
 "verdict":{"suggested_action":"reject_resubmit","severity":"fatal","blocking_allowed":true,
  "executed_by_model":false,
  "reasons":["第 1 页二维码解码得报告号 CANEC25007494802，与提交件 CANEC25007494801 不一致（p.1）",
             "官方渠道查无 CANEC25007494801（sgs.com 验证页无结果）",
             "RoHS 报告签发 2025-04-22，已超期 219 天（p.1）"],
  "missing_evidence":["可官网核验的正式报告","报告来源说明（为何扫码件与提交件不同）"],
  "conditions":null,
  "review_comment":"【审核意见】…【/审核意见】"},
 "auto_approval":{"eligible":false,
  "checked_rules":[{"rule":"authenticity_ok","ok":false,"detail":"fake"},
                   {"rule":"five_gates_pass","ok":false},{"rule":"expiry_ok","ok":false}],
  "blocked_by":["fake","expiry"]},
 "operator":{"name":null,"action":null,"action_at":null},
 "findings":[{"level":"P0","issue":"真伪存疑：扫码件与提交件非同一份","evidence":"p.1 二维码","action":"退回重送并升级核查"}]}
```

判读：这份即使数值全部合规也不能收——**报告身份对不上**，数据再漂亮都没有证据价值。`fake` 是最高优先级，永久排除在批量自动审批之外。

### 例 4｜Waltek 卤素报告：无二维码、取不到官方件 → 备注说明，照常通过并可自动批

```json
{"audit":{"report_no":"WTF26F08245686R1X1C","report_type":"halogen",
  "institution":{"name_std":"沃特检验（Waltek）","confidence":0.95},"issue_date":"2026-08-27",
  "expiry":{"policy":"one_year","expiry_date":"2027-08-26","status":"valid","days_expired":0,"days_to_expiry":273},
  "material":{"material_no":"","category":"热缩套管","usage":"绝缘","customer_req":null}},
 "gates":[
  {"gate":"authenticity","result":"unverifiable","issues":["报告未见二维码，无法取回机构原始报告"],
   "evidence":["全 5 页扫描未见二维码/防伪码"]},
  {"gate":"validity","result":"pass","issues":[],"evidence":["p.1 签发日 2026-08-27；卤素同为 1 年，失效 2027-08-26，未超期"]},
  {"gate":"coverage","result":"pass","issues":[],"evidence":["Cl/Br/F 三项齐"]},
  {"gate":"data","result":"pass","issues":[],"evidence":["p.2 三项均 ND，检出限 50 ppm < 限值 900"]},
  {"gate":"spec","result":"pass","issues":[],"evidence":["4.1 比对无超限无禁用"]},
  {"gate":"filing","result":"pass","issues":[],"evidence":["填报与报告一致"]}],
 "qr_verification":{"verify_mode":"best_effort","qr_found":false,"codes":[],
  "fetch":{"status":"offline","official_file":null},
  "official_report_available":false,
  "verdict":"unverifiable",
  "verdict_reason":"报告无二维码，无法定位官方查询入口，未取回官方件",
  "remark_text":"机构原始报告无法获取（报告无二维码）"},
 "report_comparison":null,
 "spec_check":{"spec_source":{"name":"麦米《物料环保认证规范》","version":"V3.2","source":"system","clause":"4.1"},
  "items_checked":3,"hits":[],"contains_banned":[],"exemption_review":[]},
 "differences":[],
 "verdict":{"suggested_action":"pass","severity":"observable","blocking_allowed":true,
  "executed_by_model":false,
  "reasons":["卤素三项均 ND，检出限 50 ppm 低于限值（报告 p.2）","卤素报告同为 1 年有效期，至 2027-08-26 未超期"],
  "missing_evidence":[],
  "conditions":null,
  "review_comment":"【审核意见】报告 WTF26F08245686R1X1C 经核对：编号/签发日/机构/签署齐全；卤素 Cl/Br/F 三项齐全，均未检出（检出限 50 ppm，低于限值 900/900/1500 ppm）；按《物料环保认证规范》V3.2 的 4.1 逐项比对无超限、无禁用物质；卤素报告同为 1 年有效期（至 2027-08-26），未超期。予以接收。备注：机构原始报告无法获取（报告无二维码），本次真伪未核验。【/审核意见】"},
 "auto_approval":{"eligible":true,
  "checked_rules":[{"rule":"authenticity_ok","ok":true,"detail":"unverifiable 且已备注，best_effort 模式放行"},
                   {"rule":"five_gates_pass","ok":true},{"rule":"filing_consistent","ok":true},
                   {"rule":"no_over_limit_no_banned","ok":true},{"rule":"no_pending_exemption","ok":true},
                   {"rule":"no_scope_pending","ok":true},{"rule":"expiry_ok","ok":true},
                   {"rule":"no_open_history","ok":true},{"rule":"tab_type_match","ok":true}],
  "blocked_by":[]},
 "operator":{"name":null,"action":null,"action_at":null},
 "findings":[{"level":"P2","issue":"未验真：报告无二维码","evidence":"全页无二维码","action":"备注已说明，可后续向供应商索取官网可查件"}]}
```

判读：这是"能核就核、核不了就说明"的典型。报告本身干净，没有理由因为扫不到二维码就退回——但**备注必须写**"机构原始报告无法获取"，让后面看的人知道这份没验真。批量时它进"可自动批"，同时在批次日志里计入"未验真 1 件"。

### 例 5｜SGS 上海 SHAEC25033592207（A18 条件条款 + 大量 ND → 通过，提示收敛为 1 条）

要点：公司 A18 版本限值；Cd / Cr6+ / Hg 三项 ND，Pb 22、铅及其铅化合物 38 符合，Zn 353400 与 P 2.1 属"复核适用范围"条件条款。这份是**误报收敛的验收样本**：ND 显示"—"、结论"待定"、三条"请对照原报告确认检出限"。

```json
{"audit":{"report_no":"SHAEC25033592207","report_type":"rohs",
  "institution":{"name_std":"通标标准（SGS，上海）","confidence":0.95},
  "issue_date":"2025-11-18",
  "expiry":{"policy":"one_year","expiry_date":"2026-11-17","status":"valid","days_expired":0,"days_to_expiry":350},
  "material":{"material_no":"","category":"电子料","usage":"","customer_req":null}},
 "gates":[
  {"gate":"authenticity","result":"unverifiable","issues":[],"evidence":["全 4 页未见二维码/防伪码"]},
  {"gate":"validity","result":"pass","issues":[],"evidence":["p.1 签发日 2025-11-18；有效期至 2026-11-17，未超期"]},
  {"gate":"coverage","result":"pass","issues":[],"evidence":["p.2 结果表：Cd/Pb/Cr6+/Hg/Zn/P/铅及其铅化合物 7 项"]},
  {"gate":"data","result":"pass","issues":[],
   "evidence":["Cd ND（MDL 2 ppm < 20）","Cr6+ ND 斑点法阴性（MDL 0.02 µg/cm² < 500）","Hg ND（MDL 2 ppm < 100）",
               "Pb 22 ppm、铅及其铅化合物 38 ppm 均 < 500"]},
  {"gate":"spec","result":"partial","issues":["Zn、P 属 A18 条件条款物质，需按实际用途确认适用范围"],
   "evidence":["规范 A18 条件条款（包装/电池）"]},
  {"gate":"filing","result":"pass","issues":[],"evidence":["编号/日期/机构/数值全部一致"]}],
 "qr_verification":{"verify_mode":"best_effort","qr_found":false,"codes":[],
  "fetch":{"status":"not_found","official_file":null},"official_report_available":false,
  "verdict":"unverifiable","verdict_reason":"报告无二维码，官网无从检索",
  "remark_text":"机构原始报告无法获取（报告无二维码，无法定位官方件）",
  "remark_note":"仅 unverifiable 时填写"},
 "report_comparison":null,
 "spec_check":{"items_checked":7,
  "hits":[{"substance":"Zn","report_value":353400,"unit":"ppm","hit_type":"pending_scope","scope_pending":true,
           "exceeds_strictest":false,"final_status":"pending_manual_scope_check",
           "manual_scope":{"scope":null,"limit":null,"result":"pending_manual_scope_check","basis":null,"by":null,"at":null}},
          {"substance":"P","report_value":2.1,"unit":"ppm","hit_type":"pending_scope","scope_pending":true,
           "exceeds_strictest":false,"final_status":"pending_manual_scope_check",
           "manual_scope":{"scope":null,"limit":null,"result":"pending_manual_scope_check","basis":null,"by":null,"at":null}}],
  "contains_banned":[],"exemption_review":[]},
 "differences":[],
 "verdict":{"suggested_action":"pass","severity":"observable","blocking_allowed":true,"executed_by_model":false,
  "reasons":["Cd/Cr6+/Hg 三项 ND（低于检出限），Pb 22 ppm、铅及其铅化合物 38 ppm 均低于 A18 限值 500 ppm（报告 p.2）",
             "Zn 353400 ppm、P 2.1 ppm 属 A18 条件条款物质，需按实际用途确认适用范围，不判超限（报告 p.2；规范 A18）"],
  "missing_evidence":["Zn、P 的实际用途说明（是否用于包装/电池）"],
  "conditions":null,
  "review_comment":"【审核意见】报告 SHAEC25033592207 经核对：编号/签发日/机构/签署齐全；7 项结果中 Cd、Cr6+（斑点法阴性）、Hg 三项未检出，Pb 22 ppm、铅及其铅化合物 38 ppm 均低于 A18 限值 500 ppm；Zn 353400 ppm、P 2.1 ppm 属条件条款物质，请补充实际用途说明以确认适用范围。予以接收。备注：机构原始报告无法获取（报告无二维码），本次真伪未核验。【/审核意见】"},
 "auto_approval":{"eligible":false,
  "checked_rules":[{"rule":"authenticity_ok","ok":true,"detail":"unverifiable 且已备注"},
                   {"rule":"five_gates_pass","ok":false,"detail":"spec 关 partial：Zn/P 范围待核"},
                   {"rule":"filing_consistent","ok":true},{"rule":"no_over_limit_no_banned","ok":true},
                   {"rule":"no_pending_exemption","ok":true},{"rule":"no_scope_pending","ok":false},
                   {"rule":"expiry_ok","ok":true},{"rule":"no_open_history","ok":true},{"rule":"tab_type_match","ok":true}],
  "blocked_by":["spec","scope_pending"]},
 "operator":{"name":null,"action":null,"action_at":null},
 "alerts":[{"level":"L2","code":"range_pending","text":"Zn、P 属 A18 条件条款物质，需按实际用途确认适用范围","items":["Zn","P"],"page":2}],
 "observations":[{"code":"detected_below_limit","text":"Pb 22 ppm、铅及其铅化合物 38 ppm 均低于限值 500","value":38,"unit":"ppm","limit":500}],
 "findings":[]}
```

判读：

| 项 | V1.3 输出 | V1.4 输出 |
|---|---|---|
| Cd / Cr6+ / Hg 结论 | 待定 | **符合**（ND 即符合） |
| 三条"请对照原报告确认检出限…" | 有 | **无** |
| Zn / P | 两条"复核适用范围" | 合并 1 条 L2 |
| "若用于包装…""若用于电池…" | 两条 | 合并进 L2 一句 |
| 建议动作 | 疑似"退回澄清"（因待定项多） | **通过（observable）** + 补用途说明 |

> 这类报告最容易审错：ND 多、结论一栏全是"待定"，看着像"资料不全"。判定的正确姿势是——**ND 提供结论（符合），NA 才提供缺口**；7 项里没有一项 NA，就不存在覆盖不全。真正需要供应商补的只有 Zn/P 的用途说明，一条讲清。

---

## 12. 与供应商端的衔接（退回之后怎么办）

| 环节 | 谁做 | 要点 |
|---|---|---|
| 判退 | 工程师（点按钮） | 系统把 `review_comment` + `missing_evidence[]` + 依据项写入流转记录 |
| 供应商整改 | 供应商 | 按 `missing_evidence` 补材料或重送；补什么、补到什么程度已写明 |
| 重新提交 | 供应商上传 | 系统重跑供应商版（V1.5），备注块整块替换，旧备注不残留 |
| 复验 | 工程师 | 只看上次判退项是否闭环 + 本次新增问题，不重复审已通过部分；真伪问题必须重新验码，不复用上次结论 |
| 留痕 | 系统 | 谁、何时、判退了哪几条、供应商何时补齐，全部可查 |

> 复验口径：**上次判退项逐条闭环才算过**；供应商只改了一半仍判退回，理由直接引用上次未闭环项，不重新组织语言。

---

## 13. 验收指标

| 指标 | 口径 | 目标 |
|---|---|---|
| 关键问题检出率 | 超期/缺项/单位错/豁免无证据/结论矛盾五类，人工复核一致 | ≥ 95% |
| 有效期判定正确率 | RoHS／卤素／REACH 三类都按 1 年判，超期必判退回，无漏判（漏一份即不合格） | 100% |
| 误判退率 | 本可放行的报告被判退 | ≤ 5% |
| 建议动作一致率 | `suggested_action` 与工程师最终动作一致（含细分） | ≥ 85% |
| 依据可追溯率 | 每条理由都能指到页码或条款 | 100% |
| 缺证清单可用率 | 供应商照 `missing_evidence` 补齐后一次过 | ≥ 80% |
| 意见文案可直接发送率 | 无需工程师重写 | ≥ 90% |
| 二维码识别与备注率 | 有码的解出并记录页码；无码／下载不了的，全部备注"机构原始报告无法获取" | 100%（备注必须写全，不是"可选"） |
| 官方件取回率 | 有二维码且官网可访问时，实际取回官方件的比例（效率指标，不作硬门槛） | ≥ 80% |
| 真伪判定正确率 | `authentic`/`suspect`/`fake`/`unverifiable` 与人工核验一致 | ≥ 98% |
| 比对一致性（取到件时） | 10 个比对字段逐项有结论，含哈希与页数；**不一致必须判 suspect/fake，不得放过** | 100% |
| 自动批误批率 | 自动批后被回滚或人工改判的比例 | **0**（发现即停批整改） |
| 自动批覆盖率 | 零偏差报告实际自动批比例（效率指标） | ≥ 60% |
| 最严限值筛选正确率 | 多管控范围物质取最严值先筛，无错取 | 100% |
| **ND 判定正确率** | 报 ND / `Negative` / `<MDL` / `<LOQ` 的项，结论=符合、含量列=`ND`，无"—／待定"残留 | **100%** |
| **ND 例外正确率** | 仅 `MDL≥限值`（undeterminable）与 `LOQ>限值`（按上限判超限）两种改判，无多判 | **100%** |
| **单位换算合规率** | 跨量纲必须有桥接参数与来源；不出现固定系数；留痕五要素齐 | **100%** |
| **误报收敛率** | L0 行 0 条进提示/意见；同根因合并；L2 ≤ 3 条/份；禁止句式 0 命中 | **100%** |

---

## 14. 使用建议

1. **先跑 6 份基线报告**（含 A18 的 SHAEC25033592207，见供应商版 §16.3），人工比对建议动作是否一致，再放开批量。
2. **批量放开顺序**：先只对"同机构 + 同料号类"的小批跑（10 单以内），误批率为 0 再放大；有任一次误批，先查准入规则再继续。
3. **判退理由库要沉淀**：每次人工改写意见，回填到 §5.1 表格，越用越准。
4. **不要用本模板替代规范判断**：4.1 条款解释权与管控范围归属由体系工程师确认，模型只做比对与打标。
5. **敏感判断留痕**：让步接收、疑似篡改、客户特批、管控范围改判这四类，一律人工确认并记录依据。
6. **二维码核验怎么用**：它是"加分项"不是"门票"。有码就扫、能下就下、下到就逐字段比；没码、官网不通、要验证码，就在备注写"机构原始报告无法获取"，照常往下审。**不要为了走完这一关去要求供应商补报告**——那是另一次判退才该做的事。
7. **取到件之后没有灰度**：只要官方件到手，编号、日期、机构、样品、数值、结论、签字人必须一一对得上；对不上就是不可用，不按"轻微差异"处理。
8. **未验真单要能被看见**：批量审批页和月报里都应有"本批未验真 N 件"，避免长期无人补核。
9. **有效期是准入线，不是审核意见**：供应商端已经卡住了过期报告的上传；审核端看到的过期件只有三种来路——存量老单、上传校验被绕过、系统时间异常。遇到先查来路，不要顺手放过。
10. **ND 不要当问题**：一份报告里 ND 越多越"干净"，不是越可疑。审核意见里出现"某项为 ND，请确认…"，基本等于自曝没看懂报告——删掉。真正该留的提示只有：超限、禁用检出、MDL ≥ 限值、关键项未检测、范围/豁免待核、过期。

---

## 15. 版本变更记录（只增不改，旧版保留）

| 版本 | 日期 | 关键变更 |
|---|---|---|
| V1.0 | 2026-11-26 | 首版：六关审核 + 建议动作 + 意见文案 |
| V1.1 | 2026-11-26 | 二维码验真、双份比对 |
| V1.2 | 2026-11-26 | 二维码改非强制（尽力而为）+ 一键 AI 批量审批 |
| V1.3 | 2026-11-26 | 有效期三类统一 1 年（与供应商版 V1.4 对齐） |
| **V1.4** | **2026-12-02** | ①**ND / Negative 即符合**（§5.7.1，不改判待定）；②**单位换算内嵌**（§5.7.2）；③**误报收敛 L0–L3**（§5.7.3）；④新增例 5（A18 条件条款 + 大量 ND）；⑤硬规则 35 → 42 条、自检 27 → 31 条、验收 +4 条 |

> 审核端的特有风险：误报在供应商端只是"多写一句话"，在审核端会变成**一条退回理由**。V1.4 把 ND 类提示划进 L0 静默，并把"请核实是否满足要求"列进禁止句式——目的是让审核意见里每一条都值得供应商动手。