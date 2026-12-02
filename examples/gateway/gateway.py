# MTConnect -> IoTFlows: publishes each machine's execution state and part counts to its IoTFlows asset.
# Settings are in config.json next to this file (copy config.example.json).
# Usage: pip install iotflows-device iotflows-mtconnect && python gateway.py
import json
import logging
import sys
from pathlib import Path

from iotflows_device import IoTFlowsDevice
from iotflows_mtconnect import MTConnectAgent

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("gateway")

config_file = Path(__file__).with_name("config.json")
if not config_file.exists():
    sys.exit("Missing config.json: copy config.example.json to config.json and fill in your settings.")
config = json.loads(config_file.read_text())

iotflows = IoTFlowsDevice(username=config["username"], password=config["password"])
agent = MTConnectAgent(config["agentUrl"], automatic_only=config.get("automaticOnly", False))

# MTConnect device name -> IoTFlows asset, from config["machines"] (or the same name if there's no list)
assets = {}


def asset_for(device):
    if device not in assets:
        machines = config.get("machines")
        key = machines.get(device) if machines else device
        asset = None
        try:
            if key:
                asset = iotflows.asset(key)
        except LookupError as err:
            log.info("Ignoring MTConnect device %s: %s", device, err)
        assets[device] = asset
    return assets[device]


@agent.on("execution")
def on_execution(e):
    asset = asset_for(e.device)
    if not asset:
        return
    log.info("%s  %s  (%s)", asset.custom_name, e.state, e.execution or "agent unreachable")
    try:
        asset.execution(e.state)
    except Exception as err:
        log.info("Publish failed: %s", err)


@agent.on("parts")
def on_parts(e):
    asset = asset_for(e.device)
    if not asset:
        return
    log.info("%s  +%d part(s)  %s", asset.custom_name, e.count, e.program or "")
    try:
        asset.count(e.count, part_name=e.program)
    except Exception as err:
        log.info("Publish failed: %s", err)


agent.on("connect", lambda: log.info("Watching %s", config["agentUrl"]))
agent.on("disconnect", lambda err: log.info("Agent unreachable, retrying: %s", err))

try:
    iotflows.connect()
    log.info("Connected to IoTFlows")
    agent.run()  # until Ctrl+C
except KeyboardInterrupt:
    pass
except Exception as err:
    sys.exit(str(err))
finally:
    iotflows.disconnect()
