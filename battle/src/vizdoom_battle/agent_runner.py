"""最小Agent lifecycleとUDS Runner。stdout/stderrはログ専用。"""

import argparse
from pathlib import Path
from importlib import import_module
import random
from typing import Protocol

from vizdoom_battle.agent_session import Session, terminal_on_error
from vizdoom_battle.game_io import PublicObservation, SafeAction
from vizdoom_battle.profiles import COMPETITION_AI_VS_AI, AgentRequirements, GameIO, STANDARD_PROFILES
from vizdoom_battle.protocol import (
    Message, MessageType as Kind, ProtocolError, decode_control, decode_observation, encode_control,
    validate_wire_io,
)
from vizdoom_battle.participant_control import agent_preparation
from vizdoom_battle.transport import Connection, connect


class Agent(Protocol):
    def reset(self, io: GameIO) -> None: ...
    def act(self, observation: PublicObservation) -> SafeAction: ...
    def close(self) -> None: ...


class RandomAgent:
    def __init__(self, seed: int = 0):
        self.random = random.Random(seed)
        self.io = None

    def reset(self, io: GameIO) -> None:
        self.io = io

    def act(self, observation: PublicObservation) -> SafeAction:
        if self.io is None:
            raise RuntimeError("reset must precede act")
        spec = self.io.action
        pressed = {button for button in spec.buttons if self.random.randrange(2)}
        for group in spec.exclusive_groups:
            active = pressed.intersection(group)
            if len(active) > 1:
                pressed.difference_update(active)
                pressed.add(self.random.choice(sorted(active)))
        return SafeAction(tuple(int(b in pressed) for b in spec.buttons),
                          self.random.uniform(spec.turn_delta.minimum, spec.turn_delta.maximum),
                          self.random.randint(spec.weapon_min, spec.weapon_max))

    def close(self) -> None:
        pass


class AgentRunner(Session):
    def __init__(self, connection: Connection, match_id: str, requirements: AgentRequirements, agent: Agent):
        super().__init__(connection, match_id)
        try:
            self.requirements = AgentRequirements.model_validate(requirements)
            self.io = self.requirements.required_io
            validate_wire_io(self.io)
        except Exception:
            self.close()
            raise
        self.agent = agent

    @terminal_on_error
    def _run(self) -> str:
        self.require_state({"NEW"})
        offer = self.receive(Kind.INIT)
        if (not isinstance(offer, dict) or set(offer) != {
                "match_id", "slot", "profile_id", "profile_version", "io", "fingerprint"}
                or offer["match_id"] != self.match_id
                or type(offer["slot"]) is not int or offer["slot"] not in (0, 1)
                or not isinstance(offer["profile_id"], str)
                or not isinstance(offer["profile_version"], str)
                or GameIO.model_validate(offer["io"]) != self.io
                or offer["fingerprint"] != self.io.fingerprint):
            raise ProtocolError("incompatible INIT offer")
        self.send(Kind.INIT, self.requirements.model_dump(mode="json"))
        self.state = "READY"
        competition = (offer["profile_id"], offer["profile_version"]) == (
            COMPETITION_AI_VS_AI.id, COMPETITION_AI_VS_AI.version)
        last_tic = None
        end_only = False
        while True:
            message = self.connection.receive()
            if message.match != self.key or message.step != self.step:
                raise ProtocolError("match/step mismatch")
            if message.kind == Kind.ERROR:
                raise ProtocolError("server reported error")
            if end_only and message.kind != Kind.MATCH_END:
                raise ProtocolError("expected MATCH_END after interrupted ACTION send")
            if message.kind == Kind.MATCH_END:
                self.require_state({"READY", "ACTIVE"})
                payload = decode_control(message.payload)
                if not isinstance(payload, dict) or set(payload) != {"reason"} or type(payload["reason"]) is not str:
                    raise ProtocolError("invalid MATCH_END")
                return payload["reason"]
            if message.kind == Kind.RESET:
                self.require_state({"READY"})
                if decode_control(message.payload) != {}:
                    raise ProtocolError("invalid RESET")
                self.agent.reset(self.io)
                self.send(Kind.RESET, {})
                self.state = "ACTIVE"
            elif message.kind == Kind.OBSERVATION:
                self.require_state({"ACTIVE"})
                observation = decode_observation(self.io, message.payload)
                if last_tic is not None:
                    delta = observation.tic - last_tic
                    interval = self.io.decision_interval
                    if delta < interval or delta % interval or (not competition and delta != interval):
                        raise ProtocolError("observation tic sequence mismatch")
                action = self.agent.act(observation)
                try:
                    self.connection.send(Message(Kind.ACTION, self.key, self.step,
                                                 encode_control(action.to_payload())),
                                         read_after_disconnect=competition)
                except (BrokenPipeError, ConnectionResetError):
                    if not competition:
                        raise
                    end_only = True
                last_tic = observation.tic
                self.step += 1
            else:
                raise ProtocolError("unexpected message type")

    def run(self) -> str:
        try:
            return self._run()
        finally:
            try:
                self.agent.close()
            finally:
                self.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True, type=Path)
    parser.add_argument("--match-id", required=True)
    parser.add_argument("--profile", default="duel-ai-vs-ai")
    parser.add_argument("--profile-version", default="1.0.0")
    parser.add_argument("--slot", required=True, type=int, choices=(0, 1))
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=5.)
    parser.add_argument("--agent-module", help="Python module in the Agent image exposing create_agent(seed)")
    args = parser.parse_args()
    with agent_preparation() as ready:
        io = STANDARD_PROFILES.resolve(args.profile, args.profile_version).io_for(args.slot)
        if args.agent_module:
            agent = import_module(args.agent_module).create_agent(args.seed)
        else:
            agent = RandomAgent(args.seed)
        profile_id = "submission" if args.agent_module else "random"
        requirements = AgentRequirements(agent_profile_id=profile_id, agent_profile_version="1.0.0", required_io=io)
        ready()
        AgentRunner(connect(args.socket, args.timeout), args.match_id, requirements, agent).run()


if __name__ == "__main__":
    main()
