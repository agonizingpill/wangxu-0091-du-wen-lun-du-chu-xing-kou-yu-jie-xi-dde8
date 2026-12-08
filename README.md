# 渡问 · 轮渡出行口语解析

南湾岛运的 8 人客服班组可以把乘客描述转换为出发码头、到达码头、班次时间和车位要求。码头俗称由运营提交、管理员复核。词义仍有歧义时，客服可按旅客确认的码头补全，并得到实际可载班次。

这是一套 Python 3.11.2 / FastAPI 后端，带演示时刻表和合成业务数据。客服电话席原先对着 `南湾晨班.csv` 反复筛表。乘客普遍用小地名，同一简称可能指海湾东岸或岛区，班次取消和自行车位归零也需要分别核对。本服务把词表发布、口语理解、船期筛选和澄清留痕交给同一流程，输出供客服席或消息接口消费。

## 启动

```sh
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl http://localhost:18390/health
```

网关为 `http://localhost:18390`，后端直连地址为 `http://localhost:19390`，数据库端口为 `17890`。OpenAPI 描述位于 `/openapi.json`。用 `POST /auth/login` 提交 `{"username":"operator","password":"operator-wangxu-demo"}` 得到 JWT，此后使用 `Authorization: Bearer <token>`。

| 账号 | 本地演示密码 | 权限 |
| --- | --- | --- |
| viewer | viewer-wangxu-demo | 读已发布词表、码头目录、船期、问句及结果 |
| operator | operator-wangxu-demo | 提交候选别名、发起查询、补充码头、查看候选词条 |
| admin | admin-wangxu-demo | 运营权限、批准和驳回词条、检查审计记录 |

## 客服晨班示例

1. 08:00 查看 `GET /docks` 与 `GET /sailings?day=2026-12-04`，对照南湾渡口和当日 8 条班次。
2. 08:05 运营从乘客用语记录补提“南渡”，给 `POST /aliases` 发送 `{"surface":"南渡","dock_code":"SOUTH","scope":"shared"}`。
3. 08:08 管理员通过 `POST /aliases/{id}/review` 以 `decision=approved` 发布新词，填写复核原因。`GET /aliases` 随后可读到此词。
4. 08:10 运营向 `POST /inquiries` 提交 `{"utterance":"明天早上从南渡去石港，带自行车","service_day":"2026-12-03"}`；用 `GET /jobs/{job_id}` 跟踪 worker。
5. `GET /inquiries/{id}` 返回 `clarify` 和石港东、石港岛两个候选，运营向乘客确认“石港东”。
6. 用 `POST /inquiries/{id}/resolve` 提交 `{"arrival":"STONE_E"}`，查询新任务和新问句。合法班次为 08:10 的 `SW-E-081`，仍有 5 个自行车位。
7. 09:00 运营尝试把共享词“南渡”绑定到白汐客运码头，复核时收到同范围冲突，管理员以 `decision=rejected` 留存理由。
8. `GET /inquiries?state=clarify` 检查原始旅客描述和待澄清记录。对排队中的查询可先读任务状态；没有符合条件的班次会标为 `no_sailing`。

## 匹配口径

输入为口语问句、查询基准日和可选线路范围。应用做 NFKC 归一、去空白与词典最长匹配，按“从、由”和“到、去”等方向词填槽。正式码头名称总是可识别，候选词经审批后才进入词典。省略线路范围时，跨范围同名词保留全部候选。`bay` 或 `island` 同时加载本范围与共享词。

“今、明、后天”相对于请求给出的基准日计算。时间槽采用当地时刻表的半开区间，明确钟点匹配一分钟，确认“8点前”时不含 8:00。车辆、时段或日期冲突将要求重新表达。班次结果按发船时间和编号升序，最多 12 项。无论出行方式，班次须有可用乘客位；带自行车或汽车还需对应车位。查询结果仅供咨询，车位数字来自静态演示时刻表。

同一数据可用幂等 seed 重现。澄清沿用原问句的槽位快照，以子问句记录补充选择。用于演示的班次只发布在 2026-12-04。

## 当天往返推荐

客服可在 `POST /round-trips` 提交当天往返问句（参数与 `/inquiries` 相同），后台任务 `plan_ferry_round_trip` 输出**唯一一套**往返方案。配对口径：

- 去程、回程都必须在服务日当天、方向互逆且处于 `scheduled`；两段各自至少容纳问句里的人数和单车数。
- 去程实际靠岸时刻（发船分钟 + `ferry_route_durations.crossing_minutes`）与回程发船之间至少留 4 小时；回程发船不得晚于解析出的截止钟点（“傍晚六点前”即 18:00）。
- 满足条件的配对中按停留时长降序只保留一套，停留相同则去程更早者优先，保证结果确定。
- `GET /round-trips/{id}` 的 `versions[].plan` 可读到去程、返程、靠岸分钟、停留分钟和两段当时的余位快照。

余位通过 `POST /round-trips/availability` 推送，每次带单调递增的 `sequence`：序号不大于该班次当前最新序号的记录直接 409 拒绝，因此晚到的旧余位无法把卖完的回程重新说成有位；规划时每船只读最高序号快照。余位写入会把引用该班次的现行推荐版本置为 `void`（往返主记录同步置 `void`），但版本行和原推荐内容保留。运营随后调用 `POST /round-trips/{id}/replan` 追加新版本：旧版本改为 `superseded`，原问句始终只存一份、不被覆盖；无可行配对时追加 `no_sailing` 版本。

完整链路示例（基准日 2026-12-03，服务日 2026-12-04）：

1. `POST /round-trips` 提交 `{"utterance":"明早从南岸去石港岛，当天来回，三个人带两辆单车，傍晚六点前回南岸","service_day":"2026-12-03"}`。
2. 任务完成后 `GET /round-trips/{id}` 读到版本 1：去程 `SW-I-070`（07:00 发，07:50 靠岸）、回程 `I-SW-170`（17:00 发），停留 550 分钟。
3. `POST /round-trips/availability` 推送 `{"sailing_code":"I-SW-170","sequence":2,"passenger_space":0,"cycle_space":0}`，版本 1 作废、原因留痕；再用同序号或序号 1 重推会被拒绝。
4. `POST /round-trips/{id}/replan` 生成版本 2，回程改推仍满足 3 客 2 车的最晚班次；详情接口同时保留两个版本和原始问句。

## 结构与部署

| 部分 | 实现 |
| --- | --- |
| 请求、认证、审计 | `backend/main.py`、`backend/core/`、FastAPI 与 JWT |
| 口语、别名、船期 | `backend/domain/`，入口为 `routes.py`，词表归一与时段解释使用 Python 标准库 |
| 持久化、异步任务 | `backend/migrations/`、PostgreSQL 16、Redis 7、Python worker |
| 网关 | Nginx，转发 API 与健康检查 |

`docker compose ps` 应显示 gateway、backend、worker、db、redis 健康。调试时可用 `docker compose logs backend worker`。本机开发所需依赖见 `backend/requirements.txt`。Python 3.11.2 环境下，从 `backend/` 运行 `uvicorn main:app --reload`，另行设置可达的 `DATABASE_URL`、`REDIS_URL` 与 `JWT_SECRET`。在 Compose 中，通过 `GATEWAY_PORT`、`BACKEND_PORT`、`DB_PORT` 调整宿主端口，`SEED_DEMO` 控制演示数据自动导入。面向共享环境部署时先修改演示口令、数据库口令和 JWT 密钥。Docker 清理命令为 `docker compose down -v`。

状态约束在 `010_ferry_network.sql`（班次）、`011_dock_alias_review.sql`（别名）、`012_travel_inquiries.sql`（问句）、`013_round_trip_planning.sql`（往返问句、版本与余位快照）。请求类型见 `domain/alias_routes.py`、`domain/travel_contracts.py` 与 `domain/round_trip_contracts.py`，解释出的 `Vehicle` 由 `domain/understanding.py` 传给 `domain/schedule.py`，往返配对在 `domain/round_trip_planner.py`，余位与只追加版本在 `domain/round_trips.py`。

MIT 许可。详见 [LICENSE](LICENSE)。

## 目录结构

```text
├── backend/                       FastAPI 应用、业务处理和后台任务
│   ├── main.py                    应用入口，注册 API 路由并在启动时执行数据库迁移
│   ├── Dockerfile                 构建 API 和 worker 共用的 Python 镜像
│   ├── requirements.txt           Python 依赖清单
│   ├── core/                      运行配置、权限、数据库、审计与任务队列
│   │   ├── config.py              读取数据库、Redis 和应用运行配置
│   │   ├── auth_routes.py         登录和身份查询接口
│   │   ├── jobs.py                后台任务入队与状态查询
│   │   └── queue_worker.py        从 PostgreSQL 取任务，执行后记录结果并更新 Redis 心跳
│   ├── domain/                    码头别名审核、口语出行解析、时刻表筛选及澄清
│   │   ├── routes.py              业务 API 的路由入口
│   │   ├── alias_review.py        审核码头俗称及其对应码头
│   │   ├── text_normalization.py  统一别名和查询文本的字符、大小写与空白
│   │   ├── understanding.py       从出行描述解析码头、时段及载运要求
│   │   ├── schedule.py            按解析或澄清后的条件筛选可载班次
│   │   ├── tasks.py               为 worker 注册本项目的异步任务
│   │   └── seed.py                准备业务演示数据
│   ├── migrations/                按编号执行的 PostgreSQL 迁移，覆盖航线网络、码头别名审核和询问记录
│   │   └── 001_core.sql           创建账号、审计事件和任务队列表
│   └── scripts/                   演示环境初始化命令
│       └── seed_demo.py           初始化演示账号并导入业务样例
├── gateway/                       Nginx 网关配置
│   └── default.conf               转发 HTTP 请求到 API，并限制登录频率
├── .env.example                   本地启动所需的环境变量示例
└── docker-compose.yml             编排网关、API、worker、PostgreSQL 与 Redis
```
