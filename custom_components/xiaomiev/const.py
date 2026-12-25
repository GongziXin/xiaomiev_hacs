"""Configuration and supported vehicle fields."""

DOMAIN = "xiaomiev"
CLOUD = "cloud"
MATE = "mate"
DEFAULT_INTERVAL = 120
CONTROL_OPTIONS = {
    "ac": "climate",
    "target_temp": "climate",
    "defrost": "climate_extras",
    "max_cooling": "climate_extras",
    "max_heating": "climate_extras",
    "flash": "locate",
    "horn": "locate",
    "windows": "windows",
    "unlocked": "door_lock",
    "trunk": "power_trunk",
    "remote_start": "remote_start",
}
CLOUD_OPTIONS = ("gps", *dict.fromkeys(CONTROL_OPTIONS.values()))
MATE_OPTIONS = ("charge_cost", "assistant")
WINDOWS = ("window_fl", "window_fr", "window_rl", "window_rr")
WINDOW_MODES = {"closed": 0, "vent": 1, "open": 8}
TRUNK_STATES = (
    "closed",
    "partial",
    "closing",
    "stopped_closing",
    "stopped_opening",
    "opening",
    "open",
)

TYRES = ("front_left", "front_right", "rear_left", "rear_right")
COMMON = ("battery", "range", "odometer", "inside_temp", *TYRES, "parking")
MATE_FIELDS = {
    "battery": "batteryLevel",
    "range": "remainingRange",
    "dynamic_range": "dynamicRange",
    "odometer": "totalMileage",
    "inside_temp": "insideTemp",
    "front_left": "driverTyrePressureValue",
    "front_right": "passengerTyrePressureValue",
    "rear_left": "rearLeftTyrePressureValue",
    "rear_right": "rearRightTyrePressureValue",
    "parking": "parkingSpotNumber",
    "charging": "charging",
    "sentry": "sentryModeEnabled",
}
IIDS = {
    "battery": "4.4.1",
    "range": "4.4.3",
    "odometer": "13.2.1",
    "inside_temp": "7.2.1",
    "front_left": "9.1.1",
    "front_right": "9.2.1",
    "rear_left": "9.3.1",
    "rear_right": "9.4.1",
    "pressure_unit": "9.5.1",
    "gear": "13.6.1",
    "unlocked": "2.1.3",
    "trunk": "2.8.3",
    "ac": "7.1.1",
    "defrost": "7.1.4",
    "max_cooling": "7.7.13",
    "max_heating": "7.7.12",
    "remote_start": "13.11.4",
    "last_start": "13.11.5",
    "target_temp": "7.2.3",
    "window_fl": "5.1.1",
    "window_fr": "5.2.1",
    "window_rl": "5.3.1",
    "window_rr": "5.4.1",
}
GPS = {"latitude": "13.1.10", "longitude": "13.1.9", "coordinate_type": "13.1.8"}
