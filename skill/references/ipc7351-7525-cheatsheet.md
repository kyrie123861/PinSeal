# IPC-7351B 焊盘、IPC-7525 分块钢网与嘉立创盘中孔速查

## 1. IPC-7351B 焊脚延伸目标表（单位 mm）

默认公差参数：PCB 制造公差 $F = 0.10\text{ mm}$，贴片精度 $P = 0.05\text{ mm}$，圆整网格 `0.01 mm`（落盘 `.epcb2` 转 mil 保留 4 位小数）。

| 封装家族 | 密度等级 | Toe ($J_t$) | Heel ($J_h$) | Side ($J_s$) | Courtyard Excess |
|---|---|---:|---:|---:|---:|
| Gull-Wing (`LQFP`/`SOIC`/`HTSSOP`, pitch ≤ 0.625mm) | A (Most) | `0.55` | `0.45` | `0.01` | `0.50` |
| Gull-Wing (`LQFP`/`SOIC`/`HTSSOP`, pitch ≤ 0.625mm) | **B (Nominal, 默认)** | `0.35` | `0.35` | `-0.02` | `0.25` |
| Gull-Wing (`LQFP`/`SOIC`/`HTSSOP`, pitch ≤ 0.625mm) | C (Least) | `0.15` | `0.25` | `-0.04` | `0.10` |
| Gull-Wing (`LQFP`/`SOIC`, pitch > 0.625mm) | B (Nominal) | `0.35` | `0.35` | `0.03` | `0.25` |
| No-Lead (`QFN`/`DFN`/`WQFN`) | A (Most) | `0.40` | `0.00` | `-0.04` | `0.50` |
| No-Lead (`QFN`/`DFN`/`WQFN`) | **B (Nominal, 默认)** | `0.30` | `0.00` | `-0.04` | `0.25` |
| No-Lead (`QFN`/`DFN`/`WQFN`) | C (Least) | `0.20` | `0.00` | `-0.04` | `0.10` |

## 2. RSS 统计公差方程（单轴）

- 外跨公差：$C_L = L_{\max} - L_{\min}$
- 内侧跨距：$S_{\max} = L_{\max} - 2 \cdot \text{lead\_length}_{\min}$，$S_{\min} = L_{\min} - 2 \cdot \text{lead\_length}_{\max}$，$C_S = S_{\max} - S_{\min}$
- 引脚宽公差：$C_W = W_{\max} - W_{\min}$
- 核心输出：
  $$Z_{\max} = L_{\min} + 2 J_t + \sqrt{C_L^2 + F^2 + P^2}$$
  $$G_{\min} = S_{\max} - 2 J_h - \sqrt{C_S^2 + F^2 + P^2}$$
  $$X_{\max} = W_{\min} + 2 J_s + \sqrt{C_W^2 + F^2 + P^2}$$
  $$\text{pad\_len} = \frac{Z_{\max} - G_{\min}}{2}, \quad \text{pad\_center\_span} = \frac{Z_{\max} + G_{\min}}{2}, \quad \text{pad\_gap} = e - X_{\max}$$

### 工艺安全闸门（V4 / V5）
- **JEDEC 逆时针（CCW）脚序**：Y-up 坐标系下 Pin 1 位于左侧最上方（左自上而下 → 底自左向右 → 右自下而上 → 顶自右向左）。
- **阻焊桥间隙**：`pad_gap < 0.10 mm` → **L1 `ERROR` 硬熔断**；`0.10 <= pad_gap <= 0.15 mm` → L3 `WARNING`。
- **EPAD 间隙**：EPAD 与外围焊盘边到边间隙 `< 0.20 mm` → **L1 `ERROR` 硬熔断**。

## 3. IPC-7525 散热盘分块钢网（Windowpane）

- 默认钢网厚度：$T = 0.12\text{ mm}$，目标覆盖率 $C = 0.60$，最小筋宽 $w_{\text{web}} \ge 0.25\text{ mm}$，边距缩进 $m_{\text{edge}} = 0.15\text{ mm}$；
- 当 $P_x, P_y \ge 2.2\text{ mm}$ 时强制 $N_x, N_y \ge 2$，避免整块单窗空洞与浮起；
- **强制双重验收（任一不达标即 L1 `ERROR` 熔断）**：
  - 实际覆盖率：$C_{\text{actual}} = \frac{N_x N_y a_x a_y}{P_x P_y} \in [0.50, 0.80]$
  - 宽高比：$\text{AR}_{\text{aspect}} = \frac{\min(a_x, a_y)}{T} \ge 1.50$
  - 面积比：$\text{AR}_{\text{area}} = \frac{a_x a_y}{2(a_x + a_y)T} \ge 0.66$

## 4. 嘉立创（JLCPCB）2/4/6 层板盘中孔工艺感知

- **推荐孔径**：内径 **`0.30 mm`**（避开 `< 0.30 mm` 小孔附加费）、孔环外径 **`0.55–0.60 mm`**（满足外径 ≥ 内径 + 0.15 mm）、距盘边 ≥ `0.45 mm`。
- **6 层及以上板（`resin_plugged_6l`）**：免费支持树脂塞孔 + 电镀盖帽盘中孔，可均匀阵列排布在 EPAD 内部。
- **4 层板 / 2 层板（`web_placed_or_tented_2l4l`）**：4 层板树脂塞孔需额外费用，2 层板不支持免费盘中孔且直接打在锡膏开窗内易漏锡/虚焊——PinSeal 默认将过孔排布在**分块钢网筋位十字交叉处**并给显著 `WARNING` 提示“建议背面绿油盖孔或改 6 层板”。
