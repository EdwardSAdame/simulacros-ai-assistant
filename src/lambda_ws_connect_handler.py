# src/lambda_ws_connect_handler.py
import logging
from src.storage.ws_connections_table import WsConnectionsTable
from src.utils.location_utils import extract_location_from_headers
from src.utils.logging_utils import log_event, set_invocation_context

# --- Setup logging ---
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# --- Instantiate the DynamoDB table manager ---
ws_connections_table = WsConnectionsTable()


def lambda_handler(event, context):
    """
    Handles new WebSocket connections.
    Retrieves userId from query parameters, extracts approximate viewer geolocation
    from CloudFront headers, and persists both in DynamoDB.
    """
    set_invocation_context(context)

    connection_id = event.get('requestContext', {}).get('connectionId')

    # Get userId from the query string (wss://.../prod?userId=some-unique-id)
    query_params = event.get('queryStringParameters') or {}
    user_id = query_params.get('userId')

    if not connection_id or not user_id:
        log_event("ws_connect_failed", {
            "reason": "Missing connectionId or userId",
            "connection_id": connection_id,
            "user_id": user_id
        }, level="warning")
        return {'statusCode': 400, 'body': 'connectionId and userId are required.'}

    headers = event.get('headers') or {}
    user_location = extract_location_from_headers(headers)

    try:
        ws_connections_table.add_connection(
            user_id=user_id,
            connection_id=connection_id,
            user_location=user_location
        )

        log_event("ws_client_connected", {
            "user_id": user_id,
            "connection_id": connection_id,
            "user_location": user_location
        })
        return {'statusCode': 200, 'body': 'Connected.'}

    except Exception as e:
        log_event("ws_connect_exception", {
            "user_id": user_id,
            "connection_id": connection_id
        }, level="error", error=e)
        return {'statusCode': 500, 'body': 'Failed to connect.'}