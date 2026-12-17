# FILE: src/services/chat_service.py

import logging
import concurrent.futures
from typing import Tuple, Dict, Any, List

# CONFIG
from src.config.settings import get_vector_search_max_results, get_code_interpreter_memory
from src.config.page_vectorstores import get_stores_for_page
from src.config.model_config import get_model_config
from src.utils.logging_utils import log_event
from src.utils.location_utils import normalize_user_location

# SERVICES
from src.services.context_builder import build_runtime_context
from src.services.arena_service import arena_service
from src.services.web_image_service import WebImageService
from src.config.system_instructions import build_system_instructions
from src.config.arena_instructions import build_arena_system_instructions
from src.assistant.assistant_client import (
    send_message_to_assistant,
    generate_plot_blueprint,
    execute_plot_generation
)
from src.services.token_usage_service import TokenUsageService
from src.services.container_usage_service import ContainerUsageService

logger = logging.getLogger(__name__)


class ChatService:
    """
    Handles standard conversational AI interactions, including custom Arena
    context injection, decoupled parallel web image delivery, and parallel visualization generation.
    """

    @staticmethod
    def _log_usage(usage_data: dict, current_user: str | None, conversation_id: str, active_mode: str):
        if not usage_data or not current_user:
            return
        try:
            active_config = get_model_config(active_mode)
            engine_name = active_config.model

            input_val = usage_data.get("input_tokens", usage_data.get("prompt_tokens", 0))
            output_val = usage_data.get("output_tokens", usage_data.get("completion_tokens", 0))

            TokenUsageService().log_token_usage(
                user_id=current_user,
                conversation_id=conversation_id,
                source="chat",
                tier=active_mode,
                engine=engine_name,
                input_tokens=input_val,
                output_tokens=output_val,
                total_tokens=usage_data.get("total_tokens", 0),
                reasoning_tokens=usage_data.get("reasoning_tokens", 0),
                cached_tokens=usage_data.get("cached_tokens", 0)
            )
        except Exception as e:
            logger.error(f"Failed to log token usage: {e}")

    @staticmethod
    def _log_container(user_id: str | None, conversation_id: str, container_id: str | None):
        if not user_id or not container_id:
            return
        try:
            memory_limit = get_code_interpreter_memory()
            ContainerUsageService().log_container_usage(
                user_id=user_id,
                conversation_id=conversation_id,
                container_id=container_id,
                source="chat",
                memory_limit=memory_limit
            )
        except Exception as e:
            logger.error(f"Failed to log container usage: {e}")

    @staticmethod
    def _format_image_assets(raw_assets: List[Any], plot_description: str = "") -> List[Dict[str, Any]]:
        formatted: List[Dict[str, Any]] = []
        for item in raw_assets:
            if isinstance(item, dict):
                url = (item.get("url") or "").strip()
                if not url:
                    continue
                asset = dict(item)
                asset.setdefault("type", "image")
                asset.setdefault("alt", "Web Search Image")
                asset.setdefault("description", "")
                formatted.append(asset)
            elif isinstance(item, str) and item.strip():
                formatted.append({
                    "type": "image",
                    "url": item.strip(),
                    "alt": "Generated Visualization",
                    "description": plot_description
                })
        return formatted

    @classmethod
    def execute_standard_chat(
        cls,
        conversation_input: List[Dict[str, Any]],
        user_id: str | None,
        page: str | None,
        name: str | None,
        email: str | None,
        message: str | None,
        mode: str,
        exam_context: str,
        exam_id: str | None,
        category: str,
        display_name: str,
        requires_visuals: bool,
        requires_web_search: bool,
        arena_id: str | None,
        attachments: List[Dict[str, str]],
        actual_conversation_id: str,
        requires_web_images: bool = False,
        image_query: str = "",
        user_location: Dict[str, str] | None = None
    ) -> Tuple[str, Dict | None]:

        clean_image_query = (image_query or "").strip()
        should_fetch_web_images = bool(requires_web_images and clean_image_query)
        normalized_location = normalize_user_location(user_location)

        logger.info(
            f"ChatService Debug -> ExamID: {exam_id}, Page: {page}, "
            f"WebSearch: {requires_web_search}, WebImages: {should_fetch_web_images}, "
            f"ImageQuery: '{clean_image_query}', UserLocation: {normalized_location}"
        )

        # 1. Setup Resources
        selected_vector_stores = get_stores_for_page(page, exam_id=exam_id)

        # EXCLUSIVE TOOL GATING: Only disable vector stores when live text web search is requested
        if requires_web_search:
            selected_vector_stores = None
            logger.info("Web search flag active: File Search tool disabled to force Open Web execution.")

        runtime_signals = build_runtime_context(
            page=page,
            user_id=user_id,
            name=name,
            email=email,
            requires_visuals=requires_visuals,
            attached_documents=attachments,
            user_location=normalized_location
        )

        system_prompt = ""
        arena_files = []

        # 2. Handle Arenas Context
        if arena_id:
            try:
                arena_context = arena_service.get_arena_context(user_id, arena_id)
                if arena_context:
                    arena_title = arena_context.get("Title", "Custom Arena")
                    arena_instructions = arena_context.get("SystemInstructions", "")

                    arena_vector_store = arena_context.get("VectorStoreId")
                    arena_files = arena_context.get("Files", [])

                    # Respect tool gating for arena vector stores too
                    if arena_vector_store and not requires_web_search:
                        if not selected_vector_stores:
                            selected_vector_stores = []
                        selected_vector_stores.append(arena_vector_store)

                    if arena_instructions and str(arena_instructions).strip():
                        system_prompt = build_arena_system_instructions(
                            arena_title=arena_title,
                            arena_instructions=arena_instructions,
                            runtime_signals=runtime_signals
                        )
            except Exception as e:
                logger.error(f"Failed to load arena context: {e}")

        # 3. Standard System Prompt Fallback
        if not system_prompt:
            system_prompt = build_system_instructions(
                extras=runtime_signals,
                exam_context=exam_context,
                requires_visuals=requires_visuals,
                web_search_active=requires_web_search,
                intent="chat",
                category=category
            )

        # 3.5 Decoupled Visual Reference Note (prevents refusals on explicit photo queries)
        if should_fetch_web_images:
            system_prompt += (
                f"\n\n[SYSTEM NOTE: The interface is fetching and displaying an authentic visual reference "
                f"for '{clean_image_query}' alongside your explanation. Answer naturally from your knowledge; "
                f"do NOT state that you cannot display images and do NOT output raw image URLs or Markdown image links.]"
            )

        # Look up explicit container ID to prevent duplicate billing
        active_container_id = None
        if requires_visuals or (attachments and len(attachments) > 0):
            try:
                active_container_id = ContainerUsageService().get_active_container_for_session(actual_conversation_id)
                if active_container_id:
                    logger.info(f"Reusing existing container ID: {active_container_id} for session {actual_conversation_id}")
            except Exception as e:
                logger.error(f"Failed to fetch active container: {e}")

        plot_description = ""

        # 4. Call AI (Parallel Execution for Visuals and/or Decoupled Web Images)
        try:
            if requires_visuals:
                # Phase 1: Micro-latency Blueprint Generation
                blueprint_instruction = (
                    "You are the analytical engine. Based on the user's request, "
                    "generate a strict analytical blueprint for a mathematical or data plot. "
                )

                blueprint, blueprint_usage = generate_plot_blueprint(
                    conversation_input=conversation_input,
                    mode=mode,
                    system_instruction=blueprint_instruction
                )

                # Phase 1.5: Short-circuit validation
                is_valid_plot = blueprint.chart_type and "none" not in blueprint.chart_type.lower()

                if is_valid_plot:
                    plot_description = (getattr(blueprint, "analytical_concept", "") or "").strip()
                    text_prompt = system_prompt + (
                        f"\n\n[SYSTEM NOTE: A visual plot is simultaneously being generated with the following blueprint:\n"
                        f"Concept: {blueprint.analytical_concept}\n"
                        f"Type: {blueprint.chart_type}\n"
                        f"Ensure your conversational text explanation naturally aligns with this upcoming visualization. "
                        f"CRITICAL: Do NOT write any Python code, do NOT use Matplotlib, and do NOT output code blocks. "
                        f"Your only job is to explain the concept.]"
                    )
                else:
                    text_prompt = system_prompt

                # Phase 2: Parallel Execution of Text, Plot, and Optional Web Image
                max_workers = 3 if should_fetch_web_images else 2
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:

                    future_text = executor.submit(
                        send_message_to_assistant,
                        conversation_input=conversation_input,
                        user_id=user_id,
                        page=page,
                        name=(name or None),
                        email=email,
                        mode=mode,
                        system_instruction=text_prompt,
                        vector_store_ids=selected_vector_stores,
                        requires_visuals=False,
                        requires_web_search=requires_web_search,
                        requires_web_images=False,
                        user_location=normalized_location,
                        attachments=attachments,
                        active_container_id=active_container_id,
                        conversation_id=actual_conversation_id,
                        arena_files=arena_files
                    )

                    future_plot = None
                    if is_valid_plot:
                        future_plot = executor.submit(
                            execute_plot_generation,
                            blueprint=blueprint,
                            mode=mode,
                            active_container_id=active_container_id
                        )

                    future_web_images = None
                    if should_fetch_web_images:
                        future_web_images = executor.submit(
                            WebImageService.fetch_images,
                            clean_image_query,
                            1
                        )

                    response_tuple = future_text.result()

                    plot_urls = []
                    plot_usage = {}
                    container_id = response_tuple[4] if len(response_tuple) > 4 else None

                    if future_plot:
                        plot_urls, plot_container_id, plot_usage = future_plot.result()
                        if plot_container_id:
                            container_id = plot_container_id

                    web_image_assets: List[Dict[str, str]] = []
                    if future_web_images:
                        try:
                            web_image_assets = future_web_images.result() or []
                        except Exception as img_err:
                            logger.warning(f"Parallel web image fetch failed: {img_err}")

                    final_reply_text = response_tuple[0]
                    generated_assets: List[Any] = list(plot_urls)
                    if web_image_assets:
                        generated_assets.extend(web_image_assets)
                    sources_data = response_tuple[2] if len(response_tuple) > 2 else []

                    text_usage = response_tuple[3] if len(response_tuple) > 3 else {}
                    usage_data = {}
                    for key in ["input_tokens", "output_tokens", "total_tokens", "reasoning_tokens", "cached_tokens"]:
                        usage_data[key] = (
                            text_usage.get(key, 0) +
                            blueprint_usage.get(key, 0) +
                            plot_usage.get(key, 0)
                        )

            elif should_fetch_web_images:
                # Parallel Execution: Chat LLM (from weights/RAG) + Lightweight Image API
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                    future_text = executor.submit(
                        send_message_to_assistant,
                        conversation_input=conversation_input,
                        user_id=user_id,
                        page=page,
                        name=(name or None),
                        email=email,
                        mode=mode,
                        system_instruction=system_prompt,
                        vector_store_ids=selected_vector_stores,
                        requires_visuals=False,
                        requires_web_search=requires_web_search,
                        requires_web_images=False,
                        user_location=normalized_location,
                        attachments=attachments,
                        active_container_id=active_container_id,
                        conversation_id=actual_conversation_id,
                        arena_files=arena_files
                    )

                    future_web_images = executor.submit(
                        WebImageService.fetch_images,
                        clean_image_query,
                        1
                    )

                    response_tuple = future_text.result()

                    web_image_assets = []
                    try:
                        web_image_assets = future_web_images.result() or []
                    except Exception as img_err:
                        logger.warning(f"Parallel web image fetch failed: {img_err}")

                final_reply_text = response_tuple[0]
                generated_assets = list(response_tuple[1] or [])
                if web_image_assets:
                    generated_assets.extend(web_image_assets)
                sources_data = response_tuple[2] if len(response_tuple) > 2 else []
                usage_data = response_tuple[3] if len(response_tuple) > 3 else {}
                container_id = response_tuple[4] if len(response_tuple) > 4 else None

            else:
                # Standard linear chat execution (No visuals or web images required)
                response_tuple = send_message_to_assistant(
                    conversation_input=conversation_input,
                    user_id=user_id,
                    page=page,
                    name=(name or None),
                    email=email,
                    mode=mode,
                    system_instruction=system_prompt,
                    vector_store_ids=selected_vector_stores,
                    requires_visuals=False,
                    requires_web_search=requires_web_search,
                    requires_web_images=False,
                    user_location=normalized_location,
                    attachments=attachments,
                    active_container_id=active_container_id,
                    conversation_id=actual_conversation_id,
                    arena_files=arena_files
                )

                final_reply_text = response_tuple[0]
                generated_assets = response_tuple[1] or []
                sources_data = response_tuple[2] if len(response_tuple) > 2 else []
                usage_data = response_tuple[3] if len(response_tuple) > 3 else {}
                container_id = response_tuple[4] if len(response_tuple) > 4 else None

            cls._log_usage(usage_data, user_id, actual_conversation_id, mode)
            cls._log_container(user_id, actual_conversation_id, container_id)

        except Exception as e:
            logger.error(f"OpenAI Chat API failed: {e}")
            raise RuntimeError(f"OpenAI Chat API failed: {e}")

        # 5. Format Metadata Payload
        meta_payload: Dict[str, Any] = {}
        if generated_assets and (requires_visuals or should_fetch_web_images):
            formatted_assets = cls._format_image_assets(generated_assets, plot_description)
            if formatted_assets:
                meta_payload["type"] = "rich_chat"
                meta_payload["assets"] = formatted_assets

        if sources_data:
            meta_payload["sources"] = sources_data

        if not meta_payload:
            meta_payload = None

        return final_reply_text, meta_payload