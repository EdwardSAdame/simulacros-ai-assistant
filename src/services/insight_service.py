# Backend: simulacros-ai-assistant
# File: src/services/insight_service.py

import json
import logging
from typing import Any, Dict, List, Optional

import boto3

from src.config.insight_instructions import (
    INSIGHT_SYSTEM_INSTRUCTIONS,
    build_insight_user_prompt,
)
from src.config.model_config import get_model_config
from src.config.settings import get_openai_client, settings
from src.schemas.insight_schemas import ConversationInsightExtraction
from src.storage.conversations_table import get_conversation_metadata
from src.storage.insights_table import get_insight, save_insight
from src.storage.messages_table import get_all_messages

logger = logging.getLogger(__name__)

_sqs_client = None

MIN_VISIBLE_MESSAGES = 2
MAX_TRANSCRIPT_CHARS = 24000


def _get_sqs_client():
    global _sqs_client
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs", region_name=settings.AWS_REGION)
    return _sqs_client


def enqueue_conversation_insight(
    user_id: str,
    conversation_id: str,
    event_last_updated: str,
) -> bool:
    """
    Sends a non-blocking, delayed SQS event to schedule insight extraction.
    No-ops cleanly if INSIGHTS_QUEUE_URL is not configured (e.g. local dev).
    """
    queue_url = settings.INSIGHTS_QUEUE_URL
    if not queue_url:
        return False

    payload = {
        "user_id": user_id,
        "conversation_id": conversation_id,
        "event_last_updated": event_last_updated,
    }

    try:
        _get_sqs_client().send_message(
            QueueUrl=queue_url,
            MessageBody=json.dumps(payload),
        )
        return True
    except Exception as e:
        logger.warning(
            "Failed to enqueue insight analysis for conversation %s: %s",
            conversation_id,
            e,
        )
        return False


def _is_hidden_message(msg: Dict[str, Any]) -> bool:
    metadata = msg.get("Metadata") or {}
    if isinstance(metadata, dict) and metadata.get("is_hidden"):
        return True

    text = (msg.get("MessageText") or "").strip()
    if not text:
        return True
    if text.startswith("[CONTEXTO INTERNO:") or text.startswith("[SISTEMA:"):
        return True

    return False


def _format_transcript(messages: List[Dict[str, Any]]) -> tuple[str, int]:
    """
    Formats chronological DynamoDB messages into a clean transcript string,
    excluding hidden/internal messages and capping total length.
    """
    lines: List[str] = []
    visible_count = 0

    for msg in messages:
        if _is_hidden_message(msg):
            continue

        role = str(msg.get("Role") or "unknown").strip().lower()
        if role not in ("user", "assistant"):
            continue

        text = (msg.get("MessageText") or "").strip()
        label = "USER" if role == "user" else "ASSISTANT"
        lines.append(f"[{label}]: {text}")
        visible_count += 1

    transcript = "\n\n".join(lines)
    if len(transcript) > MAX_TRANSCRIPT_CHARS:
        transcript = "...[earlier turns truncated]...\n\n" + transcript[-MAX_TRANSCRIPT_CHARS:]

    return transcript, visible_count


def analyze_conversation(
    user_id: str,
    conversation_id: str,
    event_last_updated: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Evaluates debounce/idempotency rules, runs OpenAI Structured Outputs on the
    conversation transcript, and persists the report card to ConversationInsights.
    """
    conv_meta = get_conversation_metadata(user_id, conversation_id) or {}
    current_last_updated = conv_meta.get("LastUpdated") or conv_meta.get("UpdatedAt")

    # 1. Debounce check: skip if the user sent newer messages after this SQS ticket
    if event_last_updated and current_last_updated and current_last_updated > event_last_updated:
        return {
            "status": "skipped",
            "reason": "stale_event_newer_activity",
        }

    # 2. Idempotency check: skip if this exact snapshot was already analyzed
    existing_insight = get_insight(conversation_id)
    if (
        existing_insight
        and current_last_updated
        and existing_insight.get("LastUpdatedSnapshot") == current_last_updated
    ):
        return {
            "status": "skipped",
            "reason": "already_analyzed",
        }

    # 3. Fetch and format visible messages
    messages = get_all_messages(conversation_id)
    transcript, visible_count = _format_transcript(messages)

    if visible_count < MIN_VISIBLE_MESSAGES:
        return {
            "status": "skipped",
            "reason": f"insufficient_messages ({visible_count})",
        }

    exam_context = str(conv_meta.get("ExamContext") or "GENERAL")
    ai_mode = str(conv_meta.get("AiMode") or conv_meta.get("Mode") or "omega")
    channel = str(conv_meta.get("Channel") or "text")

    # 4. Call OpenAI Responses API with Structured Outputs
    cfg = get_model_config(ai_mode)
    client = get_openai_client()

    user_prompt = build_insight_user_prompt(
        transcript,
        exam_context=exam_context,
        ai_mode=ai_mode,
        channel=channel,
    )

    request_kwargs: Dict[str, Any] = {
        "model": cfg.insight_model,
        "instructions": INSIGHT_SYSTEM_INSTRUCTIONS,
        "input": user_prompt,
        "text_format": ConversationInsightExtraction,
    }
    if cfg.insight_temperature is not None:
        request_kwargs["temperature"] = cfg.insight_temperature
    if cfg.insight_top_p is not None:
        request_kwargs["top_p"] = cfg.insight_top_p
    if cfg.insight_reasoning_effort is not None:
        request_kwargs["reasoning"] = {"effort": cfg.insight_reasoning_effort}

    response = client.responses.parse(**request_kwargs)
    extracted: Optional[ConversationInsightExtraction] = response.output_parsed

    if extracted is None:
        raise ValueError(
            f"OpenAI returned no parsed ConversationInsightExtraction for {conversation_id}"
        )

    # 5. Persist structured report card to DynamoDB
    friction_signals_payload = [
        {"category": sig.category.value, "detail": sig.detail}
        for sig in extracted.friction_signals
    ]

    saved_item = save_insight(
        conversation_id=conversation_id,
        user_id=user_id,
        primary_intent=extracted.primary_intent,
        goal_achieved=extracted.goal_achieved,
        sentiment=extracted.sentiment.value,
        feature_requests=list(extracted.feature_requests),
        friction_signals=friction_signals_payload,
        summary=extracted.summary,
        message_count=visible_count,
        exam_context=exam_context,
        ai_mode=ai_mode,
        channel=channel,
        last_updated_snapshot=current_last_updated or event_last_updated,
        model_used=cfg.insight_model,
    )

    return {
        "status": "analyzed",
        "reason": "none",
        "conversation_id": conversation_id,
        "analysis_date": saved_item.get("AnalysisDate"),
    }