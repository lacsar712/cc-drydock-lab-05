# cc-drydock-lab · 坞检台

**领域**：其他垂类 · 其他（船舶坞修适航）  
**题号前缀**：`drydock-*`  
**端口**：12920  
**栈**：Starlette + Uvicorn + SQLite；多 HTML 真翻页 + 左侧钢蓝导航轨

## 主链（中文 UI）

船名册 → 进坞申请 → 船体测厚 → 缺陷分级 → 修复工单 → 适航放行证（草案/正式，正式签发作废草案）→ 扣留匣 → 出坞贯验

## 账号

| 用户名 | 密码 | 权限 |
|--------|------|------|
| dispatcher | drydock | 写库 |
| observer | drydock | 只读 |

## 启动

```powershell
cd claude-workspace/cc-drydock-lab
docker compose up -d --build
```

登录：http://127.0.0.1:12920/login

## 自检

```powershell
cd claude-workspace/scripts
python _baseline_thickness.py cc-drydock-lab
python _smoke_lab_access.py --dir ../cc-drydock-lab
```

## 外部设备占位

- `GET/POST /api/stubs/ultrasonic-gauge` → 501
- `GET/POST /api/stubs/dock-gate-plc` → 501

## 目录

- `backend/` Starlette 路由、services、seed、db
- `frontend/` 多页 HTML + `js/pages/*.js`
- `tests/` 主链与 seed 单测

---

## drydock-05 · 在押禁签适航闸（骨签：`drydock-05-在押禁签适航闸`）

**现场缺陷**：海岚号（种子 `VAULT-HL-05`，船态「扣留复核」）在押期间，适航写口仍可把草案 `SWC-HL-2026-05-DR` 签成正式行入账——缺扣留联查；释押与签发同窗并发会静默互盖押态。

### 工程形态择定：B · 双轨账册 + 联查对账（联查禁并轨）

- **正式轨** `seaworth_certificates`：适航签发写口只认**扣留匣一侧**的权威押态（`detention_box.active_hold` + 船态 fail-closed），不读旁路影子作可签依据。
- **旁路轨** `detention_bypass_shadows`（新增表，指纹 `UNIQUE` 幂等）：在押拒签时同事务落「拒签旁影」；历史「在押仍签影」由对账补登。旁影单列，绝不并轨为可签集合。
- **同事务双写联查影子对账 -05**：`reconcile_shadows()` 输出 `fingerprint_set / formal_track / bypass_track / gate_read_set / fake_green`，并显式 `tracks_merged=False`；在押影被误标「可签」即 `fake_green=True` 并阻断验收。
- **争用同锁** `race_dd_det_sig_05`：`detention_box.GATE_LOCK`（全局 `RLock`，同名常量 `GATE_LOCK_NAME`）。释押临界区与「联查裁决 + 正式转正入账」临界区抢同一把锁，串行化消除双成与 `database is locked`。
- **同票交接契约**：在押签发抛 `DetentionGateRejected(ticket)`，HTTP **409**，票内同带 `gate`(骨签)、`detention_chip=在押`、`chip_kind=detained`、`ship_name=海岚号`、`vault_tag`、中文 `reject_reason_cn`（含海岚号/扣留/禁签/释押）、`shadow_fingerprint`。

### 三服务分修（三红分属，禁止单点救齐）

| 服务 | 切口 | 修复 |
|------|------|------|
| `backend/services/detention_box.py` | 测乙：扣留旁路对账假绿 + 争用锁 | 权威押态、同票拒票、旁影双写、`gate_read_set` 两互斥集、`reconcile_shadows` 假绿红线、同名闸锁 |
| `backend/services/seaworth_cert.py` | 测甲：签发写口在押仍增正式行 | `issue_formal_from_draft` 锁内先过闸，拒回即抛、正式表零增；列表批量 annotate 押态芯片 |
| `backend/services/exit_survey.py` | 第三处假绿：贯验陈旧清单放行在押船 | 检查单增 `detention_clear` 联查项；完验时实时重建，在押必「不通过/未放行」且不置「已出坞」 |

`dock_intake` **未加**闸逻辑（工单明确只改 dock_intake 仍两红）。

### 新增 API

- `GET  /api/vault/gate-status` — 在押集合 / 可签非押集合 / 锁名 / 闸指标
- `GET  /api/vault/shadows?ship_id=` — 坞旁旁路影账单列
- `POST /api/vault/reconcile` — 同事务双写联查影子对账 -05（写权限）
- `POST /api/vault/{id}/release` — 释押（闸锁临界区）
- `POST /api/certificates/draft/{id}/issue` — 过闸签发；在押 `409` + 同票

### 测试与并发脚本

- 三源红灯先行（先复现后改）：`tests/test_dd_f05_a.py`（签发写口 + HTTP 409 同票，4 测）、`tests/test_dd_f05_b.py`（旁路对账/假绿/幂等，4 测）、`tests/test_dd_f05_c.py`（同名锁互斥、持锁阻塞、12 组屏障对打、**P6=128 > 110**，4 测）。
- 验收命令（依赖装在 `/tmp/ddvenv`）：
  ```bash
  /tmp/ddvenv/bin/python -m pytest tests/ -q          # 连续三轮均 16 passed（本轮实测 80.7s / 99.8s / 68.7s）
  /tmp/ddvenv/bin/python scripts/race_dd_det_sig_05.py --mode inprocess
  /tmp/ddvenv/bin/python scripts/race_dd_det_sig_05.py --mode http --base-url http://127.0.0.1:12924
  /tmp/ddvenv/bin/python scripts/race_dd_det_sig_05.py --mode http   # 自启临时 uvicorn
  ```
  race 脚本三模式实测：inprocess 45/45 检查通过（31.4s）；http 对已有服务 41/41（33.3s）；http 自启 41/41（39.1s），退出码均 0。P6 128 并发在押签发全部拒回、正式表零增、128 枚指纹唯一且票账对应、零异常。

### 五页 05 切口（收工按页序核验）

1. **扣留匣** `/detention-vault`：全局闸态条、匣表押态芯片列 + 行内释押、`#shadow-table` 旁影指纹单列、「同事务联查影子对账 -05」报告（假绿警示 + 指纹集）。
2. **适航放行证** `/seaworth-cert`：闸态条、同票交接面板（409 芯片+中文拒因+指纹 / 成功绿票）、表内押态芯片列与行内「签发正式」、独立过闸签发表单。
3. **出坞贯验** `/exit-survey`：检查单中文化含「扣留匣已释押（在押禁签闸联查）」✓/✗、行内「实时完验」。
4. **进坞申请** `/dock-intake`、5. **船体测厚** `/hull-thickness`：均挂全局 `#gate-strip` 骨签与在押船芯片条。

### 本地非 Docker 运行（本次核验方式）

```bash
python -m venv /tmp/ddvenv && /tmp/ddvenv/bin/pip install -r backend/requirements.txt pytest
mkdir -p /tmp/dd-demo-f05
DRYDOCK_DATA=/tmp/dd-demo-f05 \
  /tmp/ddvenv/bin/python -m uvicorn main:app --app-dir /workspace/backend \
  --host 127.0.0.1 --port 12924
# 登录 dispatcher / drydock 后访问 http://127.0.0.1:12924/detention-vault
```

docker compose 仍为宿主 `12924 -> 容器 12920`。本次未执行 git commit。