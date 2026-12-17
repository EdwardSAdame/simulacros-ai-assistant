# FILE: src/services/orchestrator_service.py

import logging
from typing import Dict, Any, Tuple, List

from src.utils.logging_utils import log_event
from src.services.context_resolution import determine_exam_context
from src.config.model_config import get_model_config

# State Management
from src.services.conversation_service import ConversationService
from src.services.history_service import build_history_list
from src.services.token_usage_service import TokenUsageService

# Domain Services
from src.services.chat_service import ChatService
from src.services.quiz_service import QuizService
from src.services.creative_image_service import CreativeImageService
from src.services.mindmap_service import mindmap_service
from src.services.flashcard_service import FlashcardsService

logger = logging.getLogger(__name__)


class OrchestratorService:
    """
    The central brain of the AI workflow.
    Routes requests to the appropriate domain service based on intent,
    and delegates database persistence to the ConversationService.
    """

    @classmethod
    def process_ai_request(
        cls,
        message: str | None,
        user_id: str | None,
        name: str | None,
        email: str | None,
        page: str | None,
        conversation_id: str | None = None,
        attachments: List[Dict[str, str]] | None = None,
        media_items: List[Dict[str, Any]] | None = None,
        mode: str = "omega",
        intent: str = "chat",
        category: str = "general",
        display_name: str = "General",
        exam_type: str = "icfes",
        requires_visuals: bool = False,
        requires_web_search: bool = False,
        requires_web_images: bool = False,
        image_query: str = "",
        user_location: Dict[str, str] | None = None,
        stream_manager: Any | None = None,
        arena_id: str | None = None,
        exam_id: str | None = None,
        is_hidden: bool = False,
        num_questions: int = 0,
        quota_result: Dict | None = None
    ) -> Tuple[str, str, str, Dict | None]:

        # 1. Normalize Media
        if not attachments:
            attachments = []
        if not media_items:
            media_items = []

        # Separate images from documents to prevent OpenAI Files API errors (400 - unsupported_file)
        documents = []
        images = []
        for item in attachments:
            mime_type = item.get("type", "").lower()
            file_name = item.get("name", "").lower()
            file_url = item.get("url", "").lower()

            is_image = (
                mime_type.startswith("image/")
                or file_name.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))
                or file_url.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))
            )

            if is_image:
                images.append(item)
            else:
                documents.append(item)

        # 2. Resolve Context and Database State
        # Isolate the explicit LLM intent. If unknown, pass None to preserve the locked database state.
        if exam_type and exam_type.strip().lower() not in ["", "unknown"]:
            resolved_exam_context = exam_type.strip().upper()
        else:
            resolved_exam_context = None

        actual_conversation_id, locked_exam_context = ConversationService.resolve_and_update_conversation(
            user_id=user_id,
            conversation_id=conversation_id,
            name=name,
            email=email,
            page=page,
            message=message,
            mode=mode,
            exam_context=resolved_exam_context,
            arena_id=arena_id,
            intent=intent,
            is_hidden=is_hidden
        )

        # 3. Save User Input (Save all attachments to DB so the frontend history parser can read them)
        ConversationService.save_user_message(actual_conversation_id, message, attachments)

        # 4. Hidden Context Fast-Path
        if is_hidden:
            log_event("hidden_context_saved_to_db", {"conversation_id": actual_conversation_id})
            return "**System empty. Try again later.**", actual_conversation_id, "", {"is_hidden": True}

        # 5. Build Conversation History
        conversation_input = build_history_list(actual_conversation_id)
        current_user_content = []

        if message:
            current_user_content.append({"type": "input_text", "text": message})

        for img in images:
            current_user_content.append({
                "type": "input_image",
                "image_url": {"url": img["url"]}
            })

        if current_user_content:
            conversation_input.append({"role": "user", "content": current_user_content})

        # 6. Route to Specific Domain Service
        log_event("orchestrator_routing", {
            "intent": intent,
            "category": category,
            "display_name": display_name,
            "exam_type": exam_type,
            "requires_web_search": requires_web_search,
            "requires_web_images": requires_web_images,
            "image_query": image_query,
            "user_location": user_location,
            "conversation_id": actual_conversation_id,
            "locked_exam_context": locked_exam_context
        })

        final_reply_text = ""
        meta_payload = None

        try:
            if intent == "quiz":
                final_reply_text, meta_payload = QuizService.execute_quiz_generation(
                    message=message,
                    conversation_input=conversation_input,
                    user_id=user_id,
                    name=name,
                    email=email,
                    page=page,
                    mode=mode,
                    exam_context=locked_exam_context,
                    stream_manager=stream_manager,
                    category=category,
                    display_name=display_name,
                    attachments=documents,
                    actual_conversation_id=actual_conversation_id,
                    num_questions=num_questions,
                    requires_web_search=requires_web_search
                )

            elif intent == "mentalmap" or intent == "mind_map":
                map_data = mindmap_service.stream_mindmap(
                    conversation_input=conversation_input,
                    user_id=user_id,
                    conversation_id=actual_conversation_id,
                    mode=mode,
                    stream_manager=stream_manager
                )
                map_data["type"] = "mindmap_data"
                meta_payload = map_data
                final_reply_text = "He analizado el tema y estructurado sus conceptos clave. Puedes explorar el mapa mental en el panel interactivo."

            elif intent == "flashcards":
                final_reply_text, meta_payload = FlashcardsService.execute_flashcards_generation(
                    message=message,
                    conversation_input=conversation_input,
                    user_id=user_id,
                    mode=mode,
                    actual_conversation_id=actual_conversation_id,
                    stream_manager=stream_manager,
                    num_questions=num_questions
                )

            elif intent == "creative_image":
                final_reply_text, final_images, token_usage = CreativeImageService.generate_image(
                    conversation_input=conversation_input,
                    user_id=user_id,
                    page=page,
                    name=name,
                    email=email,
                    mode=mode,
                    stream_manager=stream_manager,
                    conversation_id=actual_conversation_id
                )

                if token_usage:
                    try:
                        active_config = get_model_config(mode)
                        engine_name = active_config.model

                        TokenUsageService().log_token_usage(
                            user_id=user_id or "anonymous",
                            conversation_id=actual_conversation_id,
                            source="creative_image",
                            tier=mode,
                            engine=engine_name,
                            input_tokens=token_usage.get("input_tokens", 0),
                            output_tokens=token_usage.get("output_tokens", 0),
                            total_tokens=token_usage.get("total_tokens", 0)
                        )
                        logger.info(f"Image generation text tokens successfully logged for user {user_id}")
                    except Exception as token_err:
                        logger.error(f"Failed to log text tokens for image generation: {token_err}")

                meta_payload = {
                    "type": "rich_chat",
                    "assets": [
                        {
                            "type": "image",
                            "url": item["url"] if isinstance(item, dict) else item,
                            "alt": "Generated Image",
                            "description": item.get("description", "") if isinstance(item, dict) else ""
                        }
                        for item in final_images
                    ],
                    "token_usage": token_usage
                }

            else:
                final_reply_text, meta_payload = ChatService.execute_standard_chat(
                    conversation_input=conversation_input,
                    user_id=user_id,
                    page=page,
                    name=name,
                    email=email,
                    message=message,
                    mode=mode,
                    exam_context=locked_exam_context,
                    exam_id=exam_id,
                    category=category,
                    display_name=display_name,
                    requires_visuals=requires_visuals,
                    requires_web_search=requires_web_search,
                    requires_web_images=requires_web_images,
                    image_query=image_query,
                    user_location=user_location,
                    arena_id=arena_id,
                    attachments=documents,
                    actual_conversation_id=actual_conversation_id
                )

                if meta_payload and meta_payload.get("type") == "rich_chat" and stream_manager:
                    assets = meta_payload.get("assets", [])
                    if assets:
                        stream_manager.send_chat_assets(assets)

        except Exception as e:
            logger.error(f"Domain Service Execution Failed: {e}")
            final_reply_text = "**Error**: Ha ocurrido un error interno de sistema. Intenta de nuevo."
            log_event("orchestrator_failure", {"error": str(e)}, level="error")

        if quota_result:
            if meta_payload is None:
                meta_payload = {}

            if quota_result.get("limit_reached_now"):
                meta_payload["limit_reached"] = True
                meta_payload["limit_type"] = quota_result.get("limit_type")
                meta_payload["reset_timestamp"] = quota_result.get("reset_timestamp")
                meta_payload["show_upsell"] = False
            elif quota_result.get("show_upsell"):
                meta_payload["show_upsell"] = True

        # 7. Persist AI Response
        assistant_timestamp = ConversationService.save_assistant_message(
            actual_conversation_id, final_reply_text, meta_payload
        )

        return final_reply_text, actual_conversation_id, assistant_timestamp, meta_payload