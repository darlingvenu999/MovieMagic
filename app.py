"""
Movie Magic - Cloud-Based Movie Ticket Booking Web Application
==============================================================
Backend built with Python Flask & Boto3 for AWS deployment:
  - Amazon DynamoDB: Stores users, movies (with showtime seat maps), and bookings
  - Amazon SNS: Sends booking & cancellation confirmation emails
  - AWS IAM Role: Used automatically via Boto3 credential chain on Amazon EC2
  - Amazon EC2 + Gunicorn + Nginx: Production deployment ready

Set LOCAL_DEMO_MODE=true in your environment to test locally without AWS credentials.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from functools import wraps
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

# ---------------------------------------------------------------------------
# Application Configuration
# ---------------------------------------------------------------------------
app = Flask(__name__)
app.secret_key = os.environ.get(
    "FLASK_SECRET_KEY", "movie-magic-ultra-secret-key-change-in-prod"
)
# Support reverse proxy headers when running behind Nginx + Gunicorn on EC2
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("movie_magic")

AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
USERS_TABLE_NAME = os.environ.get("DYNAMODB_USERS_TABLE", "MovieMagic_Users")
MOVIES_TABLE_NAME = os.environ.get("DYNAMODB_MOVIES_TABLE", "MovieMagic_Movies")
BOOKINGS_TABLE_NAME = os.environ.get("DYNAMODB_BOOKINGS_TABLE", "MovieMagic_Bookings")
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "").strip()
LOCAL_DEMO_MODE = os.environ.get("LOCAL_DEMO_MODE", "false").lower() == "true"

# Auditorium Seat Layout Constants (Rows A-H, Seats 1-10)
SEAT_ROWS = ["A", "B", "C", "D", "E", "F", "G", "H"]
SEATS_PER_ROW = 10
VIP_ROWS = {"G", "H"}
VIP_SURCHARGE = 6.00

# ---------------------------------------------------------------------------
# Seed Movie Catalog (Rich multi-location, multi-genre catalog)
# ---------------------------------------------------------------------------
SEED_MOVIES: list[dict[str, Any]] = [
    {
        "movie_id": "mov-001",
        "title": "Aetherion: Beyond the Horizon",
        "genre": "Sci-Fi",
        "location": "New York",
        "theater_name": "Imperial IMAX 3D - Manhattan",
        "showtimes": ["11:30 AM", "03:15 PM", "07:00 PM", "10:15 PM"],
        "price": 16.50,
        "duration": "2h 28m",
        "rating": "PG-13",
        "language": "English",
        "year": "2026",
        "imdb_score": "9.1",
        "poster_theme": "cosmic-gold",
        "tagline": "When gravity bends, only memory survives.",
        "description": (
            "An interstellar cartographer discovers a folded temporal rift beyond "
            "Neptune, forcing a fractured crew to choose between returning home or "
            "rewriting the dawn of human civilization."
        ),
        "booked_seats_by_showtime": {
            "11:30 AM": ["D5", "D6"],
            "03:15 PM": ["C4", "C5", "E5", "E6"],
            "07:00 PM": ["D4", "D5", "D6", "E4", "E5", "G5", "G6"],
            "10:15 PM": ["F5", "F6"],
        },
    },
    {
        "movie_id": "mov-002",
        "title": "Velvet Syndicate",
        "genre": "Thriller",
        "location": "Los Angeles",
        "theater_name": "Sunset Grand Dolby Theater",
        "showtimes": ["12:00 PM", "04:00 PM", "07:45 PM", "10:45 PM"],
        "price": 15.00,
        "duration": "2h 12m",
        "rating": "R",
        "language": "English",
        "year": "2026",
        "imdb_score": "8.7",
        "poster_theme": "crimson-noir",
        "tagline": "Every alibi has a price tag.",
        "description": (
            "Inside a neon-lit 1990s jazz lounge beneath downtown LA, a forensic "
            "acoustic engineer decodes a hidden vinyl recording that implicates the "
            "city's most untouchable syndicate."
        ),
        "booked_seats_by_showtime": {
            "12:00 PM": ["C5", "C6"],
            "04:00 PM": ["D3", "D4"],
            "07:45 PM": ["E5", "E6", "F4", "F5", "G4", "G5"],
            "10:45 PM": ["D5"],
        },
    },
    {
        "movie_id": "mov-003",
        "title": "Chronicles of Kaelen",
        "genre": "Fantasy",
        "location": "Chicago",
        "theater_name": "Starlight Palace 4DX",
        "showtimes": ["10:45 AM", "02:30 PM", "06:30 PM", "09:45 PM"],
        "price": 17.00,
        "duration": "2h 36m",
        "rating": "PG-13",
        "language": "English",
        "year": "2026",
        "imdb_score": "8.9",
        "poster_theme": "emerald-arcane",
        "tagline": "The crown sleeps beneath the glass sea.",
        "description": (
            "A runaway clockmaker's apprentice awakens an ancient sky-leviathan "
            "and must unite rival floating citadels before the eternal eclipse "
            "freezes the heavens."
        ),
        "booked_seats_by_showtime": {
            "10:45 AM": ["B5", "B6"],
            "02:30 PM": ["D5", "D6", "D7"],
            "06:30 PM": ["E4", "E5", "E6", "H5", "H6"],
            "09:45 PM": ["C5", "C6"],
        },
    },
    {
        "movie_id": "mov-004",
        "title": "Apex Velocity: Zero Drag",
        "genre": "Action",
        "location": "New York",
        "theater_name": "Midtown Laser ScreenX",
        "showtimes": ["01:00 PM", "04:30 PM", "08:00 PM", "11:00 PM"],
        "price": 16.00,
        "duration": "2h 05m",
        "rating": "PG-13",
        "language": "English",
        "year": "2026",
        "imdb_score": "8.5",
        "poster_theme": "sapphire-hyper",
        "tagline": "320 miles per hour. Zero margin for error.",
        "description": (
            "Disgraced prototype driver Maya Vance returns for a nocturnal street "
            "circuit through Tokyo and Monaco to stop a rogue autonomous racing "
            "conglomerate."
        ),
        "booked_seats_by_showtime": {
            "01:00 PM": ["E5", "E6"],
            "04:30 PM": ["D4", "D5"],
            "08:00 PM": ["C4", "C5", "D5", "D6", "G6", "G7"],
            "11:00 PM": ["F5"],
        },
    },
    {
        "movie_id": "mov-005",
        "title": "Lumina & The Paper Moon",
        "genre": "Animation",
        "location": "San Francisco",
        "theater_name": "Bayview Lumiere Cinema",
        "showtimes": ["10:30 AM", "01:45 PM", "05:00 PM", "07:30 PM"],
        "price": 13.50,
        "duration": "1h 48m",
        "rating": "PG",
        "language": "English",
        "year": "2026",
        "imdb_score": "9.0",
        "poster_theme": "violet-dream",
        "tagline": "Fold a wish, fly across the stars.",
        "description": (
            "In a coastal town where origami lanterns carry memories into the "
            "sky, a curious ten-year-old builds a paper airship to rescue the "
            "vanished moonkeeper."
        ),
        "booked_seats_by_showtime": {
            "10:30 AM": ["C5", "C6", "C7"],
            "01:45 PM": ["D4", "D5", "D6"],
            "05:00 PM": ["E4", "E5", "E6", "E7"],
            "07:30 PM": ["F5", "F6"],
        },
    },
    {
        "movie_id": "mov-006",
        "title": "The Last Symphony of Vienna",
        "genre": "Drama",
        "location": "Austin",
        "theater_name": "Paramount Velvet Hall",
        "showtimes": ["12:30 PM", "03:45 PM", "07:15 PM", "09:50 PM"],
        "price": 14.00,
        "duration": "2h 18m",
        "rating": "PG-13",
        "language": "English",
        "year": "2026",
        "imdb_score": "8.8",
        "poster_theme": "amber-classic",
        "tagline": "Silence speaks loudest before the final crescendo.",
        "description": (
            "As a historic European conservatory faces demolition, an estranged "
            "conductor and a prodigy cellist race to reconstruct a lost 18th-century "
            "manuscript."
        ),
        "booked_seats_by_showtime": {
            "12:30 PM": ["D5"],
            "03:45 PM": ["E5", "E6"],
            "07:15 PM": ["D4", "D5", "F5", "F6", "H4", "H5"],
            "09:50 PM": ["C5"],
        },
    },
    {
        "movie_id": "mov-007",
        "title": "Orbital Echoes",
        "genre": "Sci-Fi",
        "location": "Seattle",
        "theater_name": "Emerald Dome IMAX",
        "showtimes": ["11:00 AM", "02:45 PM", "06:45 PM", "10:00 PM"],
        "price": 16.50,
        "duration": "2h 20m",
        "rating": "PG-13",
        "language": "English",
        "year": "2026",
        "imdb_score": "8.6",
        "poster_theme": "cyan-nebula",
        "tagline": "Three minutes of radio delay. A lifetime of secrets.",
        "description": (
            "A lunar relay operator begins receiving encrypted distress signals "
            "from an orbital station that supposedly burned up in the atmosphere "
            "twelve years ago."
        ),
        "booked_seats_by_showtime": {
            "11:00 AM": ["D5", "D6"],
            "02:45 PM": ["E4", "E5"],
            "06:45 PM": ["D5", "D6", "E5", "E6", "G5"],
            "10:00 PM": ["F4", "F5"],
        },
    },
    {
        "movie_id": "mov-008",
        "title": "Shadow Protocol: Obsidian",
        "genre": "Action",
        "location": "Los Angeles",
        "theater_name": "Hollywood Premiere IMAX",
        "showtimes": ["01:15 PM", "04:45 PM", "08:15 PM", "11:15 PM"],
        "price": 17.50,
        "duration": "2h 16m",
        "rating": "R",
        "language": "English",
        "year": "2026",
        "imdb_score": "8.4",
        "poster_theme": "obsidian-gold",
        "tagline": "Trust is a weapon with no safety.",
        "description": (
            "When a satellite defense cipher is auctioned aboard a high-speed "
            "transcontinental train, two rival intelligence operatives are forced "
            "into an uneasy midnight alliance."
        ),
        "booked_seats_by_showtime": {
            "01:15 PM": ["C4", "C5"],
            "04:45 PM": ["D5", "D6"],
            "08:15 PM": ["D4", "D5", "E5", "E6", "H5", "H6"],
            "11:15 PM": ["G4", "G5"],
        },
    },
]

# ---------------------------------------------------------------------------
# DynamoDB Serialization Helpers (float <-> Decimal)
# ---------------------------------------------------------------------------
def to_dynamodb_data(value: Any) -> Any:
    """Recursively convert Python floats into Decimal for Boto3 DynamoDB writes."""
    if isinstance(value, float):
        return Decimal(str(round(value, 2)))
    if isinstance(value, dict):
        return {k: to_dynamodb_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_dynamodb_data(v) for v in value]
    return value


def from_dynamodb_data(value: Any) -> Any:
    """Recursively convert DynamoDB Decimals back into int/float for Jinja & JSON."""
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, dict):
        return {k: from_dynamodb_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_dynamodb_data(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Local Demo Fallback Store (only active when LOCAL_DEMO_MODE=true)
# ---------------------------------------------------------------------------
class LocalDemoStore:
    """In-memory datastore mimicking DynamoDB & SNS for offline local UI testing."""

    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.movies: dict[str, dict[str, Any]] = {
            m["movie_id"]: {**m, "booked_seats_by_showtime": {k: list(v) for k, v in m["booked_seats_by_showtime"].items()}}
            for m in SEED_MOVIES
        }
        self.bookings: dict[str, dict[str, Any]] = {}

    def get_user(self, email: str) -> dict[str, Any] | None:
        return self.users.get(email)

    def create_user(self, user_item: dict[str, Any]) -> bool:
        email = user_item["email"]
        if email in self.users:
            return False
        self.users[email] = user_item
        return True

    def list_movies(self) -> list[dict[str, Any]]:
        return list(self.movies.values())

    def get_movie(self, movie_id: str) -> dict[str, Any] | None:
        return self.movies.get(movie_id)

    def reserve_seats(self, movie_id: str, showtime: str, seats: list[str]) -> bool:
        movie = self.movies.get(movie_id)
        if not movie:
            return False
        seat_map = movie.setdefault("booked_seats_by_showtime", {})
        current = seat_map.setdefault(showtime, [])
        if any(s in current for s in seats):
            return False
        current.extend(seats)
        return True

    def release_seats(self, movie_id: str, showtime: str, seats: list[str]) -> None:
        movie = self.movies.get(movie_id)
        if not movie:
            return
        seat_map = movie.get("booked_seats_by_showtime", {})
        if showtime in seat_map:
            seat_map[showtime] = [s for s in seat_map[showtime] if s not in seats]

    def create_booking(self, booking_item: dict[str, Any]) -> None:
        self.bookings[booking_item["booking_id"]] = booking_item

    def get_booking(self, booking_id: str) -> dict[str, Any] | None:
        return self.bookings.get(booking_id)

    def list_user_bookings(self, email: str) -> list[dict[str, Any]]:
        items = [b for b in self.bookings.values() if b["user_email"] == email]
        return sorted(items, key=lambda x: x.get("booked_at", ""), reverse=True)

    def cancel_booking(self, booking_id: str) -> None:
        if booking_id in self.bookings:
            self.bookings[booking_id]["status"] = "CANCELLED"


demo_store = LocalDemoStore()

# ---------------------------------------------------------------------------
# AWS Boto3 Clients & Data Access Layer
# ---------------------------------------------------------------------------
if not LOCAL_DEMO_MODE:
    dynamodb = boto3.resource("dynamodb", region_name=AWS_REGION)
    users_table = dynamodb.Table(USERS_TABLE_NAME)
    movies_table = dynamodb.Table(MOVIES_TABLE_NAME)
    bookings_table = dynamodb.Table(BOOKINGS_TABLE_NAME)
    sns_client = boto3.client("sns", region_name=AWS_REGION)
else:
    dynamodb = None
    users_table = None
    movies_table = None
    bookings_table = None
    sns_client = None

_movies_seeded_flag = False


def ensure_movies_seeded() -> None:
    """Seed MovieMagic_Movies in DynamoDB automatically if the table is empty."""
    global _movies_seeded_flag
    if LOCAL_DEMO_MODE or _movies_seeded_flag:
        return
    try:
        resp = movies_table.scan(Limit=1)
        if resp.get("Count", 0) == 0:
            logger.info("Seeding %s with %d initial movies...", MOVIES_TABLE_NAME, len(SEED_MOVIES))
            with movies_table.batch_writer() as batch:
                for movie in SEED_MOVIES:
                    batch.put_item(Item=to_dynamodb_data(movie))
        _movies_seeded_flag = True
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.warning("Could not verify/seed %s: %s", MOVIES_TABLE_NAME, exc)


def db_get_user(email: str) -> dict[str, Any] | None:
    if LOCAL_DEMO_MODE:
        return demo_store.get_user(email)
    resp = users_table.get_item(Key={"email": email})
    item = resp.get("Item")
    return from_dynamodb_data(item) if item else None


def db_create_user(user_item: dict[str, Any]) -> bool:
    if LOCAL_DEMO_MODE:
        return demo_store.create_user(user_item)
    try:
        users_table.put_item(
            Item=to_dynamodb_data(user_item),
            ConditionExpression="attribute_not_exists(email)",
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def db_list_movies() -> list[dict[str, Any]]:
    if LOCAL_DEMO_MODE:
        return demo_store.list_movies()
    ensure_movies_seeded()
    items: list[dict[str, Any]] = []
    resp = movies_table.scan()
    items.extend(resp.get("Items", []))
    while "LastEvaluatedKey" in resp:
        resp = movies_table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
        items.extend(resp.get("Items", []))
    return [from_dynamodb_data(item) for item in items]


def db_get_movie(movie_id: str) -> dict[str, Any] | None:
    if LOCAL_DEMO_MODE:
        return demo_store.get_movie(movie_id)
    ensure_movies_seeded()
    resp = movies_table.get_item(Key={"movie_id": movie_id})
    item = resp.get("Item")
    return from_dynamodb_data(item) if item else None


def db_reserve_seats(movie_id: str, showtime: str, selected_seats: list[str]) -> bool:
    """
    Atomically reserve seats for a showtime in DynamoDB using ConditionExpression
    so two users cannot double-book the same seat concurrently.
    """
    if LOCAL_DEMO_MODE:
        return demo_store.reserve_seats(movie_id, showtime, selected_seats)

    movie = db_get_movie(movie_id)
    if not movie:
        return False

    seat_map = movie.get("booked_seats_by_showtime", {})
    existing_seats = list(seat_map.get(showtime, []))
    if any(seat in existing_seats for seat in selected_seats):
        return False

    updated_seats = existing_seats + selected_seats
    condition_parts = ["attribute_not_exists(booked_seats_by_showtime.#st)"]
    no_overlap_checks = []
    expr_attr_values: dict[str, Any] = {":updated": updated_seats}

    for idx, seat in enumerate(selected_seats):
        placeholder = f":s{idx}"
        expr_attr_values[placeholder] = seat
        no_overlap_checks.append(f"NOT contains(booked_seats_by_showtime.#st, {placeholder})")

    condition_expression = (
        f"({condition_parts[0]}) OR ({' AND '.join(no_overlap_checks)})"
    )

    try:
        movies_table.update_item(
            Key={"movie_id": movie_id},
            UpdateExpression="SET booked_seats_by_showtime.#st = :updated",
            ConditionExpression=condition_expression,
            ExpressionAttributeNames={"#st": showtime},
            ExpressionAttributeValues=expr_attr_values,
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def db_release_seats(movie_id: str, showtime: str, seats_to_release: list[str]) -> None:
    if LOCAL_DEMO_MODE:
        demo_store.release_seats(movie_id, showtime, seats_to_release)
        return
    movie = db_get_movie(movie_id)
    if not movie:
        return
    seat_map = movie.get("booked_seats_by_showtime", {})
    current = list(seat_map.get(showtime, []))
    updated = [s for s in current if s not in seats_to_release]
    movies_table.update_item(
        Key={"movie_id": movie_id},
        UpdateExpression="SET booked_seats_by_showtime.#st = :updated",
        ExpressionAttributeNames={"#st": showtime},
        ExpressionAttributeValues={":updated": updated},
    )


def db_create_booking(booking_item: dict[str, Any]) -> None:
    if LOCAL_DEMO_MODE:
        demo_store.create_booking(booking_item)
        return
    bookings_table.put_item(Item=to_dynamodb_data(booking_item))


def db_get_booking(booking_id: str) -> dict[str, Any] | None:
    if LOCAL_DEMO_MODE:
        return demo_store.get_booking(booking_id)
    resp = bookings_table.get_item(Key={"booking_id": booking_id})
    item = resp.get("Item")
    return from_dynamodb_data(item) if item else None


def db_list_user_bookings(email: str) -> list[dict[str, Any]]:
    if LOCAL_DEMO_MODE:
        return demo_store.list_user_bookings(email)

    # Prefer GSI 'UserEmailIndex' if configured; fall back seamlessly to scan filter
    items: list[dict[str, Any]] = []
    try:
        resp = bookings_table.query(
            IndexName="UserEmailIndex",
            KeyConditionExpression=Key("user_email").eq(email),
            ScanIndexForward=False,
        )
        items = resp.get("Items", [])
    except ClientError:
        resp = bookings_table.scan(FilterExpression=Attr("user_email").eq(email))
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = bookings_table.scan(
                FilterExpression=Attr("user_email").eq(email),
                ExclusiveStartKey=resp["LastEvaluatedKey"],
            )
            items.extend(resp.get("Items", []))

    parsed = [from_dynamodb_data(item) for item in items]
    return sorted(parsed, key=lambda x: x.get("booked_at", ""), reverse=True)


def db_cancel_booking(booking_id: str) -> None:
    if LOCAL_DEMO_MODE:
        demo_store.cancel_booking(booking_id)
        return
    bookings_table.update_item(
        Key={"booking_id": booking_id},
        UpdateExpression="SET #status = :cancelled",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={":cancelled": "CANCELLED"},
    )


# ---------------------------------------------------------------------------
# Amazon SNS Notification Helpers
# ---------------------------------------------------------------------------
def sns_subscribe_user_email(email: str) -> bool:
    """Subscribe a newly registered user's email to the Movie Magic SNS Topic."""
    if LOCAL_DEMO_MODE:
        logger.info("[LOCAL DEMO SNS] Simulated email subscription for %s", email)
        return True
    if not SNS_TOPIC_ARN:
        logger.info("SNS_TOPIC_ARN not set; skipping SNS subscription for %s", email)
        return False
    try:
        sns_client.subscribe(
            TopicArn=SNS_TOPIC_ARN,
            Protocol="email",
            Endpoint=email,
            Attributes={
                "FilterPolicy": f'{{"user_email": ["{email}"]}}'
            },
        )
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.warning("SNS subscribe failed for %s: %s", email, exc)
        return False


def sns_send_booking_email(booking: dict[str, Any], event_type: str = "CONFIRMED") -> bool:
    """Publish booking or cancellation confirmation via Amazon SNS."""
    seats_str = ", ".join(booking.get("seats", []))
    if event_type == "CANCELLED":
        subject = f"Movie Magic Cancellation - {booking['movie_title']} ({booking['booking_id']})"
        message = (
            f"Hello {booking['user_name']},\n\n"
            f"Your Movie Magic booking has been cancelled.\n\n"
            f"Booking ID : {booking['booking_id']}\n"
            f"Movie      : {booking['movie_title']}\n"
            f"Theater    : {booking['theater_name']} ({booking['location']})\n"
            f"Showtime   : {booking['showtime']}\n"
            f"Seats      : {seats_str}\n"
            f"Refund Amt : ${booking['total_amount']:.2f}\n\n"
            f"We hope to welcome you back to the theater soon!\n"
            f"— Movie Magic Cinema Team"
        )
    else:
        subject = f"Movie Magic E-Ticket Confirmed - {booking['movie_title']}"
        message = (
            f"Hello {booking['user_name']},\n\n"
            f"Lights, camera, action! Your tickets are officially confirmed.\n\n"
            f"========================================\n"
            f"  MOVIE MAGIC OFFICIAL E-TICKET\n"
            f"========================================\n"
            f"Booking ID : {booking['booking_id']}\n"
            f"Movie      : {booking['movie_title']}\n"
            f"Location   : {booking['location']}\n"
            f"Theater    : {booking['theater_name']}\n"
            f"Showtime   : {booking['showtime']}\n"
            f"Seats      : {seats_str} ({booking['seat_count']} ticket(s))\n"
            f"Total Paid : ${booking['total_amount']:.2f}\n"
            f"Booked At  : {booking['booked_at']}\n"
            f"========================================\n\n"
            f"Present your Booking ID at the theater kiosk or scan your digital pass.\n"
            f"Enjoy the show!\n"
            f"— Movie Magic Cinema Team"
        )

    if LOCAL_DEMO_MODE:
        logger.info("[LOCAL DEMO SNS] Email (%s) to %s:\n%s", event_type, booking["user_email"], message)
        return True

    if not SNS_TOPIC_ARN:
        logger.info("SNS_TOPIC_ARN not set; skipping SNS publish for booking %s", booking["booking_id"])
        return False

    try:
        sns_client.publish(
            TopicArn=SNS_TOPIC_ARN,
            Subject=subject[:100],  # SNS Subject max length is 100 chars
            Message=message,
            MessageAttributes={
                "user_email": {
                    "DataType": "String",
                    "StringValue": booking["user_email"],
                },
                "booking_id": {
                    "DataType": "String",
                    "StringValue": booking["booking_id"],
                },
                "event_type": {
                    "DataType": "String",
                    "StringValue": event_type,
                },
            },
        )
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.error("Failed to publish SNS message for %s: %s", booking["booking_id"], exc)
        return False


# ---------------------------------------------------------------------------
# Auth Decorator & Context Processor
# ---------------------------------------------------------------------------
def login_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if "user_email" not in session:
            flash("Please log in to book seats or view your tickets.", "warning")
            return redirect(url_for("login", next=request.full_path))
        return view_func(*args, **kwargs)

    return wrapped


@app.context_processor
def inject_global_context() -> dict[str, Any]:
    return {
        "current_user": {
            "email": session.get("user_email"),
            "name": session.get("user_name"),
            "location": session.get("preferred_location"),
        }
        if "user_email" in session
        else None,
        "local_demo_mode": LOCAL_DEMO_MODE,
        "aws_region": AWS_REGION,
        "sns_configured": bool(SNS_TOPIC_ARN) or LOCAL_DEMO_MODE,
    }


# ---------------------------------------------------------------------------
# Seat Pricing & Layout Builder
# ---------------------------------------------------------------------------
def build_seat_grid(movie: dict[str, Any], showtime: str) -> list[dict[str, Any]]:
    """Build structured row-by-row seat data for the 3D Cinema Auditorium."""
    booked_set = set(movie.get("booked_seats_by_showtime", {}).get(showtime, []))
    base_price = float(movie.get("price", 15.0))
    rows_data = []

    for row_label in SEAT_ROWS:
        is_vip = row_label in VIP_ROWS
        seat_price = round(base_price + (VIP_SURCHARGE if is_vip else 0.0), 2)
        seats = []
        for num in range(1, SEATS_PER_ROW + 1):
            seat_id = f"{row_label}{num}"
            seats.append(
                {
                    "id": seat_id,
                    "row": row_label,
                    "number": num,
                    "is_vip": is_vip,
                    "price": seat_price,
                    "booked": seat_id in booked_set,
                    "aisle_after": num == 5,
                }
            )
        rows_data.append(
            {
                "row": row_label,
                "is_vip": is_vip,
                "price": seat_price,
                "seats": seats,
            }
        )
    return rows_data


def filter_movies(
    movies: list[dict[str, Any]], query: str, location: str, genre: str
) -> list[dict[str, Any]]:
    filtered = []
    q = query.strip().lower()
    loc = location.strip().lower()
    gen = genre.strip().lower()

    for m in movies:
        if loc and loc != "all" and m.get("location", "").lower() != loc:
            continue
        if gen and gen != "all" and m.get("genre", "").lower() != gen:
            continue
        if q:
            haystack = " ".join(
                [
                    m.get("title", ""),
                    m.get("genre", ""),
                    m.get("location", ""),
                    m.get("theater_name", ""),
                    m.get("description", ""),
                ]
            ).lower()
            if q not in haystack:
                continue
        filtered.append(m)
    return filtered


# ---------------------------------------------------------------------------
# Web Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    query = request.args.get("q", "")
    location = request.args.get("location", "All")
    genre = request.args.get("genre", "All")
    aws_error = None

    try:
        all_movies = db_list_movies()
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.error("DynamoDB error loading movies: %s", exc)
        all_movies = []
        aws_error = (
            "Unable to connect to Amazon DynamoDB. Verify your EC2 IAM Role permissions, "
            f"table '{MOVIES_TABLE_NAME}', and region '{AWS_REGION}' (or set LOCAL_DEMO_MODE=true for local preview)."
        )

    locations = sorted({m["location"] for m in all_movies if "location" in m})
    genres = sorted({m["genre"] for m in all_movies if "genre" in m})
    movies = filter_movies(all_movies, query, location, genre)

    # Compute live available seat counts across all showtimes for each card
    total_capacity = len(SEAT_ROWS) * SEATS_PER_ROW
    for m in movies:
        showtimes = m.get("showtimes", [])
        booked_map = m.get("booked_seats_by_showtime", {})
        if showtimes:
            first_st = showtimes[0]
            booked_count = len(booked_map.get(first_st, []))
            m["next_showtime_available"] = max(0, total_capacity - booked_count)
        else:
            m["next_showtime_available"] = total_capacity

    return render_template(
        "index.html",
        movies=movies,
        all_movies_count=len(all_movies),
        locations=locations,
        genres=genres,
        active_query=query,
        active_location=location,
        active_genre=genre,
        aws_error=aws_error,
    )


@app.route("/api/movies")
def api_movies():
    query = request.args.get("q", "")
    location = request.args.get("location", "All")
    genre = request.args.get("genre", "All")
    try:
        all_movies = db_list_movies()
        movies = filter_movies(all_movies, query, location, genre)
        return jsonify({"ok": True, "count": len(movies), "movies": movies})
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/movie/<movie_id>")
def movie_detail(movie_id: str):
    try:
        movie = db_get_movie(movie_id)
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        flash(f"Database error: {exc}", "danger")
        return redirect(url_for("index"))

    if not movie:
        flash("Movie not found.", "warning")
        return redirect(url_for("index"))

    showtimes = movie.get("showtimes", ["07:00 PM"])
    selected_showtime = request.args.get("showtime", showtimes[0])
    if selected_showtime not in showtimes:
        selected_showtime = showtimes[0]

    seat_grid = build_seat_grid(movie, selected_showtime)
    booked_count = sum(1 for row in seat_grid for seat in row["seats"] if seat["booked"])
    total_seats = len(SEAT_ROWS) * SEATS_PER_ROW
    available_count = total_seats - booked_count

    return render_template(
        "movie_detail.html",
        movie=movie,
        showtimes=showtimes,
        selected_showtime=selected_showtime,
        seat_grid=seat_grid,
        available_count=available_count,
        total_seats=total_seats,
        vip_surcharge=VIP_SURCHARGE,
    )


@app.route("/book/<movie_id>", methods=["POST"])
@login_required
def book_tickets(movie_id: str):
    showtime = request.form.get("showtime", "").strip()
    raw_seats = request.form.get("selected_seats", "").strip()
    selected_seats = sorted({s.strip().upper() for s in raw_seats.split(",") if s.strip()})

    if not selected_seats:
        flash("Please select at least one seat in the 3D auditorium.", "warning")
        return redirect(url_for("movie_detail", movie_id=movie_id, showtime=showtime))

    valid_seat_ids = {f"{r}{n}" for r in SEAT_ROWS for n in range(1, SEATS_PER_ROW + 1)}
    if any(s not in valid_seat_ids for s in selected_seats):
        flash("Invalid seat selection detected.", "danger")
        return redirect(url_for("movie_detail", movie_id=movie_id, showtime=showtime))

    try:
        movie = db_get_movie(movie_id)
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        flash(f"Unable to reach DynamoDB: {exc}", "danger")
        return redirect(url_for("index"))

    if not movie:
        flash("Movie not found.", "warning")
        return redirect(url_for("index"))

    if showtime not in movie.get("showtimes", []):
        flash("Invalid showtime selected.", "warning")
        return redirect(url_for("movie_detail", movie_id=movie_id))

    try:
        reserved = db_reserve_seats(movie_id, showtime, selected_seats)
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        flash(f"Error reserving seats in DynamoDB: {exc}", "danger")
        return redirect(url_for("movie_detail", movie_id=movie_id, showtime=showtime))

    if not reserved:
        flash(
            "One or more of your selected seats were just booked by another guest. Please choose different seats.",
            "danger",
        )
        return redirect(url_for("movie_detail", movie_id=movie_id, showtime=showtime))

    base_price = float(movie.get("price", 15.0))
    total_amount = round(
        sum(base_price + (VIP_SURCHARGE if seat[0] in VIP_ROWS else 0.0) for seat in selected_seats),
        2,
    )

    booking_id = f"MM-{uuid.uuid4().hex[:8].upper()}"
    booked_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    booking_item = {
        "booking_id": booking_id,
        "user_email": session["user_email"],
        "user_name": session["user_name"],
        "movie_id": movie_id,
        "movie_title": movie["title"],
        "poster_theme": movie.get("poster_theme", "cosmic-gold"),
        "location": movie["location"],
        "theater_name": movie["theater_name"],
        "showtime": showtime,
        "seats": selected_seats,
        "seat_count": len(selected_seats),
        "total_amount": total_amount,
        "status": "CONFIRMED",
        "booked_at": booked_at,
    }

    try:
        db_create_booking(booking_item)
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        # Roll back seat reservation if booking write fails
        db_release_seats(movie_id, showtime, selected_seats)
        flash(f"Could not save booking record: {exc}", "danger")
        return redirect(url_for("movie_detail", movie_id=movie_id, showtime=showtime))

    sns_sent = sns_send_booking_email(booking_item, event_type="CONFIRMED")
    session["last_sns_status"] = sns_sent

    return redirect(url_for("booking_confirmation", booking_id=booking_id))


@app.route("/booking-confirmation/<booking_id>")
@login_required
def booking_confirmation(booking_id: str):
    booking = db_get_booking(booking_id)
    if not booking or booking["user_email"] != session["user_email"]:
        flash("Booking not found.", "warning")
        return redirect(url_for("bookings"))

    sns_sent = session.pop("last_sns_status", True)
    return render_template(
        "booking_confirmation.html",
        booking=booking,
        sns_sent=sns_sent,
    )


@app.route("/bookings")
@login_required
def bookings():
    try:
        user_bookings = db_list_user_bookings(session["user_email"])
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        flash(f"Could not load bookings from DynamoDB: {exc}", "danger")
        user_bookings = []
    return render_template("bookings.html", bookings=user_bookings)


@app.route("/bookings/cancel/<booking_id>", methods=["POST"])
@login_required
def cancel_booking(booking_id: str):
    try:
        booking = db_get_booking(booking_id)
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        flash(f"DynamoDB error: {exc}", "danger")
        return redirect(url_for("bookings"))

    if not booking or booking["user_email"] != session["user_email"]:
        flash("Booking not found.", "warning")
        return redirect(url_for("bookings"))

    if booking.get("status") == "CANCELLED":
        flash("This booking is already cancelled.", "info")
        return redirect(url_for("bookings"))

    try:
        db_release_seats(booking["movie_id"], booking["showtime"], booking["seats"])
        db_cancel_booking(booking_id)
        sns_send_booking_email(booking, event_type="CANCELLED")
        flash(
            f"Booking {booking_id} cancelled and seats {', '.join(booking['seats'])} released.",
            "success",
        )
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        flash(f"Failed to cancel booking: {exc}", "danger")

    return redirect(url_for("bookings"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if "user_email" in session:
        return redirect(url_for("index"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        preferred_location = request.form.get("preferred_location", "New York").strip()

        if not full_name or not email or not password:
            flash("All required fields must be filled out.", "warning")
            return render_template("register.html")

        if password != confirm_password:
            flash("Passwords do not match.", "danger")
            return render_template("register.html")

        if len(password) < 6:
            flash("Password must be at least 6 characters long.", "warning")
            return render_template("register.html")

        user_item = {
            "email": email,
            "user_id": f"usr-{uuid.uuid4().hex[:10]}",
            "full_name": full_name,
            "password_hash": generate_password_hash(password),
            "preferred_location": preferred_location,
            "sns_subscribed": False,
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        }

        try:
            sns_subscribed = sns_subscribe_user_email(email)
            user_item["sns_subscribed"] = sns_subscribed
            created = db_create_user(user_item)
        except (ClientError, NoCredentialsError, BotoCoreError) as exc:
            flash(f"Unable to register user in DynamoDB: {exc}", "danger")
            return render_template("register.html")

        if not created:
            flash("An account with this email already exists. Please log in.", "warning")
            return redirect(url_for("login"))

        session["user_email"] = email
        session["user_name"] = full_name
        session["preferred_location"] = preferred_location

        if sns_subscribed and not LOCAL_DEMO_MODE:
            flash(
                f"Welcome to Movie Magic, {full_name}! Check {email} to confirm your Amazon SNS email subscription for ticket alerts.",
                "success",
            )
        else:
            flash(f"Welcome to Movie Magic, {full_name}! Your VIP pass is active.", "success")
        return redirect(url_for("index"))

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if "user_email" in session:
        return redirect(url_for("index"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        try:
            user = db_get_user(email)
        except (ClientError, NoCredentialsError, BotoCoreError) as exc:
            flash(f"Unable to query DynamoDB: {exc}", "danger")
            return render_template("login.html")

        if not user or not check_password_hash(user["password_hash"], password):
            flash("Invalid email or password. Please try again.", "danger")
            return render_template("login.html")

        session["user_email"] = user["email"]
        session["user_name"] = user["full_name"]
        session["preferred_location"] = user.get("preferred_location", "New York")
        flash(f"Welcome back, {user['full_name']}!", "success")

        next_url = request.args.get("next") or request.form.get("next")
        if next_url and next_url.startswith("/"):
            return redirect(next_url)
        return redirect(url_for("index"))

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been signed out. See you at the next premiere!", "info")
    return redirect(url_for("index"))


@app.route("/health")
def health():
    status = {
        "status": "healthy",
        "service": "movie-magic",
        "mode": "local_demo" if LOCAL_DEMO_MODE else "aws_dynamodb_sns",
        "region": AWS_REGION,
        "tables": {
            "users": USERS_TABLE_NAME,
            "movies": MOVIES_TABLE_NAME,
            "bookings": BOOKINGS_TABLE_NAME,
        },
        "sns_configured": bool(SNS_TOPIC_ARN),
    }
    if not LOCAL_DEMO_MODE:
        try:
            movies_table.scan(Limit=1)
            status["dynamodb_connected"] = True
        except Exception as exc:
            status["dynamodb_connected"] = False
            status["dynamodb_error"] = str(exc)
    return jsonify(status), 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "true").lower() == "true"
    app.run(host="0.0.0.0", port=port, debug=debug)
