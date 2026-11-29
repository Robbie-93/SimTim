"""
SimTim MQTT-lezer voor de ingebouwde SimRail MQTT-broker.

- Draait als achtergrondthread en verbindt (opnieuw) met 127.0.0.1:1883.
- ALLEEN LEZEN: deze module publiceert nooit iets naar de broker
  (physics_input_* stuurt de trein aan en mag SimTim nooit aanraken).
- Bewaart per veld alleen de laatste waarde; get_snapshot() geeft een kopie
  voor de /api/mqtt_live route.

Payload-formaat (SimRail): eerste byte = type
  0x01 -> float32 little-endian (totaal 5 bytes)
  0x02 -> UTF-8 string
"""

import logging
import struct
import time
from threading import Lock, Thread

try:
    import paho.mqtt.client as paho_mqtt
    PAHO_AVAILABLE = True
except ImportError:  # paho-mqtt niet geïnstalleerd: MQTT blijft simpelweg uit
    paho_mqtt = None
    PAHO_AVAILABLE = False

mqtt_logger = logging.getLogger("app.mqtt")

MQTT_HOST = "127.0.0.1"
MQTT_PORT = 1883
MQTT_CLIENT_ID = "SimTim"
MQTT_KEEPALIVE = 5  # seconden; korte keepalive zodat een weggevallen broker snel opvalt

# '+' mag alleen een HEEL topic-niveau vervangen: '+/velocity' vangt physics_output_<loc>/velocity
# Let op: alleen topics die de huidige loc ook echt stuurt komen binnen (bv. 163 = speedometer)
MQTT_TOPICS = [
    "trainset/#",
    "+/velocity",
    "+/speedometer",
    "+/odometer",
    "physics_output_general/time_hours",
    "physics_output_general/time_minutes",
    "physics_output_general/time_seconds",
]

_STATE_LOCK = Lock()
_STATE = {
    "connected": False,
    "connected_since": None,
    "values": {},       # topic -> gedecodeerde waarde
    "updated": {},      # topic -> time.time() van laatste bericht
    "loco_prefix": None,
    "odo_at_dist": None,        # odometerstand op het moment van de laatste next_signal_distance
    "first_trainset_ts": None,  # tijdstip eerste trainset-bericht na connect
    "warned_no_velocity": False,
}

# Snelheidstopics per loc, in volgorde van voorkeur.
# De meeste locs sturen 'velocity'; de 163 stuurt alleen 'speedometer' (en geen odometer).
SPEED_TOPIC_NAMES = ("velocity", "speedometer")

# Tussen twee afstand-updates (~2x/s) maximaal zoveel meter met de odometer doortellen
MAX_ODO_EXTRAPOLATION_M = 300
_STARTED = False


def _decode_payload(payload: bytes):
    """Zet een SimRail-payload om naar float of str. None bij leeg/onbekend."""
    if not payload:
        return None
    type_byte = payload[0]
    if type_byte == 0x01 and len(payload) == 5:
        return struct.unpack("<f", payload[1:5])[0]
    if type_byte == 0x02:
        return payload[1:].decode("utf-8", errors="replace")
    return None


def _on_connect(client, userdata, flags, reason_code, properties):
    if reason_code != 0:
        mqtt_logger.warning(f"MQTT connect refused: {reason_code}")
        return
    with _STATE_LOCK:
        _STATE["connected"] = True
        _STATE["connected_since"] = time.time()
        _STATE["values"].clear()
        _STATE["updated"].clear()
        _STATE["loco_prefix"] = None
        _STATE["odo_at_dist"] = None
        _STATE["first_trainset_ts"] = None
        _STATE["warned_no_velocity"] = False
    for topic in MQTT_TOPICS:
        client.subscribe(topic)
    mqtt_logger.info(f"MQTT connected to {MQTT_HOST}:{MQTT_PORT}, subscribed to {len(MQTT_TOPICS)} topics")


def _on_disconnect(client, userdata, flags, reason_code, properties):
    with _STATE_LOCK:
        was_connected = _STATE["connected"]
        _STATE["connected"] = False
        _STATE["connected_since"] = None
        # Oude waarden weggooien: na een disconnect zijn ze niet meer te vertrouwen
        _STATE["values"].clear()
        _STATE["updated"].clear()
        _STATE["loco_prefix"] = None
        _STATE["odo_at_dist"] = None
        _STATE["first_trainset_ts"] = None
        _STATE["warned_no_velocity"] = False
    if was_connected:
        mqtt_logger.info(f"MQTT disconnected ({reason_code}) - falling back to API, retrying in background")


def _on_message(client, userdata, msg):
    topic = msg.topic

    # '+/...'-abonnementen vangen ook topics buiten physics_output_*; die negeren we
    leaf = topic.rsplit("/", 1)[-1]
    if leaf in SPEED_TOPIC_NAMES + ("odometer",) and not topic.startswith("physics_output_"):
        return

    value = _decode_payload(msg.payload)
    if value is None:
        return

    new_loco = None
    with _STATE_LOCK:
        first_trainset = topic.startswith("trainset/") and not any(
            t.startswith("trainset/") for t in _STATE["values"]
        )
        _STATE["values"][topic] = value
        _STATE["updated"][topic] = time.time()

        # Bij elke nieuwe seinafstand de odometerstand vastleggen (basis voor doortellen)
        if topic == "trainset/next_signal_distance":
            loco = _STATE["loco_prefix"]
            _STATE["odo_at_dist"] = _STATE["values"].get(f"physics_output_{loco}/odometer") if loco else None

        if leaf in SPEED_TOPIC_NAMES and not topic.startswith("physics_output_general"):
            prefix = topic.split("/", 1)[0].replace("physics_output_", "")
            if prefix != _STATE["loco_prefix"]:
                _STATE["loco_prefix"] = prefix
                new_loco = prefix

    if first_trainset:
        with _STATE_LOCK:
            _STATE["first_trainset_ts"] = time.time()
        mqtt_logger.info("MQTT first trainset data received")
    if new_loco:
        mqtt_logger.info(f"MQTT loco detected: {new_loco}")


def _mqtt_thread():
    client = paho_mqtt.Client(paho_mqtt.CallbackAPIVersion.VERSION2, client_id=MQTT_CLIENT_ID)
    client.on_connect = _on_connect
    client.on_disconnect = _on_disconnect
    client.on_message = _on_message
    client.reconnect_delay_set(min_delay=2, max_delay=10)

    # Broker bestaat alleen in-game: blijven proberen tot hij er is
    while True:
        try:
            client.connect(MQTT_HOST, MQTT_PORT, keepalive=MQTT_KEEPALIVE)
            client.loop_forever(retry_first_connection=True)
        except Exception as e:
            mqtt_logger.debug(f"MQTT connect attempt failed: {e}")
            time.sleep(5)


def start_mqtt_client():
    """Start de MQTT-thread. Eén keer aanroepen bij app-start (dubbele aanroep wordt genegeerd)."""
    global _STARTED
    if _STARTED:
        return
    _STARTED = True

    if not PAHO_AVAILABLE:
        mqtt_logger.warning("paho-mqtt not installed - MQTT disabled, SimTim uses the API only")
        return

    Thread(target=_mqtt_thread, daemon=True, name="mqtt-client").start()
    mqtt_logger.info(f"MQTT client thread started (broker {MQTT_HOST}:{MQTT_PORT})")


def get_snapshot():
    """Huidige MQTT-toestand voor de frontend. Velden zijn None zolang ze nooit ontvangen zijn."""
    now = time.time()
    with _STATE_LOCK:
        values = dict(_STATE["values"])
        updated = dict(_STATE["updated"])
        connected = _STATE["connected"]
        loco = _STATE["loco_prefix"]
        odo_at_dist = _STATE["odo_at_dist"]

        # Eenmalige waarschuwing: wel treindata, maar na 15 s nog geen velocity-topic van de loc
        warn_no_velocity = (
            connected and loco is None and _STATE["first_trainset_ts"] is not None
            and now - _STATE["first_trainset_ts"] > 15 and not _STATE["warned_no_velocity"]
        )
        if warn_no_velocity:
            _STATE["warned_no_velocity"] = True

    def val(topic):
        return values.get(topic)

    if warn_no_velocity:
        mqtt_logger.warning(
            "MQTT: no physics_output_<loco>/velocity or /speedometer received for this loco - "
            "speed and smoothing fall back to the API (check the loco's topics in MQTT Explorer)"
        )

    # Eerste beschikbare snelheidstopic van deze loc (velocity, anders speedometer)
    velocity = None
    if loco:
        for name in SPEED_TOPIC_NAMES:
            velocity = val(f"physics_output_{loco}/{name}")
            if velocity is not None:
                break
    odometer = val(f"physics_output_{loco}/odometer") if loco else None

    # Seinafstand doortellen met de odometer (10x/s) tussen de afstand-updates (2x/s) door
    raw_dist = val("trainset/next_signal_distance")
    smooth_dist = raw_dist
    if raw_dist is not None and odometer is not None and odo_at_dist is not None:
        travelled = odometer - odo_at_dist
        if 0 <= travelled <= MAX_ODO_EXTRAPOLATION_M:
            smooth_dist = max(0.0, raw_dist - travelled)

    clock = None
    h = val("physics_output_general/time_hours")
    m = val("physics_output_general/time_minutes")
    s = val("physics_output_general/time_seconds")
    if h is not None and m is not None:
        clock = {"h": int(h), "m": int(m), "s": int(s) if s is not None else 0}
        clock_age = now - updated.get("physics_output_general/time_minutes", now)
        if s is not None:
            clock_age = now - updated.get("physics_output_general/time_seconds", now)
        clock["age"] = round(clock_age, 2)

    has_trainset = val("trainset/next_signal_distance") is not None

    return {
        # Beschikbaar = verbonden met de broker én er is treindata binnengekomen
        "available": bool(connected and has_trainset),
        "connected": connected,
        "loco": loco,
        "velocity": velocity,
        "next_signal_distance": raw_dist,             # zoals de game hem stuurt (voor passeer-detectie)
        "next_signal_distance_smooth": smooth_dist,   # doorgeteld met de odometer (voor weergave)
        "odometer": odometer,
        "next_signal_speed": val("trainset/next_signal_speed"),
        "next_signal_next_speed": val("trainset/next_signal_next_speed"),
        "is_bot_driving": val("trainset/is_bot_driving"),
        "vehicle": val("trainset/vehicle_designation"),
        "clock": clock,
        "server_ts": now,
    }
