"""Map validated Human input to public Game I/O with bounded input lifetime."""

from collections import deque
import threading
import time
from typing import Literal

from pydantic import Field

from vizdoom_battle.game_io import PublicObservation, SafeAction
from vizdoom_battle.profiles import GameIO, StrictModel


INPUT_TTL_NS = 250_000_000
INPUT_IDLE_NS = 5_000_000_000
MOUSE_DEGREES_PER_UNIT = .15

Key = Literal["w", "s", "a", "d", "space", "lshift", "rshift", "e"]
BUTTON_KEYS = {"move_forward": {"w"}, "move_backward": {"s"}, "move_left": {"a"},
               "move_right": {"d"}, "attack": {"space"}, "speed": {"lshift", "rshift"},
               "use": {"e"}}


class HumanInput(StrictModel):
    seq: int = Field(ge=0, le=2**64 - 1)
    sent_ns: int = Field(ge=0, le=2**64 - 1)
    active: bool
    keys: tuple[Key, ...] = Field(max_length=8)
    attack: bool
    dx: float = Field(ge=-2048, le=2048)
    weapon: int = Field(ge=0, le=7)


class HumanInputController:
    def __init__(self, *, measure: bool = False):
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.io: GameIO | None = None
        self.frame: PublicObservation | None = None
        self.reset_at = 0
        self.last_input_at: int | None = None
        self.last_active_at: int | None = None
        self.last_seq = -1
        self.pressed: set[str] = set()
        self.turn = 0.
        self.turn_at = 0
        self.weapon = 0
        self.weapon_at = 0
        self.actions = self.nonzero_actions = self.expired_actions = self.frames_dropped = 0
        # Private, opt-in K12 audit samples. Never included in the public MatchResult.
        self.timing = deque(maxlen=1200) if measure else None
        self.input_applied_at = 0

    def _clear_input(self) -> None:
        self.pressed.clear()
        self.turn = 0.
        self.turn_at = 0
        self.weapon = 0
        self.weapon_at = 0

    def _expire_edges(self, now: int) -> None:
        if now - self.turn_at >= INPUT_TTL_NS:
            self.turn, self.turn_at = 0., 0
        if now - self.weapon_at >= INPUT_TTL_NS:
            self.weapon, self.weapon_at = 0, 0

    def reset(self, io: GameIO) -> None:
        with self.lock:
            self.io = io
            self.reset_at = time.monotonic_ns()
            self.last_input_at = self.last_active_at = None
            self._clear_input()

    def _check_input_deadline(self, now: int) -> None:
        last_active = self.reset_at if self.last_active_at is None else self.last_active_at
        if self.io is not None and now - last_active >= INPUT_IDLE_NS:
            raise TimeoutError("active Human input stopped")

    def apply_input(self, event: HumanInput) -> None:
        if (event.seq <= self.last_seq or len(set(event.keys)) != len(event.keys)
                or (not event.active and (event.keys or event.attack or event.dx or event.weapon))):
            raise ValueError("invalid Human input")
        self.last_seq = event.seq
        with self.lock:
            now = time.monotonic_ns()
            self._check_input_deadline(now)
            if event.sent_ns > now:
                raise ValueError("Human input timestamp is in the future")
            if self.io is None or event.sent_ns < self.reset_at or now - event.sent_ns >= INPUT_TTL_NS:
                return
            if self.last_input_at is not None and event.sent_ns < self.last_input_at:
                raise ValueError("Human input timestamp went backwards")
            if self.last_input_at is None or now - self.last_input_at >= INPUT_TTL_NS or not event.active:
                self._clear_input()
            self.last_input_at = event.sent_ns
            if not event.active:
                return
            self.last_active_at = event.sent_ns
            if self.timing is not None:
                self.input_applied_at = now
            self.pressed = {button for button, keys in BUTTON_KEYS.items() if keys.intersection(event.keys)}
            if event.attack:
                self.pressed.add("attack")
            self._expire_edges(now)
            if event.dx:
                self.turn_at = self.turn_at or event.sent_ns
                self.turn = max(-360., min(360., self.turn + event.dx * MOUSE_DEGREES_PER_UNIT))
            if event.weapon:
                self.weapon, self.weapon_at = event.weapon, event.sent_ns

    def act(self, observation: PublicObservation) -> SafeAction:
        with self.lock:
            if self.io is None:
                raise RuntimeError("reset must precede act")
            spec = self.io.action
            if self.stopped.is_set():
                return SafeAction((0,) * len(spec.buttons), 0., 0)
            if self.frame is not None:
                self.frames_dropped += 1
            self.frame = observation
            now = time.monotonic_ns()
            if self.last_input_at is not None and now - self.last_input_at >= INPUT_TTL_NS:
                self._clear_input()
                self.expired_actions += 1
            self._expire_edges(now)
            pressed = self.pressed.copy()
            for group in spec.exclusive_groups:
                if len(pressed.intersection(group)) > 1:
                    pressed.difference_update(group)
            turn = max(spec.turn_delta.minimum, min(spec.turn_delta.maximum, self.turn))
            action = SafeAction(tuple(int(b in pressed) for b in spec.buttons), turn,
                                self.weapon if self.weapon <= spec.weapon_max else 0)
            self.turn, self.turn_at = 0., 0
            self.weapon, self.weapon_at = 0, 0
            self.actions += 1
            self.nonzero_actions += int(any(action.buttons) or action.turn_delta != 0 or action.weapon != 0)
            if self.timing is not None and observation.tic % 7 == 0:
                received = self.last_active_at if self.last_active_at == self.last_input_at else None
                if received is None or now - received >= INPUT_TTL_NS:
                    received = None
                self.timing.append((observation.tic, received,
                                    self.input_applied_at if received is not None else None,
                                    now, time.monotonic_ns()))
            return action

    def close(self) -> None:
        with self.lock:
            self.stopped.set()
            self._clear_input()
            self.frame = None
