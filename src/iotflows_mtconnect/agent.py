from __future__ import annotations

import logging
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from .machine import Machine
from .mtxml import PATH, Header, Observation, parse_header, parse_observations

REQUEST_TIMEOUT = 10.0
EVENTS = ("execution", "parts", "connect", "disconnect")

log = logging.getLogger("iotflows_mtconnect")


@dataclass(frozen=True)
class ExecutionEvent:
    device: str
    """MTConnect device name, e.g. "OKUMA"."""
    state: str
    """RUNNING, STOPPED or UNKNOWN."""
    execution: Optional[str] = None
    """Raw MTConnect Execution value, e.g. "ACTIVE", "READY". None while the agent is unreachable."""
    mode: Optional[str] = None
    """Raw ControllerMode value, e.g. "AUTOMATIC"."""
    timestamp: Optional[str] = None
    """Agent timestamp of the change. None for the initial snapshot and when the agent is unreachable."""


@dataclass(frozen=True)
class PartsEvent:
    device: str
    count: int
    """Parts made since the last event."""
    program: Optional[str] = None
    """"program - comment", or None if neither is known."""
    timestamp: Optional[str] = None


class MTConnectAgent:
    """Watches an MTConnect agent and calls listeners for:

    - ``execution`` (ExecutionEvent): a machine's state changes. On start, once per machine with its current state.
    - ``parts`` (PartsEvent): a machine made parts.
    - ``connect``: the agent is reachable (on start, and again after an outage).
    - ``disconnect`` (exception): the agent is unreachable. Every machine then gets an ``execution`` event with UNKNOWN.

    It reads /current once, then every change through /sample, so short states between polls aren't missed.
    """

    def __init__(self, url: str, *, interval: float = 2.0, automatic_only: bool = False) -> None:
        if not url:
            raise ValueError("MTConnectAgent needs the agent URL, e.g. http://192.168.1.50:5000")
        self.url = url.rstrip("/")
        self.interval = interval
        self.automatic_only = automatic_only
        self.machines: Dict[str, Machine] = {}  # MTConnect device name -> Machine
        self.connected = False
        self._emitted: Dict[str, str] = {}  # device name -> last emitted state
        self._next: Optional[Header] = None  # where to continue reading
        self._stopper: Optional[threading.Event] = None
        self._listeners: Dict[str, List[Callable[..., Any]]] = {event: [] for event in EVENTS}

    def on(self, event: str, listener: Optional[Callable[..., Any]] = None):
        """Add a listener. Also works as a decorator: ``@agent.on("execution")``."""
        if event not in self._listeners:
            raise ValueError(f'Unknown event "{event}". Use one of: {", ".join(EVENTS)}')
        if listener is None:
            return lambda fn: self.on(event, fn)
        self._listeners[event].append(listener)
        return listener

    def start(self) -> None:
        """Start polling on a background thread. Listeners are called on that thread."""
        if self._stopper:
            return
        self._stopper = threading.Event()
        threading.Thread(target=self._loop, args=(self._stopper,), name="mtconnect-agent", daemon=True).start()

    def run(self) -> None:
        """Poll on the current thread until stop() is called (e.g. from a listener) or Ctrl+C."""
        if self._stopper:
            raise RuntimeError("Already running")
        self._stopper = stopper = threading.Event()
        try:
            self._loop(stopper)
        finally:
            stopper.set()
            if self._stopper is stopper:
                self._stopper = None

    def stop(self) -> None:
        """Stop polling. No more events are emitted, even if a request is still in progress."""
        if self._stopper:
            self._stopper.set()
        self._stopper = None

    def _loop(self, stopper: threading.Event) -> None:
        down = False
        while not stopper.is_set():
            try:
                self._poll(stopper)
                if not self.connected:
                    self.connected = True
                    down = False
                    self._emit(stopper, "connect")
            except Exception as err:  # noqa: BLE001 - any failure means the agent can't be read right now
                if stopper.is_set():
                    break
                self._next = None
                self.connected = False
                if not down:
                    self._emit(stopper, "disconnect", err)
                down = True
                for machine in self.machines.values():
                    machine.execution = None  # nothing is known while the agent is unreachable
                    self._emit_state(stopper, machine)
            stopper.wait(self.interval)

    def _poll(self, stopper: threading.Event) -> None:
        """Read everything new since the last poll."""
        while not stopper.is_set():
            if not self._next:
                return self._read_current(stopper)

            xml = self._fetch("sample", {"from": self._next.next_sequence, "count": 1000})
            header = parse_header(xml)
            if not header or header.instance_id != self._next.instance_id:
                # Agent restarted, or we fell behind its buffer: start over
                self._next = None
                continue
            self._apply(stopper, parse_observations(xml), live=True)
            self._next = header
            if header.next_sequence > header.last_sequence:
                return  # caught up

    def _read_current(self, stopper: threading.Event) -> None:
        xml = self._fetch("current", {})
        header = parse_header(xml)
        if not header:
            raise RuntimeError("Unexpected response from /current")

        observations = parse_observations(xml)
        for name in dict.fromkeys(o.device for o in observations):
            machine = self.machines.get(name) or Machine(name, automatic_only=self.automatic_only)
            machine.select_data_items(observations)
            if "Execution" in machine.data_items:  # skips e.g. the "Agent" device
                self.machines[name] = machine
        # Part counts already on the machine are the baseline; after an outage, parts made meanwhile are counted
        self._apply(stopper, observations, live=False)
        self._next = header

    def _apply(self, stopper: threading.Event, observations: List[Observation], live: bool) -> None:
        for o in observations:
            machine = self.machines.get(o.device)
            if not machine:
                continue
            parts = machine.apply(o, live)
            if parts > 0:
                self._emit(stopper, "parts", PartsEvent(machine.name, parts, machine.program, o.timestamp))
            # Live changes are emitted as they happen; a snapshot only once it's fully applied
            if live:
                self._emit_state(stopper, machine, o.timestamp)
        if not live:
            for machine in self.machines.values():
                self._emit_state(stopper, machine)

    def _emit_state(self, stopper: threading.Event, machine: Machine, timestamp: Optional[str] = None) -> None:
        state = machine.state
        if self._emitted.get(machine.name) == state:
            return
        self._emitted[machine.name] = state
        self._emit(stopper, "execution", ExecutionEvent(machine.name, state, machine.execution, machine.mode, timestamp))

    def _emit(self, stopper: threading.Event, event: str, *args: Any) -> None:
        if stopper.is_set():
            return
        for listener in list(self._listeners[event]):
            try:
                listener(*args)
            except Exception:  # noqa: BLE001 - a listener error must not stop polling
                log.exception('Error in MTConnectAgent "%s" listener', event)

    def _fetch(self, request: str, params: Dict[str, Any]) -> str:
        query = urllib.parse.urlencode({"path": PATH, **params})
        try:
            with urllib.request.urlopen(f"{self.url}/{request}?{query}", timeout=REQUEST_TIMEOUT) as response:
                return response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as err:
            xml = err.read().decode("utf-8", errors="replace")
            # An MTConnectError (e.g. OUT_OF_RANGE) has no nextSequence; callers handle it through parse_header()
            if "<MTConnectError" in xml:
                return xml
            raise RuntimeError(f"HTTP {err.code}") from None
