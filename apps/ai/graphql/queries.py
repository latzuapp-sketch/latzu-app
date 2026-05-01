"""GraphQL Query resolvers for the AI Service."""

import asyncio
import json
from typing import Optional

import strawberry

from apps.ai.graphql.types import (
    AgentIntentGQL,
    AgentNetworkStatusGQL,
    AgentSummaryGQL,
    ChatMessageGQL,
    ChatSessionGQL,
    DailyBriefingGQL,
    DeckGQL,
    DueCountGQL,
    FocusSignalGQL,
    FlashcardGQL,
    GoalNodeGQL,
    InteractionStatsGQL,
    KnowledgeNodeDetail,
    KnowledgeNodeGQL,
    KnowledgeNodeList,
    KnowledgeRelationshipGQL,
    KnowledgeStatsGQL,
    LibraryBookChapterGQL,
    LibraryBookExerciseGQL,
    LibraryBookGQL,
    LifeAreaGQL,
    PlanHealthGQL,
    RecommendationGQL,
    SearchResultItemGQL,
    SerendipityNodeGQL,
    SessionHistoryResult,
    StudyContentGQL,
    StudyNotificationGQL,
    UserMemoryGQL,
    UserModelGQL,
    UserStatsGQL,
)
from apps.ai.services import chat as chat_service
from apps.ai.services.memory import (
    get_recommendations,
    get_user_memory,
    record_node_interaction,
)
from core.auth import require_user
from core.db import run_query


# ─── Global search helpers ────────────────────────────────────────────────────

def _snippet(text: str, q: str, max_len: int = 120) -> str:
    if not text:
        return ""
    lo = text.lower()
    idx = lo.find(q.lower())
    if idx == -1:
        return text[:max_len] + ("…" if len(text) > max_len else "")
    start = max(0, idx - 40)
    end = min(len(text), start + max_len)
    snippet = text[start:end]
    if start > 0:
        snippet = "…" + snippet
    if end < len(text):
        snippet += "…"
    return snippet


async def _search_knowledge(user_id: str, q: str, limit: int) -> list[SearchResultItemGQL]:
    cypher = """
    MATCH (n:KnowledgeNode)
    WHERE (n.user_id = $user_id OR n.user_id IS NULL)
      AND NOT (n.source_ref STARTS WITH 'curated:')
      AND (toLower(n.name) CONTAINS $q OR toLower(n.content) CONTAINS $q)
    RETURN n
    ORDER BY CASE WHEN toLower(n.name) CONTAINS $q THEN 0 ELSE 1 END, n.name
    LIMIT $limit
    """
    rows = await run_query(cypher, {"user_id": user_id, "q": q, "limit": limit})
    return [
        SearchResultItemGQL(
            id=r["n"].get("id", ""),
            title=r["n"].get("name", ""),
            snippet=_snippet(r["n"].get("content", ""), q),
            result_type="knowledge",
            url="/knowledge",
            metadata=json.dumps({"type": r["n"].get("type", ""), "sourceRef": r["n"].get("source_ref")}),
        )
        for r in rows
    ]


async def _search_books(q: str, limit: int) -> list[SearchResultItemGQL]:
    cypher = """
    MATCH (n:KnowledgeNode)
    WHERE n.source_ref STARTS WITH 'curated:'
      AND (toLower(n.name) CONTAINS $q OR toLower(coalesce(n.author,'')) CONTAINS $q)
    RETURN n
    ORDER BY CASE WHEN toLower(n.name) CONTAINS $q THEN 0 ELSE 1 END
    LIMIT $limit
    """
    rows = await run_query(cypher, {"q": q, "limit": limit})
    results = []
    for r in rows:
        n = r["n"]
        book_id = n.get("book_id") or n.get("id", "").replace("book::", "")
        results.append(SearchResultItemGQL(
            id=n.get("id", ""),
            title=n.get("name", ""),
            snippet=(n.get("summary") or "")[:120],
            result_type="book",
            url=f"/library/{book_id}",
            metadata=json.dumps({"author": n.get("author"), "year": n.get("year"), "category": n.get("category")}),
        ))
    return results


async def _search_notes(user_id: str, q: str, limit: int) -> list[SearchResultItemGQL]:
    cypher = """
    MATCH (d:Deck {user_id: $user_id})-[:CONTAINS]->(f:Flashcard)
    WHERE (f.archived IS NULL OR f.archived = false)
      AND (toLower(coalesce(f.front,'')) CONTAINS $q OR toLower(coalesce(f.back,'')) CONTAINS $q)
    RETURN f
    ORDER BY CASE WHEN toLower(coalesce(f.front,'')) CONTAINS $q THEN 0 ELSE 1 END
    LIMIT $limit
    """
    rows = await run_query(cypher, {"user_id": user_id, "q": q, "limit": limit})
    return [
        SearchResultItemGQL(
            id=r["f"].get("id", ""),
            title=(r["f"].get("front") or "")[:80],
            snippet=_snippet(r["f"].get("back", ""), q, 100),
            result_type="note",
            url=f"/notes/{r['f'].get('id', '')}",
            metadata=json.dumps({"pinned": r["f"].get("pinned", False), "color": r["f"].get("color")}),
        )
        for r in rows
    ]


async def _search_plans(q: str, limit: int) -> list[SearchResultItemGQL]:
    cypher = """
    MATCH (e:EntityInstance {entity_type: 'ActionPlan'})
    WHERE toLower(e.properties) CONTAINS $q
    RETURN e
    LIMIT $limit
    """
    rows = await run_query(cypher, {"q": q, "limit": limit})
    results = []
    for r in rows:
        e = r["e"]
        try:
            props = json.loads(e.get("properties", "{}"))
        except Exception:
            props = {}
        title = props.get("title") or props.get("name") or "Plan sin título"
        results.append(SearchResultItemGQL(
            id=e.get("id", ""),
            title=title,
            snippet=_snippet(props.get("description", ""), q, 100),
            result_type="plan",
            url=f"/plans/{e.get('id', '')}",
            metadata=json.dumps({"status": props.get("status", "")}),
        ))
    return results


async def _search_chat_sessions(user_id: str, q: str, limit: int) -> list[SearchResultItemGQL]:
    cypher = """
    MATCH (s:ChatSession {user_id: $user_id})
    WHERE toLower(s.title) CONTAINS $q
    RETURN s
    ORDER BY s.updated_at DESC
    LIMIT $limit
    """
    rows = await run_query(cypher, {"user_id": user_id, "q": q, "limit": limit})
    return [
        SearchResultItemGQL(
            id=r["s"].get("session_id", ""),
            title=r["s"].get("title", ""),
            snippet="",
            result_type="chat",
            url="/chat",
            metadata=json.dumps({"sessionId": r["s"].get("session_id"), "updatedAt": r["s"].get("updated_at")}),
        )
        for r in rows
    ]


@strawberry.type
class Query:
    # ─── Chat ─────────────────────────────────────────────────────────────────

    @strawberry.field(description="List chat sessions for a user, most recent first")
    async def chat_sessions(
        self,
        user_id: Optional[str] = None,
    ) -> list[ChatSessionGQL]:
        rows = await chat_service.list_sessions(user_id=user_id)
        return [
            ChatSessionGQL(
                session_id=r["session_id"],
                title=r.get("title", ""),
                created_at=r.get("created_at"),
                updated_at=r.get("updated_at"),
                message_count=r.get("message_count", 0),
            )
            for r in rows
        ]

    @strawberry.field(description="Get the full message history for a chat session")
    async def chat_history(self, session_id: str) -> Optional[SessionHistoryResult]:
        messages = await chat_service.get_session_history(session_id)
        if messages is None:
            return None
        return SessionHistoryResult(
            session_id=session_id,
            messages=[
                ChatMessageGQL(
                    role=m.role,
                    content=m.content,
                    timestamp=m.timestamp.isoformat() if m.timestamp else None,
                )
                for m in messages
            ],
        )

    # ─── Biblioteca / Knowledge nodes ─────────────────────────────────────────

    @strawberry.field(
        description=(
            "List KnowledgeNodes with optional full-text search and filtering. "
            "If user_id is provided, returns user's private nodes + public/global nodes. "
            "Results are paginated (default limit 50)."
        )
    )
    async def knowledge_nodes(
        self,
        search: Optional[str] = None,
        node_type: Optional[str] = None,
        source_ref: Optional[str] = None,
        user_id: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
    ) -> KnowledgeNodeList:
        # With user_id: show user's private nodes + nodes without an owner (global/legacy)
        # Without user_id: show only public/global nodes
        if user_id:
            visibility_filter = (
                "AND (n.user_id = $user_id OR n.user_id IS NULL OR n.visibility = 'public')"
            )
        else:
            visibility_filter = "AND (n.user_id IS NULL OR n.visibility = 'public')"

        where_clause = f"""
            WHERE ($search IS NULL OR
                   toLower(n.name) CONTAINS toLower($search) OR
                   toLower(n.content) CONTAINS toLower($search))
              AND ($node_type IS NULL OR n.type = $node_type)
              AND ($source_ref IS NULL OR n.source_ref = $source_ref)
              {visibility_filter}
        """
        params = {
            "search": search,
            "node_type": node_type,
            "source_ref": source_ref,
            "user_id": user_id,
            "skip": skip,
            "limit": limit,
        }

        # Run count and data queries in parallel — avoids loading all nodes into memory
        count_cypher = f"MATCH (n:KnowledgeNode) {where_clause} RETURN count(n) AS total"
        data_cypher = f"""
            MATCH (n:KnowledgeNode) {where_clause}
            ORDER BY n.name ASC SKIP $skip LIMIT $limit
            RETURN n
        """
        (count_rows, data_rows) = await asyncio.gather(
            run_query(count_cypher, params),
            run_query(data_cypher, params),
        )

        total = count_rows[0]["total"] if count_rows else 0
        items = []
        for r in data_rows:
            node = r["n"]
            raw_props = node.get("properties")
            if raw_props is None:
                props_json = None
            elif isinstance(raw_props, str):
                props_json = raw_props  # already a JSON string
            else:
                props_json = json.dumps(dict(raw_props))
            items.append(KnowledgeNodeGQL(
                id=node["id"],
                name=node["name"],
                type=node["type"],
                content=node.get("content", ""),
                source_ref=node.get("source_ref"),
                properties=props_json,
            ))

        return KnowledgeNodeList(items=items, total=total)

    @strawberry.field(description="Get a single KnowledgeNode with all its relationships")
    async def knowledge_node(
        self,
        id: str,
        user_id: Optional[str] = None,
    ) -> Optional[KnowledgeNodeDetail]:
        # Fetch node + relationships in a single query; record interaction in parallel
        node_query = run_query(
            """
            MATCH (n:KnowledgeNode {id: $id})
            OPTIONAL MATCH (n)-[r_out]->(m_out:KnowledgeNode)
            OPTIONAL MATCH (p_in:KnowledgeNode)-[r_in]->(n)
            WITH n,
                 collect(CASE WHEN r_out IS NOT NULL
                              THEN {rel_type: type(r_out), node_id: m_out.id,
                                    node_name: m_out.name, node_type: m_out.type}
                         END) AS out_rels,
                 collect(CASE WHEN r_in IS NOT NULL
                              THEN {rel_type: type(r_in), node_id: p_in.id,
                                    node_name: p_in.name, node_type: p_in.type}
                         END) AS in_rels
            RETURN n, out_rels, in_rels
            """,
            {"id": id},
        )

        interaction_coro = (
            record_node_interaction(user_id, id, "viewed")
            if user_id
            else asyncio.sleep(0)
        )

        rows, _ = await asyncio.gather(node_query, interaction_coro)

        if not rows:
            return None

        row = rows[0]
        node = row["n"]

        relationships: list[KnowledgeRelationshipGQL] = [
            KnowledgeRelationshipGQL(
                rel_type=r["rel_type"],
                node_id=r["node_id"],
                node_name=r["node_name"],
                node_type=r["node_type"],
                direction="outgoing",
            )
            for r in (row["out_rels"] or [])
            if r
        ] + [
            KnowledgeRelationshipGQL(
                rel_type=r["rel_type"],
                node_id=r["node_id"],
                node_name=r["node_name"],
                node_type=r["node_type"],
                direction="incoming",
            )
            for r in (row["in_rels"] or [])
            if r
        ]

        return KnowledgeNodeDetail(
            id=node["id"],
            name=node["name"],
            type=node["type"],
            content=node.get("content", ""),
            source_ref=node.get("source_ref"),
            relationships=relationships,
        )

    @strawberry.field(
        description="Global statistics about the knowledge graph stored in Neo4j"
    )
    async def knowledge_stats(
        self,
        user_id: Optional[str] = None,
    ) -> KnowledgeStatsGQL:
        if user_id:
            node_cypher = """
                MATCH (n:KnowledgeNode)
                WHERE n.user_id = $uid OR n.user_id IS NULL
                RETURN count(n) AS total_nodes,
                       collect(DISTINCT n.type) AS node_types,
                       collect(DISTINCT n.source_ref) AS source_refs
            """
            node_params: dict = {"uid": user_id}
        else:
            node_cypher = """
                MATCH (n:KnowledgeNode)
                RETURN count(n) AS total_nodes,
                       collect(DISTINCT n.type) AS node_types,
                       collect(DISTINCT n.source_ref) AS source_refs
            """
            node_params = {}

        node_rows, rel_rows = await asyncio.gather(
            run_query(node_cypher, node_params),
            run_query(
                "MATCH (a:KnowledgeNode)-[r]->(b:KnowledgeNode) RETURN count(r) AS total_relationships",
                {},
            ),
        )

        r0 = node_rows[0] if node_rows else {}
        r1 = rel_rows[0] if rel_rows else {}

        return KnowledgeStatsGQL(
            total_nodes=r0.get("total_nodes", 0),
            total_relationships=r1.get("total_relationships", 0),
            node_types=[t for t in (r0.get("node_types") or []) if t],
            source_refs=[s for s in (r0.get("source_refs") or []) if s],
        )

    # ─── Library books ────────────────────────────────────────────────────────

    @strawberry.field(description="List curated library books stored in Neo4j")
    async def library_books(
        self,
        category: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 200,
    ) -> list[LibraryBookGQL]:
        cypher = """
            MATCH (n:KnowledgeNode)
            WHERE n.type = 'book'
              AND n.source_ref STARTS WITH 'curated:'
              AND ($category IS NULL OR n.category = $category)
              AND ($search IS NULL
                   OR toLower(n.name) CONTAINS toLower($search)
                   OR toLower(coalesce(n.author,'')) CONTAINS toLower($search))
            RETURN n
            ORDER BY n.name ASC
            LIMIT $limit
        """
        rows = await run_query(cypher, {"category": category, "search": search, "limit": limit})

        def _parse(val) -> list:
            if not val:
                return []
            if isinstance(val, list):
                return val
            try:
                return json.loads(val)
            except Exception:
                return []

        books = []
        for r in rows:
            n = r["n"]
            chapters = [
                LibraryBookChapterGQL(title=c["title"], content=c["content"])
                for c in _parse(n.get("chapters"))
                if isinstance(c, dict) and c.get("title")
            ]
            exercises = [
                LibraryBookExerciseGQL(prompt=e["prompt"], type=e.get("type", "reflection"))
                for e in _parse(n.get("exercises"))
                if isinstance(e, dict) and e.get("prompt")
            ]
            books.append(LibraryBookGQL(
                id=n["id"],
                book_id=n.get("book_id") or n["id"].removeprefix("book::"),
                title=n.get("title") or n.get("name", ""),
                author=n.get("author", ""),
                year=int(n.get("year") or 0),
                category=n.get("category", ""),
                cover_gradient=n.get("cover_gradient", "from-slate-500 to-slate-700"),
                pages=int(n.get("pages") or 0),
                read_minutes=int(n.get("read_minutes") or 0),
                summary=n.get("summary", ""),
                overview=n.get("overview", ""),
                tags=_parse(n.get("tags")),
                insights=_parse(n.get("insights")),
                chapters=chapters,
                analysis=n.get("analysis", ""),
                critiques=_parse(n.get("critiques")),
                exercises=exercises,
                ai_context=n.get("ai_context", ""),
            ))
        return books

    # ─── Personalisation ──────────────────────────────────────────────────────

    @strawberry.field(
        description=(
            "Get personalised KnowledgeNode recommendations for a user. "
            "Uses graph traversal from owned nodes + interest matching from UserMemory."
        )
    )
    async def recommendations(
        self,
        user_id: str,
        limit: int = 8,
    ) -> list[RecommendationGQL]:
        results = await get_recommendations(user_id, limit=limit)
        return [
            RecommendationGQL(
                id=r["id"],
                name=r["name"],
                type=r["type"],
                content=r.get("content", ""),
                source_ref=r.get("source_ref"),
                connection_strength=r.get("connection_strength", 0),
                reason=r.get("reason", "interest_match"),
            )
            for r in results
        ]

    @strawberry.field(
        description="Get the AI-generated learning memory/profile for a user"
    )
    async def user_memory(self, user_id: str) -> Optional[UserMemoryGQL]:
        memory = await get_user_memory(user_id)
        if not memory["summary"] and not memory["interests"]:
            return None

        return UserMemoryGQL(
            user_id=user_id,
            summary=memory["summary"],
            interests=memory["interests"],
            knowledge_gaps=memory["knowledge_gaps"],
            learning_style=memory["learning_style"],
            session_count=memory["session_count"],
            message_count=memory["message_count"],
            updated_at=memory.get("updated_at"),
        )

    @strawberry.field(
        description="Aggregate stats for a user's personalised knowledge graph"
    )
    async def user_stats(self, user_id: str) -> UserStatsGQL:
        node_rows, rel_rows, mem_rows = await asyncio.gather(
            run_query(
                "MATCH (u:User {id: $uid})-[:OWNS]->(n:KnowledgeNode) RETURN count(n) AS c",
                {"uid": user_id},
            ),
            run_query(
                """
                MATCH (u:User {id: $uid})-[:OWNS]->(a:KnowledgeNode)
                MATCH (a)-[r]->(b:KnowledgeNode)
                WHERE (u)-[:OWNS]->(b)
                RETURN count(r) AS c
                """,
                {"uid": user_id},
            ),
            run_query(
                "MATCH (m:UserMemory {user_id: $uid}) "
                "RETURN m.session_count AS sc, m.message_count AS mc",
                {"uid": user_id},
            ),
        )
        mem = mem_rows[0] if mem_rows else {}
        return UserStatsGQL(
            owned_nodes=node_rows[0]["c"] if node_rows else 0,
            owned_relationships=rel_rows[0]["c"] if rel_rows else 0,
            session_count=mem.get("sc") or 0,
            message_count=mem.get("mc") or 0,
        )

    # ─── Spaced Repetition ────────────────────────────────────────────────────

    @strawberry.field(description="List all decks for the current user")
    async def decks(self, user_id: str) -> list[DeckGQL]:
        from apps.ai.services.srs import get_decks
        rows = await get_decks(user_id)
        return [
            DeckGQL(
                id=r["id"], user_id=user_id, name=r["name"],
                description=r.get("description") or "",
                color=r.get("color") or "teal",
                created_at=r.get("created_at") or "",
                card_count=int(r.get("card_count") or 0),
                due_count=int(r.get("due_count") or 0),
                new_count=int(r.get("new_count") or 0),
            )
            for r in rows
        ]

    @strawberry.field(description="All notes across all notebooks (flat Google Keep view)")
    async def all_notes(
        self,
        user_id: str,
        search: Optional[str] = None,
        include_archived: bool = False,
        label: Optional[str] = None,
    ) -> list[FlashcardGQL]:
        from apps.ai.services.srs import get_all_user_notes
        notes = await get_all_user_notes(user_id, search, include_archived, label)
        return [FlashcardGQL(**n) for n in notes]

    @strawberry.field(description="Get all cards in a deck")
    async def deck_cards(self, deck_id: str) -> list[FlashcardGQL]:
        from apps.ai.services.srs import get_deck_cards
        return [FlashcardGQL(**c) for c in await get_deck_cards(deck_id)]

    @strawberry.field(description="Get cards due for review (all decks or specific deck)")
    async def due_cards(
        self,
        user_id: str,
        deck_id: Optional[str] = None,
        limit: int = 20,
    ) -> list[FlashcardGQL]:
        from apps.ai.services.srs import get_due_cards
        return [FlashcardGQL(**c) for c in await get_due_cards(user_id, deck_id, limit)]

    @strawberry.field(description="Total cards due for review across all decks")
    async def due_card_count(self, user_id: str) -> DueCountGQL:
        from apps.ai.services.srs import get_due_count
        return DueCountGQL(total=await get_due_count(user_id))

    # ─── Briefing & Serendipity ───────────────────────────────────────────────

    @strawberry.field(description="Random knowledge nodes for Serendipity rediscovery")
    async def serendipity(
        self,
        user_id: str,
        limit: int = 5,
    ) -> list[SerendipityNodeGQL]:
        from apps.ai.services.briefing import get_serendipity_nodes
        rows = await get_serendipity_nodes(user_id, limit)
        return [
            SerendipityNodeGQL(
                id=r.get("id", ""),
                name=r.get("name", ""),
                type=r.get("type", "concept"),
                content=r.get("content", ""),
                source_ref=r.get("source_ref"),
            )
            for r in rows
        ]

    @strawberry.field(description="AI-generated personalized daily briefing")
    async def daily_briefing(
        self,
        user_id: str,
        user_name: str = "Usuario",
    ) -> DailyBriefingGQL:
        from apps.ai.services.briefing import generate_daily_briefing
        result = await generate_daily_briefing(user_id, user_name)
        return DailyBriefingGQL(
            headline=result["headline"],
            message=result["message"],
            suggestion=result["suggestion"],
            mood=result["mood"],
            notes_due=result["notes_due"],
            active_plans=result["active_plans"],
            generated_at=result["generated_at"],
        )

    @strawberry.field(description="Fetch study notifications for the current user")
    async def study_notifications(
        self,
        info: strawberry.types.Info,
        unread_only: bool = False,
        limit: int = 20,
    ) -> list[StudyNotificationGQL]:
        from apps.ai.services.study_notifications import get_notifications
        user_id = require_user(info).user_id
        notifs = await get_notifications(user_id, unread_only=unread_only, limit=limit)
        return [
            StudyNotificationGQL(
                id=n["id"],
                message=n["message"],
                type=n["type"],
                action=str(n["action"]) if n.get("action") else None,
                read=bool(n["read"]),
                created_at=n["created_at"],
            )
            for n in notifs
        ]

    @strawberry.field(description="Get pre-generated content for a task (quiz questions, flashcard deck, lesson)")
    async def task_content(
        self,
        task_id: str,
        info: strawberry.types.Info,
    ) -> Optional[StudyContentGQL]:
        from apps.ai.services.study_content import get_content
        result = await get_content(task_id)
        if not result:
            return None
        return StudyContentGQL(
            task_id=result["task_id"],
            content_type=result["content_type"],
            content=result["content"],
            based_on_outcome=result.get("based_on_outcome"),
            generated_at=result["generated_at"],
        )

    # ─── Organizer agent ──────────────────────────────────────────────────────

    @strawberry.field(description="List AgentIntent proposals for a user (organizer agent output)")
    async def agent_intents(
        self,
        user_id: str,
        status: Optional[str] = None,
        limit: int = 20,
    ) -> list[AgentIntentGQL]:
        from apps.ai.services.organizer import get_agent_intents
        rows = await get_agent_intents(user_id, status=status, limit=limit)
        return [
            AgentIntentGQL(
                id=r["id"],
                type=r["type"],
                title=r["title"],
                description=r.get("description", ""),
                risk=r["risk"],
                status=r["status"],
                payload=r.get("payload") or "{}",
                created_at=r.get("created_at", ""),
            )
            for r in rows
        ]

    @strawberry.field(description="Aggregate interaction statistics for a user")
    async def user_interaction_stats(self, user_id: str) -> InteractionStatsGQL:
        from apps.ai.services.interactions import get_interaction_stats
        stats = await get_interaction_stats(user_id)
        return InteractionStatsGQL(
            total_events=stats["total_events"],
            unique_targets=stats["unique_targets"],
            event_types=stats["event_types"],
            last_reflection=stats.get("last_reflection"),
        )

    @strawberry.field(description="Persistent mental model of the user built by the organizer agent")
    async def user_model(self, user_id: str) -> Optional[UserModelGQL]:
        from apps.ai.services.organizer import get_or_create_user_model
        import json
        m = await get_or_create_user_model(user_id)
        return UserModelGQL(
            user_id=user_id,
            life_areas=json.dumps(m.get("life_areas", []), ensure_ascii=False),
            current_focus=m.get("current_focus", ""),
            long_term_goals=json.dumps(m.get("long_term_goals", []), ensure_ascii=False),
            momentum_topics=json.dumps(m.get("momentum_topics", []), ensure_ascii=False),
            stale_areas=json.dumps(m.get("stale_areas", []), ensure_ascii=False),
            blockers=json.dumps(m.get("blockers", []), ensure_ascii=False),
            behavior_patterns=json.dumps(m.get("behavior_patterns", []), ensure_ascii=False),
            knowledge_frontier=json.dumps(m.get("knowledge_frontier", []), ensure_ascii=False),
            graph_health=m.get("graph_health", "unknown"),
            model_version=int(m.get("model_version") or 0),
            last_deep_reflection=m.get("last_deep_reflection"),
            updated_at=m.get("updated_at"),
        )

    @strawberry.field(description="Focus signals queued by the organizer agent for delivery")
    async def focus_signals(
        self,
        user_id: str,
        status: Optional[str] = None,
        limit: int = 20,
    ) -> list[FocusSignalGQL]:
        from apps.ai.services.organizer import get_focus_signals
        rows = await get_focus_signals(user_id, status=status, limit=limit)
        return [
            FocusSignalGQL(
                id=r["id"],
                message=r["message"],
                type=r["type"],
                deliver_at=r.get("deliver_at", ""),
                context=r.get("context", ""),
                related_node_ids=r.get("related_node_ids") or "[]",
                action_payload=r.get("action_payload") or "{}",
                status=r["status"],
                created_at=r.get("created_at", ""),
                response_options=r.get("response_options") or "[]",
                was_effective=r.get("was_effective"),
                user_response=r.get("user_response"),
                responded_at=r.get("responded_at"),
            )
            for r in rows
        ]

    @strawberry.field(description="List GoalNodes for a user, optionally filtered by status")
    async def user_goals(
        self,
        user_id: str,
        status: Optional[str] = None,
    ) -> list[GoalNodeGQL]:
        from apps.ai.services.goal_engine import get_user_goals
        goals = await get_user_goals(user_id, status=status or None)
        return [
            GoalNodeGQL(
                id=g["id"],
                user_id=g["user_id"],
                title=g["title"],
                raw_statement=g["raw_statement"],
                status=g["status"],
                why=g["why"],
                success_criteria=g["success_criteria"],
                deadline=g["deadline"],
                time_per_week=g["time_per_week"],
                current_level=g["current_level"],
                main_blocker=g["main_blocker"],
                progress_score=g["progress_score"],
                plan_id=g["plan_id"],
                clarification_step=g["clarification_step"],
                pending_question_signal_id=g["pending_question_signal_id"],
                source=g["source"],
                last_activity=g["last_activity"],
                created_at=g["created_at"],
                updated_at=g["updated_at"],
            )
            for g in goals
        ]

    @strawberry.field(description="Auto-detected life area clusters for a user")
    async def life_areas(self, user_id: str) -> list[LifeAreaGQL]:
        from apps.ai.services.organizer import get_life_areas
        rows = await get_life_areas(user_id)
        return [
            LifeAreaGQL(
                id=r.get("id", ""),
                name=r.get("name", ""),
                description=r.get("description", ""),
                confidence=float(r.get("confidence") or 0.0),
                last_active=r.get("last_active"),
                created_at=r.get("created_at"),
                node_count=int(r.get("node_count") or 0),
            )
            for r in rows
        ]

    # ─── Planning Intelligence ──────────────────────────────────────────────

    @strawberry.field(description="Get cached health metrics for a specific plan (computes fresh if no cache)")
    async def plan_health(self, plan_id: str) -> Optional[PlanHealthGQL]:
        from apps.ai.services.plan_health import get_plan_health
        h = await get_plan_health(plan_id)
        if not h:
            return None
        return PlanHealthGQL(
            plan_id=h["plan_id"],
            user_id=h["user_id"],
            score=h["score"],
            status=h["status"],
            total_tasks=h["total_tasks"],
            done_tasks=h["done_tasks"],
            in_progress_tasks=h["in_progress_tasks"],
            completion_pct=h["completion_pct"],
            days_remaining=h.get("days_remaining"),
            projected_completion=h.get("projected_completion"),
            days_since_activity=int(h.get("days_since_activity") or 0),
            risk_factors=h.get("risk_factors") or [],
            recommendation=h.get("recommendation", ""),
            updated_at=h.get("updated_at"),
        )

    @strawberry.field(description="Get cached health for all plans belonging to a user")
    async def all_plan_health(self, user_id: str) -> list[PlanHealthGQL]:
        from apps.ai.services.plan_health import get_all_plan_health
        rows = await get_all_plan_health(user_id)
        return [
            PlanHealthGQL(
                plan_id=h["plan_id"],
                user_id=h["user_id"],
                score=h["score"],
                status=h["status"],
                total_tasks=h["total_tasks"],
                done_tasks=h["done_tasks"],
                in_progress_tasks=h["in_progress_tasks"],
                completion_pct=h["completion_pct"],
                days_remaining=h.get("days_remaining"),
                projected_completion=h.get("projected_completion"),
                days_since_activity=int(h.get("days_since_activity") or 0),
                risk_factors=h.get("risk_factors") or [],
                recommendation=h.get("recommendation", ""),
                updated_at=h.get("updated_at"),
            )
            for h in rows
        ]

    # ─── Global search ────────────────────────────────────────────────────────

    @strawberry.field(
        description=(
            "Cross-content global search. Searches knowledge nodes, books, notes, "
            "ActionPlan entities, and chat sessions in parallel. Returns up to `limit` "
            "results grouped by type. Minimum query length: 2 characters."
        )
    )
    async def global_search(
        self,
        user_id: str,
        query: str,
        limit: int = 12,
    ) -> list[SearchResultItemGQL]:
        q = query.strip()
        if len(q) < 2:
            return []

        per_type = max(2, limit // 3)
        groups = await asyncio.gather(
            _search_knowledge(user_id, q, per_type),
            _search_books(q, per_type),
            _search_notes(user_id, q, per_type),
            _search_plans(q, per_type),
            _search_chat_sessions(user_id, q, 2),
        )
        merged: list[SearchResultItemGQL] = []
        for group in groups:
            merged.extend(group)
        return merged[:limit]

    # ─── Agent Network ────────────────────────────────────────────────────────

    @strawberry.field(description="Status of the full multi-agent network for a user")
    async def agent_network_status(self, user_id: str) -> AgentNetworkStatusGQL:
        import json as _json
        from apps.ai.services.agent_bus import get_all_summaries_for_status
        from apps.ai.services.organizer import get_or_create_user_model

        summaries_raw, user_model, pending_counts = await asyncio.gather(
            get_all_summaries_for_status(user_id),
            get_or_create_user_model(user_id),
            run_query(
                """
                MATCH (i:AgentIntent {user_id: $uid, status: 'pending'}) WITH count(i) AS ip
                MATCH (f:FocusSignal {user_id: $uid, status: 'pending'}) RETURN ip, count(f) AS fp
                """,
                {"uid": user_id},
            ),
        )

        agents = [
            AgentSummaryGQL(
                agent_name=s["agent_name"],
                insights=s["insights"],
                recommendations=_json.dumps(s["recommendations"], ensure_ascii=False),
                metadata=_json.dumps(s["metadata"], ensure_ascii=False),
                updated_at=s["updated_at"] or "",
            )
            for s in summaries_raw
        ]

        counts = pending_counts[0] if pending_counts else {}
        return AgentNetworkStatusGQL(
            agents=agents,
            last_deep_reflection=user_model.get("last_deep_reflection"),
            graph_health=user_model.get("graph_health", "unknown"),
            total_intents_pending=int(counts.get("ip") or 0),
            total_signals_pending=int(counts.get("fp") or 0),
        )
