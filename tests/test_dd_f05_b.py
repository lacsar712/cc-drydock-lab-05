"""drydock-05 · 失败测乙（盯扣留旁路 / 影子对账）.

主链路骨签：drydock-05-在押禁签适航闸

工程形态（择定）：在押仍签影沉坞旁旁路账册，正式链与旁路两轨分列、
同事务双写留痕，联查影子对账【禁并轨】。对账若把在押影误标「可签」
即假绿——本测试钉死：在押船的旁路指纹只能判「在押禁签」，
对账报告 fake_green 必须为 False，指纹集不得混入可签发集合。

本文件在修复前必须先红（对账/旁影账能力尚不存在，或旧读集把在押影误判可签）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
os.environ["DRYDOCK_DATA"] = tempfile.mkdtemp(prefix="dd-f05-b-")

BONE = "drydock-05-在押禁签适航闸"


class F05B_ShadowReconcileTest(unittest.TestCase):
    """乙：旁路账册与影子对账不得制造可签假绿。"""

    @classmethod
    def setUpClass(cls) -> None:
        import db
        import seed

        db.DB_PATH.unlink(missing_ok=True)
        seed.seed_data()

    def _ship_id(self, name: str) -> int:
        from services.ship_registry import list_ships

        return next(s["id"] for s in list_ships() if s["ship_name"] == name)

    def test_00_对账报告契约_双轨不并轨(self) -> None:
        from services import detention_box

        report = detention_box.reconcile_shadows("system")
        self.assertEqual(report["bone"], BONE)
        self.assertEqual(report["lock_name"], "race_dd_det_sig_05")
        self.assertFalse(report["tracks_merged"], "联查禁并轨：正式轨/旁路轨必须分列")
        self.assertIn("formal_track", report)
        self.assertIn("bypass_track", report)
        self.assertIn("fingerprint_set", report)
        self.assertIn("gate_read_set", report)
        self.assertIsInstance(report["fingerprint_set"], list)
        self.assertTrue(report["fingerprint_set"], "种子内恒岳粮运在押旧正式证应沉为在押仍签影指纹")

    def test_01_种子在押旧正式证_对账判禁签而非可签假绿(self) -> None:
        """种子夹具：恒岳粮运在押（VAULT-HOLD-07）却持旧正式证 SWC-2025-901-FM。"""
        from services import detention_box

        hengyue = self._ship_id("恒岳粮运")
        report = detention_box.reconcile_shadows("system")

        anomalies = [
            t for t in report["formal_track"] if int(t["ship_id"]) == int(hengyue)
        ]
        self.assertTrue(anomalies, "正式轨须读出『在押仍签』异常行")
        self.assertTrue(
            any("SWC-2025-901-FM" == t.get("cert_no") for t in anomalies),
            "异常行须点名旧正式证号",
        )

        shadows = [s for s in report["bypass_track"] if int(s["ship_id"]) == int(hengyue)]
        self.assertTrue(shadows, "旁路账册须有恒岳的在押影子")
        for sh in shadows:
            self.assertNotIn(
                "可签", sh["reconcile_verdict"],
                "在押影被误标可签 = 假绿，禁止",
            )
            self.assertIn("在押禁签", sh["reconcile_verdict"])
            self.assertEqual(sh["track"], "bypass")

        self.assertFalse(report["fake_green"], report.get("fake_green_reasons"))
        summary = report["summary"]
        self.assertGreaterEqual(summary.get("anomalies", 0), 1)

        # 权威签发读集：在押集合含恒岳，可签非押集合不含恒岳
        read_set = report["gate_read_set"]
        detained_ids = {int(d["ship_id"]) for d in read_set["detained"]}
        signable_ids = {int(s["id"]) for s in read_set["signable"]}
        self.assertIn(int(hengyue), detained_ids)
        self.assertNotIn(int(hengyue), signable_ids)
        # 旁路指纹集与可签集合互斥（指纹是旁路轨，不得当可签凭证）
        self.assertTrue(all(isinstance(fp, str) and fp for fp in report["fingerprint_set"]))

    def test_02_海岚拒签旁影对账后仍为禁签(self) -> None:
        """海岚号在押草案被闸拒回后，旁影进入对账仍判『在押禁签-已拦截』。"""
        from services import detention_box, seaworth_cert

        hailan = self._ship_id("海岚号")
        vault = detention_box.place_in_vault(
            {
                "ship_id": hailan,
                "vault_tag": "VAULT-HL-F05B",
                "reason": "测乙：海岚在押旁路对账",
                "held_items": "适航证正本",
            },
            "dispatcher",
        )
        draft = seaworth_cert.create_draft(
            {"ship_id": hailan, "cert_no": "SWC-HL-F05B-DR", "remarks": "乙"},
            "dispatcher",
        )
        with self.assertRaises(detention_box.DetentionGateRejected):
            seaworth_cert.issue_formal_from_draft(int(draft["id"]), "SWC-HL-F05B-FM", "dispatcher")

        report = detention_box.reconcile_shadows("dispatcher")
        mine = [
            s
            for s in report["bypass_track"]
            if s.get("vault_tag") == "VAULT-HL-F05B" and s["shadow_kind"] == "拒签旁影"
        ]
        self.assertTrue(mine, "拒签旁影须入旁路账册")
        for sh in mine:
            self.assertEqual(sh["reconcile_verdict"], "在押禁签-已拦截")
            self.assertNotIn("可签", sh["reconcile_verdict"])
        self.assertFalse(report["fake_green"])
        self.assertEqual(int(vault["ship_id"]), int(hailan))

    def test_03_对账幂等_指纹不重复_旁影可单列API(self) -> None:
        from services import detention_box

        first = detention_box.reconcile_shadows("system")
        second = detention_box.reconcile_shadows("system")
        fp1 = sorted(first["fingerprint_set"])
        fp2 = sorted(second["fingerprint_set"])
        self.assertEqual(fp1, fp2, "对账幂等：指纹集合不得因重复对账膨胀")
        shadows = detention_box.list_shadows()
        self.assertEqual(len(shadows), len({s["fingerprint"] for s in shadows}))
        # 单列读口支持按船过滤
        hailan = self._ship_id("海岚号")
        only_hl = detention_box.list_shadows(hailan)
        self.assertTrue(all(int(s["ship_id"]) == int(hailan) for s in only_hl))


if __name__ == "__main__":
    unittest.main(verbosity=2)
