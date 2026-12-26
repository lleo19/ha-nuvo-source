"""Constants for the NuvoNet Adapter source integration.

Active constants are interleaved with the code that uses them; unused
protocol values are grouped at the bottom in a single SPEC-REFERENCE
block (kept so future improvements have the vocabulary at hand).
"""

DOMAIN = "nuvo_source"

CONF_SERIAL_PORT = "serial_port"          # port URL: /dev/ttyUSB* or socket://host:port
CONF_SOURCES = "sources"                  # [{source_number, name, target_player}]
CONF_SOURCE_NUMBER = "source_number"      # 1-6, must be unique per NNA link
CONF_SOURCE_NAME = "source_name"           # max 16 chars (spec §3.7)
CONF_TARGET_PLAYER = "target_player"      # the target media_player entity_id

# Serial params (from spec §2.0) [1]
BAUD_RATE = 57600

# Delimiters [1]
CMD_END = "\r"
ERROR_RESPONSE = "#?"

# NNA → Source events (unsolicited / requests) [1]
NNA_PING = "#PING"
NNA_RESTART = "#RESTART"
NNA_FWUPDATE = "#FWUPDATE"

# Button codes [1]
BTN_OK = 1
BTN_PLAYPAUSE = 2
BTN_PREV = 3
BTN_NEXT = 4

# Play modes [1] (only the three _map_mode() emits)
MODE_IDLE = 1
MODE_PLAYING = 2
MODE_PAUSED = 3


# ── SPEC-REFERENCE ─────────────────────────────────────────────
# Protocol values defined by the Nuvo "Source Communication Protocol"
# that this implementation does not currently consume. Kept as
# documentation for future improvements; do not assume they are wired
# up (e.g. NNA_* pattern templates are matched by inline regexes in
# nna_protocol._parse, not by these strings).
CONF_ZONE_HINT = "zone_hint"               # optional preferred zone (1-20); zone comes from the event
PARITY = "N"                               # spec §2.0; serialx.Parity.NONE is passed directly
STOP_BITS = 1                                # spec §2.0; serialx.StopBits.ONE is passed directly
CMD_START = "*"                                # commands start with "*"; builders embed it literally
RSP_START = "#"                                  # responses start with "#"; parser matches literally
RSP_END = "\r\n"                              # reader strips whitespace instead
NNA_BUTTON = "#Z{z}S{s}BUTTON"           # e.g. #Z1S1BUTTON [1]
NNA_MENU_REQ = "#Z{z}S{s}MENUREQ"         # e.g. #Z1S1MENUREQ [1]
NNA_MENU_ACTIVE = "#Z{z}S{s}MENUACTIVE"  # [1]
NNA_FAVORITE = "#S{s}FAVORITE"           # [1]
MODE_NORMAL = 0             # [1]
MODE_FFWD = 4               # [1]
MODE_REW = 5                # [1]
MODE_SHUFFLE = 6            # [1]
MODE_SHUFFLE_REPEAT = 8     # [1]