"""ROS1 solenoid listener, run as a child process by pmtemp.solenoids.

Listens to /rosout for the digital output node's log lines, e.g.
    Requested output pins: ['solenoid_vacuum'], states: [True]
(the same source the original logger used) and prints one JSON line per pin
change on stdout. Kept in its own process so ROS can never stall or crash the
sampler. Exits if the ROS master goes away; the parent restarts it.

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

    rospy.init_node("pmtemp_solenoids", anonymous=True, disable_signals=True)
    rospy.Subscriber("/rosout", Log, on_log, queue_size=200)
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
