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

流闸自检（SMP-BAD 坏头偷入帧事故）：

```powershell
# 需先 docker compose up -d --build
python tests/incident_smp_bad.py all   # 夹具复现(甲/乙/争用)+切流压测+五页账实核对
python -m pytest tests -q              # 服务级回归:三面同拒/串行防双写/解压对账无假绿
```

口径：坏魔数字节流不入正式帧解析；入库列表、帧解析详情、解压进度三面同拒，同读正帧集合；
坏头样本只读归档并拒回刷；两路会话抢入帧按边键串行，单写口防双写帧行。
