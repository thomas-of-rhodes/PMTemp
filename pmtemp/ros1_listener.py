"""ROS1 solenoid listener, run as a child process by pmtemp.solenoids.

Listens to /rosout for the digital output node's log lines, e.g.
    Requested output pins: ['solenoid_vacuum'], states: [True]
(the same source the original logger used) and prints one JSON line per pin
change on stdout. Kept in its own process so ROS can never stall or crash the
sampler. Exits if the ROS master goes away; the parent restarts it.

Also reports the SKU being picked: the state machine's (latched) system_states
topic carries it as JSON in its details, e.g. {"data": {"sku_name": ...}}.
Its message type (syslib/StatesMsg) isn't installed on the Pi, so it's decoded
from the definition the publisher sends with the connection.

Usage: python3 -m pmtemp.ros1_listener <ROS_MASTER_URI> <ROS_IP>
"""
import ast
import json
import os
import re
import sys
import threading
import time

NODE = "sensors_digital_output_node"
PINS = ("solenoid_vacuum", "solenoid_eject")
LINE_RE = re.compile(r"Requested output pins: (\[.*?\]), states: (\[.*?\])")
STATES_TOPIC = "/leap/state_machine/system_states"


def sku_from_states(msg):
    """The sku_name in a decoded StatesMsg's details, or None if it has none."""
    for detail in getattr(msg, "details", None) or []:
        try:
            data = json.loads(detail).get("data") or {}
        except (ValueError, AttributeError):
            continue
        sku = data.get("sku_name") if isinstance(data, dict) else None
        if isinstance(sku, str) and sku.strip():
            return sku.strip()
    return None


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main():
    master_uri, ros_ip = sys.argv[1], sys.argv[2]
    os.environ["ROS_MASTER_URI"] = master_uri
    if ros_ip:
        os.environ["ROS_IP"] = ros_ip

    import rosgraph
    import rospy
    from rosgraph_msgs.msg import Log

    def on_log(msg):
        if NODE not in msg.name:
            return
        m = LINE_RE.search(msg.msg)
        if not m:
            return
        try:
            pins = ast.literal_eval(m.group(1))
            states = ast.literal_eval(m.group(2))
        except (ValueError, SyntaxError):
            return
        now = time.time()
        for pin, state in zip(pins, states):
            if pin in PINS:
                emit({"t": now, "pin": pin, "on": state in (True, "True", 1, "1")})

    decoders = {}
    last_sku = [None]

    def on_states(raw):
        try:
            h = raw._connection_header
            typ = h["type"]
            if typ not in decoders:
                import genpy.dynamic
                decoders[typ] = genpy.dynamic.generate_dynamic(typ, h["message_definition"])[typ]
            msg = decoders[typ]()
            msg.deserialize(raw._buff)
        except Exception:
            return
        sku = sku_from_states(msg)
        if sku and sku != last_sku[0]:
            last_sku[0] = sku
            emit({"t": time.time(), "sku": sku})

    rospy.init_node("pmtemp_solenoids", anonymous=True, disable_signals=True)
    rospy.Subscriber("/rosout", Log, on_log, queue_size=200)
    rospy.Subscriber(STATES_TOPIC, rospy.AnyMsg, on_states, queue_size=20)
    emit({"status": "connected"})

    master = rosgraph.Master("/pmtemp_solenoids")
    while True:
        time.sleep(5)
        try:
            master.getPid()
        except Exception:
            emit({"status": "master lost"})
            os._exit(2)
        emit({"status": "alive"})


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        emit({"status": f"error: {type(e).__name__}: {e}"})
        sys.exit(1)
