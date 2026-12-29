# 嘉立创 EDA 专业版 4.1.140 原生格式红线速查（真机实测定案）

> 以下全部条目均经本机 `JLCEDA Pro 4.1.140.8cc86230` 离线 `format validate`、headless `pcb_Drc.check()` 与真机渲染截图逐项实证。

## 1. 三套长度单位与坐标系（切勿混用！）

| 文档域 | 盘上单位 | 坐标系 | 关键说明 |
|---|---|---|---|
| `FOOTPRINT` / `PCB` 图元 | **`1 unit = 1 mil`** (`mm * 1000 / 25.4`) | **Y-up**（`+Y` 向上） | 即使 `CANVAS.unit` 写 `"mm"`，盘上仍为 `mil` |
| `.epcb2` `TRuleContext` 规则值 | **`1 unit = 1 mil`**（`unit: "mil"`） | — | **严禁再除以 10！**（经 15 mil vs 25 mil 真机 DRC 实证；旧文档“10 mil”注释已过时） |
| `SYMBOL` / `SCH_PAGE` | **画布单位**（`1 unit = 10 mil`） | **Y-up**（带 `yAxisDirection: "up"`） | 对齐 10 画布单位网格 |

## 2. 容器行流与文档结构红线

1. **纯 LF 换行**：`.esch2` / `.epcb2` / `.ecfg` 必须用 `\n`（禁止 CRLF）；除**文件最后一行**外每行尾加 `|`，末行多 `|` 会报 `DATA_NOT_JSON`。
2. **`MISSING_ID`**：除 `DOCHEAD` 无 `id` 外，**每一条原子行（含所有伴生 `ATTR`）都必须有文档内唯一 `id`**。
3. **`CANVAS` 禁令**：`DEVICE` / `CONFIG` / `SCH` 文档**绝不能**写 `CANVAS` 行。
4. **文档嵌入顺序**：主文档必须放在容器最后——`.esch2` 为 `SYMBOL → DEVICE → SCH_PAGE`；`.epcb2` 为 `FOOTPRINT → DEVICE → PCB`。
5. **未分组 `groupId` 类型**：原理图/符号用空串 `""`；PCB/封装用整数 `0`（非字符串 `"0"`）；PCB 伴生 `ATTR` 历史键名为大写 D 的 **`groupID`**。

## 3. 符号与封装图元致命坑

1. **`TSchPin` 写盘 `rotation`（真机截图终审）**：即引脚杆从连接点 `(x, y)` 指向本体的方向——LEFT=`0`、RIGHT=`180`、BOTTOM=`90`、TOP=`270`；**严禁再加 180°**（会令引脚背离本体断裂 10 单位）。
2. **多 `PART` 局部原点归零**：每个 `PART` 独立局部坐标系须归零到 `(0, 0)`，避免与 `SCH_PAGE` 的 `COMPONENT.x` 双重叠加错位；同一多部件器件各 `COMPONENT` 共用同一 `Designator` 与 `Unique ID`（如 `"gge01"`，与 PCB 侧对齐）。
3. **`TPcbPoly.path` 必须含 `"L"` 指令**：须写成 `[x0, y0, "L", x1, y1, ...]`（闭合时末位补 `(x0, y0)`）；缺 `"L"` 会导致丝印与 Courtyard 在真机中完全隐身、三角形扭曲为巨弧！
4. **SMD 焊盘与 Layer 7 分块钢网**：
   - SMD `hole` 写 `{"holeType":"ROUND","width":0,"height":0}`，`layerId: 1`，`plated: true`；
   - EPAD 设负 `topPasteExpansion = -max(w, h) / 2` 收缩自动锡膏至 0，同时在 **`layerId: 7`（`TOP_PASTE_MASK`）** 写 `FILL`，`path` 必须是嵌套二维数组 `[["R", min_x, max_y, w, h, 0, 0]]`（`(min_x, max_y)` 为左上角，`h` 向 `-y` 延伸）。
5. **散热过孔同网防误报**：`VIA` 无 `layerId` 字段；`netName` 必须与 EPAD `PAD_NET` 同网，否则真机 DRC 报同封装间距冲突。

## 4. 设计规则与 `REGION` 红线

1. **差分规则枚举拼写**：官方为 **`DIFFER_ENTAIL`**（非 `DIFFERENTIAL`）；读回字段为 **`differentailPairLenTolerMax`**（官方原样拼写，勿“修正”）。
2. **跨域归属**：`DIFFERENTIAL_PAIR` 属于 **SCH 域（写入 `.ecfg`）**，放 `.epcb2` 会报 `TYPE_NOT_IN_DOC`。
3. **`REGION.width > 0`**：`TPcbRegion.width` 必须严格 `> 0`（如 `2` mil），否则解码端静默丢弃整条禁布区且不报错；判别禁布区一律看 `regionType == "PROHIBIT"`。
4. **去重防 `DUPLICATE_ID`**：空名网络 `["NET", ""]` 必须存在；同网多条规则须对 `NET`（优先保留差分极性）与 `RULE_SELECTOR`（合并 `ruleKeyValue`）去重。

## 5. `lceda-pro.exe` CLI 调用契约（Windows）

- 必须用 Python `subprocess.run([exe, ...], capture_output=True, text=True, encoding="utf-8", check=False)`，路径统一正斜杠 `/`；
- `format validate` 必须同时检查顶层 `ok == true` 与嵌套 **`value.ok == true`**；
- `open --path` 必须传**绝对路径**（相对路径静默不就绪）；`invoke` 传 JS 用 `--code`；任何异常路径在 `finally` 中必须执行 `session close --session <id> --destroy`。
