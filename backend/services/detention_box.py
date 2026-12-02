"""扣留匣 service — drydock-05「在押禁签适航闸」权威押态侧.

工程形态（现场补记05 择定）：
- 正式链：seaworth_certificates 正式写口，只认本服务 detention_vault 的权威押态；
- 旁路轨：detention_bypass_shadows 坞旁旁路账册，在押仍签影/拒签旁影单列、
  同事务双写（影账 + audit_log）留指纹；
- 联查影子对账 reconcile_shadows() 只核对两轨，【禁并轨】：
  旁路指纹永远不回灌为「可签集合」，对账不得把在押影误标可签假绿；
- 释押与签发临界区抢同一把进程内闸锁 GATE_LOCK（锁名 race_dd_det_sig_05），
  消除「释押与签发同窗静默互盖押态」的争用窗口。

骨签：drydock-05-在押禁签适航闸
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from db import connect, execute, fetch_all, fetch_one

BONE_SIGNATURE = "drydock-05-在押禁签适航闸"
GATE_LOCK_NAME = "race_dd_det_sig_05"

# 释押 / 签发 / 对账共用的同名闸锁（进程内互斥；跨进程由 SQLite 事务 +
# 权威押态条件读兜底，写口失败闭合）。
GATE_LOCK = threading.RLock()

_GATE_METRICS: dict[str, int] = {
    "acquisitions": 0,
    "gate_evaluations": 0,
    "rejections": 0,
    "sign_allows": 0,
    "releases": 0,
    "reconciles": 0,
}


def _now() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def gate_lock(_ship_id: int | None = None) -> Iterator[None]:
    """「在押禁签适航闸」争用同锁：释押与签发临界区必须经此串行。"""
    GATE_LOCK.acquire()
    try:
        _GATE_METRICS["acquisitions"] += 1
        yield
    finally:
        GATE_LOCK.release()


def gate_metrics() -> dict[str, Any]:
    return {
        "lock_name": GATE_LOCK_NAME,
        "acquisitions": _GATE_METRICS["acquisitions"],
        "gate_evaluations": _GATE_METRICS["gate_evaluations"],
        "rejections": _GATE_METRICS["rejections"],
        "sign_allows": _GATE_METRICS["sign_allows"],
        "releases": _GATE_METRICS["releases"],
        "reconciles": _GATE_METRICS["reconciles"],
    }


class DetentionGateRejected(ValueError):
    """在押禁签闸拒回；ticket 同时携带押态芯片与中文拒因（同票交接）。"""

    def __init__(self, ticket: dict[str, Any]):
        self.ticket = ticket
        super().__init__(ticket.get("reject_reason_cn", "在押船禁止签发正式适航证"))


# ---------------------------------------------------------------------------
# 权威押态读集（适航写口只认这一侧）
# ---------------------------------------------------------------------------

def active_hold(ship_id: int) -> dict[str, Any] | None:
    """返回该船最新一条『扣留中』匣签；无在押返回 None。"""
    with connect() as conn:
        return fetch_one(
            conn,
            """
            SELECT * FROM detention_vault
            WHERE ship_id = ? AND status = '扣留中'
            ORDER BY id DESC LIMIT 1
            """,
            (int(ship_id),),
        )


def active_hold_map() -> dict[int, dict[str, Any]]:
    """ship_id -> 最新在押匣签（供列表批量标注押态芯片）。"""
    with connect() as conn:
        rows = fetch_all(
            conn,
            """
            SELECT v.* FROM detention_vault v
            JOIN (
                SELECT ship_id, MAX(id) AS max_id
                FROM detention_vault WHERE status = '扣留中'
                GROUP BY ship_id
            ) latest ON latest.max_id = v.id
            """,
        )
    return {int(r["ship_id"]): r for r in rows}


def detention_chip_for(ship_id: int, hold: dict[str, Any] | None = None) -> dict[str, str]:
    """押态芯片（与拒因同票的芯片半边）。"""
    held = hold if hold is not None else active_hold(ship_id)
    if held:
        return {"detention_chip": "在押", "chip_kind": "detained", "chip_text": "在押·禁签"}
    return {"detention_chip": "已释押", "chip_kind": "free", "chip_text": "非押·可签"}


def build_reject_ticket(
    ship: dict[str, Any],
    hold: dict[str, Any] | None,
    *,
    context: dict[str, Any] | None = None,
    fingerprint: str | None = None,
) -> dict[str, Any]:
    """构造『押态芯片 + 中文拒因』同票交接载荷。"""
    ship_name = ship.get("ship_name", f"船舶#{ship.get('id')}")
    vault_tag = hold.get("vault_tag") if hold else None
    reason = (hold or {}).get("reason") or ship.get("dock_status") or "扣留复核"
    tag_part = f"（扣留签 {vault_tag}）" if vault_tag else ""
    reject_cn = (
        f"【{BONE_SIGNATURE}】{ship_name}{tag_part}仍处「扣留中」，"
        f"扣留原因：{reason}。依在押禁签适航闸，释押前禁止签发正式适航证；"
        f"本次签发写口已拒回，正式表零增，押态芯片与拒签中文同票交接，"
        f"拒签旁影已单列沉坞旁旁路账册。"
    )
    return {
        "gate": BONE_SIGNATURE,
        "lock_name": GATE_LOCK_NAME,
        "ship_id": int(ship["id"]),
        "ship_name": ship_name,
        "imo_code": ship.get("imo_code"),
        "dock_status": ship.get("dock_status"),
        "detention_chip": "在押",
        "chip_kind": "detained",
        "chip_text": "在押·禁签",
        "vault_id": (hold or {}).get("id"),
        "vault_tag": vault_tag,
        "hold_reason": reason,
        "reject_reason_cn": reject_cn,
        "formal_table_delta": 0,
        "shadow_fingerprint": fingerprint,
        "context": context or {},
    }


def _fingerprint(parts: list[Any]) -> str:
    raw = "|".join(str(p) for p in parts)
    return "dd05-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _persist_blocked_shadow(ticket: dict[str, Any], actor: str) -> str:
    """同事务双写：旁路影账一行 + audit_log 一行（影子指纹）。"""
    ts_ns = time.time_ns()
    fp = _fingerprint(
        [
            "拒签旁影",
            ticket["ship_id"],
            ticket.get("vault_tag"),
            ticket.get("context", {}).get("draft_id"),
            ticket.get("context", {}).get("formal_cert_no"),
            ts_ns,
            uuid.uuid4().hex,
        ]
    )
    ticket["shadow_fingerprint"] = fp
    now = _now()
    detail = {
        "gate": BONE_SIGNATURE,
        "ticket": {k: v for k, v in ticket.items() if k != "context"},
    }
    with connect() as conn:
        execute(
            conn,
            """
            INSERT INTO detention_bypass_shadows
            (ship_id, shadow_kind, track, fingerprint, vault_tag, cert_no, gate_name,
             verdict, reconcile_verdict, reconcile_state, detail_json, actor, created_at, ts_ns)
            VALUES (?, '拒签旁影', 'bypass', ?, ?, ?, ?, '在押禁签-已拦截',
                    '在押禁签-已拦截', '已对账-禁签', ?, ?, ?, ?)
            """,
            (
                ticket["ship_id"],
                fp,
                ticket.get("vault_tag"),
                ticket.get("context", {}).get("formal_cert_no"),
                BONE_SIGNATURE,
                json.dumps(detail, ensure_ascii=False),
                actor,
                now,
                ts_ns,
            ),
        )
        execute(
            conn,
            """
            INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at)
            VALUES (?, 'gate_reject', 'seaworth_certificates', ?, ?, ?)
            """,
            (
                actor,
                ticket.get("context", {}).get("draft_id"),
                f"{BONE_SIGNATURE} 拒签 {ticket['ship_name']} {ticket.get('vault_tag')} fp={fp}",
                now,
            ),
        )
    return fp


def evaluate_signing_gate(
    ship_id: int,
    *,
    actor: str = "dispatcher",
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """签发写口的扣留联查。在押则落旁影并抛 DetentionGateRejected；放行返回票。

    调用方（seaworth_cert.issue_formal_from_draft）须在 gate_lock() 临界区内调用，
    使『联查裁决 + 正式入账』与释押临界区互斥。
    """
    with gate_lock():
        _GATE_METRICS["gate_evaluations"] += 1
        with connect() as conn:
            ship = fetch_one(conn, "SELECT * FROM ships WHERE id = ?", (int(ship_id),))
            hold = fetch_one(
                conn,
                """
                SELECT * FROM detention_vault
                WHERE ship_id = ? AND status = '扣留中'
                ORDER BY id DESC LIMIT 1
                """,
                (int(ship_id),),
            )
        if not ship:
            raise ValueError(f"船舶不存在：{ship_id}")
        #  fail-closed：匣签权威优先；ships.dock_status 残留『扣留复核』同样拦截。
        detained = hold is not None or ship.get("dock_status") == "扣留复核"
        if not detained:
            _GATE_METRICS["sign_allows"] += 1
            return {
                "gate": BONE_SIGNATURE,
                "allowed": True,
                "ship_id": int(ship_id),
                "detention_chip": "已释押",
                "chip_kind": "free",
            }
        ticket = build_reject_ticket(ship, hold, context=context)
        fp = _persist_blocked_shadow(ticket, actor)
        ticket["shadow_fingerprint"] = fp
        _GATE_METRICS["rejections"] += 1
        raise DetentionGateRejected(ticket)


# ---------------------------------------------------------------------------
# 扣留匣列表 / 入匣 / 释押（释押走同一闸锁，杜绝互盖押态）
# ---------------------------------------------------------------------------

def list_vault_items(ship_id: int | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        sql = """
        SELECT v.*, s.ship_name, s.imo_code, s.dock_status AS ship_dock_status
        FROM detention_vault v
        JOIN ships s ON s.id = v.ship_id
        """
        if ship_id:
            rows = fetch_all(
                conn, sql + " WHERE v.ship_id = ? ORDER BY v.placed_at DESC, v.id DESC", (ship_id,)
            )
        else:
            rows = fetch_all(conn, sql + " ORDER BY v.placed_at DESC, v.id DESC")
    for row in rows:
        chip = detention_chip_for(int(row["ship_id"]), row if row.get("status") == "扣留中" else None)
        row.update(chip)
        if row.get("status") == "扣留中":
            row["gate_reason_cn"] = build_reject_ticket(
                {"id": row["ship_id"], "ship_name": row.get("ship_name"),
                 "imo_code": row.get("imo_code"), "dock_status": row.get("ship_dock_status")},
                row,
            )["reject_reason_cn"]
        else:
            row["gate_reason_cn"] = "该扣留签已释放，在押禁签闸对该船解除。"
    return rows


def place_in_vault(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    now = _now()
    with gate_lock(int(payload["ship_id"])):
        with connect() as conn:
            vid = execute(
                conn,
                """
                INSERT INTO detention_vault
                (ship_id, vault_tag, reason, held_items, placed_at, released_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(payload["ship_id"]),
                    payload["vault_tag"],
                    payload["reason"],
                    payload["held_items"],
                    now,
                    None,
                    "扣留中",
                ),
            )
            execute(
                conn,
                "UPDATE ships SET dock_status = '扣留复核' WHERE id = ?",
                (int(payload["ship_id"]),),
            )
            execute(
                conn,
                "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) VALUES (?,?,?,?,?,?)",
                (actor, "place", "detention_vault", vid, payload["vault_tag"], now),
            )
        with connect() as conn:
            return fetch_one(conn, "SELECT * FROM detention_vault WHERE id = ?", (vid,)) or {}


def release_vault_item(vault_id: int, actor: str) -> dict[str, Any] | None:
    now = _now()
    # 先定位船，再上同锁；整个『释押状态翻转 + 押态回写 + 审计』在闸锁临界区内完成。
    with connect() as conn:
        target = fetch_one(conn, "SELECT ship_id FROM detention_vault WHERE id = ?", (vault_id,))
    if not target:
        return None
    ship_id = int(target["ship_id"])
    with gate_lock(ship_id):
        with connect() as conn:
            execute(
                conn,
                """
                UPDATE detention_vault
                SET status = '已释放', released_at = ?
                WHERE id = ?
                """,
                (now, vault_id),
            )
            held = fetch_one(
                conn,
                "SELECT COUNT(*) AS n FROM detention_vault WHERE ship_id = ? AND status = '扣留中'",
                (ship_id,),
            )
            if held and int(held["n"]) == 0:
                # 仅当该船再无在押匣签时才把船态回写为在港待坞，避免覆盖其他押态。
                execute(
                    conn,
                    "UPDATE ships SET dock_status = '在港待坞' WHERE id = ?",
                    (ship_id,),
                )
            execute(
                conn,
                "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at) VALUES (?,?,?,?,?,?)",
                (actor, "release", "detention_vault", vault_id, "已释放", now),
            )
        _GATE_METRICS["releases"] += 1
        with connect() as conn:
            return fetch_one(conn, "SELECT * FROM detention_vault WHERE id = ?", (vault_id,))


# ---------------------------------------------------------------------------
# 坞旁旁路账册（旁影单列）与影子对账（联查不并轨）
# ---------------------------------------------------------------------------

def list_shadows(ship_id: int | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        sql = """
        SELECT b.*, s.ship_name, s.imo_code
        FROM detention_bypass_shadows b
        JOIN ships s ON s.id = b.ship_id
        """
        if ship_id:
            return fetch_all(
                conn, sql + " WHERE b.ship_id = ? ORDER BY b.id DESC", (int(ship_id),)
            )
        return fetch_all(conn, sql + " ORDER BY b.id DESC")


def _upsert_anomaly_shadow(
    conn: Any,
    *,
    ship_id: int,
    ship_name: str,
    cert_id: int,
    cert_no: str,
    vault_tag: str | None,
    hold_reason: str | None,
    now: str,
) -> str:
    """正式轨『在押仍签』异常行沉为旁路影账指纹（幂等）。"""
    fp = f"formal-anomaly:cert:{cert_id}"
    detail = {
        "gate": BONE_SIGNATURE,
        "source_track": "formal",
        "ship_name": ship_name,
        "cert_id": cert_id,
        "cert_no": cert_no,
        "vault_tag": vault_tag,
        "hold_reason": hold_reason,
        "finding": "在押期间正式适航证仍入账",
    }
    execute(
        conn,
        """
        INSERT INTO detention_bypass_shadows
        (ship_id, shadow_kind, track, fingerprint, vault_tag, cert_no, gate_name,
         verdict, reconcile_verdict, reconcile_state, detail_json, actor, created_at, ts_ns, reconciled_at)
        VALUES (?, '在押仍签影', 'bypass', ?, ?, ?, ?, '在押禁签-异常入账',
                '在押禁签-异常入账', '已对账-禁签', ?, 'system', ?, ?, ?)
        ON CONFLICT(fingerprint) DO UPDATE SET
            reconcile_verdict = excluded.reconcile_verdict,
            reconcile_state = excluded.reconcile_state,
            reconciled_at = excluded.reconciled_at,
            detail_json = excluded.detail_json
        """,
        (
            ship_id,
            fp,
            vault_tag,
            cert_no,
            BONE_SIGNATURE,
            json.dumps(detail, ensure_ascii=False),
            now,
            time.time_ns(),
            now,
        ),
    )
    return fp


def gate_read_set() -> dict[str, Any]:
    """联查签发读集：权威在押集合 vs 可签发非押集合（两集互斥，不并轨）。"""
    with connect() as conn:
        detained = fetch_all(
            conn,
            """
            SELECT s.id AS ship_id, s.ship_name, s.imo_code, s.dock_status,
                   v.id AS vault_id, v.vault_tag, v.reason, v.placed_at, v.status
            FROM ships s
            JOIN (
                SELECT ship_id, MAX(id) AS max_id FROM detention_vault
                WHERE status = '扣留中' GROUP BY ship_id
            ) latest ON latest.ship_id = s.id
            JOIN detention_vault v ON v.id = latest.max_id
            ORDER BY v.id DESC
            """,
        )
        signable = fetch_all(
            conn,
            """
            SELECT id, ship_name, imo_code, dock_status
            FROM ships
            WHERE id NOT IN (SELECT ship_id FROM detention_vault WHERE status = '扣留中')
            ORDER BY ship_name
            """,
        )
    for d in detained:
        d["detention_chip"] = "在押"
        d["chip_kind"] = "detained"
        d["chip_text"] = "在押·禁签"
        d["reject_reason_cn"] = build_reject_ticket(
            {"id": d["ship_id"], "ship_name": d["ship_name"], "imo_code": d["imo_code"],
             "dock_status": d["dock_status"]},
            d,
        )["reject_reason_cn"]
    for s in signable:
        s["detention_chip"] = "已释押"
        s["chip_kind"] = "free"
        s["chip_text"] = "非押·可签"
    return {
        "bone": BONE_SIGNATURE,
        "gate": BONE_SIGNATURE,
        "lock_name": GATE_LOCK_NAME,
        "detained": detained,
        "signable": signable,
        "metrics": gate_metrics(),
    }


def reconcile_shadows(actor: str = "system") -> dict[str, Any]:
    """同事务联查影子对账（-05）。

    读两条轨但不并轨：
    - formal_track：正式适航证中『船仍在押』的异常入账行；
    - bypass_track：旁路影账全部指纹及其对账裁决。
    裁决红线：在押船的任何影子都不得判『可签』（假绿）；
    返回 fingerprint_set（在押旁路指纹集）与 fake_green 标记。
    """
    now = _now()
    with gate_lock():
        _GATE_METRICS["reconciles"] += 1
        fake_green_reasons: list[str] = []
        formal_track: list[dict[str, Any]] = []

        with connect() as conn:
            anomalies = fetch_all(
                conn,
                """
                SELECT c.id AS cert_id, c.cert_no, c.ship_id, s.ship_name, s.imo_code,
                       v.id AS vault_id, v.vault_tag, v.reason AS hold_reason
                FROM seaworth_certificates c
                JOIN ships s ON s.id = c.ship_id
                JOIN (
                    SELECT ship_id, MAX(id) AS max_id FROM detention_vault
                    WHERE status = '扣留中' GROUP BY ship_id
                ) latest ON latest.ship_id = c.ship_id
                JOIN detention_vault v ON v.id = latest.max_id
                WHERE c.status = '正式'
                ORDER BY c.id
                """,
            )
            for a in anomalies:
                fp = _upsert_anomaly_shadow(
                    conn,
                    ship_id=int(a["ship_id"]),
                    ship_name=a["ship_name"],
                    cert_id=int(a["cert_id"]),
                    cert_no=a["cert_no"],
                    vault_tag=a["vault_tag"],
                    hold_reason=a["hold_reason"],
                    now=now,
                )
                formal_track.append(
                    {
                        "track": "formal",
                        "cert_id": a["cert_id"],
                        "cert_no": a["cert_no"],
                        "ship_id": int(a["ship_id"]),
                        "ship_name": a["ship_name"],
                        "vault_tag": a["vault_tag"],
                        "fingerprint": fp,
                        "verdict": "在押禁签-异常入账",
                    }
                )

            shadows = fetch_all(conn, "SELECT * FROM detention_bypass_shadows ORDER BY id")
            hold_map = active_hold_map()
            bypass_track: list[dict[str, Any]] = []
            blocked_active = blocked_archived = 0
            anomaly_active = anomaly_archived = archived_other = 0
            for sh in shadows:
                sid = int(sh["ship_id"])
                held = sid in hold_map
                if sh["shadow_kind"] == "拒签旁影":
                    verdict = "在押禁签-已拦截" if held else "已释押-原拦截留痕"
                    if held:
                        blocked_active += 1
                    else:
                        blocked_archived += 1
                elif sh["shadow_kind"] == "在押仍签影":
                    verdict = "在押禁签-异常入账" if held else "已释押-历史影归档"
                    if held:
                        anomaly_active += 1
                    else:
                        anomaly_archived += 1
                else:
                    verdict = sh.get("reconcile_verdict") or sh["verdict"]
                    archived_other += 1
                # 假绿红线：在押船的影子裁决绝不允许出现『可签』。
                if held and "可签" in verdict:
                    fake_green_reasons.append(
                        f"shadow#{sh['id']} fp={sh['fingerprint']} 被误标可签：{verdict}"
                    )
                execute(
                    conn,
                    """
                    UPDATE detention_bypass_shadows
                    SET reconcile_verdict = ?,
                        reconcile_state = CASE WHEN ? LIKE '%禁签%' THEN '已对账-禁签'
                                               ELSE '已对账-归档' END,
                        reconciled_at = ?
                    WHERE id = ?
                    """,
                    (verdict, verdict, now, sh["id"]),
                )
                row = dict(sh)
                row["reconcile_verdict"] = verdict
                row["ship_still_detained"] = held
                bypass_track.append(row)

        read_set = gate_read_set()
        fingerprint_set = [s["fingerprint"] for s in bypass_track]
        detained_ids = {int(d["ship_id"]) for d in read_set["detained"]}
        signable_ids = {int(s["id"]) for s in read_set["signable"]}
        # 防御性互斥校验：在押指纹所属船不得出现在可签集合。
        for sh in bypass_track:
            if int(sh["ship_id"]) in detained_ids and int(sh["ship_id"]) in signable_ids:
                fake_green_reasons.append(f"ship#{sh['ship_id']} 同时落入在押/可签集合")

        return {
            "bone": BONE_SIGNATURE,
            "gate": BONE_SIGNATURE,
            "lock_name": GATE_LOCK_NAME,
            "generated_at": now,
            "tracks_merged": False,
            "joint_check": "联查只读两轨并分列对账，旁路指纹不并轨为可签集合",
            "formal_track": formal_track,
            "bypass_track": bypass_track,
            "fingerprint_set": fingerprint_set,
            "gate_read_set": read_set,
            "detained_ship_ids": sorted(detained_ids),
            "signable_ship_ids": sorted(signable_ids),
            "summary": {
                "shadows": len(bypass_track),
                "anomalies": len(formal_track),
                "blocked_active": blocked_active,
                "blocked_archived": blocked_archived,
                "anomaly_active": anomaly_active,
                "anomaly_archived": anomaly_archived,
                "formal_anomalies": len(formal_track),
                "other_shadows": archived_other,
                "detained_ships": len(detained_ids),
                "signable_ships": len(signable_ids),
                "fake_green": len(fake_green_reasons),
            },
            "fake_green": bool(fake_green_reasons),
            "fake_green_reasons": fake_green_reasons,
        }
