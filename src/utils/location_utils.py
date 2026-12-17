# FILE: src/utils/location_utils.py
import logging
import os
from datetime import datetime, timezone as dt_timezone
from typing import Any, Dict, Optional
from urllib.parse import unquote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

DEFAULT_COUNTRY = os.environ.get("DEFAULT_USER_COUNTRY", "CO").strip().upper()
DEFAULT_TIMEZONE = os.environ.get("DEFAULT_USER_TIMEZONE", "America/Bogota").strip()

CF_HEADER_COUNTRY = "cloudfront-viewer-country"
CF_HEADER_REGION = "cloudfront-viewer-country-region-name"
CF_HEADER_CITY = "cloudfront-viewer-city"
CF_HEADER_TIMEZONE = "cloudfront-viewer-time-zone"


def _decode_header_value(raw_value: Any) -> str:
    if raw_value is None:
        return ""
    return unquote(str(raw_value)).strip()


def _is_valid_timezone(tz_name: str) -> bool:
    if not tz_name:
        return False
    try:
        ZoneInfo(tz_name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def get_default_location() -> Dict[str, str]:
    location: Dict[str, str] = {"type": "approximate"}
    if DEFAULT_COUNTRY:
        location["country"] = DEFAULT_COUNTRY
    if DEFAULT_TIMEZONE:
        location["timezone"] = DEFAULT_TIMEZONE
    return location


def extract_location_from_headers(headers: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """
    Extracts and percent-decodes AWS CloudFront viewer geolocation headers into
    OpenAI's approximate user_location schema.
    """
    if not headers or not isinstance(headers, dict):
        return get_default_location()

    normalized_headers = {str(k).lower(): v for k, v in headers.items()}

    country = _decode_header_value(normalized_headers.get(CF_HEADER_COUNTRY)).upper()
    region = _decode_header_value(normalized_headers.get(CF_HEADER_REGION))
    city = _decode_header_value(normalized_headers.get(CF_HEADER_CITY))
    tz_name = _decode_header_value(normalized_headers.get(CF_HEADER_TIMEZONE))

    if len(country) != 2 or not country.isalpha():
        country = ""

    if not country and not region and not city and not tz_name:
        return get_default_location()

    location: Dict[str, str] = {"type": "approximate"}
    if country:
        location["country"] = country
    elif DEFAULT_COUNTRY:
        location["country"] = DEFAULT_COUNTRY

    if region:
        location["region"] = region
    if city:
        location["city"] = city

    if tz_name and _is_valid_timezone(tz_name):
        location["timezone"] = tz_name
    elif DEFAULT_TIMEZONE:
        location["timezone"] = DEFAULT_TIMEZONE

    return location


def normalize_user_location(raw_location: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """
    Validates a stored location dictionary before passing it to OpenAI web_search
    or injecting it into runtime instructions.
    """
    if not raw_location or not isinstance(raw_location, dict):
        return get_default_location()

    location: Dict[str, str] = {"type": "approximate"}

    country = str(raw_location.get("country") or "").strip().upper()
    if len(country) == 2 and country.isalpha():
        location["country"] = country
    elif DEFAULT_COUNTRY:
        location["country"] = DEFAULT_COUNTRY

    region = str(raw_location.get("region") or "").strip()
    if region:
        location["region"] = region

    city = str(raw_location.get("city") or "").strip()
    if city:
        location["city"] = city

    tz_name = str(raw_location.get("timezone") or "").strip()
    if tz_name and _is_valid_timezone(tz_name):
        location["timezone"] = tz_name
    elif DEFAULT_TIMEZONE:
        location["timezone"] = DEFAULT_TIMEZONE

    return location


def format_location_context(user_location: Optional[Dict[str, Any]]) -> str:
    """
    Builds a concise runtime context signal with approximate geography and timezone
    for system prompt injection, leaving date/time formatting to time_utils.py.
    """
    loc = normalize_user_location(user_location)
    geo_parts = [part for part in (loc.get("city"), loc.get("region"), loc.get("country")) if part]
    geo_str = ", ".join(geo_parts) if geo_parts else "Unknown"
    tz_label = loc.get("timezone", "")

    tz_suffix = f" | Timezone: {tz_label}" if tz_label else ""
    return (
        f"Approximate User Location: {geo_str}{tz_suffix}. "
        f"Use this geographic context implicitly for local relevance, currency, and regional context. "
        f"Do not state or reveal the user's location unless directly relevant to answering their request."
    )
    """
    Builds a concise runtime context block with localized date/time and
    approximate geography for system prompt injection.
    """
    loc = normalize_user_location(user_location)
    tz_name = loc.get("timezone", "")

    try:
        tz_info = ZoneInfo(tz_name) if tz_name else dt_timezone.utc
        tz_label = tz_name or "UTC"
    except (ZoneInfoNotFoundError, ValueError):
        tz_info = dt_timezone.utc
        tz_label = "UTC"

    now_local = datetime.now(tz_info)
    timestamp_str = now_local.strftime("%Y-%m-%d %H:%M")

    geo_parts = [part for part in (loc.get("city"), loc.get("region"), loc.get("country")) if part]
    geo_str = ", ".join(geo_parts) if geo_parts else "Unknown"

    return (
        f"Current Local Date/Time: {timestamp_str} ({tz_label})\n"
        f"Approximate User Location: {geo_str}\n"
        f"Location Policy: Use this geographic and temporal context implicitly for local relevance, "
        f"currency, and relative dates. Do not mention or reveal the user's location unless directly "
        f"relevant to answering their request."
    )