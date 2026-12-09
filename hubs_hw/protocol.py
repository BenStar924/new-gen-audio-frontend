"""Messages between this console and the Master Controller.

The console's backend writes a message to its A2B transceiver over I2C, and
the A2B network (already done; nothing here touches it) carries it to the
Master Controller. The Master Controller's messages come back the same way
and are read over I2C.

Everything about the bytes is in this file. The layout below is a
PLACEHOLDER so the rest can be built and tested: replace the constants and
encode()/decode() with the real format (TODO(protocol)). Nothing outside
this file depends on the bytes, only on the message names and fields.

Lanes are named by their place on the chain (lane-3 -> 3), not by the
number a site shows on screen: Settings can renumber lanes, the chain
doesn't change.
"""

# ---------------------------------------------------------------- where

I2C_ADDRESS = 0x68     # TODO(protocol): the address the messages go to
TX_REGISTER = 0x80     # TODO(protocol): where an outgoing message is written
RX_REGISTER = 0x81     # TODO(protocol): where an incoming message is read
FRAME_BYTES = 4        # TODO(protocol): bytes per message

# ---------------------------------------------------------------- what

# This console -> the Master Controller.
OUTGOING = {
    "call":          0x01,  # lane: answer it if it's ringing, otherwise call it
    "hangup":        0x02,  # lane: end this console's call
    "hold":          0x03,  # lane: put this console's call on hold
    "restart_audio": 0x04,  # lane: restart that lane's audio (Master Console only)
    "ping":          0x05,  # no lane: "are you there?", sent when it's been quiet
}

# The Master Controller -> this console.
INCOMING = {
    0x10: "lane_state",     # lane, state: a lane's call state changed
    0x11: "pong",           # the answer to ping (any message also counts)
}

# Lane states as the Master Controller reports them, and what the UI calls
# them (API.md, lane call states). "active" (in this console's own call) is
# the backend's to decide, so it isn't in this list.
LANE_STATES = {
    0: "idle",
    1: "ringing",
    2: "busy",      # in a call on another console
    3: "held",      # on hold
}


# ---------------------------------------------------------------- bytes

def lane_address(lane_id):
    """lane-3 -> 3: a lane's place on the chain."""
    return int(lane_id.rsplit("-", 1)[1])


def encode(kind, lane_id=None):
    """The bytes for an outgoing message. TODO(protocol): real layout.
    Placeholder: [type, lane, 0, 0]."""
    lane = lane_address(lane_id) if lane_id else 0
    return bytes([OUTGOING[kind], lane & 0xFF, 0, 0])


def decode(frame):
    """An incoming message as (name, fields), or None when there's nothing
    to read. TODO(protocol): real layout. Placeholder: [type, lane, state,
    0]; an all-zero frame means "no message"."""
    if not frame or len(frame) < FRAME_BYTES or not any(frame):
        return None
    name = INCOMING.get(frame[0])
    if name is None:
        return ("unknown", {"type": frame[0], "raw": bytes(frame).hex()})
    if name == "lane_state":
        state = LANE_STATES.get(frame[2])
        if state is None:
            return ("unknown", {"type": frame[0], "raw": bytes(frame).hex()})
        return (name, {"lane_id": "lane-%d" % frame[1], "state": state})
    return (name, {})
