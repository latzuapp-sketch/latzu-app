"""Neo4j CRUD for the 4 adaptive learning sub-graphs (Domain/Content/User/Telemetry)."""
import json
import uuid
from datetime import UTC, datetime

from core.db import run_query, run_write, run_write_autocommit


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ─── Schema setup ─────────────────────────────────────────────────────────────

async def ensure_learning_constraints() -> None:
    stmts = [
        # Grafo A — Domain (static knowledge hierarchy)
        "CREATE CONSTRAINT ldomain_id IF NOT EXISTS FOR (n:LDomain) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT lskill_id IF NOT EXISTS FOR (n:LSkill) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT lconcept_id IF NOT EXISTS FOR (n:LConcept) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT lobjective_id IF NOT EXISTS FOR (n:LObjective) REQUIRE n.id IS UNIQUE",
        # Grafo B — Content (generated units)
        "CREATE CONSTRAINT lunit_id IF NOT EXISTS FOR (n:LUnit) REQUIRE n.id IS UNIQUE",
        # Grafo C — User (live mastery state)
        "CREATE CONSTRAINT lmastery_key IF NOT EXISTS FOR (n:LMastery) REQUIRE n.mastery_key IS UNIQUE",
        "CREATE CONSTRAINT lplan_id IF NOT EXISTS FOR (n:LPlan) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT lattempt_id IF NOT EXISTS FOR (n:LAttempt) REQUIRE n.id IS UNIQUE",
        # Indexes for fast lookups
        "CREATE INDEX lmastery_user IF NOT EXISTS FOR (n:LMastery) ON (n.user_id)",
        "CREATE INDEX lattempt_user IF NOT EXISTS FOR (n:LAttempt) ON (n.user_id)",
        "CREATE INDEX lplan_user IF NOT EXISTS FOR (n:LPlan) ON (n.user_id)",
    ]
    for stmt in stmts:
        try:
            await run_write_autocommit(stmt)
        except Exception:
            pass


# ─── Mastery (Grafo C) ────────────────────────────────────────────────────────

def _mastery_key(user_id: str, node_id: str) -> str:
    return f"{user_id}::{node_id}"


async def get_user_mastery(user_id: str, node_id: str) -> dict:
    rows = await run_query(
        "MATCH (m:LMastery {mastery_key: $key}) RETURN m",
        {"key": _mastery_key(user_id, node_id)},
    )
    if not rows:
        return {
            "user_id": user_id, "node_id": node_id, "node_type": "unit",
            "K": 0.0, "C": 0.0, "R": 0.0, "A": 0.0,
            "bkt_p": 0.0, "stability": 1.0, "last_attempt_at": None,
        }
    return dict(rows[0]["m"])


async def upsert_mastery(user_id: str, node_id: str, node_type: str, updates: dict) -> None:
    key = _mastery_key(user_id, node_id)
    props = {
        "mastery_key": key,
        "user_id": user_id,
        "node_id": node_id,
        "node_type": node_type,
        "K": 0.0, "C": 0.0, "R": 0.0, "A": 0.0,
        "bkt_p": 0.0, "stability": 1.0, "last_attempt_at": None,
        **updates,
        "updated_at": _now(),
    }
    await run_write(
        """
        MERGE (m:LMastery {mastery_key: $key})
        ON CREATE SET m = $props
        ON MATCH SET m += $props
        """,
        {"key": key, "props": props},
    )


# ─── Attempts (Grafo C + Telemetry) ──────────────────────────────────────────

async def save_attempt(
    user_id: str,
    unit_id: str,
    score: float,
    outcome_type: str,
    duration_minutes: float = 0.0,
    bkt_before: float = 0.0,
    bkt_after: float = 0.0,
) -> str:
    attempt_id = str(uuid.uuid4())
    await run_write(
        """
        CREATE (a:LAttempt {
            id: $id, user_id: $uid, unit_id: $unit_id,
            score: $score, outcome_type: $outcome_type,
            duration_minutes: $dur,
            bkt_before: $bkt_before, bkt_after: $bkt_after,
            created_at: $now
        })
        """,
        {
            "id": attempt_id, "uid": user_id, "unit_id": unit_id,
            "score": score, "outcome_type": outcome_type, "dur": duration_minutes,
            "bkt_before": bkt_before, "bkt_after": bkt_after, "now": _now(),
        },
    )
    return attempt_id


# ─── Unit / Concept reads (Grafo A + B) ──────────────────────────────────────

async def get_unit(unit_id: str) -> dict | None:
    rows = await run_query(
        """
        MATCH (u:LUnit {id: $id})
        OPTIONAL MATCH (c:LConcept)-[:HAS_UNIT]->(u)
        RETURN u {.*} AS unit, c.id AS concept_id, c.name AS concept_name
        """,
        {"id": unit_id},
    )
    if not rows:
        return None
    r = rows[0]
    d = dict(r["unit"])
    d["concept_id"] = r.get("concept_id")
    d["concept_name"] = r.get("concept_name")
    return d


async def get_candidate_units(user_id: str, plan: dict) -> list[dict]:
    """Units from the plan's concepts where mastery K < 0.85."""
    concept_ids_raw = plan.get("concept_ids", "[]")
    try:
        concept_ids = json.loads(concept_ids_raw) if isinstance(concept_ids_raw, str) else concept_ids_raw
    except Exception:
        concept_ids = []
    if not concept_ids:
        return []

    rows = await run_query(
        """
        MATCH (c:LConcept)-[:HAS_UNIT]->(u:LUnit)
        WHERE c.id IN $concept_ids
        OPTIONAL MATCH (m:LMastery {user_id: $uid, node_id: u.id})
        WITH u, c, m
        WHERE coalesce(m.K, 0.0) < 0.85
        RETURN u {.*} AS unit,
               c.id AS concept_id, c.name AS concept_name,
               coalesce(m.K, 0.0) AS K,
               coalesce(m.bkt_p, 0.0) AS bkt_p,
               m.last_attempt_at AS last_attempt_at,
               coalesce(m.stability, 1.0) AS stability
        ORDER BY coalesce(m.K, 0.0) ASC
        LIMIT 60
        """,
        {"uid": user_id, "concept_ids": concept_ids},
    )
    result = []
    for r in rows:
        unit = dict(r["unit"])
        unit["concept_id"] = r["concept_id"]
        unit["concept_name"] = r["concept_name"]
        result.append({
            "unit": unit,
            "mastery": {
                "K": float(r["K"]),
                "bkt_p": float(r["bkt_p"]),
                "last_attempt_at": r["last_attempt_at"],
                "stability": float(r["stability"]),
            },
        })
    return result


async def check_prereqs_met(user_id: str, concept_id: str) -> bool:
    """True if all HARD prerequisites of a concept have bkt_p >= 0.6."""
    rows = await run_query(
        """
        MATCH (c:LConcept {id: $cid})-[d:DEPENDS_ON]->(prereq:LConcept)
        WHERE d.hard = true
        OPTIONAL MATCH (m:LMastery {user_id: $uid, node_id: prereq.id})
        RETURN coalesce(m.bkt_p, 0.0) AS bkt_p
        """,
        {"cid": concept_id, "uid": user_id},
    )
    return all(float(r["bkt_p"]) >= 0.6 for r in rows)


# ─── Plan (Grafo C) ───────────────────────────────────────────────────────────

async def get_plan(user_id: str) -> dict | None:
    rows = await run_query(
        "MATCH (p:LPlan {user_id: $uid, status: 'active'}) RETURN p LIMIT 1",
        {"uid": user_id},
    )
    if not rows:
        return None
    return dict(rows[0]["p"])


async def upsert_plan(user_id: str, data: dict) -> str:
    """Create or replace the user's active learning plan."""
    now = _now()
    # Deactivate any existing active plan
    await run_write(
        "MATCH (p:LPlan {user_id: $uid, status: 'active'}) SET p.status = 'replaced'",
        {"uid": user_id},
    )
    plan_id = str(uuid.uuid4())
    if isinstance(data.get("concept_ids"), list):
        data["concept_ids"] = json.dumps(data["concept_ids"])
    props = {**data, "id": plan_id, "user_id": user_id, "status": "active",
             "created_at": now, "updated_at": now}
    await run_write(
        "CREATE (p:LPlan $props)",
        {"props": props},
    )
    return plan_id


async def update_plan_credits(user_id: str, earned_credits: float) -> None:
    await run_write(
        "MATCH (p:LPlan {user_id: $uid, status: 'active'}) SET p.earned_credits = $ec, p.updated_at = $now",
        {"uid": user_id, "ec": earned_credits, "now": _now()},
    )


# ─── Concept mastery propagation ──────────────────────────────────────────────

async def propagate_concept_mastery(user_id: str, concept_id: str) -> dict:
    """Recalculate concept K as average of its units and persist."""
    from apps.ai.services.learning.bkt import knowledge_score, ebbinghaus

    rows = await run_query(
        """
        MATCH (c:LConcept {id: $cid})-[:HAS_UNIT]->(u:LUnit)
        OPTIONAL MATCH (m:LMastery {user_id: $uid, node_id: u.id})
        RETURN coalesce(m.K, 0.0) AS K,
               coalesce(m.C, 0.0) AS C,
               coalesce(m.R, 0.0) AS R,
               coalesce(m.A, 0.0) AS A,
               coalesce(m.bkt_p, 0.0) AS bkt_p,
               m.last_attempt_at AS last_attempt_at,
               coalesce(m.stability, 1.0) AS stability
        """,
        {"cid": concept_id, "uid": user_id},
    )
    if not rows:
        return {}

    n = len(rows)
    avg_C = sum(float(r["C"]) for r in rows) / n
    avg_A = sum(float(r["A"]) for r in rows) / n
    avg_bkt = sum(float(r["bkt_p"]) for r in rows) / n
    avg_stability = sum(float(r["stability"]) for r in rows) / n
    last_attempt = max(
        (r["last_attempt_at"] for r in rows if r["last_attempt_at"]),
        default=None,
    )
    R = ebbinghaus(last_attempt, avg_stability)
    K = knowledge_score(avg_C, R, avg_A)

    await upsert_mastery(user_id, concept_id, "concept", {
        "K": K, "C": avg_C, "R": R, "A": avg_A,
        "bkt_p": avg_bkt, "stability": avg_stability,
        "last_attempt_at": last_attempt,
    })
    return {"K": K, "C": avg_C, "R": R, "A": avg_A, "bkt_p": avg_bkt}


# ─── Profile (Grafo C aggregated) ────────────────────────────────────────────

async def get_concept_mastery_summary(user_id: str) -> list[dict]:
    rows = await run_query(
        """
        MATCH (m:LMastery {user_id: $uid, node_type: 'concept'})
        MATCH (c:LConcept {id: m.node_id})
        OPTIONAL MATCH (c)<-[:HAS_CONCEPT]-(s:LSkill)<-[:HAS_SKILL]-(d:LDomain)
        RETURN c.id AS concept_id, c.name AS concept_name,
               coalesce(s.name, '') AS skill_name,
               coalesce(d.name, '') AS domain_name,
               m.K AS K, m.C AS C, m.R AS R, m.A AS A,
               m.bkt_p AS bkt_p, m.last_attempt_at AS last_attempt_at
        ORDER BY m.K DESC
        """,
        {"uid": user_id},
    )
    return [dict(r) for r in rows]
