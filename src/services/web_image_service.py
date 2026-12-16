# FILE: src/services/web_image_service.py
import logging
import os
import re
from typing import Dict, List, Optional
import httpx

logger = logging.getLogger(__name__)

WIKIMEDIA_HEADERS = {
    "User-Agent": "InvictoRomaAssistant/1.0 (https://www.invicto.com.co/roma)",
    "Api-User-Agent": "InvictoRomaAssistant/1.0 (https://www.invicto.com.co/roma)"
}

EXCLUDED_TITLE_KEYWORDS = (
    "logo", "icon", "flag_of", "coat_of_arms", "escudo", "bandera",
    "mapa", "map_of", "signature", "firma", "commons-logo", "placeholder"
)


class WebImageService:
    """
    Lightweight, decoupled image retrieval service for visual chat enrichment.
    Queries Wikipedia pageimages (es -> en), falls back to Wikimedia Commons,
    and optionally falls back to Brave Image Search if BRAVE_SEARCH_API_KEY is set.
    """

    TIMEOUT_SECONDS = 3.5

    @staticmethod
    def _strip_html(text: str) -> str:
        if not text:
            return ""
        return re.sub(r"<[^>]+>", "", text).strip()

    @staticmethod
    def _is_usable_image_url(url: str) -> bool:
        if not url or not url.startswith("http"):
            return False
        lower = url.split("?")[0].lower()
        blocked_ext = (".svg", ".pdf", ".djvu", ".ogv", ".ogg", ".webm", ".mp4")
        if any(lower.endswith(ext) for ext in blocked_ext):
            return False
        if any(bad in lower for bad in EXCLUDED_TITLE_KEYWORDS):
            return False
        return True

    @classmethod
    def _fetch_from_wikipedia(cls, client: httpx.Client, query: str, lang: str = "es") -> Optional[Dict[str, str]]:
        endpoint = f"https://{lang}.wikipedia.org/w/api.php"
        params = {
            "action": "query",
            "format": "json",
            "formatversion": "2",
            "generator": "search",
            "gsrsearch": query,
            "gsrlimit": 5,
            "prop": "pageimages|pageterms",
            "piprop": "thumbnail",
            "pithumbsize": 1000
        }

        resp = client.get(endpoint, params=params, headers=WIKIMEDIA_HEADERS)
        resp.raise_for_status()
        pages = resp.json().get("query", {}).get("pages", [])
        if not pages:
            return None

        # MediaWiki generator results are not guaranteed to be in relevance order
        pages.sort(key=lambda p: p.get("index", 999))

        for page in pages:
            thumb = page.get("thumbnail") or {}
            url = (thumb.get("source") or "").strip()
            if not cls._is_usable_image_url(url):
                continue

            title = (page.get("title") or query).strip()
            descriptions = (page.get("terms") or {}).get("description") or []
            description = descriptions[0].strip() if descriptions else title

            return {
                "type": "image",
                "url": url,
                "alt": title,
                "description": description
            }

        return None

    @classmethod
    def _fetch_from_wikimedia_commons(cls, client: httpx.Client, query: str) -> Optional[Dict[str, str]]:
        endpoint = "https://commons.wikimedia.org/w/api.php"
        params = {
            "action": "query",
            "format": "json",
            "formatversion": "2",
            "generator": "search",
            "gsrnamespace": 6,
            "gsrsearch": query,
            "gsrlimit": 6,
            "prop": "imageinfo",
            "iiprop": "url|extmetadata",
            "iiurlwidth": 1000,
            "iiextmetadatafilter": "ImageDescription|Artist|LicenseShortName"
        }

        resp = client.get(endpoint, params=params, headers=WIKIMEDIA_HEADERS)
        resp.raise_for_status()
        pages = resp.json().get("query", {}).get("pages", [])
        if not pages:
            return None

        pages.sort(key=lambda p: p.get("index", 999))

        for page in pages:
            info_list = page.get("imageinfo") or []
            if not info_list:
                continue
            info = info_list[0]
            url = (info.get("thumburl") or info.get("url") or "").strip()
            if not cls._is_usable_image_url(url):
                continue

            raw_title = (page.get("title") or "").replace("File:", "").rsplit(".", 1)[0].strip()
            extmeta = info.get("extmetadata") or {}
            raw_desc = (extmeta.get("ImageDescription") or {}).get("value", "")
            clean_desc = cls._strip_html(raw_desc)
            if len(clean_desc) > 180:
                clean_desc = clean_desc[:177].rstrip() + "..."

            return {
                "type": "image",
                "url": url,
                "alt": raw_title or query,
                "description": clean_desc or raw_title or query
            }

        return None

    @classmethod
    def _fetch_from_brave(cls, client: httpx.Client, query: str) -> Optional[Dict[str, str]]:
        api_key = os.environ.get("BRAVE_SEARCH_API_KEY", "").strip()
        if not api_key:
            return None

        endpoint = "https://api.search.brave.com/res/v1/images/search"
        headers = {
            "Accept": "application/json",
            "X-Subscription-Token": api_key
        }
        params = {
            "q": query,
            "country": "CO",
            "search_lang": "es",
            "safesearch": "strict",
            "count": 5
        }

        resp = client.get(endpoint, params=params, headers=headers)
        resp.raise_for_status()
        results = resp.json().get("results") or []

        for item in results:
            props = item.get("properties") or {}
            thumb = item.get("thumbnail") or {}
            url = (props.get("url") or thumb.get("src") or "").strip()
            if not cls._is_usable_image_url(url):
                continue

            title = (item.get("title") or query).strip()
            source = (item.get("source") or "").strip()
            description = f"{title} ({source})" if source else title

            return {
                "type": "image",
                "url": url,
                "alt": title,
                "description": description
            }

        return None

    @classmethod
    def fetch_images(cls, query: str, max_results: int = 1) -> List[Dict[str, str]]:
        clean_query = (query or "").strip()
        if not clean_query:
            return []

        assets: List[Dict[str, str]] = []

        try:
            with httpx.Client(timeout=cls.TIMEOUT_SECONDS, follow_redirects=True) as client:
                for source_name, fetcher in (
                    ("wikipedia_es", lambda: cls._fetch_from_wikipedia(client, clean_query, lang="es")),
                    ("wikipedia_en", lambda: cls._fetch_from_wikipedia(client, clean_query, lang="en")),
                    ("wikimedia_commons", lambda: cls._fetch_from_wikimedia_commons(client, clean_query)),
                    ("brave_images", lambda: cls._fetch_from_brave(client, clean_query)),
                ):
                    try:
                        asset = fetcher()
                        if asset:
                            logger.info(
                                f"WebImageService matched query='{clean_query}' via {source_name}: {asset['url']}"
                            )
                            assets.append(asset)
                            if len(assets) >= max_results:
                                break
                    except Exception as src_err:
                        logger.warning(f"WebImageService {source_name} lookup failed for '{clean_query}': {src_err}")
        except Exception as e:
            logger.error(f"WebImageService failed for '{clean_query}': {e}")

        if not assets:
            logger.info(f"WebImageService returned 0 images for query='{clean_query}'")

        return assets