"""
Movie Magic - Pan-Indian Cinema & 3D Cloud Ticket Booking Web Application
=======================================================================
Unified Backend built with Python Flask & Boto3:
  - Pan-Indian 10-movie catalog, Indian cities/multiplexes, cached official posters,
    and INR (₹) tier pricing + GST from the front folder.
  - User authentication, 3D Auditorium seat reservations, Amazon DynamoDB atomic locks,
    Amazon SNS email alerts, and LocalDemoStore fallback from the second folder.

Set LOCAL_DEMO_MODE=true (or run locally without AWS credentials) for local demo mode.
"""

from __future__ import annotations

import html
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from flask import (
    Flask,
    Response,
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
BASE_DIR = Path(__file__).resolve().parent
POSTER_CACHE_DIR = BASE_DIR / "poster_cache"
POSTER_CACHE_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.secret_key = os.environ.get(
    "FLASK_SECRET_KEY", "movie-magic-ultra-secret-key-change-in-prod"
)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("movie_magic")

AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")
USERS_TABLE_NAME = os.environ.get("DYNAMODB_USERS_TABLE", "MovieMagic_Users")
MOVIES_TABLE_NAME = os.environ.get("DYNAMODB_MOVIES_TABLE", "MovieMagic_Movies")
BOOKINGS_TABLE_NAME = os.environ.get("DYNAMODB_BOOKINGS_TABLE", "MovieMagic_Bookings")
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "").strip()


def _resolve_local_demo_mode() -> bool:
    env_flag = os.environ.get("LOCAL_DEMO_MODE", "").strip().lower()
    if env_flag == "true":
        return True
    if env_flag == "false":
        return False
    # Auto-detect AWS credentials so EC2 IAM Roles use live DynamoDB/SNS while
    # local launches without AWS credentials seamlessly run in Local Demo Mode.
    try:
        creds = boto3.Session().get_credentials()
        return creds is None
    except Exception:
        return True


LOCAL_DEMO_MODE = _resolve_local_demo_mode()

# Auditorium Seat Layout Constants (Rows A-H, Seats 1-10)
SEAT_ROWS = ["A", "B", "C", "D", "E", "F", "G", "H"]
SEATS_PER_ROW = 10
SILVER_ROWS = {"A", "B", "C"}
GOLD_ROWS = {"D", "E", "F"}
VIP_ROWS = {"G", "H"}
CONVENIENCE_FEE_PER_TICKET = 25
IST_TZ = timezone(timedelta(hours=5, minutes=30))

# ---------------------------------------------------------------------------
# Indian Multiplexes by City (Exact from First Folder)
# ---------------------------------------------------------------------------
INDIAN_THEATERS_BY_CITY: dict[str, list[dict[str, Any]]] = {
    "Hyderabad": [
        {
            "id": "hyd-amb",
            "name": "AMB Cinemas: Gachibowli",
            "area": "Kondapur, Hyderabad",
            "location": "Hyderabad",
            "screen": "Screen 1 • Laser Dolby Atmos",
            "multiplier": 1.0,
            "showtimes": ["10:15 AM", "01:45 PM", "05:15 PM", "08:45 PM", "11:30 PM"],
        },
        {
            "id": "hyd-prasads",
            "name": "Prasads Multiplex: Necklace Road",
            "area": "Khairatabad, Hyderabad",
            "location": "Hyderabad",
            "screen": "PCX Large Format • 4K Dual Laser",
            "multiplier": 1.05,
            "showtimes": ["10:45 AM", "02:15 PM", "06:00 PM", "09:30 PM"],
        },
        {
            "id": "hyd-sandhya",
            "name": "Sandhya 70MM: RTC X Roads",
            "area": "Chikkadpally, Hyderabad",
            "location": "Hyderabad",
            "screen": "Mass Fan Celebration Screen",
            "multiplier": 0.85,
            "showtimes": ["11:00 AM", "02:30 PM", "06:15 PM", "09:45 PM"],
        },
    ],
    "Mumbai": [
        {
            "id": "bom-pvr-icon",
            "name": "PVR ICON: Phoenix Palladium",
            "area": "Lower Parel, Mumbai",
            "location": "Mumbai",
            "screen": "IMAX Laser • Dolby Atmos",
            "multiplier": 1.35,
            "showtimes": ["10:30 AM", "02:00 PM", "05:45 PM", "09:15 PM"],
        },
        {
            "id": "bom-inox",
            "name": "INOX: Nariman Point (Insignia)",
            "area": "Marine Drive, Mumbai",
            "location": "Mumbai",
            "screen": "Insignia Luxe • 4K RGB Laser",
            "multiplier": 1.25,
            "showtimes": ["11:15 AM", "03:00 PM", "06:45 PM", "10:15 PM"],
        },
    ],
    "Bengaluru": [
        {
            "id": "blr-pvr-orion",
            "name": "PVR: Orion Mall (IMAX)",
            "area": "Rajajinagar, Bengaluru",
            "location": "Bengaluru",
            "screen": "IMAX with Laser",
            "multiplier": 1.25,
            "showtimes": ["10:00 AM", "01:30 PM", "05:00 PM", "08:30 PM"],
        },
        {
            "id": "blr-urvashi",
            "name": "Urvashi Digital 4K Cinema",
            "area": "Lalbagh Road, Bengaluru",
            "location": "Bengaluru",
            "screen": "4K Dolby 7.1 Heritage Screen",
            "multiplier": 0.9,
            "showtimes": ["10:30 AM", "02:15 PM", "06:00 PM", "09:30 PM"],
        },
    ],
    "Chennai": [
        {
            "id": "maa-sathyam",
            "name": "PVR Sathyam Cinemas: Royapettah",
            "area": "Royapettah, Chennai",
            "location": "Chennai",
            "screen": "Sathyam Main • Dolby Atmos",
            "multiplier": 0.95,
            "showtimes": ["09:45 AM", "01:15 PM", "04:45 PM", "08:30 PM"],
        },
        {
            "id": "maa-palazzo",
            "name": "INOX Palazzo: Forum Vijaya",
            "area": "Vadapalani, Chennai",
            "location": "Chennai",
            "screen": "IMAX Screen",
            "multiplier": 1.15,
            "showtimes": ["10:30 AM", "02:00 PM", "05:30 PM", "09:15 PM"],
        },
    ],
    "Delhi NCR": [
        {
            "id": "del-directors",
            "name": "PVR Director's Cut: Ambience",
            "area": "Vasant Kunj, New Delhi",
            "location": "Delhi NCR",
            "screen": "Luxe Recliner Auditorium",
            "multiplier": 1.4,
            "showtimes": ["11:00 AM", "02:30 PM", "06:15 PM", "09:45 PM"],
        },
        {
            "id": "del-select",
            "name": "PVR IMAX: Select Citywalk",
            "area": "Saket, New Delhi",
            "location": "Delhi NCR",
            "screen": "IMAX Laser",
            "multiplier": 1.25,
            "showtimes": ["10:15 AM", "01:45 PM", "05:30 PM", "09:00 PM"],
        },
    ],
    "Kochi": [
        {
            "id": "cok-lulu",
            "name": "PVR Luxe: Lulu Mall",
            "area": "Edappally, Kochi",
            "location": "Kochi",
            "screen": "4DX & Dolby Atmos",
            "multiplier": 1.0,
            "showtimes": ["10:00 AM", "01:30 PM", "05:15 PM", "09:00 PM"],
        },
    ],
}

CITIES = list(INDIAN_THEATERS_BY_CITY.keys())
PAN_INDIAN_LANGUAGES = ["Telugu", "Hindi", "Tamil", "Kannada", "Malayalam"]
ALL_THEATERS_FLAT: dict[str, dict[str, Any]] = {
    t["id"]: t for city_list in INDIAN_THEATERS_BY_CITY.values() for t in city_list
}
ALL_THEATERS_BY_NAME: dict[str, dict[str, Any]] = {
    t["name"]: t for city_list in INDIAN_THEATERS_BY_CITY.values() for t in city_list
}


def get_ist_details() -> dict[str, str]:
    now_ist = datetime.now(IST_TZ)
    return {
        "serverName": "Movie Magic Bharat Server",
        "region": f"{AWS_REGION} (Mumbai / Hyderabad IST)",
        "timezone": "Asia/Kolkata (IST +05:30)",
        "currency": "INR",
        "currencySymbol": "₹",
        "gstPolicy": "12% GST on tickets <= ₹100 | 18% GST on tickets > ₹100",
        "istTime": now_ist.strftime("%d %b %Y, %I:%M:%S %p"),
        "isoTimestamp": now_ist.isoformat(),
    }


def _make_pan_india_movie(
    *,
    movie_id: str,
    title: str,
    year: int,
    industry: str,
    director: str,
    cast: str,
    languages: list[str],
    formats: list[str],
    certificate: str,
    duration: str,
    rating: str,
    votes: str,
    genres: list[str],
    tagline: str,
    description: str,
    poster_file: str,
    accent: str,
    rates: dict[str, int],
    poster_theme: str,
    booked_seats_by_showtime: dict[str, list[str]],
) -> dict[str, Any]:
    primary_lang = languages[0]
    default_theater = INDIAN_THEATERS_BY_CITY["Hyderabad"][0]
    return {
        "movie_id": movie_id,
        "id": movie_id,
        "title": title,
        "year": str(year),
        "industry": industry,
        "director": director,
        "cast": cast,
        "language": primary_lang,
        "languages": languages,
        "languages_available": languages,
        "formats": formats,
        "certificate": certificate,
        "rating": certificate,
        "duration": duration,
        "imdb_score": rating,
        "votes": votes,
        "genre": genres[0],
        "genres": genres,
        "tagline": tagline,
        "description": description,
        "poster_file": poster_file,
        "accent": accent,
        "poster_theme": poster_theme,
        "rates": rates,
        "price": float(rates["silver"]),
        "vip_surcharge": float(rates["platinum"] - rates["silver"]),
        "location": "Hyderabad",
        "theater_name": default_theater["name"],
        "showtimes": list(default_theater["showtimes"]),
        "booked_seats_by_showtime": booked_seats_by_showtime,
    }


# ---------------------------------------------------------------------------
# Seed Movie Catalog (Exact 10 Pan-Indian Blockbusters from First Folder)
# ---------------------------------------------------------------------------
SEED_MOVIES: list[dict[str, Any]] = [
    _make_pan_india_movie(
        movie_id="pushpa-2",
        title="Pushpa 2: The Rule",
        year=2024,
        industry="Telugu • Pan-India",
        director="Sukumar",
        cast="Allu Arjun, Rashmika Mandanna, Fahadh Faasil",
        languages=["Telugu", "Hindi", "Tamil", "Kannada", "Malayalam"],
        formats=["2D", "IMAX 2D", "4DX", "Dolby Atmos"],
        certificate="U/A 16+",
        duration="3h 20m",
        rating="8.9",
        votes="642K",
        genres=["Action", "Drama", "Mass"],
        tagline="Rule the Empire. Feel the Wildfire.",
        description=(
            "Now ruling the international red sandalwood syndicate, Pushpa Raj confronts "
            "political rivals and SP Bhanwar Singh Shekhawat in an explosive Pan-Indian showdown."
        ),
        poster_file="Pushpa_2-_The_Rule.jpg",
        accent="#ff6b1a",
        rates={"silver": 180, "gold": 295, "platinum": 490},
        poster_theme="crimson-noir",
        booked_seats_by_showtime={
            "10:15 AM": ["D5", "D6"],
            "01:45 PM": ["C4", "C5", "E5", "E6"],
            "05:15 PM": ["D4", "D5", "E4", "E5", "G5", "G6"],
            "08:45 PM": ["F5", "F6"],
            "11:30 PM": ["C5", "C6"],
        },
    ),
    _make_pan_india_movie(
        movie_id="kalki-2898-ad",
        title="Kalki 2898 AD",
        year=2024,
        industry="Telugu • Pan-India",
        director="Nag Ashwin",
        cast="Prabhas, Amitabh Bachchan, Kamal Haasan, Deepika Padukone",
        languages=["Telugu", "Hindi", "Tamil", "Kannada", "Malayalam"],
        formats=["2D", "3D", "IMAX 3D", "Dolby Atmos"],
        certificate="U/A",
        duration="3h 01m",
        rating="8.7",
        votes="785K",
        genres=["Sci-Fi", "Mythology", "Action"],
        tagline="The Future Begins in Kashi.",
        description=(
            "In a dystopian 2898 AD where Kashi is the last surviving city beneath the Complex, "
            "immortal warrior Ashwatthama rises to protect the prophesied avatar of Kalki."
        ),
        poster_file="Kalki_2898_AD.jpg",
        accent="#00d2ff",
        rates={"silver": 190, "gold": 320, "platinum": 550},
        poster_theme="cyan-nebula",
        booked_seats_by_showtime={
            "10:15 AM": ["D4", "D5"],
            "01:45 PM": ["E5", "E6"],
            "05:15 PM": ["D5", "D6", "F4", "F5", "G5", "G6"],
            "08:45 PM": ["C4", "C5"],
            "11:30 PM": ["E4", "E5"],
        },
    ),
    _make_pan_india_movie(
        movie_id="rrr",
        title="RRR",
        year=2022,
        industry="Telugu • Pan-India",
        director="S. S. Rajamouli",
        cast="N. T. Rama Rao Jr., Ram Charan, Alia Bhatt, Ajay Devgn",
        languages=["Telugu", "Hindi", "Tamil", "Kannada", "Malayalam"],
        formats=["2D", "IMAX 2D", "Dolby Atmos"],
        certificate="U/A",
        duration="3h 07m",
        rating="9.1",
        votes="1.1M",
        genres=["Epic", "Action", "Period"],
        tagline="Rise. Roar. Revolt.",
        description=(
            "In 1920s British-ruled India, fearless tribal protector Komaram Bheem and "
            "ambitious officer Alluri Sitarama Raju forge an unforgettable brotherhood."
        ),
        poster_file="RRR_Poster.jpg",
        accent="#ff3b30",
        rates={"silver": 170, "gold": 280, "platinum": 460},
        poster_theme="crimson-noir",
        booked_seats_by_showtime={
            "10:15 AM": ["D5", "D6"],
            "01:45 PM": ["C5", "C6", "E4"],
            "05:15 PM": ["D4", "D5", "E5", "E6", "H5", "H6"],
            "08:45 PM": ["F5", "F6"],
            "11:30 PM": ["D4", "D5"],
        },
    ),
    _make_pan_india_movie(
        movie_id="baahubali-2",
        title="Baahubali 2: The Conclusion",
        year=2017,
        industry="Telugu • Pan-India",
        director="S. S. Rajamouli",
        cast="Prabhas, Rana Daggubati, Anushka Shetty, Tamannaah",
        languages=["Telugu", "Hindi", "Tamil", "Malayalam"],
        formats=["2D", "IMAX 2D", "4K Laser"],
        certificate="U/A",
        duration="2h 47m",
        rating="9.2",
        votes="1.4M",
        genres=["Epic", "Fantasy", "War"],
        tagline="The Crown Awaits Mahishmati.",
        description=(
            "Amarendra Baahubali's heroic reign sparks palace intrigue in Mahishmati before "
            "Mahendra Baahubali returns to avenge his father and reclaim the throne."
        ),
        poster_file="Baahubali_2_The_Conclusion_poster.jpg",
        accent="#f5b041",
        rates={"silver": 150, "gold": 250, "platinum": 420},
        poster_theme="cosmic-gold",
        booked_seats_by_showtime={
            "10:15 AM": ["C5", "C6"],
            "01:45 PM": ["D4", "D5"],
            "05:15 PM": ["E4", "E5", "E6", "G5", "G6"],
            "08:45 PM": ["F4", "F5"],
            "11:30 PM": ["D5", "D6"],
        },
    ),
    _make_pan_india_movie(
        movie_id="kgf-2",
        title="K.G.F: Chapter 2",
        year=2022,
        industry="Kannada • Pan-India",
        director="Prashanth Neel",
        cast="Yash, Sanjay Dutt, Raveena Tandon, Srinidhi Shetty",
        languages=["Kannada", "Hindi", "Telugu", "Tamil", "Malayalam"],
        formats=["2D", "IMAX 2D", "Dolby Atmos"],
        certificate="U/A",
        duration="2h 48m",
        rating="8.8",
        votes="920K",
        genres=["Action", "Crime", "Drama"],
        tagline="Violence. Violence. Violence.",
        description=(
            "Having seized the Kolar Gold Fields empire, Rocky defends his territory against "
            "the ruthless Adheera and Prime Minister Ramika Sen."
        ),
        poster_file="K.G.F_Chapter_2.jpg",
        accent="#d4af37",
        rates={"silver": 175, "gold": 290, "platinum": 480},
        poster_theme="cosmic-gold",
        booked_seats_by_showtime={
            "10:15 AM": ["D4", "D5"],
            "01:45 PM": ["E5", "E6"],
            "05:15 PM": ["D5", "D6", "F5", "F6", "H5", "H6"],
            "08:45 PM": ["C4", "C5"],
            "11:30 PM": ["F4", "F5"],
        },
    ),
    _make_pan_india_movie(
        movie_id="salaar",
        title="Salaar: Part 1 – Ceasefire",
        year=2023,
        industry="Telugu • Pan-India",
        director="Prashanth Neel",
        cast="Prabhas, Prithviraj Sukumaran, Shruti Haasan",
        languages=["Telugu", "Hindi", "Tamil", "Kannada", "Malayalam"],
        formats=["2D", "IMAX 2D", "Dolby Atmos"],
        certificate="A",
        duration="2h 55m",
        rating="8.5",
        votes="540K",
        genres=["Action", "Thriller", "Drama"],
        tagline="Khansaar Knows Only One Name.",
        description=(
            "When the ruthless throne of the sovereign city-state Khansaar turns against "
            "Prince Varadha, his childhood friend Deva unleashes unstoppable fury."
        ),
        poster_file="Salaar_Part_1_%E2%80%93_Ceasefire.jpg",
        accent="#e74c3c",
        rates={"silver": 175, "gold": 285, "platinum": 475},
        poster_theme="obsidian-gold",
        booked_seats_by_showtime={
            "10:15 AM": ["C5", "C6"],
            "01:45 PM": ["D5", "D6"],
            "05:15 PM": ["E4", "E5", "F5", "F6", "G4", "G5"],
            "08:45 PM": ["D3", "D4"],
            "11:30 PM": ["E5", "E6"],
        },
    ),
    _make_pan_india_movie(
        movie_id="jawan",
        title="Jawan",
        year=2023,
        industry="Hindi • Pan-India",
        director="Atlee",
        cast="Shah Rukh Khan, Nayanthara, Vijay Sethupathi",
        languages=["Hindi", "Tamil", "Telugu"],
        formats=["2D", "IMAX 2D", "4DX"],
        certificate="U/A",
        duration="2h 49m",
        rating="8.4",
        votes="610K",
        genres=["Action", "Thriller"],
        tagline="Ready Ah? Chief Is Back.",
        description=(
            "A prison warden recruits an elite women's squad to expose systemic corruption "
            "while confronting an international arms dealer tied to his past."
        ),
        poster_file="Jawan_film_poster.jpg",
        accent="#ff4757",
        rates={"silver": 180, "gold": 300, "platinum": 520},
        poster_theme="crimson-noir",
        booked_seats_by_showtime={
            "10:15 AM": ["D5", "D6"],
            "01:45 PM": ["E4", "E5"],
            "05:15 PM": ["D4", "D5", "E5", "E6", "G5", "G6"],
            "08:45 PM": ["F5", "F6"],
            "11:30 PM": ["C4", "C5"],
        },
    ),
    _make_pan_india_movie(
        movie_id="kantara",
        title="Kantara",
        year=2022,
        industry="Kannada • Pan-India",
        director="Rishab Shetty",
        cast="Rishab Shetty, Sapthami Gowda, Kishore",
        languages=["Kannada", "Hindi", "Telugu", "Tamil", "Malayalam"],
        formats=["2D", "Dolby Atmos"],
        certificate="U/A",
        duration="2h 28m",
        rating="9.0",
        votes="495K",
        genres=["Folklore", "Thriller", "Drama"],
        tagline="A Legend Forged in the Sacred Forest.",
        description=(
            "In coastal Karnataka, a fiery Kambala champion clashes with a forest officer as "
            "ancient Bhoota Kola guardian spirits awaken to protect the sacred land."
        ),
        poster_file="Kantara_poster.jpeg",
        accent="#ff9f43",
        rates={"silver": 150, "gold": 240, "platinum": 390},
        poster_theme="emerald-arcane",
        booked_seats_by_showtime={
            "10:15 AM": ["C5", "C6"],
            "01:45 PM": ["D5", "D6"],
            "05:15 PM": ["E4", "E5", "G4", "G5"],
            "08:45 PM": ["F5", "F6"],
            "11:30 PM": ["D4", "D5"],
        },
    ),
    _make_pan_india_movie(
        movie_id="devara",
        title="Devara: Part 1",
        year=2024,
        industry="Telugu • Pan-India",
        director="Koratala Siva",
        cast="N. T. Rama Rao Jr., Janhvi Kapoor, Saif Ali Khan",
        languages=["Telugu", "Hindi", "Tamil", "Kannada", "Malayalam"],
        formats=["2D", "Dolby Atmos", "EPIQ"],
        certificate="U/A",
        duration="2h 57m",
        rating="8.2",
        votes="370K",
        genres=["Action", "Coastal Drama"],
        tagline="When Courage Turns the Red Sea Crimson.",
        description=(
            "A feared coastal chieftain vows to end illegal maritime smuggling along the Red "
            "Sea hills, leaving behind a terrifying legend for his son to reckon with."
        ),
        poster_file="Devara_Part_1.jpg",
        accent="#c0392b",
        rates={"silver": 175, "gold": 280, "platinum": 460},
        poster_theme="crimson-noir",
        booked_seats_by_showtime={
            "10:15 AM": ["C5", "C6"],
            "01:45 PM": ["D5", "D6"],
            "05:15 PM": ["E5", "E6", "G5", "G6"],
            "08:45 PM": ["F4", "F5"],
            "11:30 PM": ["D4", "D5"],
        },
    ),
    _make_pan_india_movie(
        movie_id="hanu-man",
        title="Hanu-Man",
        year=2024,
        industry="Telugu • Pan-India",
        director="Prasanth Varma",
        cast="Teja Sajja, Amritha Aiyer, Varalaxmi Sarathkumar",
        languages=["Telugu", "Hindi", "Tamil", "Kannada", "Malayalam"],
        formats=["2D", "3D", "Dolby Atmos"],
        certificate="U/A",
        duration="2h 38m",
        rating="8.7",
        votes="430K",
        genres=["Superhero", "Mythology", "Adventure"],
        tagline="From Anjanadri Rises a Divine Protector.",
        description=(
            "Hanumanthu, a humble youth in the mythical village of Anjanadri, gains the "
            "boundless powers of Lord Hanuman to defend his people from a ruthless villain."
        ),
        poster_file="Hanu_Man_film_Release_poster.jpeg",
        accent="#f39c12",
        rates={"silver": 160, "gold": 260, "platinum": 420},
        poster_theme="amber-classic",
        booked_seats_by_showtime={
            "10:15 AM": ["C4", "C5"],
            "01:45 PM": ["D5", "D6"],
            "05:15 PM": ["E4", "E5", "F5", "G5"],
            "08:45 PM": ["F4", "F5"],
            "11:30 PM": ["C5", "C6"],
        },
    ),
]

SEED_MOVIE_MAP: dict[str, dict[str, Any]] = {m["movie_id"]: m for m in SEED_MOVIES}


def enrich_movie_defaults(movie: dict[str, Any]) -> dict[str, Any]:
    """Ensure every movie record carries full Pan-India fields, INR tiers, and poster URLs."""
    movie_id = movie.get("movie_id") or movie.get("id") or ""
    seed = SEED_MOVIE_MAP.get(movie_id, {})
    merged = {**seed, **movie}
    # Preserve canonical first-folder catalog metadata if an older DB record lacks it
    for key in (
        "id",
        "industry",
        "director",
        "cast",
        "votes",
        "certificate",
        "rates",
        "languages",
        "formats",
        "poster_file",
        "accent",
        "genres",
    ):
        if key not in merged or not merged[key]:
            if key in seed:
                merged[key] = seed[key]

    merged["movie_id"] = movie_id or seed.get("movie_id", "")
    merged["id"] = merged["movie_id"]
    merged["languages_available"] = merged.get("languages") or ["Telugu", "Hindi", "Tamil"]
    merged["language"] = merged.get("language") or merged["languages_available"][0]
    rates = merged.get("rates") or {"silver": 160, "gold": 260, "platinum": 420}
    merged["rates"] = {
        "silver": int(rates.get("silver", 160)),
        "gold": int(rates.get("gold", 260)),
        "platinum": int(rates.get("platinum", 420)),
    }
    merged["price"] = float(merged["rates"]["silver"])
    merged["vip_surcharge"] = float(merged["rates"]["platinum"] - merged["rates"]["silver"])
    merged["poster_url"] = f"/poster/{merged['movie_id']}"
    poster_file = merged.get("poster_file", "")
    merged["fallback_poster_url"] = (
        f"https://en.wikipedia.org/wiki/Special:FilePath/{poster_file}?width=600"
        if poster_file
        else ""
    )
    return merged


# ---------------------------------------------------------------------------
# Pricing & Indian GST Helpers (Consistent with First Folder + 3D Auditorium)
# ---------------------------------------------------------------------------
def round_to_nearest_5(amount: float) -> int:
    return int(round(amount / 5.0) * 5)


def compute_city_tiers(movie: dict[str, Any], multiplier: float = 1.0) -> dict[str, int]:
    rates = movie.get("rates") or {"silver": 160, "gold": 260, "platinum": 420}
    return {
        "silver": round_to_nearest_5(float(rates["silver"]) * multiplier),
        "gold": round_to_nearest_5(float(rates["gold"]) * multiplier),
        "platinum": round_to_nearest_5(float(rates["platinum"]) * multiplier),
    }


def resolve_city_and_theater(
    requested_city: str | None = None,
    requested_theater_id: str | None = None,
    requested_theater_name: str | None = None,
) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    city = requested_city if requested_city in INDIAN_THEATERS_BY_CITY else "Hyderabad"
    if requested_theater_id and requested_theater_id in ALL_THEATERS_FLAT:
        th = ALL_THEATERS_FLAT[requested_theater_id]
        city = th["location"]
        return city, th, INDIAN_THEATERS_BY_CITY[city]
    if requested_theater_name and requested_theater_name in ALL_THEATERS_BY_NAME:
        th = ALL_THEATERS_BY_NAME[requested_theater_name]
        city = th["location"]
        return city, th, INDIAN_THEATERS_BY_CITY[city]
    city_theaters = INDIAN_THEATERS_BY_CITY[city]
    return city, city_theaters[0], city_theaters


def calculate_indian_pricing(
    movie: dict[str, Any], theater: dict[str, Any], seat_ids: list[str]
) -> dict[str, Any]:
    """Calculate Silver/Gold/Platinum INR ticket prices, GST (12%/18%), and convenience fee."""
    tiers = compute_city_tiers(movie, float(theater.get("multiplier", 1.0)))
    ticket_subtotal = 0
    gst_total = 0
    breakdown = []

    for seat in seat_ids:
        row = seat[0].upper()
        if row in VIP_ROWS:
            tier_name = "Platinum Recliner"
            price = tiers["platinum"]
        elif row in GOLD_ROWS:
            tier_name = "Gold Executive"
            price = tiers["gold"]
        else:
            tier_name = "Silver"
            price = tiers["silver"]

        gst_rate = 0.18 if price > 100 else 0.12
        gst = round(price * gst_rate)
        ticket_subtotal += price
        gst_total += gst
        breakdown.append(
            {
                "seat": seat,
                "tier": tier_name,
                "basePrice": price,
                "gstRate": int(gst_rate * 100),
                "gst": gst,
            }
        )

    convenience_fee = len(seat_ids) * CONVENIENCE_FEE_PER_TICKET
    convenience_gst = round(convenience_fee * 0.18)
    convenience_total = convenience_fee + convenience_gst
    grand_total = ticket_subtotal + gst_total + convenience_total

    return {
        "tiers": tiers,
        "ticketSubtotal": ticket_subtotal,
        "gstTotal": gst_total,
        "convenienceFee": convenience_fee,
        "convenienceGst": convenience_gst,
        "convenienceTotal": convenience_total,
        "grandTotal": grand_total,
        "currency": "INR",
        "symbol": "₹",
        "breakdown": breakdown,
    }


def build_seat_grid(
    movie: dict[str, Any],
    showtime: str,
    theater: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Build 8x10 3D Cinema Auditorium layout with Silver, Gold Executive & Platinum Recliners."""
    tiers = compute_city_tiers(movie, float(theater.get("multiplier", 1.0)))
    booked_set = set(movie.get("booked_seats_by_showtime", {}).get(showtime, []))
    rows_data = []

    for row_label in SEAT_ROWS:
        if row_label in VIP_ROWS:
            tier_key = "platinum"
            tier_label = "Platinum Recliner"
            seat_price = tiers["platinum"]
            is_vip = True
        elif row_label in GOLD_ROWS:
            tier_key = "gold"
            tier_label = "Gold Executive"
            seat_price = tiers["gold"]
            is_vip = False
        else:
            tier_key = "silver"
            tier_label = "Silver"
            seat_price = tiers["silver"]
            is_vip = False

        seats = []
        for num in range(1, SEATS_PER_ROW + 1):
            seat_id = f"{row_label}{num}"
            seats.append(
                {
                    "id": seat_id,
                    "row": row_label,
                    "number": num,
                    "tier": tier_label,
                    "tier_key": tier_key,
                    "is_vip": is_vip,
                    "price": seat_price,
                    "booked": seat_id in booked_set,
                    "aisle_after": num == 5,
                }
            )
        rows_data.append(
            {
                "row": row_label,
                "tier": tier_label,
                "tier_key": tier_key,
                "is_vip": is_vip,
                "price": seat_price,
                "seats": seats,
            }
        )
    return rows_data, tiers


# ---------------------------------------------------------------------------
# DynamoDB Serialization Helpers (float <-> Decimal)
# ---------------------------------------------------------------------------
def to_dynamodb_data(value: Any) -> Any:
    if isinstance(value, float):
        return Decimal(str(round(value, 2)))
    if isinstance(value, dict):
        return {k: to_dynamodb_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_dynamodb_data(v) for v in value]
    return value


def from_dynamodb_data(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, dict):
        return {k: from_dynamodb_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_dynamodb_data(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Local Demo Fallback Store (Local Testing Without AWS Credentials)
# ---------------------------------------------------------------------------
class LocalDemoStore:
    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.movies: dict[str, dict[str, Any]] = {
            m["movie_id"]: enrich_movie_defaults(
                {
                    **m,
                    "booked_seats_by_showtime": {
                        k: list(v) for k, v in m["booked_seats_by_showtime"].items()
                    },
                }
            )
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
        return [enrich_movie_defaults(m) for m in self.movies.values()]

    def get_movie(self, movie_id: str) -> dict[str, Any] | None:
        m = self.movies.get(movie_id)
        return enrich_movie_defaults(m) if m else None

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
    """Seed MovieMagic_Movies with the 10 Pan-Indian blockbusters and migrate old seed rows."""
    global _movies_seeded_flag
    if LOCAL_DEMO_MODE or _movies_seeded_flag:
        return
    try:
        resp = movies_table.scan(ProjectionExpression="movie_id")
        existing_ids = {item["movie_id"] for item in resp.get("Items", []) if "movie_id" in item}

        obsolete_ids = existing_ids - set(SEED_MOVIE_MAP.keys())
        if obsolete_ids:
            logger.info("Removing %d obsolete catalog records from DynamoDB...", len(obsolete_ids))
            with movies_table.batch_writer() as batch:
                for old_id in obsolete_ids:
                    batch.delete_item(Key={"movie_id": old_id})

        missing_movies = [m for m in SEED_MOVIES if m["movie_id"] not in existing_ids]
        if missing_movies:
            logger.info("Seeding %s with %d Pan-Indian movies...", MOVIES_TABLE_NAME, len(missing_movies))
            with movies_table.batch_writer() as batch:
                for movie in missing_movies:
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
    movies = [
        enrich_movie_defaults(from_dynamodb_data(item))
        for item in items
        if item.get("movie_id") in SEED_MOVIE_MAP
    ]
    order_map = {m["movie_id"]: idx for idx, m in enumerate(SEED_MOVIES)}
    return sorted(movies, key=lambda x: order_map.get(x["movie_id"], 999))


def db_get_movie(movie_id: str) -> dict[str, Any] | None:
    if LOCAL_DEMO_MODE:
        return demo_store.get_movie(movie_id)
    ensure_movies_seeded()
    resp = movies_table.get_item(Key={"movie_id": movie_id})
    item = resp.get("Item")
    return enrich_movie_defaults(from_dynamodb_data(item)) if item else None


def db_reserve_seats(movie_id: str, showtime: str, selected_seats: list[str]) -> bool:
    """Atomically reserve seats for a showtime in DynamoDB using ConditionExpression."""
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
    no_overlap_checks = []
    expr_attr_values: dict[str, Any] = {":updated": updated_seats}

    for idx, seat in enumerate(selected_seats):
        placeholder = f":s{idx}"
        expr_attr_values[placeholder] = seat
        no_overlap_checks.append(f"NOT contains(booked_seats_by_showtime.#st, {placeholder})")

    condition_expression = (
        f"(attribute_not_exists(booked_seats_by_showtime.#st)) OR ({' AND '.join(no_overlap_checks)})"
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
# Amazon SNS Notification Helpers (INR ₹)
# ---------------------------------------------------------------------------
def sns_subscribe_user_email(email: str) -> bool:
    if LOCAL_DEMO_MODE:
        logger.info("[LOCAL DEMO SNS] Simulated email subscription for %s", email)
        return True
    if not SNS_TOPIC_ARN:
        return False
    try:
        sns_client.subscribe(
            TopicArn=SNS_TOPIC_ARN,
            Protocol="email",
            Endpoint=email,
            Attributes={"FilterPolicy": f'{{"user_email": ["{email}"]}}'},
        )
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.warning("SNS subscribe failed for %s: %s", email, exc)
        return False


def sns_send_booking_email(booking: dict[str, Any], event_type: str = "CONFIRMED") -> bool:
    seats_str = ", ".join(booking.get("seats", []))
    fmt_label = booking.get("cinema_format", "2D")
    if event_type == "CANCELLED":
        subject = f"Movie Magic Cancellation - {booking['movie_title']} ({booking['booking_id']})"
        message = (
            f"Hello {booking['user_name']},\n\n"
            f"Your Movie Magic booking has been cancelled.\n\n"
            f"Booking ID : {booking['booking_id']}\n"
            f"Movie      : {booking['movie_title']} ({booking.get('language', '')} • {fmt_label})\n"
            f"Theater    : {booking['theater_name']} ({booking['location']})\n"
            f"Showtime   : {booking['showtime']} IST\n"
            f"Seats      : {seats_str}\n"
            f"Refund Amt : ₹{booking['total_amount']:.2f}\n\n"
            f"We hope to welcome you back to the cinema soon!\n"
            f"— Movie Magic Pan-Indian Cinema Hub"
        )
    else:
        subject = f"Movie Magic E-Ticket Confirmed - {booking['movie_title']}"
        message = (
            f"Hello {booking['user_name']},\n\n"
            f"Lights, camera, action! Your Pan-Indian cinema tickets are confirmed.\n\n"
            f"========================================\n"
            f"  MOVIE MAGIC OFFICIAL E-TICKET\n"
            f"========================================\n"
            f"Booking ID : {booking['booking_id']}\n"
            f"Movie      : {booking['movie_title']} ({booking.get('language', '')} • {fmt_label})\n"
            f"City       : {booking['location']}\n"
            f"Theater    : {booking['theater_name']}\n"
            f"Showtime   : {booking['showtime']} IST\n"
            f"Seats      : {seats_str} ({booking['seat_count']} ticket(s))\n"
            f"Total Paid : ₹{booking['total_amount']:.2f} (incl. GST & Conv. Fee)\n"
            f"Payment    : {booking.get('payment_method', 'UPI')}\n"
            f"Booked At  : {booking['booked_at']}\n"
            f"========================================\n\n"
            f"Present your Booking ID at the theater kiosk or scan your digital pass.\n"
            f"— Movie Magic Pan-Indian Cinema Hub"
        )

    if LOCAL_DEMO_MODE:
        logger.info("[LOCAL DEMO SNS] Email (%s) to %s:\n%s", event_type, booking["user_email"], message)
        return True

    if not SNS_TOPIC_ARN:
        return False

    try:
        sns_client.publish(
            TopicArn=SNS_TOPIC_ARN,
            Subject=subject[:100],
            Message=message,
            MessageAttributes={
                "user_email": {"DataType": "String", "StringValue": booking["user_email"]},
                "booking_id": {"DataType": "String", "StringValue": booking["booking_id"]},
                "event_type": {"DataType": "String", "StringValue": event_type},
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
            flash("Please sign in to select seats, book tickets, or view your passes.", "warning")
            return redirect(url_for("login", next=request.full_path))
        return view_func(*args, **kwargs)

    return wrapped


@app.context_processor
def inject_global_context() -> dict[str, Any]:
    booking_count = 0
    if "user_email" in session:
        try:
            booking_count = len(db_list_user_bookings(session["user_email"]))
        except Exception:
            booking_count = 0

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
        "currency_symbol": "₹",
        "user_booking_count": booking_count,
        "cities": CITIES,
    }


# ---------------------------------------------------------------------------
# Movie Filtering & Poster Cache Helpers
# ---------------------------------------------------------------------------
def filter_movies(
    movies: list[dict[str, Any]],
    query: str,
    language: str = "ALL",
) -> list[dict[str, Any]]:
    q = query.strip().lower()
    lang = language.strip()
    filtered = []
    for m in movies:
        if lang and lang.upper() != "ALL":
            if lang not in m.get("languages", []):
                continue
        if q:
            haystack = " ".join(
                [
                    m.get("title", ""),
                    m.get("cast", ""),
                    m.get("director", ""),
                    m.get("industry", ""),
                    " ".join(m.get("genres", [])),
                    " ".join(m.get("languages", [])),
                ]
            ).lower()
            if q not in haystack:
                continue
        filtered.append(m)
    return filtered


def _poster_cache_filename(poster_file: str) -> str:
    try:
        decoded = urllib.parse.unquote(poster_file)
    except Exception:
        decoded = poster_file
    encoded = urllib.parse.quote(decoded, safe="._-")
    return encoded.replace("%", "_") + ".img"


def build_fallback_poster_svg(movie: dict[str, Any]) -> bytes:
    title = html.escape(movie.get("title", "Movie Magic"))
    ind = html.escape(movie.get("industry", "Pan-India"))
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="400" height="600" viewBox="0 0 400 600">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#1b1440"/>
      <stop offset="55%" stop-color="#4c0d24"/>
      <stop offset="100%" stop-color="#0b0f1f"/>
    </linearGradient>
  </defs>
  <rect width="400" height="600" fill="url(#g)"/>
  <circle cx="200" cy="220" r="105" fill="rgba(245,196,81,0.14)" stroke="#f5c451" stroke-width="2"/>
  <text x="200" y="232" text-anchor="middle" fill="#f5c451" font-family="Georgia,serif" font-size="44" font-weight="bold">&#9733;</text>
  <text x="200" y="395" text-anchor="middle" fill="#ffffff" font-family="Georgia,serif" font-size="22" font-weight="bold">{title}</text>
  <text x="200" y="432" text-anchor="middle" fill="#94a3b8" font-family="sans-serif" font-size="14">{ind}</text>
</svg>"""
    return svg.encode("utf-8")


_memory_poster_cache: dict[str, tuple[bytes, str]] = {}


def _serve_poster_file(poster_file: str, fallback_movie: dict[str, Any] | None = None) -> Response:
    if not poster_file:
        if fallback_movie:
            return Response(build_fallback_poster_svg(fallback_movie), mimetype="image/svg+xml")
        return Response(status=404)

    cache_name = _poster_cache_filename(poster_file)
    if cache_name in _memory_poster_cache:
        data, ctype = _memory_poster_cache[cache_name]
        return Response(data, mimetype=ctype, headers={"Cache-Control": "public, max-age=86400"})

    cache_path = POSTER_CACHE_DIR / cache_name
    ctype_guess = "image/png" if poster_file.lower().endswith(".png") else "image/jpeg"
    if cache_path.is_file() and cache_path.stat().st_size > 0:
        data = cache_path.read_bytes()
        _memory_poster_cache[cache_name] = (data, ctype_guess)
        return Response(data, mimetype=ctype_guess, headers={"Cache-Control": "public, max-age=86400"})

    try:
        decoded = urllib.parse.unquote(poster_file)
        encoded = urllib.parse.quote(decoded, safe="/()._-")
        wiki_url = f"https://en.wikipedia.org/wiki/Special:FilePath/{encoded}?width=600"
        req = urllib.request.Request(
            wiki_url,
            headers={
                "User-Agent": "MovieMagicPanIndiaCinema/2.0 (Educational Flask App)",
                "Accept": "image/*,*/*;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            img_bytes = resp.read()
            ctype = resp.headers.get("Content-Type", ctype_guess)
            if img_bytes and ctype.startswith("image/"):
                _memory_poster_cache[cache_name] = (img_bytes, ctype)
                try:
                    cache_path.write_bytes(img_bytes)
                except OSError:
                    pass
                return Response(img_bytes, mimetype=ctype, headers={"Cache-Control": "public, max-age=86400"})
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("Poster fetch fallback for %s: %s", poster_file, exc)

    if fallback_movie:
        return Response(
            build_fallback_poster_svg(fallback_movie),
            mimetype="image/svg+xml",
            headers={"Cache-Control": "public, max-age=300"},
        )
    return Response(status=404)


@app.route("/poster/<movie_id>")
def poster_proxy(movie_id: str):
    movie = SEED_MOVIE_MAP.get(movie_id) or db_get_movie(movie_id)
    if not movie:
        return Response(status=404)
    return _serve_poster_file(movie.get("poster_file", ""), movie)


@app.route("/api/poster")
def api_poster_proxy():
    file_param = request.args.get("file", "")
    movie = next((m for m in SEED_MOVIES if m["poster_file"] == file_param), None)
    return _serve_poster_file(file_param, movie)


# ---------------------------------------------------------------------------
# Web Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    query = request.args.get("q", "")
    language = request.args.get("language", "ALL")
    default_city = session.get("preferred_location") or "Hyderabad"
    active_city = request.args.get("city", default_city)
    if active_city not in INDIAN_THEATERS_BY_CITY:
        active_city = "Hyderabad"

    aws_error = None
    try:
        all_movies = db_list_movies()
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        logger.error("DynamoDB error loading movies: %s", exc)
        all_movies = [enrich_movie_defaults(m) for m in SEED_MOVIES]
        aws_error = (
            "Unable to connect to Amazon DynamoDB. Showing cached Pan-Indian catalog; "
            f"verify IAM Role, table '{MOVIES_TABLE_NAME}', and region '{AWS_REGION}'."
        )

    city_theaters = INDIAN_THEATERS_BY_CITY[active_city]
    city_multiplier = float(city_theaters[0]["multiplier"])

    movies = filter_movies(all_movies, query, language)
    silver_prices = []
    gold_prices = []
    platinum_prices = []

    for m in movies:
        tiers = compute_city_tiers(m, city_multiplier)
        m["display_rates"] = tiers
        silver_prices.append(tiers["silver"])
        gold_prices.append(tiers["gold"])
        platinum_prices.append(tiers["platinum"])

    # Compute city tier ranges across full catalog for hero legend
    all_tiers = [compute_city_tiers(m, city_multiplier) for m in all_movies]
    tier_legend = {
        "silver_min": min(t["silver"] for t in all_tiers) if all_tiers else 150,
        "silver_max": max(t["silver"] for t in all_tiers) if all_tiers else 190,
        "gold_min": min(t["gold"] for t in all_tiers) if all_tiers else 240,
        "gold_max": max(t["gold"] for t in all_tiers) if all_tiers else 320,
        "platinum_min": min(t["platinum"] for t in all_tiers) if all_tiers else 390,
        "platinum_max": max(t["platinum"] for t in all_tiers) if all_tiers else 550,
    }

    return render_template(
        "index.html",
        movies=movies,
        all_movies_count=len(all_movies),
        active_city=active_city,
        active_language=language,
        active_query=query,
        languages=PAN_INDIAN_LANGUAGES,
        theaters_by_city=INDIAN_THEATERS_BY_CITY,
        tier_legend=tier_legend,
        server_info=get_ist_details(),
        aws_error=aws_error,
    )


@app.route("/api/server-info")
def api_server_info():
    return jsonify(
        {
            "status": "ONLINE",
            **get_ist_details(),
            "cities": CITIES,
            "totalMovies": len(SEED_MOVIES),
        }
    )


@app.route("/api/movies")
def api_movies():
    query = request.args.get("q", "")
    language = request.args.get("language", "ALL")
    all_movies = db_list_movies()
    movies = filter_movies(all_movies, query, language)
    return jsonify({"server": get_ist_details(), "movies": movies})


@app.route("/api/theaters")
def api_theaters():
    city = request.args.get("city", "Hyderabad")
    if city not in INDIAN_THEATERS_BY_CITY:
        city = "Hyderabad"
    return jsonify({"city": city, "theaters": INDIAN_THEATERS_BY_CITY[city]})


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

    default_city = session.get("preferred_location") or "Hyderabad"
    selected_city, selected_theater_obj, city_theaters = resolve_city_and_theater(
        requested_city=request.args.get("city", default_city),
        requested_theater_id=request.args.get("theater_id"),
        requested_theater_name=request.args.get("theater"),
    )

    showtimes = selected_theater_obj["showtimes"]
    selected_showtime = request.args.get("showtime", showtimes[0])
    if selected_showtime not in showtimes:
        selected_showtime = showtimes[0]

    format_options = movie.get("formats", ["2D", "IMAX 2D", "Dolby Atmos"])
    selected_format = request.args.get("format", format_options[0])
    if selected_format not in format_options:
        selected_format = format_options[0]

    language_options = movie.get("languages", ["Telugu", "Hindi"])
    selected_language = request.args.get("language", language_options[0])
    if selected_language not in language_options:
        selected_language = language_options[0]

    seat_grid, tiers = build_seat_grid(movie, selected_showtime, selected_theater_obj)
    booked_count = sum(1 for row in seat_grid for seat in row["seats"] if seat["booked"])
    total_seats = len(SEAT_ROWS) * SEATS_PER_ROW
    available_count = total_seats - booked_count

    return render_template(
        "movie_detail.html",
        movie=movie,
        selected_city=selected_city,
        city_theaters=city_theaters,
        selected_theater=selected_theater_obj,
        showtimes=showtimes,
        selected_showtime=selected_showtime,
        format_options=format_options,
        selected_format=selected_format,
        language_options=language_options,
        selected_language=selected_language,
        seat_grid=seat_grid,
        tiers=tiers,
        available_count=available_count,
        total_seats=total_seats,
        convenience_fee_per_ticket=CONVENIENCE_FEE_PER_TICKET,
    )


@app.route("/book/<movie_id>", methods=["POST"])
@login_required
def book_tickets(movie_id: str):
    showtime = request.form.get("showtime", "").strip()
    selected_format = request.form.get("cinema_format", "2D").strip()
    selected_theater_id = request.form.get("theater_id", "").strip()
    selected_theater_name = request.form.get("theater_name", "").strip()
    selected_city = request.form.get("city", "Hyderabad").strip()
    selected_language = request.form.get("selected_language", "").strip()
    payment_method = request.form.get("payment_method", "UPI (GPay / PhonePe / BHIM)").strip()
    raw_seats = request.form.get("selected_seats", "").strip()
    selected_seats = sorted({s.strip().upper() for s in raw_seats.split(",") if s.strip()})

    if not selected_seats:
        flash("Please select at least one seat in the 3D auditorium.", "warning")
        return redirect(url_for("movie_detail", movie_id=movie_id, showtime=showtime, city=selected_city))

    valid_seat_ids = {f"{r}{n}" for r in SEAT_ROWS for n in range(1, SEATS_PER_ROW + 1)}
    if any(s not in valid_seat_ids for s in selected_seats):
        flash("Invalid seat selection detected.", "danger")
        return redirect(url_for("movie_detail", movie_id=movie_id, showtime=showtime, city=selected_city))

    try:
        movie = db_get_movie(movie_id)
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        flash(f"Unable to reach DynamoDB: {exc}", "danger")
        return redirect(url_for("index"))

    if not movie:
        flash("Movie not found.", "warning")
        return redirect(url_for("index"))

    resolved_city, theater_obj, _ = resolve_city_and_theater(
        requested_city=selected_city,
        requested_theater_id=selected_theater_id,
        requested_theater_name=selected_theater_name,
    )

    if showtime not in theater_obj["showtimes"]:
        showtime = theater_obj["showtimes"][0]

    try:
        reserved = db_reserve_seats(movie_id, showtime, selected_seats)
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        flash(f"Error reserving seats in DynamoDB: {exc}", "danger")
        return redirect(
            url_for("movie_detail", movie_id=movie_id, showtime=showtime, city=resolved_city, theater_id=theater_obj["id"])
        )

    if not reserved:
        flash(
            "One or more of your selected seats were just booked by another guest. Please choose different seats.",
            "danger",
        )
        return redirect(
            url_for("movie_detail", movie_id=movie_id, showtime=showtime, city=resolved_city, theater_id=theater_obj["id"])
        )

    pricing = calculate_indian_pricing(movie, theater_obj, selected_seats)
    booking_id = f"INMM-{uuid.uuid4().hex[:6].upper()}"
    booked_at = datetime.now(IST_TZ).strftime("%d %b %Y, %I:%M %p IST")

    booking_item = {
        "booking_id": booking_id,
        "user_email": session["user_email"],
        "user_name": session["user_name"],
        "movie_id": movie_id,
        "movie_title": movie["title"],
        "poster_theme": movie.get("poster_theme", "cosmic-gold"),
        "cinema_format": selected_format or movie["formats"][0],
        "language": selected_language or movie["language"],
        "location": resolved_city,
        "theater_id": theater_obj["id"],
        "theater_name": theater_obj["name"],
        "theater_screen": theater_obj["screen"],
        "showtime": showtime,
        "seats": selected_seats,
        "seat_count": len(selected_seats),
        "ticket_subtotal": float(pricing["ticketSubtotal"]),
        "gst_amount": float(pricing["gstTotal"]),
        "convenience_total": float(pricing["convenienceTotal"]),
        "total_amount": float(pricing["grandTotal"]),
        "payment_method": payment_method,
        "currency": "INR",
        "status": "CONFIRMED",
        "booked_at": booked_at,
    }

    try:
        db_create_booking(booking_item)
    except (ClientError, NoCredentialsError, BotoCoreError) as exc:
        db_release_seats(movie_id, showtime, selected_seats)
        flash(f"Could not save booking record: {exc}", "danger")
        return redirect(
            url_for("movie_detail", movie_id=movie_id, showtime=showtime, city=resolved_city, theater_id=theater_obj["id"])
        )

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
    return render_template("booking_confirmation.html", booking=booking, sns_sent=sns_sent)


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
        preferred_location = request.form.get("preferred_location", "Hyderabad").strip()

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
            "preferred_location": preferred_location if preferred_location in CITIES else "Hyderabad",
            "sns_subscribed": False,
            "created_at": datetime.now(IST_TZ).strftime("%d %b %Y, %I:%M %p IST"),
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
        session["preferred_location"] = user_item["preferred_location"]

        if sns_subscribed and not LOCAL_DEMO_MODE:
            flash(
                f"Welcome to Movie Magic, {full_name}! Check {email} to confirm your Amazon SNS email subscription.",
                "success",
            )
        else:
            flash(f"Welcome to Movie Magic, {full_name}! Your Pan-Indian VIP pass is active.", "success")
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
        session["preferred_location"] = user.get("preferred_location", "Hyderabad")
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
    status: dict[str, Any] = {
        "status": "healthy",
        "service": "movie-magic-pan-india",
        "currency": "INR",
        "mode": "local_demo" if LOCAL_DEMO_MODE else "aws_dynamodb_sns",
        "region": AWS_REGION,
        "server": get_ist_details(),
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
