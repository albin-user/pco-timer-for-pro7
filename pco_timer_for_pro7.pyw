#!/usr/bin/env python3
"""
PCO Timer for ProPresenter
Fetches countdown timers from Planning Center Online and drives a ProPresenter
countdown timer via its HTTP API.

Uses a three-state machine (IDLE → SCANNING → TRACKING) to minimize API calls
and correctly handle multiple simultaneous live plans via live_start_at comparison.
"""

import os
import sys
import time
import signal
import logging
from pathlib import Path
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from urllib.parse import quote

import requests
from dotenv import load_dotenv

# Load .env file from the script's directory
SCRIPT_DIR = Path(__file__).parent.resolve()
load_dotenv(SCRIPT_DIR / ".env")

# ============ CONFIGURATION ============
PCO_APP_ID = os.environ.get("PCO_APP_ID", "")
PCO_SECRET = os.environ.get("PCO_SECRET", "")

# Option A: Monitor a specific service type directly (takes priority)
PCO_SERVICE_TYPE_ID = os.environ.get("PCO_SERVICE_TYPE_ID", "")

# Option B: Monitor all service types in a folder
PCO_FOLDER_ID = os.environ.get("PCO_FOLDER_ID", "")

PRO7_HOST = os.environ.get("PRO7_HOST", "localhost")
PRO7_PORT = int(os.environ.get("PRO7_PORT", "1025"))
PRO7_TIMER_NAME = os.environ.get("PRO7_TIMER_NAME", "PCO Timer")

LOG_FILE = SCRIPT_DIR / "pco_timer.log"

PCO_FETCH_INTERVAL = 2  # seconds — poll tracked plan
RESCAN_INTERVAL = 30  # seconds — re-scan for plans when idle
TRACKING_FULL_SCAN_INTERVAL = 60  # seconds — full scan during tracking
PRO7_RECONNECT_INTERVAL = 10  # seconds — retry ProPresenter connection
# ========================================

# PCO API base URL
PCO_API_BASE = "https://api.planningcenteronline.com/services/v2"


def setup_logging():
    """Configure logging with rotation and console output."""
    SCRIPT_DIR.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("pco_timer")
    logger.setLevel(logging.DEBUG)

    formatter = logging.Formatter("%(asctime)s - %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    # Rotating file handler - max 1MB, keep 3 backups
    file_handler = RotatingFileHandler(
        LOG_FILE,
        maxBytes=1024 * 1024,
        backupCount=3,
        encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    # Console handler — INFO+ to stderr so users see key events
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    return logger


class PCOClient:
    """Planning Center Online API client."""

    def __init__(self, app_id: str, secret: str, logger: logging.Logger):
        self.logger = logger
        self.session = requests.Session()
        self.session.auth = (app_id, secret)
        self.session.headers.update({"Accept": "application/json"})

    def _get(self, endpoint: str, params: dict = None) -> dict | None:
        """Make a GET request to the PCO API."""
        url = f"{PCO_API_BASE}{endpoint}"
        try:
            start = time.time()
            response = self.session.get(url, params=params, timeout=10)
            elapsed = time.time() - start
            response.raise_for_status()
            self.logger.debug(f"API {endpoint} → {response.status_code} ({elapsed:.1f}s)")
            return response.json()
        except requests.exceptions.RequestException as e:
            self.logger.error(f"PCO API error: {e}")
            return None

    def verify_credentials(self) -> bool:
        """Check that PCO credentials are valid. Returns True on success."""
        if PCO_SERVICE_TYPE_ID:
            endpoint = f"/service_types/{PCO_SERVICE_TYPE_ID}"
            params = None
        else:
            endpoint = f"/folders/{PCO_FOLDER_ID}/service_types"
            params = {"per_page": "1"}
        try:
            response = self.session.get(
                f"{PCO_API_BASE}{endpoint}",
                params=params,
                timeout=10,
            )
            if response.status_code == 401:
                self.logger.error(
                    "PCO authentication failed (401). Check PCO_APP_ID and PCO_SECRET."
                )
                return False
            if response.status_code == 403:
                self.logger.error(
                    "PCO authorization failed (403). Token may lack Services access."
                )
                return False
            response.raise_for_status()
            return True
        except requests.exceptions.RequestException as e:
            self.logger.error(f"PCO connectivity check failed: {e}")
            return False

    def get_service_type_ids(self) -> list[str]:
        """Return service type IDs to monitor.

        If PCO_SERVICE_TYPE_ID is set, returns it directly (no API call).
        Otherwise, fetches all service types from the configured folder.
        """
        if PCO_SERVICE_TYPE_ID:
            return [PCO_SERVICE_TYPE_ID]

        if not PCO_FOLDER_ID:
            self.logger.error("Neither PCO_SERVICE_TYPE_ID nor PCO_FOLDER_ID is set")
            return []

        data = self._get(f"/folders/{PCO_FOLDER_ID}/service_types")
        if not data or "data" not in data:
            self.logger.error("Failed to fetch service types from folder")
            return []
        return [st["id"] for st in data["data"]]

    def get_future_plan_ids(self, service_type_id: str) -> list[tuple[str, str]]:
        """Fetch future plan IDs for a service type.

        Returns list of (service_type_id, plan_id) tuples.
        """
        data = self._get(
            f"/service_types/{service_type_id}/plans",
            params={"filter": "future", "order": "sort_date", "per_page": "3"}
        )
        if not data or "data" not in data:
            return []
        return [(service_type_id, plan["id"]) for plan in data["data"]]

    def poll_live(self, service_type_id: str, plan_id: str) -> dict | None:
        """Poll a plan's live endpoint for timer data.

        Returns {"end_time": datetime, "title": str, "live_start_at": datetime}
        if a real item is active, or None if the plan is not live / in pre-service state.
        """
        data = self._get(
            f"/service_types/{service_type_id}/plans/{plan_id}/live",
            params={"include": "current_item_time,items"}
        )
        if not data or "data" not in data:
            return None

        # Step 1: Check if current_item_time relationship points to something
        relationships = data["data"].get("relationships", {})
        cit_ref = relationships.get("current_item_time", {}).get("data")
        if cit_ref is None:
            return None  # not live

        # Step 2: Index included resources by (type, id)
        included = data.get("included", [])
        by_type: dict[str, dict[str, dict]] = {}
        for inc in included:
            by_type.setdefault(inc["type"], {})[inc["id"]] = inc

        # Step 3: Get the active ItemTime
        item_times = by_type.get("ItemTime", {})
        cit = item_times.get(cit_ref["id"])
        if cit is None:
            return None

        # Step 4: Check if the ItemTime points to a real Item (not pre-service)
        item_ref = cit.get("relationships", {}).get("item", {}).get("data")
        if item_ref is None:
            return None  # pre-service countdown, no item active

        # Step 5: Get the matching Item
        items = by_type.get("Item", {})
        current_item = items.get(item_ref["id"])
        if current_item is None:
            return None

        # Step 6: Extract fields
        live_start_at_str = cit.get("attributes", {}).get("live_start_at")
        if not live_start_at_str:
            return None

        live_start_at = datetime.fromisoformat(
            live_start_at_str.replace("Z", "+00:00")
        )
        item_length = current_item["attributes"].get("length", 0)
        item_title = current_item["attributes"].get("title", "")

        # Step 7: Compute end_time
        end_time = live_start_at + timedelta(seconds=item_length)

        return {"end_time": end_time, "title": item_title, "live_start_at": live_start_at}


class ProPresenterClient:
    """ProPresenter Timer API client."""

    def __init__(self, host: str, port: int, timer_name: str, logger: logging.Logger):
        self.base_url = f"http://{host}:{port}"
        self.timer_name = timer_name
        self.logger = logger
        self.session = requests.Session()
        self._available = False
        self._timer_exists = False

    def _request(self, method: str, path: str, json_body: dict = None) -> requests.Response | None:
        """Low-level HTTP call to ProPresenter API."""
        url = f"{self.base_url}{path}"
        try:
            response = self.session.request(method, url, json=json_body, timeout=5)
            if not self._available:
                self.logger.info("ProPresenter connected")
                self._available = True
            return response
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            if self._available:
                self.logger.warning("ProPresenter unreachable")
                self._available = False
                self._timer_exists = False
            return None

    def ensure_timer(self) -> bool:
        """Ensure our named timer exists in ProPresenter. Returns True on success."""
        resp = self._request("GET", "/v1/timers")
        if resp is None:
            return False

        try:
            timers = resp.json()
        except (ValueError, AttributeError):
            return False

        if not isinstance(timers, list):
            self.logger.error("Unexpected timers response format")
            return False

        for timer in timers:
            uid = timer.get("id", {})
            if uid.get("name") == self.timer_name:
                self._timer_exists = True
                self.logger.debug(f"Timer '{self.timer_name}' already exists")
                return True

        # Timer not found — create it
        resp = self._request("POST", "/v1/timers", {
            "id": {"name": self.timer_name, "uuid": ""},
            "allows_overrun": True,
            "countdown": {"duration": 0},
        })
        if resp is not None and resp.status_code in (200, 201, 204):
            self._timer_exists = True
            self.logger.info(f"Created timer '{self.timer_name}'")
            return True

        self.logger.error(f"Failed to create timer: {resp.status_code if resp else 'no response'}")
        return False

    def start_countdown(self, duration_seconds: int) -> bool:
        """Set duration and start the countdown timer. Returns True on success."""
        encoded_name = quote(self.timer_name)
        resp = self._request("PUT", f"/v1/timer/{encoded_name}/start", {
            "allows_overrun": True,
            "countdown": {"duration": duration_seconds},
        })
        if resp is not None and resp.status_code in (200, 204):
            return True

        # 404 might mean timer was deleted — retry after ensure_timer
        if resp is not None and resp.status_code == 404 and self._timer_exists:
            self.logger.warning("Timer not found (deleted?), recreating...")
            self._timer_exists = False
            if self.ensure_timer():
                resp = self._request("PUT", f"/v1/timer/{encoded_name}/start", {
                    "allows_overrun": True,
                    "countdown": {"duration": duration_seconds},
                })
                if resp is not None and resp.status_code in (200, 204):
                    return True

        return False

    def stop_timer(self) -> bool:
        """Stop the timer."""
        encoded_name = quote(self.timer_name)
        resp = self._request("GET", f"/v1/timer/{encoded_name}/stop")
        return resp is not None and resp.status_code in (200, 204)


def _scan_all_candidates(client, candidate_plans, logger):
    """Poll /live for all candidates, return the one with most recent live_start_at."""
    best_result = None
    best_key = None
    best_live_start = datetime.min.replace(tzinfo=timezone.utc)

    for st_id, plan_id in candidate_plans:
        result = client.poll_live(st_id, plan_id)
        if result and result["live_start_at"] > best_live_start:
            best_live_start = result["live_start_at"]
            best_result = result
            best_key = (st_id, plan_id)

    return best_result, best_key


def main():
    """Main loop with IDLE/SCANNING/TRACKING state machine."""
    logger = setup_logging()
    logger.info("Started")

    # Validate required configuration
    if not PCO_APP_ID or not PCO_SECRET:
        logger.error(
            "PCO_APP_ID and PCO_SECRET are required. "
            "Set them in .env or as environment variables. See .env.example."
        )
        sys.exit(1)

    if not PCO_SERVICE_TYPE_ID and not PCO_FOLDER_ID:
        logger.error(
            "Either PCO_SERVICE_TYPE_ID or PCO_FOLDER_ID is required. "
            "Set one in .env or as an environment variable. See .env.example."
        )
        sys.exit(1)

    if PCO_SERVICE_TYPE_ID:
        logger.info(f"Mode: single service type (PCO_SERVICE_TYPE_ID={PCO_SERVICE_TYPE_ID})")
    else:
        logger.info(f"Mode: folder discovery (PCO_FOLDER_ID={PCO_FOLDER_ID})")

    client = PCOClient(PCO_APP_ID, PCO_SECRET, logger)
    pro7 = ProPresenterClient(PRO7_HOST, PRO7_PORT, PRO7_TIMER_NAME, logger)

    # SIGTERM handler for clean shutdown via service managers (launchd, systemd)
    def handle_sigterm(signum, frame):
        logger.info("Stopped by SIGTERM")
        pro7.stop_timer()
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_sigterm)

    # --- Startup validation ---
    if client.verify_credentials():
        logger.info("PCO credentials verified")
    else:
        logger.warning("PCO credential check failed — will retry on rescan")

    # --- Startup: discover service types and future plans ---
    logger.info("Scanning for service types and plans...")
    service_type_ids = client.get_service_type_ids()
    if service_type_ids:
        logger.info(f"Found {len(service_type_ids)} service types")
    else:
        logger.error("No service types found — will retry on rescan")

    candidate_plans: list[tuple[str, str]] = []
    for st_id in service_type_ids:
        candidate_plans.extend(client.get_future_plan_ids(st_id))
    if candidate_plans:
        logger.info(f"Found {len(candidate_plans)} candidate plans to monitor")
    else:
        logger.info("No future plans found — will retry on rescan")

    # ProPresenter startup — ensure timer exists and is stopped
    if pro7.ensure_timer():
        pro7.stop_timer()
    else:
        logger.warning("ProPresenter unreachable at startup — will retry")

    # Cached state
    cached_end_time: datetime | None = None
    cached_item_title: str = ""
    last_pco_fetch: float = 0
    last_rescan: float = time.time()
    last_full_scan: float = 0
    last_pro7_reconnect: float = 0
    timer_running: bool = False

    # State machine
    # "idle" = no /live calls, rescan candidates periodically
    # "scanning" = check all candidates for live (brief transition)
    # "tracking" = poll only one tracked plan
    state: str = "idle"
    tracked_key: tuple[str, str] | None = None  # (st_id, plan_id)
    tracked_live_start_at: datetime | None = None

    while True:
        try:
            now = time.time()

            # ── IDLE: rescan candidates periodically ──
            if state == "idle":
                # Stop timer if it was left running
                if timer_running:
                    pro7.stop_timer()
                    timer_running = False

                # Retry ProPresenter connection if unreachable
                if not pro7._available and now - last_pro7_reconnect >= PRO7_RECONNECT_INTERVAL:
                    last_pro7_reconnect = now
                    pro7.ensure_timer()

                if now - last_rescan >= RESCAN_INTERVAL:
                    last_rescan = now
                    logger.info("Rescanning for plans...")
                    service_type_ids = client.get_service_type_ids()
                    candidate_plans = []
                    for st_id in service_type_ids:
                        candidate_plans.extend(client.get_future_plan_ids(st_id))
                    if candidate_plans:
                        logger.info(f"Rescan found {len(candidate_plans)} candidate plans")
                        logger.debug("STATE: idle → scanning")
                        state = "scanning"

            # ── SCANNING: check all candidates, pick most recent live_start_at ──
            if state == "scanning" and now - last_pco_fetch >= PCO_FETCH_INTERVAL:
                last_pco_fetch = now

                if candidate_plans:
                    best_result, best_key = _scan_all_candidates(client, candidate_plans, logger)

                    if best_result:
                        tracked_key = best_key
                        tracked_live_start_at = best_result["live_start_at"]
                        cached_end_time = best_result["end_time"]
                        last_full_scan = now
                        last_rescan = now

                        if best_result["title"] != cached_item_title:
                            end_local = best_result["end_time"].astimezone().strftime("%H:%M:%S")
                            logger.info(f"TRACKING {tracked_key}: {best_result['title']} (ends {end_local})")
                            cached_item_title = best_result["title"]

                            # Start the ProPresenter timer
                            remaining = int((cached_end_time - datetime.now(timezone.utc)).total_seconds())
                            if remaining > 0:
                                timer_running = pro7.start_countdown(remaining)
                                if not timer_running and not pro7._available:
                                    if now - last_pro7_reconnect >= PRO7_RECONNECT_INTERVAL:
                                        last_pro7_reconnect = now
                                        pro7.ensure_timer()

                        logger.debug("STATE: scanning → tracking")
                        state = "tracking"
                    else:
                        # Nothing live → back to idle
                        if cached_end_time is not None:
                            logger.info("No live service found")
                            pro7.stop_timer()
                            timer_running = False
                        cached_end_time = None
                        cached_item_title = ""
                        tracked_key = None
                        tracked_live_start_at = None
                        logger.debug("STATE: scanning → idle")
                        state = "idle"

            # ── TRACKING: poll only the tracked plan ──
            if state == "tracking" and now - last_pco_fetch >= PCO_FETCH_INTERVAL:
                last_pco_fetch = now

                st_id, plan_id = tracked_key
                result = client.poll_live(st_id, plan_id)

                if result:
                    last_rescan = now  # reset rescan timer while live
                    cached_end_time = result["end_time"]
                    tracked_live_start_at = result["live_start_at"]

                    if result["title"] != cached_item_title:
                        end_local = result["end_time"].astimezone().strftime("%H:%M:%S")
                        logger.info(f"Current item: {result['title']} (ends {end_local})")
                        cached_item_title = result["title"]

                        # Item changed — restart timer with new duration
                        remaining = int((cached_end_time - datetime.now(timezone.utc)).total_seconds())
                        if remaining > 0:
                            timer_running = pro7.start_countdown(remaining)
                            if not timer_running and not pro7._available:
                                if now - last_pro7_reconnect >= PRO7_RECONNECT_INTERVAL:
                                    last_pro7_reconnect = now
                                    pro7.ensure_timer()

                    # Periodic full scan to catch abandoned-session takeover
                    if now - last_full_scan >= TRACKING_FULL_SCAN_INTERVAL:
                        last_full_scan = now
                        better_result, better_key = _scan_all_candidates(client, candidate_plans, logger)
                        if (better_result and better_key != tracked_key
                                and better_result["live_start_at"] > tracked_live_start_at):
                            tracked_key = better_key
                            tracked_live_start_at = better_result["live_start_at"]
                            cached_end_time = better_result["end_time"]
                            cached_item_title = better_result["title"]
                            logger.info(f"Switched to newer live plan: {tracked_key}")

                            # Restart timer for new plan
                            remaining = int((cached_end_time - datetime.now(timezone.utc)).total_seconds())
                            if remaining > 0:
                                timer_running = pro7.start_countdown(remaining)
                                if not timer_running and not pro7._available:
                                    if now - last_pro7_reconnect >= PRO7_RECONNECT_INTERVAL:
                                        last_pro7_reconnect = now
                                        pro7.ensure_timer()
                else:
                    # Tracked plan no longer live → scan all to see if another started
                    logger.info(f"Tracked plan {tracked_key} no longer live")
                    pro7.stop_timer()
                    timer_running = False
                    logger.debug("STATE: tracking → scanning")
                    state = "scanning"
                    tracked_key = None
                    tracked_live_start_at = None
                    cached_end_time = None
                    cached_item_title = ""

            # Sleep briefly to prevent CPU spinning
            time.sleep(0.1)

        except KeyboardInterrupt:
            logger.info("Stopped by user")
            pro7.stop_timer()
            break
        except Exception as e:
            logger.error(f"Unexpected error: {e}")
            time.sleep(1)  # Prevent rapid error loops


if __name__ == "__main__":
    main()
