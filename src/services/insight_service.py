# Add these imports at the top of src/services/insight_service.py
import json
import boto3
from src.config.settings import get_openai_client, settings

_sqs_client = None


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