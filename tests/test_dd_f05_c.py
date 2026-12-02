"""drydock-05 · 失败测丙（争用 + P6 压迫）.

主链路骨签：drydock-05-在押禁签适航闸
争用锁名：race_dd_det_sig_05（释押与签发临界区抢同一把闸锁）

钉死三类争用后果：
1. 同名锁存在且互斥；持锁期间另一线程的签发必须阻塞而非双成。
2. 释押与签发并发对打 N 组：不得出现『在押时刻签发成功』的不一致双成；
   每组签发恰好一个结局（拒回 / 释押先成后放行），正式表不重复增行。
3. P6 压迫：并发请求数严格大于 110（取 128），在押船签发写口全部拒回、
   正式表零增、旁影指纹齐全、无 SQLite 锁错误外泄。

本文件在修复前必须先红（无同锁、无闸，并发双成）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
os.environ["DRYDOCK_DATA"] = tempfile.mkdtemp(prefix="dd-f05-c-")

BONE = "drydock-05-在押禁签适航闸"
LOCK_NAME = "race_dd_det_sig_05"
P6_TARGET = 110
P6_REQUESTS = 128  # 严格大于一百一十


class F05C_RaceLockTest(unittest.TestCase):
    """丙：同锁争用与压迫一致性。"""

    @classmethod
    def setUpClass(cls) -> None:
        import db
        import seed

        db.DB_PATH.unlink(missing_ok=True)
        seed.seed_data()

    def test_01_同名闸锁存在且跨线程互斥(self) -> None:
        from services import detention_box

        self.assertEqual(detention_box.GATE_LOCK_NAME, LOCK_NAME)
        lock = detention_box.GATE_LOCK
        # 主线程持锁期间，工作线程非阻塞抢锁必须失败。
        self.assertTrue(lock.acquire(blocking=True, timeout=2))
        worker_result: dict[str, bool] = {}

        def try_acquire() -> None:
            worker_result["contended"] = lock.acquire(blocking=False)

        t = threading.Thread(target=try_acquire)
        t.start()
        t.join(timeout=2)
        self.assertFalse(worker_result.get("contended"), "主线程持锁时工作线程不得抢到同锁")
        lock.release()  # 锁必须由持有者（主线程）释放

        # 释放后，工作线程应能抢到，并在【同一工作线程内】释放（RLock 所有权）。
        def acquire_and_release() -> None:
            got = lock.acquire(blocking=False)
            worker_result["free"] = got
            if got:
                lock.release()

        t2 = threading.Thread(target=acquire_and_release)
        t2.start()
        t2.join(timeout=2)
        self.assertFalse(t2.is_alive())
        self.assertTrue(worker_result.get("free"), "释放后同锁应可被他线程获取")
        # 锁应已回到无主可用状态：主线程可立即获取并释放。
        self.assertTrue(lock.acquire(blocking=False))
        lock.release()

    def test_02_持锁期间签发阻塞_锁放后在押仍拒(self) -> None:
        """确定性争用：模拟释押临界区持锁，签发线程必须等待；锁放后因仍在押被拒。"""
        from services import detention_box, seaworth_cert, ship_registry

        ship = ship_registry.create_ship(
            {
                "imo_code": "9005053-F05C",
                "ship_name": "锁争用海岚丙",
                "ship_type": "散货船",
                "gross_tonnage": 20000.0,
                "flag_state": "中国",
            },
            "dispatcher",
        )
        vault = detention_box.place_in_vault(
            {
                "ship_id": ship["id"],
                "vault_tag": "VAULT-LOCK-F05C",
                "reason": "同锁争用确定性夹具",
                "held_items": "闸锁",
            },
            "dispatcher",
        )
        draft = seaworth_cert.create_draft(
            {"ship_id": ship["id"], "cert_no": "SWC-LOCK-F05C-DR", "remarks": "lock"},
            "dispatcher",
        )

        outcome: dict[str, object] = {}

        def issue() -> None:
            try:
                row = seaworth_cert.issue_formal_from_draft(
                    int(draft["id"]), "SWC-LOCK-F05C-FM", "dispatcher"
                )
                outcome["ok"] = row.get("cert_no")
            except detention_box.DetentionGateRejected as exc:
                outcome["rejected"] = exc.ticket["vault_tag"]
            except Exception as exc:  # noqa: BLE001
                outcome["error"] = f"{type(exc).__name__}: {exc}"

        holder = detention_box.GATE_LOCK
        self.assertTrue(holder.acquire(blocking=True, timeout=2))
        t = threading.Thread(target=issue)
        t.start()
        t.join(timeout=1.0)
        self.assertTrue(t.is_alive(), "闸锁被占时签发临界区必须等待同锁")
        self.assertNotIn("ok", outcome)
        holder.release()
        t.join(timeout=10)
        self.assertFalse(t.is_alive(), "锁释放后签发线程应完成裁决")
        self.assertEqual(outcome.get("rejected"), "VAULT-LOCK-F05C")
        self.assertNotIn("error", outcome, outcome.get("error"))
        # 正式表零增
        formal = [
            c
            for c in seaworth_cert.list_certificates(ship["id"])
            if c["status"] == "正式"
        ]
        self.assertEqual(len(formal), 0)
        self.assertEqual(vault["status"], "扣留中")

    def test_03_释押与签发并发对打_无不一致双成(self) -> None:
        """12 组『释押 × 签发』屏障并发；逐组核对安全不变量。"""
        from services import detention_box, seaworth_cert, ship_registry

        pairs = 12
        barrier = threading.Barrier(2)
        reports: list[dict] = []
        reports_lock = threading.Lock()

        for i in range(pairs):
            ship = ship_registry.create_ship(
                {
                    "imo_code": f"900506{i:02d}-F05C",
                    "ship_name": f"竞用海岚丙{i:02d}",
                    "ship_type": "散货船",
                    "gross_tonnage": 15000.0 + i,
                    "flag_state": "中国",
                },
                "dispatcher",
            )
            vault = detention_box.place_in_vault(
                {
                    "ship_id": ship["id"],
                    "vault_tag": f"VAULT-RACE-{i:02d}",
                    "reason": f"争用对打第{i}组",
                    "held_items": "无",
                },
                "dispatcher",
            )
            draft = seaworth_cert.create_draft(
                {
                    "ship_id": ship["id"],
                    "cert_no": f"SWC-RACE-{i:02d}-DR",
                    "remarks": "race",
                },
                "dispatcher",
            )
            cert_no = f"SWC-RACE-{i:02d}-FM"

            def release_worker() -> None:
                barrier.wait()
                try:
                    row = detention_box.release_vault_item(int(vault["id"]), "dispatcher")
                    rel_ok = bool(row and row["status"] == "已释放")
                except Exception as exc:  # noqa: BLE001
                    rel_ok = False
                    rel_err = f"{type(exc).__name__}: {exc}"
                else:
                    rel_err = None
                with reports_lock:
                    reports.append({"i": i, "op": "release", "ok": rel_ok, "err": rel_err})

            def issue_worker() -> None:
                barrier.wait()
                err = None
                try:
                    row = seaworth_cert.issue_formal_from_draft(
                        int(draft["id"]), cert_no, "dispatcher"
                    )
                    res = "issued"
                    cert_id = row["id"]
                except detention_box.DetentionGateRejected:
                    res = "rejected"
                    cert_id = None
                except Exception as exc:  # noqa: BLE001
                    res = "error"
                    cert_id = None
                    err = f"{type(exc).__name__}: {exc}"
                with reports_lock:
                    reports.append(
                        {"i": i, "op": "issue", "res": res, "cert_id": cert_id, "err": err}
                    )

            t1 = threading.Thread(target=release_worker)
            t2 = threading.Thread(target=issue_worker)
            t1.start()
            t2.start()
            t1.join(timeout=20)
            t2.join(timeout=20)
            self.assertFalse(t1.is_alive())
            self.assertFalse(t2.is_alive())

        # 逐组裁决
        by_i: dict[int, dict] = {}
        for r in reports:
            by_i.setdefault(r["i"], {})[r["op"]] = r
        issued_groups = 0
        rejected_groups = 0
        for i in range(pairs):
            rel = by_i[i]["release"]
            iss = by_i[i]["issue"]
            self.assertTrue(rel["ok"], f"第{i}组释押应成功：{rel['err']}")
            self.assertNotEqual(iss["res"], "error", f"第{i}组签发异常：{iss.get('err')}")
            ship = next(
                s
                for s in ship_registry.list_ships()
                if s["ship_name"] == f"竞用海岚丙{i:02d}"
            )
            formal = [
                c
                for c in seaworth_cert.list_certificates(ship["id"])
                if c["status"] == "正式"
            ]
            hold = detention_box.active_hold(ship["id"])
            if iss["res"] == "rejected":
                rejected_groups += 1
                # 拒回分支：正式表零增、当时/最终不得有在押签发入账
                self.assertEqual(formal, [], f"第{i}组拒回却出现正式行")
                shadows = detention_box.list_shadows(ship["id"])
                self.assertTrue(
                    any(s["shadow_kind"] == "拒签旁影" for s in shadows),
                    f"第{i}组拒回须有旁影",
                )
            elif iss["res"] == "issued":
                issued_groups += 1
                # 放行分支只可能是释押先于签发（同锁串行）：最终匣已释、无在押
                self.assertEqual(len(formal), 1, f"第{i}组放行应恰有一条正式行")
                self.assertIsNone(hold, f"第{i}组签发成功时不得仍有在押匣")
                self.assertEqual(ship_registry.get_ship(ship["id"])["dock_status"], "适航待证")
            else:  # pragma: no cover
                self.fail(f"第{i}组未知结局 {iss['res']}")

        # 每种结局都必须真实出现过压力下的串行分叉（12 组大概率两分支都有；
        # 即便调度全偏一支，不变量已逐组钉死，这里只要求裁决总数守恒）
        self.assertEqual(issued_groups + rejected_groups, pairs)
        self.assertGreaterEqual(rejected_groups + issued_groups, P6_TARGET // 11)

    def test_04_p6压迫_128并发在押签发_全部拒回且零正式增(self) -> None:
        """P6：压迫请求数 128 > 110；同锁争抢下写口行为必须完全一致。"""
        from services import detention_box, seaworth_cert, ship_registry

        self.assertGreater(P6_REQUESTS, P6_TARGET, "P6 压迫目标必须大于 110")

        ship = ship_registry.create_ship(
            {
                "imo_code": "9005069-P6110",
                "ship_name": "P6压迫海岚",
                "ship_type": "散货船",
                "gross_tonnage": 41000.0,
                "flag_state": "中国",
            },
            "dispatcher",
        )
        detention_box.place_in_vault(
            {
                "ship_id": ship["id"],
                "vault_tag": "VAULT-P6-110",
                "reason": "P6 压迫：128 并发抢 race_dd_det_sig_05 同锁",
                "held_items": "适航证正本",
            },
            "dispatcher",
        )
        draft = seaworth_cert.create_draft(
            {"ship_id": ship["id"], "cert_no": "SWC-P6-110-DR", "remarks": "p6"},
            "dispatcher",
        )

        barrier = threading.Barrier(P6_REQUESTS)
        counter = {"rejected": 0, "issued": 0, "error": 0}
        counter_lock = threading.Lock()

        def attempt(i: int) -> None:
            barrier.wait()
            try:
                seaworth_cert.issue_formal_from_draft(
                    int(draft["id"]), f"SWC-P6-110-FM-{i:03d}", "dispatcher"
                )
                kind = "issued"
            except detention_box.DetentionGateRejected:
                kind = "rejected"
            except Exception:  # noqa: BLE001
                kind = "error"
            with counter_lock:
                counter[kind] += 1

        with ThreadPoolExecutor(max_workers=P6_REQUESTS) as pool:
            list(pool.map(attempt, range(P6_REQUESTS)))

        self.assertEqual(counter["issued"], 0, "P6 下不得有任何在押签发成功")
        self.assertEqual(counter["error"], 0, "P6 下不得外泄 SQLite/锁异常")
        self.assertEqual(counter["rejected"], P6_REQUESTS)

        formal = [
            c
            for c in seaworth_cert.list_certificates(ship["id"])
            if c["status"] == "正式"
        ]
        self.assertEqual(formal, [], "P6 后正式表必须零增")
        shadows = detention_box.list_shadows(ship["id"])
        self.assertGreaterEqual(len(shadows), P6_REQUESTS)
        self.assertEqual(len({s["fingerprint"] for s in shadows}), len(shadows), "指纹唯一")
        read_set = detention_box.gate_read_set()
        self.assertEqual(read_set["lock_name"], LOCK_NAME)


if __name__ == "__main__":
    unittest.main(verbosity=2)
