"""Spaced Repetition System (SM-2 algorithm) — deck and flashcard management."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Optional

from core.db import run_query, run_write


# ─── SM-2 Algorithm ────────────────────────────────────────────────────────────

_Q = {1: 0, 2: 3, 3: 4, 4: 5}  # app quality → SM-2 quality


def sm2(ease_factor: float, reps: int, interval: int, quality: int) -> tuple[float, int, int]:
    """
    SM-2 spaced repetition algorithm.
    quality: 1=Again, 2=Hard, 3=Good, 4=Easy
    Returns: (new_ease_factor, new_reps, new_interval_days)
    """
    q = _Q.get(quality, 3)

    if q >= 3:
        if reps == 0:
            new_interval = 1
        elif reps == 1:
            new_interval = 6
        else:
            new_interval = round(interval * ease_factor)
        new_reps = reps + 1
        new_ef = ease_factor + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
    else:
        new_interval = 1
        new_reps = 0
        new_ef = ease_factor - 0.2

    return max(1.3, new_ef), new_reps, new_interval


# ─── Deck CRUD ─────────────────────────────────────────────────────────────────

async def create_deck(
    user_id: str,
    name: str,
    description: str = "",
    color: str = "teal",
) -> dict:
    deck_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()
    await run_write(
        """
        CREATE (:Deck {
          id: $id, user_id: $user_id, name: $name,
          description: $description, color: $color,
          created_at: $now, card_count: 0
        })
        """,
        {"id": deck_id, "user_id": user_id, "name": name,
         "description": description, "color": color, "now": now},
    )
    return {
        "id": deck_id, "user_id": user_id, "name": name,
        "description": description, "color": color,
        "created_at": now, "card_count": 0, "due_count": 0, "new_count": 0,
    }


async def get_decks(user_id: str) -> list[dict]:
    now = datetime.now(UTC).isoformat()
    rows = await run_query(
        """
        MATCH (d:Deck {user_id: $user_id})
        OPTIONAL MATCH (d)-[:CONTAINS]->(f:Flashcard)
        WITH d,
             count(f) AS total,
             sum(CASE WHEN f.due_date <= $now THEN 1 ELSE 0 END) AS due,
             sum(CASE WHEN f.reps = 0 THEN 1 ELSE 0 END) AS new_c
        RETURN d.id AS id, d.name AS name, d.description AS description,
               d.color AS color, d.created_at AS created_at,
               total AS card_count, due AS due_count, new_c AS new_count
        ORDER BY d.created_at DESC
        """,
        {"user_id": user_id, "now": now},
    )
    return rows


async def delete_deck(deck_id: str, user_id: str) -> bool:
    await run_write(
        """
        MATCH (d:Deck {id: $id, user_id: $user_id})
        OPTIONAL MATCH (d)-[:CONTAINS]->(f:Flashcard)
        DETACH DELETE f, d
        """,
        {"id": deck_id, "user_id": user_id},
    )
    return True


# ─── Flashcard CRUD ────────────────────────────────────────────────────────────

async def create_flashcard(
    deck_id: str,
    front: str,
    back: str,
    source_node_id: Optional[str] = None,
) -> dict:
    card_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()

    if source_node_id:
        rows = await run_write(
            """
            MATCH (d:Deck {id: $deck_id})
            MATCH (n:KnowledgeNode {id: $node_id})
            CREATE (d)-[:CONTAINS]->(f:Flashcard {
              id: $id, deck_id: $deck_id, front: $front, back: $back,
              ease_factor: 2.5, reps: 0, interval: 0,
              due_date: $now, created_at: $now, last_reviewed_at: null,
              source_node_id: $node_id
            })-[:GENERATED_FROM]->(n)
            SET d.card_count = coalesce(d.card_count, 0) + 1
            RETURN f
            """,
            {"id": card_id, "deck_id": deck_id, "front": front,
             "back": back, "now": now, "node_id": source_node_id},
        )
    else:
        rows = await run_write(
            """
            MATCH (d:Deck {id: $deck_id})
            CREATE (d)-[:CONTAINS]->(f:Flashcard {
              id: $id, deck_id: $deck_id, front: $front, back: $back,
              ease_factor: 2.5, reps: 0, interval: 0,
              due_date: $now, created_at: $now, last_reviewed_at: null
            })
            SET d.card_count = coalesce(d.card_count, 0) + 1
            RETURN f
            """,
            {"id": card_id, "deck_id": deck_id, "front": front, "back": back, "now": now},
        )

    if not rows:
        raise ValueError(f"Deck {deck_id} not found")

    card = rows[0]["f"]
    return {
        "id": card["id"], "deck_id": card["deck_id"],
        "front": card["front"], "back": card["back"],
        "ease_factor": float(card.get("ease_factor", 2.5)),
        "reps": int(card.get("reps", 0)),
        "interval": int(card.get("interval", 0)),
        "due_date": card["due_date"],
        "created_at": card["created_at"],
        "last_reviewed_at": card.get("last_reviewed_at"),
        "source_node_id": card.get("source_node_id"),
    }


async def get_deck_cards(deck_id: str) -> list[dict]:
    rows = await run_query(
        """
        MATCH (d:Deck {id: $deck_id})-[:CONTAINS]->(f:Flashcard)
        RETURN f ORDER BY f.due_date ASC
        """,
        {"deck_id": deck_id},
    )
    return [_card(r["f"]) for r in rows]


async def get_due_cards(
    user_id: str,
    deck_id: Optional[str] = None,
    limit: int = 20,
) -> list[dict]:
    now = datetime.now(UTC).isoformat()
    if deck_id:
        rows = await run_query(
            """
            MATCH (d:Deck {id: $deck_id, user_id: $user_id})-[:CONTAINS]->(f:Flashcard)
            WHERE f.due_date <= $now
            RETURN f ORDER BY f.due_date ASC LIMIT $limit
            """,
            {"deck_id": deck_id, "user_id": user_id, "now": now, "limit": limit},
        )
    else:
        rows = await run_query(
            """
            MATCH (d:Deck {user_id: $user_id})-[:CONTAINS]->(f:Flashcard)
            WHERE f.due_date <= $now
            RETURN f ORDER BY f.due_date ASC LIMIT $limit
            """,
            {"user_id": user_id, "now": now, "limit": limit},
        )
    return [_card(r["f"]) for r in rows]


async def review_card(card_id: str, quality: int) -> dict:
    rows = await run_query(
        "MATCH (f:Flashcard {id: $id}) RETURN f",
        {"id": card_id},
    )
    if not rows:
        raise ValueError(f"Card {card_id} not found")

    card = rows[0]["f"]
    new_ef, new_reps, new_interval = sm2(
        float(card.get("ease_factor", 2.5)),
        int(card.get("reps", 0)),
        int(card.get("interval", 0)),
        quality,
    )

    now = datetime.now(UTC)
    new_due = (now + timedelta(days=new_interval)).isoformat()
    now_iso = now.isoformat()

    await run_write(
        """
        MATCH (f:Flashcard {id: $id})
        SET f.ease_factor = $ef, f.reps = $reps,
            f.interval = $interval, f.due_date = $due,
            f.last_reviewed_at = $now
        """,
        {"id": card_id, "ef": new_ef, "reps": new_reps,
         "interval": new_interval, "due": new_due, "now": now_iso},
    )

    return {
        **_card(card),
        "ease_factor": new_ef,
        "reps": new_reps,
        "interval": new_interval,
        "due_date": new_due,
        "last_reviewed_at": now_iso,
    }


async def delete_flashcard(card_id: str) -> bool:
    await run_write(
        """
        MATCH (f:Flashcard {id: $id})
        OPTIONAL MATCH (d:Deck)-[:CONTAINS]->(f)
        SET d.card_count = CASE WHEN d.card_count > 0 THEN d.card_count - 1 ELSE 0 END
        DETACH DELETE f
        """,
        {"id": card_id},
    )
    return True


def _card(c: dict) -> dict:
    return {
        "id": c.get("id", ""),
        "deck_id": c.get("deck_id", ""),
        "front": c.get("front", ""),
        "back": c.get("back", ""),
        "ease_factor": float(c.get("ease_factor", 2.5)),
        "reps": int(c.get("reps", 0)),
        "interval": int(c.get("interval", 0)),
        "due_date": c.get("due_date", ""),
        "created_at": c.get("created_at", ""),
        "last_reviewed_at": c.get("last_reviewed_at"),
        "source_node_id": c.get("source_node_id"),
        # Note metadata (Google Keep-style)
        "color": c.get("color") or "default",
        "pinned": bool(c.get("pinned", False)),
        "archived": bool(c.get("archived", False)),
        "is_checklist": bool(c.get("is_checklist", False)),
        "labels": c.get("labels") or "[]",
        "updated_at": c.get("updated_at") or c.get("created_at", ""),
    }


async def update_note_metadata(
    card_id: str,
    color: Optional[str] = None,
    pinned: Optional[bool] = None,
    archived: Optional[bool] = None,
    is_checklist: Optional[bool] = None,
    front: Optional[str] = None,
    back: Optional[str] = None,
    labels: Optional[str] = None,
) -> dict:
    """Update note display/metadata fields (color, pin, archive, content)."""
    now = datetime.now(UTC).isoformat()
    sets = ["f.updated_at = $now"]
    params: dict = {"id": card_id, "now": now}

    if color is not None:
        sets.append("f.color = $color")
        params["color"] = color
    if pinned is not None:
        sets.append("f.pinned = $pinned")
        params["pinned"] = pinned
    if archived is not None:
        sets.append("f.archived = $archived")
        params["archived"] = archived
    if is_checklist is not None:
        sets.append("f.is_checklist = $is_checklist")
        params["is_checklist"] = is_checklist
    if front is not None:
        sets.append("f.front = $front")
        params["front"] = front
    if back is not None:
        sets.append("f.back = $back")
        params["back"] = back
    if labels is not None:
        sets.append("f.labels = $labels")
        params["labels"] = labels

    rows = await run_write(
        f"MATCH (f:Flashcard {{id: $id}}) SET {', '.join(sets)} RETURN f",
        params,
    )
    return _card(rows[0]["f"]) if rows else {}


async def get_all_user_notes(
    user_id: str,
    search: Optional[str] = None,
    include_archived: bool = False,
    label: Optional[str] = None,
    limit: int = 200,
) -> list[dict]:
    """Return all notes across all decks for a user, flat view."""
    archived_clause = "" if include_archived else "AND (f.archived IS NULL OR f.archived = false)"
    search_clause = ""
    params: dict = {"user_id": user_id, "limit": limit}

    if search:
        search_clause = "AND (toLower(f.front) CONTAINS toLower($search) OR toLower(f.back) CONTAINS toLower($search))"
        params["search"] = search

    label_clause = ""
    if label:
        label_clause = "AND f.labels CONTAINS $label"
        params["label"] = label

    rows = await run_query(
        f"""
        MATCH (d:Deck {{user_id: $user_id}})-[:CONTAINS]->(f:Flashcard)
        WHERE 1=1 {archived_clause} {search_clause} {label_clause}
        RETURN f, d.name AS deck_name, d.id AS deck_id_ref, d.color AS deck_color
        ORDER BY
          CASE WHEN f.pinned = true THEN 0 ELSE 1 END ASC,
          coalesce(f.updated_at, f.created_at) DESC
        LIMIT $limit
        """,
        params,
    )
    result = []
    for r in rows:
        note = _card(r["f"])
        note["deck_name"] = r.get("deck_name", "")
        result.append(note)
    return result


# ─── AI Card Generation ────────────────────────────────────────────────────────

async def generate_cards_from_node(
    node_id: str,
    deck_id: str,
    count: int = 5,
) -> list[dict]:
    from apps.ai.services.llm import generate as llm_generate

    rows = await run_query(
        "MATCH (n:KnowledgeNode {id: $id}) RETURN n.name AS name, n.content AS content",
        {"id": node_id},
    )
    if not rows:
        raise ValueError(f"KnowledgeNode {node_id} not found")

    node = rows[0]
    prompt = (
        f"Generate {count} flashcards from this knowledge node.\n\n"
        f"Node: {node['name']}\nContent: {node['content']}\n\n"
        "Return a JSON array with objects having 'front' (question) and 'back' (answer). "
        "Questions should test understanding. Answers: concise but complete.\n"
        "JSON only, no markdown fences."
    )

    raw = (await llm_generate(prompt, temperature=0.4)).strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1].lstrip("json").strip()
    if raw.endswith("```"):
        raw = raw[: raw.rfind("```")].strip()

    cards_data = json.loads(raw)
    created = []
    for c in cards_data[:count]:
        card = await create_flashcard(deck_id, c["front"], c["back"], source_node_id=node_id)
        created.append(card)

    return created


async def get_due_count(user_id: str) -> int:
    now = datetime.now(UTC).isoformat()
    rows = await run_query(
        """
        MATCH (d:Deck {user_id: $user_id})-[:CONTAINS]->(f:Flashcard)
        WHERE f.due_date <= $now
        RETURN count(f) AS total
        """,
        {"user_id": user_id, "now": now},
    )
    return int(rows[0]["total"]) if rows else 0
