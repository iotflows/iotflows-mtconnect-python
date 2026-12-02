import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from iotflows_mtconnect import MTConnectAgent
from iotflows_mtconnect.machine import Machine
from iotflows_mtconnect.mtxml import Header, Observation, parse_header, parse_observations

# Real responses captured from https://demo.mtconnect.org
FIXTURES = Path(__file__).parent / "fixtures"
CURRENT = (FIXTURES / "current.xml").read_text()
SAMPLE = (FIXTURES / "sample.xml").read_text()


def test_parse_header_reads_sequences_and_returns_none_for_an_mtconnect_error():
    assert parse_header(SAMPLE) == Header(instance_id="1791887049", next_sequence=192660809, last_sequence=192660808)
    assert parse_header('<MTConnectError><Header instanceId="1"/><Errors/></MTConnectError>') is None


def test_parse_observations_reads_every_device_sorted_by_sequence_including_empty_elements():
    observations = parse_observations(CURRENT)
    assert sorted({o.device for o in observations}) == ["Mazak", "OKUMA"]
    sequences = [o.sequence for o in observations]
    assert sequences == sorted(sequences)
    comment = next(o for o in observations if o.data_item_id == "program_cmt")
    assert comment.value == ""
    assert comment.sub_type == "MAIN"


def machine_from(xml, name, **options):
    observations = parse_observations(xml)
    machine = Machine(name, **options)
    machine.select_data_items(observations)
    for o in observations:
        if o.device == name:
            machine.apply(o, False)
    return machine


def obs(type_, data_item_id, value):
    return Observation(device=None, type=type_, data_item_id=data_item_id, sub_type=None, sequence=0, timestamp=None, value=value)


def test_machine_follows_the_right_data_items_skipping_unwanted_subtypes():
    mazak = machine_from(CURRENT, "Mazak")
    assert mazak.data_items == {
        "Execution": "execution",
        "ControllerMode": "mode",
        "PartCount": "PartCountAct",
        "Program": "program",  # MAIN, not ACTIVE
        "ProgramComment": "program_cmt",
    }
    assert mazak.state == "RUNNING"
    assert mazak.program == "101010"


def test_machine_counts_increments_and_counter_resets_and_ignores_unavailable():
    okuma = machine_from(CURRENT, "OKUMA")  # count is 0

    def count(value):
        return okuma.apply(obs("PartCount", "Lppartcount", value), True)

    assert count("3") == 3
    assert count("3") == 0
    assert count("UNAVAILABLE") == 0
    assert count("4") == 1
    assert count("1") == 1  # reset to 0, then one more part
    assert count("0") == 0


def test_machine_without_a_part_counter_counts_a_completed_program_only_once_and_only_live():
    machine = Machine("M")
    machine.data_items = {"Execution": "ex"}

    def run(value, live=True):
        return machine.apply(obs("Execution", "ex", value), live)

    assert run("PROGRAM_COMPLETED", False) == 0
    assert run("ACTIVE") == 0
    assert run("PROGRAM_COMPLETED") == 1
    assert run("PROGRAM_COMPLETED") == 0


def test_machine_state_active_is_running_only_in_automatic_with_automatic_only_unavailable_is_unknown():
    machine = Machine("M", automatic_only=True)
    machine.data_items = {"Execution": "ex", "ControllerMode": "mode"}
    assert machine.state == "UNKNOWN"
    machine.apply(obs("Execution", "ex", "ACTIVE"), True)
    machine.apply(obs("ControllerMode", "mode", "MANUAL"), True)
    assert machine.state == "STOPPED"
    machine.apply(obs("ControllerMode", "mode", "AUTOMATIC"), True)
    assert machine.state == "RUNNING"
    machine.apply(obs("Execution", "ex", "UNAVAILABLE"), True)
    assert machine.state == "UNKNOWN"


class FakeAgent:
    """Serves the captured /current, then the captured /sample, then empty samples."""

    def __init__(self):
        next_sequence = parse_header(SAMPLE).next_sequence
        empty = (
            f'<MTConnectStreams><Header instanceId="1791887049" nextSequence="{next_sequence}" '
            f'lastSequence="{next_sequence - 1}"/><Streams/></MTConnectStreams>'
        )
        fake = self
        self.samples = 0
        self.requests = 0

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fake.requests += 1
                if self.path.startswith("/current"):
                    body = CURRENT
                else:
                    body = SAMPLE if fake.samples == 0 else empty
                    fake.samples += 1
                data = body.encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def record(agent):
    events = []
    agent.on("execution", lambda e: events.append(f"{e.device} {e.state} {e.execution}"))
    agent.on("parts", lambda e: events.append(f"{e.device} +{e.count} {e.program}"))
    agent.on("connect", lambda: events.append("connect"))
    agent.on("disconnect", lambda err: events.append("disconnect"))
    return events


@pytest.fixture
def started():
    fake = FakeAgent()
    agent = MTConnectAgent(fake.url, interval=0.05)
    yield fake, agent
    agent.stop()
    fake.close()


def test_agent_emits_the_snapshot_then_every_change_in_order_then_unknown_when_unreachable(started):
    fake, agent = started
    events = record(agent)
    agent.start()
    time.sleep(0.4)

    assert events == [
        "Mazak RUNNING ACTIVE",
        "OKUMA RUNNING ACTIVE",
        "connect",
        "OKUMA STOPPED PROGRAM_COMPLETED",  # lasted 0.25 s on the real machine
        "OKUMA +1 IMTS-2022-1E-MM.MIN",
        "OKUMA +1 IMTS-2022-4B-MM.MIN",
        "OKUMA RUNNING ACTIVE",
    ]

    events.clear()
    fake.close()
    time.sleep(0.4)
    assert events == ["disconnect", "Mazak UNKNOWN None", "OKUMA UNKNOWN None"]


def test_agent_stop_ends_polling_right_away(started):
    fake, agent = started
    agent.start()
    time.sleep(0.2)
    agent.stop()
    time.sleep(0.05)
    after = fake.requests
    time.sleep(0.2)
    assert fake.requests == after


def test_a_failing_listener_does_not_stop_polling(started):
    fake, agent = started
    events = record(agent)
    agent.on("execution", lambda e: 1 / 0)
    agent.start()
    time.sleep(0.4)
    assert "OKUMA RUNNING ACTIVE" in events[3:]
    assert agent.connected


def test_run_blocks_until_stop_is_called_from_a_listener(started):
    fake, agent = started
    agent.on("connect", agent.stop)
    agent.run()  # returns
    assert agent.connected
