#!/usr/bin/env python3
"""
Google Flights price alert — MIA → GIG (Rio de Janeiro)
Monitors Tuesday & Wednesday departures during quiet season (May–Sep)
Sends email when round-trip nonstop price drops below $750/ticket.

Requirements:
    pip install -r requirements.txt

Setup:
    cp .env.example .env
    # Fill in your Amadeus API keys and Gmail credentials in .env
"""

import os
import smtplib
import logging
import schedule
import time
from datetime import date, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from amadeus import Client, ResponseError
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("flight_alert.log"),
    ],
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config (all sourced from .env)
# ---------------------------------------------------------------------------
AMADEUS_CLIENT_ID     = os.environ["AMADEUS_CLIENT_ID"]
AMADEUS_CLIENT_SECRET = os.environ["AMADEUS_CLIENT_SECRET"]
AMADEUS_HOSTNAME      = os.getenv("AMADEUS_HOSTNAME", "production")  # or "test"

SMTP_HOST      = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT      = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER      = os.environ["SMTP_USER"]       # your Gmail address
SMTP_PASSWORD  = os.environ["SMTP_PASSWORD"]   # Gmail app password
ALERT_TO_EMAIL = os.environ["ALERT_TO_EMAIL"]  # where to send alerts

ORIGIN      = "MIA"
DESTINATION = "GIG"
ADULTS      = 2
MAX_PRICE   = 750   # per ticket (USD)
TRIP_LENGTH = 7     # return trip duration in days

# Quiet season: May 1 – Sep 30
QUIET_START_MONTH = 5
QUIET_END_MONTH   = 9

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def quiet_season_tuesdays_wednesdays(year: int) -> list[date]:
    """Return all Tuesdays (1) and Wednesdays (2) in quiet season for `year`."""
    days = []
    start = date(year, QUIET_START_MONTH, 1)
    end   = date(year, QUIET_END_MONTH, 30)
    current = start
    while current <= end:
        if current.weekday() in (1, 2):  # Tuesday=1, Wednesday=2
            days.append(current)
        current += timedelta(days=1)
    return days


def search_flights(client: Client, departure: date) -> list[dict]:
    """Query Amadeus for nonstop round-trip offers on a given departure date."""
    return_date = departure + timedelta(days=TRIP_LENGTH)
    try:
        response = client.shopping.flight_offers_search.get(
            originLocationCode=ORIGIN,
            destinationLocationCode=DESTINATION,
            departureDate=departure.isoformat(),
            returnDate=return_date.isoformat(),
            adults=ADULTS,
            nonStop=True,
            currencyCode="USD",
            max=5,
        )
        return response.data or []
    except ResponseError as e:
        log.warning("Amadeus error for %s: %s", departure, e)
        return []


def parse_price(offer: dict) -> float:
    """Extract total price from a flight offer."""
    try:
        return float(offer["price"]["grandTotal"])
    except (KeyError, ValueError):
        return float("inf")


def format_itinerary(offer: dict) -> str:
    """Build a human-readable summary of an offer."""
    lines = []
    for i, itin in enumerate(offer.get("itineraries", []), 1):
        label = "Outbound" if i == 1 else "Return"
        segs  = itin.get("segments", [])
        dep   = segs[0]["departure"]["at"] if segs else "?"
        arr   = segs[-1]["arrival"]["at"] if segs else "?"
        lines.append(f"  {label}: {dep} → {arr} ({len(segs)} segment(s))")
    total = parse_price(offer)
    per   = total / ADULTS
    lines.append(f"  Total: ${total:.2f}  (${per:.2f}/person)")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------

def send_email(subject: str, body: str) -> None:
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = SMTP_USER
    msg["To"]      = ALERT_TO_EMAIL
    msg.attach(MIMEText(body, "plain"))
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
            server.ehlo()
            server.starttls()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.sendmail(SMTP_USER, ALERT_TO_EMAIL, msg.as_string())
        log.info("Alert email sent to %s", ALERT_TO_EMAIL)
    except Exception as e:
        log.error("Failed to send email: %s", e)


# ---------------------------------------------------------------------------
# Main check
# ---------------------------------------------------------------------------

def run_check() -> None:
    log.info("Starting flight check: %s → %s, ≤$%d/ticket", ORIGIN, DESTINATION, MAX_PRICE)
    client = Client(
        client_id=AMADEUS_CLIENT_ID,
        client_secret=AMADEUS_CLIENT_SECRET,
        hostname=AMADEUS_HOSTNAME,
    )

    today = date.today()
    # Check current year and next year so alerts fire even late in the season
    candidates = (
        quiet_season_tuesdays_wednesdays(today.year) +
        quiet_season_tuesdays_wednesdays(today.year + 1)
    )
    # Only future dates
    candidates = [d for d in candidates if d > today]

    deals: list[tuple[date, dict]] = []
    for dep_date in candidates:
        offers = search_flights(client, dep_date)
        for offer in offers:
            price_per_person = parse_price(offer) / ADULTS
            if price_per_person < MAX_PRICE:
                log.info("Deal found: %s @ $%.2f/person", dep_date, price_per_person)
                deals.append((dep_date, offer))

    if deals:
        lines = [
            f"Flight deal alert: {ORIGIN} → {DESTINATION} nonstop",
            f"Under ${MAX_PRICE}/ticket | Tue/Wed quiet-season departures",
            "=" * 60,
        ]
        for dep_date, offer in deals:
            lines.append(f"\nDeparture: {dep_date.strftime('%A, %B %d %Y')}")
            lines.append(format_itinerary(offer))
        body = "\n".join(lines)
        send_email(
            subject=f"[Flight Alert] {ORIGIN}→{DESTINATION} deal under ${MAX_PRICE}/person!",
            body=body,
        )
    else:
        log.info("No deals found this run.")


# ---------------------------------------------------------------------------
# Scheduler — runs every day at 07:00 local time
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    log.info("Scheduler started. Checking daily at 07:00 and immediately on launch.")
    run_check()  # run once immediately on start
    schedule.every().day.at("07:00").do(run_check)
    while True:
        schedule.run_pending()
        time.sleep(60)
