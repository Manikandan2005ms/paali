"""Live forecast from Open-Meteo (free, no key). Used by the 4 PM scheduled check."""

import json
import urllib.request
from datetime import date, timedelta
from urllib.parse import urlencode


def fetch_night(latitude, longitude, evening: str):
    """Hourly temperatures from 16:00 on `evening` to 08:00 the next morning."""
    morning = (date.fromisoformat(evening) + timedelta(days=1)).isoformat()
    query = urlencode({
        "latitude": latitude, "longitude": longitude, "hourly": "temperature_2m",
        "start_date": evening, "end_date": morning, "timezone": "Asia/Kolkata",
    })
    url = f"https://api.open-meteo.com/v1/forecast?{query}"
    with urllib.request.urlopen(url, timeout=10) as response:
        hourly = json.load(response)["hourly"]
    first, last = f"{evening}T16:00", f"{morning}T08:00"
    return [
        {"time": stamp[11:], "tempC": temp}
        for stamp, temp in zip(hourly["time"], hourly["temperature_2m"])
        if first <= stamp <= last and temp is not None
    ]
