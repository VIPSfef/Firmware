# PX4 range sensor bench tool

Record DISTANCE_SENSOR over a direct USB MAVLink port while disarmed. Keep the sensor stationary and pointed at a flat target. Capture one CSV per distance.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install pyserial pymavlink
bash px4-range-cal capture --port /dev/ttyACM0 --hz 50 --seconds 30 --csv range.csv
bash px4-range-cal analyze range.csv
bash px4-range-cal analyze range.csv --reference-m 0.60
```

On WSL2, attach the flight controller with USB/IP and use its Linux device path. Close other programs using the port. On Windows, the same Python program accepts a COM port. The requested rate applies to the link during capture. The tool tries to restore the reported interval or the default afterward.

Analysis separates sensors by source, ID, and orientation, deduplicates nonzero sensor timestamps, and excludes invalid-quality packets and values at either advertised range limit. It reports the observed rate, median, sample standard deviation, median absolute deviation, and optional bias. MAVLink reports integer centimeters, so a constant series is not evidence of zero sensor noise. For EKF2_RNG_NOISE and EKF2_RNG_SFE, compare static runs at multiple known distances and validate against EKF innovations. A single static run cannot identify range-dependent noise, absolute bias without a measured reference, timing delay, or mounting offsets. The tool does not write flight parameters.
