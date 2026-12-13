"""Simulated plant / digital twin used behind the OT gateway (ADR-0019).

This is a *simulation* of a production line, not a controller. It owns its own
safety logic (interlocks) which is evaluated inside the plant on every step and
cannot be changed, bypassed or reset through the gateway: the only write path a
gateway has is :meth:`Plant.request_setpoint`, which the plant itself clamps and
refuses while any interlock is active. Physical-world events (E-stop pressed,
guard opened, over-temperature, local reset by a technician) are only reachable
through :class:`PlantConsole`, which models the shop floor and is never exposed
by the gateway.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

SAFETY_SUFFIXES = ("estop", "guard_open", "interlock_ok", "interlock_reason", "safety_reset")


@dataclass
class Machine:
    line: str
    name: str
    temperature: float = 25.0
    temp_limit: float = 90.0
    ambient: float = 25.0
    speed_rpm: float = 0.0
    speed_setpoint: float = 600.0
    setpoint_min: float = 0.0
    setpoint_max: float = 1500.0
    state: str = "RUNNING"
    parts_count: float = 0.0
    guard_open: bool = False
    estop: bool = False
    fault: str = ""          # latched fault (e.g. OVERTEMP) until a local reset
    vibration: float = 1.0
    heat_bias: float = 0.0   # simulation input: extra heat (bearing wear)

    @property
    def tag_prefix(self) -> str:
        return f"{self.line}.{self.name}"

    def interlock_reason(self) -> str:
        if self.estop:
            return "ESTOP"
        if self.guard_open:
            return "GUARD_OPEN"
        if self.fault:
            return self.fault
        return ""


@dataclass
class Plant:
    lines: dict[str, list[str]]
    machines: dict[str, Machine] = field(default_factory=dict)
    sim_time: float = 0.0
    events: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._lock = threading.RLock()
        for line, names in self.lines.items():
            for name in names:
                m = Machine(line, name)
                self.machines[m.tag_prefix] = m

    # ------------------------------------------------------------------ physics + independent interlocks
    def step(self, dt: float) -> None:
        with self._lock:
            self.sim_time += dt
            for m in self.machines.values():
                reason = m.interlock_reason()
                if reason:
                    # interlock: drive to safe state regardless of any requested setpoint
                    if m.state != ("FAULT" if m.fault else "STOPPED"):
                        self._event(m, "interlock_trip", reason)
                    m.state = "FAULT" if m.fault else "STOPPED"
                    m.speed_rpm = max(0.0, m.speed_rpm - 2000.0 * dt)
                else:
                    if m.state in ("STOPPED",) and not m.fault and m.speed_setpoint > 0:
                        m.state = "RUNNING"
                    target = m.speed_setpoint if m.state == "RUNNING" else 0.0
                    m.speed_rpm += (target - m.speed_rpm) * min(1.0, 2.0 * dt)
                heat = (m.speed_rpm / 1500.0) * 40.0 + m.heat_bias
                m.temperature += ((m.ambient + heat) - m.temperature) * min(1.0, 0.5 * dt)
                m.vibration = 1.0 + m.speed_rpm / 1000.0 + m.heat_bias / 10.0
                m.parts_count += max(0.0, m.speed_rpm) * dt / 60.0 * 0.1
                if m.temperature > m.temp_limit and m.fault != "OVERTEMP":
                    m.fault = "OVERTEMP"
                    self._event(m, "fault", "OVERTEMP")

    def _event(self, m: Machine, kind: str, detail: str) -> None:
        self.events.append({"at": time.time(), "sim_time": self.sim_time, "machine": m.tag_prefix, "kind": kind,
                            "detail": detail})
        self.events[:] = self.events[-500:]

    # ------------------------------------------------------------------ tags
    def tag_catalog(self) -> dict[str, dict[str, Any]]:
        cat: dict[str, dict[str, Any]] = {}
        for p, m in self.machines.items():
            cat[f"{p}.temperature"] = {"kind": "measurement", "unit": "degC"}
            cat[f"{p}.speed_rpm"] = {"kind": "measurement", "unit": "rpm"}
            cat[f"{p}.vibration"] = {"kind": "measurement", "unit": "mm/s"}
            cat[f"{p}.parts_count"] = {"kind": "counter", "unit": "parts"}
            cat[f"{p}.state"] = {"kind": "state"}
            cat[f"{p}.speed_setpoint"] = {"kind": "setpoint", "unit": "rpm", "min": m.setpoint_min,
                                          "max": m.setpoint_max}
            for s in ("estop", "guard_open", "interlock_ok", "interlock_reason"):
                cat[f"{p}.{s}"] = {"kind": "safety"}
        return cat

    def read(self, tag: str) -> Any:
        with self._lock:
            prefix, _, attr = tag.rpartition(".")
            m = self.machines.get(prefix)
            if m is None:
                raise KeyError(tag)
            if attr == "interlock_ok":
                return m.interlock_reason() == ""
            if attr == "interlock_reason":
                return m.interlock_reason()
            if attr in ("temperature", "speed_rpm", "vibration", "parts_count"):
                return round(float(getattr(m, attr)), 3)
            if attr in ("state", "speed_setpoint", "estop", "guard_open"):
                return getattr(m, attr)
            raise KeyError(tag)

    def predict_setpoint(self, tag: str, value: float, *, horizon: float = 300.0,
                         dt: float = 1.0) -> tuple[bool, str, float]:
        """Digital-twin dry run: simulate a copy of the machine at the requested setpoint for ``horizon`` seconds.

        Returns ``(ok, reason, peak_temperature)``. The real machine is not touched.
        """
        import copy

        with self._lock:
            prefix, _, attr = tag.rpartition(".")
            m = self.machines.get(prefix)
            if m is None or attr != "speed_setpoint":
                return False, "NOT_A_SETPOINT", 0.0
            twin = Plant({})
            twin.machines[prefix] = copy.deepcopy(m)
        tm = twin.machines[prefix]
        tm.speed_setpoint = min(max(float(value), tm.setpoint_min), tm.setpoint_max)
        peak = tm.temperature
        for _ in range(int(horizon / dt)):
            twin.step(dt)
            peak = max(peak, tm.temperature)
            if tm.fault:
                return False, f"TWIN_PREDICTS_{tm.fault}", round(peak, 2)
        return True, "OK", round(peak, 2)

    def request_setpoint(self, tag: str, value: float) -> tuple[bool, str, float]:
        """The plant's own acceptance logic for a setpoint request (independent of UAO and the gateway)."""
        with self._lock:
            prefix, _, attr = tag.rpartition(".")
            m = self.machines.get(prefix)
            if m is None or attr != "speed_setpoint":
                return False, "NOT_A_SETPOINT", 0.0
            reason = m.interlock_reason()
            if reason:
                return False, f"INTERLOCK_ACTIVE:{reason}", m.speed_setpoint
            clamped = min(max(float(value), m.setpoint_min), m.setpoint_max)
            m.speed_setpoint = clamped
            self._event(m, "setpoint", f"{clamped}")
            return True, "ACCEPTED" if clamped == float(value) else "CLAMPED", clamped


class PlantConsole:
    """Shop-floor actions (simulation only). Never reachable through the gateway API."""

    def __init__(self, plant: Plant) -> None:
        self.plant = plant

    def _m(self, machine: str) -> Machine:
        return self.plant.machines[machine]

    def press_estop(self, machine: str) -> None:
        with self.plant._lock:
            self._m(machine).estop = True

    def release_estop(self, machine: str) -> None:
        with self.plant._lock:
            self._m(machine).estop = False

    def open_guard(self, machine: str) -> None:
        with self.plant._lock:
            self._m(machine).guard_open = True

    def close_guard(self, machine: str) -> None:
        with self.plant._lock:
            self._m(machine).guard_open = False

    def wear_bearing(self, machine: str, heat_bias: float) -> None:
        with self.plant._lock:
            self._m(machine).heat_bias = float(heat_bias)

    def local_reset(self, machine: str) -> bool:
        """A technician's local reset: only succeeds once the cause is gone (temperature back below limit)."""
        with self.plant._lock:
            m = self._m(machine)
            if m.fault == "OVERTEMP" and m.temperature > m.temp_limit - 5:
                return False
            m.fault = ""
            if m.state == "FAULT":
                m.state = "STOPPED"
            return True


class PlantRunner:
    """Steps the simulation in a background thread (time can be accelerated for tests)."""

    def __init__(self, plant: Plant, *, period: float = 0.05, speedup: float = 1.0) -> None:
        self.plant = plant
        self.period = period
        self.speedup = speedup
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="plant-sim", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)

    def _run(self) -> None:
        last = time.monotonic()
        while not self._stop.wait(self.period):
            cur = time.monotonic()
            self.plant.step((cur - last) * self.speedup)
            last = cur
