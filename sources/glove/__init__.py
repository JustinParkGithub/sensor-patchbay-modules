from __future__ import annotations

import math
import signal
import sys
import threading
import time

from engine.registry import register_source
from engine.signals import PortSpec, SCALAR
from sources.base import Source

# =============================================================================
# Configuration
# =============================================================================
PORT = "/dev/cu.usbmodem2101"  # only used by the standalone main(); the source auto-detects
BAUD_RATE = 115200

# Sensitivity and Deadzone
SENSITIVITY = 0.15  # Multiplier for degrees/second -> pixels
DEADZONE = 1.5  # Minimum degrees/second to prevent drift

# # Hotkeys (using character keys so they work globally without focus)
# PAUSE_KEY = keyboard.Key.space  # Clutch: pause/unpause cursor movement
# CENTER_KEY_CHAR = "r"  # Reset cursor to center of primary screen
# QUIT_KEY = keyboard.Key.esc  # Alternative clean exit key

# Kalman Filter Tuning Parameters
Q_RATE = 0.05  # Process noise variance for angular velocity
Q_ACCEL = 40.0  # Process noise variance for angular acceleration
R_MEAS = 6.0  # Measurement noise variance (gyro sensor noise)

# Automatic Stationary Gyro Bias Calibration
STATIONARY_GYRO_THRESH = 2.5  # deg/s threshold to consider IMU stationary
GRAVITY_TOLERANCE = 0.15  # Allowed deviation from 1g for stationary check
BIAS_ALPHA = 0.01  # Adaptation rate for slow gyro bias drift

PORTS = [
    PortSpec("bend.0", SCALAR, "bend.0 (A0)", "flex", "", "0 flat (calibrated) .. 1 fully bent"),
    PortSpec("bend.1", SCALAR, "bend.1 (A1)", "flex", "", "0 flat (calibrated) .. 1 fully bent"),
    PortSpec("bend.2", SCALAR, "bend.2 (A2)", "flex", "", "0 flat (calibrated) .. 1 fully bent"),
    PortSpec("bend.3", SCALAR, "bend.3 (A3)", "flex", "", "0 flat (calibrated) .. 1 fully bent"),
    PortSpec("bend.max", SCALAR, "bend.max", "derived", "", "most-bent of the four channels"),
    PortSpec("move.x", SCALAR, "move.x", "imu", "deg/s", "Kalman-filtered gyro x rate (bias-corrected, deadzoned)"),
    PortSpec("move.y", SCALAR, "move.y", "imu", "deg/s", "Kalman-filtered gyro y rate (bias-corrected, deadzoned)"),
    PortSpec("move.z", SCALAR, "move.z", "imu", "deg/s", "Kalman-filtered gyro z rate (bias-corrected, deadzoned)"),
]

ADC_MAX = 1023.0          # 10-bit ADC full scale
N_CHANNELS = 4            # A0, A1, A2, A3

# Bend calibration: the hand is held flat for the first CALIBRATE_S seconds of
# data, and the average raw reading per channel becomes that channel's zero.
# After that a bend reads |raw - zero| / BEND_SPAN (clamped to 0..1), so it
# works whichever way the sensor's divider swings when bent.
CALIBRATE_S = 3.0
BEND_SPAN = 200.0         # raw ADC counts from flat to fully bent
MIN_AUTOSCALE_SPAN = 30.0 # autoscale never divides by less (keeps noise near 0)


def _as_bool(v) -> bool:
    """Coerce a CLI arg to bool. ``bool("0")`` is True, so parse the string."""
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


# USB-UART chips found on typical Nano clones, for port auto-detection.
_KNOWN_VID_PID = {
    (0x1A86, 0x7523),  # CH340
    (0x0403, 0x6001),  # FTDI FT232
    (0x10C4, 0xEA60),  # CP2102/CP2104
    (0x2341, 0x0043),  # genuine Arduino Uno/Nano (some clones)
}
_ARDUINO_VID = 0x2341     # boards with native USB (Nano 33, Uno R4, ...) vary PID


def _autodetect_port():
    import serial.tools.list_ports as list_ports
    candidates = list(list_ports.comports())
    for p in candidates:
        if (p.vid, p.pid) in _KNOWN_VID_PID:
            return p.device
    for p in candidates:
        if p.vid == _ARDUINO_VID or "arduino" in (p.description or "").lower():
            return p.device
    for p in candidates:  # macOS native-USB CDC devices, e.g. /dev/cu.usbmodem2101
        if "usbmodem" in (p.device or ""):
            return p.device
    raise RuntimeError(
        "no Arduino-like serial port found; pass one explicitly, e.g. "
        "--source glove:port=/dev/ttyACM0 (Linux), COM3 (Windows), "
        "/dev/cu.usbmodem2101 (macOS)")

# Combined sketch frame: 11 comma-separated values per line.
#   [0:6]  ax, ay, az (g), gx, gy, gz (deg/s)
#   [6:10] bend A0..A3 raw ADC counts
#   [10]   unused here
N_FIELDS = 11
IMU_SLICE = slice(0, 6)
BEND_SLICE = slice(6, 6 + N_CHANNELS)
BANNER_PREFIXES = ("aX", "[", "Failed", "Re-init", "Accelerometer")

@register_source
class KalmanGlove(Source):
    type = "glove"
    id = "glove"
    label = "Custom Glove with Kalman filter"
    PORTS = PORTS

    @classmethod
    def available(cls):
        try:
            import serial  # noqa: F401
        except Exception as e:
            return False, f"needs pyserial ({e})"
        return True

    ARGS = {
        "port": {"default": None, "type": str,
                 "help": "serial device; auto-detected if omitted"},
        "baud": {"default": BAUD_RATE, "type": int,
                 "help": "must match Serial.begin() in the sketch"},
        "calibrate_s": {"default": CALIBRATE_S, "type": float,
                        "help": "seconds of flat-hand data, from the first frame, "
                                "averaged as each bend channel's zero"},
        "bend_span": {"default": BEND_SPAN, "type": float,
                      "help": "raw ADC counts from the calibrated zero to fully bent"},
        "autoscale": {"default": False, "type": _as_bool,
                      "help": "after calibration, scale each bend channel by the "
                              "largest deviation seen so far instead of bend_span"},
        # Kalman filter tuning (shared by all three gyro axes)
        "q_rate": {"default": Q_RATE, "type": float,
                   "help": "process noise variance for angular velocity"},
        "q_accel": {"default": Q_ACCEL, "type": float,
                    "help": "process noise variance for angular acceleration"},
        "r_meas": {"default": R_MEAS, "type": float,
                   "help": "measurement noise variance (gyro sensor noise)"},
        "deadzone": {"default": DEADZONE, "type": float,
                     "help": "soft deadzone on the filtered rate, deg/s"},
        # Stationary gyro-bias calibration
        "stationary_thresh": {"default": STATIONARY_GYRO_THRESH, "type": float,
                              "help": "deg/s under which the IMU counts as still"},
        "gravity_tol": {"default": GRAVITY_TOLERANCE, "type": float,
                        "help": "allowed deviation from 1 g for the stillness check"},
        "bias_alpha": {"default": BIAS_ALPHA, "type": float,
                       "help": "adaptation rate for slow gyro bias drift"},
    }

    def __init__(self, port=None, baud=BAUD_RATE, autoscale=False,
                 calibrate_s=CALIBRATE_S, bend_span=BEND_SPAN,
                 q_rate=Q_RATE, q_accel=Q_ACCEL, r_meas=R_MEAS,
                 deadzone=DEADZONE, stationary_thresh=STATIONARY_GYRO_THRESH,
                 gravity_tol=GRAVITY_TOLERANCE, bias_alpha=BIAS_ALPHA):
        self._port_arg = port
        self._baud = baud
        self._autoscale = _as_bool(autoscale)
        self._ser = None
        self._ok = False
        self._lock = threading.Lock()
        self._latest = {p.id: 0.0 for p in self.PORTS}
        self._calibrate_s = max(0.0, float(calibrate_s))
        self._bend_span = max(1.0, float(bend_span))
        self._cal_start = None                  # time of the first frame
        self._cal_sum = [0.0] * N_CHANNELS
        self._cal_n = 0
        self._zero = None                       # per-channel baseline, once calibrated
        self._max_dev = [MIN_AUTOSCALE_SPAN] * N_CHANNELS  # for autoscale
        self._stop = threading.Event()
        self._thread = None
        self._frames = 0        # valid 4-int frames parsed since start
        self._unparsed = 0      # consecutive non-empty lines that didn't parse
        self._warned_format = False

        # IMU filtering state (one Kalman filter per gyro axis)
        self._kf = [KinematicKalman1D(q_rate=float(q_rate), q_accel=float(q_accel),
                                      r_meas=float(r_meas)) for _ in range(3)]
        self._deadzone = float(deadzone)
        self._stationary_thresh = float(stationary_thresh)
        self._gravity_tol = float(gravity_tol)
        self._bias_alpha = float(bias_alpha)
        self._bias = [0.0, 0.0, 0.0]
        self._last_t = None

        import serial  # raises ImportError if pyserial isn't installed
        self._serial_mod = serial
        # Open eagerly so a bad --source arg fails fast instead of degrading
        # to a "disconnected" module the UI silently shows no data for.
        self._open()

    # ------------------------------------------------------------------
    def _open(self):
        port = self._port_arg or _autodetect_port()
        try:
            self._ser = self._serial_mod.Serial(port, self._baud, timeout=0.5)
        except self._serial_mod.SerialException as e:
            # errno 16 (EBUSY) almost always means another program already has
            # the port open — on macOS the Arduino IDE's Serial Monitor is the
            # usual culprit, and cu.* / tty.* are the same device so either one
            # locks out the other. Say so instead of surfacing "Resource busy".
            if getattr(e, "errno", None) == 16 or "Resource busy" in str(e):
                raise RuntimeError(
                    f"{port} is busy — another program has it open. Close the "
                    "Arduino Serial Monitor (or any other serial console), then "
                    "retry.") from e
            raise
        self._port_arg = port  # remember what we resolved to, for reconnects

    def start(self):
        self._thread = threading.Thread(target=self._poll, name="glove", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)
        if self._ser:
            try:
                self._ser.close()
            except Exception:
                pass

    def status(self):
        if not self._ok:
            return "disconnected"
        if self._frames > 0 and self._zero is None:
            return "calibrating: hold your hand flat"
        # Bytes are arriving but nothing parses as a 4-int frame — almost always
        # the wrong sketch or a baud mismatch. Say so rather than reporting "ok"
        # while every port silently reads its initial 0.
        if self._frames == 0 and self._unparsed > 0:
            return "error: receiving data but no valid frames (wrong sketch or baud?)"
        return "ok"

    def read(self):
        with self._lock:
            return dict(self._latest)

    # ------------------------------------------------------------------
    def _poll(self):
        while not self._stop.is_set():
            try:
                line = self._ser.readline()
                self._ok = True  # the port is open and readable
                if not line:
                    continue  # read timeout with nothing waiting; keep last value
                self._ingest(line)
            except Exception:
                self._ok = False
                self._reconnect()

    def _reconnect(self):
        try:
            if self._ser:
                self._ser.close()
        except Exception:
            pass
        time.sleep(1.0)
        try:
            self._open()
        except Exception:
            pass  # keep retrying on the next loop iteration

    def _calibrate(self, bend) -> bool:
        """Average the first ``calibrate_s`` seconds of bend readings into each
        channel's zero. Returns True once calibrated."""
        if self._zero is not None:
            return True
        now = time.perf_counter()
        if self._cal_start is None:
            self._cal_start = now
            print(f"[glove] calibrating bend sensors for {self._calibrate_s:g} s: "
                  "hold your hand flat")
        self._cal_sum = [a + b for a, b in zip(self._cal_sum, bend)]
        self._cal_n += 1
        if now - self._cal_start < self._calibrate_s:
            return False
        self._zero = [t / self._cal_n for t in self._cal_sum]
        print("[glove] bend zero: " + ", ".join(f"{z:.0f}" for z in self._zero))
        return True

    def recalibrate(self):
        """Start a new calibration window from the next frame."""
        self._cal_start = None
        self._cal_sum = [0.0] * N_CHANNELS
        self._cal_n = 0
        self._zero = None
        self._max_dev = [MIN_AUTOSCALE_SPAN] * N_CHANNELS

    def _normalise(self, i: int, raw: int) -> float:
        """Map one channel's raw ADC count to 0 (calibrated flat) .. 1 (bent)."""
        dev = abs(raw - self._zero[i])
        if self._autoscale:
            self._max_dev[i] = max(self._max_dev[i], dev)
            span = self._max_dev[i]
        else:
            span = self._bend_span
        return min(1.0, dev / span)

    def _parse(self, text: str):
        """Return (imu6, bend4) from one combined-sketch line, or None."""
        if not text or text.startswith(BANNER_PREFIXES):
            return None
        parts = text.split(",")
        if len(parts) != N_FIELDS:
            return None
        try:
            imu = tuple(float(x) for x in parts[IMU_SLICE])
            bend = tuple(int(float(x)) for x in parts[BEND_SLICE])
        except ValueError:
            return None
        return imu, bend

    def _filter_imu(self, ax, ay, az, gx, gy, gz) -> list[float]:
        """Bias-correct, Kalman-filter and deadzone the three gyro rates."""
        now = time.perf_counter()
        dt = 0.0 if self._last_t is None else now - self._last_t
        self._last_t = now  # KinematicKalman1D clamps bad dt to 10 ms

        gyro = (gx, gy, gz)
        # Slow bias adaptation only while the hand is still: |a| ~ 1 g and all
        # bias-corrected rates under the stationary threshold.
        accel_mag = math.sqrt(ax * ax + ay * ay + az * az)
        if (abs(accel_mag - 1.0) < self._gravity_tol
                and all(abs(g - b) < self._stationary_thresh
                        for g, b in zip(gyro, self._bias))):
            a = self._bias_alpha
            self._bias = [(1.0 - a) * b + a * g
                          for g, b in zip(gyro, self._bias)]

        out = []
        for kf, g, b in zip(self._kf, gyro, self._bias):
            rate = kf.update(-(g - b), dt)  # sign matches the mouse script
            out.append(apply_soft_deadzone(rate, self._deadzone))
        return out

    def _ingest(self, line: bytes):
        text = line.decode("ascii", "ignore").strip()
        frame = self._parse(text)
        if frame is None:
            # Not a data frame. Known banner lines are tolerated; anything else
            # that keeps coming means the wrong sketch or baud. Warn once (only
            # before we've ever seen a real frame) so the operator gets a pointer
            # instead of a silent stream of zeros.
            if text and not text.startswith(BANNER_PREFIXES):
                self._unparsed += 1
                if (self._frames == 0 and self._unparsed >= 20
                        and not self._warned_format):
                    self._warned_format = True
                    print(f"[glove] receiving data on {self._port_arg} but no "
                          f"line parses as {N_FIELDS} comma-separated values "
                          f"(got e.g. {text!r}). Wrong sketch, or baud != "
                          f"{self._baud}?")
            return  # a banner line or a torn frame; wait for the next one
        self._frames += 1
        self._unparsed = 0

        imu, bend = frame
        mx, my, mz = self._filter_imu(*imu)

        if self._calibrate(bend):
            vals = [self._normalise(i, raw) for i, raw in enumerate(bend)]
        else:
            vals = [0.0] * N_CHANNELS  # still calibrating: report flat
        out = {f"bend.{i}": v for i, v in enumerate(vals)}
        out["bend.max"] = max(vals)
        out["move.x"] = mx
        out["move.y"] = my
        out["move.z"] = mz
        with self._lock:
            self._latest = out





class KinematicKalman1D:
    """2-state constant-acceleration Kalman Filter for 1D angular velocity."""

    def __init__(self, q_rate=Q_RATE, q_accel=Q_ACCEL, r_meas=R_MEAS):
        self.q_rate = q_rate
        self.q_accel = q_accel
        self.r_meas = r_meas
        self.reset()

    def reset(self):
        self.rate = 0.0
        self.accel = 0.0
        self.p00 = 1.0
        self.p01 = 0.0
        self.p10 = 0.0
        self.p11 = 1.0

    def update(self, measured_rate: float, dt: float) -> float:
        if dt <= 0.0 or dt > 0.1:
            dt = 0.01

        self.rate += dt * self.accel

        p00_pred = (
                self.p00 + dt * (self.p10 + self.p01) + (dt * dt) * self.p11 + self.q_rate
        )
        p01_pred = self.p01 + dt * self.p11
        p10_pred = self.p10 + dt * self.p11
        p11_pred = self.p11 + self.q_accel

        innovation = measured_rate - self.rate
        s = p00_pred + self.r_meas

        k0 = p00_pred / s
        k1 = p10_pred / s

        self.rate += k0 * innovation
        self.accel += k1 * innovation

        self.p00 = (1.0 - k0) * p00_pred
        self.p01 = (1.0 - k0) * p01_pred
        self.p10 = p10_pred - k1 * p00_pred
        self.p11 = p11_pred - k1 * p01_pred

        return self.rate


def apply_soft_deadzone(value: float, deadzone: float) -> float:
    if abs(value) <= deadzone:
        return 0.0
    return math.copysign(abs(value) - deadzone, value)


def get_screen_center() -> tuple[int, int]:
    try:
        import Quartz

        bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
        return int(bounds.size.width / 2), int(bounds.size.height / 2)
    except Exception:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        w, h = root.winfo_screenwidth(), root.winfo_screenheight()
        root.destroy()
        return w // 2, h // 2


def main():
    import serial

    stop_event = threading.Event()
    paused_event = threading.Event()
    center_requested = threading.Event()

    def handle_sigint(signum, frame):
        stop_event.set()

    signal.signal(signal.SIGINT, handle_sigint)
    signal.signal(signal.SIGTERM, handle_sigint)

    # def on_press(key):
    #     if stop_event.is_set():
    #         return False
    #
    #     if key == PAUSE_KEY:
    #         if paused_event.is_set():
    #             paused_event.clear()
    #             print("[RESUMED] Mouse tracking active.")
    #         else:
    #             paused_event.set()
    #             print("[PAUSED]  Mouse lifted (tracking paused).")
    #     elif key == QUIT_KEY:
    #         print("[QUIT]    Esc pressed.")
    #         stop_event.set()
    #         return False
    #     else:
    #         try:
    #             if key.char and key.char.lower() == CENTER_KEY_CHAR:
    #                 center_requested.set()
    #         except AttributeError:
    #             pass

    # listener = keyboard.Listener(on_press=on_press)
    # listener.start()

    try:
        ser = serial.Serial(PORT, BAUD_RATE, timeout=0.05)
        time.sleep(2)
        ser.reset_input_buffer()
        print(f"Connected to {PORT}.")
        print("Controls: [SPACE] Pause/Resume | [R] Center Cursor | [ESC / Ctrl+C] Quit")
    except serial.SerialException as e:
        print(f"Error opening serial port: {e}")
        # listener.stop()
        sys.exit(1)

    kf_x = KinematicKalman1D(q_rate=Q_RATE, q_accel=Q_ACCEL, r_meas=R_MEAS)
    kf_y = KinematicKalman1D(q_rate=Q_RATE, q_accel=Q_ACCEL, r_meas=R_MEAS)

    bias_gx = 0.0
    bias_gy = 0.0
    rem_x = 0.0
    rem_y = 0.0

    screen_center = get_screen_center()
    was_paused = False
    last_time = time.perf_counter()

    try:
        while not stop_event.is_set():
            if center_requested.is_set():
                center_requested.clear()
                rem_x = 0.0
                rem_y = 0.0
                # mouse.position = screen_center
                print(f"[CENTER]  Cursor moved to {screen_center}.")

            try:
                raw_line = ser.readline().decode("utf-8", errors="ignore").strip()
            except serial.SerialException:
                break

            if not raw_line or raw_line.startswith(
                    ("aX", "[", "Failed", "Re-init", "Accelerometer")
            ):
                continue

            parts = raw_line.split(",")

            # Now expecting 11 values from the combined Arduino script
            if len(parts) != 11:
                continue

            try:
                # Extract just the first 6 values for the IMU and ignore the rest
                ax, ay, az, gx, gy, gz = map(float, parts[:6])
            except ValueError:
                continue

            now = time.perf_counter()
            dt = now - last_time
            last_time = now

            accel_mag = math.sqrt(ax * ax + ay * ay + az * az)
            is_stationary = (
                    abs(accel_mag - 1.0) < GRAVITY_TOLERANCE
                    and abs(gx - bias_gx) < STATIONARY_GYRO_THRESH
                    and abs(gy - bias_gy) < STATIONARY_GYRO_THRESH
                    and abs(gz) < STATIONARY_GYRO_THRESH
            )
            if is_stationary:
                bias_gx = (1.0 - BIAS_ALPHA) * bias_gx + BIAS_ALPHA * gx
                bias_gy = (1.0 - BIAS_ALPHA) * bias_gy + BIAS_ALPHA * gy

            if paused_event.is_set():
                if not was_paused:
                    kf_x.reset()
                    kf_y.reset()
                    rem_x = 0.0
                    rem_y = 0.0
                    was_paused = True
                continue
            else:
                was_paused = False

            raw_rate_x = -(gx - bias_gx)
            raw_rate_y = -(gy - bias_gy)

            filt_rate_x = kf_x.update(raw_rate_x, dt)
            filt_rate_y = kf_y.update(raw_rate_y, dt)

            clean_rate_x = apply_soft_deadzone(filt_rate_x, DEADZONE)
            clean_rate_y = apply_soft_deadzone(filt_rate_y, DEADZONE)

            rem_x += clean_rate_x * SENSITIVITY
            rem_y += clean_rate_y * SENSITIVITY

            move_x = int(rem_x)
            move_y = int(rem_y)

            if move_x != 0 or move_y != 0:
                rem_x -= move_x
                rem_y -= move_y
                # mouse.move(-move_y, move_x)

    finally:
        print("\nShutting down cleanly...")
        # listener.stop()


if __name__ == "__main__":
    main()