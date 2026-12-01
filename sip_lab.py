"""Prepare Asterisk config or provision the loopback LiveKit SIP ingress."""
import argparse
import asyncio
from ipaddress import IPv4Address, ip_network
import os
import re

from livekit import api

from voice_config import AGENT_NAME, ROOT, load_settings

NAME = "mtn-private-inbound-6001"
RULE = "mtn-private-ai-6001"
LAN_RANGES = tuple(ip_network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def prepare_asterisk():
    addresses = ("LAB_PBX_IPV4", "LAB_PHONE_6002_IPV4", "LAB_PHONE_6003_IPV4")
    passwords = ("LAB_PASSWORD_6002", "LAB_PASSWORD_6003")
    values = {name: os.environ[name] for name in (*addresses, *passwords)}
    for name in addresses:
        ip = IPv4Address(values[name])
        if not any(ip in subnet for subnet in LAN_RANGES):
            raise ValueError(f"{name} must be a private IPv4 address.")
    for name in passwords:
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", values[name]):
            raise ValueError(f"{name} must contain 20–80 letters, digits, underscores or hyphens.")
    if values[passwords[0]] == values[passwords[1]]:
        raise ValueError("Use different handset passwords.")
    source = ROOT / "sip-lab"
    target = ROOT / "data" / "sip-lab"
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    pjsip = (source / "pjsip.conf.template").read_text(encoding="utf-8")
    for name, value in values.items():
        pjsip = pjsip.replace(f"@{name}@", value)
    path = target / "pjsip.conf"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(pjsip)
    for name in ("extensions.conf", "rtp.conf"):
        (target / name).write_bytes((source / name).read_bytes())
    print(f"Asterisk configuration generated in {target}")


async def provision():
    url = os.environ.get("LIVEKIT_URL", "")
    if url != "ws://127.0.0.1:7880" or os.getenv("VOICE_SIP_LAB") != "1":
        raise ValueError("Set VOICE_SIP_LAB=1 and LIVEKIT_URL=ws://127.0.0.1:7880 for this private lab.")
    async with api.LiveKitAPI() as lk:
        trunks = await lk.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest(numbers=["6001"]))
        trunk = next((entry for entry in trunks.items if entry.name == NAME), None)
        if trunk is None:
            trunk = await lk.sip.create_inbound_trunk(api.CreateSIPInboundTrunkRequest(
                trunk=api.SIPInboundTrunkInfo(name=NAME, numbers=["6001"], allowed_addresses=["127.0.0.1/32"]),
            ))
        if list(trunk.allowed_addresses) != ["127.0.0.1/32"] or list(trunk.numbers) != ["6001"]:
            raise ValueError("Existing lab trunk does not match the loopback-only route.")
        rules = await lk.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest(trunk_ids=[trunk.sip_trunk_id]))
        rule = next((entry for entry in rules.items if entry.name == RULE), None)
        if rule is None:
            rule = await lk.sip.create_dispatch_rule(api.CreateSIPDispatchRuleRequest(
                dispatch_rule=api.SIPDispatchRuleInfo(
                    name=RULE, trunk_ids=[trunk.sip_trunk_id], hide_phone_number=True,
                    rule=api.SIPDispatchRule(
                        dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix="private-sip-"),
                    ),
                    room_config=api.RoomConfiguration(agents=[api.RoomAgentDispatch(agent_name=AGENT_NAME)]),
                ),
            ))
        if (list(rule.trunk_ids) != [trunk.sip_trunk_id]
                or rule.rule.dispatch_rule_individual.room_prefix != "private-sip-"
                or [agent.agent_name for agent in rule.room_config.agents] != [AGENT_NAME]):
            raise ValueError("Existing SIP dispatch rule does not match the private lab.")
        print(f"Configured private inbound trunk {trunk.sip_trunk_id} and rule {rule.sip_dispatch_rule_id}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("prepare-asterisk", "provision"))
    args = parser.parse_args()
    load_settings()
    if args.operation == "prepare-asterisk":
        prepare_asterisk()
    else:
        asyncio.run(provision())
