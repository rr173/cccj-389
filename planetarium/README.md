# 天文馆投影器接片服务（精确有理数几何）

把虚构星空图分给多台投影器，在预演前给出可执行的接片参数。**所有几何计算
全程使用 `fractions.Fraction`，任何浮点字面量在输入边界即被拒绝**，因此报告
中的每个距离、阈值、覆盖区段都可逐位复跑。

## 求解目标（字典序）

1. **硬约束全部满足**
   - 锁定机器只能用指定候选；
   - 任何足迹不得进入禁投区**内部**（边界接触允许）；
   - 必用边：接缝闭线段的每一点都被两台足迹覆盖；
   - 必用边：每对模拟星标变换后的距离平方 ≤ 该边/该星标明确阈值。
2. 最大化保留的可舍弃边权重之和；
3. 最小化相对上一套方案（`previous_assignment`）改动参数的机器数；
4. 按机器号比较候选 ID 序列，取字典序最小者。

无可行解时返回硬约束冲突类别：`forbidden_zone_intersection`、
`seam_coverage`、`star_distance_threshold`、`required_edge_unsatisfiable`、
`combined_overconstraint`、`forced_candidate_missing`、`locked_conflict`。

## 目录

```
planetapp/
  rational.py     # Fraction 解析、禁止浮点、规范化 JSON 与指纹
  geometry.py     # 凸多边形、半平面区间裁剪、SAT 内部相交、仿射变换
  model.py        # 问题/候选/接缝/禁投区解析与订正补丁
  solver.py       # 回溯搜索 + 字典序目标 + 无解冲突分类
  verification.py # 可复跑的完整有理数验证报告
  session.py      # 定标/验收/订正/释放的追加式状态机
  server.py       # 标准库 http.server 的 HTTP 接口
  cli.py          # solve / verify / serve
tests/            # 18 个端到端 unittest（含真实 HTTP 与并发）
samples/          # 可复跑示例问题、补丁与烟雾脚本
```

## 命令行

```bash
# 求解并产出完整报告
python3 -I planetapp_cli.py solve samples/sample_problem.json --out solution.json

# 对一份给定指派独立复跑有理数验证（退出码 0/1 反映硬约束）
python3 -I planetapp_cli.py verify samples/sample_problem.json assignment.json

# HTTP 服务
python3 -I planetapp_cli.py serve --host 127.0.0.1 --port 8080
```

`-I`（隔离模式）保证不会从当前目录加载任何被植入的模块。

## HTTP 接口

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| POST | `/calibrate` | 提交问题，创建会话并立即求解 |
| GET | `/sessions/{id}/preview` | 当前最优方案（含目标层级数据） |
| POST | `/sessions/{id}/confirm` | 确认并发布布局 |
| GET | `/sessions/{id}/layout` | 读取已发布布局（未确认返回 409） |
| GET | `/sessions/{id}/verify` | 完整有理数验证报告 |
| POST | `/sessions/{id}/validations` | 现场验收某台机器 |
| GET | `/sessions/{id}/validations` | 列出验收记录 |
| DELETE | `/sessions/{id}/validations/{mid}` | 显式解除一次验收 |
| POST | `/sessions/{id}/corrections` | 提交订正观测（补丁） |
| GET | `/sessions/{id}/history` | 追加式版本历史 |
| GET | `/health` | 存活探针 |

并发订正通过每会话锁串行化；请求可带 `If-Match: <version>` 做乐观版本校验，
版本不符返回 `409 version_conflict` 且不改动任何状态。

## 现场验收与订正语义

- 验收记录锚定该机器在**各保留接缝上的精确几何事实**：仿射矩阵、投影足迹、
  本机覆盖的闭线段、本机各星标的投影坐标与距离平方/阈值比较，存为 SHA-256
  指纹。
- 提交订正时，已验收机器**不会被悄悄改旗**。求解器被强制保持其候选与几何；
  若不存在保持全部验收结果的方案，返回 `409 validations_block_correction`，
  并给出**包含意义最小的必须解除验收集合**（只保留真正的阻塞机器），历史不
  改变。调用方显式解除后重发同一订正才会生成新版本。
- 订正后仍保留的边必须复现相同指纹；可舍弃边若被求解器丢弃，不破坏其参与
  机器在其余保留边上的验收。
- 历史只追加：每次成功订正产生新版本，旧版本的指派、发布标志与验收集合保留。

## 输入约定

- 数字只能是 JSON 整数或有理数字符串（如 `"1/3"`、`"-2/5"`），浮点被拒绝；
- 足迹与禁投区必须是严格凸、非退化多边形；
- 仿射候选为 `{a,b,c,d,e,f}`：`x' = a*x + b*y + e`，`y' = c*x + d*y + f`；
- 边的 `required` 区分必用/可舍弃，`weight` 为非负权重；
- 星标对可用 `threshold` 覆盖边级阈值。

## 测试

```bash
python3 -I run_tests.py        # 18 个测试，含真实 HTTP 服务与并发校正
BASE=http://127.0.0.1:8080 bash samples/http_smoke.sh
```

本服务不接入任何天文数据或真实设备，只处理有理数点阵与几何约束。
