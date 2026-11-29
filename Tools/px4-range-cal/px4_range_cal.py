#!/usr/bin/env python3
"""Capture PX4 distance telemetry and characterize stable bench segments."""
import argparse
import csv
import json
import math
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

FIELDS = ("host_s", "boot_ms", "system", "component", "id", "orientation",
          "distance_cm", "min_cm", "max_cm", "quality")


def capture(args):
    import serial
    from pymavlink.dialects.v20 import common as mav

    with serial.Serial(args.port, args.baud, timeout=0.1) as port:
        codec = mav.MAVLink(port, srcSystem=255, srcComponent=191)
        codec.robust_parsing = True

        def packets():
            return codec.parse_buffer(port.read(port.in_waiting or 1)) or []

        target = None
        next_heartbeat = time.monotonic()
        end = next_heartbeat + 10
        while target is None and time.monotonic() < end:
            now = time.monotonic()
            if now >= next_heartbeat:
                # PX4 USB auto-detection waits for a heartbeat before starting MAVLink.
                codec.heartbeat_send(mav.MAV_TYPE_GENERIC, mav.MAV_AUTOPILOT_INVALID, 0, 0, 0)
                next_heartbeat = now + 1
            for msg in packets():
                if (msg.get_type() == "HEARTBEAT" and msg.get_srcComponent() == 1
                        and msg.autopilot == mav.MAV_AUTOPILOT_PX4):
                    if msg.base_mode & mav.MAV_MODE_FLAG_SAFETY_ARMED:
                        raise RuntimeError("Disarm the vehicle for bench measurement")
                    target = (msg.get_srcSystem(), msg.get_srcComponent())
                    break
        if target is None:
            raise RuntimeError("No PX4 heartbeat on the selected port")

        def command(cmd, first, second=0):
            codec.command_long_send(*target, cmd, 0, first, second, 0, 0, 0, 0, 0)

        previous_interval = 0
        command(mav.MAV_CMD_GET_MESSAGE_INTERVAL, mav.MAVLINK_MSG_ID_DISTANCE_SENSOR)
        end = time.monotonic() + 0.6
        while time.monotonic() < end:
            for msg in packets():
                if ((msg.get_srcSystem(), msg.get_srcComponent()) == target
                        and msg.get_type() == "MESSAGE_INTERVAL"
                        and msg.message_id == mav.MAVLINK_MSG_ID_DISTANCE_SENSOR):
                    previous_interval = msg.interval_us
                    end = 0

        with args.csv.open("x", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(FIELDS)
            count = 0
            command(mav.MAV_CMD_SET_MESSAGE_INTERVAL, mav.MAVLINK_MSG_ID_DISTANCE_SENSOR,
                    round(1e6 / args.hz))
            start = time.monotonic()
            print("Recording now", file=sys.stderr, flush=True)
            try:
                while time.monotonic() - start < args.seconds:
                    for msg in packets():
                        if (msg.get_srcSystem(), msg.get_srcComponent()) != target:
                            continue
                        kind = msg.get_type()
                        if kind == "HEARTBEAT" and msg.base_mode & mav.MAV_MODE_FLAG_SAFETY_ARMED:
                            raise RuntimeError("Vehicle armed during capture")
                        if kind == "COMMAND_ACK" and msg.command == mav.MAV_CMD_SET_MESSAGE_INTERVAL:
                            if msg.result != mav.MAV_RESULT_ACCEPTED:
                                print(f"Rate request ACK={msg.result}; using received rate", file=sys.stderr)
                        if kind == "DISTANCE_SENSOR":
                            writer.writerow((f"{time.monotonic()-start:.6f}", msg.time_boot_ms,
                                             *target, msg.id, msg.orientation, msg.current_distance,
                                             msg.min_distance, msg.max_distance, msg.signal_quality))
                            count += 1
            finally:
                command(mav.MAV_CMD_SET_MESSAGE_INTERVAL, mav.MAVLINK_MSG_ID_DISTANCE_SENSOR,
                        previous_interval)
        if not count:
            raise RuntimeError("No DISTANCE_SENSOR messages received")
        print(f"Captured {count} packets to {args.csv}")


def analyze(args):
    groups = defaultdict(list)
    with args.csv.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            if float(row["host_s"]) < args.skip:
                continue
            if args.sensor_id is not None and int(row["id"]) != args.sensor_id:
                continue
            key = (row["system"], row["component"], row["id"], row["orientation"])
            groups[key].append(row)
    if not groups:
        raise RuntimeError("No packets match the analysis filters")
    results = []
    for key, rows in sorted(groups.items()):
        unique, seen = [], set()
        for row in rows:
            stamp = int(row["boot_ms"])
            if stamp and stamp in seen:
                continue
            if stamp:
                seen.add(stamp)
            unique.append(row)
        accepted = []
        rejected = Counter()
        for row in unique:
            value = int(row["distance_cm"])
            if int(row["quality"]) == 1:
                rejected["invalid_quality"] += 1
            elif not int(row["min_cm"]) < value < int(row["max_cm"]):
                rejected["at_or_outside_limits"] += 1
            else:
                accepted.append(value / 100)
        duration = float(rows[-1]["host_s"]) - float(rows[0]["host_s"])
        report = dict(zip(("system", "component", "id", "orientation"), map(int, key)))
        report.update(packets=len(rows), unique=len(unique), valid=len(accepted),
                      rejected=dict(rejected),
                      observed_unique_hz=round((len(unique) - 1) / duration, 2) if duration > 0 else None)
        if accepted:
            center = statistics.median(accepted)
            report.update(median_m=round(center, 6), min_m=min(accepted), max_m=max(accepted),
                          mad_m=round(statistics.median(abs(x - center) for x in accepted), 6),
                          std_m=round(statistics.stdev(accepted), 6) if len(accepted) > 1 else None)
            if args.reference_m is not None:
                report["bias_m"] = round(statistics.mean(accepted) - args.reference_m, 6)
        if len(accepted) >= 100 and len(set(accepted)) > 1:
            report["noise_at_test_distance_m"] = round(statistics.stdev(accepted), 6)
        results.append(report)
    print(json.dumps(results, indent=2))


def positive(value):
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("expected a positive finite number")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    grab = sub.add_parser("capture")
    grab.add_argument("--port", required=True)
    grab.add_argument("--baud", type=int, default=115200)
    grab.add_argument("--hz", type=positive, default=50)
    grab.add_argument("--seconds", type=positive, default=30)
    grab.add_argument("--csv", type=Path, required=True)
    grab.set_defaults(run=capture)
    stats = sub.add_parser("analyze")
    stats.add_argument("csv", type=Path)
    stats.add_argument("--skip", type=float, default=2)
    stats.add_argument("--sensor-id", type=int)
    stats.add_argument("--reference-m", type=positive)
    stats.set_defaults(run=analyze)
    args = parser.parse_args()
    try:
        args.run(args)
    except (ImportError, OSError, RuntimeError, ValueError, KeyError) as exc:
        parser.exit(1, f"error: {exc}\n")


if __name__ == "__main__":
    main()
