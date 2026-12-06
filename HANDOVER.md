# HANDOVER.md — 2026-12-06 转向交接与直接改造清单

本文档面向执行本仓库重构的会话（如 `claudeduet`）。方向判断与模块级去留已由上游统筹敲定，旧主线代码已在提交 `39234f2` 打标签 `archive/datasheet-partspec-2026-11` 完整留底。**请直接按本文档执行旧包袱清理、核心模块重组、嘉立创下单前与可测性检查落地，并把 CI 全套门禁修绿，不要重新发散讨论方向，更不要把旧模块换皮保留。**

---

## 1. 现有仓库诊断（截至 `39234f2`）

1. **旧主线跑偏且流程过重**：
   - 前 90+ 个提交围着「数据表 PDF → 28 条抽取规则 → 模型自写 28 款 gold 刷分 → 自生成双排/QFN 封装」打转；但前沿模型读引脚表已很成熟，且嘉立创 SMT 贴片用的是立创商城自己的封装库，从数据表手搓封装生成器不在主线上。
   - PR #8（`39234f2`）在无真实板子驱动下一次性塞入约 3300 行 `project` / `project_reports` / `batch` / `review` / `decisions` 代码，不仅与真实嘉立创打板痛点脱节，还引入了把「删掉或放宽电容约束」误报为「已修复故障」的 `--baseline` 缺陷，且当前 `main` 上的 `ruff` 与 `mypy` 检查处于挂红状态。
2. **真正值得留下的精干资产（约 900 行）**：
   - `kicad/cli.py` + `sexpr/`：安全有界的 `kicad-cli` 调用器与 S-expr 解析/写出；
   - `netlist.py` + `circuit.py` + `findings.py`：不启动 KiCad 直接解析 KiCad XML 网表（保留物理引脚号、封装名、`DNP` 未贴装标记、精确解析 `4k7`/`22uF`），并按物理引脚做确定性电路意图检查（连通/隔离、多输出驱动冲突、计入容差下限与 DNP 的去耦电容总量、元件耐压）；
   - `verify/quotes.py` + `documents.py`（去 HTML 外壳后）：`pdftotext -layout` 页码文本核验（`check_quotes` 证明某条芯片参数引文确实原样印在手册第 N 页，SHA-256 防换文件）与多页图纸截图定位。

---

## 2. 逐模块去留与清理清单（直接按此裁剪）

| 路径 | 裁定 | 具体动作 |
|---|---|---|
| `evals/`、`.audit/`、`scripts/loop.sh`、`scripts/audit.py`、`scripts/audit.sh`、`scripts/fetch_datasheets.py`、`scripts/prompts/` | **删除** | 整套规则刷分与无人值守审计循环彻底删除（历史永久保留在 `archive/datasheet-partspec-2026-11` 标签）。 |
| `spec/rules.json`、`spec/ISSUES.md`、`src/kicad_partspec/scoring.py` | **删除** | 删除 28 条抽取规则登记表与评分器。 |
| `tests/test_rules.py`、`tests/test_gold.py`、`tests/test_scoring.py`、`tests/test_audit.py`、`tests/test_skill_*.py` | **删除** | 删除旧抽取规则测试与措辞守卫测试。 |
| `src/kicad_partspec/gen/`、`src/kicad_partspec/verify/footprint_checks.py`、`src/kicad_partspec/verify/symbol_checks.py`、`tests/test_footprint.py`、`tests/test_symbol.py` | **删除** | 移除自造封装/符号生成器及其专属检查单测（嘉立创路线直接使用立创/KiCad 现成库并用 `kicad-cli` + 网表/BOM/CPL 检查）。 |
| `src/kicad_partspec/project.py`、`project_reports.py`、`workflow.py`、`review.py`、`decisions.py`、`tests/test_project_units.py` | **删除** | 砍掉 PR #8 臆造的大包揽 HTML 报告、批量调度与逐字段人工复核哈希锁。 |
| `src/kicad_partspec/kicad/cli.py`、`verify/kicad_checks.py`、`sexpr/` | **保留并扩展** | 保留安全 `kicad-cli` 调用封装；除库加载外，补齐对真实工程的 `kicad-cli sch erc --format json` 与 `kicad-cli pcb drc --format json` 结构化调用封装（未安装 `kicad-cli` 时显式返回 `not_run`，绝不伪造 `pass`）。 |
| `src/kicad_partspec/netlist.py`、`circuit.py`、`findings.py`、`artifacts.py`、`config.py` | **保留并减耦** | 将芯片引脚定义从沉重的旧 `PartSpec` 全量封装结构中解耦：允许用极简引脚表（`mpn` + `lcsc` 可选 + `pins: [{number, name, electrical_type, source?}]`）绑定网表元件，继续支持物理引脚连通/输出冲突/电容下限/耐压检查。 |
| `src/kicad_partspec/verify/quotes.py`、`documents.py` | **保留精简版** | 去掉 `_gallery` HTML 生成花哨外壳；保留 PDF 页级索引、指定页/区域渲染 PNG（辅助读芯片手册引脚图与参考应用图）及通用的**原文引文按页校验（`quote-check`）**：任何带 `{page, quote}` 的关键参数都能对照 PDF 原页核实真伪。 |
| `skills/partspec/`、`research/`、`README.md`、`.claude-plugin/plugin.json` | **重写更新** | 删除旧 `reference.md`（28 条抽取规则长文）与旧 `project.md`；重写简洁的 `skills/partspec/SKILL.md` 与 `README.md`，对齐新 CLI / MCP 工具集。 |

---

## 3. 需要落地的三项核心薄能力（严控规模，直击嘉立创打板与现场实验）

### 3.1 KiCad → 嘉立创 SMT 下单前静态检查（`kicad-partspec jlc-check`）

不重造 Bouni `kicad-jlcpcb-tools` 或立创 API，而是对**导出或准备送嘉立创的 BOM CSV + CPL（坐标/旋转）CSV +（可选）KiCad XML 网表**做独立确定性核查，输出结构化 `Finding` 列表：
1. **贴片料号完整性**：所有非 DNP（需要贴装）的元件必须具备合法格式的立创编号（`C` + 数字，如 `C14663`），缺失或格式非法直接报 `FAIL`；顺带统计涉及的唯一 C 编号种数（嘉立创经济型 SMT 换料费敏感指标：基础库 vs 扩展库若 BOM 已提供列则原样汇总，未提供则标 `unknown`，不瞎猜）。
2. **网表 ↔ BOM ↔ CPL 三表一致性**：
   - 非 DNP 位号在 BOM 与 CPL 中必须一一对应（漏进 CPL 会导致漏贴，DNP 混进 CPL 会导致误贴）；
   - 封装字面尺寸防呆：若器件位号在阻容封装名中带有标准英制/公制尺寸码（如 `0402`/`0603`/`0805`/`1206`），检查 BOM 封装列与网表封装名是否冲突。
3. **高危极性/方向元件复核清单（客观提取，不替人拍板）**：
   - 自动识别二极管/LED、钽/电解电容、多引脚 IC、连接器等极性敏感元件在 CPL 中的旋转角度（`Rotation`）与层别（`Layer`），单独列为结构化 `polarity_review_items`，提醒下单前在嘉立创 DFM 预览图上重点核对第 1 脚/正负极朝向。

### 3.2 可测性与现场上电实验单检查（`kicad-partspec testability-check`）

针对「每打一次板尽量带回更多物理信息，让新手在现场靠万用表/仪器做实验而不是干瞪眼审图纸」：
1. **网表可测性检查**：输入 KiCad XML 网表（或已导入的电路 JSON）与一份简短的电源/关键信号声明（如声明电源轨 `["VBUS", "+5V", "+3V3", "GND"]` 及关键观测网络 `["SWDIO", "SWCLK", "UART_TX"]`）：
   - 检查 `GND` 及每条声明电源轨、关键信号网上是否存在测试点元件/焊盘（位号前缀 `TP`、封装含 `TestPoint` / `Pad` 或显式在配置中登记的可触达连接器引脚）；无测试点报 `WARN` 或 `FAIL`；
   - 检查声明需要测静态电流或隔离排错的电源支路是否串有跳线 / `0Ω` 电阻断开点（可选检查项）。
2. **生成结构化上电实验步骤单（纯确定性模板展开，不调模型）**：
   - 根据声明的电源树（输入轨 → 稳压器 → 下游轨及预期电压上下限），输出一份干净的 JSON/Markdown 现场测量表：
     - **Step 1（未上电断电档）**：各电源轨对 `GND` 电阻/通断档防短路检查项；
     - **Step 2（分级上电电压档）**：按电源拓扑从上游到下游逐测试点列出「测哪两个测试点、期望电压区间、实测值填空位」；
   - 现场实测后可直接写入下节的 `engineering-log.jsonl`。

### 3.3 纯文本工程状态记录（`engineering-log.jsonl`，与 `w23x0/cad` 完全同构）

在硬件工程目录下维护只追加 UTF-8 JSONL 文件（默认 `engineering-log.jsonl`），按 **1-based 行号**寻址，记录每块板从设计版本、嘉立创订单、每块实物板（含飞线/换料）到现场实测读数的客观事实，**严禁写入模型总结或学习评价**。提供 CLI 子命令（`kicad-partspec log add-decision | add-order | add-obs` 与 `kicad-partspec log verify`）：

- **通用必填字段**：`ts`（ISO-8601 时间）、`domain`（固定 `"pcb"` 或 `"cad"`）、`kind`（`"decision"` | `"order"` | `"observation"`）。
- **三类事件最小载荷（与 `w23x0/cad` 完全一致）**：
  1. `kind: "decision"`：
     - `commit`（git commit 哈希或 `"working-tree"`）
     - `artifacts`（如 `[{"path": "CampusCard.kicad_pcb", "sha256": "..."}]`）
     - `fact`（客观工程决策陈述，如 `"LDO 选用 XC6206P332MR (C5446)，输出端配 10uF 0603 X5R"`）
     - `basis`（`"spec"` | `"datasheet_quote"` | `"calculation"` | `"simulation"` | `"measurement"` | `"model_claim_only"`）
     - `origin`（可选：`"human_proposed"` | `"agent_proposed_human_approved"`）
     - `source_ref`（可选：关联的 Agent 对话指针 `{"tool": "...", "session_id": "...", "turns": "...", "excerpt_path": "..."}` 或手册页码引文）
  2. `kind: "order"`：
     - `vendor`（`"jlcpcb"`）
     - `process`（`"pcb_smt"` | `"pcb_bare"` | `"3dp_fdm"` | `"3dp_sla"` | `"cnc"`）
     - `decision_line`（指向本文件前面某条 `"decision"` 事件的 1-based 行号）
     - `order_ref`（订单标识/批次号）
     - `units`（回板后的实物板编号数组，如 `["revA-#1", "revA-#2"]`）
     - `params`（层数、板厚、铜厚、SMT 经济/标准型、BOM 快照路径与 C 编号列表等客观参数）
  3. `kind: "observation"`：
     - `target_line`（指向前面的 `"order"` 或 `"decision"` 事件 1-based 行号）
     - `unit`（具体哪块实物板，如 `"revA-#1"`）
     - `measured`（万用表/示波器/串口实测数据或物理现象，如 `{"resistance_3v3_gnd_ohm": 12400, "rail_3v3_v": 3.31, "ldo_temp_normal": true}`）
     - `rework`（可选：该块实物板做过的手工改动，如 `"飞线连接 U1.4 至 TP3，R5 改焊 4.7k"`）
     - `evidence`（可选：示波器截图、照片、串口日志或 sigrok 捕获文件的相对路径列表）

---

## 4. 验收标准（全部满足再提 PR）

1. 旧 `evals/`、`scoring.py`、`gen/`、`project*.py`、`review.py`、`decisions.py`、`workflow.py`、`spec/rules.json` 及旧抽取/措辞测试已干净移除。
2. 保留并精简后的 CLI 与 MCP 工具边界清晰：`circuit-import`、`circuit-check`、`jlc-check`、`testability-check`、`quote-check`（原页引文核验）、`prepare` / `read-pages`（PDF 读图辅助）、`erc-drc`（可选 `kicad-cli` 封装）、`log`（工程状态记录与核验）。
3. 提供一套干净真实的最小示例（`examples/`，包含模拟 KiCad XML 网表、BOM/CPL CSV、测试点声明与 `engineering-log.jsonl` 样例，全部单测覆盖）。
4. CI 全套门禁 100% 全绿（对应 `.github/workflows/validate.yml`，同步更新其中最后一步冒烟命令使其匹配新 CLI）：
   - `pytest`（Python 3.10+）通过
   - `ruff check src tests` 零告警
   - `ruff format --check src tests` 零差异
   - `mypy src` 零类型错误
   - `python -m build && twine check --strict dist/*` 及干净 venv 安装运行通过
