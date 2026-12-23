"""Constants for the NuvoNet Adapter source integration."""

DOMAIN = "nuvo_source"

CONF_SERIAL_PORT = "serial_port"          # port URL: /dev/ttyUSB* or socket://host:port
CONF_SOURCES = "sources"                  # list of {source_number, source_name, target_player}
CONF_SOURCE_NUMBER = "source_number"      # 1-6, must be unique per NNA link
CONF_SOURCE_NAME = "source_name"           # max 16 chars (spec §3.7)
CONF_TARGET_PLAYER = "target_player"      # the SlimDevices/LMS media_player entity_id
CONF_ZONE_HINT = "zone_hint"               # optional: preferred zone (1-20)

# Serial params (from spec §2.0) [1]
BAUD_RATE = 57600
PARITY = "N"
STOP_BITS = 1

# Delimiters [1]
CMD_START = "*"
RSP_START = "#"
CMD_END = "\r"
RSP_END = "\r\n"
ERROR_RESPONSE = "#?"

# NNA → Source events (unsolicited / requests) [1]
NNA_PING = "#PING"
NNA_RESTART = "#RESTART"
NNA_FWUPDATE = "#FWUPDATE"
NNA_BUTTON = "#Z{z}S{s}BUTTON"       # e.g. #Z1S1BUTTON [1]
NNA_MENU_REQ = "#Z{z}S{s}MENUREQ"     # e.g. #Z1S1MENUREQ [1]
NNA_MENU_ACTIVE = "#Z{z}S{s}MENUACTIVE"  # [1]
NNA_FAVORITE = "#S{s}FAVORITE"       # [1]

# Button codes [1]
BTN_OK = 1
BTN_PLAYPAUSE = 2
BTN_PREV = 3
BTN_NEXT = 4

# Play modes [1]
MODE_NORMAL = 0
MODE_IDLE = 1
MODE_PLAYING = 2
MODE_PAUSED = 3
MODE_FFWD = 4
MODE_REW = 5
MODE_SHUFFLE = 6
MODE_REPEAT = 7
MODE_SHUFFLE_REPEAT = 8


# ── Command builders (Source → NNA) ──────────────────────────
# All commands start with "*", end with CR [1]

def cmd_ping():
    return "*PING"

def cmd_snumbers(used: set[int] | frozenset[int]) -> str:
    """Declare which of source numbers 1-6 this device uses [1].

    Emits six comma-separated 0/1 slots, e.g. cmd_snumbers({1}) ->
    "*SNUMBERS1,0,0,0,0,0".
    """
    slots = ",".join("1" if i in used else "0" for i in range(1, 7))
    return f"*SNUMBERS{slots}"

def cmd_sname(source: int, name: str):
    """Set the source name (max 16 chars) [1]."""
    return f'*S{source}NAME"{_esc(name)}"'

def cmd_smenu(source: int, count: int):
    """Declare top-level menu size (max 10) [1]."""
    return f"*S{source}MENU{count}"

def cmd_smenuitem(source: int, item_id: int, item_type: int,
                  albumart_id: int, desc: str):
    """Define a top-level menu item (max 40 char desc) [1]."""
    return f'*S{source}MENUITEM{item_id},{item_type},{albumart_id},"{_esc(desc)}"'

def cmd_dispinfo(source: int, duration_100ms: int, position_100ms: int, mode: int):
    """Track status: duration/position in 10ths of seconds, play mode [1]."""
    return f"*S{source}DISPINFO{duration_100ms},{position_100ms},{mode}"

def cmd_displines(source: int, layout1: int, layout2: int, layout3: int,
                  s1: str, s2: str, s3: str = "", s4: str = ""):
    """Now-playing metadata for the control pad display [1]."""
    return (
        f'*S{source}DISPLINES{layout1},{layout2},{layout3},'
        f'"{_esc(s1)}","{_esc(s2)}","{_esc(s3)}","{_esc(s4)}"'
    )

def cmd_sfavorites(source: int, count: int, *alts: int):
    """Declare favorites (max 20) with alternate source sharing [1]."""
    alts = ",".join(str(a) for a in alts[:6])
    return f"*S{source}FAVORITES{count},{alts}"

def cmd_sfavitem(source: int, item_id: int, item_type: int,
                  albumart_id: int, desc: str):
    """Define a favorite item [1]."""
    return (
        f'*S{source}FAVORITESITEM{item_id},{item_type},'
        f'{albumart_id},"{_esc(desc)}"'
    )

def cmd_zone_menu(source: int, zone: int, menu_id: int, timeout: int,
                  albumart_id: int, menu_size: int, sel_index: int,
                  first_block: int, block_size: int, desc: str):
    """Respond to a zone menu request [1]."""
    return (
        f'*S{source}Z{zone}MENU{menu_id},{timeout},{albumart_id},'
        f'{menu_size},{sel_index},{first_block},{block_size},"{_esc(desc)}"'
    )

def cmd_zone_menuitem(source: int, zone: int, item_id: int, item_type: int,
                      albumart_id: int, desc: str):
    """A single item in a zone menu response [1]."""
    return (
        f'*S{source}Z{zone}MENUITEM{item_id},{item_type},'
        f'{albumart_id},"{_esc(desc)}"'
    )

def cmd_zone_msg(source: int, zone: int, msg: str,
                  importance: int = 0, dwell: int = 0):
    """Send a text message to a zone (0 = all zones) [1]."""
    return f'*S{source}Z{zone}MSG"{_esc(msg)}",{importance},{dwell}'

def cmd_ver():
    """Query NNA firmware/hardware version [1]."""
    return "*VER"

def cmd_disable_ping():
    """Development only — disable 10-second ping requirement [1]."""
    return "*_DISABLEPING"


def _esc(s: str) -> str:
    """Escape double-quotes and asterisks per spec §2.0 [1]."""
    return s.replace('\\', '\\\\').replace('"', '\\"').replace('*', '\\*')