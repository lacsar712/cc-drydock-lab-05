#!/usr/bin/env python3
"""race_dd_det_sig_05 —— drydock-05「在押禁签适航闸」并发双请求脚本.

骨签（尾签）：drydock-05-在押禁签适航闸
争用同锁：race_dd_det_sig_05（detention_box.GATE_LOCK，RLock）

本脚本是工单点名的并发双请求交付物，钉死以下不变量（红→绿修复后的验收线）：

1. 命名海岚夹具（海岚号 + VAULT-HL-RACE-* + 草案 SWC-HL-RACE-*-DR）在押期间，
   P6=128 个并发签发请求（严格大于目标 110）必须【全部 409/拒回】：
   - 押态芯片「在押 / detained」与中文拒因、骨签、扣留签、旁路指纹【同票】交接；
   - 正式表零增；旁路影账 ≥128 且指纹唯一；票内指纹全部落账。
2. 12 组「释押 × 签发」屏障并发对打，抢同一把 race_dd_det_sig_05 闸锁：
   - 释押全部成功；签发不得出现 error（含 sqlite database is locked 外泄）；
   - 逐组结局守恒：拒回则正式表零增且有拒签旁影；放行则恰一条正式行且最终无在押匣。
3. 同事务双写联查影子对账 -05：报告骨签/锁名一致、tracks_merged=False（联查禁并轨）、
   fake_green=False；旁路裁决不得出现把在押影标「可签」的假绿。

两种后端：
  --mode inprocess  直调 backend/services（真实线程 + 进程内 GATE_LOCK + 多连接 SQLite），
                    并做同名锁互斥探针；零第三方依赖。
  --mode http       走真实 HTTP 栈（登录会话 + uvicorn + Starlette + 409 同票契约）。
                    给 --base-url 则打已有服务；不给则自启 uvicorn 子进程（需带 starlette/uvicorn
                    的解释器，例如 /tmp/ddvenv/bin/python）。
  --mode both       先 inprocess 再 http 自启。

用法：
  python scripts/race_dd_det_sig_05.py --mode inprocess
  python scripts/race_dd_det_sig_05.py --mode http --base-url http://127.0.0.1:12924
  python scripts/race_dd_det_sig_05.py --mode http            # 自启临时服务
  python scripts/race_dd_det_sig_05.py --mode both --json-out /tmp/race05.json

退出码：全部检查通过 0，否则 1。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import http.client
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BONE = "drydock-05-在押禁签适航闸"
LOCK_NAME = "race_dd_det_sig_05"
P6_TARGET = 110
P6_REQUESTS_DEFAULT = 128
PAIRS_DEFAULT = 12
ACTOR = "race_dd_det_sig_05"

SCRIPT_DIR = Path(__file__).resolve().parent
WORKSPACE = SCRIPT_DIR.parents[0]
BACKEND_DIR = WORKSPACE / "backend"


# ---------------------------------------------------------------------------
# 检查记录
# ---------------------------------------------------------------------------

class Checks:
    def __init__(self) -> None:
        self.items: list[dict] = []
        self._lock = threading.Lock()

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        rec = {"name": name, "ok": bool(ok), "detail": str(detail)}
        with self._lock:
            self.items.append(rec)
        mark = "✅" if ok else "⛔"
        print(f"  {mark} {name}" + (f" —— {detail}" if detail and not ok else (f"（{detail}）" if detail else "")))
        return bool(ok)

    @property
    def passed(self) -> bool:
        return all(c["ok"] for c in self.items)

    def failures(self) -> list[dict]:
        return [c for c in self.items if not c["ok"]]


# ---------------------------------------------------------------------------
# 后端抽象：inprocess
# ---------------------------------------------------------------------------

class InProcessBackend:
    """直调服务层：真实线程争用进程内同名 RLock 与 SQLite。"""

    name = "inprocess"

    def __init__(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="dd-race-ip-")
        os.environ["DRYDOCK_DATA"] = self.tmp_dir
        if str(BACKEND_DIR) not in sys.path:
            sys.path.insert(0, str(BACKEND_DIR))
        import db  # noqa: F401  （必须在 DRYDOCK_DATA 设置后首次导入）
        import seed
        db.DB_PATH.unlink(missing_ok=True)
        seed.seed_data()
        from services import detention_box, seaworth_cert, ship_registry

        self.db = db
        self.detention_box = detention_box
        self.seaworth_cert = seaworth_cert
        self.ship_registry = ship_registry

    def create_ship(self, name: str, imo: str) -> dict:
        return self.ship_registry.create_ship(
            {
                "imo_code": imo,
                "ship_name": name,
                "ship_type": "散货船",
                "gross_tonnage": 18000.0,
                "flag_state": "中国",
            },
            ACTOR,
        )

    def place_vault(self, ship_id: int, tag: str, reason: str) -> dict:
        return self.detention_box.place_in_vault(
            {"ship_id": ship_id, "vault_tag": tag, "reason": reason, "held_items": "适航证正本;坞检快照表"},
            ACTOR,
        )

    def create_draft(self, ship_id: int, cert_no: str) -> dict:
        return self.seaworth_cert.create_draft(
            {"ship_id": ship_id, "cert_no": cert_no, "remarks": "race_dd_det_sig_05 夹具草案"},
            ACTOR,
        )

    def release(self, vault_id: int) -> dict:
        return self.detention_box.release_vault_item(int(vault_id), ACTOR)

    def issue(self, draft_id: int, formal_no: str) -> dict:
        try:
            row = self.seaworth_cert.issue_formal_from_draft(int(draft_id), formal_no, ACTOR)
            return {"outcome": "issued", "cert_no": row.get("cert_no"), "ticket": None, "error": None}
        except self.detention_box.DetentionGateRejected as exc:
            return {"outcome": "rejected", "cert_no": None, "ticket": exc.ticket, "error": None}
        except Exception as exc:  # noqa: BLE001  争用脚本要把任何外泄异常记为 error
            return {"outcome": "error", "cert_no": None, "ticket": None,
                    "error": f"{type(exc).__name__}: {exc}"}

    def formal_certs(self, ship_id: int) -> list[dict]:
        return [c for c in self.seaworth_cert.list_certificates(int(ship_id)) if c.get("status") == "正式"]

    def shadows(self, ship_id: int) -> list[dict]:
        return self.detention_box.list_shadows(int(ship_id))

    def active_hold_tag(self, ship_id: int) -> str | None:
        hold = self.detention_box.active_hold(int(ship_id))
        return hold.get("vault_tag") if hold else None

    def ship_status(self, ship_id: int) -> str:
        return self.ship_registry.get_ship(int(ship_id)).get("dock_status") or ""

    def gate_read_set(self) -> dict:
        return self.detention_box.gate_read_set()

    def reconcile(self) -> dict:
        return self.detention_box.reconcile_shadows(ACTOR)

    def lock_probe(self, checks: Checks) -> None:
        lock = self.detention_box.GATE_LOCK
        checks.check("闸锁常量名 == race_dd_det_sig_05",
                    self.detention_box.GATE_LOCK_NAME == LOCK_NAME,
                    self.detention_box.GATE_LOCK_NAME)
        checks.check("闸锁为可重入锁 RLock", isinstance(lock, type(threading.RLock())))
        got = lock.acquire(blocking=True, timeout=5)
        probe: dict[str, object] = {}

        def worker_try() -> None:
            probe["contended"] = lock.acquire(blocking=False)

        t = threading.Thread(target=worker_try)
        t.start()
        t.join(timeout=5)
        checks.check("主线程持锁时他线程非阻塞抢锁失败（互斥）",
                     got and probe.get("contended") is False and not t.is_alive(),
                     f"acquire={got}, worker={probe.get('contended')}")
        lock.release()  # 持有者同线程释放

        def worker_acq_rel() -> None:
            ok = lock.acquire(blocking=False)
            probe["free"] = ok
            if ok:
                lock.release()  # RLock 所有权：获取者同线程释放

        t2 = threading.Thread(target=worker_acq_rel)
        t2.start()
        t2.join(timeout=5)
        checks.check("锁释放后他线程可获取并同线程释放",
                     not t2.is_alive() and probe.get("free") is True, str(probe))
        checks.check("锁归还后主线程可立即获取", lock.acquire(blocking=False))
        lock.release()


# ---------------------------------------------------------------------------
# 后端抽象：HTTP（stdlib only）
# ---------------------------------------------------------------------------

class HttpClient:
    """最小 HTTP/JSON 客户端：每请求新连接 + 显式会话 Cookie，线程安全。"""

    def __init__(self, base_url: str) -> None:
        parsed = urllib.parse.urlparse(base_url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self.scheme = parsed.scheme
        self.cookie: str | None = None

    def _connection(self) -> http.client.HTTPConnection:
        if self.scheme == "https":
            return http.client.HTTPSConnection(self.host, self.port, timeout=120)
        return http.client.HTTPConnection(self.host, self.port, timeout=120)

    def login(self, username: str = "dispatcher", password: str = "drydock") -> None:
        body = urllib.parse.urlencode({"username": username, "password": password}).encode("utf-8")
        conn = self._connection()
        try:
            conn.request("POST", "/login", body=body,
                         headers={"Content-Type": "application/x-www-form-urlencoded"})
            resp = conn.getresponse()
            resp.read()
            set_cookie = resp.getheader("Set-Cookie") or ""
        finally:
            conn.close()
        match = re.search(r"(?:^|;\s*)session=([^;]+)", set_cookie)
        if not match:
            raise RuntimeError(f"HTTP 登录未取得 session cookie（status 见服务端）：{set_cookie[:120]}")
        self.cookie = "session=" + match.group(1)

    def request(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        headers = {"Cookie": self.cookie or ""}
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        conn = self._connection()
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
        finally:
            conn.close()
        if not raw:
            return status, {}
        try:
            return status, json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return status, {"_raw": raw.decode("utf-8", "replace")[:500]}

    def get(self, path: str) -> tuple[int, dict]:
        return self.request("GET", path)

    def post(self, path: str, payload: dict | None = None) -> tuple[int, dict]:
        return self.request("POST", path, payload if payload is not None else {})


class HttpBackend:
    name = "http"

    def __init__(self, base_url: str) -> None:
        self.client = HttpClient(base_url)
        self.client.login()

    def _item(self, status: int, data: dict, what: str) -> dict:
        if status not in (200, 201) or not data.get("item"):
            raise RuntimeError(f"HTTP {what} 失败 status={status} body={json.dumps(data, ensure_ascii=False)[:300]}")
        return data["item"]

    def create_ship(self, name: str, imo: str) -> dict:
        status, data = self.client.post("/api/ships", {
            "imo_code": imo, "ship_name": name, "ship_type": "散货船",
            "gross_tonnage": 18000.0, "flag_state": "中国",
        })
        return self._item(status, data, "create_ship")

    def place_vault(self, ship_id: int, tag: str, reason: str) -> dict:
        status, data = self.client.post("/api/vault", {
            "ship_id": ship_id, "vault_tag": tag, "reason": reason,
            "held_items": "适航证正本;坞检快照表",
        })
        return self._item(status, data, "place_vault")

    def create_draft(self, ship_id: int, cert_no: str) -> dict:
        status, data = self.client.post("/api/certificates/draft", {
            "ship_id": ship_id, "cert_no": cert_no, "remarks": "race_dd_det_sig_05 夹具草案",
        })
        return self._item(status, data, "create_draft")

    def release(self, vault_id: int) -> dict:
        status, data = self.client.post(f"/api/vault/{int(vault_id)}/release", {})
        return self._item(status, data, "release")

    def issue(self, draft_id: int, formal_no: str) -> dict:
        try:
            status, data = self.client.post(
                f"/api/certificates/draft/{int(draft_id)}/issue", {"cert_no": formal_no})
        except Exception as exc:  # noqa: BLE001  连接级异常也算 error 结局
            return {"outcome": "error", "cert_no": None, "ticket": None,
                    "error": f"{type(exc).__name__}: {exc}"}
        if status == 200 and data.get("ok"):
            return {"outcome": "issued", "cert_no": (data.get("item") or {}).get("cert_no"),
                    "ticket": None, "error": None}
        if status == 409 and data.get("ticket"):
            return {"outcome": "rejected", "cert_no": None, "ticket": data["ticket"],
                    "error": None}
        return {"outcome": "error", "cert_no": None, "ticket": data.get("ticket"),
                "error": f"HTTP {status}: {data.get('error') or data.get('_raw') or ''}"}

    def formal_certs(self, ship_id: int) -> list[dict]:
        _s, data = self.client.get(f"/api/certificates?ship_id={int(ship_id)}")
        return [c for c in data.get("items", []) if c.get("status") == "正式"]

    def shadows(self, ship_id: int) -> list[dict]:
        _s, data = self.client.get(f"/api/vault/shadows?ship_id={int(ship_id)}")
        return data.get("items", [])

    def active_hold_tag(self, ship_id: int) -> str | None:
        _s, data = self.client.get(f"/api/vault?ship_id={int(ship_id)}")
        for v in data.get("items", []):
            if v.get("status") == "扣留中":
                return v.get("vault_tag")
        return None

    def ship_status(self, ship_id: int) -> str:
        status, data = self.client.get(f"/api/ships/{int(ship_id)}")
        if status != 200:
            return ""
        return data.get("dock_status") or ""

    def gate_read_set(self) -> dict:
        _s, data = self.client.get("/api/vault/gate-status")
        return data

    def reconcile(self) -> dict:
        status, data = self.client.post("/api/vault/reconcile", {})
        if status != 200 or not data.get("report"):
            raise RuntimeError(f"HTTP reconcile 失败 status={status} body={json.dumps(data, ensure_ascii=False)[:300]}")
        return data["report"]

    def lock_probe(self, checks: Checks) -> None:
        checks.check("HTTP 模式闸读集上报同锁名 race_dd_det_sig_05",
                     self.gate_read_set().get("lock_name") == LOCK_NAME, LOCK_NAME)


# ---------------------------------------------------------------------------
# 场景
# ---------------------------------------------------------------------------

def run_p6(be, checks: Checks, tag: str, p6: int, target: int) -> dict:
    print(f"\n[场景一] 命名海岚夹具 · P6 压迫 {p6} 并发签发（目标阈值 > {target}）")
    ship = be.create_ship(f"海岚号-RACE-P6-{tag}", f"9005069-RP{tag[-8:]}")
    vault_tag = f"VAULT-HL-RACE-P6-{tag}"
    vault = be.place_vault(ship["id"], vault_tag,
                           f"race_dd_det_sig_05 P6 压迫：{p6} 并发抢同锁；海岚号在押禁签")
    draft = be.create_draft(ship["id"], f"SWC-HL-RACE-P6-{tag}-DR")

    barrier = threading.Barrier(p6)
    results: list[dict] = []
    rlock = threading.Lock()

    def attempt(i: int) -> None:
        barrier.wait()
        out = be.issue(draft["id"], f"SWC-HL-RACE-P6-{tag}-FM-{i:03d}")
        with rlock:
            results.append(out)

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=p6) as pool:
        list(pool.map(attempt, range(p6)))
    elapsed = time.time() - t0

    counts = Counter(r["outcome"] for r in results)
    checks.check(f"P6 并发数 {p6} 严格大于目标 {target}", p6 > target, f"{p6} > {target}")
    checks.check("P6 结局计数：rejected=%d issued=%d error=%d（要求全拒、零成功、零异常）"
                 % (counts["rejected"], counts["issued"], counts["error"]),
                 counts.get("rejected") == p6 and counts.get("issued", 0) == 0 and counts.get("error", 0) == 0,
                 dict(counts))

    tickets = [r["ticket"] for r in results if r["outcome"] == "rejected"]
    bad_tickets = []
    for t in tickets:
        if not t:
            bad_tickets.append("missing-ticket")
            continue
        reasons = t.get("reject_reason_cn") or ""
        if not (t.get("gate") == BONE
                and t.get("detention_chip") == "在押"
                and t.get("chip_kind") == "detained"
                and t.get("vault_tag") == vault_tag
                and t.get("ship_name") and "海岚" in t["ship_name"]
                and "扣留" in reasons and "禁签" in reasons and "释押" in reasons
                and t.get("shadow_fingerprint")):
            bad_tickets.append(t.get("vault_tag") or "ticket-shape")
    checks.check("每张拒票同票交接：骨签+在押芯片+海岚船名+中文拒因(扣留/禁签/释押)+影指纹",
                 len(bad_tickets) == 0 and len(tickets) == p6,
                 f"tickets={len(tickets)} bad={len(bad_tickets)} 样例={bad_tickets[:3]}")

    formal = be.formal_certs(ship["id"])
    checks.check("释押前正式表零增（P6 后无任何正式行）", len(formal) == 0, f"formal_rows={len(formal)}")

    shadows = be.shadows(ship["id"])
    fps = [s.get("fingerprint") for s in shadows]
    checks.check("旁路影账单列且数量 ≥ 并发数、指纹唯一",
                 len(shadows) >= p6 and len(set(fps)) == len(fps) and all(fps),
                 f"shadows={len(shadows)} unique={len(set(fps))}")

    ticket_fps = {t.get("shadow_fingerprint") for t in tickets if t}
    missing = ticket_fps - set(fps)
    checks.check("拒票内指纹与旁路账册一一对应（同事务双写）", not missing and len(ticket_fps) == p6,
                 f"ticket_fps={len(ticket_fps)} missing={len(missing)}")

    gs = be.gate_read_set()
    detained_ids = {int(d.get("ship_id")) for d in gs.get("detained", [])}
    checks.check("闸读集锁名 == race_dd_det_sig_05 且在押集合含本夹具海岚",
                 gs.get("lock_name") == LOCK_NAME and int(ship["id"]) in detained_ids,
                 f"lock={gs.get('lock_name')} detained_ids={sorted(detained_ids)[:8]}…")

    print(f"    P6 并发段耗时 {elapsed:.1f}s；计数 {dict(counts)}；旁影 {len(shadows)} 枚")
    return {"ship_id": ship["id"], "vault_tag": vault_tag, "draft_id": draft["id"],
            "counts": dict(counts), "shadows": len(shadows), "elapsed": round(elapsed, 2)}


def run_pairs(be, checks: Checks, tag: str, pairs: int) -> dict:
    print(f"\n[场景二] {pairs} 组『释押 × 签发』屏障并发对打（抢同一闸锁）")
    issued_groups = 0
    rejected_groups = 0
    error_groups = 0
    group_records = []

    for i in range(pairs):
        suffix = f"{tag}-{i:02d}"
        imo = f"900506{i:02d}-R{suffix[-10:]}"
        ship = be.create_ship(f"竞用海岚RACE{tag}{i:02d}", imo)
        vault_tag = f"VAULT-RACE-{tag}-{i:02d}"
        vault = be.place_vault(ship["id"], vault_tag, f"释押×签发争用对打第 {i} 组")
        draft = be.create_draft(ship["id"], f"SWC-RACE-{tag}-{i:02d}-DR")
        cert_no = f"SWC-RACE-{tag}-{i:02d}-FM"

        barrier = threading.Barrier(2)
        box: dict = {}

        def release_worker() -> None:
            barrier.wait()
            try:
                row = be.release(vault["id"])
                box["release_ok"] = bool(row and row.get("status") == "已释放")
                box["release_err"] = None
            except Exception as exc:  # noqa: BLE001
                box["release_ok"] = False
                box["release_err"] = f"{type(exc).__name__}: {exc}"

        def issue_worker() -> None:
            barrier.wait()
            box["issue"] = be.issue(draft["id"], cert_no)

        t1 = threading.Thread(target=release_worker, name=f"release-{i}")
        t2 = threading.Thread(target=issue_worker, name=f"issue-{i}")
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        if t1.is_alive() or t2.is_alive():
            checks.check(f"第{i}组双线程 30s 内结束（无死锁）", False, "thread alive after join")
            continue

        rel_ok = bool(box.get("release_ok"))
        iss = box.get("issue") or {"outcome": "error", "error": "issue worker 无结局"}
        res = iss.get("outcome")
        group_records.append({"i": i, "release_ok": rel_ok, "issue": res, "error": iss.get("error"),
                              "release_err": box.get("release_err")})

        if not checks.check(f"第{i:02d}组释押成功（{vault_tag}）", rel_ok, box.get("release_err") or ""):
            error_groups += 1
            continue
        if res == "error":
            error_groups += 1
            checks.check(f"第{i:02d}组签发无异常外泄", False, iss.get("error") or "")
            continue

        formal = be.formal_certs(ship["id"])
        hold_tag = be.active_hold_tag(ship["id"])
        if res == "rejected":
            rejected_groups += 1
            has_shadow = any(s.get("shadow_kind") == "拒签旁影" for s in be.shadows(ship["id"]))
            checks.check(f"第{i:02d}组拒回：正式表零增且有拒签旁影",
                         len(formal) == 0 and has_shadow,
                         f"formal={len(formal)} shadow={has_shadow}")
        elif res == "issued":
            issued_groups += 1
            status = be.ship_status(ship["id"])
            checks.check(f"第{i:02d}组放行：恰一条正式行、最终无在押匣、船态适航待证",
                         len(formal) == 1 and hold_tag is None and status == "适航待证",
                         f"formal={len(formal)} hold={hold_tag} status={status}")
        else:
            error_groups += 1
            checks.check(f"第{i:02d}组结局合法", False, f"unknown outcome {res}")

    checks.check(f"结局总数守恒：issued({issued_groups}) + rejected({rejected_groups}) + error({error_groups}) = {pairs}",
                 issued_groups + rejected_groups + error_groups == pairs and error_groups == 0,
                 f"issued={issued_groups} rejected={rejected_groups} error={error_groups}")
    print(f"    对打结局：放行 {issued_groups} 组 / 拒回 {rejected_groups} 组 / 异常 {error_groups} 组")
    return {"pairs": pairs, "issued": issued_groups, "rejected": rejected_groups,
            "error": error_groups, "groups": group_records}


def run_reconcile(be, checks: Checks, tag: str, p6_info: dict) -> dict:
    print("\n[场景三] 同事务双写联查影子对账 -05（正式轨 × 旁路轨，不并轨）")
    report = be.reconcile()
    checks.check("对账报告骨签一致", report.get("bone") == BONE or report.get("gate") == BONE,
                 str(report.get("bone")))
    checks.check("对账报告锁名一致 race_dd_det_sig_05", report.get("lock_name") == LOCK_NAME,
                 str(report.get("lock_name")))
    checks.check("联查禁并轨：tracks_merged is False", report.get("tracks_merged") is False,
                 f"tracks_merged={report.get('tracks_merged')}")
    checks.check("对账假绿红线：fake_green is False", report.get("fake_green") is False,
                 ";".join(report.get("fake_green_reasons") or []))
    fp_set = report.get("fingerprint_set") or []
    checks.check("对账指纹集非空且为列表", isinstance(fp_set, list) and len(fp_set) > 0, f"n={len(fp_set)}")

    bad_verdict = [r for r in report.get("bypass_track", [])
                   if "可签" in (r.get("reconcile_verdict") or "")]
    checks.check("乙线红线：旁路轨无『在押影误标可签』裁决", len(bad_verdict) == 0,
                 f"bad_rows={len(bad_verdict)}")

    # P6 海岚从未释押：其 128 枚拒签旁影对账后必须仍是『在押禁签-已拦截』。
    p6_sid = p6_info["ship_id"]
    p6_shadows = be.shadows(p6_sid)
    active_blocked = [s for s in p6_shadows if s.get("reconcile_verdict") == "在押禁签-已拦截"]
    checks.check("P6 在押海岚的旁影裁决全部为『在押禁签-已拦截』（未被假绿翻成可签）",
                 len(active_blocked) >= p6_info["shadows"] and len(p6_shadows) >= p6_info["shadows"],
                 f"blocked={len(active_blocked)} total={len(p6_shadows)}")

    summary = report.get("summary") or {}
    checks.check("对账 summary 含 anomalies/shadows/fake_green 计数",
                 "anomalies" in summary and "shadows" in summary and "fake_green" in summary,
                 json.dumps(summary, ensure_ascii=False)[:200])
    print(f"    对账摘要：{json.dumps(summary, ensure_ascii=False)}")
    return report


# ---------------------------------------------------------------------------
# HTTP 自启服务
# ---------------------------------------------------------------------------

def pick_free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def wait_for_http(url: str, timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            parsed = urllib.parse.urlparse(url)
            conn = http.client.HTTPConnection(parsed.hostname, parsed.port or 80, timeout=3)
            conn.request("GET", "/login")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            if resp.status in (200, 303, 302):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def spawn_server() -> tuple[subprocess.Popen, str, tempfile.TemporaryDirectory]:
    port = pick_free_port()
    data_dir = tempfile.TemporaryDirectory(prefix="dd-race-http-")
    env = dict(os.environ)
    env["DRYDOCK_DATA"] = data_dir.name
    env.setdefault("DRYDOCK_SESSION_SECRET", "race-dd-det-sig-05-ephemeral")
    cmd = [sys.executable, "-m", "uvicorn", "main:app",
           "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"]
    proc = subprocess.Popen(cmd, cwd=str(BACKEND_DIR), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base_url = f"http://127.0.0.1:{port}"
    if not wait_for_http(base_url):
        try:
            out = proc.stdout.read(4000).decode("utf-8", "replace") if proc.stdout else ""
        except Exception:  # noqa: BLE001
            out = ""
        proc.terminate()
        raise RuntimeError(f"uvicorn 自启失败（{cmd[0]}）。输出尾部：\n{out}")
    return proc, base_url, data_dir


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def run_suite(be, mode: str, args, tag: str) -> dict:
    checks = Checks()
    print("=" * 78)
    print(f"race_dd_det_sig_05 · 骨签 {BONE}")
    print(f"模式={mode} P6={args.p6}（目标>{args.target}） 对打组={args.pairs} tag={tag}")
    print("=" * 78)

    if mode == "inprocess":
        be.lock_probe(checks)
    else:
        be.lock_probe(checks)

    t_start = time.time()
    p6_info = run_p6(be, checks, tag, args.p6, args.target)
    pair_info = run_pairs(be, checks, tag, args.pairs)
    report = run_reconcile(be, checks, tag, p6_info)
    elapsed = time.time() - t_start

    result = {
        "bone": BONE,
        "lock_name": LOCK_NAME,
        "script": "scripts/race_dd_det_sig_05.py",
        "mode": mode,
        "tag": tag,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "p6": {"requests": args.p6, "target": args.target, "info": p6_info},
        "pairs": pair_info,
        "reconcile_summary": report.get("summary"),
        "checks": checks.items,
        "failed": checks.failures(),
        "elapsed_seconds": round(elapsed, 2),
        "self_check": "通过" if checks.passed else "失败",
    }

    print("\n" + "=" * 78)
    print(f"检查合计 {len(checks.items)} 项，通过 {sum(1 for c in checks.items if c['ok'])}，"
          f"失败 {len(checks.failures())}")
    if checks.passed:
        print(f"耗时自检：通过（race 全场景 {elapsed:.1f}s；P6 {args.p6} > 目标 {args.target}；"
              f"12 组对打守恒；同票/零增/指纹/不并轨/无假绿全部成立）")
    else:
        print("耗时自检：失败 —— 以下检查未过：")
        for c in checks.failures():
            print(f"  ⛔ {c['name']} —— {c['detail']}")
    print("=" * 78)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="drydock-05 race_dd_det_sig_05 并发双请求脚本")
    parser.add_argument("--mode", choices=["inprocess", "http", "both"], default="inprocess")
    parser.add_argument("--base-url", default=None, help="http 模式下已有服务地址；缺省则自启 uvicorn")
    parser.add_argument("--p6", type=int, default=P6_REQUESTS_DEFAULT, help="P6 并发请求数（默认 128，须 >110）")
    parser.add_argument("--target", type=int, default=P6_TARGET, help="P6 压迫目标阈值（默认 110）")
    parser.add_argument("--pairs", type=int, default=PAIRS_DEFAULT, help="释押×签发屏障对打组数（默认 12）")
    parser.add_argument("--json-out", default=None, help="把结构化报告写入该 JSON 文件")
    args = parser.parse_args(argv)

    tag = time.strftime("%m%d%H%M%S") + "-" + socket.gethostname()[-4:]
    results: list[dict] = []
    server_proc = None
    data_dir = None

    try:
        if args.mode in ("inprocess", "both"):
            print("\n########## 后端一：inprocess（服务层直调 + 真实线程争用） ##########")
            be_ip = InProcessBackend()
            results.append(run_suite(be_ip, "inprocess", args, tag))

        if args.mode == "http" or args.mode == "both":
            if args.base_url:
                base_url = args.base_url.rstrip("/")
                print(f"\n########## 后端二：http（已有服务 {base_url}） ##########")
                be_http = HttpBackend(base_url)
            else:
                print("\n########## 后端二：http（自启 uvicorn 临时服务） ##########")
                server_proc, base_url, data_dir = spawn_server()
                print(f"  uvicorn 已启动：{base_url}（DRYDOCK_DATA={data_dir.name}）")
                be_http = HttpBackend(base_url)
            results.append(run_suite(be_http, "http", args, tag))
    finally:
        if server_proc is not None:
            server_proc.terminate()
            try:
                server_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server_proc.kill()
            if data_dir is not None:
                data_dir.cleanup()

    overall_ok = all(r["self_check"] == "通过" for r in results)
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({"bone": BONE, "lock_name": LOCK_NAME, "tag": tag,
                        "results": results, "overall": "通过" if overall_ok else "失败"},
                       ensure_ascii=False, indent=2),
            encoding="utf-8")
        print(f"\n结构化报告已写入 {args.json_out}")

    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
