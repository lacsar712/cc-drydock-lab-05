"""drydock-05 · 失败测甲（盯签发写口）.

主链路骨签：drydock-05-在押禁签适航闸

复现夹具「在押船仍签正式适航」：海岚号在押（扣留中）时，
适航签发写口不得新增正式行；押态芯片与中文拒因必须同票交接；
释押前正式表零增、押态不得被签发静默互盖；拒签事件沉坞旁旁路影账（单列）。

本文件在修复前必须先红（缺陷：issue_formal_from_draft 无扣留联查，在押船照样签发）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
os.environ["DRYDOCK_DATA"] = tempfile.mkdtemp(prefix="dd-f05-a-")

BONE = "drydock-05-在押禁签适航闸"


class F05A_WritePortGateTest(unittest.TestCase):
    """甲：签发写口是在押禁签闸的主落点。"""

    @classmethod
    def setUpClass(cls) -> None:
        import db
        import seed

        db.DB_PATH.unlink(missing_ok=True)
        seed.seed_data()

    def _hailan(self) -> dict:
        from services.ship_registry import list_ships

        return next(s for s in list_ships() if s["ship_name"] == "海岚号")

    def _make_detained_hailan(self, tag: str) -> tuple[dict, dict]:
        """夹具：把海岚号置入扣留匣（在押），并备好一份草案。"""
        from services import detention_box, seaworth_cert

        ship = self._hailan()
        vault = detention_box.place_in_vault(
            {
                "ship_id": ship["id"],
                "vault_tag": tag,
                "reason": "05复现：扣留复核岗联查适航签发读集未闭环",
                "held_items": "海岚号适航证正本;坞检快照表",
            },
            "dispatcher",
        )
        draft = seaworth_cert.create_draft(
            {"ship_id": ship["id"], "cert_no": f"SWC-HL-{tag}-DR", "remarks": "f05甲夹具"},
            "dispatcher",
        )
        return vault, draft

    def test_00_种子场景已把海岚号钉为在押且有草案与匣签(self) -> None:
        """交付可见性：海岚号扣留匣条目与适航页草案在种子数据中同场可见。"""
        from services import detention_box, seaworth_cert

        hailan = self._hailan()
        self.assertEqual(hailan["dock_status"], "扣留复核")
        active = [
            v
            for v in detention_box.list_vault_items(hailan["id"])
            if v["status"] == "扣留中"
        ]
        self.assertTrue(any(v["vault_tag"] == "VAULT-HL-05" for v in active))
        drafts = [
            c for c in seaworth_cert.list_certificates(hailan["id"]) if c["status"] == "草案"
        ]
        self.assertTrue(any("HL-2026-05" in c["cert_no"] for c in drafts))

    def test_01_在押签发被拒_正式表零增_芯片拒因同票(self) -> None:
        from services import detention_box, seaworth_cert

        _vault, draft = self._make_detained_hailan("VAULT-HL-F05A")
        hailan = self._hailan()
        target_no = "SWC-HL-F05A-FM"

        formal_before = [
            c
            for c in seaworth_cert.list_certificates(hailan["id"])
            if c["status"] == "正式"
        ]
        self.assertEqual(len(formal_before), 0)

        with self.assertRaises(detention_box.DetentionGateRejected) as ctx:
            seaworth_cert.issue_formal_from_draft(
                int(draft["id"]), target_no, "dispatcher"
            )

        ticket = ctx.exception.ticket
        # 押态芯片与拒因中文同票交接
        self.assertEqual(ticket["gate"], BONE)
        self.assertEqual(ticket["detention_chip"], "在押")
        self.assertEqual(ticket["chip_kind"], "detained")
        self.assertEqual(ticket["ship_name"], "海岚号")
        self.assertEqual(ticket["vault_tag"], "VAULT-HL-F05A")
        reason = ticket["reject_reason_cn"]
        for needle in ("海岚号", "扣留", "禁签", "释押"):
            self.assertIn(needle, reason, f"拒因中文缺少关键词：{needle}")

        # 释押前正式表零增，目标正式证号绝不入账
        certs = seaworth_cert.list_certificates(hailan["id"])
        self.assertEqual([c for c in certs if c["status"] == "正式"], [])
        self.assertFalse(any(c["cert_no"] == target_no for c in certs))
        # 押态不得被签发写口静默互盖
        self.assertEqual(self._hailan()["dock_status"], "扣留复核")
        # 草案保留，释押后可同票重试
        draft_row = next(c for c in certs if c["id"] == int(draft["id"]))
        self.assertEqual(draft_row["status"], "草案")
        # 拒签旁影沉坞旁旁路账册且单列可查，指纹与票内一致
        shadows = detention_box.list_shadows(hailan["id"])
        self.assertTrue(
            any(
                s["shadow_kind"] == "拒签旁影"
                and s["fingerprint"] == ticket["shadow_fingerprint"]
                and s["track"] == "bypass"
                for s in shadows
            ),
            "拒签事件必须以旁影单列落旁路账册",
        )

    def test_02_释押后签发放行_闸门不误伤非押集合(self) -> None:
        """反向约束：唯一在押匣释放后，同一写口必须能正常签发正式证。"""
        from services import detention_box, seaworth_cert, ship_registry

        ship = ship_registry.create_ship(
            {
                "imo_code": "9005051-F05A",
                "ship_name": "释押放行船甲",
                "ship_type": "散货船",
                "gross_tonnage": 12000.0,
                "flag_state": "中国",
            },
            "dispatcher",
        )
        vault = detention_box.place_in_vault(
            {
                "ship_id": ship["id"],
                "vault_tag": "VAULT-OK-F05A",
                "reason": "临时扣留后复核完毕",
                "held_items": "无",
            },
            "dispatcher",
        )
        draft = seaworth_cert.create_draft(
            {"ship_id": ship["id"], "cert_no": "SWC-OK-F05A-DR", "remarks": "释押后签发"},
            "dispatcher",
        )
        released = detention_box.release_vault_item(int(vault["id"]), "dispatcher")
        self.assertEqual(released["status"], "已释放")

        formal = seaworth_cert.issue_formal_from_draft(
            int(draft["id"]), "SWC-OK-F05A-FM", "dispatcher"
        )
        self.assertEqual(formal["status"], "正式")
        self.assertEqual(formal["cert_no"], "SWC-OK-F05A-FM")
        self.assertEqual(ship_registry.get_ship(ship["id"])["dock_status"], "适航待证")

    def test_03_http_issue_returns_409_with_chip_and_chinese_reason(self) -> None:
        """HTTP 写口同票契约：409 + ticket（芯片/中文拒因/骨签）。"""
        try:
            from starlette.testclient import TestClient

            import main  # noqa: F401
        except Exception:  # noqa: BLE001
            self.skipTest("starlette/TestClient 不可用")

        from services import detention_box, seaworth_cert, ship_registry

        client = TestClient(main.app)
        login = client.post(
            "/login", data={"username": "dispatcher", "password": "drydock"}, follow_redirects=False
        )
        self.assertIn(login.status_code, (302, 303))

        ship = ship_registry.create_ship(
            {
                "imo_code": "9005052-F05A",
                "ship_name": "HTTP在押海岚甲",
                "ship_type": "油化船",
                "gross_tonnage": 9000.0,
                "flag_state": "巴拿马",
            },
            "dispatcher",
        )
        vault = detention_box.place_in_vault(
            {
                "ship_id": ship["id"],
                "vault_tag": "VAULT-HTTP-F05A",
                "reason": "HTTP 同票交接夹具",
                "held_items": "适航证副本",
            },
            "dispatcher",
        )
        draft = seaworth_cert.create_draft(
            {"ship_id": ship["id"], "cert_no": "SWC-HTTP-F05A-DR", "remarks": "http"},
            "dispatcher",
        )
        resp = client.post(
            f"/api/certificates/draft/{int(draft['id'])}/issue",
            json={"cert_no": "SWC-HTTP-F05A-FM"},
        )
        self.assertEqual(resp.status_code, 409, resp.text)
        body = resp.json()
        self.assertEqual(body["gate"], BONE)
        ticket = body["ticket"]
        self.assertEqual(ticket["detention_chip"], "在押")
        self.assertEqual(ticket["vault_tag"], "VAULT-HTTP-F05A")
        self.assertIn("禁签", ticket["reject_reason_cn"])
        # 列表读集也带押态芯片字段（适航证页可见）
        listed = client.get(f"/api/certificates?ship_id={ship['id']}").json()["items"]
        target_draft = next(c for c in listed if c["id"] == int(draft["id"]))
        self.assertEqual(target_draft["detention_chip"], "在押")
        self.assertEqual(int(vault["ship_id"]), int(ship["id"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
