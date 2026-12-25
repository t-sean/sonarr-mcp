import logging
import math
import requests
import os
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from dotenv import load_dotenv
load_dotenv()

mcp = FastMCP("sonarr-mcp")

SONARR_URL = os.getenv("SONARR_URL", "http://localhost:7878")
SONARR_API_KEY = os.getenv("SONARR_API_KEY")

def _timeout_setting(name: str, default: str) -> float:
    value = float(os.getenv(name, default))
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number of seconds")
    return value

SONARR_CONNECT_TIMEOUT = _timeout_setting("SONARR_CONNECT_TIMEOUT", "3.05")
SONARR_READ_TIMEOUT = _timeout_setting("SONARR_READ_TIMEOUT", "20")

def _api_error(endpoint: str, message: str, method: str) -> ToolError:
    detail = f"Sonarr {endpoint}: {message}"
    if method.upper() not in ("GET", "HEAD"):
        detail += " The operation may have been applied; check Sonarr before retrying."
    logging.error("%s", detail)
    return ToolError(detail)

def _make_api_request(endpoint: str, method: str = "GET", **kwargs) -> dict | list:
    """Make API request with consistent error handling."""
    try:
        response = requests.request(
            method,
            f"{SONARR_URL}/api/v3/{endpoint}",
            headers={"X-Api-Key": SONARR_API_KEY},
            timeout=(SONARR_CONNECT_TIMEOUT, SONARR_READ_TIMEOUT),
            **kwargs
        )
        response.raise_for_status()
    except requests.exceptions.Timeout:
        raise _api_error(endpoint, "request timed out", method) from None
    except requests.exceptions.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else "unknown"
        raise _api_error(endpoint, f"HTTP {status}", method) from None
    except requests.exceptions.RequestException:
        raise _api_error(endpoint, "connection or request failed", method) from None

    if response.status_code == 204 or not response.content:
        if method.upper() in ("GET", "HEAD"):
            raise _api_error(endpoint, "empty response", method)
        return {"success": True}

    try:
        result = response.json()
    except ValueError:
        raise _api_error(endpoint, "invalid JSON response", method) from None
    if not isinstance(result, (dict, list)):
        raise _api_error(endpoint, "unexpected JSON response", method) from None
    return result

def _expect_object(value: dict | list, endpoint: str, method: str = "GET") -> dict:
    if not isinstance(value, dict):
        raise _api_error(endpoint, "expected a JSON object", method)
    return value

def _expect_list(value: dict | list, endpoint: str) -> list:
    if not isinstance(value, list):
        raise _api_error(endpoint, "expected a JSON array", "GET")
    return value

@mcp.tool()  
def get_download_queue(page: int) -> dict:
    """Get the current download queue from Sonarr. Use this to find broken or stalled downloads. Results are paginated."""
    logging.info("Fetching download queue...")
    queue = _expect_object(_make_api_request("queue", params={"page": page}), "queue")
    records = queue.get("records")
    if not isinstance(records, list):
        raise _api_error("queue", "expected a records array", "GET")
    logging.info(f"Found {len(records)} item(s) in the download queue.")
    return {
        "page": queue.get("page"),
        "pageSize": queue.get("pageSize"),
        "totalRecords": queue.get("totalRecords"),
        "records": [
            {
                "queueId": r.get("id"),
                "seriesId": r.get("seriesId"),
                "seasonNumber": r.get("seasonNumber"),
                "episodeId": r.get("episodeId"),
                "title": r.get("title"),
                "status": r.get("status"),
                "trackedDownloadStatus": r.get("trackedDownloadStatus"),
                "statusMessages": r.get("statusMessages"),
                "errorMessage": r.get("errorMessage"),
            }
            for r in records
        ],
    }

@mcp.tool()
def clear_download_queue_items(queue_ids: list[int], blockList: bool = False, skipRedownload: bool = False) -> dict:
    """Remove items from the download queue by their queue IDs. Optionally block the items and/or skip redownload."""
    logging.info(f"Clearing download queue item with IDs: {queue_ids}...")
    response = _make_api_request(f"queue/bulk", method="DELETE", json={"ids": queue_ids}, params={
        "blocklist": blockList,
        "skipRedownload": skipRedownload,
        "removeFromClient": True
    })
    return response

@mcp.tool() 
def download_episodes(episode_ids: list[int]):
    """Trigger download for specific episodes by their episode IDs."""
    logging.info(f"Triggering download for episode IDs: {episode_ids}...")
    result = _expect_object(_make_api_request(f"command", method="POST", json={
        "name": "EpisodeSearch",
        "episodeIds": episode_ids
    }), "command", "POST")
    if "status" not in result:
        raise _api_error("command", "response has no status", "POST")
    return result["status"]

@mcp.tool()
def download_series(series_id: int, season_number: int | None):
    """Trigger download for all missing episodes in a series by its series ID. And optionally a specific season number."""
    logging.info(f"Triggering download for series ID: {series_id}...")
    params = {
        "name": "SeriesSearch",
        "seriesId": series_id
    }
    if season_number is not None:
        params["seasonNumber"] = season_number
        params["name"] = "SeasonSearch"
    result = _expect_object(_make_api_request(f"command", method="POST", json=params), "command", "POST")
    if "status" not in result:
        raise _api_error("command", "response has no status", "POST")
    return result["status"]

@mcp.tool()
def lookup_series(term: str) -> list[dict]:
    """Lookup series by a search term. Returns a list of series in library"""
    logging.info(f"Looking up series with term: {term}...")
    results = _expect_list(_make_api_request("series/lookup", params={"term": term}), "series/lookup")
    logging.info(f"Found {len(results)} series matching the term.")
    return [
        {
            "seriesId": r.get("id"),
            "status": r.get("status"),
            "title": r.get("title"),
            "year": r.get("year"),
            "seasons": r.get("seasons"),
            "monitored": r.get("monitored"),
            "monitorNewItems": r.get("monitorNewItems"),
        }
        for r in results if r.get("id") is not None
    ]

@mcp.tool()
def get_episodes_by_series(series_id: int, season_number: int | None = None) -> list[dict]:
    """Get all episodes for a given series ID. Optionally filter by season number."""
    logging.info(f"Fetching episodes for series ID: {series_id}...")
    params = {
        "seriesId": series_id,
        "includeEpisodeFile": True
    }
    if season_number is not None:
        params["seasonNumber"] = season_number
    episodes = _expect_list(_make_api_request("episode", params=params), "episode")
    logging.info(f"Found {len(episodes)} episode(s) for series ID: {series_id}.")
    return [
        {
            "episodeId": e.get("id"),
            "airDate": e.get("airDate"),
            "seasonNumber": e.get("seasonNumber"),
            "episodeNumber": e.get("episodeNumber"),
            "episodeFileId": e.get("episodeFile").get("id") if e.get("episodeFile") else None,
            "episodeFileQuality": e.get("episodeFile").get("quality").get("quality").get("name") if e.get("episodeFile") else None,
            "title": e.get("title"),
            "monitored": e.get("monitored"),
            "hasFile": e.get("hasFile"),
        }
        for e in episodes
    ]

@mcp.tool() 
def delete_episode_files(episode_file_ids: list[int]) -> dict:
    """Delete files for specific episodes by their episode IDs."""
    logging.info(f"Deleting files for episode IDs: {episode_file_ids}...")
    result = _make_api_request("episode/file", method="DELETE", json={
        "episodeIds": episode_file_ids
    })
    return result