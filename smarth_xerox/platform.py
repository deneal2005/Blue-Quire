"""Platform-owner metrics. No document names, customer identities or credentials."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .billing import platform_overview
from .db import now_iso

IST = ZoneInfo("Asia/Kolkata")


def shop_rollups(conn):
    today = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today.astimezone(timezone.utc).isoformat()
    end = (today + timedelta(days=1)).astimezone(timezone.utc).isoformat()
    heartbeat = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    return [dict(row) for row in conn.execute("""
        WITH o AS (
          SELECT shop_id, count(*) order_count,
           sum(CASE WHEN created_at >= :start AND created_at < :end THEN 1 ELSE 0 END) today_orders,
           sum(CASE WHEN status NOT IN ('completed','cancelled','failed') THEN 1 ELSE 0 END) open_orders,
           sum(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) failed_orders,
           max(created_at) last_order_at FROM orders GROUP BY shop_id
        ), p AS (
          SELECT shop_id, sum(CASE WHEN status IN ('paid','captured') THEN amount_paise ELSE 0 END) gross_paise,
           sum(CASE WHEN status IN ('paid','captured') AND paid_at IS NULL THEN amount_paise ELSE 0 END) undated_collected_paise,
           sum(CASE WHEN status IN ('paid','captured') AND paid_at >= :start AND paid_at < :end THEN amount_paise ELSE 0 END) today_collected_paise,
           sum(CASE WHEN status IN ('creation_unknown','amount_mismatch','duplicate_captured') THEN 1 ELSE 0 END) payment_exceptions
          FROM payments GROUP BY shop_id
        ), r AS (
          SELECT shop_id, sum(CASE WHEN status IN ('processed','completed') THEN amount_paise ELSE 0 END) refunded_paise
          FROM refunds GROUP BY shop_id
        ), j AS (
          SELECT shop_id, sum(CASE WHEN status IN ('queued','paused','claimed','downloading','submitting','submitted','spooler_reported','printing') THEN 1 ELSE 0 END) pending_jobs,
           sum(CASE WHEN (status='failed' OR (status='submitting' AND updated_at < :heartbeat)) THEN 1 ELSE 0 END) exception_jobs FROM print_jobs GROUP BY shop_id
        ), a AS (
          SELECT shop_id,count(*) agent_count,
           sum(CASE WHEN status='online' AND last_heartbeat_at >= :heartbeat THEN 1 ELSE 0 END) agents_online,
           max(last_heartbeat_at) last_agent_seen FROM print_agents WHERE revoked_at IS NULL GROUP BY shop_id
        ), m AS (
          SELECT shop_id, count(*) member_count FROM shop_members WHERE is_active = 1 GROUP BY shop_id
        )
        SELECT s.id,s.slug,s.name,s.status,s.created_at,s.approved_at,
          (SELECT json_extract(value_json,'$.phone') FROM shop_settings x WHERE x.shop_id=s.id AND x.setting_key='profile') phone,
          (SELECT json_extract(value_json,'$.address') FROM shop_settings x WHERE x.shop_id=s.id AND x.setting_key='profile') address,
          (SELECT u.name FROM shop_members x JOIN users u ON u.id=x.user_id WHERE x.shop_id=s.id AND x.role='owner' ORDER BY x.created_at LIMIT 1) owner_name,
          coalesce(o.order_count,0) order_count,coalesce(o.today_orders,0) today_orders,
          coalesce(o.open_orders,0) open_orders,coalesce(o.failed_orders,0) failed_orders,o.last_order_at,
          coalesce(p.gross_paise,0) gross_paise,coalesce(p.today_collected_paise,0) today_collected_paise,coalesce(p.undated_collected_paise,0) undated_collected_paise,
          coalesce(r.refunded_paise,0) refunded_paise,coalesce(p.gross_paise,0)-coalesce(r.refunded_paise,0) net_paise,
          coalesce(p.payment_exceptions,0) payment_exceptions,coalesce(j.pending_jobs,0) pending_jobs,
          coalesce(j.exception_jobs,0) exception_jobs,coalesce(a.agent_count,0) agent_count,
          CASE WHEN s.status = 'active' THEN coalesce(a.agents_online,0) ELSE 0 END agents_online,a.last_agent_seen,coalesce(m.member_count,0) member_count
        FROM shops s LEFT JOIN o ON o.shop_id=s.id LEFT JOIN p ON p.shop_id=s.id
        LEFT JOIN r ON r.shop_id=s.id LEFT JOIN j ON j.shop_id=s.id LEFT JOIN a ON a.shop_id=s.id
        LEFT JOIN m ON m.shop_id=s.id ORDER BY s.created_at DESC,s.id
    """, {"start":start,"end":end,"heartbeat":heartbeat})]


def analytics(conn):
    shops = shop_rollups(conn)
    fields = ("order_count","today_orders","open_orders","failed_orders","gross_paise","today_collected_paise","undated_collected_paise",
              "refunded_paise","net_paise","payment_exceptions","pending_jobs","exception_jobs","agent_count","agents_online","member_count")
    total = {key: sum(row[key] for row in shops) for key in fields}
    total.update(shops=len(shops), active_shops=sum(row["status"]=="active" for row in shops),
                 orders=total["order_count"], revenue_paise=total["gross_paise"],
                 needs_attention=sum(bool(row["payment_exceptions"] or row["exception_jobs"] or
                    (row["status"]=="active" and row["agent_count"]>row["agents_online"])) for row in shops))
    today = datetime.now(IST).date()
    first = today - timedelta(days=13)
    start = datetime.combine(first, datetime.min.time(), IST).astimezone(timezone.utc).isoformat()
    end = datetime.combine(today+timedelta(days=1), datetime.min.time(), IST).astimezone(timezone.utc).isoformat()
    counts = {row["day"]:row["n"] for row in conn.execute(
        "SELECT date(created_at,'+5 hours','+30 minutes') AS day,count(*) n FROM orders WHERE created_at>=? AND created_at<? GROUP BY day",(start,end))}
    collected = {row["day"]:row["paise"] for row in conn.execute(
        "SELECT date(paid_at,'+5 hours','+30 minutes') AS day,sum(amount_paise) paise FROM payments WHERE status IN ('paid','captured') AND paid_at>=? AND paid_at<? GROUP BY day",(start,end))}
    daily = [{"day":day.isoformat(),"orders":counts.get(day.isoformat(),0),"collected_paise":collected.get(day.isoformat(),0)}
             for day in (first+timedelta(days=i) for i in range(14))]
    return {"analytics":total,"daily":daily,"shops":shops,"as_of":now_iso(),"timezone":"Asia/Kolkata","currency":"INR",
            "billing":platform_overview(conn)}


def activity(conn, limit: int = 100, cursor: tuple[str, str] | None = None):
    # Only administrator actions. Do not return arbitrary audit payloads, user emails, or personal data.
    clauses = ["u.global_role='super_admin'"]
    params: list[object] = []
    if cursor is not None:
        clauses.append("(l.created_at < ? OR (l.created_at = ? AND l.id < ?))")
        params.extend([cursor[0], cursor[0], cursor[1]])
    return [dict(row) for row in conn.execute(f"""
        SELECT l.id,l.action,l.created_at,coalesce(s.name,'Platform') shop_name,coalesce(u.name,'Former administrator') actor_name,
          CASE WHEN l.action IN ('shop.active','shop.suspended','billing.payment_voided') AND json_valid(l.details_json) THEN json_extract(l.details_json,'$.reason') ELSE NULL END reason
        FROM audit_log l LEFT JOIN shops s ON s.id=l.shop_id JOIN users u ON u.id=l.actor_id
        WHERE {' AND '.join(clauses)}
        ORDER BY l.created_at DESC,l.id DESC LIMIT ?
    """, (*params, limit))]
