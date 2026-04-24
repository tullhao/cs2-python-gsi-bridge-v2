import json
import threading
import time
from typing import Any

from flask import Flask, jsonify, request
import paho.mqtt.client as mqtt

OPTIONS_PATH = "/data/options.json"


def load_options() -> dict[str, Any]:
    defaults = {
        "mqtt_host": "core-mosquitto",
        "mqtt_port": 1883,
        "mqtt_username": "",
        "mqtt_password": "",
        "mqtt_base_topic": "cs2_bridge",
        "discovery_prefix": "homeassistant",
        "publish_discovery": True,
    }
    try:
        with open(OPTIONS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            defaults.update(data)
    except FileNotFoundError:
        print("No /data/options.json found, using defaults", flush=True)
    except Exception as e:
        print(f"Failed reading options: {e}", flush=True)
    return defaults


OPTIONS = load_options()
BASE = OPTIONS["mqtt_base_topic"].rstrip("/")
DISCOVERY = OPTIONS["discovery_prefix"].rstrip("/")
DEVICE_ID = "cs2_gsi_bridge"
DEVICE_NAME = "CS2 GSI Bridge"

client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
if OPTIONS.get("mqtt_username"):
    client.username_pw_set(OPTIONS.get("mqtt_username"), OPTIONS.get("mqtt_password", ""))

_connected = False
_state_lock = threading.Lock()
_latest_state: dict[str, Any] = {}
_pulse_state = "OFF"
_last_pulse_publish = None
_last_color_publish = None
_last_mode_publish = None


# ---------- MQTT ----------

def on_connect(c, userdata, flags, reason_code, properties=None):
    global _connected
    _connected = reason_code == 0
    print(f"MQTT connected: {reason_code}", flush=True)
    if _connected and OPTIONS.get("publish_discovery", True):
        publish_discovery()


def on_disconnect(c, userdata, flags, reason_code, properties=None):
    global _connected
    _connected = False
    print(f"MQTT disconnected: {reason_code}", flush=True)


client.on_connect = on_connect
client.on_disconnect = on_disconnect


def mqtt_loop():
    while True:
        try:
            client.connect(OPTIONS["mqtt_host"], int(OPTIONS["mqtt_port"]), 60)
            client.loop_forever(retry_first_connection=True)
        except Exception as e:
            print(f"MQTT loop error: {e}", flush=True)
            time.sleep(5)


def publish(topic: str, payload: Any, retain: bool = False):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    client.publish(topic, text, qos=1, retain=retain)


def publish_if_changed(topic: str, payload: Any, retain: bool = False):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    global _last_pulse_publish, _last_color_publish, _last_mode_publish
    # simple caching for the frequently changing light topics only
    if topic.endswith("/light/pulse"):
        if _last_pulse_publish == text:
            return
        _last_pulse_publish = text
    elif topic.endswith("/light/color"):
        if _last_color_publish == text:
            return
        _last_color_publish = text
    elif topic.endswith("/light/mode"):
        if _last_mode_publish == text:
            return
        _last_mode_publish = text
    publish(topic, text, retain=retain)


# ---------- Discovery ----------

def publish_sensor(object_id: str, name: str, state_topic: str, icon: str, unit: str | None = None):
    payload = {
        "name": name,
        "unique_id": f"{DEVICE_ID}_{object_id}",
        "state_topic": state_topic,
        "icon": icon,
        "device": {
            "identifiers": [DEVICE_ID],
            "name": DEVICE_NAME,
            "manufacturer": "OpenAI",
            "model": "CS2 GSI MQTT Bridge (Python)",
        },
    }
    if unit:
        payload["unit_of_measurement"] = unit
    publish(f"{DISCOVERY}/sensor/{DEVICE_ID}/{object_id}/config", payload, retain=True)


def publish_binary_sensor(object_id: str, name: str, state_topic: str, payload_on: str, payload_off: str, icon: str):
    payload = {
        "name": name,
        "unique_id": f"{DEVICE_ID}_{object_id}",
        "state_topic": state_topic,
        "payload_on": payload_on,
        "payload_off": payload_off,
        "icon": icon,
        "device": {
            "identifiers": [DEVICE_ID],
            "name": DEVICE_NAME,
            "manufacturer": "OpenAI",
            "model": "CS2 GSI MQTT Bridge (Python)",
        },
    }
    publish(f"{DISCOVERY}/binary_sensor/{DEVICE_ID}/{object_id}/config", payload, retain=True)


def publish_discovery():
    # Core timing + bomb
    publish_sensor("bomb_state", "Bomb State", f"{BASE}/bomb/state", "mdi:bomb")
    publish_sensor("bomb_countdown", "Bomb Countdown", f"{BASE}/bomb/countdown", "mdi:timer-outline", "s")
    publish_sensor("round_phase", "Round Phase", f"{BASE}/round/phase", "mdi:flag-outline")
    publish_sensor("phase_name", "Phase Name", f"{BASE}/phase/name", "mdi:timeline-clock")
    publish_sensor("phase_time_left", "Phase Time Left", f"{BASE}/phase/time_left", "mdi:timer-sand", "s")
    publish_sensor("blink_interval_ms", "Blink Interval", f"{BASE}/light/blink_interval_ms", "mdi:lightbulb-auto", "ms")
    publish_sensor("recommended_color", "Recommended Color", f"{BASE}/light/recommended_color", "mdi:palette")
    publish_sensor("light_mode", "Light Mode", f"{BASE}/light/mode", "mdi:lightbulb-group")
    publish_sensor("light_color", "Light Color", f"{BASE}/light/color", "mdi:palette")
    publish_binary_sensor("light_pulse", "Light Pulse", f"{BASE}/light/pulse", "ON", "OFF", "mdi:lightbulb-on-outline")

    # Useful player/map states
    publish_sensor("player_activity", "Player Activity", f"{BASE}/player/activity", "mdi:account")
    publish_sensor("player_team", "Player Team", f"{BASE}/player/team", "mdi:account-group")
    publish_sensor("player_health", "Player Health", f"{BASE}/player/health", "mdi:heart", "hp")
    publish_sensor("player_armor", "Player Armor", f"{BASE}/player/armor", "mdi:shield", "armor")
    publish_sensor("player_flashed", "Player Flashed", f"{BASE}/player/flashed", "mdi:flash", "%")
    publish_sensor("player_smoked", "Player Smoked", f"{BASE}/player/smoked", "mdi:smoke", "%")
    publish_sensor("player_burning", "Player Burning", f"{BASE}/player/burning", "mdi:fire", "%")
    publish_sensor("player_money", "Player Money", f"{BASE}/player/money", "mdi:cash")
    publish_sensor("map_name", "Map Name", f"{BASE}/map/name", "mdi:map")
    publish_sensor("map_mode", "Map Mode", f"{BASE}/map/mode", "mdi:map-legend")
    publish_sensor("map_round", "Map Round", f"{BASE}/map/round", "mdi:numeric")


# ---------- Helpers ----------

def deep_get(data: dict, *keys, default=None):
    cur = data
    for key in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(key)
        if cur is None:
            return default
    return cur


def to_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except Exception:
        return default


def sanitize_topic_part(value: str) -> str:
    out = []
    for ch in value.lower():
        if ch.isalnum() or ch in ["_", "-"]:
            out.append(ch)
        else:
            out.append("_")
    return "".join(out).strip("_")


def flatten_to_topics(prefix: str, value: Any) -> dict[str, str]:
    result: dict[str, str] = {}

    def _walk(path: str, val: Any):
        if isinstance(val, dict):
            for k, v in val.items():
                key = sanitize_topic_part(str(k))
                _walk(f"{path}/{key}" if path else key, v)
        elif isinstance(val, list):
            for idx, v in enumerate(val):
                _walk(f"{path}/{idx}", v)
        else:
            if val is None:
                result[f"{prefix}/{path}"] = ""
            elif isinstance(val, bool):
                result[f"{prefix}/{path}"] = "true" if val else "false"
            else:
                result[f"{prefix}/{path}"] = str(val)

    _walk("", value)
    return result


def calc_blink_interval_ms(bomb_countdown: float) -> int:
    # Approximation tuned for HA light effects: starts a bit earlier/longer, then accelerates.
    if bomb_countdown <= 0:
        return 0
    if bomb_countdown > 35:
        return 950
    if bomb_countdown > 30:
        return 900
    if bomb_countdown > 25:
        return 820
    if bomb_countdown > 20:
        return 720
    if bomb_countdown > 15:
        return 610
    if bomb_countdown > 12:
        return 520
    if bomb_countdown > 9:
        return 430
    if bomb_countdown > 7:
        return 340
    if bomb_countdown > 5:
        return 260
    if bomb_countdown > 3:
        return 190
    return 140


def derive_light_state(data: dict[str, Any]) -> dict[str, Any]:
    round_phase = str(deep_get(data, "round", "phase", default="") or "")
    phase_name = str(deep_get(data, "map", "phase", default="") or "")
    bomb_state = str(deep_get(data, "bomb", "state", default=deep_get(data, "round", "bomb", default="")) or "")
    bomb_countdown = to_float(deep_get(data, "bomb", "countdown", default=0))
    flashed = to_float(deep_get(data, "player", "state", "flashed", default=0))
    burning = to_float(deep_get(data, "player", "state", "burning", default=0))
    smoked = to_float(deep_get(data, "player", "state", "smoked", default=0))

    light_mode = "steady"
    light_color = "white"
    blink_interval_ms = 0

    if bomb_state.lower() == "planted":
        light_mode = "blink"
        light_color = "red"
        blink_interval_ms = calc_blink_interval_ms(bomb_countdown)
    elif bomb_state.lower() == "defused":
        light_mode = "flash"
        light_color = "blue"
    elif bomb_state.lower() == "exploded":
        light_mode = "steady"
        light_color = "red"
    elif flashed > 0:
        light_mode = "flash"
        light_color = "flash_white"
    elif burning > 0:
        light_mode = "steady"
        light_color = "orange_red"
    elif smoked > 0:
        light_mode = "steady"
        light_color = "dim_white"
    elif round_phase.lower() == "freezetime" or phase_name.lower() == "freezetime":
        light_mode = "steady"
        light_color = "white"

    return {
        "mode": light_mode,
        "color": light_color,
        "blink_interval_ms": blink_interval_ms,
    }


# ---------- Pulse engine ----------

def pulse_worker():
    global _pulse_state
    next_flip = time.monotonic()

    while True:
        time.sleep(0.02)
        with _state_lock:
            data = dict(_latest_state)

        if not data:
            publish_if_changed(f"{BASE}/light/pulse", "OFF", retain=False)
            continue

        derived = derive_light_state(data)
        mode = derived["mode"]
        color = derived["color"]
        blink_interval = int(derived["blink_interval_ms"])

        publish_if_changed(f"{BASE}/light/mode", mode, retain=True)
        publish_if_changed(f"{BASE}/light/color", color, retain=True)
        publish_if_changed(f"{BASE}/light/recommended_color", color, retain=True)
        publish_if_changed(f"{BASE}/light/blink_interval_ms", str(blink_interval), retain=True)

        now = time.monotonic()

        if mode == "blink" and blink_interval > 0:
            on_ms = 220 if blink_interval >= 700 else 180 if blink_interval >= 450 else 130 if blink_interval >= 260 else 100
            off_ms = max(60, blink_interval - on_ms)
            current_span = on_ms / 1000.0 if _pulse_state == "OFF" else off_ms / 1000.0
            if now >= next_flip:
                _pulse_state = "ON" if _pulse_state == "OFF" else "OFF"
                publish_if_changed(f"{BASE}/light/pulse", _pulse_state, retain=False)
                next_flip = now + current_span
        else:
            if _pulse_state != "OFF":
                _pulse_state = "OFF"
                publish_if_changed(f"{BASE}/light/pulse", _pulse_state, retain=False)
            next_flip = now


# ---------- Flask app ----------
app = Flask(__name__)


@app.post("/")
def ingest_root():
    return ingest()


@app.post("/gsi")
def ingest_gsi():
    return ingest()


def ingest():
    data = request.get_json(silent=True) or {}
    with _state_lock:
        _latest_state.clear()
        _latest_state.update(data)

    round_phase = deep_get(data, "round", "phase", default="")
    round_bomb = deep_get(data, "round", "bomb", default="")
    phase_name = deep_get(data, "map", "phase", default="")
    phase_time_left = to_float(deep_get(data, "phase_countdowns", "phase_ends_in", default=0))
    bomb_state = deep_get(data, "bomb", "state", default=round_bomb)
    bomb_countdown = to_float(deep_get(data, "bomb", "countdown", default=0))
    player_activity = deep_get(data, "player", "activity", default="")
    player_team = deep_get(data, "player", "team", default="")
    player_health = deep_get(data, "player", "state", "health", default=0)
    player_armor = deep_get(data, "player", "state", "armor", default=0)
    player_flashed = to_float(deep_get(data, "player", "state", "flashed", default=0))
    player_smoked = to_float(deep_get(data, "player", "state", "smoked", default=0))
    player_burning = to_float(deep_get(data, "player", "state", "burning", default=0))
    player_money = deep_get(data, "player", "state", "money", default=0)
    map_name = deep_get(data, "map", "name", default="")
    map_mode = deep_get(data, "map", "mode", default="")
    map_round = deep_get(data, "map", "round", default=0)

    derived = derive_light_state(data)

    # Raw payloads and flattened leaf states (all states)
    publish(f"{BASE}/state/raw", data)
    for topic, value in flatten_to_topics(f"{BASE}/state", data).items():
        publish(topic, value)

    # Selected stable topics with discovery
    publish(f"{BASE}/round/phase", round_phase)
    publish(f"{BASE}/round/bomb", round_bomb)
    publish(f"{BASE}/phase/name", phase_name)
    publish(f"{BASE}/phase/time_left", phase_time_left)
    publish(f"{BASE}/bomb/state", bomb_state)
    publish(f"{BASE}/bomb/countdown", bomb_countdown)
    publish(f"{BASE}/player/activity", player_activity)
    publish(f"{BASE}/player/team", player_team)
    publish(f"{BASE}/player/health", player_health)
    publish(f"{BASE}/player/armor", player_armor)
    publish(f"{BASE}/player/flashed", player_flashed)
    publish(f"{BASE}/player/smoked", player_smoked)
    publish(f"{BASE}/player/burning", player_burning)
    publish(f"{BASE}/player/money", player_money)
    publish(f"{BASE}/map/name", map_name)
    publish(f"{BASE}/map/mode", map_mode)
    publish(f"{BASE}/map/round", map_round)
    publish(f"{BASE}/light/recommended_color", derived["color"])
    publish(f"{BASE}/light/blink_interval_ms", derived["blink_interval_ms"])
    publish(f"{BASE}/light/mode", derived["mode"])
    publish(f"{BASE}/light/color", derived["color"])

    return jsonify({"ok": True})


if __name__ == "__main__":
    threading.Thread(target=mqtt_loop, daemon=True).start()
    threading.Thread(target=pulse_worker, daemon=True).start()
    print("Starting CS2 GSI Bridge (Python) on port 3001", flush=True)
    app.run(host="0.0.0.0", port=3001)
