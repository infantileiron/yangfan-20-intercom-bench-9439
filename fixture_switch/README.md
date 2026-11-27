# 换夹具评估工具（fixture_switch）

换夹具前，用**同一批接头**对比新旧两套筛查。仅依赖 Python 3.11 标准库，
独立于仓库内其他服务，数据落到单个 SQLite 文件。

## 业务规则与落地对应

| 规则 | 实现位置与做法 |
|---|---|
| 同一批接头比较新旧筛查 | 以 `connector_id` 配对，必须**同时**具备旧/新两边读数（`service._prepare_pairings`） |
| 两边各用自己的正常读数拟合、定阈值 | 旧/新两侧独立调用同一套统计函数，输入互不借用（`stats.fit_normal` / `calibrate_cutoffs`） |
| 按实物隔开拟合、定阈值、验收三组 | 按接头编号 BLAKE2b 哈希确定性分组；同一接头两边读数永远同组；坏件全部进验收组（`partition.py`） |
| 乱序补来的确诊，配齐两边读数才纳入 | 确诊追加存储、取录入序最新一条；每次运行按当时已配齐的接头生成配对快照，未配齐者逐条记录排除原因 |
| 两边误报率压在同一上限内 | 共用一个 `alpha`；校准在独立定阈值组上保证经验误报率 ≤ `floor(αn)/n ≤ α`，验收组再独立复核 |
| 新夹具还得少漏坏件才建议换 | 两边验收 FPR 均 ≤ α **且**新夹具漏报数**严格更少** → `switch`，否则 `keep` |
| 正常件或坏件太少 → 待定 | 任一用途组低于最小样本量、读数无波动、或验收 FPR 超上限，均出 `inconclusive` 并附稳定原因码（`reasons.py`） |
| 补录后重跑不覆盖已签发结论 | `runs`/`run_pairings`/`run_exclusions`/`side_stats`/`conclusions` 全部只追加，SQLite 触发器禁止 UPDATE/DELETE |
| 签发时用了哪些配对可查 | 每次运行固化配对快照（含组、标签、两边读数）与输入指纹，`pairings` 命令可逐接头核对 |

### 阈值校准为什么能保证不超上限

正态拟合的尾分位只是起点。若定阈值组正常件被标记数超过误报预算
`floor(alpha * n)`，就把距当前边界最近的被标记点纳入界内（边界只向
外侧放松、不向内收紧），直到用满预算。因此校准后的经验误报率恒有
`<= floor(alpha*n)/n <= alpha`。验收组对整个拟合与校准过程不可见，
只用于最终验收。

## 目录结构

```
fixture_switch/
├── fixture_switch/
│   ├── models.py        # 枚举与不可变值对象
│   ├── reasons.py       # 待定原因码与中文文案
│   ├── stats.py         # 正态拟合、阈值校准、验收指标（纯函数）
│   ├── partition.py     # 按实物的确定性三组划分
│   ├── service.py       # 评估编排与换/留判定
│   ├── storage.py       # SQLite 只追加持久化与触发器
│   ├── ingestion.py     # 读数/确诊 CSV 导入
│   ├── demo.py          # 可复现端到端演示
│   └── cli.py           # 命令行入口
├── tests/               # unittest，36 个用例
└── demo_output/         # demo 产物（CSV + SQLite）
```

## 快速开始

在本目录（`fixture_switch/`）下执行，无需安装第三方依赖：

```sh
# 端到端演示：待定 → 乱序补录 → 重跑 → 建议换夹具，全程留痕
python3 -m fixture_switch.cli demo --out-dir demo_output

# 跑测试
python3 -m unittest discover -s tests
```

### CSV 格式

读数表（`--kind readings`），表头：

```
connector_id,side,value,received_at
C001,old,101.5,2026-11-27T08:00:00Z
C001,new,100.2,
```

`side` 取 `old`/`new`（也接受 `旧`/`新`/`旧夹具`/`新夹具`）；
`received_at` 可空，缺失时取导入时刻。同一接头同一侧重复导入会被
**拒绝而非覆盖**。

确诊表（`--kind diagnoses`），表头：

```
connector_id,label,observed_at
C001,normal,2026-11-27T10:00:00Z
C002,bad,
```

`label` 取 `normal`/`bad`（也接受 `正常`/`坏件`/`故障`）。确诊是追加
事实，同一接头可多次出现（纠错/补录），评估时取录入序最新一条，
历史行保留。

## 命令

```sh
python3 -m fixture_switch.cli init-db --db work.db
python3 -m fixture_switch.cli import --db work.db --kind readings  --file readings.csv
python3 -m fixture_switch.cli import --db work.db --kind diagnoses --file diagnoses.csv

# 评估（只追加一次 run，不动历史）。退出码：0 已判定，3 待定，2 出错
python3 -m fixture_switch.cli run --db work.db --alpha 0.10

python3 -m fixture_switch.cli list-runs --db work.db
python3 -m fixture_switch.cli show-run  --db work.db [--run-id ID]   # 默认最新
python3 -m fixture_switch.cli pairings  --db work.db [--group fit|threshold|acceptance]

# 签发：switch / keep / pending / hold；同一 run 只能签一次
python3 -m fixture_switch.cli sign --db work.db --decision switch \
    --signed-by reviewer-zhao --note "两边误报达标且新夹具漏报更少"
```

`run` 的可调参数（均有默认值）：`--alpha`、三组比例
`--fit-ratio/--threshold-ratio/--acceptance-ratio`（和为 1）、各组
最小样本量 `--min-fit/--min-threshold/--min-accept-normals/--min-accept-bads`。

## 判定与待定原因码

已判定（`decisive`）：

* `switch` 建议换夹具——两边验收 FPR ≤ α，且新夹具漏报数严格更少；
* `keep` 保留旧夹具——FPR 达标但新夹具漏报未严格更少。

待定（`inconclusive`）原因码：拟合/定阈值/验收正常件不足、验收坏件
不足、某侧读数无波动、某侧验收 FPR 超共同上限、没有任何配齐的配对。
中文文案见 `reasons.py`，原因码以稳定字符串入库，文案调整不影响历史。

## 可追溯性

* 每次运行保存输入指纹（配对与配置的 BLAKE2b）、配对快照、排除清单、
  两侧统计与原因码；
* 补录后重跑产生**新的 run**，旧 run 与已签发结论原样保留；
* 只追加表由数据库触发器保护，直接改写或删除会被拒绝。
