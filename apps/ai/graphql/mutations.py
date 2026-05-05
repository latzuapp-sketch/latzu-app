"""GraphQL Mutation resolvers for the AI Service."""

import re
from typing import Optional

import strawberry
from strawberry.types import Info

from apps.ai.graphql.types import (
    ActionResult,
    ButtonActionResult,
    DeckGQL,
    DeleteResult,
    ExtractionResult,
    FlashcardGQL,
    GoalNodeGQL,
    KnowledgeNodeGQL,
    LearningScheduleResultGQL,
    OnboardingPreviewGQL,
    OrganizedPlanTaskGQL,
    PersonalizationResult,
    QuickCaptureResultGQL,
    RecommendationGQL,
    RecordInteractionResult,
    RecordOutcomeResult,
    ScheduledEventGQL,
    SendMessageResult,
    StudyContentGQL,
    ToolCallGQL,
    UserMemoryGQL,
    WorkspaceOrganizeResultGQL,
    WorkspaceSuggestionGQL,
    YouTubeResult,
)
from apps.ai.models.extraction import ContentType, ExtractionRequest
from apps.ai.services import chat as chat_service
from apps.ai.services.extraction import extract_and_save
from apps.ai.services.memory import (
    get_recommendations,
    get_user_context,
    record_node_interaction,
    update_user_context_from_session,
)
from apps.ai.services.youtube import process_youtube_url
from core.auth import require_user
from core.db import run_query, run_write


async def _assert_deck_owner(user_id: str, deck_id: str) -> None:
    rows = await run_query(
        "MATCH (d:Deck {id: $id}) RETURN d.user_id AS uid",
        {"id": deck_id},
    )
    if not rows:
        raise ValueError(f"Deck not found")
    if rows[0].get("uid") != user_id:
        raise PermissionError("Not authorized to access this deck")


async def _assert_card_owner(user_id: str, card_id: str) -> None:
    rows = await run_query(
        "MATCH (d:Deck)-[:CONTAINS]->(f:Flashcard {id: $id}) RETURN d.user_id AS uid",
        {"id": card_id},
    )
    if not rows:
        raise ValueError(f"Card not found")
    if rows[0].get("uid") != user_id:
        raise PermissionError("Not authorized to access this card")


def _parse_video_id(url: str) -> Optional[str]:
    match = re.search(r"(?:v=|/v/|youtu\.be/|/embed/)([A-Za-z0-9_-]{11})", url)
    return match.group(1) if match else None


# ─── Input types ──────────────────────────────────────────────────────────────

@strawberry.input
class UserProfileInput:
    """Minimal user profile passed from the frontend session."""
    user_id: str
    profile_type: Optional[str] = None
    experience: Optional[str] = None
    name: Optional[str] = None
    goals: Optional[list[str]] = None
    interests: Optional[list[str]] = None


@strawberry.input
class AttachmentInput:
    """A file or link attached to a chat message."""
    type: str                   # "image" | "pdf" | "link"
    data: str                   # base64 data-URI for files; raw URL for links
    mime_type: Optional[str] = None   # e.g. "image/jpeg", "application/pdf"
    name: Optional[str] = None        # original filename


@strawberry.input
class SendMessageInput:
    message: str
    session_id: Optional[str] = None
    use_rag: bool = True
    user_profile: Optional[UserProfileInput] = None
    attachments: Optional[list[AttachmentInput]] = None
    content_generation: bool = False  # True → use content_model_name (quizzes, lessons, etc.)


@strawberry.input
class ExtractTextInput:
    text: str
    source_ref: str = ""
    hint: Optional[str] = strawberry.field(
        default=None,
        description="Force a strategy: narrative | informative | universal",
    )
    user_id: Optional[str] = None
    visibility: str = "private"  # "private" | "public"


@strawberry.input
class UpdateKnowledgeNodeInput:
    name: Optional[str] = None
    content: Optional[str] = None


@strawberry.input
class RewriteContentInput:
    """Ask the AI to rewrite a KnowledgeNode's content following an instruction.

    Modes are preset shortcuts (improve, summarize, expand, simplify).
    Pass `instruction` with a free-form prompt for anything custom.
    Either `mode` or `instruction` (or both) must be provided.
    """
    node_id: str
    instruction: Optional[str] = None
    mode: Optional[str] = None  # "improve" | "summarize" | "expand" | "simplify" | "custom"


@strawberry.type
class RewriteContentResult:
    node_id: str
    original: str
    rewritten: str


@strawberry.input
class InteractionEventInput:
    """One row of the client-side telemetry buffer."""
    event_type: str
    target_id: Optional[str] = None
    target_type: Optional[str] = None
    workspace_id: Optional[str] = None
    duration_ms: Optional[int] = None


@strawberry.input
class PersonalizeUserInput:
    """Onboarding data used to create the initial workspace structure for a new user."""
    profile_type: str
    experience: Optional[str] = None
    learning_style: Optional[str] = None
    interests: Optional[list[str]] = None
    goals: Optional[list[str]] = None
    # estudiante fields
    university: Optional[str] = None
    career: Optional[str] = None
    semester: Optional[str] = None
    country: Optional[str] = None
    # aprendiz fields
    study_focus: Optional[str] = None
    # New deep-profile fields
    motivations: Optional[list[str]] = None
    active_areas: Optional[list[str]] = None
    planning_style: Optional[str] = None
    energy_peak: Optional[str] = None
    feedback_style: Optional[str] = None
    work_pace: Optional[str] = None
    main_blocker: Optional[str] = None
    main_motivator: Optional[str] = None
    ai_personality: Optional[list[str]] = None
    vision_90: Optional[str] = None   # JSON: {area: level}
    preview_workspaces: Optional[str] = None   # JSON: [{title, icon, pages: [str]}]


@strawberry.input
class OnboardingPreviewInput:
    """Full onboarding answers — used to generate the workspace preview via LLM."""
    profile_type: str
    motivations: Optional[list[str]] = None
    active_areas: Optional[list[str]] = None
    planning_style: Optional[str] = None
    energy_peak: Optional[str] = None
    feedback_style: Optional[str] = None
    work_pace: Optional[str] = None
    main_blocker: Optional[str] = None
    main_motivator: Optional[str] = None
    ai_personality: Optional[list[str]] = None
    vision_90: Optional[str] = None   # JSON: {area: level}
    university: Optional[str] = None
    career: Optional[str] = None
    semester: Optional[str] = None
    country: Optional[str] = None
    study_focus: Optional[str] = None


@strawberry.input
class RecordInteractionInput:
    user_id: str
    node_id: str
    interaction_type: str = "viewed"  # "viewed" | "saved" | "dismissed"


@strawberry.input
class StudyOutcomeInput:
    task_id: str
    outcome_type: str              # quiz | flashcard | reading | practice
    score_correct: Optional[int] = None
    score_total: Optional[int] = None
    cards_reviewed: Optional[int] = None
    duration_minutes: Optional[float] = None
    notes: Optional[str] = None


@strawberry.input
class StudyAgentInput:
    message: str
    session_id: Optional[str] = None
    user_profile: Optional[UserProfileInput] = None


@strawberry.type
class Mutation:
    # ─── Chat ─────────────────────────────────────────────────────────────────

    @strawberry.mutation(
        description=(
            "Send a message. Creates a new session if session_id is omitted. "
            "Pass user_profile for personalisation metadata (name, goals, interests). "
            "The user_id is always taken from the authenticated token."
        )
    )
    async def send_message(self, input: SendMessageInput, info: Info) -> SendMessageResult:
        # user_id comes from the verified JWT — never trust the client's user_profile.user_id
        current_user = require_user(info)
        user_id: str = current_user.user_id
        user_profile: Optional[dict] = None

        if input.user_profile:
            up = input.user_profile
            user_profile = {
                "user_id": user_id,  # always use the token's user_id
                "name": up.name or "",
                "profile_type": up.profile_type or "",
                "experience": up.experience or "",
                "goals": up.goals or [],
                "interests": up.interests or [],
            }

        attachments = [
            {"type": a.type, "data": a.data, "mime_type": a.mime_type, "name": a.name}
            for a in input.attachments
        ] if input.attachments else None

        result = await chat_service.send_message(
            user_message=input.message,
            session_id=input.session_id,
            use_rag=input.use_rag,
            user_id=user_id,
            user_profile=user_profile,
            attachments=attachments,
            content_generation=input.content_generation,
        )
        return SendMessageResult(
            session_id=result.session_id,
            reply=result.reply,
            sources=result.sources,
            actions=[
                ToolCallGQL(
                    tool_name=a.tool_name,
                    args=a.args,
                    result=a.result,
                    status=a.status,
                )
                for a in result.actions
            ],
            quick_replies=result.quick_replies,
        )

    @strawberry.mutation(description="Delete a chat session and all its messages")
    async def delete_chat_session(self, session_id: str) -> DeleteResult:
        await chat_service.delete_session(session_id)
        return DeleteResult(success=True, message=f"Session '{session_id}' deleted.")

    @strawberry.mutation(
        description=(
            "Reset the unread_count on a chat session the authenticated user owns. "
            "Used by the sidebar when the user opens the *Mensajes de tu mentor* "
            "thread (or any other session with proactive messages)."
        )
    )
    async def mark_chat_session_read(self, session_id: str, info: Info) -> DeleteResult:
        user_id = require_user(info).user_id
        from apps.ai.services.mentor_outreach import mark_chat_session_read
        ok = await mark_chat_session_read(session_id, user_id)
        return DeleteResult(
            success=ok,
            message="Sesión marcada como leída" if ok else "Sesión no encontrada",
        )

    # ─── Knowledge extraction ──────────────────────────────────────────────────

    @strawberry.mutation(
        description=(
            "Extract a knowledge graph from text and save to Neo4j. "
            "Pass user_id to scope nodes to a specific user (private by default). "
            "Set visibility='public' to share nodes with all users in RAG."
        )
    )
    async def extract_text(self, input: ExtractTextInput, info: Info) -> ExtractionResult:
        hint: Optional[ContentType] = None
        if input.hint:
            try:
                hint = ContentType(input.hint.lower())
            except ValueError:
                raise ValueError(
                    f"Invalid hint '{input.hint}'. Use: narrative | informative | universal"
                )

        # user_id always from token — ignore any user_id in the input payload
        user_id = require_user(info).user_id

        result = await extract_and_save(
            ExtractionRequest(
                text=input.text,
                source_ref=input.source_ref,
                hint=hint,
            ),
            user_id=user_id,
            visibility=input.visibility,
        )
        return ExtractionResult(
            content_type=result.content_type,
            nodes_created=result.nodes_created,
            relationships_created=result.relationships_created,
            summary=result.summary,
            source_ref=result.source_ref,
        )

    # ─── YouTube ──────────────────────────────────────────────────────────────

    @strawberry.mutation(
        description="Fetch a YouTube transcript and extract its knowledge graph into Neo4j."
    )
    async def process_youtube(
        self,
        url: str,
        info: Info,
        visibility: str = "private",
    ) -> YouTubeResult:
        video_id = _parse_video_id(url)
        if not video_id:
            raise ValueError(f"Could not extract a video ID from URL: {url}")

        user_id = require_user(info).user_id

        try:
            result = await process_youtube_url(url, user_id=user_id, visibility=visibility)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc

        return YouTubeResult(
            video_id=video_id,
            content_type=result.content_type,
            nodes_created=result.nodes_created,
            relationships_created=result.relationships_created,
            summary=result.summary,
        )

    # ─── Biblioteca / Knowledge node management ────────────────────────────────

    @strawberry.mutation(description="Delete a KnowledgeNode and all its relationships")
    async def delete_knowledge_node(self, id: str) -> DeleteResult:
        rows = await run_query(
            "MATCH (n:KnowledgeNode {id: $id}) RETURN n.name AS name",
            {"id": id},
        )
        if not rows:
            return DeleteResult(success=False, message=f"Node '{id}' not found.")

        await run_write(
            "MATCH (n:KnowledgeNode {id: $id}) DETACH DELETE n",
            {"id": id},
        )
        name = rows[0].get("name", id)
        return DeleteResult(success=True, message=f"Node '{name}' deleted.")

    @strawberry.mutation(
        description="Update the name and/or content of a KnowledgeNode"
    )
    async def update_knowledge_node(
        self, id: str, input: UpdateKnowledgeNodeInput
    ) -> Optional[KnowledgeNodeGQL]:
        rows = await run_query(
            "MATCH (n:KnowledgeNode {id: $id}) RETURN n",
            {"id": id},
        )
        if not rows:
            return None

        await run_write(
            """
            MATCH (n:KnowledgeNode {id: $id})
            SET n.name    = COALESCE($name, n.name),
                n.content = COALESCE($content, n.content)
            """,
            {
                "id": id,
                "name": input.name,
                "content": input.content,
            },
        )

        updated = await run_query(
            "MATCH (n:KnowledgeNode {id: $id}) RETURN n",
            {"id": id},
        )
        if not updated:
            return None
        n = updated[0]["n"]
        return KnowledgeNodeGQL(
            id=n["id"],
            name=n["name"],
            type=n["type"],
            content=n.get("content", ""),
            source_ref=n.get("source_ref"),
        )

    @strawberry.mutation(
        description=(
            "Ask Gemini to rewrite a KnowledgeNode's content following an instruction. "
            "Does NOT persist — returns the rewritten text so the UI can preview it."
        )
    )
    async def rewrite_knowledge_content(
        self, input: RewriteContentInput
    ) -> Optional[RewriteContentResult]:
        from apps.ai.services import gemini

        rows = await run_query(
            "MATCH (n:KnowledgeNode {id: $id}) RETURN n",
            {"id": input.node_id},
        )
        if not rows:
            return None
        node = rows[0]["n"]
        current = node.get("content", "") or ""
        name = node.get("name", "")
        node_type = node.get("type", "")

        # Preset instructions mirror Notion's AI shortcuts
        PRESETS = {
            "improve":   "Mejora la redacción: claridad, concisión y fluidez. Mantén el idioma, el tono y TODA la información original.",
            "summarize": "Resume el contenido en los puntos esenciales, sin perder datos clave. Usa viñetas si ayuda.",
            "expand":    "Expande el contenido añadiendo detalles, ejemplos, contexto y matices útiles. Mantén la coherencia con el título.",
            "simplify":  "Simplifica el lenguaje para que sea accesible a alguien sin experiencia. Evita jerga innecesaria.",
            "fix":       "Corrige ortografía, gramática y puntuación. No cambies el significado ni el estilo.",
            "translate_en": "Traduce el contenido al inglés conservando el formato markdown y el sentido original.",
        }

        parts: list[str] = []
        if input.mode and input.mode in PRESETS:
            parts.append(PRESETS[input.mode])
        if input.instruction:
            parts.append(input.instruction.strip())
        if not parts:
            raise ValueError("Provide `mode` (improve|summarize|expand|simplify|fix|translate_en) or `instruction`.")

        merged_instruction = "\n".join(parts)

        system = (
            "Eres un editor experto. Reescribes contenido siguiendo instrucciones precisas del usuario. "
            "Respondes ÚNICAMENTE con el contenido reescrito en markdown, sin preámbulos, "
            "sin disculpas, sin explicaciones y sin comentarios meta. "
            "Conservas el idioma original salvo que el usuario pida traducirlo."
        )

        prompt = (
            f"TIPO DE ENTIDAD: {node_type}\n"
            f"NOMBRE: {name}\n\n"
            f"INSTRUCCIÓN:\n{merged_instruction}\n\n"
            f"CONTENIDO ACTUAL:\n{current or '(vacío)'}\n\n"
            "Reescribe el contenido. Devuelve SOLO el resultado."
        )

        rewritten_raw = await gemini.generate(
            prompt,
            system_instruction=system,
            temperature=0.5,
        )

        # Strip any accidental markdown fences Gemini may add
        rewritten = rewritten_raw.strip()
        if rewritten.startswith("```"):
            # remove first fence line and trailing fence
            lines = rewritten.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            rewritten = "\n".join(lines).strip()

        return RewriteContentResult(
            node_id=input.node_id,
            original=current,
            rewritten=rewritten,
        )

    # ─── URL scraping ─────────────────────────────────────────────────────────

    @strawberry.mutation(
        description="Fetch a webpage, strip HTML, extract knowledge graph into Neo4j."
    )
    async def scrape_url(
        self,
        url: str,
        info: Info,
        source_ref: str = "",
        visibility: str = "private",
    ) -> ExtractionResult:
        import re
        import httpx

        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; Latzu/1.0)"})
            resp.raise_for_status()
            html = resp.text

        # Strip scripts, styles, then all tags
        html = re.sub(r"<(script|style|nav|footer|header|aside)[^>]*>.*?</\1>", "", html, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"&[a-z]+;", " ", text)
        text = re.sub(r"\s{2,}", " ", text).strip()
        text = text[:12000]

        if len(text) < 60:
            raise ValueError("No se pudo extraer contenido útil de la URL.")

        user_id = require_user(info).user_id
        ref = source_ref or url

        result = await extract_and_save(
            ExtractionRequest(text=text, source_ref=ref),
            user_id=user_id,
            visibility=visibility,
        )
        return ExtractionResult(
            content_type=result.content_type,
            nodes_created=result.nodes_created,
            relationships_created=result.relationships_created,
            summary=result.summary,
            source_ref=result.source_ref,
        )

    # ─── Personalisation ──────────────────────────────────────────────────────

    @strawberry.mutation(
        description=(
            "Analyze a new user's onboarding data and create their initial workspace "
            "structure + knowledge graph nodes. Called once, right after onboarding."
        )
    )
    async def personalize_user(
        self, input: PersonalizeUserInput, info: Info
    ) -> PersonalizationResult:
        from apps.ai.services.personalization import personalize_user as _personalize

        user_id = require_user(info).user_id
        onboarding_data = {
            "profileType":       input.profile_type,
            "experience":        input.experience,
            "learningStyle":     input.learning_style,
            "interests":         input.interests or [],
            "goals":             input.goals or [],
            "university":        input.university,
            "career":            input.career,
            "semester":          input.semester,
            "country":           input.country,
            "studyFocus":        input.study_focus,
            "motivations":       input.motivations or [],
            "activeAreas":       input.active_areas or [],
            "planningStyle":     input.planning_style,
            "energyPeak":        input.energy_peak,
            "feedbackStyle":     input.feedback_style,
            "workPace":          input.work_pace,
            "mainBlocker":       input.main_blocker,
            "mainMotivator":     input.main_motivator,
            "aiPersonality":     input.ai_personality or [],
            "vision90":          input.vision_90,
            "previewWorkspaces": input.preview_workspaces,
        }

        result = await _personalize(user_id=user_id, onboarding_data=onboarding_data)
        return PersonalizationResult(
            workspaces_created=result["workspaces_created"],
            pages_created=result["pages_created"],
            knowledge_nodes_created=result["knowledge_nodes_created"],
            message=result["message"],
        )

    @strawberry.mutation(
        description="Record a user interaction with a KnowledgeNode (viewed, saved, dismissed)"
    )
    async def record_interaction(self, input: RecordInteractionInput, info: Info) -> DeleteResult:
        user_id = require_user(info).user_id
        try:
            await record_node_interaction(
                user_id=user_id,
                node_id=input.node_id,
                interaction_type=input.interaction_type,
            )
            return DeleteResult(success=True, message="Interaction recorded.")
        except Exception as exc:
            return DeleteResult(success=False, message=str(exc))

    @strawberry.mutation(
        description="Manually trigger a user memory refresh from their recent sessions"
    )
    async def refresh_user_memory(
        self,
        user_profile: UserProfileInput,
        info: Info,
    ) -> Optional[UserMemoryGQL]:
        """Force-refresh the user's AI memory by summarising their last 5 sessions."""
        user_id = require_user(info).user_id
        # Fetch last 5 sessions for this user
        sessions = await chat_service.list_sessions(user_id=user_id)
        all_messages: list[dict] = []

        for session in sessions[:5]:
            msgs = await chat_service.get_session_history(session["session_id"])
            all_messages.extend(
                {"role": m.role, "content": m.content} for m in msgs
            )

        if all_messages:
            profile_dict = {
                "user_id": user_profile.user_id,
                "name": user_profile.name or "",
                "profile_type": user_profile.profile_type or "",
                "experience": user_profile.experience or "",
                "goals": user_profile.goals or [],
                "interests": user_profile.interests or [],
            }
            await update_user_context_from_session(user_id, all_messages, profile_dict)

        memory = await get_user_context(user_id)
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
        )

    # ─── Spaced Repetition ────────────────────────────────────────────────────

    @strawberry.mutation(description="Create a new flashcard deck")
    async def create_deck(
        self,
        info: Info,
        name: str,
        description: str = "",
        color: str = "teal",
    ) -> DeckGQL:
        from apps.ai.services.srs import create_deck
        user_id = require_user(info).user_id
        d = await create_deck(user_id, name, description, color)
        return DeckGQL(**d)

    @strawberry.mutation(description="Delete a deck and all its cards")
    async def delete_deck(self, info: Info, deck_id: str) -> DeleteResult:
        from apps.ai.services.srs import delete_deck
        user_id = require_user(info).user_id
        await _assert_deck_owner(user_id, deck_id)
        await delete_deck(deck_id, user_id)
        return DeleteResult(success=True, deleted_id=deck_id)

    @strawberry.mutation(description="Add a flashcard to a deck")
    async def create_flashcard(
        self,
        info: Info,
        deck_id: str,
        front: str,
        back: str,
        source_node_id: Optional[str] = None,
    ) -> FlashcardGQL:
        from apps.ai.services.srs import create_flashcard
        user_id = require_user(info).user_id
        await _assert_deck_owner(user_id, deck_id)
        c = await create_flashcard(deck_id, front, back, source_node_id)
        return FlashcardGQL(**c)

    @strawberry.mutation(description="Update note metadata (color, pin, archive, content, checklist)")
    async def update_note(
        self,
        info: Info,
        card_id: str,
        color: Optional[str] = None,
        pinned: Optional[bool] = None,
        archived: Optional[bool] = None,
        is_checklist: Optional[bool] = None,
        front: Optional[str] = None,
        back: Optional[str] = None,
        labels: Optional[str] = None,
    ) -> FlashcardGQL:
        from apps.ai.services.srs import update_note_metadata
        user_id = require_user(info).user_id
        await _assert_card_owner(user_id, card_id)
        c = await update_note_metadata(
            card_id, color=color, pinned=pinned, archived=archived,
            is_checklist=is_checklist, front=front, back=back, labels=labels,
        )
        return FlashcardGQL(**c)

    @strawberry.mutation(description="Delete a flashcard")
    async def delete_flashcard(self, info: Info, card_id: str) -> DeleteResult:
        from apps.ai.services.srs import delete_flashcard
        user_id = require_user(info).user_id
        await _assert_card_owner(user_id, card_id)
        await delete_flashcard(card_id)
        return DeleteResult(success=True, deleted_id=card_id)

    @strawberry.mutation(description="Submit a review for a card (quality 1=Again 2=Hard 3=Good 4=Easy)")
    async def review_card(self, info: Info, card_id: str, quality: int) -> FlashcardGQL:
        from apps.ai.services.srs import review_card
        user_id = require_user(info).user_id
        await _assert_card_owner(user_id, card_id)
        c = await review_card(card_id, quality)
        return FlashcardGQL(**c)

    @strawberry.mutation(description="AI-generate flashcards from a KnowledgeNode")
    async def generate_flashcards_from_node(
        self,
        info: Info,
        node_id: str,
        deck_id: str,
        count: int = 5,
    ) -> list[FlashcardGQL]:
        from apps.ai.services.srs import generate_cards_from_node
        user_id = require_user(info).user_id
        await _assert_deck_owner(user_id, deck_id)
        cards = await generate_cards_from_node(node_id, deck_id, count)
        return [FlashcardGQL(**c) for c in cards]

    # ─── Study Agent (now scope="study" on the unified runner) ───────────────

    @strawberry.mutation(description="Send a message with study scope (planning page). Routes through the unified agent with study-aware prompt addition.")
    async def study_agent_message(
        self,
        input: StudyAgentInput,
        info: Info,
    ) -> SendMessageResult:
        current_user = require_user(info)
        user_id: str = current_user.user_id
        user_profile: Optional[dict] = None
        if input.user_profile:
            up = input.user_profile
            user_profile = {
                "user_id": user_id,
                "name": up.name or "",
                "profile_type": up.profile_type or "",
                "experience": up.experience or "",
                "goals": up.goals or [],
                "interests": up.interests or [],
            }
        result = await chat_service.send_message(
            user_message=input.message,
            session_id=input.session_id,
            user_id=user_id,
            user_profile=user_profile,
            scope="study",
        )
        return SendMessageResult(
            session_id=result.session_id,
            reply=result.reply,
            sources=result.sources,
            actions=[
                ToolCallGQL(
                    tool_name=a.tool_name,
                    args=a.args,
                    result=a.result,
                    status=a.status,
                )
                for a in result.actions
            ],
            quick_replies=result.quick_replies,
        )

    @strawberry.mutation(description="Generate and persist content for a task. Returns cached content if already generated (idempotent).")
    async def generate_task_content(
        self,
        task_id: str,
        force_regenerate: bool = False,
        info: Info = strawberry.UNSET,
    ) -> StudyContentGQL:
        from apps.ai.services.study_content import generate_content_for_task, get_content
        current_user = require_user(info)
        user_id: str = current_user.user_id

        result = await generate_content_for_task(
            task_id=task_id,
            user_id=user_id,
            force_regenerate=force_regenerate,
        )
        if result.get("error"):
            # Return whatever is stored even on error
            stored = await get_content(task_id)
            if stored:
                return StudyContentGQL(
                    task_id=stored["task_id"],
                    content_type=stored["content_type"],
                    content=stored["content"],
                    based_on_outcome=stored.get("based_on_outcome"),
                    generated_at=stored["generated_at"],
                    progress=stored.get("progress"),
                )
        stored = await get_content(task_id)
        if stored:
            return StudyContentGQL(
                task_id=stored["task_id"],
                content_type=stored["content_type"],
                content=stored["content"],
                based_on_outcome=stored.get("based_on_outcome"),
                generated_at=stored.get("generated_at", ""),
                progress=stored.get("progress"),
            )
        # Fallback empty shell
        from datetime import UTC, datetime
        return StudyContentGQL(
            task_id=task_id,
            content_type="lesson",
            content={},
            generated_at=datetime.now(UTC).isoformat(),
        )

    @strawberry.mutation(description="Record the outcome of a completed study session (quiz score, flashcard count, etc.)")
    async def record_study_outcome(
        self,
        input: StudyOutcomeInput,
        info: Info,
    ) -> RecordOutcomeResult:
        import asyncio
        from apps.ai.services.study_outcomes import record_outcome
        from apps.ai.services.study_content import generate_next_task_content
        user_id = require_user(info).user_id
        data: dict = {}
        if input.outcome_type == "quiz" and input.score_correct is not None and input.score_total:
            data = {
                "score_correct": input.score_correct,
                "score_total": input.score_total,
                "score_pct": round((input.score_correct / input.score_total) * 100),
            }
        elif input.outcome_type == "flashcard" and input.cards_reviewed is not None:
            data = {"cards_reviewed": input.cards_reviewed}
        if input.duration_minutes is not None:
            data["duration_minutes"] = input.duration_minutes
        if input.notes:
            data["notes"] = input.notes
        outcome_id = await record_outcome(user_id, input.task_id, input.outcome_type, data)
        # Background: generate content for the next task in the plan, adapted to this outcome
        asyncio.create_task(
            generate_next_task_content(
                user_id=user_id,
                completed_task_id=input.task_id,
                outcome_type=input.outcome_type,
                outcome_data=data,
                outcome_id=outcome_id,
            )
        )
        return RecordOutcomeResult(outcome_id=outcome_id, recorded=True)

    @strawberry.mutation(description="Persist per-block lesson progress for resume (Phase 5a — interactive lessons).")
    async def update_lesson_progress(
        self,
        task_id: str,
        progress: strawberry.scalars.JSON,
        info: Info,
    ) -> bool:
        from apps.ai.services.study_content import save_lesson_progress
        require_user(info)  # auth gate; progress is task-scoped, no further check needed
        if not isinstance(progress, dict):
            return False
        return await save_lesson_progress(task_id, progress)

    # ─── Quick Capture ────────────────────────────────────────────────────────

    @strawberry.mutation(description="Quick-capture a thought — AI classifies and routes it")
    async def quick_capture(self, info: Info, text: str) -> QuickCaptureResultGQL:
        from apps.ai.services.briefing import quick_capture_and_route
        user_id = require_user(info).user_id
        result = await quick_capture_and_route(user_id, text)
        return QuickCaptureResultGQL(
            type=result["type"],
            saved=result["saved"],
            summary=result["summary"],
            raw_title=result.get("raw_title"),
            raw_content=result.get("raw_content"),
            priority=result.get("priority"),
            due_hint=result.get("due_hint"),
        )

    # ─── Organizer agent ──────────────────────────────────────────────────────

    @strawberry.mutation(description="Record a user interaction event and update heat scores")
    async def track_interaction(
        self,
        info: Info,
        event_type: str,
        target_id: Optional[str] = None,
        target_type: Optional[str] = None,
        workspace_id: Optional[str] = None,
        duration_ms: Optional[int] = None,
    ) -> RecordInteractionResult:
        from apps.ai.services.interactions import record_interaction
        user_id = require_user(info).user_id
        event_id = await record_interaction(
            user_id=user_id,
            event_type=event_type,
            target_id=target_id,
            target_type=target_type,
            workspace_id=workspace_id,
            source="user",
            duration_ms=duration_ms,
        )
        return RecordInteractionResult(event_id=event_id, recorded=True)

    @strawberry.mutation(
        description="Batch-record user interaction events. Same semantics as trackInteraction "
                    "but accepts up to 50 events in one round-trip — used by the client-side "
                    "telemetry buffer."
    )
    async def track_interactions(
        self,
        info: Info,
        events: list[InteractionEventInput],
    ) -> RecordInteractionResult:
        from apps.ai.services.interactions import record_interaction
        user_id = require_user(info).user_id

        capped = events[:50]
        recorded = 0
        last_id: str | None = None
        for ev in capped:
            try:
                last_id = await record_interaction(
                    user_id=user_id,
                    event_type=ev.event_type,
                    target_id=ev.target_id,
                    target_type=ev.target_type,
                    workspace_id=ev.workspace_id,
                    source="user",
                    duration_ms=ev.duration_ms,
                )
                recorded += 1
            except Exception as exc:
                logger_mutation = __import__("logging").getLogger(__name__)
                logger_mutation.warning("track_interactions: skipped event due to %s", exc)
        return RecordInteractionResult(event_id=last_id or "", recorded=recorded > 0)

    @strawberry.mutation(description="Apply a pending AgentAction immediately (graph mutation actions)")
    async def apply_action(self, info: Info, action_id: str) -> ActionResult:
        from apps.ai.services.organizer import apply_action as _apply
        user_id = require_user(info).user_id
        success = await _apply(action_id, user_id)
        return ActionResult(action_id=action_id, success=success)

    @strawberry.mutation(description="Dismiss a pending AgentAction without applying / responding")
    async def dismiss_action(self, info: Info, action_id: str) -> ActionResult:
        from apps.ai.services.organizer import dismiss_action as _dismiss
        user_id = require_user(info).user_id
        success = await _dismiss(action_id, user_id)
        return ActionResult(action_id=action_id, success=success)

    @strawberry.mutation(description="Manually trigger a reflection cycle for the current user")
    async def trigger_reflection(self, info: Info) -> DeleteResult:
        import asyncio
        from apps.ai.services.organizer import run_reflection_cycle
        user_id = require_user(info).user_id
        asyncio.create_task(run_reflection_cycle(user_id, depth="lightweight"))
        return DeleteResult(success=True, message="Lightweight reflection cycle queued.")

    @strawberry.mutation(description="Trigger a full deep reflection cycle (reads all notes, chats, tasks)")
    async def trigger_deep_reflection(self, info: Info) -> DeleteResult:
        import asyncio
        from apps.ai.services.organizer import run_reflection_cycle
        user_id = require_user(info).user_id
        asyncio.create_task(run_reflection_cycle(user_id, depth="deep"))
        return DeleteResult(success=True, message="Deep reflection cycle queued.")

    @strawberry.mutation(description="Force-recompute health metrics for a specific plan")
    async def refresh_plan_health(self, info: Info, plan_id: str) -> DeleteResult:
        from apps.ai.services.plan_health import compute_plan_health
        result = await compute_plan_health(plan_id)
        if not result:
            return DeleteResult(success=False, message="Plan not found.")
        return DeleteResult(success=True, message=f"Plan health refreshed: {result['status']}")

    # ─── Onboarding preview ───────────────────────────────────────────────────

    @strawberry.mutation(description="Generate a proposed workspace structure from onboarding answers (no writes, preview only)")
    async def generate_onboarding_preview(
        self, input: OnboardingPreviewInput, info: Info
    ) -> OnboardingPreviewGQL:
        from apps.ai.services.onboarding_preview import generate_preview
        user_id = require_user(info).user_id
        result = await generate_preview(user_id=user_id, data={
            "profileType":    input.profile_type,
            "motivations":    input.motivations or [],
            "activeAreas":    input.active_areas or [],
            "planningStyle":  input.planning_style,
            "energyPeak":     input.energy_peak,
            "feedbackStyle":  input.feedback_style,
            "workPace":       input.work_pace,
            "mainBlocker":    input.main_blocker,
            "mainMotivator":  input.main_motivator,
            "aiPersonality":  input.ai_personality or [],
            "vision90":       input.vision_90,
            "university":     input.university,
            "career":         input.career,
            "semester":       input.semester,
            "country":        input.country,
            "studyFocus":     input.study_focus,
        })
        from apps.ai.graphql.types import ProposedWorkspaceGQL, ProposedPageGQL, ProposedTaskGQL
        workspaces = [
            ProposedWorkspaceGQL(
                title=w["title"],
                icon=w.get("icon", "📁"),
                description=w.get("description", ""),
                pages=[
                    ProposedPageGQL(
                        title=p["title"],
                        description=p.get("description", ""),
                        icon=p.get("icon", "📄"),
                    )
                    for p in w.get("pages", [])
                ],
            )
            for w in result.get("workspaces", [])
        ]
        tasks = [
            ProposedTaskGQL(title=t["title"], area=t.get("area", ""))
            for t in result.get("initial_tasks", [])
        ]
        return OnboardingPreviewGQL(
            personality_badges=result.get("personality_badges", []),
            workspaces=workspaces,
            initial_tasks=tasks,
            summary=result.get("summary", ""),
        )

    # ─── Workspace organizer ──────────────────────────────────────────────────

    @strawberry.mutation(description="Generate AI suggestions to auto-organize the user's workspace")
    async def get_workspace_suggestions(self, info: Info) -> list[WorkspaceSuggestionGQL]:
        from apps.ai.services.workspace_organizer import generate_suggestions
        user_id = require_user(info).user_id
        suggestions = await generate_suggestions(user_id)
        return [
            WorkspaceSuggestionGQL(
                id=s["id"],
                type=s["type"],
                title=s["title"],
                description=s["description"],
                affected_ids=s.get("affected_ids", []),
            )
            for s in suggestions
        ]

    @strawberry.mutation(description="Execute a natural-language workspace organization instruction")
    async def organize_workspace_instruction(
        self, info: Info, instruction: str
    ) -> WorkspaceOrganizeResultGQL:
        from apps.ai.services.workspace_organizer import execute_instruction
        user_id = require_user(info).user_id
        result = await execute_instruction(user_id, instruction)
        return WorkspaceOrganizeResultGQL(
            success=result["success"],
            actions_taken=result.get("actions_taken", []),
            message=result.get("message", ""),
        )

    @strawberry.mutation(description="Apply a specific workspace suggestion by ID")
    async def apply_workspace_suggestion(
        self, info: Info, suggestion_id: str, suggestion_data: str
    ) -> WorkspaceOrganizeResultGQL:
        from apps.ai.services.workspace_organizer import apply_suggestion
        user_id = require_user(info).user_id
        import json
        data = json.loads(suggestion_data)
        result = await apply_suggestion(user_id, suggestion_id, data)
        return WorkspaceOrganizeResultGQL(
            success=result["success"],
            actions_taken=result.get("actions_taken", []),
            message=result.get("message", ""),
        )

    # ─── Goal Achievement Engine ──────────────────────────────────────────────

    @strawberry.mutation(description="Create a new goal. The clarification cycle begins on the next reflection cycle.")
    async def create_goal(
        self,
        info: Info,
        title: str,
        raw_statement: str = "",
    ) -> GoalNodeGQL:
        from apps.ai.services.goal_engine import create_goal as _create
        user_id = require_user(info).user_id
        g = await _create(user_id, title, raw_statement, source="manual")
        return GoalNodeGQL(
            id=g["id"], user_id=g["user_id"], title=g["title"],
            raw_statement=g["raw_statement"], status=g["status"],
            why=g["why"], success_criteria=g["success_criteria"],
            deadline=g["deadline"], time_per_week=g["time_per_week"],
            current_level=g["current_level"], main_blocker=g["main_blocker"],
            progress_score=g["progress_score"], plan_id=g["plan_id"],
            pending_question_signal_id=g["pending_question_signal_id"],
            source=g["source"], last_activity=g["last_activity"],
            created_at=g["created_at"], updated_at=g["updated_at"],
        )

    @strawberry.mutation(description="Submit a response to an inline AgentAction that requires_response (e.g. goal clarification)")
    async def respond_to_action(
        self,
        info: Info,
        action_id: str,
        response_value: str,
        response_label: str = "",
    ) -> DeleteResult:
        from apps.ai.services.goal_engine import respond_to_action as _respond
        user_id = require_user(info).user_id
        result = await _respond(action_id, user_id, response_value, response_label)
        if "error" in result:
            return DeleteResult(success=False, message=result["error"])
        return DeleteResult(
            success=True,
            message=f"Respuesta registrada para goal {result.get('goal_id', '')}",
        )

    @strawberry.mutation(
        description=(
            "Generate the next N adaptive tasks for an active plan. Reads "
            "recent completed tasks + outcomes, then asks the LLM for tasks "
            "that build on what worked. Used by the 'unlock next phase' "
            "button and as a manual mentor trigger."
        )
    )
    async def regenerate_next_tasks(
        self,
        info: Info,
        plan_id: str,
        n: int = 3,
    ) -> ButtonActionResult:
        from apps.ai.services.goal_engine import generate_next_tasks
        user_id = require_user(info).user_id
        try:
            created = await generate_next_tasks(plan_id=plan_id, user_id=user_id, n=n)
        except Exception as exc:
            return ButtonActionResult(success=False, message=f"Error: {exc}")
        if created == 0:
            return ButtonActionResult(success=False, message="No se generaron tareas")
        return ButtonActionResult(
            success=True,
            message=f"Generé {created} tareas nuevas",
            navigate_to=f"/plans/{plan_id}",
        )

    @strawberry.mutation(
        description=(
            "Re-rank a plan's tasks for the authenticated user via the LLM "
            "(Phase 5 plan organizer). Persists ``agent_order`` floats on each "
            "task. Returns the new ordered list. Idempotent — re-running "
            "produces the same ranking modulo LLM determinism."
        )
    )
    async def organize_plan(
        self,
        info: Info,
        plan_id: str,
    ) -> list[OrganizedPlanTaskGQL]:
        from apps.ai.services.plan_organizer import organize_plan_tasks
        user_id = require_user(info).user_id
        rows = await organize_plan_tasks(user_id, plan_id)
        return [
            OrganizedPlanTaskGQL(
                task_id=r["task_id"],
                task_title=r["task_title"],
                task_type=r["task_type"],
                status=r["status"],
                estimated_hours=r["estimated_hours"],
                phase=r["phase"],
                reason=r["reason"],
                agent_order=r["agent_order"],
            )
            for r in rows
        ]

    @strawberry.mutation(
        description=(
            "Execute a typed button action on an AgentAction. The button option "
            "must declare an `action` (kind) and `payload` (JSON). Returns "
            "a navigate_to hint when the UI should deep-link somewhere."
        )
    )
    async def execute_action_button(
        self,
        info: Info,
        action_id: str,
        kind: str,
        payload: str = "{}",
    ) -> ButtonActionResult:
        import json as _json
        from apps.ai.services.agent_actions import execute_button_action

        user_id = require_user(info).user_id
        try:
            payload_dict = _json.loads(payload) if payload else {}
        except _json.JSONDecodeError:
            return ButtonActionResult(success=False, message="Payload JSON inválido")

        result = await execute_button_action(
            action_id=action_id,
            user_id=user_id,
            kind=kind,
            payload=payload_dict,
        )
        return ButtonActionResult(
            success=result.success,
            message=result.message,
            navigate_to=result.navigate_to,
        )

    # ─── Scheduling ───────────────────────────────────────────────────────────

    @strawberry.mutation(description="Schedule a future event (study session, focus block, reminder, check-in)")
    async def schedule_event(
        self,
        info: Info,
        kind: str,
        title: str,
        when_iso: str,
        description: str = "",
        duration_minutes: Optional[int] = None,
        reminder_minutes_before: Optional[int] = None,
        related_target_id: Optional[str] = None,
        channels: Optional[list[str]] = None,
    ) -> ScheduledEventGQL:
        import json as _json
        from apps.ai.services import scheduler
        user_id = require_user(info).user_id
        e = await scheduler.schedule_event(
            user_id=user_id,
            kind=kind,
            title=title,
            when_iso=when_iso,
            description=description,
            duration_minutes=duration_minutes,
            reminder_minutes_before=reminder_minutes_before,
            related_target_id=related_target_id,
            created_by="user",
            channels=channels,
        )
        return ScheduledEventGQL(
            id=e["id"], user_id=e["user_id"], kind=e["kind"], title=e["title"],
            description=e["description"], scheduled_at=e["scheduled_at"],
            duration_minutes=e["duration_minutes"],
            reminder_minutes_before=e["reminder_minutes_before"],
            status=e["status"], created_by=e["created_by"],
            related_target_id=e["related_target_id"],
            snoozed_count=int(e["snoozed_count"] or 0),
            channels=e.get("channels", []),
            delivered_via=_json.dumps(e.get("delivered_via", {}), ensure_ascii=False),
            created_at=e["created_at"], updated_at=e["updated_at"],
            delivered_at=e["delivered_at"],
        )

    @strawberry.mutation(description="Cancel a previously scheduled event")
    async def cancel_scheduled_event(self, info: Info, event_id: str) -> DeleteResult:
        from apps.ai.services import scheduler
        user_id = require_user(info).user_id
        ok = await scheduler.cancel_event(event_id, user_id)
        return DeleteResult(success=ok, deleted_id=event_id if ok else None)

    @strawberry.mutation(
        description="Generate a fully timeboxed learning schedule for a goal — turns its "
        "ActionPlan tasks into dated calendar blocks (study / focus / review / quiz / "
        "check-ins) at the user's energy-peak hour, spaced across the deadline window. "
        "By default replaces the goal's previous schedule."
    )
    async def generate_learning_schedule(
        self,
        info: Info,
        goal_id: str,
        hours_per_week: Optional[float] = None,
        deadline_iso: Optional[str] = None,
        start_iso: Optional[str] = None,
        replace_existing: bool = True,
    ) -> LearningScheduleResultGQL:
        import json as _json
        from apps.ai.services import learning_agent
        user_id = require_user(info).user_id
        result = await learning_agent.generate_learning_schedule(
            user_id,
            goal_id,
            hours_per_week=hours_per_week,
            deadline_iso=deadline_iso,
            start_iso=start_iso,
            replace_existing=replace_existing,
        )
        events_gql = [
            ScheduledEventGQL(
                id=e["id"], user_id=e["user_id"], kind=e["kind"], title=e["title"],
                description=e["description"], scheduled_at=e["scheduled_at"],
                duration_minutes=e["duration_minutes"],
                reminder_minutes_before=e["reminder_minutes_before"],
                status=e["status"], created_by=e["created_by"],
                related_target_id=e["related_target_id"],
                snoozed_count=int(e["snoozed_count"] or 0),
                channels=e.get("channels", []),
                delivered_via=_json.dumps(e.get("delivered_via", {}), ensure_ascii=False),
                created_at=e["created_at"], updated_at=e["updated_at"],
                delivered_at=e["delivered_at"],
            )
            for e in result["events"]
        ]
        return LearningScheduleResultGQL(
            goal_id=result["goal_id"],
            plan_id=result["plan_id"],
            blocks_created=result["blocks_created"],
            check_ins_created=result["check_ins_created"],
            cancelled_previous=result["cancelled_previous"],
            first_block_at=result["first_block_at"],
            last_block_at=result["last_block_at"],
            events=events_gql,
        )

    @strawberry.mutation(
        description="Move a scheduled event to a new absolute time (calendar drag-drop). "
        "Optionally update the duration. Does NOT increment the snooze counter."
    )
    async def reschedule_event(
        self,
        info: Info,
        event_id: str,
        new_when_iso: str,
        new_duration_minutes: Optional[int] = None,
    ) -> Optional[ScheduledEventGQL]:
        import json as _json
        from apps.ai.services import scheduler
        user_id = require_user(info).user_id
        e = await scheduler.reschedule_event(
            event_id,
            user_id,
            new_when_iso,
            new_duration_minutes=new_duration_minutes,
        )
        if not e:
            return None
        return ScheduledEventGQL(
            id=e["id"], user_id=e["user_id"], kind=e["kind"], title=e["title"],
            description=e["description"], scheduled_at=e["scheduled_at"],
            duration_minutes=e["duration_minutes"],
            reminder_minutes_before=e["reminder_minutes_before"],
            status=e["status"], created_by=e["created_by"],
            related_target_id=e["related_target_id"],
            snoozed_count=int(e["snoozed_count"] or 0),
            channels=e.get("channels", []),
            delivered_via=_json.dumps(e.get("delivered_via", {}), ensure_ascii=False),
            created_at=e["created_at"], updated_at=e["updated_at"],
            delivered_at=e["delivered_at"],
        )

    @strawberry.mutation(description="Snooze a scheduled event by N minutes (default 15)")
    async def snooze_scheduled_event(
        self,
        info: Info,
        event_id: str,
        minutes: int = 15,
    ) -> Optional[ScheduledEventGQL]:
        import json as _json
        from apps.ai.services import scheduler
        user_id = require_user(info).user_id
        e = await scheduler.snooze_event(event_id, user_id, minutes=minutes)
        if not e:
            return None
        return ScheduledEventGQL(
            id=e["id"], user_id=e["user_id"], kind=e["kind"], title=e["title"],
            description=e["description"], scheduled_at=e["scheduled_at"],
            duration_minutes=e["duration_minutes"],
            reminder_minutes_before=e["reminder_minutes_before"],
            status=e["status"], created_by=e["created_by"],
            related_target_id=e["related_target_id"],
            snoozed_count=int(e["snoozed_count"] or 0),
            channels=e.get("channels", []),
            delivered_via=_json.dumps(e.get("delivered_via", {}), ensure_ascii=False),
            created_at=e["created_at"], updated_at=e["updated_at"],
            delivered_at=e["delivered_at"],
        )
