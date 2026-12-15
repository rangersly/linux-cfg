# KiCad 文件格式与 kicad-cli 速查

面向"读懂并分析别人给的 KiCad 工程"这一场景。目标是让你在不打开 KiCad GUI 的情况下，
准确拿到元件、网络、布局和布线数据。

---

## 1. 文件家族

| 文件 | 作用 | 是否可直接分析 |
|---|---|---|
| `.kicad_pro` | 工程配置（规则、网络类、DRC 设置） | 部分：层叠/铜厚/规则 |
| `.kicad_sch` | 原理图（单页） | 元件属性可读，**网络关系不可靠** |
| `.kicad_pcb` | PCB（布局 + 布线） | 全部可读，几何量测的主力 |
| `.kicad_prl` | 本地显示设置 | 忽略 |
| `.kicad_wks` | 图框模板 | 忽略 |
| `*-backups/` | 自动备份 | 判断文件新旧时注意 |

**判断工程是否正被打开**：目录下若有 `~<name>.kicad_pcb.lck` 之类的 `.lck` 文件，
说明 KiCad 正在编辑，此时导出的 BOM/Gerber 可能是旧的。

---

## 2. S 表达式通用语法

所有 KiCad 6+ 文件都是同一种语法：

```
(kicad_pcb
  (version 20240108)
  (generator "pcbnew")
  (footprint "Lib:Name"
    (at 100 50 90)
    (property "Reference" "R1")
  )
)
```

要点：

- 节点 = `(key value1 value2 ...)`，key 之后可以跟字符串、数字或子节点。
- 字符串用双引号，内部转义只有 `\"` 和 `\\`。
- 裸符号（无引号）是枚举值，如 `signal`、`thru_hole`、`F.Cu`。
- 注释极少；KiCad 不写 `;` 注释。
- 文件是 UTF-8，可能带 BOM。

**解析建议**：写一个通用 tokenizer（见 `scripts/kicad_sexpr.py`），
不要用正则去抓具体字段——嵌套层级一深就错。

---

## 3. `.kicad_sch` 结构

### 3.1 顶层

```
(kicad_sch
  (version 20231120)
  (generator "eeschema")
  (uuid "...")
  (paper "A4")
  (lib_symbols ...)          ; 内嵌的符号库定义
  (symbol (lib_id "Device:R") ...)   ; 元件实例
  (wire (pts (xy 10 20) (xy 15 20)))
  (label "VCC" (at 15 20 0))
  (global_label "GND" ...)
  (hierarchical_label "TX" ...)
  (junction (at 15 20))
  (sheet (property "Sheetname" "Power") (property "Sheetfile" "Power.kicad_sch"))
  (sheet_instances ...)
)
```

### 3.2 元件实例

```
(symbol
  (lib_id "Device:R")
  (at 120.65 73.66 0)
  (unit 1)
  (in_bom yes) (on_board yes) (dnp no)
  (uuid "...")
  (property "Reference" "R29" (at ...) (effects ...))
  (property "Value" "200K" ...)
  (property "Footprint" "Resistor_SMD:R_0402_1005Metric" ...)
  (property "Datasheet" "~" ...)
  (pin "1" (uuid "..."))
  (pin "2" (uuid "..."))
  (instances (project "xxx" (path "/uuid" (reference "R29") (unit 1))))
)
```

- `lib_id` 是 `库:符号`，不含封装信息。
- 位号在 `property "Reference"`，**不是** `pin` 里。
- `dnp yes` 表示"不贴装"，分析 BOM 时要排除。
- `in_bom no` / `on_board no` 表示不参与生产。
- 电源符号的位号以 `#` 开头（`#PWR01`），不是实体元件，统计时要过滤。

### 3.3 为什么不能手工推导网络

`.kicad_sch` 里**没有网络名和网络表**。网络关系由 KiCad 内部算法根据以下信息推导：

1. `wire` 线段的端点坐标是否重合（含 0.0001mm 级浮点容差）
2. 线段是否经过 `junction`（交叉点是否连通）
3. `label` / `global_label` / `hierarchical_label` 的坐标是否落在某条 wire 上
4. 同名 `label` 在同一页内短接；`global_label` 跨页短接
5. 层次页的 `hierarchical_label` 与父页 `sheet` 引脚映射
6. 电源符号（`#PWR`）按符号名隐式全局相连
7. bus（总线）展开
8. 多 unit 器件、多 part 器件的引脚分配

**结论：不要自己实现。** 用 `kicad-cli sch export netlist`，一行命令拿到权威网表。

---

## 4. `.kicad_pcb` 结构

### 4.1 顶层

```
(kicad_pcb
  (version 20240108)
  (generator "pcbnew")
  (general (thickness 1.6))
  (paper "A4")
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (32 "B.Adhes" user ...)
    ...
  )
  (setup
    (pad_to_mask_clearance 0)
    (stackup
      (layer "F.SilkS" (type "Top Silk Screen"))
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 1.51))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (footprint "..." ...)
  (segment (start 1 2) (end 3 4) (width 0.25) (layer "F.Cu") (net 1))
  (via (at 10 20) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))
  (zone (net 2) (net_name "GND") (layer "F.Cu") ... (fill yes ...))
  (gr_line (start 0 0) (end 100 0) (layer "Edge.Cuts") (width 0.05))
)
```

### 4.2 封装与焊盘

```
(footprint "Package_QFP:LQFP-48_7x7mm_P0.5mm"
  (layer "F.Cu")
  (at 190.75 83.75 180)          ; 封装原点 + 旋转角
  (property "Reference" "U2")
  (property "Value" "CH32V307")
  (pad "1" smd roundrect
    (at 4.1625 2.75 180)          ; 相对封装原点的坐标
    (size 1.475 0.3)              ; 焊盘尺寸
    (layers "F.Cu" "F.Paste" "F.Mask")
    (net 5 "Net-(U2-VBAT)")
  )
)
```

**焊盘绝对坐标必须做变换**，这是最容易出错的地方：

```
X = fx + px·cosθ + py·sinθ
Y = fy - px·sinθ + py·cosθ
```

其中 `(fx, fy)` 是封装 `at`，`(px, py)` 是焊盘 `at`，`θ` 是封装旋转角（度）。

原因：KiCad 的 y 轴向下，旋转角按**视觉顺时针**为正，所以是 `+sin` / `-sin` 这个组合。
验证方法：取一个 `rot=0` 的封装，变换后应满足 `X = fx + px`、`Y = fy + py`。

**焊盘所在层**决定它是否与某层走线冲突：

- `(layers "*.Cu" "*.Mask")` → 通孔焊盘，贯穿所有铜层
- `(layers "F.Cu" "F.Paste" "F.Mask")` → 仅顶层
- `(layers "B.Cu" ...)` → 仅底层

忽略这一点会把 B.Cu 走线误判成"撞上 F.Cu 的 SMD 焊盘"。

**旧版兼容**：KiCad 5 的封装节点叫 `module`（不是 `footprint`），内部结构基本相同；
KiCad 5/6 的位号/值写在 `(fp_text reference "U1")` / `(fp_text value ...)`，
KiCad 7+ 改用 `(property "Reference" "U1")`。两种都要能读到。

### 4.3 走线 / 过孔 / 铺铜

| 元素 | 关键字段 | 说明 |
|---|---|---|
| `segment` | `start` `end` `width` `layer` `net` | 直线走线 |
| `arc` | `start` `mid` `end` `width` `layer` `net` | 圆弧走线（KiCad 7+） |
| `via` | `at` `size` `drill` `layers` `net` | 过孔，`layers` 通常是 `F.Cu B.Cu` |
| `zone` | `net` `layer`/`layers` `fill yes` | 铺铜，`layers` 为多值表示双面 |

注意：

- **网络有三种写法，必须全部兼容**（KiCad 9+ 的 PCB 格式）：
  - 顶层 `(net 0 "")`、`(net 1 "-VAA")` 是**编号 → 名称表**
  - 走线/过孔只写编号：`(segment ... (net 1))`、`(via ... (net 1))`
  - 焊盘带编号 + 名称：`(pad ... (net 40 "+12V"))`
  - 铺铜只有编号，名称在单独字段：`(zone (net 34) (net_name "Net-(Q201-E)") ...)`
  - 旧版（KiCad 6/7）直接写名称：`(net "GND")`
  - 处理方式：先建编号→名称表；`(net x)` 若只有数字就查表，若同时带名称就取名称
- `zone` 的填充结果在文件里以 `(filled_polygon ...)` 记录，体积很大，分析时跳过。
- 一条铺铜可能同时覆盖 `F.Cu` 和 `B.Cu`（`(layers "F.Cu" "B.Cu")`）。
- 带 `(keepout ...)` 的 `zone` 是**禁布区**，不是铺铜；老文件常同时写 `(net 0) (net_name "")`，别把它算进铺铜统计。

### 4.4 Edge.Cuts 与铣槽

板框和内部铣槽**都在 `Edge.Cuts` 层**，没有区别标记：

- 外框：闭合轮廓，包围盒最大
- 内部铣槽/隔离槽：闭合轮廓，完全落在外框内部

判断方法：**不能**只看"图元包围盒在板框内"——非矩形板（收窄的板腰、圆角、异形边）
会被误判成槽。正确做法：

1. 把所有 Edge.Cuts 图元按**端点重合**（容差约 0.05mm）聚合成闭合轮廓
2. 看包围盒包含关系：被另一条轮廓严格包住的是内部铣槽；没被包住的都是外框
   （支持拼板/多外框；不能只判断"包围盒是否等于整板"，否则拼板会把每个外框都误报成槽）
3. 其余按内轮廓输出

一条槽通常由多段 `gr_line` + `gr_arc` 拼成，聚合后输出，否则会有几十条零碎线段。

圆弧两代格式不同，按端点连通时必须分别处理：

- KiCad 6+：`(gr_arc (start 起点) (mid 中点) (end 终点))`，start/mid/end 都在弧上
- KiCad 5：`(gr_arc (start 圆心) (end 弧起点) (angle 扫角))`，另一个端点是 `end` 绕 `start` 旋转 `angle`；
  **圆心不是弧上端点**，误当成端点会把整条外框拆成十几段并全部误报成铣槽
- `gr_circle`：`center` 是圆心、`end` 是圆上一点，包围盒要按半径向四向展开

### 4.5 丝印

- 板级文字：`(gr_text "PE" (at x y 180) (layer "F.SilkS"))`
- 封装内文字有两代写法：
  - KiCad 8+ 的位号/值：`(property "Reference" "R1" (at x y) (layer "F.SilkS") ...)`、
    `(property "Value" "10k" ...)`
  - KiCad 5/6 及用户文字：`(fp_text reference/value/user "..." (at x y) (layer "F.SilkS"))`
  - 较新版本仍可能有 `(fp_text user "${REFERENCE}" ...)`

`at` 的第三个参数就是旋转角。`180` / `270` 意味着装壳后可能倒读。

封装内文字的 `at` 是**相对封装原点**的，必须按 4.2 的变换公式换算到板坐标；
文字旋转角是**绝对角**，不要再叠加封装旋转角。另外：

- 占位符：`${REFERENCE}` / `${VALUE}`（KiCad 6+）、`%R` / `%V`（老库）要展开成实际位号/值
- 隐藏文字：KiCad 6 及更早写裸原子 `hide`，KiCad 8+ 写 `(hide yes)`，判断丝印时应跳过
- 现代板子的可见位号绝大多数在 `property` 里，只查 `fp_text` 会得到"未找到丝印文字"的假结论

---

## 5. kicad-cli 速查

`kicad-cli` 是 KiCad 7+ 自带的命令行工具，不需要 GUI。

### 5.1 原理图

```bash
# 导出网表（分析网络的首选，格式：kicadsexpr / kicadxml / pads / allegro / orcadpcb2 / spice）
kicad-cli sch export netlist -o out.net --format kicadsexpr project.kicad_sch

# 导出 PDF（分层、可搜索）
kicad-cli sch export pdf -o out.pdf project.kicad_sch

# 导出 SVG
kicad-cli sch export svg -o outdir project.kicad_sch

# 导出 BOM（CSV）
kicad-cli sch export bom -o bom.csv project.kicad_sch

# 电气规则检查
kicad-cli sch erc -o erc.rpt project.kicad_sch
```

### 5.2 PCB

```bash
# 设计规则检查
kicad-cli pcb drc -o drc.rpt board.kicad_pcb

# 导出 SVG（--layers 可指定层，--mode-single 单文件）
kicad-cli pcb export svg -o top.svg --layers F.Cu,F.SilkS,F.Mask board.kicad_pcb

# 导出 Gerber
kicad-cli pcb export gerbers -o gerber/ board.kicad_pcb

# 导出钻孔
kicad-cli pcb export drill -o gerber/ board.kicad_pcb

# 导出坐标文件（贴片用）
kicad-cli pcb export pos -o pos.csv --format csv board.kicad_pcb
```

### 5.3 网表格式对比

| `--format` | 特点 |
|---|---|
| `kicadsexpr` | 默认，字段最全（含 footprint、datasheet、pintype），**推荐** |
| `kicadxml` | XML，便于其它工具消费 |
| `pads` / `allegro` / `orcadpcb2` | 传统纯文本网表，可复用现有解析器 |
| `spice` | 仿真网表，不含封装信息 |

`kicadsexpr` 网表结构：

```
(export (version "E")
  (components
    (comp (ref "C1") (value "100nF") (footprint "Capacitor_SMD:C_0402_1005Metric") ...)
  )
  (nets
    (net (code "1") (name "GND")
      (node (ref "C1") (pin "2") (pintype "passive"))
    )
  )
)
```

未连接引脚的网络名以 `unconnected-` 开头，或网络名为空，应归入 NC。

---

## 6. 版本差异

| 版本 | 变化 | 影响 |
|---|---|---|
| KiCad 5 | PCB 用 `(module ...)`；`gr_arc (start 圆心) (end 起点) (angle)`；`fp_text user %R`；keepout zone | 需兼容 `module`、旧圆弧与占位符 |
| KiCad 6 | 全面改为 S 表达式；`(footprint ...)`；`gr_arc (start/mid/end)`；`${REFERENCE}` | 基础格式 |
| KiCad 7 | 圆弧走线 `arc`；`dnp` 字段 | 走线统计要算 arc |
| KiCad 8 | `(property ...)` 完全取代 `fp_text reference` | 旧正则失效 |
| KiCad 9/10 | 字段顺序调整，新增 `(embedded_fonts)` 等 | 按 key 查找，不要依赖顺序 |

**通用原则**：按 key 递归查找，永远不要假设子节点的顺序或数量。

---

## 7. 常见坑

1. **`.kicad_sch` 没有网络名** —— 必须用 `kicad-cli sch export netlist`。
2. **焊盘坐标是相对的** —— 忘做旋转平移变换会得出完全错误的位置结论。
3. **变换公式的符号** —— `X = fx + px·cos + py·sin`，`Y = fy − px·sin + py·cos`，写反一个符号全盘皆错。
4. **SMD 焊盘不是贯穿的** —— 不区分层会把不同层的东西判成"短路"。
5. **焊盘半径不能用长边** —— LQFP 焊盘 1.475×0.3，按长边算半径会得出"相邻引脚重叠"。
6. **缺库导致 ERC 误报** —— 本机没装 `Connector_*`、`Maple_*` 等库时，ERC 会报几百条"符号未找到"，
   这些不是设计错误，要先过滤。
7. **`.lck` 文件** —— 工程正被打开，导出的 BOM/Gerber 可能是旧版本。
8. **Gerber/BOM 不随 PCB 自动更新** —— 必须比对文件时间戳和实际值。
9. **丝印旋转** —— DRC 不管丝印方向，需要显式检查 180°/270°。
10. **多页原理图** —— 元件分散在多个 `.kicad_sch` 文件里，`Sheetfile` 指向子页，要递归读取。
11. **KiCad 9+ 走线/过孔只写网络编号** —— `(net 1)` 必须查顶层 `(net 1 "名称")` 表，
    不查表会把网络名显示成数字、GND 缝合过孔统计成 0。
12. **铺铜的网络名在 `net_name` 字段** —— `(zone (net 34) (net_name "GND"))`，只读 `net` 会得到编号。
13. **非矩形板边不是槽** —— 收窄的板腰/异形边会被"包围盒在板框内"误判；必须按端点连通聚合轮廓，
    再按包围盒包含关系区分外框与内轮廓（拼板可能有多个外框）。
14. **IC 位号不一定是 `U`** —— 老设计常用 `IC1`、`IC2`，去耦检查等按类别的逻辑要同时兼容。
15. **KiCad 5 圆弧的 start 是圆心** —— `(gr_arc (start 圆心) (end 弧起点) (angle 扫角))`，
    另一端点要旋转算出；把 start 当端点会把外框拆成十几段并误报成铣槽。
16. **zone 不一定是铺铜** —— 带 `(keepout ...)` 的是禁布区，老文件网络写 `(net 0) (net_name "")`。
17. **封装文字坐标也是相对的** —— `property`/`fp_text` 的 `at` 都相对封装原点，旋转角却是绝对角；
    `%R`/`%V`/`${REFERENCE}`/`${VALUE}` 要展开，`hide` 要跳过。
18. **现代位号在 `property` 里** —— KiCad 8+ 的 `Reference`/`Value` 是
    `(property "Reference" "R1" ...)`；丝印检查只读 `fp_text` 会漏掉全部位号。
19. **去耦检查不能只看"接地电容"** —— 晶振/其他电源轨的电容也有 GND 焊盘；
    候选电容必须自身有焊盘接在该电源网络上，否则会把无关电容当最近去耦电容。

---

## 8. 分析脚本模型与边界

`kicad_to_summary.py` 的几何结论是**近似值**，使用时要知道边界：

- **间距 `--pcb clearance`**：
  - 只统计走线、过孔、焊盘，**不含铺铜 zone 区域、板边、钻孔**；
  - 焊盘按圆角长条（stadium）近似，长方形焊盘四角略有误差；自定义焊盘按外接尺寸近似；
  - 圆弧走线按折线细分（每段 ≤ 22.5°）；不同层仅通过通孔焊盘/过孔比较；
  - 盲埋孔未按层区间精确裁剪。
- **去耦 `--pcb decap`**：焊盘中心到最近同轨电容焊盘的直线距离，>5mm 只是经验阈值；
  不计算电源平面/过孔回路电感，也不检查电容容值。
- **丝印 `--pcb silk`**：只检查可见文字旋转 180°/270°（容差 0.5°），
  **不检查**丝印压焊盘、压板边、线宽等可制造性项。
- **资料审计 `--audit`**：比对 BOM 的值/封装与时间戳、Gerber 文件时间戳；
  不校验 Gerber 内容/层完整性，BOM 只按相同位号比对，不展开 `C1-C5` 之类范围。
- **圆弧走线长度**：按三点圆弧真实弧长；退化共线时退回弦长。
- **多外框/拼板**：可能输出多条"外框"，板框尺寸是整体并集包围盒。
