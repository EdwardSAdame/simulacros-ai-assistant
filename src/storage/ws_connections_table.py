# src/storage/ws_connections_table.py
import os
import boto3
import logging
from typing import Any, Dict, List, Optional, Tuple
from boto3.dynamodb.conditions import Attr

logger = logging.getLogger(__name__)


class WsConnectionsTable:
    def __init__(self, table_name: str = None):
        self.dynamodb = boto3.resource('dynamodb')

        # If the Lambda handler doesn't pass a name, use the environment variable or default to 'WsConnections'
        actual_table_name = table_name or os.environ.get('TABLE_NAME') or os.environ.get('WS_CONNECTIONS_TABLE_NAME') or 'WsConnections'

        self.table = self.dynamodb.Table(actual_table_name)

    def add_connection(
        self,
        user_id: str,
        connection_id: str,
        user_location: Optional[Dict[str, Any]] = None
    ):
        """
        Saves a new WebSocket connection ID for the user using a DynamoDB String Set,
        and atomically stores the latest approximate userLocation map when provided.
        """
        try:
            sanitized_location: Dict[str, str] = {}
            if isinstance(user_location, dict):
                sanitized_location = {
                    str(k): str(v).strip()
                    for k, v in user_location.items()
                    if v is not None and str(v).strip()
                }

            expression_values: Dict[str, Any] = {":c": {connection_id}}
            if sanitized_location:
                update_expression = "ADD connectionIds :c SET userLocation = :loc"
                expression_values[":loc"] = sanitized_location
            else:
                update_expression = "ADD connectionIds :c"

            self.table.update_item(
                Key={'userId': user_id},
                UpdateExpression=update_expression,
                ExpressionAttributeValues=expression_values
            )
        except Exception as e:
            logger.error(f"Failed to save connection: {e}")
            raise

    def get_connections_and_location(self, user_id: str) -> Tuple[List[str], Optional[Dict[str, str]]]:
        """
        Retrieves all active WebSocket connection IDs and the stored userLocation
        for the user in a single DynamoDB GetItem call.
        """
        if not user_id:
            return [], None

        try:
            response = self.table.get_item(Key={'userId': user_id})
            item = response.get('Item', {})
            connections = list(item.get('connectionIds', set()))
            raw_location = item.get('userLocation')
            user_location = dict(raw_location) if isinstance(raw_location, dict) and raw_location else None
            return connections, user_location
        except Exception as e:
            logger.error(f"Failed to get connections and location for user {user_id}: {e}")
            return [], None

    def get_connection_ids(self, user_id: str) -> List[str]:
        """
        Retrieves all active WebSocket connection IDs for the user.
        """
        connections, _ = self.get_connections_and_location(user_id)
        return connections

    def remove_connection_by_id(self, connection_id: str):
        """
        Removes a connection using the connectionId from the String Set.
        If it was the user's last connection, it deletes the entire user row to keep the database clean.
        Silently returns if the connection is already gone.
        """
        if not connection_id:
            return

        try:
            # Step 1: Scan to find which user owns this connectionId
            response = self.table.scan(
                FilterExpression=Attr('connectionIds').contains(connection_id)
            )

            items = response.get('Items', [])
            if not items:
                # Already deleted or never existed. Fail silently to avoid log spam.
                return

            for item in items:
                user_id = item['userId']

                # Step 2: Remove the specific connection ID AND ask DynamoDB to return the remaining attributes
                update_response = self.table.update_item(
                    Key={'userId': user_id},
                    UpdateExpression="DELETE connectionIds :c",
                    ExpressionAttributeValues={":c": {connection_id}},
                    ReturnValues="UPDATED_NEW"
                )

                # Step 3: Check if the set is empty/missing. If so, delete the zombie row entirely.
                remaining_attributes = update_response.get('Attributes', {})
                if 'connectionIds' not in remaining_attributes or not remaining_attributes['connectionIds']:
                    self.table.delete_item(Key={'userId': user_id})

        except Exception as e:
            logger.error(f"Error removing connection {connection_id}: {str(e)}")