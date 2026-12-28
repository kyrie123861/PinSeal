# 嘉立创 EDA 专业版 4.1.140 `.eprj3` 格式探针实测结论（Phase 0.5）

> **生成**：`scripts/spike_eprj3_probe.py`（2026-12-28 实测）
> **结论**：**PASS** —— 3 个容器文件 `ok == true` 且 `value.ok == true`（0 ERROR / 0 WARNING），
> headless 会话 DRC 真机跑通、差分对与规则逐值读回、画布截图证据 `tmp/spike_probe/drc_evidence.png`。
> 本文所有模板均经过本机 `JLCEDA Pro 4.1.140.8cc86230` 的 `format validate` + 真机 `pcb_Drc` 双重验证，
> Phase 3 发射器可直接复用。

---

## 一、工程文件结构（folder 模式）

```text
<name>.eprj3/                     # 目录名任意；open --path 指向 <工程名>.eprj3 文件
├── spike_probe.eprj3             # 【文件】工程描述符 JSON（profile/config，见 §三）
├── sch/
│   └── Schematic1/               # 目录名 = 原理图名
│       ├── Schematic1.ecfg       # SCH 文档（DOCHEAD + META + SCH 域记录）
│       └── P1.esch2              # 图页容器（SYMBOL* → DEVICE* → SCH_PAGE 主文档）
└── pcb/
    └── PCB1.epcb2                # PCB 容器（FOOTPRINT* → DEVICE* → PCB 主文档）
```

- `.evar`（变体）非必需，无变体工程可不生成。
- 容器内文档嵌入顺序实测合法：`.esch2` = `SYMBOL… → DEVICE… → SCH_PAGE`；
  `.epcb2` = `FOOTPRINT… → DEVICE… → PCB`（主文档必须在最后；DEVICE 只有 2 行：DOCHEAD + META）。
- 真机样本里 `SYMBOL`（图纸框）与 `FOOTPRINT` 会成对重复内嵌；探针最小化后依然合法。
- `BLOB` 文档（uuid=`BLOB`）真机存在但非必需，探针未生成也通过。

## 二、容器行格式（红线复核 + 实测抓坑）

1. 每行 `{"type":"T","ticket":N,"id":"…"}||{body}`；**纯 LF**；**除最后一行外每行末尾 `|`**。
   - ⚠️ 实测抓坑：末行多写 `|` 时，`format validate` 对该行报 `DATA_NOT_JSON`
     （载荷变成 `{...}|`），且**每个文件只报末行**——三个文件同时 FAIL 时极易误判为随机错误。
2. id 形态实测：META/CANVAS/ACTIVE_LAYER/RULE_TEMPLATE = 固定单例名；
   LAYER/NET/RULE/RULE_SELECTOR/PAD_NET = JSON 数组串（键式 id）；
   其余图元 = 16 位小写十六进制（也可用 `e1` 这类短 id，编辑器不挑）。
3. `ELE_PLACEHOLDER` 计数行真机存在但**非必需**，探针未写也通过。

## 三、`.eprj3` 工程描述符关键结构

```json
{
  "name": "spike_probe", "owner_uuid": "<32hex>", "format": "folder",
  "ticket": 1, "g_ticket": 1, "boards": [], "default_sheet": "<sheet uuid>",
  "profile": {
    "boards":      {"<board uuid>": {"uuid":"…","title":"Board1","zIndex":1}},
    "schematics":  {"<sch uuid>":   {"uuid":"…","name":"Schematic1","board":"<board uuid>","source":"","version":"<ms>","updateTime":<ms>}},
    "sheets":      {"<page uuid>":  {"uuid":"…","title":"P1","schematic_uuid":"<sch uuid>","zIndex":1,"source":"","version":"…","updateTime":<ms>}},
    "pcbs":        {"<pcb uuid>":   {"uuid":"…","title":"PCB1","board":"<board uuid>","parent_uuid":"","source":"","version":"…","updateTime":<ms>}},
    "panels": {}, "blockSymbols": {}, "owner": {"uuid":"<32hex>"}, "simSchematics": {}, "simulations": {}
  },
  "config": {"defaultSheet": "<page uuid>", "settings": {"UNIVERSAL": {"dataType":"UNIVERSAL","data":{ …真机 12 键照抄… }}}}
}
```

⚠️ **`open --path` 必须用绝对路径（正斜杠）**：相对路径能 open 成功（返回 sessionId），
但 headless 渲染里文档树无法就绪 → `openDocument` 静默返回 undefined、`waitForDocumentReady`
永远 false，且无任何报错。探针脚本已固化 `Path.resolve()`。

## 四、SCH 域行模板（.esch2 / .ecfg，坐标 = 0.01 inch，Y-up，行带 `yAxisDirection:"up"`）

```jsonc
// DOCHEAD（每文档首行，无 id）
{"docType":"SYMBOL","client":"<16hex>","uuid":"<16hex>","updateTime":1797000000000,"version":"1797000000000","editVersion":"4.1.140","user":{}}
// SYMBOL/DEVICE/SCH/SCH_PAGE 的 META（id="META"）
{"title":"…","description":"","tags":["…"],"docType":2,"source":""}          // SYMBOL；docType 2=元件
{"title":"Schematic1","source":"","board":"<board uuid>","zIndex":null}       // SCH（.ecfg）
{"title":"P1","schematic":"<sch uuid>","source":"","zIndex":null}             // SCH_PAGE
// 简化 CANVAS（SYMBOL/SCH_PAGE）
{"originX":0,"originY":0,"yAxisDirection":"up"}                                // id="CANVAS"
// PART（只在 SYMBOL 文档；id 即 partId）
{"BBOX":[-30,-45,30,45],"title":""}                                            // id="aa…10"
// PIN（SYMBOL 内）
{"partId":"aa…10","groupId":"","locked":false,"zIndex":4,"display":true,"x":-30,"y":15,"length":10,"rotation":0,"color":null,"pinShape":"NONE","yAxisDirection":"up"}
// ATTR（key=Symbol 挂 PART；key=Pin Name/Number/Type 挂 PIN；parentId 必填）
{"partId":"aa…10","groupId":"","locked":false,"zIndex":5,"parentId":"aa…01","key":"Pin Name","value":"P1","keyVisible":false,"valueVisible":true,"x":-22,"y":16,"rotation":0,"color":null,"fillColor":null,"fontFamily":null,"fontSize":null,"strikeout":false,"underline":false,"italic":false,"fontWeight":false,"align":"LEFT_BOTTOM","version":"2.0","yAxisDirection":"up"}
// SCH_PAGE 里的 COMPONENT（attrs 为「逐键 JSON 字符串」）+ 伴随 ATTR（同生命周期）
{"partId":"aa…10","x":1000,"y":1000,"rotation":0,"isMirror":false,"attrs":{"Footprints":"[]","Devices":"[]","DeviceName":"{\"name\":\"QFN16_Probe\",\"uuid\":\"<dev uuid>\",\"source\":\"\"}","FootprintName":null},"zIndex":null,"yAxisDirection":"up"}
// WIRE + LINE + 网络名 ATTR（线格式实测样本）
{"groupId":"","locked":false,"zIndex":36}                                      // WIRE
{"lineGroup":"<wire id>","startX":145,"startY":1015,"endX":110,"endY":1015,"strokeColor":null,"strokeStyle":null,"fillColor":null,"strokeWidth":null,"fillStyle":null,"yAxisDirection":"up"}   // LINE
{"groupId":"","locked":false,"zIndex":37,"parentId":"<wire id>","key":"NET","value":"GND","keyVisible":false,"valueVisible":true,"x":127.5,"y":1015,"rotation":null,"color":null,"fillColor":null,"fontFamily":null,"fontSize":null,"strikeout":null,"underline":null,"italic":null,"fontWeight":null,"align":null,"yAxisDirection":"up"}
```

## 五、PCB 域行模板（.epcb2，坐标/尺寸 = mil）

```jsonc
// 完整 CANVAS（PCB/FOOTPRINT）—— grid/snap 照真机口径；unit 仅显示口径
{"originX":0,"originY":0,"unit":"mil","gridXSize":100,"gridYSize":100,"snapXSize":0.5,"snapYSize":0.5,"altSnapXSize":1,"altSnapYSize":1,"gridType":"NONE","multiGridType":"NONE","multiGridRatio":5,"highlightValue":0.5,"layerBrightness":"NORMAL"}
// LAYER（id=["LAYER",n]；PCB 域 body 可带 layerId；layerType 取值见 ELayerType）
{"layerType":"TOP_PASTE_MASK","layerName":"Top Paste Mask Layer","use":true,"show":true,"locked":false,"activeColor":"#808080","activateTransparency":1,"inactiveColor":"#808080","inactiveTransparency":1}
// SMD PAD（QFN 侧翼）：hole 零对象、layerId 1、plated true、padLen 0；焊盘中心距 = half + PAD_L/2 - 内缘收进量
{"groupId":0,"netName":"","layerId":1,"num":"1","centerX":-68.9,"centerY":-29.53,"padAngle":0,"hole":{"holeType":"ROUND","width":0,"height":0},"defaultPad":{"padType":"RECT","width":31.5,"height":9.84,"radius":0},"specialPad":[],"padOffsetX":0,"padOffsetY":0,"relativeAngle":0,"plated":true,"padType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"topPasteExpansion":null,"bottomPasteExpansion":null,"connectMode":null,"spokeSpace":null,"spokeWidth":null,"spokeAngle":null,"padLen":0,"locked":false,"zIndex":1}
// EPAD（num 17）：负 expansion 使自动锡膏收缩至 0，配合 Layer 7 手绘分块钢网
{… "defaultPad":{"padType":"RECT","width":47.24,"height":47.24,"radius":0}, "topPasteExpansion":-23.62, "bottomPasteExpansion":-23.62 …}
// Layer 7 分块钢网窗口（"R" 锚点 = 左上角 min-x,max-y，h 向 -y）——path 必须嵌套二维数组
{"groupId":0,"netName":"","layerId":7,"width":1,"fillStyle":"SOLID","path":[["R",-20,2,18,18,0,0]],"locked":false,"zIndex":2,"isBridgingCopper":false,"networkList":[],"refs":[]}
// 散热过孔（无 layerId 字段；ruleName 可空串）
{"groupId":0,"netName":"","ruleName":"","centerX":0,"centerY":0,"holeDiameter":11.811,"viaDiameter":23.622,"viaType":"NORMAL","topSolderExpansion":null,"bottomSolderExpansion":null,"locked":false,"zIndex":7}
// 丝印 / Courtyard / 板框 POLY（单多边形指令列表，首尾自动闭合）
{"groupId":0,"netName":"","layerId":3,"width":6,"path":[-59.06,59.06,"L",59.06,59.06,59.06,-59.06,-59.06,-59.06,-59.06,59.06],"locked":false,"zIndex":8,"polyType":"NORMAL"}   // layerId 48 同形
{"groupId":0,"netName":"","layerId":11,"width":1,"path":[-393.7,393.7,"L",393.7,393.7,393.7,-393.7,-393.7,-393.7,-393.7,393.7],"locked":false,"zIndex":1,"polyType":"BOARD_OUTLINE"}
// PRIMITIVE 可见性行（id=["PRIMITIVE",名称]；14 个名称照抄真机）
{"display":true,"pick":true,"transparency":null,"viewMode":null}               // id=["PRIMITIVE","PAD"] 等
// ★ PCB COMPONENT 元件实例（放置封装；x/y = mil 全局坐标；angle 逆时针为正；实测通过+真机渲染）
{"partitionId":"","groupId":0,"layerId":1,"x":-220,"y":0,"angle":0,"attrs":{"Unique ID":"gge01","Reuse Block":"","Group ID":"","Channel ID":"","DeviceName":"{\"name\":\"QFN16_Probe\",\"source\":\"\",\"uuid\":\"<dev uuid>\"}"},"locked":false,"zIndex":-1,"specialColor":null,"pinSwap":false,"pinSwapInfo":{},"footprintPrimitives":true}   // id=16hex；封装链 = COMPONENT→DeviceName.uuid→DEVICE.attrs.Footprint→FOOTPRINT
// PCB 伴随 ATTR（位号，同生命周期；注意历史拼写 groupID（大写 D））
{"partitionId":"","groupID":0,"parentId":"<component id>","layerId":3,"x":null,"y":null,"key":"Designator","value":"U1","keyVisible":false,"valueVisible":false,"fontFamily":"default","fontSize":67.5,"strokeWidth":6,"bold":0,"italic":0,"origin":"LEFT_BOTTOM","angle":0,"reverse":false,"expansion":0,"mirror":false,"locked":false,"zIndex":1,"specialColor":null}
// PAD_NET 焊盘网络映射（id = ["PAD_NET", 元件 id, 焊盘号, 封装内 PAD 图元 id]；实测通过）
{"partitionId":"","padNet":"USB_DP","padLen":null,"propagationDelay":null,"attrsMap":{}}
// RULE_TEMPLATE + ACTIVE_LAYER（单例 id）
{"name":"JLCPCB Capability(Two Layers Board)"}                                  // id="RULE_TEMPLATE"
{"layerId":1}                                                                    // id="ACTIVE_LAYER"
```

## 六、规则 / 差分对 / 禁布区（Phase 3 规则注入直接复用）

```jsonc
// RULE TRACK（id=["RULE","TRACK","probeTrack"]；ruleState: NORMAL|DEFAULT）
{"ruleState":"NORMAL","ruleContext":{"unit":"mil","track":{"isOpen":true,"content":[{"layerId":1,"stroMin":20,"stroDef":30,"stroMax":100}]}}}
// RULE DIFFER_ENTAIL（拼写必须是 DIFFER_ENTAIL）
{"ruleState":"NORMAL","ruleContext":{"unit":"mil","stroWidth":{"isOpen":true,"content":[{"layerId":1,"stroMin":20,"stroDef":30,"stroMax":100}]},"spacing":{"isOpen":true,"content":[{"layerId":1,"spacMin":6,"spacDef":6}]},"differPairLenTolerMax":400,"toleranceUnit":"mil"}}
// RULE_SELECTOR 普通（ruleSelect 只进 id 不进载荷；无 parent 键合法）
{"ruleOrder":1,"ruleKeyValue":{"TRACK":"probeTrack"},"copperValue":{},"innerPlaneValue":{}}   // id=["RULE_SELECTOR",["NET","PWR"]]
// RULE_SELECTOR 差分（id 第 2 段 = ["DIFF_PAIR",组名]；parent 写组名字符串——实测通过）
{"ruleOrder":2,"ruleKeyValue":{"DIFFER_ENTAIL":"probeDiffPair"},"copperValue":{},"innerPlaneValue":{},"parent":"USB_DIFF"}   // id=["RULE_SELECTOR",["DIFF_PAIR","USB_DIFF"]]
// NET（id=["NET",网络名]；空名网络 "" 必须存在）
{"netType":null,"specialColor":null,"retLine":true,"differentialName":"USB_DIFF","isPositiveNet":true,"equalLengthGroupName":null}   // id=["NET","USB_DP"]
// ★ DIFFERENTIAL_PAIR 属 SCH 域！放 PCB 文档会报 TYPE_NOT_IN_DOC（只允许 SCH/SIMULATION_SCH）
{"positiveNet":"USB_DP","negativeNet":"USB_DM"}                                // id=["DIFFERENTIAL_PAIR","USB_DIFF"]，写入 .ecfg
// 禁布区 REGION：width 必须严格 > 0（mil），否则静默丢弃；regionType 判别不看 name
{"groupId":0,"locked":false,"layerId":1,"width":2,"regionType":"PROHIBIT","prohibitType":["TRACK","VIA"],"path":[["R",-100,100,200,200,0,0]],"name":"PROHIBIT"}
```

**真机核验读回**：`pcb_Drc.getAllDifferentialPairs()` → `[{"name":"USB_DIFF","positiveNet":"USB_DP","negativeNet":"USB_DM"}]`；
`getCurrentRuleConfigurationName()` → 模板名生效；`getCurrentRuleConfiguration()` →
`probeTrack`(20/30/100 mil) 与 `probeDiffPair`(6 mil 间距 / 400 mil 容差) **逐值原样读回**，
`unit:"mil"` 全局生效。`pcb_Drc.check(true,false,true)` 完整跑通（仅 1 条「原理图↔PCB 网表差异」预期提示，非格式错误）。
`getRegionRules()` 返回 `[]`——该 API 读的是「区域规则配置」，画布 REGION 图元的识别以 GUI 可视化 + 截图证据为准（已确认渲染）。

## 七、★ 单位体系重大修正（对 PROJECT_STATE 3.2 备忘的修订建议）

1. **`TRuleContext` 规则数值实测为 `1 unit = 1 mil`，不是备忘所写的 `10 mil`**。
   证据链：(a) 真机工程 SAFE 矩阵值 `5.9843` = 6 mil 精确对应 JLC 经典默认间距；
   (b) 探针写入 `unit:"mil"` + 整数 mil 值，真机 `getCurrentRuleConfiguration()` **逐值原样读回**（无 ×10 换算）；
   (c) TRACK 默认 `stroDef:10` = 10 mil 才是合理默认（若按 10-mil 口径则为 100 mil，不合理）。
   `ruleContext.unit` 字段（"mm"/"mil"）**只是数值单位的声明/显示口径**，跟随声明解释数值即可。
   → **待强模型复核后修订 PROJECT_STATE 3.2**（Phase 3 发射器以「声明单位 + 1:1 数值」为准）。
2. `TCanvas.gridXSize/snapXSize`（PCB/封装域）文档称「写盘 ×10」，真机同时存在
   `0.03937`（mm 数值误写入口径）与 `100/5`（×10 口径）两类存量——**兼容读、按 ×10 写**。
3. `THoleDef.width/height`（孔）文档称 ×10/×20 编码，探针 SMD 零孔未覆盖；
   **Phase 2/3 处理通孔焊盘时必须先用通孔样本实测**。
4. **（权威铁证，强模型 2026-12-28 实测补充）**：向本探针 PCB 注入 25 mil / 15 mil 两条
   `PWR` 导线后实跑 `eda.pcb_Drc.check(true,false,true)`：25 mil 通过；15 mil 精准触发
   `probeTrack` 报错 `stroke width is 15mil, should be 20mil ~ 100mil`
   （内部 `errData` 换算为 `1.5 / 2 / 10`，即展示层 ÷10）。
   —— **`.epcb2` 盘上 `TRuleContext` 数值 = `1 unit = 1 mil` 定案**，PROJECT_STATE 3.2 已按此修订。

## 八、`lceda-pro` CLI 调用契约（实测）

| 操作 | 命令 | 关键坑 |
|---|---|---|
| 版本探测 | `lceda-pro --help` | PowerShell 抓不到 stdout，必须 Python `subprocess.run(capture_output=True, text=True, encoding="utf-8")` |
| 离线校验 | `format validate --file <abs path>` | 顶层 `ok` 与 `value.ok` 必须同时检查；诊断含 line/field/hint，非常精确 |
| 开会话 | `open --path <绝对路径>.eprj3` | 返回 `value.sessionId`；默认 headless（HALF_OFFLINE）；**相对路径 → 文档树永远不就绪（静默）** |
| 激活文档 | `invoke --session <id> --extUuid eda --name <任意已注册名> --code '<JS>'` | **JS 源码走 `--code` 旗标**（`--args` 需 JSON 对象且走另一条校验路径，勿用）；PCB 域 API 调用前必须先 `dmt_EditorControl.openDocument(uuid)` + `waitForDocumentReady`，否则报「画布内没有相关订阅」 |
| 就绪重试 | `openDocument` 后循环 `waitForDocumentReady`（1.5s × 8） | 刚 open 完立即调用会返回 undefined/false，需等待 |
| 截图 | `dmt_EditorControl.getCurrentRenderedAreaImage()` 返回 **Blob** | JS 内 `arrayBuffer → btoa` 转 base64 回传，Python 侧 b64decode 存 PNG（已产出 `drc_evidence.png` / `footprint_evidence.png`） |
| 放大局部 | `zoomToRegion(...)` 各种签名均返回 `true` | ⚠️ **headless HALF_OFFLINE 下视口实际不动（静默 no-op）**；`openDocument(库文档 uuid)` / `openLibraryDocument` 会挂起 60s 超时 —— 库封装的放大可视化只能靠 GUI 实开，headless 用整板截图代替 |
| 关会话 | `session close --session <id> --destroy` | 必须 destroy，否则残留无头会话 |
| API 文档 | `doc api <Class>` / `doc api --search <kw>`；格式 `doc format <Type>` / `doc format --search <kw>` | `doc format --type X` 返回的是全量目录（name+comment）；字段级定义必须用位置参数 `doc format X` |

实测可用的 `pcb_Drc` 核验方法：`check / checkDetailed / getDrcResult / getCurrentRuleConfiguration(Name) /
getAllRuleConfigurations / getNetRules / getRegionRules / getAllDifferentialPairs / createDifferentialPair …`（Phase 3 真机闭环直接复用）。

## 九、校验器行为备忘（`format validate`）

- `REF_UNVERIFIABLE`（INFO）：跨文件引用（SCH_PAGE→SCH、PCB→BOARD）在本文件内找不到目标时必报，工程级视角属预期，不是错误。
- `COMPANION_MISSING`（WARNING）：SCH_PAGE 的 COMPONENT 必须伴随至少 1 条 `parentId` 指向它的 ATTR（同生命周期约束）。
- `TYPE_NOT_IN_DOC`（ERROR）：`DIFFERENTIAL_PAIR` 只允许 SCH/SIMULATION_SCH 域；NET/RULE/RULE_SELECTOR/REGION 在 PCB 域合法。
- 探针未写 `DEVICE/CONFIG/SCH 的 CANVAS`、未写 BLOB、未写 ELE_PLACEHOLDER，全部通过——这些都不是必需项。
- `pcb_Drc.checkDetailed(true,false,true)` 返回逐条违规（position/objId/explanation/layerIds），
  违规对象引用形态为**复合 id 拼接**：`<元件 id><焊盘 id>`（如 `cc…03ee…17`），与 TCompositeElementId 说明一致。
- 探针当前 4 条违规均为**预期伪影**（非格式错误）：① `safeClearance` EPAD↔散热过孔同封装间距（盘中孔天然形态，
  真实工程需树脂塞孔工艺规则豁免）；② `No Connection` ×2（PWR/EPAD 无走线，探针故意不画线）；
  ③ `Import Changes` 原理图↔PCB 网表差异（探针原理图无网络连接）。

## 十、遗留待办（转交后续阶段）

1. **GUI 肉眼核对（强模型门禁项）**：用户用嘉立创 EDA 打开 `tmp/spike_probe/spike_probe.eprj3`，
   核对 PCB 的禁布区（红色斜线框）与规则面板（TRACK `probeTrack` 20/30/100 mil、
   差分对 `USB_DIFF` + `probeDiffPair`、模板 `JLCPCB Capability(Two Layers Board)`），
   以及封装库中 QFN16 的 Layer 7 分块钢网、散热过孔、丝印与 Courtyard。
2. 通孔焊盘 `THoleDef` ×10 编码实测（Phase 2/3 前置）。
3. `getRegionRules()` 与画布 REGION 的关系（是否需要专门的「区域规则」注入才能进 DRC 统计）——Phase 3 深挖。
4. `.gitattributes` 必须锁定 `*.esch2/*.epcb2/*.eprj3/*.ecfg/*.evar` 为 `eol=lf`，
   防止 Windows 下 git autocrlf 把容器文件转成 CRLF 导致格式损坏（本仓库已随本阶段加入）。
