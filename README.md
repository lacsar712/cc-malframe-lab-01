# cc-malframe-lab

畸形字节流对抗编解码台（系统与存储垂类）基线脚手架。

- 栈：Flask 3.0.3 + Waitress + 多页 HTML + SQLite
- 登录：admin / admin123
- 端口：15000
- 主链：样本入库 → 魔数帧解析 → 压缩解压 → 归档展开 → 校验核验 → 对抗报告 → 放行签发

```powershell
cd claude-workspace/cc-malframe-lab
docker compose up -d --build
```

自检：

```powershell
python ../scripts/_baseline_thickness.py cc-malframe-lab
python ../scripts/_smoke_lab_access.py --dir .
```

## 坏头门闩（现行口径，唯一）

坏魔数字节流**不得写入正式帧解析**。入库列表、帧详情、解压进度策略三面共用
`services/gate_policy.py` 同一判定源，同一键只亮一套灯（互斥，禁并写）：

- **坏头拒因（红）**：试档实测嗅探/帧解析失败，或主档为坏魔数/截断/越界/失败；
  带拒因、不可推进，帧写口直接驳回（不落正式帧主行、不写挂靠边键）。
- **可推进现行（绿）**：试档实测通过 MF01 帧解析且主档非坏态；帧写口放行即写正帧。

串行化：写口一律 `BEGIN IMMEDIATE` 抢库级写锁，边键/单号建唯一索引；两路并发抢同键
时恰好一路放行，其余以 409 冲突串行驳回，杜绝双写、计数与边键撕裂。

解压策略只认正式帧主行：幽灵帧（无主行）、影子入帧（坏头键挂帧）在解压面显红，
绝不渲染可解压假绿；`reconcile()` 做样本主档计数 ↔ 帧边键 ↔ 解压单三面对账。

切流压测（第二目标）：`POST /api/gate/cutover`，验收**连续零失败、主键不撞、重载不吞单**
（结果落 `gate_cutover` 表，重启后可回读）。功能过而切流不过不算完成。

新增接口：`GET /api/{samples,frames,inflate}/gate`、`GET /api/gate/reconcile`、
`GET/POST /api/gate/cutover`。测试见 `tests/test_gate_policy.py`。
