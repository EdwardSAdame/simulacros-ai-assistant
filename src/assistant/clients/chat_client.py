# Backend: simulacros-ai-assistant
# File: src/assistant/clients/chat_client.py

import logging
import re
import openai
from typing import List, Dict, Any, Tuple, Generator, Optional

from src.config.settings import (
    get_openai_client,
    get_image_generation_size,
    get_image_generation_partials
)
from src.config.model_config import get_model_config

from src.services.signal_service import build_runtime_signals
from src.assistant.artifact_handler import handle_generated_files
from src.utils.response_parser import (
    extract_sources,
    extract_web_search_images,
    clean_text_citations
)
from src.services.image_usage_service import ImageUsageService

from .base_client import BaseAssistantClient

logger = logging.getLogger(__name__)


class ChatClient:
    """
    Handles standard and streaming chat interactions with OpenAI.
    """

    @staticmethod
    def _log_web_image_diagnostics(output_list: List[Any], extracted_images: List[Any], context: str = "chat") -> None:
        ws_calls = [
            item for item in (output_list or [])
            if (isinstance(item, dict) and item.get("type") == "web_search_call")
            or getattr(item, "type", None) == "web_search_call"
        ]
        logger.info(
            f"Web image search summary ({context}) -> "
            f"web_search_calls={len(ws_calls)}, extracted_images={len(extracted_images)}"
        )
        if not extracted_images and ws_calls:
            result_types = []
            for call in ws_calls:
                results = call.get("results") if isinstance(call, dict) else getattr(call, "results", None)
                for r in (results or []):
                    r_type = r.get("type") if isinstance(r, dict) else getattr(r, "type", type(r).__name__)
                    result_types.append(r_type)
            logger.warning(
                f"Web image search ({context}) returned 0 images. Result types seen: {result_types}"
            )

    @staticmethod
    def send_message_to_assistant(
        conversation_input: List[Dict[str, Any]],
        user_id: str | None = None,
        page: str | None = None,
        name: str | None = None,
        email: str | None = None,
        mode: str = "omega",
        system_instruction: str | None = None,
        vector_store_ids: List[str] | None = None,
        requires_visuals: bool = False,
        requires_web_search: bool = False,
        requires_web_images: bool = False,
        user_location: Dict[str, str] | None = None,
        attachments: List[Dict[str, str]] | None = None,
        active_container_id: str | None = None,
        conversation_id: str | None = None,
        arena_files: List[Dict[str, Any]] | None = None
    ) -> Tuple[str, List[Any], List[Dict[str, str]], Dict[str, int], Optional[str]]:

        client = get_openai_client()
        cfg = get_model_config(mode)

        system_text = system_instruction or build_runtime_signals(
            user_id, page, name, email, exam_context="GENERAL", requires_visuals=requires_visuals, intent="chat"
        )
        api_input = [{"role": "system", "content": [{"type": "input_text", "text": system_text}]}]
        api_input.extend(conversation_input)

        if attachments:
            BaseAssistantClient.inject_file_inputs(api_input, attachments, cfg.document_detail_level)

        tools = BaseAssistantClient.configure_tools(
            vector_store_ids=vector_store_ids,
            requires_visuals=requires_visuals,
            requires_creative_images=False,
            attachments=attachments,
            requires_web_search=requires_web_search,
            requires_web_images=requires_web_images,
            user_location=user_location,
            cfg=cfg,
            active_container_id=active_container_id,
            code_interpreter_only=False
        )

        req = BaseAssistantClient.build_request_payload(cfg, api_input, tools)

        try:
            resp = client.responses.create(**req)

        except openai.BadRequestError as e:
            error_message = str(e)
            if "context_length_exceeded" in error_message:
                logger.warning(f"Context length exceeded for model {cfg.model}. Initiating fallback circuit breaker to gpt-5.6-luna.")
                req["model"] = "gpt-5.6-luna"
                resp = client.responses.create(**req)
            else:
                logger.error(f"Chat failed with BadRequestError: {error_message}")
                raise e
        except Exception as e:
            logger.error(f"Chat failed: {e}")
            raise e

        text = getattr(resp, "output_text", None)
        output_list = getattr(resp, "output", []) or []

        if not text:
            chunks = []
            for item in output_list:
                content_list = getattr(item, "content", []) or []
                for c in content_list:
                    if getattr(c, "type", "") == "text":
                        chunks.append(getattr(c, "text", ""))
            text = "\n".join(chunks).strip()

        if text:
            text = re.sub(r"\[.*?\]\(sandbox:/mnt/data/.*?\)", "", text).strip()
            text = clean_text_citations(text)

        container_id = BaseAssistantClient.extract_container_id(output_list)

        generated_urls_map = handle_generated_files(client, resp, folder="chat_assets")

        if isinstance(generated_urls_map, dict) and user_id:
            creative_image_urls = [url for fname, url in generated_urls_map.items() if fname.startswith("creative_image_")]
            creative_image_count = len(creative_image_urls)

            if creative_image_count > 0:
                try:
                    active_conversation = conversation_id if conversation_id else f"chat_{user_id[-6:]}"
                    image_tracker = ImageUsageService()
                    image_tracker.log_image_usage(
                        user_id=user_id,
                        conversation_id=active_conversation,
                        source="chat",
                        tier=mode,
                        engine=cfg.image_model,
                        size=get_image_generation_size(),
                        quality=cfg.image_quality,
                        partials=get_image_generation_partials(),
                        image_count=creative_image_count,
                        image_url=creative_image_urls[0] if creative_image_urls else None
                    )
                except Exception as track_err:
                    logger.error(f"Failed to log standard chat image usage: {track_err}")

        # Pass arena_files down to the parser
        sources_list = extract_sources(resp, arena_files)
        generated_assets: List[Any] = (
            list(generated_urls_map.values()) if isinstance(generated_urls_map, dict)
            else list(generated_urls_map or [])
        )

        if requires_web_images:
            web_search_images = extract_web_search_images(resp)
            ChatClient._log_web_image_diagnostics(output_list, web_search_images, context="chat")
            if web_search_images:
                generated_assets.extend(web_search_images)

        usage_data = BaseAssistantClient.extract_usage_metrics(getattr(resp, "usage", None))

        return (text or "[No response]", generated_assets, sources_list, usage_data, container_id)

    @staticmethod
    def stream_chat_response(
        conversation_input: List[Dict[str, Any]],
        user_id: str | None = None,
        page: str | None = None,
        name: str | None = None,
        email: str | None = None,
        mode: str = "omega",
        system_instruction: str | None = None,
        enable_image_generation: bool = True,
        requires_web_search: bool = False,
        requires_web_images: bool = False,
        user_location: Dict[str, str] | None = None,
        attachments: List[Dict[str, str]] | None = None,
        arena_files: List[Dict[str, Any]] | None = None
    ) -> Generator[Any, None, None]:

        client = get_openai_client()
        cfg = get_model_config(mode)

        system_text = system_instruction or build_runtime_signals(
            user_id, page, name, email, requires_visuals=False, intent="chat"
        )

        api_input = [{"role": "system", "content": [{"type": "input_text", "text": system_text}]}]
        api_input.extend(conversation_input)

        if attachments:
            BaseAssistantClient.inject_file_inputs(api_input, attachments, cfg.document_detail_level)

        tools = BaseAssistantClient.configure_tools(
            vector_store_ids=None,
            requires_visuals=False,
            requires_creative_images=enable_image_generation and not requires_web_images,
            attachments=attachments,
            requires_web_search=requires_web_search,
            requires_web_images=requires_web_images,
            user_location=user_location,
            cfg=cfg,
            active_container_id=None,
            code_interpreter_only=False
        )

        req = BaseAssistantClient.build_request_payload(cfg, api_input, tools)
        req["stream"] = True

        try:
            stream = client.responses.create(**req)

        except openai.BadRequestError as e:
            error_message = str(e)
            if "context_length_exceeded" in error_message:
                logger.warning(f"Context length exceeded for model {cfg.model} during stream. Initiating fallback circuit breaker to gpt-5.6-luna.")
                req["model"] = "gpt-5.6-luna"
                stream = client.responses.create(**req)
            else:
                logger.error(f"Stream chat failed with BadRequestError: {error_message}")
                raise e
        except Exception as e:
            logger.error(f"Stream chat failed: {e}")
            raise e

        for event in stream:
            event_type = getattr(event, "type", "")

            if event_type == "response.completed":
                resp_obj = getattr(event, "response", event)

                # Extract and yield usage metrics
                usage_obj = getattr(resp_obj, "usage", None)
                if usage_obj is not None:
                    yield {"type": "usage_metrics", "data": BaseAssistantClient.extract_usage_metrics(usage_obj)}

                # Pass arena_files down to the parser
                sources_list = extract_sources(resp_obj, arena_files)
                if sources_list:
                    yield {"type": "sources", "data": sources_list}

                if requires_web_images:
                    web_search_images = extract_web_search_images(resp_obj)
                    ChatClient._log_web_image_diagnostics(
                        getattr(resp_obj, "output", []) or [],
                        web_search_images,
                        context="stream"
                    )
                    if web_search_images:
                        yield {"type": "web_search_images", "data": web_search_images}

            else:
                yield event