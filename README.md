# 偏舱 · 社区皮划艇坐垫配舱压力复测

岩湾社区借用点的 4 名器材员负责坐垫和艇座的物料台架检查。以往只登记垫宽，扣件位置和空载、带砝码的静态测图分在各人本子里，双重发放也可能冲突。本后端把物料库存、逐状态压力重建和真实取还记录连起来。所有测量为合成台架数据，不用于航行适用性判断。

```sh
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl http://127.0.0.1:18661/health
```

网关 18661、API 19661、数据库 18161。接口见 `GET /openapi.json`，用 `POST /auth/login` 带 Bearer token。主管 `admin/admin-wangxu-demo` 登艇垫和参考曲线、签借垫单。场员 `operator/operator-wangxu-demo` 登实际台试、录还件。审阅 `viewer/viewer-wangxu-demo` 查测图、重建和在借物资。

1. 08:05 核查 `KAYAK-BR7` 的座腔 380 mm、间距 154 mm。宽 428 mm 的 `PAD-BIG` 拒绝，宽 365 mm 的 `PAD-L12` 进入静态配案。
2. 固定六个测点先录空载 `TRAY-A1`。缺带载图不能跑模型。
3. 用模拟 69 kg 工况复测 `TRAY-A2`，记两组位置、真实配件是否扣合和静态偏移。项目不发设备控制指令。
4. worker 按同艇座型、是否加载分别拟合 RBF Kernel PCA，保留三轴及六点反投影，并以标准化残差对照参考分布。偏载件因为左侧异常残差较大被拦。
5. 主管复核两次扣合和台面偏移、空载与带载均通过后签垫。另一艇的替借申请不能再用同一在借实体。
6. 实物归还时登记 `BACK`，完成波次，再允许下一艇按新一份已通过的台架记录借垫。

每状态 24 组六点校准图。先按各状态历史标准化，再学习低维核坐标和带正则的重建，用标准化 RMSE 及训练误差 Q90 确定阈值。实体卡要求实际留证独立于模型。

五服务为 Python 3.11/FastAPI、PostgreSQL、Redis、worker、Nginx。代码见 `backend/domain`，约束见 `backend/migrations`，种子 `backend/scripts/seed_demo.py`。状态与角色见 `001_core.sql`、`020_static_fittings.sql`、`static_maps.py`。本地安装依赖并配置数据库、Redis 和 JWT，在 `backend` 运行 `uvicorn main:app` 与 `python -m core.queue_worker`。许可证见 [LICENSE](LICENSE)。

## 换线盲验：多套空载/带载判分线选型

师傅已对同艇型 `SEAT-DECK`（KAYAK-BR7）的一批垫判过正压、偏压。仓库在原有静压重建之外落地了"换线接口 + 盲验判分 + 版本固化"闭环（迁移 `backend/migrations/040_line_switch.sql`；模块 `domain/synthetic.py`、`domain/blind_review.py`、`domain/line_switch.py`、`domain/line_routes.py`）：

- 盲验批次 `BLIND-B20261207`：正压 `BLIND-Z01..Z10`、偏压 `BLIND-P01..P10`，每块含空载、带载各六点测图；固定随机种子，结果可复现，`seed_demo` 与 API 启动播种（`SEED_DEMO=true`）时自动入库。
- 判分模型仍只使用每状态 24 张校准图拟合 RBF Kernel PCA（`kernel_pressure.PressureScorer`，与原 `reconstruct` 同一套数值流程）；**盲验垫测图不进训练**，只对校准模型做残差评分。
- 每套判分线含空载、带载两个标准化残差 cutoff；垫的放行 = 两态残差都不超线（两态都过才算放行）。
- 验收上限按每十块折算：偏压垫错放 ≤ 1/10，正压垫误拦 ≤ 2/10。

本次盲验的实测计数（完整逐垫表见仓库根目录 `BLIND_LINE_DECISION.md` 与 `artifacts/blind_line_review.json`）：

| 候选版本 | 空载线 / 带载线 | 错放（偏压放行） | 误拦（正压拦截） | 上限判定 |
|---|---|---:|---:|---|
| `LX-OLD` 旧版现行线（Q90×1.8=0.6218） | 0.6218 / 0.6218 | 1（`BLIND-P01`） | 1（`BLIND-Z10`） | 达标（错放正好压在上限） |
| `LX-STRICT-055` 严线 | 0.55 / 0.55 | **0** | **1（`BLIND-Z10`）** | 达标，**选用** |
| `LX-LOOSE-070` 宽线 | 0.70 / 0.70 | 1（`BLIND-P01`） | 0 | 达标，与严线两头取舍 |
| `LX-WIDE-080` 超宽线 | 0.80 / 0.80 | 3（P01/P02/P04） | 0 | 错放率超标，淘汰 |

选型严格按工单规则执行：`LX-STRICT-055` 相对旧版 `LX-OLD` 少错放 1 块、误拦同为 1 块，属于"能少错一项又不多错另一项"的帕累托优先；它与 `LX-LOOSE-070` 构成真实取舍（严线 0 错放/1 误拦，宽线 1 错放/0 误拦），"两头难顾"时按放行安全优先（偏压错放上限更严）选严线。**最终提交 `LX-STRICT-055`：错放 0 块、误拦 1 块，两态合判后 19 块放行、1 块正压（`BLIND-Z10`，空载残差 0.6499 超 0.55）误拦，10 块偏压全部拦截。** 若所有候选都超标，`blind_review.choose_line` 返回 `keep_old` 沿用 `LX-OLD`（该分支与并列、帕累托分支均有 `backend/tests/test_blind_review.py` 覆盖）。

接口（`/openapi.json` 可见，Bearer 鉴权，角色沿用 admin/operator/viewer）：

| 方法与路径 | 允许角色 | 作用 |
|---|---|---|
| `GET /line-versions` | 任意登录用户 | 判分线版本、cutoff 与 active/candidate/retired 状态 |
| `GET /blind-batch` | 任意登录用户 | 师傅标注的盲验批次、标签与两态测图 |
| `POST /line-switch/blind-validate` | operator、admin | 对全部或指定版本盲验，返回逐线计数、上限判定与选型建议 |
| `POST /line-switch` | admin | 提交 `{"version":"LX-STRICT-055"}` 或 `{"auto":true}`；**同一数据库事务**内激活版本并入队 `score_line_switch` |
| `GET /line-switch/orders/{id}` | 任意登录用户 | 配案、任务状态/结果、40 条逐态残差与 20 条逐垫判定 |
| `POST /line-switch/orders/{id}/retry` | admin、operator | 重置同一任务行重试，载荷快照不变 |

版本钉死语义：换线提交时把所选版本的空载/带载 cutoff 快照写入 `jobs.payload`；worker 的 `score_line_switch` 与重试只按载荷快照判两态，不回读 `scoring_line_versions` 当前值。已用真实 PostgreSQL + worker 实测：提交后把 `LX-STRICT-055` 的 cutoff 改成 9.99、并把现行 active 线切到 `LX-LOOSE-070`，再重试配案，任务仍按入队快照 0.55/0.55 判出 **错放 0、误拦 1**，持久化的逐态 cutoff 仍为 0.55。换线与判分同事务提交，任务行在事务提交后才对 worker 可见，不存在"半换线"。

离线复现（不需要数据库/Redis，使用仓库自带依赖即可）：

```sh
cd backend
python -m pytest tests/ -q                 # 14 项：数值一致性、黄金计数、选型分支、路由接线
python -m scripts.blind_review             # 重算盲验并写出 BLIND_LINE_DECISION.md、artifacts/blind_line_review.json
```

容器化部署仍按顶部流程 `docker compose up -d --build --wait` 后 `docker compose exec -T backend python -m scripts.seed_demo`；新迁移随 API 启动自动执行，worker 镜像与 API 共用，会同时消费原 `reconstruct_seat_pressure` 与新 `score_line_switch` 两类任务。

## 目录结构

```text
├── backend/                    FastAPI 应用、业务处理和后台任务
│   ├── main.py                 应用入口，注册 API 路由并在启动时执行数据库迁移
│   ├── Dockerfile              构建 API 和 worker 共用的 Python 镜像
│   ├── requirements.txt        Python 依赖清单
│   ├── core/                   运行配置、权限、数据库、审计与任务队列
│   │   ├── config.py           读取数据库、Redis 和应用运行配置
│   │   ├── auth_routes.py      登录和身份查询接口
│   │   ├── jobs.py             后台任务入队与状态查询
│   │   └── queue_worker.py     从 PostgreSQL 取任务，执行后记录结果并更新 Redis 心跳
│   ├── domain/                 艇座和坐垫物料、静压重建、安装复核及取还
│   │   ├── routes.py           业务 API 的路由入口
│   │   ├── line_routes.py      换线盲验与配案提交的 HTTP 接口
│   │   ├── line_switch.py      盲验落库、同事务换线入队、版本快照判分与重试
│   │   ├── blind_review.py     两态残差评分、差错计数与选线决策规则（无 DB 依赖）
│   │   ├── synthetic.py        校准图与师傅标注盲验批次的确定性合成数据
│   │   ├── seat_inventory.py   保存艇座、坐垫与扣件尺寸
│   │   ├── kernel_pressure.py  用核方法重建坐垫台架压力（PressureScorer）
│   │   ├── pressure_review.py  复核空载和带砝码静态测图
│   │   ├── pad_checkout.py     记录坐垫发放和归还
│   │   ├── tasks.py            为 worker 注册本项目的异步任务
│   │   └── seed.py             准备业务演示数据
│   ├── migrations/             按编号执行的 PostgreSQL 迁移
│   │   ├── 001_core.sql        创建账号、审计事件和任务队列表
│   │   └── 040_line_switch.sql 判分线版本、盲验批次、换线配案与逐态结果
│   ├── tests/                  pytest：盲验黄金计数、选型分支、数值一致性与路由接线
│   └── scripts/                演示环境初始化与离线盲验报告命令
│       ├── seed_demo.py        初始化演示账号并导入业务样例（含盲验场景）
│       └── blind_review.py     离线跑全套判分线盲验并写出决策报告
├── gateway/                    Nginx 网关配置
│   └── default.conf            转发 HTTP 请求到 API，并限制登录频率
├── .env.example                本地启动所需的环境变量示例
└── docker-compose.yml          编排网关、API、worker、PostgreSQL 与 Redis
```
