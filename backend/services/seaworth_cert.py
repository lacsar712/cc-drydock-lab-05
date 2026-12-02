"""适航放行证 service — draft/formal，正式签发作废草案.

drydock-05：正式签发写口挂载「在押禁签适航闸」。
签发前经 detention_box 权威押态联查（共用 race_dd_det_sig_05 闸锁），
在押船一律拒回并落旁路影账；释押后才放行。适航写口只认扣留匣一侧，
不读旁路影子作为可签依据（联查禁并轨）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from db import connect, execute, fetch_all, fetch_one
from services import detention_box


def list_certificates(ship_id: int | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        sql = """
        SELECT c.*, s.ship_name, s.imo_code
        FROM seaworth_certificates c
        JOIN ships s ON s.id = c.ship_id
        """
        if ship_id:
            rows = fetch_all(conn, sql + " WHERE c.ship_id = ? ORDER BY c.id DESC", (ship_id,))
        else:
            rows = fetch_all(conn, sql + " ORDER BY c.id DESC")
    # 同票押态芯片：适航证列表直接可见每条证所属船的在押/可签状态。
    hold_map = detention_box.active_hold_map()
    for row in rows:
        hold = hold_map.get(int(row["ship_id"]))
        chip = detention_box.detention_chip_for(int(row["ship_id"]), hold)
        row.update(chip)
        row["vault_tag"] = hold.get("vault_tag") if hold else None
        row["hold_status"] = "扣留中" if hold else "无在押"
    return rows


def create_draft(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    with connect() as conn:
        cid = execute(
            conn,
            """
            INSERT INTO seaworth_certificates
            (ship_id, cert_no, cert_kind, issued_at, issued_by, void_reason, superseded_by, status, remarks)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(payload["ship_id"]),
                payload["cert_no"],
                payload.get("cert_kind", "适航"),
                None,
                None,
                None,
                None,
                "草案",
                payload.get("remarks", ""),
            ),
        )
        execute(
            conn,
            "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) VALUES (?,?,?,?,?,?)",
            (actor, "draft", "seaworth_certificates", cid, payload["cert_no"], now),
        )
    with connect() as conn:
        return fetch_one(conn, "SELECT * FROM seaworth_certificates WHERE id = ?", (cid,)) or {}


def issue_formal_from_draft(draft_id: int, formal_cert_no: str, actor: str) -> dict[str, Any]:
    """正式签发作废同船草案：草案 status→作废，新正式证入账.

    drydock-05 闸口：整个『联查裁决 + 转正入账』在 race_dd_det_sig_05 同锁临界区内；
    在押船由 detention_box.evaluate_signing_gate 拒回（DetentionGateRejected，
    票内带押态芯片与中文拒因），正式表零增。
    """
    # 先定位草案与船（锁外快速读），用于确定闸锁键与基本校验。
    with connect() as conn:
        pre = fetch_one(conn, "SELECT * FROM seaworth_certificates WHERE id = ?", (draft_id,))
    if not pre or pre["status"] != "草案":
        raise ValueError("只能由草案转正")
    ship_id = int(pre["ship_id"])

    with detention_box.gate_lock(ship_id):
        # 扣留联查：在押即抛 DetentionGateRejected（已同事务双写拒签旁影+审计）。
        detention_box.evaluate_signing_gate(
            ship_id,
            actor=actor,
            context={
                "draft_id": int(draft_id),
                "formal_cert_no": formal_cert_no,
                "draft_cert_no": pre.get("cert_no"),
            },
        )
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        with connect() as conn:
            draft = fetch_one(conn, "SELECT * FROM seaworth_certificates WHERE id = ?", (draft_id,))
            if not draft or draft["status"] != "草案":
                raise ValueError("只能由草案转正")
            execute(
                conn,
                """
                UPDATE seaworth_certificates
                SET status = '作废', void_reason = '正式证签发替代'
                WHERE ship_id = ? AND status = '草案' AND id != ?
                """,
                (ship_id, draft_id),
            )
            execute(
                conn,
                "UPDATE seaworth_certificates SET status = '作废', void_reason = '已转正' WHERE id = ?",
                (draft_id,),
            )
            formal_id = execute(
                conn,
                """
                INSERT INTO seaworth_certificates
                (ship_id, cert_no, cert_kind, issued_at, issued_by, void_reason, superseded_by, status, remarks)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ship_id,
                    formal_cert_no,
                    draft["cert_kind"],
                    now,
                    actor,
                    None,
                    draft_id,
                    "正式",
                    "由草案签发",
                ),
            )
            execute(
                conn,
                "UPDATE ships SET dock_status = '适航待证' WHERE id = ?",
                (ship_id,),
            )
            execute(
                conn,
                "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) VALUES (?,?,?,?,?,?)",
                (actor, "issue_formal", "seaworth_certificates", formal_id, formal_cert_no, now),
            )
    with connect() as conn:
        row = fetch_one(conn, "SELECT * FROM seaworth_certificates WHERE id = ?", (formal_id,))
        return row or {}