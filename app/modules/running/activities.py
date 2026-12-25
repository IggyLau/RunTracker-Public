"""Names for non-running activities on the calendar. Pure: no I/O."""
from __future__ import annotations

LABELS = {
    "cycling": "Cycling", "road_biking": "Road cycling", "mountain_biking": "Mountain biking",
    "gravel_cycling": "Gravel cycling", "indoor_cycling": "Indoor cycling", "virtual_ride": "Virtual ride",
    "cyclocross": "Cyclocross", "track_cycling": "Track cycling", "recumbent_cycling": "Recumbent cycling",
    "downhill_biking": "Downhill biking", "bmx": "BMX", "hand_cycling": "Hand cycling",
    "indoor_hand_cycling": "Indoor hand cycling", "e_bike_fitness": "E-bike", "e_bike_mountain": "E-mountain bike",
    "walking": "Walking", "casual_walking": "Casual walk", "speed_walking": "Speed walking", "hiking": "Hiking",
    "strength_training": "Strength training", "indoor_cardio": "Cardio", "hiit": "HIIT", "yoga": "Yoga",
    "pilates": "Pilates", "stair_climbing": "Stair climbing", "elliptical": "Elliptical", "rowing": "Rowing",
    "indoor_rowing": "Indoor rowing", "lap_swimming": "Pool swim", "open_water_swimming": "Open water swim",
    "swimming": "Swimming", "rock_climbing": "Rock climbing", "indoor_climbing": "Indoor climbing",
    "bouldering": "Bouldering", "tennis": "Tennis", "pickleball": "Pickleball", "soccer": "Soccer",
    "basketball": "Basketball", "golf": "Golf", "resort_skiing": "Skiing", "backcountry_skiing": "Backcountry skiing",
    "cross_country_skiing": "Cross-country skiing", "snowboarding": "Snowboarding", "kayaking": "Kayaking",
    "stand_up_paddleboarding": "Stand-up paddleboarding", "surfing": "Surfing", "multi_sport": "Multisport",
    "breathwork": "Breathwork", "motorcycling": "Motorcycling", "other": "Activity",
}
CYCLING_TYPES = frozenset({
    "cycling", "road_biking", "mountain_biking", "gravel_cycling", "indoor_cycling", "virtual_ride", "cyclocross",
    "track_cycling", "recumbent_cycling", "downhill_biking", "bmx", "hand_cycling", "indoor_hand_cycling",
    "e_bike_fitness", "e_bike_mountain",
})
AEROBIC_ZONE_HR = 115  # a ride averaging above this counts as aerobic training


def label(a: dict) -> str:
    key = a.get("sport_type") or ""
    hr = a.get("average_heartrate")
    if key in CYCLING_TYPES and hr is not None and hr > AEROBIC_ZONE_HR:
        return "Aerobic zone training"
    if key in LABELS:
        return LABELS[key]
    text = key.replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else "Activity"


def duration(a: dict) -> str:
    """"45 min" or "1h 05m"; empty when Garmin gave no duration."""
    secs = a.get("moving_time")
    if not secs:
        return ""
    mins = max(1, int(secs / 60 + 0.5))
    return f"{mins // 60}h {mins % 60:02d}m" if mins >= 60 else f"{mins} min"


def summary(a: dict) -> str:
    """Duration, plus distance when there is one."""
    dist = a.get("distance") or 0
    km = (f"{dist / 1000:.1f} km" if dist >= 1000 else f"{round(dist)} m") if dist > 0 else ""
    return " · ".join(p for p in (duration(a), km) if p)
