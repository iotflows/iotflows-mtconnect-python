# iotflows-mtconnect

Watch an MTConnect agent for each machine's execution state and the parts it makes. No dependencies.

```bash
pip install iotflows-mtconnect
```

Requires Python 3.9+. The Python version of [`@iotflows/mtconnect`](https://www.npmjs.com/package/@iotflows/mtconnect). It works the same way.

```python
from iotflows_mtconnect import MTConnectAgent

agent = MTConnectAgent("https://demo.mtconnect.org")

agent.on("execution", lambda e: print(e.device, e.state))          # OKUMA RUNNING
agent.on("parts", lambda e: print(e.device, e.count, e.program))   # OKUMA 1 IMTS-2022-1E-MM.MIN

agent.run()  # blocks until Ctrl+C or agent.stop()
```

Use `agent.start()` instead to poll on a background thread, and `agent.stop()` to end it. Listeners also work as decorators:

```python
@agent.on("execution")
def on_execution(e):
    print(e.device, e.state)
```

## Events

| Event        | Argument | When |
|--------------|----------|------|
| `execution`  | `ExecutionEvent(device, state, execution, mode, timestamp)` | A machine's state changes. On start, one event per machine with its current state. |
| `parts`      | `PartsEvent(device, count, program, timestamp)` | A machine made `count` parts. `program` is "program - comment". |
| `connect`    | | The agent is reachable (on start, and again after an outage). |
| `disconnect` | `error` | The agent is unreachable. Every machine then gets an `execution` event with `UNKNOWN`. |

`device` is the MTConnect device name. `state` is `"RUNNING"`, `"STOPPED"` or `"UNKNOWN"`. `execution` is the raw MTConnect value (`ACTIVE`, `READY`, …), or `None` while the agent is unreachable. `timestamp` is the agent's time for the change. It's `None` for the initial state, because that may be hours old.

Listeners run on the polling thread. An exception in a listener is logged (logger `iotflows_mtconnect`) and polling continues.

## How it decides

**State**
- `Execution` `ACTIVE` → `RUNNING`.
- `UNAVAILABLE`, or the agent can't be reached → `UNKNOWN`.
- Anything else (`READY`, `INTERRUPTED`, `FEED_HOLD`, …) → `STOPPED`.
- With `automatic_only=True`, `ACTIVE` only counts as `RUNNING` when `ControllerMode` is `AUTOMATIC`.

**Parts**
- Every increase of `PartCount` is counted. `TARGET`, `REMAINING`, `BAD`, `ABORTED` and `FAILED` counters are ignored.
- If the counter goes down, it was reset, so its new value is counted as new parts.
- After an outage, parts made in the meantime are counted.
- Machines without a `PartCount` count one part each time `Execution` becomes `PROGRAM_COMPLETED`.

It reads `/current` once, then every change through `/sample`, so brief states between polls (like a 0.25 s `PROGRAM_COMPLETED`) aren't missed. Only the five data items it uses are requested.

## Send to IoTFlows

With [`iotflows-device`](https://pypi.org/project/iotflows-device/):

```python
from iotflows_device import IoTFlowsDevice
from iotflows_mtconnect import MTConnectAgent

iotflows = IoTFlowsDevice(username="dev_xxxxxxxx", password="xxxxxxxx")
iotflows.connect()

agent = MTConnectAgent("http://192.168.1.50:5000")
agent.on("execution", lambda e: iotflows.asset(e.device).execution(e.state))
agent.on("parts", lambda e: iotflows.asset(e.device).count(e.count, part_name=e.program))
agent.run()
```

This assumes each IoTFlows asset has the same name as its MTConnect device. To find the MTConnect device names, open `<agent>/probe` in a browser and look for `<Device name="...">`.

### Ready-to-run gateway

[`examples/gateway`](./examples/gateway) is a complete gateway with a config file, name mapping (`OKUMA` → `Line 10`) and logging:

```bash
pip install iotflows-device iotflows-mtconnect
cd examples/gateway
cp config.example.json config.json   # then edit config.json
python gateway.py
```

You should see:

```
2026-12-02 10:00:00,000 Connected to IoTFlows
2026-12-02 10:00:00,400 Line 10  RUNNING  (ACTIVE)
2026-12-02 10:00:00,400 Press 4  STOPPED  (READY)
2026-12-02 10:00:00,401 Watching http://192.168.1.50:5000
```

| Setting          | Description |
|------------------|-------------|
| `agentUrl`       | MTConnect agent, e.g. `http://192.168.1.50:5000` |
| `username`, `password` | IoTFlows device credentials |
| `machines`       | MTConnect device name → IoTFlows asset (name, custom identifier or `asset_uuid`). If you leave this out, each MTConnect device is matched to the asset with the same name. Devices that aren't listed are ignored. |
| `automaticOnly`  | `true`: count as RUNNING only when ControllerMode is AUTOMATIC |

Each part is published with the program name (plus program comment, if any) as its part name. Times are recorded when IoTFlows receives the data, at most one poll interval (2 s) late. Agent timestamps aren't sent, because machine clocks are often wrong.

It stays connected to IoTFlows. If it stops for any reason, IoTFlows sets the assets to `UNKNOWN`. To keep it running permanently on Linux, use systemd, in `/etc/systemd/system/mtconnect-gateway.service`:

```ini
[Unit]
Description=IoTFlows MTConnect Gateway
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=/opt/iotflows-mtconnect-gateway
ExecStart=/usr/bin/python3 gateway.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now mtconnect-gateway
journalctl -u mtconnect-gateway -f
```

## Options

```python
MTConnectAgent(url,
    interval=2.0,          # poll every 2 s
    automatic_only=False,
)
```

## Development

```bash
pip install -e ".[test]"
pytest
```

## License

Apache-2.0
