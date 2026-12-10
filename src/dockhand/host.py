"""Facts about this NAS itself: its address on the local network and its network card's MAC."""
import re
import socket


def nas_address():
    """The address this NAS uses on the local network, or None. A UDP connect only picks a route; nothing is sent."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 9))
            return s.getsockname()[0]
    except OSError:
        return None


def nas_mac(route="/proc/net/route", sysdir="/sys/class/net"):
    """The MAC address of the network card the NAS uses for its default route, or None."""
    try:
        with open(route) as f:
            iface = next((line.split()[0] for line in f.readlines()[1:] if line.split()[1:2] == ["00000000"]), None)
        if not iface or not re.fullmatch(r"[\w.@-]{1,32}", iface):
            return None
        with open(f"{sysdir}/{iface}/address") as f:
            mac = f.read().strip()
    except OSError:
        return None
    return mac if re.fullmatch(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", mac) else None
