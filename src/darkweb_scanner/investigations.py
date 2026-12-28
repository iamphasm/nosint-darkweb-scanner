"""
Investigations module — ad hoc targeted lookups.
Checks email addresses against XposedOrNot, searches existing dark web hits,
and stores findings as named investigations.

XposedOrNot (https://xposedornot.com) is a free, keyless breach-lookup API.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Optional

import aiohttp

logger = logging.getLogger(__name__)

# XposedOrNot breach-analytics endpoint — public, no API key required.
XON_API_BASE = "https://api.xposedornot.com/v1"


@dataclass
class BreachResult:
    email: str
    breach_name: str
    breach_date: str
    description: str
    data_classes: list[str]
    is_verified: bool
    is_sensitive: bool


@dataclass
class InvestigationResult:
    target: str
    target_type: str  # email | name | keyword
    breaches: list[BreachResult] = field(default_factory=list)
    darkweb_hits: list[dict] = field(default_factory=list)
    error: Optional[str] = None


async def check_xposedornot(email: str) -> list[BreachResult]:
    """Check a single email against the XposedOrNot breach database.

    Uses the keyless /breach-analytics endpoint and maps its
    ExposedBreaches.breaches_details entries onto BreachResult.
    """
    url = f"{XON_API_BASE}/breach-analytics"
    headers = {
        "User-Agent": "NOsint-ThreatIntel/1.0",
        "Accept": "application/json",
    }

    async with aiohttp.ClientSession() as client:
        try:
            async with client.get(
                url,
                params={"email": email},
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status == 404:
                    return []  # No breaches found — good news
                if resp.status == 429:
                    raise ValueError("XposedOrNot rate limit hit — wait a minute and retry")
                if resp.status != 200:
                    raise ValueError(f"XposedOrNot API error: HTTP {resp.status}")
                # The API sometimes serves JSON with a non-standard content-type.
                data = await resp.json(content_type=None)
        except aiohttp.ClientError as e:
            raise ValueError(f"Network error contacting XposedOrNot: {e}")

    # Clean/not-found responses: {"Error": "Not found"} or ExposedBreaches null.
    if not isinstance(data, dict) or data.get("Error") or data.get("detail"):
        return []
    exposed = data.get("ExposedBreaches")
    if not isinstance(exposed, dict):
        return []

    results = []
    for b in exposed.get("breaches_details") or []:
        xposed_data = b.get("xposed_data") or ""
        data_classes = [p.strip() for p in xposed_data.split(";") if p.strip()]
        results.append(BreachResult(
            email=email,
            breach_name=b.get("breach", "Unknown"),
            breach_date=str(b.get("xposed_date") or "Unknown"),
            description=b.get("details", "") or "",
            data_classes=data_classes,
            is_verified=str(b.get("verified", "")).strip().lower() == "yes",
            is_sensitive=False,  # XposedOrNot exposes no per-breach sensitive flag
        ))
    return results


async def run_investigation(
    name: str,
    targets: list[dict],  # [{"value": "...", "type": "email|name|keyword"}]
    storage,
    api_key: str = "",  # unused — XposedOrNot is keyless; kept for call compatibility
) -> int:
    """
    Run a full investigation:
    1. For each email target: check XposedOrNot
    2. For all targets: search existing dark web hits
    3. Save everything to DB, return investigation_id
    """
    inv_id = storage.create_investigation(name=name, targets=targets)

    for target in targets:
        value = target["value"].strip()
        ttype = target["type"]
        breaches = []
        error = None

        # ── XposedOrNot breach check (no API key required) ──
        if ttype == "email":
            try:
                await asyncio.sleep(0.5)  # be polite to the free API
                breaches = await check_xposedornot(value)
                logger.info(f"XposedOrNot: {value} — {len(breaches)} breach(es)")
            except ValueError as e:
                error = str(e)
                logger.warning(f"XposedOrNot check failed for {value}: {e}")

        # ── Dark web DB search ──
        darkweb_hits = storage.search_hits(value)
        logger.info(f"Dark web search '{value}': {len(darkweb_hits)} hit(s)")

        # ── Save target results ──
        storage.save_investigation_target(
            investigation_id=inv_id,
            value=value,
            target_type=ttype,
            breaches=[{
                "breach_name": b.breach_name,
                "breach_date": b.breach_date,
                "description": b.description,
                "data_classes": b.data_classes,
                "is_verified": b.is_verified,
                "is_sensitive": b.is_sensitive,
            } for b in breaches],
            darkweb_hits=darkweb_hits,
            error=error,
        )

    storage.complete_investigation(inv_id)
    return inv_id
